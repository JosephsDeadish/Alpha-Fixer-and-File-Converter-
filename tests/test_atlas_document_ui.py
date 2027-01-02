import os
from threading import Event
import time
from types import SimpleNamespace
import zipfile
from unittest.mock import mock_open, patch

try:
    import resource
except ImportError:
    resource = None

from PIL import Image
import pytest
from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtTest import QTest

from src.core.atlas_document import TileDocument, TilePatch
from src.core.texture_atlas import decode_project_image, load_project, save_project
from src.core.texture_atlas_workspace import resolve_region_ids
from src.ui.texture_atlas_builder import (
    AtlasCanvas, _load_project_metadata, _atlas_canvas_preview,
)
from tests.test_texture_atlas_ui import _wait_for_project_save, app, atlas_builder
from tests.test_atlas_document_workflows import rss_sampler


def _large_atlas(builder, path):
    builder._load_atlas(str(path), Image.new("RGBA", (1000, 1000), (3, 5, 7, 120)))


def test_large_history_uses_disk_and_restores_alpha_and_resize(atlas_builder, tmp_path):
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    first = builder._history[-1][0]
    assert isinstance(first, TileDocument)
    builder._working_image.putpixel((255, 256), (10, 20, 30, 40))
    builder._push_history()
    patch = builder._history_deltas[-1]
    assert isinstance(patch, TilePatch)
    memory, disk = builder._history_storage_bytes()
    assert disk >= 1000 * 1000 * 4 + 8
    assert memory == 0
    assert not os.path.exists(first.path)
    builder.undo()
    assert builder._working_image.getpixel((255, 256)) == (3, 5, 7, 120)
    builder.redo()
    assert builder._working_image.getpixel((255, 256)) == (10, 20, 30, 40)
    old_working = builder._working_image
    builder._working_image = Image.new("RGBA", (20, 20), (1, 2, 3, 4))
    builder._push_history()
    old_working.close()
    builder.undo()
    assert builder._working_image.size == (1000, 1000)
    assert builder._working_image.getpixel((255, 256)) == (10, 20, 30, 40)
    builder.redo()
    assert builder._working_image.size == (20, 20)
    builder._clear_history()
    assert not os.path.exists(patch.path)


def test_disk_history_handle_limit_prunes_and_preserves_undo(atlas_builder, tmp_path, monkeypatch):
    from src.ui import texture_atlas_builder as module
    builder = atlas_builder
    monkeypatch.setattr(module, "_ATLAS_HISTORY_MAX_DOCUMENTS", 3)
    _large_atlas(builder, tmp_path / "source.png")
    builder._working_image.putpixel((0, 0), (10, 0, 0, 120))
    builder._push_history()
    oldest = builder._history_deltas[-1]
    for value in (20, 30, 40, 50):
        builder._working_image.putpixel((0, 0), (value, 0, 0, 120))
        builder._push_history()
    handles = sum(isinstance(image, TileDocument) for image, _ in builder._history)
    handles += sum(isinstance(delta, TilePatch) for delta in builder._history_deltas)
    assert handles <= 3
    assert not os.path.exists(oldest.path)
    builder.undo()
    assert builder._working_image.getpixel((0, 0)) == (40, 0, 0, 120)
    builder.redo()
    assert builder._working_image.getpixel((0, 0)) == (50, 0, 0, 120)
    with Image.new("RGBA", (20, 20)) as image:
        builder._load_atlas(str(tmp_path / "small.png"), image)
    for value in range(5):
        builder._working_image.putpixel((0, 0), (value, 1, 2, 255))
        builder._push_history()
    assert len(builder._history) == 6


def test_metadata_history_moves_checkpoint_and_pixel_branch_is_independent(atlas_builder, tmp_path):
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    checkpoint = builder._history[-1][0]
    builder._regions = [{"name": "Region", "x": 1, "y": 2, "width": 10, "height": 10}]
    with patch("src.ui.texture_atlas_builder._atlas_history_checkpoint",
               side_effect=AssertionError("metadata edit copied checkpoint")):
        builder._push_history()
    assert builder._history[0][0] is None
    assert builder._history[-1][0] is checkpoint
    builder.undo()
    assert builder._regions == []
    builder.redo()
    assert builder._regions[0]["name"] == "Region"
    checkpoint = builder._history[builder._history_index][0]
    builder._working_image.putpixel((0, 0), (50, 60, 70, 80))
    builder._push_history()
    assert not os.path.exists(checkpoint.path)
    builder.undo()
    assert builder._working_image.getpixel((0, 0)) == (3, 5, 7, 120)
    builder.undo()
    assert builder._regions == []
    builder.redo()
    assert builder._regions[0]["name"] == "Region"
    builder._working_image.putpixel((0, 0), (90, 100, 110, 120))
    builder._push_history()
    builder.undo()
    assert builder._working_image.getpixel((0, 0)) == (3, 5, 7, 120)
    builder.redo()
    assert builder._working_image.getpixel((0, 0)) == (90, 100, 110, 120)


def test_large_autosave_and_dialog_synchronize_untracked_pixels(atlas_builder, tmp_path):
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    builder._working_image.putpixel((999, 999), (90, 80, 70, 60))
    builder._autosave()
    _wait_for_project_save(builder)
    assert zipfile.is_zipfile(builder._recovery_path)
    checkpoint = builder._history[builder._history_index][0]
    assert isinstance(checkpoint, TileDocument)
    with load_project(builder._recovery_path) as saved:
        assert saved.tile_document.getpixel((999, 999)) == (90, 80, 70, 60)
    destination = tmp_path / "project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(destination), "")):
        builder._save_project_dialog_impl(template=False)
        _wait_for_project_save(builder)
    assert builder._history[builder._history_index][0] is checkpoint
    with load_project(destination) as saved:
        assert saved.tile_document.getpixel((999, 999)) == (90, 80, 70, 60)
    builder.undo()
    assert builder._working_image.getpixel((999, 999)) == (3, 5, 7, 120)
    assert builder._load_project(str(destination))
    assert builder._working_image.getpixel((999, 999)) == (90, 80, 70, 60)


def test_document_canvas_preview_and_detail_are_windowed(app):
    image = Image.new("RGBA", (1001, 1001), (12, 24, 36, 80))
    image.putpixel((500, 500), (250, 10, 30, 128))
    document = TileDocument.from_image(image)
    canvas = AtlasCanvas()
    canvas.resize(500, 500)
    path = document.path
    try:
        with patch.object(document, "to_image", side_effect=AssertionError("full allocation")):
            preview, owned = _atlas_canvas_preview(document)
            assert owned and preview.width * preview.height <= 1_000_000
            preview.close()
            canvas.set_image(document, [], take_ownership=True)
            canvas.show()
            app.processEvents()
            canvas._zoomed = True
            canvas.scale(4, 4)
            canvas.centerOn(QPointF(500, 500))
            canvas._schedule_visible_preview()
            for _ in range(500):
                app.processEvents()
                if any(box[0] <= 500 < box[2] and box[1] <= 500 < box[3]
                       for box in canvas._pixmap_item._tiles):
                    break
                QTest.qWait(1)
            assert any(box[0] <= 500 < box[2] and box[1] <= 500 < box[3]
                       for box in canvas._pixmap_item._tiles), (
                           canvas.transform().m11(),
                           canvas.mapToScene(canvas.viewport().rect()).boundingRect(),
                           list(canvas._pixmap_item._tiles),
                       )
            result = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
            result.fill(Qt.GlobalColor.transparent)
            painter = QPainter(result)
            canvas._scene.render(painter, QRectF(0, 0, 1, 1),
                                 QRectF(500, 500, 1, 1),
                                 Qt.AspectRatioMode.IgnoreAspectRatio)
            painter.end()
            assert result.pixelColor(0, 0).getRgb() == (249, 10, 30, 128)
            assert canvas._preview_source is document
    finally:
        canvas._clear_preview_source()
        canvas.close()
        image.close()
    assert not os.path.exists(path)


def test_document_canvas_borrows_without_copying_or_closing_owner(app):
    source = Image.new("RGBA", (1001, 1001), (12, 24, 36, 80))
    document = TileDocument.from_image(source)
    canvas = AtlasCanvas()
    try:
        with patch.object(
                document, "copy",
                side_effect=AssertionError("borrowed canvas must not clone document")):
            canvas.set_image(document, [], borrow_document=True)
            assert canvas._preview_source is document
            canvas._clear_preview_source()
        assert document.getpixel((0, 0)) == (12, 24, 36, 80)
    finally:
        canvas.close()
        document.close()
        source.close()


def test_metadata_load_closes_document_and_reopens_pixels(atlas_builder, tmp_path):
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    builder._autosave()
    _wait_for_project_save(builder)
    from src.ui import texture_atlas_builder as module
    paths = []
    real_load = module.load_project

    def tracked(path):
        project = real_load(path)
        paths.append(project.tile_document.path)
        return project

    with patch.object(module, "load_project", side_effect=tracked):
        metadata = _load_project_metadata(builder._recovery_path)
        assert not os.path.exists(paths[-1])
        with builder._workspace_project_image(metadata) as image:
            assert image.getpixel((0, 0)) == (3, 5, 7, 120)
        assert not os.path.exists(paths[-1])
        with load_project(builder._recovery_path) as saved:
            with Image.new("RGBA", (1, 1), (10, 20, 30, 40)) as pixel:
                saved.tile_document.paste(pixel, (0, 0))
            save_project(builder._recovery_path, saved["source"], saved["size"],
                         saved["regions"], saved["settings"], saved.tile_document)
        with pytest.raises(ValueError, match="changed"):
            builder._workspace_project_image(metadata)


def test_oversized_project_rejected_before_full_image_decode(atlas_builder):
    class Project(dict):
        closed = False

        def close(self):
            self.closed = True

    project = Project(size=[8192, 8192])
    with patch("src.ui.texture_atlas_builder.load_project", return_value=project), \
            patch("src.ui.texture_atlas_builder.decode_project_image") as decode, \
            patch.object(atlas_builder, "_show_error"):
        assert not atlas_builder._load_project("oversized")
    assert project.closed
    decode.assert_not_called()


def test_wide_legacy_atlas_keeps_pillow_history_and_save(atlas_builder, tmp_path):
    builder = atlas_builder
    with Image.new("RGBA", (16384, 64), (3, 5, 7, 120)) as image:
        builder._load_atlas(str(tmp_path / "wide.png"), image)
    assert isinstance(builder._history[-1][0], Image.Image)
    builder._working_image.putpixel((16000, 63), (10, 20, 30, 40))
    builder._push_history()
    builder.undo()
    assert builder._working_image.getpixel((16000, 63)) == (3, 5, 7, 120)
    builder.redo()
    assert builder._working_image.getpixel((16000, 63)) == (10, 20, 30, 40)
    builder._autosave()
    _wait_for_project_save(builder)
    assert not zipfile.is_zipfile(builder._recovery_path)
    assert builder._load_project(str(builder._recovery_path))
    assert builder._working_image.size == (16384, 64)
    assert builder._working_image.getpixel((16000, 63)) == (10, 20, 30, 40)


def test_large_profiled_atlas_keeps_pillow_history_and_export(atlas_builder, tmp_path):
    builder = atlas_builder
    profile = b"synthetic ICC profile"
    with Image.new("RGBA", (1000, 1000), (3, 5, 7, 120)) as image:
        image.info["icc_profile"] = profile
        builder._load_atlas(str(tmp_path / "profile.png"), image)
    assert builder._working_image.info["icc_profile"] == profile
    assert isinstance(builder._history[-1][0], Image.Image)
    builder._working_image.putpixel((0, 0), (10, 20, 30, 40))
    builder._push_history()
    builder.undo()
    builder.redo()
    builder._autosave()
    _wait_for_project_save(builder)
    assert not zipfile.is_zipfile(builder._recovery_path)
    with decode_project_image(load_project(builder._recovery_path)) as saved:
        assert saved.info["icc_profile"] == profile
    output = tmp_path / "profile-export.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "")):
        builder._save_reconstruction()
    for _ in range(1000):
        if builder._export_worker is None:
            break
        QTest.qWait(10)
    assert builder._export_worker is None
    with Image.open(output) as exported:
        assert exported.info["icc_profile"] == profile


@pytest.mark.parametrize("signature", [b"PK\x03\x04", b'{"fo'])
def test_project_digest_rejects_oversized_file_before_hashing(signature):
    from src.ui import texture_atlas_builder as module
    opener = mock_open(read_data=signature)
    with patch("builtins.open", opener), \
            patch.object(module.os, "fstat", return_value=SimpleNamespace(st_size=10**12)):
        with pytest.raises(ValueError, match="size limit"):
            module._project_content_digest("oversized")
    opener().read.assert_called_once_with(4)


def test_large_workspace_member_and_recovery_save_as_v2(atlas_builder, tmp_path):
    builder = atlas_builder
    path = tmp_path / "member.atlas.json"
    regions = [{"name": "Region", "x": 1, "y": 2, "width": 10, "height": 10}]
    with Image.new("RGBA", (1000, 1000), (3, 5, 7, 120)) as image:
        save_project(path, "source.png", image.size, regions, {}, image)
    workspace_path = tmp_path / "workspace.json"
    workspace = builder._create_atlas_workspace([path], workspace_path)
    atlas = workspace["atlases"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._working_image.putpixel((900, 900), (40, 50, 60, 70))
    builder._schedule_autosave()
    builder._autosave()
    _wait_for_project_save(builder)
    recovery = builder._workspace_member_recovery_file(workspace_path, atlas["id"])
    assert zipfile.is_zipfile(recovery)
    with patch.object(builder, "_show_error", side_effect=AssertionError):
        assert builder._save_workspace_member()
    assert zipfile.is_zipfile(path)
    with load_project(path) as saved:
        assert saved.tile_document.getpixel((900, 900)) == (40, 50, 60, 70)
    assert [pair[0] for pair in resolve_region_ids(workspace_path, atlas["id"])] == atlas["region_ids"]


def test_large_export_uses_independent_snapshot(atlas_builder, tmp_path):
    from src.ui import texture_atlas_builder as module
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    entered, release = Event(), Event()
    render = module._render_atlas

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return render(*args, **kwargs)

    target = tmp_path / "export.png"
    with patch.object(module, "_render_atlas", side_effect=blocked), \
            patch.object(module.QFileDialog, "getSaveFileName",
                         return_value=(str(target), "")):
        builder._save_reconstruction()
        try:
            for _ in range(500):
                if entered.is_set():
                    break
                QTest.qWait(10)
            assert entered.is_set()
            assert isinstance(builder._export_worker.snapshot["image"], TileDocument)
            builder._working_image.putpixel((0, 0), (100, 110, 120, 130))
        finally:
            release.set()
        for _ in range(1000):
            if builder._export_worker is None:
                break
            QTest.qWait(10)
        assert builder._export_worker is None
    with Image.open(target) as output:
        assert output.getpixel((0, 0)) == (3, 5, 7, 120)


def test_cancel_large_export_preserves_existing_destination(atlas_builder, tmp_path):
    from src.ui import texture_atlas_builder as module
    builder = atlas_builder
    _large_atlas(builder, tmp_path / "source.png")
    entered, release = Event(), Event()
    export = module.export_document_png

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return export(*args, **kwargs)

    target = tmp_path / "export.png"
    target.write_bytes(b"existing")
    with patch.object(module, "export_document_png", side_effect=blocked), \
            patch.object(module.QFileDialog, "getSaveFileName",
                         return_value=(str(target), "")):
        builder._save_reconstruction()
        try:
            for _ in range(500):
                if entered.is_set():
                    break
                QTest.qWait(10)
            assert entered.is_set()
            builder._cancel_reconstruction_export()
        finally:
            release.set()
        for _ in range(1000):
            if builder._export_worker is None:
                break
            QTest.qWait(10)
        assert builder._export_worker is None
    assert target.read_bytes() == b"existing"
    assert "cancelled" in builder._status.text().lower()


def test_synthetic_4k_builder_history_save_preview_and_export(atlas_builder, tmp_path, rss_sampler):
    """Synthetic flat RGBA workload; timings are not representative benchmarks."""
    baseline_rss, mark_rss = rss_sampler
    start = time.monotonic()
    builder = atlas_builder
    image = Image.new("RGBA", (4096, 4096), (11, 22, 33, 99))
    event_started = time.monotonic()
    event_delay = []
    QTimer.singleShot(0, lambda: event_delay.append(time.monotonic() - event_started))
    builder._load_atlas(str(tmp_path / "synthetic.png"), image)
    image.close()
    QTest.qWait(1)
    assert event_delay
    builder._add_region_from_selection(10, 10, 30, 30)
    builder._regions[0]["locked"] = True
    builder._working_image.putpixel((3000, 3000), (210, 80, 40, 77))
    builder._seam_width.setValue(13)
    builder._push_history()
    assert isinstance(builder._history[-1][0], TileDocument)
    builder.undo()
    assert builder._working_image.getpixel((3000, 3000)) == (11, 22, 33, 99)
    builder.redo()
    assert builder._working_image.getpixel((3000, 3000)) == (210, 80, 40, 77)
    builder._working_image.paste((50, 60, 70, 88), (0, 0, 4096, 4096))
    builder._push_history()
    full_edit = builder._history_deltas[-1]
    assert isinstance(full_edit, TilePatch)
    assert full_edit.count == 256
    assert full_edit.payload_bytes == 4096 * 4096 * 8
    builder.undo()
    assert builder._working_image.getpixel((3000, 3000)) == (210, 80, 40, 77)
    builder.redo()
    assert builder._working_image.getpixel((3000, 3000)) == (50, 60, 70, 88)
    builder.undo()
    builder._autosave()
    _wait_for_project_save(builder)
    assert zipfile.is_zipfile(builder._recovery_path)
    assert builder._load_project(str(builder._recovery_path))
    assert builder._seam_width.value() == 13
    assert builder._regions[0]["locked"]
    assert builder._working_image.getpixel((3000, 3000)) == (210, 80, 40, 77)
    assert isinstance(builder._canvas._preview_source, TileDocument)
    canvas = builder._canvas
    canvas.resize(500, 500)
    canvas.show()
    builder._canvas._zoomed = True
    canvas.resetTransform()
    canvas.scale(2, 2)
    canvas.centerOn(QPointF(3000, 3000))
    canvas._load_visible_preview_tile()
    assert any(box[0] <= 3000 < box[2] and box[1] <= 3000 < box[3]
               for box in canvas._pixmap_item._tiles)
    output = tmp_path / "synthetic-export.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "")), \
            patch.object(builder, "_show_error", side_effect=AssertionError):
        builder._save_reconstruction()
        deadline = time.monotonic() + 120
        while builder._export_worker is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        assert builder._export_worker is None
    with Image.open(output) as exported:
        assert exported.size == (4096, 4096)
        assert exported.getpixel((10, 10)) == (11, 22, 33, 99)
        assert exported.getpixel((3000, 3000)) == (210, 80, 40, 77)
    rss = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
           if resource is not None else "unavailable")
    sampled_rss = mark_rss()
    print(f"\nsynthetic Builder 4K: {time.monotonic() - start:.2f}s, "
          f"baseline RSS {baseline_rss} KiB, sampled peak RSS {sampled_rss} KiB, "
          f"raw ru_maxrss {rss}, initial queued-event delay {event_delay[0]:.2f}s "
          "(Linux RSS units; not a responsiveness acceptance test)")
