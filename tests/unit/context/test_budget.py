"""BudgetManager 单测（T04 验收 3）：预警线 / 耗尽 / 成本与 token 双口径。"""

from __future__ import annotations

from delta_agent_core.context.budget import BudgetManager, UsageDelta
from delta_agent_shared import RunContext


def make_ctx() -> RunContext:
    return RunContext(session_id="s1", project_id="p1", mode="react")


def test_initial_check_ok_no_warn() -> None:
    budget = BudgetManager()
    guard = budget.check(make_ctx())
    assert guard.ok is True
    assert guard.warn is False
    assert guard.used_pct == 0.0


def test_record_accumulates_and_warns() -> None:
    budget = BudgetManager(token_budget=1000, warn_pct=0.8)
    budget.record(UsageDelta(input_tokens=700, output_tokens=120))
    assert budget.used_tokens == 820
    guard = budget.check(make_ctx())
    assert guard.ok is True
    assert guard.warn is True
    assert guard.used_pct == 0.82


def test_token_exhausted() -> None:
    budget = BudgetManager(token_budget=100)
    budget.record(UsageDelta(input_tokens=90, output_tokens=20))
    guard = budget.check(make_ctx())
    assert guard.ok is False
    assert "Token" in guard.message


def test_cost_exhausted() -> None:
    budget = BudgetManager(token_budget=1_000_000, cost_budget=5.0)
    budget.record(UsageDelta(cost=6.0))
    guard = budget.check(make_ctx())
    assert guard.ok is False
    assert "成本" in guard.message


def test_used_pct_takes_max_of_token_and_cost() -> None:
    budget = BudgetManager(token_budget=1000, cost_budget=10.0)
    budget.record(UsageDelta(input_tokens=100, cost=9.0))
    guard = budget.check(make_ctx())
    # token 10% vs cost 90% → 取 90%
    assert guard.used_pct == 0.9
    assert guard.warn is True
