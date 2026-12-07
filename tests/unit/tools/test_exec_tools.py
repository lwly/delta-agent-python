"""run_command / run_tests / todo_write / ask_user 测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_core.tools.base import ConfirmResult, ToolContext, ToolResult
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.types import ConfirmRequest, ToolCall


@pytest.fixture
def registry() -> ToolRegistry:
    r = ToolRegistry()
    r.register_builtins()
    return r


@pytest.fixture
def confirmed(ctx: ToolContext) -> ToolContext:
    async def handler(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=True)

    ctx.confirm = handler
    return ctx


async def run(registry: ToolRegistry, name: str, args: dict, ctx: ToolContext) -> ToolResult:
    [result] = await registry.execute_all(
        [ToolCall(id="c", name=name, arguments=json.dumps(args))], ctx
    )
    return result


# ── run_command ───────────────────────────────────────────────────────────


async def test_run_command_success(confirmed: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "run_command", {"command": "echo hello"}, confirmed)
    assert result.ok
    assert "hello" in result.output
    assert "[exit code: 0]" in result.output


async def test_run_command_failure_exit_code(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    result = await run(
        registry, "run_command", {"command": "echo bad >&2; exit 3"}, confirmed
    )
    assert not result.ok
    assert "[exit code: 3]" in result.output
    assert "bad" in result.output


async def test_run_command_timeout(confirmed: ToolContext, registry: ToolRegistry) -> None:
    result = await run(
        registry,
        "run_command",
        {"command": "sleep 5", "timeout": 300},
        confirmed,
    )
    assert not result.ok
    assert "[command timed out]" in result.output


async def test_run_command_cwd_sandbox(confirmed: ToolContext, registry: ToolRegistry) -> None:
    result = await run(
        registry, "run_command", {"command": "echo hi", "cwd": "../outside"}, confirmed
    )
    assert not result.ok
    assert "escapes project sandbox" in result.output


async def test_run_command_cwd_relative(confirmed: ToolContext, registry: ToolRegistry) -> None:
    result = await run(
        registry, "run_command", {"command": "ls", "cwd": "src"}, confirmed
    )
    assert result.ok
    assert "main.py" in result.output


async def test_run_command_output_truncation(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    result = await run(
        registry,
        "run_command",
        {"command": "python3 -c \"print('x' * 20000)\""},
        confirmed,
    )
    assert result.ok
    assert "...[stdout truncated]" in result.output


# ── run_tests ─────────────────────────────────────────────────────────────


async def test_run_tests_no_runner_detected(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    result = await run(registry, "run_tests", {}, confirmed)
    assert not result.ok
    assert "no test runner detected" in result.output


async def test_run_tests_pytest_detection(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    """pytest.ini 探测：真实跑一次 pytest（空收集 → 退出码非 0，但走的是 pytest）。"""
    Path(confirmed.project_root, "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    result = await run(registry, "run_tests", {}, confirmed)
    assert not result.ok  # 无测试用例 → 退出码 5
    assert "pytest" in result.output


async def test_run_tests_package_json_detection(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    """package.json test script 探测：npm 不存在时命令失败，但命令构造正确。"""
    Path(confirmed.project_root, "package.json").write_text(
        json.dumps({"scripts": {"test": "node -e \"console.log('ran tests')\""}}),
        encoding="utf-8",
    )
    result = await run(registry, "run_tests", {}, confirmed)
    assert result.ok
    assert "[exit code: 0]" in result.output


async def test_run_tests_filter_is_shell_escaped(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    """filter 含 shell 元字符时必须被 shlex.quote 包裹，不得注入（评审 Blocker 2）。"""
    Path(confirmed.project_root, "package.json").write_text(
        json.dumps({
            "scripts": {"test": "node -e 'console.log(JSON.stringify(process.argv))'"}
        }),
        encoding="utf-8",
    )
    result = await run(registry, "run_tests", {"filter": "x; echo PWNED"}, confirmed)
    assert result.ok
    # filter 作为单个参数原样传给测试脚本（JSON 数组内含整串）；
    # 若注入成功，echo PWNED 会作为独立命令执行，产生单独的 PWNED 行
    assert '"x; echo PWNED"' in result.output
    assert "\nPWNED\n" not in result.output


# ── todo_write ────────────────────────────────────────────────────────────


async def test_todo_write_updates_shared_list(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(
        registry,
        "todo_write",
        {
            "todos": [
                {"content": "调研", "status": "done"},
                {"content": "实现", "status": "in_progress"},
                {"content": "测试", "status": "pending"},
                {"content": "怪状态", "status": "bogus"},
            ]
        },
        ctx,
    )
    assert result.ok
    statuses = [t.status for t in ctx.todos]
    assert statuses == ["done", "in_progress", "pending", "pending"]
    assert "- [x] (done) 调研" in result.output


async def test_todo_write_rejects_non_array(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "todo_write", {"todos": "nope"}, ctx)
    assert not result.ok
    assert "array" in result.output


async def test_todo_write_failure_keeps_state(
    ctx: ToolContext, registry: ToolRegistry
) -> None:
    """校验中途失败不得污染既有共享状态（评审 Suggestion 6）。"""
    await run(
        registry,
        "todo_write",
        {"todos": [{"content": "旧任务", "status": "done"}]},
        ctx,
    )
    result = await run(
        registry,
        "todo_write",
        {"todos": [{"content": "新任务", "status": "done"}, "not-a-dict"]},
        ctx,
    )
    assert not result.ok
    assert [t.content for t in ctx.todos] == ["旧任务"]


# ── ask_user ──────────────────────────────────────────────────────────────


async def test_ask_user_returns_answer(ctx: ToolContext, registry: ToolRegistry) -> None:
    async def ask(question: str, options: list[str] | None = None) -> str:
        return f"答: {question}"

    ctx.ask_user = ask
    result = await run(registry, "ask_user", {"question": "继续吗？"}, ctx)
    assert result.ok
    assert result.output == "答: 继续吗？"


async def test_ask_user_empty_question_fails(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "ask_user", {"question": ""}, ctx)
    assert not result.ok


async def test_ask_user_channel_error_wrapped(ctx: ToolContext, registry: ToolRegistry) -> None:
    async def ask(question: str, options: list[str] | None = None) -> str:
        raise RuntimeError("no tty")

    ctx.ask_user = ask
    result = await run(registry, "ask_user", {"question": "?"}, ctx)
    assert not result.ok
    assert "ask_user failed" in result.output
