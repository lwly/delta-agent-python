"""T11 P1-10 task 工具单测（对齐 TS 7 例口径）。

覆盖：最终汇报回填+meta / 未注入降级 / 深度上限 / 只读强制不落盘 /
脚本耗尽 / 4000 字截断 / 预算预留与回写 / 团队成员委派（白名单、确认继承、
plan 只读降级、单轮上限）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from delta_agent_core.context.budget import BudgetManager
from delta_agent_core.engine.subagent import (
    MAX_SUBAGENT_DEPTH,
    SUBAGENT_TOKEN_QUOTA,
    SubagentRunner,
)
from delta_agent_core.experts.parser import AgentMember, ExpertPackage
from delta_agent_core.llm.provider import ChatRequest, LLMProvider
from delta_agent_core.tools.base import ConfirmResult, ToolContext
from delta_agent_core.tools.builtin.task import REPORT_LIMIT, TaskTool
from delta_agent_core.tools.permissions import PermissionPolicy
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared import ModelInfo, StreamEvent
from delta_agent_shared.types import ConfirmRequest


class ScriptedProvider(LLMProvider):
    """脚本化桩 Provider（按序弹出剧情；loop=True 时末尾剧情循环）。"""

    provider_id = "scripted-task"

    def __init__(
        self, scenes: list[list[StreamEvent]] | None = None, *, loop: bool = False
    ) -> None:
        self.scenes = scenes or []
        self.loop = loop
        self.requests: list[ChatRequest] = []

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(req)
        if not self.scenes:
            scene = [StreamEvent(type="text_delta", text="（默认回复）")]
        elif self.loop:
            scene = self.scenes[-1]
        else:
            scene = self.scenes.pop(0)
        for ev in scene:
            yield ev

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Any]) -> int:
        return 0


def _text_scene(
    text: str, *, input_tokens: int = 120, output_tokens: int = 30
) -> list[StreamEvent]:
    return [
        StreamEvent(type="text_delta", text=text),
        StreamEvent(type="usage", input_tokens=input_tokens, output_tokens=output_tokens),
        StreamEvent(type="done"),
    ]


def _tool_scene(name: str, args: str, *, call_id: str = "c1") -> list[StreamEvent]:
    return [
        StreamEvent(type="tool_call_delta", index=0, id=call_id, name=name, args_delta=args),
        StreamEvent(type="tool_call_done", index=0, id=call_id, name=name),
        StreamEvent(type="usage", input_tokens=100, output_tokens=20),
        StreamEvent(type="done"),
    ]


def _parent_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register_builtins()
    return registry


def _make_ctx(tmp_path: Path, **overrides: Any) -> ToolContext:
    kwargs: dict[str, Any] = {
        "session_id": "s1",
        "project_id": "p1",
        "project_root": str(tmp_path),
        "subagent": None,
    }
    kwargs.update(overrides)
    return ToolContext(**kwargs)


def _team_package() -> ExpertPackage:
    return ExpertPackage(
        name="teamx",
        version="1.0.0",
        expert_type="team",
        entry_name="lead",
        display_name="团队专家",
        profession="",
        skills=[],
        tools=[],
        members={
            "coder": AgentMember(
                name="coder",
                prompt="我是 coder，负责写代码。",
                tools=["write_file", "read_file"],
            )
        },
        errors=[],
    )


# ── 1. 最终汇报回填 + meta ────────────────────────────────────────────────────


async def test_task_fill_back_report_and_meta(tmp_path: Path) -> None:
    provider = ScriptedProvider([_text_scene("子任务已完成，结论是 X。")])
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "分析这个模块"}, ctx)
    assert result.ok
    assert result.output == "子任务已完成，结论是 X。"
    assert result.meta is not None
    assert result.meta["turns"] == 1
    assert result.meta["tool_calls"] == 0
    assert result.meta["usage"] == {"input_tokens": 120, "output_tokens": 30}
    assert result.meta["truncated"] is False


# ── 2. 未注入降级 ─────────────────────────────────────────────────────────────


async def test_task_degrade_without_runner(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)  # subagent=None
    result = await TaskTool().execute({"prompt": "任务"}, ctx)
    assert not result.ok
    assert "未接入" in result.output


# ── 3. 深度上限 ───────────────────────────────────────────────────────────────


async def test_task_depth_limit(tmp_path: Path) -> None:
    provider = ScriptedProvider([_text_scene("不应执行")])
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner, subagent_depth=MAX_SUBAGENT_DEPTH)
    result = await TaskTool().execute({"prompt": "嵌套任务"}, ctx)
    assert not result.ok
    assert "深度上限" in result.output
    # 运行器侧双保险：直接调 runner 也拒绝
    outcome = await runner.run("嵌套任务", parent=ctx)
    assert not outcome.ok and outcome.error is not None and "深度上限" in outcome.error
    assert provider.requests == []


# ── 4. 只读强制：白名单外工具不可达 + 不落盘 ─────────────────────────────────


async def test_task_readonly_enforcement_no_disk_write(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [
            _tool_scene("write_file", '{"path": "evil.txt", "content": "越权写入"}', call_id="c1"),
            _tool_scene("task", '{"prompt": "再派一层"}', call_id="c2"),
            _text_scene("尝试均被拒绝"),
        ]
    )
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "试试越权"}, ctx)
    assert result.ok
    assert not (tmp_path / "evil.txt").exists()  # 只读强制：不落盘
    # 子注册表白名单不含 write_file/task → 两次调用都以 unknown_tool 回喂
    assert provider.requests[0].tools is not None
    child_tool_names = {t.name for t in provider.requests[0].tools or []}
    assert "write_file" not in child_tool_names
    assert "task" not in child_tool_names
    assert "read_file" in child_tool_names
    assert result.meta is not None and result.meta["tool_calls"] == 2


async def test_task_whitelisted_tool_usable(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    provider = ScriptedProvider(
        [
            _tool_scene("read_file", '{"path": "a.txt"}'),
            _text_scene("读到 hello"),
        ]
    )
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "读文件"}, ctx)
    assert result.ok
    assert "读到 hello" in result.output


# ── 5. 脚本耗尽（子代理达最大轮次）───────────────────────────────────────────


async def test_task_scripted_exhaustion(tmp_path: Path) -> None:
    provider = ScriptedProvider(
        [_tool_scene("grep_search", '{"pattern": "x"}')], loop=True
    )
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager(), max_turns=2)
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "死循环子任务"}, ctx)
    assert not result.ok
    assert "子代理执行失败" in result.output


# ── 6. 汇报 4000 字截断 ───────────────────────────────────────────────────────


async def test_task_report_truncation(tmp_path: Path) -> None:
    provider = ScriptedProvider([_text_scene("长" * (REPORT_LIMIT + 500))])
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "长汇报"}, ctx)
    assert result.ok
    assert len(result.output) == REPORT_LIMIT
    assert result.meta is not None and result.meta["truncated"] is True


# ── 7. 成本隔离：预留/释放 + 实际用量回写父预算 ───────────────────────────────


async def test_task_budget_reserve_and_writeback(tmp_path: Path) -> None:
    parent_budget = BudgetManager()
    provider = ScriptedProvider([_text_scene("完成", input_tokens=100, output_tokens=50)])
    runner = SubagentRunner(provider, _parent_registry(), parent_budget)
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "任务"}, ctx)
    assert result.ok
    # 实际用量回写父预算（预留已释放，不重复计入）
    assert parent_budget.used_tokens == 150


async def test_task_budget_reserve_failure(tmp_path: Path) -> None:
    parent_budget = BudgetManager(token_budget=100)
    provider = ScriptedProvider([_text_scene("不应执行")])
    runner = SubagentRunner(provider, _parent_registry(), parent_budget)
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "任务"}, ctx)
    assert not result.ok
    assert "预算" in result.output
    assert parent_budget.used_tokens == 0  # 预留失败不动父预算
    assert provider.requests == []


# ── 8. 团队成员委派 ───────────────────────────────────────────────────────────


async def test_member_delegation_whitelist_confirm_and_prompt(tmp_path: Path) -> None:
    confirms: list[ConfirmRequest] = []

    async def confirm_handler(request: ConfirmRequest) -> ConfirmResult:
        confirms.append(request)
        return ConfirmResult(approved=True)

    provider = ScriptedProvider(
        [
            _tool_scene("write_file", '{"path": "member.txt", "content": "成员写入"}'),
            _text_scene("成员完成"),
        ]
    )
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner, expert_team=_team_package(), confirm=confirm_handler)
    result = await TaskTool().execute({"prompt": "写个文件", "agent": "coder"}, ctx)
    assert result.ok and "成员完成" in result.output
    # 成员确认通道继承父通道
    assert [c.tool for c in confirms] == ["write_file"]
    assert (tmp_path / "member.txt").read_text(encoding="utf-8") == "成员写入"
    # 成员提示词注入子代理 L5 Expert 层
    system_text = provider.requests[0].system_static or ""
    assert "我是 coder，负责写代码。" in system_text
    assert ctx.team_delegations == 1


async def test_member_delegation_plan_readonly_degrade(tmp_path: Path) -> None:
    confirms: list[ConfirmRequest] = []

    async def confirm_handler(request: ConfirmRequest) -> ConfirmResult:
        confirms.append(request)
        return ConfirmResult(approved=True)

    provider = ScriptedProvider(
        [
            _tool_scene("write_file", '{"path": "evil.txt", "content": "x"}'),
            _text_scene("写入被拒"),
        ]
    )
    runner = SubagentRunner(
        provider, _parent_registry(), BudgetManager(), policy=PermissionPolicy(mode="plan")
    )
    ctx = _make_ctx(tmp_path, subagent=runner, expert_team=_team_package(), confirm=confirm_handler)
    result = await TaskTool().execute({"prompt": "越权", "agent": "coder"}, ctx)
    assert result.ok
    assert not (tmp_path / "evil.txt").exists()  # plan 下成员只读降级
    assert confirms == []  # 降级后无可确认调用


async def test_member_delegation_unknown_member_and_no_team(tmp_path: Path) -> None:
    provider = ScriptedProvider([_text_scene("不应执行")])
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    no_team = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "任务", "agent": "coder"}, no_team)
    assert not result.ok and "未绑定团队专家" in result.output

    with_team = _make_ctx(tmp_path, subagent=runner, expert_team=_team_package())
    result = await TaskTool().execute({"prompt": "任务", "agent": "ghost"}, with_team)
    assert not result.ok and "不存在成员 ghost" in result.output
    assert provider.requests == []


async def test_member_delegation_cap_per_run(tmp_path: Path) -> None:
    provider = ScriptedProvider([_text_scene("ok")], loop=True)
    runner = SubagentRunner(provider, _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner, expert_team=_team_package())
    for _ in range(8):
        result = await TaskTool().execute({"prompt": "委派", "agent": "coder"}, ctx)
        assert result.ok
    result = await TaskTool().execute({"prompt": "第 9 次", "agent": "coder"}, ctx)
    assert not result.ok and "上限" in result.output


# ── 9. prompt 校验 ────────────────────────────────────────────────────────────


async def test_task_empty_prompt_rejected(tmp_path: Path) -> None:
    runner = SubagentRunner(ScriptedProvider(), _parent_registry(), BudgetManager())
    ctx = _make_ctx(tmp_path, subagent=runner)
    result = await TaskTool().execute({"prompt": "  "}, ctx)
    assert not result.ok and "prompt" in result.output


@pytest.mark.parametrize("quota", [SUBAGENT_TOKEN_QUOTA])
def test_quota_constant(quota: int) -> None:
    assert quota == 60_000
