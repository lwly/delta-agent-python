"""Token 粗估（T04，P0-02）。

本模块的「估算」指的是无需厂商 tokenizer 的客户端口径估算（中文 1 token/字、
英文 3 chars/token、每条消息 +4、每个 tool_call +8），不是精确分词计数。
估算算法唯一实现在 ``llm.provider``（Provider.estimate_tokens 与预算/压缩
共用同一口径），本层只做包装，禁止另立口径。
"""

from __future__ import annotations

from delta_agent_shared import Message

from ..llm.provider import count_tokens_of, estimate_tokens_of


class TokenEstimator:
    """预算/压缩共用的 token 估算器。"""

    def estimate(self, text: str) -> int:
        """单段文本估算。"""
        return count_tokens_of(text)

    def estimate_messages(self, messages: list[Message]) -> int:
        """消息列表估算（对齐 TS estimateTokens 口径）。"""
        return estimate_tokens_of(messages)
