"""LLM Provider 抽象基类与请求模型。

本模块的「Provider」指的是对接 LLM 厂商流式接口的适配器（chat/list_models/
estimate_tokens），不是 models.json 里的 Provider 配置条目（那是 ``providers/
registry.py`` 的 ``ProviderConfig``）。归一化输出为 shared 的 ``StreamEvent``，
厂商 SSE 差异在本层抹平（设计文档 D1）。
"""

from __future__ import annotations

import asyncio
import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

from pydantic import ConfigDict

from delta_agent_shared import Message, ModelInfo, StreamEvent, ToolSpec
from delta_agent_shared.types import CamelModel

from ..media.images import estimate_image_tokens

_CJK_RE = re.compile(r"[\u3200-\u9FFF\uF900-\uFAFF]")


class ChatRequest(CamelModel):
    """一次流式补全请求（TS: ChatRequest 的 M1 子集）。

    ``abort`` 为取消信号（asyncio.Event，对齐 TS AbortSignal 语义）：Provider 在
    事件循环间隙检查，置位后停止消费并结束流。pydantic 模型携带 asyncio 原语
    需放开 arbitrary_types_allowed。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    messages: list[Message]
    tools: list[ToolSpec] = []
    model: str = ""
    max_tokens: int | None = None
    temperature: float | None = None
    system_static: str | None = None
    abort: asyncio.Event | None = None


class LLMProvider(ABC):
    """Provider 抽象基类。子类负责厂商 SSE → StreamEvent 归一化（T02）。"""

    provider_id: str

    @abstractmethod
    def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """流式对话：产出归一化 StreamEvent，直到 done 或 error 结束。"""

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """拉取该 Provider 可用模型列表（连通性测试/模型选择用）。"""

    @abstractmethod
    def estimate_tokens(self, messages: list[Message]) -> int:
        """客户端粗估 token：中文 1 token/字、英文 3 chars/token（T04 预算口径）。"""


def count_tokens_of(text: str) -> int:
    """单段文本粗估：CJK 按字计 1 token，其余按 3 chars/token 向上取整。"""
    cjk = len(_CJK_RE.findall(text))
    return cjk + ((len(text) - cjk) + 2) // 3


def estimate_tokens_of(messages: list[Message]) -> int:
    """消息列表粗估（对齐 TS 版 estimateTokens 口径：每条 +4，每个 tool_call +8）。

    图片附件按「封顶面积/750」计价计入（T14 P1-21：预算/压缩自动计入图片 token）。
    """
    total = 0
    for m in messages:
        total += 4 + count_tokens_of(m.content)
        for c in m.tool_calls or []:
            total += count_tokens_of(c.arguments) + 8
        for img in m.images or []:
            total += estimate_image_tokens(img)
    return total


def safe_parse_json(raw: str) -> Any:
    """解析 JSON 字符串，失败返回空 dict（历史消息容错，对齐 TS safeParse）。"""
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {}
