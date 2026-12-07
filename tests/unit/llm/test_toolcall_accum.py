"""ToolCallAccumulator / parse_lenient_json 单测（F-05 语义等价对齐）。"""

from __future__ import annotations

import json

from delta_agent_core.llm import ToolCallAccumulator, parse_lenient_json
from delta_agent_shared import StreamEvent


def tool_delta(
    index: int, args_delta: str, id: str | None = None, name: str | None = None
) -> StreamEvent:
    return StreamEvent(
        type="tool_call_delta", index=index, id=id, name=name, args_delta=args_delta
    )


def test_parse_lenient_json_plain() -> None:
    r = parse_lenient_json('{"a": 1}')
    assert r.ok and r.value == {"a": 1}


def test_parse_lenient_json_empty() -> None:
    r = parse_lenient_json("   ")
    assert r.ok and r.value == {}


def test_parse_lenient_json_code_fence() -> None:
    r = parse_lenient_json('```json\n{"path": "a.py"}\n```')
    assert r.ok and r.value == {"path": "a.py"}


def test_parse_lenient_json_trailing_comma() -> None:
    r = parse_lenient_json('{"path": "a.py",}')
    assert r.ok and r.value == {"path": "a.py"}


def test_parse_lenient_json_truncated_repair() -> None:
    r = parse_lenient_json('{"path": "a.py", "content": "x = 1"')
    assert r.ok and r.value == {"path": "a.py", "content": "x = 1"}


def test_parse_lenient_json_unclosed_string_and_braces() -> None:
    r = parse_lenient_json('{"path": "a.py", "content": "x = 1')
    assert r.ok and r.value == {"path": "a.py", "content": "x = 1"}


def test_parse_lenient_json_unrepairable() -> None:
    r = parse_lenient_json("{not json at all ???]]")
    assert not r.ok and "invalid tool args json" in r.error


def test_accumulate_normal_fragments() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(tool_delta(0, '{"pa', id="t1", name="read_file"))
    acc.ingest(tool_delta(0, 'th": "main.py"}'))
    calls = acc.finalize()
    assert len(calls) == 1
    assert calls[0].id == "t1"
    assert calls[0].name == "read_file"
    assert json.loads(calls[0].arguments) == {"path": "main.py"}


def test_accumulate_out_of_order_indices() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(tool_delta(1, '{"path": "src"}', id="b", name="list_dir"))
    acc.ingest(tool_delta(0, '{"path": "ma', id="a", name="read_file"))
    acc.ingest(tool_delta(0, 'in.py"}'))
    calls = acc.finalize()
    assert [c.id for c in calls] == ["a", "b"]  # index 升序
    assert calls[0].name == "read_file"
    assert calls[1].name == "list_dir"


def test_truncated_args_repaired_in_finalize() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(tool_delta(0, '{"path": "a.py", "content": "x = 1"', id="t", name="write_file"))
    calls = acc.finalize()
    assert json.loads(calls[0].arguments) == {"path": "a.py", "content": "x = 1"}


def test_unrepairable_args_get_parse_error_marker() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(tool_delta(0, "not json ???", id="t", name="read_file"))
    calls = acc.finalize()
    payload = json.loads(calls[0].arguments)
    assert payload["__parse_error"]
    assert payload["__raw"] == "not json ???"
    assert not payload["__raw"].startswith("{")  # 原始片段被包裹


def test_id_fallback_call_index() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(tool_delta(3, "{}", name="read_file"))
    calls = acc.finalize()
    assert calls[0].id == "call_3"


def test_ingest_returns_completed_on_done() -> None:
    acc = ToolCallAccumulator()
    assert acc.ingest(tool_delta(0, '{"path": "a.py"}', id="t1", name="read_file")) == []
    done = acc.ingest(StreamEvent(type="tool_call_done", index=0))
    assert len(done) == 1
    assert done[0].id == "t1"
    assert acc.finalize() == []  # 已完成的调用不再重复产出


def test_has_any_and_reset() -> None:
    acc = ToolCallAccumulator()
    assert not acc.has_any()
    acc.ingest(tool_delta(0, "{", id="t", name="x"))
    assert acc.has_any()
    acc.reset()
    assert not acc.has_any()
    assert acc.finalize() == []


def test_non_tool_events_ignored() -> None:
    acc = ToolCallAccumulator()
    acc.ingest(StreamEvent(type="text_delta", text="hi"))
    acc.ingest(StreamEvent(type="usage", input_tokens=1, output_tokens=1))
    assert acc.finalize() == []
