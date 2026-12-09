"""ReactEngine 主循环（T04，P0-01，对齐 TS ReActLoop）。

Thought→Action→Observation 循环：每轮 轮前预算检查 → PromptAssembler 组装
→ Provider chat（SSE 流式）→ ToolCallAccumulator 收敛 → 无 tool_calls 文本
终止 / 有则 ToolRegistry.execute_all → 压缩检查。约定：

- 工具失败不中断主循环：ToolResult(ok=False) 作为 Observation 回喂（自愈策略）；
- Provider 可重试错误（retriable）自动重试，上限 ``heal_retries``，超限终止；
  重试仅在本轮未流出任何 text/thinking 帧时执行（与 SSE 层「已产出帧后不重试」
  同口径），避免已渲染文本在重试后重复；
- 预算耗尽优雅终止并输出摘要（budget_warning + done），不抛 BudgetExceededError；
- 错误/取消路径已收到的 usage 事件同样入账（宁可多记不少记）；
- ``max_turns`` 取 min(实例配置, RunContext.max_turns) 且只进局部变量——引擎实例
  跨 run 复用，禁止本次运行改写实例状态。

本模块的「轮（turn）」指的是一次「LLM 调用 + 可能的工具执行」循环体，
不是一次用户输入（后者可能包含多轮）。
"""

from __future__ import annotations

import platform as _platform
from collections.abc import AsyncIterator, Iterator
from datetime import date

from delta_agent_shared import (
    AgentError,
    AgentEvent,
    Message,
    RunContext,
    StreamEvent,
    UsageSummary,
)

from ..context.budget import BudgetManager, UsageDelta
from ..context.compressor import ContextCompressor
from ..llm.provider import ChatRequest, LLMProvider
from ..llm.toolcall_accum import ToolCallAccumulator
from ..memory.store import MemoryStore
from ..prompts.assembler import PromptAssembler
from ..prompts.layers import PromptContext
from ..prompts.overrides import OverrideSet, load_project_memory_entries
from ..tools.base import ToolContext
from ..tools.registry import ToolRegistry
from .base import AgentEngine, RunInput


class ReactEngine(AgentEngine):
    """ReAct 执行引擎。"""

    def __init__(
        self,
        provider: LLMProvider,
        registry: ToolRegistry,
        assembler: PromptAssembler,
        budget: BudgetManager,
        compressor: ContextCompressor,
        *,
        max_turns: int = 50,
        heal_retries: int = 2,
        overrides: OverrideSet | None = None,
        model: str = "",
        memory: MemoryStore | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.assembler = assembler
        self.budget = budget
        self.compressor = compressor
        self.max_turns = max_turns
        self.heal_retries = heal_retries
        self.overrides = overrides
        self.model = model
        self.memory = memory

    async def run(self, input: RunInput, ctx: RunContext) -> AsyncIterator[AgentEvent]:
        tool_ctx = input.tool_ctx or ToolContext(
            session_id=ctx.session_id, project_id=ctx.project_id
        )
        # 轮次上限取实例配置与本次 RunContext 的较小值；只进局部变量，
        # 不改写实例状态（引擎实例跨 run 复用，实例污染属缺陷）
        max_turns = min(self.max_turns, ctx.max_turns)
        messages: list[Message] = [
            *input.history,
            Message(role="user", content=input.text, images=input.images or None),
        ]
        memory_entries = await self._recall_memories(input.text, ctx, tool_ctx)
        total_input = 0
        total_output = 0
        warned = False
        heals = 0
        acc = ToolCallAccumulator()

        for turn in range(1, max_turns + 1):
            guard = self.budget.check(ctx)
            if not guard.ok:
                yield AgentEvent(type="budget_warning", turn=turn, used_pct=guard.used_pct)
                for event in self._finish(turn, total_input, total_output, guard.message):
                    yield event
                return
            if guard.warn and not warned:
                warned = True
                yield AgentEvent(type="budget_warning", turn=turn, used_pct=guard.used_pct)

            system = self.assembler.assemble(
                self._prompt_ctx(ctx, tool_ctx, memory_entries), self.overrides
            )
            req = ChatRequest(
                messages=messages,
                tools=self.registry.definitions(),
                model=self.model,
                system_static=system.text,
                abort=tool_ctx.abort,
            )
            text_parts: list[str] = []
            calls = []
            delta = UsageDelta()
            errored: StreamEvent | None = None
            aborted = False
            streamed = False  # 本轮是否已流出内容帧（决定错误后能否无感重试）

            async for ev in self.provider.chat(req):
                if tool_ctx.abort.is_set():
                    aborted = True
                    # 生成器靠 GC 兜底收尾；Provider 在事件间隙响应 abort（T02 契约）
                    break
                if ev.type == "text_delta":
                    streamed = True
                    text_parts.append(ev.text or "")
                    yield AgentEvent(type="text_delta", turn=turn, text=ev.text)
                elif ev.type == "thinking_delta":
                    streamed = True
                    yield AgentEvent(type="thinking_delta", turn=turn, text=ev.text)
                elif ev.type in ("tool_call_delta", "tool_call_done"):
                    calls.extend(acc.ingest(ev))
                elif ev.type == "usage":
                    delta.input_tokens += ev.input_tokens or 0
                    delta.output_tokens += ev.output_tokens or 0
                elif ev.type == "error":
                    errored = ev
                    break
            calls.extend(acc.finalize())
            acc.reset()

            # 错误/取消路径的用量同样入账：宁可多记不少记，防反复失败绕过预算守卫
            self.budget.record(delta)
            total_input += delta.input_tokens
            total_output += delta.output_tokens

            # T13 分级告警（50/80/100，每级一次，跨级跳变只发最高级）：
            # 经既有 budget_warning 事件 payload 增 level 承载，不新增事件类型；
            # 已发分级告警则轮前守卫不再重复预警
            alert = self.budget.take_alert()
            if alert is not None:
                warned = True
                yield AgentEvent(
                    type="budget_warning", turn=turn, used_pct=alert.used_pct, level=alert.level
                )

            if aborted:
                for event in self._finish(turn, total_input, total_output, "运行已被用户取消"):
                    yield event
                return

            if errored is not None:
                heals += 1
                # 自愈重试仅在本轮未流出任何内容帧时执行：Provider 归一化层的
                # retriable error 可出现在流中任意位置（如厂商 error 帧），SSE 层
                # 「已产出帧后不重试」契约只覆盖连接类错误；已渲染半截文本再重试
                # 会让 UI 内容重复，此时原样上抛终止
                if errored.retriable and heals <= self.heal_retries and not streamed:
                    messages.append(
                        Message(
                            role="user",
                            content=(
                                f"[系统] 上游流式调用失败（{errored.message or 'unknown'}），"
                                "已自动重试，请继续原任务。"
                            ),
                        )
                    )
                    continue
                yield AgentEvent(
                    type="error",
                    turn=turn,
                    error=AgentError(
                        message=errored.message or "provider error",
                        retriable=bool(errored.retriable),
                    ),
                )
                for event in self._finish(turn, total_input, total_output, "上游调用失败，终止"):
                    yield event
                return

            assistant_text = "".join(text_parts)

            if not calls:
                messages.append(Message(role="assistant", content=assistant_text))
                for event in self._finish(turn, total_input, total_output, ""):
                    yield event
                return

            messages.append(
                Message(role="assistant", content=assistant_text, tool_calls=calls)
            )
            for call in calls:
                yield AgentEvent(type="tool_call_start", turn=turn, call=call)
            results = await self.registry.execute_all(calls, tool_ctx)
            for result in results:
                yield AgentEvent(type="tool_result", turn=turn, result=result)
                messages.append(
                    Message(role="tool", content=result.output, tool_call_id=result.call_id)
                )

            compact = await self.compressor.maybe_compact(messages)
            if compact.triggered:
                yield AgentEvent(
                    type="compact_start", turn=turn, before_tokens=compact.before_tokens
                )
                messages = compact.compacted
                yield AgentEvent(
                    type="compact_done",
                    turn=turn,
                    after_tokens=compact.after_tokens,
                    text=compact.summary,
                )

        yield AgentEvent(
            type="error",
            turn=max_turns,
            error=AgentError(message=f"已达最大轮次上限 {max_turns}，终止运行"),
        )
        for event in self._finish(max_turns, total_input, total_output, "已达最大轮次上限"):
            yield event

    def _prompt_ctx(
        self,
        ctx: RunContext,
        tool_ctx: ToolContext,
        memory_entries: list[str] | None = None,
    ) -> PromptContext:
        skills = tool_ctx.skills
        team = tool_ctx.expert_team
        roster: list[str] = []
        if team is not None:
            for member in team.members.values():
                label = member.display_name or member.name
                suffix = f"（{member.profession}）" if member.profession else ""
                roster.append(f"{member.name} {label}{suffix}")
        return PromptContext(
            mode=ctx.mode,
            cwd=tool_ctx.project_root,
            platform=_platform.system(),
            today=date.today().isoformat(),
            project_root=tool_ctx.project_root,
            tool_specs=self.registry.definitions(),
            todos=list(tool_ctx.todos),
            expert_text=tool_ctx.expert or "",
            expert_roster=roster,
            skill_listings=skills.listings() if skills is not None else [],
            loaded_skills=skills.loaded_texts() if skills is not None else [],
            memory_entries=memory_entries or [],
        )

    async def _recall_memories(
        self, query: str, ctx: RunContext, tool_ctx: ToolContext
    ) -> list[str]:
        """run 前按用户输入召回记忆（T08 P1-02）；未接入返回空。

        T14 P1-18：项目级 ``.delta-py/MEMORY.md``（onboarding 确认产物）条目
        恒定前置注入（L7 层机制复用），召回条目附后。
        """
        entries = load_project_memory_entries(tool_ctx.project_root)
        if self.memory is None:
            return entries
        recalled = await self.memory.recall(query, project_id=ctx.project_id, limit=5)
        return entries + [f"[{e.layer}] {e.content}" for e in recalled]

    def system_text(self, ctx: RunContext, tool_ctx: ToolContext) -> str:
        """组装一次完整 system prompt（供 Plan/Multi-Agent 的规划/检查调用复用）。"""
        return self.assembler.assemble(self._prompt_ctx(ctx, tool_ctx), self.overrides).text

    def _finish(
        self, turn: int, total_input: int, total_output: int, note: str
    ) -> Iterator[AgentEvent]:
        usage = UsageSummary(input_tokens=total_input, output_tokens=total_output, cost=0.0)
        if note:
            yield AgentEvent(type="text_delta", turn=turn, text=note)
        yield AgentEvent(type="usage_summary", turn=turn, usage=usage)
        yield AgentEvent(type="done", turn=turn, usage=usage)
