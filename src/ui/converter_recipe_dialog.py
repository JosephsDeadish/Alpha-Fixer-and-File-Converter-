"""Visual editor for the Converter's ordered recipes."""
from __future__ import annotations

from copy import deepcopy

from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QScrollArea,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..core.conversion_recipes import validate_recipe
from ..core.file_converter import SUPPORTED_OUTPUT_FORMATS


_OPERATIONS = {
    "resize": "Resize",
    "alpha_transfer": "Transfer alpha",
    "channel": "Channel operation",
    "edge_cleanup": "Clean transparent edges",
    "convert": "Convert format",
}
_DEFAULTS = {
    "resize": {"width": 256, "height": 256, "resampling": "lanczos"},
    "alpha_transfer": {"reference_path": "", "placement": "fit", "resampling": "nearest"},
    "channel": {"source": "R", "target": "A", "channel_operation": "copy"},
    "edge_cleanup": {"radius": 4, "alpha_threshold": 0},
    "convert": {"format": "PNG"},
}


def _combo(values, current, name, tip):
    widget = QComboBox()
    for label, value in values:
        widget.addItem(label, value)
    widget.setCurrentIndex(widget.findData(current))
    widget.setAccessibleName(name)
    widget.setToolTip(tip)
    return widget


def _spin(minimum, maximum, value, name, tip):
    widget = QSpinBox()
    widget.setRange(minimum, maximum)
    widget.setValue(value)
    widget.setAccessibleName(name)
    widget.setToolTip(tip)
    return widget


class _StepEditor(QWidget):
    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.operation = step["operation"]
        values = {**_DEFAULTS[self.operation], **step}
        self.controls = {}
        form = QFormLayout(self)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        def combo(key, label, options, tip):
            control = _combo(options, values[key], label, tip)
            self.controls[key] = control
            form.addRow(label, control)

        def spin(key, label, minimum, maximum, tip):
            control = _spin(minimum, maximum, values[key], label, tip)
            self.controls[key] = control
            form.addRow(label, control)

        if self.operation == "resize":
            spin("width", "Width (pixels)", 1, 65535, "Output width in pixels.")
            spin("height", "Height (pixels)", 1, 65535, "Output height in pixels.")
            combo("resampling", "Resampling", [(v.title(), v) for v in
                  ("nearest", "bilinear", "bicubic", "lanczos")],
                  "Interpolation used to resize the image.")
        elif self.operation == "alpha_transfer":
            folder = "reference_folder" in step
            self.reference_kind = _combo(
                [("Single image", "reference_path"), ("Reference folder", "reference_folder")],
                "reference_folder" if folder else "reference_path", "Reference source type",
                "Choose one reference image or a folder of matching reference images.",
            )
            form.addRow("Reference source", self.reference_kind)
            self.reference_path = QLineEdit(step.get(
                "reference_folder" if folder else "reference_path", ""
            ))
            self._reference_values = {"reference_path": "", "reference_folder": ""}
            self._reference_kind = self.reference_kind.currentData()
            self._reference_values[self._reference_kind] = self.reference_path.text()
            self.reference_kind.currentIndexChanged.connect(self._reference_kind_changed)
            self.reference_path.setAccessibleName("Alpha reference path")
            self.reference_path.setToolTip("Reference image or folder used to supply alpha.")
            self.browse_button = QPushButton("Browse…")
            self.browse_button.setAccessibleName("Browse for alpha reference")
            self.browse_button.setToolTip("Choose the alpha reference image or folder.")
            self.browse_button.clicked.connect(self._browse_reference)
            form.addRow("Reference path", self.reference_path)
            form.addRow("", self.browse_button)
            combo("placement", "Placement", [(v.title(), v) for v in
                  ("fit", "fill", "stretch", "native")],
                  "How the reference is positioned relative to the source.")
            combo("resampling", "Resampling", [(v.title(), v) for v in
                  ("nearest", "smooth")], "Interpolation used for the reference alpha.")
        elif self.operation == "channel":
            combo("source", "Source channel", [(v, v) for v in "RGBA"],
                  "Channel to copy from or swap.")
            combo("target", "Target channel", [(v, v) for v in "RGBA"],
                  "Channel to receive the result.")
            combo("channel_operation", "Channel action", [("Copy", "copy"), ("Swap", "swap")],
                  "Copy or swap the selected channels; swapping requires different channels.")
        elif self.operation == "edge_cleanup":
            spin("radius", "Radius", 1, 64, "Maximum distance used for edge cleanup.")
            spin("alpha_threshold", "Alpha threshold", 0, 254,
                 "Pixels at or below this alpha value are treated as transparent.")
        elif self.operation == "convert":
            combo("format", "Output format", [(v, v) for v in sorted(SUPPORTED_OUTPUT_FORMATS)],
                  "Format for the final conversion step.")

    def _reference_kind_changed(self):
        self._reference_values[self._reference_kind] = self.reference_path.text()
        self._reference_kind = self.reference_kind.currentData()
        self.reference_path.setText(self._reference_values[self._reference_kind])

    def _browse_reference(self):
        if self.reference_kind.currentData() == "reference_folder":
            path = QFileDialog.getExistingDirectory(self, "Choose reference folder",
                                                    self.reference_path.text())
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Choose reference image",
                                                  self.reference_path.text(),
                                                  "Images (*.*)")
        if path:
            self.reference_path.setText(path)

    def value(self):
        result = {"operation": self.operation}
        for key, control in self.controls.items():
            result[key] = control.currentData() if isinstance(control, QComboBox) else control.value()
        if self.operation == "alpha_transfer":
            result[self.reference_kind.currentData()] = self.reference_path.text()
        return result

    def register_tooltips(self, manager):
        keys = {
            "resize": {"width": "width", "height": "height",
                       "resampling": "resize_resampling"},
            "alpha_transfer": {"placement": "placement", "resampling": "alpha_resampling"},
            "channel": {"source": "channel_source", "target": "channel_target",
                        "channel_operation": "channel_action"},
            "edge_cleanup": {"radius": "cleanup_radius", "alpha_threshold": "cleanup_threshold"},
            "convert": {"format": "format"},
        }
        for field, suffix in keys[self.operation].items():
            manager.register(self.controls[field], "conv_recipe_" + suffix)
        if self.operation == "alpha_transfer":
            manager.register(self.reference_kind, "conv_recipe_reference_kind")
            manager.register(self.reference_path, "conv_recipe_reference_path")
            manager.register(self.browse_button, "conv_recipe_reference_browse")


class ConverterRecipeDialog(QDialog):
    """Edit a detached recipe; ``recipe()`` returns validated normalized data."""

    def __init__(self, recipe, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Conversion Recipe")
        self._editors = []
        self._tooltip_manager = getattr(parent.window(), "_tooltip_mgr", None) if parent else None
        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        layout = QVBoxLayout(content)

        form = QFormLayout()
        self.name_edit = QLineEdit(recipe.get("name", "Untitled recipe"))
        self.name_edit.setAccessibleName("Recipe name")
        self.name_edit.setToolTip("Name this recipe using 1–80 characters.")
        form.addRow("Recipe name", self.name_edit)
        layout.addLayout(form)
        guidance = QLabel("Steps run in order. Format conversion, if present, must be last.")
        guidance.setWordWrap(True)
        layout.addWidget(guidance)
        self.step_list = QListWidget()
        self.step_list.setAccessibleName("Recipe steps in execution order")
        self.step_list.setToolTip("Select a step to edit its settings below.")
        self.step_list.setMinimumHeight(100)
        layout.addWidget(self.step_list)

        add_row = QHBoxLayout()
        self.operation_combo = _combo([(label, key) for key, label in _OPERATIONS.items()],
                                      "resize", "Operation to add", "Choose a step to add.")
        self.add_button = QPushButton("Add step")
        self.add_button.setAccessibleName("Add recipe step")
        self.add_button.setToolTip("Add the selected operation before any final conversion.")
        add_row.addWidget(self.operation_combo, 1)
        add_row.addWidget(self.add_button)
        layout.addLayout(add_row)
        move_row = QHBoxLayout()
        self.remove_button = QPushButton("Remove")
        self.up_button = QPushButton("Move up")
        self.down_button = QPushButton("Move down")
        for button, name, tip in (
            (self.remove_button, "Remove selected step", "Remove the selected recipe step."),
            (self.up_button, "Move selected step up", "Move the selected step earlier."),
            (self.down_button, "Move selected step down", "Move the selected step later."),
        ):
            button.setAccessibleName(name)
            button.setToolTip(tip)
            move_row.addWidget(button)
        layout.addLayout(move_row)
        self.editor_stack = QStackedWidget()
        self.empty_label = QLabel("Add a step to edit its settings.")
        self.editor_stack.addWidget(self.empty_label)
        layout.addWidget(self.editor_stack)
        layout.addStretch()

        self.error_label = QLabel()
        self.error_label.setAccessibleName("Recipe validation error")
        self.error_label.setWordWrap(True)
        root.addWidget(self.error_label)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.cancel_button = self.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.ok_button.setAccessibleName("Save conversion recipe")
        self.cancel_button.setAccessibleName("Cancel recipe editing")
        self.ok_button.setToolTip("Save the recipe after validating its settings.")
        self.cancel_button.setToolTip("Discard changes to this recipe.")
        root.addWidget(self.buttons)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.add_button.clicked.connect(self._add_step)
        self.remove_button.clicked.connect(self._remove_step)
        self.up_button.clicked.connect(lambda: self._move_step(-1))
        self.down_button.clicked.connect(lambda: self._move_step(1))
        self.step_list.currentRowChanged.connect(self._selection_changed)
        self.operation_combo.currentIndexChanged.connect(self._update_buttons)

        if self._tooltip_manager is not None:
            self.register_tooltips(self._tooltip_manager)
        for step in deepcopy(recipe.get("steps", [])):
            self._insert_step(len(self._editors), step)
        self.step_list.setCurrentRow(0 if self._editors else -1)
        self._selection_changed(self.step_list.currentRow())
        screen = parent.screen() if parent is not None else QApplication.primaryScreen()
        if screen is not None:
            size = screen.availableGeometry().size()
            self.resize(min(540, size.width()), min(650, size.height()))

    def _insert_step(self, index, step):
        editor = _StepEditor(step, self.editor_stack)
        if self._tooltip_manager is not None:
            editor.register_tooltips(self._tooltip_manager)
        self._editors.insert(index, editor)
        self.editor_stack.addWidget(editor)
        self.step_list.insertItem(index, _OPERATIONS[editor.operation])

    def register_tooltips(self, manager):
        """Register static and existing dynamic controls with the application manager."""
        self._tooltip_manager = manager
        for widget, suffix in (
            (self.name_edit, "name"), (self.step_list, "steps"),
            (self.operation_combo, "operation"), (self.add_button, "add"),
            (self.remove_button, "remove_step"), (self.up_button, "move_up"),
            (self.down_button, "move_down"),
            (self.ok_button, "accept"), (self.cancel_button, "cancel"),
        ):
            manager.register(widget, "conv_recipe_" + suffix)
        for editor in self._editors:
            editor.register_tooltips(manager)

    def _add_step(self):
        operation = self.operation_combo.currentData()
        if len(self._editors) >= 16 or (
            operation == "convert" and any(e.operation == "convert" for e in self._editors)
        ):
            return
        index = len(self._editors)
        if operation != "convert" and index and self._editors[-1].operation == "convert":
            index -= 1
        self._insert_step(index, {"operation": operation, **_DEFAULTS[operation]})
        self.step_list.setCurrentRow(index)
        self._update_buttons()

    def _remove_step(self):
        row = self.step_list.currentRow()
        if row < 0:
            return
        editor = self._editors.pop(row)
        self.step_list.takeItem(row)
        self.editor_stack.removeWidget(editor)
        editor.deleteLater()
        self.step_list.setCurrentRow(min(row, len(self._editors) - 1))
        self._selection_changed(self.step_list.currentRow())

    def _move_step(self, direction):
        row = self.step_list.currentRow()
        target = row + direction
        if not (0 <= row < len(self._editors) and 0 <= target < len(self._editors)):
            return
        if self._editors[row].operation == "convert" or self._editors[target].operation == "convert":
            return
        self._editors[row], self._editors[target] = self._editors[target], self._editors[row]
        item = self.step_list.takeItem(row)
        self.step_list.insertItem(target, item)
        self.step_list.setCurrentRow(target)

    def _selection_changed(self, row):
        self.editor_stack.setCurrentWidget(self._editors[row] if 0 <= row < len(self._editors)
                                           else self.empty_label)
        self._update_buttons()

    def _update_buttons(self, *_args):
        row = self.step_list.currentRow()
        count = len(self._editors)
        selected = 0 <= row < count
        self.remove_button.setEnabled(selected)
        self.up_button.setEnabled(selected and row > 0 and
                                  self._editors[row].operation != "convert" and
                                  self._editors[row - 1].operation != "convert")
        self.down_button.setEnabled(selected and row + 1 < count and
                                    self._editors[row].operation != "convert" and
                                    self._editors[row + 1].operation != "convert")
        self.add_button.setEnabled(count < 16 and not (
            self.operation_combo.currentData() == "convert" and
            any(e.operation == "convert" for e in self._editors)
        ))

    def recipe(self):
        return validate_recipe({
            "name": self.name_edit.text(),
            "steps": [editor.value() for editor in self._editors],
        })

    def accept(self):
        try:
            self.recipe()
        except ValueError as error:
            self.error_label.setText(str(error))
            self.error_label.setFocus()
            return
        self.error_label.clear()
        super().accept()
