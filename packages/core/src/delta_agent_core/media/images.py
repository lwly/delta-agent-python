"""图片附件：魔数嗅探 / 尺寸解析 / token 计价 / 限额校验（T14，P1-21 F-25）。

约束（不做有损重编码，避免 Pillow 等原生依赖）：
- 格式 png/jpeg/gif/webp，以**魔数嗅探**判定（不信任扩展名，防伪造后缀）；
- 限额：单张 ≤4MB、单条消息 ≤5 张，超限拒绝并提示；
- token 计价「封顶面积/750」：长边 1568px 封顶后按比例缩放，tokens = ceil(w*h/750)；
  无尺寸（解析失败）按原始字节退化估算并封顶 1600。
"""

from __future__ import annotations

import base64
import binascii
import math
import struct
from pathlib import Path

from delta_agent_shared import DeltaError, ImageAttachment

#: 单张体积上限（字节）
MAX_IMAGE_BYTES = 4 * 1024 * 1024
#: 单条消息图片张数上限
MAX_IMAGES_PER_MESSAGE = 5
#: token 计价长边封顶（像素）
MAX_LONG_SIDE = 1568
#: 无尺寸时的字节退化估算封顶（token）
DEGRADED_TOKEN_CAP = 1600

#: 支持格式 → MIME 类型
MEDIA_TYPES: dict[str, str] = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


def sniff_format(data: bytes) -> str | None:
    """按魔数判定图片格式；未知返回 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def image_dimensions(fmt: str | None, data: bytes) -> tuple[int, int] | None:
    """解析像素尺寸；失败返回 None（计价走字节退化估算）。"""
    try:
        if fmt == "png":
            if len(data) < 24:
                return None
            w, h = struct.unpack(">II", data[16:24])
            return (int(w), int(h))
        if fmt == "gif":
            if len(data) < 10:
                return None
            w, h = struct.unpack("<HH", data[6:10])
            return (int(w), int(h))
        if fmt == "jpeg":
            return _jpeg_dimensions(data)
        if fmt == "webp":
            return _webp_dimensions(data)
    except (struct.error, ValueError):
        return None
    return None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """扫 SOF0/1/2 段标记解析 JPEG 尺寸。"""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:  # 填充字节，滑过
            i += 1
            continue
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return (int(w), int(h))
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > len(data):
            return None
        seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if seg_len < 2:
            return None
        i += 2 + seg_len
    return None


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """按 chunk 类型解析 WebP 尺寸（VP8 / VP8L / VP8X）。"""
    if len(data) < 20:
        return None
    chunk = data[12:16]
    if chunk == b"VP8 ":
        if len(data) < 30 or data[23:26] != b"\x9d\x01\x2a":
            return None
        w, h = struct.unpack("<HH", data[26:30])
        return (w & 0x3FFF, h & 0x3FFF)
    if chunk == b"VP8L":
        if len(data) < 25:
            return None
        bits = struct.unpack("<I", data[21:25])[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (w, h)
    if chunk == b"VP8X":
        if len(data) < 30:
            return None
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return (w, h)
    return None


def image_tokens(width: int | None, height: int | None) -> int | None:
    """「封顶面积/750」计价：长边 1568 封顶等比缩放；无/非法尺寸返回 None。"""
    if not width or not height or width <= 0 or height <= 0:
        return None
    scale = min(1.0, MAX_LONG_SIDE / max(width, height))
    w2 = max(1, round(width * scale))
    h2 = max(1, round(height * scale))
    return max(1, math.ceil(w2 * h2 / 750))


def degraded_image_tokens(size_bytes: int) -> int:
    """无尺寸时的字节退化估算（ceil(bytes/1024)，封顶 1600）。"""
    return min(DEGRADED_TOKEN_CAP, max(1, math.ceil(size_bytes / 1024)))


def estimate_image_tokens(att: ImageAttachment) -> int:
    """单张附件 token 估算（预算/压缩与 Provider estimate 共用口径）。"""
    priced = image_tokens(att.width, att.height)
    if priced is not None:
        return priced
    size_bytes = len(att.data_b64) * 3 // 4
    return degraded_image_tokens(size_bytes)


def load_image_attachment(path: str | Path) -> ImageAttachment:
    """从文件路径加载图片附件（嗅探 + 限额校验），非法即抛 DeltaError。"""
    p = Path(path)
    if not p.is_file():
        raise DeltaError(f"图片不存在或不是文件: {p}")
    data = p.read_bytes()
    if len(data) > MAX_IMAGE_BYTES:
        raise DeltaError(
            f"图片超过单张上限 {MAX_IMAGE_BYTES // (1024 * 1024)}MB: {p}"
            f"（{len(data) // 1024}KB）"
        )
    fmt = sniff_format(data)
    if fmt is None:
        raise DeltaError(f"无法识别的图片格式（魔数嗅探失败，疑似伪造后缀）: {p}")
    w, h = image_dimensions(fmt, data) or (None, None)
    return ImageAttachment(
        media_type=MEDIA_TYPES[fmt],
        data_b64=base64.b64encode(data).decode("ascii"),
        width=w,
        height=h,
    )


def validate_attachments(atts: list[ImageAttachment]) -> list[ImageAttachment]:
    """服务端二次校验：解码重嗅探 + 限额，返回重建后的附件列表。

    任何一项非法抛 DeltaError（不静默裁剪）；media_type 以嗅探结果为准。
    """
    if len(atts) > MAX_IMAGES_PER_MESSAGE:
        raise DeltaError(f"单条消息最多 {MAX_IMAGES_PER_MESSAGE} 张图片")
    out: list[ImageAttachment] = []
    for att in atts:
        try:
            data = base64.b64decode(att.data_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DeltaError("图片 base64 数据非法") from exc
        if len(data) > MAX_IMAGE_BYTES:
            raise DeltaError(
                f"图片超过单张上限 {MAX_IMAGE_BYTES // (1024 * 1024)}MB"
            )
        fmt = sniff_format(data)
        if fmt is None:
            raise DeltaError("图片魔数嗅探失败（mediaType 与内容不符或格式不支持）")
        w, h = image_dimensions(fmt, data) or (None, None)
        out.append(
            ImageAttachment(
                media_type=MEDIA_TYPES[fmt],
                data_b64=att.data_b64,
                width=w,
                height=h,
            )
        )
    return out


__all__ = [
    "DEGRADED_TOKEN_CAP",
    "MAX_IMAGES_PER_MESSAGE",
    "MAX_IMAGE_BYTES",
    "MAX_LONG_SIDE",
    "MEDIA_TYPES",
    "degraded_image_tokens",
    "estimate_image_tokens",
    "image_dimensions",
    "image_tokens",
    "load_image_attachment",
    "sniff_format",
    "validate_attachments",
]
