"""``delta-py evals``：评测套件 list/run/baseline（T15，P1-22）。

判分全部确定性（无 LLM 评审）；``baseline --check`` 在出现「通过→失败」回归时
退出码 1，供 CI 拦截。套件落 ``<root>/.delta-py/evals/``（隔离红线）。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Annotated

import typer

from delta_agent_shared import DeltaError

from ..evals.report import (
    compare_baseline,
    load_baseline,
    render_markdown,
    render_report,
    save_baseline,
)
from ..evals.runner import CaseResult, filter_cases, run_case, run_suite
from ..evals.suites import (
    EvalSuite,
    baseline_path,
    builtin_core,
    discover_suites,
    load_suite,
)
from ..runtime import RunOptions

evals_app = typer.Typer(help="Evals 评测（builtin-core / 自定义 JSON 套件）")

BUILTIN_NAME = "builtin-core"


def _err_message(exc: Exception) -> str:
    return exc.message if isinstance(exc, DeltaError) else str(exc)


def _resolve_suite(suite: str) -> EvalSuite:
    """--suite 解析：builtin-core 内置基准；其余按路径或项目级 suite.json 名称。"""
    if suite == BUILTIN_NAME:
        return builtin_core()
    path = Path(suite)
    if path.suffix == ".json":
        return load_suite(path)
    for candidate in discover_suites(Path.cwd()):
        if candidate.name == suite:
            return candidate
    raise DeltaError(
        f"套件不存在: {suite}（builtin-core 或 .delta-py/evals/suite.json）", code="invalid_suite"
    )


def _split_providers(provider: str | None) -> list[str | None]:
    """``--provider a,b`` → 多 Provider 横评；空串/None = 配置链默认。"""
    if not provider:
        return [None]
    return [p.strip() or None for p in provider.split(",")]


def _run_opts(
    provider: str | None, model: str | None, permission: str, max_turns: int
) -> RunOptions:
    return RunOptions(
        provider=provider,
        model=model or "",
        permission=permission if permission in ("plan", "default", "yolo") else "default",
        max_turns=max_turns,
        project_root=os.getcwd(),
        interactive=False,
    )


async def _run_matrix(
    suite: EvalSuite,
    providers: list[str | None],
    model: str | None,
    permission: str,
    max_turns: int,
    only: str | None,
    tag: str | None,
) -> dict[str, list[CaseResult]]:
    results: dict[str, list[CaseResult]] = {}
    for provider in providers:
        opts = _run_opts(provider, model, permission, max_turns)
        results[provider or "(default)"] = [
            await run_case(case, opts) for case in filter_cases(suite, only=only, tag=tag)
        ]
    return results


@evals_app.command("list")
def list_cmd() -> None:
    """列出可用套件（内置基准 + 项目级发现的套件）。"""
    core = builtin_core()
    typer.echo(f"{core.name}（内置基准，{len(core.cases)} 用例）")
    for case in core.cases:
        tags = ",".join(case.tags) or "-"
        typer.echo(f"  {case.id:<14} [{tags}]")
    for suite in discover_suites(Path.cwd()):
        typer.echo(f"{suite.name}（{suite.path}，{len(suite.cases)} 用例）")
        for case in suite.cases:
            typer.echo(f"  {case.id:<14} [{','.join(case.tags) or '-'}]")


@evals_app.command("run")
def run_cmd(
    suite: Annotated[str, typer.Option("--suite", help="套件名或 JSON 路径")] = BUILTIN_NAME,
    provider: Annotated[
        str | None, typer.Option("--provider", help="Provider id（逗号分隔做多 Provider 横评）")
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="模型名")] = None,
    permission: Annotated[str, typer.Option("--permission", help="权限档三选一")] = "default",
    max_turns: Annotated[int, typer.Option("--max-turns", help="每用例轮次上限")] = 20,
    only: Annotated[
        str | None, typer.Option("--only", help="仅运行指定用例 id（逗号分隔）")
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="仅运行指定标签用例")] = None,
    output: Annotated[str | None, typer.Option("--output", help="Markdown 报告落盘路径")] = None,
) -> None:
    """运行评测套件并输出对比报告（多 Provider 时自动标注综合最优）。"""
    try:
        suite_obj = _resolve_suite(suite)
        cases = filter_cases(suite_obj, only=only, tag=tag)
        suite_obj = EvalSuite(name=suite_obj.name, cases=cases, path=suite_obj.path)
        results = asyncio.run(
            _run_matrix(suite_obj, _split_providers(provider), model, permission, max_turns,
                        only, tag)
        )
    except DeltaError as exc:
        typer.echo(_err_message(exc), err=True)
        raise typer.Exit(1) from None
    render_report(suite_obj, results)
    total = sum(len(rs) for rs in results.values())
    passed = sum(1 for rs in results.values() for r in rs if r.passed)
    typer.echo(f"通过 {passed}/{total}")
    if output:
        md = render_markdown(suite_obj, results)
        Path(output).write_text(md, encoding="utf-8")
        typer.echo(f"Markdown 报告已写入 {output}")


@evals_app.command("baseline")
def baseline_cmd(
    suite: Annotated[str, typer.Option("--suite", help="套件名或 JSON 路径")] = BUILTIN_NAME,
    provider: Annotated[str | None, typer.Option("--provider", help="Provider id")] = None,
    model: Annotated[str | None, typer.Option("--model", help="模型名")] = None,
    permission: Annotated[str, typer.Option("--permission", help="权限档三选一")] = "default",
    max_turns: Annotated[int, typer.Option("--max-turns", help="每用例轮次上限")] = 20,
    only: Annotated[
        str | None, typer.Option("--only", help="仅运行指定用例 id（逗号分隔）")
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="仅运行指定标签用例")] = None,
    save: Annotated[bool, typer.Option("--save", help="运行结果保存为基线")] = False,
    check: Annotated[bool, typer.Option("--check", help="与基线对比（回归退出码 1）")] = False,
) -> None:
    """基线管理：缺省打印逐用例结果；--save 落基线；--check 回归拦截（退出码 1）。"""
    try:
        suite_obj = _resolve_suite(suite)
        cases = filter_cases(suite_obj, only=only, tag=tag)
        filtered = EvalSuite(name=suite_obj.name, cases=cases, path=suite_obj.path)
        opts = _run_opts(provider, model, permission, max_turns)
        results = asyncio.run(run_suite(filtered, opts))
    except DeltaError as exc:
        typer.echo(_err_message(exc), err=True)
        raise typer.Exit(1) from None

    base_path = baseline_path(Path.cwd())
    if save:
        save_baseline(filtered, results, base_path)
        typer.echo(f"基线已保存：{base_path}（{len(results)} 用例）")
        return
    if check:
        try:
            baseline = load_baseline(base_path)
        except (FileNotFoundError, ValueError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from None
        diff = compare_baseline(baseline, results)
        for case_id in diff.regressions:
            typer.echo(f"回归 ✗ {case_id}（基线通过 → 本次失败）")
        for case_id in diff.improved:
            typer.echo(f"改进 ✓ {case_id}（基线失败 → 本次通过）")
        for case_id in diff.added:
            typer.echo(f"新增 + {case_id}")
        for case_id in diff.removed:
            typer.echo(f"移除 - {case_id}")
        if diff.has_regression:
            typer.echo(f"检测到 {len(diff.regressions)} 条回归", err=True)
            raise typer.Exit(1)
        typer.echo("无回归")
        return
    for r in results:
        mark = "✓" if r.passed else "✗"
        failed = [f"{o.kind}" for o in r.outcomes if not o.passed]
        detail = f"（{'、'.join(failed)}）" if failed else ""
        typer.echo(f"{mark} {r.case.id} status={r.status}{detail}")
    passed_n = sum(1 for r in results if r.passed)
    typer.echo(f"通过 {passed_n}/{len(results)}")


__all__ = ["evals_app"]
