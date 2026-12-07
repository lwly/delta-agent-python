"""QwenProvider 单测（T06 W1）：DashScope 兼容模式 + thinking 字段判定（N7）。"""

from __future__ import annotations

import json

import httpx
import respx

from delta_agent_core.llm import ChatRequest, SseClient, ToolCallAccumulator
from delta_agent_core.llm.providers import QwenProvider
from delta_agent_shared import Message

CHAT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODELS_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/models"


def make_provider(**kwargs: object) -> QwenProvider:
    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("client", SseClient(retries=0))
    return QwenProvider(**kwargs)  # type: ignore[arg-type]


async def collect(provider: QwenProvider) -> list:
    req = ChatRequest(messages=[Message(role="user", content="hi")])
    return [ev async for ev in provider.chat(req)]


def test_preset_defaults() -> None:
    p = make_provider()
    assert p.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert p.default_model == "qwen-plus"
    assert p.thinking_field == ""


def test_thinking_field_open_thinking_series() -> None:
    assert make_provider(model="qwen3-max").thinking_field == "reasoning_content"
    assert make_provider(model="qwen-plus-thinking").thinking_field == "reasoning_content"
    assert make_provider(model="qwen-turbo").thinking_field == ""
    assert make_provider(model="qwen2-72b").thinking_field == ""


@respx.mock
async def test_text_stream_snapshot(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_text"), chunks=5))
    events = await collect(make_provider())
    assert [e.type for e in events] == ["text_delta", "text_delta", "usage", "done"]
    assert events[0].text == "Hi"


@respx.mock
async def test_thinking_stream_qwen3(sse) -> None:
    body = (
        'data: {"choices":[{"index":0,"delta":{"reasoning_content":"plan first"}}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"answer"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post(CHAT_URL).mock(return_value=sse.response(body, chunks=3))
    provider = make_provider(model="qwen3-max")
    events = await collect(provider)
    assert [e.type for e in events] == ["thinking_delta", "text_delta", "done"]
    assert events[0].text == "plan first"


@respx.mock
async def test_tool_fragments_accumulate(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_tool"), chunks=5))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert calls[0].name == "read_file"
    assert json.loads(calls[0].arguments) == {"path": "src/main.py"}


@respx.mock
async def test_tool_out_of_order(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_tool_ooo"), chunks=5))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert [c.id for c in calls] == ["call_a", "call_b"]
    assert json.loads(calls[1].arguments) == {"path": "src"}


@respx.mock
async def test_list_models_dashscope_endpoint(sse) -> None:
    route = respx.get(MODELS_URL).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "qwen-plus"}]})
    )
    models = await make_provider().list_models()
    assert [m.id for m in models] == ["qwen-plus"]
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer test-key"
