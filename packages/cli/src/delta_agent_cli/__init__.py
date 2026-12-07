"""delta-agent-cli —— 命令 ``delta-py`` 入口包。

本包的「cli」指的是 Typer + Rich 的终端入口（chat/resume/models 等命令属 T05），
不是 headless 完整协议（P1-06 属 T08）。依赖方向：cli → core → shared。
"""