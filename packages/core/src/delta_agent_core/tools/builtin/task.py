"""task：子代理即工具（T11，P1-10 F-26，第 17 个内置工具）。

派发一个隔离子代理执行独立子任务，完成后把**最终汇报**（截 4000 字）回填为
Observation，meta 带 turns/tool_calls/usage。三隔离（上下文/工具/成本）与
深度上限的机制实现见 ``engine/subagent.py``；本工具只做入口校验与委派路由：

- ``prompt`` 必填；``agent`` 可选——指定团队专家成员名时按成员委派
  （成员白名单收窄、确认通道继承父会话、plan 下只读降级）；
- ``ctx.subagent`` 未注入时降级失败（不中断主循环）；
- 单轮（一次 send 的 ToolContext 生命周期）成员委派 ≤8 次。
"""

from __future__ import annotations

from typing import Any

from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok

#: 最终汇报回填截断长度
REPORT_LIMIT = 4_000

_DELEGATE_LIMIT = 8


class TaskTool(AgentTool):
    name = "task"
    description = (
        "派发子代理执行独立子任务（上下文/工具/成本三隔离，深度上限 1）。"
        "绑定团队专家时可用 agent 参数指名成员委派。返回子代理最终汇报。"
    )
    schema = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "子任务描述（自包含，子代理看不到主会话上下文）",
            },
            "description": {"type": "string", "description": "一句话说明该子任务（可选）"},
            "agent": {
                "type": "string",
                "description": "团队成员名（仅团队专家会话；缺省为基础只读子代理）",
            },
        },
        "required": ["prompt"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.subagent is None:
            return fail(
                "task 工具未接入当前会话（子代理运行器未注入），已降级：请直接在主会话完成该子任务"
            )
        prompt = str(args.get("prompt", "")).strip()
        if not prompt:
            return fail("prompt 不能为空")
        if ctx.subagent_depth >= 1:
            return fail("已达子代理深度上限 1：子代理不可再派生子代理，请直接执行")
        if ctx.team_delegations >= _DELEGATE_LIMIT:
            return fail(f"单轮团队成员委派已达上限 {_DELEGATE_LIMIT} 次")

        member = None
        agent = str(args.get("agent") or "").strip()
        if agent:
            team = ctx.expert_team
            if team is None:
                return fail(
                    "当前会话未绑定团队专家，无法按成员委派（省略 agent 参数即用基础子代理）"
                )
            member = team.members.get(agent)
            if member is None:
                names = ", ".join(sorted(team.members)) or "（无）"
                return fail(f"团队中不存在成员 {agent}。可选：{names}")

        outcome = await ctx.subagent.run(prompt, parent=ctx, member=member)
        ctx.team_delegations += 1
        if not outcome.ok:
            detail = f"（{outcome.error}）" if outcome.error else ""
            return fail(f"子代理执行失败{detail}：{outcome.report or '无产出'}")
        report = outcome.report.strip()
        truncated = False
        if len(report) > REPORT_LIMIT:
            report = report[:REPORT_LIMIT]
            truncated = True
        return ok(report, meta={**outcome.meta, "truncated": truncated})


__all__ = ["REPORT_LIMIT", "TaskTool"]
