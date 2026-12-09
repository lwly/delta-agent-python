"""RunLog / sink 单测（T15，P1-24）：ring/tail/订阅/落盘/清理/写失败静默。"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from delta_agent_core.logging.logger import (
    DailyFileSink,
    FileSink,
    LogEntry,
    RunLog,
    format_line,
)


def _entry(msg: str = "hello", level: str = "info", sid: str = "s1") -> LogEntry:
    return LogEntry(ts="2026-12-09T10:00:00+00:00", level=level, source="test",
                    session_id=sid, msg=msg)


def test_format_line_single_line() -> None:
    assert format_line(_entry("run done")) == (
        "2026-12-09T10:00:00+00:00 [INFO] [test] [s1] run done"
    )


def test_ring_buffer_keeps_last_1000() -> None:
    rl = RunLog(ring_size=1000)
    for i in range(1005):
        rl.log("info", "test", "s1", f"m{i}")
    tail = rl.tail(1000)
    assert len(tail) == 1000
    assert tail[0].msg == "m5"
    assert tail[-1].msg == "m1004"
    assert rl.tail(2)[-1].msg == "m1004"
    assert rl.tail(0) == []


def test_subscribe_fanout_and_unsubscribe() -> None:
    async def scenario() -> None:
        rl = RunLog()
        sub, queue = rl.subscribe()
        rl.log("info", "test", "s1", "one")
        got = await asyncio.wait_for(queue.get(), timeout=1)
        assert got.msg == "one"
        rl.unsubscribe(sub)
        rl.log("info", "test", "s1", "two")
        assert queue.empty()

    asyncio.run(scenario())


def test_sink_failure_silent() -> None:
    class Boom:
        def write(self, entry: LogEntry) -> None:
            raise RuntimeError("boom")

    rl = RunLog(sinks=[Boom()])  # type: ignore[list-item]
    entry = rl.log("info", "test", "s1", "still works")  # 不抛
    assert entry.msg == "still works"


def test_daily_file_sink_writes_and_names(tmp_path: Path) -> None:
    rl = RunLog(sinks=[DailyFileSink(tmp_path / "logs")])
    rl.log("info", "session", "sid1", "line one", ts="2026-12-09T08:00:00+00:00")
    rl.log("warn", "session", "sid1", "line two", ts="2026-12-09T08:00:01+00:00")
    path = tmp_path / "logs" / "serve-20261209.log"
    assert path.exists()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("[session] [sid1] line one")
    assert "[WARN]" in lines[1]


def test_daily_file_sink_cleanup_expired(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    old = logs_dir / "serve-20260101.log"
    old.write_text("stale\n", encoding="utf-8")
    keep = logs_dir / "serve-20990101.log"
    keep.write_text("future\n", encoding="utf-8")
    stamp = time.time() - 20 * 86400
    os.utime(old, (stamp, stamp))
    DailyFileSink(logs_dir)
    assert not old.exists()
    assert keep.exists()


def test_daily_file_sink_write_failure_silent(tmp_path: Path) -> None:
    # base_dir 位置被普通文件占用：mkdir 失败 + append 失败均静默
    blocker = tmp_path / "blocker"
    blocker.write_text("", encoding="utf-8")
    sink = DailyFileSink(blocker)
    sink.write(_entry("no crash"))  # 不抛


def test_file_sink_fixed_path(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "120000-abcdef12.log"
    sink = FileSink(path)
    sink.write(_entry("archived"))
    sink.write(_entry("again"))
    assert path.read_text(encoding="utf-8").splitlines()[-1].endswith("[s1] again")


def test_log_default_ts_iso() -> None:
    rl = RunLog()
    entry = rl.log("info", "test", "s1", "ts check")
    assert "T" in entry.ts and ("+" in entry.ts or "Z" in entry.ts)
