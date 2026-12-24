from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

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
    dialog.mapping_box.setCurrentIndex(1)
    assert not dialog.variation_box.isEnabled()
    with patch(
        "src.ui.continuous_material_dialog.apply_continuous_material",
        wraps=apply_continuous_material,
    ) as apply:
        dialog.refresh_preview()
    assert apply.call_args.kwargs["variation"] == 0
    assert not apply.call_args.kwargs["repeat"]
    dialog.mapping_box.setCurrentIndex(0)
    assert dialog.variation_box.isEnabled()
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
