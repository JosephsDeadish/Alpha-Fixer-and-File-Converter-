"""Independent visual-effect modes and preference restoration."""
import json
import pytest
from unittest.mock import Mock, mock_open, patch

from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QGroupBox, QMessageBox

from src.core.settings_manager import SettingsManager
from src.ui.settings_dialog import SettingsDialog
from src.ui.theme_engine import PRESET_THEMES


class MemorySettings:
    def __init__(self):
        self.values = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value

    def sync(self):
        pass


@pytest.fixture
def dialog():
    app = QApplication.instance() or QApplication([])
    manager = SettingsManager.__new__(SettingsManager)
    manager._qs = MemorySettings()
    widget = SettingsDialog(manager)
    yield widget, manager, app
    widget.close()
    sip.delete(widget)


@pytest.mark.parametrize("mode_name,style_name,manual,preference,enabled,follow", [
    ("_click_effect_mode", "_effect_combo", "shark", "last_effect_key_pref",
     "click_effects_enabled", "use_theme_effect"),
    ("_hold_effect_mode", "_hold_key_combo", "shake", "hold_effects_key",
     "hold_effects_enabled", "use_theme_hold_effects"),
    ("_drip_effect_mode", "_bg_drip_combo", "water", "bg_drip_type",
     "bg_drip_enabled", "use_theme_drip"),
    ("_flock_effect_mode", "_bg_flock_combo", "fish", "bg_flock_style",
     "bg_flock_enabled", "use_theme_flock"),
    ("_ambient_effect_mode", "_bg_ambient_combo", "snow", "bg_ambient_type",
     "bg_ambient_enabled", "use_theme_ambient"),
])
def test_modes_preserve_manual_choice_and_reopen(
        dialog, mode_name, style_name, manual, preference, enabled, follow):
    widget, manager, _ = dialog
    mode, style = getattr(widget, mode_name), getattr(widget, style_name)
    assert mode.currentData() == "off"
    mode.setCurrentIndex(mode.findData("custom"))
    style.setCurrentIndex(style.findData(manual))
    assert manager.get(preference) == manual
    mode.setCurrentIndex(mode.findData("theme"))
    assert manager.get(enabled) and manager.get(follow)
    assert manager.get(preference) == manual
    assert not style.isEnabled()
    widget._rebuild_theme_combo(select="Bat Cave")
    widget._on_preset_selected_live()
    assert manager.get(preference) == manual
    mode.setCurrentIndex(mode.findData("off"))
    assert not manager.get(enabled)
    assert manager.get(follow)
    reopened = SettingsDialog(manager)
    try:
        restored_mode = getattr(reopened, mode_name)
        assert restored_mode.currentData() == "off"
        restored_mode.setCurrentIndex(restored_mode.findData("custom"))
        assert getattr(reopened, style_name).currentData() == manual
        assert manager.get(preference) == manual
        assert manager.get(enabled) and not manager.get(follow)
    finally:
        reopened.close()
        sip.delete(reopened)


@pytest.mark.parametrize("mode_name,enabled,follow", [
    ("_click_effect_mode", "click_effects_enabled", "use_theme_effect"),
    ("_hold_effect_mode", "hold_effects_enabled", "use_theme_hold_effects"),
    ("_drip_effect_mode", "bg_drip_enabled", "use_theme_drip"),
    ("_flock_effect_mode", "bg_flock_enabled", "use_theme_flock"),
    ("_ambient_effect_mode", "bg_ambient_enabled", "use_theme_ambient"),
])
def test_mode_change_publishes_only_complete_state(dialog, mode_name, enabled, follow):
    widget, manager, _ = dialog
    mode = getattr(widget, mode_name)
    observed = []
    widget.settings_changed.connect(
        lambda: observed.append((manager.get(enabled), manager.get(follow))))
    mode.setCurrentIndex(mode.findData("theme"))
    assert observed == [(True, True)]
    observed.clear()
    mode.setCurrentIndex(mode.findData("off"))
    assert observed == [(False, True)]
    observed.clear()
    mode.setCurrentIndex(mode.findData("custom"))
    assert observed == [(True, False)]


def test_mode_controls_are_searchable_and_registered(dialog):
    widget, _, app = dialog
    manager = Mock()
    widget.register_tooltips(manager)
    from src.ui.tooltip_manager import _MODE_TIPS
    for attr, tip_key in widget._mode_tooltip_keys.items():
        mode = getattr(widget, attr)
        assert any(call.args[0] is mode for call in manager.register.call_args_list)
        assert "Off disables" in mode.accessibleDescription()
        assert mode.parentWidget().layout().indexOf(mode) >= 0
        for mode_name in ("Normal", "Beginner", "No Filter 🤬"):
            variants = _MODE_TIPS[mode_name][0][tip_key]
            assert len(variants) >= 2
            assert variants[0] != variants[1]
    widget.show()
    widget._settings_search.setText("Background flock mode")
    app.processEvents()
    assert widget._flock_effect_mode.isVisible()
    assert any(group.title() == "Background Effects" and group.isVisible()
               for group in widget.findChildren(QGroupBox))


@pytest.mark.parametrize("mode_name,enabled,follow", [
    ("_notification_mode", "notif_overlay_enabled", "use_theme_notif"),
    ("_trail_mode", "trail_enabled", "use_theme_trail"),
    ("_cursor_mode", "cursor_enabled", "use_theme_cursor"),
    ("_sound_mode", "sound_enabled", "use_theme_sound"),
    ("_button_anim_mode", "button_anim_enabled", "use_theme_button_anim"),
    ("_banner_anim_mode", "animated_banner_enabled", "banner_use_theme_anim"),
    ("_background_mode", "custom_bg_enabled", "use_theme_bg"),
])
def test_theme_component_modes_persist_and_preview_live(
        dialog, mode_name, enabled, follow):
    widget, manager, _ = dialog
    mode = getattr(widget, mode_name)
    observed = []
    widget.settings_changed.connect(
        lambda: observed.append((manager.get(enabled), manager.get(follow))))

    mode.setCurrentIndex(mode.findData("off"))
    observed.clear()
    mode.setCurrentIndex(mode.findData("theme"))
    assert manager.get(enabled) and manager.get(follow)
    assert observed == [(True, True)]
    widget._rebuild_theme_combo(select="Bat Cave")
    widget._on_preset_selected_live()
    assert mode.currentData() == "theme"
    assert manager.get(enabled) and manager.get(follow)
    observed.clear()
    mode.setCurrentIndex(mode.findData("off"))
    assert not manager.get(enabled) and manager.get(follow)
    assert observed == [(False, True)]
    observed.clear()
    mode.setCurrentIndex(mode.findData("custom"))
    assert manager.get(enabled) and not manager.get(follow)
    assert observed == [(True, False)]
    widget._rebuild_theme_combo(select="Gore")
    widget._on_preset_selected_live()
    assert mode.currentData() == "custom"
    assert manager.get(enabled) and not manager.get(follow)

    reopened = SettingsDialog(manager)
    try:
        assert getattr(reopened, mode_name).currentData() == "custom"
    finally:
        reopened.close()
        sip.delete(reopened)


@pytest.mark.parametrize("mode_name,setting_id,default_mode", [
    ("_click_effect_mode", "click_effects", "off"),
    ("_hold_effect_mode", "hold_effects", "off"),
    ("_drip_effect_mode", "background_drip", "off"),
    ("_flock_effect_mode", "background_flock", "off"),
    ("_ambient_effect_mode", "background_ambient", "off"),
    ("_notification_mode", "notifications", "theme"),
    ("_trail_mode", "trail", "off"),
    ("_cursor_mode", "cursor", "off"),
    ("_sound_mode", "sound", "off"),
    ("_button_anim_mode", "button_animation", "off"),
    ("_banner_anim_mode", "banner_animation", "off"),
    ("_background_mode", "custom_background", "off"),
])
def test_individual_mode_reset_restores_factory_mode(
        dialog, mode_name, setting_id, default_mode):
    widget, _, _ = dialog
    mode = getattr(widget, mode_name)
    mode.setCurrentIndex(mode.findData("custom"))
    widget._reset_setting(setting_id)
    assert mode.currentData() == default_mode


def test_master_disable_blocks_all_mode_controls_and_restores_them(dialog):
    widget, manager, _ = dialog
    for mode, _, _ in widget._effect_modes:
        mode.setCurrentIndex(mode.findData("custom"))
    values = {key: manager.get(key) for key in (
        "click_effects_enabled", "hold_effects_enabled", "bg_drip_enabled",
        "bg_flock_enabled", "bg_ambient_enabled")}
    widget._master_effects_check.setChecked(True)
    assert all(not mode.isEnabled() for mode, _, _ in widget._effect_modes)
    assert all(not control.isEnabled() for control in (
        widget._effect_combo, widget._hold_key_combo, widget._bg_drip_combo,
        widget._bg_flock_combo, widget._bg_ambient_combo))
    assert {key: manager.get(key) for key in values} == values
    widget._master_effects_check.setChecked(False)
    assert all(mode.isEnabled() for mode, _, _ in widget._effect_modes)
    assert all(mode.currentData() == "custom" for mode, _, _ in widget._effect_modes)
    assert {key: manager.get(key) for key in values} == values


def test_off_mode_does_not_change_other_effect_modes(dialog):
    widget, manager, _ = dialog
    for mode, _, _ in widget._effect_modes:
        mode.setCurrentIndex(mode.findData("theme"))
    widget._drip_effect_mode.setCurrentIndex(widget._drip_effect_mode.findData("off"))
    assert not manager.get("bg_drip_enabled")
    assert all(mode.currentData() == "theme" for mode, _, _ in widget._effect_modes
               if mode is not widget._drip_effect_mode)


def test_background_effect_reset_is_independent_and_live(dialog):
    widget, manager, _ = dialog
    widget._flock_effect_mode.setCurrentIndex(widget._flock_effect_mode.findData("custom"))
    widget._bg_flock_combo.setCurrentIndex(widget._bg_flock_combo.findData("fish"))
    widget._drip_effect_mode.setCurrentIndex(widget._drip_effect_mode.findData("custom"))
    widget._bg_drip_combo.setCurrentIndex(widget._bg_drip_combo.findData("water"))
    changes = []
    widget.settings_changed.connect(lambda: changes.append(True))
    widget._reset_setting("background_drip")
    assert widget._drip_effect_mode.currentData() == "off"
    assert manager.get("bg_drip_type") == "blood"
    assert widget._flock_effect_mode.currentData() == "custom"
    assert manager.get("bg_flock_style") == "fish"
    assert changes


@pytest.mark.parametrize("kind", ["preset", "saved", "import"])
def test_custom_click_survives_theme_change_without_rewriting_metadata(dialog, kind):
    from src.ui.main_window import MainWindow

    widget, manager, _ = dialog
    mode = widget._click_effect_mode
    mode.setCurrentIndex(mode.findData("custom"))
    widget._effect_combo.setCurrentIndex(widget._effect_combo.findData("shark"))
    theme = dict(PRESET_THEMES["Gore"])
    if kind == "saved":
        theme["name"] = "Saved Gore"
        manager.save_named_theme(theme["name"], theme)
        widget._rebuild_theme_combo(select="★ Saved Gore")
        widget._on_preset_selected_live()
    elif kind == "import":
        theme["name"] = "Imported Gore"
        with patch("src.ui.settings_dialog.QFileDialog.getOpenFileName",
                   return_value=("theme.json", "")), \
                patch("builtins.open", mock_open(read_data=json.dumps(theme))), \
                patch.object(QMessageBox, "information"):
            widget._import_theme()
    else:
        widget._rebuild_theme_combo(select="Gore")
        widget._on_preset_selected_live()

    assert manager.get_theme() == theme
    assert widget._effect_combo.currentData() == "shark"
    assert manager.get("last_effect_key_pref") == "shark"
    host = Mock(_settings=manager, _click_effects=Mock())
    MainWindow._apply_theme_effect(host)
    host._click_effects.set_effect.assert_called_once_with("shark")
    manager.set("bg_drip_enabled", True)
    manager.set("use_theme_drip", True)
    MainWindow._apply_bg_drip(host)
    host._click_effects.set_bg_drip.assert_called_once_with("blood", True)

    mode.setCurrentIndex(mode.findData("theme"))
    assert widget._effect_combo.currentData() == "gore"
    assert manager.get_theme() == theme
    mode.setCurrentIndex(mode.findData("custom"))
    assert widget._effect_combo.currentData() == "shark"
    assert manager.get_theme() == theme
    reopened = SettingsDialog(manager)
    try:
        assert reopened._effect_combo.currentData() == "shark"
        assert manager.get_theme() == theme
    finally:
        reopened.close()
        sip.delete(reopened)


def test_legacy_theme_effect_is_preserved_when_switching_themes(dialog):
    widget, manager, _ = dialog
    theme = dict(PRESET_THEMES["Gore"], name="Legacy custom")
    manager.set_theme(theme)
    manager.set("click_effects_enabled", True)
    widget._theme = theme
    widget._load_values()
    assert manager.get("last_effect_key_pref") is None
    assert widget._effect_combo.currentData() == "gore"
    widget._rebuild_theme_combo(select="Bat Cave")
    widget._on_preset_selected_live()
    assert manager.get("last_effect_key_pref") == "gore"
    assert widget._effect_combo.currentData() == "gore"
    assert manager.get_theme() == PRESET_THEMES["Bat Cave"]
    reopened = SettingsDialog(manager)
    try:
        assert reopened._effect_combo.currentData() == "gore"
    finally:
        reopened.close()
        sip.delete(reopened)


@pytest.mark.parametrize("stale", ["default", "shark"])
def test_upgrade_ignores_stale_legacy_manual_preference(dialog, stale):
    from src.ui.theme_engine import resolve_click_effect
    from src.ui.main_window import MainWindow

    widget, manager, _ = dialog
    legacy = dict(PRESET_THEMES["Gore"], name="Legacy custom")
    manager.set_theme(legacy)
    manager.set("click_effects_enabled", True)
    manager.set("last_effect_key_pref", stale)
    widget._theme = legacy
    widget._load_values()
    assert resolve_click_effect(manager) == "gore"
    assert widget._effect_combo.currentData() == "gore"
    assert not manager.get("click_effect_manual_independent")
    host = Mock(_settings=manager, _click_effects=Mock())
    MainWindow._apply_theme_effect(host)
    host._click_effects.set_effect.assert_called_once_with("gore")
    widget._rebuild_theme_combo(select="Bat Cave")
    widget._on_preset_selected_live()
    assert manager.get("click_effect_manual_independent")
    assert manager.get("last_effect_key_pref") == "gore"
    assert resolve_click_effect(manager) == "gore"
    assert manager.get_theme() == PRESET_THEMES["Bat Cave"]


def test_legacy_theme_mode_retains_manual_choice_when_switching_themes(dialog):
    widget, manager, _ = dialog
    manager.set("click_effects_enabled", True)
    manager.set("use_theme_effect", True)
    manager.set("last_effect_key_pref", "shark")
    widget._load_values()
    widget._rebuild_theme_combo(select="Gore")
    widget._on_preset_selected_live()
    mode = widget._click_effect_mode
    mode.setCurrentIndex(mode.findData("custom"))
    assert widget._effect_combo.currentData() == "shark"
    assert manager.get("click_effect_manual_independent")


@pytest.mark.parametrize("legacy", [True, False])
def test_backup_import_distinguishes_legacy_and_independent_effects(dialog, legacy):
    from src.ui.theme_engine import resolve_click_effect

    _, manager, _ = dialog
    theme = dict(PRESET_THEMES["Gore"], name="Imported backup")
    payload = {"theme_data": json.dumps(theme), "use_theme_effect": False,
               "last_effect_key_pref": "shark"}
    manager.set("click_effect_manual_independent", True)
    if not legacy:
        payload["click_effect_manual_independent"] = True
    with patch("builtins.open", mock_open(read_data=json.dumps(payload))):
        assert set(manager.import_settings("backup.json")) == set(payload)
    assert manager.get_theme() == theme
    assert manager.get("click_effect_manual_independent") is not legacy
    assert resolve_click_effect(manager) == ("gore" if legacy else "shark")


def test_legacy_theme_fallback_ignores_unsaved_default(dialog):
    from src.ui.theme_engine import resolve_click_effect

    widget, manager, _ = dialog
    legacy = dict(PRESET_THEMES["Gore"], name="Legacy custom")
    manager.set_theme(legacy)
    manager.set("click_effects_enabled", True)
    widget._theme = legacy
    with patch.dict(SettingsManager._DEFAULTS, {"last_effect_key_pref": "default"}):
        assert resolve_click_effect(manager) == "gore"
        widget._load_values()
        assert widget._effect_combo.currentData() == "gore"
        widget._rebuild_theme_combo(select="Bat Cave")
        widget._on_preset_selected_live()
        assert manager.get("last_effect_key_pref", "") == "gore"
        assert resolve_click_effect(manager) == "gore"


def test_imported_legacy_theme_uses_its_effect_without_a_manual_preference(dialog):
    from src.ui.theme_engine import resolve_click_effect

    widget, manager, _ = dialog
    theme = dict(PRESET_THEMES["Gore"], name="Imported legacy")
    with patch("src.ui.settings_dialog.QFileDialog.getOpenFileName",
               return_value=("theme.json", "")), \
            patch("builtins.open", mock_open(read_data=json.dumps(theme))), \
            patch.object(QMessageBox, "information"):
        widget._import_theme()
    assert manager.get_theme() == theme
    assert not manager.get("last_effect_key_pref", "")
    assert resolve_click_effect(manager) == "gore"
    assert widget._effect_combo.currentData() == "gore"


def test_unset_manual_effect_follows_theme_until_custom_is_selected(dialog):
    widget, manager, _ = dialog
    mode = widget._click_effect_mode
    widget._rebuild_theme_combo(select="Gore")
    widget._on_preset_selected_live()
    assert not manager.get("last_effect_key_pref", "")
    mode.setCurrentIndex(mode.findData("theme"))
    mode.setCurrentIndex(mode.findData("custom"))
    assert widget._effect_combo.currentData() == "gore"
    assert manager.get("last_effect_key_pref", "") == "gore"


def test_theme_export_includes_manual_effect_without_changing_live_theme(dialog):
    from contextlib import contextmanager

    widget, manager, _ = dialog
    widget._theme = dict(widget._theme, name="Exported custom")
    manager.set_theme(widget._theme)
    original = manager.get_theme()
    widget._effect_combo.setCurrentIndex(widget._effect_combo.findData("shark"))
    writer = mock_open()

    @contextmanager
    def staged(*_args, **_kwargs):
        yield "theme.json"

    with patch("src.ui.settings_dialog.QFileDialog.getSaveFileName",
               return_value=("theme.json", "")), \
            patch("src.ui._ui_utils.staged_output_path", staged), \
            patch("builtins.open", writer), \
            patch.object(QMessageBox, "information"):
        widget._export_theme()
    data = "".join(call.args[0] for call in writer().write.call_args_list)
    assert json.loads(data) == {**original, "_effect": "shark"}
    assert manager.get_theme() == original
    imported_manager = SettingsManager.__new__(SettingsManager)
    imported_manager._qs = MemorySettings()
    imported = SettingsDialog(imported_manager)
    try:
        with patch("src.ui.settings_dialog.QFileDialog.getOpenFileName",
                   return_value=("theme.json", "")), \
                patch("builtins.open", mock_open(read_data=data)), \
                patch.object(QMessageBox, "information"):
            imported._import_theme()
        assert imported_manager.get_theme()["_effect"] == "shark"
        assert imported._effect_combo.currentData() == "shark"
    finally:
        imported.close()
        sip.delete(imported)


def test_saving_theme_includes_manual_effect_without_changing_live_metadata(dialog):
    widget, manager, _ = dialog
    original_effect = manager.get_theme()["_effect"]
    widget._effect_combo.setCurrentIndex(widget._effect_combo.findData("shark"))
    with patch("src.ui.settings_dialog.QInputDialog.getText",
               return_value=("Saved theme", True)), \
            patch.object(QMessageBox, "information"):
        widget._save_custom_theme()
    assert manager.get_saved_themes()["Saved theme"]["_effect"] == "shark"
    assert manager.get_theme()["_effect"] == original_effect
    assert manager.get("last_effect_key_pref") == "shark"


def test_explicit_default_manual_effect_is_not_treated_as_missing(dialog):
    from src.ui.theme_engine import resolve_click_effect

    widget, manager, _ = dialog
    manager.set_theme(dict(PRESET_THEMES["Gore"], name="Legacy custom"))
    manager.set("last_effect_key_pref", "default")
    manager.set("click_effect_manual_independent", True)
    widget._theme = manager.get_theme()
    widget._load_values()
    assert widget._effect_combo.currentData() == "default"
    assert resolve_click_effect(manager) == "default"


def test_theme_switch_updates_real_dialog_preview_without_losing_custom_click(dialog):
    from src.ui.click_effects import ClickEffectsOverlay
    from src.ui.main_window import MainWindow

    _, manager, app = dialog
    window = MainWindow(manager)
    observed = []

    def inspect_preview(settings_dialog):
        overlay = settings_dialog.findChild(ClickEffectsOverlay)
        mode = settings_dialog._click_effect_mode
        mode.setCurrentIndex(mode.findData("custom"))
        settings_dialog._effect_combo.setCurrentIndex(
            settings_dialog._effect_combo.findData("shark"))
        observed.append(overlay._effect_key)
        settings_dialog._rebuild_theme_combo(select="Gore")
        settings_dialog._on_preset_selected_live()
        observed.append(overlay._effect_key)
        mode.setCurrentIndex(mode.findData("theme"))
        observed.append(overlay._effect_key)
        mode.setCurrentIndex(mode.findData("custom"))
        observed.append(overlay._effect_key)
        return 0

    try:
        with patch.object(SettingsDialog, "exec", inspect_preview):
            window._open_settings()
        window._apply_settings_now()
        assert observed == ["shark", "shark", "gore", "shark"]
        assert window._click_effects._effect_key == "shark"
        assert manager.get_theme() == PRESET_THEMES["Gore"]
    finally:
        window.close()
        sip.delete(window)
        app.processEvents()


@pytest.mark.parametrize("initially_disabled", [False, True])
def test_settings_preview_master_disable_stops_theme_animation(dialog, initially_disabled):
    from src.ui.click_effects import ClickEffectsOverlay
    from src.ui.main_window import MainWindow

    _, manager, app = dialog
    theme = manager.get_theme()
    theme.update(name="Custom shark", _effect="shark")
    manager.set_theme(theme)
    manager.set("click_effects_enabled", True)
    manager.set("effects_disabled", initially_disabled)
    window = MainWindow(manager)
    states = []

    def inspect_preview(settings_dialog):
        overlay = settings_dialog.findChild(ClickEffectsOverlay)

        def active():
            return bool(overlay._shark_fin and overlay._shark_fin._timer.isActive())

        states.append(active())
        settings_dialog._master_effects_check.setChecked(not initially_disabled)
        states.append(active())
        settings_dialog._master_effects_check.setChecked(initially_disabled)
        states.append(active())
        return 0

    try:
        with patch.object(SettingsDialog, "exec", inspect_preview):
            window._open_settings()
        assert states == [not initially_disabled, initially_disabled, not initially_disabled]
        assert manager.get("click_effects_enabled")
        assert manager.get_theme()["_effect"] == "shark"
    finally:
        window.close()
        sip.delete(window)
        app.processEvents()
