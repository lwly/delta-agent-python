"""``delta-py changes`` / ``delta-py rollback`` CLI 冒烟（T09 验收 2）。

同步测试（Typer 命令内部自管 asyncio.run）；夹具用 asyncio.run 完成异步播种。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from typer.testing import CliRunner

from delta_agent_cli.main import app
from delta_agent_core.changes.store import FileChangeStore
from delta_agent_core.session.store import SessionStore
from delta_agent_shared import ConfigDirs

runner = CliRunner()


async def _seed(project_root: Path) -> tuple[str, Path]:
    """隔离 HOME 下建库：一个会话 + 两条变更快照 + 真实文件状态。"""
    (project_root / "sub").mkdir(parents=True, exist_ok=True)
    store = await SessionStore.create(ConfigDirs.db_path())
    try:
        project = await store.create_project("demo", str(project_root))
        session = await store.create_session(project.id)
        changes = FileChangeStore(store.conn)
        target = project_root / "sub" / "a.txt"
        await changes.record_change(
            session.id, "write_file", "sub/a.txt", str(target), before=None, after="v1"
        )
        target.write_text("v1", encoding="utf-8")
        await changes.record_change(
            session.id, "edit_file", "sub/a.txt", str(target), before="v1", after="v2"
        )
        target.write_text("v2", encoding="utf-8")
        return session.id, target
    finally:
        await store.close()


@pytest.fixture
def seeded_db(isolated_home: Path, tmp_path: Path) -> tuple[str, Path]:
    return asyncio.run(_seed(tmp_path / "proj"))


def test_changes_command_lists_summary(seeded_db: tuple[str, Path]) -> None:
    sid, _ = seeded_db
    result = runner.invoke(app, ["changes", sid])
    assert result.exit_code == 0
    assert "sub/a.txt" in result.output
    assert "共 2 条" in result.output


def test_changes_unknown_session_fails(isolated_home: Path) -> None:
    result = runner.invoke(app, ["changes", "no-such-session"])
    assert result.exit_code == 1
    assert "会话不存在" in result.output


def test_rollback_command_restores_files(seeded_db: tuple[str, Path]) -> None:
    sid, target = seeded_db
    result = runner.invoke(app, ["rollback", sid])
    assert result.exit_code == 0
    assert not target.exists()  # 全量回滚：最早的 before=None → 恢复为不存在
    assert "已恢复" in result.output


def test_rollback_bad_checkpoint_id(seeded_db: tuple[str, Path]) -> None:
    sid, _ = seeded_db
    result = runner.invoke(app, ["rollback", sid, "--to", "9999"])
    assert result.exit_code == 1
    assert "检查点不存在" in result.output
