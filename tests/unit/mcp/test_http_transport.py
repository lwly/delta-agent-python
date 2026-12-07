"""HTTP transport 分支测试（T06 复审 🟡3）：header 解密注入 create_mcp_http_client
与跨机器密文 fail-closed（``mcp_header_decrypt``，不发起连接）。

SDK 内部 httpx 栈无法经 respx 拦截，故对 ``default_transport_factory`` 的
模块级符号（``_create_http_client`` / ``streamable_http_client``）打桩验证传参。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

import delta_agent_core.mcp.manager as manager_mod
from delta_agent_core.mcp.config import McpServerConfig
from delta_agent_core.mcp.manager import decrypt_mcp_headers, default_transport_factory
from delta_agent_core.providers.keystore import KeyStore
from delta_agent_shared import DeltaError


def _keystore(secret_path) -> KeyStore:
    return KeyStore(keyring_enabled=False, secret_path=secret_path)


def test_decrypt_roundtrip_and_plaintext_passthrough(isolated_home) -> None:
    # 与 decrypt_mcp_headers 内部的默认 KeyStore() 同一 master key 落点（隔离 HOME）
    ks = KeyStore(keyring_enabled=False)
    headers = {"Authorization": ks.encrypt("Bearer sk-x"), "X-Plain": "hello"}
    assert decrypt_mcp_headers(headers) == {
        "Authorization": "Bearer sk-x",
        "X-Plain": "hello",
    }


def test_decrypt_empty_headers(isolated_home) -> None:
    assert decrypt_mcp_headers({}) == {}


def test_decrypt_fail_closed_cross_machine(tmp_path, isolated_home) -> None:
    # 其他机器 master key 加密的密文 → 解密失败 → mcp_header_decrypt，fail-closed
    other = _keystore(tmp_path / "other-machine" / "secret.key")
    ciphertext = other.encrypt("Bearer sk-remote")
    with pytest.raises(DeltaError) as exc_info:
        decrypt_mcp_headers({"Authorization": ciphertext})
    assert exc_info.value.code == "mcp_header_decrypt"


async def test_factory_http_decrypts_headers_into_http_client(isolated_home, monkeypatch) -> None:
    ks = KeyStore(keyring_enabled=False)
    cfg = McpServerConfig(
        url="http://mcp.test/mcp",
        headers={"Authorization": ks.encrypt("Bearer sk-x")},
    )

    created: dict[str, object] = {}
    entered: dict[str, object] = {}

    class FakeHttpClient:
        pass

    def fake_create_client(*, headers=None, **kwargs) -> FakeHttpClient:
        created["headers"] = headers
        created["kwargs"] = kwargs
        return FakeHttpClient()

    @asynccontextmanager
    async def fake_http_client(url, **kwargs):
        entered["url"] = url
        entered["kwargs"] = kwargs
        yield (object(), object())

    monkeypatch.setattr(manager_mod, "_create_http_client", fake_create_client)
    monkeypatch.setattr(manager_mod, "streamable_http_client", fake_http_client)

    async with default_transport_factory(cfg) as streams:
        assert len(streams) == 2

    assert created["headers"] == {"Authorization": "Bearer sk-x"}
    assert entered["url"] == "http://mcp.test/mcp"
    assert isinstance(entered["kwargs"]["http_client"], FakeHttpClient)


async def test_factory_http_without_headers_skips_http_client(isolated_home, monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_client(**kwargs) -> object:
        calls.append(kwargs)
        return object()

    @asynccontextmanager
    async def fake_http_client(url, **kwargs):
        yield (object(), object())

    monkeypatch.setattr(manager_mod, "_create_http_client", fake_create_client)
    monkeypatch.setattr(manager_mod, "streamable_http_client", fake_http_client)

    cfg = McpServerConfig(url="http://mcp.test/mcp")
    async with default_transport_factory(cfg):
        pass

    assert calls == []  # 无 header 时不构造自定义 http_client
