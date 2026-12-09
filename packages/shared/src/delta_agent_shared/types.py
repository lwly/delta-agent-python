"""跨包基础类型（pydantic v2）。

本模块的「类型」指的是 CLI / core / host 三方共用的协议数据结构（消息、工具调用、
用量、运行上下文等），不是 core 内部的领域模型（ProviderConfig、AgentTool 等属 core）。

字段语义与 TS 版 ``packages/shared/src/index.ts`` 逐一对应；Python 字段命名以
``docs/tasks-qoder-handoff.md`` T01 实现基准为准（如 ``ToolCall.arguments`` 对应
TS ``argsJson``、``ToolResult.output`` 对应 TS ``content``）。序列化统一
``model_dump(by_alias=True)``，别名为 camelCase（与 TS 线上 JSON 风格一致）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

EngineMode = Literal["react", "plan_execute", "multi_agent"]
"""执行模式。外部 CLI 传参可用 react / plan-execute / multi-agent（入口层转换）。"""

SessionKind = Literal["interactive", "headless", "cron", "router"]
"""会话种类：交互式 REPL / headless 单发 / 定时任务 / 委派 Router（T10，P1-16）。"""


class CamelModel(BaseModel):
    """统一序列化基类：camelCase 别名 + 允许按字段名填充。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class ToolCall(CamelModel):
    """一次工具调用请求（TS: ToolCall）。``arguments`` 为原始 JSON 字符串。"""

    id: str
    name: str
    arguments: str


class ToolResult(CamelModel):
    """工具执行结果（TS: ToolResult）。``output`` 即回喂模型的 Observation 文本。

    ``meta`` 为结构化旁路载荷（T10 F-54：run_command 后台模式经此回带
    ``{"id": "bg_*"}`` 句柄），不进 Observation 正文。
    """

    call_id: str
    ok: bool
    output: str
    error: str | None = None
    meta: dict[str, Any] | None = None


class ImageAttachment(CamelModel):
    """单张图片附件（T14 P1-21 F-25）。

    ``data_b64`` 为不含 ``data:`` 前缀的纯 base64；``media_type`` 以魔数嗅探
    结果为准（不信任扩展名）。``width``/``height`` 在加载时可解析出则填充，
    供 token 计价「封顶面积/750」使用（无尺寸走字节退化估算）。
    """

    media_type: str
    data_b64: str
    width: int | None = None
    height: int | None = None


class Message(CamelModel):
    """一条会话消息（TS: ChatMessage 的 M1 子集）。

    ``tool_calls`` / ``tool_call_id`` 为可选扩展位，语义对齐 TS 版
    assistant.toolCalls 与 tool.toolCallId，供引擎 Observation 回喂使用。
    ``images`` 为 user 消息图片附件（T14 P1-21）：随整条消息 JSON 落
    messages.content_json，无 schema 迁移。
    """

    role: str
    content: str
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    images: list[ImageAttachment] | None = None


class Usage(CamelModel):
    """单次 LLM 调用用量（TS: Usage）。"""

    input_tokens: int
    output_tokens: int
    cost_usd: float | None = None


class UsageSummary(CamelModel):
    """会话级累计用量（done / usage_summary 事件载荷）。"""

    input_tokens: int
    output_tokens: int
    cost: float


class RunContext(CamelModel):
    """一次引擎运行的上下文标识与上限。"""

    session_id: str
    project_id: str
    mode: EngineMode
    max_turns: int = 50


class ToolSpec(CamelModel):
    """工具声明（TS: ToolDefinition），供 Provider tools 参数序列化。"""

    name: str
    description: str
    parameters: dict[str, Any]


class GenParams(CamelModel):
    """生成参数（TS: ChatRequest.maxTokens / temperature 的归一化）。"""

    max_tokens: int | None = None
    temperature: float | None = None


class ModelInfo(CamelModel):
    """Provider 可用模型描述（list_models / 连通性测试消费）。"""

    id: str
    display_name: str | None = None
    context_window: int | None = None


class AgentError(CamelModel):
    """事件载荷中的错误描述（TS: AgentError 的结构化形态）。

    注意：这是 pydantic 数据模型，不是异常；可抛异常分层见 ``errors.py``。
    """

    message: str
    retriable: bool = False
    fatal: bool = False


class ConfirmRequest(CamelModel):
    """确认请求载荷（TS: ConfirmRequest 的 M1 子集；沙箱徽标等属后续里程碑）。"""

    id: str
    tool: str
    args: dict[str, Any]
    reason: str