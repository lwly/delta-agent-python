"""``delta-py hooks``：查看两级钩子配置（T12，F-27）。

只读命令：加载用户级 + 项目级 hooks.json，表格展示事件/工具过滤/命令/超时，
不做执行（钩子真正的执行在会话工具链上）。
"""

from __future__ import annotations

import os
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from delta_agent_core.hooks.manager import load_hook_files

hooks_app = typer.Typer(help="Hook 系统查看与管理")


@hooks_app.command(name="list")
def list_hooks(
    home: Annotated[
        str | None,
        typer.Option("--home", help="用户目录覆盖（缺省 HOME；测试注入用）"),
    ] = None,
    project: Annotated[
        str | None,
        typer.Option("--project", help="项目根（缺省当前目录）"),
    ] = None,
) -> None:
    """查看用户级 + 项目级 hooks.json 合并结果。"""
    con = Console()
    files = load_hook_files(project or os.getcwd(), home_dir=home)
    if not files.hooks:
        con.print(
            "[dim]未配置任何钩子（配置：~/.delta-py/hooks.json 或 .delta-py/hooks.json）[/dim]"
        )
        if files.errors:
            for err in files.errors:
                con.print(f"[yellow]⚠ {err}[/yellow]")
        return
    table = Table(title=f"钩子配置（共 {len(files.hooks)} 条）")
    table.add_column("事件")
    table.add_column("来源")
    table.add_column("工具过滤")
    table.add_column("命令")
    table.add_column("超时")
    for h in files.hooks:
        timeout = f"{h.timeout_ms}ms" if h.timeout_ms is not None else "10000ms（默认）"
        table.add_row(h.event, h.source or "-", h.tool or "-", h.command, timeout)
    con.print(table)
    for err in files.errors:
        con.print(f"[yellow]⚠ {err}[/yellow]")


__all__ = ["hooks_app"]
