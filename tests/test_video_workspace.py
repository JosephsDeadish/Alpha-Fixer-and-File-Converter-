"""Qt coverage for the persistent Video Builder workspace."""
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint, QSettings, QThread, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from src.core.settings_manager import SettingsManager
from src.ui.video_tool import VideoToolDialog, _ClipEntry, _VideoFrameGetter


@pytest.fixture
def workspace(tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent._settings = SettingsManager()
    parent._settings._qs = QSettings(str(tmp_path / "workspace.ini"), QSettings.Format.IniFormat)
    dialogs = []

    def create():
        dialog = VideoToolDialog(parent)
        dialogs.append(dialog)
        dialog.resize(1200, 800)
        dialog.show()
        dialog.resize(1200, 800)
        for _ in range(10):
            app.processEvents()
        dialog.resize(1200, 800)
        for _ in range(10):
            app.processEvents()
        return dialog

    yield app, parent, create
    for dialog in dialogs:
        dialog.close()
        sip.delete(dialog)
    parent.close()
    sip.delete(parent)
    app.processEvents()


def test_import_counts_timeline_seek_and_edits(workspace, tmp_path):
    app, _, create = workspace
    paths = []
    for name, color in (("red.png", "red"), ("blue.png", "blue")):
        path = tmp_path / name
        Image.new("RGB", (20, 20), color).save(path)
        paths.append(str(path))
    dialog = create()
    dialog._load_image_paths(paths[:1])
    dialog._load_image_paths(paths[1:])
    assert "Added 1 clip in this import" in dialog._import_status_lbl.text()
    assert "2 clips" in dialog._timeline_summary_lbl.text()
    assert len(dialog._timeline._clips) == dialog._clip_list.count() == 2
    assert dialog._timeline._clips == dialog._clips
    assert dialog._timeline.isVisible() and dialog._preview_lbl.isVisible()

    x = 8 + int(30 * dialog._timeline._scale())
    QTest.mouseClick(dialog._timeline, Qt.MouseButton.LeftButton, pos=QPoint(x, 35))
    assert dialog._clip_list.currentRow() == 1
    assert dialog._scrubber.value() == 30
    assert dialog._timeline._playhead == 30
    assert dialog._playhead_spin.value() == 30
    old_width = dialog._timeline.width()
    dialog._timeline_zoom.setValue(300)
    assert dialog._timeline.width() > old_width
    dialog.resize(480, 400)
    for _ in range(10):
        app.processEvents()
    assert dialog._timeline_scroll.horizontalScrollBar().maximum() > 0
    dialog._move_selected_clip(-1)
    assert dialog._timeline._clips == dialog._clips
    assert dialog._timeline._clips[0].source_path == paths[1]
    dialog._move_selected_clip(1)
    dialog._remove_selected()
    assert len(dialog._timeline._clips) == 1
    assert "1 clip" in dialog._timeline_summary_lbl.text()
    assert "Added 1 clip in this import" in dialog._import_status_lbl.text()
    dialog._undo()
    assert len(dialog._timeline._clips) == 2
    dialog._clip_list.setCurrentRow(1)
    dialog._still_duration_spin.setValue(40)
    assert dialog._timeline._clips[1].active_frames == 40
    dialog._fps_slider.setValue(50)
    assert dialog._timeline._fps == 50
    app.processEvents()


def test_timeline_follows_transport_seek_playback_and_rewind(workspace, tmp_path):
    app, _, create = workspace
    paths = []
    for index, color in enumerate(("red", "green", "blue", "yellow")):
        path = tmp_path / f"follow-{index}.png"
        Image.new("RGB", (40, 40), color).save(path)
        paths.append(str(path))
    dialog = create()
    dialog.resize(480, 400)
    dialog._load_image_paths(paths)
    dialog._timeline_zoom.setValue(300)
    for _ in range(20):
        app.processEvents()

    timeline = dialog._timeline
    viewport = dialog._timeline_scroll.viewport()
    bar = dialog._timeline_scroll.horizontalScrollBar()
    assert bar.maximum() > 0

    def assert_rendered_playhead():
        app.processEvents()
        x = 8 + int(dialog._scrubber.value() * timeline._scale())
        position = timeline.mapTo(viewport, QPoint(x, 8))
        assert viewport.rect().contains(position)
        image = viewport.grab().toImage()
        ratio = viewport.devicePixelRatioF()
        color = image.pixelColor(round(position.x() * ratio), round(position.y() * ratio))
        assert color.red() > 180 and color.green() < 120 and color.blue() < 120

    QTest.keyClick(dialog._scrubber, Qt.Key.Key_Home)
    for _ in range(35):
        QTest.keyClick(dialog._scrubber, Qt.Key.Key_Right)
    assert dialog._scrubber.value() == 35
    assert bar.value() == 0
    QTest.mouseClick(dialog._btn_play, Qt.MouseButton.LeftButton)
    QTest.qWait(400)
    QTest.mouseClick(dialog._btn_play, Qt.MouseButton.LeftButton)
    assert 40 < dialog._scrubber.value() < 50
    assert bar.value() > 0
    assert_rendered_playhead()
    preview = dialog._preview_lbl.grab().toImage().pixelColor(
        dialog._preview_lbl.width() // 2, dialog._preview_lbl.height() // 2)
    assert preview.green() > 100 and preview.red() < 50 and preview.blue() < 50

    QTest.keyClick(dialog._scrubber, Qt.Key.Key_End)
    assert dialog._scrubber.value() == dialog._scrubber.maximum()
    assert bar.value() > 0
    assert_rendered_playhead()
    preview = dialog._preview_lbl.grab().toImage().pixelColor(
        dialog._preview_lbl.width() // 2, dialog._preview_lbl.height() // 2)
    assert preview.red() > 200 and preview.green() > 200 and preview.blue() < 50

    QTest.mouseClick(dialog._btn_play, Qt.MouseButton.LeftButton)
    QTest.qWait(200)
    QTest.mouseClick(dialog._btn_play, Qt.MouseButton.LeftButton)
    assert dialog._scrubber.value() < 25
    assert_rendered_playhead()
    preview = dialog._preview_lbl.grab().toImage().pixelColor(
        dialog._preview_lbl.width() // 2, dialog._preview_lbl.height() // 2)
    assert preview.red() > 200 and preview.green() < 50 and preview.blue() < 50

    QTest.keyClick(dialog._scrubber, Qt.Key.Key_End)
    QTest.mouseClick(dialog._btn_rewind, Qt.MouseButton.LeftButton)
    assert dialog._scrubber.value() == 0
    assert_rendered_playhead()
    bar.setValue(bar.maximum())
    dialog._filter_combo.setCurrentIndex(dialog._filter_combo.findData("invert"))
    assert bar.value() == bar.maximum()


def test_workspace_splitter_persistence_and_compact_visibility(workspace):
    app, parent, create = workspace
    dialog = create()
    assert dialog._workspace_splitter.orientation() == Qt.Orientation.Horizontal
    dialog._workspace_splitter.moveSplitter(500, 1)
    sizes = json.loads(parent._settings.get("video_workspace_preview_horizontal"))
    assert len(sizes) == 2 and all(sizes)
    reopened = create()
    restored = reopened._workspace_splitter.sizes()
    assert abs(restored[0] / sum(restored) - sizes[0] / sum(sizes)) < 0.05
    reopened.resize(480, 400)
    for _ in range(20):
        app.processEvents()
    assert reopened._workspace_splitter.orientation() == Qt.Orientation.Vertical
    assert reopened._preview_lbl.isVisible() and reopened._timeline.isVisible()
    assert reopened._timeline_scroll.isVisible()
    assert reopened._content_scroll.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize("size", [(1200, 800), (640, 480)])
def test_imported_video_frames_are_visible_during_seek_and_playback(workspace, tmp_path, size):
    import imageio.v2 as imageio

    app, _, create = workspace
    path = tmp_path / "colors.mp4"
    with imageio.get_writer(str(path), fps=25, codec="libx264", macro_block_size=1) as writer:
        for color in ((240, 10, 10), (10, 10, 240)):
            for _ in range(25):
                writer.append_data(np.full((64, 96, 3), color, dtype=np.uint8))
    dialog = create()
    dialog.resize(*size)
    dialog._load_video_paths([str(path)])
    for _ in range(30):
        app.processEvents()
    assert len(dialog._clips) == 1

    def assert_visible(widget):
        ancestor = widget.parentWidget()
        while ancestor is not None:
            assert ancestor.rect().contains(widget.mapTo(ancestor, QPoint()))
            assert ancestor.rect().contains(widget.mapTo(ancestor, widget.rect().bottomRight()))
            if ancestor is dialog:
                break
            ancestor = ancestor.parentWidget()
        assert ancestor is dialog

    def rendered_color():
        app.processEvents()
        center = dialog._preview_lbl.mapTo(dialog, dialog._preview_lbl.rect().center())
        grab = dialog.grab()
        image = grab.toImage()
        ratio = grab.devicePixelRatioF()
        return image.pixelColor(round(center.x() * ratio), round(center.y() * ratio))

    assert_visible(dialog._preview_lbl)
    assert_visible(dialog._timeline_scroll)
    assert rendered_color().red() > 200
    x = 8 + int(30 * dialog._timeline._scale()) + 1
    QTest.mouseClick(dialog._timeline, Qt.MouseButton.LeftButton, pos=QPoint(x, 35))
    assert dialog._timeline._playhead == dialog._scrubber.value() >= 25
    assert rendered_color().blue() > 200
    dialog._filter_combo.setCurrentIndex(dialog._filter_combo.findData("invert"))
    inverted = rendered_color()
    assert inverted.red() > 200 and inverted.green() > 200 and inverted.blue() < 50
    dialog._filter_combo.setCurrentIndex(dialog._filter_combo.findData("none"))
    dialog._scrubber.setValue(0)
    assert rendered_color().red() > 200
    dialog._btn_play.setChecked(True)
    QTest.qWait(1200)
    assert dialog._scrubber.value() >= 25
    assert rendered_color().blue() > 200
    dialog._btn_play.setChecked(False)


def test_cached_public_video_renders_real_seek_frames(workspace):
    source = Path(".sample-cache/public-disc-video/sample.mkv")
    if not source.is_file():
        pytest.skip("Optional cached public video is unavailable")
    app, _, create = workspace
    dialog = create()
    dialog._load_video_paths([str(source)])
    assert len(dialog._clips) == 1
    assert dialog._scrubber.maximum() >= 30

    def frame_pixels():
        app.processEvents()
        pixmap = dialog._preview_lbl.pixmap()
        assert pixmap is not None and not pixmap.isNull()
        image = pixmap.toImage().convertToFormat(pixmap.toImage().Format.Format_RGBA8888)
        rect = dialog._preview_lbl.contentsRect()
        center = dialog._preview_lbl.mapTo(dialog, QPoint(
            rect.x() + (rect.width() - image.width()) // 2 + image.width() // 2,
            rect.y() + (rect.height() - image.height()) // 2 + image.height() // 2))
        grab = dialog.grab()
        captured = grab.toImage()
        ratio = grab.devicePixelRatioF()
        expected = image.pixelColor(image.width() // 2, image.height() // 2)
        assert any(
            all(abs(a - b) <= 3 for a, b in zip(
                captured.pixelColor(round(center.x() * ratio) + dx,
                                    round(center.y() * ratio) + dy).getRgb()[:3],
                expected.getRgb()[:3]))
            for dx in range(-2, 3) for dy in range(-2, 3)
        )
        return bytes(image.constBits().asstring(image.sizeInBytes()))

    first = frame_pixels()
    x = 8 + int(30 * dialog._timeline._scale()) + 1
    QTest.mouseClick(dialog._timeline, Qt.MouseButton.LeftButton, pos=QPoint(x, 35))
    assert dialog._scrubber.value() == dialog._timeline._playhead
    assert frame_pixels() != first


def test_compact_inspector_focus_is_not_clipped(workspace, tmp_path):
    app, _, create = workspace
    dialog = create()
    path = tmp_path / "source.png"
    Image.new("RGB", (20, 20), "red").save(path)
    dialog._load_image_paths([str(path)])
    dialog._mp4_export_available = True
    dialog._clips[0].clip_type = "video"
    dialog._clips[0].has_audio = True
    dialog._export_fmt_combo.addItem("MP4", "mp4")
    dialog._export_fmt_combo.setCurrentIndex(dialog._export_fmt_combo.findData("mp4"))
    dialog.setStyleSheet("QWidget { font-size: 32px; }")
    dialog.resize(480, 400)
    for _ in range(20):
        app.processEvents()
    control = dialog._audio_volume_slider
    assert control.isEnabled()
    control.setFocus()
    for _ in range(30):
        app.processEvents()
    assert app.focusWidget() is control
    ancestor = control.parentWidget()
    while ancestor is not dialog._content_scroll.viewport():
        assert ancestor.rect().contains(control.mapTo(ancestor, QPoint()))
        assert ancestor.rect().contains(control.mapTo(ancestor, control.rect().bottomRight()))
        ancestor = ancestor.parentWidget()
    assert dialog._preview_lbl.isVisible() and dialog._timeline.isVisible()
    assert dialog._content_scroll.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize(
    "source,destination,expected",
    [(0, 2, [1, 0, 2]), (2, 1, [0, 2, 1]),
     (0, 3, [1, 2, 0]), (2, 0, [2, 0, 1])],
)
def test_timeline_drag_reorder_and_undo_redo(workspace, tmp_path, source, destination, expected):
    app, _, create = workspace
    dialog = create()
    paths = []
    for index, color in enumerate(("red", "green", "blue")):
        path = tmp_path / f"{index}.png"
        Image.new("RGB", (20, 20), color).save(path)
        paths.append(str(path))
    dialog._load_image_paths(paths)
    original = list(dialog._clips)
    timeline = dialog._timeline
    start = QPoint(8 + source * 80 + 40, 35)
    drop = QPoint(8 + destination * 80, 35)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(timeline, drop, delay=1)
    app.processEvents()
    assert timeline._insertion == destination
    grab = timeline.grab()
    image = grab.toImage()
    scale = grab.devicePixelRatioF()
    assert (image.pixelColor(round(drop.x() * scale), round(35 * scale))
            == timeline.palette().highlight().color())
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=drop)
    app.processEvents()
    assert dialog._clips == [original[i] for i in expected]
    assert timeline._clips == dialog._clips
    assert [dialog._clip_list.clip_for_item(dialog._clip_list.item(i))
            for i in range(3)] == dialog._clips
    assert dialog._clip_list.currentRow() == expected.index(source)
    dialog._undo()
    assert dialog._clips == original == timeline._clips
    dialog._redo()
    assert dialog._clips == [original[i] for i in expected] == timeline._clips


def test_timeline_thumbnails_are_bounded_and_reused(workspace, tmp_path):
    app, _, create = workspace
    dialog = create()
    paths = []
    for index, color in enumerate(("red", "green", "blue")):
        path = tmp_path / f"{index}.png"
        Image.new("RGB", (400, 200), color).save(path)
        paths.append(str(path))
    dialog._load_image_paths(paths)
    for _ in range(100):
        app.processEvents()
        if all(dialog._timeline._thumbnail_key(clip) in dialog._timeline._thumbnails
               for clip in dialog._clips):
            break
        QTest.qWait(10)
    timeline = dialog._timeline
    assert all(timeline._thumbnail_key(clip) in timeline._thumbnails for clip in dialog._clips)
    assert all(pixmap.width() <= 80 and pixmap.height() <= 45
               for pixmap in timeline._thumbnails.values())
    with patch.object(timeline, "_render_thumbnail", wraps=timeline._render_thumbnail) as render:
        timeline.repaint()
        dialog._scrubber.setValue(2)
        for _ in range(10):
            app.processEvents()
        render.assert_not_called()

    getter = _VideoFrameGetter("unused", 2, np.zeros((60, 120, 3), dtype=np.uint8))
    clip = _ClipEntry("unused", 2, getter, clip_type="video")
    timeline.set_state([*timeline._clips, clip], timeline._fps, timeline._playhead,
                       timeline._selected)
    with patch.object(getter, "_open_reader", side_effect=AssertionError("unexpected decode")):
        render_threads = []
        original_render = timeline._render_thumbnail

        def record_render_thread(image):
            render_threads.append(QThread.currentThread())
            return original_render(image)

        with patch.object(timeline, "_render_thumbnail", side_effect=record_render_thread):
            timeline.prime_video_thumbnail(clip)
            for _ in range(100):
                app.processEvents()
                if timeline._thumbnail_key(clip) in timeline._thumbnails:
                    break
                QTest.qWait(10)
    assert timeline._thumbnail_key(clip) in timeline._thumbnails
    assert getter._prefetched_frame is not None
    assert render_threads and all(thread != app.thread() for thread in render_threads)
    assert timeline._thumbnail_pool.maxThreadCount() == timeline._THUMB_WORKERS == 2


def test_successfully_imported_video_is_inserted_in_all_timeline_models(workspace):
    app, _, create = workspace
    dialog = create()
    getter = _VideoFrameGetter("generated.mp4", 3, np.zeros((40, 80, 3), dtype=np.uint8))
    clip = _ClipEntry("generated.mp4", 3, getter, frame_size=(80, 40))
    with patch("src.ui.video_tool._load_video_clip", return_value=clip):
        dialog._load_video_paths(["generated.mp4"])

    assert dialog._clips == [clip]
    assert dialog._clip_list.count() == 1
    assert dialog._clip_list.clip_for_item(dialog._clip_list.item(0)) is clip
    assert dialog._timeline._clips == dialog._clips
    assert dialog._timeline_summary_lbl.text().startswith("Timeline: 1 clip")
    assert "Added 1 clip in this import" in dialog._import_status_lbl.text()
    for _ in range(100):
        app.processEvents()
        if dialog._timeline._thumbnail_key(clip) in dialog._timeline._thumbnails:
            break
        QTest.qWait(10)
    assert dialog._timeline._thumbnail_key(clip) in dialog._timeline._thumbnails


def test_timeline_drag_autoscroll_and_cancel(workspace, tmp_path):
    app, _, create = workspace
    dialog = create()
    paths = []
    for index in range(4):
        path = tmp_path / f"{index}.png"
        Image.new("RGB", (20, 20), (index * 50, 0, 0)).save(path)
        paths.append(str(path))
    dialog._load_image_paths(paths)
    original = list(dialog._clips)
    dialog.resize(480, 400)
    dialog._timeline_zoom.setValue(300)
    for _ in range(20):
        app.processEvents()
    timeline = dialog._timeline
    viewport = dialog._timeline_scroll.viewport()
    start = QPoint(8 + 150, 35)
    edge = QPoint(viewport.width() - 3, 35)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(timeline, timeline.mapFrom(viewport, edge))
    QTest.qWait(1700)
    assert dialog._timeline_scroll.horizontalScrollBar().value() > 0
    assert timeline._insertion == 4
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton,
                       pos=timeline.mapFrom(viewport, edge))
    assert dialog._clips == original[1:] + original[:1]
    dialog._undo()
    assert dialog._clips == original
    dialog._timeline_scroll.horizontalScrollBar().setValue(0)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(timeline, QPoint(315, 35))
    assert timeline._insertion is not None
    QTest.keyClick(timeline, Qt.Key.Key_Escape)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=QPoint(315, 35))
    assert timeline._insertion is None
    assert dialog._clips == original
