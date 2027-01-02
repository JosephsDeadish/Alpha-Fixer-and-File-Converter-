"""GIF Builder's registered tooltip inventory and runtime variants."""

from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.ui.gif_builder import GifBuilderDialog, _GifStreamPickerDialog
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


MODES = ("Normal", "Beginner", "No Filter 🤬")
CONTROLS = {
    "_capability_lbl": "runtime_capability",
    "_btn_add": "gif_media_add",
    "_btn_visual_browse": "asset_browser_controls",
    "_btn_remove": "gif_frame_list",
    "_btn_clear": "gif_frame_list",
    "_btn_duplicate": "gif_duplicate_frames",
    "_btn_reverse": "gif_reverse_frames",
    "_btn_ping_pong": "gif_ping_pong_frames",
    "_onion_check": "gif_onion_skin",
    "_format_combo": "gif_output_format",
    "_btn_sprite_slice": "gif_sprite_slice",
    "_btn_sprite_export": "gif_sprite_export",
    "_frame_list": "gif_frame_list",
    "_btn_move_frame_up": "timeline_move_earlier",
    "_btn_move_frame_down": "timeline_move_later",
    "_optimize_check": "gif_export_settings",
    "_pf_check": "gif_frame_delay",
    "_pf_slider": "gif_frame_delay",
    "_delay_slider": "gif_frame_delay",
    "_loop_slider": "gif_export_settings",
    "_width_slider": "gif_export_settings",
    "_height_slider": "gif_export_settings",
    "_preview_lbl": "gif_preview",
    "_scrubber": "gif_preview",
    "_btn_rewind": "gif_preview",
    "_btn_play": "gif_preview",
    "_btn_export": "gif_export",
    "_frame_diag_lbl": "gif_frame_diagnostics",
    "_import_status_lbl": "gif_import_status",
    "_import_detail_box": "gif_import_status",
    "_import_detail_toggle_btn": "gif_import_details_toggle",
    "_import_copy_btn": "gif_import_details_copy",
}
STREAM_CONTROLS = {
    "_video_combo": "gif_stream_selection",
    "_audio_combo": "gif_stream_selection",
}
PROJECT_CONTROLS = {
    "save_button": "project_save",
    "open_button": "project_open",
    "recover_button": "project_recover",
}
CONTROL_CONTEXTS = {
    "_optimize_check": "Optimize GIF palette for smaller files; this can slow export and does not apply to WebP or APNG.",
    "_loop_slider": "Set playback behavior: Once plays a single time, 0 loops forever, and a positive count repeats after the first play.",
    "_width_slider": "Set the maximum exported GIF width in pixels; 0 leaves width unbounded and aspect ratio is preserved.",
    "_height_slider": "Set the maximum exported GIF height in pixels; 0 leaves height unbounded and aspect ratio is preserved.",
    "_preview_lbl": "Displays the assembled animation preview.",
    "_scrubber": "Drag to select the GIF preview frame without changing timeline order.",
    "_btn_rewind": "Return the GIF preview to its first frame.",
    "_btn_play": "Toggle GIF preview playback; Space also starts or pauses playback.",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_registered_controls_and_stream_picker_resolve_all_runtime_variants(app):
    active_mode = "Normal"
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = GifBuilderDialog(tooltip_mgr=manager)
    builder._project.timer.stop()
    picker = _GifStreamPickerDialog("source.mp4", {}, builder)
    widgets = {
        **{getattr(builder, name): key for name, key in CONTROLS.items()},
        **{getattr(picker, name): key for name, key in STREAM_CONTROLS.items()},
        **{getattr(builder._project, name): key for name, key in PROJECT_CONTROLS.items()},
        **{
            builder._splitter.handle(index): "workspace_splitter"
            for index in range(1, builder._splitter.count())
        },
    }
    try:
        assert manager._widget_keys == {id(widget): key for widget, key in widgets.items()}
        event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
        with patch.object(QToolTip, "showText") as show:
            for active_mode in MODES:
                for widget, key in widgets.items():
                    variants = _MODE_TIPS[active_mode][0][key]
                    assert len(variants) >= 2
                    assert all(isinstance(tip, str) and tip.strip() for tip in variants)
                    assert widget.accessibleDescription()
                    if widget is builder._import_detail_box:
                        assert widget.accessibleName() == "GIF import diagnostics"
                    context = next(
                        (text for name, text in CONTROL_CONTEXTS.items()
                         if getattr(builder, name) is widget),
                        "",
                    )
                    assert widget.toolTip() == context
                    if context:
                        assert widget.accessibleDescription() == context
                    for index, variant in enumerate(variants):
                        manager._last_shown_key = key
                        manager._shown_idx[key] = index
                        assert manager.eventFilter(widget, event)
                        expected = f"{variant}\n\n{context}" if context else variant
                        assert show.call_args.args[1] == expected
            active_mode = "Off"
            show.reset_mock()
            for widget in widgets:
                assert manager.eventFilter(widget, event)
                assert widget.accessibleDescription()
            show.assert_not_called()
    finally:
        picker.close()
        sip.delete(picker)
        with patch.object(builder._project, "allow_close", return_value=True):
            builder.close()
        sip.delete(builder)
        app.processEvents()


@pytest.mark.parametrize("mode", MODES)
def test_gif_help_describes_current_timing_stream_and_export_behavior(mode):
    tips = _MODE_TIPS[mode][0]
    delay = " ".join(tips["gif_frame_delay"]).lower()
    assert all(term in delay for term in ("global", "override", "video", "gif", "webp"))
    assert "clear" in delay
    assert "global slider for all frames" not in delay
    stream = " ".join(tips["gif_stream_selection"]).lower()
    assert all(term in stream for term in ("auto", "video", "audio", "silent", "use selected streams", "cancel"))
    assert "reload" not in stream
    export_settings = " ".join(tips["gif_export_settings"]).lower()
    assert all(term in export_settings for term in ("0", "maximum", "unbounded", "enlarged", "optimize"))
    assert "additional times after the first play" in export_settings
    assert "once" in export_settings and "without repeats" in export_settings
    assert "webp" in export_settings and "apng" in export_settings
    export = " ".join(tips["gif_export"]).lower()
    assert "default" in export and "ctrl+s" in export
    assert "128" in export and "transparent" in export
    preview = " ".join(tips["gif_preview"]).lower()
    assert "resize" in preview and "export" in preview
    assert "resize choices" not in preview
    assert "it'll jitter in the exported gif too" not in preview


def test_gif_import_diagnostics_cycle_by_mode_and_keep_runtime_detail(app):
    active_mode = ["Normal"]
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: (
        active_mode[0] if key == "tooltip_mode" else default
    )
    manager = TooltipManager(settings)
    builder = GifBuilderDialog(tooltip_mgr=manager)
    builder._project.timer.stop()
    detail = "decoder report: source.mkv video stream 2 could not be read"
    builder._set_import_status(
        "Import summary: one source failed", detail=detail, tone="warning"
    )
    status = builder._import_status_lbl
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        for key in ("gif_import_status", "gif_import_details_toggle",
                    "gif_import_details_copy"):
            mode_variants = [_MODE_TIPS[mode][0][key] for mode in MODES]
            assert all(len(variants) >= 2 and len(set(variants)) == len(variants)
                       for variants in mode_variants)
            assert len({tuple(variants) for variants in mode_variants}) == len(MODES)
        assert any(
            "shit" in text.lower()
            for text in _MODE_TIPS["No Filter 🤬"][0]["gif_import_status"]
        )

        with patch.object(QToolTip, "showText") as show:
            for mode in MODES:
                active_mode[0] = mode
                manager._last_shown_key = None
                manager._cycle["gif_import_status"] = 0
                assert manager.eventFilter(status, event)
                shown = show.call_args.args[1]
                assert _MODE_TIPS[mode][0]["gif_import_status"][0] in shown
                assert detail in shown
            active_mode[0] = "Off"
            show.reset_mock()
            assert manager.eventFilter(status, event)
            show.assert_not_called()
        assert status.accessibleDescription()
    finally:
        with patch.object(builder._project, "allow_close", return_value=True):
            builder.close()
        sip.delete(builder)
        app.processEvents()
