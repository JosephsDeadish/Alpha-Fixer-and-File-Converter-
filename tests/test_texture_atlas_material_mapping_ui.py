import math
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageOps
import pytest
from tests.test_texture_atlas_ui import _wait_for_project_save
from PyQt6 import sip
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.texture_atlas import apply_material, load_project, save_project
from src.ui.texture_atlas_builder import TextureAtlasBuilder


def _wait_for_material_preview(builder):
    for _ in range(500):
        if (not builder._material_preview_timer.isActive()
                and not builder._material_workers
                and builder._material_pending is None
                and builder._preview_kind == "material"
                and builder._preview_image is not None):
            return
        QTest.qWait(10)
    pytest.fail(f"Timed out waiting for material preview: {builder._status.text()}")


@pytest.fixture
def builder(tmp_path):
    app = QApplication.instance() or QApplication([])
    widget = TextureAtlasBuilder()
    widget._recovery_path = tmp_path / "recovery.json"
    widget._load_atlas(str(tmp_path / "atlas.png"), Image.new("RGBA", (12, 12), (90, 90, 90, 130)))
    widget._add_region_from_polygon({
        "x": 1, "y": 1, "width": 10, "height": 10,
        "points": [[0, 0], [9, 0], [0, 9]],
    })
    widget._material = Image.new("RGBA", (2, 2), (240, 20, 40, 255))
    widget._inspector.setCurrentIndex(1)
    apply = widget._apply_material

    def apply_and_wait():
        apply()
        for _ in range(500):
            if not widget._material_workers:
                break
            QTest.qWait(10)

    widget._apply_material = apply_and_wait
    yield widget
    widget._autosave_timer.stop()
    widget.close()
    _wait_for_project_save(widget)
    for _ in range(500):
        if not widget._material_workers:
            break
        QTest.qWait(10)
    sip.delete(widget)
    app.processEvents()


def test_preview_is_temporary_masked_and_apply_is_undoable(builder):
    original = builder._working_image.tobytes()
    history = builder._history_index
    assert builder._material_shading.isChecked()
    builder._material_shading.setChecked(False)
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history
    assert builder._preview_image.getpixel((2, 2)) == (240, 20, 40, 130)
    assert builder._preview_image.getpixel((9, 9)) == (90, 90, 90, 130)
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    assert builder._preview_image is None
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_apply_closes_untracked_previous_atlas_after_history_copy(builder):
    previous = builder._working_image
    original = previous.tobytes()

    builder._apply_material()

    with pytest.raises(ValueError, match="closed"):
        previous.getpixel((0, 0))
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_controls_pass_mapping_parameters_and_persist(builder):
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("perspective"))
    builder._material_custom_points.setChecked(True)
    builder._material_points[1][0].setValue(8)
    builder._material_direction.setValue(30)
    builder._material_rotation.setValue(-10)
    builder._material_scale.setValue(2)
    builder._material_offset_x.setValue(3)
    builder._material_repeat_x.setValue(3)
    builder._material_repeat_y.setValue(2)
    builder._material_variation.setValue(0.6)
    builder._autosave_timer.stop()
    builder._material_neutralize_shading.setChecked(True)
    assert builder._autosave_timer.isActive()
    builder._material_repeat.setChecked(False)
    builder._material_mirror_x.setChecked(True)
    with patch("src.ui.texture_atlas_builder.apply_material", wraps=apply_material) as render:
        QTest.qWait(150)
    kwargs = render.call_args.kwargs
    assert kwargs["mapping"] == "perspective"
    assert kwargs["perspective_points"] == ((0, 0), (8, 0), (9, 9), (0, 9))
    assert (kwargs["direction"], kwargs["rotation"], kwargs["scale"], kwargs["offset"]) == (30, -10, 2, (3, 0))
    assert kwargs["repeat"] is False
    assert kwargs["neutralize_material_shading"] is True
    assert (kwargs["repeat_x"], kwargs["repeat_y"]) == (3, 2)
    assert kwargs["variation"] == 0
    assert not builder._material_variation.isEnabled()
    assert kwargs["mirror"] == (True, False)
    settings = builder._project_settings()
    assert settings["material_neutralize_shading"] is True
    builder._material_mapping.setCurrentIndex(0)
    builder._material_mirror_x.setChecked(False)
    builder._material_neutralize_shading.setChecked(False)
    builder._restore_project_settings(settings)
    assert builder._material_neutralize_shading.isChecked()
    assert builder._material_mapping.currentData() == "perspective"
    assert builder._material_mirror_x.isChecked()
    assert builder._material_points[1][0].value() == 8
    assert builder._material_variation.value() == 0.6
    assert (builder._material_repeat_x.value(), builder._material_repeat_y.value()) == (3, 2)
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("radial"))
    assert not builder._material_points[0][0].isEnabled()
    with patch("src.ui.texture_atlas_builder.apply_material", wraps=apply_material) as render:
        QTest.qWait(150)
    assert render.call_args.kwargs["mapping"] == "radial"
    assert render.call_args.kwargs["perspective_points"] is None
    builder._material_repeat.setChecked(True)
    with patch("src.ui.texture_atlas_builder.apply_material", wraps=apply_material) as render:
        QTest.qWait(150)
    assert render.call_args.kwargs["variation"] == 0.6


def test_fold_guided_clothing_preview_apply_and_project_roundtrip(builder, tmp_path):
    pixels = np.empty((12, 12, 4), dtype=np.uint8)
    pixels[:, :, :3] = (110, 85, 55)
    pixels[:, :, 3] = np.arange(144, dtype=np.uint8).reshape(12, 12) + 80
    image = Image.fromarray(pixels, "RGBA")
    builder._load_atlas(str(tmp_path / "coat.png"), image)
    builder._add_region_from_polygon({
        "name": "Coat", "x": 1, "y": 1, "width": 10, "height": 10,
        "points": [[0, 0], [9, 0], [9, 9], [0, 9]],
    })
    builder._regions.append({
        "name": "Protected trim", "x": 4, "y": 4, "width": 2, "height": 2,
        "locked": True,
    })
    builder._selected = 0
    builder._refresh_region_list()
    builder._reset_history()
    builder._material = Image.new("RGBA", (4, 4), (220, 30, 20, 255))
    before = builder._working_image.copy()
    before_bytes = before.tobytes()

    builder._add_fold_guide()
    guides = builder._regions[0]["fold_guides"]
    assert len(guides) == 1
    builder._fit_fabric_to_fold_guides()
    QTest.qWait(180)
    assert builder._material_mapping.currentData() == "silhouette_mesh"
    assert builder._material_mesh_custom.isChecked()
    assert builder._preview_kind == "material"
    assert builder._working_image.tobytes() == before_bytes

    from src.core.texture_atlas import load_project, save_project

    project_path = tmp_path / "coat.atlas.json"
    save_project(
        project_path, builder._source_path, builder._working_image.size,
        builder._regions, builder._project_settings(), builder._working_image,
    )
    saved = load_project(project_path)
    assert saved["regions"][0]["fold_guides"] == guides

    locked_before = before.crop((4, 4, 6, 6)).tobytes()
    alpha_before = before.getchannel("A").tobytes()
    builder._apply_material()
    assert builder._working_image.crop((4, 4, 6, 6)).tobytes() == locked_before
    assert builder._working_image.getchannel("A").tobytes() == alpha_before
    builder.undo()
    assert builder._working_image.tobytes() == before_bytes
    before.close()
    image.close()


def test_free_interior_handles_are_interactive_persistent_and_undoable(builder):
    region = {
        "name": "square", "x": 1, "y": 1, "width": 10, "height": 10,
        "points": [[0, 0], [9, 0], [9, 9], [0, 9]],
    }
    builder._regions = [region]
    builder._selected = 0
    builder._reset_history()
    builder._refresh_region_list()
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._interior_sampling_edit.setChecked(True)
    builder.show()
    QTest.qWait(150)

    click = builder._canvas.mapFromScene(QPointF(5.5, 5.5))
    QTest.mouseClick(builder._canvas.viewport(), Qt.MouseButton.LeftButton, pos=click)
    record = builder._interior_sampling_record()
    assert record is not None and len(record["handles"]) == 1, (
        builder._status.text(), click, builder._canvas._free_material_handle_edit,
        builder._preview_kind,
    )
    assert record["handles"][0]["point"] == pytest.approx([4.5, 4.5], abs=0.1)
    assert builder._canvas._free_material_handle_edit
    assert builder._canvas._silhouette_triangle_item is not None

    initial_point = list(record["handles"][0]["point"])
    builder._move_interior_material_handle(0, 0, 0)
    assert record["handles"][0]["point"] == initial_point
    assert "last valid mapping retained" in builder._status.text()
    builder._move_interior_material_handle(0, 4.5, 4.5)
    builder._finish_interior_material_drag(0, True)
    assert record["handles"][0]["point"] == [4.5, 4.5]
    builder.undo()
    assert builder._interior_sampling_record()["handles"][0]["point"] == pytest.approx(
        [4.5, 4.5], abs=0.1
    )
    builder.redo()
    assert builder._interior_sampling_record()["handles"][0]["point"] == [4.5, 4.5]

    builder._interior_sampling_influence.setValue(40)
    assert builder._interior_sampling_record()["handles"][0]["influence"] == pytest.approx(40)
    builder._interior_sampling_pin.setChecked(True)
    pinned_point = builder._interior_sampling_record()["handles"][0]["point"]
    builder._move_interior_material_handle(0, 5, 5)
    assert builder._interior_sampling_record()["handles"][0]["point"] == pinned_point

    settings = builder._project_settings()
    assert settings["material_interior_sampling"][0]["handles"][0]["pinned"]
    builder._interior_sampling_records = []
    builder._restore_project_settings(settings)
    restored = builder._interior_sampling_record()["handles"][0]
    assert restored["point"] == pinned_point
    assert restored["pinned"]
    assert restored["influence"] == pytest.approx(40)

    builder._btn_delete_interior_sampling.click()
    assert builder._interior_sampling_record() is None
    builder.undo()
    assert builder._interior_sampling_record()["handles"][0]["point"] == pinned_point
    builder._btn_reset_interior_sampling.click()
    assert builder._interior_sampling_record() is None


def test_free_interior_handles_roundtrip_through_material_presets(builder):
    builder._regions = [{
        "name": "square", "x": 1, "y": 1, "width": 10, "height": 10,
        "points": [[0, 0], [9, 0], [9, 9], [0, 9]],
    }]
    builder._selected = 0
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._interior_sampling_edit.setChecked(True)
    builder._add_interior_material_handle(4, 3)
    with patch(
        "src.ui.texture_atlas_builder.QInputDialog.getText",
        return_value=("Handled mesh", True),
    ):
        builder._save_material_preset()
    saved = builder._material_preset_combo.currentData()["settings"]
    assert saved["material_interior_handles"][0][:2] == pytest.approx([4 / 9, 3 / 9])

    builder._interior_sampling_records = []
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("planar"))
    builder._material_opacity.setValue(62)
    builder._push_history()
    builder._apply_material_preset()
    handle = builder._interior_sampling_record()["handles"][0]
    assert handle["point"] == pytest.approx([4, 3])
    assert handle["uv"] == pytest.approx(saved["material_interior_handles"][0][2:4])
    assert builder._material_mapping.currentData() == "silhouette_mesh"
    builder.undo()
    assert builder._material_mapping.currentData() == "planar"
    assert builder._material_opacity.value() == 62
    assert builder._interior_sampling_record() is None
    builder.redo()
    assert builder._interior_sampling_record()["handles"][0]["point"] == pytest.approx([4, 3])

    empty_settings = dict(saved)
    empty_settings["material_interior_handles"] = []
    builder._material_presets.append({"name": "No handles", "settings": empty_settings})
    builder._refresh_material_preset_list()
    builder._material_preset_combo.setCurrentIndex(
        builder._material_preset_combo.findText("No handles")
    )
    builder._apply_material_preset()
    assert builder._interior_sampling_record() is None
    builder.undo()
    assert builder._interior_sampling_record()["handles"][0]["point"] == pytest.approx([4, 3])
    settings_without_handles = dict(saved)
    settings_without_handles.pop("material_interior_handles")
    builder._material_presets.append({
        "name": "Unspecified handles",
        "settings": settings_without_handles,
    })
    builder._refresh_material_preset_list()
    builder._material_preset_combo.setCurrentIndex(
        builder._material_preset_combo.findText("Unspecified handles")
    )
    builder._apply_material_preset()
    assert builder._interior_sampling_record()["handles"][0]["point"] == pytest.approx([4, 3])


def test_failed_preset_handle_restore_rolls_back_settings_and_history(builder):
    builder._material_opacity.setValue(64)
    original_settings = builder._material_history_snapshot()
    history_index = builder._history_index
    history_length = len(builder._history)
    settings = builder._project_settings()
    settings["material_opacity"] = 19
    builder._material_presets.append({
        "name": "Invalid staged handle restore",
        "settings": settings,
    })
    builder._refresh_material_preset_list()
    builder._material_preset_combo.setCurrentIndex(
        builder._material_preset_combo.findText("Invalid staged handle restore")
    )
    with patch.object(
            builder, "_restore_preset_interior_handles",
            side_effect=ValueError("injected handle restoration failure")):
        assert not builder._apply_material_preset()

    assert builder._material_opacity.value() == 64
    assert builder._material_history_snapshot() == original_settings
    assert builder._history_index == history_index
    assert len(builder._history) == history_length
    assert "was not applied" in builder._status.text()


def test_radial_material_controls_preview_apply_and_restore(builder, tmp_path):
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("radial")
    )
    assert builder._material_radial_center_x.isEnabled()
    builder._material_radial_center_x.setValue(28)
    builder._material_radial_center_y.setValue(63)
    builder._material_radial_radius.setValue(145)
    builder._material_radial_aspect.setValue(180)
    builder._material_radial_seam_width.setValue(3)
    with patch("src.ui.texture_atlas_builder.apply_material", wraps=apply_material) as render:
        QTest.qWait(150)
    arguments = render.call_args.kwargs
    assert arguments["radial_center"] == (0.28, 0.63)
    assert arguments["radial_radius"] == 1.45
    assert arguments["radial_aspect"] == 1.8
    assert arguments["radial_seam_width"] == 3
    assert builder._preview_kind == "material"

    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()

    settings = builder._project_settings()
    path = tmp_path / "radial-material.json"
    save_project(
        path, "atlas.png", builder._working_image.size, builder._regions,
        settings, builder._working_image,
    )
    builder._material_radial_center_x.setValue(50)
    builder._restore_project_settings(load_project(path)["settings"])
    assert builder._material_radial_center_x.value() == 28
    assert builder._material_radial_center_y.value() == 63
    assert builder._material_radial_radius.value() == 145
    assert builder._material_radial_aspect.value() == 180
    assert builder._material_radial_seam_width.value() == 3

    builder._restore_project_settings({})
    assert builder._material_radial_center_x.value() == 50
    assert builder._material_radial_center_y.value() == 50
    assert builder._material_radial_radius.value() == 100
    assert builder._material_radial_aspect.value() == 100
    assert builder._material_radial_seam_width.value() == 4
    assert not builder._material_radial_center_x.isEnabled()


def test_auto_alignment_suggests_editable_direction_and_keeps_value_for_ambiguous_shape(builder):
    builder._material_direction.setValue(20)
    with patch(
        "src.ui.texture_atlas_builder.suggest_material_direction",
        return_value=-35,
    ) as suggest:
        builder._btn_align_material.click()
    suggest.assert_called_once_with(builder._regions[builder._selected])
    assert builder._material_direction.value() == -35
    assert "Adjust it as needed" in builder._status.text()

    with patch(
        "src.ui.texture_atlas_builder.suggest_material_direction",
        return_value=None,
    ):
        builder._btn_align_material.click()
    assert builder._material_direction.value() == -35
    assert "unchanged" in builder._status.text()


def test_suggested_flow_handles_are_editable_and_undoable(builder):
    original = builder._working_image.tobytes()
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_scope.setCurrentIndex(
        builder._material_scope.findData("selected")
    )
    before = builder._history_index

    builder._btn_suggest_flow_handles.click()

    record = builder._interior_sampling_record()
    assert record is not None
    assert len(record["handles"]) >= 1
    assert builder._interior_sampling_edit.isChecked()
    assert builder._canvas._free_material_handle_edit
    assert builder._history_index == before + 1
    assert "editable flow handle" in builder._status.text()
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    assert builder._working_image.tobytes() == original
    builder.undo()
    assert builder._interior_sampling_record() is None
    builder.redo()
    assert len(builder._interior_sampling_record()["handles"]) >= 1


def test_auto_curved_flow_preview_apply_history_and_settings(builder, tmp_path):
    image = Image.new("RGBA", (26, 40), (120, 110, 100, 145))
    builder._load_atlas(str(tmp_path / "curved.png"), image)
    runs = [
        [y, 4 + round(5 * math.sin(math.pi * y / 39)),
         15 + round(5 * math.sin(math.pi * y / 39))]
        for y in range(40)
    ]
    builder._regions = [
        {
            "name": "curved", "x": 0, "y": 0, "width": 26, "height": 40,
            "mask_runs": runs,
        },
        {"name": "protected", "x": 11, "y": 20, "width": 2, "height": 2, "locked": True},
    ]
    builder._selected = 0
    builder._reset_history()
    builder._refresh_region_list()
    builder._material.close()
    builder._material = Image.new("RGBA", (8, 8))
    for y in range(8):
        for x in range(8):
            builder._material.putpixel((x, y), (x * 30, y * 30, 50, 255))
    builder._material_shading.setChecked(False)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    _wait_for_material_preview(builder)
    original = builder._working_image.tobytes()
    original_alpha = builder._working_image.getchannel("A").tobytes()
    outside_pixel = builder._working_image.getpixel((0, 0))
    protected_pixel = builder._working_image.getpixel((11, 20))
    before_preview = builder._preview_image.tobytes()
    before_history = builder._history_index

    builder._btn_auto_curved_flow.click()
    _wait_for_material_preview(builder)

    record = builder._interior_sampling_record()
    assert record is not None, builder._status.text()
    handles = record["handles"]
    assert len(handles) == 5
    assert any(abs(h["uv"][0] - h["point"][0] / 25) > .01 for h in handles)
    assert builder._history_index == before_history + 1
    assert builder._working_image.tobytes() == original
    assert builder._preview_image.tobytes() != before_preview
    settings = builder._project_settings()
    assert settings["material_interior_sampling"][0]["handles"] == handles
    project = tmp_path / "curved.atlas.json"
    save_project(
        project, "curved.png", builder._working_image.size,
        builder._regions, settings, builder._working_image,
    )
    builder.undo()
    assert builder._interior_sampling_record() is None
    builder.redo()
    assert builder._interior_sampling_record()["handles"] == handles
    builder._interior_sampling_records = []
    builder._restore_project_settings(load_project(project)["settings"])
    assert builder._interior_sampling_record()["handles"] == handles
    builder._apply_material()
    assert builder._working_image.getchannel("A").tobytes() == original_alpha
    assert builder._working_image.getpixel((0, 0)) == outside_pixel
    assert builder._working_image.getpixel((11, 20)) == protected_pixel
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_auto_curved_flow_rejects_existing_or_invalid_handles_without_changes(builder):
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    history = builder._history_index
    with patch(
        "src.ui.texture_atlas_builder.suggest_curved_material_flow",
        return_value=[(3, 3, 0, 0), (4, 4, -1, 0), (5, 5, 0, 0)],
    ), patch.object(builder, "_validate_interior_handles", side_effect=ValueError("fold")):
        builder._btn_auto_curved_flow.click()
    assert builder._history_index == history
    assert builder._interior_sampling_record() is None
    assert "unchanged" in builder._status.text()


def test_planar_bend_preview_apply_undo_and_project_roundtrip(builder, tmp_path):
    builder._material.close()
    builder._material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 60, y * 60, 10))
    builder._material_shading.setChecked(False)
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    baseline = builder._preview_image.tobytes()
    history = builder._history_index
    builder._material_bend_x.setValue(30)
    builder._material_bend_y.setValue(-20)
    QTest.qWait(150)
    assert builder._preview_image.tobytes() != baseline
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original
    builder.redo()
    assert builder._working_image.tobytes() == expected
    builder.redo()
    assert builder._working_image.tobytes() == expected

    path = tmp_path / "bend.json"
    save_project(path, "atlas.png", builder._working_image.size, builder._regions,
                 builder._project_settings(), builder._working_image)
    builder._material_bend_x.setValue(0)
    builder._material_bend_y.setValue(0)
    builder._restore_project_settings(load_project(path)["settings"])
    assert builder._material_bend_x.value() == 30
    assert builder._material_bend_y.value() == -20
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("radial"))
    assert not builder._material_bend_x.isEnabled()
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    builder._restore_project_settings({})
    assert builder._material_bend_x.value() == 0
    assert builder._material_bend_y.value() == 0
    builder._restore_project_settings({"material_bend_x": True, "material_bend_y": float("nan")})
    assert builder._material_bend_x.value() == builder._material_bend_y.value() == 0


def test_variation_restores_legacy_default_and_bounds(builder):
    assert builder._material_variation.value() == 0
    builder._material_variation.setValue(0.7)
    builder._restore_project_settings({})
    assert builder._material_variation.value() == 0
    builder._restore_project_settings({"material_variation": float("nan")})
    assert builder._material_variation.value() == 0
    builder._restore_project_settings({"material_variation": 5})
    assert builder._material_variation.value() == 1
    builder._restore_project_settings({"material_variation": -1})
    assert builder._material_variation.value() == 0
    builder._material_variation.setValue(0.5)
    builder._restore_project_settings({"material_variation": True})
    assert builder._material_variation.value() == 0


def test_preview_clears_for_locked_region_and_does_not_replace_tiling(builder):
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    builder._region_locked.setChecked(True)
    QTest.qWait(150)
    assert builder._preview_image is None
    builder._region_locked.setChecked(False)
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    builder._inspector.setCurrentIndex(3)
    builder._show_tiling_preview()
    builder._material_scale.setValue(2)
    QTest.qWait(150)
    assert builder._preview_kind == "tiling"
    builder._restore_atlas_view()
    assert builder._preview_image is None


def test_invalid_perspective_clears_preview_without_changing_atlas(builder):
    original = builder._working_image.tobytes()
    QTest.qWait(150)
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("perspective"))
    builder._material_custom_points.setChecked(True)
    for point in builder._material_points:
        for control in point:
            control.setValue(0)
    QTest.qWait(150)
    assert builder._preview_image is None
    assert builder._working_image.tobytes() == original
    assert "preview unavailable" in builder._status.text().lower()
    builder._material_custom_points.setChecked(False)
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_drag_perspective_corner_updates_only_preview_until_apply(builder):
    builder.resize(900, 600)
    builder.show()
    builder._material.close()
    builder._material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 60, y * 60, 10))
    builder._material_shading.setChecked(False)
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("perspective"))
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    before = builder._preview_image.tobytes()
    canvas = builder._canvas
    start = canvas.mapFromScene(QPointF(10, 1))
    end = canvas.mapFromScene(QPointF(6, 2))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end, delay=10)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    QTest.qWait(150)
    assert builder._material_custom_points.isChecked()
    assert builder._material_points[1][0].value() == pytest.approx(5, abs=0.2)
    assert builder._preview_image.tobytes() != before
    assert builder._working_image.tobytes() == original
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected


def test_mesh_drag_preview_apply_undo_and_recovery(builder, tmp_path):
    builder.resize(900, 600)
    builder.show()
    builder._material.close()
    builder._material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 60, y * 60, 10))
    builder._material_shading.setChecked(False)
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    before = builder._preview_image.tobytes()
    history = builder._history_index
    canvas = builder._canvas
    start = canvas.mapFromScene(QPointF(4, 4))
    end = canvas.mapFromScene(QPointF(4.7, 4.5))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end, delay=10)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    QTest.qWait(150)
    assert builder._material_mesh_custom.isChecked()
    assert builder._preview_image.tobytes() != before
    assert builder._working_image.tobytes() == original
    assert builder._history_index == history
    assert builder._autosave_timer.isActive()
    builder._autosave()
    _wait_for_project_save(builder)
    settings = load_project(builder._recovery_path)["settings"]
    points = builder._mesh_control_values()
    builder._restore_project_settings({})
    assert not builder._material_mesh_custom.isChecked()
    builder._restore_project_settings(settings)
    assert builder._material_mapping.currentData() == "mesh"
    assert builder._mesh_control_values() == points
    QTest.qWait(150)
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_silhouette_sampling_mesh_boundary_handle_preview_pin_and_persistence(
        builder, tmp_path):
    builder.resize(900, 600)
    builder.show()
    builder._material.close()
    builder._material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 60, y * 60, 10))
    builder._material_shading.setChecked(False)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_custom.setChecked(True)
    QTest.qWait(150)
    original = builder._working_image.copy()
    initial_preview = builder._preview_image.tobytes()
    alpha = original.crop((1, 1, 11, 11)).getchannel("A")
    canvas = builder._canvas
    assert len(canvas._material_handles) == 16
    index = builder._material_sampling_selection.findData(1)
    builder._material_sampling_selection.setCurrentIndex(index)
    start = canvas.mapFromScene(canvas._material_handles[1].pos())
    destination = canvas.mapFromScene(
        QPointF(canvas._material_handles[1].pos().x() + 1,
                canvas._material_handles[1].pos().y())
    )
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), destination, delay=10)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=destination)
    QTest.qWait(150)

    assert builder._material_sampling_selection.currentIndex() == 1
    assert builder._material_sampling_values[1][1] == 0
    assert builder._material_sampling_values[1][0] != pytest.approx(1 / 3)
    assert builder._preview_image.tobytes() != initial_preview
    assert builder._working_image.tobytes() == original.tobytes()
    assert builder._preview_image.crop((1, 1, 11, 11)).getchannel("A").tobytes() == alpha.tobytes()
    assert builder._preview_image.getpixel((9, 9)) == original.getpixel((9, 9))

    builder._material_sampling_pin.setChecked(True)
    assert builder._material_sampling_pins[1] is True
    assert not any(control.isEnabled()
                   for control in builder._material_sampling_points[1])
    saved = builder._project_settings()
    path = tmp_path / "sampling-mesh.atlas.json"
    save_project(
        path, "atlas.png", original.size, builder._regions, saved, original,
    )
    builder._material_sampling_pin.setChecked(False)
    builder._restore_project_settings(load_project(path)["settings"])
    assert builder._material_mapping.currentData() == "silhouette_mesh"
    assert builder._material_sampling_values[1][0] == pytest.approx(
        saved["material_sampling_mesh_points"][1][0]
    )
    assert builder._material_sampling_pins[1] is True

    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original.tobytes()
    alpha.close()
    original.close()


def test_silhouette_preview_displays_contour_triangulation(builder):
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    assert builder._preview_kind == "material"
    assert builder._canvas._silhouette_triangle_item is not None
    assert builder._canvas._silhouette_triangle_item.path().elementCount() >= 4
    assert builder._working_image.tobytes() == original

    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("planar")
    )
    QTest.qWait(150)
    assert builder._canvas._silhouette_triangle_item is None
    assert builder._working_image.tobytes() == original


def test_contour_sampling_drag_pin_reset_and_project_roundtrip(builder, tmp_path):
    builder.resize(900, 600)
    builder.show()
    builder._material.close()
    builder._material = Image.new("RGB", (10, 10))
    builder._material.putdata([(x * 25, y * 25, 10) for y in range(10) for x in range(10)])
    builder._material_shading.setChecked(False)
    builder._material_repeat.setChecked(False)
    builder._material_mesh_resolution.setValue(2)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_sampling_edit.setChecked(True)
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    before = builder._preview_image.tobytes()
    canvas = builder._canvas
    assert builder._contour_sampling_vertices == [(0, 0), (9, 0), (0, 9)]
    start = canvas.mapFromScene(canvas._material_handles[0].pos())
    destination = canvas.mapFromScene(canvas._material_handles[0].pos() + QPointF(1, 1))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), destination, delay=10)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=destination)
    QTest.qWait(150)
    assert builder._contour_overrides()[0][2:] == pytest.approx([1 / 9, 1 / 9], abs=.005)
    moved = builder._contour_overrides()
    assert builder._preview_image.tobytes() != before
    assert builder._working_image.tobytes() == original
    builder._contour_sampling_pin.setChecked(True)
    saved = builder._project_settings()
    path = tmp_path / "contour.atlas.json"
    save_project(path, "atlas.png", (12, 12), builder._regions, saved, builder._working_image)
    builder._move_material_point(0, 2, 2)
    assert builder._contour_overrides() == moved
    builder._reset_contour_sampling()
    assert not builder._contour_overrides()
    builder._load_project(str(path))
    QTest.qWait(150)
    assert builder._contour_overrides() == moved
    assert builder._contour_sampling_pin.isChecked()
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original
    assert builder._contour_overrides() == moved
    builder.redo()
    assert builder._contour_overrides() == moved


def test_contour_sampling_does_not_transfer_to_identical_regions(builder):
    import copy
    first = builder._regions[0]
    builder._contour_handle((0, 0), True)["uv"] = [.1, .1]
    builder._regions.append(copy.deepcopy(first))
    builder._after_region_change("Duplicate")
    builder._selected = 1
    assert builder._contour_overrides() == []
    builder._selected = 0
    assert builder._contour_overrides() == [[0, 0, .1, .1]]
    builder._regions.pop(0)
    assert builder._contour_overrides() == []
    assert builder._saved_contour_sampling() == []
    builder._after_region_change("Delete")
    builder.undo()
    assert builder._contour_overrides() == [[0, 0, .1, .1]]
    builder.redo()
    assert builder._contour_overrides() == []


def test_grid_edits_reject_invalid_contour_mapping_transactionally(builder):
    builder._material_mesh_resolution.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_custom.setChecked(True)
    builder._contour_handle((0, 0), True)["uv"] = [.2, .2]
    QTest.qWait(150)
    before = builder._preview_image.tobytes()
    initial = [point[:] for point in builder._material_sampling_values]
    builder._material_sampling_points[1][0].setValue(.01)
    assert builder._material_sampling_values == initial
    assert builder._material_sampling_points[1][0].value() == .5
    handle = builder._canvas._material_handles[1]
    handle.setPos(1.09, 1)
    builder._move_material_point(1, .09, 0)
    assert builder._material_sampling_values == initial
    assert handle.pos().x() == pytest.approx(5.5)
    QTest.qWait(150)
    assert builder._preview_image.tobytes() == before
    builder._material_sampling_points[1][0].setValue(.4)
    assert builder._material_sampling_values[1][0] == .4


@pytest.mark.parametrize("control", ["rows", "resolution"])
def test_resize_rejects_invalid_contour_mapping_transactionally(builder, control):
    builder._material_mesh_resolution.setValue(2)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_handle((0, 0), True)["uv"] = [.01, .33]
    QTest.qWait(150)
    before = builder._preview_image.tobytes()
    old_values = [point[:] for point in builder._material_sampling_values]
    getattr(builder, "_material_mesh_" + control).setValue(4)
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value()) == (2, 2)
    assert builder._material_mesh_resolution.value() == 2
    assert builder._material_sampling_values == old_values
    QTest.qWait(150)
    assert builder._preview_image.tobytes() == before


@pytest.mark.parametrize("control", ["rows", "resolution"])
def test_mesh_mode_resize_preserves_saved_silhouette_mapping(builder, control):
    builder._material_mesh_resolution.setValue(2)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_sampling_edit.setChecked(True)
    QTest.qWait(150)
    builder._move_material_point(0, .09, 2.97)
    QTest.qWait(150)
    assert builder._contour_overrides() == [[0, 0, .01, .33]]
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    old_values = [point[:] for point in builder._material_sampling_values]
    old_pins = builder._material_sampling_pins[:]
    old_custom = builder._material_mesh_custom.isChecked()
    getattr(builder, "_material_mesh_" + control).setValue(4)
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value(),
            builder._material_mesh_resolution.value()) == (2, 2, 2)
    assert builder._material_sampling_values == old_values
    assert builder._material_sampling_pins == old_pins
    assert builder._material_mesh_custom.isChecked() == old_custom
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    assert builder._contour_overrides() == [[0, 0, .01, .33]]


def test_mesh_mode_custom_toggle_preserves_saved_silhouette_mapping(builder):
    builder._material_mesh_resolution.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_custom.setChecked(True)
    builder._material_sampling_points[1][0].setValue(.01)
    assert builder._material_sampling_values[1][0] == .01
    builder._material_mesh_custom.setChecked(False)
    builder._contour_sampling_edit.setChecked(True)
    QTest.qWait(150)
    builder._move_material_point(0, 1.8, 1.8)
    QTest.qWait(150)
    assert builder._contour_overrides() == [[0, 0, .2, .2]]
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    builder._material_mesh_custom.setChecked(True)
    assert not builder._material_mesh_custom.isChecked()
    assert builder._material_sampling_values[1][0] == .01
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    assert builder._contour_overrides() == [[0, 0, .2, .2]]


def test_mesh_mode_resolution_rollback_keeps_rectangular_grid(builder):
    builder._material_mesh_resolution.setValue(2)
    builder._material_mesh_columns.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_sampling_edit.setChecked(True)
    QTest.qWait(150)
    builder._move_material_point(0, .09, 2.97)
    assert builder._contour_overrides() == [[0, 0, .01, .33]]
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    old_values = [point[:] for point in builder._material_sampling_values]
    builder._material_mesh_resolution.setValue(4)
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value(),
            builder._material_mesh_resolution.value()) == (2, 3, 2)
    assert builder._material_sampling_values == old_values
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_restore_discards_invalid_contour_sampling(builder):
    builder._material_mesh_resolution.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_handle((0, 0), True)["uv"] = [.2, .2]
    settings = builder._project_settings()
    settings["material_contour_sampling"][0]["handles"][0]["uv"] = [.8, .8]
    builder._restore_project_settings(settings)
    assert builder._contour_overrides() == []
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_restore_validates_contours_after_restoring_grid(builder):
    builder._material_mesh_resolution.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._contour_handle((0, 0), True)["uv"] = [.2, .2]
    saved = builder._project_settings()
    builder._reset_contour_sampling()
    builder._material_mesh_resolution.setValue(4)
    builder._restore_project_settings(saved)
    assert builder._material_mesh_rows.value() == 3
    assert builder._contour_overrides() == [[0, 0, .2, .2]]
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_restore_resets_grid_with_inverted_silhouette(builder):
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    settings = builder._project_settings()
    grid = [[x / 3, y / 3] for y in range(4) for x in range(4)]
    for index, point in {5: [.18, .12], 6: [.52, .36],
                         9: [.3, .77], 10: [.45, .84]}.items():
        grid[index] = point
    settings["material_mesh_custom"] = True
    settings["material_sampling_mesh_points"] = grid
    builder._restore_project_settings(settings)
    assert builder._material_sampling_values == builder._default_sampling_mesh_values()
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_grid_edit_checks_contours_of_other_regions(builder):
    import copy
    builder._material_mesh_resolution.setValue(3)
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_custom.setChecked(True)
    builder._contour_handle((0, 0), True)["uv"] = [.2, .2]
    builder._regions.append(copy.deepcopy(builder._regions[0]))
    builder._selected = 1
    builder._material_sampling_points[1][0].setValue(.01)
    assert builder._material_sampling_values[1][0] == .5


def test_stale_contour_records_are_recoverable_at_capacity(builder):
    region = builder._regions[0]
    for offset in range(65):
        region["x"] = offset
        builder._contour_handle((0, 0), True)["uv"] = [.1, .1]
    assert len(builder._contour_sampling_records) == 64
    assert builder._contour_overrides() == [[0, 0, .1, .1]]
    region["x"] += 1
    builder._reset_contour_sampling()
    assert builder._contour_sampling_records == []


def test_silhouette_sampling_mesh_resolution_preserves_mapping_and_reset(builder):
    builder._material_mapping.setCurrentIndex(
        builder._material_mapping.findData("silhouette_mesh")
    )
    builder._material_mesh_custom.setChecked(True)
    builder._material_sampling_selection.setCurrentIndex(5)
    builder._material_sampling_points[5][0].setValue(.38)
    builder._material_sampling_points[5][1].setValue(.39)
    builder._material_sampling_selection.setCurrentIndex(1)
    builder._material_sampling_points[1][0].setValue(.41)
    builder._material_sampling_pin.setChecked(True)
    before = [list(point) for point in builder._material_sampling_values]

    builder._material_mesh_rows.setValue(5)
    builder._material_mesh_columns.setValue(5)
    resized = builder._material_sampling_values
    assert len(resized) == 25
    assert resized[12] == pytest.approx([
        sum(before[index][0] for index in (5, 6, 9, 10)) / 4,
        sum(before[index][1] for index in (5, 6, 9, 10)) / 4,
    ])
    assert resized[2][0] == pytest.approx(
        (before[1][0] + before[2][0]) / 2
    )
    assert builder._material_sampling_pins[1] is True
    from src.core.texture_atlas import validate_material_sampling_mesh
    validate_material_sampling_mesh(resized, 5, 5)

    builder._reset_sampling_mesh()
    assert builder._material_mesh_custom.isChecked() is False
    assert builder._material_sampling_values == [
        [x / 4, y / 4] for y in range(5) for x in range(5)
    ]
    assert builder._material_sampling_pins[0] is True
    assert builder._material_sampling_pins[1] is False


def test_arbitrary_mesh_grid_bounded_resize_roundtrip(builder):
    assert builder._material_mesh_rows.maximum() == 16
    assert builder._material_mesh_columns.maximum() == 16
    assert builder._material_mesh_resolution.maximum() == 16

    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    builder._material_mesh_rows.setValue(2)
    builder._material_mesh_columns.setValue(2)
    assert len(builder._material_mesh_points) == 0
    assert builder._mesh_control_values() == []

    builder._material_mesh_rows.setValue(5)
    builder._material_mesh_columns.setValue(7)
    assert len(builder._material_mesh_points) == (5 - 2) * (7 - 2)
    builder._material_mesh_points[0][0].setValue(.3)
    builder._material_mesh_points[0][1].setValue(.3)
    settings = builder._project_settings()
    builder._material_mesh_rows.setValue(3)
    builder._material_mesh_columns.setValue(3)
    assert len(builder._material_mesh_points) == 1
    builder._restore_project_settings(settings)
    assert builder._material_mesh_rows.value() == 5
    assert builder._material_mesh_columns.value() == 7
    assert len(builder._material_mesh_points) == 15
    assert builder._mesh_control_values()[0] == pytest.approx([.3, .3])


def test_mesh_2x2_and_invalid_settings_restore(builder):
    builder._material_mesh_rows.setValue(2)
    builder._material_mesh_columns.setValue(2)
    saved = builder._project_settings()
    assert saved["material_mesh_points"] == []
    builder._material_mesh_rows.setValue(5)
    builder._restore_project_settings(saved)
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value()) == (2, 2)
    assert builder._mesh_control_values() == []
    builder._restore_project_settings({
        "material_mesh_rows": 2, "material_mesh_columns": 2,
        "material_mesh_points": [[[None, 0], [1, 0]], [[0, 1], [1, 1]]],
    })
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value()) == (4, 4)
    assert len(builder._mesh_control_values()) == 4


@pytest.mark.parametrize(("rows", "columns"), [(17, 4), (4, 17), (64, 64)])
def test_oversized_project_mesh_restores_defaults_without_clamping(builder, rows, columns):
    builder._material_mesh_rows.setValue(5)
    builder._material_mesh_columns.setValue(5)
    builder._restore_project_settings({
        "material_mesh_rows": rows,
        "material_mesh_columns": columns,
        "material_mesh_custom": True,
        "material_mesh_points": [
            [x / (columns - 1), y / (rows - 1)]
            for y in range(rows) for x in range(columns)
        ],
    })
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value()) == (4, 4)
    assert not builder._material_mesh_custom.isChecked()
    assert builder._mesh_control_values() == [
        [.3333, .3333], [.6667, .3333], [.3333, .6667], [.6667, .6667]
    ]


def test_maximum_mesh_project_restores_full_grid_interior(builder):
    rows = columns = 16
    points = [[[x / 15, y / 15] for x in range(columns)] for y in range(rows)]
    points[1][1] = [.08, .08]
    builder._restore_project_settings({
        "material_mesh_rows": rows,
        "material_mesh_columns": columns,
        "material_mesh_custom": True,
        "material_mesh_points": points,
    })
    assert (builder._material_mesh_rows.value(), builder._material_mesh_columns.value()) == (16, 16)
    assert builder._material_mesh_custom.isChecked()
    assert len(builder._mesh_control_values()) == 196
    assert builder._mesh_control_values()[0] == [.08, .08]
    assert builder._mesh_control_values()[-1] == [.9333, .9333]


def test_resize_mesh_resets_to_valid_identity(builder):
    from src.core.texture_atlas import validate_material_mesh
    builder._material_mesh_points[0][0].setValue(.45)
    builder._material_mesh_rows.setValue(8)
    builder._material_mesh_columns.setValue(7)
    validate_material_mesh(builder._mesh_control_values(), mesh_rows=8, mesh_columns=7)


def test_nondefault_mesh_drag_preview_apply_undo_and_autosave(builder):
    builder.resize(900, 600)
    builder.show()
    builder._material.close()
    builder._material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            builder._material.putpixel((x, y), (x * 60, y * 60, 10))
    builder._material_shading.setChecked(False)
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    builder._material_mesh_rows.setValue(5)
    builder._material_mesh_columns.setValue(5)
    QTest.qWait(150)
    original = builder._working_image.tobytes()
    before = builder._preview_image.tobytes()
    builder._autosave_timer.stop()
    canvas = builder._canvas
    start = canvas.mapFromScene(QPointF(3.25, 3.25))
    end = canvas.mapFromScene(QPointF(3.7, 3.6))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end, delay=10)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    QTest.qWait(150)
    assert builder._autosave_timer.isActive()
    assert builder._preview_image.tobytes() != before
    assert builder._working_image.tobytes() == original
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == original


def test_mesh_invalid_controls_clear_preview_and_reset_safely(builder):
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    builder._material_mesh_custom.setChecked(True)
    for point in builder._material_mesh_points:
        for control in point:
            control.setValue(0)
    QTest.qWait(150)
    assert builder._preview_image is None
    assert "preview unavailable" in builder._status.text().lower()
    builder._material_mesh_custom.setChecked(False)
    QTest.qWait(150)
    assert builder._preview_kind == "material"


def test_mesh_drag_rejects_fold_and_legacy_settings_reset_mode(builder):
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
    QTest.qWait(150)
    handle = builder._canvas._material_handles[0]
    original = handle.pos()
    builder._move_material_point(0, 9, 9)
    assert not builder._material_mesh_custom.isChecked()
    assert handle.pos() == original
    assert "fold" in builder._status.text().lower()
    builder._restore_project_settings({})
    assert builder._material_mapping.currentData() == "planar"


def test_all_region_scope_preview_apply_undo_and_locked_overlap(builder):
    builder._regions = [
        {"name": "first", "x": 0, "y": 0, "width": 4, "height": 5},
        {"name": "polygon", "x": 5, "y": 1, "width": 5, "height": 7,
         "points": [[0, 0], [4, 0], [0, 6]]},
        {"name": "locked", "x": 1, "y": 1, "width": 2, "height": 2, "locked": True},
    ]
    builder._selected = 2
    builder._push_history()
    before = builder._working_image.tobytes()
    history = builder._history_index
    builder._material_shading.setChecked(False)
    builder._material_rotation.setValue(31)
    builder._material_scope.setCurrentIndex(1)
    QTest.qWait(150)
    assert builder._preview_kind == "material"
    assert builder._working_image.tobytes() == before
    assert builder._history_index == history
    preview = builder._preview_image
    assert preview.getpixel((0, 0)) == (240, 20, 40, 130)
    assert preview.getpixel((5, 1)) == (240, 20, 40, 130)
    assert preview.getpixel((2, 2)) == (90, 90, 90, 130)
    assert preview.getpixel((9, 7)) == (90, 90, 90, 130)
    expected = preview.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    assert builder._history_index == history + 1
    builder.undo()
    assert builder._working_image.tobytes() == before
    builder.redo()
    assert builder._working_image.tobytes() == expected


def test_scope_persistence_defaults_and_atlas_radial_application(builder, tmp_path):
    builder._material_scope.setCurrentIndex(1)
    path = tmp_path / "scope.json"
    save_project(path, "atlas.png", builder._working_image.size, builder._regions,
                 builder._project_settings())
    settings = load_project(path)["settings"]
    builder._material_scope.setCurrentIndex(0)
    builder._restore_project_settings(settings)
    assert builder._material_scope.currentData() == "all"
    builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("radial"))
    QTest.qWait(150)
    before = builder._working_image.tobytes()
    history = builder._history_index
    assert builder._material_targets_available()
    assert builder._preview_image is not None
    expected = builder._preview_image.tobytes()
    builder._apply_material()
    assert builder._working_image.tobytes() == expected
    assert builder._history_index == history + 1
    builder.undo()
    assert builder._working_image.tobytes() == before
    builder._restore_project_settings({"material_scope": "invalid"})
    assert builder._material_scope.currentData() == "selected"
    builder._material_scope.setCurrentIndex(1)
    builder._restore_project_settings({})
    assert builder._material_scope.currentData() == "selected"


def test_all_region_render_failure_does_not_change_atlas_or_history(builder):
    builder._material_scope.setCurrentIndex(1)
    builder._material_preview_timer.stop()
    before = builder._working_image.tobytes()
    history = builder._history_index
    with patch("src.ui.texture_atlas_builder.apply_material_regions",
               side_effect=ValueError("pixel working limit")), \
            patch.object(builder, "_show_error") as error:
        builder._apply_material()
    error.assert_called_once()
    assert builder._working_image.tobytes() == before
    assert builder._history_index == history


def test_nonrepeating_all_region_preview_and_apply_fit_once_each(builder):
    builder._regions = [
        {"name": "first", "x": 0, "y": 0, "width": 3, "height": 4},
        {"name": "second", "x": 5, "y": 2, "width": 4, "height": 3},
    ]
    builder._selected = 0
    builder._push_history()
    before = builder._working_image.tobytes()
    builder._material_shading.setChecked(False)
    builder._material_scope.setCurrentIndex(1)
    builder._material_repeat.setChecked(False)
    with patch("src.core.texture_atlas.ImageOps.fit", wraps=ImageOps.fit) as fit:
        QTest.qWait(150)
        assert fit.call_count == 1
        assert builder._working_image.tobytes() == before
        expected = builder._preview_image.tobytes()
        builder._apply_material()
        assert fit.call_count == 2
    assert builder._working_image.tobytes() == expected
    builder.undo()
    assert builder._working_image.tobytes() == before
