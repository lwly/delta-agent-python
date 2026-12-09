"""delta-py CLI 入口（T05/T08）：Typer app + 唯一 asyncio.run 收口（各命令内部）。"""

from __future__ import annotations

import typer

from .commands import (
    changes,
    chat,
    dispatch,
    expert,
    hooks,
    logs,
    mcp,
    models,
    notify,
    onboarding,
    replay,
    resume,
    run,
    sandbox,
    serve,
    usage,
)
from .commands.cron import cron_app
from .commands.evals import evals_app

app = typer.Typer(
    name="delta-py",
    help=(
        "delta-agent Python 版 —— AI Coding Agent CLI"
        "（M4：chat / run / replay / models / mcp / serve / changes / rollback /"
        " dispatch / expert / hooks / sandbox / cron / notify / usage）。"
    ),
    no_args_is_help=True,
)

app.command(name="chat")(chat.chat)
app.command(name="run")(run.run)
app.command(name="resume")(resume.resume)
app.command(name="replay")(replay.replay)
app.command(name="serve")(serve.serve)
app.command(name="changes")(changes.changes)
app.command(name="rollback")(changes.rollback)
app.command(name="dispatch")(dispatch.dispatch)
app.add_typer(models.app)
app.add_typer(mcp.app)
app.add_typer(expert.app)
app.add_typer(hooks.hooks_app, name="hooks")
app.add_typer(sandbox.sandbox_app, name="sandbox")
app.add_typer(cron_app, name="cron")
app.add_typer(notify.notify_app, name="notify")
app.add_typer(onboarding.app)
app.add_typer(evals_app, name="evals")
app.command(name="usage")(usage.usage)
app.command(name="logs")(logs.logs)


@app.callback()
def main() -> None:
    """delta-agent Python 版 —— AI Coding Agent CLI。"""


if __name__ == "__main__":
    app()
