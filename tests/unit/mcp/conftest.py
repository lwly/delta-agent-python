"""tests/unit/mcp 夹具：内存假 transport 的 manager/cfg 注入。"""

from __future__ import annotations

import pytest
from fake_server import build_echo_server, make_factory

from delta_agent_core.mcp import McpManager, McpServerConfig


@pytest.fixture
def echo_factory() -> object:
    return make_factory(build_echo_server())


@pytest.fixture
def manager(echo_factory: object) -> McpManager:
    return McpManager(transport_factory=echo_factory, reconnect_backoff_s=0.01)


@pytest.fixture
def fake_cfg() -> McpServerConfig:
    # 工厂不消费 command/url；仅为满足「二选一」校验
    return McpServerConfig(command="unused")
