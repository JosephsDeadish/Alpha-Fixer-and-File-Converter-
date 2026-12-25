import json
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

from src.core.settings_manager import SettingsManager
from src.ui.atlas_details import render_details
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture
def builder(tmp_path):
    app = QApplication.instance() or QApplication([])
    with patch("src.core.settings_manager._settings_ini_path", return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = TextureAtlasBuilder(settings)
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    yield widget
    widget.close()
    sip.delete(widget)
    settings.sync()
    sip.delete(settings._qs)
    app.processEvents()


def click(builder, text):
    page = builder._inspector.widget(builder._inspector.count() - 1)
    next(button for button in page.findChildren(QPushButton) if button.text() == text).click()


def import_image(builder, path):
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName", return_value=(str(path), "")):
        click(builder, "Import…")


def pixels(builder):
    with render_details(builder._working_image, builder._regions, builder._detail_layers) as image:
        return np.array(image)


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
    builder._inspector.setCurrentIndex(builder._inspector.count() - 1)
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
    builder._autosave()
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
    with Image.open(exported) as image:
        np.testing.assert_array_equal(np.array(image), edited)


def test_bad_import_and_invalid_embedded_layer_do_not_replace_work(builder, tmp_path):
    builder._load_atlas(str(tmp_path / "base.png"), Image.new("RGBA", (4, 4), (1, 2, 3, 100)))
    good = tmp_path / "good.png"
    Image.new("RGBA", (2, 2), (200, 30, 20, 200)).save(good)
    import_image(builder, good)
    before = pixels(builder)
    project = tmp_path / "project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(project), "")):
        builder._save_project_dialog()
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
    validate_layers([legacy])
    assert legacy["mask_png"] == ""
    assert legacy["blend_mode"] == "normal"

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

    invalid = layer.copy()
    invalid["feather"] = 33
    with pytest.raises(ValueError, match="feather"):
        validate_layers([invalid])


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
    builder._load_project(str(project))
    assert builder._detail_layers[0]["match_color"] == [12, 34, 56]
    assert builder._detail_layers[0]["match_strength"] == 75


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
