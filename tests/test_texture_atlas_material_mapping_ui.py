from unittest.mock import patch

from PIL import Image, ImageOps
import pytest
from PyQt6 import sip
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.texture_atlas import apply_material, load_project, save_project
from src.ui.texture_atlas_builder import TextureAtlasBuilder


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
    yield widget
    widget._autosave_timer.stop()
    widget.close()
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
    builder._material_variation.setValue(0.6)
    builder._material_repeat.setChecked(False)
    builder._material_mirror_x.setChecked(True)
    with patch("src.ui.texture_atlas_builder.apply_material", wraps=apply_material) as render:
        QTest.qWait(150)
    kwargs = render.call_args.kwargs
    assert kwargs["mapping"] == "perspective"
    assert kwargs["perspective_points"] == ((0, 0), (8, 0), (9, 9), (0, 9))
    assert (kwargs["direction"], kwargs["rotation"], kwargs["scale"], kwargs["offset"]) == (30, -10, 2, (3, 0))
    assert kwargs["repeat"] is False
    assert kwargs["variation"] == 0
    assert not builder._material_variation.isEnabled()
    assert kwargs["mirror"] == (True, False)
    settings = builder._project_settings()
    builder._material_mapping.setCurrentIndex(0)
    builder._material_mirror_x.setChecked(False)
    builder._restore_project_settings(settings)
    assert builder._material_mapping.currentData() == "perspective"
    assert builder._material_mirror_x.isChecked()
    assert builder._material_points[1][0].value() == 8
    assert builder._material_variation.value() == 0.6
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
    builder.redo()
    assert builder._working_image.tobytes() == expected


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


def test_scope_persistence_defaults_and_unsupported_mapping(builder, tmp_path):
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
    assert builder._preview_image is None
    builder._apply_material()
    assert builder._working_image.tobytes() == before
    assert "requires planar" in builder._status.text()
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
