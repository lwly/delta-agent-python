"""DockerExecutor / LocalExecutor / SeatbeltExecutor：argv、清理序列、拉取失败、hints。"""

from __future__ import annotations

import asyncio

import pytest
from fake_docker import FakeDockerCli

from delta_agent_core.sandbox.docker_cli import DockerResult
from delta_agent_core.sandbox.executor import (
    DockerExecutor,
    DockerExecutorOptions,
    LocalExecutor,
    build_hints,
)
from delta_agent_core.sandbox.seatbelt import SeatbeltExecutor
from delta_agent_core.sandbox.types import (
    DEFAULT_SANDBOX_IMAGE,
    ResolvedSandboxConfig,
    SandboxConfig,
    SandboxRunOptions,
    SandboxUnavailableError,
)

IMG = DEFAULT_SANDBOX_IMAGE


def _resolved(**kw: object) -> ResolvedSandboxConfig:
    return ResolvedSandboxConfig(config=SandboxConfig(**kw), provenance={}, explicit=True)  # type: ignore[arg-type]


def _docker_exec(
    resolved: ResolvedSandboxConfig, project_dir, cli: FakeDockerCli
) -> DockerExecutor:
    cli.exec_results.setdefault(
        "image", DockerResult(code=0, stdout="sha256:beef", stderr="", timed_out=False)
    )
    return DockerExecutor(
        DockerExecutorOptions(
            resolved=resolved,
            project_root=str(project_dir),
            session_id="s1",
            project_id="p1",
            cli=cli,
            host_env={"API_KEY": "secret", "HOME": "/root"},
        )
    )


def _opts(project_dir) -> SandboxRunOptions:
    return SandboxRunOptions(cwd=str(project_dir), timeout_ms=5_000, abort=asyncio.Event())


# ── LocalExecutor ──────────────────────────────────────────────────────────


class TestLocalExecutor:
    async def test显式配置才产出_meta(self, tmp_path) -> None:
        implicit = ResolvedSandboxConfig(config=SandboxConfig(), provenance={}, explicit=False)
        r = await LocalExecutor(implicit).run("echo hi", _opts(tmp_path))
        assert r.code == 0
        assert "hi" in r.stdout
        assert r.sandbox is None  # Z3：未显式配置 → 无 meta（历史行为逐字节一致）

    async def test显式配置产出_local_meta(self, tmp_path) -> None:
        r = await LocalExecutor(_resolved(mode="local")).run("echo hi", _opts(tmp_path))
        assert r.sandbox is not None
        assert r.sandbox.mode == "local"
        assert r.sandbox.exit_code == 0

    async def test_bad_command_exit_code(self, tmp_path) -> None:
        r = await LocalExecutor(_resolved(mode="local")).run("exit 3", _opts(tmp_path))
        assert r.code == 3
        assert r.sandbox is not None and r.sandbox.exit_code == 3


# ── DockerExecutor.run ─────────────────────────────────────────────────────


class TestDockerRun:
    async def test_argv与meta_镜像已在本地(self, tmp_path) -> None:
        cli = FakeDockerCli()  # 默认 inspect/exec 全部 code=0
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        r = await ex.run("echo hi", _opts(tmp_path))

        assert cli.calls[0].args == ["image", "inspect", IMG, "--format", "{{.Id}}"]
        run_argv = cli.calls[-1].args
        assert run_argv[0] == "run"
        assert run_argv[-5:] == ["--entrypoint", "/bin/sh", IMG, "-c", "echo hi"]
        assert r.code == 0
        assert r.sandbox is not None
        assert r.sandbox.mode == "docker"
        assert r.sandbox.image == IMG
        assert r.sandbox.container_name is not None
        assert r.sandbox.container_name.startswith("delta-")
        assert r.sandbox.pulled is False
        assert r.sandbox.exit_code == 0

    async def test_超时触发清理序列_kill先于rm(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={"run": DockerResult(code=None, stdout="", stderr="", timed_out=True)}
        )
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        r = await ex.run("sleep 99", _opts(tmp_path))
        assert r.timed_out is True
        name = r.sandbox.container_name
        # 顺序即契约：kill → rm -f
        assert cli.sync_calls == [["kill", name], ["rm", "-f", name]]

    async def test_keepContainer不清理(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={"run": DockerResult(code=None, stdout="", stderr="", timed_out=True)}
        )
        ex = _docker_exec(_resolved(mode="docker", keep_container=True), tmp_path, cli)
        await ex.run("sleep 99", _opts(tmp_path))
        assert cli.sync_calls == []

    async def test_未超时不清理(self, tmp_path) -> None:
        cli = FakeDockerCli()
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        await ex.run("echo hi", _opts(tmp_path))
        assert cli.sync_calls == []

    async def test_工作区外cwd拒绝_零docker调用(self, tmp_path) -> None:
        cli = FakeDockerCli()
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        outside = tmp_path.parent / "outside"
        outside.mkdir()
        from delta_agent_core.sandbox.types import SandboxPathError

        with pytest.raises(SandboxPathError):
            await ex.run("echo x", SandboxRunOptions(cwd=str(outside), timeout_ms=1_000))
        assert cli.calls == []

    async def test_debug_argv经过脱敏(self, tmp_path) -> None:
        seen: list[list[str]] = []
        cli = FakeDockerCli()
        opts = DockerExecutorOptions(
            resolved=_resolved(mode="docker"),
            project_root=str(tmp_path),
            session_id="s1",
            project_id="p1",
            cli=cli,
            host_env={"API_KEY": "secret"},
            on_debug_argv=seen.append,
        )
        ex = DockerExecutor(opts)
        await ex.run("echo hi", _opts(tmp_path))
        assert seen, "on_debug_argv 未触发"
        assert all("secret" not in " ".join(a) for a in seen)


# ── 镜像拉取 ───────────────────────────────────────────────────────────────


class TestImagePull:
    async def test_拉取失败不再重试(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "image": DockerResult(code=1, stdout="", stderr="", timed_out=False),
                "pull": DockerResult(
                    code=1, stdout="", stderr="denied: manifest unknown\nmore", timed_out=False
                ),
            }
        )
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        with pytest.raises(SandboxUnavailableError) as ei:
            await ex.run("echo hi", _opts(tmp_path))
        assert "manifest unknown" in ei.value.detail
        n_after_first = len(cli.calls)  # inspect + pull
        with pytest.raises(SandboxUnavailableError) as ei2:
            await ex.run("echo hi", _opts(tmp_path))
        assert "不再重试" in ei2.value.detail
        assert len(cli.calls) == n_after_first  # 无新 docker 调用

    async def test_拉取成功通知一次_pulled标记(self, tmp_path) -> None:
        notices: list[object] = []
        cli = FakeDockerCli(
            exec_results={
                "image": DockerResult(code=1, stdout="", stderr="", timed_out=False),
                "pull": DockerResult(code=0, stdout="", stderr="", timed_out=False),
            }
        )
        opts = DockerExecutorOptions(
            resolved=_resolved(mode="docker"),
            project_root=str(tmp_path),
            session_id="s1",
            project_id="p1",
            cli=cli,
            on_notice=notices.append,
        )
        ex = DockerExecutor(opts)
        r = await ex.run("echo hi", _opts(tmp_path))
        assert r.sandbox is not None and r.sandbox.pulled is True
        assert len([n for n in notices if getattr(n, "kind", "") == "pulled"]) == 1
        # 第二次：镜像已在本地，不再通知
        await ex.run("echo again", _opts(tmp_path))
        assert r.sandbox.pulled is True
        assert len([n for n in notices if getattr(n, "kind", "") == "pulled"]) == 1

    async def test_pull_独立超时不计命令超时(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "image": DockerResult(code=1, stdout="", stderr="", timed_out=False),
                "pull": DockerResult(code=0, stdout="", stderr="", timed_out=False),
            }
        )
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        await ex.run("echo hi", SandboxRunOptions(cwd=str(tmp_path), timeout_ms=500))
        pull_call = next(c for c in cli.calls if c.args[0] == "pull")
        assert pull_call.timeout_ms == 300_000  # 默认 pullTimeoutMs，而非命令的 500ms


# ── 残留 / gc ──────────────────────────────────────────────────────────────


class TestResiduesAndGc:
    async def test_list_containers_过滤delta前缀(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "ps": DockerResult(
                    code=0,
                    stdout="delta-s1-abc123\nother\n\ndelta-p9-def456\n",
                    stderr="",
                    timed_out=False,
                )
            }
        )
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        names = await ex.list_containers()
        assert names == ["delta-s1-abc123", "delta-p9-def456"]

    async def test_gc_并发清理并计数(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "ps": DockerResult(
                    code=0, stdout="delta-a\ndelta-b\ndelta-c\n", stderr="", timed_out=False
                )
            }
        )
        ex = _docker_exec(_resolved(mode="docker"), tmp_path, cli)
        r = await ex.gc()
        assert r.removed == 3
        assert sorted(r.names) == ["delta-a", "delta-b", "delta-c"]
        assert all(c.args[0] == "rm" and c.args[1] == "-f" for c in cli.calls[1:])


# ── build_hints（失败后分类）───────────────────────────────────────────────


class TestBuildHints:
    def _cfg(self, **kw: object):
        return SandboxConfig(**kw)  # type: ignore[arg-type]

    def test_127_命令不存在(self) -> None:
        hints = build_hints(
            DockerResult(code=127, stdout="", stderr="", timed_out=False), self._cfg()
        )
        assert any("不存在" in h and "sandbox.image" in h for h in hints)

    def test_137_OOM(self) -> None:
        hints = build_hints(
            DockerResult(code=137, stdout="", stderr="", timed_out=False), self._cfg(memory_mb=512)
        )
        assert any("512MB" in h for h in hints)

    def test_126_权限不足(self) -> None:
        hints = build_hints(
            DockerResult(code=126, stdout="", stderr="", timed_out=False), self._cfg()
        )
        assert any("readOnlyRoot" in h for h in hints)

    def test_network_none_网络不可达(self) -> None:
        hints = build_hints(
            DockerResult(
                code=1,
                stdout="",
                stderr="curl: (6) Could not resolve: getaddrinfo failed",
                timed_out=False,
            ),
            self._cfg(network="none"),
        )
        assert any("network=none" in h and "bridge" in h for h in hints)

    def test_成功不产生hints(self) -> None:
        assert (
            build_hints(DockerResult(code=0, stdout="", stderr="", timed_out=False), self._cfg())
            == []
        )


# ── SeatbeltExecutor（fake cli 注入）───────────────────────────────────────


class TestSeatbeltExecutorRun:
    async def test_argv_profile与meta(self, tmp_path) -> None:
        cli = FakeDockerCli()
        ex = SeatbeltExecutor(
            _resolved(mode="seatbelt"),
            str(tmp_path),
            cli=cli,
            profile_root=str(tmp_path / "sbx"),
        )
        r = await ex.run("echo hi", SandboxRunOptions(cwd=str(tmp_path), timeout_ms=5_000))
        assert cli.calls[0].args[0] == "-f"
        profile_path = cli.calls[0].args[1]
        assert cli.calls[0].args[2:] == ["/bin/sh", "-c", "echo hi"]
        assert cli.calls[0].cwd == str(tmp_path)
        assert r.sandbox is not None
        assert r.sandbox.mode == "seatbelt"
        assert r.sandbox.profile == profile_path
        # profile 落盘且同一 runtime 只写一次
        from pathlib import Path

        assert Path(profile_path).exists()
        again = await ex.run("echo twice", SandboxRunOptions(cwd=str(tmp_path), timeout_ms=5_000))
        assert again.sandbox is not None
        assert again.sandbox.profile == profile_path
        assert len([c for c in cli.calls if c.args[0] == "-f"]) == 2

    async def test_workspace守卫先于子进程(self, tmp_path) -> None:
        cli = FakeDockerCli()
        ex = SeatbeltExecutor(
            _resolved(mode="seatbelt"),
            str(tmp_path),
            cli=cli,
            profile_root=str(tmp_path / "sbx"),
        )
        from delta_agent_core.sandbox.types import SandboxPathError

        outside = tmp_path.parent / "sbx-outside"
        outside.mkdir()
        with pytest.raises(SandboxPathError):
            await ex.run("echo x", SandboxRunOptions(cwd=str(outside), timeout_ms=1_000))
        assert cli.calls == []
