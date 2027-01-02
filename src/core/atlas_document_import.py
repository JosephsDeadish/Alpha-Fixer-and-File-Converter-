"""Strict, bounded-memory PNG import into disk-backed RGBA documents.

Only non-interlaced, 8-bit L, LA, RGB and RGBA PNGs are supported. Colour
profiles and other ancillary metadata are not applied or retained: samples
are imported verbatim. Unsupported formats are rejected rather than silently
using Pillow's full-image decoder.
"""
from __future__ import annotations

from contextlib import nullcontext
import os
import struct
import zlib

import numpy as np
from PIL import Image

from .atlas_document import DEFAULT_CACHE_BYTES, MAX_DIMENSION, TileDocument
from .atlas_processing import check_cancelled

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BLOCK = 65536
_MAX_METADATA = 16 * 1024 * 1024
_MAX_CHUNKS = 65536


def _read(stream, count):
    data = bytearray()
    while len(data) < count:
        part = stream.read(count - len(data))
        if not part:
            raise ValueError("Truncated PNG")
        data.extend(part)
    return bytes(data)


def _unfilter(data, previous, bpp):
    kind, row = data[0], bytearray(data[1:])
    if kind == 1:
        pixels = np.frombuffer(row, dtype=np.uint8)
        for channel in range(bpp):
            pixels[channel::bpp] = np.cumsum(pixels[channel::bpp], dtype=np.uint8)
    elif kind == 2:
        pixels = np.frombuffer(row, dtype=np.uint8)
        np.add(pixels, np.frombuffer(previous, dtype=np.uint8), out=pixels)
    elif kind in (3, 4):
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            up = previous[i]
            if kind == 3:
                predictor = (left + up) // 2
            else:
                upper_left = previous[i - bpp] if i >= bpp else 0
                p = left + up - upper_left
                a, b, c = abs(p - left), abs(p - up), abs(p - upper_left)
                predictor = left if a <= b and a <= c else up if b <= c else upper_left
            row[i] = (row[i] + predictor) & 255
    elif kind != 0:
        raise ValueError("Invalid PNG filter")
    return row


def import_document_png(source, *, tile_size=256, cache_bytes=DEFAULT_CACHE_BYTES,
                        cancel_check=None, progress=None):
    """Return an owned RGBA TileDocument from a path or binary stream.

    The caller closes the result. Progress is (completed rows, total rows).
    PNG chunks, checksums and the complete zlib stream are validated before
    returning. Memory is bounded by the tile cache and a tile-height band.
    """
    if progress is not None and not callable(progress):
        raise ValueError("Invalid progress callback")
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("Invalid cancellation callback")
    check_cancelled(cancel_check)
    context = open(source, "rb") if isinstance(source, (str, bytes, os.PathLike)) else nullcontext(source)
    document = None
    try:
        with context as stream:
            if _read(stream, 8) != _SIGNATURE:
                raise ValueError("Not a PNG")
            seen_header = seen_idat = ended_idat = seen_palette = False
            transparency = None
            metadata = compressed = chunks = rows = 0
            decoder = None
            pending = bytearray()
            band = bytearray()

            def flush_band():
                nonlocal band
                height = len(band) // row_bytes
                if not height:
                    return
                with Image.frombytes(mode, (width, height), bytes(band)) as image:
                    if transparency is not None:
                        image.info["transparency"] = transparency
                    with image.convert("RGBA") as rgba:
                        document.paste(rgba, (0, rows - height), cancel_check=cancel_check)
                band = bytearray()
                if progress is not None:
                    progress(rows, height_total)
                check_cancelled(cancel_check)

            while True:
                check_cancelled(cancel_check)
                length, kind = struct.unpack(">I4s", _read(stream, 8))
                chunks += 1
                if (chunks > _MAX_CHUNKS or length > 0x7fffffff
                        or any(not (65 <= b <= 90 or 97 <= b <= 122) for b in kind)
                        or kind[2] & 32):
                    raise ValueError("Invalid PNG chunk")
                if not seen_header and kind != b"IHDR":
                    raise ValueError("Missing PNG header")
                if seen_idat and kind != b"IDAT":
                    ended_idat = True
                if kind == b"IDAT":
                    if ended_idat:
                        raise ValueError("Nonconsecutive PNG data")
                    seen_idat = True
                    compressed += length
                    if compressed > (row_bytes + 1) * height_total * 2 + 1024 * 1024:
                        raise ValueError("PNG compressed data exceeds limit")
                else:
                    metadata += length
                    if metadata > _MAX_METADATA:
                        raise ValueError("PNG metadata exceeds limit")
                if kind in (b"IHDR", b"PLTE", b"tRNS", b"IEND"):
                    limits = {b"IHDR": 13, b"PLTE": 768, b"tRNS": 6, b"IEND": 0}
                    if length > limits[kind]:
                        raise ValueError("Invalid PNG chunk length")
                    content = bytearray()
                else:
                    content = None
                crc = zlib.crc32(kind)
                remaining = length
                while remaining:
                    check_cancelled(cancel_check)
                    block = _read(stream, min(remaining, _BLOCK))
                    remaining -= len(block)
                    crc = zlib.crc32(block, crc)
                    if content is not None:
                        content.extend(block)
                    if kind == b"IDAT":
                        while block:
                            if decoder.eof:
                                raise ValueError("Extra PNG compressed data")
                            output = decoder.decompress(block, row_bytes + 1 - len(pending))
                            block = decoder.unconsumed_tail
                            pending.extend(output)
                            if decoder.unused_data:
                                raise ValueError("Extra PNG compressed data")
                            if len(pending) == row_bytes + 1:
                                if rows >= height_total:
                                    raise ValueError("Extra PNG scanlines")
                                previous = _unfilter(pending, previous, bpp)
                                band.extend(previous)
                                pending.clear()
                                rows += 1
                                if rows % document.tile_size == 0 or rows == height_total:
                                    flush_band()
                if struct.unpack(">I", _read(stream, 4))[0] != crc & 0xffffffff:
                    raise ValueError("Invalid PNG checksum")
                if kind == b"IHDR":
                    if seen_header or length != 13:
                        raise ValueError("Invalid PNG header")
                    width, height_total, depth, colour, compression, filtering, interlace = struct.unpack(
                        ">IIBBBBB", content)
                    modes = {0: ("L", 1), 2: ("RGB", 3), 4: ("LA", 2), 6: ("RGBA", 4)}
                    if (not 1 <= width <= MAX_DIMENSION or not 1 <= height_total <= MAX_DIMENSION
                            or depth != 8 or colour not in modes or compression or filtering or interlace):
                        raise ValueError("Unsupported PNG dimensions or format")
                    mode, bpp = modes[colour]
                    row_bytes = width * bpp
                    previous = bytearray(row_bytes)
                    decoder = zlib.decompressobj()
                    document = TileDocument((width, height_total), "RGBA", tile_size, cache_bytes)
                    seen_header = True
                    if progress is not None:
                        progress(0, height_total)
                elif kind == b"PLTE":
                    if (seen_palette or seen_idat or transparency is not None
                            or colour in (0, 4) or not length or length % 3):
                        raise ValueError("Invalid PNG palette")
                    seen_palette = True
                elif kind == b"tRNS":
                    if transparency is not None or seen_idat or colour not in (0, 2):
                        raise ValueError("Invalid PNG transparency")
                    if length != (2 if colour == 0 else 6):
                        raise ValueError("Invalid PNG transparency")
                    values = struct.unpack(">H" if colour == 0 else ">HHH", content)
                    if any(value > 255 for value in values):
                        raise ValueError("Invalid PNG transparency")
                    transparency = values[0] if colour == 0 else values
                elif kind == b"IEND":
                    if (length or not seen_idat or not decoder.eof or pending
                            or rows != height_total or stream.read(1)):
                        raise ValueError("Incomplete PNG")
                    check_cancelled(cancel_check)
                    return document
                elif kind not in (b"IDAT",) and (kind[0] & 32 == 0 or kind in (b"acTL", b"fcTL", b"fdAT")):
                    raise ValueError("Unsupported PNG chunk")
    except BaseException as error:
        if document is not None:
            document.close()
        if isinstance(error, zlib.error):
            raise ValueError("Invalid PNG compressed data") from error
        raise
