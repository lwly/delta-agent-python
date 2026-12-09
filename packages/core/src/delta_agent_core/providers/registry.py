"""Provider 配置管理（ProviderRegistry，对齐 TS 版 technical-design §3.4）。

本模块的「Provider 配置」指的是 ``~/.delta-py/models.json`` 中的 Provider 条目
（CRUD / 启停 / 默认与探测排序 / 连通性测试 / resolve 构建实例），**不是**
LLMProvider 适配器本身（见 ``llm/provider.py``）。

落盘格式与 TS 版同名同结构：``{version: 1, providers: [...]}``，字段 camelCase
（apiKey / baseUrl / default）。连通性测试策略：列模型 + 1-token 探测（N7）。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from delta_agent_shared import ConfigDirs, DeltaError, Message
from delta_agent_shared.types import CamelModel

from ..llm import ChatRequest, LLMProvider
from ..llm.providers import AnthropicProvider, DeepSeekProvider, OpenAICompatProvider, QwenProvider
from .keystore import KeyStore

Vendor = Literal["anthropic", "openai-compatible"]


class RoutingRule(CamelModel):
    """单条路由规则（T14 P1-13）：``provider`` 缺省 = 主 Provider 换模型。"""

    provider: str | None = None
    model: str | None = None


class RoutingConfig(CamelModel):
    """models.json 的 ``routing`` 块：总开关 + kind → 规则映射。

    kind 体系可扩展（distill/summarize/subagent 起步），任意字符串均可成键。
    """

    enabled: bool = False
    rules: dict[str, RoutingRule] = {}

KNOWN_VENDORS: dict[str, Vendor] = {
    "anthropic": "anthropic",
    "openai": "openai-compatible",
    "deepseek": "openai-compatible",
    "qwen": "openai-compatible",
}


class ProviderConfig(CamelModel):
    """models.json 中的单条 Provider 配置（``api_key`` 为存储形态非明文）。

    camelCase 别名保证落盘字段与 TS 版 models.json 同名（apiKey/baseUrl/default）。
    """

    id: str
    vendor: Vendor
    api_key: str = ""
    base_url: str | None = None
    model: str | None = None
    enabled: bool = True
    default: bool = False


class ProviderView(BaseModel):
    """对外展示形态（Key 掩码）。"""

    id: str
    vendor: Vendor
    base_url: str | None = None
    model: str | None = None
    enabled: bool
    default: bool
    key_masked: str


class TestResult(BaseModel):
    """连通性测试结果。"""

    ok: bool
    latency_ms: int
    detail: str


class ModelsFile(CamelModel):
    version: int = 1
    providers: list[ProviderConfig] = []
    #: 模型路由规则（T14 P1-13 F-32）：``{enabled, rules{kind:{provider?, model}}}``。
    #: 加载 all-or-nothing（任一非法整块忽略），见 ``_load``。
    routing: RoutingConfig | None = None


# 类作用域内 `list` 方法名会遮蔽内建泛型，跨方法标注统一用模块级别名
Views = list[ProviderView]
Ids = list[str]


def mask_key(plain: str) -> str:
    if not plain:
        return "（无法解密：请重新录入 Key）"
    if len(plain) <= 10:
        return f"{plain[:2]}****"
    return f"{plain[:6]}…{plain[-4:]}"


class ProviderRegistry:
    """Provider 配置注册表：CRUD / 启停排序 / 连通性测试 / resolve。"""

    def __init__(
        self,
        *,
        keystore: KeyStore | None = None,
        file: Path | None = None,
    ) -> None:
        self._keystore = keystore or KeyStore()
        self._file = file or ConfigDirs.user_file("models")

    # ── 落盘 ──────────────────────────────────────────────────────────────

    def _load(self) -> ModelsFile:
        try:
            raw = json.loads(self._file.read_text("utf-8"))
            if not isinstance(raw, dict):
                return ModelsFile()
            # routing 块 all-or-nothing：先剥离再单独校验，任一非法整块忽略，
            # 不影响 providers 的加载（T14 P1-13）
            routing_raw = raw.pop("routing", None)
            parsed = ModelsFile.model_validate(raw)
            if parsed.version == 1:
                if routing_raw is not None:
                    try:
                        parsed.routing = RoutingConfig.model_validate(routing_raw)
                    except ValueError:
                        parsed.routing = None
                return parsed
        except (OSError, ValueError):
            pass  # 缺失/损坏文件 → 空库（下次保存时覆盖）
        return ModelsFile()

    def _save(self, data: ModelsFile) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_name(self._file.name + ".tmp")
        tmp.write_text(
            data.model_dump_json(by_alias=True, indent=2) + "\n", "utf-8"
        )
        os.replace(tmp, self._file)
        # 与 KeyStore 密文同级的敏感配置（含 API Key 密文），收紧到 0600
        try:
            os.chmod(self._file, 0o600)
        except OSError:
            pass

    # ── CRUD ──────────────────────────────────────────────────────────────

    # 方法名 list 与内建 list 泛型在类作用域内冲突，用模块级别名标注返回类型
    def list(self) -> Views:  # noqa: A003 方法名对齐 TS ProviderManager.list
        views: list[ProviderView] = []
        for p in self._load().providers:
            plain = self._keystore.get(p.id, p.api_key)
            views.append(
                ProviderView(
                    id=p.id,
                    vendor=p.vendor,
                    base_url=p.base_url,
                    model=p.model,
                    enabled=p.enabled,
                    default=p.default,
                    key_masked=mask_key(plain),
                )
            )
        return views

    def upsert(self, cfg: ProviderConfig, key: str | None = None) -> None:
        """新增或替换 Provider。``key`` 为明文；留空编辑时保留原 Key（密文原样沿用）。"""
        data = self._load()
        idx = next((i for i, p in enumerate(data.providers) if p.id == cfg.id), -1)
        if not key and idx < 0:
            raise DeltaError("apiKey 不能为空")
        entry = cfg.model_copy(deep=True)
        if key:
            entry.api_key = self._keystore.set(cfg.id, key)
        else:
            entry.api_key = data.providers[idx].api_key
        if idx >= 0:
            entry.enabled = data.providers[idx].enabled
            entry.default = data.providers[idx].default
            data.providers[idx] = entry
        else:
            data.providers.append(entry)
        if cfg.default:
            self._apply_default(data, cfg.id)
        self._save(data)

    def remove(self, provider_id: str) -> bool:
        data = self._load()
        idx = next((i for i, p in enumerate(data.providers) if p.id == provider_id), -1)
        if idx < 0:
            return False
        was_default = data.providers[idx].default
        data.providers.pop(idx)
        if was_default and data.providers:
            data.providers[0].default = True
        self._save(data)
        return True

    def set_default(self, provider_id: str) -> None:
        data = self._load()
        self._apply_default(data, provider_id)
        self._save(data)

    def set_enabled(self, provider_id: str, enabled: bool) -> None:
        data = self._load()
        target = self._find(data, provider_id)
        target.enabled = enabled
        if not enabled and target.default:
            target.default = False
            for p in data.providers:
                if p.enabled:
                    p.default = True
                    break
        self._save(data)

    def move(self, provider_id: str, direction: Literal["up", "down"]) -> None:
        """调整探测顺序（启停排序）。"""
        data = self._load()
        idx = next((i for i, p in enumerate(data.providers) if p.id == provider_id), -1)
        if idx < 0:
            raise DeltaError(f"未找到 provider: {provider_id}")
        to = idx - 1 if direction == "up" else idx + 1
        if to < 0 or to >= len(data.providers):
            return
        data.providers[idx], data.providers[to] = data.providers[to], data.providers[idx]
        self._save(data)

    def active_ids(self) -> Ids:
        """启用中的 Provider，按探测顺序（default 优先，其余按存储顺序）。"""
        enabled = [p for p in self._load().providers if p.enabled]
        enabled.sort(key=lambda p: not p.default)
        return [p.id for p in enabled]

    @staticmethod
    def _find(data: ModelsFile, provider_id: str) -> ProviderConfig:
        for p in data.providers:
            if p.id == provider_id:
                return p
        raise DeltaError(f"未找到 provider: {provider_id}")

    @staticmethod
    def _apply_default(data: ModelsFile, provider_id: str) -> None:
        target = ProviderRegistry._find(data, provider_id)
        _ = target  # 存在性校验
        for p in data.providers:
            p.default = p.id == provider_id

    # ── routing（T14 P1-13：与 providers 同文件共存）───────────────────────

    def load_routing(self) -> RoutingConfig:
        """读取路由配置（缺失/非法块返回缺省 disabled）。"""
        data = self._load()
        return data.routing or RoutingConfig()

    def save_routing(self, cfg: RoutingConfig) -> None:
        """写回路由配置（保留 providers 与版本号）。"""
        data = self._load()
        data.routing = cfg
        self._save(data)

    # ── resolve / 连通性 ──────────────────────────────────────────────────

    def resolve(self, provider_id: str) -> LLMProvider:
        """按存储配置构建 live LLMProvider（Key 必须可解密）。"""
        stored = self._find(self._load(), provider_id)
        api_key = self._keystore.get(stored.id, stored.api_key)
        if not api_key:
            raise DeltaError(f"provider {stored.id} 的 Key 无法解密（请重新录入）")
        return self._build(stored, api_key)

    @staticmethod
    def _build(cfg: ProviderConfig, api_key: str) -> LLMProvider:
        if cfg.vendor == "anthropic":
            return AnthropicProvider(
                api_key=api_key, base_url=cfg.base_url, model=cfg.model
            )
        # 对齐 TS manager.ts：models.json 的 vendor 只存 anthropic|openai-compatible，
        # DeepSeek/Qwen 按 provider id 识别 preset（vendor 字段不变）
        if cfg.id == "deepseek":
            return DeepSeekProvider(api_key=api_key, base_url=cfg.base_url, model=cfg.model)
        if cfg.id == "qwen":
            return QwenProvider(api_key=api_key, base_url=cfg.base_url, model=cfg.model)
        return OpenAICompatProvider(
            provider_id=cfg.id, api_key=api_key, base_url=cfg.base_url, model=cfg.model
        )

    async def test(self, provider_id: str, timeout_s: float = 15.0) -> TestResult:
        """连通性测试：配置了默认模型 → 1-token 探测；未配置 → 列模型后逐个探测
        （上限 5 个），N7 推荐策略。"""
        stored = self._find(self._load(), provider_id)
        api_key = self._keystore.get(stored.id, stored.api_key)
        if not api_key:
            return TestResult(ok=False, latency_ms=0, detail="Key 无法解密（请重新录入）")
        provider = self._build(stored, api_key)
        model = stored.model or ""
        if model:
            return await probe_chat(provider, model, timeout_s)
        models = await provider.list_models()
        if not models:
            return TestResult(ok=False, latency_ms=0, detail="网关返回了空模型列表")
        last = TestResult(ok=False, latency_ms=0, detail="网关无可用模型")
        for m in models[:5]:
            probe_provider = self._build(stored.model_copy(update={"model": m.id}), api_key)
            r = await probe_chat(probe_provider, m.id, timeout_s)
            if r.ok:
                return r.model_copy(update={"detail": f"连通正常（自动选用模型 {m.id}）"})
            last = r
        return TestResult(
            ok=False,
            latency_ms=last.latency_ms,
            detail=f"已探测 {min(len(models), 5)} 个模型均失败（最后一个：{last.detail}）",
        )


async def probe_chat(provider: LLMProvider, model: str, timeout_s: float) -> TestResult:
    """最小 chat 请求探测连通性（max_tokens=1 的 1-token 探测）。"""
    start = time.monotonic()
    try:
        req = ChatRequest(
            messages=[Message(role="user", content="ping")],
            model=model,
            max_tokens=1,
        )
        async with asyncio.timeout(timeout_s):
            async for ev in provider.chat(req):
                if ev.type == "error":
                    return TestResult(
                        ok=False,
                        latency_ms=_elapsed_ms(start),
                        detail=ev.message or "provider error",
                    )
                if ev.type == "done":
                    break
        return TestResult(ok=True, latency_ms=_elapsed_ms(start), detail="连通正常")
    except Exception as exc:
        return TestResult(ok=False, latency_ms=_elapsed_ms(start), detail=str(exc))


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


__all__ = [
    "KNOWN_VENDORS",
    "ModelsFile",
    "ProviderConfig",
    "ProviderRegistry",
    "ProviderView",
    "RoutingConfig",
    "RoutingRule",
    "TestResult",
    "mask_key",
    "probe_chat",
]
