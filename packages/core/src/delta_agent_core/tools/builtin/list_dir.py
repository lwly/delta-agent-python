"""list_dir：目录树列举（默认 2 层、最深 6 层、600 行上限）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX
from .common import IGNORED_DIRS, coerce_int

MAX_LINES = 600


class ListDirTool(AgentTool):
    name = "list_dir"
    description = "列出目录树，最多到指定深度（默认 2 层）。"
    schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": 'directory relative to project root (default ".")',
            },
            "depth": {"type": "number"},
        },
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            root = SANDBOX.assert_inside(Path(ctx.project_root), Path(str(args.get("path", "."))))
        except SandboxError as e:
            return fail(str(e))
        depth = min(6, max(1, coerce_int(args.get("depth"), 2)))
        lines: list[str] = []

        def walk(directory: Path, prefix: str, level: int) -> None:
            if level > depth or len(lines) >= MAX_LINES:
                return
            try:
                entries = sorted(
                    directory.iterdir(),
                    key=lambda e: (not e.is_dir(), e.name),
                )
            except OSError as e:
                lines.append(f"{prefix}(error: {e})")
                return
            for entry in entries:
                if len(lines) >= MAX_LINES:
                    return
                if entry.is_dir() and not entry.is_symlink():
                    if entry.name in IGNORED_DIRS:
                        lines.append(f"{prefix}{entry.name}/")
                        continue
                    lines.append(f"{prefix}{entry.name}/")
                    walk(entry, prefix + "  ", level + 1)
                else:
                    lines.append(f"{prefix}{entry.name}")

        walk(root, "", 1)
        return ok("\n".join(lines) or "(empty directory)")
