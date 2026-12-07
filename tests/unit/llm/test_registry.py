"""ProviderRegistry 单测（临时 HOME 隔离 + respx mock Provider）。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from delta_agent_core.llm.providers import (
    AnthropicProvider,
    DeepSeekProvider,
    OpenAICompatProvider,
    QwenProvider,
)
from delta_agent_core.providers import (
    KeyStore,
    ProviderConfig,
    ProviderRegistry,
)
from delta_agent_shared import DeltaError

ANTHROPIC_CHAT = "https://api.anthropic.com/v1/messages"
ANTHROPIC_MODELS = "https://api.anthropic.com/v1/models"


@pytest.fixture
def registry(isolated_home: Path) -> ProviderRegistry:
    keystore = KeyStore(keyring_enabled=False)
    return ProviderRegistry(keystore=keystore)


def test_upsert_persists_ts_compatible_models_json(
    registry: ProviderRegistry, isolated_home: Path
) -> None:
    registry.upsert(
        ProviderConfig(id="anthropic", vendor="anthropic", model="claude-sonnet-4-5-20250929"),
        key="sk-ant-123",
    )
    path = isolated_home / ".delta-py" / "models.json"
    assert path.exists()
    raw = json.loads(path.read_text("utf-8"))
    assert raw["version"] == 1
    entry = raw["providers"][0]
    # 字段名与 TS 版 models.json 同名同格式（camelCase）
    assert entry["id"] == "anthropic"
    assert entry["vendor"] == "anthropic"
    assert entry["apiKey"].startswith("enc:v1:")
    assert entry["model"] == "claude-sonnet-4-5-20250929"
    assert entry["enabled"] is True


def test_upsert_new_without_key_rejected(registry: ProviderRegistry) -> None:
    with pytest.raises(DeltaError):
        registry.upsert(ProviderConfig(id="openai", vendor="openai-compatible"))


def test_upsert_edit_without_key_keeps_existing_ciphertext(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="sk-ant-123")
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="new-model"))
    raw = json.loads((registry._file).read_text("utf-8"))  # noqa: SLF001
    assert raw["providers"][0]["apiKey"].startswith("enc:v1:")
    assert raw["providers"][0]["model"] == "new-model"


def test_list_masks_key(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="sk-ant-longer-key")
    view = registry.list()[0]
    assert view.key_masked.startswith("sk-ant")
    assert view.key_masked.endswith("key")
    assert "sk-ant-longer-key" not in view.key_masked


def test_set_default_and_active_order(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k1")
    registry.upsert(ProviderConfig(id="openai", vendor="openai-compatible"), key="k2")
    registry.upsert(ProviderConfig(id="deepseek", vendor="openai-compatible"), key="k3")
    registry.set_default("deepseek")
    assert registry.active_ids() == ["deepseek", "anthropic", "openai"]
    # move 调整 default 之后的探测顺序
    registry.move("anthropic", "down")
    assert registry.active_ids() == ["deepseek", "openai", "anthropic"]
    registry.move("anthropic", "up")
    assert registry.active_ids() == ["deepseek", "anthropic", "openai"]


def test_remove_reassigns_default(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k1")
    registry.upsert(ProviderConfig(id="openai", vendor="openai-compatible"), key="k2")
    registry.set_default("anthropic")
    assert registry.remove("anthropic") is True
    providers = registry.list()
    assert len(providers) == 1
    assert providers[0].default is True
    assert registry.remove("ghost") is False


def test_set_enabled_fallback_default(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k1")
    registry.upsert(ProviderConfig(id="openai", vendor="openai-compatible"), key="k2")
    registry.set_default("anthropic")
    registry.set_enabled("anthropic", False)
    providers = {p.id: p for p in registry.list()}
    assert providers["anthropic"].default is False
    assert providers["openai"].default is True
    assert registry.active_ids() == ["openai"]


def test_resolve_builds_correct_provider(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k1")
    registry.upsert(
        ProviderConfig(
            id="my-gateway",
            vendor="openai-compatible",
            base_url="https://gw.example.com/v1",
        ),
        key="k2",
    )
    p1 = registry.resolve("anthropic")
    assert isinstance(p1, AnthropicProvider)
    assert p1.provider_id == "anthropic"
    p2 = registry.resolve("my-gateway")
    assert isinstance(p2, OpenAICompatProvider)
    assert p2.provider_id == "my-gateway"


def test_resolve_unknown_raises(registry: ProviderRegistry) -> None:
    with pytest.raises(DeltaError):
        registry.resolve("ghost")


@respx.mock
async def test_connectivity_with_configured_model(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="claude-x"), key="k")
    respx.post(ANTHROPIC_CHAT).mock(
        return_value=httpx.Response(
            200,
            content=(
                b'data: {"type":"message_start","message":{"usage":{"input_tokens":1}}}\n\n'
                b'data: {"type":"message_stop"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )
    )
    result = await registry.test("anthropic")
    assert result.ok is True
    assert result.detail == "连通正常"
    assert result.latency_ms >= 0


@respx.mock
async def test_connectivity_without_model_lists_then_probes(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k")
    respx.get(ANTHROPIC_MODELS).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "claude-a"}, {"id": "claude-b"}]})
    )
    respx.post(ANTHROPIC_CHAT).mock(
        return_value=httpx.Response(
            200,
            content=(
                b'data: {"type":"message_start","message":{"usage":{"input_tokens":1}}}\n\n'
                b'data: {"type":"message_stop"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )
    )
    result = await registry.test("anthropic")
    assert result.ok is True
    assert "自动选用模型" in result.detail


@respx.mock
async def test_connectivity_all_models_fail(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic"), key="k")
    respx.get(ANTHROPIC_MODELS).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "claude-a"}]})
    )
    respx.post(ANTHROPIC_CHAT).mock(return_value=httpx.Response(401, text="bad key"))
    result = await registry.test("anthropic")
    assert result.ok is False
    assert "均失败" in result.detail


@respx.mock
async def test_connectivity_error_event_fails(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="claude-x"), key="k")
    respx.post(ANTHROPIC_CHAT).mock(
        return_value=httpx.Response(
            200,
            content=b'data: {"type":"error","error":{"message":"overloaded"}}\n\n',
            headers={"content-type": "text/event-stream"},
        )
    )
    result = await registry.test("anthropic")
    assert result.ok is False
    assert "overloaded" in result.detail


def test_config_dir_isolation_negative(registry: ProviderRegistry, isolated_home: Path) -> None:
    # 隔离红线负向断言：注册表落点与 master key 落点都不指向 TS 版目录
    file_str = str(registry._file)  # noqa: SLF001
    secret_str = str(KeyStore(keyring_enabled=False)._secret_path)  # noqa: SLF001
    for path_str in (file_str, secret_str):
        assert ".delta-py" in path_str
        assert "/.delta/" not in path_str and not path_str.endswith("/.delta")


# ── T06 W1 / N7：四家连通性端点与参数化差异 ─────────────────────────────────


def test_resolve_deepseek_applies_preset(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="deepseek", vendor="openai-compatible"), key="k")
    p = registry.resolve("deepseek")
    assert isinstance(p, DeepSeekProvider)
    assert p.base_url == "https://api.deepseek.com/v1"
    assert p.default_model == "deepseek-chat"
    assert p.thinking_field == ""


def test_resolve_deepseek_reasoner_thinking_field(registry: ProviderRegistry) -> None:
    registry.upsert(
        ProviderConfig(id="deepseek", vendor="openai-compatible", model="deepseek-reasoner"),
        key="k",
    )
    p = registry.resolve("deepseek")
    assert p.thinking_field == "reasoning_content"


def test_resolve_qwen_applies_preset(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="qwen", vendor="openai-compatible"), key="k")
    p = registry.resolve("qwen")
    assert isinstance(p, QwenProvider)
    assert p.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert p.default_model == "qwen-plus"


def test_resolve_qwen3_thinking_field(registry: ProviderRegistry) -> None:
    registry.upsert(
        ProviderConfig(id="qwen", vendor="openai-compatible", model="qwen3-max"), key="k"
    )
    assert registry.resolve("qwen").thinking_field == "reasoning_content"


def test_resolve_generic_gateway_no_thinking(registry: ProviderRegistry) -> None:
    registry.upsert(
        ProviderConfig(id="my-gateway", vendor="openai-compatible", model="qwen3-max"), key="k"
    )
    # 自定义网关 id 不套厂商 preset：即使模型名撞 qwen3 也不开 thinking 字段
    assert registry.resolve("my-gateway").thinking_field == ""


@respx.mock
async def test_connectivity_deepseek_endpoints(registry: ProviderRegistry) -> None:
    registry.upsert(ProviderConfig(id="deepseek", vendor="openai-compatible"), key="k")
    models_route = respx.get("https://api.deepseek.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "deepseek-chat"}]})
    )
    respx.post("https://api.deepseek.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
            headers={"content-type": "text/event-stream"},
        )
    )
    result = await registry.test("deepseek")
    assert result.ok is True
    assert "自动选用模型 deepseek-chat" in result.detail
    assert models_route.called


@respx.mock
async def test_connectivity_auth_header_per_vendor(registry: ProviderRegistry) -> None:
    """N7：anthropic 走 x-api-key + anthropic-version；openai 族走 Bearer。"""
    registry.upsert(
        ProviderConfig(id="anthropic", vendor="anthropic", model="claude-x"), key="k-ant"
    )
    anthropic_route = respx.post(ANTHROPIC_CHAT).mock(
        return_value=httpx.Response(
            200,
            content=(
                b'data: {"type":"message_start","message":{"usage":{"input_tokens":1}}}\n\n'
                b'data: {"type":"message_stop"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )
    )
    assert (await registry.test("anthropic")).ok is True
    req = anthropic_route.calls.last.request
    assert req.headers["x-api-key"] == "k-ant"
    assert "anthropic-version" in req.headers
    assert "authorization" not in req.headers

    registry.upsert(
        ProviderConfig(id="qwen", vendor="openai-compatible", model="qwen-plus"), key="k-qwen"
    )
    qwen_route = respx.post(
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    ).mock(
        return_value=httpx.Response(
            200,
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
            headers={"content-type": "text/event-stream"},
        )
    )
    assert (await registry.test("qwen")).ok is True
    req = qwen_route.calls.last.request
    assert req.headers["authorization"] == "Bearer k-qwen"
    assert "x-api-key" not in req.headers
