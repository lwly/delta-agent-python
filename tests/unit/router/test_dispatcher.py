"""RouterDispatcher 单测（T10 验收 3：认领/并发上限/台账/看门狗三级/pump 防抖 + pump 全链）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from delta_agent_core.router.dispatcher import RouterDispatcher, WatchdogConfig
from delta_agent_core.router.preflight import ensure_pump_startable, preflight_pump
from delta_agent_core.router.store import WorkerTaskStore
from delta_agent_core.router.tools import DispatchTaskTool, TaskStatusTool
from delta_agent_core.tools.base import ToolContext
from delta_agent_shared import StreamEvent
from delta_agent_shared.errors import DeltaError

from .conftest import *  # noqa: F401,F403 — 复用 seeded_store 夹具


class MockProvider:
    """脚本化 Mock LLM（与 tests/unit/engine/conftest 同构的进程内桩）。"""

    provider_id = "mock"

    def __init__(self, scenes: list[list[StreamEvent]] | None = None) -> None:
        self.scenes = scenes or []
        self.calls = 0

    async def chat(self, req):
        self.calls += 1
        scene = self.scenes.pop(0) if self.scenes else [
            StreamEvent(type="text_delta", text="（无剧情默认回复）"),
            StreamEvent(type="done"),
        ]
        for ev in scene:
            yield ev

    async def list_models(self):
        return []

    def estimate_tokens(self, messages):
        return sum(len(m.content) for m in messages)


def make_dispatcher(seeded_store, scenes=None, **over) -> RouterDispatcher:
    project_id, _router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    provider = MockProvider(scenes)
    defaults = dict(project_root=".", default_executor="mock-model")
    defaults.update(over)
    return RouterDispatcher(seeded_store, provider, **defaults)


async def _expire_lease(seeded_store, task_id: str, seconds_ago: int = 3600) -> None:
    past = (datetime.now(UTC) - timedelta(seconds=seconds_ago)).isoformat()
    await seeded_store.conn.execute(
        "UPDATE worker_tasks SET lease_expires_at = ? WHERE id = ?", (past, task_id)
    )
    await seeded_store.conn.commit()


async def _backdate_start(seeded_store, task_id: str, seconds_ago: float) -> None:
    past = (datetime.now(UTC) - timedelta(seconds=seconds_ago)).isoformat()
    await seeded_store.conn.execute(
        "UPDATE worker_tasks SET started_at = ? WHERE id = ?", (past, task_id)
    )
    await seeded_store.conn.commit()


# ── 看门狗三级 ────────────────────────────────────────────────────────────────


async def test_watchdog_l1_reminder_uses_peek_running(seeded_store) -> None:
    """L1 提醒：经 hub.peek_running 只读探查（不 reap），提醒入 batch 信箱。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(
        seeded_store, watchdog=WatchdogConfig(l1_seconds=1, l2_seconds=30, poll_interval=0.05)
    )
    tid = await dispatcher.enqueue(
        project_id=project_id, router_session_id=router_id, goal="长任务"
    )
    store = WorkerTaskStore(seeded_store.conn)
    await store.claim(project_id, router_id, worker_session_id="ws-l1")
    await _backdate_start(seeded_store, tid, seconds_ago=5)
    # 注册 worker 会话在运行（peek_running → True）
    from types import SimpleNamespace

    dispatcher.hub.register(
        SimpleNamespace(session_id="ws-l1", project_id=project_id, mode="react", model="mock")
    )
    watchdog = asyncio.ensure_future(
        dispatcher._watchdog_loop(router_id, project_id, asyncio.Queue())
    )
    await asyncio.sleep(0.3)
    watchdog.cancel()
    items = await dispatcher.inbox.list_for_router(router_id)
    l1 = [i for i in items if i.payload.get("kind") == "watchdog_l1"]
    assert len(l1) == 1
    assert l1[0].severity == "batch"
    assert l1[0].payload["worker_alive"] is True
    assert l1[0].payload["task_id"] == tid
    task = await store.get(tid)
    assert task is not None and task.status == "running"  # L1 不改状态


async def test_watchdog_l2_kill_no_retry(seeded_store) -> None:
    """L2 越界：立即 abort + failed/watchdog_l2，不重试不重排。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(
        seeded_store, watchdog=WatchdogConfig(l1_seconds=1, l2_seconds=2, poll_interval=0.05)
    )
    tid = await dispatcher.enqueue(
        project_id=project_id, router_session_id=router_id, goal="失控任务"
    )
    store = WorkerTaskStore(seeded_store.conn)
    await store.claim(project_id, router_id, worker_session_id="ws-l2")
    await _backdate_start(seeded_store, tid, seconds_ago=10)
    abort = asyncio.Event()
    dispatcher._aborts["ws-l2"] = abort
    watchdog = asyncio.ensure_future(
        dispatcher._watchdog_loop(router_id, project_id, asyncio.Queue())
    )
    await asyncio.sleep(0.3)
    watchdog.cancel()
    assert abort.is_set()  # Worker 会话 abort 已传播
    task = await store.get(tid)
    assert task is not None
    assert task.status == "failed" and task.failure_kind == "watchdog_l2"
    items = await dispatcher.inbox.list_for_router(router_id)
    l2 = [i for i in items if i.payload.get("kind") == "watchdog_l2"]
    assert len(l2) == 1 and l2[0].severity == "interrupt"


async def test_watchdog_l3_marks_not_steers(seeded_store) -> None:
    """L3 只标记不 steer：失败落 needs_decision + interrupt 信箱，无自动重试。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(seeded_store)
    tid = await dispatcher.enqueue(
        project_id=project_id, router_session_id=router_id, goal="失败任务"
    )
    store = WorkerTaskStore(seeded_store.conn)
    await store.claim(project_id, router_id, worker_session_id="ws-l3")
    await dispatcher._finish_failed(await _task(store, tid), "ws-l3", "provider_error", "boom")
    task = await store.get(tid)
    assert task is not None
    assert task.status == "needs_decision" and task.failure_kind == "provider_error"
    items = await dispatcher.inbox.list_for_router(router_id)
    failures = [i for i in items if i.payload.get("kind") == "task_failed"]
    assert len(failures) == 1 and failures[0].severity == "interrupt"
    # L3 不 steer：无重排（attempt 不变，状态待裁决）
    assert task.attempt == 1


async def _task(store: WorkerTaskStore, tid: str):
    t = await store.get(tid)
    assert t is not None
    return t


# ── pump_digest 防自激 ───────────────────────────────────────────────────────


async def test_pump_digest_marks_before_send_no_resend(seeded_store) -> None:
    """pump 防抖：先标记 delivered_at 后 send；重入不重复投递。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(seeded_store)
    await dispatcher.enqueue(project_id=project_id, router_session_id=router_id, goal="任务 A")
    await dispatcher.inbox.publish(
        project_id=project_id, router_session_id=router_id,
        severity="interrupt", payload={"kind": "task_failed", "task_id": "x"},
    )
    before = len(await seeded_store.list_messages(router_id))
    digest = await dispatcher.pump_digest(router_id)
    assert digest != ""
    messages = await seeded_store.list_messages(router_id)
    assert len(messages) == before + 1  # 恰好一次投递
    assert messages[-1].role == "user"
    # 重入：已全部标记 → 空 digest，无新消息（防自激）
    digest2 = await dispatcher.pump_digest(router_id)
    assert digest2 == ""
    messages2 = await seeded_store.list_messages(router_id)
    assert len(messages2) == before + 1


# ── Router 工具（收窄面）───────────────────────────────────────────────────────


async def test_dispatch_task_tool_creates_worker_task(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(seeded_store)
    tool = DispatchTaskTool(dispatcher)
    ctx = ToolContext(session_id=router_id, project_id=project_id, project_root=".")
    result = await tool.execute(
        {"goal": "写模块 A", "acceptance": "测试通过", "depends_on": []}, ctx
    )
    assert result.ok is True
    task_id = (result.meta or {}).get("task_id", "")
    task = await dispatcher.worker_tasks.get(task_id)
    assert task is not None
    assert task.goal == "写模块 A" and task.executor == "mock-model"  # 缺省 executor
    # 空 goal 拒绝
    bad = await tool.execute({"goal": ""}, ctx)
    assert bad.ok is False


async def test_task_status_tool(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    dispatcher = make_dispatcher(seeded_store)
    tid = await dispatcher.enqueue(
        project_id=project_id, router_session_id=router_id, goal="查询任务"
    )
    tool = TaskStatusTool(dispatcher)
    ctx = ToolContext(session_id=router_id, project_id=project_id, project_root=".")
    single = await tool.execute({"task_id": tid[:8]}, ctx)
    assert single.ok is True and "查询任务" in single.output
    digest = await tool.execute({}, ctx)
    assert digest.ok is True and "查询任务" in digest.output
    miss = await tool.execute({"task_id": "nope"}, ctx)
    assert miss.ok is False


# ── preflight ────────────────────────────────────────────────────────────────


async def test_preflight_blocks_missing_executor(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    provider = MockProvider()
    blockers = await preflight_pump(seeded_store, provider, router_id)  # 无 executor
    assert any("执行器" in b for b in blockers)
    ok_blockers = await preflight_pump(seeded_store, provider, router_id, executor="mock")
    assert ok_blockers == []
    with pytest.raises(DeltaError, match="前置检查未通过"):
        await ensure_pump_startable(seeded_store, provider, router_id)


# ── pump 全链（Router 委派 → Worker 执行 → 台账回送 → 收口）────────────────────


async def test_pump_full_chain_dispatch_and_complete(seeded_store) -> None:
    """Router 轮 dispatch_task → Worker 临时会话执行完成 → digest 回送 → 收口。"""
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    scenes = [
        # Router 轮 1：委派一个任务
        [
            StreamEvent(type="tool_call_delta", index=0, id="c1", name="dispatch_task",
                        args_delta='{"goal": "输出 hello 报告", "acceptance": "有文本"}'),
            StreamEvent(type="tool_call_done", index=0, id="c1", name="dispatch_task"),
            StreamEvent(type="usage", input_tokens=10, output_tokens=5),
            StreamEvent(type="done"),
        ],
        # Router 轮 2：收口文本
        [
            StreamEvent(type="text_delta", text="已全部完成。"),
            StreamEvent(type="usage", input_tokens=10, output_tokens=5),
            StreamEvent(type="done"),
        ],
        # Worker 轮：输出结果文本
        [
            StreamEvent(type="text_delta", text="hello 报告已生成"),
            StreamEvent(type="usage", input_tokens=10, output_tokens=5),
            StreamEvent(type="done"),
        ],
    ]
    dispatcher = make_dispatcher(seeded_store, scenes=scenes)
    events = [e async for e in dispatcher.pump(router_id)]
    types = [e.type for e in events]
    assert "tool_result" in types  # dispatch_task 执行
    assert types[-1] == "done"

    tasks = await dispatcher.worker_tasks.list_for_router(router_id)
    assert len(tasks) == 1
    task = tasks[0]
    assert task.status == "completed"
    assert "hello 报告" in (task.result_summary or "")
    assert task.attempt == 1 and task.worker_session_id is not None
    # Worker 临时会话：终态封存
    worker_row = await seeded_store.get_session(task.worker_session_id)
    assert worker_row is not None and worker_row.status == "sealed"
    assert worker_row.kind == "headless" and worker_row.model == "mock-model"
    # 信箱：silent（创建）+ batch（完成），pump 后全部已送达
    items = await dispatcher.inbox.list_for_router(router_id)
    assert {i.severity for i in items} == {"silent", "batch"}
    assert all(i.delivered_at is not None for i in items)
    # Router 会话收到 digest（信箱更新 user 消息）
    messages = await seeded_store.list_messages(router_id)
    assert any("信箱更新" in m.content for m in messages)


async def test_pump_rejects_non_router_session(seeded_store) -> None:
    project_id, router_id = seeded_store.fixture_ids  # type: ignore[attr-defined]
    other = await seeded_store.create_session(project_id, title="普通会话")
    dispatcher = make_dispatcher(seeded_store)
    with pytest.raises(DeltaError, match="Router 会话不存在"):
        async for _ in dispatcher.pump(other.id):
            pass
