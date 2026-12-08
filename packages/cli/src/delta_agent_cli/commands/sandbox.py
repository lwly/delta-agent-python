"""``delta-py sandbox``：容器级沙箱运维命令（T12，F-30）。

status / pull / gc / enable / disable。探测/拉取/清理经 ``SandboxRuntime``
（与工具链同一数据源）；``enable/disable`` 写用户级 sandbox.json 的 mode 字段。
显式指定 docker 但不可用时退出码 1。
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal, cast

import typer
from rich.console import Console
from rich.table import Table

from delta_agent_core.sandbox.config import update_user_sandbox_mode
from delta_agent_core.sandbox.runtime import (
    SandboxRuntime,
    SandboxRuntimeDeps,
    create_sandbox_runtime,
)
from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK

sandbox_app = typer.Typer(help="容器级沙箱（Seatbelt/Docker）状态与运维")


def _build_runtime(project_root: str) -> SandboxRuntime:
    return create_sandbox_runtime(
        SandboxRuntimeDeps(
            project_root=project_root,
            session_id="cli-sandbox-cmd",
            project_id="cli-sandbox-cmd",
            interactive=False,
        )
    )


async def _status(project_root: str) -> int:
    con = Console()
    runtime = _build_runtime(project_root)
    st = await runtime.status(refresh=True)
    table = Table(title="沙箱状态")
    table.add_column("项")
    table.add_column("值")
    table.add_row("模式", st.mode)
    table.add_row("enforce", str(st.enforce))
    table.add_row("fallback", st.fallback)
    table.add_row("network", st.network)
    if st.mode == "docker":
        table.add_row("镜像", f"{st.image}{'（本地已有）' if st.image_present else '（未拉取）'}")
    if st.mode == "seatbelt":
        table.add_row("后端", "/usr/bin/sandbox-exec（macOS 自带）")
    table.add_row("探测", f"{'可用' if st.probe.available else '不可用'}：{st.probe.detail}")
    if st.residues:
        table.add_row("残留容器", ", ".join(st.residues))
    con.print(table)
    for w in st.warnings:
        con.print(f"[yellow]⚠ {w.message}[/yellow]")
    for err in st.errors:
        con.print(f"[red]✗ {err.message}[/red]")
    # 显式指定 docker 但后端不可用 → 退出码 1（T12 验收口径）
    return EXIT_OK if st.probe.available else EXIT_GENERIC_ERROR


async def _pull(project_root: str, image: str | None) -> int:
    con = Console()
    runtime = _build_runtime(project_root)
    result = await runtime.pull(image)
    con.print(f"[green]{result.detail}[/green]" if result.ok else f"[red]{result.detail}[/red]")
    return EXIT_OK if result.ok else EXIT_GENERIC_ERROR


async def _gc(project_root: str) -> int:
    con = Console()
    runtime = _build_runtime(project_root)
    result = await runtime.gc()
    if result.removed == 0:
        con.print("[dim]无残留容器[/dim]")
    else:
        for name in result.names:
            con.print(f"[green]已清理[/green] {name}")
        con.print(f"共清理 {result.removed} 个残留容器")
    return EXIT_OK


@sandbox_app.command(name="status")
def status_cmd(
    project_root: Annotated[str, typer.Option("--project-root", help="项目根")] = ".",
) -> None:
    """查看生效沙箱配置与后端可用性。"""
    exit_code = asyncio.run(_status(project_root))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


@sandbox_app.command(name="pull")
def pull_cmd(
    image: Annotated[str | None, typer.Argument(help="镜像名（缺省取配置）")] = None,
    project_root: Annotated[str, typer.Option("--project-root", help="项目根")] = ".",
) -> None:
    """预拉取沙箱镜像。"""
    exit_code = asyncio.run(_pull(project_root, image))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


@sandbox_app.command(name="gc")
def gc_cmd(
    project_root: Annotated[str, typer.Option("--project-root", help="项目根")] = ".",
) -> None:
    """清理全部残留容器（崩溃兜底）。"""
    exit_code = asyncio.run(_gc(project_root))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


@sandbox_app.command(name="enable")
def enable_cmd(
    mode: Annotated[
        str,
        typer.Option("--mode", help="启用的后端：seatbelt（缺省，macOS）或 docker"),
    ] = "seatbelt",
    project_root: Annotated[str, typer.Option("--project-root", help="项目根")] = ".",
) -> None:
    """启用沙箱（写用户级 sandbox.json 的 mode 字段）。"""
    con = Console()
    if mode not in ("seatbelt", "docker", "local"):
        con.print(f"[red]未知模式: {mode}（可选 seatbelt / docker / local）[/red]")
        raise typer.Exit(EXIT_GENERIC_ERROR)
    try:
        result = update_user_sandbox_mode(
            cast(Literal["local", "seatbelt", "docker"], mode)
        )
    except Exception as exc:  # noqa: BLE001 — 坏 JSON / 权限问题 → 退出码 1
        con.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_GENERIC_ERROR) from None
    con.print(f"[green]已启用 {mode}[/green]（{result.path}）")
    if mode == "docker":
        con.print("[dim]首次运行会自动拉取镜像；可用 delta-py sandbox pull 预热[/dim]")


@sandbox_app.command(name="disable")
def disable_cmd(
    project_root: Annotated[str, typer.Option("--project-root", help="项目根")] = ".",
) -> None:
    """禁用沙箱（mode 回 local，历史直执行）。"""
    con = Console()
    try:
        result = update_user_sandbox_mode("local")
    except Exception as exc:  # noqa: BLE001
        con.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_GENERIC_ERROR) from None
    con.print(f"[green]已禁用沙箱（mode=local）[/green]（{result.path}）")


__all__ = ["sandbox_app"]
