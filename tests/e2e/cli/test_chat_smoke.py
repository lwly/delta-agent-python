"""CLI E2E 冒烟（T05 验收 2）：隔离 HOME + DELTA_FAKE_PROVIDER，零网络零密钥。

对齐 TS 版 ``e2e/cli/e2e-cli.mjs`` 机制：真实 CLI 子进程（``python -m
delta_agent_cli``），HOME/USERPROFILE 指向临时目录；会话库应落在
``<隔离HOME>/.delta-py/agent.db``，且**负向断言** TS 版 ``.delta/`` 目录不被创建。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_PROVIDER_KEY_ENVS = (
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY",
    "OPENAI_API_KEY",
)


@pytest.fixture
def e2e_env(tmp_path: Path) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    (project / "note.txt").write_text("e2e note content", encoding="utf-8")
    return {"home": home, "project": project}


def run_cli(
    args: list[str],
    e2e_env: dict[str, Path],
    *,
    fake_provider: str | None = None,
    stdin: str | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update({"HOME": str(e2e_env["home"]), "USERPROFILE": str(e2e_env["home"])})
    env["DELTA_FAKE_CHUNK_DELAY_MS"] = "0"
    for key in _PROVIDER_KEY_ENVS:
        env.pop(key, None)
    env.pop("DELTA_PROVIDER", None)
    if fake_provider is not None:
        env["DELTA_FAKE_PROVIDER"] = fake_provider
    else:
        env.pop("DELTA_FAKE_PROVIDER", None)
    return subprocess.run(
        [sys.executable, "-m", "delta_agent_cli", *args],
        cwd=str(e2e_env["project"]),
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def parse_json_report(stdout: str) -> dict[str, object] | None:
    start = stdout.find("{")
    if start < 0:
        return None
    try:
        return json.loads(stdout[start:])
    except json.JSONDecodeError:
        return None


def test_scripted_success_zero_network(e2e_env: dict[str, Path]) -> None:
    r = run_cli(["chat", "读取 note.txt 并总结", "--json"], e2e_env, fake_provider="scripted")
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "E2E_FAKE_DONE" in str(report["result"])
    tool_calls = report["toolCalls"]
    assert isinstance(tool_calls, list)
    assert any(t["name"] == "read_file" for t in tool_calls)  # type: ignore[index]
    usage = report["usage"]
    assert isinstance(usage, dict) and usage["inputTokens"] > 0  # type: ignore[operator]

    # 会话落库于 <隔离HOME>/.delta-py/agent.db
    db = e2e_env["home"] / ".delta-py" / "agent.db"
    assert db.exists()
    conn = sqlite3.connect(db)
    try:
        n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        assert n > 0
        u = conn.execute("SELECT SUM(input_tokens) FROM usage").fetchone()[0]
        assert (u or 0) > 0
    finally:
        conn.close()
    # 负向断言：隔离 HOME 下不创建 TS 版配置目录
    assert not (e2e_env["home"] / ".delta").exists()


def test_error_mode_exit_2_engine_fatal(e2e_env: dict[str, Path]) -> None:
    # T08/P1-06：Provider 致命 error 事件 → 退出码 2（引擎致命），非骨架期 1
    r = run_cli(["chat", "任务", "--json"], e2e_env, fake_provider="error")
    assert r.returncode == 2
    report = parse_json_report(r.stdout)
    assert report is not None and report["status"] == "failed"
    assert report["errorCode"] == "engine_fatal"


def test_burn_mode_graceful_budget_stop(e2e_env: dict[str, Path]) -> None:
    r = run_cli(["chat", "任务", "--json"], e2e_env, fake_provider="burn")
    # T08/P1-06：预算耗尽优雅终止输出摘要，退出码 4
    assert r.returncode == 4
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "预算耗尽" in str(report["result"])
    assert report["usage"] and report["usage"]["inputTokens"] > 0  # type: ignore[operator]


def test_no_provider_config_error_exit_1(e2e_env: dict[str, Path]) -> None:
    r = run_cli(["chat", "任务", "--json"], e2e_env, fake_provider="")
    assert r.returncode == 1
    assert "未找到可用的 Provider" in r.stderr


def test_resume_continues_scripted_scene(e2e_env: dict[str, Path]) -> None:
    first = run_cli(["chat", "第一轮任务", "--json"], e2e_env, fake_provider="scripted")
    assert first.returncode == 0
    session_id = str(parse_json_report(first.stdout)["sessionId"])  # type: ignore[index]

    second = run_cli(
        ["resume", session_id],
        e2e_env,
        fake_provider="scripted",
        stdin="继续任务\n/exit\n",
        timeout=120,
    )
    assert second.returncode == 0, f"stderr={second.stderr[:300]}"
    # 历史已含 tool 结果 → scripted 直接输出终答案
    assert "E2E_FAKE_DONE" in second.stdout


def test_resume_list_sessions(e2e_env: dict[str, Path]) -> None:
    run_cli(["chat", "任务", "--json"], e2e_env, fake_provider="scripted")
    r = run_cli(["resume", "--list"], e2e_env, fake_provider="scripted", stdin="")
    assert r.returncode == 0
    assert "历史会话" in r.stdout


# ── T07：三模式冒烟（验收 3）──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("mode_arg", "db_mode"), [("plan-execute", "plan_execute"), ("multi-agent", "multi_agent")]
)
def test_mode_scripted_smoke(
    e2e_env: dict[str, Path], mode_arg: str, db_mode: str
) -> None:
    r = run_cli(
        ["chat", "读取 note.txt 并总结", "--json", "--mode", mode_arg],
        e2e_env,
        fake_provider="scripted",
    )
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "E2E_FAKE_DONE" in str(report["result"])
    # 规划/编排首轮收到 tool_call 而非 JSON → 回退单节点路径，工具照常执行
    tool_calls = report["toolCalls"]
    assert isinstance(tool_calls, list)
    assert any(t["name"] == "read_file" for t in tool_calls)  # type: ignore[index]

    db = e2e_env["home"] / ".delta-py" / "agent.db"
    conn = sqlite3.connect(db)
    try:
        mode_row = conn.execute("SELECT mode FROM sessions LIMIT 1").fetchone()
        assert mode_row is not None and mode_row[0] == db_mode
        tasks = conn.execute("SELECT status FROM tasks").fetchall()
        assert tasks and all(t[0] == "completed" for t in tasks)
    finally:
        conn.close()


def test_mode_error_path_exit_2(e2e_env: dict[str, Path]) -> None:
    r = run_cli(
        ["chat", "任务", "--json", "--mode", "plan-execute"], e2e_env, fake_provider="error"
    )
    assert r.returncode == 2
    report = parse_json_report(r.stdout)
    assert report is not None and report["status"] == "failed"


def test_mode_invalid_value_exit_1(e2e_env: dict[str, Path]) -> None:
    r = run_cli(["chat", "任务", "--json", "--mode", "bogus"], e2e_env, fake_provider="scripted")
    assert r.returncode == 1
    assert "未知执行模式" in r.stderr


# ── T11：expert 绑定冒烟（--expert 三端贯通）──────────────────────────────────


def _write_expert_pkg(project: Path, name: str) -> None:
    import json as _json

    pkg = project / ".delta-py" / "experts" / name
    (pkg / "agents").mkdir(parents=True)
    (pkg / "expert.json").write_text(
        _json.dumps(
            {
                "name": name,
                "expert_type": "agent",
                "agent_name": "main",
                "display_name": {"zh": "评审专家"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (pkg / "agents" / "main.md").write_text("你是评审专家，请评审代码。", encoding="utf-8")


def test_expert_list_cli_smoke(e2e_env: dict[str, Path]) -> None:
    _write_expert_pkg(e2e_env["project"], "review")
    r = run_cli(["expert", "list"], e2e_env)
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    assert "review" in r.stdout and "评审专家" in r.stdout
    r2 = run_cli(["expert", "show", "review"], e2e_env)
    assert r2.returncode == 0
    assert "expert_type: agent" in r2.stdout


def test_expert_run_smoke_persists_binding(e2e_env: dict[str, Path]) -> None:
    _write_expert_pkg(e2e_env["project"], "review")
    r = run_cli(
        ["run", "评审任务", "--json", "--expert", "review"],
        e2e_env,
        fake_provider="scripted",
    )
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    report = parse_json_report(r.stdout)
    assert report is not None
    assert "E2E_FAKE_DONE" in str(report["result"])

    db = e2e_env["home"] / ".delta-py" / "agent.db"
    conn = sqlite3.connect(db)
    try:
        row = conn.execute("SELECT expert, expert_type FROM sessions LIMIT 1").fetchone()
        assert row is not None and row[0] == "review" and row[1] == "agent"
    finally:
        conn.close()


def test_expert_chat_oneshot_smoke(e2e_env: dict[str, Path]) -> None:
    _write_expert_pkg(e2e_env["project"], "review")
    r = run_cli(
        ["chat", "评审任务", "--json", "--expert", "review"],
        e2e_env,
        fake_provider="scripted",
    )
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    report = parse_json_report(r.stdout)
    assert report is not None and "E2E_FAKE_DONE" in str(report["result"])
