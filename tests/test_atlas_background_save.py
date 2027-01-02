from threading import Event
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.atlas_document import TileDocument
from src.core.texture_atlas import load_project, decode_project_image
from src.ui import texture_atlas_builder as module


def wait_until(predicate):
    for _ in range(1000):
        if predicate():
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for project save")


@pytest.fixture
def builder(tmp_path):
    app = QApplication.instance() or QApplication([])
    widget = module.TextureAtlasBuilder()
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    with Image.new("RGBA", (4, 3), (10, 20, 30, 40)) as source:
        widget._load_atlas(str(tmp_path / "source.png"), source)
    widget._regions = [{"name": "island", "x": 0, "y": 0, "width": 2, "height": 2}]
    widget._autosave_timer.stop()
    yield widget
    if not sip.isdeleted(widget):
        widget._autosave_timer.stop()
        widget.close()
        wait_until(lambda: widget._project_save_worker is None)
        sip.delete(widget)
    app.processEvents()


def start_save(builder, target):
    with patch.object(module.QFileDialog, "getSaveFileName",
                      return_value=(str(target), "")):
        builder._save_project_dialog_impl(template=False)


def block_save(monkeypatch):
    entered, release = Event(), Event()
    original = module.save_project

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "save_project", blocked)
    return entered, release


def test_explicit_save_is_nonblocking_and_uses_independent_snapshot(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    target = tmp_path / "saved.atlas.json"
    expected = builder._working_image.tobytes()
    start_save(builder, target)
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        assert not target.exists()
        assert worker.snapshot["image"] is not builder._working_image
        builder._working_image.paste((255, 0, 0, 255), (0, 0, 4, 3))
        builder._regions[0]["name"] = "changed"
        builder._upscale.setValue(2)
        assert builder._btn_cancel_project_save.isVisibleTo(builder)
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    saved = load_project(target)
    with decode_project_image(saved) as image:
        assert image.tobytes() == expected
    assert saved["regions"][0]["name"] == "island"
    assert saved["settings"]["upscale"] == 1
    assert "image" not in worker.snapshot
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


@pytest.mark.parametrize("failure", ["cancel", "error"])
def test_cancel_and_failure_preserve_previous_project(builder, tmp_path, monkeypatch, failure):
    target = tmp_path / "saved.atlas.json"
    target.write_bytes(b"previous project")
    entered, release = Event(), Event()
    original = module.save_project
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))

    def save(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        if failure == "error":
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "save_project", save)
    start_save(builder, target)
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        if failure == "cancel":
            builder._btn_cancel_project_save.click()
            assert builder._status.text() == "Atlas project save cancelled."
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert target.read_bytes() == b"previous project"
    assert errors == (["disk full"] if failure == "error" else [])
    assert "image" not in worker.snapshot
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_autosaves_latest_wins_and_explicit_destination_is_not_cancelled(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    target = tmp_path / "explicit.atlas.json"
    start_save(builder, target)
    try:
        wait_until(entered.is_set)
        builder._autosave()
        abandoned = next(iter(builder._project_save_pending.values()))
        builder._working_image.putpixel((0, 0), (1, 2, 3, 4))
        builder._autosave()
        assert "image" not in abandoned.snapshot
        assert len(builder._project_save_pending) == 1
        assert not builder._project_save_worker.cancel_event.is_set()
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    with decode_project_image(load_project(target)) as image:
        assert image.getpixel((0, 0)) == (10, 20, 30, 40)
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (1, 2, 3, 4)


def test_cancellation_after_compression_cannot_publish(builder, tmp_path, monkeypatch):
    target = tmp_path / "saved.atlas.json"
    target.write_bytes(b"previous project")
    entered, release = Event(), Event()
    original = module.save_project

    def save(*args, **kwargs):
        original(*args, **kwargs)
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(module, "save_project", save)
    start_save(builder, target)
    try:
        wait_until(entered.is_set)
        wait_until(lambda: builder._project_save_progress.maximum() == 1
                   and builder._project_save_progress.value() == 1)
        assert builder._project_save_progress.maximum() == 1
        assert builder._project_save_progress.value() == 1
        builder._btn_cancel_project_save.click()
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert target.read_bytes() == b"previous project"
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_edit_and_replacement_cancel_stale_recovery(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    builder._recovery_path.write_bytes(b"previous recovery")
    builder._autosave()
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        builder._working_image.putpixel((0, 0), (1, 2, 3, 4))
        builder._schedule_autosave()
        assert worker.cancel_event.is_set()
        with Image.new("RGBA", (2, 2), (7, 8, 9, 10)) as image:
            builder._load_atlas(str(tmp_path / "replacement.png"), image)
        assert not builder._autosave_timer.isActive()
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert builder._recovery_path.read_bytes() == b"previous recovery"


def test_close_flushes_latest_recovery_without_blocking(builder, monkeypatch):
    entered, release = block_save(monkeypatch)
    builder.show()
    builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
    builder._schedule_autosave()
    builder.close()
    try:
        assert builder._close_after_project_save
        assert builder._working_image is not None
        wait_until(entered.is_set)
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


def test_failed_background_recovery_is_retried_on_close(builder, monkeypatch):
    errors = []
    builder.show()
    builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
    with monkeypatch.context() as failing:
        def fail_save(*args, **kwargs):
            raise OSError("disk full")
        failing.setattr(module, "save_project", fail_save)
        builder._autosave()
        wait_until(lambda: builder._project_save_worker is None)
    assert builder._recovery_save_failed
    builder._autosave_timer.stop()
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))
    builder.close()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    assert not errors
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


def test_close_preserves_edits_if_recovery_snapshot_fails(builder, monkeypatch):
    errors = []
    builder.show()
    builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
    builder._schedule_autosave()
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))
    with monkeypatch.context() as failing:
        def fail_snapshot():
            raise OSError("snapshot failed")
        failing.setattr(builder, "_project_image_for_save", fail_snapshot)
        builder.close()
        assert builder.isVisible()
        assert builder._working_image.getpixel((0, 0)) == (7, 8, 9, 10)
        assert builder._recovery_save_failed
        assert errors == ["snapshot failed"]
    builder.close()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


def test_cancelling_deferred_close_keeps_edits_and_retries_recovery(builder, monkeypatch):
    entered, release = block_save(monkeypatch)
    builder.show()
    builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
    builder._schedule_autosave()
    builder.close()
    try:
        wait_until(entered.is_set)
        assert builder._close_after_project_save
        builder._btn_cancel_project_save.click()
        assert not builder._close_after_project_save
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert builder.isVisible()
    assert builder._recovery_save_failed
    assert builder._working_image.getpixel((0, 0)) == (7, 8, 9, 10)
    builder.close()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


def test_large_save_owns_tiled_snapshot_until_worker_finishes(builder, tmp_path, monkeypatch):
    with Image.new("RGBA", (1000, 1000), (3, 5, 7, 9)) as image:
        builder._load_atlas(str(tmp_path / "large.png"), image)
    builder._working_image.putpixel((999, 999), (10, 20, 30, 40))
    entered, release = block_save(monkeypatch)
    target = tmp_path / "large.atlas.json"
    start_save(builder, target)
    worker = builder._project_save_worker
    snapshot = worker.snapshot["image"]
    assert isinstance(snapshot, TileDocument)
    assert snapshot is not builder._history[builder._history_index][0]
    path = snapshot.path
    try:
        wait_until(entered.is_set)
        builder._working_image.putpixel((999, 999), (50, 60, 70, 80))
        builder._push_history()
        assert snapshot.getpixel((999, 999)) == (10, 20, 30, 40)
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert not module.Path(path).exists()
    with load_project(target) as saved:
        assert saved.tile_document.getpixel((999, 999)) == (10, 20, 30, 40)


def test_replacing_atlas_waits_for_active_and_queued_manual_saves(
        builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    first = tmp_path / "first.atlas.json"
    second = tmp_path / "second.atlas.json"
    expected = builder._working_image.tobytes()
    start_save(builder, first)
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        start_save(builder, second)
        queued = builder._project_save_pending[str(second)]
        with Image.new("RGBA", (2, 2), (70, 80, 90, 100)) as replacement:
            with pytest.raises(ValueError, match="project saves to finish"):
                builder._load_atlas(str(tmp_path / "replacement.png"), replacement)
        assert not worker.cancel_event.is_set()
        assert "image" in queued.snapshot
        assert builder._working_image.size == (4, 3)
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None
               and not builder._project_save_pending)

    for path in (first, second):
        with decode_project_image(load_project(path)) as image:
            assert image.tobytes() == expected

    with Image.new("RGBA", (2, 2), (70, 80, 90, 100)) as replacement:
        builder._load_atlas(str(tmp_path / "replacement.png"), replacement)
    assert builder._working_image.size == (2, 2)


def test_close_finishes_explicit_save_and_queued_latest_recovery(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    target = tmp_path / "explicit.atlas.json"
    start_save(builder, target)
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
        builder._schedule_autosave()
        builder.close()
        assert builder._close_after_project_save
        assert not worker.cancel_event.is_set()
        assert len(builder._project_save_pending) == 1
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    with decode_project_image(load_project(target)) as image:
        assert image.getpixel((0, 0)) == (10, 20, 30, 40)
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


def test_close_finishes_active_and_latest_queued_manual_saves(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    first = tmp_path / "first.atlas.json"
    second = tmp_path / "second.atlas.json"
    start_save(builder, first)
    try:
        wait_until(entered.is_set)
        start_save(builder, second)
        abandoned = builder._project_save_pending[str(second)]
        builder._working_image.putpixel((0, 0), (7, 8, 9, 10))
        start_save(builder, second)
        assert "image" not in abandoned.snapshot
        builder._autosave_timer.stop()
        builder.close()
        assert not builder._project_save_worker.cancel_event.is_set()
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None and builder._working_image is None)
    with decode_project_image(load_project(first)) as image:
        assert image.getpixel((0, 0)) == (10, 20, 30, 40)
    with decode_project_image(load_project(second)) as image:
        assert image.getpixel((0, 0)) == (7, 8, 9, 10)


@pytest.mark.parametrize("queued_recovery", [False, True])
def test_failed_manual_save_aborts_deferred_close(builder, tmp_path, monkeypatch, queued_recovery):
    entered, release = Event(), Event()
    original = module.save_project
    target = tmp_path / "saved.atlas.json"
    target.write_bytes(b"previous project")
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))

    def save(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "save_project", save)
    builder.show()
    start_save(builder, target)
    try:
        wait_until(entered.is_set)
        if queued_recovery:
            builder._schedule_autosave()
        builder.close()
        assert builder._close_after_project_save
    finally:
        release.set()
    wait_until(lambda: builder._project_save_worker is None)
    assert errors == ["disk full"]
    assert not builder._close_after_project_save
    assert builder.isVisible()
    assert builder._working_image is not None
    assert target.read_bytes() == b"previous project"
    assert builder._recovery_path.exists() == queued_recovery


def test_destroyed_widget_cancels_worker_and_disposes_queued_snapshot(builder, tmp_path, monkeypatch):
    entered, release = block_save(monkeypatch)
    target = tmp_path / "active.atlas.json"
    start_save(builder, target)
    worker = builder._project_save_worker
    try:
        wait_until(entered.is_set)
        builder._queue_project_save(tmp_path / "queued.atlas.json")
        queued = next(iter(builder._project_save_pending.values()))
        sip.delete(builder)
        assert "image" not in queued.snapshot
        assert worker.cancel_event.is_set()
    finally:
        release.set()
    wait_until(lambda: worker not in module._PROJECT_SAVE_WORKERS)
    assert "image" not in worker.snapshot
    assert not target.exists()
    assert not (tmp_path / "queued.atlas.json").exists()
