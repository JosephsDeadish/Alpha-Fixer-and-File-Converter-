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


@pytest.mark.parametrize("locked", [
    {"x": 4, "y": 3, "width": 4, "height": 5, "locked": True},
    {"x": 4, "y": 3, "width": 4, "height": 5, "locked": True,
     "points": [[0, 0], [3, 0], [0, 4]]},
    {"x": 4, "y": 3, "width": 4, "height": 5, "locked": True,
     "mask_runs": [[0, 0, 2], [1, 1, 4], [3, 0, 4]]},
    {"x": 4, "y": 3, "width": 4, "height": 5, "locked": True,
     "contours": [[[0, 0], [4, 0], [4, 5], [0, 5]]]},
    {"x": 0, "y": 0, "width": 1, "height": 1, "locked": True},
])
def test_selected_material_window_matches_full_protection_mask(monkeypatch, locked):
    with Image.new("RGBA", (12, 12), (90, 90, 90, 127)) as image, \
            Image.new("RGBA", (2, 2), (240, 20, 40, 255)) as material:
        image.putpixel((6, 6), (11, 12, 13, 0))
        snapshot = {
            "image": image, "material": material,
            "regions": [{"x": 2, "y": 2, "width": 6, "height": 6}, locked],
            "options": {"preserve_shading": False}, "scope": "selected", "selected": 0,
        }
        protection = module.build_locked_region_mask
        windows = []

        def capture_window(size, regions, *, box):
            windows.append(box)
            return protection(size, regions, box=box)

        with monkeypatch.context() as patched:
            patched.setattr(module, "build_locked_region_mask", capture_window)
            with module._render_material_snapshot(snapshot, Event()) as output:
                actual = output.tobytes()
        assert windows == [(2, 2, 8, 8)]

        def full_then_crop(size, regions, *, box):
            with protection(size, regions) as full:
                return full.crop(box)

        with monkeypatch.context() as patched:
            patched.setattr(module, "build_locked_region_mask", full_then_crop)
            with module._render_material_snapshot(snapshot, Event()) as reference:
                assert actual == reference.tobytes()
                assert reference.getpixel((6, 6)) == (11, 12, 13, 0)


def test_4k_selected_material_protection_uses_region_window(monkeypatch):
    with Image.new("RGBA", (4096, 4096), (40, 60, 80, 120)) as image, \
            Image.new("RGBA", (2, 2), (200, 30, 20, 255)) as material:
        snapshot = {
            "image": image, "material": material,
            "regions": [
                {"x": 250, "y": 250, "width": 20, "height": 20},
                {"x": 255, "y": 255, "width": 3, "height": 3, "locked": True},
            ],
            "options": {"preserve_shading": False}, "scope": "selected", "selected": 0,
        }
        protection = module.build_locked_region_mask
        sizes = []

        def capture_window(size, regions, *, box):
            result = protection(size, regions, box=box)
            sizes.append(result.size)
            return result

        monkeypatch.setattr(module, "build_locked_region_mask", capture_window)
        with module._render_material_snapshot(snapshot, Event()) as output:
            assert output.getpixel((250, 250)) == (200, 30, 20, 120)
            assert output.getpixel((255, 255)) == (40, 60, 80, 120)
            assert output.getpixel((4095, 4095)) == (40, 60, 80, 120)
        assert sizes == [(20, 20)]


@pytest.mark.parametrize("opacity,preserve_shading", [(1.0, False), (0.45, True)])
def test_selected_polygon_material_matches_previous_masking(
        monkeypatch, opacity, preserve_shading):
    with Image.new("RGBA", (12, 12), (90, 110, 130, 170)) as image, \
            Image.new("RGBA", (2, 2), (240, 20, 40, 255)) as material:
        image.putpixel((3, 3), (17, 18, 19, 0))
        region = {
            "x": 2, "y": 2, "width": 8, "height": 8,
            "points": [[0, 0], [7, 0], [7, 3], [3, 3], [3, 7], [0, 7]],
        }
        locked = {"x": 4, "y": 4, "width": 2, "height": 2, "locked": True}
        regions = [region, locked]
        box = (2, 2, 10, 10)
        options = {"opacity": opacity, "preserve_shading": preserve_shading}
        snapshot = {
            "image": image, "material": material, "regions": regions,
            "options": options, "scope": "selected", "selected": 0,
        }
        with image.crop(box) as original, original.getchannel("A") as alpha, \
                alpha.point(lambda value: 255 if value else 0) as visible, \
                module.polygon_mask((8, 8), region["points"]) as polygon, \
                module.ImageChops.multiply(visible, polygon) as polygon_visible, \
                module.build_locked_region_mask(image.size, regions, box=box) as protected, \
                module.ImageChops.subtract(polygon_visible, protected) as previous_mask, \
                module.apply_material(image, region, material, mask=previous_mask, **options) as mapped, \
                module.reconstruct_atlas(image, [region], {0: mapped}) as expected:
            expected_bytes = expected.tobytes()

        def unexpected_polygon(*_args, **_kwargs):
            pytest.fail("selected-region pre-mask should not rasterize the polygon")

        monkeypatch.setattr(module, "polygon_mask", unexpected_polygon)
        with module._render_material_snapshot(snapshot, Event()) as output:
            assert output.tobytes() == expected_bytes
            assert output.getpixel((3, 3)) == (17, 18, 19, 0)
            assert output.getpixel((4, 4)) == (90, 110, 130, 170)
            assert output.getpixel((8, 8)) == (90, 110, 130, 170)
            assert output.getpixel((2, 2)) != (90, 110, 130, 170)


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
