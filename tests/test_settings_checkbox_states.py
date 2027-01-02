"""Rendered Settings checkbox states across built-in and custom themes."""
from unittest.mock import patch

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QSignalBlocker, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QStyle, QStyleOptionButton

from src.core.settings_manager import SettingsManager
from src.ui.settings_dialog import SettingsDialog
from src.ui.theme_engine import HIDDEN_THEMES, PRESET_THEMES, build_stylesheet


def _indicator(checkbox):
    option = QStyleOptionButton()
    checkbox.initStyleOption(option)
    rect = checkbox.style().subElementRect(
        QStyle.SubElement.SE_CheckBoxIndicator, option, checkbox)
    return checkbox.grab().toImage().copy(rect)


def _contrast(a, b):
    def luminance(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        values = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
                  for c in channels]
        return sum(c * w for c, w in zip(values, (.2126, .7152, .0722)))
    x, y = luminance(a), luminance(b)
    return (max(x, y) + .05) / (min(x, y) + .05)


def test_settings_checkbox_states_follow_live_themes_and_preserve_values(tmp_path):
    app = QApplication.instance() or QApplication([])
    old_stylesheet = app.styleSheet()
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
        dialog = SettingsDialog(manager)
        try:
            dialog.show()
            dialog.activateWindow()
            app.processEvents()
            checkbox = dialog._master_effects_check
            dialog._settings_tabs.setCurrentWidget(
                next(dialog._settings_tabs.widget(i) for i in range(dialog._settings_tabs.count())
                     if dialog._settings_tabs.widget(i).isAncestorOf(checkbox)))
            app.processEvents()
            assert checkbox.isVisible()
            initial_values = {key: manager.get(key) for key in manager.EXPORT_KEYS}
            custom = {**PRESET_THEMES["Panda Dark"], "name": "Custom",
                      "accent": "#40ffffff", "input_bg": "#80ffffff",
                      "text": "#000000", "border": "#ffffff"}
            for theme in [*PRESET_THEMES.values(), *HIDDEN_THEMES.values(), custom]:
                dialog._theme = dict(theme)
                app.setStyleSheet(build_stylesheet(theme))
                dialog.theme_changed.emit(theme)
                dialog._settings_search.setFocus()
                QTest.mouseMove(dialog, dialog.rect().bottomRight())
                app.sendEvent(checkbox, QEvent(QEvent.Type.Leave))
                initial_size = checkbox.sizeHint()
                state_images = {}
                for enabled in (True, False):
                    checkbox.setEnabled(enabled)
                    images = []
                    for checked in (False, True):
                        with QSignalBlocker(checkbox):
                            checkbox.setChecked(checked)
                        app.processEvents()
                        images.append(_indicator(checkbox))
                        state_images[enabled, checked] = images[-1]
                    assert images[0] != images[1], (theme["name"], enabled)
                    image = images[1]
                    fill = image.pixelColor(5, 5)
                    pixels = [image.pixelColor(x, y)
                              for x in range(5, image.width() - 5)
                              for y in range(5, image.height() - 5)]
                    assert any(_contrast(pixel, fill) >= 3 for pixel in pixels), (
                        theme["name"], enabled, fill.name())
                for checked in (False, True):
                    assert state_images[True, checked] != state_images[False, checked], (
                        theme["name"], checked, "disabled")
                checkbox.setEnabled(True)
                for checked in (False, True):
                    with QSignalBlocker(checkbox):
                        checkbox.setChecked(checked)
                    dialog._settings_search.setFocus()
                    QTest.mouseMove(dialog, dialog.rect().bottomRight())
                    app.sendEvent(checkbox, QEvent(QEvent.Type.Leave))
                    app.processEvents()
                    plain = _indicator(checkbox)
                    QTest.mouseMove(checkbox, checkbox.rect().center())
                    app.sendEvent(checkbox, QEvent(QEvent.Type.Enter))
                    app.processEvents()
                    assert _indicator(checkbox) != plain, (theme["name"], checked, "hover")
                    app.sendEvent(checkbox, QEvent(QEvent.Type.Leave))
                    checkbox.setFocus(Qt.FocusReason.TabFocusReason)
                    app.processEvents()
                    assert checkbox.hasFocus()
                    assert _indicator(checkbox) != plain, (theme["name"], checked, "focus")
                    assert checkbox.sizeHint() == initial_size
            assert {key: manager.get(key) for key in manager.EXPORT_KEYS} == initial_values
        finally:
            dialog.close()
            sip.delete(dialog)
            manager.sync()
            sip.delete(manager._qs)
            app.setStyleSheet(old_stylesheet)


def test_settings_checkbox_keyboard_and_saved_preference(tmp_path):
    app = QApplication.instance() or QApplication([])
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
        dialog = SettingsDialog(manager)
        try:
            checkbox = dialog._master_effects_check
            dialog._settings_tabs.setCurrentWidget(
                next(dialog._settings_tabs.widget(i) for i in range(dialog._settings_tabs.count())
                     if dialog._settings_tabs.widget(i).isAncestorOf(checkbox)))
            dialog.show()
            dialog.activateWindow()
            app.processEvents()
            before = checkbox.isChecked()
            checkbox.setFocus()
            QTest.keyClick(checkbox, Qt.Key.Key_Space)
            assert checkbox.isChecked() != before
            assert manager.get("effects_disabled") == checkbox.isChecked()
            checkbox.setEnabled(False)
            QTest.keyClick(checkbox, Qt.Key.Key_Space)
            assert checkbox.isChecked() != before
            manager.sync()
            reloaded = SettingsManager()
            try:
                assert reloaded.get("effects_disabled") == checkbox.isChecked()
            finally:
                sip.delete(reloaded._qs)
        finally:
            dialog.close()
            sip.delete(dialog)
            manager.sync()
            sip.delete(manager._qs)
