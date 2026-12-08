"""CLI 运行时装配（T05）：命令层共享的服务构建与参数归一。

本模块的「装配」指的是把 Typer 命令参数归一到 PermissionPolicy 与
SessionService 的构造（provider 解析、预算、确认通道），不是业务逻辑本身。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from delta_agent_core.session import SessionService
from delta_agent_core.tools.base import AskUserResponder, ConfirmResponder
from delta_agent_core.tools.permissions import PermissionMode, PermissionPolicy
from delta_agent_shared import DeltaError


@dataclass
class RunOptions:
    """chat/resume 共享的运行参数（CLI 选项归一后形态）。"""

    provider: str | None = None
    model: str = ""
    permission: str = "default"
    yolo: bool = False
    max_cost: float | None = None
    max_turns: int = 50
    project_root: str = "."
    #: 执行模式（CLI 连字符形态：react/plan-execute/multi-agent）
    mode: str = "react"
    #: 绑定专家包名（T11；None = 不绑定，切换专家=新建会话）
    expert: str | None = None
    #: 交互式入口（T12 F-30：REPL/Web true、headless false → 沙箱降级 ask ≡ deny）
    interactive: bool = False


#: CLI 连字符形态 → EngineMode（DB 落库 snake_case）
MODE_ALIASES: dict[str, str] = {
    "react": "react",
    "plan-execute": "plan_execute",
    "multi-agent": "multi_agent",
}


def normalize_mode(raw: str) -> str:
    """归一 --mode 取值；未知值抛 DeltaError（命令层转退出码 1）。"""
    mode = MODE_ALIASES.get(raw.strip().lower())
    if mode is None:
        raise DeltaError(
            f"未知执行模式: {raw}（可选 react / plan-execute / multi-agent）",
            code="invalid_mode",
        )
    return mode


def build_policy(opts: RunOptions) -> PermissionPolicy:
    """权限三档装配。yolo 双重开启（N3）：``--permission yolo`` 且 ``--yolo``
    同时给出才武装；未武装的 yolo 降级为 default 行为。"""
    mode = opts.permission if opts.permission in ("plan", "default", "yolo") else "default"
    return PermissionPolicy(
        mode=cast(PermissionMode, mode), yolo_armed=opts.yolo and mode == "yolo"
    )


async def create_service(
    opts: RunOptions,
    *,
    confirm: ConfirmResponder | None = None,
    ask_user: AskUserResponder | None = None,
) -> SessionService:
    """构建 SessionService：Provider 解析失败抛 ``DeltaError``（命令层转退出码 1）。"""
    kwargs: dict[str, object] = {
        "policy": build_policy(opts),
        "project_root": opts.project_root,
        "model": opts.model,
        "mode": opts.mode,
        "max_turns": opts.max_turns,
        "confirm": confirm,
        "ask_user": ask_user,
    }
    if opts.max_cost is not None:
        kwargs["cost_budget"] = opts.max_cost
    if opts.expert is not None:
        kwargs["expert"] = opts.expert
    kwargs["interactive"] = opts.interactive
    service = await SessionService.create(provider_id=opts.provider, **kwargs)  # type: ignore[arg-type]
    return service


def provider_error_message(exc: DeltaError) -> str:
    """Provider/配置错误的人类可读提示（stderr 输出用）。"""
    return str(exc.message)


__all__ = ["RunOptions", "build_policy", "create_service", "provider_error_message"]
