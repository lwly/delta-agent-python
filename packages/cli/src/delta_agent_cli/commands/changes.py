"""``delta-py changes`` / ``delta-py rollback``：文件变更汇总与一键回滚（T09，P1-09）。

两条命令只读会话库（不需要 Provider/密钥），直接打开 SessionStore +
FileChangeStore；rollback 需要工作根解析（worktree 挂载时以持久字段为准）。
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from delta_agent_core.changes.store import FileChangeStore
from delta_agent_core.session.store import SessionStore
from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK, ConfigDirs


async def _changes(session_id: str) -> int:
    con = Console()
    store = await SessionStore.create(ConfigDirs.db_path())
    try:
        row = await store.get_session(session_id)
        if row is None:
            typer.echo(f"会话不存在: {session_id}", err=True)
            return EXIT_GENERIC_ERROR
        summary = await FileChangeStore(store.conn).summary(session_id)
        table = Table(title=f"会话 {session_id[:8]}… 文件变更")
        table.add_column("检查点")
        table.add_column("文件")
        table.add_column("工具")
        table.add_column("状态")
        table.add_column("时间")
        for f in summary.files:
            table.add_row(
                str(f.id),
                f.path,
                f.tool,
                "[yellow]已回滚[/yellow]" if f.rolled_back else "[green]生效中[/green]",
                f.created_at,
            )
        con.print(table)
        con.print(
            f"共 {summary.total} 条：生效中 {summary.pending}，已回滚 {summary.rolled_back}"
        )
        return EXIT_OK
    finally:
        await store.close()


def changes(
    session_id: Annotated[str, typer.Argument(help="会话 ID")],
) -> None:
    """查看会话的文件变更 diff 汇总。"""
    exit_code = asyncio.run(_changes(session_id))
    if exit_code != 0:
        raise typer.Exit(exit_code)


async def _rollback(session_id: str, before_id: int | None) -> int:
    con = Console()
    store = await SessionStore.create(ConfigDirs.db_path())
    try:
        row = await store.get_session(session_id)
        if row is None:
            typer.echo(f"会话不存在: {session_id}", err=True)
            return EXIT_GENERIC_ERROR
        project = await store.get_project(row.project_id)
        project_root = project.root_path if project is not None else os.getcwd()
        result = await FileChangeStore(store.conn).rollback_to(
            session_id, project_root, before_id=before_id
        )
        for err in result.errors:
            con.print(f"[red]{err}[/red]")
        for path in result.restored:
            con.print(f"[green]已恢复[/green] {path}")
        if not result.ok:
            return EXIT_GENERIC_ERROR
        con.print(f"回滚完成：{len(result.rolled_back_ids)} 条变更已恢复")
        return EXIT_OK
    finally:
        await store.close()


def rollback(
    session_id: Annotated[str, typer.Argument(help="会话 ID")],
    to: Annotated[
        str | None,
        typer.Option("--to", help="回滚到指定检查点 ID（含其后变更）；缺省回滚全部"),
    ] = None,
) -> None:
    """一键回滚会话的文件变更（恢复快照内容；不自动 git 操作）。"""
    before_id: int | None = None
    if to is not None:
        try:
            before_id = int(to)
        except ValueError:
            typer.echo(f"--to 需为检查点 ID（整数），收到: {to}", err=True)
            raise typer.Exit(EXIT_GENERIC_ERROR) from None
    exit_code = asyncio.run(_rollback(session_id, before_id))
    if exit_code != 0:
        raise typer.Exit(exit_code)


__all__ = ["changes", "rollback"]
