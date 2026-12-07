"""ask_user：向用户提出澄清性问题并阻塞等待回答。"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok


class AskUserTool(AgentTool):
    name = "ask_user"
    description = "向用户提出澄清性问题并阻塞等待回答。请节制使用。"
    schema = {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["question"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        question = str(args.get("question", ""))
        if not question:
            return fail("question is empty")
        raw_options = args.get("options")
        options = [str(o) for o in raw_options] if isinstance(raw_options, list) else None
        try:
            answer = await ctx.ask_user(question, options)
        except Exception as e:  # noqa: BLE001 — 通道异常回喂，不中断主循环
            return fail(f"ask_user failed: {e}")
        return ok(answer)
