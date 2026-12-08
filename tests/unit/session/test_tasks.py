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
    assert got.attempts == 1  # P1-14：孤儿回收 retries+1
    # 回收后可被其他 worker 重新竞争领取
    reclaimed = await store.claim(session_id, "w2", lease_seconds=60)
    assert reclaimed is not None and reclaimed.id == nid
    assert reclaimed.attempts == 2 and reclaimed.worker_id == "w2"


async def test_recover_orphans_all_across_sessions(tmp_path) -> None:
    """启动孤儿扫描：跨全部会话回收（T10 P1-14）。"""
    from delta_agent_core.session.store import SessionStore

    store = await SessionStore.create(tmp_path / "orphans.db")
    try:
        project = await store.create_project("demo", str(tmp_path / "proj"))
        s1 = await store.create_session(project.id)
        s2 = await store.create_session(project.id)
        tasks = PlanTaskStore(store.conn)
        for sid in (s1.id, s2.id):
            nid = await tasks.create(node(sid))
            await tasks.claim(sid, "w1", lease_seconds=60)
            await store.conn.execute(
                "UPDATE tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                (nid,),
            )
        await store.conn.commit()
        assert await tasks.recover_orphans_all() == 2
        for sid in (s1.id, s2.id):
            nodes = await tasks.list_nodes(sid)
            assert all(n.status == "queued" for n in nodes)
    finally:
        await store.close()


async def test_cancel_active_cascades_session_delete(seeded_store: SessionStore) -> None:
    """会话删除级联：queued/running 全部 canceled（T10 P1-14）。"""
    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    a = await store.create(node(session_id, "a"))
    b = await store.create(node(session_id, "b"))
    c = await store.create(node(session_id, "c"))
    await store.transition(a, "running")
    await store.transition(b, "running")
    await store.transition(b, "completed")  # 终态不受影响
    assert await store.cancel_active(session_id) == 2
    got_a = await store.get(a)
    got_b = await store.get(b)
    got_c = await store.get(c)
    assert got_a is not None and got_a.status == "canceled"
    assert got_b is not None and got_b.status == "completed"
    assert got_c is not None and got_c.status == "canceled"


# ── checkpoint 幂等重试（T10 P1-14：写 → 崩溃模拟 → 重试回滚断言）──────────────


async def test_checkpoint_retry_rolls_back_file_changes(
    seeded_store: SessionStore, tmp_path
) -> None:
    from delta_agent_core.changes.store import FileChangeStore

    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    changes = FileChangeStore(seeded_store.conn)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    nid = await store.create(node(session_id, "写文件节点"))

    # 第一次领取（attempt=1）：执行前记录 checkpoint 水位（0，无历史变更）
    first = await store.claim(session_id, "w1", changes=changes)
    assert first is not None and first.id == nid
    watermark = await changes.last_change_id(session_id)
    await store.set_checkpoint(nid, watermark)
    assert watermark == 0

    # 模拟执行半途：写文件 + 落快照（before=None → 写前不存在）
    target = work_dir / "half.txt"
    target.write_text("半途写入", encoding="utf-8")
    await changes.record_change(
        session_id, "write_file", "half.txt", str(target), before=None, after="半途写入"
    )

    # 崩溃模拟：租约过期
    await seeded_store.conn.execute(
        "UPDATE tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (nid,)
    )
    await seeded_store.conn.commit()

    # 重试领取（attempt>1）：checkpoint 水位之后的变更被回滚
    retry = await store.claim(session_id, "w2", changes=changes, project_root=str(work_dir))
    assert retry is not None and retry.id == nid
    assert retry.attempts >= 2
    assert not target.exists()  # before=None → 回滚为文件不存在
    records = await changes.list_changes(session_id)
    assert records and records[0].rolled_back is True


async def test_checkpoint_retry_skips_when_no_checkpoint(seeded_store: SessionStore) -> None:
    """无 checkpoint 水位的孤儿重试不回滚（无法界定边界）。"""
    from delta_agent_core.changes.store import FileChangeStore

    _, session_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = PlanTaskStore(seeded_store.conn)
    changes = FileChangeStore(seeded_store.conn)
    nid = await store.create(node(session_id))
    await store.claim(session_id, "w1")
    await changes.record_change(
        session_id, "write_file", "a.txt", "/tmp/a.txt", before=None, after="x"
    )
    await seeded_store.conn.execute(
        "UPDATE tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (nid,)
    )
    await seeded_store.conn.commit()
    retry = await store.claim(session_id, "w2", changes=changes)
    assert retry is not None
    records = await changes.list_changes(session_id)
    assert records[0].rolled_back is False  # 未设置 checkpoint → 不回滚


async def test_lease_constants_aligned() -> None:
    """租约/心跳常量对齐 TS：60s / 15s（T10 P1-14）。"""
    from delta_agent_core.session.tasks import HEARTBEAT_INTERVAL, LEASE_SECONDS

    assert LEASE_SECONDS == 60
    assert HEARTBEAT_INTERVAL == 15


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
