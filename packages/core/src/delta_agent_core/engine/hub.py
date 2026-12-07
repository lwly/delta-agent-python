"""EngineHub：按 EngineMode 分派（对齐 TS server/hub.ts 分派语义）。

本模块的「分派」指的是 EngineMode → 引擎实例的路由，不是会话级事件扇出
（那是 SessionHub，见 ``server/hub.py``）。M3 起三模式引擎全部注册
（SessionService 装配），未注册的模式仍返回明确错误。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from delta_agent_shared import AgentEvent, DeltaError, EngineMode, RunContext

from .base import AgentEngine, RunInput

#: 未注册模式的稳定错误码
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
            raise DeltaError(f"引擎模式 {mode} 未注册", code=ENGINE_NOT_IMPLEMENTED)
        return engine.run(input, ctx)
