"""cron 执行编排与调度测试（T13 验收①：runner 12 例口径）。

spawn 通道全伪造（FakeExecutor），零真实子进程；argv 构造逐段断言。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from delta_agent_core.cron.runner import run_job
from delta_agent_core.cron.scheduler import CronScheduler
from delta_agent_core.cron.spawn_executor import SpawnOutcome, build_argv
from delta_agent_core.cron.store import CronJob, CronStore


@dataclass
class FakeExecutor:
    """伪造 spawn 通道：记录 argv/cwd，返回预设退出码。"""

    exit_code: int = 0
    calls: list[dict[str, object]] = field(default_factory=list)

    async def spawn(self, job: CronJob) -> SpawnOutcome:
        from delta_agent_core.cron.spawn_executor import build_argv

        self.calls.append({"argv": build_argv(job, prefix=["fake-delta"]), "cwd": job.cwd})
        return SpawnOutcome(exit_code=self.exit_code, duration_ms=42)


def make_job(job_id: str = "j1", **kw: object) -> CronJob:
    return CronJob(
        id=job_id,
        name=str(kw.get("name", "demo")),
        cron=str(kw.get("cron", "*/15 * * * *")),
        prompt=str(kw.get("prompt", "hi")),
        cwd=str(kw.get("cwd", "/tmp")),
        **{k: v for k, v in kw.items() if k not in ("name", "cron", "prompt", "cwd")},  # type: ignore[arg-type]
    )


def test_build_argv_basic() -> None:
    argv = build_argv(make_job(), prefix=["delta-py"])
    assert argv == ["delta-py", "run", "hi", "--json", "--permission", "default"]


def test_build_argv_yolo_dual_flag() -> None:
    """yolo 双 flag 口径（对齐 T03）：--permission yolo + --yolo。"""
    argv = build_argv(make_job(permission="yolo"), prefix=["delta-py"])
    assert argv[-3:] == ["--permission", "yolo", "--yolo"]


def test_build_argv_max_cost() -> None:
    argv = build_argv(make_job(max_cost_usd=1.5), prefix=["delta-py"])
    assert "--max-cost" in argv and argv[argv.index("--max-cost") + 1] == "1.5"


def test_build_argv_plan() -> None:
    argv = build_argv(make_job(permission="plan"), prefix=["delta-py"])
    assert argv[-2:] == ["--permission", "plan"]


async def test_run_job_success(tmp_path: Path) -> None:
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job())
    outcome = await run_job(store, "j1", FakeExecutor())
    assert outcome.outcome.exit_code == 0  # type: ignore[union-attr]
    job = store.get("j1")
    assert job is not None
    assert job.running_token is None
    assert job.last_run is not None and job.last_run.status == "completed"
    assert job.next_run_at is not None


async def test_run_job_disabled_skip(tmp_path: Path) -> None:
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job(enabled=False))
    outcome = await run_job(store, "j1", FakeExecutor())
    assert outcome.reason == "disabled"  # type: ignore[union-attr]


async def test_run_job_missing(tmp_path: Path) -> None:
    outcome = await run_job(CronStore(tmp_path / "cron.json"), "nope", FakeExecutor())
    assert outcome.reason == "missing"  # type: ignore[union-attr]


async def test_run_job_out_of_window(tmp_path: Path) -> None:
    """valid_until 已过 → 跳过；valid_from 未到 → 跳过（F-22b 窗口）。"""
    store = CronStore(tmp_path / "cron.json")
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    store.add(make_job(job_id="a", name="a", valid_until=past))
    store.add(make_job(job_id="b", name="b", valid_from=future))
    assert (await run_job(store, "a", FakeExecutor())).reason == "out_of_window"  # type: ignore[union-attr]
    assert (await run_job(store, "b", FakeExecutor())).reason == "out_of_window"  # type: ignore[union-attr]


async def test_run_job_busy(tmp_path: Path) -> None:
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job())
    assert store.acquire("j1") is not None
    outcome = await run_job(store, "j1", FakeExecutor())
    assert outcome.reason == "busy"  # type: ignore[union-attr]


async def test_run_job_failure_status(tmp_path: Path) -> None:
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job())
    outcome = await run_job(store, "j1", FakeExecutor(exit_code=3))
    job = store.get("j1")
    assert outcome.outcome.exit_code == 3  # type: ignore[union-attr]
    assert job is not None and job.last_run is not None
    assert job.last_run.status == "max_turns"


async def test_run_job_spawn_exception_releases_lock(tmp_path: Path) -> None:
    """spawn 抛异常 → 锁释放、异常上抛（不留 24h 残留锁）。"""

    class Boom:
        async def spawn(self, job: CronJob) -> SpawnOutcome:
            raise RuntimeError("spawn failed")

    store = CronStore(tmp_path / "cron.json")
    store.add(make_job())
    with pytest.raises(RuntimeError):
        await run_job(store, "j1", Boom())  # type: ignore[arg-type]
    assert store.get("j1").running_token is None  # type: ignore[union-attr]


async def test_scheduler_tick_runs_due_job(tmp_path: Path) -> None:
    """next_run_at 已到期 → tick 执行并推进。"""
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job())
    due = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()

    def set_due(job: CronJob) -> None:
        job.next_run_at = due

    jobs = store.load()
    for job in jobs:
        set_due(job)
    store._save_jobs(jobs)  # noqa: SLF001 — 测试直写到期态
    scheduler = CronScheduler(store, FakeExecutor())
    results = await scheduler.tick()
    assert results == ["j1:exit:0"]
    job = store.get("j1")
    assert job is not None
    assert job.next_run_at is not None and job.next_run_at > due


async def test_scheduler_tick_skips_disabled(tmp_path: Path) -> None:
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job(enabled=False))
    results = await CronScheduler(store, FakeExecutor()).tick()
    assert results == []


async def test_scheduler_once_multiple_jobs_sequential(tmp_path: Path) -> None:
    """两个到期任务串行执行（同一 tick 内顺序完成）。"""
    store = CronStore(tmp_path / "cron.json")
    store.add(make_job(job_id="a", name="a"))
    store.add(make_job(job_id="b", name="b"))
    due = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    jobs = store.load()
    for job in jobs:
        job.next_run_at = due
    store._save_jobs(jobs)  # noqa: SLF001 — 测试直写到期态
    executor = FakeExecutor()
    scheduler = CronScheduler(store, executor)
    results = await scheduler.tick(now=datetime.now(UTC))
    assert sorted(r.split(":")[0] for r in results) == ["a", "b"]
    assert len(executor.calls) == 2


async def test_scheduler_run_forever_stops_on_cancel(tmp_path: Path) -> None:
    """run_forever 可被 cancel（serve 托管关闭路径）。"""
    store = CronStore(tmp_path / "cron.json")
    task = asyncio.create_task(CronScheduler(store, tick_ms=10).run_forever())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)
