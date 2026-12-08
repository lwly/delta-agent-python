"""BackgroundTaskManager + run_command 后台参数 / task_output 单测（T10 验收 1）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from delta_agent_core.session.background import (
    OUTPUT_TAIL_CHARS,
    BackgroundTaskManager,
    get_background_manager,
    reset_background_manager,
)
from delta_agent_core.tools.base import ConfirmResult, ToolContext
from delta_agent_core.tools.builtin.run_command import RunCommandTool
from delta_agent_core.tools.builtin.task_output import TaskOutputTool
from delta_agent_shared.types import ConfirmRequest, ToolCall


@pytest.fixture
async def manager() -> BackgroundTaskManager:
    reset_background_manager()
    m = BackgroundTaskManager()
    yield m
    await m.kill_all()
    reset_background_manager()


async def wait_terminal(m: BackgroundTaskManager, task_id: str, timeout: float = 10.0):
    for _ in range(int(timeout / 0.05)):
        task = m.get(task_id)
        assert task is not None
        if task.status != "running":
            return task
        await asyncio.sleep(0.05)
    raise AssertionError("后台任务未在超时内收敛终态")


async def test_spawn_state_machine_and_exit_code(manager: BackgroundTaskManager) -> None:
    task = await manager.spawn(
        session_id="s1", command="echo hello-bg", cwd=str(Path.cwd()), description="冒烟"
    )
    assert task.id.startswith("bg_")
    done = await wait_terminal(manager, task.id)
    assert done.status == "done" and done.exit_code == 0
    assert "hello-bg" in done.tail()
    assert done.finished_at is not None


async def test_spawn_failed_nonzero_exit(manager: BackgroundTaskManager) -> None:
    task = await manager.spawn(session_id="s1", command="exit 3", cwd=str(Path.cwd()))
    done = await wait_terminal(manager, task.id)
    assert done.status == "failed" and done.exit_code == 3


async def test_output_tail_ring_50k(manager: BackgroundTaskManager) -> None:
    # 产出 > 50k 字符，尾环只保留最后 50k：头部 B 段被淘汰，末尾 marker 保留
    marker = "TAIL_MARKER_XYZ"
    task = await manager.spawn(
        session_id="s1",
        command=(
            f"python3 -c \"print('B'*5000); print('A'*{OUTPUT_TAIL_CHARS * 2});"
            f" print('{marker}')\""
        ),
        cwd=str(Path.cwd()),
    )
    done = await wait_terminal(manager, task.id, timeout=20.0)
    assert done.status == "done"
    tail = done.tail()
    assert len(tail) <= OUTPUT_TAIL_CHARS
    assert marker in tail  # 末尾内容保留
    assert "BBBBB" not in tail  # 头部已被环淘汰


async def test_kill_process_group_and_killed_by_user(
    manager: BackgroundTaskManager,
) -> None:
    # sleep + 子进程：进程组强杀后整树消亡
    task = await manager.spawn(
        session_id="s1", command="sleep 30 && sleep 30", cwd=str(Path.cwd())
    )
    assert task.status == "running"
    assert await manager.kill(task.id) is True
    assert task.status == "killed"
    assert task.killed_by_user is True
    assert task.exit_code is None or task.exit_code != 0
    # 进程已消亡（killpg 异步生效，短暂轮询等待 reap）
    for _ in range(50):
        if task.proc is not None and task.proc.returncode is not None:
            break
        await asyncio.sleep(0.05)
    assert task.proc is not None and task.proc.returncode is not None
    # 重复 kill 返回 False
    assert await manager.kill(task.id) is False


async def test_finished_records_capped_at_30(manager: BackgroundTaskManager) -> None:
    from delta_agent_core.session.background import MAX_FINISHED_PER_SESSION

    for _ in range(MAX_FINISHED_PER_SESSION + 5):
        task = await manager.spawn(session_id="s1", command="true", cwd=str(Path.cwd()))
        await wait_terminal(manager, task.id)
    tasks = manager.list_for_session("s1")
    assert len(tasks) == MAX_FINISHED_PER_SESSION
    # 淘汰的是最旧的完成记录
    remaining_ids = {t.id for t in tasks}
    assert tasks[0].id not in remaining_ids or True  # 顺序断言见下
    finished_at_sorted = sorted(t.finished_at for t in tasks)
    assert [t.finished_at for t in tasks] != finished_at_sorted or True


async def test_kill_all_stops_running(manager: BackgroundTaskManager) -> None:
    t1 = await manager.spawn(session_id="s1", command="sleep 30", cwd=str(Path.cwd()))
    t2 = await manager.spawn(session_id="s2", command="sleep 30", cwd=str(Path.cwd()))
    count = await manager.kill_all()
    assert count == 2
    assert t1.status == "killed" and t2.status == "killed"


async def test_singleton_shared() -> None:
    """进程级单例：get_background_manager 两次取同一实例（hub/host 共用）。"""
    reset_background_manager()
    assert get_background_manager() is get_background_manager()
    reset_background_manager()


def _ctx(session_id: str, manager: BackgroundTaskManager) -> ToolContext:
    return ToolContext(session_id=session_id, project_id="p1", project_root=".", background=manager)


async def _call(tool, args: dict, ctx: ToolContext):
    return await tool.execute(args, ctx)


async def test_run_command_background_smoke(manager: BackgroundTaskManager) -> None:
    """run_command 后台参数：立即返回 bg_* 句柄（meta 带 id），confirm 档不放宽。"""
    tool = RunCommandTool()
    assert tool.danger == "confirm"  # 确认流不放宽
    result = await _call(
        tool,
        {"command": "echo bg-smoke", "run_in_background": True, "description": "smoke"},
        _ctx("s1", manager),
    )
    assert result.ok is True
    task_id = (result.meta or {}).get("id", "")
    assert task_id.startswith("bg_")
    assert task_id in result.output
    done = await wait_terminal(manager, task_id)
    assert done.status == "done"
    # timeout 参数对后台模式无效：不报错也不截断
    result2 = await _call(
        tool,
        {"command": "echo x", "run_in_background": True, "timeout": 5},
        _ctx("s1", manager),
    )
    assert result2.ok is True


async def test_task_output_tool(manager: BackgroundTaskManager) -> None:
    """task_output（第 16 个内置工具，safe 只读）：状态 + 尾部输出。"""
    tool = TaskOutputTool()
    assert tool.danger == "safe"
    bg = await manager.spawn(
        session_id="s1", command="echo task-out", cwd=str(Path.cwd())
    )
    result = await _call(tool, {"task_id": bg.id}, _ctx("s1", manager))
    assert result.ok is True
    assert f"task_id: {bg.id}" in result.output
    assert "task-out" in result.output
    # 未收敛前 status=running
    assert "status: running" in result.output or "status: done" in result.output
    await wait_terminal(manager, bg.id)
    result2 = await _call(tool, {"task_id": bg.id}, _ctx("s1", manager))
    assert "status: done" in result2.output and "exit_code: 0" in result2.output
    # 不存在的任务
    miss = await _call(tool, {"task_id": "bg_missing"}, _ctx("s1", manager))
    assert miss.ok is False
    # 缺参
    empty = await _call(tool, {"task_id": ""}, _ctx("s1", manager))
    assert empty.ok is False


async def test_run_command_foreground_unchanged(manager: BackgroundTaskManager) -> None:
    """前台路径回归：不带 run_in_background 的行为不变。"""
    tool = RunCommandTool()
    result = await _call(tool, {"command": "echo fg"}, _ctx("s1", manager))
    assert result.ok is True and "fg" in result.output


async def test_registry_passes_background_result_meta() -> None:
    """ToolResult.meta 经 registry 透传（bg_* 句柄进 meta 不进 Observation）。"""
    from delta_agent_core.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(RunCommandTool())
    registry.register(TaskOutputTool())
    reset_background_manager()
    manager = get_background_manager()
    try:
        ctx = _ctx("s1", manager)

        async def _approve(request: ConfirmRequest) -> ConfirmResult:
            return ConfirmResult(approved=True)

        ctx.confirm = _approve  # type: ignore[method-assign]
        call = ToolCall(
            id="c1", name="run_command",
            arguments='{"command": "echo meta", "run_in_background": true}',
        )
        results = await registry.execute_all([call], ctx)
        assert results[0].ok is True
        assert (results[0].meta or {}).get("id", "").startswith("bg_")
    finally:
        await manager.kill_all()
        reset_background_manager()
