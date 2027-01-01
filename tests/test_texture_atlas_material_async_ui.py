import base64
import hashlib
import io
from threading import Event

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPointF
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.texture_atlas_asset_library import create_asset
from src.ui import texture_atlas_builder as module


def test_material_fingerprint_hashes_bounded_bands_and_honors_cancellation(monkeypatch):
    image = Image.new("RGBA", (5, 7), (40, 90, 120, 173))
    monkeypatch.setattr(module, "_MATERIAL_FINGERPRINT_BAND_HEIGHT", 2)
    expected = (
        image.mode, image.size,
        hashlib.blake2b(image.tobytes(), digest_size=16).digest(),
    )
    assert module._material_image_fingerprint(image) == expected

    class CancelAfterFirstBand:
        calls = 0

        def is_set(self):
            self.calls += 1
            return self.calls >= 2

    with pytest.raises(module.AtlasMaterialCancelled, match="cancelled"):
        module._material_image_fingerprint(image, CancelAfterFirstBand())
    image.close()


def wait_until(predicate):
    for _ in range(500):
        if predicate():
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for material processing")


@pytest.fixture
def builder():
    app = QApplication.instance() or QApplication([])
    widget = module.TextureAtlasBuilder()
    widget._schedule_autosave = lambda: None
    widget._load_atlas("memory.png", Image.new("RGBA", (12, 12), (90, 90, 90, 255)))
    widget._add_region_from_selection(1, 1, 10, 10)
    widget._material = Image.new("RGBA", (2, 2), (240, 20, 40, 255))
    widget._inspector.setCurrentIndex(1)
    widget._material_shading.setChecked(False)
    widget._material_preview_timer.stop()
    yield widget
    if not sip.isdeleted(widget):
        widget._autosave_timer.stop()
        widget.close()
        wait_until(lambda: not widget._material_workers)
        sip.delete(widget)
    app.processEvents()


def test_apply_progress_changes_and_stale_controls_do_not_commit(builder, monkeypatch):
    started, release = Event(), Event()
    real = module._render_material_snapshot

    def blocked(snapshot, cancel, progress):
        progress(1, 4)
        started.set()
        release.wait(5)
        return real(snapshot, cancel, progress)

    monkeypatch.setattr(module, "_render_material_snapshot", blocked)
    original = builder._working_image.tobytes()
    history = builder._history_index
    builder._apply_material()
    wait_until(started.is_set)
    wait_until(lambda: builder._material_progress.value() == 25)
    builder._material_opacity.setValue(50)
    builder._material_preview_timer.stop()
    release.set()
    wait_until(lambda: not builder._material_workers)
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history

    monkeypatch.setattr(module, "_render_material_snapshot", real)
    builder._show_material_preview()
    wait_until(lambda: not builder._material_workers)
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    wait_until(lambda: not builder._material_workers)
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original
    builder.redo()
    assert builder._working_image.tobytes() == expected


def test_late_preview_result_cannot_replace_newer_preview(builder, monkeypatch):
    started, release = Event(), Event()
    real = module._render_material_snapshot

    def delayed(snapshot, cancel, progress):
        if snapshot["options"]["rotation"] == 0:
            started.set()
            release.wait(5)
            # Simulate a renderer returning despite cancellation.
            cancel = Event()
        return real(snapshot, cancel, progress)

    monkeypatch.setattr(module, "_render_material_snapshot", delayed)
    builder._show_material_preview()
    wait_until(started.is_set)
    old_worker = next(iter(builder._material_workers))
    builder._material_rotation.setValue(20)
    builder._material_preview_timer.stop()
    builder._show_material_preview()
    for angle in range(21, 31):
        builder._material_rotation.setValue(angle)
        builder._material_preview_timer.stop()
        builder._show_material_preview()
        assert len(builder._material_workers) == 1
    release.set()
    wait_until(lambda: not builder._material_workers)
    assert builder._preview_kind == "material"
    current = builder._preview_image
    stale_result = Image.new("RGBA", (12, 12))
    stale_composite = Image.new("RGBA", (12, 12))
    builder._material_result(old_worker, stale_result, stale_composite, "", False)
    assert builder._preview_image is current
    with pytest.raises(ValueError):
        stale_result.getpixel((0, 0))
    with pytest.raises(ValueError):
        stale_composite.getpixel((0, 0))


def test_cancel_material_preview_during_detail_compositing(builder, monkeypatch):
    started, release = Event(), Event()
    original = builder._working_image.tobytes()
    history = builder._history_index

    def blocked_composite(base, regions, details, shading, *, cancel_check):
        started.set()
        assert release.wait(5)
        assert cancel_check()
        raise module.AtlasProcessingCancelled()

    monkeypatch.setattr(module, "_render_atlas", blocked_composite)
    builder._show_material_preview()
    wait_until(started.is_set)
    builder._cancel_material_preview()
    release.set()
    wait_until(lambda: not builder._material_workers)
    assert builder._preview_image is None
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history


def test_in_place_atlas_change_discards_apply_result(builder, monkeypatch):
    started, release = Event(), Event()
    real = module._render_material_snapshot

    def delayed(snapshot, cancel, progress):
        started.set()
        release.wait(5)
        return real(snapshot, cancel, progress)

    monkeypatch.setattr(module, "_render_material_snapshot", delayed)
    history = builder._history_index
    builder._apply_material()
    wait_until(started.is_set)
    builder._working_image.putpixel((0, 0), (1, 2, 3, 255))
    release.set()
    wait_until(lambda: not builder._material_workers)
    assert builder._working_image.getpixel((0, 0)) == (1, 2, 3, 255)
    assert builder._history_index == history
    assert "discarded" in builder._status.text().lower()


def test_drop_cancel_restores_previous_material_while_worker_runs(builder, monkeypatch):
    started, release = Event(), Event()
    real = module._render_material_snapshot

    def delayed(snapshot, cancel, progress):
        started.set()
        release.wait(5)
        return real(snapshot, cancel, progress)

    monkeypatch.setattr(module, "_render_material_snapshot", delayed)
    previous = builder._material
    original = builder._working_image.tobytes()
    history = builder._history_index
    encoded = io.BytesIO()
    with Image.new("RGBA", (2, 2), (10, 200, 30, 255)) as image:
        image.save(encoded, format="PNG")
    asset = create_asset("material", "Cloth", {
        "image_png": base64.b64encode(encoded.getvalue()).decode("ascii"),
        "settings": {},
    })
    builder._asset_library["assets"] = [asset]
    builder._handle_library_asset_drop(asset["id"], QPointF(3, 3))
    wait_until(started.is_set)
    builder._cancel_material_preview()
    release.set()
    wait_until(lambda: not builder._material_workers)
    assert builder._material is previous
    assert builder._material_drop_transaction is None
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history


def test_close_and_forced_destroy_cancel_worker_safely(builder, monkeypatch):
    started, release = Event(), Event()
    real = module._render_material_snapshot

    def delayed(snapshot, cancel, progress):
        started.set()
        release.wait(5)
        return real(snapshot, cancel, progress)

    monkeypatch.setattr(module, "_render_material_snapshot", delayed)
    builder._apply_material()
    wait_until(started.is_set)
    worker = next(iter(builder._material_workers))
    builder.close()
    assert worker.cancel_event.is_set()
    sip.delete(builder)
    release.set()
    wait_until(lambda: worker not in module._MATERIAL_WORKERS)
