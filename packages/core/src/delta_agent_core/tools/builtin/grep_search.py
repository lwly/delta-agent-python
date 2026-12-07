"""grep_search：正则搜索文件内容。

N2 方案 b（推荐默认）：运行时探测系统 ripgrep（``shutil.which("rg")``），
命中则经子进程 rg 执行；缺失或 rg 异常（超时/非零退出/不可执行）时回退到
Python 纯实现兜底（语义对齐 TS grep_search：忽略目录、二进制扩展名、512KB
大文件跳过、200 条上限、单行 300 字符截断）。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
from pathlib import Path
from typing import Any

from delta_agent_shared.errors import SandboxError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok
from ..sandbox import SANDBOX
from .common import IGNORED_DIRS, glob_to_regex

MAX_RESULTS = 200
MAX_LINE_CHARS = 300
MAX_FILE_BYTES = 512 * 1024
RG_TIMEOUT_S = 30.0
#: rg stdout 累计上限：--max-count 是 per-file 限制，大仓库仍可能产出海量输出
RG_MAX_OUTPUT_BYTES = 1_000_000

TEXT_EXT_SKIP: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip",
    ".gz", ".tar", ".mp4", ".mp3", ".woff", ".woff2", ".ttf", ".eot",
})


class GrepSearchTool(AgentTool):
    name = "grep_search"
    description = "用正则表达式搜索文件内容，返回 \"路径:行号: 文本\" 形式的匹配。"
    schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": 'root for the search (default ".")'},
            "glob": {"type": "string", "description": 'optional filename glob filter, e.g. "*.ts"'},
        },
        "required": ["pattern"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            regex = re.compile(str(args.get("pattern", "")))
        except re.error as e:
            return fail(f"invalid regex: {e}")
        try:
            base = SANDBOX.assert_inside(Path(ctx.project_root), Path(str(args.get("path", "."))))
        except SandboxError as e:
            return fail(str(e))
        glob_filter = str(args.get("glob", "")) or None

        rg_path = shutil.which("rg")
        if rg_path is not None:
            out = await self._run_ripgrep(rg_path, str(args.get("pattern", "")), base, glob_filter)
            if out is not None:
                return ok("\n".join(out) or "(no matches)")
        out = self._fallback_search(regex, base, glob_filter)
        return ok("\n".join(out) or "(no matches)")

    async def _run_ripgrep(
        self, rg_path: str, pattern: str, base: Path, glob_filter: str | None
    ) -> list[str] | None:
        """子进程执行 rg；任何异常（超时/崩溃/不可执行）返回 None 触发兜底。

        stdout 有界读取（累计 1MB 即杀进程）+ 整体超时，防止大仓库产出
        数百 MB 输出全量进内存（--max-count 仅 per-file 限制）。
        """
        cmd = [
            rg_path, "-n", "--no-heading", "--color", "never",
            "--max-count", str(MAX_RESULTS),
            "--max-columns", "500",
        ]
        if glob_filter:
            cmd += ["--glob", glob_filter]
        cmd += ["--", pattern, "."]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(base),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except (OSError, ValueError):
            return None
        buffer = bytearray()
        truncated = False
        try:
            async with asyncio.timeout(RG_TIMEOUT_S):
                assert proc.stdout is not None
                async for chunk in proc.stdout:
                    buffer += chunk
                    if len(buffer) > RG_MAX_OUTPUT_BYTES:
                        truncated = True
                        break
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        except (TimeoutError, OSError):
            _kill(proc)
            return None
        except Exception:  # noqa: BLE001 — 读取异常一律回退 Python 兜底
            _kill(proc)
            return None
        out: list[str] = []
        for line in bytes(buffer).decode("utf-8", "replace").splitlines():
            if len(out) >= MAX_RESULTS:
                break
            head, sep1, rest = line.partition(":")
            lineno, sep2, text = rest.partition(":")
            if sep1 and sep2 and lineno.isdigit():
                out.append(f"{head}:{lineno}: {text}")
            else:
                out.append(line)
        if truncated and len(out) < MAX_RESULTS:
            out.append("...[rg output truncated]")
        return out

    def _fallback_search(
        self, regex: re.Pattern[str], base: Path, glob_filter: str | None
    ) -> list[str]:
        file_re = glob_to_regex(glob_filter) if glob_filter else None
        out: list[str] = []

        def walk(directory: Path, rel: str) -> None:
            if len(out) >= MAX_RESULTS:
                return
            try:
                entries = sorted(directory.iterdir(), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                if len(out) >= MAX_RESULTS:
                    return
                if entry.is_dir() and not entry.is_symlink():
                    if entry.name in IGNORED_DIRS:
                        continue
                    walk(entry, f"{rel}/{entry.name}" if rel else entry.name)
                    continue
                name = entry.name
                if file_re and not file_re.match(name):
                    continue
                if Path(name).suffix in TEXT_EXT_SKIP:
                    continue
                try:
                    if entry.stat().st_size > MAX_FILE_BYTES:
                        continue
                    buf = entry.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                rel_path = f"{rel}/{name}" if rel else name
                for i, line in enumerate(buf.split("\n")):
                    if regex.search(line):
                        out.append(f"{rel_path}:{i + 1}: {line[:MAX_LINE_CHARS]}")
                        if len(out) >= MAX_RESULTS:
                            break

        walk(base, "")
        return out


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
