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
from delta_agent_core.media.images import load_image_attachment
from delta_agent_core.notify import notify_run_done
from delta_agent_core.session import SessionHandle, SessionService
from delta_agent_shared import DeltaError, ImageAttachment

from .ui.renderer import StreamRenderer
from .ui.status import StatusLine

_SLASH_HELP = """斜杠命令：
  /help      显示本帮助
  /plan      Plan-and-Execute 模式（占位：属 T07）
  /search    会话检索（占位：属 T08）
  /changes   本会话文件变更 diff 汇总（T09）
  /rollback [检查点ID]
             回滚本会话文件变更（缺省回滚全部，含确认）
  /image <路径...>
             暂存图片附件，随下一条消息发送
  /exit      退出（或 Ctrl+C / Ctrl+D）"""


def stage_images(text: str, pending: list[ImageAttachment], con: Console) -> bool:
    """``/image <路径...>``：加载并暂存图片附件（T14 P1-21）。

    返回 True 表示输入已被该命令消费；加载失败的路径逐个报错，合法的照常暂存。
    """
    from pathlib import Path

    args = text[len("/image") :].strip()
    if not args:
        con.print("[red]用法：/image <图片路径...>[/red]")
        return True
    loaded = 0
    for raw in args.split():
        try:
            att = load_image_attachment(Path(raw))
            if len(pending) + loaded >= 5:
                con.print(f"[red]单条消息最多 5 张图片，{raw} 未暂存[/red]")
                break
            pending.append(att)
            loaded += 1
            con.print(f"[green]已暂存[/green] {raw}（{att.media_type}）")
        except DeltaError as exc:
            con.print(f"[red]{exc.message}[/red]")
    con.print(f"[dim]当前待发送图片 {len(pending)} 张，随下一条消息发送[/dim]")
    return True

_SLASH_HELP = """斜杠命令：
  /help      显示本帮助
  /plan      Plan-and-Execute 模式（占位：属 T07）
  /search    会话检索（占位：属 T08）
  /changes   本会话文件变更 diff 汇总（T09）
  /rollback [检查点ID]
             回滚本会话文件变更（缺省回滚全部，含确认）
  /exit      退出（或 Ctrl+C / Ctrl+D）"""


async def _slash_changes(con: Console, service: SessionService, session_id: str) -> None:
    from rich.table import Table

    summary = await service.changes.summary(session_id)
    if not summary.files:
        con.print("[dim]本会话暂无文件变更快照[/dim]")
        return
    table = Table(title="文件变更")
    table.add_column("检查点")
    table.add_column("文件")
    table.add_column("工具")
    table.add_column("状态")
    for f in summary.files:
        table.add_row(
            str(f.id),
            f.path,
            f.tool,
            "[yellow]已回滚[/yellow]" if f.rolled_back else "[green]生效中[/green]",
        )
    con.print(table)
    con.print(f"共 {summary.total} 条：生效中 {summary.pending}，已回滚 {summary.rolled_back}")


async def _slash_rollback(
    con: Console, service: SessionService, session_id: str, before_id: int | None
) -> None:
    scope = f"检查点 {before_id} 及其后变更" if before_id is not None else "全部文件变更"
    answer = con.input(f"确认回滚本会话的{scope}？[y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        con.print("[dim]已取消[/dim]")
        return
    work_root = await service.resolve_work_root(session_id)
    result = await service.changes.rollback_to(session_id, work_root, before_id=before_id)
    for err in result.errors:
        con.print(f"[red]{err}[/red]")
    for path in result.restored:
        con.print(f"[green]已恢复[/green] {path}")
    if result.ok:
        con.print(f"[bold]回滚完成：{len(result.rolled_back_ids)} 条变更已恢复[/bold]")


async def run_repl(
    service: SessionService,
    handle: SessionHandle,
    *,
    console: Console | None = None,
    first_text: str | None = None,
    max_turns: int | None = None,
    explicit_turns: bool = False,
) -> None:
    """交互循环。``first_text`` 非空时先处理一次该输入（resume 续跑用）。

    ``explicit_turns`` 为 True（CLI 显式 --max-turns）时状态行展示轮次进度条。
    """
    con = console or Console()
    renderer = StreamRenderer(con, changes=service.changes, session_id=handle.session_id)
    con.print(f"[bold]delta-py[/bold] 会话 [dim]{handle.session_id[:8]}…[/dim]（/help 查看命令）")

    # F-27 SessionStart（fire-and-forget；钩子失败不影响会话）
    if service.hooks is not None and service.hooks.has("SessionStart"):
        asyncio.ensure_future(
            service.hooks.emit(
                "SessionStart", session_id=handle.session_id, project_id=handle.project_id
            )
        )

    pending = first_text
    #: /image 暂存的图片附件（随下一条消息发送，T14 P1-21）
    pending_images: list[ImageAttachment] = []
    while True:
        try:
            text = pending if pending is not None else con.input("[bold green]›[/bold green] ")
        except (EOFError, KeyboardInterrupt):
            con.print("\n[dim]再见[/dim]")
            break
        pending = None

        text = text.strip()
        if not text:
            continue
        if text.startswith("/"):
            if text in ("/exit", "/quit"):
                con.print("[dim]再见[/dim]")
                break
            if text == "/help":
                con.print(_SLASH_HELP)
                continue
            if text in ("/plan", "/search"):
                con.print(
                    f"[yellow]占位命令：{text[1:]} 属后续里程碑（T07/T08），尚未实现。[/yellow]"
                )
                continue
            if text.startswith("/image"):
                stage_images(text, pending_images, con)
                continue
            if text == "/changes":
                await _slash_changes(con, service, handle.session_id)
                continue
            if text.startswith("/rollback"):
                arg = text[len("/rollback") :].strip()
                before_id: int | None = None
                if arg:
                    try:
                        before_id = int(arg)
                    except ValueError:
                        con.print("[red]/rollback 参数需为检查点 ID（整数）[/red]")
                        continue
                await _slash_rollback(con, service, handle.session_id, before_id)
                continue
            con.print(f"[red]未知命令 {text}（/help 查看可用命令）[/red]")
            continue

        renderer.console.print()
        import time as _time

        _turn_started = _time.monotonic()
        status = StatusLine(
            con, max_turns=max_turns, explicit_turns=explicit_turns
        )
        try:
            images = pending_images or None
            pending_images.clear()
            status.start()
            try:
                async for ev in service.send(
                    handle.session_id, RunInput(text=text, images=images)
                ):
                    status.on_event(ev)
                    await renderer.handle(ev)
            finally:
                status.stop()
                # F-33 桌面通知：done finally 触发点（入口层，时长门控在 notifier）
                notify_run_done(handle.session_id, int((_time.monotonic() - _turn_started) * 1000))
                # F-27 Stop：每轮任务结束（含异常/中断）触发
                if service.hooks is not None and service.hooks.has("Stop"):
                    await service.hooks.emit(
                        "Stop", session_id=handle.session_id, project_id=handle.project_id
                    )
        except DeltaError as exc:
            renderer.render_error(exc.message)
        except (KeyboardInterrupt, asyncio.CancelledError):
            # 流式期间 Ctrl+C：KeyboardInterrupt 是 BaseException，引擎/Provider
            # 的 except Exception 接不住；就地收口避免全栈 traceback
            con.print("\n[yellow]已中断（本轮可能未完整落库）[/yellow]")
            continue
        # 预算耗尽不退出 REPL：用户可继续追问（预算随会话累加，由引擎轮前守卫兜底）

    # F-27 SessionEnd：会话退出（正常退出路径统一落到此处）
    if service.hooks is not None and service.hooks.has("SessionEnd"):
        await service.hooks.emit(
            "SessionEnd", session_id=handle.session_id, project_id=handle.project_id
        )


__all__ = ["run_repl"]
