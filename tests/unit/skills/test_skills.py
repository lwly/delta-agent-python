"""T08 P1-03 Skills 单测：SKILL.md 解析、三层覆盖、两阶段加载、工具往返。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.skills import SkillState, discover_skills, parse_skill_md
from delta_agent_core.tools.base import ToolContext
from delta_agent_core.tools.builtin import (
    LoadSkillTool,
    UnloadSkillTool,
)
from delta_agent_shared.errors import DeltaError


def _write_skill(base: Path, name: str, description: str, body: str) -> Path:
    skill_dir = base / name
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8"
    )
    return skill_file


def test_parse_skill_md() -> None:
    text = "---\nname: commit\ndescription: 提交规范\n---\n正文内容第一行\n第二行"
    skill = parse_skill_md(text, Path("/tmp/commit/SKILL.md"), "project")
    assert skill.name == "commit"
    assert skill.description == "提交规范"
    assert skill.body == "正文内容第一行\n第二行"


def test_parse_skill_md_no_frontmatter() -> None:
    skill = parse_skill_md("直接正文", Path("/tmp/foo/SKILL.md"), "user")
    assert skill.name == "foo"  # 缺 frontmatter 时回退目录名
    assert skill.body == "直接正文"


def test_discover_and_layered_override(isolated_home: Path, tmp_path: Path) -> None:
    user_skill = _write_skill(
        isolated_home / ".delta-py" / "skills", "review", "用户级描述", "用户级正文"
    )
    _write_skill(
        tmp_path / "proj" / ".delta-py" / "skills", "review", "项目级描述", "项目级正文"
    )
    _write_skill(tmp_path / "proj" / ".delta-py" / "skills", "deploy", "项目专属", "部署正文")
    discovered = discover_skills(tmp_path / "proj")
    assert {s.name for s in discovered} == {"review", "deploy"}

    state = SkillState(tmp_path / "proj")
    assert state.names() == ["deploy", "review"]
    listings = state.listings()
    # 项目级覆盖用户级：同名 review 显示项目级描述
    assert "review — 项目级描述" in listings
    assert "deploy — 项目专属" in listings
    assert user_skill.exists()


def test_two_phase_load_unload(isolated_home: Path, tmp_path: Path) -> None:
    _write_skill(tmp_path / "proj" / ".delta-py" / "skills", "deploy", "项目专属", "部署正文步骤")
    state = SkillState(tmp_path / "proj")
    # 第一阶段：清单不含正文
    assert all("部署正文步骤" not in item for item in state.listings())
    # 第二阶段：加载全文
    body = state.load("deploy")
    assert body == "部署正文步骤"
    assert state.loaded_names() == ["deploy"]
    assert "部署正文步骤" in "\n".join(state.loaded_texts())
    # 卸载
    state.unload("deploy")
    assert state.loaded_names() == []


def test_load_unknown_skill_raises() -> None:
    state = SkillState()
    with pytest.raises(DeltaError):
        state.load("不存在")


async def test_load_unload_tools(isolated_home: Path, tmp_path: Path) -> None:
    _write_skill(tmp_path / "proj" / ".delta-py" / "skills", "deploy", "项目专属", "部署正文步骤")
    state = SkillState(tmp_path / "proj")
    ctx = ToolContext(session_id="s", project_id="p", skills=state)
    load = await LoadSkillTool().execute({"name": "deploy"}, ctx)
    assert load.ok and "部署正文步骤" in load.output
    unload = await UnloadSkillTool().execute({"name": "deploy"}, ctx)
    assert unload.ok
    # 未加载时卸载报错 → 工具返回失败 Observation
    again = await UnloadSkillTool().execute({"name": "deploy"}, ctx)
    assert not again.ok


async def test_memory_tools_with_store(tmp_path) -> None:
    from delta_agent_core.memory import MemoryStore
    from delta_agent_core.session.store import SessionStore
    from delta_agent_core.tools.builtin import RecallMemoryTool, SaveMemoryTool

    store = await SessionStore.create(tmp_path / "t.db")
    try:
        memory = MemoryStore(store.conn)
        ctx = ToolContext(session_id="s", project_id="p1", memory=memory)
        saved = await SaveMemoryTool().execute(
            {"content": "项目用 pytest 跑测试", "layer": "dynamic"}, ctx
        )
        assert saved.ok
        recalled = await RecallMemoryTool().execute({"query": "pytest"}, ctx)
        assert recalled.ok and "pytest" in recalled.output
        missing = await RecallMemoryTool().execute({"query": "完全无关"}, ctx)
        assert missing.ok and "无匹配记忆" in missing.output
    finally:
        await store.close()
