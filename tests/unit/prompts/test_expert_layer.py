"""T11 Expert 层与 ASSEMBLER_VERSION 缓存失效单测。"""

from __future__ import annotations

import hashlib

from delta_agent_core.prompts.assembler import ASSEMBLER_VERSION, PromptAssembler
from delta_agent_core.prompts.layers import LAYER_ORDER, PromptContext


def make_ctx(**kwargs: object) -> PromptContext:
    return PromptContext(mode="react", cwd="/tmp/proj", today="2026-12-08", **kwargs)


def test_expert_layer_empty_when_unbound() -> None:
    """无专家会话：expert 段为空且不进提示词文本（前缀不受影响）。"""
    assembler = PromptAssembler()
    result = assembler.assemble(make_ctx())
    expert = [s for s in result.sections if s.layer == "expert"]
    assert len(expert) == 1
    assert expert[0].text == ""
    assert "L5 Expert" not in result.text


def test_expert_layer_order_and_content() -> None:
    assert LAYER_ORDER.index("tools") < LAYER_ORDER.index("expert") < LAYER_ORDER.index("skills")
    assembler = PromptAssembler()
    result = assembler.assemble(
        make_ctx(
            expert_text="你是评审专家。",
            expert_roster=["coder Coder（编码）"],
        )
    )
    assert "## L5 Expert" in result.text
    assert "你是评审专家。" in result.text
    assert "- coder Coder（编码）" in result.text
    assert result.text.index("## L4 Tools") < result.text.index("## L5 Expert")
    assert result.text.index("## L5 Expert") < result.text.index("## L6 Skills")


def test_expert_layer_truncates_to_6000() -> None:
    assembler = PromptAssembler()
    result = assembler.assemble(make_ctx(expert_text="长" * 7000))
    expert = [s for s in result.sections if s.layer == "expert"][0]
    assert len(expert.text) < 7000
    assert "截断" in expert.text


def test_assembler_version_bump_invalidates_stale_cache_keys() -> None:
    """v1 键（无版本前缀）在 v2 组装器下不得命中：缓存前缀失效断言。"""
    assembler = PromptAssembler()
    ctx = make_ctx(expert_text="专家提示词")
    ctx_identity_text = assembler.assemble(ctx).sections[0].text
    stale_key = hashlib.sha256(f"identity:{ctx_identity_text}".encode()).hexdigest()
    assembler._static_cache[stale_key] = "STALE"
    result = assembler.assemble(ctx)
    assert "STALE" not in result.text
    # identity 的 v2 正键与 v1 陈旧键不同（版本前缀参与散列）
    v2_key = hashlib.sha256(
        f"v{ASSEMBLER_VERSION}:identity:{ctx_identity_text}".encode()
    ).hexdigest()
    assert stale_key != v2_key


def test_assembler_version_is_two() -> None:
    assert ASSEMBLER_VERSION == 2
