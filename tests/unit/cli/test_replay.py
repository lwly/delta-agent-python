"""T08 P1-05 replay 单测：split_tasks 按 user 消息切分任务边界。"""

from __future__ import annotations

from delta_agent_cli.commands.replay import TaskSegment, split_tasks
from delta_agent_shared import Message


def msg(role: str, content: str) -> Message:
    return Message(role=role, content=content)  # type: ignore[arg-type]


def test_split_tasks_basic_boundaries() -> None:
    """两条 user 消息切两个任务段，中间 assistant/tool 归属前一段。"""
    messages = [
        msg("user", "任务一"),
        msg("assistant", "好的"),
        msg("tool", "tool result"),
        msg("user", "任务二"),
        msg("assistant", "完成"),
    ]
    segs = split_tasks(messages)
    assert [s.user_text for s in segs] == ["任务一", "任务二"]
    assert [m.role for m in segs[0].events] == ["assistant", "tool"]
    assert [m.role for m in segs[1].events] == ["assistant"]


def test_split_tasks_leading_non_user_ignored() -> None:
    """首条消息前若无 user 开头，其前缀消息不入任何段（无边界可归属）。"""
    messages = [
        msg("assistant", "开场白"),
        msg("user", "唯一任务"),
    ]
    segs = split_tasks(messages)
    assert len(segs) == 1
    assert segs[0].user_text == "唯一任务"
    assert segs[0].events == []


def test_split_tasks_consecutive_user_messages() -> None:
    """相邻两条 user 消息：前段 events 为空，无消息被吞并。"""
    segs = split_tasks([msg("user", "A"), msg("user", "B")])
    assert len(segs) == 2
    assert segs[0].events == []
    assert segs[1].events == []


def test_split_tasks_empty_input() -> None:
    assert split_tasks([]) == []


def test_task_segment_defaults() -> None:
    seg = TaskSegment(user_text="x")
    assert seg.events == []
