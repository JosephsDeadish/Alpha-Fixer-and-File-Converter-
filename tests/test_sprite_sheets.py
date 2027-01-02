import pytest
from PIL import Image

from src.core.sprite_sheets import (
    MAX_SHEET_PIXELS,
    compose_sprite_sheet,
    slice_sprite_sheet,
    validate_sprite_sheet_grid,
)


def test_slice_preserves_row_major_exact_rgba_and_source():
    source = Image.new("RGBA", (4, 2), (0, 0, 0, 0))
    source.putpixel((0, 0), (11, 22, 33, 44))
    source.putpixel((3, 1), (250, 251, 252, 253))
    before = source.tobytes()
    frames = slice_sprite_sheet(source, 2, 2)
    try:
        assert len(frames) == 4
        assert [frame.size for frame in frames] == [(2, 1)] * 4
        assert frames[0].getpixel((0, 0)) == (11, 22, 33, 44)
        assert frames[3].getpixel((1, 0)) == (250, 251, 252, 253)
        assert source.tobytes() == before
        assert not any(frame is source for frame in frames)
    finally:
        for frame in frames:
            frame.close()
        source.close()


def test_slice_frame_count_limit_and_palette_alpha():
    source = Image.new("P", (3, 1))
    source.putpalette([10, 20, 30] * 256)
    source.putdata([0, 1, 0])
    transparency = source.info
    transparency["transparency"] = 0
    frames = slice_sprite_sheet(source, 3, 1, 2)
    try:
        assert len(frames) == 2
        assert all(frame.mode == "RGBA" for frame in frames)
        assert frames[0].getpixel((0, 0)) == (10, 20, 30, 0)
        assert frames[1].getpixel((0, 0)) == (10, 20, 30, 255)
    finally:
        for frame in frames:
            frame.close()
        source.close()


def test_compose_is_rgba_ordered_bounded_and_does_not_modify_sources():
    frames = [
        Image.new("RGBA", (2, 1), (10, 20, 30, 40)),
        Image.new("RGBA", (2, 1), (50, 60, 70, 80)),
    ]
    before = [frame.tobytes() for frame in frames]
    output = compose_sprite_sheet(frames, 2, 1)
    try:
        assert output.mode == "RGBA"
        assert output.size == (4, 1)
        assert output.getpixel((0, 0)) == (10, 20, 30, 40)
        assert output.getpixel((2, 0)) == (50, 60, 70, 80)
        assert [frame.tobytes() for frame in frames] == before
    finally:
        output.close()
        for frame in frames:
            frame.close()


def test_compose_supports_rgb_frames_background_and_empty_cells():
    first = Image.new("RGB", (1, 1), (1, 2, 3))
    output = compose_sprite_sheet(
        [first], 2, 2, frame_count=1,
        background=(9, 8, 7, 6),
    )
    try:
        assert output.getpixel((0, 0)) == (1, 2, 3, 255)
        assert output.getpixel((1, 0)) == (9, 8, 7, 6)
        assert output.getpixel((0, 1)) == (9, 8, 7, 6)
        assert first.getpixel((0, 0)) == (1, 2, 3)
    finally:
        output.close()
        first.close()


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        ((0, 1), {}),
        ((True, 1), {}),
        ((1, 1), {"frame_count": 2}),
        ((2, 2), {"frame_count": 5}),
        ((2, 2), {"sheet_width": 5, "sheet_height": 4}),
        ((2, 2), {"sheet_width": 4, "sheet_height": 4, "sprite_width": 3, "sprite_height": 2}),
    ],
)
def test_validate_rejects_invalid_grid(args, kwargs):
    with pytest.raises(ValueError):
        validate_sprite_sheet_grid(*args, **kwargs)


@pytest.mark.parametrize(
    ("source_size", "columns", "rows"),
    [
        ((1, 1), 0, 1),
        ((3, 3), 2, 1),
        ((2, 2), 1, 3),
    ],
)
def test_slice_rejects_invalid_source_dimensions(source_size, columns, rows):
    source = Image.new("RGBA", source_size)
    try:
        with pytest.raises(ValueError):
            slice_sprite_sheet(source, columns, rows)
    finally:
        source.close()


def test_slice_and_composition_reject_pixel_limits_and_mismatches():
    source = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
    frame = Image.new("RGBA", (2, 2), (5, 6, 7, 8))
    try:
        with pytest.raises(ValueError, match="pixel"):
            slice_sprite_sheet(source, 2, 2, max_pixels=3)
        with pytest.raises(ValueError, match="frame_count"):
            compose_sprite_sheet([frame], 1, 1, frame_count=2)
        wrong = Image.new("RGBA", (1, 1))
        with pytest.raises(ValueError, match="identical"):
            compose_sprite_sheet([frame, wrong], 2, 1)
        with pytest.raises(ValueError, match="pixel"):
            compose_sprite_sheet([frame], 2, 2, max_pixels=1)
    finally:
        source.close()
        frame.close()
        wrong.close()


def test_limits_are_public_and_allocation_failures_are_normalized(monkeypatch):
    assert MAX_SHEET_PIXELS > 0
    source = Image.new("RGBA", (2, 2))
    monkeypatch.setattr("src.core.sprite_sheets.Image.new", lambda *args, **kwargs: (_ for _ in ()).throw(MemoryError("native")))
    try:
        with pytest.raises(MemoryError, match="allocation"):
            compose_sprite_sheet([source], 1, 1)
    finally:
        source.close()


def test_slice_cleans_accumulated_frames_when_later_crop_fails(monkeypatch):
    source = Image.new("RGBA", (4, 2))
    frames_closed = []

    original_crop = Image.Image.crop

    def failing_crop(image, box):
        if box == (2, 0, 4, 2):
            raise MemoryError("controlled crop failure")
        frame = original_crop(image, box)
        original_close = frame.close

        def close():
            frames_closed.append(frame)
            return original_close()

        frame.close = close
        return frame

    monkeypatch.setattr(Image.Image, "crop", failing_crop)
    try:
        with pytest.raises(MemoryError, match="sprite-frame"):
            slice_sprite_sheet(source, 2, 1)
        assert len(frames_closed) == 1
    finally:
        source.close()
