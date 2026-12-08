"""PlanExecuteEngine 单测（T07 验收 1）：规划解析、DAG 依赖、并行分层、失败收口。

剧情注入沿用 MockProvider 脚本化机制；节点执行复用节点级 ReactEngine，Provider
调用顺序 = planner → 逐节点（依赖门控决定）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

from delta_agent_core.context.budget import BudgetManager, UsageDelta
from delta_agent_core.engine import RunInput
from delta_agent_core.session.tasks import PlanTaskStore
from delta_agent_core.tools.base import AgentTool, ToolContext, fail, ok

PLAN_JSON_2 = json.dumps(
    [
        {"title": "节点A", "detail": "做A", "depends_on": []},
        {"title": "节点B", "detail": "做B", "depends_on": []},
    ]
)

PLAN_JSON_CHAIN = json.dumps(
    [
        {"title": "前置", "detail": "先做", "depends_on": []},
        {"title": "后继", "detail": "后做", "depends_on": [0]},
    ]
)

PLAN_JSON_CYCLE = json.dumps(
    [
        {"title": "A", "detail": "", "depends_on": [1]},
        {"title": "B", "detail": "", "depends_on": [0]},
    ]
)


class RendezvousTool(AgentTool):
    """并行断言桩：同层两节点必须真正并发通过 Barrier（串行执行则超时失败）。"""

    name = "rendezvous"
    description = "会合点测试工具"
    schema: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self, parties: int) -> None:
        self.barrier = asyncio.Barrier(parties)

    async def execute(self, args: dict[str, Any], ctx: ToolContext):
        try:
            await asyncio.wait_for(self.barrier.wait(), timeout=2.0)
        except Exception as exc:  # noqa: BLE001 — 超时/Barrier 破裂都按失败返回
            return fail(f"rendezvous failed: {exc}")
        return ok("met")


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in gen]


async def test_planner_non_json_falls_back_to_single_node(
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider([scenes.text_end("这不是 JSON，直接做吧")])
    engine = make_plan_engine(provider)
    events = await collect(engine.run(RunInput(text="整理文档"), plan_ctx()))

    types = [e.type for e in events]
    assert types == ["text_delta", "text_delta", "usage_summary", "done"]
    assert events[0].text == "这不是 JSON，直接做吧"  # planner 文本透传
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    assert len(nodes) == 1 and nodes[0].status == "completed"
    assert nodes[0].result == "（无剧情默认回复）"  # 节点引擎默认剧情
    # 用量聚合：planner 120/30 + 节点默认剧情无 usage 帧（0/0）
    assert events[2].usage is not None
    assert (events[2].usage.input_tokens, events[2].usage.output_tokens) == (120, 30)


async def test_dag_chain_dependency_and_event_snapshot(
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(PLAN_JSON_CHAIN),
            scenes.text_end("前置节点的结果"),  # 节点「前置」
            scenes.text_end("后继节点的结果"),  # 节点「后继」
        ]
    )
    engine = make_plan_engine(provider)
    events = await collect(engine.run(RunInput(text="链式任务"), plan_ctx()))

    types = [e.type for e in events]
    assert types == [
        "text_delta",  # planner 输出（计划 JSON）
        "text_delta",  # 节点「前置」
        "text_delta",  # 节点「后继」
        "usage_summary",
        "done",
    ]
    # 依赖门控：后继节点的 provider 调用必须携带前置节点结果
    third_call = provider.calls[2]
    assert "前序节点结果" in third_call.messages[-1].content
    assert "前置节点的结果" in third_call.messages[-1].content
    nodes = {n.title: n for n in await tasks.list_nodes(plan_ctx().session_id)}
    assert nodes["前置"].status == "completed"
    assert nodes["后继"].status == "completed"
    assert nodes["前置"].result == "前置节点的结果"


async def test_same_layer_nodes_run_in_parallel(
    registry: Any,
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    registry.register(RendezvousTool(parties=2))
    provider = mock_provider(
        [
            scenes.text_end(PLAN_JSON_2),
            scenes.tool("rendezvous", "{}", call_id="a"),
            scenes.tool("rendezvous", "{}", call_id="b"),
            scenes.text_end("节点A完成"),
            scenes.text_end("节点B完成"),
        ]
    )
    engine = make_plan_engine(provider, max_parallel=2)
    events = await collect(engine.run(RunInput(text="并行任务"), plan_ctx()))

    assert not [e for e in events if e.type == "error"], "同层两节点必须并发通过会合点"
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    assert [n.status for n in nodes] == ["completed", "completed"]
    assert all(n.result is not None for n in nodes)


async def test_cycle_detected_and_nodes_canceled(
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider([scenes.text_end(PLAN_JSON_CYCLE)])
    engine = make_plan_engine(provider)
    events = await collect(engine.run(RunInput(text="循环计划"), plan_ctx()))

    error_events = [e for e in events if e.type == "error"]
    assert len(error_events) == 1 and "循环依赖" in error_events[0].error.message
    assert events[-1].type == "done"
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    assert [n.status for n in nodes] == ["canceled", "canceled"]


async def test_node_failure_cancels_downstream(
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(PLAN_JSON_CHAIN),
            scenes.error("致命失败", retriable=False),  # 节点「前置」失败
        ]
    )
    engine = make_plan_engine(provider)
    events = await collect(engine.run(RunInput(text="失败链"), plan_ctx()))

    error_events = [e for e in events if e.type == "error"]
    assert any("执行失败" in (e.error.message if e.error else "") for e in error_events)
    assert events[-1].type == "done"
    nodes = {n.title: n for n in await tasks.list_nodes(plan_ctx().session_id)}
    assert nodes["前置"].status == "failed"
    assert nodes["后继"].status == "canceled"  # 下游被级联取消


async def test_budget_exhausted_before_planner(
    make_plan_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider([scenes.text_end("不该被调用")])
    budget = BudgetManager(token_budget=10)
    budget.record(UsageDelta(input_tokens=10, output_tokens=10))
    engine = make_plan_engine(provider, budget=budget)
    events = await collect(engine.run(RunInput(text="超预算"), plan_ctx()))

    types = [e.type for e in events]
    assert types == ["budget_warning", "text_delta", "usage_summary", "done"]
    assert provider.calls == []  # planner 轮前即硬停
    assert await tasks.list_nodes(plan_ctx().session_id) == []


async def test_prompt_static_cache_effective_in_plan_mode(
    tasks: PlanTaskStore,
    registry: Any,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    """验收 3：plan-execute 模式提示词 hash 缓存全量生效（引擎运行后二次组装命中）。"""
    from delta_agent_core.context.compressor import ContextCompressor
    from delta_agent_core.engine.plan_execute import PlanExecuteEngine
    from delta_agent_core.prompts.assembler import PromptAssembler
    from delta_agent_core.prompts.layers import PromptContext

    shared = PromptAssembler()
    provider = mock_provider([scenes.text_end("直接做")])
    engine = PlanExecuteEngine(
        provider=provider,
        registry=registry,
        assembler=shared,
        budget=BudgetManager(),
        compressor=ContextCompressor(window_tokens=10_000_000),
        tasks=tasks,
    )
    await collect(engine.run(RunInput(text="缓存任务"), plan_ctx()))

    # 模式提示词段已补全（不再是占位）
    assert "Plan-and-Execute" in provider.calls[0].system_static
    assert "占位" not in provider.calls[0].system_static
    # 引擎运行后静态段缓存已热：与引擎同构的 ctx 二次组装全部命中
    result = shared.assemble(
        PromptContext(mode="plan_execute", cwd=".", tool_specs=registry.definitions())
    )
    static_count = sum(1 for s in result.sections if s.static)
    assert static_count == 5
    assert result.cache_hits == static_count
