import json
from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from src.core.texture_atlas_presets import (
    MATERIAL_PRESETS_SETTING,
    load_landmark_template,
    normalize_material_presets,
    save_landmark_template,
    validate_material_settings,
)
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_perspective_landmark_template_roundtrip_and_validation(tmp_path):
    path = tmp_path / "shape.atlas-mapping.json"
    points = ((0.1, 0), (1, 0.1), (0.9, 1), (0, 0.9))
    save_landmark_template(path, points)
    assert load_landmark_template(path) == points
    valid = path.read_bytes()
    with pytest.raises(ValueError):
        save_landmark_template(path, ((0, 0), (0, 0), (0, 0), (0, 0)))
    assert path.read_bytes() == valid
    path.write_text('{"format":"x","format":"y","version":1,"points":[]}')
    with pytest.raises(ValueError, match="Duplicate"):
        load_landmark_template(path)
    path.write_bytes(b" " * (16 * 1024 + 1))
    with pytest.raises(ValueError, match="too large"):
        load_landmark_template(path)


def test_material_preset_defaults_and_invalid_records_are_safe():
    legacy = normalize_material_presets(json.dumps([
        {"name": "Old mapping", "settings": {"material_mapping": "radial"}},
        {"name": "Bad opacity", "settings": {"material_opacity": True}},
        {"name": "Bad geometry", "settings": {"material_points": [[0, 0]]}},
        {"name": "old MAPPING", "settings": {}},
        {"name": "   ", "settings": {}},
    ]))

    assert len(legacy) == 1
    settings = legacy[0]["settings"]
    assert settings["material_mapping"] == "radial"
    assert settings["material_opacity"] == 100
    assert settings["material_repeat"] is True
    assert settings["material_repeat_x"] == settings["material_repeat_y"] == 1
    assert settings["material_custom_points"] is False
    assert settings["material_neutralize_shading"] is False


def test_independent_repeat_factors_roundtrip_and_reject_invalid_values():
    record = normalize_material_presets([{
        "name": "Directional repeat",
        "settings": {"material_repeat_x": 4, "material_repeat_y": 2},
    }])
    assert record[0]["settings"]["material_repeat_x"] == 4
    assert record[0]["settings"]["material_repeat_y"] == 2
    for key, value in (
        ("material_repeat_x", 0), ("material_repeat_x", 33),
        ("material_repeat_x", True), ("material_repeat_y", -1),
        ("material_repeat_y", 1.5),
    ):
        with pytest.raises(ValueError):
            validate_material_settings({key: value})
        assert normalize_material_presets([{
            "name": "Invalid", "settings": {key: value},
        }]) == []


def test_radial_material_settings_roundtrip_and_validate_ranges():
    values = {
        "material_mapping": "radial",
        "material_radial_center_x": 24.5,
        "material_radial_center_y": 76,
        "material_radial_radius": 175,
        "material_radial_aspect": 220,
        "material_radial_seam_width": 6,
    }
    normalized = normalize_material_presets([{
        "name": "Elliptical wrap", "settings": values,
    }])[0]["settings"]
    for key, value in values.items():
        assert normalized[key] == value
    assert normalized["material_radial_center_x"] == 24.5

    for key, value in (
        ("material_radial_center_x", 101),
        ("material_radial_center_y", -1),
        ("material_radial_radius", 4),
        ("material_radial_aspect", 0),
        ("material_radial_seam_width", True),
        ("material_radial_seam_width", 65),
    ):
        with pytest.raises(ValueError):
            validate_material_settings({key: value})
        assert normalize_material_presets([{
            "name": "Invalid radial", "settings": {key: value},
        }]) == []


@pytest.mark.parametrize("key,value", [
    ("material_scale", float("nan")),
    ("material_opacity", True),
    ("material_repeat", 1),
    ("material_mapping", "unknown"),
    ("material_bend_x", 101),
    ("material_scale", 10 ** 1000),
    ("material_points", [[0, 0]]),
    ("material_mesh_points", [[0, 0]]),
    ("material_mesh_custom", 1),
    ("material_neutralize_shading", 1),
])
def test_material_preset_settings_reject_invalid_values(key, value):
    with pytest.raises(ValueError):
        validate_material_settings({key: value})


def test_mesh_preset_roundtrip_and_legacy_default():
    points = [[.4, .3], [.7, .3], [.3, .7], [.7, .7]]
    records = normalize_material_presets(json.dumps([
        {"name": "Mesh", "settings": {"material_mapping": "mesh",
         "material_mesh_custom": True, "material_mesh_points": points}},
        {"name": "Legacy", "settings": {}},
    ]))
    assert records[0]["settings"]["material_mesh_points"] == points
    assert records[0]["settings"]["material_mesh_custom"]
    assert not records[1]["settings"]["material_mesh_custom"]


def test_2x2_mesh_preset_and_malformed_nested_points():
    nested = [[[0, 0], [1, 0]], [[0, 1], [1, 1]]]
    record = normalize_material_presets([{
        "name": "2x2",
        "settings": {
            "material_mapping": "mesh",
            "material_mesh_custom": True,
            "material_mesh_rows": 2,
            "material_mesh_columns": 2,
            "material_mesh_points": nested,
        },
    }])
    assert record[0]["settings"]["material_mesh_points"] == nested
    empty = validate_material_settings({
        "material_mesh_rows": 2, "material_mesh_columns": 2,
        "material_mesh_points": [], "material_mesh_custom": True,
    })
    assert empty["material_mesh_points"] == []

    legacy = [[.3, .3], [.7, .3], [.3, .7], [.7, .7]]
    assert normalize_material_presets([{
        "name": "Legacy",
        "settings": {"material_mesh_points": legacy},
    }])[0]["settings"]["material_mesh_points"] == legacy

    for malformed in (
        [[[0, 0], [1, 0]], [[0, 1]]],
        [[[0, 0], [1, 0]], [[0, 1], [1, 1, 3]]],
        [[[True, 0], [1, 0]], [[0, 1], [1, 1]]],
        [[[None, 0], [1, 0]], [[0, 1], [1, 1]]],
        [[[{}, 0], [1, 0]], [[0, 1], [1, 1]]],
    ):
        assert normalize_material_presets([{
            "name": "Bad",
            "settings": {"material_mesh_points": malformed},
        }]) == []


def test_silhouette_sampling_mesh_preset_persists_handles_and_pins():
    points = [
        [[0, 0], [.6, 0], [1, 0]],
        [[0, .5], [.45, .55], [1, .5]],
        [[0, 1], [.5, 1], [1, 1]],
    ]
    pins = [True, True, True, False, False, False, True, False, True]
    record = normalize_material_presets([{
        "name": "Curved silhouette",
        "settings": {
            "material_mapping": "silhouette_mesh",
            "material_mesh_rows": 3,
            "material_mesh_columns": 3,
            "material_mesh_points": [[.5, .5]],
            "material_sampling_mesh_points": points,
            "material_sampling_mesh_pins": pins,
        },
    }])
    assert len(record) == 1
    settings = record[0]["settings"]
    assert settings["material_mapping"] == "silhouette_mesh"
    assert settings["material_sampling_mesh_points"] == [
        [value for value in point] for row in points for point in row
    ]
    assert settings["material_sampling_mesh_pins"] == pins

    folded = [list(map(list, row)) for row in points]
    folded[1][1] = [.9, .1]
    assert normalize_material_presets([{
        "name": "Folded", "settings": {
            "material_mapping": "silhouette_mesh",
            "material_mesh_rows": 3,
            "material_mesh_columns": 3,
            "material_mesh_points": [[.5, .5]],
            "material_sampling_mesh_points": folded,
        },
    }]) == []


@pytest.mark.parametrize("value", [None, {}, [], "0.5", True, float("nan"), 10 ** 1000])
def test_nested_mesh_bad_numeric_values_raise_value_error(value):
    settings = {
        "material_mesh_rows": 2, "material_mesh_columns": 2,
        "material_mesh_points": [[[value, 0], [1, 0]], [[0, 1], [1, 1]]],
    }
    with pytest.raises(ValueError):
        validate_material_settings(settings)
    assert normalize_material_presets([{"name": "Bad", "settings": settings}]) == []


@pytest.mark.parametrize(("rows", "columns"), [(17, 4), (4, 17), (64, 64)])
def test_oversized_mesh_presets_are_rejected(rows, columns):
    settings = {
        "material_mesh_rows": rows,
        "material_mesh_columns": columns,
        "material_mesh_points": [
            [x / (columns - 1), y / (rows - 1)]
            for y in range(rows) for x in range(columns)
        ],
    }
    with pytest.raises(ValueError):
        validate_material_settings(settings)
    assert normalize_material_presets([{"name": "Oversized", "settings": settings}]) == []


def test_mesh_preset_applies_controls(app):
    settings = _MemorySettings()
    builder = TextureAtlasBuilder(settings)
    try:
        assert builder._project_settings()["source_dimensions"] is None
        builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
        builder._material_mesh_custom.setChecked(True)
        builder._material_mesh_points[0][0].setValue(.4)
        with patch("src.ui.texture_atlas_builder.QInputDialog.getText",
                   return_value=("Mesh", True)):
            builder._save_material_preset()
        builder._material_mesh_custom.setChecked(False)
        builder._material_mesh_points[0][0].setValue(.2)
        builder._material_mapping.setCurrentIndex(0)
        builder._apply_material_preset()
        assert builder._material_mapping.currentData() == "mesh"
        assert builder._material_mesh_custom.isChecked()
        assert builder._material_mesh_points[0][0].value() == .4
    finally:
        builder._autosave_timer.stop()
        builder.close()
        sip.delete(builder)
        app.processEvents()


def test_mesh_2x2_preset_save_and_apply(app):
    settings = _MemorySettings()
    builder = TextureAtlasBuilder(settings)
    try:
        builder._material_mapping.setCurrentIndex(builder._material_mapping.findData("mesh"))
        builder._material_mesh_rows.setValue(2)
        builder._material_mesh_columns.setValue(2)
        with patch("src.ui.texture_atlas_builder.QInputDialog.getText",
                   return_value=("2x2", True)):
            builder._save_material_preset()
        builder._material_mesh_rows.setValue(5)
        builder._material_mesh_columns.setValue(5)
        builder._apply_material_preset()
        assert builder._material_mesh_rows.value() == 2
        assert builder._material_mesh_columns.value() == 2
        assert builder._mesh_control_values() == []
    finally:
        builder._autosave_timer.stop()
        builder.close()
        sip.delete(builder)
        app.processEvents()


class _MemorySettings:
    def __init__(self):
        self.values = {}

    def get_shortcut_binding(self, _shortcut_id, default):
        return default

    def get(self, key, fallback=None):
        return self.values.get(key, fallback)

    def set(self, key, value):
        self.values[key] = value

    def sync(self):
        pass


def test_material_presets_save_apply_without_atlas_or_region_changes(app):
    settings = _MemorySettings()
    builder = TextureAtlasBuilder(settings)
    other_builder = None
    try:
        builder._regions = [{"name": "Only this atlas", "x": 4, "y": 5}]
        builder._material_mapping.setCurrentIndex(
            builder._material_mapping.findData("perspective")
        )
        builder._material_opacity.setValue(63)
        builder._material_scale.setValue(2.5)
        builder._material_offset_x.setValue(-17)
        builder._material_repeat.setChecked(False)
        builder._material_custom_points.setChecked(True)
        builder._material_points[1][0].setValue(8.5)
        with patch(
            "src.ui.texture_atlas_builder.QInputDialog.getText",
            return_value=("Stonework", True),
        ):
            builder._save_material_preset()

        records = json.loads(settings.values[MATERIAL_PRESETS_SETTING])
        assert records[0]["name"] == "Stonework"
        assert "regions" not in records[0]
        assert records[0]["settings"]["material_scale"] == 2.5

        other_builder = TextureAtlasBuilder(settings)
        other_builder._regions = [{"name": "Unrelated atlas", "x": 1, "y": 2}]
        other_builder._material_scope.setCurrentIndex(
            other_builder._material_scope.findData("all")
        )
        other_builder._material_mapping.setCurrentIndex(
            other_builder._material_mapping.findData("planar")
        )
        other_builder._material_opacity.setValue(100)
        other_builder._material_scale.setValue(1)
        other_builder._material_offset_x.setValue(0)
        other_builder._material_repeat.setChecked(True)
        assert other_builder._material_preset_combo.currentText() == "Stonework"

        other_builder._apply_material_preset()

        assert other_builder._material_mapping.currentData() == "perspective"
        assert other_builder._material_opacity.value() == 63
        assert other_builder._material_scale.value() == 2.5
        assert other_builder._material_offset_x.value() == -17
        assert other_builder._material_repeat.isChecked() is False
        assert other_builder._material_points[1][0].value() == pytest.approx(8.5)
        assert other_builder._material_scope.currentData() == "all"
        assert other_builder._regions == [{"name": "Unrelated atlas", "x": 1, "y": 2}]
    finally:
        for widget in (builder, other_builder):
            if widget is not None:
                widget._material_preview_timer.stop()
                widget.close()
                sip.delete(widget)
        app.processEvents()
