"""build_router_ledger 单测（T10 验收 3：4k token 预算裁剪，needs_decision/interrupt 永不裁）。"""

from __future__ import annotations

from delta_agent_core.router.ledger import LEDGER_TOKEN_BUDGET, build_router_ledger
from delta_agent_core.router.types import InboxItem, WorkerTask


def task(
    status: str, goal: str = "目标", summary: str | None = None, id: str = "wt-1"
) -> WorkerTask:
    return WorkerTask(
        id=id, project_id="p", router_session_id="r", goal=goal, status=status,  # type: ignore[arg-type]
        result_summary=summary,
    )


def item(severity: str, kind: str = "notice", id: int = 1) -> InboxItem:
    return InboxItem(
        id=id, project_id="p", router_session_id="r", severity=severity,  # type: ignore[arg-type]
        payload={"kind": kind},
    )


def test_empty_ledger() -> None:
    assert build_router_ledger([], []) == ""


def test_budget_trim_oldest_first() -> None:
    """超预算：普通条目按最旧先丢，保尾注。"""
    big_summary = "S" * 4000  # 每条约 1.3k token
    tasks = [
        task("completed", f"任务{i}", summary=big_summary, id=f"wt-{i}") for i in range(10)
    ]
    ledger = build_router_ledger(tasks, [], budget_tokens=LEDGER_TOKEN_BUDGET)
    assert "已省略" in ledger
    # 最新的条目保留
    assert "任务9" in ledger


def test_needs_decision_never_trimmed() -> None:
    """needs_decision 任务即使超出预算也保留（裁决链路不能断）。"""
    big_summary = "S" * 4000
    tasks = [
        task("completed", f"普通{i}", summary=big_summary, id=f"wt-n{i}") for i in range(8)
    ]
    decision_task = task("needs_decision", "待裁决任务", summary=big_summary, id="wt-decision")
    ledger = build_router_ledger([*tasks, decision_task], [], budget_tokens=100)
    assert "#wt-decis" in ledger  # id 在台账行中截断为 8 字符
    assert "待裁决任务" in ledger


def test_interrupt_inbox_never_trimmed() -> None:
    """interrupt 信箱条目永不裁；batch 条目可裁。"""
    interrupts = [item("interrupt", "watchdog_l2", id=100 + i) for i in range(2)]
    batch = [item("batch", f"notice-{i}", id=i) for i in range(50)]
    ledger = build_router_ledger([], [*batch, *interrupts], budget_tokens=100)
    assert "watchdog_l2" in ledger
    assert "inbox:interrupt" in ledger


def test_normal_entries_yield_to_protected() -> None:
    """保护条目占满预算时普通条目全部让位。"""
    big = "X" * 6000
    ledger = build_router_ledger(
        [task("completed", "普通", summary=big), task("needs_decision", "裁决", summary=big)],
        [],
        budget_tokens=100,
    )
    assert "裁决" in ledger


def test_ledger_under_budget_keeps_all() -> None:
    tasks = [
        task("queued", f"小任务{i}", id=f"wt-{i}") for i in range(5)
    ]
    ledger = build_router_ledger(tasks, [], budget_tokens=LEDGER_TOKEN_BUDGET)
    assert "已省略" not in ledger
    for i in range(5):
        assert f"小任务{i}" in ledger
