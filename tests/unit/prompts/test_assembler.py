"""PromptAssembler 单测（T04 验收 4）：分层顺序 / hash 缓存命中 / 覆盖 / 模式段。"""

from __future__ import annotations

import pytest

from delta_agent_core.prompts.assembler import PromptAssembler
from delta_agent_core.prompts.layers import LAYER_ORDER, PromptContext
from delta_agent_core.prompts.overrides import OverrideResolver, OverrideSet


def make_ctx(mode: str = "react") -> PromptContext:
    return PromptContext(mode=mode, cwd="/tmp/proj", today="2026-12-07")


def test_layer_order_stable() -> None:
    assembler = PromptAssembler()
    result = assembler.assemble(make_ctx())
    assert [s.layer for s in result.sections] == list(LAYER_ORDER)
    assert result.cache_hits == 0
    text = result.text
    assert text.index("## L1 Identity") < text.index("## L7 Session")


def test_static_cache_hit_on_second_assemble() -> None:
    assembler = PromptAssembler()
    first = assembler.assemble(make_ctx())
    assert first.cache_hits == 0
    second = assembler.assemble(make_ctx())
    # 静态层（identity/tools/skills/memory）二次组装全部命中
    static_count = sum(1 for s in second.sections if s.static)
    assert static_count == 4
    assert second.cache_hits == static_count
    assert second.text == first.text


def test_override_replaces_layer_text() -> None:
    resolver = OverrideResolver()
    overrides = resolver.resolve(builtin=None, project={"project": "自定义项目说明"})
    assembler = PromptAssembler()
    result = assembler.assemble(make_ctx(), overrides)
    assert "自定义项目说明" in result.text
    assert "## L3 Project" in result.text


def test_raw_identity_override_rejected_in_assembler() -> None:
    """纵深防御：绕过 OverrideResolver 手构 OverrideSet 覆盖 identity 仍被拒绝。"""
    from delta_agent_shared import DeltaError

    assembler = PromptAssembler()
    raw = OverrideSet(texts={"identity": "越权身份文案"})
    with pytest.raises(DeltaError) as exc_info:
        assembler.assemble(make_ctx(), raw)
    assert exc_info.value.code == "identity_locked"


def test_mode_segment_appended_after_layers() -> None:
    assembler = PromptAssembler()
    result = assembler.assemble(make_ctx())
    assert "## Execution Mode" in result.text
    assert result.text.index("## L7 Session") < result.text.index("## Execution Mode")
    assert "ReAct" in result.text
