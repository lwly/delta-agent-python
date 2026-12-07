"""McpManager：MCP 服务器连接生命周期（官方 ``mcp`` Python SDK，对齐 TS McpManager）。

本模块的「连接管理」指的是 MCP 客户端会话的建立/复用/断开/重连，**不是**
工具执行本身（执行委托见 ``bridge.py``）或配置读写（见 ``config.py``）。

行为约定：

- transport 可注入（测试用内存流，不 spawn 子进程）；缺省 stdio / streamable HTTP；
- ``connect`` 幂等；``reconnect`` 断线 ×3 指数退避，全败摘除（连接与配置一并移除）
  并经包级 logger 提示（不新增 AgentEvent 事件类型——红线）；
- ``call_tool`` 超时熔断（默认 60s，per-config ``timeoutMs`` 覆盖）不重试，
  失败文本原样回喂给模型（对齐 TS 技术方案 §10）；
- ``headers`` 的 ``enc:v1:`` 密文在连接时经 KeyStore 解密，明文不落日志。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import (  # type: ignore[attr-defined]
    create_mcp_http_client as _create_http_client,
)
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Implementation

from delta_agent_shared import DeltaError
from delta_agent_shared.types import ToolResult, ToolSpec

from ..providers.keystore import KeyStore
from .config import McpServerConfig

logger = logging.getLogger("delta_agent_core.mcp")

DEFAULT_CALL_TIMEOUT_S = 60.0
RECONNECT_ATTEMPTS = 3

TransportStreams = tuple[Any, Any]
"""(read_stream, write_stream) 对；具体协议类型由 SDK 内部持有，管理器不感知。"""
TransportFactory = Callable[[McpServerConfig], AbstractAsyncContextManager[TransportStreams]]

_CONN_CLOSED_RE = re.compile(r"closed|not connected|disconnected|broken pipe", re.I)
_TIMEOUT_RE = re.compile(r"timed? ?out", re.I)


@contextlib.asynccontextmanager
async def default_transport_factory(
    cfg: McpServerConfig,
) -> AsyncIterator[TransportStreams]:
    """官方 SDK 缺省 transport：stdio 子进程 / streamable HTTP（对齐 TS F-48）。"""
    if cfg.url:
        kwargs: dict[str, Any] = {}
        if cfg.headers:
            kwargs["http_client"] = _create_http_client(
                headers=decrypt_mcp_headers(cfg.headers)
            )
        async with streamable_http_client(cfg.url, **kwargs) as streams:
            yield streams
    else:
        params = StdioServerParameters(
            command=cfg.command or "",
            args=cfg.args,
            env={**os.environ, **cfg.env} if cfg.env else None,
        )
        async with stdio_client(params) as streams:
            yield streams


def decrypt_mcp_headers(headers: dict[str, str]) -> dict[str, str]:
    """连接前解密 headers：``enc:v1:`` 密文走 KeyStore，明文原样通过。"""
    if not headers:
        return {}
    keystore = KeyStore()
    out: dict[str, str] = {}
    for k, v in headers.items():
        if v.startswith("enc:v1:"):
            plain = keystore.decrypt(v)
            if not plain:
                raise DeltaError(
                    f"mcp header「{k}」解密失败：密文可能来自其他机器，"
                    "请用 delta-py mcp add 重新配置该 header",
                    code="mcp_header_decrypt",
                )
            out[k] = plain
        else:
            out[k] = v
    return out


class _Connection:
    """单个服务器的活跃连接（exit stack 保活 transport 与 session）。"""

    def __init__(self, session: ClientSession, stack: contextlib.AsyncExitStack) -> None:
        self.session = session
        self.stack = stack

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.stack.aclose()


class McpManager:
    """MCP 客户端管理器：connect / list_tools / call_tool / reconnect / 摘除。"""

    def __init__(
        self,
        *,
        transport_factory: TransportFactory | None = None,
        reconnect_backoff_s: float = 0.5,
    ) -> None:
        self._factory = transport_factory or default_transport_factory
        self._configs: dict[str, McpServerConfig] = {}
        self._connections: dict[str, _Connection] = {}
        self._reconnect_backoff_s = reconnect_backoff_s

    # ── 连接生命周期 ──────────────────────────────────────────────────────

    def servers(self) -> list[str]:
        """当前已连接的服务器名。"""
        return list(self._connections)

    def has(self, server_id: str) -> bool:
        return server_id in self._connections

    async def connect(self, server_id: str, cfg: McpServerConfig) -> None:
        """建立连接（幂等：已连接直接返回）。失败抛出，由调用方决定降级。"""
        if server_id in self._connections:
            return
        stack = contextlib.AsyncExitStack()
        try:
            streams = await stack.enter_async_context(self._factory(cfg))
            session = await stack.enter_async_context(
                ClientSession(
                    streams[0],
                    streams[1],
                    client_info=Implementation(name="delta-agent-py", version="0.1.0"),
                )
            )
            await session.initialize()
        except BaseException:
            with contextlib.suppress(Exception):
                await stack.aclose()
            raise
        self._configs[server_id] = cfg
        self._connections[server_id] = _Connection(session, stack)

    async def connect_all(
        self, configs: dict[str, McpServerConfig]
    ) -> dict[str, str]:
        """批量连接：失败不中断其余服务器，返回 ``{name: error}``（仅失败项）。"""
        errors: dict[str, str] = {}
        for name, cfg in configs.items():
            try:
                await self.connect(name, cfg)
            except Exception as exc:  # noqa: BLE001 — 单服务器故障不阻塞启动
                errors[name] = str(exc)
                logger.warning("mcp server %s connect failed: %s", name, exc)
        return errors

    async def disconnect(self, server_id: str) -> None:
        conn = self._connections.pop(server_id, None)
        self._configs.pop(server_id, None)
        if conn is not None:
            await conn.close()

    async def disconnect_all(self) -> None:
        for name in list(self._connections):
            await self.disconnect(name)

    async def reconnect(self, server_id: str) -> bool:
        """断线重连 ×3（指数退避）；全败摘除（连接 + 配置）并记录日志。

        返回 True 表示重连成功。摘除后调用方后续 ``call_tool`` 得到
        ``mcp_not_connected`` 失败结果（工具不再可用）。
        """
        cfg = self._configs.get(server_id)
        if cfg is None:
            return False
        delay = self._reconnect_backoff_s
        last_error = ""
        for _attempt in range(RECONNECT_ATTEMPTS):
            await self._drop(server_id)
            try:
                await self.connect(server_id, cfg)
                logger.info("mcp server %s reconnected", server_id)
                return True
            except Exception as exc:  # noqa: BLE001 — 重连逐次吞错
                last_error = str(exc)
                if _attempt < RECONNECT_ATTEMPTS - 1:
                    await asyncio.sleep(delay)
                    delay *= 2
        await self.disconnect(server_id)
        logger.warning(
            "mcp server %s unavailable after %d reconnect attempts, removed: %s",
            server_id,
            RECONNECT_ATTEMPTS,
            last_error,
        )
        return False

    async def _drop(self, server_id: str) -> None:
        conn = self._connections.pop(server_id, None)
        if conn is not None:
            await conn.close()

    # ── 工具发现 / 执行 ──────────────────────────────────────────────────

    async def list_tools(self, server_id: str) -> list[ToolSpec]:
        """服务器暴露的原始工具描述（缺 schema 时给空 object 兜底）。"""
        session = self._session(server_id)
        res = await session.list_tools()
        return [
            ToolSpec(
                name=t.name,
                description=t.description or "",
                parameters=t.input_schema or {"type": "object", "properties": {}},
            )
            for t in res.tools
        ]

    async def register_into(self, server_id: str, registry: Any) -> int:
        """把某服务器的全部工具以 ``mcp__<server>__<tool>`` 桥接进注册表（幂等）。"""
        from .bridge import McpToolBridge

        definitions = await self.list_tools(server_id)
        count = 0
        for spec in definitions:
            bridge = McpToolBridge(self, server_id, spec)
            # 外部注入 registry 跨会话复用时跳过已注册桥接（避免重名报错噪音）
            if registry.get(bridge.name) is not None:
                continue
            registry.register(bridge)
            count += 1
        return count

    async def register_all_into(self, registry: Any) -> int:
        """注册当前全部已连接服务器的工具（返回桥接总数）。"""
        total = 0
        for server_id in list(self._connections):
            try:
                total += await self.register_into(server_id, registry)
            except Exception as exc:  # noqa: BLE001 — 单服务器故障不阻塞其余注册
                logger.warning("mcp server %s tool registration failed: %s", server_id, exc)
        return total

    async def call_tool(self, server_id: str, tool: str, args: dict[str, Any]) -> ToolResult:
        """执行 MCP 工具：60s 熔断、content→text、isError→fail、断线自动重连。"""
        timeout_s = self._call_timeout(server_id)
        try:
            session = self._session(server_id)
        except DeltaError:
            # 连接缺失：先尝试重连一次（断线自愈），失败按不可用回喂
            if not await self.reconnect(server_id):
                return _fail(
                    server_id, tool,
                    f"mcp server not connected: {server_id}", "mcp_not_connected",
                )
            session = self._session(server_id)
        try:
            res = await session.call_tool(tool, arguments=args, read_timeout_seconds=timeout_s)
        except Exception as exc:  # noqa: BLE001 — 连接断开 → 重连后重试一次
            if _CONN_CLOSED_RE.search(str(exc)) and await self.reconnect(server_id):
                try:
                    res = await self._session(server_id).call_tool(
                        tool, arguments=args, read_timeout_seconds=timeout_s
                    )
                except Exception as retry_exc:  # noqa: BLE001
                    return _fail(server_id, tool, str(retry_exc), _classify(retry_exc))
                return _to_result(server_id, tool, res)
            return _fail(server_id, tool, str(exc), _classify(exc))
        return _to_result(server_id, tool, res)

    # ── 内部 ─────────────────────────────────────────────────────────────

    def _session(self, server_id: str) -> ClientSession:
        conn = self._connections.get(server_id)
        if conn is None:
            raise DeltaError(f"mcp server not connected: {server_id}", code="mcp_not_connected")
        return conn.session

    def _call_timeout(self, server_id: str) -> float:
        cfg = self._configs.get(server_id)
        if cfg and cfg.timeout_ms:
            return cfg.timeout_ms / 1000
        return DEFAULT_CALL_TIMEOUT_S


def _classify(exc: Exception) -> str:
    if _TIMEOUT_RE.search(str(exc)) or isinstance(exc, asyncio.TimeoutError):
        return "mcp_timeout"
    return "mcp_error"


def _fail(server_id: str, tool: str, message: str, error: str) -> ToolResult:
    return ToolResult(
        call_id="",
        ok=False,
        output=f"mcp tool {server_id}/{tool} failed: {message}",
        error=error,
    )


def content_to_text(content: list[Any] | None) -> str:
    """MCP content 块 → 单段文本（对齐 TS contentToText）。"""
    if not content:
        return ""
    parts: list[str] = []
    for block in content:
        btype = getattr(block, "type", None)
        if btype == "text":
            parts.append(getattr(block, "text", "") or "")
        elif btype == "image":
            parts.append("[图片结果：已省略，当前为文本会话]")
        elif btype == "resource":
            parts.append(f"[resource] {getattr(block, 'uri', '')}")
        elif btype == "resource_link":
            uri = getattr(block, "uri", "")
            name = getattr(block, "name", "")
            parts.append(f"[link] {uri} {name}".strip())
        else:
            parts.append(str(block))
    return "\n".join(p for p in parts if p)


def _to_result(server_id: str, tool: str, res: Any) -> ToolResult:
    text = content_to_text(getattr(res, "content", None))
    if getattr(res, "is_error", False):
        # F-44 口径：服务端错误文本也是外部内容，原样回喂（包裹机制属 P1 untrusted 批次）
        return _fail(
            server_id,
            tool,
            text or f"mcp tool {tool} reported an error",
            "mcp_tool_error",
        )
    return ToolResult(call_id="", ok=True, output=text or "（空结果）")
