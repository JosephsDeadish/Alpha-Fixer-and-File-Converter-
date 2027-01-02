"""Standalone two-image linked-edge preview, project, and PNG export dialog."""
from __future__ import annotations

import math
import json
import os
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from src.core.atomic_output import staged_output_path
from src.core.linked_edge_correction import (
    EdgeLink, EdgeRef, MAX_IMAGE_PIXELS, MAX_LINKS, MAX_SAMPLES,
    correct_linked_edges_batch,
)

_SLOTS = ("first", "second")
_KINDS = ("shape", "protected")
_PROJECT_MAX_BYTES = 2_000_000
_PROJECT_FORMAT = "linked-edge-project"


def _object(value, keys, name):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"Invalid {name}")
    return value


def _number(value, minimum, maximum, name, *, integer=False):
    if (type(value) not in ((int,) if integer else (int, float))
            or not minimum <= value <= maximum
            or (not integer and not math.isfinite(value))):
        raise ValueError(f"Invalid {name}")
    return value


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate project field: {key}")
        result[key] = value
    return result


def _validate_link(link, images):
    keys = [f"{endpoint}_{part}" for endpoint in _SLOTS
            for part in ("image", "edge", "region")]
    _object(link, keys + ["reverse", "alignment", "offset", "wrap"], "link")
    for endpoint in _SLOTS:
        slot = link[endpoint + "_image"]
        edge = link[endpoint + "_edge"]
        if type(slot) is not str or slot not in _SLOTS:
            raise ValueError("Invalid link image")
        if type(edge) is not str or edge not in ("left", "right", "top", "bottom"):
            raise ValueError("Invalid link edge")
        region = _object(link[endpoint + "_region"],
                         ("x", "y", "width", "height"), "region")
        width, height = images[slot].size
        x = _number(region["x"], 0, width - 1, "region x", integer=True)
        y = _number(region["y"], 0, height - 1, "region y", integer=True)
        _number(region["width"], 1, width - x, "region width", integer=True)
        _number(region["height"], 1, height - y, "region height", integer=True)
    if (type(link["reverse"]) is not bool or type(link["wrap"]) is not bool
            or type(link["alignment"]) is not str
            or link["alignment"] not in ("normalized", "start", "center")):
        raise ValueError("Invalid link options")
    _number(link["offset"], -MAX_SAMPLES, MAX_SAMPLES, "link offset", integer=True)


class _ResponsiveAtlasDialog(QDialog):
    """Keep long atlas workflows reachable without exceeding the active screen."""

    def _create_scrolling_body(self):
        outer = QVBoxLayout(self)
        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        body = QWidget()
        self._scroll_area.setWidget(body)
        outer.addWidget(self._scroll_area, 1)
        return QVBoxLayout(body), outer

    def _available_geometry(self):
        screen = self.windowHandle().screen() if self.windowHandle() else None
        if screen is None:
            screen = self.screen()
        return screen.availableGeometry()

    def showEvent(self, event):
        super().showEvent(event)
        available = self._available_geometry()
        frame = self.frameGeometry()
        decoration_width = max(0, frame.width() - self.width())
        decoration_height = max(0, frame.height() - self.height())
        self.resize(min(self.width(), max(1, available.width() - decoration_width)),
                    min(self.height(), max(1, available.height() - decoration_height)))
        frame = self.frameGeometry()
        if not available.contains(frame):
            frame.moveLeft(max(available.left(), min(frame.left(),
                              available.right() - frame.width() + 1)))
            frame.moveTop(max(available.top(), min(frame.top(),
                             available.bottom() - frame.height() + 1)))
            self.move(frame.topLeft())


class LinkedEdgeDialog(_ResponsiveAtlasDialog):
    """Preview one explicitly linked pair of image regions, then save copies.

    The dialog is standalone; a future caller may construct and execute it.
    No changes are made to input files. PNG exports and JSON projects refuse
    to overwrite existing files. Project asset paths are relative where possible.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Linked Edge Correction")
        self._images = {}
        self._paths = {}
        self._results = {}
        self._link_queue = []
        self._masks = {"shape": {}, "protected": {}}
        self._mask_paths = {"shape": {}, "protected": {}}
        layout, outer = self._create_scrolling_body()
        self.resize(800, 700)
        project_buttons = QHBoxLayout()
        self.load_project_button = QPushButton("Load project…")
        self.load_project_button.clicked.connect(self._choose_load_project)
        self.save_project_button = QPushButton("Save project…")
        self.save_project_button.clicked.connect(self._choose_save_project)
        project_buttons.addWidget(self.load_project_button)
        project_buttons.addWidget(self.save_project_button)
        layout.addLayout(project_buttons)
        previews = QHBoxLayout()
        self._previews_layout = previews
        self._preview_columns = []
        self.preview_labels = {}
        self.path_labels = {}
        self.edge_boxes = {}
        self.link_image_boxes = {}
        self.region_boxes = {}
        self.mask_labels = {}
        self.save_buttons = {}
        for slot in ("first", "second"):
            column = QVBoxLayout()
            self._preview_columns.append(column)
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
            preview.setAccessibleName(f"{slot.title()} image preview")
            column.addWidget(preview)
            self.preview_labels[slot] = preview
            image_choice = QComboBox()
            image_choice.setAccessibleName(f"{slot.title()} link endpoint image")
            image_choice.addItem("First image", "first")
            image_choice.addItem("Second image", "second")
            image_choice.setCurrentIndex(0 if slot == "first" else 1)
            image_choice.currentIndexChanged.connect(
                lambda _index, s=slot: self._endpoint_image_changed(s))
            self.link_image_boxes[slot] = image_choice
            column.addWidget(QLabel("Link endpoint image"))
            column.addWidget(image_choice)
            edge = QComboBox()
            edge.setAccessibleName(f"{slot.title()} linked edge")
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
                box.setAccessibleName(f"{slot.title()} {label.lower()}")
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
                clear_mask.setAccessibleName(f"Clear {slot} {title.lower()}")
                load_mask.setAccessibleName(f"Load {slot} {title.lower()}")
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
        self.alignment_box = QComboBox()
        self.alignment_box.addItem("Normalized", "normalized")
        self.alignment_box.addItem("Start", "start")
        self.alignment_box.addItem("Center", "center")
        self.alignment_box.currentIndexChanged.connect(self._invalidate)
        form.addRow("Along-edge alignment", self.alignment_box)
        self.offset_box = QSpinBox()
        self.offset_box.setRange(-MAX_SAMPLES, MAX_SAMPLES)
        self.offset_box.valueChanged.connect(self._invalidate)
        form.addRow("Second-edge offset (pixels)", self.offset_box)
        self.wrap_alignment = QCheckBox("Wrap offset along second edge")
        self.wrap_alignment.toggled.connect(self._invalidate)
        form.addRow(self.wrap_alignment)
        self.color_tolerance_enabled = QCheckBox("Limit color difference")
        self.color_tolerance_enabled.toggled.connect(
            self._color_tolerance_toggled)
        form.addRow(self.color_tolerance_enabled)
        self.color_tolerance_box = QDoubleSpinBox()
        self.color_tolerance_box.setRange(0, math.sqrt(3 * 255 ** 2))
        self.color_tolerance_box.setDecimals(2)
        self.color_tolerance_box.setSingleStep(1)
        self.color_tolerance_box.setEnabled(False)
        self.color_tolerance_box.valueChanged.connect(self._invalidate)
        form.addRow("Maximum RGB distance", self.color_tolerance_box)
        self.unify_corners = QCheckBox("Unify connected seam endpoints")
        self.unify_corners.setToolTip(
            "At full strength, connected unprotected edge endpoints share one "
            "color. Protected pixels and partial-strength blends can remain different."
        )
        self.unify_corners.toggled.connect(self._invalidate)
        form.addRow(self.unify_corners)
        self.anchor_protected = QCheckBox("Match unprotected edges to protected pixels")
        self.anchor_protected.setToolTip(
            "Use a protected pixel's original color as the target for its "
            "unprotected partner. Conflicting links and partial strength can "
            "leave a difference."
        )
        self.anchor_protected.toggled.connect(self._invalidate)
        form.addRow(self.anchor_protected)
        layout.addLayout(form)
        self.link_list = QListWidget()
        self.link_list.setAccessibleName("Queued edge links")
        self.link_list.currentRowChanged.connect(self._queue_selection_changed)
        layout.addWidget(QLabel("Queued edge links"))
        layout.addWidget(self.link_list)
        queue_buttons = QHBoxLayout()
        self._queue_buttons_layout = queue_buttons
        self.add_link_button = QPushButton("Add link")
        self.add_link_button.clicked.connect(self.add_link)
        self.update_link_button = QPushButton("Update selected link")
        self.update_link_button.clicked.connect(self.update_selected_link)
        self.remove_link_button = QPushButton("Remove selected link")
        self.remove_link_button.clicked.connect(self.remove_selected_link)
        queue_buttons.addWidget(self.add_link_button)
        queue_buttons.addWidget(self.update_link_button)
        queue_buttons.addWidget(self.remove_link_button)
        layout.addLayout(queue_buttons)
        self.preview_button = QPushButton("Preview correction")
        self.preview_button.clicked.connect(self._preview_clicked)
        outer.addWidget(self.preview_button)
        instructions = QLabel(
            "Select regions and edges. Optional grayscale masks use nonzero pixels "
            "for the shape or protection. Add links to queue a batch; with an empty "
            "queue, Preview uses the current single-link controls. Alignment, "
            "offset, and wrap are stored per link; color tolerance applies globally. "
            "Projects reference image and mask files; keep them together when moving "
            "a project. Saving creates a new JSON file and never overwrites a file."
        )
        instructions.setWordWrap(True)
        layout.addWidget(instructions)
        self._update_queue_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "_queue_buttons_layout"):
            return
        available = max(0, self.width() - 50)
        columns_width = sum(column.minimumSize().width() for column in self._preview_columns)
        self._previews_layout.setDirection(
            QBoxLayout.Direction.LeftToRight if columns_width + 12 <= available
            else QBoxLayout.Direction.TopToBottom)
        buttons_width = sum(button.minimumSizeHint().width() for button in (
            self.add_link_button, self.update_link_button, self.remove_link_button))
        self._queue_buttons_layout.setDirection(
            QBoxLayout.Direction.LeftToRight if buttons_width + 24 <= available
            else QBoxLayout.Direction.TopToBottom)

    def _update_queue_controls(self):
        ready = len(self._images) == 2
        self.preview_button.setEnabled(ready)
        self.add_link_button.setEnabled(ready)
        selected = ready and self.link_list.currentRow() >= 0
        self.update_link_button.setEnabled(selected)
        self.remove_link_button.setEnabled(selected)

    def _color_tolerance_toggled(self, enabled):
        self.color_tolerance_box.setEnabled(enabled)
        self._invalidate()

    @staticmethod
    def _link_description(link):
        def endpoint(name):
            region = link[name + "_region"]
            return (f'{link[name + "_image"]} [{link[name + "_edge"]}] '
                    f'({region["x"]}, {region["y"]}, '
                    f'{region["width"]}×{region["height"]})')
        options = [link["alignment"]]
        if link["offset"]:
            options.append(f'offset {link["offset"]:+d}')
        if link["wrap"]:
            options.append("wrap")
        if link["reverse"]:
            options.append("reversed")
        return (f"{endpoint('first')} ↔ {endpoint('second')} "
                f"({' · '.join(options)})")

    def _render_link_queue(self, selected_row=-1):
        self.link_list.blockSignals(True)
        self.link_list.clear()
        for link in self._link_queue:
            self.link_list.addItem(QListWidgetItem(self._link_description(link)))
        if 0 <= selected_row < len(self._link_queue):
            self.link_list.setCurrentRow(selected_row)
        self.link_list.blockSignals(False)
        self._update_queue_controls()
        if 0 <= selected_row < len(self._link_queue):
            self._queue_selection_changed(selected_row)

    def _queue_selection_changed(self, row):
        self._update_queue_controls()
        if row < 0 or row >= len(self._link_queue):
            return
        link = self._link_queue[row]
        self._apply_link(link)

    def _apply_link(self, link):
        for endpoint in ("first", "second"):
            image_box = self.link_image_boxes[endpoint]
            image_box.setCurrentIndex(image_box.findData(link[endpoint + "_image"]))
            self.edge_boxes[endpoint].setCurrentText(link[endpoint + "_edge"])
            boxes = self.region_boxes[endpoint]
            region = link[endpoint + "_region"]
            for key, box in boxes.items():
                box.setValue(region[key])
        self.reverse_alignment.setChecked(link["reverse"])
        self.alignment_box.setCurrentIndex(
            self.alignment_box.findData(link["alignment"])
        )
        self.offset_box.setValue(link["offset"])
        self.wrap_alignment.setChecked(link["wrap"])

    def _draft_link(self):
        link = {}
        for endpoint in ("first", "second"):
            slot = self.link_image_boxes[endpoint].currentData()
            link[endpoint + "_image"] = slot
            link[endpoint + "_edge"] = self.edge_boxes[endpoint].currentText()
            link[endpoint + "_region"] = {
                key: box.value()
                for key, box in self.region_boxes[endpoint].items()
            }
        link["reverse"] = self.reverse_alignment.isChecked()
        link["alignment"] = self.alignment_box.currentData()
        link["offset"] = self.offset_box.value()
        link["wrap"] = self.wrap_alignment.isChecked()
        return link

    def add_link(self):
        if len(self._images) != 2:
            raise ValueError("Load both images before adding links")
        self._link_queue.append(self._draft_link())
        self._render_link_queue(len(self._link_queue) - 1)
        self._invalidate()

    def update_selected_link(self):
        row = self.link_list.currentRow()
        if row < 0:
            return
        self._link_queue[row] = self._draft_link()
        self._render_link_queue(row)
        self._invalidate()

    def remove_selected_link(self):
        row = self.link_list.currentRow()
        if row < 0:
            return
        del self._link_queue[row]
        self._render_link_queue(min(row, len(self._link_queue) - 1))
        self._invalidate()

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
                state = "corrected" if image is self._results.get(slot) else "original"
                self.preview_labels[slot].setAccessibleDescription(
                    f"{slot.title()} {state} image, with the selected region outlined."
                )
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
        self._link_queue.clear()
        self._render_link_queue()
        self._invalidate()
        old_image = self._images.get(slot)
        self._images[slot] = image
        self._paths[slot] = os.path.abspath(path)
        if old_image is not None:
            old_image.close()
        for kind in self._masks:
            self.clear_mask(slot, kind)
        for endpoint in ("first", "second"):
            selected_image = self._images.get(
                self.link_image_boxes[endpoint].currentData()
            )
            if selected_image is None:
                continue
            reset = self.link_image_boxes[endpoint].currentData() == slot
            self._fit_endpoint_region(endpoint, selected_image, reset=reset)
        self.path_labels[slot].setText(str(path))
        self._show_image(slot, image)
        self._update_queue_controls()

    def _region_changed(self, slot):
        image_id = self.link_image_boxes[slot].currentData()
        image = self._images.get(image_id)
        if image is not None:
            boxes = self.region_boxes[slot]
            boxes["width"].setMaximum(image.width - boxes["x"].value())
            boxes["height"].setMaximum(image.height - boxes["y"].value())
        self._invalidate()

    def _endpoint_image_changed(self, endpoint):
        image = self._images.get(self.link_image_boxes[endpoint].currentData())
        if image is not None:
            self._fit_endpoint_region(endpoint, image)
        self._invalidate()

    def _fit_endpoint_region(self, endpoint, image, *, reset=False):
        boxes = self.region_boxes[endpoint]
        for box in boxes.values():
            box.blockSignals(True)
        boxes["x"].setRange(0, image.width - 1)
        boxes["y"].setRange(0, image.height - 1)
        if reset:
            boxes["x"].setValue(0)
            boxes["y"].setValue(0)
        boxes["x"].setValue(min(boxes["x"].value(), image.width - 1))
        boxes["y"].setValue(min(boxes["y"].value(), image.height - 1))
        max_width = image.width - boxes["x"].value()
        max_height = image.height - boxes["y"].value()
        boxes["width"].setRange(1, max_width)
        boxes["height"].setRange(1, max_height)
        if reset:
            boxes["width"].setValue(image.width)
            boxes["height"].setValue(image.height)
        for box in boxes.values():
            box.blockSignals(False)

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
        self._mask_paths[kind][slot] = os.path.abspath(path)
        if old is not None:
            old.close()
        self.mask_labels[slot, kind].setText(f"{kind.title()} mask: {path}")

    def clear_mask(self, slot: str, kind: str) -> None:
        if slot not in self.preview_labels or kind not in self._masks:
            raise ValueError("Invalid image slot or mask kind")
        mask = self._masks[kind].pop(slot, None)
        self._mask_paths[kind].pop(slot, None)
        if mask is not None:
            mask.close()
            self._invalidate()
        self.mask_labels[slot, kind].setText(f"{kind.title()} mask: none")

    def refresh_preview(self) -> None:
        """Compute a fresh preview from original source snapshots."""
        if len(self._images) != 2:
            raise ValueError("Load both images before previewing")

        def edge_ref(endpoint, link=None):
            slot = (link[endpoint + "_image"] if link else
                    self.link_image_boxes[endpoint].currentData())
            region = (dict(link[endpoint + "_region"]) if link else {
                key: box.value()
                for key, box in self.region_boxes[endpoint].items()
            })
            edge = (link[endpoint + "_edge"] if link else
                    self.edge_boxes[endpoint].currentText())
            return EdgeRef(slot, region, edge, self._masks["shape"].get(slot))

        links = []
        if self._link_queue:
            for queued in self._link_queue:
                links.append(EdgeLink(
                    edge_ref("first", queued), edge_ref("second", queued),
                    reverse=queued["reverse"], alignment=queued["alignment"],
                    offset=queued["offset"], wrap=queued["wrap"],
                ))
        else:
            links.append(EdgeLink(
                edge_ref("first"), edge_ref("second"),
                reverse=self.reverse_alignment.isChecked(),
                alignment=self.alignment_box.currentData(),
                offset=self.offset_box.value(),
                wrap=self.wrap_alignment.isChecked(),
            ))
        results = correct_linked_edges_batch(
            self._images,
            links,
            blend_width=self.blend_width.value(), strength=self.strength.value(),
            protected=self._masks["protected"],
            color_tolerance=(
                self.color_tolerance_box.value()
                if self.color_tolerance_enabled.isChecked() else None
            ),
            unify_corners=self.unify_corners.isChecked(),
            anchor_protected=self.anchor_protected.isChecked(),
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

    def save_project(self, path: str) -> None:
        """Save a new project with asset paths relative to its directory."""
        if set(self._images) != set(_SLOTS):
            raise ValueError("Load both images before saving a project")
        destination = Path(path).absolute()

        def reference(asset):
            if not Path(asset).is_file():
                raise ValueError(f"Missing project asset: {asset}")
            try:
                return os.path.relpath(asset, destination.parent)
            except ValueError:  # Different Windows drives.
                return str(asset)

        project = {
            "format": _PROJECT_FORMAT, "version": 1,
            "images": {slot: reference(self._paths[slot]) for slot in _SLOTS},
            "masks": {kind: {slot: reference(path) for slot, path in paths.items()}
                      for kind, paths in self._mask_paths.items()},
            "links": self._link_queue,
            "draft": self._draft_link(),
            "selected": self.link_list.currentRow(),
            "controls": {
                "blend_width": self.blend_width.value(),
                "strength": self.strength.value(),
                "color_tolerance_enabled": self.color_tolerance_enabled.isChecked(),
                "color_tolerance": self.color_tolerance_box.value(),
            },
        }
        if self.unify_corners.isChecked():
            project["controls"]["unify_corners"] = True
        if self.anchor_protected.isChecked():
            project["controls"]["anchor_protected"] = True
        data = json.dumps(project, ensure_ascii=True, allow_nan=False, indent=2).encode("utf-8")
        if len(data) > _PROJECT_MAX_BYTES or len(self._link_queue) > MAX_LINKS:
            raise ValueError("Project exceeds the size or link limit")
        with staged_output_path(destination, overwrite=False) as staged:
            with open(staged, "wb") as output:
                output.write(data)

    def load_project(self, path: str) -> None:
        """Validate and load all referenced assets before replacing the workspace."""
        project_path = Path(path).absolute()
        with open(project_path, "rb") as source:
            data = source.read(_PROJECT_MAX_BYTES + 1)
        if len(data) > _PROJECT_MAX_BYTES:
            raise ValueError("Project exceeds the size limit")
        try:
            project = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                                 parse_constant=lambda value: (_ for _ in ()).throw(
                                     ValueError(f"Invalid number: {value}")))
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("Invalid project JSON") from exc
        _object(project, ("format", "version", "images", "masks", "links",
                          "draft", "selected", "controls"), "project")
        if project["format"] != _PROJECT_FORMAT or type(project["version"]) is not int or project["version"] != 1:
            raise ValueError("Unsupported project format or version")
        images_spec = _object(project["images"], _SLOTS, "images")
        masks_spec = _object(project["masks"], _KINDS, "masks")
        for kind in _KINDS:
            if not isinstance(masks_spec[kind], dict) or not set(masks_spec[kind]) <= set(_SLOTS):
                raise ValueError("Invalid masks")

        def asset_path(value):
            if type(value) is not str or not value or len(value) > 4096 or "\0" in value:
                raise ValueError("Invalid asset path")
            return os.path.abspath(project_path.parent / value)

        paths = {slot: asset_path(images_spec[slot]) for slot in _SLOTS}
        mask_paths = {kind: {slot: asset_path(value) for slot, value in masks_spec[kind].items()}
                      for kind in _KINDS}
        images = {}
        masks = {kind: {} for kind in _KINDS}
        try:
            for slot, asset in paths.items():
                with Image.open(asset) as source:
                    if source.width < 1 or source.height < 1 or source.width * source.height > MAX_IMAGE_PIXELS:
                        raise ValueError("Project image exceeds the pixel limit")
                    images[slot] = source.convert("RGBA")
            for kind in _KINDS:
                for slot, asset in mask_paths[kind].items():
                    with Image.open(asset) as source:
                        if source.size != images[slot].size:
                            raise ValueError("Mask dimensions must match the image")
                        masks[kind][slot] = source.convert("L")
            links = project["links"]
            if type(links) is not list or len(links) > MAX_LINKS:
                raise ValueError("Invalid project links")
            for link in links:
                _validate_link(link, images)
            _validate_link(project["draft"], images)
            selected = _number(project["selected"], -1, len(links) - 1,
                               "selected link", integer=True)
            controls = project["controls"]
            control_keys = {"blend_width", "strength", "color_tolerance_enabled",
                            "color_tolerance"}
            if (not isinstance(controls, dict)
                    or not control_keys <= set(controls)
                    or not set(controls) <= control_keys | {"unify_corners", "anchor_protected"}):
                raise ValueError("Invalid controls")
            if type(controls.get("unify_corners", False)) is not bool:
                raise ValueError("Invalid unify corners")
            if type(controls.get("anchor_protected", False)) is not bool:
                raise ValueError("Invalid protected anchor")
            _number(controls["blend_width"], 1, 1024, "blend width", integer=True)
            _number(controls["strength"], 0, 1, "strength")
            if type(controls["color_tolerance_enabled"]) is not bool:
                raise ValueError("Invalid color tolerance enabled")
            _number(controls["color_tolerance"], 0, self.color_tolerance_box.maximum(),
                    "color tolerance")
        except BaseException:
            for image in list(images.values()) + [mask for group in masks.values()
                                                   for mask in group.values()]:
                image.close()
            raise

        self._release_images()
        self._images, self._paths = images, paths
        self._masks, self._mask_paths = masks, mask_paths
        for endpoint in _SLOTS:
            self._fit_endpoint_region(
                endpoint, images[self.link_image_boxes[endpoint].currentData()])
        for slot in _SLOTS:
            self.path_labels[slot].setText(paths[slot])
            for kind in _KINDS:
                self.mask_labels[slot, kind].setText(
                    f"{kind.title()} mask: {mask_paths[kind].get(slot, 'none')}")
        self._link_queue = links
        self._render_link_queue(selected)
        self._apply_link(project["draft"])
        self.blend_width.setValue(controls["blend_width"])
        self.strength.setValue(controls["strength"])
        self.color_tolerance_box.setValue(controls["color_tolerance"])
        self.color_tolerance_enabled.setChecked(controls["color_tolerance_enabled"])
        self.unify_corners.setChecked(controls.get("unify_corners", False))
        self.anchor_protected.setChecked(controls.get("anchor_protected", False))
        self._invalidate()
        self._update_queue_controls()

    def _choose_load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load linked-edge project", "",
                                              "Linked-edge project (*.json)")
        if path:
            try:
                self.load_project(path)
            except (OSError, ValueError, Image.DecompressionBombError, MemoryError) as exc:
                QMessageBox.warning(self, "Cannot load project", str(exc))

    def _choose_save_project(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save linked-edge project", "",
                                              "Linked-edge project (*.json)")
        if path:
            try:
                self.save_project(path)
            except (OSError, ValueError, MemoryError) as exc:
                QMessageBox.warning(self, "Cannot save project", str(exc))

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
        self._link_queue.clear()
        self._render_link_queue()
        for masks in self._masks.values():
            masks.clear()
        for paths in self._mask_paths.values():
            paths.clear()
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
