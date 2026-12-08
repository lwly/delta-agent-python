"""Docker 可用性探测（T12，对齐 TS probe.ts）。

关键点：

1. **必须打 Server 端**：``docker version --format {{.Server.Version}}``。
   本机 CLI 有、daemon 未运行时，只看 Client 版本会误判「可用」。
2. 四类原因的判定顺序不可调换：先超时、再找不到 CLI，最后才判 daemon。
3. ``DockerProbe`` 提供 30s TTL 缓存 + 单飞（并发 get 共享同一个协程）。
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from .docker_cli import DockerCli, DockerResult
from .types import PROBE_TIMEOUT_MS, PROBE_TTL_MS, SandboxProbeResult

PROBE_ARGS = ("version", "--format", "{{.Server.Version}}")


def probe_argv() -> list[str]:
    """探测器使用的 argv（测试逐元素断言，防止有人改成只打 Client 版本）。"""
    return list(PROBE_ARGS)


def classify_probe_result(r: DockerResult, timed_out_from_cli: bool = False) -> SandboxProbeResult:
    """结果分类（纯函数，表驱动单测；顺序即判定优先级）。"""
    stderr = r.stderr or ""
    stdout = r.stdout or ""

    # 1) 超时（daemon 无响应）
    if timed_out_from_cli or r.timed_out:
        return SandboxProbeResult(
            available=False,
            reason="timeout",
            detail=f"docker version {PROBE_TIMEOUT_MS / 1000:g}s 未返回（daemon 疑似无响应）",
        )

    # 2) 找不到 docker 命令（spawn ENOENT / exit 127 + not found）
    if r.code == -1 or re.search(r"ENOENT|not found|not recognized", stderr, re.IGNORECASE):
        return SandboxProbeResult(
            available=False, reason="cli_missing", detail="未找到 docker 命令（PATH 中不存在）"
        )

    # 3) 访问 daemon socket 被拒
    if re.search(
        r"permission denied|EACCES|Got permission denied while trying to connect",
        stderr,
        re.IGNORECASE,
    ):
        return SandboxProbeResult(
            available=False,
            reason="permission_denied",
            detail="访问 daemon socket 被拒（需加入 docker 组或修 socket 权限）",
        )

    # 4) 可用：退出码 0 且拿到了形如 28.5.1 的 Server 版本
    if r.code == 0 and re.match(r"^\d+\.\d+", stdout.strip()):
        version = stdout.strip()
        return SandboxProbeResult(
            available=True, server_version=version, detail=f"Server 版本 {version}"
        )

    # 5) 退出码 0 但 Server 版本为空 —— 只拿到了 Client 信息
    if r.code == 0:
        return SandboxProbeResult(
            available=False, reason="daemon_down", detail="Server 版本为空（只拿到了 Client 信息）"
        )

    # 6) daemon 未运行（CLI 装好、daemon 未启动）
    if re.search(
        r"Cannot connect to the Docker daemon|Is the docker daemon running|error during connect"
        r"|connection refused|dockerDesktopLinuxEngine|The system cannot find the file specified",
        stderr,
        re.IGNORECASE,
    ):
        return SandboxProbeResult(
            available=False,
            reason="daemon_down",
            detail=f"daemon 未运行（docker version 退出码 {r.code}）",
        )

    # 7) 兜底：未知失败一律按 daemon 不可用处理（fail-closed）
    first_line = stderr.splitlines()[0].strip() if stderr.splitlines() else ""
    return SandboxProbeResult(
        available=False,
        reason="daemon_down",
        detail=f"docker version 退出码 {r.code}：{first_line[:200]}",
    )


async def probe_docker(
    cli: DockerCli,
    *,
    timeout_ms: int | None = None,
    now: Any = None,
) -> SandboxProbeResult:
    """单次探测（不走缓存）。``now`` 为可注入时钟（测试用）。"""
    clock = now or time.time
    r = await cli.exec(probe_argv(), timeout_ms=timeout_ms or PROBE_TIMEOUT_MS)
    base = classify_probe_result(r, r.timed_out)
    return SandboxProbeResult(
        available=base.available,
        reason=base.reason,
        detail=base.detail,
        server_version=base.server_version,
        probed_at=clock(),
        from_cache=False,
    )


class DockerProbe:
    """带 TTL + 单飞的探测缓存（每个 runtime 一个实例）。

    ``peek()`` 只读缓存、绝不触发探测（确认卡徽标用）。
    """

    def __init__(
        self,
        cli: DockerCli,
        *,
        ttl_ms: int | None = None,
        timeout_ms: int | None = None,
        now: Any = None,
    ) -> None:
        self._cli = cli
        self._ttl_ms = ttl_ms or PROBE_TTL_MS
        self._timeout_ms = timeout_ms
        self._now = now or time.time
        self._last: SandboxProbeResult | None = None
        self._inflight: asyncio.Task[SandboxProbeResult] | None = None

    def peek(self) -> SandboxProbeResult | None:
        """只读缓存（不看 TTL：过期值也只是「上次已知」，足以渲染徽标）。"""
        return self._last

    def invalidate(self) -> None:
        """「启动好了，重试」入口：下次 get() 一定重新探测。"""
        self._last = None

    async def get(self, force: bool = False) -> SandboxProbeResult:
        cached = self._last
        if (
            not force
            and cached is not None
            and self._now() - cached.probed_at < self._ttl_ms / 1000
        ):
            return SandboxProbeResult(
                available=cached.available,
                reason=cached.reason,
                detail=cached.detail,
                server_version=cached.server_version,
                probed_at=cached.probed_at,
                from_cache=True,
            )
        # 单飞：并发 get() 共享同一个协程（一轮多工具并行只探一次）
        if self._inflight is not None:
            return await self._inflight
        task = asyncio.ensure_future(
            probe_docker(self._cli, timeout_ms=self._timeout_ms, now=self._now)
        )
        self._inflight = task

        def _settle(t: asyncio.Task[SandboxProbeResult]) -> None:
            if self._inflight is task:
                self._inflight = None
            if t.exception() is None:
                self._last = t.result()

        task.add_done_callback(_settle)
        return await task


__all__ = ["DockerProbe", "classify_probe_result", "probe_argv", "probe_docker"]
