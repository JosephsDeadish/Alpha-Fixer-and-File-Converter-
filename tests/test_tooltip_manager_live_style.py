from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QObject, QPoint
from PyQt6.QtGui import QFont, QHelpEvent
from PyQt6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QPushButton, QToolTip, QWidget

from src.ui.tooltip_manager import TooltipManager


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "event_type",
    [
        QEvent.Type.ApplicationFontChange,
        QEvent.Type.ApplicationPaletteChange,
    ],
)
def test_live_style_changes_dismiss_tooltips_using_stale_appearance(app, event_type):
    manager = TooltipManager(Mock())
    with patch.object(QToolTip, "hideText") as hide:
        handled = manager.eventFilter(app, QEvent(event_type))

    assert handled is False
    hide.assert_called_once_with()


def test_real_application_font_update_reaches_tooltip_manager(app):
    manager = TooltipManager(Mock())
    manager.install_on_app(app)
    original_font = app.font()
    changed_font = QFont(original_font)
    changed_font.setPointSize(max(1, original_font.pointSize() + 1))
    try:
        with patch.object(manager, "_hide_active_tooltip") as hide:
            app.setFont(changed_font)
            app.processEvents()
            hide.assert_called()
    finally:
        app.removeEventFilter(manager)
        app.setFont(original_font)
        app.processEvents()


def test_widget_style_change_does_not_dismiss_tooltip(app):
    manager = TooltipManager(Mock())
    manager.install_on_app(app)
    with patch.object(QToolTip, "hideText") as hide:
        handled = manager.eventFilter(QObject(), QEvent(QEvent.Type.StyleChange))

    assert handled is False
    hide.assert_not_called()
    app.removeEventFilter(manager)


def test_application_stylesheet_change_hides_once_but_widget_repolish_does_not(app):
    manager = TooltipManager(Mock())
    manager.install_on_app(app)
    original_stylesheet = app.styleSheet()
    first, second = QWidget(), QWidget()
    try:
        first.show()
        second.show()
        with patch.object(manager, "_hide_active_tooltip") as hide:
            first.setStyleSheet("QWidget { color: rgb(1, 2, 3); }")
            app.processEvents()
            hide.assert_not_called()

            app.setStyleSheet(original_stylesheet + "\nQWidget { color: rgb(4, 5, 6); }")
            app.processEvents()
            hide.assert_called_once_with()
    finally:
        app.removeEventFilter(manager)
        first.close()
        second.close()
        first.deleteLater()
        second.deleteLater()
        app.setStyleSheet(original_stylesheet)
        app.processEvents()


def test_theme_change_dismisses_current_tooltip_once(app):
    manager = TooltipManager(Mock())
    with patch.object(QToolTip, "hideText") as hide:
        manager.set_active_theme("Panda Dark")
        manager.set_active_theme("Panda Dark")

    hide.assert_called_once_with()


@pytest.mark.parametrize("kind", ["registered", "native", "list_item"])
def test_off_mode_suppresses_managed_native_and_item_tooltips(app, kind):
    settings = Mock()
    settings.get.return_value = "Off"
    manager = TooltipManager(settings)
    manager.install_on_app(app)
    widget = QListWidget() if kind == "list_item" else QPushButton()
    try:
        if kind == "registered":
            manager.register(widget, "add_files")
        elif kind == "native":
            widget.setToolTip("Native button help")
        else:
            item = QListWidgetItem("Frame")
            item.setToolTip("Frame details")
            widget.addItem(item)
        widget.show()
        app.processEvents()
        target = widget.viewport() if kind == "list_item" else widget
        position = (widget.visualItemRect(widget.item(0)).center()
                    if kind == "list_item" else target.rect().center())
        event = QHelpEvent(
            QEvent.Type.ToolTip, position, target.mapToGlobal(position)
        )
        with patch.object(QToolTip, "showText") as show, \
                patch.object(QToolTip, "hideText") as hide:
            assert QApplication.sendEvent(target, event)
            show.assert_not_called()
            hide.assert_called()
    finally:
        app.removeEventFilter(manager)
        widget.close()
        widget.deleteLater()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_registered_tooltips_use_selected_mode(app, mode):
    from src.ui.tooltip_manager import _MODE_TIPS

    settings = Mock()
    settings.get.return_value = mode
    manager = TooltipManager(settings)
    widget = QPushButton()
    manager.register(widget, "add_files")
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(widget, event)
    assert show.call_args.args[1] == _MODE_TIPS[mode][0]["add_files"][0]
    widget.deleteLater()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_painter_registered_slot_tooltips_confirm_in_every_variant(app, mode):
    from src.ui.selective_alpha_tool import SelectiveAlphaTool
    from src.ui.tooltip_manager import _MODE_TIPS

    settings = Mock()
    settings.get.return_value = mode
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    painter.register_tooltips(manager)
    try:
        for key, button in (
            ("sa_slot_save", painter._btn_slot_save),
            ("sa_slot_del", painter._btn_slot_del),
            ("sa_slot_clear", painter._btn_slot_clear),
        ):
            for index in range(len(_MODE_TIPS[mode][0][key])):
                manager._last_shown_key = key
                manager._shown_idx[key] = index
                event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
                with patch.object(QToolTip, "showText") as show:
                    assert manager.eventFilter(button, event)
                text = show.call_args.args[1].lower()
                assert "occupied slots require confirmation" in text
                assert "empty slots do not" in text
                assert "zero confirmation" not in text
                assert "no confirmation dialog" not in text
                assert "confirm mentally" not in text
    finally:
        painter.close()
        painter.deleteLater()
        app.processEvents()


def test_switching_modes_with_current_tooltip_clamps_cycle_index(app):
    settings = Mock()
    manager = TooltipManager(settings)
    widget = QPushButton()
    manager.register(widget, "add_files")
    manager._last_shown_key = "add_files"
    manager._shown_idx["add_files"] = 100
    settings.get.return_value = "Beginner"
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(widget, event)
    assert show.call_args.args[1]
    widget.deleteLater()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
@pytest.mark.parametrize("key", ["timeline_move_earlier", "timeline_move_later"])
def test_reorder_tooltips_are_present_for_each_wording_mode(app, mode, key):
    from src.ui.tooltip_manager import _MODE_TIPS

    variants = _MODE_TIPS[mode][0][key]
    assert len(variants) >= 2
    assert all(variant.strip() for variant in variants)
    assert ("earlier" if key.endswith("earlier") else "later") in variants[0].lower()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
@pytest.mark.parametrize(
    "key",
    ["video_undo", "video_redo", "project_save", "project_open", "project_recover"],
)
def test_history_and_project_tooltips_are_present_for_each_wording_mode(app, mode, key):
    from src.ui.tooltip_manager import _MODE_TIPS

    variants = _MODE_TIPS[mode][0][key]
    assert variants
    assert all(variant.strip() for variant in variants)


@pytest.mark.parametrize(
    "key",
    ["gif_stream_selection", "video_stream_selection", "video_adjustment"],
)
def test_builder_tooltips_have_mode_variants(key):
    from src.ui.tooltip_manager import _MODE_TIPS

    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        variants = _MODE_TIPS[mode][0][key]
        assert len(variants) >= 3
        assert all(variant.strip() for variant in variants)


def test_legacy_dumbed_down_setting_resolves_to_beginner(app):
    from src.ui.tooltip_manager import TooltipManager, normalize_tooltip_mode

    settings = Mock()
    settings.get.return_value = "Dumbed Down"
    assert normalize_tooltip_mode("Dumbed Down") == "Beginner"
    assert TooltipManager(settings).mode() == "Beginner"
