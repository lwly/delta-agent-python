"""内存假 transport + 回显 MCP 服务器（T06 W2 测试助手，不 spawn 子进程）。

本模块的「假 transport」指的是注入 McpManager 的 transport 工厂（经
``mcp.shared.memory`` 内存流直连进程内 MCPServer），**不是** mock HTTP 或
子进程 stub——协议层（initialize/list_tools/call_tool）仍是真实 SDK 链路。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.shared.memory import create_client_server_memory_streams

from delta_agent_core.mcp import McpServerConfig

SERVER = "test"


def build_echo_server() -> MCPServer:
    """内存 MCP 服务器：echo（正常）/ boom（服务端错误）/ slow（超时熔断用）。"""
    mcp = MCPServer(SERVER, version="0.1.0")

    @mcp.tool(description="回显工具")
    def echo(text: str) -> str:
        return f"echo:{text}"

    @mcp.tool(description="总是报错的工具")
    def boom() -> str:
        raise RuntimeError("server-side failure")

    @mcp.tool(description="慢工具")
    async def slow() -> str:
        await asyncio.sleep(1.0)
        return "slow done"

    return mcp


def make_factory(
    server: MCPServer | None = None, *, fail_times: int = 0, state: dict[str, Any] | None = None
) -> Any:
    """构造 transport 工厂：前 ``fail_times`` 次连接失败（模拟断线），其后正常。

    ``state`` 传 ``{"alive": False}`` 让此后全部连接失败（重连摘除用例）。
    返回对象带 ``attempts`` 计数供断言。
    """
    server = server or build_echo_server()
    state = state if state is not None else {}
    counter = {"attempts": 0}

    @contextlib.asynccontextmanager
    async def factory(cfg: McpServerConfig) -> AsyncIterator[tuple[Any, Any]]:
        counter["attempts"] += 1
        if counter["attempts"] <= fail_times or state.get("alive") is False:
            raise ConnectionError("transport refused")
        async with create_client_server_memory_streams() as (client, srv):
            async with anyio.create_task_group() as tg:
                low = server._lowlevel_server  # noqa: SLF001 — 测试专用内存运行
                tg.start_soon(
                    low.run, srv[0], srv[1], low.create_initialization_options(), True
                )
                yield client
                tg.cancel_scope.cancel()

    factory.attempts = counter  # type: ignore[attr-defined]
    return factory


def dead_factory() -> Any:
    """永远连不上的工厂（attach 失败隔离用例）。"""
    return make_factory(state={"alive": False})


def manager_for(factory: Any) -> Any:
    from delta_agent_core.mcp import McpManager

    return McpManager(transport_factory=factory, reconnect_backoff_s=0.01)


def fake_cfg() -> McpServerConfig:
    # 工厂不消费 command/url；仅为满足「二选一」校验
    return McpServerConfig(command="unused")
