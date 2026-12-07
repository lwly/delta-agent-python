"""glob_search：按 glob 模式查找文件（支持 ``**`` 与 ``*``，300 条上限）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX
from .common import IGNORED_DIRS, glob_to_regex

MAX_RESULTS = 300


class GlobSearchTool(AgentTool):
    name = "glob_search"
    description = "按 glob 模式查找文件（支持 ** 和 *），以项目根为起点。"
    schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": 'e.g. "src/**/*.ts"'},
            "path": {"type": "string", "description": 'root for the search (default ".")'},
        },
        "required": ["pattern"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            base = SANDBOX.assert_inside(Path(ctx.project_root), Path(str(args.get("path", "."))))
        except SandboxError as e:
            return fail(str(e))
        regex = glob_to_regex(str(args.get("pattern", "")))
        results: list[str] = []

        def walk(directory: Path, rel: str) -> None:
            if len(results) >= MAX_RESULTS:
                return
            try:
                entries = sorted(directory.iterdir(), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                if entry.is_dir() and not entry.is_symlink() and entry.name in IGNORED_DIRS:
                    continue
                rel_path = f"{rel}/{entry.name}" if rel else entry.name
                if regex.match(rel_path):
                    results.append(rel_path)
                if entry.is_dir() and not entry.is_symlink():
                    walk(entry, rel_path)

        walk(base, "")
        return ok("\n".join(results) or "(no matches)")
