"""SessionStore 单测：五表 CRUD、软删除→恢复→purge、WAL（T05 验收 1）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_core.session.store import SessionStore
from delta_agent_shared import Message, StorageError, ToolCall, UsageSummary


async def test_project_lifecycle(tmp_path: Path) -> None:
    store = await SessionStore.create(tmp_path / "a.db")
    try:
        project = await store.create_project("demo", str(tmp_path / "proj"))
        assert project.root_path.endswith("proj")
        # 重复注册同路径 → StorageError（UNIQUE root_path）
        with pytest.raises(StorageError):
            await store.create_project("dup", str(tmp_path / "proj"))
        found = await store.find_project_by_root(str(tmp_path / "proj"))
        assert found is not None and found.id == project.id
        # 软删除后 find 不可见 → revive 复活
        await store.soft_delete("project", project.id)
        assert await store.find_project_by_root(str(tmp_path / "proj")) is None
        revived = await store.revive_project_by_root(str(tmp_path / "proj"))
        assert revived is not None and revived.id == project.id
    finally:
        await store.close()


async def test_session_crud_and_latest(seeded_store: SessionStore) -> None:
    project_id, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    session = await seeded_store.get_session(session_id)
    assert session is not None and session.title == "demo session" and session.status == "active"
    other = await seeded_store.create_session(project_id, title="second")
    rows = await seeded_store.list_sessions(project_id)
    assert [r.id for r in rows] == [other.id, session_id]  # updated_at DESC
    latest = await seeded_store.latest_session(project_id)
    assert latest is not None and latest.id == other.id
    assert await seeded_store.get_session("nope") is None


async def test_message_roundtrip_with_tool_calls(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    call = ToolCall(id="c1", name="read_file", arguments='{"path":"a.txt"}')
    await seeded_store.append_message(
        session_id, Message(role="assistant", content="调用工具", tool_calls=[call])
    )
    await seeded_store.append_message(
        session_id, Message(role="tool", content="文件内容", tool_call_id="c1")
    )
    msgs = await seeded_store.list_messages(session_id)
    assert [m.role for m in msgs] == ["user", "assistant", "tool"]
    assert msgs[1].tool_calls is not None and msgs[1].tool_calls[0].name == "read_file"
    assert msgs[2].tool_call_id == "c1"
    # 原始消息永不删除：重复 append seq 单调递增
    last_id = await seeded_store.append_message(session_id, Message(role="user", content="追问"))
    assert last_id >= 3


async def test_compaction_and_usage_rows(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    await seeded_store.record_compaction(
        session_id, before_tokens=1000, after_tokens=400, summary="摘要"
    )
    await seeded_store.append_usage(
        session_id,
        1,
        UsageSummary(input_tokens=100, output_tokens=20, cost=0.0),
        model="fake-model",
    )
    async with seeded_store.conn.execute(
        "SELECT before_tokens, after_tokens, summary_json FROM compactions WHERE session_id = ?",
        (session_id,),
    ) as cur:
        row = await cur.fetchone()
    summary = json.loads(row["summary_json"])["summary"]
    assert row is not None and row["before_tokens"] == 1000 and "摘要" in summary
    async with seeded_store.conn.execute(
        "SELECT input_tokens, model, created_at FROM usage WHERE session_id = ?", (session_id,)
    ) as cur:
        urow = await cur.fetchone()
    assert urow is not None and urow["input_tokens"] == 100 and urow["model"] == "fake-model"
    assert urow["created_at"]


async def test_soft_delete_restore_purge_session(tmp_path: Path) -> None:
    store = await SessionStore.create(tmp_path / "b.db")
    try:
        project = await store.create_project("demo", str(tmp_path / "proj"))
        session = await store.create_session(project.id)
        await store.append_message(session.id, Message(role="user", content="hi"))
        await store.append_usage(
            session.id, 1, UsageSummary(input_tokens=1, output_tokens=1, cost=0.0)
        )

        await store.soft_delete("session", session.id)
        assert await store.get_session(session.id) is None  # 存活口径不可见
        # 项目在回收站时恢复被拒（对齐 TS restoreSession）
        await store.soft_delete("project", project.id)
        with pytest.raises(StorageError, match="project is in trash"):
            await store.restore("session", session.id)
        await store.restore("project", project.id)
        await store.restore("session", session.id)
        assert await store.get_session(session.id) is not None
        assert (await store.list_messages(session.id))[0].content == "hi"

        await store.purge("session", session.id)
        async with store.conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE session_id = ?", (session.id,)
        ) as cur:
            assert (await cur.fetchone())["n"] == 0
        async with store.conn.execute(
            "SELECT COUNT(*) AS n FROM sessions WHERE id = ?", (session.id,)
        ) as cur:
            assert (await cur.fetchone())["n"] == 0
    finally:
        await store.close()


async def test_restore_project_cascades_sessions(tmp_path: Path) -> None:
    """restore 项目对称级联恢复会话；此前单独软删的会话不被波及。"""
    store = await SessionStore.create(tmp_path / "d.db")
    try:
        project = await store.create_project("demo", str(tmp_path / "proj"))
        s1 = await store.create_session(project.id)
        s2 = await store.create_session(project.id)
        await store.soft_delete("session", s2.id)  # 项目删除前已被单独软删
        await store.soft_delete("project", project.id)
        await store.restore("project", project.id)
        assert await store.get_session(s1.id) is not None  # 随项目级联恢复
        assert await store.get_session(s2.id) is None  # 单独软删的保持回收站
    finally:
        await store.close()


async def test_purge_project_cascades(tmp_path: Path) -> None:
    store = await SessionStore.create(tmp_path / "c.db")
    try:
        project = await store.create_project("demo", str(tmp_path / "proj"))
        s1 = await store.create_session(project.id)
        s2 = await store.create_session(project.id)
        await store.append_message(s1.id, Message(role="user", content="x"))
        await store.soft_delete("project", project.id)
        await store.purge("project", project.id)
        async with store.conn.execute("SELECT COUNT(*) AS n FROM sessions") as cur:
            assert (await cur.fetchone())["n"] == 0
        async with store.conn.execute("SELECT COUNT(*) AS n FROM projects") as cur:
            assert (await cur.fetchone())["n"] == 0
        assert await store.get_session(s1.id) is None
        assert await store.get_session(s2.id) is None
    finally:
        await store.close()


async def test_wal_mode_assert(seeded_store: SessionStore) -> None:
    async with seeded_store.conn.execute("PRAGMA journal_mode") as cur:
        row = await cur.fetchone()
    assert row is not None and str(row[0]).lower() == "wal"
