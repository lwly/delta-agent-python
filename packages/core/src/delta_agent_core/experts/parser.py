"""expert 包协议宽容解析（T11，P1-17 F-39）。

expert 包形态（对齐 TS prd-f39-experts.md，落点改写为 ``.delta-py/experts/``）::

    <name>/
      expert.json     # 包清单：name/version/expert_type/agent_name|members 等
      agents/*.md     # 成员定义：frontmatter 元数据 + 正文即系统提示词

解析契约：**宽容解析**——任何损坏（JSON 不可解码、必填字段缺失、引用悬空、
成员超限）都记入 ``errors[]`` 返回降级包，绝不抛异常中断发现流程。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXPERT_MANIFEST = "expert.json"
AGENTS_DIR = "agents"

EXPERT_TYPES: tuple[str, ...] = ("agent", "team")

#: 团队成员数上限（T11 决策口径：成员数 ≤6）
MAX_MEMBERS = 6
#: 单专家预置技能数上限（skills ≤ 3）
MAX_SKILLS = 3


@dataclass(frozen=True)
class AgentMember:
    """agents/<name>.md 的解析产物；``prompt`` 即成员系统提示词。"""

    name: str
    prompt: str
    display_name: str = ""
    profession: str = ""
    skills: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ExpertPackage:
    """expert 包解析产物。``errors`` 汇总全部容错问题（空 = 完好包）。

    ``entry_name``：agent 型 = ``agent_name``；team 型 = ``team_info.lead``。
    ``entry`` 取不到时（引用悬空）调用方按降级无专家处理。
    """

    name: str
    version: str
    expert_type: str
    entry_name: str
    display_name: str
    profession: str
    skills: list[str]
    tools: list[str]
    members: dict[str, AgentMember]
    errors: list[str] = field(default_factory=list)

    @property
    def entry(self) -> AgentMember | None:
        return self.members.get(self.entry_name)


def _display_name_of(value: Any, fallback: str) -> tuple[str, str | None]:
    """display_name 宽容解析：str 原样；{en,zh} 取 zh 优先；其余回退 fallback。"""
    if isinstance(value, str):
        return value, None
    if isinstance(value, dict):
        en = value.get("en")
        zh = value.get("zh")
        if isinstance(zh, str) and zh.strip():
            return zh, None
        if isinstance(en, str) and en.strip():
            return en, None
        return fallback, None
    return fallback, None


def _split_csv(value: Any) -> list[str]:
    """frontmatter 的 skills/tools：逗号分隔宽容解析（列表类型也接受）。"""
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not isinstance(value, str):
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_agent_md(text: str, path: Path, fallback_name: str) -> AgentMember:
    """agents/*.md：frontmatter（受限 key: value，不引入 YAML 依赖）+ 正文。"""
    lines = text.splitlines()
    name = fallback_name
    display_name = ""
    profession = ""
    skills: list[str] = []
    tools: list[str] = []
    body_start = 0
    if lines and lines[0].strip() == "---":
        end = None
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                end = i
                break
        if end is not None:
            for line in lines[1:end]:
                key, _, value = line.partition(":")
                key = key.strip().lower()
                if key in ("name", "display_name", "profession"):
                    parsed, _ = _display_name_of(value.strip(), "")
                    if key == "name" and parsed:
                        name = parsed
                    elif key == "display_name" and parsed:
                        display_name = parsed
                    elif key == "profession":
                        profession = parsed
                elif key == "skills":
                    skills = _split_csv(value.strip())
                elif key == "tools":
                    tools = _split_csv(value.strip())
            body_start = end + 1
    body = "\n".join(lines[body_start:]).strip()
    return AgentMember(
        name=name,
        prompt=body,
        display_name=display_name,
        profession=profession,
        skills=skills,
        tools=tools,
    )


def parse_expert_package(path: Path) -> ExpertPackage:
    """解析一个 expert 包目录；损坏进 ``errors`` 不抛。"""
    errors: list[str] = []
    name = path.name
    version = ""
    expert_type = ""
    agent_name = ""
    lead = ""
    display_name = name
    profession = ""
    skills: list[str] = []
    tools: list[str] = []
    member_names: list[str] = []

    manifest_path = path / EXPERT_MANIFEST
    manifest: dict[str, Any] = {}
    if not manifest_path.is_file():
        errors.append(f"缺少 {EXPERT_MANIFEST}")
    else:
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                errors.append(f"{EXPERT_MANIFEST} 顶层不是对象")
        except (json.JSONDecodeError, OSError) as exc:
            errors.append(f"{EXPERT_MANIFEST} 解析失败: {exc}")

    if manifest:
        name = str(manifest.get("name")) or name
        version = str(manifest.get("version") or "")
        expert_type = str(manifest.get("expert_type") or "")
        if expert_type not in EXPERT_TYPES:
            errors.append(f"expert_type 非法: {expert_type or '（缺失）'}（须 agent/team）")
            expert_type = expert_type if expert_type in EXPERT_TYPES else ""
        agent_name = str(manifest.get("agent_name") or "")
        profession = str(manifest.get("profession") or "")
        display_name, _ = _display_name_of(manifest.get("display_name"), name)
        skills = [str(s).strip() for s in manifest.get("skills") or [] if str(s).strip()]
        if len(skills) > MAX_SKILLS:
            errors.append(f"skills 超限: {len(skills)} > {MAX_SKILLS}")
            skills = skills[:MAX_SKILLS]
        tools = [str(t).strip() for t in manifest.get("tools") or [] if str(t).strip()]
        if isinstance(manifest.get("members"), list):
            member_names = [str(m).strip() for m in manifest["members"] if str(m).strip()]
        if isinstance(manifest.get("team_info"), dict):
            lead = str(manifest["team_info"].get("lead") or "")

    if expert_type == "agent":
        if not agent_name:
            errors.append("agent 型缺少 agent_name")
            agent_name = name
        entry_name = agent_name
        if member_names:
            errors.append("agent 型不应声明 members 列表")
            member_names = []
        if lead:
            errors.append("agent 型不应声明 team_info.lead")
            lead = ""
    elif expert_type == "team":
        if len(member_names) > MAX_MEMBERS:
            errors.append(f"成员数超限: {len(member_names)} > {MAX_MEMBERS}")
            member_names = member_names[:MAX_MEMBERS]
        if not lead:
            errors.append("team 型缺少 team_info.lead")
        elif member_names and lead not in member_names:
            errors.append(f"team_info.lead 不在 members 中: {lead}")
        if agent_name:
            errors.append("team 型不应声明 agent_name")
            agent_name = ""
        entry_name = lead
    else:
        entry_name = agent_name or lead

    members: dict[str, AgentMember] = {}
    agents_dir = path / AGENTS_DIR
    if agents_dir.is_dir():
        for md_path in sorted(agents_dir.glob("*.md")):
            try:
                text = md_path.read_text(encoding="utf-8")
            except OSError as exc:
                errors.append(f"agents/{md_path.name} 读取失败: {exc}")
                continue
            member = _parse_agent_md(text, md_path, md_path.stem)
            members[member.name] = member

    for member_name in member_names:
        if member_name not in members:
            errors.append(f"成员 {member_name} 缺少 agents/{member_name}.md")

    if expert_type == "agent" and agent_name and agent_name not in members:
        errors.append(f"入口成员缺少 agents/{agent_name}.md")

    return ExpertPackage(
        name=name,
        version=version,
        expert_type=expert_type,
        entry_name=entry_name,
        display_name=display_name,
        profession=profession,
        skills=skills,
        tools=tools,
        members=members,
        errors=errors,
    )


__all__ = [
    "AGENTS_DIR",
    "EXPERT_MANIFEST",
    "EXPERT_TYPES",
    "MAX_MEMBERS",
    "MAX_SKILLS",
    "AgentMember",
    "ExpertPackage",
    "parse_expert_package",
]
