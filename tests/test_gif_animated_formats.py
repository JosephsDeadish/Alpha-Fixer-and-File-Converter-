"""Animation export format, timing, transparency and publication regressions."""
from unittest.mock import patch
import struct

import pytest
from PIL import Image, features

from src.core.gif_export import SINGLE_PLAY, GifExportSettings, GifExportWorker


def make_worker(path, output_format="GIF", *, loop=2, sizes=((4, 4), (4, 4), (4, 4))):
    if output_format.upper() == "WEBP" and not features.check("webp"):
        pytest.skip("Pillow lacks WebP support")
    settings = GifExportSettings(str(path), 0, 0, 100, loop, False, output_format)
    worker = GifExportWorker(settings)
    frames = []
    for index, size in enumerate(sizes):
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        image.putpixel((index % size[0], 0), (40 + 50 * index, 100, 200, 80 + 60 * index))
        frames.append((image, (70, 130, 210)[index % 3]))
    worker.frames = tuple(frames)
    return worker, frames


@pytest.mark.parametrize("output_format,extension", [("WEBP", "webp"), ("APNG", "png")])
@pytest.mark.parametrize("loop", [SINGLE_PLAY, 0, 1, 2])
def test_animated_output_preserves_frames_delays_alpha_and_loop(tmp_path, output_format, extension, loop):
    path = tmp_path / f"animation.{extension}"
    worker, frames = make_worker(path, output_format.lower(), loop=loop)
    expected = [image.copy() for image, _ in frames]
    try:
        worker.run()
        assert worker.outcome == "success", worker.error
        assert not worker.cancel()
        assert worker.frames == ()
        with Image.open(path) as result:
            assert result.format == ("WEBP" if output_format == "WEBP" else "PNG")
            assert result.n_frames == 3
            assert result.info["loop"] == (1 if loop == SINGLE_PLAY else loop + 1 if loop else 0)
            for index, (reference, (_, delay)) in enumerate(zip(expected, frames)):
                result.seek(index)
                result.load()
                assert result.info["duration"] == pytest.approx(delay)
                with result.convert("RGBA") as actual:
                    assert actual.tobytes() == reference.tobytes()
        for image, _ in frames:
            with pytest.raises(ValueError):
                image.getpixel((0, 0))
    finally:
        for image in expected:
            image.close()


@pytest.mark.parametrize("output_format", ["WEBP", "APNG"])
def test_cancel_after_encoding_discards_stage_and_preserves_existing(tmp_path, output_format):
    path = tmp_path / "existing"
    path.write_bytes(b"original")
    worker, frames = make_worker(path, output_format)
    original_save = Image.Image.save

    def save(image, *args, **kwargs):
        original_save(image, *args, **kwargs)
        assert worker.cancel()

    with patch.object(Image.Image, "save", save):
        worker.run()
    assert worker.outcome == "canceled"
    assert path.read_bytes() == b"original"
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]
    for image, _ in frames:
        with pytest.raises(ValueError):
            image.getpixel((0, 0))


@pytest.mark.parametrize("output_format", ["WEBP", "APNG"])
@pytest.mark.parametrize("case", ["single", "mismatched", "duplicate", "encoder_error"])
def test_unsupported_or_failed_animation_never_publishes(tmp_path, output_format, case):
    path = tmp_path / "existing"
    path.write_bytes(b"original")
    sizes = ((4, 4),) if case == "single" else (
        ((4, 4), (3, 4)) if case == "mismatched" else ((4, 4), (4, 4))
    )
    worker, frames = make_worker(path, output_format, sizes=sizes)
    if case == "duplicate":
        frames[1][0].paste(frames[0][0])
    if case == "encoder_error":
        with patch.object(Image.Image, "save", side_effect=OSError("encoder unavailable")):
            worker.run()
        assert "encoder unavailable" in worker.error
    else:
        worker.run()
    assert worker.outcome == "error"
    assert worker.error
    if case == "duplicate":
        assert "cannot preserve all animation frames" in worker.error
    elif case == "mismatched":
        assert "matching dimensions" in worker.error
    elif case == "single":
        assert "at least two frames" in worker.error
    assert path.read_bytes() == b"original"
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]
    for image, _ in frames:
        with pytest.raises(ValueError):
            image.getpixel((0, 0))


def test_default_settings_remain_gif(tmp_path):
    settings = GifExportSettings(str(tmp_path / "test.gif"), 0, 0, 100, 0, False)
    worker = GifExportWorker(settings)
    worker.frames = ((Image.new("RGBA", (2, 2), "red"), 100),
                     (Image.new("RGBA", (2, 2), "blue"), 200))
    worker.run()
    assert worker.outcome == "success", worker.error
    with Image.open(settings.output) as result:
        assert result.format == "GIF"
        assert result.n_frames == 2


def test_unknown_format_is_rejected_without_publication(tmp_path):
    worker, _ = make_worker(tmp_path / "output", "UNKNOWN")
    worker.run()
    assert worker.outcome == "error"
    assert "Unsupported" in worker.error
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("output_format", ["WEBP", "APNG"])
def test_corrupt_encoded_pixels_are_not_published(tmp_path, output_format):
    worker, _ = make_worker(tmp_path / "output", output_format)
    original_save = Image.Image.save

    def save(image, *args, **kwargs):
        with image.copy() as corrupted:
            corrupted.putpixel((0, 0), (1, 2, 3, 10))
            original_save(corrupted, *args, **kwargs)

    with patch.object(Image.Image, "save", save):
        worker.run()
    assert worker.outcome == "error"
    assert "cannot preserve frame" in worker.error
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("output_format", ["WEBP", "APNG"])
def test_resizes_animated_frames(tmp_path, output_format):
    worker, _ = make_worker(tmp_path / "output", output_format, sizes=((8, 8), (8, 8)))
    worker.settings = GifExportSettings(str(tmp_path / "output"), 4, 4, 100, 0, False, output_format)
    worker.run()
    assert worker.outcome == "success", worker.error
    with Image.open(worker.settings.output) as result:
        assert result.size == (4, 4)


@pytest.mark.parametrize("output_format", ["GIF", "WEBP", "APNG"])
@pytest.mark.parametrize("repeats", [SINGLE_PLAY, 0, 1, 2])
def test_native_loop_fields_preserve_gif_repeat_semantics(tmp_path, output_format, repeats):
    path = tmp_path / "output"
    worker, _ = make_worker(path, output_format, loop=repeats)
    worker.run()
    assert worker.outcome == "success", worker.error
    data = path.read_bytes()
    if output_format == "GIF":
        marker = b"NETSCAPE2.0\x03\x01"
        if repeats == SINGLE_PLAY:
            assert marker not in data
            with Image.open(path) as result:
                assert "loop" not in result.info
                assert result.n_frames == 3
        else:
            offset = data.index(marker) + len(marker)
            encoded_loop = struct.unpack_from("<H", data, offset)[0]
            assert encoded_loop == repeats
    elif output_format == "WEBP":
        offset = 12
        while data[offset:offset + 4] != b"ANIM":
            size = struct.unpack_from("<I", data, offset + 4)[0]
            offset += 8 + size + (size % 2)
        encoded_loop = struct.unpack_from("<H", data, offset + 12)[0]
        assert encoded_loop == (1 if repeats == SINGLE_PLAY else repeats + 1 if repeats else 0)
    else:
        offset = 8
        while data[offset + 4:offset + 8] != b"acTL":
            size = struct.unpack_from(">I", data, offset)[0]
            offset += 12 + size
        encoded_loop = struct.unpack_from(">I", data, offset + 12)[0]
        assert encoded_loop == (1 if repeats == SINGLE_PLAY else repeats + 1 if repeats else 0)


@pytest.mark.parametrize("output_format", ["GIF", "WEBP", "APNG"])
def test_invalid_negative_loop_is_rejected_without_publication(tmp_path, output_format):
    worker, _ = make_worker(tmp_path / "output", output_format, loop=-2)
    worker.run()
    assert worker.outcome == "error"
    assert "loop count is out of range" in worker.error
    assert not list(tmp_path.iterdir())
