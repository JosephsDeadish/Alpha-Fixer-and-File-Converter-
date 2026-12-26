from pathlib import Path
import shutil
import uuid
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from src.core.editor_projects import VIDEO_CONTROLS, VIDEO_CONTROL_DEFAULTS, validate
from src.core.video_export import (
    VideoExportSettings, VideoExportWorker, VideoFrameExtractionWorker,
)
from src.ui.video_tool import (
    VideoToolDialog, _ClipEntry, _ClipOutputFrameIndices, _SequenceFrameGetter,
    _apply_adjustments, _apply_filter, _transform_video_frame,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def workdir():
    root = Path("build") / f"video-frame-extraction-{uuid.uuid4().hex}"
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def media(workdir):
    frames = []
    for colors in (
        [(255, 0, 0, 0), (0, 255, 0, 64), (0, 0, 255, 128), (255, 255, 0, 255)],
        [(20, 30, 40, 10), (50, 60, 70, 80), (90, 100, 110, 160), (120, 130, 140, 240)],
    ):
        frame = Image.new("RGBA", (4, 2))
        frame.putdata(colors * 2)
        frames.append(frame)
    try:
        yield frames
    finally:
        for frame in frames:
            frame.close()


def _worker(getter, indices, output, *, sequence=False, **options):
    return VideoFrameExtractionWorker(
        getter, indices, output, sequence=sequence, adjustments={
            "brightness": 1, "contrast": 1, "black_point": 0,
            "white_point": 255, "saturation": 1, "sharpness": 1,
        }, **options,
    )


def test_adjustments_filters_and_geometry_preserve_alpha(media):
    source = media[0]
    adjusted = _apply_adjustments(
        source, brightness=1, contrast=1, black_point=0, white_point=255,
        saturation=1, sharpness=1,
    )
    filtered = _apply_filter(source, "sepia")
    cropped = _transform_video_frame(source, "square", 90, True, False)
    try:
        assert adjusted.getchannel("A").tobytes() == source.getchannel("A").tobytes()
        assert filtered.getchannel("A").tobytes() == source.getchannel("A").tobytes()
        assert cropped.size == (2, 2)
        assert cropped.getchannel("A").tobytes() == bytes([128, 128, 64, 64])
        assert _transform_video_frame(source, rotation=90).size == (2, 4)
    finally:
        adjusted.close()
        filtered.close()
        cropped.close()


def test_sequence_extraction_is_incremental_numbered_png_and_keeps_rgba(media, workdir):
    output = workdir / "sequence"
    output.mkdir()
    getter = _SequenceFrameGetter([frame.copy() for frame in media])
    worker = _worker(getter, range(2), output, sequence=True, stem="clip")
    worker.run()
    assert worker.error == ""
    assert sorted(path.name for path in output.glob("*.png")) == [
        "clip_000001.png", "clip_000002.png",
    ]
    with Image.open(output / "clip_000001.png") as extracted:
        assert extracted.mode == "RGBA"
        assert extracted.getchannel("A").tobytes() == media[0].getchannel("A").tobytes()
    getter._close_reader()


def test_sequence_indices_follow_timeline_speed_and_split_mapping():
    clip = _ClipEntry("missing-video.mp4", 10, lambda _index: None, clip_type="video")
    clip.trim_start, clip.trim_end = 2, 9
    clip.speed_percent = 200
    assert list(_ClipOutputFrameIndices(clip)) == [2, 4, 6, 8]

    clip.speed_percent = 100
    clip._set_split_render_range(
        origin=2, output_start=3, count=3, audio_end=9, audio_count=6,
    )
    assert len(_ClipOutputFrameIndices(clip)) == clip.active_frames == 3
    assert list(_ClipOutputFrameIndices(clip)) == [5, 6, 7]


def test_single_frame_extraction_never_overwrites_existing_target(media, workdir):
    output = workdir / "frame.png"
    output.write_bytes(b"existing user data")
    getter = _SequenceFrameGetter([frame.copy() for frame in media])
    worker = _worker(getter, (0,), output, sequence=False)
    worker.run()
    assert "Refusing to overwrite" in worker.error
    assert output.read_bytes() == b"existing user data"
    assert not list(workdir.glob(".video-extract-*.stage"))
    getter._close_reader()


def test_sequence_collision_and_cancel_leave_no_partial_outputs(media, workdir):
    output = workdir / "cancel"
    output.mkdir()
    existing = output / "clip_000002.png"
    existing.write_bytes(b"keep")
    getter = _SequenceFrameGetter([frame.copy() for frame in media])
    collision = _worker(getter, range(2), output, sequence=True, stem="clip")
    collision.run()
    assert "Refusing to overwrite" in collision.error
    assert existing.read_bytes() == b"keep"
    assert not (output / "clip_000001.png").exists()

    class CancelOnFirstFrame:
        worker = None

        def __call__(self, index):
            self.worker.cancel()
            return media[index].copy()

    cancel_getter = CancelOnFirstFrame()
    canceled = _worker(cancel_getter, range(2), output, sequence=True, stem="cancelled")
    cancel_getter.worker = canceled
    canceled.run()
    assert canceled.canceled.is_set()
    assert not list(output.glob("cancelled_*.png"))
    assert not list(output.glob(".video-extract-*.stage"))
    getter._close_reader()


def test_sequence_publish_race_rolls_back_only_job_created_outputs(media, workdir, monkeypatch):
    output = workdir / "race"
    output.mkdir()
    existing = output / "clip_000002.png"
    original_link = __import__("src.core.video_export", fromlist=["os"]).os.link
    calls = 0

    def race_link(source, target):
        nonlocal calls
        calls += 1
        if calls == 2:
            first_output = output / "clip_000001.png"
            first_output.unlink()
            first_output.write_bytes(b"replaced by another process")
            Path(target).write_bytes(b"created concurrently")
            raise FileExistsError(target)
        return original_link(source, target)

    monkeypatch.setattr("src.core.video_export.os.link", race_link)
    getter = _SequenceFrameGetter([frame.copy() for frame in media])
    worker = _worker(getter, range(2), output, sequence=True, stem="clip")
    worker.run()
    assert "clip_000002.png" in worker.error
    assert "Cleanup errors" in worker.error
    assert (output / "clip_000001.png").read_bytes() == b"replaced by another process"
    assert existing.read_bytes() == b"created concurrently"
    assert not list(output.glob(".video-extract-*.stage"))
    getter._close_reader()


def test_transform_project_controls_validate_and_legacy_defaults():
    controls = {}
    for name, rule in VIDEO_CONTROLS.items():
        if rule is bool:
            controls[name] = False
        elif isinstance(rule[0], int):
            controls[name] = rule[0]
        else:
            controls[name] = rule[0]
    document = {
        "format": "alpha-editor-project", "version": 1, "kind": "video",
        "controls": controls, "entries": [], "selected": -1, "playhead": 0,
    }
    older = dict(document, controls={
        key: value for key, value in controls.items() if key not in VIDEO_CONTROL_DEFAULTS
    })
    validate(older, "video")
    assert all(older["controls"][name] == value
               for name, value in VIDEO_CONTROL_DEFAULTS.items())
    validate(document, "video")


def test_transform_controls_are_undoable(app):
    dialog = VideoToolDialog()
    dialog._project.timer.stop()
    try:
        dialog._rotation_combo.setCurrentIndex(dialog._rotation_combo.findData("90"))
        assert dialog._rotation_combo.currentData() == "90"
        assert dialog._undo_stack
        dialog._undo()
        assert dialog._rotation_combo.currentData() == "0"
        dialog._redo()
        assert dialog._rotation_combo.currentData() == "90"
    finally:
        dialog._project._closing_approved = True
        dialog.close()
        sip.delete(dialog)
        app.processEvents()


def test_render_export_settings_apply_crop_rotation_and_flip(media, workdir):
    output = workdir / "transformed.gif"
    settings = VideoExportSettings(
        str(output), "gif", 25, (2, 4), "none",
        {"brightness": 1, "contrast": 1, "black_point": 0,
         "white_point": 255, "saturation": 1, "sharpness": 1},
        False, 1, crop_mode="none", rotation=90,
        flip_horizontal=True, flip_vertical=False,
    )
    getter = _SequenceFrameGetter([media[0].copy()])
    clip = {
        "active_frames": 1, "frame_getter": getter, "clip_type": "image",
        "trim_start": 0, "base_active_frames": 1, "speed_percent": 100,
        "mapping_origin": 0, "output_start": 0,
    }
    worker = VideoExportWorker(settings)
    worker.clips = [clip]
    worker.run()
    assert worker.outcome == "success", worker.error
    with Image.open(output) as rendered:
        assert rendered.size == (2, 4)


def test_video_project_save_and_reload_persists_transform_controls(app, workdir, media):
    source = workdir / "project-source.png"
    media[0].save(source)
    project_path = workdir / "project.json"
    dialog = VideoToolDialog()
    dialog._project.timer.stop()
    dialog._load_image_paths([str(source)])
    dialog._clip_list.setCurrentRow(0)
    dialog._crop_mode_combo.setCurrentIndex(dialog._crop_mode_combo.findData("4:3"))
    dialog._rotation_combo.setCurrentIndex(dialog._rotation_combo.findData("90"))
    dialog._flip_horizontal_check.setChecked(True)
    dialog._flip_vertical_check.setChecked(True)
    try:
        with patch("src.ui.editor_project.QFileDialog.getSaveFileName",
                   return_value=(str(project_path), "")):
            dialog._project.save_button.click()
        _wait_project_job(dialog)
        saved_controls = __import__("json").loads(project_path.read_text())["controls"]
        assert saved_controls["_crop_mode_combo"] == "4:3"
        assert saved_controls["_rotation_combo"] == "90"
        assert saved_controls["_flip_horizontal_check"] is True
        assert saved_controls["_flip_vertical_check"] is True

        reopened = VideoToolDialog()
        reopened._project.timer.stop()
        try:
            with patch("src.ui.editor_project.QFileDialog.getOpenFileName",
                       return_value=(str(project_path), "")), \
                    patch("src.ui.editor_project.QMessageBox.question",
                          return_value=__import__("PyQt6.QtWidgets", fromlist=["QMessageBox"]).QMessageBox.StandardButton.Discard):
                reopened._project.open_button.click()
            _wait_project_job(reopened)
            assert reopened._crop_mode_combo.currentData() == "4:3"
            assert reopened._rotation_combo.currentData() == "90"
            assert reopened._flip_horizontal_check.isChecked()
            assert reopened._flip_vertical_check.isChecked()
        finally:
            reopened._project._closing_approved = True
            reopened.close()
            sip.delete(reopened)
    finally:
        dialog._project._closing_approved = True
        dialog.close()
        sip.delete(dialog)
        app.processEvents()


def _wait_project_job(dialog):
    import time

    deadline = time.monotonic() + 15
    while dialog._project._job is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    assert dialog._project._job is None


def test_existing_frame_target_is_rejected_before_extraction_dialog_overwrite(app, media, workdir):
    source = workdir / "source.png"
    media[0].save(source)
    target = workdir / "existing.png"
    target.write_bytes(b"keep")
    dialog = VideoToolDialog()
    dialog._project.timer.stop()
    dialog._load_image_paths([str(source)])
    dialog._clip_list.setCurrentRow(0)
    try:
        with patch("src.ui.video_tool.QFileDialog.getSaveFileName",
                   return_value=(str(target), "")), \
                patch("src.ui.video_tool.QMessageBox.warning") as warning:
            dialog._extract_current_frame()
        warning.assert_called_once()
        assert dialog._extract_worker is None
        assert target.read_bytes() == b"keep"
    finally:
        dialog._project._closing_approved = True
        dialog._preview_timer.stop()
        dialog.close()
        sip.delete(dialog)
        app.processEvents()
