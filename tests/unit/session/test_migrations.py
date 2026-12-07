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
