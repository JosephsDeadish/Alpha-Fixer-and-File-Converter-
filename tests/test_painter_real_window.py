import os
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.settings_manager import SettingsManager
from src.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(params=[False, True], ids=["effects-off", "effects-on"])
def workspace(app, tmp_path, request):
    old_font, old_style = QFont(app.font()), app.styleSheet()
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        settings.set("click_effects_enabled", request.param)
        settings.set("effects_disabled", not request.param)
        settings.set("theme", "Panda Light" if request.param else "Panda Dark")
        settings.set("history_track_selective_alpha", False)
        window = MainWindow(settings)
    window.resize(1200, 800)
    painter = window._selective_alpha_tab
    window._tabs.setCurrentWidget(painter)
    window.show()
    QTest.qWait(150)
    yield painter, tmp_path
    window.close()
    sip.delete(window)
    settings.sync()
    sip.delete(settings._qs)
    app.setFont(old_font)
    app.setStyleSheet(old_style)


def image_point(canvas, x, y):
    return QPoint(round(canvas._pan_x + (x + .5) * canvas._zoom),
                  round(canvas._pan_y + (y + .5) * canvas._zoom))


def gesture(canvas, start, end):
    start = image_point(canvas, *start)
    end = image_point(canvas, *end)
    target = QApplication.widgetAt(canvas.mapToGlobal(start))
    assert target is canvas
    assert QApplication.widgetAt(canvas.mapToGlobal(end)) is canvas
    QTest.mousePress(target, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(target, end, delay=10)
    QTest.mouseRelease(target, Qt.MouseButton.LeftButton, pos=end)
    QTest.qWait(80)


@pytest.mark.parametrize("tool", ["freehand", "line", "rect", "ellipse"])
def test_real_window_paints_copies_saves_and_undoes(workspace, tool):
    painter, path = workspace
    source = path / "source.png"
    output = path / "output.png"
    pixels = np.full((128, 128, 4), (40, 50, 60, 211), dtype=np.uint8)
    Image.fromarray(pixels).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    assert not canvas.is_zone_locked(0)
    assert not canvas._masks[0].any()
    assert canvas._zone_visible[0]
    painter._ze_alpha_spin.setValue(96)
    canvas.set_brush_size(2)
    painter._tool_btns[tool].click()
    gesture(canvas, (45, 50), (70, 70))
    mask = canvas._masks[0].copy()
    count = int(np.count_nonzero(mask))
    assert count > 0
    if tool == "rect":
        expected_mask = np.zeros_like(mask)
        expected_mask[50:71, 45:71] = 1
        np.testing.assert_array_equal(mask, expected_mask)
    assert f"{count:,} / 16,384 pixels" in painter._zone_coverage_lbl.text()
    y, x = np.argwhere(mask > 0)[0]
    assert canvas._rebuild_composite().pixelColor(int(x), int(y)) != canvas._src_qimage.pixelColor(int(x), int(y))
    painter._ze_copy_btn.click()
    np.testing.assert_array_equal(painter._mask_clipboard, mask)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported, Image.open(source) as original:
        actual = np.asarray(exported)
        expected = pixels.copy()
        strength = (np.where(mask == 1, 255, mask).astype(np.float32) / 255
                    if canvas._soft_coverage_zones[0] else (mask > 0).astype(np.float32))
        expected[:, :, 3] = np.rint(211 * (1 - strength) + 96 * strength).astype(np.uint8)
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(np.asarray(original), pixels)
    canvas.undo_mask()
    assert not canvas._masks[0].any()


def test_locked_zone_and_transparent_highlight(workspace):
    painter, path = workspace
    source = path / "transparent.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 0)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    assert painter._history_overlay._chk_highlight.isChecked()
    assert canvas._show_zero_alpha
    canvas.set_zone_locked(0, True)
    gesture(canvas, (90, 75), (105, 75))
    assert not canvas._masks[0].any()
    canvas.set_zone_locked(0, False)
    painter._ze_alpha_spin.setValue(0)
    gesture(canvas, (90, 75), (105, 75))
    assert canvas._masks[0].any()
    assert canvas._rebuild_composite().pixelColor(90, 75).alpha() > 0
    painter._ze_alpha_spin.setValue(96)
    with patch("main.log_action"):
        assert painter._on_apply()
    assert painter._result_img.getpixel((90, 75)) == (40, 50, 60, 96)
    assert painter._result_img.getpixel((0, 0)) == (40, 50, 60, 0)
    canvas.undo_mask()
    assert not canvas._masks[0].any()


def test_new_zone_is_editable_and_protection_explains_blocked_paint(workspace):
    painter, path = workspace
    source = path / "new-zone.png"
    output = path / "new-zone-output.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 211)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    index = painter._zone_count
    canvas.set_zone_locked(index, True)
    canvas.set_zone_visible(index, False)
    canvas.set_zone_output_enabled(index, False)
    painter._btn_zone_add.click()
    assert canvas.get_active_zone() == index
    assert not canvas.is_zone_locked(index)
    assert canvas._zone_visible[index]
    assert canvas._zone_output_enabled[index]
    assert painter._zone_layers.isColumnHidden(2)
    painter._ze_alpha_spin.setValue(0)
    assert "α 0" in painter.get_status_bar_text()
    gesture(canvas, (50, 50), (70, 50))
    assert canvas._masks[index].any()
    painter._zone_advanced_toggle.setChecked(True)
    assert not painter._zone_layers.isColumnHidden(2)
    painter._zone_layers.item(index, 2).setCheckState(Qt.CheckState.Checked)
    before = canvas._masks[index].copy()
    gesture(canvas, (50, 80), (70, 80))
    np.testing.assert_array_equal(before, canvas._masks[index])
    assert "protected from editing" in painter.get_status_bar_text()
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported:
        assert exported.getpixel((60, 50))[3] == 0
        assert exported.getpixel((60, 80))[3] == 211


def test_polygon_completion_and_escape_are_explained_and_undoable(workspace):
    painter, path = workspace
    source = path / "polygon.png"
    Image.new("RGBA", (128, 128), (30, 60, 90, 211)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._tool_btns["polygon"].click()
    canvas.setFocus()
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=image_point(canvas, 40, 40))
    QTest.keyClick(canvas, Qt.Key.Key_Return)
    assert "at least three" in painter.get_status_bar_text()
    assert len(canvas._poly_pts) == 1
    for point in ((70, 40), (55, 70)):
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=image_point(canvas, *point))
    QTest.keyClick(canvas, Qt.Key.Key_Return)
    assert not canvas._poly_pts
    assert canvas._masks[0][50, 55] != 0
    canvas.undo_mask()
    assert not canvas._masks[0].any()
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=image_point(canvas, 40, 40))
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert not canvas._poly_pts
    assert not canvas._masks[0].any()
    assert "cancelled" in painter.get_status_bar_text()


def test_fill_on_edge_explains_block_without_discarding_redo(workspace):
    painter, path = workspace
    source = path / "edge.png"
    pixels = np.full((128, 128, 4), (30, 60, 90, 255), dtype=np.uint8)
    pixels[:, 64:] = (230, 220, 210, 255)
    Image.fromarray(pixels).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._tool_btns["rect"].click()
    gesture(canvas, (40, 40), (50, 50))
    canvas.undo_mask()
    undo, redo = tuple(canvas._undo_stack), tuple(canvas._redo_stack)
    assert redo
    painter._tool_btns["fill"].click()
    gesture(canvas, (64, 50), (64, 50))
    assert "starts on an edge" in painter.get_status_bar_text()
    assert not canvas._masks[0].any()
    assert tuple(canvas._undo_stack) == undo
    assert all(a is b for a, b in zip(canvas._redo_stack, redo))
    assert len(canvas._redo_stack) == len(redo)
    canvas.redo_mask()
    assert canvas._masks[0].any()


@pytest.mark.parametrize("tool", [
    "fill", "eraser", "restore", "linear_gradient", "radial_gradient", "transform",
])
def test_additional_tools_edit_with_pointer_and_save_result(workspace, tool):
    painter, path = workspace
    source, output = path / "additional.png", path / "additional-output.png"
    Image.new("RGBA", (128, 128), (30, 60, 90, 211)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._ze_alpha_spin.setValue(0)
    canvas.set_brush_size(2)
    canvas.set_eraser_size(2)
    if tool in ("eraser", "restore", "transform"):
        painter._tool_btns["rect"].click()
        gesture(canvas, (40, 40), (70, 70))
    before = canvas._masks[0].copy()
    painter._tool_btns[tool].click()
    start, end = ((50, 50), (60, 50)) if tool == "transform" else ((50, 50), (70, 50))
    gesture(canvas, start, end)
    after = canvas._masks[0].copy()
    assert not np.array_equal(before, after)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported:
        pixels = np.asarray(exported)
        if tool == "fill":
            assert pixels[50, 50, 3] == 0
        elif tool in ("eraser", "restore"):
            assert pixels[50, 60, 3] == 211
            assert pixels[65, 65, 3] == 0
        elif tool in ("linear_gradient", "radial_gradient"):
            assert len(np.unique(pixels[:, :, 3])) > 2
        else:
            assert pixels[50, 78, 3] == 0
            assert pixels[50, 42, 3] == 211
    canvas.undo_mask()
    np.testing.assert_array_equal(canvas._masks[0], before)


@pytest.mark.parametrize("tool", ["freehand", "rect", "linear_gradient", "transform", "restore"])
@pytest.mark.parametrize("change", ["zone", "lock", "tool"])
def test_interrupted_gesture_does_not_edit_after_state_change(workspace, tool, change):
    painter, path = workspace
    source = path / "interrupt-source.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 211)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    canvas._masks[0][70:90, 85:110] = 255
    canvas._masks[1][70:90, 85:110] = 255
    canvas._composite_dirty = True
    before = [mask.copy() for mask in canvas._masks]
    canvas.set_tool(tool)
    start = image_point(canvas, 90, 75)
    end = image_point(canvas, 105, 85)
    assert QApplication.widgetAt(canvas.mapToGlobal(start)) is canvas
    assert QApplication.widgetAt(canvas.mapToGlobal(end)) is canvas
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
    assert canvas._drawing
    if change == "zone":
        canvas.set_active_zone(1)
    elif change == "lock":
        canvas.set_zone_locked(0, True)
    else:
        canvas.set_tool("ellipse")
    masks = [mask.copy() for mask in canvas._masks]
    QTest.mouseMove(canvas, end, delay=10)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
    assert not canvas._drawing
    for actual, expected in zip(canvas._masks, masks):
        np.testing.assert_array_equal(actual, expected)
    if tool in ("freehand", "transform", "restore"):
        canvas.undo_mask()
        for actual, expected in zip(canvas._masks, before):
            np.testing.assert_array_equal(actual, expected)


def test_polygon_preserves_existing_soft_brush_coverage_and_saved_alpha(workspace):
    painter, path = workspace
    source = path / "polygon-source.png"
    output = path / "polygon-output.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 255)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._ze_alpha_spin.setValue(0)
    canvas.set_brush_size(2)
    canvas.set_brush_dynamics(opacity=50, flow=100)
    gesture(canvas, (90, 75), (94, 75))
    before = canvas._masks[0].copy()
    assert 1 < before[75, 90] < 255

    painter._tool_btns["polygon"].click()
    for x, y in ((45, 50), (70, 50), (70, 70), (45, 70)):
        point = image_point(canvas, x, y)
        assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
    painter._btn_close_poly.click()
    assert canvas._masks[0][75, 90] == before[75, 90]
    assert canvas._masks[0][60, 60] > 0
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported:
        assert exported.getpixel((90, 75))[3] == 255 - int(before[75, 90])
        assert exported.getpixel((60, 60))[3] == 0
        assert exported.getpixel((5, 5))[3] == 255
    canvas.undo_mask()
    np.testing.assert_array_equal(canvas._masks[0], before)
    canvas.redo_mask()
    assert canvas._masks[0][75, 90] == before[75, 90]
    assert canvas._masks[0][60, 60] > 0


@pytest.mark.parametrize("change", ["lock", "zone"])
def test_pending_polygon_cannot_edit_locked_or_new_active_zone(workspace, change):
    painter, path = workspace
    source = path / "polygon-lock.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 255)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._tool_btns["polygon"].click()
    for x, y in ((45, 50), (70, 50), (70, 70)):
        point = image_point(canvas, x, y)
        assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
    if change == "lock":
        canvas.set_zone_locked(0, True)
    else:
        painter._active_zone_combo.setCurrentIndex(1)
    painter._btn_close_poly.click()
    assert not canvas._masks[0].any()
    assert not canvas._masks[1].any()
    assert not canvas._undo_stack


@pytest.mark.parametrize("tool", ["freehand", "eraser", "restore"])
def test_brush_tools_show_size_cursor_after_pointer_move(workspace, tool):
    painter, path = workspace
    source = path / "cursor.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 255)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    canvas.set_brush_size(4)
    canvas.set_eraser_size(4)
    painter._tool_btns[tool].click()
    point = image_point(canvas, 75, 75)
    assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
    QTest.mouseMove(canvas, image_point(canvas, 70, 75))
    QTest.mouseMove(canvas, point)
    assert canvas._cursor_on_canvas
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    qp = QPainter(image)
    canvas._draw_cursor_ring(qp)
    qp.end()
    radius = round(4 * canvas._zoom)
    assert any(image.pixelColor(x, y).alpha()
               for x in range(point.x() + radius - 3, point.x() + radius + 4)
               for y in range(point.y() - 3, point.y() + 4))


def test_checkerboard_is_visible_behind_transparent_canvas_pixels(workspace):
    painter, path = workspace
    source = path / "checker.png"
    Image.new("RGBA", (32, 32), (0, 0, 0, 0)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    canvas._zoom, canvas._pan_x, canvas._pan_y = 1, 0, 0
    for zone in range(len(canvas._masks)):
        canvas.set_zone_visible(zone, False)
    canvas.show()
    QTest.qWait(30)
    image = canvas.grab().toImage()
    rendered = {
        image.pixelColor(x, y).rgb()
        for y in range(image.height())
        for x in range(image.width())
    }
    assert QColor(205, 205, 205).rgb() in rendered
    assert QColor(145, 145, 145).rgb() in rendered


def test_live_alpha_matches_export_after_pointer_paint_and_undo(workspace):
    painter, path = workspace
    source = path / "live-source.png"
    output = path / "live-output.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 128)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._tool_btns["rect"].click()
    painter._ze_alpha_spin.setValue(0)
    gesture(canvas, (45, 50), (55, 60))
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_alpha_spin.setValue(255)
    gesture(canvas, (75, 50), (85, 60))
    for zone in range(len(canvas._masks)):
        canvas.set_zone_visible(zone, False)
    preview = canvas._rebuild_composite()
    assert preview.pixelColor(50, 55).alpha() == 0
    assert preview.pixelColor(80, 55).alpha() == 255
    assert preview.pixelColor(65, 55).alpha() == 128
    painter._view_mode_combo.setCurrentIndex(1)
    assert canvas._rebuild_composite().pixelColor(50, 55).alpha() == 128
    painter._view_mode_combo.setCurrentIndex(2)
    alpha_preview = canvas._rebuild_composite()
    assert alpha_preview.pixelColor(50, 55).getRgb() == (0, 0, 0, 255)
    assert alpha_preview.pixelColor(80, 55).getRgb() == (255, 255, 255, 255)
    painter._view_mode_combo.setCurrentIndex(3)
    split = canvas._rebuild_composite()
    assert split.pixelColor(50, 55).alpha() == 128
    assert split.pixelColor(80, 55).alpha() == 255
    painter._view_mode_combo.setCurrentIndex(0)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported:
        for x in (50, 65, 80):
            assert exported.getpixel((x, 55))[3] == preview.pixelColor(x, 55).alpha()
    canvas.undo_mask()
    assert canvas._rebuild_composite().pixelColor(80, 55).alpha() == 128


def test_zoom_mapping_and_empty_zone_copy(workspace):
    painter, path = workspace
    source = path / "source.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 255)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    with patch("src.ui.selective_alpha_tool.QMessageBox.information") as info:
        painter._ze_copy_btn.click()
    assert info.call_args.args[1] == "Nothing to copy"

    # A click in the canvas margin must not be clamped to an image edge.
    point = QPoint(5, canvas.height() - 5)
    assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
    assert not canvas._masks[0].any()

    canvas.zoom_by(1.25)
    painter._tool_btns["rect"].click()
    gesture(canvas, (45, 50), (70, 70))
    expected = np.zeros((128, 128), dtype=np.uint8)
    expected[50:71, 45:71] = 1
    np.testing.assert_array_equal(canvas._masks[0], expected)


def test_docked_actions_leave_canvas_editable_and_undoable(workspace):
    painter, path = workspace
    source = path / "docked-source.png"
    output = path / "docked-output.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 211)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    painter._tool_btns["rect"].click()
    painter._ze_alpha_spin.setValue(0)
    canvas.zoom_by(1.25)
    for coordinates in ((45, 50), (70, 70)):
        point = image_point(canvas, *coordinates)
        assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
    gesture(canvas, (45, 50), (70, 70))
    expected = canvas._masks[0].copy()
    assert np.count_nonzero(expected) == 26 * 21
    screenshot_dir = os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR")
    if screenshot_dir:
        screenshot = Path(screenshot_dir)
        screenshot.mkdir(parents=True, exist_ok=True)
        assert painter.grab().save(str(screenshot / "painter-docked-actions.png"))
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._on_save()
    with Image.open(output) as exported:
        assert exported.getpixel((45, 50))[3] == 0
        assert exported.getpixel((44, 50))[3] == 211

    bar = painter._canvas_action_bar
    for button in (painter._history_overlay._btn_undo,
                   painter._history_overlay._btn_redo):
        button.setFocus()
        QTest.qWait(20)
        viewport = bar.viewport()
        bounds = button.rect().translated(button.mapTo(viewport, QPoint()))
        assert viewport.rect().contains(bounds)
        target = QApplication.widgetAt(button.mapToGlobal(button.rect().center()))
        assert target is button
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)
        if button is painter._history_overlay._btn_undo:
            assert not canvas._masks[0].any()
        else:
            np.testing.assert_array_equal(canvas._masks[0], expected)


def test_low_intensity_mouse_click_keeps_coverage_visible_and_applies_alpha(workspace):
    painter, path = workspace
    source = path / "low-intensity.png"
    Image.new("RGBA", (128, 128), (40, 50, 60, 255)).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    canvas.zoom_by(1.25)
    painter._ze_alpha_spin.setValue(0)
    canvas.set_brush_size(1)
    canvas.set_brush_dynamics(opacity=1, flow=1)
    canvas.set_zone_color(0, 255, 0, 255)
    painter._history_overlay._chk_highlight.setChecked(True)
    painter._overlay_opacity_slider.setValue(255)
    QTest.qWait(80)

    point = image_point(canvas, 64, 64)
    assert QApplication.widgetAt(canvas.mapToGlobal(point)) is canvas
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point)

    assert canvas._masks[0][64, 64] > 0
    coverage = int(np.count_nonzero(canvas._masks[0]))
    assert coverage > 0
    assert f"{coverage:,} / 16,384 pixels" in painter._zone_coverage_lbl.text()
    composite = canvas._rebuild_composite()
    assert composite.pixelColor(64, 64) != canvas._src_qimage.pixelColor(64, 64)
    output = path / "low-intensity-output.png"
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")), \
         patch.object(painter, "_offer_delete_original"), \
         patch("main.log_action"):
        painter._btn_save.click()
    assert painter._result_img.getpixel((64, 64))[3] < 255
    assert painter._result_img.getpixel((0, 0))[3] == 255
    with Image.open(output) as exported:
        assert exported.getpixel((64, 64))[3] == painter._result_img.getpixel((64, 64))[3]
        assert exported.getpixel((0, 0))[3] == 255


def test_paint_empty_zone_after_auto_detection(workspace):
    painter, path = workspace
    source = path / "zones.png"
    pixels = np.full((128, 128, 4), (40, 50, 60, 211), dtype=np.uint8)
    pixels[:, :64, 3] = 64
    Image.fromarray(pixels).save(source)
    assert painter.open_image_path(str(source))
    canvas = painter._canvas
    assert canvas._masks[0].any() and canvas._masks[1].any()
    painter._active_zone_combo.setCurrentIndex(2)
    assert not canvas._masks[2].any()
    painter._tool_btns["rect"].click()
    gesture(canvas, (45, 50), (70, 70))
    assert np.count_nonzero(canvas._masks[2]) == 26 * 21
    assert "546 / 16,384 pixels" in painter._zone_coverage_lbl.text()
    painter._ze_copy_btn.click()
    np.testing.assert_array_equal(painter._mask_clipboard, canvas._masks[2])
