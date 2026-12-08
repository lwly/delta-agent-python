"""真实 Docker E2E 冒烟（默认跳过；DELTA_TEST_DOCKER=1 且本地 daemon 可用时执行）。

验证链路：真实 docker CLI → SandboxRuntime.probe → ensure_image → docker run → meta。
"""

from __future__ import annotations

import asyncio
import os

import pytest

from delta_agent_core.sandbox.config import load_sandbox_config
from delta_agent_core.sandbox.runtime import SandboxRuntime, SandboxRuntimeDeps
from delta_agent_core.sandbox.types import SandboxRunOptions

pytestmark = pytest.mark.skipif(
    os.environ.get("DELTA_TEST_DOCKER") != "1",
    reason="需要本地 Docker daemon（设置 DELTA_TEST_DOCKER=1 启用）",
)


async def test_docker_run_e2e(tmp_path) -> None:
    resolved = load_sandbox_config(tmp_path, session={"mode": "docker"})
    assert resolved.explicit is True
    rt = SandboxRuntime(
        SandboxRuntimeDeps(
            project_root=str(tmp_path),
            session_id="it-e2e",
            project_id="it-e2e",
            session={"mode": "docker"},
            interactive=False,
        )
    )
    probe = await rt.probe(force=True)
    if not probe.available:
        pytest.skip(f"docker daemon 不可用：{probe.detail}")
    r = await rt.run(
        "echo sandbox-e2e-ok",
        SandboxRunOptions(cwd=str(tmp_path), timeout_ms=60_000, abort=asyncio.Event()),
    )
    assert r.denied is False, r.diagnostic
    assert r.code == 0
    assert "sandbox-e2e-ok" in r.stdout
    assert r.sandbox is not None
    assert r.sandbox.mode == "docker"
    assert r.sandbox.container_name is not None and r.sandbox.container_name.startswith("delta-")
    # 无残留（run 结束即清理）
    residues = await rt.docker.list_containers()
    assert r.sandbox.container_name not in residues
