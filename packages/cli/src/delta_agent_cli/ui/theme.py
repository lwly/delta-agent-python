"""终端主题（T15，P1-19）：16 色命名色 + NO_COLOR 全降级。

本模块的「theme」指的是 CLI 渲染层的样式名 → rich style 映射，不是事件协议。
色板限定 16 色命名色（basic + bright，最低端终端也可渲染）；
``NO_COLOR`` 环境变量置位时全部样式降级为空串（纯文本输出）。
"""

from __future__ import annotations

import os

#: 样式名 → 16 色命名色 rich style 的唯一映射（新增样式先在此登记）
STYLES: dict[str, str] = {
    "diff_add": "green",
    "diff_del": "red",
    "diff_hunk": "cyan",
    "diff_skip": "bright_black",
    "status_ok": "green",
    "status_err": "red",
    "status_warn": "yellow",
    "dim": "bright_black",
    "accent": "bright_blue",
    "spinner": "bright_cyan",
    "progress": "bright_green",
    "title": "bold",
    "tool": "bold",
    "muted": "bright_black",
    "highlight": "bright_magenta",
    "info": "bright_white",
}


class Theme:
    """样式解析：正常返回 16 色命名 style；NO_COLOR 时返回空串。"""

    def __init__(self, no_color: bool = False) -> None:
        self._no_color = no_color

    def style(self, name: str) -> str:
        """样式名 → rich style 字符串（未知名回退空串；NO_COLOR 恒空串）。"""
        if self._no_color:
            return ""
        return STYLES.get(name, "")


def detect_no_color(environ: dict[str, str] | None = None) -> bool:
    """NO_COLOR 存在且非空 → 全降级（对齐 no-color.org 约定）。"""
    env = environ if environ is not None else os.environ
    return bool(env.get("NO_COLOR"))


def default_theme() -> Theme:
    return Theme(no_color=detect_no_color())


__all__ = ["STYLES", "Theme", "default_theme", "detect_no_color"]
