"""MigrationRunner：PRAGMA user_version 版本化迁移（T05，P0-14）。

本模块的「迁移」指的是会话库 schema 的单调版本推进（每迁移一个编号 + 独立事务），
不是数据内容迁移。DDL 直接翻译 TS 版 ``session/migrations.ts``（N4 拍板），编号
从 1 重新起：Python 版 v1 仅含 M1 所需五表（projects/sessions/messages/compactions/
usage）；TS 版 v4+ 的扩展列与 tasks/memories/file_changes 等表由后续任务
（T07/T08）按编号递增追加，不改写历史迁移。

SQL 全部幂等（CREATE TABLE IF NOT EXISTS），「空库」与「历史库」都能安全收敛。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import aiosqlite

from delta_agent_shared.errors import StorageError

# v1 基线：五表 + 索引（翻译自 TS migrations.ts MIGRATION_V1_BASELINE 的 M1 子集）
MIGRATION_V1_BASELINE = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  root_path TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  settings_json TEXT NOT NULL DEFAULT '{}',
  deleted_at TEXT DEFAULT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  title TEXT NOT NULL DEFAULT 'New session',
  mode TEXT NOT NULL DEFAULT 'react',
  model TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT DEFAULT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  seq INTEGER NOT NULL,
  role TEXT NOT NULL,
  content_json TEXT NOT NULL,
  tokens INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS compactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  before_tokens INTEGER NOT NULL,
  after_tokens INTEGER NOT NULL,
  summary_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  turn INTEGER NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cost_usd REAL NOT NULL DEFAULT 0,
  model TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_usage_session ON usage(session_id);
"""


MIGRATION_V2_MESSAGE_SEQ_UNIQUE = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_messages_session_seq ON messages(session_id, seq);
"""


# v3：Plan/Multi-Agent 任务表（T07，P0-10/11）。这是「tasks 表」（Plan 节点任务，
# glossary §3），不是未来委派用的 worker_tasks 表（glossary §4，P1-16，禁止合并）。
MIGRATION_V3_TASKS = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  seq INTEGER NOT NULL,
  title TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  depends_on_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'queued',
  result TEXT,
  error TEXT,
  worker_id TEXT,
  lease_expires_at TEXT,
  heartbeat_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id, seq);
"""


@dataclass(frozen=True)
class Migration:
    """单条迁移：``version`` 即应用后的 user_version 值，SQL 必须幂等。"""

    version: int
    name: str
    sql: str


MIGRATIONS: list[Migration] = [
    Migration(version=1, name="baseline-core-tables", sql=MIGRATION_V1_BASELINE),
    # 并发 append 时 MAX+1 会算出重复 seq，UNIQUE 让冲突 loud fail（调用方重试），
    # 而不是静默错序
    Migration(version=2, name="messages-unique-session-seq", sql=MIGRATION_V2_MESSAGE_SEQ_UNIQUE),
    Migration(version=3, name="plan-tasks-table", sql=MIGRATION_V3_TASKS),
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1].version


@dataclass
class MigrateResult:
    """一次 apply_all 的结果（对齐 TS MigrateResult）。"""

    from_version: int
    to_version: int
    applied: list[int] = field(default_factory=list)


class MigrationRunner:
    """版本校验 + 顺序应用迁移；每个迁移独立事务（SQL 与版本号原子生效）。"""

    async def current_version(self, conn: aiosqlite.Connection) -> int:
        async with conn.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    async def apply_all(self, conn: aiosqlite.Connection) -> MigrateResult:
        # 版本号校验：必须从 1 连续递增，防止漏写版本（对齐 TS migrate）
        for i, m in enumerate(MIGRATIONS):
            if m.version != i + 1:
                raise StorageError(
                    f"migrations 版本号必须从 1 连续递增：第 {i} 项 version={m.version}"
                )
        from_version = await self.current_version(conn)
        if from_version > LATEST_SCHEMA_VERSION:
            raise StorageError(
                f"数据库 schema 版本 {from_version} 高于程序支持的最高版本 "
                f"{LATEST_SCHEMA_VERSION}（是否用更新版本的 delta-py 打开过？）"
            )
        applied: list[int] = []
        for m in MIGRATIONS:
            if m.version <= from_version:
                continue
            # executescript 会先提交挂起事务，故把 BEGIN/COMMIT 写进脚本内
            # 保证「DDL + user_version」原子生效；失败时回滚由 except 收口
            try:
                await conn.executescript(
                    f"BEGIN;\n{m.sql}\nPRAGMA user_version = {m.version};\nCOMMIT;"
                )
            except aiosqlite.Error as exc:
                await conn.rollback()
                raise StorageError(f"迁移 {m.version}({m.name}) 执行失败: {exc}") from exc
            applied.append(m.version)
        return MigrateResult(
            from_version=from_version,
            to_version=await self.current_version(conn),
            applied=applied,
        )
