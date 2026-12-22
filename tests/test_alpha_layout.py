"""Generated-image Alpha tab geometry and keyboard checks without MainWindow."""
from pathlib import Path
import shutil
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.core.worker import AlphaWorker
from src.ui.alpha_tool import AlphaFixerTab, _AlphaPreviewLoader
from src.ui.preview_pane import _pil_to_qimage
from src.ui.theme_engine import DEFAULT_THEME, LIGHT_THEME, build_stylesheet


class ImmediatePreview(_AlphaPreviewLoader):
    def start(self):
        self.run()


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def alpha(app):
    directory = Path("build/alpha-layout-tests")
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "generated.png"
    data = np.array([[[10, 40, 90, a] for a in (0, 64, 128, 255)]], dtype=np.uint8)
    with Image.fromarray(data) as image:
        image.save(source)
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(directory / "settings.ini")):
        settings = SettingsManager()
    with patch("src.ui.alpha_tool._AlphaPreviewLoader", ImmediatePreview):
        widget = AlphaFixerTab(PresetManager(settings), settings)
        widget._file_list.addItem(str(source))
        widget._file_list.setCurrentRow(0)
        widget._preview_debounce.stop()
        widget._update_compare()
        widget._btn_undo_batch.show()
        assert not widget._advanced_toggle.isChecked()
        assert all(control.isHidden() for control in widget._advanced_controls)
        widget._advanced_toggle.setChecked(True)
        try:
            yield widget
        finally:
            widget._preview_debounce.stop()
            widget._stop_preview_loader()
            widget.close()
            sip.delete(widget)
            settings.sync()
            sip.delete(settings._qs)
            app.processEvents()
            shutil.rmtree(directory)


def settle(app):
    for _ in range(60):
        app.processEvents()


def visible(widget, control):
    viewport = widget._content_scroll.viewport()
    assert viewport.rect().contains(control.mapTo(viewport, QPoint()))
    assert viewport.rect().contains(control.mapTo(viewport, control.rect().bottomRight()))


def controls(widget):
    return [
        widget._btn_add_files, widget._btn_add_folder, widget._btn_clear,
        widget._recursive_check, widget._file_list, widget._out_dir_edit, widget._btn_out_dir,
        widget._suffix_edit, widget._alpha_vis_check,
        widget._atlas_detect_check, widget._atlas_opaque_check, widget._atlas_edit_toggle,
        widget._atlas_cell_combo, *widget._atlas_cell_spins.values(),
        widget._btn_atlas_add, widget._btn_atlas_update, widget._btn_atlas_duplicate,
        widget._btn_atlas_remove,
        widget._btn_atlas_clear, widget._btn_atlas_rescan,
        widget._atlas_threshold_spin, widget._atlas_tolerance_spin, widget._atlas_min_size_spin,
        widget._compare, widget._btn_run,
        widget._btn_undo_batch, widget._clamp_min_spin, widget._clamp_max_spin,
        widget._alpha_profile_combo, widget._quick_range_combo,
        widget._invert_check, widget._advanced_toggle,
        widget._binary_cut_check, widget._threshold_spin, widget._rgba_mode_toggle,
        widget._red_spin, widget._green_spin, widget._blue_spin,
        widget._alpha_delta_spin, widget._apply_rgb_check, widget._log,
    ]


@pytest.mark.parametrize("theme", [DEFAULT_THEME, LIGHT_THEME], ids=["dark", "light"])
@pytest.mark.parametrize("pixels", [13, 24, 32])
@pytest.mark.parametrize("size", [(480, 400), (640, 480)])
def test_compact_geometry_focus_resize_preserves_preview(app, alpha, theme, pixels, size):
    alpha._atlas_manual_cells = [(3, 0, 1, 1)]
    alpha._refresh_atlas_cells()
    alpha._refresh_atlas_editor()
    alpha._atlas_edit_toggle.setChecked(True)
    alpha.setStyleSheet(build_stylesheet(theme) + f"\nQWidget {{ font-size: {pixels}px; }}")
    alpha.resize(*size)
    alpha.show()
    settle(app)
    assert (alpha.width(), alpha.height()) == size
    assert alpha._splitter.orientation() == Qt.Orientation.Vertical
    for scroll in (alpha._content_scroll, alpha._left_scroll, alpha._right_scroll):
        assert scroll.horizontalScrollBar().maximum() == 0
    snapshot = (alpha._preview_path, alpha._build_manual_params(), alpha._preview_request_id,
                alpha._before_stats_lbl.text(), alpha._after_stats_lbl.text())
    assert "111.8" in alpha._after_stats_lbl.text()
    for control in controls(alpha):
        assert control.width() >= control.minimumSizeHint().width()
        assert control.height() >= control.minimumSizeHint().height()
        control.setFocus()
        settle(app)
        assert app.focusWidget() is control
        visible(alpha, control)
    for label in alpha._content.findChildren(QLabel):
        if label.isVisible() and label.text():
            assert label.width() >= label.minimumSizeHint().width()
            if label.hasHeightForWidth():
                assert label.height() >= label.heightForWidth(label.width()), label.text()
    alpha.resize(2400, 1400)
    settle(app)
    assert alpha._splitter.orientation() == Qt.Orientation.Horizontal
    alpha.resize(*size)
    settle(app)
    visible(alpha, alpha._log)
    assert snapshot == (alpha._preview_path, alpha._build_manual_params(), alpha._preview_request_id,
                        alpha._before_stats_lbl.text(), alpha._after_stats_lbl.text())


@pytest.mark.parametrize("size", [(480, 400), (1200, 800)])
def test_queue_shows_multiple_files_and_precedes_output(app, alpha, size):
    alpha._file_list.addItems([f"queued-{i}.png" for i in range(5)])
    alpha.resize(*size)
    alpha.show()
    settle(app)
    assert alpha._content_scroll.viewport().rect().intersects(
        alpha._file_list.rect().translated(alpha._file_list.mapTo(alpha._content_scroll.viewport(), QPoint()))
    )
    outer = alpha._content_scroll.viewport()
    assert sum(outer.rect().contains(alpha._file_list.visualItemRect(alpha._file_list.item(i)).translated(
        alpha._file_list.viewport().mapTo(outer, QPoint())))
        for i in range(alpha._file_list.count())) >= 2
    alpha._file_list.setFocus()
    settle(app)
    visible(alpha, alpha._file_list)
    viewport = alpha._file_list.viewport().rect()
    assert sum(viewport.contains(alpha._file_list.visualItemRect(alpha._file_list.item(i)))
               for i in range(alpha._file_list.count())) >= 2
    assert alpha._file_list.mapTo(alpha._content, QPoint()).y() < alpha._grp_out.mapTo(
        alpha._content, QPoint()).y()


def test_manual_atlas_editor_is_keyboard_accessible_in_compact_layout(app, alpha):
    assert alpha._atlas_edit_toggle.isCheckable()
    assert alpha._atlas_edit_toggle.accessibleName() == "Atlas section editing controls"
    assert alpha._atlas_manual_widget.isHidden()
    assert not alpha._atlas_edit_toggle.isHidden()
    assert not alpha._atlas_detect_check.isHidden()
    alpha._atlas_edit_toggle.setFocus()
    QTest.keyClick(alpha._atlas_edit_toggle, Qt.Key.Key_Space)
    assert not alpha._atlas_manual_widget.isHidden()
    alpha._atlas_manual_cells = [(0, 0, 1, 1)]
    alpha._refresh_atlas_cells()
    alpha._refresh_atlas_editor()
    alpha.resize(480, 400)
    alpha.show()
    settle(app)
    controls = [
        alpha._atlas_cell_combo, *alpha._atlas_cell_spins.values(),
        alpha._btn_atlas_add, alpha._btn_atlas_update, alpha._btn_atlas_remove,
        alpha._btn_atlas_clear, alpha._btn_atlas_rescan,
    ]
    for control in controls:
        assert control.isEnabled()
        control.setFocus()
        settle(app)
        assert app.focusWidget() is control
        visible(alpha, control)


@pytest.mark.parametrize("size", [(480, 400), (2400, 1400)])
def test_split_buttons_keyboard_order_and_layout(app, alpha, size):
    with Image.new("RGBA", (8, 8)) as image:
        raw = _pil_to_qimage(image)
    alpha._preview_path = "split-layout.png"
    alpha._on_compare_ready(raw, raw)
    alpha._atlas_manual_cells = [(0, 0, 6, 6)]
    alpha._refresh_atlas_cells()
    alpha._refresh_atlas_editor()
    alpha._atlas_edit_toggle.setChecked(True)
    alpha.resize(*size)
    alpha.show()
    settle(app)
    vertical, horizontal = alpha._btn_atlas_split_vertical, alpha._btn_atlas_split_horizontal
    for button in (vertical, horizontal):
        assert button.isEnabled()
        assert "selected atlas rectangle" in button.accessibleName().lower()
        assert "uncommitted" in button.accessibleDescription().lower()
        assert button.width() >= button.minimumSizeHint().width()
        assert button.height() >= button.minimumSizeHint().height()
    alpha._btn_atlas_update.setFocus()
    QTest.keyClick(alpha._btn_atlas_update, Qt.Key.Key_Tab)
    assert app.focusWidget() is vertical
    visible(alpha, vertical)
    QTest.keyClick(vertical, Qt.Key.Key_Tab)
    assert app.focusWidget() is horizontal
    visible(alpha, horizontal)
    QTest.keyClick(horizontal, Qt.Key.Key_Tab)
    assert app.focusWidget() is alpha._btn_atlas_duplicate
    QTest.keyClick(alpha._btn_atlas_duplicate, Qt.Key.Key_Tab)
    assert app.focusWidget() is alpha._btn_atlas_remove
    horizontal.setFocus()
    QTest.keyClick(horizontal, Qt.Key.Key_Space)
    assert alpha._atlas_manual_cells == [(0, 0, 6, 3), (0, 3, 6, 3)]


def test_keyboard_adjustments_helpers_output_and_queue(app, alpha):
    alpha._atlas_manual_cells = [(3, 0, 1, 1)]
    alpha._refresh_atlas_cells()
    alpha._refresh_atlas_editor()
    alpha._atlas_edit_toggle.setChecked(True)
    alpha.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    alpha.resize(480, 400)
    alpha.show()
    settle(app)
    alpha._btn_add_files.setFocus()
    for control in controls(alpha):
        if control in (alpha._btn_run, alpha._clamp_min_spin):
            for _ in range(12):
                if app.focusWidget() is control:
                    break
                QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
        assert app.focusWidget() is control
        settle(app)
        visible(alpha, control)
        QTest.keyClick(control, Qt.Key.Key_Tab)
    alpha._green_spin.setFocus()
    QTest.keyClick(alpha._green_spin, Qt.Key.Key_Backtab)
    assert app.focusWidget() is alpha._red_spin
    alpha._threshold_spin.setFocus()
    QTest.keyClick(alpha._threshold_spin, Qt.Key.Key_Up)
    assert alpha._threshold_spin.value() == 1
    assert alpha._preview_debounce.isActive()
    alpha._binary_cut_check.setFocus()
    QTest.keyClick(alpha._binary_cut_check, Qt.Key.Key_Space)
    alpha._preview_debounce.stop()
    alpha._update_compare()
    assert alpha._compare.after_image().pixelColor(0, 0).alpha() == 0
    assert alpha._compare.after_image().pixelColor(1, 0).alpha() == 255
    assert "191.2" in alpha._after_stats_lbl.text()
    alpha._red_spin.setFocus()
    QTest.keyClick(alpha._red_spin, Qt.Key.Key_Up)
    alpha._alpha_delta_spin.setFocus()
    QTest.keyClick(alpha._alpha_delta_spin, Qt.Key.Key_Down)
    alpha._apply_rgb_check.setFocus()
    QTest.keyClick(alpha._apply_rgb_check, Qt.Key.Key_Space)
    alpha._preview_debounce.stop()
    alpha._update_compare()
    assert alpha._compare.after_image().pixelColor(1, 0).getRgb() == (11, 40, 90, 254)
    assert "190.5" in alpha._after_stats_lbl.text()
    stats = alpha._after_stats_lbl.text()
    alpha._alpha_vis_check.setFocus()
    QTest.keyClick(alpha._alpha_vis_check, Qt.Key.Key_Space)
    assert alpha._settings.get("alpha_preview_highlight") is True
    alpha._atlas_detect_check.setFocus()
    QTest.keyClick(alpha._atlas_detect_check, Qt.Key.Key_Space)
    assert alpha._settings.get("alpha_preview_detect_atlas") is True
    assert alpha._after_stats_lbl.text() == stats
    alpha._suffix_edit.setFocus()
    QTest.keyClicks(alpha._suffix_edit, "_fixed")
    assert alpha._settings.get("output_suffix") == "_fixed"
    with patch("src.ui.alpha_tool.QFileDialog.getExistingDirectory",
               return_value="build/alpha-layout-tests") as folder:
        alpha._btn_out_dir.setFocus()
        QTest.keyClick(alpha._btn_out_dir, Qt.Key.Key_Space)
        folder.assert_called_once()
    assert alpha._out_dir_edit.text() == "build/alpha-layout-tests"
    with patch("src.ui.alpha_tool.QFileDialog.getOpenFileNames", return_value=([], "")) as files:
        alpha._btn_add_files.setFocus()
        QTest.keyClick(alpha._btn_add_files, Qt.Key.Key_Space)
        files.assert_called_once()
    alpha._file_list.setFocus()
    QTest.keyClick(alpha._file_list, Qt.Key.Key_Delete)
    assert alpha._file_list.count() == 0


def test_compact_preview_redock_and_busy_actions(app, alpha):
    alpha.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    alpha.resize(480, 400)
    alpha.show()
    settle(app)
    before, after = alpha._before_stats_lbl.text(), alpha._after_stats_lbl.text()
    alpha._compare._on_popout_clicked()
    settle(app)
    assert alpha._btn_dock_back.isVisible()
    alpha.activateWindow()
    settle(app)
    alpha._btn_dock_back.setFocus()
    settle(app)
    visible(alpha, alpha._btn_dock_back)
    QTest.keyClick(alpha._btn_dock_back, Qt.Key.Key_Space)
    settle(app)
    assert alpha._compare._popout_dialog is None
    assert (alpha._before_stats_lbl.text(), alpha._after_stats_lbl.text()) == (before, after)
    alpha._compare.setFocus()
    settle(app)
    visible(alpha, alpha._compare)
    alpha._btn_stop.setEnabled(True)
    alpha._btn_stop.setFocus()
    settle(app)
    visible(alpha, alpha._btn_stop)
    with patch.object(alpha, "_worker") as worker:
        QTest.keyClick(alpha._btn_stop, Qt.Key.Key_Space)
        worker.stop.assert_called_once()


def test_progress_preserves_manually_scrolled_viewport(app, alpha):
    alpha.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    alpha.resize(480, 400)
    alpha.show()
    settle(app)
    alpha._file_list.setFocus()
    settle(app)
    visible(alpha, alpha._file_list)
    bar = alpha._content_scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    settle(app)
    position = bar.value()
    assert position == bar.maximum()
    alpha._batch_start_time = 0
    with patch("src.ui.alpha_tool.time.monotonic", return_value=100):
        for current in (1, 50, 99):
            alpha._on_progress(current, 100, "generated.png")
            settle(app)
            assert app.focusWidget() is alpha._file_list
            assert bar.value() == position


@pytest.mark.parametrize("size,pixels", [((480, 400), 32), ((1200, 800), 13)])
def test_disclosure_preserves_active_settings_pixels_and_focus(app, alpha, size, pixels):
    alpha.setStyleSheet(build_stylesheet() + f"\nQWidget {{ font-size: {pixels}px; }}")
    alpha.resize(*size)
    alpha.show()
    settle(app)
    alpha._threshold_spin.setValue(128)
    alpha._binary_cut_check.setChecked(True)
    alpha._red_spin.setValue(7)
    alpha._alpha_delta_spin.setValue(-10)
    alpha._apply_rgb_check.setChecked(True)
    alpha._preview_debounce.stop()
    alpha._update_compare()
    params = alpha._build_manual_params()
    image = alpha._compare.after_image().copy()
    request = alpha._preview_request_id
    stats = alpha._after_stats_lbl.text()
    assert alpha._threshold_label.buddy() is alpha._threshold_spin
    assert alpha._threshold_spin.accessibleName() == "Binary cutoff (0–255)"
    assert "At 0, all pixels become opaque" in alpha._threshold_spin.accessibleDescription()
    alpha._red_spin.setFocus()
    alpha._advanced_toggle.setChecked(False)
    settle(app)
    assert app.focusWidget() is alpha._advanced_toggle
    visible(alpha, alpha._advanced_toggle)
    assert all(control.isHidden() for control in alpha._advanced_controls)
    assert not alpha._advanced_status.isHidden()
    assert "binary cut at 128" in alpha._advanced_status.text()
    assert "RGBA R +7, A -10" in alpha._advanced_status.text()
    assert "2 on" in alpha._advanced_toggle.text()
    assert alpha._compare.after_image() == image
    assert alpha._build_manual_params() == params
    assert alpha._preview_request_id == request
    assert alpha._after_stats_lbl.text() == stats
    assert not alpha._preview_debounce.isActive()
    QTest.keyClick(alpha._advanced_toggle, Qt.Key.Key_Space)
    settle(app)
    assert all(not control.isHidden() for control in alpha._advanced_controls)
    assert alpha._compare.after_image() == image
    assert alpha._build_manual_params() == params
    assert alpha._preview_request_id == request
    assert not alpha._preview_debounce.isActive()
    QTest.keyClick(alpha._advanced_toggle, Qt.Key.Key_Tab)
    assert app.focusWidget() is alpha._binary_cut_check
    alpha._apply_rgb_check.setChecked(False)
    alpha._binary_cut_check.setChecked(False)
    alpha._advanced_toggle.setChecked(False)
    assert "selective threshold 128" in alpha._advanced_status.text()
    assert "Saved RGBA deltas (disabled): R +7, A -10" in alpha._advanced_status.text()
    assert alpha._threshold_spin.accessibleName() == "Selective threshold (0–255)"


def test_output_labels_are_buddies_for_editable_fields(alpha):
    labels = {label.text(): label for label in alpha.findChildren(QLabel)}
    assert labels["Output folder:"].buddy() is alpha._out_dir_edit
    assert labels["Filename suffix:"].buddy() is alpha._suffix_edit


def test_basic_default_and_keyboard_skips_collapsed_controls(app, alpha):
    alpha._advanced_toggle.setChecked(False)
    alpha.resize(640, 480)
    alpha.show()
    settle(app)
    assert "no processing changes" in alpha._advanced_status.text()
    assert alpha._session_status_lbl.isHidden()
    assert not alpha._session_status_lbl.text()
    assert alpha._next_step_lbl.isHidden()
    assert not alpha._next_step_lbl.text()
    alpha._status_lbl.setText("Processing 1/2: sample.png")
    alpha._refresh_session_status()
    assert alpha._status_lbl.text() == "Processing 1/2: sample.png"
    assert "0 processes all pixels" not in alpha._advanced_status.text()
    assert "0 processes all pixels" in alpha._advanced_status.toolTip()
    assert "0 processes all pixels" in alpha._advanced_toggle.accessibleDescription()
    assert "0 processes all pixels" in alpha._advanced_status.accessibleDescription()
    alpha._advanced_toggle.setFocus()
    QTest.keyClick(alpha._advanced_toggle, Qt.Key.Key_Tab)
    assert app.focusWidget() is alpha._log
    QTest.keyClick(alpha._log, Qt.Key.Key_Backtab)
    assert app.focusWidget() is alpha._advanced_toggle


@pytest.mark.parametrize("binary,expected", [
    (True, [150, 150, 22, 22]),
    (False, [150, 22, 118, 245]),
])
def test_cutoff_guidance_matches_processing_order_and_global_rgba_deltas(
        app, alpha, binary, expected):
    alpha._clamp_min_spin.setValue(32)
    alpha._clamp_max_spin.setValue(160)
    alpha._threshold_spin.setValue(128)
    alpha._invert_check.setChecked(True)
    alpha._binary_cut_check.setChecked(binary)
    alpha._alpha_delta_spin.setValue(-10)
    alpha._apply_rgb_check.setChecked(True)
    alpha._advanced_toggle.setChecked(False)
    alpha._preview_debounce.stop()
    alpha._update_compare()
    image = alpha._compare.after_image()
    assert [image.pixelColor(x, 0).alpha() for x in range(4)] == expected
    guidance = alpha._threshold_spin.accessibleDescription()
    assert "RGBA deltas apply afterwards to all pixels" in guidance
    assert guidance == alpha._threshold_label.toolTip() == alpha._threshold_spin.toolTip()
    if binary:
        assert "After inversion and range normalization" in guidance
        assert "before the output range clamp" in guidance
        assert "binary cut at 128" in alpha._advanced_status.text()
    else:
        assert "protected from the alpha fix" in guidance
        assert "selective threshold 128" in alpha._advanced_status.text()
    assert "thresh=" not in alpha._finetune_params_lbl.text()
    assert "binary_cut=" not in alpha._finetune_params_lbl.text()
    assert "2 on" in alpha._advanced_toggle.text()

    class ImmediateWorker(AlphaWorker):
        def start(self):
            self.run()

    alpha._out_dir_edit.setText("build/alpha-layout-tests/output")
    alpha._suffix_edit.setText("_processed")
    with patch("src.ui.alpha_tool.AlphaWorker", ImmediateWorker), \
            patch.object(alpha, "_update_compare"), \
            patch.object(alpha, "_offer_delete_originals"):
        alpha._run()
    assert alpha._progress.value() == 100
    with Image.open("build/alpha-layout-tests/output/generated_processed.png") as output:
        assert [output.getpixel((x, 0))[3] for x in range(4)] == expected
    assert not alpha._advanced_toggle.isChecked()


def test_zero_and_disabled_rgba_deltas_do_not_claim_processing_changes(app, alpha):
    alpha._apply_rgb_check.setChecked(True)
    assert "no processing changes" in alpha._advanced_status.text()
    assert "RGBA enabled (zero deltas)" in alpha._advanced_status.text()
    assert " on" not in alpha._advanced_toggle.text()
    alpha._red_spin.setValue(7)
    assert "1 on" in alpha._advanced_toggle.text()
    alpha._apply_rgb_check.setChecked(False)
    assert "no processing changes" in alpha._advanced_status.text()
    assert "Saved RGBA deltas (disabled): R +7" in alpha._advanced_status.text()
    assert " on" not in alpha._advanced_toggle.text()


def test_cycling_tooltip_modes_describe_normalized_binary_cut(app, alpha):
    from src.ui.tooltip_manager import _MODE_TIPS

    finetune_tips = _MODE_TIPS["Normal"][0]["finetune_params_lbl"]
    assert any("selective threshold" in tip.lower() and "protected" in tip.lower()
               for tip in finetune_tips)
    assert not any("all alpha values in the image are remapped" in tip.lower()
                   for tip in finetune_tips)
    for mode, (tips, _fallback) in _MODE_TIPS.items():
        for text in tips["binary_cut_check"]:
            assert "ignores Min/Max" not in text, mode
            if "255" in text:
                assert any(word in text.lower() for word in ("normaliz", "range clamp")), (mode, text)
        assert any("RGBA deltas" in text for text in tips["threshold_spin"]), mode
        assert any("normaliz" in text.lower() for text in tips["threshold_spin"]), mode


@pytest.mark.parametrize("key", [Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_disclosure_activation_keys_do_not_change_processing(app, alpha, key):
    alpha.resize(640, 480)
    alpha.show()
    alpha._advanced_toggle.setChecked(False)
    alpha._preview_debounce.stop()
    settle(app)
    before = (alpha._build_manual_params(), alpha._preview_request_id,
              alpha._compare.after_image().copy())
    alpha._advanced_toggle.setFocus()
    with patch.object(alpha._settings, "set") as write:
        for expanded in (True, False):
            QTest.keyClick(alpha._advanced_toggle, key)
            settle(app)
            assert alpha._advanced_toggle.isChecked() is expanded
            assert app.focusWidget() is alpha._advanced_toggle
            assert all(control.isHidden() is not expanded
                       for control in alpha._advanced_controls)
        write.assert_not_called()
    assert not alpha._preview_debounce.isActive()
    assert before == (alpha._build_manual_params(), alpha._preview_request_id,
                      alpha._compare.after_image())


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
@pytest.mark.parametrize("modifier", [
    Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.AltModifier,
    Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.MetaModifier,
])
def test_modified_return_does_not_activate_disclosure(app, alpha, key, modifier):
    alpha._advanced_toggle.setChecked(False)
    alpha._advanced_toggle.setFocus()
    QTest.keyClick(alpha._advanced_toggle, key, modifier)
    assert not alpha._advanced_toggle.isChecked()


def test_packaged_root_style_guidance_height(app, alpha):
    """Use the launch font and application stylesheet, not a tab-local override."""
    previous_font, previous_style = app.font(), app.styleSheet()
    root = QWidget()
    root.setFixedSize(1024, 768)
    alpha.setParent(root)
    alpha.setGeometry(0, 190, 1024, 556)
    try:
        app.setFont(QFont("Segoe UI", 10))
        app.setStyleSheet(build_stylesheet(DEFAULT_THEME) + "\nQWidget { font-size: 13px; }")
        alpha._advanced_toggle.setChecked(False)
        root.show()
        alpha.show()
        settle(app)
        for label in alpha._content.findChildren(QLabel):
            if label.isVisible() and label.text():
                assert label.hasHeightForWidth(), label.text()
                assert label.height() >= label.heightForWidth(label.width()), label.text()
        hint = alpha._responsive_grids[1][1][0][0]
        assert hint.geometry().bottom() < alpha._clamp_min_spin.geometry().top()
        assert (alpha._preview_hint_lbl.geometry().bottom()
                < alpha._atlas_edit_toggle.geometry().top())
        assert alpha._preview_helper_lbl.isHidden()
        assert (alpha._atlas_edit_toggle.geometry().bottom()
                < alpha._compare.geometry().top())
    finally:
        alpha.setParent(None)
        root.close()
        sip.delete(root)
        app.setStyleSheet(previous_style)
        app.setFont(previous_font)


def test_wrapped_label_minimum_shrinks_after_widening_and_shorter_text(app, alpha):
    alpha.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    label = QLabel("Wrapped guidance must remain readable. " * 20, alpha._content)
    label.setFixedWidth(160)
    alpha._reflow_controls()
    narrow_height = label.minimumHeight()
    assert narrow_height > label.fontMetrics().height() * 2

    label.setFixedWidth(800)
    alpha._reflow_controls()
    wide_height = label.minimumHeight()
    assert 0 < wide_height < narrow_height

    label.setText("Short")
    alpha._reflow_controls()
    short_height = label.minimumHeight()
    assert 0 < short_height < wide_height
    label.setMinimumHeight(0)
    assert short_height == label.heightForWidth(label.width())
    alpha._reflow_controls()
    assert label.minimumHeight() == short_height
