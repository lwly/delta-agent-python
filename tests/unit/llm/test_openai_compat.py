"""OpenAICompatProvider 单测：respx 回放 SSE 分片 + 消息转换防御。"""

from __future__ import annotations

import json

import httpx
import respx

from delta_agent_core.llm import ChatRequest, SseClient, ToolCallAccumulator
from delta_agent_core.llm.providers import OpenAICompatProvider
from delta_agent_core.llm.providers.openai_compat import convert_messages
from delta_agent_shared import Message, ToolCall

URL = "https://api.openai.com/v1/chat/completions"


def make_provider(**kwargs: object) -> OpenAICompatProvider:
    kwargs.setdefault("provider_id", "openai")
    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("client", SseClient(retries=0))
    return OpenAICompatProvider(**kwargs)  # type: ignore[arg-type]


async def collect(provider: OpenAICompatProvider, req: ChatRequest | None = None) -> list:
    req = req or ChatRequest(messages=[Message(role="user", content="hi")])
    return [ev async for ev in provider.chat(req)]


@respx.mock
async def test_text_stream_snapshot(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("openai_text"), chunks=5))
    events = await collect(make_provider())
    types = [e.type for e in events]
    assert types == ["text_delta", "text_delta", "usage", "done"]
    assert events[0].text == "Hi"
    assert events[2].input_tokens == 20 and events[2].output_tokens == 5


@respx.mock
async def test_tool_fragments_accumulate(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("openai_tool"), chunks=5))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert len(calls) == 1
    assert calls[0].id == "call_a"
    assert calls[0].name == "read_file"
    assert json.loads(calls[0].arguments) == {"path": "src/main.py"}


@respx.mock
async def test_tool_out_of_order(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("openai_tool_ooo"), chunks=5))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert [c.id for c in calls] == ["call_a", "call_b"]  # index 升序
    assert json.loads(calls[0].arguments) == {"path": "main.py"}
    assert json.loads(calls[1].arguments) == {"path": "src"}


@respx.mock
async def test_truncated_args_repaired(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("openai_truncated"), chunks=4))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert json.loads(calls[0].arguments) == {"path": "a.py", "content": "x = 1"}


@respx.mock
async def test_bad_json_frame_tolerated(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("openai_bad_json"), chunks=4))
    events = await collect(make_provider())
    types = [e.type for e in events]
    assert types == ["text_delta", "done"]  # 坏帧被容忍跳过
    assert events[0].text == "survived"


@respx.mock
async def test_thinking_field(sse) -> None:
    body = (
        'data: {"choices":[{"index":0,"delta":{"reasoning_content":"thought"}}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"answer"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post(URL).mock(return_value=sse.response(body, chunks=3))
    provider = make_provider(thinking_field="reasoning_content")
    events = await collect(provider)
    types = [e.type for e in events]
    assert types == ["thinking_delta", "text_delta", "done"]
    assert events[0].text == "thought"


@respx.mock
async def test_model_fallback_when_model_is_provider_id(sse) -> None:
    route = respx.post(URL).mock(return_value=sse.response(sse.load("openai_text"), chunks=2))
    provider = make_provider(model="gpt-x")
    _ = [ev async for ev in provider.chat(
        ChatRequest(messages=[Message(role="user", content="hi")], model="openai")
    )]
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "gpt-x"
    assert body["stream_options"] == {"include_usage": True}


@respx.mock
async def test_list_models(sse) -> None:
    respx.get("https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})
    )
    models = await make_provider().list_models()
    assert [m.id for m in models] == ["gpt-4o", "gpt-4o-mini"]


def test_convert_messages_orphan_tool_skipped() -> None:
    msgs = [
        Message(role="user", content="hi"),
        Message(role="tool", content="orphan", tool_call_id="missing"),
        Message(role="user", content="bye"),
    ]
    out = convert_messages(msgs)
    assert [m["role"] for m in out] == ["user", "user"]


def test_convert_messages_empty_assistant_skipped() -> None:
    msgs = [
        Message(role="user", content="hi"),
        Message(role="assistant", content=""),
        Message(role="user", content="bye"),
    ]
    out = convert_messages(msgs)
    assert [m["role"] for m in out] == ["user", "user"]


def test_convert_messages_adjacency_tightening() -> None:
    msgs = [
        Message(role="user", content="hi"),
        Message(
            role="assistant",
            content="calling",
            tool_calls=[
                ToolCall(id="t1", name="a", arguments="{}"),
                ToolCall(id="t2", name="b", arguments="{}"),
            ],
        ),
        Message(role="tool", content="r1", tool_call_id="t1"),
        Message(role="user", content="go on"),
    ]
    out = convert_messages(msgs)
    assistant = next(m for m in out if m["role"] == "assistant")
    # t2 无 tool 响应 → 被收紧剔除；t1 紧邻 tool 行保留
    assert [c["id"] for c in assistant["tool_calls"]] == ["t1"]


def test_convert_messages_unanswered_only_assistant_dropped() -> None:
    msgs = [
        Message(role="user", content="hi"),
        Message(
            role="assistant", content="",
            tool_calls=[ToolCall(id="t9", name="a", arguments="{}")],
        ),
        Message(role="user", content="bye"),
    ]
    out = convert_messages(msgs)
    assert all(m["role"] != "assistant" for m in out)
