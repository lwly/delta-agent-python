"""EngineHub：按 EngineMode 分派（T04 骨架，对齐 TS server/hub.ts 分派语义）。

本模块的「分派」指的是 EngineMode → 引擎实例的路由，不是会话级扇出
（那是 M3 的 SessionHub，见设计文档 T07）。M1 仅注册 react 一路；
plan_execute / multi_agent 返回明确「未实现」错误（T07 交付）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from delta_agent_shared import AgentEvent, DeltaError, EngineMode, RunContext

from .base import AgentEngine, RunInput

#: 未实现模式的稳定错误码（T07 实现后移除对应分支）
ENGINE_NOT_IMPLEMENTED = "engine_not_implemented"


class EngineHub:
    """引擎注册表 + 分派入口。"""

    def __init__(self) -> None:
        self._engines: dict[EngineMode, AgentEngine] = {}

    def register(self, mode: EngineMode, engine: AgentEngine) -> None:
        self._engines[mode] = engine

    def dispatch(
        self, mode: EngineMode, input: RunInput, ctx: RunContext
    ) -> AsyncIterator[AgentEvent]:
        engine = self._engines.get(mode)
        if engine is None:
            raise DeltaError(
                f"引擎模式 {mode} 未实现（M1 仅支持 react；plan_execute/multi_agent 属 T07）",
                code=ENGINE_NOT_IMPLEMENTED,
            )
        return engine.run(input, ctx)
