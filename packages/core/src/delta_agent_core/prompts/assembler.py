"""PromptAssembler：L1–L8 有序组装 + 静态段 hash 缓存（T04，P0-12）。

本模块的「缓存」指的是静态层（``static=True``）产物的 sha256 键缓存（对齐 TS
版静态段缓存）。**预留说明**：M1 各静态层 build 本身廉价，命中时不产生实际
计算收益（查缓存前 build 已完成）；缓存价值在 T07 三模式全量生效、静态段构建
变重后显现，命中计数（``cache_hits``）自始可用作验证依据。模式段
（engine/mode_prompt）不属八层，追加在八层之后。

``ASSEMBLER_VERSION`` 参与静态缓存键：层结构变化（如 T11 新增 Expert 层）
时 bump，保证旧键全部失效（缓存前缀失效），不做键迁移。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from delta_agent_shared import DeltaError

from ..engine.mode_prompt import mode_prompt_segment
from .layers import LAYER_HEADERS, PromptContext, PromptLayer, PromptSection, default_layers
from .overrides import OverrideSet

#: 组装器版本：参与静态缓存键；层结构/静态段语义变化时 bump（T11 Expert 层 → 2）
ASSEMBLER_VERSION = 2


@dataclass
class SystemPrompt:
    """组装产物：完整文本 + 各层分段 + 本次缓存命中数（测试/观测用）。"""

    text: str
    sections: list[PromptSection] = field(default_factory=list)
    cache_hits: int = 0


class PromptAssembler:
    """按层顺序组装 SystemPrompt。"""

    def __init__(self, layers: list[PromptLayer] | None = None) -> None:
        self._layers = layers if layers is not None else default_layers()
        self._static_cache: dict[str, str] = {}
        self.cache_hits = 0

    def assemble(
        self, ctx: PromptContext, overrides: OverrideSet | None = None
    ) -> SystemPrompt:
        """按 L1–L7 顺序组装；覆盖文本替换层默认；末尾追加模式段。"""
        parts: list[str] = []
        sections: list[PromptSection] = []
        hits = 0
        for layer in self._layers:
            section = layer.build(ctx)
            text = section.text
            if overrides is not None and section.layer in overrides.texts:
                # 纵深防御：OverrideSet 是普通 dataclass，调用方可能绕过
                # OverrideResolver 手构——identity locked 在组装侧再挡一道
                if section.layer == "identity":
                    raise DeltaError(
                        "identity 层为 locked，拒绝提示词覆盖", code="identity_locked"
                    )
                text = overrides.texts[section.layer]
            if section.static:
                key = hashlib.sha256(
                    f"v{ASSEMBLER_VERSION}:{section.layer}:{text}".encode()
                ).hexdigest()
                cached = self._static_cache.get(key)
                if cached is not None:
                    hits += 1
                    text = cached
                else:
                    self._static_cache[key] = text
            sections.append(
                PromptSection(layer=section.layer, text=text, static=section.static)
            )
            if text.strip():
                parts.append(f"## {LAYER_HEADERS[section.layer]}\n{text}")
        parts.append(f"## Execution Mode\n{mode_prompt_segment(ctx.mode)}")
        self.cache_hits += hits
        return SystemPrompt(text="\n\n".join(parts), sections=sections, cache_hits=hits)
