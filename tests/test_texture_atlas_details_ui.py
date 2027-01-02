import base64
import copy
import io
import json
from unittest.mock import patch

import numpy as np
import pytest
from tests.test_texture_atlas_ui import _wait_for_project_save
from PIL import Image, ImageChops, ImageFilter
from PyQt6 import sip
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QMessageBox, QPushButton, QSpinBox,
)

from src.core.settings_manager import SettingsManager
from src.core.texture_atlas_anatomy import default_body_layout
from src.core.texture_atlas_asset_library import empty_asset_library, load_asset_export
from src.ui.atlas_details import (
    _decode, _decode_mask, import_layer, map_atlas_points_to_detail,
    region_signature, render_details, reframe_layer_to_region,
)
from src.ui.texture_atlas_builder import TextureAtlasBuilder


def _wait_for_export(builder):
    for _ in range(500):
        if builder._export_worker is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for atlas export")


@pytest.fixture
def builder(tmp_path):
    app = QApplication.instance() or QApplication([])
    with patch("src.core.settings_manager._settings_ini_path", return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = TextureAtlasBuilder(settings)
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    yield widget
    widget.close()
    _wait_for_project_save(widget)
    sip.delete(widget)
    settings.sync()
    sip.delete(settings._qs)
    app.processEvents()


def click(builder, text):
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    buttons = builder._inspector.widget(builder._details_tab_index).findChildren(
        QPushButton
    )
    next(button for button in buttons if button.text() == text).click()


def import_image(builder, path):
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName", return_value=(str(path), "")):
        click(builder, "Import…")


def pixels(builder):
    with render_details(builder._working_image, builder._regions, builder._detail_layers) as image:
        return np.array(image)


@pytest.mark.parametrize("feather", [0, 1, 7, 24])
def test_tiled_detail_blending_matches_full_image_feather(tmp_path, feather):
    rng = np.random.default_rng(42)
    size = (1037, 70)
    source = rng.integers(0, 256, (size[1], size[0], 4), dtype=np.uint8)
    mask_pixels = rng.integers(0, 256, (size[1], size[0]), dtype=np.uint8)
    path = tmp_path / "source.png"
    Image.fromarray(source, "RGBA").save(path)
    layer = import_layer(path)
    from src.ui.atlas_details import _encode_png
    with Image.fromarray(mask_pixels, "L") as mask:
        layer["mask_png"] = _encode_png(mask)
    layer.update(opacity=73, feather=feather, blend_mode="screen")
    with Image.new("RGBA", size, (50, 80, 110, 177)) as base, \
            Image.fromarray(source, "RGBA") as detail, \
            Image.fromarray(mask_pixels, "L") as mask:
        with detail.getchannel("A") as alpha, \
                alpha.point(lambda a: a * 73 // 100) as opacity, \
                ImageChops.multiply(opacity, mask) as strength:
            expected_strength = strength.copy()
        try:
            if feather:
                pad = feather * 3
                with Image.new("L", (size[0] + pad * 2, size[1] + pad * 2)) as padded:
                    padded.paste(expected_strength, (pad, pad))
                    with padded.filter(ImageFilter.GaussianBlur(feather)) as blurred:
                        expected_strength.close()
                        expected_strength = blurred.crop(
                            (pad, pad, pad + size[0], pad + size[1]))
                fade_width = min(feather * 3, max(1, min(size) // 3))
                x = np.arange(size[0], dtype=np.float32)
                y = np.arange(size[1], dtype=np.float32)
                weights = np.minimum(
                    np.clip(np.minimum(x, size[0] - 1 - x) / fade_width, 0, 1)[None, :],
                    np.clip(np.minimum(y, size[1] - 1 - y) / fade_width, 0, 1)[:, None],
                )
                weights = weights * weights * (3 - 2 * weights)
                with Image.fromarray(np.rint(weights * 255).astype(np.uint8), "L") as edge:
                    faded = ImageChops.multiply(expected_strength, edge)
                expected_strength.close()
                expected_strength = faded
            with base.convert("RGB") as old, detail.convert("RGB") as new, \
                    ImageChops.screen(old, new) as blended, \
                    Image.composite(blended, old, expected_strength) as expected, \
                    render_details(base, [], [layer]) as actual:
                with actual.convert("RGB") as actual_rgb:
                    np.testing.assert_array_equal(np.asarray(actual_rgb), np.asarray(expected))
                with actual.getchannel("A") as alpha:
                    assert alpha.getextrema() == (177, 177)
        finally:
            expected_strength.close()


def test_surrounding_profile_samples_large_ring_without_shape_mismatch(tmp_path):
    from src.ui.atlas_details import sample_surrounding_profile
    path = tmp_path / "large-detail.png"
    with Image.new("RGBA", (800, 800), (200, 30, 40, 255)) as detail:
        detail.save(path)
    layer = import_layer(path)
    layer.update(x=100, y=100)
    with Image.new("RGBA", (1000, 1000), (80, 100, 120, 255)) as base:
        profile = sample_surrounding_profile(base, [], layer)
    assert profile["color"] == [80, 100, 120]
    np.testing.assert_allclose(profile["gradient_rgb"], 0, atol=0.001)


def test_details_tiled_on_near_limit_atlas_preserves_protection(tmp_path):
    path = tmp_path / "detail.png"
    with Image.new("RGBA", (700, 10), (200, 40, 20, 255)) as detail:
        detail.save(path)
    layer = import_layer(path)
    layer.update(x=100, y=100, feather=4)
    regions = [
        {"x": 100, "y": 100, "width": 700, "height": 10, "locked": False},
        {"x": 600, "y": 100, "width": 10, "height": 10, "locked": True},
    ]
    with Image.new("RGBA", (3990, 3990), (20, 30, 40, 123)) as base, \
            render_details(base, regions, [layer]) as result:
        assert result.getpixel((550, 105)) != base.getpixel((550, 105))
        assert result.getpixel((605, 105)) == base.getpixel((605, 105))
        assert result.getpixel((800, 105)) == base.getpixel((800, 105))
        assert result.getpixel((550, 105))[3] == 123


def test_detail_page_selection_actions_and_advanced_disclosure(builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "atlas.png"), Image.new("RGBA", (8, 8), (100, 100, 100, 255)))
    for name in ("first.png", "second.png"):
        path = tmp_path / name
        Image.new("RGBA", (2, 2), (200, 30, 40, 255)).save(path)
        builder._detail_layers.append(import_layer(path))
    builder._refresh_details(0)
    builder._reset_history()
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    page = builder._inspector.currentWidget()
    assert page.isAncestorOf(builder._detail_list)
    assert page.isAncestorOf(builder._contextual_detail_name)
    assert page.isAncestorOf(builder._detail_action_buttons[3])
    assert not builder._detail_action_buttons[3].isEnabled()
    assert builder._detail_action_buttons[4].isEnabled()
    builder._detail_list.setCurrentRow(1)
    assert builder._detail_action_buttons[3].isEnabled()
    assert not builder._detail_action_buttons[4].isEnabled()
    builder._detail_action_buttons[3].click()
    assert builder._detail_layers[0]["name"] == "second.png"
    builder.undo()
    assert builder._detail_layers[0]["name"] == "first.png"

    advanced = builder._detail_controls["match_strength"].parentWidget()
    assert not advanced.isVisibleTo(page)
    builder._detail_advanced_toggle.click()
    assert advanced.isVisibleTo(page)
    builder._detail_advanced_toggle.click()
    assert not advanced.isVisibleTo(page)


def test_reframe_detail_pixels_to_linked_shape_preserves_mask_and_alpha():
    source_pixels = np.zeros((4, 4, 4), dtype=np.uint8)
    source_pixels[:, :] = (210, 30, 20, 220)
    source_layer_path = Image.fromarray(source_pixels, "RGBA")
    with io.BytesIO() as buffer:
        source_layer_path.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    source_layer_path.close()
    layer = {
        "name": "fabric", "png": encoded, "mask_png": "",
        "blend_mode": "normal", "visible": True, "opacity": 100,
        "x": 1, "y": 2, "scale": 100, "rotation": 0,
        "match_strength": 0, "match_color": None, "feather": 0,
        "match_contrast": 0, "match_lighting": 0, "match_grain": 0,
        "match_profile": None, "conform": None, "brightness": 0, "warmth": 0,
    }
    source_region = {"x": 0, "y": 0, "width": 6, "height": 6}
    target_region = {
        "x": 8, "y": 5, "width": 4, "height": 4,
        "mask_runs": [[0, 0, 2], [1, 0, 2], [2, 0, 2], [3, 0, 2]],
    }

    transferred = reframe_layer_to_region(
        layer, source_region, target_region,
    )
    with _decode(transferred) as image, _decode_mask(
            transferred, (4, 4)) as mask:
        assert image.size == (4, 4)
        assert image.getpixel((1, 2)) == (210, 30, 20, 220)
        assert image.getpixel((3, 1))[3] == 0
        assert mask.getpixel((1, 2)) == 255
        assert mask.getpixel((3, 1)) == 0
    assert transferred["x"] == 8
    assert transferred["y"] == 5
    assert transferred["scale"] == 100
    assert transferred["rotation"] == 0


def test_detail_workflow_undo_redo_and_embedded_project_recovery(builder, tmp_path):
    base = np.full((8, 8, 4), (30, 60, 90, 255), dtype=np.uint8)
    base[0, 0, 3] = 0
    base[1, 1, 3] = 37
    builder._load_atlas(str(tmp_path / "base.png"), Image.fromarray(base))
    builder._regions = [
        {"name": "island", "x": 0, "y": 0, "width": 7, "height": 7, "locked": False,
         "mask_runs": [[y, 0, 5] for y in range(7)]},
        {"name": "locked", "x": 2, "y": 2, "width": 2, "height": 2, "locked": True},
    ]
    builder._reset_history()
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    red = tmp_path / "red.png"
    blue = tmp_path / "blue.png"
    Image.new("RGBA", (4, 4), (255, 0, 0, 128)).save(red)
    Image.new("RGBA", (4, 4), (0, 0, 255, 255)).save(blue)
    import_image(builder, red)
    first = pixels(builder)
    assert tuple(first[0, 0]) == tuple(base[0, 0])
    assert tuple(first[2, 2]) == tuple(base[2, 2])
    assert tuple(first[1, 1]) != tuple(base[1, 1])
    np.testing.assert_array_equal(first[:, :, 3], base[:, :, 3])
    np.testing.assert_array_equal(first[:, 5:], base[:, 5:])
    np.testing.assert_array_equal(np.array(builder._working_image), base)
    canvas_image = builder._canvas._pixmap_item.pixmap().toImage()
    assert canvas_image.pixelColor(1, 1).alpha() == 37
    assert canvas_image.pixelColor(1, 1).red() > base[1, 1, 0]

    import_image(builder, blue)
    second = pixels(builder)
    click(builder, "Down")
    reordered = pixels(builder)
    assert not np.array_equal(second, reordered)
    builder.undo()
    np.testing.assert_array_equal(pixels(builder), second)
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), reordered)

    builder._detail_controls["x"].setValue(1)
    builder._detail_controls["y"].setValue(1)
    builder._detail_controls["scale"].setValue(50)
    builder._detail_controls["rotation"].setValue(90)
    builder._detail_controls["opacity"].setValue(50)
    edited = pixels(builder)
    np.testing.assert_array_equal(edited[:, :, 3], base[:, :, 3])
    builder.undo()
    assert builder._detail_layers[0]["opacity"] == 100
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), edited)
    builder._detail_visible.setChecked(False)
    hidden = pixels(builder)
    assert not np.array_equal(hidden, edited)
    builder.undo()
    np.testing.assert_array_equal(pixels(builder), edited)
    click(builder, "Remove")
    assert len(builder._detail_layers) == 1
    builder.undo()
    np.testing.assert_array_equal(pixels(builder), edited)
    builder.redo()
    assert len(builder._detail_layers) == 1
    builder.undo()

    project = tmp_path / "project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._autosave()
    _wait_for_project_save(builder)
    red.unlink()
    blue.unlink()
    builder._load_project(str(project))
    np.testing.assert_array_equal(pixels(builder), edited)
    builder._detail_visible.setChecked(False)
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes):
        builder._recover()
    np.testing.assert_array_equal(pixels(builder), edited)

    builder._tile_columns.setValue(1)
    builder._tile_rows.setValue(1)
    builder._show_tiling_preview()
    np.testing.assert_array_equal(np.array(builder._preview_image), edited)
    builder._restore_atlas_view()

    exported = tmp_path / "result.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(exported), "")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(exported) as image:
        np.testing.assert_array_equal(np.array(image), edited)


def test_brush_can_edit_selected_details_layer_and_undo_without_touching_atlas(
        builder, tmp_path):
    base = np.full((8, 8, 4), (18, 28, 38, 255), dtype=np.uint8)
    base[0, 0, 3] = 0
    builder._load_atlas(str(tmp_path / "base.png"), Image.fromarray(base))
    source = np.full((8, 8, 4), (190, 25, 15, 129), dtype=np.uint8)
    source[5, 5] = (20, 40, 60, 77)
    detail_path = tmp_path / "detail.png"
    Image.fromarray(source).save(detail_path)
    layer = import_layer(detail_path)
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    builder._push_history()
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("details")
    )
    settings = builder._project_settings()
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("atlas")
    )
    builder._restore_project_settings(settings)
    assert builder._brush_target.currentData() == "details"
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("clone"))
    builder._brush_size.setValue(4)
    builder._brush_hardness.setValue(100)
    builder._set_brush_source(1, 1)
    before_atlas = np.asarray(builder._working_image).copy()

    builder._apply_brush_stroke([(5, 5)])

    with _decode(builder._detail_layers[0]) as edited:
        output = np.asarray(edited)
        assert output[5, 5, :3].tolist() == [190, 25, 15]
        assert output[5, 5, 3] == 77
        assert output[1, 1].tolist() == source[1, 1].tolist()
    np.testing.assert_array_equal(np.asarray(builder._working_image), before_atlas)
    builder.undo()
    with _decode(builder._detail_layers[0]) as undone:
        np.testing.assert_array_equal(np.asarray(undone), source)
    builder.redo()
    with _decode(builder._detail_layers[0]) as redone:
        assert np.asarray(redone)[5, 5, :3].tolist() == [190, 25, 15]
    np.testing.assert_array_equal(np.asarray(builder._working_image), before_atlas)


def test_details_brush_respects_mask_and_fails_closed_for_missing_mesh_region(
        builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "base.png"), Image.new("RGBA", (8, 8), (1, 2, 3, 255))
    )
    detail_path = tmp_path / "detail.png"
    Image.new("RGBA", (8, 8), (200, 30, 10, 255)).save(detail_path)
    layer = import_layer(detail_path)
    with Image.new("L", (8, 8), 0) as mask:
        mask.putpixel((1, 1), 255)
        layer["mask_png"] = base64.b64encode(_png_bytes(mask)).decode("ascii")
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    builder._push_history()
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("details")
    )
    builder._brush_size.setValue(4)
    builder._brush_hardness.setValue(100)
    builder._set_brush_source(1, 1)
    before = builder._detail_layers[0]["png"]
    builder._apply_brush_stroke([(5, 5)])
    assert builder._detail_layers[0]["png"] == before

    builder._detail_layers[0]["conform"] = {
        "region_index": 0,
        "region_signature": "0" * 64,
        "rows": 2,
        "columns": 2,
        "mesh_points": [[0, 0], [1, 0], [0, 1], [1, 1]],
        "contour_points": [],
        "interior_points": [],
    }
    builder._brush_source_point = (1, 1)
    with patch.object(builder, "_show_error") as show_error:
        builder._apply_brush_stroke([(5, 5)])
        show_error.assert_called_once()
    assert builder._detail_layers[0]["png"] == before
    assert builder._detail_layers[0]["conform"] is not None
    assert "region" in str(show_error.call_args).lower()


def test_details_brush_source_is_cleared_when_target_or_layer_changes(
        builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "base.png"), Image.new("RGBA", (4, 4), (1, 2, 3, 255))
    )
    detail_path = tmp_path / "detail.png"
    Image.new("RGBA", (4, 4), (200, 30, 10, 255)).save(detail_path)
    builder._detail_layers = [import_layer(detail_path), import_layer(detail_path)]
    builder._refresh_details(0)
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("details")
    )
    builder._set_brush_source(1, 1)
    assert builder._brush_source_detail_index == 0

    builder._detail_list.setCurrentRow(1)
    assert builder._brush_source_point is None
    assert builder._brush_source_detail_index is None

    builder._set_brush_source(1, 1)
    assert builder._brush_source_detail_index == 1
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("atlas")
    )
    assert builder._brush_source_point is None
    assert builder._brush_source_detail_index is None


def test_one_pixel_details_brush_uses_subpixel_canvas_center(builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "base.png"), Image.new("RGBA", (8, 8), (1, 2, 3, 255))
    )
    source = np.full((8, 8, 4), (20, 40, 60, 255), dtype=np.uint8)
    source[1, 1] = (220, 20, 10, 255)
    detail_path = tmp_path / "detail.png"
    Image.fromarray(source).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    builder._refresh_details(0)
    builder._push_history()
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("details")
    )
    builder._brush_size.setValue(1)
    builder._brush_hardness.setValue(100)
    builder._set_brush_source(1, 1)

    builder._apply_brush_stroke([(5.5, 5.5)])

    with _decode(builder._detail_layers[0]) as edited:
        assert edited.getpixel((5, 5)) == (220, 20, 10, 255)


def test_history_budget_counts_embedded_details(builder, tmp_path, monkeypatch):
    builder._load_atlas(
        str(tmp_path / "base.png"), Image.new("RGBA", (8, 8), (1, 2, 3, 255))
    )
    detail_path = tmp_path / "detail.png"
    detail_pixels = np.random.default_rng(7).integers(
        0, 256, size=(32, 32, 4), dtype=np.uint8,
    )
    Image.fromarray(detail_pixels).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    builder._refresh_details(0)
    monkeypatch.setattr("src.ui.texture_atlas_builder.MAX_ATLAS_PIXELS", 66)
    builder._push_history()
    builder._push_history()
    builder._push_history()
    assert len(builder._history) == 2


def _png_bytes(image):
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def test_atlas_points_map_through_detail_transform():
    layer = {
        "name": "mapped", "png": base64.b64encode(
            _png_bytes(Image.new("RGBA", (8, 6), (1, 2, 3, 255)))
        ).decode("ascii"),
        "mask_png": "", "blend_mode": "normal", "visible": True,
        "opacity": 100, "x": 10, "y": 20, "scale": 200,
        "rotation": 90, "match_strength": 0, "match_color": None,
        "feather": 0, "match_contrast": 0, "match_lighting": 0,
        "match_grain": 0, "match_profile": None, "conform": None,
        "brightness": 0, "warmth": 0,
    }
    mapped = map_atlas_points_to_detail(
        [(15.5, 27.5), (15.5, 28.5)], layer,
    )
    np.testing.assert_allclose(mapped, [(3.5, 2.5), (4, 2.5)], atol=1e-6)


def test_conformed_details_brush_maps_through_mesh_and_preserves_conformation(
        builder, tmp_path):
    base_pixels = np.full((12, 12, 4), (45, 65, 85, 173), dtype=np.uint8)
    builder._load_atlas(
        str(tmp_path / "conformed.png"), Image.fromarray(base_pixels)
    )
    region = {
        "name": "body", "x": 2, "y": 2, "width": 8, "height": 8,
        "locked": False,
    }
    builder._regions = [region]
    builder._selected = 0
    detail_pixels = np.full((8, 8, 4), (20, 30, 40, 211), dtype=np.uint8)
    detail_pixels[1, 1] = (230, 15, 5, 127)
    detail_path = tmp_path / "conformed-detail.png"
    Image.fromarray(detail_pixels).save(detail_path)
    layer = import_layer(detail_path)
    layer["x"] = region["x"]
    layer["y"] = region["y"]
    layer["conform"] = {
        "region_index": 0,
        "region_signature": region_signature(region),
        "rows": 2,
        "columns": 2,
        "mesh_points": [[0, 0], [1, 0], [0, 1], [1, 1]],
        "contour_points": [],
        "interior_points": [],
    }
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    builder._push_history()
    builder._brush_target.setCurrentIndex(
        builder._brush_target.findData("details")
    )
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("clone"))
    builder._brush_size.setValue(1)
    builder._brush_hardness.setValue(100)

    source = map_atlas_points_to_detail([(5.5, 5.5)], layer, builder._regions)
    np.testing.assert_allclose(source, [(3.5, 3.5)], atol=1e-6)
    builder._set_brush_source(3, 3)
    original_conform = copy.deepcopy(builder._detail_layers[0]["conform"])
    before_atlas = np.asarray(builder._working_image).copy()
    before_render = pixels(builder)
    with patch.object(builder, "_show_error") as show_error:
        builder._apply_brush_stroke([(5.5, 5.5)])
    assert not show_error.called, show_error.call_args

    with _decode(builder._detail_layers[0]) as edited:
        assert edited.getpixel((3, 3)) == (230, 15, 5, 211)
    assert builder._detail_layers[0]["conform"] == original_conform
    np.testing.assert_array_equal(np.asarray(builder._working_image), before_atlas)
    rendered = pixels(builder)
    np.testing.assert_array_equal(rendered[:, :, 3], base_pixels[:, :, 3])
    assert not np.array_equal(rendered, before_render)
    builder.undo()
    assert builder._detail_layers[0]["conform"] == original_conform
    with _decode(builder._detail_layers[0]) as undone:
        np.testing.assert_array_equal(np.asarray(undone), detail_pixels)
    builder.redo()
    with _decode(builder._detail_layers[0]) as redone:
        assert redone.getpixel((3, 3)) == (230, 15, 5, 211)
    project = tmp_path / "conformed-brush.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._load_project(str(project))
    assert builder._detail_layers[0]["conform"] == original_conform
    with _decode(builder._detail_layers[0]) as reopened:
        assert reopened.getpixel((3, 3)) == (230, 15, 5, 211)
    np.testing.assert_array_equal(pixels(builder), rendered)


def test_conformed_details_mapping_follows_saved_sampling_mesh(builder, tmp_path):
    detail_path = tmp_path / "mapped-conformed.png"
    Image.new("RGBA", (8, 8), (20, 30, 40, 255)).save(detail_path)
    region = {
        "name": "body", "x": 2, "y": 2, "width": 8, "height": 8,
        "locked": False,
    }
    layer = import_layer(detail_path)
    layer["x"], layer["y"] = region["x"], region["y"]
    layer["conform"] = {
        "region_index": 0,
        "region_signature": region_signature(region),
        "rows": 3,
        "columns": 3,
        "mesh_points": [
            [0, 0], [0.5, 0], [1, 0],
            [0, 0.5], [0.55, 0.45], [1, 0.5],
            [0, 1], [0.5, 1], [1, 1],
        ],
        "contour_points": [],
        "interior_points": [],
    }
    mapped = map_atlas_points_to_detail([(5.5, 5.5)], layer, [region])
    np.testing.assert_allclose(mapped, [(3.85, 3.15)], atol=1e-6)
    region["width"] = 9
    with pytest.raises(ValueError, match="region changed"):
        map_atlas_points_to_detail([(5.5, 5.5)], layer, [region])


def test_body_layout_landmarks_persist_and_place_details_with_undo(
        builder, tmp_path):
    base_pixels = np.full((16, 16, 4), (40, 60, 80, 149), dtype=np.uint8)
    builder._load_atlas(str(tmp_path / "body-atlas.png"), Image.fromarray(base_pixels))
    builder._regions = [{
        "name": "character body", "x": 2, "y": 3,
        "width": 8, "height": 10, "locked": False,
    }]
    builder._selected = 0
    detail_path = tmp_path / "detail.png"
    Image.new("RGBA", (2, 2), (220, 30, 15, 127)).save(detail_path)
    builder._detail_layers = [import_layer(detail_path)]
    builder._refresh_details(0)
    builder._push_history()

    builder._body_layout_kind.setCurrentIndex(
        builder._body_layout_kind.findData("nonhuman")
    )
    builder._apply_body_layout_starter()
    assert builder._body_layout["kind"] == "nonhuman"
    assert builder._body_layout["landmarks"]
    builder._body_landmark_list.setCurrentRow(0)
    builder._body_landmark_name.setText("Snout tip")
    builder._body_landmark_x.setValue(25)
    builder._body_landmark_y.setValue(75)
    builder._body_landmark_edited()
    assert builder._body_layout["landmarks"][0] == {
        "name": "Snout tip", "x": 0.25, "y": 0.75,
    }
    settings = builder._project_settings()
    builder._body_layout = default_body_layout("realistic")
    builder._restore_project_settings(settings)
    assert builder._body_layout["landmarks"][0]["name"] == "Snout tip"
    builder._autosave()
    _wait_for_project_save(builder)
    builder._body_layout = default_body_layout("realistic")
    builder._refresh_body_layout(0)
    with patch("src.ui.texture_atlas_builder.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes):
        builder._recover()
    assert builder._body_layout["landmarks"][0]["name"] == "Snout tip"

    builder._body_landmark_list.setCurrentRow(0)
    builder._place_detail_at_landmark()
    assert builder._detail_layers[0]["x"] == 3
    assert builder._detail_layers[0]["y"] == 9
    np.testing.assert_array_equal(np.asarray(builder._working_image), base_pixels)
    builder.undo()
    assert builder._detail_layers[0]["x"] == 0
    assert builder._detail_layers[0]["y"] == 0
    builder.redo()
    assert builder._detail_layers[0]["x"] == 3
    assert builder._detail_layers[0]["y"] == 9


def test_body_layout_template_ui_roundtrip_and_conformed_mesh_placement(
        builder, tmp_path):
    template_path = tmp_path / "creature.atlas-body-layout.json"
    builder._body_layout_kind.setCurrentIndex(
        builder._body_layout_kind.findData("stylized")
    )
    builder._apply_body_layout_starter()
    builder._body_layout_name.setText("Personalized creature")
    builder._body_layout_edited()
    with patch(
            "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
            return_value=(str(template_path), "")):
        builder._save_body_layout_dialog()
    builder._body_layout = default_body_layout("realistic")
    builder._refresh_body_layout(0)
    with patch(
            "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
            return_value=(str(template_path), "")):
        builder._load_body_layout_dialog()
    assert builder._body_layout["name"] == "Personalized creature"
    assert builder._body_layout["kind"] == "stylized"

    builder._load_atlas(
        str(tmp_path / "atlas.png"),
        Image.new("RGBA", (16, 16), (20, 30, 40, 255)),
    )
    builder._regions = [{
        "name": "body", "x": 0, "y": 0,
        "width": 16, "height": 16, "locked": False,
    }]
    builder._selected = 0
    detail_path = tmp_path / "conformed-detail.png"
    Image.new("RGBA", (2, 2), (220, 30, 15, 127)).save(detail_path)
    layer = import_layer(detail_path)
    layer["x"] = 0
    layer["y"] = 0
    layer["conform"] = {
        "region_index": 0,
        "region_signature": region_signature(builder._regions[0]),
        "rows": 2,
        "columns": 2,
        "mesh_points": [[0, 0], [1, 0], [0, 1], [1, 1]],
        "contour_points": [],
        "interior_points": [],
    }
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    original_mesh = copy.deepcopy(layer["conform"])
    builder._push_history()
    builder._detail_list.setCurrentRow(0)
    builder._body_landmark_list.setCurrentRow(0)
    builder._place_detail_at_landmark()
    assert builder._detail_layers[0]["x"] == 8
    assert builder._detail_layers[0]["conform"] == original_mesh
    builder.undo()
    assert builder._detail_layers[0]["x"] == 0
    assert builder._detail_layers[0]["conform"] == original_mesh
    builder.redo()
    assert builder._detail_layers[0]["x"] == 8
    builder._detail_layers[0]["conform"]["region_signature"] = "stale"
    with patch.object(builder, "_set_status") as set_status:
        builder._place_detail_at_landmark()
    assert builder._detail_layers[0]["x"] == 8
    assert "saved mesh" in set_status.call_args.args[0]


def test_region_landmark_suggestion_requires_review_and_maps_template_points(
        builder, tmp_path):
    atlas = Image.new("RGBA", (128, 256), (50, 70, 90, 180))
    builder._load_atlas(str(tmp_path / "suggestion-atlas.png"), atlas)
    atlas.close()
    builder._regions = [{
        "name": "selected torso", "x": 10, "y": 20,
        "width": 100, "height": 200, "locked": False,
    }]
    builder._selected = 0
    original = copy.deepcopy(builder._body_layout)
    builder._body_layout_kind.setCurrentIndex(
        builder._body_layout_kind.findData("stylized")
    )
    dialogs = []

    def inspect_cancel(dialog):
        dialogs.append(dialog)
        return QMessageBox.StandardButton.Cancel

    with patch.object(QMessageBox, "exec", inspect_cancel):
        builder._suggest_body_layout_for_region()
    assert builder._body_layout == original
    assert "selected torso" in dialogs[-1].text()
    assert "not image-based anatomy detection" in dialogs[-1].informativeText()
    assert "Crown: (60, 24)" in dialogs[-1].detailedText()

    def inspect_accept(dialog):
        dialogs.append(dialog)
        return QMessageBox.StandardButton.Apply

    with patch.object(QMessageBox, "exec", inspect_accept):
        builder._suggest_body_layout_for_region()
    assert builder._body_layout["kind"] == "stylized"
    assert builder._body_layout["landmarks"][0]["name"] == "Crown"
    assert builder._btn_suggest_body_layout.accessibleName()


def test_region_landmark_suggestion_needs_an_unlocked_selected_region(builder):
    builder._selected = -1
    with patch.object(builder, "_set_status") as set_status:
        builder._suggest_body_layout_for_region()
    assert "Select an atlas region" in set_status.call_args.args[0]

    builder._selected = 0
    builder._regions = [{"name": "locked", "locked": True}]
    with patch.object(builder, "_set_status") as set_status:
        builder._suggest_body_layout_for_region()
    assert "Unlock the selected region" in set_status.call_args.args[0]


def test_conformed_detail_symmetry_targets_only_matching_mirrored_region(
        builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "paired.png"),
        Image.new("RGBA", (16, 12), (40, 50, 60, 180)),
    )
    builder._regions = [
        {"name": "left", "x": 1, "y": 2, "width": 4, "height": 4, "locked": False},
        {"name": "right", "x": 7, "y": 2, "width": 4, "height": 4, "locked": False},
    ]
    builder._selected = 0
    source = np.full((4, 4, 4), (30, 60, 90, 177), dtype=np.uint8)
    source[0, 0] = (240, 20, 10, 123)
    detail_path = tmp_path / "conformed-asymmetry.png"
    Image.fromarray(source).save(detail_path)
    layer = import_layer(detail_path)
    layer["x"], layer["y"] = 1, 2
    layer["conform"] = {
        "region_index": 0,
        "region_signature": region_signature(builder._regions[0]),
        "rows": 2,
        "columns": 2,
        "mesh_points": [[0, 0], [1, 0], [0, 1], [1, 1]],
        "contour_points": [],
        "interior_points": [],
    }
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    builder._push_history()
    builder._detail_mirror_custom_axis.setChecked(True)
    builder._detail_mirror_axis.setValue(6)
    builder._mirror_detail()
    assert len(builder._detail_layers) == 2
    mirrored = builder._detail_layers[1]
    assert mirrored["conform"]["region_index"] == 1
    assert mirrored["conform"]["region_signature"] == region_signature(
        builder._regions[1]
    )
    assert (mirrored["x"], mirrored["y"]) == (7, 2)
    with _decode(mirrored) as mirrored_image:
        assert mirrored_image.getpixel((3, 0)) == (240, 20, 10, 123)
    builder.undo()
    assert len(builder._detail_layers) == 1
    builder.redo()
    assert len(builder._detail_layers) == 2

    builder._regions = builder._regions[:1]
    builder._selected = 0
    builder._detail_list.setCurrentRow(0)
    with patch.object(builder, "_show_error") as show_error:
        builder._mirror_detail()
    assert len(builder._detail_layers) == 2
    assert "mirrored region" in str(show_error.call_args.args[1])


def test_asset_library_search_favorite_export_and_details_mask_brush_reuse(
        builder, tmp_path):
    builder._show_error = lambda title, error: pytest.fail(f"{title}: {error}")
    base_pixels = np.full((12, 12, 4), (45, 65, 85, 173), dtype=np.uint8)
    builder._load_atlas(
        str(tmp_path / "asset-atlas.png"), Image.fromarray(base_pixels)
    )
    builder._regions = [{
        "name": "body", "x": 0, "y": 0,
        "width": 12, "height": 12, "locked": False,
    }]
    builder._selected = 0
    builder._asset_library_path = tmp_path / "library" / "assets.json"
    builder._asset_library = empty_asset_library()
    detail_path = tmp_path / "scar.png"
    Image.new("RGBA", (4, 4), (190, 30, 20, 117)).save(detail_path)
    layer = import_layer(detail_path)
    with Image.new("L", (4, 4), 0) as mask:
        mask.putpixel((1, 1), 255)
        layer["mask_png"] = base64.b64encode(_png_bytes(mask)).decode("ascii")
    builder._detail_layers = [layer]
    builder._refresh_details(0)
    builder._push_history()
    source_bytes = detail_path.read_bytes()

    builder._asset_type.setCurrentIndex(builder._asset_type.findData("detail"))
    builder._asset_category.setText("Anatomical details")
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Scar stamp", True)):
        builder._save_current_library_asset()
    assert len(builder._asset_library["assets"]) == 1
    assert builder._asset_library["assets"][0]["thumbnail"]
    assert detail_path.read_bytes() == source_bytes

    builder._asset_list.setCurrentRow(0)
    builder._toggle_library_asset_favorite()
    assert builder._asset_library["assets"][0]["favorite"]
    builder._asset_search.setText("anatomical")
    assert builder._asset_list.count() == 1
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("detail")
    )
    assert builder._asset_list.count() == 1
    export_path = tmp_path / "scar.atlas-asset.json"
    with patch(
            "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
            return_value=(str(export_path), "")):
        builder._export_library_asset()
    exported = load_asset_export(export_path)
    assert exported["favorite"]
    assert exported["category"] == "Anatomical details"

    builder._detail_layers = []
    builder._refresh_details(-1)
    builder._push_history()
    builder._apply_library_asset()
    assert len(builder._detail_layers) == 1
    assert builder._detail_layers[0]["name"] == "Scar stamp"
    np.testing.assert_array_equal(np.asarray(builder._working_image), base_pixels)

    builder._detail_list.setCurrentRow(0)
    builder._asset_search.clear()
    builder._asset_type.setCurrentIndex(builder._asset_type.findData("mask"))
    builder._asset_category.setText("Skin masks")
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Small mask", True)):
        builder._save_current_library_asset()
    mask_asset = next(
        item for item in builder._asset_library["assets"]
        if item["name"] == "Small mask"
    )
    assert mask_asset["data"]["width"] == 4
    builder._detail_layers[0]["mask_png"] = ""
    builder._refresh_details(0)
    builder._push_history()
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("mask")
    )
    builder._asset_search.setText("Small mask")
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    with _decode_mask(builder._detail_layers[0], (4, 4)) as applied_mask:
        assert applied_mask.getpixel((1, 1)) == 255

    builder._asset_search.clear()
    builder._asset_type.setCurrentIndex(builder._asset_type.findData("brush"))
    builder._asset_category.setText("Retouch")
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("stamp"))
    builder._brush_size.setValue(31)
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Soft stamp", True)):
        builder._save_current_library_asset()
    builder._brush_mode.setCurrentIndex(builder._brush_mode.findData("clone"))
    builder._brush_size.setValue(9)
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("brush")
    )
    builder._asset_search.setText("Soft stamp")
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    assert builder._brush_mode.currentData() == "stamp"
    assert builder._brush_size.value() == 31


def test_asset_library_material_complexion_and_anatomy_adapters(
        builder, tmp_path):
    builder._show_error = lambda title, error: pytest.fail(f"{title}: {error}")
    builder._asset_library_path = tmp_path / "catalog.json"
    builder._asset_library = empty_asset_library()
    builder._load_atlas(
        str(tmp_path / "adapter-atlas.png"),
        Image.new("RGBA", (12, 12), (30, 40, 50, 180)),
    )
    builder._regions = [{
        "name": "body", "x": 0, "y": 0,
        "width": 12, "height": 12, "locked": False,
    }]
    builder._selected = 0
    original_path = tmp_path / "cloth.png"
    Image.new("RGBA", (2, 2), (225, 80, 25, 255)).save(original_path)
    assert builder._load_material_path(str(original_path))
    source_bytes = original_path.read_bytes()
    builder._asset_type.setCurrentIndex(builder._asset_type.findData("fabric"))
    builder._asset_category.setText("Woven")
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Orange weave", True)):
        builder._save_current_library_asset()
    material_asset = builder._asset_library["assets"][0]
    assert material_asset["type"] == "fabric"
    builder._material.close()
    builder._material = Image.new("RGBA", (1, 1), (1, 2, 3, 255))
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("fabric")
    )
    builder._asset_search.setText("Orange weave")
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    assert builder._material.getpixel((0, 0)) == (225, 80, 25, 255)
    assert original_path.read_bytes() == source_bytes

    builder._asset_search.clear()
    builder._asset_type.setCurrentIndex(
        builder._asset_type.findData("complexion")
    )
    builder._complexion_strength.setValue(63)
    builder._set_complexion_color([161, 105, 87])
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Warm tone", True)):
        builder._save_current_library_asset()
    builder._complexion_strength.setValue(12)
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("complexion")
    )
    builder._asset_search.setText("Warm tone")
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    assert builder._complexion_strength.value() == 63
    assert builder._complexion_color == (161, 105, 87)

    builder._asset_search.clear()
    builder._asset_type.setCurrentIndex(builder._asset_type.findData("anatomy"))
    builder._apply_body_layout_starter()
    builder._body_layout["landmarks"][0]["name"] = "Custom crown"
    with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("My anatomy", True)):
        builder._save_current_library_asset()
    builder._body_layout = default_body_layout("realistic")
    builder._asset_type_filter.setCurrentIndex(
        builder._asset_type_filter.findData("anatomy")
    )
    builder._asset_search.setText("My anatomy")
    builder._asset_list.setCurrentRow(0)
    builder._apply_library_asset()
    assert builder._body_layout["landmarks"][0]["name"] == "Custom crown"


def test_bad_import_and_invalid_embedded_layer_do_not_replace_work(builder, tmp_path):
    builder._load_atlas(str(tmp_path / "base.png"), Image.new("RGBA", (4, 4), (1, 2, 3, 100)))
    good = tmp_path / "good.png"
    Image.new("RGBA", (2, 2), (200, 30, 20, 200)).save(good)
    import_image(builder, good)
    before = pixels(builder)
    project = tmp_path / "project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with patch.object(builder, "_show_error") as error:
        import_image(builder, bad)
        assert error.called
    document = json.loads(project.read_text())
    document["settings"]["details"][0]["png"] = "not base64"
    project.write_text(json.dumps(document))
    with patch.object(builder, "_show_error") as error:
        builder._load_project(str(project))
        assert error.called
    assert len(builder._detail_layers) == 1
    np.testing.assert_array_equal(pixels(builder), before)
    document["settings"]["details"][0] = builder._detail_layers[0].copy()
    document["settings"]["detection_min"] = 10 ** 100
    project.write_text(json.dumps(document))
    with patch.object(builder, "_show_error") as error:
        builder._load_project(str(project))
        assert error.called
    np.testing.assert_array_equal(pixels(builder), before)
    builder.undo()
    assert not builder._detail_layers


def test_detail_size_limits_keep_existing_layer_and_history(builder, tmp_path):
    builder._load_atlas(str(tmp_path / "base.png"), Image.new("RGBA", (8, 8), (1, 2, 3, 255)))
    good = tmp_path / "large.png"
    Image.new("RGBA", (600, 600), (200, 30, 20, 200)).save(good)
    import_image(builder, good)
    builder._detail_controls["scale"].setValue(400)
    assert builder._detail_controls["scale"].value() == 100
    assert builder._detail_layers[0]["scale"] == 100

    oversized = tmp_path / "oversized.png"
    Image.new("RGBA", (1001, 1000), (0, 0, 0, 255)).save(oversized)
    with patch.object(builder, "_show_error") as error:
        import_image(builder, oversized)
        assert error.called
    assert len(builder._detail_layers) == 1
    builder.undo()
    assert not builder._detail_layers


def test_detail_mask_and_blend_mode_are_editable_and_undoable(builder, tmp_path):
    base = Image.new("RGBA", (2, 1), (100, 200, 50, 255))
    builder._load_atlas(str(tmp_path / "base.png"), base)
    detail = tmp_path / "detail.png"
    Image.new("RGBA", (2, 1), (200, 100, 255, 255)).save(detail)
    import_image(builder, detail)

    mask = tmp_path / "mask.png"
    Image.fromarray(np.array([[0, 255]], dtype=np.uint8), mode="L").save(mask)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(mask), "")):
        click(builder, "Import Mask…")
    builder._detail_blend.setCurrentIndex(builder._detail_blend.findData("multiply"))
    result = pixels(builder)
    np.testing.assert_array_equal(result[0, 0], (100, 200, 50, 255))
    np.testing.assert_array_equal(result[0, 1], (78, 78, 50, 255))

    builder.undo()
    assert builder._detail_layers[0]["blend_mode"] == "normal"
    builder.undo()
    assert not builder._detail_layers[0]["mask_png"]
    builder.redo()
    builder.redo()
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), result)


def test_detail_masks_are_validated_and_legacy_layers_migrate(tmp_path):
    from src.ui.atlas_details import import_layer, validate_layers

    image_path = tmp_path / "detail.png"
    Image.new("RGBA", (2, 2), (1, 2, 3, 255)).save(image_path)
    legacy = import_layer(image_path)
    legacy.pop("mask_png")
    legacy.pop("blend_mode")
    legacy.pop("match_strength")
    legacy.pop("match_color")
    legacy.pop("feather")
    legacy.pop("match_contrast")
    legacy.pop("match_lighting")
    legacy.pop("match_grain")
    legacy.pop("match_profile")
    legacy["conform"] = {
        "region_index": 0,
        "region_signature": "0" * 64,
        "rows": 2,
        "columns": 2,
        "mesh_points": [[0, 0], [1, 0], [0, 1], [1, 1]],
        "contour_points": [],
    }
    validate_layers([legacy])
    assert legacy["mask_png"] == ""
    assert legacy["blend_mode"] == "normal"
    assert legacy["conform"]["interior_points"] == []

    malformed_conform = legacy.copy()
    malformed_conform["conform"] = {
        **legacy["conform"],
        "interior_points": [[10 ** 1000, 1, .1, .1]],
    }
    with pytest.raises(ValueError, match="interior mapping"):
        validate_layers([malformed_conform])

    malformed = legacy.copy()
    malformed["mask_png"] = "not base64"
    with pytest.raises(ValueError, match="mask"):
        validate_layers([malformed])


def test_nearby_color_match_and_feather_preserve_alpha_and_locked_pixels(tmp_path):
    from src.ui.atlas_details import import_layer, sample_surrounding_color, validate_layers

    base = Image.new("RGBA", (8, 8), (20, 40, 60, 255))
    detail_path = tmp_path / "detail.png"
    detail_image = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    for y in range(1, 3):
        for x in range(1, 3):
            detail_image.putpixel((x, y), (220, 100, 30, 180))
    detail_image.save(detail_path)
    layer = import_layer(detail_path)
    layer.update(x=3, y=3, match_strength=100, feather=0)
    layer["match_color"] = sample_surrounding_color(base, [], layer)
    assert layer["match_color"] == [20, 40, 60]
    with render_details(base, [], [layer]) as matched:
        np.testing.assert_array_equal(np.array(matched), np.array(base))
    assert np.all(np.array(base)[:, :, 3] == 255)

    layer["match_strength"] = 0
    with render_details(base, [], [layer]) as sharp:
        sharp_pixels = np.array(sharp)
    layer["feather"] = 2
    with render_details(base, [], [layer]) as feathered:
        feathered_pixels = np.array(feathered)
    assert not np.array_equal(feathered_pixels[4:6, 4:6, :3], sharp_pixels[4:6, 4:6, :3])
    np.testing.assert_array_equal(feathered_pixels[:, :, 3], np.array(base)[:, :, 3])

    full_detail_path = tmp_path / "full-detail.png"
    with Image.new("RGBA", (8, 8), (220, 100, 30, 255)) as full_detail:
        full_detail.save(full_detail_path)
    full_layer = import_layer(full_detail_path)
    full_layer.update(x=0, y=0, feather=2)
    with render_details(base, [], [full_layer]) as edge_feathered:
        edge_pixels = np.array(edge_feathered)
    original_pixels = np.array(base)
    edge_change = np.abs(
        edge_pixels[1, 4, :3].astype(int) - original_pixels[1, 4, :3]
    ).sum()
    center_change = np.abs(
        edge_pixels[4, 4, :3].astype(int) - original_pixels[4, 4, :3]
    ).sum()
    assert 0 < edge_change < center_change
    np.testing.assert_array_equal(
        edge_pixels[0, 4, :3], original_pixels[0, 4, :3]
    )
    np.testing.assert_array_equal(edge_pixels[:, :, 3], original_pixels[:, :, 3])

    invalid = layer.copy()
    invalid["feather"] = 33
    with pytest.raises(ValueError, match="feather"):
        validate_layers([invalid])


def test_surface_profile_can_use_unclassified_neighbors_but_not_locked_pixels():
    from src.ui.atlas_details import sample_surrounding_profile

    base = Image.new("RGBA", (12, 12), (80, 90, 100, 255))
    with Image.new("RGBA", (4, 4), (0, 0, 0, 255)) as damaged:
        base.paste(damaged, (4, 4))
    with Image.new("RGBA", (2, 8), (250, 0, 0, 255)) as locked_pixels:
        base.paste(locked_pixels, (2, 2))
    target_region = {
        "x": 4, "y": 4, "width": 4, "height": 4,
        "points": None, "locked": False,
    }
    protected_region = {
        "x": 2, "y": 2, "width": 2, "height": 8,
        "points": None, "locked": True,
    }
    layer = {
        "name": "reference", "png": "", "mask_png": "",
        "visible": True, "opacity": 100, "x": 4, "y": 4,
        "scale": 100, "rotation": 0, "blend_mode": "normal",
        "match_strength": 0, "match_color": None, "feather": 0,
        "match_contrast": 0, "match_lighting": 0, "match_grain": 0,
        "match_profile": None, "conform": None, "brightness": 0, "warmth": 0,
    }
    with Image.new("RGBA", (4, 4), (150, 100, 80, 255)) as reference:
        with io.BytesIO() as buffer:
            reference.save(buffer, format="PNG")
            layer["png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    with pytest.raises(ValueError, match="surround"):
        sample_surrounding_profile(base, [target_region, protected_region], layer)
    profile = sample_surrounding_profile(
        base, [target_region, protected_region], layer,
        include_unclassified_context=True,
    )
    assert profile["color"] == [80, 90, 100]


def test_detail_sample_actions_and_before_after_preview(builder, tmp_path):
    builder._load_atlas(str(tmp_path / "base.png"), Image.new("RGBA", (6, 6), (40, 80, 120, 255)))
    detail = tmp_path / "detail.png"
    Image.new("RGBA", (2, 2), (255, 0, 0, 255)).save(detail)
    import_image(builder, detail)
    builder._detail_controls["x"].setValue(2)
    builder._detail_controls["y"].setValue(2)
    click(builder, "Match Nearby")
    assert builder._detail_layers[0]["match_color"] == [40, 80, 120]
    assert builder._detail_layers[0]["match_strength"] == 75
    assert not np.array_equal(pixels(builder), np.array(builder._working_image))
    builder.undo()
    assert builder._detail_layers[0]["match_color"] is None
    builder.redo()
    assert builder._detail_layers[0]["match_color"] == [40, 80, 120]
    assert builder._detail_layers[0]["match_profile"] is not None
    assert builder._detail_layers[0]["match_contrast"] == 60

    builder._detail_before_after.setChecked(True)
    canvas = builder._canvas._pixmap_item.pixmap().toImage()
    assert canvas.pixelColor(2, 2).getRgb() == (40, 80, 120, 255)
    builder._detail_before_after.setChecked(False)
    canvas = builder._canvas._pixmap_item.pixmap().toImage()
    assert canvas.pixelColor(2, 2).getRgb() != (40, 80, 120, 255)

    with patch("src.ui.texture_atlas_builder.QColorDialog.getColor",
               return_value=QColor(12, 34, 56)):
        click(builder, "Pick Match Color…")
    assert builder._detail_layers[0]["match_color"] == [12, 34, 56]
    project = tmp_path / "matched.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._load_project(str(project))
    assert builder._detail_layers[0]["match_color"] == [12, 34, 56]
    assert builder._detail_layers[0]["match_strength"] == 75
    assert builder._detail_layers[0]["match_profile"] is not None


def test_detail_tone_controls_preview_persist_and_protect_pixels(builder, tmp_path):
    base = np.full((6, 6, 4), (30, 60, 90, 177), dtype=np.uint8)
    builder._load_atlas(str(tmp_path / "base.png"), Image.fromarray(base))
    builder._regions = [
        {"name": "unlocked", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "locked", "x": 2, "y": 2, "width": 1, "height": 1,
         "locked": True},
    ]
    detail = tmp_path / "detail.png"
    Image.new("RGBA", (4, 4), (100, 100, 100, 255)).save(detail)
    import_image(builder, detail)
    before = pixels(builder)
    builder._detail_controls["brightness"].setValue(20)
    builder._detail_controls["warmth"].setValue(30)
    after = pixels(builder)
    assert after[1, 1, 0] > before[1, 1, 0]
    assert after[1, 1, 0] > after[1, 1, 2]
    np.testing.assert_array_equal(after[:, :, 3], base[:, :, 3])
    np.testing.assert_array_equal(after[2, 2], base[2, 2])
    np.testing.assert_array_equal(after[5, 5], base[5, 5])
    builder.undo()
    assert builder._detail_layers[0]["warmth"] == 0
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), after)

    project = tmp_path / "tone.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._load_project(str(project))
    assert builder._detail_layers[0]["brightness"] == 20
    assert builder._detail_layers[0]["warmth"] == 30
    np.testing.assert_array_equal(pixels(builder), after)


def test_material_profile_matches_contrast_lighting_and_grain_independently(tmp_path):
    from src.ui.atlas_details import import_layer, mirror_layer, sample_surrounding_profile, validate_layers

    base_pixels = np.zeros((12, 12, 4), dtype=np.uint8)
    for y in range(12):
        for x in range(12):
            grain = 24 if (x + y) % 2 else -24
            base_pixels[y, x] = (
                np.clip(90 + x * 5 + grain, 0, 255),
                np.clip(100 + y * 4 + grain, 0, 255),
                np.clip(110 + x * 2 + y * 2 + grain, 0, 255),
                255,
            )
    base = Image.fromarray(base_pixels)
    detail_path = tmp_path / "detail.png"
    detail_pixels = np.zeros((4, 4, 4), dtype=np.uint8)
    for y in range(4):
        for x in range(4):
            detail_pixels[y, x] = (180 + x * 4, 80 + y * 3, 60, 255)
    Image.fromarray(detail_pixels).save(detail_path)
    layer = import_layer(detail_path)
    layer.update(x=4, y=4, match_strength=50, match_contrast=0, match_lighting=0, match_grain=0)
    layer["match_profile"] = sample_surrounding_profile(base, [], layer)
    layer["match_color"] = layer["match_profile"]["color"]
    validate_layers([layer])
    profile = layer["match_profile"]
    assert profile["luminance_std"] > 0
    assert profile["grain_std"] > 0
    assert any(abs(slope) > 0 for pair in profile["gradient_rgb"] for slope in pair)

    with render_details(base, [], [layer]) as base_render:
        baseline = np.array(base_render)
    layer["match_contrast"] = 100
    with render_details(base, [], [layer]) as contrast_render:
        contrast = np.array(contrast_render)
    layer["match_contrast"] = 0
    layer["match_lighting"] = 100
    with render_details(base, [], [layer]) as lighting_render:
        lighting = np.array(lighting_render)
    layer["match_lighting"] = 0
    layer["match_grain"] = 100
    with render_details(base, [], [layer]) as grain_render:
        grain = np.array(grain_render)
    assert not np.array_equal(contrast[:, :, :3], baseline[:, :, :3])
    assert not np.array_equal(lighting[:, :, :3], baseline[:, :, :3])
    assert not np.array_equal(grain[:, :, :3], baseline[:, :, :3])
    np.testing.assert_array_equal(contrast[:, :, 3], base_pixels[:, :, 3])
    np.testing.assert_array_equal(lighting[:, :, 3], base_pixels[:, :, 3])
    np.testing.assert_array_equal(grain[:, :, 3], base_pixels[:, :, 3])

    layer["match_lighting"] = 100
    with render_details(base, [], [layer]) as first:
        first_pixels = np.array(first)
    with render_details(base, [], [layer]) as second:
        np.testing.assert_array_equal(np.array(second), first_pixels)
    mirrored = mirror_layer(layer, base.width)
    for original, reflected in zip(profile["gradient_rgb"], mirrored["match_profile"]["gradient_rgb"]):
        assert reflected == [-original[0], original[1]]
    malformed = layer.copy()
    malformed["match_profile"] = dict(profile, gradient_rgb=[[float("nan"), 0]] * 3)
    with pytest.raises(ValueError, match="gradient"):
        validate_layers([malformed])


def test_material_lighting_match_is_independent_of_atlas_placement(tmp_path):
    from src.ui.atlas_details import import_layer

    base = Image.new("RGBA", (32, 28), (120, 130, 140, 255))
    detail_path = tmp_path / "placement-independent.png"
    detail = np.zeros((6, 6, 4), dtype=np.uint8)
    for y in range(6):
        for x in range(6):
            detail[y, x] = (110 + x * 12, 90 + y * 10, 100 + x * 3 + y * 4, 255)
    Image.fromarray(detail).save(detail_path)
    first_layer = import_layer(detail_path)
    first_layer.update(
        x=2, y=3, match_lighting=100, match_contrast=0, match_grain=0,
        match_profile={
            "color": [120, 130, 140],
            "luminance_std": 25,
            "gradient_rgb": [[24.0, -12.0], [8.0, 18.0], [16.0, 4.0]],
            "grain_std": 0,
        },
    )
    second_layer = copy.deepcopy(first_layer)
    second_layer.update(x=18, y=14)

    with render_details(base, [], [first_layer]) as first:
        first_pixels = np.asarray(first.crop((2, 3, 8, 9))).copy()
    with render_details(base, [], [second_layer]) as second:
        second_pixels = np.asarray(second.crop((18, 14, 24, 20))).copy()

    np.testing.assert_array_equal(first_pixels, second_pixels)


def test_material_contrast_match_preserves_reference_undertone():
    from src.ui.atlas_details import _match_material_features

    pixels = np.empty((8, 8, 4), dtype=np.uint8)
    for y in range(8):
        for x in range(8):
            variation = (x + y) * 3
            pixels[y, x] = (170 + variation, 92 + variation, 54 + variation, 255)
    source = Image.fromarray(pixels)
    profile = {
        "color": [170, 92, 54],
        "luminance_std": 2,
        "gradient_rgb": [[0, 0], [0, 0], [0, 0]],
        "grain_std": 0,
    }
    with _match_material_features(source, profile, 0, 0, 0) as unchanged:
        baseline_mean = np.asarray(unchanged.convert("RGB"), dtype=np.float32).mean(
            axis=(0, 1)
        )
    with _match_material_features(source, profile, 100, 0, 0) as matched:
        matched_mean = np.asarray(matched.convert("RGB"), dtype=np.float32).mean(
            axis=(0, 1)
        )

    np.testing.assert_allclose(matched_mean, baseline_mean, atol=0.5)
    assert not np.array_equal(np.asarray(matched), pixels)


def test_reconstruction_preview_updates_tuning_before_apply(builder):
    before = Image.new("RGBA", (8, 8), (40, 60, 80, 255))
    after = Image.new("RGBA", (8, 8), (100, 120, 140, 255))
    candidate_layer = {
        "x": 10,
        "y": 12,
        "scale": 100,
        "rotation": 0,
        "match_strength": 65,
        "match_contrast": 60,
        "match_lighting": 65,
        "match_grain": 50,
        "feather": 3,
    }
    refreshed_settings = []

    def render_candidate():
        refreshed_settings.append((
            candidate_layer["match_lighting"], candidate_layer["scale"],
            candidate_layer["rotation"], candidate_layer["x"],
            candidate_layer["y"],
        ))
        return Image.new("RGBA", (8, 8), (200, 180, 160, 255))

    def adjust_dialog(dialog):
        lighting = dialog.findChild(
            QSpinBox, "reconstruction_match_lighting",
        )
        assert lighting is not None
        lighting.setValue(27)
        dialog.findChild(
            QSpinBox, "reconstruction_scale",
        ).setValue(115)
        dialog.findChild(
            QSpinBox, "reconstruction_rotation",
        ).setValue(15)
        dialog.findChild(
            QSpinBox, "reconstruction_anchor_x",
        ).setValue(2)
        dialog.findChild(
            QSpinBox, "reconstruction_anchor_y",
        ).setValue(-1)
        QTest.qWait(220)
        assert refreshed_settings == [(27, 115, 15, 12, 11)]
        buttons = dialog.findChild(QDialogButtonBox)
        assert buttons is not None
        buttons.button(QDialogButtonBox.StandardButton.Apply).click()
        return dialog.result()

    try:
        with patch.object(QDialog, "exec", new=adjust_dialog):
            accepted = builder._confirm_reconstruction_preview(
                before, after, "Fabric patch",
                candidate_layer=candidate_layer,
                anchor_bounds=(8, 8),
                render_candidate=render_candidate,
            )
    finally:
        before.close()
        after.close()

    assert accepted
    assert candidate_layer["match_lighting"] == 27
    assert candidate_layer["scale"] == 115
    assert candidate_layer["rotation"] == 15
    assert (candidate_layer["x"], candidate_layer["y"]) == (12, 11)
    assert refreshed_settings == [(27, 115, 15, 12, 11)]


@pytest.mark.parametrize("surface", ["character", "fabric", "environment"])
def test_surface_detail_edit_roundtrip_workflow(builder, tmp_path, surface):
    yy, xx = np.mgrid[0:12, 0:12]
    noise = ((xx + yy) % 2) * 18
    if surface == "character":
        rgb = np.stack((150 + xx * 2 + noise, 92 + yy + noise, 70 + noise), axis=2)
    elif surface == "fabric":
        rgb = np.stack((45 + xx * 6 + noise, 80 + yy * 4 + noise, 130 + xx * 2 + noise), axis=2)
    else:
        rgb = np.stack((82 + xx * 3 + noise, 110 + yy * 5 + noise, 56 + xx + yy + noise), axis=2)
    base = np.dstack((np.clip(rgb, 0, 255).astype(np.uint8), np.full((12, 12), 255, dtype=np.uint8)))
    builder._load_atlas(str(tmp_path / f"{surface}-atlas.png"), Image.fromarray(base))
    builder._regions = [{
        "name": surface, "x": 1, "y": 1, "width": 10, "height": 10,
        "locked": False, "mask_runs": [[row, 0, 9] for row in range(10)],
    }]
    builder._reset_history()

    detail_path = tmp_path / f"{surface}-detail.png"
    detail = Image.new("RGBA", (4, 4), (220, 30, 90, 210))
    detail.putpixel((0, 0), (220, 30, 90, 0))
    detail.save(detail_path)
    import_image(builder, detail_path)
    builder._detail_controls["x"].setValue(4)
    builder._detail_controls["y"].setValue(4)
    click(builder, "Match Nearby")
    builder._detail_controls["match_contrast"].setValue(80)
    builder._detail_controls["match_lighting"].setValue(65)
    builder._detail_controls["match_grain"].setValue(70)
    builder._detail_controls["feather"].setValue(1)
    mask_path = tmp_path / f"{surface}-mask.png"
    Image.new("L", (4, 4), 220).save(mask_path)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(mask_path), "")):
        click(builder, "Import Mask…")
    builder._detail_blend.setCurrentIndex(builder._detail_blend.findData("multiply"))
    result = pixels(builder)
    np.testing.assert_array_equal(result[:, :, 3], base[:, :, 3])
    assert not np.array_equal(result[:, :, :3], base[:, :, :3])

    builder.undo()
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), result)
    project_path = tmp_path / f"{surface}.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project_path), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._load_project(str(project_path))
    np.testing.assert_array_equal(pixels(builder), result)
    output_path = tmp_path / f"{surface}-output.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(output_path), "")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(output_path) as output:
        np.testing.assert_array_equal(np.array(output), result)


def test_detail_canvas_drag_resize_and_rotation_are_single_undo_steps(builder, tmp_path):
    app = QApplication.instance()
    builder._load_atlas(str(tmp_path / "canvas.png"), Image.new("RGBA", (32, 24), (60, 90, 120, 255)))
    builder._regions = [{
        "name": "surface", "x": 0, "y": 0, "width": 16, "height": 16,
        "locked": False,
    }]
    builder._reset_history()
    detail_path = tmp_path / "canvas-detail.png"
    Image.new("RGBA", (6, 4), (220, 80, 40, 255)).save(detail_path)
    import_image(builder, detail_path)
    builder._detail_controls["x"].setValue(4)
    builder._detail_controls["y"].setValue(5)
    builder._inspector.setCurrentIndex(builder._details_tab_index)
    builder.show()
    app.processEvents()

    canvas = builder._canvas

    def gesture(start, end):
        QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas.viewport(), end, delay=10)
        QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
        app.processEvents()

    before_move = dict(builder._detail_layers[0])
    start = canvas.mapFromScene(QPointF(6, 6))
    end = canvas.mapFromScene(QPointF(9, 8))
    gesture(start, end)
    assert builder._detail_layers[0]["x"] == before_move["x"] + 3
    assert builder._detail_layers[0]["y"] == before_move["y"] + 2
    moved = dict(builder._detail_layers[0])
    builder.undo()
    assert builder._detail_layers[0]["x"] == before_move["x"]
    builder.redo()
    assert builder._detail_layers[0]["x"] == moved["x"]

    builder._detail_snap.setChecked(True)
    snap_start = canvas.mapFromScene(QPointF(9, 9))
    snap_end = canvas.mapFromScene(QPointF(12, 12))
    gesture(snap_start, snap_end)
    assert builder._detail_layers[0]["x"] == 8
    assert builder._detail_layers[0]["y"] == 10
    builder.undo()

    scale_handle = canvas.mapFromScene(canvas._detail_handles[0][1].pos())
    scale_end = canvas.mapFromScene(canvas.mapToScene(scale_handle) + QPointF(2, 2))
    old_scale = builder._detail_layers[0]["scale"]
    gesture(scale_handle, scale_end)
    assert builder._detail_layers[0]["scale"] > old_scale
    scaled = builder._detail_layers[0]["scale"]
    builder.undo()
    assert builder._detail_layers[0]["scale"] == old_scale
    builder.redo()
    assert builder._detail_layers[0]["scale"] == scaled

    rotate_handle = canvas.mapFromScene(canvas._detail_handles[1][1].pos())
    old_rotation = builder._detail_layers[0]["rotation"]
    handle_scene = canvas.mapToScene(rotate_handle)
    center_scene = canvas._detail_rect.center()
    rotate_end = canvas.mapFromScene(
        center_scene + QPointF(handle_scene.x() - center_scene.x() + 2,
                               handle_scene.y() - center_scene.y() + 2)
    )
    gesture(rotate_handle, rotate_end)
    assert builder._detail_layers[0]["rotation"] != old_rotation
    rotated = builder._detail_layers[0]["rotation"]
    builder.undo()
    assert builder._detail_layers[0]["rotation"] == old_rotation
    builder.redo()
    assert builder._detail_layers[0]["rotation"] == rotated


def test_mirrored_detail_copy_is_opposite_side_and_undoable(builder, tmp_path):
    builder._load_atlas(str(tmp_path / "base.png"), Image.new("RGBA", (6, 1), (0, 0, 0, 255)))
    detail = tmp_path / "detail.png"
    Image.new("RGBA", (2, 1), (255, 0, 0, 255)).save(detail)
    with Image.open(detail) as image:
        image.putpixel((1, 0), (0, 0, 255, 255))
        image.save(detail)
    import_image(builder, detail)
    click(builder, "Mirror Copy")

    assert len(builder._detail_layers) == 2
    assert builder._detail_layers[1]["x"] == 4
    assert builder._detail_layers[1]["name"].endswith("(mirror)")
    result = pixels(builder)
    np.testing.assert_array_equal(result[0, 0], (255, 0, 0, 255))
    np.testing.assert_array_equal(result[0, 1], (0, 0, 255, 255))
    np.testing.assert_array_equal(result[0, 4], (0, 0, 255, 255))
    np.testing.assert_array_equal(result[0, 5], (255, 0, 0, 255))
    builder.undo()
    assert len(builder._detail_layers) == 1
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), result)


def test_detail_custom_mirror_axis_is_undoable_and_restored(builder, tmp_path):
    builder._load_atlas(
        str(tmp_path / "base.png"), Image.new("RGBA", (12, 4), (0, 0, 0, 181))
    )
    detail = tmp_path / "detail.png"
    Image.new("RGBA", (2, 1), (255, 0, 0, 255)).save(detail)
    import_image(builder, detail)
    builder._detail_mirror_custom_axis.setChecked(True)
    builder._detail_mirror_axis.setValue(4.5)
    settings = builder._project_settings()
    click(builder, "Mirror Copy")
    assert builder._detail_layers[1]["x"] == 7
    builder.undo()
    assert len(builder._detail_layers) == 1
    builder.redo()
    assert builder._detail_layers[1]["x"] == 7
    assert np.asarray(builder._working_image)[0, 0, 3] == 181
    builder._detail_mirror_custom_axis.setChecked(False)
    builder._detail_mirror_axis.setValue(0)
    builder._restore_project_settings(settings)
    assert builder._detail_mirror_custom_axis.isChecked()
    assert builder._detail_mirror_axis.value() == 4.5


def test_detail_conforms_to_contour_mesh_and_roundtrips(builder, tmp_path):
    base_array = np.full((16, 16, 4), (50, 70, 90, 177), dtype=np.uint8)
    builder._load_atlas(str(tmp_path / "mesh-atlas.png"), Image.fromarray(base_array))
    builder._regions = [{
        "name": "triangle", "x": 2, "y": 2, "width": 12, "height": 12,
        "locked": False, "points": [[0, 0], [11, 0], [0, 11]],
    }, {
        "name": "protected", "x": 5, "y": 5, "width": 2, "height": 2,
        "locked": True,
    }]
    builder._selected = 0
    builder._reset_history()
    detail_path = tmp_path / "mesh-detail.png"
    detail_pixels = np.zeros((12, 12, 4), dtype=np.uint8)
    for y in range(12):
        for x in range(12):
            detail_pixels[y, x] = (x * 18, y * 18, 220, 255)
    Image.fromarray(detail_pixels).save(detail_path)
    import_image(builder, detail_path)
    mask_path = tmp_path / "mesh-mask.png"
    mask_pixels = np.zeros((12, 12), dtype=np.uint8)
    mask_pixels[:, :6] = 255
    Image.fromarray(mask_pixels).save(mask_path)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(mask_path), "")):
        click(builder, "Import Mask…")
    builder._detail_controls["x"].setValue(2)
    builder._detail_controls["y"].setValue(2)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_rows.setValue(2)
    builder._material_mesh_columns.setValue(2)
    builder._interior_sampling_edit.setChecked(True)
    builder._add_interior_material_handle(4, 4)
    click(builder, "Conform to Selected Region Mesh")
    conform = builder._detail_layers[0]["conform"]
    assert conform["region_index"] == 0
    assert conform["contour_points"] == []
    assert len(conform["interior_points"]) == 1

    identity = pixels(builder)
    assert tuple(identity[3, 3]) != tuple(base_array[3, 3])
    assert tuple(identity[14, 14]) == tuple(base_array[14, 14])
    assert tuple(identity[3, 10]) == tuple(base_array[3, 10])
    assert tuple(identity[5, 5]) == tuple(base_array[5, 5])
    np.testing.assert_array_equal(identity[:, :, 3], base_array[:, :, 3])

    edited_layer = builder._detail_layers[0]
    edited_layer["conform"]["contour_points"] = [[0, 0, .1, .1]]
    from src.ui.atlas_details import validate_layers
    validate_layers(builder._detail_layers)
    builder._detail_commit(0, "Test contour mapping override.")
    deformed = pixels(builder)
    assert not np.array_equal(identity, deformed)
    np.testing.assert_array_equal(deformed[:, :, 3], base_array[:, :, 3])
    builder.undo()
    assert builder._detail_layers[0]["conform"]["contour_points"] == []
    builder.redo()
    np.testing.assert_array_equal(pixels(builder), deformed)

    project = tmp_path / "mesh-project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._load_project(str(project))
    np.testing.assert_array_equal(pixels(builder), deformed)
    export_path = tmp_path / "conformed.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(export_path), "")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(export_path) as exported:
        np.testing.assert_array_equal(np.array(exported), deformed)

    builder._regions[0]["points"][0][0] = 1
    with pytest.raises(ValueError, match="region changed"):
        pixels(builder)
