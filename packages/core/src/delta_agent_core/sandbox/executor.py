"""执行器（T12，对齐 TS executor.ts）：

- ``LocalExecutor``：直接复用 ``run_shell``（同一函数，不复制截断逻辑）
- ``DockerExecutor``：唯一挂载 + 加固基线 + 独立 pull 超时 + 同步清理路径

策略与机制分离：``run_command`` 只调 ``ctx.sandbox.run()``；
测试可注入裸执行器断言 argv，也可注入 ``SandboxRuntime`` 断言降级决策。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .args import (
    DockerRunSpec,
    build_docker_run_args,
    container_name,
    passthrough_env_names,
    redact_argv,
    relative_cwd_of,
)
from .config import assert_safe_workspace_root, realpath_or
from .docker_cli import DockerCli, DockerResult
from .types import (
    LABELS_CREATED,
    GcResult,
    PullResult,
    ResolvedSandboxConfig,
    SandboxBadge,
    SandboxConfig,
    SandboxExecResult,
    SandboxMeta,
    SandboxMode,
    SandboxNotice,
    SandboxProbeResult,
    SandboxRunOptions,
    SandboxUnavailableError,
)

IMAGE_INSPECT_TIMEOUT_MS = 5_000
CLEANUP_TIMEOUT_MS = 2_000
LIST_TIMEOUT_MS = 10_000


# ── LocalExecutor ───────────────────────────────────────────────────────────


class LocalExecutor:
    """local 后端：直接复用 ``run_shell``（与历史行为同一代码路径，零变化）。"""

    mode: SandboxMode = "local"

    def __init__(self, resolved: ResolvedSandboxConfig, now: Any = None) -> None:
        self.resolved = resolved
        self._now = now or time.time

    @property
    def config(self) -> SandboxConfig:
        return self.resolved.config

    def resolve_config(self) -> SandboxConfig:
        return self.config

    async def probe(self) -> SandboxProbeResult:
        return SandboxProbeResult(
            available=False,
            reason="not_applicable",
            detail="mode=local：未使用 Docker，未做探测",
            probed_at=self._now(),
            from_cache=False,
        )

    def badge(self) -> SandboxBadge:
        return SandboxBadge(mode="local")

    async def run(self, command: str, opts: SandboxRunOptions) -> SandboxExecResult:
        from ..tools.builtin.run_command import run_shell

        started = self._now()
        r = await run_shell(command, opts.cwd, opts.timeout_ms, opts.abort)
        out = SandboxExecResult(
            code=r.code,
            stdout=r.stdout,
            stderr=r.stderr,
            timed_out=r.timed_out,
            hints=[],
        )
        # Z3：未显式配置时不产出 sandbox meta（输出与历史逐字节一致）
        if self.resolved.explicit:
            out.sandbox = SandboxMeta(
                mode="local", exit_code=r.code, ms=self._now() - started, pulled=False
            )
        return out


# ── DockerExecutor ──────────────────────────────────────────────────────────


@dataclass
class DockerExecutorOptions:
    resolved: ResolvedSandboxConfig
    #: 宿主项目根（构造期 realpath）
    project_root: str
    session_id: str
    project_id: str
    cli: DockerCli | None = None
    on_notice: Any = None
    on_pull_progress: Any = None
    on_debug_argv: Any = None
    on_warning: Any = None
    now: Any = None
    #: 宿主 env（env 白名单存在性判断；缺省 process.env）
    host_env: dict[str, str] | None = None
    platform: str | None = None


class DockerExecutor:
    """docker run 执行器：加固基线 + 懒拉取 + kill→rm -f 清理序列。"""

    mode: SandboxMode = "docker"

    def __init__(self, opts: DockerExecutorOptions) -> None:
        from .docker_cli import real_docker_cli

        self.opts = opts
        self.cli = opts.cli or real_docker_cli
        self.resolved = opts.resolved
        self.project_root = realpath_or(opts.project_root)
        self.session_id = opts.session_id
        self.project_id = opts.project_id
        #: 本会话拉取失败过的镜像（不再重试）
        self.image_failed: set[str] = set()
        #: 已就绪并通知过的镜像（pulled notice 只发一次）
        self.notified_pulled: set[str] = set()

    @property
    def config(self) -> SandboxConfig:
        return self.resolved.config

    def resolve_config(self) -> SandboxConfig:
        return self.config

    async def probe(self) -> SandboxProbeResult:
        """docker 执行器的探测由 runtime 的 DockerProbe 承担；此处保守返回不可用。"""
        return SandboxProbeResult(
            available=False,
            reason="daemon_down",
            detail="DockerExecutor 不自行探测，请通过 SandboxRuntime.probe() 调用",
            probed_at=(self.opts.now or time.time)(),
            from_cache=False,
        )

    def badge(self) -> SandboxBadge:
        return SandboxBadge(mode="docker", image=self.config.image, network=self.config.network)

    async def run(self, command: str, opts: SandboxRunOptions) -> SandboxExecResult:
        cfg = self.config

        # ① 工作区守卫与 cwd 归一：全部早于任何 docker 调用
        assert_safe_workspace_root(self.project_root)
        rel_cwd = relative_cwd_of(self.project_root, opts.cwd)

        name = container_name(self.session_id)
        started = (self.opts.now or time.time)()

        # ② 镜像就绪检查（拉取不计入命令超时）
        pull = await self.ensure_image(cfg, abort=opts.abort)
        if not pull.ok:
            raise SandboxUnavailableError("image_unavailable", pull.detail)

        # ③ 参数向量（有序数组；shell 恒为 false）
        argv = build_docker_run_args(
            DockerRunSpec(
                config=cfg,
                project_root=self.project_root,
                relative_cwd=rel_cwd,
                command=command,
                container_name=name,
                labels={
                    "session": self.session_id,
                    "project": self.project_id,
                    "created": datetime.now(UTC).isoformat(),
                },
                host_env=self.opts.host_env,
                platform=self.opts.platform,
            )
        )
        if self.opts.on_debug_argv is not None:
            self.opts.on_debug_argv(redact_argv(argv))

        # ④ 执行 + 超时/中断清理（同步、短超时、失败只 warning）
        try:
            r = await self.cli.exec(argv, timeout_ms=opts.timeout_ms, abort=opts.abort)
        except Exception:
            if not cfg.keep_container:
                self.cleanup(name)
            raise
        if (
            r.timed_out or (opts.abort is not None and opts.abort.is_set())
        ) and not cfg.keep_container:
            self.cleanup(name)

        hints = build_hints(r, cfg)
        ms = (self.opts.now or time.time)() - started
        return SandboxExecResult(
            code=r.code,
            stdout=r.stdout,
            stderr=r.stderr,
            timed_out=r.timed_out,
            hints=hints,
            sandbox=SandboxMeta(
                mode="docker",
                image=cfg.image,
                container_name=name,
                network=cfg.network,
                exit_code=r.code,
                ms=ms,
                pulled=pull.pulled,
                passthrough_env=len(passthrough_env_names(cfg, self.opts.host_env)),
            ),
        )

    async def has_image(self, image: str | None = None) -> bool:
        image = image or self.config.image
        r = await self.cli.exec(
            ["image", "inspect", image, "--format", "{{.Id}}"],
            timeout_ms=IMAGE_INSPECT_TIMEOUT_MS,
        )
        return r.code == 0 and r.stdout.strip() != ""

    async def ensure_image(self, cfg: SandboxConfig, abort: Any = None) -> PullResult:
        """镜像就绪检查：inspect（5s）→ 缺失则 pull（独立 pull_timeout_ms）。"""
        image = cfg.image
        if image in self.image_failed:
            return PullResult(
                ok=False,
                image=image,
                pulled=False,
                detail=(
                    f"镜像 {image} 本会话拉取失败过，不再重试"
                    "（可用 delta sandbox pull 手动预热）"
                ),
            )
        if await self.has_image(image):
            return PullResult(ok=True, image=image, pulled=False, detail=f"镜像 {image} 已在本地")
        return await self.pull_image(image, abort=abort, pull_timeout_ms=cfg.pull_timeout_ms)

    async def pull_image(
        self,
        image: str,
        *,
        abort: Any = None,
        pull_timeout_ms: int | None = None,
    ) -> PullResult:
        """显式拉取（``delta sandbox pull`` / ensure_image 共用）。"""
        timeout_ms = pull_timeout_ms or self.config.pull_timeout_ms
        on_line = self.opts.on_pull_progress
        r = await self.cli.exec(
            ["pull", image],
            timeout_ms=timeout_ms,
            abort=abort,
            on_stderr_line=on_line,
        )
        if r.code != 0:
            self.image_failed.add(image)
            first_line = (
                (r.stderr or "").splitlines()[0].strip() if (r.stderr or "").splitlines() else ""
            )
            return PullResult(
                ok=False,
                image=image,
                pulled=False,
                detail=f"镜像 {image} 拉取失败（docker pull 退出码 {r.code}）：{first_line[:200]}",
            )
        if image not in self.notified_pulled:
            self.notified_pulled.add(image)
            if self.opts.on_notice is not None:
                self.opts.on_notice(SandboxNotice(kind="pulled", detail=f"镜像 {image} 已就绪"))
        return PullResult(ok=True, image=image, pulled=True, detail=f"镜像 {image} 已拉取")

    def cleanup(self, name: str) -> None:
        """清理序列（顺序即契约）：``kill`` → ``rm -f``。

        全程同步（exec_sync + 2s 超时 + 不抛），清理失败只 warning，绝不改变命令结果。
        """
        try:
            killed = self.cli.exec_sync(["kill", name], timeout_ms=CLEANUP_TIMEOUT_MS)
            if killed.code != 0:
                self._warn(
                    f"[sandbox] 清理容器失败（docker kill {name} 退出码 {killed.code}），"
                    "继续尝试 rm -f"
                )
        except Exception as exc:  # noqa: BLE001 — 清理路径绝不抛
            self._warn(f"[sandbox] 清理容器失败（docker kill {name}）：{exc}")
        try:
            removed = self.cli.exec_sync(["rm", "-f", name], timeout_ms=CLEANUP_TIMEOUT_MS)
            if removed.code != 0:
                self._warn(
                    f"[sandbox] 清理容器失败（docker rm -f {name} 退出码 {removed.code}），"
                    "可用 delta sandbox gc 兜底"
                )
        except Exception as exc:  # noqa: BLE001 — 清理路径绝不抛
            self._warn(f"[sandbox] 清理容器失败（docker rm -f {name}）：{exc}")

    def _warn(self, message: str) -> None:
        if self.opts.on_warning is not None:
            self.opts.on_warning(message)

    async def list_containers(self) -> list[str]:
        """残留容器（label 锚点 + 名称前缀双保险）。"""
        r = await self.cli.exec(
            ["ps", "-a", "--filter", f"label={LABELS_CREATED}", "--format", "{{.Names}}"],
            timeout_ms=LIST_TIMEOUT_MS,
        )
        if r.code != 0:
            return []
        return [
            line.strip()
            for line in (r.stdout or "").splitlines()
            if line.strip() != "" and line.strip().startswith("delta-")
        ]

    async def gc(self) -> GcResult:
        """清理全部残留（并发 4 条；失败跳过并计数）。"""
        names = await self.list_containers()
        removed: list[str] = []
        for i in range(0, len(names), 4):
            batch = names[i : i + 4]

            async def rm_one(n: str) -> None:
                r = await self.cli.exec(["rm", "-f", n], timeout_ms=LIST_TIMEOUT_MS)
                if r.code == 0:
                    removed.append(n)
                else:
                    self._warn(f"[sandbox] gc 未能删除 {n}（退出码 {r.code}）")

            await asyncio.gather(*(rm_one(n) for n in batch))
        return GcResult(removed=len(removed), names=removed)


# ── 诊断增强（纯函数）──────────────────────────────────────────────────────


def build_hints(r: DockerResult, cfg: SandboxConfig, command: str = "") -> list[str]:
    """127 / 137 / 126 / 网络不可达的附加诊断（追加在结果末尾，进模型上下文）。

    只做**失败后**分类：不对「疑似安装类命令」做预判拦截。
    """
    del command  # 保留参数：未来做「命令级」诊断时使用
    hints: list[str] = []
    if r.code == 127:
        hints.append(
            f"[sandbox] 命令在镜像 {cfg.image} 中不存在（容器内通常只有 node/pnpm/npm 等）。"
            "如需该命令：换 sandbox.image，或本次用 --sandbox local"
        )
    if r.code == 137:
        hints.append(
            f"[sandbox] 疑似超出内存上限（{cfg.memory_mb}MB）被 OOM kill；可调 sandbox.memoryMb"
        )
    if r.code == 126:
        hints.append(
            "[sandbox] 权限不足（只读根文件系统或 --user 限制）；调试可临时设 readOnlyRoot=false"
        )
    if cfg.network == "none" and re.search(
        r"ENOTFOUND|ECONNREFUSED|EAI_AGAIN|network|registry|getaddrinfo",
        r.stderr or "",
        re.IGNORECASE,
    ):
        hints.append(
            "[sandbox] network=none 下网络不可达。若该命令确需联网：加 --sandbox-network bridge，"
            '或设置 .delta-py/sandbox.json {"network":"bridge"}'
        )
    return hints


__all__ = [
    "CLEANUP_TIMEOUT_MS",
    "DockerExecutor",
    "DockerExecutorOptions",
    "LocalExecutor",
    "build_hints",
]
