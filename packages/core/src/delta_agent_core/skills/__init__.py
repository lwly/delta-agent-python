"""Skills 包：SKILL.md 发现/解析（loader）+ 三层覆盖与加载状态（layered）。

本包的「Skills」指的是 ``skills/<name>/SKILL.md`` 提示词包体系（T08，P1-03），
两阶段按需加载：L5 层只列清单，``load_skill`` 工具按需注入全文。
"""

from .layered import SkillState
from .loader import SKILL_FILE, SkillDef, discover_skills, parse_skill_md

__all__ = ["SKILL_FILE", "SkillDef", "SkillState", "discover_skills", "parse_skill_md"]
