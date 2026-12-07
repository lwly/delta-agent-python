"""全局测试夹具：隔离 HOME（零污染用户配置，对齐 Fake Provider 隔离 HOME 机制）。"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """HOME/USERPROFILE 指向临时目录，ConfigDirs 全部落点随之隔离。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home
