"""Router 会话工具：dispatch_task / task_status（T10，P1-16，F-58）。

本模块的「Router 工具」指 Router 会话被收窄后仅有的两个内置工具（Router 固定
plan 权限档，工具集 = {dispatch_task, task_status}），不是 Worker 会话的全量
工具面，也不是子代理 task 工具（P1-10）。

两个工具按 ``dispatch_task``→worker_tasks 落库、``task_status``→台账摘要
只读查询工作；能力档均登记为 read（plan 档可放行）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from delta_agent_shared.types import ToolResult

from ..tools.base import AgentTool, ToolContext, fail, ok

if TYPE_CHECKING:
    from .dispatcher import RouterDispatcher


class DispatchTaskTool(AgentTool):
    """dispatch_task：Router 把一个子目标落库为委派任务（worker_tasks 表）。"""

    name = "dispatch_task"
    description = (
        "把一个可独立执行的子目标委派给 Worker（临时独立会话执行）。"
        "返回任务 id；可用 depends_on 声明前置任务（须已在前次委派中创建）。"
    )
    schema = {
        "type": "object",
        "properties": {
            "goal": {"type": "string", "description": "子目标（完整、可独立执行）"},
            "acceptance": {
                "type": "string",
                "description": "验收标准（完成判定口径）",
            },
            "executor": {
                "type": "string",
                "description": "执行器（模型 id，与 sessions.model 同值；缺省用会话模型）",
            },
            "permission_mode": {
                "type": "string",
                "enum": ["plan", "default", "yolo"],
                "description": "Worker 权限档（缺省 default）",
            },
            "depends_on": {
                "type": "array",
                "items": {"type": "string"},
                "description": "前置任务 id 列表（空 = 无依赖）",
            },
        },
        "required": ["goal"],
    }
    danger = "safe"

    def __init__(self, dispatcher: RouterDispatcher) -> None:
        self._dispatcher = dispatcher

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        goal = str(args.get("goal", "")).strip()
        if not goal:
            return fail("goal is required")
        executor = str(args.get("executor", "")).strip() or self._dispatcher.default_executor
        permission_mode = str(args.get("permission_mode", "default") or "default")
        if permission_mode not in ("plan", "default", "yolo"):
            return fail(f"非法 permission_mode: {permission_mode}")
        depends_on = [str(d) for d in args.get("depends_on") or []]
        task_id = await self._dispatcher.enqueue(
            project_id=ctx.project_id,
            router_session_id=ctx.session_id,
            goal=goal,
            acceptance=str(args.get("acceptance", "")),
            executor=executor,
            permission_mode=permission_mode,
            depends_on=depends_on,
        )
        return ok(
            f"委派任务已创建: {task_id}\n目标: {goal}\n"
            "执行结果将经台账送达，无需轮询。",
            meta={"task_id": task_id},
        )


class TaskStatusTool(AgentTool):
    """task_status：查询委派任务状态（单任务详情或台账摘要）。"""

    name = "task_status"
    description = (
        "查询委派任务状态：传 task_id 返回该任务详情；不传返回全部任务的台账摘要。只读工具。"
    )
    schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "委派任务 id（缺省返回台账摘要）"},
        },
        "required": [],
    }
    danger = "safe"

    def __init__(self, dispatcher: RouterDispatcher) -> None:
        self._dispatcher = dispatcher

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        task_id = str(args.get("task_id", "")).strip()
        tasks = await self._dispatcher.worker_tasks.list_for_router(ctx.session_id)
        if task_id:
            task = next((t for t in tasks if t.id.startswith(task_id)), None)
            if task is None:
                return fail(f"委派任务不存在: {task_id}")
            lines = [
                f"id: {task.id}",
                f"status: {task.status}",
                f"goal: {task.goal}",
                f"executor: {task.executor}",
                f"attempt: {task.attempt}",
            ]
            if task.acceptance:
                lines.append(f"acceptance: {task.acceptance}")
            if task.result_summary:
                lines.append(f"result_summary: {task.result_summary}")
            if task.failure_kind:
                lines.append(f"failure_kind: {task.failure_kind}")
            if task.decision is not None:
                lines.append(f"decision: {task.decision}")
            if task.worker_session_id:
                lines.append(f"worker_session_id: {task.worker_session_id}")
            return ok("\n".join(lines), meta={"task_id": task.id, "status": task.status})
        from .ledger import build_router_ledger

        inbox = await self._dispatcher.inbox.undelivered(ctx.session_id)
        return ok(build_router_ledger(tasks, inbox) or "（暂无委派任务）")


__all__ = ["DispatchTaskTool", "TaskStatusTool"]
