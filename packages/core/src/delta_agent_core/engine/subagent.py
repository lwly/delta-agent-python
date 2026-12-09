"""SubagentRunner：task 工具的子代理执行器（T11，P1-10 F-26）。

子代理复用 ReactEngine 主循环（预算/压缩/自愈同源），三隔离：

- **上下文隔离**：独立消息循环（history 为空起步、final report 之外的中间
  帧不落主会话库，主会话历史只回填最终汇报）；
- **工具隔离**：基础子代理经 ``RestrictedRegistry`` 收窄到只读白名单
  （read_file/list_dir/glob_search/grep_search/web_fetch/todo_write）+ plan
  权限档双保险；团队成员按其包内 tools 白名单收窄（只减不增），确认通道
  继承父会话；
- **成本隔离**：独立 BudgetManager（60k token 配额），运行前在父预算
  ``try_reserve`` 占位、结束后 ``release`` 并按实际用量 ``record`` 回写，
  预算口径与父会话费用一致。

深度上限 ``MAX_SUBAGENT_DEPTH=1``：子 ToolContext 不传 ``expert_team``
（成员结构不可达）且白名单不含 task，双线杜绝再派生。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from delta_agent_shared import AgentEvent, RunContext
from delta_agent_shared.types import ConfirmRequest

from ..context.budget import BudgetManager, UsageDelta
from ..context.compressor import ContextCompressor
from ..experts.parser import AgentMember
from ..llm.provider import LLMProvider
from ..llm.router import ModelRouter
from ..prompts.assembler import PromptAssembler
from ..tools.base import ConfirmResult, ToolContext
from ..tools.permissions import TOOL_CAPABILITY, PermissionGateway, PermissionPolicy
from ..tools.registry import RestrictedRegistry, ToolRegistry
from .base import RunInput
from .react import ReactEngine

#: 子代理不可再派生子代理（深度上限 1）
MAX_SUBAGENT_DEPTH = 1

#: 子代理 token 配额（对齐 TS F-31 §11 的 60k 配额与 reserveTokens）
SUBAGENT_TOKEN_QUOTA = 60_000

#: 基础子代理只读工具白名单（无 write/exec 能力；task 不在其中）
BASE_TOOL_WHITELIST: tuple[str, ...] = (
    "read_file",
    "list_dir",
    "glob_search",
    "grep_search",
    "web_fetch",
    "todo_write",
)

#: 团队成员单轮（一次 send）委派次数上限
MAX_DELEGATIONS_PER_RUN = 8


@dataclass
class SubagentOutcome:
    """一次子代理运行的聚合结果（task 工具据此回填 Observation 与 meta）。"""

    ok: bool
    report: str
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    meta: dict[str, object] = field(default_factory=dict)


async def _auto_answer(question: str, options: list[str] | None) -> str:
    return f"（子代理环境无用户交互，自动应答：{question}）请按合理默认自行决策。"


class SubagentRunner:
    """进程内子代理执行器（会话级持有；跨 run 复用，单 run 委派计数在 ToolContext）。"""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        budget: BudgetManager,
        *,
        policy: PermissionPolicy | None = None,
        model: str = "",
        max_turns: int = 50,
        router: ModelRouter | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.budget = budget
        self.policy = policy or PermissionPolicy()
        self.model = model
        self.max_turns = max_turns
        #: 模型路由（T14 P1-13）：task 子代理经 router 取 kind='subagent' 小模型，
        #: 未注入/未启用/构建失败回退主 Provider/主模型（回退是默认行为）
        self.router = router

    def _resolve_model(self) -> tuple[LLMProvider, str]:
        if self.router is not None:
            aux = self.router.route_aux("subagent")
            if aux is not None:
                return aux
        return self.provider, self.model

    async def run(
        self,
        prompt: str,
        *,
        parent: ToolContext,
        member: AgentMember | None = None,
    ) -> SubagentOutcome:
        if parent.subagent_depth >= MAX_SUBAGENT_DEPTH:
            return SubagentOutcome(
                ok=False, report="", error=f"已达子代理深度上限 {MAX_SUBAGENT_DEPTH}"
            )
        if not self.budget.try_reserve(SUBAGENT_TOKEN_QUOTA):
            return SubagentOutcome(
                ok=False,
                report="",
                error=f"父会话预算不足以预留子代理配额 {SUBAGENT_TOKEN_QUOTA} tokens",
            )

        if member is None:
            child_registry: RestrictedRegistry = RestrictedRegistry(
                self.registry, BASE_TOOL_WHITELIST
            )
            confirm = None
            changes = None
            expert_text: str | None = None
        else:
            allowed = [t for t in member.tools if self.registry.get(t) is not None]
            if self.policy.mode == "plan":
                # plan 下成员只读降级：剔除非 read 能力 + plan 网关（双保险仍在）
                allowed = [t for t in allowed if TOOL_CAPABILITY.get(t, "exec") == "read"]
                gateway = PermissionGateway(PermissionPolicy(mode="plan"))
            else:
                gateway = PermissionGateway(
                    PermissionPolicy(
                        mode=self.policy.mode,
                        yolo_armed=self.policy.yolo_armed,
                    ),
                    confirm=parent.confirm,
                )
            child_registry = RestrictedRegistry(
                self.registry, allowed, read_only=False, gateway=gateway
            )
            confirm = parent.confirm
            changes = parent.changes
            expert_text = member.prompt or None

        child_budget = BudgetManager(token_budget=SUBAGENT_TOKEN_QUOTA, cost_budget=0.0)
        child_ctx = ToolContext(
            session_id=parent.session_id,
            project_id=parent.project_id,
            abort=parent.abort,
            project_root=parent.project_root,
            confirm=confirm if confirm is not None else _deny_confirm,
            ask_user=_auto_answer,
            subagent_depth=parent.subagent_depth + 1,
            expert=expert_text,
            changes=changes,
        )
        provider, model = self._resolve_model()
        engine = ReactEngine(
            provider=provider,
            registry=child_registry,
            assembler=PromptAssembler(),
            budget=child_budget,
            compressor=ContextCompressor(),
            max_turns=self.max_turns,
            model=model,
        )
        ctx = RunContext(
            session_id=parent.session_id,
            project_id=parent.project_id,
            mode="react",
            max_turns=self.max_turns,
        )

        outcome = SubagentOutcome(ok=True, report="")
        current_text = ""
        last_text = ""
        try:
            async for ev in engine.run(
                RunInput(text=prompt, tool_ctx=child_ctx), ctx
            ):
                _aggregate(ev, outcome)
                if ev.type == "text_delta" and ev.text:
                    current_text += ev.text
                elif ev.type == "tool_call_start":
                    if current_text:
                        last_text = current_text
                    current_text = ""
                elif ev.type == "error":
                    outcome.ok = False
                    outcome.error = ev.error.message if ev.error else "subagent error"
            report = current_text or last_text
        finally:
            self.budget.release(SUBAGENT_TOKEN_QUOTA)
        self.budget.record(
            UsageDelta(input_tokens=outcome.input_tokens, output_tokens=outcome.output_tokens)
        )
        if parent.abort.is_set() and outcome.ok:
            outcome.ok = False
            outcome.error = "子代理已被取消"
        outcome.report = report
        outcome.meta = {
            "turns": outcome.turns,
            "tool_calls": outcome.tool_calls,
            "usage": {
                "input_tokens": outcome.input_tokens,
                "output_tokens": outcome.output_tokens,
            },
        }
        return outcome


async def _deny_confirm(request: ConfirmRequest) -> ConfirmResult:
    """子代理缺省确认通道：fail-safe 自动拒绝（无确认流）。"""
    return ConfirmResult(approved=False, reason="子代理环境无确认通道，已自动拒绝")


def _aggregate(ev: AgentEvent, outcome: SubagentOutcome) -> None:
    if ev.type == "tool_result":
        outcome.tool_calls += 1
    elif ev.type == "usage_summary" and ev.usage is not None:
        outcome.input_tokens += ev.usage.input_tokens
        outcome.output_tokens += ev.usage.output_tokens
    if ev.turn is not None:
        outcome.turns = max(outcome.turns, ev.turn)


__all__ = [
    "BASE_TOOL_WHITELIST",
    "MAX_DELEGATIONS_PER_RUN",
    "MAX_SUBAGENT_DEPTH",
    "SUBAGENT_TOKEN_QUOTA",
    "SubagentOutcome",
    "SubagentRunner",
]
