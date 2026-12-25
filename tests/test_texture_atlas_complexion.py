import numpy as np
from PIL import Image
import pytest

from src.core.texture_atlas_complexion import apply_complexion_tone


def _luminance(rgb):
    rgb = np.asarray(rgb, dtype=np.float32)
    return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


def test_complexion_replacement_preserves_luminance_alpha_masks_and_locks():
    y, x = np.mgrid[0:8, 0:8]
    luminance = 40 + x * 12 + y * 5
    pixels = np.empty((8, 8, 4), dtype=np.uint8)
    pixels[:, :, :3] = np.stack(
        (luminance, luminance * 0.8, luminance * 0.65), axis=2
    ).astype(np.uint8)
    pixels[:, :, 3] = 173
    pixels[2, 2, 3] = 0
    original = pixels.copy()
    image = Image.fromarray(pixels, "RGBA")
    regions = [
        {
            "name": "body", "x": 1, "y": 1, "width": 6, "height": 6,
            "points": [[0, 0], [5, 0], [5, 5], [0, 5]],
            "locked": False,
        },
        {
            "name": "protected", "x": 3, "y": 3, "width": 2, "height": 2,
            "locked": True,
        },
    ]
    try:
        result = apply_complexion_tone(
            image, regions, [0], (165, 95, 70), strength=100,
        )
        try:
            output = np.asarray(result)
            np.testing.assert_array_equal(output[3:5, 3:5], original[3:5, 3:5])
            np.testing.assert_array_equal(output[0], original[0])
            np.testing.assert_array_equal(output[2, 2], original[2, 2])
            assert output[1, 1, :3].tolist() != original[1, 1, :3].tolist()
            assert output[1, 1, 3] == original[1, 1, 3]
            old_luma = _luminance(original[1:7, 1:7, :3])
            new_luma = _luminance(output[1:7, 1:7, :3])
            ratio = new_luma[1, 1] / old_luma[1, 1]
            assert new_luma[2, 2] / old_luma[2, 2] == pytest.approx(ratio, abs=0.01)
        finally:
            result.close()
    finally:
        image.close()


def test_complexion_zero_strength_is_exact_and_can_disable_shading():
    pixels = np.full((4, 4, 4), (45, 90, 120, 81), dtype=np.uint8)
    image = Image.fromarray(pixels, "RGBA")
    regions = [{"x": 0, "y": 0, "width": 4, "height": 4, "locked": False}]
    try:
        unchanged = apply_complexion_tone(
            image, regions, [0], (200, 120, 90), strength=0,
        )
        flat = apply_complexion_tone(
            image, regions, [0], (200, 120, 90), preserve_shading=False,
        )
        try:
            np.testing.assert_array_equal(np.asarray(unchanged), pixels)
            assert np.asarray(flat)[1, 1, :3].tolist() == [200, 120, 90]
            assert np.asarray(flat)[1, 1, 3] == 81
        finally:
            unchanged.close()
            flat.close()
    finally:
        image.close()


@pytest.mark.parametrize(
    ("regions", "indices", "color", "controls"),
    [
        ([{"x": 0}], [0], (1, 2, 3), {}),
        ([{"x": 0}], [], (1, 2, 3), {}),
        ([{"x": 0}], [0], (1, 2, 3), {"strength": 101}),
        ([{"x": 0}], [0], (1, 2, 3), {"preserve_shading": 1}),
        ([{"x": 0}], [1], (1, 2, 3), {}),
        ([{"x": 0, "y": 0, "width": 2, "height": 2, "locked": True}],
         [0], (1, 2, 3), {}),
    ],
)
def test_complexion_rejects_invalid_selection_and_controls(
        regions, indices, color, controls):
    image = Image.new("RGBA", (2, 2), (10, 20, 30, 255))
    try:
        with pytest.raises(ValueError):
            apply_complexion_tone(image, regions, indices, color, **controls)
    finally:
        image.close()
