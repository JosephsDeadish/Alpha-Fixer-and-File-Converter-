import sys
import types
from unittest.mock import Mock, patch

import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from src.core import alpha_processor, file_converter as converter
from src.ui import video_tool


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["svg-test", "-platform", "offscreen"])


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "large.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="1000">'
        '<rect width="2000" height="1000" fill="red"/></svg>'
    )
    return path


def test_plain_svg_video_and_loaders_reject_before_surface(app, source):
    from PyQt6.QtGui import QImage

    with patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        for loader in (alpha_processor.load_image, converter._open_image):
            with pytest.raises(converter.SVGPixelLimitError, match="pixel limit"):
                loader(str(source), pixel_limit=100)
        with pytest.raises(video_tool._ImageImportPixelLimitError):
            video_tool._load_image_as_clip(str(source), pixel_limit=100)
        surface.assert_not_called()


def test_plain_svg_video_budget_boundary_and_zero(app, tmp_path):
    source = tmp_path / "small.svg"
    source.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"/>')
    with pytest.raises(video_tool._ImageImportPixelLimitError):
        video_tool._load_image_as_clip(str(source), pixel_limit=0)
    with pytest.raises(video_tool._ImageImportPixelLimitError):
        video_tool._load_image_as_clip(str(source), pixel_limit=95)
    clip = video_tool._load_image_as_clip(str(source), pixel_limit=96)
    assert clip is not None
    try:
        assert clip.frame_size == (12, 8)
        assert clip.decoded_pixel_count == 96
    finally:
        clip.close()


def test_plain_svg_explicit_scaling_precedes_surface_allocation(app, source):
    from PyQt6.QtGui import QImage

    with patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        surface.Format = QImage.Format
        with converter._load_svg(str(source), max_size=80) as preview:
            assert preview.size == (80, 40)
        assert surface.call_args.args[:2] == (80, 40)
    with patch.object(Image, "MAX_IMAGE_PIXELS", 100), \
            patch("PyQt6.QtGui.QImage", wraps=QImage) as surface:
        with pytest.raises(Image.DecompressionBombError):
            converter._load_svg(str(source), max_size=80)
        surface.assert_not_called()


def test_plain_svg_preview_preserves_unbounded_loading(app, tmp_path):
    source = tmp_path / "small.svg"
    source.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"/>')
    with converter._open_image_for_preview(str(source), 4) as image:
        assert image.size == (12, 8)


@pytest.mark.parametrize("backend", ["cairosvg", "svglib", "none"])
@pytest.mark.parametrize("limits", [
    {"pixel_limit": 0}, {"pixel_limit": 100}, {"max_size": 80},
    {"pixel_limit": 100, "max_size": 80},
])
def test_bounded_plain_svg_never_uses_optional_fallbacks(source, monkeypatch, backend, limits):
    monkeypatch.setattr(converter, "_has_qt_svg", lambda: False)
    monkeypatch.setattr(converter, "_has_cairosvg", lambda: backend == "cairosvg")
    monkeypatch.setattr(converter, "_has_svglib", lambda: backend == "svglib")
    render = Mock(side_effect=AssertionError("unbounded fallback rendered"))
    monkeypatch.setitem(sys.modules, "cairosvg", types.SimpleNamespace(svg2png=render))
    monkeypatch.setitem(sys.modules, "svglib", types.ModuleType("svglib"))
    monkeypatch.setitem(sys.modules, "svglib.svglib", types.SimpleNamespace(svg2rlg=render))
    monkeypatch.setitem(sys.modules, "reportlab", types.ModuleType("reportlab"))
    monkeypatch.setitem(sys.modules, "reportlab.graphics", types.SimpleNamespace(
        renderPM=types.SimpleNamespace(drawToString=render)))
    with pytest.raises(ImportError, match="Bounded SVG rendering requires.*QtSvg"):
        converter._load_svg(str(source), **limits)
    render.assert_not_called()


def test_plain_svg_bounded_callers_do_not_use_fallbacks(source, monkeypatch):
    monkeypatch.setattr(converter, "_has_qt_svg", lambda: False)
    monkeypatch.setattr(converter, "_has_cairosvg", lambda: pytest.fail("fallback probed"))
    for loader in (alpha_processor.load_image, converter._open_image):
        with pytest.raises(ImportError, match="Bounded SVG"):
            loader(str(source), pixel_limit=100)
    assert video_tool._load_image_as_clip(str(source), pixel_limit=100) is None


def test_plain_svg_unbounded_calls_keep_legacy_qt_signature(source, monkeypatch):
    monkeypatch.setattr(converter, "_has_qt_svg", lambda: True)
    with patch.object(converter, "_load_svg_via_qt", return_value="image") as render:
        assert converter._load_svg(str(source)) == "image"
        render.assert_called_once_with(str(source))
    with patch.object(converter, "_load_svg", return_value="image") as render:
        assert alpha_processor.load_image(str(source)) == "image"
        assert converter._open_image(str(source)) == "image"
        assert render.call_args_list == [((str(source),), {}), ((str(source),), {})]
