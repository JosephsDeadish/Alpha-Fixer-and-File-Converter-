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
            {"_trail": "wave"},
            "#e94560",
            "wave",
        ),
    ],
)
def test_dialog_trail_resolver_matches_saved_defaults_and_theme_fallback(
        settings_values, theme, expected_color, expected_style):
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: settings_values.get(key, default)
    settings.get_theme.return_value = theme
    overlay = Mock()

    MainWindow._apply_trail_to(SimpleNamespace(_settings=settings), overlay)

    overlay.set_color.assert_called_once_with(expected_color)
    overlay.set_style.assert_called_once_with(expected_style)
    overlay.set_enabled.assert_called_once_with(True)
