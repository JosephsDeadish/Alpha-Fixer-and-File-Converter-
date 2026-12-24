"""Standalone continuous planar material preview and PNG-copy export dialog."""
from __future__ import annotations

from pathlib import Path

from PIL import Image
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from src.core.atomic_output import staged_output_path
from src.core.continuous_material import MAX_TOTAL_SOURCE_PIXELS, apply_continuous_material


class ContinuousMaterialDialog(QDialog):
    """Load two source images and one material, preview, then export PNG copies.

    The dialog is standalone so a caller can integrate it into a larger
    workspace later. It exposes rectangular per-image regions and integer
    planar origins, a shared material transform, and overwrite-safe PNG saves.
    """

    _SLOTS = ("first", "second")
    _PREVIEW_DELAY_MS = 250

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Continuous Planar Material")
        self._images = {}
        self._paths = {}
        self._material = None
        self._material_path = None
        self._results = {}
        self.preview_labels = {}
        self.path_labels = {}
        self.origin_x = {}
        self.origin_y = {}
        self.region_x = {}
        self.region_y = {}
        self.region_width = {}
        self.region_height = {}
        self.save_buttons = {}
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(self._PREVIEW_DELAY_MS)
        self._preview_timer.timeout.connect(self._update_live_preview)

        dialog_layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        dialog_layout.addWidget(scroll)
        root = QVBoxLayout(content)
        columns = QHBoxLayout()
        for slot in self._SLOTS:
            column = QVBoxLayout()
            load = QPushButton(f"Load {slot} source image…")
            load.clicked.connect(lambda checked=False, selected=slot: self._choose_source(selected))
            column.addWidget(load)
            path = QLabel("No image loaded")
            path.setWordWrap(True)
            column.addWidget(path)
            self.path_labels[slot] = path
            preview = QLabel("Source preview")
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setMinimumSize(220, 160)
            column.addWidget(preview)
            self.preview_labels[slot] = preview

            form = QFormLayout()
            self.origin_x[slot] = self._integer_control(-1_000_000, 1_000_000)
            self.origin_y[slot] = self._integer_control(-1_000_000, 1_000_000)
            self.region_x[slot] = self._integer_control(0, 0)
            self.region_y[slot] = self._integer_control(0, 0)
            self.region_width[slot] = self._integer_control(1, 1)
            self.region_height[slot] = self._integer_control(1, 1)
            form.addRow("Shared origin X", self.origin_x[slot])
            form.addRow("Shared origin Y", self.origin_y[slot])
            form.addRow("Region X", self.region_x[slot])
            form.addRow("Region Y", self.region_y[slot])
            form.addRow("Region width", self.region_width[slot])
            form.addRow("Region height", self.region_height[slot])
            column.addLayout(form)
            save = QPushButton(f"Save {slot} PNG copy…")
            save.setEnabled(False)
            save.clicked.connect(lambda checked=False, selected=slot: self._choose_save(selected))
            column.addWidget(save)
            self.save_buttons[slot] = save
            columns.addLayout(column)

        material_column = QVBoxLayout()
        load_material = QPushButton("Load material image…")
        load_material.clicked.connect(self._choose_material)
        material_column.addWidget(load_material)
        self.material_path_label = QLabel("No material loaded")
        self.material_path_label.setWordWrap(True)
        material_column.addWidget(self.material_path_label)
        self.material_preview = QLabel("Material preview")
        self.material_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.material_preview.setMinimumSize(220, 160)
        material_column.addWidget(self.material_preview)
        columns.addLayout(material_column)
        root.addLayout(columns)

        option_columns = QHBoxLayout()
        options = QFormLayout()
        self.mapping_box = QComboBox()
        self.mapping_box.addItems(("Repeat planar material", "Fit material once"))
        options.addRow("Planar mapping", self.mapping_box)
        self.scale_box = QDoubleSpinBox()
        self.scale_box.setRange(0.05, 16)
        self.scale_box.setValue(1)
        self.scale_box.setSingleStep(0.1)
        options.addRow("Repeat scale", self.scale_box)
        self.rotation_box = QDoubleSpinBox()
        self.rotation_box.setRange(-3600, 3600)
        self.rotation_box.setSuffix("°")
        options.addRow("Rotation", self.rotation_box)
        self.offset_x = self._integer_control(-1_000_000, 1_000_000)
        self.offset_y = self._integer_control(-1_000_000, 1_000_000)
        options.addRow("Pattern offset X", self.offset_x)
        options.addRow("Pattern offset Y", self.offset_y)
        self.opacity_box = QDoubleSpinBox()
        self.opacity_box.setRange(0, 1)
        self.opacity_box.setSingleStep(0.1)
        self.opacity_box.setValue(1)
        options.addRow("Opacity", self.opacity_box)
        option_columns.addLayout(options)
        advanced = QFormLayout()
        self.shading_box = QCheckBox("Preserve source shading")
        self.shading_box.setChecked(True)
        advanced.addRow("Shading", self.shading_box)
        self.mirror_x = QCheckBox("Alternate horizontal tiles")
        self.mirror_y = QCheckBox("Alternate vertical tiles")
        advanced.addRow("Mirror X", self.mirror_x)
        advanced.addRow("Mirror Y", self.mirror_y)
        self.variation_box = QDoubleSpinBox()
        self.variation_box.setRange(0, 1)
        self.variation_box.setSingleStep(0.1)
        self.variation_box.setToolTip("Deterministic variation between repeated tiles.")
        advanced.addRow("Tile variation", self.variation_box)
        self.direction_box = QDoubleSpinBox()
        self.direction_box.setRange(-3600, 3600)
        self.direction_box.setSuffix("°")
        self.direction_box.setToolTip("Added to rotation to orient the pattern.")
        advanced.addRow("Direction", self.direction_box)
        self.bend_x = QDoubleSpinBox()
        self.bend_y = QDoubleSpinBox()
        for control in (self.bend_x, self.bend_y):
            control.setRange(-1, 1)
            control.setSingleStep(0.1)
        advanced.addRow("Bend X", self.bend_x)
        advanced.addRow("Bend Y", self.bend_y)
        option_columns.addLayout(advanced)
        root.addLayout(option_columns)
        self.live_preview_box = QCheckBox("Live preview")
        self.live_preview_box.setChecked(True)
        root.addWidget(self.live_preview_box)
        self.preview_button = QPushButton("Preview continuous mapping")
        self.preview_button.clicked.connect(self._preview_clicked)
        root.addWidget(self.preview_button)
        self.preview_status = QLabel("Load both sources and a material to preview.")
        self.preview_status.setWordWrap(True)
        root.addWidget(self.preview_status)
        root.addWidget(QLabel(
            "Each source keeps its original size and alpha. Choose adjacent shared "
            "origins for a continuous repeat; exports never replace existing files."
        ))

        for controls in (
            self.origin_x.values(), self.origin_y.values(), self.region_x.values(),
            self.region_y.values(), self.region_width.values(), self.region_height.values(),
        ):
            for control in controls:
                control.valueChanged.connect(self._settings_changed)
        for control in (
            self.mapping_box, self.scale_box, self.rotation_box,
            self.offset_x, self.offset_y, self.opacity_box, self.variation_box,
            self.direction_box, self.bend_x, self.bend_y,
        ):
            signal = control.currentIndexChanged if isinstance(control, QComboBox) else control.valueChanged
            signal.connect(self._settings_changed)
        for control in (self.shading_box, self.mirror_x, self.mirror_y):
            control.toggled.connect(self._settings_changed)
        self.mapping_box.currentIndexChanged.connect(self._update_mapping_controls)
        self.live_preview_box.toggled.connect(self._live_preview_toggled)

    @staticmethod
    def _integer_control(minimum, maximum):
        control = QSpinBox()
        control.setRange(minimum, maximum)
        return control

    def _invalidate(self, *_args):
        for image in self._results.values():
            image.close()
        self._results = {}
        for button in self.save_buttons.values():
            button.setEnabled(False)
        for slot, image in self._images.items():
            self._show_image(self.preview_labels[slot], image)

    def _update_mapping_controls(self, *_args):
        self.variation_box.setEnabled(self.mapping_box.currentIndex() == 0)
        self.variation_box.setToolTip(
            "Deterministic variation between repeated tiles."
            if self.variation_box.isEnabled() else
            "Variation applies only to repeated materials; its value is retained."
        )

    def _settings_changed(self, *_args):
        self._preview_timer.stop()
        self._invalidate()
        if any(slot not in self._images for slot in self._SLOTS) or self._material is None:
            self.preview_status.setText("Load both sources and a material to preview.")
        elif self.live_preview_box.isChecked():
            self.preview_status.setText("Preview pending…")
            self._preview_timer.start()
        else:
            self.preview_status.setText("Settings changed. Preview before saving.")

    def _live_preview_toggled(self, checked):
        self._preview_timer.stop()
        if checked:
            self._settings_changed()
        elif not self._results:
            self.preview_status.setText("Live preview off. Preview before saving.")

    def _update_live_preview(self):
        try:
            self.refresh_preview()
        except (OSError, ValueError, MemoryError) as exc:
            self.preview_status.setText(f"Preview unavailable: {exc}")

    @staticmethod
    def _show_image(label, image):
        thumbnail = image.copy()
        try:
            thumbnail.thumbnail((320, 240))
            rgba = thumbnail.convert("RGBA")
            try:
                data = rgba.tobytes("raw", "RGBA")
                qimage = QImage(
                    data, rgba.width, rgba.height, rgba.width * 4,
                    QImage.Format.Format_RGBA8888,
                ).copy()
                label.setPixmap(QPixmap.fromImage(qimage))
            finally:
                rgba.close()
        finally:
            thumbnail.close()

    @staticmethod
    def _load_rgba(path):
        with Image.open(path) as source:
            if source.width * source.height > MAX_TOTAL_SOURCE_PIXELS:
                raise ValueError(
                    f"Image exceeds the {MAX_TOTAL_SOURCE_PIXELS:,}-pixel working limit"
                )
            return source.convert("RGBA")

    def load_source(self, slot: str, path: str) -> None:
        """Load one source, initially selecting its full image as the region."""
        if slot not in self._SLOTS:
            raise ValueError("Invalid source image slot")
        image = self._load_rgba(path)
        self._invalidate()
        previous = self._images.get(slot)
        self._images[slot] = image
        self._paths[slot] = str(path)
        if previous is not None:
            previous.close()
        self.path_labels[slot].setText(str(path))
        for control, maximum, value in (
            (self.region_x[slot], image.width - 1, 0),
            (self.region_y[slot], image.height - 1, 0),
            (self.region_width[slot], image.width, image.width),
            (self.region_height[slot], image.height, image.height),
        ):
            control.setRange(0 if control in (self.region_x[slot], self.region_y[slot]) else 1,
                             maximum)
            control.setValue(value)
        self._show_image(self.preview_labels[slot], image)
        self._settings_changed()

    def load_material(self, path: str) -> None:
        """Load the shared source material image."""
        image = self._load_rgba(path)
        self._invalidate()
        previous = self._material
        self._material = image
        self._material_path = str(path)
        if previous is not None:
            previous.close()
        self.material_path_label.setText(str(path))
        self._show_image(self.material_preview, image)
        self._settings_changed()

    def refresh_preview(self) -> None:
        """Map one material across the selected regions from original snapshots."""
        self._preview_timer.stop()
        if any(slot not in self._images for slot in self._SLOTS):
            raise ValueError("Load both source images before previewing")
        if self._material is None:
            raise ValueError("Load a material image before previewing")
        regions = {}
        origins = {}
        for slot in self._SLOTS:
            regions[slot] = [{
                "x": self.region_x[slot].value(),
                "y": self.region_y[slot].value(),
                "width": self.region_width[slot].value(),
                "height": self.region_height[slot].value(),
            }]
            origins[slot] = (self.origin_x[slot].value(), self.origin_y[slot].value())
        results = apply_continuous_material(
            self._images,
            regions,
            self._material,
            origins=origins,
            repeat=self.mapping_box.currentIndex() == 0,
            scale=self.scale_box.value(),
            rotation=self.rotation_box.value(),
            offset=(self.offset_x.value(), self.offset_y.value()),
            opacity=self.opacity_box.value(),
            preserve_shading=self.shading_box.isChecked(),
            mirror=(self.mirror_x.isChecked(), self.mirror_y.isChecked()),
            variation=self.variation_box.value() if self.mapping_box.currentIndex() == 0 else 0.0,
            direction=self.direction_box.value(),
            bend=(self.bend_x.value(), self.bend_y.value()),
        )
        self._invalidate()
        self._results = results
        for slot, image in results.items():
            self._show_image(self.preview_labels[slot], image)
            self.save_buttons[slot].setEnabled(True)
        self.preview_status.setText("Preview ready. Save either image as a new PNG copy.")

    def save_copy(self, slot: str, path: str) -> None:
        """Save the current full-size preview as a new PNG without replacement."""
        if slot not in self._results:
            raise ValueError("Preview the mapping before saving")
        destination = Path(path)
        if destination.suffix.lower() != ".png":
            raise ValueError("Mapped copies must use a .png filename")
        with staged_output_path(destination, overwrite=False) as staged:
            self._results[slot].save(staged, format="PNG")

    def _choose_source(self, slot):
        path, _ = QFileDialog.getOpenFileName(self, "Load source texture image")
        if path:
            try:
                self.load_source(slot, path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load source image", str(exc))

    def _choose_material(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load material image")
        if path:
            try:
                self.load_material(path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load material image", str(exc))

    def _preview_clicked(self):
        try:
            self.refresh_preview()
        except (OSError, ValueError, MemoryError) as exc:
            self.preview_status.setText(f"Preview unavailable: {exc}")
            QMessageBox.warning(self, "Cannot preview mapping", str(exc))

    def _choose_save(self, slot):
        source = Path(self._paths[slot])
        suggested = str(source.with_name(source.stem + "_mapped.png"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Save mapped PNG copy", suggested, "PNG image (*.png)"
        )
        if path:
            try:
                self.save_copy(slot, path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Cannot save mapped copy", str(exc))

    def _release_resources(self):
        self._preview_timer.stop()
        self._invalidate()
        for image in (*self._images.values(), *((self._material,) if self._material else ())):
            image.close()
        self._images.clear()
        self._material = None

    def closeEvent(self, event):
        self._release_resources()
        super().closeEvent(event)

    def done(self, result):
        self._release_resources()
        super().done(result)
