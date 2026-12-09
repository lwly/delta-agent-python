"""Evals 套件单测（T15，P1-22）：builtin 基准 + JSON 发现/校验 + 路径红线。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_cli.evals.suites import (
    EvalSuite,
    baseline_path,
    builtin_core,
    discover_suites,
    evals_dir,
    load_suite,
)
from delta_agent_shared import DeltaError

_VALID = {
    "name": "custom",
    "cases": [
        {"id": "c1", "prompt": "p1", "resultContains": ["x"]},
        {"id": "c2", "prompt": "p2", "noTools": True, "tags": ["t"]},
    ],
}


def test_builtin_core_five_cases() -> None:
    suite = builtin_core()
    assert suite.name == "builtin-core"
    assert [c.id for c in suite.cases] == [
        "arithmetic", "file-read", "dir-listing", "plain-text", "combo-task"
    ]


def test_evals_dir_under_project_delta_py(tmp_path: Path) -> None:
    d = evals_dir(tmp_path)
    assert d == tmp_path / ".delta-py" / "evals"
    assert baseline_path(tmp_path) == d / "baseline.json"


def test_load_suite_valid(tmp_path: Path) -> None:
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(_VALID), encoding="utf-8")
    suite = load_suite(path)
    assert suite.name == "custom"
    assert suite.cases[0].result_contains == ["x"]
    assert suite.cases[1].no_tools is True
    assert suite.path == path


def test_load_suite_snake_case_fields(tmp_path: Path) -> None:
    path = tmp_path / "suite.json"
    raw = {
        "name": "s",
        "cases": [{"id": "c", "prompt": "p", "result_contains": ["v"], "max_cost_usd": 0.2}],
    }
    path.write_text(json.dumps(raw), encoding="utf-8")
    suite = load_suite(path)
    assert suite.cases[0].result_contains == ["v"]
    assert suite.cases[0].max_cost_usd == 0.2


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"name": "s"},
        {"name": "s", "cases": []},
        {"name": "s", "cases": [{"id": "c", "prompt": "p"}, {"id": "c", "prompt": "p"}]},
        {"name": "s", "cases": [{"id": "c", "nope": True}]},
    ],
)
def test_load_suite_invalid_raises(tmp_path: Path, raw: object) -> None:
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(DeltaError) as ei:
        load_suite(path)
    assert ei.value.code == "invalid_suite"


def test_load_suite_missing_or_bad_json(tmp_path: Path) -> None:
    with pytest.raises(DeltaError):
        load_suite(tmp_path / "nope.json")
    path = tmp_path / "suite.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DeltaError):
        load_suite(path)


def test_discover_suites_missing_returns_empty(tmp_path: Path) -> None:
    assert discover_suites(tmp_path) == []


def test_discover_suites_valid_and_corrupt(tmp_path: Path) -> None:
    d = evals_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "suite.json").write_text(json.dumps(_VALID), encoding="utf-8")
    suites = discover_suites(tmp_path)
    assert len(suites) == 1 and suites[0].name == "custom"
    # 损坏套件静默跳过（list 不炸；显式 --suite 才报错）
    (d / "suite.json").write_text("{broken", encoding="utf-8")
    assert discover_suites(tmp_path) == []


def test_eval_suite_dataclass() -> None:
    s = EvalSuite(name="x", cases=builtin_core().cases)
    assert s.path is None and len(s.cases) == 5
