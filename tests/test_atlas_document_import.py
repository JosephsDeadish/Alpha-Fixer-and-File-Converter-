import io
import struct
import zlib

import numpy as np
from PIL import Image, PngImagePlugin
import pytest

from src.core.atlas_processing import AtlasProcessingCancelled
from src.core.texture_atlas import import_document_png


def chunk(kind, payload):
    return (struct.pack(">I", len(payload)) + kind + payload
            + struct.pack(">I", zlib.crc32(payload, zlib.crc32(kind)) & 0xffffffff))


def png(width, height, colour, raw, extra=b""):
    header = struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("mode", ["L", "LA", "RGB", "RGBA"])
def test_pillow_variants_exact_and_bounded(mode, monkeypatch):
    pixels = np.random.default_rng(42).integers(
        0, 256, (35, 39, len(mode)), dtype=np.uint8)
    if "A" in mode:
        pixels[::2, :, -1] = 0
    data = pixels[:, :, 0] if mode == "L" else pixels
    with Image.fromarray(data, mode) as image:
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        expected = image.convert("RGBA").tobytes()
    sizes = []
    original = Image.frombytes

    def bounded(mode, size, *args, **kwargs):
        sizes.append(size)
        assert size[1] <= 8
        return original(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image, "frombytes", bounded)
    progress = []
    stream.seek(0)
    with import_document_png(stream, tile_size=8,
                             progress=lambda done, total: progress.append((done, total))) as document:
        assert document.size == (39, 35)
        assert document.tobytes() == expected
    assert sizes and progress[0] == (0, 35) and progress[-1] == (35, 35)


@pytest.mark.parametrize("filter_type", range(5))
def test_each_png_filter(filter_type):
    width, height, bpp = 17, 7, 4
    rows = np.random.default_rng(9).integers(0, 256, (height, width * bpp), dtype=np.uint8)
    encoded = bytearray()
    prior = bytes(width * bpp)
    for row in rows:
        row = bytes(row)
        encoded.append(filter_type)
        for i, value in enumerate(row):
            left = row[i - bpp] if i >= bpp else 0
            up = prior[i]
            upper_left = prior[i - bpp] if i >= bpp else 0
            p = left + up - upper_left
            distances = (abs(p - left), abs(p - up), abs(p - upper_left))
            paeth = (left, up, upper_left)[distances.index(min(distances))]
            predictor = (0, left, up, (left + up) // 2, paeth)[filter_type]
            encoded.append((value - predictor) & 255)
        prior = row
    with import_document_png(io.BytesIO(png(width, height, 6, encoded)), tile_size=4) as document:
        assert document.tobytes() == rows.tobytes()


@pytest.mark.parametrize("mode,colour", [("L", 5), ("RGB", (5, 6, 7))])
def test_transparent_colour(mode, colour):
    with Image.new(mode, (5, 3), colour) as image:
        stream = io.BytesIO()
        image.save(stream, format="PNG", transparency=colour)
        expected = image.convert("RGBA").tobytes()
    stream.seek(0)
    with Image.open(stream) as decoded:
        expected = decoded.convert("RGBA").tobytes()
    stream.seek(0)
    with import_document_png(stream) as document:
        assert document.tobytes() == expected


def test_ignored_compressed_metadata():
    info = PngImagePlugin.PngInfo()
    info.add_itxt("description", "x" * 10000, zip=True)
    with Image.new("RGBA", (2, 2), (23, 45, 67, 0)) as image:
        stream = io.BytesIO()
        image.save(stream, format="PNG", pnginfo=info, icc_profile=b"profile")
    stream.seek(0)
    with import_document_png(stream) as document:
        assert document.getpixel((0, 0)) == (23, 45, 67, 0)


def test_errors_and_cancellation_clean_storage(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    data = png(3, 2, 6, b"\x00" + bytes(12) + b"\x00" + bytes(12))
    before = set(tmp_path.iterdir())
    for corrupt in (data[:-1], data[:-12], data + b"x",
                    data[:35] + bytes([data[35] ^ 1]) + data[36:],
                    png(3, 2, 6, b"\x00" + bytes(12)),
                    png(3, 1, 6, b"\x00" + bytes(13)),
                    png(3, 1, 6, b"\x05" + bytes(12)),
                    png(3, 1, 6, b"\x00" + bytes(12), chunk(b"acTL", bytes(8)))):
        with pytest.raises(ValueError):
            import_document_png(io.BytesIO(corrupt), tile_size=1)
        assert set(tmp_path.iterdir()) == before
    cancelled = False

    def report(done, total):
        nonlocal cancelled
        cancelled = done > 0

    with pytest.raises(AtlasProcessingCancelled):
        import_document_png(io.BytesIO(data), tile_size=1,
                            cancel_check=lambda: cancelled, progress=report)
    assert set(tmp_path.iterdir()) == before
    def failed_progress(done, total):
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError, match="callback failed"):
        import_document_png(io.BytesIO(data), progress=failed_progress)
    assert set(tmp_path.iterdir()) == before


def test_rejects_unsupported_and_oversized_before_allocation(monkeypatch):
    from src.core import atlas_document_import

    def no_document(*args, **kwargs):
        raise AssertionError("document was allocated")

    monkeypatch.setattr(atlas_document_import, "TileDocument", no_document)
    for width, colour, depth, interlace in [(8193, 6, 8, 0), (1, 3, 8, 0), (1, 6, 16, 0), (1, 6, 8, 1)]:
        header = struct.pack(">IIBBBBB", width, 1, depth, colour, 0, 0, interlace)
        with pytest.raises(ValueError):
            import_document_png(io.BytesIO(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)))


def test_8192_square_streaming(monkeypatch):
    compressor = zlib.compressobj(1)
    row = bytes(8192 * 4 + 1)
    parts = [compressor.compress(row) for _ in range(8191)]
    last_row = bytearray(row)
    last_row[-4:] = b"\x23\x45\x67\x00"
    parts.extend((compressor.compress(last_row), compressor.flush()))
    header = struct.pack(">IIBBBBB", 8192, 8192, 8, 6, 0, 0, 0)
    compressed = b"".join(parts)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", compressed[:100]) + chunk(b"IDAT", compressed[100:])
            + chunk(b"IEND", b""))
    original = Image.frombytes

    def bounded(mode, size, *args, **kwargs):
        assert size[1] <= 256
        return original(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image, "frombytes", bounded)
    with import_document_png(io.BytesIO(data), cache_bytes=0) as document:
        assert document.size == (8192, 8192)
        assert document.getpixel((8191, 8191)) == (0x23, 0x45, 0x67, 0)


def test_chunk_and_zlib_limits():
    raw = b"\x00" + bytes(4)
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
    prefix = b"\x89PNG\r\n\x1a\n" + header
    for contents in (
        chunk(b"IDAT", zlib.compress(raw) + b"extra") + chunk(b"IEND", b""),
        chunk(b"IDAT", zlib.compress(raw + raw)) + chunk(b"IEND", b""),
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"tEXt", b"") + chunk(b"IDAT", b"") + chunk(b"IEND", b""),
        struct.pack(">I4s", 0x7fffffff, b"tEXt"),
        chunk(b"ABCD", b"") + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""),
    ):
        with pytest.raises(ValueError):
            import_document_png(io.BytesIO(prefix + contents))
