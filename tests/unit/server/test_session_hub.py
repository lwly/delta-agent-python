"""SessionHub 单测（T07）：注册表、扇出、流终止与结束后订阅语义。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from delta_agent_core.server import SessionHub
from delta_agent_shared import AgentEvent


@dataclass
class FakeHandle:
    session_id: str = "s1"
    project_id: str = "p1"
    mode: str = "react"
    model: str = ""


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in gen]


async def _start_fanout(hub: SessionHub, session_id: str) -> asyncio.Future[list[Any]]:
    task = asyncio.ensure_future(collect(hub.fanout(session_id)))
    for _ in range(10):  # 等订阅队列注册完成
        await asyncio.sleep(0.005)
        if hub._subscribers.get(session_id):  # noqa: SLF001 — 单测断言内部状态
            return task
    raise AssertionError("fanout 订阅未注册")


async def test_register_fanout_and_finish() -> None:
    hub = SessionHub()
    hub.register(FakeHandle())
    task = await _start_fanout(hub, "s1")
    hub.publish("s1", AgentEvent(type="text_delta", text="a"))
    hub.publish("s1", AgentEvent(type="done"))
    hub.finish("s1")
    events = await task
    assert [e.type for e in events] == ["text_delta", "done"]
    assert hub.get("s1") is None  # finish 后出注册表
    assert "s1" in hub._finished  # noqa: SLF001


async def test_two_subscribers_both_receive() -> None:
    hub = SessionHub()
    hub.register(FakeHandle())
    task1 = await _start_fanout(hub, "s1")
    task2 = await _start_fanout(hub, "s1")
    hub.publish("s1", AgentEvent(type="text_delta", text="x"))
    hub.finish("s1")
    events1, events2 = await asyncio.gather(task1, task2)
    assert [e.text for e in events1] == ["x"]
    assert [e.text for e in events2] == ["x"]


async def test_fanout_after_finish_is_empty_stream() -> None:
    hub = SessionHub()
    hub.register(FakeHandle())
    hub.publish("s1", AgentEvent(type="text_delta", text="old"))
    hub.finish("s1")
    events = await collect(hub.fanout("s1"))
    assert events == []  # 流结束后再订阅 → 空流（回放语义属 T08）


async def test_fanout_unknown_session_waits_until_finish() -> None:
    hub = SessionHub()
    task = await _start_fanout(hub, "ghost")
    hub.finish("ghost")  # 未注册但 finish 仍通知订阅者终止
    assert await task == []


async def test_running_sessions_listing() -> None:
    hub = SessionHub()
    hub.register(FakeHandle(session_id="a"))
    hub.register(FakeHandle(session_id="b"))
    assert sorted(hub.running_sessions()) == ["a", "b"]
    hub.unregister("a")
    assert hub.running_sessions() == ["b"]
