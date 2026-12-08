"""只读 API 服务层（T08，供 host 消费）。

本模块的「只读 API」指的是 host/前端消费的会话库读取面（项目/会话/消息/
用量/检索/委派台账），**不是**写路径（会话编排属 SessionService、委派编排
属 router.dispatcher）也不是 HTTP 路由（FastAPI 装配属 host 包）。core 不感知 FastAPI。
"""

from __future__ import annotations

import json

from delta_agent_shared.types import Message

from ..router.store import TaskInboxStore, WorkerTaskStore
from ..router.types import InboxItem, WorkerTask
from ..session.search import SearchHit, SearchService
from ..session.store import ProjectRow, SessionRow, SessionStore


class UsageAggregate:
    """usage 表聚合结果。"""

    def __init__(self, input_tokens: int, output_tokens: int, cost: float) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cost = cost

    def as_dict(self) -> dict[str, float]:
        return {
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "cost": self.cost,
        }


class ReadOnlyApi:
    """会话库只读面（host 路由经本层取数）。"""

    def __init__(self, store: SessionStore) -> None:
        self.store = store
        self._search = SearchService(store.conn)
        self._worker_tasks = WorkerTaskStore(store.conn)
        self._inbox = TaskInboxStore(store.conn)

    async def list_projects(self) -> list[ProjectRow]:
        return await self.store.list_projects()

    async def list_sessions(self, project_id: str) -> list[SessionRow]:
        return await self.store.list_sessions(project_id)

    async def session_messages(self, session_id: str) -> list[Message]:
        return await self.store.list_messages(session_id)

    async def usage_summary(self, session_id: str) -> UsageAggregate:
        async with self.store.conn.execute(
            "SELECT COALESCE(SUM(input_tokens), 0) AS i, COALESCE(SUM(output_tokens), 0) AS o,"
            " COALESCE(SUM(cost_usd), 0) AS c FROM usage WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        return UsageAggregate(int(row["i"]), int(row["o"]), float(row["c"]))

    async def search(
        self, query: str, *, project_id: str | None = None, limit: int = 20
    ) -> list[SearchHit]:
        return await self._search.search(query, project_id=project_id, limit=limit)

    # ── 委派只读面（T10，P1-16）────────────────────────────────────────────────

    async def router_sessions(self, project_id: str) -> list[SessionRow]:
        """项目下 kind='router' 会话清单（创建序）。"""
        async with self.store.conn.execute(
            f"SELECT {SESSION_COLUMNS_SQL} FROM sessions "
            "WHERE project_id = ? AND kind = 'router' AND deleted_at IS NULL "
            "ORDER BY created_at ASC",
            (project_id,),
        ) as cur:
            rows = list(await cur.fetchall())
        keys = rows[0].keys() if rows else ()
        out: list[SessionRow] = []
        for r in rows:
            out.append(
                SessionRow(
                    id=r["id"],
                    project_id=r["project_id"],
                    title=r["title"],
                    mode=r["mode"],
                    model=r["model"],
                    kind=r["kind"],
                    status=r["status"],
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                    deleted_at=r["deleted_at"],
                    worktree_path=r["worktree_path"] if "worktree_path" in keys else None,
                    worktree_branch=r["worktree_branch"] if "worktree_branch" in keys else None,
                )
            )
        return out

    async def worker_tasks(
        self, project_id: str, *, router_session_id: str | None = None
    ) -> list[WorkerTask]:
        if router_session_id is not None:
            return await self._worker_tasks.list_for_router(router_session_id)
        return await self._worker_tasks.list_for_project(project_id)

    async def inbox_items(
        self,
        project_id: str,
        *,
        router_session_id: str | None = None,
        undelivered_only: bool = False,
    ) -> list[InboxItem]:
        if router_session_id is not None:
            if undelivered_only:
                return await self._inbox.undelivered(router_session_id)
            return await self._inbox.list_for_router(router_session_id)
        sql = (
            "SELECT id, project_id, router_session_id, severity, payload, delivered_at,"
            " created_at FROM task_inbox WHERE project_id = ?"
            + (" AND delivered_at IS NULL" if undelivered_only else "")
            + " ORDER BY id ASC"
        )
        async with self.store.conn.execute(sql, (project_id,)) as cur:
            rows = await cur.fetchall()
        return [
            InboxItem(
                id=int(r["id"]),
                project_id=r["project_id"],
                router_session_id=r["router_session_id"],
                severity=r["severity"],
                payload=json.loads(r["payload"]),
                delivered_at=r["delivered_at"],
                created_at=r["created_at"],
            )
            for r in rows
        ]


SESSION_COLUMNS_SQL = (
    "id, project_id, title, mode, model, kind, status, created_at, updated_at, deleted_at, "
    "worktree_path, worktree_branch"
)


__all__ = ["ReadOnlyApi", "UsageAggregate"]
