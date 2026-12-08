"""ReactEngine 主循环单测：Mock LLM 脚本化剧情 + 事件流断言（T04 验收 1/2）。

剧情清单：正常文本终止 / 工具调用成功 / 工具失败回喂自愈 / 可重试错误自愈 /
不可重试错误终止 / 预算耗尽优雅终止 / 预算预警 / 死循环触顶 / 压缩触发。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from delta_agent_core.context.budget import BudgetManager
from delta_agent_core.context.compressor import ContextCompressor
from delta_agent_core.engine.react import ReactEngine
from delta_agent_shared import RunContext, StreamEvent


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in gen]


def make_ctx(max_turns: int = 50) -> RunContext:
    return RunContext(session_id="s1", project_id="p1", mode="react", max_turns=max_turns)


@pytest.fixture
def run_input() -> Callable[[str], Any]:
    from delta_agent_core.engine import RunInput

    return lambda text: RunInput(text=text)


async def test_text_end_normal_flow(make_engine, mock_provider, scenes, run_input) -> None:
    provider = mock_provider([scenes.text_end("你好，任务完成。")])
    engine: ReactEngine = make_engine(provider)
    events = await collect(engine.run(run_input("打个招呼"), make_ctx()))

    types = [e.type for e in events]
    assert types == ["text_delta", "usage_summary", "done"]
    assert events[0].text == "你好，任务完成。"
    assert events[-1].usage.input_tokens == 120
    assert events[-1].usage.output_tokens == 30
    assert engine.budget.used_tokens == 150
    system = provider.calls[0].system_static
    assert system and "L1 Identity" in system and "Execution Mode" in system


async def test_tool_call_success_and_result_feedback(
    make_engine, mock_provider, scenes, run_input
) -> None:
    provider = mock_provider([scenes.tool(), scenes.text_end("读取完成。")])
    engine = make_engine(provider)
    events = await collect(engine.run(run_input("调一下工具"), make_ctx()))

    types = [e.type for e in events]
    assert types == ["tool_call_start", "tool_result", "text_delta", "usage_summary", "done"]
    assert events[0].call.name == "echo"
    assert events[1].result.ok is True
    assert events[1].result.output == "echo: 你好"

    second = provider.calls[1].messages
    assert second[-2].role == "assistant" and second[-2].tool_calls
    assert second[-1].role == "tool" and second[-1].tool_call_id == "c1"


async def test_tool_failure_fed_back_not_abort(
    make_engine, mock_provider, scenes, run_input
) -> None:
    provider = mock_provider(
        [scenes.tool(name="fail_tool", args='{"text": "x"}'), scenes.text_end("已了解失败原因。")]
    )
    engine = make_engine(provider)
    events = await collect(engine.run(run_input("会失败的工具"), make_ctx()))

    result_event = next(e for e in events if e.type == "tool_result")
    assert result_event.result.ok is False
    assert "模拟失败" in result_event.result.output
    # 失败作为 Observation 回喂，第二轮照常发生且最终 done
    assert events[-1].type == "done"
    assert len(provider.calls) == 2
    assert "模拟失败" in provider.calls[1].messages[-1].content


async def test_retriable_error_self_heal(make_engine, mock_provider, scenes, run_input) -> None:
    provider = mock_provider([scenes.error("上游过载"), scenes.text_end("恢复后完成。")])
    engine = make_engine(provider, heal_retries=2)
    events = await collect(engine.run(run_input("触发重试"), make_ctx()))

    assert events[-1].type == "done"
    assert len(provider.calls) == 2
    assert "[系统] 上游流式调用失败" in provider.calls[1].messages[-1].content


async def test_fatal_error_terminates(make_engine, mock_provider, scenes, run_input) -> None:
    provider = mock_provider([scenes.error("鉴权失败", retriable=False)])
    engine = make_engine(provider)
    events = await collect(engine.run(run_input("鉴权挂了"), make_ctx()))

    types = [e.type for e in events]
    assert types[0] == "error"
    assert events[0].error.retriable is False
    assert types[-1] == "done"
    assert len(provider.calls) == 1


async def test_budget_exhausted_graceful_stop(
    make_engine, mock_provider, scenes, run_input
) -> None:
    budget = BudgetManager(token_budget=100, cost_budget=5.0)
    provider = mock_provider([scenes.tool(input_tokens=90, output_tokens=20), scenes.text_end()])
    engine = make_engine(provider, budget=budget)
    events = await collect(engine.run(run_input("烧预算"), make_ctx()))

    types = [e.type for e in events]
    # T13：record 后立即判定分级告警（level=100），事件先于本轮工具事件；
    # 第二轮轮前守卫拦截时再发一次（无 level），不再有第二次 LLM 调用
    assert types == [
        "budget_warning",
        "tool_call_start",
        "tool_result",
        "budget_warning",
        "text_delta",
        "usage_summary",
        "done",
    ]
    assert events[0].level == "100"
    assert types.count("tool_call_start") == 1
    assert "预算耗尽" in events[-3].text
    assert events[-1].usage.input_tokens == 90


async def test_budget_warning_emitted_once(
    make_engine, mock_provider, scenes, run_input
) -> None:
    budget = BudgetManager(token_budget=1000, warn_pct=0.8)
    provider = mock_provider([scenes.tool(input_tokens=700, output_tokens=120), scenes.text_end()])
    engine = make_engine(provider, budget=budget)
    events = await collect(engine.run(run_input("预警线"), make_ctx()))

    warnings = [e for e in events if e.type == "budget_warning"]
    assert len(warnings) == 1
    assert 0.8 <= warnings[0].used_pct < 1.0
    # T13：预警经分级告警承载（record 后立即判定，轮前守卫不再重复）
    assert warnings[0].level == "80"
    assert events[-1].type == "done"


async def test_max_turns_loop_stop(make_engine, mock_provider, scenes, run_input) -> None:
    provider = mock_provider([scenes.tool()], loop=True)
    engine = make_engine(provider, max_turns=3)
    events = await collect(engine.run(run_input("死循环"), make_ctx(max_turns=3)))

    types = [e.type for e in events]
    assert types.count("tool_call_start") == 3
    assert types[-4] == "error"
    assert "最大轮次上限" in events[-4].error.message
    assert types[-1] == "done"


async def test_engine_instance_reuse_not_polluted(
    make_engine, mock_provider, scenes, run_input
) -> None:
    """🔴 回归：一次 max_turns=2 的轻量运行不得永久改写实例的轮次上限。"""
    provider = mock_provider([scenes.tool()], loop=True)
    engine = make_engine(provider, max_turns=10)
    assert engine.max_turns == 10

    await collect(engine.run(run_input("轻量运行"), make_ctx(max_turns=2)))
    assert engine.max_turns == 10

    # 第二次运行用默认上限：应跑满 10 轮而非被污染为 2
    events = await collect(engine.run(run_input("正常运行"), make_ctx(max_turns=10)))
    assert [e.type for e in events].count("tool_call_start") == 10


async def test_streamed_error_does_not_retry(
    make_engine, mock_provider, scenes, run_input
) -> None:
    """已流出内容帧后的 retriable 错误不自动重试（防 UI 文本重复）。"""
    provider = mock_provider(
        [
            [
                StreamEvent(type="text_delta", text="已渲染半截"),
                *scenes.error("流中断", retriable=True),
            ]
        ]
    )
    engine = make_engine(provider, heal_retries=2)
    events = await collect(engine.run(run_input("流中断"), make_ctx()))

    types = [e.type for e in events]
    assert types[0] == "text_delta"
    assert "error" in types
    assert len(provider.calls) == 1  # 未发起第二次 LLM 调用
    assert types[-1] == "done"


async def test_usage_recorded_on_error_and_abort_paths(
    make_engine, mock_provider, scenes, run_input
) -> None:
    """错误路径已收到的 usage 同样入账（防反复失败绕过预算守卫）。"""
    budget = BudgetManager(token_budget=1_000_000)
    provider = mock_provider(
        [
            [
                *scenes.tool(input_tokens=40, output_tokens=10),
                *scenes.error("失败", retriable=False),
            ]
        ]
    )
    engine = make_engine(provider, budget=budget, heal_retries=0)
    events = await collect(engine.run(run_input("错误入账"), make_ctx()))

    assert events[-1].type == "done"
    assert events[-1].usage.input_tokens == 40
    assert events[-1].usage.output_tokens == 10
    assert budget.used_tokens == 50


async def test_compact_triggered_and_messages_replaced(
    make_engine, mock_provider, scenes, run_input
) -> None:
    compressor = ContextCompressor(window_tokens=500, trigger_pct=0.8)
    provider = mock_provider([scenes.tool(args='{"text": "x"}'), scenes.text_end()])
    engine = make_engine(provider, compressor=compressor)
    events = await collect(engine.run(run_input("a" * 1800), make_ctx()))

    types = [e.type for e in events]
    assert "compact_start" in types and "compact_done" in types
    start = events[types.index("compact_start")]
    done = events[types.index("compact_done")]
    assert done.after_tokens < start.before_tokens
    assert len(compressor.compactions) == 1
    # 第二轮请求的工作集已替换为压缩后消息（首条为摘要 user 消息）
    second = provider.calls[1].messages
    assert second[0].role == "user" and second[0].content.startswith("【历史压缩摘要】")
