"""MCP 配置读写（对齐 TS 版 ``mcp/client.ts`` 的 loadMcpConfig / saveMcpConfig）。

本模块的「MCP 配置」指的是 ``mcp.json`` 中 ``mcpServers`` 映射（stdio：
``command``+args/env；HTTP：``url``+headers），**不是** Provider 的
``models.json``。文件格式与 TS 版同名同结构：``{"mcpServers": {...}}``。

层级合并（load）：用户级 ``~/.delta-py/mcp.json`` < 项目级 ``<root>/.delta-py/mcp.json``，
项目级同名覆盖全局；缺 ``command``（stdio）与 ``url``（HTTP）的条目跳过。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from delta_agent_shared import ConfigDirs, DeltaError
from delta_agent_shared.types import CamelModel

logger = logging.getLogger("delta_agent_core.mcp")

Scope = Literal["global", "project"]


class McpServerConfig(CamelModel):
    """单条 MCP 服务器配置（camelCase 落盘，与 TS 版 mcp.json 同名同格式）。

    stdio 与 HTTP 二选一：``command``（+args/env）或 ``url``（+headers）。
    ``headers`` 的值可为 ``enc:v1:`` 密文（CLI 写入时加密，连接时解密，展示时掩码）。
    """

    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] | None = None
    timeout_ms: int | None = None

    @model_validator(mode="after")
    def _command_or_url(self) -> McpServerConfig:
        if not self.command and not self.url:
            raise ValueError("MCP 服务器配置缺少 command（stdio）或 url（streamable HTTP）")
        if self.command and self.url:
            raise ValueError("MCP 服务器配置只能声明 command（stdio）或 url（HTTP）其一")
        return self


class McpConfigFile(CamelModel):
    """mcp.json 落盘形态。"""

    mcp_servers: dict[str, McpServerConfig] = Field(default_factory=dict)


def _resolve_path(scope: Scope, project_root: str | None) -> Path:
    if scope == "global":
        return ConfigDirs.user_file("mcp")
    if not project_root:
        raise DeltaError("项目级 MCP 配置需要项目根目录")
    return ConfigDirs.project_file(Path(project_root), "mcp")


def _parse_file(path: Path) -> dict[str, McpServerConfig]:
    try:
        raw = path.read_text("utf-8")
    except OSError:
        return {}  # 缺失配置属正常态
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise DeltaError(f"mcp 配置解析失败 {path}: {exc}", code="mcp_config_invalid") from exc
    if not isinstance(parsed, dict):
        raise DeltaError(f"mcp 配置解析失败 {path}: 顶层必须是对象", code="mcp_config_invalid")
    out: dict[str, McpServerConfig] = {}
    for name, entry in (parsed.get("mcpServers") or {}).items():
        # 对齐 TS loadMcpConfig：非法条目跳过（缺 command/url 等），不拖垮整文件
        try:
            out[str(name)] = McpServerConfig.model_validate(entry)
        except ValueError as exc:
            logger.warning("mcp 配置条目 %s(%s) 已跳过: %s", name, path, exc)
    return out


def load_mcp_config(project_root: str | None = None) -> dict[str, McpServerConfig]:
    """用户级 + 项目级合并视图（项目级同名覆盖全局；非法条目跳过）。

    文件级 JSON 损坏抛 ``DeltaError``（对齐 TS）；调用方（SessionService/CLI）
    决定降级策略。
    """
    merged: dict[str, McpServerConfig] = {}
    merged.update(_parse_file(_resolve_path("global", None)))
    if project_root:
        merged.update(_parse_file(_resolve_path("project", project_root)))
    return merged


def read_mcp_config_file(
    scope: Scope, project_root: str | None = None
) -> dict[str, McpServerConfig]:
    """读取单个作用域的 mcp.json（不做合并；CLI add/remove 精确读写目标文件）。"""
    return _parse_file(_resolve_path(scope, project_root))


def save_mcp_config(
    servers: dict[str, McpServerConfig], scope: Scope, project_root: str | None = None
) -> Path:
    """写入某作用域的 mcp.json（覆盖该文件），返回写入路径。

    临时文件 + ``os.replace`` 原子替换：写入中途崩溃不产生截断损坏的 mcp.json。
    """
    path = _resolve_path(scope, project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    file = McpConfigFile(mcp_servers=servers)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(file.model_dump_json(by_alias=True, indent=2) + "\n", "utf-8")
    os.replace(tmp, path)
    return path


__all__ = [
    "McpConfigFile",
    "McpServerConfig",
    "Scope",
    "load_mcp_config",
    "read_mcp_config_file",
    "save_mcp_config",
]
