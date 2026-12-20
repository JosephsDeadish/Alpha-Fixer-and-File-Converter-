from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from src.core.settings_manager import SettingsManager
from src.ui.converter_tool import ConverterTab
from src.ui.gif_builder import GifBuilderDialog
from src.ui.history_tab import HistoryTab
from src.ui.selective_alpha_tool import SelectiveAlphaTool
from src.ui.video_tool import VideoToolDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(app, tmp_path):
    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "settings.ini"),
    ):
        manager = SettingsManager()
    yield manager
    manager.sync()
    sip.delete(manager._qs)


@pytest.mark.parametrize(
    "factory",
    [
        lambda settings: ConverterTab(settings),
        lambda settings: SelectiveAlphaTool(),
        lambda settings: VideoToolDialog(),
        lambda settings: GifBuilderDialog(),
        lambda settings: HistoryTab(settings),
    ],
    ids=["converter", "alpha-painter", "video-builder", "gif-builder", "history"],
)
def test_idle_guidance_and_capability_banners_are_not_visible(app, settings, factory):
    widget = factory(settings)
    try:
        for name in ("_capability_lbl", "_session_status_lbl", "_next_step_lbl"):
            label = getattr(widget, name)
            assert label.isHidden()
            assert not label.text().strip()
        assert widget.get_status_bar_text() == ""
    finally:
        widget.close()
        sip.delete(widget)


@pytest.mark.parametrize("factory", [VideoToolDialog, GifBuilderDialog], ids=["video", "gif"])
def test_builder_import_feedback_only_shows_real_import_notices(app, factory):
    widget = factory()
    try:
        assert widget._import_status_lbl.isHidden()
        assert not widget._import_status_lbl.text()

        widget._set_import_status("2 failed, 1 recovered", detail="Decode failure", tone="error")
        assert not widget._import_status_lbl.isHidden()
        assert "2 failed" in widget._import_status_lbl.text()
        assert widget._import_status_lbl.toolTip() == "Decode failure"

        widget._set_import_status("Ready: add media", tone="neutral")
        assert widget._import_status_lbl.isHidden()
        assert not widget._import_status_lbl.text()
    finally:
        if isinstance(widget, GifBuilderDialog):
            widget._clear_all()
        widget.close()
        sip.delete(widget)


def test_converter_preserves_actionable_format_warning_without_ready_prefix(app, settings):
    widget = ConverterTab(settings)
    try:
        widget._dds_compression_available = False
        index = next(
            i for i in range(widget._fmt_combo.count())
            if widget._fmt_combo.itemData(i)[0] == "DDS"
        )
        widget._fmt_combo.setCurrentIndex(index)
        widget._on_format_changed(index)
        assert "Ready" not in widget._status_lbl.text()
        assert "need ImageMagick/wand" in widget._status_lbl.text()
    finally:
        widget._preview_debounce.stop()
        widget._stop_preview_loader()
        widget.close()
        sip.delete(widget)
