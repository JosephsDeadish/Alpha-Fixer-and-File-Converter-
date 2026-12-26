"""Simple atlas preview and Texture Atlas Builder handoff."""
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.ui.alpha_tool import AlphaFixerTab
from src.ui.preview_pane import _pil_to_qimage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
    yield manager
    manager.sync()
    sip.delete(manager._qs)


@pytest.fixture
def alpha(app, settings):
    widget = AlphaFixerTab(PresetManager(settings), settings)
    yield widget
    widget._preview_debounce.stop()
    widget._stop_preview_loader()
    widget.close()
    sip.delete(widget)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def grid_image():
    data = np.zeros((22, 32, 4), dtype=np.uint8)
    for y, x in ((2, 2), (2, 12), (12, 2), (12, 12)):
        data[y:y + 8, x:x + 8] = (30, 60, 90, 255)
    return Image.fromarray(data, "RGBA")


def test_toggle_overlays_detected_boundaries_without_changing_raw_images(alpha):
    with grid_image() as image:
        raw = _pil_to_qimage(image)
    alpha._on_compare_ready(raw, raw)
    raw_before = alpha._compare.before_image().copy()
    original_display = alpha._compare._pix_before.toImage()
    alpha._atlas_detect_check.setChecked(True)
    assert alpha._atlas_cells == [
        (2, 2, 8, 8), (12, 2, 8, 8), (2, 12, 8, 8), (12, 12, 8, 8)
    ]
    assert alpha._compare._pix_before.toImage() != original_display
    assert alpha._compare._pix_after.toImage() != original_display
    assert alpha._compare.before_image() == raw_before
    alpha._atlas_detect_check.setChecked(False)
    assert alpha._atlas_cells == []
    assert alpha._compare._pix_before.toImage() == original_display
    assert alpha._compare._pix_after.toImage() == original_display
    assert not hasattr(alpha, "_atlas_edit_toggle")
    assert not hasattr(alpha, "_atlas_tuning_widget")


def test_enabled_overlay_recomputes_for_new_image_and_reports_failure(alpha):
    with grid_image() as image:
        raw = _pil_to_qimage(image)
    alpha._on_compare_ready(raw, raw)
    alpha._atlas_detect_check.setChecked(True)
    with patch("src.core.texture_atlas.detect_regions", side_effect=ValueError("broken")):
        alpha._on_compare_ready(raw, raw)
    assert alpha._atlas_error
    assert alpha._atlas_cells == []
    assert "failed" in alpha._preview_helper_lbl.text()
    alpha._on_compare_ready(raw, raw)
    assert not alpha._atlas_error
    assert len(alpha._atlas_cells) == 4


def test_show_atlas_uses_shared_detector_for_holey_alpha_islands(alpha):
    pixels = np.zeros((12, 12, 4), dtype=np.uint8)
    pixels[1:11, 1:11] = (40, 80, 120, 200)
    pixels[4:8, 4:8, 3] = 0
    with Image.fromarray(pixels, "RGBA") as image:
        raw = _pil_to_qimage(image)
    alpha._on_compare_ready(raw, raw)
    alpha._atlas_detect_check.setChecked(True)

    assert len(alpha._atlas_regions) == 1
    region = alpha._atlas_regions[0]
    assert region["mask_runs"]
    assert (region["x"], region["y"], region["width"], region["height"]) == (
        1, 1, 10, 10,
    )
    alpha._atlas_detect_check.setChecked(False)
    assert alpha._atlas_regions == []


def test_old_preference_is_loaded_and_preserved(app, settings):
    settings.set("alpha_preview_detect_atlas", True)
    settings.set("unrelated_saved_data", "keep me")
    widget = AlphaFixerTab(PresetManager(settings), settings)
    try:
        assert widget._atlas_detect_check.isChecked()
        with grid_image() as image:
            raw = _pil_to_qimage(image)
        widget._on_compare_ready(raw, raw)
        assert len(widget._atlas_cells) == 4
        widget._atlas_detect_check.setChecked(False)
        assert settings.get("alpha_preview_detect_atlas", True) is False
        assert settings.get("unrelated_saved_data") == "keep me"
    finally:
        widget.close()
        sip.delete(widget)
        app.processEvents()
    settings.sync()
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=settings._qs.fileName()):
        reopened = SettingsManager()
    try:
        assert reopened.get("alpha_preview_detect_atlas", True) is False
        assert reopened.get("unrelated_saved_data") == "keep me"
    finally:
        sip.delete(reopened._qs)


def test_open_current_texture_in_real_builder(app, settings, tmp_path):
    from src.ui.main_window import MainWindow

    first, second = tmp_path / "first.png", tmp_path / "second.png"
    Image.new("RGBA", (12, 10), (200, 1, 2, 255)).save(first)
    Image.new("RGBA", (16, 8), (3, 4, 200, 128)).save(second)
    window = MainWindow(settings)
    alpha = window._alpha_tab
    builder = window._texture_atlas_tab
    try:
        assert not alpha._btn_open_atlas_builder.isEnabled()
        alpha._file_list.addItem(str(first))
        alpha._file_list.addItem(str(second))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        alpha._file_list.setCurrentRow(1)
        alpha._preview_debounce.stop()
        assert alpha._btn_open_atlas_builder.isEnabled()
        # Open the selected source even while its asynchronous preview is pending.
        alpha._btn_open_atlas_builder.click()
        assert window._tabs.currentWidget() is builder
        assert builder._source_path == str(second)
        assert builder._source_image.size == (16, 8)
        assert builder._source_image.getpixel((0, 0)) == (3, 4, 200, 128)
        assert alpha._preview_path == str(second)

        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            alpha._btn_open_atlas_builder.click()
        assert builder._source_path == str(second)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            alpha._btn_open_atlas_builder.click()
        assert builder._source_path == str(first)
        assert builder._source_image.getpixel((0, 0)) == (200, 1, 2, 255)
        alpha._file_list.clear()
        assert not alpha._btn_open_atlas_builder.isEnabled()
    finally:
        alpha._preview_debounce.stop()
        alpha._stop_preview_loader()
        window.close()
        sip.delete(window)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_open_failure_does_not_replace_builder(app, settings, tmp_path):
    from src.ui.main_window import MainWindow

    source = tmp_path / "gone.png"
    Image.new("RGBA", (8, 8)).save(source)
    window = MainWindow(settings)
    alpha = window._alpha_tab
    try:
        alpha._file_list.addItem(str(source))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        source.unlink()
        alpha._btn_open_atlas_builder.click()
        assert window._texture_atlas_tab._source_image is None
        assert window._tabs.currentWidget() is alpha
        assert "could not open" in alpha._status_lbl.text().lower()
    finally:
        window.close()
        sip.delete(window)
        app.processEvents()


def test_open_transfers_displayed_regions_including_duplicates(app, settings, tmp_path):
    from src.ui.main_window import MainWindow

    source = tmp_path / "atlas.png"
    with grid_image() as image:
        image.save(source)
        raw = _pil_to_qimage(image)
    window = MainWindow(settings)
    alpha = window._alpha_tab
    builder = window._texture_atlas_tab
    rectangles = [(2, 2, 8, 8), (3, 3, 6, 6), (3, 3, 6, 6)]
    try:
        alpha._file_list.addItem(str(source))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        alpha._on_compare_ready(raw, raw)
        detected_regions = [
            {"name": "Region 1", "group": "", "locked": False,
             "x": 2, "y": 2, "width": 8, "height": 8},
            {"name": "Region 2", "group": "", "locked": False,
             "x": 3, "y": 3, "width": 6, "height": 6},
            {"name": "Island 3", "group": "", "locked": False,
             "x": 3, "y": 3, "width": 6, "height": 6,
             "mask_runs": [[0, 0, 6], [1, 0, 6]]},
        ]
        with patch("src.core.texture_atlas.detect_regions",
                   return_value=detected_regions) as detect:
            alpha._atlas_detect_check.setChecked(True)
            Image.new("RGBA", (8, 8)).save(source)
            alpha._btn_open_atlas_builder.click()
            assert detect.call_count == 1
        assert [(r["x"], r["y"], r["width"], r["height"])
                for r in builder._regions] == rectangles
        assert builder._regions == detected_regions
        assert builder._region_list.count() == 3
        assert builder._source_path == str(source)
        assert builder._source_image.size == (32, 22)
        assert builder._autosave_timer.isActive()
        builder.undo()
        assert builder._regions == []
        builder.redo()
        assert len(builder._regions) == 3
    finally:
        builder._autosave_timer.stop()
        window.close()
        sip.delete(window)
        app.processEvents()


def test_open_transfers_adjusted_preview_without_changing_source(app, settings, tmp_path):
    from src.ui.main_window import MainWindow

    source = tmp_path / "atlas.png"
    original = Image.new("RGBA", (3, 2), (10, 20, 30, 255))
    original.save(source)
    before = _pil_to_qimage(original)
    adjusted = Image.new("RGBA", (3, 2))
    adjusted.putdata([
        (100, 110, 120, 0), (1, 2, 3, 64), (4, 5, 6, 128),
        (7, 8, 9, 255), (40, 50, 60, 33), (70, 80, 90, 200),
    ])
    after = _pil_to_qimage(adjusted)
    before_snapshot, after_snapshot = before.copy(), after.copy()
    window = MainWindow(settings)
    alpha = window._alpha_tab
    builder = window._texture_atlas_tab
    try:
        alpha._file_list.addItem(str(source))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        alpha._on_compare_ready(before, after)
        with patch("src.core.alpha_processor.load_image", side_effect=AssertionError("reloaded")):
            alpha._btn_open_atlas_builder.click()
        assert window._tabs.currentWidget() is builder
        assert builder._source_path == str(source)
        assert builder._source_image.mode == "RGBA"
        assert builder._source_image.size == adjusted.size
        assert builder._source_image.tobytes() == adjusted.tobytes()
        assert builder._working_image.tobytes() == adjusted.tobytes()
        builder._working_image.putpixel((0, 0), (0, 0, 0, 0))
        assert builder._source_image.tobytes() == adjusted.tobytes()
        assert alpha._compare.after_image() == after_snapshot
        assert alpha._compare.before_image() == before_snapshot
        with Image.open(source) as saved:
            assert saved.tobytes() == original.tobytes()
    finally:
        original.close()
        adjusted.close()
        window.close()
        sip.delete(window)
        app.processEvents()


def test_mismatched_preview_dimensions_do_not_import_stale_regions(app, settings, tmp_path):
    from src.ui.main_window import MainWindow

    source = tmp_path / "atlas.png"
    with grid_image() as image:
        image.save(source)
        raw = _pil_to_qimage(image)
    window = MainWindow(settings)
    alpha = window._alpha_tab
    try:
        alpha._file_list.addItem(str(source))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        alpha._on_compare_ready(raw, raw)
        alpha._atlas_detect_check.setChecked(True)
        with Image.new("RGBA", (8, 8)) as mismatched:
            alpha._compare.store_raw_images(raw, _pil_to_qimage(mismatched))
        alpha._btn_open_atlas_builder.click()
        assert window._texture_atlas_tab._source_image is None
        assert "dimensions changed" in alpha._status_lbl.text()
    finally:
        window.close()
        sip.delete(window)
        app.processEvents()


@pytest.mark.parametrize("with_preview", [False, True])
def test_open_respects_pixel_limit_without_replacing_workspace(
    app, settings, tmp_path, monkeypatch, with_preview,
):
    from src.ui.main_window import MainWindow

    source = tmp_path / "atlas.png"
    with Image.new("RGBA", (8, 8), (1, 2, 3, 4)) as image:
        image.save(source)
        raw = _pil_to_qimage(image)
    window = MainWindow(settings)
    alpha = window._alpha_tab
    builder = window._texture_atlas_tab
    try:
        with Image.new("RGBA", (2, 2), (9, 8, 7, 6)) as existing:
            builder._load_atlas("existing.png", existing)
        alpha._file_list.addItem(str(source))
        alpha._file_list.setCurrentRow(0)
        alpha._preview_debounce.stop()
        if with_preview:
            alpha._on_compare_ready(raw, raw)
        monkeypatch.setattr("src.core.texture_atlas.MAX_ATLAS_PIXELS", 63)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            alpha._btn_open_atlas_builder.click()
        assert builder._source_path == "existing.png"
        assert builder._working_image.getpixel((0, 0)) == (9, 8, 7, 6)
        assert "pixel working limit" in alpha._status_lbl.text()
    finally:
        window.close()
        sip.delete(window)
        app.processEvents()
