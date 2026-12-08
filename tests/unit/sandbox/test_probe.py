"""探测：四类 reason 分类优先级 + TTL 缓存/单飞。"""

from __future__ import annotations

import asyncio
import time

from fake_docker import FakeDockerCli

from delta_agent_core.sandbox.docker_cli import DockerResult
from delta_agent_core.sandbox.probe import DockerProbe, classify_probe_result, probe_argv


class TestClassifyProbeResult:
    def test优先级_超时最高(self) -> None:
        r = classify_probe_result(
            DockerResult(code=None, stdout="", stderr="docker: command not found", timed_out=True),
            timed_out_from_cli=True,
        )
        assert r.available is False and r.reason == "timeout"

    def test_cli_missing(self) -> None:
        r = classify_probe_result(
            DockerResult(code=127, stdout="", stderr="command not found: docker", timed_out=False)
        )
        assert r.reason == "cli_missing"

    def test_permission_denied(self) -> None:
        r = classify_probe_result(
            DockerResult(
                code=126,
                stdout="",
                stderr="permission denied while trying to connect",
                timed_out=False,
            )
        )
        assert r.reason == "permission_denied"

    def test_available_要求server版本(self) -> None:
        r = classify_probe_result(
            DockerResult(code=0, stdout="27.0.1\n", stderr="", timed_out=False)
        )
        assert r.available is True
        assert r.reason is None
        assert r.server_version == "27.0.1"

    def test_daemon_down_空server版本(self) -> None:
        r = classify_probe_result(DockerResult(code=0, stdout="", stderr="", timed_out=False))
        assert r.available is False and r.reason == "daemon_down"

    def test_daemon_down_正则命中(self) -> None:
        r = classify_probe_result(
            DockerResult(
                code=1,
                stdout="",
                stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
                timed_out=False,
            )
        )
        assert r.available is False and r.reason == "daemon_down"

    def test兜底daemon_down(self) -> None:
        r = classify_probe_result(
            DockerResult(code=42, stdout="junk", stderr="mystery failure", timed_out=False)
        )
        assert r.available is False and r.reason == "daemon_down"

    def test_probe_argv不含docker本身(self) -> None:
        argv = probe_argv()
        assert argv == ["version", "--format", "{{.Server.Version}}"]


class TestDockerProbe:
    def test_ttl缓存与force(self) -> None:
        cli = FakeDockerCli(
            exec_results={
                "version": DockerResult(code=0, stdout="27.0.1\n", stderr="", timed_out=False)
            }
        )
        now = [1000.0]
        probe = DockerProbe(cli, now=lambda: now[0])
        r1 = probe.peek()
        assert r1 is None

        async def _run() -> None:
            first = await probe.get()
            assert first.available is True and first.from_cache is False
            now[0] += 1  # TTL 内
            second = await probe.get()
            assert second.from_cache is True
            now[0] += 60  # 超过 30s TTL
            third = await probe.get()
            assert third.from_cache is False

        asyncio.run(_run())
        assert len(cli.calls) == 2

    def test_force重探与invalidate(self) -> None:
        cli = FakeDockerCli()
        probe = DockerProbe(cli, now=time.time)

        async def _run() -> None:
            await probe.get(force=True)
            await probe.get(force=True)
            probe.invalidate()
            await probe.get()

        asyncio.run(_run())
        assert len(cli.calls) == 3
