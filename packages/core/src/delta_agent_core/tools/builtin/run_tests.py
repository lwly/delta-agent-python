"""run_tests：探测并运行项目测试套件（npm/vitest/jest/pytest/cargo）。

ok 判定保持历史口径 ``code == 0``（与 run_command 的 ``code == 0 且未超时``
存在既存差异——对齐 TS testsOk，勿顺手统一）。``filter`` 一律经 ``shlex.quote``
包裹后拼接，防止 LLM 产出的过滤参数注入 shell 命令（T03 评审 Blocker 2）。
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX
from .run_command import DEFAULT_CMD_TIMEOUT_MS, run_shell, trim_output


class RunTestsTool(AgentTool):
    name = "run_tests"
    description = "探测并运行项目测试套件（npm/vitest/jest/pytest/cargo/go）。"
    schema = {
        "type": "object",
        "properties": {
            "filter": {"type": "string", "description": "optional test name/file filter"},
        },
    }
    danger = "confirm"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        test_filter = str(args.get("filter", "")).strip()
        quoted_filter = shlex.quote(test_filter) if test_filter else ""
        try:
            root = SANDBOX.assert_inside(Path(ctx.project_root), Path("."))
        except SandboxError as e:
            return fail(str(e))

        # 1. package.json test script
        pkg_path = root / "package.json"
        if pkg_path.is_file():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pkg = {}
            scripts = pkg.get("scripts") or {}
            if scripts.get("test"):
                package_manager = str(pkg.get("packageManager") or "")
                pm = "pnpm" if package_manager.startswith("pnpm") else "npm"
                cmd = f"{pm} test -- {quoted_filter}" if test_filter else f"{pm} test"
                return await self._run(cmd, root, ctx)

        # 2. python pytest
        if (root / "pytest.ini").is_file():
            cmd = f"python3 -m pytest {quoted_filter}" if test_filter else "python3 -m pytest"
            return await self._run(cmd, root, ctx)

        # 3. cargo
        if (root / "Cargo.toml").is_file():
            cmd = f"cargo test {quoted_filter}" if test_filter else "cargo test"
            return await self._run(cmd, root, ctx)

        return fail(
            "no test runner detected (looked for package.json test script, pytest.ini, Cargo.toml)"
        )

    async def _run(self, cmd: str, root: Path, ctx: ToolContext) -> ToolResult:
        outcome = await run_shell(cmd, str(root), DEFAULT_CMD_TIMEOUT_MS, ctx.abort)
        # 历史口径：run_tests 只看退出码（不含 !timedOut 判定）
        succeeded = outcome.code == 0
        text = trim_output(outcome)
        return ok(text) if succeeded else fail(text)
