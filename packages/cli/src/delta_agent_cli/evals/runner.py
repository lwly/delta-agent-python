"""Evals 运行器（T15，P1-22）：复用 headless 内核逐用例隔离运行。

隔离口径：每个用例独立 SessionService + 独立会话——预算（N13 会话级）、
权限状态、会话历史互不串扰；confirm 通道缺省（headless fail-safe 自动拒绝）。
"""

from __future__ import annotations

from dataclasses import dataclass

from delta_agent_shared import DeltaError

from ..headless import HeadlessReport, run_headless_report
from ..runtime import RunOptions, create_service
from .checks import CheckOutcome, EvalCase, evaluate_case
from .suites import EvalSuite


@dataclass
class CaseResult:
    """单用例运行结果（报告 + 判分）。"""

    case: EvalCase
    exit_code: int
    report: HeadlessReport
    outcomes: list[CheckOutcome]

    @property
    def passed(self) -> bool:
        return bool(self.outcomes) and all(o.passed for o in self.outcomes)

    @property
    def status(self) -> str:
        return self.report.status


async def run_case(case: EvalCase, opts: RunOptions) -> CaseResult:
    """独立服务 + 独立会话运行单用例并判分。

    配置/Provider 解析失败抛 DeltaError（命令层转退出码 1）；单用例运行失败
    不抛——失败本身就是判分输入（completed check 不通过）。
    """
    service = await create_service(opts, confirm=None)
    try:
        project_id = await service.ensure_project(opts.project_root)
        handle = await service.open_session(project_id)
        exit_code, report = await run_headless_report(service, handle, case.prompt)
    finally:
        await service.close()
    return CaseResult(case=case, exit_code=exit_code, report=report,
                      outcomes=evaluate_case(case, report))


async def run_suite(suite: EvalSuite, opts: RunOptions) -> list[CaseResult]:
    """顺序运行整套用例（用例间互不感知；中途 DeltaError 上抛中断整批）。"""
    results: list[CaseResult] = []
    for case in suite.cases:
        results.append(await run_case(case, opts))
    return results


def filter_cases(
    suite: EvalSuite, only: str | None = None, tag: str | None = None
) -> list[EvalCase]:
    """``--only <case_id>`` / ``--tag <tag>`` 用例过滤（同时给出时取交集语义）。"""
    cases = suite.cases
    if only:
        wanted = {x.strip() for x in only.split(",")}
        missing = wanted - {c.id for c in cases}
        if missing:
            raise DeltaError(
                f"--only 指定的用例不存在: {', '.join(sorted(missing))}", code="invalid_case"
            )
        cases = [c for c in cases if c.id in wanted]
    if tag:
        cases = [c for c in cases if tag in c.tags]
    return cases


__all__ = ["CaseResult", "filter_cases", "run_case", "run_suite"]
