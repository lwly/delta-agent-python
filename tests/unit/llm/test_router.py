"""ModelRouter / routing CRUD 单测（T14 P1-13：解析/开关/容错/CRUD 与回退）。

口径对齐交接文档 T14 验收 1 的「路由 9 例」。ModelRouter 全链路回退不抛错。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

from delta_agent_core.context.budget import UsageDelta
from delta_agent_core.context.compressor import ContextCompressor
from delta_agent_core.llm.provider import ChatRequest, LLMProvider
from delta_agent_core.llm.router import (
    AuxRoute,
    ModelRouter,
    RoutedSummarizer,
    routing_remove,
    routing_set,
    routing_set_enabled,
)
from delta_agent_core.providers.keystore import KeyStore
from delta_agent_core.providers.registry import ProviderConfig, ProviderRegistry
from delta_agent_shared import Message, ModelInfo, StreamEvent


class StubProvider(LLMProvider):
    """最小桩 Provider：记录 chat 调用的 model，产出固定文本 + usage。"""

    provider_id = "stub"

    def __init__(self, text: str = "AUX 回答", *, error: bool = False) -> None:
        self.text = text
        self.error = error
        self.models: list[str] = []

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.models.append(req.model)
        if self.error:
            yield StreamEvent(type="error", message="stub error", retriable=False)
            yield StreamEvent(type="done")
            return
        yield StreamEvent(type="text_delta", text=self.text)
        yield StreamEvent(type="usage", input_tokens=30, output_tokens=10)
        yield StreamEvent(type="done")

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Message]) -> int:
        return 0


def _models_file(tmp_path: Path) -> Path:
    return tmp_path / "models.json"


def _router(tmp_path: Path, **kwargs: object) -> ModelRouter:
    return ModelRouter(file=_models_file(tmp_path), **kwargs)  # type: ignore[arg-type]


# 1. 无 routing 块 → resolve None（回退主模型）
def test_resolve_missing_block(tmp_path: Path) -> None:
    router = _router(tmp_path, main_provider=StubProvider(), main_model="main")
    assert router.resolve("summarize") is None
    assert router.route_aux("summarize") is None


# 2. 开关关闭 → None
def test_resolve_disabled(tmp_path: Path) -> None:
    routing_set("summarize", model="small-x", file=_models_file(tmp_path))
    router = _router(tmp_path, main_provider=StubProvider(), main_model="main")
    assert router.resolve("summarize") is None  # enabled 缺省 False


# 3. 启用 + 规则命中 → AuxRoute
def test_resolve_enabled(tmp_path: Path) -> None:
    routing_set("subagent", model="small-y", file=_models_file(tmp_path))
    routing_set_enabled(True, file=_models_file(tmp_path))
    router = _router(tmp_path, main_provider=StubProvider(), main_model="main")
    route = router.resolve("subagent")
    assert route == AuxRoute(kind="subagent", provider_id=None, model="small-y")


# 4. routing 块非法 → all-or-nothing 整块忽略，providers 不受影响
def test_malformed_routing_ignored(tmp_path: Path) -> None:
    reg = ProviderRegistry(file=_models_file(tmp_path))
    reg.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="m1"), key="sk-1")
    path = _models_file(tmp_path)
    raw = json.loads(path.read_text("utf-8"))
    raw["routing"] = {"enabled": "yes-please", "rules": {"summarize": "oops"}}
    path.write_text(json.dumps(raw), "utf-8")
    assert reg.load_routing().enabled is False
    assert reg.load_routing().rules == {}
    raw = json.loads(path.read_text("utf-8"))
    assert [p["id"] for p in raw["providers"]] == ["anthropic"]


# 5. 规则无 provider → 主 Provider 换模型
def test_route_aux_main_provider_model_override(tmp_path: Path) -> None:
    routing_set("summarize", model="small-x", file=_models_file(tmp_path))
    routing_set_enabled(True, file=_models_file(tmp_path))
    main = StubProvider()
    router = _router(tmp_path, main_provider=main, main_model="main")
    assert router.route_aux("summarize") == (main, "small-x")


# 6. 规则 provider 构建失败（未知 id）→ None 回退
def test_route_aux_provider_build_failure(tmp_path: Path) -> None:
    routing_set(
        "summarize", provider="ghost", model="small-x", file=_models_file(tmp_path)
    )
    routing_set_enabled(True, file=_models_file(tmp_path))
    router = _router(tmp_path, main_provider=StubProvider(), main_model="main")
    assert router.route_aux("summarize") is None


# 7. kind 体系可扩展：任意 kind 成键即生效
def test_route_aux_custom_kind(tmp_path: Path) -> None:
    routing_set("distill", model="tiny", file=_models_file(tmp_path))
    routing_set_enabled(True, file=_models_file(tmp_path))
    main = StubProvider()
    router = _router(tmp_path, main_provider=main, main_model="main")
    assert router.route_aux("distill") == (main, "tiny")
    assert router.route_aux("unknown-kind") is None


# 8. CRUD 与 providers 共存：增删路由不动 providers，开关可切换
def test_routing_crud_coexists_with_providers(tmp_path: Path) -> None:
    reg = ProviderRegistry(file=_models_file(tmp_path))
    reg.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="m1"), key="sk-1")
    routing_set("summarize", model="small-x", file=_models_file(tmp_path))
    routing_set("subagent", provider="anthropic", model="small-y", file=_models_file(tmp_path))
    raw = json.loads(_models_file(tmp_path).read_text("utf-8"))
    assert len(raw["providers"]) == 1
    assert set(raw["routing"]["rules"]) == {"summarize", "subagent"}
    assert raw["routing"]["rules"]["subagent"]["provider"] == "anthropic"

    assert routing_remove("summarize", file=_models_file(tmp_path)) is True
    assert routing_remove("summarize", file=_models_file(tmp_path)) is False
    routing_set_enabled(True, file=_models_file(tmp_path))
    assert routing_set_enabled(False, file=_models_file(tmp_path)).enabled is False
    raw = json.loads(_models_file(tmp_path).read_text("utf-8"))
    assert raw["routing"] == {
        "enabled": False,
        "rules": {"subagent": {"provider": "anthropic", "model": "small-y"}},
    }


# 9. resolve_provider_by_id：合法配置构建成功 / 未知 id 返回 None
def test_resolve_provider_by_id(tmp_path: Path, isolated_home: Path) -> None:
    reg = ProviderRegistry(
        file=_models_file(tmp_path),
        keystore=KeyStore(keyring_enabled=False),
    )
    reg.upsert(ProviderConfig(id="anthropic", vendor="anthropic", model="m1"), key="sk-1")
    router = ModelRouter(file=_models_file(tmp_path))
    provider = router.resolve_provider_by_id("anthropic")
    assert provider is not None and provider.provider_id == "anthropic"
    assert router.resolve_provider_by_id("ghost") is None


# 压缩摘要：RoutedSummarizer + ContextCompressor 集成（LLM 摘要 + usage 归因）
async def test_routed_summarizer_produces_llm_summary_and_usage(tmp_path: Path) -> None:
    routing_set("summarize", model="small-x", file=_models_file(tmp_path))
    routing_set_enabled(True, file=_models_file(tmp_path))
    aux = StubProvider(text="LLM 生成摘要")
    router = _router(tmp_path, main_provider=aux, main_model="main")
    recorded: list[tuple[UsageDelta, str]] = []

    async def on_usage(delta: UsageDelta, model: str) -> None:
        recorded.append((delta, model))

    compressor = ContextCompressor(
        window_tokens=1000, summarizer=RoutedSummarizer(router, on_usage)
    )
    messages = [Message(role="user", content="u" * 300) for _ in range(12)]
    result = await compressor.maybe_compact(messages)
    assert result.triggered
    assert result.summary.startswith("【历史压缩摘要】")
    assert "LLM 生成摘要" in result.summary
    assert aux.models == ["small-x"]
    assert [(d.input_tokens, d.output_tokens, m) for d, m in recorded] == [(30, 10, "small-x")]


async def test_routed_summarizer_error_falls_back(tmp_path: Path) -> None:
    routing_set("summarize", model="small-x", file=_models_file(tmp_path))
    routing_set_enabled(True, file=_models_file(tmp_path))
    aux = StubProvider(error=True)
    router = _router(tmp_path, main_provider=aux, main_model="main")
    recorded: list[tuple[UsageDelta, str]] = []

    async def on_usage(delta: UsageDelta, model: str) -> None:
        recorded.append((delta, model))

    compressor = ContextCompressor(
        window_tokens=1000, summarizer=RoutedSummarizer(router, on_usage)
    )
    result = await compressor.maybe_compact(
        [Message(role="user", content="u" * 300) for _ in range(12)]
    )
    # LLM 失败 → 回退确定性摘要 + 无 usage 归因
    assert result.triggered
    assert "LLM 生成摘要" not in result.summary
    assert recorded == []
