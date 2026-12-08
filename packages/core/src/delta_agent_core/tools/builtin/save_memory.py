"""save_memory：写入记忆（T08，P1-02）。

L1 用户级（scope=user）/ L3 项目级（scope=project）经本工具显式写入；
L2 动态记忆走 MemoryStore 去重→配额→淘汰管线（layer 参数）。
"""

from __future__ import annotations

from typing import Any, Literal

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok


class SaveMemoryTool(AgentTool):
    name = "save_memory"
    description = (
        "把一条记忆写入长期记忆。layer=user 为用户级长期事实（跨项目），"
        "layer=project 为项目级记忆，layer=dynamic 为会话动态记忆（配额内自动淘汰）。"
    )
    schema = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "记忆内容（一句话事实/约定）"},
            "keywords": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选关键词，提升召回命中",
            },
            "layer": {
                "type": "string",
                "enum": ["user", "project", "dynamic"],
                "description": "记忆层级，默认 dynamic",
            },
        },
        "required": ["content"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ...memory.l1 import Layer1Memory
        from ...memory.l2 import Layer2Memory
        from ...memory.l3 import Layer3Memory

        if ctx.memory is None:
            return fail("记忆存储未接入当前会话")
        content = str(args.get("content", "")).strip()
        if not content:
            return fail("content 不能为空")
        keywords = [str(k) for k in args.get("keywords", []) if str(k)]
        layer: Literal["user", "project", "dynamic"] = str(args.get("layer", "dynamic"))  # type: ignore[assignment]
        if layer == "user":
            entry = await Layer1Memory(ctx.memory).save_fact(content, keywords)
        elif layer == "project":
            entry = await Layer3Memory(ctx.memory, ctx.project_id).save_note(content, keywords)
        else:
            entry = await Layer2Memory(ctx.memory, ctx.project_id).write(content, keywords)
        return ok(f"已保存（{entry.layer}，id={entry.id[:8]}）：{entry.content}")


__all__ = ["SaveMemoryTool"]
