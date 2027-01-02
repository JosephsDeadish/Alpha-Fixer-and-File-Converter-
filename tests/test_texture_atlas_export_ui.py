from threading import Event
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.ui.atlas_details import import_layer
from src.ui import texture_atlas_builder as module


def wait_until(predicate):
    for _ in range(500):
        if predicate():
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for atlas export")


@pytest.fixture
def builder():
    app = QApplication.instance() or QApplication([])
    widget = module.TextureAtlasBuilder()
    widget._schedule_autosave = lambda: None
    with Image.new("RGBA", (3, 2)) as source:
        source.putdata([
            (12, 34, 56, 0), (80, 90, 100, 17), (2, 4, 6, 255),
            (11, 22, 33, 128), (1, 3, 5, 254), (71, 72, 73, 1),
        ])
        widget._load_atlas("memory.png", source)
    widget._regions = [{"name": "island", "x": 1, "y": 0, "width": 2, "height": 2}]
    yield widget
    if not sip.isdeleted(widget):
        widget._autosave_timer.stop()
        widget.close()
        wait_until(lambda: widget._export_worker is None)
        sip.delete(widget)
    app.processEvents()


def start_export(builder, path):
    with patch.object(module.QFileDialog, "getSaveFileName", return_value=(str(path), "")):
        builder._save_reconstruction()
    assert builder._export_worker is not None


def test_export_uses_snapshot_and_preserves_rgba_uv_and_upscale(builder, tmp_path, monkeypatch):
    entered, release = Event(), Event()
    render = module._render_atlas

    def blocked(*args, **kwargs):
        entered.set()
        release.wait(5)
        return render(*args, **kwargs)

    monkeypatch.setattr(module, "_render_atlas", blocked)
    builder._upscale.setValue(2)
    with builder._working_image.resize((6, 4), Image.Resampling.NEAREST) as expected:
        pixels = expected.tobytes()
    target = tmp_path / "atlas.png"
    start_export(builder, target)
    wait_until(entered.is_set)
    assert not builder._btn_export_atlas.isEnabled()
    builder._working_image.paste((255, 0, 0, 255), (0, 0, 3, 2))
    builder._regions.clear()
    builder._upscale.setValue(1)
    release.set()
    wait_until(lambda: builder._export_worker is None)
    with Image.open(target) as output:
        assert output.size == (6, 4)
        assert output.tobytes() == pixels


def test_export_snapshots_detail_and_shading_layers(builder, tmp_path, monkeypatch):
    detail_path = tmp_path / "detail.png"
    with Image.new("RGBA", (2, 2), (220, 30, 40, 200)) as detail:
        detail.save(detail_path)
    builder._detail_layers.append(import_layer(detail_path))
    builder._selected = 0
    builder._shading_add.click()
    builder._shading_capture_region()
    with module._render_atlas(
        builder._working_image, builder._regions,
        builder._detail_layers, builder._shading_layers,
    ) as expected:
        pixels = expected.tobytes()
    entered, release = Event(), Event()
    render = module._render_atlas

    def blocked(*args, **kwargs):
        entered.set()
        release.wait(5)
        return render(*args, **kwargs)

    monkeypatch.setattr(module, "_render_atlas", blocked)
    target = tmp_path / "atlas.png"
    start_export(builder, target)
    wait_until(entered.is_set)
    builder._detail_layers[0]["visible"] = False
    builder._shading_layers[0]["visible"] = False
    release.set()
    wait_until(lambda: builder._export_worker is None)
    with Image.open(target) as output:
        assert output.tobytes() == pixels


@pytest.mark.parametrize("existing", [False, True])
def test_cancel_during_encoding_never_publishes(builder, tmp_path, monkeypatch, existing):
    entered, release = Event(), Event()
    save = Image.Image.save

    def blocked(image, fp, *args, **kwargs):
        entered.set()
        release.wait(5)
        return save(image, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", blocked)
    target = tmp_path / "atlas.png"
    if existing:
        target.write_bytes(b"old content")
    start_export(builder, target)
    wait_until(entered.is_set)
    builder._btn_cancel_export.click()
    release.set()
    wait_until(lambda: builder._export_worker is None)
    assert target.read_bytes() == b"old content" if existing else not target.exists()
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))
    assert "cancelled" in builder._status.text().lower()


def test_cancel_after_png_write_stops_encoding_and_preserves_destination(builder, tmp_path, monkeypatch):
    entered, release = Event(), Event()
    write = module._CancellablePngWriter.write
    writes = []

    def blocked(stream, data):
        writes.append(len(data))
        result = write(stream, data)
        if len(writes) == 1:
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(module._CancellablePngWriter, "write", blocked)
    target = tmp_path / "atlas.png"
    target.write_bytes(b"old content")
    start_export(builder, target)
    wait_until(entered.is_set)
    builder._btn_cancel_export.click()
    release.set()
    wait_until(lambda: builder._export_worker is None)
    assert len(writes) == 2
    assert target.read_bytes() == b"old content"
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))
    assert "cancelled" in builder._status.text().lower()


def test_failed_encoding_does_not_replace_destination(builder, tmp_path, monkeypatch):
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))

    def fail(image, fp, *args, **kwargs):
        fp.write(b"partial")
        raise OSError("encoding failed")

    monkeypatch.setattr(Image.Image, "save", fail)
    target = tmp_path / "atlas.png"
    target.write_bytes(b"old content")
    start_export(builder, target)
    wait_until(lambda: builder._export_worker is None)
    assert errors == ["encoding failed"]
    assert target.read_bytes() == b"old content"
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_failed_atomic_publication_preserves_destination(builder, tmp_path, monkeypatch):
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))

    def fail(source, destination):
        raise OSError("publication failed")

    monkeypatch.setattr("src.core.atomic_output.os.replace", fail)
    target = tmp_path / "atlas.png"
    target.write_bytes(b"old content")
    start_export(builder, target)
    wait_until(lambda: builder._export_worker is None)
    assert errors == ["publication failed"]
    assert target.read_bytes() == b"old content"
    assert not list(tmp_path.glob(".alpha_fixer_save_*"))


def test_close_and_forced_destroy_cancel_export_safely(builder, tmp_path, monkeypatch):
    entered, release = Event(), Event()
    render = module._render_atlas

    def blocked(*args, **kwargs):
        entered.set()
        release.wait(5)
        return render(*args, **kwargs)

    monkeypatch.setattr(module, "_render_atlas", blocked)
    target = tmp_path / "atlas.png"
    start_export(builder, target)
    wait_until(entered.is_set)
    worker = builder._export_worker
    builder.close()
    assert worker.cancel_event.is_set()
    sip.delete(builder)
    release.set()
    wait_until(lambda: worker not in module._EXPORT_WORKERS)
    assert not target.exists()
