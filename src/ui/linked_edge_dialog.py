"""Standalone two-image linked-edge preview and PNG copy export dialog."""
from __future__ import annotations

from pathlib import Path

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from src.core.atomic_output import staged_output_path
from src.core.linked_edge_correction import (
    EdgeLink, EdgeRef, MAX_IMAGE_PIXELS, correct_linked_edges_batch,
)


class LinkedEdgeDialog(QDialog):
    """Preview one explicitly linked pair of full-image edges, then save copies.

    The dialog is standalone; a future caller may construct and execute it.
    No changes are made to input files. Export is PNG-only and refuses to
    overwrite any existing file.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Linked Edge Correction")
        self._images = {}
        self._paths = {}
        self._results = {}
        layout = QVBoxLayout(self)
        previews = QHBoxLayout()
        self.preview_labels = {}
        self.path_labels = {}
        self.edge_boxes = {}
        self.save_buttons = {}
        for slot in ("first", "second"):
            column = QVBoxLayout()
            load = QPushButton(f"Load {slot} image…")
            load.clicked.connect(lambda checked=False, s=slot: self._choose_image(s))
            column.addWidget(load)
            path_label = QLabel("No image loaded")
            path_label.setWordWrap(True)
            column.addWidget(path_label)
            self.path_labels[slot] = path_label
            preview = QLabel("No preview")
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setMinimumSize(220, 180)
            column.addWidget(preview)
            self.preview_labels[slot] = preview
            edge = QComboBox()
            edge.addItems(["left", "right", "top", "bottom"])
            edge.setCurrentText("right" if slot == "first" else "left")
            edge.currentIndexChanged.connect(self._invalidate)
            self.edge_boxes[slot] = edge
            column.addWidget(QLabel("Linked edge"))
            column.addWidget(edge)
            save = QPushButton(f"Save {slot} corrected copy…")
            save.setEnabled(False)
            save.clicked.connect(lambda checked=False, s=slot: self._choose_save(s))
            self.save_buttons[slot] = save
            column.addWidget(save)
            previews.addLayout(column)
        layout.addLayout(previews)
        form = QFormLayout()
        self.blend_width = QSpinBox()
        self.blend_width.setRange(1, 1024)
        self.blend_width.setValue(1)
        self.blend_width.valueChanged.connect(self._invalidate)
        form.addRow("Blend distance (pixels)", self.blend_width)
        self.strength = QDoubleSpinBox()
        self.strength.setRange(0, 1)
        self.strength.setSingleStep(0.1)
        self.strength.setValue(1)
        self.strength.valueChanged.connect(self._invalidate)
        form.addRow("Strength", self.strength)
        self.reverse_alignment = QCheckBox("Reverse alignment")
        self.reverse_alignment.toggled.connect(self._invalidate)
        form.addRow(self.reverse_alignment)
        layout.addLayout(form)
        self.preview_button = QPushButton("Preview correction")
        self.preview_button.clicked.connect(self._preview_clicked)
        layout.addWidget(self.preview_button)
        layout.addWidget(QLabel(
            "Select one edge on each image. Preview before saving each PNG copy."
        ))

    def _invalidate(self, *_args):
        for image in self._results.values():
            image.close()
        self._results = {}
        for button in self.save_buttons.values():
            button.setEnabled(False)
        for slot, image in self._images.items():
            self._show_image(slot, image)

    def _show_image(self, slot, image):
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
                self.preview_labels[slot].setPixmap(QPixmap.fromImage(qimage))
            finally:
                rgba.close()
        finally:
            thumbnail.close()

    def load_image(self, slot: str, path: str) -> None:
        """Load a source image into ``first`` or ``second`` without modifying it."""
        if slot not in self.preview_labels:
            raise ValueError("Invalid image slot")
        with Image.open(path) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ValueError(f"Image exceeds the {MAX_IMAGE_PIXELS:,}-pixel limit")
            image = source.convert("RGBA")
        self._invalidate()
        old_image = self._images.get(slot)
        self._images[slot] = image
        self._paths[slot] = str(path)
        if old_image is not None:
            old_image.close()
        self.path_labels[slot].setText(str(path))
        self._show_image(slot, image)

    def refresh_preview(self) -> None:
        """Compute a fresh preview from original source snapshots."""
        if len(self._images) != 2:
            raise ValueError("Load both images before previewing")

        def edge_ref(slot):
            image = self._images[slot]
            region = {"x": 0, "y": 0, "width": image.width, "height": image.height}
            return EdgeRef(slot, region, self.edge_boxes[slot].currentText())

        results = correct_linked_edges_batch(
            self._images,
            [EdgeLink(edge_ref("first"), edge_ref("second"),
                      self.reverse_alignment.isChecked())],
            blend_width=self.blend_width.value(), strength=self.strength.value(),
        )
        self._invalidate()
        self._results = results
        for slot, image in results.items():
            self._show_image(slot, image)
            self.save_buttons[slot].setEnabled(True)

    def save_copy(self, slot: str, path: str) -> None:
        """Save a preview as a new PNG, refusing to replace existing files."""
        if slot not in self._results:
            raise ValueError("Preview the correction before saving")
        destination = Path(path)
        if destination.suffix.lower() != ".png":
            raise ValueError("Corrected copies must use a .png filename")
        with staged_output_path(destination, overwrite=False) as staged:
            self._results[slot].save(staged, format="PNG")

    def _choose_image(self, slot):
        path, _ = QFileDialog.getOpenFileName(self, "Load texture image")
        if path:
            try:
                self.load_image(slot, path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load image", str(exc))

    def _preview_clicked(self):
        try:
            self.refresh_preview()
        except (OSError, ValueError, MemoryError) as exc:
            QMessageBox.warning(self, "Cannot preview correction", str(exc))

    def _choose_save(self, slot):
        source = Path(self._paths[slot])
        suggested = str(source.with_name(source.stem + "_corrected.png"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Save corrected copy", suggested, "PNG image (*.png)"
        )
        if path:
            try:
                self.save_copy(slot, path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Cannot save corrected copy", str(exc))

    def _release_images(self):
        images = list(self._results.values()) + list(self._images.values())
        self._results.clear()
        self._images.clear()
        self._paths.clear()
        for image in images:
            image.close()
        for slot in self.preview_labels:
            self.save_buttons[slot].setEnabled(False)
            self.preview_labels[slot].clear()
            self.preview_labels[slot].setText("No preview")
            self.path_labels[slot].setText("No image loaded")

    def closeEvent(self, event):
        self._release_images()
        super().closeEvent(event)

    def done(self, result):
        self._release_images()
        super().done(result)
