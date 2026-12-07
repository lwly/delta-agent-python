"""grep_search 测试：ripgrep 探测 / Python 兜底（验收 4：无 rg 环境模拟）。"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from delta_agent_core.tools.base import ToolContext, ToolResult
from delta_agent_core.tools.builtin import grep_search as grep_mod
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.types import ToolCall


@pytest.fixture
def grep_ctx(ctx: ToolContext) -> ToolContext:
    Path(ctx.project_root, "src").mkdir(exist_ok=True)
    Path(ctx.project_root, "src", "app.py").write_text(
        "def main():\n    return 42\n", encoding="utf-8"
    )
    Path(ctx.project_root, "notes.md").write_text("TODO: polish main flow\n", encoding="utf-8")
    Path(ctx.project_root, "img.png").write_bytes(b"\x89PNG\r\n main hit inside binary")
    return ctx


async def grep(registry: ToolRegistry, args: dict, ctx: ToolContext) -> ToolResult:
    [result] = await registry.execute_all(
        [ToolCall(id="c", name="grep_search", arguments=json.dumps(args))], ctx
    )
    return result


async def test_fallback_without_ripgrep(
    grep_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模拟无系统 ripgrep：走 Python 兜底路径。"""
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: None)
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "main"}, grep_ctx)
    assert result.ok
    assert "src/app.py:1: def main():" in result.output
    assert "notes.md:1: TODO: polish main flow" in result.output
    # 二进制扩展名跳过
    assert "img.png" not in result.output


async def test_fallback_glob_filter(
    grep_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: None)
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "main", "glob": "*.py"}, grep_ctx)
    assert result.ok
    assert "src/app.py" in result.output
    assert "notes.md" not in result.output


async def test_fallback_no_matches(
    grep_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: None)
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "zzz_nothing"}, grep_ctx)
    assert result.ok
    assert result.output == "(no matches)"


async def test_fallback_result_cap_200(
    grep_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: None)
    big = Path(grep_ctx.project_root, "big.txt")
    big.write_text("\n".join(f"hit {i}" for i in range(500)), encoding="utf-8")
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "hit"}, grep_ctx)
    assert result.ok
    assert len(result.output.split("\n")) == 200


async def test_ripgrep_used_when_available(
    grep_ctx: ToolContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """探测到 rg 时走子进程路径：用桩脚本模拟 rg 输出（路径:行号:内容）。"""
    stub = tmp_path / "fake-rg.sh"
    stub.write_text("#!/bin/sh\necho 'src/app.py:1: def main():'\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: str(stub))
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "main"}, grep_ctx)
    assert result.ok
    assert "src/app.py:1:" in result.output
    assert "def main():" in result.output


async def test_ripgrep_failure_falls_back(
    grep_ctx: ToolContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rg 指向不可执行路径 → 探测失败回退 Python 兜底。"""
    monkeypatch.setattr(grep_mod.shutil, "which", lambda name: "/nonexistent/rg")
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "main"}, grep_ctx)
    assert result.ok
    assert "src/app.py" in result.output


async def test_invalid_regex_rejected(grep_ctx: ToolContext) -> None:
    registry = ToolRegistry()
    registry.register_builtins()
    result = await grep(registry, {"pattern": "(unclosed"}, grep_ctx)
    assert not result.ok
    assert "invalid regex" in result.output
