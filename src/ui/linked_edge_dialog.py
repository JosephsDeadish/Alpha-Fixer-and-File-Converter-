"""Standalone two-image linked-edge preview and PNG copy export dialog."""
from __future__ import annotations

from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from src.core.atomic_output import staged_output_path
from src.core.linked_edge_correction import (
    EdgeLink, EdgeRef, MAX_IMAGE_PIXELS, correct_linked_edges_batch,
)


class LinkedEdgeDialog(QDialog):
    """Preview one explicitly linked pair of image regions, then save copies.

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
        self._masks = {"shape": {}, "protected": {}}
        layout = QVBoxLayout(self)
        previews = QHBoxLayout()
        self.preview_labels = {}
        self.path_labels = {}
        self.edge_boxes = {}
        self.region_boxes = {}
        self.mask_labels = {}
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
            region_form = QFormLayout()
            self.region_boxes[slot] = {}
            for key, label in (("x", "Region X"), ("y", "Region Y"),
                               ("width", "Region width"), ("height", "Region height")):
                box = QSpinBox()
                box.setRange(0 if key in ("x", "y") else 1, 1)
                box.valueChanged.connect(
                    lambda _value, s=slot: self._region_changed(s))
                self.region_boxes[slot][key] = box
                region_form.addRow(label, box)
            column.addLayout(region_form)
            for kind, title in (("shape", "Shape mask"), ("protected", "Protected mask")):
                row = QHBoxLayout()
                load_mask = QPushButton(f"Load {title.lower()}…")
                load_mask.clicked.connect(
                    lambda checked=False, s=slot, k=kind: self._choose_mask(s, k))
                clear_mask = QPushButton("Clear")
                clear_mask.clicked.connect(
                    lambda checked=False, s=slot, k=kind: self.clear_mask(s, k))
                mask_label = QLabel(f"{title}: none")
                mask_label.setWordWrap(True)
                self.mask_labels[slot, kind] = mask_label
                row.addWidget(load_mask)
                row.addWidget(clear_mask)
                column.addLayout(row)
                column.addWidget(mask_label)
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
            "Select regions and edges. Optional grayscale masks use nonzero pixels "
            "for the shape or protection. Preview before saving PNG copies."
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
                pixmap = QPixmap.fromImage(qimage)
                boxes = self.region_boxes[slot]
                painter = QPainter(pixmap)
                painter.setPen(QPen(QColor("yellow"), 1))
                x = boxes["x"].value() * pixmap.width() / image.width
                y = boxes["y"].value() * pixmap.height() / image.height
                width = boxes["width"].value() * pixmap.width() / image.width
                height = boxes["height"].value() * pixmap.height() / image.height
                painter.drawRect(QRectF(x, y, max(0, width - 1), max(0, height - 1)))
                painter.end()
                self.preview_labels[slot].setPixmap(pixmap)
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
        for kind in self._masks:
            self.clear_mask(slot, kind)
        boxes = self.region_boxes[slot]
        for box in boxes.values():
            box.blockSignals(True)
        boxes["x"].setRange(0, image.width - 1)
        boxes["y"].setRange(0, image.height - 1)
        boxes["x"].setValue(0)
        boxes["y"].setValue(0)
        boxes["width"].setRange(1, image.width)
        boxes["height"].setRange(1, image.height)
        boxes["width"].setValue(image.width)
        boxes["height"].setValue(image.height)
        for box in boxes.values():
            box.blockSignals(False)
        self.path_labels[slot].setText(str(path))
        self._show_image(slot, image)

    def _region_changed(self, slot):
        image = self._images.get(slot)
        if image is not None:
            boxes = self.region_boxes[slot]
            boxes["width"].setMaximum(image.width - boxes["x"].value())
            boxes["height"].setMaximum(image.height - boxes["y"].value())
        self._invalidate()

    def load_mask(self, slot: str, kind: str, path: str) -> None:
        """Load an image-sized grayscale shape or protection mask."""
        if slot not in self.preview_labels or kind not in self._masks:
            raise ValueError("Invalid image slot or mask kind")
        if slot not in self._images:
            raise ValueError("Load an image before its mask")
        with Image.open(path) as source:
            if source.size != self._images[slot].size:
                raise ValueError("Mask dimensions must match the image")
            mask = source.convert("L")
        self._invalidate()
        old = self._masks[kind].get(slot)
        self._masks[kind][slot] = mask
        if old is not None:
            old.close()
        self.mask_labels[slot, kind].setText(f"{kind.title()} mask: {path}")

    def clear_mask(self, slot: str, kind: str) -> None:
        if slot not in self.preview_labels or kind not in self._masks:
            raise ValueError("Invalid image slot or mask kind")
        mask = self._masks[kind].pop(slot, None)
        if mask is not None:
            mask.close()
            self._invalidate()
        self.mask_labels[slot, kind].setText(f"{kind.title()} mask: none")

    def refresh_preview(self) -> None:
        """Compute a fresh preview from original source snapshots."""
        if len(self._images) != 2:
            raise ValueError("Load both images before previewing")

        def edge_ref(slot):
            region = {key: box.value() for key, box in self.region_boxes[slot].items()}
            return EdgeRef(slot, region, self.edge_boxes[slot].currentText(),
                           self._masks["shape"].get(slot))

        results = correct_linked_edges_batch(
            self._images,
            [EdgeLink(edge_ref("first"), edge_ref("second"),
                      self.reverse_alignment.isChecked())],
            blend_width=self.blend_width.value(), strength=self.strength.value(),
            protected=self._masks["protected"],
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

    def _choose_mask(self, slot, kind):
        path, _ = QFileDialog.getOpenFileName(self, f"Load {kind} mask")
        if path:
            try:
                self.load_mask(slot, kind, path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load mask", str(exc))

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
        images = (list(self._results.values()) + list(self._images.values())
                  + [mask for masks in self._masks.values() for mask in masks.values()])
        self._results.clear()
        self._images.clear()
        self._paths.clear()
        for masks in self._masks.values():
            masks.clear()
        for image in images:
            image.close()
        for slot in self.preview_labels:
            self.save_buttons[slot].setEnabled(False)
            self.preview_labels[slot].clear()
            self.preview_labels[slot].setText("No preview")
            self.path_labels[slot].setText("No image loaded")
            for kind in self._masks:
                self.mask_labels[slot, kind].setText(f"{kind.title()} mask: none")

    def closeEvent(self, event):
        self._release_images()
        super().closeEvent(event)

    def done(self, result):
        self._release_images()
        super().done(result)
