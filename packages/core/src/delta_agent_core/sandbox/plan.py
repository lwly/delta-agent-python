"""降级链（T12，对齐 TS plan.ts）—— 全部是**纯函数**，不探测、不 IO、可直接表驱动单测。

``resolve_execution_plan`` 只回答「这一次该跑在哪」；真正执行（含 confirm 询问）
由 ``SandboxRuntime`` 承担，保证决策与副作用分离。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .types import DEFAULT_SANDBOX_IMAGE, ExecutionPlan, SandboxConfig, SandboxProbeResult

SandboxBackendLabel = Literal["docker", "seatbelt"]


@dataclass
class ResolvePlanInput:
    config: SandboxConfig
    #: None = 尚未探测（mode=local 的常态；本函数内**绝不触发探测**）
    probe: SandboxProbeResult | None
    interactive: bool
    degrade_approved: bool


def resolve_execution_plan(input: ResolvePlanInput) -> ExecutionPlan:
    """决策链（与 PRD §5.2 表逐格对齐；§19 补充 seatbelt 后端）。

    - mode=local            → {local, mode_local}
    - 可用                  → {<配置的后端>, <backend>_ready}
    - enforce 且不可用      → {deny, enforced_deny}
    - fallback=deny         → {deny, fallback_deny}
    - fallback=ask + 已获准 → {local, degrade_approved}
    - fallback=ask + 交互式 → {ask, fallback_ask}
    - fallback=ask + 非交互 → {deny, fallback_ask_headless}
    - fallback=local        → {local, fallback_local}
    """
    config, probe = input.config, input.probe

    # 1) 配置 local：不探测、零开销
    if config.mode == "local":
        return ExecutionPlan(action="local", reason="mode_local")

    # 2) 配置的隔离后端可用（mode ∈ seatbelt | docker）
    if probe is not None and probe.available:
        if config.mode == "docker":
            return ExecutionPlan(action="docker", reason="docker_ready")
        return ExecutionPlan(action="seatbelt", reason="seatbelt_ready")

    # 3) enforce：容器是项目强制的隔离承诺，只允许 deny（双保险）
    if config.enforce:
        return ExecutionPlan(action="deny", reason="enforced_deny")

    # 4) fallback 三档（probe=None 视同不可用：宁可拒绝也不静默降级）
    fallback = config.fallback
    if fallback == "local":
        return ExecutionPlan(action="local", reason="fallback_local")
    if fallback == "deny":
        return ExecutionPlan(action="deny", reason="fallback_deny")

    # fallback == "ask"
    if not input.interactive:
        return ExecutionPlan(action="deny", reason="fallback_ask_headless")
    if input.degrade_approved:
        return ExecutionPlan(action="local", reason="degrade_approved")
    return ExecutionPlan(action="ask", reason="fallback_ask")


def _first_action(reason: str, image: str, backend: SandboxBackendLabel) -> str:
    """reason → 第一行动作（全部是可照做的具体指令）。"""
    if backend == "seatbelt":
        # seatbelt 的失败面比 docker 小得多：平台不符 / 二进制缺失（macOS 自带，几乎不发生）
        return (
            "Seatbelt 仅 macOS 可用：Linux/Windows 请改用 docker 后端"
            '（.delta-py/sandbox.json → {"mode":"docker"}），或在 macOS 上重试'
        )
    if reason == "cli_missing":
        return "安装 Docker Desktop（或 docker CLI）并确认 `docker version` 在 PATH 中可执行"
    if reason == "permission_denied":
        return "把当前用户加入 docker 组（或修 /var/run/docker.sock 权限）后重试"
    if reason == "timeout":
        return "重启 Docker Desktop 后重试（可用 `delta-py sandbox status` 复查）"
    if reason == "image_unavailable":
        return f"拉取镜像：`delta-py sandbox pull`（或检查镜像名 sandbox.image={image} 与网络）"
    return "启动 Docker Desktop（daemon）后重试（可用 `delta-py sandbox status` 复查）"


def build_unavailable_message(
    *,
    reason: str,
    detail: str,
    fallback: str,
    image: str,
    enforced: bool,
    interactive: bool,
    backend: SandboxBackendLabel = "docker",
) -> str:
    """「不可用/拒绝」文案的**唯一生成点**。

    三段缺一不可：判定依据 + 后果 + ≥2 个可执行动作。
    ``enforced=True`` 时不给「设置 fallback:'ask'」这类在 enforce 下必然被拒的假动作。
    """
    backend_label = "Seatbelt 沙箱" if backend == "seatbelt" else "Docker"
    head = f"[sandbox] {backend_label} 不可用：{detail}"

    if fallback == "ask" and not interactive:
        consequence = (
            f"  命令未执行——非交互（headless）下 fallback=ask 等价于 deny，"
            f"{backend_label}隔离在本次不可用。"
        )
    else:
        consequence = (
            f"  命令未执行——{backend_label}隔离在本次不可用，已按 fallback={fallback} 拒绝。"
        )

    actions: list[str] = [_first_action(reason, image, backend)]
    if enforced:
        actions.append("联系项目维护者调整 .delta-py/sandbox.json（enforce:true 下会话无法降级）")
        actions.append("在维护者调整前，直接在宿主 shell 执行该命令（不经过 delta）")
    else:
        actions.append("本次临时改用本地执行：`delta-py run ... --sandbox local`")
        if fallback == "ask":
            actions.append(
                '若希望本项目始终不降级（不再询问）：.delta-py/sandbox.json → {"fallback":"deny"}'
            )
        else:
            actions.append('长期允许降级并询问：.delta-py/sandbox.json → {"fallback":"ask"}')

    lines = [head, consequence, "  下一步任选其一："]
    for i, action in enumerate(actions, start=1):
        lines.append(f"    {i}) {action}")
    return "\n".join(lines)


def unavailable_image_label(image: str | None) -> str:
    """文案里必须带镜像名（诊断时用户第一眼要知道「哪个镜像不可用」）。"""
    if image and image.strip() != "":
        return image
    return DEFAULT_SANDBOX_IMAGE


__all__ = [
    "build_unavailable_message",
    "resolve_execution_plan",
    "ResolvePlanInput",
    "unavailable_image_label",
]
