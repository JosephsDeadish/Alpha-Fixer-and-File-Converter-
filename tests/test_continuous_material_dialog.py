from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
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
