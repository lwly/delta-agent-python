"""task_output：查询会话内后台命令输出（T10，P1-15，第 16 个内置工具，safe 只读）。

本模块的「后台任务」指的是 BackgroundTaskManager 的内存态 ``bg_*`` 句柄
（F-54），不是 worker_tasks 委派任务（P1-16，经 task_status 查询）。
"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok

#: 单次 Observation 输出上限（对齐 run_command 前台 stdout 口径）
MAX_OBSERVATION = 10_000


class TaskOutputTool(AgentTool):
    name = "task_output"
    description = (
        "查询后台命令（run_in_background 启动的 bg_* 任务）的状态与尾部输出。只读工具。"
    )
    schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "后台任务句柄（bg_*）"},
            "limit": {
                "type": "number",
                "description": "返回输出尾部的最大字符数（默认 10000）",
            },
        },
        "required": ["task_id"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        task_id = str(args.get("task_id", "")).strip()
        if not task_id:
            return fail("task_id is required")
        from ...session.background import get_background_manager

        manager = ctx.background or get_background_manager()
        task = manager.get(task_id)
        if task is None:
            known = [t.id for t in manager.list_for_session(ctx.session_id)]
            hint = f"（本会话已知任务: {', '.join(known)}）" if known else ""
            return fail(f"后台任务不存在: {task_id}{hint}")
        limit = min(max(int(args.get("limit") or MAX_OBSERVATION), 1), MAX_OBSERVATION)
        output = task.tail(limit)
        lines = [
            f"task_id: {task.id}",
            f"status: {task.status}",
        ]
        if task.description:
            lines.append(f"description: {task.description}")
        lines.append(f"command: {task.command}")
        if task.status == "running":
            lines.append("（仍在运行；稍后可再次查询）")
        else:
            lines.append(f"exit_code: {task.exit_code}")
            lines.append(f"finished_at: {task.finished_at}")
        lines.append("")
        lines.append(output if output else "（暂无输出）")
        return ok("\n".join(lines), meta={"id": task.id, "status": task.status})


__all__ = ["TaskOutputTool"]
