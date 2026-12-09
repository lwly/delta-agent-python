"""ContextCompressor：上下文压缩（T04，P0-03）。

本模块的「压缩」指的是引擎**工作集**（即将发给 LLM 的消息列表）的滚动摘要化，
不是会话存储的删除——原始消息由 SessionStore 持久化且永不删除（T05 落库，
compactions 只追加记录）。触发：tokens ≥ 80% 窗口；目标：压到 55% 以下；
保留：最近 6 轮原文 + 更早轮次的滚动摘要。系统提示词不在此列表内
（engine 以 system_static 单独传递），无需处理。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from delta_agent_shared import Message

from .token_est import TokenEstimator

_SUMMARY_PREFIX = "【历史压缩摘要】以下是更早对话轮次的滚动摘要："
_TRUNC_USER = 200
_TRUNC_TOOL = 150


@dataclass
class CompactionRecord:
    """一次压缩的落库记录（T05 compactions 表的内存形态）。"""

    summary: str
    compacted_turns: int
    before_tokens: int
    after_tokens: int


@dataclass
class CompactResult:
    """maybe_compact 结果；``triggered=False`` 时 ``compacted`` 即原列表。"""

    triggered: bool
    compacted: list[Message]
    summary: str = ""
    before_tokens: int = 0
    after_tokens: int = 0


def _trunc(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _split_turns(messages: list[Message]) -> list[list[Message]]:
    """按轮切分：用户消息与发起工具调用的 assistant 消息开启新一轮
    （后者即一次 ReAct 迭代的起点；工具观察随所属迭代归轮）。"""
    turns: list[list[Message]] = []
    for m in messages:
        boundary = (m.role == "user" and m.tool_call_id is None) or (
            m.role == "assistant" and m.tool_calls
        )
        if boundary or not turns:
            turns.append([m])
        else:
            turns[-1].append(m)
    return turns


class ContextCompressor:
    """80% 触发 / 55% 目标 / 最近 6 轮保留（阈值均可配）。

    ``summarizer``（T14 P1-13）：可选的 LLM 摘要生成器（路由小模型）。注入后
    压缩优先用 LLM 生成滚动摘要；**任何异常/空产出回退确定性摘要**（回退是
    默认行为）。usage 归因由 summarizer 实现侧经会话服务回调落库。
    """

    def __init__(
        self,
        window_tokens: int = 128_000,
        trigger_pct: float = 0.80,
        target_pct: float = 0.55,
        keep_recent_turns: int = 6,
        estimator: TokenEstimator | None = None,
        summarizer: Callable[[str], Awaitable[str | None]] | None = None,
    ) -> None:
        self.window_tokens = window_tokens
        self.trigger_pct = trigger_pct
        self.target_pct = target_pct
        self.keep_recent_turns = keep_recent_turns
        self.estimator = estimator or TokenEstimator()
        self.summarizer = summarizer
        #: 原始消息永不删除：压缩历史以记录形式追加留存（T05 持久化）
        self.compactions: list[CompactionRecord] = []

    def tokens_of(self, messages: list[Message]) -> int:
        return self.estimator.estimate_messages(messages)

    async def maybe_compact(self, messages: list[Message]) -> CompactResult:
        """按需压缩；不触发时原样返回（输入列表不被修改）。"""
        before = self.tokens_of(messages)
        if before < self.trigger_pct * self.window_tokens:
            return CompactResult(triggered=False, compacted=messages, before_tokens=before)

        turns = _split_turns(messages)
        keep = turns[-self.keep_recent_turns :]
        older = turns[: -self.keep_recent_turns]
        prev_summary = ""
        if older and older[0] and older[0][0].content.startswith(_SUMMARY_PREFIX):
            # 上一次压缩产出的摘要轮视为既有滚动摘要，向前结转
            prev_summary = older[0][0].content
            older = older[1:]
        digest = self._digest_body(prev_summary, older)
        summary = await self._summarize(digest)
        compacted = [Message(role="user", content=summary)] + [m for t in keep for m in t]
        after = self.tokens_of(compacted)

        # 逐轮丢弃最旧的保留轮并折入摘要，直到降到目标线或仅剩 1 轮
        while after >= self.target_pct * self.window_tokens and len(keep) > 1:
            dropped = keep.pop(0)
            summary += "\n" + self._turn_digest(dropped)
            compacted = [Message(role="user", content=summary)] + [
                m for t in keep for m in t
            ]
            after = self.tokens_of(compacted)

        if after >= before:
            # 全部轮次都在保留窗口内（或摘要反增）：压缩无收益，不触发
            return CompactResult(triggered=False, compacted=messages, before_tokens=before)

        self.compactions.append(
            CompactionRecord(
                summary=summary,
                compacted_turns=len(older),
                before_tokens=before,
                after_tokens=after,
            )
        )
        return CompactResult(
            triggered=True,
            compacted=compacted,
            summary=summary,
            before_tokens=before,
            after_tokens=after,
        )

    async def _summarize(self, digest: str) -> str:
        """摘要产出：优先 LLM（路由小模型），失败/无注入回退确定性摘要。"""
        if self.summarizer is not None and digest.strip():
            try:
                llm_text = await self.summarizer(digest)
                if llm_text and llm_text.strip():
                    return _SUMMARY_PREFIX + "\n" + llm_text.strip()
            except Exception:  # noqa: BLE001 — 回退是默认行为，LLM 摘要失败不阻塞
                pass
        return _SUMMARY_PREFIX + ("\n" + digest if digest else "\n（无更早轮次）")

    def _digest_body(self, prev_summary: str, turns: list[list[Message]]) -> str:
        lines: list[str] = []
        if prev_summary:
            lines.append(prev_summary)
        for turn in turns:
            lines.append(self._turn_digest(turn))
        return "\n".join(lines)

    def _build_summary(self, prev_summary: str, turns: list[list[Message]]) -> str:
        body = self._digest_body(prev_summary, turns)
        return _SUMMARY_PREFIX + ("\n" + body if body else "\n（无更早轮次）")

    def _turn_digest(self, turn: list[Message]) -> str:
        parts: list[str] = []
        for m in turn:
            if m.role == "user":
                parts.append(f"用户: {_trunc(m.content, _TRUNC_USER)}")
            elif m.role == "assistant":
                if m.content.strip():
                    parts.append(f"助手: {_trunc(m.content, _TRUNC_USER)}")
                for c in m.tool_calls or []:
                    parts.append(f"调用工具 {c.name}")
            elif m.role == "tool":
                parts.append(f"工具结果: {_trunc(m.content, _TRUNC_TOOL)}")
        return "- " + "；".join(parts)
