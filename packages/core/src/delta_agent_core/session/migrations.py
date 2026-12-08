"""MigrationRunner：PRAGMA user_version 版本化迁移（T05，P0-14）。

本模块的「迁移」指的是会话库 schema 的单调版本推进（每迁移一个编号 + 独立事务），
不是数据内容迁移。DDL 直接翻译 TS 版 ``session/migrations.ts``（N4 拍板），编号
从 1 重新起：Python 版 v1 仅含 M1 所需五表（projects/sessions/messages/compactions/
usage）；TS 版 v4+ 的扩展列与 tasks/memories/file_changes 等表由后续任务
（T07/T08）按编号递增追加，不改写历史迁移。

SQL 全部幂等（CREATE TABLE IF NOT EXISTS），「空库」与「历史库」都能安全收敛。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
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


# v4：三层记忆表（T08，P1-02）。layer ∈ l1/l2/l3（l1 用户级、l2 动态、l3 项目级；
# l1 的 project_id 固定 USER_SCOPE，不挂具体项目）。
MIGRATION_V4_MEMORIES = """
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  layer TEXT NOT NULL DEFAULT 'l2',
  content TEXT NOT NULL,
  keywords_json TEXT NOT NULL DEFAULT '[]',
  score REAL NOT NULL DEFAULT 0,
  access_count INTEGER NOT NULL DEFAULT 0,
  last_accessed_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(project_id, layer);
"""


# v5：messages 全文检索（T08，P1-04）。FTS5 trigram tokenizer（SQLite ≥3.34）；
# content_json 存的是 Message JSON，索引列取 json_extract 的纯文本 content。
# 不支持 FTS5 的环境降级为空迁移（检索走 LIKE 兜底，见 session/search.py）。
MIGRATION_V5_MESSAGES_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
  content,
  content='messages',
  content_rowid='id',
  tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content)
  VALUES (new.id, json_extract(new.content_json, '$.content'));
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content)
  VALUES ('delete', old.id, json_extract(old.content_json, '$.content'));
END;
"""

MIGRATION_V5_NO_FTS = """
SELECT 0;
"""


# v6：文件变更快照表（T09，P1-09）。before/after 为文件全文（None = 写前不存在 /
# 写后删除场景由 before=None 表达）；path_abs 为快照时工作根解析出的绝对路径辅助
# 字段（F-37 要求，回滚/切分支联动基准）。rolled_back 由 rollback_to 逐条标记。
MIGRATION_V6_FILE_CHANGES = """
CREATE TABLE IF NOT EXISTS file_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  tool TEXT NOT NULL,
  path TEXT NOT NULL,
  path_abs TEXT NOT NULL,
  before TEXT,
  after TEXT,
  created_at TEXT NOT NULL,
  rolled_back INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_file_changes_session ON file_changes(session_id, id);
"""


# v7：sessions 增 worktree_path/worktree_branch 列（T09，P1-20 会话隔离）。
# ALTER TABLE 无 IF NOT EXISTS，按 pragma table_info 缺列才生成（幂等口径不变）。
_SESSIONS_WORKTREE_COLUMNS: tuple[str, ...] = ("worktree_path", "worktree_branch")


async def _v7_sessions_worktree_sql(conn: aiosqlite.Connection) -> str:
    async with conn.execute("PRAGMA table_info(sessions)") as cur:
        rows = await cur.fetchall()
    existing = {str(r[1]) for r in rows}
    missing = [c for c in _SESSIONS_WORKTREE_COLUMNS if c not in existing]
    if not missing:
        return "SELECT 0;"
    return ";\n".join(f"ALTER TABLE sessions ADD COLUMN {c} TEXT" for c in missing) + ";"


# v8：委派任务表（T10，P1-16）。worker_tasks 是委派场景的第三张任务表
# （glossary §4）——与 Plan 节点的 tasks 表禁止合并（污染 recover_orphans
# 语义），task_inbox 为 Router 会话的送达信箱（severity: silent/batch/interrupt）。
# 同批补 sessions.kind 列（'router' 会话标记，默认 interactive）与
# tasks.checkpoint_id 列（P1-14 checkpoint 幂等重试：节点领取前的 file_changes
# 水位，重试回滚该水位之后的变更）。
MIGRATION_V8_WORKER_DELEGATION = """
CREATE TABLE IF NOT EXISTS worker_tasks (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  router_session_id TEXT NOT NULL REFERENCES sessions(id),
  goal TEXT NOT NULL,
  acceptance TEXT NOT NULL DEFAULT '',
  executor TEXT NOT NULL DEFAULT '',
  permission_mode TEXT NOT NULL DEFAULT 'default',
  status TEXT NOT NULL DEFAULT 'queued',
  depends_on_json TEXT NOT NULL DEFAULT '[]',
  artifacts_json TEXT NOT NULL DEFAULT '[]',
  result_summary TEXT,
  failure_kind TEXT,
  decision_json TEXT,
  attempt INTEGER NOT NULL DEFAULT 0,
  worker_session_id TEXT UNIQUE,
  started_at TEXT,
  lease_expires_at TEXT,
  heartbeat_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_worker_tasks_project ON worker_tasks(project_id, status);
CREATE INDEX IF NOT EXISTS idx_worker_tasks_router ON worker_tasks(router_session_id, status);
CREATE TABLE IF NOT EXISTS task_inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  router_session_id TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'batch',
  payload TEXT NOT NULL DEFAULT '{}',
  delivered_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_inbox_router ON task_inbox(router_session_id, id);
"""

_DELEGATION_COLUMNS: tuple[tuple[str, str, str], ...] = (
    # (表, 列, 定义)
    ("sessions", "kind", "TEXT NOT NULL DEFAULT 'interactive'"),
    ("tasks", "checkpoint_id", "INTEGER"),
)


async def _v8_delegation_columns_sql(conn: aiosqlite.Connection) -> str:
    stmts: list[str] = [MIGRATION_V8_WORKER_DELEGATION.strip()]
    for table, column, definition in _DELEGATION_COLUMNS:
        async with conn.execute(f"PRAGMA table_info({table})") as cur:
            rows = await cur.fetchall()
        existing = {str(r[1]) for r in rows}
        if column not in existing:
            stmts.append(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    return ";\n".join(stmts) + ";"


# v9：usage 表 model/created_at 列 + 索引（T10 提前落地 P1-12 的迁移；报告
# 聚合归 T13）。列在 v1 基线已含（新库直接命中 IF NOT EXISTS 分支），历史库
# 经 sql_fn 缺列才 ALTER；索引供「按模型分摊费用」（F-58 billing per executor）。
MIGRATION_V9_USAGE_MODEL = """
CREATE INDEX IF NOT EXISTS idx_usage_model_created ON usage(model, created_at);
"""

_USAGE_MODEL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("model", "TEXT NOT NULL DEFAULT ''"),
    ("created_at", "TEXT NOT NULL"),
)


async def _v9_usage_model_sql(conn: aiosqlite.Connection) -> str:
    stmts: list[str] = []
    async with conn.execute("PRAGMA table_info(usage)") as cur:
        rows = await cur.fetchall()
    existing = {str(r[1]) for r in rows}
    for column, definition in _USAGE_MODEL_COLUMNS:
        if column not in existing:
            stmts.append(f"ALTER TABLE usage ADD COLUMN {column} {definition}")
    stmts.append(MIGRATION_V9_USAGE_MODEL.strip())
    return ";\n".join(stmts) + ";"


# v10：sessions 增 expert/expert_type 列（T11，P1-17 专家绑定）。绑定随会话
# 持久（切换专家=新建会话）；包已删时 send 期按名重查降级为无专家。
_SESSIONS_EXPERT_COLUMNS: tuple[str, ...] = ("expert", "expert_type")


async def _v10_sessions_expert_sql(conn: aiosqlite.Connection) -> str:
    async with conn.execute("PRAGMA table_info(sessions)") as cur:
        rows = await cur.fetchall()
    existing = {str(r[1]) for r in rows}
    missing = [c for c in _SESSIONS_EXPERT_COLUMNS if c not in existing]
    if not missing:
        return "SELECT 0;"
    return ";\n".join(f"ALTER TABLE sessions ADD COLUMN {c} TEXT" for c in missing) + ";"


def _fts5_supported() -> bool:
    try:
        import sqlite3

        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(content, tokenize='trigram')")
            return True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — 任何失败都按不支持处理，走 LIKE 兜底
        return False


#: 迁移 SQL 提供器：需要按当前库内省生成 SQL 时使用（如缺列才 ALTER）
SqlProvider = Callable[[aiosqlite.Connection], Awaitable[str]]


@dataclass(frozen=True)
class Migration:
    """单条迁移：``version`` 即应用后的 user_version 值，SQL 必须幂等。"""

    version: int
    name: str
    sql: str = ""
    sql_fn: SqlProvider | None = None


MIGRATIONS: list[Migration] = [
    Migration(version=1, name="baseline-core-tables", sql=MIGRATION_V1_BASELINE),
    # 并发 append 时 MAX+1 会算出重复 seq，UNIQUE 让冲突 loud fail（调用方重试），
    # 而不是静默错序
    Migration(version=2, name="messages-unique-session-seq", sql=MIGRATION_V2_MESSAGE_SEQ_UNIQUE),
    Migration(version=3, name="plan-tasks-table", sql=MIGRATION_V3_TASKS),
    Migration(version=4, name="memories-table", sql=MIGRATION_V4_MEMORIES),
    Migration(
        version=5,
        name="messages-fts",
        sql=MIGRATION_V5_MESSAGES_FTS if _fts5_supported() else MIGRATION_V5_NO_FTS,
    ),
    Migration(version=6, name="file-changes-table", sql=MIGRATION_V6_FILE_CHANGES),
    Migration(version=7, name="sessions-worktree-columns", sql_fn=_v7_sessions_worktree_sql),
    Migration(version=8, name="worker-delegation-tables", sql_fn=_v8_delegation_columns_sql),
    Migration(version=9, name="usage-model-columns", sql_fn=_v9_usage_model_sql),
    Migration(version=10, name="sessions-expert-columns", sql_fn=_v10_sessions_expert_sql),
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
            sql = m.sql if m.sql_fn is None else await m.sql_fn(conn)
            try:
                await conn.executescript(
                    f"BEGIN;\n{sql}\nPRAGMA user_version = {m.version};\nCOMMIT;"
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
