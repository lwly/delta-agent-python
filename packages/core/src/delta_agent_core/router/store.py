"""WorkerTaskStore / TaskInboxStore：worker_tasks 与 task_inbox 表读写（T10，P1-16）。

本模块的「认领」指的是 Worker 会话对 worker_tasks 表 queued 行的原子抢占
（单条 UPDATE … WHERE status='queued' 的 rowcount 保证 + 并发上限守卫），
不是 Plan 节点的 tasks 表 claim（glossary §3，两表禁止合并——本存储的孤儿
回收只动 worker_tasks，不碰 tasks）。

约定：

- ``claim``：依赖门控（前序全 completed）+ 并发上限（running 数 < max 时才可
  领）+ 租约写入；并发竞争靠 rowcount 保证原子性；
- ``recover_orphans``：租约过期 running → queued（attempt +1），只回收本
  project 范围；
- ``pump_digest`` 防自激在 TaskInboxStore 落地为「先 mark_delivered 后取
  payload」的调用顺序约束（见 dispatcher.pump_digest）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite

from delta_agent_shared import StorageError

from ..session.db import fetch_all, fetch_one
from .types import (
    INBOX_COLUMNS,
    INBOX_SEVERITIES,
    TERMINAL_WORKER_STATUSES,
    WORKER_STATUS_TRANSITIONS,
    WORKER_TASK_COLUMNS,
    InboxItem,
    InboxSeverity,
    WorkerTask,
    WorkerTaskStatus,
    _row_to_inbox_item,
    _row_to_worker_task,
    ensure_transition_allowed,
)

#: 租约常量对齐 TS（60s；Worker 进程内执行由 dispatcher 心跳续租）
LEASE_SECONDS = 60
#: 并发上限默认值（maxConcurrentWorkers，F-58 口径）
MAX_CONCURRENT_WORKERS = 3


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _lease_end(lease_seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=lease_seconds)).isoformat()


class WorkerTaskStore:
    """worker_tasks 表 CRUD + 七态状态机 + 原子认领（持有会话库连接）。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    async def create(
        self,
        *,
        project_id: str,
        router_session_id: str,
        goal: str,
        acceptance: str = "",
        executor: str = "",
        permission_mode: str = "default",
        depends_on: list[str] | None = None,
    ) -> str:
        """落库一个委派任务，返回 id（状态 queued）。"""
        task_id = str(uuid.uuid4())
        now = _now()
        await self.conn.execute(
            "INSERT INTO worker_tasks (id, project_id, router_session_id, goal, acceptance,"
            " executor, permission_mode, status, depends_on_json, artifacts_json,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, '[]', ?, ?)",
            (
                task_id,
                project_id,
                router_session_id,
                goal,
                acceptance,
                executor,
                permission_mode,
                json.dumps(depends_on or []),
                now,
                now,
            ),
        )
        await self.conn.commit()
        return task_id

    async def get(self, task_id: str) -> WorkerTask | None:
        row = await fetch_one(
            self.conn, f"SELECT {WORKER_TASK_COLUMNS} FROM worker_tasks WHERE id = ?", (task_id,)
        )
        return _row_to_worker_task(row) if row is not None else None

    async def list_for_project(self, project_id: str) -> list[WorkerTask]:
        rows = await fetch_all(
            self.conn,
            f"SELECT {WORKER_TASK_COLUMNS} FROM worker_tasks WHERE project_id = ?"
            " ORDER BY created_at ASC",
            (project_id,),
        )
        return [_row_to_worker_task(r) for r in rows]

    async def list_for_router(self, router_session_id: str) -> list[WorkerTask]:
        rows = await fetch_all(
            self.conn,
            f"SELECT {WORKER_TASK_COLUMNS} FROM worker_tasks WHERE router_session_id = ?"
            " ORDER BY created_at ASC",
            (router_session_id,),
        )
        return [_row_to_worker_task(r) for r in rows]

    async def running_count(self, project_id: str) -> int:
        row = await fetch_one(
            self.conn,
            "SELECT COUNT(*) AS c FROM worker_tasks WHERE project_id = ? AND status = 'running'",
            (project_id,),
        )
        return int(row["c"]) if row is not None else 0

    async def claim(
        self,
        project_id: str,
        router_session_id: str,
        *,
        max_concurrent: int = MAX_CONCURRENT_WORKERS,
        lease_seconds: int = LEASE_SECONDS,
        worker_session_id: str | None = None,
    ) -> WorkerTask | None:
        """原子认领一个可执行任务（依赖门控 + 并发上限 + 租约），无可领返回 None。

        ``worker_session_id`` 唯一句柄由调用方（dispatcher）先建临时会话再传入；
        并发竞争失败（rowcount=0）返回 None（由调用方下一轮重试）。
        """
        running = await self.running_count(project_id)
        if running >= max_concurrent:
            return None
        tasks = await self.list_for_router(router_session_id)
        by_id = {t.id: t for t in tasks}
        for task in tasks:
            if task.status != "queued":
                continue
            deps = [by_id[d] for d in task.depends_on if d in by_id]
            # 前序 failed/needs_decision 未裁决时不级联取消（委派语义：等决策），
            # 只是不认领；前序未 completed 也不认领
            if any(d.status != "completed" for d in deps):
                continue
            now = _now()
            cur = await self.conn.execute(
                "UPDATE worker_tasks SET status = 'running', attempt = attempt + 1,"
                " worker_session_id = COALESCE(?, worker_session_id), started_at = ?,"
                " lease_expires_at = ?, heartbeat_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'queued'",
                (worker_session_id, now, _lease_end(lease_seconds), now, now, task.id),
            )
            await self.conn.commit()
            if cur.rowcount == 1:
                claimed = await self.get(task.id)
                assert claimed is not None
                return claimed
        return None

    async def attach_worker(self, task_id: str, worker_session_id: str) -> None:
        """补挂 Worker 临时会话句柄（claim 后、执行前；幂等不覆盖非空值）。"""
        await self.conn.execute(
            "UPDATE worker_tasks SET worker_session_id = COALESCE(worker_session_id, ?),"
            " updated_at = ? WHERE id = ?",
            (worker_session_id, _now(), task_id),
        )
        await self.conn.commit()

    async def transition(
        self,
        task_id: str,
        to: WorkerTaskStatus,
        *,
        result_summary: str | None = None,
        failure_kind: str | None = None,
        artifacts: list[str] | None = None,
    ) -> WorkerTask:
        """七态状态机迁移（非法迁移抛 StorageError）。

        completed 写 result_summary/artifacts 并清空 failure_kind；failed 写
        failure_kind（COALESCE 保留既有值）；终态/重排清空租约。
        """
        task = await self.get(task_id)
        if task is None:
            raise StorageError(f"委派任务不存在: {task_id}")
        ensure_transition_allowed(task.status, to)
        now = _now()
        artifacts_json = json.dumps(artifacts) if artifacts is not None else None
        if to == "completed":
            await self.conn.execute(
                "UPDATE worker_tasks SET status = 'completed', result_summary = ?,"
                " artifacts_json = COALESCE(?, artifacts_json), failure_kind = NULL,"
                " lease_expires_at = NULL, updated_at = ? WHERE id = ?",
                (result_summary or "", artifacts_json, now, task_id),
            )
        elif to == "failed":
            await self.conn.execute(
                "UPDATE worker_tasks SET status = 'failed',"
                " failure_kind = COALESCE(?, failure_kind),"
                " result_summary = COALESCE(?, result_summary),"
                " artifacts_json = COALESCE(?, artifacts_json),"
                " lease_expires_at = NULL, updated_at = ? WHERE id = ?",
                (failure_kind, result_summary, artifacts_json, now, task_id),
            )
        elif to == "queued":
            await self.conn.execute(
                "UPDATE worker_tasks SET status = 'queued', worker_session_id = NULL,"
                " started_at = NULL, lease_expires_at = NULL,"
                " result_summary = COALESCE(?, result_summary),"
                " failure_kind = COALESCE(?, failure_kind), updated_at = ? WHERE id = ?",
                (result_summary, failure_kind, now, task_id),
            )
        else:
            clear_lease = to in TERMINAL_WORKER_STATUSES
            await self.conn.execute(
                "UPDATE worker_tasks SET status = ?,"
                " result_summary = COALESCE(?, result_summary),"
                " failure_kind = COALESCE(?, failure_kind),"
                " artifacts_json = COALESCE(?, artifacts_json), lease_expires_at = ?,"
                " updated_at = ? WHERE id = ?",
                (
                    to,
                    result_summary,
                    failure_kind,
                    artifacts_json,
                    None if clear_lease else task.lease_expires_at,
                    now,
                    task_id,
                ),
            )
        await self.conn.commit()
        updated = await self.get(task_id)
        assert updated is not None
        return updated

    async def heartbeat(
        self, task_id: str, worker_session_id: str, *, lease_seconds: int = LEASE_SECONDS
    ) -> bool:
        """续租（校验 Worker 会话归属与 running 状态）。"""
        cur = await self.conn.execute(
            "UPDATE worker_tasks SET lease_expires_at = ?, heartbeat_at = ?, updated_at = ?"
            " WHERE id = ? AND status = 'running' AND worker_session_id = ?",
            (_lease_end(lease_seconds), _now(), _now(), task_id, worker_session_id),
        )
        await self.conn.commit()
        return cur.rowcount == 1

    async def recover_orphans(self, project_id: str) -> int:
        """孤儿回收：租约过期的 running 任务回收到 queued。

        attempt 不在此 +1（claim 领取时已计数，重领会再 +1，重复累加会双计）。
        只动 worker_tasks 表（红线：与 tasks 表禁止合并，互不回收）。"""
        now = _now()
        rows = await fetch_all(
            self.conn,
            f"SELECT {WORKER_TASK_COLUMNS} FROM worker_tasks WHERE project_id = ?"
            " AND status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
            (project_id, now),
        )
        orphan_ids = [row["id"] for row in rows]
        if not orphan_ids:
            return 0
        placeholders = ", ".join("?" for _ in orphan_ids)
        cur = await self.conn.execute(
            f"UPDATE worker_tasks SET status = 'queued', worker_session_id = NULL,"
            f" started_at = NULL, lease_expires_at = NULL, updated_at = ?"
            f" WHERE id IN ({placeholders})",
            (now, *orphan_ids),
        )
        await self.conn.commit()
        return cur.rowcount if cur.rowcount is not None else 0

    async def apply_decision(
        self, task_id: str, decision: dict[str, Any]
    ) -> WorkerTask:
        """写入决策并按决策迁移（decision.action: retry→queued / cancel→canceled /
        其余 → needs_decision 保持待裁决）。"""
        task = await self.get(task_id)
        if task is None:
            raise StorageError(f"委派任务不存在: {task_id}")
        action = str(decision.get("action", ""))
        target: WorkerTaskStatus
        if action == "retry":
            ensure_transition_allowed(task.status, "queued")
            target = "queued"
        elif action == "cancel":
            ensure_transition_allowed(task.status, "canceled")
            target = "canceled"
        else:
            if "needs_decision" in WORKER_STATUS_TRANSITIONS.get(task.status, set()):
                target = "needs_decision"
            else:
                target = task.status
        await self.conn.execute(
            "UPDATE worker_tasks SET decision_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(decision, ensure_ascii=False), _now(), task_id),
        )
        await self.conn.commit()
        if target != task.status:
            return await self.transition(task_id, target)
        updated = await self.get(task_id)
        assert updated is not None
        return updated


class TaskInboxStore:
    """task_inbox 表读写（Router 会话信箱；severity silent/batch/interrupt）。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    async def publish(
        self,
        *,
        project_id: str,
        router_session_id: str,
        severity: InboxSeverity,
        payload: dict[str, Any],
    ) -> int:
        if severity not in INBOX_SEVERITIES:
            raise StorageError(f"非法信箱 severity: {severity}")
        cur = await self.conn.execute(
            "INSERT INTO task_inbox (project_id, router_session_id, severity, payload,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (project_id, router_session_id, severity, json.dumps(payload, ensure_ascii=False),
             _now()),
        )
        await self.conn.commit()
        return int(cur.lastrowid or 0)

    async def undelivered(self, router_session_id: str) -> list[InboxItem]:
        rows = await fetch_all(
            self.conn,
            f"SELECT {INBOX_COLUMNS} FROM task_inbox WHERE router_session_id = ?"
            " AND delivered_at IS NULL ORDER BY id ASC",
            (router_session_id,),
        )
        return [_row_to_inbox_item(r) for r in rows]

    async def list_for_router(
        self, router_session_id: str, *, include_delivered: bool = True
    ) -> list[InboxItem]:
        sql = (
            f"SELECT {INBOX_COLUMNS} FROM task_inbox WHERE router_session_id = ?"
            + ("" if include_delivered else " AND delivered_at IS NULL")
            + " ORDER BY id ASC"
        )
        rows = await fetch_all(self.conn, sql, (router_session_id,))
        return [_row_to_inbox_item(r) for r in rows]

    async def mark_delivered(self, item_ids: list[int]) -> int:
        """批量标记 delivered_at（pump_digest 防自激：必须先于 send 调用）。"""
        if not item_ids:
            return 0
        placeholders = ", ".join("?" for _ in item_ids)
        cur = await self.conn.execute(
            f"UPDATE task_inbox SET delivered_at = ? WHERE id IN ({placeholders})"
            " AND delivered_at IS NULL",
            (_now(), *item_ids),
        )
        await self.conn.commit()
        return cur.rowcount if cur.rowcount is not None else 0


__all__ = [
    "LEASE_SECONDS",
    "MAX_CONCURRENT_WORKERS",
    "TaskInboxStore",
    "WorkerTaskStore",
]
