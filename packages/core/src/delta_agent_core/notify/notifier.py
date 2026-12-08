"""桌面通知发送（T13，P1-23）：三平台命令构造 + fire-and-forget 发送。

本模块的「发送」指的是 spawn OS 原生通知工具的子进程，不是调用第三方
推送服务。后端零依赖：

- darwin：``osascript -e 'display notification ...'``（正文/标题双引号转义）；
- win32：``powershell`` BalloonTip（单引号翻倍转义）；
- linux：``notify-send``；
- 其它平台：no-op（构造返回 None）。

发送 fire-and-forget：detached 子进程、10s 强杀、任何错误静默——通知失败
永不影响主流程。正文换行折叠 + 截断 200 字符。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .config import NotifyConfig, load_notify_config

#: 正文截断上限（字符）
MAX_BODY_CHARS = 200
#: 子进程强杀超时（秒）
SEND_TIMEOUT_S = 10.0

NotifyKind = str  # "done" | "confirm"
NotifyRunner = Callable[[list[str]], Awaitable[None]]


@dataclass
class Notification:
    """一条待发送通知。"""

    kind: NotifyKind  # done / confirm
    title: str
    body: str


def fold_body(body: str) -> str:
    """正文换行折叠为空格并截断 200 字符。"""
    folded = " ".join(body.split())
    if len(folded) > MAX_BODY_CHARS:
        folded = folded[: MAX_BODY_CHARS - 1] + "…"
    return folded


def _escape_darwin(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _escape_win32(text: str) -> str:
    return text.replace("'", "''")


def build_command(
    notification: Notification,
    *,
    platform: str | None = None,
) -> list[str] | None:
    """构造平台通知命令（纯函数，argv 有序数组）；无可用后端返回 None。

    ``platform`` 供测试覆盖，缺省取 ``sys.platform``。
    """
    plat = platform if platform is not None else sys.platform
    title = fold_body(notification.title)
    body = fold_body(notification.body)
    if plat == "darwin":
        script = (
            f'display notification "{_escape_darwin(body)}" '
            f'with title "{_escape_darwin(title)}"'
        )
        return ["osascript", "-e", script]
    if plat == "win32":
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(5000, '{_escape_win32(title)}', "
            f"'{_escape_win32(body)}', 'Info')"
        )
        return ["powershell", "-NoProfile", "-Command", script]
    if plat.startswith("linux"):
        return ["notify-send", title, body]
    return None


async def notify_async(
    notification: Notification,
    config: NotifyConfig,
    *,
    runner: NotifyRunner | None = None,
    platform: str | None = None,
) -> bool:
    """发送一条通知；返回是否真正派发了命令（错误静默，永不抛）。

    ``runner`` 供测试注入 fake 发送通道；缺省 spawn detached 子进程。
    """
    if not config.enabled:
        return False
    if notification.kind == "done" and not config.on_done:
        return False
    if notification.kind == "confirm" and not config.on_confirm:
        return False
    command = build_command(notification, platform=platform)
    if command is None:
        return False
    if runner is not None:
        try:
            await runner(command)
        except Exception:  # noqa: BLE001 — 通知失败静默
            pass
        return True
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=SEND_TIMEOUT_S)
        except TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        return True
    except Exception:  # noqa: BLE001 — 通知失败静默（入口层 fire-and-forget）
        return False


def notify_sync(
    notification: Notification,
    config: NotifyConfig,
    *,
    runner: NotifyRunner | None = None,
    platform: str | None = None,
) -> bool:
    """同步发送（CLI test 命令用；内部短启事件循环）。"""
    return asyncio.run(notify_async(notification, config, runner=runner, platform=platform))


def fire_and_forget(
    notification: Notification,
    config: NotifyConfig,
    *,
    runner: NotifyRunner | None = None,
) -> None:
    """入口层触发点（done finally / confirm 回调）：ensure_future 旁路，永不阻塞。"""
    try:
        asyncio.ensure_future(notify_async(notification, config, runner=runner))
    except RuntimeError:
        # 无运行中事件循环（同步上下文）——静默放弃，通知绝不影响主流程
        pass


def notify_run_done(session_id: str, duration_ms: int, *, ok: bool = True) -> None:
    """入口层触发点①：一次 run 结束（done finally）。

    门控：enabled + on_done + 运行时长 ≥ min_duration_ms（瞬时任务不打扰）。
    """
    config, _err = load_notify_config()
    if not config.enabled or not config.on_done:
        return
    if duration_ms < config.min_duration_ms:
        return
    title = "任务完成" if ok else "任务异常结束"
    body = f"session {session_id[:8]} 运行结束（{duration_ms / 1000:.0f}s）"
    fire_and_forget(Notification(kind="done", title=title, body=body), config)


def notify_confirm_request(tool_name: str, reason: str = "") -> None:
    """入口层触发点②：confirm 挂起等待人工确认。"""
    config, _err = load_notify_config()
    if not config.enabled or not config.on_confirm:
        return
    body = f"请求执行 {tool_name}" + (f"：{reason[:120]}" if reason else "")
    fire_and_forget(Notification(kind="confirm", title="等待确认", body=body), config)


__all__ = [
    "MAX_BODY_CHARS",
    "SEND_TIMEOUT_S",
    "Notification",
    "build_command",
    "fire_and_forget",
    "fold_body",
    "notify_async",
    "notify_confirm_request",
    "notify_run_done",
    "notify_sync",
]
