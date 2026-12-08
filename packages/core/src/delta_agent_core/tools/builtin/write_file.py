"""write_file：在项目内创建或覆盖文件（danger: confirm）。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX

logger = logging.getLogger(__name__)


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
        store = ctx.changes
        before: str | None = None
        try:
            p = SANDBOX.assert_inside(Path(ctx.project_root), Path(rel))
            if store is not None and p.exists():
                try:
                    before = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    before = None
            p.parent.mkdir(parents=True, exist_ok=True)
            content = str(args.get("content", ""))
            p.write_text(content, encoding="utf-8")
        except SandboxError as e:
            return fail(str(e))
        except OSError as e:
            return fail(str(e))
        if store is not None:
            try:
                await store.record_change(
                    ctx.session_id, self.name, rel, str(p), before=before, after=content
                )
            except Exception as exc:  # noqa: BLE001 — 快照失败不阻断写入主流程
                logger.warning("file_changes 快照失败 path=%s: %s", rel, exc)
        return ok(f"wrote {rel} ({len(content)} chars)")
