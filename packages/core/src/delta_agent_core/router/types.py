"""Router/Worker 委派类型与七态状态机（T10，P1-16，F-58）。

本模块的「委派任务」指的是 worker_tasks 表行（Router 拆解、Worker 临时会话
执行），不是 Plan 节点的 tasks 表行（glossary §3 vs §4，禁止合并），也不是
后台命令的内存态 bg_* 句柄（F-54）。

七态状态机（``queued→running→completed|failed|needs_decision|interrupted|canceled``）：

- ``needs_decision``：执行结果需 Router/用户裁决（L3 只标记不 steer 的落点）；
- ``interrupted``：被看门狗/用户中断，可重排 queued；
- 终态 ``completed``/``canceled``；``failed`` 允许经 decision 重排 queued。
"""

from __future__ import annotations

import json
from typing import Any, Literal

import aiosqlite
from pydantic import BaseModel

from delta_agent_shared.errors import StorageError

WorkerTaskStatus = Literal[
    "queued", "running", "needs_decision", "interrupted", "completed", "failed", "canceled"
]

InboxSeverity = Literal["silent", "batch", "interrupt"]

INBOX_SEVERITIES: tuple[InboxSeverity, ...] = ("silent", "batch", "interrupt")

WORKER_STATUSES: tuple[WorkerTaskStatus, ...] = (
    "queued",
    "running",
    "needs_decision",
    "interrupted",
    "completed",
    "failed",
    "canceled",
)

#: 七态状态机合法迁移表（缺省目标 = 非法，与 tasks 表口径一致：非法迁移抛 StorageError）
WORKER_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "canceled"},
    "running": {"completed", "failed", "needs_decision", "interrupted", "canceled"},
    "needs_decision": {"running", "queued", "failed", "canceled"},
    "interrupted": {"queued", "canceled"},
    "failed": {"queued", "canceled"},
    "completed": set(),
    "canceled": set(),
}

TERMINAL_WORKER_STATUSES: tuple[WorkerTaskStatus, ...] = ("completed", "canceled")

#: failure_kind 取值（F-58 口径；watchdog_l2 = 看门狗越界强杀，不重试）
FAILURE_KINDS: tuple[str, ...] = (
    "timeout",
    "budget_exhausted",
    "provider_error",
    "aborted",
    "watchdog_l2",
    "permission_denied",
    "unknown",
)

WORKER_TASK_COLUMNS = (
    "id, project_id, router_session_id, goal, acceptance, executor, permission_mode, "
    "status, depends_on_json, artifacts_json, result_summary, failure_kind, "
    "decision_json, attempt, worker_session_id, started_at, lease_expires_at, "
    "heartbeat_at, created_at, updated_at"
)

INBOX_COLUMNS = (
    "id, project_id, router_session_id, severity, payload, delivered_at, created_at"
)


class WorkerTask(BaseModel):
    """worker_tasks 表行。``executor`` 与 sessions.model 同值（F-58：Worker
    执行器即模型 id，外部 CLI 只能当 Worker）。"""

    id: str = ""
    project_id: str = ""
    router_session_id: str = ""
    goal: str = ""
    acceptance: str = ""
    executor: str = ""
    permission_mode: str = "default"
    status: WorkerTaskStatus = "queued"
    depends_on: list[str] = []
    artifacts: list[str] = []
    result_summary: str | None = None
    failure_kind: str | None = None
    decision: dict[str, Any] | None = None
    attempt: int = 0
    worker_session_id: str | None = None
    started_at: str | None = None
    lease_expires_at: str | None = None
    heartbeat_at: str | None = None
    created_at: str = ""
    updated_at: str = ""


class InboxItem(BaseModel):
    """task_inbox 表行（Router 会话信箱；pump_digest 先标记 delivered_at 后 send）。"""

    id: int = 0
    project_id: str = ""
    router_session_id: str = ""
    severity: InboxSeverity = "batch"
    payload: dict[str, Any] = {}
    delivered_at: str | None = None
    created_at: str = ""

    @property
    def is_interrupt(self) -> bool:
        return self.severity == "interrupt"


def _row_to_worker_task(row: aiosqlite.Row) -> WorkerTask:
    keys = row.keys()
    decision_raw = row["decision_json"]
    return WorkerTask(
        id=row["id"],
        project_id=row["project_id"],
        router_session_id=row["router_session_id"],
        goal=row["goal"],
        acceptance=row["acceptance"],
        executor=row["executor"],
        permission_mode=row["permission_mode"],
        status=row["status"],
        depends_on=json.loads(row["depends_on_json"]),
        artifacts=json.loads(row["artifacts_json"]),
        result_summary=row["result_summary"],
        failure_kind=row["failure_kind"],
        decision=json.loads(decision_raw) if decision_raw else None,
        attempt=row["attempt"],
        worker_session_id=row["worker_session_id"],
        started_at=row["started_at"] if "started_at" in keys else None,
        lease_expires_at=row["lease_expires_at"],
        heartbeat_at=row["heartbeat_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_inbox_item(row: aiosqlite.Row) -> InboxItem:
    return InboxItem(
        id=int(row["id"]),
        project_id=row["project_id"],
        router_session_id=row["router_session_id"],
        severity=row["severity"],
        payload=json.loads(row["payload"]),
        delivered_at=row["delivered_at"],
        created_at=row["created_at"],
    )


def ensure_transition_allowed(from_status: str, to: WorkerTaskStatus) -> None:
    """七态状态机校验：非法迁移抛 StorageError（与 PlanTaskStore 口径一致）。"""
    if to not in WORKER_STATUS_TRANSITIONS.get(from_status, set()):
        raise StorageError(f"非法委派任务状态迁移: {from_status} → {to}")
