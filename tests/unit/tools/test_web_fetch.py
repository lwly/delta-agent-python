"""web_fetch 测试：SSRF 防护 / 重定向复验 / HTML 转文本（respx mock，字面量 IP，无真实 DNS）。"""

from __future__ import annotations

import json

import pytest
import respx

from delta_agent_core.tools.base import ToolContext, ToolResult
from delta_agent_core.tools.builtin.web_fetch import (
    html_to_text,
    is_private_or_forbidden_ip,
)
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.types import ToolCall


@pytest.fixture
def registry() -> ToolRegistry:
    r = ToolRegistry()
    r.register_builtins()
    return r


async def fetch(registry: ToolRegistry, url: str, ctx: ToolContext) -> ToolResult:
    [result] = await registry.execute_all(
        [ToolCall(id="c", name="web_fetch", arguments=json.dumps({"url": url}))], ctx
    )
    return result


class TestIpGuards:
    @pytest.mark.parametrize(
        "addr",
        ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.9", "169.254.169.254",
         "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
         "::ffff:7f00:1", "64:ff9b::7f00:1", "not-an-ip"],
    )
    def test_forbidden_addresses(self, addr: str) -> None:
        assert is_private_or_forbidden_ip(addr)

    @pytest.mark.parametrize("addr", ["8.8.8.8", "1.1.1.1", "2606:4700::1111"])
    def test_public_addresses_allowed(self, addr: str) -> None:
        assert not is_private_or_forbidden_ip(addr)


class TestSsrfBlocks:
    async def test_loopback_blocked(self, ctx: ToolContext, registry: ToolRegistry) -> None:
        result = await fetch(registry, "http://127.0.0.1:8080/admin", ctx)
        assert not result.ok
        assert "SSRF blocked" in result.output

    async def test_imds_blocked(self, ctx: ToolContext, registry: ToolRegistry) -> None:
        result = await fetch(registry, "http://169.254.169.254/latest/meta-data", ctx)
        assert not result.ok
        assert "SSRF blocked" in result.output

    async def test_private_subnet_blocked(self, ctx: ToolContext, registry: ToolRegistry) -> None:
        result = await fetch(registry, "http://10.1.2.3/internal", ctx)
        assert not result.ok

    async def test_non_http_scheme_blocked(self, ctx: ToolContext, registry: ToolRegistry) -> None:
        result = await fetch(registry, "file:///etc/passwd", ctx)
        assert not result.ok
        assert "unsupported protocol" in result.output

    async def test_invalid_url_blocked(self, ctx: ToolContext, registry: ToolRegistry) -> None:
        result = await fetch(registry, "not a url", ctx)
        assert not result.ok


@respx.mock
async def test_fetch_success_html(
    ctx: ToolContext, registry: ToolRegistry
) -> None:
    respx.get("http://93.184.216.34/").respond(
        200,
        headers={"content-type": "text/html"},
        text="<html><body><p>hello &amp; world</p><script>evil()</script></body></html>",
    )
    result = await fetch(registry, "http://93.184.216.34/", ctx)
    assert result.ok
    assert "[200 text/html]" in result.output
    assert "hello & world" in result.output
    assert "evil()" not in result.output


@respx.mock
async def test_fetch_plain_text(ctx: ToolContext, registry: ToolRegistry) -> None:
    respx.get("http://93.184.216.34/data.txt").respond(
        200, headers={"content-type": "text/plain"}, text="raw body"
    )
    result = await fetch(registry, "http://93.184.216.34/data.txt", ctx)
    assert result.ok
    assert "raw body" in result.output


@respx.mock
async def test_fetch_http_error_includes_page_snippet(
    ctx: ToolContext, registry: ToolRegistry
) -> None:
    respx.get("http://93.184.216.34/missing").respond(404, text="page not found here")
    result = await fetch(registry, "http://93.184.216.34/missing", ctx)
    assert not result.ok
    assert "http 404" in result.output
    assert "page not found here" in result.output


@respx.mock
async def test_redirect_to_private_blocked(ctx: ToolContext, registry: ToolRegistry) -> None:
    respx.get("http://93.184.216.34/redir").respond(
        302, headers={"location": "http://10.0.0.1/secret"}
    )
    result = await fetch(registry, "http://93.184.216.34/redir", ctx)
    assert not result.ok
    assert "redirect blocked" in result.output


@respx.mock
async def test_redirect_chain_too_long(ctx: ToolContext, registry: ToolRegistry) -> None:
    respx.get(host="93.184.216.34", path__regex=r"/loop\d*").respond(
        302, headers={"location": "http://93.184.216.34/loopX"}
    )
    result = await fetch(registry, "http://93.184.216.34/loop1", ctx)
    assert not result.ok
    assert "too many redirects" in result.output


@respx.mock
async def test_body_too_large_truncated(ctx: ToolContext, registry: ToolRegistry) -> None:
    respx.get("http://93.184.216.34/huge").respond(
        200, headers={"content-type": "text/plain"}, text="y" * 2_000_000
    )
    result = await fetch(registry, "http://93.184.216.34/huge", ctx)
    assert result.ok
    # 超大响应体先按字节上限停读，正文再按 15k 字符截断（对齐 TS 两级截断口径）
    assert "...[truncated]" in result.output
    assert len(result.output) < 20_000


def test_html_to_text_entities_and_breaks() -> None:
    html = "<p>a<br>b</p><div>c</div><!-- hidden --><b>bold</b>&lt;x&gt;"
    text = html_to_text(html)
    assert "a\nb" in text
    assert "\nc" in text
    assert "bold" in text
    assert "<x>" in text
    assert "hidden" not in text
