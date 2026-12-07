"""内置工具共享常量与助手（list_dir / glob_search / grep_search / 数值参数共用）。"""

from __future__ import annotations

import re
from typing import Any

#: 目录遍历时跳过（列出但不深入）的目录名，对齐 TS IGNORED_DIRS
IGNORED_DIRS: frozenset[str] = frozenset({
    "node_modules", ".git", "dist", "build", "coverage", ".turbo",
    "__pycache__", ".venv", "venv", ".next", ".cache",
})


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """最小 glob 翻译：``**`` → 任意层级、``*`` → 单段、``?`` → 单字符。"""
    parts: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if i + 1 < len(pattern) and pattern[i + 1] == "*":
                parts.append(".*")
                i += 1
                if i + 1 < len(pattern) and pattern[i + 1] == "/":
                    i += 1
            else:
                parts.append("[^/]*")
        elif c == "?":
            parts.append("[^/]")
        else:
            parts.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(parts) + "$")


def coerce_int(value: Any, default: int) -> int:
    """数值参数宽容转换：非数字/None 一律取默认（避免 int() 抛 ValueError 走 crash 兜底）。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
