"""McpToolBridge 单测：命名约定 / danger / schema / 执行委托。"""

from __future__ import annotations

from fake_server import SERVER, make_factory, manager_for

from delta_agent_core.mcp import McpManager, McpServerConfig
from delta_agent_core.mcp.bridge import McpToolBridge
from delta_agent_core.tools.base import ToolContext
from delta_agent_shared.types import ToolSpec

CFG = McpServerConfig(command="unused")


def make_bridge(manager: McpManager | None = None) -> McpToolBridge:
    spec = ToolSpec(
        name="echo",
        description="回显",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    return McpToolBridge(manager or manager_for(make_factory()), SERVER, spec)


def _ctx() -> ToolContext:
    return ToolContext(session_id="s", project_id="p")


def test_naming_and_description() -> None:
    tool = make_bridge()
    assert tool.name == "mcp__test__echo"
    assert tool.description.startswith("[MCP:test]")
    assert "回显" in tool.description


def test_danger_confirm_and_schema_passthrough() -> None:
    tool = make_bridge()
    assert tool.danger == "confirm"
    assert tool.schema == {"type": "object", "properties": {"text": {"type": "string"}}}


def test_schema_fallback_empty_object() -> None:
    spec = ToolSpec(name="noargs", description="", parameters={})
    tool = McpToolBridge(manager_for(make_factory()), SERVER, spec)
    assert tool.schema == {"type": "object", "properties": {}}
    assert tool.description.startswith("[MCP:test]")


async def test_execute_delegates_to_call_tool(fake_cfg: McpServerConfig) -> None:
    manager = manager_for(make_factory())
    await manager.connect(SERVER, fake_cfg)
    tool = make_bridge(manager)
    result = await tool.execute({"text": "yo"}, _ctx())
    assert result.ok
    assert result.output == "echo:yo"


async def test_execute_not_connected_returns_failed_result(
    fake_cfg: McpServerConfig,
) -> None:
    factory = make_factory(state={"alive": False})
    manager = manager_for(factory)
    manager._configs[SERVER] = fake_cfg  # noqa: SLF001 — 重连 ×3 全败 → 摘除后失败
    tool = make_bridge(manager)
    result = await tool.execute({"text": "yo"}, _ctx())
    assert not result.ok
    assert result.error == "mcp_not_connected"
