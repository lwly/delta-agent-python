"""aiosqlite 连接管理与事务封装（T05，P0-14）。

本模块的「数据库」指的是会话库 ``~/.delta-py/agent.db`` 的连接层（WAL、外键、
事务边界），不是具体表结构（见 ``migrations.py``）与业务 CRUD（见 ``store.py``）。

约定（交接文档 §1.5-5）：WAL 模式；软删除统一 ``deleted_at``；原始消息永不删除。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

from delta_agent_shared.errors import StorageError


async def open_db(path: Path) -> aiosqlite.Connection:
    """打开（必要时创建）会话库连接：WAL + 外键 + Row 工厂。

    父目录不存在时自动创建（对齐 TS SessionStore 构造行为）。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path)
    except (OSError, aiosqlite.Error) as exc:
        raise StorageError(f"无法打开会话库 {path}: {exc}") from exc
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode = WAL")
    await conn.execute("PRAGMA foreign_keys = ON")
    return conn


@asynccontextmanager
async def transaction(conn: aiosqlite.Connection) -> AsyncIterator[aiosqlite.Connection]:
    """事务边界：异常回滚、正常提交。嵌套调用（migration 自管事务）不经过这里。"""
    await conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        await conn.rollback()
        raise
    else:
        await conn.commit()


async def fetch_one(
    conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
) -> aiosqlite.Row | None:
    """单行查询辅助。"""
    async with conn.execute(sql, params) as cur:
        return await cur.fetchone()


async def fetch_all(
    conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
) -> list[aiosqlite.Row]:
    """多行查询辅助。"""
    async with conn.execute(sql, params) as cur:
        return list(await cur.fetchall())
