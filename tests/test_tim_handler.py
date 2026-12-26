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
    clut_width=None,
    clut_height=1,
    clut_size=None,
    image_size=None,
):
    flags = mode | (0x08 if palette is not None else 0)
    data = bytearray(struct.pack("<II", 0x10, flags))
    if palette is not None:
        palette_data = struct.pack(f"<{len(palette)}H", *palette)
        size = 12 + len(palette_data) if clut_size is None else clut_size
        width = len(palette) if clut_width is None else clut_width
        data.extend(struct.pack("<IHHHH", size, 0, 0, width, clut_height))
        data.extend(palette_data)
    size = 12 + len(pixels) if image_size is None else image_size
    data.extend(struct.pack("<IHHHH", size, 0, 0, width_words, height))
    data.extend(pixels)
    return bytes(data)


def _load(tmp_path, data, **kwargs):
    path = tmp_path / "texture.tim"
    path.write_bytes(data)
    return load_tim(str(path), **kwargs)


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


@pytest.mark.parametrize(("mode", "palette_size", "pixels"), [
    (0, 16, bytes((0xF0, 0xF0))),
    (1, 256, bytes((0, 255))),
])
@pytest.mark.parametrize(("columns", "rows"), [(1, 2), (2, 1), (2, 2)])
def test_select_full_palette_in_clut_row_major_order(
    tmp_path, mode, palette_size, pixels, columns, rows,
):
    colors = [0x001F, 0x03E0, 0x7C00, 0x7FFF]
    palette = []
    for color in colors[:columns * rows]:
        palette.extend([color] + [0] * (palette_size - 2) + [color])
    data = _tim_bytes(
        mode, 1, 1, pixels, palette=palette,
        clut_width=columns * palette_size, clut_height=rows,
    )
    expected = [(248, 0, 0, 255), (0, 248, 0, 255),
                (0, 0, 248, 255), (248, 248, 248, 255)]
    path = tmp_path / "texture.tim"
    path.write_bytes(data)
    for index in range(columns * rows):
        with load_tim(str(path), palette_index=index) as image:
            assert [image.getpixel((x, 0)) for x in range(image.width)] == [expected[index]] * image.width
    with load_tim(str(path)) as image:
        assert [image.getpixel((x, 0)) for x in range(image.width)] == [expected[0]] * image.width
    assert path.read_bytes() == data
    with pytest.raises(TimError, match="out of range"):
        load_tim(str(path), palette_index=columns * rows)


@pytest.mark.parametrize("index", [-1, 1.5, "1", True])
def test_palette_index_requires_nonnegative_integer(tmp_path, index):
    data = _tim_bytes(0, 1, 1, b"\x00\x00", palette=[0] * 16)
    with pytest.raises(TimError, match="non-negative integer"):
        _load(tmp_path, data, palette_index=index)


@pytest.mark.parametrize(("mode", "palette_size"), [(0, 16), (1, 256)])
@pytest.mark.parametrize("partial", [False, True])
def test_palette_selection_rejects_non_whole_clut_rows(tmp_path, mode, palette_size, partial):
    width = palette_size + 1 if partial else palette_size // 2
    height = 2 if partial else 4
    data = _tim_bytes(
        mode, 1, 1, b"\x00\x00", palette=[0x001F] * (width * height),
        clut_width=width, clut_height=height,
    )
    with _load(tmp_path, data) as image:
        assert image.getpixel((0, 0)) == (248, 0, 0, 255)
    with pytest.raises(TimError, match="width must contain whole palettes"):
        _load(tmp_path, data, palette_index=0)


@pytest.mark.parametrize("mode", [2, 3])
def test_palette_selection_rejects_direct_color(tmp_path, mode):
    data = _tim_bytes(mode, 2, 1, b"\x00" * 4)
    with pytest.raises(TimError, match="requires an indexed image"):
        _load(tmp_path, data, palette_index=0)


def test_palette_selection_still_checks_malformed_clut(tmp_path):
    data = _tim_bytes(0, 1, 1, b"\x00\x00", palette=[0] * 16, clut_size=13)
    with pytest.raises(TimError, match="size does not match"):
        _load(tmp_path, data, palette_index=0)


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
