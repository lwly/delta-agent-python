"""流式渲染器（T05）：AgentEvent → Rich 终端增量渲染。

本模块的「渲染」指的是把引擎事件流转成终端输出（text/thinking 增量、工具卡、
diff 彩色），不是事件协议本身（见 shared ``events.py``）。M1 保持 Rich 打印
形态；Textual TUI 属 P1-19（M4）。
"""

from __future__ import annotations

from rich.console import Console
from rich.syntax import Syntax

from delta_agent_shared import AgentEvent


class StreamRenderer:
    """AgentEvent 流的终端渲染器。"""

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    def handle(self, ev: AgentEvent) -> None:
        if ev.type == "text_delta" and ev.text:
            self.console.print(ev.text, end="")
        elif ev.type == "thinking_delta" and ev.text:
            self.console.print(ev.text, end="", style="dim")
        elif ev.type == "tool_call_start" and ev.call is not None:
            self.console.print()
            self.console.print(f"⚙ [bold]{ev.call.name}[/bold]", end="")
            if ev.call.arguments:
                self.console.print(f" {ev.call.arguments}", style="dim", end="")
            self.console.print()
        elif ev.type == "tool_result" and ev.result is not None:
            result = ev.result
            mark = "[green]✓[/green]" if result.ok else "[red]✗[/red]"
            self.console.print(f"  {mark} {result.call_id}")
            if not result.ok:
                self.console.print(f"  [red]{result.output}[/red]")
            elif looks_like_diff(result.output):
                self.console.print(Syntax(result.output, "diff", theme="monokai"))
        elif ev.type == "budget_warning":
            if ev.used_pct is not None:
                self.console.print(f"\n⚠ [yellow]{ev.used_pct:.0%}[/yellow]")
            else:
                self.console.print("\n⚠ [yellow]预算预警[/yellow]")
        elif ev.type == "compact_start":
            self.console.print(f"\n[dim]上下文压缩中（{ev.before_tokens} tokens）…[/dim]")
        elif ev.type == "compact_done":
            before, after = ev.before_tokens, ev.after_tokens
            self.console.print(f"[dim]压缩完成：{before} → {after} tokens[/dim]")
        elif ev.type == "error" and ev.error is not None:
            self.console.print(f"\n[red]错误：{ev.error.message}[/red]")
        elif ev.type == "usage_summary" and ev.usage is not None:
            u = ev.usage
            self.console.print(
                f"\n[dim]用量：输入 {u.input_tokens} / 输出 {u.output_tokens} tokens，"
                f"成本 ${u.cost:.4f}[/dim]"
            )
        elif ev.type == "done":
            self.console.print()

    def render_error(self, message: str) -> None:
        self.console.print(f"[red]错误：{message}[/red]")

    def render_info(self, message: str) -> None:
        self.console.print(f"[dim]{message}[/dim]")


def looks_like_diff(text: str) -> bool:
    """粗判输出是否为 diff 形态（彩色渲染用；误判只影响配色不影响内容）。"""
    lines = text.splitlines()
    return any(
        line.startswith(("--- ", "+++ ", "@@", "+", "-")) for line in lines[:5]
    )


__all__ = ["StreamRenderer", "looks_like_diff"]
