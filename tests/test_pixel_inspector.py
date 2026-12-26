"""Raw-pixel inspection stays aligned with comparison rendering."""
from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QContextMenuEvent, QImage, QPixmap
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMenu

from src.ui.preview_pane import BeforeAfterWidget


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def comparison(app):
    widget = BeforeAfterWidget()
    widget.resize(400, 200)
    before = QImage(4, 2, QImage.Format.Format_RGBA8888)
    after = QImage(4, 2, QImage.Format.Format_RGBA8888)
    before.fill(QColor(10, 20, 30, 64))
    after.fill(QColor(40, 50, 60, 128))
    before.setPixelColor(3, 1, QColor(1, 2, 3, 0))
    widget.set_before(before)
    widget.set_after(after)
    yield widget
    widget.close()
    sip.delete(widget)
    app.processEvents()


def test_inspection_reports_raw_original_and_adjusted(comparison):
    text = comparison.inspect_pixel(QPoint(350, 150))
    assert text == ("Original x:3 y:1 RGBA (1, 2, 3, 0)\n"
                    "Adjusted x:3 y:1 RGBA (40, 50, 60, 128)")
    overlay = comparison.before_image().copy()
    overlay.fill(QColor("red"))
    comparison.set_before(overlay, store_raw=False)
    assert comparison.inspect_pixel(QPoint(350, 150)) == text


@pytest.mark.parametrize("zoom", [1.0, 1.25, 2.0, 3.5])
def test_zoom_and_pan_inspection_use_render_geometry(comparison, zoom):
    comparison._zoom = zoom
    comparison._pan_x = 13
    comparison._pan_y = -7
    comparison._clamp_pan()
    rect = comparison._image_rect(comparison._pix_before)
    point = QPoint(rect.x() + rect.width() * 3 // 4,
                   rect.y() + rect.height() * 3 // 4)
    assert "Original x:3 y:1 RGBA (1, 2, 3, 0)" in comparison.inspect_pixel(point)


def test_letterbox_margins_do_not_report_pixels(comparison):
    comparison.resize(400, 400)
    assert comparison.inspect_pixel(QPoint(100, 20)) == ""
    assert "x:1 y:0" in comparison.inspect_pixel(QPoint(150, 150))


def test_loading_and_clear_do_not_offer_stale_adjusted_pixels(comparison):
    comparison.set_loading()
    assert "Adjusted" not in comparison.inspect_pixel(QPoint(150, 150))
    comparison.clear()
    assert comparison.inspect_pixel(QPoint(150, 150)) == ""
    assert comparison._inspection_text == ""


def test_resized_adjusted_image_reports_its_own_coordinates(comparison):
    resized = QImage(8, 4, QImage.Format.Format_RGBA8888)
    resized.fill(QColor(40, 50, 60, 128))
    comparison.set_after(resized)
    assert comparison.inspect_pixel(QPoint(350, 150)) == (
        "Original x:3 y:1 RGBA (1, 2, 3, 0)\n"
        "Adjusted x:7 y:3 RGBA (40, 50, 60, 128)"
    )


def test_hover_and_keyboard_copy(app, comparison):
    comparison.show()
    app.processEvents()
    QTest.mouseMove(comparison, QPoint(150, 50))
    app.processEvents()
    assert "Original x:1 y:0 RGBA (10, 20, 30, 64)" in comparison.toolTip()
    assert "Adjusted x:1 y:0 RGBA (40, 50, 60, 128)" in comparison.accessibleDescription()
    comparison.setFocus()
    QTest.keyClick(comparison, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert app.clipboard().text() == comparison._inspection_text
    comparison.clear()
    assert "RGBA (10" not in comparison.accessibleDescription()


def test_context_copy_uses_clicked_pixel_and_releases_menu(app, comparison):
    from src.ui.tooltip_manager import TooltipManager

    point = QPoint(350, 150)
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, comparison.mapToGlobal(point))
    manager = TooltipManager(Mock())
    comparison._tooltip_mgr = manager
    registered = []

    def choose(menu, _position):
        action = menu.actions()[0]
        assert action.text() == "Copy inspected RGBA values"
        assert action.isEnabled()
        registered.append(manager._menu_action_keys[id(menu)][1][id(action)][1])
        comparison._clear_inspection()
        return action

    with patch.object(QMenu, "exec", choose):
        comparison.contextMenuEvent(event)
    assert app.clipboard().text() == comparison.inspect_pixel(point)
    assert registered == ["preview_menu_copy_rgba"]
    assert event.isAccepted()


def test_context_copy_disabled_for_empty_preview(comparison):
    comparison.clear()
    point = QPoint(50, 50)
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, comparison.mapToGlobal(point))

    def choose(menu, _position):
        assert not menu.actions()[0].isEnabled()
        return None

    with patch.object(QMenu, "exec", choose):
        comparison.contextMenuEvent(event)


def test_keyboard_context_menu_copies_last_inspected_sample(app, comparison):
    comparison._inspection_text = comparison.inspect_pixel(QPoint(350, 150))
    expected = comparison._inspection_text
    event = QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint())

    def choose(menu, _position):
        assert menu.actions()[0].isEnabled()
        return menu.actions()[0]

    with patch.object(QMenu, "exec", choose):
        comparison.contextMenuEvent(event)
    assert app.clipboard().text() == expected


def test_animated_original_uses_current_frame_in_popout(app, comparison):
    from PyQt6.QtWidgets import QDialog

    dialog = QDialog(comparison)
    popped = BeforeAfterWidget(dialog)
    popped.resize(400, 200)
    comparison._popout_dialog = dialog
    comparison._movie_path = "animated.gif"
    live = QImage(4, 2, QImage.Format.Format_RGBA8888)
    live.fill(QColor(90, 80, 70, 255))
    comparison._pix_before = QPixmap.fromImage(live)
    popped._inspection_text = "stale"
    comparison._sync_popout_state()
    assert popped._movie is None
    assert popped._inspection_text == ""
    assert "Original x:1 y:0 RGBA (90, 80, 70, 255)" in popped.inspect_pixel(QPoint(150, 50))
    comparison._popout_dialog = None
    sip.delete(dialog)


def test_animation_tick_and_zoom_invalidate_copied_values(comparison):
    comparison._inspection_text = "stale"
    comparison.zoom_in()
    assert comparison._inspection_text == ""
    movie = Mock()
    movie.currentPixmap.return_value = comparison._pix_before
    comparison._movie = movie
    comparison._inspection_text = "stale"
    comparison._on_movie_frame(1)
    assert comparison._inspection_text == ""
    comparison._movie = None
