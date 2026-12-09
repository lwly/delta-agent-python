"""``delta-py run``：headless 专用入口（T08，P1-06 对齐 TS F-29 口径）。

与 ``chat "任务" --json`` 等价，但 ``--json`` 默认开启；退出码 0–5 完整协议
（判定口径见 headless.py 模块注释）。
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated

import typer

from delta_agent_core.media.images import load_image_attachment
from delta_agent_core.onboarding.index import maybe_onboard
from delta_agent_shared import EXIT_GENERIC_ERROR, EXIT_OK, DeltaError, ImageAttachment

from ..headless import attach_run_archive, run_headless
from ..runtime import RunOptions, create_service, normalize_mode
from ..ui.renderer import StreamRenderer


def _err_message(exc: Exception) -> str:
    return exc.message if isinstance(exc, DeltaError) else str(exc)


async def _run(
    task: str, json_output: bool, opts: RunOptions, images: list[ImageAttachment] | None
) -> int:
    try:
        confirm = None if json_output else None  # headless 通道 fail-safe 自动拒绝
        service = await create_service(opts, confirm=confirm)
    except Exception as exc:  # noqa: BLE001 — 配置/Provider 解析错误 → 退出码 1
        typer.echo(_err_message(exc), err=True)
        return EXIT_GENERIC_ERROR
    try:
        project_id = await service.ensure_project(opts.project_root)
        handle = await service.open_session(project_id)
        # T15 P1-24：headless 留档（cron 子进程即 delta-py run 自动获得）
        attach_run_archive(service, handle.session_id)
        # T14 P1-18：headless 同步触发 onboarding（失败静默留 pending）
        await maybe_onboard(service.provider, opts.project_root, model=opts.model)
        renderer = (
            None
            if json_output
            else StreamRenderer(changes=service.changes, session_id=handle.session_id)
        )
        return await run_headless(
            service, handle, task, json_output=json_output, renderer=renderer, images=images
        )
    except Exception as exc:  # noqa: BLE001 — 会话编排错误 → 退出码 1
        typer.echo(_err_message(exc), err=True)
        return EXIT_GENERIC_ERROR
    finally:
        await service.close()


def run(
    task: Annotated[str, typer.Argument(help="一次性任务")],
    json_output: Annotated[
        bool, typer.Option("--json/--no-json", help="headless JSON 报告")
    ] = True,
    provider: Annotated[str | None, typer.Option("--provider", "-p", help="Provider id")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="模型名")] = None,
    permission: Annotated[str, typer.Option("--permission", "-P", help="权限档三选一")] = "default",
    yolo: Annotated[bool, typer.Option("--yolo", help="yolo 武装开关")] = False,
    max_cost: Annotated[float | None, typer.Option("--max-cost", help="会话成本预算 USD")] = None,
    max_turns: Annotated[int, typer.Option("--max-turns", help="轮次上限")] = 50,
    mode: Annotated[
        str, typer.Option("--mode", help="执行模式：react / plan-execute / multi-agent")
    ] = "react",
    expert: Annotated[
        str | None, typer.Option("--expert", help="绑定专家包名（见 delta-py expert list）")
    ] = None,
    image: Annotated[
        list[str] | None, typer.Option("--image", help="图片附件路径（可重复，随消息发送）")
    ] = None,
) -> None:
    """headless 单发执行任务（--json 默认开启，退出码 0–5）。"""
    try:
        mode_value = normalize_mode(mode)
    except DeltaError as exc:
        typer.echo(_err_message(exc), err=True)
        raise typer.Exit(EXIT_GENERIC_ERROR) from None
    attachments: list[ImageAttachment] | None = None
    if image:
        try:
            attachments = [load_image_attachment(p) for p in image]
        except DeltaError as exc:
            typer.echo(_err_message(exc), err=True)
            raise typer.Exit(EXIT_GENERIC_ERROR) from None
    opts = RunOptions(
        provider=provider,
        model=model or "",
        permission=permission,
        yolo=yolo,
        max_cost=max_cost,
        max_turns=max_turns,
        project_root=os.getcwd(),
        mode=mode_value,
        expert=expert,
    )
    exit_code = asyncio.run(_run(task, json_output, opts, attachments))
    if exit_code != EXIT_OK:
        raise typer.Exit(exit_code)


__all__ = ["run"]
