"""PlanTaskStore 单测（T07 验收 2）：状态机、竞争领取/依赖门控、租约/心跳、孤儿回收。"""

from __future__ import annotations

import pytest

from delta_agent_core.session.store import SessionStore
from delta_agent_core.session.tasks import PlanNode, PlanTaskStore
from delta_agent_shared import StorageError


def node(session_id: str, title: str = "n", depends_on: list[str] | None = None) -> PlanNode:
    return PlanNode(session_id=session_id, title=title, detail="", depends_on=depends_on or [])


async def test_create_and_list_seq_ordering(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    for title in ("a", "b", "c"):
        await store.create(node(session_id, title))
    nodes = await store.list_nodes(session_id)
    assert [n.seq for n in nodes] == [1, 2, 3]
    assert [n.title for n in nodes] == ["a", "b", "c"]
    assert all(n.status == "queued" for n in nodes)


async def test_transition_state_machine(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    nid = await store.create(node(session_id))

    await store.transition(nid, "running")
    await store.transition(nid, "completed", result="结果")
    got = await store.get(nid)
    assert got is not None
    assert (got.status, got.result, got.error) == ("completed", "结果", None)

    # 非法迁移
    with pytest.raises(StorageError, match="非法任务状态迁移"):
        await store.transition(nid, "running")
    nid2 = await store.create(node(session_id, "n2"))
    with pytest.raises(StorageError, match="非法任务状态迁移"):
        await store.transition(nid2, "completed")  # queued → completed 不合法
    with pytest.raises(StorageError):
        await store.transition("missing", "running")


async def test_rework_requeue_failed_to_queued(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    nid = await store.create(node(session_id))
    await store.transition(nid, "running")
    await store.transition(nid, "failed", error="boom")
    await store.transition(nid, "queued")  # 返工重排
    got = await store.get(nid)
    assert got is not None
    assert got.status == "queued" and got.worker_id is None
    assert got.error == "boom"  # 失败原因保留


async def test_claim_sets_lease_and_exhausts(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    nid = await store.create(node(session_id))

    claimed = await store.claim(session_id, "w1", lease_seconds=60)
    assert claimed is not None and claimed.id == nid
    assert claimed.status == "running" and claimed.worker_id == "w1"
    assert claimed.lease_expires_at is not None and claimed.heartbeat_at is not None
    assert claimed.attempts == 1
    # 无更多可领节点
    assert await store.claim(session_id, "w2") is None


async def test_claim_respects_dependencies(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    a = await store.create(node(session_id, "a"))
    b = await store.create(node(session_id, "b", depends_on=[a]))

    first = await store.claim(session_id, "w1")
    assert first is not None and first.id == a
    # b 的前序未完成：不可领
    assert await store.claim(session_id, "w2") is None
    await store.transition(a, "completed", result="a-done")
    second = await store.claim(session_id, "w2")
    assert second is not None and second.id == b


async def test_claim_cancels_blocked_on_failed_dep(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    a = await store.create(node(session_id, "a"))
    b = await store.create(node(session_id, "b", depends_on=[a]))
    await store.transition(a, "running")
    await store.transition(a, "failed", error="x")

    # claim 过程中把依赖死局的 b 级联取消，返回 None
    assert await store.claim(session_id, "w1") is None
    got = await store.get(b)
    assert got is not None and got.status == "canceled"


async def test_heartbeat_requires_owner_and_running(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    nid = await store.create(node(session_id))
    await store.claim(session_id, "w1", lease_seconds=60)

    assert await store.heartbeat(nid, "w2") is False  # 非归属 worker
    assert await store.heartbeat(nid, "w1", lease_seconds=120) is True
    got = await store.get(nid)
    assert got is not None and got.heartbeat_at is not None
    # 终态后不可续租
    await store.transition(nid, "completed")
    assert await store.heartbeat(nid, "w1") is False


async def test_recover_orphans_requeues_expired_lease(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    nid = await store.create(node(session_id))
    await store.claim(session_id, "w1", lease_seconds=60)
    # 手动把租约改成过去时刻（模拟 Worker 挂掉）
    await seeded_store.conn.execute(
        "UPDATE tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (nid,)
    )
    await seeded_store.conn.commit()

    assert await store.recover_orphans(session_id) == 1
    got = await store.get(nid)
    assert got is not None
    assert got.status == "queued" and got.worker_id is None
    # 回收后可被其他 worker 重新竞争领取
    reclaimed = await store.claim(session_id, "w2", lease_seconds=60)
    assert reclaimed is not None and reclaimed.id == nid
    assert reclaimed.attempts == 2 and reclaimed.worker_id == "w2"


async def test_cancel_blocked(seeded_store: SessionStore) -> None:
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    a = await store.create(node(session_id, "a"))
    b = await store.create(node(session_id, "b", depends_on=[a]))
    c = await store.create(node(session_id, "c", depends_on=[b]))
    await store.transition(a, "running")
    await store.transition(a, "failed", error="x")

    assert await store.cancel_blocked(session_id) == 1  # 只取消直接受阻的 b
    got_b = await store.get(b)
    assert got_b is not None and got_b.status == "canceled"
    # b 取消后 c 仍 queued（本方法只做一层；claim 扫描会继续级联）
    got_c = await store.get(c)
    assert got_c is not None and got_c.status == "queued"
