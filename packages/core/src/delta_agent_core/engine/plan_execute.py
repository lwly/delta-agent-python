"""PlanExecuteEngine：Planner DAG + 拓扑分层并行执行（T07，P0-10）。

流程：轮前预算检查 → Planner 调用（text/thinking 透传，JSON 节点拆解；解析失败
回退单节点直执行）→ 节点落库 tasks 表 → 环检测 → Worker 池并行执行（依赖门控
天然实现拓扑分层：同层节点同时可领即并行，下层等前序 completed）→ 节点失败则
取消下游并 error 终止 → 聚合 usage 收尾。

约定（与 ReactEngine 一致）：

- 节点执行复用节点级 ReactEngine（run 状态全局部化，可并发复用）；共享同一
  BudgetManager（会话级预算跨节点累加）；
- 事件模型红线：不新增 AgentEvent 类型。节点级 done/usage_summary 被抑制，
  由本引擎聚合后统一发出；节点 error 事件透传；
- ``max_turns`` 经构造参数传给节点引擎，由节点引擎取 min(实例, ctx) 约束。

本模块的「分层并行」指的是按 DAG 依赖门控的并行批执行（同层同时领、跨层
等待），不是固定轮询切片调度。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from delta_agent_shared import AgentError, AgentEvent, RunContext, UsageSummary

from ..context.budget import BudgetManager, UsageDelta
from ..context.compressor import ContextCompressor
from ..llm.provider import LLMProvider
from ..prompts.assembler import PromptAssembler
from ..prompts.overrides import OverrideSet
from ..session.tasks import PlanTaskStore
from ..tools.base import ToolContext
from ..tools.registry import ToolRegistry
from .base import AgentEngine, RunInput
from .planning import (
    DEFAULT_MAX_NODES,
    CallResult,
    NodeRunner,
    PoolTotals,
    build_plan_nodes,
    planner_messages,
    stream_call,
    topo_layers,
)
from .react import ReactEngine


class PlanExecuteEngine(AgentEngine):
    """Plan-and-Execute 执行引擎。"""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        assembler: PromptAssembler,
        budget: BudgetManager,
        compressor: ContextCompressor,
        tasks: PlanTaskStore,
        *,
        max_turns: int = 50,
        heal_retries: int = 2,
        overrides: OverrideSet | None = None,
        model: str = "",
        max_nodes: int = DEFAULT_MAX_NODES,
        max_parallel: int = 4,
        lease_seconds: int = 120,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.assembler = assembler
        self.budget = budget
        self.compressor = compressor
        self.tasks = tasks
        self.max_turns = max_turns
        self.model = model
        self.max_nodes = max_nodes
        self.max_parallel = max_parallel
        self._node_engine = ReactEngine(
            provider=provider,
            registry=registry,
            assembler=assembler,
            budget=budget,
            compressor=compressor,
            max_turns=max_turns,
            heal_retries=heal_retries,
            overrides=overrides,
            model=model,
        )
        self._runner = NodeRunner(tasks, self._node_engine, lease_seconds=lease_seconds)

    async def run(self, input: RunInput, ctx: RunContext) -> AsyncIterator[AgentEvent]:
        tool_ctx = input.tool_ctx or ToolContext(
            session_id=ctx.session_id, project_id=ctx.project_id
        )
        guard = self.budget.check(ctx)
        if not guard.ok:
            yield AgentEvent(type="budget_warning", used_pct=guard.used_pct)
            for event in self._finish(PoolTotals(), guard.message):
                yield event
            return

        # ── 1. Planner 调用 ────────────────────────────────────────────────────
        box = CallResult()
        system = self._node_engine.system_text(ctx, tool_ctx)
        async for ev in stream_call(
            self.provider,
            messages=planner_messages(input.history, input.text),
            system=system,
            model=self.model,
            tool_ctx=tool_ctx,
            turn=1,
            box=box,
        ):
            yield ev
        self.budget.record(
            UsageDelta(input_tokens=box.input_tokens, output_tokens=box.output_tokens)
        )
        totals = PoolTotals(input_tokens=box.input_tokens, output_tokens=box.output_tokens)
        if not box.ok:
            yield AgentEvent(
                type="error",
                error=AgentError(message=box.error or "provider error", retriable=False),
            )
            for event in self._finish(totals, "上游调用失败，终止"):
                yield event
            return
        if tool_ctx.abort.is_set():
            for event in self._finish(totals, "运行已被用户取消"):
                yield event
            return

        # ── 2. 节点落库 + 环检测 ──────────────────────────────────────────────
        plan = build_plan_nodes(ctx.session_id, box.text, input.text, max_nodes=self.max_nodes)
        for node in plan:
            await self.tasks.create(node)
        all_nodes = await self.tasks.list_nodes(ctx.session_id)
        if topo_layers(all_nodes) is None:
            for node in all_nodes:
                if node.status == "queued":
                    await self.tasks.transition(node.id, "canceled")
            yield AgentEvent(
                type="error",
                error=AgentError(message="计划存在循环依赖，无法执行", retriable=False),
            )
            for event in self._finish(totals, "计划拆解失败，终止"):
                yield event
            return

        # ── 3. Worker 池并行执行（依赖门控 = 拓扑分层并行） ────────────────────
        async for ev in self._runner.stream_pool(
            session_id=ctx.session_id,
            worker_count=max(1, min(len(plan), self.max_parallel)),
            worker_prefix="plan-execute",
            ctx=ctx,
            tool_ctx=tool_ctx,
            overall=input.text,
            totals=totals,
        ):
            yield ev

        # ── 4. 结果收口 ────────────────────────────────────────────────────────
        finished = await self.tasks.list_nodes(ctx.session_id)
        if any(n.status == "failed" for n in finished):
            await self.tasks.cancel_blocked(ctx.session_id)
            yield AgentEvent(
                type="error",
                error=AgentError(message="存在执行失败的节点，已取消下游依赖", retriable=False),
            )
            for event in self._finish(totals, "节点执行失败，终止"):
                yield event
            return
        for event in self._finish(totals, ""):
            yield event

    def _finish(self, totals: PoolTotals, note: str) -> Iterator[AgentEvent]:
        usage = UsageSummary(
            input_tokens=totals.input_tokens, output_tokens=totals.output_tokens, cost=0.0
        )
        if note:
            yield AgentEvent(type="text_delta", text=note)
        yield AgentEvent(type="usage_summary", usage=usage)
        yield AgentEvent(type="done", usage=usage)
