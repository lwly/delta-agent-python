"""StreamEvent / AgentEvent 序列化快照与往返校验（by_alias=True 契约）。"""

from __future__ import annotations

from delta_agent_shared.events import AgentEvent, StreamEvent
from delta_agent_shared.types import (
    AgentError,
    ConfirmRequest,
    ToolCall,
    ToolResult,
    UsageSummary,
)


def test_stream_text_delta_snapshot() -> None:
    ev = StreamEvent(type="text_delta", text="你好")
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "text_delta",
        "text": "你好",
    }


def test_stream_tool_call_delta_camel_alias_snapshot() -> None:
    ev = StreamEvent(type="tool_call_delta", index=0, id="c1", name="read_file", args_delta='{"pa')
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "tool_call_delta",
        "index": 0,
        "id": "c1",
        "name": "read_file",
        "argsDelta": '{"pa',
    }


def test_stream_usage_snapshot() -> None:
    ev = StreamEvent(type="usage", input_tokens=100, output_tokens=20)
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "usage",
        "inputTokens": 100,
        "outputTokens": 20,
    }


def test_stream_roundtrip_by_alias_and_name() -> None:
    ev = StreamEvent(type="error", message="boom", retriable=False)
    assert StreamEvent.model_validate(ev.model_dump(by_alias=True)) == ev
    assert StreamEvent.model_validate(ev.model_dump()) == ev


def test_agent_tool_result_snapshot() -> None:
    call = ToolCall(id="c1", name="read_file", arguments='{"path":"note.txt"}')
    result = ToolResult(call_id="c1", ok=True, output="e2e note content")
    ev = AgentEvent(type="tool_result", turn=1, call=call, result=result, ms=12)
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "tool_result",
        "turn": 1,
        "call": {"id": "c1", "name": "read_file", "arguments": '{"path":"note.txt"}'},
        "result": {"callId": "c1", "ok": True, "output": "e2e note content"},
        "ms": 12,
    }


def test_agent_done_usage_snapshot() -> None:
    ev = AgentEvent(type="done", usage=UsageSummary(input_tokens=100, output_tokens=20, cost=0.0))
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "done",
        "usage": {"inputTokens": 100, "outputTokens": 20, "cost": 0.0},
    }


def test_agent_confirm_request_snapshot() -> None:
    req = ConfirmRequest(id="r1", tool="write_file", args={"path": "a.txt"}, reason="写文件需确认")
    ev = AgentEvent(type="confirm_request", request=req)
    dumped = ev.model_dump(by_alias=True, exclude_none=True)
    assert dumped["type"] == "confirm_request"
    assert dumped["request"] == {
        "id": "r1",
        "tool": "write_file",
        "args": {"path": "a.txt"},
        "reason": "写文件需确认",
    }
    assert AgentEvent.model_validate(dumped) == ev


def test_agent_error_payload_snapshot() -> None:
    ev = AgentEvent(type="error", error=AgentError(message="fatal", retriable=False, fatal=True))
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "error",
        "error": {"message": "fatal", "retriable": False, "fatal": True},
    }


def test_agent_compact_done_camel_aliases() -> None:
    ev = AgentEvent(type="compact_done", before_tokens=90_000, after_tokens=55_000)
    assert ev.model_dump(by_alias=True, exclude_none=True) == {
        "type": "compact_done",
        "beforeTokens": 90_000,
        "afterTokens": 55_000,
    }