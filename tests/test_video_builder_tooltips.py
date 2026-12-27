"""Video Builder's registered tooltip inventory and runtime variants."""

from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QPushButton, QToolTip

from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS
from src.ui.video_tool import VideoToolDialog


MODES = ("Normal", "Beginner", "No Filter 🤬")

CONTROLS = {
    "_capability_lbl": "runtime_capability",
    "_btn_add_video": "video_media_add",
    "_btn_add_img": "video_media_add",
    "_btn_visual_browse": "asset_browser_controls",
    "_btn_remove": "video_timeline",
    "_btn_split": "video_timeline",
    "_btn_extract_frame": "video_frame_extract",
    "_btn_extract_sequence": "video_frame_extract",
    "_btn_undo": "video_undo",
    "_btn_redo": "video_redo",
    "_btn_clear": "video_timeline_clear",
    "_insert_mode_combo": "video_timeline",
    "_clip_list": "video_timeline",
    "_import_detail_toggle_btn": "video_import_diagnostics",
    "_import_copy_btn": "video_import_diagnostics",
    "_import_detail_box": "video_import_diagnostics",
    "_import_status_lbl": "video_import_status",
    "_btn_move_clip_up": "timeline_move_earlier",
    "_btn_move_clip_down": "timeline_move_later",
    "_stream_picker_combo": "video_stream_selection",
    "_audio_stream_picker_combo": "video_stream_selection",
    "_btn_apply_stream": "video_stream_selection",
    "_trim_start_slider": "video_trim",
    "_trim_end_slider": "video_trim",
    "_trim_start_spin": "video_trim",
    "_trim_end_spin": "video_trim",
    "_trim_start_seconds": "video_trim_start_seconds",
    "_trim_end_seconds": "video_trim_end_seconds",
    "_trim_start_timecode": "video_trim",
    "_trim_end_timecode": "video_trim",
    "_clip_info_lbl": "video_trim",
    "_clip_speed_slider": "video_trim",
    "_still_duration_spin": "video_trim",
    "_timing_hint_lbl": "video_trim",
    "_pos_lbl": "video_preview",
    "_preview_lbl": "video_preview",
    "_scrubber": "video_preview",
    "_playhead_spin": "video_preview",
    "_playhead_seconds": "video_playhead_seconds",
    "_playhead_timecode": "video_preview",
    "_btn_rewind": "video_preview",
    "_btn_play": "video_preview",
    "_fps_slider": "video_preview",
    "_preview_audio_check": "video_preview_audio",
    "_preview_mute_check": "video_preview_audio",
    "_preview_volume_slider": "video_preview_audio",
    "_filter_combo": "video_filter",
    "_crop_mode_combo": "video_transform",
    "_rotation_combo": "video_transform",
    "_flip_horizontal_check": "video_transform",
    "_flip_vertical_check": "video_transform",
    "_brightness_slider": "video_adjustment",
    "_contrast_slider": "video_adjustment",
    "_saturation_slider": "video_adjustment",
    "_sharpness_slider": "video_adjustment",
    "_black_slider": "video_adjustment",
    "_white_slider": "video_adjustment",
    "_btn_reset_adjustments": "video_adjustment",
    "_export_preset_combo": "video_export_presets",
    "_btn_apply_export_preset": "video_export_presets",
    "_btn_delete_export_preset": "video_export_presets",
    "_export_preset_name": "video_export_presets",
    "_btn_save_export_preset": "video_export_presets",
    "_export_fmt_combo": "video_export",
    "_audio_enable_check": "video_export",
    "_audio_mute_check": "video_export",
    "_audio_volume_slider": "video_export",
    "_audio_hint_lbl": "video_export",
    "_btn_export": "video_export",
}
PROJECT_CONTROLS = {
    "save_button": "project_save",
    "open_button": "project_open",
    "recover_button": "project_recover",
}
CONTROL_CONTEXTS = {
    "_crop_mode_combo": "Choose a centered crop ratio. Cropping is applied after rotation; source media is unchanged.",
    "_rotation_combo": "Rotate rendered frames clockwise by the selected angle; source media is unchanged.",
    "_flip_horizontal_check": "Mirror rendered frames from left to right.",
    "_flip_vertical_check": "Mirror rendered frames from top to bottom.",
    "_brightness_slider": "Adjust timeline brightness for preview and export.",
    "_contrast_slider": "Adjust timeline contrast for preview and export.",
    "_saturation_slider": "Adjust timeline color saturation for preview and export.",
    "_sharpness_slider": "Adjust timeline sharpness for preview and export.",
    "_black_slider": "Adjust the timeline black level for preview and export.",
    "_white_slider": "Adjust the timeline white level for preview and export.",
    "_btn_reset_adjustments": "Restore all visual adjustment sliders to their defaults.",
    "_export_fmt_combo": "Choose the output format. Available formats depend on installed media support.",
    "_audio_enable_check": "Include available source-video audio in MP4 exports; still-image and GIF sections remain silent.",
    "_audio_mute_check": "Mute MP4 export audio without changing the picture.",
    "_audio_volume_slider": "Set MP4 export audio volume: 100% is original, 0% is silent, and 200% is twice as loud.",
    "_audio_hint_lbl": "Status guidance for the current MP4 audio options; it does not change export settings.",
    "_btn_export": "Render and save the current timeline using its selected output settings; Ctrl+S is the default shortcut.",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_registered_controls_have_complete_variants_and_resolve_in_each_mode(app):
    active_mode = "Normal"
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = VideoToolDialog(tooltip_mgr=manager)
    builder._project.timer.stop()
    widgets = {
        **{getattr(builder, name): key for name, key in CONTROLS.items()},
        **{button: "video_section_toggle" for button in builder._section_buttons},
        **{getattr(builder._project, name): key for name, key in PROJECT_CONTROLS.items()},
        **{
            builder._splitter.handle(index): "workspace_splitter"
            for index in range(1, builder._splitter.count())
        },
        **{
            builder._workspace_splitter.handle(index): "workspace_splitter"
            for index in range(1, builder._workspace_splitter.count())
        },
    }
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        assert manager._widget_keys == {id(widget): key for widget, key in widgets.items()}
        with patch.object(QToolTip, "showText") as show:
            for active_mode in MODES:
                for widget, key in widgets.items():
                    variants = _MODE_TIPS[active_mode][0][key]
                    assert len(variants) >= 2
                    assert all(isinstance(tip, str) and tip.strip() for tip in variants)
                    assert widget.accessibleDescription()
                    if widget in builder._section_buttons:
                        assert widget.accessibleName()
                    elif isinstance(widget, QPushButton):
                        assert widget.text().strip() or widget.accessibleName()
                    context = next(
                        (text for name, text in CONTROL_CONTEXTS.items()
                         if getattr(builder, name) is widget),
                        "",
                    )
                    assert widget.toolTip() == context
                    manager._last_shown_key = None
                    manager._cycle[key] = 0
                    assert manager.eventFilter(widget, event)
                    expected = variants[0]
                    if context:
                        expected = f"{expected}\n\n{context}"
                        assert widget.accessibleDescription() == context
                    assert show.call_args.args[1] == expected
    finally:
        with patch.object(builder._project, "allow_close", return_value=True):
            builder.close()
        sip.delete(builder)
        app.processEvents()


@pytest.mark.parametrize("mode", MODES)
def test_video_tooltips_match_diagnostic_preview_audio_and_preset_behavior(mode):
    tips = _MODE_TIPS[mode][0]
    diagnostics = " ".join(tips["video_import_diagnostics"]).lower()
    assert all(term in diagnostics for term in ("show", "copy", "clipboard"))
    clear = " ".join(tips["video_timeline_clear"]).lower()
    assert "undo" in clear and "source" in clear
    preview_audio = " ".join(tips["video_preview_audio"]).lower()
    assert all(term in preview_audio for term in ("preview", "export", "mute", "volume"))
    presets = " ".join(tips["video_export_presets"]).lower()
    assert all(term in presets for term in ("apply", "format", "fps", "save", "delete"))
    export = " ".join(tips["video_export"]).lower()
    assert "preview audio" in export and "mp4" in export and "gif" in export


def test_video_dynamic_import_details_are_appended_without_mode_fallback(app):
    active_mode = ["Normal"]
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = VideoToolDialog(tooltip_mgr=manager)
    builder._project.timer.stop()
    builder._set_import_status(
        "Import needs review",
        detail="Decoder diagnostic: no supported video stream was selected.",
        tone="warning",
    )
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        with patch.object(QToolTip, "showText") as show:
            for mode in MODES:
                active_mode[0] = mode
                manager._last_shown_key = None
                manager._cycle["video_import_status"] = 0
                assert manager.eventFilter(builder._import_status_lbl, event)
                text = show.call_args.args[1]
                assert _MODE_TIPS[mode][0]["video_import_status"][0] in text
                assert "Decoder diagnostic: no supported video stream was selected." in text
                assert builder._import_status_lbl.accessibleDescription() == (
                    "Decoder diagnostic: no supported video stream was selected."
                )
    finally:
        with patch.object(builder._project, "allow_close", return_value=True):
            builder.close()
        sip.delete(builder)
        app.processEvents()


def test_video_seconds_tooltips_preserve_frame_rounding_and_timestamp_semantics():
    tips = _MODE_TIPS["Normal"][0]
    assert all(
        any("half-frame" in text and "forward" in text for text in tips[key])
        for key in ("video_trim_start_seconds", "video_trim_end_seconds",
                    "video_playhead_seconds")
    )
    assert "not the exclusive clip duration" in tips["video_trim_end_seconds"][0]
    assert "not source-media time" in tips["video_playhead_seconds"][1]
