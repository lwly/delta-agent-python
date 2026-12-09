"""``delta-py chat``：交互 REPL / 一次性任务 / headless --json（T05）。"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated

import typer

from delta_agent_core.tools.base import ConfirmResponder, ConfirmResult
from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK, ConfirmRequest, DeltaError

from ..confirm_card import render_and_wait
from ..headless import attach_run_archive, run_headless
from ..repl import run_repl
from ..runtime import RunOptions, create_service, normalize_mode
from ..ui.renderer import StreamRenderer


def _err_message(exc: Exception) -> str:
    return exc.message if isinstance(exc, DeltaError) else str(exc)


def _confirm_with_notify() -> ConfirmResponder:
    """confirm 回调（入口层触发点②）：先发桌面通知再渲染确认卡（fire-and-forget）。"""
    from delta_agent_core.notify import notify_confirm_request

    async def _confirm(request: ConfirmRequest) -> ConfirmResult:
        notify_confirm_request(request.tool, reason=request.reason)
        return await render_and_wait(request)

    return _confirm


async def _run(
    task: str | None, json_output: bool, opts: RunOptions, explicit_turns: bool
) -> int:
    try:
        confirm = None if json_output else _confirm_with_notify()
        service = await create_service(opts, confirm=confirm)
    except Exception as exc:  # noqa: BLE001 — 配置/Provider 解析错误 → 退出码 1
        typer.echo(_err_message(exc), err=True)
        return EXIT_GENERIC_ERROR

    try:
        project_id = await service.ensure_project(opts.project_root)
        handle = await service.open_session(project_id)
        if task is not None:
            # T15 P1-24：headless 留档（chat 一次性任务与 run 同口径）
            attach_run_archive(service, handle.session_id)
            renderer = (
                None
                if json_output
                else StreamRenderer(changes=service.changes, session_id=handle.session_id)
            )
            return await run_headless(
                service, handle, task, json_output=json_output, renderer=renderer
            )
        if json_output:
            typer.echo("--json 仅支持一次性任务（提供任务参数）", err=True)
            return EXIT_GENERIC_ERROR
        await run_repl(
            service, handle, max_turns=opts.max_turns, explicit_turns=explicit_turns
        )
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 — 会话编排错误 → 退出码 1
        typer.echo(_err_message(exc), err=True)
        return EXIT_GENERIC_ERROR
    finally:
        await service.close()


def chat(
    task: Annotated[str | None, typer.Argument(help="一次性任务（缺省进入交互 REPL）")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="headless JSON 报告")] = False,
    provider: Annotated[str | None, typer.Option("--provider", "-p", help="Provider id")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="模型名")] = None,
    permission: Annotated[str, typer.Option("--permission", "-P", help="权限档三选一")] = "default",
    yolo: Annotated[bool, typer.Option("--yolo", help="yolo 武装开关")] = False,
    max_cost: Annotated[float | None, typer.Option("--max-cost", help="会话成本预算 USD")] = None,
    max_turns: Annotated[
        int | None, typer.Option("--max-turns", help="轮次上限（显式给出时状态行展示进度条）")
    ] = None,
    mode: Annotated[
        str, typer.Option("--mode", help="执行模式：react / plan-execute / multi-agent")
    ] = "react",
    expert: Annotated[
        str | None, typer.Option("--expert", help="绑定专家包名（见 delta-py expert list）")
    ] = None,
) -> None:
    """与 agent 对话：带任务参数为一次性执行（--json 走 headless），否则进入 REPL。"""
    try:
        mode_value = normalize_mode(mode)
    except DeltaError as exc:
        typer.echo(_err_message(exc), err=True)
        raise typer.Exit(EXIT_GENERIC_ERROR) from None
    opts = RunOptions(
        provider=provider,
        model=model or "",
        permission=permission,
        yolo=yolo,
        max_cost=max_cost,
        max_turns=max_turns or 50,
        project_root=os.getcwd(),
        mode=mode_value,
        expert=expert,
        interactive=task is None,
    )
    exit_code = asyncio.run(_run(task, json_output, opts, explicit_turns=max_turns is not None))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


__all__ = ["chat"]
