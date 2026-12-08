"""``delta-py resume``：恢复历史会话（T05）。"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK, DeltaError

from ..repl import run_repl
from ..runtime import RunOptions, create_service


async def _run(session_id: str | None, list_only: bool, opts: RunOptions) -> int:
    con = Console()
    try:
        service = await create_service(opts)
    except Exception as exc:  # noqa: BLE001
        typer.echo(str(exc), err=True)
        return EXIT_GENERIC_ERROR

    try:
        project_id = await service.ensure_project(opts.project_root)
        if list_only:
            table = Table(title="历史会话")
            table.add_column("ID")
            table.add_column("标题")
            table.add_column("模式")
            table.add_column("更新时间")
            for row in await service.list_sessions(project_id):
                table.add_row(row.id, row.title, row.mode, row.updated_at)
            con.print(table)
            return EXIT_OK
        if session_id is None:
            latest = await service.latest_session(project_id)
            if latest is None:
                typer.echo("该项目暂无历史会话（先用 delta-py chat 发起对话）", err=True)
                return EXIT_GENERIC_ERROR
            session_id = latest.id
        handle = await service.resume(session_id)
        # 归属校验：会话必须属于当前目录注册的项目（沙箱 project_root 与会话内容对齐）
        if handle.project_id != project_id:
            typer.echo(
                f"会话 {session_id} 不属于当前项目（请在会话所属项目目录下 resume）", err=True
            )
            return EXIT_GENERIC_ERROR
        await run_repl(service, handle)
        return EXIT_OK
    except DeltaError as exc:
        typer.echo(exc.message, err=True)
        return EXIT_GENERIC_ERROR
    finally:
        await service.close()


def resume(
    session_id: Annotated[str | None, typer.Argument(help="会话 ID（缺省恢复最近会话）")] = None,
    list_sessions: Annotated[bool, typer.Option("--list", help="列出历史会话")] = False,
    provider: Annotated[str | None, typer.Option("--provider", "-p")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m")] = None,
    permission: Annotated[str, typer.Option("--permission", "-P")] = "default",
    yolo: Annotated[bool, typer.Option("--yolo")] = False,
    max_cost: Annotated[float | None, typer.Option("--max-cost")] = None,
    max_turns: Annotated[int, typer.Option("--max-turns")] = 50,
) -> None:
    """恢复历史会话并继续对话（历史自动恢复进上下文）。"""
    opts = RunOptions(
        provider=provider,
        model=model or "",
        permission=permission,
        yolo=yolo,
        max_cost=max_cost,
        max_turns=max_turns,
        project_root=os.getcwd(),
        interactive=not list_sessions,
    )
    exit_code = asyncio.run(_run(session_id, list_sessions, opts))
    if exit_code != 0:
        raise typer.Exit(exit_code)


__all__ = ["resume"]
