"""L1 用户级长期事实记忆（跨项目共享，scope = USER_SCOPE）。

本模块的「L1」指的是用户级长期事实（偏好、身份类信息），不是项目级记忆
（L3）也不是会话工作记忆（L2）。
"""

from __future__ import annotations

from .store import USER_SCOPE, MemoryEntry, MemoryStore


class Layer1Memory:
    """L1 用户级长期事实（USER_SCOPE，跨项目共享）。"""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    async def save_fact(self, content: str, keywords: list[str] | None = None) -> MemoryEntry:
        return await self.store.save(USER_SCOPE, "l1", content, keywords)

    async def recall(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        return await self.store.recall(query, layers=["l1"], limit=limit)


__all__ = ["Layer1Memory"]
