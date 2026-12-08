"""SKILL.md 包发现与解析（T08，P1-03）。

本模块的「Skill」指的是 ``skills/<name>/SKILL.md`` 形态的提示词包（frontmatter
name/description + 正文），不是 MCP 工具也不是内置工具。

frontmatter 用受限 ``key: value`` 行解析（不引入 YAML 依赖）：首个 ``---`` 与
下一个 ``---`` 之间为元数据，其后全部为正文。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from delta_agent_shared import ConfigDirs

SKILL_FILE = "SKILL.md"


@dataclass(frozen=True)
class SkillDef:
    """一个 Skill 包的解析产物。``source`` 为覆盖层级：user < project。"""

    name: str
    description: str
    body: str
    path: Path
    source: str


def parse_skill_md(text: str, path: Path, source: str) -> SkillDef:
    """解析 SKILL.md：frontmatter（name/description）+ 正文。"""
    lines = text.splitlines()
    name = path.parent.name
    description = ""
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
                value = value.strip()
                if key == "name" and value:
                    name = value
                elif key == "description":
                    description = value
            body_start = end + 1
    body = "\n".join(lines[body_start:]).strip()
    return SkillDef(name=name, description=description, body=body, path=path, source=source)


def discover_skills(project_root: Path | str | None = None) -> list[SkillDef]:
    """扫描用户级 ``~/.delta-py/skills/`` 与项目级 ``<root>/.delta-py/skills/``。

    单目录/单文件损坏只跳过自身，不中断发现；同名时调用方按 source 优先级合并
    （见 ``layered.SkillState``）。"""
    roots: list[tuple[Path, str]] = [(ConfigDirs.user_file("skills"), "user")]
    if project_root is not None:
        roots.append((ConfigDirs.project_file(Path(project_root), "skills"), "project"))
    found: list[SkillDef] = []
    for base, source in roots:
        if not base.is_dir():
            continue
        for skill_dir in sorted(base.iterdir()):
            skill_file = skill_dir / SKILL_FILE
            if not skill_dir.is_dir() or not skill_file.is_file():
                continue
            try:
                text = skill_file.read_text(encoding="utf-8")
            except OSError:
                continue
            found.append(parse_skill_md(text, skill_file, source))
    return found


__all__ = ["SKILL_FILE", "SkillDef", "discover_skills", "parse_skill_md"]
