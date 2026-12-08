"""cron 任务存储（T13，P1-08）：``~/.delta-py/cron.json``。

本模块的「任务存储」指的是用户级 cron.json 单文件（jobs 数组 + 原子写），
不是数据库表，也不是系统 crontab。

口径：

- 运行锁 **CAS**：token = ``pid:epochMs:rand``，写前重读校验他人未抢锁；
  锁残留超过 24h 视为崩溃残留，允许回收；
- 写入 = tmp + ``os.replace`` 原子落盘；
- 执行完成后 **逐项合并落盘**（只改目标 job 的字段，非整份内存快照覆盖），
  避免覆盖并发期间其它来源的改动；
- 坏 JSON：读时记录错误并降级为空任务表，但 **拒写**（防止覆盖用户手工修复
  前的原始内容），直至文件被人工修复。
"""

from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from delta_agent_shared import ConfigDirs, StorageError

from .parse import CronParseError, next_run, parse_cron

#: 运行锁残留超时（视为崩溃，允许 CAS 回收）
LOCK_STALE_AFTER = timedelta(hours=24)
#: 单任务保留的最近运行记录条数
MAX_RUN_RECORDS = 20


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def lock_token() -> str:
    """运行锁 token：``pid:epochMs:rand``。"""
    return f"{os.getpid()}:{int(time.time() * 1000)}:{secrets.token_hex(4)}"


@dataclass
class LastRun:
    """最近一次运行结果摘要。"""

    at: str
    exit_code: int
    status: str  # completed / failed / max_turns / budget_exhausted / interrupted / engine_fatal
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "exitCode": self.exit_code,
            "status": self.status,
            "durationMs": self.duration_ms,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LastRun:
        return cls(
            at=str(raw.get("at", "")),
            exit_code=int(raw.get("exitCode", -1)),
            status=str(raw.get("status", "failed")),
            duration_ms=int(raw.get("durationMs", 0)),
        )


@dataclass
class CronJob:
    """一条定时任务。``permission/valid_from/valid_until`` 为 F-22b 窗口字段。"""

    id: str
    name: str
    cron: str
    prompt: str
    cwd: str
    enabled: bool = True
    max_cost_usd: float | None = None
    permission: str = "default"  # plan / default / yolo（yolo 需双 flag，对齐 T03）
    valid_from: str | None = None
    valid_until: str | None = None
    next_run_at: str | None = None
    running_since: str | None = None
    running_token: str | None = None
    last_run: LastRun | None = None
    runs: list[LastRun] = field(default_factory=list)
    created_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, object] = {
            "id": self.id,
            "name": self.name,
            "cron": self.cron,
            "prompt": self.prompt,
            "cwd": self.cwd,
            "enabled": self.enabled,
            "maxCostUsd": self.max_cost_usd,
            "permission": self.permission,
            "validFrom": self.valid_from,
            "validUntil": self.valid_until,
            "nextRunAt": self.next_run_at,
            "runningSince": self.running_since,
            "runningToken": self.running_token,
            "lastRun": self.last_run.to_dict() if self.last_run else None,
            "runs": [r.to_dict() for r in self.runs],
            "createdAt": self.created_at,
        }
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CronJob:
        runs_raw = raw.get("runs") or []
        last_run_raw = raw.get("lastRun")
        return cls(
            id=str(raw.get("id", "")),
            name=str(raw.get("name", "")),
            cron=str(raw.get("cron", "")),
            prompt=str(raw.get("prompt", "")),
            cwd=str(raw.get("cwd", ".")),
            enabled=bool(raw.get("enabled", True)),
            max_cost_usd=raw.get("maxCostUsd"),
            permission=str(raw.get("permission", "default")),
            valid_from=raw.get("validFrom"),
            valid_until=raw.get("validUntil"),
            next_run_at=raw.get("nextRunAt"),
            running_since=raw.get("runningSince"),
            running_token=raw.get("runningToken"),
            last_run=LastRun.from_dict(last_run_raw) if isinstance(last_run_raw, dict) else None,
            runs=[LastRun.from_dict(r) for r in runs_raw if isinstance(r, dict)],
            created_at=str(raw.get("createdAt", "")) or _utc_now_iso(),
        )


def cron_file_path() -> Path:
    return ConfigDirs.user_file("cron")


class CronStore:
    """cron.json 读写 + 运行锁 CAS。同步小文件 IO（单文件、低频）。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else cron_file_path()
        self._corrupt_error: str | None = None

    # ── 读写 ─────────────────────────────────────────────────────────────────

    def load(self) -> list[CronJob]:
        """加载任务表；缺失返回空，坏 JSON 记录错误并降级为空表（拒写生效）。"""
        self._corrupt_error = None
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 — 坏 JSON 降级不抛，但拒写
            self._corrupt_error = str(exc)
            return []
        items = raw.get("jobs", []) if isinstance(raw, dict) else []
        jobs: list[CronJob] = []
        for item in items:
            if isinstance(item, dict):
                try:
                    jobs.append(CronJob.from_dict(item))
                except Exception:  # noqa: BLE001 — 单条坏记录跳过
                    continue
        return jobs

    def _save_jobs(self, jobs: list[CronJob]) -> None:
        if self._corrupt_error is not None:
            raise StorageError(
                f"cron.json 内容非法（{self._corrupt_error}），拒绝写入以免覆盖；请手工修复后重试"
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "jobs": [job.to_dict() for job in jobs]}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ── CRUD（供 CLI / host 装配）────────────────────────────────────────────

    def add(self, job: CronJob) -> CronJob:
        jobs = self.load()
        if any(j.id == job.id for j in jobs):
            raise StorageError(f"任务 id 已存在：{job.id}")
        if any(j.name == job.name for j in jobs):
            raise StorageError(f"任务名已存在：{job.name}")
        try:
            expr = parse_cron(job.cron)
        except CronParseError as exc:
            raise StorageError(f"cron 表达式非法：{exc}") from exc
        job.next_run_at = next_run(expr, datetime.now(UTC)).isoformat()
        jobs.append(job)
        self._save_jobs(jobs)
        return job

    def remove(self, job_id: str) -> bool:
        jobs = self.load()
        kept = [j for j in jobs if j.id != job_id]
        if len(kept) == len(jobs):
            return False
        self._save_jobs(kept)
        return True

    def set_enabled(self, job_id: str, enabled: bool) -> CronJob | None:
        return self._merge_job(job_id, lambda job: setattr(job, "enabled", enabled))

    def _merge_job(self, job_id: str, mutate) -> CronJob | None:  # type: ignore[no-untyped-def]
        """逐项合并：加载最新快照 → 仅修改目标 job → 原子落盘。"""
        jobs = self.load()
        for job in jobs:
            if job.id == job_id:
                mutate(job)
                self._save_jobs(jobs)
                return job
        return None

    def get(self, job_id: str) -> CronJob | None:
        return next((j for j in self.load() if j.id == job_id), None)

    # ── 运行锁 CAS ───────────────────────────────────────────────────────────

    def _lock_stale(self, job: CronJob) -> bool:
        if not job.running_since:
            return True
        try:
            since = datetime.fromisoformat(job.running_since)
        except ValueError:
            return True
        return datetime.now(UTC) - since > LOCK_STALE_AFTER

    def acquire(self, job_id: str, token: str | None = None) -> str | None:
        """CAS 抢锁：已有未过期锁返回 ``None``；成功返回 token 并落盘。"""
        tok = token or lock_token()

        def mutate(job: CronJob) -> None:
            job.running_since = _utc_now_iso()
            job.running_token = tok

        jobs = self.load()
        for job in jobs:
            if job.id == job_id:
                if job.running_token and not self._lock_stale(job):
                    return None
                mutate(job)
                self._save_jobs(jobs)
                return tok
        return None

    def release(
        self,
        job_id: str,
        token: str,
        *,
        last_run: LastRun | None = None,
        next_run_at: str | None = None,
    ) -> bool:
        """持 token 释放锁并逐项合并运行结果（token 不匹配则不动他人锁）。"""
        jobs = self.load()
        for job in jobs:
            if job.id != job_id:
                continue
            if job.running_token != token:
                return False
            job.running_token = None
            job.running_since = None
            if next_run_at is not None:
                job.next_run_at = next_run_at
            if last_run is not None:
                job.last_run = last_run
                job.runs.append(last_run)
                if len(job.runs) > MAX_RUN_RECORDS:
                    job.runs = job.runs[-MAX_RUN_RECORDS:]
            self._save_jobs(jobs)
            return True
        return False


def status_from_exit_code(exit_code: int) -> str:
    """headless 退出码 → 运行状态（对齐 headless.py 0–5 协议）。"""
    return {
        0: "completed",
        1: "failed",
        2: "engine_fatal",
        3: "max_turns",
        4: "budget_exhausted",
        5: "interrupted",
    }.get(exit_code, "failed")


__all__ = [
    "LOCK_STALE_AFTER",
    "LastRun",
    "CronJob",
    "CronStore",
    "MAX_RUN_RECORDS",
    "cron_file_path",
    "lock_token",
    "status_from_exit_code",
]
