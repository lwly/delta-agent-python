"""delta-agent-host —— serve 运行时（FastAPI + sse-starlette，M4/T08 落地）。

本包的「host」指的是纯本地 127.0.0.1 的 Web 服务运行时，不是 Agent 内核
（内核在 delta-agent-core）。依赖方向：host → core → shared。当前为骨架占位。
"""