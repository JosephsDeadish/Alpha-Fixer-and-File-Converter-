from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.ui.main_window import MainWindow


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
