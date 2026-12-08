"""git 三档提交策略（T09，P1-09）：off/suggest/auto + 建分支建议。

- ``off``：不做任何 git 操作；
- ``suggest``：检测到未提交变更时输出建议文案（含建分支建议），不执行；
- ``auto``：脏工作区自动 ``git add -A`` + commit。

全部结构化 ``GitOutcome``，永不抛（子进程 15s 超时见 ``git.run``）。
"""

from __future__ import annotations

from typing import Literal

from ..git.run import GitOutcome, is_git_repo, run_git, suggest_branch_name

GitCommitPolicy = Literal["off", "suggest", "auto"]
COMMIT_POLICIES: tuple[str, ...] = ("off", "suggest", "auto")

DEFAULT_COMMIT_MESSAGE = "delta-py: 会话文件变更自动提交"


def as_commit_policy(raw: str) -> GitCommitPolicy:
    """字符串 → 提交策略（未知值回退 suggest）。"""
    return raw if raw in COMMIT_POLICIES else "suggest"  # type: ignore[return-value]


async def evaluate_commit_policy(
    root: str,
    policy: GitCommitPolicy,
    session_id: str,
    message: str | None = None,
) -> GitOutcome:
    """按三档策略处理当前工作根的未提交变更。"""
    if policy == "off":
        return GitOutcome(ok=True, reason="提交策略为 off：不做 git 操作")
    if not await is_git_repo(root):
        return GitOutcome(ok=False, reason="当前目录不是 git 仓库")
    status = await run_git(["status", "--porcelain"], root)
    if not status.ok:
        return status
    dirty_lines = [ln for ln in status.stdout.splitlines() if ln.strip()]
    branch = suggest_branch_name(session_id)
    if policy == "suggest":
        if not dirty_lines:
            return GitOutcome(ok=True, reason="工作区干净，无需提交")
        return GitOutcome(
            ok=True,
            reason=f"检测到 {len(dirty_lines)} 处未提交变更",
            suggestion=(
                f"建议创建分支 {branch} 并提交变更（git checkout -b {branch} && git add -A "
                f"&& git commit）"
            ),
        )
    # auto
    if not dirty_lines:
        return GitOutcome(ok=True, reason="工作区干净，无需提交")
    staged = await run_git(["add", "-A"], root)
    if not staged.ok:
        return staged
    committed = await run_git(["commit", "-m", message or DEFAULT_COMMIT_MESSAGE], root)
    if committed.ok:
        committed.reason = f"已自动提交 {len(dirty_lines)} 处变更（建议后续在分支 {branch} 上继续）"
    return committed


__all__ = [
    "COMMIT_POLICIES",
    "DEFAULT_COMMIT_MESSAGE",
    "GitCommitPolicy",
    "as_commit_policy",
    "evaluate_commit_policy",
]
