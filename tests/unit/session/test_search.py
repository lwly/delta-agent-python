"""T08 P1-04 检索单测：FTS5 英数命中、CJK LIKE 兜底、降级路径、语义占位。"""

from __future__ import annotations

import pytest

from delta_agent_core.session.search import SearchService
from delta_agent_core.session.store import SessionStore
from delta_agent_shared import Message


@pytest.fixture
async def seeded(tmp_path) -> tuple[SessionStore, str]:
    store = await SessionStore.create(tmp_path / "search.db")
    project = await store.create_project("demo", str(tmp_path / "proj"))
    session = await store.create_session(project.id)
    await store.append_message(session.id, Message(role="user", content="hello world search me"))
    await store.append_message(
        session.id, Message(role="assistant", content="这是中文回复：测试检索功能")
    )
    yield store, project.id
    await store.close()


async def test_fts_english_hits(seeded: tuple[SessionStore, str]) -> None:
    store, project_id = seeded
    svc = SearchService(store.conn)
    assert svc._fts_available is True or svc._fts_available is None
    hits = await svc.search("search me", project_id=project_id)
    assert [h.content for h in hits] == ["hello world search me"]
    assert hits[0].role == "user"


async def test_cjk_query_hits_via_like(seeded: tuple[SessionStore, str]) -> None:
    store, project_id = seeded
    svc = SearchService(store.conn)
    hits = await svc.search("中文回复", project_id=project_id)
    assert len(hits) == 1
    assert "测试检索功能" in hits[0].content


async def test_no_match_empty(seeded: tuple[SessionStore, str]) -> None:
    store, project_id = seeded
    svc = SearchService(store.conn)
    assert await svc.search("zzz-not-exist", project_id=project_id) == []
    assert await svc.search("", project_id=project_id) == []


async def test_fts_unavailable_degrades_to_like(seeded: tuple[SessionStore, str]) -> None:
    store, project_id = seeded
    svc = SearchService(store.conn)
    svc._fts_available = False  # 模拟 FTS5 不可用环境
    hits = await svc.search("hello world", project_id=project_id)
    assert len(hits) == 1


async def test_semantic_channel_placeholder(seeded: tuple[SessionStore, str]) -> None:
    store, _ = seeded
    svc = SearchService(store.conn)
    hits, degraded = await svc.semantic("anything")
    assert hits == [] and degraded is True
