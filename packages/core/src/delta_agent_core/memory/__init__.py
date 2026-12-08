"""三层记忆包：store（统一存储与管线）+ L1/L2/L3 层适配（T08，P1-02）。

本包的「记忆」指的是持久化在 memories 表的跨 run 记忆条目，不是会话消息、
也不是提示词层本身（注入点在 prompts/layers.py 的 L6 Memory 层）。
"""

from .l1 import Layer1Memory
from .l2 import Layer2Memory
from .l3 import Layer3Memory
from .store import DEFAULT_QUOTA, USER_SCOPE, MemoryEntry, MemoryStore

__all__ = [
    "DEFAULT_QUOTA",
    "USER_SCOPE",
    "Layer1Memory",
    "Layer2Memory",
    "Layer3Memory",
    "MemoryEntry",
    "MemoryStore",
]
