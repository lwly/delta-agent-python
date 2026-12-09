"""diff 渲染（T15，P1-19）：FileChangeStore 快照 → 终端彩色 diff。

本模块的「diff 渲染」指的是把文件变更快照渲染成彩色 compact diff，
不是 diff 计算本身（``delta_agent_core.diff``）。

数据口径（决策口径）：tool_result 时取 FileChangeStore 最新快照——按
``path + tool`` 匹配、排除已回滚；不匹配 / 单侧 >2000 行 / 快照缺失一律
静默降级（返回 None，调用方回退原始输出渲染）。
"""

from __future__ import annotations

import json

from rich.console import Console

from delta_agent_core.changes.store import FileChangeStore
from delta_agent_core.diff import DiffLine, compact_diff, diff_lines
from delta_agent_shared import ToolCall

from .theme import Theme

#: 触发快照 diff 渲染的写类工具（与 FileChangeStore 记录的 tool 名一致）
DIFF_TOOLS = frozenset({"write_file", "edit_file"})
#: 单侧行数上限（超过静默降级，决策口径）
MAX_DIFF_LINES = 2000


async def fetch_snapshot_diff(
    changes: FileChangeStore,
    session_id: str,
    call: ToolCall,
) -> list[DiffLine] | None:
    """取该次写操作的最新快照并计算 compact diff（口径不满足返回 None）。

    ``call.arguments`` 为 JSON 字符串，``path`` 键定位快照；``tool`` 用调用名
    匹配（write_file/edit_file 各自的 before/after 语义不同，不跨工具匹配）。
    """
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return None
    if not isinstance(args, dict) or call.name not in DIFF_TOOLS:
        return None
    path = str(args.get("path", ""))
    if not path:
        return None
    pending = await changes.pending_changes(session_id)
    latest = next(
        (rec for rec in reversed(pending) if rec.path == path and rec.tool == call.name),
        None,
    )
    if latest is None:
        return None
    before = latest.before if latest.before is not None else ""
    after = latest.after if latest.after is not None else ""
    if before.count("\n") + 1 > MAX_DIFF_LINES or after.count("\n") + 1 > MAX_DIFF_LINES:
        return None  # 超大静默降级
    return compact_diff(diff_lines(before, after))


def render_diff_lines(console: Console, lines: list[DiffLine], theme: Theme) -> None:
    """compact diff → Rich 彩色渲染（NO_COLOR 时 theme 全空串自然降级）。"""
    for line in lines:
        style = ""
        if line.kind == "add":
            style = theme.style("diff_add")
        elif line.kind == "del":
            style = theme.style("diff_del")
        elif line.kind == "skip":
            style = theme.style("diff_skip")
        prefix = {"same": "  ", "add": "+ ", "del": "- ", "skip": ""}[line.kind]
        if style:
            console.print(f"{prefix}{line.text}", style=style)
        else:
            console.print(f"{prefix}{line.text}")


async def render_tool_result_diff(
    console: Console,
    changes: FileChangeStore,
    session_id: str,
    call: ToolCall,
    theme: Theme | None = None,
) -> list[DiffLine] | None:
    """tool_result 场景一体化入口：取快照 → 渲染；返回实际渲染的 diff（None=降级）。"""
    lines = await fetch_snapshot_diff(changes, session_id, call)
    if lines is None:
        return None
    render_diff_lines(console, lines, theme or Theme())
    return lines


def extract_todo_progress(output: str) -> tuple[int, int] | None:
    """todo_write 结果 → (已完成, 总数)（``- [x]`` 计数；非 todo 形态返回 None）。"""
    lines = [ln for ln in output.splitlines() if ln.strip()]
    if not lines or not all(ln.startswith(("- [x]", "- [ ]")) for ln in lines):
        return None
    done = sum(1 for ln in lines if ln.startswith("- [x]"))
    return done, len(lines)


__all__ = [
    "DIFF_TOOLS",
    "MAX_DIFF_LINES",
    "extract_todo_progress",
    "fetch_snapshot_diff",
    "render_diff_lines",
    "render_tool_result_diff",
]
