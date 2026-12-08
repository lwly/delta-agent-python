"""git 集成（T09，P1-20）：子进程执行层、WorktreeManager、目录约定。"""

from .run import GitOutcome, current_branch, is_git_repo, run_git, suggest_branch_name
from .worktree import WorktreeManager, worktree_path_for

__all__ = [
    "GitOutcome",
    "WorktreeManager",
    "current_branch",
    "is_git_repo",
    "run_git",
    "suggest_branch_name",
    "worktree_path_for",
]
