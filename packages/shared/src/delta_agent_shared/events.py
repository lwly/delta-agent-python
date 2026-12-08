"""统一事件模型（pydantic v2）。

本模块的「事件」指的是引擎 → CLI/host 的 AgentEvent 与 Provider → 引擎的
StreamEvent 两级协议，不是日志或内部调试信号。事件 type 集合以
``docs/tasks-qoder-handoff.md`` §1.5 为准，**禁止私加事件类型**（新增先回写设计文档）。

字段语义与 TS 版 ``packages/shared/src/index.ts`` 逐一对应；命名以交接文档
T01 实现基准为准。序列化统一 ``model_dump(by_alias=True)``（camelCase 别名）。
"""

from __future__ import annotations

from typing import Literal

from .types import AgentError, CamelModel, ConfirmRequest, ToolCall, ToolResult, UsageSummary


class StreamEvent(CamelModel):
    """Provider 流式归一化事件（厂商 SSE → 统一形态，T02 消费/产出）。"""

    type: Literal[
        "text_delta",
        "thinking_delta",
        "tool_call_delta",
        "tool_call_done",
        "usage",
        "done",
        "error",
    ]
    text: str | None = None
    index: int | None = None
    id: str | None = None
    name: str | None = None
    args_delta: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    message: str | None = None
    retriable: bool | None = None


class AgentEvent(CamelModel):
    """引擎 → CLI/host 事件（M1 子集；Plan/Multi-Agent 事件属 T07，届时先回写设计文档）。"""

    type: Literal[
        "text_delta",
        "thinking_delta",
        "tool_call_start",
        "tool_result",
        "confirm_request",
        "budget_warning",
        "compact_start",
        "compact_done",
        "usage_summary",
        "error",
        "done",
    ]
    turn: int | None = None
    text: str | None = None
    call: ToolCall | None = None
    result: ToolResult | None = None
    ms: int | None = None
    request: ConfirmRequest | None = None
    used_pct: float | None = None
    #: 预算分级告警级别（budget_warning 专属，T13：50/80/100；TS 版用独立
    #: budget_alert 事件承载，Python 版按事件模型红线复用本事件不新增类型）
    level: str | None = None
    before_tokens: int | None = None
    after_tokens: int | None = None
    usage: UsageSummary | None = None
    error: AgentError | None = None