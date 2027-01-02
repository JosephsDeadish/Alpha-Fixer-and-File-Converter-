import threading
import subprocess
import time
from unittest.mock import Mock, call, patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.core.texture_atlas_asset_library import create_asset
from src.ui.alpha_tool import AlphaFixerTab
from src.ui.converter_tool import ConverterTab
from src.ui.gif_builder import GifBuilderDialog, _SUPPORTED_EXTS
from src.ui.shared_asset_browser import _FilePreview, _PreviewSignals
from src.ui.texture_atlas_builder import TextureAtlasBuilder
from src.ui.tooltip_manager import TooltipManager
from src.ui.video_tool import VideoToolDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.core.settings_manager._settings_ini_path",
        lambda: str(tmp_path / "settings.ini"),
    )
    result = SettingsManager()
    try:
        yield result
    finally:
        result.sync()
        sip.delete(result._qs)


class _FakeBrowser:
    selected = []
    asset = None
    options = None

    def __init__(self, settings, **options):
        self.settings = settings
        type(self).options = options

    def exec(self):
        return True

    def selected_paths(self):
        return list(type(self).selected)

    def selected_asset(self):
        return type(self).asset


def _register_browser_tooltip(
        widget, button, settings, key="asset_browser_controls"):
    manager = TooltipManager(settings)
    widget.register_tooltips(manager)
    accessible_name = button.accessibleName()
    assert accessible_name
    assert manager._widget_keys[id(button)] == key
    event = QHelpEvent(
        QEvent.Type.ToolTip, QPoint(0, 0), QPoint(0, 0),
    )
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        settings.set("tooltip_mode", mode)
        assert button.accessibleName() == accessible_name
        manager._cycle[key] = 0
        for expected_index in range(3):
            manager._last_shown_key = None
            assert manager._show_tip_for_key(button, event, key)
            assert manager._shown_idx[key] == expected_index


def test_gif_visual_browser_uses_existing_import_path_and_native_picker(
        app, settings, monkeypatch):
    selected = ["/tmp/selected-frame.png", "/tmp/selected-clip.mp4"]
    _FakeBrowser.selected = selected
    monkeypatch.setattr(
        "src.ui.shared_asset_browser.SharedAssetBrowserDialog", _FakeBrowser,
    )
    builder = GifBuilderDialog()
    imported = Mock()
    builder._add_paths = imported
    try:
        _register_browser_tooltip(builder, builder._btn_visual_browse, settings)
        builder._open_visual_browser()
        imported.assert_called_once_with(selected)
        assert _FakeBrowser.options["extensions"] == _SUPPORTED_EXTS
        assert _FakeBrowser.options["location_key"] == "gif_asset_browser_location"
        with patch.object(
            QFileDialog, "getOpenFileNames",
            return_value=(["/tmp/native-frame.png"], ""),
        ):
            builder._on_add_clicked()
        assert imported.call_args_list == [
            call(selected), call(["/tmp/native-frame.png"]),
        ]
    finally:
        sip.delete(builder)
        app.processEvents()


def test_video_visual_browser_routes_media_through_import_worker(
        app, settings, monkeypatch):
    selected = ["/tmp/clip.mp4", "/tmp/still.png", "/tmp/other.webm"]
    _FakeBrowser.selected = selected
    monkeypatch.setattr(
        "src.ui.shared_asset_browser.SharedAssetBrowserDialog", _FakeBrowser,
    )
    builder = VideoToolDialog()
    import_media = Mock()
    load_images = Mock()
    builder._start_media_import = import_media
    builder._load_image_paths = load_images
    try:
        _register_browser_tooltip(builder, builder._btn_visual_browse, settings)
        builder._open_visual_browser()
        import_media.assert_called_once_with(selected, 0, video_only=False)
        load_images.assert_not_called()
        assert _FakeBrowser.options["location_key"] == "video_asset_browser_location"
        import_media.reset_mock()
        load_images.reset_mock()
        with patch.object(
            QFileDialog, "getOpenFileNames",
            side_effect=(
                (["/tmp/native-clip.mp4"], ""),
                (["/tmp/native-still.png"], ""),
            ),
        ):
            builder._add_video()
            builder._add_images()
        import_media.assert_called_once_with(["/tmp/native-clip.mp4"], 0, video_only=True)
        load_images.assert_called_once_with(
            ["/tmp/native-still.png"], insert_row=0,
        )
    finally:
        sip.delete(builder)
        app.processEvents()


def test_video_preview_worker_includes_bounded_media_metadata(app, tmp_path):
    path = str(tmp_path / "preview.mp4")
    results = []
    signals = _PreviewSignals()
    signals.finished.connect(lambda *args: results.append(args))
    worker = _FilePreview(7, path, threading.Event(), signals)
    details = {
        "duration": 2.5,
        "width": 640,
        "height": 360,
        "fps": 24.0,
        "video_codec": "h264",
        "audio_codec": "aac",
        "format_name": "mov,mp4",
    }

    with patch("src.ui.video_tool._probe_media_details", return_value=details) as probe:
        worker.run()

    probe.assert_called_once_with(path, timeout=8)
    assert len(results) == 1
    assert results[0][0:2] == (7, path)
    assert "640 × 360 at 24.00 fps" in results[0][4]
    assert "audio: aac" in results[0][4]


def test_real_video_frame_is_rendered_in_thumbnail_and_preview(app, tmp_path):
    from src.ui.drop_list import _ThumbRunnable, _ThumbSignals
    from src.ui.video_tool import _get_ffmpeg_exe

    executable = _get_ffmpeg_exe()
    if not executable:
        pytest.skip("ffmpeg unavailable")
    still = tmp_path / "frame.png"
    clip = tmp_path / "clip.mp4"
    with Image.new("RGB", (40, 24), (210, 35, 40)) as image:
        image.save(still)
    subprocess.run(
        [executable, "-v", "error", "-loop", "1", "-i", str(still),
         "-t", "0.2", "-c:v", "mpeg4", "-threads", "1", str(clip)],
        check=True, timeout=15, capture_output=True,
    )
    thumbs, previews = [], []
    thumb_signals = _ThumbSignals()
    thumb_signals.loaded.connect(lambda _path, image: thumbs.append(image))
    preview_signals = _PreviewSignals()
    preview_signals.finished.connect(lambda *args: previews.append(args))
    _ThumbRunnable(str(clip), thumb_signals, threading.Event()).run()
    _FilePreview(1, str(clip), threading.Event(), preview_signals).run()
    assert len(thumbs) == 1
    assert thumbs[0].pixelColor(28, 28).red() > 150
    assert len(previews) == 1
    assert not previews[0][2].isNull()
    assert previews[0][2].pixelColor(10, 10).red() > 150


def test_video_frame_decoder_kills_process_on_cancel(app, monkeypatch, tmp_path):
    from src.ui.drop_list import _open_video_thumbnail

    started = threading.Event()
    cancel = threading.Event()

    class Process:
        returncode = None

        def communicate(self, timeout=None):
            if self.returncode is not None:
                return b"", b""
            started.set()
            time.sleep(0.01)
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    process = Process()
    monkeypatch.setattr("src.ui.video_tool._get_ffmpeg_exe", lambda: "ffmpeg")
    popen = Mock(return_value=process)
    monkeypatch.setattr("src.ui.drop_list.subprocess.Popen", popen)
    errors = []

    def run():
        try:
            _open_video_thumbnail(str(tmp_path / "video.mp4"), 56, cancel)
        except ValueError as exc:
            errors.append(str(exc))

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(2)
    cancel.set()
    worker.join(2)
    assert not worker.is_alive()
    assert process.returncode == -9
    assert errors == ["Video preview cancelled"]
    assert popen.call_args.args[0][3:5] == ["-protocol_whitelist", "file,pipe"]


def test_image_preview_worker_preserves_transparency_metadata(app, tmp_path):
    path = str(tmp_path / "transparent.png")
    with Image.new("RGBA", (16, 12), (30, 80, 120, 0)) as image:
        image.save(path)
    results = []
    signals = _PreviewSignals()
    signals.finished.connect(lambda *args: results.append(args))

    _FilePreview(3, path, threading.Event(), signals).run()

    assert len(results) == 1
    image, dimensions = results[0][2:4]
    assert dimensions == (16, 12, True)
    assert image.hasAlphaChannel()
    assert image.pixelColor(0, 0).alpha() == 0


def test_alpha_and_converter_browser_locations_are_independent(
        app, settings, monkeypatch):
    _FakeBrowser.selected = []
    monkeypatch.setattr(
        "src.ui.shared_asset_browser.SharedAssetBrowserDialog", _FakeBrowser,
    )
    alpha = AlphaFixerTab(PresetManager(settings), settings)
    converter = ConverterTab(settings)
    try:
        alpha._open_asset_browser()
        assert _FakeBrowser.options["location_key"] == "alpha_asset_browser_location"
        converter._open_asset_browser()
        assert _FakeBrowser.options["location_key"] == (
            "converter_asset_browser_location"
        )
    finally:
        sip.delete(alpha)
        sip.delete(converter)
        app.processEvents()


def test_atlas_visual_and_native_batch_pickers_share_replacement_path(
        app, settings, monkeypatch):
    selected = ["/tmp/hat.png"]
    _FakeBrowser.selected = selected
    monkeypatch.setattr(
        "src.ui.shared_asset_browser.SharedAssetBrowserDialog", _FakeBrowser,
    )
    builder = TextureAtlasBuilder(settings)
    builder._require_image = lambda: True
    builder._regions = [{"name": "hat", "locked": False}]
    replace_paths = Mock()
    builder._replace_batch_paths = replace_paths
    try:
        _register_browser_tooltip(
            builder, builder._btn_visual_replace_batch, settings,
        )
        builder._replace_batch_visually()
        replace_paths.assert_called_once_with(selected)
        assert _FakeBrowser.options["location_key"] == (
            "atlas_replacement_browser_location"
        )

        replace_paths.reset_mock()
        with patch.object(
            QFileDialog, "getOpenFileNames",
            return_value=(["/tmp/hat-native.png"], ""),
        ):
            builder._replace_batch()
        replace_paths.assert_called_once_with(["/tmp/hat-native.png"])
    finally:
        sip.delete(builder)
        app.processEvents()


def test_atlas_catalog_browser_reviews_selection_before_applying(
        app, settings, monkeypatch):
    asset = create_asset("brush", "Soft brush", {"size": 12})
    _FakeBrowser.asset = asset
    _FakeBrowser.selected = []
    monkeypatch.setattr(
        "src.ui.shared_asset_browser.SharedAssetBrowserDialog", _FakeBrowser,
    )
    builder = TextureAtlasBuilder(settings)
    builder._asset_library["assets"] = [asset]
    builder._refresh_asset_library()
    builder._asset_search.setText("hidden by filter")
    assert builder._asset_list.count() == 0
    apply_asset = Mock()
    builder._apply_library_asset = apply_asset
    answers = iter((
        QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    ))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: next(answers),
    )
    try:
        _register_browser_tooltip(
            builder, builder._btn_asset_browse, settings,
            key="atlas_asset_library",
        )
        builder._browse_library_assets()
        apply_asset.assert_not_called()
        assert _FakeBrowser.options["catalog_assets"] == [asset]
        assert _FakeBrowser.options["location_key"] == "atlas_asset_browser_location"

        builder._browse_library_assets()
        apply_asset.assert_called_once_with()
        assert builder._selected_library_asset()["id"] == asset["id"]
    finally:
        _FakeBrowser.asset = None
        sip.delete(builder)
        app.processEvents()


def test_atlas_import_and_export_dialogs_remember_location_and_filename(
        app, settings, monkeypatch, tmp_path):
    builder = TextureAtlasBuilder(settings)
    settings.set("atlas_asset_dialog_directory", str(tmp_path))
    imported_path = str(tmp_path / "portrait.atlas-asset.json")
    import_path = Mock()
    builder._import_library_asset_path = import_path
    open_dialog = Mock(return_value=(imported_path, "Atlas assets"))
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", open_dialog,
    )
    asset = create_asset("fabric", "Midnight weave", {"mapping": {}})
    builder._selected_library_asset = lambda: asset
    exported_path = str(tmp_path / "Midnight weave.atlas-asset.json")
    save_path = Mock()

    def get_save_file_name(*args):
        save_path(*args)
        return exported_path, "Atlas asset"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", get_save_file_name)
    monkeypatch.setattr(
        "src.ui.texture_atlas_builder.save_asset_export", Mock(),
    )
    try:
        builder._import_library_asset()
        import_path.assert_called_once_with(imported_path)
        assert open_dialog.call_args.args[2] == str(tmp_path)
        assert settings.get("atlas_asset_dialog_directory") == str(tmp_path)

        builder._export_library_asset()
        assert save_path.call_args.args[2] == exported_path
        from src.ui.texture_atlas_builder import save_asset_export

        save_asset_export.assert_called_once_with(exported_path, asset)
        assert settings.get("atlas_asset_dialog_directory") == str(tmp_path)
    finally:
        sip.delete(builder)
        app.processEvents()
