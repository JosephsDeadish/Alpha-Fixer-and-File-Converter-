from unittest.mock import patch

from PIL import Image
import pytest
from tests.test_texture_atlas_ui import _wait_for_project_save
from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialog

from src.core.settings_manager import SettingsManager
from src.core.texture_atlas import load_project
from src.ui.continuous_material_dialog import ContinuousMaterialDialog
from src.ui.linked_edge_dialog import LinkedEdgeDialog
from src.ui.seed_color_region_dialog import SeedColorRegionDialog
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def builder(app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = TextureAtlasBuilder(settings)
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    widget._load_atlas(
        str(tmp_path / "atlas.png"), Image.new("RGBA", (4, 4), (30, 50, 70, 180))
    )
    try:
        yield widget
    finally:
        widget.close()
        _wait_for_project_save(widget)
        sip.delete(widget)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


@pytest.mark.parametrize("button,attribute,dialog_type,panel", [
    ("_btn_linked_edge_dialog", "_linked_edge_dialog", LinkedEdgeDialog, 2),
    ("_btn_continuous_material", "_continuous_material_dialog", ContinuousMaterialDialog, 1),
])
def test_buttons_open_owned_singleton_dialogs_and_reopen(
        app, builder, button, attribute, dialog_type, panel):
    control = getattr(builder, button)
    assert builder._inspector.widget(panel).isAncestorOf(control)
    assert "atlas" in control.toolTip().lower()
    control.click()
    dialog = getattr(builder, attribute)
    assert isinstance(dialog, dialog_type)
    assert dialog.parent() is builder
    assert dialog.isVisible()
    control.click()
    assert getattr(builder, attribute) is dialog
    dialog.reject()
    assert getattr(builder, attribute) is None
    control.click()
    assert isinstance(getattr(builder, attribute), dialog_type)
    assert getattr(builder, attribute) is not dialog


@pytest.mark.parametrize("kind", ["linked", "material"])
def test_separate_previews_and_exports_do_not_change_atlas(
        builder, tmp_path, kind):
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    material = tmp_path / "material.png"
    for path, color in (
        (first, (20, 40, 60, 90)),
        (second, (220, 180, 140, 200)),
        (material, (100, 150, 200, 255)),
    ):
        with Image.new("RGBA", (3, 3), color) as image:
            image.save(path)
    before = builder._working_image.tobytes()
    history_index = builder._history_index
    if kind == "linked":
        builder._btn_linked_edge_dialog.click()
        dialog = builder._linked_edge_dialog
        dialog.load_image("first", str(first))
        dialog.load_image("second", str(second))
    else:
        builder._btn_continuous_material.click()
        dialog = builder._continuous_material_dialog
        dialog.load_source("first", str(first))
        dialog.load_source("second", str(second))
        dialog.load_material(str(material))
    dialog.refresh_preview()
    output = tmp_path / "copy.png"
    dialog.save_copy("first", str(output))
    with Image.open(output) as exported:
        assert exported.size == (3, 3)
        assert exported.getpixel((2, 0))[3] == 90
        assert exported.getpixel((2, 0)) != (20, 40, 60, 90)
    with Image.open(first) as original:
        assert original.getpixel((2, 0)) == (20, 40, 60, 90)
    assert builder._working_image.tobytes() == before
    assert builder._history_index == history_index


def test_closing_builder_closes_dialog_images(builder, tmp_path):
    path = tmp_path / "source.png"
    with Image.new("RGBA", (2, 2), (10, 20, 30, 255)) as image:
        image.save(path)
    builder._btn_linked_edge_dialog.click()
    builder._btn_continuous_material.click()
    linked = builder._linked_edge_dialog
    material = builder._continuous_material_dialog
    linked.load_image("first", str(path))
    material.load_source("first", str(path))
    material.load_material(str(path))
    images = [linked._images["first"], material._images["first"], material._material]

    builder.close()

    assert builder._linked_edge_dialog is None
    assert builder._continuous_material_dialog is None
    for image in images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))


def test_seed_selection_uses_current_atlas_and_undo_autosave(builder):
    builder._working_image.putpixel((1, 1), (200, 0, 0, 180))
    builder._reset_history()
    before = builder._working_image.tobytes()
    observed = {}

    def select():
        dialog = builder.findChild(SeedColorRegionDialog)
        try:
            observed["parent"] = dialog.parent()
            observed["load_enabled"] = dialog.load_button.isEnabled()
            observed["pixel"] = dialog._image.getpixel((1, 1))
            dialog._select_seed(0, 0)
            dialog.accept()
        except Exception as error:
            observed["error"] = error
            dialog.reject()

    QTimer.singleShot(0, select)
    assert builder._inspector.widget(0).isAncestorOf(builder._btn_seed_region)
    builder._btn_seed_region.click()

    assert observed == {
        "parent": builder, "load_enabled": False, "pixel": (200, 0, 0, 180),
    }
    assert builder._region_list.count() == 1
    assert builder._selected == 0
    region = builder._regions[0]
    assert (region["x"], region["y"], region["width"], region["height"]) == (0, 0, 4, 4)
    assert region["mask_runs"] == [
        [0, 0, 4], [1, 0, 1], [1, 2, 4], [2, 0, 4], [3, 0, 4],
    ]
    assert builder._autosave_timer.isActive()
    builder._autosave()
    _wait_for_project_save(builder)
    assert load_project(builder._recovery_path)["regions"] == [region]
    assert builder._working_image.tobytes() == before
    builder.undo()
    assert builder._regions == []
    builder.redo()
    assert builder._regions == [region]
    assert builder._working_image.tobytes() == before


def test_seed_selection_empty_result_does_not_change_atlas(builder, monkeypatch):
    def empty(dialog):
        assert not dialog.load_button.isEnabled()
        dialog.done(QDialog.DialogCode.Accepted)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SeedColorRegionDialog, "exec", empty)
    before = builder._working_image.tobytes()
    index = builder._history_index
    builder._btn_seed_region.click()
    assert builder._regions == []
    assert builder._history_index == index
    assert builder._working_image.tobytes() == before
