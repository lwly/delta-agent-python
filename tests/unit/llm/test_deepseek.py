"""DeepSeekProvider 单测（T06 W1）：respx SSE 分片回放 + preset/thinking 字段判定。

SSE 分片 fixture 与 OpenAI 通用格式同源（reasoning 字段差异单独用例覆盖），
验证 DeepSeek 兼容端点上的分片归一化与厂商参数化（N7 端点差异）。
"""

from __future__ import annotations

import json

import httpx
import respx

from delta_agent_core.llm import ChatRequest, SseClient, ToolCallAccumulator
from delta_agent_core.llm.providers import DeepSeekProvider
from delta_agent_shared import Message

CHAT_URL = "https://api.deepseek.com/v1/chat/completions"
MODELS_URL = "https://api.deepseek.com/v1/models"


def make_provider(**kwargs: object) -> DeepSeekProvider:
    kwargs.setdefault("api_key", "test-key")
    kwargs.setdefault("client", SseClient(retries=0))
    return DeepSeekProvider(**kwargs)  # type: ignore[arg-type]


async def collect(provider: DeepSeekProvider) -> list:
    req = ChatRequest(messages=[Message(role="user", content="hi")])
    return [ev async for ev in provider.chat(req)]


def test_preset_defaults() -> None:
    p = make_provider()
    assert p.base_url == "https://api.deepseek.com/v1"
    assert p.default_model == "deepseek-chat"
    assert p.thinking_field == ""


def test_preset_custom_base_url_kept() -> None:
    p = make_provider(base_url="https://gw.example.com/v1", model="deepseek-chat")
    assert p.base_url == "https://gw.example.com/v1"
    assert p.thinking_field == ""


def test_thinking_field_reasoner_series() -> None:
    assert make_provider(model="deepseek-reasoner").thinking_field == "reasoning_content"
    assert make_provider(model="deepseek-reasoner-r1").thinking_field == "reasoning_content"
    assert make_provider(model="deepseek-chat").thinking_field == ""


@respx.mock
async def test_text_stream_snapshot(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_text"), chunks=5))
    events = await collect(make_provider())
    assert [e.type for e in events] == ["text_delta", "text_delta", "usage", "done"]
    assert events[0].text == "Hi"


@respx.mock
async def test_thinking_stream_reasoner(sse) -> None:
    body = (
        'data: {"choices":[{"index":0,"delta":{"reasoning_content":"let me think"}}]}\n\n'
        'data: {"choices":[{"index":0,"delta":{"content":"answer"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post(CHAT_URL).mock(return_value=sse.response(body, chunks=3))
    provider = make_provider(model="deepseek-reasoner")
    events = await collect(provider)
    assert [e.type for e in events] == ["thinking_delta", "text_delta", "done"]
    assert events[0].text == "let me think"


@respx.mock
async def test_tool_fragments_out_of_order(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_tool_ooo"), chunks=5))
    acc = ToolCallAccumulator()
    for ev in await collect(make_provider()):
        acc.ingest(ev)
    calls = acc.finalize()
    assert [c.id for c in calls] == ["call_a", "call_b"]
    assert json.loads(calls[0].arguments) == {"path": "main.py"}


@respx.mock
async def test_bad_json_frame_tolerated(sse) -> None:
    respx.post(CHAT_URL).mock(return_value=sse.response(sse.load("openai_bad_json"), chunks=4))
    events = await collect(make_provider())
    assert [e.type for e in events] == ["text_delta", "done"]
    assert events[0].text == "survived"


@respx.mock
async def test_list_models_bearer_auth(sse) -> None:
    route = respx.get(MODELS_URL).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "deepseek-chat"}]})
    )
    models = await make_provider().list_models()
    assert [m.id for m in models] == ["deepseek-chat"]
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer test-key"
