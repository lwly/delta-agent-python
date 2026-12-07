"""EngineHub 分派单测（T04 验收 5）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from delta_agent_core.engine import EngineHub
from delta_agent_shared import DeltaError, RunContext


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [event async for event in gen]


def make_ctx() -> RunContext:
    return RunContext(session_id="s1", project_id="p1", mode="react")


async def test_react_dispatch_end_to_end(
    hub_with_react: tuple[EngineHub, Any],
    run_input: Any,
) -> None:
    hub, provider = hub_with_react
    events = await collect(hub.dispatch("react", run_input("你好"), make_ctx()))
    assert events[-1].type == "done"
    assert provider.calls and provider.calls[0].messages[0].content == "你好"


def test_unimplemented_mode_rejected() -> None:
    hub = EngineHub()
    for mode in ("plan_execute", "multi_agent"):
        with pytest.raises(DeltaError) as exc_info:
            hub.dispatch(mode, None, make_ctx())  # type: ignore[arg-type]
        assert exc_info.value.code == "engine_not_implemented"
        assert "T07" in str(exc_info.value)


def test_unregistered_react_rejected() -> None:
    hub = EngineHub()
    with pytest.raises(DeltaError):
        hub.dispatch("react", None, make_ctx())  # type: ignore[arg-type]
