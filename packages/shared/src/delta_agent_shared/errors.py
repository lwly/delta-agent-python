"""错误分层与 CLI 退出码契约。

本模块的「错误」指的是可抛异常分层（DeltaError 及子类），**不是**事件载荷中的
``AgentError`` 数据模型（见 ``types.py``）。工具失败不抛出中断主循环，而是封装为
``ToolResult(ok=False)`` 作为 Observation 回喂（对齐 TS 版自愈策略）。

退出码：骨架期（T01/T05）仅使用 0（成功）/ 1（一般错误）；2–5 的精确语义属
P1-06（T08），实施前需对照 TS 版 prd-f29（设计文档 N5）。下方 2–5 常量为占位，
参考口径来自 TS 版 F-29（0 成功 / 1 配置 / 2 引擎致命 / 3 轮次 / 4 预算 / 5 SIGINT）。
"""

from __future__ import annotations


class DeltaError(Exception):
    """所有业务异常的基类。``code`` 为 snake_case 稳定错误码。"""

    code: str = "delta_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ProviderError(DeltaError):
    """LLM Provider 层错误（网络/鉴权/流解析等）。"""

    code = "provider_error"


class ToolError(DeltaError):
    """工具执行错误。引擎捕获后回喂 Observation，不中断主循环。"""

    code = "tool_error"


class SandboxError(DeltaError):
    """路径沙箱/命令白名单拒绝（逃逸防护）。"""

    code = "sandbox_error"


class BudgetExceededError(DeltaError):
    """会话预算（tokens/成本）耗尽。"""

    code = "budget_exceeded"


class StorageError(DeltaError):
    """SQLite 存储/迁移错误。"""

    code = "storage_error"


# ── CLI 退出码契约（骨架期仅 0/1 生效）─────────────────────────────────────
EXIT_OK = 0
EXIT_GENERIC_ERROR = 1
# 2–5 为占位常量：语义待 T08/P1-06 对照 TS 版 prd-f29 拍板（N5），骨架期不使用。
EXIT_ENGINE_FATAL = 2
EXIT_MAX_TURNS = 3
EXIT_BUDGET_EXHAUSTED = 4
EXIT_INTERRUPTED = 5