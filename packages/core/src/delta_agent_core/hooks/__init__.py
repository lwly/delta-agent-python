"""F-27 Hook 系统（T12，P1-11）：生命周期钩子与工具挂钩。

模块导出对齐 TS ``hooks/index.ts``。
"""

from .manager import (
    HOOK_EVENTS,
    HookDef,
    HookEvent,
    HookFiles,
    HookManager,
    HookOutcome,
    PreToolUseVerdict,
    hook_matches,
    load_hook_files,
)

__all__ = [
    "HOOK_EVENTS",
    "HookDef",
    "HookEvent",
    "HookFiles",
    "HookManager",
    "HookOutcome",
    "PreToolUseVerdict",
    "hook_matches",
    "load_hook_files",
]
