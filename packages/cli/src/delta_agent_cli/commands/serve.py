"""``delta-py serve``：启动本地 Web host（T08，P1-01）。

仅 127.0.0.1 监听（安全红线）；uvicorn 拥有唯一事件循环入口（CLI 约定 §1.5-6）。
"""

from __future__ import annotations

from typing import Annotated

import typer


def serve(
    host: Annotated[str, typer.Option("--host", help="监听地址（仅限 127.0.0.1）")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="监听端口")] = 8107,
) -> None:
    """启动本地 Web 控制台后端（API + SSE）。"""
    if host not in ("127.0.0.1", "localhost"):
        typer.echo("安全约定：host 仅允许 127.0.0.1/localhost", err=True)
        raise typer.Exit(1)
    import uvicorn

    uvicorn.run("delta_agent_host.app:create_app", factory=True, host=host, port=port)


__all__ = ["serve"]
