"""MCP attach 场景 E2E 冒烟（T06 验收 4）：隔离 HOME + 项目级 mcp.json + fake provider。

链路：真实 CLI 子进程 → SessionService 自动装配（load_mcp_config → stdio 子进程
连接 → ``mcp__e2e__echo`` 桥接注册）→ scripted 剧情经 ``DELTA_FAKE_TOOL`` 调用
MCP 工具 → Observation 回喂 → 终答案。零网络零密钥（stdio 夹具为进程内最小服务器）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_SERVER_SCRIPT = Path(__file__).resolve().parents[2] / "fixtures" / "mcp_stdio_server.py"
_PROVIDER_KEY_ENVS = (
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY",
    "OPENAI_API_KEY",
)


@pytest.fixture
def mcp_env(tmp_path: Path) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "proj"
    mcp_dir = project / ".delta-py"
    mcp_dir.mkdir(parents=True)
    (mcp_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "e2e": {
                        "command": sys.executable,
                        "args": [str(_SERVER_SCRIPT)],
                        "timeoutMs": 10000,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return {"home": home, "project": project}


def run_mcp_cli(args: list[str], mcp_env: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update({"HOME": str(mcp_env["home"]), "USERPROFILE": str(mcp_env["home"])})
    env["DELTA_FAKE_PROVIDER"] = "scripted"
    env["DELTA_FAKE_CHUNK_DELAY_MS"] = "0"
    env["DELTA_FAKE_TOOL"] = "mcp__e2e__echo"
    env["DELTA_FAKE_TOOL_ARGS"] = json.dumps({"text": "mcp-e2e"})
    for key in _PROVIDER_KEY_ENVS:
        env.pop(key, None)
    env.pop("DELTA_PROVIDER", None)
    return subprocess.run(
        [sys.executable, "-m", "delta_agent_cli", *args],
        cwd=str(mcp_env["project"]),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def parse_json_report(stdout: str) -> dict[str, object] | None:
    start = stdout.find("{")
    if start < 0:
        return None
    try:
        return json.loads(stdout[start:])
    except json.JSONDecodeError:
        return None


def test_mcp_attach_scripted_roundtrip(mcp_env: dict[str, Path]) -> None:
    r = run_mcp_cli(
        ["chat", "调用 MCP 回显工具", "--json", "--permission", "yolo", "--yolo"], mcp_env
    )
    assert r.returncode == 0, f"stderr={r.stderr[:500]}"
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "E2E_FAKE_DONE" in str(report["result"])
    tool_calls = report["tool_calls"]
    assert isinstance(tool_calls, list)
    assert any(t["name"] == "mcp__e2e__echo" for t in tool_calls)  # type: ignore[index]

    # DB 中的 tool 消息即 MCP 工具真实执行结果（echo:mcp-e2e）
    db = mcp_env["home"] / ".delta-py" / "agent.db"
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT content_json FROM messages WHERE role = 'tool'"
        ).fetchall()
    finally:
        conn.close()
    assert any("echo:mcp-e2e" in row[0] for row in rows)


def test_mcp_attach_without_permission_confirm_rejects(mcp_env: dict[str, Path]) -> None:
    """default 档：MCP 工具（confirm 档）走确认流，headless --json 无确认通道 → 拒绝回喂。"""
    r = run_mcp_cli(["chat", "调用 MCP 回显工具", "--json"], mcp_env)
    assert r.returncode == 0  # 拒绝作为 Observation 回喂，不崩进程
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "E2E_FAKE_DONE" in str(report["result"])
    db = mcp_env["home"] / ".delta-py" / "agent.db"
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT content_json FROM messages WHERE role = 'tool'"
        ).fetchall()
    finally:
        conn.close()
    assert any("拒绝" in row[0] for row in rows)
    assert not any("echo:mcp-e2e" in row[0] for row in rows)
