"""用量报告聚合（T13，P1-12）：纯 SQL GROUP BY，只读。

本模块的「报告」指对 usage 表（含 v9 model/created_at 列，T10 提前落地）
的聚合查询，不是实时预算判定（分级告警见 ``context/budget.py`` take_alert）。

口径：

- range：``today``（**本地时区 0 点边界**）/ ``7d`` / ``30d`` / ``all``；
  非法取值归一化为 ``all``（调用方负责回显）；
- created_at 为 UTC ISO 字符串，边界统一折算 UTC ISO 后按字符串比较
  （同构 ``+00:00`` 后缀下字典序等价时序）；
- **软删会话费用计入聚合、明细排除**：summary/by_model/by_project 不过滤
  ``deleted_at``；``by_session`` 明细排除软删会话。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from delta_agent_core.session.store import SessionStore

VALID_RANGES = ("today", "7d", "30d", "all")
Range = Literal["today", "7d", "30d", "all"]


def normalize_range(raw: str) -> tuple[Range, bool]:
    """非法 range 归一化为 ``all``；返回 ``(range, was_invalid)``。"""
    if raw in VALID_RANGES:
        return raw, False  # type: ignore[return-value]
    return "all", True


def range_start_iso(rng: Range, *, now: datetime | None = None) -> str | None:
    """range 起始边界（UTC ISO）；``all`` 返回 None（不过滤）。

    ``today`` 边界 = **本地时区当日 0 点**（换算 UTC）。
    """
    moment = now or datetime.now(UTC)
    if rng == "all":
        return None
    if rng == "today":
        local_midnight = moment.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return local_midnight.astimezone(UTC).isoformat()
    days = 7 if rng == "7d" else 30
    return (moment - timedelta(days=days)).isoformat()


@dataclass
class UsageTotals:
    """一组聚合总量。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "calls": self.calls,
        }


@dataclass
class SessionUsage:
    """单会话用量明细。"""

    session_id: str
    project_id: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    calls: int

    def to_dict(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "project_id": self.project_id,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "calls": self.calls,
        }


@dataclass
class UsageReport:
    """一次聚合报告（summary + 按模型/项目/会话三个维度）。"""

    range: Range
    totals: UsageTotals = field(default_factory=UsageTotals)
    by_model: list[tuple[str, UsageTotals]] = field(default_factory=list)
    by_project: list[tuple[str, UsageTotals]] = field(default_factory=list)
    sessions: list[SessionUsage] = field(default_factory=list)


class UsageStore:
    """usage 表聚合查询（只读；复用 SessionStore 的连接）。"""

    def __init__(self, store: SessionStore) -> None:
        self.conn = store.conn

    async def _totals(
        self,
        where: str,
        params: tuple[object, ...],
        select: str,
        group_by: str | None = None,
    ) -> tuple[UsageTotals, list[tuple[str, UsageTotals]]]:
        sql = f"SELECT {select} FROM usage u {where}"
        if group_by:
            sql += f" GROUP BY {group_by} ORDER BY SUM(u.cost_usd) DESC, SUM(u.input_tokens + u.output_tokens) DESC"  # noqa: E501
        totals = UsageTotals()
        rows: list[tuple[str, UsageTotals]] = []

        def _bucket(tin: Any, tout: Any, cost: Any, calls: Any) -> UsageTotals:
            # 空表 SUM 返回 NULL → 归零
            return UsageTotals(
                input_tokens=int(tin or 0),
                output_tokens=int(tout or 0),
                cost_usd=float(cost or 0.0),
                calls=int(calls or 0),
            )

        async with self.conn.execute(sql, params) as cur:
            async for row in cur:
                if group_by:
                    rows.append((str(row[0]), _bucket(row[1], row[2], row[3], row[4])))
                else:
                    totals = _bucket(row[0], row[1], row[2], row[3])
        return totals, rows

    async def report(
        self,
        rng: Range = "all",
        *,
        project_id: str | None = None,
        session_limit: int = 50,
    ) -> UsageReport:
        """聚合报告：总量（含软删会话）+ 按模型/项目 + 会话明细（排除软删）。"""
        start = range_start_iso(rng)
        conds: list[str] = []
        params: list[object] = []
        if start is not None:
            conds.append("u.created_at >= ?")
            params.append(start)
        if project_id is not None:
            conds.append(
                "EXISTS (SELECT 1 FROM sessions s "
                "WHERE s.id = u.session_id AND s.project_id = ?)"
            )
            params.append(project_id)
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        agg = "SUM(u.input_tokens), SUM(u.output_tokens), SUM(u.cost_usd), COUNT(*)"

        totals, _ = await self._totals(where, tuple(params), agg)
        _, by_model = await self._totals(
            where, tuple(params), "u.model, " + agg, group_by="u.model"
        )
        # 按项目聚合需要 JOIN sessions；指定了 project_id 时维度退化（单一项目），跳过
        by_project: list[tuple[str, UsageTotals]] = []
        if project_id is None:
            # 项目维度需 JOIN sessions（_totals 仅含 usage 表），单独查询
            sql = (
                f"SELECT s.project_id, {agg} FROM usage u "
                "JOIN sessions s ON s.id = u.session_id "
                f"{where} GROUP BY s.project_id ORDER BY SUM(u.cost_usd) DESC"
            )
            async with self.conn.execute(sql, tuple(params)) as cur:
                async for row in cur:
                    pid, tin, tout, cost, calls = row
                    by_project.append(
                        (
                            str(pid),
                            UsageTotals(
                                input_tokens=int(tin),
                                output_tokens=int(tout),
                                cost_usd=float(cost),
                                calls=int(calls),
                            ),
                        )
                    )

        sessions = await self.by_session(rng, project_id=project_id, limit=session_limit)
        return UsageReport(
            range=rng,
            totals=totals,
            by_model=by_model,
            by_project=by_project,
            sessions=sessions,
        )

    async def by_session(
        self,
        rng: Range = "all",
        *,
        project_id: str | None = None,
        limit: int = 50,
    ) -> list[SessionUsage]:
        """会话级明细（**排除软删会话**；软删会话的费用仍计入 summary 总量）。"""
        conds = ["s.deleted_at IS NULL"]
        params: list[object] = []
        start = range_start_iso(rng)
        if start is not None:
            conds.append("u.created_at >= ?")
            params.append(start)
        if project_id is not None:
            conds.append("s.project_id = ?")
            params.append(project_id)
        sql = (
            "SELECT u.session_id, s.project_id, SUM(u.input_tokens), "
            "SUM(u.output_tokens), SUM(u.cost_usd), COUNT(*) "
            "FROM usage u JOIN sessions s ON s.id = u.session_id "
            f"WHERE {' AND '.join(conds)} "
            "GROUP BY u.session_id, s.project_id "
            "ORDER BY SUM(u.cost_usd) DESC, SUM(u.input_tokens + u.output_tokens) DESC "
            "LIMIT ?"
        )
        params.append(limit)
        out: list[SessionUsage] = []
        async with self.conn.execute(sql, tuple(params)) as cur:
            async for row in cur:
                sid, pid, tin, tout, cost, calls = row
                out.append(
                    SessionUsage(
                        session_id=str(sid),
                        project_id=str(pid),
                        input_tokens=int(tin or 0),
                        output_tokens=int(tout or 0),
                        cost_usd=float(cost or 0.0),
                        calls=int(calls or 0),
                    )
                )
        return out


__all__ = [
    "VALID_RANGES",
    "Range",
    "SessionUsage",
    "UsageReport",
    "UsageTotals",
    "UsageStore",
    "normalize_range",
    "range_start_iso",
]
