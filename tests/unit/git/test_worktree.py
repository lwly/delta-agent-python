"""WorktreeManager 单测（T09 验收 1）：真实 git 仓库全生命周期。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from delta_agent_core.git.run import run_git, worktree_path_for
from delta_agent_core.git.worktree import WorktreeManager


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init")
    _git(r, "config", "user.email", "test@example.com")
    _git(r, "config", "user.name", "test")
    (r / "init.txt").write_text("init", encoding="utf-8")
    _git(r, "add", "-A")
    _git(r, "commit", "-m", "init")
    return r


@pytest.fixture
def mgr() -> WorktreeManager:
    return WorktreeManager()


async def test_list_branches_and_current(repo: Path, mgr: WorktreeManager) -> None:
    outcome = await mgr.list_branches(repo)
    assert outcome.ok
    assert len(outcome.stdout.splitlines()) >= 1


async def test_checkout_and_dirty_reject(repo: Path, mgr: WorktreeManager) -> None:
    initial = (await run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo)).stdout.strip()
    _git(repo, "branch", "feature")
    ok = await mgr.checkout(repo, "feature")
    assert ok.ok
    cur = await run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    assert cur.stdout.strip() == "feature"
    # 脏工作区禁 checkout，不自动 stash
    (repo / "init.txt").write_text("dirty", encoding="utf-8")
    rejected = await mgr.checkout(repo, initial)
    assert not rejected.ok
    assert "未提交" in rejected.reason
    cur = await run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    assert cur.stdout.strip() == "feature"  # 未切换


async def test_worktree_add_idempotent_and_list(repo: Path, mgr: WorktreeManager) -> None:
    sid = "sess-12345678"
    first = await mgr.worktree_add(repo, sid)
    assert first.ok
    path = worktree_path_for(repo, sid)
    assert path.is_dir()
    assert path.parent.name == "repo.worktrees"  # 仓库外防嵌套
    second = await mgr.worktree_add(repo, sid)
    assert second.ok  # 幂等
    listed = await mgr.worktree_list(repo)
    assert listed.ok and str(path) in listed.stdout.splitlines()


async def test_worktree_remove_rejects_dirty(repo: Path, mgr: WorktreeManager) -> None:
    sid = "sess-abcd1234"
    assert (await mgr.worktree_add(repo, sid)).ok
    path = worktree_path_for(repo, sid)
    (path / "uncommitted.txt").write_text("keep me", encoding="utf-8")
    rejected = await mgr.worktree_remove(repo, path)
    assert not rejected.ok and "未提交" in rejected.reason
    assert path.is_dir()
    (path / "uncommitted.txt").unlink()
    removed = await mgr.worktree_remove(repo, path)
    assert removed.ok
    assert not path.exists()


async def test_worktree_prune(repo: Path, mgr: WorktreeManager) -> None:
    sid = "sess-prune01"
    assert (await mgr.worktree_add(repo, sid)).ok
    path = worktree_path_for(repo, sid)
    shutil.rmtree(path)  # 模拟目录被手动删除 → 元数据失效
    pruned = await mgr.worktree_prune(repo)
    assert pruned.ok
    listed = await mgr.worktree_list(repo)
    assert str(path) not in listed.stdout.splitlines()


async def test_worktree_add_non_repo(tmp_path: Path, mgr: WorktreeManager) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    outcome = await mgr.worktree_add(plain, "sess-xxxxxxxx")
    assert not outcome.ok and "不是 git 仓库" in outcome.reason
