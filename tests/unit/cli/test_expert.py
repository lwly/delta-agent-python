"""T11 CLI 冒烟：``delta-py expert list/show`` 与 chat/run ``--expert`` 贯通。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from delta_agent_cli.main import app

runner = CliRunner()


def _write_agent_pkg(root: Path, name: str, display: str, *, broken: bool = False) -> None:
    pkg = root / ".delta-py" / "experts" / name
    (pkg / "agents").mkdir(parents=True)
    manifest = {
        "name": name,
        "expert_type": "agent",
        "agent_name": "main",
        "display_name": {"zh": display},
        "profession": "测试",
        "skills": ["deploy"],
        "tools": ["read_file"],
    }
    if broken:
        (pkg / "expert.json").write_text("{broken", encoding="utf-8")
    else:
        (pkg / "expert.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (pkg / "agents" / "main.md").write_text("提示词正文", encoding="utf-8")


@pytest.fixture
def expert_cwd(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _write_agent_pkg(tmp_path, "proj-exp", "项目专家")
    _write_agent_pkg(tmp_path, "broken-exp", "坏包", broken=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_expert_list(expert_cwd: Path) -> None:
    result = runner.invoke(app, ["expert", "list"])
    assert result.exit_code == 0
    assert "proj-exp" in result.output
    assert "项目专家" in result.output
    assert "[agent]" in result.output
    assert "broken-exp" in result.output  # 坏包仍列出（宽容发现）
    assert "errors: 1" in result.output


def test_expert_list_empty(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["expert", "list"])
    assert result.exit_code == 0
    assert "未发现专家包" in result.output


def test_expert_show(expert_cwd: Path) -> None:
    result = runner.invoke(app, ["expert", "show", "proj-exp"])
    assert result.exit_code == 0
    assert "expert_type: agent" in result.output
    assert "entry: main" in result.output
    assert "skills: deploy" in result.output
    assert "tools: read_file" in result.output


def test_expert_show_missing(expert_cwd: Path) -> None:
    result = runner.invoke(app, ["expert", "show", "no-such"])
    assert result.exit_code == 1
    assert "不存在" in result.output


def test_expert_commands_help() -> None:
    result = runner.invoke(app, ["expert", "--help"])
    assert result.exit_code == 0
    assert "list" in result.output
    assert "show" in result.output


def test_chat_and_run_accept_expert_option() -> None:
    """--expert 三端贯通冒烟：chat / run 均接受该选项。"""
    for cmd in ("chat", "run"):
        result = runner.invoke(app, [cmd, "--help"])
        assert result.exit_code == 0
        assert "--expert" in result.output
