"""SandboxRuntime 降级链编排 + run_command 沙箱消费（表驱动对齐 PRD §5.2）。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from fake_docker import FakeDockerCli

from delta_agent_core.sandbox.docker_cli import DockerResult
from delta_agent_core.sandbox.runtime import (
    SandboxConfirmRequest,
    SandboxRuntime,
    SandboxRuntimeDeps,
)
from delta_agent_core.sandbox.types import (
    ResolvedSandboxConfig,
    SandboxConfig,
    SandboxProbeResult,
    SandboxRunOptions,
)


def _resolved(**kw: object) -> ResolvedSandboxConfig:
    return ResolvedSandboxConfig(config=SandboxConfig(**kw), provenance={}, explicit=True)  # type: ignore[arg-type]


def _probe(available: bool, detail: str = "probe detail") -> SandboxProbeResult:
    return SandboxProbeResult(
        available=available,
        reason=None if available else "daemon_down",
        detail=detail,
        probed_at=1.0,
        from_cache=False,
    )


class StubProbe:
    """DockerProbe 同形状替身：peek/get/invalidate。"""

    def __init__(self, result: SandboxProbeResult) -> None:
        self.result = result
        self.invalidated = 0

    def peek(self) -> SandboxProbeResult:
        return self.result

    async def get(self, force: bool = False) -> SandboxProbeResult:
        return self.result

    def invalidate(self) -> None:
        self.invalidated += 1


@dataclass
class StubSandbox:
    """SandboxChannel 同形状替身（run_command 消费测试）。"""

    result: object
    last_opts: SandboxRunOptions | None = None

    async def run(self, command: str, opts: SandboxRunOptions) -> object:
        self.last_opts = opts
        return self.result

    def badge(self) -> object:
        return {"mode": "stub"}


def _make_runtime(
    project_dir: Path,
    config: SandboxConfig,
    probe: StubProbe,
    *,
    cli: FakeDockerCli | None = None,
    seatbelt_cli: FakeDockerCli | None = None,
    interactive: bool = False,
    confirm: object = None,
    profile_root: Path | None = None,
    notices: list | None = None,
) -> SandboxRuntime:
    deps = SandboxRuntimeDeps(
        project_root=str(project_dir),
        session_id="s1",
        project_id="p1",
        interactive=interactive,
        cli=cli,
        seatbelt_cli=seatbelt_cli,
        profile_root=str(profile_root) if profile_root else None,
        confirm_degrade=confirm,
        on_notice=(notices.append if notices is not None else None),
        resolved=_resolved(
            **{
                k: getattr(config, k)
                for k in ("mode", "enforce", "fallback", "image", "network", "keep_container")
            }
        ),
        probe_cache=probe,
    )
    return SandboxRuntime(deps)


def _opts(project_dir: Path) -> SandboxRunOptions:
    return SandboxRunOptions(cwd=str(project_dir), timeout_ms=10_000, abort=asyncio.Event())


# ── 降级链（deny / local / ask）────────────────────────────────────────────


class TestDegradeChain:
    async def test_fallback_deny_拒绝且零docker调用(self, tmp_path) -> None:
        cli = FakeDockerCli()
        notices: list = []
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker"),
            StubProbe(_probe(False)),
            cli=cli,
            notices=notices,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.denied is True
        assert r.diagnostic is not None
        assert r.diagnostic.startswith("[sandbox] Docker 不可用：probe detail")
        assert "下一步任选其一" in r.diagnostic
        assert r.sandbox is not None and r.sandbox.mode == "docker"
        assert cli.calls == []  # 未产生任何 docker 调用
        assert [n.kind for n in notices] == ["unavailable"]
        assert rt.runs[0].denied is True

    async def test_fallback_local_降级本地且通知一次(self, tmp_path) -> None:
        notices: list = []
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="local"),
            StubProbe(_probe(False, "daemon down")),
            notices=notices,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.code == 0
        assert "hi" in r.stdout
        assert r.sandbox is not None
        assert r.sandbox.mode == "local"
        assert r.sandbox.degraded is True
        assert [n.kind for n in notices] == ["degraded"]
        # 第二次运行：不再重复通知，仍降级
        r2 = await rt.run("echo twice", _opts(tmp_path))
        assert r2.sandbox is not None and r2.sandbox.degraded is True
        assert [n.kind for n in notices] == ["degraded"]
        assert rt.runs[1].degraded is True

    async def test_fallback_ask_headless等价deny(self, tmp_path) -> None:
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="ask"),
            StubProbe(_probe(False)),
            interactive=False,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.denied is True
        assert "fallback" in (r.diagnostic or "") or "ask" in (r.diagnostic or "")

    async def test_fallback_ask_交互批准后降级并记忆(self, tmp_path) -> None:
        asks: list[SandboxConfirmRequest] = []

        async def confirm(req: SandboxConfirmRequest) -> bool:
            asks.append(req)
            return True

        notices: list = []
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="ask"),
            StubProbe(_probe(False)),
            interactive=True,
            confirm=confirm,
            notices=notices,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.code == 0 and r.sandbox is not None and r.sandbox.degraded is True
        assert len(asks) == 1
        assert asks[0].variant == "sandbox_degrade"
        assert asks[0].sandbox is not None
        # 第二次：已记忆，不再询问
        await rt.run("echo twice", _opts(tmp_path))
        assert len(asks) == 1
        # 独立通道：请求带命令与原因，非 allow_session 权限语义
        assert asks[0].args == {"command": "echo hi"}

    async def test_fallback_ask_拒绝则deny(self, tmp_path) -> None:
        async def confirm(req: SandboxConfirmRequest) -> bool:
            return False

        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="ask"),
            StubProbe(_probe(False)),
            interactive=True,
            confirm=confirm,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.denied is True

    async def test_enforce_下不降级_即使ask(self, tmp_path) -> None:
        asked: list[bool] = []

        async def confirm(req: SandboxConfirmRequest) -> bool:
            asked.append(True)
            return True

        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="ask", enforce=True),
            StubProbe(_probe(False)),
            interactive=True,
            confirm=confirm,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.denied is True
        assert asked == []  # enforce：降级确认也不给
        assert "enforce" in (r.diagnostic or "")


# ── docker 就绪路径 ────────────────────────────────────────────────────────


class TestDockerReady:
    async def test_就绪走容器_含首次残留检查(self, tmp_path) -> None:
        cli = FakeDockerCli()
        rt = _make_runtime(tmp_path, SandboxConfig(mode="docker"), StubProbe(_probe(True)), cli=cli)
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.code == 0
        # 首次进容器前先做残留检查
        assert cli.calls[0].args[:4] == ["ps", "-a", "--filter", "label=delta.created"]
        assert any(c.args[0] == "run" for c in cli.calls)
        assert r.sandbox is not None and r.sandbox.mode == "docker"
        assert rt.runs[0].mode == "docker"

    async def test_残留容器触发gc建议(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "ps": DockerResult(code=0, stdout="delta-stale-1\n", stderr="", timed_out=False)
            }
        )
        notices: list = []
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker"),
            StubProbe(_probe(True)),
            cli=cli,
            notices=notices,
        )
        await rt.run("echo hi", _opts(tmp_path))
        assert any(n.kind == "gc_suggest" and "1 个残留容器" in n.detail for n in notices)
        # 整会话只查一次
        n_calls = len([c for c in cli.calls if c.args[0] == "ps"])
        await rt.run("echo again", _opts(tmp_path))
        assert len([c for c in cli.calls if c.args[0] == "ps"]) == n_calls

    async def test_daemon中途挂掉_探测缓存失效(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "run": DockerResult(
                    code=1,
                    stdout="",
                    stderr="Cannot connect to the Docker daemon at unix:///x",
                    timed_out=False,
                )
            }
        )
        probe = StubProbe(_probe(True))
        rt = _make_runtime(tmp_path, SandboxConfig(mode="docker"), probe, cli=cli)
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.code == 1
        assert probe.invalidated == 1

    async def test_镜像拉取失败_合成probe走降级链_local(self, tmp_path) -> None:
        cli = FakeDockerCli(
            exec_results={
                "image": DockerResult(code=1, stdout="", stderr="", timed_out=False),
                "pull": DockerResult(
                    code=1, stdout="", stderr="no route to host\n", timed_out=False
                ),
            }
        )
        notices: list = []
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="docker", fallback="local"),
            StubProbe(_probe(True)),
            cli=cli,
            notices=notices,
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        assert r.code == 0
        assert r.sandbox is not None and r.sandbox.degraded is True
        assert rt.image_probe is not None
        assert rt.image_probe.reason == "image_unavailable"
        # 第二次：直接命中合成的 image_probe → local，不再触碰 docker
        n_calls = len(cli.calls)
        await rt.run("echo twice", _opts(tmp_path))
        assert len(cli.calls) == n_calls


# ── seatbelt 路径 ──────────────────────────────────────────────────────────


class TestSeatbeltPath:
    async def test_seatbelt可用即执行(self, tmp_path) -> None:
        cli = FakeDockerCli()
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="seatbelt"),
            StubProbe(_probe(False)),
            seatbelt_cli=cli,
            profile_root=tmp_path / "sbx",
        )
        r = await rt.run("echo hi", _opts(tmp_path))
        # seatbelt 走自身探测（macOS 上可用）；fake cli 执行成功
        assert r.code == 0
        assert r.sandbox is not None and r.sandbox.mode == "seatbelt"
        assert any(c.args[0] == "-f" for c in cli.calls)

    async def test_state快照(self, tmp_path) -> None:
        cli = FakeDockerCli()
        rt = _make_runtime(
            tmp_path,
            SandboxConfig(mode="seatbelt"),
            StubProbe(_probe(False)),
            seatbelt_cli=cli,
            profile_root=tmp_path / "sbx",
        )
        await rt.run("echo hi", _opts(tmp_path))
        st = rt.state()
        assert st.mode == "seatbelt"
        assert st.explicit is True
        assert st.degraded is False
        assert len(st.runs) == 1


# ── run_command 沙箱消费 ───────────────────────────────────────────────────


class TestRunCommandSandboxConsumption:
    def _ctx(self, project_dir: Path, sandbox: object):
        from delta_agent_core.tools.base import ToolContext

        async def allow(req: object):
            from delta_agent_core.tools.base import ConfirmResult

            return ConfirmResult(approved=True)

        return ToolContext(
            session_id="s1",
            project_id="p1",
            project_root=str(project_dir),
            confirm=allow,
            sandbox=sandbox,  # type: ignore[arg-type]
        )

    async def test_沙箱下拒绝后台执行(self, tmp_path) -> None:
        from delta_agent_core.tools.builtin.run_command import RunCommandTool

        tool = RunCommandTool()
        res = await tool.execute(
            {"command": "echo hi", "run_in_background": True},
            self._ctx(tmp_path, StubSandbox(result=None)),
        )
        assert res.ok is False
        assert res.error == "background_unsupported_in_sandbox"

    async def test_denied透传diagnostic(self, tmp_path) -> None:
        from delta_agent_core.sandbox.types import SandboxExecResult
        from delta_agent_core.tools.builtin.run_command import RunCommandTool

        tool = RunCommandTool()
        res = await tool.execute(
            {"command": "echo hi", "cwd": "."},
            self._ctx(
                tmp_path,
                StubSandbox(
                    result=SandboxExecResult(
                        code=None,
                        stdout="",
                        stderr="",
                        timed_out=False,
                        denied=True,
                        diagnostic="[sandbox] Docker 不可用：x\n  下一步任选其一：…",
                    )
                ),
            ),
        )
        assert res.ok is False
        assert res.output.startswith("[sandbox] Docker 不可用")
        assert "[exit code" not in res.output  # 不走 trimOutput

    async def test_成功结果带hints与meta(self, tmp_path) -> None:
        from delta_agent_core.sandbox.types import SandboxExecResult, SandboxMeta
        from delta_agent_core.tools.builtin.run_command import RunCommandTool

        tool = RunCommandTool()
        stub = StubSandbox(
            result=SandboxExecResult(
                code=0,
                stdout="hi\n",
                stderr="",
                timed_out=False,
                hints=["[sandbox] hint-1"],
                sandbox=SandboxMeta(
                    mode="docker",
                    image="img",
                    exit_code=0,
                    ms=1.0,
                    pulled=False,
                    container_name="delta-x",
                ),
            )
        )
        res = await tool.execute({"command": "echo hi", "cwd": "."}, self._ctx(tmp_path, stub))
        assert res.ok is True
        assert res.output.endswith("[sandbox] hint-1")
        assert res.meta is not None
        assert res.meta["sandbox"]["mode"] == "docker"
        assert res.meta["sandbox"]["containerName"] == "delta-x"
        # opts 透传：cwd 归一到项目根、abort 即 ctx.abort
        assert stub.last_opts is not None
        assert stub.last_opts.abort is not None

    async def test_失败码hints追加(self, tmp_path) -> None:
        from delta_agent_core.sandbox.types import SandboxExecResult
        from delta_agent_core.tools.builtin.run_command import RunCommandTool

        tool = RunCommandTool()
        res = await tool.execute(
            {"command": "nope", "cwd": "."},
            self._ctx(
                tmp_path,
                StubSandbox(
                    result=SandboxExecResult(
                        code=127,
                        stdout="",
                        stderr="command not found",
                        timed_out=False,
                        hints=["[sandbox] 命令不存在"],
                    )
                ),
            ),
        )
        assert res.ok is False
        assert "command not found" in res.output
        assert res.output.endswith("[sandbox] 命令不存在")

    async def test_无sandbox_历史路径不变(self, tmp_path) -> None:
        from delta_agent_core.tools.base import ToolContext
        from delta_agent_core.tools.builtin.run_command import RunCommandTool

        async def allow(req: object):
            from delta_agent_core.tools.base import ConfirmResult

            return ConfirmResult(approved=True)

        ctx = ToolContext(
            session_id="s1", project_id="p1", project_root=str(tmp_path), confirm=allow
        )
        res = await RunCommandTool().execute({"command": "echo plain", "cwd": "."}, ctx)
        assert res.ok is True
        assert "plain" in res.output
        assert "[exit code: 0]" in res.output
        assert res.meta is None
