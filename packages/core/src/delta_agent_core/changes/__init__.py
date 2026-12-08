"""文件变更管理（T09，P1-09）：写前快照、diff 汇总、一键回滚。"""

from .store import (
    FileChangeFile,
    FileChangeRecord,
    FileChangeStore,
    FileChangeSummary,
    RollbackResult,
)

__all__ = [
    "FileChangeFile",
    "FileChangeRecord",
    "FileChangeStore",
    "FileChangeSummary",
    "RollbackResult",
]
