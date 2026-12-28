import json
from unittest.mock import Mock, patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QMimeData, QPoint, QPointF, QRect, QSize, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QFont, QIcon, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QBoxLayout, QComboBox, QGroupBox, QLabel, QMessageBox, QPushButton,
)

from src.core.settings_manager import SettingsManager
from src.ui.selective_alpha_tool import NUM_ZONES, SelectiveAlphaTool


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def painter(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")), \
            patch("src.ui.selective_alpha_tool.user_data_directory",
                  return_value=tmp_path / "user-data"):
        settings = SettingsManager()
        widget = SelectiveAlphaTool(settings)
        widget._offer_delete_original = Mock()
        yield widget
        widget.close()
        sip.delete(widget)
        settings.sync()
        sip.delete(settings._qs)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def open_image(painter, tmp_path, size=(32, 24), name="source.png"):
    path = tmp_path / name
    pixels = np.empty((size[1], size[0], 4), dtype=np.uint8)
    pixels[:] = (30, 60, 90, 255)
    pixels[:, size[0] // 2:, :3] = (120, 150, 180)
    with Image.fromarray(pixels) as image:
        image.save(path)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getOpenFileName",
               return_value=(str(path), "")):
        painter._btn_open.click()
    assert painter._canvas.has_image()
    return path, pixels


def test_zoom_controls_render_theme_aware_icons(painter):
    icons = [button.icon() for button in painter._zoom_overlay._zoom_buttons]
    images = [icon.pixmap(QSize(18, 18)).toImage() for icon in icons]
    assert all(not image.isNull() for image in images)
    assert all(
        any(image.pixelColor(x, y).alpha() for y in range(image.height())
            for x in range(image.width()))
        for image in images
    )
    signatures = [
        tuple(image.pixelColor(x, y).rgba()
              for y in range(image.height()) for x in range(image.width()))
        for image in images
    ]
    assert len(set(signatures)) == len(images), pixels


def test_dynamic_zones_keep_stable_ids_and_restore_workspace_layout(painter, app):
    assert painter._zone_count == 7
    assert painter._zone_layers.rowCount() == 7
    painter.show()
    app.processEvents()
    painter._add_dynamic_zone()
    stable_id = painter._zone_ids[7]
    assert painter._zone_count == 8
    assert painter._active_zone_combo.itemData(7) == stable_id
    assert painter._zone_layers.item(7, 0).data(Qt.ItemDataRole.UserRole) == stable_id
    painter._zone_layers.item(7, 2).setCheckState(Qt.CheckState.Checked)
    painter._tool_labels_toggle.setChecked(False)
    painter._inspector_tabs.setCurrentIndex(2)
    painter._reference_alpha_advanced_toggle.setChecked(True)
    painter._save_settings()

    restored = SelectiveAlphaTool(painter._settings)
    try:
        assert restored._zone_count == 8
        assert restored._zone_ids[7] == stable_id
        assert restored._active_zone_combo.itemData(7) == stable_id
        assert restored._canvas.is_zone_locked(7)
        assert not restored._tool_labels_toggle.isChecked()
        assert restored._inspector_tabs.currentIndex() == 2
        assert restored._reference_alpha_advanced_toggle.isChecked()
    finally:
        restored.close()
        sip.delete(restored)


def draw(painter, app, tool, start, end):
    painter._tool_btns[tool].click()
    canvas = painter._canvas

    def point(xy):
        return QPoint(round(canvas._pan_x + (xy[0] + 0.25) * canvas._zoom),
                      round(canvas._pan_y + (xy[1] + 0.25) * canvas._zoom))

    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point(start))
    QTest.mouseMove(canvas, point(end))
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point(end))
    app.processEvents()


def assert_masks_equal(left, right):
    assert len(left) == len(right)
    for before, after in zip(left, right):
        np.testing.assert_array_equal(before, after)


def drop_files(canvas, paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    enter = QDragEnterEvent(QPoint(50, 50), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(canvas, enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(50, 50), Qt.DropAction.CopyAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(canvas, drop)
    assert drop.isAccepted()


def test_painter_first_use_actions_and_canvas_drop_protect_unsaved_edits(
        painter, app, tmp_path):
    painter.resize(800, 700)
    painter.show()
    app.processEvents()
    assert painter._btn_open.isVisible()
    assert "Open Image" in painter._btn_open.text()
    assert painter._btn_save.isVisible() and not painter._btn_save.isEnabled()
    assert "Drop one image" in painter._canvas.accessibleDescription()

    source = tmp_path / "source.png"
    other = tmp_path / "other.png"
    pixels = np.full((24, 32, 4), (30, 60, 90, 255), dtype=np.uint8)
    Image.fromarray(pixels).save(source)
    Image.fromarray(pixels).save(other)
    drop_files(painter._canvas, [source])
    assert painter._src_path == str(source)
    assert painter._btn_save.isEnabled()
    painter._ze_alpha_spin.setValue(64)
    draw(painter, app, "rect", (2, 2), (10, 10))
    mask = painter._canvas._masks[0].astype(bool).copy()
    assert mask.any()

    with patch.object(QMessageBox, "warning") as warning:
        drop_files(painter._canvas, [source, other])
        drop_files(painter._canvas, [tmp_path / "unsupported.txt"])
    assert warning.call_count == 2
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
        drop_files(painter._canvas, [other])
    confirm.assert_called_once()
    assert painter._src_path == str(source)
    np.testing.assert_array_equal(painter._canvas._masks[0].astype(bool), mask)

    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=("", "")):
        painter._btn_save.click()
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
        assert not painter.open_image_path(str(other))
    confirm.assert_called_once()

    output = tmp_path / "painted.png"
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")):
        painter._btn_save.click()
    expected = pixels.copy()
    expected[mask, 3] = 64
    with Image.open(output) as image:
        np.testing.assert_array_equal(np.asarray(image), expected)
    with patch.object(QMessageBox, "question") as confirm:
        assert painter.open_image_path(str(other))
    confirm.assert_not_called()


def test_open_button_confirms_before_replacing_changed_image(painter, app, tmp_path):
    original, _ = open_image(painter, tmp_path)
    other = tmp_path / "next.png"
    Image.new("RGBA", (8, 8), (1, 2, 3, 255)).save(other)
    painter._ze_alpha_spin.setValue(25)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getOpenFileName",
               return_value=(str(other), "")), \
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
        painter._btn_open.click()
    assert painter._src_path == str(original)
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        assert painter.open_image_path(str(other))


def test_painter_shows_image_identity_and_clear_all_remains_available(
        painter, app, tmp_path):
    source, _ = open_image(painter, tmp_path)
    painter.resize(1280, 720)
    painter.show()
    app.processEvents()
    assert source.name in painter._status_lbl.text()
    assert str(source) in painter._status_lbl.accessibleDescription()
    assert painter._btn_clear_all.isVisible()
    draw(painter, app, "rect", (2, 2), (10, 10))
    assert painter._canvas._masks[0].any()
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        painter._btn_clear_all.click()
    assert not any(mask.any() for mask in painter._canvas._masks)


def test_shared_zone_feedback_keeps_confirmations_without_next_instructions(
        painter, tmp_path):
    open_image(painter, tmp_path, size=(32, 24))
    painter.receive_shared_zones([(64, np.ones((24, 32), dtype=np.uint8))])
    assert "1 shared zone(s) received" in painter._import_shared_status.text()
    assert "zone clipboard" in painter._import_shared_status.text()
    assert "Next:" not in painter._import_shared_status.text()

    painter._on_import_shared_zones()
    assert "1 shared zone(s) imported to the canvas" in painter._import_shared_status.text()
    assert "Next:" not in painter._import_shared_status.text()

    painter._on_import_to_az_slot()
    assert "saved to Full Layout Slot" in painter._import_shared_status.text()
    assert "Next:" not in painter._import_shared_status.text()

    painter._on_import_zone_to_clipboard()
    assert "copied to the zone clipboard" in painter._import_shared_status.text()
    assert "Next:" not in painter._import_shared_status.text()


def test_shared_full_alpha_restores_exact_values_only_over_painted_pixels(
        painter, tmp_path):
    source_alpha = np.arange(256, dtype=np.uint8).reshape(16, 16)
    reference_alpha = np.flipud(source_alpha).copy()
    expected_reference = reference_alpha.copy()
    pixels = np.empty((16, 16, 4), dtype=np.uint8)
    pixels[:, :, :3] = (40, 90, 130)
    pixels[:, :, 3] = source_alpha
    path = tmp_path / "full-alpha-source.png"
    with Image.fromarray(pixels, "RGBA") as image:
        image.save(path)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getOpenFileName",
               return_value=(str(path), "")):
        painter._btn_open.click()
    painter.receive_shared_alpha_channel(reference_alpha)
    reference_alpha[:] = 0
    assert painter._shared_alpha_channel[0, 0] == 240
    assert painter._use_shared_alpha.isEnabled()
    painter._use_shared_alpha.setChecked(True)
    painter._reference_alpha_placement.setCurrentIndex(
        painter._reference_alpha_placement.findData("native")
    )
    mask = np.zeros((16, 16), dtype=bool)
    mask[3:8, 5:11] = True
    painter._canvas.clear_all_masks()
    assert painter._canvas.set_mask_from_array(0, mask)
    coverage = painter._canvas.get_masks_for_output()
    assert sum(int(np.count_nonzero(zone)) for zone in coverage) == 30

    assert painter._on_apply()
    output = np.asarray(painter._result_img)
    np.testing.assert_array_equal(
        output[3:8, 5:11, 3], expected_reference[3:8, 5:11]
    )
    np.testing.assert_array_equal(output[:3, :, 3], source_alpha[:3])
    np.testing.assert_array_equal(output[8:, :, 3], source_alpha[8:])
    np.testing.assert_array_equal(output[:, :, :3], pixels[:, :, :3])


def test_invalid_shared_full_alpha_does_not_replace_previous_reference(
        painter, tmp_path):
    open_image(painter, tmp_path, size=(8, 6))
    valid = np.arange(48, dtype=np.uint8).reshape(6, 8)
    painter.receive_shared_alpha_channel(valid)
    before = painter._shared_alpha_channel.copy()
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning"):
        painter.receive_shared_alpha_channel(np.zeros((0, 8), dtype=np.uint8))
    np.testing.assert_array_equal(painter._shared_alpha_channel, before)


def test_external_reference_brush_restores_only_undoable_coverage(
        painter, app, tmp_path):
    _, source_pixels = open_image(painter, tmp_path, size=(32, 24))
    reference_alpha = np.arange(32 * 24, dtype=np.uint8).reshape(24, 32)
    reference_pixels = np.empty((24, 32, 4), dtype=np.uint8)
    reference_pixels[:, :, :3] = (210, 90, 35)
    reference_pixels[:, :, 3] = reference_alpha
    reference_path = tmp_path / "external-reference.png"
    with Image.fromarray(reference_pixels, "RGBA") as image:
        image.save(reference_path)

    with patch("src.ui.selective_alpha_tool.QFileDialog.getOpenFileName",
               return_value=(str(reference_path), "")):
        painter._load_reference_alpha_file()
    assert painter._reference_brush_check.isChecked()
    assert painter._reference_alpha_source_lbl.text().endswith(reference_path.name)

    original_masks = [mask.copy() for mask in painter._canvas._masks]
    draw(painter, app, "restore", (8, 10), (14, 10))
    coverage = painter._canvas._reference_restore_mask.copy()
    assert np.any(coverage)
    assert "px (" in painter._reference_restore_status.text()
    assert int(painter._reference_restore_status.text().split()[3].replace(",", "")) > 0
    assert_masks_equal(original_masks, painter._canvas._masks)
    y, x = np.argwhere(coverage == 255)[0]
    preview = painter._canvas._rebuild_composite()
    assert preview.pixelColor(int(x), int(y)).getRgb()[:3] != tuple(
        source_pixels[y, x, :3]
    )

    assert painter._on_apply()
    output_alpha = np.asarray(painter._result_img)[:, :, 3]
    expected = source_pixels[:, :, 3].copy()
    weights = coverage.astype(np.float32) / 255.0
    target = coverage > 0
    expected[target] = np.rint(
        source_pixels[:, :, 3][target] * (1.0 - weights[target])
        + reference_alpha[target] * weights[target]
    ).astype(np.uint8)
    np.testing.assert_array_equal(output_alpha, expected)
    full_coverage = coverage == 255
    np.testing.assert_array_equal(
        output_alpha[full_coverage], reference_alpha[full_coverage]
    )
    np.testing.assert_array_equal(
        output_alpha[~target], source_pixels[:, :, 3][~target]
    )

    painter._canvas.undo_mask()
    assert not np.any(painter._canvas._reference_restore_mask)
    painter._canvas.redo_mask()
    np.testing.assert_array_equal(painter._canvas._reference_restore_mask, coverage)

    zone = np.zeros((24, 32), dtype=bool)
    zone[0, 0] = True
    assert painter._canvas.set_mask_from_array(0, zone)
    painter._reference_brush_check.setChecked(False)
    preview = painter._canvas._rebuild_composite()
    np.testing.assert_array_equal(
        preview.pixelColor(int(x), int(y)).getRgb()[:3],
        source_pixels[y, x, :3],
    )
    assert painter._on_apply()
    expected_without_reference = source_pixels[:, :, 3].copy()
    expected_without_reference[0, 0] = painter._canvas._zone_alphas[0]
    np.testing.assert_array_equal(
        np.asarray(painter._result_img)[:, :, 3], expected_without_reference
    )


def test_live_preview_matches_reference_output_and_output_toggle(painter, app, tmp_path):
    open_image(painter, tmp_path, size=(32, 24))
    canvas = painter._canvas
    mask = np.zeros((24, 32), dtype=np.uint8)
    mask[4:12, 4:12] = 255
    assert canvas.set_mask_from_array(0, mask)
    canvas.set_zone_alpha_label(0, 0)
    canvas.set_zone_visible(0, False)
    painter.receive_shared_alpha_channel(np.full((24, 32), 77, dtype=np.uint8))
    painter._use_shared_alpha.setChecked(True)
    assert canvas._rebuild_composite().pixelColor(6, 6).alpha() == 77
    assert painter._on_apply()
    assert painter._result_img.getpixel((6, 6))[3] == 77
    canvas.set_zone_locked(0, True)
    assert canvas._rebuild_composite().pixelColor(6, 6).alpha() == 0
    canvas.set_zone_output_enabled(0, False)
    assert canvas._rebuild_composite().pixelColor(6, 6).alpha() == 255


def test_live_preview_matches_soft_overlapping_zones_and_priority(painter, app, tmp_path):
    open_image(painter, tmp_path, size=(32, 24))
    canvas = painter._canvas
    first = np.zeros((24, 32), dtype=np.uint8)
    second = np.zeros_like(first)
    first[4:12, 4:12] = 100
    second[8:16, 8:16] = 200
    assert canvas.set_mask_from_array(0, first, preserve_coverage=True)
    assert canvas.set_mask_from_array(1, second, preserve_coverage=True)
    canvas.set_zone_alpha_label(0, 0)
    canvas.set_zone_alpha_label(1, 80)
    canvas.set_zone_visible(0, False)
    canvas.set_zone_visible(1, False)
    for priorities in ((1, 2), (2, 1)):
        canvas.set_zone_priority(0, priorities[0])
        canvas.set_zone_priority(1, priorities[1])
        preview = canvas._rebuild_composite()
        assert painter._on_apply()
        exported = np.asarray(painter._result_img)[:, :, 3]
        for y in range(24):
            for x in range(32):
                assert preview.pixelColor(x, y).alpha() == exported[y, x]


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080)])
def test_painter_workspace_keeps_palette_canvas_inspector_and_status_connected(
        painter, app, tmp_path, size):
    open_image(painter, tmp_path, size=(80, 60))
    painter.resize(*size)
    painter.show()
    app.processEvents()

    assert painter._main_splitter.widget(0) is painter._central_workspace
    assert painter._main_splitter.widget(1) is painter._controls_scroll
    assert painter._palette_scroll.isAncestorOf(painter._tool_btns["freehand"])
    assert painter._canvas_action_bar.isAncestorOf(painter._zoom_overlay)
    assert painter._canvas_action_bar.isAncestorOf(painter._history_overlay)
    assert not painter._canvas.isAncestorOf(painter._zoom_overlay)
    assert not painter._canvas.isAncestorOf(painter._history_overlay)
    assert painter._canvas.has_image()
    assert painter._context_toolbar.isVisible()
    assert painter._status_lbl.isVisible()
    assert painter._coord_lbl.isVisible()
    assert painter._status_lbl.parentWidget() is painter
    expected_zoom = f"{int(round(painter._canvas._zoom * 100))}%"
    assert painter._zoom_overlay._zoom_lbl.text() == expected_zoom
    assert expected_zoom in painter._status_lbl.text()
    assert painter._controls_scroll.accessibleName() == "Alpha Painter controls"
    assert painter._palette_scroll.accessibleName() == "Alpha Painter tool palette"

    painter._tool_btns["eraser"].click()
    assert painter._canvas._tool == "eraser"
    assert "Eraser" in painter._tool_context_lbl.text()
    assert "Eraser" in painter._status_lbl.text()
    assert "Zone 1" in painter._status_lbl.text()
    assert "px" in painter._status_lbl.text()
    assert "%" in painter._status_lbl.text()


@pytest.mark.parametrize("theme_name,size", [
    ("Panda Dark", (1280, 720)),
    ("Panda Light", (1920, 1080)),
])
def test_populated_themed_inspector_keeps_controls_reachable(
        painter, app, tmp_path, theme_name, size):
    from src.ui.theme_engine import PRESET_THEMES, build_stylesheet

    painter.setStyleSheet(build_stylesheet(PRESET_THEMES[theme_name]))
    font = QFont(painter.font())
    font.setPixelSize(13)
    painter.setFont(font)
    open_image(painter, tmp_path)
    painter.resize(*size)
    painter.show()
    app.processEvents()
    painter._adapt_controls()
    app.processEvents()

    card = painter._active_zone_card
    for control in (painter._active_zone_combo, painter._ze_name_edit,
                    painter._ze_alpha_spin):
        assert card.rect().contains(control.geometry())
        assert control.width() >= control.minimumSizeHint().width()
    tabs = painter._inspector_tabs.tabBar()
    assert tabs.tabRect(tabs.count() - 1).right() < tabs.width()
    table = painter._zone_layers
    assert table.horizontalScrollBar().maximum() > 0
    assert table.columnWidth(3) >= painter._zone_group_combos[0].sizeHint().width()
    assert table.columnWidth(5) >= painter._zone_priority_spins[0].sizeHint().width()
    assert not any(
        widget.isVisible() and widget.title() == "Image"
        for widget in painter.findChildren(QGroupBox)
    )


@pytest.mark.parametrize("theme_name", ["Panda Dark", "Panda Light"])
def test_icon_palette_and_tool_labels_work_with_builtin_theme(painter, app, theme_name):
    from src.ui.theme_engine import PRESET_THEMES, build_stylesheet

    painter.setStyleSheet(build_stylesheet(PRESET_THEMES[theme_name]))
    painter.resize(1280, 800)
    painter.show()
    app.processEvents()

    assert painter._tool_labels_toggle.isChecked()
    assert painter._tool_btns["line"].text() == "Line"
    painter._tool_labels_toggle.click()
    app.processEvents()
    assert not painter._tool_labels_toggle.isChecked()
    assert painter._canvas_only_btn.isVisible()
    assert painter._tool_settings_btn.isVisible()
    assert painter._canvas_only_btn.width() > 0
    assert "Canvas" in painter._canvas_only_btn.text()
    button = painter._canvas_only_btn
    assert button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
    assert button.height() >= 36
    foreground = button.palette().color(QPalette.ColorRole.WindowText)
    background = button.palette().color(QPalette.ColorRole.Window)
    assert abs(foreground.lightness() - background.lightness()) > 100
    image = button.icon().pixmap(button.iconSize()).toImage()
    assert any(
        image.pixelColor(x, y) == foreground
        for x in range(image.width()) for y in range(image.height())
    )
    assert (
        painter._zone_layers.palette().color(QPalette.ColorRole.AlternateBase)
        == painter._zone_layers.palette().color(QPalette.ColorRole.Base)
    )
    other_theme = "Panda Light" if theme_name == "Panda Dark" else "Panda Dark"
    painter.setStyleSheet(build_stylesheet(PRESET_THEMES[other_theme]))
    app.processEvents()
    assert (
        painter._zone_layers.palette().color(QPalette.ColorRole.AlternateBase)
        == painter._zone_layers.palette().color(QPalette.ColorRole.Base)
    )
    for button in painter._tool_btns.values():
        assert button.text() == ""
        assert button.accessibleName()
        for state in (QIcon.State.Off, QIcon.State.On):
            pixmap = button.icon().pixmap(
                button.iconSize(), QIcon.Mode.Normal, state
            )
            assert not pixmap.isNull()
            image = pixmap.toImage()
            assert image.pixelColor(0, 0).alpha() == 0
            ink = [
                image.pixelColor(x, y)
                for x in range(image.width())
                for y in range(image.height())
                if image.pixelColor(x, y).alpha()
            ]
            assert 4 < len(ink) < 150
            foreground = button.palette().color(
                QPalette.ColorRole.HighlightedText
                if state == QIcon.State.On
                else QPalette.ColorRole.ButtonText
            )
            if (state == QIcon.State.On
                    and foreground == button.palette().color(QPalette.ColorRole.ButtonText)):
                foreground = button.palette().color(QPalette.ColorRole.Highlight)
            assert any(
                pixel.red() == foreground.red()
                and pixel.green() == foreground.green()
                and pixel.blue() == foreground.blue()
                for pixel in ink
            )

    painter._tool_btns["line"].click()
    assert painter._tool_btns["line"].isChecked()
    assert painter._canvas._tool == "line"
    for _ in range(10):
        app.processEvents()
    adapt_events = []
    painter._adapt_timer.timeout.connect(lambda: adapt_events.append(True))
    painter._tool_labels_toggle.click()
    for _ in range(15):
        app.processEvents()
    assert painter._tool_labels_toggle.isChecked()
    assert painter._tool_btns["line"].text() == "Line"
    assert painter._tool_btns["line"].accessibleName() == "Line tool"
    assert len(adapt_events) < 12
    settled_count = len(adapt_events)
    QTest.qWait(40)
    assert len(adapt_events) == settled_count


def test_canvas_only_mode_restores_panel_visibility_sizes_and_focus(painter, app):
    painter.resize(1280, 800)
    painter.show()
    painter._tool_settings_btn.setFocus()
    app.processEvents()
    focus_before = app.focusWidget()
    sizes_before = painter._main_splitter.sizes()
    assert painter._palette_scroll.isVisible()
    assert painter._controls_scroll.isVisible()

    painter._canvas_only_btn.click()
    app.processEvents()
    assert painter._canvas_only
    assert painter._palette_scroll.isHidden()
    assert painter._controls_scroll.isHidden()
    assert app.focusWidget() is painter._canvas

    painter._canvas_only_btn.click()
    for _ in range(5):
        app.processEvents()
    assert not painter._canvas_only
    assert painter._palette_scroll.isVisible()
    assert painter._controls_scroll.isVisible()
    assert painter._main_splitter.sizes() == sizes_before
    assert app.focusWidget() is focus_before


def test_external_zone_alpha_changes_sync_the_active_editor(painter, tmp_path):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    assert painter._ze_alpha_spin.value() == 128

    canvas.set_zone_alpha_label(0, 96)
    assert painter._ze_alpha_spin.value() == 96
    assert "α 96" in painter._zone_layers.item(0, 0).text()
    assert "mask coverage" in painter._ze_alpha_spin.accessibleDescription()
    assert "overlay opacity" in painter._ze_alpha_spin.toolTip()

    canvas.set_zone_alpha_label(1, 64)
    assert painter._ze_alpha_spin.value() == 96
    painter._active_zone_combo.setCurrentIndex(1)
    assert painter._ze_alpha_spin.value() == 64
    canvas.set_zone_alpha_label(1, 32)
    assert painter._ze_alpha_spin.value() == 32


def test_stabilization_setting_is_accessible_and_persisted(painter):
    assert painter._stabilization_spin.minimum() == 0
    assert painter._stabilization_spin.maximum() == 10
    assert painter._stabilization_spin.value() == 0
    assert painter._stabilization_spin.accessibleName()
    assert painter._stabilization_spin.accessibleDescription()
    painter._stabilization_spin.setValue(6)
    assert painter._canvas._brush_stabilization == 6
    painter._save_settings()
    assert painter._settings.get("sa_brush_stabilization") == 6


def test_symmetry_and_refinement_controls_persist(painter):
    painter._brush_symmetry_combo.setCurrentIndex(
        painter._brush_symmetry_combo.findData("both")
    )
    painter._refine_radius_spin.setValue(24)
    painter._refine_threshold_spin.setValue(38)
    assert painter._canvas._brush_symmetry == "both"
    assert painter._canvas._refine_radius == 24
    assert painter._canvas._refine_threshold == 38
    assert painter._settings.get("sa_brush_symmetry") == "both"
    assert painter._settings.get("sa_refine_radius") == 24
    assert painter._settings.get("sa_refine_threshold") == 38


def test_brush_presets_apply_and_save_reusable_dynamics(painter):
    assert painter._brush_preset_combo.count() >= 4
    painter._brush_preset_combo.setCurrentIndex(
        painter._brush_preset_combo.findText("Soft airbrush")
    )
    assert painter._brush_dynamics_spins["hardness"].value() == 15
    assert painter._brush_dynamics_spins["opacity"].value() == 55
    assert painter._brush_dynamics_spins["flow"].value() == 18
    assert painter._brush_dynamics_spins["spacing"].value() == 12
    assert painter._brush_dynamics_spins["feather"].value() == 12

    painter._brush_spin.setValue(14)
    with patch(
        "src.ui.selective_alpha_tool.QInputDialog.getText",
        return_value=("Fine edge", True),
    ):
        painter._save_brush_preset()
    assert painter._brush_preset_combo.findText("Fine edge") >= 0
    stored = json.loads(painter._settings.get("sa_brush_presets"))
    assert stored[-1]["name"] == "Fine edge"
    painter._refresh_brush_presets()
    painter._brush_preset_combo.setCurrentIndex(
        painter._brush_preset_combo.findText("Fine edge")
    )
    assert painter._brush_spin.value() == 14


def test_zone_layers_group_lock_visibility_duplicate_and_undo(painter, tmp_path):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    source_mask = np.zeros((24, 32), dtype=np.uint8)
    source_mask[4:12, 5:17] = 1
    assert canvas.set_mask_from_array(0, source_mask)
    canvas.set_zone_alpha_label(0, 72)
    painter._zone_group_combos[0].setCurrentIndex(2)

    source_item = painter._zone_layers.item(0, 0)
    assert source_item.text().startswith(painter._zone_display_names[0])
    assert source_item.icon().isNull() is False
    assert painter._zone_group_combos[0].currentData() == "Group 2"
    assert painter._settings.get("sa_zone_groups")[0] == "Group 2"

    painter._btn_zone_duplicate.click()
    assert canvas.get_active_zone() == 1
    np.testing.assert_array_equal(canvas._masks[1], source_mask)
    assert canvas._zone_alphas[1] == 72
    assert painter._zone_group_combos[1].currentData() == "Group 2"
    canvas.undo_mask()
    assert not canvas._masks[1].any()
    assert canvas._zone_alphas[1] == 128

    overlap_mask = source_mask.copy()
    assert canvas.set_mask_from_array(1, overlap_mask)
    canvas.set_zone_alpha_label(1, 192)
    painter._zone_layers.item(0, 1).setCheckState(Qt.CheckState.Unchecked)
    assert not canvas._zone_visible[0]
    assert painter._on_apply()
    assert painter._result_img.getpixel((7, 7))[3] == 72

    painter._active_zone_combo.setCurrentIndex(0)
    lock_item = painter._zone_layers.item(0, 2)
    lock_item.setCheckState(Qt.CheckState.Checked)
    assert canvas.is_zone_locked(0)
    assert painter._settings.get("sa_zone_locked")[0] is True
    before = canvas._masks[0].copy()
    assert not canvas.set_mask_from_array(0, np.zeros_like(source_mask))
    canvas.clear_mask(0)
    canvas.set_all_masks([np.zeros_like(source_mask)] * 2)
    np.testing.assert_array_equal(canvas._masks[0], before)
    assert not painter._ze_clear_btn.isEnabled()
    painter._mask_clipboard = np.zeros_like(source_mask)
    painter._on_paste_mask(0)
    np.testing.assert_array_equal(canvas._masks[0], before)
    assert painter._zone_layers.rowCount() == 7
    assert painter._zone_layers.iconSize().width() >= 32
    assert painter._zone_layers.rowHeight(0) >= painter._zone_layers.fontMetrics().height()
    assert "α 72" in painter._zone_layers.item(0, 0).text()
    assert painter._zone_layers.item(0, 4).checkState() == Qt.CheckState.Checked
    assert painter._zone_priority_spins[0].value() > painter._zone_priority_spins[1].value()


def test_zone_output_and_priority_are_independent_and_persistent(painter, tmp_path):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    overlap = np.ones((24, 32), dtype=np.uint8)
    assert canvas.set_mask_from_array(0, overlap)
    assert canvas.set_mask_from_array(1, overlap)
    canvas.set_zone_alpha_label(0, 48)
    canvas.set_zone_alpha_label(1, 196)

    assert painter._on_apply()
    assert painter._result_img.getpixel((4, 4))[3] == 48

    painter._zone_layers.item(0, 1).setCheckState(Qt.CheckState.Unchecked)
    assert not canvas._zone_visible[0]
    assert canvas._zone_output_enabled[0]
    assert painter._on_apply()
    assert painter._result_img.getpixel((4, 4))[3] == 48

    painter._zone_priority_spins[1].setValue(canvas._zone_priorities[0])
    assert canvas._zone_priorities[1] > canvas._zone_priorities[0]
    assert canvas._zone_priorities[0] < canvas._zone_priorities[1]
    assert painter._on_apply()
    assert painter._result_img.getpixel((4, 4))[3] == 196

    painter._zone_layers.item(1, 4).setCheckState(Qt.CheckState.Unchecked)
    assert canvas._zone_visible[0] is False
    assert canvas._zone_output_enabled[0] is True
    assert canvas._zone_output_enabled[1] is False
    assert painter._on_apply()
    assert painter._result_img.getpixel((4, 4))[3] == 48

    assert json.loads(painter._settings.get("sa_zone_output_enabled"))[1] is False
    assert json.loads(painter._settings.get("sa_zone_priorities")) == canvas._zone_priorities[:7]


@pytest.mark.parametrize("pixels", [13, 24, 32])
@pytest.mark.parametrize("size", [(480, 400), (640, 480)])
def test_compact_controls_scroll_and_resize_preserve_canvas_and_history(painter, app, tmp_path, pixels, size):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    canvas.set_mask_from_array(0, np.ones((24, 32), dtype=np.uint8))
    canvas.set_mask_from_array(1, np.ones((24, 32), dtype=np.uint8))
    canvas.undo_mask()
    masks = canvas.get_all_masks()
    steps = len(canvas._undo_stack), len(canvas._redo_stack)
    painter.setStyleSheet(f"QWidget {{ font-size: {pixels}px; }}")
    painter.resize(*size)
    painter.show()
    app.processEvents()
    scroll = painter._controls_scroll
    assert (painter.width(), painter.height()) == size
    assert painter._main_splitter.orientation() == Qt.Orientation.Vertical
    assert scroll.width() >= painter.width() * 0.8
    assert canvas.width() >= 250 and canvas.height() >= 200
    assert scroll.verticalScrollBar().maximum() > 0
    assert scroll.accessibleName() == "Alpha Painter controls"
    assert painter._main_splitter.accessibleName() == "Alpha Painter workspace layout"
    assert painter._ze_alpha_spin.accessibleName() == "Active zone alpha (0–255)"
    assert painter._ze_alpha_spin.font().pixelSize() == pixels
    assert painter._zone_layers.rowHeight(0) >= painter._zone_layers.fontMetrics().height()
    assert painter._zone_layers.iconSize().width() >= 32

    # Real Tab traversal must reveal off-screen primary numeric editors.
    painter._btn_open.setFocus()
    app.processEvents()
    for _ in range(150):
        focused = app.focusWidget()
        if focused is painter._ze_alpha_spin:
            rect = QRect(focused.mapTo(scroll.viewport(), QPoint()), focused.size())
            assert scroll.viewport().rect().intersects(rect)
            if focused.width() <= scroll.viewport().width():
                assert scroll.viewport().rect().contains(rect)
            break
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        app.processEvents()
    else:
        pytest.fail("active zone alpha was not reachable by Tab")
    for tab_index in range(painter._inspector_tabs.count()):
        painter._inspector_tabs.setCurrentIndex(tab_index)
        app.processEvents()
        assert painter._active_zone_card.isVisible()
        assert painter._ze_alpha_spin.isVisible()
    assert not painter._slot_combo.isVisible()
    assert not painter._btn_az_slot_clear.isVisible()
    painter._inspector_tabs.setCurrentIndex(2)
    painter._single_slots_toggle.click()
    painter._layout_slots_toggle.click()
    app.processEvents()
    painter._btn_az_slot_clear.setFocus()
    app.processEvents()
    rect = QRect(painter._btn_az_slot_clear.mapTo(scroll.viewport(), QPoint()),
                 painter._btn_az_slot_clear.size())
    assert scroll.viewport().rect().contains(rect)
    assert scroll.verticalScrollBar().value() > 0
    painter._btn_slot_add.setFocus()
    app.processEvents()
    slot_count = painter._slot_combo.count()
    QTest.keyClick(painter._btn_slot_add, Qt.Key.Key_Space)
    app.processEvents()
    assert painter._slot_combo.count() == slot_count + 1
    painter._inspector_tabs.setCurrentIndex(1)
    painter._import_toggle.click()
    app.processEvents()
    assert painter._btn_import_shared.isVisible()

    # Widening and shrinking must not rebuild controls or discard undo/redo.
    painter.resize(1100, 800)
    app.processEvents()
    assert painter._main_splitter.orientation() == Qt.Orientation.Horizontal
    assert 300 <= scroll.width() <= 360
    assert canvas.width() > scroll.width()
    painter.resize(*size)
    QTest.qWait(50)
    assert (painter.width(), painter.height()) == size
    assert painter._main_splitter.orientation() == Qt.Orientation.Vertical
    painter._inspector_tabs.setCurrentIndex(2)
    painter._btn_slot_add.setFocus()
    app.processEvents()
    focused_rect = QRect(painter._btn_slot_add.mapTo(scroll.viewport(), QPoint()),
                         painter._btn_slot_add.size())
    assert scroll.viewport().rect().intersects(focused_rect)
    assert painter._canvas is canvas
    assert_masks_equal(canvas.get_all_masks(), masks)
    assert (len(canvas._undo_stack), len(canvas._redo_stack)) == steps


@pytest.mark.parametrize("pixels,size", [
    (13, (480, 400)), (24, (640, 480)), (32, (480, 400)),
    (32, (900, 700)), (32, (1100, 800)),
])
def test_sections_reflow_without_horizontal_scrolling(painter, app, pixels, size):
    painter.setStyleSheet(f"QWidget {{ font-size: {pixels}px; }}")
    painter.resize(*size)
    painter.show()
    app.processEvents()
    assert not painter._slot_combo.isVisible()
    assert not painter._btn_import_shared.isVisible()
    painter._inspector_tabs.setCurrentIndex(2)
    for toggle in (painter._single_slots_toggle, painter._layout_slots_toggle):
        toggle.click()
    painter._inspector_tabs.setCurrentIndex(1)
    painter._import_toggle.click()
    for _ in range(3):
        app.processEvents()
    assert not painter._slot_combo.isVisible()
    assert painter._btn_import_shared.isVisible()
    painter._inspector_tabs.setCurrentIndex(2)
    assert painter._slot_combo.isVisible()
    assert painter._controls_scroll.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize("pixels,size", [
    (24, (480, 400)), (32, (480, 400)),
    (32, (900, 700)), (32, (1100, 800)),
])
def test_open_sections_fit_and_keyboard_reaches_actions_and_confirmation(
        painter, app, tmp_path, pixels, size):
    open_image(painter, tmp_path)
    painter._canvas.set_mask_from_array(0, np.ones((24, 32), dtype=np.uint8))
    painter.setStyleSheet(f"QWidget {{ font-size: {pixels}px; }}")
    painter.resize(*size)
    painter.show()
    app.processEvents()
    painter._inspector_tabs.setCurrentIndex(2)
    for toggle in (painter._single_slots_toggle, painter._layout_slots_toggle):
        toggle.click()
    painter._inspector_tabs.setCurrentIndex(1)
    painter._import_toggle.click()
    painter._on_save_to_slot_current()
    painter.receive_shared_zones([(64, np.ones((24, 32), dtype=np.uint8))])
    painter._on_import_to_az_slot()
    painter._on_import_zone_to_clipboard()
    for _ in range(5):
        app.processEvents()

    scroll = painter._controls_scroll
    panel = scroll.widget()
    assert scroll.horizontalScrollBar().maximum() == 0
    assert panel.width() == scroll.viewport().width()
    for widget in panel.findChildren((QLabel, QPushButton, QComboBox)):
        if not widget.isVisible():
            continue
        x = widget.mapTo(panel, QPoint()).x()
        assert 0 <= x and x + widget.width() <= panel.width(), widget.accessibleName()
        if isinstance(widget, QLabel) and widget.wordWrap():
            assert widget.height() >= widget.heightForWidth(widget.width()), widget.text()
        elif isinstance(widget, QPushButton) and widget is not painter._ze_swatch_btn:
            assert widget.width() >= widget.minimumSizeHint().width(), widget.accessibleName()

    assert "copied to the zone clipboard" in painter._import_shared_status.text()
    saved_targets = {
        painter._slot_combo, painter._btn_slot_add, painter._btn_slot_paste,
        painter._btn_slot_clear, painter._az_slot_combo, painter._btn_copy_all_zones,
        painter._btn_paste_all_zones, painter._btn_az_slot_clear,
    }
    painter._inspector_tabs.setCurrentIndex(2)
    painter._single_slots_toggle.setFocus()
    for _ in range(200):
        focused = app.focusWidget()
        if focused in saved_targets:
            rect = QRect(focused.mapTo(scroll.viewport(), QPoint()), focused.size())
            assert scroll.viewport().rect().contains(rect), focused.accessibleName()
            saved_targets.remove(focused)
            if not saved_targets:
                break
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        app.processEvents()
    assert not saved_targets, [widget.accessibleName() for widget in saved_targets]

    import_targets = {
        painter._btn_import_shared, painter._btn_import_to_az_slot,
        painter._btn_import_zone_to_clipboard,
    }
    painter._inspector_tabs.setCurrentIndex(1)
    painter._import_toggle.setFocus()
    for _ in range(120):
        focused = app.focusWidget()
        if focused in import_targets:
            rect = QRect(focused.mapTo(scroll.viewport(), QPoint()), focused.size())
            assert scroll.viewport().rect().contains(rect), focused.accessibleName()
            import_targets.remove(focused)
            if not import_targets:
                break
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        app.processEvents()
    assert not import_targets, [widget.accessibleName() for widget in import_targets]

    focused = app.focusWidget()
    if focused is not None:
        focused.clearFocus()
    scroll.ensureWidgetVisible(painter._import_shared_status, 0, 0)
    app.processEvents()
    status = painter._import_shared_status
    status_rect = QRect(status.mapTo(scroll.viewport(), QPoint()), status.size())
    assert scroll.viewport().rect().intersects(status_rect)
    assert status_rect.left() >= 0 and status_rect.right() < scroll.viewport().width()


def test_open_sections_reflow_after_live_font_and_width_changes(painter, app):
    painter.setStyleSheet("QWidget { font-size: 13px; }")
    painter.resize(480, 400)
    painter.show()
    app.processEvents()
    painter._inspector_tabs.setCurrentIndex(2)
    for toggle in (painter._single_slots_toggle, painter._layout_slots_toggle):
        toggle.click()
    painter._inspector_tabs.setCurrentIndex(1)
    painter._import_toggle.click()

    def settle():
        for _ in range(10):
            app.processEvents()
        scroll = painter._controls_scroll
        assert scroll.horizontalScrollBar().maximum() == 0
        assert scroll.widget().width() == scroll.viewport().width()
        palette = painter._palette_scroll
        assert palette.horizontalScrollBar().maximum() <= 2
        for i, button in enumerate(painter._tool_btns.values()):
            item = painter._tools_grid.itemAtPosition(
                i // painter._tool_columns, i % painter._tool_columns)
            assert item is not None and item.widget() is button

    slot_row = painter._responsive_rows[5]
    settle()
    assert painter._tool_columns == 1
    assert slot_row.direction() == QBoxLayout.Direction.LeftToRight
    painter.setStyleSheet("QWidget { font-size: 32px; }")
    settle()
    assert painter._tool_columns == 1
    painter.resize(900, 700)
    settle()
    assert painter._tool_settings_btn.isVisible()
    painter.resize(1100, 800)
    settle()
    assert painter._tool_settings_btn.isVisible()
    assert slot_row.direction() == QBoxLayout.Direction.TopToBottom
    painter.resize(480, 400)
    settle()
    assert slot_row.direction() == QBoxLayout.Direction.TopToBottom
    painter.setStyleSheet("QWidget { font-size: 13px; }")
    settle()
    assert painter._tool_columns == 1
    assert slot_row.direction() == QBoxLayout.Direction.LeftToRight
    painter.setStyleSheet("")
    font = QFont(painter.font())
    font.setPixelSize(32)
    painter.setFont(font)
    settle()
    assert painter._tool_columns == 1
    font.setPixelSize(13)
    painter.setFont(font)
    settle()
    assert painter._tool_columns == 1


def test_reflow_accounts_for_layout_contents_margins(painter, app):
    painter.setStyleSheet("QWidget { font-size: 13px; }")
    painter.resize(480, 400)
    painter.show()
    painter._inspector_tabs.setCurrentIndex(2)
    painter._single_slots_toggle.click()
    for _ in range(10):
        app.processEvents()

    row = painter._responsive_rows[5]
    assert row.direction() == QBoxLayout.Direction.LeftToRight
    assert painter._tool_columns == 1
    assert not painter._size_compact

    row_needed = (painter._btn_slot_add.sizeHint().width()
                  + painter._btn_slot_del.sizeHint().width() + row.spacing())
    row_margin = (row.geometry().width() - row_needed) // 2 + 1
    row.setContentsMargins(row_margin, 0, row_margin, 0)
    tools = painter._tools_grid
    button_width = max(button.sizeHint().width() for button in painter._tool_btns.values())
    tools_needed = button_width
    tools_margin = (tools.geometry().width() - tools_needed) // 2 + 1
    tools.setContentsMargins(tools_margin, 0, tools_margin, 0)
    for _ in range(15):
        app.processEvents()

    assert painter._controls_scroll.horizontalScrollBar().maximum() == 0
    assert row.direction() == QBoxLayout.Direction.TopToBottom
    assert painter._tool_columns == 1
    assert painter._tool_settings_btn.isVisible()
    for layout in (row, painter._tools_grid):
        parent = layout.parentWidget()
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item.widget() is not None and item.widget().isVisible():
                widget_rect = QRect(
                    item.widget().mapTo(parent, QPoint()), item.widget().size()
                )
                assert parent.rect().intersects(widget_rect), item.widget().accessibleName()


def test_canvas_visibility_control_and_persistent_workspace_status(painter, app, tmp_path):
    open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    overlay = painter._history_overlay
    assert not painter._btn_show_highlights.isVisible()
    assert not painter._status_lbl.isHidden()
    assert "Brush" in painter.get_status_bar_text()
    painter._tool_btns["line"].click()
    painter._brush_spin.setValue(20)
    assert "Line" in painter._status_lbl.text()
    assert "20 px" in painter._status_lbl.text()
    assert "Line" in painter._tool_context_lbl.text()
    assert all(painter._canvas._zone_visible)
    overlay._btn_all_vis.click()
    assert not any(painter._canvas._zone_visible)
    overlay._btn_all_vis.click()
    assert all(painter._canvas._zone_visible)
    assert painter._btn_show_highlights.isChecked()
    painter._canvas.setFocus()
    QTest.keyClick(painter._canvas, Qt.Key.Key_H)
    app.processEvents()
    assert not any(painter._canvas._zone_visible)
    assert overlay._btn_all_vis.isChecked()
    QTest.keyClick(painter._canvas, Qt.Key.Key_H)
    app.processEvents()
    assert all(painter._canvas._zone_visible)
    assert not overlay._btn_all_vis.isChecked()
    assert overlay._chk_highlight.isChecked()
    assert painter._canvas._show_zero_alpha
    overlay._chk_highlight.click()
    assert not painter._canvas._show_zero_alpha
    overlay._chk_highlight.click()
    assert painter._canvas._show_zero_alpha
    overlay._chk_labels.click()
    assert painter._canvas._show_alpha_labels


def test_receiving_shared_zones_reveals_import_and_syncs_visibility(painter, app, tmp_path):
    open_image(painter, tmp_path)
    painter.resize(640, 480)
    painter.show()
    app.processEvents()
    assert not painter._import_toggle.isChecked()
    painter.receive_shared_zones([(64, np.ones((24, 32), dtype=np.uint8))])
    QTest.qWait(50)
    assert painter._import_toggle.isChecked()
    assert painter._import_shared_status.isVisible()
    assert painter._btn_import_shared.isVisible()
    assert painter._btn_import_shared.isEnabled()
    assert "received" in painter._import_shared_status.text()
    assert painter._controls_scroll.viewport().rect().intersects(
        QRect(painter._import_shared_status.mapTo(painter._controls_scroll.viewport(), QPoint()),
              painter._import_shared_status.size())
    )
    painter._btn_import_shared.click()
    assert all(painter._canvas._zone_visible)
    assert painter._btn_show_highlights.isChecked()
    assert not painter._history_overlay._btn_all_vis.isChecked()
    painter._history_overlay._btn_all_vis.click()
    assert not any(painter._canvas._zone_visible)
    assert not painter._btn_show_highlights.isChecked()


def test_real_draw_edit_clipboards_slots_save_reopen(painter, app, tmp_path):
    source, pixels = open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    canvas = painter._canvas
    assert painter._btn_show_highlights.isChecked()
    assert not painter._history_overlay.labels_checked()
    assert all(canvas._zone_visible)
    painter._ze_alpha_spin.setValue(64)
    draw(painter, app, "rect", (2, 2), (10, 10))
    first = canvas.get_mask_as_array(0)
    assert first[5, 5] and not first[0, 0]
    painter._ze_copy_btn.click()
    painter._btn_slot_save.click()
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_alpha_spin.setValue(0)
    painter._ze_paste_btn.click()
    np.testing.assert_array_equal(canvas.get_mask_as_array(1), first)
    painter._eraser_spin.setValue(1)
    draw(painter, app, "eraser", (5, 5), (5, 5))
    assert not canvas._masks[1][5, 5]
    draw(painter, app, "rect", (18, 2), (24, 8))
    painter._active_zone_combo.setCurrentIndex(2)
    painter._ze_alpha_spin.setValue(128)
    painter._btn_slot_paste.click()
    np.testing.assert_array_equal(canvas.get_mask_as_array(2), first)
    painter._btn_copy_all_zones.click()
    layout = canvas.get_all_masks()
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        painter._btn_clear_all.click()
    assert not any(mask.any() for mask in canvas.get_all_masks())
    painter._btn_paste_all_zones.click()
    assert_masks_equal(canvas.get_all_masks(), layout)
    painter._history_overlay._btn_undo.click()
    assert not any(mask.any() for mask in canvas.get_all_masks())
    painter._history_overlay._btn_redo.click()
    assert_masks_equal(canvas.get_all_masks(), layout)
    painter._ze_clear_btn.click()
    expected = pixels.copy()
    expected[canvas._masks[1].astype(bool), 3] = 0
    expected[first.astype(bool), 3] = 64
    output = tmp_path / "painted.png"
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG (*.png)")):
        painter._btn_save.click()
    with Image.open(output) as image:
        np.testing.assert_array_equal(np.array(image), expected)
    assert source.exists()
    assert painter._settings.get_selective_alpha_history()[-1]["output"] == str(output)
    with patch("src.ui.selective_alpha_tool.QFileDialog.getOpenFileName",
               return_value=(str(output), "")):
        painter._btn_open.click()
    assert painter._result_img is None
    assert painter._on_apply()
    np.testing.assert_array_equal(np.array(painter._result_img), expected)
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


@pytest.mark.parametrize("tool", ["freehand", "line", "rect", "ellipse", "fill", "polygon", "transform"])
def test_drawing_tools_are_single_mask_history_steps(painter, app, tmp_path, tool):
    open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    canvas = painter._canvas
    painter._brush_spin.setValue(1)
    if tool == "transform":
        draw(painter, app, "rect", (2, 2), (6, 6))
    before = canvas.get_all_masks()
    steps = len(canvas._undo_stack)
    if tool == "polygon":
        for point in [(3, 3), (12, 3), (8, 12)]:
            draw(painter, app, tool, point, point)
        painter._on_close_polygon()
    else:
        draw(painter, app, tool, (4, 4), (12, 12))
    after = canvas.get_all_masks()
    assert not np.array_equal(before[0], after[0])
    assert len(canvas._undo_stack) == steps + 1
    canvas.undo_mask()
    assert_masks_equal(canvas.get_all_masks(), before)
    canvas.redo_mask()
    assert_masks_equal(canvas.get_all_masks(), after)


@pytest.mark.parametrize("modifier,distance", [
    (Qt.KeyboardModifier.ShiftModifier, 90),
    (Qt.KeyboardModifier.ControlModifier, 100),
])
def test_transform_modifier_drags_rotate_or_scale_with_undo(painter, app, tmp_path, modifier, distance):
    open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    canvas = painter._canvas
    mask = np.zeros((24, 32), dtype=np.uint8)
    mask[6:9, 6:15] = 255
    mask[9:13, 6:9] = 255
    canvas.set_mask_from_array(0, mask)
    painter._tool_btns["transform"].click()
    start = QPoint(round(canvas._pan_x + 8 * canvas._zoom),
                   round(canvas._pan_y + 8 * canvas._zoom))
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, modifier, start)
    event = Mock()
    event.position.return_value = QPointF(start.x() + distance * canvas._zoom, start.y())
    canvas.mouseMoveEvent(event)
    after = canvas.get_mask_as_array(0).copy()
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, modifier, start)
    assert after.any()
    assert not np.array_equal(after, mask)
    assert np.argwhere(after).mean(axis=0) == pytest.approx(
        np.argwhere(mask).mean(axis=0), abs=1.5
    )
    canvas.undo_mask()
    np.testing.assert_array_equal(canvas.get_mask_as_array(0), mask)
    canvas.redo_mask()
    np.testing.assert_array_equal(canvas.get_mask_as_array(0), after)


def test_shared_full_layout_clears_unrepresented_zones_and_resizes_atomically(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    canvas = painter._canvas
    old = np.ones((6, 8), dtype=np.uint8)
    canvas.set_mask_from_array(3, old)
    mask = np.zeros((3, 4), dtype=bool)
    mask[:2, :2] = True
    painter.receive_shared_zones([(100, mask)])
    painter._on_import_to_az_slot()
    before = canvas.get_all_masks()
    painter._btn_paste_all_zones.click()
    assert np.all(canvas._masks[0][:4, :4] == 255)
    assert not canvas._masks[0][4:, :].any()
    assert not any(m.any() for m in canvas._masks[1:])
    canvas.undo_mask()
    assert_masks_equal(canvas.get_all_masks(), before)
    canvas.redo_mask()
    assert not canvas._masks[3].any()


@pytest.mark.parametrize("source", ["canvas", "shared"])
def test_full_layout_slot_restores_alpha_and_supports_undo(painter, tmp_path, source):
    open_image(painter, tmp_path, (8, 6))
    canvas = painter._canvas
    left = np.zeros((6, 8), dtype=bool)
    left[:, :4] = True
    if source == "canvas":
        canvas.set_mask_from_array(0, left)
        canvas.set_mask_from_array(1, ~left)
        canvas.set_zone_alpha_label(0, 73)
        canvas.set_zone_alpha_label(1, 196)
        painter._btn_copy_all_zones.click()
    else:
        before = canvas.get_all_masks()
        painter.receive_shared_zones([(73, left), (196, ~left)])
        painter._on_import_to_az_slot()
        assert_masks_equal(canvas.get_all_masks(), before)
    canvas.set_zone_alpha_label(0, 12)
    canvas.set_zone_alpha_label(1, 34)
    before = canvas.get_all_masks()
    painter._active_zone_combo.setCurrentIndex(1)
    painter._btn_paste_all_zones.click()
    assert canvas._zone_alphas[:2] == [73, 196]
    assert painter._ze_alpha_spin.value() == 196
    assert painter._settings.get_sa_zone_alphas()[:2] == [73, 196]
    assert painter._on_apply()
    np.testing.assert_array_equal(
        np.array(painter._result_img)[:, :, 3],
        np.where(left, 73, 196).astype(np.uint8),
    )
    canvas.undo_mask()
    assert_masks_equal(canvas.get_all_masks(), before)
    assert canvas._zone_alphas[:2] == [12, 34]
    canvas.redo_mask()
    assert canvas._zone_alphas[:2] == [73, 196]


def test_saved_masks_and_layouts_persist_across_painter_instances(painter, tmp_path):
    widget = painter
    settings = widget._settings
    open_image(widget, tmp_path, size=(5, 4))
    single = np.zeros((4, 5), dtype=np.uint8)
    single[1:3, 2:5] = 255
    widget._canvas.set_mask_from_array(0, single)
    widget._on_save_to_slot_current()
    widget._mask_slot_names[0] = "Reusable shape"
    widget._mask_slot_info[0] = "Zone 1"
    widget._canvas.set_zone_alpha_label(0, 37)
    widget._on_copy_all_zones()
    widget._az_slot_names[0] = "Whole layout"
    widget._persist_slot_store()

    reopened = SelectiveAlphaTool(settings)
    try:
        assert reopened._mask_slot_names[0] == "Reusable shape"
        np.testing.assert_array_equal(reopened._mask_slots[0], single)
        assert reopened._az_slot_names[0] == "Whole layout"
        assert reopened._az_slot_alphas[0][0] == 37
        np.testing.assert_array_equal(reopened._az_slots[0][0], single)
    finally:
        reopened.close()
        sip.delete(reopened)


def test_invalid_saved_slot_store_keeps_default_empty_slots(painter):
    widget = painter
    path = widget._slot_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"version":1,"single":[{"mask":{"shape":[3,3],"data":"bad"}}]}',
        encoding="utf-8",
    )

    reopened = SelectiveAlphaTool(widget._settings)
    try:
        assert len(reopened._mask_slots) == reopened._MASK_SLOT_INIT
        assert all(mask is None for mask in reopened._mask_slots)
        assert len(reopened._az_slots) == reopened._AZ_SLOT_INIT
        assert all(layout is None for layout in reopened._az_slots)
    finally:
        reopened.close()
        sip.delete(reopened)


@patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
def test_full_layout_slot_alpha_metadata_follows_slot_lifecycle(_confirm, painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    canvas = painter._canvas
    canvas.set_zone_alpha_label(0, 10)
    painter._on_copy_all_zones()
    painter._on_az_slot_add()
    added_index = painter._az_slot_combo.currentIndex()
    canvas.set_zone_alpha_label(0, 20)
    painter._on_copy_all_zones()
    painter._az_slot_combo.setCurrentIndex(0)
    painter._on_az_slot_del()
    painter._az_slot_combo.setCurrentIndex(added_index - 1)
    canvas.set_zone_alpha_label(0, 30)
    painter._on_paste_all_zones()
    assert canvas._zone_alphas[0] == 20
    painter._on_az_slot_clear()
    assert painter._az_slot_alphas[added_index - 1] == {}
    painter.receive_shared_zones([(73, np.ones((6, 8), dtype=bool))])
    painter._on_import_to_az_slot()
    canvas.set_zone_alpha_label(1, 41)
    painter._on_paste_all_zones()
    assert canvas._zone_alphas[:2] == [73, 41]


@pytest.mark.parametrize("edit", ["paint", "alpha", "undo", "redo", "clear"])
def test_edits_invalidate_applied_result_and_guidance(painter, tmp_path, edit):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    mask = np.ones((24, 32), dtype=np.uint8)
    canvas.set_mask_from_array(0, mask)
    canvas.set_mask_from_array(1, mask)
    if edit == "redo":
        canvas.undo_mask()
    assert painter._on_apply()
    cached = painter._result_img
    assert "Zone 1" in painter.get_status_bar_text()
    assert not painter._status_lbl.isHidden()
    assert not painter._session_status_lbl.text()
    if edit == "paint":
        canvas.set_mask_from_array(2, mask)
    elif edit == "alpha":
        painter._ze_alpha_spin.setValue(42)
    elif edit == "undo":
        canvas.undo_mask()
    elif edit == "redo":
        canvas.redo_mask()
    else:
        canvas.clear_all_masks()
    assert painter._result_img is None
    assert not painter._status_lbl.isHidden()
    assert painter.get_status_bar_text()
    assert not painter._session_status_lbl.text()
    with pytest.raises(ValueError):
        cached.getpixel((0, 0))


@pytest.mark.parametrize("invalid", [
    np.zeros((2, 2, 4), dtype=np.uint8), np.zeros((0, 2), dtype=np.uint8),
    np.array([["bad"]]), np.array([[float("nan")]]),
])
@pytest.mark.parametrize("layout", [False, True])
def test_invalid_paste_preserves_masks_history_result_and_redo(painter, tmp_path, invalid, layout):
    open_image(painter, tmp_path)
    canvas = painter._canvas
    canvas.set_mask_from_array(0, np.ones((24, 32), dtype=np.uint8))
    canvas.set_mask_from_array(1, np.ones((24, 32), dtype=np.uint8))
    canvas.undo_mask()
    assert painter._on_apply()
    result = painter._result_img
    before = canvas.get_all_masks()
    steps = len(canvas._undo_stack), len(canvas._redo_stack)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        if layout:
            painter._az_slots[0] = [np.ones((2, 2), dtype=np.uint8), invalid] + [None] * (NUM_ZONES - 2)
            painter._on_paste_all_zones()
        else:
            painter._mask_clipboard = invalid
            painter._on_paste_mask(0)
    warning.assert_called_once()
    assert_masks_equal(canvas.get_all_masks(), before)
    assert (len(canvas._undo_stack), len(canvas._redo_stack)) == steps
    assert painter._result_img is result


@pytest.mark.parametrize("tool", ["freehand", "line"])
def test_autocorrect_reaches_real_image_edges_and_undo_reverts(painter, app, tmp_path, tool):
    open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    painter._brush_spin.setValue(1)
    painter._autocorrect_chk.setChecked(True)
    draw(painter, app, tool, (10, 8), (10, 12))
    mask = painter._canvas.get_mask_as_array(0)
    assert mask[10, 10]
    assert mask[10, 15] and mask[10, 16]
    painter._canvas.undo_mask()
    assert painter._canvas.get_mask_as_array(0) is None
    painter._canvas.redo_mask()
    np.testing.assert_array_equal(painter._canvas.get_mask_as_array(0), mask)


def test_fill_adds_region_without_erasing_other_strokes(painter, app, tmp_path):
    open_image(painter, tmp_path)
    painter.resize(1100, 800)
    painter.show()
    app.processEvents()
    draw(painter, app, "rect", (20, 2), (25, 5))
    before = painter._canvas.get_mask_as_array(0)
    draw(painter, app, "fill", (4, 10), (4, 10))
    mask = painter._canvas.get_mask_as_array(0)
    assert mask[10, 4]
    assert mask[3, 22]
    assert not mask[10, 22]
    painter._canvas.undo_mask()
    np.testing.assert_array_equal(painter._canvas.get_mask_as_array(0), before)


@pytest.mark.parametrize("storage", ["clipboard", "single_slot", "full_layout"])
def test_mask_storage_survives_image_change_and_detaches_from_edits(painter, tmp_path, storage):
    open_image(painter, tmp_path, (8, 6))
    mask = np.zeros((6, 8), dtype=np.uint8)
    mask[:3, :4] = 1
    painter._canvas.set_mask_from_array(0, mask)
    if storage == "clipboard":
        painter._ze_copy_btn.click()
    elif storage == "single_slot":
        painter._btn_slot_save.click()
    else:
        painter._btn_copy_all_zones.click()
    painter._canvas.clear_all_masks()
    open_image(painter, tmp_path, (16, 12), "second.png")
    if storage == "clipboard":
        painter._ze_paste_btn.click()
    elif storage == "single_slot":
        painter._btn_slot_paste.click()
    else:
        painter._btn_paste_all_zones.click()
    resized = np.zeros((12, 16), dtype=np.uint8)
    resized[:6, :8] = 1
    np.testing.assert_array_equal(painter._canvas.get_mask_as_array(0), resized)
    assert len(painter._canvas._undo_stack) == 1
    painter._canvas.undo_mask()
    assert painter._canvas.get_mask_as_array(0) is None


def test_shared_masks_are_detached_and_invalid_receive_preserves_clipboard(painter, tmp_path):
    open_image(painter, tmp_path)
    mask = np.ones((24, 32), dtype=bool)
    painter.receive_shared_zones([(73, mask)])
    mask.fill(False)
    assert painter._shared_zones[0][1].all()
    clipboard = painter._mask_clipboard.copy()
    with patch.object(QMessageBox, "warning") as warning:
        painter.receive_shared_zones([(73, np.zeros((0, 2), dtype=bool))])
    warning.assert_called_once()
    np.testing.assert_array_equal(painter._mask_clipboard, clipboard)
    painter._btn_import_shared.click()
    assert painter._ze_alpha_spin.value() == 73
    assert painter._on_apply()
    assert np.all(np.array(painter._result_img)[:, :, 3] == 73)


def test_cancelled_save_preserves_disk_history_and_masks(painter, tmp_path):
    source, pixels = open_image(painter, tmp_path)
    painter._canvas.set_mask_from_array(0, np.ones((24, 32), dtype=np.uint8))
    painter._ze_alpha_spin.setValue(0)
    before = painter._canvas.get_all_masks()
    with patch("src.ui.selective_alpha_tool.QFileDialog.getSaveFileName",
               return_value=("", "")):
        painter._btn_save.click()
    assert_masks_equal(painter._canvas.get_all_masks(), before)
    assert not painter._settings.get_selective_alpha_history()
    painter._offer_delete_original.assert_not_called()
    with Image.open(source) as image:
        np.testing.assert_array_equal(np.array(image), pixels)


def test_shared_import_saves_alphas_without_requiring_another_edit(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_alpha_spin.setValue(42)
    left = np.zeros((6, 8), dtype=bool)
    left[:, :4] = True
    painter.receive_shared_zones([(73, left), (196, ~left)])
    painter._btn_import_shared.click()
    assert painter._ze_cur_idx == painter._canvas.get_active_zone() == 1
    assert painter._ze_alpha_spin.value() == 196
    assert painter._canvas._zone_alphas[:2] == [73, 196]
    painter._settings.sync()
    reopened = SettingsManager()
    try:
        assert reopened.get_sa_zone_alphas()[:2] == [73, 196]
    finally:
        sip.delete(reopened._qs)
    painter._active_zone_combo.setCurrentIndex(0)
    assert painter._ze_alpha_spin.value() == 73
    assert painter._on_apply()
    expected = np.where(left, 73, 196).astype(np.uint8)
    np.testing.assert_array_equal(np.array(painter._result_img)[:, :, 3], expected)
    backup = tmp_path / "painter-settings.json"
    painter._settings.export_settings(str(backup))
    painter._settings.reset_all()
    assert painter._settings.get_sa_zone_alphas() == [128] * painter._active_zone_combo.count()
    painter._settings.import_settings(str(backup))
    reloaded_painter = SelectiveAlphaTool(painter._settings)
    try:
        assert reloaded_painter._canvas._zone_alphas[:2] == [73, 196]
        reloaded_painter._active_zone_combo.setCurrentIndex(1)
        assert reloaded_painter._ze_alpha_spin.value() == 196
    finally:
        reloaded_painter.close()
        sip.delete(reloaded_painter)


def test_context_paste_all_shared_zones_preserves_alpha_values(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    left = np.zeros((6, 8), dtype=bool)
    left[:, :4] = True
    painter.receive_shared_zones([(73, left), (196, ~left)])
    painter._active_zone_combo.setCurrentIndex(1)
    painter._canvas.paste_all_from_alpha_requested.emit()
    assert painter._canvas._zone_alphas[:2] == [73, 196]
    assert painter._ze_alpha_spin.value() == 196
    assert painter._settings.get_sa_zone_alphas()[:2] == [73, 196]
    assert painter._on_apply()
    np.testing.assert_array_equal(
        np.array(painter._result_img)[:, :, 3],
        np.where(left, 73, 196).astype(np.uint8),
    )


@pytest.mark.parametrize("paste", ["import", "context"])
def test_shared_import_undo_redo_restores_masks_and_alphas(painter, tmp_path, paste):
    open_image(painter, tmp_path, (8, 6))
    canvas = painter._canvas
    before_mask = np.ones((6, 8), dtype=np.uint8)
    canvas.set_mask_from_array(0, before_mask)
    painter._active_zone_combo.setCurrentIndex(0)
    painter._ze_alpha_spin.setValue(20)
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_alpha_spin.setValue(40)
    before = canvas.get_all_masks()
    left = np.zeros((6, 8), dtype=bool)
    left[:, :4] = True
    painter.receive_shared_zones([(73, left), (196, ~left)])
    if paste == "import":
        painter._btn_import_shared.click()
    else:
        canvas.paste_all_from_alpha_requested.emit()
    canvas.set_zone_alpha_label(2, 55)
    assert canvas._zone_alphas[:3] == [73, 196, 55]
    canvas.undo_mask()
    assert_masks_equal(canvas.get_all_masks(), before)
    assert canvas._zone_alphas[:3] == [20, 40, 55]
    assert painter._ze_alpha_spin.value() == 40
    assert painter._settings.get_sa_zone_alphas()[:3] == [20, 40, 55]
    canvas.redo_mask()
    assert canvas._zone_alphas[:3] == [73, 196, 55]
    assert painter._ze_alpha_spin.value() == 196
    assert painter._settings.get_sa_zone_alphas()[:3] == [73, 196, 55]
    assert painter._on_apply()
    np.testing.assert_array_equal(
        np.array(painter._result_img)[:, :, 3],
        np.where(left, 73, 196).astype(np.uint8),
    )


def test_mask_undo_does_not_restore_independently_edited_alpha(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    painter._canvas.set_mask_from_array(0, np.ones((6, 8), dtype=np.uint8))
    painter._ze_alpha_spin.setValue(42)
    painter._canvas.undo_mask()
    assert painter._canvas._zone_alphas[0] == 42
    painter._canvas.redo_mask()
    assert painter._ze_alpha_spin.value() == 42


def test_auto_detect_undo_redo_restores_zone_alphas(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    canvas = painter._canvas
    painter._ze_alpha_spin.setValue(25)
    left = np.zeros((6, 8), dtype=bool)
    left[:, :4] = True
    with patch("src.ui.selective_alpha_tool.detect_alpha_zones",
               return_value=[(70, left), (180, ~left)]):
        assert painter._auto_populate_zones_from_image() == 2
    assert canvas._zone_alphas[:2] == [70, 180]
    canvas.undo_mask()
    assert canvas._zone_alphas[0] == painter._ze_alpha_spin.value() == 25
    canvas.redo_mask()
    assert canvas._zone_alphas[:2] == [70, 180]
    assert painter._ze_alpha_spin.value() == 70


def test_context_paste_single_shared_zone_keeps_active_alpha(painter, tmp_path):
    open_image(painter, tmp_path, (8, 6))
    painter.receive_shared_zones([(73, np.ones((6, 8), dtype=bool))])
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_alpha_spin.setValue(42)
    painter._canvas.paste_from_alpha_requested.emit()
    assert painter._canvas._zone_alphas[1] == 42
    assert painter._canvas.get_mask_as_array(1).all()


@pytest.mark.parametrize("clear", ["zone", "all"])
def test_clearing_empty_masks_preserves_redo_and_restored_pixels(painter, tmp_path, clear):
    _, pixels = open_image(painter, tmp_path, (8, 6))
    painter._ze_alpha_spin.setValue(42)
    painter._canvas.set_mask_from_array(0, np.ones((6, 8), dtype=np.uint8))
    painter._history_overlay._btn_undo.click()
    assert not painter._canvas._undo_stack
    assert len(painter._canvas._redo_stack) == 1
    if clear == "zone":
        painter._ze_clear_btn.click()
    else:
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            painter._btn_clear_all.click()
    assert not painter._canvas._undo_stack
    assert len(painter._canvas._redo_stack) == 1
    assert not painter._history_overlay._btn_undo.isEnabled()
    assert painter._history_overlay._btn_redo.isEnabled()
    painter._history_overlay._btn_redo.click()
    assert painter._on_apply()
    expected = pixels.copy()
    expected[:, :, 3] = 42
    np.testing.assert_array_equal(np.array(painter._result_img), expected)


def test_clearing_empty_selected_zone_keeps_other_zone_result_and_history(painter, tmp_path):
    _, pixels = open_image(painter, tmp_path, (8, 6))
    painter._ze_alpha_spin.setValue(42)
    painter._canvas.set_mask_from_array(0, np.ones((6, 8), dtype=np.uint8))
    assert painter._on_apply()
    result = painter._result_img
    painter._active_zone_combo.setCurrentIndex(1)
    painter._ze_clear_btn.click()
    assert painter._result_img is result
    assert len(painter._canvas._undo_stack) == 1
    assert not painter._canvas._redo_stack
    assert painter._ze_cur_idx == painter._canvas.get_active_zone() == 1
    assert painter._ze_alpha_spin.value() == 128
    expected = pixels.copy()
    expected[:, :, 3] = 42
    np.testing.assert_array_equal(np.array(result), expected)
