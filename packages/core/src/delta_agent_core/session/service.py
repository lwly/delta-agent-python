"""SessionService：会话编排（open_session / send / resume，T05）。

本模块的「会话服务」指的是把 SessionStore（持久化）、EngineHub（分派）、
Provider（LLM）与权限/预算装配成一个可对话会话的编排层，不是存储 CRUD
（``store.py``）也不是 Web 侧扇出（SessionHub 见 ``server/hub.py``，本服务
内置持有并在 send 时 register/publish/finish）。

契约（core↔host 共享接口）：

- ``open_session(project_id, session_id=None)``：取已有会话或新建会话行；
- ``send(session_id, input)``：user 消息落库 → 从库加载历史（resume 语义 =
  历史恢复进上下文）→ EngineHub.dispatch → 事件流透传并把 assistant/tool
  消息、usage 增量落库；
- ``resume(session_id)``：校验会话存活并返回句柄（历史在 send 时自动恢复）。

预算生命周期 = 会话级（N13 拍板）：BudgetManager 由本服务按会话新建并注入
引擎，跨 run 累加，会话结束随会话丢弃。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from delta_agent_shared import (
    AgentEvent,
    DeltaError,
    EngineMode,
    Message,
    RunContext,
    ToolCall,
    UsageSummary,
)

from ..changes.git_policy import GitCommitPolicy, evaluate_commit_policy
from ..changes.store import FileChangeStore
from ..context.budget import BudgetManager, UsageDelta
from ..context.compressor import ContextCompressor
from ..engine.base import RunInput
from ..engine.hub import EngineHub
from ..engine.react import ReactEngine
from ..engine.subagent import SubagentRunner
from ..experts.store import ExpertStore
from ..git.run import GitOutcome, current_branch, suggest_branch_name
from ..git.worktree import WorktreeManager, worktree_path_for
from ..hooks.manager import HookManager
from ..llm.provider import LLMProvider
from ..llm.router import ModelRouter, RoutedSummarizer
from ..logging.logger import RunLog
from ..mcp.config import McpServerConfig, load_mcp_config
from ..mcp.manager import McpManager
from ..memory.store import MemoryStore
from ..prompts.assembler import PromptAssembler
from ..prompts.overrides import OverrideResolver, load_project_overrides
from ..providers.resolver import resolve_provider
from ..sandbox.config import load_sandbox_config
from ..sandbox.runtime import (
    SandboxConfirmDegrade,
    SandboxRuntime,
    SandboxRuntimeDeps,
    create_sandbox_runtime,
)
from ..server.hub import SessionHub
from ..skills.layered import SkillState
from ..tools.base import AskUserResponder, ConfirmResponder, ToolContext
from ..tools.permissions import PermissionGateway, PermissionPolicy
from ..tools.registry import ToolRegistry
from .background import BackgroundTaskManager, get_background_manager
from .store import SessionRow, SessionStore
from .tasks import PlanTaskStore

if TYPE_CHECKING:
    from ..experts.parser import ExpertPackage

_ENGINE_NOT_FOUND = "session_not_found"
_SESSION_RUNNING = "session_running"

logger = logging.getLogger("delta_agent_core.session")

_ENGINE_MODES: tuple[str, ...] = ("react", "plan_execute", "multi_agent")


def as_engine_mode(mode: str) -> EngineMode:
    """DB 里的 mode 字符串 → EngineMode（未知值回退 react）。"""
    return cast(EngineMode, mode if mode in _ENGINE_MODES else "react")


class SessionHandle:
    """一次 open_session/resume 的会话句柄（进程内对象，不落库）。"""

    def __init__(self, row: SessionRow) -> None:
        self.session_id = row.id
        self.project_id = row.project_id
        self.mode: EngineMode = as_engine_mode(row.mode)
        self.model = row.model


class SessionService:
    """会话编排层（CLI/host 共用；host 侧属 T07/T08）。"""

    def __init__(
        self,
        store: SessionStore,
        provider: LLMProvider,
        *,
        project_root: str = ".",
        policy: PermissionPolicy | None = None,
        confirm: ConfirmResponder | None = None,
        ask_user: AskUserResponder | None = None,
        registry: ToolRegistry | None = None,
        mcp_manager: McpManager | None = None,
        model: str = "",
        mode: str = "react",
        max_turns: int = 50,
        token_budget: int = 200_000,
        cost_budget: float = 5.0,
        expert: str | None = None,
        interactive: bool = False,
    ) -> None:
        self.store = store
        self.provider = provider
        self._project_root = project_root
        self._policy = policy or PermissionPolicy()
        self._confirm = confirm
        self._ask_user = ask_user
        self._registry = registry
        self._mcp_manager = mcp_manager
        self._model = model
        self._session_mode = as_engine_mode(mode)
        self._max_turns = max_turns
        self._token_budget = token_budget
        self._cost_budget = cost_budget
        #: 新会话绑定的专家包名（T11 P1-17；None = 不绑定，切换专家=新建会话）
        self._expert_name = expert
        #: 交互式入口（T12：TUI/Web true、headless false → 沙箱降级 ask ≡ deny）
        self._interactive = interactive
        self._hubs: dict[str, EngineHub] = {}
        #: 会话级子代理运行器（T11 P1-10；task 工具经 ToolContext.subagent 消费）
        self._subagents: dict[str, SubagentRunner] = {}
        #: 三层记忆存储（memories 表，与 sessions 同库同连接；T08 P1-02）
        self._memory: MemoryStore | None = None
        #: 文件变更存储（file_changes 表，T09 P1-09；write/edit 工具写前快照）
        self.changes = FileChangeStore(store.conn)
        #: 分支/worktree 操作（T09 P1-20；全 subprocess 结构化结果）
        self.worktree = WorktreeManager()
        #: 运行中会话注册表 + 事件扇出（host 侧经 service.hub.fanout 消费）
        self.hub = SessionHub()
        #: 后台命令管理器（T10 P1-15；进程级单例，hub/host 共用）
        self.background: BackgroundTaskManager = get_background_manager()
        #: 运行中 send 的 abort 信号表（会话删除级联取消传播用，T10 P1-14）
        self._aborts: dict[str, asyncio.Event] = {}
        #: 最近一次 send 是否触达预算硬停（供 CLI 决定退出码）
        self.budget_exhausted = False
        #: F-27 Hook 系统（T12）：两级 hooks.json 加载，失败降级为无钩子（永不影响主流程）
        self.hooks: HookManager | None = None
        try:
            self.hooks = HookManager.load(project_root)
        except Exception as exc:  # noqa: BLE001 — hook 配置损坏不阻塞会话启动
            logger.warning("hooks 配置加载失败，本次会话无钩子: %s", exc)
        #: F-30 沙箱 runtime（T12）：按会话缓存；执行器构造期固化 project_root，
        #: worktree 切换后以新工作根重建实例（D8，T09 留尾联动）
        self._sandboxes: dict[str, SandboxRuntime] = {}
        #: F-32 模型路由（T14 P1-13）：aux kind 解析；主 Provider/主模型做回退底座
        self.router = ModelRouter(main_provider=provider, main_model=self._model)
        #: F-41 全链路日志（T15 P1-24）：入口层注入（serve/headless 各自装配）；None = 不埋点
        self.run_log: RunLog | None = None

    @classmethod
    async def create(
        cls,
        db_path: Path | None = None,
        *,
        provider_id: str | None = None,
        provider: LLMProvider | None = None,
        **kwargs: Any,
    ) -> SessionService:
        """异步工厂：打开会话库 + 解析 Provider（显式实例优先，否则按环境/配置链）。

        MCP 自动装配（T06）：未显式注入 ``mcp_manager`` 时，按用户级/项目级
        mcp.json 连接全部服务器（单服务器失败告警不中断，对齐 TS「新配置新会话
        生效」）；注入了显式 manager 则完全接管装配。
        """
        from delta_agent_shared import ConfigDirs

        store = await SessionStore.create(db_path or ConfigDirs.db_path())
        try:
            if provider is None:
                provider = resolve_provider(provider_id)
            service = cls(store, provider, **kwargs)
            service._memory = MemoryStore(store.conn)
            # 启动孤儿扫描（T10 P1-14）：历史进程崩溃遗留的过期租约 running 节点回收
            await PlanTaskStore(store.conn).recover_orphans_all()
            if service._mcp_manager is None:
                configs: dict[str, McpServerConfig] = {}
                try:
                    configs = load_mcp_config(kwargs.get("project_root", "."))
                except Exception as exc:  # noqa: BLE001 — 配置损坏不阻塞会话启动
                    logger.warning("mcp 配置加载失败，本次会话不挂载 MCP: %s", exc)
                if configs:
                    manager = McpManager()
                    await manager.connect_all(configs)
                    service._mcp_manager = manager
        except BaseException:
            # Provider 解析失败：先收口连接（aiosqlite 后台线程未关闭会阻塞进程退出）
            await store.close()
            raise
        return service

    async def close(self) -> None:
        # serve dispose 收口：后台命令进程组强杀（T10 P1-15；单例，进程级一次性）
        await self.background.kill_all()
        if self._mcp_manager is not None:
            await self._mcp_manager.disconnect_all()
        await self.store.close()

    def set_confirm(self, responder: ConfirmResponder) -> None:
        """接入确认通道（host Web 挂起-恢复协议用；须在首次 send 前调用）。"""
        self._confirm = responder

    # ── 项目/会话管理 ─────────────────────────────────────────────────────────

    async def ensure_project(self, root_path: str, name: str | None = None) -> str:
        """按工作根注册（或复活/复用）项目，返回 project_id。"""
        existing = await self.store.find_project_by_root(root_path)
        if existing is not None:
            return existing.id
        revived = await self.store.revive_project_by_root(root_path)
        if revived is not None:
            return revived.id
        project_name = name or Path(root_path).resolve().name or root_path
        project = await self.store.create_project(project_name, root_path)
        return project.id

    async def open_session(self, project_id: str, session_id: str | None = None) -> SessionHandle:
        """取已有会话（校验存活）或新建会话行。

        新建时按 ``expert`` 构造参数绑定专家（T11 P1-17）：team 型专家强制
        react 模式；包缺失/损坏按无专家降级（不中断建会话）。
        """
        if session_id is not None:
            row = await self.store.get_session(session_id)
            if row is None or row.project_id != project_id:
                raise DeltaError(f"会话不存在或不属于该项目: {session_id}", code=_ENGINE_NOT_FOUND)
            return SessionHandle(row)
        mode = self._session_mode
        expert: str | None = None
        expert_type: str | None = None
        if self._expert_name:
            pkg = ExpertStore(self._project_root).get(self._expert_name)
            if pkg is not None:
                expert = pkg.name
                expert_type = pkg.expert_type or None
                if expert_type == "team":
                    mode = "react"
            else:
                logger.warning("expert 包不存在，按无专家建会话: %s", self._expert_name)
        row = await self.store.create_session(
            project_id, model=self._model, mode=mode, expert=expert, expert_type=expert_type
        )
        return SessionHandle(row)

    async def resume(self, session_id: str) -> SessionHandle:
        """恢复历史会话：校验存活并返回句柄（历史在 send 时自动恢复进上下文）。"""
        row = await self.store.get_session(session_id)
        if row is None:
            raise DeltaError(f"会话不存在: {session_id}", code=_ENGINE_NOT_FOUND)
        return SessionHandle(row)

    async def list_sessions(self, project_id: str) -> list[SessionRow]:
        return await self.store.list_sessions(project_id)

    async def latest_session(self, project_id: str) -> SessionRow | None:
        return await self.store.latest_session(project_id)

    # ── 工作根 / git / worktree 会话隔离（T09，P1-09 + P1-20）─────────────────

    async def resolve_work_root(self, session_id: str) -> str:
        """会话工作根：挂载 worktree 且目录存在 → worktree；否则主工作区。"""
        row = await self.store.get_session(session_id)
        if row is not None and row.worktree_path:
            path = Path(row.worktree_path)
            if path.is_dir():
                return str(path)
            logger.warning("worktree 目录缺失，回退主工作区: %s", row.worktree_path)
        return self._project_root

    def _ensure_idle(self, session_id: str) -> None:
        """运行中禁切守卫：分支/worktree/提交操作在会话运行期间拒绝。"""
        if session_id in self.hub.running_sessions():
            raise DeltaError("会话正在运行中，禁止切换分支/工作树", code=_SESSION_RUNNING)

    def _sandbox_for(
        self, session_id: str, project_id: str, work_root: str
    ) -> SandboxRuntime | None:
        """F-30 沙箱 runtime（按会话缓存；工作根变化重建）。

        缺省（未显式配置 sandbox.json）返回 None = 历史行为（golden 对齐，
        run_command 不经沙箱包裹）。
        """
        cached = self._sandboxes.get(session_id)
        if cached is not None and cached.deps.project_root == work_root:
            return cached
        resolved = load_sandbox_config(work_root)
        if not resolved.explicit:
            return None
        runtime = create_sandbox_runtime(
            SandboxRuntimeDeps(
                project_root=work_root,
                session_id=session_id,
                project_id=project_id,
                interactive=self._interactive,
                resolved=resolved,
                confirm_degrade=self._sandbox_confirm_degrade(),
                on_notice=lambda n: logger.warning("[sandbox] %s: %s", n.kind, n.detail),
                on_warning=lambda m: logger.warning("%s", m),
            )
        )
        self._sandboxes[session_id] = runtime
        return runtime

    def _sandbox_confirm_degrade(self) -> SandboxConfirmDegrade | None:
        """D9：降级确认走**独立通道**——不复用 ctx.confirm，避免 allow_session
        污染「本会话免确认 run_command」的权限语义。"""
        confirm = self._confirm
        if confirm is None:
            return None
        from delta_agent_shared.types import ConfirmRequest

        async def _confirm_degrade(req: Any) -> Any:
            return await confirm(
                ConfirmRequest(id=req.id, tool=req.tool, args=req.args, reason=req.reason)
            )

        return _confirm_degrade

    async def _notify(self, session_id: str, text: str) -> None:
        """系统提示注入：role=user「（系统提示：…）」（禁 system，对齐 TS）。"""
        await self.store.append_message(
            session_id, Message(role="user", content=f"（系统提示：{text}）")
        )

    async def git_status(self, session_id: str) -> dict[str, Any]:
        """当前工作根的 git 状态摘要（只读，不做守卫）。"""
        row = await self.store.get_session(session_id)
        if row is None:
            raise DeltaError(f"会话不存在: {session_id}", code=_ENGINE_NOT_FOUND)
        work_root = await self.resolve_work_root(session_id)
        branch = await current_branch(work_root)
        dirty = await self.worktree.dirty(work_root)
        return {
            "ok": branch.ok,
            "reason": branch.reason,
            "workRoot": work_root,
            "branch": branch.stdout or None,
            "dirty": dirty,
            "worktreePath": row.worktree_path,
            "worktreeBranch": row.worktree_branch,
        }

    async def list_branches(self, session_id: str) -> GitOutcome:
        """本地分支清单（stdout 每行一个分支名）。"""
        work_root = await self.resolve_work_root(session_id)
        return await self.worktree.list_branches(work_root)

    async def checkout_branch(self, session_id: str, branch: str) -> GitOutcome:
        """切换分支（运行中禁切；脏工作区拒切；成功后注入系统提示）。"""
        self._ensure_idle(session_id)
        work_root = await self.resolve_work_root(session_id)
        outcome = await self.worktree.checkout(work_root, branch)
        if outcome.ok:
            await self._notify(session_id, f"已切换分支到 {branch}（工作根 {work_root}）")
        return outcome

    async def attach_worktree(self, session_id: str) -> GitOutcome:
        """为会话创建并挂载隔离 worktree（运行中禁切；幂等）。"""
        self._ensure_idle(session_id)
        work_root = await self.resolve_work_root(session_id)
        outcome = await self.worktree.worktree_add(work_root, session_id)
        if outcome.ok:
            path = worktree_path_for(work_root, session_id)
            branch = suggest_branch_name(session_id)
            await self.store.set_worktree(session_id, str(path), branch)
            await self._notify(session_id, f"已挂载隔离 worktree {path}（分支 {branch}）")
        return outcome

    async def detach_worktree(self, session_id: str) -> GitOutcome:
        """移除并摘除会话 worktree（运行中禁切；目标树脏时拒绝）。"""
        self._ensure_idle(session_id)
        row = await self.store.get_session(session_id)
        if row is None:
            raise DeltaError(f"会话不存在: {session_id}", code=_ENGINE_NOT_FOUND)
        if not row.worktree_path:
            return GitOutcome(ok=False, reason="会话未挂载 worktree")
        outcome = await self.worktree.worktree_remove(self._project_root, row.worktree_path)
        if outcome.ok:
            await self.store.clear_worktree(session_id)
            await self._notify(session_id, "已摘除隔离 worktree，工作根回退主工作区")
        return outcome

    async def run_commit_policy(
        self,
        session_id: str,
        policy: GitCommitPolicy,
        message: str | None = None,
    ) -> GitOutcome:
        """按三档提交策略处理当前工作根变更（运行中禁执行）。"""
        self._ensure_idle(session_id)
        work_root = await self.resolve_work_root(session_id)
        return await evaluate_commit_policy(work_root, policy, session_id, message)

    # ── send ──────────────────────────────────────────────────────────────────

    def send(self, session_id: str, input: RunInput) -> AsyncIterator[AgentEvent]:
        """一次引擎运行：user 消息落库 → 历史恢复 → dispatch → 事件透传 + 落库。"""
        return self._send(session_id, input)

    async def _send(self, session_id: str, input: RunInput) -> AsyncIterator[AgentEvent]:
        row = await self.store.get_session(session_id)
        if row is None:
            raise DeltaError(f"会话不存在: {session_id}", code=_ENGINE_NOT_FOUND)
        self.budget_exhausted = False
        handle = SessionHandle(row)
        self.hub.register(handle)

        await self.store.append_message(
            session_id,
            Message(role="user", content=input.text, images=input.images or None),
        )
        # 引擎自行追加 user 消息（messages = [*history, user]），此处剔除刚落库的一条
        history = (await self.store.list_messages(session_id))[:-1]

        # 会话工作根 = 持久字段（worktree 挂载）每 run 前解析；目录缺失回退主工作区
        work_root = await self.resolve_work_root(session_id)

        # F-27：hook 命令 cwd 跟随工作根（T09 留尾联动）
        if self.hooks is not None:
            self.hooks.rebind_root(work_root)
        # F-30：沙箱 runtime（T09 留尾联动）——执行器构造期固化 project_root，
        # 工作根变化必须以新根重建实例，不可原地改写（D8）
        sandbox = self._sandbox_for(session_id, row.project_id, work_root)

        # 引擎/子代理运行器按会话惰性构建（先于 tool_ctx：runner/expert 注入）
        hub = await self._hub_for(row)

        # 专家绑定（T11 P1-17）：send 期按名重查 expert 包——包已删/损坏降级
        # 无专家；agent 型取入口成员提示词，team 型取 lead 提示词 + 成员清单
        expert_pkg = ExpertStore(self._project_root).get(row.expert) if row.expert else None
        expert_text: str | None = None
        expert_team: ExpertPackage | None = None
        if expert_pkg is not None and expert_pkg.entry is not None:
            expert_text = expert_pkg.entry.prompt
            if expert_pkg.expert_type == "team":
                expert_team = expert_pkg

        tool_ctx_kwargs: dict[str, Any] = {}
        if self._confirm is not None:
            tool_ctx_kwargs["confirm"] = self._confirm
        if self._ask_user is not None:
            tool_ctx_kwargs["ask_user"] = self._ask_user
        tool_ctx = ToolContext(
            session_id=session_id,
            project_id=row.project_id,
            project_root=work_root,
            changes=self.changes,
            memory=self._memory,
            skills=SkillState(work_root),
            background=self.background,
            subagent=self._subagents.get(session_id),
            expert=expert_text,
            expert_team=expert_team,
            hooks=self.hooks,
            sandbox=sandbox,
            **tool_ctx_kwargs,
        )
        if expert_pkg is not None and tool_ctx.skills is not None:
            # 预置技能：expert 包 skills 字段按名装载（正文 4k 截断，未知名跳过）
            tool_ctx.skills.preload(expert_pkg.skills)
        self._aborts[session_id] = tool_ctx.abort
        ctx = RunContext(
            session_id=session_id,
            project_id=row.project_id,
            mode=as_engine_mode(row.mode),
            max_turns=self._max_turns,
        )

        events = hub.dispatch(
            ctx.mode, RunInput(text=input.text, history=history, tool_ctx=tool_ctx), ctx
        )

        pending_text = ""
        pending_calls: list[ToolCall] = []
        current_turn: int | None = None

        def _rlog(level: str, msg: str) -> None:
            """F-41 埋点收口（T15 P1-24）：run_log 未注入或写入失败均不影响主流程。"""
            if self.run_log is not None:
                try:
                    self.run_log.log(level, "session", session_id, msg)
                except Exception:  # noqa: BLE001 — 日志永不影响主流程
                    pass

        _rlog("info", f"run_start mode={row.mode} text={input.text[:80]!r}")

        async def flush_assistant() -> None:
            nonlocal pending_text, pending_calls
            if pending_text or pending_calls:
                await self.store.append_message(
                    session_id,
                    Message(
                        role="assistant",
                        content=pending_text,
                        tool_calls=pending_calls or None,
                    ),
                )
            pending_text = ""
            pending_calls = []

        try:
            async for event in events:
                # 轮次切换时 flush 上一轮的 assistant 消息（对齐引擎逐轮落库语义）
                if event.turn is not None and event.turn != current_turn:
                    await flush_assistant()
                    current_turn = event.turn
                if event.type == "text_delta" and event.text:
                    pending_text += event.text
                elif event.type == "tool_call_start" and event.call is not None:
                    pending_calls.append(event.call)
                elif event.type == "tool_result" and event.result is not None:
                    tool_name = next(
                        (c.name for c in pending_calls if c.id == event.result.call_id), ""
                    )
                    # 先 flush 持有 tool_calls 的 assistant 行，保证 DB 序列为
                    # assistant(tool_calls) → tool，resume 重放才符合 Provider 配对约束
                    await flush_assistant()
                    await self.store.append_message(
                        session_id,
                        Message(
                            role="tool",
                            content=event.result.output,
                            tool_call_id=event.result.call_id,
                        ),
                    )
                    _rlog(
                        "info" if event.result.ok else "warn",
                        f"tool_result tool={tool_name} call={event.result.call_id} "
                        f"ok={event.result.ok}",
                    )
                elif event.type == "error" and event.error is not None:
                    _rlog("error", f"error {event.error.message}")
                elif event.type == "budget_warning":
                    self.budget_exhausted = self.budget_exhausted or bool(
                        event.used_pct and event.used_pct >= 1.0
                    )
                elif event.type == "usage_summary" and event.usage is not None:
                    await self.store.append_usage(
                        session_id, event.turn or 0, event.usage, model=self._model
                    )
                self.hub.publish(session_id, event)
                yield event
            await flush_assistant()
        finally:
            # 消费方提前退出/异常也要收口注册表与订阅者流（GeneratorExit 亦覆盖）
            _rlog("info", f"run_done turns={current_turn}")
            self.hub.finish(session_id)
            self._aborts.pop(session_id, None)

    async def delete_session(self, session_id: str) -> int:
        """会话删除：级联取消未完结任务节点 + abort 传播 + 软删除（T10，P1-14）。

        running/queued 节点全部 canceled（防孤儿残留）；运行中的 send 经
        abort 信号尽快收尾（AbortSignal 传播）。返回取消的节点数。
        """
        row = await self.store.get_session(session_id)
        if row is None:
            raise DeltaError(f"会话不存在: {session_id}", code=_ENGINE_NOT_FOUND)
        abort = self._aborts.get(session_id)
        if abort is not None:
            abort.set()
        canceled = await PlanTaskStore(self.store.conn).cancel_active(session_id)
        await self.store.soft_delete("session", session_id)
        return canceled

    async def _hub_for(self, row: SessionRow) -> EngineHub:
        """按会话惰性构建三模式引擎（会话级预算 N13；plan/multi 共享 PlanTaskStore）。

        预算实例按会话只建一个、三模式引擎与子代理运行器共享（T11：task 委派
        的用量回写必须落在同一会话预算口径上）。
        """
        hub = self._hubs.get(row.id)
        if hub is None:
            registry = self._registry
            if registry is None:
                gateway = PermissionGateway(self._policy, confirm=self._confirm)
                registry = ToolRegistry(gateway=gateway)
                registry.register_builtins()
            if self._mcp_manager is not None:
                await self._mcp_manager.register_all_into(registry)
            tasks = PlanTaskStore(self.store.conn)
            budget = BudgetManager(token_budget=self._token_budget, cost_budget=self._cost_budget)

            # T14 P1-18：项目级 agent.md 走既有三级覆盖链注入 L3（缺失/损坏为空）
            overrides = None
            try:
                project_overrides = load_project_overrides(self._project_root)
                if project_overrides:
                    overrides = OverrideResolver().resolve(project=project_overrides)
            except Exception as exc:  # noqa: BLE001 — 覆盖文件损坏不阻塞建会话
                logger.warning("agent.md 覆盖加载失败，使用内置默认: %s", exc)

            # T14 P1-13：压缩摘要走路由小模型（kind='summarize'），usage 按路由
            # 模型归因落库并计入会话预算；路由不可用时压缩器回退确定性摘要
            compressor = ContextCompressor(
                summarizer=RoutedSummarizer(self.router, self._aux_usage_recorder(row.id, budget))
            )

            # Plan/Multi-Agent 引擎在此惰性导入：engine 包 __init__ → multi_agent →
            # session 包 → service 的模块级导入会成环（tasks 表存储被引擎引用）
            from ..engine.multi_agent import MultiAgentEngine
            from ..engine.plan_execute import PlanExecuteEngine

            hub = EngineHub()
            hub.register(
                "react",
                ReactEngine(
                    provider=self.provider,
                    registry=registry,
                    assembler=PromptAssembler(),
                    budget=budget,
                    compressor=compressor,
                    max_turns=self._max_turns,
                    model=self._model,
                    memory=self._memory,
                    overrides=overrides,
                ),
            )
            hub.register(
                "plan_execute",
                PlanExecuteEngine(
                    provider=self.provider,
                    registry=registry,
                    assembler=PromptAssembler(),
                    budget=budget,
                    compressor=compressor,
                    tasks=tasks,
                    max_turns=self._max_turns,
                    model=self._model,
                    overrides=overrides,
                ),
            )
            hub.register(
                "multi_agent",
                MultiAgentEngine(
                    provider=self.provider,
                    registry=registry,
                    assembler=PromptAssembler(),
                    budget=budget,
                    compressor=compressor,
                    tasks=tasks,
                    max_turns=self._max_turns,
                    model=self._model,
                    overrides=overrides,
                ),
            )
            self._subagents[row.id] = SubagentRunner(
                provider=self.provider,
                registry=registry,
                budget=budget,
                policy=self._policy,
                model=self._model,
                max_turns=self._max_turns,
                router=self.router,
            )
            self._hubs[row.id] = hub
        return hub

    def _aux_usage_recorder(self, session_id: str, budget: BudgetManager) -> Any:
        """aux 调用（压缩摘要）usage 归因回调：预算入账 + usage 表按模型落库。"""

        async def _record(delta: UsageDelta, model: str) -> None:
            budget.record(delta)
            await self.store.append_usage(
                session_id,
                0,
                UsageSummary(
                    input_tokens=delta.input_tokens,
                    output_tokens=delta.output_tokens,
                    cost=delta.cost,
                ),
                model=model,
            )

        return _record


__all__ = ["SessionHandle", "SessionService"]
