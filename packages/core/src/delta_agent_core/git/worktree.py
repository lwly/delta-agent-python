"""WorktreeManager：git 分支/Worktree 会话隔离操作（T09，P1-20）。

决策口径（T09 批次）：

- 脏工作区禁 checkout，**不自动 stash**；worktree add **不查脏**；
- worktree remove 前查目标工作树脏，拒脏（双保险：git 本身对脏树也拒）；
- 目录约定 ``../<repo>.worktrees/delta-<sid8>``（仓库外防嵌套，见
  ``worktree_path_for``）；
- 全部操作结构化 ``GitOutcome``，永不抛。
"""

from __future__ import annotations

import logging
from pathlib import Path

from .run import (
    GitOutcome,
    is_git_repo,
    run_git,
    suggest_branch_name,
    worktree_path_for,
)

logger = logging.getLogger(__name__)


class WorktreeManager:
    """分支与 worktree 生命周期（CLI/host/session service 共用）。"""

    async def list_branches(self, root: str | Path) -> GitOutcome:
        """本地分支名清单（stdout 每行一个，供 host/CLI 渲染）。"""
        outcome = await run_git(["for-each-ref", "refs/heads", "--format=%(refname:short)"], root)
        if outcome.ok:
            outcome.stdout = outcome.stdout.strip()
        return outcome

    async def dirty(self, root: str | Path) -> bool:
        """工作区是否有未提交变更（``git status --porcelain`` 非空）。"""
        outcome = await run_git(["status", "--porcelain"], root)
        return outcome.ok and bool(outcome.stdout.strip())

    async def checkout(self, root: str | Path, branch: str) -> GitOutcome:
        """切换分支：脏工作区直接拒绝（不自动 stash）。"""
        if await self.dirty(root):
            return GitOutcome(
                ok=False,
                reason="工作区存在未提交变更，禁止 checkout（不自动 stash；请先提交或手动处理）",
            )
        return await run_git(["checkout", branch], root)

    async def worktree_list(self, root: str | Path) -> GitOutcome:
        """worktree 清单（stdout 每行一个绝对路径）。"""
        outcome = await run_git(["worktree", "list", "--porcelain"], root)
        if outcome.ok:
            paths = [
                line.removeprefix("worktree ")
                for line in outcome.stdout.splitlines()
                if line.startswith("worktree ")
            ]
            outcome.stdout = "\n".join(paths)
        return outcome

    async def worktree_add(self, repo_root: str | Path, session_id: str) -> GitOutcome:
        """为会话创建隔离 worktree（幂等：已登记同路径直接成功）。

        分支名 ``delta-<sid8>``：不存在则 ``-b`` 新建，已存在则直接挂载该分支。
        不查脏（决策口径）；非 git 仓库直接失败。
        """
        if not await is_git_repo(repo_root):
            return GitOutcome(ok=False, reason="当前目录不是 git 仓库，无法创建 worktree")
        path = worktree_path_for(repo_root, session_id)
        listed = await self.worktree_list(repo_root)
        if listed.ok and str(path) in [p for p in listed.stdout.splitlines() if p]:
            return GitOutcome(ok=True, reason=f"worktree 已存在: {path}", stdout=str(path))
        branch = suggest_branch_name(session_id)
        branches = await self.list_branches(repo_root)
        branch_exists = branches.ok and branch in branches.stdout.splitlines()
        args = (
            ["worktree", "add", str(path), branch]
            if branch_exists
            else ["worktree", "add", "-b", branch, str(path)]
        )
        outcome = await run_git(args, repo_root)
        if outcome.ok:
            outcome.stdout = str(path)
        return outcome

    async def worktree_remove(self, repo_root: str | Path, target: str | Path) -> GitOutcome:
        """移除 worktree：目标树存在未提交变更时拒绝（不丢工作）。"""
        path = Path(target)
        if not path.is_absolute():
            path = worktree_path_for(repo_root, str(target))
        if not path.is_dir():
            return GitOutcome(ok=False, reason=f"worktree 目录不存在: {path}")
        dirty = await run_git(["status", "--porcelain"], path)
        if dirty.ok and bool(dirty.stdout.strip()):
            return GitOutcome(
                ok=False, reason=f"worktree 存在未提交变更，拒绝移除: {path}"
            )
        return await run_git(["worktree", "remove", str(path)], repo_root)

    async def worktree_prune(self, root: str | Path) -> GitOutcome:
        """清理失效 worktree 元数据（目录已被手动删除等）。"""
        return await run_git(["worktree", "prune"], root)


__all__ = ["WorktreeManager", "worktree_path_for"]
