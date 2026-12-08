"""``delta-py usage``：用量费用报告（T13，P1-12）。

本模块的「usage 命令」指对 usage 表的聚合报告展示，不是预算配置。
非法 ``--range`` 归一化为 ``all`` 并回显。
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

import typer

from delta_agent_core.usage import UsageStore, normalize_range
from delta_agent_shared import ConfigDirs


def usage(
    range: Annotated[str, typer.Option("--range", help="today/7d/30d/all")] = "all",
    project: Annotated[str | None, typer.Option("--project", help="项目 id")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="JSON 输出")] = False,
) -> None:
    """用量费用报告（聚合总量 + 按模型/项目 + 会话明细）。"""
    rng, invalid = normalize_range(range)
    if invalid:
        typer.echo(f"非法 range {range!r}，已归一化为 all", err=True)

    async def _run() -> str:
        from delta_agent_core.session.store import SessionStore

        store = await SessionStore.create(ConfigDirs.db_path())
        try:
            report = await UsageStore(store).report(rng, project_id=project)
            if json_output:
                return json.dumps(_report_dict(report), ensure_ascii=False, indent=2)
            lines = [
                f"range={report.range}  "
                f"tokens(in/out)={report.totals.input_tokens}/{report.totals.output_tokens}  "
                f"cost_usd={report.totals.cost_usd:.4f}  calls={report.totals.calls}"
            ]
            if report.by_model:
                lines.append("按模型：")
                for model, t in report.by_model:
                    lines.append(f"  {model or '-'}: cost={t.cost_usd:.4f} calls={t.calls}")
            if report.by_project:
                lines.append("按项目：")
                for pid, t in report.by_project:
                    lines.append(f"  {pid}: cost={t.cost_usd:.4f} calls={t.calls}")
            if report.sessions:
                lines.append("会话明细（软删会话不在此列，费用已计入总量）：")
                for s in report.sessions:
                    lines.append(
                        f"  {s.session_id[:8]} project={s.project_id[:8]} "
                        f"cost={s.cost_usd:.4f} in={s.input_tokens} out={s.output_tokens}"
                    )
            return "\n".join(lines)
        finally:
            await store.close()

    typer.echo(asyncio.run(_run()))


def _report_dict(report) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return {
        "range": report.range,
        "totals": report.totals.to_dict(),
        "by_model": [{"model": m, **t.to_dict()} for m, t in report.by_model],
        "by_project": [{"project_id": p, **t.to_dict()} for p, t in report.by_project],
        "sessions": [s.to_dict() for s in report.sessions],
    }


__all__ = ["usage"]
