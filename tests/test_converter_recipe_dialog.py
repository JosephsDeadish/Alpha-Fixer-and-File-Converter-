from copy import deepcopy
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QScrollArea, QWidget

from src.core.conversion_recipes import validate_recipe
from src.ui.converter_recipe_dialog import ConverterRecipeDialog
from src.ui.tooltip_manager import TooltipManager


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_dialog(app):
    dialogs = []

    def make(recipe):
        dialog = ConverterRecipeDialog(recipe)
        dialogs.append(dialog)
        return dialog

    yield make
    for dialog in dialogs:
        dialog.close()
        dialog.deleteLater()
    app.processEvents()


def select(combo, value):
    index = combo.findData(value)
    assert index >= 0
    combo.setCurrentIndex(index)


def test_round_trip_all_operations_and_cancel_does_not_mutate(make_dialog):
    recipe = {"name": "All fields", "steps": [
        {"operation": "resize", "width": 600, "height": 320, "resampling": "bicubic"},
        {"operation": "alpha_transfer", "reference_path": "/images/ref.png",
         "placement": "native", "resampling": "smooth"},
        {"operation": "alpha_transfer", "reference_folder": "/images/references",
         "placement": "fill", "resampling": "nearest"},
        {"operation": "channel", "source": "G", "target": "B", "channel_operation": "swap"},
        {"operation": "edge_cleanup", "radius": 31, "alpha_threshold": 243},
        {"operation": "convert", "format": "WEBP"},
    ]}
    original = deepcopy(recipe)
    dialog = make_dialog(recipe)
    assert dialog.recipe() == validate_recipe(original)
    dialog.name_edit.setText("Changed")
    dialog._editors[0].controls["width"].setValue(123)
    dialog.reject()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert recipe == original


def test_add_remove_reorder_and_conversion_stays_last(make_dialog):
    dialog = make_dialog({"name": "Order", "steps": [
        {"operation": "edge_cleanup"}, {"operation": "convert", "format": "PNG"}]})
    select(dialog.operation_combo, "resize")
    dialog.add_button.click()
    assert [s["operation"] for s in dialog.recipe()["steps"]] == [
        "edge_cleanup", "resize", "convert"]
    assert not dialog.down_button.isEnabled()
    dialog.up_button.click()
    assert [s["operation"] for s in dialog.recipe()["steps"]] == [
        "resize", "edge_cleanup", "convert"]
    dialog.step_list.setCurrentRow(2)
    assert not dialog.up_button.isEnabled()
    select(dialog.operation_combo, "convert")
    assert not dialog.add_button.isEnabled()
    dialog.remove_button.click()
    assert dialog.add_button.isEnabled()
    dialog.add_button.click()
    assert dialog.recipe()["steps"][-1] == {"operation": "convert", "format": "PNG"}


def test_edit_parameters_and_validate_accept(make_dialog):
    dialog = make_dialog({"name": "Test", "steps": [
        {"operation": "resize", "width": 10, "height": 10},
        {"operation": "channel", "source": "R", "target": "A"},
        {"operation": "edge_cleanup"}, {"operation": "convert", "format": "PNG"}]})
    resize, channel, cleanup, convert = dialog._editors
    resize.controls["width"].setValue(9000)
    resize.controls["height"].setValue(9000)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert "dimensions" in dialog.error_label.text()
    resize.controls["width"].setValue(640)
    resize.controls["height"].setValue(480)
    select(resize.controls["resampling"], "bilinear")
    select(channel.controls["source"], "G")
    select(channel.controls["target"], "G")
    select(channel.controls["channel_operation"], "swap")
    dialog.accept()
    assert "channel" in dialog.error_label.text()
    select(channel.controls["target"], "A")
    cleanup.controls["radius"].setValue(12)
    cleanup.controls["alpha_threshold"].setValue(42)
    select(convert.controls["format"], "TIFF")
    dialog.name_edit.setText("  Export  ")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.recipe() == {"name": "Export", "steps": [
        {"operation": "resize", "width": 640, "height": 480, "resampling": "bilinear"},
        {"operation": "channel", "source": "G", "target": "A", "channel_operation": "swap"},
        {"operation": "edge_cleanup", "radius": 12, "alpha_threshold": 42},
        {"operation": "convert", "format": "TIFF"}]}


def test_reference_modes_browse_and_restore_drafts(make_dialog):
    dialog = make_dialog({"name": "Reference", "steps": [
        {"operation": "alpha_transfer", "reference_path": "/ref.png"}]})
    editor = dialog._editors[0]
    with patch("src.ui.converter_recipe_dialog.QFileDialog.getOpenFileName",
               return_value=("/new.png", "")):
        editor.browse_button.click()
    select(editor.reference_kind, "reference_folder")
    assert editor.reference_path.text() == ""
    with patch("src.ui.converter_recipe_dialog.QFileDialog.getExistingDirectory",
               return_value="/reference-tree"):
        editor.browse_button.click()
    select(editor.controls["placement"], "stretch")
    select(editor.controls["resampling"], "smooth")
    assert dialog.recipe()["steps"][0] == {
        "operation": "alpha_transfer", "reference_folder": "/reference-tree",
        "placement": "stretch", "resampling": "smooth"}
    select(editor.reference_kind, "reference_path")
    assert editor.reference_path.text() == "/new.png"
    select(editor.reference_kind, "reference_folder")
    assert editor.reference_path.text() == "/reference-tree"
    editor.reference_path.clear()
    dialog.accept()
    assert "alpha-transfer" in dialog.error_label.text()


def test_empty_and_step_limit_validation(make_dialog):
    dialog = make_dialog({"name": "Limit", "steps": []})
    dialog.accept()
    assert "1–16" in dialog.error_label.text()
    for _ in range(16):
        dialog.add_button.click()
    assert not dialog.add_button.isEnabled()
    dialog.name_edit.clear()
    dialog.accept()
    assert "names" in dialog.error_label.text()


def test_tooltip_registration_for_static_and_dynamic_controls(make_dialog):
    dialog = make_dialog({"name": "Tips", "steps": [
        {"operation": "alpha_transfer", "reference_folder": "/refs"}]})

    class Manager:
        def __init__(self):
            self.widgets = {}

        def register(self, widget, key):
            self.widgets[widget] = key

    manager = Manager()
    dialog.register_tooltips(manager)
    assert manager.widgets[dialog.name_edit] == "conv_recipe_name"
    assert manager.widgets[dialog._editors[0].reference_kind] == "conv_recipe_reference_kind"
    select(dialog.operation_combo, "channel")
    dialog.add_button.click()
    editor = dialog._editors[-1]
    assert manager.widgets[editor.controls["channel_operation"]] == "conv_recipe_channel_action"
    assert manager.widgets[dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel)] == \
        "conv_recipe_cancel"
    assert dialog.findChild(QScrollArea).widgetResizable()
    assert all(widget.accessibleName() for widget in manager.widgets
               if widget not in (dialog.buttons.button(QDialogButtonBox.StandardButton.Ok),
                                 dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel)))


def test_parent_manager_registers_all_operation_controls(app):
    parent = QWidget()
    parent._tooltip_mgr = TooltipManager(object(), parent=parent)
    dialog = ConverterRecipeDialog({"name": "Tips", "steps": [
        {"operation": "resize", "width": 1, "height": 1},
        {"operation": "alpha_transfer", "reference_path": "/ref.png"},
        {"operation": "channel", "source": "R", "target": "A"},
        {"operation": "edge_cleanup"}, {"operation": "convert", "format": "PNG"}]}, parent)
    try:
        keys = set(parent._tooltip_mgr._widget_keys.values())
        assert len(keys) == 23
        assert all(widget.accessibleDescription() for widget in [
            dialog.name_edit, dialog._editors[0].controls["width"],
            dialog._editors[1].reference_kind, dialog._editors[2].controls["source"],
            dialog._editors[3].controls["radius"], dialog._editors[4].controls["format"],
        ])
    finally:
        dialog.close()
        parent.close()
