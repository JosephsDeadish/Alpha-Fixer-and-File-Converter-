import time
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from src.core.alpha_processor import apply_alpha_preset, apply_manual_alpha
from src.core.presets import AlphaPreset, PresetManager
from src.core.settings_manager import SettingsManager
from src.core.worker import AlphaWorker
from src.ui.alpha_tool import AlphaFixerTab, _AlphaPreviewLoader
from src.ui.preview_pane import _pil_to_qimage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pixels():
    return np.array([[[10, 240, 100, a] for a in (0, 64, 128, 255)]],
                    dtype=np.uint8)


def qimage_pixels(image):
    return np.array([[image.pixelColor(x, y).getRgb()
                      for x in range(image.width())]
                     for y in range(image.height())], dtype=np.uint8)


@pytest.mark.parametrize("use_preset", [False, True])
@pytest.mark.parametrize("threshold", [0, 128, 255])
def test_binary_cut_boundaries_preview_stats_and_export(app, tmp_path, use_preset, threshold):
    source = tmp_path / "source.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    params = {"binary_cut": True, "threshold": threshold}
    preset = AlphaPreset("cut", "", **params) if use_preset else None
    manual = {} if use_preset else params.copy()
    manual["rgb"] = {"r": -30, "g": 30, "b": 7, "a": -10}
    expected = pixels()
    expected[:, :, :3] = (0, 255, 107)
    expected[:, :, 3] = np.where(pixels()[:, :, 3] >= threshold, 245, 0)

    loader = _AlphaPreviewLoader(str(source), preset=preset, manual_params=manual)
    previews, stats, failures = [], [], []
    loader.preview_ready.connect(lambda before, after: previews.append((before, after)))
    loader.stats_ready.connect(lambda before, after: stats.append((before, after)))
    loader.failed.connect(failures.append)
    loader.run()
    assert not failures
    assert len(previews) == len(stats) == 1
    np.testing.assert_array_equal(qimage_pixels(previews[0][0]), pixels())
    np.testing.assert_array_equal(qimage_pixels(previews[0][1]), expected)
    def expected_stats(values):
        counts = [values.count(value) for value in range(256)]
        transparent, opaque = counts[0], counts[255]
        partial = len(values) - transparent - opaque
        return {
            "min": min(values), "max": max(values),
            "mean": sum(values) / len(values),
            "percent_nonzero": round((len(values) - transparent) / len(values) * 100, 1),
            "histogram": counts,
            "transparent_count": transparent,
            "transparent_percent": round(transparent / len(values) * 100, 1),
            "partial_count": partial,
            "partial_percent": round(partial / len(values) * 100, 1),
            "opaque_count": opaque,
            "opaque_percent": round(opaque / len(values) * 100, 1),
        }

    assert stats[0][0] == expected_stats([0, 64, 128, 255])
    assert stats[0][1] == expected_stats(expected[:, :, 3].ravel().tolist())

    worker = AlphaWorker([str(source)], preset=preset, manual_params=manual,
                         output_dir=str(tmp_path / "export"), suffix="_fixed")
    results = []
    worker.file_done.connect(lambda path, ok, message: results.append(ok))
    worker.run()
    assert results == [True]
    with Image.open(tmp_path / "export" / "source_fixed.png") as exported:
        np.testing.assert_array_equal(np.array(exported), expected)
    sip.delete(loader)
    sip.delete(worker)


@pytest.mark.parametrize("use_preset", [False, True])
def test_zero_binary_threshold_uniform_and_varied_alpha(use_preset):
    for alphas in ((0,), (64,), (255,), (0, 64, 128, 255)):
        data = np.array([[[20, 40, 60, a] for a in alphas]], dtype=np.uint8)
        with Image.fromarray(data, "RGBA") as image:
            if use_preset:
                result = apply_alpha_preset(image, AlphaPreset("cut", "", binary_cut=True))
            else:
                result = apply_manual_alpha(image, binary_cut=True)
            with result:
                expected = data.copy()
                expected[:, :, 3] = 255
                np.testing.assert_array_equal(np.array(result), expected)


@pytest.mark.parametrize("use_preset", [False, True])
@pytest.mark.parametrize("params, expected_alpha", [
    ({"clamp_min": 128, "clamp_max": 128}, [128, 128, 128, 128]),
    ({"clamp_min": 128, "clamp_max": 0}, [0, 32, 64, 128]),
    ({"invert": True}, [255, 191, 127, 0]),
    ({"threshold": 128, "clamp_max": 100}, [0, 100, 128, 255]),
])
def test_manual_and_preset_range_preview_export_parity(app, tmp_path, use_preset,
                                                     params, expected_alpha):
    source = tmp_path / "range.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    preset = AlphaPreset("range", "", **params) if use_preset else None
    manual = None if use_preset else params
    expected = pixels()
    expected[:, :, 3] = expected_alpha
    loader = _AlphaPreviewLoader(str(source), preset=preset, manual_params=manual)
    previews, stats, failures = [], [], []
    loader.preview_ready.connect(lambda before, after: previews.append(after))
    loader.stats_ready.connect(lambda before, after: stats.append(after))
    loader.failed.connect(failures.append)
    loader.run()
    assert not failures
    assert len(previews) == len(stats) == 1
    np.testing.assert_array_equal(qimage_pixels(previews[0]), expected)
    with Image.fromarray(expected, "RGBA") as image:
        assert stats[0] == _AlphaPreviewLoader._alpha_stats(image)
    worker = AlphaWorker([str(source)], preset=preset, manual_params=manual,
                         output_dir=str(tmp_path / "export"), suffix="_fixed")
    results = []
    worker.file_done.connect(lambda path, ok, message: results.append(ok))
    worker.run()
    assert results == [True]
    with Image.open(tmp_path / "export" / "range_fixed.png") as exported:
        np.testing.assert_array_equal(np.array(exported), expected)
    sip.delete(loader)
    sip.delete(worker)


@pytest.fixture
def alpha(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
        widget = AlphaFixerTab(PresetManager(manager), manager)
        yield widget, manager
        widget._preview_debounce.stop()
        loaders = tuple(widget._retired_preview_loaders) + (
            (widget._preview_loader,) if widget._preview_loader else ()
        )
        for loader in loaders:
            loader.stop()
            assert loader.wait(2000)
        widget._stop_preview_loader()
        app.processEvents()
        widget.close()
        sip.delete(widget)
        manager.sync()
        sip.delete(manager._qs)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def wait_for_preview(widget, app, expected):
    for _ in range(200):
        app.processEvents()
        raw = widget._compare.after_image()
        if raw is not None and np.array_equal(qimage_pixels(raw), expected):
            if widget._after_stats_lbl.text():
                return
        QTest.qWait(10)
    pytest.fail("live preview did not reach the expected pixels/statistics")


def test_live_binary_and_rgba_controls(alpha, app, tmp_path):
    widget, _ = alpha
    source = tmp_path / "live.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    widget._advanced_toggle.setChecked(True)
    wait_for_preview(widget, app, pixels())
    widget._binary_cut_check.setChecked(True)
    expected = pixels()
    expected[:, :, 3] = 255
    wait_for_preview(widget, app, expected)
    assert "mean<br><b>255.0</b>" in widget._after_stats_lbl.text()
    widget._alpha_delta_spin.setValue(-10)
    widget._red_spin.setValue(-30)
    widget._apply_rgb_check.setChecked(True)
    expected[:, :, 0] = 0
    expected[:, :, 3] = 245
    wait_for_preview(widget, app, expected)
    assert "mean<br><b>245.0</b>" in widget._after_stats_lbl.text()
    widget._apply_rgb_check.setChecked(False)
    expected[:, :, 0] = 10
    expected[:, :, 3] = 255
    wait_for_preview(widget, app, expected)
    widget._binary_cut_check.setChecked(False)
    wait_for_preview(widget, app, pixels())


def test_color_wheel_rgba_adjustments_drive_preview_and_batch(alpha, app, tmp_path):
    widget, _ = alpha
    source = tmp_path / "wheel.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    widget._advanced_toggle.setChecked(True)
    wait_for_preview(widget, app, pixels())

    widget._rgba_mode_toggle.setChecked(True)
    selected = QColor(255, 128, 0, 255)
    with patch("src.ui.alpha_tool.QColorDialog.getColor", return_value=selected) as picker:
        widget._rgba_wheel_button.click()
    picker.assert_called_once()
    assert widget._rgba_adjustment_deltas() == {"r": 255, "g": 0, "b": -255, "a": 255}
    assert widget._rgba_wheel_button.accessibleDescription().endswith("alpha 255.")

    widget._apply_rgb_check.setChecked(True)
    expected = pixels()
    expected[:, :, 0] = 255
    expected[:, :, 2] = 0
    expected[:, :, 3] = 255
    wait_for_preview(widget, app, expected)

    widget._out_dir_edit.setText(str(tmp_path / "out"))
    widget._suffix_edit.setText("_wheel")
    captured = {}

    class Signal:
        def connect(self, _callback):
            pass

        def disconnect(self):
            pass

    class SpyWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.progress = Signal()
            self.file_done = Signal()
            self.finished = Signal()
            self.backup_manifest = Signal()
            self.output_manifest = Signal()

        def start(self):
            pass

    with patch("src.ui.alpha_tool.AlphaWorker", SpyWorker):
        widget._run()
    assert captured["manual_params"]["rgb"] == {
        "r": 255, "g": 0, "b": -255, "a": 255,
    }
    widget._spinner_timer.stop()

    widget._rgba_mode_toggle.setChecked(False)
    wait_for_preview(widget, app, pixels())
    widget._apply_rgb_check.setChecked(False)
    widget._rgba_mode_toggle.setChecked(True)
    previous = QColor(widget._rgba_wheel_color)
    with patch("src.ui.alpha_tool.QColorDialog.getColor", return_value=QColor()):
        widget._rgba_wheel_button.click()
    assert widget._rgba_wheel_color == previous


@pytest.mark.parametrize(("channel", "expected"), [
    (0, -255), (127, -2), (128, 0), (129, 2), (255, 255),
])
def test_color_wheel_channel_delta_mapping(channel, expected):
    assert AlphaFixerTab._rgba_channel_to_delta(channel) == expected


def test_rom_detection_uses_latest_paths_and_clear_cancels_pending_work(alpha, app):
    widget, _ = alpha
    with patch.object(widget, "_run_rom_detection") as detect:
        widget._detect_rom(["first"])
        widget._detect_rom(["second"])
        QTest.qWait(250)
        detect.assert_called_once_with(["second"])

        widget._detect_rom(["cleared"])
        widget._clear_files()
        QTest.qWait(250)
        detect.assert_called_once()
        assert widget._rom_detection_paths == []
        assert widget._rom_banner.isHidden()


@pytest.mark.parametrize("close_first", [False, True])
def test_pending_rom_detection_is_cancelled_when_tab_is_destroyed(app, tmp_path, close_first):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
        widget = AlphaFixerTab(PresetManager(manager), manager)
        with patch("src.core.rom_detector.detect_from_paths") as detect:
            widget._detect_rom(["pending"])
            assert widget._rom_detection_timer.isActive()
            if close_first:
                widget.close()
                assert not widget._rom_detection_timer.isActive()
            sip.delete(widget)
            QTest.qWait(250)
            detect.assert_not_called()
        manager.sync()
        sip.delete(manager._qs)
        app.processEvents()


def test_quick_alpha_ranges_update_min_max_and_manual_edits_restore_custom(alpha):
    widget, _ = alpha

    widget._quick_range_combo.setCurrentIndex(1)
    assert (widget._clamp_min_spin.value(), widget._clamp_max_spin.value()) == (0, 128)
    assert widget._build_manual_params()["clamp_max"] == 128

    widget._quick_range_combo.setCurrentIndex(2)
    assert (widget._clamp_min_spin.value(), widget._clamp_max_spin.value()) == (128, 128)

    widget._quick_range_combo.setCurrentIndex(3)
    assert (widget._clamp_min_spin.value(), widget._clamp_max_spin.value()) == (0, 64)

    widget._clamp_min_spin.setValue(24)
    assert widget._quick_range_combo.currentIndex() == 0
    assert widget._clamp_min_spin.value() == 24


@pytest.mark.parametrize(("profile_name", "expected_alpha"), [
    ("N64 Binary Alpha  (0 / 255 cut at 128)", [0, 0, 255, 255]),
    ("PS2 Normalize  (0 → 128)", [0, 32, 64, 128]),
])
def test_alpha_profile_selector_updates_controls_preview_and_batch(
        alpha, app, tmp_path, profile_name, expected_alpha):
    widget, _ = alpha
    source = tmp_path / "profile.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    profile_index = widget._alpha_profile_combo.findData(profile_name)
    assert profile_index > 0
    widget._alpha_profile_combo.setCurrentIndex(profile_index)
    assert widget._selected_alpha_preset().name == profile_name
    assert widget._binary_cut_check.isChecked() == widget._selected_alpha_preset().binary_cut
    assert widget._threshold_spin.value() == widget._selected_alpha_preset().threshold
    expected = pixels()
    expected[:, :, 3] = expected_alpha
    wait_for_preview(widget, app, expected)

    widget._suffix_edit.setText("_fixed")

    def keep_originals():
        for dialog in QApplication.topLevelWidgets():
            if isinstance(dialog, QMessageBox) and dialog.windowTitle() == "Delete Original Files?":
                button = next(
                    (candidate for candidate in dialog.buttons()
                     if candidate.text() == "Keep Originals"),
                    None,
                )
                if button:
                    button.click()
                    return
        QTimer.singleShot(10, keep_originals)

    QTimer.singleShot(0, keep_originals)
    widget._run()
    deadline = time.monotonic() + 10
    while widget._worker.isRunning() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    app.processEvents()
    assert not widget._worker.isRunning()
    assert widget._last_run_preset == profile_name
    with Image.open(tmp_path / "profile_fixed.png") as exported:
        np.testing.assert_array_equal(np.array(exported), expected)

    widget._threshold_spin.setValue(100)
    assert widget._alpha_profile_combo.currentIndex() == 0
    assert widget._selected_alpha_preset() is None


def test_alpha_heatmap_displays_transparent_pixels_without_changing_raw_preview(alpha):
    widget, _ = alpha
    with Image.fromarray(pixels()) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)
    widget._alpha_vis_check.setChecked(True)
    shown = widget._compare._pix_before.toImage()
    transparent = shown.pixelColor(0, 0)
    opaque = shown.pixelColor(3, 0)
    assert transparent.alpha() == 255
    assert transparent.red() > transparent.green()
    assert opaque.green() > opaque.red()
    assert widget._compare.before_image().pixelColor(0, 0).alpha() == 0
    widget._alpha_vis_check.setChecked(False)
    assert widget._compare._pix_before.toImage().pixelColor(0, 0).alpha() == 0


def test_atlas_detector_failure_is_distinguished_from_no_cells(alpha):
    widget, _ = alpha
    with Image.fromarray(pixels()) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)
    with patch("src.core.alpha_processor.detect_atlas_cells", side_effect=ValueError("broken")):
        widget._atlas_detect_check.setChecked(True)
    assert widget._atlas_error
    assert "atlas scan failed" in widget._preview_helper_lbl.text()
    assert not widget._preview_helper_lbl.isHidden()
    assert "failed" in widget._status_lbl.text()
    widget._atlas_detect_check.setChecked(False)
    assert not widget._atlas_error


def test_atlas_detection_and_heatmap_reapply_on_new_preview(alpha):
    widget, _ = alpha
    data = np.zeros((24, 24, 4), dtype=np.uint8)
    for y in (1, 13):
        for x in (1, 13):
            data[y:y + 10, x:x + 10] = (10, 20, 30, 255)
    with Image.fromarray(data) as image:
        raw = _pil_to_qimage(image)
    widget._atlas_detect_check.setChecked(True)
    widget._alpha_vis_check.setChecked(True)
    widget._on_compare_ready(raw, raw)
    assert widget._atlas_cells == [(1, 1, 10, 10), (13, 1, 10, 10),
                                   (1, 13, 10, 10), (13, 13, 10, 10)]
    assert "atlas boxes on (4 cells)" in widget._preview_helper_lbl.text()
    assert not widget._preview_helper_lbl.isHidden()
    assert widget._compare.before_image().pixelColor(0, 0).alpha() == 0
    assert widget._compare._pix_before.toImage().pixelColor(0, 0).alpha() > 0
    widget._atlas_detect_check.setChecked(False)
    assert widget._atlas_cells == []
    assert widget._compare._pix_before.toImage().pixelColor(0, 0).alpha() == 255


def test_opaque_atlas_fallback_detects_regular_tight_grid(alpha):
    widget, _ = alpha
    data = np.zeros((20, 20, 4), dtype=np.uint8)
    data[:10, :10] = (255, 0, 0, 255)
    data[:10, 10:] = (0, 255, 0, 255)
    data[10:, :10] = (0, 0, 255, 255)
    data[10:, 10:] = (255, 255, 0, 255)
    with Image.fromarray(data) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)
    widget._atlas_detect_check.setChecked(True)
    assert widget._atlas_cells == []
    widget._atlas_opaque_check.setChecked(True)
    assert widget._atlas_cells == [
        (0, 0, 10, 10), (10, 0, 10, 10), (0, 10, 10, 10), (10, 10, 10, 10),
    ]
    assert "atlas boxes on (4 cells)" in widget._preview_helper_lbl.text()
    widget._atlas_opaque_check.setChecked(False)
    assert widget._atlas_cells == []


def test_manual_atlas_cells_are_accessible_editable_and_scoped_to_image(alpha, tmp_path):
    widget, _ = alpha
    widget._atlas_edit_toggle.setChecked(True)
    sources = [tmp_path / "atlas-one.png", tmp_path / "atlas-two.png"]
    for source in sources:
        with Image.new("RGBA", (20, 20), (0, 0, 0, 0)) as image:
            image.save(source)
        widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    with Image.new("RGBA", (20, 20), (0, 0, 0, 0)) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)

    assert widget._btn_atlas_add.accessibleName() == "Add manual atlas cell"
    assert widget._atlas_cell_spins["x"].accessibleName() == "Atlas cell left position"
    assert widget._atlas_cell_spins["height"].accessibleName() == "Atlas cell height"
    for key, value in (("x", 2), ("y", 3), ("width", 8), ("height", 7)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_add.click()
    assert widget._atlas_manual_cells == [(2, 3, 8, 7)]

    for key, value in (("x", 1), ("y", 4), ("width", 10), ("height", 9)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_update.click()
    assert widget._atlas_manual_cells == [(1, 4, 10, 9)]
    widget._on_compare_ready(raw, raw)
    assert widget._atlas_cells == [(1, 4, 10, 9)]

    widget._file_list.setCurrentRow(1)
    widget._preview_debounce.stop()
    assert widget._atlas_manual_cells == []
    widget._on_compare_ready(raw, raw)
    assert widget._atlas_cells == []

    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    assert widget._atlas_manual_cells == [(1, 4, 10, 9)]
    widget._on_compare_ready(raw, raw)
    widget._btn_atlas_clear.click()
    assert widget._atlas_manual_cells == []
    widget._file_list.setCurrentRow(1)
    widget._preview_debounce.stop()
    assert widget._atlas_manual_cells == []


def test_atlas_rescan_is_explicit_and_no_detection_is_reported_as_uncertain(alpha):
    widget, _ = alpha
    with Image.new("RGBA", (20, 20), (0, 0, 0, 0)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "manual-rescan-image.png"
    widget._on_compare_ready(raw, raw)
    for key, value in (("x", 2), ("y", 2), ("width", 6), ("height", 6)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_add.click()
    widget._atlas_detect_check.setChecked(True)
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=[]) as detect:
        widget._btn_atlas_rescan.click()
    detect.assert_called_once()
    assert widget._atlas_manual_cells == [(2, 2, 6, 6)]
    status = widget._preview_helper_lbl.text().lower()
    assert "inconclusive" in status
    assert "does not confirm there is no atlas" in status
    assert "1 manual cell retained" in status


def test_automatic_atlas_rectangles_edit_remove_rescan_and_follow_image(alpha, tmp_path):
    widget, _ = alpha
    sources = [tmp_path / "auto-one.png", tmp_path / "auto-two.png"]
    for source in sources:
        with Image.new("RGBA", (24, 24), (0, 0, 0, 0)) as image:
            image.save(source)
        widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    with Image.new("RGBA", (24, 24), (0, 0, 0, 0)) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)

    detected = [(1, 1, 6, 6), (12, 12, 6, 6)]
    widget._atlas_detect_check.setChecked(True)
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._rescan_atlas()
    assert widget._atlas_cells == detected
    assert widget._atlas_cell_combo.itemText(0).startswith("Detected 1:")

    for key, value in (("x", 2), ("y", 3), ("width", 8), ("height", 7)):
        widget._atlas_cell_spins[key].setValue(value)
    assert widget._preview_path == str(sources[0])
    assert widget._atlas_cell_combo.currentIndex() == 0
    assert widget._btn_atlas_update.isEnabled()
    assert widget._manual_atlas_cell_from_controls() == (2, 3, 8, 7)
    widget._btn_atlas_update.click()
    assert widget._atlas_auto_cells == [(2, 3, 8, 7), detected[1]]
    widget._atlas_cell_combo.setCurrentIndex(1)
    widget._btn_atlas_remove.click()
    assert widget._atlas_auto_cells == [(2, 3, 8, 7)]

    for key, value in (("x", 5), ("y", 5), ("width", 4), ("height", 4)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_add.click()
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._rescan_atlas()
    assert widget._atlas_auto_cells == [(2, 3, 8, 7)]
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]
    assert "matching edits/removals" in widget._status_lbl.text()
    assert "1 manual cell retained" in widget._preview_helper_lbl.text()

    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._on_compare_ready(raw, raw)
    assert widget._atlas_auto_cells == [(2, 3, 8, 7)]
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]

    old_request, old_path = widget._preview_request_id, widget._preview_path
    widget._file_list.setCurrentRow(1)
    widget._preview_debounce.stop()
    widget._apply_preview_result(old_request, old_path, widget._on_compare_ready, raw, raw)
    assert widget._compare.before_image() is None
    assert widget._atlas_auto_cells == []
    assert widget._atlas_manual_cells == []

    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._on_compare_ready(raw, raw)
    assert widget._atlas_auto_cells == detected
    assert widget._atlas_manual_cells == []

    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._on_compare_ready(raw, raw)
    assert widget._atlas_auto_cells == [(2, 3, 8, 7)]
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]
    assert widget._atlas_cells == [(2, 3, 8, 7), (5, 5, 4, 4)]


def test_suppressing_all_detected_atlas_rectangles_is_not_reported_as_inconclusive(
        alpha, tmp_path):
    widget, _ = alpha
    source = tmp_path / "all-removed.png"
    with Image.new("RGBA", (24, 24), (0, 0, 0, 0)) as image:
        image.save(source)
    widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    with Image.new("RGBA", (24, 24), (0, 0, 0, 0)) as image:
        raw = _pil_to_qimage(image)
    widget._on_compare_ready(raw, raw)

    detected = [(1, 1, 6, 6), (12, 12, 6, 6)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._atlas_detect_check.setChecked(True)
    widget._btn_atlas_remove.click()
    widget._btn_atlas_remove.click()
    assert widget._atlas_auto_cells == []
    assert widget._atlas_scan_detected_count == 2
    helper = widget._preview_helper_lbl.text().lower()
    assert "all 2 automatic detections removed" in helper
    assert "inconclusive" not in helper

    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._rescan_atlas()
    assert "all detected rectangles are currently removed" in widget._status_lbl.text()
    key = widget._atlas_path_key(str(source))
    assert widget._atlas_auto_removed_by_path[key] == set(detected)
    for key, value in (("x", 5), ("y", 5), ("width", 4), ("height", 4)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_add.click()
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_cells == detected
    assert widget._atlas_manual_cells == [(5, 5, 4, 4)]
    assert widget._atlas_path_key(str(source)) not in widget._atlas_auto_removed_by_path
    assert not widget._btn_atlas_restore.isEnabled()
    assert "restored 2 matching automatic detections" in widget._status_lbl.text().lower()


@pytest.mark.parametrize("vertical,cell,halves", [
    (True, (2, 3, 6, 5), [(2, 3, 3, 5), (5, 3, 3, 5)]),
    (True, (2, 3, 5, 5), [(2, 3, 2, 5), (4, 3, 3, 5)]),
    (False, (2, 3, 5, 6), [(2, 3, 5, 3), (2, 6, 5, 3)]),
    (False, (2, 3, 5, 5), [(2, 3, 5, 2), (2, 5, 5, 3)]),
])
def test_split_manual_atlas_uses_selected_geometry(alpha, vertical, cell, halves):
    widget, _ = alpha
    with Image.new("RGBA", (24, 24)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "split-manual.png"
    widget._on_compare_ready(raw, raw)
    widget._atlas_manual_cells = [(0, 0, 1, 1), cell, (15, 15, 2, 2)]
    widget._refresh_atlas_cells()
    widget._refresh_atlas_editor(1)
    button = widget._btn_atlas_split_vertical if vertical else widget._btn_atlas_split_horizontal
    assert button.isEnabled()
    button.click()
    assert widget._atlas_manual_cells == [(0, 0, 1, 1), *halves, (15, 15, 2, 2)]
    assert widget._atlas_cell_combo.currentIndex() == 1
    assert widget._selected_atlas_cell() == halves[0]
    assert widget._atlas_cells == widget._atlas_manual_cells
    assert "preview only" in widget._status_lbl.text().lower()


def test_split_refuses_uncommitted_geometry(alpha):
    widget, _ = alpha
    with Image.new("RGBA", (16, 16)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "pending-split.png"
    widget._on_compare_ready(raw, raw)
    widget._atlas_manual_cells = [(1, 1, 6, 6)]
    widget._refresh_atlas_cells()
    widget._refresh_atlas_editor()
    widget._atlas_cell_spins["width"].setValue(5)
    widget._btn_atlas_split_vertical.click()
    assert widget._atlas_manual_cells == [(1, 1, 6, 6)]
    assert widget._atlas_cell_spins["width"].value() == 5
    assert "update selected" in widget._status_lbl.text().lower()
    widget._btn_atlas_update.click()
    widget._btn_atlas_split_vertical.click()
    assert widget._atlas_manual_cells == [(1, 1, 2, 6), (3, 1, 3, 6)]


def test_split_enabled_only_for_valid_selection_and_axis(alpha):
    widget, _ = alpha
    vertical, horizontal = widget._btn_atlas_split_vertical, widget._btn_atlas_split_horizontal
    assert not vertical.isEnabled() and not horizontal.isEnabled()
    assert not widget._btn_atlas_duplicate.isEnabled()
    with Image.new("RGBA", (10, 10)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "split-axis.png"
    widget._on_compare_ready(raw, raw)
    widget._atlas_manual_cells = [(0, 0, 1, 4), (0, 0, 4, 1), (9, 0, 2, 2)]
    widget._refresh_atlas_cells()
    widget._refresh_atlas_editor(0)
    assert not vertical.isEnabled() and horizontal.isEnabled()
    widget._atlas_cell_combo.setCurrentIndex(1)
    assert vertical.isEnabled() and not horizontal.isEnabled()
    widget._atlas_cell_combo.setCurrentIndex(2)
    assert not vertical.isEnabled() and not horizontal.isEnabled()
    widget._split_atlas_cell(vertical=True)
    assert len(widget._atlas_manual_cells) == 3
    widget._atlas_cell_combo.setCurrentIndex(-1)
    assert not vertical.isEnabled() and not horizontal.isEnabled()
    widget._preview_path = None
    widget._refresh_atlas_editor(0)
    assert not vertical.isEnabled() and not horizontal.isEnabled()
    widget._split_atlas_cell(vertical=False)
    assert len(widget._atlas_manual_cells) == 3


def test_split_edited_detection_rescan_switch_and_restore(alpha, tmp_path):
    widget, _ = alpha
    sources = [tmp_path / "split-one.png", tmp_path / "split-two.png"]
    for source in sources:
        with Image.new("RGBA", (30, 30)) as image:
            image.save(source)
        widget._file_list.addItem(str(source))
    with Image.new("RGBA", (30, 30)) as image:
        raw = _pil_to_qimage(image)
    detected = [(1, 1, 6, 6), (12, 1, 6, 6), (20, 1, 6, 6)]
    widget._file_list.setCurrentRow(0)
    widget._preview_debounce.stop()
    widget._on_compare_ready(raw, raw)
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._atlas_detect_check.setChecked(True)
    for key, value in (("x", 2), ("y", 3), ("width", 7), ("height", 6)):
        widget._atlas_cell_spins[key].setValue(value)
    widget._btn_atlas_update.click()
    widget._atlas_cell_combo.setCurrentIndex(1)
    widget._btn_atlas_remove.click()
    widget._atlas_cell_combo.setCurrentIndex(1)
    widget._atlas_cell_spins["height"].setValue(5)
    widget._btn_atlas_update.click()
    widget._atlas_cell_combo.setCurrentIndex(0)
    evidence = widget._atlas_evidence_lbl.text()
    widget._btn_atlas_split_vertical.click()
    halves = [(2, 3, 3, 6), (5, 3, 4, 6)]
    key = widget._atlas_path_key(str(sources[0]))
    assert widget._atlas_auto_removed_by_path[key] == {detected[0], detected[1]}
    assert widget._atlas_auto_source_cells == [detected[2]]
    assert widget._atlas_auto_cells == [(20, 1, 6, 5)]
    assert widget._atlas_manual_cells == halves
    assert widget._atlas_scan_detected_count == 3
    assert widget._atlas_evidence_lbl.text() == evidence
    assert "atlas boxes on (1 cell)" in widget._preview_helper_lbl.text().lower()
    assert "2 manual cell" in widget._preview_helper_lbl.text().lower()

    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._rescan_atlas()
        assert widget._atlas_auto_cells == [(20, 1, 6, 5)]
        assert widget._atlas_manual_cells == halves
        widget._file_list.setCurrentRow(1)
        widget._preview_debounce.stop()
        widget._on_compare_ready(raw, raw)
        assert widget._atlas_manual_cells == []
        widget._file_list.setCurrentRow(0)
        widget._preview_debounce.stop()
        widget._on_compare_ready(raw, raw)
        assert widget._atlas_auto_cells == [(20, 1, 6, 5)]
        assert widget._atlas_manual_cells == halves
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_source_cells == detected
    assert widget._atlas_auto_cells == [detected[0], detected[1], (20, 1, 6, 5)]
    assert widget._atlas_manual_cells == halves
    assert "overlap" in widget._status_lbl.text().lower()
    assert "overlap" in widget._btn_atlas_restore.toolTip().lower()
    assert "suppress" in widget._btn_atlas_clear.toolTip().lower()


def test_failed_restore_keeps_split_suppression_then_retries(alpha):
    widget, _ = alpha
    with Image.new("RGBA", (16, 16)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "restore-split.png"
    widget._on_compare_ready(raw, raw)
    detected = [(1, 1, 6, 6)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._atlas_detect_check.setChecked(True)
        widget._btn_atlas_split_vertical.click()
    key = widget._atlas_path_key(widget._preview_path)
    with patch("src.core.alpha_processor.detect_atlas_cells", side_effect=RuntimeError("scan failed")):
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_removed_by_path[key] == set(detected)
    assert widget._btn_atlas_restore.isEnabled()
    assert widget._atlas_manual_cells == [(1, 1, 3, 6), (4, 1, 3, 6)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=[]):
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_removed_by_path[key] == set(detected)
    assert widget._atlas_auto_cells == []
    assert "restored 0 matching" in widget._status_lbl.text().lower()
    assert "1 unmatched suppression record" in widget._status_lbl.text().lower()
    assert widget._btn_atlas_restore.isEnabled()
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._rescan_atlas()
        assert widget._atlas_auto_cells == []
        assert widget._atlas_auto_removed_by_path[key] == set(detected)
        widget._btn_atlas_restore.click()
    assert key not in widget._atlas_auto_removed_by_path
    assert widget._atlas_auto_cells == detected
    assert widget._atlas_manual_cells == [(1, 1, 3, 6), (4, 1, 3, 6)]
    assert "restored 1 matching" in widget._status_lbl.text().lower()
    assert "0 unmatched suppression records" in widget._status_lbl.text().lower()


def test_restore_only_clears_redetected_suppressions(alpha):
    widget, _ = alpha
    with Image.new("RGBA", (20, 20)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "partial-restore.png"
    widget._on_compare_ready(raw, raw)
    detected = [(1, 1, 6, 6), (10, 1, 6, 6)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._atlas_detect_check.setChecked(True)
        widget._btn_atlas_split_vertical.click()
        widget._atlas_cell_combo.setCurrentIndex(0)
        widget._btn_atlas_remove.click()
    key = widget._atlas_path_key(widget._preview_path)
    assert widget._atlas_auto_removed_by_path[key] == set(detected)
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=[detected[1]]):
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_removed_by_path[key] == {detected[0]}
    assert widget._atlas_auto_cells == [detected[1]]
    assert "restored 1 matching" in widget._status_lbl.text().lower()
    assert "1 unmatched suppression record" in widget._status_lbl.text().lower()
    assert widget._btn_atlas_restore.isEnabled()


def test_clear_manual_split_halves_keeps_suppression(alpha):
    widget, _ = alpha
    with Image.new("RGBA", (16, 16)) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = "clear-split.png"
    widget._on_compare_ready(raw, raw)
    detected = [(1, 1, 6, 6)]
    with patch("src.core.alpha_processor.detect_atlas_cells", return_value=detected):
        widget._atlas_detect_check.setChecked(True)
        widget._btn_atlas_split_horizontal.click()
        widget._btn_atlas_clear.click()
        widget._rescan_atlas()
        assert widget._atlas_auto_cells == []
        assert widget._atlas_manual_cells == []
        assert widget._btn_atlas_restore.isEnabled()
        widget._btn_atlas_restore.click()
    assert widget._atlas_auto_cells == detected


def test_saved_preview_helpers_and_batch_preferences(alpha, app):
    widget, manager = alpha
    widget._alpha_vis_check.setChecked(True)
    widget._atlas_detect_check.setChecked(True)
    widget._recursive_check.setChecked(False)
    widget._suffix_edit.setText("_preview_checked")
    manager.sync()
    reopened_manager = SettingsManager()
    reopened = AlphaFixerTab(PresetManager(reopened_manager), reopened_manager)
    try:
        assert reopened._alpha_vis_check.isChecked()
        assert reopened._atlas_detect_check.isChecked()
        assert not reopened._recursive_check.isChecked()
        assert reopened._suffix_edit.text() == "_preview_checked"
    finally:
        reopened.close()
        sip.delete(reopened)
        sip.delete(reopened_manager._qs)
        app.processEvents()


def test_alpha_keeps_unsolicited_readiness_and_next_step_panels_hidden(alpha, app, tmp_path):
    widget, _ = alpha
    widget.show()
    app.processEvents()
    assert widget._next_step_lbl.isHidden()
    assert not widget._next_step_lbl.text()
    assert widget._capability_lbl.isHidden()
    assert widget._session_status_lbl.isHidden()
    assert not widget._session_status_lbl.text()
    assert widget._preview_helper_lbl.isHidden()
    assert not widget._status_lbl.isHidden()
    widget._on_compare_docked_back()
    assert widget._preview_helper_lbl.isHidden()
    widget._status_lbl.setText("Processing…")
    app.processEvents()
    assert widget._status_lbl.text() == "Processing…"

    source = tmp_path / "guide.png"
    with Image.fromarray(pixels(), "RGBA") as image:
        image.save(source)
    widget._file_list.addItem(str(source))
    widget._file_list.setCurrentRow(0)
    wait_for_preview(widget, app, pixels())
    app.processEvents()

    assert widget._next_step_lbl.isHidden()
    assert not widget._next_step_lbl.text()
    assert widget._session_status_lbl.isHidden()
    assert not widget._session_status_lbl.text()
    assert widget._status_lbl.text() == "Processing…"
