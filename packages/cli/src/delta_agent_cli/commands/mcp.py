"""``delta-py mcp``：MCP 服务器配置管理（T06 W2，对齐 TS ``delta mcp`` add/list/remove）。

- ``list``           全局 + 项目级合并视图（header 值一律掩码不回显）
- ``add <name>``     --transport stdio（默认，--command + --env K=V）| http（--url + --header K=V）
- ``remove <name>``  从目标作用域移除（--project 选项目级，默认全局）

header 鉴权值经 KeyStore 加密落盘（``enc:v1:``），明文不落盘不回显。
配置落 ``~/.delta-py/mcp.json`` 与 ``<项目>/.delta-py/mcp.json``，新配置新会话生效。
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Annotated, NoReturn

import typer

from delta_agent_core.mcp import (
    McpServerConfig,
    load_mcp_config,
    read_mcp_config_file,
    save_mcp_config,
)
from delta_agent_core.providers.keystore import KeyStore
from delta_agent_shared import DeltaError

app = typer.Typer(name="mcp", help="MCP 服务器配置管理（mcp.json）", no_args_is_help=True)

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")


def _keystore() -> KeyStore:
    """测试注入点：默认自动探测 keyring。"""
    return KeyStore()


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(1)


def _parse_kv(values: list[str] | None, what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for v in values or []:
        eq = v.find("=")
        if eq <= 0:
            _fail(f"{what} 格式错误：「{v}」（应为 KEY=VALUE）")
        key, val = v[:eq].strip(), v[eq + 1 :]
        if key in out:
            _fail(f"{what} 重复：「{key}」")
        out[key] = val
    return out


def _label(cfg: McpServerConfig) -> str:
    if cfg.url:
        header_keys = ", ".join(f"{k}=********" for k in (cfg.headers or {}))
        return f"http  {cfg.url}" + (f"   headers: {header_keys}" if header_keys else "")
    cmd = cfg.command or ""
    return f"stdio  {' '.join([cmd, *cfg.args])}" + (
        f"   env: {', '.join(cfg.env)}" if cfg.env else ""
    )


@app.command(name="list")
def list_cmd() -> None:
    """列出全局/项目两级已配置的 MCP 服务器（合并视图，header 掩码）。"""

    merged = load_mcp_config(os.getcwd())
    if not merged:
        typer.echo(
            "（无 MCP 服务器配置。添加：`delta-py mcp add <name> --command \"npx -y <server>\"`"
            " 或 `delta-py mcp add <name> --transport http --url <endpoint>`）"
        )
        return
    for name, cfg in merged.items():
        suffix = f"   timeoutMs={cfg.timeout_ms}" if cfg.timeout_ms else ""
        typer.echo(f"{name}  {_label(cfg)}{suffix}")
    typer.echo(
        f"\n共 {len(merged)} 个（全局与项目级合并视图，项目级同名覆盖全局；"
        "配置文件 ~/.delta-py/mcp.json 与 <项目>/.delta-py/mcp.json）"
    )


@app.command(name="add")
def add(
    name: Annotated[str, typer.Argument(help="服务器名（字母数字与 - _，2–64 位）")],
    transport: Annotated[str, typer.Option("--transport", help="stdio | http")] = "stdio",
    command: Annotated[
        str | None, typer.Option("--command", help='stdio 启动命令（如 "npx -y server"）')
    ] = None,
    url: Annotated[str | None, typer.Option("--url", help="streamable HTTP 端点")] = None,
    env: Annotated[
        list[str] | None, typer.Option("--env", help="stdio 环境变量 K=V，可重复")
    ] = None,
    header: Annotated[
        list[str] | None,
        typer.Option("--header", help="http 请求头 K=V，可重复（加密落盘）"),
    ] = None,
    timeout_ms: Annotated[
        str | None, typer.Option("--timeout-ms", help="per-call 超时（毫秒）")
    ] = None,
    project: Annotated[
        bool, typer.Option("--project", help="写入项目级 .delta-py/mcp.json（默认全局）")
    ] = False,
) -> None:
    """添加 MCP 服务器配置。"""

    if not _NAME_RE.match(name):
        _fail(f"名称「{name}」不合法：字母数字与 - _，字母数字开头，长度 2–64")
    cfg: McpServerConfig
    if transport == "stdio":
        if url:
            _fail("stdio 传输不接受 --url；请用 --command 或改用 --transport http")
        try:
            tokens = shlex.split(command or "")
        except ValueError as exc:
            _fail(f"--command 解析失败：{exc}")
        if not tokens:
            _fail('stdio 传输需要 --command "可执行文件 参数..."'
                  "（或改用 --transport http --url <endpoint>）")
        cfg = McpServerConfig(command=tokens[0], args=tokens[1:], env=_parse_kv(env, "env"))
    elif transport == "http":
        if command:
            _fail("http 传输不接受 --command")
        if not url or not url.strip():
            _fail("http 传输需要 --url <endpoint>（streamable HTTP）")
        headers = _parse_kv(header, "header")
        keystore = _keystore()
        cfg = McpServerConfig(
            url=url.strip(),
            headers={k: keystore.encrypt(v) for k, v in headers.items()} or None,
        )
    else:
        _fail(f"未知 transport「{transport}」：支持 stdio | http")
    if timeout_ms:
        try:
            n = int(timeout_ms)
        except ValueError:
            _fail("--timeout-ms 必须是正整数（毫秒）")
        if n <= 0:
            _fail("--timeout-ms 必须是正整数（毫秒）")
        cfg.timeout_ms = n

    scope = "project" if project else "global"
    try:
        servers = read_mcp_config_file(scope, project_root=os.getcwd())  # type: ignore[arg-type]
        if name in servers:
            typer.echo(f"⚠ 已有同名配置「{name}」，将覆盖原条目。")
        servers[name] = cfg
        written = save_mcp_config(servers, scope, project_root=os.getcwd())  # type: ignore[arg-type]
    except DeltaError as exc:
        _fail(exc.message)
    typer.echo(f"✔ 已写入 {written}")
    typer.echo(f"  {name}  {_label(cfg)}")
    if cfg.headers:
        typer.echo("  header 值已加密存储（enc:v1:），展示时仅显示掩码")
    typer.echo("  新配置在新会话生效。")


@app.command(name="remove")
def remove(
    name: Annotated[str, typer.Argument(help="服务器名")],
    project: Annotated[
        bool, typer.Option("--project", help="从项目级配置移除（默认全局）")
    ] = False,
) -> None:
    """移除 MCP 服务器配置。"""

    scope = "project" if project else "global"
    try:
        servers = read_mcp_config_file(scope, project_root=os.getcwd())  # type: ignore[arg-type]
    except DeltaError as exc:
        _fail(exc.message)
    if name not in servers:
        _fail(f"目标作用域（{scope}）的 mcp.json 中未找到「{name}」"
              "（列表见 delta-py mcp list 的合并视图）")
    del servers[name]
    written = save_mcp_config(servers, scope, project_root=os.getcwd())  # type: ignore[arg-type]
    typer.echo(f"✔ 已从 {written} 移除「{name}」。新会话生效。")


__all__ = ["app"]
