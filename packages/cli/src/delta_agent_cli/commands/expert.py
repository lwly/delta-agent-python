"""``delta-py expert``：专家包查看（T11，P1-17）。

list 列出用户级 + 项目级发现的专家包（同名项目级覆盖用户级，只显示生效包）；
show 展示单包详情（类型/职业/技能/工具白名单/成员与入口）。
"""

from __future__ import annotations

import os
from typing import Annotated

import typer

app = typer.Typer(name="expert", help="专家包（expert）发现与查看。")


def _store() -> object:
    from delta_agent_core.experts.store import ExpertStore

    return ExpertStore(os.getcwd())


@app.command("list")
def list_cmd() -> None:
    """列出当前可用的专家包（用户级 < 项目级，同名项目级覆盖）。"""
    store = _store()
    names = store.names()  # type: ignore[attr-defined]
    if not names:
        typer.echo("（未发现专家包。放置于 ~/.delta-py/experts/ 或 <项目>/.delta-py/experts/）")
        return
    for name in names:
        pkg = store.get(name)  # type: ignore[attr-defined]
        assert pkg is not None
        line = f"{name}  [{pkg.expert_type or '?'}]  {pkg.display_name or name}"
        if pkg.profession:
            line += f" — {pkg.profession}"
        if pkg.errors:
            line += f"（errors: {len(pkg.errors)}）"
        typer.echo(line)


@app.command("show")
def show(name: Annotated[str, typer.Argument(help="专家包名")]) -> None:
    """显示一个专家包详情（含成员与错误清单）。"""
    pkg = _store().get(name)  # type: ignore[attr-defined]
    if pkg is None:
        typer.echo(f"专家包不存在: {name}", err=True)
        raise typer.Exit(1)
    typer.echo(f"name: {pkg.name}")
    typer.echo(f"display_name: {pkg.display_name or '-'}")
    typer.echo(f"expert_type: {pkg.expert_type or '-'}")
    typer.echo(f"version: {pkg.version or '-'}")
    typer.echo(f"profession: {pkg.profession or '-'}")
    typer.echo(f"skills: {', '.join(pkg.skills) or '-'}")
    typer.echo(f"tools: {', '.join(pkg.tools) or '-'}")
    entry = pkg.entry
    typer.echo(f"entry: {pkg.entry_name or '-'}" + ("（缺失）" if entry is None else ""))
    if pkg.members:
        typer.echo("members:")
        for member_name, member in sorted(pkg.members.items()):
            is_lead = pkg.expert_type == "team" and member_name == pkg.entry_name
            marker = " *lead*" if is_lead else ""
            typer.echo(f"  - {member_name}{marker}: {member.display_name or '-'}")
    if pkg.errors:
        typer.echo("errors:")
        for err in pkg.errors:
            typer.echo(f"  - {err}")


__all__ = ["app"]
