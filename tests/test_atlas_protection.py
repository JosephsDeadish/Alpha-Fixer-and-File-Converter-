import numpy as np
from PIL import Image
import pytest

from src.core import atlas_protection
from src.core.atlas_protection import build_locked_region_mask


def test_locked_shapes_union_preserves_holes_and_overlaps():
    regions = [
        {"x": 0, "y": 0, "width": 3, "height": 2, "locked": True},
        {"x": 3, "y": 0, "width": 3, "height": 3, "locked": True,
         "points": [[0, 0], [2, 0], [0, 2]]},
        {"x": 0, "y": 3, "width": 3, "height": 3, "locked": True,
         "mask_runs": [[0, 0, 3], [1, 0, 1], [1, 2, 3], [2, 0, 3]]},
        {"x": 5, "y": 3, "width": 4, "height": 4, "locked": True,
         "contours": [
             [[0, 0], [4, 0], [4, 4], [0, 4]],
             [[1, 1], [3, 1], [3, 3], [1, 3]],
         ]},
        {"x": 6, "y": 4, "width": 1, "height": 1, "locked": True},
        {"x": 1, "y": 4, "width": 1, "height": 1, "locked": False},
    ]
    mask = build_locked_region_mask((10, 8), regions)
    try:
        expected = np.zeros((8, 10), dtype=np.uint8)
        expected[0:2, 0:3] = 255
        expected[0, 3:6] = 255
        expected[1, 3:5] = 255
        expected[2, 3] = 255
        expected[3, 0:3] = expected[5, 0:3] = 255
        expected[4, 0] = expected[4, 2] = 255
        expected[3:7, 5:9] = 255
        expected[4:6, 6:8] = 0
        expected[4, 6] = 255
        assert mask.mode == "L"
        np.testing.assert_array_equal(np.asarray(mask), expected)
    finally:
        mask.close()


def test_no_locked_regions_returns_empty_mask():
    mask = build_locked_region_mask((2, 3), [
        {"x": 0, "y": 0, "width": 2, "height": 3, "locked": False},
    ])
    try:
        assert mask.getbbox() is None
    finally:
        mask.close()


@pytest.mark.parametrize("size,regions", [
    ((0, 3), []),
    ((True, 3), []),
    ((2, 3), [{}] * 4097),
    ((2, 3), [{"x": 1, "y": 0, "width": 2, "height": 3, "locked": True}]),
    ((2, 3), [{"x": 0, "y": 0, "width": 2, "height": 3, "locked": True,
               "mask_runs": [[0, 0, 3]]}]),
    ((2, 3), [{"x": 0, "y": 0, "width": 2, "height": 3, "locked": True,
               "points": [[0, 0], [1, 0], [0, 1]], "mask_runs": []}]),
])
def test_invalid_input_is_rejected(size, regions):
    with pytest.raises(ValueError):
        build_locked_region_mask(size, regions)


def test_overlapping_locked_area_is_bounded(monkeypatch):
    monkeypatch.setattr("src.core.atlas_protection.MAX_ATLAS_PIXELS", 8)
    region = {"x": 0, "y": 0, "width": 2, "height": 2, "locked": True}
    with pytest.raises(ValueError, match="working limit"):
        build_locked_region_mask((2, 2), [region, region, region])


def test_temporary_masks_close_after_compositing_error(monkeypatch):
    output = Image.new("L", (2, 2))
    shape = Image.new("RGB", (1, 1))
    monkeypatch.setattr(atlas_protection.Image, "new", lambda *_args, **_kwargs: output)
    monkeypatch.setattr(atlas_protection, "_region_shape_mask", lambda *_args: shape)
    region = {"x": 1, "y": 1, "width": 1, "height": 1, "locked": True}
    with pytest.raises(ValueError):
        build_locked_region_mask((2, 2), [region])
    with pytest.raises(ValueError, match="closed"):
        output.getpixel((0, 0))
    with pytest.raises(ValueError, match="closed"):
        shape.getpixel((0, 0))
