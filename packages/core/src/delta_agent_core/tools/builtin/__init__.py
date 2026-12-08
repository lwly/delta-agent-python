"""内置工具注册出口（MVP 11 + T08 批次 4 个 + T10 task_output + T11 task）。

``ToolRegistry.register_builtins()`` 经本模块统一登记：M1 范围 read_file /
write_file / edit_file / list_dir / glob_search / grep_search / run_command /
run_tests / web_fetch / todo_write / ask_user；T08 补 load_skill /
unload_skill / save_memory / recall_memory；T10 补 task_output（P1-15）；
T11 补 task（P1-10 子代理即工具）。余 dispatch_task / task_status 属 P1-16 后续批次。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .ask_user import AskUserTool
from .edit_file import EditFileTool
from .glob_search import GlobSearchTool
from .grep_search import GrepSearchTool
from .list_dir import ListDirTool
from .load_skill import LoadSkillTool
from .read_file import ReadFileTool
from .recall_memory import RecallMemoryTool
from .run_command import RunCommandTool
from .run_tests import RunTestsTool
from .save_memory import SaveMemoryTool
from .task import TaskTool
from .task_output import TaskOutputTool
from .todo_write import TodoWriteTool
from .unload_skill import UnloadSkillTool
from .web_fetch import WebFetchTool
from .write_file import WriteFileTool

if TYPE_CHECKING:
    from ..registry import ToolRegistry


def register_builtins(registry: ToolRegistry) -> None:
    """把内置工具登记进注册表（MVP 11 + T08 批次 4 个 + T10/T11 各 1 个）。"""
    for tool in (
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        ListDirTool(),
        GlobSearchTool(),
        GrepSearchTool(),
        RunCommandTool(),
        RunTestsTool(),
        WebFetchTool(),
        TodoWriteTool(),
        AskUserTool(),
        LoadSkillTool(),
        UnloadSkillTool(),
        SaveMemoryTool(),
        RecallMemoryTool(),
        TaskOutputTool(),
        TaskTool(),
    ):
        registry.register(tool)


__all__ = [
    "AskUserTool",
    "EditFileTool",
    "GlobSearchTool",
    "GrepSearchTool",
    "ListDirTool",
    "LoadSkillTool",
    "ReadFileTool",
    "RecallMemoryTool",
    "RunCommandTool",
    "RunTestsTool",
    "SaveMemoryTool",
    "TaskOutputTool",
    "TaskTool",
    "TodoWriteTool",
    "UnloadSkillTool",
    "WebFetchTool",
    "WriteFileTool",
    "register_builtins",
]
