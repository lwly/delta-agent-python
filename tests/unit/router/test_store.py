"""WorkerTaskStore / TaskInboxStore 单测（T10 验收 3：认领原子性、并发上限 3、七态状态机）。"""

from __future__ import annotations

import pytest

from delta_agent_core.router.store import (
    MAX_CONCURRENT_WORKERS,
    TaskInboxStore,
    WorkerTaskStore,
)
from delta_agent_shared import StorageError


def make_kwargs(project_id: str, router_session_id: str, **over):
    kwargs = dict(
        project_id=project_id, router_session_id=router_session_id, goal=f"goal-{len(over)}"
    )
    kwargs.update(over)
    return kwargs


async def test_create_and_get(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    tid = await store.create(
        project_id=project_id, router_session_id=router_id, goal="实现功能 X",
        acceptance="测试通过", executor="gpt-x", permission_mode="default",
    )
    task = await store.get(tid)
    assert task is not None
    assert (task.goal, task.acceptance, task.executor, task.permission_mode) == (
        "实现功能 X", "测试通过", "gpt-x", "default"
    )
    assert task.status == "queued" and task.attempt == 0
    assert task.depends_on == [] and task.artifacts == []


async def test_claim_atomicity_and_concurrency_cap(seeded_store) -> None:
    """认领原子性 + 并发上限 3：第 4 个任务在满载时不可领。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    assert MAX_CONCURRENT_WORKERS == 3
    ids = [await store.create(**make_kwargs(project_id, router_id, goal=f"g{i}")) for i in range(4)]
    claimed = []
    for i in range(3):
        task = await store.claim(project_id, router_id, worker_session_id=f"ws{i}")
        assert task is not None
        claimed.append(task.id)
    assert claimed == ids[:3]
    # 满 3 running：第 4 个不可领
    assert await store.claim(project_id, router_id, worker_session_id="ws3") is None
    task3 = await store.get(ids[3])
    assert task3 is not None and task3.status == "queued" and task3.attempt == 0
    # 释放一个后可领
    await store.transition(ids[0], "completed", result_summary="done")
    fourth = await store.claim(project_id, router_id, worker_session_id="ws3")
    assert fourth is not None and fourth.id == ids[3]
    assert fourth.attempt == 1 and fourth.worker_session_id == "ws3"
    assert fourth.started_at is not None and fourth.lease_expires_at is not None


async def test_claim_respects_dependencies(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    a = await store.create(**make_kwargs(project_id, router_id, goal="a"))
    b = await store.create(
        **make_kwargs(project_id, router_id, goal="b", depends_on=[a])
    )
    first = await store.claim(project_id, router_id)
    assert first is not None and first.id == a
    # 前序未完成：b 不可领
    assert await store.claim(project_id, router_id) is None
    await store.transition(a, "completed", result_summary="a-done")
    second = await store.claim(project_id, router_id)
    assert second is not None and second.id == b


async def test_state_machine_transitions_and_illegal(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    tid = await store.create(**make_kwargs(project_id, router_id, goal="x"))
    task = await store.transition(tid, "running")
    assert task.status == "running"
    task = await store.transition(tid, "needs_decision", failure_kind="permission_denied")
    assert (task.status, task.failure_kind) == ("needs_decision", "permission_denied")
    task = await store.transition(tid, "queued")  # 决策后重排
    assert task.status == "queued" and task.worker_session_id is None
    task = await store.transition(tid, "running")
    task = await store.transition(
        tid, "completed", result_summary="ok", artifacts=["a.txt"]
    )
    assert (task.status, task.result_summary, task.artifacts, task.failure_kind) == (
        "completed", "ok", ["a.txt"], None
    )
    # 终态不可迁出
    with pytest.raises(StorageError, match="非法委派任务状态迁移"):
        await store.transition(tid, "running")
    # 七态覆盖：interrupted / canceled / failed
    tid2 = await store.create(**make_kwargs(project_id, router_id, goal="y"))
    await store.transition(tid2, "running")
    await store.transition(tid2, "interrupted")
    await store.transition(tid2, "queued")
    await store.transition(tid2, "running")
    await store.transition(tid2, "failed", failure_kind="timeout")
    await store.transition(tid2, "canceled")
    # 不存在的任务
    with pytest.raises(StorageError, match="委派任务不存在"):
        await store.transition("missing", "running")


async def test_recover_orphans(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    tid = await store.create(**make_kwargs(project_id, router_id, goal="orphan"))
    await store.claim(project_id, router_id, worker_session_id="ws1")
    await seeded_store.conn.execute(
        "UPDATE worker_tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
        (tid,),
    )
    await seeded_store.conn.commit()
    assert await store.recover_orphans(project_id) == 1
    task = await store.get(tid)
    assert task is not None
    assert task.status == "queued" and task.worker_session_id is None
    assert task.attempt == 1  # 孤儿回收 attempt+1


async def test_heartbeat_and_apply_decision(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = WorkerTaskStore(seeded_store.conn)
    tid = await store.create(**make_kwargs(project_id, router_id, goal="hb"))
    await store.claim(project_id, router_id, worker_session_id="ws1")
    assert await store.heartbeat(tid, "ws2") is False  # 非归属
    assert await store.heartbeat(tid, "ws1") is True
    # 决策：retry → queued
    await store.transition(tid, "failed", failure_kind="provider_error")
    task = await store.apply_decision(tid, {"action": "retry", "note": "重试一次"})
    assert task.status == "queued" and task.decision == {"action": "retry", "note": "重试一次"}
    # 决策：cancel
    await store.transition(tid, "running")
    task = await store.apply_decision(tid, {"action": "cancel"})
    assert task.status == "canceled"


async def test_inbox_publish_deliver_and_pump_debounce(seeded_store) -> None:
    """信箱：publish → undelivered → mark_delivered；重复标记为空（pump 防自激基础）。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    store = TaskInboxStore(seeded_store.conn)
    i1 = await store.publish(
        project_id=project_id, router_session_id=router_id,
        severity="batch", payload={"kind": "task_completed", "task_id": "t1"},
    )
    i2 = await store.publish(
        project_id=project_id, router_session_id=router_id,
        severity="interrupt", payload={"kind": "task_failed", "task_id": "t2"},
    )
    pending = await store.undelivered(router_id)
    assert [i.id for i in pending] == [i1, i2]
    assert pending[1].is_interrupt is True
    # 先标记 → 后 send（pump_digest 顺序约束）
    assert await store.mark_delivered([i1, i2]) == 2
    assert await store.undelivered(router_id) == []
    # 重复标记为 0（防自激：不重复投递）
    assert await store.mark_delivered([i1, i2]) == 0
    # 历史（含已送达）
    all_items = await store.list_for_router(router_id, include_delivered=True)
    assert len(all_items) == 2 and all(i.delivered_at is not None for i in all_items)
    # 非法 severity
    with pytest.raises(StorageError, match="非法信箱 severity"):
        await store.publish(
            project_id=project_id, router_session_id=router_id,
            severity="loud", payload={},  # type: ignore[arg-type]
        )


async def test_running_count_and_orphan_scan_isolated_from_tasks_table(seeded_store) -> None:
    """红线：worker_tasks 孤儿回收不触碰 tasks 表（两表禁止合并）。"""
    from delta_agent_core.session.tasks import PlanNode, PlanTaskStore

    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    worker_store = WorkerTaskStore(seeded_store.conn)
    wid = await worker_store.create(**make_kwargs(project_id, router_id, goal="w"))
    await worker_store.claim(project_id, router_id, worker_session_id="ws1")
    # tasks 表也放一个过期 running 节点
    plan_store = PlanTaskStore(seeded_store.conn)
    nid = await plan_store.create(PlanNode(session_id=router_id, title="plan-node"))
    await seeded_store.conn.execute(
        "UPDATE worker_tasks SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
        (wid,),
    )
    await seeded_store.conn.execute(
        "UPDATE tasks SET status = 'running', lease_expires_at = '2000-01-01T00:00:00+00:00'"
        " WHERE id = ?",
        (nid,),
    )
    await seeded_store.conn.commit()
    assert await worker_store.recover_orphans(project_id) == 1  # 只回收 worker_tasks
    plan_node = await plan_store.get(nid)
    assert plan_node is not None and plan_node.status == "running"  # tasks 表未被触碰
