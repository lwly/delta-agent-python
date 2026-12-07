"""ContextCompressor 单测（T04 验收 3）：80% 触发 / 55% 目标 / 保 6 轮 / 原文不变。"""

from __future__ import annotations

import copy

from delta_agent_core.context.compressor import _SUMMARY_PREFIX, ContextCompressor
from delta_agent_shared import Message


def user(text: str) -> Message:
    return Message(role="user", content=text)


async def test_no_trigger_below_threshold() -> None:
    compressor = ContextCompressor(window_tokens=1000)
    messages = [user("a" * 300)]  # ~104 tokens < 800
    snapshot = copy.deepcopy(messages)
    result = await compressor.maybe_compact(messages)
    assert result.triggered is False
    assert result.compacted is messages
    assert messages == snapshot
    assert compressor.compactions == []


async def test_trigger_keeps_recent_six_turns_and_originals_untouched() -> None:
    compressor = ContextCompressor(window_tokens=2400, trigger_pct=0.8, target_pct=0.55)
    # 一条大体量早期消息触发压缩；随后 10 条小轮次验证「最近 6 轮」保留
    messages = [user("a" * 6000)] + [user(f"turn {i}") for i in range(10)]
    snapshot = copy.deepcopy(messages)
    result = await compressor.maybe_compact(messages)

    assert result.triggered is True
    assert result.before_tokens >= 0.8 * compressor.window_tokens
    # 原始消息列表未被修改（永不删除红线）
    assert messages == snapshot
    # 压缩后 = 摘要 user 消息 + 最近 6 轮原文
    assert result.compacted[0].role == "user"
    assert result.compacted[0].content.startswith(_SUMMARY_PREFIX)
    kept = result.compacted[1:]
    assert len(kept) == 6
    assert [m.content for m in kept] == [f"turn {i}" for i in range(4, 10)]
    # 摘要含早期大体量轮次的截断转述
    assert "a" * 200 in result.compacted[0].content
    # compactions 记录追加（供 T05 落库），原始消息不删
    assert len(compressor.compactions) == 1
    assert compressor.compactions[0].before_tokens == result.before_tokens
    assert compressor.compactions[0].after_tokens == result.after_tokens


async def test_target_pct_trims_oldest_kept_turns() -> None:
    compressor = ContextCompressor(window_tokens=1000, trigger_pct=0.8, target_pct=0.55)
    # 8 条 ~103 tokens 的消息：触发后保留 6 轮仍超 55% 目标，需继续裁剪
    messages = [user("a" * 297) for _ in range(8)]
    result = await compressor.maybe_compact(messages)

    assert result.triggered is True
    assert result.after_tokens < result.before_tokens
    # 裁剪至目标线下或仅剩 1 轮兜底
    summary_turn_count = len(result.compacted) - 1
    assert summary_turn_count == 1 or result.after_tokens < 0.55 * compressor.window_tokens


async def test_rolling_summary_carries_forward() -> None:
    compressor = ContextCompressor(window_tokens=2400, trigger_pct=0.8)
    first = [user("a" * 6000)] + [user(f"early {i}") for i in range(10)]
    result1 = await compressor.maybe_compact(first)
    assert result1.triggered is True

    # 继续追加大体量消息与新一轮，再次越过触发线：旧摘要应结转
    second = [*result1.compacted, user("b" * 6000), user("newest turn")]
    result2 = await compressor.maybe_compact(second)
    assert result2.triggered is True
    assert "early 4" in result2.summary
    assert "b" * 200 in result2.summary


async def test_tool_messages_do_not_start_new_turn() -> None:
    compressor = ContextCompressor(window_tokens=500, trigger_pct=0.8)
    messages = [
        user("a" * 1200),
        Message(role="assistant", content="", tool_calls=[]),
        Message(role="tool", content="obs1", tool_call_id="c1"),
        user("最后一条用户消息"),
    ]
    snapshot = copy.deepcopy(messages)
    result = await compressor.maybe_compact(messages)
    assert result.triggered is True
    kept = result.compacted[1:]
    # 最近一轮 = 最后的用户消息（工具观察随各自轮次切分，不单独成轮）
    assert kept[-1].content == "最后一条用户消息"
    assert messages == snapshot
