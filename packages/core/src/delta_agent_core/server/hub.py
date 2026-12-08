"""SessionHub：运行中会话注册表 + 事件扇出（T07，M3 起会话库收口）。

本模块的「扇出」指的是进程内把一次引擎 run 的 AgentEvent 流广播给多个订阅者
（host/Web 消费用），不是消息队列中间件，也不是持久化回放（回放走会话库）。

约定：

- ``register``/``unregister`` 维护运行中会话注册表（SessionHandle 的结构化
  视图，鸭子类型，不反向依赖 session 层）；``finish`` 标记运行结束并通知
  所有订阅者流终止；
- 每个订阅者（``fanout``）持有独立队列，publish 永不阻塞引擎主循环；
- 流结束后再订阅返回空流（不发历史事件，回放语义属 T08 检索/回放批次）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Protocol

from delta_agent_shared import AgentEvent

_SENTINEL: None = None


class SessionRegistration(Protocol):
    """注册表条目的结构化视图（SessionHandle 满足该协议；只读属性保证协变）。"""

    @property
    def session_id(self) -> str: ...

    @property
    def project_id(self) -> str: ...

    @property
    def mode(self) -> str: ...

    @property
    def model(self) -> str: ...


class SessionHub:
    """运行中会话注册表 + 事件扇出（SessionService 内置持有，host 侧消费）。"""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionRegistration] = {}
        self._subscribers: dict[str, list[asyncio.Queue[AgentEvent | None]]] = {}
        self._finished: set[str] = set()

    def register(self, handle: SessionRegistration) -> None:
        self._sessions[handle.session_id] = handle
        self._finished.discard(handle.session_id)

    def unregister(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def get(self, session_id: str) -> SessionRegistration | None:
        return self._sessions.get(session_id)

    def running_sessions(self) -> list[str]:
        return list(self._sessions)

    def peek_running(self, session_id: str) -> bool:
        """只读探查会话是否在运行（T10，P1-16 看门狗 L1 消费）。

        与 ``running_sessions()`` 同源但语义收窄：不触发孤儿回收、不改动
        注册表——TS 版 isRunning 会顺手 reap 过期会话，看门狗轮询不能复用
        它（误回收会把运行中任务误判为死亡）。
        """
        return session_id in self._sessions

    def publish(self, session_id: str, event: AgentEvent) -> None:
        """向该会话的全部订阅者广播事件（put_nowait，永不阻塞主循环）。"""
        for queue in self._subscribers.get(session_id, []):
            queue.put_nowait(event)

    def finish(self, session_id: str) -> None:
        """运行结束：通知订阅者流终止并出注册表。"""
        self.unregister(session_id)
        self._finished.add(session_id)
        for queue in self._subscribers.get(session_id, []):
            queue.put_nowait(_SENTINEL)

    def fanout(self, session_id: str) -> AsyncIterator[AgentEvent]:
        return self._fanout(session_id)

    async def _fanout(self, session_id: str) -> AsyncIterator[AgentEvent]:
        if session_id in self._finished:
            return
        queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        self._subscribers.setdefault(session_id, []).append(queue)
        try:
            while True:
                event = await queue.get()
                if event is None:
                    return
                yield event
        finally:
            subscribers = self._subscribers.get(session_id, [])
            if queue in subscribers:
                subscribers.remove(queue)
