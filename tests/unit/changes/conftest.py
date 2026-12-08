"""tests/unit/changes 共享夹具：临时会话库 + FileChangeStore + 临时项目目录。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_agent_core.changes.store import FileChangeStore
from delta_agent_core.session.store import SessionStore


@pytest.fixture
async def change_env(tmp_path: Path) -> AsyncIterator[SimpleNamespace]:
    """带一个项目 + 一个会话的库；root 为真实存在的项目目录。"""
    store = await SessionStore.create(tmp_path / "agent.db")
    root = tmp_path / "proj"
    root.mkdir()
    project = await store.create_project("demo", str(root))
    session = await store.create_session(project.id)
    yield SimpleNamespace(
        store=store,
        changes=FileChangeStore(store.conn),
        session_id=session.id,
        root=root,
    )
    await store.close()
