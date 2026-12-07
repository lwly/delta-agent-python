"""stdio 子进程集成测试：真实 stdio_client spawn 夹具服务器，全链路（T06 W2 验收 1）。

对齐 handoff「mock stdio server 场景」：这里的「mock」指被测对象是本项目
McpManager，MCP 服务器用最小夹具进程替代第三方 server，不是 mock 协议层。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from delta_agent_core.mcp import McpManager, McpServerConfig
from delta_agent_core.tools.registry import ToolRegistry

SERVER_SCRIPT = Path(__file__).resolve().parents[2] / "fixtures" / "mcp_stdio_server.py"
SERVER = "stdio-test"


@pytest.fixture
def stdio_cfg() -> McpServerConfig:
    return McpServerConfig(command=sys.executable, args=[str(SERVER_SCRIPT)], timeout_ms=10_000)


async def test_stdio_connect_list_call(stdio_cfg: McpServerConfig) -> None:
    manager = McpManager()
    try:
        await manager.connect(SERVER, stdio_cfg)
        tools = await manager.list_tools(SERVER)
        assert "echo" in {t.name for t in tools}
        result = await manager.call_tool(SERVER, "echo", {"text": "stdio"})
        assert result.ok
        assert result.output == "echo:stdio"
    finally:
        await manager.disconnect_all()


async def test_stdio_registry_bridge_and_execute(stdio_cfg: McpServerConfig) -> None:
    manager = McpManager()
    try:
        await manager.connect(SERVER, stdio_cfg)
        registry = ToolRegistry()
        await manager.register_into(SERVER, registry)
        assert "mcp__stdio-test__echo" in registry.names()
        # 经 registry 统一管线执行（含 confirm 确认流的 fail-safe 拒绝路径）
        from delta_agent_core.tools.base import ToolContext

        ctx = ToolContext(session_id="s", project_id="p")  # confirm 缺省 → 拒绝
        from delta_agent_shared.types import ToolCall

        call = ToolCall(
            id="c1", name="mcp__stdio-test__echo", arguments='{"text": "via-registry"}'
        )
        results = await registry.execute_all([call], ctx)
        assert not results[0].ok
        assert results[0].error == "rejected_by_user"
    finally:
        await manager.disconnect_all()
