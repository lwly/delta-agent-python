"""Evals 报告与基线单测（T15，P1-22）：横评/最优标注/基线往返/回归对比。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_cli.evals.checks import CheckOutcome, EvalCase
from delta_agent_cli.evals.report import (
    best_providers,
    compare_baseline,
    load_baseline,
    render_markdown,
    save_baseline,
)
from delta_agent_cli.evals.runner import CaseResult
from delta_agent_cli.evals.suites import builtin_core
from delta_agent_cli.headless import HeadlessReport


def _result(case_id: str, passed: bool, status: str = "completed") -> CaseResult:
    case = EvalCase(id=case_id, prompt="p")
    report = HeadlessReport(status=status, result="r")
    outcome = CheckOutcome(kind="completed", passed=passed, detail="")
    return CaseResult(case=case, exit_code=0, report=report, outcomes=[outcome])


def _results_by_id(results: list[CaseResult]) -> dict[str, list[CaseResult]]:
    return {"a": results}


def test_best_providers_single_and_tie() -> None:
    suite = builtin_core()
    p1 = [_result(c.id, True) for c in suite.cases]
    p2 = [_result(c.id, c.id != "arithmetic") for c in suite.cases]
    assert best_providers({"p1": p1, "p2": p2}) == ["p1"]
    p3 = [_result(c.id, True) for c in suite.cases]
    assert best_providers({"p1": p1, "p3": p3}) == ["p1", "p3"]
    assert best_providers({}) == []


def test_render_markdown_contents() -> None:
    suite = builtin_core()
    results = {"gpt": [_result(c.id, c.id != "plain-text") for c in suite.cases]}
    md = render_markdown(suite, results)
    assert "# Evals 报告：builtin-core" in md
    assert "| gpt ★ |" in md
    assert "| arithmetic | ✓ |" in md and "| plain-text | ✗ |" in md


def test_baseline_roundtrip(tmp_path: Path) -> None:
    suite = builtin_core()
    results = [_result(c.id, c.id != "plain-text") for c in suite.cases]
    path = tmp_path / "baseline.json"
    save_baseline(suite, results, path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["suite"] == "builtin-core"
    assert raw["cases"]["arithmetic"]["passed"] is True
    assert raw["cases"]["plain-text"]["passed"] is False
    loaded = load_baseline(path)
    assert loaded["arithmetic"]["passed"] is True


def test_load_baseline_missing_or_corrupt(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_baseline(tmp_path / "nope.json")
    path = tmp_path / "baseline.json"
    path.write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError):
        load_baseline(path)


def test_compare_baseline_categories() -> None:
    # 基线：arith 通过、file-read 失败、plain-text 通过
    baseline_cases = {
        "arithmetic": {"passed": True, "status": "completed"},
        "file-read": {"passed": False, "status": "failed"},
        "plain-text": {"passed": True, "status": "completed"},
        "legacy": {"passed": True, "status": "completed"},
    }
    current = [
        _result("arithmetic", False),  # 回归
        _result("file-read", True),  # 改进
        _result("plain-text", True),
        _result("combo-task", True),  # 新增
    ]
    diff = compare_baseline(baseline_cases, current)
    assert diff.regressions == ["arithmetic"]
    assert diff.improved == ["file-read"]
    assert diff.added == ["combo-task"]
    assert diff.removed == ["legacy"]
    assert diff.has_regression is True


def test_compare_baseline_no_regression() -> None:
    baseline_cases = {"arithmetic": {"passed": True}}
    diff = compare_baseline(baseline_cases, [_result("arithmetic", True)])
    assert not diff.has_regression and diff.improved == [] and diff.added == []
