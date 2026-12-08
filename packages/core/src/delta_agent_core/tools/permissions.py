"""权限三档（plan / default / yolo）与确认挂起-恢复协议（T03）。

三档语义（对齐 TS PermissionState + 设计文档 N3「yolo 双重开启」）：
- plan：只读，一切 write/exec 能力工具直接拒绝；
- default：read 能力放行；confirm 档工具需确认（会话记忆 / 白名单可跳过）；
  yolo_only 工具拒绝；
- yolo：**双重开启**（``mode == "yolo"`` 且 ``yolo_armed``）才生效，未武装时
  降级为 default 行为；武装后放行 confirm 工具，但白名单外的 run_command
  命令仍需确认。
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import Field

from delta_agent_shared.types import CamelModel, ConfirmRequest, ToolCall

from .base import AgentTool, ConfirmResponder, ConfirmResult, ToolContext
from .sandbox import command_allowlist

Capability = Literal["read", "write", "exec"]
PermissionMode = Literal["plan", "default", "yolo"]

#: 工具 → 能力档映射；未登记工具一律按最严格的 exec 处理（对齐 TS TOOL_CAPABILITY）
TOOL_CAPABILITY: dict[str, Capability] = {
    "read_file": "read",
    "list_dir": "read",
    "glob_search": "read",
    "grep_search": "read",
    "web_fetch": "read",
    "todo_write": "read",
    "ask_user": "read",
    "write_file": "write",
    "edit_file": "write",
    "run_command": "exec",
    "run_tests": "exec",
    # T08 批次新增 4 工具：纯内存/库内操作，按 read 档（不触发 plan 模式拒绝）
    "load_skill": "read",
    "unload_skill": "read",
    "save_memory": "read",
    "recall_memory": "read",
    # T10 批次：task_output 只读查询后台输出；dispatch_task/task_status 是
    # Router 会话（固定 plan 档）的仅有的两个工具，必须按 read 档才可用
    "task_output": "read",
    "dispatch_task": "read",
    "task_status": "read",
    # T11 批次：task 工具本身只做委派入口校验（实际执行隔离在
    # SubagentRunner：RestrictedRegistry 只读白名单 + plan 网关双保险）
    "task": "read",
}


class PermissionPolicy(CamelModel):
    """权限策略（会话装配层注入；allowlist 为跨会话持久白名单）。"""

    mode: PermissionMode = "default"
    allowlist: set[str] = Field(default_factory=set)
    #: yolo 双重开启标志：mode=yolo 且 armed 才真正进入 yolo 行为
    yolo_armed: bool = False


class Decision(CamelModel):
    """check() 决策结果（对齐 TS PermissionCheck 联合类型）。"""

    action: Literal["allow", "confirm", "deny"]
    reason: str | None = None


class PermissionGateway:
    """权限网关：check() 同步决策 + request_confirm() 挂起-恢复确认协议。"""

    def __init__(
        self,
        policy: PermissionPolicy | None = None,
        confirm: ConfirmResponder | None = None,
    ) -> None:
        self.policy = policy or PermissionPolicy()
        self._confirm = confirm
        # 会话级「本会话不再询问」记忆（运行时可变状态，不入 policy）
        self._session_allowed: set[str] = set()

    def allow_session(self, tool: str) -> None:
        """「本会话不再询问」：记入会话白名单。"""
        self._session_allowed.add(tool)

    def check(self, tool: AgentTool, args: dict[str, Any], ctx: ToolContext) -> Decision:
        """同步权限决策（ctx 保留在签名中对齐交接文档，当前决策不依赖它）。"""
        capability = TOOL_CAPABILITY.get(tool.name, "exec")
        mode = self.policy.mode

        if mode == "plan":
            if capability == "read":
                return Decision(action="allow")
            return Decision(action="deny", reason=f"plan 模式为只读，已拒绝工具 {tool.name}")

        if mode == "yolo" and self.policy.yolo_armed:
            if tool.name == "run_command" and not command_allowlist(str(args.get("command", ""))):
                return Decision(
                    action="confirm",
                    reason="yolo 模式下白名单外命令仍需确认",
                )
            return Decision(action="allow")

        # default（含未武装的 yolo 降级）。
        # 注意判定顺序：yolo_only 拒绝**先于**白名单豁免——持久白名单只应
        # 豁免 confirm 档，不能旁路 yolo 双重开启设计（T03 评审 Blocker 3）。
        if tool.danger == "yolo_only":
            return Decision(action="deny", reason=f"工具 {tool.name} 需 yolo 双重开启后使用")
        if tool.name in self._session_allowed or tool.name in self.policy.allowlist:
            return Decision(action="allow")
        if tool.danger == "confirm":
            return Decision(action="confirm", reason=f"工具 {tool.name} 属高危操作，需要确认")
        return Decision(action="allow")

    async def request_confirm(self, call: ToolCall, reason: str | None = None) -> ConfirmResult:
        """发起确认：构造 ConfirmRequest 后挂起，等待 CLI/Web 决策恢复。

        ``reason`` 透传 check() 产出的具体确认原因（如「yolo 模式下白名单外
        命令仍需确认」）；缺省用通用文案。未接入确认通道时 fail-safe 自动拒绝。
        """
        if self._confirm is None:
            return ConfirmResult(approved=False, reason="当前运行环境未接入确认通道，已自动拒绝")
        try:
            args = json.loads(call.arguments) if call.arguments else {}
            if not isinstance(args, dict):
                args = {}
        except json.JSONDecodeError:
            args = {}
        request = ConfirmRequest(
            id=call.id,
            tool=call.name,
            args=args,
            reason=reason or f"工具 {call.name} 属高危操作，需要确认",
        )
        return await self._confirm(request)
