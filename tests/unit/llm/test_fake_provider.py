"""FakeProvider（DELTA_FAKE_PROVIDER）与 resolve_provider 解析链单测（T05 验收 2 前置）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.llm.fake import FAKE_MODES, FINAL_TEXT, FakeProvider
from delta_agent_core.llm.provider import ChatRequest
from delta_agent_core.llm.providers.openai_compat import (
    DeepSeekProvider,
    OpenAICompatProvider,
    QwenProvider,
)
from delta_agent_core.providers.keystore import KeyStore
from delta_agent_core.providers.registry import ProviderConfig, ProviderRegistry
from delta_agent_core.providers.resolver import resolve_provider
from delta_agent_shared import DeltaError, Message


def _req(*messages: Message) -> ChatRequest:
    return ChatRequest(messages=list(messages), model="")


async def _drain(gen) -> list:  # type: ignore[no-untyped-def]
    return [ev async for ev in gen]


# ── FakeProvider 场景语义 ─────────────────────────────────────────────────────


async def test_scripted_first_call_issues_tool_call() -> None:
    provider = FakeProvider("scripted")
    events = await _drain(provider.chat(_req(Message(role="user", content="任务"))))
    calls = [ev for ev in events if ev.type == "tool_call_delta"]
    assert len(calls) == 3
    assert calls[0].name == "read_file" and calls[0].id == "fake_call_1"
    args = "".join(ev.args_delta or "" for ev in calls)
    assert args == '{"path":"note.txt"}'
    assert events[-2].type == "usage" and events[-2].input_tokens == 100
    assert events[-1].type == "done"


async def test_scripted_second_call_outputs_final_text() -> None:
    provider = FakeProvider("scripted")
    history = [
        Message(role="user", content="任务"),
        Message(role="tool", content="e2e note content", tool_call_id="fake_call_1"),
    ]
    events = await _drain(provider.chat(_req(*history)))
    text = "".join(ev.text or "" for ev in events if ev.type == "text_delta")
    assert text == FINAL_TEXT
    assert events[-1].type == "done"


async def test_error_mode_emits_fatal_error() -> None:
    provider = FakeProvider("error")
    events = await _drain(provider.chat(_req(Message(role="user", content="任务"))))
    assert events[0].type == "error"
    assert events[0].retriable is False
    assert events[-1].type == "done"


async def test_burn_mode_overshoots_budget() -> None:
    provider = FakeProvider("burn")
    events = await _drain(provider.chat(_req(Message(role="user", content="任务"))))
    usage = next(ev for ev in events if ev.type == "usage")
    assert usage.input_tokens == 200_000 and usage.output_tokens == 200_000


def test_fake_modes_registry() -> None:
    assert FAKE_MODES == frozenset({"scripted", "error", "burn"})


# ── resolve_provider 解析链 ───────────────────────────────────────────────────


def test_env_fake_provider_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "scripted")
    provider = resolve_provider()
    assert isinstance(provider, FakeProvider)
    assert provider.mode == "scripted"


def test_env_fake_invalid_value_ignored(
    monkeypatch: pytest.MonkeyPatch, isolated_home: Path
) -> None:
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "bogus")
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    with pytest.raises(DeltaError, match="未找到可用的 Provider"):
        resolve_provider()


def test_no_provider_anywhere(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    for key in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(DeltaError, match="delta-py models add"):
        resolve_provider()


def test_env_api_key_path(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    provider = resolve_provider()
    assert provider.provider_id == "deepseek"


def test_env_api_key_deepseek_applies_preset(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """复审 🟡1：env 路径与存储配置同口径，家厂商走专属类（preset + thinking_field）。"""
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_MODEL", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    provider = resolve_provider()
    assert isinstance(provider, DeepSeekProvider)
    assert provider.base_url == "https://api.deepseek.com/v1"
    assert provider.default_model == "deepseek-chat"
    assert provider.thinking_field == ""

    monkeypatch.setenv("DELTA_MODEL", "deepseek-reasoner")
    reasoner = resolve_provider()
    assert isinstance(reasoner, DeepSeekProvider)
    assert reasoner.default_model == "deepseek-reasoner"
    assert reasoner.thinking_field == "reasoning_content"


def test_env_api_key_qwen_applies_preset(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_MODEL", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    provider = resolve_provider()
    assert isinstance(provider, QwenProvider)
    assert provider.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert provider.default_model == "qwen-plus"
    assert provider.thinking_field == ""

    monkeypatch.setenv("DELTA_MODEL", "qwen3-max")
    qwen3 = resolve_provider()
    assert qwen3.thinking_field == "reasoning_content"


def test_env_api_key_generic_openai_stays_generic(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = resolve_provider()
    assert isinstance(provider, OpenAICompatProvider)
    assert not isinstance(provider, (DeepSeekProvider, QwenProvider))


def test_explicit_id_uses_stored_config(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DELTA_FAKE_PROVIDER", raising=False)
    monkeypatch.delenv("DELTA_PROVIDER", raising=False)
    for key in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    registry = ProviderRegistry(
        keystore=KeyStore(keyring_enabled=False, secret_path=tmp_path / "secret.key"),
        file=tmp_path / "models.json",
    )
    registry.upsert(
        ProviderConfig(
            id="my-deepseek", vendor="openai-compatible", base_url="http://localhost:9", model="x"
        ),
        key="sk-stored",
    )
    provider = resolve_provider("my-deepseek", registry=registry)
    assert provider.provider_id == "my-deepseek"
