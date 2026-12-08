"""T11 P1-17 expert 包解析单测：宽容解析（errors[] 不抛）/ 校验 / 成员与入口。"""

from __future__ import annotations

import json
from pathlib import Path

from delta_agent_core.experts import parse_expert_package


def _write_package(
    base: Path,
    name: str,
    manifest: dict[str, object],
    agents: dict[str, str] | None = None,
) -> Path:
    pkg = base / name
    pkg.mkdir(parents=True)
    (pkg / "expert.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    agents_dir = pkg / "agents"
    agents_dir.mkdir()
    for file_name, text in (agents or {}).items():
        (agents_dir / file_name).write_text(text, encoding="utf-8")
    return pkg


AGENT_MANIFEST: dict[str, object] = {
    "name": "reviewer",
    "version": "1.2.0",
    "expert_type": "agent",
    "agent_name": "main",
    "display_name": {"en": "Reviewer", "zh": "评审专家"},
    "profession": "代码评审",
    "skills": ["commit", "deploy"],
    "tools": ["read_file", "grep_search"],
}


def test_parse_valid_agent_package(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path,
        "reviewer",
        AGENT_MANIFEST,
        {"main.md": "---\nname: main\nprofession: 评审员\n---\n你是评审专家正文。"},
    )
    parsed = parse_expert_package(pkg)
    assert parsed.errors == []
    assert parsed.name == "reviewer"
    assert parsed.version == "1.2.0"
    assert parsed.expert_type == "agent"
    assert parsed.entry_name == "main"
    assert parsed.display_name == "评审专家"  # zh 优先
    assert parsed.profession == "代码评审"
    assert parsed.skills == ["commit", "deploy"]
    assert parsed.tools == ["read_file", "grep_search"]
    entry = parsed.entry
    assert entry is not None
    assert entry.prompt == "你是评审专家正文。"
    assert entry.profession == "评审员"


def test_parse_display_name_string_form(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path,
        "simple",
        {**AGENT_MANIFEST, "name": "simple", "display_name": "简包", "agent_name": "solo"},
        {"solo.md": "直接正文"},
    )
    parsed = parse_expert_package(pkg)
    assert parsed.errors == []
    assert parsed.display_name == "简包"
    # 无 frontmatter：正文全部作为提示词
    assert parsed.entry is not None
    assert parsed.entry.prompt == "直接正文"


def test_parse_tolerant_broken_manifest(tmp_path: Path) -> None:
    pkg = tmp_path / "broken"
    pkg.mkdir()
    (pkg / "expert.json").write_text("{不是 JSON", encoding="utf-8")
    parsed = parse_expert_package(pkg)
    assert parsed.errors  # 记录错误不抛
    assert parsed.name == "broken"  # 回退目录名
    assert parsed.entry is None


def test_parse_missing_manifest(tmp_path: Path) -> None:
    pkg = tmp_path / "empty"
    pkg.mkdir()
    parsed = parse_expert_package(pkg)
    assert any("缺少 expert.json" in e for e in parsed.errors)


def test_parse_agent_type_validations(tmp_path: Path) -> None:
    # agent_name 悬空 / skills 超限 / 多余 members
    pkg = _write_package(
        tmp_path,
        "badagent",
        {
            "name": "badagent",
            "expert_type": "agent",
            "agent_name": "ghost",
            "skills": ["a", "b", "c", "d"],
            "members": ["extra"],
        },
        {"other.md": "别的成员"},
    )
    parsed = parse_expert_package(pkg)
    assert any("agents/ghost.md" in e for e in parsed.errors)
    assert any("skills 超限" in e for e in parsed.errors)
    assert parsed.skills == ["a", "b", "c"]  # 截到 3 个
    assert any("不应声明 members" in e for e in parsed.errors)


def test_parse_team_type_validations(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path,
        "teamx",
        {
            "name": "teamx",
            "expert_type": "team",
            "members": ["lead", "coder"],
            "team_info": {"lead": "lead"},
        },
        {
            "lead.md": "---\nname: lead\n---\n我是 lead",
            "coder.md": "---\nname: coder\ntools: read_file, write_file\n---\n我是 coder",
        },
    )
    parsed = parse_expert_package(pkg)
    assert parsed.errors == []
    assert parsed.entry_name == "lead"
    assert parsed.entry is not None and parsed.entry.prompt == "我是 lead"
    coder = parsed.members["coder"]
    assert coder.tools == ["read_file", "write_file"]


def test_parse_team_missing_lead(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path,
        "nolead",
        {"name": "nolead", "expert_type": "team", "members": ["a"]},
        {"a.md": "成员 A"},
    )
    parsed = parse_expert_package(pkg)
    assert any("缺少 team_info.lead" in e for e in parsed.errors)


def test_parse_team_lead_not_in_members(tmp_path: Path) -> None:
    pkg = _write_package(
        tmp_path,
        "wronglead",
        {
            "name": "wronglead",
            "expert_type": "team",
            "members": ["a"],
            "team_info": {"lead": "ghost"},
        },
        {"a.md": "成员 A"},
    )
    parsed = parse_expert_package(pkg)
    assert any("team_info.lead 不在 members" in e for e in parsed.errors)


def test_parse_team_member_cap(tmp_path: Path) -> None:
    names = [f"m{i}" for i in range(8)]
    agents = {n: f"---\nname: {n}\n---\n成员" for n in names}
    pkg = _write_package(
        tmp_path,
        "big",
        {"name": "big", "expert_type": "team", "members": names, "team_info": {"lead": "m0"}},
        agents,
    )
    parsed = parse_expert_package(pkg)
    assert any("成员数超限" in e for e in parsed.errors)
    assert len(parsed.members) <= 6
