"""MultiAgentEngine 单测（T07 验收 1）：竞争领取、检查者闭环、返工重排。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

from delta_agent_core.engine import RunInput
from delta_agent_core.session.tasks import PlanTaskStore

PLAN_JSON_3 = json.dumps(
    [
        {"title": "任务一", "detail": "", "depends_on": []},
        {"title": "任务二", "detail": "", "depends_on": []},
        {"title": "任务三", "detail": "", "depends_on": []},
    ]
)

CHECKER_PASS = '{"verdict": "pass"}'
CHECKER_FAIL_WITH_PLAN = json.dumps(
    {
        "verdict": "fail",
        "plan": [{"title": "补做", "detail": "补充执行", "depends_on": []}],
    }
)


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in gen]


async def test_worker_pool_competitive_claim(
    make_multi_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(PLAN_JSON_3),
            scenes.text_end("一完成"),
            scenes.text_end("二完成"),
            scenes.text_end("三完成"),
        ]
    )
    engine = make_multi_engine(provider, workers=2)
    events = await collect(engine.run(RunInput(text="三节点任务"), plan_ctx()))

    assert events[-1].type == "done"
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    assert [n.status for n in nodes] == ["completed", "completed", "completed"]
    # 竞争领取：每节点恰执行一次（attempts=1），worker_id 落在池内
    worker_ids = set()
    for n in nodes:
        assert n.attempts == 1
        worker_ids.add(n.worker_id)
    assert worker_ids <= {"multi-agent:0", "multi-agent:1"}
    # 调用序列：编排器 + 3 节点 + 检查者（剧情耗尽走默认空剧情，宽松判 pass）
    assert len(provider.calls) == 5


async def test_checker_pass_closes_loop(
    make_multi_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(json.dumps([{"title": "单节点", "detail": "", "depends_on": []}])),
            scenes.text_end("节点结果"),
            scenes.text_end(CHECKER_PASS),
        ]
    )
    engine = make_multi_engine(provider, workers=1)
    events = await collect(engine.run(RunInput(text="单节点任务"), plan_ctx()))

    assert events[-1].type == "done"
    assert not [e for e in events if e.type == "error"]
    assert len(provider.calls) == 3  # 编排器 + 节点 + 检查者，无返工
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    assert len(nodes) == 1 and nodes[0].status == "completed"


async def test_checker_fail_triggers_rework(
    make_multi_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(json.dumps([{"title": "A", "detail": "", "depends_on": []}])),
            scenes.error("执行失败", retriable=False),  # 节点 A 失败
            scenes.text_end(CHECKER_FAIL_WITH_PLAN),  # 检查者 fail + 新计划
            scenes.text_end("A 返工完成"),  # 重排的 A
            scenes.text_end("补做完成"),  # 新节点
        ]
    )
    engine = make_multi_engine(provider, workers=2)
    events = await collect(engine.run(RunInput(text="返工任务"), plan_ctx()))

    assert events[-1].type == "done"
    nodes = await tasks.list_nodes(plan_ctx().session_id)
    by_title = {n.title: n for n in nodes}
    assert len(nodes) == 2
    assert by_title["A"].status == "completed" and by_title["A"].attempts == 2
    assert by_title["补做"].status == "completed"
    # 调用序列：编排器 + A(失败) + 检查者 + A(返工) + 补做 = 5
    assert len(provider.calls) == 5


async def test_checker_fail_without_rework_material_stops(
    make_multi_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(json.dumps([{"title": "A", "detail": "", "depends_on": []}])),
            scenes.text_end("A 完成"),
            scenes.text_end('{"verdict": "fail"}'),  # fail 但无 plan、无失败节点
        ]
    )
    engine = make_multi_engine(provider, workers=1)
    events = await collect(engine.run(RunInput(text="无返工材料"), plan_ctx()))

    assert events[-1].type == "done"
    assert not [e for e in events if e.type == "error"]
    assert len(provider.calls) == 3


async def test_checker_plain_text_defaults_to_pass(
    make_multi_engine: Any,
    tasks: PlanTaskStore,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    provider = mock_provider(
        [
            scenes.text_end(json.dumps([{"title": "A", "detail": "", "depends_on": []}])),
            scenes.text_end("A 完成"),
            scenes.text_end("检查通过，全部达成目标。"),  # 非 JSON：宽松判 pass
        ]
    )
    engine = make_multi_engine(provider, workers=1)
    events = await collect(engine.run(RunInput(text="宽松判定"), plan_ctx()))

    assert events[-1].type == "done"
    assert len(provider.calls) == 3


async def test_prompt_static_cache_effective_in_multi_agent_mode(
    tasks: PlanTaskStore,
    registry: Any,
    plan_ctx: Any,
    mock_provider: type,
    scenes: SimpleNamespace,
) -> None:
    """验收 3：multi-agent 模式提示词 hash 缓存全量生效（引擎运行后二次组装命中）。"""
    from delta_agent_core.context.budget import BudgetManager
    from delta_agent_core.context.compressor import ContextCompressor
    from delta_agent_core.engine.multi_agent import MultiAgentEngine
    from delta_agent_core.prompts.assembler import PromptAssembler
    from delta_agent_core.prompts.layers import PromptContext

    shared = PromptAssembler()
    provider = mock_provider(
        [
            scenes.text_end(json.dumps([{"title": "A", "detail": "", "depends_on": []}])),
            scenes.text_end("A 完成"),
        ]
    )
    engine = MultiAgentEngine(
        provider=provider,
        registry=registry,
        assembler=shared,
        budget=BudgetManager(),
        compressor=ContextCompressor(window_tokens=10_000_000),
        tasks=tasks,
        workers=1,
    )
    await collect(engine.run(RunInput(text="缓存任务"), plan_ctx(mode="multi_agent")))

    assert "Multi-Agent" in provider.calls[0].system_static
    assert "占位" not in provider.calls[0].system_static
    result = shared.assemble(
        PromptContext(mode="multi_agent", cwd=".", tool_specs=registry.definitions())
    )
    static_count = sum(1 for s in result.sections if s.static)
    assert static_count == 5
    assert result.cache_hits == static_count
