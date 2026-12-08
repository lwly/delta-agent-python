"""recall_memory：按查询词召回记忆（T08，P1-02）。

召回范围：项目级（L2/L3）+ 用户级（L1），按评分取 top-N；评分 =
关键词命中 + recency 衰减 + 访问次数（副作用见 memory/store.py）。
"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok


class RecallMemoryTool(AgentTool):
    name = "recall_memory"
    description = "按关键词召回长期记忆（用户级 + 项目级），返回评分最高的若干条。"
    schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "查询词（空格分隔多词）"},
            "limit": {"type": "integer", "description": "返回条数上限，默认 5"},
        },
        "required": ["query"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.memory is None:
            return fail("记忆存储未接入当前会话")
        query = str(args.get("query", "")).strip()
        if not query:
            return fail("query 不能为空")
        try:
            limit = max(1, int(args.get("limit", 5)))
        except (TypeError, ValueError):
            return fail("limit 必须是正整数")
        entries = await ctx.memory.recall(query, project_id=ctx.project_id, limit=limit)
        if not entries:
            return ok("（无匹配记忆）")
        lines = [f"- [{e.layer}] {e.content}" for e in entries]
        return ok("\n".join(lines))


__all__ = ["RecallMemoryTool"]
