from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from src.core.settings_manager import SettingsManager
from src.ui.selective_alpha_tool import SelectiveAlphaCanvas, SelectiveAlphaTool


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def canvas(app, tmp_path):
    widget = SelectiveAlphaCanvas()
    path = tmp_path / "image.png"
    Image.new("RGBA", (5, 5)).save(path)
    assert widget.load_image(str(path))
    yield widget
    widget.unload_image()
    widget.close()


@pytest.mark.parametrize(("sizing", "expected"), [
    ("stretch", [[1, 1, 2, 3, 3], [1, 1, 2, 3, 3],
                 [4, 4, 5, 6, 6], [4, 4, 5, 6, 6], [4, 4, 5, 6, 6]]),
    ("fit", [[0, 0, 0, 0, 0], [1, 1, 2, 3, 3], [4, 4, 5, 6, 6],
             [4, 4, 5, 6, 6], [0, 0, 0, 0, 0]]),
    ("fill", [[1, 1, 2, 2, 3], [1, 1, 2, 2, 3], [4, 4, 5, 5, 6],
              [4, 4, 5, 5, 6], [4, 4, 5, 5, 6]]),
    ("center", [[0, 0, 0, 0, 0], [0, 1, 2, 3, 0], [0, 4, 5, 6, 0],
                [0, 0, 0, 0, 0], [0, 0, 0, 0, 0]]),
])
def test_landscape_modes_and_no_mutation(canvas, sizing, expected):
    source = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint8)
    original = source.copy()
    result = canvas._prepare_mask(source, sizing=sizing)
    np.testing.assert_array_equal(result, expected)
    result[0, 0] = 99
    np.testing.assert_array_equal(source, original)


def test_portrait_fit_and_fill_and_center_crop(canvas):
    source = np.array([[1, 2], [3, 4], [5, 6]], dtype=np.uint8)
    np.testing.assert_array_equal(canvas._prepare_mask(source, sizing="fit"),
        [[0, 1, 2, 2, 0], [0, 1, 2, 2, 0], [0, 3, 4, 4, 0],
         [0, 5, 6, 6, 0], [0, 5, 6, 6, 0]])
    np.testing.assert_array_equal(canvas._prepare_mask(source, sizing="fill"),
        [[1, 1, 2, 2, 2], [1, 1, 2, 2, 2], [3, 3, 4, 4, 4],
         [3, 3, 4, 4, 4], [5, 5, 6, 6, 6]])
    large = np.arange(48, dtype=np.uint8).reshape(6, 8)
    np.testing.assert_array_equal(canvas._prepare_mask(large, sizing="center"), large[:5, 1:6])


def test_same_size_and_extreme_fill_are_detached_and_bounded(canvas):
    source = np.arange(25, dtype=np.uint8).reshape(5, 5)
    for mode in ("stretch", "fit", "fill", "center"):
        result = canvas._prepare_mask(source, sizing=mode)
        np.testing.assert_array_equal(result, source)
        assert not np.shares_memory(result, source)
    canvas._img_w, canvas._img_h = 8192, 1
    narrow = np.ones((8192, 1), dtype=bool)
    with patch.object(Image.Image, "resize", side_effect=AssertionError("unbounded resize")):
        result = canvas._prepare_mask(narrow, sizing="fill")
    np.testing.assert_array_equal(result, np.ones((1, 8192), dtype=np.uint8))


@pytest.mark.parametrize("transpose", [False, True])
@pytest.mark.parametrize(("mode", "sample"), [("fit", 17), ("center", 99)])
def test_extreme_fit_and_center_preserve_categories(canvas, transpose, mode, sample):
    source = np.full((8192, 1), 17, dtype=np.uint8)
    source[4095, 0] = 99
    expected = np.zeros((1, 8192), dtype=np.uint8)
    expected[0, 4095] = sample
    if transpose:
        source, expected = source.T, expected.T
    canvas._img_h, canvas._img_w = expected.shape
    np.testing.assert_array_equal(canvas._prepare_mask(source, sizing=mode), expected)


def test_invalid_layout_is_atomic(canvas):
    assert canvas.set_mask_from_array(0, np.ones((5, 5), dtype=np.uint8))
    before = canvas.get_all_masks()
    history = len(canvas._undo_stack)
    assert not canvas.set_all_masks([np.ones((2, 2)), np.array([[np.nan]])], sizing="fit")
    assert len(canvas._undo_stack) == history
    for old, new in zip(before, canvas.get_all_masks()):
        np.testing.assert_array_equal(old, new)


def test_clipboard_slot_layout_and_shared_wiring(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path", return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        painter = SelectiveAlphaTool(settings)
        try:
            path = tmp_path / "image.png"
            Image.new("RGBA", (5, 5)).save(path)
            assert painter._canvas.load_image(str(path))
            c = painter._canvas
            c.set_zone_alpha_label(0, 77)
            source = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint8)
            painter._mask_clipboard = source.copy()
            painter._ze_paste_btn.setEnabled(True)
            combo = painter._paste_sizing_combo
            assert combo.currentData() == "stretch"
            assert combo.accessibleName() and combo.accessibleDescription()
            combo.setCurrentIndex(combo.findData("center"))
            painter._ze_paste_btn.click()
            expected = c._prepare_mask(source, sizing="center")
            np.testing.assert_array_equal(c._masks[0], expected)
            assert c._zone_alphas[0] == 77
            c.undo_mask()
            assert not c._masks[0].any()
            combo.setCurrentIndex(combo.findData("fit"))
            c.redo_mask()
            np.testing.assert_array_equal(c._masks[0], expected)
            painter._mask_slots[0] = source.copy()
            painter._on_slot_selected(0)
            painter._btn_slot_paste.click()
            np.testing.assert_array_equal(c._masks[0], c._prepare_mask(source, sizing="fit"))
            painter._az_slots[0] = [source.copy()]
            painter._az_slot_alphas[0] = {0: 123}
            painter._on_az_slot_selected(0)
            combo.setCurrentIndex(combo.findData("center"))
            before = c._masks[0].copy()
            painter._btn_paste_all_zones.click()
            np.testing.assert_array_equal(c._masks[0], expected)
            assert c._zone_alphas[0] == 123
            combo.setCurrentIndex(combo.findData("fill"))
            c.undo_mask()
            np.testing.assert_array_equal(c._masks[0], before)
            assert c._zone_alphas[0] == 77
            c.redo_mask()
            np.testing.assert_array_equal(c._masks[0], expected)
            assert c._zone_alphas[0] == 123
            shared = np.array([[1, 0, 0], [0, 0, 1]], dtype=bool)
            shared_fill = [[1, 1, 0, 0, 0], [1, 1, 0, 0, 0],
                           [0, 0, 0, 0, 1], [0, 0, 0, 0, 1],
                           [0, 0, 0, 0, 1]]
            painter.receive_shared_zones([(45, shared)])
            painter._on_import_shared_zones()
            np.testing.assert_array_equal(c._masks[0], shared_fill)
            assert c._zone_alphas[0] == 45
            c.undo_mask()
            np.testing.assert_array_equal(c._masks[0], expected)
            assert c._zone_alphas[0] == 123
            painter._on_paste_zone_from_alpha()
            np.testing.assert_array_equal(c._masks[0], shared_fill)
            assert c._zone_alphas[0] == 123
            # Non-paste callers retain the historical stretch default.
            assert c.set_all_masks([source])
            np.testing.assert_array_equal(c._masks[0], c._prepare_mask(source, sizing="stretch"))
        finally:
            painter.close()
            settings.sync()
