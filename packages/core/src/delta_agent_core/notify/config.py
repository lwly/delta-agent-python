"""notify.json 配置（T13，P1-23）：``~/.delta-py/notify.json``。

本模块的「通知配置」指的是用户级 notify.json（enabled/on_done/on_confirm/
min_duration_ms），不是项目级配置（桌面通知仅用户级）。

缺失文件/坏 JSON 均降级为缺省配置（读不抛错）；写入仅在 CLI enable/disable
时发生（整份落盘，tmp+rename 原子写）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from delta_agent_shared import ConfigDirs

#: on_done 触发的最短运行时长（毫秒）——瞬时任务不打扰
DEFAULT_MIN_DURATION_MS = 30_000


@dataclass
class NotifyConfig:
    """通知配置。``kind`` 两个触发点独立开关。"""

    enabled: bool = True
    on_done: bool = True
    on_confirm: bool = True
    min_duration_ms: int = DEFAULT_MIN_DURATION_MS

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> NotifyConfig:
        return cls(
            enabled=bool(raw.get("enabled", True)),
            on_done=bool(raw.get("on_done", True)),
            on_confirm=bool(raw.get("on_confirm", True)),
            min_duration_ms=int(raw.get("min_duration_ms", DEFAULT_MIN_DURATION_MS)),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "on_done": self.on_done,
            "on_confirm": self.on_confirm,
            "min_duration_ms": self.min_duration_ms,
        }


def notify_config_path() -> Path:
    return ConfigDirs.user_file("notify")


def load_notify_config(path: Path | None = None) -> tuple[NotifyConfig, str | None]:
    """加载配置，返回 ``(config, error)``；缺失/坏 JSON 降级为缺省值。"""
    file = path if path is not None else notify_config_path()
    if not file.exists():
        return NotifyConfig(), None
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return NotifyConfig(), "配置不是对象"
        return NotifyConfig.from_dict(raw), None
    except Exception as exc:  # noqa: BLE001 — 坏配置降级不抛
        return NotifyConfig(), str(exc)


def save_notify_config(config: NotifyConfig, path: Path | None = None) -> None:
    """整份落盘（tmp + os.replace 原子写）。"""
    file = path if path is not None else notify_config_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, file)


__all__ = [
    "DEFAULT_MIN_DURATION_MS",
    "NotifyConfig",
    "load_notify_config",
    "notify_config_path",
    "save_notify_config",
]
