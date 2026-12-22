import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QListWidgetItem

from src.ui.video_tool import VideoToolDialog, _ClipEntry, _CLIP_ROLE


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture
def video(app):
    widget = VideoToolDialog()
    yield widget
    widget._preview_timer.stop()
    widget.close()
    sip.delete(widget)


def add_clip(video, count=10):
    requested = []

    def frame(index):
        requested.append(index)
        return Image.new("RGBA", (8, 8), (index * 20, 0, 0, 255))

    clip = _ClipEntry("/tmp/timing.mp4", count, frame, frame_size=(8, 8))
    video._clips.append(clip)
    item = QListWidgetItem("test clip")
    item.setData(_CLIP_ROLE, clip)
    video._clip_list.addItem(item)
    video._clip_list.setCurrentRow(0)
    video._update_scrubber()
    video._update_preview()
    video._update_ui_state()
    return clip, requested


def test_trim_start_refreshes_paused_preview_without_scrubbing(video):
    clip, requested = add_clip(video)
    requested.clear()
    video._trim_start_slider.setValue(3)
    assert clip.trim_start == 3
    assert requested[-1] == 3
    assert video._scrubber.value() == 0
    assert video._pos_lbl.text() == "1 / 7"
    assert "7 frames" in video._timeline_summary_lbl.text()
    assert video._preview_lbl.pixmap().toImage().pixelColor(0, 0).red() == 60


def test_trim_end_refreshes_clamped_playhead_and_image(video):
    clip, requested = add_clip(video)
    video._scrubber.setValue(9)
    requested.clear()
    video._trim_end_slider.setValue(4)
    assert clip.trim_end == 4
    assert video._scrubber.value() == 4
    assert requested[-1] == 4
    assert video._pos_lbl.text() == "5 / 5"
    assert video._preview_lbl.pixmap().toImage().pixelColor(0, 0).red() == 80


def test_fps_edits_update_running_timer_and_duration_summaries(video):
    add_clip(video)
    video._btn_play.setChecked(True)
    assert video._preview_timer.interval() == 40
    video._fps_slider.setValue(10)
    assert video._preview_timer.isActive()
    assert video._preview_timer.interval() == 100
    assert video._fps_val_lbl.text() == "10 fps"
    assert "1.00 s" in video._timeline_summary_lbl.text()
    video._btn_play.setChecked(False)
    video._fps_slider.setValue(20)
    assert not video._preview_timer.isActive()
    assert "0.50 s" in video._timeline_summary_lbl.text()
    video._btn_play.setChecked(True)
    assert video._preview_timer.interval() == 50


def test_still_duration_label_names_frame_unit_and_shows_seconds(video):
    clip = _ClipEntry(
        "/tmp/still.png", 1,
        lambda _index: Image.new("RGBA", (8, 8), "red"),
        frame_size=(8, 8), clip_type="image",
    )
    video._clips.append(clip)
    item = QListWidgetItem("still.png")
    item.setData(_CLIP_ROLE, clip)
    video._clip_list.addItem(item)
    video._clip_list.setCurrentRow(0)

    assert video._still_duration_label.text() == "Still duration (frames):"
    assert video._still_duration_label.buddy() is video._still_duration_spin
    video._still_duration_spin.setValue(50)
    assert clip.still_duration_frames == 50
    assert video._still_duration_lbl.text() == "2.00 s"


def test_oversized_animated_import_explains_pixel_limit(video, tmp_path, monkeypatch):
    source = tmp_path / "oversized.gif"
    frames = [Image.new("RGBA", (8, 6), color) for color in ("red", "green", "blue")]
    try:
        frames[0].save(source, save_all=True, append_images=frames[1:],
                       duration=[80, 90, 100], loop=0)
    finally:
        for frame in frames:
            frame.close()
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 100)

    video._load_image_paths([str(source)])

    assert not video._clips
    assert "1 failed" in video._import_status_lbl.text()
    assert "retained image size ×1" in video._import_status_lbl.toolTip()
    assert "smaller images/fewer frames" in video._import_detail_box.toPlainText()


@pytest.mark.parametrize("drop", [False, True], ids=["file-dialog", "drag-drop"])
def test_image_pixel_budget_is_shared_across_imported_clips(
        video, tmp_path, monkeypatch, drop):
    first = tmp_path / "first.gif"
    first_frames = [Image.new("RGBA", (4, 4), color)
                    for color in ("red", "green", "blue")]
    try:
        first_frames[0].save(first, save_all=True, append_images=first_frames[1:],
                             duration=100, loop=0, optimize=False)
    finally:
        for frame in first_frames:
            frame.close()
    oversized = tmp_path / "second.gif"
    second_frames = [Image.new("RGBA", (4, 4), color)
                     for color in ("yellow", "purple")]
    try:
        second_frames[0].save(oversized, save_all=True, append_images=second_frames[1:],
                              duration=100, loop=0, optimize=False)
    finally:
        for frame in second_frames:
            frame.close()
    valid = tmp_path / "valid.png"
    still = Image.new("RGBA", (2, 2), "white")
    still.save(valid)
    still.close()
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 70)
    paths = [str(first), str(oversized), str(valid)]

    if drop:
        video._on_files_dropped(paths, 0)
    else:
        video._load_image_paths(paths)

    assert len(video._clips) == 2
    assert [clip.source_path for clip in video._clips] == [str(first), str(valid)]
    assert "Added 2 clips" in video._import_status_lbl.text()
    assert "1 failed" in video._import_status_lbl.text()
    assert "second.gif" in video._import_detail_box.toPlainText()
    assert "retained image size ×1" in video._import_status_lbl.toolTip()
    with video._clips[-1].get_frame(0) as loaded:
        assert loaded.size == (2, 2)


def test_image_pixel_budget_counts_undo_retained_sequences(video, tmp_path, monkeypatch):
    first = tmp_path / "first.gif"
    first_frames = [Image.new("RGBA", (4, 4), color)
                    for color in ("red", "green", "blue")]
    try:
        first_frames[0].save(first, save_all=True, append_images=first_frames[1:],
                             duration=100, loop=0, optimize=False)
    finally:
        for frame in first_frames:
            frame.close()
    second = tmp_path / "second.gif"
    second_frames = [Image.new("RGBA", (4, 4), color)
                     for color in ("yellow", "purple")]
    try:
        second_frames[0].save(second, save_all=True, append_images=second_frames[1:],
                              duration=100, loop=0, optimize=False)
    finally:
        for frame in second_frames:
            frame.close()
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 70)
    video._load_image_paths([str(first)])
    original = video._clips[0]
    video._remove_selected()

    video._load_image_paths([str(second)])

    assert not video._clips
    assert "1 failed" in video._import_status_lbl.text()
    assert "retained image size ×1" in video._import_status_lbl.toolTip()
    video._undo()
    assert video._clips == [original]
    video._redo()
    assert not video._clips
    video._reset_video_history()

    video._load_image_paths([str(second)])

    assert len(video._clips) == 1
    assert video._clips[0].source_path == str(second)


def test_oversized_animated_import_does_not_block_later_valid_image(
        video, tmp_path, monkeypatch):
    oversized = tmp_path / "oversized.gif"
    frames = [Image.new("RGBA", (8, 6), color) for color in ("red", "green", "blue")]
    try:
        frames[0].save(oversized, save_all=True, append_images=frames[1:],
                       duration=[80, 90, 100], loop=0)
    finally:
        for frame in frames:
            frame.close()
    valid = tmp_path / "valid.png"
    image = Image.new("RGBA", (2, 2), "blue")
    image.save(valid)
    image.close()
    monkeypatch.setattr("src.ui.video_tool.MAX_TOTAL_PIXELS", 100)

    video._load_image_paths([str(oversized), str(valid)])

    assert len(video._clips) == 1
    assert video._clips[0].source_path == str(valid)
    assert "Added 1 clip" in video._import_status_lbl.text()
    assert "1 failed" in video._import_status_lbl.text()
    assert "oversized.gif" in video._import_detail_box.toPlainText()
    with video._clips[0].get_frame(0) as loaded:
        assert loaded.size == (2, 2)
        assert loaded.getpixel((0, 0)) == (0, 0, 255, 255)


def test_trim_to_single_frame_stops_playback_but_keeps_export_available(video):
    add_clip(video)
    video._btn_play.setChecked(True)
    video._trim_end_slider.setValue(0)
    assert video._total_preview_frames() == 1
    assert not video._preview_timer.isActive()
    assert not video._is_playing
    assert not video._btn_play.isChecked()
    assert not video._btn_play.isEnabled()
    assert not video._scrubber.isEnabled()
    assert video._btn_export.isEnabled()
    assert video._btn_rewind.isEnabled()
    video._trim_end_slider.setValue(4)
    assert video._btn_play.isEnabled()
    assert video._scrubber.isEnabled()
    assert not video._preview_timer.isActive()


def test_removing_earlier_still_preserves_video_frame_under_playhead(video):
    still = _ClipEntry(
        "still.png", 1,
        lambda _index: Image.new("RGBA", (8, 8), (255, 0, 0, 255)),
        clip_type="image",
    )
    still.still_duration_frames = 4
    moving = _ClipEntry(
        "moving.mp4", 5,
        lambda index: Image.new("RGBA", (8, 8), (index * 40, 0, 0, 255)),
        frame_size=(8, 8),
    )
    for clip, label in ((still, "still"), (moving, "video")):
        video._insert_clip(clip, label)
    video._update_scrubber()
    video._scrubber.setValue(5)
    video._clip_list.setCurrentRow(0)

    video._remove_selected()

    assert video._clips == [moving]
    assert video._scrubber.value() == 1
    assert video._global_frame_to_clip(video._scrubber.value()) == (0, 1)
    assert video._preview_lbl.pixmap().toImage().pixelColor(0, 0).red() == 40


def test_shortcut_resolution_accepts_registry_entries_without_group():
    bindings = VideoToolDialog.resolved_shortcut_bindings(
        None, {"help": {"default": "F1", "current": "F1"}},
    )
    assert bindings["video_remove_selected"] == "Delete"
