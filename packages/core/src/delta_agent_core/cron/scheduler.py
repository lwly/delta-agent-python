"""cron 调度循环（T13，P1-08）：tick 扫描到期任务并串行执行。

本模块的「调度器」指会话内 tick 循环（serve 托管或 daemon 命令），
不是常驻系统服务。``--once`` 单 tick 供冒烟与测试；tick 内到期任务串行执行
（锁 CAS 兜底多进程场景）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from .parse import CronParseError, next_run, parse_cron
from .runner import RunSkip, run_job
from .store import CronStore

logger = logging.getLogger("delta_agent_core.cron")

#: 缺省 tick 间隔（毫秒）——1 分钟粒度与 cron 分钟精度一致
DEFAULT_TICK_MS = 60_000


class CronScheduler:
    """tick 调度器。``executor`` 可注入 fake（测试）；``clock`` 可注入当前时刻。"""

    def __init__(
        self,
        store: CronStore,
        executor: Any = None,
        *,
        tick_ms: int = DEFAULT_TICK_MS,
    ) -> None:
        self.store = store
        self.executor = executor
        self.tick_ms = tick_ms

    async def tick(self, *, now: datetime | None = None) -> list[str]:
        """单次扫描：到期/无 next_run_at 的任务推进并执行，返回执行结果摘要。"""
        moment = now or datetime.now(UTC)
        due: list[str] = []
        jobs = self.store.load()
        for job in jobs:
            if not job.enabled:
                continue
            if job.next_run_at is None or self._is_due(job.next_run_at, moment):
                # 到期即推进（先记 next，再执行；执行失败不阻塞后续 tick）
                advanced = self._compute_next(job.cron, moment)
                if job.next_run_at is None:
                    # 首次初始化也落盘
                    self.store._merge_job(  # noqa: SLF001 — 同包装配
                        job.id, lambda j, v=advanced: setattr(j, "next_run_at", v)
                    )
                due.append(job.id)
        results: list[str] = []
        for job_id in due:
            try:
                outcome = await run_job(self.store, job_id, self.executor, now=moment)
            except Exception as exc:  # noqa: BLE001 — 单任务异常不终止调度
                logger.warning("cron job %s 执行异常: %s", job_id, exc)
                results.append(f"{job_id}:error")
                continue
            if isinstance(outcome, RunSkip):
                results.append(f"{job_id}:skip:{outcome.reason}")
            else:
                results.append(f"{job_id}:exit:{outcome.outcome.exit_code}")
        return results

    async def run_forever(self) -> None:
        """tick 循环（daemon / serve 托管）。"""
        while True:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 — tick 异常不终止循环
                logger.warning("cron tick 异常: %s", exc)
            await asyncio.sleep(self.tick_ms / 1000)

    @staticmethod
    def _is_due(next_run_at: str, now: datetime) -> bool:
        try:
            return datetime.fromisoformat(next_run_at) <= now
        except ValueError:
            return True  # 非法时间戳视为到期，由 runner 推进兜底

    @staticmethod
    def _compute_next(cron_expr: str, now: datetime) -> str:
        try:
            return next_run(parse_cron(cron_expr), now).isoformat()
        except CronParseError:
            return ""


__all__ = ["CronScheduler", "DEFAULT_TICK_MS"]
