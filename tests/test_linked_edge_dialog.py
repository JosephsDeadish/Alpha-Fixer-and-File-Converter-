from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from src.ui.linked_edge_dialog import LinkedEdgeDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app):
    widget = LinkedEdgeDialog()
    yield widget
    widget.done(0)
    app.processEvents()


def load_pair(dialog):
    first = Image.new("RGBA", (2, 2), (20, 40, 60, 33))
    second = Image.new("RGBA", (2, 2), (220, 140, 80, 177))
    try:
        with patch("src.ui.linked_edge_dialog.Image.open", side_effect=[first.copy(), second.copy()]):
            dialog.load_image("first", "first.png")
            dialog.load_image("second", "second.png")
    finally:
        first.close()
        second.close()


def test_preview_controls_alpha_and_stale_preview(dialog):
    load_pair(dialog)
    dialog.edge_boxes["first"].setCurrentText("top")
    dialog.edge_boxes["second"].setCurrentText("top")
    dialog.refresh_preview()
    assert dialog._results["first"].getpixel((0, 0)) == (120, 90, 70, 33)
    assert dialog._results["second"].getpixel((0, 0)) == (120, 90, 70, 177)
    assert dialog._images["first"].getpixel((0, 0)) == (20, 40, 60, 33)
    assert dialog.save_buttons["first"].isEnabled()
    dialog.strength.setValue(0.5)
    assert not dialog.save_buttons["first"].isEnabled()
    with pytest.raises(ValueError, match="Preview"):
        dialog.save_copy("first", "copy.png")
    dialog.refresh_preview()
    assert dialog._results["first"].getpixel((0, 0)) == (70, 65, 65, 33)


def test_region_mask_interactions_and_original_preview(dialog):
    load_pair(dialog)
    dialog.region_boxes["first"]["x"].setValue(1)
    assert dialog.region_boxes["first"]["width"].value() == 1
    shape = Image.new("L", (2, 2))
    shape.putpixel((1, 0), 255)
    protection = Image.new("L", (2, 2))
    protection.putpixel((1, 0), 255)
    try:
        with patch("src.ui.linked_edge_dialog.Image.open",
                   side_effect=[shape.copy(), protection.copy()]):
            dialog.load_mask("first", "shape", "shape.png")
            dialog.load_mask("first", "protected", "protect.png")
        dialog.refresh_preview()
        assert dialog._results["first"].tobytes() == dialog._images["first"].tobytes()
        assert dialog._results["second"].getpixel((0, 0)) == (120, 90, 70, 177)
        assert dialog._results["second"].getpixel((0, 1)) == (220, 140, 80, 177)
        dialog.clear_mask("first", "protected")
        assert not dialog.save_buttons["first"].isEnabled()
        dialog.refresh_preview()
        assert dialog._results["first"].getpixel((1, 0)) == (120, 90, 70, 33)
        dialog.region_boxes["first"]["y"].setValue(1)
        assert not dialog.save_buttons["first"].isEnabled()
        assert not dialog._results
    finally:
        shape.close()
        protection.close()


def test_invalid_mask_does_not_discard_preview(dialog):
    load_pair(dialog)
    dialog.refresh_preview()
    mask = Image.new("L", (1, 1))
    try:
        with patch("src.ui.linked_edge_dialog.Image.open", return_value=mask.copy()):
            with pytest.raises(ValueError, match="dimensions"):
                dialog.load_mask("first", "shape", "wrong.png")
        assert dialog.save_buttons["first"].isEnabled()
    finally:
        mask.close()


def test_preview_button_and_option_changes(dialog):
    load_pair(dialog)
    dialog.preview_button.click()
    assert dialog.save_buttons["first"].isEnabled()
    dialog.reverse_alignment.click()
    assert not dialog.save_buttons["first"].isEnabled()
    dialog.preview_button.click()
    assert dialog.save_buttons["second"].isEnabled()


def test_load_keeps_raw_orientation_and_dimensions_of_exif_jpeg(dialog):
    source = Image.new("RGB", (2, 3))
    source.putdata([
        (255, 0, 0), (0, 255, 0),
        (0, 0, 255), (255, 255, 0),
        (0, 255, 255), (255, 0, 255),
    ])
    exif = Image.Exif()
    exif[274] = 6
    encoded = BytesIO()
    source.save(encoded, format="JPEG", exif=exif, quality=100, subsampling=0)
    source.close()
    data = encoded.getvalue()
    encoded.close()
    open_image = Image.open
    with Image.open(BytesIO(data)) as original:
        expected = original.convert("RGBA")
        try:
            with patch("src.ui.linked_edge_dialog.Image.open",
                       side_effect=lambda _path: open_image(BytesIO(data))):
                dialog.load_image("first", "oriented.jpg")
            loaded = dialog._images["first"]
            assert loaded.size == (2, 3)
            assert loaded.tobytes() == expected.tobytes()
        finally:
            expected.close()


def test_save_is_png_only_and_atomic_no_overwrite(dialog):
    load_pair(dialog)
    dialog.refresh_preview()
    with pytest.raises(ValueError, match="png"):
        dialog.save_copy("first", "copy.jpg")
    calls = []
    output = BytesIO()

    @contextmanager
    def stage(path, *, overwrite):
        calls.append((str(path), overwrite))
        yield output

    with patch("src.ui.linked_edge_dialog.staged_output_path", stage):
        dialog.save_copy("first", "copy.png")
    assert calls == [("copy.png", False)]
    output.seek(0)
    with Image.open(output) as saved:
        assert saved.format == "PNG"
        assert saved.getpixel((1, 0)) == (120, 90, 70, 33)
    output.close()
    with patch("src.ui.linked_edge_dialog.staged_output_path", side_effect=FileExistsError("exists")):
        with pytest.raises(FileExistsError, match="exists"):
            dialog.save_copy("first", "first.png")


def test_ui_displays_errors_for_missing_inputs_and_load_failures(dialog):
    with patch("src.ui.linked_edge_dialog.QMessageBox.warning") as warning:
        dialog._preview_clicked()
        assert "Load both" in warning.call_args.args[2]
    with patch("src.ui.linked_edge_dialog.QFileDialog.getOpenFileName", return_value=("bad", "")):
        with patch("src.ui.linked_edge_dialog.Image.open", side_effect=OSError("bad file")):
            with patch("src.ui.linked_edge_dialog.QMessageBox.warning") as warning:
                dialog._choose_image("first")
                assert "bad file" in warning.call_args.args[2]


@pytest.mark.parametrize("method", ["close", "reject", "done"])
def test_close_paths_release_all_images_idempotently(dialog, app, method):
    load_pair(dialog)
    dialog.refresh_preview()
    images = list(dialog._images.values()) + list(dialog._results.values())
    dialog.show()
    app.processEvents()
    with patch.object(dialog, "_show_image") as show_image:
        if method == "done":
            dialog.done(0)
        else:
            getattr(dialog, method)()
        dialog.done(0)
        dialog.close()
        show_image.assert_not_called()
    assert not dialog._images and not dialog._results and not dialog._paths
    assert all(not button.isEnabled() for button in dialog.save_buttons.values())
    for image in images:
        with pytest.raises(ValueError, match="closed image"):
            image.getpixel((0, 0))
