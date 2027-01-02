from contextlib import contextmanager
from io import BytesIO
import json
import shutil
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QBoxLayout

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

def test_compact_large_font_populated_dialog_keeps_preview_accessible(app):
    widget = LinkedEdgeDialog()
    widget.setFont(QFont("Sans Serif", 16))
    with patch.object(widget, "_available_geometry", return_value=QRect(0, 0, 640, 480)):
        assert not widget.preview_button.isEnabled()
        load_pair(widget)
        widget.show()
        app.processEvents()
        assert widget.width() <= 640 and widget.height() <= 480
        assert widget._scroll_area.horizontalScrollBar().maximum() == 0
        assert widget._previews_layout.direction() == QBoxLayout.Direction.TopToBottom
        assert widget._scroll_area.verticalScrollBar().maximum() > 0
        assert widget.preview_button.isVisible() and widget.preview_button.isEnabled()
        assert widget.preview_labels["first"].accessibleName() != widget.preview_labels["second"].accessibleName()
        widget.preview_button.click()
        assert widget.save_buttons["first"].isEnabled()
        widget._scroll_area.ensureWidgetVisible(widget.save_buttons["first"])
        assert widget.save_buttons["first"].isVisible()
        widget.resize(1400, 800)
        app.processEvents()
        assert widget._previews_layout.direction() == QBoxLayout.Direction.LeftToRight
    widget.done(0)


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


def test_protected_anchor_preview_invalidates_stale_result(dialog):
    load_pair(dialog)
    mask = Image.new("L", (2, 2), 255)
    try:
        with patch("src.ui.linked_edge_dialog.Image.open", return_value=mask.copy()):
            dialog.load_mask("first", "protected", "protect.png")
        dialog.refresh_preview()
        assert dialog._results["second"].getpixel((0, 0)) == (120, 90, 70, 177)
        dialog.anchor_protected.setChecked(True)
        assert not dialog.save_buttons["second"].isEnabled()
        dialog.refresh_preview()
        assert dialog._results["first"].getpixel((1, 0)) == (20, 40, 60, 33)
        assert dialog._results["second"].getpixel((0, 0)) == (20, 40, 60, 177)
    finally:
        mask.close()


def test_protected_anchor_project_roundtrip_and_legacy_default(dialog):
    load_pair(dialog)
    dialog.anchor_protected.setChecked(True)

    class OpenBuffer(BytesIO):
        def close(self):
            pass

    @contextmanager
    def stage(_path, *, overwrite):
        yield "memory.json"

    output = OpenBuffer()
    with patch("src.ui.linked_edge_dialog.Path.is_file", return_value=True), \
         patch("src.ui.linked_edge_dialog.staged_output_path", stage), \
         patch("builtins.open", return_value=output):
        dialog.save_project("project.json")
    data = json.loads(output.getvalue())
    assert data["controls"]["anchor_protected"] is True

    def restore(document):
        with patch("builtins.open", return_value=BytesIO(json.dumps(document).encode())), \
             patch("src.ui.linked_edge_dialog.Image.open",
                   side_effect=lambda path: Image.new("RGBA", (2, 2))):
            dialog.load_project("project.json")

    dialog.anchor_protected.setChecked(False)
    restore(data)
    assert dialog.anchor_protected.isChecked()
    del data["controls"]["anchor_protected"]
    restore(data)
    assert not dialog.anchor_protected.isChecked()
    data["controls"]["anchor_protected"] = 1
    with pytest.raises(ValueError, match="protected anchor"):
        restore(data)
    assert not dialog.anchor_protected.isChecked()


def test_queued_horizontal_vertical_links_preview_together_with_protection(dialog):
    load_pair(dialog)
    dialog._images["second"].putpixel((0, 1), (100, 20, 40, 177))
    dialog._images["second"].putpixel((1, 0), (200, 100, 80, 177))

    protected = Image.new("L", (2, 2))
    protected.putpixel((0, 1), 255)
    try:
        with patch("src.ui.linked_edge_dialog.Image.open",
                   return_value=protected.copy()):
            dialog.load_mask("first", "protected", "protect.png")

        dialog.edge_boxes["first"].setCurrentText("right")
        dialog.edge_boxes["second"].setCurrentText("left")
        dialog.add_link_button.click()
        dialog.edge_boxes["first"].setCurrentText("bottom")
        dialog.edge_boxes["second"].setCurrentText("top")
        dialog.add_link_button.click()
        assert dialog.link_list.count() == 2

        # Select/editing a queued entry updates its saved definition, not just
        # the transient single-link controls.
        dialog.link_list.setCurrentRow(0)
        dialog.edge_boxes["first"].setCurrentText("top")
        dialog.update_link_button.click()
        assert "[top]" in dialog.link_list.item(0).text()
        dialog.edge_boxes["first"].setCurrentText("right")
        dialog.update_link_button.click()

        dialog.refresh_preview()
        # Both cross-axis links propose different targets at the shared corner;
        # batch correction averages them from the original snapshots.
        assert dialog._results["first"].getpixel((1, 1)) == (85, 50, 60, 33)
        assert dialog._results["first"].getpixel((0, 1)) == (20, 40, 60, 33)
        assert dialog._images["first"].getpixel((1, 1)) == (20, 40, 60, 33)
        assert all(dialog._results["first"].getpixel((x, y))[3] == 33
                   for x in range(2) for y in range(2))
        assert all(dialog._results["second"].getpixel((x, y))[3] == 177
                   for x in range(2) for y in range(2))
    finally:
        protected.close()


def test_unify_endpoints_preview_updates_all_connected_images(dialog):
    load_pair(dialog)
    dialog._images["second"].putpixel((0, 1), (100, 40, 60, 177))
    dialog._images["second"].putpixel((1, 0), (200, 40, 60, 177))
    dialog.edge_boxes["first"].setCurrentText("right")
    dialog.edge_boxes["second"].setCurrentText("left")
    dialog.add_link()
    dialog.edge_boxes["first"].setCurrentText("bottom")
    dialog.edge_boxes["second"].setCurrentText("top")
    dialog.add_link()
    dialog.unify_corners.setChecked(True)
    dialog.refresh_preview()
    assert dialog._results["first"].getpixel((1, 1)) == (107, 40, 60, 33)
    assert dialog._results["second"].getpixel((0, 1)) == (107, 40, 60, 177)
    assert dialog._results["second"].getpixel((1, 0)) == (107, 40, 60, 177)
    assert dialog._images["first"].getpixel((1, 1)) == (20, 40, 60, 33)
    dialog.unify_corners.setChecked(False)
    assert not dialog.save_buttons["first"].isEnabled()


def test_queue_supports_same_image_self_link_and_removal(dialog):
    load_pair(dialog)
    dialog._images["first"].putpixel((0, 0), (220, 40, 60, 33))
    dialog.link_image_boxes["second"].setCurrentIndex(
        dialog.link_image_boxes["second"].findData("first")
    )
    dialog.edge_boxes["first"].setCurrentText("right")
    dialog.edge_boxes["second"].setCurrentText("left")
    dialog.add_link_button.click()
    assert "first [right]" in dialog.link_list.item(0).text()
    assert "first [left]" in dialog.link_list.item(0).text()

    dialog.refresh_preview()
    assert dialog._results["first"].getpixel((0, 0)) == (120, 40, 60, 33)
    assert dialog._results["first"].getpixel((1, 0)) == (120, 40, 60, 33)

    dialog.remove_link_button.click()
    assert dialog.link_list.count() == 0
    dialog.link_image_boxes["second"].setCurrentIndex(
        dialog.link_image_boxes["second"].findData("second")
    )
    dialog.refresh_preview()
    assert dialog._results["first"].getpixel((0, 0)) == (220, 40, 60, 33)


def test_endpoint_region_limits_follow_selected_image(dialog):
    first = Image.new("RGBA", (4, 3), (10, 20, 30, 255))
    second = Image.new("RGBA", (1, 1), (40, 50, 60, 255))
    try:
        with patch("src.ui.linked_edge_dialog.Image.open",
                   side_effect=[first.copy(), second.copy()]):
            dialog.load_image("first", "wide.png")
            dialog.load_image("second", "small.png")
        dialog.link_image_boxes["second"].setCurrentIndex(
            dialog.link_image_boxes["second"].findData("first")
        )
        assert dialog.region_boxes["second"]["x"].maximum() == 3
        assert dialog.region_boxes["second"]["width"].maximum() == 4
        dialog.region_boxes["second"]["x"].setValue(3)
        assert dialog.region_boxes["second"]["width"].maximum() == 1
    finally:
        first.close()
        second.close()


def test_queued_alignment_and_color_match_options_reach_batch_api(dialog):
    load_pair(dialog)
    dialog.alignment_box.setCurrentIndex(dialog.alignment_box.findData("center"))
    dialog.offset_box.setValue(-1)
    dialog.wrap_alignment.setChecked(True)
    dialog.reverse_alignment.setChecked(True)
    dialog.color_tolerance_enabled.setChecked(True)
    dialog.color_tolerance_box.setValue(12.5)
    dialog.add_link_button.click()

    from src.core.linked_edge_correction import correct_linked_edges_batch
    with patch("src.ui.linked_edge_dialog.correct_linked_edges_batch",
               wraps=correct_linked_edges_batch) as batch:
        dialog.refresh_preview()

    link = batch.call_args.args[1][0]
    assert link.alignment == "center"
    assert link.offset == -1
    assert link.wrap is True
    assert link.reverse is True
    assert batch.call_args.kwargs["color_tolerance"] == 12.5


def test_queued_start_offset_wrap_and_color_tolerance_change_preview(dialog):
    first = Image.new("RGBA", (1, 3), (20, 40, 60, 33))
    second = Image.new("RGBA", (1, 2), (220, 140, 80, 177))
    second.putpixel((0, 1), (100, 40, 60, 177))
    try:
        with patch("src.ui.linked_edge_dialog.Image.open",
                   side_effect=[first.copy(), second.copy()]):
            dialog.load_image("first", "first.png")
            dialog.load_image("second", "second.png")

        dialog.alignment_box.setCurrentIndex(
            dialog.alignment_box.findData("start")
        )
        dialog.offset_box.setValue(1)
        dialog.color_tolerance_enabled.setChecked(True)
        dialog.color_tolerance_box.setValue(100)
        dialog.add_link_button.click()

        # A non-wrapped offset skips the third sample; the wrapped offset
        # reaches it. The threshold independently filters the high-difference
        # sample, while the near-color sample is corrected.
        dialog.refresh_preview()
        assert [dialog._results["first"].getpixel((0, y))[0]
                for y in range(3)] == [60, 20, 20]
        dialog.wrap_alignment.setChecked(True)
        dialog.update_link_button.click()
        dialog.refresh_preview()
        assert [dialog._results["first"].getpixel((0, y))[0]
                for y in range(3)] == [60, 20, 60]
        dialog.color_tolerance_box.setValue(50)
        dialog.refresh_preview()
        assert [dialog._results["first"].getpixel((0, y))[0]
                for y in range(3)] == [20, 20, 20]
    finally:
        first.close()
        second.close()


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


def project_assets(directory):
    directory.mkdir()
    for name, size, color in (("first.png", (4, 3), (10, 20, 30, 255)),
                              ("second.png", (3, 2), (100, 120, 140, 180))):
        image = Image.new("RGBA", size, color)
        image.save(directory / name)
        image.close()
    mask = Image.new("L", (4, 3), 127)
    mask.putpixel((0, 0), 0)
    mask.save(directory / "mask.png")
    mask.close()


def test_project_roundtrip_portable_queue_draft_masks_and_controls(dialog, tmp_path):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    dialog.load_mask("first", "shape", str(assets / "mask.png"))
    dialog.load_mask("first", "protected", str(assets / "mask.png"))
    dialog.region_boxes["first"]["x"].setValue(2)
    dialog.add_link()
    dialog.link_image_boxes["second"].setCurrentIndex(0)
    dialog.alignment_box.setCurrentIndex(dialog.alignment_box.findData("center"))
    dialog.offset_box.setValue(-2)
    dialog.wrap_alignment.setChecked(True)
    dialog.reverse_alignment.setChecked(True)
    dialog.add_link()
    dialog.link_list.setCurrentRow(0)
    dialog.edge_boxes["first"].setCurrentText("top")
    draft = dialog._draft_link()
    links = json.loads(json.dumps(dialog._link_queue))
    dialog.blend_width.setValue(3)
    dialog.strength.setValue(0.35)
    dialog.color_tolerance_box.setValue(43.2)
    dialog.color_tolerance_enabled.setChecked(True)
    dialog.unify_corners.setChecked(True)
    dialog.anchor_protected.setChecked(True)
    dialog.refresh_preview()
    expected = {slot: image.tobytes() for slot, image in dialog._results.items()}
    project = assets / "seams.json"
    dialog.save_project(str(project))
    data = json.loads(project.read_text())
    assert data["images"]["first"] == "first.png"
    assert data["masks"]["shape"]["first"] == "mask.png"
    relocated = tmp_path / "moved"
    shutil.move(str(assets), str(relocated))
    dialog.load_project(str(relocated / "seams.json"))
    assert dialog._link_queue == links
    assert dialog._draft_link() == draft
    assert dialog.link_list.currentRow() == 0
    assert dialog._masks["shape"]["first"].tobytes() == dialog._masks["protected"]["first"].tobytes()
    assert dialog.blend_width.value() == 3
    assert dialog.strength.value() == 0.35
    assert dialog.color_tolerance_enabled.isChecked()
    assert dialog.color_tolerance_box.value() == 43.2
    assert dialog.unify_corners.isChecked()
    assert dialog.anchor_protected.isChecked()
    assert not dialog._results
    dialog.refresh_preview()
    assert {slot: image.tobytes() for slot, image in dialog._results.items()} == expected


def test_legacy_project_defaults_corner_unification_off(dialog, tmp_path):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    project = assets / "seams.json"
    dialog.unify_corners.setChecked(True)
    dialog.anchor_protected.setChecked(True)
    dialog.save_project(str(project))
    data = json.loads(project.read_text())
    del data["controls"]["unify_corners"]
    del data["controls"]["anchor_protected"]
    project.write_text(json.dumps(data))
    dialog.unify_corners.setChecked(True)
    dialog.load_project(str(project))
    assert not dialog.unify_corners.isChecked()
    assert not dialog.anchor_protected.isChecked()
    data["controls"]["unify_corners"] = 1
    project.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="unify corners"):
        dialog.load_project(str(project))
    assert not dialog.unify_corners.isChecked()


@pytest.mark.parametrize("damage", ["missing", "mask_size", "region", "version",
                                    "bool_number", "duplicate", "oversize", "nan"])
def test_project_rejection_preserves_entire_workspace(dialog, tmp_path, damage):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    dialog.add_link()
    dialog.refresh_preview()
    project = assets / "seams.json"
    dialog.save_project(str(project))
    data = json.loads(project.read_text())
    if damage == "missing":
        data["images"]["second"] = "missing.png"
    elif damage == "mask_size":
        data["masks"]["shape"]["first"] = "second.png"
    elif damage == "region":
        data["links"][0]["first_region"]["width"] = 100
    elif damage == "version":
        data["version"] = 2
    elif damage == "bool_number":
        data["controls"]["blend_width"] = True
    elif damage == "duplicate":
        project.write_text('{"format":"a","format":"b"}')
    elif damage == "oversize":
        project.write_bytes(b" " * 2_000_001)
    elif damage == "nan":
        data["controls"]["strength"] = float("nan")
    if damage not in ("duplicate", "oversize"):
        project.write_text(json.dumps(data))
    original_images = dict(dialog._images)
    original_results = dict(dialog._results)
    original_links = list(dialog._link_queue)
    with pytest.raises((ValueError, OSError)):
        dialog.load_project(str(project))
    assert dialog._images == original_images
    assert dialog._results == original_results
    assert dialog._link_queue == original_links
    assert dialog.save_buttons["first"].isEnabled()
    assert dialog._results["first"].getpixel((0, 0))


def test_project_save_never_replaces_assets_or_existing_project(dialog, tmp_path):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    image_path = assets / "first.png"
    before = image_path.read_bytes()
    with pytest.raises(FileExistsError):
        dialog.save_project(str(image_path))
    assert image_path.read_bytes() == before
    project = assets / "project.json"
    dialog.save_project(str(project))
    before = project.read_bytes()
    with pytest.raises(FileExistsError):
        dialog.save_project(str(project))
    assert project.read_bytes() == before


def test_project_roundtrip_empty_queue_and_mask_clearing(dialog, tmp_path):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    dialog.load_mask("first", "shape", str(assets / "mask.png"))
    dialog.clear_mask("first", "shape")
    dialog.region_boxes["first"]["x"].setValue(3)
    dialog.edge_boxes["first"].setCurrentText("bottom")
    draft = dialog._draft_link()
    project = assets / "project.json"
    dialog.save_project(str(project))
    dialog.region_boxes["first"]["x"].setValue(0)
    dialog.load_project(str(project))
    assert dialog._draft_link() == draft
    assert not dialog._link_queue
    assert not dialog._masks["shape"]
    assert json.loads(project.read_text())["masks"]["shape"] == {}
    dialog.refresh_preview()


def test_project_restore_displays_both_original_images(dialog, tmp_path):
    assets = tmp_path / "source"
    project_assets(assets)
    dialog.load_image("first", str(assets / "first.png"))
    dialog.load_image("second", str(assets / "second.png"))
    project = assets / "project.json"
    dialog.save_project(str(project))
    dialog._release_images()

    with patch.object(dialog, "_show_image", wraps=dialog._show_image) as show:
        dialog.load_project(str(project))

    assert {call.args[0] for call in show.call_args_list} == {"first", "second"}
    for slot in ("first", "second"):
        pixmap = dialog.preview_labels[slot].pixmap()
        assert pixmap is not None and not pixmap.isNull()
    assert not dialog._results


def test_project_buttons_report_errors(dialog):
    with patch("src.ui.linked_edge_dialog.QFileDialog.getSaveFileName",
               return_value=("project.json", "")):
        with patch("src.ui.linked_edge_dialog.QMessageBox.warning") as warning:
            dialog.save_project_button.click()
            assert "Load both" in warning.call_args.args[2]
    with patch("src.ui.linked_edge_dialog.QFileDialog.getOpenFileName",
               return_value=("missing.json", "")):
        with patch("src.ui.linked_edge_dialog.QMessageBox.warning") as warning:
            dialog.load_project_button.click()
            assert warning.called
