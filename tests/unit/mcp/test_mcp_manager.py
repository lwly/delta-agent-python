"""McpManager 单测：内存假 transport 下的连接 / 桥接 / 执行 / 重连摘除（T06 W2 验收 1）。"""

from __future__ import annotations

import asyncio
import logging

import pytest
from fake_server import SERVER, build_echo_server, dead_factory, make_factory, manager_for

from delta_agent_core.mcp import McpManager, McpServerConfig
from delta_agent_core.tools.registry import ToolRegistry


async def test_connect_idempotent_and_servers(
    manager: McpManager, fake_cfg: McpServerConfig
) -> None:
    await manager.connect(SERVER, fake_cfg)
    await manager.connect(SERVER, fake_cfg)
    assert manager.servers() == [SERVER]
    assert manager.has(SERVER)


async def test_list_tools(manager: McpManager, fake_cfg: McpServerConfig) -> None:
    await manager.connect(SERVER, fake_cfg)
    tools = await manager.list_tools(SERVER)
    names = {t.name for t in tools}
    assert {"echo", "boom", "slow"} <= names
    echo = next(t for t in tools if t.name == "echo")
    assert echo.description == "回显工具"
    assert echo.parameters.get("type") == "object"


async def test_register_into_bridges_names(
    manager: McpManager, fake_cfg: McpServerConfig
) -> None:
    await manager.connect(SERVER, fake_cfg)
    registry = ToolRegistry()
    registered = await manager.register_into(SERVER, registry)
    assert registered >= 3
    assert "mcp__test__echo" in registry.names()
    assert "mcp__test__boom" in registry.names()
    tool = registry.get("mcp__test__echo")
    assert tool is not None
    assert tool.danger == "confirm"
    assert tool.description.startswith("[MCP:test]")


async def test_register_into_idempotent(
    manager: McpManager, fake_cfg: McpServerConfig, caplog: pytest.LogCaptureFixture
) -> None:
    """复审 💭：外部注入 registry 多会话复用时跳过已注册桥接，不产生重名报错噪音。"""
    await manager.connect(SERVER, fake_cfg)
    registry = ToolRegistry()
    first = await manager.register_into(SERVER, registry)
    with caplog.at_level(logging.WARNING, logger="delta_agent_core.mcp"):
        second = await manager.register_into(SERVER, registry)
    assert first >= 3
    assert second == 0
    assert not any("registration failed" in r.message for r in caplog.records)


async def test_register_all_into_multi_servers(fake_cfg: McpServerConfig) -> None:
    manager = manager_for(make_factory())
    await manager.connect("a", fake_cfg)
    await manager.connect("b", fake_cfg)
    registry = ToolRegistry()
    total = await manager.register_all_into(registry)
    assert total >= 6
    assert "mcp__a__echo" in registry.names()
    assert "mcp__b__echo" in registry.names()


async def test_call_tool_success(manager: McpManager, fake_cfg: McpServerConfig) -> None:
    await manager.connect(SERVER, fake_cfg)
    result = await manager.call_tool(SERVER, "echo", {"text": "hi"})
    assert result.ok
    assert result.output == "echo:hi"


async def test_call_tool_server_error_is_failed_result(
    manager: McpManager, fake_cfg: McpServerConfig
) -> None:
    await manager.connect(SERVER, fake_cfg)
    result = await manager.call_tool(SERVER, "boom", {})
    assert not result.ok
    assert result.error == "mcp_tool_error"
    assert "boom" in result.output  # v2 SDK 包装文案不含原始异常文本


async def test_call_tool_timeout_fuse(manager: McpManager, fake_cfg: McpServerConfig) -> None:
    await manager.connect(SERVER, fake_cfg)
    cfg = fake_cfg.model_copy(update={"timeout_ms": 100})
    await manager.disconnect(SERVER)
    await manager.connect(SERVER, cfg)
    result = await manager.call_tool(SERVER, "slow", {})
    assert not result.ok
    assert result.error == "mcp_timeout"


async def test_call_tool_not_connected_triggers_reconnect(
    fake_cfg: McpServerConfig,
) -> None:
    """连接已断但配置仍在 → call_tool 自动重连一次后执行成功（断线自愈）。"""
    manager = manager_for(make_factory())
    manager._configs[SERVER] = fake_cfg  # noqa: SLF001 — 断线后配置留存
    result = await manager.call_tool(SERVER, "echo", {"text": "hi"})
    assert result.ok
    assert result.output == "echo:hi"
    assert manager.has(SERVER)


async def test_reconnect_without_config_is_false() -> None:
    manager = manager_for(make_factory())
    assert await manager.reconnect("ghost") is False


async def test_reconnect_success_after_transient_failure(
    fake_cfg: McpServerConfig,
) -> None:
    """重连内部 ×3 尝试：第 1 次传输失败、第 2 次成功。"""
    factory = make_factory(build_echo_server(), fail_times=1)
    manager = manager_for(factory)
    manager._configs[SERVER] = fake_cfg  # noqa: SLF001
    assert await manager.reconnect(SERVER) is True
    assert manager.has(SERVER)
    assert factory.attempts["attempts"] == 2  # type: ignore[attr-defined]


async def test_reconnect_removed_after_three_failures(
    fake_cfg: McpServerConfig, caplog: pytest.LogCaptureFixture
) -> None:
    manager = manager_for(dead_factory())
    manager._configs[SERVER] = fake_cfg  # noqa: SLF001 — 模拟历史连接已断、配置仍在
    with caplog.at_level(logging.WARNING, logger="delta_agent_core.mcp"):
        ok = await manager.reconnect(SERVER)
    assert ok is False
    assert not manager.has(SERVER)  # 摘除
    assert SERVER not in manager._configs  # noqa: SLF001
    assert any("removed" in r.message and SERVER in r.message for r in caplog.records)


async def test_disconnect_all(fake_cfg: McpServerConfig) -> None:
    manager = manager_for(make_factory())
    await manager.connect("a", fake_cfg)
    await manager.connect("b", fake_cfg)
    await manager.disconnect_all()
    assert manager.servers() == []


async def test_registry_attach_mcp_via_manager(
    manager: McpManager, fake_cfg: McpServerConfig
) -> None:
    """ToolRegistry.attach_mcp 落地：连接 + 桥接一条龙。"""
    registry = ToolRegistry()
    ok = await registry.attach_mcp(manager, SERVER, fake_cfg)
    assert ok is True
    assert "mcp__test__echo" in registry.names()


async def test_registry_attach_mcp_failure_isolated(fake_cfg: McpServerConfig) -> None:
    registry = ToolRegistry()
    bad_manager = manager_for(dead_factory())
    ok = await registry.attach_mcp(bad_manager, "bad", fake_cfg)
    assert ok is False  # 失败不抛、不中断
    assert "mcp__bad__echo" not in registry.names()


def test_reconnect_attempt_count_three(fake_cfg: McpServerConfig) -> None:
    """重连 ×3 口径：工厂被调用 3 次后摘除。"""
    factory = dead_factory()
    manager = manager_for(factory)
    manager._configs[SERVER] = fake_cfg  # noqa: SLF001
    asyncio.run(manager.reconnect(SERVER))
    assert factory.attempts["attempts"] == 3  # type: ignore[attr-defined]
