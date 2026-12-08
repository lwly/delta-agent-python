"""RouterDispatcher：pump 循环 + Worker 临时会话执行 + 看门狗三级（T10，P1-16，F-58）。

本模块的「委派」指的是跨会话编排（Router 会话 → worker_tasks → Worker 临时
独立会话 → task_inbox 回送），不是进程内节点池（engine.planning.NodeRunner）。

约定：

- Router = kind='router' 会话：工具收窄 {dispatch_task, task_status}、权限档
  固定 plan（委派者只读工作区，写路径全部经 Worker）；
- Worker = 每任务临时独立会话（worker_session_id 唯一句柄，终态封存
  status='sealed'，不再接受 send）；执行器与 sessions.model 同值；
- 并发上限 ``maxConcurrentWorkers=3``（store.claim 守卫）；
- 看门狗三级：L1 提醒（经 ``SessionHub.peek_running`` 只读探查——**不复用
  isRunning 以免顺手 reap**，提醒入信箱 batch）；L2 越界立即 kill 不重试
  （abort + failed/watchdog_l2）；L3 只标记（failed→needs_decision + 信箱
  interrupt）不 steer（不代 Router 重规划、不自动重试）；
- ``pump_digest`` 防自激：先把信箱条目标记 delivered_at，再拼接台账 send 进
  Router 会话——send 路径失败/重入都不会造成重复投递死循环；
- 事件模型红线：不新增 AgentEvent 类型（Router/Worker 复用 ReactEngine 事件流）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, cast

from delta_agent_shared import (
    AgentEvent,
    DeltaError,
    Message,
    RunContext,
    ToolCall,
)

from ..changes.store import FileChangeStore
from ..context.budget import BudgetManager
from ..context.compressor import ContextCompressor
from ..engine.base import RunInput
from ..engine.react import ReactEngine
from ..llm.provider import LLMProvider
from ..prompts.assembler import PromptAssembler
from ..server.hub import SessionHub
from ..session.store import SessionStore
from ..tools.base import ToolContext
from ..tools.permissions import PermissionGateway, PermissionPolicy
from ..tools.registry import ToolRegistry
from .ledger import build_router_ledger
from .store import MAX_CONCURRENT_WORKERS, TaskInboxStore, WorkerTaskStore
from .tools import DispatchTaskTool, TaskStatusTool
from .types import WorkerTask

if TYPE_CHECKING:
    from delta_agent_shared import AgentError

logger = logging.getLogger("delta_agent_core.router")

ROUTER_TITLE_PREFIX = "[router] "
WORKER_TITLE_PREFIX = "[worker] "

#: L1/L2 默认阈值（秒；测试可经 WatchdogConfig 覆盖）
L1_REMIND_SECONDS = 600
L2_KILL_SECONDS = 1200

#: Worker 最终汇报截断（回填 result_summary / 台账）
MAX_RESULT_SUMMARY = 2000
#: 单次 pump 的 Router 轮数上限（防 Router 失控空转）
MAX_PUMP_ROUNDS = 10


@dataclass
class WatchdogConfig:
    """看门狗阈值（可注入覆盖，测试用小值）。"""

    l1_seconds: int = L1_REMIND_SECONDS
    l2_seconds: int = L2_KILL_SECONDS
    poll_interval: float = 15.0


@dataclass(frozen=True)
class _Registration:
    """SessionHub 注册条目（鸭子类型满足 SessionRegistration 协议）。"""

    session_id: str
    project_id: str
    mode: str
    model: str


class RouterDispatcher:
    """Router/Worker 委派编排器（host/CLI 各自装配，持有会话库连接）。"""

    def __init__(
        self,
        store: SessionStore,
        provider: LLMProvider,
        *,
        project_root: str = ".",
        default_executor: str = "",
        max_concurrent_workers: int = MAX_CONCURRENT_WORKERS,
        max_turns: int = 30,
        token_budget: int = 200_000,
        cost_budget: float = 5.0,
        watchdog: WatchdogConfig | None = None,
        hub: SessionHub | None = None,
    ) -> None:
        self.store = store
        self.provider = provider
        self.project_root = project_root
        self.default_executor = default_executor
        self.max_concurrent_workers = max(1, max_concurrent_workers)
        self.max_turns = max_turns
        self._token_budget = token_budget
        self._cost_budget = cost_budget
        self.watchdog = watchdog or WatchdogConfig()
        self.hub = hub or SessionHub()
        self.worker_tasks = WorkerTaskStore(store.conn)
        self.inbox = TaskInboxStore(store.conn)
        self._aborts: dict[str, asyncio.Event] = {}
        self._reminded: set[str] = set()

    # ── Router 会话装配 ──────────────────────────────────────────────────────

    async def create_router_session(
        self, project_id: str, goal: str, *, executor: str = ""
    ) -> str:
        """创建 kind='router' 会话并落初始目标消息，返回会话 id。"""
        session = await self.store.create_session(
            project_id,
            title=f"{ROUTER_TITLE_PREFIX}{goal[:60]}",
            kind="router",
            model=executor or self.default_executor,
        )
        await self.store.append_message(
            session.id,
            Message(
                role="user",
                content=(
                    f"委派目标：{goal}\n\n"
                    "你是 Router（委派者）：把目标拆解为可独立执行的子任务，逐个经 "
                    "dispatch_task 委派给 Worker（可用 depends_on 声明依赖），"
                    "全部完成后汇总收口。你不直接读写工作区文件。"
                ),
            ),
        )
        return session.id

    def build_router_registry(self) -> ToolRegistry:
        """Router 工具面：仅 {dispatch_task, task_status}，plan 档双保险。"""
        registry = ToolRegistry(gateway=PermissionGateway(PermissionPolicy(mode="plan")))
        registry.register(DispatchTaskTool(self))
        registry.register(TaskStatusTool(self))
        return registry

    async def enqueue(
        self,
        *,
        project_id: str,
        router_session_id: str,
        goal: str,
        acceptance: str = "",
        executor: str = "",
        permission_mode: str = "default",
        depends_on: list[str] | None = None,
    ) -> str:
        """落一个委派任务 + silent 信箱条目（dispatch_task 工具与 host POST 共用）。"""
        task_id = await self.worker_tasks.create(
            project_id=project_id,
            router_session_id=router_session_id,
            goal=goal,
            acceptance=acceptance,
            executor=executor or self.default_executor,
            permission_mode=permission_mode,
            depends_on=depends_on,
        )
        await self.inbox.publish(
            project_id=project_id,
            router_session_id=router_session_id,
            severity="silent",
            payload={"kind": "task_created", "task_id": task_id, "goal": goal},
        )
        return task_id

    # ── pump 循环 ────────────────────────────────────────────────────────────

    def pump(
        self, router_session_id: str, *, max_rounds: int = MAX_PUMP_ROUNDS
    ) -> AsyncIterator[AgentEvent]:
        return self._pump(router_session_id, max_rounds=max_rounds)

    async def _pump(
        self, router_session_id: str, *, max_rounds: int
    ) -> AsyncIterator[AgentEvent]:
        row = await self.store.get_session(router_session_id)
        if row is None or row.kind != "router":
            raise DeltaError(f"Router 会话不存在: {router_session_id}", code="session_not_found")
        project_id = row.project_id
        self.hub.register(
            _Registration(
                session_id=row.id,
                project_id=project_id,
                mode="react",
                model=row.model,
            )
        )
        try:
            for _round in range(max_rounds):
                # 1. 孤儿回收（只动 worker_tasks）+ 台账/信箱 digest 送 Router
                await self.worker_tasks.recover_orphans(project_id)
                await self.pump_digest(router_session_id)
                # 2. Router 轮：收窄工具 + plan 档；无新委派且无活动任务 → 收口
                dispatched = 0
                async for event in self._run_router_turn(router_session_id, project_id):
                    if (
                        event.type == "tool_call_start"
                        and event.call is not None
                        and event.call.name == "dispatch_task"
                    ):
                        dispatched += 1
                    yield event
                tasks = await self.worker_tasks.list_for_router(router_session_id)
                if dispatched == 0 and not any(
                    t.status in ("queued", "running") for t in tasks
                ):
                    return
                # 3. 执行 Worker 至本轮全部终态（含看门狗轮询）
                async for event in self._drain_workers(router_session_id, project_id):
                    yield event
            yield AgentEvent(
                type="error",
                error=_agent_error(f"pump 轮数上限 {max_rounds} 已用尽，剩余任务保持现状"),
            )
        finally:
            self.hub.finish(router_session_id)

    # ── Router 轮 ────────────────────────────────────────────────────────────

    async def _run_router_turn(
        self, router_session_id: str, project_id: str
    ) -> AsyncIterator[AgentEvent]:
        """跑一轮 Router 引擎（收窄工具 + plan 档），assistant/tool 消息落库。"""
        registry = self.build_router_registry()
        row = await self.store.get_session(router_session_id)
        engine = ReactEngine(
            provider=self.provider,
            registry=registry,
            assembler=PromptAssembler(),
            budget=BudgetManager(token_budget=self._token_budget, cost_budget=self._cost_budget),
            compressor=ContextCompressor(),
            max_turns=3,
            model=row.model if row is not None else "",
        )
        history = await self.store.list_messages(router_session_id)
        tool_ctx = ToolContext(
            session_id=router_session_id,
            project_id=project_id,
            project_root=self.project_root,
            changes=FileChangeStore(self.store.conn),
        )
        ctx = RunContext(
            session_id=router_session_id,
            project_id=project_id,
            mode="react",
            max_turns=3,
        )
        pending_text = ""
        pending_calls: list[ToolCall] = []

        async def flush_assistant() -> None:
            nonlocal pending_text, pending_calls
            if pending_text or pending_calls:
                await self.store.append_message(
                    router_session_id,
                    Message(
                        role="assistant",
                        content=pending_text,
                        tool_calls=pending_calls or None,
                    ),
                )
            pending_text = ""
            pending_calls = []

        try:
            async for event in engine.run(
                RunInput(text="", history=history, tool_ctx=tool_ctx), ctx
            ):
                if event.type == "text_delta" and event.text:
                    pending_text += event.text
                elif event.type == "tool_call_start" and event.call is not None:
                    pending_calls.append(event.call)
                elif event.type == "tool_result" and event.result is not None:
                    # assistant(tool_calls) → tool 序列落库，resume 重放保持配对
                    await flush_assistant()
                    await self.store.append_message(
                        router_session_id,
                        Message(
                            role="tool",
                            content=event.result.output,
                            tool_call_id=event.result.call_id,
                        ),
                    )
                elif event.type == "usage_summary" and event.usage is not None:
                    await self.store.append_usage(
                        router_session_id, event.turn or 0, event.usage
                    )
                self.hub.publish(router_session_id, event)
                yield event
            await flush_assistant()
        finally:
            await flush_assistant()

    # ── Worker 执行 ──────────────────────────────────────────────────────────

    async def _drain_workers(
        self, router_session_id: str, project_id: str
    ) -> AsyncIterator[AgentEvent]:
        """认领并执行委派任务至本轮无可推进（并发上限 + 依赖门控 + 看门狗）。"""
        queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        running: dict[str, asyncio.Task[None]] = {}  # task_id → worker 协程

        async def claim_loop() -> None:
            while True:
                task = await self.worker_tasks.claim(
                    project_id,
                    router_session_id,
                    max_concurrent=self.max_concurrent_workers,
                )
                if task is not None:
                    worker = asyncio.ensure_future(self._execute_worker(task, queue))
                    running[task.id] = worker
                    def on_worker_done(
                        fut: asyncio.Task[None], key: str = task.id
                    ) -> None:
                        running.pop(key, None)

                    worker.add_done_callback(on_worker_done)
                    continue
                tasks = await self.worker_tasks.list_for_router(router_session_id)
                if not any(t.status == "queued" for t in tasks) and not running:
                    await queue.put(None)
                    return
                if any(t.status in ("queued", "running") for t in tasks) and not running:
                    # queued 依赖未满足且无 running（死局，如依赖失败待裁决）
                    await queue.put(None)
                    return
                await asyncio.sleep(0.05)

        claimer = asyncio.ensure_future(claim_loop())
        watchdog = asyncio.ensure_future(self._watchdog_loop(router_session_id, project_id, queue))
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            claimer.cancel()
            watchdog.cancel()
            with suppress(asyncio.CancelledError):
                await claimer
            with suppress(asyncio.CancelledError):
                await watchdog
            for worker in running.values():
                worker.cancel()
            for worker in running.values():
                with suppress(asyncio.CancelledError):
                    await worker

    async def _execute_worker(
        self, task: WorkerTask, queue: asyncio.Queue[AgentEvent | None]
    ) -> None:
        """Worker 临时独立会话执行：ReactEngine 全量工具面 + 独立预算。"""
        row = await self.store.create_session(
            task.project_id,
            title=f"{WORKER_TITLE_PREFIX}{task.goal[:50]}",
            kind="headless",
            model=task.executor,
        )
        await self.worker_tasks.attach_worker(task.id, row.id)
        changes = FileChangeStore(self.store.conn)
        abort = asyncio.Event()
        self._aborts[row.id] = abort
        registry = ToolRegistry(
            gateway=PermissionGateway(
                PermissionPolicy(
                    mode=cast(Literal["plan", "default", "yolo"], task.permission_mode)
                )
            )
        )
        registry.register_builtins()
        engine = ReactEngine(
            provider=self.provider,
            registry=registry,
            assembler=PromptAssembler(),
            budget=BudgetManager(token_budget=self._token_budget, cost_budget=self._cost_budget),
            compressor=ContextCompressor(),
            max_turns=self.max_turns,
            model=task.executor,
        )
        tool_ctx = ToolContext(
            session_id=row.id,
            project_id=task.project_id,
            project_root=self.project_root,
            changes=changes,
            abort=abort,
        )
        ctx = RunContext(
            session_id=row.id,
            project_id=task.project_id,
            mode="react",
            max_turns=self.max_turns,
        )
        text_parts: list[str] = []
        failure_kind: str | None = None
        error_message = ""
        try:
            async for event in engine.run(
                RunInput(text=self._worker_prompt(task), tool_ctx=tool_ctx), ctx
            ):
                if event.type == "text_delta" and event.text:
                    text_parts.append(event.text)
                elif event.type == "error" and event.error is not None:
                    failure_kind = "provider_error"
                    error_message = event.error.message
                elif event.type == "budget_warning":
                    pass
                queue.put_nowait(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — Worker 异常按 failed 收口，不拖垮 pump
            failure_kind = "unknown"
            error_message = str(exc)
        finally:
            self._aborts.pop(row.id, None)

        summary = "".join(text_parts)[:MAX_RESULT_SUMMARY] or error_message
        artifacts = [c.path for c in await changes.pending_changes(row.id)]
        try:
            if failure_kind is not None:
                await self._finish_failed(task, row.id, failure_kind, summary)
            else:
                await self.worker_tasks.transition(
                    task.id, "completed", result_summary=summary, artifacts=artifacts
                )
                await self.inbox.publish(
                    project_id=task.project_id,
                    router_session_id=task.router_session_id,
                    severity="batch",
                    payload={"kind": "task_completed", "task_id": task.id, "summary": summary},
                )
                # 终态封存：Worker 会话不再接受 send
                await self.store.touch_session(row.id, status="sealed")
        except Exception as exc:  # noqa: BLE001 — 终态迁移竞争（如看门狗 L2 已落 failed）按已收口处理
            logger.warning("worker 收口竞争 task=%s: %s", task.id, exc)

    def _worker_prompt(self, task: WorkerTask) -> str:
        lines = [f"任务目标：{task.goal}"]
        if task.acceptance:
            lines.append(f"验收标准：{task.acceptance}")
        lines.append("完成后输出结果摘要（不要复述过程）。")
        return "\n".join(lines)

    async def _finish_failed(
        self, task: WorkerTask, worker_session_id: str, failure_kind: str, summary: str
    ) -> None:
        """L3：只标记不 steer——failed 落 needs_decision + interrupt 信箱，
        不自动重试、不代 Router 重规划。"""
        await self.worker_tasks.transition(
            task.id, "needs_decision", result_summary=summary, failure_kind=failure_kind
        )
        await self.inbox.publish(
            project_id=task.project_id,
            router_session_id=task.router_session_id,
            severity="interrupt",
            payload={
                "kind": "task_failed",
                "task_id": task.id,
                "failure_kind": failure_kind,
                "summary": summary,
            },
        )
        # 终态封存
        await self.store.touch_session(worker_session_id, status="sealed")

    # ── 看门狗三级 ───────────────────────────────────────────────────────────

    async def _watchdog_loop(
        self,
        router_session_id: str,
        project_id: str,
        queue: asyncio.Queue[AgentEvent | None],
    ) -> None:
        while True:
            await asyncio.sleep(self.watchdog.poll_interval)
            tasks = await self.worker_tasks.list_for_router(router_session_id)
            for task in tasks:
                if task.status != "running" or task.started_at is None:
                    continue
                elapsed = (
                    datetime.now(UTC)
                    - datetime.fromisoformat(task.started_at)
                ).total_seconds()
                if elapsed >= self.watchdog.l2_seconds:
                    # L2：越界立即 kill 不重试（abort Worker 会话 + failed/watchdog_l2）
                    if task.worker_session_id:
                        abort = self._aborts.get(task.worker_session_id)
                        if abort is not None:
                            abort.set()
                    await self.worker_tasks.transition(
                        task.id, "failed", failure_kind="watchdog_l2"
                    )
                    await self.inbox.publish(
                        project_id=project_id,
                        router_session_id=router_session_id,
                        severity="interrupt",
                        payload={
                            "kind": "watchdog_l2",
                            "task_id": task.id,
                            "elapsed": int(elapsed),
                        },
                    )
                elif elapsed >= self.watchdog.l1_seconds and task.id not in self._reminded:
                    # L1：提醒（经 peek_running 只读探查，不复用 isRunning 语义）
                    self._reminded.add(task.id)
                    alive = (
                        self.hub.peek_running(task.worker_session_id)
                        if task.worker_session_id
                        else False
                    )
                    await self.inbox.publish(
                        project_id=project_id,
                        router_session_id=router_session_id,
                        severity="batch",
                        payload={
                            "kind": "watchdog_l1",
                            "task_id": task.id,
                            "elapsed": int(elapsed),
                            "worker_alive": alive,
                        },
                    )

    # ── pump_digest（防自激）────────────────────────────────────────────────────

    async def pump_digest(self, router_session_id: str) -> str:
        """把未送达信箱条目 digest 进 Router 会话（先标记 delivered_at 后 send）。

        防自激：标记在前，send 路径失败或 pump 重入都不会重复投递。
        """
        items = await self.inbox.undelivered(router_session_id)
        if not items:
            return ""
        await self.inbox.mark_delivered([i.id for i in items])
        tasks = await self.worker_tasks.list_for_router(router_session_id)
        ledger = build_router_ledger(tasks, items)
        interrupt_count = sum(1 for i in items if i.is_interrupt)
        text = (
            f"[系统] 信箱更新（{len(items)} 条，其中 interrupt {interrupt_count} 条）：\n{ledger}"
        )
        await self.store.append_message(router_session_id, Message(role="user", content=text))
        return text


def _agent_error(message: str) -> AgentError:
    from delta_agent_shared import AgentError

    return AgentError(message=message, retriable=False)


__all__ = [
    "L1_REMIND_SECONDS",
    "L2_KILL_SECONDS",
    "MAX_PUMP_ROUNDS",
    "ROUTER_TITLE_PREFIX",
    "WatchdogConfig",
    "RouterDispatcher",
]
