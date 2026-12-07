"""AnthropicProvider 单测：respx 回放 SSE 分片（正常/乱序/截断/坏 JSON）。"""

from __future__ import annotations

import asyncio
import json

import pytest
import respx

from delta_agent_core.llm import ChatRequest, ToolCallAccumulator
from delta_agent_core.llm.providers import AnthropicProvider
from delta_agent_core.llm.providers.anthropic import convert_messages, split_system_for_cache
from delta_agent_shared import Message

URL = "https://api.anthropic.com/v1/messages"


def make_provider(**kwargs: object) -> AnthropicProvider:
    from delta_agent_core.llm import SseClient

    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("client", SseClient(retries=0))
    return AnthropicProvider(**kwargs)  # type: ignore[arg-type]


async def collect_events(provider: AnthropicProvider, req: ChatRequest | None = None) -> list:
    req = req or ChatRequest(messages=[Message(role="user", content="hi")])
    return [ev async for ev in provider.chat(req)]


@respx.mock
async def test_text_stream_snapshot(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_text"), chunks=5))
    events = await collect_events(make_provider())
    types = [e.type for e in events]
    assert types == ["usage", "text_delta", "text_delta", "usage", "done"]
    assert events[0].input_tokens == 25
    assert events[1].text == "Hello"
    assert events[3].output_tokens == 12


@respx.mock
async def test_tool_fragments_accumulate(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_tool"), chunks=5))
    provider = make_provider()
    acc = ToolCallAccumulator()
    async for ev in provider.chat(ChatRequest(messages=[Message(role="user", content="hi")])):
        acc.ingest(ev)
    calls = acc.finalize()
    assert len(calls) == 1
    assert calls[0].id == "toolu_01"
    assert calls[0].name == "read_file"
    assert json.loads(calls[0].arguments) == {"path": "src/main.py", "limit": 10}


@respx.mock
async def test_tool_out_of_order(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_tool_ooo"), chunks=6))
    acc = ToolCallAccumulator()
    req = ChatRequest(messages=[Message(role="user", content="hi")])
    async for ev in make_provider().chat(req):
        acc.ingest(ev)
    calls = acc.finalize()
    assert [c.id for c in calls] == ["toolu_a", "toolu_b"]
    assert json.loads(calls[0].arguments) == {"path": "src/main.py"}
    assert json.loads(calls[1].arguments) == {"path": "src"}


@respx.mock
async def test_truncated_args_repaired(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_truncated"), chunks=4))
    acc = ToolCallAccumulator()
    req = ChatRequest(messages=[Message(role="user", content="hi")])
    async for ev in make_provider().chat(req):
        acc.ingest(ev)
    calls = acc.finalize()
    assert json.loads(calls[0].arguments) == {"path": "a.py", "content": "x = 1"}


@respx.mock
async def test_vendor_error_event(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_error"), chunks=3))
    events = await collect_events(make_provider())
    assert events[-1].type == "error"
    assert events[-1].retriable is True
    assert "Overloaded" in (events[-1].message or "")


@respx.mock
async def test_bad_frame_yields_error_and_continues(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_bad_frame"), chunks=6))
    events = await collect_events(make_provider())
    types = [e.type for e in events]
    assert "error" in types  # 坏帧产出 error 事件
    assert types[-1] == "done"  # 流继续走到 done
    assert any(e.type == "text_delta" and e.text == "ok" for e in events)


@respx.mock
async def test_abort_stops_stream(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_text"), chunks=2))
    abort = asyncio.Event()
    provider = make_provider()
    events: list = []
    async for ev in provider.chat(
        ChatRequest(messages=[Message(role="user", content="hi")], abort=abort)
    ):
        events.append(ev)
        abort.set()  # 收到首帧后立即取消
    assert len(events) == 1  # 未消费完整个流


@respx.mock
async def test_request_body_construction(sse) -> None:
    route = respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_text"), chunks=2))
    provider = make_provider()
    _ = [ev async for ev in provider.chat(
        ChatRequest(
            messages=[
                Message(role="system", content="sys prompt"),
                Message(role="user", content="hi"),
            ],
            model="claude-x",
            max_tokens=100,
            temperature=0.5,
            system_static="sys prompt",
        )
    )]
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "claude-x"
    assert body["max_tokens"] == 100
    assert body["temperature"] == 0.5
    assert body["system"] == [
        {"type": "text", "text": "sys prompt", "cache_control": {"type": "ephemeral"}}
    ]


@respx.mock
async def test_list_models(sse) -> None:
    import httpx

    respx.get("https://api.anthropic.com/v1/models").mock(
        return_value=httpx.Response(
            200, json={"data": [{"id": "claude-b"}, {"id": "claude-a"}]}
        )
    )
    models = await make_provider().list_models()
    assert [m.id for m in models] == ["claude-a", "claude-b"]


@respx.mock
async def test_http_error_in_list_models(sse) -> None:
    import httpx

    respx.get("https://api.anthropic.com/v1/models").mock(
        return_value=httpx.Response(401, json={"error": {"message": "bad key"}})
    )
    with pytest.raises(httpx.HTTPStatusError):
        await make_provider().list_models()


def test_estimate_tokens_cjk_and_latin() -> None:
    provider = make_provider()
    messages = [
        Message(role="system", content="system"),  # 6 latin → 2 tokens + 4
        Message(role="user", content="你好世界"),  # 4 CJK → 4 tokens + 4
        Message(role="user", content="abcdefghij"),  # 10 latin → 4 tokens + 4
    ]
    assert provider.estimate_tokens(messages) == 22


def test_convert_messages_tool_results_merged() -> None:
    from delta_agent_shared import ToolCall

    msgs = [
        Message(role="user", content="do it"),
        Message(
            role="assistant", content="",
            tool_calls=[ToolCall(id="t1", name="a", arguments="{}")],
        ),
        Message(role="tool", content="r1", tool_call_id="t1"),
        Message(role="tool", content="r2", tool_call_id="t1"),
    ]
    out = convert_messages(msgs)
    assert len(out) == 3
    assert out[2]["role"] == "user"
    assert len(out[2]["content"]) == 2
    assert out[2]["content"][0]["tool_use_id"] == "t1"


def test_split_system_for_cache_fallback() -> None:
    blocks = split_system_for_cache("dyn only", None)
    assert len(blocks) == 1
    blocks = split_system_for_cache("static\ndyn", "static")
    assert len(blocks) == 2 and "cache_control" in blocks[0]
