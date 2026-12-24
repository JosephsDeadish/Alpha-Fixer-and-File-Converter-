"""Settings tooltip completeness and runtime wording regressions."""

import ast
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.core.settings_manager import SettingsManager
from src.ui.settings_dialog import SettingsDialog
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


MODES = ("Normal", "Beginner", "No Filter 🤬")
SOURCE = Path(__file__).resolve().parents[1] / "src/ui/settings_dialog.py"
NEW_CONTROLS = {
    "_settings_search", "_master_effects_check", "_custom_bg_check",
    "_use_theme_bg_check", "_custom_bg_path_edit", "_custom_bg_browse_btn",
    "_custom_bg_recent_combo", "_hold_effects_check", "_use_theme_hold_check",
    "_hold_key_combo", "_use_theme_flock_check", "_cursor_enable_check",
    "_click_sound_path_edit", "_click_sound_browse_btn", "_click_sound_clear_btn",
    "_btn_height_combo", "_widget_spacing_combo", "_border_radius_combo",
    "_panel_padding_combo", "_individual_reset_combo", "_btn_reset_setting",
    "_btn_close",
}


def _registrations():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    method = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "register_tooltips")
    return {
        call.args[0].attr: call.args[1].value
        for call in ast.walk(method)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
        and call.func.attr == "register" and len(call.args) == 2
        and isinstance(call.args[0], ast.Attribute)
        and isinstance(call.args[0].value, ast.Name) and call.args[0].value.id == "self"
        and isinstance(call.args[1], ast.Constant)
    }


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        widget = SettingsDialog(settings)
        yield widget, settings
        widget.close()
        sip.delete(widget)
        settings.sync()
        sip.delete(settings._qs)


def test_registered_settings_controls_have_complete_variants():
    controls = _registrations()
    assert NEW_CONTROLS <= controls.keys()
    for mode in MODES:
        for key in controls.values():
            variants = _MODE_TIPS[mode][0][key]
            assert len(variants) >= 2
            assert all(isinstance(tip, str) and tip.strip() for tip in variants)


@pytest.mark.parametrize("mode", MODES)
def test_registered_settings_controls_resolve_every_variant_and_off(app, dialog, mode):
    widget, settings = dialog
    settings.set("tooltip_mode", mode)
    manager = TooltipManager(settings)
    controls = {getattr(widget, name): key for name, key in _registrations().items()}
    controls.update({button: "theme_color_btn" for button in widget._color_buttons.values()})
    before = {control: (control.accessibleName(), control.accessibleDescription(),
                        control.isEnabled()) for control in controls}
    widget.register_tooltips(manager)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        for control, key in controls.items():
            name, description, enabled = before[control]
            assert manager._widget_keys[id(control)] == key
            assert control.accessibleName() == name
            assert control.accessibleDescription() == (description or _MODE_TIPS["Normal"][0][key][0])
            assert control.isEnabled() == enabled
            assert not control.toolTip()
            for index, variant in enumerate(_MODE_TIPS[mode][0][key]):
                manager._last_shown_key = key
                manager._shown_idx[key] = index
                assert manager.eventFilter(control, event)
                assert show.call_args.args[1] == variant

    settings.set("tooltip_mode", "Off")
    with patch.object(QToolTip, "showText") as show:
        for control in controls:
            assert manager.eventFilter(control, event)
            assert control.accessibleDescription()
        show.assert_not_called()


@pytest.mark.parametrize("mode", MODES)
def test_each_settings_tab_resolves_its_own_tip(app, dialog, mode):
    widget, settings = dialog
    settings.set("tooltip_mode", mode)
    manager = TooltipManager(settings)
    widget.register_tooltips(manager)
    bar = widget._settings_tabs.tabBar()
    keys = manager._tab_bar_keys[id(bar)]
    assert keys == ["settings_theme_tab", "settings_general_tab",
                    "settings_sound_tab", "settings_effects_tab"]
    assert len(keys) == bar.count()
    with patch.object(QToolTip, "showText") as show:
        for index, key in enumerate(keys):
            position = bar.tabRect(index).center()
            event = QHelpEvent(QEvent.Type.ToolTip, position, bar.mapToGlobal(position))
            manager._last_shown_key = None
            assert manager.eventFilter(bar, event)
            assert show.call_args.args[1] == _MODE_TIPS[mode][0][key][0]
    settings.set("tooltip_mode", "Off")
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(bar, event)
        show.assert_not_called()


@pytest.mark.parametrize("mode", MODES)
def test_recovery_and_reset_help_describes_scope(mode):
    tips = _MODE_TIPS[mode][0]
    expected = {
        "export_custom_theme": ("preferences", "json", "history", "unlock"),
        "import_custom_theme": ("preferences", "json", "restart", "history", "unlock"),
        "delete_custom_theme": ("saved theme", "confirm", "built-in"),
        "reset_all_settings": ("confirm", "preferences", "unlock", "history", "restart"),
        "reset_unlocks_btn": ("confirm", "unlock", "counter", "history"),
        "settings_reset_selected": ("confirm", "categor"),
    }
    for key, terms in expected.items():
        for tip in tips[key]:
            assert all(term in tip.lower() for term in terms), (key, tip)
            if key == "delete_custom_theme":
                assert "backup" in tip.lower() or "back up" in tip.lower()
