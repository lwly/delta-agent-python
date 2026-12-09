"""Evals 报告：多 Provider 横评表格 + Markdown 输出 + 基线保存/回归对比（T15，P1-22）。

多 Provider 横评：``--provider a,b,c`` 同套件逐 Provider 运行 → 对比表 +
综合最优标注（通过数最多者，并列全标）。
基线口径：``baseline.json`` 存逐用例通过状态；``--check`` 逐用例对比——
通过→失败即回归（供 CI 拦截，退出码 1 由命令层转换）；改进/新增/移除分别标注。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .runner import CaseResult
from .suites import EvalSuite

Results = dict[str, list[CaseResult]]  # provider → 各用例结果


def _pass_counts(results: Results) -> dict[str, int]:
    return {provider: sum(1 for r in rs if r.passed) for provider, rs in results.items()}


def best_providers(results: Results) -> list[str]:
    """综合最优 Provider（通过数并列最多，可能多个）。"""
    counts = _pass_counts(results)
    if not counts:
        return []
    top = max(counts.values())
    return sorted(p for p, c in counts.items() if c == top)


def render_report(
    suite: EvalSuite,
    results: Results,
    *,
    console: Console | None = None,
    markdown: bool = False,
) -> None:
    """渲染横评报告：每用例一行 × 每 Provider 一列（✓/✗）+ 汇总行 + 最优标注。"""
    providers = list(results.keys())
    counts = _pass_counts(results)
    best = set(best_providers(results))

    table = Table(title=f"Evals 报告：{suite.name}（用例 {len(suite.cases)} 条）")
    table.add_column("用例")
    table.add_column("标签")
    for provider in providers:
        suffix = " ★" if provider in best else ""
        table.add_column(f"{provider}{suffix}", justify="center")
    case_map = {r.case.id: r for rs in results.values() for r in rs}
    for case in suite.cases:
        row: list[str] = [case.id, ",".join(case.tags) or "-"]
        for _provider in providers:
            r = case_map.get(case.id)
            row.append("✓" if r is not None and r.passed else "✗")
        table.add_row(*row)
    summary: list[str] = [f"{len(suite.cases)} 用例"]
    for provider in providers:
        summary.append(f"{counts[provider]} 通过")
    table.add_section()
    table.add_row("汇总", *summary)
    (console or Console()).print(table)


def render_markdown(suite: EvalSuite, results: Results) -> str:
    """同一报告的 Markdown 形态（``--output`` 落盘用）。"""
    providers = list(results.keys())
    counts = _pass_counts(results)
    best = set(best_providers(results))
    lines: list[str] = [f"# Evals 报告：{suite.name}", ""]
    header = "| 用例 | " + " | ".join(
        f"{p}{' ★' if p in best else ''}" for p in providers
    ) + " |"
    lines += [header, "|" + "---|" * (len(providers) + 1)]
    case_map = {r.case.id: r for rs in results.values() for r in rs}
    for case in suite.cases:
        cells = ["✓" if case_map.get(case.id) is not None and case_map[case.id].passed else "✗"
                 for _ in providers]
        lines.append(f"| {case.id} | " + " | ".join(cells) + " |")
    lines.append(
        "| 汇总 | " + " | ".join(f"{counts[p]}/{len(suite.cases)}" for p in providers) + " |"
    )
    return "\n".join(lines) + "\n"


# ── 基线：保存 / 回归对比 ─────────────────────────────────────────────────────

@dataclass
class BaselineDiff:
    """``--check`` 对比结果（regressions 非空 → 退出码 1）。"""

    regressions: list[str] = field(default_factory=list)
    improved: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def has_regression(self) -> bool:
        return bool(self.regressions)


def save_baseline(suite: EvalSuite, results: list[CaseResult], path: Path) -> None:
    """基线落盘：逐用例通过状态（父目录自动创建）。"""
    payload = {
        "suite": suite.name,
        "savedAt": datetime.now(UTC).isoformat(),
        "cases": {r.case.id: {"passed": r.passed, "status": r.status} for r in results},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_baseline(path: Path) -> dict[str, dict[str, object]]:
    """读取基线 cases 映射（文件缺失/损坏抛 DeltaError，由命令层转退出码 1）。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise FileNotFoundError(f"基线文件不存在: {path}（先 --save 生成）") from exc
    except ValueError as exc:
        raise ValueError(f"基线 JSON 解析失败: {exc}") from exc
    cases = raw.get("cases") if isinstance(raw, dict) else None
    if not isinstance(cases, dict):
        raise ValueError("基线结构非法：cases 须为对象")
    return cases


def compare_baseline(
    baseline: dict[str, dict[str, object]], results: list[CaseResult]
) -> BaselineDiff:
    """逐用例对比：通过→失败=回归；失败→通过=改进；新增/移除分别标注。"""
    diff = BaselineDiff()
    current = {r.case.id: r for r in results}
    for case_id, rec in baseline.items():
        passed = bool(rec.get("passed")) if isinstance(rec, dict) else False
        r = current.get(case_id)
        if r is None:
            diff.removed.append(case_id)
        elif passed and not r.passed:
            diff.regressions.append(case_id)
        elif not passed and r.passed:
            diff.improved.append(case_id)
    diff.added = [cid for cid in current if cid not in baseline]
    return diff


__all__ = [
    "BaselineDiff",
    "best_providers",
    "compare_baseline",
    "load_baseline",
    "render_markdown",
    "render_report",
    "save_baseline",
]
