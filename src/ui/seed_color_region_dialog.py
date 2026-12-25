"""Standalone seed-based atlas region selection dialog."""
from __future__ import annotations

from copy import deepcopy

import numpy as np
from PIL import Image, UnidentifiedImageError
from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from src.core.seed_color_region import MAX_SEED_IMAGE_PIXELS, detect_seed_color_region


def _qimage(image: Image.Image) -> QImage:
    data = image.tobytes("raw", "RGBA")
    return QImage(data, image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


class _RegionCanvas(QWidget):
    seed_clicked = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._image = QImage()
        self._overlay = QImage()
        self.setMinimumSize(300, 220)
        self.setAccessibleName("Image region preview")
        self.setToolTip("Click a pixel to select its connected color region.")

    def set_images(self, image: QImage, overlay: QImage | None = None) -> None:
        self._image = image
        self._overlay = overlay if overlay is not None else QImage()
        self.update()

    def image_rect(self) -> QRectF:
        if self._image.isNull() or self.width() <= 0 or self.height() <= 0:
            return QRectF()
        scale = min(self.width() / self._image.width(),
                    self.height() / self._image.height())
        width, height = self._image.width() * scale, self._image.height() * scale
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2,
                      width, height)

    def paintEvent(self, event):
        painter = QPainter(self)
        tile = 12
        for y in range(0, self.height(), tile):
            for x in range(0, self.width(), tile):
                color = QColor(210, 210, 210) if (x // tile + y // tile) % 2 else QColor(245, 245, 245)
                painter.fillRect(x, y, tile, tile, color)
        rect = self.image_rect()
        if not rect.isEmpty():
            painter.drawImage(rect, self._image)
            if not self._overlay.isNull():
                painter.drawImage(rect, self._overlay)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            rect = self.image_rect()
            point = event.position()
            if (not rect.isEmpty() and rect.left() <= point.x() < rect.right()
                    and rect.top() <= point.y() < rect.bottom()):
                x = int((point.x() - rect.left()) * self._image.width() / rect.width())
                y = int((point.y() - rect.top()) * self._image.height() / rect.height())
                self.seed_clicked.emit(x, y)
                event.accept()
                return
        super().mousePressEvent(event)


class SeedColorRegionDialog(QDialog):
    """Choose one region without changing the source image.

    Call set_image(PIL_image) or load_image(path), then exec(). If the result is
    Accepted, selected_region() returns a defensive copy of the atlas-compatible
    region dictionary in original image coordinates; otherwise discard it.
    The caller retains ownership of any image passed to set_image().
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Connected Color Region")
        self.resize(720, 600)
        self._image: Image.Image | None = None
        self._display = QImage()
        self._seed: tuple[int, int] | None = None
        self._region: dict | None = None

        layout = QVBoxLayout(self)
        instructions = QLabel(
            "Load an image, then click a pixel. The cyan overlay previews its "
            "four-connected region; fully transparent pixels are excluded."
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        row = QHBoxLayout()
        self.load_button = QPushButton("Load Image…")
        self.load_button.clicked.connect(self._choose_image)
        row.addWidget(self.load_button)
        row.addStretch()
        layout.addLayout(row)
        form = QFormLayout()
        self.color_tolerance = QSpinBox()
        self.color_tolerance.setRange(0, 255)
        self.color_tolerance.setToolTip(
            "Maximum per-channel RGB drift from the seed. In local-gradient mode "
            "this bounds accumulated drift; in seed mode it is the selection tolerance."
        )
        self.alpha_tolerance = QSpinBox()
        self.alpha_tolerance.setRange(0, 255)
        self.alpha_tolerance.setValue(255)
        self.alpha_tolerance.setToolTip("Maximum alpha difference from the seed.")
        self.gradient_mode = QCheckBox("Grow across local color changes (textured regions)")
        self.gradient_mode.setToolTip(
            "Allow gradual color variation while still stopping at local edges. "
            "The color tolerance remains a hard bound from the seed."
        )
        self.gradient_tolerance = QSpinBox()
        self.gradient_tolerance.setRange(0, 255)
        self.gradient_tolerance.setValue(12)
        self.gradient_tolerance.setToolTip(
            "Largest per-channel RGB difference allowed between neighboring pixels."
        )
        self.gradient_tolerance.setEnabled(False)
        form.addRow("&Color drift / tolerance:", self.color_tolerance)
        form.addRow("&Alpha tolerance:", self.alpha_tolerance)
        form.addRow(self.gradient_mode)
        form.addRow("&Neighbor color step:", self.gradient_tolerance)
        layout.addLayout(form)
        self.canvas = _RegionCanvas()
        layout.addWidget(self.canvas, 1)
        self.status = QLabel("Load an image to begin.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.canvas.seed_clicked.connect(self._select_seed)
        self.color_tolerance.valueChanged.connect(self._update_selection)
        self.alpha_tolerance.valueChanged.connect(self._update_selection)
        self.gradient_mode.toggled.connect(self.gradient_tolerance.setEnabled)
        self.gradient_mode.toggled.connect(self._update_selection)
        self.gradient_tolerance.valueChanged.connect(self._update_selection)

    def _clear_selection(self) -> None:
        self._seed = None
        self._region = None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.canvas.set_images(self._display)

    def set_image(self, image: Image.Image) -> None:
        """Copy a Pillow image for selection; raise ValueError on invalid input."""
        self._clear_selection()
        if not isinstance(image, Image.Image):
            raise ValueError("image must be a Pillow image")
        width, height = image.size
        if width < 1 or height < 1 or width * height > MAX_SEED_IMAGE_PIXELS:
            raise ValueError(f"Image exceeds the {MAX_SEED_IMAGE_PIXELS:,}-pixel limit")
        copied = image.convert("RGBA")
        try:
            display = _qimage(copied)
        except Exception:
            copied.close()
            raise
        if self._image is not None:
            self._image.close()
        self._image = copied
        self._display = display
        self._clear_selection()
        self.status.setText(f"Image {width} × {height}. Click a pixel to select a region.")

    def load_image(self, path) -> bool:
        """Load the first image frame from a path; return False on failure."""
        try:
            with Image.open(path) as image:
                self.set_image(image)
        except (OSError, ValueError, EOFError, SyntaxError,
                UnidentifiedImageError, Image.DecompressionBombError) as error:
            self._clear_selection()
            self.status.setText(f"Could not load image: {error}")
            return False
        return True

    def _choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Image", "", "Images (*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg *.gif);;All files (*)"
        )
        if path:
            self.load_image(path)

    def _select_seed(self, x: int, y: int) -> None:
        self._seed = (x, y)
        self._update_selection()

    def _update_selection(self) -> None:
        if self._image is None or self._seed is None:
            return
        self._region = None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.canvas.set_images(self._display)
        try:
            region = detect_seed_color_region(
                self._image, self._seed, color_tolerance=self.color_tolerance.value(),
                alpha_tolerance=self.alpha_tolerance.value(),
                gradient_tolerance=(self.gradient_tolerance.value()
                                    if self.gradient_mode.isChecked() else None),
            )
        except ValueError as error:
            self.status.setText(f"Could not select region: {error}")
            return
        if region is None:
            self.status.setText("The selected pixel is fully transparent. Choose another pixel.")
            return

        pixels = np.asarray(self._image)
        overlay = np.zeros_like(pixels)
        overlay[:, :, :3] = (0, 220, 255)
        x, y = region["x"], region["y"]
        for row, left, right in region["mask_runs"]:
            alpha = pixels[y + row, x + left:x + right, 3].astype(np.uint16)
            overlay[y + row, x + left:x + right, 3] = (alpha * 120 // 255).astype(np.uint8)
        overlay_image = Image.fromarray(overlay, "RGBA")
        try:
            self.canvas.set_images(self._display, _qimage(overlay_image))
        finally:
            overlay_image.close()
        self._region = region
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        self.status.setText(
            f"Seed ({self._seed[0]}, {self._seed[1]}): "
            f"region ({x}, {y}), {region['width']} × {region['height']}."
        )

    def selected_region(self) -> dict | None:
        """Return a detached region dictionary, or None when no region is selected."""
        return deepcopy(self._region)

    def selected_seed(self) -> tuple[int, int] | None:
        """Return the accepted seed coordinates without exposing mutable state."""
        return tuple(self._seed) if self._region is not None and self._seed is not None else None

    def accept(self) -> None:
        if self._region is not None:
            super().accept()

    def done(self, result: int) -> None:
        if result != QDialog.DialogCode.Accepted:
            self._region = None
            self._seed = None
        if self._image is not None:
            self._image.close()
            self._image = None
        self._display = QImage()
        self.canvas.set_images(self._display)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.status.setText("Load an image to begin.")
        super().done(result)
