"""MultiAgentEngine：编排器 / Worker Pool 竞争领取 / 检查者闭环（T07，P0-11）。

流程：轮前预算检查 → 编排器调用（JSON 节点拆解，解析失败回退单节点）→ 节点
落库 tasks 表 → 环检测 → Worker Pool（默认 2 workers）竞争领取（claim 原子
抢占 + 依赖门控 + 租约/心跳）并行执行至全部节点终态 → 检查者审阅执行结果：
verdict fail 且返工轮次未满时，按检查者新计划追加节点并/或把 failed 节点重排
为 queued 返工，再入池执行；verdict pass 或轮次用尽后收口（有失败节点则取消
下游并 error 终止）。

约定：

- 「竞争领取」指的是进程内多 Worker 对 tasks 表 queued 节点的原子抢占
  （单条 UPDATE … WHERE status='queued' 的 rowcount 保证），不是分布式锁；
- 检查者是增值环节：检查者调用自身失败不否定已完成的节点执行（按 pass 收口）；
- 事件模型红线：不新增 AgentEvent 类型（编排/检查复用 text_delta/thinking_delta，
  节点执行复用 ReactEngine 事件流，节点级 done/usage_summary 抑制）。

本模块的「Worker」指的是进程内消费 tasks 表节点的执行协程，不是未来委派场景
的跨会话 worker（worker_tasks 属 P1-16/T08，与 tasks 表禁止合并）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from delta_agent_shared import AgentError, AgentEvent, Message, RunContext, UsageSummary

from ..context.budget import BudgetManager, UsageDelta
from ..context.compressor import ContextCompressor
from ..llm.provider import LLMProvider
from ..prompts.assembler import PromptAssembler
from ..prompts.overrides import OverrideSet
from ..session.tasks import LEASE_SECONDS, PlanNode, PlanTaskStore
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

CHECKER_INSTRUCTION = """
[系统] 当前为检查阶段。请审阅上述节点执行结果是否达成整体任务，只输出 JSON
（不要输出任何其他文字）：
- 全部达成：{"verdict": "pass"}
- 存在未达成、需要返工或补充执行的部分：
  {"verdict": "fail", "plan": [{"title": "...", "detail": "...", "depends_on": []}]}
判定要严格：目标未完成、结果与节点描述不符均算 fail；plan 数组描述需要执行的
返工/补充节点（格式与规划阶段一致）。
"""


def _verdict_of(text: str) -> str:
    """宽松判定检查者结论：含 "fail" 或「未通过」判 fail，否则 pass。"""
    lowered = text.lower()
    if '"fail"' in lowered or "未通过" in text:
        return "fail"
    return "pass"


class MultiAgentEngine(AgentEngine):
    """Multi-Agent 执行引擎。"""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        assembler: PromptAssembler,
        budget: BudgetManager,
        compressor: ContextCompressor,
        tasks: PlanTaskStore,
        *,
        workers: int = 2,
        review_rounds: int = 1,
        max_turns: int = 50,
        heal_retries: int = 2,
        overrides: OverrideSet | None = None,
        model: str = "",
        max_nodes: int = DEFAULT_MAX_NODES,
        lease_seconds: int = LEASE_SECONDS,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.assembler = assembler
        self.budget = budget
        self.compressor = compressor
        self.tasks = tasks
        self.workers = max(1, workers)
        self.review_rounds = max(0, review_rounds)
        self.max_turns = max_turns
        self.model = model
        self.max_nodes = max_nodes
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

        system = self._node_engine.system_text(ctx, tool_ctx)
        totals = PoolTotals()
        turn = 1

        # ── 1. 编排器调用 ──────────────────────────────────────────────────────
        box = CallResult()
        async for ev in stream_call(
            self.provider,
            messages=planner_messages(input.history, input.text),
            system=system,
            model=self.model,
            tool_ctx=tool_ctx,
            turn=turn,
            box=box,
        ):
            yield ev
        self.budget.record(
            UsageDelta(input_tokens=box.input_tokens, output_tokens=box.output_tokens)
        )
        totals.add(box)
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
            for event in self._finish(totals, "任务拆解失败，终止"):
                yield event
            return

        # ── 3. Worker Pool + 检查者闭环 ────────────────────────────────────────
        rounds_used = 0
        while True:
            async for ev in self._runner.stream_pool(
                session_id=ctx.session_id,
                worker_count=self.workers,
                worker_prefix="multi-agent",
                ctx=ctx,
                tool_ctx=tool_ctx,
                overall=input.text,
                totals=totals,
            ):
                yield ev

            nodes = await self.tasks.list_nodes(ctx.session_id)
            failed = [n for n in nodes if n.status == "failed"]
            if rounds_used >= self.review_rounds:
                break

            # 检查者审阅（失败不否定已完成执行：按 pass 收口）
            turn += 1
            cbox = CallResult()
            async for ev in stream_call(
                self.provider,
                messages=self._checker_messages(nodes, input.text),
                system=system,
                model=self.model,
                tool_ctx=tool_ctx,
                turn=turn,
                box=cbox,
            ):
                yield ev
            self.budget.record(
                UsageDelta(input_tokens=cbox.input_tokens, output_tokens=cbox.output_tokens)
            )
            totals.add(cbox)
            if not cbox.ok or _verdict_of(cbox.text) == "pass":
                break

            # 返工：failed 节点重排为 queued + 检查者新计划追加节点
            for node in failed:
                await self.tasks.transition(node.id, "queued")
            extra = build_plan_nodes(
                ctx.session_id, cbox.text, "", max_nodes=self.max_nodes, fallback=False
            )
            for node in extra:
                await self.tasks.create(node)
            if not failed and not extra:
                break  # 判 fail 但既无失败节点也无新计划：无可返工，终止
            rounds_used += 1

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

    def _checker_messages(self, nodes: list[PlanNode], overall: str) -> list[Message]:
        lines = [f"整体任务：{overall}", "", "各节点执行结果："]
        for n in nodes:
            if n.status == "completed":
                body = n.result or ""
            elif n.status == "failed":
                body = f"失败：{n.error or 'unknown'}"
            else:
                body = n.status
            lines.append(f"- [{n.status}] {n.title}：{body}")
        lines.append(CHECKER_INSTRUCTION)
        return [Message(role="user", content="\n".join(lines))]

    def _finish(self, totals: PoolTotals, note: str) -> Iterator[AgentEvent]:
        usage = UsageSummary(
            input_tokens=totals.input_tokens, output_tokens=totals.output_tokens, cost=0.0
        )
        if note:
            yield AgentEvent(type="text_delta", text=note)
        yield AgentEvent(type="usage_summary", usage=usage)
        yield AgentEvent(type="done", usage=usage)
