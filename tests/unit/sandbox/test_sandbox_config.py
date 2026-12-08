"""配置体系：两级 merge / 敏感键硬拒 / enforce 偏序 / 守卫。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from delta_agent_core.sandbox.config import (
    MODE_ORDER,
    NETWORK_ORDER,
    assert_safe_workspace_root,
    check_enforce,
    load_sandbox_config,
    merge_sandbox_layers,
    realpath_or,
    update_user_sandbox_mode,
)
from delta_agent_core.sandbox.types import SandboxPathError
from delta_agent_shared import DeltaError
from delta_agent_shared.config import DIR_NAME


def _write(root: Path, data: dict, *, user: bool = False) -> Path:
    d = root / DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    f = d / "sandbox.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return f


class TestLoadSandboxConfig:
    def test缺失_纯默认_不显式(self, tmp_path: Path, isolated_home: Path) -> None:
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.mode == "local"
        assert r.explicit is False
        assert r.errors == []

    def test项目级覆盖用户级_逐字段merge与溯源(self, tmp_path: Path, isolated_home: Path) -> None:
        _write(isolated_home, {"mode": "docker", "memoryMb": 4096})
        _write(tmp_path, {"mode": "seatbelt"})
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.mode == "seatbelt"
        assert r.provenance["mode"] == "project"
        assert r.config.memory_mb == 4096
        assert r.provenance["memoryMb"] == "user"
        assert r.explicit is True

    def test敏感键整层硬拒(self, tmp_path: Path, isolated_home: Path) -> None:
        _write(tmp_path, {"mode": "docker", "mounts": ["/etc:/etc"]})
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.mode == "local"  # 整层不生效
        assert any("mounts" in e.message or "敏感" in e.message for e in r.errors)

    def test非法值降级默认加warning(self, tmp_path: Path, isolated_home: Path) -> None:
        _write(tmp_path, {"mode": "kubernetes", "memoryMb": "huge"})
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.mode == "local"
        assert r.config.memory_mb == 2048
        assert len(r.warnings) >= 2

    def test_enforce强制fallback_deny加warning(self, tmp_path: Path, isolated_home: Path) -> None:
        _write(tmp_path, {"enforce": True, "fallback": "ask"})
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.fallback == "deny"
        assert any(w.field == "fallback" for w in r.warnings)

    def test坏json整层不生效不抛(self, tmp_path: Path, isolated_home: Path) -> None:
        d = tmp_path / DIR_NAME
        d.mkdir(parents=True)
        (d / "sandbox.json").write_text("{broken", encoding="utf-8")
        r = load_sandbox_config(tmp_path, home_dir=isolated_home)
        assert r.config.mode == "local"
        assert len(r.errors) == 1

    def test会话覆盖进merge(self, tmp_path: Path, isolated_home: Path) -> None:
        r = load_sandbox_config(
            tmp_path, home_dir=isolated_home, session={"mode": "docker", "network": "bridge"}
        )
        assert r.config.mode == "docker"
        assert r.config.network == "bridge"


class TestCheckEnforce:
    def test偏序_只能更严(self) -> None:
        assert MODE_ORDER["local"] < MODE_ORDER["seatbelt"] < MODE_ORDER["docker"]
        assert NETWORK_ORDER["bridge"] < NETWORK_ORDER["none"]

    def test放宽拒绝收紧放行(self) -> None:
        project = {"enforce": True, "mode": "seatbelt", "network": "none", "memoryMb": 512}
        ok_violations = check_enforce(
            project, {"mode": "docker", "network": "none", "memoryMb": 256}
        )
        assert ok_violations == []
        violations = check_enforce(
            project, {"mode": "local", "network": "bridge", "memoryMb": 4096}
        )
        assert len(violations) == 3

    def test_fallback放宽拒绝(self) -> None:
        project = {"enforce": True, "fallback": "deny"}
        assert check_enforce(project, {"fallback": "ask"}) != []
        assert check_enforce(project, {"fallback": "deny"}) == []


class TestAssertSafeWorkspaceRoot:
    def test常规路径通过(self, tmp_path: Path) -> None:
        assert_safe_workspace_root(realpath_or(str(tmp_path)))

    def test根目录与home拒绝(self) -> None:
        with pytest.raises(SandboxPathError):
            assert_safe_workspace_root("/")
        with pytest.raises(SandboxPathError):
            assert_safe_workspace_root(str(Path.home()))

    def test_docker_sock拒绝(self, tmp_path: Path) -> None:
        sock = tmp_path / "docker.sock"
        sock.write_text("", encoding="utf-8")
        with pytest.raises(SandboxPathError):
            assert_safe_workspace_root(sock)


class TestUpdateUserSandboxMode:
    def test只改mode其它字段保留(self, tmp_path: Path) -> None:
        f = _write(tmp_path, {"mode": "local", "memoryMb": 4096, "image": "mine:1"})
        result = update_user_sandbox_mode("seatbelt", home_dir=tmp_path)
        assert result.path == str(f)
        assert result.previous == "local"
        data = json.loads(f.read_text(encoding="utf-8"))
        assert data["mode"] == "seatbelt"
        assert data["memoryMb"] == 4096
        assert data["image"] == "mine:1"

    def test坏json拒绝写入(self, tmp_path: Path) -> None:
        d = tmp_path / DIR_NAME
        d.mkdir()
        (d / "sandbox.json").write_text("{broken", encoding="utf-8")
        with pytest.raises(DeltaError):
            update_user_sandbox_mode("seatbelt", home_dir=tmp_path)
        assert (d / "sandbox.json").read_text(encoding="utf-8") == "{broken"


class TestMergeLayers:
    def test_three_layer_precedence(self) -> None:
        from delta_agent_core.sandbox.config import normalize_sandbox_layer

        user = normalize_sandbox_layer({"mode": "docker"}, "user", [], [])
        project = normalize_sandbox_layer({"mode": "seatbelt"}, "project", [], [])
        session = normalize_sandbox_layer({"memoryMb": 512}, "session", [], [])
        config, provenance = merge_sandbox_layers(
            [
                ("user", user),
                ("project", project),
                ("session", session),
            ]
        )
        assert config.mode == "seatbelt"
        assert config.memory_mb == 512
        assert provenance["mode"] == "project"
        assert provenance["memoryMb"] == "session"
