"""tests/unit/router 共享夹具：临时会话库 + 项目/Router 会话。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from delta_agent_core.session.store import SessionStore


@pytest.fixture
async def seeded_store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    store = await SessionStore.create(tmp_path / "router.db")
    project = await store.create_project("demo", str(tmp_path / "proj"))
    router = await store.create_session(project.id, title="[router] demo", kind="router")
    store.fixture_ids = (project.id, router.id)  # type: ignore[attr-defined]
    yield store
    await store.close()
