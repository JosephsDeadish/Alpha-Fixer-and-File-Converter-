import ast
import os
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.ui.selective_alpha_tool import SelectiveAlphaTool, _ZoneRow
from src.ui.theme_engine import DEFAULT_THEME, LIGHT_THEME, build_stylesheet
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


MODES = ("Normal", "Beginner", "No Filter 🤬")
EXPECTED_REGISTERED_KEYS = {
    "sa_active_zone_combo",
    "sa_autocorrect",
    "sa_alpha_label_active_only",
    "sa_alpha_label_background",
    "sa_alpha_label_size",
    "sa_alpha_values",
    "sa_az_slot_add",
    "sa_az_slot_clear",
    "sa_az_slot_combo",
    "sa_az_slot_del",
    "sa_az_slot_rename",
    "sa_brush_spin",
    "sa_brush_stabilization",
    "sa_brush_hardness",
    "sa_brush_opacity",
    "sa_brush_flow",
    "sa_brush_spacing",
    "sa_brush_feather",
    "sa_brush_preset",
    "sa_brush_preset_save",
    "sa_canvas_only",
    "sa_canvas",
    "sa_zone_color",
    "sa_zone_coverage",
    "sa_zone_name",
    "sa_clear_all",
    "sa_close_poly",
    "sa_copy_all_zones",
    "sa_eraser_spin",
    "sa_history_overlay",
    "sa_overlay_opacity",
    "sa_import_shared",
    "sa_import_to_az_slot",
    "sa_import_zone_clipboard",
    "sa_reference_alpha_apply",
    "sa_reference_alpha_brush",
    "sa_reference_alpha_options",
    "sa_reference_alpha_placement",
    "sa_reference_alpha_offset",
    "sa_reference_alpha_resampling",
    "sa_reference_alpha_difference",
    "sa_reference_alpha_load",
    "sa_open_btn",
    "sa_paste_all_zones",
    "sa_save_btn",
    "sa_paste_mode",
    "sa_paste_preview",
    "sa_paste_sizing",
    "sa_preview_view",
    "sa_redo",
    "sa_undo",
    "runtime_capability",
    "sa_show_highlights",
    "sa_slot_add",
    "sa_slot_clear",
    "sa_slot_combo",
    "sa_slot_del",
    "sa_slot_paste",
    "sa_slot_rename",
    "sa_slot_save",
    "sa_status_lbl",
    "sa_tool_ellipse",
    "sa_tool_eraser",
    "sa_tool_fill",
    "sa_tool_freehand",
    "sa_tool_linear_gradient",
    "sa_tool_line",
    "sa_tool_polygon",
    "sa_tool_radial_gradient",
    "sa_tool_rect",
    "sa_tool_restore",
    "sa_tool_transform",
    "sa_brush_symmetry",
    "sa_refine_radius",
    "sa_refine_threshold",
    "sa_tool_labels",
    "sa_tool_settings",
    "sa_zone_add",
    "sa_zone_alpha_spin",
    "sa_zone_clear",
    "sa_zone_copy_mask",
    "sa_zone_duplicate",
    "sa_zone_group",
    "sa_zone_layers",
    "sa_zone_paste_mask",
    "sa_zone_visibility",
    "sa_zero_alpha_highlight",
    "sa_zoom_overlay",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _painter_registered_keys() -> set[str]:
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "src/ui/selective_alpha_tool.py").read_text(encoding="utf-8"))
    return {
        call.args[1].value
        for method in ast.walk(tree)
        if isinstance(method, ast.FunctionDef) and method.name == "register_tooltips"
        for call in ast.walk(method)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "register"
        and len(call.args) > 1
        and isinstance(call.args[1], ast.Constant)
        and isinstance(call.args[1].value, str)
    }


def test_every_registered_painter_control_has_complete_mode_help():
    registered = _painter_registered_keys()
    assert registered == EXPECTED_REGISTERED_KEYS

    for mode in MODES:
        tips = _MODE_TIPS[mode][0]
        assert registered <= tips.keys()
        assert all(
            tips[key] and all(isinstance(text, str) and text.strip() for text in tips[key])
            for key in registered
        )
        assert all(
            len(tips[key]) >= 5 and len(set(tips[key])) == len(tips[key])
            for key in (
                "sa_zone_layers", "sa_zone_group", "sa_zone_duplicate",
                    "sa_tool_labels", "sa_canvas_only", "sa_brush_hardness",
                    "sa_brush_opacity", "sa_brush_flow", "sa_brush_spacing",
                    "sa_brush_feather", "sa_brush_preset", "sa_brush_preset_save",
                    "sa_tool_linear_gradient", "sa_tool_radial_gradient",
                    "sa_tool_restore", "sa_brush_symmetry", "sa_refine_radius",
                    "sa_refine_threshold", "sa_reference_alpha_load",
                    "sa_reference_alpha_brush",
            )
        )
    for key in (
        "runtime_capability", "sa_alpha_label_active_only",
        "sa_alpha_label_background", "sa_alpha_label_size", "sa_alpha_values",
        "sa_overlay_opacity", "sa_paste_mode", "sa_paste_preview",
        "sa_paste_sizing", "sa_zone_color", "sa_zone_coverage", "sa_zone_name",
    ):
        assert all(
            len(_MODE_TIPS[mode][0][key]) >= 2
            and len(set(_MODE_TIPS[mode][0][key])) == len(_MODE_TIPS[mode][0][key])
            for mode in MODES
        )
        assert len({
            tuple(_MODE_TIPS[mode][0][key]) for mode in MODES
        }) == len(MODES)
    for key in (
        "sa_zone_layers", "sa_zone_group", "sa_zone_duplicate",
        "sa_tool_labels", "sa_canvas_only", "sa_brush_stabilization",
        "sa_brush_hardness", "sa_brush_opacity", "sa_brush_flow",
        "sa_brush_spacing", "sa_brush_feather", "sa_brush_preset",
        "sa_brush_preset_save",
        "sa_tool_linear_gradient", "sa_tool_radial_gradient", "sa_tool_restore",
        "sa_brush_symmetry", "sa_refine_radius", "sa_refine_threshold",
        "sa_reference_alpha_load", "sa_reference_alpha_brush",
    ):
        assert len({
            tuple(_MODE_TIPS[mode][0][key]) for mode in MODES
        }) == len(MODES)
        assert all(
            len(_MODE_TIPS[mode][0][key]) >= 2
            and len(set(_MODE_TIPS[mode][0][key])) == len(_MODE_TIPS[mode][0][key])
            for mode in MODES
        )


@pytest.mark.parametrize("mode", MODES)
def test_every_registered_painter_control_resolves_its_mode_at_runtime(app, mode):
    settings = Mock()
    active_mode = [mode]
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    row = _ZoneRow(0)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        painter.register_tooltips(manager)
        row.register_tooltips(manager)

        registered_widgets = [
            (ref(), manager._widget_keys[widget_id])
            for widget_id, ref in manager._widget_refs.items()
            if ref() is not None
        ]
        registered_keys = {key for _, key in registered_widgets}
        assert EXPECTED_REGISTERED_KEYS <= registered_keys
        assert registered_keys - EXPECTED_REGISTERED_KEYS <= {
            "sa_show_all_zones", "sa_hide_all_zones",
            "workspace_splitter",
        }

        with patch.object(QToolTip, "showText") as show:
            for widget, key in registered_widgets:
                manager._last_shown_key = None
                manager._cycle[key] = 0
                show.reset_mock()
                assert manager.eventFilter(widget, event)
                assert show.call_args.args[1] == _MODE_TIPS[mode][0][key][0]
    finally:
        row.close()
        row.deleteLater()
        painter.close()
        painter.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("mode", MODES)
def test_painter_help_matches_save_erase_and_edge_snap_controls(mode):
    tips = _MODE_TIPS[mode][0]
    save_help = "\n".join(tips["sa_save_btn"]).lower()
    alpha_help = "\n".join(tips["sa_zone_alpha_spin"]).lower()
    eraser_help = "\n".join(tips["sa_tool_eraser"]).lower()
    snap_help = "\n".join(tips["sa_autocorrect"]).lower()

    assert "save applies" in save_help
    assert "apply first" not in save_help
    assert "result preview" not in save_help
    assert "save result" not in alpha_help
    assert "all zones" not in eraser_help
    assert "active zone" in eraser_help
    assert "fill" in snap_help
    assert "works with brush, line, and polygon" not in snap_help


def test_new_painter_controls_have_independent_variants_and_off_mode(app):
    from PyQt6.QtCore import QEvent, QPoint
    from PyQt6.QtGui import QHelpEvent
    from PyQt6.QtWidgets import QToolTip

    for key in (
        "sa_tool_labels", "sa_canvas_only", "sa_reference_alpha_load",
        "sa_reference_alpha_brush",
    ):
        variants_by_mode = [
            _MODE_TIPS[mode][0][key] for mode in MODES
        ]
        assert all(len(variants) >= 5 and len(set(variants)) == len(variants)
                   for variants in variants_by_mode)
        assert len({tuple(variants) for variants in variants_by_mode}) == len(MODES)

    settings = Mock()
    settings.get.return_value = "Off"
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    painter.register_tooltips(manager)
    try:
        for button, key in (
            (painter._history_overlay._chk_highlight, "sa_show_highlights"),
            (painter._history_overlay._chk_labels, "sa_alpha_values"),
            (painter._history_overlay._btn_all_vis, "sa_show_highlights"),
            (painter._history_overlay._btn_undo, "sa_undo"),
            (painter._history_overlay._btn_redo, "sa_redo"),
            (painter._tool_labels_toggle, "sa_tool_labels"),
            (painter._canvas_only_btn, "sa_canvas_only"),
            (painter._stabilization_spin, "sa_brush_stabilization"),
            (painter._overlay_opacity_slider, "sa_overlay_opacity"),
            (painter._zone_coverage_lbl, "sa_zone_coverage"),
            (painter._alpha_label_size_spin, "sa_alpha_label_size"),
            (painter._alpha_label_background_chk, "sa_alpha_label_background"),
            (painter._alpha_label_selected_chk, "sa_alpha_label_active_only"),
            (painter._ze_swatch_btn, "sa_zone_color"),
            (painter._ze_name_edit, "sa_zone_name"),
            (painter._paste_sizing_combo, "sa_paste_sizing"),
            (painter._paste_mode_combo, "sa_paste_mode"),
            (painter._paste_preview_check, "sa_paste_preview"),
            *[
                (spin, f"sa_brush_{key}")
                for key, spin in painter._brush_dynamics_spins.items()
            ],
            (painter._brush_preset_combo, "sa_brush_preset"),
            (painter._brush_preset_save_btn, "sa_brush_preset_save"),
            (painter._btn_load_reference_alpha, "sa_reference_alpha_load"),
            (painter._reference_brush_check, "sa_reference_alpha_brush"),
        ):
            event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
            with patch.object(QToolTip, "showText") as show:
                assert manager.eventFilter(button, event)
                show.assert_not_called()
            assert button.accessibleName()
            assert button.accessibleDescription()
    finally:
        painter.close()
        painter.deleteLater()
        app.processEvents()


def test_dynamic_zone_group_gets_mode_aware_tooltip_registration(app):
    active_mode = ["Normal"]
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    painter.register_tooltips(manager)
    try:
        painter._add_dynamic_zone()
        group = painter._zone_group_combos[-1]
        assert manager._widget_keys[id(group)] == "sa_zone_group"
        variants_by_mode = [
            _MODE_TIPS[mode][0]["sa_zone_group"] for mode in MODES
        ]
        assert all(len(variants) >= 2 and len(set(variants)) == len(variants)
                   for variants in variants_by_mode)
        assert len({tuple(variants) for variants in variants_by_mode}) == len(MODES)

        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
        with patch.object(QToolTip, "showText") as show:
            for mode in MODES:
                active_mode[0] = mode
                manager._last_shown_key = None
                manager._cycle["sa_zone_group"] = 0
                assert manager.eventFilter(group, event)
                assert show.call_args.args[1] == _MODE_TIPS[mode][0]["sa_zone_group"][0]
            active_mode[0] = "Off"
            show.reset_mock()
            assert manager.eventFilter(group, event)
            show.assert_not_called()
        assert group.accessibleName()
        assert group.accessibleDescription()
    finally:
        painter.close()
        sip.delete(painter)
        app.processEvents()


def test_history_overlay_toggle_uses_matching_existing_mode_tooltip_keys(app):
    active_mode = ["Normal"]
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    painter.register_tooltips(manager)
    overlay = painter._history_overlay
    button = overlay._btn_all_vis
    try:
        overlay.set_all_zones_visible(True)
        assert manager._widget_keys[id(button)] == "sa_hide_all_zones"
        overlay.set_all_zones_visible(False)
        assert button.text().endswith("Show All Zones")
        assert manager._widget_keys[id(button)] == "sa_show_all_zones"
        assert button.accessibleDescription() == _MODE_TIPS["Normal"][0]["sa_show_all_zones"][0]

        overlay.set_all_zones_visible(True)
        assert button.text().endswith("Hide All Zones")
        assert manager._widget_keys[id(button)] == "sa_hide_all_zones"
        assert button.accessibleDescription() == _MODE_TIPS["Normal"][0]["sa_hide_all_zones"][0]

        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
        with patch.object(QToolTip, "showText") as show:
            for visible, key in (
                (False, "sa_show_all_zones"),
                (True, "sa_hide_all_zones"),
            ):
                overlay.set_all_zones_visible(visible)
                for mode in MODES:
                    active_mode[0] = mode
                    manager._last_shown_key = None
                    manager._cycle[key] = 0
                    assert manager._widget_keys[id(button)] == key
                    assert manager.eventFilter(button, event)
                    assert show.call_args.args[1] == _MODE_TIPS[mode][0][key][0]
            active_mode[0] = "Off"
            show.reset_mock()
            assert manager.eventFilter(button, event)
            show.assert_not_called()
            assert button.accessibleDescription()
    finally:
        painter.close()
        sip.delete(painter)
        app.processEvents()


@pytest.mark.parametrize(
    ("size", "theme", "font_size"),
    [
        ((480, 400), DEFAULT_THEME, 13),
        ((640, 480), LIGHT_THEME, 24),
    ],
    ids=["compact-dark-13px", "larger-light-24px"],
)
def test_painter_representative_workspace_screenshot(app, size, theme, font_size):
    painter = SelectiveAlphaTool()
    painter.setStyleSheet(build_stylesheet(theme) + f"\nQWidget {{ font-size: {font_size}px; }}")
    painter.resize(*size)
    painter.show()
    for _ in range(20):
        app.processEvents()
    try:
        image = painter.grab()
        assert not image.isNull()
        screenshot_dir = os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR")
        if screenshot_dir:
            output = Path(screenshot_dir)
            output.mkdir(parents=True, exist_ok=True)
            assert image.save(
                str(output / f"painter-{theme['name'].lower().replace(' ', '-')}-"
                             f"{size[0]}x{size[1]}-font-{font_size}.png")
            )
    finally:
        painter.close()
        sip.delete(painter)
        app.processEvents()
