from threading import Event

import numpy as np
from PIL import Image
import pytest

from src.core import texture_atlas
from src.core.atlas_processing import AtlasProcessingCancelled


def test_wrapping_tiles_match_single_tile_result(monkeypatch):
    pixels = np.random.default_rng(723).integers(
        0, 256, (13, 15, 4), dtype=np.uint8,
    )
    source = Image.fromarray(pixels, "RGBA")
    protected = Image.new("L", source.size, 0)
    protected.putpixel((1, 2), 255)
    protected.putpixel((13, 11), 255)
    try:
        expected = texture_atlas.correct_wrapping(
            source, horizontal=True, vertical=True, blend_width=5,
            strength=0.73, protected=protected,
        )
        try:
            iter_tiles = texture_atlas.iter_tiles

            def small_tiles(box, *, cancel_check=None, **_options):
                yield from iter_tiles(
                    box, tile_size=2, cancel_check=cancel_check,
                )

            monkeypatch.setattr(texture_atlas, "iter_tiles", small_tiles)
            tiled = texture_atlas.correct_wrapping(
                source, horizontal=True, vertical=True, blend_width=5,
                strength=0.73, protected=protected,
            )
            try:
                np.testing.assert_array_equal(
                    np.asarray(tiled), np.asarray(expected),
                )
                np.testing.assert_array_equal(
                    np.asarray(source), pixels,
                )
            finally:
                tiled.close()
        finally:
            expected.close()
    finally:
        protected.close()
        source.close()


def test_wrapping_cancellation_discards_partial_output(monkeypatch):
    source = Image.fromarray(
        np.random.default_rng(31).integers(0, 256, (12, 14, 4), dtype=np.uint8),
        "RGBA",
    )
    before = source.tobytes()
    cancellation = Event()
    iter_tiles = texture_atlas.iter_tiles

    def cancel_after_one_tile(box, *, cancel_check=None, **options):
        for index, tile in enumerate(iter_tiles(
                box, cancel_check=cancel_check, **options)):
            yield tile
            if index == 0:
                cancellation.set()

    monkeypatch.setattr(texture_atlas, "iter_tiles", cancel_after_one_tile)
    try:
        with pytest.raises(AtlasProcessingCancelled):
            texture_atlas.correct_wrapping(
                source, horizontal=True, vertical=True, blend_width=3,
                cancel_event=cancellation,
            )
        assert source.tobytes() == before
    finally:
        source.close()


def test_private_in_place_wrapping_preserves_alpha_and_other_pixels():
    pixels = np.random.default_rng(8).integers(
        0, 256, (9, 11, 4), dtype=np.uint8,
    )
    source = Image.fromarray(pixels, "RGBA")
    private = source.copy()
    try:
        result = texture_atlas.correct_wrapping(
            private, horizontal=True, vertical=True, blend_width=2,
            _in_place=True,
        )
        assert result is private
        np.testing.assert_array_equal(
            np.asarray(private)[..., 3], pixels[..., 3],
        )
        np.testing.assert_array_equal(np.asarray(source), pixels)
    finally:
        private.close()
        source.close()


def test_wrapping_reads_only_bounded_image_tiles(monkeypatch):
    source = Image.new("RGBA", (1025, 1031), (40, 90, 120, 137))
    original_crop = Image.Image.crop
    crop_sizes = []

    def track_crop(image, box=None):
        if box is not None:
            crop_sizes.append((box[2] - box[0], box[3] - box[1]))
        return original_crop(image, box)

    monkeypatch.setattr(Image.Image, "crop", track_crop)
    try:
        result = texture_atlas.correct_wrapping(
            source, horizontal=True, vertical=True, blend_width=4,
        )
        result.close()
    finally:
        source.close()

    assert crop_sizes
    assert all(width <= 512 and height <= 512 for width, height in crop_sizes)

