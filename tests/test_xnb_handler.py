import struct

import pytest

from src.core.xnb_handler import XnbError, load_xnb


_TEXTURE_READER = b"Microsoft.Xna.Framework.Content.Texture2DReader"


def _xnb_texture(width, height, surface_format, pixels, *, declared_size=None):
    payload = bytearray((1, len(_TEXTURE_READER)))
    payload.extend(_TEXTURE_READER)
    payload.extend(struct.pack("<i", 0))  # reader version
    payload.extend((0, 1))  # shared resource count, primary reader index
    payload.extend(struct.pack("<iiiii", surface_format, width, height, 1, (
        len(pixels) if declared_size is None else declared_size
    )))
    payload.extend(pixels)
    total_size = 10 + len(payload)
    return b"XNBw\x05\x00" + struct.pack("<I", total_size) + payload


def _xnb_bgra32(width, height, pixels, *, declared_size=None):
    return _xnb_texture(
        width, height, 21, pixels, declared_size=declared_size
    )


def _write_and_load(tmp_path, data):
    path = tmp_path / "texture.xnb"
    path.write_bytes(data)
    return load_xnb(str(path))


def test_load_monogame_bgra32_xnb_preserves_rgba_pixels(tmp_path):
    image = _write_and_load(
        tmp_path,
        _xnb_bgra32(2, 1, bytes((0x33, 0x22, 0x11, 0x44, 0xCC, 0xBB, 0xAA, 0x99))),
    )
    try:
        assert image.mode == "RGBA"
        assert image.size == (2, 1)
        assert image.getpixel((0, 0)) == (0x11, 0x22, 0x33, 0x44)
        assert image.getpixel((1, 0)) == (0xAA, 0xBB, 0xCC, 0x99)
    finally:
        image.close()


@pytest.mark.parametrize(
    ("surface_format", "pixels"),
    [
        (15, struct.pack("<4f", 1.0, 0.5, 0.25, 0.75)),
        (18, struct.pack("<4e", 1.0, 0.5, 0.25, 0.75)),
        (19, struct.pack("<4e", 1.0, 0.5, 0.25, 0.75)),
    ],
)
def test_load_float_vector_xnb_formats_preserve_rgba_pixels(
    tmp_path, surface_format, pixels
):
    image = _write_and_load(tmp_path, _xnb_texture(1, 1, surface_format, pixels))
    try:
        assert image.mode == "RGBA"
        assert image.size == (1, 1)
        assert image.getpixel((0, 0)) == (255, 127, 63, 191)
    finally:
        image.close()


def test_load_hdr_blendable_xnb_rejects_malformed_pixel_size(tmp_path):
    malformed = _xnb_texture(1, 1, 19, struct.pack("<3e", 1.0, 0.5, 0.25))

    with pytest.raises(ValueError):
        _write_and_load(tmp_path, malformed)


def test_load_monogame_bgra32_xnb_rejects_malformed_pixel_size(tmp_path):
    malformed = _xnb_bgra32(1, 1, b"\x01\x02\x03", declared_size=3)

    with pytest.raises(XnbError, match="Bgra32 texture dimensions or pixel data size"):
        _write_and_load(tmp_path, malformed)
