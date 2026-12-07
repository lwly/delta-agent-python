"""OverrideResolver 单测（T04 验收 4）：三级覆盖优先级 + Identity locked 负向。"""

from __future__ import annotations

import pytest

from delta_agent_core.prompts.overrides import OverrideResolver, load_project_overrides
from delta_agent_shared import DeltaError


def test_project_overrides_builtin() -> None:
    resolver = OverrideResolver()
    result = resolver.resolve(
        builtin={"project": "内置项目段"}, project={"project": "项目级项目段"}
    )
    assert result.texts["project"] == "项目级项目段"


def test_session_overrides_project() -> None:
    resolver = OverrideResolver()
    result = resolver.resolve(
        builtin={"project": "内置"},
        project={"project": "项目级"},
        session={"project": "会话级"},
    )
    assert result.texts["project"] == "会话级"


def test_identity_in_builtin_is_default_not_override() -> None:
    resolver = OverrideResolver()
    result = resolver.resolve(builtin={"identity": "内置身份文案"})
    assert result.texts["identity"] == "内置身份文案"


@pytest.mark.parametrize("level", ["project", "session"])
def test_identity_locked_rejects_override(level: str) -> None:
    resolver = OverrideResolver()
    kwargs = {"builtin": None, "project": None, "session": None}
    kwargs[level] = {"identity": "试图覆盖身份层"}
    with pytest.raises(DeltaError) as exc_info:
        resolver.resolve(**kwargs)
    assert exc_info.value.code == "identity_locked"


def test_unknown_layer_rejected() -> None:
    resolver = OverrideResolver()
    with pytest.raises(DeltaError) as exc_info:
        resolver.resolve(project={"nope": "未知层"})
    assert exc_info.value.code == "unknown_layer"


def test_load_project_overrides_from_agent_md(tmp_path) -> None:
    d = tmp_path / ".delta-py"
    d.mkdir()
    (d / "agent.md").write_text("本仓库使用 pnpm，禁止 npm。", "utf-8")
    assert load_project_overrides(tmp_path) == {"project": "本仓库使用 pnpm，禁止 npm。"}


def test_load_project_overrides_missing(tmp_path) -> None:
    assert load_project_overrides(tmp_path) == {}
