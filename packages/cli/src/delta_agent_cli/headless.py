"""headless 单发模式与完整退出码协议（T08，P1-06）。

本模块的「headless」指的是无终端交互的一次性任务执行（``--json`` 结构化报告），
不是 Web host 的 serve 运行时。

退出码 0–5（对齐 errors.py 契约；判定口径见交接文档 T08 决策口径）：
- 0 成功；
- 1 配置/一般错误（Provider 解析失败、会话编排异常，由命令层捕获）；
- 2 引擎致命（error 事件终止且非轮次上限）；
- 3 达最大轮次上限（ReactEngine 终止文案「已达最大轮次上限」为判定契约）；
- 4 预算耗尽（service.budget_exhausted）；
- 5 SIGINT（KeyboardInterrupt）。

无确认通道（fail-safe 自动拒绝）：headless 下 confirm 档工具不会被人工批准。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from delta_agent_core.engine.base import RunInput
from delta_agent_core.logging.logger import FileSink, RunLog
from delta_agent_core.notify import notify_run_done
from delta_agent_core.session import SessionHandle, SessionService
from delta_agent_shared import (
    EXIT_BUDGET_EXHAUSTED,
    EXIT_ENGINE_FATAL,
    EXIT_GENERIC_ERROR,
    EXIT_INTERRUPTED,
    EXIT_MAX_TURNS,
    EXIT_OK,
    AgentEvent,
    ImageAttachment,
)

from .ui.renderer import StreamRenderer

_MAX_TURNS_MARK = "已达最大轮次上限"


def attach_run_archive(service: SessionService, session_id: str) -> None:
    """headless 留档（T15 P1-24）：``~/.delta-py/logs/runs/<HHmmss>-<sid8>.log``。

    cron 子进程即 ``delta-py run``，自动获得留档。留档失败静默（RunLog 自身
    吞写异常），绝不影响任务执行。
    """
    from datetime import datetime
    from pathlib import Path

    from delta_agent_shared import ConfigDirs

    runs_dir = Path(ConfigDirs.user_dir()) / "logs" / "runs"
    stamp = datetime.now().strftime("%H%M%S")
    service.run_log = RunLog(sinks=[FileSink(runs_dir / f"{stamp}-{session_id[:8]}.log")])


@dataclass
class HeadlessReport:
    """--json 结构化报告（P1-06 完整协议）。"""

    status: str = "completed"
    session_id: str = ""
    result: str = ""
    tool_calls: list[dict[str, str]] = field(default_factory=list)
    usage: dict[str, float] = field(default_factory=dict)
    error_code: str = ""

    def to_json(self) -> str:
        return json.dumps(
            {
                "status": self.status,
                "sessionId": self.session_id,
                "result": self.result,
                "toolCalls": self.tool_calls,
                "usage": self.usage,
                "errorCode": self.error_code,
            },
            ensure_ascii=False,
        )


async def run_headless(
    service: SessionService,
    handle: SessionHandle,
    text: str,
    *,
    json_output: bool = False,
    renderer: StreamRenderer | None = None,
    images: list[ImageAttachment] | None = None,
) -> int:
    """单发执行一次任务并返回退出码（0–5 完整协议）。

    ``json_output=True`` 时不做终端渲染，结束后向 stdout 输出 JSON 报告
    （stdout 属输出契约，日志走 stderr）。``images`` 为随本次消息发送的
    图片附件（T14 P1-21）。
    """
    exit_code, report = await run_headless_report(
        service, handle, text, json_output=json_output, renderer=renderer, images=images
    )
    if json_output:
        print(report.to_json())
    return exit_code


async def run_headless_report(
    service: SessionService,
    handle: SessionHandle,
    text: str,
    *,
    json_output: bool = False,
    renderer: StreamRenderer | None = None,
    images: list[ImageAttachment] | None = None,
) -> tuple[int, HeadlessReport]:
    """headless 内核（T15 evals 复用）：返回 (退出码, 结构化报告)，不做终端输出。"""
    report = HeadlessReport(session_id=handle.session_id)
    import time as _time

    started = _time.monotonic()
    try:
        # F-27 SessionStart（fire-and-forget；headless 钩子失败不影响执行）
        if service.hooks is not None and service.hooks.has("SessionStart"):
            asyncio.ensure_future(
                service.hooks.emit(
                    "SessionStart", session_id=handle.session_id, project_id=handle.project_id
                )
            )
        stream = service.send(handle.session_id, RunInput(text=text, images=images))
        async for ev in stream:
            _accumulate(ev, report)
            if not json_output and renderer is not None:
                await renderer.handle(ev)
    except KeyboardInterrupt:
        report.status = "interrupted"
        report.error_code = "interrupted"
        return EXIT_INTERRUPTED, report
    except Exception as exc:  # noqa: BLE001 — 会话编排异常 → 退出码 1
        report.status = "failed"
        report.result = str(exc)
        report.error_code = "generic_error"
        return EXIT_GENERIC_ERROR, report
    finally:
        # F-33 桌面通知：done finally 触发点（入口层，时长门控在 notifier）
        notify_run_done(
            handle.session_id,
            int((_time.monotonic() - started) * 1000),
            ok=report.status not in ("failed", "interrupted"),
        )
        # F-27 Stop + SessionEnd：headless run 起止（ Stop 先于 SessionEnd）
        if service.hooks is not None:
            try:
                if service.hooks.has("Stop"):
                    await service.hooks.emit(
                        "Stop", session_id=handle.session_id, project_id=handle.project_id
                    )
                if service.hooks.has("SessionEnd"):
                    await service.hooks.emit(
                        "SessionEnd", session_id=handle.session_id, project_id=handle.project_id
                    )
            except Exception:  # noqa: BLE001 — 生命周期钩子绝不影响退出码
                pass

    if service.budget_exhausted:
        report.status = "budget_exhausted"
        report.error_code = "budget_exhausted"
        exit_code = EXIT_BUDGET_EXHAUSTED
    elif report.status == "failed":
        if _MAX_TURNS_MARK in report.result:
            report.error_code = "max_turns"
            exit_code = EXIT_MAX_TURNS
        else:
            report.error_code = "engine_fatal"
            exit_code = EXIT_ENGINE_FATAL
    else:
        exit_code = EXIT_OK
    return exit_code, report


def _accumulate(ev: AgentEvent, report: HeadlessReport) -> None:
    if ev.type == "text_delta" and ev.text:
        report.result += ev.text
    elif ev.type == "tool_call_start" and ev.call is not None:
        report.tool_calls.append({"id": ev.call.id, "name": ev.call.name})
    elif ev.type == "usage_summary" and ev.usage is not None:
        report.usage = {
            "inputTokens": ev.usage.input_tokens,
            "outputTokens": ev.usage.output_tokens,
            "cost": ev.usage.cost,
        }
    elif ev.type == "error":
        report.status = "failed"
        report.result = ev.error.message if ev.error else "unknown error"


__all__ = ["HeadlessReport", "run_headless", "run_headless_report"]
