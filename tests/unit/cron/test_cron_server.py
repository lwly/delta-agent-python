"""host cron/usage 端点测试（T13 验收①：server 6 例口径）。

注入式 service（DELTA_FAKE_PROVIDER=scripted）+ 隔离 HOME，零网络零密钥。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from delta_agent_core.cron import CronStore


@pytest.fixture
async def client(tmp_path: Path, monkeypatch) -> AsyncIterator[AsyncClient]:  # type: ignore[no-untyped-def]
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "scripted")

    from delta_agent_core.session import SessionService
    from delta_agent_host.app import create_app

    svc = await SessionService.create(project_root=str(tmp_path / "proj"))
    app = create_app(svc, cron_mode="off")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await svc.close()


async def test_cron_list_empty(client: AsyncClient) -> None:
    r = await client.get("/api/cron")
    assert r.json() == {"jobs": []}


async def test_cron_add_and_list(client: AsyncClient) -> None:
    r = await client.post(
        "/api/cron",
        json={"name": "demo", "cron": "@daily", "prompt": "hello", "cwd": "/tmp"},
    )
    assert r.status_code == 200
    job = r.json()
    assert job["cron"] == "@daily"
    assert job["nextRunAt"] is not None
    r = await client.get("/api/cron")
    assert len(r.json()["jobs"]) == 1


async def test_cron_add_invalid_cron_400(client: AsyncClient) -> None:
    r = await client.post(
        "/api/cron",
        json={"name": "bad", "cron": "not cron", "prompt": "x", "cwd": "/tmp"},
    )
    assert r.status_code == 400
    assert "cron" in r.json()["detail"]


async def test_cron_delete_404_and_ok(client: AsyncClient) -> None:
    r = await client.delete("/api/cron/none")
    assert r.status_code == 404
    await client.post(
        "/api/cron", json={"name": "d", "cron": "@hourly", "prompt": "x", "cwd": "/tmp"}
    )
    r = await client.get("/api/cron")
    job_id = r.json()["jobs"][0]["id"]
    r = await client.delete(f"/api/cron/{job_id}")
    assert r.status_code == 200
    r = await client.get("/api/cron")
    assert r.json()["jobs"] == []


async def test_cron_run_202_and_409(client: AsyncClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """手动执行：接受 → 202（后台 spawn）；锁被持 → 409。"""
    await client.post(
        "/api/cron", json={"name": "r", "cron": "@daily", "prompt": "x", "cwd": "/tmp"}
    )
    r = await client.get("/api/cron")
    job_id = r.json()["jobs"][0]["id"]

    import delta_agent_host.app as app_mod

    called: list[str] = []

    async def fake_run(store, job_id: str, *args: object, **kw: object) -> None:
        called.append(job_id)

    monkeypatch.setattr(app_mod, "run_job", fake_run)
    r = await client.post(f"/api/cron/{job_id}/run")
    assert r.status_code == 202
    import asyncio as _asyncio

    for _ in range(5):
        await _asyncio.sleep(0)  # 让出循环：后台 spawn task 执行 fake_run
    assert called == [job_id]

    store = CronStore()
    jobs = store.load()
    for job in jobs:
        job.running_token = "someone"
        job.running_since = datetime.now(UTC).isoformat()
    store._save_jobs(jobs)  # noqa: SLF001 — 测试直写锁态
    r = await client.post(f"/api/cron/{job_id}/run")
    assert r.status_code == 409


async def test_usage_endpoints_snake_case(client: AsyncClient) -> None:
    """usage 端点存在且返回 snake_case 键（决策口径）；非法 range 归一化不报错。"""
    r = await client.get("/api/usage/summary")
    assert r.status_code == 200
    assert "input_tokens" in r.json()["totals"] and "cost_usd" in r.json()["totals"]
    r = await client.get("/api/usage/sessions")
    assert r.status_code == 200 and r.json() == {"sessions": []}
    r = await client.get("/api/usage/summary", params={"range": "bogus"})
    assert r.status_code == 200


def test_serve_hosts_scheduler(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """serve 托管冒烟：cron_mode=auto 时 lifespan 启停调度器（无到期任务为 no-op）。"""
    home = tmp_path / "home2"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DELTA_FAKE_PROVIDER", "scripted")

    import asyncio

    from delta_agent_core.session import SessionService
    from delta_agent_host.app import create_app

    svc = asyncio.run(SessionService.create(project_root=str(tmp_path / "proj")))
    app = create_app(svc, cron_mode="auto")
    from fastapi.testclient import TestClient

    try:
        with TestClient(app) as c:
            assert c.get("/api/health").status_code == 200
    finally:
        asyncio.run(svc.close())
