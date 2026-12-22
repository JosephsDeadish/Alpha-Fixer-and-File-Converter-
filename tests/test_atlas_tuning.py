"""Atlas scan tuning with generated images and responsive controls."""
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel

from src.core.alpha_processor import detect_atlas_cells
from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.ui.alpha_tool import AlphaFixerTab
from src.ui.preview_pane import _pil_to_qimage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def alpha(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = AlphaFixerTab(PresetManager(settings), settings)
    data = np.full((14, 22, 4), (30, 60, 90, 20), dtype=np.uint8)
    data[2:10, 2:10, 3] = 255
    data[2:10, 12:20, 3] = 255
    source = tmp_path / "faint-gutters.png"
    Image.fromarray(data, "RGBA").save(source)
    with Image.open(source) as image:
        raw = _pil_to_qimage(image)
    widget._preview_path = str(source)
    widget._on_compare_ready(raw, raw)
    yield widget
    widget._preview_debounce.stop()
    widget._stop_preview_loader()
    widget.close()
    sip.delete(widget)
    settings.sync()
    sip.delete(settings._qs)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_scan_settings_are_explicit_and_filter_generated_cells(alpha):
    controls = (alpha._atlas_threshold_spin, alpha._atlas_tolerance_spin,
                alpha._atlas_min_size_spin)
    assert [(s.minimum(), s.maximum(), s.value()) for s in controls] == [
        (0, 255, 12), (1, 100, 98), (1, 8192, 4)
    ]
    params = alpha._build_manual_params()
    request_id = alpha._preview_request_id
    before_key = alpha._compare.before_image().cacheKey()
    after_key = alpha._compare.after_image().cacheKey()
    with patch("src.core.alpha_processor.detect_atlas_cells",
               wraps=detect_atlas_cells) as detect:
        alpha._atlas_detect_check.setChecked(True)
        assert detect.call_count == 1
        assert detect.call_args.kwargs == {
            "min_size": 4, "alpha_threshold": 12, "seam_tolerance": .98, "rgb": None
        }
        assert alpha._atlas_auto_cells == []
        alpha._atlas_threshold_spin.setValue(20)
        alpha._atlas_tolerance_spin.setValue(100)
        assert detect.call_count == 1
        assert alpha._atlas_auto_cells == []
        assert alpha._build_manual_params() == params
        assert alpha._preview_request_id == request_id
        assert not alpha._preview_debounce.isActive()
        assert alpha._compare.before_image().cacheKey() == before_key
        assert alpha._compare.after_image().cacheKey() == after_key
        alpha._btn_atlas_rescan.click()
        assert detect.call_count == 2
        assert detect.call_args.kwargs["alpha_threshold"] == 20
        assert detect.call_args.kwargs["seam_tolerance"] == 1.0
        assert alpha._atlas_auto_cells == [(2, 2, 8, 8), (12, 2, 8, 8)]
        alpha._atlas_min_size_spin.setValue(9)
        assert detect.call_count == 2
        alpha._btn_atlas_rescan.click()
        assert detect.call_args.kwargs["min_size"] == 9
        assert alpha._atlas_auto_cells == []


def test_rescan_retains_matching_edits_removals_and_manual_cells(alpha):
    alpha._atlas_threshold_spin.setValue(20)
    alpha._atlas_detect_check.setChecked(True)
    for key, value in zip(("x", "y", "width", "height"), (3, 3, 6, 6)):
        alpha._atlas_cell_spins[key].setValue(value)
    alpha._btn_atlas_update.click()
    alpha._atlas_cell_combo.setCurrentIndex(1)
    alpha._btn_atlas_remove.click()
    for key, value in zip(("x", "y", "width", "height"), (5, 5, 4, 4)):
        alpha._atlas_cell_spins[key].setValue(value)
    alpha._btn_atlas_add.click()
    alpha._atlas_threshold_spin.setValue(21)
    alpha._btn_atlas_rescan.click()
    assert alpha._atlas_auto_cells == [(3, 3, 6, 6)]
    assert alpha._atlas_manual_cells == [(5, 5, 4, 4)]
    assert alpha._atlas_cells == [(3, 3, 6, 6), (5, 5, 4, 4)]
    with patch("src.core.alpha_processor.detect_atlas_cells",
               wraps=detect_atlas_cells) as detect:
        alpha._atlas_min_size_spin.setValue(9)
        assert detect.call_count == 0
        alpha._btn_atlas_rescan.click()
        assert alpha._atlas_auto_cells == []
        assert alpha._atlas_manual_cells == [(5, 5, 4, 4)]
        alpha._atlas_min_size_spin.setValue(4)
        assert detect.call_count == 1
        alpha._btn_atlas_rescan.click()
        assert detect.call_count == 2
        assert alpha._atlas_auto_cells == [(3, 3, 6, 6)]
        assert alpha._atlas_manual_cells == [(5, 5, 4, 4)]


def test_tuning_controls_survive_responsive_reflow_and_are_reachable(app, alpha):
    alpha._atlas_edit_toggle.setChecked(True)
    alpha.setStyleSheet("QWidget { font-size: 24px; }")
    alpha.show()
    controls = (alpha._atlas_threshold_spin, alpha._atlas_tolerance_spin,
                alpha._atlas_min_size_spin)
    for size in ((480, 400), (2400, 1400), (480, 400)):
        alpha.resize(*size)
        for _ in range(60):
            app.processEvents()
        for spin in controls:
            assert spin.isVisible() and spin.isEnabled()
            assert spin.accessibleName() and spin.accessibleDescription()
            assert spin.width() >= spin.minimumSizeHint().width()
            spin.setFocus()
            for _ in range(20):
                app.processEvents()
            assert app.focusWidget() is spin
            viewport = alpha._content_scroll.viewport()
            assert viewport.rect().contains(spin.mapTo(viewport, QPoint()))
            assert viewport.rect().contains(spin.mapTo(viewport, spin.rect().bottomRight()))
        for label in alpha._atlas_tuning_widget.findChildren(QLabel):
            assert label.width() >= label.minimumSizeHint().width()
            assert label.height() >= label.heightForWidth(label.width())
    alpha._atlas_edit_toggle.setFocus()
    QTest.keyClick(alpha._atlas_edit_toggle, Qt.Key.Key_Space)
    assert not alpha._atlas_tuning_widget.isVisible()


def test_tuning_tab_order_follows_editor_to_preview_visual_order(app, alpha):
    alpha._atlas_edit_toggle.setChecked(True)
    alpha._btn_atlas_restore.setEnabled(True)
    alpha.resize(1200, 900)
    alpha.show()
    for _ in range(60):
        app.processEvents()

    sequence = (
        alpha._btn_atlas_restore,
        alpha._atlas_threshold_spin,
        alpha._atlas_tolerance_spin,
        alpha._atlas_min_size_spin,
        alpha._compare,
    )
    visual_y = [control.mapTo(alpha, QPoint()).y() for control in sequence]
    assert visual_y == sorted(visual_y)

    sequence[0].setFocus()
    for control in sequence[1:]:
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
        assert app.focusWidget() is control

    for control in reversed(sequence[:-1]):
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Backtab)
        assert app.focusWidget() is control


def test_evidence_tracks_unedited_scan_through_edits_and_pending_settings(alpha):
    alpha._atlas_threshold_spin.setValue(20)
    with patch("src.core.alpha_processor.detect_atlas_cells",
               wraps=detect_atlas_cells) as detect:
        alpha._atlas_detect_check.setChecked(True)
        evidence = alpha._atlas_evidence_lbl.text()
        assert "2 unedited detected rectangles" in evidence
        assert "estimated 1 row band and 2 column bands" in evidence
        assert "0 between row bands and 1 between column bands" in evidence
        assert "not verified seams" in evidence
        assert "irregular or incomplete" in evidence
        assert alpha._atlas_evidence_lbl.accessibleName()
        assert alpha._atlas_evidence_lbl.accessibleDescription() == evidence

        for key, value in zip(("x", "y", "width", "height"), (3, 3, 6, 6)):
            alpha._atlas_cell_spins[key].setValue(value)
        alpha._btn_atlas_update.click()
        alpha._atlas_cell_combo.setCurrentIndex(1)
        alpha._btn_atlas_remove.click()
        alpha._btn_atlas_add.click()
        alpha._btn_atlas_clear.click()
        assert alpha._atlas_evidence_lbl.text() == evidence
        assert len(alpha._atlas_auto_cells) == 1

        alpha._atlas_min_size_spin.setValue(9)
        assert detect.call_count == 1
        assert evidence in alpha._atlas_evidence_lbl.text()
        assert "changed since that scan" in alpha._atlas_evidence_lbl.text()
        alpha._btn_atlas_rescan.click()
        assert detect.call_count == 2
        assert "0 detected rectangles" in alpha._atlas_evidence_lbl.text()
        assert "inconclusive" in alpha._status_lbl.text()
        alpha._atlas_min_size_spin.setValue(4)
        alpha._btn_atlas_rescan.click()
        assert alpha._atlas_evidence_lbl.text() == evidence
        assert alpha._atlas_auto_cells == [(3, 3, 6, 6)]


def test_incomplete_generated_grid_and_single_axis_bands(alpha):
    data = np.zeros((22, 32, 4), dtype=np.uint8)
    for y, x in ((2, 2), (2, 12), (2, 22), (12, 2), (12, 22)):
        data[y:y + 8, x:x + 8] = (30, 60, 90, 255)
    raw = _pil_to_qimage(Image.fromarray(data, "RGBA"))
    alpha._on_compare_ready(raw, raw)
    alpha._atlas_detect_check.setChecked(True)
    text = alpha._atlas_evidence_lbl.text()
    assert "5 unedited detected rectangles" in text
    assert "estimated 2 row bands and 3 column bands" in text
    assert "1 between row bands and 2 between column bands" in text
    assert "irregular or incomplete" in text

    text = alpha._summarize_atlas_evidence([(0, 0, 4, 4), (0, 8, 4, 4)])
    assert "estimated 2 row bands and 1 column band" in text
    assert "1 between row bands and 0 between column bands" in text
    text = alpha._summarize_atlas_evidence(
        [(0, 0, 6, 4), (4, 3, 6, 4), (10, 15, 4, 4)]
    )
    assert "estimated 2 row bands and 2 column bands" in text
    assert "1 between row bands and 0 between column bands" in text


def test_opaque_grid_evidence_does_not_claim_detection_method(alpha):
    data = np.zeros((20, 20, 4), dtype=np.uint8)
    data[:10, :10] = (255, 0, 0, 255)
    data[:10, 10:] = (0, 255, 0, 255)
    data[10:, :10] = (0, 0, 255, 255)
    data[10:, 10:] = (255, 255, 0, 255)
    raw = _pil_to_qimage(Image.fromarray(data, "RGBA"))
    alpha._on_compare_ready(raw, raw)
    alpha._atlas_detect_check.setChecked(True)
    assert "0 detected rectangles" in alpha._atlas_evidence_lbl.text()
    alpha._atlas_opaque_check.setChecked(True)
    text = alpha._atlas_evidence_lbl.text()
    assert "4 unedited detected rectangles" in text
    assert "estimated 2 row bands and 2 column bands" in text
    assert "0 between row bands and 0 between column bands" in text
    assert "opaque" not in text.lower()


def test_evidence_clears_on_disable_switch_failure_and_no_image(alpha):
    alpha._atlas_threshold_spin.setValue(20)
    alpha._atlas_detect_check.setChecked(True)
    assert not alpha._atlas_evidence_lbl.isHidden()
    alpha._atlas_detect_check.setChecked(False)
    assert alpha._atlas_evidence_lbl.isHidden()
    alpha._atlas_detect_check.setChecked(True)
    with patch("src.core.alpha_processor.detect_atlas_cells", side_effect=ValueError("test")):
        alpha._rescan_atlas()
    assert alpha._atlas_evidence_lbl.isHidden()
    assert "failed" in alpha._status_lbl.text()
    alpha._rescan_atlas()
    assert not alpha._atlas_evidence_lbl.isHidden()
    alpha._on_selection_changed(-1)
    assert alpha._atlas_evidence_lbl.isHidden()
    alpha._status_lbl.setText("Waiting for preview")
    alpha._rescan_atlas()
    assert "rescan complete" not in alpha._status_lbl.text().lower()
    alpha._preview_path = "different.png"
    alpha._on_compare_failed("test failure")
    assert alpha._atlas_evidence_lbl.isHidden()


def test_evidence_replaced_on_image_switch_and_cleared_with_queue(alpha, tmp_path):
    alpha._atlas_threshold_spin.setValue(20)
    alpha._atlas_detect_check.setChecked(True)
    assert "2 unedited detected rectangles" in alpha._atlas_evidence_lbl.text()
    source = tmp_path / "new-grid.png"
    data = np.zeros((22, 12, 4), dtype=np.uint8)
    data[2:10, 2:10] = (20, 40, 60, 255)
    data[12:20, 2:10] = (20, 40, 60, 255)
    Image.fromarray(data, "RGBA").save(source)
    alpha._file_list.addItem(str(source))
    alpha._file_list.setCurrentRow(0)
    assert alpha._atlas_evidence_lbl.isHidden()
    alpha._preview_debounce.stop()
    alpha._on_compare_ready(_pil_to_qimage(Image.fromarray(data, "RGBA")),
                            _pil_to_qimage(Image.fromarray(data, "RGBA")))
    assert "estimated 2 row bands and 1 column band" in alpha._atlas_evidence_lbl.text()
    alpha._clear_atlas_edits()
    assert "estimated 2 row bands and 1 column band" in alpha._atlas_evidence_lbl.text()
    alpha._file_list.clear()
    assert alpha._atlas_evidence_lbl.isHidden()


def test_evidence_wraps_accessibly_in_compact_layout(app, alpha):
    alpha._atlas_threshold_spin.setValue(20)
    alpha._atlas_detect_check.setChecked(True)
    alpha.setStyleSheet("QWidget { font-size: 24px; }")
    alpha.resize(480, 400)
    alpha.show()
    for _ in range(60):
        app.processEvents()
    label = alpha._atlas_evidence_lbl
    assert label.isVisible()
    assert label.wordWrap()
    assert label.height() >= label.heightForWidth(label.width())
    assert label.accessibleDescription() == label.text()
