"""REPL 状态行（T15，P1-19）：spinner / 轮次进度 / tokens·费用 / todo 计数。

本模块的「状态行」指的是流式期间常驻底部的单行实时状态（Rich Live 承载），
不是 Textual 全屏 TUI（决策口径：不引入 Textual 依赖）。

- spinner 随 pending 工具调用进出（流式光标语义）；
- 显式指定 max_turns 时展示轮次进度条，缺省（50）只显示计数；
- tokens/费用常显（usage_summary 增量累加）；
- todo_write 后展示 N/M 完成进度。
"""

from __future__ import annotations

from rich.console import Console, Group
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from delta_agent_shared import AgentEvent

from .diff_view import extract_todo_progress
from .theme import Theme

_BAR_WIDTH = 12


def _bar(done: int, total: int, width: int = _BAR_WIDTH) -> str:
    filled = round(done / total * width) if total > 0 else 0
    return "█" * filled + "░" * (width - filled)


class StatusLine:
    """单轮流式状态行（start → on_event … → stop 生命周期）。"""

    def __init__(
        self,
        console: Console,
        *,
        max_turns: int | None = None,
        explicit_turns: bool = False,
        theme: Theme | None = None,
    ) -> None:
        self.console = console
        self.max_turns = max_turns
        self.explicit_turns = explicit_turns
        self.theme = theme or Theme()
        self.turn: int | None = None
        self.pending_tool: str | None = None
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost = 0.0
        self.todo: tuple[int, int] | None = None
        self._live: Live | None = None

    def start(self) -> None:
        self._live = Live(
            self._render(),
            console=self.console,
            transient=True,
            refresh_per_second=10,
        )
        self._live.start()

    def stop(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def on_event(self, ev: AgentEvent) -> None:
        """事件驱动的状态更新（与 StreamRenderer.handle 并行消费同一事件流）。"""
        if ev.turn is not None:
            self.turn = ev.turn
        if ev.type == "tool_call_start" and ev.call is not None:
            self.pending_tool = ev.call.name
        elif ev.type == "tool_result":
            self.pending_tool = None
            if ev.result is not None and ev.result.ok:
                progress = extract_todo_progress(ev.result.output)
                if progress is not None:
                    self.todo = progress
        elif ev.type == "usage_summary" and ev.usage is not None:
            self.input_tokens += ev.usage.input_tokens
            self.output_tokens += ev.usage.output_tokens
            self.cost += ev.usage.cost
        if self._live is not None:
            self._live.update(self._render())

    def _render(self) -> Group:
        label = f"⚙ {self.pending_tool} …" if self.pending_tool else "思考中…"
        spinner = Spinner(
            "dots", text=Text(f" {label}", style=self.theme.style("dim") or "dim"),
            style=self.theme.style("spinner") or "cyan",
        )

        info = Text()
        turn_label = self.turn if self.turn is not None else 0
        if self.explicit_turns and self.max_turns:
            info.append(
                f"轮次 {turn_label}/{self.max_turns} "
                f"[{_bar(turn_label, self.max_turns)}]  "
            )
        else:
            info.append(f"轮次 {turn_label}  ")
        info.append(f"in {self.input_tokens} / out {self.output_tokens} · ${self.cost:.4f}")
        if self.todo is not None:
            info.append(f"  todo {self.todo[0]}/{self.todo[1]} [{_bar(*self.todo, 8)}]")
        return Group(spinner, info)


__all__ = ["StatusLine", "_bar"]
