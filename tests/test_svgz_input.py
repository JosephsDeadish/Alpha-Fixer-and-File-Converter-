import gzip
import base64
import io
import os
import subprocess
import sys
import threading
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from src.core import alpha_processor, file_converter as converter
from src.core.worker import AlphaWorker, ConverterWorker
from src.ui import gif_builder, video_tool
from src.ui.drop_list import _ThumbRunnable, _ThumbSignals
from src.ui.history_tab import _load_thumb
from src.ui.main_window import MainWindow


SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8">'
       b'<rect width="6" height="8" fill="red"/></svg>')


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["svgz-test", "-platform", "offscreen"])


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "art.SVGZ"
    path.write_bytes(gzip.compress(SVG))
    return path


def assert_pixels(image):
    assert image.size == (12, 8)
    assert image.getpixel((2, 2)) == (255, 0, 0, 255)
    assert image.getpixel((10, 2))[3] == 0


def test_load_preview_conversion_and_collection(app, source, tmp_path):
    original = source.read_bytes()
    assert ".svgz" in alpha_processor.SUPPORTED_READ
    assert ".svgz" not in alpha_processor.SUPPORTED_WRITE
    assert str(source) in alpha_processor.collect_files([str(tmp_path)])
    for load in (alpha_processor.load_image, converter._open_image,
                 lambda path: converter._open_image_for_preview(path, 64)):
        with load(str(source)) as image:
            assert_pixels(image)
    for extension, fmt in ((".png", "PNG"), (".tiff", "TIFF"), (".gif", "GIF")):
        target = tmp_path / ("converted" + extension)
        converter.convert_file(str(source), str(target), fmt)
        with Image.open(target) as image:
            with image.convert("RGBA") as rgba:
                assert_pixels(rgba)
    assert source.read_bytes() == original
    with pytest.raises(ValueError, match="cannot be overwritten"):
        converter.convert_file(str(source), str(source), "PNG")
    assert source.read_bytes() == original


@pytest.mark.parametrize("data", [
    b"not gzip", gzip.compress(SVG)[:-1], gzip.compress(SVG) + b"trailing",
    gzip.compress(SVG) + gzip.compress(b""), gzip.compress(gzip.compress(SVG)),
    gzip.compress(SVG)[:-8] + b"\x00" * 8,
])
def test_invalid_streams_rejected_before_renderer(app, tmp_path, monkeypatch, data):
    source = tmp_path / "bad.svgz"
    source.write_bytes(data)
    monkeypatch.setattr(converter, "_load_svg_via_qt",
                        lambda *args: pytest.fail("renderer received invalid gzip"))
    with pytest.raises(ValueError):
        converter._load_svg(str(source))


def test_gzip_limits_and_disguised_svg(app, source, tmp_path, monkeypatch):
    monkeypatch.setattr(converter, "SVGZ_MAX_COMPRESSED_BYTES", 20)
    with pytest.raises(ValueError, match="compressed data"):
        converter._load_svg(str(source))
    monkeypatch.setattr(converter, "SVGZ_MAX_COMPRESSED_BYTES", 1024)
    monkeypatch.setattr(converter, "SVGZ_MAX_DECOMPRESSED_BYTES", 20)
    disguised = tmp_path / "disguised.svg"
    disguised.write_bytes(gzip.compress(SVG))
    with pytest.raises(ValueError, match="decompressed data"):
        converter._load_svg(str(disguised))
    disguised.write_bytes(gzip.compress(b"x" * 100000))
    with pytest.raises(ValueError, match="decompressed data"):
        converter._load_svg(str(disguised))


def test_gzip_exact_limits_are_accepted(app, source, monkeypatch):
    monkeypatch.setattr(converter, "SVGZ_MAX_COMPRESSED_BYTES", len(source.read_bytes()))
    monkeypatch.setattr(converter, "SVGZ_MAX_DECOMPRESSED_BYTES", len(SVG))
    with converter._load_svg(str(source)) as image:
        assert_pixels(image)


def test_builders_use_bounded_svgz_rasterization(app, source, tmp_path):
    assert ".svgz" in gif_builder._SUPPORTED_EXTS
    assert ".svgz" in video_tool._IMAGE_EXTS
    frames = gif_builder._load_pillow_rgba(str(source))
    try:
        assert len(frames) == 1
        assert_pixels(frames[0])
    finally:
        for frame in frames:
            frame.close()
    with pytest.raises(gif_builder._PillowDecodePixelLimitExceeded):
        gif_builder._load_pillow_rgba(str(source), pixel_limit=1)
    clip = video_tool._load_image_as_clip(str(source))
    assert clip is not None
    try:
        with clip.get_frame(0) as frame:
            assert_pixels(frame)
    finally:
        clip.close()
    bad = tmp_path / "bad.svgz"
    bad.write_bytes(gzip.compress(SVG)[:-1])
    with pytest.raises(ValueError):
        gif_builder._load_pillow_rgba(str(bad))
    assert video_tool._load_image_as_clip(str(bad)) is None


def test_builders_reject_before_surface_and_preview_is_scaled(app, tmp_path):
    from PyQt6.QtGui import QImage

    source = tmp_path / "large.svgz"
    source.write_bytes(gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="1000">'
        b'<rect width="2000" height="1000" fill="red"/></svg>'))
    with patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        surface.Format = QImage.Format
        with pytest.raises(gif_builder._PillowDecodePixelLimitExceeded):
            gif_builder._load_pillow_rgba(str(source), pixel_limit=100)
        with pytest.raises(video_tool._ImageImportPixelLimitError):
            video_tool._load_image_as_clip(str(source), pixel_limit=100)
        surface.assert_not_called()
        with converter._open_image_for_preview(str(source), 80) as preview:
            assert preview.size == (80, 40)
        assert surface.call_args.args[:2] == (80, 40)
    with patch.object(Image, "MAX_IMAGE_PIXELS", 100), \
            patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        with pytest.raises(Image.DecompressionBombError):
            converter._open_image_for_preview(str(source), 80)
        surface.assert_not_called()


def test_comparison_previews_reject_before_allocating_large_surface(app, tmp_path):
    from PyQt6.QtGui import QImage
    from src.ui.alpha_tool import _AlphaPreviewLoader
    from src.ui.preview_pane import _ConverterPreviewLoader

    source = tmp_path / "large.svgz"
    source.write_bytes(gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="3000" height="2000"/>'))
    loaders = [_AlphaPreviewLoader(str(source)),
               _ConverterPreviewLoader(str(source), "PNG", 90)]
    with patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        for loader in loaders:
            failures = []
            loader.failed.connect(failures.append)
            loader.run()
            assert failures and "pixel limit" in failures[0]
        surface.assert_not_called()
    source.write_bytes(gzip.compress(SVG))
    loader = _ConverterPreviewLoader(str(source), "PNG", 90, resize=(3000, 2000))
    failures = []
    loader.failed.connect(failures.append)
    with patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        loader.run()
        assert failures and "pixel limit" in failures[0]
        surface.assert_not_called()


def test_compressed_input_does_not_fall_back_to_path_based_renderers(source, monkeypatch):
    monkeypatch.setattr(converter, "_has_qt_svg", lambda: False)
    monkeypatch.setattr(converter, "_has_cairosvg",
                        lambda: pytest.fail("unbounded fallback probed"))
    with pytest.raises(ImportError, match="QtSvg"):
        converter._load_svg(str(source))


def test_gif_builder_picker_includes_svgz(app, monkeypatch):
    class Picker:
        def _editing_busy(self):
            return False

    calls = []
    monkeypatch.setattr(gif_builder.QFileDialog, "getOpenFileNames",
                        lambda *args: (calls.append(args) or ([], "")))
    gif_builder.GifBuilderDialog._on_add_clicked(Picker())
    assert "*.svgz" in calls[0][3]
    assert "*.svg " not in calls[0][3]
    assert ".svg" not in gif_builder._SUPPORTED_EXTS


def test_gif_builder_rejects_plain_svg_before_rendering(app, tmp_path):
    source = tmp_path / "large.svg"
    source.write_bytes(b'<svg width="2000" height="1000"/>')
    with patch.object(converter, "_load_svg", side_effect=AssertionError("rendered")):
        with pytest.raises(ValueError, match="Plain SVG is not supported"):
            gif_builder._load_pillow_rgba(str(source), pixel_limit=1)


def test_alpha_worker_preserves_source_and_batch_collisions(app, source, tmp_path):
    original = source.read_bytes()
    worker = AlphaWorker([str(source)], overwrite=True)
    outputs = []
    worker.output_manifest.connect(outputs.append)
    worker.run()
    assert source.read_bytes() == original
    assert outputs == [{str(source): str(tmp_path / "art.png")}]
    with Image.open(tmp_path / "art.png") as image:
        assert_pixels(image)

    sibling = tmp_path / "art.png"
    sibling_bytes = sibling.read_bytes()
    worker = AlphaWorker([str(source), str(sibling)], overwrite=True)
    results = []
    worker.file_done.connect(lambda *args: results.append(args))
    worker.run()
    assert not results[0][1] and "collision" in results[0][2]
    assert source.read_bytes() == original
    assert sibling.read_bytes() == sibling_bytes


def test_conversion_worker_preserves_source_on_symlink_collision(app, source, tmp_path):
    original = source.read_bytes()
    os.symlink(source, tmp_path / "art.png")
    worker = ConverterWorker([str(source)], "PNG", ".png")
    results = []
    worker.file_done.connect(lambda *args: results.append(args))
    worker.run()
    assert not results[0][1]
    assert source.read_bytes() == original


@pytest.mark.parametrize("workflow", ["alpha", "converter", "direct"])
def test_existing_destination_is_never_replaced(app, source, tmp_path, workflow):
    destination = tmp_path / "art.png"
    destination.write_bytes(b"existing destination")
    original = source.read_bytes()
    if workflow == "direct":
        with pytest.raises(FileExistsError):
            converter.convert_file(str(source), str(destination), "PNG")
    else:
        worker = (AlphaWorker([str(source)], overwrite=True, backup_dir=str(tmp_path / "backup"))
                  if workflow == "alpha"
                  else ConverterWorker([str(source)], "PNG", ".png"))
        results = []
        worker.file_done.connect(lambda *args: results.append(args))
        worker.run()
        assert len(results) == 1 and not results[0][1]
    assert destination.read_bytes() == b"existing destination"
    assert source.read_bytes() == original
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_destination_created_during_processing_is_not_replaced(app, source, tmp_path):
    from src.core import atomic_output

    destination = tmp_path / "art.png"
    real_link = os.link

    def create_before_publish(staged, output):
        destination.write_bytes(b"created concurrently")
        real_link(staged, output)

    with patch.object(atomic_output.os, "link", side_effect=create_before_publish):
        with pytest.raises(FileExistsError):
            converter.convert_file(str(source), str(destination), "PNG")
    assert destination.read_bytes() == b"created concurrently"
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_compressed_svg_named_svg_is_bounded_and_preserved(app, tmp_path):
    source = tmp_path / "vector.svg"
    original = gzip.compress(SVG)
    source.write_bytes(original)
    worker = AlphaWorker([str(source)], overwrite=True)
    worker.run()
    with Image.open(tmp_path / "vector.png") as image:
        assert_pixels(image)
    with pytest.raises(ValueError, match="cannot be overwritten"):
        converter.convert_file(str(source), str(source), "SVG")
    assert source.read_bytes() == original


def test_embedded_image_rejected_before_renderer_but_plain_svg_unchanged(app, tmp_path):
    with Image.new("RGBA", (2, 2), (10, 100, 230, 255)) as image:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue())
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2">'
           b'<image width="2" height="2" href="data:image/png;base64,'
           + encoded + b'"/></svg>')
    plain, compressed = tmp_path / "image.svg", tmp_path / "image.svgz"
    plain.write_bytes(svg)
    compressed.write_bytes(gzip.compress(svg))
    with converter._load_svg(str(plain)) as one:
        assert one.getpixel((0, 0)) == (10, 100, 230, 255)
    with patch.object(converter, "_has_qt_svg", side_effect=AssertionError("renderer reached")):
        with pytest.raises(ValueError, match="external resources"):
            converter._load_svg(str(compressed))


@pytest.mark.parametrize("attribute,media_type", [
    ("href", "png"),
    ("xlink:href", "jpeg"),
    ("href", "gif"),
    ("xlink:href", "webp"),
])
def test_embedded_rasters_never_reach_qt(app, tmp_path, attribute, media_type):
    source = tmp_path / "embedded.svgz"
    payload = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x7f\xff\xff\xff" * 2)
    source.write_bytes(gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" width="1" height="1">'
        + b'<image ' + attribute.encode() + b'="data:image/' + media_type.encode()
        + b';base64,' + payload + b'"/></svg>'))
    with patch.object(converter, "_has_qt_svg", side_effect=AssertionError("renderer reached")):
        with pytest.raises(ValueError, match="external resources"):
            converter._load_svg(str(source))


def test_unterminated_css_urls_are_rejected_in_bounded_time():
    xml = (b'<svg xmlns="http://www.w3.org/2000/svg"><style>'
           + b'url(' * 100000 + b'</style></svg>')
    script = (
        "import sys; from src.core.file_converter import _validate_svgz_resources; "
        "data=sys.stdin.buffer.read();\n"
        "try: _validate_svgz_resources(data)\n"
        "except ValueError: sys.exit(0)\n"
        "sys.exit(1)"
    )
    subprocess.run([sys.executable, "-c", script], input=xml, check=True, timeout=5)


def test_internal_css_fragment_still_renders(app, tmp_path):
    source = tmp_path / "gradient.svgz"
    source.write_bytes(gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2">'
        b'<defs><linearGradient id="g"><stop stop-color="red"/></linearGradient></defs>'
        b'<rect width="2" height="2" fill="url(#g)"/></svg>'))
    with converter._load_svg(str(source)) as image:
        assert image.getpixel((0, 0)) == (255, 0, 0, 255)


@pytest.mark.parametrize("body", [
    b'<image href="relative.png"/>',
    b'<image href="https://example.test/image.png"/>',
    b'<style>@import "external.css";</style>',
    b'<rect style="fill:url(file:///secret.svg#x)"/>',
    b'<rect style="fill:url(data:image/png;base64,AAAA)"/>',
    b'<image href="data:image/svg+xml;base64,AAAA"/>',
    b'<!DOCTYPE svg [<!ENTITY x "x">]>',
])
def test_external_resources_and_dtd_are_rejected(app, tmp_path, body):
    source = tmp_path / "external.svgz"
    if body.startswith(b"<!DOCTYPE"):
        svg = body + b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>'
    else:
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2">'
               + body + b'</svg>')
    source.write_bytes(gzip.compress(svg))
    with pytest.raises(ValueError, match="external resources"):
        converter._load_svg(str(source))


def test_settings_background_svgz_preview(app, source, tmp_path, monkeypatch):
    from PyQt6 import sip
    from src.core.settings_manager import SettingsManager
    from src.ui.settings_dialog import SettingsDialog, _background_file_filter

    monkeypatch.setattr("src.core.settings_manager._settings_ini_path",
                        lambda: str(tmp_path / "settings.ini"))
    settings = SettingsManager()
    dialog = SettingsDialog(settings)
    try:
        assert "*.svgz" in _background_file_filter()
        dialog._custom_bg_check.setChecked(True)
        dialog._custom_bg_path_edit.setText(str(source))
        app.processEvents()
        assert not dialog._custom_bg_preview.pixmap().isNull()
    finally:
        dialog.close()
        sip.delete(dialog)
        settings.sync()
        sip.delete(settings._qs)


def test_thumbnail_and_background_use_bounded_loader(app, source, tmp_path):
    signals = _ThumbSignals()
    loaded, failed = [], []
    signals.loaded.connect(lambda *args: loaded.append(args))
    signals.failed.connect(lambda *args: failed.append(args))
    _ThumbRunnable(str(source), signals, threading.Event()).run()
    assert len(loaded) == 1 and not loaded[0][1].isNull()
    assert not _load_thumb(str(source)).isNull()
    assert not MainWindow._pixmap_from_custom_background_image(None, str(source)).isNull()
    bad = tmp_path / "bad.svgz"
    bad.write_bytes(gzip.compress(SVG)[:-1])
    _ThumbRunnable(str(bad), signals, threading.Event()).run()
    assert failed
    assert _load_thumb(str(bad)).isNull()
    assert MainWindow._pixmap_from_custom_background_image(None, str(bad)).isNull()
