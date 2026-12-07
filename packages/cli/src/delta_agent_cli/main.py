"""delta-py CLI 入口骨架（T01 占位；chat/resume/models 命令与唯一 asyncio.run() 属 T05）。"""

from __future__ import annotations

import typer

app = typer.Typer(
    name="delta-py",
    help="delta-agent Python 版 CLI（M1 骨架：命令由 T05 交付）。",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """delta-agent Python 版 —— AI Coding Agent CLI（命令由 T05 交付）。"""


if __name__ == "__main__":
    app()