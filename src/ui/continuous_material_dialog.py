"""Standalone continuous planar material preview, JSON project, and PNG export."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import Qt, QTimer, QSignalBlocker
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea,
    QSpinBox, QVBoxLayout, QWidget,
)

from src.core.atomic_output import staged_output_path
from src.core.continuous_material import MAX_TOTAL_SOURCE_PIXELS, apply_continuous_material
from src.core.continuous_material_project import (
    MAX_PROJECT_BYTES, SCHEMA, VERSION, asset_path, portable_reference,
    read_project, validate_project,
)
from src.core.texture_atlas import mask_runs_from_image


class ContinuousMaterialDialog(QDialog):
    """Load two source images and one material, preview, then export PNG copies.

    The dialog is standalone so a caller can integrate it into a larger
    workspace later. Source-sized masks refine rectangular regions or protect
    pixels; integer planar origins and a shared transform align the material.
    """

    _SLOTS = ("first", "second")
    _PREVIEW_DELAY_MS = 250

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Continuous Planar Material")
        self.resize(760, 820)
        self._images = {}
        self._paths = {}
        self._material = None
        self._material_path = None
        self._results = {}
        self._region_masks = {}
        self._protected_masks = {}
        self._mask_paths = {"region": {}, "protected": {}}
        self.mask_labels = {"region": {}, "protected": {}}
        self.clear_mask_buttons = {"region": {}, "protected": {}}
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
        project_row = QHBoxLayout()
        self.load_project_button = QPushButton("Load project…")
        self.load_project_button.clicked.connect(self._choose_load_project)
        self.save_project_button = QPushButton("Save project as…")
        self.save_project_button.clicked.connect(self._choose_save_project)
        project_row.addWidget(self.load_project_button)
        project_row.addWidget(self.save_project_button)
        dialog_layout.addLayout(project_row)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        dialog_layout.addWidget(scroll)
        root = QVBoxLayout(content)
        for slot in self._SLOTS:
            source_group = QGroupBox(f"{slot.title()} source and region")
            source_group.setObjectName(f"{slot}_source_group")
            column = QVBoxLayout(source_group)
            load = QPushButton(f"Load {slot} source image…")
            load.setAccessibleName(f"Load {slot} source image")
            load.clicked.connect(lambda checked=False, selected=slot: self._choose_source(selected))
            column.addWidget(load)
            path = QLabel("No image loaded")
            path.setWordWrap(True)
            column.addWidget(path)
            self.path_labels[slot] = path
            preview = QLabel("Source preview")
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setMinimumSize(160, 100)
            column.addWidget(preview)
            self.preview_labels[slot] = preview

            form = QFormLayout()
            self.origin_x[slot] = self._integer_control(-1_000_000, 1_000_000)
            self.origin_y[slot] = self._integer_control(-1_000_000, 1_000_000)
            self.region_x[slot] = self._integer_control(0, 0)
            self.region_y[slot] = self._integer_control(0, 0)
            self.region_width[slot] = self._integer_control(1, 1)
            self.region_height[slot] = self._integer_control(1, 1)
            for control, name in (
                (self.origin_x[slot], f"{slot.title()} shared origin X"),
                (self.origin_y[slot], f"{slot.title()} shared origin Y"),
                (self.region_x[slot], f"{slot.title()} region X"),
                (self.region_y[slot], f"{slot.title()} region Y"),
                (self.region_width[slot], f"{slot.title()} region width"),
                (self.region_height[slot], f"{slot.title()} region height"),
            ):
                control.setAccessibleName(name)
            form.addRow("Shared origin X", self.origin_x[slot])
            form.addRow("Shared origin Y", self.origin_y[slot])
            form.addRow("Region X", self.region_x[slot])
            form.addRow("Region Y", self.region_y[slot])
            form.addRow("Region width", self.region_width[slot])
            form.addRow("Region height", self.region_height[slot])
            column.addLayout(form)
            for kind, title in (("region", "Silhouette"), ("protected", "Protected")):
                row = QHBoxLayout()
                load_mask = QPushButton(f"Load {title.lower()} mask…")
                load_mask.clicked.connect(
                    lambda checked=False, selected=slot, mask_kind=kind:
                    self._choose_mask(selected, mask_kind)
                )
                row.addWidget(load_mask)
                clear_mask = QPushButton("Clear")
                clear_mask.setAccessibleName(
                    f"Clear {slot} source {title.lower()} mask"
                )
                clear_mask.setEnabled(False)
                clear_mask.clicked.connect(
                    lambda checked=False, selected=slot, mask_kind=kind:
                    self.clear_mask(selected, mask_kind)
                )
                row.addWidget(clear_mask)
                column.addLayout(row)
                label = QLabel(f"No {title.lower()} mask")
                label.setWordWrap(True)
                column.addWidget(label)
                self.mask_labels[kind][slot] = label
                self.clear_mask_buttons[kind][slot] = clear_mask
            save = QPushButton(f"Save {slot} PNG copy…")
            save.setEnabled(False)
            save.clicked.connect(lambda checked=False, selected=slot: self._choose_save(selected))
            column.addWidget(save)
            self.save_buttons[slot] = save
            save.setAccessibleName(f"Save {slot} source PNG copy")
            root.addWidget(source_group)

        material_group = QGroupBox("Shared material")
        material_group.setObjectName("shared_material_group")
        material_column = QVBoxLayout(material_group)
        load_material = QPushButton("Load material image…")
        load_material.setAccessibleName("Load shared material image")
        load_material.clicked.connect(self._choose_material)
        material_column.addWidget(load_material)
        self.material_path_label = QLabel("No material loaded")
        self.material_path_label.setWordWrap(True)
        material_column.addWidget(self.material_path_label)
        self.material_preview = QLabel("Material preview")
        self.material_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.material_preview.setMinimumSize(160, 100)
        material_column.addWidget(self.material_preview)
        root.addWidget(material_group)

        mapping_group = QGroupBox("Mapping and material transform")
        mapping_group.setObjectName("mapping_group")
        options = QFormLayout(mapping_group)
        self.mapping_box = QComboBox()
        self.mapping_box.addItems(("Repeat planar material", "Fit material once"))
        options.addRow("Planar mapping", self.mapping_box)
        self.fit_mode_box = QComboBox()
        self.fit_mode_box.addItem("Cover (crop to fill)", "cover")
        self.fit_mode_box.addItem("Contain (leave margins unchanged)", "contain")
        self.fit_mode_box.addItem("Stretch (allow distortion)", "stretch")
        self.fit_mode_box.setAccessibleName("Non-repeating material fit mode")
        self.fit_mode_box.setToolTip(
            "Contain preserves the full material and leaves uncovered region pixels unchanged. "
            "For containment, rotation, offset, and bend must be zero."
        )
        options.addRow("Fit mode", self.fit_mode_box)
        self.scale_box = QDoubleSpinBox()
        self.scale_box.setRange(0.05, 16)
        self.scale_box.setValue(1)
        self.scale_box.setSingleStep(0.1)
        options.addRow("Repeat scale", self.scale_box)
        self.repeat_x_box = self._integer_control(1, 32)
        self.repeat_y_box = self._integer_control(1, 32)
        self.repeat_x_box.setAccessibleName("Horizontal material repeat factor")
        self.repeat_y_box.setAccessibleName("Vertical material repeat factor")
        self.repeat_x_box.setToolTip(
            "Change horizontal pattern repeat frequency; 1 preserves current output."
        )
        self.repeat_y_box.setToolTip(
            "Change vertical pattern repeat frequency; 1 preserves current output."
        )
        options.addRow("Horizontal repeat factor", self.repeat_x_box)
        options.addRow("Vertical repeat factor", self.repeat_y_box)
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
        root.addWidget(mapping_group)

        advanced_group = QGroupBox("Surface and tile options")
        advanced_group.setObjectName("surface_options_group")
        advanced = QFormLayout(advanced_group)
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
        root.addWidget(advanced_group)
        self.live_preview_box = QCheckBox("Live preview")
        self.live_preview_box.setChecked(True)
        root.addWidget(self.live_preview_box)
        self.preview_button = QPushButton("Preview continuous mapping")
        self.preview_button.clicked.connect(self._preview_clicked)
        root.addWidget(self.preview_button)
        self.preview_status = QLabel("Load both sources and a material to preview.")
        self.preview_status.setWordWrap(True)
        root.addWidget(self.preview_status)
        guidance = QLabel(
            "Each source keeps its original size and alpha. Choose adjacent shared "
            "origins for a continuous repeat. Masks must match the source dimensions: "
            "nonzero grayscale selects the silhouette or protects pixels; black excludes "
            "them. The silhouette is clipped to the selected region. Mask alpha is ignored. "
            "Exports and project saves never replace existing files. JSON projects "
            "reference the original sources, material and masks; keep those files "
            "with the project when moving it. Loading a project replaces this dialog's "
            "settings only after all assets and the mapping have been validated."
        )
        guidance.setWordWrap(True)
        root.addWidget(guidance)

        for controls in (
            self.origin_x.values(), self.origin_y.values(), self.region_x.values(),
            self.region_y.values(), self.region_width.values(), self.region_height.values(),
        ):
            for control in controls:
                control.valueChanged.connect(self._settings_changed)
        for control in (
            self.mapping_box, self.fit_mode_box, self.scale_box, self.rotation_box,
            self.repeat_x_box, self.repeat_y_box,
            self.offset_x, self.offset_y, self.opacity_box, self.variation_box,
            self.direction_box, self.bend_x, self.bend_y,
        ):
            signal = control.currentIndexChanged if isinstance(control, QComboBox) else control.valueChanged
            signal.connect(self._settings_changed)
        for control in (self.shading_box, self.mirror_x, self.mirror_y):
            control.toggled.connect(self._settings_changed)
        self.mapping_box.currentIndexChanged.connect(self._update_mapping_controls)
        self._update_mapping_controls()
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
        repeating = self.mapping_box.currentIndex() == 0
        self.fit_mode_box.setEnabled(not repeating)
        self.variation_box.setEnabled(repeating)
        self.repeat_x_box.setEnabled(repeating)
        self.repeat_y_box.setEnabled(repeating)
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
        for kind in ("region", "protected"):
            self.clear_mask(slot, kind)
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

    def _mask_store(self, slot, kind):
        if slot not in self._SLOTS or kind not in ("region", "protected"):
            raise ValueError("Invalid source image slot or mask type")
        return self._region_masks if kind == "region" else self._protected_masks

    def load_mask(self, slot: str, kind: str, path: str) -> None:
        """Load a source-sized grayscale silhouette or protection mask."""
        store = self._mask_store(slot, kind)
        if slot not in self._images:
            raise ValueError("Load the source image before its masks")
        with Image.open(path) as source:
            if source.size != self._images[slot].size:
                raise ValueError("Mask dimensions must match the source image")
            mask = source.convert("L")
        previous = store.get(slot)
        store[slot] = mask
        self._mask_paths[kind][slot] = str(path)
        if previous is not None:
            previous.close()
        self.mask_labels[kind][slot].setText(str(path))
        self.clear_mask_buttons[kind][slot].setEnabled(True)
        self._settings_changed()

    def clear_mask(self, slot: str, kind: str) -> None:
        """Remove a mask and return to the default rectangular/unprotected behavior."""
        store = self._mask_store(slot, kind)
        previous = store.pop(slot, None)
        self._mask_paths[kind].pop(slot, None)
        if previous is None:
            return
        previous.close()
        title = "silhouette" if kind == "region" else "protected"
        self.mask_labels[kind][slot].setText(f"No {title} mask")
        self.clear_mask_buttons[kind][slot].setEnabled(False)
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
            region = {
                "x": self.region_x[slot].value(),
                "y": self.region_y[slot].value(),
                "width": self.region_width[slot].value(),
                "height": self.region_height[slot].value(),
            }
            if slot in self._region_masks:
                x, y = region["x"], region["y"]
                width, height = region["width"], region["height"]
                if x + width > self._images[slot].width or y + height > self._images[slot].height:
                    raise ValueError("Region lies outside the source image")
                with self._region_masks[slot].crop((x, y, x + width, y + height)) as mask:
                    region["mask_runs"] = mask_runs_from_image(mask)
            regions[slot] = [region]
            origins[slot] = (self.origin_x[slot].value(), self.origin_y[slot].value())
        results = apply_continuous_material(
            self._images,
            regions,
            self._material,
            origins=origins,
            protected=self._protected_masks,
            repeat=self.mapping_box.currentIndex() == 0,
            repeat_x=self.repeat_x_box.value(),
            repeat_y=self.repeat_y_box.value(),
            scale=self.scale_box.value(),
            rotation=self.rotation_box.value(),
            offset=(self.offset_x.value(), self.offset_y.value()),
            opacity=self.opacity_box.value(),
            preserve_shading=self.shading_box.isChecked(),
            mirror=(self.mirror_x.isChecked(), self.mirror_y.isChecked()),
            variation=self.variation_box.value() if self.mapping_box.currentIndex() == 0 else 0.0,
            direction=self.direction_box.value(),
            bend=(self.bend_x.value(), self.bend_y.value()),
            fit_mode=self.fit_mode_box.currentData(),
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

    def _project_controls(self):
        return {
            "scale": self.scale_box, "rotation": self.rotation_box,
            "repeat_x": self.repeat_x_box, "repeat_y": self.repeat_y_box,
            "offset_x": self.offset_x, "offset_y": self.offset_y,
            "opacity": self.opacity_box, "variation": self.variation_box,
            "direction": self.direction_box, "bend_x": self.bend_x,
            "bend_y": self.bend_y, "preserve_shading": self.shading_box,
            "mirror_x": self.mirror_x, "mirror_y": self.mirror_y,
            "fit_mode": self.fit_mode_box,
        }

    def _check_project_regions(self):
        for slot in self._SLOTS:
            image = self._images[slot]
            if (self.region_x[slot].value() + self.region_width[slot].value() > image.width
                    or self.region_y[slot].value() + self.region_height[slot].value() > image.height):
                raise ValueError(f"{slot} region lies outside the source image")

    def save_project(self, path: str) -> None:
        """Atomically save a new v1 reference-only JSON project, never overwrite."""
        destination = Path(path)
        if destination.suffix.lower() != ".json":
            raise ValueError("Projects must use a .json filename")
        if any(slot not in self._images for slot in self._SLOTS) or self._material is None:
            raise ValueError("Load both source images and a material before saving a project")
        self._check_project_regions()
        sources = {}
        for slot in self._SLOTS:
            sources[slot] = {
                "path": portable_reference(self._paths[slot], destination),
                "origin": [self.origin_x[slot].value(), self.origin_y[slot].value()],
                "region": [self.region_x[slot].value(), self.region_y[slot].value(),
                           self.region_width[slot].value(), self.region_height[slot].value()],
                "masks": {
                    kind: portable_reference(paths[slot], destination) if slot in paths else None
                    for kind, paths in self._mask_paths.items()
                },
            }
        controls = {
            name: (
                control.isChecked() if isinstance(control, QCheckBox)
                else control.currentData() if isinstance(control, QComboBox)
                else control.value()
            )
            for name, control in self._project_controls().items()
        }
        controls["mapping"] = "repeat" if self.mapping_box.currentIndex() == 0 else "fit"
        data = validate_project({
            "schema": SCHEMA, "version": VERSION, "sources": sources,
            "material": portable_reference(self._material_path, destination),
            "controls": controls, "live_preview": self.live_preview_box.isChecked(),
        })
        payload = (json.dumps(data, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if len(payload) > MAX_PROJECT_BYTES:
            raise ValueError("Project exceeds the JSON size limit")
        with staged_output_path(destination, overwrite=False) as staged:
            with open(staged, "wb") as stream:
                stream.write(payload)

    def load_project(self, path: str) -> None:
        """Stage all assets, controls and preview before replacing any current state."""
        data = read_project(path)
        candidate = ContinuousMaterialDialog()
        candidate.live_preview_box.setChecked(False)
        try:
            total_pixels = 0
            for slot, source in data["sources"].items():
                reference = str(asset_path(source["path"], path))
                try:
                    candidate.load_source(slot, reference)
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    raise ValueError(f"Cannot load {slot} source '{reference}': {exc}") from exc
                image = candidate._images[slot]
                total_pixels += image.width * image.height
                if total_pixels > MAX_TOTAL_SOURCE_PIXELS:
                    raise ValueError("Project sources exceed the total pixel working limit")
                x, y, width, height = source["region"]
                if x + width > image.width or y + height > image.height:
                    raise ValueError(f"{slot} region lies outside the source image")
                for control, value in zip(
                    (candidate.origin_x[slot], candidate.origin_y[slot],
                     candidate.region_x[slot], candidate.region_y[slot],
                     candidate.region_width[slot], candidate.region_height[slot]),
                    (*source["origin"], *source["region"]),
                ):
                    control.setValue(value)
                for kind, mask in source["masks"].items():
                    if mask is not None:
                        reference = str(asset_path(mask, path))
                        try:
                            candidate.load_mask(slot, kind, reference)
                        except (OSError, ValueError, Image.DecompressionBombError) as exc:
                            raise ValueError(
                                f"Cannot load {slot} {kind} mask '{reference}': {exc}"
                            ) from exc
            reference = str(asset_path(data["material"], path))
            try:
                candidate.load_material(reference)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                raise ValueError(f"Cannot load material '{reference}': {exc}") from exc
            for name, control in candidate._project_controls().items():
                value = data["controls"][name]
                if isinstance(control, QCheckBox):
                    control.setChecked(value)
                elif isinstance(control, QComboBox):
                    control.setCurrentIndex(control.findData(value))
                else:
                    control.setValue(value)
            candidate.mapping_box.setCurrentIndex(
                0 if data["controls"]["mapping"] == "repeat" else 1
            )
            # This also checks mapping/sample/mask complexity budgets and stages
            # Qt previews. A bad asset or mapping must not destroy a usable project.
            candidate.refresh_preview()
            with QSignalBlocker(candidate.live_preview_box):
                candidate.live_preview_box.setChecked(data["live_preview"])
            self._adopt_project(candidate)
        finally:
            candidate.done(0)
            candidate.deleteLater()

    def _adopt_project(self, candidate):
        """Commit prevalidated, prerendered state with control signals suppressed."""
        controls = [(self.mapping_box, candidate.mapping_box),
                    (self.live_preview_box, candidate.live_preview_box)]
        controls.extend((control, candidate._project_controls()[name])
                        for name, control in self._project_controls().items())
        for name in ("origin_x", "origin_y", "region_x", "region_y",
                     "region_width", "region_height"):
            controls.extend((getattr(self, name)[slot], getattr(candidate, name)[slot])
                            for slot in self._SLOTS)
        state_names = ("_images", "_paths", "_results", "_region_masks",
                       "_protected_masks", "_mask_paths", "_material", "_material_path")
        old_state = {name: getattr(self, name) for name in state_names}
        control_state = []
        for control, _ in controls:
            if isinstance(control, QCheckBox):
                value = control.isChecked()
            elif isinstance(control, QComboBox):
                value = control.currentIndex()
            else:
                value = (control.minimum(), control.maximum(), control.value())
            control_state.append((control, value))
        labels = [self.material_path_label, self.material_preview, self.preview_status]
        labels.extend(self.path_labels.values())
        labels.extend(self.preview_labels.values())
        for kind in ("region", "protected"):
            labels.extend(self.mask_labels[kind].values())
        label_state = [
            (label, label.text(), label.pixmap()) for label in labels
        ]
        buttons = [*self.save_buttons.values(),
                   *self.clear_mask_buttons["region"].values(),
                   *self.clear_mask_buttons["protected"].values()]
        button_state = [(button, button.isEnabled()) for button in buttons]
        variation_state = (self.variation_box.isEnabled(), self.variation_box.toolTip())
        timer_active = self._preview_timer.isActive()
        blockers = [QSignalBlocker(control) for control, _ in controls]
        old_images = [
            *self._images.values(), *self._results.values(),
            *self._region_masks.values(), *self._protected_masks.values(),
            *((self._material,) if self._material is not None else ()),
        ]
        self._preview_timer.stop()
        try:
            for control, staged in controls:
                if isinstance(control, QCheckBox):
                    control.setChecked(staged.isChecked())
                elif isinstance(control, QComboBox):
                    control.setCurrentIndex(staged.currentIndex())
                else:
                    control.setRange(staged.minimum(), staged.maximum())
                    control.setValue(staged.value())
            for name in state_names:
                setattr(self, name, getattr(candidate, name))
            for slot in self._SLOTS:
                self.path_labels[slot].setText(candidate.path_labels[slot].text())
                self.preview_labels[slot].setPixmap(candidate.preview_labels[slot].pixmap())
                self.save_buttons[slot].setEnabled(True)
                for kind in ("region", "protected"):
                    self.mask_labels[kind][slot].setText(candidate.mask_labels[kind][slot].text())
                    self.clear_mask_buttons[kind][slot].setEnabled(
                        candidate.clear_mask_buttons[kind][slot].isEnabled()
                    )
            self.material_path_label.setText(candidate.material_path_label.text())
            self.material_preview.setPixmap(candidate.material_preview.pixmap())
            self.preview_status.setText(candidate.preview_status.text())
            self._update_mapping_controls()
        except BaseException:
            for name, value in old_state.items():
                setattr(self, name, value)
            for control, value in control_state:
                if isinstance(control, QCheckBox):
                    control.setChecked(value)
                elif isinstance(control, QComboBox):
                    control.setCurrentIndex(value)
                else:
                    control.setRange(value[0], value[1])
                    control.setValue(value[2])
            for label, text, pixmap in label_state:
                if pixmap is not None and not pixmap.isNull():
                    label.setPixmap(pixmap)
                else:
                    label.setText(text)
            for button, enabled in button_state:
                button.setEnabled(enabled)
            self.variation_box.setEnabled(variation_state[0])
            self.variation_box.setToolTip(variation_state[1])
            if timer_active:
                self._preview_timer.start()
            raise
        finally:
            for blocker in blockers:
                blocker.unblock()
        for name in ("_images", "_paths", "_results", "_region_masks", "_protected_masks"):
            setattr(candidate, name, {})
        candidate._mask_paths = {"region": {}, "protected": {}}
        candidate._material = None
        for image in old_images:
            image.close()

    def _choose_load_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load continuous-material project", "", "JSON project (*.json)"
        )
        if path:
            try:
                self.load_project(path)
            except (OSError, ValueError, MemoryError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load project", str(exc))

    def _choose_save_project(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save new continuous-material project", "material_project.json",
            "JSON project (*.json)",
        )
        if path:
            try:
                self.save_project(path)
            except (OSError, ValueError, MemoryError) as exc:
                QMessageBox.warning(self, "Cannot save project", str(exc))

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

    def _choose_mask(self, slot, kind):
        title = "silhouette" if kind == "region" else "protected"
        path, _ = QFileDialog.getOpenFileName(self, f"Load {title} grayscale mask")
        if path:
            try:
                self.load_mask(slot, kind, path)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                QMessageBox.warning(self, "Cannot load mask", str(exc))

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
        for image in self._results.values():
            image.close()
        self._results.clear()
        for image in (*self._images.values(), *((self._material,) if self._material else ())):
            image.close()
        for mask in (*self._region_masks.values(), *self._protected_masks.values()):
            mask.close()
        self._images.clear()
        self._region_masks.clear()
        self._protected_masks.clear()
        for paths in self._mask_paths.values():
            paths.clear()
        self._material = None

    def closeEvent(self, event):
        self._release_resources()
        super().closeEvent(event)

    def done(self, result):
        self._release_resources()
        super().done(result)
