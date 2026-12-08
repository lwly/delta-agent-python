"""FakeDockerCli：记录 argv 与同步调用序列（测试护栏，T12）。"""

from __future__ import annotations

from dataclasses import dataclass

from delta_agent_core.sandbox.docker_cli import DockerResult


@dataclass
class FakeCall:
    args: list[str]
    timeout_ms: int | None = None
    cwd: str | None = None


class FakeDockerCli:
    """记录 argv 与 exec_sync 调用序列；按首个参数返回预设结果。

    测试护栏约定：每个用例结束后可断言 ``sync_calls`` 仅含预期清理序列。
    """

    def __init__(
        self,
        exec_results: dict[str, DockerResult] | None = None,
        sync_results: dict[str, DockerResult] | None = None,
    ) -> None:
        self.calls: list[FakeCall] = []
        self.sync_calls: list[list[str]] = []
        self.exec_results = exec_results or {}
        self.sync_results = sync_results or {}
        self._default_exec = DockerResult(code=0, stdout="", stderr="", timed_out=False)

    async def exec(
        self,
        args: list[str],
        *,
        timeout_ms: int | None = None,
        abort: object = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        on_stderr_line: object = None,
    ) -> DockerResult:
        self.calls.append(FakeCall(args=list(args), timeout_ms=timeout_ms, cwd=cwd))
        key = args[0] if args else ""
        if key in self.exec_results:
            return self.exec_results[key]
        return self._default_exec

    def exec_sync(self, args: list[str], timeout_ms: int = 2_000) -> DockerResult:
        self.sync_calls.append(list(args))
        key = args[0] if args else ""
        if key in self.sync_results:
            return self.sync_results[key]
        return DockerResult(code=0, stdout="", stderr="", timed_out=False)
