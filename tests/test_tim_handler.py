import struct

import pytest

from src.core.tim_handler import TimError, load_tim


def _tim_bytes(
    mode,
    width_words,
    height,
    pixels,
    *,
    palette=None,
    clut_size=None,
    image_size=None,
):
    flags = mode | (0x08 if palette is not None else 0)
    data = bytearray(struct.pack("<II", 0x10, flags))
    if palette is not None:
        palette_data = struct.pack(f"<{len(palette)}H", *palette)
        size = 12 + len(palette_data) if clut_size is None else clut_size
        data.extend(struct.pack("<IHHHH", size, 0, 0, len(palette), 1))
        data.extend(palette_data)
    size = 12 + len(pixels) if image_size is None else image_size
    data.extend(struct.pack("<IHHHH", size, 0, 0, width_words, height))
    data.extend(pixels)
    return bytes(data)


def _load(tmp_path, data):
    path = tmp_path / "texture.tim"
    path.write_bytes(data)
    return load_tim(str(path))


@pytest.mark.parametrize(
    ("mode", "width_words", "pixels", "palette", "expected"),
    [
        (
            0,
            1,
            bytes((0x10, 0x32)),
            [0x001F, 0x03E0, 0x7C00, 0x7FFF] + [0] * 12,
            [(248, 0, 0, 255), (0, 248, 0, 255),
             (0, 0, 248, 255), (248, 248, 248, 255)],
        ),
        (
            1,
            1,
            bytes((1, 2)),
            [0, 0x001F, 0x03E0] + [0] * 253,
            [(248, 0, 0, 255), (0, 248, 0, 255)],
        ),
    ],
)
def test_indexed_tim_decodes_valid_palette(tmp_path, mode, width_words, pixels, palette, expected):
    image = _load(
        tmp_path,
        _tim_bytes(mode, width_words, 1, pixels, palette=palette),
    )
    try:
        assert [image.getpixel((x, 0)) for x in range(image.width)] == expected
    finally:
        image.close()


def test_24bit_tim_ignores_per_row_word_padding(tmp_path):
    image = _load(
        tmp_path,
        _tim_bytes(3, 2, 2, bytes((3, 2, 1, 255, 30, 20, 10, 255))),
    )
    try:
        assert image.size == (1, 2)
        assert image.getpixel((0, 0)) == (1, 2, 3, 255)
        assert image.getpixel((0, 1)) == (10, 20, 30, 255)
    finally:
        image.close()


@pytest.mark.parametrize(
    "data",
    [
        _tim_bytes(0, 1, 1, b"\x00\x00"),
        _tim_bytes(0, 1, 1, b"\x00\x00", palette=[0] * 16, clut_size=11),
        _tim_bytes(0, 1, 1, b"\x00\x00", palette=[0] * 16)[:-2],
        _tim_bytes(2, 1, 1, b"\x00\x00", image_size=11),
        _tim_bytes(2, 1, 1, b"\x00\x00", image_size=16),
        _tim_bytes(2, 1, 1, b"\x00", image_size=14),
        _tim_bytes(2, 1, 0, b""),
        _tim_bytes(3, 1, 1, b"\x00\x00"),
        struct.pack("<II", 0x10, 0x10),
    ],
)
def test_malformed_tim_blocks_raise_tim_error(tmp_path, data):
    with pytest.raises(TimError):
        _load(tmp_path, data)
