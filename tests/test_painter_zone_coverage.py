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


def test_open_updates_detected_zone_coverage_immediately(painter):
    widget, path = painter
    pixels = np.full((10, 12, 4), (40, 50, 60, 255), dtype=np.uint8)
    pixels[:, :6, 3] = 64
    Image.fromarray(pixels).save(path)
    assert widget.open_image_path(str(path))
    canvas = widget._canvas
    active = canvas.get_active_zone()
    text = widget._zone_coverage_lbl.text()
    assert widget._active_zone_combo.currentText() in text
    assert f"Alpha: {canvas._zone_alphas[active]} / 255" in text
    count = int(np.count_nonzero(canvas._masks[active]))
    assert count > 0
    assert f"{count:,} / {canvas._img_w * canvas._img_h:,} pixels" in text
    assert not widget._zone_coverage_timer.isActive()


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


def test_zone_alpha_output_preserves_exact_values_and_uncovered_pixels():
    source = Image.new("RGBA", (4, 1))
    source.putdata([
        (20, 30, 40, 7), (20, 30, 40, 19),
        (20, 30, 40, 130), (20, 30, 40, 211),
    ])
    masks = [np.zeros((1, 4), dtype=bool) for _ in range(40)]
    masks[0][0, 0] = True
    masks[1][0, 1] = True
    masks[2][0, 2] = True
    alphas = [128] * 40
    alphas[:3] = [0, 96, 255]
    with apply_selective_alpha(source, masks, alphas) as result:
        assert [result.getpixel((x, 0))[3] for x in range(4)] == [0, 96, 255, 211]
    source.close()


def test_legacy_mask_values_remain_binary_without_soft_coverage_provenance(painter):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    legacy = np.zeros((10, 12), dtype=np.uint8)
    legacy[0, :4] = [1, 7, 96, 255]
    assert canvas.set_mask_from_array(0, legacy)
    assert not canvas._soft_coverage_zones[0]
    coverage = canvas.get_masks_for_output()[0]
    assert coverage.dtype == np.bool_
    assert coverage[0, :4].all()
    with apply_selective_alpha(
        canvas.get_source_image(), canvas.get_masks_for_output(),
        [96] + [128] * 39,
    ) as result:
        assert [result.getpixel((x, 0))[3] for x in range(4)] == [96] * 4


def test_fractional_brush_coverage_previews_and_blends_with_source_alpha(painter):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    canvas._brush_hardness = 0
    canvas._brush_opacity = 50
    canvas._brush_flow = 50
    canvas._brush_feather = 2
    mask = canvas._masks[0]
    canvas._stamp_brush(mask, 6, 5, 3)
    center = int(mask[5, 6])
    assert 2 <= center < 255
    assert np.count_nonzero(mask) > 1

    with apply_selective_alpha(
        canvas.get_source_image(), canvas.get_all_masks(),
        [96] + [128] * 39,
    ) as result:
        source_alpha = canvas.get_source_image().getpixel((6, 5))[3]
        expected = round(
            int(source_alpha) * (1 - int(center) / 255)
            + 96 * int(center) / 255
        )
        assert result.getpixel((6, 5))[3] == expected

    preview = canvas._rebuild_composite()
    source_rgb = canvas.get_source_image().getpixel((6, 5))[0]
    preview_red = preview.pixelColor(6, 5).red()
    assert source_rgb != preview_red
    painted_before_erase = mask.copy()
    canvas._stamp_brush(mask, 6, 5, 3, erase=True)
    assert np.all(mask <= painted_before_erase)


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


def test_completed_brush_stroke_refreshes_coverage_and_stabilizes_path(painter, app):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    widget.resize(1100, 800)
    widget.show()
    app.processEvents()
    canvas._zoom, canvas._pan_x, canvas._pan_y = 10, 0, 0
    canvas.set_brush_size(1)
    canvas.set_brush_stabilization(4)

    def point(x, y):
        return QPoint(x * 10 + 2, y * 10 + 2)

    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point(2, 2))
    QTest.mouseMove(canvas, point(10, 2))
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point(10, 2))

    painted = canvas._masks[0]
    assert np.count_nonzero(painted) > 0
    assert np.nonzero(painted)[1].max() < 10
    expected = int(np.count_nonzero(painted))
    assert f"{expected:,} / 120 pixels" in widget._zone_coverage_lbl.text()
    assert not widget._zone_coverage_timer.isActive()
    assert len(canvas._undo_stack) == 1

    canvas.undo_mask()
    flush()
    assert "0 / 120 pixels" in widget._zone_coverage_lbl.text()
    canvas.redo_mask()
    flush()
    assert f"{expected:,} / 120 pixels" in widget._zone_coverage_lbl.text()


@pytest.mark.parametrize("radial", [False, True])
def test_gradient_coverage_preview_apply_and_history(painter, radial):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    canvas._brush_opacity = 100
    canvas._brush_flow = 100
    start, end = (2, 5), (10, 5)
    coverage = canvas._gradient_coverage(start, end, radial=radial)
    if radial:
        assert coverage[5, 2] == 255
        assert coverage[5, 10] == 0
        assert 120 <= coverage[5, 6] <= 136
        canvas.set_tool("radial_gradient")
    else:
        assert coverage[5, 2] == 255
        assert coverage[5, 6] in range(120, 136)
        assert coverage[5, 10] == 0
        canvas.set_tool("linear_gradient")
    preview = canvas._build_drag_preview(start, end)
    assert preview.pixelColor(2, 5).alpha() > preview.pixelColor(10, 5).alpha()
    before = canvas._masks[0].copy()
    canvas._paint_gradient(canvas._masks[0], start, end, radial=radial)
    canvas._soft_coverage_zones[0] = True
    assert not np.array_equal(canvas._masks[0], before)
    center = canvas._masks[0][5, 6]
    with apply_selective_alpha(
        canvas.get_source_image(), canvas.get_masks_for_output(),
        [96] + [128] * 39,
    ) as result:
        source_alpha = canvas.get_source_image().getpixel((6, 5))[3]
        expected = round(
            int(source_alpha) * (1 - int(center) / 255)
            + 96 * int(center) / 255
        )
        assert result.getpixel((6, 5))[3] == expected
    # The drag workflow snapshots before painting the gradient.
    canvas._masks[0] = before.copy()
    canvas._soft_coverage_zones[0] = False
    canvas._push_history()
    canvas._paint_gradient(canvas._masks[0], start, end, radial=radial)
    canvas.undo_mask()
    np.testing.assert_array_equal(canvas._masks[0], before)
    canvas.redo_mask()
    assert not np.array_equal(canvas._masks[0], before)


def test_gradient_preserves_full_binary_coverage_and_never_promotes_one_to_full(painter):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    canvas._soft_coverage_zones[0] = True
    canvas._masks[0][5, 2] = 1
    canvas._brush_opacity = 1
    canvas._brush_flow = 100
    canvas.set_zone_alpha_label(0, 0)
    assert canvas._gradient_coverage((0, 5), (11, 5), radial=False)[5, 8] == 1
    canvas._push_history()
    canvas._paint_gradient(canvas._masks[0], (0, 5), (11, 5), radial=False)
    assert canvas._masks[0][5, 2] == 255
    assert canvas._masks[0][5, 8] == 2
    with apply_selective_alpha(canvas.get_source_image(), canvas.get_masks_for_output(),
                               canvas._zone_alphas) as output:
        assert output.getpixel((2, 5))[3] == 0
        assert output.getpixel((8, 5))[3] == 253
    canvas.undo_mask()
    assert canvas._masks[0][5, 2] == 1 and canvas._masks[0][5, 8] == 0
    canvas.redo_mask()
    assert canvas._masks[0][5, 2] == 255 and canvas._masks[0][5, 8] == 2


def test_symmetry_and_restore_alpha_respect_locks_and_undo(painter, app):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    canvas.set_brush_symmetry("horizontal")
    canvas._stamp_brush(canvas._masks[0], 2, 5, 1)
    assert canvas._masks[0][5, 2] > 0
    assert canvas._masks[0][5, 9] > 0

    canvas._masks[1][5, 6] = 255
    canvas._masks[2][5, 7] = 255
    canvas._zone_locked[2] = True
    before = [mask.copy() for mask in canvas._masks]
    widget.resize(1100, 800)
    widget.show()
    app.processEvents()
    canvas._zoom, canvas._pan_x, canvas._pan_y = 10, 0, 0
    canvas.set_brush_size(1)
    canvas.set_tool("restore")
    point = QPoint(6 * 10 + 2, 5 * 10 + 2)
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point)
    assert canvas._masks[1][5, 6] == 0
    assert canvas._masks[2][5, 7] == before[2][5, 7]
    with apply_selective_alpha(
        canvas.get_source_image(), canvas.get_masks_for_output(),
        [96] * 40,
    ) as restored:
        assert restored.getpixel((6, 5))[3] == canvas.get_source_image().getpixel((6, 5))[3]
    canvas.undo_mask()
    for before_mask, current in zip(before, canvas._masks):
        np.testing.assert_array_equal(current, before_mask)


def test_gradient_tool_drag_commits_one_undoable_mask(painter, app):
    widget, path = painter
    canvas = widget._canvas
    assert canvas.load_image(str(path))
    widget.resize(1100, 800)
    widget.show()
    app.processEvents()
    canvas._zoom, canvas._pan_x, canvas._pan_y = 10, 0, 0
    canvas._brush_opacity = canvas._brush_flow = 100
    widget._tool_btns["linear_gradient"].click()

    def point(x, y):
        return QPoint(x * 10 + 2, y * 10 + 2)

    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point(2, 5))
    QTest.mouseMove(canvas, point(10, 5))
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point(10, 5))
    mask = canvas._masks[0]
    assert canvas._soft_coverage_zones[0]
    assert mask[5, 2] == 255 and mask[5, 10] == 0
    assert 120 <= mask[5, 6] <= 136
    assert len(canvas._undo_stack) == 1
    canvas.undo_mask()
    assert not canvas._masks[0].any()
    canvas.redo_mask()
    assert canvas._masks[0][5, 6] > 0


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
