"""RunLog：全链路日志（T15，P1-24，对齐 TS F-41）。

本模块的「日志」指的是 agent 运行期的结构化 LogEntry 流（内存环形缓冲 +
订阅扇出 + 文件落盘），不是 Python stdlib logging（两套并存互不感知）。

分层照搬 TS 版：

- 结构化 ``LogEntry`` 进内存（ring/tail）与 SSE；
- 单行文本 ``<ISO> [LEVEL] [source] [sid] msg`` 落盘；
- append 失败静默（日志永不影响主流程）——sink 内部 try/except 收口；
- 按日文件 ``serve-YYYYMMDD.log``，启动清理 >14 天旧文件。

包名 ``delta_agent_core.logging`` 与 stdlib ``logging`` 同名：Python 3 绝对
导入下业务代码 ``import logging`` 仍解析 stdlib，互不干扰。
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from delta_agent_shared.types import CamelModel

#: 单文件保留天数（启动清理口径）
MAX_FILE_AGE_DAYS = 14


class LogEntry(CamelModel):
    """结构化日志条目（进内存 ring 与 SSE；落盘走单行格式，出站 camelCase）。"""

    ts: str
    level: str  # debug | info | warn | error
    source: str
    session_id: str
    msg: str


def format_line(entry: LogEntry) -> str:
    """单行文本格式：``<ISO> [LEVEL] [source] [sid] msg``。"""
    return f"{entry.ts} [{entry.level.upper()}] [{entry.source}] [{entry.session_id}] {entry.msg}"


class RunLogSink(Protocol):
    """最小落盘接口：同步写一条（实现方自行静默失败）。"""

    def write(self, entry: LogEntry) -> None: ...


class RunLog:
    """内存环形缓冲 + 订阅扇出 + sink 分发（埋点入口层：session/service send）。"""

    def __init__(
        self,
        sinks: list[RunLogSink] | None = None,
        *,
        ring_size: int = 1000,
    ) -> None:
        self._ring: deque[LogEntry] = deque(maxlen=ring_size)
        self._sinks: list[RunLogSink] = list(sinks or [])
        self._subs: dict[int, asyncio.Queue[LogEntry]] = {}
        self._next_sub_id = 0

    def log(
        self,
        level: str,
        source: str,
        session_id: str,
        msg: str,
        *,
        ts: str | None = None,
    ) -> LogEntry:
        """记录一条：入 ring → 扇出订阅者 → 分发 sink（任一环节异常不影响其余）。"""
        entry = LogEntry(
            ts=ts or datetime.now(UTC).isoformat(),
            level=level,
            source=source,
            session_id=session_id,
            msg=msg,
        )
        self._ring.append(entry)
        for queue in self._subs.values():
            try:
                queue.put_nowait(entry)
            except Exception:  # noqa: BLE001 — 订阅者堆积/已关闭不阻塞记录方
                pass
        for sink in self._sinks:
            try:
                sink.write(entry)
            except Exception:  # noqa: BLE001 — sink 失败静默（日志永不影响主流程）
                pass
        return entry

    def tail(self, n: int) -> list[LogEntry]:
        """最近 n 条（时间升序；n<=0 返回空）。"""
        if n <= 0:
            return []
        return list(self._ring)[-n:]

    def subscribe(self) -> tuple[int, asyncio.Queue[LogEntry]]:
        """注册订阅者（SSE 流消费），返回 (sub_id, queue)。"""
        sub_id = self._next_sub_id
        self._next_sub_id += 1
        self._subs[sub_id] = asyncio.Queue()
        return sub_id, self._subs[sub_id]

    def unsubscribe(self, sub_id: int) -> None:
        self._subs.pop(sub_id, None)


class DailyFileSink:
    """按日文件落盘（serve-YYYYMMDD.log；同步 append + 线程锁，失败静默）。

    启动时清理 ``base_dir`` 下同前缀且修改时间早于 14 天的旧文件（失败静默）。
    """

    def __init__(self, base_dir: Path, *, prefix: str = "serve") -> None:
        self._base_dir = base_dir
        self._prefix = prefix
        self._lock = threading.Lock()
        self._current_day: str = ""
        self._path: Path | None = None
        try:
            self._base_dir.mkdir(parents=True, exist_ok=True)
            self._cleanup_expired()
        except OSError:
            pass

    def _file_for(self, day: str) -> Path:
        return self._base_dir / f"{self._prefix}-{day}.log"

    def _cleanup_expired(self) -> None:
        cutoff = datetime.now(UTC) - timedelta(days=MAX_FILE_AGE_DAYS)
        for path in self._base_dir.glob(f"{self._prefix}-*.log"):
            try:
                if datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) < cutoff:
                    path.unlink()
            except OSError:
                pass

    def write(self, entry: LogEntry) -> None:
        try:
            day = entry.ts[:10].replace("-", "")
            with self._lock:
                if day != self._current_day or self._path is None:
                    self._current_day = day
                    self._path = self._file_for(day)
                path = self._path
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(format_line(entry) + "\n")
        except OSError:
            pass  # 写失败静默：日志永不影响主流程


class FileSink:
    """固定路径追加落盘（headless 留档 ``runs/<HHmmss>-<sid8>.log`` 用）。

    同步 append + 线程锁，写失败静默（日志永不影响主流程）。
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    @property
    def path(self) -> Path:
        return self._path

    def write(self, entry: LogEntry) -> None:
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(format_line(entry) + "\n")
        except OSError:
            pass


__all__ = [
    "DailyFileSink",
    "FileSink",
    "LogEntry",
    "MAX_FILE_AGE_DAYS",
    "RunLog",
    "RunLogSink",
    "format_line",
]
