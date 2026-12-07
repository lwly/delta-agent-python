"""tests/unit/session 共享夹具：临时会话库。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from delta_agent_core.session.store import SessionStore
from delta_agent_shared import Message


@pytest.fixture
async def seeded_store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    """带一个项目 + 一个会话 + 一条 user 消息的真实文件库。

    ``(project_id, session_id)`` 挂在 ``store.fixture_ids`` 供用例取用。
    """
    store = await SessionStore.create(tmp_path / "seeded.db")
    project = await store.create_project("demo", str(tmp_path / "proj"))
    session = await store.create_session(project.id, title="demo session")
    await store.append_message(session.id, Message(role="user", content="你好"))
    store.fixture_ids = (project.id, session.id)  # type: ignore[attr-defined]
    yield store
    await store.close()
