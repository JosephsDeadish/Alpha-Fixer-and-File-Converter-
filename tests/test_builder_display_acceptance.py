"""Desktop-size builder visibility checks and optional CI screenshots."""
import os
from pathlib import Path

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication, QMessageBox
from unittest.mock import patch

from src.ui.gif_builder import GifBuilderDialog
from src.ui.video_tool import VideoToolDialog
from src.ui.theme_engine import DEFAULT_THEME, LIGHT_THEME, build_stylesheet


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080)])
@pytest.mark.parametrize("theme", [DEFAULT_THEME, LIGHT_THEME], ids=["panda-dark", "panda-light"])
@pytest.mark.parametrize("font_size", [11, 18], ids=["default-font", "large-font"])
def test_builder_workspaces_at_desktop_sizes(app, tmp_path, size, theme, font_size, monkeypatch):
    monkeypatch.setattr("src.ui.gif_builder.fit_dialog_to_screen", lambda _dialog: None)
    monkeypatch.setattr("src.ui.video_tool.fit_dialog_to_screen", lambda _dialog: None)
    source = tmp_path / "display-check.png"
    with Image.new("RGBA", (320, 180), "steelblue") as image:
        image.save(source)

    gif_builder = GifBuilderDialog([str(source)])
    video_builder = VideoToolDialog()
    video_builder._load_image_paths([str(source)])
    dialogs = (("gif", gif_builder), ("video", video_builder))
    try:
        for name, dialog in dialogs:
            dialog.setStyleSheet(
                build_stylesheet(theme) + f"\nQWidget {{ font-size: {font_size}px; }}"
            )
            dialog.resize(*size)
            dialog.show()
            for _ in range(20):
                app.processEvents()
            assert (dialog.width(), dialog.height()) == size
            if name == "gif":
                assert gif_builder._frame_list.isVisible()
                assert gif_builder._preview_lbl.isVisible()
                assert gif_builder._content_scroll.horizontalScrollBar().maximum() == 0
            else:
                assert video_builder._preview_lbl.isVisible()
                assert video_builder._timeline.isVisible()
                assert video_builder._workspace_splitter.orientation().name == "Horizontal"
                assert video_builder._content_scroll.isVisible()
                assert video_builder._timeline_scroll.isVisible()
                assert video_builder._content_scroll.horizontalScrollBar().maximum() == 0
                video_builder._btn_export.setFocus()
                app.processEvents()
                viewport = video_builder._content_scroll.viewport()
                assert viewport.rect().contains(
                    video_builder._btn_export.mapTo(viewport, QPoint())
                )

            for area in dialog.findChildren(QAbstractScrollArea):
                area.verticalScrollBar().setValue(0)
                area.horizontalScrollBar().setValue(0)
            app.processEvents()
            screenshot_dir = (
                os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR")
                or os.environ.get("BUILDER_ACCEPTANCE_SCREENSHOT_DIR")
            )
            if screenshot_dir:
                scale = os.environ.get("QT_SCALE_FACTOR", "system")
                output = Path(screenshot_dir)
                output.mkdir(parents=True, exist_ok=True)
                assert dialog.grab().save(
                    str(output / (
                        f"{name}-{size[0]}x{size[1]}-scale-{scale}-"
                        f"{theme['name'].lower().replace(' ', '-')}-font-{font_size}.png"
                    ))
                )
            dialog.hide()
    finally:
        video_builder._project._closing_approved = True
        video_builder.close()
        video_builder._preview_timer.stop()
        sip.delete(video_builder)
        gif_builder._preview_timer.stop()
        gif_builder._project._closing_approved = True
        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard,
        ):
            gif_builder.close()
        sip.delete(gif_builder)
        app.processEvents()
