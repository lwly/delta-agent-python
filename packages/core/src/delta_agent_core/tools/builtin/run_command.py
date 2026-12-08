"""run_command：项目内 shell 命令执行（danger: confirm，全局并发 2）。

超时与 abort（ctx.abort，对齐 TS AbortSignal）均以进程组 SIGKILL 收尾
（``start_new_session``），避免孙进程持有 stdout 管道导致 communicate 永不返回。
"""

from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX
from .common import coerce_bool, coerce_int

DEFAULT_CMD_TIMEOUT_MS = 120_000
MAX_TIMEOUT_MS = 600_000
#: stdout 截断上限（E-3 口径：10k 字符 ≈ 3.3k tokens）
MAX_CMD_OUTPUT = 10_000
MAX_STDERR_CHARS = 4_000
#: 后台模式单次回喂的输出截断（尾环本身 50k，Observation 只取一小段）
MAX_BG_PREVIEW = 2_000


@dataclass
class ShellOutcome:
    code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    aborted: bool = False


def trim_output(r: ShellOutcome) -> str:
    """输出截断与退出码尾巴（对齐 TS trimOutput 历史口径，一字不改）。"""
    parts: list[str] = []
    stdout = r.stdout
    if len(stdout) > MAX_CMD_OUTPUT:
        stdout = stdout[:MAX_CMD_OUTPUT] + "\n...[stdout truncated]"
    if stdout:
        parts.append(stdout)
    if r.stderr:
        stderr = (
            r.stderr[:MAX_STDERR_CHARS] + "\n...[stderr truncated]"
            if len(r.stderr) > MAX_STDERR_CHARS
            else r.stderr
        )
        parts.append(stderr)
    tail = "\n[command timed out]" if r.timed_out else f"\n[exit code: {r.code}]"
    return "\n".join(parts) + tail


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def run_shell(command: str, cwd: str, timeout_ms: int, abort: asyncio.Event) -> ShellOutcome:
    """经 ``/bin/sh -c`` 执行命令；超时或 abort 时进程组强杀并收集已有输出。"""
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as e:
        return ShellOutcome(code=None, stdout="", stderr=str(e))
    comm = asyncio.ensure_future(proc.communicate())
    abort_wait = asyncio.ensure_future(abort.wait())
    done, _ = await asyncio.wait(
        {comm, abort_wait},
        timeout=timeout_ms / 1000,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if comm in done:
        abort_wait.cancel()
        stdout, stderr = comm.result()
        return ShellOutcome(
            code=proc.returncode,
            stdout=stdout.decode("utf-8", "replace"),
            stderr=stderr.decode("utf-8", "replace"),
        )
    # 超时或 abort：进程组强杀；killpg 后管道关闭，communicate 立即返回
    _kill_group(proc)
    aborted = abort_wait in done and abort.is_set()
    abort_wait.cancel()
    try:
        stdout, stderr = await asyncio.wait_for(comm, timeout=5.0)
    except TimeoutError:
        comm.cancel()
        stdout, stderr = b"", b""
    return ShellOutcome(
        code=proc.returncode if not aborted else None,
        stdout=stdout.decode("utf-8", "replace"),
        stderr=stderr.decode("utf-8", "replace"),
        timed_out=not aborted,
        aborted=aborted,
    )


class RunCommandTool(AgentTool):
    name = "run_command"
    description = "在项目目录中执行 shell 命令。高危工具：默认需要用户确认。"
    schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "cwd": {
                "type": "string",
                "description": "relative directory to run in (default project root)",
            },
            "timeout": {
                "type": "number",
                "description": "timeout in ms (default 120000, max 600000)",
            },
            "run_in_background": {
                "type": "boolean",
                "description": (
                    "run in background (F-54): returns a bg_* handle immediately;"
                    " poll output with task_output"
                ),
            },
            "description": {
                "type": "string",
                "description": "short description of the command (background mode)",
            },
        },
        "required": ["command"],
    }
    danger = "confirm"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        command = str(args.get("command", ""))
        if not command.strip():
            return fail("command is empty")
        try:
            cwd = SANDBOX.assert_inside(Path(ctx.project_root), Path(str(args.get("cwd", "."))))
        except SandboxError as e:
            return fail(str(e))
        if coerce_bool(args.get("run_in_background")):
            # F-30：沙箱模式下不走后台（v1 限制，对齐 TS exec.ts 设计 §5）
            if ctx.sandbox is not None:
                return fail(
                    "沙箱模式下暂不支持后台执行（run_in_background），请同步运行或关闭沙箱",
                    "background_unsupported_in_sandbox",
                )
            return await self._spawn_background(command, str(cwd), args, ctx)
        timeout = min(
            MAX_TIMEOUT_MS,
            coerce_int(args.get("timeout"), ctx.default_timeout_ms or DEFAULT_CMD_TIMEOUT_MS),
        )
        sandbox = ctx.sandbox
        if sandbox is not None:
            return await self._via_sandbox(command, str(cwd), timeout, sandbox, ctx)
        outcome = await run_shell(command, str(cwd), timeout, ctx.abort)
        if outcome.aborted:
            return fail("命令已被中止（abort 信号）", "aborted")
        text = trim_output(outcome)
        succeeded = outcome.code == 0 and not outcome.timed_out
        return ok(text) if succeeded else fail(text)

    async def _via_sandbox(
        self,
        command: str,
        cwd: str,
        timeout: int,
        sandbox: Any,
        ctx: ToolContext,
    ) -> ToolResult:
        """F-30：``ctx.sandbox.run()`` 后端（Local/Docker/Seatbelt/Runtime 同接口）。

        - denied 直接回传 diagnostic（不走 trimOutput）
        - 其余沿用 trimOutput + hints；Z1/Z3：只有显式启用或隔离模式才有 meta.sandbox
        """
        from ...sandbox.types import SandboxRunOptions

        r = await sandbox.run(
            command, SandboxRunOptions(cwd=cwd, timeout_ms=timeout, abort=ctx.abort)
        )
        if r.denied:
            return fail(r.diagnostic or "[sandbox] 命令未执行")
        outcome = ShellOutcome(code=r.code, stdout=r.stdout, stderr=r.stderr, timed_out=r.timed_out)
        text = trim_output(outcome)
        if r.hints:
            text += "\n" + "\n".join(r.hints)
        meta = {"sandbox": r.sandbox.as_dict()} if r.sandbox is not None else None
        succeeded = r.code == 0 and not r.timed_out
        if succeeded:
            return ok(text, meta=meta)
        return fail(text)

    async def _spawn_background(
        self, command: str, cwd: str, args: dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """F-54 后台模式：立即返回 ``bg_*`` 句柄，confirm 流不放宽（danger 不变）。"""
        from ...session.background import get_background_manager

        manager = ctx.background or get_background_manager()
        task = await manager.spawn(
            session_id=ctx.session_id,
            command=command,
            cwd=cwd,
            description=str(args.get("description", "")),
        )
        timeout_note = ""
        if args.get("timeout") is not None:
            timeout_note = (
                "\n注意：timeout 参数对后台模式无效（后台任务不超时，可随时用 kill 收口）。"
            )
        preview = task.tail(MAX_BG_PREVIEW)
        text = (
            f"后台任务已启动: {task.id}\n"
            f"命令: {command}\n"
            f"用 task_output 工具查询输出；会话结束后台任务将被收口。{timeout_note}"
        )
        if preview:
            text += f"\n--- 初始输出 ---\n{preview}"
        return ok(text, meta={"id": task.id})
