"""三级覆盖解析（T04，P0-13）。

本模块的「覆盖」指的是提示词段文本的三级替换：内置默认 < 项目级
``.delta-py/``（如 agent.md）< 会话级。Identity 层 locked：任何来自
项目级/会话级的覆盖尝试直接拒绝（内置默认文案本身不算覆盖）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from delta_agent_shared import DeltaError

from .layers import LAYER_ORDER


@dataclass
class OverrideSet:
    """合并后的覆盖集：layer_id → 覆盖文本；空 dict 表示全部用内置默认。"""

    texts: dict[str, str] = field(default_factory=dict)


class OverrideResolver:
    """三级覆盖合并器。"""

    def resolve(
        self,
        builtin: dict[str, str] | None = None,
        project: dict[str, str] | None = None,
        session: dict[str, str] | None = None,
    ) -> OverrideSet:
        """按 内置 < 项目 < 会话 顺序合并；Identity 层被项目/会话覆盖时抛错。"""
        for src, level in ((project, "项目级"), (session, "会话级")):
            if src and "identity" in src:
                raise DeltaError(
                    f"identity 层为 locked，拒绝{level}覆盖尝试",
                    code="identity_locked",
                )
        merged: dict[str, str] = {}
        for src in (builtin, project, session):
            if src:
                for key, value in src.items():
                    if key not in LAYER_ORDER:
                        raise DeltaError(
                            f"未知提示词层: {key}（合法层: {', '.join(LAYER_ORDER)}）",
                            code="unknown_layer",
                        )
                    merged[key] = value
        return OverrideSet(texts=merged)


def load_project_overrides(project_root: str | Path) -> dict[str, str]:
    """读取项目级覆盖：``<root>/.delta-py/agent.md`` → project 层文本。

    文件缺失或为空时返回空 dict（不覆盖内置默认）。其余文件的加载属 T05/T08。
    """
    path = Path(project_root) / ".delta-py" / "agent.md"
    if not path.is_file():
        return {}
    content = path.read_text("utf-8").strip()
    return {"project": content} if content else {}
