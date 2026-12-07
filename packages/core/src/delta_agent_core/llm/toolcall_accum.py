"""ToolCall 分片累积解析器（设计文档 D2，对齐 TS 版 F-05 已验证算法）。

本模块的「累积」指的是把流式 ``tool_call_delta`` 事件按 ``index`` 分桶、将
``arguments`` JSON 分片逐段拼接、流结束时统一校验与宽松修复的过程，**不是**
工具执行（执行属 ToolRegistry/T03）。语义与 TS 版
``packages/core/src/llm/accumulator.ts`` 等价重写：

- 分片可能乱序（index 乱序分桶互不影响）、截断（括号未闭合）、坏 JSON；
- 宽松修复：去代码围栏、去尾逗号、补齐未闭合括号/引号；
- 不可修复的调用以 ``__parse_error`` 标记包裹原始片段返回，供引擎回喂模型
  自愈，不向上抛异常。
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from delta_agent_shared import StreamEvent, ToolCall


class ParsedJson(NamedTuple):
    ok: bool
    value: Any
    error: str


def parse_lenient_json(raw: str) -> ParsedJson:
    """宽松 JSON 解析：trim → 剥代码围栏 → 直解 → 修复（尾逗号/未闭合括号）。"""
    text = raw.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```JSON").removeprefix("```")
        text = text.removesuffix("```").strip()
    if not text:
        return ParsedJson(ok=True, value={}, error="")
    try:
        return ParsedJson(ok=True, value=json.loads(text), error="")
    except ValueError:
        pass
    try:
        repaired = _repair_json(text)
        return ParsedJson(ok=True, value=json.loads(repaired), error="")
    except ValueError as exc:
        return ParsedJson(ok=False, value=None, error=f"invalid tool args json: {exc}")


def _repair_json(text: str) -> str:
    """修复常见截断伪影：尾逗号、未闭合字符串与括号（对齐 TS 修复算法）。"""
    repaired = _strip_trailing_commas(text)
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in repaired:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
        if in_str:
            continue
        if ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]"):
            if stack:
                stack.pop()
    if in_str:
        repaired += '"'
    while stack:
        repaired += stack.pop()
    return _strip_trailing_commas(repaired)


def _strip_trailing_commas(text: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    for ch in text:
        if esc:
            esc = False
            out.append(ch)
            continue
        if ch == "\\":
            esc = True
            out.append(ch)
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if not in_str and ch in ("}", "]"):
            while out and out[-1] in (" ", "\t", "\r", "\n"):
                out.pop()
            if out and out[-1] == ",":
                out.pop()
        out.append(ch)
    return "".join(out)


class _AccumBuf:
    __slots__ = ("id", "name", "args")

    def __init__(self) -> None:
        self.id = ""
        self.name = ""
        self.args = ""


class ToolCallAccumulator:
    """按 index 累积 tool_call_delta 分片；done 时或 finalize 时产出 ToolCall。"""

    def __init__(self) -> None:
        self._buf: dict[int, _AccumBuf] = {}

    def ingest(self, ev: StreamEvent) -> list[ToolCall]:
        """吸收一条流事件；``tool_call_done`` 时返回该次调用的完成结果。"""
        if ev.type == "tool_call_done":
            idx = ev.index or 0
            acc = self._buf.pop(idx, None) or _AccumBuf()
            if ev.id:
                acc.id = ev.id
            if ev.name:
                acc.name = ev.name
            return [self._finalize_one(idx, acc)]
        if ev.type != "tool_call_delta":
            return []
        idx = ev.index or 0
        acc = self._buf.setdefault(idx, _AccumBuf())
        if ev.id:
            acc.id = ev.id
        if ev.name:
            acc.name = ev.name
        acc.args += ev.args_delta or ""
        return []

    def has_any(self) -> bool:
        return bool(self._buf)

    def finalize(self) -> list[ToolCall]:
        """流结束统一产出：按 index 升序对剩余分桶做 JSON 校验 + 宽松修复。"""
        calls: list[ToolCall] = []
        for idx in sorted(self._buf):
            calls.append(self._finalize_one(idx, self._buf[idx]))
        return calls

    def reset(self) -> None:
        self._buf.clear()

    def _finalize_one(self, idx: int, acc: _AccumBuf) -> ToolCall:
        call = ToolCall(id=acc.id or f"call_{idx}", name=acc.name, arguments=acc.args)
        parsed = parse_lenient_json(call.arguments)
        if parsed.ok:
            # 归一化：截断修复产出的 arguments 必须是合法 JSON（引擎后续 json.loads）
            call.arguments = json.dumps(parsed.value, ensure_ascii=False)
            return call
        call.arguments = json.dumps(
            {"__parse_error": parsed.error, "__raw": call.arguments[:2000]}
        )
        return call
