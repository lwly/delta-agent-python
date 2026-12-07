"""模式提示词段（对齐 TS engine/mode-prompt.ts）。

本模块的「模式段」指的是按 EngineMode 追加到 SystemPrompt 末尾的执行方式说明，
不是七层提示词的某一层（层定义见 ``prompts/layers.py``）。M1 仅实现 react 段，
plan_execute / multi_agent 为占位文案（对应引擎属 T07，EngineHub 会先行拒绝）。
"""

from __future__ import annotations

from delta_agent_shared import EngineMode

MODE_PROMPTS: dict[EngineMode, str] = {
    "react": (
        "当前执行模式：ReAct。\n"
        "- 每轮循环：思考（可输出 thinking/文本）→ 行动（调用工具）→ 观察结果（工具结果回喂）。\n"
        "- 需要外部信息或副作用时必须通过工具完成，不要臆造文件内容或命令结果。\n"
        "- 可以在同一轮并行发起多个相互独立的工具调用；有依赖关系时串行。\n"
        "- 工具失败时不要重复原样重试：阅读错误信息、调整参数或换方案后再试。\n"
        "- 任务完成后用文本给出结论，停止调用工具。"
    ),
    # 占位：对应引擎属 T07（P0-10/P0-11），EngineHub 在 M1 直接拒绝这两种模式
    "plan_execute": "当前执行模式：Plan-and-Execute（T07 实现，本段为占位）。",
    "multi_agent": "当前执行模式：Multi-Agent（T07 实现，本段为占位）。",
}


def mode_prompt_segment(mode: EngineMode) -> str:
    """返回模式提示词段（追加在 L1–L7 之后）。"""
    return MODE_PROMPTS[mode]
