"""L3 项目级记忆（项目约定/长期说明，scope = project_id）。

本模块的「L3」指的是挂具体项目的长期记忆条目，不是用户级（L1）；
与项目级 agent.md（提示词 L3 Project 层）无关——那是提示词覆盖文件。
"""

from __future__ import annotations

from .store import MemoryEntry, MemoryStore


class Layer3Memory:
    """L3 项目级记忆（project_id scope）。"""

    def __init__(self, store: MemoryStore, project_id: str) -> None:
        self.store = store
        self.project_id = project_id

    async def save_note(self, content: str, keywords: list[str] | None = None) -> MemoryEntry:
        return await self.store.save(self.project_id, "l3", content, keywords)

    async def recall(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        return await self.store.recall(
            query, project_id=self.project_id, layers=["l3"], limit=limit
        )


__all__ = ["Layer3Memory"]
