"""T08 P1-01 host 单测：ASGI 链路（创建→发消息→事件→done）、只读 API、confirm 挂起-恢复。

用 DELTA_FAKE_PROVIDER=scripted + 隔离 HOME，零网络零密钥。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest


@pytest.fixture
async def host_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "scripted")
    host_env = tmp_path / "proj"
    host_env.mkdir()
    # host 单测不走 onboarding（剧情桩 Provider 有状态，onboarding 直调会消耗剧情）
    (host_env / ".delta-py").mkdir()
    (host_env / ".delta-py" / "onboarding.json").write_text('{"auto": false}', encoding="utf-8")
    return host_env


@pytest.fixture
async def app_ctx(host_env: Path) -> AsyncIterator[tuple[object, object]]:
    from delta_agent_core.session import SessionService
    from delta_agent_host.app import create_app

    svc = await SessionService.create(project_root=str(host_env))
    app = create_app(svc)
    from httpx import ASGITransport, AsyncClient

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    yield app, client
    await client.aclose()
    await svc.close()


async def test_health_and_index(app_ctx) -> None:
    _, client = app_ctx
    r = await client.get("/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = await client.get("/")
    # 静态托管已替换占位（packages/web/dist 存在时返回控制台页面，缺失时返回占位说明页），
    # 两种形态的稳定公共特征：200 + HTML 文档
    assert r.status_code == 200 and "<!doctype html>" in r.text.lower()


async def test_session_chain(app_ctx, host_env: Path) -> None:
    """时序②：创建会话 → 发消息 → 轮询消息/检索 → usage 聚合。"""
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    body = r.json()
    assert r.status_code == 200 and body["mode"] == "react"
    sid = body["sessionId"]

    r = await client.post(f"/api/sessions/{sid}/messages", json={"text": "写个测试"})
    assert r.json() == {"accepted": True}
    # 后台 run 驱动引擎至 done（scripted 两轮剧情）
    for _ in range(50):
        await asyncio.sleep(0.1)
        r = await client.get(f"/api/sessions/{sid}/usage")
        if r.json()["inputTokens"] > 0:
            break
    r = await client.get(f"/api/sessions/{sid}/messages")
    roles = [m["role"] for m in r.json()["messages"]]
    assert "user" in roles and "assistant" in roles
    r = await client.get("/api/search?q=测试")
    assert r.status_code == 200


async def test_readonly_sessions_and_404(app_ctx, host_env: Path) -> None:
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    project_id = r.json()["projectId"]
    r = await client.get(f"/api/projects/{project_id}/sessions")
    assert r.status_code == 200 and len(r.json()["sessions"]) == 1
    r = await client.post("/api/sessions/nope/messages", json={"text": "x"})
    assert r.status_code == 404


async def test_sse_stream_and_done(app_ctx, host_env: Path) -> None:
    """SSE 订阅先于消息发送：fanout 收到全量事件直至 done 关流。"""
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    sid = r.json()["sessionId"]

    svc = client._transport.app.state.service  # type: ignore[attr-defined]
    collected: list[object] = []

    async def consume() -> None:
        async for ev in svc.hub.fanout(sid):
            collected.append(ev)

    asyncio.create_task(consume())
    await asyncio.sleep(0)  # 让订阅先落位
    await client.post(f"/api/sessions/{sid}/messages", json={"text": "写个测试"})
    for _ in range(100):
        if collected and collected[-1].type == "done":  # type: ignore[attr-defined]
            break
        await asyncio.sleep(0.05)
    types = [e.type for e in collected]  # type: ignore[attr-defined]
    assert "text_delta" in types
    assert "tool_result" in types
    assert types[-1] == "done"


async def test_sse_endpoint_content_type(app_ctx, host_env: Path) -> None:
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    sid = r.json()["sessionId"]
    # 先驱动一次 run 至完成；结束后 fanout 返回空流，SSE 响应立即收口
    await client.post(f"/api/sessions/{sid}/messages", json={"text": "写个测试"})
    for _ in range(100):
        await asyncio.sleep(0.1)
        r = await client.get(f"/api/sessions/{sid}/usage")
        if r.json()["inputTokens"] > 0:
            break
    r = await client.get(
        f"/api/sessions/{sid}/events", headers={"accept": "text/event-stream"}
    )
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")


async def test_confirm_suspend_resume(tmp_path: Path, host_env: Path) -> None:
    """confirm 挂起-恢复：write_file 触发挂起 → POST confirm 批准 → 工具执行 → done。"""
    from httpx import ASGITransport, AsyncClient

    from delta_agent_core.session import SessionService
    from delta_agent_host.app import create_app

    svc = await SessionService.create(project_root=str(host_env))
    # 覆写 provider 剧情：write_file（confirm 档）→ 文本终止
    svc.provider = _WriteFileProvider()  # type: ignore[assignment]
    app = create_app(svc)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
        sid = r.json()["sessionId"]
        svc2 = client._transport.app.state.service  # type: ignore[attr-defined]
        collected: list[object] = []

        async def consume() -> None:
            async for ev in svc2.hub.fanout(sid):
                collected.append(ev)

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)
        await client.post(f"/api/sessions/{sid}/messages", json={"text": "写入文件"})
        # 等待挂起（write_file 属 confirm 档，execute_all 内挂起等待决策）→ 批准恢复
        for _ in range(100):
            await asyncio.sleep(0.05)
            if collected and any(
                getattr(e, "call", None) is not None and e.call.id == "c1" for e in collected
            ):
                break
        r = await client.post(
            f"/api/sessions/{sid}/confirm",
            json={"requestId": "c1", "approved": True, "reason": "允许"},
        )
        assert r.status_code == 200
        for _ in range(100):
            await asyncio.sleep(0.05)
            if collected and getattr(collected[-1], "type", "") == "done":
                break
        types = [getattr(e, "type", "") for e in collected]
        assert "tool_result" in types
        assert types[-1] == "done"
        assert (host_env / "a.txt").exists()
        consumer.cancel()
    await svc.close()


class _WriteFileProvider:
    """两轮剧情桩 Provider：write_file 工具调用 → 文本终止。"""

    provider_id = "write-scene"

    async def chat(self, req):
        from delta_agent_shared import StreamEvent

        if len(getattr(self, "_calls", [])) == 0:
            self._calls = [req]
            yield StreamEvent(
                type="tool_call_delta", index=0, id="c1", name="write_file",
                args_delta='{"path": "a.txt", "content": "hi"}',
            )
            yield StreamEvent(type="tool_call_done", index=0, id="c1", name="write_file")
            yield StreamEvent(type="done")
            return
        yield StreamEvent(type="text_delta", text="已写入。")
        yield StreamEvent(type="usage", input_tokens=50, output_tokens=10)
        yield StreamEvent(type="done")

    async def list_models(self):
        return []

    def estimate_tokens(self, messages):
        return 0


# ── T09 git/worktree 端点：运行中 409、git 失败 200 {ok:false}、404 ────────────


async def _make_session(client, host_env: Path) -> str:
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    return r.json()["sessionId"]


async def test_git_endpoints_structured_failures(app_ctx, host_env: Path) -> None:
    """非 git 仓库：git 失败不抛 → 200 {ok:false}。"""
    _, client = app_ctx
    sid = await _make_session(client, host_env)
    r = await client.get(f"/api/sessions/{sid}/git")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["worktreePath"] is None
    r = await client.get(f"/api/sessions/{sid}/branches")
    assert r.status_code == 200 and r.json()["ok"] is False
    r = await client.post(f"/api/sessions/{sid}/git", json={"policy": "auto"})
    assert r.status_code == 200 and r.json()["ok"] is False
    r = await client.post(f"/api/sessions/{sid}/checkout", json={"branch": "main"})
    assert r.status_code == 200 and r.json()["ok"] is False
    r = await client.post(f"/api/sessions/{sid}/worktree", json={"action": "create"})
    assert r.status_code == 200 and r.json()["ok"] is False
    r = await client.post(f"/api/sessions/{sid}/git", json={"policy": "off"})
    assert r.status_code == 200 and r.json()["ok"] is True  # off 不做 git 操作


async def test_git_endpoints_running_guard_409(app_ctx, host_env: Path) -> None:
    """运行中禁切：hub 注册表登记期间 checkout/worktree/git → 409。"""
    from delta_agent_core.session.service import SessionHandle

    _, client = app_ctx
    sid = await _make_session(client, host_env)
    svc = client._transport.app.state.service  # type: ignore[attr-defined]
    row = await svc.store.get_session(sid)
    assert row is not None
    svc.hub.register(SessionHandle(row))
    try:
        r = await client.post(f"/api/sessions/{sid}/checkout", json={"branch": "main"})
        assert r.status_code == 409
        r = await client.post(f"/api/sessions/{sid}/worktree", json={"action": "create"})
        assert r.status_code == 409
        r = await client.post(f"/api/sessions/{sid}/git", json={"policy": "auto"})
        assert r.status_code == 409
    finally:
        svc.hub.unregister(sid)


# ── T10 P1-15：会话后台命令端点（跨会话 404 / 未装配 501 / 单杀与全杀）──────────


async def test_background_tasks_endpoints(app_ctx, host_env: Path) -> None:
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    sid = r.json()["sessionId"]
    svc = client._transport.app.state.service  # type: ignore[attr-defined]
    assert svc.background is not None
    task = await svc.background.spawn(session_id=sid, command="sleep 30", cwd=str(host_env))
    try:
        # GET 列表
        r = await client.get(f"/api/sessions/{sid}/background-tasks")
        assert r.status_code == 200
        assert any(t["id"] == task.id for t in r.json()["tasks"])
        # 404：会话不存在
        r = await client.get("/api/sessions/nope/background-tasks")
        assert r.status_code == 404
        # DELETE 单杀
        r = await client.delete(f"/api/sessions/{sid}/background-tasks?task_id={task.id}")
        assert r.status_code == 200 and r.json()["ok"] is True
        assert task.status == "killed"
        # 跨会话单杀 → 404
        other = await svc.background.spawn(
            session_id="bg-other", command="sleep 30", cwd=str(host_env)
        )
        r = await client.delete(f"/api/sessions/{sid}/background-tasks?task_id={other.id}")
        assert r.status_code == 404
        # 全杀（只杀本会话 running）
        await svc.background.spawn(session_id=sid, command="sleep 30", cwd=str(host_env))
        r = await client.delete(f"/api/sessions/{sid}/background-tasks")
        assert r.status_code == 200 and r.json()["killed"] == 1
        # 501：后台通道未装配
        svc.background = None
        r = await client.get(f"/api/sessions/{sid}/background-tasks")
        assert r.status_code == 501
        r = await client.delete(f"/api/sessions/{sid}/background-tasks")
        assert r.status_code == 501
    finally:
        from delta_agent_core.session.background import get_background_manager

        svc.background = get_background_manager()
        await svc.background.kill_all()


# ── T10 P1-16：Router / Worker / Inbox 端点 ───────────────────────────────────


async def test_router_worker_inbox_endpoints(app_ctx, host_env: Path) -> None:
    _, client = app_ctx
    r = await client.post("/api/sessions", json={"projectRoot": str(host_env)})
    pid = r.json()["projectId"]
    # 404：项目不存在
    r = await client.post("/api/projects/nope/router", json={"goal": "x"})
    assert r.status_code == 404
    # 无 Router 会话时入队 → 400
    r = await client.post(f"/api/projects/{pid}/worker-tasks", json={"goal": "子任务"})
    assert r.status_code == 400
    # 创建 Router 会话（后台 pump 用 fake provider 跑完即收口）
    r = await client.post(f"/api/projects/{pid}/router", json={"goal": "委派目标"})
    assert r.status_code == 200
    router_sid = r.json()["sessionId"]
    # 入队 worker 任务（显式指定 Router 会话避免歧义）
    r = await client.post(
        f"/api/projects/{pid}/worker-tasks",
        json={"goal": "子任务A", "routerSessionId": router_sid, "executor": "fake-model"},
    )
    assert r.status_code == 200
    tid = r.json()["taskId"]
    assert r.json()["routerSessionId"] == router_sid
    # 列表
    r = await client.get(f"/api/projects/{pid}/worker-tasks")
    assert r.status_code == 200 and any(t["id"] == tid for t in r.json()["tasks"])
    r = await client.get(f"/api/projects/{pid}/router")
    assert r.status_code == 200
    assert any(s["sessionId"] == router_sid for s in r.json()["sessions"])
    # 信箱投递（pump_digest 先标记后 send）
    r = await client.post(
        f"/api/projects/{pid}/inbox",
        json={"action": "deliver", "routerSessionId": router_sid},
    )
    assert r.status_code == 200 and r.json()["ok"] is True
    r = await client.get(f"/api/projects/{pid}/inbox?undelivered=true")
    assert r.status_code == 200
    # 入队指向不存在的 Router 会话 → 404
    r = await client.post(
        f"/api/projects/{pid}/worker-tasks",
        json={"goal": "x", "routerSessionId": "nope"},
    )
    assert r.status_code == 404
    # 等 pump 收口（Router 轮以 fake 最终文本结束），避免悬挂任务
    for _ in range(100):
        await asyncio.sleep(0.1)
        r = await client.get(f"/api/sessions/{router_sid}/messages")
        msgs = r.json()["messages"]
        if msgs and msgs[-1]["role"] == "assistant" and "E2E_FAKE_DONE" in msgs[-1]["content"]:
            break


async def test_git_endpoints_404(app_ctx, host_env: Path) -> None:
    _, client = app_ctx
    for method, url in (
        ("GET", "/api/sessions/nope/git"),
        ("GET", "/api/sessions/nope/branches"),
    ):
        r = await client.request(method, url)
        assert r.status_code == 404
    r = await client.post("/api/sessions/nope/checkout", json={"branch": "main"})
    assert r.status_code == 404
    r = await client.post("/api/sessions/nope/worktree", json={"action": "create"})
    assert r.status_code == 404


async def test_logs_endpoints(app_ctx) -> None:
    """T15 P1-24：未注入 run_log → 404；注入后 tail 返回结构化 LogEntry。"""
    from delta_agent_core.logging.logger import RunLog

    app, client = app_ctx
    svc = app.state.service
    svc.run_log = None
    r = await client.get("/api/logs")
    assert r.status_code == 404
    r = await client.get("/api/logs/stream")
    assert r.status_code == 404

    rl = RunLog()
    rl.log("info", "session", "sid-fix", "hello host")
    svc.run_log = rl
    r = await client.get("/api/logs?limit=10")
    assert r.status_code == 200
    logs = r.json()["logs"]
    assert logs and logs[-1]["msg"] == "hello host" and logs[-1]["sessionId"] == "sid-fix"


async def test_logs_stream_first_frame_is_tail(app_ctx) -> None:
    """SSE 首帧 tail：订阅即得既有日志，随后新日志实时到达。"""
    import json as _json

    from delta_agent_core.logging.logger import RunLog

    app, client = app_ctx
    svc = app.state.service
    rl = RunLog()
    rl.log("info", "session", "sid-fix", "existing line")
    svc.run_log = rl

    async with client.stream("GET", "/api/logs/stream") as resp:
        assert resp.status_code == 200
        first_data: str | None = None
        async for line in resp.aiter_lines():
            if line.startswith("data:"):
                first_data = line[len("data:") :].strip()
                break
    assert first_data is not None
    entry = _json.loads(first_data)
    assert entry["msg"] == "existing line"
