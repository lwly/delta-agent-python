"""expert 包解析与三层发现（T11，P1-17 F-39）。

``__init__`` 只导出 parser 项：tools.base 模块级引用 ``experts.parser``，而
``store`` 依赖 tools.registry，一并导出会构成 tools.base → experts → tools.registry
→ tools.base 循环。ExpertStore/restrict_registry 请从 ``.store`` 导入。
"""

from .parser import (
    AGENTS_DIR,
    EXPERT_MANIFEST,
    MAX_MEMBERS,
    MAX_SKILLS,
    AgentMember,
    ExpertPackage,
    parse_expert_package,
)

__all__ = [
    "AGENTS_DIR",
    "EXPERT_MANIFEST",
    "MAX_MEMBERS",
    "MAX_SKILLS",
    "AgentMember",
    "ExpertPackage",
    "parse_expert_package",
]
