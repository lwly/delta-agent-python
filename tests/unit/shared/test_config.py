"""config 路径断言 + 隔离红线负向断言（绝不指向 TS 版目录）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_shared.config import DIR_NAME, FILES, ConfigDirs


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows: Path.home() 读 USERPROFILE
    return home


def _assert_not_ts_dir(path: Path) -> None:
    """负向断言：路径不落在 TS 版配置目录（用户级或项目级）内。"""
    s = str(path)
    assert "/.delta/" not in s
    assert not s.endswith("/.delta")
    assert "\\.delta\\" not in s
    assert not s.endswith("\\.delta")


def test_user_dir_is_delta_py(isolated_home: Path) -> None:
    user_dir = ConfigDirs.user_dir()
    assert user_dir == isolated_home / ".delta-py"
    _assert_not_ts_dir(user_dir)


def test_db_and_secret_paths(isolated_home: Path) -> None:
    db = ConfigDirs.db_path()
    key = ConfigDirs.secret_key_path()
    assert db == isolated_home / ".delta-py" / "agent.db"
    assert key == isolated_home / ".delta-py" / "secret.key"
    _assert_not_ts_dir(db)
    _assert_not_ts_dir(key)


def test_project_dir(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    project_dir = ConfigDirs.project_dir(root)
    assert project_dir == root / ".delta-py"
    _assert_not_ts_dir(project_dir)
    assert ConfigDirs.project_file(root, "agent_md") == root / ".delta-py" / "agent.md"
    assert ConfigDirs.project_file(root, "skills") == root / ".delta-py" / "skills"


def test_user_file_mapping(isolated_home: Path) -> None:
    for key, name in FILES.items():
        p = ConfigDirs.user_file(key)
        assert p == isolated_home / ".delta-py" / name
        _assert_not_ts_dir(p)


def test_files_registry_complete() -> None:
    expected = {
        "models": "models.json",
        "mcp": "mcp.json",
        "cron": "cron.json",
        "notify": "notify.json",
        "db": "agent.db",
        "secret_key": "secret.key",
        "plugin_trust": "plugin-trust.json",
        "agent_md": "agent.md",
        "skills": "skills",
        "hooks": "hooks.json",
        "sandbox": "sandbox.json",
        # T14 P1-18 onboarding 产物
        "onboarding": "onboarding.json",
        "memory_md": "MEMORY.md",
        "agent_md_draft": "agent.md.draft",
        "memory_md_draft": "MEMORY.md.draft",
    }
    assert FILES == expected


def test_dir_name_constant() -> None:
    assert DIR_NAME == ".delta-py"