"""行级 diff 计算与上下文折叠（T15，P1-19）。

本模块的「diff」指的是 before/after 文本的结构化行级差异（LCS 对齐），
不是工具输出的原始文本判断（``looks_like_diff`` 属 CLI 渲染层）。

约定（决策口径）：

- ``diff_lines`` 用自实现 LCS（禁 difflib.SequenceMatcher：其 replace 块会把
  「改 1 行」拆成删+加的错位对齐，且不被规格认可）；
- ``compact_diff`` 折叠阈值 40 行：未变更连续段 **>40 行** 才折叠为前后各
  ``context``（默认 2）行 + skip 标记行；≤40 行的未变更段整体保留（「40 行 ±2」）；
- 大文件（>2000 行）的静默降级不在本层——由 CLI diff_view 在取快照时截停。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DiffKind = Literal["same", "add", "del", "skip"]

_SKIP_MARK_FMT = "…… 省略 {n} 行 ……"


@dataclass(frozen=True)
class DiffLine:
    """单行差异：kind=text 三类 + skip（折叠标记，text 为人类可读省略提示）。"""

    kind: DiffKind
    text: str


def _lcs_table(a: list[str], b: list[str]) -> list[list[int]]:
    """经典 DP LCS 长度表（O(len(a)*len(b)) 内存，调用方已限 2000 行内）。"""
    m, n = len(a), len(b)
    table = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        row = table[i]
        below = table[i + 1]
        for j in range(n - 1, -1, -1):
            if a[i] == b[j]:
                row[j] = below[j + 1] + 1
            else:
                row[j] = max(below[j], row[j + 1])
    return table


def diff_lines(before: str, after: str) -> list[DiffLine]:
    """before/after 文本 → 行级差异序列（same/add/del，LCS 对齐保持稳定次序）。"""
    a = before.splitlines()
    b = after.splitlines()
    table = _lcs_table(a, b)
    out: list[DiffLine] = []
    i, j = 0, 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            out.append(DiffLine("same", a[i]))
            i += 1
            j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            out.append(DiffLine("del", a[i]))
            i += 1
        else:
            out.append(DiffLine("add", b[j]))
            j += 1
    out.extend(DiffLine("del", line) for line in a[i:])
    out.extend(DiffLine("add", line) for line in b[j:])
    return out


def compact_diff(lines: list[DiffLine], *, context: int = 2, fold_over: int = 40) -> list[DiffLine]:
    """把未变更连续段 > ``fold_over`` 行折叠为前后各 ``context`` 行 + skip 标记。

    changed 行两侧 ``context`` 行永远保留；未变更段 ≤ ``fold_over`` 行整体保留。
    ``context``/``fold_over`` 必须非负（负值属调用方 bug，直接 ValueError）。
    """
    if context < 0 or fold_over < 0:
        raise ValueError("context/fold_over 必须非负")
    n = len(lines)
    # 未变更段区间 [start, end)（纯 same 段）；变更行（add/del）永远保留
    keep = [ln.kind != "same" for ln in lines]
    start = 0
    while start < n:
        if lines[start].kind != "same":
            start += 1
            continue
        end = start
        while end < n and lines[end].kind == "same":
            end += 1
        run = end - start
        if run <= fold_over:
            for k in range(start, end):
                keep[k] = True
        else:
            for k in range(start, min(start + context, end)):
                keep[k] = True
            for k in range(max(start, end - context), end):
                keep[k] = True
        start = end

    out: list[DiffLine] = []
    k = 0
    while k < n:
        if keep[k]:
            out.append(lines[k])
            k += 1
            continue
        gap_start = k
        while k < n and not keep[k]:
            k += 1
        out.append(DiffLine("skip", _SKIP_MARK_FMT.format(n=k - gap_start)))
    return out


__all__ = ["DiffKind", "DiffLine", "compact_diff", "diff_lines"]
