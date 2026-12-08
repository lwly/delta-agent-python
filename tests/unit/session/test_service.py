"""SessionService 单测：send/resume 编排、落库、预算硬停、确认流（T05 验收 1/3）。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from delta_agent_core.engine.base import RunInput
from delta_agent_core.llm.fake import FakeProvider
from delta_agent_core.session.service import SessionService
from delta_agent_core.tools.base import ConfirmResult
from delta_agent_shared import AgentEvent, ConfirmRequest

_FINAL_TEXT = "E2E_FAKE_DONE：任务已完成。"


async def collect(gen: AsyncIterator[AgentEvent]) -> list[AgentEvent]:
    return [ev async for ev in gen]


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "note.txt").write_text("e2e note content", encoding="utf-8")
    return d


@pytest.fixture
async def service(tmp_path: Path, project_dir: Path) -> AsyncIterator[SessionService]:
    svc = await SessionService.create(
        db_path=tmp_path / "agent.db",
        provider=FakeProvider("scripted"),
        project_root=str(project_dir),
    )
    yield svc
    await svc.close()


async def test_send_scripted_persists_messages_and_usage(
    service: SessionService, project_dir: Path
) -> None:
    project_id = await service.ensure_project(str(project_dir))
    handle = await service.open_session(project_id)
    events = await collect(service.send(handle.session_id, RunInput(text="读取 note.txt 并总结")))

    types = [ev.type for ev in events]
    assert "text_delta" in types
    assert "tool_call_start" in types and "tool_result" in types
    assert types[-1] == "done"
    # scripted 第二轮输出最终文本
    text = "".join(ev.text or "" for ev in events if ev.type == "text_delta")
    assert _FINAL_TEXT in text
    tool_results = [ev.result for ev in events if ev.type == "tool_result"]
    assert tool_results and tool_results[0] is not None
    assert "e2e note content" in tool_results[0].output

    # 落库断言：严格顺序 user → assistant(tool_calls) → tool → assistant(文本)
    # （assistant 行必须先于 tool 结果落库，否则 resume 重放会被 Provider 拒收）
    msgs = await service.store.list_messages(handle.session_id)
    roles = [m.role for m in msgs]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assistant = next(m for m in msgs if m.role == "assistant" and m.tool_calls)
    assert assistant.tool_calls is not None
    assert assistant.tool_calls[0].name == "read_file"
    async with service.store.conn.execute(
        "SELECT input_tokens, output_tokens FROM usage WHERE session_id = ?",
        (handle.session_id,),
    ) as cur:
        urow = await cur.fetchone()
    # usage_summary 为整次 run 的累计（scripted 两轮各 100/20）
    assert urow is not None and urow["input_tokens"] == 200 and urow["output_tokens"] == 40


async def test_resume_restores_history(service: SessionService, project_dir: Path) -> None:
    project_id = await service.ensure_project(str(project_dir))
    handle = await service.open_session(project_id)
    await collect(service.send(handle.session_id, RunInput(text="第一轮")))

    resumed = await service.resume(handle.session_id)
    assert resumed.session_id == handle.session_id
    events = await collect(service.send(resumed.session_id, RunInput(text="继续")))
    text = "".join(ev.text or "" for ev in events if ev.type == "text_delta")
    # 历史已含 tool 结果 → fake provider 直接输出终答案
    assert _FINAL_TEXT in text
    assert not any(ev.type == "tool_call_start" for ev in events)


async def test_resume_missing_session_rejected(service: SessionService) -> None:
    from delta_agent_shared import DeltaError

    with pytest.raises(DeltaError, match="会话不存在"):
        await service.resume("no-such-id")


async def test_ensure_project_idempotent(service: SessionService, tmp_path: Path) -> None:
    root = str(tmp_path / "proj-root")
    pid1 = await service.ensure_project(root)
    pid2 = await service.ensure_project(root)
    assert pid1 == pid2


async def test_resolve_work_root_fallback(
    service: SessionService, project_dir: Path
) -> None:
    """worktree 挂载生效 / 目录缺失回退主工作区（T09 P1-20）。"""
    project_id = await service.ensure_project(str(project_dir))
    handle = await service.open_session(project_id)
    assert await service.resolve_work_root(handle.session_id) == str(project_dir)
    missing = project_dir / "no-such-wt"
    await service.store.set_worktree(handle.session_id, str(missing), "delta-00000000")
    assert await service.resolve_work_root(handle.session_id) == str(project_dir)
    # 目录真实存在时使用 worktree 路径
    wt = project_dir / "wt-exists"
    wt.mkdir()
    await service.store.set_worktree(handle.session_id, str(wt), "delta-00000000")
    assert await service.resolve_work_root(handle.session_id) == str(wt)
    await service.store.clear_worktree(handle.session_id)
    assert await service.resolve_work_root(handle.session_id) == str(project_dir)


async def test_running_guard_rejects_git_ops(
    service: SessionService, project_dir: Path
) -> None:
    """运行中禁切守卫（T09）：hub 注册表登记期间 checkout/commit 拒绝。"""
    from delta_agent_shared import DeltaError

    project_id = await service.ensure_project(str(project_dir))
    handle = await service.open_session(project_id)
    service.hub.register(handle)
    try:
        with pytest.raises(DeltaError, match="运行中"):
            await service.checkout_branch(handle.session_id, "main")
        with pytest.raises(DeltaError, match="运行中"):
            await service.attach_worktree(handle.session_id)
        with pytest.raises(DeltaError, match="运行中"):
            await service.run_commit_policy(handle.session_id, "auto")
    finally:
        service.hub.unregister(handle.session_id)


async def test_error_mode_surfaces_error_event(tmp_path: Path, project_dir: Path) -> None:
    svc = await SessionService.create(
        db_path=tmp_path / "err.db",
        provider=FakeProvider("error"),
        project_root=str(project_dir),
    )
    try:
        pid = await svc.ensure_project(str(project_dir))
        handle = await svc.open_session(pid)
        events = await collect(svc.send(handle.session_id, RunInput(text="任务")))
        assert any(ev.type == "error" for ev in events)
        assert events[-1].type == "done"
    finally:
        await svc.close()


async def test_burn_mode_budget_hard_stop(tmp_path: Path, project_dir: Path) -> None:
    svc = await SessionService.create(
        db_path=tmp_path / "burn.db",
        provider=FakeProvider("burn"),
        project_root=str(project_dir),
    )
    try:
        pid = await svc.ensure_project(str(project_dir))
        handle = await svc.open_session(pid)
        events = await collect(svc.send(handle.session_id, RunInput(text="任务")))
        assert any(ev.type == "budget_warning" for ev in events)
        assert svc.budget_exhausted is True
        note = "".join(ev.text or "" for ev in events if ev.type == "text_delta")
        assert "预算耗尽" in note
        # 轮前硬停：第二轮引擎终止，无最终文本
        assert _FINAL_TEXT not in note
    finally:
        await svc.close()


# ── 确认流（default 档 write_file：允许执行 / 拒绝回喂 Observation）──────────


class WriteFileScene(FakeProvider):
    """scripted 变体：历史无 tool 结果时发起 write_file，否则输出终文本。"""

    async def chat(self, req: Any) -> AsyncIterator[Any]:  # type: ignore[override]
        from delta_agent_shared import StreamEvent

        if self._has_tool_result(req):
            for i in range(0, len(_FINAL_TEXT), 8):
                yield StreamEvent(type="text_delta", text=_FINAL_TEXT[i : i + 8])
            yield StreamEvent(type="usage", input_tokens=50, output_tokens=10)
            yield StreamEvent(type="done")
            return
        yield StreamEvent(
            type="tool_call_delta",
            index=0,
            id="wc1",
            name="write_file",
            args_delta=json.dumps({"path": "out.txt", "content": "written"}),
        )
        yield StreamEvent(type="tool_call_done", index=0, id="wc1", name="write_file")
        yield StreamEvent(type="usage", input_tokens=50, output_tokens=10)
        yield StreamEvent(type="done")


async def _run_confirm(
    tmp_path: Path, project_dir: Path, approved: bool
) -> tuple[list[AgentEvent], Path]:
    async def responder(req: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=approved)

    svc = await SessionService.create(
        db_path=tmp_path / f"confirm_{approved}.db",
        provider=WriteFileScene("scripted"),
        project_root=str(project_dir),
        confirm=responder,
    )
    try:
        pid = await svc.ensure_project(str(project_dir))
        handle = await svc.open_session(pid)
        events = await collect(svc.send(handle.session_id, RunInput(text="写文件")))
        return events, project_dir / "out.txt"
    finally:
        await svc.close()


async def test_confirm_approved_executes_tool(tmp_path: Path, project_dir: Path) -> None:
    events, out_path = await _run_confirm(tmp_path, project_dir, approved=True)
    results = [ev.result for ev in events if ev.type == "tool_result"]
    assert results and results[0] is not None and results[0].ok
    assert out_path.read_text(encoding="utf-8") == "written"


async def test_confirm_denied_feeds_observation(tmp_path: Path, project_dir: Path) -> None:
    events, out_path = await _run_confirm(tmp_path, project_dir, approved=False)
    results = [ev.result for ev in events if ev.type == "tool_result"]
    assert results and results[0] is not None and not results[0].ok
    assert not out_path.exists()
    # 拒绝后流程继续：Observation 回喂 → 引擎下一轮输出终文本
    text = "".join(ev.text or "" for ev in events if ev.type == "text_delta")
    assert _FINAL_TEXT in text
