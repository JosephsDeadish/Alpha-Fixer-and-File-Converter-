import copy
from unittest.mock import patch
import uuid

import numpy as np
from PIL import Image, ImageDraw, ImageOps
import pytest
from tests.test_texture_atlas_ui import _wait_for_project_save
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QListWidget,
    QDoubleSpinBox, QPushButton, QSpinBox,
)

from src.core.settings_manager import SettingsManager
from src.core.texture_atlas import decode_project_image, load_project, save_project
from src.core.texture_atlas_workspace import (
    read_workspace, read_workspace_links, read_workspace_seam_links,
    resolve_region_ids, write_workspace_links,
)
from src.core.texture_atlas_workspace_history import read_history, write_history
from src.ui.atlas_details import (
    _decode, _decode_mask, fit_reference_to_context, import_layer,
    import_layer_mask, region_signature,
)
from src.ui.seed_color_region_dialog import SeedColorRegionDialog
from src.ui.texture_atlas_builder import TextureAtlasBuilder, _render_atlas


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def atlas_builder(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    builder = TextureAtlasBuilder(settings)
    builder._recovery_path = tmp_path / "recovery.atlas.json"
    try:
        yield builder
    finally:
        builder.close()
        _wait_for_material(builder)
        sip.delete(builder)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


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


def load_pixels(builder, pixels, path):
    with Image.fromarray(pixels, "RGBA") as image:
        builder._load_atlas(str(path), image)


def add_polygon(builder, name, x, y, width, height, points):
    builder._add_region_from_polygon({
        "name": name,
        "group": "",
        "locked": False,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "points": points,
    })


@pytest.mark.parametrize("material", ["wood", "terrain"])
def test_context_sampling_improves_pattern_boundary_match(material):
    height, width = 48, 64
    yy, xx = np.mgrid[:height, :width].astype(np.float32)
    if material == "wood":
        grain = np.sin(2 * np.pi * (xx / 8 + 0.12 * np.sin(yy / 9)))
        pixels = np.stack((
            126 + 36 * grain + 9 * np.sin(yy / 7),
            78 + 22 * grain + 5 * np.sin(yy / 8),
            39 + 11 * grain + 3 * np.sin(yy / 6),
        ), axis=-1)
    else:
        terrain = (
            0.55 * np.sin(xx / 7 + yy / 11)
            + 0.3 * np.cos(xx / 13 - yy / 6)
            + 0.15 * np.sin((xx + yy) / 3)
        )
        pixels = np.stack((
            112 + 42 * terrain,
            126 + 35 * terrain,
            78 + 27 * terrain,
        ), axis=-1)
    rgba = np.dstack((
        np.clip(np.rint(pixels), 0, 255).astype(np.uint8),
        np.full((height, width), 211, dtype=np.uint8),
    ))
    region = {"x": 6, "y": 4, "width": 20, "height": 16}
    shape = Image.new("L", (region["width"], region["height"]), 255)
    protected = Image.new("L", (width, height), 0)
    try:
        with Image.fromarray(rgba, "RGBA") as base, \
                Image.fromarray(rgba, "RGBA") as reference:
            baseline = ImageOps.fit(
                reference, shape.size, method=Image.Resampling.LANCZOS,
            )
            matched = fit_reference_to_context(
                reference, base, region, shape, protected,
            )
            try:
                with base.convert("RGB") as base_rgb:
                    context = np.asarray(base_rgb, dtype=np.int16).copy()
                selection = np.asarray(shape) > 0
                padded = np.pad(selection, 1)

                def boundary_error(candidate):
                    with candidate.convert("RGB") as candidate_rgb:
                        candidate_pixels = np.asarray(
                            candidate_rgb, dtype=np.int16,
                        ).copy()
                    errors = []
                    for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                        adjacent = padded[
                            1 + dy:1 + dy + shape.height,
                            1 + dx:1 + dx + shape.width,
                        ]
                        inside_y, inside_x = np.nonzero(selection & ~adjacent)
                        outside_y = region["y"] + inside_y + dy
                        outside_x = region["x"] + inside_x + dx
                        valid = (
                            (outside_x >= 0) & (outside_x < width)
                            & (outside_y >= 0) & (outside_y < height)
                        )
                        inside_y, inside_x = inside_y[valid], inside_x[valid]
                        outside_y, outside_x = outside_y[valid], outside_x[valid]
                        target_rgb = context[outside_y, outside_x]
                        candidate_rgb = candidate_pixels[inside_y, inside_x]
                        errors.extend(np.abs(candidate_rgb - target_rgb).mean(axis=1))
                    return float(np.mean(errors))

                baseline_error = boundary_error(baseline)
                matched_error = boundary_error(matched)
                assert matched.size == shape.size
                with matched.getchannel("A") as alpha:
                    assert alpha.getextrema() == (211, 211)
                assert matched_error < baseline_error * 0.9, (
                    material, baseline_error, matched_error,
                )
            finally:
                baseline.close()
                matched.close()
    finally:
        shape.close()
        protected.close()


def test_context_sampling_bounds_extreme_aspect_ratio_references():
    region = {"x": 4, "y": 4, "width": 32, "height": 32}
    shape = Image.new("L", (32, 32), 255)
    protected = Image.new("L", (40, 40), 0)
    grayscale = np.linspace(0, 255, 10_000, dtype=np.uint8)[:, None, None]
    reference_pixels = np.empty((10_000, 1, 4), dtype=np.uint8)
    reference_pixels[:, :, :3] = grayscale
    reference_pixels[:, :, 3] = 255
    try:
        with Image.new("RGBA", (40, 40), (0, 0, 0, 255)) as base, \
                Image.fromarray(reference_pixels, "RGBA") as reference:
            result = fit_reference_to_context(
                reference, base, region, shape, protected,
            )
            try:
                assert result.size == shape.size
                with result.getchannel("A") as alpha:
                    assert alpha.getextrema() == (255, 255)
            finally:
                result.close()
    finally:
        shape.close()
        protected.close()


def test_context_sampling_scores_large_baseline_at_preview_resolution():
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, (256, 256, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    context = np.zeros((258, 258, 4), dtype=np.uint8)
    context[1:-1, 1:-1] = pixels
    context[0, 1:-1], context[-1, 1:-1] = pixels[0], pixels[-1]
    context[1:-1, 0], context[1:-1, -1] = pixels[:, 0], pixels[:, -1]
    context[:, :, 3] = 255
    with Image.fromarray(pixels, "RGBA") as reference, \
            Image.fromarray(context, "RGBA") as base, \
            Image.new("L", (256, 256), 255) as mask, \
            fit_reference_to_context(reference, base, {
                "x": 1, "y": 1, "width": 256, "height": 256,
            }, mask) as result:
        np.testing.assert_array_equal(np.asarray(result), pixels)


def test_atlas_brush_workflow_respects_locked_regions_alpha_and_undo(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (35, 60, 95, 180), dtype=np.uint8)
    pixels[1, 1] = (230, 45, 20, 180)
    original = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "brush-atlas.png")
    add_polygon(builder, "coat", 1, 1, 6, 6,
                [[0, 0], [5, 0], [5, 5], [0, 5]])
    add_polygon(builder, "protected", 3, 3, 2, 2,
                [[0, 0], [1, 0], [1, 1], [0, 1]])
    builder._regions[1]["locked"] = True
    builder._selected = 0
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("clone"))
    builder._brush_size.setValue(6)
    builder._brush_hardness.setValue(100)
    builder._brush_opacity.setValue(100)
    builder._set_brush_source(3, 3)
    assert builder._brush_source_point is None
    builder._brush_source_point = (1, 1)

    builder._apply_brush_stroke([(5.0, 2.0)])
    result = np.asarray(builder._working_image)
    assert result[2, 5, :3].tolist() == [230, 45, 20]
    assert result[2, 5, 3] == original[2, 5, 3]
    np.testing.assert_array_equal(result[3, 3], original[3, 3])
    np.testing.assert_array_equal(result[0, 0], original[0, 0])

    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    builder.redo()
    assert np.asarray(builder._working_image)[2, 5, 0] == 230
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("stamp"))
    builder._brush_size.setValue(17)
    builder._brush_adaptation["grain"].setValue(42)
    settings = builder._project_settings()
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("clone"))
    builder._brush_size.setValue(2)
    builder._brush_adaptation["grain"].setValue(0)
    builder._restore_project_settings(settings)
    assert builder._brush_mode.currentData() == "stamp"
    assert builder._brush_size.value() == 17
    assert builder._brush_adaptation["grain"].value() == 42


def test_4096_builder_material_undo_project_reopen_and_png_export(
        atlas_builder, tmp_path):
    builder = atlas_builder
    source_path = tmp_path / "source-4096.png"
    with Image.new("RGBA", (4096, 4096), (35, 60, 95, 180)) as source:
        source.save(source_path)
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(source_path), ""),
    ), patch.object(builder, "_confirm_replace_open_atlas", return_value=True):
        builder._open_atlas()
    original_pixel = builder._working_image.getpixel((48, 48))
    outside_pixel = builder._working_image.getpixel((256, 256))
    builder._add_region_from_selection(32, 32, 64, 64)
    builder._material = Image.new("RGBA", (2, 2), (200, 20, 30, 255))
    builder._material_shading.setChecked(False)
    builder._apply_material()
    _wait_for_material(builder)

    applied_pixel = builder._working_image.getpixel((48, 48))
    assert applied_pixel[:3] != original_pixel[:3]
    assert applied_pixel[3] == original_pixel[3]
    assert builder._working_image.getpixel((256, 256)) == outside_pixel
    builder.undo()
    assert builder._working_image.getpixel((48, 48)) == original_pixel
    builder.redo()
    assert builder._working_image.getpixel((48, 48)) == applied_pixel

    project_path = tmp_path / "edited.atlas.json"
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
        return_value=(str(project_path), ""),
    ):
        builder._save_project_dialog_impl(template=False)
        _wait_for_project_save(builder)
    builder._load_project(str(project_path))
    assert builder._working_image.size == (4096, 4096)
    assert builder._working_image.getpixel((48, 48)) == applied_pixel
    assert builder._working_image.getpixel((256, 256)) == outside_pixel

    export_path = tmp_path / "edited.png"
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        builder._save_reconstruction()
    for _ in range(1000):
        if builder._export_worker is None:
            break
        QTest.qWait(10)
    else:
        pytest.fail("Timed out waiting for 4096×4096 Atlas export")
    with Image.open(export_path) as exported:
        assert exported.size == (4096, 4096)
        assert exported.getpixel((48, 48)) == applied_pixel
        assert exported.getpixel((256, 256)) == outside_pixel


def test_reconstruction_shifted_preview_matches_locked_final_render(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((30, 40, 4), (30, 50, 70, 180), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "surface", 5, 5, 20, 20,
                [[0, 0], [19, 0], [19, 19], [0, 19]])
    add_polygon(builder, "locked", 12, 12, 3, 3,
                [[0, 0], [2, 0], [2, 2], [0, 2]])
    builder._regions[1]["locked"] = True
    builder._selected = 0
    path = tmp_path / "reference.png"
    with Image.new("RGBA", (20, 20), (220, 100, 40, 255)) as reference:
        reference.save(path)

    def check_preview(_before, _after, _name, *, candidate_layer,
                      anchor_bounds, render_candidate):
        candidate_layer.update(x=7, feather=0, match_strength=0)
        with render_candidate() as preview, \
                _render_atlas(builder._working_image, builder._regions,
                              [candidate_layer], []) as final, \
                final.crop((5, 5, 25, 25)) as expected:
            np.testing.assert_array_equal(np.asarray(preview), np.asarray(expected))
            assert preview.getpixel((7, 7)) == tuple(pixels[12, 12])
            assert preview.getpixel((4, 7)) != tuple(pixels[12, 9])
        return False

    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(path), "")), \
            patch.object(builder, "_confirm_reconstruction_preview",
                         side_effect=check_preview), \
            patch.object(builder, "_show_error",
                         side_effect=lambda title, error: pytest.fail(f"{title}: {error}")):
        builder._reconstruct_surface_from_reference()
    assert builder._detail_layers == []


def test_guided_surface_reconstruction_previews_masks_matches_and_undoes(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((14, 18, 4), dtype=np.uint8)
    for y in range(14):
        for x in range(18):
            pixels[y, x] = (48 + x * 4, 56 + y * 5, 68 + (x + y) * 2, 173)
    pixels[0, 0] = (10, 20, 30, 0)
    original = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "surface-atlas.png")
    add_polygon(
        builder, "Damaged fabric", 2, 2, 12, 9,
        [[0, 0], [11, 0], [11, 3], [7, 3], [7, 8], [0, 8]],
    )
    add_polygon(
        builder, "Protected emblem", 6, 4, 2, 2,
        [[0, 0], [1, 0], [1, 1], [0, 1]],
    )
    builder._regions[1]["locked"] = True
    builder._selected = 0
    builder._material_mesh_rows.setValue(3)
    builder._material_mesh_columns.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    for button, tab_index in zip(
            builder._surface_workflow_buttons,
            (builder._brush_tab_index, builder._material_tab_index,
             builder._shading_tab_index, builder._seam_tab_index)):
        button.click()
        assert builder._inspector.currentIndex() == tab_index
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    reference_path = tmp_path / "woven-reference.png"
    reference_pixels = np.empty((8, 12, 4), dtype=np.uint8)
    for y in range(8):
        for x in range(12):
            weave = 35 if (x + y) % 2 else 0
            reference_pixels[y, x] = (
                145 + weave, 74 + (x % 3) * 14, 42 + (y % 2) * 24, 255,
            )
    with Image.fromarray(reference_pixels, "RGBA") as reference:
        reference.save(reference_path)

    previews = []

    def cancel_preview(
            before, after, region_name, *, candidate_layer, anchor_bounds,
            render_candidate):
        previews.append((before.tobytes(), after.tobytes(), region_name))
        candidate_layer["feather"] = 0
        refreshed = render_candidate()
        previews.append((after.tobytes(), refreshed.tobytes(), region_name))
        refreshed.close()
        return False

    with patch(
            "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
            return_value=(str(reference_path), "PNG")), patch.object(
                builder, "_confirm_reconstruction_preview",
                side_effect=cancel_preview), patch.object(
                    builder, "_show_error",
                    side_effect=lambda title, error: pytest.fail(f"{title}: {error}")):
        history_before = builder._history_index
        builder._reconstruct_surface_from_reference()
    assert previews and previews[0][0] != previews[0][1]
    assert previews[1][0] != previews[1][1]
    assert previews[0][2] == "Damaged fabric"
    assert builder._detail_layers == []
    assert builder._history_index == history_before
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)

    def adjust_preview(
            _before, _after, _region_name, *, candidate_layer, anchor_bounds,
            render_candidate):
        candidate_layer["match_strength"] = 25
        refreshed = render_candidate()
        refreshed.close()
        return True

    with patch(
            "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
            return_value=(str(reference_path), "PNG")), patch.object(
                builder, "_confirm_reconstruction_preview",
                side_effect=adjust_preview), patch.object(
                    builder, "_show_error",
                    side_effect=lambda title, error: pytest.fail(f"{title}: {error}")):
        builder._reconstruct_surface_from_reference()
    assert len(builder._detail_layers) == 1
    layer = builder._detail_layers[0]
    assert layer["name"].startswith("Damaged fabric reference")
    assert layer["match_strength"] == 25
    assert layer["match_contrast"] == 0
    assert layer["match_lighting"] == 0
    assert layer["match_grain"] == 0
    assert layer["match_profile"] is not None
    assert layer["feather"] == 3
    assert layer["conform"]["region_signature"] == region_signature(
        builder._regions[0]
    )
    with _decode(layer) as detail:
        assert detail.size == (12, 9)
    with _decode_mask(layer, (12, 9)) as mask:
        assert mask.getpixel((11, 8)) == 0
        assert mask.getpixel((5, 3)) == 0
        assert mask.getpixel((0, 0)) > 0
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    assert builder._history_index == history_before + 1
    rendered = _render_atlas(
        builder._working_image, builder._regions,
        builder._detail_layers, builder._shading_layers,
    )
    try:
        assert rendered.getpixel((7, 5)) == tuple(original[5, 7])
        assert rendered.getpixel((0, 0)) == tuple(original[0, 0])
        assert rendered.getpixel((3, 3)) != tuple(original[3, 3])
        np.testing.assert_array_equal(
            np.asarray(rendered)[:, :, 3], original[:, :, 3]
        )
    finally:
        rendered.close()

    project_path = tmp_path / "surface-reconstruction.atlas.json"
    save_project(
        project_path, str(tmp_path / "surface-atlas.png"),
        builder._working_image.size, builder._regions,
        builder._project_settings(), builder._working_image,
    )
    reopened = load_project(project_path)
    assert reopened["settings"]["details"][0]["mask_png"] == layer["mask_png"]
    builder.undo()
    assert builder._detail_layers == []
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    builder.redo()
    assert len(builder._detail_layers) == 1
    assert builder._detail_layers[0]["match_profile"] == layer["match_profile"]


def test_character_skin_workflow_previews_applies_persists_and_undoes(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (105, 76, 62, 191), dtype=np.uint8)
    pixels[2:6, 2:6, :3] = (180, 120, 90)
    pixels[2, 2, 3] = 0
    original = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "skin-atlas.png")
    add_polygon(builder, "body", 1, 1, 6, 6,
                [[0, 0], [5, 0], [5, 5], [0, 5]])
    add_polygon(builder, "protected", 3, 3, 2, 2,
                [[0, 0], [1, 0], [1, 1], [0, 1]])
    builder._regions[1]["locked"] = True
    builder._selected = 0
    builder._complexion_color = (150, 91, 74)
    builder._complexion_color_button.setText("Complexion tone · #965B4A")
    builder._complexion_scope.setCurrentIndex(
        builder._complexion_scope.findData("selected")
    )
    builder._complexion_preview.setChecked(True)
    builder._inspector.setCurrentIndex(builder._character_skin_tab_index)
    app = QApplication.instance()
    app.processEvents()

    assert builder._preview_kind == "complexion"
    assert np.asarray(builder._working_image).tolist() == original.tolist()
    assert np.asarray(builder._preview_image)[2, 2, 3] == 0
    builder._apply_complexion()
    result = np.asarray(builder._working_image)
    assert result[2, 2, 3] == 0
    np.testing.assert_array_equal(result[3:5, 3:5], original[3:5, 3:5])
    np.testing.assert_array_equal(result[0], original[0])
    assert result[1, 1, :3].tolist() != original[1, 1, :3].tolist()
    assert result[1, 1, 3] == original[1, 1, 3]

    settings = builder._project_settings()
    assert settings["complexion_color"] == [150, 91, 74]
    assert settings["complexion_scope"] == "selected"
    builder._complexion_color = (1, 2, 3)
    builder._restore_project_settings(settings)
    assert builder._complexion_color == (150, 91, 74)
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    builder.redo()
    assert np.asarray(builder._working_image)[1, 1, 0] != original[1, 1, 0]


def test_skin_reference_action_reuses_workspace_transfer_dialog(atlas_builder):
    builder = atlas_builder
    builder._material_shading.setChecked(False)
    with patch.object(builder, "_apply_material_to_workspace_dialog") as open_dialog:
        builder._match_workspace_complexion()
    open_dialog.assert_called_once_with(prefer_workspace_source=True)
    assert not builder._material_shading.isChecked()


def test_complexion_sampling_and_presets_are_non_destructive_and_reusable(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((6, 6, 4), (90, 60, 30, 255), dtype=np.uint8)
    pixels[2:4, 2:4] = (5, 245, 5, 255)
    pixels[1, 1] = (240, 1, 1, 0)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "body", 1, 1, 4, 4,
                [[0, 0], [3, 0], [3, 3], [0, 3]])
    add_polygon(builder, "protected", 2, 2, 2, 2,
                [[0, 0], [1, 0], [1, 1], [0, 1]])
    builder._regions[1]["locked"] = True
    builder._selected = 0
    history_index = builder._history_index
    builder._sample_complexion_region()
    assert builder._complexion_color == (90, 60, 30)
    assert builder._history_index == history_index
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)

    reference = tmp_path / "reference.png"
    Image.new("RGBA", (2, 2), (165, 120, 85, 200)).save(reference)
    before_bytes = reference.read_bytes()
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(reference), "")):
        builder._sample_complexion_image()
    assert builder._complexion_color == (165, 120, 85)
    assert reference.read_bytes() == before_bytes
    builder._complexion_strength.setValue(73)
    builder._complexion_preserve_shading.setChecked(False)
    with patch("src.ui.texture_atlas_builder.QInputDialog.getText",
               return_value=("Creature", True)):
        builder._save_complexion_preset()
    builder._complexion_color = (1, 2, 3)
    builder._complexion_strength.setValue(5)
    builder._complexion_preserve_shading.setChecked(True)
    builder._apply_complexion_preset()
    assert builder._complexion_color == (165, 120, 85)
    assert builder._complexion_strength.value() == 73
    assert not builder._complexion_preserve_shading.isChecked()
    assert builder._history_index == history_index
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    reopened = TextureAtlasBuilder(builder._settings)
    try:
        assert reopened._skin_preset_combo.currentText() == "Creature"
        assert reopened._skin_preset_combo.currentData()["color"] == [165, 120, 85]
    finally:
        reopened.close()
        sip.delete(reopened)


@pytest.mark.parametrize(
    ("mode", "expected_alpha"),
    [
        ("original", [0, 64, 128, 255]),
        ("replacement", [96, 96, 96, 96]),
        ("combined", [0, 24, 48, 96]),
    ],
)
def test_replacement_alpha_mode_workflow_with_higher_resolution_texture(
        atlas_builder, tmp_path, mode, expected_alpha):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (30, 60, 90, 211), dtype=np.uint8)
    pixels[2, 2:6, 3] = [0, 64, 128, 255]
    original = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "foliage", 2, 2, 4, 4,
                [[0, 0], [3, 0], [3, 3], [0, 3]])
    builder._selected = 0
    path = tmp_path / "foliage.png"
    with Image.new("RGBA", (16, 16), (190, 90, 30, 96)) as replacement:
        replacement.save(path)
    assert builder._replacement_alpha_mode.currentData() == "original"
    builder._replacement_alpha_mode.setCurrentIndex(
        builder._replacement_alpha_mode.findData(mode)
    )
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(path), "")):
        builder._replace_selected()
    result = np.asarray(builder._working_image)
    assert result[2, 2:6, 3].tolist() == expected_alpha
    np.testing.assert_array_equal(result[0], original[0])
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    builder.redo()
    assert np.asarray(builder._working_image)[2, 2:6, 3].tolist() == expected_alpha


@pytest.mark.parametrize("batch", [False, True])
def test_replacement_preserves_overlapping_locked_region(atlas_builder, tmp_path, batch):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (30, 60, 90, 127), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "foliage", 1, 1, 6, 6,
                [[0, 0], [5, 0], [5, 5], [0, 5]])
    add_polygon(builder, "protected", 3, 3, 2, 2,
                [[0, 0], [1, 0], [1, 1], [0, 1]])
    builder._regions[1]["locked"] = True
    builder._selected = 0
    path = tmp_path / "foliage.png"
    with Image.new("RGBA", (12, 12), (200, 80, 40, 100)) as replacement:
        replacement.save(path)
    builder._replacement_alpha_mode.setCurrentIndex(
        builder._replacement_alpha_mode.findData("replacement")
    )
    if batch:
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileNames",
                   return_value=([str(path)], "")):
            builder._replace_batch()
    else:
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(path), "")):
            builder._replace_selected()
    result = np.asarray(builder._working_image)
    np.testing.assert_array_equal(result[3:5, 3:5], pixels[3:5, 3:5])
    assert result[2, 2, 3] == 100
    assert result[2, 2, 0] > 180
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)


def test_reference_alpha_transfer_from_low_resolution_texture_is_exact(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (30, 60, 90, 211), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "foliage", 2, 2, 4, 4,
                [[0, 0], [3, 0], [3, 3], [0, 3]])
    builder._selected = 0
    replacement_path = tmp_path / "foliage.png"
    reference_path = tmp_path / "reference.png"
    Image.new("RGBA", (16, 16), (190, 90, 30, 255)).save(replacement_path)
    reference = Image.new("RGBA", (2, 2), (0, 0, 0, 0))
    reference.putpixel((1, 0), (0, 0, 0, 64))
    reference.putpixel((0, 1), (0, 0, 0, 128))
    reference.putpixel((1, 1), (0, 0, 0, 255))
    reference.save(reference_path)
    reference.close()
    builder._replacement_alpha_mode.setCurrentIndex(
        builder._replacement_alpha_mode.findData("reference")
    )
    builder._replacement_reference_path.setText(str(reference_path))
    builder._replacement_reference_resampling.setCurrentIndex(
        builder._replacement_reference_resampling.findData("nearest")
    )
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(replacement_path), "")):
        builder._replace_selected()
    result = np.asarray(builder._working_image)
    assert result[2:6, 2:6, 3].tolist() == [
        [0, 0, 64, 64],
        [0, 0, 64, 64],
        [128, 128, 255, 255],
        [128, 128, 255, 255],
    ]
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    builder.redo()
    assert np.asarray(builder._working_image)[2, 4, 3] == 64


def test_atlas_resize_remaps_details_shapes_alpha_and_project_undo_redo(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((6, 8, 4), (50, 80, 110, 0), dtype=np.uint8)
    pixels[1:5, 1:4] = (50, 80, 110, 127)
    pixels[2, 2, 3] = 0
    source_path = tmp_path / "source.png"
    Image.fromarray(pixels, "RGBA").save(source_path)
    load_pixels(builder, pixels, source_path)
    add_polygon(builder, "leaves", 1, 1, 3, 3,
                [[0, 0], [2, 0], [2, 2], [0, 2]])
    builder._selected = 0
    detail_path = tmp_path / "detail.png"
    Image.new("RGBA", (2, 2), (200, 100, 40, 128)).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    mask_path = tmp_path / "detail-mask.png"
    Image.frombytes("L", (2, 2), bytes([255, 0, 0, 255])).save(mask_path)
    builder._detail_layers[0]["mask_png"] = import_layer_mask(
        mask_path, builder._detail_layers[0]
    )
    builder._detail_layers[0]["x"] = 2
    builder._detail_layers[0]["y"] = 1
    builder._push_history()
    builder._resize_atlas_to_size((16, 12), resampling="smooth")
    assert builder._working_image.size == (16, 12)
    assert (builder._regions[0]["x"], builder._regions[0]["y"],
            builder._regions[0]["width"], builder._regions[0]["height"]) == (2, 2, 6, 6)
    assert builder._regions[0]["points"] == [[0, 0], [5, 0], [5, 5], [0, 5]]
    assert set(builder._working_image.getchannel("A").getdata()) <= {0, 127}
    assert (builder._detail_layers[0]["x"], builder._detail_layers[0]["y"]) == (4, 2)
    with _decode(builder._detail_layers[0]) as detail:
        assert detail.size == (4, 4)
        assert set(detail.getchannel("A").getdata()) == {128}
        with _decode_mask(builder._detail_layers[0], detail.size) as mask:
            assert mask.size == (4, 4)
            assert set(mask.getdata()) == {0, 255}
    builder.undo()
    assert builder._working_image.size == (8, 6)
    assert builder._regions[0]["width"] == 3
    with _decode(builder._detail_layers[0]) as detail:
        assert detail.size == (2, 2)
    builder.redo()
    assert builder._working_image.size == (16, 12)

    project_path = tmp_path / "resized.atlas.json"
    save_project(
        project_path, builder._source_path, builder._working_image.size,
        builder._regions, builder._project_settings(), None,
    )
    builder._load_project(str(project_path))
    assert builder._working_image.size == (16, 12)
    assert builder._regions[0]["x"] == 2
    reopened = TextureAtlasBuilder(builder._settings)
    try:
        reopened._recovery_path = tmp_path / "reopened-recovery.atlas.json"
        reopened._load_project(str(project_path))
        assert reopened._working_image.size == (16, 12)
        assert reopened._regions[0]["width"] == 6
        assert reopened._working_image.getpixel((4, 4))[3] in (0, 127)
    finally:
        reopened.close()
        sip.delete(reopened)


def test_multi_atlas_workspace_browses_members_and_rejects_stale_region_ids(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    projects = []
    for index, name in enumerate(("body", "trim")):
        path = projects_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (8, 6), (40 + index, 70, 100, 173))
        regions = [{
            "name": name, "x": index, "y": 1, "width": 3, "height": 2,
        }]
        save_project(path, f"/assets/{name}.png", image.size, regions, {}, image)
        image.close()
        projects.append(path)
    workspace_path = projects_dir / "project.atlas-workspace.json"
    document = builder._create_atlas_workspace(projects, workspace_path)
    assert len(document["atlases"]) == 2
    assert all(
        (projects_dir / atlas["project"]).is_file()
        for atlas in document["atlases"]
    )

    selected = document["atlases"][1]
    def open_second_member(dialog):
        dialog.findChild(QListWidget).setCurrentRow(1)
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=open_second_member):
        builder._show_atlas_workspace(str(workspace_path))
    assert builder._regions[0]["name"] == "trim"
    assert builder._working_image.size == (8, 6)
    assert "stable region IDs verified" in builder._status.text()
    current = builder._working_image.copy()
    changed_regions = [{"name": "renamed", "x": 1, "y": 1, "width": 3, "height": 2}]
    replacement = Image.new("RGBA", (8, 6), (200, 30, 40, 255))
    save_project(
        projects[1], "/assets/trim.png", replacement.size,
        changed_regions, {}, replacement,
    )
    replacement.close()
    with patch.object(builder, "_show_error") as show_error:
        builder._open_workspace_member(str(workspace_path), selected["id"])
    show_error.assert_called_once()
    assert builder._working_image.tobytes() == current.tobytes()
    current.close()


def test_workspace_member_edits_keep_region_ids_and_checkpoint_before_switching(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    projects = []
    for name in ("body", "trim"):
        path = projects_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (8, 6), (40, 70, 100, 173))
        regions = [
            {"name": f"{name} front", "x": 0, "y": 0, "width": 3, "height": 2},
            {"name": f"{name} back", "x": 4, "y": 3, "width": 3, "height": 2},
        ]
        save_project(path, f"/assets/{name}.png", image.size, regions, {}, image)
        image.close()
        projects.append(path)

    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    body_entry, trim_entry = manifest["atlases"]
    original_ids = list(body_entry["region_ids"])
    builder._open_workspace_member(str(workspace_path), body_entry["id"])

    builder._regions[0]["name"] = "Body front edited"
    builder._regions.append({
        "name": "Body trim", "group": "", "locked": False,
        "x": 3, "y": 0, "width": 1, "height": 2,
    })
    builder._regions.reverse()
    builder._working_image.putpixel((0, 0), (220, 30, 40, 127))
    builder._schedule_autosave()

    assert builder._save_workspace_member()
    saved = read_workspace(workspace_path)
    updated_body = next(
        entry for entry in saved["atlases"] if entry["id"] == body_entry["id"]
    )
    resolved = resolve_region_ids(workspace_path, body_entry["id"])
    assert [region_id for region_id, _region in resolved] == [
        updated_body["region_ids"][0], updated_body["region_ids"][1],
        updated_body["region_ids"][2],
    ]
    assert updated_body["region_ids"][1:] == [original_ids[1], original_ids[0]]
    assert updated_body["region_ids"][0] not in original_ids
    assert resolved[2][1]["name"] == "Body front edited"
    assert len(set(updated_body["region_ids"])) == 3

    builder._regions[0]["name"] = "Body trim edited before switching"
    builder._schedule_autosave()
    saved_before_switch = projects[0].read_bytes()
    builder._open_workspace_member(str(workspace_path), trim_entry["id"])
    assert projects[0].read_bytes() == saved_before_switch
    member_recovery = builder._workspace_member_recovery_file(
        workspace_path, body_entry["id"],
    )
    assert member_recovery.is_file()
    checkpoint = load_project(member_recovery)
    assert checkpoint["regions"][0]["name"] == "Body trim edited before switching"
    builder._open_workspace_member(str(workspace_path), body_entry["id"])
    reopened_body = load_project(projects[0])
    assert any(
        region["name"] == "Body front edited"
        for region in reopened_body["regions"]
    )
    assert builder._regions[0]["name"] == "Body trim edited before switching"
    assert builder._working_image.getpixel((0, 0)) == (220, 30, 40, 127)
    assert builder._workspace_atlas_id == body_entry["id"]


def test_unsaved_workspace_drafts_recover_independently_for_multiple_members(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "multi-recovery"
    workspace_dir.mkdir()
    projects = []
    for name in ("body", "trim"):
        project = workspace_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (6, 6), (30, 60, 90, 177))
        save_project(
            project, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 0, "y": 0, "width": 4, "height": 4,
              "locked": False, "group": ""}],
            {}, image,
        )
        image.close()
        projects.append(project)
    workspace_path = workspace_dir / "project.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(projects, workspace_path)
    body, trim = workspace["atlases"]
    builder._open_workspace_member(str(workspace_path), body["id"])
    builder._working_image.putpixel((1, 1), (200, 30, 40, 177))
    builder._schedule_autosave()
    builder._open_workspace_member(str(workspace_path), trim["id"])
    builder._working_image.putpixel((2, 2), (40, 200, 60, 177))
    builder._schedule_autosave()
    builder._open_workspace_member(str(workspace_path), body["id"])

    restarted = TextureAtlasBuilder(builder._settings)
    restarted._recovery_path = tmp_path / "other-recovery.atlas.json"
    try:
        restarted._open_workspace_member(str(workspace_path), body["id"])
        assert restarted._working_image.getpixel((1, 1)) == (200, 30, 40, 177)
        restarted._open_workspace_member(str(workspace_path), trim["id"])
        assert restarted._working_image.getpixel((2, 2)) == (40, 200, 60, 177)
        assert projects[0].read_bytes() != projects[1].read_bytes()
        assert builder._workspace_has_member_recovery(workspace_path)
    finally:
        restarted.close()


def test_workspace_member_save_refuses_external_project_changes(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    project = projects_dir / "body.atlas.json"
    image = Image.new("RGBA", (8, 6), (40, 70, 100, 173))
    save_project(
        project, "/assets/body.png", image.size,
        [{"name": "body", "x": 1, "y": 1, "width": 3, "height": 2}],
        {}, image,
    )
    image.close()
    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project], workspace_path)
    atlas_id = manifest["atlases"][0]["id"]
    builder._open_workspace_member(str(workspace_path), atlas_id)
    builder._regions[0]["name"] = "local edit"

    external = Image.new("RGBA", (8, 6), (200, 30, 40, 255))
    save_project(
        project, "/assets/body.png", external.size,
        [{"name": "external edit", "x": 1, "y": 1, "width": 3, "height": 2}],
        {}, external,
    )
    external.close()

    with patch.object(builder, "_show_error") as show_error:
        assert not builder._save_workspace_member()
    show_error.assert_called_once()
    assert load_project(project)["regions"][0]["name"] == "external edit"


def test_workspace_material_transaction_preserves_alpha_and_shares_undo_redo(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    projects = []
    originals = {}
    for name, offset in (("body", 20), ("trim", 60)):
        path = projects_dir / f"{name}.atlas.json"
        pixels = np.full((6, 8, 4), (offset, 80, 120, 173), dtype=np.uint8)
        pixels[1:4, 1:4] = (offset, 70, 100, 127)
        pixels[2, 2] = (offset, 70, 100, 0)
        regions = [
            {"name": f"{name} front", "x": 1, "y": 1, "width": 3, "height": 3,
             "locked": False, "group": ""},
        ]
        if name == "body":
            regions.append({
                "name": "protected", "x": 5, "y": 1, "width": 2, "height": 2,
                "locked": True, "group": "",
            })
        image = Image.fromarray(pixels, "RGBA")
        save_project(path, f"/assets/{name}.png", image.size, regions, {}, image)
        image.close()
        projects.append(path)
        originals[path] = pixels

    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    body_entry, trim_entry = manifest["atlases"]
    ids_by_atlas = {
        atlas["id"]: [region_id for region_id, _region in resolve_region_ids(
            workspace_path, atlas["id"]
        )]
        for atlas in manifest["atlases"]
    }
    builder._open_workspace_member(str(workspace_path), body_entry["id"])
    builder._material = Image.new("RGBA", (2, 2), (210, 30, 50, 255))
    builder._regions[0]["name"] = "body front edited before workspace apply"
    builder._working_image.putpixel((0, 0), (220, 30, 40, 127))

    with patch.object(builder, "_show_error") as show_error:
        assert builder._apply_workspace_material([
            (body_entry["id"], ids_by_atlas[body_entry["id"]][0]),
            (trim_entry["id"], ids_by_atlas[trim_entry["id"]][0]),
        ])
    show_error.assert_not_called()
    after_body = load_project(projects[0])
    after_trim = load_project(projects[1])
    with decode_project_image(after_body) as body_image:
        assert body_image.getpixel((1, 1))[3] == 127
        assert body_image.getpixel((2, 2))[3] == 0
        assert body_image.getpixel((7, 5)) == tuple(originals[projects[0]][5, 7])
        assert body_image.getpixel((5, 1)) == tuple(originals[projects[0]][1, 5])
        assert body_image.getpixel((1, 1))[:3] != tuple(originals[projects[0]][1, 1, :3])
    with decode_project_image(after_trim) as trim_image:
        assert trim_image.getpixel((1, 1))[3] == 127
        assert trim_image.getpixel((7, 5)) == tuple(originals[projects[1]][5, 7])
    assert after_body["regions"][0]["name"] == (
        "body front edited before workspace apply"
    )
    reopened_builder = TextureAtlasBuilder(builder._settings)
    reopened_builder._recovery_path = tmp_path / "restart-recovery.atlas.json"
    try:
        reopened_builder._open_workspace_member(
            str(workspace_path), body_entry["id"]
        )
        assert reopened_builder._workspace_history_index == 1
        reopened_builder.undo()
        undone_body = load_project(projects[0])
        assert undone_body["regions"][0]["name"] == (
            "body front edited before workspace apply"
        )
        with decode_project_image(undone_body) as body_image:
            assert body_image.getpixel((0, 0)) == (220, 30, 40, 127)
            assert body_image.getpixel((1, 1)) == tuple(originals[projects[0]][1, 1])
        undo_expectation = [path.read_bytes() for path in projects]
        reopened_builder.redo()
        assert [path.read_bytes() for path in projects] != undo_expectation
        assert reopened_builder._workspace_atlas_id == body_entry["id"]
    finally:
        reopened_builder.close()


def test_persistent_workspace_links_apply_target_specific_mirroring(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "linked-workspace"
    projects_dir.mkdir()
    projects = []
    for name in ("source", "target"):
        path = projects_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (8, 5), (30, 50, 70, 181))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 1, "y": 1, "width": 4, "height": 2}],
            {}, image,
        )
        image.close()
        projects.append(path)
    workspace_path = projects_dir / "project.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(projects, workspace_path)
    source_atlas, target_atlas = workspace["atlases"]
    source_region_id = source_atlas["region_ids"][0]
    target_region_id = target_atlas["region_ids"][0]
    links_path = workspace_path.with_name(
        workspace_path.name + ".links.json"
    )
    write_workspace_links(
        links_path,
        {
            "format": "formatomancer-texture-atlas-workspace-links",
            "version": 1, "workspace_id": workspace["id"],
            "links": [{
                "id": str(uuid.uuid4()),
                "source": [source_atlas["id"], source_region_id],
                "target": [target_atlas["id"], target_region_id],
                "mirror": True,
            }],
        },
        workspace,
    )
    saved_links = read_workspace_links(links_path, workspace)
    linked_targets = [tuple(link["target"]) for link in saved_links]
    mirrored_targets = {
        link["target"][1] for link in saved_links if link["mirror"]
    }
    builder._open_workspace_member(str(workspace_path), source_atlas["id"])
    builder._material = Image.new("RGB", (4, 2))
    for y in range(2):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 70, 20, 10))
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("perspective")
    )
    builder._material_repeat.setChecked(False)
    builder._material_shading.setChecked(False)
    assert builder._save_workspace_member()
    before_apply = [path.read_bytes() for path in projects]
    synchronized_previews = []

    def accept_preview(tiles, total):
        synchronized_previews.extend(
            (caption, image.tobytes()) for caption, image in tiles
        )
        assert total == 2
        return True

    with patch.object(builder, "_show_error") as show_error:
        with patch.object(
                builder, "_confirm_workspace_material_preview",
                side_effect=accept_preview):
            assert builder._apply_workspace_material(
                [
                    (source_atlas["id"], source_region_id),
                    *linked_targets,
                ],
                mirrored_targets=mirrored_targets,
                show_preview=True,
            )
    show_error.assert_not_called()
    assert len(synchronized_previews) == 2
    assert synchronized_previews[0][1] != synchronized_previews[1][1]
    after_apply = [path.read_bytes() for path in projects]
    outputs = [load_project(path) for path in projects]
    with decode_project_image(outputs[0]) as source_image, \
            decode_project_image(outputs[1]) as target_image:
        source_crop = source_image.crop((1, 1, 5, 3))
        target_crop = target_image.crop((1, 1, 5, 3))
        mirrored_crop = ImageOps.mirror(target_crop)
        try:
            assert np.array_equal(
                np.asarray(source_crop), np.asarray(mirrored_crop),
            )
            assert target_image.getpixel((1, 1))[3] == 181
            assert target_image.getpixel((0, 0)) == (30, 50, 70, 181)
        finally:
            source_crop.close()
            target_crop.close()
            mirrored_crop.close()
    builder.undo()
    assert [path.read_bytes() for path in projects] == before_apply
    builder.redo()
    assert [path.read_bytes() for path in projects] == after_apply
    builder._material.close()
    builder._material = None


def test_linked_details_copy_pixels_and_mask_as_one_protected_transaction(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "linked-details"
    workspace_dir.mkdir()
    detail_path = tmp_path / "detail.png"
    detail_pixels = np.zeros((4, 4, 4), dtype=np.uint8)
    detail_pixels[:] = (205, 35, 25, 230)
    Image.fromarray(detail_pixels, "RGBA").save(detail_path)
    source_layer = import_layer(detail_path)
    source_layer["name"] = "Fabric detail"
    source_layer["x"] = 1
    source_layer["y"] = 1
    projects = []
    for name in ("source", "target"):
        path = workspace_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (8, 6), (50, 70, 90, 127))
        if name == "target":
            image.putpixel((2, 2), (50, 70, 90, 0))
        region = {
            "name": name, "x": 1, "y": 1, "width": 4, "height": 4,
            "mask_runs": [[y, 0, 3] for y in range(4)],
            "locked": False, "group": "",
        }
        save_project(
            path, f"/assets/{name}.png", image.size, [region],
            {"details": [source_layer] if name == "source" else []},
            image,
        )
        image.close()
        projects.append(path)

    workspace_path = workspace_dir / "project.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(projects, workspace_path)
    source_atlas, target_atlas = workspace["atlases"]
    write_workspace_links(
        workspace_path.with_name(workspace_path.name + ".links.json"),
        {
            "format": "formatomancer-texture-atlas-workspace-links",
            "version": 1, "workspace_id": workspace["id"],
            "links": [{
                "id": str(uuid.uuid4()),
                "source": [source_atlas["id"], source_atlas["region_ids"][0]],
                "target": [target_atlas["id"], target_atlas["region_ids"][0]],
                "mirror": False,
            }],
        },
        workspace,
    )
    builder._open_workspace_member(str(workspace_path), source_atlas["id"])
    builder._selected = 0
    builder._detail_layers = [source_layer]
    builder._refresh_details(0)
    with patch.object(builder, "_confirm_workspace_material_preview", return_value=True):
        with patch.object(builder, "_show_error") as show_error:
            builder._sync_detail_style_to_workspace_links(copy_pixels=True)
    show_error.assert_not_called()

    target_project = load_project(projects[1])
    target_saved_layer = target_project["settings"]["details"][0]
    with _decode(target_saved_layer) as pixels, _decode_mask(
            target_saved_layer, (4, 4)) as mask:
        assert pixels.getpixel((1, 1)) == (205, 35, 25, 230)
        assert mask.getpixel((1, 1)) == 255
        assert mask.getpixel((3, 1)) == 0
    with decode_project_image(target_project) as target_image:
        assert target_image.getpixel((2, 2))[3] == 0
        assert target_image.getpixel((7, 5)) == (50, 70, 90, 127)
    builder.undo()
    undone = load_project(projects[1])
    assert undone["settings"]["details"] == []
    builder.redo()
    redone = load_project(projects[1])
    assert redone["settings"]["details"][0]["name"] == source_layer["name"]
    assert redone["settings"]["details"][0]["x"] == 1
    assert redone["settings"]["details"][0]["mask_png"]


def test_linked_details_style_sync_preserves_target_content_and_is_undoable(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "details-workspace"
    workspace_dir.mkdir()
    paths = []
    for name, color in (("source", (230, 35, 25, 210)),
                        ("target", (20, 45, 230, 190))):
        image_path = workspace_dir / f"{name}-detail.png"
        Image.new("RGBA", (3, 2), color).save(image_path)
        layer = import_layer(str(image_path))
        layer["name"] = "Fabric highlights"
        layer["x"] = 0 if name == "source" else 3
        layer["opacity"] = 35 if name == "source" else 90
        layer["brightness"] = 25 if name == "source" else -10
        layer["match_contrast"] = 70 if name == "source" else 15
        project_path = workspace_dir / f"{name}.atlas.json"
        base = Image.new("RGBA", (8, 6), (50, 70, 90, 173))
        save_project(
            project_path, f"/assets/{name}.png", base.size,
            [{"name": "cloth", "x": 1, "y": 1, "width": 4, "height": 3,
              "locked": False, "group": ""}],
            {"details": [layer]}, base,
        )
        base.close()
        paths.append(project_path)
    workspace_path = workspace_dir / "project.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(paths, workspace_path)
    source_entry, target_entry = workspace["atlases"]
    write_workspace_links(
        workspace_path.with_name(workspace_path.name + ".links.json"),
        {
            "format": "formatomancer-texture-atlas-workspace-links",
            "version": 1, "workspace_id": workspace["id"],
            "links": [{
                "id": str(uuid.uuid4()),
                "source": [source_entry["id"], source_entry["region_ids"][0]],
                "target": [target_entry["id"], target_entry["region_ids"][0]],
                "mirror": False,
            }],
        },
        workspace,
    )
    builder._open_workspace_member(str(workspace_path), source_entry["id"])
    builder._selected = 0
    builder._detail_list.setCurrentRow(0)
    assert builder._save_workspace_member()
    target_before = load_project(paths[1])
    target_before_layer = copy.deepcopy(target_before["settings"]["details"][0])
    target_base_before = decode_project_image(target_before)
    target_base_pixels = np.asarray(target_base_before).copy()
    target_base_before.close()
    before_bytes = [path.read_bytes() for path in paths]
    previews = []

    def accept_preview(items, total, **kwargs):
        assert total == 1
        assert kwargs["title"] == "Synchronized Linked Details Preview"
        previews.append(items[0][1].tobytes())
        return True

    with patch.object(builder, "_confirm_workspace_material_preview",
                      side_effect=accept_preview):
        with patch.object(builder, "_show_error") as show_error:
            builder._sync_detail_style_to_workspace_links()
    show_error.assert_not_called()
    assert previews
    synced = load_project(paths[1])["settings"]["details"][0]
    assert synced["opacity"] == 35
    assert synced["brightness"] == 25
    assert synced["match_contrast"] == 70
    for key in ("png", "mask_png", "x", "y", "scale", "rotation", "conform"):
        assert synced[key] == target_before_layer[key]
    target_base_after = decode_project_image(load_project(paths[1]))
    try:
        np.testing.assert_array_equal(
            np.asarray(target_base_after), target_base_pixels,
        )
    finally:
        target_base_after.close()
    after_bytes = [path.read_bytes() for path in paths]
    builder.undo()
    assert [path.read_bytes() for path in paths] == before_bytes
    builder.redo()
    assert [path.read_bytes() for path in paths] == after_bytes


def test_workspace_layout_rebinding_dialog_maps_every_region_explicitly(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "layout-rebind"
    workspace_dir.mkdir()
    projects = []
    for name in ("source", "target"):
        path = workspace_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (6, 6), (50, 70, 90, 255))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 1, "y": 1, "width": 3, "height": 3,
              "locked": False, "group": ""}],
            {}, image,
        )
        image.close()
        projects.append(path)
    workspace_path = workspace_dir / "project.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(projects, workspace_path)
    source_atlas, target_atlas = workspace["atlases"]
    source_ref = (source_atlas["id"], source_atlas["region_ids"][0])
    target_ref = (target_atlas["id"], target_atlas["region_ids"][0])
    old_source = (str(uuid.uuid4()), str(uuid.uuid4()))
    old_target = (str(uuid.uuid4()), str(uuid.uuid4()))
    normalized = {
        "source": old_source,
        "targets": [{
            "region": old_target, "mirror": True,
            "landmarks": [[0, 0], [1, 0], [1, 1], [0, 1]],
        }],
    }

    def accept_mapping(dialog):
        combos = dialog.findChildren(QComboBox)
        assert len(combos) == 2
        for combo, reference in zip(combos, (source_ref, target_ref)):
            index = next(
                index for index in range(combo.count())
                if combo.itemData(index) == reference
            )
            combo.setCurrentIndex(index)
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=accept_mapping):
        mapping = builder._prompt_layout_region_rebinding(
            normalized, workspace, source_ref, [target_ref],
        )
    assert mapping == {old_source: source_ref, old_target: target_ref}


def test_workspace_undo_refuses_to_overwrite_external_member_changes(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    project = projects_dir / "body.atlas.json"
    image = Image.new("RGBA", (6, 6), (30, 60, 90, 255))
    save_project(
        project, "/assets/body.png", image.size,
        [{"name": "body", "x": 1, "y": 1, "width": 3, "height": 3,
          "locked": False, "group": ""}], {}, image,
    )
    image.close()
    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project], workspace_path)
    atlas = manifest["atlases"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._material = Image.new("RGBA", (2, 2), (200, 20, 30, 255))
    assert builder._apply_workspace_material([(atlas["id"], atlas["region_ids"][0])])
    history_index = builder._workspace_history_index
    project.write_bytes(project.read_bytes() + b"\n")
    external_bytes = project.read_bytes()

    with patch.object(builder, "_show_error") as show_error:
        builder.undo()
    show_error.assert_called_once()
    assert "changed since" in str(show_error.call_args.args[1])
    assert project.read_bytes() == external_bytes
    assert builder._workspace_history_index == history_index
    builder._material.close()
    builder._material = None


def test_workspace_undo_rejects_oversized_project_before_reading_history(
        atlas_builder, tmp_path):
    builder = atlas_builder
    project = tmp_path / "member.atlas.json"
    workspace_path = tmp_path / "project.atlas-workspace.json"
    image = Image.new("RGBA", (6, 6), (30, 60, 90, 255))
    save_project(
        project, "/assets/member.png", image.size,
        [{"name": "member", "x": 1, "y": 1, "width": 3, "height": 3,
          "locked": False, "group": ""}], {}, image,
    )
    image.close()
    manifest = builder._create_atlas_workspace([project], workspace_path)
    atlas = manifest["atlases"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._material = Image.new("RGBA", (2, 2), (200, 20, 30, 255))
    assert builder._apply_workspace_material([(atlas["id"], atlas["region_ids"][0])])
    history_index = builder._workspace_history_index
    with patch.object(
            builder, "_workspace_project_bytes",
            side_effect=ValueError("Workspace atlas project exceeds the 96 MiB limit")):
        with patch.object(builder, "_show_error") as show_error:
            builder.undo()
    show_error.assert_called_once()
    assert builder._workspace_history_index == history_index
    builder._material.close()
    builder._material = None


def test_workspace_open_recovers_interrupted_transaction_before_image_load(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    project_path = projects_dir / "body.atlas.json"
    image = Image.new("RGBA", (6, 6), (30, 60, 90, 127))
    save_project(
        project_path, "/assets/body.png", image.size,
        [{"name": "body", "x": 1, "y": 1, "width": 3, "height": 3,
          "locked": False, "group": ""}], {}, image,
    )
    image.close()
    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    before_project = project_path.read_bytes()
    before_manifest = workspace_path.read_bytes()
    changed = Image.new("RGBA", (6, 6), (200, 20, 30, 127))
    save_project(
        project_path, "/assets/body.png", changed.size,
        [{"name": "body", "x": 1, "y": 1, "width": 3, "height": 3,
          "locked": False, "group": ""}], {}, changed,
    )
    changed.close()
    after_project = project_path.read_bytes()
    transaction = {
        "before_manifest": before_manifest,
        "after_manifest": before_manifest,
        "before_projects": {project_path: before_project},
        "after_projects": {project_path: after_project},
    }
    history_path = workspace_path.with_name(
        workspace_path.name + ".history.json"
    )
    write_history(
        history_path, manifest["id"], [], 0, pending=transaction,
    )

    builder._open_workspace_member(
        str(workspace_path), manifest["atlases"][0]["id"]
    )

    assert project_path.read_bytes() == before_project
    history = read_history(history_path, projects_dir, manifest["id"])
    assert history["pending"] is None


def test_workspace_seam_links_preserve_alpha_locks_and_share_undo(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    projects = []
    for name, color, alpha in (
            ("left", (20, 40, 60), 73), ("right", (220, 140, 80), 191)):
        path = workspace_dir / f"{name}.atlas.json"
        pixels = np.zeros((5, 5, 4), dtype=np.uint8)
        pixels[:, :] = (*color, alpha)
        pixels[2, 3] = (5, 10, 15, 127)
        regions = [{
            "name": name, "x": 1, "y": 1, "width": 3, "height": 3,
            "locked": False, "group": "",
        }]
        if name == "left":
            regions.append({
                "name": "guard", "x": 3, "y": 2, "width": 1, "height": 1,
                "locked": True, "group": "",
            })
        image = Image.fromarray(pixels, "RGBA")
        save_project(path, f"/assets/{name}.png", image.size, regions, {}, image)
        image.close()
        projects.append(path)
    workspace_path = workspace_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    left_entry, right_entry = manifest["atlases"]
    builder._open_workspace_member(str(workspace_path), left_entry["id"])
    left_ids = left_entry["region_ids"]
    right_ids = right_entry["region_ids"]
    links = [{
        "first": (left_entry["id"], left_ids[0]),
        "first_edge": "right",
        "second": (right_entry["id"], right_ids[0]),
        "second_edge": "left",
        "alignment": "center",
        "reverse": False,
        "offset": 0,
        "wrap": False,
    }]

    builder._working_image.putpixel((0, 0), (77, 88, 99, 201))
    builder._workspace_member_dirty = True
    before_project_bytes = [path.read_bytes() for path in projects]

    preview_pixels = []

    def cancel_preview(previews, _total, **_kwargs):
        preview_pixels.append(previews[0][1].getpixel((0, 0)))
        return False

    with patch.object(
            builder, "_confirm_workspace_material_preview",
            side_effect=cancel_preview) as preview:
        assert not builder._apply_workspace_seams(
            links, blend_width=1, strength=1.0,
            color_tolerance=None, unify_corners=True,
        )
    preview_tiles, total = preview.call_args.args
    assert total == len(preview_tiles) == 2
    assert preview.call_args.kwargs["title"] == "Synchronized Workspace Seam Preview"
    assert preview_pixels == [(77, 88, 99, 201)]
    assert [path.read_bytes() for path in projects] == before_project_bytes
    for path, original_color in zip(projects, ((20, 40, 60), (220, 140, 80))):
        with decode_project_image(load_project(path)) as image:
            assert image.getpixel((1, 1)) == (*original_color, 73 if path == projects[0] else 191)

    with patch.object(
            builder, "_confirm_workspace_material_preview",
            return_value=True) as preview:
        assert builder._apply_workspace_seams(
            links, blend_width=1, strength=1.0,
            color_tolerance=None, unify_corners=True,
        )
    assert len(preview.call_args.args[0]) == 2
    left_project = load_project(projects[0])
    right_project = load_project(projects[1])
    with decode_project_image(left_project) as left_image:
        assert left_image.getpixel((0, 0)) == (77, 88, 99, 201)
        assert left_image.getpixel((3, 1))[:3] == (120, 90, 70)
        assert left_image.getpixel((3, 1))[3] == 73
        assert left_image.getpixel((3, 2)) == (5, 10, 15, 127)
    with decode_project_image(right_project) as right_image:
        assert right_image.getpixel((1, 1))[:3] == (120, 90, 70)
        assert right_image.getpixel((1, 1))[3] == 191
        assert right_image.getpixel((0, 0)) == (220, 140, 80, 191)

    reopened = TextureAtlasBuilder(builder._settings)
    reopened._recovery_path = tmp_path / "seam-reopen-recovery.atlas.json"
    try:
        reopened._open_workspace_member(
            str(workspace_path), left_entry["id"]
        )
        assert reopened._workspace_history_index == 1
        reopened.undo()
        with decode_project_image(load_project(projects[0])) as left_image:
            assert left_image.getpixel((3, 1)) == (20, 40, 60, 73)
        with decode_project_image(load_project(projects[1])) as right_image:
            assert right_image.getpixel((1, 1)) == (220, 140, 80, 191)
        reopened.redo()
        with decode_project_image(load_project(projects[1])) as right_image:
            assert right_image.getpixel((1, 1)) == (120, 90, 70, 191)
    finally:
        reopened.close()
        sip.delete(reopened)


def test_workspace_seam_graph_persists_edge_orientation_and_corner_policy(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "seam-graph"
    workspace_dir.mkdir()
    projects = []
    for name in ("coat-left", "coat-right"):
        path = workspace_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (8, 8), (50, 80, 100, 190))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 0, "y": 0, "width": 8, "height": 8,
              "locked": False, "group": ""}], {}, image,
        )
        image.close()
        projects.append(path)
    workspace_path = workspace_dir / "garment.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    first, second = manifest["atlases"]
    seam = {
        "id": str(uuid.uuid4()),
        "first": [first["id"], first["region_ids"][0]],
        "first_edge": "right",
        "second": [second["id"], second["region_ids"][0]],
        "second_edge": "left",
        "alignment": "center",
        "reverse": True,
        "offset": 3,
        "wrap": False,
        "unify_corners": True,
    }
    registry_path = workspace_path.with_name(workspace_path.name + ".links.json")
    write_workspace_links(registry_path, {
        "format": "formatomancer-texture-atlas-workspace-links",
        "version": 1, "workspace_id": manifest["id"],
        "links": [], "seams": [seam],
    }, manifest)
    builder._open_workspace_member(str(workspace_path), first["id"])

    def edit_saved_pair(dialog):
        queue = dialog.findChild(QListWidget, "workspaceSeamQueue")
        queue.setCurrentRow(0)
        edge = dialog.findChild(QComboBox, "workspaceSeamFirstEdge")
        edge.setCurrentIndex(edge.findData("bottom"))
        dialog.findChild(QComboBox, "workspaceSeamAlignment").setCurrentIndex(
            dialog.findChild(QComboBox, "workspaceSeamAlignment").findData("start")
        )
        dialog.findChild(QSpinBox, "workspaceSeamOffset").setValue(7)
        dialog.findChild(QCheckBox, "workspaceSeamReverse").setChecked(False)
        dialog.findChild(QPushButton, "workspaceSeamUpdate").click()
        return QDialog.DialogCode.Accepted

    with patch.object(
            QDialog, "exec", edit_saved_pair), patch.object(
            builder, "_apply_workspace_seams", return_value=True,
    ) as apply_seams:
        builder._open_workspace_seam_dialog()
    restored_queue = apply_seams.call_args.args[0]
    assert len(restored_queue) == 1
    assert restored_queue[0]["id"] == seam["id"]
    assert restored_queue[0]["first_edge"] == "bottom"
    assert restored_queue[0]["alignment"] == "start"
    assert restored_queue[0]["offset"] == 7
    assert restored_queue[0]["reverse"] is False
    assert restored_queue[0]["unify_corners"] is True
    reopened = TextureAtlasBuilder(builder._settings)
    reopened._recovery_path = tmp_path / "seam-graph-reopen.atlas.json"
    try:
        reopened._open_workspace_member(str(workspace_path), first["id"])
        restored = read_workspace_seam_links(registry_path, read_workspace(workspace_path))
        assert restored[0]["id"] == seam["id"]
        assert restored[0]["first_edge"] == "bottom"
        assert restored[0]["second_edge"] == "left"
        assert restored[0]["alignment"] == "start"
        assert restored[0]["reverse"] is False
        assert restored[0]["offset"] == 7
        assert restored[0]["unify_corners"] is True
    finally:
        reopened.close()
        sip.delete(reopened)


def test_workspace_lod_export_keeps_members_distinct_alpha_and_source_files(
        atlas_builder, tmp_path):
    builder = atlas_builder
    workspace_dir = tmp_path / "lod-workspace"
    (workspace_dir / "first").mkdir(parents=True)
    (workspace_dir / "second").mkdir()
    projects = []
    detail_path = tmp_path / "lod-detail.png"
    Image.new("RGBA", (2, 2), (30, 240, 70, 255)).save(detail_path)
    detail_layer = import_layer(detail_path)
    detail_layer.update(name="LOD detail", x=0, y=0)
    for folder, color, alpha in (
            ("first", (230, 30, 20), 101), ("second", (20, 120, 210), 213)):
        path = workspace_dir / folder / "shared.atlas.json"
        pixels = np.empty((8, 8, 4), dtype=np.uint8)
        pixels[:] = (*color, alpha)
        pixels[2:6, 2:6, 3] = 0
        image = Image.fromarray(pixels, "RGBA")
        save_project(
            path, f"/assets/{folder}-source.png", image.size,
            [{"name": folder, "x": 1, "y": 1, "width": 6, "height": 6,
              "locked": False, "group": ""}],
            {"details": [detail_layer] if folder == "first" else []}, image,
        )
        image.close()
        projects.append(path)
    workspace_path = workspace_dir / "textures.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    builder._open_workspace_member(
        str(workspace_path), manifest["atlases"][0]["id"],
    )
    source_images = []
    for path in projects:
        with decode_project_image(load_project(path)) as image:
            source_images.append(np.asarray(image).copy())
    output = tmp_path / "game-textures"
    output.mkdir()
    item_answers = iter([
        ("PNG", True), ("8192", True),
        ("Require power-of-two dimensions", True),
    ])
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getInt",
            return_value=(2, True)), patch(
            "src.ui.texture_atlas_builder.QInputDialog.getItem",
            side_effect=lambda *args: next(item_answers)), patch(
            "src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory",
            return_value=str(output)):
        builder._export_workspace_texture_lods()

    outputs = sorted(output.glob("*.png"))
    assert len(outputs) == 4
    assert len({path.name for path in outputs}) == 4
    assert all("shared.atlas_" in path.name for path in outputs)
    for path in outputs:
        with Image.open(path) as variant:
            assert variant.size in ((4, 4), (2, 2))
            assert variant.mode == "RGBA"
            alpha = np.asarray(variant)[:, :, 3]
            assert 0 in alpha
            if "_LOD01" in path.name and "first" in path.name:
                assert variant.getpixel((0, 0))[:3] == (30, 240, 70)
    for path, original in zip(projects, source_images):
        project = load_project(path)
        assert project["source"].startswith("/assets/")
        with decode_project_image(project) as image:
            np.testing.assert_array_equal(np.asarray(image), original)


def test_workspace_autosave_recovers_unsaved_member_edits_and_stable_ids(
        atlas_builder, tmp_path):
    builder = atlas_builder
    project_path = tmp_path / "recoverable.atlas.json"
    original = Image.new("RGBA", (6, 6), (30, 50, 70, 193))
    save_project(
        project_path, "/assets/recoverable.png", original.size,
        [{"name": "body", "x": 1, "y": 1, "width": 4, "height": 4,
          "locked": False, "group": ""}], {}, original,
    )
    original.close()
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    atlas = manifest["atlases"][0]
    original_region_id = atlas["region_ids"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._working_image.putpixel((2, 2), (220, 40, 60, 137))
    builder._regions[0]["name"] = "edited body"
    builder._schedule_autosave()
    builder._autosave()
    _wait_for_project_save(builder)

    recovery = load_project(builder._recovery_path)
    metadata = recovery["settings"]["workspace_recovery"]
    assert metadata["atlas_id"] == atlas["id"]
    assert metadata["region_ids"] == [original_region_id]
    assert project_path.read_bytes() != builder._recovery_path.read_bytes()

    assert builder._restore_workspace_recovery(recovery, metadata)
    assert builder._atlas_workspace_path == str(workspace_path.absolute())
    assert builder._workspace_member_dirty
    assert builder._workspace_region_ids_by_token[
        builder._region_token(builder._regions[0])
    ] == original_region_id
    assert builder._working_image.getpixel((2, 2)) == (220, 40, 60, 137)
    assert builder._regions[0]["name"] == "edited body"

    assert builder._save_workspace_member()
    saved = load_project(project_path)
    with decode_project_image(saved) as image:
        assert image.getpixel((2, 2)) == (220, 40, 60, 137)
    assert resolve_region_ids(workspace_path, atlas["id"])[0][0] == original_region_id
    assert not builder._recovery_path.exists()


@pytest.mark.parametrize("failure_point", ["recovery", "checkpoint", "history"])
def test_workspace_recovery_failure_prevents_close_and_can_retry(
        atlas_builder, tmp_path, monkeypatch, failure_point):
    builder = atlas_builder
    project_path = tmp_path / "member.atlas.json"
    with Image.new("RGBA", (6, 6), (30, 50, 70, 193)) as original:
        save_project(
            project_path, "/assets/member.png", original.size,
            [{"name": "body", "x": 1, "y": 1, "width": 4, "height": 4}],
            {}, original,
        )
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    atlas_id = manifest["atlases"][0]["id"]
    builder._open_workspace_member(str(workspace_path), atlas_id)
    original_project = project_path.read_bytes()
    checkpoint = builder._workspace_member_recovery_file(workspace_path, atlas_id)
    builder._working_image.putpixel((2, 2), (220, 40, 60, 137))
    builder._schedule_autosave()
    builder._autosave_timer.stop()
    builder.show()
    errors = []
    monkeypatch.setattr(builder, "_show_error", lambda title, error: errors.append(str(error)))
    with monkeypatch.context() as failing:
        if failure_point == "history":
            def fail_history():
                raise OSError("history failed")
            failing.setattr(builder, "_persist_workspace_history", fail_history)
        else:
            target = builder._recovery_path if failure_point == "recovery" else checkpoint

            def fail_save(path, *args, **kwargs):
                if path == target:
                    raise OSError(f"{failure_point} failed")
                return save_project(path, *args, **kwargs)

            failing.setattr("src.ui.texture_atlas_builder.save_project", fail_save)
        assert not builder._autosave()
        builder.close()
        assert builder.isVisible()
        assert builder._working_image.getpixel((2, 2)) == (220, 40, 60, 137)
        assert builder._workspace_member_dirty
        assert builder._recovery_save_failed
        assert project_path.read_bytes() == original_project
        assert errors == [f"{failure_point} failed"]
    builder.close()
    assert builder._working_image is None
    assert project_path.read_bytes() == original_project
    with decode_project_image(load_project(checkpoint)) as image:
        assert image.getpixel((2, 2)) == (220, 40, 60, 137)


def test_workspace_autosave_refuses_recovery_after_external_member_change(
        atlas_builder, tmp_path):
    builder = atlas_builder
    project_path = tmp_path / "external.atlas.json"
    original = Image.new("RGBA", (4, 4), (30, 50, 70, 255))
    save_project(
        project_path, "/assets/external.png", original.size,
        [{"name": "body", "x": 0, "y": 0, "width": 4, "height": 4,
          "locked": False, "group": ""}], {}, original,
    )
    original.close()
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    atlas = manifest["atlases"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    builder._working_image.putpixel((1, 1), (200, 30, 40, 255))
    builder._autosave()
    _wait_for_project_save(builder)
    recovery = load_project(builder._recovery_path)

    external = load_project(project_path)
    with decode_project_image(external) as image:
        image.putpixel((0, 0), (12, 34, 56, 255))
        changed = image.copy()
    try:
        save_project(
            project_path, external["source"], changed.size, external["regions"],
            external["settings"], changed,
        )
    finally:
        changed.close()
    external_bytes = project_path.read_bytes()

    with pytest.raises(ValueError, match="changed after autosave"):
        builder._restore_workspace_recovery(
            recovery, recovery["settings"]["workspace_recovery"],
        )
    assert project_path.read_bytes() == external_bytes


@pytest.mark.parametrize(
    "mapping", ["planar", "radial", "perspective", "mesh", "silhouette_mesh"],
)
def test_workspace_material_supports_existing_mapping_modes(
        atlas_builder, tmp_path, mapping):
    builder = atlas_builder
    project_path = tmp_path / "mapped.atlas.json"
    original = Image.new("RGBA", (8, 8), (40, 80, 120, 127))
    save_project(
        project_path, "/assets/mapped.png", original.size,
        [{"name": "mapped", "x": 1, "y": 1, "width": 5, "height": 5,
          "locked": False, "group": ""}], {}, original,
    )
    original.close()
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    entry = manifest["atlases"][0]
    builder._open_workspace_member(str(workspace_path), entry["id"])
    builder._material = Image.new("RGBA", (3, 2), (220, 30, 50, 255))
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData(mapping)
    )
    builder._material_shading.setChecked(False)
    builder._material_mesh_rows.setValue(2)
    builder._material_mesh_columns.setValue(2)
    builder._material_mesh_resolution.setValue(2)

    assert builder._apply_workspace_material([
        (entry["id"], entry["region_ids"][0]),
    ])
    saved = load_project(project_path)
    with decode_project_image(saved) as result:
        assert result.getpixel((2, 2))[3] == 127
        assert result.getpixel((2, 2))[:3] != (40, 80, 120)
        assert result.getpixel((0, 0)) == (40, 80, 120, 127)
    builder._material.close()
    builder._material = None


def test_workspace_region_texture_transfer_preserves_alpha_and_undoes(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    source_path = projects_dir / "source.atlas.json"
    source = Image.new("RGBA", (6, 6), (15, 25, 35, 255))
    for y in range(2, 5):
        for x in range(2, 5):
            source.putpixel((x, y), (210, 40 + y, 30 + x, 255))
    save_project(
        source_path, "/assets/source.png", source.size,
        [{"name": "source", "x": 2, "y": 2, "width": 3, "height": 3,
          "locked": False, "group": ""}], {}, source,
    )
    source.close()
    target_path = projects_dir / "target.atlas.json"
    target = Image.new("RGBA", (6, 6), (70, 80, 90, 255))
    target.putpixel((1, 1), (70, 80, 90, 127))
    target.putpixel((2, 1), (70, 80, 90, 0))
    save_project(
        target_path, "/assets/target.png", target.size,
        [
            {"name": "target", "x": 1, "y": 1, "width": 4, "height": 3,
             "locked": False, "group": ""},
            {"name": "guard", "x": 3, "y": 1, "width": 1, "height": 3,
             "locked": True, "group": ""},
        ], {}, target,
    )
    target.close()
    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(
        [source_path, target_path], workspace_path,
    )
    source_entry, target_entry = manifest["atlases"]
    builder._open_workspace_member(str(workspace_path), source_entry["id"])
    before_target = target_path.read_bytes()
    source_texture = builder._workspace_region_texture(
        workspace_path, (source_entry["id"], source_entry["region_ids"][0]),
    )
    builder._material = source_texture
    builder._material_shading.setChecked(False)
    assert builder._apply_workspace_material([
        (target_entry["id"], target_entry["region_ids"][0]),
    ])

    saved = load_project(target_path)
    with decode_project_image(saved) as result:
        assert result.getpixel((1, 1))[3] == 127
        assert result.getpixel((2, 1))[3] == 0
        assert result.getpixel((3, 1)) == (70, 80, 90, 255)
        assert result.getpixel((1, 2))[:3] != (70, 80, 90)
        assert result.getpixel((0, 0)) == (70, 80, 90, 255)

    builder.undo()
    assert target_path.read_bytes() == before_target
    builder.redo()
    assert target_path.read_bytes() != before_target
    builder._material.close()
    builder._material = None


def test_workspace_transfer_dialog_works_without_loaded_material(
        atlas_builder, tmp_path):
    builder = atlas_builder
    paths = []
    for name, color, alpha in (
            ("source", (205, 45, 30), 255),
            ("target", (25, 65, 105), 83)):
        path = tmp_path / f"{name}.atlas.json"
        image = Image.new("RGBA", (5, 5), (*color, alpha))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 1, "y": 1, "width": 3, "height": 3,
              "locked": False, "group": ""}], {}, image,
        )
        image.close()
        paths.append(path)
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(paths, workspace_path)
    source_entry, target_entry = manifest["atlases"]
    builder._open_workspace_member(str(workspace_path), source_entry["id"])
    assert builder._material is None
    assert builder._btn_workspace_material.isEnabled()

    def accept_transfer(dialog):
        if dialog.windowTitle().startswith("Synchronized Workspace Material Preview"):
            return QDialog.DialogCode.Accepted
        source_toggle = next(
            control for control in dialog.findChildren(QCheckBox)
            if control.text() == "Use a workspace region as the texture source"
        )
        assert source_toggle.isChecked()
        members = next(
            control for control in dialog.findChildren(QListWidget)
            if control.accessibleName() == "Workspace material target regions"
        )
        for index in range(members.count()):
            item = members.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == (
                    target_entry["id"], target_entry["region_ids"][0]):
                item.setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=accept_transfer):
        builder._apply_material_to_workspace_dialog()
    saved = load_project(paths[1])
    with decode_project_image(saved) as result:
        assert result.getpixel((2, 2))[:3] != (25, 65, 105)
        assert result.getpixel((2, 2))[3] == 83


def test_workspace_transfer_mirrors_latest_active_source_before_applying(
        atlas_builder, tmp_path):
    builder = atlas_builder
    paths = []
    for name in ("source", "target"):
        path = tmp_path / f"{name}.atlas.json"
        image = Image.new("RGBA", (4, 4), (30, 50, 70, 127))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 0, "y": 0, "width": 4, "height": 4,
              "locked": False, "group": ""}], {}, image,
        )
        image.close()
        paths.append(path)
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(paths, workspace_path)
    source, target = manifest["atlases"]
    builder._open_workspace_member(str(workspace_path), source["id"])
    builder._working_image.putpixel((0, 0), (200, 15, 25, 127))
    builder._working_image.putpixel((3, 0), (15, 25, 200, 127))
    builder._schedule_autosave()
    builder._material_shading.setChecked(False)
    original_apply = builder._apply_workspace_material
    captured = []

    def apply(targets, **kwargs):
        captured.append((builder._material.getpixel((0, 0)),
                         builder._material.getpixel((3, 0))))
        return original_apply(targets, **kwargs)

    def accept(dialog):
        if dialog.windowTitle().startswith("Synchronized Workspace Material Preview"):
            return QDialog.DialogCode.Accepted
        mirror = next(
            widget for widget in dialog.findChildren(QCheckBox)
            if widget.accessibleName() == "Mirror workspace texture source"
        )
        mirror.setChecked(True)
        regions = next(
            widget for widget in dialog.findChildren(QListWidget)
            if widget.accessibleName() == "Workspace material target regions"
        )
        for index in range(regions.count()):
            item = regions.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == (
                    target["id"], target["region_ids"][0]):
                item.setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=accept):
        with patch.object(builder, "_apply_workspace_material", side_effect=apply):
            builder._apply_material_to_workspace_dialog()
    assert captured == [((15, 25, 200, 127), (200, 15, 25, 127))]
    with decode_project_image(load_project(paths[0])) as source_result:
        assert source_result.getpixel((0, 0)) == (200, 15, 25, 127)
    with decode_project_image(load_project(paths[1])) as target_result:
        assert target_result.getpixel((0, 0))[3] == 127
    builder.undo()
    with decode_project_image(load_project(paths[1])) as target_result:
        assert target_result.getpixel((0, 0)) == (30, 50, 70, 127)


def test_workspace_correspondence_selection_roundtrips_and_applies(
        atlas_builder, tmp_path):
    builder = atlas_builder
    paths = []
    for name, color in (("source", (190, 30, 40, 255)),
                        ("target", (20, 40, 60, 127))):
        path = tmp_path / f"{name}.atlas.json"
        image = Image.new("RGBA", (4, 4), color)
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 0, "y": 0, "width": 4, "height": 4,
              "locked": False, "group": ""}], {}, image,
        )
        image.close()
        paths.append(path)
    workspace_path = tmp_path / "workspace.atlas-workspace.json"
    entries = builder._create_atlas_workspace(paths, workspace_path)["atlases"]
    builder._open_workspace_member(str(workspace_path), entries[0]["id"])
    builder._material_shading.setChecked(False)
    template = tmp_path / "outfit.atlas-correspondence.json"

    def save_then_load(dialog):
        if dialog.windowTitle().startswith("Synchronized Workspace Material Preview"):
            return QDialog.DialogCode.Accepted
        items = next(
            control for control in dialog.findChildren(QListWidget)
            if control.accessibleName() == "Workspace material target regions"
        )
        target = next(
            items.item(i) for i in range(items.count())
            if items.item(i).data(Qt.ItemDataRole.UserRole) == (
                entries[1]["id"], entries[1]["region_ids"][0]
            )
        )
        mirror = next(
            control for control in dialog.findChildren(QCheckBox)
            if control.accessibleName() == "Mirror workspace texture source"
        )
        target.setCheckState(Qt.CheckState.Checked)
        mirror.setChecked(True)
        buttons = {button.accessibleName(): button
                   for button in dialog.findChildren(QPushButton)}
        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(template), "")):
            buttons["Save workspace correspondence"].click()
        target.setCheckState(Qt.CheckState.Unchecked)
        mirror.setChecked(False)
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(template), "")):
            buttons["Load workspace correspondence"].click()
        assert target.checkState() == Qt.CheckState.Checked
        assert mirror.isChecked()
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=save_then_load):
        with patch.object(builder, "_show_error") as show_error:
            builder._apply_material_to_workspace_dialog()
    show_error.assert_not_called()
    with decode_project_image(load_project(paths[1])) as result:
        assert result.getpixel((1, 1))[:3] != (20, 40, 60)
        assert result.getpixel((1, 1))[3] == 127
    builder.undo()
    with decode_project_image(load_project(paths[1])) as result:
        assert result.getpixel((1, 1)) == (20, 40, 60, 127)


def test_workspace_perspective_transfer_edits_landmarks_per_target(
        atlas_builder, tmp_path):
    builder = atlas_builder
    project_path = tmp_path / "landmarks.atlas.json"
    original = Image.new("RGBA", (12, 7), (35, 55, 75, 151))
    regions = [
        {"name": "first", "x": 1, "y": 1, "width": 4, "height": 4,
         "locked": False, "group": ""},
        {"name": "second", "x": 7, "y": 1, "width": 4, "height": 4,
         "locked": False, "group": ""},
    ]
    save_project(
        project_path, "/assets/landmarks.png", original.size, regions, {}, original,
    )
    original.close()
    workspace_path = tmp_path / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace([project_path], workspace_path)
    atlas = manifest["atlases"][0]
    builder._open_workspace_member(str(workspace_path), atlas["id"])
    references = [
        (atlas["id"], region_id) for region_id in atlas["region_ids"]
    ]
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("perspective")
    )
    material = Image.new("RGBA", (8, 8))
    for y in range(material.height):
        for x in range(material.width):
            material.putpixel((x, y), (x * 25, y * 25, (x + y) * 12, 255))
    builder._material = material

    mirrored_targets = {references[1][1]}

    def edit_landmarks(dialog):
        combo = next(
            widget for widget in dialog.findChildren(QComboBox)
            if widget.accessibleName() == "Perspective landmark target region"
        )
        controls = {
            widget.accessibleName(): widget
            for widget in dialog.findChildren(QDoubleSpinBox)
        }
        controls["Top left landmark x"].setValue(0.1)
        save_button = next(
            widget for widget in dialog.findChildren(QPushButton)
            if widget.accessibleName() == "Save perspective target mapping"
        )
        load_button = next(
            widget for widget in dialog.findChildren(QPushButton)
            if widget.accessibleName() == "Load perspective target mapping"
        )
        template = tmp_path / "corners.atlas-mapping.json"
        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(template), "")):
            save_button.click()
        combo.setCurrentIndex(1)
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(template), "")):
            load_button.click()
        assert controls["Top left landmark x"].value() == pytest.approx(0.1)
        controls["Top left landmark x"].setValue(0.35)
        layout_template = tmp_path / "outfit.atlas-layout.json"
        save_layout = next(
            widget for widget in dialog.findChildren(QPushButton)
            if widget.accessibleName() == "Save full workspace material layout"
        )
        load_layout = next(
            widget for widget in dialog.findChildren(QPushButton)
            if widget.accessibleName() == "Load full workspace material layout"
        )
        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(layout_template), "")):
            save_layout.click()
        controls["Top left landmark x"].setValue(0.6)
        builder._material_opacity.setValue(30)
        mirrored_targets.clear()
        with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
                   return_value=(str(layout_template), "")):
            load_layout.click()
        assert controls["Top left landmark x"].value() == pytest.approx(0.35)
        assert builder._material_opacity.value() == 100
        assert mirrored_targets == {references[1][1]}
        return QDialog.DialogCode.Accepted

    with patch.object(QDialog, "exec", new=edit_landmarks):
        landmarks = builder._edit_workspace_perspective_landmarks(
            references, source_ref=references[0],
            mirrored_targets=mirrored_targets,
        )
    assert landmarks[references[0]][0][0] == pytest.approx(0.1)
    assert landmarks[references[1]][0][0] == pytest.approx(0.35)
    assert builder._apply_workspace_material(
        references, perspective_landmarks=landmarks,
    )
    saved = load_project(project_path)
    with decode_project_image(saved) as result:
        first = result.crop((1, 1, 5, 5))
        second = result.crop((7, 1, 11, 5))
        try:
            assert np.asarray(first).shape == np.asarray(second).shape
            assert not np.array_equal(np.asarray(first), np.asarray(second))
            assert result.getpixel((2, 2))[3] == 151
            assert result.getpixel((0, 0)) == (35, 55, 75, 151)
        finally:
            first.close()
            second.close()
    builder._material.close()
    builder._material = None


def test_workspace_material_transaction_rolls_back_all_files_on_history_failure(
        atlas_builder, tmp_path):
    builder = atlas_builder
    projects_dir = tmp_path / "workspace"
    projects_dir.mkdir()
    projects = []
    for name in ("body", "trim"):
        path = projects_dir / f"{name}.atlas.json"
        image = Image.new("RGBA", (6, 6), (30, 60, 90, 255))
        save_project(
            path, f"/assets/{name}.png", image.size,
            [{"name": name, "x": 1, "y": 1, "width": 3, "height": 3,
              "locked": False, "group": ""}], {}, image,
        )
        image.close()
        projects.append(path)
    workspace_path = projects_dir / "project.atlas-workspace.json"
    manifest = builder._create_atlas_workspace(projects, workspace_path)
    entries = manifest["atlases"]
    targets = [
        (entry["id"], entry["region_ids"][0]) for entry in entries
    ]
    builder._open_workspace_member(str(workspace_path), entries[0]["id"])
    builder._material = Image.new("RGBA", (2, 2), (200, 20, 30, 255))
    assert builder._save_workspace_member()
    before_projects = [path.read_bytes() for path in projects]
    before_manifest = workspace_path.read_bytes()
    real_persist = builder._persist_workspace_history
    calls = []

    def fail_second_persist(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("history write failed")
        return real_persist(*args, **kwargs)

    with patch.object(
            builder, "_persist_workspace_history",
            side_effect=fail_second_persist):
        with patch.object(builder, "_show_error") as show_error:
            assert not builder._apply_workspace_material(targets)
    show_error.assert_called_once()

    assert [path.read_bytes() for path in projects] == before_projects
    assert workspace_path.read_bytes() == before_manifest
    builder._material.close()
    builder._material = None


def test_connected_color_selection_does_not_cross_locked_regions(
        atlas_builder, tmp_path, monkeypatch):
    builder = atlas_builder
    monkeypatch.setattr(
        builder, "_show_error", lambda title, error: pytest.fail(f"{title}: {error}")
    )
    data = np.full((4, 7, 4), (70, 90, 110, 173), dtype=np.uint8)
    load_pixels(builder, data, tmp_path / "atlas.png")
    builder._regions = [
        {"name": "guard", "x": 3, "y": 0, "width": 1, "height": 4,
         "locked": True, "group": ""},
    ]
    builder._selected = 0
    builder._reset_history()

    def select(dialog):
        assert not dialog.texture_mode.isChecked()
        assert dialog.color_tolerance.value() == 0
        dialog._select_seed(1, 1)
        assert dialog.selected_region()["width"] == 3
        dialog.manual_brush.setValue(1)
        dialog._paint_correction(3, 1)
        corrected = dialog.selected_region()
        assert corrected["width"] > 3
        for row, left, right in corrected["mask_runs"]:
            absolute_y = corrected["y"] + row
            assert not (
                absolute_y == 1
                and corrected["x"] + left <= 3 < corrected["x"] + right
            )
        dialog._select_seed(1, 1)
        dialog._select_seed(3, 1)
        assert dialog.selected_region() is None
        dialog._select_seed(1, 1)
        return QDialog.DialogCode.Accepted

    with patch.object(SeedColorRegionDialog, "exec", new=select):
        builder._select_seed_color_region()
    assert len(builder._regions) == 2
    assert builder._regions[1]["width"] == 3
    np.testing.assert_array_equal(np.asarray(builder._working_image), data)
    builder.undo()
    assert len(builder._regions) == 1


def test_material_segmentation_accepts_ranked_mask_around_locked_region(
        atlas_builder, tmp_path, monkeypatch):
    builder = atlas_builder
    monkeypatch.setattr(
        builder, "_show_error", lambda title, error: pytest.fail(f"{title}: {error}")
    )
    pixels = np.full((6, 10, 4), (22, 24, 26, 190), dtype=np.uint8)
    pixels[1:5, 1:9] = (100, 80, 60, 210)
    load_pixels(builder, pixels, tmp_path / "material-atlas.png")
    builder._regions = [{
        "name": "Locked seam", "x": 4, "y": 1, "width": 2, "height": 4,
        "locked": True, "group": "",
    }]
    builder._selected = 0
    builder._reset_history()

    def accept_candidate(dialog):
        assert dialog.texture_mode.isChecked()
        assert dialog.color_tolerance.value() == 24
        dialog.alpha_tolerance.setValue(0)
        dialog._select_seed(1, 1)
        exploratory = next(
            index for index, option in enumerate(dialog._candidate_options)
            if option["label"] == "Exploratory"
        )
        dialog.candidates.setCurrentRow(exploratory)
        assert dialog.selected_region()["width"] == 3
        assert dialog.selected_confidence() is not None
        dialog.accept()
        return QDialog.DialogCode.Accepted

    with patch.object(SeedColorRegionDialog, "exec", new=accept_candidate):
        builder._select_seed_color_region(material_candidate=True)

    assert len(builder._regions) == 2
    candidate = builder._regions[1]
    assert candidate["group"] == "Material"
    assert candidate["name"] == "Material candidate 1"
    assert candidate["x"] == 1 and candidate["width"] == 3
    assert np.array_equal(np.asarray(builder._working_image), pixels)
    builder.undo()
    assert len(builder._regions) == 1


def test_seed_selection_manual_correction_is_bounded_and_non_destructive(app):
    source = Image.new("RGBA", (7, 5), (80, 90, 100, 177))
    for y in range(5):
        for x in range(3, 7):
            source.putpixel((x, y), (190, 40, 50, 177))
    source.putpixel((4, 2), (190, 40, 50, 0))
    original = source.tobytes()
    dialog = SeedColorRegionDialog()
    try:
        dialog.manual_brush.setValue(1)
        dialog.set_image(source)
        dialog._select_seed(1, 2)
        dialog._start_correction(5, 2)
        dialog._paint_correction(6, 2)
        dialog._finish_correction()
        dialog._paint_correction(4, 2)
        dialog._finish_correction()
        dialog.manual_mode.setCurrentIndex(1)
        dialog._paint_correction(1, 2)
        region = dialog.selected_region()

        assert region is not None
        membership = set()
        for row, left, right in region["mask_runs"]:
            for x in range(left, right):
                membership.add((region["x"] + x, region["y"] + row))
        assert (5, 2) in membership
        assert (6, 2) in membership
        assert (4, 2) not in membership
        assert (1, 2) not in membership
        assert source.tobytes() == original
        assert dialog._image.getpixel((4, 2))[3] == 0
    finally:
        dialog.close()
        source.close()


def test_seed_manual_correction_reports_run_limit_without_losing_valid_preview(app):
    source = Image.new("RGBA", (16_387, 1), (70, 80, 90, 255))
    dialog = SeedColorRegionDialog()
    try:
        dialog.set_image(source)
        dialog._select_seed(0, 0)
        valid_region = dialog.selected_region()
        for x in range(1, source.width, 2):
            dialog._manual_erase.putpixel((x, 0), 255)
        dialog._update_selection()

        assert dialog.selected_region() == valid_region
        assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        assert "complexity limit" in dialog.status.text()
        dialog._select_seed(0, 0)
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    finally:
        dialog.close()
        source.close()


def test_builder_splits_touching_regions_through_seed_dialog_undoably(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((4, 8, 4), dtype=np.uint8)
    pixels[:, :4] = (40, 180, 70, 173)
    pixels[:, 4:] = (160, 90, 35, 91)
    load_pixels(builder, pixels, tmp_path / "touching.png")
    add_polygon(builder, "props", 0, 0, 8, 4,
                [[0, 0], [7, 0], [7, 3], [0, 3]])
    builder._selected = 0

    def accept_with_seed(dialog):
        dialog.color_tolerance.setValue(0)
        dialog._select_seed(1, 1)
        dialog.accept()
        return dialog.result()

    with patch.object(SeedColorRegionDialog, "exec", new=accept_with_seed):
        builder._split_region_by_seed()
    assert len(builder._regions) == 2
    assert builder._regions[0]["name"] == "props"
    assert builder._regions[1]["name"] == "props part"
    assert builder._regions[1]["mask_runs"]
    assert builder._status.text().startswith("Split props into disjoint")
    builder.undo()
    assert len(builder._regions) == 1
    builder.redo()
    assert len(builder._regions) == 2


def test_batch_replacement_rejects_ambiguous_region_names(atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((8, 8, 4), (30, 60, 90, 127), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "A-B", 0, 0, 4, 4,
                [[0, 0], [3, 0], [3, 3], [0, 3]])
    add_polygon(builder, "AB", 4, 4, 4, 4,
                [[0, 0], [3, 0], [3, 3], [0, 3]])
    path = tmp_path / "ab.png"
    with Image.new("RGBA", (8, 8), (200, 80, 40, 100)) as replacement:
        replacement.save(path)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileNames",
               return_value=([str(path)], "")), \
            patch.object(builder, "_set_status") as status:
        builder._replace_batch()
    assert "Ambiguous" in status.call_args.args[0]
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)


def test_soft_alpha_foliage_material_undo_project_and_reconstruction(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((20, 24, 4), dtype=np.uint8)
    pixels[:] = (14, 20, 29, 255)
    pixels[3:14, 3:15] = (65, 105, 38, 0)
    points = [[0, 5], [2, 2], [6, 0], [10, 2], [11, 5],
              [9, 8], [6, 10], [3, 9], [1, 7]]
    foliage_mask = Image.new("L", (12, 11), 0)
    ImageDraw.Draw(foliage_mask).polygon(points, fill=255)
    inside = np.asarray(foliage_mask) > 0
    foliage = pixels[3:14, 3:15]
    foliage[inside] = (65, 105, 38, 210)
    foliage[2, 2] = (65, 105, 38, 42)
    foliage[4, 3] = (65, 105, 38, 118)
    foliage[5, 6] = (65, 105, 38, 0)
    before = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "foliage.png")
    add_polygon(builder, "Soft foliage", 3, 3, 12, 11, points)
    builder._material = Image.new("RGB", (2, 2), (188, 132, 42))
    builder._material_shading.setChecked(False)

    builder._apply_material()
    _wait_for_material(builder)
    applied = np.asarray(builder._working_image).copy()
    assert np.array_equal(applied[:, :, 3], before[:, :, 3])
    assert tuple(applied[5, 5]) == (188, 132, 42, 42)
    assert tuple(applied[8, 9]) == tuple(before[8, 9])
    assert tuple(applied[3, 3]) == tuple(before[3, 3])
    assert np.array_equal(applied[~np.pad(
        inside, ((3, 6), (3, 9)), constant_values=False
    )], before[~np.pad(inside, ((3, 6), (3, 9)), constant_values=False)])

    builder.undo()
    assert np.array_equal(np.asarray(builder._working_image), before)
    builder.redo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), applied)

    project = tmp_path / "foliage.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog_impl(template=False)
        _wait_for_project_save(builder)
    saved = load_project(project)
    assert saved["regions"] == builder._regions
    assert saved["settings"]["material_shading"] is False

    builder._working_image.paste((1, 2, 3, 255), (0, 0, 1, 1))
    builder._load_project(str(project))
    np.testing.assert_array_equal(np.asarray(builder._working_image), applied)
    assert builder._regions[0]["name"] == "Soft foliage"

    reconstructed_path = tmp_path / "foliage-reconstructed.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(reconstructed_path), "PNG Image (*.png)")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(reconstructed_path) as reconstructed:
        np.testing.assert_array_equal(np.asarray(reconstructed), applied)
    foliage_mask.close()
    builder._material.close()


def test_curved_creature_material_changes_sampling_without_changing_shape(atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((22, 30, 4), dtype=np.uint8)
    pixels[:] = (11, 18, 27, 255)
    points = [[0, 5], [3, 2], [8, 1], [12, 3], [16, 2], [17, 5],
              [14, 7], [17, 9], [13, 11], [8, 10], [4, 12], [1, 9]]
    load_pixels(builder, pixels, tmp_path / "creature.png")
    add_polygon(builder, "Curved creature body", 4, 4, 18, 13, points)

    tile = np.zeros((6, 6, 3), dtype=np.uint8)
    tile[:, :3] = (220, 75, 35)
    tile[:, 3:] = (35, 155, 210)
    tile[::2, :, :] = np.minimum(tile[::2, :, :] + 20, 255)
    builder._material = Image.fromarray(tile, "RGB")
    builder._material_shading.setChecked(False)
    builder._material_bend_x.setValue(0)
    builder._material_bend_y.setValue(0)
    straight = builder._render_material()
    builder._material_bend_x.setValue(45)
    builder._material_bend_y.setValue(-35)
    builder._apply_material()
    _wait_for_material(builder)
    curved = np.asarray(builder._working_image).copy()
    straight_pixels = np.asarray(straight)
    assert builder._status.text().startswith("Material applied"), builder._status.text()
    assert not np.array_equal(curved[4:17, 4:22, :3], straight_pixels[4:17, 4:22, :3])
    assert np.array_equal(curved[:, :, 3], pixels[:, :, 3])
    outside = np.ones(pixels.shape[:2], dtype=bool)
    outside[4:17, 4:22] = False
    np.testing.assert_array_equal(curved[outside], pixels[outside])
    straight.close()
    builder._material.close()


def test_smart_apply_guides_region_material_preview_apply_and_undo(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((22, 30, 4), dtype=np.uint8)
    pixels[:] = (90, 90, 90, 130)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    points = [[0, 5], [3, 2], [8, 1], [12, 3], [16, 2], [17, 5],
              [14, 7], [17, 9], [13, 11], [8, 10], [4, 12], [1, 9]]
    builder._regions = [
        {
            "name": "Protected",
            "group": "",
            "locked": True,
            "x": 1,
            "y": 1,
            "width": 3,
            "height": 3,
        },
        {
            "name": "Curved body",
            "group": "",
            "locked": False,
            "x": 4,
            "y": 4,
            "width": 18,
            "height": 13,
            "points": points,
            "fold_guides": [{
                "start": [0.1, 0.5], "end": [0.9, 0.5], "strength": 65,
            }],
        },
    ]
    builder._selected = 0
    builder._refresh_region_list()
    builder._reset_history()
    material_path = tmp_path / "material.png"
    Image.new("RGB", (6, 6), (210, 80, 35)).save(material_path)
    original = np.asarray(builder._working_image).copy()

    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        return_value=("2: Curved body", True),
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(material_path), "Images"),
    ):
        builder._smart_apply_material()
        _wait_for_material(builder)

    assert builder._selected == 1
    assert builder._material_mapping.currentData() == "silhouette_mesh"
    assert builder._material_mesh_custom.isChecked()
    assert not builder._material_repeat.isChecked()
    assert builder._material_shading.isChecked()
    assert builder._preview_kind == "material", builder._status.text()
    assert "Smart Apply preview ready" in builder._status.text()
    assert "Applied 1 saved fold guide" in builder._status.text()
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)
    assert np.array_equal(
        np.asarray(builder._preview_image)[:, :, 3], original[:, :, 3]
    )

    builder._apply_material()
    _wait_for_material(builder)
    applied = np.asarray(builder._working_image).copy()
    assert not np.array_equal(applied[:, :, :3], original[:, :, :3])
    np.testing.assert_array_equal(applied[:, :, 3], original[:, :, 3])
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), original)


def test_smart_apply_reuses_loaded_fabric_asset_without_reopening_source(
        atlas_builder, tmp_path):
    builder = atlas_builder
    load_pixels(
        builder, np.full((14, 18, 4), (70, 80, 90, 160), dtype=np.uint8),
        tmp_path / "creature.png",
    )
    builder._add_region_from_selection(2, 2, 12, 9)
    fabric = Image.new("RGBA", (4, 4), (170, 95, 45, 255))
    builder._material = fabric
    answers = [("1: Region 1", True),
               ("Use loaded material or fabric asset", True)]
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        side_effect=answers,
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
    ) as choose_file:
        builder._smart_apply_material()
        _wait_for_material(builder)
    choose_file.assert_not_called()
    assert builder._material is fabric
    assert builder._preview_kind == "material"
    assert "Smart Apply preview ready" in builder._status.text()


def test_smart_apply_button_uses_straight_fit_and_preserves_cancelled_setup(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((16, 20, 4), (90, 90, 90, 180), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    builder._add_region_from_selection(2, 3, 12, 6)
    builder._inspector.setCurrentIndex(1)
    builder._material_bend_x.setValue(60)
    builder._material_bend_y.setValue(-50)
    builder.show()
    builder._btn_smart_apply.ensurePolished()

    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        return_value=("1: Region 1", True),
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=("", ""),
    ):
        QTest.mouseClick(builder._btn_smart_apply, Qt.MouseButton.LeftButton)
    assert builder._material is None
    assert builder._material_bend_x.value() == 60
    assert builder._material_bend_y.value() == -50
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)

    material_path = tmp_path / "material.png"
    with Image.new("RGB", (4, 4), (200, 80, 40)) as material:
        material.save(material_path)
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        return_value=("1: Region 1", True),
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(material_path), "Images"),
    ):
        QTest.mouseClick(builder._btn_smart_apply, Qt.MouseButton.LeftButton)
        _wait_for_material(builder)
    assert builder._material_mapping.currentData() == "planar"
    assert builder._material_bend_x.value() == builder._material_bend_y.value() == 0
    assert builder._preview_kind == "material"
    assert builder._material_shading.isChecked()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)
    QTest.mouseClick(builder._btn_apply_material, Qt.MouseButton.LeftButton)
    _wait_for_material(builder)
    assert not np.array_equal(np.asarray(builder._working_image), pixels)
    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)


def test_smart_apply_reports_failed_flow_and_preview(atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.full((22, 30, 4), (90, 90, 90, 180), dtype=np.uint8)
    load_pixels(builder, pixels, tmp_path / "atlas.png")
    add_polygon(builder, "Region 1", 4, 4, 18, 13, [
        [0, 5], [3, 2], [8, 1], [12, 3], [16, 2], [17, 5],
        [14, 7], [17, 9], [13, 11], [8, 10], [4, 12], [1, 9],
    ])
    material_path = tmp_path / "material.png"
    with Image.new("RGB", (4, 4), (200, 80, 40)) as material:
        material.save(material_path)
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        return_value=("1: Region 1", True),
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(material_path), "Images"),
    ), patch(
        "src.ui.texture_atlas_builder.suggest_curved_material_flow",
        return_value=[(5, 2, 1, 0)],
    ), patch.object(
        builder, "_validate_interior_handles", side_effect=ValueError("invalid mesh"),
    ):
        builder._smart_apply_material()
        _wait_for_material(builder)
    assert builder._preview_kind == "material", builder._status.text()
    assert "invalid mesh" in builder._status.text().lower()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)

    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getItem",
        return_value=("1: Region 1", True),
    ), patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(material_path), "Images"),
    ), patch(
        "src.ui.texture_atlas_builder._render_material_snapshot",
        side_effect=ValueError("preview failure"),
    ):
        builder._smart_apply_material()
        _wait_for_material(builder)
    assert "Material preview unavailable: preview failure" in builder._status.text()
    np.testing.assert_array_equal(np.asarray(builder._working_image), pixels)


def test_irregular_building_wood_material_stays_inside_selected_silhouette(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((20, 28, 4), dtype=np.uint8)
    pixels[:] = (55, 60, 67, 255)
    pixels[3:13, 3:17, :3] = (92, 63, 38)
    pixels[4:11, 20:26, :3] = (65, 82, 105)
    before = pixels.copy()
    load_pixels(builder, pixels, tmp_path / "building.png")
    wood_points = [[0, 0], [13, 0], [13, 4], [8, 4],
                   [8, 9], [3, 9], [3, 6], [0, 6]]
    add_polygon(builder, "Irregular timber", 3, 3, 14, 10, wood_points)
    add_polygon(builder, "Stone detail", 20, 4, 6, 7,
                [[0, 0], [5, 0], [5, 6], [0, 6]])
    builder._select_region(0)

    wood = np.empty((4, 5, 3), dtype=np.uint8)
    for y in range(4):
        wood[y, :, :] = (126 + y * 18, 72 + y * 9, 34 + y * 4)
    wood[:, 1, :] = (205, 145, 75)
    wood[:, 4, :] = (83, 47, 24)
    builder._material = Image.fromarray(wood, "RGB")
    builder._material_shading.setChecked(False)
    builder._material_rotation.setValue(13)
    builder._material_offset_x.setValue(1)
    builder._material_offset_y.setValue(-2)
    builder._material_mirror_x.setChecked(True)
    builder._apply_material()
    _wait_for_material(builder)

    result = np.asarray(builder._working_image)
    assert np.array_equal(result[:, :, 3], before[:, :, 3])
    assert np.any(result[3:13, 3:17, :3] != before[3:13, 3:17, :3])
    assert np.array_equal(result[4:11, 20:26], before[4:11, 20:26])
    shape = Image.new("L", (14, 10), 0)
    ImageDraw.Draw(shape).polygon(wood_points, fill=255)
    outside_shape = np.asarray(shape) == 0
    np.testing.assert_array_equal(
        result[3:13, 3:17][outside_shape],
        before[3:13, 3:17][outside_shape],
    )
    builder._material.close()
    shape.close()


def test_queued_protected_seams_blend_together_with_undo_and_project_round_trip(
        atlas_builder, tmp_path):
    builder = atlas_builder
    pixels = np.empty((16, 22, 4), dtype=np.uint8)
    pixels[:] = (8, 12, 18, 255)
    rectangles = [
        (1, 1, (20, 40, 60)),
        (8, 1, (220, 170, 120)),
        (1, 8, (10, 200, 40)),
        (8, 8, (180, 50, 180)),
        (15, 1, (220, 200, 20)),
        (15, 8, (20, 170, 210)),
    ]
    regions = []
    for index, (x, y, color) in enumerate(rectangles):
        pixels[y:y + 4, x:x + 4] = (*color, 180)
        regions.append({
            "name": f"seam {index}",
            "group": "",
            "locked": False,
            "x": x,
            "y": y,
            "width": 4,
            "height": 4,
        })
    load_pixels(builder, pixels, tmp_path / "seams.png")
    builder._regions = regions
    builder._selected = 0
    builder._refresh_region_list()
    builder._refresh_linked_region_choices()
    builder._refresh_canvas()
    builder._reset_history()
    builder._seam_width.setValue(2)
    builder._seam_strength.setValue(100)

    def queue(first, first_edge, second, second_edge):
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

    queue(0, "right", 1, "left")
    queue(2, "right", 3, "left")
    queue(4, "bottom", 5, "top")
    assert builder._seam_link_list.count() == 3
    builder._regions[2]["locked"] = True
    builder._regions[5]["locked"] = True
    builder._refresh_region_list()
    before = np.asarray(builder._working_image).copy()

    project = tmp_path / "seams.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog_impl(template=False)
        _wait_for_project_save(builder)
    builder._clear_queued_seam_links()
    builder._load_project(str(project))
    assert builder._seam_links == [
        (0, "right", 1, "left", False),
        (2, "right", 3, "left", False),
        (4, "bottom", 5, "top", False),
    ]
    assert builder._regions[2]["locked"] and builder._regions[5]["locked"]
    before = np.asarray(builder._working_image).copy()

    builder._blend_queued_seam_links()
    blended = np.asarray(builder._working_image).copy()
    for x, y, _color in (rectangles[2], rectangles[5]):
        np.testing.assert_array_equal(blended[y:y + 4, x:x + 4], before[y:y + 4, x:x + 4])
    assert np.any(blended[1:5, 1:5, :3] != before[1:5, 1:5, :3]) or np.any(
        blended[1:5, 8:12, :3] != before[1:5, 8:12, :3]
    )
    assert np.any(blended[8:12, 8:12, :3] != before[8:12, 8:12, :3])
    assert np.any(blended[1:5, 15:19, :3] != before[1:5, 15:19, :3])
    np.testing.assert_array_equal(blended[:, :, 3], before[:, :, 3])

    builder.undo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), before)
    builder.redo()
    np.testing.assert_array_equal(np.asarray(builder._working_image), blended)

    reconstructed_path = tmp_path / "seams-reconstructed.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(reconstructed_path), "PNG Image (*.png)")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(reconstructed_path) as reconstructed:
        np.testing.assert_array_equal(np.asarray(reconstructed), blended)
