"""桌面通知测试（T13 验收②：三平台命令构造/转义/静默失败全绿）。

发送通道全伪造（runner 收集命令），零真实通知。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from delta_agent_core.notify import (
    MAX_BODY_CHARS,
    Notification,
    NotifyConfig,
    build_command,
    fold_body,
    load_notify_config,
    notify_async,
    notify_confirm_request,
    notify_run_done,
    notify_sync,
    save_notify_config,
)

FakeRunner = Callable[[list[str]], Awaitable[None]]


def test_fold_body_collapses_newlines() -> None:
    assert fold_body("a\nb\r\nc") == "a b c"


def test_fold_body_truncates() -> None:
    body = fold_body("x" * 500)
    assert len(body) <= MAX_BODY_CHARS
    assert body.endswith("…")


def test_darwin_command_and_quote_escape() -> None:
    cmd = build_command(
        Notification(kind="done", title='ti"tle', body='bo"dy\nnew'), platform="darwin"
    )
    assert cmd is not None and cmd[0] == "osascript"
    assert '\\"' in cmd[2]
    assert "display notification" in cmd[2]
    assert "\\n" not in cmd[2]


def test_win32_command_and_single_quote_escape() -> None:
    cmd = build_command(
        Notification(kind="done", title="it's", body="o'k"), platform="win32"
    )
    assert cmd is not None and cmd[0] == "powershell"
    assert "''" in cmd[-1]
    assert "ShowBalloonTip" in cmd[-1]


def test_linux_command() -> None:
    cmd = build_command(Notification(kind="done", title="t", body="b"), platform="linux")
    assert cmd == ["notify-send", "t", "b"]


def test_unknown_platform_noop() -> None:
    assert build_command(Notification(kind="done", title="t", body="b"), platform="freebsd") is None


async def test_notify_async_disabled() -> None:
    sent: list[list[str]] = []

    async def runner(argv: list[str]) -> None:
        sent.append(argv)

    config = NotifyConfig(enabled=False)
    ok = await notify_async(Notification(kind="done", title="t", body="b"), config, runner=runner)
    assert ok is False and sent == []


async def test_notify_async_kind_gate() -> None:
    """on_done/on_confirm 独立开关门控。"""
    sent: list[list[str]] = []

    async def runner(argv: list[str]) -> None:
        sent.append(argv)

    config = NotifyConfig(enabled=True, on_done=False, on_confirm=True)
    done = Notification(kind="done", title="t", body="b")
    confirm = Notification(kind="confirm", title="t", body="b")
    assert await notify_async(done, config, runner=runner) is False
    assert await notify_async(confirm, config, runner=runner) is True
    assert len(sent) == 1


async def test_notify_async_runner_error_silent() -> None:
    """runner 抛错 → 静默吞掉，不外传异常。"""

    async def runner(argv: list[str]) -> None:
        raise RuntimeError("notify backend exploded")

    config = NotifyConfig()
    ok = await notify_async(
        Notification(kind="done", title="t", body="b"), config, runner=runner
    )
    assert ok is True


async def test_notify_async_unknown_platform_false() -> None:
    config = NotifyConfig()
    assert (
        await notify_async(
            Notification(kind="done", title="t", body="b"), config, platform="sunos"
        )
        is False
    )


def test_notify_sync_smoke() -> None:
    sent: list[list[str]] = []

    async def runner(argv: list[str]) -> None:
        sent.append(argv)

    ok = notify_sync(
        Notification(kind="done", title="t", body="b"),
        NotifyConfig(),
        runner=runner,
        platform="linux",
    )
    assert ok is True and len(sent) == 1


def test_config_roundtrip(isolated_home) -> None:  # type: ignore[no-untyped-def]
    config = NotifyConfig(enabled=False, on_done=True, on_confirm=False, min_duration_ms=5000)
    save_notify_config(config)
    loaded, error = load_notify_config()
    assert error is None
    assert loaded == config


def test_config_missing_defaults(isolated_home) -> None:  # type: ignore[no-untyped-def]
    loaded, error = load_notify_config()
    assert error is None
    assert loaded == NotifyConfig()


def test_config_bad_json_degrades(isolated_home) -> None:  # type: ignore[no-untyped-def]
    from delta_agent_core.notify import notify_config_path

    path = notify_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad", encoding="utf-8")
    loaded, error = load_notify_config()
    assert loaded == NotifyConfig() and error is not None


def test_notify_run_done_duration_gate(isolated_home, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """min_duration_ms 门控：短任务不发。"""
    fired: list[Notification] = []

    def fake_fire(notification: Notification, config: NotifyConfig, **kw: object) -> None:
        fired.append(notification)

    monkeypatch.setattr("delta_agent_core.notify.notifier.fire_and_forget", fake_fire)
    notify_run_done("abcdefgh1234", 10_000)  # < 30000
    assert fired == []
    notify_run_done("abcdefgh1234", 45_000)
    assert len(fired) == 1 and fired[0].kind == "done"


def test_notify_confirm_request(isolated_home, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    fired: list[Notification] = []

    def fake_fire(notification: Notification, config: NotifyConfig, **kw: object) -> None:
        fired.append(notification)

    monkeypatch.setattr("delta_agent_core.notify.notifier.fire_and_forget", fake_fire)
    notify_confirm_request("run_command", reason="高危命令")
    assert len(fired) == 1
    assert fired[0].kind == "confirm"
    assert "run_command" in fired[0].body and "高危命令" in fired[0].body


def test_fire_and_forget_without_loop_silent() -> None:
    """无运行中事件循环（同步上下文）→ 静默放弃不抛。"""
    from delta_agent_core.notify import fire_and_forget

    fire_and_forget(Notification(kind="done", title="t", body="b"), NotifyConfig())


@pytest.mark.asyncio
async def test_fire_and_forget_inside_loop() -> None:
    """事件循环内 ensure_future 旁路不阻塞（冒烟）。"""
    from delta_agent_core.notify import fire_and_forget

    fire_and_forget(
        Notification(kind="done", title="t", body="b"),
        NotifyConfig(),
        runner=_null_runner,
    )
    await asyncio.sleep(0)


async def _null_runner(argv: list[str]) -> None:  # pragma: no cover
    return None
