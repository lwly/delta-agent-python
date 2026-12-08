"""cron 表达式解析测试（T13 验收①：parse 15 例口径）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from delta_agent_core.cron.parse import CronParseError, matches, next_run, parse_cron


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_simple_minute() -> None:
    expr = parse_cron("30 * * * *")
    assert expr.minutes == frozenset({30})


def test_wildcard_sets() -> None:
    expr = parse_cron("* * * * *")
    assert expr.minutes is not None and len(expr.minutes) == 60
    assert expr.doms is None and expr.dows is None


def test_list_and_range() -> None:
    expr = parse_cron("0,15,30 9-11 * * *")
    assert expr.minutes == frozenset({0, 15, 30})
    assert expr.hours == frozenset({9, 10, 11})


def test_step() -> None:
    expr = parse_cron("*/15 * * * *")
    assert expr.minutes == frozenset({0, 15, 30, 45})


def test_step_with_start() -> None:
    expr = parse_cron("10/20 * * * *")
    assert expr.minutes == frozenset({10, 30, 50})


def test_month_names() -> None:
    expr = parse_cron("0 0 * JAN,MAR *")
    assert expr.months == frozenset({1, 3})


def test_dow_names_and_7() -> None:
    expr = parse_cron("0 0 * * SUN")
    assert expr.dows == frozenset({0})
    expr7 = parse_cron("0 0 * * 7")
    assert expr7.dows == frozenset({0})


def test_alias_daily() -> None:
    expr = parse_cron("@daily")
    assert expr.source == "0 0 * * *"
    assert expr.minutes == frozenset({0}) and expr.hours == frozenset({0})


def test_alias_hourly_and_weekly() -> None:
    assert parse_cron("@hourly").hours == frozenset(range(24))
    assert parse_cron("@weekly").dows == frozenset({0})
    assert parse_cron("@monthly").doms == frozenset({1})
    assert parse_cron("@yearly").months == frozenset({1})


def test_error_empty() -> None:
    with pytest.raises(CronParseError):
        parse_cron("")


def test_error_field_count() -> None:
    with pytest.raises(CronParseError, match="5 个字段"):
        parse_cron("0 0 * *")


def test_error_range_out_of_bounds() -> None:
    with pytest.raises(CronParseError, match="超出范围"):
        parse_cron("61 * * * *")


def test_error_reversed_range() -> None:
    with pytest.raises(CronParseError, match="起点"):
        parse_cron("50-10 * * * *")


def test_error_bad_step() -> None:
    with pytest.raises(CronParseError, match="步进"):
        parse_cron("*/x * * * *")


def test_error_unknown_name() -> None:
    with pytest.raises(CronParseError, match="无法解析"):
        parse_cron("0 0 * * XYZ")


def test_dom_dow_or_semantics() -> None:
    """dom/dow 双受限时 OR：13 号周五 或 任意周五？——vixie 口径：任一命中即触发。"""
    expr = parse_cron("0 0 13 * 5")
    # 2026-07-13 周一（dom 命中，dow=周一）→ OR 命中
    assert matches(expr, dt("2026-07-13T00:00:00+00:00"))
    # 2026-07-17 周五（dow 命中，dom 不命中）→ OR 命中
    assert matches(expr, dt("2026-07-17T00:00:00+00:00"))
    # 2026-07-14 周二 → 都不命中
    assert not matches(expr, dt("2026-07-14T00:00:00+00:00"))


def test_dom_only_and_semantics() -> None:
    expr = parse_cron("0 0 13 * *")
    assert matches(expr, dt("2026-07-13T00:00:00+00:00"))
    assert not matches(expr, dt("2026-07-17T00:00:00+00:00"))


def test_next_run_minute_granularity() -> None:
    expr = parse_cron("*/15 * * * *")
    nxt = next_run(expr, dt("2026-12-08T10:07:00+00:00"))
    assert nxt == dt("2026-12-08T10:15:00+00:00")


def test_next_run_skips_nonmatching_days() -> None:
    expr = parse_cron("0 0 13 * 5")  # OR：13 号或周五
    # 2026-12-08 周二 → 下一次 = 12-11 周五
    nxt = next_run(expr, dt("2026-12-08T10:00:00+00:00"))
    assert nxt == dt("2026-12-11T00:00:00+00:00")


def test_next_run_strictly_after() -> None:
    expr = parse_cron("0 * * * *")
    nxt = next_run(expr, dt("2026-12-08T10:00:00+00:00"))
    assert nxt == dt("2026-12-08T11:00:00+00:00")


def test_next_run_month_jump() -> None:
    expr = parse_cron("0 0 1 * *")
    nxt = next_run(expr, dt("2026-01-31T23:59:00+00:00"))
    assert nxt == dt("2026-02-01T00:00:00+00:00")


def test_next_run_yearly_alias() -> None:
    expr = parse_cron("@yearly")
    nxt = next_run(expr, dt("2026-06-01T00:00:00+00:00"))
    assert nxt == dt("2027-01-01T00:00:00+00:00")


def test_next_run_utc_now_helper() -> None:
    from delta_agent_core.cron.parse import utc_now

    assert utc_now().tzinfo is UTC
