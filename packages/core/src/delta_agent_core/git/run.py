"""git 子进程执行层（T09）：结构化结果 {ok, reason}，永不抛。

所有 git 调用统一走 ``run_git``：子进程 15s 超时（T09 交付口径），超时强杀，
任何异常（git 不存在、编码、OSError）都收敛为 ``GitOutcome(ok=False)``。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT_S = 15.0


@dataclass
class GitOutcome:
    """一次 git 操作的结构化结果（对齐 T09 口径 {ok, reason}，不抛异常）。"""

    ok: bool
    reason: str
    stdout: str = ""
    stderr: str = ""
    #: suggest 档的建分支/提交建议文案（其余档为 None）
    suggestion: str | None = None


async def run_git(
    args: list[str],
    cwd: str | Path,
    timeout_s: float = GIT_TIMEOUT_S,
) -> GitOutcome:
    """执行 ``git <args>``（exec 有序数组，无 shell），结构化返回，永不抛。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:  # noqa: BLE001 — git 不存在等环境故障收敛为失败
        return GitOutcome(ok=False, reason=f"git 启动失败: {exc}")
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return GitOutcome(ok=False, reason=f"git {' '.join(args)} 超时（{timeout_s:g}s）")
    out = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        detail = err.strip() or out.strip() or f"exit code {proc.returncode}"
        return GitOutcome(
            ok=False, reason=f"git {' '.join(args)} 失败: {detail}", stdout=out, stderr=err
        )
    return GitOutcome(ok=True, reason="ok", stdout=out, stderr=err)


async def is_git_repo(root: str | Path) -> bool:
    """目录是否位于 git 工作树内。"""
    outcome = await run_git(["rev-parse", "--is-inside-work-tree"], root)
    return outcome.ok and outcome.stdout.strip() == "true"


async def current_branch(root: str | Path) -> GitOutcome:
    """当前分支名（stdout 为分支名；分离 HEAD 时为 HEAD 字面量）。"""
    outcome = await run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    if outcome.ok:
        outcome.stdout = outcome.stdout.strip()
    return outcome


def suggest_branch_name(session_id: str) -> str:
    """会话隔离分支名约定：``delta-<sid8>``。"""
    return f"delta-{session_id[:8]}"


def _git_repo_root(root: str | Path) -> str:
    """仓库名（worktree 目录约定用）。"""
    return Path(root).resolve().name or "repo"


def worktree_path_for(repo_root: str | Path, session_id: str) -> Path:
    """worktree 目录约定：``../<repo>.worktrees/delta-<sid8>``（仓库外防嵌套）。"""
    resolved = Path(repo_root).resolve()
    return resolved.parent / f"{_git_repo_root(resolved)}.worktrees" / f"delta-{session_id[:8]}"


__all__ = [
    "GIT_TIMEOUT_S",
    "GitOutcome",
    "current_branch",
    "is_git_repo",
    "run_git",
    "suggest_branch_name",
    "worktree_path_for",
]
