"""FileChangeStore：文件变更快照存储与回滚（T09，P1-09）。

「写前自动快照 checkpoint」：write_file/edit_file 执行前经 ToolContext 注入的
本存储把 before/after 落库（file_changes 表）；``rollback_to`` 一键回滚任意
检查点（含后续变更按 id 倒序逐条回退，逐条标记 rolled_back）。

约定（决策口径）：

- 快照保留绝对路径辅助字段 path_abs（相对路径以**当前工作根**解析，由调用方
  —— 工具层持有 ctx.project_root —— 在写入时解析并传入，回滚/切分支联动基准）；
- 单条文件恢复失败不阻断其余条目（best-effort，错误收集进结果不抛）；
- 本存储不依赖 session 包（避免 import 环），直接持有 aiosqlite 连接。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
from pydantic import BaseModel


def _now() -> str:
    return datetime.now(UTC).isoformat()


class FileChangeRecord(BaseModel):
    """file_changes 表行。"""

    id: int
    session_id: str
    tool: str
    path: str
    path_abs: str
    before: str | None = None
    after: str | None = None
    created_at: str
    rolled_back: bool = False


class FileChangeFile(BaseModel):
    """diff 汇总的按文件聚合条目（每文件取最近一条记录）。"""

    id: int
    path: str
    tool: str
    rolled_back: bool
    created_at: str


class FileChangeSummary(BaseModel):
    """会话级 diff 汇总。"""

    session_id: str
    total: int
    rolled_back: int
    pending: int
    files: list[FileChangeFile]


class RollbackResult(BaseModel):
    """一次 rollback_to 的结构化结果（best-effort，错误收集不抛）。"""

    ok: bool
    session_id: str
    rolled_back_ids: list[int] = []
    restored: list[str] = []
    errors: list[str] = []


def _row_to_record(row: aiosqlite.Row) -> FileChangeRecord:
    return FileChangeRecord(
        id=int(row["id"]),
        session_id=row["session_id"],
        tool=row["tool"],
        path=row["path"],
        path_abs=row["path_abs"],
        before=row["before"],
        after=row["after"],
        created_at=row["created_at"],
        rolled_back=bool(row["rolled_back"]),
    )


class FileChangeStore:
    """文件变更快照存储（与 sessions 同库同连接）。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    async def record_change(
        self,
        session_id: str,
        tool: str,
        path: str,
        path_abs: str,
        *,
        before: str | None,
        after: str | None,
    ) -> int:
        """落一条快照（before=None 表示写前文件不存在）。返回记录 id。"""
        cur = await self.conn.execute(
            "INSERT INTO file_changes "
            "(session_id, tool, path, path_abs, before, after, created_at, rolled_back) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            (session_id, tool, path, path_abs, before, after, _now()),
        )
        await self.conn.commit()
        return int(cur.lastrowid or 0)

    async def list_changes(self, session_id: str) -> list[FileChangeRecord]:
        """全部快照（按 id 升序 = 写入顺序）。"""
        async with self.conn.execute(
            "SELECT * FROM file_changes WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_record(r) for r in rows]

    async def last_change_id(self, session_id: str) -> int:
        """当前快照水位（最大 id，无记录为 0）——P1-14 checkpoint 幂等重试用。"""
        async with self.conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS m FROM file_changes WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["m"]) if row is not None else 0

    async def pending_changes(self, session_id: str) -> list[FileChangeRecord]:
        """未回滚快照（按 id 升序）。"""
        async with self.conn.execute(
            "SELECT * FROM file_changes WHERE session_id = ? AND rolled_back = 0 "
            "ORDER BY id ASC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_record(r) for r in rows]

    async def summary(self, session_id: str) -> FileChangeSummary:
        """会话级 diff 汇总：计数 + 按文件聚合（每文件取最近一条）。"""
        records = await self.list_changes(session_id)
        latest: dict[str, FileChangeRecord] = {}
        for rec in records:
            latest[rec.path] = rec
        return FileChangeSummary(
            session_id=session_id,
            total=len(records),
            rolled_back=sum(1 for r in records if r.rolled_back),
            pending=sum(1 for r in records if not r.rolled_back),
            files=[
                FileChangeFile(
                    id=r.id,
                    path=r.path,
                    tool=r.tool,
                    rolled_back=r.rolled_back,
                    created_at=r.created_at,
                )
                for r in sorted(latest.values(), key=lambda r: r.id)
            ],
        )

    async def rollback_to(
        self,
        session_id: str,
        project_root: str,
        before_id: int | None = None,
    ) -> RollbackResult:
        """一键回滚：恢复该检查点（含其后）全部未回滚变更。

        ``before_id=None`` 回滚会话全部未回滚变更；给定 id 时回滚该检查点及其
        后续变更（按 id 倒序逐条恢复 before，使中间态被后条覆盖的问题不存在）。
        恢复目标以 path_abs 为准（非绝对路径时以 project_root 兜底解析）；
        before=None 恢复为「文件不存在」（删除）。逐条标记 rolled_back。
        """
        result = RollbackResult(ok=True, session_id=session_id)
        pending = await self.pending_changes(session_id)
        if before_id is not None:
            known = {r.id for r in await self.list_changes(session_id)}
            if before_id not in known:
                result.ok = False
                result.errors.append(f"检查点不存在: {before_id}")
                return result
            targets = [r for r in pending if r.id >= before_id]
        else:
            targets = pending
        for rec in reversed(targets):  # 后写的先回退
            target = Path(rec.path_abs)
            if not target.is_absolute():
                target = (Path(project_root) / rec.path).resolve()
            try:
                if rec.before is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(rec.before, encoding="utf-8")
            except OSError as exc:
                result.errors.append(f"恢复失败 {rec.path}: {exc}")
                continue
            await self.conn.execute(
                "UPDATE file_changes SET rolled_back = 1 WHERE id = ?",
                (rec.id,),
            )
            result.rolled_back_ids.append(rec.id)
            result.restored.append(rec.path)
        await self.conn.commit()
        result.ok = not result.errors
        return result


__all__ = [
    "FileChangeFile",
    "FileChangeRecord",
    "FileChangeStore",
    "FileChangeSummary",
    "RollbackResult",
]
