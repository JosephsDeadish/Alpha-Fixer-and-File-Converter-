from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from src.ui.main_window import MainWindow
from src.ui.mouse_trail import MouseTrailOverlay


@pytest.mark.parametrize(
    ("settings_values", "theme", "expected_color", "expected_style"),
    [
        (
            {"trail_enabled": True, "trail_color": "#ff69b4",
             "trail_style": "sparkle"},
            {"_trail_color": "#ffffff", "_trail": "wave"},
            "#ff69b4",
            "sparkle",
        ),
        (
            {"trail_enabled": True, "use_theme_trail": True},
            {"_effect": "fairy"},
            "#e94560",
            "fairy",
        ),
        (
            {"trail_enabled": True, "use_theme_trail": True},
            {"_trail_color": "#cc44aa", "_trail": "wave"},
            "#cc44aa",
            "wave",
        ),
    ],
)
@pytest.mark.parametrize("overlay_path", ["main", "child"])
def test_dialog_trail_resolver_matches_saved_defaults_and_theme_fallback(
        settings_values, theme, expected_color, expected_style, overlay_path):
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: settings_values.get(key, default)
    settings.get_theme.return_value = theme
    overlay = Mock()
    window = SimpleNamespace(_settings=settings)

    if overlay_path == "main":
        window._trail_overlay = overlay
        window._sync_dialog_trail_overlays = Mock()
        MainWindow._apply_trail(window)
        window._sync_dialog_trail_overlays.assert_called_once_with()
    else:
        MainWindow._apply_trail_to(window, overlay)

    overlay.set_color.assert_called_once_with(expected_color)
    overlay.set_style.assert_called_once_with(expected_style)
    overlay.set_enabled.assert_called_once_with(True)


def test_emoji_trail_renders_with_configured_custom_color():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    overlay = MouseTrailOverlay(parent)
    image = QImage(64, 64, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    try:
        overlay.set_color("#ff69b4")
        overlay._trail.append((24, 24, 1.0, "✦"))
        painter = QPainter(image)
        painter.setPen(Qt.PenStyle.NoPen)
        overlay._paint_emoji(painter)
        painter.end()
        colors = [
            image.pixelColor(x, y)
            for y in range(image.height())
            for x in range(image.width())
            if image.pixelColor(x, y).alpha() > 0
        ]
        assert colors
        color = max(colors, key=lambda rendered: rendered.alpha())
        assert color.red() > color.blue() > color.green(), color.getRgb()
        assert abs(color.green() - 105) < 20
        assert abs(color.blue() - 180) < 20
        assert len(overlay._emoji_image_cache) == 1
        overlay.set_color("#1e90ff")
        assert not overlay._emoji_image_cache
    finally:
        overlay.close()
        sip.delete(overlay)
        sip.delete(parent)
        app.processEvents()


@pytest.mark.parametrize("overlay_path", ["main", "child"])
def test_disabled_noodle_trail_stays_stopped_when_settings_are_applied(overlay_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.show()
    overlay = MouseTrailOverlay(parent)
    values = {"trail_enabled": False, "trail_style": "noodle"}
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    window = SimpleNamespace(_settings=settings, _trail_overlay=overlay,
                             _sync_dialog_trail_overlays=Mock())
    try:
        if overlay_path == "main":
            MainWindow._apply_trail(window)
        else:
            MainWindow._apply_trail_to(window, overlay)

        assert overlay._style == "noodle"
        assert not overlay._enabled
        assert overlay.isHidden()
        assert not overlay._timer.isActive()
        assert not overlay._noodle_active
        assert not overlay._noodle_links

        overlay.set_enabled(True)
        assert not overlay.isHidden()
        assert overlay._timer.isActive()
        assert overlay._noodle_active
        assert overlay._noodle_links

        overlay.set_style("dots")
        assert not overlay._noodle_active
        overlay.set_style("noodle")
        assert overlay._noodle_active
        assert overlay._noodle_links

        overlay.set_enabled(False)
        assert overlay.isHidden()
        assert not overlay._timer.isActive()
        assert not overlay._noodle_active
        assert not overlay._noodle_links
    finally:
        overlay.set_enabled(False)
        overlay.close()
        sip.delete(overlay)
        sip.delete(parent)
        app.processEvents()
