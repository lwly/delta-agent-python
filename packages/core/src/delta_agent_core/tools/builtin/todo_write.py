"""todo_write：维护当前任务的共享待办清单（每次传入完整列表）。"""

from __future__ import annotations

from typing import Any, Literal

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, TodoItem, ToolContext, fail, ok


class TodoWriteTool(AgentTool):
    name = "todo_write"
    description = "维护当前任务的待办清单。每次传入完整列表；状态：pending/in_progress/done。"
    schema = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {"type": "string", "enum": ["pending", "in_progress", "done"]},
                    },
                    "required": ["content", "status"],
                },
            },
        },
        "required": ["todos"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        todos = args.get("todos")
        if not isinstance(todos, list):
            return fail("todos must be an array")
        # 先在局部组装、全部校验通过后再替换共享列表（失败不污染既有状态）
        staged: list[TodoItem] = []
        for item in todos:
            if not isinstance(item, dict):
                return fail("todos items must be objects with content/status")
            raw_status = str(item.get("status", ""))
            status: Literal["pending", "in_progress", "done"]
            if raw_status == "done":
                status = "done"
            elif raw_status == "in_progress":
                status = "in_progress"
            else:
                status = "pending"
            staged.append(TodoItem(content=str(item.get("content", "")), status=status))
        ctx.todos[:] = staged
        lines = [
            f"- [{'x' if t.status == 'done' else ' '}] ({t.status}) {t.content}" for t in ctx.todos
        ]
        return ok("\n".join(lines))
