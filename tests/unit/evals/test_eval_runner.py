"""Evals 运行器单测（T15，P1-22）：headless 内核复用 + 逐用例隔离（fake provider）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_cli.evals.checks import EvalCase
from delta_agent_cli.evals.runner import CaseResult, filter_cases, run_case, run_suite
from delta_agent_cli.evals.suites import builtin_core
from delta_agent_cli.runtime import RunOptions
from delta_agent_shared import DeltaError


@pytest.fixture
def eval_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "scripted")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "note.txt").write_text("e2e note content", encoding="utf-8")
    return proj


def _opts(proj: Path) -> RunOptions:
    return RunOptions(project_root=str(proj), max_turns=10)


async def test_run_case_passes(eval_env: Path) -> None:
    case = EvalCase(
        id="t1",
        prompt="读取 note.txt",
        tools_used=["read_file"],
        result_contains=["E2E_FAKE_DONE"],
        max_turns=10,
    )
    r = await run_case(case, _opts(eval_env))
    assert isinstance(r, CaseResult)
    assert r.status == "completed" and r.exit_code == 0
    assert r.passed is True
    assert [tc["name"] for tc in r.report.tool_calls] == ["read_file"]


async def test_run_case_failure_judged_not_raised(eval_env: Path) -> None:
    case = EvalCase(id="t2", prompt="p", result_contains=["不存在的结论"], no_tools=True)
    r = await run_case(case, _opts(eval_env))
    assert r.passed is False
    failed_kinds = {o.kind for o in r.outcomes if not o.passed}
    assert {"result_contains", "no_tools"} <= failed_kinds


async def test_cases_run_in_isolated_sessions(eval_env: Path) -> None:
    """逐用例隔离：独立服务+独立会话（预算/权限/历史互不串扰）。"""
    case = EvalCase(id="iso", prompt="p", result_contains=["E2E_FAKE_DONE"])
    opts = _opts(eval_env)
    r1 = await run_case(case, opts)
    r2 = await run_case(EvalCase(id="iso2", prompt="p"), opts)
    assert r1.report.session_id != r2.report.session_id
    # 两用例 usage 独立归零（scripted 剧情两轮固定累计一致）
    assert r1.report.usage["inputTokens"] == r2.report.usage["inputTokens"] > 0


async def test_run_suite_sequential(eval_env: Path) -> None:
    suite = builtin_core()
    suite = type(suite)(name=suite.name, cases=suite.cases[:2])
    results = await run_suite(suite, _opts(eval_env))
    assert [r.case.id for r in results] == [c.id for c in suite.cases]


def test_filter_cases_only_and_tag() -> None:
    suite = builtin_core()
    assert [c.id for c in filter_cases(suite, only="arithmetic")] == ["arithmetic"]
    assert {c.id for c in filter_cases(suite, tag="tools")} == {
        "file-read", "dir-listing", "combo-task"
    }
    assert [c.id for c in filter_cases(suite, only="arithmetic", tag="math")] == ["arithmetic"]
    with pytest.raises(DeltaError):
        filter_cases(suite, only="nope")
