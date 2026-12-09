"""OpenAI Chat Completions 兼容 Provider（通用实现框架）。

本模块的「兼容」指的是 OpenAI Chat Completions 协议族（OpenAI / DeepSeek /
Qwen 等兼容端点）的统一适配，**不是**某一家厂商的专属实现——DeepSeek/Qwen
参数化（thinking 字段、extra headers）属 T06，本框架已预留构造参数。

对齐 TS 版 ``providers/openai-compatible.ts``：``tool_calls[].function.arguments``
分片透传、``stream_options.include_usage`` 拉取末尾 usage-only chunk、
``finish_reason`` 不提前断流、历史消息的孤儿 tool 行与空 assistant 行防御清洗。
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from delta_agent_shared import Message, ModelInfo, StreamEvent, ToolSpec

from ..provider import ChatRequest, LLMProvider, estimate_tokens_of
from ..sse import DONE_FRAME, SseClient, is_retriable_open_error

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o"

DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"
QWEN_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
QWEN_DEFAULT_MODEL = "qwen-plus"

#: 厂商 preset（对齐 TS 版 providers/deepseek.ts / providers/qwen.ts 的默认值）
VENDOR_PRESETS: dict[str, tuple[str, str]] = {
    "deepseek": (DEEPSEEK_BASE_URL, DEEPSEEK_DEFAULT_MODEL),
    "qwen": (QWEN_BASE_URL, QWEN_DEFAULT_MODEL),
}


def thinking_field_for(vendor: str, model: str) -> str:
    """厂商思考流字段判定（对齐 TS 版构造逻辑）：

    - deepseek：模型名以 ``deepseek-reasoner`` 开头 → ``reasoning_content``；
    - qwen：``^qwen3`` 或 ``*-thinking`` 系列 → ``reasoning_content``；
    - 其余（含 openai 通用兼容）→ 空串（无思考字段）。
    """
    if vendor == "deepseek":
        return "reasoning_content" if model.startswith("deepseek-reasoner") else ""
    if vendor == "qwen":
        return "reasoning_content" if re.search(r"^qwen3|.*-thinking", model) else ""
    return ""


def convert_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """统一消息 → OpenAI chat 格式（含孤儿 tool 行防御与相邻配对收紧）。"""
    answered = {m.tool_call_id or "" for m in messages if m.role == "tool"}
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            out.append({"role": "system", "content": m.content})
        elif m.role == "user":
            if m.images:
                # T14 P1-21：图片走 content parts（data URL），覆盖 openai/deepseek/qwen
                parts: list[dict[str, Any]] = []
                if m.content:
                    parts.append({"type": "text", "text": m.content})
                parts.extend(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.media_type};base64,{img.data_b64}"},
                    }
                    for img in m.images
                )
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": m.content})
        elif m.role == "assistant":
            has_calls = bool(m.tool_calls)
            if not m.content and not has_calls:
                continue
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if has_calls:
                kept = [c for c in (m.tool_calls or []) if c.id in answered]
                if kept:
                    msg["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": c.arguments},
                        }
                        for c in kept
                    ]
                elif not m.content:
                    continue
            out.append(msg)
        elif m.role == "tool":
            # 孤儿防御：前面没有携带对应 tool_calls 的 assistant 消息时跳过
            call_id = m.tool_call_id or ""
            matched = False
            for prev in reversed(out):
                prev_calls = prev.get("tool_calls")
                if prev_calls is not None:
                    matched = any(c["id"] == call_id for c in prev_calls)
                    break
            if not matched:
                continue
            out.append({"role": "tool", "tool_call_id": call_id, "content": m.content})

    # 相邻配对收紧：assistant.tool_calls 的下一条必须是响应这些 id 的 tool 消息
    i = 0
    while i < len(out):
        item = out[i]
        if item.get("role") != "assistant" or not item.get("tool_calls"):
            i += 1
            continue
        followed: set[str] = set()
        for j in range(i + 1, len(out)):
            if out[j].get("role") != "tool":
                break
            followed.add(out[j].get("tool_call_id") or "")
        kept = [c for c in item["tool_calls"] if c["id"] in followed]
        if kept:
            item["tool_calls"] = kept
        else:
            del item["tool_calls"]
            if not item.get("content"):
                out.pop(i)
                continue
        i += 1
    return out


def convert_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in tools
    ]


class OpenAICompatProvider(LLMProvider):
    """OpenAI Chat Completions SSE Provider（OpenAI / DeepSeek / Qwen 通用）。"""

    def __init__(
        self,
        *,
        provider_id: str,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        thinking_field: str = "",
        headers: dict[str, str] | None = None,
        client: SseClient | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.default_model = model or DEFAULT_MODEL
        self.thinking_field = thinking_field
        self.extra_headers = headers or {}
        self._sse = client or SseClient()

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        body: dict[str, Any] = {
            # 旧会话可能把 provider id 误存为 model 字段，回退默认模型兜底
            "model": (
                req.model if req.model and req.model != self.provider_id else self.default_model
            ),
            "stream": True,
            "messages": convert_messages(req.messages),
            "stream_options": {"include_usage": True},
        }
        if req.max_tokens is not None:
            body["max_tokens"] = req.max_tokens
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.tools:
            body["tools"] = convert_tools(req.tools)

        headers = {
            "content-type": "application/json",
            "authorization": f"Bearer {self.api_key}",
            **self.extra_headers,
        }
        url = f"{self.base_url}/chat/completions"
        abort = req.abort
        usage_in = 0
        usage_out = 0
        try:
            async for frame in self._sse.stream(url, headers, body):
                if abort is not None and abort.is_set():
                    return
                if frame == DONE_FRAME:
                    break
                try:
                    chunk = json.loads(frame)
                except ValueError:
                    continue  # 容忍 keep-alive / 半帧；重试策略在上游
                if not isinstance(chunk, dict):
                    continue
                u = chunk.get("usage") or {}
                if isinstance(u, dict):
                    usage_in = u.get("prompt_tokens") or usage_in
                    usage_out = u.get("completion_tokens") or usage_out
                choices = chunk.get("choices") or []
                if not choices:
                    continue  # usage-only 末帧
                choice = choices[0]
                delta = (choice or {}).get("delta") or {}
                if delta.get("content"):
                    yield StreamEvent(type="text_delta", text=delta["content"])
                if self.thinking_field:
                    thinking = delta.get(self.thinking_field)
                    if isinstance(thinking, str) and thinking:
                        yield StreamEvent(type="thinking_delta", text=thinking)
                for tc in delta.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    yield StreamEvent(
                        type="tool_call_delta",
                        index=int(tc.get("index") or 0),
                        id=tc.get("id"),
                        name=fn.get("name"),
                        args_delta=fn.get("arguments") or "",
                    )
                # NOTE: finish_reason 不提前断流——usage-only chunk 在其后到达
        except Exception as exc:
            if abort is not None and abort.is_set():
                return
            yield StreamEvent(
                type="error",
                message=f"{self.provider_id} stream failed: {exc}",
                retriable=is_retriable_open_error(exc),
            )
            return
        if usage_in or usage_out:
            yield StreamEvent(type="usage", input_tokens=usage_in, output_tokens=usage_out)
        yield StreamEvent(type="done")

    async def list_models(self) -> list[ModelInfo]:
        url = f"{self.base_url}/models"
        headers = {"authorization": f"Bearer {self.api_key}"}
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
        return estimate_tokens_of(messages)


class DeepSeekProvider(OpenAICompatProvider):
    """DeepSeek（OpenAI 兼容端点）；deepseek-reasoner 思考流走 ``reasoning_content``。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        client: SseClient | None = None,
    ) -> None:
        resolved_model = model or DEEPSEEK_DEFAULT_MODEL
        super().__init__(
            provider_id="deepseek",
            api_key=api_key,
            base_url=base_url or DEEPSEEK_BASE_URL,
            model=resolved_model,
            thinking_field=thinking_field_for("deepseek", resolved_model),
            client=client,
        )


class QwenProvider(OpenAICompatProvider):
    """Qwen（DashScope OpenAI 兼容模式）；qwen3/-thinking 系列思考流走 ``reasoning_content``。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str | None = None,
        model: str | None = None,
        client: SseClient | None = None,
    ) -> None:
        resolved_model = model or QWEN_DEFAULT_MODEL
        super().__init__(
            provider_id="qwen",
            api_key=api_key,
            base_url=base_url or QWEN_BASE_URL,
            model=resolved_model,
            thinking_field=thinking_field_for("qwen", resolved_model),
            client=client,
        )


__all__ = [
    "DeepSeekProvider",
    "OpenAICompatProvider",
    "QwenProvider",
    "VENDOR_PRESETS",
    "convert_messages",
    "convert_tools",
    "thinking_field_for",
]
