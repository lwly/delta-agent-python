"""SseClient 单测：respx 回放 SSE 分片（重试/退避/状态码分类）。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from delta_agent_core.llm import SseClient, SseStatusError
from delta_agent_shared import ProviderError

URL = "https://api.anthropic.com/v1/messages"


async def collect(client: SseClient, url: str = URL) -> list[str]:
    return [frame async for frame in client.stream(url, {}, {"model": "m"})]


@respx.mock
async def test_stream_yields_data_frames(sse) -> None:
    respx.post(URL).mock(return_value=sse.response(sse.load("anthropic_text"), chunks=5))
    frames = await collect(SseClient())
    assert frames[0].startswith('{"type":"message_start"')
    assert frames[-1] == '{"type":"message_stop"}'


@respx.mock
async def test_comment_lines_skipped_and_crlf_ok(sse) -> None:
    body = ": ping\r\n\r\ndata: hello\r\n\r\n: ping\r\ndata: [DONE]\r\n\r\n"
    respx.post(URL).mock(return_value=sse.response(body, chunks=6))
    frames = await collect(SseClient())
    assert frames == ["hello", "[DONE]"]


@respx.mock
async def test_retry_on_500_then_success(sse) -> None:
    route = respx.post(URL)
    route.side_effect = [httpx.Response(500, text="boom"), sse.response("data: ok\n\n")]
    client = SseClient(retries=3, backoff_base_s=0.001)
    assert await collect(client) == ["ok"]


@respx.mock
async def test_retry_on_429_then_success(sse) -> None:
    respx.post(URL).mock(
        side_effect=[httpx.Response(429, text="slow"), sse.response("data: fine\n\n")]
    )
    client = SseClient(retries=3, backoff_base_s=0.001)
    assert await collect(client) == ["fine"]


@respx.mock
async def test_retry_exhausted_raises() -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("net down"))
    client = SseClient(retries=2, backoff_base_s=0.001)
    with pytest.raises(ProviderError):
        await collect(client)


@respx.mock
async def test_non_retriable_401_raises_immediately(sse) -> None:
    route = respx.post(URL)
    route.side_effect = [httpx.Response(401, text="bad key"), sse.response("data: ok\n\n")]
    client = SseClient(retries=3, backoff_base_s=0.001)
    with pytest.raises(SseStatusError) as exc_info:
        await collect(client)
    assert exc_info.value.status == 401
    # 不可重试：只拨了一次
    assert route.call_count == 1


@respx.mock
async def test_no_retry_after_first_frame(sse) -> None:
    # 第一帧已产出后中途断流 → 不重试，原始错误上抛（避免事件重复）
    async def broken_stream() -> AsyncIterator[bytes]:
        yield b"data: one\n\n"
        raise httpx.ReadError("mid-stream cut")

    respx.post(URL).mock(
        return_value=httpx.Response(
            200, content=broken_stream(), headers={"content-type": "text/event-stream"}
        )
    )
    client = SseClient(retries=3, backoff_base_s=0.001)
    gen = client.stream(URL, {}, {})
    assert await gen.__anext__() == "one"
    with pytest.raises(httpx.ReadError):
        async for _ in gen:
            pass


@respx.mock
async def test_retry_limit_respected() -> None:
    route = respx.post(URL)
    route.side_effect = httpx.ConnectError("net down")
    client = SseClient(retries=3, backoff_base_s=0.001)
    with pytest.raises(ProviderError):
        await collect(client)
    assert route.call_count == 4  # 首拨 + 3 次重试
