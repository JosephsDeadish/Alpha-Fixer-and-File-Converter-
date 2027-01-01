from contextlib import contextmanager
from io import BytesIO
import json
import shutil
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox, QGroupBox, QScrollArea

from src.core.continuous_material import apply_continuous_material
from src.ui.continuous_material_dialog import ContinuousMaterialDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app):
    widget = ContinuousMaterialDialog()
    yield widget
    widget.done(0)
    app.processEvents()


def load_inputs(dialog):
    first = Image.new("RGBA", (3, 2), (255, 255, 255, 71))
    second = Image.new("RGBA", (3, 2), (255, 255, 255, 139))
    material = Image.new("RGB", (2, 1))
    material.putpixel((0, 0), (220, 30, 20))
    material.putpixel((1, 0), (20, 180, 60))
    try:
        with patch(
            "src.ui.continuous_material_dialog.Image.open",
            side_effect=[first.copy(), second.copy(), material.copy()],
        ):
            dialog.load_source("first", "first.png")
            dialog.load_source("second", "second.png")
            dialog.load_material("wood.png")
    finally:
        first.close()
        second.close()
        material.close()


def test_preview_uses_regions_origins_preserves_alpha_and_invalidates(dialog):
    load_inputs(dialog)
    dialog.origin_x["first"].setValue(-2)
    dialog.origin_x["second"].setValue(1)
    dialog.region_x["first"].setValue(1)
    dialog.region_width["first"].setValue(2)
    dialog.refresh_preview()

    expected = apply_continuous_material(
        dialog._images,
        {
            "first": [{"x": 1, "y": 0, "width": 2, "height": 2}],
            "second": [{"x": 0, "y": 0, "width": 3, "height": 2}],
        },
        dialog._material,
        origins={"first": (-2, 0), "second": (1, 0)},
    )
    try:
        for slot in ("first", "second"):
            assert dialog._results[slot].size == dialog._images[slot].size
            assert dialog._results[slot].tobytes() == expected[slot].tobytes()
            assert np.array_equal(
                np.asarray(dialog._results[slot])[:, :, 3],
                np.asarray(dialog._images[slot])[:, :, 3],
            )
            assert dialog.save_buttons[slot].isEnabled()
        assert dialog._results["first"].getpixel((0, 0)) == dialog._images["first"].getpixel((0, 0))
        assert dialog._images["first"].getpixel((1, 0)) == (255, 255, 255, 71)
        dialog.offset_x.setValue(1)
        assert not dialog.save_buttons["first"].isEnabled()
        with pytest.raises(ValueError, match="Preview"):
            dialog.save_copy("first", "stale.png")
    finally:
        for image in expected.values():
            image.close()


def test_narrow_dialog_sections_and_accessible_region_controls(dialog, app):
    dialog.resize(520, 620)
    dialog.show()
    app.processEvents()

    scroll = dialog.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    assert not scroll.horizontalScrollBar().isVisible(), (
        scroll.viewport().width(),
        scroll.widget().minimumSizeHint().width(),
        [(group.objectName(), group.minimumSizeHint().width())
         for group in scroll.widget().findChildren(QGroupBox)],
    )
    assert dialog.origin_x["first"].accessibleName() == "First shared origin X"
    assert dialog.region_width["second"].accessibleName() == "Second region width"
    assert (
        dialog.clear_mask_buttons["region"]["first"].accessibleName()
        == "Clear first source silhouette mask"
    )
    assert (
        dialog.clear_mask_buttons["protected"]["second"].accessibleName()
        == "Clear second source protected mask"
    )
    assert dialog.findChild(QGroupBox, "first_source_group") is not None
    assert dialog.findChild(QGroupBox, "shared_material_group") is not None
    assert dialog.findChild(QGroupBox, "mapping_group") is not None
    assert dialog.findChild(QGroupBox, "surface_options_group") is not None
    assert dialog.minimumWidth() <= 520


def test_fit_mode_control_routes_choice_to_mapping(dialog):
    load_inputs(dialog)
    assert dialog.fit_mode_box.accessibleName() == "Non-repeating material fit mode"
    assert not dialog.fit_mode_box.isEnabled()
    dialog.mapping_box.setCurrentIndex(1)
    dialog.fit_mode_box.setCurrentIndex(dialog.fit_mode_box.findData("stretch"))
    assert dialog.fit_mode_box.isEnabled()
    with patch(
        "src.ui.continuous_material_dialog.apply_continuous_material",
        wraps=apply_continuous_material,
    ) as apply_mapping:
        dialog.refresh_preview()
    assert apply_mapping.call_args.kwargs["fit_mode"] == "stretch"
    assert all(image.size == (3, 2) for image in dialog._results.values())
    assert all(
        np.array_equal(
            np.asarray(dialog._results[slot])[:, :, 3],
            np.asarray(dialog._images[slot])[:, :, 3],
        )
        for slot in dialog._SLOTS
    )
    dialog.mapping_box.setCurrentIndex(0)
    assert not dialog.fit_mode_box.isEnabled()


def test_save_copy_is_png_only_atomic_and_does_not_replace(dialog):
    load_inputs(dialog)
    dialog.refresh_preview()
    with pytest.raises(ValueError, match="png"):
        dialog.save_copy("first", "mapped.jpg")

    calls = []
    output = BytesIO()

    @contextmanager
    def stage(path, *, overwrite):
        calls.append((str(path), overwrite))
        yield output

    with patch("src.ui.continuous_material_dialog.staged_output_path", stage):
        dialog.save_copy("first", "mapped.png")
    assert calls == [("mapped.png", False)]
    output.seek(0)
    with Image.open(output) as saved:
        assert saved.format == "PNG"
        assert saved.size == (3, 2)
        assert saved.getpixel((0, 0))[3] == 71
    output.close()

    with patch(
        "src.ui.continuous_material_dialog.staged_output_path",
        side_effect=FileExistsError("destination exists"),
    ):
        with pytest.raises(FileExistsError, match="exists"):
            dialog.save_copy("first", "first.png")


def test_dialog_reports_missing_inputs_and_rejects_invalid_region(dialog):
    with patch("src.ui.continuous_material_dialog.QMessageBox.warning") as warning:
        dialog._preview_clicked()
        assert "Load both" in warning.call_args.args[2]
    load_inputs(dialog)
    dialog.region_x["first"].setValue(2)
    dialog.region_width["first"].setValue(3)
    with patch("src.ui.continuous_material_dialog.QMessageBox.warning") as warning:
        dialog._preview_clicked()
        assert "outside" in warning.call_args.args[2]
        assert not dialog.save_buttons["first"].isEnabled()


def test_loading_failure_leaves_previous_source_unchanged(dialog):
    load_inputs(dialog)
    before = dialog._images["first"].tobytes()
    with patch(
        "src.ui.continuous_material_dialog.Image.open",
        side_effect=OSError("bad file"),
    ):
        with pytest.raises(OSError, match="bad file"):
            dialog.load_source("first", "broken.png")
    assert dialog._images["first"].tobytes() == before
    assert dialog._paths["first"] == "first.png"


def test_source_load_preserves_raw_dimensions_for_exif_oriented_jpeg(dialog):
    tagged = Image.new("RGB", (3, 2), (80, 120, 160))
    encoded = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    tagged.save(encoded, format="JPEG", exif=exif)
    tagged.close()
    jpeg_bytes = encoded.getvalue()
    pillow_open = Image.open

    with patch(
        "src.ui.continuous_material_dialog.Image.open",
        side_effect=lambda _path: pillow_open(BytesIO(jpeg_bytes)),
    ):
        dialog.load_source("first", "tagged.jpg")

    assert dialog._images["first"].size == (3, 2)


def test_window_close_releases_source_material_and_preview_images(dialog, app):
    load_inputs(dialog)
    dialog.refresh_preview()
    owned_images = [
        *dialog._images.values(),
        dialog._material,
        *dialog._results.values(),
    ]

    dialog.close()
    app.processEvents()

    assert dialog._images == {}
    assert dialog._material is None
    assert dialog._results == {}
    for image in owned_images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))


def test_shared_mapping_controls_apply_to_both_originals_and_saved_copy(dialog):
    load_inputs(dialog)
    originals = {slot: image.tobytes() for slot, image in dialog._images.items()}
    dialog.shading_box.setChecked(False)
    dialog.mirror_x.setChecked(True)
    dialog.mirror_y.setChecked(True)
    dialog.variation_box.setValue(0.7)
    dialog.direction_box.setValue(30)
    dialog.repeat_x_box.setValue(3)
    dialog.repeat_y_box.setValue(2)
    dialog.bend_x.setValue(0.4)
    dialog.bend_y.setValue(-0.2)
    dialog.origin_x["second"].setValue(3)
    dialog.refresh_preview()

    expected = apply_continuous_material(
        dialog._images,
        {slot: [{"x": 0, "y": 0, "width": 3, "height": 2}]
         for slot in ("first", "second")},
        dialog._material,
        origins={"first": (0, 0), "second": (3, 0)},
        preserve_shading=False, mirror=(True, True), variation=0.7,
        direction=30, bend=(0.4, -0.2),
        repeat_x=3, repeat_y=2,
    )
    try:
        for slot in ("first", "second"):
            assert dialog._results[slot].tobytes() == expected[slot].tobytes()
            assert dialog._images[slot].tobytes() == originals[slot]
            assert dialog._results[slot].size == dialog._images[slot].size
            with dialog._results[slot].getchannel("A") as result_alpha:
                with dialog._images[slot].getchannel("A") as source_alpha:
                    assert result_alpha.tobytes() == source_alpha.tobytes()
        output = BytesIO()

        @contextmanager
        def stage(path, *, overwrite):
            assert not overwrite
            yield output

        with patch("src.ui.continuous_material_dialog.staged_output_path", stage):
            dialog.save_copy("second", "mapped.png")
        output.seek(0)
        with Image.open(output) as saved:
            assert saved.tobytes() == expected["second"].tobytes()
        output.close()
    finally:
        for image in expected.values():
            image.close()


def test_fit_temporarily_disables_variation_without_losing_value(dialog):
    load_inputs(dialog)
    dialog.variation_box.setValue(0.6)
    dialog.repeat_x_box.setValue(3)
    dialog.repeat_y_box.setValue(2)
    dialog.mapping_box.setCurrentIndex(1)
    assert not dialog.variation_box.isEnabled()
    assert not dialog.repeat_x_box.isEnabled()
    assert not dialog.repeat_y_box.isEnabled()
    with patch(
        "src.ui.continuous_material_dialog.apply_continuous_material",
        wraps=apply_continuous_material,
    ) as apply:
        dialog.refresh_preview()
    assert apply.call_args.kwargs["variation"] == 0
    assert not apply.call_args.kwargs["repeat"]
    assert (apply.call_args.kwargs["repeat_x"], apply.call_args.kwargs["repeat_y"]) == (3, 2)
    dialog.mapping_box.setCurrentIndex(0)
    assert dialog.variation_box.isEnabled()
    assert dialog.repeat_x_box.isEnabled()
    assert dialog.repeat_y_box.isEnabled()
    assert dialog.variation_box.value() == 0.6


def test_live_preview_debounces_changes_and_never_saves_stale_results(dialog):
    load_inputs(dialog)
    with patch(
        "src.ui.continuous_material_dialog.apply_continuous_material",
        wraps=apply_continuous_material,
    ) as apply:
        dialog.offset_x.setValue(1)
        dialog.offset_x.setValue(2)
        dialog.mirror_x.setChecked(True)
        assert not dialog.save_buttons["first"].isEnabled()
        QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
        assert apply.call_count == 1
        assert apply.call_args.kwargs["offset"] == (2, 0)
        assert dialog.save_buttons["first"].isEnabled()
        dialog.bend_x.setValue(0.5)
        assert not dialog.save_buttons["first"].isEnabled()
        with pytest.raises(ValueError, match="Preview"):
            dialog.save_copy("first", "stale.png")
        dialog.refresh_preview()
        QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
        assert apply.call_count == 2


def test_live_preview_errors_recover_without_modal_and_timer_stops_on_close(dialog):
    load_inputs(dialog)
    dialog.region_x["first"].setValue(2)
    with patch("src.ui.continuous_material_dialog.QMessageBox.warning") as warning:
        QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
        warning.assert_not_called()
    assert "outside" in dialog.preview_status.text()
    assert not dialog.save_buttons["first"].isEnabled()
    dialog.region_width["first"].setValue(1)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert dialog.save_buttons["first"].isEnabled()
    dialog.offset_x.setValue(1)
    assert dialog._preview_timer.isActive()
    dialog.close()
    assert not dialog._preview_timer.isActive()


def test_live_preview_can_be_disabled_and_reenabled(dialog):
    load_inputs(dialog)
    dialog.live_preview_box.setChecked(False)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert not dialog._results
    dialog.refresh_preview()
    dialog.offset_y.setValue(1)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert not dialog._results
    dialog.live_preview_box.setChecked(True)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert dialog.save_buttons["first"].isEnabled()


def test_live_preview_reloads_from_original_after_settings_change(dialog):
    load_inputs(dialog)
    dialog.shading_box.setChecked(False)
    dialog.opacity_box.setValue(0.5)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    first_result = dialog._results["first"].tobytes()
    dialog.offset_x.setValue(1)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    dialog.offset_x.setValue(0)
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert dialog._results["first"].tobytes() == first_result
    assert dialog._images["first"].getpixel((0, 0)) == (255, 255, 255, 71)


def test_foliage_masks_and_protection_across_real_texture_copies(dialog, tmp_path):
    source_paths = {}
    source_pixels = {}
    for slot, alpha in (("first", 91), ("second", 173)):
        path = tmp_path / f"{slot}_foliage.png"
        with Image.new("RGBA", (4, 4), (240, 240, 240, alpha)) as image:
            image.putpixel((0, 0), (40, 50, 60, 0))
            image.save(path)
            source_pixels[slot] = image.tobytes()
        source_paths[slot] = path
        dialog.load_source(slot, str(path))

    material_path = tmp_path / "wood.png"
    with Image.new("RGB", (3, 1)) as material:
        material.putdata([(200, 30, 20), (20, 190, 40), (30, 60, 210)])
        material.save(material_path)
    dialog.load_material(str(material_path))
    dialog.shading_box.setChecked(False)
    dialog.origin_x["second"].setValue(4)
    dialog.region_x["first"].setValue(1)
    dialog.region_width["first"].setValue(3)

    for slot in ("first", "second"):
        silhouette_path = tmp_path / f"{slot}_silhouette.png"
        protected_path = tmp_path / f"{slot}_protected.png"
        with Image.new("L", (4, 4), 255) as mask:
            mask.putpixel((2, 1), 0)  # hole inside the silhouette
            mask.putpixel((3, 3), 0)
            mask.save(silhouette_path)
        with Image.new("L", (4, 4), 0) as mask:
            mask.putpixel((1, 2), 1)  # any nonzero value is protected
            mask.save(protected_path)
        with patch(
            "src.ui.continuous_material_dialog.QFileDialog.getOpenFileName",
            return_value=(str(silhouette_path), ""),
        ):
            dialog._choose_mask(slot, "region")
        dialog.load_mask(slot, "protected", str(protected_path))

    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert all(dialog.save_buttons[slot].isEnabled() for slot in source_paths)
    for slot, origin in (("first", 0), ("second", 4)):
        result = dialog._results[slot]
        with Image.open(source_paths[slot]) as original:
            for y in range(4):
                for x in range(4):
                    pixel = result.getpixel((x, y))
                    before = original.getpixel((x, y))
                    excluded = ((x, y) in ((0, 0), (2, 1), (3, 3), (1, 2))
                                or (slot == "first" and x == 0))
                    if excluded:
                        assert pixel == before
                    else:
                        assert pixel[:3] == [(200, 30, 20), (20, 190, 40),
                                             (30, 60, 210)][(origin + x) % 3]
                        assert pixel[3] == before[3]
            assert original.tobytes() == source_pixels[slot]
        destination = tmp_path / f"{slot}_mapped.png"
        dialog.save_copy(slot, str(destination))
        with Image.open(destination) as saved:
            assert saved.tobytes() == result.tobytes()
        with pytest.raises(FileExistsError):
            dialog.save_copy(slot, str(destination))

    dialog.clear_mask_buttons["region"]["first"].click()
    assert not dialog.save_buttons["first"].isEnabled()
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert dialog._results["first"].getpixel((2, 1))[:3] == (30, 60, 210)
    assert dialog._results["first"].getpixel((1, 2)) == (240, 240, 240, 91)
    dialog.clear_mask_buttons["protected"]["first"].click()
    QTest.qWait(dialog._PREVIEW_DELAY_MS + 100)
    assert dialog._results["first"].getpixel((1, 2))[:3] == (20, 190, 40)


def test_mask_load_failure_replacement_and_resource_lifetime(dialog, tmp_path):
    load_inputs(dialog)
    mask_path = tmp_path / "mask.png"
    with Image.new("L", (3, 2), 255) as image:
        image.save(mask_path)
    dialog.load_mask("first", "region", str(mask_path))
    dialog.load_mask("first", "protected", str(mask_path))
    dialog.refresh_preview()
    region_mask = dialog._region_masks["first"]
    protected_mask = dialog._protected_masks["first"]
    bad_path = tmp_path / "bad.png"
    with Image.new("L", (1, 1), 255) as image:
        image.save(bad_path)
    with pytest.raises(ValueError, match="dimensions"):
        dialog.load_mask("first", "region", str(bad_path))
    assert dialog._region_masks["first"] is region_mask
    assert dialog.save_buttons["first"].isEnabled()
    with patch("src.ui.continuous_material_dialog.QFileDialog.getOpenFileName",
               return_value=(str(bad_path), "")):
        with patch("src.ui.continuous_material_dialog.QMessageBox.warning") as warning:
            dialog._choose_mask("first", "protected")
    assert "dimensions" in warning.call_args.args[2]
    assert dialog._protected_masks["first"] is protected_mask

    with patch("src.ui.continuous_material_dialog.Image.open",
               return_value=Image.new("RGBA", (3, 2))):
        dialog.load_source("first", "replacement.png")
    assert "first" not in dialog._region_masks
    assert "first" not in dialog._protected_masks
    assert not dialog.clear_mask_buttons["region"]["first"].isEnabled()
    for mask in (region_mask, protected_mask):
        with pytest.raises(ValueError, match="closed"):
            mask.getpixel((0, 0))

    dialog.load_mask("second", "region", str(mask_path))
    mask = dialog._region_masks["second"]
    dialog.close()
    with pytest.raises(ValueError, match="closed"):
        mask.getpixel((0, 0))


def test_empty_silhouette_and_invalid_region_recover(dialog, tmp_path):
    load_inputs(dialog)
    path = tmp_path / "empty.png"
    with Image.new("L", (3, 2), 0) as image:
        image.save(path)
    dialog.load_mask("first", "region", str(path))
    dialog.refresh_preview()
    assert dialog._results["first"].tobytes() == dialog._images["first"].tobytes()
    dialog.region_x["first"].setValue(2)
    with pytest.raises(ValueError, match="outside"):
        dialog.refresh_preview()
    assert not dialog.save_buttons["first"].isEnabled()
    dialog.region_width["first"].setValue(1)
    dialog.refresh_preview()
    assert dialog.save_buttons["first"].isEnabled()


def test_mask_is_source_aligned_and_uses_grayscale_not_alpha(dialog, tmp_path):
    load_inputs(dialog)
    dialog.shading_box.setChecked(False)
    path = tmp_path / "silhouette.png"
    with Image.new("RGBA", (3, 2), (0, 0, 0, 255)) as image:
        image.putpixel((1, 0), (1, 1, 1, 0))
        image.putpixel((2, 1), (255, 255, 255, 0))
        image.save(path)
    dialog.load_mask("first", "region", str(path))
    dialog.region_x["first"].setValue(1)
    dialog.region_width["first"].setValue(2)
    dialog.refresh_preview()
    result = dialog._results["first"]
    assert result.getpixel((1, 0))[:3] == (20, 180, 60)
    assert result.getpixel((2, 1))[:3] == (220, 30, 20)
    assert result.getpixel((2, 0)) == dialog._images["first"].getpixel((2, 0))
    assert result.getpixel((0, 0)) == dialog._images["first"].getpixel((0, 0))


def real_project(dialog, directory):
    directory.mkdir(exist_ok=True)
    for slot, alpha in (("first", 71), ("second", 139)):
        path = directory / f"{slot}.png"
        with Image.new("RGBA", (4, 3), (190, 210, 230, alpha)) as image:
            image.putpixel((0, 0), (30, 40, 50, 0))
            image.save(path)
        dialog.load_source(slot, str(path))
        for kind in ("region", "protected"):
            path = directory / f"{slot}_{kind}.png"
            with Image.new("RGBA", (4, 3), (0, 0, 0, 255)) as mask:
                if kind == "region":
                    mask.putpixel((1, 1), (255, 255, 255, 0))
                    mask.putpixel((2, 1), (1, 1, 1, 0))
                else:
                    mask.putpixel((2, 1), (255, 255, 255, 0))
                mask.save(path)
            dialog.load_mask(slot, kind, str(path))
    path = directory / "material.png"
    with Image.new("RGBA", (2, 2), (210, 35, 60, 128)) as material:
        material.putpixel((1, 0), (30, 200, 90, 255))
        material.save(path)
    dialog.load_material(str(path))
    dialog.live_preview_box.setChecked(False)
    dialog.origin_x["first"].setValue(-3)
    dialog.origin_y["first"].setValue(-2)
    dialog.origin_x["second"].setValue(1)
    dialog.origin_y["second"].setValue(2)
    dialog.region_x["first"].setValue(1)
    dialog.region_y["first"].setValue(1)
    dialog.region_width["first"].setValue(3)
    dialog.region_height["first"].setValue(2)
    values = {
        "scale": 1.25, "rotation": -23.5, "offset_x": -2, "offset_y": 3,
        "opacity": 0.75, "variation": 0.65, "direction": 12.5,
        "bend_x": 0.2, "bend_y": -0.3, "repeat_x": 3, "repeat_y": 2,
        "fit_mode": "cover",
        "preserve_shading": False,
        "mirror_x": True, "mirror_y": True,
    }
    for name, control in dialog._project_controls().items():
        if name in ("preserve_shading", "mirror_x", "mirror_y"):
            control.setChecked(values[name])
        elif isinstance(control, QComboBox):
            control.setCurrentIndex(control.findData(values[name]))
        else:
            control.setValue(values[name])
    return directory / "project.json"


@pytest.mark.parametrize(
    ("mapping", "fit_mode"),
    [(0, "cover"), (1, "cover"), (1, "contain"), (1, "stretch")],
)
def test_project_roundtrip_portable_masks_controls_and_alpha(
    dialog, tmp_path, mapping, fit_mode
):
    original_dir = tmp_path / "original"
    project = real_project(dialog, original_dir)
    dialog.mapping_box.setCurrentIndex(mapping)
    dialog.fit_mode_box.setCurrentIndex(dialog.fit_mode_box.findData(fit_mode))
    if fit_mode == "contain":
        for control in (dialog.rotation_box, dialog.offset_x, dialog.offset_y,
                        dialog.direction_box, dialog.bend_x, dialog.bend_y):
            control.setValue(0)
    dialog.refresh_preview()
    expected = {slot: image.tobytes() for slot, image in dialog._results.items()}
    originals = {slot: image.tobytes() for slot, image in dialog._images.items()}
    before_assets = {path.name: path.read_bytes() for path in original_dir.iterdir()}
    with patch("src.ui.continuous_material_dialog.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        dialog.save_project_button.click()
    data = json.loads(project.read_text())
    assert data["schema"] == "formatomancer.continuous-material"
    assert data["version"] == 1
    assert data["sources"]["first"]["path"] == "first.png"
    assert data["sources"]["first"]["masks"]["region"] == "first_region.png"
    assert data["material"] == "material.png"
    assert data["controls"]["repeat_x"] == 3
    assert data["controls"]["repeat_y"] == 2
    assert data["controls"]["fit_mode"] == fit_mode
    assert not data["live_preview"]
    for name, content in before_assets.items():
        assert (original_dir / name).read_bytes() == content

    moved = tmp_path / "moved"
    shutil.copytree(original_dir, moved)
    shutil.rmtree(original_dir)
    dialog.clear_mask("first", "region")
    dialog.opacity_box.setValue(0)
    old_images = [*dialog._images.values(), dialog._material]
    with patch("src.ui.continuous_material_dialog.QFileDialog.getOpenFileName",
               return_value=(str(moved / "project.json"), "")):
        dialog.load_project_button.click()
    assert not dialog._preview_timer.isActive()
    assert not dialog.live_preview_box.isChecked()
    assert dialog.variation_box.isEnabled() == (mapping == 0)
    assert dialog.fit_mode_box.currentData() == fit_mode
    resaved = moved / "resaved.json"
    dialog.save_project(str(resaved))
    assert json.loads(resaved.read_text()) == data
    for image in old_images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))
    for slot in dialog._SLOTS:
        assert dialog._results[slot].tobytes() == expected[slot]
        assert dialog._images[slot].tobytes() == originals[slot]
        assert dialog._results[slot].getpixel((2, 1)) == dialog._images[slot].getpixel((2, 1))
        assert np.array_equal(np.asarray(dialog._results[slot])[:, :, 3],
                              np.asarray(dialog._images[slot])[:, :, 3])
        output = moved / f"{slot}_mapped.png"
        dialog.save_copy(slot, str(output))
        with Image.open(output) as image:
            assert image.tobytes() == expected[slot]


@pytest.mark.parametrize(("name", "value"), [
    ("rotation", 10), ("direction", 10),
    ("offset_x", 1), ("offset_y", -1),
    ("bend_x", 0.1), ("bend_y", -0.1),
])
def test_contain_project_rejects_unsupported_transforms_on_save_and_load(
    dialog, tmp_path, name, value
):
    project = real_project(dialog, tmp_path / "assets")
    dialog.mapping_box.setCurrentIndex(1)
    dialog.fit_mode_box.setCurrentIndex(dialog.fit_mode_box.findData("contain"))
    for control in (dialog.rotation_box, dialog.direction_box, dialog.offset_x,
                    dialog.offset_y, dialog.bend_x, dialog.bend_y):
        control.setValue(0)
    dialog.save_project(str(project))
    dialog.refresh_preview()
    before = project.read_bytes()
    results = dict(dialog._results)

    data = json.loads(before)
    data["controls"][name] = value
    invalid_project = project.with_name("invalid.json")
    invalid_project.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="contain fit does not support"):
        dialog.load_project(str(invalid_project))
    assert dialog._results == results
    assert dialog.fit_mode_box.currentData() == "contain"
    assert all(button.isEnabled() for button in dialog.save_buttons.values())

    dialog._project_controls()[name].setValue(value)
    new_project = project.with_name("new.json")
    with pytest.raises(ValueError, match="contain fit does not support"):
        dialog.save_project(str(new_project))
    assert not new_project.exists()
    assert project.read_bytes() == before


@pytest.mark.parametrize(("rotation", "direction"), [(15, -15), (360, 0)])
def test_contain_project_accepts_identity_net_rotation(dialog, tmp_path, rotation, direction):
    project = real_project(dialog, tmp_path / "assets")
    dialog.mapping_box.setCurrentIndex(1)
    dialog.fit_mode_box.setCurrentIndex(dialog.fit_mode_box.findData("contain"))
    for control in (dialog.offset_x, dialog.offset_y, dialog.bend_x, dialog.bend_y):
        control.setValue(0)
    dialog.rotation_box.setValue(rotation)
    dialog.direction_box.setValue(direction)
    dialog.save_project(str(project))
    dialog.load_project(str(project))
    assert dialog.rotation_box.value() == rotation
    assert dialog.direction_box.value() == direction
    assert all(button.isEnabled() for button in dialog.save_buttons.values())


@pytest.mark.parametrize("asset,damage,message", [
    ("first.png", "missing", "first source"),
    ("second.png", "corrupt", "second source"),
    ("material.png", "missing", "material"),
    ("first_region.png", "corrupt", "first region mask"),
    ("second_protected.png", "dimensions", "dimensions"),
])
def test_project_bad_assets_do_not_change_usable_dialog(dialog, tmp_path, asset, damage, message):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    dialog.refresh_preview()
    old_images = dict(dialog._images)
    old_results = dict(dialog._results)
    old_masks = dict(dialog._protected_masks)
    paths = dict(dialog._paths)
    status = dialog.preview_status.text()
    asset_path = project.parent / asset
    if damage == "missing":
        asset_path.unlink()
    elif damage == "corrupt":
        asset_path.write_bytes(b"not an image")
    else:
        with Image.new("L", (1, 1), 255) as image:
            image.save(asset_path)
    with pytest.raises(ValueError, match=message):
        dialog.load_project(str(project))
    assert dialog._images == old_images
    assert dialog._results == old_results
    assert dialog._protected_masks == old_masks
    assert dialog._paths == paths
    assert dialog.preview_status.text() == status
    assert dialog.opacity_box.value() == 0.75
    assert dialog.region_x["first"].value() == 1
    assert all(button.isEnabled() for button in dialog.save_buttons.values())
    for image in (*old_images.values(), *old_results.values(), *old_masks.values()):
        image.getpixel((0, 0))


@pytest.mark.parametrize("field,value,message", [
    ("version", 2, "version"),
    ("version", True, "version"),
    ("schema", "atlas", "Not a continuous"),
    ("controls.scale", 0, "scale"),
    ("controls.opacity", float("nan"), "opacity"),
    ("controls.direction", float("inf"), "direction"),
    ("controls.rotation", 0.001, "decimal"),
    ("controls.offset_x", True, "offset_x"),
    ("controls.repeat_x", 0, "repeat_x"),
    ("controls.repeat_y", 33, "repeat_y"),
    ("controls.mirror_y", 1, "mirror_y"),
    ("controls.mapping", "unknown", "mapping"),
    ("sources.first.region", [1, 1, 4, 3], "outside"),
    ("sources.second.origin", [1_000_001, 0], "origin"),
    ("sources.first.masks.region", 12, "reference"),
    ("live_preview", "true", "live_preview"),
])
def test_project_invalid_schema_and_geometry_are_transactional(dialog, tmp_path, field, value, message):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    data = json.loads(project.read_text())
    target = data
    keys = field.split(".")
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    project.write_text(json.dumps(data))
    dialog.refresh_preview()
    results = dict(dialog._results)
    with pytest.raises(ValueError, match=message):
        dialog.load_project(str(project))
    assert dialog._results == results
    assert dialog.opacity_box.value() == 0.75
    assert dialog.save_buttons["first"].isEnabled()


def test_project_v1_optional_defaults_and_unmasked_backward_compatibility(dialog, tmp_path):
    project = real_project(dialog, tmp_path / "assets")
    dialog.repeat_x_box.setValue(1)
    dialog.repeat_y_box.setValue(1)
    for slot in dialog._SLOTS:
        for kind in ("region", "protected"):
            dialog.clear_mask(slot, kind)
    dialog.save_project(str(project))
    dialog.refresh_preview()
    expected = {slot: image.tobytes() for slot, image in dialog._results.items()}
    data = json.loads(project.read_text())
    del data["live_preview"]
    for source in data["sources"].values():
        del source["masks"]
    del data["controls"]["repeat_x"]
    del data["controls"]["repeat_y"]
    project.write_text(json.dumps(data))
    dialog.load_project(str(project))
    assert dialog.live_preview_box.isChecked()
    assert not dialog._region_masks
    assert not dialog._protected_masks
    assert dialog.repeat_x_box.value() == dialog.repeat_y_box.value() == 1
    assert not dialog.clear_mask_buttons["region"]["first"].isEnabled()
    assert {slot: image.tobytes() for slot, image in dialog._results.items()} == expected


def test_project_save_never_clobbers_and_cleans_atomic_failure(dialog, tmp_path):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    before = project.read_bytes()
    with pytest.raises(FileExistsError):
        dialog.save_project(str(project))
    assert project.read_bytes() == before
    source = project.parent / "first.png"
    with pytest.raises(ValueError, match="json"):
        dialog.save_project(str(source))
    alias = project.parent / "source_alias.json"
    alias.symlink_to(source)
    pixels = source.read_bytes()
    with pytest.raises(FileExistsError):
        dialog.save_project(str(alias))
    assert source.read_bytes() == pixels
    output = project.parent / "failed.json"
    with patch("src.core.atomic_output._publish_noreplace", side_effect=OSError("disk failure")):
        with pytest.raises(OSError, match="disk failure"):
            dialog.save_project(str(output))
    assert not output.exists()
    assert not list(project.parent.glob(".alpha_fixer_save_*"))


@pytest.mark.parametrize("payload,message", [
    (b"{", "JSON"),
    (b'{"schema": 1, "schema": 2}', "Duplicate"),
    (b"\xff", "JSON"),
    (b"[" * 2000 + b"]" * 2000, "JSON|project fields"),
    (b" " * (64 * 1024 + 1), "byte limit"),
])
def test_project_bad_json_is_bounded_and_preserves_pending_preview(dialog, tmp_path, payload, message):
    load_inputs(dialog)
    dialog.refresh_preview()
    dialog.offset_x.setValue(2)
    assert dialog._preview_timer.isActive()
    path = tmp_path / "bad.json"
    path.write_bytes(payload)
    with pytest.raises(ValueError, match=message):
        dialog.load_project(str(path))
    assert dialog._preview_timer.isActive()
    assert dialog.offset_x.value() == 2
    assert dialog._paths["first"] == "first.png"
    with patch("src.ui.continuous_material_dialog.QFileDialog.getOpenFileName",
               return_value=(str(path), "")):
        with patch("src.ui.continuous_material_dialog.QMessageBox.warning") as warning:
            dialog.load_project_button.click()
    assert "Cannot load project" == warning.call_args.args[1]


def test_project_load_enforces_renderer_and_source_budgets_before_adoption(dialog, tmp_path):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    dialog.refresh_preview()
    old_results = dict(dialog._results)
    with patch("src.ui.continuous_material_dialog.MAX_TOTAL_SOURCE_PIXELS", 20):
        with pytest.raises(ValueError, match="total pixel"):
            dialog.load_project(str(project))
    assert dialog._results == old_results
    with patch("src.ui.continuous_material_dialog.apply_continuous_material",
               side_effect=ValueError("sample complexity budget exceeded")):
        with pytest.raises(ValueError, match="complexity"):
            dialog.load_project(str(project))
    assert dialog._results == old_results


def test_project_failed_staging_releases_assets_without_closing_current_images(dialog, tmp_path):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    dialog.refresh_preview()
    current = [*dialog._images.values(), dialog._material, *dialog._results.values()]
    staged_images = []
    load_rgba = ContinuousMaterialDialog._load_rgba

    def record_image(path):
        image = load_rgba(path)
        staged_images.append(image)
        return image

    with patch.object(ContinuousMaterialDialog, "_load_rgba", side_effect=record_image):
        with patch("src.ui.continuous_material_dialog.apply_continuous_material",
                   side_effect=MemoryError("not enough memory")):
            with pytest.raises(MemoryError, match="memory"):
                dialog.load_project(str(project))
    assert len(staged_images) == 3
    for image in staged_images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))
    for image in current:
        image.getpixel((0, 0))


def test_project_unexpected_adoption_failure_rolls_back_widgets_and_owned_state(dialog, tmp_path):
    project = real_project(dialog, tmp_path / "assets")
    dialog.save_project(str(project))
    dialog.mapping_box.setCurrentIndex(1)
    dialog.opacity_box.setValue(0.2)
    dialog.clear_mask("first", "region")
    dialog.refresh_preview()
    old_images = dict(dialog._images)
    old_results = dict(dialog._results)
    old_paths = dict(dialog._paths)
    old_status = dialog.preview_status.text()
    old_pixmap = dialog.preview_labels["first"].pixmap().cacheKey()
    with patch.object(dialog, "_update_mapping_controls", side_effect=MemoryError("UI failure")):
        with pytest.raises(MemoryError, match="UI failure"):
            dialog.load_project(str(project))
    assert dialog._images == old_images
    assert dialog._results == old_results
    assert dialog._paths == old_paths
    assert dialog.opacity_box.value() == 0.2
    assert dialog.mapping_box.currentIndex() == 1
    assert not dialog.variation_box.isEnabled()
    assert not dialog.clear_mask_buttons["region"]["first"].isEnabled()
    assert dialog.preview_status.text() == old_status
    assert dialog.preview_labels["first"].pixmap().cacheKey() == old_pixmap
    for image in (*old_images.values(), *old_results.values()):
        image.getpixel((0, 0))
