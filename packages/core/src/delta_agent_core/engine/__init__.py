"""执行引擎（T04/T07）：三模式引擎 + EngineHub 分派 + 模式提示词段。"""

from .base import AgentEngine, RunInput
from .hub import EngineHub
from .mode_prompt import MODE_PROMPTS, mode_prompt_segment
from .multi_agent import MultiAgentEngine
from .plan_execute import PlanExecuteEngine
from .react import ReactEngine

__all__ = [
    "MODE_PROMPTS",
    "AgentEngine",
    "EngineHub",
    "MultiAgentEngine",
    "PlanExecuteEngine",
    "ReactEngine",
    "RunInput",
    "mode_prompt_segment",
]
