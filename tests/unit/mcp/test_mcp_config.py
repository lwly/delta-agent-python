"""MCP 配置读写单测（隔离 HOME）：合并 / 覆盖 / 宽松跳过 / CLI 读写分离。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_core.mcp import (
    McpServerConfig,
    load_mcp_config,
    read_mcp_config_file,
    save_mcp_config,
)
from delta_agent_shared import DeltaError


def test_save_load_roundtrip_global(isolated_home: Path) -> None:
    servers = {
        "files": McpServerConfig(command="npx", args=["-y", "server-fs"], timeout_ms=1500),
        "http": McpServerConfig(url="https://mcp.example.com/mcp"),
    }
    written = save_mcp_config(servers, "global")
    assert written == isolated_home / ".delta-py" / "mcp.json"
    raw = json.loads(written.read_text("utf-8"))
    # 落盘格式与 TS 版同名同结构：mcpServers + camelCase 字段
    assert set(raw) == {"mcpServers"}
    assert raw["mcpServers"]["files"]["timeoutMs"] == 1500
    loaded = load_mcp_config()
    assert loaded["files"].command == "npx"
    assert loaded["files"].timeout_ms == 1500
    assert loaded["http"].url == "https://mcp.example.com/mcp"


def test_project_overrides_global(isolated_home: Path, tmp_path: Path) -> None:
    save_mcp_config(
        {
            "shared": McpServerConfig(command="global-cmd"),
            "only-global": McpServerConfig(command="g"),
        },
        "global",
    )
    save_mcp_config(
        {"shared": McpServerConfig(command="project-cmd")}, "project", project_root=str(tmp_path)
    )
    merged = load_mcp_config(str(tmp_path))
    assert merged["shared"].command == "project-cmd"
    assert merged["only-global"].command == "g"


def test_invalid_entries_skipped(isolated_home: Path) -> None:
    path = isolated_home / ".delta-py"
    path.mkdir(parents=True)
    (path / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "good": {"command": "ok-cmd"},
                    "bad": {"args": ["no-command-no-url"]},
                }
            }
        ),
        "utf-8",
    )
    merged = load_mcp_config()
    assert list(merged) == ["good"]


def test_corrupt_file_raises(isolated_home: Path) -> None:
    path = isolated_home / ".delta-py"
    path.mkdir(parents=True)
    (path / "mcp.json").write_text("{not json", "utf-8")
    with pytest.raises(DeltaError, match="mcp 配置解析失败"):
        load_mcp_config()


def test_missing_config_is_empty(isolated_home: Path) -> None:
    assert load_mcp_config() == {}


def test_scoped_read_write_separation(isolated_home: Path, tmp_path: Path) -> None:
    save_mcp_config({"g": McpServerConfig(command="g-cmd")}, "global")
    save_mcp_config({"p": McpServerConfig(command="p-cmd")}, "project", project_root=str(tmp_path))
    assert list(read_mcp_config_file("global")) == ["g"]
    assert list(read_mcp_config_file("project", project_root=str(tmp_path))) == ["p"]
    # 项目级作用域缺 project_root 报错
    with pytest.raises(DeltaError):
        read_mcp_config_file("project")


def test_server_config_requires_command_or_url() -> None:
    with pytest.raises(ValueError):
        McpServerConfig()  # 二者皆缺
    with pytest.raises(ValueError):
        McpServerConfig(command="a", url="https://x")  # 二者同存
