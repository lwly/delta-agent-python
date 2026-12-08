"""cron 任务存储测试（T13 验收①：store 锁 CAS 9 例口径）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from delta_agent_core.cron.store import (
    LOCK_STALE_AFTER,
    CronJob,
    CronStore,
    LastRun,
    status_from_exit_code,
)
from delta_agent_shared import StorageError


@pytest.fixture
def store(tmp_path: Path) -> CronStore:
    return CronStore(tmp_path / "cron.json")


def make_job(job_id: str = "j1", name: str = "demo") -> CronJob:
    return CronJob(id=job_id, name=name, cron="*/15 * * * *", prompt="hi", cwd="/tmp")


def test_add_and_load_roundtrip(store: CronStore) -> None:
    store.add(make_job())
    jobs = store.load()
    assert len(jobs) == 1
    assert jobs[0].cron == "*/15 * * * *"
    assert jobs[0].next_run_at is not None


def test_add_duplicate_name_rejected(store: CronStore) -> None:
    store.add(make_job())
    with pytest.raises(StorageError, match="任务名已存在"):
        store.add(make_job(job_id="j2", name="demo"))


def test_add_invalid_cron_rejected(store: CronStore) -> None:
    with pytest.raises(StorageError, match="cron 表达式非法"):
        store.add(CronJob(id="j3", name="bad", cron="not a cron", prompt="x", cwd="/tmp"))


def test_remove(store: CronStore) -> None:
    store.add(make_job())
    assert store.remove("j1") is True
    assert store.remove("j1") is False
    assert store.load() == []


def test_set_enabled(store: CronStore) -> None:
    store.add(make_job())
    job = store.set_enabled("j1", False)
    assert job is not None and job.enabled is False
    assert store.get("j1").enabled is False  # type: ignore[union-attr]


def test_acquire_lock(store: CronStore) -> None:
    store.add(make_job())
    token = store.acquire("j1")
    assert token is not None
    job = store.get("j1")
    assert job is not None and job.running_token == token and job.running_since is not None


def test_acquire_busy_then_release(store: CronStore) -> None:
    """锁被持有 → 第二次 CAS 失败；token 匹配释放后可再次抢锁。"""
    store.add(make_job())
    token = store.acquire("j1")
    assert token is not None
    assert store.acquire("j1") is None
    assert store.release("j1", token) is True
    assert store.acquire("j1") is not None


def test_release_wrong_token_no_touch(store: CronStore) -> None:
    """token 不匹配（他人锁）→ 不动锁。"""
    store.add(make_job())
    token = store.acquire("j1")
    assert store.release("j1", "wrong-token") is False
    assert store.get("j1").running_token == token  # type: ignore[union-attr]


def test_release_merges_run_result_per_item(store: CronStore) -> None:
    """释放锁逐项合并 last_run/runs，且不影响并发添加的其它任务。"""
    store.add(make_job())
    store.add(make_job(job_id="j2", name="other"))
    token = store.acquire("j1")
    assert token is not None
    run = LastRun(at="2026-12-08T00:00:00+00:00", exit_code=0, status="completed", duration_ms=100)
    assert store.release("j1", token, last_run=run, next_run_at="2026-12-08T01:00:00+00:00")
    j1 = store.get("j1")
    assert j1 is not None
    assert j1.running_token is None
    assert j1.next_run_at == "2026-12-08T01:00:00+00:00"
    assert j1.last_run is not None and j1.last_run.status == "completed"
    assert len(j1.runs) == 1
    assert store.get("j2") is not None


def test_runs_capped_at_20(store: CronStore) -> None:
    store.add(make_job())
    token = store.acquire("j1")
    assert token is not None
    for i in range(25):
        store.release(
            "j1",
            token,
            last_run=LastRun(
                at=f"2026-01-01T00:{i % 60:02d}:00+00:00", exit_code=0, status="completed"
            ),
        )
        token = store.acquire("j1")
        assert token is not None
    job = store.get("j1")
    assert job is not None and len(job.runs) == 20


def test_stale_lock_recovered(store: CronStore) -> None:
    """残留锁超过 24h 视为崩溃 → CAS 回收。"""
    store.add(make_job())
    token = store.acquire("j1")
    assert token is not None
    stale = (datetime.now(UTC) - LOCK_STALE_AFTER - timedelta(minutes=1)).isoformat()

    def set_stale(job: CronJob) -> None:
        job.running_since = stale

    jobs = store.load()
    for job in jobs:
        if job.id == "j1":
            set_stale(job)
    store._save_jobs(jobs)  # noqa: SLF001 — 测试直写残留态
    assert store.acquire("j1") is not None


def test_bad_json_refuse_write(store: CronStore) -> None:
    """坏 JSON：读降级为空表，但拒写（防覆盖）。"""
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("{broken", encoding="utf-8")
    assert store.load() == []
    with pytest.raises(StorageError, match="拒绝写入"):
        store.add(make_job())


def test_atomic_write_tmp_rename(store: CronStore) -> None:
    """落盘为合法 JSON 且无残留 tmp 文件。"""
    store.add(make_job())
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert raw["version"] == 1 and len(raw["jobs"]) == 1
    assert not list(store.path.parent.glob("*.tmp"))


def test_status_from_exit_code(store: CronStore) -> None:
    assert status_from_exit_code(0) == "completed"
    assert status_from_exit_code(3) == "max_turns"
    assert status_from_exit_code(4) == "budget_exhausted"
    assert status_from_exit_code(99) == "failed"


def test_window_fields_roundtrip(store: CronStore) -> None:
    """F-22b 窗口字段随批带上：permission/validFrom/validUntil 落盘往返。"""
    store.add(
        CronJob(
            id="jw",
            name="window",
            cron="@daily",
            prompt="hi",
            cwd="/tmp",
            permission="yolo",
            valid_from="2026-12-01T00:00:00+00:00",
            valid_until="2026-12-31T00:00:00+00:00",
        )
    )
    job = store.get("jw")
    assert job is not None
    assert job.permission == "yolo"
    assert job.valid_from is not None and job.valid_until is not None
