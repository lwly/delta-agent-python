"""T08 P1-02 记忆单测：L1/L2/L3 往返、去重、配额淘汰、召回评分。"""

from __future__ import annotations

import pytest

from delta_agent_core.memory import (
    USER_SCOPE,
    Layer1Memory,
    Layer2Memory,
    Layer3Memory,
    MemoryStore,
)
from delta_agent_core.session.store import SessionStore


@pytest.fixture
async def store(tmp_path) -> SessionStore:
    s = await SessionStore.create(tmp_path / "memory.db")
    yield s
    await s.close()


async def test_l1_user_scope_roundtrip(store: SessionStore) -> None:
    l1 = Layer1Memory(MemoryStore(store.conn))
    await l1.save_fact("用户偏好 vim 编辑器", ["vim"])
    entries = await l1.recall("vim")
    assert len(entries) == 1
    assert entries[0].project_id == USER_SCOPE
    assert entries[0].layer == "l1"
    assert entries[0].access_count == 1  # 召回副作用
    assert entries[0].last_accessed_at is not None


async def test_l2_dedup(store: SessionStore) -> None:
    m = MemoryStore(store.conn)
    l2 = Layer2Memory(m, "p1")
    first = await l2.write("项目使用 uv 管理依赖", ["uv"])
    second = await l2.write("项目使用 uv 管理依赖")
    assert second.id == first.id  # 归一化同内容 → 更新而非新增
    rows = await m.recall("uv", project_id="p1")
    assert len(rows) == 1


async def test_l2_quota_eviction(store: SessionStore) -> None:
    m = MemoryStore(store.conn, quota=3)
    l2 = Layer2Memory(m, "p1")
    for i in range(3):
        await l2.write(f"条目 {i} uniq{i}")
    # 提升前两条的 score（模拟被召回过；token 互不相同，命中互不干扰）
    await m.recall("uniq0", project_id="p1")
    await m.recall("uniq1", project_id="p1")
    await l2.write("第四条内容 uniq3")
    # 配额 3：score 最低（从未被召回的条目 2）被淘汰
    assert await m.recall("uniq2", project_id="p1") == []
    assert len(await m.recall("uniq0", project_id="p1")) == 1


async def test_l3_project_scope(store: SessionStore) -> None:
    l3 = Layer3Memory(MemoryStore(store.conn), "proj-1")
    await l3.save_note("本项目部署走 docker compose", ["docker"])
    hits = await l3.recall("docker")
    assert len(hits) == 1
    assert hits[0].project_id == "proj-1"
    # 其他项目不可见（L1 用户级除外）
    other = Layer3Memory(MemoryStore(store.conn), "proj-2")
    assert await other.recall("docker") == []


async def test_recall_scoring_prefers_recency_and_hits(store: SessionStore) -> None:
    l2 = Layer2Memory(MemoryStore(store.conn), "p1")
    await l2.write("无关内容 foo")
    await l2.write("关于测试策略的约定 bar")
    top = await l2.recall("测试策略")
    assert top and "测试策略" in top[0].content


async def test_recall_no_match_returns_empty(store: SessionStore) -> None:
    l2 = Layer2Memory(MemoryStore(store.conn), "p1")
    await l2.write("完全无关的内容")
    assert await l2.recall("不存在词") == []
