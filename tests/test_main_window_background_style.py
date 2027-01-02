from contextlib import ExitStack
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QColor, QDropEvent, QFont, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QLineEdit, QListWidget, QPushButton,
    QScrollArea, QScrollBar, QSlider, QSpinBox, QTextEdit, QWidget,
)

from src.core.settings_manager import SettingsManager
from src.ui.main_window import (
    MainWindow, _ToastNotification, _resolve_trail_appearance,
)
from src.ui.settings_dialog import SettingsDialog
from src.ui.theme_engine import HIDDEN_THEMES, PRESET_THEMES, THEME_AMBIENT_MAP
from src.version import APP_DISPLAY_NAME


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_application_typography_and_stylesheet(app):
    original_font = QFont(app.font())
    original_stylesheet = app.styleSheet()
    yield
    app.setFont(original_font)
    app.setStyleSheet(original_stylesheet)


def _effect_resolver_host(settings, click_effects=None):
    host = SimpleNamespace(_settings=settings, _click_effects=click_effects)
    for name in (
        "_apply_theme_effect", "_apply_hold_effects_to", "_apply_bg_drip",
        "_apply_bg_flock", "_apply_bg_ambient",
    ):
        setattr(host, name, MethodType(getattr(MainWindow, name), host))
    return host


def test_trail_appearance_resolver_is_available_at_module_scope():
    assert _resolve_trail_appearance({
        "use_theme_trail": False,
        "trail_color": "#f080ff",
        "trail_style": "sparkle",
    }) == ("#f080ff", "sparkle")


def test_main_window_uses_alpha_fixer_name_in_visible_tab_help(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        window = MainWindow(settings)
    try:
        window._update_tab_labels()
        assert "Alpha Fixer" in window._tabs.tabText(0)
        assert "Alpha Fixer" in window._tabs.tabBar().tabToolTip(0)
        assert window._shortcut_map["tab_1"]["desc"] == "Switch to Alpha Fixer tab"
        assert window._make_toolbar_panda_icon().toolTip() == APP_DISPLAY_NAME
        with patch("os.path.isfile", return_value=False):
            assert window._make_toolbar_panda_icon().toolTip() == APP_DISPLAY_NAME
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_main_window_help_and_shortcut_menus_use_mode_aware_registry(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        window = MainWindow(settings)
    observed = []

    def inspect(menu, *_args):
        observed.append({
            action.text().replace("&", ""):
                window._tooltip_mgr._menu_action_keys[id(menu)][1][id(action)][1]
            for action in menu.actions()
            if not action.isSeparator()
        })
        return None

    try:
        with patch("src.ui.main_window.QMenu.exec", inspect):
            window._show_help_menu()
            event = Mock()
            event.globalPos.return_value = QPoint()
            window.contextMenuEvent(event)

        assert observed[0] == {
            "📚  Tutorial  (how to use this app)": "main_menu_tutorial",
            "⌨  Keyboard Shortcuts  (F1)": "main_menu_shortcuts",
            "ℹ  About": "main_menu_about",
            "❤  Support on Patreon…": "patreon_btn",
            "📤  Export Preferences Backup…": "main_menu_export_backup",
            "📥  Import Preferences Backup…": "main_menu_import_backup",
        }
        assert observed[1] == {
            "🎞  Open GIF Builder": "main_menu_open_gif_builder",
            "🎬  Open Video Builder": "main_menu_open_video_builder",
            "⚙  Settings": "settings_btn",
        }
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


@pytest.mark.parametrize("choice", ["Alpha Fixer", "Converter", "Alpha Painter", "Atlas"])
def test_drop_target_dialog_routes_with_rebranded_alpha_choice(
        app, choice):
    active_tab = object()
    alpha_tab = Mock()
    converter_tab = Mock()
    selective_tab = Mock()
    selective_tab.open_image_path.return_value = True
    atlas_tab = Mock()
    atlas_tab.open_dropped_image.return_value = True
    tabs = Mock()
    tabs.currentWidget.return_value = active_tab
    tabs.tabText.return_value = "History"
    window = SimpleNamespace(
        _tabs=tabs, _alpha_tab=alpha_tab, _converter_tab=converter_tab,
        _selective_alpha_tab=selective_tab,
        _texture_atlas_tab=atlas_tab,
    )
    source = "/example/dropped.png"
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    event = QDropEvent(
        QPointF(0, 0), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    with patch("PyQt6.QtWidgets.QInputDialog.getItem",
               return_value=(choice, True)) as choose:
        MainWindow.dropEvent(window, event)

    assert event.isAccepted()
    assert choose.call_args.args[3] == ["Alpha Fixer", "Converter", "Alpha Painter", "Atlas"]
    if choice == "Alpha Fixer":
        alpha_tab._add_to_list.assert_called_once_with([str(source)])
        tabs.setCurrentWidget.assert_called_once_with(alpha_tab)
        converter_tab._add_to_list.assert_not_called()
    elif choice == "Converter":
        converter_tab._add_to_list.assert_called_once_with([str(source)])
        tabs.setCurrentWidget.assert_called_once_with(converter_tab)
        alpha_tab._add_to_list.assert_not_called()
    elif choice == "Alpha Painter":
        selective_tab.open_image_path.assert_called_once_with(source)
        tabs.setCurrentWidget.assert_called_once_with(selective_tab)
        alpha_tab._add_to_list.assert_not_called()
        converter_tab._add_to_list.assert_not_called()
    else:
        atlas_tab.open_dropped_image.assert_called_once_with(source)
        tabs.setCurrentWidget.assert_called_once_with(atlas_tab)
        alpha_tab._add_to_list.assert_not_called()
        converter_tab._add_to_list.assert_not_called()


@pytest.mark.parametrize("urls,opened", [
    ([QUrl.fromLocalFile("/one/image.png")], True),
    ([QUrl.fromLocalFile("/one/image.png")], False),
    ([QUrl.fromLocalFile("/one/image.png"),
      QUrl.fromLocalFile("/two/image.png")], False),
    ([QUrl.fromLocalFile("/one/image.png"),
      QUrl("https://example.com/image.png")], False),
])
@pytest.mark.parametrize("direct", [True, False])
def test_drop_on_atlas_uses_native_loader_without_switching_on_cancel(
    app, urls, opened, direct,
):
    atlas = Mock()
    atlas.open_dropped_image.return_value = opened
    tabs = Mock()
    tabs.currentWidget.return_value = atlas if direct else object()
    window = SimpleNamespace(
        _tabs=tabs, _alpha_tab=Mock(), _converter_tab=Mock(),
        _selective_alpha_tab=Mock(), _texture_atlas_tab=atlas,
    )
    mime = QMimeData()
    mime.setUrls(urls)
    event = QDropEvent(
        QPointF(0, 0), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    with patch("PyQt6.QtWidgets.QInputDialog.getItem",
               return_value=("Atlas", True)) as choose, \
            patch("src.ui.main_window.QMessageBox.information") as information:
        MainWindow.dropEvent(window, event)
    assert event.isAccepted()
    if direct:
        choose.assert_not_called()
    else:
        choose.assert_called_once()
    if len(urls) == 1:
        atlas.open_dropped_image.assert_called_once_with(urls[0].toLocalFile())
        information.assert_not_called()
    else:
        atlas.open_dropped_image.assert_not_called()
        information.assert_called_once()
    if opened:
        tabs.setCurrentWidget.assert_called_once_with(atlas)
    else:
        tabs.setCurrentWidget.assert_not_called()


@pytest.mark.parametrize("paths,opened", [
    (["/one/image.png"], True),
    (["/one/image.png"], False),
    (["/one/image.png", "/two/image.png"], False),
])
def test_drop_on_painter_uses_native_loader_and_rejects_multiple(
        app, paths, opened):
    painter = Mock()
    painter.open_image_path.return_value = opened
    tabs = Mock()
    tabs.currentWidget.return_value = painter
    window = SimpleNamespace(
        _tabs=tabs, _alpha_tab=Mock(), _converter_tab=Mock(),
        _selective_alpha_tab=painter,
    )
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
    event = QDropEvent(
        QPointF(0, 0), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    with patch("PyQt6.QtWidgets.QInputDialog.getItem") as choose, \
            patch("src.ui.main_window.QMessageBox.information") as information:
        MainWindow.dropEvent(window, event)

    assert event.isAccepted()
    choose.assert_not_called()
    if len(paths) == 1:
        painter.open_image_path.assert_called_once_with(paths[0])
        information.assert_not_called()
    else:
        painter.open_image_path.assert_not_called()
        information.assert_called_once()
    if opened:
        tabs.setCurrentWidget.assert_called_once_with(painter)
    else:
        tabs.setCurrentWidget.assert_not_called()


def test_drop_on_painter_rejects_mixed_local_and_remote_urls(app):
    painter = Mock()
    tabs = Mock()
    tabs.currentWidget.return_value = painter
    window = SimpleNamespace(
        _tabs=tabs, _alpha_tab=Mock(), _converter_tab=Mock(),
        _selective_alpha_tab=painter,
    )
    mime = QMimeData()
    mime.setUrls([
        QUrl.fromLocalFile("/one/image.png"), QUrl("https://example.com/image.png"),
    ])
    event = QDropEvent(
        QPointF(0, 0), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    with patch("src.ui.main_window.QMessageBox.information") as information:
        MainWindow.dropEvent(window, event)
    painter.open_image_path.assert_not_called()
    information.assert_called_once()


@pytest.mark.parametrize("auto_fill", [False, True])
@pytest.mark.parametrize("no_system_background", [False, True])
def test_background_transparency_only_refreshes_changed_properties(
        app, auto_fill, no_system_background):
    widget = QWidget()
    widget.setAutoFillBackground(auto_fill)
    widget.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, no_system_background)
    sibling = QWidget()
    sibling.setAutoFillBackground(not auto_fill)
    host = SimpleNamespace(_background_transparency_targets=lambda: [widget, sibling])
    style = Mock()
    try:
        with patch.object(widget, "style", return_value=style), \
                patch.object(sibling, "style", return_value=style), \
                patch.object(widget, "setProperty", wraps=widget.setProperty) as set_property, \
                patch.object(widget, "setAutoFillBackground",
                             wraps=widget.setAutoFillBackground) as set_fill, \
                patch.object(app, "styleSheet", return_value="QWidget { color: red; }"), \
                patch.object(app, "setStyleSheet") as refresh:
            MainWindow._set_background_host_transparency(host, False)
            assert widget.property("customBgTransparent") is None
            set_property.assert_not_called()
            set_fill.assert_not_called()
            style.unpolish.assert_not_called()
            style.polish.assert_not_called()
            refresh.assert_not_called()

            for enabled in (True, True, False, False, True, False):
                MainWindow._set_background_host_transparency(host, enabled)
                assert widget.property("customBgTransparent") is enabled
                assert widget.autoFillBackground() is (False if enabled else auto_fill)
                assert widget.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground) is (
                    True if enabled else no_system_background
                )
                assert sibling.property("customBgTransparent") is enabled
                assert sibling.autoFillBackground() is (False if enabled else not auto_fill)
            assert set_property.call_count == set_fill.call_count == 4
            style.unpolish.assert_not_called()
            style.polish.assert_not_called()
            assert refresh.call_count == 4
    finally:
        sip.delete(widget)
        sip.delete(sibling)


def test_background_targets_exclude_controls_and_their_private_children(app):
    root = QWidget()
    controls = [
        QPushButton(root), QComboBox(root), QSpinBox(root), QScrollBar(root),
        QSlider(root), QLineEdit(root), QTextEdit(root), QListWidget(root),
    ]
    controls[1].setEditable(True)
    scroll = QScrollArea(root)
    content = QWidget()
    scroll.setWidget(content)
    host = SimpleNamespace(_bg_host_widgets=[root, scroll], _bg_tabs=None)
    try:
        targets = MainWindow._background_transparency_targets(host)
        assert all(widget in targets for widget in (root, scroll, content, scroll.viewport()))
        assert len({id(widget) for widget in targets}) == len(targets)
        for control in controls + [scroll.horizontalScrollBar(), scroll.verticalScrollBar()]:
            assert control not in targets
            assert all(child not in targets for child in control.findChildren(QWidget))
    finally:
        sip.delete(root)


@pytest.mark.parametrize("background_kind", ["disabled", "png", "gif"])
def test_repeated_native_main_window_theme_and_background_lifecycle(app, tmp_path, background_kind):
    background = tmp_path / f"background.{background_kind}"
    if background_kind != "disabled":
        with Image.new("RGB", (16, 16), "red") as image:
            image.save(background)
    original_stylesheet = app.styleSheet()
    try:
        for iteration in range(3):
            with patch("src.core.settings_manager._settings_ini_path",
                       return_value=str(tmp_path / f"settings-{iteration}.ini")):
                settings = SettingsManager()
                settings.set("custom_bg_enabled", background_kind != "disabled")
                settings.set("custom_bg_path", str(background))
                window = MainWindow(settings)
            try:
                window.show()
                app.processEvents()
                for theme, use_theme, enabled, path_exists in [
                    ("Panda Dark", False, True, True),
                    ("Panda Light", False, True, True),
                    ("Panda Light", True, True, True),
                    ("Panda Dark", False, False, True),
                    ("Panda Dark", False, True, False),
                    ("Panda Dark", False, True, True),
                ]:
                    settings.set("theme", theme)
                    settings.set("use_theme_bg", use_theme)
                    settings.set("custom_bg_enabled", enabled and background_kind != "disabled")
                    settings.set("custom_bg_path", str(background if path_exists else tmp_path / "missing.png"))
                    window._settings_apply_timer.stop()
                    window._apply_theme()
                    window._apply_theme()
                    app.processEvents()
                    transparent = background_kind != "disabled" and not use_theme and enabled and path_exists
                    assert bool(window.centralWidget().property("customBgTransparent")) == transparent
                    assert window._bg_overlay.isVisible() == transparent
                    assert not window._btn_settings.property("customBgTransparent")
                    assert window._btn_settings.palette().color(QPalette.ColorRole.Button).alpha() == 255
                    if transparent:
                        assert window.centralWidget().palette().color(QPalette.ColorRole.Window).alpha() == 0
                    else:
                        assert window.centralWidget().palette().color(QPalette.ColorRole.Window).alpha() == 255
                    assert not window.grab().isNull()
            finally:
                window.close()
                sip.delete(window)
                settings.sync()
                sip.delete(settings._qs)
                app.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    finally:
        app.setStyleSheet(original_stylesheet)


def test_custom_background_scales_with_window_and_shows_through_surface(app, tmp_path):
    background = tmp_path / "visible-background.png"
    with Image.new("RGB", (8, 8), (230, 20, 35)) as image:
        image.save(background)
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings-visible.ini")):
        settings = SettingsManager()
        settings.set("custom_bg_enabled", True)
        settings.set("use_theme_bg", False)
        settings.set("custom_bg_path", str(background))
        window = MainWindow(settings)
    try:
        window.resize(980, 740)
        window.show()
        app.processEvents()
        window._apply_custom_background()
        app.processEvents()

        assert window._bg_overlay.isVisible()
        assert not window._bg_overlay.hasScaledContents()
        assert window._bg_overlay.geometry() == window.rect()
        assert window.centralWidget().property("customBgTransparent") is True
        assert window.centralWidget().testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        assert window.grab().toImage().pixelColor(500, 400) == QColor(230, 20, 35)

        with patch.object(window, "_pixmap_from_custom_background_image",
                          side_effect=AssertionError("unchanged background was reloaded")), \
                patch.object(window, "_restack_background_overlay") as restack:
            window._apply_custom_background()
            restack.assert_not_called()

        window.resize(1120, 820)
        app.processEvents()
        assert window._bg_overlay.geometry() == window.rect()
        assert window.grab().toImage().pixelColor(560, 410) == QColor(230, 20, 35)
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_background_updates_live_from_settings_dialog(app, tmp_path):
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    Image.new("RGB", (8, 8), (230, 20, 35)).save(first)
    Image.new("RGB", (8, 8), (20, 30, 230)).save(second)
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings-live.ini")):
        settings = SettingsManager()
        window = MainWindow(settings)
    try:
        window.resize(980, 740)
        window.show()
        completed = []

        def drive_dialog(dialog):
            dialog.show()
            app.processEvents()
            dialog._use_theme_bg_check.setChecked(False)
            dialog._custom_bg_path_edit.setText(str(first))
            dialog._custom_bg_check.setChecked(True)
            QTest.qWait(250)
            assert window._bg_applied_path == str(first)
            assert window._bg_overlay.isVisible()
            assert window.centralWidget().property("customBgTransparent") is True
            assert window.grab().toImage().pixelColor(500, 400) == QColor(230, 20, 35)

            dialog._custom_bg_path_edit.setText(str(second))
            QTest.qWait(250)
            assert window._bg_applied_path == str(second)
            assert window.grab().toImage().pixelColor(500, 400) == QColor(20, 30, 230)

            dialog._custom_bg_check.setChecked(False)
            QTest.qWait(250)
            assert window._bg_overlay.isHidden()
            assert window.centralWidget().property("customBgTransparent") is False
            dialog._custom_bg_check.setChecked(True)
            QTest.qWait(250)
            assert window._bg_applied_path == str(second)
            assert window.grab().toImage().pixelColor(500, 400) == QColor(20, 30, 230)

            dialog._use_theme_bg_check.setChecked(True)
            QTest.qWait(250)
            assert window._bg_overlay.isHidden()
            assert window.centralWidget().property("customBgTransparent") is False
            dialog._use_theme_bg_check.setChecked(False)
            QTest.qWait(250)
            assert window._bg_applied_path == str(second)
            completed.append(True)
            dialog.close()
            return 0

        with patch.object(SettingsDialog, "exec", drive_dialog):
            window._open_settings()
        assert completed
        assert window._bg_overlay.isVisible()
        assert window.grab().toImage().pixelColor(500, 400) == QColor(20, 30, 230)
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


@pytest.mark.parametrize("drip_type", ["blood", "water"])
def test_pause_stops_background_drips_and_hold_input(app, drip_type):
    from src.ui.click_effects import ClickEffectsOverlay

    host = QWidget()
    overlay = ClickEffectsOverlay(host)
    try:
        overlay.set_bg_drip(drip_type, True)
        overlay.set_hold_effects(True, "blood")
        emitter = overlay._gore_drip if drip_type == "blood" else overlay._water_drip
        assert emitter._timer.isActive()
        overlay.pause_for_minimize()
        assert not emitter._timer.isActive()
        assert not overlay._timer.isActive()
        assert not overlay._event_filter_installed
        assert not overlay._hold_effects_enabled
        assert overlay.isHidden()
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    finally:
        sip.delete(host)


@pytest.mark.parametrize("master_off", [False, True])
def test_settings_theme_switch_keeps_main_effects_paused_and_restores_preferences(
    app, tmp_path, master_off,
):
    from src.ui.click_effects import ClickEffectsOverlay
    from src.ui.mouse_trail import MouseTrailOverlay

    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings-theme-paused.ini")):
        settings = SettingsManager()
        preferences = {
            "click_effects_enabled": True, "use_theme_effect": True,
            "hold_effects_enabled": True, "hold_effects_key": "blood",
            "use_theme_hold_effects": False, "trail_enabled": True,
            "trail_color": "#abcdef", "trail_style": "ribbon",
            "use_theme_trail": False, "bg_drip_enabled": True,
            "use_theme_drip": False, "bg_drip_type": "water",
            "bg_flock_enabled": True, "use_theme_flock": False,
            "bg_flock_style": "birds", "bg_ambient_enabled": True,
            "use_theme_ambient": False, "bg_ambient_type": "snow",
            "effects_disabled": master_off,
        }
        for key, value in preferences.items():
            settings.set(key, value)
        window = MainWindow(settings)
    try:
        def drive_dialog(dialog):
            dialog.show()
            app.processEvents()
            main = window._click_effects
            dialog_overlay = next(
                child for child in dialog.children()
                if isinstance(child, ClickEffectsOverlay)
            )
            dialog_trail = next(
                child for child in dialog.children()
                if isinstance(child, MouseTrailOverlay)
            )
            for name in ("Mermaid", "Panda Dark"):
                index = dialog._theme_preset_combo.findData(("preset", name))
                assert index >= 0
                dialog._theme_preset_combo.setCurrentIndex(index)
                QTest.qWait(160)
                assert settings.get_theme()["name"] == name
                assert name in window._theme_label.text()
                assert not main._timer.isActive()
                assert not main._event_filter_installed
                assert not window._trail_overlay._enabled
                for emitter in (
                    main._water_drip, main._fish_flock, main._snow_drift,
                    main._banner_flock,
                ):
                    if emitter is not None:
                        assert not emitter._timer.isActive()
                assert dialog_overlay._enabled is not master_off
                assert dialog_trail._enabled is not master_off
                assert dialog_overlay.testAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents
                )
            dialog.close()
            return 0

        with patch.object(SettingsDialog, "exec", drive_dialog):
            window._open_settings()
        assert {key: settings.get(key) for key in preferences} == preferences
        assert window._click_effects._enabled is not master_off
        assert window._trail_overlay._enabled is not master_off
        assert window._click_effects._hold_effects_enabled is not master_off
        if not master_off:
            assert window._click_effects._water_drip._timer.isActive()
            assert window._click_effects._snow_drift._timer.isActive()
            assert window._click_effects._bg_flock_enabled
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_settings_apply_only_reapplies_changed_groups(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings-apply-groups.ini")):
        settings = SettingsManager()
        window = MainWindow(settings)
    try:
        assert window._settings_apply_timer.interval() == 120
        method_names = (
            "_apply_theme", "_apply_cursor", "_apply_font_size",
            "_apply_font_size_stylesheet", "_apply_theme_effect", "_apply_trail",
            "_apply_button_anim", "_apply_bg_drip", "_apply_bg_flock",
            "_apply_bg_ambient", "_apply_hold_effects", "_apply_shortcut_settings",
        )
        with ExitStack() as stack:
            calls = {
                name: stack.enter_context(patch.object(window, name))
                for name in method_names
            }

            settings.set("history_max_entries", 100)
            window._apply_settings_now()
            assert all(not call.called for call in calls.values())

            settings.set("trail_enabled", True)
            window._apply_settings_now()
            calls["_apply_trail"].assert_called_once()
            assert not calls["_apply_theme"].called
            assert not calls["_apply_cursor"].called

            theme_data = settings.get_theme()
            theme_data["name"] = "Changed Test Theme"
            theme_data["background"] = "#123456"
            settings.set_theme(theme_data)
            settings.set("use_theme_hold_effects", True)
            window._apply_settings_now()
            calls["_apply_theme"].assert_called_once()
            calls["_apply_hold_effects"].assert_called_once()

            settings.set("font_size", 24)
            window._apply_settings_now()
            calls["_apply_font_size_stylesheet"].assert_called_once()
            assert not calls["_apply_font_size"].called

            settings.set("ui_scale", "Large")
            window._apply_settings_now()
            calls["_apply_font_size_stylesheet"].assert_called()
            calls["_apply_font_size"].assert_called_once()
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_animated_image_background_uses_multi_frame_pil_fallback(app, tmp_path):
    background = tmp_path / "background.tiff"
    with Image.new("RGBA", (16, 16), (255, 0, 0, 255)) as first, \
            Image.new("RGBA", (16, 16), (0, 0, 255, 255)) as second:
        first.save(background, save_all=True, append_images=[second], compression="tiff_deflate")
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        settings.set("custom_bg_enabled", True)
        settings.set("use_theme_bg", False)
        settings.set("custom_bg_path", str(background))
        window = MainWindow(settings)
    try:
        window.show()
        app.processEvents()
        window._apply_custom_background()
        assert window._bg_overlay.isVisible()
        assert window._bg_movie is None
        assert len(window._bg_animated_frames) == 2
        assert window._bg_animated_timer is not None and window._bg_animated_timer.isActive()
        assert window._bg_animated_path == str(background)
        window._bg_animated_timer.stop()
        window._bg_animated_index = 0
        assert window._bg_animated_index == 0
        assert window._advance_animated_background_frame()
        assert window._bg_animated_index == 1
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_svg_custom_background_loads_as_static_image(app, tmp_path):
    background = tmp_path / "background.svg"
    background.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
        '<rect width="16" height="16" fill="rgb(0,128,255)"/>'
        '</svg>',
        encoding="utf-8",
    )
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings-svg.ini")):
        settings = SettingsManager()
        settings.set("custom_bg_enabled", True)
        settings.set("use_theme_bg", False)
        settings.set("custom_bg_path", str(background))
        window = MainWindow(settings)
    try:
        window.show()
        app.processEvents()
        window._apply_custom_background()
        assert window._bg_overlay.isVisible()
        assert window._bg_movie is None
        assert not window._bg_animated_frames
        assert window._bg_video_reader is None
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


@pytest.mark.parametrize(
    "enabled,use_theme,style,expected",
    [
        (False, True, "bats", (False,)),
        (True, True, "bats", (False,)),
        (True, False, "bats", (True, "🦇", "#e94560")),
    ],
)
def test_panda_dark_theme_flock_precedence(enabled, use_theme, style, expected):
    from src.ui.theme_engine import PRESET_THEMES

    settings = Mock()
    values = {
        "bg_flock_enabled": enabled,
        "use_theme_flock": use_theme,
        "bg_flock_style": style,
    }
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = PRESET_THEMES["Panda Dark"]
    effects = Mock()
    window = SimpleNamespace(_settings=settings, _click_effects=effects)

    MainWindow._apply_bg_flock(window)

    effects.set_bg_flock.assert_called_once_with(*expected)


_THEME_FLOCK_EMOJI = {
    "bats": "🦇", "fairies": "🧚", "fish": "🐟", "butterflies": "🦋",
    "birds": "🐦", "stars": "⭐", "petals": "🌸", "sharks": "🦈",
}


@pytest.mark.parametrize(
    "theme",
    {**PRESET_THEMES, **HIDDEN_THEMES}.values(),
    ids=lambda theme: theme["name"],
)
def test_theme_flock_resolution_is_explicit_for_every_builtin_theme(theme):
    values = {
        "effects_disabled": False,
        "bg_flock_enabled": True,
        "use_theme_flock": True,
        "bg_flock_style": "bats",
    }
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = theme
    effects = Mock()
    window = SimpleNamespace(_settings=settings, _click_effects=effects)

    MainWindow._apply_bg_flock(window)

    flock = theme.get("_flock")
    if flock:
        effects.set_bg_flock.assert_called_once_with(
            True,
            _THEME_FLOCK_EMOJI.get(flock, theme.get("_icon", "🐼")),
            theme.get("_trail_color", "#e94560"),
        )
    else:
        effects.set_bg_flock.assert_called_once_with(False)
    assert values["bg_flock_style"] == "bats"


def test_panda_dark_theme_ambient_and_flock_are_separate_owned_effects(app):
    from src.ui.click_effects import ClickEffectsOverlay

    values = {
        "effects_disabled": False,
        "click_effects_enabled": False,
        "custom_emoji": "✨",
        "bg_flock_enabled": True,
        "use_theme_flock": True,
        "bg_flock_style": "bats",
        "bg_ambient_enabled": True,
        "use_theme_ambient": True,
        "bg_ambient_type": "snow",
    }
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = PRESET_THEMES["Panda Dark"]
    host = QWidget()
    host.resize(480, 320)
    overlay = ClickEffectsOverlay(host)
    resolver_host = _effect_resolver_host(settings, overlay)
    try:
        MainWindow._apply_visual_effects_to_overlay(resolver_host, overlay)
        assert not overlay._enabled
        assert not overlay._bg_flock_enabled
        assert overlay._bg_ambient_enabled
        assert overlay._bg_ambient_type == "bamboo"
        assert overlay._bamboo_leaf is not None
        assert overlay._bamboo_leaf._timer.isActive()
        assert values["bg_flock_style"] == "bats"
    finally:
        overlay.pause_for_minimize()
        host.close()
        sip.delete(host)


def test_theme_switch_stops_effects_missing_from_new_theme(app):
    from src.ui.click_effects import ClickEffectsOverlay

    values = {
        "effects_disabled": False,
        "click_effects_enabled": False,
        "custom_emoji": "✨",
        "bg_flock_enabled": True,
        "use_theme_flock": True,
        "bg_flock_style": "bats",
        "bg_drip_enabled": True,
        "use_theme_drip": True,
        "bg_drip_type": "blood",
        "bg_ambient_enabled": True,
        "use_theme_ambient": True,
        "bg_ambient_type": "snow",
    }
    theme_state = {"theme": PRESET_THEMES["Mermaid"]}
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.side_effect = lambda: theme_state["theme"]
    host = QWidget()
    host.resize(480, 320)
    overlay = ClickEffectsOverlay(host)
    resolver_host = _effect_resolver_host(settings, overlay)
    try:
        MainWindow._apply_visual_effects_to_overlay(resolver_host, overlay)
        assert overlay._bg_flock_enabled
        assert overlay._bg_drip_enabled
        assert overlay._bg_ambient_type == "bubbles"
        assert overlay._bubble_rise._timer.isActive()

        theme_state["theme"] = PRESET_THEMES["Panda Dark"]
        MainWindow._apply_visual_effects_to_overlay(resolver_host, overlay)

        assert not overlay._bg_flock_enabled
        assert not overlay._bg_drip_enabled
        assert overlay._bg_ambient_type == "bamboo"
        assert not overlay._bubble_rise._timer.isActive()
        assert overlay._bamboo_leaf._timer.isActive()
    finally:
        overlay.pause_for_minimize()
        host.close()
        sip.delete(host)


def test_master_effects_off_wins_without_changing_saved_component_styles():
    values = {
        "effects_disabled": True,
        "click_effects_enabled": True,
        "custom_emoji": "🌟",
        "hold_effects_enabled": True,
        "hold_effects_key": "fire",
        "use_theme_hold_effects": False,
        "bg_drip_enabled": True,
        "use_theme_drip": False,
        "bg_drip_type": "water",
        "bg_flock_enabled": True,
        "use_theme_flock": False,
        "bg_flock_style": "sharks",
        "bg_ambient_enabled": True,
        "use_theme_ambient": False,
        "bg_ambient_type": "snow",
    }
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = PRESET_THEMES["Panda Dark"]
    effects = Mock()
    window = _effect_resolver_host(settings, effects)

    MainWindow._apply_visual_effects_to_overlay(window, effects)

    effects.set_enabled.assert_called_once_with(False)
    effects.set_effect.assert_called_once_with("default")
    effects.set_hold_effects.assert_called_once_with(False)
    effects.set_bg_drip.assert_called_once_with("blood", False)
    effects.set_bg_flock.assert_called_once_with(False)
    effects.set_bg_ambient.assert_called_once_with("none", False)
    assert values["bg_drip_type"] == "water"
    assert values["bg_flock_style"] == "sharks"
    assert values["bg_ambient_type"] == "snow"


def test_main_and_settings_overlays_share_effect_resolution():
    values = {
        "effects_disabled": False,
        "click_effects_enabled": True,
        "custom_emoji": "🌟 ✨",
        "hold_effects_enabled": True,
        "hold_effects_key": "bubble",
        "use_theme_hold_effects": False,
        "bg_drip_enabled": True,
        "use_theme_drip": False,
        "bg_drip_type": "water",
        "bg_flock_enabled": True,
        "use_theme_flock": False,
        "bg_flock_style": "sharks",
        "trail_color": "#aa00ff",
        "bg_ambient_enabled": True,
        "use_theme_ambient": False,
        "bg_ambient_type": "snow",
    }
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = PRESET_THEMES["Panda Dark"]
    window = _effect_resolver_host(settings)
    main_overlay, settings_overlay = Mock(), Mock()

    MainWindow._apply_visual_effects_to_overlay(window, main_overlay)
    MainWindow._apply_visual_effects_to_overlay(window, settings_overlay)

    assert main_overlay.method_calls == settings_overlay.method_calls
    assert main_overlay.set_bg_flock.call_args.args == (True, "🦈", "#e94560")


@pytest.mark.parametrize(
    "theme",
    {**PRESET_THEMES, **HIDDEN_THEMES}.values(),
    ids=lambda theme: theme["name"],
)
def test_theme_drip_and_ambient_resolvers_use_only_declared_theme_values(theme):
    from src.ui.main_window import MainWindow

    values = {
        "effects_disabled": False,
        "bg_drip_enabled": True,
        "use_theme_drip": True,
        "bg_drip_type": "blood",
        "bg_ambient_enabled": True,
        "use_theme_ambient": True,
        "bg_ambient_type": "snow",
    }
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: values.get(key, default)
    settings.get_theme.return_value = theme
    effects = Mock()
    window = SimpleNamespace(_settings=settings, _click_effects=effects)

    MainWindow._apply_bg_drip(window)
    MainWindow._apply_bg_ambient(window)

    effect = theme.get("_effect", "default")
    drip = ("blood" if effect in ("gore", "shark") else
            "water" if effect in ("ocean", "ripple", "mermaid") else None)
    if drip:
        effects.set_bg_drip.assert_called_once_with(drip, True)
    else:
        effects.set_bg_drip.assert_called_once_with("blood", False)
    ambient = THEME_AMBIENT_MAP.get(theme["name"])
    effects.set_bg_ambient.assert_called_once_with(
        ambient or "none", bool(ambient),
    )


@pytest.mark.parametrize(
    ("disabled_key", "disabled_value"),
    [("notif_overlay_enabled", False), ("effects_disabled", True)],
)
def test_disabling_notifications_dismisses_live_toasts_immediately(
        app, tmp_path, disabled_key, disabled_value):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
        settings.set("notif_overlay_enabled", True)
        settings.set("effects_disabled", False)
        window = MainWindow(settings)
    try:
        window.show()
        window._show_notification("Test notification", timeout_ms=60_000)
        app.processEvents()
        assert len(window._active_toasts) == 1
        toast = next(iter(window._active_toasts))

        window._last_settings_apply_state = window._settings_apply_state()
        settings.set(disabled_key, disabled_value)
        window._apply_settings_now()
        app.processEvents()

        assert toast.isHidden()
        assert not window._active_toasts
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)


def test_notification_toast_tracks_parent_resize_and_stays_on_screen(app):
    parent = QWidget()
    parent.setGeometry(40, 50, 360, 240)
    parent.show()
    toast = _ToastNotification.show_in(parent, "Position test")
    try:
        parent.setGeometry(120, 130, 500, 320)
        app.processEvents()
        available = parent.screen().availableGeometry()
        top_left = toast.pos()
        assert available.left() <= top_left.x()
        assert available.top() <= top_left.y()
        assert top_left.x() + toast.width() - 1 <= available.right()
        assert top_left.y() + toast.height() - 1 <= available.bottom()
        origin = parent.mapToGlobal(parent.rect().topLeft())
        expected_x = min(
            origin.x() + parent.width() - 14 - toast.width(),
            available.right() - toast.width(),
        )
        assert top_left.x() == max(available.left() + 14, expected_x)
    finally:
        toast.close()
        toast.deleteLater()
        parent.close()
        sip.delete(parent)
        app.processEvents()


def test_effects_off_stops_theme_animation_and_restores_saved_effect(app):
    from src.ui.click_effects import ClickEffectsOverlay

    host = QWidget()
    settings_values = {
        "effects_disabled": False,
        "use_theme_effect": False,
        "click_effects_enabled": True,
    }
    theme = {"name": "Custom shark theme", "_effect": "shark"}
    settings = SimpleNamespace(
        get=lambda key, default=None: settings_values.get(key, default),
        get_theme=lambda: theme,
    )
    host._settings = settings
    overlay = ClickEffectsOverlay(host)
    host._click_effects = overlay
    try:
        overlay.set_enabled(True)
        MainWindow._apply_theme_effect(host)
        shark_fin = overlay._shark_fin
        assert shark_fin is not None and shark_fin._timer.isActive()

        settings_values["effects_disabled"] = True
        MainWindow._apply_theme_effect(host)

        assert not overlay._enabled
        assert not shark_fin._timer.isActive()
        assert theme["_effect"] == "shark"

        settings_values["effects_disabled"] = False
        MainWindow._apply_theme_effect(host)
        overlay.set_enabled(True)
        assert shark_fin._timer.isActive()
        assert theme["_effect"] == "shark"
    finally:
        overlay.close()
        sip.delete(host)


def test_disabling_background_flock_stops_and_clears_only_its_particles(app):
    from src.ui.click_effects import ClickEffectsOverlay, _Particle

    host = QWidget()
    host.resize(400, 200)
    overlay = ClickEffectsOverlay(host)
    unrelated = _Particle(20, 20, 0, 0, 2, "spark", 10, QColor("#fff"), "✨")
    try:
        overlay.set_bg_flock(True, "🦇", "#7b2dff")
        flock = overlay._banner_flock
        assert flock is not None
        assert not overlay._banner_flock_active
        flock._launch()
        overlay._particles.append(unrelated)
        assert any(particle.source == "banner_flock" for particle in overlay._particles)

        overlay.set_bg_flock(False)

        assert not overlay._bg_flock_enabled
        assert not overlay._banner_flock_active
        assert not flock._timer.isActive()
        assert overlay._particles == [unrelated]
        assert overlay._timer.isActive()
    finally:
        overlay.close()
        sip.delete(host)


def test_background_flock_disable_preserves_independent_banner_animation(app):
    from src.ui.click_effects import ClickEffectsOverlay

    host = QWidget()
    host.resize(400, 200)
    overlay = ClickEffectsOverlay(host)
    try:
        overlay.set_banner_flock(True, "🐼", "#e94560")
        overlay.set_bg_flock(True, "🦇", "#7b2dff")
        flock = overlay._banner_flock
        assert flock is not None
        flock._launch()
        particles = list(overlay._particles)

        overlay.set_bg_flock(False)

        assert overlay._banner_flock_active
        assert flock._timer.isActive()
        assert overlay._particles == particles

        overlay.set_banner_flock(False)

        assert not flock._timer.isActive()
        assert not overlay._particles
    finally:
        overlay.close()
        sip.delete(host)


def test_background_drip_disable_clears_only_drip_particles(app):
    from src.ui.click_effects import ClickEffectsOverlay, _Particle

    host = QWidget()
    host.resize(400, 200)
    overlay = ClickEffectsOverlay(host)
    drip_particle = _Particle(20, 20, 0, 1, 2, "blood_drip", 5, QColor("#900"), source="bg_drip")
    unrelated = _Particle(30, 30, 0, 1, 2, "spark", 5, QColor("#fff"), "✨")
    try:
        overlay.set_bg_drip("blood", True)
        overlay._particles.extend((drip_particle, unrelated))
        overlay.set_bg_drip("blood", False)

        assert overlay._particles == [unrelated]
        assert not overlay._bg_drip_enabled
        assert not overlay._gore_drip._timer.isActive()
        assert overlay._timer.isActive()
    finally:
        overlay.close()
        sip.delete(host)


def test_background_drip_disable_stops_overlay_after_clearing_owned_particles(app):
    from src.ui.click_effects import ClickEffectsOverlay, _Particle

    host = QWidget()
    host.resize(400, 200)
    overlay = ClickEffectsOverlay(host)
    try:
        overlay.set_bg_drip("water", True)
        overlay._particles.append(
            _Particle(20, 20, 0, 1, 2, "water_drip", 5, QColor("#09c"), source="bg_drip")
        )
        overlay.set_bg_drip("water", False)

        assert not overlay._particles
        assert not overlay._timer.isActive()
        assert overlay.isHidden()
    finally:
        overlay.close()
        sip.delete(host)


def test_switching_background_drip_type_clears_old_drip_particles(app):
    from src.ui.click_effects import ClickEffectsOverlay, _Particle

    host = QWidget()
    host.resize(400, 200)
    overlay = ClickEffectsOverlay(host)
    old_drip = _Particle(20, 20, 0, 1, 2, "blood_drip", 5, QColor("#900"), source="bg_drip")
    unrelated = _Particle(30, 30, 0, 1, 2, "spark", 5, QColor("#fff"), "✨")
    try:
        overlay.set_bg_drip("blood", True)
        overlay._particles.extend((old_drip, unrelated))
        overlay.set_bg_drip("water", True)

        assert overlay._particles == [unrelated]
        assert overlay._bg_drip_type == "water"
        assert not overlay._gore_drip._timer.isActive()
        assert overlay._water_drip._timer.isActive()
    finally:
        overlay.close()
        sip.delete(host)
