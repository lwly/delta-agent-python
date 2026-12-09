"""diff 子包（T15，P1-19）：行级差异计算与上下文折叠。"""

from .lines import DiffKind, DiffLine, compact_diff, diff_lines

__all__ = ["DiffKind", "DiffLine", "compact_diff", "diff_lines"]
