"""AgentTool 抽象、ToolContext 与工具层公共助手（T03）。

Danger 三档：``safe``（直接执行）/ ``confirm``（需确认）/ ``yolo_only``
（仅 yolo 双重开启后可用，default/plan 下拒绝）。
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import ConfigDict, Field

from delta_agent_shared.errors import DeltaError
from delta_agent_shared.types import CamelModel, ConfirmRequest, ToolResult

from ..changes.store import FileChangeStore
from ..experts.parser import AgentMember, ExpertPackage
from ..hooks.manager import HookManager
from ..memory.store import MemoryStore
from ..skills.layered import SkillState

ToolDanger = Literal["safe", "confirm", "yolo_only"]


class ConfirmResult(CamelModel):
    """确认流的「恢复」载荷（挂起-恢复协议，CLI/Web 共用）。

    ``approved=False`` 为拒绝；``args`` 有值时表示用户编辑了参数后批准（edit）。
    """

    approved: bool
    reason: str | None = None
    args: dict[str, Any] | None = None


ConfirmResponder = Callable[[ConfirmRequest], Awaitable[ConfirmResult]]
"""确认通道：收到 ConfirmRequest 后挂起，等待 CLI/Web 用户决策后恢复。"""

AskUserResponder = Callable[[str, list[str] | None], Awaitable[str]]
"""ask_user 通道：提问 → 阻塞等待用户回答。"""


@runtime_checkable
class SubagentRunner(Protocol):
    """task 工具的子代理运行器（SubagentRunner 满足该协议，T11 P1-10）。

    用 Protocol 而非直接 import engine.subagent：tools.base 被引擎层模块级引用，
    直接 import 会构成 engine→tools→engine 循环。鸭子类型保证注入可用。
    """

    async def run(
        self,
        prompt: str,
        *,
        parent: ToolContext,
        member: AgentMember | None = None,
    ) -> Any: ...


@runtime_checkable
class BackgroundTaskChannel(Protocol):
    """后台命令通道的结构化视图（BackgroundTaskManager 满足该协议）。

    用 Protocol 而非直接 import session.background：tools.base 被引擎层
    （engine.react）模块级引用，直接 import 会构成 session→tools→engine→tools
    循环。鸭子类型保证 BackgroundTaskManager 结构满足即注入可用。
    """

    async def spawn(
        self, *, session_id: str, command: str, cwd: str, description: str = ""
    ) -> Any: ...

    def get(self, task_id: str) -> Any | None: ...

    def list_for_session(self, session_id: str) -> list[Any]: ...

    async def kill(self, task_id: str) -> bool: ...

    async def kill_all(self) -> int: ...


@runtime_checkable
class SandboxChannel(Protocol):
    """沙箱执行通道的结构化视图（SandboxRuntime 及各裸执行器满足该协议）。

    用 Protocol 而非直接 import sandbox.runtime：tools.base 被 sandbox 层
    （executor 懒导入 run_shell）单向引用，反向模块级 import 会构成循环。
    鸭子类型保证 SandboxRuntime 结构满足即注入可用（T12）。
    """

    async def run(self, command: str, opts: Any) -> Any: ...

    def badge(self) -> Any: ...


class TodoItem(CamelModel):
    """todo_write 共享待办项。"""

    content: str
    status: Literal["pending", "in_progress", "done"] = "pending"


async def _default_confirm(request: ConfirmRequest) -> ConfirmResult:
    """未接入确认通道时的兜底：fail-safe 自动拒绝。"""
    return ConfirmResult(approved=False, reason="当前运行环境未接入确认通道，已自动拒绝")


async def _default_ask_user(question: str, options: list[str] | None) -> str:
    raise DeltaError("当前运行环境未接入 ask_user 通道")


class ToolContext(CamelModel):
    """工具执行上下文（对齐 TS ToolContext 的 M1 子集）。

    ``abort`` 为取消传播信号（对齐 TS AbortSignal：Event.set() 即取消）；
    ``confirm`` / ``ask_user`` 为交互通道，缺省 fail-safe（拒绝 / 报错）。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    project_id: str
    abort: asyncio.Event = Field(default_factory=asyncio.Event)
    project_root: str = "."
    confirm: ConfirmResponder = _default_confirm
    ask_user: AskUserResponder = _default_ask_user
    """todo_write 的共享待办列表（会话级可变状态）"""
    todos: list[TodoItem] = Field(default_factory=list)
    #: 记忆存储（T08 P1-02；save_memory/recall_memory 消费，None = 未接入）
    memory: MemoryStore | None = None
    #: Skills 会话状态（T08 P1-03；load_skill/unload_skill 消费，None = 未接入）
    skills: SkillState | None = None
    #: 文件变更存储（T09 P1-09；write_file/edit_file 写前快照消费，None = 未接入直通）
    changes: FileChangeStore | None = None
    #: 后台命令通道（T10 P1-15 F-54；run_command 后台模式/task_output 消费，None = 回落进程单例）
    background: BackgroundTaskChannel | None = None
    #: 子代理运行器（T11 P1-10；task 工具消费，None = 未注入 → task 降级失败）
    subagent: SubagentRunner | None = None
    #: 子代理嵌套深度（0 = 主会话；MAX_SUBAGENT_DEPTH=1 → 子代理不可再派生）
    subagent_depth: int = 0
    #: 本轮已发起的团队成员委派次数（task 工具单轮委派 ≤8 计数）
    team_delegations: int = 0
    #: Hook 系统（T12 F-27；registry PreToolUse/PostToolUse 消费，None = 未接入）
    hooks: HookManager | None = None
    #: 沙箱执行通道（T12 F-30；run_command 消费，None = 历史直跑行为）
    sandbox: SandboxChannel | None = None
    #: 当前会话绑定的专家系统提示词（T11 P1-17；Expert 层注入，None = 未绑定）
    expert: str | None = None
    #: 团队专家包（T11 P1-17；task 工具按成员委派消费。子代理 ctx **不传成员**
    #: ——该字段不复制进子 ToolContext，构成深度上限的结构性防线）
    expert_team: ExpertPackage | None = None
    default_timeout_ms: int | None = None


class AgentTool(ABC):
    """工具抽象基类：所有内置/MCP 工具统一实现 execute。"""

    name: str
    description: str
    #: JSON Schema（object 形态），供 Provider tools 参数序列化
    schema: dict[str, Any]
    danger: ToolDanger = "safe"

    @abstractmethod
    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """执行工具。失败以 ``ToolResult(ok=False)`` 返回，不抛异常中断主循环。"""


def ok(output: str, *, meta: dict[str, Any] | None = None) -> ToolResult:
    """成功结果（call_id 由 registry 回填；meta 为结构化旁路载荷，如 bg_* 句柄）。"""
    return ToolResult(call_id="", ok=True, output=output, meta=meta)


def fail(output: str, error: str | None = None) -> ToolResult:
    """失败结果：error 缺省取 output 全文（对齐 TS fail 行为）。"""
    return ToolResult(call_id="", ok=False, output=output, error=error or output)
