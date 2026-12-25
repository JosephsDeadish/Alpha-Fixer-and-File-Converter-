"""Standalone seed-based atlas region selection dialog."""
from __future__ import annotations

from copy import deepcopy

import numpy as np
from PIL import Image, ImageDraw, UnidentifiedImageError
from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from src.core.seed_color_region import (
    MAX_SEED_IMAGE_PIXELS, MAX_SEED_REGION_RUNS, detect_seed_color_region,
)


def _qimage(image: Image.Image) -> QImage:
    data = image.tobytes("raw", "RGBA")
    return QImage(data, image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


class _RegionCanvas(QWidget):
    seed_clicked = pyqtSignal(int, int)
    stroke_point = pyqtSignal(int, int)
    stroke_started = pyqtSignal(int, int)
    stroke_finished = pyqtSignal()

    def __init__(self, parent=None, *, allow_manual_correction=True):
        super().__init__(parent)
        self._image = QImage()
        self._overlay = QImage()
        self._painting = False
        self._allow_manual_correction = allow_manual_correction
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
                if (self._allow_manual_correction
                        and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                    self._painting = True
                    self.stroke_started.emit(x, y)
                else:
                    self.seed_clicked.emit(x, y)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._painting:
            rect = self.image_rect()
            point = event.position()
            if (not rect.isEmpty() and rect.left() <= point.x() < rect.right()
                    and rect.top() <= point.y() < rect.bottom()):
                x = int((point.x() - rect.left()) * self._image.width() / rect.width())
                y = int((point.y() - rect.top()) * self._image.height() / rect.height())
                self.stroke_point.emit(x, y)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._painting = False
            self.stroke_finished.emit()
        super().mouseReleaseEvent(event)


class SeedColorRegionDialog(QDialog):
    """Choose one region without changing the source image.

    Call set_image(PIL_image) or load_image(path), then exec(). If the result is
    Accepted, selected_region() returns a defensive copy of the atlas-compatible
    region dictionary in original image coordinates; otherwise discard it.
    The caller retains ownership of any image passed to set_image().
    Callers must make protected pixels transparent in the copy passed to
    set_image; manual additions honor that alpha mask.
    """

    def __init__(self, parent=None, *, allow_manual_correction=True):
        super().__init__(parent)
        self.setWindowTitle("Select Connected Color Region")
        self.resize(720, 600)
        self._image: Image.Image | None = None
        self._display = QImage()
        self._seed: tuple[int, int] | None = None
        self._region: dict | None = None
        self._manual_add: Image.Image | None = None
        self._manual_erase: Image.Image | None = None
        self._selection_cache_key = None
        self._detected_region = None
        self._last_correction_point = None
        self._allow_manual_correction = bool(allow_manual_correction)

        layout = QVBoxLayout(self)
        instructions = QLabel(
            "Load an image, then click a pixel. The cyan overlay previews its "
            "4- or 8-connected region; fully transparent pixels are excluded. "
            "Shift-drag to add or remove pixels manually."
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
        self.texture_mode = QCheckBox("Match local pattern and material texture")
        self.texture_mode.setToolTip(
            "Compare bounded local-average color and luminance texture features "
            "instead of requiring individual pixels to match the seed color."
        )
        self.texture_tolerance = QSpinBox()
        self.texture_tolerance.setRange(0, 255)
        self.texture_tolerance.setValue(18)
        self.texture_tolerance.setToolTip(
            "Allow this much difference in local luminance texture; color drift "
            "still bounds the local average and alpha tolerance remains active."
        )
        self.texture_tolerance.setEnabled(False)
        self.connectivity = QComboBox()
        self.connectivity.addItem("4-connected (edge neighbors)", 4)
        self.connectivity.addItem("8-connected (include diagonal neighbors)", 8)
        self.connectivity.setAccessibleName("Region selection connectivity")
        self.connectivity.setToolTip(
            "Choose whether diagonal pixels can join the same region. Four-connected "
            "growth remains the default; neighbor-step limits still apply when enabled."
        )
        form.addRow("&Color drift / tolerance:", self.color_tolerance)
        form.addRow("&Alpha tolerance:", self.alpha_tolerance)
        form.addRow(self.gradient_mode)
        form.addRow("&Neighbor color step:", self.gradient_tolerance)
        form.addRow(self.texture_mode)
        form.addRow("&Local texture tolerance:", self.texture_tolerance)
        form.addRow("Connectivity:", self.connectivity)
        self.manual_mode = QComboBox()
        self.manual_mode.addItems(("Add pixels", "Remove pixels"))
        self.manual_brush = QSpinBox()
        self.manual_brush.setRange(1, 64)
        self.manual_brush.setValue(4)
        form.addRow("Shift-paint correction:", self.manual_mode)
        form.addRow("Correction brush radius:", self.manual_brush)
        self.manual_mode.setVisible(self._allow_manual_correction)
        self.manual_brush.setVisible(self._allow_manual_correction)
        if not self._allow_manual_correction:
            self.manual_mode.setEnabled(False)
            self.manual_brush.setEnabled(False)
        layout.addLayout(form)
        self.canvas = _RegionCanvas(
            allow_manual_correction=self._allow_manual_correction,
        )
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
        self.canvas.stroke_point.connect(self._paint_correction)
        self.canvas.stroke_started.connect(self._start_correction)
        self.canvas.stroke_finished.connect(self._finish_correction)
        self.color_tolerance.valueChanged.connect(self._update_selection)
        self.alpha_tolerance.valueChanged.connect(self._update_selection)
        self.gradient_mode.toggled.connect(self.gradient_tolerance.setEnabled)
        self.gradient_mode.toggled.connect(self._update_selection)
        self.gradient_tolerance.valueChanged.connect(self._update_selection)
        self.texture_mode.toggled.connect(self.texture_tolerance.setEnabled)
        self.texture_mode.toggled.connect(self._update_selection)
        self.texture_tolerance.valueChanged.connect(self._update_selection)
        self.connectivity.currentIndexChanged.connect(self._update_selection)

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
        self._selection_cache_key = None
        self._detected_region = None
        self._last_correction_point = None
        if self._manual_add is not None:
            self._manual_add.close()
        if self._manual_erase is not None:
            self._manual_erase.close()
        self._manual_add = Image.new("L", copied.size, 0)
        self._manual_erase = Image.new("L", copied.size, 0)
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
        self._selection_cache_key = None
        self._detected_region = None
        self._last_correction_point = None
        if self._manual_add is not None:
            self._manual_add.paste(0, (0, 0, *self._manual_add.size))
        if self._manual_erase is not None:
            self._manual_erase.paste(0, (0, 0, *self._manual_erase.size))
        self._update_selection()

    def _start_correction(self, x: int, y: int) -> None:
        self._last_correction_point = None
        self._paint_correction(x, y)

    def _finish_correction(self) -> None:
        self._last_correction_point = None

    def _paint_correction(self, x: int, y: int) -> None:
        if (not self._allow_manual_correction or self._image is None
                or self._seed is None):
            return
        target = (
            self._manual_add if self.manual_mode.currentIndex() == 0
            else self._manual_erase
        )
        other = (
            self._manual_erase if target is self._manual_add
            else self._manual_add
        )
        radius = self.manual_brush.value()
        previous = self._last_correction_point or (x, y)
        line_width = radius * 2 + 1
        ImageDraw.Draw(target).line(
            (previous, (x, y)), fill=255, width=line_width, joint="curve",
        )
        ImageDraw.Draw(other).line(
            (previous, (x, y)), fill=0, width=line_width, joint="curve",
        )
        for px, py in (previous, (x, y)):
            box = (px - radius, py - radius, px + radius + 1, py + radius + 1)
            ImageDraw.Draw(target).ellipse(box, fill=255)
            ImageDraw.Draw(other).ellipse(box, fill=0)
        self._last_correction_point = (x, y)
        self._update_selection()

    def _region_from_membership(self, membership: np.ndarray) -> dict | None:
        ys, xs = np.nonzero(membership)
        if not len(xs):
            return None
        top, bottom = int(ys.min()), int(ys.max()) + 1
        left, right = int(xs.min()), int(xs.max()) + 1
        runs = []
        for row in range(top, bottom):
            columns = np.flatnonzero(membership[row, left:right])
            if not len(columns):
                continue
            breaks = np.flatnonzero(np.diff(columns) > 1)
            starts = np.concatenate(([columns[0]], columns[breaks + 1]))
            ends = np.concatenate((columns[breaks], [columns[-1]]))
            for start, end in zip(starts, ends):
                if len(runs) >= MAX_SEED_REGION_RUNS:
                    raise ValueError(
                        f"region exceeds the {MAX_SEED_REGION_RUNS:,}-run limit"
                    )
                runs.append([row - top, int(start), int(end) + 1])
        return {
            "x": left, "y": top, "width": right - left, "height": bottom - top,
            "mask_runs": runs,
        }

    def _update_selection(self) -> None:
        if self._image is None or self._seed is None:
            return
        cache_key = (
            self._seed, self.color_tolerance.value(), self.alpha_tolerance.value(),
            self.gradient_tolerance.value() if self.gradient_mode.isChecked() else None,
            self.texture_tolerance.value() if self.texture_mode.isChecked() else None,
            self.connectivity.currentData(),
        )
        if cache_key != self._selection_cache_key:
            try:
                self._detected_region = detect_seed_color_region(
                    self._image, self._seed,
                    color_tolerance=cache_key[1], alpha_tolerance=cache_key[2],
                    gradient_tolerance=cache_key[3],
                    texture_tolerance=cache_key[4],
                    connectivity=cache_key[5],
                )
            except ValueError as error:
                self._region = None
                self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
                self.canvas.set_images(self._display)
                self.status.setText(f"Could not select region: {error}")
                return
            self._selection_cache_key = cache_key
        region = self._detected_region
        if region is None:
            self._region = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.canvas.set_images(self._display)
            self.status.setText("The selected pixel is fully transparent. Choose another pixel.")
            return

        pixels = np.asarray(self._image)
        membership = np.zeros(pixels.shape[:2], dtype=bool)
        for row, left, right in region["mask_runs"]:
            membership[region["y"] + row,
                       region["x"] + left:region["x"] + right] = True
        if self._manual_add is not None and self._manual_erase is not None:
            membership |= (
                (np.asarray(self._manual_add) != 0)
                & (pixels[:, :, 3] != 0)
            )
            membership &= np.asarray(self._manual_erase) == 0
        try:
            region = self._region_from_membership(membership)
        except ValueError as error:
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.status.setText(
                f"Correction exceeds the region complexity limit: {error}. "
                "Remove some pixels and retry."
            )
            return
        if region is None:
            self._region = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.status.setText("Manual correction removed every selected pixel.")
            self.canvas.set_images(self._display)
            return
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
        self._selection_cache_key = None
        self._detected_region = None
        if self._manual_add is not None:
            self._manual_add.close()
            self._manual_add = None
        if self._manual_erase is not None:
            self._manual_erase.close()
            self._manual_erase = None
        self._display = QImage()
        self.canvas.set_images(self._display)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.status.setText("Load an image to begin.")
        super().done(result)
