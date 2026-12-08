"""write_file/edit_file 快照消费（T09 P1-09）：ctx.changes 注入时写前快照，None 直通。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from delta_agent_core.changes.store import FileChangeStore
from delta_agent_core.session.store import SessionStore
from delta_agent_core.tools.base import ConfirmResult, ToolContext, ToolResult
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.types import ConfirmRequest, ToolCall


@pytest.fixture
def registry() -> ToolRegistry:
    r = ToolRegistry()
    r.register_builtins()
    return r


async def run(registry: ToolRegistry, name: str, args: dict, ctx: ToolContext) -> ToolResult:
    [result] = await registry.execute_all(
        [ToolCall(id="c", name=name, arguments=json.dumps(args))], ctx
    )
    return result


@pytest.fixture
async def snapshot_env(
    project_dir: Path, tmp_path: Path
) -> AsyncIterator[tuple[ToolContext, SessionStore]]:
    """带 FileChangeStore 的 ToolContext（file_changes 落独立临时库）+ 自动批准确认流。"""
    store = await SessionStore.create(tmp_path / "snap.db")
    project = await store.create_project("demo", str(project_dir))
    session = await store.create_session(project.id)

    async def approve(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=True)

    ctx = ToolContext(
        session_id=session.id,
        project_id=project.id,
        project_root=str(project_dir),
        changes=FileChangeStore(store.conn),
        confirm=approve,
    )
    yield ctx, store
    await store.close()


async def test_write_file_snapshots_change(
    snapshot_env: tuple[ToolContext, SessionStore], registry: ToolRegistry
) -> None:
    ctx, _ = snapshot_env
    assert ctx.changes is not None
    r1 = await run(registry, "write_file", {"path": "new.txt", "content": "v1"}, ctx)
    assert r1.ok
    r2 = await run(
        registry,
        "edit_file",
        {"path": "new.txt", "old_string": "v1", "new_string": "v2"},
        ctx,
    )
    assert r2.ok
    records = await ctx.changes.list_changes(ctx.session_id)
    assert [(r.tool, r.before, r.after) for r in records] == [
        ("write_file", None, "v1"),
        ("edit_file", "v1", "v2"),
    ]
    assert records[0].path_abs == str(Path(ctx.project_root, "new.txt"))


async def test_rollback_restores_via_ctx_store(
    snapshot_env: tuple[ToolContext, SessionStore], registry: ToolRegistry
) -> None:
    ctx, _ = snapshot_env
    assert ctx.changes is not None
    existing = Path(ctx.project_root, "src", "main.py")
    before = existing.read_text(encoding="utf-8")
    await run(
        registry,
        "edit_file",
        {"path": "src/main.py", "old_string": "hello", "new_string": "world"},
        ctx,
    )
    assert "world" in existing.read_text(encoding="utf-8")
    result = await ctx.changes.rollback_to(ctx.session_id, ctx.project_root)
    assert result.ok
    assert existing.read_text(encoding="utf-8") == before


async def test_no_changes_store_passthrough(
    project_dir: Path, registry: ToolRegistry
) -> None:
    """ctx.changes 为 None：行为与历史完全一致（直通）。"""

    async def approve(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=True)

    ctx = ToolContext(
        session_id="s1", project_id="p1", project_root=str(project_dir), confirm=approve
    )
    result = await run(registry, "write_file", {"path": "out.txt", "content": "x"}, ctx)
    assert result.ok
    assert Path(project_dir, "out.txt").read_text(encoding="utf-8") == "x"
