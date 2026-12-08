"""F-33 桌面通知（T13，P1-23）：系统级通知，后端零依赖。

本模块的「桌面通知」指的是 OS 原生通知（osascript/PowerShell/notify-send），
不是 CLI 终端输出或 Web UI 消息。

触发点全在**入口层**（done finally + confirm 回调），引擎零改动；发送为
fire-and-forget（detached 子进程、10s 强杀、错误静默永不抛）。
"""

from .config import NotifyConfig, load_notify_config, notify_config_path, save_notify_config
from .notifier import (
    MAX_BODY_CHARS,
    Notification,
    NotifyKind,
    build_command,
    fire_and_forget,
    fold_body,
    notify_async,
    notify_confirm_request,
    notify_run_done,
    notify_sync,
)

__all__ = [
    "MAX_BODY_CHARS",
    "Notification",
    "NotifyConfig",
    "NotifyKind",
    "build_command",
    "fire_and_forget",
    "fold_body",
    "load_notify_config",
    "notify_async",
    "notify_confirm_request",
    "notify_config_path",
    "notify_run_done",
    "notify_sync",
    "save_notify_config",
]
