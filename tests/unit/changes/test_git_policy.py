"""git 三档提交策略单测（T09 验收 1）：off/suggest/auto、建分支建议、结构化结果。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from delta_agent_core.changes.git_policy import (
    as_commit_policy,
    evaluate_commit_policy,
)
from delta_agent_core.git.run import is_git_repo, run_git, suggest_branch_name


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """真实临时 git 仓库：初始提交一次。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "init.txt").write_text("init", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _dirty(repo: Path) -> None:
    (repo / "init.txt").write_text("changed", encoding="utf-8")


def _commit_count(repo: Path) -> int:
    out = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=repo, check=True, capture_output=True
    )
    return int(out.stdout.decode().strip())


async def test_off_policy_noop(git_repo: Path) -> None:
    _dirty(git_repo)
    outcome = await evaluate_commit_policy(str(git_repo), "off", "sid12345678")
    assert outcome.ok and "off" in outcome.reason
    assert _commit_count(git_repo) == 1  # 未提交


async def test_suggest_dirty(git_repo: Path) -> None:
    _dirty(git_repo)
    outcome = await evaluate_commit_policy(str(git_repo), "suggest", "sid12345678")
    assert outcome.ok
    assert outcome.suggestion is not None
    assert suggest_branch_name("sid12345678") in outcome.suggestion
    assert _commit_count(git_repo) == 1  # 建议不执行


async def test_suggest_clean(git_repo: Path) -> None:
    outcome = await evaluate_commit_policy(str(git_repo), "suggest", "sid")
    assert outcome.ok and outcome.suggestion is None


async def test_auto_commits_dirty_worktree(git_repo: Path) -> None:
    _dirty(git_repo)
    outcome = await evaluate_commit_policy(str(git_repo), "auto", "sid12345678")
    assert outcome.ok
    assert _commit_count(git_repo) == 2
    # 提交后工作区干净
    again = await evaluate_commit_policy(str(git_repo), "auto", "sid12345678")
    assert again.ok and "无需提交" in again.reason


async def test_non_repo_fails_structured(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert await is_git_repo(plain) is False
    outcome = await evaluate_commit_policy(str(plain), "auto", "sid")
    assert not outcome.ok and "不是 git 仓库" in outcome.reason


async def test_run_git_structured_failure(git_repo: Path) -> None:
    outcome = await run_git(["checkout", "no-such-branch"], git_repo)
    assert not outcome.ok and "失败" in outcome.reason


async def test_as_commit_policy_fallback() -> None:
    assert as_commit_policy("auto") == "auto"
    assert as_commit_policy("bogus") == "suggest"
