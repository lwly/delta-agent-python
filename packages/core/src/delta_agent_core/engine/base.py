"""引擎抽象基类与运行输入（T04）。

本模块的「引擎」指的是消费 LLM Provider 与 ToolRegistry、把用户输入变成
AgentEvent 流的执行器，不是 EngineHub（分派器，见 ``hub.py``）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from pydantic import ConfigDict

from delta_agent_shared import AgentEvent, ImageAttachment, Message, RunContext
from delta_agent_shared.types import CamelModel

from ..tools.base import ToolContext


class RunInput(CamelModel):
    """一次引擎运行的输入。``history`` 供 T05 resume 恢复历史进上下文。

    ``images`` 为随本次 user 消息发送的图片附件（T14 P1-21，仅 user 消息承载）。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    text: str
    history: list[Message] = []
    images: list[ImageAttachment] | None = None
    #: 缺省时引擎按 RunContext 自建（交互通道为 fail-safe 默认）
    tool_ctx: ToolContext | None = None


class AgentEngine(ABC):
    """执行引擎抽象：``run`` 产出 AgentEvent 流直至 done。"""

    @abstractmethod
    def run(self, input: RunInput, ctx: RunContext) -> AsyncIterator[AgentEvent]:
        """执行一次完整运行（Thought→Action→Observation 循环）。"""
