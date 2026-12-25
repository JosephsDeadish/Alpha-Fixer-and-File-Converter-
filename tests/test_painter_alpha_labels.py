import json
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.selective_alpha_processor import apply_selective_alpha
from src.core.settings_manager import SettingsManager
from src.ui.selective_alpha_tool import SelectiveAlphaTool


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def painter(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        widget = SelectiveAlphaTool(settings)
        with patch("src.ui.selective_alpha_tool.Image.open",
                   side_effect=lambda _: Image.new("RGBA", (220, 100), (90, 80, 70, 255))):
            assert widget._canvas.load_image("memory")
        canvas = widget._canvas
        canvas._masks[0][10:90, 10:80] = 1
        canvas._masks[1][10:90, 130:200] = 1
        canvas.set_zone_alpha_label(0, 0)
        canvas.set_zone_alpha_label(1, 123)
        canvas._zoom, canvas._pan_x, canvas._pan_y = 1, 0, 0
        yield widget, settings
        widget.close()
        settings.sync()


def render_labels(canvas, color=Qt.GlobalColor.transparent):
    image = QImage(400, 180, QImage.Format.Format_ARGB32)
    image.fill(color)
    painter = QPainter(image)
    canvas._draw_alpha_labels(painter)
    painter.end()
    return image


def has_ink(image, left, right):
    return any(image.pixelColor(x, y).alpha() for x in range(left, right) for y in range(image.height()))


def test_visibility_selection_and_zero_alpha_labels(painter):
    widget, _ = painter
    c = widget._canvas
    assert not c._show_alpha_labels
    assert not has_ink(render_labels(c), 0, 220)
    widget._history_overlay._chk_labels.setChecked(True)
    c._rebuild_composite()
    assert has_ink(render_labels(c), 0, 110)
    assert has_ink(render_labels(c), 110, 220)
    c.set_zone_visible(1, False)
    assert not has_ink(render_labels(c), 110, 220)
    c.set_zone_visible(1, True)
    c.set_alpha_label_selected_only(True)
    assert has_ink(render_labels(c), 0, 110)
    assert not has_ink(render_labels(c), 110, 220)
    with patch.object(c, "update", wraps=c.update) as update:
        c.set_active_zone(1)
        update.assert_called_once()
    assert not has_ink(render_labels(c), 0, 110)
    assert has_ink(render_labels(c), 110, 220)
    c.set_zone_visible(1, False)
    assert not has_ink(render_labels(c), 0, 220)
    widget._history_overlay._chk_labels.setChecked(False)
    assert not has_ink(render_labels(c), 0, 220)
    widget._history_overlay._chk_labels.setChecked(True)
    widget._active_zone_combo.setCurrentIndex(1)
    widget._active_zone_combo.setCurrentIndex(0)
    assert has_ink(render_labels(c), 0, 110)
    assert not has_ink(render_labels(c), 110, 220)


def test_solid_background_and_preview_options_do_not_change_edits(painter):
    widget, _ = painter
    c = widget._canvas
    c.set_show_alpha_labels(True)
    c._rebuild_composite()
    c._composite_dirty = False
    masks = [mask.copy() for mask in c._masks]
    source = np.array(c.get_source_image())
    with apply_selective_alpha(c.get_source_image(), masks, c._zone_alphas) as result:
        pixels = np.array(result)
    plain = render_labels(c, Qt.GlobalColor.red)
    widget._alpha_label_background_chk.setChecked(True)
    widget._alpha_label_selected_chk.setChecked(True)
    widget._alpha_label_size_spin.setValue(20)
    background = render_labels(c, Qt.GlobalColor.red)
    assert not any(plain.pixelColor(x, y) == QColor("black") for x in range(110) for y in range(100))
    assert any(background.pixelColor(x, y) == QColor("black") for x in range(110) for y in range(100))
    assert not c._composite_dirty and not c._undo_stack and not c._redo_stack
    np.testing.assert_array_equal(np.array(c.get_source_image()), source)
    for before, after in zip(masks, c._masks):
        np.testing.assert_array_equal(before, after)
    with apply_selective_alpha(c.get_source_image(), c._masks, c._zone_alphas) as result:
        np.testing.assert_array_equal(np.array(result), pixels)


class RecordingPainter:
    def __init__(self, painter):
        self.painter = painter
        self.sizes = []
        self.heights = []

    def setFont(self, font):
        self.sizes.append(font.pointSize())
        self.painter.setFont(font)
        self.heights.append(self.painter.fontMetrics().height())

    def __getattr__(self, name):
        return getattr(self.painter, name)


def test_zoom_bounds_and_application_font_minimum(painter, app):
    c = painter[0]._canvas
    c.set_show_alpha_labels(True)
    c._rebuild_composite()
    original = QFont(app.font())
    try:
        large = QFont(original)
        large.setPointSize(26)
        app.setFont(large)
        c.set_alpha_label_size(999)
        assert c._alpha_label_size == 24
        for zoom in (0.05, 32):
            c._zoom = zoom
            image = QImage(400, 180, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            qp = QPainter(image)
            recording = RecordingPainter(qp)
            c._draw_alpha_labels(recording)
            qp.end()
            assert recording.sizes and all(26 <= size <= 32 for size in recording.sizes)
        c.set_alpha_label_size(-1)
        assert c._alpha_label_size == 8
        app.setFont(original)
        c._zoom = 1
        sizes = []
        for requested in (8, 24):
            c.set_alpha_label_size(requested)
            image = QImage(400, 180, QImage.Format.Format_ARGB32)
            qp = QPainter(image)
            recording = RecordingPainter(qp)
            c._draw_alpha_labels(recording)
            qp.end()
            sizes.append(max(recording.sizes))
        assert sizes[1] > sizes[0]
    finally:
        app.setFont(original)


@pytest.mark.parametrize("source", ["stylesheet", "application"])
def test_pixel_font_minimum_is_respected_in_rendering(painter, app, source):
    widget, _ = painter
    c = widget._canvas
    old_font = QFont(app.font())
    try:
        if source == "stylesheet":
            widget.setStyleSheet("QWidget { font-size: 32px; }")
            widget.show()
            app.processEvents()
            ui_font = c.font()
        else:
            font = QFont(old_font)
            font.setPixelSize(32)
            app.setFont(font)
            ui_font = app.font()
        assert ui_font.pixelSize() == 32 and ui_font.pointSize() == -1
        c.set_show_alpha_labels(True)
        c._rebuild_composite()
        c.set_alpha_label_size(8)
        c._zoom = 0.05
        image = QImage(400, 180, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        qp = QPainter(image)
        recording = RecordingPainter(qp)
        c._draw_alpha_labels(recording)
        qp.end()
        assert recording.heights
        assert min(recording.heights) >= QFontMetrics(ui_font, image).height()
    finally:
        app.setFont(old_font)


def test_settings_restore_live_changes_and_backup_validation(painter, tmp_path):
    widget, settings = painter
    assert widget._alpha_label_size_spin.value() == 10
    assert not widget._alpha_label_background_chk.isChecked()
    assert not widget._alpha_label_selected_chk.isChecked()
    assert not widget._tool_labels_toggle.isChecked()
    widget._history_overlay.set_labels_checked(True)
    widget._alpha_label_size_spin.setValue(18)
    widget._alpha_label_background_chk.setChecked(True)
    widget._alpha_label_selected_chk.setChecked(True)
    widget._tool_labels_toggle.setChecked(True)
    widget._stabilization_spin.setValue(6)
    widget._brush_dynamics_spins["hardness"].setValue(63)
    widget._brush_dynamics_spins["opacity"].setValue(74)
    widget._brush_dynamics_spins["flow"].setValue(38)
    widget._brush_dynamics_spins["spacing"].setValue(17)
    widget._brush_dynamics_spins["feather"].setValue(4)
    settings.set("sa_brush_presets", json.dumps([
        {"name": "Contour", "values": widget._brush_profile()}
    ]))
    widget._save_settings()
    backup = tmp_path / "backup.json"
    settings.export_settings(str(backup))
    widget._history_overlay.set_labels_checked(False)
    widget._alpha_label_size_spin.setValue(8)
    widget._alpha_label_background_chk.setChecked(False)
    widget._alpha_label_selected_chk.setChecked(False)
    widget._tool_labels_toggle.setChecked(False)
    widget._stabilization_spin.setValue(0)
    widget._brush_dynamics_spins["hardness"].setValue(100)
    settings.set("sa_brush_presets", "[]")
    settings.import_settings(str(backup))
    widget._restore_settings()
    c = widget._canvas
    assert c._show_alpha_labels and c._alpha_label_size == 18
    assert c._alpha_label_background and c._alpha_label_selected_only
    assert widget._tool_labels_toggle.isChecked()
    assert settings.get("sa_tool_labels") is True
    assert widget._stabilization_spin.value() == 6
    assert widget._canvas._brush_stabilization == 6
    assert widget._brush_dynamics_spins["hardness"].value() == 63
    assert widget._brush_dynamics_spins["opacity"].value() == 74
    assert widget._brush_dynamics_spins["flow"].value() == 38
    assert widget._brush_dynamics_spins["spacing"].value() == 17
    assert widget._brush_dynamics_spins["feather"].value() == 4
    assert widget._brush_preset_combo.findText("Contour") >= 0
    reloaded_settings = SettingsManager()
    assert reloaded_settings.get("sa_tool_labels") is True
    reloaded_settings.sync()
    backup.write_text(json.dumps({"sa_alpha_label_size": 25}), encoding="utf-8")
    with pytest.raises(ValueError):
        settings.import_settings(str(backup))
    assert settings.get("sa_alpha_label_size") == 18


@pytest.mark.parametrize("point_size,size", [(10, (480, 400)), (24, (480, 400)), (24, (1100, 800))])
def test_keyboard_and_compact_large_font_controls(painter, app, point_size, size):
    widget, _ = painter
    old_font = QFont(app.font())
    try:
        font = QFont(old_font)
        font.setPointSize(point_size)
        app.setFont(font)
        widget.resize(*size)
        widget.show()
        widget._inspector_tabs.setCurrentIndex(3)
        widget._label_options_toggle.setFocus()
        QTest.keyClick(widget._label_options_toggle, Qt.Key.Key_Space)
        QTest.qWait(60)
        assert widget._label_options_toggle.isChecked()
        assert widget._controls_scroll.horizontalScrollBar().maximum() == 0
        for control in (widget._alpha_label_size_spin, widget._alpha_label_background_chk,
                        widget._alpha_label_selected_chk):
            widget._controls_scroll.ensureWidgetVisible(control)
            app.processEvents()
            assert control.isVisible() and control.accessibleName() and control.accessibleDescription()
            assert control.width() >= control.sizeHint().width()
        widget._alpha_label_background_chk.setFocus()
        QTest.keyClick(widget._alpha_label_background_chk, Qt.Key.Key_Space)
        assert widget._canvas._alpha_label_background
        widget._alpha_label_size_spin.setFocus()
        QTest.keyClick(widget._alpha_label_size_spin, Qt.Key.Key_Up)
        assert widget._canvas._alpha_label_size == 11
    finally:
        app.setFont(old_font)
