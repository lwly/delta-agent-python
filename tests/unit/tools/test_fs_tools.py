"""文件类内置工具测试（read_file / write_file / edit_file / list_dir / glob_search）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_core.tools.base import ConfirmResult, ToolContext, ToolResult
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.types import ConfirmRequest, ToolCall


@pytest.fixture
def registry() -> ToolRegistry:
    r = ToolRegistry()
    r.register_builtins()
    return r


async def run(registry: ToolRegistry, name: str, args: dict, ctx: ToolContext) -> ToolResult:
    [result] = await registry.execute_all(
        [ToolCall(id="c", name=name, arguments=json.dumps(args))], ctx
    )
    return result


@pytest.fixture
def confirmed(ctx: ToolContext) -> ToolContext:
    async def handler(request: ConfirmRequest) -> ConfirmResult:
        return ConfirmResult(approved=True)

    ctx.confirm = handler
    return ctx


async def test_read_file_with_line_numbers(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "read_file", {"path": "src/main.py"}, ctx)
    assert result.ok
    assert "1\tprint('hello')" in result.output


async def test_read_file_offset_limit(ctx: ToolContext, registry: ToolRegistry) -> None:
    Path(ctx.project_root, "notes.txt").write_text("a\nb\nc\nd\n", encoding="utf-8")
    result = await run(registry, "read_file", {"path": "notes.txt", "offset": 2, "limit": 2}, ctx)
    assert result.ok
    assert result.output == "2\tb\n3\tc"


async def test_read_file_missing_file_fails(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "read_file", {"path": "nope.txt"}, ctx)
    assert not result.ok


async def test_read_file_directory_fails(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "read_file", {"path": "src"}, ctx)
    assert not result.ok
    assert "directory" in result.output


async def test_read_file_sandbox_escape_fails(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "read_file", {"path": "../secret.txt"}, ctx)
    assert not result.ok
    assert "escapes project sandbox" in result.output


async def test_write_and_read_roundtrip(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    result = await run(registry, "write_file", {"path": "out/x.txt", "content": "hello"}, confirmed)
    assert result.ok
    assert "wrote" in result.output
    back = await run(registry, "read_file", {"path": "out/x.txt"}, confirmed)
    assert back.ok
    assert "1\thello" in back.output


async def test_edit_file_unique_match(confirmed: ToolContext, registry: ToolRegistry) -> None:
    Path(confirmed.project_root, "code.txt").write_text("foo bar foo\n", encoding="utf-8")
    result = await run(
        registry,
        "edit_file",
        {"path": "code.txt", "old_string": "bar", "new_string": "baz"},
        confirmed,
    )
    assert result.ok
    assert Path(confirmed.project_root, "code.txt").read_text(encoding="utf-8") == "foo baz foo\n"


async def test_edit_file_ambiguous_match_rejected(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    Path(confirmed.project_root, "dup.txt").write_text("x y x y\n", encoding="utf-8")
    result = await run(
        registry, "edit_file", {"path": "dup.txt", "old_string": "x", "new_string": "z"}, confirmed
    )
    assert not result.ok
    assert "2 times" in result.output


async def test_edit_file_no_match_rejected(
    confirmed: ToolContext, registry: ToolRegistry
) -> None:
    Path(confirmed.project_root, "plain.txt").write_text("abc\n", encoding="utf-8")
    result = await run(
        registry,
        "edit_file",
        {"path": "plain.txt", "old_string": "zzz", "new_string": "q"},
        confirmed,
    )
    assert not result.ok
    assert "not found" in result.output


async def test_list_dir_tree(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "list_dir", {"path": "."}, ctx)
    assert result.ok
    lines = result.output.split("\n")
    assert "src/" in lines
    assert "  main.py" in lines
    assert "README.md" in lines


async def test_list_dir_depth_limit(ctx: ToolContext, registry: ToolRegistry) -> None:
    Path(ctx.project_root, "l1", "l2", "l3").mkdir(parents=True)
    Path(ctx.project_root, "l1", "l2", "l3", "deep.txt").write_text("x", encoding="utf-8")
    result = await run(registry, "list_dir", {"path": ".", "depth": 2}, ctx)
    assert result.ok
    assert "deep.txt" not in result.output
    result_d4 = await run(registry, "list_dir", {"path": ".", "depth": 4}, ctx)
    assert "deep.txt" in result_d4.output


async def test_glob_search_star_star(ctx: ToolContext, registry: ToolRegistry) -> None:
    Path(ctx.project_root, "src", "deep").mkdir(parents=True, exist_ok=True)
    Path(ctx.project_root, "src", "deep", "mod.py").write_text("x", encoding="utf-8")
    result = await run(registry, "glob_search", {"pattern": "src/**/*.py"}, ctx)
    assert result.ok
    assert "src/main.py" in result.output
    assert "src/deep/mod.py" in result.output


async def test_glob_search_no_match(ctx: ToolContext, registry: ToolRegistry) -> None:
    result = await run(registry, "glob_search", {"pattern": "*.rs"}, ctx)
    assert result.ok
    assert result.output == "(no matches)"


async def test_schemas_json_serializable(registry: ToolRegistry) -> None:
    specs = registry.definitions()
    assert len(specs) == 17  # T11 补 task（第 17 个内置工具）
    for spec in specs:
        json.dumps(spec.parameters)
        json.dumps(spec.model_dump(by_alias=True))
