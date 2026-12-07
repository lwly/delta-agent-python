"""T03 工具体系测试共享 fixture。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from delta_agent_core.tools.base import ConfirmResult, ToolContext
from delta_agent_shared.types import ConfirmRequest

ConfirmHandler = Callable[[ConfirmRequest], Awaitable[ConfirmResult]]


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """模拟项目根目录。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def ctx(project_dir: Path) -> ToolContext:
    return ToolContext(session_id="s1", project_id="p1", project_root=str(project_dir))


@pytest.fixture
def auto_approve() -> ConfirmHandler:
    async def handler(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=True)

    return handler


@pytest.fixture
def auto_reject() -> ConfirmHandler:
    async def handler(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=False, reason="nope")

    return handler
