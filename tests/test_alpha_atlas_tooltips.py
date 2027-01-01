import ast
import os
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import numpy as np
from PIL import Image
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent, QImage
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QSpinBox, QToolTip, QWidget,
)
from PyQt6 import sip

from src.ui.alpha_tool import AlphaFixerTab
from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.ui.texture_atlas_builder import TextureAtlasBuilder
from src.ui.seed_color_region_dialog import SeedColorRegionDialog
from src.ui.theme_engine import DEFAULT_THEME, LIGHT_THEME, build_stylesheet
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _registered_keys(path: Path, method_name: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    method = next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    )
    return {
        node.args[1].value
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "register"
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    }


def test_alpha_adjuster_registered_controls_keep_complete_mode_variants():
    root = Path(__file__).resolve().parents[1]
    registered = _registered_keys(root / "src/ui/alpha_tool.py", "register_tooltips")
    expected = {
        "add_files", "add_folder", "clear_list", "process_btn", "stop_btn",
        "asset_browser_controls", "alpha_folder_transfer", "runtime_capability",
        "threshold_spin", "finetune_params_lbl", "clamp_min_spin",
        "clamp_max_spin", "invert_check", "binary_cut_check", "out_dir",
        "out_dir_browse", "suffix_edit", "recursive_check", "file_list",
        "alpha_profile", "alpha_quick_range", "alpha_edge_cleanup",
        "alpha_edge_radius", "alpha_advanced_status", "alpha_open_atlas",
        "alpha_compare_redock", "alpha_batch_undo",
        "compare_widget", "red_spin", "green_spin", "blue_spin",
        "alpha_delta_spin", "rgba_mode_toggle", "rgba_wheel_button",
        "apply_rgb_check", "before_stats_panel", "after_stats_panel",
        "rom_banner", "alpha_file_count_lbl", "processing_log",
        "processing_progress", "alpha_status_lbl", "alpha_vis_check",
        "alpha_atlas_detect_check", "alpha_output_group", "alpha_tune_group",
    }

    assert registered == expected
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        tips = _MODE_TIPS[mode][0]
        assert registered <= tips.keys()
        assert all(tips[key] and all(text.strip() for text in tips[key])
                   for key in registered)


def test_alpha_controls_resolve_all_modes_and_off_accessibility(app, tmp_path):
    active_mode = ["Normal"]
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    settings.get_shortcut_binding.side_effect = lambda _key, default: default
    settings.get_custom_presets.return_value = []
    manager = TooltipManager(settings)
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "alpha-settings.ini")):
        widget = AlphaFixerTab(PresetManager(settings), settings)
    keys = {
        widget._btn_asset_browser: "asset_browser_controls",
        widget._capability_lbl: "runtime_capability",
        widget._alpha_profile_combo: "alpha_profile",
        widget._quick_range_combo: "alpha_quick_range",
        widget._edge_cleanup_check: "alpha_edge_cleanup",
        widget._edge_cleanup_radius: "alpha_edge_radius",
        widget._advanced_status: "alpha_advanced_status",
        widget._btn_open_atlas_builder: "alpha_open_atlas",
        widget._btn_dock_back: "alpha_compare_redock",
        widget._btn_undo_batch: "alpha_batch_undo",
        widget._threshold_label: "threshold_spin",
    }
    widget.register_tooltips(manager)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        with patch.object(QToolTip, "showText") as show:
            for mode in ("Normal", "Beginner", "No Filter 🤬"):
                active_mode[0] = mode
                for control, key in keys.items():
                    manager._last_shown_key = None
                    manager._cycle[key] = 0
                    assert manager._widget_keys[id(control)] == key
                    assert manager.eventFilter(control, event)
                    assert show.call_args.args[1] == _MODE_TIPS[mode][0][key][0]
                    assert control.accessibleDescription()
            active_mode[0] = "Off"
            show.reset_mock()
            for control in keys:
                assert manager.eventFilter(control, event)
                assert control.accessibleDescription()
            show.assert_not_called()
    finally:
        widget.close()
        sip.delete(widget)
        app.processEvents()


def test_atlas_assets_and_recovery_use_legacy_app_data_location(app, tmp_path):
    with patch(
        "src.ui.texture_atlas_builder.legacy_application_data_directory",
        return_value=tmp_path,
    ):
        builder = TextureAtlasBuilder()
    try:
        assert builder._asset_library_path == tmp_path / "atlas_assets.json"
        assert builder._recovery_path == tmp_path / "texture_atlas_recovery.atlas.json"
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


def test_alpha_preview_context_menu_registers_dynamic_actions(app):
    image = QImage(4, 4, QImage.Format.Format_RGBA8888)
    image.fill(0x80402010)
    host = QWidget()
    host._compare = QWidget(host)
    host._compare.before_image = lambda: image
    host._compare.after_image = lambda: image
    host._channel_operation = "copy"
    host._tooltip_mgr = TooltipManager(Mock())
    host.alpha_channel_shared = Mock()
    host.zone_masks_shared = Mock()
    host._choose_channel_import = Mock()
    host._choose_channel_swap = Mock()
    host._clear_channel_operation = Mock()
    host._export_preview_channel = Mock()
    observed = set()

    def inspect_menu(menu, *_args):
        manager = host._tooltip_mgr
        mapping = manager._menu_action_keys[id(menu)][1]
        observed.update(key for _action, key in mapping.values())
        for submenu in menu.findChildren(type(menu)):
            observed.update(
                key for _action, key in manager._menu_action_keys[id(submenu)][1].values()
            )
        return None

    with patch(
        "src.core.selective_alpha_processor.detect_alpha_zones",
        return_value=[(128, np.ones((4, 4), dtype=np.uint8))],
    ), patch("src.ui.alpha_tool.QMenu.exec", inspect_menu):
        AlphaFixerTab._on_compare_context_menu(host, QPoint())

    assert observed == {
        "alpha_menu_copy_full_alpha",
        "alpha_menu_copy_detected_zones",
        "alpha_menu_copy_detected_zone",
        "alpha_menu_import_channel",
        "alpha_menu_swap_channels",
        "alpha_menu_clear_channel_operation",
        "alpha_menu_export_original_channel",
        "alpha_menu_export_adjusted_channel",
    }
    host.close()
    sip.delete(host)
    app.processEvents()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_atlas_contextual_help_is_registered_and_uses_runtime_mode(app, mode):
    active_mode = mode
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = TextureAtlasBuilder()
    expected = [
        ("atlas_contour_editing", builder._contour_editing),
        ("atlas_detect_min_size", builder._detect_min),
        ("atlas_detect_alpha_threshold", builder._detect_alpha),
        ("atlas_detect_gutter_tolerance", builder._detect_tolerance),
        ("atlas_detect_opaque_gutters", builder._detect_opaque_gutters),
        ("atlas_detect_color_tolerance", builder._detect_color_tolerance),
        ("atlas_detect_border_seeded", builder._detect_border_seeded),
        ("atlas_detect_background_tolerance", builder._detect_background_tolerance),
        ("atlas_detect_gradient_tolerance", builder._detect_gradient_tolerance),
        ("atlas_material_preset", builder._material_preset_combo),
        ("atlas_material_bend", builder._material_bend_x),
        ("atlas_material_bend", builder._material_bend_y),
        ("atlas_material_custom_points", builder._material_custom_points),
    ]

    try:
        builder.register_tooltips(manager)
        assert {
            id(widget): manager._widget_keys[id(widget)] for _, widget in expected
        } == {id(widget): key for key, widget in expected}
        for key, widget in expected:
            event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
            with patch.object(QToolTip, "showText") as show:
                assert manager.eventFilter(widget, event)
            assert show.call_args.args[1] == _MODE_TIPS[mode][0][key][0]
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_atlas_control_inventory_has_explicit_runtime_help(app, mode):
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        mode if key == "tooltip_mode" else default
    )
    settings.get_shortcut_binding.side_effect = lambda _key, default: default
    manager = TooltipManager(settings)
    builder = TextureAtlasBuilder(settings)
    inventory = {
        "atlas_open": ("_btn_open_atlas",), "atlas_detect": ("_btn_detect",),
        "atlas_select": ("_btn_rectangle",), "atlas_undo": ("_btn_undo",),
        "atlas_seed_region": ("_btn_seed_region",),
        "atlas_split_region": ("_btn_split_region",),
        "atlas_redo": ("_btn_redo",), "atlas_open_project": ("_btn_open_project",),
        "atlas_save_project": ("_btn_save_project",), "atlas_recover": ("_btn_recover",),
        "atlas_resize": ("_btn_resize_atlas",),
        "atlas_workspace_create": ("_btn_create_workspace",),
        "atlas_workspace_open": ("_btn_open_workspace",),
        "atlas_workspace_member_save": ("_btn_save_workspace_member",),
        "atlas_canvas": ("_canvas",), "atlas_selection_mode": ("_selection_mode",),
        "atlas_region_list": ("_region_list",), "atlas_region_name": ("_region_name",),
        "atlas_region_group": ("_region_group",), "atlas_region_locked": ("_region_locked",),
        "atlas_duplicate": ("_btn_duplicate",), "atlas_delete": ("_btn_delete",),
        "atlas_extract_selected": ("_btn_extract_selected",),
        "atlas_extract_all": ("_btn_extract_all",),
        "atlas_replace_selected": ("_btn_replace_selected",),
        "atlas_replace_batch": ("_btn_replace_batch",),
        "asset_browser_controls": ("_btn_visual_replace_batch",),
        "atlas_replacement_options": ("_replacement_options_btn",),
        "atlas_replacement_alpha_mode": ("_replacement_alpha_mode",),
        "atlas_reference_alpha": ("_replacement_reference_path", "_btn_reference_alpha"),
        "atlas_reference_alpha_resampling": ("_replacement_reference_resampling",),
        "atlas_reference_alpha_placement": ("_replacement_reference_placement",),
        "atlas_reference_alpha_offset": (
            "_replacement_reference_offset_x", "_replacement_reference_offset_y",
        ),
        "atlas_contour_editing": ("_contour_editing",),
        "atlas_detect_min_size": ("_detect_min",),
        "atlas_detect_alpha_threshold": ("_detect_alpha",),
        "atlas_detect_gutter_tolerance": ("_detect_tolerance",),
        "atlas_detect_opaque_gutters": ("_detect_opaque_gutters",),
        "atlas_detect_color_tolerance": ("_detect_color_tolerance",),
        "atlas_detect_border_seeded": ("_detect_border_seeded",),
        "atlas_detect_background_tolerance": ("_detect_background_tolerance",),
        "atlas_detect_gradient_tolerance": ("_detect_gradient_tolerance",),
        "atlas_detection_review": (
            "_detect_review_candidates", "_detection_review_list",
            "_btn_accept_detection", "_btn_replace_detection", "_btn_discard_detection",
        ),
        "atlas_detection_refine_alpha": ("_btn_refine_detection_alpha",),
        "atlas_detection_merge": ("_btn_merge_detection",),
        "atlas_load_material": ("_btn_load_material",),
        "atlas_material_segmentation": ("_btn_segment_material",),
        "atlas_smart_apply": ("_btn_smart_apply",),
        "atlas_clothing_fold_guides": (
            "_fold_guide_list", "_fold_guide_strength",
            "_btn_add_fold_guide", "_btn_update_fold_guide",
            "_btn_remove_fold_guide", "_btn_fit_fold_guides",
            "_btn_clothing_smart_apply",
        ),
        "atlas_continuous_material": ("_btn_continuous_material",),
        "atlas_surface_reconstruction": ("_btn_reconstruct_from_reference",),
        "atlas_material_preset": ("_material_preset_combo",),
        "atlas_apply_preset": ("_btn_apply_material_preset",),
        "atlas_save_preset": ("_btn_save_material_preset",),
        "atlas_delete_preset": ("_btn_delete_material_preset",),
        "atlas_material_opacity": ("_material_opacity",),
        "atlas_material_scale": ("_material_scale",),
        "atlas_material_rotation": ("_material_rotation",),
        "atlas_material_offset": ("_material_offset_x", "_material_offset_y"),
        "atlas_material_repeat": ("_material_repeat",),
        "atlas_material_repeat_x": ("_material_repeat_x",),
        "atlas_material_repeat_y": ("_material_repeat_y",),
        "atlas_material_variation": ("_material_variation",),
        "atlas_material_shading": ("_material_shading",),
        "atlas_material_neutralize_shading": ("_material_neutralize_shading",),
        "atlas_material_mapping": ("_material_mapping",),
        "atlas_material_scope": ("_material_scope",),
        "atlas_material_direction": ("_material_direction",),
        "atlas_material_radial_center": (
            "_material_radial_center_x", "_material_radial_center_y",
        ),
        "atlas_material_radial_radius": ("_material_radial_radius",),
        "atlas_material_radial_aspect": ("_material_radial_aspect",),
        "atlas_material_radial_seam": ("_material_radial_seam_width",),
        "atlas_material_auto_align": ("_btn_align_material",),
        "atlas_material_bend": ("_material_bend_x", "_material_bend_y"),
        "atlas_material_mirror": ("_material_mirror_x", "_material_mirror_y"),
        "atlas_material_custom_points": ("_material_custom_points",),
        "atlas_material_mesh_custom": ("_material_mesh_custom",),
        "atlas_material_mesh_point": (
            "_material_sampling_selection", "_material_sampling_pin",
            "_btn_reset_sampling_mesh",
        ),
        "atlas_material_interior_handle": (
            "_interior_sampling_edit", "_interior_sampling_selection",
            "_interior_sampling_pin", "_interior_sampling_influence",
            "_btn_delete_interior_sampling", "_btn_reset_interior_sampling",
            "_btn_suggest_flow_handles",
        ),
        "atlas_material_auto_curved_flow": ("_btn_auto_curved_flow",),
        "atlas_material_preview": ("_material_live_preview",),
        "atlas_apply_material": ("_btn_apply_material",),
        "atlas_workspace_material": ("_btn_workspace_material",),
        "atlas_workspace_seams": ("_btn_workspace_seams",),
        "atlas_link_region": ("_linked_first_region", "_linked_second_region"),
        "atlas_link_edge": ("_linked_first_edge", "_linked_second_edge"),
        "atlas_link_reverse": ("_linked_reverse",),
        "atlas_blend_pair": ("_btn_blend_pair",), "atlas_queue_link": ("_btn_queue_link",),
        "atlas_linked_edge_dialog": ("_btn_linked_edge_dialog",),
        "atlas_seam_links": ("_seam_link_list",), "atlas_remove_link": ("_btn_remove_link",),
        "atlas_clear_links": ("_btn_clear_links",), "atlas_blend_links": ("_btn_blend_links",),
        "atlas_wrap": ("_wrap_horizontal", "_wrap_vertical"),
        "atlas_seam_width": ("_seam_width",), "atlas_seam_strength": ("_seam_strength",),
        "atlas_correct_wrap": ("_btn_correct_wrap",),
        "atlas_tile_count": ("_tile_columns", "_tile_rows"),
        "atlas_tile_mirror": ("_tile_mirror_x", "_tile_mirror_y"),
        "atlas_tile_radial": ("_tile_radial",),
        "atlas_tile_radial_count": ("_tile_radial_segments",),
        "atlas_tile_preview": ("_btn_tile_preview",),
        "atlas_restore_atlas": ("_btn_restore_atlas",), "atlas_upscale": ("_upscale",),
        "atlas_save_reconstruction": (
            "_btn_save_reconstruction", "_btn_export_atlas",
        ),
        "atlas_export_lod": ("_btn_export_lod",),
        "atlas_workspace_lod": ("_btn_workspace_export_lod",),
        "atlas_save_template": ("_btn_save_template",),
        "atlas_brush_mode": ("_brush_mode",),
        "atlas_brush_target": ("_brush_target",),
        "atlas_brush_size": ("_brush_size",),
        "atlas_brush_hardness": ("_brush_hardness",),
        "atlas_brush_opacity": ("_brush_opacity",),
        "atlas_brush_feather": ("_brush_feather",),
        "atlas_brush_source": ("_brush_source_label", "_btn_clear_brush_source"),
        "atlas_skin_color": ("_complexion_color_button",),
        "atlas_skin_scope": ("_complexion_scope",),
        "atlas_skin_strength": ("_complexion_strength",),
        "atlas_skin_shading": ("_complexion_preserve_shading",),
        "atlas_skin_preview": ("_complexion_preview",),
        "atlas_skin_apply": ("_btn_apply_complexion",),
        "atlas_skin_workspace_match": ("_btn_workspace_skin_match",),
        "atlas_skin_sample_region": ("_btn_skin_sample_region",),
        "atlas_skin_sample_image": ("_btn_skin_sample_image",),
        "atlas_skin_preset": ("_skin_preset_combo",),
        "atlas_skin_save_preset": ("_btn_skin_save_preset",),
        "atlas_skin_apply_preset": ("_btn_skin_apply_preset",),
        "atlas_skin_delete_preset": ("_btn_skin_delete_preset",),
        "atlas_body_layout": (
            "_body_layout_kind", "_body_layout_name", "_btn_apply_body_starter",
            "_btn_suggest_body_layout",
        ),
        "atlas_body_landmark": (
            "_body_landmark_list", "_body_landmark_name",
            "_body_landmark_x", "_body_landmark_y",
            "_btn_add_body_landmark", "_btn_remove_body_landmark",
        ),
        "atlas_body_template": ("_btn_save_body_layout", "_btn_load_body_layout"),
        "atlas_body_place": ("_btn_place_detail_at_landmark",),
        "atlas_asset_library": (
            "_asset_type", "_asset_category", "_asset_search",
            "_asset_type_filter", "_asset_category_filter",
            "_asset_favorites_only", "_asset_list", "_asset_preview",
            "_asset_status", "_btn_asset_import", "_btn_asset_save_current",
            "_btn_asset_apply", "_btn_asset_browse", "_btn_asset_favorite",
            "_btn_asset_export", "_btn_asset_delete",
        ),
        "atlas_shading_list": ("_shading_list",),
        "atlas_shading_add": ("_shading_add",),
        "atlas_shading_remove": ("_shading_remove",),
        "atlas_shading_down": ("_shading_down",),
        "atlas_shading_up": ("_shading_up",),
        "atlas_shading_kind": ("_shading_kind",),
        "atlas_shading_visible": ("_shading_visible",),
        "atlas_shading_strength": ("_shading_strength",),
        "atlas_shading_opacity": ("_shading_opacity",),
        "atlas_shading_blend": ("_shading_blend",),
        "atlas_shading_color": ("_shading_color",),
        "atlas_shading_clear_color": ("_shading_clear_color",),
        "atlas_shading_region": ("_shading_region",),
        "atlas_shading_clear_region": ("_shading_clear_region",),
        "atlas_shading_load_depth": ("_shading_load_depth",),
        "atlas_shading_clear_depth": ("_shading_clear_depth",),
        "atlas_shading_create_depth": ("_shading_create_depth",),
        "atlas_shading_suggest_depth": ("_shading_suggest_depth",),
        "atlas_shading_paint_depth": ("_depth_paint",),
        "atlas_shading_preview_depth": ("_depth_preview",),
        "atlas_shading_depth_mode": ("_depth_mode",),
        "atlas_shading_depth_size": ("_depth_size",),
        "atlas_shading_depth_strength": ("_depth_strength",),
        "atlas_shading_depth_target": ("_depth_target",),
        "atlas_shading_export_height": ("_depth_export_height",),
        "atlas_shading_export_normal": ("_depth_export_normal",),
        "atlas_shading_azimuth": ("_shading_azimuth",),
        "atlas_shading_elevation": ("_shading_elevation",),
        "atlas_shading_ambient": ("_shading_ambient",),
        "atlas_shading_softness": ("_shading_softness",),
        "atlas_detection_cancel": ("_btn_cancel_detection",),
        "atlas_shading_profile": ("_shading_profile",),
        "atlas_shading_apply_profile": ("_shading_apply_profile",),
        "atlas_detail_mirror_axis": ("_detail_mirror_custom_axis", "_detail_mirror_axis"),
        "atlas_detail_display": ("_detail_before_after",),
        "atlas_detail_snap": ("_detail_snap",),
        "atlas_detail_visibility": ("_detail_visible",),
        "atlas_detail_settings": ("_detail_blend",),
        "atlas_contour_sampling": (
            "_contour_sampling_edit", "_contour_sampling_selection",
            "_contour_sampling_pin", "_contour_sampling_reset",
        ),
        "atlas_detail_layer_actions": ("_detail_list",),
    }
    try:
        builder.register_tooltips(manager)
        expected = [(key, getattr(builder, attr))
                    for key, attrs in inventory.items() for attr in attrs]
        expected.extend((key, getattr(builder, attr).viewport()) for key, attr in (
            ("atlas_canvas", "_canvas"), ("atlas_region_list", "_region_list"),
            ("atlas_seam_links", "_seam_link_list"),
            ("atlas_shading_list", "_shading_list"),
        ))
        expected.extend(
            ("workspace_splitter", builder._workspace.handle(index))
            for index in range(1, builder._workspace.count())
        )
        expected.extend(
        ("workspace_splitter", builder._editor_splitter.handle(index))
        for index in range(1, builder._editor_splitter.count())
        )
        expected.extend(("atlas_region_geometry", widget)
                        for widget in builder._region_spins.values())
        expected.extend(("atlas_detail_tone", builder._detail_controls[key])
                        for key in ("brightness", "warmth"))
        expected.extend(
            ("atlas_detail_layer_actions", widget)
            for widget in builder._detail_action_buttons
        )
        expected.extend(
            ("atlas_surface_reconstruction", widget)
            for widget in builder._surface_workflow_buttons
        )
        expected.extend(
            ("atlas_detail_mask_actions", widget)
            for widget in builder._detail_mask_buttons
        )
        expected.extend(
            ("atlas_detail_color_match", widget)
            for widget in builder._detail_color_match_buttons
        )
        expected.extend(
            ("atlas_detail_conformation", widget)
            for widget in builder._detail_conformation_buttons
        )
        expected.extend(
            ("atlas_detail_settings", widget)
            for key, widget in builder._detail_controls.items()
            if key not in ("brightness", "warmth")
        )
        expected.extend(("atlas_material_perspective_point", widget)
                        for point in builder._material_points for widget in point)
        expected.extend(("atlas_material_mesh_point", widget)
                        for point in builder._material_mesh_points for widget in point)
        expected.extend(("atlas_material_mesh_point", widget)
                        for point in builder._material_sampling_points for widget in point)
        expected.extend(
            ("atlas_clothing_fold_guides", control)
            for pair in builder._fold_guide_controls for control in pair
        )
        expected.extend(("atlas_brush_adaptation", widget)
                        for widget in builder._brush_adaptation.values())
        assert manager._widget_keys == {id(widget): key for key, widget in expected}
        for key, widget in expected:
            variants = _MODE_TIPS[mode][0][key]
            assert variants
            assert all(text.strip() for text in variants)
            if (key.startswith(("atlas_brush_", "atlas_skin_"))
                    or key in {"workspace_splitter", "asset_browser_controls",
                               "atlas_asset_library"}):
                assert len(variants) >= 2 and len(set(variants)) >= 2
            event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
            with patch.object(QToolTip, "showText") as show:
                assert manager.eventFilter(widget, event)
            assert show.call_args.args[1] in variants
        merge = builder._btn_merge_detection
        merge_tips = _MODE_TIPS[mode][0]["atlas_detection_merge"]
        assert len(merge_tips) >= 3
        assert merge_tips != _MODE_TIPS[
            "Beginner" if mode == "Normal" else "Normal"
        ][0]["atlas_detection_merge"]
        assert "rectang" in " ".join(merge_tips).lower()
        assert "review" in merge_tips[0].lower() or "pending" in merge_tips[0].lower()
        assert merge.accessibleName() == "Merge checked detection candidates"
        assert merge.accessibleDescription() == _MODE_TIPS["Normal"][0]["atlas_detection_merge"][0]
        settings.get.side_effect = lambda key, default=None: (
            "Off" if key == "tooltip_mode" else default
        )
        with patch.object(QToolTip, "showText") as show:
            assert manager.eventFilter(
                merge, QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
            )
            show.assert_not_called()
        assert merge.accessibleDescription()
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


def test_atlas_resize_dialog_fields_register_cycling_help(app):
    manager = TooltipManager(Mock())
    builder = TextureAtlasBuilder()
    dialog_holder = []
    builder._load_atlas("", Image.new("RGBA", (8, 6), (20, 30, 40, 255)))
    try:
        builder.register_tooltips(manager)
        with patch.object(
            QDialog, "exec",
            new=lambda dialog: (
                dialog_holder.append(dialog), QDialog.DialogCode.Rejected
            )[1],
        ):
            builder._resize_atlas_dialog()
        dialog = dialog_holder[0]
        controls = {
            "atlas_resize_width": next(
                widget for widget in dialog.findChildren(QSpinBox)
                if widget.accessibleName() == "Resized atlas width"
            ),
            "atlas_resize_height": next(
                widget for widget in dialog.findChildren(QSpinBox)
                if widget.accessibleName() == "Resized atlas height"
            ),
            "atlas_resize_proportional": next(
                widget for widget in dialog.findChildren(QCheckBox)
                if widget.accessibleName() == "Keep atlas aspect ratio"
            ),
            "atlas_resize_resampling": next(
                widget for widget in dialog.findChildren(QComboBox)
                if widget.accessibleName() == "Atlas color resampling"
            ),
        }
        assert all(manager._widget_keys[id(widget)] == key
                   for key, widget in controls.items())
        for key in controls:
            variants = [
                _MODE_TIPS[mode][0][key]
                for mode in ("Normal", "Beginner", "No Filter 🤬")
            ]
            assert all(variants)
            assert len({tips[0] for tips in variants}) == 3
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


def test_seed_region_dialog_registers_independent_cycling_help(app):
    manager = TooltipManager(Mock())
    builder = TextureAtlasBuilder()
    dialog = SeedColorRegionDialog(builder)
    try:
        builder.register_tooltips(manager)
        builder._register_seed_dialog_tooltips(dialog)
        controls = {
            "atlas_seed_canvas": dialog.canvas,
            "atlas_seed_color_tolerance": dialog.color_tolerance,
            "atlas_seed_alpha_tolerance": dialog.alpha_tolerance,
            "atlas_seed_gradient_mode": dialog.gradient_mode,
            "atlas_seed_gradient_tolerance": dialog.gradient_tolerance,
            "atlas_seed_texture_mode": dialog.texture_mode,
            "atlas_seed_texture_tolerance": dialog.texture_tolerance,
            "atlas_seed_connectivity": dialog.connectivity,
            "atlas_seed_manual_mode": dialog.manual_mode,
            "atlas_seed_manual_brush": dialog.manual_brush,
            "atlas_seed_sensitivity": dialog.sensitivity,
            "atlas_seed_candidates": dialog.candidates,
            "atlas_seed_reject_candidate": dialog.reject_candidate_button,
        }
        assert all(manager._widget_keys[id(widget)] == key
                   for key, widget in controls.items())
        for key in controls:
            variants = [
                _MODE_TIPS[mode][0][key]
                for mode in ("Normal", "Beginner", "No Filter 🤬")
            ]
            assert all(variants)
            assert len({tips[0] for tips in variants}) == 3
    finally:
        dialog.close()
        builder.close()
        app.processEvents()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_atlas_help_explains_critical_limits(mode):
    tips = _MODE_TIPS[mode][0]
    for key, concepts in {
        "atlas_material_scope": ("unlocked", "radial"),
        "atlas_workspace_material": ("locked", "alpha", "undo"),
        "atlas_workspace_seams": ("locked", "alpha", "corner"),
        "atlas_material_mesh_point": ("0", "1", "fold"),
        "atlas_material_preview": ("preview", "atlas"),
        "atlas_queue_link": ("queue", "recovery"),
        "atlas_seam_links": ("project", "template", "recovery"),
        "atlas_save_template": ("template", "image"),
        "atlas_save_reconstruction": ("png",),
        "atlas_export_lod": ("alpha", "uv", "not overwritten"),
        "atlas_workspace_lod": ("workspace", "png/tga", "power-of-two"),
    }.items():
        text = tips[key][0].lower()
        assert all(concept in text for concept in concepts), key


def test_workspace_transfer_help_cycles_in_every_mode():
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        for key in ("atlas_workspace_material", "atlas_workspace_mirror",
                    "atlas_landmark_template", "atlas_detail_tone",
                    "atlas_workspace_correspondence"):
            variants = _MODE_TIPS[mode][0][key]
            assert len(variants) >= 3
            assert len(set(variants)) == len(variants)
        assert "transfer" in " ".join(
            _MODE_TIPS[mode][0]["atlas_workspace_material"]
        ).lower()


def test_atlas_registered_help_respects_off_mode(app):
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: "Off" if key == "tooltip_mode" else default
    manager = TooltipManager(settings)
    builder = TextureAtlasBuilder()
    try:
        builder.register_tooltips(manager)
        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
        with patch.object(QToolTip, "showText") as show:
            assert manager.eventFilter(builder._material_mesh_custom, event)
        show.assert_not_called()
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


def test_smart_apply_tooltip_cycles_and_switches_modes_immediately(app):
    settings = Mock()
    mode = ["Normal"]
    settings.get.side_effect = lambda key, default=None: (
        mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = TextureAtlasBuilder()
    try:
        builder.register_tooltips(manager)
        button = builder._btn_smart_apply
        assert button.accessibleDescription()
        assert not button.toolTip()
        for selected_mode in ("Normal", "Beginner", "No Filter 🤬"):
            mode[0] = selected_mode
            variants = _MODE_TIPS[selected_mode][0]["atlas_smart_apply"]
            assert len(variants) == len(set(variants)) >= 5
            shown = []
            for _ in range(len(variants)):
                manager.eventFilter(
                    builder._btn_load_material,
                    QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint()),
                )
                event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
                with patch.object(QToolTip, "showText") as show:
                    assert manager.eventFilter(button, event)
                shown.append(show.call_args.args[1])
            assert set(shown) == set(variants)
        mode[0] = "Off"
        with patch.object(QToolTip, "showText") as show:
            assert manager.eventFilter(
                button, QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
            )
        show.assert_not_called()
        assert button.accessibleDescription()
    finally:
        builder.close()
        builder.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_alpha_preview_tooltips_describe_current_preview_not_processing_results(mode):
    tips = "\n".join(_MODE_TIPS[mode][0]["alpha_vis_check"]).lower()
    assert "preview" in tips
    assert any(phrase in tips for phrase in ("does not predict", "do not predict", "won't predict"))


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_alpha_atlas_tooltips_include_opaque_rgb_detection(mode):
    tips = "\n".join(_MODE_TIPS[mode][0]["alpha_atlas_detect_check"]).lower()
    assert "opaque" in tips
    assert "rgb" in tips


@pytest.mark.parametrize(
    ("size", "theme", "font_size"),
    [
        ((480, 400), DEFAULT_THEME, 13),
        ((640, 480), LIGHT_THEME, 24),
    ],
    ids=["compact-dark-13px", "larger-light-24px"],
)
def test_atlas_representative_workspace_screenshot(app, size, theme, font_size):
    builder = TextureAtlasBuilder()
    builder.setStyleSheet(build_stylesheet(theme) + f"\nQWidget {{ font-size: {font_size}px; }}")
    builder.resize(*size)
    builder.show()
    for _ in range(20):
        app.processEvents()
    try:
        image = builder.grab()
        assert not image.isNull()
        ratio = max(1.0, float(image.devicePixelRatio()))
        assert (round(image.width() / ratio), round(image.height() / ratio)) == size
        screenshot_dir = os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR")
        if screenshot_dir:
            output = Path(screenshot_dir)
            output.mkdir(parents=True, exist_ok=True)
            assert image.save(
                str(output / f"atlas-{theme['name'].lower().replace(' ', '-')}-"
                             f"{size[0]}x{size[1]}-font-{font_size}.png")
            )
    finally:
        builder.close()
        sip.delete(builder)
        app.processEvents()
