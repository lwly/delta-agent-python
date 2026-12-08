"""只读 API 服务层（T08，供 host 消费）。

本模块的「只读 API」指的是 host/前端消费的会话库读取面（项目/会话/消息/
用量/检索），**不是**写路径（会话编排属 SessionService）也不是 HTTP 路由
（FastAPI 装配属 host 包）。core 不感知 FastAPI。
"""

from __future__ import annotations

from delta_agent_shared.types import Message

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


__all__ = ["ReadOnlyApi", "UsageAggregate"]
