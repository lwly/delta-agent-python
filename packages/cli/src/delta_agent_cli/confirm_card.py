"""Rich 确认卡（T05）：PermissionGateway 挂起-恢复协议的 CLI 侧实现。

本模块的「确认卡」指的是 default 档高危工具（confirm 档 / yolo 白名单外命令）
的终端确认交互：展示工具名、原因与参数 JSON，用户可选 允许(a) / 编辑参数(e) /
拒绝(n)。拒绝 → ``ConfirmResult(approved=False)``；编辑 → 解析新 JSON 后批准
（``args`` 回传，registry 复验 required）。

M1 形态为 Rich Prompt；Textual 卡片属 P1-19（M4）。``console`` 参数可注入
（测试用 StringIO Console 驱动，不碰真实 stdin）。
"""

from __future__ import annotations

import json
from typing import Any

import rich.prompt
from rich.console import Console
from rich.json import JSON
from rich.panel import Panel

from delta_agent_core.tools.base import ConfirmResult
from delta_agent_shared import ConfirmRequest

_RICH_CONSOLE = Console()


def _get_console(console: Console | None) -> Console:
    return console or _RICH_CONSOLE


def _prompt_choice(console: Console) -> str:
    return rich.prompt.Prompt.ask(
        "[bold]确认该操作？[/bold]",
        choices=["a", "e", "n"],
        default="n",
        console=console,
    )


def _edit_args(req: ConfirmRequest, console: Console) -> dict[str, Any] | None:
    """编辑参数：输入新 JSON；解析失败返回 None（循环重问）。"""
    console.print("[dim]输入编辑后的参数 JSON（直接回车保持原参数）：[/dim]")
    raw = rich.prompt.Prompt.ask("args", default="", console=console)
    if not raw.strip():
        return dict(req.args)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        console.print("[red]JSON 解析失败，请重试。[/red]")
        return None
    if not isinstance(value, dict):
        console.print("[red]参数必须是 JSON object，请重试。[/red]")
        return None
    return value


async def render_and_wait(
    req: ConfirmRequest, console: Console | None = None
) -> ConfirmResult:
    """渲染确认卡并阻塞等待用户决策（ConfirmResponder 协议签名）。"""
    con = _get_console(console)
    con.print(
        Panel(
            f"[bold]{req.tool}[/bold]\n[dim]{req.reason}[/dim]",
            title="需要确认",
            border_style="yellow",
        )
    )
    con.print(JSON.from_data(req.args))

    while True:
        choice = _prompt_choice(con)
        if choice == "a":
            return ConfirmResult(approved=True)
        if choice == "n":
            return ConfirmResult(approved=False, reason="用户拒绝了该操作")
        # e：编辑参数后批准
        edited = _edit_args(req, con)
        if edited is not None:
            return ConfirmResult(approved=True, args=edited)


__all__ = ["ConfirmResult", "render_and_wait"]
