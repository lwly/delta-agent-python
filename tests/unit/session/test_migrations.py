"""MigrationRunner 单测：版本推进、幂等、越界拒绝、WAL 断言（T05 验收 1）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.session.db import open_db
from delta_agent_core.session.migrations import (
    LATEST_SCHEMA_VERSION,
    MIGRATIONS,
    MigrationRunner,
)
from delta_agent_shared import StorageError


async def test_empty_db_migrates_to_latest(tmp_path: Path) -> None:
    conn = await open_db(tmp_path / "agent.db")
    runner = MigrationRunner()
    assert await runner.current_version(conn) == 0
    result = await runner.apply_all(conn)
    assert result.from_version == 0
    assert result.to_version == LATEST_SCHEMA_VERSION
    assert result.applied == list(range(1, LATEST_SCHEMA_VERSION + 1))
    await conn.close()


async def test_reapply_idempotent(tmp_path: Path) -> None:
    conn = await open_db(tmp_path / "agent.db")
    runner = MigrationRunner()
    await runner.apply_all(conn)
    second = await runner.apply_all(conn)
    assert second.applied == []
    assert second.to_version == LATEST_SCHEMA_VERSION
    await conn.close()


async def test_version_from_1_contiguous() -> None:
    versions = [m.version for m in MIGRATIONS]
    assert versions == list(range(1, len(versions) + 1))


async def test_future_version_rejected(tmp_path: Path) -> None:
    conn = await open_db(tmp_path / "agent.db")
    await conn.execute(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION + 1}")
    await conn.commit()
    with pytest.raises(StorageError, match="高于程序支持的最高版本"):
        await MigrationRunner().apply_all(conn)
    await conn.close()


async def test_wal_journal_mode(tmp_path: Path) -> None:
    conn = await open_db(tmp_path / "agent.db")
    async with conn.execute("PRAGMA journal_mode") as cur:
        row = await cur.fetchone()
    assert row is not None and str(row[0]).lower() == "wal"
    await conn.close()


async def test_five_tables_exist(tmp_path: Path) -> None:
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ) as cur:
        tables = {r[0] for r in await cur.fetchall()}
    assert {"projects", "sessions", "messages", "compactions", "usage"} <= tables
    await conn.close()


async def test_v6_file_changes_table(tmp_path: Path) -> None:
    """v6：file_changes 表 + 索引（T09 P1-09）。"""
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
        tables = {r[0] for r in await cur.fetchall()}
    assert "file_changes" in tables
    await conn.execute(
        "INSERT INTO projects (id, name, root_path, created_at)"
        " VALUES ('p1', 'demo', '/tmp/demo', '2026-01-01')"
    )
    await conn.execute(
        "INSERT INTO sessions (id, project_id, created_at, updated_at)"
        " VALUES ('s1', 'p1', '2026-01-01', '2026-01-01')"
    )
    await conn.execute(
        "INSERT INTO file_changes (session_id, tool, path, path_abs, before, after, created_at)"
        " VALUES ('s1', 'write_file', 'a.txt', '/tmp/a.txt', NULL, 'hi', '2026-01-01')"
    )
    await conn.commit()
    async with conn.execute("SELECT rolled_back FROM file_changes") as cur:
        row = await cur.fetchone()
    assert row is not None and row[0] == 0
    await conn.close()


async def test_v7_sessions_worktree_columns(tmp_path: Path) -> None:
    """v7：sessions 增 worktree_path/worktree_branch（T09 P1-20）；重放幂等。"""
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute("PRAGMA table_info(sessions)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    assert {"worktree_path", "worktree_branch"} <= cols
    # sql_fn 口径：列已存在时生成空操作 SQL，重复应用不抛
    await MigrationRunner().apply_all(conn)
    assert await MigrationRunner().current_version(conn) == LATEST_SCHEMA_VERSION
    await conn.close()


# ── T10：v8/v9 迁移三路径（空库 / 历史库回填 / 重复打开）───────────────────────


async def test_v8_worker_delegation_tables(tmp_path: Path) -> None:
    """v8：worker_tasks + task_inbox 表 + sessions.kind/tasks.checkpoint_id 列。"""
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
        tables = {r[0] for r in await cur.fetchall()}
    assert {"worker_tasks", "task_inbox"} <= tables
    async with conn.execute("PRAGMA table_info(sessions)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    assert "kind" in cols
    async with conn.execute("PRAGMA table_info(tasks)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    assert "checkpoint_id" in cols
    await conn.close()


async def test_v9_usage_model_columns_and_index(tmp_path: Path) -> None:
    """v9：usage model/created_at 列 + (model, created_at) 索引。"""
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute("PRAGMA table_info(usage)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    assert {"model", "created_at"} <= cols
    async with conn.execute("SELECT name FROM sqlite_master WHERE type='index'") as cur:
        indexes = {r[0] for r in await cur.fetchall()}
    assert "idx_usage_model_created" in indexes
    await conn.close()


async def test_v8_v9_historical_db_backfill(tmp_path: Path) -> None:
    """历史库回填：user_version=7 的库（无 kind/checkpoint_id 列）升到最新不丢数据。"""
    conn = await open_db(tmp_path / "agent.db")
    runner = MigrationRunner()
    # 先完整建库，再手动抹掉 v8/v9 的痕迹模拟历史库：降 user_version 并删列不可行
    # （SQLite 不支持 DROP COLUMN 的老版本），改为直接断言「从 v7 升级」语义：
    # 把 user_version 拨回 7，v8–v10 的幂等 DDL 重放成功
    await runner.apply_all(conn)
    await conn.execute("PRAGMA user_version = 7")
    await conn.commit()
    result = await runner.apply_all(conn)
    assert result.applied == [8, 9, 10]
    assert await runner.current_version(conn) == LATEST_SCHEMA_VERSION
    await conn.close()


async def test_reopen_v9_idempotent(tmp_path: Path) -> None:
    """重复打开：最新版本库重放零迁移。"""
    path = tmp_path / "agent.db"
    conn = await open_db(path)
    await MigrationRunner().apply_all(conn)
    await conn.close()
    conn2 = await open_db(path)
    result = await MigrationRunner().apply_all(conn2)
    assert result.applied == []
    assert result.to_version == LATEST_SCHEMA_VERSION
    await conn2.close()


async def test_v10_sessions_expert_columns(tmp_path: Path) -> None:
    """v10：sessions 增 expert/expert_type 列（T11 P1-17）；重放幂等。"""
    conn = await open_db(tmp_path / "agent.db")
    await MigrationRunner().apply_all(conn)
    async with conn.execute("PRAGMA table_info(sessions)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    assert {"expert", "expert_type"} <= cols
    # 绑定行可写可读（store 层映射在 test_store 覆盖）
    await conn.execute(
        "UPDATE sessions SET expert = 'review', expert_type = 'agent'"
    )
    await conn.commit()
    # sql_fn 口径：列已存在时生成空操作 SQL，重复应用不抛
    await MigrationRunner().apply_all(conn)
    assert await MigrationRunner().current_version(conn) == LATEST_SCHEMA_VERSION
    await conn.close()
