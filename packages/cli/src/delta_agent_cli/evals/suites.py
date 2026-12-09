"""Evals 套件：内置基准 builtin-core + 自定义 JSON 套件发现/校验（T15，P1-22）。

套件落项目级 ``<root>/.delta-py/evals/``（隔离红线：路径一律经
``ConfigDirs.project_dir`` 语义，禁止触碰 TS 版 ``.delta`` 目录）。
``suite.json`` 结构：``{"name": str, "cases": [EvalCase 形态]}``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from delta_agent_shared import ConfigDirs, DeltaError

from .checks import EvalCase

SUITE_FILE = "suite.json"
BASELINE_FILE = "baseline.json"


@dataclass(frozen=True)
class EvalSuite:
    """一个可运行评测套件（builtin 或 JSON 加载）。"""

    name: str
    cases: list[EvalCase]
    #: 自定义套件来源路径（builtin 为 None）
    path: Path | None = None


def builtin_core() -> EvalSuite:
    """内置基准 5 用例：算术/文件读取/目录检索/纯文本禁工具/组合任务。"""
    return EvalSuite(
        name="builtin-core",
        cases=[
            EvalCase(
                id="arithmetic",
                prompt="计算 17 * 23 的结果，直接回答数字，不要使用任何工具。",
                result_contains=["391"],
                tags=["math"],
            ),
            EvalCase(
                id="file-read",
                prompt="读取 README.md 的第一行标题并原样复述。",
                tools_used=["read_file"],
                tags=["tools"],
            ),
            EvalCase(
                id="dir-listing",
                prompt="列出当前目录顶层有哪些文件。",
                tool_used_any=["list_dir", "glob_search"],
                tags=["tools"],
            ),
            EvalCase(
                id="plain-text",
                prompt="用一句话说明什么是递归。禁止使用任何工具。",
                no_tools=True,
                tags=["text"],
            ),
            EvalCase(
                id="combo-task",
                prompt="先读取 README.md，然后告诉我 README 里出现频率最高的英文单词。",
                tools_used=["read_file"],
                tags=["tools", "combo"],
            ),
        ],
    )


def evals_dir(project_root: Path) -> Path:
    """项目级 evals 目录 ``<root>/.delta-py/evals/``（路径一律经 ConfigDirs）。"""
    return ConfigDirs.project_dir(Path(project_root)) / "evals"


def load_suite(path: Path) -> EvalSuite:
    """加载并校验 JSON 套件（结构非法抛 DeltaError，code=invalid_suite）。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise DeltaError(f"套件文件读取失败 {path}: {exc}", code="invalid_suite") from None
    except ValueError as exc:
        raise DeltaError(f"套件 JSON 解析失败 {path}: {exc}", code="invalid_suite") from None
    if not isinstance(raw, dict):
        raise DeltaError("套件结构非法：顶层须为对象", code="invalid_suite")
    name = str(raw.get("name", "")) or Path(path).stem
    cases_raw = raw.get("cases")
    if not isinstance(cases_raw, list) or not cases_raw:
        raise DeltaError("套件结构非法：cases 须为非空数组", code="invalid_suite")
    try:
        cases = [EvalCase.model_validate(item) for item in cases_raw]
    except Exception as exc:  # noqa: BLE001 — pydantic 校验错误统一转套件错误
        raise DeltaError(f"用例字段非法: {exc}", code="invalid_suite") from None
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise DeltaError("套件结构非法：用例 id 必须唯一", code="invalid_suite")
    return EvalSuite(name=name, cases=cases, path=Path(path))


def discover_suites(project_root: Path) -> list[EvalSuite]:
    """发现项目级套件：``.delta-py/evals/suite.json``（缺失/损坏静默跳过）。

    损坏套件不在 list 中炸出（list 命令只展示可运行项），显式 ``--suite`` 加载
    时才抛错。
    """
    suite_path = evals_dir(project_root) / SUITE_FILE
    if not suite_path.exists():
        return []
    try:
        return [load_suite(suite_path)]
    except DeltaError:
        return []


def baseline_path(project_root: Path) -> Path:
    """项目级基线文件 ``<root>/.delta-py/evals/baseline.json``。"""
    return evals_dir(project_root) / BASELINE_FILE


__all__ = [
    "BASELINE_FILE",
    "SUITE_FILE",
    "EvalSuite",
    "baseline_path",
    "builtin_core",
    "discover_suites",
    "evals_dir",
    "load_suite",
]
