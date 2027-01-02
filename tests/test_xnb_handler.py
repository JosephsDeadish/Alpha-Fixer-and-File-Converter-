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


def _dxt_color_block(color0, color1):
    selectors = sum(index << (2 * pixel) for pixel, index in enumerate((0, 1, 2, 3)))
    return struct.pack("<HHI", color0, color1, selectors)


def test_load_monogame_dxt1a_xnb_preserves_punchthrough_alpha(tmp_path):
    # BC1 color0 < color1 selects the three-color-plus-transparent mode.
    block = _dxt_color_block(0x001F, 0xF800)
    image = _write_and_load(tmp_path, _xnb_texture(4, 4, 70, block))
    try:
        assert image.getpixel((0, 0)) == (0, 0, 255, 255)
        assert image.getpixel((1, 0)) == (255, 0, 0, 255)
        assert image.getpixel((2, 0)) == (127, 0, 127, 255)
        assert image.getpixel((3, 0)) == (0, 0, 0, 0)
    finally:
        image.close()


@pytest.mark.parametrize(
    ("surface_format", "block", "expected_pixels"),
    [
        (
            34,
            struct.pack(
                "<Q",
                sum(
                    alpha << (4 * pixel)
                    for pixel, alpha in enumerate((0, 5, 10, 15))
                ),
            )
            + _dxt_color_block(0xF800, 0x07E0),
            [
                (255, 0, 0, 0),
                (0, 255, 0, 85),
                (170, 85, 0, 170),
                (85, 170, 0, 255),
            ],
        ),
        (
            35,
            bytes((200, 20))
            + sum(
                index << (3 * pixel)
                for pixel, index in enumerate((0, 1, 2, 7))
            ).to_bytes(6, "little")
            + _dxt_color_block(0xF800, 0x07E0),
            [
                (255, 0, 0, 200),
                (0, 255, 0, 20),
                (170, 85, 0, 174),
                (85, 170, 0, 45),
            ],
        ),
    ],
)
def test_load_monogame_srgb_dxt_xnb_preserves_color_and_alpha(
    tmp_path, surface_format, block, expected_pixels
):
    image = _write_and_load(tmp_path, _xnb_texture(4, 4, surface_format, block))
    try:
        assert [image.getpixel((x, 0)) for x in range(4)] == expected_pixels
    finally:
        image.close()


@pytest.mark.parametrize(
    ("surface_format", "valid_block"),
    [
        (70, _dxt_color_block(0x001F, 0xF800)),
        (34, b"\x00" * 8 + _dxt_color_block(0xF800, 0x07E0)),
        (35, b"\xff\x00" + b"\x00" * 6 + _dxt_color_block(0xF800, 0x07E0)),
    ],
)
@pytest.mark.parametrize("malformed", ["truncated", "trailing"])
def test_load_monogame_dxt_variants_reject_malformed_blocks(
    tmp_path, surface_format, valid_block, malformed
):
    if malformed == "truncated":
        pixels = valid_block[:-1]
    else:
        pixels = valid_block + b"\x00"

    with pytest.raises(XnbError, match="block data size"):
        _write_and_load(tmp_path, _xnb_texture(4, 4, surface_format, pixels))


def test_load_monogame_dxt1a_rejects_nonpositive_dimensions(tmp_path):
    malformed = _xnb_texture(0, 4, 70, b"")

    with pytest.raises(XnbError, match="texture dimensions"):
        _write_and_load(tmp_path, malformed)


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
