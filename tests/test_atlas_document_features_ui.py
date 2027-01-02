"""Synthetic 4K Builder feature regression, not a real-asset benchmark."""
import copy
import hashlib
import time
import zipfile
from unittest.mock import patch

import numpy as np
from PIL import Image
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QMessageBox

from src.core.atlas_document import TileDocument
from src.core.texture_atlas import load_project
from src.ui.atlas_details import validate_layers
from tests.test_atlas_document_workflows import rss_sampler
from tests.test_texture_atlas_ui import _wait_for_project_save, app, atlas_builder


def _wait_until(predicate, label, timeout=120):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(20)
    assert predicate(), f"Timed out waiting for {label}"


def _rgba_digest(image):
    digest = hashlib.sha256()
    for top in range(0, image.height, 128):
        with image.crop((0, top, image.width, min(image.height, top + 128))) as band:
            digest.update(band.tobytes())
    return digest.digest()


def test_synthetic_4k_builder_material_layers_history_recovery_export(
        atlas_builder, tmp_path, rss_sampler):
    baseline_rss, mark_rss = rss_sampler
    started = time.monotonic()
    builder = atlas_builder
    source_path = tmp_path / "synthetic-atlas.png"
    detail_path = tmp_path / "detail.png"
    output_path = tmp_path / "export.png"

    # Varied small patches in a mostly flat synthetic image, not a real asset.
    y, x = np.indices((192, 192))
    pixels = np.empty((192, 192, 4), dtype=np.uint8)
    pixels[:, :, 0] = (x * 3 + y) % 256
    pixels[:, :, 1] = (x + y * 2) % 256
    pixels[:, :, 2] = (x * 2 + y * 3) % 256
    pixels[:, :, 3] = 40 + (x + y) % 200
    with Image.new("RGBA", (4096, 4096), (11, 22, 33, 99)) as source, \
            Image.fromarray(pixels, "RGBA") as patch_image:
        source.paste(patch_image, (220, 220))
        source.putpixel((259, 259), (73, 82, 91, 0))
        source.save(source_path)
    with Image.new("RGBA", (16, 16), (25, 205, 70, 255)) as detail:
        detail.save(detail_path)
    material = Image.new("RGBA", (16, 16), (210, 50, 30, 255))
    material.paste((50, 100, 220, 255), (8, 8, 16, 16))

    errors = []
    try:
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(source_path), "")), \
                patch("src.ui.texture_atlas_builder.QMessageBox.question",
                      return_value=QMessageBox.StandardButton.Yes), \
                patch.object(builder, "_show_error", side_effect=lambda *args: errors.append(args)):
            builder._open_atlas()
        assert not errors
        assert builder._working_image.size == (4096, 4096)
        assert isinstance(builder._history[-1][0], TileDocument)
        original_locked = builder._working_image.getpixel((258, 258))
        original_transparent = builder._working_image.getpixel((259, 259))
        original_material = builder._working_image.getpixel((280, 280))
        assert original_locked == (152, 114, 190, 116)
        assert original_transparent == (73, 82, 91, 0)
        builder._add_region_from_selection(240, 240, 160, 160)
        builder._add_region_from_selection(258, 258, 4, 4)
        builder._regions[1]["locked"] = True
        builder._after_region_change("Protected test region.")
        builder._region_list.setCurrentRow(0)
        builder._material = material
        builder._material_shading.setChecked(False)
        builder._material_offset_x.setValue(3)
        builder._material_preview_timer.stop()
        before_apply = builder._history_index
        builder._apply_material()
        _wait_until(lambda: not builder._material_workers and builder._material_pending is None,
                    "material application")
        assert builder._history_index > before_apply, builder._status.text()
        mapped = builder._working_image.getpixel((280, 280))
        assert mapped == (210, 50, 30, 160)
        assert builder._working_image.getpixel((270, 270)) == (50, 100, 220, 140)
        assert mapped != original_material
        assert mapped[3] == original_material[3]
        assert builder._working_image.getpixel((258, 258)) == original_locked
        assert builder._working_image.getpixel((259, 259)) == original_transparent
        builder.undo()
        assert builder._working_image.getpixel((280, 280)) == original_material
        builder.redo()
        assert builder._working_image.getpixel((280, 280)) == mapped

        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(detail_path), "")), \
                patch.object(builder, "_show_error", side_effect=lambda *args: errors.append(args)):
            builder._import_detail()
        assert not errors and len(builder._detail_layers) == 1
        layers = copy.deepcopy(builder._detail_layers)
        layers[0].update(x=250, y=250)
        validate_layers(layers)
        builder._detail_layers = layers
        builder._detail_commit(0, "Positioned synthetic detail.")
        builder.undo()
        assert builder._detail_layers[0]["x"] == 0
        builder.redo()
        assert builder._detail_layers[0]["x"] == 250
        assert builder._working_image.getpixel((280, 280)) == mapped

        builder._add_region_from_selection(300, 300, 16, 16)
        builder._shading_add.click()
        builder._shading_capture_region()
        builder._shading_strength.setValue(100)
        details = copy.deepcopy(builder._detail_layers)
        shading = copy.deepcopy(builder._shading_layers)
        regions = copy.deepcopy(builder._regions)
        assert len(shading) == 1 and shading[0]["strength"] == 100
        assert shading[0].get("mask")
        builder.undo()
        assert builder._shading_layers[0]["strength"] != 100
        builder.redo()
        assert builder._shading_layers == shading
        assert builder._detail_layers == details
        assert builder._regions == regions
        assert builder._working_image.getpixel((280, 280)) == mapped
        assert builder._working_image.getpixel((258, 258)) == original_locked

        before_recovery = _rgba_digest(builder._canvas._preview_source)
        builder._autosave()
        _wait_for_project_save(builder)
        assert zipfile.is_zipfile(builder._recovery_path)
        with load_project(builder._recovery_path) as saved:
            assert isinstance(saved.tile_document, TileDocument)
            assert saved.tile_document.getpixel((280, 280)) == mapped
            assert saved.tile_document.getpixel((259, 259)) == original_transparent
        assert builder._load_project(str(builder._recovery_path))
        assert builder._detail_layers == details
        assert builder._shading_layers == shading
        assert builder._regions == regions
        assert builder._material_offset_x.value() == 3
        assert not builder._material_shading.isChecked()
        assert builder._working_image.getpixel((280, 280)) == mapped
        assert isinstance(builder._canvas._preview_source, TileDocument)
        assert _rgba_digest(builder._canvas._preview_source) == before_recovery

        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(output_path), "")), \
                patch.object(builder, "_show_error", side_effect=lambda *args: errors.append(args)):
            builder._save_reconstruction()
            assert builder._export_worker is not None
            _wait_until(lambda: builder._export_worker is None, "export")
        assert not errors
        with Image.open(output_path) as exported:
            assert exported.size == (4096, 4096)
            assert exported.mode == "RGBA"
            assert _rgba_digest(exported) == before_recovery
            for point in ((255, 255), (256, 255), (255, 256), (256, 256)):
                alpha = int(pixels[point[1] - 220, point[0] - 220, 3])
                assert exported.getpixel(point) == (25, 205, 70, alpha)
            assert exported.getpixel((258, 258)) == original_locked
            assert exported.getpixel((259, 259)) == original_transparent
            assert exported.getpixel((280, 280)) == (210, 50, 30, 160)
            assert exported.getpixel((270, 270)) == (50, 100, 220, 140)
            assert exported.getpixel((305, 305)) == (255, 255, 255, 210)
            assert exported.getpixel((4000, 4000)) == (11, 22, 33, 99)
    finally:
        builder._material_preview_timer.stop()
        if builder._export_worker is not None:
            builder._cancel_reconstruction_export()
            _wait_until(lambda: builder._export_worker is None, "export cleanup")
        if builder._material_workers:
            builder._cancel_material_preview()
            _wait_until(lambda: not builder._material_workers, "material cleanup")
        print(f"\nsynthetic 4K Builder features: {time.monotonic() - started:.2f}s; "
              f"baseline RSS {baseline_rss} KiB; sampled peak RSS {mark_rss()} KiB "
              "(Linux; synthetic workload, not acceptance)")
