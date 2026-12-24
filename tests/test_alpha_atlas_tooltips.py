import ast
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.ui.texture_atlas_builder import TextureAtlasBuilder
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
        "threshold_spin", "finetune_params_lbl", "clamp_min_spin",
        "clamp_max_spin", "invert_check", "binary_cut_check", "out_dir",
        "out_dir_browse", "suffix_edit", "recursive_check", "file_list",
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
def test_alpha_preview_tooltips_describe_current_preview_not_processing_results(mode):
    tips = "\n".join(_MODE_TIPS[mode][0]["alpha_vis_check"]).lower()
    assert "preview" in tips
    assert any(phrase in tips for phrase in ("does not predict", "do not predict", "won't predict"))


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_alpha_atlas_tooltips_include_opaque_rgb_detection(mode):
    tips = "\n".join(_MODE_TIPS[mode][0]["alpha_atlas_detect_check"]).lower()
    assert "opaque" in tips
    assert "rgb" in tips
