"""``delta-py mcp`` 命令单测（隔离 HOME + 项目作用域）：add / list / remove 闭环。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from delta_agent_cli.commands import mcp as mcp_cmd

runner = CliRunner()


def _global_file(home: Path) -> Path:
    return home / ".delta-py" / "mcp.json"


def test_add_stdio_writes_global_config(isolated_home: Path) -> None:
    result = runner.invoke(
        mcp_cmd.app,
        ["add", "fs", "--command", "npx -y @modelcontextprotocol/server-fs", "--env", "KEY=V"],
    )
    assert result.exit_code == 0, result.output
    raw = json.loads(_global_file(isolated_home).read_text("utf-8"))
    entry = raw["mcpServers"]["fs"]
    assert entry["command"] == "npx"
    assert entry["args"] == ["-y", "@modelcontextprotocol/server-fs"]
    assert entry["env"] == {"KEY": "V"}


def test_add_http_encrypts_headers(isolated_home: Path) -> None:
    result = runner.invoke(
        mcp_cmd.app,
        ["add", "remote", "--transport", "http", "--url", "https://mcp.example.com/mcp",
         "--header", "Authorization=Bearer sk-secret", "--timeout-ms", "1200"],
    )
    assert result.exit_code == 0, result.output
    raw = json.loads(_global_file(isolated_home).read_text("utf-8"))
    entry = raw["mcpServers"]["remote"]
    assert entry["url"] == "https://mcp.example.com/mcp"
    assert entry["headers"]["Authorization"].startswith("enc:v1:")
    assert "sk-secret" not in result.output
    assert entry["timeoutMs"] == 1200


def test_add_http_header_masked_in_list(isolated_home: Path) -> None:
    runner.invoke(
        mcp_cmd.app,
        ["add", "remote", "--transport", "http", "--url", "https://mcp.example.com/mcp",
         "--header", "Authorization=Bearer sk-secret"],
    )
    listed = runner.invoke(mcp_cmd.app, ["list"])
    assert listed.exit_code == 0
    assert "sk-secret" not in listed.output
    assert "Authorization=********" in listed.output


def test_add_project_scope(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        mcp_cmd.app, ["add", "proj", "--command", "uvx proj-server", "--project"]
    )
    assert result.exit_code == 0, result.output
    raw = json.loads((tmp_path / ".delta-py" / "mcp.json").read_text("utf-8"))
    assert raw["mcpServers"]["proj"]["command"] == "uvx"


def test_list_merges_project_over_global(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(mcp_cmd.app, ["add", "shared", "--command", "global-cmd"])
    monkeypatch.chdir(tmp_path)
    runner.invoke(mcp_cmd.app, ["add", "shared", "--command", "project-cmd", "--project"])
    runner.invoke(mcp_cmd.app, ["add", "local", "--command", "local-cmd"])
    listed = runner.invoke(mcp_cmd.app, ["list"])
    assert listed.exit_code == 0
    assert "project-cmd" in listed.output  # 项目级覆盖全局同名
    assert "local-cmd" in listed.output
    assert "global-cmd" not in listed.output


def test_remove_scoped(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(mcp_cmd.app, ["add", "gone", "--command", "bye-cmd"])
    removed = runner.invoke(mcp_cmd.app, ["remove", "gone"])
    assert removed.exit_code == 0, removed.output
    raw = json.loads(_global_file(isolated_home).read_text("utf-8"))
    assert "gone" not in raw["mcpServers"]

    # 项目级 remove 不动全局
    monkeypatch.chdir(tmp_path)
    runner.invoke(mcp_cmd.app, ["add", "proj", "--command", "p-cmd", "--project"])
    removed = runner.invoke(mcp_cmd.app, ["remove", "proj", "--project"])
    assert removed.exit_code == 0
    raw = json.loads((tmp_path / ".delta-py" / "mcp.json").read_text("utf-8"))
    assert "proj" not in raw["mcpServers"]


def test_remove_missing_fails(isolated_home: Path) -> None:
    result = runner.invoke(mcp_cmd.app, ["remove", "ghost"])
    assert result.exit_code == 1
    assert "未找到" in result.output


def test_add_invalid_name_rejected(isolated_home: Path) -> None:
    result = runner.invoke(mcp_cmd.app, ["add", "x", "--command", "cmd"])
    assert result.exit_code == 1
    assert "不合法" in result.output


def test_add_transport_conflicts(isolated_home: Path) -> None:
    result = runner.invoke(
        mcp_cmd.app, ["add", "bad", "--command", "cmd", "--url", "https://x"]
    )
    assert result.exit_code == 1
    result = runner.invoke(mcp_cmd.app, ["add", "bad", "--transport", "http"])
    assert result.exit_code == 1
    result = runner.invoke(mcp_cmd.app, ["add", "bad", "--transport", "grpc"])
    assert result.exit_code == 1
