"""Router 台账：worker_tasks 摘要 + 未送达信箱的 4k token 预算裁剪（T10，P1-16）。

本模块的「台账」指每次 Router 轮前注入的委派任务全景摘要（供 Router 决定
下一步委派/收口），不是审计日志。裁剪规则：

- 预算 4k token（count_tokens_of 口径，与预算/压缩同源）；
- ``needs_decision`` 任务与 ``interrupt`` 信箱条目**永不裁**（裁决链路不能断）；
- 其余条目超预算时从最旧开始丢弃，保尾注「已省略 N 条」。
"""

from __future__ import annotations

from ..llm.provider import count_tokens_of
from .types import InboxItem, WorkerTask

#: 台账 token 预算（F-58 口径）
LEDGER_TOKEN_BUDGET = 4000


def _task_line(task: WorkerTask) -> str:
    parts = [f"[{task.status}] #{task.id[:8]} {task.goal}"]
    if task.executor:
        parts.append(f"(executor={task.executor}, attempt={task.attempt})")
    else:
        parts.append(f"(attempt={task.attempt})")
    line = " ".join(parts)
    if task.status == "completed" and task.result_summary:
        line += f"\n  结果: {task.result_summary}"
    if task.status == "failed" and task.failure_kind:
        line += f"\n  失败: {task.failure_kind}"
    if task.status == "needs_decision":
        line += "\n  等待裁决：请用 task_status 查看详情并重新委派或调整"
    return line


def _inbox_line(item: InboxItem) -> str:
    kind = item.payload.get("kind", "notice")
    base = f"[inbox:{item.severity}] {kind}"
    detail = {k: v for k, v in item.payload.items() if k != "kind"}
    return f"{base} {detail}" if detail else base


def build_router_ledger(
    tasks: list[WorkerTask],
    inbox: list[InboxItem],
    *,
    budget_tokens: int = LEDGER_TOKEN_BUDGET,
) -> str:
    """构造 Router 台账文本（4k token 预算；needs_decision/interrupt 永不裁）。

    超预算时按「最旧先丢」裁剪普通条目；被保护条目（needs_decision 任务、
    interrupt 信箱）始终保留，必要时普通条目全部让位。
    """
    if not tasks and not inbox:
        return ""
    protected_tasks = [t for t in tasks if t.status == "needs_decision"]
    normal_tasks = [t for t in tasks if t.status != "needs_decision"]
    protected_inbox = [i for i in inbox if i.is_interrupt]
    normal_inbox = [i for i in inbox if not i.is_interrupt]

    # 保护条目永远保留（即使超出预算——裁决链路不能断）
    kept = [(t.id, _task_line(t)) for t in protected_tasks] + [
        (f"inbox:{i.id}", _inbox_line(i)) for i in protected_inbox
    ]
    normal = [(t.id, _task_line(t)) for t in normal_tasks] + [
        (f"inbox:{i.id}", _inbox_line(i)) for i in normal_inbox
    ]
    # 从最新往回收纳，装不下的剩余条目（更旧的）按「最旧先丢」全部省略
    used = count_tokens_of("\n".join(line for _, line in kept)) if kept else 0
    kept_normal_rev: list[tuple[str, str]] = []
    for key, line in reversed(normal):
        cost = count_tokens_of(line) + 1
        if used + cost > budget_tokens:
            break
        used += cost
        kept_normal_rev.append((key, line))
    kept.extend(reversed(kept_normal_rev))
    omitted = len(normal) - len(kept_normal_rev)

    lines: list[str] = ["[委派台账]"]
    lines.extend(line for _, line in kept)
    if omitted:
        lines.append(f"（台账超预算，已省略最旧 {omitted} 条普通条目）")
    return "\n".join(lines)


__all__ = ["LEDGER_TOKEN_BUDGET", "build_router_ledger"]
