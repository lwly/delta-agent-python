"""server（T07）：M3 起会话库收口层——SessionHub + 供 host 消费的只读出口。

本目录的「server」指的是 core 内供 host（Web 进程）消费的会话编出入口，
不是 HTTP 服务器实现（FastAPI 装配属 T08 的 host 包）。
"""

from .hub import SessionHub

__all__ = ["SessionHub"]
