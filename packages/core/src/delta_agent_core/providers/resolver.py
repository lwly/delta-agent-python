"""运行时 Provider 解析（对齐 TS resolveProviderFromEnv）。

本模块的「解析」指的是把「显式 id / 环境变量 / 存储配置」归一到 live
LLMProvider 实例的决策链，不是 Provider 配置的 CRUD（见 ``registry.py``）。

优先级（对齐 TS）：``DELTA_FAKE_PROVIDER``（E2E 注入，最高）> 显式 id >
``DELTA_PROVIDER`` 环境变量 > 各家 Key 环境变量 > 存储配置
（``~/.delta-py/models.json``，``delta-py models add`` 写入）。
"""

from __future__ import annotations

import os

from delta_agent_shared import DeltaError

from ..llm.fake import FAKE_MODES, FakeProvider
from ..llm.provider import LLMProvider
from ..llm.providers.anthropic import AnthropicProvider
from ..llm.providers.openai_compat import DeepSeekProvider, OpenAICompatProvider, QwenProvider
from .registry import ProviderRegistry

# 家厂商环境变量约定（对齐 TS PROVIDER_ENV；anthropic 单独处理）
ENV_PROVIDER_KEYS: dict[str, tuple[str, str | None]] = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"),
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
    "qwen": ("DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL"),
}


def resolve_provider(
    explicit_id: str | None = None,
    *,
    registry: ProviderRegistry | None = None,
) -> LLMProvider:
    """按优先级链解析可用的 LLMProvider；全部失败抛 ``DeltaError``。"""
    fake_mode = os.environ.get("DELTA_FAKE_PROVIDER", "")
    if fake_mode in FAKE_MODES:
        return FakeProvider(fake_mode)  # type: ignore[arg-type]

    reg = registry or ProviderRegistry()
    errors: list[str] = []

    candidates: list[str] = []
    if explicit_id:
        candidates = [explicit_id]
    elif env_pid := os.environ.get("DELTA_PROVIDER"):
        candidates = [env_pid]

    # 环境变量 Key 路径（对齐 TS：wanted 未指定时按 anthropic/deepseek/qwen/openai 探测）
    if not candidates:
        for pid, (key_env, base_env) in ENV_PROVIDER_KEYS.items():
            api_key = os.environ.get(key_env)
            if not api_key:
                continue
            model = os.environ.get("DELTA_MODEL")
            base = os.environ.get(base_env) if base_env else None
            if pid == "anthropic":
                return AnthropicProvider(api_key=api_key, base_url=base, model=model)
            # 与 registry._build 同口径：家厂商走专属类（preset base/model/thinking_field）
            if pid == "deepseek":
                return DeepSeekProvider(api_key=api_key, base_url=base, model=model)
            if pid == "qwen":
                return QwenProvider(api_key=api_key, base_url=base, model=model)
            return OpenAICompatProvider(
                provider_id=pid, api_key=api_key, base_url=base, model=model
            )

    # 存储配置路径（delta-py models add）
    wanted = explicit_id or os.environ.get("DELTA_PROVIDER")
    for pid in reg.active_ids():
        if wanted and pid != wanted:
            continue
        try:
            return reg.resolve(pid)
        except DeltaError as exc:
            errors.append(f"{pid}: {exc.message}")

    tried = wanted or "anthropic/deepseek/qwen/openai"
    hint = f"\n存储配置解析失败：\n  {chr(10).join(errors)}" if errors else ""
    raise DeltaError(
        f"未找到可用的 Provider（尝试顺序：{tried}）。请设置对应 API Key："
        f"ANTHROPIC_API_KEY / DEEPSEEK_API_KEY / DASHSCOPE_API_KEY / OPENAI_API_KEY，"
        f"或用 DELTA_PROVIDER / --provider 指定，或运行 `delta-py models add` 保存配置。{hint}"
    )
