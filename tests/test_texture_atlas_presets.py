import json
from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from src.core.texture_atlas_presets import (
    MATERIAL_PRESETS_SETTING,
    normalize_material_presets,
    validate_material_settings,
)
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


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
    assert settings["material_custom_points"] is False


@pytest.mark.parametrize("key,value", [
    ("material_scale", float("nan")),
    ("material_opacity", True),
    ("material_repeat", 1),
    ("material_mapping", "unknown"),
    ("material_bend_x", 101),
    ("material_scale", 10 ** 1000),
    ("material_points", [[0, 0]]),
])
def test_material_preset_settings_reject_invalid_values(key, value):
    with pytest.raises(ValueError):
        validate_material_settings({key: value})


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
