"""最小 stdio MCP 服务器（T06 W2 stdio 集成测试夹具）：单工具 echo。"""

from __future__ import annotations

import asyncio

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("echo-stdio", version="0.1.0")


@mcp.tool(description="回显工具")
def echo(text: str) -> str:
    return f"echo:{text}"


if __name__ == "__main__":
    asyncio.run(mcp.run("stdio"))
