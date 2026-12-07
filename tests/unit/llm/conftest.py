"""tests/unit/llm 共享夹具：厂商 SSE 分片 fixture 加载与 respx 响应构造。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "sse"


def _load_sse(name: str) -> str:
    """读取 tests/fixtures/sse/<name>.txt 的原始 SSE 文本（补尾空行保证末帧派发）。"""
    body = (FIXTURE_DIR / f"{name}.txt").read_text("utf-8")
    return body if body.endswith("\n\n") else body + "\n"


def _sse_response(body: str, *, chunks: int = 4) -> httpx.Response:
    """构造可被 httpx-sse 消费的流式 200 响应。"""

    async def stream() -> AsyncIterator[bytes]:
        size = max(1, len(body) // chunks)
        encoded = body.encode("utf-8")
        for i in range(0, len(encoded), size):
            yield encoded[i : i + size]

    return httpx.Response(
        200, content=stream(), headers={"content-type": "text/event-stream"}
    )


@pytest.fixture
def sse() -> SimpleNamespace:
    """SSE 分片夹具入口：``sse.load(name)`` / ``sse.response(body, chunks=n)``。"""
    return SimpleNamespace(load=_load_sse, response=_sse_response)
