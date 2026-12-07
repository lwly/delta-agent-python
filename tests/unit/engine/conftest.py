"""tests/unit/engine 共享夹具：Mock LLM 脚本化剧情 + 桩工具。

MockProvider 的场景语义对齐设计文档 §7-6（正常文本终止 / 工具调用 / 工具失败
自愈 / 预算耗尽 / 死循环 / 可重试错误），是单测层脚本化响应，不是 E2E 的
DELTA_FAKE_PROVIDER 机制（后者属 T05 CLI E2E）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from delta_agent_core.context.budget import BudgetManager
from delta_agent_core.context.compressor import ContextCompressor
from delta_agent_core.engine import RunInput
from delta_agent_core.engine.multi_agent import MultiAgentEngine
from delta_agent_core.engine.plan_execute import PlanExecuteEngine
from delta_agent_core.engine.react import ReactEngine
from delta_agent_core.llm.provider import ChatRequest, LLMProvider, estimate_tokens_of
from delta_agent_core.prompts.assembler import PromptAssembler
from delta_agent_core.session.store import SessionStore
from delta_agent_core.session.tasks import PlanTaskStore
from delta_agent_core.tools.base import AgentTool, ToolContext, fail, ok
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared import Message, ModelInfo, RunContext, StreamEvent


class EchoTool(AgentTool):
    name = "echo"
    description = "回显输入文本（测试桩工具）"
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "回显内容"}},
        "required": ["text"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext):
        return ok(f"echo: {args.get('text', '')}")


class FailTool(AgentTool):
    name = "fail_tool"
    description = "总是失败的工具（测试桩工具）"
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "任意输入"}},
        "required": ["text"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext):
        return fail("模拟失败：目标文件不存在")


class MockProvider(LLMProvider):
    """脚本化 Mock LLM：按序弹出剧情（``loop=True`` 时末尾剧情循环）。"""

    provider_id = "mock"

    def __init__(
        self, scenes: list[list[StreamEvent]] | None = None, *, loop: bool = False
    ) -> None:
        self.scenes = scenes or []
        self.loop = loop
        self.calls: list[ChatRequest] = []

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.calls.append(req)
        if not self.scenes:
            scene: list[StreamEvent] = [
                StreamEvent(type="text_delta", text="（无剧情默认回复）")
            ]
        elif self.loop:
            scene = self.scenes[-1]
        else:
            scene = self.scenes.pop(0)
        for ev in scene:
            yield ev

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(id="mock-model", context_window=128_000)]

    def estimate_tokens(self, messages: list[Message]) -> int:
        return estimate_tokens_of(messages)


def text_end_scene(
    text: str = "任务完成。", *, input_tokens: int = 120, output_tokens: int = 30
) -> list[StreamEvent]:
    """纯文本终止剧情。"""
    return [
        StreamEvent(type="text_delta", text=text),
        StreamEvent(type="usage", input_tokens=input_tokens, output_tokens=output_tokens),
        StreamEvent(type="done"),
    ]


def tool_scene(
    name: str = "echo",
    args: str = '{"text": "你好"}',
    *,
    call_id: str = "c1",
    input_tokens: int = 100,
    output_tokens: int = 20,
) -> list[StreamEvent]:
    """一次工具调用剧情（分片 delta + done 收敛）。"""
    return [
        StreamEvent(type="tool_call_delta", index=0, id=call_id, name=name, args_delta=args),
        StreamEvent(type="tool_call_done", index=0, id=call_id, name=name),
        StreamEvent(type="usage", input_tokens=input_tokens, output_tokens=output_tokens),
        StreamEvent(type="done"),
    ]


def error_scene(message: str = "上游过载", *, retriable: bool = True) -> list[StreamEvent]:
    return [StreamEvent(type="error", message=message, retriable=retriable)]


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(EchoTool())
    reg.register(FailTool())
    return reg


@pytest.fixture
def assembler() -> PromptAssembler:
    return PromptAssembler()


@pytest.fixture
def mock_provider() -> type[MockProvider]:
    return MockProvider


@pytest.fixture
def scenes() -> SimpleNamespace:
    """剧情工厂集合。"""
    return SimpleNamespace(text_end=text_end_scene, tool=tool_scene, error=error_scene)


@pytest.fixture
def make_engine(registry: ToolRegistry, assembler: PromptAssembler) -> Callable[..., ReactEngine]:
    """引擎工厂：默认注入大窗口压缩器（不触发压缩）。"""

    def _make(
        provider: MockProvider,
        *,
        budget: BudgetManager | None = None,
        compressor: ContextCompressor | None = None,
        **kwargs: Any,
    ) -> ReactEngine:
        return ReactEngine(
            provider=provider,
            registry=registry,
            assembler=assembler,
            budget=budget or BudgetManager(),
            compressor=compressor or ContextCompressor(window_tokens=10_000_000),
            **kwargs,
        )

    return _make


@pytest.fixture
def run_input() -> Callable[[str], RunInput]:
    return lambda text: RunInput(text=text)


@pytest.fixture
def hub_with_react(
    make_engine: Callable[..., ReactEngine],
    mock_provider: type[MockProvider],
    scenes: SimpleNamespace,
) -> tuple[Any, MockProvider]:
    from delta_agent_core.engine import EngineHub

    provider = MockProvider([scenes.text_end("hub ok")])
    hub = EngineHub()
    hub.register("react", make_engine(provider))
    return hub, provider


# ── T07：Plan/Multi-Agent 夹具 ────────────────────────────────────────────────


@pytest.fixture
async def tasks_store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    """真实文件会话库（tasks 表外键需要 sessions 行）。"""
    store = await SessionStore.create(tmp_path / "t.db")
    project = await store.create_project("demo", str(tmp_path / "proj"))
    session = await store.create_session(project.id, title="t07")
    store.fixture_ids = (project.id, session.id)  # type: ignore[attr-defined]
    yield store
    await store.close()


@pytest.fixture
def tasks(tasks_store: SessionStore) -> PlanTaskStore:
    return PlanTaskStore(tasks_store.conn)


@pytest.fixture
def plan_ctx(tasks_store: SessionStore) -> Callable[[], RunContext]:
    """RunContext 工厂：session_id 与 tasks_store 对齐（tasks 表外键约束）。"""
    project_id, session_id = tasks_store.fixture_ids  # type: ignore[attr-defined]

    def _make(mode: str = "plan_execute") -> RunContext:
        return RunContext(session_id=session_id, project_id=project_id, mode=mode)  # type: ignore[arg-type]

    return _make


def _make_plan_like(
    engine_cls: type,
    provider: MockProvider,
    tasks: PlanTaskStore,
    registry: ToolRegistry,
    assembler: PromptAssembler,
    *,
    budget: BudgetManager | None = None,
    compressor: ContextCompressor | None = None,
    **kwargs: Any,
) -> Any:
    return engine_cls(
        provider=provider,
        registry=registry,
        assembler=assembler,
        budget=budget or BudgetManager(),
        compressor=compressor or ContextCompressor(window_tokens=10_000_000),
        tasks=tasks,
        **kwargs,
    )


@pytest.fixture
def make_plan_engine(
    tasks: PlanTaskStore, registry: ToolRegistry, assembler: PromptAssembler
) -> Callable[..., Any]:
    def _make(provider: MockProvider, **kwargs: Any) -> Any:
        return _make_plan_like(PlanExecuteEngine, provider, tasks, registry, assembler, **kwargs)

    return _make


@pytest.fixture
def make_multi_engine(
    tasks: PlanTaskStore, registry: ToolRegistry, assembler: PromptAssembler
) -> Callable[..., Any]:
    def _make(provider: MockProvider, **kwargs: Any) -> Any:
        return _make_plan_like(MultiAgentEngine, provider, tasks, registry, assembler, **kwargs)

    return _make


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    """收集异步生成器全部事件。"""
    return [event async for event in gen]
