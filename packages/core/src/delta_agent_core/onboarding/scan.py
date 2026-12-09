"""新项目只读扫描（T14，P1-18 F-34 的输入侧）。

约定：限深 3、限条 300、跳过 node_modules/.git/.delta-py 等噪声目录；
README 与构建清单文件只取头部 2k 字符；整体扫描文本超 16k 截断。
全程只读，不写任何文件。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from delta_agent_shared.config import DIR_NAME

#: 目录遍历深度上限
SCAN_MAX_DEPTH = 3
#: 文件条目上限
SCAN_MAX_ENTRIES = 300
#: 跳过的目录名（node_modules/.git 属规格要求；.delta-py 是配置目录含产物自身）
SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {"node_modules", ".git", DIR_NAME, "__pycache__", ".venv", "venv"}
)
#: README / 构建清单头部截断长度
HEAD_LIMIT = 2_000
#: 整体扫描输入截断长度
INPUT_LIMIT = 16_000

README_NAMES: tuple[str, ...] = (
    "README.md", "README.markdown", "README.rst", "README.txt", "README",
)
MANIFEST_NAMES: tuple[str, ...] = (
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "requirements.txt",
    "setup.py",
    "setup.cfg",
    "Makefile",
)


@dataclass
class ScanResult:
    """一次只读扫描的结果（相对路径 + 头部摘录）。"""

    files: list[str] = field(default_factory=list)
    readme: str | None = None
    manifests: dict[str, str] = field(default_factory=dict)
    truncated_files: bool = False

    def render(self) -> str:
        """渲染为喂给 LLM 的扫描文本（整体 16k 截断）。"""
        parts: list[str] = ["## 目录结构（限深 3，最多 300 条）"]
        parts.extend(self.files or ["（空目录）"])
        if self.truncated_files:
            parts.append(f"（文件清单超出 {SCAN_MAX_ENTRIES} 条上限，已截断）")
        if self.readme:
            parts.append("## README（头部截取）\n" + self.readme)
        for name, head in self.manifests.items():
            parts.append(f"## {name}（头部截取）\n" + head)
        text = "\n\n".join(parts)
        return text if len(text) <= INPUT_LIMIT else text[:INPUT_LIMIT] + "\n…（已截断至 16k）"


def _head(path: Path) -> str:
    try:
        text = path.read_text("utf-8", errors="replace")
    except OSError:
        return ""
    text = text.strip()
    return text if len(text) <= HEAD_LIMIT else text[:HEAD_LIMIT] + "…"


def scan_project(root: str | Path) -> ScanResult:
    """只读扫描项目根：目录清单 + README/清单头部摘录。"""
    base = Path(root)
    result = ScanResult()
    count = 0
    for cur, dirs, files in os.walk(base):
        rel = Path(cur).relative_to(base)
        depth = len(rel.parts)
        if depth >= SCAN_MAX_DEPTH:
            dirs[:] = []
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIR_NAMES and not d.startswith("."))
        for name in sorted(files):
            if count >= SCAN_MAX_ENTRIES:
                result.truncated_files = True
                break
            result.files.append((rel / name).as_posix())
            count += 1
        if result.truncated_files:
            break
    for name in README_NAMES:
        p = base / name
        if p.is_file():
            result.readme = _head(p)
            break
    for name in MANIFEST_NAMES:
        p = base / name
        if p.is_file():
            result.manifests[name] = _head(p)
    return result


__all__ = [
    "INPUT_LIMIT",
    "MANIFEST_NAMES",
    "SCAN_MAX_DEPTH",
    "SCAN_MAX_ENTRIES",
    "SKIP_DIR_NAMES",
    "ScanResult",
    "scan_project",
]
