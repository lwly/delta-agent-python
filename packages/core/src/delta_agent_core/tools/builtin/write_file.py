"""write_file：在项目内创建或覆盖文件（danger: confirm）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX


class WriteFileTool(AgentTool):
    name = "write_file"
    description = "在项目内创建或覆盖文件，写入给定内容。"
    schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
    }
    danger = "confirm"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        rel = str(args.get("path", ""))
        try:
            p = SANDBOX.assert_inside(Path(ctx.project_root), Path(rel))
            p.parent.mkdir(parents=True, exist_ok=True)
            content = str(args.get("content", ""))
            p.write_text(content, encoding="utf-8")
        except SandboxError as e:
            return fail(str(e))
        except OSError as e:
            return fail(str(e))
        return ok(f"wrote {rel} ({len(content)} chars)")
