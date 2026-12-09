"""media/images 单测（T14 P1-21：嗅探/尺寸解析/计价/校验/双 Provider 映射/估算）。

口径对齐交接文档 T14 验收 3 的「图片 18 例」。
"""

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path

import pytest

from delta_agent_core.context.token_est import TokenEstimator
from delta_agent_core.llm.providers.anthropic import convert_messages as anthropic_convert
from delta_agent_core.llm.providers.openai_compat import convert_messages as openai_convert
from delta_agent_core.media.images import (
    DEGRADED_TOKEN_CAP,
    MAX_IMAGES_PER_MESSAGE,
    degraded_image_tokens,
    estimate_image_tokens,
    image_dimensions,
    image_tokens,
    load_image_attachment,
    sniff_format,
    validate_attachments,
)
from delta_agent_shared import DeltaError, ImageAttachment, Message


def _png(w: int, h: int) -> bytes:
    """最小合法 PNG：magic + IHDR（尺寸可指定）。"""
    ihdr = struct.pack(">II", w, h) + b"\x08\x00\x00\x00"
    chunk = b"IHDR" + ihdr
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + chunk + struct.pack(
        ">I", zlib.crc32(chunk)
    )


def _gif(w: int, h: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00\x00"


def _jpeg(w: int, h: int) -> bytes:
    # SOF0 段：marker + len(11) + precision(8) + h + w + channels(3)
    sof = b"\xff\xc0" + struct.pack(">H", 11) + b"\x08" + struct.pack(">HH", h, w) + b"\x03"
    return b"\xff\xd8\xff" + sof + b"\xff\xd9"


def _webp_vpl(w: int, h: int) -> bytes:
    bits = struct.pack("<I", ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14))
    payload = b"\x2f" + bits
    body = b"VP8L" + struct.pack("<I", len(payload)) + payload
    riff_size = 4 + len(body)
    return b"RIFF" + struct.pack("<I", riff_size) + b"WEBP" + body


# ── 嗅探 ──────────────────────────────────────────────────────────────────

def test_sniff_png() -> None:
    assert sniff_format(_png(10, 10)) == "png"


def test_sniff_jpeg() -> None:
    assert sniff_format(_jpeg(10, 10)) == "jpeg"


def test_sniff_gif() -> None:
    assert sniff_format(_gif(10, 10)) == "gif"


def test_sniff_webp() -> None:
    assert sniff_format(_webp_vpl(10, 10)) == "webp"


def test_sniff_unknown_returns_none() -> None:
    assert sniff_format(b"plain text not an image at all") is None


# ── 尺寸解析 ──────────────────────────────────────────────────────────────

def test_dimensions_png() -> None:
    assert image_dimensions("png", _png(1920, 1080)) == (1920, 1080)


def test_dimensions_gif() -> None:
    assert image_dimensions("gif", _gif(320, 240)) == (320, 240)


def test_dimensions_jpeg() -> None:
    assert image_dimensions("jpeg", _jpeg(800, 600)) == (800, 600)


def test_dimensions_webp() -> None:
    assert image_dimensions("webp", _webp_vpl(640, 480)) == (640, 480)


def test_dimensions_unknown_format_none() -> None:
    assert image_dimensions(None, b"xx") is None


# ── 计价 ──────────────────────────────────────────────────────────────────

def test_tokens_small_area() -> None:
    assert image_tokens(100, 100) == 14  # ceil(10000/750)


def test_tokens_long_side_capped() -> None:
    # 3000x2000 → 长边封顶 1568 等比缩放 → 1568x1045 → ceil(1638560/750)=2185
    assert image_tokens(3000, 2000) == 2185


def test_tokens_already_within_cap() -> None:
    assert image_tokens(800, 600) == 640  # ceil(480000/750)


def test_tokens_invalid_dims_none() -> None:
    assert image_tokens(0, 100) is None


def test_degraded_tokens_cap() -> None:
    assert degraded_image_tokens(2 * 1024 * 1024) == DEGRADED_TOKEN_CAP == 1600
    assert degraded_image_tokens(2048) == 2


def test_estimate_image_tokens_uses_dims() -> None:
    att = ImageAttachment(media_type="image/png", data_b64="AAAA", width=800, height=600)
    assert estimate_image_tokens(att) == 640


def test_estimate_image_tokens_degrades_on_missing_dims() -> None:
    att = ImageAttachment(media_type="image/png", data_b64="A" * 2048)
    assert estimate_image_tokens(att) == 2


# ── 加载与校验 ────────────────────────────────────────────────────────────

def test_load_attachment_ok(tmp_path: Path) -> None:
    p = tmp_path / "a.png"
    p.write_bytes(_png(100, 50))
    att = load_image_attachment(p)
    assert att.media_type == "image/png"
    assert (att.width, att.height) == (100, 50)
    assert base64.b64decode(att.data_b64) == _png(100, 50)


def test_load_rejects_forged_suffix(tmp_path: Path) -> None:
    p = tmp_path / "fake.jpg"
    p.write_bytes(b"this is not an image")
    with pytest.raises(DeltaError, match="魔数嗅探失败"):
        load_image_attachment(p)


def test_load_rejects_oversize(tmp_path: Path) -> None:
    p = tmp_path / "big.png"
    p.write_bytes(_png(1, 1) + b"\x00" * (4 * 1024 * 1024 + 1))
    with pytest.raises(DeltaError, match="单张上限"):
        load_image_attachment(p)


def test_load_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(DeltaError, match="不存在"):
        load_image_attachment(tmp_path / "nope.png")


def test_validate_count_limit() -> None:
    one = ImageAttachment(media_type="image/png", data_b64=base64.b64encode(_png(1, 1)).decode())
    atts = [one] * (
        MAX_IMAGES_PER_MESSAGE + 1
    )
    with pytest.raises(DeltaError, match="最多 5 张"):
        validate_attachments(atts)


def test_validate_rebuilds_and_corrects(tmp_path: Path) -> None:
    data = _gif(64, 32)
    att = ImageAttachment(media_type="image/png", data_b64=base64.b64encode(data).decode())
    out = validate_attachments([att])
    assert out[0].media_type == "image/gif"  # 以魔数为准
    assert (out[0].width, out[0].height) == (64, 32)


def test_validate_rejects_bad_base64() -> None:
    att = ImageAttachment(media_type="image/png", data_b64="not!!base64@@")
    with pytest.raises(DeltaError, match="base64"):
        validate_attachments([att])


def test_validate_rejects_sniff_failure() -> None:
    att = ImageAttachment(
        media_type="image/png", data_b64=base64.b64encode(b"not an image").decode()
    )
    with pytest.raises(DeltaError, match="嗅探失败"):
        validate_attachments([att])


# ── Provider 透传映射 ─────────────────────────────────────────────────────

def _img(w: int = 800, h: int = 600) -> ImageAttachment:
    return ImageAttachment(
        media_type="image/png", data_b64=base64.b64encode(_png(w, h)).decode(), width=w, height=h
    )


def test_anthropic_content_block_mapping() -> None:
    msgs = [Message(role="user", content="看这张图", images=[_img()])]
    out = anthropic_convert(msgs)
    blocks = out[0]["content"]
    assert blocks[0]["type"] == "image"
    assert blocks[0]["source"]["type"] == "base64"
    assert blocks[0]["source"]["media_type"] == "image/png"
    assert blocks[0]["source"]["data"] == _img().data_b64
    assert blocks[1] == {"type": "text", "text": "看这张图"}


def test_anthropic_text_only_user_stays_string() -> None:
    out = anthropic_convert([Message(role="user", content="hello")])
    assert out[0]["content"] == "hello"


def test_openai_content_part_mapping() -> None:
    msgs = [Message(role="user", content="看这张图", images=[_img()])]
    out = openai_convert(msgs)
    parts = out[0]["content"]
    assert parts[0] == {"type": "text", "text": "看这张图"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_openai_text_only_user_stays_string() -> None:
    out = openai_convert([Message(role="user", content="hello")])
    assert out[0]["content"] == "hello"


# ── token 估算 / content_json 往返 ─────────────────────────────────────────

def test_estimate_tokens_includes_images() -> None:
    plain = Message(role="user", content="hello")
    with_img = Message(role="user", content="hello", images=[_img()])
    est = TokenEstimator()
    assert est.estimate_messages([with_img]) > est.estimate_messages([plain])


def test_message_images_roundtrip_via_content_json(tmp_path: Path) -> None:
    import asyncio

    async def _roundtrip() -> Message:
        from delta_agent_core.session.store import SessionStore

        store = await SessionStore.create(tmp_path / "t.db")
        try:
            project = await store.create_project("p", str(tmp_path))
            session = await store.create_session(project.id)
            await store.append_message(
                session.id, Message(role="user", content="图", images=[_img()])
            )
            return (await store.list_messages(session.id))[0]
        finally:
            await store.close()

    loaded = asyncio.run(_roundtrip())
    assert loaded.images is not None
    assert loaded.images[0].media_type == "image/png"
    assert (loaded.images[0].width, loaded.images[0].height) == (800, 600)
