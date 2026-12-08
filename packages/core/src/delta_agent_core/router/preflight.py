"""pump 启动前置检查（T10，P1-16）。

本模块的「前置检查」指 Router pump 启动前的静态校验（会话存在且为 router
kind、执行器可解析、无并发 pump），不是权限判定（那是 PermissionGateway）
也不是预执行（Worker 在 pump 循环内才启动）。
"""

from __future__ import annotations

import asyncio

from delta_agent_shared import DeltaError

from ..llm.provider import LLMProvider
from ..session.store import SessionStore

#: 每个 Router 会话同时只允许一个 pump（锁表，进程内）
_PUMP_LOCKS: dict[str, asyncio.Lock] = {}


def pump_lock(router_session_id: str) -> asyncio.Lock:
    """取 Router 会话的 pump 互斥锁（同会话并发 pump 直接互斥）。"""
    return _PUMP_LOCKS.setdefault(router_session_id, asyncio.Lock())


async def preflight_pump(
    store: SessionStore,
    provider: LLMProvider,
    router_session_id: str,
    *,
    executor: str = "",
) -> list[str]:
    """静态前置检查，返回阻断项列表（空 = 可启动）。

    - Router 会话必须存在且 kind='router'；
    - Worker 执行器（executor 或会话 model）不能为空——F-58 口径：Worker
      执行器与 sessions.model 同值，外部 CLI 只能当 Worker，无执行器即无落点。
    """
    blockers: list[str] = []
    row = await store.get_session(router_session_id)
    if row is None:
        blockers.append("Router 会话不存在")
        return blockers
    if row.kind != "router":
        blockers.append(f"会话不是 Router 会话（kind={row.kind}）")
    if not (executor or row.model):
        blockers.append("Worker 执行器为空（executor 与 sessions.model 均未指定）")
    return blockers


async def ensure_pump_startable(
    store: SessionStore,
    provider: LLMProvider,
    router_session_id: str,
    *,
    executor: str = "",
) -> None:
    """preflight 不过即抛 DeltaError（host/CLI 入口共用）。"""
    blockers = await preflight_pump(store, provider, router_session_id, executor=executor)
    if blockers:
        raise DeltaError("pump 前置检查未通过: " + "；".join(blockers), code="preflight_failed")


__all__ = ["ensure_pump_startable", "preflight_pump", "pump_lock"]
