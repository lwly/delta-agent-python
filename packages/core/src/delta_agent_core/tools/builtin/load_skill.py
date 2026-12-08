"""load_skill：按需加载 Skill 全文（两阶段加载的第二阶段，T08，P1-03）。

加载成功后正文进入会话级已加载集合（L5 层注入后续轮次）；本工具只改状态，
不直接改提示词（注入点在 prompts/layers.py）。
"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok


class LoadSkillTool(AgentTool):
    name = "load_skill"
    description = "加载一个 Skill 的完整内容到当前会话（先看 L5 清单再按需加载）。"
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill 名称（见 L5 Skills 清单）"}
        },
        "required": ["name"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.skills is None:
            return fail("Skills 未接入当前会话")
        name = str(args.get("name", "")).strip()
        if not name:
            return fail("name 不能为空")
        try:
            body = ctx.skills.load(name)
        except Exception as exc:  # noqa: BLE001 — DeltaError 归一为失败 Observation
            return fail(str(getattr(exc, "message", exc)))
        return ok(body)


__all__ = ["LoadSkillTool"]
