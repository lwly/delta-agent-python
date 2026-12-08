"""edit_file：精确单点字符串替换（old_string 必须唯一匹配，danger: confirm）。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX

logger = logging.getLogger(__name__)


class EditFileTool(AgentTool):
    name = "edit_file"
    description = "替换文件中的一处精确字符串。old_string 必须在文件中唯一匹配。"
    schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
        },
        "required": ["path", "old_string", "new_string"],
    }
    danger = "confirm"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        rel = str(args.get("path", ""))
        store = ctx.changes
        try:
            p = SANDBOX.assert_inside(Path(ctx.project_root), Path(rel))
            raw = p.read_text(encoding="utf-8", errors="replace")
        except SandboxError as e:
            return fail(str(e))
        except OSError as e:
            return fail(str(e))
        old_str = str(args.get("old_string", ""))
        new_str = str(args.get("new_string", ""))
        count = raw.count(old_str)
        if count == 0:
            return fail("old_string not found in file")
        if count > 1:
            return fail(f"old_string matches {count} times; provide a longer unique string")
        after = raw.replace(old_str, new_str, 1)
        try:
            p.write_text(after, encoding="utf-8")
        except OSError as e:
            return fail(str(e))
        if store is not None:
            try:
                await store.record_change(
                    ctx.session_id, self.name, rel, str(p), before=raw, after=after
                )
            except Exception as exc:  # noqa: BLE001 — 快照失败不阻断编辑主流程
                logger.warning("file_changes 快照失败 path=%s: %s", rel, exc)
        return ok(f"edited {rel}")
