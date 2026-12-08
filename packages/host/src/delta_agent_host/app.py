"""FastAPI host 装配（T08，P1-01，时序②）。

本模块的「host」指的是把 SessionService（core）暴露为本地 HTTP/SSE 服务的
装配层，**不是**业务逻辑本身（引擎/存储均在 core）。

安全约定：仅 127.0.0.1 监听（由 serve 命令绑定保证）；confirm 挂起-恢复经
``POST /api/sessions/{id}/confirm`` 回传 ConfirmResult（future map 协议）。

链路（时序②）：POST /api/sessions 创建 → POST .../messages 发消息（后台任务
驱动引擎，事件经 SessionHub.publish 扇出）→ GET .../events SSE 消费 → done
关流。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette.sse import EventSourceResponse

from delta_agent_core.changes.git_policy import as_commit_policy
from delta_agent_core.engine.base import RunInput
from delta_agent_core.server.api import ReadOnlyApi
from delta_agent_core.session import SessionService
from delta_agent_core.tools.base import ConfirmResult
from delta_agent_shared import ConfirmRequest

from .sse import event_stream
from .static import router as static_router

logger = logging.getLogger("delta_agent_host")


class CreateSessionBody(BaseModel):
    project_root: str = "."
    mode: str = "react"


class MessageBody(BaseModel):
    text: str


class ConfirmBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    request_id: str = Field(alias="requestId")
    approved: bool
    reason: str | None = None
    args: dict[str, Any] | None = None


class GitPolicyBody(BaseModel):
    policy: str = "suggest"
    message: str | None = None


class CheckoutBody(BaseModel):
    branch: str


class WorktreeBody(BaseModel):
    action: str = "create"  # create | remove


def create_app(
    service: SessionService | None = None,
    *,
    project_root: str = ".",
) -> FastAPI:
    """装配 FastAPI app。

    ``service`` 缺省时在 lifespan 内自建（Provider 走解析链，含
    ``DELTA_FAKE_PROVIDER``），confirm/ask_user 接 Web 挂起-恢复协议；
    注入时由调用方负责生命周期与交互通道（测试路径）。
    """
    owns_service = service is None
    created: SessionService | None = service
    pending_confirms: dict[str, asyncio.Future[ConfirmResult]] = {}
    runs: dict[str, asyncio.Task[None]] = {}

    async def _web_confirm(request: ConfirmRequest) -> ConfirmResult:
        """Web 确认通道：挂起 future，等待 POST /confirm 恢复（挂起-恢复协议）。"""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ConfirmResult] = loop.create_future()
        pending_confirms[request.id] = fut
        try:
            return await fut
        finally:
            pending_confirms.pop(request.id, None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal created
        if created is None:
            created = await SessionService.create(
                project_root=project_root, confirm=_web_confirm
            )
        app.state.service = created
        app.state.api = ReadOnlyApi(created.store)
        yield
        if owns_service and created is not None:
            await created.close()

    app = FastAPI(title="delta-py host", lifespan=lifespan, version="0.1.0")
    app.include_router(static_router)
    if created is not None:
        # 注入路径（测试）：ASGITransport 不跑 lifespan，直接挂上依赖并接通 Web 确认通道
        if created._confirm is None:  # noqa: SLF001 — 同仓装配层接线
            created.set_confirm(_web_confirm)
        app.state.service = created
        app.state.api = ReadOnlyApi(created.store)

    async def _drain_run(session_id: str, text: str) -> None:
        """后台驱动一次引擎 run（事件由 SessionService 内部 publish 扇出）。"""
        svc = app.state.service
        try:
            async for _ in svc.send(session_id, RunInput(text=text)):
                pass
        except Exception as exc:  # noqa: BLE001 — 后台 run 失败仅记日志
            logger.warning("后台 run 失败 session=%s: %s", session_id, exc)

    @app.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionBody) -> dict[str, str]:
        svc = app.state.service
        project_id = await svc.ensure_project(body.project_root)
        handle = await svc.open_session(project_id)
        return {"sessionId": handle.session_id, "projectId": project_id, "mode": handle.mode}

    @app.get("/api/projects/{project_id}/sessions")
    async def list_sessions(project_id: str) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        rows = await api.list_sessions(project_id)
        return {"sessions": [r.model_dump(by_alias=True) for r in rows]}

    @app.get("/api/sessions/{session_id}/messages")
    async def session_messages(session_id: str) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        messages = await api.session_messages(session_id)
        return {"messages": [m.model_dump(by_alias=True) for m in messages]}

    @app.get("/api/sessions/{session_id}/usage")
    async def session_usage(session_id: str) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        return (await api.usage_summary(session_id)).as_dict()

    @app.post("/api/sessions/{session_id}/messages")
    async def post_message(session_id: str, body: MessageBody) -> dict[str, bool]:
        svc = app.state.service
        row = await svc.store.get_session(session_id)
        if row is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        runs[session_id] = asyncio.create_task(_drain_run(session_id, body.text))
        return {"accepted": True}

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str) -> EventSourceResponse:
        svc = app.state.service
        return EventSourceResponse(event_stream(svc.hub.fanout(session_id)))

    @app.post("/api/sessions/{session_id}/confirm")
    async def confirm(session_id: str, body: ConfirmBody) -> dict[str, bool]:
        fut = pending_confirms.get(body.request_id)
        if fut is None or fut.done():
            raise HTTPException(status_code=404, detail="确认请求不存在或已恢复")
        fut.set_result(
            ConfirmResult(approved=body.approved, reason=body.reason, args=body.args)
        )
        return {"ok": True}

    @app.get("/api/search")
    async def search(q: str, project_id: str | None = None, limit: int = 20) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        hits = await api.search(q, project_id=project_id, limit=limit)
        return {
            "hits": [
                {
                    "sessionId": h.session_id,
                    "seq": h.seq,
                    "role": h.role,
                    "content": h.content,
                }
                for h in hits
            ]
        }

    # ── git / worktree 会话隔离（T09，P1-09 + P1-20）──────────────────────────
    # 约定：运行中禁切 → 409；git 操作失败不抛 → 200 {ok: false, reason}

    def _get_service() -> SessionService:
        service: SessionService = app.state.service
        return service

    def _ensure_idle_409(session_id: str) -> None:
        svc = _get_service()
        if session_id in svc.hub.running_sessions():
            raise HTTPException(status_code=409, detail="会话正在运行中，禁止切换分支/工作树")

    @app.get("/api/sessions/{session_id}/git")
    async def session_git_status(session_id: str) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        return await svc.git_status(session_id)

    @app.post("/api/sessions/{session_id}/git")
    async def session_git_policy(session_id: str, body: GitPolicyBody) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        _ensure_idle_409(session_id)
        outcome = await svc.run_commit_policy(
            session_id, as_commit_policy(body.policy), message=body.message
        )
        return {"ok": outcome.ok, "reason": outcome.reason, "suggestion": outcome.suggestion}

    @app.get("/api/sessions/{session_id}/branches")
    async def session_branches(session_id: str) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        outcome = await svc.list_branches(session_id)
        if not outcome.ok:
            return {"ok": False, "reason": outcome.reason, "branches": []}
        return {
            "ok": True,
            "branches": [ln for ln in outcome.stdout.splitlines() if ln.strip()],
        }

    @app.post("/api/sessions/{session_id}/checkout")
    async def session_checkout(session_id: str, body: CheckoutBody) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        _ensure_idle_409(session_id)
        outcome = await svc.checkout_branch(session_id, body.branch)
        return {"ok": outcome.ok, "reason": outcome.reason}

    @app.post("/api/sessions/{session_id}/worktree")
    async def session_worktree(session_id: str, body: WorktreeBody) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        _ensure_idle_409(session_id)
        if body.action == "create":
            outcome = await svc.attach_worktree(session_id)
        elif body.action == "remove":
            outcome = await svc.detach_worktree(session_id)
        else:
            raise HTTPException(status_code=400, detail="action 仅支持 create/remove")
        return {"ok": outcome.ok, "reason": outcome.reason}

    return app


__all__ = ["ConfirmBody", "create_app"]
