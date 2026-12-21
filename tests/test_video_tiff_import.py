"""Multipage TIFF decoding in Video Builder."""
from pathlib import Path

import pytest
from PIL import Image, TiffImagePlugin

from src.ui.video_tool import _load_image_as_clip


def make_tiff(folder: Path, compression: str) -> Path:
    path = folder / "pages.tiff"
    pages = [
        Image.new("P", (7, 5), 1),
        Image.new("L", (3, 9), 117),
        Image.new("RGBA", (11, 4), (10, 70, 230, 91)),
    ]
    palette = [0] * 768
    palette[3:6] = [200, 30, 10]
    pages[0].putpalette(palette)
    pages[2].putpixel((0, 0), (33, 44, 55, 0))
    try:
        with TiffImagePlugin.AppendingTiffWriter(str(path), True) as writer:
            for page in pages:
                page.save(writer, format="TIFF", compression=compression)
                writer.newFrame()
    finally:
        for page in pages:
            page.close()
    return path


@pytest.mark.parametrize("compression", ["raw", "tiff_lzw"])
def test_video_builder_loads_independent_tiff_pages_as_sequence(tmp_path, compression):
    clip = _load_image_as_clip(str(make_tiff(tmp_path, compression)))
    assert clip is not None
    try:
        assert clip.clip_type == "gif"
        assert clip.total_frames == 3
        assert clip.fps == 25.0
        assert clip.frame_size == (11, 9)
        assert clip.decoded_pixel_count == 106
        expected = [
            ((7, 5), (200, 30, 10, 255)),
            ((3, 9), (117, 117, 117, 255)),
            ((11, 4), (33, 44, 55, 0)),
        ]
        for index, (size, pixel) in enumerate(expected):
            with clip.get_frame(index) as frame:
                assert frame.size == size
                assert frame.getpixel((0, 0)) == pixel
    finally:
        clip.close()


def test_video_builder_rejects_tiff_with_malformed_later_page(tmp_path):
    path = make_tiff(tmp_path, "raw")
    with Image.open(path) as image:
        image.seek(2)
        page_offset = image.tag_v2[273][0]
    with path.open("r+b") as stream:
        stream.truncate(page_offset + 1)

    assert _load_image_as_clip(str(path)) is None


def test_video_builder_stops_oversized_tiff_sequence_and_closes_decoded_pages(
        tmp_path, monkeypatch):
    path = make_tiff(tmp_path, "raw")
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 70)
    converted = []
    original_convert = Image.Image.convert

    def track_convert(image, *args, **kwargs):
        frame = original_convert(image, *args, **kwargs)
        converted.append(frame)
        return frame

    with monkeypatch.context() as context:
        context.setattr(Image.Image, "convert", track_convert)
        with pytest.raises(ValueError, match="pixel import limit"):
            _load_image_as_clip(str(path))

    assert len(converted) == 2
    for frame in converted:
        with pytest.raises(ValueError, match="closed"):
            frame.getpixel((0, 0))


def test_video_builder_stops_oversized_gif_sequence_and_closes_decoded_frames(
        tmp_path, monkeypatch):
    path = tmp_path / "oversized.gif"
    frames = [Image.new("RGBA", (8, 6), color) for color in ("red", "green", "blue")]
    try:
        frames[0].save(path, save_all=True, append_images=frames[1:],
                       duration=[80, 90, 100], loop=0)
    finally:
        for frame in frames:
            frame.close()
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 100)
    converted = []
    original_convert = Image.Image.convert

    def track_convert(image, *args, **kwargs):
        frame = original_convert(image, *args, **kwargs)
        converted.append(frame)
        return frame

    with monkeypatch.context() as context:
        context.setattr(Image.Image, "convert", track_convert)
        with pytest.raises(ValueError, match="pixel import limit"):
            _load_image_as_clip(str(path))

    assert len(converted) == 2
    for frame in converted:
        with pytest.raises(ValueError, match="closed"):
            frame.getpixel((0, 0))
