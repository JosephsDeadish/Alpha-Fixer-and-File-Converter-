from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QToolTip, QWidget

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
