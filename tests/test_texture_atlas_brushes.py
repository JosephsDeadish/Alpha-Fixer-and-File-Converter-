import numpy as np
from PIL import Image
import pytest

from src.core.texture_atlas_brushes import paint_texture_brush


def _image(pixels):
    return Image.fromarray(np.asarray(pixels, dtype=np.uint8), "RGBA")


def test_clone_brush_preserves_alpha_and_unpainted_pixels():
    pixels = np.full((12, 12, 4), (20, 40, 60, 127), dtype=np.uint8)
    pixels[2:6, 2:6, :3] = (240, 30, 10)
    image = _image(pixels)
    try:
        result = paint_texture_brush(
            image, [(7, 7)], mode="clone", source_offset=(-4, -4),
            size=4, hardness=100,
        )
        try:
            output = np.asarray(result)
            assert output[7, 7, :3].tolist() == [240, 30, 10]
            assert output[7, 7, 3] == 127
            np.testing.assert_array_equal(output[0:2], pixels[0:2])
        finally:
            result.close()
    finally:
        image.close()


def test_brush_honors_protection_opacity_and_adaptive_color_match():
    pixels = np.full((12, 12, 4), (30, 80, 170, 91), dtype=np.uint8)
    pixels[2:6, 2:6, :3] = (220, 20, 15)
    image = _image(pixels)
    protection = Image.new("L", image.size, 255)
    protection.putpixel((8, 8), 0)
    try:
        result = paint_texture_brush(
            image, [(8, 8)], mode="heal", source_offset=(-5, -5),
            size=4, hardness=100, opacity=100, feather=0,
            permitted_mask=protection,
            adaptive={
                "color": 100, "brightness": 100, "shading": 0,
                "contrast": 0, "grain": 0,
            },
        )
        try:
            output = np.asarray(result)
            np.testing.assert_array_equal(output[8, 8], pixels[8, 8])
            assert output[7, 7, 3] == 91
            assert output[7, 7, :3].tolist() != pixels[7, 7, :3].tolist()
        finally:
            result.close()
    finally:
        protection.close()
        image.close()


def test_adaptive_stamp_matches_destination_color_while_clone_keeps_source():
    pixels = np.full((14, 14, 4), (30, 80, 170, 255), dtype=np.uint8)
    pixels[1:6, 1:6, :3] = (220, 20, 15)
    image = _image(pixels)
    try:
        options = {
            "source_offset": (-6, -6), "size": 4, "hardness": 100,
        }
        clone = paint_texture_brush(image, [(9, 9)], mode="clone", **options)
        stamp = paint_texture_brush(
            image, [(9, 9)], mode="stamp", **options,
            adaptive={
                "color": 100, "brightness": 100, "shading": 0,
                "contrast": 0, "grain": 0,
            },
        )
        try:
            assert np.asarray(clone)[9, 9, :3].tolist() == [220, 20, 15]
            assert np.asarray(stamp)[9, 9, :3].tolist() == [30, 80, 170]
        finally:
            clone.close()
            stamp.close()
    finally:
        image.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "unsupported"},
        {"size": 0},
        {"hardness": 101},
        {"opacity": -1},
        {"feather": 129},
        {"source_offset": (1, 2, 3)},
    ],
)
def test_brush_rejects_invalid_controls(kwargs):
    image = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
    try:
        with pytest.raises(ValueError):
            paint_texture_brush(image, [(1, 1)], **kwargs)
    finally:
        image.close()


def test_brush_rejects_mismatched_protection_mask():
    image = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
    protection = Image.new("L", (3, 4), 255)
    try:
        with pytest.raises(ValueError, match="size"):
            paint_texture_brush(
                image, [(1, 1)], source_offset=(0, 0),
                permitted_mask=protection,
            )
    finally:
        protection.close()
        image.close()
