"""Evals 判分单测（T15，P1-22）：7 种 checks + 上限 caps，无 LLM 评审。"""

from __future__ import annotations

from delta_agent_cli.evals.checks import EvalCase, evaluate_case
from delta_agent_cli.headless import HeadlessReport


def _report(
    *,
    status: str = "completed",
    result: str = "答案是 391",
    tools: list[str] | None = None,
    error_code: str = "",
    cost: float = 0.01,
) -> HeadlessReport:
    return HeadlessReport(
        status=status,
        result=result,
        tool_calls=[{"id": f"c{i}", "name": name} for i, name in enumerate(tools or [])],
        usage={"inputTokens": 100, "outputTokens": 20, "cost": cost},
        error_code=error_code,
    )


def _outcomes_by_kind(case: EvalCase, report: HeadlessReport) -> dict[str, bool]:
    return {o.kind: o.passed for o in evaluate_case(case, report)}


def test_completed_check() -> None:
    ok_case = EvalCase(id="a", prompt="p")
    assert _outcomes_by_kind(ok_case, _report())["completed"] is True
    assert _outcomes_by_kind(ok_case, _report(status="failed"))["completed"] is False


def test_result_contains_and_not_contains() -> None:
    case = EvalCase(id="a", prompt="p", result_contains=["391"], result_not_contains=["错误"])
    oc = _outcomes_by_kind(case, _report())
    assert oc["result_contains"] is True and oc["result_not_contains"] is True
    miss = EvalCase(id="a", prompt="p", result_contains=["999"], result_not_contains=["391"])
    oc2 = _outcomes_by_kind(miss, _report())
    assert oc2["result_contains"] is False and oc2["result_not_contains"] is False


def test_tool_checks() -> None:
    report = _report(tools=["read_file", "grep_search"])
    assert _outcomes_by_kind(EvalCase(id="a", prompt="p", tools_used=["read_file"]), report)[
        "tool_used"
    ]
    assert not _outcomes_by_kind(EvalCase(id="a", prompt="p", tools_used=["web_fetch"]), report)[
        "tool_used"
    ]
    assert _outcomes_by_kind(
        EvalCase(id="a", prompt="p", tool_used_any=["glob_search", "grep_search"]), report
    )["tool_used_any"]
    # tool_used_any 仅在显式给出时判分（不给不误伤 no_tools 用例）
    assert "tool_used_any" not in _outcomes_by_kind(EvalCase(id="a", prompt="p"), report)
    assert not _outcomes_by_kind(EvalCase(id="a", prompt="p", tool_used_any=[]), _report(tools=[]))[
        "tool_used_any"
    ]
    assert _outcomes_by_kind(EvalCase(id="a", prompt="p", tool_used_any=[]), report)[
        "tool_used_any"
    ]
    no_read = EvalCase(id="a", prompt="p", tools_not_used=["read_file"])
    assert not _outcomes_by_kind(no_read, report)["tool_not_used"]
    assert _outcomes_by_kind(EvalCase(id="a", prompt="p", tools_not_used=["web_fetch"]), report)[
        "tool_not_used"
    ]


def test_no_tools_check() -> None:
    assert _outcomes_by_kind(EvalCase(id="a", prompt="p", no_tools=True), _report(tools=[]))[
        "no_tools"
    ]
    assert not _outcomes_by_kind(EvalCase(id="a", prompt="p", no_tools=True), _report(
        tools=["read_file"]
    ))["no_tools"]


def test_caps_max_turns_and_cost() -> None:
    case = EvalCase(id="a", prompt="p", max_turns=5, max_cost_usd=0.5)
    oc = _outcomes_by_kind(case, _report())
    assert oc["max_turns_cap"] is True and oc["max_cost_cap"] is True
    hit_turns = _outcomes_by_kind(case, _report(status="failed", error_code="max_turns"))
    assert hit_turns["max_turns_cap"] is False
    over_cost = _outcomes_by_kind(case, _report(cost=0.9))
    assert over_cost["max_cost_cap"] is False


def test_completed_always_present() -> None:
    outcomes = evaluate_case(EvalCase(id="a", prompt="p"), _report())
    assert outcomes[0].kind == "completed"
    assert len(outcomes) == 1
