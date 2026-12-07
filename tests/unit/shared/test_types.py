"""基础类型契约：默认值、Literal 校验、JSON 字符串语义。"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from delta_agent_shared.types import (
    GenParams,
    Message,
    RunContext,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
    UsageSummary,
)


def test_run_context_defaults() -> None:
    ctx = RunContext(session_id="s1", project_id="p1", mode="react")
    assert ctx.max_turns == 50
    assert ctx.model_dump(by_alias=True)["sessionId"] == "s1"


def test_run_context_rejects_unknown_mode() -> None:
    with pytest.raises(ValidationError):
        RunContext(session_id="s1", project_id="p1", mode="yolo")  # type: ignore[arg-type]


def test_tool_call_arguments_is_json_string() -> None:
    call = ToolCall(id="c1", name="read_file", arguments='{"path": "note.txt"}')
    assert isinstance(call.arguments, str)
    assert json.loads(call.arguments) == {"path": "note.txt"}


def test_tool_result_error_optional() -> None:
    ok = ToolResult(call_id="c1", ok=True, output="done")
    assert ok.error is None
    bad = ToolResult(call_id="c1", ok=False, output="", error="not found")
    assert bad.model_dump(by_alias=True, exclude_none=True)["callId"] == "c1"


def test_message_tool_extensions_roundtrip() -> None:
    msg = Message(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="c1", name="read_file", arguments="{}")],
    )
    assert Message.model_validate(msg.model_dump(by_alias=True)) == msg
    tool_msg = Message(role="tool", content="observation", tool_call_id="c1")
    assert tool_msg.model_dump(by_alias=True, exclude_none=True)["toolCallId"] == "c1"


def test_usage_and_summary() -> None:
    u = Usage(input_tokens=10, output_tokens=5)
    assert u.cost_usd is None
    s = UsageSummary(input_tokens=10, output_tokens=5, cost=0.001)
    assert s.model_dump(by_alias=True) == {"inputTokens": 10, "outputTokens": 5, "cost": 0.001}


def test_tool_spec_json_serializable() -> None:
    spec = ToolSpec(
        name="read_file",
        description="读取文件",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
    )
    assert json.loads(spec.model_dump_json(by_alias=True))["name"] == "read_file"


def test_gen_params_defaults() -> None:
    p = GenParams()
    assert p.max_tokens is None
    assert p.temperature is None