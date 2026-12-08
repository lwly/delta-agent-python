"""T12 F-27 Hook 系统测试（对齐 TS hooks.test.ts 17 例口径）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from delta_agent_core.hooks.manager import HookDef, HookManager, hook_matches, load_hook_files
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.config import DIR_NAME, FILES


def _write_hooks(root: Path, data: object) -> None:
    d = root / DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    (d / FILES["hooks"]).write_text(json.dumps(data), encoding="utf-8")


# ── 加载与匹配（3 例）────────────────────────────────────────────────────────


class TestLoadHookFiles:
    def test_两级均缺失为空(self, tmp_path: Path) -> None:
        files = load_hook_files(tmp_path, tmp_path)
        assert files.hooks == []
        assert files.errors == []

    def test两种形态与来源标注_用户级在前(self, tmp_path: Path, isolated_home: Path) -> None:
        _write_hooks(isolated_home, {"hooks": [{"event": "Stop", "command": "echo stop"}]})
        _write_hooks(
            tmp_path, [{"event": "PreToolUse", "tool": "write_file", "command": "echo pre"}]
        )
        files = load_hook_files(tmp_path, isolated_home)
        assert len(files.user) == 1
        assert files.user[0].event == "Stop"
        assert files.user[0].source == "user"
        assert len(files.project) == 1
        assert files.project[0].event == "PreToolUse"
        assert files.project[0].tool == "write_file"
        assert files.project[0].source == "project"
        assert len(files.hooks) == 2  # 用户级在前
        assert files.hooks[0].source == "user"

    def test未知事件与缺command跳过_坏json记错误(self, tmp_path: Path, isolated_home: Path) -> None:
        d = tmp_path / DIR_NAME
        d.mkdir(parents=True)
        (d / "hooks.json").write_text("not json at all", encoding="utf-8")
        files = load_hook_files(tmp_path, isolated_home)
        assert files.hooks == []
        assert len(files.errors) == 1

    def test未知事件跳过并记错误(self, tmp_path: Path, isolated_home: Path) -> None:
        _write_hooks(
            tmp_path,
            [
                {"event": "Nonsense", "command": "x"},
                {"event": "Stop"},  # 缺 command：静默跳过
                {"event": "Stop", "command": "echo ok"},
            ],
        )
        files = load_hook_files(tmp_path, isolated_home)
        assert len(files.hooks) == 1
        assert files.hooks[0].command == "echo ok"
        assert len(files.errors) == 1


# ── 匹配（1 例）──────────────────────────────────────────────────────────────


class TestHookMatches:
    def test缺省或星号匹配全部_否则精确匹配(self) -> None:
        all_ = HookDef(event="PreToolUse", command="x")
        star = HookDef(event="PreToolUse", tool="*", command="x")
        exact = HookDef(event="PreToolUse", tool="write_file", command="x")
        assert hook_matches(all_, "write_file") is True
        assert hook_matches(star, "read_file") is True
        assert hook_matches(exact, "write_file") is True
        assert hook_matches(exact, "read_file") is False
        # 生命周期事件不受 tool 匹配器约束
        assert hook_matches(HookDef(event="Stop", tool="write_file", command="x")) is True


# ── PreToolUse 阻断语义（6 例）───────────────────────────────────────────────


class TestPreToolUse:
    async def test_exit_0_放行(self, tmp_path: Path) -> None:
        mgr = HookManager(
            [HookDef(event="PreToolUse", tool="write_file", command="exit 0")], tmp_path
        )
        v = await mgr.pre_tool_use("write_file", {}, session_id="s1", project_id="p1")
        assert v.blocked is False
        assert v.outcomes[0].ok is True

    async def test_exit_2_阻断_stderr作为原因(self, tmp_path: Path) -> None:
        mgr = HookManager(
            [HookDef(event="PreToolUse", tool="edit_file", command="echo 禁改 main >&2; exit 2")],
            tmp_path,
        )
        v = await mgr.pre_tool_use("edit_file", {}, session_id="s1", project_id="p1")
        assert v.blocked is True
        assert v.reason is not None and "禁改 main" in v.reason

    async def test其他非0_告警放行(self, tmp_path: Path) -> None:
        mgr = HookManager([HookDef(event="PreToolUse", command="exit 1")], tmp_path)
        v = await mgr.pre_tool_use("write_file", {}, session_id="s1", project_id="p1")
        assert v.blocked is False
        assert v.outcomes[0].ok is False

    async def test_tool匹配器不命中则不执行(self, tmp_path: Path) -> None:
        mgr = HookManager(
            [HookDef(event="PreToolUse", tool="run_command", command="true")], tmp_path
        )
        v = await mgr.pre_tool_use("read_file", {}, session_id="s1", project_id="p1")
        assert len(v.outcomes) == 0

    async def test超时_告警放行并标记(self, tmp_path: Path) -> None:
        mgr = HookManager(
            [HookDef(event="PreToolUse", command="sleep 2", timeout_ms=100)], tmp_path
        )
        v = await mgr.pre_tool_use("write_file", {}, session_id="s1", project_id="p1")
        assert v.blocked is False
        assert v.outcomes[0].timed_out is True

    async def test_payload经stdin传递且字段完整(self, tmp_path: Path) -> None:
        out = tmp_path / "payload.json"
        mgr = HookManager(
            [HookDef(event="PreToolUse", tool="write_file", command=f"cat > {out}")], tmp_path
        )
        await mgr.pre_tool_use(
            "write_file", {"path": "a.ts", "content": "x"}, session_id="s1", project_id="p1"
        )
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["event"] == "PreToolUse"
        assert payload["tool"] == "write_file"
        assert payload["args"] == {"path": "a.ts", "content": "x"}
        assert payload["session_id"] == "s1"
        assert payload["timestamp"]


# ── PostToolUse 与生命周期（3 例）────────────────────────────────────────────


class TestPostToolUseAndLifecycle:
    async def test_post_tool_use记录结果且失败不影响主流程(self, tmp_path: Path) -> None:
        outcomes: list[object] = []
        mgr = HookManager(
            [HookDef(event="PostToolUse", tool="write_file", command="echo post >&2; exit 3")],
            tmp_path,
            on_outcome=outcomes.append,
        )
        res = await mgr.post_tool_use(
            "write_file", {}, {"ok": True, "output": "saved"}, session_id="s1", project_id="p1"
        )
        assert len(res) == 1
        assert res[0].ok is False
        assert len(outcomes) == 1

    async def test_emit触发生命周期事件_无tool参数(self, tmp_path: Path) -> None:
        out = tmp_path / "stop.json"
        mgr = HookManager([HookDef(event="Stop", command=f"cat > {out}")], tmp_path)
        await mgr.emit("Stop", session_id="s9", project_id="p9")
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["event"] == "Stop"
        assert payload["session_id"] == "s9"
        assert "tool" not in payload

    async def test_on_outcome观察口收到所有结果(self, tmp_path: Path) -> None:
        seen: list[str] = []
        mgr = HookManager(
            [
                HookDef(event="PreToolUse", command="exit 0"),
                HookDef(event="Stop", command="exit 0"),
            ],
            tmp_path,
            on_outcome=lambda o: seen.append(o.hook.event),
        )
        await mgr.pre_tool_use("read_file", {}, session_id="s1", project_id="p1")
        await mgr.emit("Stop", session_id="s1", project_id="p1")
        assert seen == ["PreToolUse", "Stop"]


# ── ToolRegistry 集成（4 例）─────────────────────────────────────────────────


def _make_ctx(hooks: HookManager | None, project_root: Path):
    from delta_agent_core.tools.base import ConfirmResult, ToolContext

    async def _allow(request: object) -> ConfirmResult:
        return ConfirmResult(approved=True)

    return ToolContext(
        session_id="s1",
        project_id="p1",
        project_root=str(project_root),
        hooks=hooks,
        confirm=_allow,
    )


class TestRegistryIntegration:
    async def test_pre_tool_use阻断write_file_hook_blocked且不落盘(self, tmp_path: Path) -> None:
        mgr = HookManager(
            [HookDef(event="PreToolUse", tool="write_file", command="echo 禁写 >&2; exit 2")],
            tmp_path,
        )
        reg = ToolRegistry()
        reg.register_builtins()
        from delta_agent_shared.types import ToolCall

        results = await reg.execute_all(
            [
                ToolCall(
                    id="c1",
                    name="write_file",
                    arguments=json.dumps({"path": "x.txt", "content": "hi"}),
                )
            ],
            _make_ctx(mgr, tmp_path),
        )
        assert results[0].ok is False
        assert results[0].error == "hook_blocked"
        assert "禁写" in results[0].output
        assert not (tmp_path / "x.txt").exists()

    async def test放行时正常执行并触发_post_tool_use(self, tmp_path: Path) -> None:
        post: list[str] = []
        mgr = HookManager(
            [HookDef(event="PostToolUse", tool="write_file", command="echo done")],
            tmp_path,
            on_outcome=lambda o: post.append(o.hook.event),
        )
        reg = ToolRegistry()
        reg.register_builtins()
        from delta_agent_shared.types import ToolCall

        results = await reg.execute_all(
            [
                ToolCall(
                    id="c1",
                    name="write_file",
                    arguments=json.dumps({"path": "ok.txt", "content": "hi"}),
                )
            ],
            _make_ctx(mgr, tmp_path),
        )
        assert results[0].ok is True
        # PostToolUse 旁路异步触发；轮询等待
        for _ in range(50):
            if post:
                break
            await asyncio.sleep(0.02)
        assert post == ["PostToolUse"]
        assert (tmp_path / "ok.txt").exists()

    async def test无hooks注入时行为不变(self, tmp_path: Path) -> None:
        reg = ToolRegistry()
        reg.register_builtins()
        from delta_agent_shared.types import ToolCall

        results = await reg.execute_all(
            [ToolCall(id="c1", name="list_dir", arguments=json.dumps({"path": "."}))],
            _make_ctx(None, tmp_path),
        )
        assert results[0].ok is True

    def test_hooks随ToolContext字段存在(self, tmp_path: Path) -> None:
        ctx = _make_ctx(HookManager([], tmp_path), tmp_path)
        assert ctx.hooks is not None
