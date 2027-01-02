"""Transactional PNG export without materializing a tile document."""
from __future__ import annotations

import os
import struct
import zlib

from .atlas_document import TileDocument
from .atlas_processing import check_cancelled
from .atomic_output import staged_output_path


def _chunk(stream, kind, data):
    stream.write(struct.pack(">I", len(data)))
    stream.write(kind)
    stream.write(data)
    stream.write(struct.pack(">I", zlib.crc32(data, zlib.crc32(kind)) & 0xffffffff))


def export_document_png(document, path, *, cancel_check=None, progress=None, before_publish=None):
    """Borrow a consistent snapshot and stream exact L/RGBA scanlines to PNG."""
    if not isinstance(document, TileDocument) or document.mode not in ("L", "RGBA"):
        raise ValueError("PNG export requires an L or RGBA tile document")
    if progress is not None and not callable(progress):
        raise ValueError("progress must be callable")
    check_cancelled(cancel_check)
    with document.copy(cancel_check=cancel_check) as snapshot:
        with staged_output_path(
                path, preserve_existing_mode=True, before_publish=before_publish) as staged:
            with open(staged, "wb") as stream:
                stream.write(b"\x89PNG\r\n\x1a\n")
                _chunk(stream, b"IHDR", struct.pack(
                    ">IIBBBBB", snapshot.width, snapshot.height, 8,
                    6 if snapshot.mode == "RGBA" else 0, 0, 0, 0,
                ))
                compressor = zlib.compressobj()
                row_bytes = snapshot.width * (4 if snapshot.mode == "RGBA" else 1)
                if progress is not None:
                    progress(0, snapshot.height)
                for top in range(0, snapshot.height, snapshot.tile_size):
                    check_cancelled(cancel_check)
                    bottom = min(snapshot.height, top + snapshot.tile_size)
                    with snapshot.crop((0, top, snapshot.width, bottom)) as band:
                        pixels = band.tobytes()
                    for row in range(bottom - top):
                        check_cancelled(cancel_check)
                        start = row * row_bytes
                        encoded = compressor.compress(b"\x00" + pixels[start:start + row_bytes])
                        if encoded:
                            _chunk(stream, b"IDAT", encoded)
                    if progress is not None:
                        progress(bottom, snapshot.height)
                    check_cancelled(cancel_check)
                encoded = compressor.flush()
                if encoded:
                    _chunk(stream, b"IDAT", encoded)
                _chunk(stream, b"IEND", b"")
                stream.flush()
                os.fsync(stream.fileno())
            check_cancelled(cancel_check)
