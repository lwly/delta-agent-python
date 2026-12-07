"""McpToolBridge：MCP 工具 → AgentTool 桥接（命名 ``mcp__<server>__<tool>``）。

本模块的「桥接」指的是把 MCP 服务器暴露的工具描述包装成 ToolRegistry 可登记
的 AgentTool（执行时委托 McpManager），**不是**实现工具逻辑本身。

对齐 TS 版 ``McpManager.toAgentTool``：MCP 外部工具默认 ``danger=confirm``
（default 档需确认，yolo 武装后放行——权限语义复用 registry 管线）；
description 加 ``[MCP:<server>]`` 前缀标明来源（TS 版的 untrusted 包裹属
P1 批次，Python 版尚未实现，差异记录在 handoff 文档 T06 细化节）。
"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult, ToolSpec

from ..tools.base import AgentTool, ToolContext
from .manager import McpManager


class McpToolBridge(AgentTool):
    """单个 MCP 工具的桥接 AgentTool。"""

    def __init__(self, manager: McpManager, server_id: str, spec: ToolSpec) -> None:
        self._manager = manager
        self._server_id = server_id
        self._tool_name = spec.name
        self.name = f"mcp__{server_id}__{spec.name}"
        self.description = f"[MCP:{server_id}] {spec.description or spec.name}"
        self.schema: dict[str, Any] = spec.parameters or {"type": "object", "properties": {}}
        self.danger = "confirm"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await self._manager.call_tool(self._server_id, self._tool_name, args)


__all__ = ["McpToolBridge"]
