"""``delta-py notify``：桌面通知管理（T13，P1-23）。

本模块的「notify 命令」指 notify.json 的查看/开关/测试发送，不是通知内容
编排（触发点在入口层：done finally + confirm 回调）。
"""

from __future__ import annotations

import typer

from delta_agent_core.notify import (
    Notification,
    NotifyConfig,
    load_notify_config,
    notify_config_path,
    notify_sync,
    save_notify_config,
)

notify_app = typer.Typer(help="桌面通知（status/enable/disable/test）")


@notify_app.command("status")
def status_cmd() -> None:
    """查看通知配置与平台支持。"""
    import sys

    config, error = load_notify_config()
    backend = {"darwin": "osascript", "win32": "powershell", "linux": "notify-send"}.get(
        sys.platform, "no-op"
    )
    typer.echo(f"配置文件：{notify_config_path()}")
    if error:
        typer.echo(f"（配置读取降级：{error}）")
    typer.echo(
        f"enabled={config.enabled} on_done={config.on_done} "
        f"on_confirm={config.on_confirm} min_duration_ms={config.min_duration_ms}"
    )
    typer.echo(f"平台后端：{backend}")


def _set_enabled(enabled: bool) -> None:
    config, _error = load_notify_config()
    config.enabled = enabled
    save_notify_config(config)
    typer.echo(f"桌面通知已{'开启' if enabled else '关闭'}")


@notify_app.command("enable")
def enable_cmd() -> None:
    """开启桌面通知。"""
    _set_enabled(True)


@notify_app.command("disable")
def disable_cmd() -> None:
    """关闭桌面通知。"""
    _set_enabled(False)


@notify_app.command("test")
def test_cmd() -> None:
    """发送一条测试通知（静默失败不报错，仅回显是否派发命令）。"""
    import sys

    config, _error = load_notify_config()
    sent = notify_sync(
        Notification(
            kind="done", title="delta-py 测试通知", body="如果你看到了这条通知，桌面通知工作正常"
        ),
        config or NotifyConfig(),
        platform=sys.platform,
    )
    typer.echo("已派发测试通知" if sent else "未派发（开关关闭或平台无后端）")


__all__ = ["notify_app"]
