"""AgentEvent → SSE 事件流适配（T08，P1-01）。

本模块的「SSE」指的是把 AgentEvent 序列化为 ``text/event-stream`` 帧
（sse-starlette Event 形态），消费与 CLI 相同的事件模型（``by_alias`` camelCase
JSON）；不是引擎事件的产生（引擎属 engine/，扇出属 server/hub.py）。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from sse_starlette.sse import ServerSentEvent  # type: ignore[attr-defined]

from delta_agent_shared import AgentEvent


def event_to_sse(event: AgentEvent) -> ServerSentEvent:
    """AgentEvent → SSE 帧（event=type，data=camelCase JSON）。"""
    payload: dict[str, Any] = event.model_dump(by_alias=True)
    return ServerSentEvent(event=event.type, data=json.dumps(payload, ensure_ascii=False))


async def event_stream(source: AsyncIterator[AgentEvent]) -> AsyncIterator[ServerSentEvent]:
    """把 AgentEvent 异步迭代器转换为 SSE 帧流。"""
    async for event in source:
        yield event_to_sse(event)


__all__ = ["event_stream", "event_to_sse"]
