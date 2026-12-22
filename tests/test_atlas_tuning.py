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
