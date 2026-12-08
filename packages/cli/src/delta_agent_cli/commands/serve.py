"""``delta-py serve``：启动本地 Web host（T08，P1-01）。

仅 127.0.0.1 监听（安全红线）；uvicorn 拥有唯一事件循环入口（CLI 约定 §1.5-6）。
T13：serve 缺省托管 cron 调度器（``--cron auto|off``，环境变量
``DELTA_CRON_DISABLE_AUTOTICK`` 等价 off）。
"""

from __future__ import annotations

import os
from typing import Annotated

import typer


def serve(
    host: Annotated[str, typer.Option("--host", help="监听地址（仅限 127.0.0.1）")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="监听端口")] = 8107,
    cron: Annotated[
        str, typer.Option("--cron", help="cron 调度器托管：auto / off")
    ] = "auto",
) -> None:
    """启动本地 Web 控制台后端（API + SSE + cron 调度托管）。"""
    if host not in ("127.0.0.1", "localhost"):
        typer.echo("安全约定：host 仅允许 127.0.0.1/localhost", err=True)
        raise typer.Exit(1)
    if cron not in ("auto", "off"):
        typer.echo("--cron 仅支持 auto/off", err=True)
        raise typer.Exit(1)
    if os.environ.get("DELTA_CRON_DISABLE_AUTOTICK"):
        cron = "off"
    # uvicorn.run 不支持给 factory 传参——经环境变量转交 create_app
    os.environ["DELTA_CRON_MODE"] = cron
    import uvicorn

    uvicorn.run("delta_agent_host.app:create_app", factory=True, host=host, port=port)


__all__ = ["serve"]
