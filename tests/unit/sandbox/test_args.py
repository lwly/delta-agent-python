"""argv 组装器：有序数组即契约（§5.2 表 24 段），逐段断言。"""

from __future__ import annotations

import pytest

from delta_agent_core.sandbox.args import (
    DockerRunSpec,
    build_docker_run_args,
    container_name,
    container_workdir,
    normalize_mount_source,
    passthrough_env_names,
    redact_argv,
    relative_cwd_of,
    resolve_timezone,
)
from delta_agent_core.sandbox.config import realpath_or
from delta_agent_core.sandbox.types import SandboxConfig, SandboxPathError


def _spec(tmp_path, **overrides):
    cfg = overrides.pop("config", None) or SandboxConfig()
    labels = {"session": "s1", "project": "p1", "created": "2026-01-01T00:00:00Z"}
    defaults = dict(
        config=cfg,
        project_root=realpath_or(str(tmp_path)),
        relative_cwd="",
        command="echo hi",
        container_name="delta-s1-abc123",
        labels=labels,
    )
    defaults.update(overrides)
    return DockerRunSpec(**defaults)


class TestBuildDockerRunArgs:
    def test_24段完整顺序(self, tmp_path) -> None:
        argv = build_docker_run_args(_spec(tmp_path))
        assert argv[0] == "run"
        assert argv[1] == "--rm"
        i = argv.index("--name")
        assert argv[i + 1] == "delta-s1-abc123"
        # 3 个 label
        for label_key in (
            "delta.session=s1",
            "delta.project=p1",
            "delta.created=2026-01-01T00:00:00Z",
        ):
            assert label_key in argv
        # 加固基线
        assert argv.index("--read-only") > 0
        assert argv[argv.index("--cap-drop") + 1] == "ALL"
        assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
        # 网络
        assert argv[argv.index("--network") + 1] == "none"
        # 资源上限
        assert argv[argv.index("--memory") + 1] == "2048m"
        assert argv[argv.index("--memory-swap") + 1] == "2048m"
        assert argv[argv.index("--cpus") + 1] == "2"
        assert argv[argv.index("--pids-limit") + 1] == "512"
        # 唯一挂载
        m = argv[argv.index("--mount") + 1]
        assert m.startswith("type=bind,source=")
        assert "target=/workspace" in m
        # tmpfs
        assert argv.count("--tmpfs") == 2
        # user
        assert argv[argv.index("--user") + 1] == "1000:1000"
        # env
        assert "-e" in argv
        assert "LANG=C.UTF-8" in argv
        assert any(a.startswith("TZ=") for a in argv)
        # workdir
        assert argv[argv.index("--workdir") + 1] == "/workspace"
        # 尾部五段：entrypoint 覆盖 + 镜像 + 命令作为单元素
        assert argv[-5] == "--entrypoint"
        assert argv[-4] == "/bin/sh"
        assert argv[-3] == "node:22-bookworm-slim"
        assert argv[-2] == "-c"
        assert argv[-1] == "echo hi"

    def test_keepContainer不带rm_user为空省略段(self, tmp_path) -> None:
        cfg = SandboxConfig(keep_container=True, user=None)
        argv = build_docker_run_args(_spec(tmp_path, config=cfg))
        assert "--rm" not in argv
        assert "--user" not in argv

    def test相对cwd进workdir(self, tmp_path) -> None:
        argv = build_docker_run_args(_spec(tmp_path, relative_cwd="src/sub"))
        assert argv[argv.index("--workdir") + 1] == "/workspace/src/sub"

    def test_env白名单只透传名字(self, tmp_path) -> None:
        argv = build_docker_run_args(_spec(tmp_path, host_env={"API_KEY": "secret"}))
        cfg = SandboxConfig(env=["API_KEY"])
        argv2 = build_docker_run_args(_spec(tmp_path, config=cfg, host_env={"API_KEY": "secret"}))
        assert "API_KEY" in argv2
        assert argv2[-1] == "echo hi"
        # 值绝不出现在 argv
        assert "secret" not in argv2
        del argv

    def test_passthrough_env_names宿主缺变量则跳过(self) -> None:
        cfg = SandboxConfig(env=["PRESENT", "MISSING"])
        names = passthrough_env_names(cfg, {"PRESENT": "1"})
        assert names == ["PRESENT"]


class TestContainerWorkdir:
    def test根与相对路径(self) -> None:
        assert container_workdir("") == "/workspace"
        assert container_workdir(".") == "/workspace"
        assert container_workdir("a/b") == "/workspace/a/b"

    def test绝对路径与逃逸拒绝(self) -> None:
        with pytest.raises(SandboxPathError):
            container_workdir("/etc")
        with pytest.raises(SandboxPathError):
            container_workdir("../escape")


class TestRelativeCwdOf:
    def test工作区内相对化(self, tmp_path) -> None:
        root = realpath_or(str(tmp_path))
        assert relative_cwd_of(root, str(tmp_path / "src")) == "src"
        assert relative_cwd_of(root, root) == ""

    def test工作区外拒绝(self, tmp_path) -> None:
        root = realpath_or(str(tmp_path))
        with pytest.raises(SandboxPathError):
            relative_cwd_of(root, str(tmp_path.parent))


class TestNormalizeMountSource:
    def test拒绝逗号引号换行(self) -> None:
        for bad in ("/a,b", '/a"b', "/a\nb"):
            with pytest.raises(SandboxPathError):
                normalize_mount_source(bad)

    def test_win32盘符大写与正斜杠(self) -> None:
        out = normalize_mount_source("c:\\work\\proj", platform="win32")
        assert out == "C:/work/proj"


class TestContainerName:
    def test格式与随机位(self) -> None:
        name = container_name("session-uuid-xyz", rand="cafefe")
        assert name.startswith("delta-")
        assert name.endswith("-cafefe")
        assert "sessionuuidxyz"[:8] in name


class TestRedactArgv:
    def test_env值打码(self) -> None:
        assert redact_argv(["-e", "FOO=bar", "run"]) == ["-e", "FOO=***", "run"]
        assert redact_argv(["-e", "FOO", "run"]) == ["-e", "FOO", "run"]


class TestResolveTimezone:
    def test_env优先与兜底(self) -> None:
        assert resolve_timezone({"TZ": "Asia/Shanghai"}) == "Asia/Shanghai"
        tz = resolve_timezone({})
        assert tz and tz.strip()
