"""交互式 REPL（T05）：Rich 流式渲染 + 斜杠命令骨架。

本模块的「REPL」指的是交互式会话循环（读入 → send → 流式渲染 → 继续），
不是 headless 单发（``headless.py``）也不是完整 TUI（Textual 属 P1-19/M4）。
``/plan`` ``/search`` 等斜杠命令为骨架占位（Plan 模式属 T07、检索属 T08），
仅提示归属，不实现任何逻辑。
"""

from __future__ import annotations

import asyncio

from rich.console import Console

from delta_agent_core.engine.base import RunInput
from delta_agent_core.session import SessionHandle, SessionService
from delta_agent_shared import DeltaError

from .ui.renderer import StreamRenderer

_SLASH_HELP = """斜杠命令：
  /help    显示本帮助
  /plan    Plan-and-Execute 模式（占位：属 T07）
  /search  会话检索（占位：属 T08）
  /exit    退出（或 Ctrl+C / Ctrl+D）"""


async def run_repl(
    service: SessionService,
    handle: SessionHandle,
    *,
    console: Console | None = None,
    first_text: str | None = None,
) -> None:
    """交互循环。``first_text`` 非空时先处理一次该输入（resume 续跑用）。"""
    con = console or Console()
    renderer = StreamRenderer(con)
    con.print(f"[bold]delta-py[/bold] 会话 [dim]{handle.session_id[:8]}…[/dim]（/help 查看命令）")

    pending = first_text
    while True:
        try:
            text = pending if pending is not None else con.input("[bold green]›[/bold green] ")
        except (EOFError, KeyboardInterrupt):
            con.print("\n[dim]再见[/dim]")
            return
        pending = None

        text = text.strip()
        if not text:
            continue
        if text.startswith("/"):
            if text in ("/exit", "/quit"):
                con.print("[dim]再见[/dim]")
                return
            if text == "/help":
                con.print(_SLASH_HELP)
                continue
            if text in ("/plan", "/search"):
                con.print(
                    f"[yellow]占位命令：{text[1:]} 属后续里程碑（T07/T08），尚未实现。[/yellow]"
                )
                continue
            con.print(f"[red]未知命令 {text}（/help 查看可用命令）[/red]")
            continue

        renderer.console.print()
        try:
            async for ev in service.send(handle.session_id, RunInput(text=text)):
                renderer.handle(ev)
        except DeltaError as exc:
            renderer.render_error(exc.message)
        except (KeyboardInterrupt, asyncio.CancelledError):
            # 流式期间 Ctrl+C：KeyboardInterrupt 是 BaseException，引擎/Provider
            # 的 except Exception 接不住；就地收口避免全栈 traceback
            con.print("\n[yellow]已中断（本轮可能未完整落库）[/yellow]")
            continue
        # 预算耗尽不退出 REPL：用户可继续追问（预算随会话累加，由引擎轮前守卫兜底）


__all__ = ["run_repl"]
