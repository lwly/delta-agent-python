"""T12 F-30 沙箱测试共享 fixture。

``FakeDockerCli`` 见同目录 ``fake_docker.py``（pytest 把测试目录注入 sys.path，
测试文件直接 ``from fake_docker import FakeDockerCli``）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.sandbox.config import load_sandbox_config
from delta_agent_core.sandbox.types import ResolvedSandboxConfig, SandboxConfig


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    return tmp_path


@pytest.fixture
def default_resolved() -> ResolvedSandboxConfig:
    return ResolvedSandboxConfig(config=SandboxConfig(), provenance={})


@pytest.fixture
def explicit_resolved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ResolvedSandboxConfig:
    """显式配置（mode=docker）的 resolved。"""
    d = tmp_path / ".delta-py"
    d.mkdir(parents=True, exist_ok=True)
    (d / "sandbox.json").write_text('{"mode": "docker"}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return load_sandbox_config(tmp_path)
