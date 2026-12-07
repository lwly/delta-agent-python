"""MCP 接入包（T06 W2）：配置读写 + 连接管理 + 工具桥接。

本包的「MCP」指的是 Model Context Protocol 服务器接入（stdio / streamable HTTP），
**不是** Provider 配置（``providers/``）或 CLI 命令实现（``delta_agent_cli``）。
"""

from __future__ import annotations

from .bridge import McpToolBridge
from .config import (
    McpConfigFile,
    McpServerConfig,
    load_mcp_config,
    read_mcp_config_file,
    save_mcp_config,
)
from .manager import McpManager, decrypt_mcp_headers, default_transport_factory

__all__ = [
    "McpConfigFile",
    "McpManager",
    "McpServerConfig",
    "McpToolBridge",
    "decrypt_mcp_headers",
    "default_transport_factory",
    "load_mcp_config",
    "read_mcp_config_file",
    "save_mcp_config",
]
