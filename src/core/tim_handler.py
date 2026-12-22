"""
PlayStation 1 TIM (Texture Image) file reader/writer.

TIM is the native texture format used by PlayStation 1 games.

File structure:
  [4-byte magic 0x00000010]
  [4-byte flags: bits 0-2 = pixel mode, bit 3 = has CLUT]
  [optional CLUT block]
  [image data block]

Pixel modes:
  0 = 4-bit indexed  (CLUT required)
  1 = 8-bit indexed  (CLUT required)
  2 = 16-bit direct  (ABGR1555)
  3 = 24-bit direct  (BGR888, no alpha)
  4 = Mixed (unsupported)
"""
from __future__ import annotations

import logging
import struct

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

_TIM_MAGIC = 0x00000010
_TIM_VERSION = 0x00000000

# Pixel mode constants
_PMODE_4BIT  = 0
_PMODE_8BIT  = 1
_PMODE_16BIT = 2
_PMODE_24BIT = 3


class TimError(Exception):
    """Raised when a TIM file cannot be parsed."""


def _tim_word_to_rgba(word: int) -> tuple[int, int, int, int]:
    """Convert one 16-bit TIM colour word to RGBA."""
    r = (word & 0x001F) * 8
    g = ((word >> 5) & 0x1F) * 8
    b = ((word >> 10) & 0x1F) * 8
    stp = (word >> 15) & 1
    if (word & 0x7FFF) == 0:
        a = 255 if stp else 0
    elif stp:
        a = 128
    else:
        a = 255
    return r, g, b, a


def load_tim(path: str, *, palette_index: int | None = None) -> Image.Image:
    """
    Load a PlayStation 1 TIM texture file.

    :param path: Path to the .tim file.
    :param palette_index: Select a full indexed palette in row-major order,
                          or None to retain the default decoding behavior.
    :returns:    PIL Image in RGBA mode.
    :raises:     TimError on parse failure.
    """
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 8:
        raise TimError(f"File too small to be a TIM: {path}")

    magic   = int.from_bytes(data[0:4], "little")
    flags   = int.from_bytes(data[4:8], "little")

    if magic != _TIM_MAGIC:
        raise TimError(
            f"Not a valid TIM file (magic=0x{magic:08X}, expected 0x{_TIM_MAGIC:08X})"
        )

    pmode   = flags & 0x07
    has_clut = bool(flags & 0x08)
    if flags & ~0x0F:
        raise TimError("TIM file contains unsupported flag bits")
    if pmode in (_PMODE_4BIT, _PMODE_8BIT) and not has_clut:
        raise TimError("Indexed TIM image is missing its CLUT")
    if palette_index is not None:
        if type(palette_index) is not int or palette_index < 0:
            raise TimError("TIM palette index must be a non-negative integer")
        if pmode not in (_PMODE_4BIT, _PMODE_8BIT):
            raise TimError("TIM palette selection requires an indexed image")

    pos = 8
    clut_colors: list[tuple[int, int, int, int]] = []

    # ── CLUT block ──────────────────────────────────────────────────────
    if has_clut:
        if pos + 12 > len(data):
            raise TimError("TIM file truncated in CLUT header")
        clut_start = pos
        clut_block_size = int.from_bytes(data[pos:pos + 4], "little")
        clut_w = int.from_bytes(data[pos + 8:pos + 10], "little")
        clut_h = int.from_bytes(data[pos + 10:pos + 12], "little")
        if clut_block_size < 12:
            raise TimError("Invalid TIM CLUT block size")

        n_entries = clut_w * clut_h
        expected_clut_size = 12 + n_entries * 2
        if clut_block_size != expected_clut_size:
            raise TimError("TIM CLUT block size does not match its dimensions")
        clut_end = clut_start + clut_block_size
        if clut_end > len(data):
            raise TimError("TIM file truncated in CLUT data")

        if n_entries == 0:
            raise TimError("TIM CLUT has no colors")
        if pmode == _PMODE_4BIT and n_entries < 16:
            raise TimError("4-bit TIM CLUT must contain at least 16 colors")
        if pmode == _PMODE_8BIT and n_entries < 256:
            raise TimError("8-bit TIM CLUT must contain at least 256 colors")

        pos += 12

        for i in range(n_entries):
            word = int.from_bytes(data[pos + i * 2:pos + i * 2 + 2], "little")
            clut_colors.append(_tim_word_to_rgba(word))

        if palette_index is not None:
            palette_size = 16 if pmode == _PMODE_4BIT else 256
            if clut_w % palette_size:
                raise TimError("TIM CLUT width must contain whole palettes")
            palettes_per_row = clut_w // palette_size
            if palette_index >= palettes_per_row * clut_h:
                raise TimError("TIM palette index out of range")
            row, column = divmod(palette_index, palettes_per_row)
            start = row * clut_w + column * palette_size
            clut_colors = clut_colors[start:start + palette_size]

        pos = clut_end

    # ── Image data block ────────────────────────────────────────────────
    if pos + 12 > len(data):
        raise TimError("TIM file truncated in image data header")

    img_block_size = int.from_bytes(data[pos:pos + 4], "little")
    # Width is in 16-bit words; actual pixel count depends on pixel mode.
    img_w_words = int.from_bytes(data[pos + 8:pos + 10], "little")
    img_h = int.from_bytes(data[pos + 10:pos + 12], "little")
    if img_block_size < 12:
        raise TimError("Invalid TIM image block size")
    if img_w_words == 0 or img_h == 0:
        raise TimError("TIM image dimensions must be nonzero")

    if pmode == _PMODE_4BIT:
        img_w = img_w_words * 4
    elif pmode == _PMODE_8BIT:
        img_w = img_w_words * 2
    elif pmode == _PMODE_16BIT:
        img_w = img_w_words
    elif pmode == _PMODE_24BIT:
        img_w = (img_w_words * 2) // 3
        if img_w == 0 or img_w_words != (img_w * 3 + 1) // 2:
            raise TimError("Invalid 24-bit TIM row width")
    else:
        raise TimError(f"Unsupported TIM pixel mode: {pmode}")

    pixel_data_size = img_w_words * 2 * img_h
    if img_block_size != 12 + pixel_data_size:
        raise TimError("TIM image block size does not match its dimensions")
    pos += 12

    if pos + pixel_data_size > len(data):
        raise TimError("TIM file truncated in image pixel data")
    pixel_bytes = data[pos:pos + pixel_data_size]

    # ── Decode pixel data ───────────────────────────────────────────────
    if pmode == _PMODE_4BIT:
        return _decode_4bit_clut(pixel_bytes, img_w, img_h, clut_colors)

    if pmode == _PMODE_8BIT:
        return _decode_8bit_clut(pixel_bytes, img_w, img_h, clut_colors)

    if pmode == _PMODE_16BIT:
        return _decode_16bit(pixel_bytes, img_w, img_h)

    if pmode == _PMODE_24BIT:
        return _decode_24bit(pixel_bytes, img_w, img_h, img_w_words * 2)


def _decode_4bit_clut(
    data: bytes, width: int, height: int,
    clut: list[tuple[int, int, int, int]],
) -> Image.Image:
    """Decode 4-bit indexed TIM pixel data using a CLUT."""
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    byte_idx = 0
    for y in range(height):
        for x in range(0, width, 2):
            if byte_idx >= len(data):
                break
            b = data[byte_idx]
            byte_idx += 1
            lo = b & 0x0F
            hi = (b >> 4) & 0x0F
            if x < width:
                c = clut[lo] if lo < len(clut) else (0, 0, 0, 255)
                rgba[y, x] = c
            if x + 1 < width:
                c = clut[hi] if hi < len(clut) else (0, 0, 0, 255)
                rgba[y, x + 1] = c
    return Image.fromarray(rgba, "RGBA")


def _decode_8bit_clut(
    data: bytes, width: int, height: int,
    clut: list[tuple[int, int, int, int]],
) -> Image.Image:
    """Decode 8-bit indexed TIM pixel data using a CLUT."""
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    byte_idx = 0
    for y in range(height):
        for x in range(width):
            if byte_idx >= len(data):
                break
            idx = data[byte_idx]
            byte_idx += 1
            c = clut[idx] if idx < len(clut) else (0, 0, 0, 255)
            rgba[y, x] = c
    return Image.fromarray(rgba, "RGBA")


def _decode_16bit(data: bytes, width: int, height: int) -> Image.Image:
    """Decode 16-bit ABGR1555 TIM pixel data."""
    arr = np.frombuffer(data, dtype="<u2").reshape(height, width)
    r = ((arr & 0x001F) * 8).astype(np.uint8)
    g = (((arr >> 5) & 0x1F) * 8).astype(np.uint8)
    b = (((arr >> 10) & 0x1F) * 8).astype(np.uint8)
    color = arr & 0x7FFF
    stp = ((arr >> 15) & 1).astype(bool)
    a = np.where(
        color == 0,
        np.where(stp, np.uint8(255), np.uint8(0)),
        np.where(stp, np.uint8(128), np.uint8(255)),
    ).astype(np.uint8)
    return Image.fromarray(np.stack([r, g, b, a], axis=-1), "RGBA")


def _decode_24bit(
    data: bytes, width: int, height: int, row_stride: int,
) -> Image.Image:
    """Decode 24-bit BGR TIM pixel data."""
    rows = np.frombuffer(data, dtype=np.uint8).reshape(height, row_stride)
    pixels = rows[:, :width * 3].reshape(height, width, 3)
    # BGR → RGB + full alpha
    rgba = np.stack([pixels[:, :, 2], pixels[:, :, 1], pixels[:, :, 0],
                     np.full((height, width), 255, dtype=np.uint8)], axis=-1)
    return Image.fromarray(rgba, "RGBA")


def save_tim(img: Image.Image, path: str) -> None:
    """Save an image as a 16-bit direct-colour TIM file."""
    rgba = img.convert("RGBA") if img.mode != "RGBA" else img
    try:
        arr = np.asarray(rgba, dtype=np.uint8)
        r5 = ((arr[:, :, 0].astype(np.uint16) * 31 + 127) // 255) & 0x1F
        g5 = ((arr[:, :, 1].astype(np.uint16) * 31 + 127) // 255) & 0x1F
        b5 = ((arr[:, :, 2].astype(np.uint16) * 31 + 127) // 255) & 0x1F
        a8 = arr[:, :, 3]
        words = r5 | (g5 << 5) | (b5 << 10)
        non_transparent = a8 > 0
        semi_transparent = (a8 > 0) & (a8 < 255)
        zero_color = words == 0
        words = np.where(non_transparent & zero_color, words | 0x8000, words)
        words = np.where(semi_transparent & ~zero_color, words | 0x8000, words)
        words = np.where(non_transparent, words, 0).astype("<u2", copy=False)

        height, width = arr.shape[:2]
        pixel_data = words.tobytes()
        img_block_size = 12 + len(pixel_data)
        header = struct.pack("<II", _TIM_MAGIC, _PMODE_16BIT)
        image_header = struct.pack("<IHHHH", img_block_size, 0, 0, width, height)

        with open(path, "wb") as f:
            f.write(header)
            f.write(image_header)
            f.write(pixel_data)
    finally:
        if rgba is not img:
            rgba.close()
