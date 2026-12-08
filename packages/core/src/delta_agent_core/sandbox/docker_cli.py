"""``DockerCli`` —— 可测试性架构的核心端口（T12，对齐 TS docker-cli.ts）。

全部容器逻辑（探测判定、argv 组装、清理序列、降级决策）都跑在这个端口之上，
因此「没有 Docker daemon 的机器」也能 100% 单测：测试注入 FakeDockerCli，
生产用 ``real_docker_cli``。

硬约束：

- ``exec`` 走 ``create_subprocess_exec('docker', *args)`` —— 永不 shell 解释（argv 即契约）
- 清理路径只用 ``exec_sync``（短超时 + 绝不抛异常），不会被挂起的协程拖住
- 子进程 env 去掉指向远端 daemon 的 ``DOCKER_HOST``（本特性只连本机 daemon）
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

StderrLineSink = Callable[[str], None]
AbortEvent = Any  # asyncio.Event（类型放宽避免与 tools 层互相依赖）


@dataclass
class DockerResult:
    code: int | None
    stdout: str
    stderr: str
    timed_out: bool


@runtime_checkable
class DockerCli(Protocol):
    """执行端口（探测、inspect、pull、docker run 本体 + 同步清理路径）。"""

    def exec(
        self,
        args: list[str],
        *,
        timeout_ms: int | None = None,
        abort: AbortEvent | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        on_stderr_line: StderrLineSink | None = None,
    ) -> Awaitable[DockerResult]: ...

    def exec_sync(self, args: list[str], timeout_ms: int = 2_000) -> DockerResult: ...


def _is_remote_docker_host(value: str) -> bool:
    return re.match(r"^(tcp|ssh|http|https)://", value.strip(), re.IGNORECASE) is not None


def local_docker_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """子进程环境：去掉指向远端 daemon 的 ``DOCKER_HOST``（本机 unix/npipe 保留）。

    其余变量原样继承 —— ``-e NAME`` 形式的 env 透传依赖它。
    """
    out = dict(os.environ if env is None else env)
    host = out.get("DOCKER_HOST")
    if host and _is_remote_docker_host(host):
        out.pop("DOCKER_HOST", None)
    return out


class RealDockerCli:
    """默认实现：``spawn('docker', args, shell=False)`` —— shell 恒为关闭。"""

    async def exec(
        self,
        args: list[str],
        *,
        timeout_ms: int | None = None,
        abort: AbortEvent | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        on_stderr_line: StderrLineSink | None = None,
    ) -> DockerResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=local_docker_env(env),
                cwd=cwd,
            )
        except Exception as exc:  # noqa: BLE001 — docker 不存在等收敛为 code=-1
            return DockerResult(code=-1, stdout="", stderr=str(exc), timed_out=False)

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        stderr_buffer = ""

        async def read(stream: asyncio.StreamReader | None, sink: list[str]) -> None:
            if stream is None:  # pragma: no cover — PIPE 必有
                return
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")
                sink.append(text)

        async def read_stderr_lines() -> None:
            if proc.stderr is None:  # pragma: no cover
                return
            nonlocal stderr_buffer
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")
                stderr_parts.append(text)
                if on_stderr_line is not None:
                    stderr_buffer += text
                    lines = (
                        stderr_buffer.split("\r\n")
                        if "\r\n" in stderr_buffer
                        else stderr_buffer.split("\n")
                    )
                    stderr_buffer = lines.pop()
                    for line in lines:
                        if line.strip() != "":
                            on_stderr_line(line)

        stdout_task = asyncio.ensure_future(read(proc.stdout, stdout_parts))
        stderr_task = asyncio.ensure_future(read_stderr_lines())
        comm = asyncio.ensure_future(proc.wait())
        abort_task = asyncio.ensure_future(abort.wait()) if abort is not None else None
        wait_set: set[asyncio.Future[Any]] = {comm}
        if abort_task is not None:
            wait_set.add(abort_task)
        timed_out = False
        try:
            done, _ = await asyncio.wait(
                wait_set,
                timeout=(timeout_ms / 1000 if timeout_ms else None),
                return_when=asyncio.FIRST_COMPLETED,
            )
        except Exception:  # noqa: BLE001 — wait 异常按一般失败收敛
            done = set()

        if comm not in done:
            # 超时或 abort：强杀（abort ≠ timeout 口径与本地 run_shell 一致）
            timed_out = abort_task not in (done or set())
            try:
                proc.kill()
            except ProcessLookupError:  # pragma: no cover — 已退出
                pass
            await proc.wait()
        elif abort_task is not None and abort_task in done:
            # abort 触发：已标记，强杀
            try:
                proc.kill()
            except ProcessLookupError:  # pragma: no cover
                pass
            await proc.wait()

        stdout_task.cancel()
        stderr_task.cancel()
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        stdout = "".join(stdout_parts)
        stderr = "".join(stderr_parts)
        if on_stderr_line is not None and stderr_buffer.strip() != "":
            on_stderr_line(stderr_buffer)
        return DockerResult(code=proc.returncode, stdout=stdout, stderr=stderr, timed_out=timed_out)

    def exec_sync(self, args: list[str], timeout_ms: int = 2_000) -> DockerResult:
        """同步执行：**清理路径专用**（短超时 + 绝不抛异常）。"""
        try:
            r = subprocess.run(  # noqa: S603 — argv 有序数组，无 shell
                ["docker", *args],
                capture_output=True,
                timeout=timeout_ms / 1000,
                env=local_docker_env(),
            )
            return DockerResult(
                code=r.returncode,
                stdout=r.stdout.decode("utf-8", "replace"),
                stderr=r.stderr.decode("utf-8", "replace"),
                timed_out=False,
            )
        except subprocess.TimeoutExpired as exc:
            out = (
                (exc.stdout or b"").decode("utf-8", "replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            err = (
                (exc.stderr or b"").decode("utf-8", "replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            return DockerResult(code=None, stdout=out, stderr=err, timed_out=True)
        except Exception as exc:  # noqa: BLE001 — 清理路径绝不抛异常
            return DockerResult(code=None, stdout="", stderr=str(exc), timed_out=False)


real_docker_cli = RealDockerCli()


__all__ = ["DockerCli", "DockerResult", "RealDockerCli", "local_docker_env", "real_docker_cli"]
