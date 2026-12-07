"""SSE 流式客户端 —— httpx/httpx-sse 封装 + 断流重试。

本模块的「SSE」指的是对 LLM 厂商 Server-Sent Events 响应的协议层处理
（``data:`` 帧、``[DONE]``、CRLF、注释行），**不是**事件归一化（厂商 JSON →
StreamEvent 属各 Provider 职责，见 ``providers/``）。本层产出原始 data 帧
负载字符串，``[DONE]`` 原样透传。

重试策略（对齐 TS 版 F-04/断流重连）：连接失败与 429/5xx 可重试，指数退避
（0.5s 起步、封顶 2s）最多重试 ``retries`` 次（默认 3）；401 等不可重试状态
立即抛 ``ProviderError``。已在消费中产出过帧后不再重试，避免事件重复。

挂死防护（对齐 TS 版 sse.ts）：连接阶段超时 + 流空闲超时（只认有效 data 帧，
keep-alive 注释不续期）+ 整体时长上限。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import httpx_sse

from delta_agent_shared import ProviderError

DONE_FRAME = "[DONE]"


class SseStatusError(ProviderError):
    """带 HTTP 状态码的 SSE 打开失败（供可重试性判定）。"""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


def is_retriable_open_error(exc: BaseException) -> bool:
    """网络错误 / 429 / 5xx 可重试；其余（如 401）不可重试。"""
    if isinstance(exc, SseStatusError):
        return exc.status == 429 or exc.status >= 500
    return True


class SseClient:
    """SSE POST 流式客户端。

    用法::

        client = SseClient()
        async for frame in client.stream(url, headers, body):
            ...  # frame 为一条 data 帧负载；'[DONE]' 表示流结束标记
    """

    def __init__(
        self,
        *,
        retries: int = 3,
        connect_timeout_s: float = 30.0,
        idle_timeout_s: float = 180.0,
        max_duration_s: float = 600.0,
        backoff_base_s: float = 0.5,
        backoff_cap_s: float = 2.0,
    ) -> None:
        self.retries = retries
        self.connect_timeout_s = connect_timeout_s
        self.idle_timeout_s = idle_timeout_s
        self.max_duration_s = max_duration_s
        self.backoff_base_s = backoff_base_s
        self.backoff_cap_s = backoff_cap_s

    def stream(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> AsyncIterator[str]:
        """打开 SSE 流并逐帧产出 data 负载。连接期失败按策略重试。"""
        return self._run(url, headers, body)

    async def _run(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> AsyncIterator[str]:
        started_at = asyncio.get_running_loop().time()
        attempt = 0
        while True:
            started = False
            try:
                timeout = httpx.Timeout(
                    connect=self.connect_timeout_s,
                    read=max(self.idle_timeout_s, 5.0),
                    write=30.0,
                    pool=30.0,
                )
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with httpx_sse.aconnect_sse(
                        client, "POST", url, headers=headers, json=body
                    ) as event_source:
                        if event_source.response.status_code != 200:
                            resp = event_source.response
                            text = (await resp.aread()).decode("utf-8", "replace")
                            raise SseStatusError(
                                f"http {resp.status_code}: {text[:200]}",
                                status=resp.status_code,
                            )
                        async for frame in self._iter_frames(event_source, started_at):
                            started = True
                            yield frame
                return
            except Exception as exc:
                if started:
                    raise  # 已产出帧：错误原样上抛（Provider 转 error 事件，不重试防重复）
                if attempt < self.retries and is_retriable_open_error(exc):
                    attempt += 1
                    delay = min(
                        self.backoff_base_s * 2 ** (attempt - 1), self.backoff_cap_s
                    )
                    await asyncio.sleep(delay)
                    continue
                if isinstance(exc, ProviderError):
                    raise
                raise ProviderError(str(exc)) from exc

    async def _iter_frames(
        self, event_source: httpx_sse.EventSource, started_at: float
    ) -> AsyncIterator[str]:
        """逐帧产出 data 负载；空闲/总时长只认有效帧（注释行不续期）。"""
        loop = asyncio.get_running_loop()
        aiter = event_source.aiter_sse().__aiter__()
        while True:
            now = loop.time()
            idle_remaining = self.idle_timeout_s if self.idle_timeout_s > 0 else None
            total_remaining = (
                self.max_duration_s - (now - started_at)
                if self.max_duration_s > 0
                else None
            )
            candidates = [t for t in (idle_remaining, total_remaining) if t is not None]
            timeout = min(candidates) if candidates else None
            if timeout is not None and timeout <= 0:
                raise ProviderError(
                    f"SSE timeout (idle={self.idle_timeout_s}s, "
                    f"max_duration={self.max_duration_s}s)"
                )
            try:
                event = await asyncio.wait_for(aiter.__anext__(), timeout=timeout)
            except StopAsyncIteration:
                return
            data = event.data
            if data == DONE_FRAME:
                yield DONE_FRAME
                return
            yield data
