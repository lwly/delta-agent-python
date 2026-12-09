"""CLI E2E 冒烟（T14 P1-21 验收 3）：``run --image`` 图片附件链路。

隔离 HOME + DELTA_FAKE_PROVIDER，零网络零密钥：真实 CLI 子进程发送带图片
附件的消息，断言 headless 成功、消息落库含 images 字段；坏图/超限图拒绝。
REPL ``/image`` 分支（stage_images）属交互 TUI，由单测层覆盖。
"""

from __future__ import annotations

import json
import os
import sqlite3
import struct
import subprocess
import sys
import zlib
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
    return {"home": home, "project": project}


def run_cli(
    args: list[str], e2e_env: dict[str, Path], *, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update({"HOME": str(e2e_env["home"]), "USERPROFILE": str(e2e_env["home"])})
    env["DELTA_FAKE_PROVIDER"] = "scripted"
    for key in _PROVIDER_KEY_ENVS:
        env.pop(key, None)
    env.pop("DELTA_PROVIDER", None)
    return subprocess.run(
        [sys.executable, "-m", "delta_agent_cli", *args],
        cwd=str(e2e_env["project"]),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _png_bytes(width: int = 1, height: int = 1) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def test_run_with_image_smoke_persists_attachment(e2e_env: dict[str, Path]) -> None:
    img = e2e_env["project"] / "shot.png"
    img.write_bytes(_png_bytes())
    r = run_cli(["run", "看看这张图", "--image", str(img)], e2e_env)
    assert r.returncode == 0, f"stderr={r.stderr[:300]}"
    start = r.stdout.find("{")
    assert start >= 0
    report = json.loads(r.stdout[start:])

    home_db = e2e_env["home"] / ".delta-py" / "agent.db"
    assert home_db.is_file()
    with sqlite3.connect(home_db) as conn:
        row = conn.execute(
            "SELECT content_json FROM messages WHERE role = 'user' LIMIT 1"
        ).fetchone()
    assert row is not None
    msg = json.loads(row[0])
    assert msg["images"], "user 消息应携带 images 附件"
    # store.append_message 用 model_dump_json()（默认非 by_alias）→ 落库 snake_case
    att = msg["images"][0]
    assert att["media_type"] == "image/png"
    assert att["width"] == 1 and att["height"] == 1
    assert att["data_b64"]
    _ = report  # headless 报告存在即可（scripted 场景断言已在 chat smoke 覆盖）


def test_run_with_corrupt_image_rejected(e2e_env: dict[str, Path]) -> None:
    img = e2e_env["project"] / "bad.png"
    img.write_bytes(b"not-an-image-at-all")
    r = run_cli(["run", "看看这张图", "--image", str(img)], e2e_env)
    assert r.returncode == 1
    assert "图片" in r.stderr or "image" in r.stderr.lower()


def test_run_with_oversize_image_rejected(e2e_env: dict[str, Path]) -> None:
    img = e2e_env["project"] / "big.png"
    img.write_bytes(_png_bytes() + b"\x00" * (4 * 1024 * 1024 + 1))
    r = run_cli(["run", "看看这张图", "--image", str(img)], e2e_env)
    assert r.returncode == 1
