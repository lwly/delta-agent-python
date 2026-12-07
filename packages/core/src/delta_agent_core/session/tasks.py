"""PlanTaskStore：Plan/Multi-Agent 任务表读写 + 状态机 + 租约（T07，P0-10/11）。

本模块的「任务」指的是 Plan 拆解出的执行节点（tasks 表，glossary §3），
不是委派场景的 worker_tasks 表（glossary §4，P1-16 属 T08，两表禁止合并），
也不是内置工具 todo_write 的临时待办。

约定：

- 状态机 ``queued→running→completed|failed|canceled``；另允许 ``queued→canceled``
  （前序失败级联取消）与 ``failed→queued``（检查者返工重排）；非法迁移抛
  StorageError；
- ``claim`` 竞争领取：原子性由单条 ``UPDATE … WHERE status='queued'`` 的 rowcount
  保证（并发 worker 只有一个能改成 running）；领取时写入租约
  ``lease_expires_at = now + lease_seconds``；依赖门控——前序节点全部 completed
  才可领取，前序 failed/canceled 的节点自动级联取消（防 Worker Pool 死等）；
- 孤儿回收（P1-14 骨架）：``recover_orphans`` 把租约过期的 running 节点回收为
  queued（worker/租约清空），claim 前自动执行；
- 时间戳全部 UTC ISO 字符串（与 store.py 口径一致），租约比较按字典序成立。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import aiosqlite
from pydantic import BaseModel

from delta_agent_shared import StorageError

from .db import fetch_all, fetch_one

TaskStatus = Literal["queued", "running", "completed", "failed", "canceled"]

TASK_COLUMNS = (
    "id, session_id, seq, title, detail, depends_on_json, status, result, error, "
    "worker_id, lease_expires_at, heartbeat_at, attempts, created_at, updated_at"
)

#: 状态机合法迁移表（缺省目标 = 非法）
_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "canceled"},
    "running": {"completed", "failed", "canceled"},
    "failed": {"queued"},
    "canceled": set(),
    "completed": set(),
}

_TERMINAL_STATUSES = ("completed", "failed", "canceled")


class PlanNode(BaseModel):
    """tasks 表行（Plan 拆解节点）。``depends_on`` 存前序节点 id 列表。"""

    id: str = ""
    session_id: str = ""
    seq: int = 0
    title: str = ""
    detail: str = ""
    depends_on: list[str] = []
    status: TaskStatus = "queued"
    result: str | None = None
    error: str | None = None
    worker_id: str | None = None
    lease_expires_at: str | None = None
    heartbeat_at: str | None = None
    attempts: int = 0
    created_at: str = ""
    updated_at: str = ""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _lease_end(lease_seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=lease_seconds)).isoformat()


def _row_to_node(row: aiosqlite.Row) -> PlanNode:
    return PlanNode(
        id=row["id"],
        session_id=row["session_id"],
        seq=row["seq"],
        title=row["title"],
        detail=row["detail"],
        depends_on=json.loads(row["depends_on_json"]),
        status=row["status"],
        result=row["result"],
        error=row["error"],
        worker_id=row["worker_id"],
        lease_expires_at=row["lease_expires_at"],
        heartbeat_at=row["heartbeat_at"],
        attempts=row["attempts"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class PlanTaskStore:
    """tasks 表 CRUD + 状态机 + 租约（持有会话库连接，进程生命周期内复用）。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    async def create(self, node: PlanNode) -> str:
        """落库一个节点，返回 id（未预置 id 时分配 uuid；seq 会话内 MAX+1）。"""
        node_id = node.id or str(uuid.uuid4())
        row = await fetch_one(
            self.conn, "SELECT COALESCE(MAX(seq), 0) AS s FROM tasks WHERE session_id = ?",
            (node.session_id,),
        )
        seq = (row["s"] if row is not None else 0) + 1
        now = _now()
        await self.conn.execute(
            "INSERT INTO tasks (id, session_id, seq, title, detail, depends_on_json, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                node_id,
                node.session_id,
                seq,
                node.title,
                node.detail,
                json.dumps(node.depends_on),
                node.status,
                now,
                now,
            ),
        )
        await self.conn.commit()
        return node_id

    async def get(self, node_id: str) -> PlanNode | None:
        row = await fetch_one(
            self.conn, f"SELECT {TASK_COLUMNS} FROM tasks WHERE id = ?", (node_id,)
        )
        return _row_to_node(row) if row is not None else None

    async def list_nodes(self, session_id: str) -> list[PlanNode]:
        rows = await fetch_all(
            self.conn,
            f"SELECT {TASK_COLUMNS} FROM tasks WHERE session_id = ? ORDER BY seq ASC",
            (session_id,),
        )
        return [_row_to_node(r) for r in rows]

    async def claim(
        self, session_id: str, worker_id: str, *, lease_seconds: int = 120
    ) -> PlanNode | None:
        """竞争领取一个可执行节点（前序全部 completed；写入租约），无则返回 None。

        前序 failed/canceled 的 queued 节点先级联取消（queued→canceled），防
        Worker Pool 在依赖死局上空转；领取前先回收过期租约的孤儿节点。
        """
        await self.recover_orphans(session_id)
        nodes = await self.list_nodes(session_id)
        by_id = {n.id: n for n in nodes}
        for node in nodes:
            if node.status != "queued":
                continue
            deps = [by_id[d] for d in node.depends_on if d in by_id]
            if any(d.status in ("failed", "canceled") for d in deps):
                await self.transition(node.id, "canceled")
                continue
            if any(d.status != "completed" for d in deps):
                continue
            now = _now()
            cur = await self.conn.execute(
                "UPDATE tasks SET status = 'running', worker_id = ?, lease_expires_at = ?,"
                " heartbeat_at = ?, attempts = attempts + 1, updated_at = ?"
                " WHERE id = ? AND status = 'queued'",
                (worker_id, _lease_end(lease_seconds), now, now, node.id),
            )
            await self.conn.commit()
            if cur.rowcount == 1:
                claimed = await self.get(node.id)
                assert claimed is not None
                return claimed
            # rowcount == 0：并发竞争失败（被其他 worker 抢走），继续扫下一个
        return None

    async def transition(
        self,
        node_id: str,
        to: TaskStatus,
        *,
        result: str | None = None,
        error: str | None = None,
    ) -> None:
        """状态迁移（状态机校验，非法迁移抛 StorageError）。

        completed 显式写入 result 并清空 error；failed/queued 对 result/error
        取 COALESCE（保留既有值，除非显式传入）；终态/queued 清空租约，
        queued（返工重排）同时清空 worker 归属。
        """
        node = await self.get(node_id)
        if node is None:
            raise StorageError(f"任务节点不存在: {node_id}")
        if to not in _ALLOWED_TRANSITIONS.get(node.status, set()):
            raise StorageError(f"非法任务状态迁移: {node.status} → {to}")
        now = _now()
        if to == "completed":
            await self.conn.execute(
                "UPDATE tasks SET status = 'completed', result = ?, error = NULL,"
                " lease_expires_at = NULL, updated_at = ? WHERE id = ?",
                (result or "", now, node_id),
            )
        elif to == "queued":
            await self.conn.execute(
                "UPDATE tasks SET status = 'queued', worker_id = NULL,"
                " lease_expires_at = NULL, result = COALESCE(?, result),"
                " error = COALESCE(?, error), updated_at = ? WHERE id = ?",
                (result, error, now, node_id),
            )
        else:
            clear_lease = to in _TERMINAL_STATUSES
            await self.conn.execute(
                "UPDATE tasks SET status = ?, result = COALESCE(?, result),"
                " error = COALESCE(?, error), lease_expires_at = ?, updated_at = ?"
                " WHERE id = ?",
                (to, result, error, None if clear_lease else node.lease_expires_at, now, node_id),
            )
        await self.conn.commit()

    async def heartbeat(
        self, node_id: str, worker_id: str, *, lease_seconds: int = 120
    ) -> bool:
        """续租（校验 worker 归属与 running 状态）；节点不可续租返回 False。"""
        cur = await self.conn.execute(
            "UPDATE tasks SET lease_expires_at = ?, heartbeat_at = ?, updated_at = ?"
            " WHERE id = ? AND status = 'running' AND worker_id = ?",
            (_lease_end(lease_seconds), _now(), _now(), node_id, worker_id),
        )
        await self.conn.commit()
        return cur.rowcount == 1

    async def recover_orphans(self, session_id: str) -> int:
        """孤儿回收：租约过期的 running 节点回收到 queued，返回回收数量。"""
        now = _now()
        cur = await self.conn.execute(
            "UPDATE tasks SET status = 'queued', worker_id = NULL, lease_expires_at = NULL,"
            " updated_at = ? WHERE session_id = ? AND status = 'running'"
            " AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
            (now, session_id, now),
        )
        await self.conn.commit()
        return cur.rowcount if cur.rowcount is not None else 0

    async def cancel_blocked(self, session_id: str) -> int:
        """级联取消：前序 failed/canceled 的 queued 节点取消，返回取消数量。"""
        nodes = await self.list_nodes(session_id)
        by_id = {n.id: n for n in nodes}
        canceled = 0
        for node in nodes:
            if node.status != "queued":
                continue
            deps = [by_id[d] for d in node.depends_on if d in by_id]
            if any(d.status in ("failed", "canceled") for d in deps):
                await self.transition(node.id, "canceled")
                canceled += 1
        return canceled
