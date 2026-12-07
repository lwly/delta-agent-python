"""MVP 11 个内置工具注册出口。

``ToolRegistry.register_builtins()`` 经本模块完成 11 个工具的统一登记
（M1 范围：read_file / write_file / edit_file / list_dir / glob_search /
grep_search / run_command / run_tests / web_fetch / todo_write / ask_user；
后置 8 工具 load_skill/save_memory/task/... 属后续特性）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .ask_user import AskUserTool
from .edit_file import EditFileTool
from .glob_search import GlobSearchTool
from .grep_search import GrepSearchTool
from .list_dir import ListDirTool
from .read_file import ReadFileTool
from .run_command import RunCommandTool
from .run_tests import RunTestsTool
from .todo_write import TodoWriteTool
from .web_fetch import WebFetchTool
from .write_file import WriteFileTool

if TYPE_CHECKING:
    from ..registry import ToolRegistry


def register_builtins(registry: ToolRegistry) -> None:
    """把 11 个 MVP 内置工具登记进注册表。"""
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
    ):
        registry.register(tool)


__all__ = [
    "AskUserTool",
    "EditFileTool",
    "GlobSearchTool",
    "GrepSearchTool",
    "ListDirTool",
    "ReadFileTool",
    "RunCommandTool",
    "RunTestsTool",
    "TodoWriteTool",
    "WebFetchTool",
    "WriteFileTool",
    "register_builtins",
]
