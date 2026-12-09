"""Anthropic Messages API Provider（MVP 全量实现）。

本模块的「归一化」指的是把 Anthropic SSE 事件（``message_start`` /
``content_block_start`` / ``content_block_delta`` / ``message_delta`` /
``message_stop``）转成 shared 的统一 ``StreamEvent``，**不是**消息体格式转换
（历史消息 → Anthropic content blocks 的转换见 ``convert_messages``）。

对齐 TS 版 ``providers/anthropic.ts``：tool_use 块按 index 建档、input_json_delta
分片透传为 ``tool_call_delta``、E-4 系统提示静态段打 ``cache_control`` 断点。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from delta_agent_shared import Message, ModelInfo, StreamEvent, ToolSpec

from ..provider import (
    ChatRequest,
    LLMProvider,
    count_tokens_of,
    estimate_tokens_of,
    safe_parse_json,
)
from ..sse import DONE_FRAME, SseClient, is_retriable_open_error

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-4-5-20250929"


def estimate_tokens(messages: list[Message]) -> int:
    return estimate_tokens_of(messages)


def split_system_for_cache(system: str, system_static: str | None) -> list[dict[str, Any]]:
    """E-4 prompt caching：系统消息拆 [静态(打断点), 动态] 两块。

    systemStatic 缺失或不是 system 前缀时（防御）：整串打断点退化为单块缓存。
    """
    stat = (system_static or "").strip()
    if stat and system.startswith(stat):
        rest = system[len(stat) :].lstrip("\n")
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": stat, "cache_control": {"type": "ephemeral"}}
        ]
        if rest:
            blocks.append({"type": "text", "text": rest})
        return blocks
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def convert_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """统一消息 → Anthropic content blocks。tool 结果以 user 消息中的
    tool_result 块承载；连续 tool 结果合并进同一条 user 消息（对齐 TS 版）。"""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "user":
            if m.images:
                blocks: list[dict[str, Any]] = [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img.media_type,
                            "data": img.data_b64,
                        },
                    }
                    for img in m.images
                ]
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                out.append({"role": "user", "content": blocks})
            else:
                out.append({"role": "user", "content": m.content})
        elif m.role == "assistant":
            ablocks: list[dict[str, Any]] = []
            if m.content:
                ablocks.append({"type": "text", "text": m.content})
            for c in m.tool_calls or []:
                ablocks.append(
                    {
                        "type": "tool_use",
                        "id": c.id,
                        "name": c.name,
                        "input": safe_parse_json(c.arguments),
                    }
                )
            out.append(
                {"role": "assistant", "content": ablocks or [{"type": "text", "text": ""}]}
            )
        elif m.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m.tool_call_id or "",
                "content": m.content,
            }
            last = out[-1] if out else None
            if (
                last
                and last.get("role") == "user"
                and isinstance(last.get("content"), list)
                and last["content"]
                and isinstance(last["content"][0], dict)
                and last["content"][0].get("type") == "tool_result"
            ):
                last["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return out


def convert_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {"name": t.name, "description": t.description, "input_schema": t.parameters}
        for t in tools
    ]


class AnthropicProvider(LLMProvider):
    """Anthropic Messages API Provider（M1 主力，全量实现）。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        version: str | None = None,
        client: SseClient | None = None,
    ) -> None:
        self.provider_id = "anthropic"
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.default_model = model or DEFAULT_MODEL
        self.version = version or DEFAULT_VERSION
        self._sse = client or SseClient()

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        system = "\n\n".join(m.content for m in req.messages if m.role == "system")
        converted = convert_messages([m for m in req.messages if m.role != "system"])
        body: dict[str, Any] = {
            "model": req.model or self.default_model,
            "max_tokens": req.max_tokens if req.max_tokens is not None else 8192,
            "stream": True,
            "messages": converted,
        }
        if system:
            body["system"] = split_system_for_cache(system, req.system_static)
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.tools:
            body["tools"] = convert_tools(req.tools)

        headers = {
            "content-type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": self.version,
        }
        url = f"{self.base_url}/v1/messages"
        abort = req.abort
        try:
            async for frame in self._sse.stream(url, headers, body):
                if abort is not None and abort.is_set():
                    return
                if frame == DONE_FRAME:
                    yield StreamEvent(type="done")
                    return
                for ev in self._normalize(frame):
                    yield ev
                    if ev.type == "done":
                        return
        except Exception as exc:
            if abort is not None and abort.is_set():
                return  # 外部中止：安静结束，由上层按取消处理
            yield StreamEvent(
                type="error",
                message=f"anthropic stream failed: {exc}",
                retriable=is_retriable_open_error(exc),
            )

    def _normalize(self, frame: str) -> list[StreamEvent]:
        """单帧厂商 JSON → StreamEvent 列表（坏帧产出 error 事件，不抛异常）。"""
        try:
            raw = json.loads(frame)
        except ValueError:
            return [
                StreamEvent(
                    type="error",
                    message=f"bad sse frame: {frame[:120]}",
                    retriable=False,
                )
            ]
        if not isinstance(raw, dict):
            return [
                StreamEvent(type="error", message="bad sse frame shape", retriable=False)
            ]
        etype = raw.get("type")
        events: list[StreamEvent] = []
        if etype == "message_start":
            usage = (raw.get("message") or {}).get("usage") or {}
            input_tokens = usage.get("input_tokens") or 0
            if input_tokens:
                events.append(
                    StreamEvent(type="usage", input_tokens=int(input_tokens), output_tokens=0)
                )
        elif etype == "content_block_start":
            idx = raw.get("index", 0)
            block = raw.get("content_block") or {}
            if block.get("type") == "tool_use":
                events.append(
                    StreamEvent(
                        type="tool_call_delta",
                        index=int(idx),
                        id=block.get("id"),
                        name=block.get("name"),
                        args_delta="",
                    )
                )
        elif etype == "content_block_delta":
            idx = raw.get("index", 0)
            delta = raw.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta" and delta.get("text"):
                events.append(StreamEvent(type="text_delta", text=delta["text"]))
            elif dtype == "thinking_delta" and delta.get("thinking"):
                events.append(StreamEvent(type="thinking_delta", text=delta["thinking"]))
            elif dtype == "input_json_delta":
                events.append(
                    StreamEvent(
                        type="tool_call_delta",
                        index=int(idx),
                        args_delta=delta.get("partial_json") or "",
                    )
                )
        elif etype == "message_delta":
            usage = raw.get("usage") or {}
            output_tokens = usage.get("output_tokens") or 0
            if output_tokens:
                events.append(
                    StreamEvent(type="usage", input_tokens=0, output_tokens=int(output_tokens))
                )
        elif etype == "message_stop":
            events.append(StreamEvent(type="done"))
        elif etype == "error":
            err = raw.get("error") or {}
            events.append(
                StreamEvent(
                    type="error",
                    message=err.get("message") or "anthropic stream error",
                    retriable=True,
                )
            )
        return events

    async def list_models(self) -> list[ModelInfo]:
        url = f"{self.base_url}/v1/models"
        headers = {"x-api-key": self.api_key, "anthropic-version": self.version}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json().get("data") or []
        models = [
            ModelInfo(id=str(item["id"]))
            for item in data
            if isinstance(item, dict) and item.get("id")
        ]
        return sorted(models, key=lambda m: m.id)

    def estimate_tokens(self, messages: list[Message]) -> int:
        return estimate_tokens(messages)


__all__ = [
    "AnthropicProvider",
    "convert_messages",
    "convert_tools",
    "count_tokens_of",
    "split_system_for_cache",
]
