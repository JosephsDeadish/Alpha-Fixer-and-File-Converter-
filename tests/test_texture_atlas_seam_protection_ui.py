from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from src.core.settings_manager import SettingsManager
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def atlas_builder(app, tmp_path):
    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "settings.ini"),
    ):
        settings = SettingsManager()
    builder = TextureAtlasBuilder(settings)
    builder._recovery_path = tmp_path / "recovery.atlas.json"
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    for y in range(pixels.shape[0]):
        for x in range(pixels.shape[1]):
            pixels[y, x] = (x * 17, y * 23, (x + y) * 11, 173)
    builder._load_atlas(
        str(tmp_path / "source.png"), Image.fromarray(pixels, "RGBA")
    )
    try:
        yield builder
    finally:
        builder.close()
        sip.delete(builder)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def _set_regions(builder, regions, selected=0):
    builder._regions = regions
    builder._selected = selected
    builder._refresh_region_list()
    builder._refresh_canvas()
    builder._reset_history()


def _pixels(image):
    return np.asarray(image).copy()

def test_seam_actions_follow_image_pair_queue_and_wrap_prerequisites(atlas_builder):
    builder = atlas_builder
    assert builder._btn_correct_wrap.isEnabled()
    assert not builder._btn_blend_pair.isEnabled()
    assert not builder._btn_queue_link.isEnabled()
    assert not builder._btn_blend_links.isEnabled()
    _set_regions(builder, [
        {"name": "one", "x": 0, "y": 0, "width": 3, "height": 3},
        {"name": "two", "x": 5, "y": 0, "width": 3, "height": 3, "locked": True},
    ])
    builder._linked_first_region.setCurrentIndex(builder._linked_first_region.findData(0))
    builder._linked_second_region.setCurrentIndex(builder._linked_second_region.findData(1))
    assert not builder._btn_queue_link.isEnabled()
    builder._regions[1]["locked"] = False
    builder._refresh_region_list()
    builder._linked_first_region.setCurrentIndex(builder._linked_first_region.findData(0))
    builder._linked_second_region.setCurrentIndex(builder._linked_second_region.findData(1))
    assert builder._btn_queue_link.isEnabled()
    assert builder._btn_blend_pair.isEnabled()
    builder._btn_queue_link.click()
    assert builder._btn_blend_links.isEnabled()
    assert builder._btn_clear_links.isEnabled()
    assert not builder._btn_remove_link.isEnabled()
    builder._seam_link_list.setCurrentRow(0)
    assert builder._btn_remove_link.isEnabled()
    builder._btn_clear_links.click()
    assert not builder._btn_blend_links.isEnabled()
    builder._wrap_horizontal.setChecked(False)
    builder._wrap_vertical.setChecked(False)
    assert not builder._btn_correct_wrap.isEnabled()
    builder._wrap_vertical.setChecked(True)
    assert builder._btn_correct_wrap.isEnabled()


def test_wrap_correction_protects_every_locked_shape_and_undoes(atlas_builder):
    builder = atlas_builder
    _set_regions(builder, [
        {"name": "active", "x": 3, "y": 3, "width": 2, "height": 2,
         "locked": False},
        {
            "name": "masked lock", "x": 0, "y": 0, "width": 2, "height": 4,
            "locked": True,
            "mask_runs": [[0, 0, 2], [1, 0, 2], [2, 1, 2], [3, 0, 1]],
        },
        {"name": "overlapping lock", "x": 1, "y": 1, "width": 2, "height": 3,
         "locked": True},
        {"name": "right-edge lock", "x": 11, "y": 0, "width": 1, "height": 2,
         "locked": True},
    ])
    builder._wrap_horizontal.setChecked(True)
    builder._wrap_vertical.setChecked(False)
    builder._seam_width.setValue(2)
    builder._seam_strength.setValue(100)
    before = _pixels(builder._working_image)

    builder._correct_seams()

    corrected = _pixels(builder._working_image)
    protected = np.zeros(before.shape[:2], dtype=bool)
    protected[0:2, 0:2] = True
    protected[1:4, 1:3] = True
    protected[0:2, 11:12] = True
    np.testing.assert_array_equal(corrected[protected], before[protected])
    assert not np.array_equal(corrected[2, 0, :3], before[2, 0, :3])
    assert not np.array_equal(corrected[5, 0, :3], before[5, 0, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])

    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)


def test_wrap_protects_contours_without_selection_and_restores_preview(atlas_builder):
    builder = atlas_builder
    _set_regions(builder, [{
        "name": "contour lock", "x": 0, "y": 0, "width": 2, "height": 4,
        "locked": True,
        "contours": [
            [[0, 0], [2, 0], [2, 4], [0, 4]],
            [[0, 1], [1, 1], [1, 2], [0, 2]],
        ],
    }], selected=-1)
    builder._wrap_horizontal.setChecked(True)
    builder._wrap_vertical.setChecked(True)
    builder._seam_width.setValue(1)
    builder._seam_strength.setValue(100)
    before = _pixels(builder._working_image)
    builder._show_tiling_preview()
    assert builder._preview_kind == "tiling"

    builder._correct_seams()

    corrected = _pixels(builder._working_image)
    np.testing.assert_array_equal(corrected[0, 0], before[0, 0])
    np.testing.assert_array_equal(corrected[1, 1], before[1, 1])
    assert not np.array_equal(corrected[1, 0, :3], before[1, 0, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])
    assert builder._preview_kind is None
    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)
    builder.redo()
    np.testing.assert_array_equal(_pixels(builder._working_image), corrected)


@pytest.mark.parametrize("queued", [False, True], ids=["single-pair", "queued-pair"])
def test_paired_edge_correction_protects_overlapping_locks_and_mask_holes(
        atlas_builder, queued):
    builder = atlas_builder
    _set_regions(builder, [
        {"name": "left endpoint", "x": 1, "y": 2, "width": 3, "height": 4,
         "locked": False},
        {"name": "right endpoint", "x": 8, "y": 2, "width": 3, "height": 4,
         "locked": False},
        {
            "name": "masked overlap", "x": 3, "y": 2, "width": 1, "height": 4,
            "locked": True,
            "mask_runs": [[0, 0, 1], [1, 0, 1], [3, 0, 1]],
        },
        {"name": "second overlap", "x": 3, "y": 2, "width": 1, "height": 2,
         "locked": True},
        {"name": "right endpoint lock", "x": 8, "y": 2, "width": 1, "height": 4,
         "locked": True},
    ])
    builder._seam_width.setValue(1)
    builder._seam_strength.setValue(100)
    builder._linked_first_region.setCurrentIndex(
        builder._linked_first_region.findData(0)
    )
    builder._linked_first_edge.setCurrentIndex(
        builder._linked_first_edge.findData("right")
    )
    builder._linked_second_region.setCurrentIndex(
        builder._linked_second_region.findData(1)
    )
    builder._linked_second_edge.setCurrentIndex(
        builder._linked_second_edge.findData("left")
    )
    before = _pixels(builder._working_image)

    if queued:
        builder._seam_links = [(0, "right", 1, "left", False)]
        builder._blend_queued_seam_links()
    else:
        builder._correct_linked_region_edges()

    corrected = _pixels(builder._working_image)
    locked_positions = [(3, 2), (3, 3), (3, 5),
                        (8, 2), (8, 3), (8, 4), (8, 5)]
    for x, y in locked_positions:
        np.testing.assert_array_equal(corrected[y, x], before[y, x])
    assert not np.array_equal(corrected[4, 3, :3], before[4, 3, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])

    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)
