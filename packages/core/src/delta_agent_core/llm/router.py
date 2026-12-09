"""ModelRouter：模型路由（T14，P1-13 F-32，对齐 TS prd-f32-model-routing.md）。

按任务 kind（distill/summarize/subagent 起步，kind 体系可扩展）把 aux 调用
路由到小模型；规则存 ``~/.delta-py/models.json`` 的 ``routing`` 块（与
providers 同文件 0600，加载 all-or-nothing 见 registry._load）。
**回退是默认行为而非错误**：``resolve`` / ``route_aux`` 任何异常（未注入/
未启用/构建失败）都返回 ``None`` 回退主模型，绝不抛错。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from delta_agent_shared import Message
from delta_agent_shared.types import CamelModel

from ..context.budget import UsageDelta
from ..providers.registry import ProviderRegistry, RoutingConfig, RoutingRule
from .provider import ChatRequest, LLMProvider

#: 起步 kind 集合（可扩展：任意字符串均可成键，此处仅作展示/校验参考）
KNOWN_ROUTE_KINDS: tuple[str, ...] = ("distill", "summarize", "subagent")

_SUMMARY_INSTRUCTION = (
    "请把以下对话轮次纪要合并成一段简洁的滚动摘要（要点列表，不超过 400 字，"
    "保留关键结论、文件路径与待办）：\n\n"
)


class AuxRoute(CamelModel):
    """一次 kind 解析结果（``provider_id=None`` = 主 Provider 仅换模型）。"""

    kind: str
    provider_id: str | None = None
    model: str


class ModelRouter:
    """模型路由器：resolve（配置层）/ route_aux（实例层），全链路回退不抛错。"""

    def __init__(
        self,
        *,
        registry: ProviderRegistry | None = None,
        main_provider: LLMProvider | None = None,
        main_model: str = "",
        file: Path | None = None,
    ) -> None:
        self._registry = registry
        self._main_provider = main_provider
        self._main_model = main_model
        self._file = file

    def _config(self) -> RoutingConfig:
        reg = self._registry or self._make_registry()
        return reg.load_routing()

    def resolve(self, kind: str) -> AuxRoute | None:
        """配置层解析：未启用/无规则/模型为空 → None（回退主模型）。"""
        try:
            cfg = self._config()
        except Exception:  # noqa: BLE001 — 回退是默认行为，读取失败等同未配置
            return None
        if not cfg.enabled:
            return None
        rule = cfg.rules.get(kind)
        if rule is None:
            return None
        model = rule.model or self._main_model
        if not model:
            return None
        return AuxRoute(kind=kind, provider_id=rule.provider, model=model)

    def resolve_provider_by_id(self, provider_id: str) -> LLMProvider | None:
        """按 id 构建实例：未配置/Key 不可解密/构建失败 → None（不抛错）。"""
        try:
            reg = self._registry or self._make_registry()
            return reg.resolve(provider_id)
        except Exception:  # noqa: BLE001 — 构建失败回退主模型
            return None

    def _make_registry(self) -> ProviderRegistry:
        return ProviderRegistry(file=self._file) if self._file else ProviderRegistry()

    def route_aux(self, kind: str) -> tuple[LLMProvider, str] | None:
        """实例层解析：返回 (Provider, model)；任何一步不可用 → None。"""
        route = self.resolve(kind)
        if route is None:
            return None
        provider = self._main_provider
        if route.provider_id:
            provider = self.resolve_provider_by_id(route.provider_id)
            if provider is None:
                return None
        if provider is None:
            return None
        return provider, route.model


class RoutedSummarizer:
    """压缩摘要的 LLM 生成器（kind='summarize'），并做 usage 归因。

    ``on_usage(delta, model)`` 由会话服务注入：预算入账 + usage 表按路由模型
    归因落库。LLM 调用任何异常 / 空产出返回 None（压缩器回退确定性摘要）。
    """

    def __init__(
        self,
        router: ModelRouter,
        on_usage: Callable[[UsageDelta, str], Awaitable[None]] | None = None,
    ) -> None:
        self._router = router
        self._on_usage = on_usage

    async def summarize(self, digest: str) -> str | None:
        aux = self._router.route_aux("summarize")
        if aux is None:
            return None
        provider, model = aux
        req = ChatRequest(
            messages=[Message(role="user", content=_SUMMARY_INSTRUCTION + digest)],
            model=model,
            max_tokens=1024,
        )
        parts: list[str] = []
        usage_in = 0
        usage_out = 0
        try:
            async for ev in provider.chat(req):
                if ev.type == "text_delta" and ev.text:
                    parts.append(ev.text)
                elif ev.type == "usage":
                    usage_in += ev.input_tokens or 0
                    usage_out += ev.output_tokens or 0
                elif ev.type == "error":
                    return None
        except Exception:  # noqa: BLE001 — 回退是默认行为
            return None
        text = "".join(parts).strip()
        if not text:
            return None
        if self._on_usage is not None and (usage_in or usage_out):
            await self._on_usage(
                UsageDelta(input_tokens=usage_in, output_tokens=usage_out), model
            )
        return text

    # 压缩器以 Callable[[str], Awaitable[str | None]] 注入，实例需可直接调用
    __call__ = summarize


# ── routing CRUD（CLI 消费；providers 数据保留共存）─────────────────────────


def routing_set(
    kind: str,
    *,
    provider: str | None = None,
    model: str | None = None,
    file: Path | None = None,
) -> RoutingConfig:
    """设置/更新一条路由规则（未启用时只写规则，不自动开启总开关）。"""
    reg = ProviderRegistry(file=file) if file else ProviderRegistry()
    cfg = reg.load_routing()
    cfg.rules[kind] = RoutingRule(provider=provider, model=model)
    reg.save_routing(cfg)
    return cfg


def routing_remove(kind: str, *, file: Path | None = None) -> bool:
    reg = ProviderRegistry(file=file) if file else ProviderRegistry()
    cfg = reg.load_routing()
    if kind not in cfg.rules:
        return False
    del cfg.rules[kind]
    reg.save_routing(cfg)
    return True


def routing_set_enabled(enabled: bool, *, file: Path | None = None) -> RoutingConfig:
    reg = ProviderRegistry(file=file) if file else ProviderRegistry()
    cfg = reg.load_routing()
    cfg.enabled = enabled
    reg.save_routing(cfg)
    return cfg


__all__ = [
    "AuxRoute",
    "KNOWN_ROUTE_KINDS",
    "ModelRouter",
    "RoutedSummarizer",
    "routing_remove",
    "routing_set",
    "routing_set_enabled",
]
