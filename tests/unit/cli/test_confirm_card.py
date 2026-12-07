"""Rich 确认卡单测（T05 验收 3）：允许 / 编辑 / 拒绝三分支。"""

from __future__ import annotations

import pytest

from delta_agent_cli.confirm_card import render_and_wait
from delta_agent_shared import ConfirmRequest

_REQ = ConfirmRequest(
    id="c1",
    tool="write_file",
    args={"path": "out.txt", "content": "hello"},
    reason="工具 write_file 属高危操作，需要确认",
)


@pytest.fixture
def patch_ask(monkeypatch: pytest.MonkeyPatch):
    """替换 rich Prompt.ask：按序返回答案序列（模拟终端输入）。"""
    answers: list[str] = []

    def _fake_ask(prompt: str, **kwargs: object) -> str:
        assert answers, f"意外的 Prompt.ask: {prompt}"
        return answers.pop(0)

    monkeypatch.setattr("delta_agent_cli.confirm_card.rich.prompt.Prompt.ask", _fake_ask)
    return answers


async def test_approve(patch_ask: list[str]) -> None:
    patch_ask.append("a")
    result = await render_and_wait(_REQ)
    assert result.approved is True
    assert result.args is None


async def test_reject(patch_ask: list[str]) -> None:
    patch_ask.append("n")
    result = await render_and_wait(_REQ)
    assert result.approved is False
    assert result.reason is not None


async def test_edit_args(patch_ask: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    patch_ask.extend(["e", '{"path": "edited.txt", "content": "hi"}'])
    result = await render_and_wait(_REQ)
    assert result.approved is True
    assert result.args is not None
    assert result.args["path"] == "edited.txt"


async def test_edit_invalid_json_retries(
    patch_ask: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_ask.extend(["e", "not-json", "e", '{"path": "fixed.txt"}'])
    result = await render_and_wait(_REQ)
    assert result.approved is True
    assert result.args is not None
    assert result.args["path"] == "fixed.txt"


async def test_edit_empty_keeps_original(patch_ask: list[str]) -> None:
    patch_ask.extend(["e", ""])
    result = await render_and_wait(_REQ)
    assert result.approved is True
    assert result.args is not None
    assert result.args == {"path": "out.txt", "content": "hello"}
