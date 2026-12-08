"""ToolRegistry：登记 + 并行执行（T03 骨架，T06 并行完备 + MCP attach 落地）。

并发策略（对齐 TS registry.ts / P0-09）：
- 全部调用经 ``asyncio.TaskGroup`` 并行执行，结果按输入顺序返回；
- ``write_file`` / ``edit_file`` 按 per-file ``asyncio.Lock`` 互斥（同一文件的
  两次写串行，不同文件并行）；
- ``run_command`` 经全局 ``asyncio.Semaphore(2)`` 限流；
- 工具抛出的任何异常封装为 ``ToolResult(ok=False)``（自愈约定，供 T04 引擎
  回喂 Observation），绝不向上传播中断主循环。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from delta_agent_shared.errors import DeltaError
from delta_agent_shared.types import ConfirmRequest, ToolCall, ToolResult, ToolSpec

from .base import AgentTool, ToolContext
from .permissions import TOOL_CAPABILITY, PermissionGateway, PermissionPolicy

if TYPE_CHECKING:
    from ..mcp.config import McpServerConfig
    from ..mcp.manager import McpManager

#: run_command 全局并发上限（P0-09 机制，技术方案 §4.2）
CMD_CONCURRENCY = 2

_WRITE_MUTEX_TOOLS = frozenset({"write_file", "edit_file"})

logger = logging.getLogger("delta_agent_core.tools")


class ToolRegistry:
    """工具注册表 + 统一执行入口（内置与后续 MCP 桥接共用）。"""

    def __init__(self, gateway: PermissionGateway | None = None) -> None:
        self._tools: dict[str, AgentTool] = {}
        self._file_locks: dict[str, asyncio.Lock] = {}
        self._cmd_sem = asyncio.Semaphore(CMD_CONCURRENCY)
        self.gateway = gateway

    def register_builtins(self) -> None:
        """注册全部 MVP 内置工具（11 个）。"""
        from .builtin import register_builtins as _register_builtins

        _register_builtins(self)

    async def attach_mcp(self, manager: McpManager, server_id: str, cfg: McpServerConfig) -> bool:
        """连接 MCP 服务器并把其工具以 ``mcp__<server>__<tool>`` 桥接登记。

        单服务器连接/注册失败不中断（返回 False 并记日志），其余服务器照常。
        """
        try:
            await manager.connect(server_id, cfg)
            registered = await manager.register_into(server_id, self)
            logger.info("mcp server %s attached: %d tools", server_id, registered)
            return True
        except Exception as exc:  # noqa: BLE001 — 单服务器故障不阻塞其余 attach
            logger.warning("mcp server %s attach failed: %s", server_id, exc)
            return False

    def register(self, tool: AgentTool) -> None:
        if tool.name in self._tools:
            raise DeltaError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self) -> list[ToolSpec]:
        """工具声明清单（供 Provider tools 参数序列化，schema 需可 JSON 序列化）。"""
        return [
            ToolSpec(name=t.name, description=t.description, parameters=t.schema)
            for t in self._tools.values()
        ]

    async def execute_all(self, calls: list[ToolCall], ctx: ToolContext) -> list[ToolResult]:
        """并行执行一批调用，结果按输入顺序返回（TaskGroup 语义）。"""
        results: list[ToolResult | None] = [None] * len(calls)

        async def run_one(index: int, call: ToolCall) -> None:
            results[index] = await self._execute_one(call, ctx)

        async with asyncio.TaskGroup() as tg:
            for index, call in enumerate(calls):
                tg.create_task(run_one(index, call))
        out: list[ToolResult] = []
        for r in results:
            # _execute_one 全量捕获，运行期不会为 None（防御性收口）
            if r is None:  # pragma: no cover
                raise DeltaError("registry internal error: missing result")
            out.append(r)
        return out

    async def _execute_one(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        try:
            return await self._execute_one_inner(call, ctx)
        except Exception as exc:  # noqa: BLE001 — 自愈约定：异常封装为 ok=False
            error_code = exc.code if isinstance(exc, DeltaError) else str(exc)
            return ToolResult(
                call_id=call.id,
                ok=False,
                output=f"tool {call.name} crashed: {exc}",
                error=error_code,
            )

    async def _execute_one_inner(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult(
                call_id=call.id,
                ok=False,
                output=f"unknown tool: {call.name}. Available: {', '.join(self.names())}",
                error="unknown_tool",
            )

        args = self._parse_args(call)
        if args is None:
            return ToolResult(
                call_id=call.id,
                ok=False,
                output=f"invalid arguments for {call.name}: arguments is not valid JSON object",
                error="invalid_args",
            )
        missing = [k for k in tool.schema.get("required", []) if k not in args]
        if missing:
            return ToolResult(
                call_id=call.id,
                ok=False,
                output=f"invalid arguments for {call.name}: missing required: {', '.join(missing)}",
                error="invalid_args",
            )

        # F-27 PreToolUse 钩子：在权限判定**之前**（可阻断，exit 2 → stderr 作为拒绝原因回传）
        hooks = ctx.hooks
        if hooks is not None and hooks.has("PreToolUse", call.name):
            verdict = await hooks.pre_tool_use(
                call.name,
                args,
                session_id=ctx.session_id,
                project_id=ctx.project_id,
            )
            if verdict.blocked:
                suffix = f"：{verdict.reason}" if verdict.reason else ""
                return ToolResult(
                    call_id=call.id,
                    ok=False,
                    output=(
                        f"PreToolUse 钩子拦截了该操作{suffix}。"
                        "请调整方案（如修改目标路径/命令）或跳过。"
                    ),
                    error="hook_blocked",
                )

        # 权限判定 + 确认流（挂起-恢复）
        confirm_reason: str | None = None
        if self.gateway is not None:
            decision = self.gateway.check(tool, args, ctx)
            if decision.action == "deny":
                return ToolResult(
                    call_id=call.id,
                    ok=False,
                    output=decision.reason or "permission denied",
                    error="permission_denied",
                )
            needs_confirm = decision.action == "confirm"
            confirm_reason = decision.reason
        else:
            # 未注入网关时保持历史行为：confirm / yolo_only 档工具每次确认
            # （yolo_only 无档位降级逻辑，MCP 外部工具接入 T06 前的兜底防线）
            needs_confirm = tool.danger in ("confirm", "yolo_only")
        if needs_confirm:
            if self.gateway is not None:
                gate_decision = await self.gateway.request_confirm(call, reason=confirm_reason)
            else:
                gate_decision = await ctx.confirm(
                    ConfirmRequest(
                        id=call.id,
                        tool=call.name,
                        args=args,
                        reason=confirm_reason or f"工具 {call.name} 属高危操作，需要确认",
                    )
                )
            if not gate_decision.approved:
                suffix = f"：{gate_decision.reason}" if gate_decision.reason else ""
                return ToolResult(
                    call_id=call.id,
                    ok=False,
                    output=f"用户拒绝了该操作{suffix}。请调整方案或询问用户。",
                    error="rejected_by_user",
                )
            if gate_decision.args is not None:
                args = gate_decision.args
                # 确认编辑后的参数复验 required（防止编辑误删字段被工具兜底值覆盖）
                edited_missing = [k for k in tool.schema.get("required", []) if k not in args]
                if edited_missing:
                    return ToolResult(
                        call_id=call.id,
                        ok=False,
                        output=(
                            f"invalid arguments for {call.name} after confirm edit: "
                            f"missing required: {', '.join(edited_missing)}"
                        ),
                        error="invalid_args",
                    )

        result = await self._dispatch(call.name, tool, args, ctx)
        result.call_id = call.id
        self._fire_post_tool_use(call.name, args, result, ctx)
        return result

    def _fire_post_tool_use(
        self, name: str, args: dict[str, Any], result: ToolResult, ctx: ToolContext
    ) -> None:
        """F-27 PostToolUse 钩子：旁路记录，不阻塞、不改变结果（fire-and-forget）。"""
        hooks = ctx.hooks
        if hooks is None or not hooks.has("PostToolUse", name):
            return
        session_id = ctx.session_id
        project_id = ctx.project_id

        async def _dispatch_hook() -> None:
            try:
                await hooks.post_tool_use(
                    name,
                    args,
                    {"ok": result.ok, "output": result.output, "error": result.error},
                    session_id=session_id,
                    project_id=project_id,
                )
            except Exception:  # noqa: BLE001 — 旁路钩子绝不影响主流程
                pass

        asyncio.ensure_future(_dispatch_hook())

    async def _dispatch(
        self, name: str, tool: AgentTool, args: dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        if name == "run_command":
            async with self._cmd_sem:
                return await tool.execute(args, ctx)
        if name in _WRITE_MUTEX_TOOLS:
            key = str(args.get("path", ""))
            # 锁表随不同 path 增长，会话生命周期内不回收（量级 = 用户写过的
            # 不同文件数，微泄漏可忽略；跨会话不共享，进程退出即释放）
            lock = self._file_locks.setdefault(key, asyncio.Lock())
            async with lock:
                return await tool.execute(args, ctx)
        return await tool.execute(args, ctx)

    @staticmethod
    def _parse_args(call: ToolCall) -> dict[str, Any] | None:
        raw = (call.arguments or "").strip()
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None


class RestrictedRegistry(ToolRegistry):
    """白名单收窄注册表（T11，P1-10 子代理工具隔离）。

    只保留父注册表中白名单命中的工具（**只减不增**——父表未登记的名字一律
    剔除）。``read_only=True``（缺省，基础子代理）额外剔除非 read 能力工具，
    并配 plan 只读网关构成「工具隔离 + 权限档」双保险；团队成员委派传
    ``read_only=False``（成员按包内 tools 白名单可含写工具，确认通道继承
    父会话），白名单仍只与父注册表求交。
    """

    def __init__(
        self,
        parent: ToolRegistry,
        allowed: Iterable[str],
        *,
        read_only: bool = True,
        gateway: PermissionGateway | None = None,
    ) -> None:
        super().__init__(gateway=gateway or PermissionGateway(PermissionPolicy(mode="plan")))
        self._parent = parent
        for name in dict.fromkeys(allowed):
            if read_only and TOOL_CAPABILITY.get(name, "exec") != "read":
                continue
            tool = parent.get(name)
            if tool is not None:
                self._tools[name] = tool

    def register(self, tool: AgentTool) -> None:
        raise DeltaError(
            "RestrictedRegistry 不允许新增工具（白名单只减不增）",
            code="restricted_registry",
        )

    async def attach_mcp(self, manager: McpManager, server_id: str, cfg: McpServerConfig) -> bool:
        raise DeltaError(
            "RestrictedRegistry 不允许挂载 MCP（白名单只减不增）",
            code="restricted_registry",
        )
