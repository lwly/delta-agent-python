"""``delta-py logs``：查看本地 serve 运行日志（T15，P1-24）。

本命令读取 ``~/.delta-py/logs/`` 下**最新的** ``serve-YYYYMMDD.log``
（单行格式），``--follow`` 轮询追加新行（Ctrl+C 退出）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Annotated

import typer

from delta_agent_shared import ConfigDirs


def _latest_serve_log(logs_dir: Path) -> Path | None:
    if not logs_dir.is_dir():
        return None
    candidates = sorted(logs_dir.glob("serve-*.log"))
    return candidates[-1] if candidates else None


def logs(
    limit: Annotated[int, typer.Option("--limit", help="显示最近 N 行")] = 50,
    follow: Annotated[bool, typer.Option("--follow", help="持续跟随新日志")] = False,
) -> None:
    """查看 serve 运行日志（--follow 跟随；日志永不影响主流程，读取失败仅提示）。"""
    logs_dir = ConfigDirs.user_dir() / "logs"
    path = _latest_serve_log(logs_dir)
    if path is None:
        typer.echo(f"暂无 serve 日志（目录不存在或为空）：{logs_dir}")
        return
    typer.echo(f"[dim]读取 {path}[/dim]")
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        typer.echo(f"读取失败：{exc}", err=True)
        raise typer.Exit(1) from None
    for line in lines[-limit:]:
        typer.echo(line)
    if not follow:
        return
    position = len(lines)
    try:
        while True:
            time.sleep(1.0)
            try:
                current = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in current[position:]:
                typer.echo(line)
            position = len(current)
            # 跨日滚动：出现更新的 serve 日志时切换
            newer = _latest_serve_log(logs_dir)
            if newer is not None and newer != path:
                path = newer
                position = 0
                typer.echo(f"[dim]切换到 {path}[/dim]")
    except KeyboardInterrupt:
        pass


__all__ = ["logs"]
