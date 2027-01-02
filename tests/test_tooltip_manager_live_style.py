import ast
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QObject, QPoint
from PyQt6.QtGui import QFont, QHelpEvent
from PyQt6.QtWidgets import (
    QApplication, QListWidget, QListWidgetItem, QPushButton, QMenu, QToolTip,
    QWidget,
)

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


def test_all_registered_tooltip_keys_have_variants_in_every_public_mode():
    from src.ui.tooltip_manager import _MODE_TIPS

    ui_root = Path(__file__).resolve().parents[1] / "src" / "ui"
    registered_keys = set()
    for source in ui_root.glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == "register" and len(node.args) > 1:
                tip_key = node.args[1]
                if isinstance(tip_key, ast.Constant) and isinstance(tip_key.value, str):
                    registered_keys.add(tip_key.value)
            elif node.func.attr == "register_tab_bar" and len(node.args) > 1:
                keys = node.args[1]
                if isinstance(keys, (ast.List, ast.Tuple)):
                    registered_keys.update(
                        item.value for item in keys.elts
                        if isinstance(item, ast.Constant) and isinstance(item.value, str)
                    )

    assert registered_keys
    mode_keysets = [
        set(_MODE_TIPS[mode][0])
        for mode in ("Normal", "Beginner", "No Filter 🤬")
    ]
    assert mode_keysets[0] == mode_keysets[1] == mode_keysets[2]
    assert all(
        variants and all(isinstance(text, str) and text.strip() for text in variants)
        for mode in ("Normal", "Beginner", "No Filter 🤬")
        for variants in _MODE_TIPS[mode][0].values()
    )
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        variants = _MODE_TIPS[mode][0]
        assert registered_keys <= variants.keys(), (mode, registered_keys - variants.keys())
        assert all(
            variants[key] and all(text.strip() for text in variants[key])
            for key in registered_keys
        ), mode


def test_register_surfaces_incomplete_variants_without_clearing_native_or_accessible_help(app, monkeypatch):
    from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS

    settings = Mock()
    settings.get.return_value = "Normal"
    manager = TooltipManager(settings)
    widget = QPushButton()
    widget.setToolTip("Native help")
    widget.setAccessibleName("Accessible help")
    widget.setAccessibleDescription("Accessible description")
    monkeypatch.setitem(_MODE_TIPS["Beginner"][0], "add_files", [])

    with pytest.raises(KeyError, match="Beginner"):
        manager.register(widget, "add_files")

    assert widget.toolTip() == "Native help"
    assert widget.accessibleName() == "Accessible help"
    assert widget.accessibleDescription() == "Accessible description"
    widget.deleteLater()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_dynamic_menu_actions_cycle_in_selected_mode(app, mode):
    from src.ui.tooltip_manager import _MODE_TIPS

    settings = Mock()
    settings.get.return_value = mode
    manager = TooltipManager(settings)
    menu = QMenu()
    action = menu.addAction("Add files")
    other_action = menu.addAction("Clear list")
    manager.register_menu_actions(
        menu, {action: "add_files", other_action: "clear_list"}
    )
    menu.show()
    app.processEvents()
    position = menu.actionGeometry(action).center()
    event = QHelpEvent(QEvent.Type.ToolTip, position, menu.mapToGlobal(position))
    other_position = menu.actionGeometry(other_action).center()
    other_event = QHelpEvent(
        QEvent.Type.ToolTip, other_position, menu.mapToGlobal(other_position),
    )
    variants = _MODE_TIPS[mode][0]["add_files"]
    try:
        with patch.object(QToolTip, "showText") as show:
            for expected in (*variants, variants[0]):
                assert manager.eventFilter(menu, event)
                assert show.call_args.args[1] == expected
                assert manager.eventFilter(menu, event)
                assert show.call_args.args[1] == expected
                assert manager.eventFilter(menu, other_event)
            assert action.toolTip() == _MODE_TIPS["Normal"][0]["add_files"][0]
    finally:
        menu.close()
        menu.deleteLater()
        app.processEvents()


def test_dynamic_menu_rejects_noncycling_variants(app, monkeypatch):
    from src.ui.tooltip_manager import _MODE_TIPS

    menu = QMenu()
    action = menu.addAction("Add files")
    manager = TooltipManager(Mock())
    monkeypatch.setitem(_MODE_TIPS["No Filter 🤬"][0], "add_files", ["same", "same"])
    with pytest.raises(KeyError, match="No Filter"):
        manager.register_menu_actions(menu, {action: "add_files"})
    menu.deleteLater()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_registered_dynamic_tooltip_context_is_preserved_in_every_mode(app, mode):
    from src.ui.tooltip_manager import _MODE_TIPS

    settings = Mock()
    settings.get.return_value = mode
    manager = TooltipManager(settings)
    widget = QPushButton()
    manager.register(widget, "add_files")
    widget.setToolTip("Runtime detail: 4 files are ready.")
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(widget, event)
    text = show.call_args.args[1]
    assert "Runtime detail: 4 files are ready." in text
    assert _MODE_TIPS[mode][0]["add_files"][0] in text
    widget.deleteLater()


def test_every_public_tooltip_key_has_distinct_cycle_variants():
    from src.ui.tooltip_manager import _MODE_TIPS

    modes = ("Normal", "Beginner", "No Filter 🤬")
    keys = set(_MODE_TIPS[modes[0]][0])
    assert all(set(_MODE_TIPS[mode][0]) == keys for mode in modes)

    for mode in modes:
        for key, variants in _MODE_TIPS[mode][0].items():
            assert len(variants) >= 2, (mode, key)
            assert len({text.casefold().strip() for text in variants}) == len(variants), (mode, key)
    for key in keys:
        assert len({
            tuple(_MODE_TIPS[mode][0][key]) for mode in modes
        }) == len(modes), key


def test_mode_switch_hides_stale_tip_and_new_widgets_resolve_current_mode(app):
    from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS, normalize_tooltip_mode

    class MutableSettings:
        value = "Normal"

        def get(self, key, default=None):
            return self.value

    settings = MutableSettings()
    manager = TooltipManager(settings)
    existing = QPushButton()
    manager.register(existing, "add_files")
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show, \
            patch.object(QToolTip, "hideText") as hide:
        assert manager.eventFilter(existing, event)
        assert show.call_args.args[1] == _MODE_TIPS["Normal"][0]["add_files"][0]

        settings.value = "Beginner"
        assert manager.eventFilter(existing, event)
        assert show.call_args.args[1] == _MODE_TIPS["Beginner"][0]["add_files"][0]
        hide.assert_called_once_with()

        newly_created = QPushButton()
        manager.register(newly_created, "add_files")
        assert manager.eventFilter(newly_created, event)
        assert show.call_args.args[1] == _MODE_TIPS["Beginner"][0]["add_files"][0]

    settings.value = "not-a-mode"
    assert normalize_tooltip_mode(settings.value) == "Normal"
    existing.deleteLater()
    newly_created.deleteLater()


def test_off_mode_keeps_accessible_name_and_description(app):
    settings = Mock()
    settings.get.return_value = "Off"
    manager = TooltipManager(settings)
    widget = QPushButton()
    widget.setAccessibleName("Save project")
    widget.setAccessibleDescription("Saves the current project.")
    manager.register(widget, "project_save")

    assert widget.accessibleName() == "Save project"
    assert widget.accessibleDescription() == "Saves the current project."
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(widget, event)
        show.assert_not_called()
    widget.deleteLater()


def test_off_mode_preserves_registered_help_for_accessibility(app):
    from src.ui.tooltip_manager import _MODE_TIPS

    settings = Mock()
    settings.get.return_value = "Off"
    manager = TooltipManager(settings)
    widget = QPushButton()
    manager.register(widget, "project_save")

    assert widget.accessibleDescription() == _MODE_TIPS["Normal"][0]["project_save"][0]
    assert widget.accessibleName() == ""

    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        assert manager.eventFilter(widget, event)
        show.assert_not_called()
    widget.deleteLater()


def test_reregister_updates_generated_accessible_description(app):
    from src.ui.tooltip_manager import _MODE_TIPS

    manager = TooltipManager(Mock())
    widget = QPushButton()
    manager.register(widget, "project_save")
    manager.register(widget, "project_open")

    assert widget.accessibleDescription() == _MODE_TIPS["Normal"][0]["project_open"][0]
    assert widget.accessibleDescription() != _MODE_TIPS["Normal"][0]["project_save"][0]
    widget.deleteLater()


@pytest.mark.parametrize("set_before_first_registration", [True, False])
def test_reregister_preserves_explicit_accessible_description(app, set_before_first_registration):
    manager = TooltipManager(Mock())
    widget = QPushButton()
    if set_before_first_registration:
        widget.setAccessibleDescription("Custom help")
    manager.register(widget, "project_save")
    if not set_before_first_registration:
        widget.setAccessibleDescription("Custom help")
    manager.register(widget, "project_open")

    assert widget.accessibleDescription() == "Custom help"
    widget.deleteLater()


def test_invalid_reregistration_preserves_generated_description(app):
    manager = TooltipManager(Mock())
    widget = QPushButton()
    manager.register(widget, "project_save")
    description = widget.accessibleDescription()

    with pytest.raises(KeyError):
        manager.register(widget, "not_a_tooltip_key")

    assert widget.accessibleDescription() == description
    assert manager._widget_keys[id(widget)] == "project_save"
    widget.deleteLater()
