"""TokenEstimator 单测：中英文口径与消息估算。"""

from __future__ import annotations

from delta_agent_core.context.token_est import TokenEstimator
from delta_agent_shared import Message


def test_cjk_one_token_per_char() -> None:
    est = TokenEstimator()
    assert est.estimate("你好世界") == 4


def test_ascii_three_chars_per_token() -> None:
    est = TokenEstimator()
    assert est.estimate("abcdef") == 2
    assert est.estimate("abcdefg") == 3  # 向上取整


def test_mixed_content() -> None:
    est = TokenEstimator()
    # 2 个中文字 + 6 个英文符 → 2 + 2 = 4
    assert est.estimate("你好abcdef") == 4


def test_messages_overhead() -> None:
    est = TokenEstimator()
    messages = [Message(role="user", content="hello")]  # 2 + 4
    assert est.estimate_messages(messages) == 6
