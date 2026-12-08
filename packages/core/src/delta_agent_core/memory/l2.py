"""L2 动态记忆：去重→配额→淘汰写入管线 + 召回评分。

本模块的「动态记忆」指的是会话中经 save_memory 写入的短期工作记忆
（memories 表 layer='l2'），写入管线主体在 ``store.MemoryStore.save``；
不是自动提炼队列（PRD P1-02 尾注，不在本批次）。
"""

from __future__ import annotations

from .store import MemoryEntry, MemoryStore


class Layer2Memory:
    """L2 动态记忆（项目 scope，写入走去重→配额→淘汰管线）。"""

    def __init__(self, store: MemoryStore, project_id: str) -> None:
        self.store = store
        self.project_id = project_id

    async def write(self, content: str, keywords: list[str] | None = None) -> MemoryEntry:
        return await self.store.save(self.project_id, "l2", content, keywords)

    async def recall(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        return await self.store.recall(
            query, project_id=self.project_id, layers=["l2"], limit=limit
        )


__all__ = ["Layer2Memory"]
