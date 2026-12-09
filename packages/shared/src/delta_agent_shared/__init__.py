"""delta-agent-shared —— 跨包类型/事件/协议（依赖方向最底层，不依赖任何兄弟包）。

本包的「shared」指的是 CLI / core / host 三方共用的协议契约（事件模型、基础类型、
配置路径约定、错误分层），不是通用工具函数库。
"""

from .config import DIR_NAME, FILES, ConfigDirs
from .errors import (
    EXIT_BUDGET_EXHAUSTED,
    EXIT_ENGINE_FATAL,
    EXIT_GENERIC_ERROR,
    EXIT_INTERRUPTED,
    EXIT_MAX_TURNS,
    EXIT_OK,
    BudgetExceededError,
    DeltaError,
    ProviderError,
    SandboxError,
    StorageError,
    ToolError,
)
from .events import AgentEvent, StreamEvent
from .types import (
    AgentError,
    ConfirmRequest,
    EngineMode,
    GenParams,
    ImageAttachment,
    Message,
    ModelInfo,
    RunContext,
    SessionKind,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
    UsageSummary,
)

__all__ = [
    "DIR_NAME",
    "FILES",
    "EXIT_BUDGET_EXHAUSTED",
    "EXIT_ENGINE_FATAL",
    "EXIT_GENERIC_ERROR",
    "EXIT_INTERRUPTED",
    "EXIT_MAX_TURNS",
    "EXIT_OK",
    "AgentError",
    "AgentEvent",
    "BudgetExceededError",
    "ConfigDirs",
    "ConfirmRequest",
    "DeltaError",
    "EXIT_GENERIC_ERROR",
    "EXIT_OK",
    "EngineMode",
    "GenParams",
    "ImageAttachment",
    "Message",
    "ModelInfo",
    "ProviderError",
    "RunContext",
    "SandboxError",
    "SessionKind",
    "StorageError",
    "StreamEvent",
    "ToolCall",
    "ToolError",
    "ToolResult",
    "ToolSpec",
    "Usage",
    "UsageSummary",
]