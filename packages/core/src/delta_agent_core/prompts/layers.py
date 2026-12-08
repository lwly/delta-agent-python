"""SystemPrompt 七层定义（L1–L7，对齐 TS src/prompt/）。

本模块的「层」指的是 SystemPrompt 的有序构成段（Identity/Environment/Project/
Tools/Skills/Memory/Session），不是 EngineMode 模式段（见 ``engine/mode_prompt.py``,
模式段由 Assembler 追加在七层之后）。M1：Skills/Memory 为占位段；
``static=True`` 的层参与 Assembler 的 hash 缓存（内容稳定可复用）。
"""

from __future__ import annotations

from typing import Literal

from delta_agent_shared import EngineMode, ToolSpec
from delta_agent_shared.types import CamelModel

from ..tools.base import TodoItem

LayerId = Literal[
    "identity", "environment", "project", "tools", "skills", "memory", "session"
]

LAYER_ORDER: tuple[LayerId, ...] = (
    "identity",
    "environment",
    "project",
    "tools",
    "skills",
    "memory",
    "session",
)

LAYER_HEADERS: dict[LayerId, str] = {
    "identity": "L1 Identity",
    "environment": "L2 Environment",
    "project": "L3 Project",
    "tools": "L4 Tools",
    "skills": "L5 Skills",
    "memory": "L6 Memory",
    "session": "L7 Session",
}


class PromptContext(CamelModel):
    """一次 assemble 的输入快照（由引擎每轮构建）。"""

    mode: EngineMode = "react"
    cwd: str = "."
    platform: str = ""
    today: str = ""
    project_root: str = "."
    #: 项目级 agent.md 内容（调用方读取后注入；core 不感知文件 IO 时机）
    project_md: str = ""
    tool_specs: list[ToolSpec] = []
    session_digest: str = ""
    todos: list[TodoItem] = []
    #: L5 Skills：可用清单（第一阶段）与已加载全文（第二阶段），T08 P1-03
    skill_listings: list[str] = []
    loaded_skills: list[str] = []
    #: L6 Memory：召回注入条目，T08 P1-02
    memory_entries: list[str] = []


class PromptSection(CamelModel):
    """单层构建产物。``static=True`` 表示内容稳定、可入 hash 缓存。"""

    layer: LayerId
    text: str
    static: bool = False


class PromptLayer:
    """层抽象：子类声明所属层 id 并实现 build。"""

    layer: LayerId

    def build(self, ctx: PromptContext) -> PromptSection:
        raise NotImplementedError


class IdentityLayer(PromptLayer):
    """L1 身份层：locked，OverrideResolver 拒绝任何覆盖尝试。"""

    layer = "identity"

    def build(self, ctx: PromptContext) -> PromptSection:
        return PromptSection(
            layer="identity",
            text=(
                "你是 delta-agent，一个运行在终端的 AI 编码助手（Python 版）。"
                "严格遵守工具调用与权限确认协议，不臆造工具结果。"
            ),
            static=True,
        )


class EnvironmentLayer(PromptLayer):
    """L2 环境层：cwd/平台/日期（会话内可能变化，不缓存）。"""

    layer = "environment"

    def build(self, ctx: PromptContext) -> PromptSection:
        return PromptSection(
            layer="environment",
            text=(
                f"工作目录：{ctx.cwd}\n"
                f"平台：{ctx.platform or 'unknown'}\n"
                f"日期：{ctx.today or 'unknown'}"
            ),
        )


class ProjectLayer(PromptLayer):
    """L3 项目层：项目级 agent.md 内容（三级覆盖的主要对象）。"""

    layer = "project"

    def build(self, ctx: PromptContext) -> PromptSection:
        text = ctx.project_md.strip() or f"（项目根目录：{ctx.project_root}，无项目说明文件）"
        return PromptSection(layer="project", text=text)


class ToolsLayer(PromptLayer):
    """L4 工具层：可用工具清单（会话内稳定，缓存）。"""

    layer = "tools"

    def build(self, ctx: PromptContext) -> PromptSection:
        if not ctx.tool_specs:
            return PromptSection(layer="tools", text="（无可用工具）", static=True)
        lines = [f"- {t.name}: {t.description}" for t in ctx.tool_specs]
        return PromptSection(layer="tools", text="可用工具：\n" + "\n".join(lines), static=True)


class SkillsLayer(PromptLayer):
    """L5 Skills 层（T08 P1-03）：两阶段按需加载——第一阶段只列清单，
    第二阶段注入 ``load_skill`` 已加载的全文；无 Skill 时保持占位文案。"""

    layer = "skills"

    def build(self, ctx: PromptContext) -> PromptSection:
        parts: list[str] = []
        if ctx.skill_listings:
            parts.append(
                "可用 Skills（按需经 load_skill 工具加载全文）：\n"
                + "\n".join(f"- {item}" for item in ctx.skill_listings)
            )
        if ctx.loaded_skills:
            parts.append(
                "已加载 Skills（经 unload_skill 卸载）：\n" + "\n\n".join(ctx.loaded_skills)
            )
        if not parts:
            return PromptSection(
                layer="skills", text="（未发现可用 Skills，功能属 T08 批次）", static=True
            )
        return PromptSection(layer="skills", text="\n\n".join(parts))


class MemoryLayer(PromptLayer):
    """L6 Memory 层（T08 P1-02）：召回注入（top-N）；无注入时保持占位文案。"""

    layer = "memory"

    def build(self, ctx: PromptContext) -> PromptSection:
        if not ctx.memory_entries:
            return PromptSection(layer="memory", text="（无相关长期记忆）", static=True)
        text = "相关长期记忆（recall_memory 可检索更多）：\n" + "\n".join(
            f"- {entry}" for entry in ctx.memory_entries
        )
        return PromptSection(layer="memory", text=text)


class SessionLayer(PromptLayer):
    """L7 会话层：滚动摘要/待办（每轮变化，不缓存）。"""

    layer = "session"

    def build(self, ctx: PromptContext) -> PromptSection:
        parts: list[str] = []
        if ctx.session_digest:
            parts.append(f"会话进展摘要：{ctx.session_digest}")
        if ctx.todos:
            todo_lines = [f"- [{t.status}] {t.content}" for t in ctx.todos]
            parts.append("当前待办：\n" + "\n".join(todo_lines))
        text = "\n".join(parts) if parts else "（会话刚开始，无摘要与待办）"
        return PromptSection(layer="session", text=text)


def default_layers() -> list[PromptLayer]:
    """按 L1–L7 固定顺序返回七层实例（顺序稳定，测试断言依据）。"""
    return [
        IdentityLayer(),
        EnvironmentLayer(),
        ProjectLayer(),
        ToolsLayer(),
        SkillsLayer(),
        MemoryLayer(),
        SessionLayer(),
    ]
