"""evals 子包（T15，P1-22）：确定性判分 / 套件 / 运行器 / 报告与基线。"""

from .checks import CheckKind, CheckOutcome, EvalCase, evaluate_case
from .report import (
    BaselineDiff,
    best_providers,
    compare_baseline,
    load_baseline,
    render_markdown,
    render_report,
    save_baseline,
)
from .runner import CaseResult, filter_cases, run_case, run_suite
from .suites import (
    EvalSuite,
    baseline_path,
    builtin_core,
    discover_suites,
    evals_dir,
    load_suite,
)

__all__ = [
    "BaselineDiff",
    "CaseResult",
    "CheckKind",
    "CheckOutcome",
    "EvalCase",
    "EvalSuite",
    "baseline_path",
    "best_providers",
    "builtin_core",
    "compare_baseline",
    "discover_suites",
    "evals_dir",
    "evaluate_case",
    "filter_cases",
    "load_baseline",
    "load_suite",
    "render_markdown",
    "render_report",
    "run_case",
    "run_suite",
    "save_baseline",
]
