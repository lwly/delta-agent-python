"""``delta-py models``：Provider 配置管理（T05，对接 ProviderRegistry）。

命令形态对齐 TS 版 ``delta models``：``list / add / remove / test / default``。
``add`` 支持全量 flag 非交互（E2E/脚本用），缺省项回退交互式 Rich Prompt。
Registry 构造走模块级工厂 ``_registry()``（测试可注入隔离 HOME / 禁用 keyring）。
"""

from __future__ import annotations

import asyncio
import sys
from typing import Annotated

import rich.prompt
import typer
from rich.console import Console
from rich.table import Table

from delta_agent_core.providers.keystore import KeyStore
from delta_agent_core.providers.registry import (
    KNOWN_VENDORS,
    ProviderConfig,
    ProviderRegistry,
)
from delta_agent_shared import DeltaError

app = typer.Typer(name="models", help="Provider 配置管理（models.json）", no_args_is_help=True)

_VENDOR_NAMES = "/".join(KNOWN_VENDORS)


def _registry() -> ProviderRegistry:
    """测试注入点：默认用 KeyStore 自动探测（keyring 优先）。"""
    return ProviderRegistry(keystore=KeyStore())


def _fail(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(1)


@app.command(name="list")
def list_cmd() -> None:
    """列出已配置的 Provider（Key 掩码展示）。"""
    con = Console()
    table = Table(title="Providers")
    table.add_column("ID")
    table.add_column("Vendor")
    table.add_column("Base URL")
    table.add_column("Model")
    table.add_column("启用")
    table.add_column("默认")
    table.add_column("Key")
    for view in _registry().list():
        table.add_row(
            view.id,
            view.vendor,
            view.base_url or "-",
            view.model or "-",
            "✓" if view.enabled else "✗",
            "*" if view.default else "",
            view.key_masked,
        )
    con.print(table)


@app.command(name="add")
def add(
    provider_id: Annotated[str | None, typer.Argument(help="Provider id")] = None,
    vendor: Annotated[str | None, typer.Option("--vendor", help=f"厂商：{_VENDOR_NAMES}")] = None,
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    key: Annotated[str | None, typer.Option("--key", help="API Key（明文；也可交互输入）")] = None,
    set_default: Annotated[bool, typer.Option("--set-default", help="设为默认 Provider")] = False,
) -> None:
    """新增/更新 Provider 配置（Key 加密落盘）。"""
    con = Console()
    if provider_id is None:
        provider_id = rich.prompt.Prompt.ask("Provider id")
    if vendor is None:
        vendor = rich.prompt.Prompt.ask(f"Vendor（{_VENDOR_NAMES}）", choices=list(KNOWN_VENDORS))
    if vendor not in KNOWN_VENDORS:
        _fail(f"未知 vendor: {vendor}（可选：{_VENDOR_NAMES}）")
    if base_url is None:
        base_url = rich.prompt.Prompt.ask("Base URL（回车跳过用厂商默认）", default="") or None
    if model is None:
        model = rich.prompt.Prompt.ask("默认模型（回车跳过）", default="") or None
    if key is None:
        if not sys.stdin.isatty():
            # 非交互环境（CI/脚本）无法输密码提示，提前报错而非阻塞
            _fail("非交互环境需显式提供 --key")
        key = rich.prompt.Prompt.ask("API Key", password=True)
    assert provider_id is not None
    cfg = ProviderConfig(
        id=provider_id,
        vendor=KNOWN_VENDORS[vendor],
        base_url=base_url,
        model=model,
        default=set_default,
    )
    try:
        _registry().upsert(cfg, key=key)
    except DeltaError as exc:
        _fail(exc.message)
    con.print(f"[green]已保存 Provider {provider_id}[/green]")


@app.command(name="remove")
def remove(
    provider_id: Annotated[str, typer.Argument(help="Provider id")],
) -> None:
    """删除 Provider 配置。"""
    if not _registry().remove(provider_id):
        _fail(f"未找到 provider: {provider_id}")
    typer.echo(f"已删除 {provider_id}")


@app.command(name="default")
def set_default(
    provider_id: Annotated[str, typer.Argument(help="Provider id")],
) -> None:
    """设置默认 Provider（探测顺序最优先）。"""
    try:
        _registry().set_default(provider_id)
    except DeltaError as exc:
        _fail(exc.message)
    typer.echo(f"默认 Provider 已切换为 {provider_id}")


@app.command(name="test")
def test(
    provider_id: Annotated[str, typer.Argument(help="Provider id")],
    timeout: Annotated[float, typer.Option("--timeout", help="探测超时（秒）")] = 15.0,
) -> None:
    """连通性测试：默认模型 1-token 探测 / 未配置则列模型逐个探测。"""
    result = asyncio.run(_registry().test(provider_id, timeout_s=timeout))
    con = Console()
    if result.ok:
        con.print(
            f"[green]✓ {provider_id} 连通正常[/green]（{result.latency_ms}ms）{result.detail}"
        )
    else:
        con.print(f"[red]✗ {provider_id} 连通失败[/red]：{result.detail}")
        raise typer.Exit(1)


__all__ = ["app"]
