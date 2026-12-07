"""delta-py CLI 入口（T05）：Typer app + 唯一 asyncio.run 收口（各命令内部）。"""

from __future__ import annotations

import typer

from .commands import chat, mcp, models, resume

app = typer.Typer(
    name="delta-py",
    help="delta-agent Python 版 —— AI Coding Agent CLI（M2：chat / resume / models / mcp）。",
    no_args_is_help=True,
)

app.command(name="chat")(chat.chat)
app.command(name="resume")(resume.resume)
app.add_typer(models.app)
app.add_typer(mcp.app)


@app.callback()
def main() -> None:
    """delta-agent Python 版 —— AI Coding Agent CLI。"""


if __name__ == "__main__":
    app()
