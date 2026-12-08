"""F-27 Hook 系统（T12，P1-11）：生命周期钩子，用户注入自定义逻辑
（保存前 lint、禁改 main、任务结束后跑测试等）。

配置：``~/.delta-py/hooks.json``（用户级）+ ``<root>/.delta-py/hooks.json``
（项目级），两个来源的钩子都执行（用户级先、项目级后）。

事件：

- PreToolUse   工具执行前（可阻断：exit 2 = 阻断，stderr 作为原因回传给模型）
- PostToolUse  工具执行后（仅记录，不影响结果）
- SessionStart 会话/进程启动
- Stop         单次任务运行结束
- SessionEnd   会话/进程结束

执行语义：spawn shell，事件上下文以 JSON 写入 stdin；退出码 0=成功，
PreToolUse 专有：2=阻断；其余非 0=告警放行；超时=告警放行（默认 10s）。
钩子失败永不阻断主流程（PostToolUse 及生命周期事件仅记录），本模块永不抛。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Literal

from delta_agent_shared import ConfigDirs
from delta_agent_shared.config import DIR_NAME, FILES

HookEvent = Literal["PreToolUse", "PostToolUse", "SessionStart", "SessionEnd", "Stop"]

HOOK_EVENTS: tuple[HookEvent, ...] = (
    "PreToolUse",
    "PostToolUse",
    "SessionStart",
    "SessionEnd",
    "Stop",
)

DEFAULT_TIMEOUT_MS = 10_000
#: stderr 收集上限（字符，对齐 TS 8192）
MAX_STDERR_CHARS = 8192

logger = logging.getLogger("delta_agent_core.hooks")


def _utc_now_iso() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat()


@dataclass
class HookDef:
    """一条钩子定义（hooks.json 中的单个条目）。"""

    event: str
    command: str
    #: 工具匹配器：缺省或 '*' = 全部工具；否则精确匹配（仅 PreToolUse/PostToolUse 生效）
    tool: str | None = None
    #: 超时毫秒（默认 10_000）
    timeout_ms: int | None = None
    #: 加载来源（load 时自动标注，不来自配置文件）
    source: Literal["user", "project"] | None = None


@dataclass
class HookOutcome:
    """单个钩子的执行结果。"""

    hook: HookDef
    ok: bool
    exit_code: int | None
    stderr: str
    blocked: bool = False
    reason: str | None = None
    timed_out: bool = False


HookSink = Callable[[HookOutcome], None]
HookAsyncSink = Callable[[HookOutcome], Awaitable[None]]


@dataclass
class PreToolUseVerdict:
    """PreToolUse 全部钩子的合并裁决：任一 exit 2 即阻断（首因返回）。"""

    blocked: bool = False
    reason: str | None = None
    outcomes: list[HookOutcome] = field(default_factory=list)


@dataclass
class HookFiles:
    """两级 hooks.json 的加载结果（缺失/坏文件不抛错，错误记录在 errors）。"""

    hooks: list[HookDef] = field(default_factory=list)
    user: list[HookDef] = field(default_factory=list)
    project: list[HookDef] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _read_hook_file(
    file: Path, source: Literal["user", "project"], errors: list[str]
) -> list[HookDef]:
    """读取单个 hooks.json（支持 ``{hooks: [...]}`` 或裸数组）；缺失返回空，坏文件记错误。"""
    if not file.exists():
        return []
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — 坏 JSON 不致命，记错误不抛
        errors.append(f"{source}: {exc}")
        return []
    items: list[object] = (
        raw if isinstance(raw, list) else (raw.get("hooks", []) if isinstance(raw, dict) else [])
    )
    out: list[HookDef] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        command = item.get("command")
        if not isinstance(command, str) or not command.strip():
            continue
        event = item.get("event")
        if event not in HOOK_EVENTS:
            errors.append(f"{source}: 未知事件 {event!r}（跳过）")
            continue
        timeout_ms = item.get("timeout_ms")
        out.append(
            HookDef(
                event=event,
                command=command,
                tool=item.get("tool")
                if isinstance(item.get("tool"), str) and item.get("tool") != ""
                else None,
                timeout_ms=int(timeout_ms)
                if isinstance(timeout_ms, (int, float)) and timeout_ms > 0
                else None,
                source=source,
            )
        )
    return out


def load_hook_files(project_root: str | Path, home_dir: str | Path | None = None) -> HookFiles:
    """加载用户级 + 项目级 hooks.json（缺失/坏文件不抛错，错误记录在 errors）。"""
    errors: list[str] = []
    user_dir = Path(home_dir) / DIR_NAME if home_dir is not None else ConfigDirs.user_dir()
    project_dir = Path(project_root) / DIR_NAME
    user = _read_hook_file(user_dir / FILES["hooks"], "user", errors)
    project = _read_hook_file(project_dir / FILES["hooks"], "project", errors)
    return HookFiles(hooks=[*user, *project], user=user, project=project, errors=errors)


def hook_matches(hook: HookDef, tool: str | None = None) -> bool:
    """工具匹配：缺省/``*`` = 全部；否则精确匹配。生命周期事件不受 tool 匹配器约束。"""
    if hook.event not in ("PreToolUse", "PostToolUse"):
        return True
    if not hook.tool or hook.tool == "*":
        return True
    return hook.tool == tool


def _default_sink(outcome: HookOutcome) -> None:
    """缺省观察口：非 ok 结果走 stderr 告警口（CLI 三端共用）。"""
    if not outcome.ok:
        detail = outcome.reason or outcome.stderr.strip()[:200]
        logger.warning("hook %s(%s) 异常：%s", outcome.hook.event, outcome.hook.command, detail)


class HookManager:
    """钩子注册表与执行器（PreToolUse 阻断语义 / PostToolUse 仅记录 / 生命周期广播）。"""

    def __init__(
        self,
        hooks: list[HookDef],
        project_root: str | Path,
        on_outcome: HookSink | None = _default_sink,
    ) -> None:
        self.hooks = hooks
        self.project_root = str(project_root)
        self.on_outcome = on_outcome

    @classmethod
    def load(
        cls,
        project_root: str | Path,
        home_dir: str | Path | None = None,
        on_outcome: HookSink | None = _default_sink,
    ) -> HookManager:
        files = load_hook_files(project_root, home_dir)
        return cls(files.hooks, project_root, on_outcome)

    def rebind_root(self, root: str | Path) -> None:
        """切换工作根后重绑（后续 hook 命令 cwd 用新根；配置清单不重扫，F-37 联动）。"""
        self.project_root = str(root)

    def has(self, event: HookEvent, tool: str | None = None) -> bool:
        return any(h.event == event and hook_matches(h, tool) for h in self.hooks)

    async def pre_tool_use(
        self,
        tool: str,
        args: dict[str, object] | None,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> PreToolUseVerdict:
        """PreToolUse：任一钩子 exit 2 即阻断（首因返回）；超时/其他非 0 记告警放行。"""
        targets = [h for h in self.hooks if h.event == "PreToolUse" and hook_matches(h, tool)]
        if not targets:
            return PreToolUseVerdict()
        outcomes: list[HookOutcome] = []
        blocked = False
        reason: str | None = None
        for hook in targets:
            outcome = await self._run(
                hook,
                {
                    "event": "PreToolUse",
                    "timestamp": _utc_now_iso(),
                    "session_id": session_id,
                    "project_id": project_id,
                    "tool": tool,
                    "args": args or {},
                },
            )
            outcomes.append(outcome)
            if self.on_outcome is not None:
                self.on_outcome(outcome)
            if outcome.blocked:
                blocked = True
                reason = reason if reason is not None else outcome.reason
        return PreToolUseVerdict(blocked=blocked, reason=reason, outcomes=outcomes)

    async def post_tool_use(
        self,
        tool: str,
        args: dict[str, object] | None,
        result: dict[str, object],
        *,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> list[HookOutcome]:
        """PostToolUse：结果只记录，永不影响工具结果。"""
        targets = [h for h in self.hooks if h.event == "PostToolUse" and hook_matches(h, tool)]
        outcomes: list[HookOutcome] = []
        for hook in targets:
            outcome = await self._run(
                hook,
                {
                    "event": "PostToolUse",
                    "timestamp": _utc_now_iso(),
                    "session_id": session_id,
                    "project_id": project_id,
                    "tool": tool,
                    "args": args or {},
                    "result": result,
                },
            )
            outcomes.append(outcome)
            if self.on_outcome is not None:
                self.on_outcome(outcome)
        return outcomes

    async def emit(
        self,
        event: Literal["SessionStart", "SessionEnd", "Stop"],
        *,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> list[HookOutcome]:
        """生命周期事件（SessionStart / SessionEnd / Stop）。"""
        targets = [h for h in self.hooks if h.event == event]
        outcomes: list[HookOutcome] = []
        for hook in targets:
            outcome = await self._run(
                hook,
                {
                    "event": event,
                    "timestamp": _utc_now_iso(),
                    "session_id": session_id,
                    "project_id": project_id,
                },
            )
            outcomes.append(outcome)
            if self.on_outcome is not None:
                self.on_outcome(outcome)
        return outcomes

    async def _run(self, hook: HookDef, payload: dict[str, object]) -> HookOutcome:
        """执行单个钩子：stdin 注入 JSON payload；exit 2（仅 PreToolUse）→ blocked。

        任何异常（spawn 失败、编码）都收敛为失败 Outcome，永不抛。
        """
        timeout_ms = int(hook.timeout_ms) if hook.timeout_ms else DEFAULT_TIMEOUT_MS
        try:
            proc = await asyncio.create_subprocess_shell(
                hook.command,
                cwd=self.project_root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:  # noqa: BLE001 — spawn 失败收敛为失败 Outcome
            return HookOutcome(hook=hook, ok=False, exit_code=None, stderr=f"spawn failed: {exc}")

        stderr_parts: list[str] = []
        stop_reading = asyncio.Event()

        async def read_err() -> None:
            if proc.stderr is None:  # pragma: no cover — PIPE 必有
                return
            while not stop_reading.is_set():
                chunk = await proc.stderr.read(512)
                if not chunk:
                    return
                stderr_parts.append(chunk.decode("utf-8", "replace"))
                if sum(len(p) for p in stderr_parts) > MAX_STDERR_CHARS:
                    del stderr_parts[1:]

        reader = asyncio.ensure_future(read_err())
        timed_out = False
        exit_code: int | None = None
        try:
            if proc.stdin is not None:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
        except Exception:  # noqa: BLE001 — stdin 写入失败不改变退出语义
            pass
        try:
            exit_code = await asyncio.wait_for(proc.wait(), timeout=timeout_ms / 1000)
        except TimeoutError:
            timed_out = True
            try:
                proc.kill()
            except ProcessLookupError:  # pragma: no cover — 已退出
                pass
            try:
                exit_code = await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:  # pragma: no cover — kill 后等待不应超时
                exit_code = None
        stop_reading.set()
        reader.cancel()
        stderr = "".join(stderr_parts)[:MAX_STDERR_CHARS]
        blocked = (not timed_out) and exit_code == 2
        ok = (not timed_out) and exit_code == 0
        reason: str | None = None
        if blocked:
            reason = stderr.strip() or f"hook 阻断（{hook.command}）"
        elif timed_out:
            reason = f"hook 超时（{timeout_ms}ms）"
        return HookOutcome(
            hook=hook,
            ok=ok,
            exit_code=exit_code,
            stderr=stderr,
            blocked=blocked,
            reason=reason,
            timed_out=timed_out,
        )


__all__ = [
    "DEFAULT_TIMEOUT_MS",
    "HOOK_EVENTS",
    "HookAsyncSink",
    "HookDef",
    "HookEvent",
    "HookFiles",
    "HookManager",
    "HookOutcome",
    "HookSink",
    "PreToolUseVerdict",
    "hook_matches",
    "load_hook_files",
]
