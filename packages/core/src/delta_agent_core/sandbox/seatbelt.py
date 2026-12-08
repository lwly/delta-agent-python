"""Seatbelt 沙箱执行器（macOS 原生 sandbox-exec）—— **默认隔离后端**。

- 零安装、免 daemon：macOS 自带 ``/usr/bin/sandbox-exec``，探测 = 平台判断 +
  文件存在性（不 spawn）
- 隔离模型：``(deny default)`` + 白名单 —— 读全放行、写仅限 项目工作区(realpath)
  + 系统临时目录 + /dev，network=none 时 ``(deny network*)``；
  内存/CPU/pids 上限 Seatbelt 不支持（与 docker 的能力差异，进文档）
- **路径必须用 realpath**：macOS 的 /tmp、/var 是软链（→ /private/tmp、
  /private/var），Seatbelt 按真实路径匹配
- 复用 ``DockerCli`` 端口形状（exec/execSync + 超时 + abort），
  测试可直接注入 FakeDockerCli；生产用 ``real_seatbelt_cli``
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .args import relative_cwd_of
from .config import assert_safe_workspace_root, realpath_or
from .docker_cli import AbortEvent, DockerCli, DockerResult, StderrLineSink  # noqa: F401 — StderrLineSink 供调用方引用
from .types import (
    PROBE_TTL_MS,
    ResolvedSandboxConfig,
    SandboxBadge,
    SandboxConfig,
    SandboxExecResult,
    SandboxMeta,
    SandboxMode,
    SandboxPathError,
    SandboxProbeResult,
    SandboxRunOptions,
)

#: macOS 自带的 Seatbelt 前端（自 macOS 12 起固定在此路径）
SEATBELT_EXEC = "/usr/bin/sandbox-exec"


# ── Profile 生成（纯函数，可表驱动单测）────────────────────────────────────


@dataclass
class SeatbeltProfileSpec:
    #: 项目工作区**真实路径**（调用方先 realpath_or；内部再校验一次防软链穿透）
    project_root: str
    #: 可写临时区**真实路径**（缺省 realpath(tempdir)）
    tmp_root: str | None = None
    network: str = "none"


def build_seatbelt_profile(spec: SeatbeltProfileSpec) -> str:
    """生成 SBPL profile 文本（白名单基线）。

    硬约束：``(deny default)`` 打头；写入范围 = 项目工作区 + 系统临时目录 +
    /dev 基础设备（HOME **不可写**）；路径里出现引号/换行会破坏 SBPL 语法 → 抛错。
    """
    project_root = realpath_or(spec.project_root)
    tmp_root = realpath_or(spec.tmp_root or tempfile.gettempdir())
    for label, p in (("projectRoot", project_root), ("tmpRoot", tmp_root)):
        if re.search(r'["\n\r]', p):
            raise SandboxPathError(
                f"sandbox 配置不允许 {label} 含引号或换行（Seatbelt profile 注入防护）: {p}"
            )
    network_rule = "(deny network*)" if spec.network == "none" else "(allow network*)"
    return "\n".join(
        [
            "(version 1)",
            "; delta-agent-py F-30 seatbelt 沙箱（自动生成，勿手改）",
            "(deny default)",
            "(allow file-read*)",
            "(allow process-exec*)",
            "(allow process-fork)",
            "(allow sysctl-read)",
            "(allow mach-lookup)",
            "(allow system-socket)",
            "(allow file-write*",
            f'  (subpath "{project_root}")',
            f'  (subpath "{tmp_root}")',
            '  (subpath "/dev/null")',
            '  (subpath "/dev/urandom")',
            '  (subpath "/dev/random"))',
            network_rule,
            "",
        ]
    )


def seatbelt_argv(profile_path: str, command: str) -> list[str]:
    """Seatbelt 执行的 argv（不含可执行文件本身，与 DockerCli 端口口径一致）。"""
    return ["-f", profile_path, "/bin/sh", "-c", command]


# ── 探测（存在性检查，不 spawn）────────────────────────────────────────────


def classify_seatbelt_probe(
    platform: str, executable_exists: bool | None = None
) -> SandboxProbeResult:
    """Seatbelt 探测分类（纯函数）。sandbox-exec 是 rootless 系统组件，存在即可用。"""
    if platform != "darwin":
        return SandboxProbeResult(
            available=False,
            reason="cli_missing",
            detail=(
                f"Seatbelt 仅 macOS 提供（当前 {platform}）："
                '改用 docker 后端（.delta-py/sandbox.json → {"mode":"docker"}）或 fallback 配置'
            ),
        )
    if executable_exists is False:
        return SandboxProbeResult(
            available=False,
            reason="cli_missing",
            detail=f"未找到 {SEATBELT_EXEC}（macOS 自带，通常不会缺失）",
        )
    return SandboxProbeResult(available=True, detail="sandbox-exec 可用（macOS 自带）")


class SeatbeltProbe:
    """30s TTL 的存在性探测缓存（口径与 DockerProbe 一致：peek 只读、get 支持 force）。"""

    def __init__(
        self,
        *,
        ttl_ms: int | None = None,
        now: Any = None,
        platform: str | None = None,
    ) -> None:
        self._ttl_ms = ttl_ms or PROBE_TTL_MS
        self._now = now or time.time
        self._platform = platform
        self._last: SandboxProbeResult | None = None

    def peek(self) -> SandboxProbeResult | None:
        return self._last

    def invalidate(self) -> None:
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
                probed_at=cached.probed_at,
                from_cache=True,
            )
        platform = self._platform or _platform_name()
        base = classify_seatbelt_probe(platform, executable_exists=os.path.exists(SEATBELT_EXEC))
        r = SandboxProbeResult(
            available=base.available,
            reason=base.reason,
            detail=base.detail,
            probed_at=self._now(),
            from_cache=False,
        )
        self._last = r
        return r


def _platform_name() -> str:
    import platform as _platform

    return _platform.system().lower()


class RealSeatbeltCli:
    """真实 Seatbelt CLI 端口：``spawn(SEATBELT_EXEC, args, shell=False)``，env 全量继承。"""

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
                SEATBELT_EXEC,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=cwd,
            )
        except Exception as exc:  # noqa: BLE001 — sandbox-exec 缺失等收敛为 code=-1
            return DockerResult(code=-1, stdout="", stderr=str(exc), timed_out=False)

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []

        async def read(stream: asyncio.StreamReader | None, sink: list[str]) -> None:
            if stream is None:  # pragma: no cover
                return
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    return
                sink.append(chunk.decode("utf-8", "replace"))

        stdout_task = asyncio.ensure_future(read(proc.stdout, stdout_parts))
        stderr_task = asyncio.ensure_future(read(proc.stderr, stderr_parts))
        comm = asyncio.ensure_future(proc.wait())
        abort_task = asyncio.ensure_future(abort.wait()) if abort is not None else None
        wait_set: set[asyncio.Future[Any]] = {comm}
        if abort_task is not None:
            wait_set.add(abort_task)
        timed_out = False
        done, _ = await asyncio.wait(
            wait_set,
            timeout=(timeout_ms / 1000 if timeout_ms else None),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if comm not in done:
            timed_out = abort_task is None or abort_task not in done
            try:
                proc.kill()
            except ProcessLookupError:  # pragma: no cover
                pass
            await proc.wait()
        stdout_task.cancel()
        stderr_task.cancel()
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        return DockerResult(
            code=proc.returncode,
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            timed_out=timed_out,
        )

    def exec_sync(self, args: list[str], timeout_ms: int = 2_000) -> DockerResult:
        """Seatbelt 无容器清理需求（进程随命令结束）；同步端口仅为满足接口形状。"""
        return DockerResult(
            code=None, stdout="", stderr="real_seatbelt_cli.exec_sync 不应被调用", timed_out=False
        )


real_seatbelt_cli = RealSeatbeltCli()


# ── 执行器 ─────────────────────────────────────────────────────────────────


class SeatbeltExecutor:
    """macOS sandbox-exec 执行器（profile 懒落盘，同一 runtime 只写一次）。"""

    mode: SandboxMode = "seatbelt"

    def __init__(
        self,
        resolved: ResolvedSandboxConfig,
        project_root: str,
        *,
        cli: DockerCli | None = None,
        profile_root: str | None = None,
        platform: str | None = None,
        on_debug_argv: Any = None,
        on_warning: Any = None,
        now: Any = None,
    ) -> None:
        self.resolved = resolved
        self.cli = cli or real_seatbelt_cli
        self.project_root = realpath_or(project_root)
        self.profile_root = profile_root
        self.platform = platform
        self.on_debug_argv = on_debug_argv
        self.on_warning = on_warning
        self._now = now or time.time
        self.probe_cache = SeatbeltProbe(now=now, platform=platform)
        self._profile_path: str | None = None

    @property
    def config(self) -> SandboxConfig:
        return self.resolved.config

    def resolve_config(self) -> SandboxConfig:
        return self.config

    async def probe_backend(self, force: bool = False) -> SandboxProbeResult:
        return await self.probe_cache.get(force)

    async def probe(self, force: bool = False) -> SandboxProbeResult:
        return await self.probe_backend(force)

    def peek(self) -> SandboxProbeResult | None:
        return self.probe_cache.peek()

    def badge(self) -> SandboxBadge:
        cached = self.probe_cache.peek()
        badge = SandboxBadge(mode="seatbelt", network=self.config.network)
        if cached is not None:
            badge.available = cached.available
        return badge

    async def run(self, command: str, opts: SandboxRunOptions) -> SandboxExecResult:
        cfg = self.config
        # ① 工作区守卫（与 DockerExecutor 同语义：在任何子进程之前拒绝）
        assert_safe_workspace_root(self.project_root)
        relative_cwd_of(self.project_root, opts.cwd)

        profile_path = self._ensure_profile(cfg.network)
        argv = seatbelt_argv(profile_path, command)
        if self.on_debug_argv is not None:
            self.on_debug_argv(argv)

        started = self._now()
        r = await self.cli.exec(argv, timeout_ms=opts.timeout_ms, abort=opts.abort, cwd=opts.cwd)
        ms = self._now() - started
        return SandboxExecResult(
            code=r.code,
            stdout=r.stdout,
            stderr=r.stderr,
            timed_out=r.timed_out,
            hints=build_seatbelt_hints(r, cfg),
            sandbox=SandboxMeta(
                mode="seatbelt",
                network=cfg.network,
                profile=profile_path,
                exit_code=r.code,
                ms=ms,
                pulled=False,
            ),
        )

    def _ensure_profile(self, network: str) -> str:
        """生成并落盘本会话 profile（同一 runtime 只写一次；失败抛错 → 走降级链）。"""
        if self._profile_path:
            return self._profile_path
        root = self.profile_root or os.path.join(tempfile.gettempdir(), "delta-sbx")
        digest = hashlib.sha256(f"{self.project_root}\n{network}".encode()).hexdigest()[:12]
        dir_path = Path(root) / digest
        dir_path.mkdir(parents=True, exist_ok=True)
        path = dir_path / "profile.sb"
        path.write_text(
            build_seatbelt_profile(
                SeatbeltProfileSpec(project_root=self.project_root, network=network)
            ),
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
        self._profile_path = str(path)
        return str(path)


def build_seatbelt_hints(r: DockerResult, cfg: SandboxConfig) -> list[str]:
    """Seatbelt 失败后的附加诊断（只做**失败后**分类，不做预判拦截）。"""
    hints: list[str] = []
    stderr = r.stderr or ""
    if cfg.network == "none" and (
        r.code in (6, 7)
        or re.search(
            r"ENOTFOUND|ECONNREFUSED|EAI_AGAIN|network|registry|getaddrinfo", stderr, re.IGNORECASE
        )
    ):
        hints.append(
            "[sandbox] network=none 下网络被 Seatbelt 拒绝。若该命令确需联网："
            "加 --sandbox-network bridge，"
            '或设置 .delta-py/sandbox.json {"network":"bridge"}'
        )
    if r.code not in (0, None) and re.search(
        r"Operation not permitted|EPERM", stderr, re.IGNORECASE
    ):
        hints.append(
            "[sandbox] Seatbelt 白名单拒绝了某操作（写仅限项目工作区/临时目录，网络按配置）。"
            "调试可临时用 --sandbox local 对比是否为沙箱所致"
        )
    return hints


__all__ = [
    "SEATBELT_EXEC",
    "SeatbeltExecutor",
    "SeatbeltProbe",
    "SeatbeltProfileSpec",
    "RealSeatbeltCli",
    "build_seatbelt_hints",
    "build_seatbelt_profile",
    "classify_seatbelt_probe",
    "real_seatbelt_cli",
    "seatbelt_argv",
]
