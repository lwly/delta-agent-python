"""web_fetch：HTTP(S) 抓取网页文本（SSRF 防护，danger: safe）。

对齐 TS web.ts 的 SSRF 防护：协议白名单 http/https、逐跳复验（redirect
manual、最多 5 跳）、主机必须解析为全部公网地址（loopback/私网/链路本地/
ULA/CGNAT/IMDS/NAT64/IPv4-mapped 全拒绝；解析失败 fail-closed）。
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from delta_agent_shared.errors import DeltaError
from delta_agent_shared.types import ToolResult

from ..base import AgentTool, ToolContext, fail, ok

MAX_REDIRECTS = 5
DEFAULT_TIMEOUT_S = 30.0
MAX_BODY_BYTES = 1_000_000
MAX_BODY_CHARS = 15_000
ERROR_BODY_CHARS = 500

_V6_FORBIDDEN = [
    ipaddress.ip_network(n)
    for n in ("::/128", "::1/128", "fe80::/10", "fc00::/7", "::ffff:0:0/96", "64:ff9b::/96")
]


def request_timeout_s() -> float:
    raw = os.environ.get("DELTA_WEB_FETCH_TIMEOUT_MS")
    if raw:
        try:
            n = int(raw)
        except ValueError:
            n = 0
        if n > 0:
            return n / 1000
    return DEFAULT_TIMEOUT_S


def _forbidden_v4(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return True
    try:
        octets = [int(p) for p in parts]
    except ValueError:
        return True
    if any(not 0 <= o <= 255 for o in octets):
        return True
    a, b = octets[0], octets[1]
    if a == 0:
        return True  # 0.0.0.0/8 未指定 + this-network
    if a == 10:
        return True  # 10/8 私网
    if a == 127:
        return True  # 127/8 loopback
    if a == 169 and b == 254:
        return True  # 169.254/16 link-local（含 IMDS）
    if a == 172 and 16 <= b <= 31:
        return True  # 172.16/12 私网
    if a == 192 and b == 168:
        return True  # 192.168/16 私网
    if a == 100 and 64 <= b <= 127:
        return True  # 100.64/10 CGNAT（运营商城域网）
    return False


def _normalize_ipv4_mapped(address: str) -> str:
    m = re.match(r"^::ffff:(.+)$", address, re.IGNORECASE)
    if not m:
        return address
    tail = m.group(1)
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", tail):
        return tail
    hex_m = re.fullmatch(r"([0-9a-fA-F]{1,4}):([0-9a-fA-F]{1,4})", tail)
    if hex_m:
        hi = int(hex_m.group(1), 16)
        lo = int(hex_m.group(2), 16)
        return f"{(hi >> 8) & 255}.{hi & 255}.{(lo >> 8) & 255}.{lo & 255}"
    return address


def is_private_or_forbidden_ip(address: str) -> bool:
    """禁用地址判定；非 IP 字面量一律视为禁用（fail-closed）。"""
    ip = _normalize_ipv4_mapped(address)
    try:
        obj = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if isinstance(obj, ipaddress.IPv4Address):
        return _forbidden_v4(ip)
    return any(obj in net for net in _V6_FORBIDDEN)


async def assert_public_url(raw_url: str) -> str:
    """出站 URL 校验：http/https 协议 + 主机解析为全部公网地址；违规抛 DeltaError。

    已知限制（与 TS 同款，设计文档 §8 N11）：仅「校验时」解析，真实请求由
    httpx 二次解析，存在 DNS rebinding TOCTOU 窗口；pinned-IP connect 后续收口。
    """
    try:
        split = urlsplit(raw_url)
    except ValueError as e:
        raise DeltaError(f"invalid url: {raw_url}") from e
    if not raw_url or split.scheme not in ("http", "https"):
        raise DeltaError(f"unsupported protocol: {split.scheme or '(none)'}")
    host = split.hostname or ""
    if not host:
        raise DeltaError(f"invalid url: {raw_url}")
    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False
    if is_literal:
        if is_private_or_forbidden_ip(host):
            raise DeltaError(f"forbidden address (SSRF blocked): {host}")
        return raw_url
    try:
        infos = await asyncio.wait_for(
            asyncio.to_thread(socket.getaddrinfo, host, None), timeout=request_timeout_s()
        )
    except BaseException as e:  # noqa: BLE001 — 超时/解析失败统一 fail-closed
        raise DeltaError(f"dns lookup failed (fail-closed): {host} ({e})") from e
    addrs = sorted({str(info[4][0]) for info in infos})
    if not addrs:
        raise DeltaError(f"dns lookup returned no addresses (fail-closed): {host}")
    for addr in addrs:
        if is_private_or_forbidden_ip(addr):
            raise DeltaError(f"host resolves to forbidden address (SSRF blocked): {host} → {addr}")
    return raw_url


_CLOSING_TAG_RE = re.compile(r"</(p|div|h[1-6]|li|tr|br|pre)>", re.IGNORECASE)


def html_to_text(html: str) -> str:
    """极小 HTML → 文本转换（M1 范围；markdown 转换属后续里程碑）。"""
    s = re.sub(r"<script[\s\S]*?</script>", "", html, flags=re.IGNORECASE)
    s = re.sub(r"<style[\s\S]*?</style>", "", s, flags=re.IGNORECASE)
    s = re.sub(r"<!--[\s\S]*?-->", "", s)
    s = _CLOSING_TAG_RE.sub("\n", s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    for entity, char in (
        ("&nbsp;", " "),
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", '"'),
        ("&#39;", "'"),
    ):
        s = s.replace(entity, char)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


class WebFetchTool(AgentTool):
    name = "web_fetch"
    description = "通过 HTTP(S) 抓取网页并返回其文本内容。"
    schema = {
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
    }
    danger = "safe"

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        url = str(args.get("url", ""))
        try:
            current = await assert_public_url(url)
        except DeltaError as e:
            return fail(str(e))
        try:
            async with httpx.AsyncClient(
                follow_redirects=False,
                headers={"user-agent": "delta-agent-py/0.1"},
                timeout=httpx.Timeout(request_timeout_s()),
            ) as client:
                hops = 0
                while True:
                    if ctx.abort.is_set():
                        return fail("抓取已被中止（abort 信号）", "aborted")
                    response = await client.send(client.build_request("GET", current), stream=True)
                    if 300 <= response.status_code < 400:
                        location = response.headers.get("location")
                        await response.aclose()
                        if not location:
                            return fail(f"http {response.status_code}: redirect without location")
                        hops += 1
                        if hops > MAX_REDIRECTS:
                            return fail(f"too many redirects (> {MAX_REDIRECTS})")
                        try:
                            current = await assert_public_url(urljoin(current, location))
                        except DeltaError as e:
                            return fail(f"redirect blocked: {e}")
                        continue
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    try:
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            chunks.append(chunk)
                            if total >= MAX_BODY_BYTES:
                                truncated = True
                                break
                            # 正文下载中途也响应 abort（下一跳检查不够及时）
                            if ctx.abort.is_set():
                                return fail("抓取已被中止（abort 信号）", "aborted")
                    finally:
                        await response.aclose()
                    text = b"".join(chunks).decode("utf-8", "replace")
                    if truncated:
                        text += f"\n...[body too large, truncated at {MAX_BODY_BYTES} bytes]"
                    if not 200 <= response.status_code < 300:
                        return fail(f"http {response.status_code}: {text[:ERROR_BODY_CHARS]}")
                    content_type = response.headers.get("content-type", "")
                    body = html_to_text(text) if "html" in content_type else text
                    if len(body) > MAX_BODY_CHARS:
                        body = body[:MAX_BODY_CHARS] + "\n...[truncated]"
                    return ok(f"[{response.status_code} {content_type}]\n{body}")
        except DeltaError as e:
            return fail(str(e))
        except Exception as e:  # noqa: BLE001 — 网络/协议异常统一回喂
            return fail(str(e))
