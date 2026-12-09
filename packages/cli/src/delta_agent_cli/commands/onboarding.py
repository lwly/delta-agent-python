"""``delta-py onboarding``：项目 onboarding 状态管理（T14，P1-18 F-34）。

状态机 pending→draft→confirmed/skipped；``run --force`` 可从任意状态重跑。
``confirm`` 的红线：目标文件（agent.md / MEMORY.md）已存在时**绝不覆盖**，
草案保留并提示手工合并。
"""

from __future__ import annotations

import asyncio
from typing import Annotated

import typer
from rich.console import Console

from delta_agent_core.onboarding.index import (
    confirm_drafts,
    load_state,
    run_onboarding,
    skip_onboarding,
)
from delta_agent_core.providers.resolver import resolve_provider
from delta_agent_shared import DeltaError

app = typer.Typer(
    name="onboarding", help="项目 onboarding（agent.md/MEMORY.md 草案）", no_args_is_help=True
)

_OUTCOME_LABELS = {
    "written": "[green]已写入[/green]",
    "conflict": "[yellow]目标已存在，未覆盖（草案保留，请手工合并）[/yellow]",
    "missing": "[dim]无草案[/dim]",
}


def _fail(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(1)


def _root(project_root: str | None) -> str:
    import os

    return project_root or os.getcwd()


@app.command(name="status")
def status(
    project_root: Annotated[str | None, typer.Option("--root", help="项目根目录")] = None,
) -> None:
    """查看 onboarding 状态与草案文件。"""
    root = _root(project_root)
    state = load_state(root)
    con = Console()
    con.print(f"状态：[bold]{state.status}[/bold]（auto={'开' if state.auto else '关'}）")
    if state.summary:
        con.print(f"项目摘要：{state.summary}")
    from pathlib import Path

    from delta_agent_shared import ConfigDirs

    base = ConfigDirs.project_dir(Path(root))
    for name in ("agent.md.draft", "MEMORY.md.draft", "agent.md", "MEMORY.md"):
        p = base / name
        mark = "[green]✓[/green]" if p.is_file() else "[dim]·[/dim]"
        con.print(f"  {mark} {p}")


@app.command(name="run")
def run(
    force: Annotated[bool, typer.Option("--force", help="已生成过也强制重跑")] = False,
    provider: Annotated[str | None, typer.Option("--provider", "-p", help="Provider id")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="模型名")] = None,
    project_root: Annotated[str | None, typer.Option("--root", help="项目根目录")] = None,
) -> None:
    """立即执行一次扫描 + LLM 草案生成（同步）。"""
    root = _root(project_root)
    try:
        prov = resolve_provider(provider)
    except DeltaError as exc:
        _fail(exc.message)
    try:
        state = asyncio.run(run_onboarding(prov, root, model=model or "", force=force))
    except DeltaError as exc:
        _fail(f"onboarding 失败：{exc.message}")
    con = Console()
    con.print(f"[green]草案已生成[/green]，状态：{state.status}")
    if state.summary:
        con.print(f"项目摘要：{state.summary}")
    con.print("可用 `delta-py onboarding confirm` 落正式文件（目标存在绝不覆盖）")


@app.command(name="confirm")
def confirm(
    project_root: Annotated[str | None, typer.Option("--root", help="项目根目录")] = None,
) -> None:
    """确认草案：agent.md.draft/MEMORY.md.draft → 正式文件（目标存在绝不覆盖）。"""
    root = _root(project_root)
    outcomes = confirm_drafts(root)
    con = Console()
    all_missing = True
    for name, outcome in outcomes.items():
        con.print(f"{name}: {_OUTCOME_LABELS[outcome]}")
        if outcome != "missing":
            all_missing = False
    if all_missing:
        con.print("[dim]没有可确认的草案（先运行 delta-py onboarding run）[/dim]")
    else:
        con.print("确认产物经既有注入链生效：agent.md → L3 项目层，MEMORY.md → L7 记忆层")


@app.command(name="skip")
def skip(
    project_root: Annotated[str | None, typer.Option("--root", help="项目根目录")] = None,
) -> None:
    """跳过 onboarding（状态置 skipped，不再自动触发）。"""
    state = skip_onboarding(_root(project_root))
    typer.echo(f"已跳过 onboarding（状态：{state.status}）")


__all__ = ["app"]
