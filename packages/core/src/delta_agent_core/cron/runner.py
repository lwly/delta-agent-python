"""cron 单任务执行编排（T13，P1-08）：窗口校验 → 抢锁 → spawn → 合并落盘。

本模块的「runner」指的是单次任务执行的编排流程（锁与结果合并），不是
调度循环（见 scheduler）。窗口外（valid_from/valid_until）与禁用任务直接跳过。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from .parse import CronParseError, next_run, parse_cron
from .spawn_executor import SpawnExecutor, SpawnOutcome
from .store import CronJob, CronStore, LastRun, status_from_exit_code

logger = logging.getLogger("delta_agent_core.cron")

#: spawn 执行器协议（测试可注入 fake）
RunnerExecutor = SpawnExecutor


@dataclass
class RunSkip:
    """任务本次未执行。"""

    reason: str  # disabled / out_of_window / busy / missing


@dataclass
class RunDone:
    """任务执行完成。"""

    outcome: SpawnOutcome
    job_id: str


async def run_job(
    store: CronStore,
    job_id: str,
    executor: RunnerExecutor | None = None,
    *,
    now: datetime | None = None,
) -> RunDone | RunSkip:
    """执行一个任务：窗口/启用校验 → CAS 抢锁 → spawn → 逐项合并落盘。"""
    moment = now or datetime.now(UTC)
    job = store.get(job_id)
    if job is None:
        return RunSkip(reason="missing")
    if not job.enabled:
        return RunSkip(reason="disabled")
    window_skip = _window_reason(job, moment)
    if window_skip is not None:
        return RunSkip(reason=window_skip)
    exec_ = executor if executor is not None else SpawnExecutor()
    token = store.acquire(job_id)
    if token is None:
        return RunSkip(reason="busy")
    try:
        outcome = await exec_.spawn(job)
    except Exception:
        # spawn 失败也必须释放锁（残留锁 24h 才被回收，不能留给单次异常）
        store.release(job_id, token)
        raise
    last_run = LastRun(
        at=moment.isoformat(),
        exit_code=outcome.exit_code,
        status="failed" if outcome.timed_out else status_from_exit_code(outcome.exit_code),
        duration_ms=outcome.duration_ms,
    )
    store.release(
        job_id,
        token,
        last_run=last_run,
        next_run_at=_advance_next_run(job, moment),
    )
    logger.info(
        "cron job %s(%s) 完成 exit=%s %sms",
        job.name,
        job_id,
        outcome.exit_code,
        outcome.duration_ms,
    )
    return RunDone(outcome=outcome, job_id=job_id)


def _window_reason(job: CronJob, now: datetime) -> str | None:
    """F-22b 窗口校验：valid_from/valid_until 之外返回跳过原因。"""
    try:
        if job.valid_from and now < datetime.fromisoformat(job.valid_from):
            return "out_of_window"
        if job.valid_until and now > datetime.fromisoformat(job.valid_until):
            return "out_of_window"
    except ValueError:
        # 窗口字段非法不阻塞执行（按无窗口处理），记录告警
        logger.warning("cron job %s 窗口字段非法，按无窗口处理", job.id)
    return None


def _advance_next_run(job: CronJob, now: datetime) -> str | None:
    """按表达式推进 next_run_at；表达式已坏则返回 None（release 不覆盖旧值）。"""
    try:
        expr = parse_cron(job.cron)
        return next_run(expr, now).isoformat()
    except CronParseError:
        return None


__all__ = ["RunDone", "RunSkip", "run_job"]
