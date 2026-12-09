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
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette.sse import EventSourceResponse  # type: ignore[attr-defined] # noqa: I001

from delta_agent_core.changes.git_policy import as_commit_policy
from delta_agent_core.cron import CronJob, CronStore
from delta_agent_core.cron.parse import CronParseError
from delta_agent_core.cron.runner import RunSkip, run_job
from delta_agent_core.cron.scheduler import CronScheduler
from delta_agent_core.engine.base import RunInput
from delta_agent_core.notify import notify_confirm_request, notify_run_done
from delta_agent_core.onboarding.index import maybe_onboard
from delta_agent_core.server.api import ReadOnlyApi
from delta_agent_core.session import SessionService
from delta_agent_core.tools.base import ConfirmResult
from delta_agent_core.usage import UsageStore, normalize_range
from delta_agent_shared import ConfirmRequest, DeltaError, ImageAttachment, StorageError
from delta_agent_shared.types import CamelModel

from .sse import event_stream
from .static import router as static_router

logger = logging.getLogger("delta_agent_host")


class CreateSessionBody(CamelModel):
    # CamelModel（populate_by_name + camelCase 别名）：普通 BaseModel 下
    # "projectRoot" 不会映射到 project_root，曾恒为默认 "."（T14 onboarding 触发暴露）
    project_root: str = "."
    mode: str = "react"


class AttachmentBody(CamelModel):
    """消息图片附件（camelCase 别名；服务端做魔数/限额二次校验）。"""

    media_type: str
    data_b64: str


class MessageBody(BaseModel):
    text: str
    attachments: list[AttachmentBody] = []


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


class RouterBody(BaseModel):
    goal: str
    executor: str | None = None


class WorkerTaskBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    goal: str
    acceptance: str = ""
    executor: str = ""
    permission_mode: str = "default"
    router_session_id: str | None = Field(default=None, alias="routerSessionId")
    depends_on: list[str] = Field(default_factory=list, alias="dependsOn")


class InboxBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    action: str = "deliver"  # deliver
    router_session_id: str | None = Field(default=None, alias="routerSessionId")


def _worker_task_json(t) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    return {
        "id": t.id,
        "routerSessionId": t.router_session_id,
        "goal": t.goal,
        "acceptance": t.acceptance,
        "executor": t.executor,
        "permissionMode": t.permission_mode,
        "status": t.status,
        "dependsOn": t.depends_on,
        "artifacts": t.artifacts,
        "resultSummary": t.result_summary,
        "failureKind": t.failure_kind,
        "attempt": t.attempt,
        "workerSessionId": t.worker_session_id,
        "createdAt": t.created_at,
        "updatedAt": t.updated_at,
    }


class CronBody(BaseModel):
    name: str
    cron: str
    prompt: str
    cwd: str = "."
    enabled: bool = True
    max_cost_usd: float | None = None
    permission: str = "default"
    valid_from: str | None = None
    valid_until: str | None = None


class CronPatchBody(BaseModel):
    enabled: bool


def create_app(
    service: SessionService | None = None,
    *,
    project_root: str = ".",
    cron_mode: str | None = None,
) -> FastAPI:
    """装配 FastAPI app。

    ``service`` 缺省时在 lifespan 内自建（Provider 走解析链，含
    ``DELTA_FAKE_PROVIDER``），confirm/ask_user 接 Web 挂起-恢复协议；
    注入时由调用方负责生命周期与交互通道（测试路径）。

    ``cron_mode``：``auto`` 托管 cron 调度器 / ``off`` 关闭；缺省读环境变量
    ``DELTA_CRON_MODE``（serve 命令写入），再缺省 auto。
    """
    owns_service = service is None
    created: SessionService | None = service
    pending_confirms: dict[str, asyncio.Future[ConfirmResult]] = {}
    runs: dict[str, asyncio.Task[None]] = {}
    pumps: dict[str, asyncio.Task[None]] = {}
    dispatchers: dict[str, Any] = {}  # project_id → RouterDispatcher（惰性装配）
    if cron_mode is None:
        import os

        cron_mode = os.environ.get("DELTA_CRON_MODE", "auto")
    scheduler_task: asyncio.Task[None] | None = None

    async def _web_confirm(request: ConfirmRequest) -> ConfirmResult:
        """Web 确认通道：挂起 future，等待 POST /confirm 恢复（挂起-恢复协议）。"""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[ConfirmResult] = loop.create_future()
        pending_confirms[request.id] = fut
        # F-33 桌面通知：confirm 回调触发点（入口层，fire-and-forget）
        notify_confirm_request(request.tool, reason=request.reason)
        try:
            return await fut
        finally:
            pending_confirms.pop(request.id, None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal created, scheduler_task
        if created is None:
            created = await SessionService.create(
                project_root=project_root, confirm=_web_confirm, interactive=True
            )
            # T15 P1-24：serve 日志通道（结构化进内存/SSE，单行落盘按日文件）
            from pathlib import Path

            from delta_agent_core.logging.logger import DailyFileSink, RunLog
            from delta_agent_shared import ConfigDirs

            created.run_log = RunLog(
                sinks=[DailyFileSink(Path(ConfigDirs.user_dir()) / "logs")]
            )
        app.state.service = created
        app.state.api = ReadOnlyApi(created.store)
        if cron_mode == "auto":
            scheduler = CronScheduler(CronStore())
            scheduler_task = asyncio.create_task(scheduler.run_forever())
        yield
        for pump in pumps.values():
            pump.cancel()
        if scheduler_task is not None:
            scheduler_task.cancel()
        if owns_service and created is not None:
            await created.close()

    app = FastAPI(title="delta-py host", lifespan=lifespan, version="0.1.0")
    if created is not None:
        # 注入路径（测试）：ASGITransport 不跑 lifespan，直接挂上依赖并接通 Web 确认通道
        if created._confirm is None:  # noqa: SLF001 — 同仓装配层接线
            created.set_confirm(_web_confirm)
        app.state.service = created
        app.state.api = ReadOnlyApi(created.store)

    async def _drain_run(session_id: str, text: str, images: list[Any] | None = None) -> None:
        """后台驱动一次引擎 run（事件由 SessionService 内部 publish 扇出）。"""
        svc = app.state.service
        import time as _time

        started = _time.monotonic()
        ok = True
        try:
            async for _ in svc.send(session_id, RunInput(text=text, images=images)):
                pass
        except Exception as exc:  # noqa: BLE001 — 后台 run 失败仅记日志
            ok = False
            logger.warning("后台 run 失败 session=%s: %s", session_id, exc)
        finally:
            # F-33 桌面通知：done finally 触发点（入口层，时长门控在 notifier）
            notify_run_done(session_id, int((_time.monotonic() - started) * 1000), ok=ok)
            # F-27 Stop：每次 run 结束（含失败）触发
            if svc.hooks is not None and svc.hooks.has("Stop"):
                try:
                    await svc.hooks.emit("Stop", session_id=session_id)
                except Exception:  # noqa: BLE001 — 生命周期钩子绝不影响主流程
                    pass

    @app.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/sessions")
    async def create_session(body: CreateSessionBody) -> dict[str, str]:
        svc = app.state.service
        project_id = await svc.ensure_project(body.project_root)
        handle = await svc.open_session(project_id)
        # F-27 SessionStart（fire-and-forget；钩子失败不影响建会话）
        if svc.hooks is not None and svc.hooks.has("SessionStart"):
            asyncio.ensure_future(
                svc.hooks.emit("SessionStart", session_id=handle.session_id, project_id=project_id)
            )
        # T14 P1-18：会话创建返回后 fire-and-forget 触发 onboarding（失败静默留 pending）
        asyncio.ensure_future(maybe_onboard(svc.provider, body.project_root))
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
        images: list[ImageAttachment] | None = None
        if body.attachments:
            # T14 P1-21：前端预检属后续 web 包，服务端二次校验本批做
            from delta_agent_core.media.images import validate_attachments

            try:
                images = validate_attachments(
                    [
                        ImageAttachment(media_type=a.media_type, data_b64=a.data_b64)
                        for a in body.attachments
                    ]
                )
            except DeltaError as exc:
                raise HTTPException(status_code=400, detail=exc.message) from None
        runs[session_id] = asyncio.create_task(_drain_run(session_id, body.text, images))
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
        fut.set_result(ConfirmResult(approved=body.approved, reason=body.reason, args=body.args))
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

    # ── T10 P1-15：会话内后台命令 ─────────────────────────────────────────────
    # 约定：跨会话/不存在 → 404；后台通道未装配 → 501

    def _background_or_501(svc: SessionService):  # type: ignore[no-untyped-def]
        if svc.background is None:
            raise HTTPException(status_code=501, detail="后台命令通道未装配")
        return svc.background

    @app.get("/api/sessions/{session_id}/background-tasks")
    async def list_background_tasks(session_id: str) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        manager = _background_or_501(svc)
        tasks = manager.list_for_session(session_id)
        return {
            "tasks": [
                {
                    "id": t.id,
                    "command": t.command,
                    "description": t.description,
                    "status": t.status,
                    "exitCode": t.exit_code,
                    "killedByUser": t.killed_by_user,
                    "startedAt": t.started_at,
                    "finishedAt": t.finished_at,
                }
                for t in tasks
            ]
        }

    @app.delete("/api/sessions/{session_id}/background-tasks")
    async def kill_background_tasks(session_id: str, task_id: str | None = None) -> dict[str, Any]:
        svc = _get_service()
        if await svc.store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        manager = _background_or_501(svc)
        if task_id:
            task = manager.get(task_id)
            if task is None or task.session_id != session_id:
                raise HTTPException(status_code=404, detail="后台任务不存在")
            killed = await manager.kill(task_id)
            return {"ok": killed}
        count = 0
        for t in manager.list_for_session(session_id):
            if t.status == "running":
                count += int(await manager.kill(t.id))
        return {"ok": True, "killed": count}

    # ── T10 P1-16：Router / Worker / Inbox ────────────────────────────────────

    def _dispatcher_for(project_id: str, project_root: str):  # type: ignore[no-untyped-def]
        from delta_agent_core.router.dispatcher import RouterDispatcher

        svc = _get_service()
        dispatcher = dispatchers.get(project_id)
        if dispatcher is None:
            dispatcher = RouterDispatcher(
                svc.store,
                svc.provider,
                project_root=project_root,
                default_executor=svc._model,  # noqa: SLF001 — 同仓装配层接线
            )
            dispatchers[project_id] = dispatcher
        return dispatcher

    @app.get("/api/projects/{project_id}/router")
    async def list_router_sessions(project_id: str) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        sessions = await api.router_sessions(project_id)
        return {
            "sessions": [
                {
                    "sessionId": s.id,
                    "title": s.title,
                    "model": s.model,
                    "status": s.status,
                    "createdAt": s.created_at,
                }
                for s in sessions
            ]
        }

    @app.post("/api/projects/{project_id}/router")
    async def create_router(project_id: str, body: RouterBody) -> dict[str, Any]:
        svc = _get_service()
        project = await svc.store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        dispatcher = _dispatcher_for(project_id, project.root_path)
        session_id = await dispatcher.create_router_session(
            project_id, body.goal, executor=body.executor or ""
        )
        pumps[session_id] = asyncio.create_task(_drain_pump(dispatcher, session_id))
        return {"sessionId": session_id, "projectId": project_id}

    @app.get("/api/projects/{project_id}/worker-tasks")
    async def list_worker_tasks(
        project_id: str, router_session_id: str | None = None
    ) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        tasks = await api.worker_tasks(project_id, router_session_id=router_session_id)
        return {"tasks": [_worker_task_json(t) for t in tasks]}

    @app.post("/api/projects/{project_id}/worker-tasks")
    async def enqueue_worker_task(project_id: str, body: WorkerTaskBody) -> dict[str, Any]:
        svc = _get_service()
        project = await svc.store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        dispatcher = _dispatcher_for(project_id, project.root_path)
        router_session_id = body.router_session_id
        if router_session_id is None:
            router_sessions = await app.state.api.router_sessions(project_id)
            if not router_sessions:
                raise HTTPException(
                    status_code=400, detail="无 Router 会话：请先 POST /router 创建"
                )
            router_session_id = router_sessions[0].id
        elif (await svc.store.get_session(router_session_id)) is None:
            raise HTTPException(status_code=404, detail="Router 会话不存在")
        task_id = await dispatcher.enqueue(
            project_id=project_id,
            router_session_id=router_session_id,
            goal=body.goal,
            acceptance=body.acceptance,
            executor=body.executor,
            permission_mode=body.permission_mode,
            depends_on=body.depends_on,
        )
        return {"taskId": task_id, "routerSessionId": router_session_id}

    @app.get("/api/projects/{project_id}/inbox")
    async def list_inbox(
        project_id: str,
        router_session_id: str | None = None,
        undelivered: bool = False,
    ) -> dict[str, Any]:
        api: ReadOnlyApi = app.state.api
        items = await api.inbox_items(
            project_id,
            router_session_id=router_session_id,
            undelivered_only=undelivered,
        )
        return {
            "items": [
                {
                    "id": i.id,
                    "routerSessionId": i.router_session_id,
                    "severity": i.severity,
                    "payload": i.payload,
                    "deliveredAt": i.delivered_at,
                    "createdAt": i.created_at,
                }
                for i in items
            ]
        }

    @app.post("/api/projects/{project_id}/inbox")
    async def deliver_inbox(project_id: str, body: InboxBody) -> dict[str, Any]:
        svc = _get_service()
        project = await svc.store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        if body.action != "deliver" or body.router_session_id is None:
            raise HTTPException(
                status_code=400, detail="action 仅支持 deliver 且需 routerSessionId"
            )
        dispatcher = _dispatcher_for(project_id, project.root_path)
        digest = await dispatcher.pump_digest(body.router_session_id)
        return {"ok": True, "digest": digest}

    async def _drain_pump(dispatcher, session_id: str) -> None:  # type: ignore[no-untyped-def]
        try:
            async for _ in dispatcher.pump(session_id):
                pass
        except Exception as exc:  # noqa: BLE001 — pump 失败仅记日志
            logger.warning("router pump 失败 session=%s: %s", session_id, exc)

    # ── T13 P1-08：cron 定时任务 ──────────────────────────────────────────────
    # 约定：不存在 → 404；运行中重复执行 → 409；请求非法 → 400

    def _cron_store() -> CronStore:
        return CronStore()

    @app.get("/api/cron")
    async def list_cron() -> dict[str, Any]:
        jobs = _cron_store().load()
        return {"jobs": [j.to_dict() for j in jobs]}

    @app.post("/api/cron")
    async def add_cron(body: CronBody) -> dict[str, Any]:
        import uuid

        if body.permission not in ("plan", "default", "yolo"):
            raise HTTPException(status_code=400, detail="permission 仅支持 plan/default/yolo")
        try:
            job = _cron_store().add(
                CronJob(
                    id=uuid.uuid4().hex[:12],
                    name=body.name,
                    cron=body.cron,
                    prompt=body.prompt,
                    cwd=body.cwd,
                    enabled=body.enabled,
                    max_cost_usd=body.max_cost_usd,
                    permission=body.permission,
                    valid_from=body.valid_from,
                    valid_until=body.valid_until,
                )
            )
        except (StorageError, CronParseError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return job.to_dict()

    @app.delete("/api/cron/{job_id}")
    async def delete_cron(job_id: str) -> dict[str, bool]:
        if not _cron_store().remove(job_id):
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"ok": True}

    @app.patch("/api/cron/{job_id}")
    async def patch_cron(job_id: str, body: CronPatchBody) -> dict[str, Any]:
        job = _cron_store().set_enabled(job_id, body.enabled)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job.to_dict()

    @app.post("/api/cron/{job_id}/run")
    async def run_cron(job_id: str) -> JSONResponse:
        store = _cron_store()
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if job.running_token and not store._lock_stale(job):  # noqa: SLF001 — 同包装配
            raise HTTPException(status_code=409, detail="任务正在运行中")
        asyncio.create_task(_cron_run(job_id))
        return JSONResponse({"accepted": job_id}, status_code=202)

    async def _cron_run(job_id: str) -> None:
        try:
            outcome = await run_job(_cron_store(), job_id)
            if isinstance(outcome, RunSkip):
                logger.warning("cron 任务 %s 跳过：%s", job_id, outcome.reason)
        except Exception as exc:  # noqa: BLE001 — 后台执行失败仅记日志
            logger.warning("cron 任务 %s 执行异常: %s", job_id, exc)

    # ── T13 P1-12：用量报告（snake_case 口径）────────────────────────────────

    @app.get("/api/usage/summary")
    async def usage_summary(range: str = "all", project_id: str | None = None) -> dict[str, Any]:
        rng, _invalid = normalize_range(range)
        api: ReadOnlyApi = app.state.api
        report = await UsageStore(api.store).report(rng, project_id=project_id)
        return {
            "range": report.range,
            "totals": report.totals.to_dict(),
            "by_model": [{"model": m, **t.to_dict()} for m, t in report.by_model],
            "by_project": [{"project_id": p, **t.to_dict()} for p, t in report.by_project],
        }

    @app.get("/api/usage/sessions")
    async def usage_sessions(
        range: str = "all", project_id: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        rng, _invalid = normalize_range(range)
        api: ReadOnlyApi = app.state.api
        sessions = await UsageStore(api.store).by_session(rng, project_id=project_id, limit=limit)
        return {"sessions": [s.to_dict() for s in sessions]}

    # ── T15 P1-24：全链路日志 ─────────────────────────────────────────────────
    # 约定：run_log 未注入（测试路径自建 service）→ 404；结构化 LogEntry 出站

    def _run_log_or_404() -> Any:
        svc = _get_service()
        if svc.run_log is None:
            raise HTTPException(status_code=404, detail="日志通道未注入")
        return svc.run_log

    @app.get("/api/logs")
    async def api_logs(limit: int = 100) -> dict[str, Any]:
        run_log = _run_log_or_404()
        entries = run_log.tail(limit)
        return {"logs": [e.model_dump(by_alias=True) for e in entries]}

    @app.get("/api/logs/stream")
    async def api_logs_stream() -> StreamingResponse:
        run_log = _run_log_or_404()

        async def log_frames() -> AsyncIterator[bytes]:
            for entry in run_log.tail(100):  # 首帧 tail：SSE 快照
                data = json.dumps(entry.model_dump(by_alias=True), ensure_ascii=False)
                yield f"event: log\ndata: {data}\n\n".encode()

        return StreamingResponse(
            log_frames(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    # 静态托管（含 /{path} catch-all）必须最后挂载，避免吞掉上面注册的 /api 路由
    app.include_router(static_router)
    return app


__all__ = ["ConfirmBody", "create_app"]
