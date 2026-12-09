"""SessionService F-41 埋点单测（T15，P1-24）：run_start/tool_result/error/run_done。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.engine.base import RunInput
from delta_agent_core.llm.fake import FakeProvider
from delta_agent_core.logging.logger import LogEntry, RunLog
from delta_agent_core.session.service import SessionService


class CollectSink:
    def __init__(self) -> None:
        self.entries: list[LogEntry] = []

    def write(self, entry: LogEntry) -> None:
        self.entries.append(entry)


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    d = tmp_path / "proj"
    d.mkdir()
    (d / "note.txt").write_text("e2e note content", encoding="utf-8")
    return d


async def _make_service(
    tmp_path: Path, project_dir: Path, provider: FakeProvider
) -> SessionService:
    return await SessionService.create(
        db_path=tmp_path / "agent.db",
        provider=provider,
        project_root=str(project_dir),
    )


async def test_send_emits_lifecycle_entries(
    tmp_path: Path, project_dir: Path
) -> None:
    sink = CollectSink()
    service = await _make_service(tmp_path, project_dir, FakeProvider("scripted"))
    service.run_log = RunLog(sinks=[sink])
    try:
        project_id = await service.ensure_project(str(project_dir))
        handle = await service.open_session(project_id)
        async for _ in service.send(handle.session_id, RunInput(text="读取 note.txt")):
            pass
    finally:
        await service.close()

    kinds = [(e.level, e.source) for e in sink.entries]
    assert kinds[0] == ("info", "session")
    assert sink.entries[0].msg.startswith("run_start")
    tool_msgs = [e.msg for e in sink.entries if e.msg.startswith("tool_result")]
    assert any("tool=read_file" in m and "ok=True" in m for m in tool_msgs)
    assert sink.entries[-1].msg.startswith("run_done")
    # run_done 在 finally 收口：与时间序无关，但一定是最后一条
    assert kinds[-1] == ("info", "session")


async def test_error_event_logged(tmp_path: Path, project_dir: Path) -> None:
    sink = CollectSink()
    service = await _make_service(tmp_path, project_dir, FakeProvider("error"))
    service.run_log = RunLog(sinks=[sink])
    try:
        project_id = await service.ensure_project(str(project_dir))
        handle = await service.open_session(project_id)
        async for _ in service.send(handle.session_id, RunInput(text="触发错误")):
            pass
    finally:
        await service.close()

    errors = [e for e in sink.entries if e.level == "error"]
    assert errors and "fatal provider error" in errors[0].msg
    assert sink.entries[-1].msg.startswith("run_done")


async def test_no_run_log_is_noop(tmp_path: Path, project_dir: Path) -> None:
    """run_log 未注入（缺省 None）时埋点完全旁路。"""
    service = await _make_service(tmp_path, project_dir, FakeProvider("scripted"))
    assert service.run_log is None
    try:
        project_id = await service.ensure_project(str(project_dir))
        handle = await service.open_session(project_id)
        async for _ in service.send(handle.session_id, RunInput(text="读取 note.txt")):
            pass
    finally:
        await service.close()
