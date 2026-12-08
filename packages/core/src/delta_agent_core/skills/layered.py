"""Skills 三层覆盖与会话内加载状态（T08，P1-03）。

本模块的「三层覆盖」指的是 Skill 解析产物的合并优先级：用户级 < 项目级 <
会话级（``session_overrides`` 由调用方注入，默认空）；「已加载集合」指的是
本会话经 ``load_skill`` 全文注入的 Skill 运行时状态（供 L5 层注入与
``unload_skill`` 卸载），不是磁盘上的 Skill 文件本身。
"""

from __future__ import annotations

from pathlib import Path

from delta_agent_shared.errors import DeltaError

from .loader import SkillDef, discover_skills


class SkillState:
    """会话级 Skill 状态：发现合并 + 已加载集合（可变对象，随 ToolContext 传递）。"""

    def __init__(
        self,
        project_root: Path | str | None = None,
        session_overrides: dict[str, str] | None = None,
    ) -> None:
        self._skills: dict[str, SkillDef] = {}
        for skill in discover_skills(project_root):
            existing = self._skills.get(skill.name)
            # 用户级 < 项目级：同名项目级覆盖用户级
            if existing is None or (
                existing.source == "user" and skill.source == "project"
            ):
                self._skills[skill.name] = skill
        for name, text in (session_overrides or {}).items():
            base = self._skills.get(name)
            self._skills[name] = SkillDef(
                name=name,
                description=base.description if base else "",
                body=text,
                path=base.path if base else Path(name),
                source="session",
            )
        self._loaded: dict[str, SkillDef] = {}

    def names(self) -> list[str]:
        return sorted(self._skills)

    def listings(self) -> list[str]:
        """L5 清单口径：``name — description``（不含正文，两阶段加载第一阶段）。"""
        return [
            f"{s.name} — {s.description}" for name, s in sorted(self._skills.items())
        ]

    def load(self, name: str) -> str:
        """按需加载全文（第二阶段）。已加载直接返回正文；未知名报错。"""
        skill = self._skills.get(name)
        if skill is None:
            raise DeltaError(f"未知 Skill: {name}", code="skill_not_found")
        self._loaded[name] = skill
        return skill.body

    def unload(self, name: str) -> str:
        """卸载已加载 Skill；未加载报错。返回被卸载的正文。"""
        skill = self._loaded.pop(name, None)
        if skill is None:
            raise DeltaError(f"Skill 未加载: {name}", code="skill_not_loaded")
        return skill.body

    def loaded_texts(self) -> list[str]:
        """已加载 Skill 的注入文本（L5 层第二阶段内容）。"""
        return [f"{s.name}:\n{s.body}" for _, s in sorted(self._loaded.items())]

    def loaded_names(self) -> list[str]:
        return sorted(self._loaded)


__all__ = ["SkillState"]
