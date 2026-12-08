"""``delta-py replay``：会话时间线回放（T08，P1-05）。

按 user 消息切分任务边界：相邻两条 user 消息之间的全部消息（assistant/tool）
归属前一条 user 开启的任务段；只读渲染，不触碰引擎。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Annotated

import typer
from rich.console import Console

from delta_agent_core.session.store import SessionStore
from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK, ConfigDirs, Message


@dataclass
class TaskSegment:
    """一个任务段：一条 user 消息开启，收纳其后 assistant/tool 消息。"""

    user_text: str
    events: list[Message] = field(default_factory=list)


def split_tasks(messages: list[Message]) -> list[TaskSegment]:
    """按 user 消息切分任务边界（P1-05 口径）。"""
    segments: list[TaskSegment] = []
    current: TaskSegment | None = None
    for msg in messages:
        if msg.role == "user":
            current = TaskSegment(user_text=msg.content)
            segments.append(current)
        elif current is not None:
            current.events.append(msg)
    return segments


def render_segments(segments: list[TaskSegment], console: Console) -> None:
    for idx, seg in enumerate(segments, start=1):
        console.rule(f"任务 {idx}")
        console.print(f"[bold cyan]user[/] {seg.user_text}")
        for msg in seg.events:
            if msg.role == "assistant":
                if msg.content:
                    console.print(f"[bold green]assistant[/] {msg.content}")
                for call in msg.tool_calls or []:
                    console.print(f"[bold green]assistant[/] 调用工具 [magenta]{call.name}[/]")
            elif msg.role == "tool":
                console.print(f"[yellow]tool[/] {msg.content[:200]}")


async def _replay(session_id: str, project_id: str | None) -> int:
    store = await SessionStore.create(ConfigDirs.db_path())
    try:
        row = await store.get_session(session_id)
        if row is None:
            typer.echo(f"会话不存在: {session_id}", err=True)
            return EXIT_GENERIC_ERROR
        if project_id is not None and row.project_id != project_id:
            typer.echo("会话不属于指定项目", err=True)
            return EXIT_GENERIC_ERROR
        messages = await store.list_messages(session_id)
        console = Console()
        console.print(f"[bold]会话[/] {session_id}（mode={row.mode}，消息 {len(messages)} 条）")
        segments = split_tasks(messages)
        render_segments(segments, console)
        console.print(f"[bold]共 {len(segments)} 个任务段[/]")
        return EXIT_OK
    finally:
        await store.close()


def replay(
    session_id: Annotated[str, typer.Argument(help="会话 id")],
    project: Annotated[str | None, typer.Option("--project", help="校验所属项目 id")] = None,
) -> None:
    """按任务边界回放会话时间线（只读）。"""
    exit_code = asyncio.run(_replay(session_id, project))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


__all__ = ["replay", "split_tasks"]
