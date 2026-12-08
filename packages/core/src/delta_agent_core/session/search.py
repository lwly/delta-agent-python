"""会话全文检索（T08，P1-04）。

本模块的「检索」指的是对会话消息内容的可查询检索（messages_fts / LIKE），
不是会话回放（时间线渲染属 CLI replay 命令）也不是记忆召回（memories 表，
见 ``memory/``）。

通道策略：
- FTS5 trigram（迁移 v5 建成）承接英数查询（trigram 需 ≥3 字符子串）；
- 含 CJK 的查询走 LIKE 兜底（trigram 对 2 字中文词不命中）；
- FTS5 不可用的环境全量 LIKE；
- 语义向量通道仅留接口：``semantic()`` 返回空结果 + 降级标记，embedding
  依赖不引入（P1-04 拍板：embedding 不可用降级全文）。
"""

from __future__ import annotations

from dataclasses import dataclass

import aiosqlite


@dataclass(frozen=True)
class SearchHit:
    """一条检索命中。"""

    session_id: str
    seq: int
    role: str
    content: str
    created_at: str


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SearchService:
    """messages 全文检索（与 SessionStore 共享连接）。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn
        self._fts_available: bool | None = None

    async def _detect_fts(self) -> bool:
        if self._fts_available is None:
            try:
                async with self.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='messages_fts'"
                ) as cur:
                    row = await cur.fetchone()
                self._fts_available = row is not None
            except Exception:  # noqa: BLE001 — 探测失败一律走 LIKE
                self._fts_available = False
        return self._fts_available

    async def search(
        self, query: str, *, project_id: str | None = None, limit: int = 20
    ) -> list[SearchHit]:
        query = query.strip()
        if not query:
            return []
        use_fts = await self._detect_fts() and not _has_cjk(query)
        if use_fts:
            hits = await self._search_fts(query, project_id=project_id, limit=limit)
            if hits is not None:
                return hits
        return await self._search_like(query, project_id=project_id, limit=limit)

    def _base_select(self) -> str:
        return (
            "SELECT m.session_id, m.seq, m.role,"
            " json_extract(m.content_json, '$.content') AS content, m.created_at"
            " FROM messages m JOIN sessions s ON s.id = m.session_id"
            " WHERE s.deleted_at IS NULL"
        )

    async def _search_fts(
        self, query: str, *, project_id: str | None, limit: int
    ) -> list[SearchHit] | None:
        """FTS5 通道；MATCH 语法异常返回 None 交由 LIKE 兜底。"""
        tokens = [t for t in query.split() if t] or [query]
        match = " ".join(f'"{t.replace(chr(34), "")}"' for t in tokens)
        if not match.strip(' "'):
            return []
        project_clause = " AND s.project_id = ?" if project_id is not None else ""
        sql = (
            "WITH hits AS (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?),"
            " base AS (" + self._base_select() + " AND m.id IN (SELECT rowid FROM hits)"
            + project_clause + ")"
            " SELECT * FROM base ORDER BY created_at DESC, seq DESC LIMIT ?"
        )
        params: list[object] = [match]
        if project_id is not None:
            params.append(project_id)
        params.append(limit)
        try:
            async with self.conn.execute(sql, params) as cur:
                rows = await cur.fetchall()
        except aiosqlite.Error:
            return None
        return [
            SearchHit(
                session_id=r["session_id"],
                seq=r["seq"],
                role=r["role"],
                content=r["content"] or "",
                created_at=r["created_at"],
            )
            for r in rows
        ]

    async def _search_like(
        self, query: str, *, project_id: str | None, limit: int
    ) -> list[SearchHit]:
        sql = self._base_select() + (
            " AND json_extract(m.content_json, '$.content') LIKE ? ESCAPE '\\'"
        )
        params: list[object] = [f"%{_escape_like(query)}%"]
        if project_id is not None:
            sql += " AND s.project_id = ?"
            params.append(project_id)
        sql += " ORDER BY m.created_at DESC, m.seq DESC LIMIT ?"
        params.append(limit)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [
            SearchHit(
                session_id=r["session_id"],
                seq=r["seq"],
                role=r["role"],
                content=r["content"] or "",
                created_at=r["created_at"],
            )
            for r in rows
        ]

    async def semantic(
        self, query: str, *, project_id: str | None = None, limit: int = 20
    ) -> tuple[list[SearchHit], bool]:
        """语义向量通道占位：embedding 不可用，返回空结果 + 降级标记。"""
        return ([], True)


__all__ = ["SearchHit", "SearchService"]
