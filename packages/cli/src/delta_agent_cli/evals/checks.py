"""Evals 确定性判分（T15，P1-22，对齐 TS F-28）。

本模块的「checks」指的是基于 HeadlessReport 的确定性断言判分，
**无 LLM 评审**——保证回归可复现。7 种 checks：

- ``completed``：status == completed；
- ``result_contains`` / ``result_not_contains``：最终文本子串断言；
- ``tool_used`` / ``tool_used_any`` / ``tool_not_used``：工具调用断言；
- ``no_tools``：全程无工具调用；
- 上限 caps：``max_turns``（触发轮次上限即判失败）与 ``max_cost_usd``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from delta_agent_shared.types import CamelModel

from ..headless import HeadlessReport

CheckKind = Literal[
    "completed",
    "result_contains",
    "result_not_contains",
    "tool_used",
    "tool_used_any",
    "tool_not_used",
    "no_tools",
    "max_turns_cap",
    "max_cost_cap",
]


class EvalCase(CamelModel):
    """单条评测用例（suite.json / builtin 共用形态，camelCase 别名可按字段名填充）。"""

    id: str
    prompt: str
    tags: list[str] = Field(default_factory=list)
    #: result_contains：最终文本须包含全部子串
    result_contains: list[str] = Field(default_factory=list)
    #: result_not_contains：最终文本不得包含任一子串
    result_not_contains: list[str] = Field(default_factory=list)
    #: tool_used：列出的每个工具都必须被调用过
    tools_used: list[str] = Field(default_factory=list)
    #: tool_used_any：列出的工具至少调用其一；空列表 = 至少调用过任意工具；None = 不判分
    tool_used_any: list[str] | None = None
    #: tool_not_used：列出的工具一个都不能被调用
    tools_not_used: list[str] = Field(default_factory=list)
    #: no_tools：全程不得有任何工具调用
    no_tools: bool = False
    #: 轮次上限：触发引擎轮次上限终止即失败
    max_turns: int | None = None
    #: 成本上限（USD）：报告口径成本超限即失败
    max_cost_usd: float | None = None


@dataclass(frozen=True)
class CheckOutcome:
    """单条 check 的判分结果。"""

    kind: CheckKind
    passed: bool
    detail: str


def _tool_names(report: HeadlessReport) -> list[str]:
    return [tc["name"] for tc in report.tool_calls]


def evaluate_case(case: EvalCase, report: HeadlessReport) -> list[CheckOutcome]:
    """确定性判分：返回逐条 check 结果（至少含 completed）。"""
    outcomes: list[CheckOutcome] = []
    names = _tool_names(report)

    detail = f"status={report.status}"
    if report.error_code:
        detail += f" error={report.error_code}"
    outcomes.append(CheckOutcome("completed", report.status == "completed", detail))
    for needle in case.result_contains:
        outcomes.append(
            CheckOutcome(
                "result_contains",
                needle in report.result,
                f"contains {needle!r} ({'命中' if needle in report.result else '未命中'})",
            )
        )
    for needle in case.result_not_contains:
        outcomes.append(
            CheckOutcome(
                "result_not_contains",
                needle not in report.result,
                f"not_contains {needle!r}",
            )
        )
    for tool in case.tools_used:
        outcomes.append(
            CheckOutcome("tool_used", tool in names, f"tool_used {tool}（实际 {names or '无'}）")
        )
    if case.tool_used_any is not None:
        hit = bool(names) if not case.tool_used_any else any(
            tool in names for tool in case.tool_used_any
        )
        outcomes.append(
            CheckOutcome(
                "tool_used_any", hit, f"tool_used_any {case.tool_used_any}（实际 {names or '无'}）"
            )
        )
    for tool in case.tools_not_used:
        outcomes.append(
            CheckOutcome("tool_not_used", tool not in names, f"tool_not_used {tool}")
        )
    if case.no_tools:
        outcomes.append(CheckOutcome("no_tools", not names, f"全程无工具（实际 {names or '无'}）"))
    if case.max_turns is not None:
        hit_cap = report.error_code == "max_turns"
        outcomes.append(
            CheckOutcome("max_turns_cap", not hit_cap, f"max_turns≤{case.max_turns}")
        )
    if case.max_cost_usd is not None:
        cost = report.usage.get("cost", 0.0)
        outcomes.append(
            CheckOutcome(
                "max_cost_cap",
                cost <= case.max_cost_usd,
                f"max_cost_usd≤{case.max_cost_usd}（实际 {cost:.4f}）",
            )
        )
    return outcomes


__all__ = ["CheckKind", "CheckOutcome", "EvalCase", "evaluate_case"]
