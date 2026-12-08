"""用量报告与分级告警测试（T13 验收③）。

聚合手算一致（真实临时库插数对拍）；today 边界本地时区 0 点；
分级告警每级一次、跨级跳变只发最高级。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from delta_agent_core.context.budget import ALERT_THRESHOLDS, BudgetManager, UsageDelta
from delta_agent_core.session.store import SessionStore
from delta_agent_core.usage import normalize_range, range_start_iso
from delta_agent_shared import Message, UsageSummary


@pytest.fixture
async def seeded(tmp_path) -> SessionStore:  # type: ignore[no-untyped-def]
    """两个项目 × 三个会话（其一软删）+ 预置 usage 行，供手算对拍。"""
    store = await SessionStore.create(tmp_path / "usage.db")
    p1 = await store.create_project("p1", "/tmp/p1")
    p2 = await store.create_project("p2", "/tmp/p2")
    s1 = await store.create_session(p1.id, title="s1")
    s2 = await store.create_session(p2.id, title="s2")
    s3 = await store.create_session(p2.id, title="s3-deleted")
    await store.append_message(s1.id, Message(role="user", content="x"))

    async def add_usage(session_id: str, model: str, tin: int, tout: int, cost: float) -> None:
        await store.append_usage(
            session_id,
            1,
            UsageSummary(input_tokens=tin, output_tokens=tout, cost=cost),
            model=model,
        )

    # usage 行：s1（p1）两行、s2（p2）一行、s3 软删一行
    await add_usage(s1.id, "model-a", 100, 10, 0.10)
    await add_usage(s1.id, "model-b", 200, 20, 0.20)
    await add_usage(s2.id, "model-a", 300, 30, 0.30)
    await add_usage(s3.id, "model-a", 400, 40, 0.40)
    await store.soft_delete("session", s3.id)
    store.fixture_ids = (p1.id, p2.id, s1.id, s2.id, s3.id)  # type: ignore[attr-defined]
    yield store
    await store.close()


async def test_totals_include_soft_deleted(seeded: SessionStore) -> None:
    """聚合总量**计入**软删会话费用：0.10+0.20+0.30+0.40 = 1.00。"""
    from delta_agent_core.usage import UsageStore

    report = await UsageStore(seeded).report("all")
    assert report.totals.cost_usd == pytest.approx(1.00)
    assert report.totals.input_tokens == 1000
    assert report.totals.output_tokens == 100
    assert report.totals.calls == 4


async def test_by_session_excludes_soft_deleted(seeded: SessionStore) -> None:
    """明细**排除**软删会话（s3 不在列）。"""
    from delta_agent_core.usage import UsageStore

    sessions = await UsageStore(seeded).by_session("all")
    ids = {s.session_id for s in sessions}
    assert seeded.fixture_ids[4] not in ids  # type: ignore[attr-defined]
    assert len(sessions) == 2


async def test_by_model_aggregation(seeded: SessionStore) -> None:
    """按模型聚合手算一致（软删会话的 model-a 行也计入）。"""
    from delta_agent_core.usage import UsageStore

    report = await UsageStore(seeded).report("all")
    by_model = dict(report.by_model)
    assert by_model["model-a"].cost_usd == pytest.approx(0.80)
    assert by_model["model-a"].calls == 3
    assert by_model["model-b"].cost_usd == pytest.approx(0.20)


async def test_by_project_aggregation(seeded: SessionStore) -> None:
    from delta_agent_core.usage import UsageStore

    report = await UsageStore(seeded).report("all")
    by_project = dict(report.by_project)
    assert by_project[seeded.fixture_ids[0]].cost_usd == pytest.approx(0.30)  # type: ignore[attr-defined]


async def test_project_filter(seeded: SessionStore) -> None:
    """--project 过滤（过滤后聚合只含该项目，软删规则同口径）。"""
    from delta_agent_core.usage import UsageStore

    report = await UsageStore(seeded).report("all", project_id=seeded.fixture_ids[0])  # type: ignore[attr-defined]
    assert report.totals.cost_usd == pytest.approx(0.30)


async def test_range_7d(seeded: SessionStore) -> None:
    """7d 窗口内的行全部计入（刚插入的数据都在窗口内）。"""
    from delta_agent_core.usage import UsageStore

    report = await UsageStore(seeded).report("7d")
    assert report.totals.calls == 4


async def test_range_today_boundary_is_local_midnight() -> None:
    """today 边界 = 本地时区 0 点换算 UTC。"""
    start = range_start_iso("today")
    assert start is not None
    local_midnight = datetime.now(UTC).astimezone().replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    assert datetime.fromisoformat(start) == local_midnight.astimezone(UTC)
    assert range_start_iso("all") is None


async def test_normalize_range_invalid() -> None:
    assert normalize_range("today") == ("today", False)
    rng, invalid = normalize_range("yesterday")
    assert rng == "all" and invalid is True


async def test_range_boundary_excludes_older_rows(seeded: SessionStore) -> None:
    """边界之外（30d 前的行）不计入聚合。"""
    from delta_agent_core.usage import UsageStore

    old = datetime.now(UTC) - timedelta(days=60)
    await seeded.conn.execute(
        "INSERT INTO usage (session_id, turn, input_tokens, output_tokens, "
        "cost_usd, model, created_at) "
        "VALUES (?, 1, 10, 10, 9.99, 'model-a', ?)",
        (seeded.fixture_ids[0], old.isoformat()),  # type: ignore[attr-defined]
    )
    await seeded.conn.commit()
    report = await UsageStore(seeded).report("30d")
    assert report.totals.cost_usd == pytest.approx(1.00)  # 旧行不计
    report_all = await UsageStore(seeded).report("all")
    assert report_all.totals.cost_usd == pytest.approx(10.99)


def test_take_alert_levels_once() -> None:
    """每级一次：50 → 80 → 100 各发一次，重复判定不再发。"""
    budget = BudgetManager(token_budget=1000, cost_budget=10.0)
    alerts: list[str] = []
    # 45%：无
    budget.record(UsageDelta(input_tokens=450))
    assert budget.take_alert() is None
    # 55%：50 级
    budget.record(UsageDelta(input_tokens=100))
    alert = budget.take_alert()
    assert alert is not None and alert.level == "50"
    alerts.append(alert.level)
    # 65%：仍在 50~80，不再发
    budget.record(UsageDelta(input_tokens=100))
    assert budget.take_alert() is None
    # 85%：80 级
    budget.record(UsageDelta(input_tokens=200))
    alert = budget.take_alert()
    assert alert is not None and alert.level == "80"
    # 耗尽：100 级
    budget.record(UsageDelta(input_tokens=300))
    alert = budget.take_alert()
    assert alert is not None and alert.level == "100"
    assert budget.take_alert() is None
    assert alerts == ["50"]


def test_take_alert_cross_level_jump_only_highest() -> None:
    """跨级跳变只发最高级：0 → 95% 只发 80 级。"""
    budget = BudgetManager(token_budget=1000, cost_budget=10.0)
    budget.record(UsageDelta(input_tokens=950))
    alert = budget.take_alert()
    assert alert is not None and alert.level == "80"


def test_take_alert_cost_dimension() -> None:
    """cost 维度同样驱动分级。"""
    budget = BudgetManager(token_budget=10_000_000, cost_budget=10.0)
    budget.record(UsageDelta(cost=6.0))
    alert = budget.take_alert()
    assert alert is not None and alert.level == "50"


def test_thresholds_table() -> None:
    assert ALERT_THRESHOLDS == ((0.5, "50"), (0.8, "80"), (1.0, "100"))
