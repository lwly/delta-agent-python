"""SessionStore：会话库五表 CRUD + 软删除/恢复/purge（T05，P0-14）。

本模块的「存储」指的是 projects/sessions/messages/compactions/usage 五表的
持久化读写，不是会话编排（那是 ``service.py`` 的 SessionService）。

约定：软删除统一 ``deleted_at``（会话软删同时置 status='deleted'）；原始消息
永不删除（purge 为显式物理删除的例外路径）；项目 purge 级联物理删除其全部
会话数据。行为对齐 TS 版 ``session/store.ts``（M1 子集）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import aiosqlite
from pydantic import BaseModel

from delta_agent_shared import Message, StorageError, UsageSummary

from .db import fetch_all, fetch_one, open_db
from .migrations import MigrationRunner

TrashKind = Literal["project", "session"]

SESSION_COLUMNS = (
    "id, project_id, title, mode, model, kind, status, created_at, updated_at, deleted_at, "
    "worktree_path, worktree_branch, expert, expert_type"
)


class ProjectRow(BaseModel):
    """projects 表行。"""

    id: str
    name: str
    root_path: str
    created_at: str
    deleted_at: str | None = None


class SessionRow(BaseModel):
    """sessions 表行。

    ``worktree_path``/``worktree_branch`` 为会话隔离挂载（T09 P1-20；None =
    未挂载，工作根为主工作区）。``kind`` 为会话种类（T10：'router' = 委派
    Router 会话；v8 前的历史行缺列回退 'interactive'）。``expert``/``expert_type``
    为会话绑定的专家包（T11 P1-17；None = 未绑定，切换专家=新建会话）。
    """

    id: str
    project_id: str
    title: str
    mode: str
    model: str
    kind: str = "interactive"
    status: str
    created_at: str
    updated_at: str
    deleted_at: str | None = None
    worktree_path: str | None = None
    worktree_branch: str | None = None
    expert: str | None = None
    expert_type: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_session(row: aiosqlite.Row) -> SessionRow:
    keys = row.keys()
    return SessionRow(
        id=row["id"],
        project_id=row["project_id"],
        title=row["title"],
        mode=row["mode"],
        model=row["model"],
        kind=row["kind"] if "kind" in keys else "interactive",
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        deleted_at=row["deleted_at"],
        worktree_path=row["worktree_path"] if "worktree_path" in keys else None,
        worktree_branch=row["worktree_branch"] if "worktree_branch" in keys else None,
        expert=row["expert"] if "expert" in keys else None,
        expert_type=row["expert_type"] if "expert_type" in keys else None,
    )


def _row_to_project(row: aiosqlite.Row) -> ProjectRow:
    return ProjectRow(
        id=row["id"],
        name=row["name"],
        root_path=row["root_path"],
        created_at=row["created_at"],
        deleted_at=row["deleted_at"],
    )


class SessionStore:
    """异步会话存储（持有单连接；进程生命周期内复用）。"""

    def __init__(self, conn: aiosqlite.Connection, file: Path) -> None:
        self.conn = conn
        self.file = file
        self.schema_version: int = 0

    @classmethod
    async def create(cls, db_path: Path) -> SessionStore:
        """打开连接并自动迁移到最新版本（对齐 TS SessionStore 构造语义）。"""
        conn = await open_db(db_path)
        store = cls(conn, db_path)
        result = await MigrationRunner().apply_all(conn)
        store.schema_version = result.to_version
        return store

    async def close(self) -> None:
        await self.conn.close()

    # ── projects ──────────────────────────────────────────────────────────────

    async def find_project_by_root(self, root_path: str) -> ProjectRow | None:
        row = await fetch_one(
            self.conn,
            "SELECT id, name, root_path, created_at, deleted_at FROM projects "
            "WHERE root_path = ? AND deleted_at IS NULL",
            (str(Path(root_path).resolve()),),
        )
        return _row_to_project(row) if row is not None else None

    async def revive_project_by_root(self, root_path: str) -> ProjectRow | None:
        """复活同路径的软删除项目：UNIQUE(root_path) 不区分软删行，不复活会撞唯一索引。"""
        resolved = str(Path(root_path).resolve())
        await self.conn.execute(
            "UPDATE projects SET deleted_at = NULL WHERE root_path = ? AND deleted_at IS NOT NULL",
            (resolved,),
        )
        await self.conn.commit()
        return await self.find_project_by_root(resolved)

    async def create_project(self, name: str, root_path: str) -> ProjectRow:
        resolved = str(Path(root_path).resolve())
        project_id = str(uuid.uuid4())
        try:
            await self.conn.execute(
                "INSERT INTO projects (id, name, root_path, created_at) VALUES (?, ?, ?, ?)",
                (project_id, name, resolved, _now()),
            )
            await self.conn.commit()
        except aiosqlite.IntegrityError as exc:
            raise StorageError(f"项目路径已注册: {resolved}") from exc
        row = await fetch_one(self.conn, "SELECT * FROM projects WHERE id = ?", (project_id,))
        assert row is not None
        return _row_to_project(row)

    async def get_project(self, project_id: str) -> ProjectRow | None:
        row = await fetch_one(
            self.conn,
            "SELECT * FROM projects WHERE id = ? AND deleted_at IS NULL",
            (project_id,),
        )
        return _row_to_project(row) if row is not None else None

    async def list_projects(self) -> list[ProjectRow]:
        rows = await fetch_all(
            self.conn,
            "SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY created_at ASC",
        )
        return [_row_to_project(r) for r in rows]

    # ── sessions ──────────────────────────────────────────────────────────────

    async def create_session(
        self,
        project_id: str,
        *,
        title: str = "New session",
        mode: str = "react",
        model: str = "",
        kind: str = "interactive",
        expert: str | None = None,
        expert_type: str | None = None,
    ) -> SessionRow:
        session_id = str(uuid.uuid4())
        now = _now()
        await self.conn.execute(
            "INSERT INTO sessions (id, project_id, title, mode, model, kind, expert, expert_type, status, created_at, updated_at)"  # noqa: E501
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (session_id, project_id, title, mode, model, kind, expert, expert_type, now, now),
        )
        await self.conn.commit()
        row = await fetch_one(
            self.conn, f"SELECT {SESSION_COLUMNS} FROM sessions WHERE id = ?", (session_id,)
        )
        assert row is not None
        return _row_to_session(row)

    async def get_session(self, session_id: str) -> SessionRow | None:
        row = await fetch_one(
            self.conn,
            f"SELECT {SESSION_COLUMNS} FROM sessions WHERE id = ? AND deleted_at IS NULL",
            (session_id,),
        )
        return _row_to_session(row) if row is not None else None

    async def list_sessions(self, project_id: str) -> list[SessionRow]:
        rows = await fetch_all(
            self.conn,
            f"SELECT {SESSION_COLUMNS} FROM sessions "
            "WHERE project_id = ? AND deleted_at IS NULL ORDER BY updated_at DESC",
            (project_id,),
        )
        return [_row_to_session(r) for r in rows]

    async def latest_session(self, project_id: str) -> SessionRow | None:
        sessions = await self.list_sessions(project_id)
        return sessions[0] if sessions else None

    async def touch_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        status: str | None = None,
        model: str | None = None,
    ) -> None:
        sets = ["updated_at = ?"]
        params: list[str] = [_now()]
        if title is not None:
            sets.append("title = ?")
            params.append(title)
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if model is not None:
            sets.append("model = ?")
            params.append(model)
        params.append(session_id)
        await self.conn.execute(
            f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", tuple(params)
        )
        await self.conn.commit()

    # ── worktree 会话隔离（T09，P1-20）────────────────────────────────────────

    async def set_worktree(self, session_id: str, path: str, branch: str) -> None:
        """挂载会话隔离 worktree（工作根持久字段）。"""
        await self.conn.execute(
            "UPDATE sessions SET worktree_path = ?, worktree_branch = ?, updated_at = ? "
            "WHERE id = ?",
            (path, branch, _now(), session_id),
        )
        await self.conn.commit()

    async def clear_worktree(self, session_id: str) -> None:
        """摘除 worktree 挂载（回退主工作区）。"""
        await self.conn.execute(
            "UPDATE sessions SET worktree_path = NULL, worktree_branch = NULL, "
            "updated_at = ? WHERE id = ?",
            (_now(), session_id),
        )
        await self.conn.commit()

    # ── messages ──────────────────────────────────────────────────────────────

    async def append_message(self, session_id: str, msg: Message) -> int:
        """追加消息（原始消息永不删除），返回落库 id。

        seq 用 MAX+1 计算；并发写入撞 UNIQUE(session_id, seq) 时重读再试，
        让冲突 loud fail 修复而非静默错序。
        """
        for _ in range(3):
            row = await fetch_one(
                self.conn,
                "SELECT COALESCE(MAX(seq), 0) AS s FROM messages WHERE session_id = ?",
                (session_id,),
            )
            seq = (row["s"] if row is not None else 0) + 1
            try:
                cur = await self.conn.execute(
                    "INSERT INTO messages (session_id, seq, role, content_json, tokens, created_at)"  # noqa: E501
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (session_id, seq, msg.role, msg.model_dump_json(), 0, _now()),
                )
            except aiosqlite.IntegrityError:
                continue  # 并发竞争 seq：重读 MAX 后重试
            await self.conn.commit()
            await self.touch_session(session_id)
            return int(cur.lastrowid or 0)
        raise StorageError(f"append_message 重试后仍冲突: session={session_id}")

    async def list_messages(self, session_id: str) -> list[Message]:
        rows = await fetch_all(
            self.conn,
            "SELECT content_json FROM messages WHERE session_id = ? ORDER BY seq ASC",
            (session_id,),
        )
        return [Message.model_validate_json(r["content_json"]) for r in rows]

    # ── compactions / usage ───────────────────────────────────────────────────

    async def record_compaction(
        self, session_id: str, before_tokens: int, after_tokens: int, summary: str
    ) -> None:
        await self.conn.execute(
            "INSERT INTO compactions (session_id, before_tokens, after_tokens, summary_json, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, before_tokens, after_tokens, json.dumps({"summary": summary}), _now()),
        )
        await self.conn.commit()

    async def append_usage(
        self, session_id: str, turn: int, usage: UsageSummary, model: str = ""
    ) -> None:
        await self.conn.execute(
            "INSERT INTO usage (session_id, turn, input_tokens, output_tokens, cost_usd, model, created_at) "  # noqa: E501
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                turn,
                usage.input_tokens,
                usage.output_tokens,
                usage.cost,
                model,
                _now(),
            ),
        )
        await self.conn.commit()

    # ── 软删除 / 恢复 / purge ─────────────────────────────────────────────────

    async def soft_delete(self, kind: TrashKind, item_id: str) -> None:
        now = _now()
        if kind == "project":
            # 项目软删级联软删其存活会话（对齐 TS softDeleteProject）
            await self.conn.execute(
                "UPDATE projects SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                (now, item_id),
            )
            await self.conn.execute(
                "UPDATE sessions SET deleted_at = ?, status = 'deleted' "
                "WHERE project_id = ? AND deleted_at IS NULL",
                (now, item_id),
            )
        elif kind == "session":
            await self.conn.execute(
                "UPDATE sessions SET deleted_at = ?, status = 'deleted' WHERE id = ?",
                (now, item_id),
            )
        else:  # pragma: no cover — Literal 类型收口
            raise StorageError(f"未知的软删除对象类型: {kind}")
        await self.conn.commit()

    async def restore(self, kind: TrashKind, item_id: str) -> None:
        if kind == "project":
            row = await fetch_one(
                self.conn, "SELECT deleted_at FROM projects WHERE id = ?", (item_id,)
            )
            if row is None or row["deleted_at"] is None:
                raise StorageError("project not found in trash")
            project_deleted_at = row["deleted_at"]
            await self.conn.execute(
                "UPDATE projects SET deleted_at = NULL WHERE id = ?", (item_id,)
            )
            # 对称级联恢复：仅复活随项目级联软删的会话（按同一 deleted_at 匹配），
            # 不波及此前被单独软删的会话
            await self.conn.execute(
                "UPDATE sessions SET deleted_at = NULL, status = 'active' "
                "WHERE project_id = ? AND deleted_at = ?",
                (item_id, project_deleted_at),
            )
        elif kind == "session":
            row = await fetch_one(
                self.conn,
                "SELECT p.deleted_at AS p_deleted FROM sessions s "
                "JOIN projects p ON p.id = s.project_id WHERE s.id = ?",
                (item_id,),
            )
            if row is None:
                raise StorageError("session not found in trash")
            if row["p_deleted"] is not None:
                raise StorageError("project is in trash; restore the project first")
            await self.conn.execute(
                "UPDATE sessions SET deleted_at = NULL, status = 'active' WHERE id = ?",
                (item_id,),
            )
        else:  # pragma: no cover
            raise StorageError(f"未知的恢复对象类型: {kind}")
        await self.conn.commit()

    async def purge(self, kind: TrashKind, item_id: str) -> None:
        """物理删除：会话级联其消息/压缩/用量；项目级联其全部会话。"""
        if kind == "session":
            await self._purge_session(item_id)
        elif kind == "project":
            rows = await fetch_all(
                self.conn, "SELECT id FROM sessions WHERE project_id = ?", (item_id,)
            )
            for r in rows:
                await self._purge_session(r["id"])
            await self.conn.execute("DELETE FROM sessions WHERE project_id = ?", (item_id,))
            await self.conn.execute("DELETE FROM projects WHERE id = ?", (item_id,))
        else:  # pragma: no cover
            raise StorageError(f"未知的清除对象类型: {kind}")
        await self.conn.commit()

    async def _purge_session(self, session_id: str) -> None:
        await self.conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        await self.conn.execute("DELETE FROM compactions WHERE session_id = ?", (session_id,))
        await self.conn.execute("DELETE FROM usage WHERE session_id = ?", (session_id,))
        await self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
