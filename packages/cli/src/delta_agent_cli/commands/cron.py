"""``delta-py cron``：定时任务管理（T13，P1-08）。

本模块的「cron 命令」指用户级 cron.json 的 CRUD + 手动执行 + daemon 循环，
不是系统 crontab 管理。daemon 支持 ``--tick-ms``（缺省 60000）与 ``--once``
（单 tick 冒烟）。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated

import typer

from delta_agent_core.cron import CronJob, CronStore
from delta_agent_core.cron.parse import CronParseError, parse_cron
from delta_agent_core.cron.runner import RunDone, RunSkip, run_job
from delta_agent_core.cron.scheduler import DEFAULT_TICK_MS, CronScheduler
from delta_agent_shared import StorageError

cron_app = typer.Typer(help="cron 定时任务（list/add/remove/enable/disable/run/daemon）")


def _store() -> CronStore:
    return CronStore()


def _print_jobs(jobs: list[CronJob]) -> None:
    if not jobs:
        typer.echo("（无任务）")
        return
    for job in jobs:
        state = "✓" if job.enabled else "✗"
        last = job.last_run.status if job.last_run else "-"
        lock = " [运行中]" if job.running_token else ""
        typer.echo(
            f"{state} {job.id}  {job.name}  cron={job.cron}  next={job.next_run_at or '-'}"
            f"  last={last}{lock}"
        )


@cron_app.command("list")
def list_cmd() -> None:
    """列出全部定时任务。"""
    _print_jobs(_store().load())


@cron_app.command("add")
def add_cmd(
    name: Annotated[str, typer.Option("--name", help="任务名（唯一）")],
    cron: Annotated[str, typer.Option("--cron", help="5 字段 cron 表达式或 @ 别名")],
    prompt: Annotated[str, typer.Option("--prompt", help="任务 prompt")],
    cwd: Annotated[str | None, typer.Option("--cwd", help="工作目录（缺省当前目录）")] = None,
    max_cost: Annotated[
        float | None, typer.Option("--max-cost", help="单次运行成本预算 USD")
    ] = None,
    permission: Annotated[
        str, typer.Option("--permission", help="权限档：plan/default/yolo")
    ] = "default",
    valid_from: Annotated[str | None, typer.Option("--valid-from", help="生效起（ISO）")] = None,
    valid_until: Annotated[str | None, typer.Option("--valid-until", help="生效止（ISO）")] = None,
) -> None:
    """新增定时任务（cron 表达式立即校验）。"""
    import os

    try:
        parse_cron(cron)
    except CronParseError as exc:
        typer.echo(f"cron 表达式非法：{exc}", err=True)
        raise typer.Exit(1) from None
    if permission not in ("plan", "default", "yolo"):
        typer.echo("permission 仅支持 plan/default/yolo", err=True)
        raise typer.Exit(1)
    store = _store()
    try:
        job = store.add(
            CronJob(
                id=uuid.uuid4().hex[:12],
                name=name,
                cron=cron,
                prompt=prompt,
                cwd=cwd or os.getcwd(),
                max_cost_usd=max_cost,
                permission=permission,
                valid_from=valid_from,
                valid_until=valid_until,
            )
        )
    except StorageError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    typer.echo(f"已添加 {job.id}（{job.name}）next={job.next_run_at}")


@cron_app.command("remove")
def remove_cmd(job_id: Annotated[str, typer.Argument(help="任务 id")]) -> None:
    """删除定时任务。"""
    ok = _store().remove(job_id)
    typer.echo(f"{'已删除' if ok else '未找到'}：{job_id}")
    if not ok:
        raise typer.Exit(1)


@cron_app.command("enable")
def enable_cmd(job_id: Annotated[str, typer.Argument(help="任务 id")]) -> None:
    """启用任务。"""
    job = _store().set_enabled(job_id, True)
    typer.echo(f"{'已启用' if job else '未找到'}：{job_id}")


@cron_app.command("disable")
def disable_cmd(job_id: Annotated[str, typer.Argument(help="任务 id")]) -> None:
    """禁用任务。"""
    job = _store().set_enabled(job_id, False)
    typer.echo(f"{'已禁用' if job else '未找到'}：{job_id}")


@cron_app.command("run")
def run_cmd(job_id: Annotated[str, typer.Argument(help="任务 id")]) -> None:
    """立即执行一次任务（绕过到期判定；锁 CAS 照常生效）。"""
    outcome = asyncio.run(run_job(_store(), job_id))
    if isinstance(outcome, RunSkip):
        typer.echo(f"跳过（{outcome.reason}）：{job_id}", err=True)
        raise typer.Exit(1)
    assert isinstance(outcome, RunDone)
    typer.echo(f"exit={outcome.outcome.exit_code} {outcome.outcome.duration_ms}ms")


@cron_app.command("daemon")
def daemon_cmd(
    tick_ms: Annotated[int, typer.Option("--tick-ms", help="扫描间隔毫秒")] = DEFAULT_TICK_MS,
    once: Annotated[bool, typer.Option("--once", help="单次扫描后退出（冒烟）")] = False,
) -> None:
    """调度循环（常驻；--once 单次扫描）。"""
    store = _store()
    scheduler = CronScheduler(store, tick_ms=tick_ms)
    if once:
        results = asyncio.run(scheduler.tick())
        typer.echo(f"tick 完成：{results or '无到期任务'}")
        return
    typer.echo(f"cron daemon 启动（tick={tick_ms}ms，Ctrl+C 退出）", err=True)
    try:
        asyncio.run(scheduler.run_forever())
    except KeyboardInterrupt:
        pass


__all__ = ["cron_app"]
