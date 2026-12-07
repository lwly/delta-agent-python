"""E2E 脚本化假 Provider（DELTA_FAKE_PROVIDER 注入，零网络零密钥）。

本模块的「假 Provider」指的是 E2E/冒烟专用的确定性 LLM 适配器，不是测试单测层的
MockProvider（见 ``tests/unit/engine/conftest.py``，那是进程内桩）。

场景语义与 TS 版 ``llm/fake-provider.ts`` 逐一对应（场景定义存档于
``tests/fixtures/fake-provider-scenes.json``）：

- ``scripted``：确定性「工具调用 → 最终答案」两轮脚本——历史无 tool 消息 → 发起
  ``read_file(note.txt)`` 工具调用（分三段 args_delta）；已有 tool 结果 → 分片
  输出最终文本 ``E2E_FAKE_DONE``。``DELTA_FAKE_CHUNK_DELAY_MS`` 可放慢分片；
  ``DELTA_FAKE_LONG_REPLY=1`` 换长回复（SIGINT 竞态窗口用）。
- ``error``：每次调用立即产出不可重试错误。
- ``burn``：与 scripted 同构两轮脚本，但每轮 usage 200k/200k（触发预算轮前硬停）。

aux 环境变量（T06）：``DELTA_FAKE_TOOL`` / ``DELTA_FAKE_TOOL_ARGS`` 覆盖 scripted
剧情的工具名与参数（如 MCP 桥接工具 ``mcp__<server>__<tool>`` 的 attach 场景 E2E）。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Literal

from delta_agent_shared import Message, ModelInfo, StreamEvent

from .provider import ChatRequest, LLMProvider

FakeMode = Literal["scripted", "error", "burn"]

FAKE_MODES: frozenset[str] = frozenset({"scripted", "error", "burn"})

FINAL_TEXT = "E2E_FAKE_DONE：任务已完成。"
LONG_TEXT = "\n".join(
    f"E2E_FAKE_LINE_{i}：流式分片用于 SIGINT 竞态窗口。" for i in range(40)
)
_TOOL_ARGS = '{"path":"note.txt"}'


class FakeProvider(LLMProvider):
    """按 ``mode`` 脚本化产出 StreamEvent 的假 Provider。"""

    provider_id = "fake"

    def __init__(self, mode: FakeMode = "scripted") -> None:
        self.mode = mode
        self.calls = 0

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        if self.mode == "error":
            yield StreamEvent(
                type="error", message="e2e fake: fatal provider error", retriable=False
            )
            yield StreamEvent(type="done")
            return

        if self.mode == "burn":
            usage = dict(input_tokens=200_000, output_tokens=200_000)
            if not self._has_tool_result(req):
                for ev in self._tool_call_events("fake_call_1", **usage):
                    yield ev
            else:
                async for ev in self._final_text_events(FINAL_TEXT, **usage):
                    yield ev
            return

        # scripted：按历史里是否已有 tool 结果决定本轮动作（多轮运行可重复触发同一脚本）
        if not self._has_tool_result(req):
            for ev in self._tool_call_events(f"fake_call_{self.calls}"):
                yield ev
        else:
            text = LONG_TEXT if os.environ.get("DELTA_FAKE_LONG_REPLY") == "1" else FINAL_TEXT
            async for ev in self._final_text_events(text):
                yield ev

    @staticmethod
    def _has_tool_result(req: ChatRequest) -> bool:
        return any(m.role == "tool" for m in req.messages)

    @staticmethod
    def _tool_call_events(
        call_id: str, *, input_tokens: int = 100, output_tokens: int = 20
    ) -> list[StreamEvent]:
        # DELTA_FAKE_TOOL / DELTA_FAKE_TOOL_ARGS（T06 aux）：覆盖 scripted 剧情的
        # 工具名与参数（MCP attach 场景 E2E 用），缺省保持 read_file(note.txt)
        tool = os.environ.get("DELTA_FAKE_TOOL") or "read_file"
        args = os.environ.get("DELTA_FAKE_TOOL_ARGS") or _TOOL_ARGS
        half = len(args) // 2
        return [
            StreamEvent(type="tool_call_delta", index=0, id=call_id, name=tool, args_delta=""),
            StreamEvent(type="tool_call_delta", index=0, args_delta=args[:half]),
            StreamEvent(type="tool_call_delta", index=0, args_delta=args[half:]),
            StreamEvent(type="usage", input_tokens=input_tokens, output_tokens=output_tokens),
            StreamEvent(type="done"),
        ]

    @staticmethod
    async def _final_text_events(
        text: str, *, input_tokens: int = 100, output_tokens: int = 20
    ) -> AsyncIterator[StreamEvent]:
        delay_ms = int(os.environ.get("DELTA_FAKE_CHUNK_DELAY_MS") or 0)
        for i in range(0, len(text), 8):
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000)
            yield StreamEvent(type="text_delta", text=text[i : i + 8])
        yield StreamEvent(type="usage", input_tokens=input_tokens, output_tokens=output_tokens)
        yield StreamEvent(type="done")

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(id="fake-model", context_window=128_000)]

    def estimate_tokens(self, messages: list[Message]) -> int:
        return sum(len(m.content) for m in messages)
