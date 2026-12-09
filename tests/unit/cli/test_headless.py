"""T08 P1-06 headless 退出码 0–5 协议单测。

构造方式：SessionService 注入脚本化 Provider（engine conftest 的 MockProvider
与 FakeProvider），逐类驱动退出码路径；判定口径见 headless.py 模块注释。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from delta_agent_cli.headless import HeadlessReport, run_headless
from delta_agent_core.llm.fake import FakeProvider
from delta_agent_core.llm.provider import ChatRequest, LLMProvider
from delta_agent_core.session import SessionService
from delta_agent_shared import (
    EXIT_BUDGET_EXHAUSTED,
    EXIT_ENGINE_FATAL,
    EXIT_GENERIC_ERROR,
    EXIT_INTERRUPTED,
    EXIT_MAX_TURNS,
    EXIT_OK,
    ModelInfo,
    StreamEvent,
)


class ScriptedProvider(LLMProvider):
    """脚本化桩 Provider（对齐 engine conftest MockProvider 的最小子集）。"""

    provider_id = "scripted-test"

    def __init__(
        self, scenes: list[list[StreamEvent]] | None = None, *, loop: bool = False
    ) -> None:
        self.scenes = scenes or []
        self.loop = loop

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        if not self.scenes:
            scene = [StreamEvent(type="text_delta", text="（无剧情默认回复）")]
        elif self.loop:
            scene = self.scenes[-1]
        else:
            scene = self.scenes.pop(0)
        for ev in scene:
            yield ev

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Any]) -> int:
        return 0


def _text_end_scene() -> list[StreamEvent]:
    return [
        StreamEvent(type="text_delta", text="任务完成。"),
        StreamEvent(type="usage", input_tokens=120, output_tokens=30),
        StreamEvent(type="done"),
    ]


def _tool_scene() -> list[StreamEvent]:
    return [
        StreamEvent(type="tool_call_delta", index=0, id="c1", name="todo_write", args_delta="{}"),
        StreamEvent(type="tool_call_done", index=0, id="c1", name="todo_write"),
        StreamEvent(type="usage", input_tokens=100, output_tokens=20),
        StreamEvent(type="done"),
    ]


def _fatal_error_scene() -> list[StreamEvent]:
    return [StreamEvent(type="error", message="致命错误", retriable=False)]


@pytest.fixture
async def make_service(tmp_path: Path):
    services: list[SessionService] = []

    async def _make(provider: LLMProvider, **kwargs: Any) -> SessionService:
        svc = await SessionService.create(
            tmp_path / "h.db", provider=provider, project_root=str(tmp_path), **kwargs
        )
        services.append(svc)
        return svc

    yield _make
    for svc in services:
        await svc.close()


async def _open_and_run(
    svc: SessionService, text: str = "任务", **kwargs: Any
) -> tuple[int, HeadlessReport]:
    project_id = await svc.ensure_project(str(svc._project_root))
    handle = await svc.open_session(project_id)
    captured: dict[str, HeadlessReport] = {}

    # run_headless 内部自建 report；为断言字段，复刻其循环太重——直接跑并解析 stdout 由调用方处理
    code = await run_headless(svc, handle, text, json_output=False, **kwargs)
    return code, captured.get("report", HeadlessReport(session_id=handle.session_id))


class RaisingProvider(LLMProvider):
    """chat 即抛异常的桩 Provider（退出码 1/5 路径）。"""

    provider_id = "raising"

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        raise self.exc
        yield StreamEvent(type="done")  # pragma: no cover — 使其成为生成器

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Any]) -> int:
        return 0


async def test_exit_0_success(make_service) -> None:
    svc = await make_service(ScriptedProvider([_text_end_scene()]))
    code, _ = await _open_and_run(svc)
    assert code == EXIT_OK


async def test_exit_3_max_turns(make_service) -> None:
    svc = await make_service(ScriptedProvider([_tool_scene()], loop=True), max_turns=2)
    code, _ = await _open_and_run(svc)
    assert code == EXIT_MAX_TURNS


async def test_exit_2_engine_fatal(make_service) -> None:
    svc = await make_service(ScriptedProvider([_fatal_error_scene()]))
    code, _ = await _open_and_run(svc)
    assert code == EXIT_ENGINE_FATAL


async def test_exit_4_budget_exhausted(make_service) -> None:
    svc = await make_service(FakeProvider("burn"))
    code, _ = await _open_and_run(svc)
    assert code == EXIT_BUDGET_EXHAUSTED


async def test_exit_1_orchestration_exception(make_service) -> None:
    svc = await make_service(RaisingProvider(RuntimeError("boom")))
    code, _ = await _open_and_run(svc)
    assert code == EXIT_GENERIC_ERROR


async def test_exit_5_interrupted(make_service) -> None:
    svc = await make_service(RaisingProvider(KeyboardInterrupt()))
    code, _ = await _open_and_run(svc)
    assert code == EXIT_INTERRUPTED


async def test_json_report_shape(make_service, capsys: pytest.CaptureFixture[str]) -> None:
    svc = await make_service(ScriptedProvider([_text_end_scene()]))
    project_id = await svc.ensure_project(str(svc._project_root))
    handle = await svc.open_session(project_id)
    code = await run_headless(svc, handle, "任务", json_output=True)
    out = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert out["status"] == "completed"
    assert out["sessionId"] == handle.session_id
    assert out["errorCode"] == ""
    assert out["usage"]["inputTokens"] > 0
    assert set(out) == {"status", "sessionId", "result", "toolCalls", "usage", "errorCode"}


async def test_run_headless_report_matches_exit_protocol(make_service) -> None:
    """T15：headless 内核（run_headless_report）返回结构与退出码一致。"""
    from delta_agent_cli.headless import run_headless_report

    svc = await make_service(ScriptedProvider([_text_end_scene()]))
    project_id = await svc.ensure_project(str(svc._project_root))
    handle = await svc.open_session(project_id)
    code, report = await run_headless_report(svc, handle, "任务")
    assert code == EXIT_OK
    assert report.status == "completed"
    assert report.result == "任务完成。"
    assert report.usage["inputTokens"] == 120


async def test_attach_run_archive_writes_file(
    make_service, isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """T15 P1-24：headless 留档 runs/<HHmmss>-<sid8>.log 且埋点落盘。"""
    import re

    from delta_agent_cli.headless import attach_run_archive, run_headless_report

    svc = await make_service(ScriptedProvider([_text_end_scene()]))
    project_id = await svc.ensure_project(str(svc._project_root))
    handle = await svc.open_session(project_id)
    attach_run_archive(svc, handle.session_id)
    assert svc.run_log is not None
    await run_headless_report(svc, handle, "留档任务")
    runs_dir = isolated_home / ".delta-py" / "logs" / "runs"
    files = list(runs_dir.glob("*.log"))
    assert len(files) == 1
    assert re.fullmatch(r"\d{6}-[0-9a-f]{8}\.log", files[0].name)
    content = files[0].read_text(encoding="utf-8")
    assert "run_start" in content and "run_done" in content
