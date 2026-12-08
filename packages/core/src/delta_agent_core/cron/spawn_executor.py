"""cron 任务执行 = spawn 子进程隔离（T13，P1-08）。

本模块的「执行」指的是派生独立 ``delta-py run ... --json`` 子进程（完整重装
配置、复用 headless 退出码协议 0–5），不是在调度进程内直接驱动引擎。

口径：

- argv 为**有序数组**（禁 shell 拼接）；``build_argv`` 为纯函数便于逐段断言；
- permission=yolo 按 T03 双 flag 口径：``--permission yolo`` + ``--yolo``；
- 子进程超时强杀（默认 1h），stdout/stderr 丢弃（结果只看退出码，报告已在
  子进程会话内落库）。
"""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass

from .store import CronJob

#: 子进程默认超时（秒）
DEFAULT_TIMEOUT_S = 3600.0


def cli_command_prefix() -> list[str]:
    """delta-py CLI 启动前缀（同解释器 ``python -m``，不依赖 PATH）。"""
    return [sys.executable, "-m", "delta_agent_cli"]


def build_argv(job: CronJob, prefix: list[str] | None = None) -> list[str]:
    """构造子进程 argv（纯函数；yolo 双 flag；--max-cost 有值才带）。"""
    argv = list(prefix if prefix is not None else cli_command_prefix())
    argv += ["run", job.prompt, "--json"]
    if job.max_cost_usd is not None:
        argv += ["--max-cost", str(job.max_cost_usd)]
    if job.permission == "yolo":
        argv += ["--permission", "yolo", "--yolo"]
    elif job.permission in ("plan", "default"):
        argv += ["--permission", job.permission]
    return argv


@dataclass
class SpawnOutcome:
    """一次子进程执行结果。"""

    exit_code: int
    duration_ms: int
    timed_out: bool = False


class SpawnExecutor:
    """spawn ``delta-py run`` 子进程执行器。

    ``prefix`` 供测试/嵌入环境替换命令前缀；``timeout_s`` 超时强杀。
    """

    def __init__(
        self,
        prefix: list[str] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.prefix = prefix if prefix is not None else cli_command_prefix()
        self.timeout_s = timeout_s

    async def spawn(self, job: CronJob) -> SpawnOutcome:
        argv = build_argv(job, prefix=self.prefix)
        started = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=job.cwd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        timed_out = False
        try:
            exit_code = await asyncio.wait_for(proc.wait(), timeout=self.timeout_s)
        except TimeoutError:
            timed_out = True
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            exit_code = await proc.wait()
        duration_ms = int((time.monotonic() - started) * 1000)
        return SpawnOutcome(exit_code=exit_code, duration_ms=duration_ms, timed_out=timed_out)


__all__ = ["DEFAULT_TIMEOUT_S", "SpawnExecutor", "SpawnOutcome", "build_argv", "cli_command_prefix"]
