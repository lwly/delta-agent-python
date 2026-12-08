"""``delta-py dispatch``：委派任务最小入口（T10，P1-16，F-58）。

Python 版无 TUI：host API（POST /api/projects/{id}/router）为主入口，本命令
为最小 CLI 驱动——创建 Router 会话并驱动 pump 循环至收口，事件精简渲染。
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated

import typer

from delta_agent_shared import DeltaError


async def _dispatch(goal: str, executor: str) -> int:
    from delta_agent_core.router.dispatcher import RouterDispatcher
    from delta_agent_core.router.preflight import ensure_pump_startable
    from delta_agent_core.session import SessionService
    from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK

    service = await SessionService.create(project_root=os.getcwd())
    try:
        project_id = await service.ensure_project(os.getcwd())
        dispatcher = RouterDispatcher(
            service.store,
            service.provider,
            project_root=os.getcwd(),
            default_executor=executor,
        )
        router_session_id = await dispatcher.create_router_session(
            project_id, goal, executor=executor
        )
        await ensure_pump_startable(service.store, service.provider, router_session_id)
        async for event in dispatcher.pump(router_session_id):
            if event.type == "text_delta" and event.text:
                typer.echo(event.text, nl=False)
            elif event.type == "tool_call_start" and event.call is not None:
                typer.echo(f"\n[dispatch] {event.call.name} {event.call.arguments[:200]}")
            elif event.type == "error" and event.error is not None:
                typer.echo(f"\n[error] {event.error.message}", err=True)
        typer.echo("\n[done] pump 收口")
        return EXIT_OK
    except DeltaError as exc:
        typer.echo(exc.message, err=True)
        return EXIT_GENERIC_ERROR
    finally:
        await service.close()


def dispatch(
    goal: Annotated[str, typer.Argument(help="委派目标")],
    executor: Annotated[
        str | None, typer.Option("--executor", "-e", help="Worker 执行器（模型 id）")
    ] = None,
) -> None:
    """创建 Router 会话并驱动委派 pump 循环（host API 为主入口）。"""
    exit_code = asyncio.run(_dispatch(goal, executor or ""))
    raise typer.Exit(exit_code)


__all__ = ["dispatch"]
