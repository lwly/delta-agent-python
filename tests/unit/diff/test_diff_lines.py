"""diff 行级计算与折叠单测（T15，P1-19；8 例口径 + 折叠边界）。"""

from __future__ import annotations

import pytest

from delta_agent_core.diff import DiffLine, compact_diff, diff_lines


def kinds(lines: list[DiffLine]) -> list[str]:
    return [ln.kind for ln in lines]


def texts(lines: list[DiffLine]) -> list[str]:
    return [ln.text for ln in lines]


# ── diff_lines：LCS 对齐 ───────────────────────────────────────────────────────

def test_empty_before_all_add() -> None:
    lines = diff_lines("", "a\nb")
    assert kinds(lines) == ["add", "add"]
    assert texts(lines) == ["a", "b"]


def test_empty_after_all_del() -> None:
    lines = diff_lines("a\nb", "")
    assert kinds(lines) == ["del", "del"]
    assert texts(lines) == ["a", "b"]


def test_identical_all_same() -> None:
    lines = diff_lines("x\ny\nz", "x\ny\nz")
    assert kinds(lines) == ["same", "same", "same"]
    assert texts(lines) == ["x", "y", "z"]


def test_single_insert_middle() -> None:
    lines = diff_lines("a\nc", "a\nb\nc")
    assert kinds(lines) == ["same", "add", "same"]
    assert texts(lines) == ["a", "b", "c"]


def test_single_delete_middle() -> None:
    lines = diff_lines("a\nb\nc", "a\nc")
    assert kinds(lines) == ["same", "del", "same"]
    assert texts(lines) == ["a", "b", "c"]


def test_replace_is_del_then_add() -> None:
    lines = diff_lines("a\nold\nb", "a\nnew\nb")
    assert kinds(lines) == ["same", "del", "add", "same"]
    assert texts(lines) == ["a", "old", "new", "b"]


def test_lcs_keeps_common_subsequence_stable() -> None:
    """交错场景：公共子序列保持原次序，不出现错位配对。"""
    before = "l1\nA\nl2\nB\nl3"
    after = "A\nX\nB"
    lines = diff_lines(before, after)
    assert kinds(lines) == ["del", "same", "del", "add", "same", "del"]
    assert texts(lines) == ["l1", "A", "l2", "X", "B", "l3"]


def test_trailing_change_only() -> None:
    lines = diff_lines("keep\nold-tail", "keep\nnew-tail")
    assert kinds(lines) == ["same", "del", "add"]


# ── compact_diff：40 行折叠 ±2 ────────────────────────────────────────────────

def _with_gap(gap_lines: int) -> tuple[str, str]:
    before = "\n".join(f"gap{i}" for i in range(gap_lines)) + "\n" + "CHANGED-OLD"
    after = before.replace("CHANGED-OLD", "CHANGED-NEW")
    return before, after


def test_no_fold_when_gap_within_40() -> None:
    before, after = _with_gap(40)
    lines = compact_diff(diff_lines(before, after))
    assert all(ln.kind != "skip" for ln in lines)
    assert len(lines) == 42  # gap 全量 + 尾部 del/add


def test_fold_when_gap_over_40() -> None:
    before, after = _with_gap(60)
    lines = compact_diff(diff_lines(before, after))
    skips = [ln for ln in lines if ln.kind == "skip"]
    assert len(skips) == 1
    # 60 行 gap 折叠掉 56（保留前后各 2 行）
    assert skips[0].text == "…… 省略 56 行 ……"
    assert kinds(lines) == ["same", "same", "skip", "same", "same", "del", "add"]


def test_no_skip_when_only_changed_and_short_context() -> None:
    """变更行本身永远保留；短未变更段不折叠（skip 仅出现在 >40 行 gap）。"""
    before = "\n".join(f"g{i}" for i in range(50)) + "\nTAIL"
    after = "TAIL"
    lines = compact_diff(diff_lines(before, after))
    assert all(ln.kind != "skip" for ln in lines)
    assert kinds(lines) == ["del"] * 50 + ["same"]


def test_no_change_no_fold() -> None:
    lines = compact_diff(diff_lines("a\nb", "a\nb"))
    assert kinds(lines) == ["same", "same"]


def test_negative_params_rejected() -> None:
    with pytest.raises(ValueError):
        compact_diff(diff_lines("a", "a"), context=-1)
    with pytest.raises(ValueError):
        compact_diff(diff_lines("a", "a"), fold_over=-1)
