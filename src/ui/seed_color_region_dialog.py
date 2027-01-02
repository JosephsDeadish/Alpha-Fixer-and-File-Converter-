"""Standalone seed-based atlas region selection dialog."""
from __future__ import annotations

from bisect import bisect_left
from copy import deepcopy
from itertools import islice

import numpy as np
from PIL import Image, ImageDraw, UnidentifiedImageError
from PyQt6.QtCore import QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QProgressDialog, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from src.core.seed_color_region import (
    MAX_SEED_IMAGE_PIXELS, MAX_SEED_REGION_RUNS, SeedSelectionCancelled,
    detect_seed_color_region, rank_seed_color_candidates,
)
from .linked_edge_dialog import _ResponsiveAtlasDialog


_REFINEMENT_CHUNK_WIDTH = 4096


def _refinement_changes(image, region, connectivity, expand, checkpoint):
    """Return changed horizontal runs, using bounded row chunks and a one-pixel halo."""
    width, height = image.size
    rows = {}
    for row, left, right in region["mask_runs"]:
        rows.setdefault(region["y"] + row, []).append(
            (region["x"] + left, region["x"] + right)
        )
    for runs in rows.values():
        runs.sort()
    output_rows = sorted({
        y + dy for y in rows for dy in ((-1, 0, 1) if expand else (0,))
        if 0 <= y + dy < height
    })
    changes = []
    output_count = 0
    output_end = None
    work = 0

    def append_changes(y, start, bits):
        boundaries = np.flatnonzero(np.diff(np.r_[False, bits, False]))
        for left, right in zip(boundaries[::2], boundaries[1::2]):
            left, right = start + int(left), start + int(right)
            if changes and changes[-1][0] == y and changes[-1][2] == left:
                changes[-1] = (y, changes[-1][1], right)
            else:
                changes.append((y, left, right))

    for y in output_rows:
        spans = []
        source_rows = (y - 1, y, y + 1) if expand else (y,)
        for source_y in source_rows:
            for left, right in rows.get(source_y, ()):
                spans.append((max(0, left - int(expand)),
                              min(width, right + int(expand))))
        merged = []
        for left, right in sorted(spans):
            if merged and left <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
            else:
                merged.append((left, right))
        for span_left, span_right in merged:
            for start in range(span_left, span_right, _REFINEMENT_CHUNK_WIDTH):
                end = min(span_right, start + _REFINEMENT_CHUNK_WIDTH)
                tile = np.zeros((3, end - start + 2), dtype=bool)
                for index, source_y in enumerate((y - 1, y, y + 1)):
                    runs = rows.get(source_y, ())
                    first = max(0, bisect_left(runs, (start - 1,)) - 1)
                    for left, right in islice(runs, first, None):
                        if left >= end + 1:
                            break
                        left, right = max(left, start - 1), min(right, end + 1)
                        if left < right:
                            tile[index, left - start + 1:right - start + 1] = True
                center = tile[1, 1:-1]
                neighbors = [tile[0, 1:-1], tile[2, 1:-1],
                             tile[1, :-2], tile[1, 2:]]
                if connectivity == 8:
                    neighbors += [tile[0, :-2], tile[0, 2:],
                                  tile[2, :-2], tile[2, 2:]]
                refined = center.copy()
                for neighbor in neighbors:
                    if expand:
                        refined |= neighbor
                    else:
                        refined &= neighbor
                if expand:
                    with image.crop((start, y, end, y + 1)) as crop:
                        with crop.getchannel("A") as alpha:
                            refined &= np.asarray(alpha).reshape(-1) != 0
                boundaries = np.flatnonzero(np.diff(np.r_[False, refined, False]))
                for left, right in zip(boundaries[::2], boundaries[1::2]):
                    left, right = start + int(left), start + int(right)
                    if output_end != (y, left):
                        output_count += 1
                        if output_count > MAX_SEED_REGION_RUNS:
                            raise ValueError(
                                f"region exceeds the {MAX_SEED_REGION_RUNS:,}-run limit"
                            )
                    output_end = (y, right)
                append_changes(y, start, refined != center)
                work += 1
                if work % 32 == 0:
                    checkpoint()
    checkpoint()
    return changes, output_count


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
        self._keyboard_pixel = None
        self.setMinimumSize(300, 220)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Image region preview")
        self.setAccessibleDescription(
            "Click a pixel, or use arrow keys and press Enter or Space to select it."
        )
        self.setToolTip(self.accessibleDescription())

    def set_images(self, image: QImage, overlay: QImage | None = None) -> None:
        if image.cacheKey() != self._image.cacheKey():
            self._keyboard_pixel = None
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
            if self.hasFocus() and self._keyboard_pixel is not None:
                x, y = self._keyboard_pixel
                px = rect.left() + (x + .5) * rect.width() / self._image.width()
                py = rect.top() + (y + .5) * rect.height() / self._image.height()
                painter.setPen(QColor("yellow"))
                painter.drawLine(int(px - 6), int(py), int(px + 6), int(py))
                painter.drawLine(int(px), int(py - 6), int(px), int(py + 6))

    def keyPressEvent(self, event):
        if self._image.isNull():
            super().keyPressEvent(event)
            return
        x, y = self._keyboard_pixel or (self._image.width() // 2, self._image.height() // 2)
        moves = {
            Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1),
        }
        if event.key() in moves:
            dx, dy = moves[event.key()]
            self._keyboard_pixel = (max(0, min(self._image.width() - 1, x + dx)),
                                    max(0, min(self._image.height() - 1, y + dy)))
            self.update()
            event.accept()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._keyboard_pixel = (x, y)
            self.seed_clicked.emit(x, y)
            self.update()
            event.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            rect = self.image_rect()
            point = event.position()
            if (not rect.isEmpty() and rect.left() <= point.x() < rect.right()
                    and rect.top() <= point.y() < rect.bottom()):
                x = int((point.x() - rect.left()) * self._image.width() / rect.width())
                y = int((point.y() - rect.top()) * self._image.height() / rect.height())
                self._keyboard_pixel = (x, y)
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


class SeedColorRegionDialog(_ResponsiveAtlasDialog):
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
        self._candidate_options = []
        self._selected_candidate_index = -1
        self._candidate_key = None
        self._user_selected_candidate = False
        self._last_correction_point = None
        self._selection_progress = None
        self._refinement_progress = None
        self._selection_in_progress_key = None
        self._selection_refresh_pending = False
        self._pending_done_result = None
        self._allow_manual_correction = bool(allow_manual_correction)

        layout, outer = self._create_scrolling_body()
        instructions = QLabel(
            "Load an image, then click a pixel. The cyan overlay previews its "
            "4- or 8-connected region; fully transparent pixels are excluded. "
            "Use arrow keys and Enter on the preview to select without a mouse."
            + (" Shift-drag to add or remove pixels manually."
               if self._allow_manual_correction else "")
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        row = QHBoxLayout()
        self.load_button = QPushButton("Load Image…")
        self.load_button.clicked.connect(self._choose_image)
        row.addWidget(self.load_button)
        row.addStretch()
        layout.addLayout(row)
        self.canvas = _RegionCanvas(
            allow_manual_correction=self._allow_manual_correction,
        )
        layout.addWidget(self.canvas, 1)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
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
        self.gradient_mode = QCheckBox("Grow across local color changes")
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
        self.texture_mode = QCheckBox("Match local material texture")
        self.texture_mode.setToolTip(
            "Compare local-average color, luminance texture and reliable pattern "
            "direction instead of requiring individual pixels to match the seed color."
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
        self.sensitivity = QSlider(Qt.Orientation.Horizontal)
        self.sensitivity.setRange(25, 200)
        self.sensitivity.setValue(100)
        self.sensitivity.setAccessibleName("Material segmentation sensitivity")
        self.sensitivity_value = QLabel("100%")
        sensitivity_row = QHBoxLayout()
        sensitivity_row.addWidget(self.sensitivity, 1)
        sensitivity_row.addWidget(self.sensitivity_value)
        form.addRow("&Color drift / tolerance:", self.color_tolerance)
        form.addRow("&Alpha tolerance:", self.alpha_tolerance)
        form.addRow(self.gradient_mode)
        form.addRow("&Neighbor color step:", self.gradient_tolerance)
        form.addRow(self.texture_mode)
        form.addRow("&Local texture tolerance:", self.texture_tolerance)
        form.addRow("Connectivity:", self.connectivity)
        form.addRow("Candidate sensitivity:", sensitivity_row)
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
        self.candidates = QListWidget()
        self.candidates.setAccessibleName("Confidence-ranked material candidates")
        self.candidates.setMaximumHeight(96)
        layout.addWidget(QLabel("Candidate previews · heuristic confidence"))
        layout.addWidget(self.candidates)
        self.reject_candidate_button = QPushButton("Reject selected candidate")
        self.reject_candidate_button.setEnabled(False)
        layout.addWidget(self.reject_candidate_button)
        refinement_row = QHBoxLayout()
        self.expand_button = QPushButton("Expand mask 1 px")
        self.contract_button = QPushButton("Contract mask 1 px")
        refinement_help = (
            "Change the current mask by one pixel using the selected connectivity. "
            "Transparent and protected pixels cannot be added. Refinement does not "
            "follow material boundaries. Existing corrections are retained."
        )
        for button in (self.expand_button, self.contract_button):
            button.setToolTip(refinement_help)
            button.setEnabled(False)
            button.setVisible(self._allow_manual_correction)
            refinement_row.addWidget(button)
        layout.addLayout(refinement_row)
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
        outer.addWidget(self.buttons)
        self.canvas.seed_clicked.connect(self._select_seed)
        self.candidates.currentRowChanged.connect(self._select_candidate)
        self.reject_candidate_button.clicked.connect(self._reject_candidate)
        self.expand_button.clicked.connect(lambda: self._refine_mask(expand=True))
        self.contract_button.clicked.connect(lambda: self._refine_mask(expand=False))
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
        self.sensitivity.valueChanged.connect(self._update_sensitivity_label)
        self.sensitivity.valueChanged.connect(self._update_selection)

    def _update_sensitivity_label(self, value: int) -> None:
        self.sensitivity_value.setText(f"{value}%")

    def _clear_selection(self) -> None:
        if self._refinement_progress is not None:
            self._refinement_progress.cancel()
        self._seed = None
        self._region = None
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.expand_button.setEnabled(False)
        self.contract_button.setEnabled(False)
        self.canvas.set_images(self._display)

    def set_image(self, image: Image.Image) -> None:
        """Copy a Pillow image for selection; raise ValueError on invalid input."""
        self._clear_selection()
        if not isinstance(image, Image.Image):
            raise ValueError("image must be a Pillow image")
        width, height = image.size
        if width < 1 or height < 1 or width * height > MAX_SEED_IMAGE_PIXELS:
            raise ValueError(
                f"Image exceeds the {MAX_SEED_IMAGE_PIXELS:,}-pixel limit for atlas selection"
            )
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
        self._candidate_options = []
        self._selected_candidate_index = -1
        self._candidate_key = None
        self._user_selected_candidate = False
        self.candidates.clear()
        self.reject_candidate_button.setEnabled(False)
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
        self._candidate_options = []
        self._selected_candidate_index = -1
        self._candidate_key = None
        self._user_selected_candidate = False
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
        for row in np.flatnonzero(membership.any(axis=1)):
            columns = np.flatnonzero(membership[row, left:right])
            breaks = np.flatnonzero(np.diff(columns) > 1)
            starts = np.concatenate(([columns[0]], columns[breaks + 1]))
            ends = np.concatenate((columns[breaks], [columns[-1]]))
            for start, end in zip(starts, ends):
                if len(runs) >= MAX_SEED_REGION_RUNS:
                    raise ValueError(
                        f"region exceeds the {MAX_SEED_REGION_RUNS:,}-run limit"
                    )
                runs.append([int(row) - top, int(start), int(end) + 1])
        return {
            "x": left, "y": top, "width": right - left, "height": bottom - top,
            "mask_runs": runs,
        }

    def _refine_mask(self, *, expand: bool) -> None:
        if (not self._allow_manual_correction or self._image is None
                or self._region is None or self._selection_progress is not None
                or self._refinement_progress is not None):
            return
        progress = QProgressDialog("Refining mask…", "Cancel", 0, 0, self)
        progress.setWindowTitle("Refining Atlas Region")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        self._refinement_progress = progress
        image, region = self._image, self._region
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.expand_button.setEnabled(False)
        self.contract_button.setEnabled(False)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(progress.show)
        timer.start(350)

        def checkpoint():
            QApplication.processEvents()
            if progress.wasCanceled():
                raise SeedSelectionCancelled()

        try:
            changes, output_count = _refinement_changes(
                image, region, self.connectivity.currentData(),
                expand, checkpoint,
            )
            if not changes:
                self.status.setText("The mask cannot be changed further in that direction.")
                return
            if not output_count:
                self.status.setText("Cannot contract the mask to an empty selection.")
                return
            for y, left, right in changes:
                box = (left, y, right, y + 1)
                self._manual_add.paste(255 if expand else 0, box)
                self._manual_erase.paste(0 if expand else 255, box)
        except SeedSelectionCancelled:
            if self._image is image and self._region is region:
                self.status.setText("Mask refinement cancelled. Selection unchanged.")
            return
        except ValueError as error:
            self.status.setText(f"Could not refine mask: {error}. Selection unchanged.")
            return
        finally:
            timer.stop()
            timer.deleteLater()
            progress.close()
            progress.deleteLater()
            self._refinement_progress = None
            pending_result = self._pending_done_result
            self._pending_done_result = None
            if pending_result is not None:
                self.done(pending_result)
                return
            if self._image is image and self._region is region:
                enabled = self._selection_progress is None
                self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(enabled)
                self.expand_button.setEnabled(enabled and self._allow_manual_correction)
                self.contract_button.setEnabled(enabled and self._allow_manual_correction)
        self._update_selection()

    def _update_selection(self) -> None:
        if self._refinement_progress is not None:
            self._refinement_progress.cancel()
        if self._image is None or self._seed is None:
            return
        cache_key = (
            self._seed, self.color_tolerance.value(), self.alpha_tolerance.value(),
            self.gradient_tolerance.value() if self.gradient_mode.isChecked() else None,
            self.texture_tolerance.value() if self.texture_mode.isChecked() else None,
            self.connectivity.currentData(), self.sensitivity.value(),
        )
        if self._selection_progress is not None:
            if cache_key != self._selection_in_progress_key:
                self._selection_refresh_pending = True
                self._selection_progress.cancel()
            return
        if cache_key != self._selection_cache_key:
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.expand_button.setEnabled(False)
            self.contract_button.setEnabled(False)
            progress = QProgressDialog(
                "Preparing region candidates…", "Cancel", 0,
                max(1, (self._image.height + 7) * 3), self,
            )
            progress.setWindowTitle("Selecting Atlas Region")
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setAutoClose(False)
            progress.setAutoReset(False)
            self._selection_progress = progress
            self._selection_in_progress_key = cache_key
            progress_timer = QTimer(self)
            progress_timer.setSingleShot(True)
            progress_timer.timeout.connect(progress.show)
            progress_timer.start(350)

            def report_progress(completed, total):
                if progress.wasCanceled():
                    return
                progress.setLabelText(
                    f"Analyzing connected pixels… "
                    f"{min(100, completed * 100 // max(1, total))}%"
                )
                progress.setValue(min(progress.maximum(), completed))
                QApplication.processEvents()

            try:
                previous_key = (
                    self._candidate_options[self._selected_candidate_index]["label"]
                    if 0 <= self._selected_candidate_index < len(self._candidate_options)
                    else None
                )
                self._candidate_options = rank_seed_color_candidates(
                    self._image, self._seed,
                    color_tolerance=cache_key[1], alpha_tolerance=cache_key[2],
                    gradient_tolerance=cache_key[3],
                    texture_tolerance=cache_key[4],
                    **({"direction_tolerance": 64} if cache_key[4] is not None else {}),
                    connectivity=cache_key[5], sensitivity=cache_key[6],
                    detector=detect_seed_color_region,
                    cancel_check=progress.wasCanceled,
                    progress_callback=report_progress,
                )
            except SeedSelectionCancelled:
                self._region = None
                self._detected_region = None
                self._candidate_options = []
                self._selected_candidate_index = -1
                self._selection_cache_key = None
                self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
                self.canvas.set_images(self._display)
                self.status.setText(
                    "Selection cancelled. Choose the seed again to restart."
                )
                return
            except ValueError as error:
                self._region = None
                self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
                self.canvas.set_images(self._display)
                self.status.setText(f"Could not select region: {error}")
                return
            finally:
                progress_timer.stop()
                progress_timer.deleteLater()
                progress.close()
                progress.deleteLater()
                self._selection_progress = None
                self._selection_in_progress_key = None
                pending_result = self._pending_done_result
                self._pending_done_result = None
                if pending_result is not None:
                    self.done(pending_result)
                    return
                if self._selection_refresh_pending:
                    self._selection_refresh_pending = False
                    self._update_selection()
                    return
            self._candidate_key = cache_key
            self._selection_cache_key = cache_key
            self.candidates.blockSignals(True)
            self.candidates.clear()
            for candidate in self._candidate_options:
                self.candidates.addItem(
                    f"{candidate['label']} · {candidate['confidence']}% · "
                    f"{candidate['pixels']:,} px"
                )
            preferred = next((
                index for index, candidate in enumerate(self._candidate_options)
                if candidate["label"] == previous_key
            ), -1) if self._user_selected_candidate else -1
            if preferred < 0:
                preferred = next(
                    (
                        index for index, candidate
                        in enumerate(self._candidate_options)
                        if candidate["label"] == "Balanced"
                    ),
                    0 if self._candidate_options else -1,
                )
            self.candidates.setCurrentRow(preferred)
            self.candidates.blockSignals(False)
            self._selected_candidate_index = preferred
            self.reject_candidate_button.setEnabled(preferred >= 0)
        region = (
            self._candidate_options[self._selected_candidate_index]["region"]
            if 0 <= self._selected_candidate_index < len(self._candidate_options)
            else None
        )
        self._detected_region = region
        if region is None:
            self._region = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.expand_button.setEnabled(False)
            self.contract_button.setEnabled(False)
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
            self.expand_button.setEnabled(False)
            self.contract_button.setEnabled(False)
            self.status.setText(
                f"Correction exceeds the region complexity limit: {error}. "
                "Remove some pixels and retry."
            )
            return
        if region is None:
            self._region = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.expand_button.setEnabled(False)
            self.contract_button.setEnabled(False)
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
        can_refine = self._allow_manual_correction
        self.expand_button.setEnabled(can_refine)
        self.contract_button.setEnabled(can_refine)
        candidate = self._candidate_options[self._selected_candidate_index]
        rank = 1 + sorted(
            item["confidence"] for item in self._candidate_options
        )[::-1].index(candidate["confidence"])
        self.status.setText(
            f"Seed ({self._seed[0]}, {self._seed[1]}): "
            f"region ({x}, {y}), {region['width']} × {region['height']}. "
            f"Candidate heuristic confidence {candidate['confidence']}%, ranked {rank} of "
            f"{len(self._candidate_options)}; review other candidates or correct "
            "the mask. The score does not assess corrections or predict semantics."
        )

    def _select_candidate(self, index: int) -> None:
        if index < 0 or index >= len(self._candidate_options):
            return
        self._selected_candidate_index = index
        self._user_selected_candidate = True
        self._update_selection()

    def _reject_candidate(self) -> None:
        if self._refinement_progress is not None:
            self._refinement_progress.cancel()
        index = self._selected_candidate_index
        if not 0 <= index < len(self._candidate_options):
            return
        self._candidate_options.pop(index)
        self._selection_cache_key = self._candidate_key
        self.candidates.blockSignals(True)
        self.candidates.takeItem(index)
        next_index = min(index, self.candidates.count() - 1)
        self.candidates.setCurrentRow(next_index)
        self.candidates.blockSignals(False)
        self._selected_candidate_index = next_index
        self._user_selected_candidate = False
        self.reject_candidate_button.setEnabled(next_index >= 0)
        if next_index < 0:
            self._region = None
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            self.expand_button.setEnabled(False)
            self.contract_button.setEnabled(False)
            self.canvas.set_images(self._display)
            self.status.setText(
                "All candidates were rejected. Adjust sensitivity or cancel."
            )
        else:
            self._update_selection()

    def selected_region(self) -> dict | None:
        """Return a detached region dictionary, or None when no region is selected."""
        return deepcopy(self._region)

    def selected_seed(self) -> tuple[int, int] | None:
        """Return the accepted seed coordinates without exposing mutable state."""
        return tuple(self._seed) if self._region is not None and self._seed is not None else None

    def selected_confidence(self) -> int | None:
        """Return the selected candidate's heuristic confidence, if accepted."""
        if 0 <= self._selected_candidate_index < len(self._candidate_options):
            return self._candidate_options[self._selected_candidate_index]["confidence"]
        return None

    def accept(self) -> None:
        if (self._region is not None
                and self.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
                and self._selection_progress is None
                and self._refinement_progress is None):
            super().accept()

    def done(self, result: int) -> None:
        if self._refinement_progress is not None:
            self._refinement_progress.cancel()
            self._pending_done_result = result
            return
        if self._selection_progress is not None:
            self._selection_progress.cancel()
            self._pending_done_result = result
            return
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
        self.expand_button.setEnabled(False)
        self.contract_button.setEnabled(False)
        self.status.setText("Load an image to begin.")
        super().done(result)
