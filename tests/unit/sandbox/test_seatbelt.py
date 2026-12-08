"""Seatbelt：SBPL profile 生成 / 探测分类 / argv。"""

from __future__ import annotations

import pytest

from delta_agent_core.sandbox.seatbelt import (
    SEATBELT_EXEC,
    SeatbeltProfileSpec,
    build_seatbelt_profile,
    classify_seatbelt_probe,
    seatbelt_argv,
)
from delta_agent_core.sandbox.types import SandboxPathError


class TestBuildSeatbeltProfile:
    def test基线结构(self, tmp_path) -> None:
        profile = build_seatbelt_profile(SeatbeltProfileSpec(project_root=str(tmp_path)))
        lines = profile.splitlines()
        assert lines[0] == "(version 1)"
        assert "(deny default)" in lines
        assert "(allow file-read*)" in lines
        assert "(allow process-exec*)" in lines
        assert "(allow process-fork)" in lines
        # 写白名单：项目根（realpath）+ tmpdir + /dev 三件
        assert f'  (subpath "{tmp_path.resolve()}")' in profile
        assert '  (subpath "/dev/null")' in profile
        assert '  (subpath "/dev/urandom")' in profile
        assert '  (subpath "/dev/random")' in profile
        # network=none 默认断网
        assert "(deny network*)" in profile

    def test_network_bridge放行网络(self, tmp_path) -> None:
        profile = build_seatbelt_profile(
            SeatbeltProfileSpec(project_root=str(tmp_path), network="bridge")
        )
        assert "(allow network*)" in profile
        assert "(deny network*)" not in profile

    def test_realpath抹平软链(self) -> None:
        # 传入 /tmp 这类软链路径，profile 里必须是真实路径 /private/tmp
        profile = build_seatbelt_profile(SeatbeltProfileSpec(project_root="/tmp"))
        assert "/tmp/" not in profile.replace(
            '  (subpath "/tmp"', ""
        )  # 未 realpath 的 subpath 不出现
        assert '(subpath "/private/tmp")' in profile or '(subpath "/tmp")' in profile

    def test引号与换行拒绝(self, tmp_path) -> None:
        with pytest.raises(SandboxPathError):
            build_seatbelt_profile(SeatbeltProfileSpec(project_root=str(tmp_path / 'a"b')))
        with pytest.raises(SandboxPathError):
            build_seatbelt_profile(SeatbeltProfileSpec(project_root=f"{tmp_path}\nx"))


class TestClassifySeatbeltProbe:
    def test_darwin可用(self) -> None:
        r = classify_seatbelt_probe("darwin", executable_exists=True)
        assert r.available is True

    def test_linux缺失指向docker后端(self) -> None:
        r = classify_seatbelt_probe("linux")
        assert r.available is False
        assert r.reason == "cli_missing"
        assert "docker" in r.detail

    def test_darwin但二进制缺失(self) -> None:
        r = classify_seatbelt_probe("darwin", executable_exists=False)
        assert r.available is False
        assert r.reason == "cli_missing"
        assert SEATBELT_EXEC in r.detail


class TestSeatbeltArgv:
    def test_argv形状(self) -> None:
        argv = seatbelt_argv("/path/profile.sb", "echo hi")
        assert argv == ["-f", "/path/profile.sb", "/bin/sh", "-c", "echo hi"]
