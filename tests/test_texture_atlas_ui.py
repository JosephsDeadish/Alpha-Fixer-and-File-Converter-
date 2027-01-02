import copy
import base64
import io
import os
from threading import Event
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
import pytest
from PyQt6 import sip
from PyQt6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent, QImage, QPainter, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGroupBox, QMessageBox

from src.core.settings_manager import SettingsManager
from src.core.tim_handler import load_tim, save_tim
from src.core.texture_atlas import (
    AtlasDetectionCancelled, _region_shape_mask, decode_project_image, load_project,
    save_project,
)
from src.core.texture_atlas_presets import MATERIAL_PRESET_DEFAULTS
from src.core.texture_atlas_asset_library import (
    create_asset, empty_asset_library, load_asset_library,
)
from src.ui.atlas_details import import_layer
from src.core.texture_atlas_workspace import (
    read_workspace, read_workspace_links, read_workspace_layout_template,
    resolve_region_ids, write_workspace_links, write_workspace_layout_template,
)
from src.ui.main_window import MainWindow
from src.ui.texture_atlas_builder import AtlasCanvas, TextureAtlasBuilder
from src.ui.theme_engine import DEFAULT_THEME, build_stylesheet


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def atlas_builder(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = TextureAtlasBuilder(settings)
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    pixels = np.zeros((20, 24, 4), dtype=np.uint8)
    pixels[2:18, 2:22] = (70, 90, 110, 180)
    image = Image.fromarray(pixels, "RGBA")
    widget._load_atlas(str(tmp_path / "source.png"), image)
    try:
        yield widget
    finally:
        widget.close()
        _wait_for_project_save(widget)
        _wait_for_material(widget)
        sip.delete(widget)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def _wait_for_project_save(builder):
    for _ in range(1000):
        if builder._project_save_worker is None and not builder._project_save_pending:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for atlas project save")


def _wait_for_material(builder):
    for _ in range(500):
        if not builder._material_workers and builder._material_pending is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for material processing")


def _wait_for_export(builder):
    for _ in range(500):
        if builder._export_worker is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for atlas export")


def _wait_for_seam(builder):
    for _ in range(500):
        if builder._seam_worker is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for seam correction")


def test_standalone_tab_region_edit_material_undo_redo_and_recovery(
        app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 10, 10)
    region = builder._regions[0]
    assert region["x"] == 2 and region["width"] == 10
    assert builder._region_list.count() == 1

    builder._material = Image.new("RGBA", (2, 2), (220, 30, 40, 255))
    builder._material_shading.setChecked(False)
    builder._material_offset_x.setValue(3)
    builder._tile_columns.setValue(5)
    builder._tile_rows.setValue(2)
    builder._tile_mirror_x.setChecked(True)
    builder._apply_material()
    _wait_for_material(builder)
    assert builder._working_image.getpixel((4, 4)) == (220, 30, 40, 180)
    builder.undo()
    assert builder._working_image.getpixel((4, 4)) == (70, 90, 110, 180)
    builder.redo()
    assert builder._working_image.getpixel((4, 4)) == (220, 30, 40, 180)

    builder._recovery_path = tmp_path / "recovery.atlas.json"
    builder._autosave()
    _wait_for_project_save(builder)
    assert builder._recovery_path.is_file()
    builder._regions[0]["name"] = "changed"
    builder._load_project(str(builder._recovery_path))
    assert builder._regions[0]["name"] == "Region 1"
    assert builder._working_image.getpixel((4, 4)) == (220, 30, 40, 180)
    assert builder._material_offset_x.value() == 3
    assert builder._material_shading.isChecked() is False
    assert builder._tile_columns.value() == 5
    assert builder._tile_rows.value() == 2
    assert builder._tile_mirror_x.isChecked() is True
    assert builder._tile_mirror_y.isChecked() is False
    assert builder._tile_radial.isChecked() is False


def test_legacy_or_invalid_tiling_settings_restore_safe_defaults(atlas_builder):
    builder = atlas_builder
    builder._tile_columns.setValue(6)
    builder._tile_rows.setValue(4)
    builder._tile_mirror_x.setChecked(True)
    builder._tile_mirror_y.setChecked(True)

    builder._restore_project_settings({})

    assert builder._tile_columns.value() == 3
    assert builder._tile_rows.value() == 3
    assert builder._tile_mirror_x.isChecked() is False
    assert builder._tile_mirror_y.isChecked() is False
    assert builder._tile_radial.isChecked() is False

    builder._restore_project_settings({
        "tile_columns": True,
        "tile_rows": 99,
        "tile_mirror_x": "yes",
        "tile_mirror_y": True,
    })

    assert builder._tile_columns.value() == 3
    assert builder._tile_rows.value() == 8
    assert builder._tile_mirror_x.isChecked() is False
    assert builder._tile_mirror_y.isChecked() is True
    assert builder._tile_radial.isChecked() is False


def test_radial_tiling_controls_refresh_preview_and_persist(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._tile_radial.setChecked(True)
    builder._tile_radial_segments.setValue(4)
    assert not builder._tile_columns.isEnabled()
    assert not builder._tile_mirror_x.isEnabled()
    assert builder._tile_radial_segments.isEnabled()

    builder._show_tiling_preview()
    assert builder._preview_image.size == builder._working_image.size
    assert "4 sectors" in builder._status.text()

    settings = builder._project_settings()
    assert settings["tile_radial"] is True
    assert settings["tile_radial_segments"] == 4
    builder._restore_project_settings({})
    assert builder._tile_radial.isChecked() is False
    assert builder._tile_radial_segments.value() == 8
    assert builder._tile_columns.isEnabled()
    assert not builder._tile_radial_segments.isEnabled()
    builder._restore_project_settings({
        "tile_radial": True,
        "tile_radial_segments": 12,
    })
    assert builder._tile_radial.isChecked() is True
    assert builder._tile_radial_segments.value() == 12

    builder._recovery_path = tmp_path / "radial-recovery.atlas.json"
    builder._autosave()
    _wait_for_project_save(builder)
    builder._tile_radial.setChecked(False)
    builder._load_project(str(builder._recovery_path))
    assert builder._tile_radial.isChecked() is True
    assert builder._tile_radial_segments.value() == 12


def test_invalid_radial_tiling_settings_restore_safe_defaults(atlas_builder):
    builder = atlas_builder
    builder._tile_radial.setChecked(True)
    builder._tile_radial_segments.setValue(16)
    builder._restore_project_settings({
        "tile_radial": "yes",
        "tile_radial_segments": True,
    })
    assert builder._tile_radial.isChecked() is False
    assert builder._tile_radial_segments.value() == 8


def test_resizing_detected_mask_region_updates_persisted_shape(atlas_builder, tmp_path):
    builder = atlas_builder
    region = {
        "name": "Island", "group": "", "locked": False,
        "x": 2, "y": 2, "width": 8, "height": 8,
        "mask_runs": [[0, 1, 7], [1, 0, 8], [2, 1, 7], [3, 2, 6]],
    }
    builder._regions = [region]
    builder._selected = 0
    builder._refresh_region_list()

    builder._region_spins["width"].setValue(5)

    assert region["width"] == 5
    assert region["mask_runs"]
    assert all(0 <= y < region["height"] and 0 <= left < right <= region["width"]
               for y, left, right in region["mask_runs"])
    builder._recovery_path = tmp_path / "mask-recovery.atlas.json"
    builder._autosave()
    _wait_for_project_save(builder)
    assert load_project(builder._recovery_path)["regions"] == [region]


def test_seam_tiling_reconstruction_and_locked_region_protection(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    builder._region_locked.setChecked(True)
    builder._wrap_horizontal.setChecked(True)
    builder._wrap_vertical.setChecked(True)
    before = np.asarray(builder._working_image).copy()
    builder._correct_seams()
    _wait_for_seam(builder)
    assert np.array_equal(
        np.asarray(builder._working_image)[2:10, 2:10],
        before[2:10, 2:10],
    )
    builder._show_tiling_preview()
    assert builder._preview_image.size == (72, 60)
    builder._restore_atlas_view()

    target = tmp_path / "reconstructed.png"
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
        return_value=(str(target), "PNG Image (*.png)"),
    ):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(target) as reconstructed:
        assert reconstructed.size == builder._working_image.size
        assert np.array_equal(np.asarray(reconstructed), np.asarray(builder._working_image))


def test_export_texture_lods_preserves_source_and_refuses_overwrite(
        atlas_builder, tmp_path):
    builder = atlas_builder
    source_before = np.asarray(builder._working_image).copy()
    output = tmp_path / "lod"
    output.mkdir()
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getInt",
            return_value=(2, True)), patch(
            "src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory",
            return_value=str(output)):
        builder._export_texture_lods()
    first = output / "source_LOD01.png"
    second = output / "source_LOD02.png"
    assert first.exists() and second.exists()
    with Image.open(first) as image:
        assert image.size == (12, 10)
        with builder._working_image.getchannel("A") as alpha:
            with alpha.resize(image.size, Image.Resampling.NEAREST) as expected_alpha:
                assert np.array_equal(
                    np.asarray(image)[:, :, 3], np.asarray(expected_alpha),
                )
    assert np.array_equal(np.asarray(builder._working_image), source_before)

    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getInt",
            return_value=(2, True)), patch(
            "src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory",
            return_value=str(output)), patch.object(builder, "_show_error") as show_error:
        builder._export_texture_lods()
    show_error.assert_called_once()
    assert np.array_equal(np.asarray(builder._working_image), source_before)


def test_queued_multi_edge_correction_protects_locks_and_supports_undo(atlas_builder):
    builder = atlas_builder
    builder._regions = [
        {"name": "corner", "x": 2, "y": 2, "width": 4, "height": 4,
         "locked": False},
        {"name": "right", "x": 10, "y": 2, "width": 4, "height": 4,
         "locked": False},
        {"name": "bottom", "x": 2, "y": 12, "width": 4, "height": 4,
         "locked": False},
    ]
    draw = ImageDraw.Draw(builder._working_image)
    draw.rectangle((2, 2, 5, 5), fill=(20, 40, 60, 180))
    draw.rectangle((10, 2, 13, 5), fill=(220, 180, 140, 180))
    draw.rectangle((2, 12, 5, 15), fill=(100, 160, 220, 180))
    builder._selected = 0
    builder._refresh_region_list()
    builder._refresh_canvas()
    builder._reset_history()
    builder._seam_width.setValue(2)
    builder._seam_strength.setValue(50)

    def select_link(first, first_edge, second, second_edge):
        builder._linked_first_region.setCurrentIndex(
            builder._linked_first_region.findData(first)
        )
        builder._linked_first_edge.setCurrentIndex(
            builder._linked_first_edge.findData(first_edge)
        )
        builder._linked_second_region.setCurrentIndex(
            builder._linked_second_region.findData(second)
        )
        builder._linked_second_edge.setCurrentIndex(
            builder._linked_second_edge.findData(second_edge)
        )
        builder._queue_linked_region_edge()

    select_link(0, "right", 1, "left")
    select_link(0, "bottom", 2, "top")
    assert builder._seam_link_list.count() == 2
    builder._regions[0]["locked"] = True
    before = np.asarray(builder._working_image).copy()

    builder._blend_queued_seam_links()
    corrected = np.asarray(builder._working_image)
    assert np.array_equal(corrected[2:6, 2:6], before[2:6, 2:6])
    assert not np.array_equal(corrected[2, 10, :3], before[2, 10, :3])
    assert not np.array_equal(corrected[12, 2, :3], before[12, 2, :3])
    assert np.array_equal(corrected[..., 3], before[..., 3])

    builder.undo()
    assert np.array_equal(np.asarray(builder._working_image), before)
    assert len(builder._seam_links) == 2


@pytest.mark.parametrize("template", [False, True])
def test_queued_seam_links_project_and_recovery_round_trip(atlas_builder, tmp_path, template):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._add_region_from_selection(10, 2, 4, 4)
    builder._linked_first_region.setCurrentIndex(builder._linked_first_region.findData(0))
    builder._linked_second_region.setCurrentIndex(builder._linked_second_region.findData(1))
    builder._linked_first_edge.setCurrentIndex(builder._linked_first_edge.findData("right"))
    builder._linked_second_edge.setCurrentIndex(builder._linked_second_edge.findData("left"))
    builder._linked_reverse.setChecked(True)
    builder._autosave_timer.stop()
    builder._queue_linked_region_edge()
    assert builder._autosave_timer.isActive()
    expected = [(0, "right", 1, "left", True)]
    builder._autosave()
    _wait_for_project_save(builder)
    assert load_project(builder._recovery_path)["settings"]["seam_links"] == [
        [0, "right", 1, "left", True]
    ]

    path = tmp_path / "saved.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(path), "")):
        builder._save_project_dialog_impl(template=template)
        _wait_for_project_save(builder)
    for saved in (path, builder._recovery_path):
        builder._clear_queued_seam_links()
        builder._load_project(str(saved))
        assert builder._seam_links == expected
        assert builder._seam_link_list.count() == 1
        assert "reversed" in builder._seam_link_list.item(0).text()

    builder._delete_region()
    assert builder._seam_links == []
    builder.undo()
    assert builder._seam_links == expected


def test_queued_seam_link_edits_participate_in_undo_redo(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._add_region_from_selection(10, 2, 4, 4)
    builder._linked_first_region.setCurrentIndex(
        builder._linked_first_region.findData(0)
    )
    builder._linked_second_region.setCurrentIndex(
        builder._linked_second_region.findData(1)
    )
    builder._linked_second_edge.setCurrentIndex(
        builder._linked_second_edge.findData("right")
    )
    builder._queue_linked_region_edge()
    link = (0, "left", 1, "right", False)
    assert builder._seam_links == [link]
    builder.undo()
    assert builder._seam_links == []
    builder.redo()
    assert builder._seam_links == [link]

    builder._seam_link_list.setCurrentRow(0)
    builder._remove_queued_seam_link()
    assert builder._seam_links == []
    builder.undo()
    assert builder._seam_links == [link]
    builder._clear_queued_seam_links()
    assert builder._seam_links == []
    builder.undo()
    assert builder._seam_links == [link]


def test_invalid_and_legacy_seam_link_settings(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._add_region_from_selection(10, 2, 4, 4)
    valid = [0, "top", 1, "bottom", False]
    builder._restore_project_settings({"seam_links": [
        valid, None, {}, [], [0, "top", 1, "bottom"],
        [True, "top", 1, "bottom", False],
        [-1, "top", 1, "bottom", False],
        [0, "top", 2, "bottom", False],
        [0, [], 1, "bottom", False],
        [0, "TOP", 1, "bottom", False],
        [0, "top", 1, "bad", False],
        [0, "top", 1, "bottom", 1],
        [0, "top", 1, "bottom", False, "extra"],
    ]})
    assert builder._seam_links == [tuple(valid)]
    assert builder._seam_link_list.count() == 1

    path = tmp_path / "invalid-links.atlas.json"
    save_project(path, builder._source_path, builder._source_image.size, builder._regions,
                 {"seam_links": [valid, [0, "top", 99, "bottom", False]]},
                 builder._working_image)
    builder._load_project(str(path))
    assert builder._seam_links == [tuple(valid)]

    save_project(path, builder._source_path, builder._source_image.size, builder._regions,
                 {}, builder._working_image)
    builder._load_project(str(path))
    assert builder._seam_links == []

    for settings in ({"seam_links": "invalid"}, {"seam_links": {}}, {}):
        builder._seam_links = [tuple(valid)]
        builder._restore_project_settings(settings)
        assert builder._seam_links == []
        assert builder._seam_link_list.count() == 0


def test_removing_and_clearing_seam_links_schedule_recovery(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._seam_links = [(0, "top", 0, "bottom", False)] * 2
    builder._refresh_queued_seam_link_list()
    builder._seam_link_list.setCurrentRow(0)
    builder._autosave_timer.stop()
    builder._remove_queued_seam_link()
    assert builder._autosave_timer.isActive()
    builder._autosave()
    _wait_for_project_save(builder)
    assert len(load_project(builder._recovery_path)["settings"]["seam_links"]) == 1
    builder._autosave_timer.stop()
    builder._clear_queued_seam_links()
    assert builder._autosave_timer.isActive()
    builder._autosave()
    _wait_for_project_save(builder)
    assert load_project(builder._recovery_path)["settings"]["seam_links"] == []


def test_detection_limit_reports_error_without_discarding_existing_regions(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    original_regions = [region.copy() for region in builder._regions]
    with patch("src.core.texture_atlas.detect_atlas_cells", return_value=[]), \
            patch("src.core.texture_atlas.MAX_ISLAND_PIXELS", 10), \
            patch.object(builder, "_show_error") as error:
        builder._detect()
    assert builder._regions == original_regions
    assert error.call_count == 1
    assert "manual selection" in str(error.call_args.args[1])


def test_detection_controls_forward_defaults_and_adjusted_values(atlas_builder):
    builder = atlas_builder
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=[]) as detect:
        builder._detect()
        detect.assert_called_once_with(
            builder._working_image, min_size=4, alpha_threshold=8,
            seam_tolerance=0.98, opaque_gutters=True,
            opaque_color_tolerance=0,
            opaque_background_seeded=False, opaque_background_tolerance=48,
            opaque_gradient_tolerance=16,
        )
        builder._detect_min.setValue(7)
        builder._detect_alpha.setValue(180)
        builder._detect_tolerance.setValue(98.5)
        builder._detect_opaque_gutters.setChecked(False)
        builder._detect_color_tolerance.setValue(4)
        builder._detect()
        detect.assert_called_with(
            builder._working_image, min_size=7, alpha_threshold=180,
            seam_tolerance=0.985, opaque_gutters=False,
            opaque_color_tolerance=4,
            opaque_background_seeded=False, opaque_background_tolerance=48,
            opaque_gradient_tolerance=16,
        )


def _wait_for_detection(app, builder, timeout=3):
    deadline = time.monotonic() + timeout
    while builder._detection_worker is not None and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    app.processEvents()
    return builder._detection_worker is None


def test_hd_detection_runs_off_ui_thread_and_preserves_review_until_completion(
        app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._load_atlas(
        str(tmp_path / "hd.png"), Image.new("RGBA", (1024, 1024), (20, 30, 40, 255))
    )
    builder._add_region_from_selection(2, 2, 4, 4)
    original_regions = copy.deepcopy(builder._regions)
    original_pixels = builder._working_image.tobytes()
    started, release = Event(), Event()

    def delayed_detection(image, **options):
        started.set()
        assert release.wait(2)
        assert options["cancel_event"] is not None
        return [{"name": "Review me", "x": 12, "y": 14, "width": 24, "height": 18}]

    try:
        with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=delayed_detection):
            builder._detect()
            assert started.wait(1)
            assert not builder._btn_detect.isEnabled()
            assert not builder._btn_cancel_detection.isHidden()
            assert builder._regions == original_regions
            assert builder._pending_detection_candidates is None
            assert builder._working_image.tobytes() == original_pixels
            release.set()
            assert _wait_for_detection(app, builder)
    finally:
        release.set()
        if builder._detection_worker is not None:
            builder._invalidate_detection_request()
            assert _wait_for_detection(app, builder)

    assert builder._regions == original_regions
    assert builder._pending_detection_candidates[0]["name"] == "Review me"
    assert builder._detection_review_list.count() == 1
    assert builder._btn_detect.isEnabled()


def test_hd_detection_settings_change_cancels_stale_candidates(app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._load_atlas(
        str(tmp_path / "hd.png"), Image.new("RGBA", (1024, 1024), (20, 30, 40, 255))
    )
    builder._add_region_from_selection(2, 2, 4, 4)
    original_regions = copy.deepcopy(builder._regions)
    started = Event()

    def cancellable_detection(_image, **options):
        started.set()
        cancel_event = options["cancel_event"]
        while not cancel_event.wait(0.01):
            pass
        raise AtlasDetectionCancelled()

    try:
        with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=cancellable_detection):
            builder._detect()
            assert started.wait(1)
            builder._detect_min.setValue(builder._detect_min.value() + 1)
            assert _wait_for_detection(app, builder)
    finally:
        if builder._detection_worker is not None:
            builder._invalidate_detection_request()
            assert _wait_for_detection(app, builder)

    assert builder._regions == original_regions
    assert builder._pending_detection_candidates is None
    assert "settings changed" in builder._status.text().lower()
    assert builder._btn_detect.isEnabled()


def test_hd_detection_atlas_replacement_discards_old_snapshot_result(
        app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._load_atlas(
        str(tmp_path / "first.png"), Image.new("RGBA", (1024, 1024), (20, 30, 40, 255))
    )
    started = Event()

    def cancellable_detection(_image, **options):
        started.set()
        cancel_event = options["cancel_event"]
        while not cancel_event.wait(0.01):
            pass
        raise AtlasDetectionCancelled()

    try:
        with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=cancellable_detection):
            builder._detect()
            assert started.wait(1)
            builder._load_atlas(
                str(tmp_path / "replacement.png"),
                Image.new("RGBA", (64, 48), (60, 70, 80, 255)),
            )
            assert _wait_for_detection(app, builder)
    finally:
        if builder._detection_worker is not None:
            builder._invalidate_detection_request()
            assert _wait_for_detection(app, builder)

    assert builder._working_image.size == (64, 48)
    assert builder._pending_detection_candidates is None
    assert builder._status.text().startswith("Loaded replacement.png")
    assert builder._btn_detect.isEnabled()


def test_closing_builder_cancels_and_drains_hd_detection(app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._load_atlas(
        str(tmp_path / "hd.png"), Image.new("RGBA", (1024, 1024), (20, 30, 40, 255))
    )
    started = Event()

    def cancellable_detection(_image, **options):
        started.set()
        options["cancel_event"].wait(2)
        raise AtlasDetectionCancelled()

    try:
        with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=cancellable_detection):
            builder._detect()
            assert started.wait(1)
            assert builder.close() is False
            assert builder._working_image is not None
            assert _wait_for_detection(app, builder)
        assert builder._working_image is None
    finally:
        if builder._detection_worker is not None:
            builder._invalidate_detection_request()
            assert _wait_for_detection(app, builder)


def test_detection_thresholds_change_real_scan_results(atlas_builder):
    builder = atlas_builder
    builder._detect_review_candidates.setChecked(False)
    builder._detect()
    assert len(builder._regions) == 1
    original = copy.deepcopy(builder._regions)
    builder._detect_alpha.setValue(180)
    builder._detect()
    assert builder._regions == original
    builder._detect_alpha.setValue(8)
    builder._detect_min.setValue(21)
    builder._detect()
    assert builder._regions == original


def test_opaque_gutter_control_changes_real_scan_results(atlas_builder, tmp_path):
    builder = atlas_builder
    rng = np.random.default_rng(42)
    pixels = np.full((24, 24, 4), (20, 110, 220, 255), dtype=np.uint8)
    for y in (2, 14):
        for x in (2, 14):
            pixels[y:y + 8, x:x + 8, :3] = rng.integers(
                40, 220, (8, 8, 3), dtype=np.uint8,
            )
    builder._load_atlas(str(tmp_path / "opaque.png"), Image.fromarray(pixels, "RGBA"))
    builder._detect_review_candidates.setChecked(False)
    builder._detect()
    assert len(builder._regions) == 4
    original = copy.deepcopy(builder._regions)
    builder._detect_opaque_gutters.setChecked(False)
    builder._detect()
    assert builder._regions == original


def test_opaque_color_tolerance_control_changes_real_scan_results(
        atlas_builder, tmp_path, monkeypatch):
    builder = atlas_builder
    pixels = np.full((14, 14, 4), (7, 11, 13, 255), dtype=np.uint8)
    pixels[2:5, 2:5] = (200, 40, 30, 255)
    pixels[4:8, 2:9] = (200, 40, 30, 255)
    pixels[0, 0, :3] = (11, 15, 17)
    builder._load_atlas(str(tmp_path / "noisy-border.png"), Image.fromarray(pixels, "RGBA"))
    builder._detect_review_candidates.setChecked(False)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    builder._detect()
    assert builder._regions == []
    builder._detect_color_tolerance.setValue(4)
    builder._detect()
    assert [(region["x"], region["y"], region["width"], region["height"])
            for region in builder._regions] == [(2, 2, 7, 6)]


def test_border_seeded_controls_detect_gradient_background_and_persist(
        atlas_builder, tmp_path, monkeypatch):
    builder = atlas_builder
    seeded_tooltip = builder._detect_border_seeded.toolTip().lower()
    assert "first" in seeded_tooltip
    assert "fall back" in seeded_tooltip
    assert "enclosed" in seeded_tooltip and "holes" in seeded_tooltip
    assert "manual correction" in seeded_tooltip
    height, width = 24, 28
    y, x = np.indices((height, width))
    pixels = np.empty((height, width, 4), dtype=np.uint8)
    pixels[:, :, 0] = 18 + x // 3
    pixels[:, :, 1] = 32 + y // 3
    pixels[:, :, 2] = 48 + (x + y) // 6
    pixels[:, :, 3] = 255
    pixels[5:17, 7:19, :3] = (180, 90, 45)
    builder._load_atlas(str(tmp_path / "gradient.png"), Image.fromarray(pixels, "RGBA"))
    builder._detect_review_candidates.setChecked(False)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    builder._detect()
    assert builder._regions == []
    builder._detect_advanced_group.setChecked(True)
    builder._detect_background_tolerance.setValue(24)
    builder._detect_gradient_tolerance.setValue(4)
    builder._detect()
    assert [(region["x"], region["y"], region["width"], region["height"])
            for region in builder._regions] == [(7, 5, 12, 12)]

    settings = builder._project_settings()
    assert settings["opaque_background_seeded"]
    assert settings["opaque_background_tolerance"] == 24
    assert settings["opaque_gradient_tolerance"] == 4
    builder._detect_border_seeded.setChecked(False)
    builder._restore_project_settings(settings)
    assert builder._detect_border_seeded.isChecked()
    assert builder._detect_background_tolerance.value() == 24
    assert builder._detect_gradient_tolerance.value() == 4


@pytest.mark.parametrize("template", [False, True])
def test_detection_settings_round_trip_project_and_template(atlas_builder, tmp_path, template):
    builder = atlas_builder
    builder._detect_min.setValue(12)
    builder._detect_alpha.setValue(31)
    builder._detect_tolerance.setValue(98.5)
    builder._detect_opaque_gutters.setChecked(False)
    builder._detect_color_tolerance.setValue(12)
    assert builder._autosave_timer.isActive()
    path = tmp_path / "saved.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(path), "")):
        builder._save_project_dialog_impl(template=template)
        _wait_for_project_save(builder)
    assert load_project(path)["settings"]["seam_tolerance"] == 98.5
    builder._detect_min.setValue(1)
    builder._detect_alpha.setValue(0)
    builder._detect_tolerance.setValue(0)
    builder._detect_opaque_gutters.setChecked(True)
    builder._detect_color_tolerance.setValue(0)
    builder._load_project(str(path))
    assert (builder._detect_min.value(), builder._detect_alpha.value(),
            builder._detect_tolerance.value(), builder._detect_opaque_gutters.isChecked(),
            builder._detect_color_tolerance.value()) == (12, 31, 98.5, False, 12)


def test_legacy_and_invalid_detection_settings_restore_safely(atlas_builder):
    builder = atlas_builder
    builder._restore_project_settings({
        "detection_min": 7, "alpha_threshold": 11, "seam_tolerance": 99,
    })
    assert (builder._detect_min.value(), builder._detect_alpha.value(),
            builder._detect_tolerance.value(), builder._detect_opaque_gutters.isChecked()) == (
                7, 11, 99, True)
    builder._restore_project_settings({
        "detection_min": True, "alpha_threshold": 10**100,
        "seam_tolerance": float("nan"), "opaque_gutters": "false",
        "opaque_color_tolerance": True,
    })
    assert (builder._detect_min.value(), builder._detect_alpha.value(),
            builder._detect_tolerance.value(), builder._detect_opaque_gutters.isChecked(),
            builder._detect_color_tolerance.value()) == (4, 8, 98, True, 0)
    builder._detect_opaque_gutters.setChecked(False)
    builder._restore_project_settings({})
    assert builder._detect_opaque_gutters.isChecked()


def test_detection_settings_round_trip_recovery(atlas_builder):
    builder = atlas_builder
    builder._detect_tolerance.setValue(95.25)
    builder._detect_opaque_gutters.setChecked(False)
    builder._detect_color_tolerance.setValue(27)
    builder._autosave()
    _wait_for_project_save(builder)
    builder._detect_tolerance.setValue(0)
    builder._detect_opaque_gutters.setChecked(True)
    builder._detect_color_tolerance.setValue(0)
    builder._load_project(str(builder._recovery_path))
    assert builder._detect_tolerance.value() == 95.25
    assert not builder._detect_opaque_gutters.isChecked()
    assert builder._detect_color_tolerance.value() == 27


def test_detection_failure_keeps_selection_regions_and_history(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    regions = builder._regions
    selected = builder._selected
    history_index = builder._history_index
    with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=ValueError("broken")), \
            patch.object(builder, "_show_error") as error:
        builder._detect()
    assert builder._regions is regions
    assert builder._selected == selected
    assert builder._history_index == history_index
    error.assert_called_once()


def test_detection_review_corrects_false_positives_and_is_undoable(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 5, 5)
    original = [dict(region) for region in builder._regions]
    history = (builder._history_index, len(builder._history))
    candidates = [
        {"name": "Region 1", "x": 2, "y": 2, "width": 4, "height": 4},
        {"name": "Region 2", "x": 12, "y": 2, "width": 4, "height": 4},
    ]
    builder._detect_review_candidates.setChecked(True)
    settings = builder._project_settings()
    assert settings["detection_review_candidates"]
    with patch(
            "src.ui.texture_atlas_builder.detect_regions",
            return_value=[dict(item) for item in candidates]):
        builder._detect()
    assert builder._regions == original
    assert (builder._history_index, len(builder._history)) == history
    assert builder._detection_review_list.count() == 2
    builder._detection_review_list.item(1).setCheckState(Qt.CheckState.Unchecked)
    builder._accept_detection_candidates()
    assert [(region["x"], region["y"]) for region in builder._regions] == [(1, 1), (2, 2)]
    assert builder._history_index == history[0] + 1
    builder.undo()
    assert builder._regions == original
    builder.redo()
    assert [(region["x"], region["y"]) for region in builder._regions] == [(1, 1), (2, 2)]

    accepted = [dict(region) for region in builder._regions]
    history = (builder._history_index, len(builder._history))
    with patch(
            "src.ui.texture_atlas_builder.detect_regions",
            return_value=[dict(item) for item in candidates]):
        builder._detect()
    builder._discard_detection_candidates()
    assert builder._regions == accepted
    assert (builder._history_index, len(builder._history)) == history
    restored = builder._project_settings()
    builder._detect_review_candidates.setChecked(False)
    builder._restore_project_settings(restored)
    assert builder._detect_review_candidates.isChecked()


def test_detection_review_actions_follow_checked_candidates(atlas_builder):
    builder = atlas_builder
    candidates = [
        {"name": "First", "x": 1, "y": 1, "width": 4, "height": 4},
        {"name": "Second", "x": 8, "y": 1, "width": 4, "height": 4},
    ]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    review = builder._detection_review_list
    assert builder._detection_review_count.text() == "2 of 2 candidates checked"
    review.item(0).setCheckState(Qt.CheckState.Unchecked)
    review.item(1).setCheckState(Qt.CheckState.Unchecked)
    assert builder._detection_review_count.text() == "0 of 2 candidates checked"
    assert not builder._btn_accept_detection.isEnabled()
    assert not builder._btn_replace_detection.isEnabled()
    assert builder._btn_discard_detection.isEnabled()
    review.item(1).setCheckState(Qt.CheckState.Checked)
    assert builder._detection_review_count.text() == "1 of 2 candidates checked"
    assert builder._btn_accept_detection.isEnabled()
    assert builder._btn_replace_detection.isEnabled()


def test_merge_real_opaque_candidates_review_apply_and_export(atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((18, 18, 4), (7, 11, 13, 255), dtype=np.uint8)
    y, x = np.indices((18, 18))
    first = (((y >= 2) & (y < 5) & (x >= 2) & (x < 11))
             | ((y >= 5) & (y < 10) & (x >= 2) & (x < 5)))
    second = (((y >= 7) & (y < 14) & (x >= 12) & (x < 15))
              | ((y >= 11) & (y < 14) & (x >= 7) & (x < 15)))
    pixels[first | second] = (24, 27, 29, 255)
    pixels[3, 3] = (7, 11, 13, 255)
    pixels[5, 2, 3] = 100
    with Image.fromarray(pixels, "RGBA") as image:
        builder._load_atlas(str(tmp_path / "source.png"), image)
    builder._detect()
    assert len(builder._pending_detection_candidates) == 2
    assert builder._btn_merge_detection.isEnabled()
    history = (builder._history_index, len(builder._history))
    builder._btn_merge_detection.click()
    assert len(builder._pending_detection_candidates) == 1
    assert not builder._btn_merge_detection.isEnabled()
    assert not builder._regions
    assert (builder._history_index, len(builder._history)) == history
    preview = builder._canvas._detection_candidate_preview_item.pixmap().toImage()
    assert preview.pixelColor(1, 1).alpha() == 0
    assert preview.pixelColor(0, 0).alpha() == 112
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    builder._btn_accept_detection.click()
    accepted = copy.deepcopy(builder._regions)
    builder.undo()
    assert not builder._regions
    builder.redo()
    assert builder._regions == accepted
    builder._region_list.setCurrentRow(0)
    builder._material = Image.new("RGBA", (2, 2), (220, 30, 40, 255))
    builder._material_shading.setChecked(False)
    builder._apply_material()
    _wait_for_material(builder)
    assert builder._working_image.getpixel((2, 5)) == (220, 30, 40, 100)
    assert builder._working_image.getpixel((3, 3)) == tuple(pixels[3, 3])
    assert builder._working_image.getpixel((9, 8)) == tuple(pixels[8, 9])
    assert builder._working_image.getpixel((13, 8)) == (220, 30, 40, 255)
    output = tmp_path / "merged.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(output) as exported:
        np.testing.assert_array_equal(np.asarray(exported), np.asarray(builder._working_image))


def test_merge_review_preserves_unchecked_and_failure_is_atomic(atlas_builder):
    builder = atlas_builder
    candidates = [
        {"name": "First", "x": 1, "y": 1, "width": 4, "height": 4},
        {"name": "Skipped", "x": 7, "y": 1, "width": 4, "height": 4},
        {"name": "Last", "x": 13, "y": 1, "width": 4, "height": 4},
    ]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    review = builder._detection_review_list
    review.item(1).setCheckState(Qt.CheckState.Unchecked)
    review.setCurrentRow(2)
    before = copy.deepcopy(builder._pending_detection_candidates)
    preview = builder._canvas._detection_candidate_preview_item
    with patch("src.ui.texture_atlas_builder.merge_candidate_regions",
               side_effect=ValueError("run limit")):
        builder._btn_merge_detection.click()
    assert builder._pending_detection_candidates == before
    assert review.currentRow() == 2
    assert builder._canvas._detection_candidate_preview_item is preview
    assert "review unchanged" in builder._status.text()
    builder._btn_merge_detection.click()
    assert len(builder._pending_detection_candidates) == 2
    assert builder._pending_detection_candidates[1] == before[1]
    assert review.item(0).checkState() == Qt.CheckState.Checked
    assert review.item(1).checkState() == Qt.CheckState.Unchecked
    assert review.currentRow() == 0
    assert builder._detection_review_count.text() == "1 of 2 candidates checked"
    builder._btn_accept_detection.click()
    assert len(builder._regions) == 1
    assert "mask_runs" in builder._regions[0]


def test_compact_atlas_default_splitter_favors_canvas_and_restores_preference(atlas_builder, app):
    builder = atlas_builder
    builder.resize(640, 480)
    builder.show()
    app.processEvents()
    canvas_width, inspector_width = builder._workspace.sizes()
    assert canvas_width >= inspector_width >= 270
    builder._settings.set("workspace_splitter_texture_atlas_horizontal", [4000, 6000])
    builder._workspace_layout_memory.restore_current()
    restored_canvas, restored_inspector = builder._workspace.sizes()
    assert restored_inspector > restored_canvas


def test_closed_atlas_cancels_pending_layout_restore_and_restarts_on_show(
        app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    settings.set("workspace_splitter_texture_atlas_horizontal", [6000, 4000])
    builder = TextureAtlasBuilder(settings)
    memory = builder._workspace_layout_memory
    try:
        assert memory._restore_timer.isActive()
        builder.close()
        assert not memory._restore_timer.isActive()
        app.processEvents()
        assert memory._restore_pending
        builder.resize(1280, 720)
        builder.show()
        app.processEvents()
        assert not memory._restore_pending
        canvas, inspector = builder._workspace.sizes()
        assert abs(canvas / (canvas + inspector) - 0.6) < 0.05
    finally:
        builder.close()
        sip.delete(builder)
        sip.delete(settings._qs)
        app.processEvents()


def _browser_section(builder, prefix):
    for index in range(builder._project_browser.topLevelItemCount()):
        item = builder._project_browser.topLevelItem(index)
        if item.text(0).startswith(prefix):
            return item
    raise AssertionError(f"Missing browser section: {prefix}")


def test_project_browser_navigation_targets_existing_editors(
        atlas_builder, app, tmp_path):
    builder = atlas_builder
    builder.resize(1280, 720)
    builder._add_region_from_selection(2, 2, 8, 8)
    detail_path = tmp_path / "browser-detail.png"
    Image.new("RGBA", (4, 4), (210, 60, 40, 200)).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    builder._refresh_details(0)
    asset = create_asset("brush", "Soft heal", {"size": 16})
    builder._asset_library["assets"] = [asset]
    builder._refresh_asset_library()
    builder._refresh_project_browser()
    builder.show()
    app.processEvents()

    tree = builder._project_browser
    assert tree.isVisible()
    assert tree.topLevelItemCount() == 7
    assert builder._btn_open_atlas.text() == "Open"
    assert builder._btn_save_project.text() == "Save"
    assert builder._btn_export_atlas.isVisible()

    region_item = _browser_section(builder, "Regions").child(0)
    rect = tree.visualItemRect(region_item)
    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert builder._selected == 0
    assert builder._region_list.currentRow() == 0
    assert builder._inspector.currentIndex() == 0

    detail_item = _browser_section(builder, "Detail layers").child(0)
    tree.itemClicked.emit(detail_item, 0)
    assert builder._detail_list.currentRow() == 0
    assert builder._inspector.currentIndex() == builder._details_tab_index

    shading_item = _browser_section(builder, "Shading layers")
    tree.itemClicked.emit(shading_item, 0)
    assert builder._inspector.currentIndex() == builder._shading_tab_index

    tree.itemClicked.emit(_browser_section(builder, "Materials"), 0)
    assert builder._inspector.currentIndex() == 1
    with patch.object(builder, "_start_import") as start_import:
        tree.itemClicked.emit(_browser_section(builder, "Materials").child(0), 0)
    start_import.assert_called_once_with("_load_material")

    with patch.object(builder, "_start_import") as start_import:
        tree.itemClicked.emit(_browser_section(builder, "References").child(0), 0)
    assert builder._replacement_alpha_mode.currentData() == "reference"
    start_import.assert_called_once_with("_choose_reference_alpha")

    asset_item = _browser_section(builder, "Imported assets").child(0)
    tree.itemClicked.emit(asset_item, 0)
    assert builder._inspector.currentIndex() == builder._asset_library_tab_index
    assert builder._selected_library_asset_id() == asset["id"]
    asset_page = builder._inspector.currentWidget()
    assert builder._asset_selection_summary.text() == "Selected asset · Soft heal"
    for button in (builder._btn_asset_import, builder._btn_asset_browse,
                   builder._btn_asset_apply):
        assert asset_page.isAncestorOf(button)
    assert builder._btn_asset_apply.isEnabled()


def test_contextual_region_properties_and_advanced_geometry_are_always_reachable(
        atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    assert builder._inspector.widget(0).isAncestorOf(builder._region_name)
    assert builder.findChild(QGroupBox, "atlasContextualActions") is None
    assert not builder._region_name.isHidden()
    assert not builder._btn_duplicate.isHidden()
    assert builder._btn_delete.isEnabled()
    assert not builder._region_advanced_toggle.isChecked()
    assert not builder._region_advanced_content.isVisible()

    builder._region_advanced_toggle.click()
    assert not builder._region_group.isHidden()
    assert not builder._region_spins["x"].isHidden()
    builder._region_locked.setChecked(True)
    assert not builder._btn_delete.isEnabled()
    assert not builder._btn_replace_selected.isEnabled()
    builder._region_locked.setChecked(False)
    assert builder._btn_delete.isEnabled()


def test_region_and_material_actions_follow_selection_in_editor_pages(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    region_page = builder._inspector.widget(0)
    assert region_page.isAncestorOf(builder._region_list)
    assert region_page.isAncestorOf(builder._btn_duplicate)
    assert builder._region_page_layout.indexOf(builder._region_list) < (
        builder._region_page_layout.indexOf(builder._region_name.parentWidget())
    )
    builder._btn_duplicate.click()
    assert len(builder._regions) == 2
    builder.undo()
    assert len(builder._regions) == 1

    builder._inspector.setCurrentIndex(1)
    material_page = builder._inspector.widget(1)
    assert material_page.isAncestorOf(builder._btn_apply_material)
    assert material_page.isAncestorOf(builder._material_mapping)
    assert material_page.isAncestorOf(builder._material_sampling_scroll)
    assert not builder._material_advanced_toggle.isChecked()
    advanced = builder._material_sampling_scroll.parentWidget()
    assert not advanced.isVisibleTo(material_page)
    builder._material_advanced_toggle.click()
    assert advanced.isVisibleTo(material_page)
    builder._material_advanced_toggle.click()
    assert not advanced.isVisibleTo(material_page)


def test_contextual_detail_rename_syncs_browser_and_history(
        atlas_builder, tmp_path):
    builder = atlas_builder
    path = tmp_path / "contextual-detail.png"
    Image.new("RGBA", (4, 4), (210, 60, 40, 200)).save(path)
    builder._detail_layers = [import_layer(path)]
    builder._refresh_details(0)
    builder._push_history()
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    assert builder._inspector.widget(builder._details_tab_index).isAncestorOf(
        builder._contextual_detail_name
    )
    assert builder.findChild(QGroupBox, "atlasContextualActions") is None
    assert builder._contextual_detail_name.text() == "contextual-detail.png"
    builder._contextual_detail_name.setText("Sleeve stitch")
    builder._contextual_detail_name.editingFinished.emit()
    assert builder._detail_layers[0]["name"] == "Sleeve stitch"
    assert _browser_section(builder, "Detail layers").child(0).text(0).endswith(
        "Sleeve stitch"
    )
    builder.undo()
    assert builder._detail_layers[0]["name"] == "contextual-detail.png"
    builder.redo()
    assert builder._detail_layers[0]["name"] == "Sleeve stitch"


def test_asset_material_quick_action_previews_before_undoable_apply(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    source_pixel = builder._working_image.getpixel((3, 3))
    material = Image.new("RGBA", (2, 2), (220, 30, 40, 255))
    encoded = io.BytesIO()
    material.save(encoded, format="PNG")
    builder._asset_library["assets"] = [create_asset(
        "material", "Red cloth",
        {"image_png": base64.b64encode(encoded.getvalue()).decode("ascii"),
         "settings": {}},
    )]
    builder._refresh_asset_library()
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    _wait_for_material(builder)

    assert builder._inspector.currentIndex() == 1
    assert builder._preview_kind == "material"
    assert builder._working_image.getpixel((3, 3)) == source_pixel
    assert builder._btn_apply_material.isEnabled()
    builder._btn_quick_material_cancel.click()
    assert builder._preview_kind is None
    assert builder._working_image.getpixel((3, 3)) == source_pixel

    builder._btn_quick_material_preview.click()
    builder._btn_apply_material.click()
    _wait_for_material(builder)
    assert builder._preview_kind is None
    assert builder._working_image.getpixel((3, 3)) != source_pixel
    builder.undo()
    assert builder._working_image.getpixel((3, 3)) == source_pixel


def test_oversized_atlas_rejection_preserves_current_builder_state(atlas_builder):
    builder = atlas_builder
    before_pixels = builder._working_image.tobytes()
    before_source = builder._source_image.tobytes()
    before_path = builder._source_path
    before_history_index = builder._history_index

    class OversizedImage:
        width = 4097
        height = 4096

        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    oversized = OversizedImage()
    with pytest.raises(ValueError, match="working limit"):
        builder._load_atlas("oversized.png", oversized)
    assert oversized.closed
    assert builder._source_path == before_path
    assert builder._working_image.size == (24, 20)
    assert builder._working_image.tobytes() == before_pixels
    assert builder._source_image.tobytes() == before_source
    assert builder._history_index == before_history_index


def _material_asset(name="Dropped cloth", color=(230, 25, 45, 255), settings=None):
    image = Image.new("RGBA", (2, 2), color)
    encoded = io.BytesIO()
    image.save(encoded, format="PNG")
    image.close()
    return create_asset(
        "material", name,
        {
            "image_png": base64.b64encode(encoded.getvalue()).decode("ascii"),
            "settings": settings or {},
        },
    )


def test_material_asset_drop_cancel_preserves_settings_handles_and_redo(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 10, 10)
    builder._material = Image.new("RGBA", (1, 1), (12, 34, 56, 255))
    builder._material_name.setText("Prior material")
    builder._material_opacity.setValue(63)
    builder._push_history()
    builder._region_name.setText("After checkpoint")
    builder._push_history()
    builder.undo()
    history_index = builder._history_index
    history_length = len(builder._history)
    original_pixels = builder._working_image.tobytes()
    original_material = builder._material
    original_handles = copy.deepcopy(builder._interior_sampling_records)
    original_browser_item = builder._project_browser.currentItem()
    original_browser_selection = (
        original_browser_item.data(0, Qt.ItemDataRole.UserRole)
        if original_browser_item is not None else None
    )
    autosave_pending = builder._autosave_timer.isActive()
    asset = _material_asset(settings={"material_opacity": 27})
    builder._asset_library["assets"] = [asset]

    builder._handle_library_asset_drop(asset["id"], QPointF(3, 3))
    _wait_for_material(builder)

    assert builder._preview_kind == "material"
    assert builder._material_opacity.value() == 27
    assert not builder._material_preview_timer.isActive()
    assert builder._working_image.tobytes() == original_pixels
    assert builder._history_index == history_index
    assert len(builder._history) == history_length
    assert builder._history_index + 1 < len(builder._history)
    assert builder._project_browser.currentItem().data(
        0, Qt.ItemDataRole.UserRole
    ) == ("region", 0)
    builder._cancel_material_preview()
    assert builder._material is original_material
    assert builder._material_name.text() == "Prior material"
    assert builder._material_opacity.value() == 63
    assert builder._interior_sampling_records == original_handles
    assert builder._working_image.tobytes() == original_pixels
    assert builder._history_index == history_index
    assert len(builder._history) == history_length
    assert builder._history_index + 1 < len(builder._history)
    assert builder._autosave_timer.isActive() == autosave_pending
    restored_item = builder._project_browser.currentItem()
    assert (
        restored_item.data(0, Qt.ItemDataRole.UserRole)
        if restored_item is not None else None
    ) == original_browser_selection


def test_close_with_pending_recovery_and_material_drop_keeps_edits(atlas_builder, monkeypatch):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 10, 10)
    builder._working_image.putpixel((3, 3), (3, 4, 5, 6))
    builder._schedule_autosave()
    asset = _material_asset()
    builder._asset_library["assets"] = [asset]
    builder._handle_library_asset_drop(asset["id"], QPointF(3, 3))
    _wait_for_material(builder)
    assert builder._material_drop_transaction is not None
    builder._autosave_timer.stop()
    assert not builder._autosave()
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))
    builder.show()
    builder.close()
    assert builder.isVisible()
    assert builder._working_image.getpixel((3, 3)) == (3, 4, 5, 6)
    assert errors == ["Apply or cancel the material preview before closing."]
    builder._cancel_material_preview()
    _wait_for_material(builder)
    builder.close()
    _wait_for_project_save(builder)
    assert builder._working_image is None
    with decode_project_image(load_project(builder._recovery_path)) as image:
        assert image.getpixel((3, 3)) == (3, 4, 5, 6)


def test_material_asset_drop_apply_undo_redo_restores_material_settings(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 10, 10)
    builder._material_shading.setChecked(False)
    builder._material_opacity.setValue(41)
    builder._material_scope.setCurrentIndex(
        builder._material_scope.findData("all")
    )
    original_pixels = builder._working_image.tobytes()
    asset = _material_asset(settings={"material_opacity": 100})
    builder._asset_library["assets"] = [asset]
    builder._handle_library_asset_drop(asset["id"], QPointF(3, 3))
    _wait_for_material(builder)

    applied_pixels = builder._preview_image.tobytes()
    assert builder._project_browser.currentItem().data(
        0, Qt.ItemDataRole.UserRole
    ) == ("region", 0)
    assert builder._selected_library_asset_id() == asset["id"]
    material_node = _browser_section(builder, "Materials").child(0)
    assert "Dropped cloth" in material_node.text(0)
    builder._apply_material()
    _wait_for_material(builder)
    assert builder._material_drop_transaction is None
    assert builder._working_image.tobytes() == applied_pixels
    assert builder._material_opacity.value() == 100
    builder.undo()
    assert builder._working_image.tobytes() == original_pixels
    assert builder._material_opacity.value() == 41
    assert builder._material_scope.currentData() == "all"
    builder.redo()
    assert builder._working_image.tobytes() == applied_pixels
    assert builder._material_opacity.value() == 100
    assert builder._material_scope.currentData() == "selected"


def test_asset_library_drag_drop_reaches_canvas_material_transaction(
        app, atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 10, 10)
    asset = _material_asset()
    builder._asset_library["assets"] = [asset]
    builder._refresh_asset_library()
    item = builder._asset_list.item(0)
    mime = builder._asset_list.mimeData([item])
    assert mime.hasFormat("application/x-formatomancer-atlas-asset")
    builder.resize(1000, 700)
    builder.show()
    app.processEvents()
    position = builder._canvas.mapFromScene(QPointF(3, 3))
    enter = QDragEnterEvent(
        position, Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    drop = QDropEvent(
        QPointF(position), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(builder._canvas.viewport(), enter)
    QApplication.sendEvent(builder._canvas.viewport(), drop)
    _wait_for_material(builder)
    assert enter.isAccepted() and drop.isAccepted()
    assert builder._preview_kind == "material"
    assert builder._material_drop_transaction is not None
    builder._cancel_material_preview()


def test_material_asset_drop_respects_shape_holes_and_locked_overlaps(atlas_builder):
    builder = atlas_builder
    builder._regions = [
        {
            "name": "island with a hole", "x": 2, "y": 2,
            "width": 10, "height": 10, "locked": False,
            "contours": [
                [[0, 0], [10, 0], [10, 10], [0, 10]],
                [[3, 3], [7, 3], [7, 7], [3, 7]],
            ],
        },
    ]
    builder._region_tokens = list(zip(
        builder._regions, [builder._next_region_token]
    ))
    builder._next_region_token += 1
    builder._refresh_region_list()
    builder._selected = 0
    asset = _material_asset()
    builder._asset_library["assets"] = [asset]

    builder._handle_library_asset_drop(asset["id"], QPointF(5, 5))
    assert builder._material_drop_transaction is None
    assert "inside an atlas region" in builder._status.text()

    builder._regions.append({
        "name": "protected overlap", "x": 4, "y": 4,
        "width": 3, "height": 3, "locked": True,
    })
    builder._region_tokens.append(
        (builder._regions[-1], builder._next_region_token)
    )
    builder._next_region_token += 1
    builder._handle_library_asset_drop(asset["id"], QPointF(5, 5))
    assert builder._material_drop_transaction is None
    assert "locked region" in builder._status.text()


def test_project_asset_management_renames_categorizes_and_duplicates(
        atlas_builder, tmp_path):
    builder = atlas_builder
    builder._asset_library_path = tmp_path / "atlas-assets.json"
    asset = _material_asset()
    builder._persist_asset_library({
        "format": "formatomancer-atlas-asset-library",
        "version": 1,
        "assets": [asset],
    })
    builder._refresh_asset_library()
    builder._refresh_project_browser()
    asset_item = _browser_section(builder, "Imported assets").child(0)
    menu = builder._project_browser_menu(asset_item)
    labels = [action.text() for action in menu.actions()]
    assert "Rename asset…" in labels
    assert "Change category…" in labels
    assert "Duplicate asset" in labels
    menu.deleteLater()

    builder._select_library_asset(asset["id"])
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getText",
        return_value=("Linen", True),
    ):
        builder._rename_library_asset()
    builder._select_library_asset(asset["id"])
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getText",
        return_value=("Garments", True),
    ):
        builder._categorize_library_asset()
    builder._select_library_asset(asset["id"])
    builder._duplicate_library_asset()
    stored = load_asset_library(builder._asset_library_path)["assets"]
    assert [(item["name"], item["category"]) for item in stored] == [
        ("Linen", "Garments"), ("Linen copy", "Garments"),
    ]
    assert stored[0]["id"] != stored[1]["id"]


def test_missing_linked_workspace_is_visible_in_project_browser(
        atlas_builder, tmp_path):
    builder = atlas_builder
    builder._atlas_workspace_path = str(tmp_path / "missing-workspace.json")
    builder._refresh_project_browser()
    atlas_section = _browser_section(builder, "Atlases")
    error_item = atlas_section.child(1)
    assert "Workspace unavailable" in error_item.text(0)
    assert error_item.toolTip(0)
    assert "could not be read" in builder._status.text()


def test_project_browser_filters_and_keeps_section_expansion(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    builder._region_group.setText("Character")
    builder._region_name.setText("Sleeve")
    builder._commit_region_fields()
    regions = _browser_section(builder, "Regions")
    regions.setExpanded(False)
    builder._project_browser_filter.setText("character")
    assert not regions.isHidden()
    assert not regions.child(0).isHidden()
    assert regions.isExpanded()
    assert _browser_section(builder, "Materials").isHidden()

    builder._refresh_project_browser()
    regions = _browser_section(builder, "Regions")
    assert regions.isExpanded()
    assert not regions.child(0).isHidden()
    assert _browser_section(builder, "Materials").isHidden()
    builder._project_browser_filter.setText("nothing matches")
    assert regions.isHidden()
    builder._project_browser_filter.clear()
    assert not regions.isHidden()
    assert not regions.isExpanded()
    assert not _browser_section(builder, "Materials").isHidden()


def test_project_browser_region_actions_respect_locks_and_history(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)

    def menu():
        return builder._project_browser_menu(_browser_section(builder, "Regions").child(0))

    first = menu()
    assert [action.text() for action in first.actions()] == [
        "Lock region", "Duplicate region", "Remove region",
    ]
    first.actions()[0].trigger()
    assert builder._regions[0]["locked"]
    locked = menu()
    assert locked.actions()[0].text() == "Unlock region"
    assert not locked.actions()[2].isEnabled()
    locked.actions()[1].trigger()
    assert len(builder._regions) == 2
    assert not builder._regions[1]["locked"]
    builder.undo()
    assert len(builder._regions) == 1
    assert builder._regions[0]["locked"]
    builder.undo()
    assert not builder._regions[0]["locked"]
    builder.redo()
    assert builder._regions[0]["locked"]


def test_project_browser_layer_actions_use_existing_history(atlas_builder, tmp_path):
    builder = atlas_builder
    detail_path = tmp_path / "detail.png"
    Image.new("RGBA", (4, 4), (210, 60, 40, 200)).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    builder._detail_commit(0, "Detail imported.")
    builder._shading_add_layer()

    for section, layers in (
        ("Detail layers", "_detail_layers"),
        ("Shading layers", "_shading_layers"),
    ):
        item = _browser_section(builder, section).child(0)
        menu = builder._project_browser_menu(item)
        assert menu.actions()[0].text() == "Hide layer"
        assert not menu.actions()[-3].isEnabled()
        menu.actions()[0].trigger()
        assert not getattr(builder, layers)[0]["visible"]
        builder.undo()
        assert getattr(builder, layers)[0]["visible"]
        builder.redo()
        assert not getattr(builder, layers)[0]["visible"]


def test_project_browser_collapses_on_compact_layout_and_can_be_reopened(
        atlas_builder, app):
    builder = atlas_builder
    builder.resize(640, 480)
    builder.show()
    app.processEvents()
    assert builder._editor_splitter.sizes()[0] == 0
    assert not builder._btn_project_browser.isChecked()

    builder._btn_project_browser.click()
    app.processEvents()
    assert builder._editor_splitter.sizes()[0] > 0
    assert builder._btn_project_browser.isChecked()
    assert builder._btn_project_browser.text() == "Files"
    saved_sizes = builder._settings.get(
        "workspace_splitter_texture_atlas_browser_horizontal"
    )
    assert saved_sizes[0] > 0
    builder._btn_project_browser.click()
    assert builder._editor_splitter.sizes()[0] == 0
    assert builder._settings.get(
        "workspace_splitter_texture_atlas_browser_horizontal"
    )[0] == 0


def test_desktop_material_actions_are_readable_by_default(atlas_builder, app):
    builder = atlas_builder
    builder.resize(1280, 720)
    builder._inspector.setCurrentIndex(1)
    builder.show()
    app.processEvents()
    assert builder._workspace.sizes()[1] >= 360
    for button in (builder._btn_load_material, builder._btn_quick_material_preview,
                   builder._btn_quick_material_cancel, builder._btn_apply_material):
        assert button.isVisible()
        assert button.width() >= button.sizeHint().width()


def test_region_filter_keeps_original_indices_and_undoable_edits(atlas_builder, app):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 4, 4)
    builder._add_region_from_selection(7, 1, 4, 4)
    builder._add_region_from_selection(13, 1, 4, 4)
    builder._region_list.setCurrentRow(0)
    builder._region_group.setText("Body")
    builder._region_group.editingFinished.emit()
    builder._region_list.setCurrentRow(1)
    builder._region_name.setText("Sleeve")
    builder._region_name.editingFinished.emit()
    builder._region_locked.setChecked(True)
    builder._region_list.setCurrentRow(2)
    builder._region_group.setText("BODY")
    builder._region_group.editingFinished.emit()

    builder.resize(1280, 720)
    builder.setStyleSheet(build_stylesheet(DEFAULT_THEME))
    builder.show()
    app.processEvents()
    QTest.keyClicks(builder._region_filter, "body")
    assert [builder._region_list.item(i).isHidden() for i in range(3)] == [
        False, True, False,
    ]
    assert builder._region_filter_summary.text() == "2 of 3 regions shown"
    QTest.mouseClick(
        builder._region_list.viewport(), Qt.MouseButton.LeftButton,
        pos=builder._region_list.visualItemRect(builder._region_list.item(0)).center(),
    )
    assert builder._selected == 0
    QTest.keyClick(builder._region_list, Qt.Key.Key_Down)
    assert builder._selected == 2
    builder._region_name.setText("Boot")
    builder._region_name.editingFinished.emit()
    assert builder._regions[2]["name"] == "Boot"
    assert builder._regions[1]["name"] == "Sleeve"
    builder.undo()
    assert builder._regions[2]["name"] == "Region 3"
    builder.redo()
    assert builder._regions[2]["name"] == "Boot"

    builder._region_filter.setText("sleeve")
    assert builder._selected == 2
    assert "selected region hidden" in builder._region_filter_summary.text()
    builder._region_list.setCurrentRow(1)
    assert builder._selected == 1
    assert not builder._btn_delete.isEnabled()
    assert not builder._btn_replace_selected.isEnabled()
    assert builder._btn_extract_selected.isEnabled()
    builder._region_lock_filter.setCurrentIndex(
        builder._region_lock_filter.findData("unlocked")
    )
    assert builder._region_filter_summary.text().startswith("0 of 3")
    assert builder._selected == 1
    assert builder._region_filter_clear.isEnabled()
    QTest.mouseClick(builder._region_filter_clear, Qt.MouseButton.LeftButton)
    assert builder._region_filter.text() == ""
    assert not builder._region_filter_clear.isEnabled()
    builder._region_lock_filter.setCurrentIndex(0)
    assert builder._region_list.currentRow() == 1
    assert builder._region_locked.isChecked()
    screenshot_dir = os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR")
    if screenshot_dir:
        output = Path(screenshot_dir)
        output.mkdir(parents=True, exist_ok=True)
        assert builder.grab().save(str(output / "atlas-populated-regions.png"))


def test_filtered_region_duplicate_delete_and_history_keep_row_identity(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 4, 4)
    builder._add_region_from_selection(7, 1, 4, 4)
    builder._region_filter.setText("Region 1")
    builder._region_list.setCurrentRow(0)
    builder._btn_duplicate.click()
    assert [region["name"] for region in builder._regions] == [
        "Region 1", "Region 2", "Region 1 copy",
    ]
    assert builder._selected == 2
    assert builder._region_list.item(1).isHidden()
    builder._btn_delete.click()
    assert [region["name"] for region in builder._regions] == ["Region 1", "Region 2"]
    assert builder._selected == 1
    assert "selected region hidden" in builder._region_filter_summary.text()
    builder.undo()
    assert builder._regions[2]["name"] == "Region 1 copy"
    builder.redo()
    assert [region["name"] for region in builder._regions] == ["Region 1", "Region 2"]
    builder._region_filter.clear()
    assert builder._region_list.currentRow() == builder._selected


def test_workspace_context_selector_tracks_tabs_at_compact_size(atlas_builder, app):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 6, 6)
    builder.resize(640, 480)
    builder.show()
    app.processEvents()
    context = builder._inspector_context
    assert context.count() == builder._inspector.count()
    assert context.itemText(0) == "Regions"
    assert context.itemData(0, Qt.ItemDataRole.ToolTipRole) == "Regions & Selection"
    assert not builder._inspector.tabBar().isVisible()
    context.setFocus()
    QTest.keyClick(context, Qt.Key.Key_End)
    assert builder._inspector.currentIndex() == builder._clothing_tab_index
    builder._inspector.setCurrentIndex(builder._shading_tab_index)
    assert context.currentIndex() == builder._shading_tab_index
    assert context.isVisible()
    assert context.width() >= 250
    assert builder._workspace.sizes()[0] >= builder._workspace.sizes()[1]
    assert builder._inspector_guidance.isVisible()
    assert "Region 1 · editable." in builder._inspector_guidance.text()
    assert "Shading & Depth" in context.accessibleDescription()


def test_atlas_context_guidance_explains_missing_and_locked_material_prerequisites(
        atlas_builder):
    builder = atlas_builder
    builder._inspector_context.setCurrentIndex(1)
    assert "Select or create a region." in builder._inspector_guidance.text()
    assert "Load or choose a material." in builder._inspector_guidance.text()

    builder._add_region_from_selection(2, 2, 8, 8)
    assert "Region 1 · editable." in builder._inspector_guidance.text()
    assert "Load or choose a material." in builder._inspector_guidance.text()
    assert "Material preview is temporary" in builder._inspector_guidance.text()

    builder._region_locked.setChecked(True)
    assert "Unlock or select an editable region." in builder._inspector_guidance.text()


def test_material_apply_requires_loaded_source_and_editable_targets(
        atlas_builder, tmp_path):
    builder = atlas_builder
    assert not builder._btn_apply_material.isEnabled()
    working_image = builder._working_image
    builder._working_image = None
    builder._update_material_action_state()
    assert not builder._btn_apply_material.isEnabled()
    builder._working_image = working_image
    builder._update_material_action_state()
    builder._add_region_from_selection(2, 2, 8, 8)
    assert not builder._btn_apply_material.isEnabled()

    material_path = tmp_path / "material.png"
    Image.new("RGBA", (4, 4), (220, 80, 40, 255)).save(material_path)
    assert builder._load_material_path(str(material_path))
    assert builder._btn_apply_material.isEnabled()

    builder._regions[0]["locked"] = True
    builder._update_region_controls()
    assert not builder._btn_apply_material.isEnabled()
    builder._regions[0]["locked"] = False
    builder._update_region_controls()
    assert builder._btn_apply_material.isEnabled()

    builder._material_scope.setCurrentIndex(
        builder._material_scope.findData("all")
    )
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    assert not builder._btn_apply_material.isEnabled()
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("radial")
    )
    assert builder._btn_apply_material.isEnabled()


def test_guided_material_import_pointer_preview_cancel_apply_and_export(
        atlas_builder, tmp_path, app):
    builder = atlas_builder
    builder._asset_library_path = tmp_path / "assets.json"
    builder._asset_library = empty_asset_library()
    builder._refresh_asset_library()
    builder._asset_search.setText("hidden by filter")
    material = tmp_path / "replacement.tga"
    Image.new("RGBA", (4, 4), (210, 40, 20, 255)).save(material)
    builder.resize(1280, 720)
    builder.show()
    app.processEvents()

    builder._btn_rectangle.click()
    canvas = builder._canvas
    start = canvas.mapFromScene(QPointF(3.5, 3.5))
    end = canvas.mapFromScene(QPointF(13.5, 13.5))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end, 20)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    app.processEvents()
    assert len(builder._regions) == 1
    assert builder._selected == 0

    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(material), "Images")):
        builder._start_import("_load_material")
    assert builder._inspector.currentIndex() == 1
    assert builder._material_name.text().startswith("replacement.tga")
    assert builder._selected_library_asset()["name"] == "replacement"
    assert builder._asset_thumbnail_preview.pixmap() is not None
    assert load_asset_library(builder._asset_library_path)["assets"][0]["type"] == "material"
    builder._material_shading.setChecked(False)
    builder._btn_quick_material_preview.click()
    _wait_for_material(builder)
    assert builder._preview_kind == "material"
    assert builder._preview_image.getpixel((4, 4)) == (210, 40, 20, 180)
    assert builder._working_image.getpixel((4, 4)) == (70, 90, 110, 180)
    builder._btn_quick_material_cancel.click()
    assert builder._preview_kind is None
    assert builder._working_image.getpixel((4, 4)) == (70, 90, 110, 180)
    builder._btn_apply_material.click()
    _wait_for_material(builder)
    assert builder._working_image.getpixel((4, 4)) == (210, 40, 20, 180)
    builder.undo()
    assert builder._working_image.getpixel((4, 4)) == (70, 90, 110, 180)
    builder.redo()
    output = tmp_path / "result.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG Image")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(output) as exported:
        assert exported.getpixel((4, 4)) == (210, 40, 20, 180)
        assert exported.getpixel((18, 15)) == (70, 90, 110, 180)


def test_batch_replace_accepts_tim_files_not_readable_by_pillow(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    path = tmp_path / "Region 1.tim"
    with Image.new("RGBA", (4, 4), (208, 40, 16, 255)) as image:
        save_tim(image, str(path))
    with pytest.raises(Image.UnidentifiedImageError):
        Image.open(path)
    with load_tim(str(path)) as decoded:
        expected = decoded.getpixel((0, 0))[:3]
    builder._replace_batch_paths([str(path)])
    assert builder._working_image.getpixel((4, 4)) == (*expected, 180)
    builder.undo()
    assert builder._working_image.getpixel((4, 4)) == (70, 90, 110, 180)


def test_drop_material_keeps_atlas_and_selects_asset(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._asset_library_path = tmp_path / "assets.json"
    builder._asset_library = empty_asset_library()
    builder._add_region_from_selection(2, 2, 8, 8)
    original = builder._working_image.tobytes()
    path = tmp_path / "fabric.png"
    Image.new("RGBA", (4, 4), (120, 30, 60, 255)).save(path)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    enter = QDragEnterEvent(QPoint(2, 2), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop = QDropEvent(QPointF(2, 2), Qt.DropAction.CopyAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    with patch("src.ui.texture_atlas_builder.QInputDialog.getItem",
               return_value=("Import as material / replacement", True)):
        QApplication.sendEvent(builder._canvas.viewport(), enter)
        QApplication.sendEvent(builder._canvas.viewport(), drop)
    assert enter.isAccepted() and drop.isAccepted()
    assert builder._working_image.tobytes() == original
    assert len(builder._regions) == 1
    assert builder._material.getpixel((0, 0)) == (120, 30, 60, 255)
    assert builder._selected_library_asset()["name"] == "fabric"


def test_open_atlas_warns_before_replacing_current_work(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    original = builder._working_image.tobytes()
    path = tmp_path / "another.png"
    Image.new("RGBA", (12, 12), (9, 8, 7, 255)).save(path)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(path), "Images")), \
         patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.No):
        builder._open_atlas()
    assert builder._working_image.tobytes() == original
    assert len(builder._regions) == 1
    assert builder._settings.get("atlas_asset_dialog_directory") == str(tmp_path)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(path), "Images")), \
         patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes):
        builder._open_atlas()
    assert builder._working_image.getpixel((0, 0)) == (9, 8, 7, 255)
    assert builder._regions == []


def test_import_menu_explains_prerequisites_and_enables_reference_alpha(
        atlas_builder, tmp_path):
    builder = atlas_builder
    labels = [action.text() for action in builder._import_menu_button.menu().actions()]
    assert labels == [
        "Material / replacement texture…", "Detail layer…",
        "Reference alpha image…", "Detail layer mask…",
        "Shading depth map…", "Offline asset library…",
    ]
    builder._start_import("_import_detail_mask")
    assert "select a detail layer" in builder._status.text()
    builder._start_import("_shading_load_depth_map")
    assert "select a shading layer" in builder._status.text()
    reference = tmp_path / "alpha.png"
    Image.new("RGBA", (2, 2), (20, 30, 40, 90)).save(reference)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(reference), "Images")):
        builder._start_import("_choose_reference_alpha")
    assert builder._replacement_alpha_mode.currentData() == "reference"
    assert builder._replacement_options_btn.isChecked()
    assert builder._replacement_reference_path.text() == str(reference)
    with builder._load_reference_alpha("reference") as alpha:
        assert alpha.size == builder._working_image.size

@pytest.mark.parametrize("outcome", [[], ValueError("broken")])
def test_detection_retry_keeps_pending_review_on_empty_or_error(atlas_builder, outcome):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 4, 4)
    candidates = [
        {"name": "First", "x": 1, "y": 2, "width": 4, "height": 4},
        {"name": "Second", "x": 8, "y": 2, "width": 4, "height": 4},
    ]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    builder._detection_review_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    builder._detection_review_list.setCurrentRow(1)
    pending = copy.deepcopy(builder._pending_detection_candidates)
    regions = copy.deepcopy(builder._regions)
    history = (builder._history_index, len(builder._history))
    preview = builder._canvas._detection_candidate_preview_item
    with patch("src.ui.texture_atlas_builder.detect_regions") as detect, \
            patch.object(builder, "_show_error") as error:
        if isinstance(outcome, Exception):
            detect.side_effect = outcome
        else:
            detect.return_value = outcome
        builder._detect()
    assert error.called == isinstance(outcome, Exception)
    assert builder._pending_detection_candidates == pending
    assert builder._detection_review_list.currentRow() == 1
    assert builder._detection_review_list.item(0).checkState() == Qt.CheckState.Unchecked
    assert builder._canvas._detection_candidate_preview_item is preview
    assert builder._regions == regions
    assert (builder._history_index, len(builder._history)) == history


def test_refine_checked_detection_bounds_from_alpha_is_reviewable_and_undoable(
        atlas_builder, tmp_path):
    builder = atlas_builder
    builder._working_image.putpixel((5, 5), (70, 90, 110, 0))
    pixels = np.array(builder._working_image)
    candidates = [
        {"name": "First", "x": 1, "y": 1, "width": 10, "height": 10},
        {"name": "Second", "x": 11, "y": 1, "width": 10, "height": 10},
    ]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    builder._detection_review_list.item(1).setCheckState(Qt.CheckState.Unchecked)
    builder._btn_refine_detection_alpha.click()
    refined, untouched = builder._pending_detection_candidates
    assert "mask_runs" in refined
    assert "mask_runs" not in untouched
    assert not builder._regions
    assert "MASK" in builder._detection_review_list.item(0).text()
    assert not builder._btn_refine_detection_alpha.isEnabled()
    mask = _region_shape_mask((10, 10), refined)
    try:
        expected = pixels[1:11, 1:11, 3] > builder._detect_alpha.value()
        np.testing.assert_array_equal(np.asarray(mask) > 0, expected)
        assert mask.getpixel((4, 4)) == 0
    finally:
        mask.close()
    preview = builder._canvas._detection_candidate_preview_item.pixmap().toImage()
    assert preview.pixelColor(4, 4).alpha() == 0
    assert preview.pixelColor(2, 2).alpha() == 112
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    builder._btn_accept_detection.click()
    assert len(builder._regions) == 1
    assert builder._regions[0]["mask_runs"] == refined["mask_runs"]
    builder.undo()
    assert not builder._regions
    builder.redo()
    assert builder._regions[0]["mask_runs"] == refined["mask_runs"]
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    builder._region_list.setCurrentRow(0)
    builder._material = Image.new("RGBA", (2, 2), (220, 30, 40, 255))
    builder._material_shading.setChecked(False)
    builder._apply_material()
    _wait_for_material(builder)
    assert builder._working_image.getpixel((3, 3)) == (220, 30, 40, 180)
    assert builder._working_image.getpixel((5, 5)) == tuple(pixels[5, 5])
    assert builder._working_image.getpixel((15, 5)) == tuple(pixels[5, 15])
    output = tmp_path / "refined.png"
    project = tmp_path / "refined.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "PNG")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(output) as exported:
        np.testing.assert_array_equal(np.asarray(exported), np.asarray(builder._working_image))
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog_impl(template=False)
        _wait_for_project_save(builder)
    builder._load_project(str(project))
    assert builder._regions[0]["mask_runs"] == refined["mask_runs"]
    with Image.open(output) as exported:
        np.testing.assert_array_equal(np.asarray(exported), np.asarray(builder._working_image))


def test_failed_detection_alpha_refinement_leaves_all_candidates_unchanged(atlas_builder):
    builder = atlas_builder
    candidates = [
        {"name": "First", "x": 1, "y": 1, "width": 10, "height": 10},
        {"name": "Second", "x": 11, "y": 1, "width": 10, "height": 10},
    ]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    before = copy.deepcopy(builder._pending_detection_candidates)
    with patch("src.ui.texture_atlas_builder.mask_runs_from_image",
               side_effect=[[[0, 0, 1]], ValueError("too complex")]):
        builder._btn_refine_detection_alpha.click()
    assert builder._pending_detection_candidates == before
    assert not builder._regions
    assert "review unchanged" in builder._status.text()


def test_detection_alpha_refinement_rejects_over_budget_without_changes(atlas_builder):
    builder = atlas_builder
    candidates = [{"name": "First", "x": 1, "y": 1, "width": 10, "height": 10}]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._detect()
    before = copy.deepcopy(builder._pending_detection_candidates)
    with patch("src.ui.texture_atlas_builder._MAX_DETECTION_ALPHA_REFINE_PIXELS", 99):
        builder._btn_refine_detection_alpha.click()
    assert builder._pending_detection_candidates == before
    assert not builder._regions
    assert "limit" in builder._status.text()


def test_large_run_mask_preview_preserves_holes_and_exact_region(atlas_builder):
    builder = atlas_builder
    original_image = builder._working_image
    large_image = Image.new("RGBA", (4096, 4096), (50, 80, 90, 255))
    builder._working_image = large_image
    region = {
        "name": "Large", "x": 0, "y": 0, "width": 4096, "height": 4096,
        "mask_runs": [[0, 0, 4096], [1, 0, 100], [1, 101, 4096],
                      [4095, 4000, 4096]],
    }
    try:
        builder._pending_detection_candidates = [copy.deepcopy(region)]
        builder._refresh_detection_review()
        item = builder._canvas._detection_candidate_preview_item
        path = item.path()
        assert path.contains(QPointF(0.5, 0.5))
        assert path.contains(QPointF(99.5, 1.5))
        assert not path.contains(QPointF(100.5, 1.5))
        assert path.contains(QPointF(101.5, 1.5))
        assert path.contains(QPointF(4095.5, 4095.5))
        assert not path.contains(QPointF(0.5, 4095.5))
        assert builder._pending_detection_candidates[0] == region
        assert builder._detection_review_list.item(0).text().endswith(" · MASK")
        builder._discard_detection_candidates()
    finally:
        builder._working_image = original_image
        large_image.close()


def test_large_run_overlay_renders_mask_pixels_without_fill_between_rows(atlas_builder):
    builder = atlas_builder
    region = {
        "name": "Mask", "x": 3, "y": 2, "width": 8, "height": 8,
        "mask_runs": [[0, 0, 8], [1, 0, 3], [1, 5, 8], [7, 7, 8]],
    }
    with patch("src.ui.texture_atlas_builder._MAX_DETECTION_PREVIEW_PIXELS", 4), \
            patch("src.ui.texture_atlas_builder.detect_regions", return_value=[region]):
        builder._detect()
    item = builder._canvas._detection_candidate_preview_item
    image = QImage(24, 20, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setPen(item.pen())
    painter.setBrush(item.brush())
    painter.drawPath(item.path())
    painter.end()
    assert image.pixelColor(3, 2).alpha() == 112
    assert image.pixelColor(5, 3).alpha() == 112
    assert image.pixelColor(6, 3).alpha() == 0
    assert image.pixelColor(8, 3).alpha() == 112
    assert image.pixelColor(3, 4).alpha() == 0
    assert image.pixelColor(10, 9).alpha() == 112


def test_detection_review_previews_selected_mask_without_changing_atlas(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 3, 3)
    original_regions = copy.deepcopy(builder._regions)
    original_image = builder._working_image.copy()
    original_history = (builder._history_index, len(builder._history))
    original_selected = builder._selected
    candidates = [
        {
            "name": "Region 1", "x": 6, "y": 4, "width": 4, "height": 4,
            "mask_runs": [[0, 0, 1], [1, 0, 3]],
        },
        {"name": "Region 2", "x": 14, "y": 4, "width": 3, "height": 3},
    ]
    with patch(
            "src.ui.texture_atlas_builder.detect_regions",
            return_value=copy.deepcopy(candidates)):
        builder._detect()

    assert builder._detection_review_list.currentRow() == 0
    preview_item = builder._canvas._detection_candidate_preview_item
    assert preview_item is not None
    assert preview_item.offset().x() == 6 and preview_item.offset().y() == 4
    preview = preview_item.pixmap().toImage()
    assert preview.pixelColor(0, 0).alpha() == 112
    assert preview.pixelColor(3, 0).alpha() == 0
    assert builder._canvas._region_items
    assert builder._regions == original_regions
    assert builder._selected == original_selected
    assert (builder._history_index, len(builder._history)) == original_history
    assert np.array_equal(
        np.asarray(builder._working_image), np.asarray(original_image)
    )

    builder._detection_review_list.setCurrentRow(1)
    preview_item = builder._canvas._detection_candidate_preview_item
    assert preview_item is not None
    bounds = preview_item.path().boundingRect()
    assert (bounds.x(), bounds.y(), bounds.width(), bounds.height()) == (14, 4, 3, 3)
    bbox_item = builder._detection_review_list.item(1)
    assert "BOUNDS ONLY" in bbox_item.text()
    assert "not a detected mask" in bbox_item.toolTip()
    builder._refresh_canvas()
    assert builder._canvas._detection_candidate_preview_item is not None
    assert len(builder._canvas._region_items) == 1

    builder._show_tiling_preview()
    assert builder._canvas._detection_candidate_preview is None
    assert builder._canvas._detection_candidate_preview_item is None
    builder._restore_atlas_view()
    assert builder._canvas._detection_candidate_preview_item is not None

    builder._discard_detection_candidates()
    assert builder._canvas._detection_candidate_preview is None
    assert builder._canvas._detection_candidate_preview_item is None
    assert builder._regions == original_regions
    assert (builder._history_index, len(builder._history)) == original_history

    with patch(
            "src.ui.texture_atlas_builder.detect_regions",
            return_value=copy.deepcopy(candidates)):
        builder._detect()
    assert builder._canvas._detection_candidate_preview_item is not None
    builder.undo()
    assert builder._pending_detection_candidates is None
    assert builder._canvas._detection_candidate_preview is None
    assert builder._canvas._detection_candidate_preview_item is None
    assert builder._regions == []
    original_image.close()


@pytest.mark.parametrize("shape", [
    {"points": [[0, 0], [7, 0], [3, 6]]},
    {"contours": [
        [[0, 0], [8, 0], [8, 8], [0, 8]],
        [[2, 2], [6, 2], [6, 6], [2, 6]],
    ]},
])
def test_candidate_mask_preview_pixels_match_canonical_region_shape(
        atlas_builder, shape):
    builder = atlas_builder
    region = {
        "name": "Region 1", "x": 4, "y": 3, "width": 8, "height": 8,
        **shape,
    }
    with patch(
            "src.ui.texture_atlas_builder.detect_regions",
            return_value=[region]):
        builder._detect()

    canonical = _region_shape_mask((8, 8), region)
    try:
        image = builder._canvas._detection_candidate_preview_item.pixmap().toImage()
        actual = np.asarray([
            [image.pixelColor(x, y).alpha() for x in range(8)]
            for y in range(8)
        ])
        expected = np.asarray(canonical, dtype=np.uint16) * 112 // 255
        assert np.array_equal(actual, expected)
        if "contours" in shape:
            assert actual[3, 3] == 0
            assert actual[0, 0] == 112
    finally:
        canonical.close()


def test_candidate_preview_is_cleared_on_atlas_replacement_and_close(
        atlas_builder):
    builder = atlas_builder
    candidate = [{"name": "Region 1", "x": 2, "y": 2, "width": 4, "height": 4}]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidate):
        builder._detect()
    assert builder._canvas._detection_candidate_preview is not None

    builder._load_atlas("replacement.png", Image.new("RGBA", (24, 20)))
    assert builder._pending_detection_candidates is None
    assert builder._canvas._detection_candidate_preview is None

    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidate):
        builder._detect()
    assert builder._canvas._detection_candidate_preview is not None
    builder.close()
    assert builder._canvas._detection_candidate_preview is None
    assert builder._canvas._detection_candidate_preview_item is None


def test_detection_empty_character_texture_preserves_workspace_and_project(atlas_builder, tmp_path):
    builder = atlas_builder
    y, x = np.indices((256, 256))
    pixels = np.empty((256, 256, 4), dtype=np.uint8)
    pixels[:, :, 0] = (x * 3 + y * 5) % 256
    pixels[:, :, 1] = (x * 7 + y * 2) % 256
    pixels[:, :, 2] = (x + y * 11) % 256
    pixels[:, :, 3] = 255
    image = Image.fromarray(pixels, "RGBA")
    draw = ImageDraw.Draw(image)
    draw.ellipse((35, 18, 110, 93), fill=(190, 130, 105, 255))
    draw.polygon([(30, 120), (116, 105), (130, 230), (20, 230)],
                 fill=(70, 95, 140, 255))
    project = tmp_path / "character.atlas.json"
    regions = [
        {"name": "head", "x": 35, "y": 18, "width": 76, "height": 76,
         "group": "character", "locked": True,
         "mask_runs": [[0, 0, 3], [1, 0, 4]]},
        {"name": "body", "x": 30, "y": 120, "width": 80, "height": 80,
         "group": "", "locked": False},
    ]
    save_project(project, "character.png", image.size, regions, {}, image)
    workspace_path = tmp_path / "workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    atlas = workspace["atlases"][0]
    source = [atlas["id"], atlas["region_ids"][0]]
    target = [atlas["id"], atlas["region_ids"][1]]
    links_path = workspace_path.with_name(workspace_path.name + ".links.json")
    links = {"format": "formatomancer-texture-atlas-workspace-links",
             "version": 1, "workspace_id": workspace["id"],
             "links": [{"id": str(uuid.uuid4()), "source": source,
                        "target": target, "mirror": True}]}
    write_workspace_links(links_path, links, workspace)
    layout_path = tmp_path / "landmarks.json"
    layout = {
        "format": "formatomancer-atlas-workspace-layout",
        "version": 1, "workspace_id": workspace["id"], "source": source,
        "targets": [{"region": target, "mirror": True,
                     "landmarks": [[0, 0], [1, 0], [1, 1], [0, 1]]}],
        "mapping": {**MATERIAL_PRESET_DEFAULTS, "material_mapping": "perspective"},
    }
    write_workspace_layout_template(layout_path, layout, workspace)
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._seam_links = [(0, "right", 1, "left", False)]
    builder._push_history()
    before_regions = copy.deepcopy(builder._regions)
    before_tokens = [builder._region_token(region) for region in builder._regions]
    before_ids = dict(builder._workspace_region_ids_by_token)
    before_project, before_workspace = project.read_bytes(), workspace_path.read_bytes()
    before_links, before_layout = links_path.read_bytes(), layout_path.read_bytes()
    before_image = builder._working_image.tobytes()
    before_history = (builder._history_index, len(builder._history))
    builder._btn_detect.click()
    assert builder._regions == before_regions
    assert [builder._region_token(region) for region in builder._regions] == before_tokens
    assert builder._workspace_region_ids_by_token == before_ids
    assert builder._seam_links == [(0, "right", 1, "left", False)]
    assert (builder._history_index, len(builder._history)) == before_history
    assert builder._working_image.tobytes() == before_image
    assert project.read_bytes() == before_project
    assert workspace_path.read_bytes() == before_workspace
    assert links_path.read_bytes() == before_links
    assert layout_path.read_bytes() == before_layout
    assert "unchanged" in builder._status.text()

    with patch("src.ui.texture_atlas_builder.detect_regions", side_effect=ValueError("broken")), \
            patch.object(builder, "_show_error") as error:
        builder._btn_detect.click()
    error.assert_called_once()
    assert builder._regions == before_regions
    assert builder._seam_links == [(0, "right", 1, "left", False)]
    assert builder._workspace_region_ids_by_token == before_ids
    assert (builder._history_index, len(builder._history)) == before_history
    assert builder._working_image.tobytes() == before_image
    assert project.read_bytes() == before_project
    assert links_path.read_bytes() == before_links
    assert layout_path.read_bytes() == before_layout

    candidates = [{"name": "Region 1", "x": 150, "y": 120, "width": 20, "height": 20}]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._btn_detect.click()
    with patch("src.ui.texture_atlas_builder.QMessageBox.question") as confirm:
        builder._btn_replace_detection.click()
        confirm.assert_not_called()
    assert builder._regions == before_regions
    assert "workspace-bound" in builder._status.text()
    builder._btn_accept_detection.click()
    assert builder._regions[:2] == before_regions
    assert builder._seam_links == [(0, "right", 1, "left", False)]
    assert [builder._region_token(region) for region in builder._regions[:2]] == before_tokens
    builder.undo()
    assert builder._regions == before_regions
    assert builder._seam_links == [(0, "right", 1, "left", False)]
    assert builder._workspace_region_ids_by_token == before_ids
    builder.redo()
    assert builder._seam_links == [(0, "right", 1, "left", False)]
    assert builder._save_workspace_member()
    saved_workspace = read_workspace(workspace_path)
    assert [item[0] for item in resolve_region_ids(workspace_path, atlas["id"])][:2] == atlas["region_ids"]
    assert read_workspace_links(links_path, saved_workspace)
    assert read_workspace_layout_template(layout_path, saved_workspace)["targets"][0]["landmarks"] == [
        [0, 0], [1, 0], [1, 1], [0, 1],
    ]
    image.close()


def test_detection_replace_requires_confirmation_and_preserves_locked_regions(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 4, 4)
    builder._add_region_from_selection(10, 1, 4, 4)
    builder._regions[1]["locked"] = True
    builder._regions[1]["group"] = "protected"
    builder._seam_links = [(1, "top", 1, "bottom", False),
                           (0, "right", 1, "left", False)]
    builder._push_history()
    original = copy.deepcopy(builder._regions)
    tokens = [builder._region_token(region) for region in builder._regions]
    candidates = [{"name": "Region 1", "x": 5, "y": 5, "width": 4, "height": 4}]
    with patch("src.ui.texture_atlas_builder.detect_regions", return_value=candidates):
        builder._btn_detect.click()
    assert builder._regions == original
    builder._detection_review_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    builder._btn_replace_detection.click()
    assert builder._regions == original
    builder._detection_review_list.item(0).setCheckState(Qt.CheckState.Checked)
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.No):
        builder._btn_replace_detection.click()
    assert builder._regions == original
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes):
        builder._btn_replace_detection.click()
    assert builder._regions[0] == original[1]
    assert builder._region_token(builder._regions[0]) == tokens[1]
    assert builder._seam_links == [(0, "top", 0, "bottom", False)]
    assert builder._seam_link_list.item(0).text().startswith("Region 2 · top ↔ Region 2")
    builder.undo()
    assert builder._regions == original
    assert [builder._region_token(region) for region in builder._regions] == tokens
    assert len(builder._seam_links) == 2
    builder.redo()
    assert builder._regions[0] == original[1]
    assert builder._seam_links == [(0, "top", 0, "bottom", False)]


def test_builder_canvas_drop_confirms_replacement_and_rejects_bad_files(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(1, 1, 4, 4)
    original = copy.deepcopy(builder._regions)
    image_path = tmp_path / "drop.png"
    Image.new("RGBA", (12, 13), (1, 2, 3, 255)).save(image_path)
    bad_path = tmp_path / "bad.png"
    bad_path.write_bytes(b"not an image")
    with patch.object(builder, "_show_error") as error, \
            patch("src.ui.texture_atlas_builder.QMessageBox.question") as confirm:
        assert not builder.open_dropped_image(str(bad_path))
        error.assert_called_once()
        confirm.assert_not_called()
    assert builder._regions == original
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.No):
        assert not builder.open_dropped_image(str(image_path))
    assert builder._regions == original
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(image_path))])
    enter = QDragEnterEvent(QPoint(2, 2), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop = QDropEvent(QPointF(2, 2), Qt.DropAction.CopyAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes), \
         patch("src.ui.texture_atlas_builder.QInputDialog.getItem",
               return_value=("Open as a different atlas", True)):
        QApplication.sendEvent(builder._canvas.viewport(), enter)
        QApplication.sendEvent(builder._canvas.viewport(), drop)
    assert enter.isAccepted() and drop.isAccepted()
    assert builder._working_image.size == (12, 13)
    assert builder._regions == []
    assert not builder.open_dropped_image("https://example.com/image.png")
    mime.setUrls([QUrl.fromLocalFile(str(image_path)), QUrl.fromLocalFile(str(image_path))])
    enter = QDragEnterEvent(QPoint(2, 2), Qt.DropAction.CopyAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(builder._canvas.viewport(), enter)
    assert not enter.isAccepted()


def test_tiling_preview_mirrors_alternating_axes_and_updates_live(atlas_builder):
    builder = atlas_builder
    builder._working_image.putpixel((0, 0), (255, 0, 0, 255))
    builder._tile_columns.setValue(2)
    builder._tile_rows.setValue(2)
    builder._tile_mirror_x.setChecked(True)
    builder._tile_mirror_y.setChecked(True)

    builder._show_tiling_preview()

    assert builder._preview_image.size == (48, 40)
    assert builder._preview_image.getpixel((0, 0)) == (255, 0, 0, 255)
    assert builder._preview_image.getpixel((47, 0)) == (255, 0, 0, 255)
    assert builder._preview_image.getpixel((0, 39)) == (255, 0, 0, 255)
    assert builder._preview_image.getpixel((47, 39)) == (255, 0, 0, 255)

    builder._tile_columns.setValue(3)
    assert builder._preview_image.size == (72, 40)
    assert builder._preview_image.getpixel((48, 0)) == (255, 0, 0, 255)

    builder._tile_mirror_y.setChecked(False)
    assert builder._preview_image.getpixel((0, 20)) == (255, 0, 0, 255)
    assert builder._preview_image.getpixel((0, 39)) == (0, 0, 0, 0)


def test_manually_linked_region_edges_preserve_pixels_and_support_undo(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._add_region_from_selection(12, 2, 4, 4)
    builder._working_image.putpixel((5, 4), (20, 30, 40, 180))
    builder._working_image.putpixel((12, 4), (220, 230, 240, 180))
    before_unlinked = builder._working_image.getpixel((8, 4))
    before_outside = builder._working_image.getpixel((0, 0))

    builder._linked_first_region.setCurrentIndex(
        builder._linked_first_region.findData(0)
    )
    builder._linked_first_edge.setCurrentIndex(
        builder._linked_first_edge.findData("right")
    )
    builder._linked_second_region.setCurrentIndex(
        builder._linked_second_region.findData(1)
    )
    builder._linked_second_edge.setCurrentIndex(
        builder._linked_second_edge.findData("left")
    )
    builder._correct_linked_region_edges()

    assert builder._working_image.getpixel((5, 4)) == (120, 130, 140, 180)
    assert builder._working_image.getpixel((12, 4)) == (120, 130, 140, 180)
    assert builder._working_image.getpixel((8, 4)) == before_unlinked
    assert builder._working_image.getpixel((0, 0)) == before_outside
    builder.undo()
    assert builder._working_image.getpixel((5, 4)) == (70, 90, 110, 180)
    assert builder._working_image.getpixel((12, 4)) == (70, 90, 110, 180)


def test_polygon_vertices_drag_persist_and_undo_without_changing_atlas(
        app, atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_polygon({
        "x": 3, "y": 4, "width": 10, "height": 8,
        "points": [[1, 1], [8, 1], [8, 6], [1, 6]],
    })
    before_pixels = builder._working_image.tobytes()
    builder._contour_editing.setChecked(True)
    builder.resize(1000, 700)
    builder.show()
    app.processEvents()

    canvas = builder._canvas
    start = canvas.mapFromScene(QPointF(4, 5))
    destination = canvas.mapFromScene(QPointF(5, 6))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), destination, delay=20)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=destination)

    edited = [[2, 2], [8, 1], [8, 6], [1, 6]]
    assert builder._regions[0]["points"] == edited
    assert (builder._regions[0]["x"], builder._regions[0]["y"],
            builder._regions[0]["width"], builder._regions[0]["height"]) == (3, 4, 10, 8)
    assert builder._working_image.tobytes() == before_pixels

    path = tmp_path / "vertices.atlas.json"
    save_project(path, builder._source_path, builder._source_image.size,
                 builder._regions, builder._project_settings(), builder._working_image)
    assert load_project(path)["regions"][0]["points"] == edited

    builder.undo()
    assert builder._regions[0]["points"] == [[1, 1], [8, 1], [8, 6], [1, 6]]
    builder.redo()
    assert builder._regions[0]["points"] == edited
    assert builder._working_image.tobytes() == before_pixels


def test_contour_editing_keeps_mask_run_holes_and_legacy_regions(atlas_builder, tmp_path):
    builder = atlas_builder
    region = {
        "name": "Island", "group": "", "locked": False,
        "x": 4, "y": 3, "width": 5, "height": 5,
        "mask_runs": [[0, 0, 5], [1, 0, 5], [2, 0, 2], [2, 3, 5],
                      [3, 0, 5], [4, 0, 5]],
    }
    builder._regions = [region]
    builder._selected = 0
    builder._after_region_change("Loaded a mask-run island.")
    builder._contour_editing.setChecked(True)
    assert builder._contour_editing.isEnabled()
    assert builder._regions[0]["mask_runs"] == region["mask_runs"]

    path = tmp_path / "mask-run.atlas.json"
    save_project(path, builder._source_path, builder._source_image.size,
                 builder._regions, builder._project_settings(), builder._working_image)
    saved_region = load_project(path)["regions"][0]
    assert saved_region["mask_runs"] == region["mask_runs"]
    assert "points" not in saved_region

    legacy_path = tmp_path / "legacy.atlas.json"
    rectangle = {
        "name": "Old region", "x": 1, "y": 2, "width": 3, "height": 4,
    }
    save_project(legacy_path, builder._source_path, builder._source_image.size,
                 [rectangle], {}, builder._working_image)
    assert load_project(legacy_path)["regions"] == [rectangle]


def test_history_discards_closed_redo_images_and_atlas_replacement(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    builder._material = Image.new("RGBA", (2, 2), (220, 30, 40, 255))
    builder._material_shading.setChecked(False)
    builder._apply_material()
    _wait_for_material(builder)
    discarded_redo = builder._history[-1][0]
    builder.undo()
    builder._regions[0]["name"] = "renamed"
    builder._push_history()
    with pytest.raises(ValueError, match="closed"):
        discarded_redo.getpixel((0, 0))

    old_history_images = [
        image for image, _regions in builder._history if image is not None
    ]
    old_history_patches = [
        patch
        for delta in builder._history_deltas if delta is not None
        for _box, before, after in delta
        for patch in (before, after)
    ]
    old_working = builder._working_image
    replacement = Image.new("RGBA", (4, 4), (1, 2, 3, 255))
    builder._load_atlas(str(tmp_path / "replacement.png"), replacement)
    for image in old_history_images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))
    for patch in old_history_patches:
        with pytest.raises(ValueError, match="closed"):
            patch.getpixel((0, 0))
    with pytest.raises(ValueError, match="closed"):
        old_working.getpixel((0, 0))


def test_history_snapshots_stay_immutable_when_restored_and_edited(atlas_builder):
    builder = atlas_builder
    builder._reset_history()
    original = builder._working_image.tobytes()
    original_pixel = builder._working_image.getpixel((0, 0))

    builder._working_image.putpixel((0, 0), (220, 30, 40, 255))
    builder._push_history()
    delta = builder._history_deltas[1]
    assert delta and delta[0][1].getpixel((0, 0)) == original_pixel
    builder.undo()
    assert builder._working_image.tobytes() == original

    builder._working_image.putpixel((0, 0), (20, 210, 60, 255))
    builder._push_history()
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_uhd_history_uses_atlas_sized_memory_budget(atlas_builder):
    builder = atlas_builder
    builder._clear_history()
    builder._working_image.close()
    builder._working_image = Image.new("RGBA", (3840, 2160), (1, 2, 3, 255))
    builder._push_history()

    oldest = builder._history[0][0]
    for color in ((10, 20, 30, 255), (40, 50, 60, 255), (70, 80, 90, 255)):
        builder._working_image.putpixel((0, 0), color)
        builder._push_history()

    expected_snapshot_bytes = 3840 * 2160 * 4
    assert len(builder._history) == 4
    assert builder._history_memory_bytes() == expected_snapshot_bytes + 24
    assert sum(image is not None for image, _regions in builder._history) == 1
    assert all(len(entries) == len(builder._history) for entries in (
        builder._history_region_tokens,
        builder._history_details,
        builder._history_shading,
        builder._history_contour_sampling,
        builder._history_interior_sampling,
        builder._history_material_settings,
        builder._history_seam_links,
    ))
    with pytest.raises(ValueError, match="closed"):
        oldest.getpixel((0, 0))

    builder.undo()
    assert builder._working_image.getpixel((0, 0)) == (40, 50, 60, 255)
    builder.redo()
    assert builder._working_image.getpixel((0, 0)) == (70, 80, 90, 255)


def test_atlas_history_prunes_region_deltas_and_keeps_undo_anchor(atlas_builder):
    builder = atlas_builder
    builder._clear_history()
    builder._working_image.close()
    builder._working_image = Image.new("RGBA", (1024, 1024), (0, 0, 0, 255))
    builder._push_history()
    for value in range(1, 12):
        builder._working_image.paste((value, value, value, 255), (0, 0, 1024, 1024))
        builder._push_history()

    assert builder._history_index == len(builder._history) - 1
    assert len(builder._history) < 12
    assert builder._history_memory_bytes() <= 4096 * 4096 * 4
    assert builder._working_image.getpixel((0, 0)) == (11, 11, 11, 255)
    builder.undo()
    assert builder._working_image.getpixel((0, 0)) == (10, 10, 10, 255)
    builder.redo()
    assert builder._working_image.getpixel((0, 0)) == (11, 11, 11, 255)


def test_replace_selected_region_uses_dialog_and_preserves_uvs(atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    replacement_path = tmp_path / "replacement.png"
    Image.new("RGBA", (3, 5), (190, 20, 40, 255)).save(replacement_path)
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(replacement_path), "Images (*.png)"),
    ):
        builder._replace_selected()
    assert builder._working_image.getpixel((5, 5)) == (190, 20, 40, 180)
    assert builder._regions[0]["x"] == 2 and builder._regions[0]["y"] == 2
    assert builder._regions[0]["width"] == 8 and builder._regions[0]["height"] == 8
    replacement_path.unlink()


def test_batch_replace_matches_region_filenames_and_skips_locked_regions(
        atlas_builder, tmp_path):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 4, 4)
    builder._add_region_from_selection(12, 4, 4, 4)
    builder._regions[1]["locked"] = True
    first_path = tmp_path / "Region_1.png"
    locked_path = tmp_path / "Region_2.png"
    Image.new("RGBA", (2, 2), (190, 20, 40, 255)).save(first_path)
    Image.new("RGBA", (2, 2), (40, 190, 20, 255)).save(locked_path)
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileNames",
        return_value=([str(first_path), str(locked_path)], "Images (*.png)"),
    ):
        builder._replace_batch()
    assert builder._working_image.getpixel((3, 3)) == (190, 20, 40, 180)
    assert builder._working_image.getpixel((13, 5)) == (70, 90, 110, 180)
    assert builder._regions[1]["locked"] is True


def test_canvas_rectangle_selection_and_tool_isolated_mainwindow_tab(app, tmp_path):
    canvas = AtlasCanvas()
    image = Image.new("RGBA", (24, 20), (10, 30, 50, 255))
    selections = []
    canvas.selection_finished.connect(lambda *box: selections.append(box))
    canvas.resize(480, 320)
    canvas.set_image(image, [])
    canvas.show()
    canvas.set_selection_enabled(True)
    app.processEvents()
    start = canvas.mapFromScene(QPointF(2.5, 3.5))
    end = canvas.mapFromScene(QPointF(12.5, 13.5))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end, 20)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    app.processEvents()
    assert selections == [(2, 3, 10, 10)]
    polygons = []
    canvas.polygon_finished.connect(polygons.append)
    canvas.set_selection_mode("polygon")
    canvas.set_selection_enabled(True)
    points = [QPointF(3.5, 3.5), QPointF(16.5, 3.5), QPointF(8.5, 15.5)]
    for point in points[:2]:
        QTest.mouseClick(
            canvas.viewport(), Qt.MouseButton.LeftButton,
            pos=canvas.mapFromScene(point),
        )
    QTest.mouseDClick(
        canvas.viewport(), Qt.MouseButton.LeftButton,
        pos=canvas.mapFromScene(points[2]),
    )
    assert len(polygons) == 1
    assert len(polygons[0]["points"]) >= 3
    assert polygons[0]["width"] > 0 and polygons[0]["height"] > 0

    canvas.close()
    sip.delete(canvas)
    image.close()

    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "main-settings.ini"),
    ):
        settings = SettingsManager()
        window = MainWindow(settings)
    try:
        assert window._tabs.count() == 5
        assert window._tabs.widget(3) is window._selective_alpha_tab
        assert window._tabs.widget(4) is window._texture_atlas_tab
        assert "Texture Atlas Builder" in window._tabs.tabBar().tabToolTip(4)
    finally:
        window.close()
        sip.delete(window)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def test_large_canvas_preview_is_bounded_without_changing_atlas_coordinates(app):
    canvas = AtlasCanvas()
    image = Image.new("RGBA", (4096, 4096), (10, 30, 50, 255))
    canvas.resize(800, 600)
    try:
        canvas.set_image(image, [])
        pixmap = canvas._pixmap_item.pixmap()
        bounds = canvas._pixmap_item.sceneBoundingRect()
        assert pixmap.width() * pixmap.height() <= 1_000_000
        assert bounds.width() == pytest.approx(image.width)
        assert bounds.height() == pytest.approx(image.height)
        assert canvas._scene.sceneRect().width() == image.width
        assert canvas._scene.sceneRect().height() == image.height
        assert image.size == (4096, 4096)
    finally:
        image.close()
        canvas.close()


def test_large_canvas_zoom_loads_full_detail_without_double_compositing_alpha(app):
    canvas = AtlasCanvas()
    canvas.resize(500, 500)
    image = Image.new("RGBA", (1536, 1536), (0, 0, 0, 0))
    for x, color in ((767, (255, 0, 0, 128)), (768, (0, 255, 0, 128))):
        image.putpixel((x, 768), color)
    try:
        canvas.set_image(image, [])
        image.close()
        canvas.show()
        app.processEvents()
        position = QPointF(canvas.viewport().rect().center())
        wheel = QWheelEvent(
            position, QPointF(canvas.viewport().mapToGlobal(position.toPoint())),
            QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        for _ in range(4):
            QApplication.sendEvent(canvas.viewport(), wheel)
        canvas.centerOn(QPointF(768, 768))
        for _ in range(500):
            QTest.qWait(10)
            if not canvas._preview_timer.isActive():
                break
        else:
            pytest.fail("Timed out waiting for full-detail canvas tiles")
        tiles = canvas._pixmap_item._tiles
        assert any(box[0] <= 767 < box[2] and box[1] <= 768 < box[3]
                   for box in tiles)
        assert any(box[0] <= 768 < box[2] and box[1] <= 768 < box[3]
                   for box in tiles)
        assert canvas._pixmap_item._tile_bytes <= 16 * 1024 * 1024
        result = QImage(2, 1, QImage.Format.Format_ARGB32_Premultiplied)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        canvas._scene.render(
            painter, QRectF(0, 0, 2, 1), QRectF(767, 768, 2, 1),
            Qt.AspectRatioMode.IgnoreAspectRatio,
        )
        painter.end()
        assert result.pixelColor(0, 0).getRgb() == (255, 0, 0, 128)
        assert result.pixelColor(1, 0).getRgb() == (0, 255, 0, 128)

        old_source = canvas._preview_source
        scale = canvas.transform().m11()
        with Image.new("RGBA", (1536, 1536), (0, 0, 255, 128)) as replacement:
            canvas.set_image(replacement, [], preserve_view=True)
        with pytest.raises(ValueError, match="closed"):
            old_source.getpixel((0, 0))
        assert canvas.transform().m11() == pytest.approx(scale)
        assert not canvas._pixmap_item._tiles
        for _ in range(500):
            QTest.qWait(10)
            if not canvas._preview_timer.isActive():
                break
        else:
            pytest.fail("Timed out waiting for replacement canvas tiles")
        center_tile = next(
            (box, pixmap) for box, pixmap in canvas._pixmap_item._tiles.items()
            if box[0] <= 768 < box[2] and box[1] <= 768 < box[3]
        )
        box, pixmap = center_tile
        assert pixmap.toImage().pixelColor(768 - box[0], 768 - box[1]).getRgb() == (
            0, 0, 255, 128
        )
        assert canvas._pixmap_item._show_detail
        QTest.keyClick(canvas, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
        QTest.qWait(20)
        assert not canvas._pixmap_item._show_detail

        old_source = canvas._preview_source
        with Image.new("RGBA", (8, 8), (3, 5, 7, 255)) as replacement:
            canvas.set_image(replacement, [])
        with pytest.raises(ValueError, match="closed"):
            old_source.getpixel((0, 0))
        assert not canvas._preview_timer.isActive()
        assert not canvas._pixmap_item._tiles
    finally:
        image.close()
        canvas.close()
        sip.delete(canvas)


@pytest.mark.parametrize("size", [(480, 350), (760, 420)])
def test_atlas_inspector_pages_keep_controls_reachable_without_horizontal_scroll(
        app, atlas_builder, size):
    builder = atlas_builder
    builder.resize(*size)
    builder.show()
    app.processEvents()
    for index in range(builder._inspector.count()):
        page = builder._inspector.widget(index)
        assert page.horizontalScrollBar().maximum() == 0, (
            index, page.horizontalScrollBar().maximum()
        )
    builder.close()
    app.processEvents()


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080)])
def test_smart_apply_mesh_keeps_primary_controls_visible_at_screen_sizes(
        app, atlas_builder, size):
    builder = atlas_builder
    builder.resize(*size)
    builder.show()
    builder._inspector.setCurrentIndex(1)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_columns.setValue(16)
    app.processEvents()

    page = builder._inspector.currentWidget()
    assert page.horizontalScrollBar().maximum() == 0
    assert builder._btn_smart_apply.isVisible()
    assert page.isAncestorOf(builder._btn_apply_material)
    assert builder.findChild(QGroupBox, "atlasContextualActions") is None
    assert builder._btn_apply_material.isVisible()
    bounds = builder._btn_smart_apply.rect()
    top_left = builder._btn_smart_apply.mapTo(page.viewport(), bounds.topLeft())
    bottom_right = builder._btn_smart_apply.mapTo(
        page.viewport(), bounds.bottomRight()
    )
    assert page.viewport().rect().contains(top_left)
    assert page.viewport().rect().contains(bottom_right)
    builder._material_advanced_toggle.setChecked(True)
    page.ensureWidgetVisible(builder._material_sampling_scroll)
    QTest.qWait(20)
    assert builder._material_sampling_scroll.horizontalScrollBar().maximum() > 0
    assert page.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize("size", [(640, 480), (1280, 720)])
def test_material_mesh_controls_scroll_inside_inspector_without_page_overflow(
        app, atlas_builder, size):
    builder = atlas_builder
    builder.resize(*size)
    builder.show()
    builder._inspector.setCurrentIndex(1)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("mesh")
    )
    builder._material_advanced_toggle.setChecked(True)
    builder._material_mesh_columns.setValue(16)
    app.processEvents()

    page = builder._inspector.currentWidget()
    assert page.horizontalScrollBar().maximum() == 0
    assert builder._material_mesh_controls.verticalScrollBar().maximum() > 0
    assert builder._material_mesh_controls.horizontalScrollBar().maximum() == 0
    builder._material_mesh_controls.verticalScrollBar().setValue(
        builder._material_mesh_controls.verticalScrollBar().maximum()
    )
    app.processEvents()
    last_control = builder._material_mesh_points[-1][-1]
    bounds = last_control.rect()
    viewport = builder._material_mesh_controls.viewport()
    assert viewport.rect().contains(last_control.mapTo(viewport, bounds.topLeft()))
    assert viewport.rect().contains(last_control.mapTo(viewport, bounds.bottomRight()))


def test_close_flushes_pending_autosave_for_recovery(atlas_builder):
    builder = atlas_builder
    builder._add_region_from_selection(2, 2, 8, 8)
    assert builder._autosave_timer.isActive()
    builder.close()
    _wait_for_project_save(builder)
    assert builder._recovery_path.is_file()
    document = load_project(builder._recovery_path)
    assert document["regions"][0]["x"] == 2
