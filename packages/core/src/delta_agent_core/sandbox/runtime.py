"""``SandboxRuntime`` —— 降级编排（T12，对齐 TS runtime.ts）。

职责：probe → ``resolve_execution_plan`` → seatbelt / docker / local / deny / ask（含降级确认），
并维护会话内状态（``degrade_approved``、runs、首次残留检查）。
与 ``SeatbeltExecutor`` / ``LocalExecutor`` / ``DockerExecutor`` 实现同一接口 ——
因此 ``ctx.sandbox`` 一处类型即可，测试可任选注入哪一层。
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .config import load_sandbox_config
from .docker_cli import DockerCli
from .executor import DockerExecutor, DockerExecutorOptions, LocalExecutor
from .plan import ResolvePlanInput, build_unavailable_message, resolve_execution_plan
from .probe import DockerProbe
from .seatbelt import SeatbeltExecutor
from .types import (
    GcResult,
    PullResult,
    ResolvedSandboxConfig,
    SandboxBadge,
    SandboxConfig,
    SandboxExecResult,
    SandboxMeta,
    SandboxMode,
    SandboxNotice,
    SandboxPathError,
    SandboxProbeResult,
    SandboxRunOptions,
    SandboxRunRecord,
    SandboxStateSnapshot,
    SandboxStatus,
    SandboxUnavailableError,
)

MAX_RUN_RECORDS = 200


@dataclass
class SandboxConfirmRequest:
    """降级确认请求（独立通道，D9：不复用 ctx.confirm，避免 allow_session 污染权限语义）。"""

    id: str
    tool: str
    args: dict[str, Any]
    reason: str
    variant: str = "sandbox_degrade"
    sandbox: SandboxBadge | None = None


#: 降级确认通道：返回 ConfirmResult 形状（approved 布尔）或 bool
SandboxConfirmDegrade = Callable[[SandboxConfirmRequest], Awaitable[Any]]


@dataclass
class SandboxRuntimeDeps:
    project_root: str
    session_id: str
    project_id: str
    home_dir: str | None = None
    #: CLI flag / Web 会话设置（受 enforce 约束；调用方先用 check_enforce 校验）
    session: dict[str, Any] | None = None
    #: 交互式入口（TUI / Web）。headless 传 False → ask ≡ deny
    interactive: bool = False
    #: docker 执行端口（测试注入 FakeDockerCli）。缺省 real_docker_cli
    cli: DockerCli | None = None
    #: seatbelt 执行端口（测试注入同形状）。缺省 real_seatbelt_cli
    seatbelt_cli: DockerCli | None = None
    #: seatbelt profile 落盘根目录（测试注入；缺省 tempdir/delta-sbx）
    profile_root: str | None = None
    #: 降级确认独立通道（D9）
    confirm_degrade: SandboxConfirmDegrade | None = None
    #: 通知出口（入口注入：CLI 提示 / Web publish / headless stderr）
    on_notice: Callable[[SandboxNotice], None] | None = None
    on_pull_progress: Callable[[str], None] | None = None
    on_debug_argv: Callable[[list[str]], None] | None = None
    on_warning: Callable[[str], None] | None = None
    now: Any = None
    #: 已解析配置（入口/测试复用；缺省自行 load_sandbox_config）
    resolved: ResolvedSandboxConfig | None = None
    #: 注入探测缓存（测试用）
    probe_cache: DockerProbe | None = None


class SandboxRuntime:
    """三层后端 + 降级链编排（构造期解析配置，运行期只读）。"""

    def __init__(self, deps: SandboxRuntimeDeps) -> None:
        self.deps = deps
        self.resolved = deps.resolved or load_sandbox_config(
            deps.project_root,
            home_dir=deps.home_dir,
            session=deps.session,
        )
        self.mode: SandboxMode = self.resolved.config.mode
        now = deps.now or time.time
        self.local = LocalExecutor(self.resolved, now)
        self.docker = DockerExecutor(
            DockerExecutorOptions(
                resolved=self.resolved,
                project_root=deps.project_root,
                session_id=deps.session_id,
                project_id=deps.project_id,
                cli=deps.cli,
                on_notice=deps.on_notice,
                on_pull_progress=deps.on_pull_progress,
                on_debug_argv=deps.on_debug_argv,
                on_warning=deps.on_warning,
                now=now,
            )
        )
        self.seatbelt = SeatbeltExecutor(
            self.resolved,
            deps.project_root,
            cli=deps.seatbelt_cli,
            profile_root=deps.profile_root,
            on_debug_argv=deps.on_debug_argv,
            on_warning=deps.on_warning,
            now=now,
        )
        from .docker_cli import real_docker_cli

        self.probe_cache = deps.probe_cache or DockerProbe(deps.cli or real_docker_cli, now=now)
        #: 降级确认已获准（本会话记忆；每次运行新建 runtime → 跨运行自然重置）
        self.degrade_approved = False
        self.runs: list[SandboxRunRecord] = []
        #: 镜像拉取失败后合成的 probe（本会话内不再重试该镜像）
        self.image_probe: SandboxProbeResult | None = None
        self.residue_checked = False
        self.degraded_once = False
        self.noticed_unavailable: set[str] = set()

    @property
    def config(self) -> SandboxConfig:
        return self.resolved.config

    @property
    def interactive(self) -> bool:
        return self.deps.interactive

    def now(self) -> float:
        return (self.deps.now or time.time)()

    def _notice(self, n: SandboxNotice) -> None:
        if self.deps.on_notice is not None:
            self.deps.on_notice(n)

    def resolve_config(self) -> SandboxConfig:
        return self.config

    #: 是否显式配置过（False = 纯默认：不显示徽标、headless 不输出 sandbox 段、不产出 meta）
    @property
    def explicit(self) -> bool:
        return self.resolved.explicit

    async def probe(self, force: bool = False) -> SandboxProbeResult:
        """探测（mode=local 不探测；seatbelt 走存在性检查 30s 缓存；docker 走 30s 缓存 + 单飞）。"""
        if self.config.mode == "local":
            return await self.local.probe()
        if self.config.mode == "seatbelt":
            return await self.seatbelt.probe_backend(force)
        if force:
            self.image_probe = None
            self.probe_cache.invalidate()
        if self.image_probe is not None:
            return self.image_probe
        return await self.probe_cache.get(force)

    def badge(self) -> SandboxBadge:
        """徽标（确认卡/工具卡片）：只读缓存，绝不触发探测。"""
        cfg = self.config
        if cfg.mode == "docker":
            cached = self.image_probe if self.image_probe is not None else self.probe_cache.peek()
        elif cfg.mode == "seatbelt":
            cached = self.seatbelt.peek()
        else:
            cached = None
        badge = SandboxBadge(mode=cfg.mode, network=cfg.network)
        if cfg.mode == "docker":
            badge.image = cfg.image
        if cached is not None:
            badge.available = cached.available
        return badge

    # ── 执行 ──────────────────────────────────────────────────────────────

    async def run(self, command: str, opts: SandboxRunOptions) -> SandboxExecResult:
        cfg = self.config

        # mode=local：不探测、零开销
        if cfg.mode == "local":
            r = await self.local.run(command, opts)
            return self._record(command, r, "local", False)

        probe = await self.probe()
        plan = resolve_execution_plan(
            ResolvePlanInput(
                config=cfg,
                probe=probe,
                interactive=self.interactive,
                degrade_approved=self.degrade_approved,
            )
        )

        if plan.action == "deny":
            return self._denied_result(command, probe, plan.reason)
        if plan.action == "ask":
            approved = await self._ask_degrade(command, probe)
            if not approved:
                return self._denied_result(command, probe, "fallback_ask")
            self.degrade_approved = True
            return await self._run_local_degraded(command, opts, probe, "degrade_approved")
        if plan.action == "local":
            return await self._run_local_degraded(command, opts, probe, plan.reason)

        # seatbelt：无镜像/容器概念，探测可用即直接执行
        if plan.action == "seatbelt":
            try:
                r = await self.seatbelt.run(command, opts)
            except SandboxPathError as exc:
                # 工作区守卫 / cwd 逃逸：在任何子进程之前拒绝
                denied = self._denied_sandbox_error(str(exc))
                denied.sandbox = SandboxMeta(
                    mode="seatbelt",
                    network=cfg.network,
                    exit_code=None,
                    ms=0,
                    pulled=False,
                )
                return self._record(command, denied, "seatbelt", False)
            return self._record(command, r, "seatbelt", False)

        # docker：首次真正进容器前做一次残留检查（崩溃兜底；整会话 ≤1 次额外 docker 调用）
        await self._check_residues_once()
        try:
            r = await self.docker.run(command, opts)
            # daemon 中途挂掉 → 让下一次立即重探，而不是用 30s 内的旧结论
            if re.search(
                r"Cannot connect to the Docker daemon|error during connect|connection refused",
                r.stderr or "",
                re.IGNORECASE,
            ):
                self.probe_cache.invalidate()
            return self._record(command, r, "docker", False)
        except SandboxUnavailableError as exc:
            return await self._handle_image_unavailable(command, opts, exc)
        except SandboxPathError as exc:
            # 工作区守卫 / cwd 逃逸：在任何 docker 调用之前拒绝
            denied = self._denied_sandbox_error(str(exc))
            denied.sandbox = SandboxMeta(
                mode="docker",
                image=cfg.image,
                network=cfg.network,
                exit_code=None,
                ms=0,
                pulled=False,
            )
            return self._record(command, denied, "docker", False)

    def _denied_sandbox_error(self, diagnostic: str) -> SandboxExecResult:
        return SandboxExecResult(
            code=None,
            stdout="",
            stderr="",
            timed_out=False,
            denied=True,
            diagnostic=diagnostic,
            hints=[],
        )

    async def _handle_image_unavailable(
        self, command: str, opts: SandboxRunOptions, exc: SandboxUnavailableError
    ) -> SandboxExecResult:
        """镜像不可用 → 合成 probe（image_unavailable）后重走降级链，本会话不再重试该镜像。"""
        cfg = self.config
        synthesized = SandboxProbeResult(
            available=False,
            reason="image_unavailable",
            detail=exc.detail,
            probed_at=self.now(),
            from_cache=False,
        )
        self.image_probe = synthesized

        plan = resolve_execution_plan(
            ResolvePlanInput(
                config=cfg,
                probe=synthesized,
                interactive=self.interactive,
                degrade_approved=self.degrade_approved,
            )
        )
        if plan.action == "local":
            return await self._run_local_degraded(command, opts, synthesized, plan.reason)
        if plan.action == "ask":
            approved = await self._ask_degrade(command, synthesized)
            if not approved:
                return self._denied_result(command, synthesized, "fallback_ask")
            self.degrade_approved = True
            return await self._run_local_degraded(command, opts, synthesized, "degrade_approved")
        return self._denied_result(command, synthesized, plan.reason)

    async def _run_local_degraded(
        self,
        command: str,
        opts: SandboxRunOptions,
        probe: SandboxProbeResult | None,
        reason: str,
    ) -> SandboxExecResult:
        if reason == "fallback_local" and not self.degraded_once:
            self.degraded_once = True
            self._notice(
                SandboxNotice(
                    kind="degraded",
                    detail=(
                        f"Docker 不可用（{probe.detail if probe else '未知原因'}），"
                        "已按 fallback=local 在本地执行——容器隔离本次未生效"
                    ),
                )
            )
        r = await self.local.run(command, opts)
        r.sandbox = SandboxMeta(
            mode="local",
            exit_code=r.code,
            ms=r.sandbox.ms if r.sandbox else 0,
            pulled=False,
            degraded=True,
        )
        return self._record(command, r, "local", True)

    def _denied_result(
        self, command: str, probe: SandboxProbeResult | None, reason: str
    ) -> SandboxExecResult:
        cfg = self.config
        detail = probe.detail if probe else "Docker 不可用（尚未探测到可用 daemon）"
        diagnostic = build_unavailable_message(
            reason=(probe.reason if probe else None) or "daemon_down",
            detail=detail,
            fallback=cfg.fallback,
            image=cfg.image,
            enforced=cfg.enforce or reason == "enforced_deny",
            interactive=self.interactive,
            backend="seatbelt" if cfg.mode == "seatbelt" else "docker",
        )
        if detail not in self.noticed_unavailable:
            self.noticed_unavailable.add(detail)
            self._notice(SandboxNotice(kind="unavailable", detail=detail))
        denied = SandboxExecResult(
            code=None,
            stdout="",
            stderr="",
            timed_out=False,
            denied=True,
            diagnostic=diagnostic,
            hints=[],
        )
        if cfg.mode == "docker":
            denied.sandbox = SandboxMeta(
                mode="docker",
                image=cfg.image,
                network=cfg.network,
                exit_code=None,
                ms=0,
                pulled=False,
            )
        else:
            denied.sandbox = SandboxMeta(
                mode=cfg.mode,
                network=cfg.network,
                exit_code=None,
                ms=0,
                pulled=False,
            )
        return self._record(command, denied, cfg.mode, False)

    async def _ask_degrade(self, command: str, probe: SandboxProbeResult | None) -> bool:
        """降级确认独立通道：无通道（headless）→ 等价 deny，绝不静默降级。"""
        confirm = self.deps.confirm_degrade
        if confirm is None:
            return False
        cfg = self.config
        req = SandboxConfirmRequest(
            id=f"sandbox-degrade-{self.now()}",
            tool="run_command",
            args={"command": command},
            reason=build_unavailable_message(
                reason=(probe.reason if probe else None) or "daemon_down",
                detail=probe.detail if probe else "Docker 不可用",
                fallback=cfg.fallback,
                image=cfg.image,
                enforced=cfg.enforce,
                interactive=True,
                backend="seatbelt" if cfg.mode == "seatbelt" else "docker",
            ),
            variant="sandbox_degrade",
            sandbox=self.badge(),
        )
        try:
            decision = await confirm(req)
        except Exception:  # noqa: BLE001 — 确认通道异常 → 保守拒绝
            return False
        if isinstance(decision, bool):
            return decision
        return bool(getattr(decision, "approved", False))

    async def _check_residues_once(self) -> None:
        """首次真正进 docker 前的残留检查（崩溃兜底；整会话最多一次）。"""
        if self.residue_checked:
            return
        self.residue_checked = True
        try:
            names = await self.docker.list_containers()
            if names:
                self._notice(
                    SandboxNotice(
                        kind="gc_suggest",
                        detail=(
                            f"发现 {len(names)} 个残留容器（上次运行未正常退出），"
                            "建议执行 delta-py sandbox gc"
                        ),
                    )
                )
        except Exception:  # noqa: BLE001 — 兜底检查失败不影响主流程
            pass

    def _record(
        self, command: str, r: SandboxExecResult, mode: SandboxMode, degraded: bool
    ) -> SandboxExecResult:
        meta = r.sandbox
        self.runs.append(
            SandboxRunRecord(
                command=command[:120],
                mode=mode,
                exit_code=r.code,
                ms=meta.ms if meta else 0,
                container=meta.container_name if meta else None,
                denied=r.denied,
                degraded=degraded,
            )
        )
        if len(self.runs) > MAX_RUN_RECORDS:
            self.runs.pop(0)
        return r

    # ── 运维（CLI / Web 共用同一数据源）──────────────────────────────────

    async def status(self, refresh: bool = False) -> SandboxStatus:
        cfg = self.config
        docker = await self.probe(refresh)
        image_present = False
        residues: list[str] = []
        if cfg.mode == "docker" and docker.available:
            image_present = await self.docker.has_image(cfg.image)
            residues = await self.docker.list_containers()
        return SandboxStatus(
            mode=cfg.mode,
            explicit=self.resolved.explicit,
            enforce=cfg.enforce,
            fallback=cfg.fallback,
            image=cfg.image,
            network=cfg.network,
            image_present=image_present,
            probe=docker,
            residues=residues,
            provenance=self.resolved.provenance,
            warnings=self.resolved.warnings,
            errors=self.resolved.errors,
        )

    async def pull(self, image: str | None = None) -> PullResult:
        return await self.docker.pull_image(
            image or self.config.image, pull_timeout_ms=self.config.pull_timeout_ms
        )

    async def gc(self) -> GcResult:
        return await self.docker.gc()

    def state(self) -> SandboxStateSnapshot:
        probe = (
            self.seatbelt.peek()
            if self.config.mode == "seatbelt"
            else (self.image_probe if self.image_probe is not None else self.probe_cache.peek())
        )
        return SandboxStateSnapshot(
            explicit=self.resolved.explicit,
            mode=self.config.mode,
            image=self.config.image,
            network=self.config.network,
            enforced=self.config.enforce,
            degraded=any(r.degraded for r in self.runs),
            probe=probe,
            runs=list(self.runs),
        )


def create_sandbox_runtime(deps: SandboxRuntimeDeps) -> SandboxRuntime:
    """入口唯一出口（cli / host / headless 共用）。"""
    return SandboxRuntime(deps)


__all__ = [
    "MAX_RUN_RECORDS",
    "SandboxConfirmDegrade",
    "SandboxConfirmRequest",
    "SandboxRuntime",
    "SandboxRuntimeDeps",
    "create_sandbox_runtime",
]
