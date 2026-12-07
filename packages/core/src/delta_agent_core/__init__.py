"""delta-agent-core —— Agent 核心（engine/llm/providers/tools/session 等）。

本包的「core」指的是与入口无关的 Agent 内核（不感知 CLI 与 Web），
不是共享协议层（协议类型在 delta-agent-shared）。依赖方向：core → shared。

M1 各模块由 T02–T05 逐任务落地；当前为骨架占位。
"""