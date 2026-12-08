"""BackgroundTaskManager：会话内后台 shell 命令（T10，P1-15，F-54）。

本模块的「后台任务」指的是进程内存态的后台 shell 命令执行（``bg_*`` 句柄、
输出尾环形收集、kill），**不是**引擎委派任务的 worker_tasks 表（P1-16，
glossary §4），也不是 Plan 节点的 tasks 表——红线：F-54 纯内存不落 SQLite，
避免污染 tasks 表的 recover_orphans 语义。

约定：

- 进程级单例（hub + host 共用，``get_background_manager``）；进程退出由
  serve dispose（SessionService.close）调 ``kill_all`` 收口；
- spawn 直连 shell（不走 sandbox：后台执行沙箱明确拒绝——长驻进程的路径
  边界无法随会话 worktree 切换而收缩）；confirm 流不因后台模式放宽；
- 状态机 ``running→done|failed|killed``，``killed_by_user`` 优先（kill 后即使
  非零退出也终态 killed）；输出尾 50k 字符环形收集；每会话**完成**记录封顶
  30（超出淘汰最旧，running 不受影响）；
- 进程组清理：POSIX ``start_new_session`` + ``killpg(SIGKILL)``；Windows
  ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`` 后整树 ``taskkill /T /F``。
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

BackgroundStatus = Literal["running", "done", "failed", "killed"]

#: 输出尾环形上限（字符）
OUTPUT_TAIL_CHARS = 50_000
#: 每会话完成记录封顶
MAX_FINISHED_PER_SESSION = 30

_WINDOWS = sys.platform == "win32"
if _WINDOWS:
    import subprocess as _subprocess

    _WIN_FLAGS: int = (
        getattr(_subprocess, "DETACHED_PROCESS", 0x00000008)
        | getattr(_subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    )
else:
    _WIN_FLAGS = 0


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class BackgroundTask:
    """一条后台命令的内存态记录。"""

    id: str
    session_id: str
    command: str
    cwd: str
    description: str = ""
    status: BackgroundStatus = "running"
    exit_code: int | None = None
    killed_by_user: bool = False
    started_at: str = field(default_factory=_now)
    finished_at: str | None = None
    proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _tail: str = field(default="", repr=False)

    def append_output(self, chunk: str) -> None:
        self._tail += chunk
        # 2 倍水位截断，避免每次 append 都切片（O(n²)）
        if len(self._tail) > OUTPUT_TAIL_CHARS * 2:
            self._tail = self._tail[-OUTPUT_TAIL_CHARS:]

    def tail(self, limit: int = OUTPUT_TAIL_CHARS) -> str:
        return self._tail[-limit:]


class BackgroundTaskManager:
    """后台命令注册表 + 生命周期管理（进程内单例）。"""

    def __init__(self) -> None:
        self._tasks: dict[str, BackgroundTask] = {}

    # ── spawn / 输出收集 ──────────────────────────────────────────────────────

    async def spawn(
        self, *, session_id: str, command: str, cwd: str, description: str = ""
    ) -> BackgroundTask:
        """启动后台命令并挂输出收集协程；返回句柄（不等待完成）。"""
        task = BackgroundTask(
            id=f"bg_{uuid.uuid4().hex[:12]}",
            session_id=session_id,
            command=command,
            cwd=cwd,
            description=description,
        )
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=not _WINDOWS,
            creationflags=_WIN_FLAGS if _WINDOWS else 0,
        )
        task.proc = proc
        self._tasks[task.id] = task
        asyncio.ensure_future(self._collect(task))
        return task

    async def _collect(self, task: BackgroundTask) -> None:
        """持续收集 stdout/stderr 至尾环；进程退出后按退出码收敛终态。"""
        proc = task.proc
        if proc is None or proc.stdout is None or proc.stderr is None:  # pragma: no cover
            return

        async def read(stream: asyncio.StreamReader) -> None:
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    return
                task.append_output(chunk.decode("utf-8", "replace"))

        readers = [
            asyncio.ensure_future(read(proc.stdout)),
            asyncio.ensure_future(read(proc.stderr)),
        ]
        try:
            code = await proc.wait()
            await asyncio.gather(*readers, return_exceptions=True)
        except asyncio.CancelledError:
            for r in readers:
                r.cancel()
            raise
        if task.status == "running":
            task.status = "done" if code == 0 else "failed"
            task.exit_code = code
            task.finished_at = _now()
            self._evict(task.session_id)

    # ── 查询 / kill ───────────────────────────────────────────────────────────

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def list_for_session(self, session_id: str) -> list[BackgroundTask]:
        """该会话全部后台任务（创建序，含已完成）。"""
        return [t for t in self._tasks.values() if t.session_id == session_id]

    async def kill(self, task_id: str) -> bool:
        """用户 kill：进程组强杀，终态 killed（killed_by_user 优先）。"""
        task = self._tasks.get(task_id)
        if task is None or task.status != "running":
            return False
        task.killed_by_user = True
        await _kill_process(task.proc)
        task.status = "killed"
        task.finished_at = _now()
        self._evict(task.session_id)
        return True

    async def kill_all(self) -> int:
        """杀掉全部 running 任务（serve dispose 收口），返回数量。"""
        running = [t for t in self._tasks.values() if t.status == "running"]
        for task in running:
            await self.kill(task.id)
        return len(running)

    def _evict(self, session_id: str) -> None:
        """每会话完成记录封顶 30：淘汰最旧的终态记录，running 不受影响。"""
        finished = [
            t
            for t in self._tasks.values()
            if t.session_id == session_id and t.status != "running"
        ]
        overflow = len(finished) - MAX_FINISHED_PER_SESSION
        if overflow <= 0:
            return
        finished.sort(key=lambda t: t.finished_at or t.started_at)
        for t in finished[:overflow]:
            self._tasks.pop(t.id, None)


async def _kill_process(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    if _WINDOWS:
        # Windows 无进程组 killpg：整树 taskkill（后台命令经 shell 启动有子进程）
        proc2 = await asyncio.create_subprocess_exec(
            "taskkill", "/T", "/F", "/PID", str(proc.pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await proc2.wait()
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


# ── 进程级单例（hub + host 共用）──────────────────────────────────────────────

_manager: BackgroundTaskManager | None = None


def get_background_manager() -> BackgroundTaskManager:
    global _manager
    if _manager is None:
        _manager = BackgroundTaskManager()
    return _manager


def reset_background_manager() -> None:
    """测试用：重置单例（kill_all 由调用方先收口）。"""
    global _manager
    _manager = None


__all__ = [
    "BACKGROUND_STATUS_VALUES",
    "BackgroundStatus",
    "BackgroundTask",
    "BackgroundTaskManager",
    "get_background_manager",
    "reset_background_manager",
]

#: 合法状态集（host 端点校验用）
BACKGROUND_STATUS_VALUES = ("running", "done", "failed", "killed")
