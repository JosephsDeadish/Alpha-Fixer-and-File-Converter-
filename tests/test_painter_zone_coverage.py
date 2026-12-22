from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.selective_alpha_processor import apply_selective_alpha
from src.ui.selective_alpha_tool import SelectiveAlphaTool


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def painter(app, tmp_path):
    widget = SelectiveAlphaTool()
    path = tmp_path / "source.png"
    Image.new("RGBA", (12, 10), (40, 50, 60, 255)).save(path)
    yield widget, path
    widget.close()


def flush():
    QTest.qWait(70)


def test_coverage_semantics_selection_and_nonmutation(painter):
    widget, path = painter
    c = widget._canvas
    assert widget._zone_coverage_lbl.text() == "No image loaded."
    assert c.load_image(str(path))
    assert "0 / 120 pixels (0.00%)" in widget._zone_coverage_lbl.text()
    mask = np.zeros((10, 12), dtype=np.uint8)
    mask[0, :4] = [1, 2, 128, 255]
    assert c.set_mask_from_array(0, mask)
    assert c.set_mask_from_array(1, np.ones_like(mask))
    c.set_zone_alpha_label(0, 0)
    c.set_zone_visible(0, False)
    widget._on_ze_name_edited("<Trees>")
    before_masks = c.get_all_masks()
    undo, redo = len(c._undo_stack), len(c._redo_stack)
    with apply_selective_alpha(c.get_source_image(), [m.astype(bool) for m in before_masks],
                               c._zone_alphas) as output:
        expected = np.array(output)
    flush()
    text = widget._zone_coverage_lbl.text()
    assert "<Trees>" in text and "Alpha: 0 / 255" in text
    assert "4 / 120 pixels (3.33%)" in text
    assert widget._zone_coverage_lbl.textFormat() == Qt.TextFormat.PlainText
    assert "not opacity" in widget._zone_coverage_lbl.accessibleDescription().lower()
    assert (len(c._undo_stack), len(c._redo_stack)) == (undo, redo)
    for before, after in zip(before_masks, c._masks):
        np.testing.assert_array_equal(before, after)
    with apply_selective_alpha(c.get_source_image(), c.get_masks_as_bool(), c._zone_alphas) as output:
        np.testing.assert_array_equal(np.array(output), expected)

    widget._active_zone_combo.setCurrentIndex(1)
    flush()
    assert "zone 2" in widget._zone_coverage_lbl.text().lower()
    assert "120 / 120 pixels (100.00%)" in widget._zone_coverage_lbl.text()
    c.set_active_zone(0)
    flush()
    assert "4 / 120 pixels" in widget._zone_coverage_lbl.text()
    widget._active_zone_combo.setCurrentIndex(0)
    c.set_zone_color(0, 0, 0, 255)
    widget._on_ze_name_edited("")
    flush()
    assert "Blue" in widget._zone_coverage_lbl.text()
    assert "4 / 120 pixels" in widget._zone_coverage_lbl.text()


def test_lifecycle_and_coalesced_cache(painter, app):
    widget, path = painter
    c = widget._canvas
    assert not c.load_image(str(path.parent / "missing.png"))
    assert widget._zone_coverage_lbl.text() == "No image loaded."
    assert c.load_image(str(path))
    mask = np.ones((10, 12), dtype=np.uint8)
    assert c.set_mask_from_array(0, mask)
    flush()
    count_nonzero = np.count_nonzero
    with patch("src.ui.selective_alpha_tool.np.count_nonzero", wraps=count_nonzero) as count:
        for _ in range(20):
            c.mask_changed.emit(0)
        assert count.call_count == 0
        flush()
        assert count.call_count == 1
        c.set_zone_alpha_label(0, 12)
        c.set_zone_color(0, 255, 0, 0)
        flush()
        assert count.call_count == 1
        c.cursor_moved.emit(1, 1)
        app.processEvents()
        assert count.call_count == 1
        c.set_active_zone(1)
        flush()
        assert count.call_count == 2
        c.set_active_zone(0)
        flush()
        assert count.call_count == 2
        c.mask_changed.emit(1)
        flush()
        assert count.call_count == 2
        c.set_active_zone(1)
        flush()
        assert count.call_count == 3

    assert not c.load_image(str(path.parent / "missing.png"))
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.set_active_zone(0)
    flush()
    assert "120 / 120 pixels" in widget._zone_coverage_lbl.text()
    assert c.load_image(str(path))  # same dimensions, new empty masks
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.mask_changed.emit(0)
    assert widget._zone_coverage_timer.isActive()
    c.unload_image()
    assert not widget._zone_coverage_timer.isActive()
    assert widget._zone_coverage_lbl.text() == "No image loaded."
    flush()
    assert widget._zone_coverage_lbl.text() == "No image loaded."
    c.load_image(str(path))
    c.mask_changed.emit(0)
    widget.close()
    assert not widget._zone_coverage_timer.isActive()
    assert widget._zone_coverage_lbl.text() == "No image loaded."


def test_drawing_fill_transform_paste_clear_and_history(painter, app):
    widget, path = painter
    c = widget._canvas
    assert c.load_image(str(path))
    widget.resize(1100, 800)
    widget.show()
    app.processEvents()
    c._zoom, c._pan_x, c._pan_y = 10, 0, 0

    def point(x, y):
        return QPoint(x * 10 + 2, y * 10 + 2)

    def gesture(tool, start, end):
        c.set_tool(tool)
        QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=point(*start))
        QTest.mouseMove(c, point(*end))
        QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=point(*end))
        flush()
        expected = np.count_nonzero(c._masks[0])
        assert f"{expected:,} / 120 pixels" in widget._zone_coverage_lbl.text()
        return expected

    c.set_brush_size(1)
    assert gesture("freehand", (2, 2), (5, 2)) > 0
    assert gesture("transform", (2, 2), (11, 2)) < 20
    assert gesture("fill", (0, 0), (0, 0)) > 0
    mask = np.zeros((10, 12), dtype=np.uint8)
    mask[:2, :3] = 9
    assert c.set_mask_from_array(0, mask)
    flush()
    assert "6 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.clear_mask(0)
    flush()
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.undo_mask()
    flush()
    assert "6 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.redo_mask()
    flush()
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    assert c.set_all_masks([mask, np.ones_like(mask)], alpha_zones=(0,))
    c.set_zone_alpha_label(0, 40)
    flush()
    assert "6 / 120 pixels" in widget._zone_coverage_lbl.text()
    c.undo_mask()
    flush()
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    assert "Alpha: 255 / 255" in widget._zone_coverage_lbl.text()
    c.redo_mask()
    flush()
    assert "6 / 120 pixels" in widget._zone_coverage_lbl.text()
    assert "Alpha: 40 / 255" in widget._zone_coverage_lbl.text()


@pytest.mark.parametrize("theme", ["", "QWidget { color: white; background: #222; }"])
@pytest.mark.parametrize("size", [(480, 400), (1100, 800)])
def test_accessible_wrapping_at_large_fonts(painter, app, theme, size):
    widget, path = painter
    old_font = QFont(app.font())
    try:
        font = QFont(old_font)
        font.setPointSize(24)
        app.setFont(font)
        widget.setStyleSheet(theme)
        assert widget._canvas.load_image(str(path))
        widget.resize(*size)
        widget.show()
        QTest.qWait(100)
        label = widget._zone_coverage_lbl
        widget._controls_scroll.ensureWidgetVisible(label)
        app.processEvents()
        assert label.isVisible() and label.wordWrap()
        assert label.accessibleName() and label.accessibleDescription()
        assert label.height() >= label.heightForWidth(label.width())
        assert widget._controls_scroll.horizontalScrollBar().maximum() == 0
        widget._active_zone_combo.setFocus()
        QTest.keyClick(widget._active_zone_combo, Qt.Key.Key_Down)
        flush()
        assert widget._canvas.get_active_zone() == 1
        assert "zone 2" in label.text().lower()
    finally:
        app.setFont(old_font)
