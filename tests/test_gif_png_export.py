"""PNG extraction uses retained embedded frames, not a second source decode."""
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest
import subprocess
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt, QThread
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtWidgets import QApplication, QListWidgetItem, QMessageBox

from src.ui.gif_builder import (
    GifBuilderDialog, _FrameEntry,
    _PngExportSettings, _PngExportWorker,
)
from tests.gif_export_helpers import wait_for_gif_export, wait_until


@pytest.fixture
def builder():
    app = QApplication.instance() or QApplication([])
    widget = GifBuilderDialog()
    widget._project.timer.stop()
    widget._project._closing_approved = True
    widget._frames = [
        _FrameEntry("missing-video.mp4", 2, Image.new("RGBA", (8, 6), (9, 8, 7, 127)), 80),
        _FrameEntry("still.png", 0, Image.new("RGBA", (3, 4), (1, 2, 3, 0)), 140),
        _FrameEntry("./missing-video.mp4", 0, Image.new("RGBA", (7, 5), "blue"), 50),
    ]
    for frame in widget._frames:
        item = QListWidgetItem()
        item.setText(f"Frame {frame.frame_index + 1}")
        widget._frame_list.set_entry(item, frame)
        widget._frame_list.addItem(item)
    widget._frame_list.setCurrentRow(0)
    widget.show()
    app.processEvents()
    with ExitStack() as stack:
        info = stack.enter_context(patch.object(QMessageBox, "information"))
        error = stack.enter_context(patch.object(QMessageBox, "critical"))
        yield app, widget, info, error
        if widget.is_exporting():
            widget._cancel_export()
            wait_for_gif_export(widget)
        widget._project._release_session()
        widget._release_frames()
        widget.close()
        sip.delete(widget)
        app.processEvents()


def state(widget):
    return (
        widget._project.fingerprint(), tuple(widget._frames),
        tuple(widget._undo_stack), tuple(widget._redo_stack),
        tuple(frame._pil.tobytes() for frame in widget._frames),
        widget._frame_list.currentRow(), widget._preview_idx,
    )


def test_mouse_and_keyboard_context_target_clicked_not_selection(builder):
    app, widget, _, _ = builder
    app.processEvents()
    frame_list = widget._frame_list
    received = Mock()
    frame_list.frame_context_requested.disconnect()
    frame_list.frame_context_requested.connect(received)
    center = frame_list.visualItemRect(frame_list.item(1)).center()
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, center, frame_list.viewport().mapToGlobal(center)
    )
    frame_list.contextMenuEvent(event)
    assert received.call_args.args[0] is widget._frames[1]
    assert frame_list.currentRow() == 0
    received.reset_mock()
    frame_list.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint()))
    assert received.call_args.args[0] is widget._frames[0]
    received.reset_mock()
    point = QPoint(-10, -10)
    frame_list.contextMenuEvent(QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, point, frame_list.viewport().mapToGlobal(point)
    ))
    received.assert_not_called()


def test_menu_dispatches_clicked_entry(builder):
    _, widget, _, _ = builder
    with patch("src.ui.gif_builder.QMenu.exec",
               new=lambda menu, _: menu.actions()[0]), \
            patch.object(widget, "_export_png") as export:
        widget._show_frame_context_menu(widget._frames[1], QPoint())
    export.assert_called_once_with(widget._frames[1])


def test_frame_context_menu_registers_both_mode_aware_exports(builder):
    from src.ui.tooltip_manager import TooltipManager

    _, widget, _, _ = builder
    settings = Mock()
    settings.get.return_value = "Beginner"
    manager = TooltipManager(settings)
    widget._tooltip_mgr = manager
    registered = {}

    def choose(menu, _position):
        registered.update({
            action.text().replace("&", ""):
                manager._menu_action_keys[id(menu)][1][id(action)][1]
            for action in menu.actions()
            if not action.isSeparator()
        })
        assert all(
            action.toolTip() for action in menu.actions() if not action.isSeparator()
        )
        return menu.actions()[0]

    with patch("src.ui.gif_builder.QMenu.exec", choose), \
            patch.object(widget, "_export_png"):
        widget._show_frame_context_menu(widget._frames[1], QPoint())

    assert registered == {
        "Export This Frame as PNG…": "gif_menu_export_frame",
        "Export Source Frames as PNG… (1 frames)": "gif_menu_export_source_frames",
    }


def test_single_png_preserves_alpha_native_size_and_project(builder, tmp_path):
    _, widget, info, error = builder
    widget._width_slider.setValue(2)
    before = state(widget)
    output = tmp_path / "frame"
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName", return_value=(str(output), "")):
        widget._export_png(widget._frames[1])
        wait_for_gif_export(widget)
    with Image.open(str(output) + ".png") as result:
        assert result.size == (3, 4)
        assert result.mode == "RGBA"
        assert result.getpixel((0, 0)) == (1, 2, 3, 0)
    assert state(widget) == before
    info.assert_called_once()
    error.assert_not_called()


def test_source_sequence_uses_retained_timeline_and_unique_folder(builder, tmp_path):
    _, widget, _, error = builder
    # The original source need not exist; reordered/repeated imports are retained.
    widget._frames.reverse()
    before = state(widget)
    existing = tmp_path / "missing-video-png-frames"
    existing.mkdir()
    with patch("src.ui.gif_builder.QFileDialog.getExistingDirectory", return_value=str(tmp_path)), \
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Ok):
        widget._export_png(widget._frames[-1], sequence=True)
        wait_for_gif_export(widget)
    output = tmp_path / "missing-video-png-frames-2"
    assert [p.name for p in sorted(output.iterdir())] == ["frame-000001.png", "frame-000002.png"]
    for path, entry in zip(sorted(output.iterdir()), (widget._frames[0], widget._frames[2])):
        with Image.open(path) as image:
            assert image.tobytes() == entry._pil.tobytes()
    assert not list(existing.iterdir())
    assert state(widget) == before
    error.assert_not_called()


@pytest.mark.parametrize("sequence", [False, True])
def test_cancelled_destination_has_no_side_effects(builder, sequence):
    _, widget, info, error = builder
    before = state(widget)
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName", return_value=("", "")), \
            patch("src.ui.gif_builder.QFileDialog.getExistingDirectory", return_value=""):
        widget._export_png(widget._frames[0], sequence)
    assert not widget.is_exporting()
    assert state(widget) == before
    info.assert_not_called()
    error.assert_not_called()


def test_existing_normalized_filename_is_not_overwritten(builder, tmp_path):
    _, widget, _, _ = builder
    output = tmp_path / "existing.png"
    output.write_bytes(b"original")
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName",
               return_value=(str(output.with_suffix("")), "")), \
            patch.object(QMessageBox, "warning") as warning:
        widget._export_png(widget._frames[0])
    assert output.read_bytes() == b"original"
    assert not widget.is_exporting()
    warning.assert_called_once()


@pytest.mark.parametrize("sequence", [False, True])
def test_worker_publication_collision_preserves_existing(tmp_path, sequence):
    output = tmp_path / ("frames" if sequence else "frame.png")
    if sequence:
        output.mkdir()
        (output / "original").write_bytes(b"original")
    else:
        output.write_bytes(b"original")
    worker = _PngExportWorker(_PngExportSettings(str(output), sequence))
    worker.frames = ((Image.new("RGBA", (2, 2)), 0),)
    worker.run()
    assert worker.outcome == "error"
    assert (output / "original" if sequence else output).read_bytes() == b"original"
    assert sorted(p.name for p in tmp_path.iterdir()) == [output.name]


@pytest.mark.parametrize("cancel", [False, True])
def test_sequence_slow_encode_is_responsive_and_rolls_back(builder, tmp_path, cancel):
    _, widget, _, error = builder
    entered, release = Event(), Event()
    original_save = Image.Image.save
    threads = []

    def save(image, handle, *args, **kwargs):
        threads.append(QThread.currentThread())
        entered.set()
        assert release.wait(10)
        if not cancel:
            raise OSError("simulated encoder failure")
        return original_save(image, handle, *args, **kwargs)

    with patch("src.ui.gif_builder.QFileDialog.getExistingDirectory", return_value=str(tmp_path)), \
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Ok), \
            patch.object(Image.Image, "save", save):
        try:
            widget._export_png(widget._frames[0], True)
            wait_until(entered.is_set)
            assert threads[0] is not QApplication.instance().thread()
            assert widget._editing_busy()
            if cancel:
                widget._export_progress.cancel()
                wait_until(lambda: widget._export_canceling)
            release.set()
            wait_for_gif_export(widget)
        finally:
            release.set()
    assert not list(tmp_path.iterdir())
    assert widget._export_content.isEnabled()
    assert len(widget._frames) == 3
    if cancel:
        error.assert_not_called()
    else:
        error.assert_called_once()


@pytest.mark.parametrize("sequence", [False, True])
def test_cancel_after_last_encode_prevents_publication(tmp_path, sequence):
    output = tmp_path / ("frames" if sequence else "frame.png")
    worker = _PngExportWorker(_PngExportSettings(str(output), sequence))
    worker.frames = ((Image.new("RGBA", (2, 2)), 0),)
    saved = Image.Image.save

    def save(image, handle, *args, **kwargs):
        saved(image, handle, *args, **kwargs)
        assert worker.cancel()

    with patch.object(Image.Image, "save", save):
        worker.run()
    assert worker.outcome == "cancelled"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("sequence", [False, True])
def test_success_boundary_rejects_late_cancel(tmp_path, sequence):
    output = tmp_path / ("frames" if sequence else "frame.png")
    worker = _PngExportWorker(_PngExportSettings(str(output), sequence))
    worker.frames = ((Image.new("RGBA", (2, 2)), 0),)
    worker.run()
    assert worker.outcome == "success"
    assert not worker.cancel()
    assert output.exists()


def test_cancel_during_atomic_publication_is_too_late(builder, tmp_path):
    _, widget, _, error = builder
    output = tmp_path / "frame.png"
    entered, release = Event(), Event()
    import os
    link = os.link

    def publish(source, target):
        entered.set()
        assert release.wait(10)
        link(source, target)

    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName", return_value=(str(output), "")), \
            patch("src.ui.gif_builder.os.link", publish):
        try:
            widget._export_png(widget._frames[0])
            worker = widget._export_worker
            wait_until(entered.is_set)
            assert not worker.cancel()
            release.set()
            wait_for_gif_export(widget)
            assert not worker.cancel()
        finally:
            release.set()
    assert output.is_file()
    error.assert_not_called()


@pytest.mark.parametrize("extension", [".gif", ".png", ".mp4"])
def test_actual_import_to_png_sequence(builder, tmp_path, extension):
    _, widget, _, error = builder
    source = tmp_path / ("actual" + extension)
    images = [Image.new("RGB", (16, 16), color) for color in ("red", "blue")]
    try:
        if extension == ".mp4":
            from src.ui.video_tool import _has_ffmpeg, _has_imageio, _has_imageio_ffmpeg
            if not (_has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg()):
                pytest.skip("MP4 integration requires ffmpeg/imageio")
            import imageio_ffmpeg
            first = tmp_path / "input.png"
            images[0].save(first)
            subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-loop", "1",
                 "-i", str(first), "-t", "0.3", "-r", "10", "-pix_fmt", "yuv420p", str(source)],
                check=True, capture_output=True,
            )
        else:
            images[0].save(source, save_all=extension == ".gif",
                           append_images=images[1:] if extension == ".gif" else [],
                           duration=80, loop=0)
        widget._add_paths([str(source)])
        imported = [e for e in widget._frames if e.source_path == str(source)]
        assert len(imported) >= (2 if extension in (".gif", ".mp4") else 1)
        with patch("src.ui.gif_builder.QFileDialog.getExistingDirectory", return_value=str(tmp_path)), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Ok):
            widget._export_png(imported[0], True)
            wait_for_gif_export(widget)
        outputs = sorted((tmp_path / "actual-png-frames").glob("*.png"))
        assert len(outputs) == len(imported)
        for path, entry in zip(outputs, imported):
            with Image.open(path) as image:
                assert image.mode == "RGBA"
                assert image.size == entry._pil.size
                assert image.tobytes() == entry._pil.tobytes()
        error.assert_not_called()
    finally:
        for image in images:
            image.close()


def test_immediate_delete_after_show_cancels_deferred_screen_fit(builder):
    app, _, _, _ = builder
    widget = GifBuilderDialog()
    widget.show()
    widget._project.timer.stop()
    widget._project._release_session()
    sip.delete(widget)
    app.processEvents()
