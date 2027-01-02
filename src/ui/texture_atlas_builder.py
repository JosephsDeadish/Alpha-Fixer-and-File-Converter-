"""Standalone 2D texture-atlas editing workspace."""
from __future__ import annotations

import base64
from collections import OrderedDict
from contextlib import ExitStack
import copy
import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
from threading import Event, Lock
import uuid

from PIL import Image, ImageChops, ImageOps
from PyQt6 import sip
from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtCore import QMimeData
from PyQt6.QtGui import (
    QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap,
    QShortcut, QTransform,
)
from PyQt6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGraphicsItem, QGraphicsPathItem, QGraphicsRectItem,
    QInputDialog,
    QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QSplitter,
    QGroupBox, QMenu, QProgressBar, QScrollArea, QSizePolicy, QTabWidget, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.texture_atlas import (
    AtlasDetectionCancelled, AtlasMaterialCancelled, MAX_ATLAS_PIXELS, MAX_PROJECT_BYTES, MAX_REGIONS,
    apply_material, apply_material_regions,
    build_fold_guided_sampling_mesh, build_silhouette_mapping_triangles,
    correct_linked_edges,
    correct_linked_edges_many, correct_wrapping, decode_project_document,
    decode_project_image, import_document_png,
    detect_regions, extract_regions, load_project,
    mask_runs_from_image, mask_runs_to_contours, merge_candidate_regions, polygon_mask, reconstruct_atlas,
    replace_region, replace_regions,
    resize_atlas, resize_region_contours, resize_region_mask_runs,
    split_region_by_seed as split_region_geometry,
    save_extractions, save_project,
    silhouette_contour_vertices, suggest_curved_material_flow, suggest_material_direction,
    suggest_material_flow_handles, tiled_preview,
    validate_material_mesh, validate_material_sampling_mesh, _region_box, _region_shape_mask,
    _validate_mask_runs,
)
from ..core.app_paths import legacy_application_data_directory
from ..core.atlas_processing import AtlasProcessingCancelled, iter_tiles
from ..core.atlas_document import MAX_DIMENSION, MAX_DOCUMENT_PIXELS, TileDocument, TilePatch
from ..core.atlas_document_export import export_document_png
from ..core.atlas_protection import build_locked_region_mask
from ..core.texture_atlas_complexion import (
    MAX_COMPLEXION_PIXELS, apply_complexion_tone, sample_complexion_color,
)
from ..core.texture_atlas_anatomy import (
    BODY_LAYOUT_KINDS, default_body_layout, load_body_layout_template,
    save_body_layout_template, validate_body_layout,
)
from ..core.texture_atlas_asset_library import (
    ASSET_TYPES, MAX_ASSETS, MAX_ASSET_NAME, create_asset, empty_asset_library,
    filter_assets, load_asset_export, load_asset_library, save_asset_export,
    save_asset_library, validate_asset_library,
)
from ..core.texture_atlas_variants import (
    MAX_TEXTURE_EXPORT_DIMENSION, MAX_TEXTURE_LOD_LEVELS,
    build_workspace_lod_export_plan, generate_texture_lod_variants,
    save_texture_variant,
)
from ..core.texture_atlas_brushes import paint_texture_brush
from ..core.texture_atlas_shading import (
    MAX_SHADING_PIXELS, create_height_map, create_shading_profile,
    height_to_normal_map, paint_height_map,
)
from ..core.texture_atlas_shading_layers import (
    encode_shading_depth_map, materialize_shading_layers, resize_shading_layers,
    shading_region_mask, validate_shading_layers,
)
from ..core.linked_edge_correction import (
    EdgeLink, EdgeRef, correct_linked_edges_batch,
)
from ..core.texture_atlas_presets import (
    COMPLEXION_PRESETS_SETTING,
    MATERIAL_PRESETS_SETTING, MAX_MATERIAL_PRESETS, MAX_PRESET_NAME_LENGTH,
    MATERIAL_PRESET_DEFAULTS,
    load_landmark_template, normalize_complexion_presets, normalize_material_presets,
    save_complexion_presets,
    save_landmark_template, save_material_presets,
    validate_material_settings,
)
from ..core.texture_atlas_workspace import (
    MAX_WORKSPACE_BYTES, migrate_legacy_projects, read_workspace, reconcile_atlas,
    read_correspondence_template, read_workspace_layout_template,
    read_workspace_layout_template_for_rebinding,
    resolve_region_ids,
    rebind_workspace_layout_template,
    read_workspace_links, read_workspace_seam_links,
    write_correspondence_template, write_workspace,
    write_workspace_layout_template, write_workspace_links,
)
from ..core.texture_atlas_workspace_history import (
    MAX_TRANSACTION_BYTES, MAX_TRANSACTIONS, read_history, write_history,
)
from ..core.alpha_processor import SUPPORTED_READ, load_image, prepare_reference_alpha
from ..core.atomic_output import staged_output_path
from ._ui_utils import set_primary_action
from .continuous_material_dialog import ContinuousMaterialDialog
from .linked_edge_dialog import LinkedEdgeDialog
from .seed_color_region_dialog import SeedColorRegionDialog
from .atlas_details import (
    MAX_LAYER_PIXELS, MAX_LAYERS, _decode, _decode_mask, _encode_png,
    _transformed_size, fit_reference_to_context, import_layer,
    import_layer_mask, map_atlas_points_to_detail, mirror_layer,
    map_atlas_points_to_uv,
    reframe_layer_to_region,
    render_details, resize_layers, region_signature, sample_surrounding_profile,
    validate_layers,
)

logger = logging.getLogger(__name__)

_MAX_DETECTION_PREVIEW_PIXELS = 4_000_000
_MAX_DETECTION_ALPHA_REFINE_PIXELS = 16_000_000
_ATLAS_CANVAS_PREVIEW_MAX_PIXELS = 1_000_000
_ATLAS_CANVAS_TILE_SIZE = 256
_ATLAS_CANVAS_CACHE_BYTES = 16 * 1024 * 1024
_ATLAS_HISTORY_TILE_SIZE = 256
_ATLAS_HISTORY_MAX_DOCUMENTS = 128
_ATLAS_DOCUMENT_MIN_PIXELS = 1_000_000
_ASYNC_ATLAS_DETECTION_PIXELS = 1_048_576
_MATERIAL_FINGERPRINT_BAND_HEIGHT = 256
_MATERIAL_WORKERS = set()
_EXPORT_WORKERS = set()
_PROJECT_SAVE_WORKERS = set()
_SEAM_WORKERS = set()


def _dispose_project_save_pending(pending):
    for worker in pending.values():
        worker.dispose_snapshot()
        worker.deleteLater()
    pending.clear()


def _material_image_fingerprint(image, cancel_event=None):
    digest = hashlib.blake2b(digest_size=16)
    for top in range(0, image.height, _MATERIAL_FINGERPRINT_BAND_HEIGHT):
        if cancel_event is not None and cancel_event.is_set():
            raise AtlasMaterialCancelled("Atlas material mapping was cancelled")
        bottom = min(image.height, top + _MATERIAL_FINGERPRINT_BAND_HEIGHT)
        with image.crop((0, top, image.width, bottom)) as band:
            digest.update(band.tobytes())
    return image.mode, image.size, digest.digest()


def _seam_image_fingerprint(image, cancel_event):
    digest = hashlib.blake2b(digest_size=16)
    digest.update(image.mode.encode("ascii"))
    digest.update(repr(image.size).encode("ascii"))
    for (left, top, right, bottom), _expanded in iter_tiles(
            (0, 0, image.width, image.height),
            cancel_check=cancel_event.is_set):
        with image.crop((left, top, right, bottom)) as tile:
            digest.update(tile.tobytes())
    return digest.digest()


class _AtlasDetectionWorker(QThread):
    """Run expensive atlas detection on an immutable image snapshot."""

    result_ready = pyqtSignal(int, object, str, bool)

    def __init__(self, generation, image, options, parent=None):
        super().__init__(parent)
        self._generation = generation
        self._image = image
        self._options = options
        self._cancel_event = Event()

    def cancel(self):
        self._cancel_event.set()

    def run(self):
        regions = None
        error = ""
        cancelled = False
        try:
            regions = detect_regions(
                self._image, **self._options, cancel_event=self._cancel_event,
            )
            cancelled = self._cancel_event.is_set()
        except AtlasDetectionCancelled:
            cancelled = True
        except Exception as exception:
            error = str(exception)
        finally:
            self._image.close()
        self.result_ready.emit(self._generation, regions, error, cancelled)


class _SeamCorrectionWorker(QThread):
    result_ready = pyqtSignal(object)

    def __init__(
            self, source_image, regions, *, horizontal, vertical, blend_width,
            strength):
        super().__init__()
        self.source_image = source_image
        self._regions_source = regions
        self.image = None
        self.regions = None
        self.options = {
            "horizontal": horizontal,
            "vertical": vertical,
            "blend_width": blend_width,
            "strength": strength,
        }
        self.cancel_event = Event()
        self.result = None
        self.error = ""
        self.cancelled = False
        self.source_matches_snapshot = False
        self.state_generation = None

    def cancel(self):
        self.cancel_event.set()

    def close_unstarted(self):
        if self.image is not None:
            self.image.close()
            self.image = None

    def run(self):
        protected = None
        try:
            self.image = self.source_image.copy()
            self.regions = copy.deepcopy(self._regions_source)
            snapshot_fingerprint = _seam_image_fingerprint(
                self.image, self.cancel_event,
            )
            protected = build_locked_region_mask(self.image.size, self.regions)
            correct_wrapping(
                self.image, protected=protected,
                cancel_event=self.cancel_event, _in_place=True,
                **self.options,
            )
            protected.close()
            protected = None
            if self.cancel_event.is_set():
                self.cancelled = True
            else:
                source_fingerprint = _seam_image_fingerprint(
                    self.source_image, self.cancel_event,
                )
                if not self.cancel_event.is_set():
                    self.source_matches_snapshot = (
                        source_fingerprint == snapshot_fingerprint
                    )
                    if self.source_matches_snapshot:
                        self.result = self.image
                        self.image = None
        except AtlasProcessingCancelled:
            self.cancelled = True
        except Exception as exception:
            self.error = str(exception)
        finally:
            if protected is not None:
                protected.close()
            self.close_unstarted()
        self.result_ready.emit(self)

    def __del__(self):
        for name in ("image", "result"):
            image = getattr(self, name, None)
            if image is not None:
                try:
                    image.close()
                except Exception:
                    pass


class _SeamProgressDialog(QDialog):
    cancel_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = True

    def request_cancel(self):
        if self._active:
            self.cancel_requested.emit()

    def reject(self):
        self.request_cancel()

    def closeEvent(self, event):
        if self._active:
            self.request_cancel()
            event.ignore()
            return
        event.accept()

    def finish(self):
        self._active = False
        self.close()


class _LargeShadingPreviewWorker(QThread):
    result_ready = pyqtSignal(int, object, object, str, bool)
    progress = pyqtSignal(int, int, int)

    def __init__(self, generation, image, regions, shading, parent=None):
        super().__init__(parent)
        self.generation = generation
        self.image = image
        self.regions = regions
        self.shading = shading
        self.cancel_event = Event()
        self._last_percent = -1

    def cancel(self):
        self.cancel_event.set()

    def _report_progress(self, completed, total):
        percent = min(100, completed * 100 // total) if total else 0
        if percent != self._last_percent:
            self._last_percent = percent
            self.progress.emit(self.generation, completed, total)

    def run(self):
        composite = preview = None
        error = ""
        cancelled = False
        try:
            composite = _render_atlas(
                self.image, self.regions, [], self.shading,
                include_details=False, cancel_check=self.cancel_event.is_set,
                progress_callback=self._report_progress,
            )
            preview, _ = _atlas_canvas_preview(
                composite, cancel_check=self.cancel_event.is_set,
            )
            cancelled = self.cancel_event.is_set()
        except AtlasProcessingCancelled:
            cancelled = True
        except Exception as exception:
            error = str(exception)
        if cancelled or error:
            if composite is not None:
                composite.close()
                composite = None
            if preview is not None:
                preview.close()
                preview = None
        self.result_ready.emit(self.generation, composite, preview, error, cancelled)


def _render_material_snapshot(snapshot, cancel_event, progress_callback=None):
    image = snapshot["image"]
    material = snapshot["material"]
    regions = snapshot["regions"]
    options = snapshot["options"]
    if isinstance(image, TileDocument):
        raise ValueError(
            "Material application is not enabled for large tile-backed documents yet."
        )
    if snapshot["scope"] == "all":
        return apply_material_regions(
            image, regions, material, **options, cancel_event=cancel_event,
            progress_callback=progress_callback,
        )
    region = regions[snapshot["selected"]]
    box = (region["x"], region["y"],
           region["x"] + region["width"], region["y"] + region["height"])
    with image.crop(box) as original, original.getchannel("A") as alpha:
        shape = alpha.point(lambda value: 255 if value else 0)
    try:
        if any(item.get("locked", False) for item in regions):
            with build_locked_region_mask(image.size, regions, box=box) as protected:
                combined = ImageChops.subtract(shape, protected)
            shape.close()
            shape = combined
        with apply_material(
            image, region, material, mask=shape, **options, cancel_event=cancel_event,
            progress_callback=progress_callback,
        ) as mapped:
            return reconstruct_atlas(image, [region], {0: mapped})
    finally:
        shape.close()


class _MaterialWorker(QThread):
    result_ready = pyqtSignal(object, object, str, bool)
    progress = pyqtSignal(int, int)

    def __init__(self, snapshot, preview, parent=None):
        super().__init__(parent)
        self.snapshot = snapshot
        self.preview = preview
        self.cancel_event = Event()
        self._last_percent = -1

    def cancel(self):
        self.cancel_event.set()

    def report_progress(self, completed, total):
        percent = min(100, completed * 100 // total) if total else 0
        if percent != self._last_percent:
            self._last_percent = percent
            self.progress.emit(completed, total)

    def run(self):
        result = composite = None
        self.preview_thumbnail = None
        self.result_thumbnail = None
        error = ""
        cancelled = False
        source_image = self.snapshot["image"]
        borrowed_image = self.snapshot.get("borrow_image", False)
        image = source_image
        try:
            if self.cancel_event.is_set():
                raise AtlasMaterialCancelled()
            if borrowed_image:
                image = source_image.copy(cancel_check=self.cancel_event.is_set)
                self.snapshot["image"] = image
            self.image_fingerprint = (
                None if isinstance(image, TileDocument)
                else _material_image_fingerprint(image, self.cancel_event)
            )
            self.material_fingerprint = _material_image_fingerprint(
                self.snapshot["material"], self.cancel_event,
            )
            result = _render_material_snapshot(
                self.snapshot, self.cancel_event, self.report_progress,
            )
            if self.preview and not self.cancel_event.is_set():
                composite = _render_atlas(
                    result, self.snapshot["regions"], self.snapshot["details"],
                    self.snapshot["shading"],
                    cancel_check=self.cancel_event.is_set,
                )
                if isinstance(composite, TileDocument):
                    self.preview_thumbnail, _ = _atlas_canvas_preview(
                        composite, cancel_check=self.cancel_event.is_set,
                    )
            elif (isinstance(result, TileDocument) and not self.snapshot["shading"]
                  and not self.cancel_event.is_set()):
                self.result_thumbnail, _ = _atlas_canvas_preview(
                    result, cancel_check=self.cancel_event.is_set,
                )
            cancelled = self.cancel_event.is_set()
        except (AtlasMaterialCancelled, AtlasProcessingCancelled):
            cancelled = True
        except Exception as exception:
            error = str(exception)
        finally:
            if not borrowed_image or image is not source_image:
                image.close()
            self.snapshot["material"].close()
        if cancelled or error:
            if result is not None:
                result.close()
                result = None
            if composite is not None:
                composite.close()
                composite = None
            for name in ("preview_thumbnail", "result_thumbnail"):
                thumbnail = getattr(self, name)
                if thumbnail is not None:
                    thumbnail.close()
                    setattr(self, name, None)
        self.result_ready.emit(result, composite, error, cancelled)


class _AtlasExportCancelled(Exception):
    pass


class _CancellablePngWriter:
    def __init__(self, stream, check_cancelled):
        self._stream = stream
        self._check_cancelled = check_cancelled

    def write(self, data):
        self._check_cancelled()
        written = self._stream.write(data)
        self._check_cancelled()
        return written

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _AtlasProjectSaveWorker(QThread):
    progress_ready = pyqtSignal(int, int)
    result_ready = pyqtSignal(str, bool)

    def __init__(self, snapshot, path, token, *, autosave=False):
        super().__init__()
        self.snapshot = snapshot
        self.path = path
        self.token = token
        self.autosave = autosave
        self.cancel_event = Event()
        self._publish_lock = Lock()
        self._published = False

    def cancel(self):
        with self._publish_lock:
            if not self._published:
                self.cancel_event.set()

    def _check_cancelled(self):
        if self.cancel_event.is_set():
            raise AtlasProcessingCancelled("Project save cancelled")

    def dispose_snapshot(self):
        image = self.snapshot.pop("image", None)
        self.snapshot.clear()
        if image is not None:
            image.close()

    def run(self):
        error, cancelled, locked = "", False, False
        try:
            self._check_cancelled()

            def before_publish(_staged):
                nonlocal locked
                self._publish_lock.acquire()
                locked = True
                self._check_cancelled()

            try:
                # Core saving publishes only into our private staging file.
                # Cancellation and final publication share one short lock.
                with staged_output_path(
                        self.path, preserve_existing_mode=True,
                        before_publish=before_publish) as staged:
                    save_project(
                        staged, self.snapshot["source"], self.snapshot["size"],
                        self.snapshot["regions"], self.snapshot["settings"],
                        self.snapshot["image"],
                        cancel_check=self.cancel_event.is_set,
                        progress=self.progress_ready.emit,
                    )
                self._published = True
            finally:
                if locked:
                    self._publish_lock.release()
        except AtlasProcessingCancelled:
            cancelled = True
        except Exception as exc:
            error = str(exc)
        finally:
            self.dispose_snapshot()
            self.result_ready.emit(error, cancelled)


class _AtlasExportWorker(QThread):
    result_ready = pyqtSignal(str, bool)

    def __init__(self, snapshot, path):
        super().__init__()
        self.snapshot = snapshot
        self.path = path
        self.cancel_event = Event()
        self._publish_lock = Lock()
        self._published = False

    def cancel(self):
        with self._publish_lock:
            if not self._published:
                self.cancel_event.set()

    def _check_cancelled(self):
        if self.cancel_event.is_set():
            raise _AtlasExportCancelled()

    def run(self):
        error = ""
        cancelled = False
        locked = False
        try:
            self._check_cancelled()
            with _render_atlas(
                self.snapshot["image"], self.snapshot["regions"],
                self.snapshot["details"], self.snapshot["shading"],
                cancel_check=self.cancel_event.is_set,
            ) as composite:
                self._check_cancelled()
                if isinstance(composite, TileDocument) and self.snapshot["upscale"] == 1:
                    regions = self.snapshot["regions"]
                    if type(regions) is not list or len(regions) > MAX_REGIONS:
                        raise ValueError("Invalid or oversized region list")
                    for region in regions:
                        _region_box(region, composite.size)

                    def before_document_publish(_staged):
                        nonlocal locked
                        self._publish_lock.acquire()
                        locked = True
                        self._check_cancelled()

                    try:
                        export_document_png(
                            composite, self.path, cancel_check=self.cancel_event.is_set,
                            before_publish=before_document_publish,
                        )
                        self._published = True
                    finally:
                        if locked:
                            self._publish_lock.release()
                    return
                with reconstruct_atlas(
                    composite, self.snapshot["regions"], upscale=self.snapshot["upscale"],
                ) as atlas:
                    self._check_cancelled()

                    def before_publish(_staged):
                        nonlocal locked
                        self._publish_lock.acquire()
                        locked = True
                        self._check_cancelled()

                    try:
                        with staged_output_path(self.path, before_publish=before_publish) as staged:
                            with open(staged, "wb") as stream:
                                atlas.save(
                                    _CancellablePngWriter(stream, self._check_cancelled),
                                    format="PNG",
                                )
                        self._published = True
                    finally:
                        if locked:
                            self._publish_lock.release()
        except (_AtlasExportCancelled, AtlasProcessingCancelled):
            cancelled = True
        except Exception as exception:
            error = str(exception)
        finally:
            self.snapshot["image"].close()
            self.result_ready.emit(error, cancelled)


def _dropped_image_path(mime_data):
    urls = mime_data.urls() if mime_data.hasUrls() else []
    if len(urls) != 1 or not urls[0].isLocalFile():
        return None
    path = urls[0].toLocalFile()
    if Path(path).suffix.lower() not in SUPPORTED_READ or not Path(path).is_file():
        return None
    return path


def _load_import_image(path, pixel_limit=MAX_ATLAS_PIXELS):
    try:
        with Image.open(path) as probe:
            if probe.width * probe.height > pixel_limit:
                raise ValueError(f"Image exceeds the {pixel_limit:,}-pixel working limit")
    except Image.UnidentifiedImageError:
        pass
    image = load_image(path, pixel_limit=pixel_limit)
    if image.width * image.height > pixel_limit:
        image.close()
        raise ValueError(f"Image exceeds the {pixel_limit:,}-pixel working limit")
    return image


def _load_builder_import(path):
    """Use streaming storage for oversized PNGs; retain legacy support otherwise."""
    with Image.open(path) as probe:
        oversized = probe.width * probe.height > MAX_ATLAS_PIXELS
        image_format = probe.format
    if not oversized:
        return _load_import_image(path)
    if image_format != "PNG":
        raise ValueError(
            "Large Atlas Builder documents currently require a non-interlaced "
            "8-bit PNG; other formats remain limited to the standard working size."
        )
    return import_document_png(path)


def _render_atlas(
        base, regions, details, shading, *, include_details=True,
        cancel_check=None, progress_callback=None):
    with materialize_shading_layers(
            shading, base.size, tiled=isinstance(base, TileDocument),
            cancel_check=cancel_check) as layers:
        return render_details(
            base, regions, details, include_details=include_details,
            shading_layers=layers if layers else None,
            cancel_check=cancel_check, progress_callback=progress_callback,
        )


def _is_finite_number(value) -> bool:
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _pil_to_pixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    try:
        raw = rgba.tobytes()
        qimage = QImage(
            raw, rgba.width, rgba.height, rgba.width * 4,
            QImage.Format.Format_RGBA8888,
        ).copy()
        return QPixmap.fromImage(qimage)
    finally:
        rgba.close()


def _atlas_canvas_preview(image, *, cancel_check=None) -> tuple[Image.Image, bool]:
    """Return a bounded display image while keeping editing data full resolution."""
    if (image.width * image.height <= _ATLAS_CANVAS_PREVIEW_MAX_PIXELS
            and not isinstance(image, TileDocument)):
        return image, False
    factor = max(
        2, math.ceil(math.sqrt(
            image.width * image.height / _ATLAS_CANVAS_PREVIEW_MAX_PIXELS
        )),
    )
    while (
        math.ceil(image.width / factor) * math.ceil(image.height / factor)
        > _ATLAS_CANVAS_PREVIEW_MAX_PIXELS
    ):
        factor += 1
    if not isinstance(image, TileDocument):
        return image.reduce(factor), True
    preview = Image.new(image.mode, (
        math.ceil(image.width / factor), math.ceil(image.height / factor),
    ))
    try:
        for (left, top, right, bottom), _ in iter_tiles(
                (0, 0, preview.width, preview.height), tile_size=128,
                cancel_check=cancel_check):
            with image.crop((left * factor, top * factor,
                             min(right * factor, image.width),
                             min(bottom * factor, image.height))) as window:
                with window.reduce(factor) as reduced:
                    preview.paste(reduced, (left, top))
        return preview, True
    except Exception:
        preview.close()
        raise


def _supports_atlas_document(image):
    if isinstance(image, TileDocument):
        return max(image.size) <= MAX_DIMENSION and image.width * image.height <= MAX_DOCUMENT_PIXELS
    return (image.width * image.height >= _ATLAS_DOCUMENT_MIN_PIXELS
            and max(image.size) <= MAX_DIMENSION
            and not any(image.info.get(key) for key in ("icc_profile", "exif")))


def _atlas_history_checkpoint(image):
    if isinstance(image, TileDocument):
        return image.copy()
    if _supports_atlas_document(image):
        return TileDocument.from_image(image)
    return image.copy()


def _atlas_history_pillow(image):
    return image.copy()


def _atlas_images_equal(first, second):
    if first is None or first.size != second.size or first.mode != second.mode:
        return False
    if (isinstance(first, TileDocument) and isinstance(second, TileDocument)
            and first.content_identity is second.content_identity):
        return True
    for box, _ in iter_tiles((0, 0, second.width, second.height),
                             tile_size=_ATLAS_HISTORY_TILE_SIZE):
        with first.crop(box) as old, second.crop(box) as new:
            with ImageChops.difference(old, new) as diff:
                if diff.getbbox(alpha_only=False) is not None:
                    return False
    return True


def _close_project(document):
    close = getattr(document, "close", None)
    if close is not None:
        close()


class _ProjectMetadata(dict):
    """Detached metadata; embedded v2 pixels are reopened only when needed."""


def _project_content_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        signature = stream.read(4)
        limit = (MAX_PROJECT_BYTES + MAX_DOCUMENT_PIXELS * 4 + 16 * 1024 * 1024
                 if signature.startswith(b"PK") else MAX_PROJECT_BYTES)
        if os.fstat(stream.fileno()).st_size > limit:
            raise ValueError("Atlas project exceeds the size limit")
        digest.update(signature)
        count = len(signature)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            count += len(chunk)
            if count > limit:
                raise ValueError("Atlas project exceeds the size limit")
            digest.update(chunk)
    return digest.digest()


def _load_project_metadata(path):
    fingerprint = _project_content_digest(path)
    document = load_project(path)
    try:
        result = _ProjectMetadata(document)
        result.embedded_path = path if getattr(document, "tile_document", None) is not None else None
        if result.embedded_path is not None and _project_content_digest(path) != fingerprint:
            raise ValueError("Workspace project changed while loading")
        result.fingerprint = fingerprint
        return result
    finally:
        _close_project(document)


def _atlas_history_delta(before: Image.Image, after: Image.Image):
    """Capture changed pixels as bounded reversible tiles; None signals a size change."""
    if before.size != after.size or before.mode != after.mode:
        return None
    if isinstance(before, TileDocument):
        return TilePatch.between(before, after)
    changes = []
    try:
        for (left, top, right, bottom), _expanded in iter_tiles(
                (0, 0, before.width, before.height),
                tile_size=_ATLAS_HISTORY_TILE_SIZE):
            box = (left, top, right, bottom)
            with before.crop(box) as old_tile, after.crop(box) as new_tile:
                with ImageChops.difference(old_tile, new_tile) as difference:
                    changed = difference.getbbox(alpha_only=False)
                if changed is None:
                    continue
                patch_box = (
                    left + changed[0], top + changed[1],
                    left + changed[2], top + changed[3],
                )
                with old_tile.crop(changed) as old_patch, new_tile.crop(changed) as new_patch:
                    old_saved = old_patch.copy()
                    try:
                        new_saved = new_patch.copy()
                    except Exception:
                        old_saved.close()
                        raise
                    changes.append((patch_box, old_saved, new_saved))
        return changes
    except Exception:
        _close_atlas_history_delta(changes)
        raise


def _close_atlas_history_delta(delta) -> None:
    if isinstance(delta, TilePatch):
        delta.close()
    elif delta is not None:
        for _box, before, after in delta:
            before.close()
            after.close()


def _apply_atlas_history_delta(image: Image.Image, delta, *, forward: bool) -> None:
    if isinstance(delta, TilePatch):
        delta.apply_image(image, forward=forward)
        return
    for box, before, after in delta:
        patch = after if forward else before
        image.paste(patch, box)


class _AtlasPreviewItem(QGraphicsPixmapItem):
    def __init__(self, pixmap, size):
        super().__init__(pixmap)
        self._source_size = size
        self._tiles = OrderedDict()
        self._tile_bytes = 0
        self._show_detail = False

    def set_detail_enabled(self, enabled):
        if self._show_detail != enabled:
            self._show_detail = enabled
            self.update()

    def add_tile(self, box, pixmap):
        previous = self._tiles.pop(box, None)
        if previous is not None:
            self._tile_bytes -= previous.width() * previous.height() * 4
        self._tiles[box] = pixmap
        self._tile_bytes += pixmap.width() * pixmap.height() * 4
        while self._tile_bytes > _ATLAS_CANVAS_CACHE_BYTES:
            _box, removed = self._tiles.popitem(last=False)
            self._tile_bytes -= removed.width() * removed.height() * 4
        self.update()

    def paint(self, painter, option, widget=None):
        if not self._show_detail or not self._tiles:
            super().paint(painter, option, widget)
            return
        sx = self.pixmap().width() / self._source_size[0]
        sy = self.pixmap().height() / self._source_size[1]
        coarse = QPainterPath()
        coarse.addRect(self.boundingRect())
        tiles = QPainterPath()
        for left, top, right, bottom in self._tiles:
            tiles.addRect(QRectF(left * sx, top * sy,
                                 (right - left) * sx, (bottom - top) * sy))
        painter.save()
        painter.setClipPath(coarse.subtracted(tiles), Qt.ClipOperation.IntersectClip)
        super().paint(painter, option, widget)
        painter.restore()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        for (left, top, right, bottom), pixmap in self._tiles.items():
            target = QRectF(left * sx, top * sy,
                            (right - left) * sx, (bottom - top) * sy)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        painter.restore()


class AtlasCanvas(QGraphicsView):
    image_dropped = pyqtSignal(str)
    asset_dropped = pyqtSignal(str, QPointF)
    selection_finished = pyqtSignal(int, int, int, int)
    polygon_finished = pyqtSignal(object)
    material_point_moved = pyqtSignal(int, float, float)
    material_point_selected = pyqtSignal(int)
    material_point_drag_finished = pyqtSignal(int, bool)
    material_point_added = pyqtSignal(float, float)
    region_vertex_moved = pyqtSignal(int, int, int, int)
    region_contour_vertex_moved = pyqtSignal(int, int, int, int, int)
    region_vertex_drag_finished = pyqtSignal(bool)
    detail_transform_preview = pyqtSignal(int, object)
    detail_transform_finished = pyqtSignal(int, object)
    brush_stroke_finished = pyqtSignal(object)
    brush_source_selected = pyqtSignal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setBackgroundBrush(QColor("#20242b"))
        self.setToolTip("Ctrl+wheel to zoom; Ctrl+0 fits the atlas.")
        self._pixmap_item = None
        self._preview_source = None
        self._preview_source_owned = False
        self._preview_pending = []
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._load_visible_preview_tile)
        self._zoomed = False
        self._detection_candidate_preview = None
        self._detection_candidate_preview_item = None
        self._selection_enabled = False
        self._selection_mode = "rectangle"
        self._selection_start: QPointF | None = None
        self._rubber_band = None
        self._selection_points: list[QPointF] = []
        self._selection_path_item = None
        self._brush_enabled = False
        self._brush_points = None
        self._region_items = []
        self._material_handles = []
        self._free_material_handle_start = 0
        self._free_material_handle_edit = False
        self._material_drag_changed = False
        self._material_origin = (0, 0)
        self._dragged_material_point = None
        self._selected_material_point = -1
        self._vertex_path_item = None
        self._silhouette_triangle_item = None
        self._vertex_handles = []
        self._vertex_points = []
        self._vertex_contours = []
        self._vertex_is_legacy = False
        self._vertex_origin = (0, 0)
        self._vertex_bounds = (0, 0)
        self._vertex_region = -1
        self._dragged_vertex = None
        self._vertex_drag_changed = False
        self._detail_outline = None
        self._detail_handles = []
        self._detail_drag = None
        self._detail_layer_index = -1
        self._detail_layer = None
        self._detail_rect = QRectF()
        self._detail_source_size = None
        self._detail_snap = False
        self._detail_snap_regions = []

    def dragEnterEvent(self, event):
        if (_dropped_image_path(event.mimeData())
                or event.mimeData().hasFormat("application/x-formatomancer-atlas-asset")):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if (_dropped_image_path(event.mimeData())
                or event.mimeData().hasFormat("application/x-formatomancer-atlas-asset")):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat("application/x-formatomancer-atlas-asset"):
            identity = bytes(
                mime.data("application/x-formatomancer-atlas-asset")
            ).decode("ascii", errors="ignore")
            if identity:
                self.asset_dropped.emit(
                    identity, self.mapToScene(event.position().toPoint())
                )
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        path = _dropped_image_path(event.mimeData())
        if path:
            self.image_dropped.emit(path)
            event.acceptProposedAction()
        else:
            event.ignore()


    def set_selection_mode(self, mode: str) -> None:
        if mode not in ("rectangle", "polygon", "freehand"):
            raise ValueError("Unsupported canvas selection mode")
        self._selection_mode = mode

    def set_selection_enabled(self, enabled: bool) -> None:
        self._selection_enabled = bool(enabled)
        self.setDragMode(
            QGraphicsView.DragMode.NoDrag if enabled
            else QGraphicsView.DragMode.ScrollHandDrag
        )
        self.viewport().setCursor(
            Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.OpenHandCursor
        )

    def set_image(
        self, image: Image.Image, regions: list[dict], selected: int = -1, *,
        candidate_preview: bool = True, take_ownership: bool = False,
        preserve_view: bool = False, borrow_document: bool = False,
        preview_image: Image.Image | None = None,
    ) -> None:
        if (borrow_document and (
                not isinstance(image, TileDocument) or take_ownership)):
            raise ValueError("Only a non-owned TileDocument can be borrowed")
        preserve_view = (
            preserve_view and self._pixmap_item is not None and self._zoomed
            and self._scene.sceneRect().size() == QRectF(
                0, 0, image.width, image.height,
            ).size()
        )
        if preserve_view:
            previous_transform = self.transform()
            previous_center = self.mapToScene(self.viewport().rect().center())
        self._clear_preview_source()
        self._scene.clear()
        self._region_items.clear()
        self._material_handles.clear()
        self._free_material_handle_start = 0
        self._vertex_path_item = None
        self._silhouette_triangle_item = None
        self._vertex_handles.clear()
        self._detail_outline = None
        self._detail_handles.clear()
        self._vertex_points = []
        self._vertex_contours = []
        self._dragged_vertex = None
        self._selection_start = None
        self._rubber_band = None
        self._selection_points.clear()
        self._selection_path_item = None
        if preview_image is None:
            preview, owns_preview = _atlas_canvas_preview(image)
        else:
            preview, owns_preview = preview_image, False
        try:
            pixmap = _pil_to_pixmap(preview)
        finally:
            needs_source = owns_preview or isinstance(image, TileDocument)
            if needs_source:
                preview.close()
        self._pixmap_item = _AtlasPreviewItem(pixmap, image.size)
        self._scene.addItem(self._pixmap_item)
        if owns_preview:
            if borrow_document:
                self._preview_source = image
                self._preview_source_owned = False
            else:
                self._preview_source = image if take_ownership else image.copy()
                self._preview_source_owned = True
        self._pixmap_item.setTransform(QTransform.fromScale(
            image.width / pixmap.width(), image.height / pixmap.height(),
        ))
        self._pixmap_item.setZValue(0)
        self._detection_candidate_preview_item = None
        if not candidate_preview:
            self.set_detection_candidate_preview(None)
        else:
            self._add_detection_candidate_preview_item()
        for index, region in enumerate(regions):
            rect = QRectF(region["x"], region["y"], region["width"], region["height"])
            color = QColor("#ffcf5a" if index == selected else "#52d6d0")
            pen = QPen(color, 0)
            pen.setCosmetic(True)
            item = QGraphicsRectItem(rect)
            item.setPen(pen)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            item.setZValue(2)
            self._scene.addItem(item)
            self._region_items.append(item)
        self._scene.setSceneRect(QRectF(0, 0, image.width, image.height))
        if preserve_view:
            self.setTransform(previous_transform)
            self.centerOn(previous_center)
        else:
            self._zoomed = False
            self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._schedule_visible_preview()
        if take_ownership and not needs_source:
            image.close()

    def _clear_preview_source(self):
        self._preview_timer.stop()
        self._preview_pending.clear()
        source = self._preview_source
        self._preview_source = None
        if source is not None and self._preview_source_owned:
            source.close()
        self._preview_source_owned = False

    def _schedule_visible_preview(self):
        if self._preview_source is None or self._pixmap_item is None:
            return
        self._preview_timer.start(0)

    def _load_visible_preview_tile(self):
        if self._preview_source is None or self._pixmap_item is None:
            return
        item = self._pixmap_item
        image = self._preview_source
        preview_scale = min(item.pixmap().width() / image.width,
                            item.pixmap().height() / image.height)
        view_scale = max(abs(self.transform().m11()), abs(self.transform().m22()))
        if view_scale <= preview_scale:
            item.set_detail_enabled(False)
            self._preview_pending.clear()
            return
        item.set_detail_enabled(True)
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        visible = visible.intersected(QRectF(0, 0, image.width, image.height))
        if visible.isEmpty():
            self._preview_pending.clear()
            return
        size = _ATLAS_CANVAS_TILE_SIZE
        left = max(0, math.floor(visible.left() / size) * size)
        top = max(0, math.floor(visible.top() / size) * size)
        right = min(image.width, math.ceil(visible.right()))
        bottom = min(image.height, math.ceil(visible.bottom()))
        boxes = [
            (x, y, min(image.width, x + size), min(image.height, y + size))
            for y in range(top, bottom, size)
            for x in range(left, right, size)
        ]
        center = visible.center()
        boxes.sort(key=lambda box: (
            (box[0] + box[2]) / 2 - center.x()
        ) ** 2 + (
            (box[1] + box[3]) / 2 - center.y()
        ) ** 2)
        max_tiles = _ATLAS_CANVAS_CACHE_BYTES // (size * size * 4)
        boxes = boxes[:max_tiles]
        for box in boxes:
            if box in item._tiles:
                item._tiles.move_to_end(box)
        self._preview_pending = [box for box in boxes if box not in item._tiles]
        if not self._preview_pending:
            return
        box = self._preview_pending.pop(0)
        with image.crop(box) as tile:
            item.add_tile(box, _pil_to_pixmap(tile))
        if self._preview_pending:
            self._preview_timer.start(0)

    def set_detection_candidate_preview(
        self, preview: Image.Image | QPainterPath | None,
        origin: tuple[int, int] = (0, 0), *, bounds_only: bool = False,
        mask_path: bool = False,
    ) -> None:
        if self._detection_candidate_preview_item is not None:
            self._scene.removeItem(self._detection_candidate_preview_item)
            self._detection_candidate_preview_item = None
        self._detection_candidate_preview = None
        if isinstance(preview, Image.Image):
            x, y = origin
            self._detection_candidate_preview = (
                "pixmap", _pil_to_pixmap(preview), x, y,
            )
        elif preview is not None:
            self._detection_candidate_preview = (
                "path", QPainterPath(preview), bounds_only, mask_path,
            )
        else:
            self._detection_candidate_preview = None
        self._add_detection_candidate_preview_item()

    def _add_detection_candidate_preview_item(self) -> None:
        if self._detection_candidate_preview is None:
            return
        preview = self._detection_candidate_preview
        if preview[0] == "pixmap":
            _, pixmap, x, y = preview
            item = self._scene.addPixmap(pixmap)
            item.setOffset(x, y)
        else:
            _, path, bounds_only, mask_path = preview
            item = QGraphicsPathItem(path)
            if bounds_only:
                pen = QPen(QColor("#ffd166"), 0, Qt.PenStyle.DashLine)
                item.setBrush(QColor(255, 209, 102, 24))
            elif mask_path:
                pen = QPen(Qt.PenStyle.NoPen)
                item.setBrush(QColor(255, 174, 56, 112))
            else:
                pen = QPen(QColor(255, 174, 56, 160), 0)
                item.setBrush(QColor(255, 174, 56, 112))
            pen.setCosmetic(True)
            item.setPen(pen)
            self._scene.addItem(item)
        self._detection_candidate_preview_item = item
        self._detection_candidate_preview_item.setAcceptedMouseButtons(
            Qt.MouseButton.NoButton
        )
        self._detection_candidate_preview_item.setZValue(1)

    def set_silhouette_triangles(self, triangles, origin: tuple[int, int]) -> None:
        """Show the active contour-constrained mapping topology over the preview."""
        if self._silhouette_triangle_item is not None:
            self._scene.removeItem(self._silhouette_triangle_item)
            self._silhouette_triangle_item = None
        if not triangles:
            return
        path = QPainterPath()
        for triangle in triangles:
            if len(triangle) != 3:
                continue
            first, *rest = triangle
            path.moveTo(origin[0] + first[0], origin[1] + first[1])
            for x, y in rest:
                path.lineTo(origin[0] + x, origin[1] + y)
            path.closeSubpath()
        pen = QPen(QColor("#78e2f2"), 0)
        pen.setCosmetic(True)
        self._silhouette_triangle_item = self._scene.addPath(path, pen)
        self._silhouette_triangle_item.setAcceptedMouseButtons(
            Qt.MouseButton.NoButton
        )
        self._silhouette_triangle_item.setZValue(3)

    def set_region_vertices(
        self, region_index: int, points: list[list[int]], origin: tuple[int, int],
        bounds: tuple[int, int], *, enabled: bool,
    ) -> None:
        self._set_region_contours(
            region_index, [points] if points else [], origin, bounds,
            enabled=enabled, legacy=True,
        )

    def set_region_contours(
        self, region_index: int, contours: list[list[list[int]]],
        origin: tuple[int, int], bounds: tuple[int, int], *, enabled: bool,
    ) -> None:
        self._set_region_contours(
            region_index, contours, origin, bounds, enabled=enabled, legacy=False,
        )

    def _set_region_contours(
        self, region_index: int, contours: list[list[list[int]]],
        origin: tuple[int, int], bounds: tuple[int, int], *,
        enabled: bool, legacy: bool,
    ) -> None:
        if self._vertex_path_item is not None:
            self._scene.removeItem(self._vertex_path_item)
            self._vertex_path_item = None
        for handle in self._vertex_handles:
            self._scene.removeItem(handle)
        self._vertex_handles.clear()
        self._vertex_points = []
        self._vertex_contours = []
        self._vertex_region = region_index
        self._vertex_origin = origin
        self._vertex_bounds = bounds
        self._vertex_is_legacy = legacy
        if not enabled:
            return
        self._vertex_contours = [
            [tuple(point) for point in contour] for contour in contours
        ]
        self._vertex_points = (
            self._vertex_contours[0] if self._vertex_contours else []
        )
        self._refresh_vertex_contour()
        for contour_index, contour in enumerate(self._vertex_contours):
            for point_index, (x, y) in enumerate(contour):
                handle = self._scene.addEllipse(
                    -5, -5, 10, 10, QPen(QColor("#20242b")),
                    QColor("#ffe066" if contour_index == 0 else "#71e6cf"),
                )
                handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                handle.setPos(origin[0] + x, origin[1] + y)
                handle.setZValue(6)
                handle.setData(0, (contour_index, point_index))
                self._vertex_handles.append(handle)

    def _refresh_vertex_contour(self) -> None:
        if self._vertex_path_item is not None:
            self._scene.removeItem(self._vertex_path_item)
        if not self._vertex_contours:
            self._vertex_path_item = None
            return
        path = QPainterPath()
        for contour in self._vertex_contours:
            if len(contour) < 2:
                continue
            path.moveTo(
                self._vertex_origin[0] + contour[0][0],
                self._vertex_origin[1] + contour[0][1],
            )
            for x, y in contour[1:]:
                path.lineTo(self._vertex_origin[0] + x, self._vertex_origin[1] + y)
            path.closeSubpath()
        pen = QPen(QColor("#ffe066"), 0)
        pen.setCosmetic(True)
        self._vertex_path_item = self._scene.addPath(path, pen)
        self._vertex_path_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._vertex_path_item.setZValue(5)

    def set_material_points(self, points, origin, selected_index: int = -1) -> None:
        for handle in self._material_handles:
            self._scene.removeItem(handle)
        self._material_handles.clear()
        self._material_origin = origin
        self._selected_material_point = selected_index
        for index, (x, y) in enumerate(points):
            handle = self._scene.addEllipse(-5, -5, 10, 10, QPen(QColor("#20242b")),
                                            QColor("#ff8c42" if index == selected_index else "#ffe066"))
            handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            handle.setPos(origin[0] + x, origin[1] + y)
            handle.setZValue(5)
            self._material_handles.append(handle)
        self._free_material_handle_start = len(self._material_handles)

    def set_free_material_handles(self, points, selected_index: int = -1,
                                  *, enabled: bool = False) -> None:
        for handle in self._material_handles[self._free_material_handle_start:]:
            self._scene.removeItem(handle)
        del self._material_handles[self._free_material_handle_start:]
        self._free_material_handle_edit = bool(enabled)
        for index, (x, y) in enumerate(points):
            handle = self._scene.addEllipse(
                -6, -6, 12, 12, QPen(QColor("#20242b")),
                QColor("#ff8c42" if index == selected_index else "#62d6a8"),
            )
            handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            handle.setPos(self._material_origin[0] + x, self._material_origin[1] + y)
            handle.setZValue(7)
            self._material_handles.append(handle)

    def set_detail_handles(self, layers, selected_index: int, *, enabled: bool,
                           regions=(), snap: bool = False) -> None:
        self._detail_outline = None
        self._detail_handles.clear()
        self._detail_layer_index = -1
        self._detail_layer = None
        self._detail_source_size = None
        self._detail_snap = bool(snap)
        self._detail_snap_regions = [
            region for region in regions if not region.get("locked", False)
        ]
        if not enabled or not 0 <= selected_index < len(layers):
            return
        layer = layers[selected_index]
        if not layer["visible"] or layer.get("conform") is not None:
            return
        from .atlas_details import _decode, _transformed_size
        with _decode(layer) as image:
            self._detail_source_size = image.size
            width, height = _transformed_size(image.size, layer)
        angle = math.radians(layer["rotation"])
        bounds_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle))) + 2
        bounds_height = math.ceil(abs(height * math.cos(angle)) + abs(width * math.sin(angle))) + 2
        x, y = layer["x"], layer["y"]
        rect = QRectF(x, y, bounds_width, bounds_height)
        self._detail_layer_index = selected_index
        self._detail_layer = copy.deepcopy(layer)
        self._detail_rect = rect
        pen = QPen(QColor("#ffe066"), 0)
        pen.setCosmetic(True)
        self._detail_outline = self._scene.addRect(rect, pen)
        self._detail_outline.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._detail_outline.setZValue(7)
        center_x, center_y = rect.center().x(), rect.center().y()
        positions = (
            ("scale", QPointF(rect.right(), rect.bottom()), "#ff8c42"),
            ("rotate", QPointF(center_x, rect.top() - 18), "#71e6cf"),
        )
        for kind, point, color in positions:
            handle = self._scene.addEllipse(-5, -5, 10, 10, QPen(QColor("#20242b")), QColor(color))
            handle.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            handle.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            handle.setPos(point)
            handle.setZValue(8)
            self._detail_handles.append((kind, handle))

    @staticmethod
    def _detail_bounds(layer, size, x=None, y=None, scale=None, rotation=None):
        scale = layer["scale"] if scale is None else scale
        rotation = layer["rotation"] if rotation is None else rotation
        x = layer["x"] if x is None else x
        y = layer["y"] if y is None else y
        width = max(1, round(size[0] * scale / 100))
        height = max(1, round(size[1] * scale / 100))
        angle = math.radians(rotation)
        return (
            x, y,
            math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle))) + 2,
            math.ceil(abs(height * math.cos(angle)) + abs(width * math.sin(angle))) + 2,
        )

    def _start_detail_drag(self, index, kind, point, layer, source_size):
        x, y, width, height = self._detail_bounds(layer, source_size)
        center = QPointF(x + width / 2, y + height / 2)
        vector = point - center
        self._detail_drag = {
            "index": index, "kind": kind, "start": point, "center": center,
            "x": layer["x"], "y": layer["y"], "scale": layer["scale"],
            "rotation": layer["rotation"], "size": source_size,
            "distance": max(1.0, math.hypot(vector.x(), vector.y())),
            "angle": math.degrees(math.atan2(vector.y(), vector.x())),
            "values": {key: layer[key] for key in ("x", "y", "scale", "rotation")},
        }

    def _update_detail_drag(self, point):
        drag = self._detail_drag
        if drag is None:
            return
        values = dict(drag["values"])
        if drag["kind"] == "move":
            values["x"] = round(drag["x"] + point.x() - drag["start"].x())
            values["y"] = round(drag["y"] + point.y() - drag["start"].y())
            values["x"] = min(32768, max(-32768, values["x"]))
            values["y"] = min(32768, max(-32768, values["y"]))
            if self._detail_snap and self._detail_snap_regions:
                _, _, width, height = self._detail_bounds(
                    {"scale": drag["scale"], "rotation": drag["rotation"],
                     "x": drag["x"], "y": drag["y"]},
                    drag["size"],
                )
                x_edges, y_edges = [], []
                for region in self._detail_snap_regions:
                    rx, ry = region["x"], region["y"]
                    rw, rh = region["width"], region["height"]
                    x_edges.extend((rx, rx + rw, rx - width, rx + rw - width))
                    y_edges.extend((ry, ry + rh, ry - height, ry + rh - height))
                near_x = min(x_edges, key=lambda edge: abs(edge - values["x"]))
                near_y = min(y_edges, key=lambda edge: abs(edge - values["y"]))
                if abs(near_x - values["x"]) <= 5:
                    values["x"] = near_x
                if abs(near_y - values["y"]) <= 5:
                    values["y"] = near_y
        elif drag["kind"] == "scale":
            vector = point - drag["center"]
            distance = max(1.0, math.hypot(vector.x(), vector.y()))
            values["scale"] = min(400, max(1, round(drag["scale"] * distance / drag["distance"])))
        elif drag["kind"] == "rotate":
            vector = point - drag["center"]
            angle = math.degrees(math.atan2(vector.y(), vector.x()))
            delta = angle - drag["angle"]
            while delta > 180:
                delta -= 360
            while delta < -180:
                delta += 360
            values["rotation"] = min(180, max(-180, round(drag["rotation"] + delta)))
        if drag["kind"] in ("scale", "rotate"):
            _, _, width, height = self._detail_bounds(
                {"scale": drag["scale"], "rotation": drag["rotation"],
                 "x": drag["x"], "y": drag["y"]},
                drag["size"], scale=values["scale"], rotation=values["rotation"],
            )
            values["x"] = round(drag["center"].x() - width / 2)
            values["y"] = round(drag["center"].y() - height / 2)
        if values != drag["values"]:
            drag["values"] = values
            self.detail_transform_preview.emit(drag["index"], values)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._pixmap_item is not None and not self._zoomed:
            self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._schedule_visible_preview()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if hasattr(self, "_preview_timer"):
            self._schedule_visible_preview()

    def wheelEvent(self, event):
        if (self._pixmap_item is not None
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.angleDelta().y()):
            factor = 1.25 if event.angleDelta().y() > 0 else 0.8
            scale = self.transform().m11()
            if 0.01 <= scale * factor <= 16:
                self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
                self.scale(factor, factor)
                self._zoomed = True
                self._schedule_visible_preview()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event):
        if (self._pixmap_item is not None
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.key() == Qt.Key.Key_0):
            self._zoomed = False
            self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
            self._schedule_visible_preview()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._clear_preview_source()
        super().closeEvent(event)

    def set_brush_enabled(self, enabled: bool) -> None:
        self._brush_enabled = bool(enabled)
        if not self._brush_enabled:
            self._brush_points = None

    def mousePressEvent(self, event):
        if (self._brush_enabled and event.button() == Qt.MouseButton.LeftButton
                and self._pixmap_item is not None):
            point = self.mapToScene(event.position().toPoint())
            bounds = self._scene.sceneRect()
            if bounds.contains(point):
                if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                    self.brush_source_selected.emit(point.x(), point.y())
                else:
                    self._brush_points = [(point.x(), point.y())]
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._detail_layer is not None:
                for kind, handle in self._detail_handles:
                    position = self.mapFromScene(handle.pos())
                    if (position - event.position().toPoint()).manhattanLength() <= 14:
                        self._start_detail_drag(
                            self._detail_layer_index, kind,
                            self.mapToScene(event.position().toPoint()),
                            self._detail_layer, self._detail_source_size,
                        )
                        event.accept()
                        return
                point = self.mapToScene(event.position().toPoint())
                if self._detail_rect.contains(point):
                    self._start_detail_drag(
                        self._detail_layer_index, "move", point,
                        self._detail_layer, self._detail_source_size,
                    )
                    event.accept()
                    return
            indices = list(range(len(self._material_handles)))
            if self._selected_material_point in indices:
                indices.remove(self._selected_material_point)
                indices.insert(0, self._selected_material_point)
            for index in indices:
                handle = self._material_handles[index]
                if (index >= self._free_material_handle_start
                        and not self._free_material_handle_edit):
                    continue
                position = self.mapFromScene(handle.pos())
                if (position - event.position().toPoint()).manhattanLength() <= 12:
                    self._dragged_material_point = index
                    self._material_drag_changed = False
                    self._selected_material_point = index
                    self.material_point_selected.emit(index)
                    event.accept()
                    return
            if self._free_material_handle_edit and not self._selection_enabled:
                point = self.mapToScene(event.position().toPoint())
                bounds = self._scene.sceneRect()
                if bounds.contains(point):
                    self.material_point_added.emit(
                        point.x() - self._material_origin[0],
                        point.y() - self._material_origin[1],
                    )
                    event.accept()
                    return
            if not self._selection_enabled:
                for index, handle in enumerate(self._vertex_handles):
                    position = self.mapFromScene(handle.pos())
                    if (position - event.position().toPoint()).manhattanLength() <= 12:
                        self._dragged_vertex = handle.data(0)
                        self._vertex_drag_changed = False
                        event.accept()
                        return
        if (self._selection_enabled and event.button() == Qt.MouseButton.RightButton
                and self._selection_mode == "polygon"):
            self._finish_polygon()
            event.accept()
            return
        if (self._selection_enabled and event.button() == Qt.MouseButton.LeftButton
                and self._pixmap_item is not None):
            point = self.mapToScene(event.position().toPoint())
            if self._scene.sceneRect().contains(point):
                if self._selection_mode == "polygon":
                    self._selection_points.append(point)
                    self._refresh_selection_path(close=False)
                    event.accept()
                    return
                self._selection_start = point
                if self._selection_mode == "freehand":
                    self._selection_points = [point]
                    self._refresh_selection_path(close=False)
                else:
                    self._rubber_band = self._rubber_band or _SceneRubberBand(self._scene)
                    self._rubber_band.setRect(QRectF(point, point))
                    self._rubber_band.show()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._brush_points is not None:
            point = self.mapToScene(event.position().toPoint())
            bounds = self._scene.sceneRect()
            if bounds.contains(point):
                previous = self._brush_points[-1]
                if math.hypot(point.x() - previous[0], point.y() - previous[1]) >= 0.5:
                    self._brush_points.append((point.x(), point.y()))
            event.accept()
            return
        if self._detail_drag is not None:
            self._update_detail_drag(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        if self._dragged_vertex is not None:
            point = self.mapToScene(event.position().toPoint())
            x = min(max(round(point.x() - self._vertex_origin[0]), 0),
                    self._vertex_bounds[0] - 1)
            y = min(max(round(point.y() - self._vertex_origin[1]), 0),
                    self._vertex_bounds[1] - 1)
            ring_index, point_index = self._dragged_vertex
            contour = self._vertex_contours[ring_index]
            if contour[point_index] != (x, y):
                contour[point_index] = (x, y)
                handle_index = sum(
                    len(ring) for ring in self._vertex_contours[:ring_index]
                ) + point_index
                self._vertex_handles[handle_index].setPos(
                    self._vertex_origin[0] + x, self._vertex_origin[1] + y
                )
                self._refresh_vertex_contour()
                self._vertex_drag_changed = True
                self.region_contour_vertex_moved.emit(
                    self._vertex_region, ring_index, point_index, x, y
                )
                if self._vertex_is_legacy and ring_index == 0:
                    self.region_vertex_moved.emit(self._vertex_region, point_index, x, y)
            event.accept()
            return
        if self._dragged_material_point is not None:
            point = self.mapToScene(event.position().toPoint())
            bounds = self._scene.sceneRect()
            point.setX(min(max(point.x(), bounds.left()), bounds.right()))
            point.setY(min(max(point.y(), bounds.top()), bounds.bottom()))
            index = self._dragged_material_point
            if index < len(self._material_handles):
                self._material_handles[index].setPos(point)
                self._material_drag_changed = True
            self.material_point_moved.emit(
                index, point.x() - self._material_origin[0], point.y() - self._material_origin[1]
            )
            event.accept()
            return
        if (self._selection_start is not None
                and self._selection_mode == "freehand"):
            current = self.mapToScene(event.position().toPoint())
            if not self._selection_points or (
                abs(current.x() - self._selection_points[-1].x()) >= 2
                or abs(current.y() - self._selection_points[-1].y()) >= 2
            ):
                self._selection_points.append(current)
                self._refresh_selection_path(close=False)
            event.accept()
            return
        if self._selection_start is not None and self._rubber_band is not None:
            current = self.mapToScene(event.position().toPoint())
            bounds = self._scene.sceneRect()
            current.setX(min(max(current.x(), bounds.left()), bounds.right()))
            current.setY(min(max(current.y(), bounds.top()), bounds.bottom()))
            self._rubber_band.setRect(QRectF(self._selection_start, current).normalized())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._brush_points is not None and event.button() == Qt.MouseButton.LeftButton:
            points = self._brush_points
            self._brush_points = None
            point = self.mapToScene(event.position().toPoint())
            if self._scene.sceneRect().contains(point):
                points.append((point.x(), point.y()))
            self.brush_stroke_finished.emit(points)
            event.accept()
            return
        if self._detail_drag is not None and event.button() == Qt.MouseButton.LeftButton:
            drag = self._detail_drag
            self._detail_drag = None
            if drag["values"] != {
                key: drag[key] for key in ("x", "y", "scale", "rotation")
            }:
                self.detail_transform_finished.emit(drag["index"], drag["values"])
            event.accept()
            return
        if self._dragged_vertex is not None and event.button() == Qt.MouseButton.LeftButton:
            self._dragged_vertex = None
            changed = self._vertex_drag_changed
            self._vertex_drag_changed = False
            self.region_vertex_drag_finished.emit(changed)
            event.accept()
            return
        if self._dragged_material_point is not None and event.button() == Qt.MouseButton.LeftButton:
            index = self._dragged_material_point
            self._dragged_material_point = None
            if index >= self._free_material_handle_start:
                self.material_point_drag_finished.emit(
                    index - self._free_material_handle_start,
                    self._material_drag_changed,
                )
            self._material_drag_changed = False
            event.accept()
            return
        if (self._selection_start is not None and event.button() == Qt.MouseButton.LeftButton
                and self._selection_mode == "freehand"):
            current = self.mapToScene(event.position().toPoint())
            self._selection_points.append(current)
            self._selection_start = None
            self._emit_polygon_region()
            event.accept()
            return
        if (self._selection_start is not None and event.button() == Qt.MouseButton.LeftButton
                and self._rubber_band is not None):
            current = self.mapToScene(event.position().toPoint())
            bounds = self._scene.sceneRect()
            current.setX(min(max(current.x(), bounds.left()), bounds.right()))
            current.setY(min(max(current.y(), bounds.top()), bounds.bottom()))
            rect = QRectF(self._selection_start, current).normalized().intersected(bounds)
            self._rubber_band.hide()
            self._selection_start = None
            x, y = int(rect.left()), int(rect.top())
            right, bottom = int(rect.right()), int(rect.bottom())
            if right > x and bottom > y:
                self.selection_finished.emit(x, y, right - x, bottom - y)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._selection_enabled and self._selection_mode == "polygon":
            point = self.mapToScene(event.position().toPoint())
            if (self._scene.sceneRect().contains(point)
                    and (not self._selection_points
                         or (point - self._selection_points[-1]).manhattanLength() > 0.5)):
                self._selection_points.append(point)
            self._finish_polygon()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _refresh_selection_path(self, *, close: bool) -> None:
        if self._selection_path_item is not None:
            self._scene.removeItem(self._selection_path_item)
        if not self._selection_points:
            self._selection_path_item = None
            return
        path = QPainterPath(self._selection_points[0])
        for point in self._selection_points[1:]:
            path.lineTo(point)
        if close and len(self._selection_points) > 2:
            path.closeSubpath()
        item = QGraphicsPathItem(path)
        pen = QPen(QColor("#ffe066"), 0)
        pen.setCosmetic(True)
        item.setPen(pen)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        item.setZValue(4)
        self._scene.addItem(item)
        self._selection_path_item = item

    def _finish_polygon(self) -> None:
        unique = {(round(point.x()), round(point.y())) for point in self._selection_points}
        if len(unique) >= 3:
            self._emit_polygon_region()
        else:
            self._selection_points.clear()
            self._refresh_selection_path(close=False)

    def _emit_polygon_region(self) -> None:
        bounds = self._scene.sceneRect()
        points = [
            QPointF(
                min(max(point.x(), bounds.left()), bounds.right()),
                min(max(point.y(), bounds.top()), bounds.bottom()),
            )
            for point in self._selection_points
        ]
        left, top = int(min(point.x() for point in points)), int(min(point.y() for point in points))
        right, bottom = int(max(point.x() for point in points)), int(max(point.y() for point in points))
        width, height = right - left + 1, bottom - top + 1
        local_points = [
            [min(width - 1, max(0, round(point.x() - left))),
             min(height - 1, max(0, round(point.y() - top)))]
            for point in points
        ]
        self._selection_points.clear()
        self._refresh_selection_path(close=False)
        self.polygon_finished.emit({
            "x": left, "y": top, "width": width, "height": height,
            "points": local_points,
        })


class _AtlasAssetList(QListWidget):
    MIME_TYPE = "application/x-formatomancer-atlas-asset"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QListWidget.DragDropMode.DragOnly)

    def mimeData(self, items):
        mime = QMimeData()
        if items:
            identity = items[0].data(Qt.ItemDataRole.UserRole)
            if isinstance(identity, str):
                mime.setData(self.MIME_TYPE, identity.encode("ascii"))
        return mime


class _SceneRubberBand(QGraphicsRectItem):
    def __init__(self, scene):
        super().__init__()
        pen = QPen(QColor("#ffe066"), 0)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.setBrush(QColor(255, 224, 102, 48))
        self.setZValue(4)
        scene.addItem(self)
        self.hide()


class TextureAtlasBuilder(QWidget):
    """Edit UV regions without rearranging the imported atlas."""

    SHORTCUT_DEFS = (
        ("atlas_undo", "Ctrl+Z", "Undo Texture Atlas edit", "Texture Atlas Builder"),
        ("atlas_redo", "Ctrl+Shift+Z", "Redo Texture Atlas edit", "Texture Atlas Builder"),
    )

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._settings = settings
        self._tooltip_manager = None
        self._source_path = ""
        self._source_dimensions = None
        self._atlas_workspace_path = ""
        self._workspace_atlas_id = None
        self._workspace_region_ids_by_token = {}
        self._workspace_project_fingerprint = None
        self._workspace_member_dirty = False
        self._workspace_clean_state = None
        self._workspace_history = []
        self._workspace_history_index = 0
        self._workspace_history_path = None
        self._source_image: Image.Image | None = None
        self._working_image: Image.Image | None = None
        self._large_document_mode = False
        self._regions: list[dict] = []
        self._seam_links: list[tuple[int, str, int, str, bool]] = []
        self._selected = -1
        self._pending_detection_candidates = None
        self._detection_generation = 0
        self._detection_worker = None
        self._detection_worker_options = None
        self._detection_cancel_message = ""
        self._close_after_detection = False
        self._seam_worker = None
        self._seam_progress_dialog = None
        self._seam_cancel_button = None
        self._seam_progress_label = None
        self._close_after_seam_correction = False
        self._contour_sampling_records = []
        self._interior_sampling_records = []
        self._contour_sampling_vertices = []
        self._contour_vertices_region = None
        self._contour_vertices_identity = None
        self._region_tokens = []
        self._next_region_token = 0
        self._history_region_tokens = []
        self._detail_layers = []
        self._shading_layers = []
        self._history_shading = []
        self._updating_shading = False
        self._large_shading_preview_generation = 0
        self._large_shading_preview_worker = None
        self._large_shading_preview_closing = False
        self._large_shading_preview_pending = False
        self._large_shading_preview_displayed = False
        self._brush_source_point = None
        self._brush_source_detail_index = None
        self._complexion_color = (184, 126, 101)
        self._history_details = []
        self._history_contour_sampling = []
        self._history_interior_sampling = []
        self._updating_details = False
        self._material: Image.Image | None = None
        self._material_drop_transaction = None
        self._material_drop_committing = False
        self._material_drop_restoring = False
        self._material_workers = set()
        self._material_generation = 0
        self._material_pending = None
        self._close_after_material = False
        self._export_worker = None
        self._close_after_export = False
        self._project_save_worker = None
        self._project_save_pending = OrderedDict()
        self._project_save_generation = 0
        self._project_save_tokens = {}
        self._close_after_project_save = False
        self.destroyed.connect(
            lambda _obj, pending=self._project_save_pending:
            _dispose_project_save_pending(pending)
        )
        self._preview_image: Image.Image | None = None
        self._preview_kind: str | None = None
        self._linked_edge_dialog = None
        self._continuous_material_dialog = None
        self._material_preview_timer = QTimer(self)
        self._material_preview_timer.setSingleShot(True)
        self._material_preview_timer.setInterval(100)
        self._material_preview_timer.timeout.connect(self._show_material_preview)
        self._large_shading_preview_timer = QTimer(self)
        self._large_shading_preview_timer.setSingleShot(True)
        self._large_shading_preview_timer.setInterval(120)
        self._large_shading_preview_timer.timeout.connect(
            self._start_large_shading_preview
        )
        self._history: list[tuple[Image.Image | None, list[dict]]] = []
        self._history_deltas = []
        self._history_index = -1
        self._atlas_state_generation = 0
        self._history_material_settings = []
        self._history_seam_links = []
        self._updating_region_fields = False
        self._material_presets = self._read_material_presets()
        self._complexion_presets = normalize_complexion_presets(
            self._settings.get(COMPLEXION_PRESETS_SETTING, "")
            if self._settings is not None else []
        )
        self._body_layout = default_body_layout("realistic")
        self._body_layout_updating = False
        app_data = legacy_application_data_directory()
        self._asset_library_path = app_data / "atlas_assets.json"
        self._asset_library_error = ""
        try:
            self._asset_library = load_asset_library(self._asset_library_path)
        except (OSError, ValueError) as error:
            self._asset_library = empty_asset_library()
            self._asset_library_error = str(error)
        self._build_ui()
        self._setup_shortcuts()
        self._recovery_path = app_data / "texture_atlas_recovery.atlas.json"
        self._recovery_save_failed = False
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1500)
        self._autosave_timer.timeout.connect(self._autosave)
        for control in (
            self._detect_min, self._detect_alpha, self._detect_tolerance,
            self._detect_color_tolerance, self._detect_background_tolerance,
            self._detect_gradient_tolerance,
        ):
            control.valueChanged.connect(self._schedule_autosave)
            control.valueChanged.connect(self._cancel_stale_detection)
        self._detect_opaque_gutters.toggled.connect(self._schedule_autosave)
        self._detect_border_seeded.toggled.connect(self._schedule_autosave)
        self._detect_opaque_gutters.toggled.connect(self._cancel_stale_detection)
        self._detect_border_seeded.toggled.connect(self._cancel_stale_detection)
        self._material_mapping.currentIndexChanged.connect(self._schedule_autosave)
        self._material_mesh_custom.toggled.connect(self._schedule_autosave)
        self._material_mesh_rows.valueChanged.connect(self._schedule_autosave)
        self._material_mesh_columns.valueChanged.connect(self._schedule_autosave)
        for control in (
            self._material_radial_center_x, self._material_radial_center_y,
            self._material_radial_radius, self._material_radial_aspect,
            self._material_radial_seam_width,
        ):
            control.valueChanged.connect(self._schedule_autosave)
        self._btn_recover.setVisible(self._recovery_path.is_file())

    def register_tooltips(self, mgr) -> None:
        """Register Atlas controls that provide contextual help."""
        self._tooltip_manager = mgr
        from .workspace_layout import register_splitter_tooltips

        register_splitter_tooltips(self._workspace, mgr)
        register_splitter_tooltips(self._editor_splitter, mgr)
        for widget, key in (
            (self._btn_export_atlas, "atlas_save_reconstruction"),
            (self._btn_open_atlas, "atlas_open"),
            (self._btn_detect, "atlas_detect"),
            (self._btn_rectangle, "atlas_select"),
            (self._btn_seed_region, "atlas_seed_region"),
            (self._btn_split_region, "atlas_split_region"),
            (self._btn_undo, "atlas_undo"),
            (self._btn_redo, "atlas_redo"),
            (self._btn_open_project, "atlas_open_project"),
            (self._btn_save_project, "atlas_save_project"),
            (self._btn_resize_atlas, "atlas_resize"),
            (self._btn_create_workspace, "atlas_workspace_create"),
            (self._btn_open_workspace, "atlas_workspace_open"),
            (self._btn_save_workspace_member, "atlas_workspace_member_save"),
            (self._replacement_reference_path, "atlas_reference_alpha"),
            (self._btn_reference_alpha, "atlas_reference_alpha"),
            (self._replacement_reference_placement, "atlas_reference_alpha_placement"),
            (self._replacement_reference_offset_x, "atlas_reference_alpha_offset"),
            (self._replacement_reference_offset_y, "atlas_reference_alpha_offset"),
            (self._replacement_reference_resampling, "atlas_reference_alpha_resampling"),
            (self._btn_recover, "atlas_recover"),
            (self._canvas, "atlas_canvas"),
            (self._canvas.viewport(), "atlas_canvas"),
            (self._selection_mode, "atlas_selection_mode"),
            (self._region_list, "atlas_region_list"),
            (self._region_list.viewport(), "atlas_region_list"),
            (self._region_name, "atlas_region_name"),
            (self._region_group, "atlas_region_group"),
            (self._region_locked, "atlas_region_locked"),
            (self._detail_list, "atlas_detail_layer_actions"),
            (self._detail_before_after, "atlas_detail_display"),
            (self._detail_snap, "atlas_detail_snap"),
            (self._detail_visible, "atlas_detail_visibility"),
            (self._detail_blend, "atlas_detail_settings"),
            (self._contour_sampling_edit, "atlas_contour_sampling"),
            (self._contour_sampling_selection, "atlas_contour_sampling"),
            (self._contour_sampling_pin, "atlas_contour_sampling"),
            (self._contour_sampling_reset, "atlas_contour_sampling"),
            (self._btn_duplicate, "atlas_duplicate"),
            (self._btn_delete, "atlas_delete"),
            (self._btn_extract_selected, "atlas_extract_selected"),
            (self._btn_extract_all, "atlas_extract_all"),
            (self._btn_replace_selected, "atlas_replace_selected"),
            (self._btn_replace_batch, "atlas_replace_batch"),
            (self._btn_visual_replace_batch, "asset_browser_controls"),
            (self._replacement_options_btn, "atlas_replacement_options"),
            (self._replacement_alpha_mode, "atlas_replacement_alpha_mode"),
            (self._contour_editing, "atlas_contour_editing"),
            (self._detect_min, "atlas_detect_min_size"),
            (self._detect_alpha, "atlas_detect_alpha_threshold"),
            (self._detect_tolerance, "atlas_detect_gutter_tolerance"),
            (self._detect_opaque_gutters, "atlas_detect_opaque_gutters"),
            (self._detect_color_tolerance, "atlas_detect_color_tolerance"),
            (self._detect_border_seeded, "atlas_detect_border_seeded"),
            (self._detect_background_tolerance, "atlas_detect_background_tolerance"),
            (self._detect_gradient_tolerance, "atlas_detect_gradient_tolerance"),
            (self._detect_review_candidates, "atlas_detection_review"),
            (self._detection_review_list, "atlas_detection_review"),
            (self._btn_cancel_detection, "atlas_detection_cancel"),
            (self._btn_refine_detection_alpha, "atlas_detection_refine_alpha"),
            (self._btn_merge_detection, "atlas_detection_merge"),
            (self._btn_accept_detection, "atlas_detection_review"),
            (self._btn_replace_detection, "atlas_detection_review"),
            (self._btn_discard_detection, "atlas_detection_review"),
            (self._material_preset_combo, "atlas_material_preset"),
            (self._btn_load_material, "atlas_load_material"),
            (self._btn_segment_material, "atlas_material_segmentation"),
            (self._btn_smart_apply, "atlas_smart_apply"),
            (self._fold_guide_list, "atlas_clothing_fold_guides"),
            *( (control, "atlas_clothing_fold_guides")
               for pair in self._fold_guide_controls for control in pair ),
            (self._fold_guide_strength, "atlas_clothing_fold_guides"),
            (self._btn_add_fold_guide, "atlas_clothing_fold_guides"),
            (self._btn_update_fold_guide, "atlas_clothing_fold_guides"),
            (self._btn_remove_fold_guide, "atlas_clothing_fold_guides"),
            (self._btn_fit_fold_guides, "atlas_clothing_fold_guides"),
            (self._btn_clothing_smart_apply, "atlas_clothing_fold_guides"),
            (self._btn_continuous_material, "atlas_continuous_material"),
            (self._btn_apply_material_preset, "atlas_apply_preset"),
            (self._btn_save_material_preset, "atlas_save_preset"),
            (self._btn_delete_material_preset, "atlas_delete_preset"),
            (self._material_opacity, "atlas_material_opacity"),
            (self._material_scale, "atlas_material_scale"),
            (self._material_rotation, "atlas_material_rotation"),
            (self._material_offset_x, "atlas_material_offset"),
            (self._material_offset_y, "atlas_material_offset"),
            (self._material_repeat, "atlas_material_repeat"),
            (self._material_repeat_x, "atlas_material_repeat_x"),
            (self._material_repeat_y, "atlas_material_repeat_y"),
            (self._material_variation, "atlas_material_variation"),
            (self._material_shading, "atlas_material_shading"),
            (self._material_neutralize_shading, "atlas_material_neutralize_shading"),
            (self._material_mapping, "atlas_material_mapping"),
            (self._material_scope, "atlas_material_scope"),
            (self._material_direction, "atlas_material_direction"),
            (self._material_radial_center_x, "atlas_material_radial_center"),
            (self._material_radial_center_y, "atlas_material_radial_center"),
            (self._material_radial_radius, "atlas_material_radial_radius"),
            (self._material_radial_aspect, "atlas_material_radial_aspect"),
            (self._material_radial_seam_width, "atlas_material_radial_seam"),
            (self._btn_align_material, "atlas_material_auto_align"),
            (self._material_mirror_x, "atlas_material_mirror"),
            (self._material_mirror_y, "atlas_material_mirror"),
            (self._material_bend_x, "atlas_material_bend"),
            (self._material_bend_y, "atlas_material_bend"),
            (self._material_custom_points, "atlas_material_custom_points"),
            (self._material_mesh_custom, "atlas_material_mesh_custom"),
            (self._material_sampling_selection, "atlas_material_mesh_point"),
            (self._material_sampling_pin, "atlas_material_mesh_point"),
            (self._btn_reset_sampling_mesh, "atlas_material_mesh_point"),
            (self._interior_sampling_edit, "atlas_material_interior_handle"),
            (self._interior_sampling_selection, "atlas_material_interior_handle"),
            (self._interior_sampling_pin, "atlas_material_interior_handle"),
            (self._interior_sampling_influence, "atlas_material_interior_handle"),
            (self._btn_delete_interior_sampling, "atlas_material_interior_handle"),
            (self._btn_reset_interior_sampling, "atlas_material_interior_handle"),
            (self._btn_suggest_flow_handles, "atlas_material_interior_handle"),
            (self._btn_auto_curved_flow, "atlas_material_auto_curved_flow"),
            (self._material_live_preview, "atlas_material_preview"),
            (self._btn_apply_material, "atlas_apply_material"),
            (self._btn_workspace_material, "atlas_workspace_material"),
            (self._linked_first_region, "atlas_link_region"),
            (self._linked_second_region, "atlas_link_region"),
            (self._linked_first_edge, "atlas_link_edge"),
            (self._linked_second_edge, "atlas_link_edge"),
            (self._linked_reverse, "atlas_link_reverse"),
            (self._btn_blend_pair, "atlas_blend_pair"),
            (self._btn_linked_edge_dialog, "atlas_linked_edge_dialog"),
            (self._btn_workspace_seams, "atlas_workspace_seams"),
            (self._btn_queue_link, "atlas_queue_link"),
            (self._seam_link_list, "atlas_seam_links"),
            (self._seam_link_list.viewport(), "atlas_seam_links"),
            (self._btn_remove_link, "atlas_remove_link"),
            (self._btn_clear_links, "atlas_clear_links"),
            (self._btn_blend_links, "atlas_blend_links"),
            (self._wrap_horizontal, "atlas_wrap"),
            (self._wrap_vertical, "atlas_wrap"),
            (self._seam_width, "atlas_seam_width"),
            (self._seam_strength, "atlas_seam_strength"),
            (self._btn_correct_wrap, "atlas_correct_wrap"),
            (self._tile_columns, "atlas_tile_count"),
            (self._tile_rows, "atlas_tile_count"),
            (self._tile_mirror_x, "atlas_tile_mirror"),
            (self._tile_mirror_y, "atlas_tile_mirror"),
            (self._tile_radial, "atlas_tile_radial"),
            (self._tile_radial_segments, "atlas_tile_radial_count"),
            (self._btn_tile_preview, "atlas_tile_preview"),
            (self._btn_restore_atlas, "atlas_restore_atlas"),
            (self._upscale, "atlas_upscale"),
            (self._btn_save_reconstruction, "atlas_save_reconstruction"),
            (self._btn_export_lod, "atlas_export_lod"),
            (self._btn_workspace_export_lod, "atlas_workspace_lod"),
            (self._btn_save_template, "atlas_save_template"),
            (self._brush_mode, "atlas_brush_mode"),
            (self._brush_target, "atlas_brush_target"),
            (self._brush_size, "atlas_brush_size"),
            (self._brush_hardness, "atlas_brush_hardness"),
            (self._brush_opacity, "atlas_brush_opacity"),
            (self._brush_feather, "atlas_brush_feather"),
            (self._brush_source_label, "atlas_brush_source"),
            (self._btn_clear_brush_source, "atlas_brush_source"),
            (self._complexion_color_button, "atlas_skin_color"),
            (self._complexion_scope, "atlas_skin_scope"),
            (self._complexion_strength, "atlas_skin_strength"),
            (self._complexion_preserve_shading, "atlas_skin_shading"),
            (self._complexion_preview, "atlas_skin_preview"),
            (self._btn_apply_complexion, "atlas_skin_apply"),
            (self._btn_workspace_skin_match, "atlas_skin_workspace_match"),
            (self._btn_skin_sample_region, "atlas_skin_sample_region"),
            (self._btn_skin_sample_image, "atlas_skin_sample_image"),
            (self._skin_preset_combo, "atlas_skin_preset"),
            (self._btn_skin_save_preset, "atlas_skin_save_preset"),
            (self._btn_skin_apply_preset, "atlas_skin_apply_preset"),
            (self._btn_skin_delete_preset, "atlas_skin_delete_preset"),
            (self._body_layout_kind, "atlas_body_layout"),
            (self._body_layout_name, "atlas_body_layout"),
            (self._btn_apply_body_starter, "atlas_body_layout"),
            (self._btn_suggest_body_layout, "atlas_body_layout"),
            (self._body_landmark_list, "atlas_body_landmark"),
            (self._body_landmark_name, "atlas_body_landmark"),
            (self._body_landmark_x, "atlas_body_landmark"),
            (self._body_landmark_y, "atlas_body_landmark"),
            (self._btn_add_body_landmark, "atlas_body_landmark"),
            (self._btn_remove_body_landmark, "atlas_body_landmark"),
            (self._btn_save_body_layout, "atlas_body_template"),
            (self._btn_load_body_layout, "atlas_body_template"),
            (self._btn_place_detail_at_landmark, "atlas_body_place"),
            (self._detail_mirror_custom_axis, "atlas_detail_mirror_axis"),
            (self._detail_mirror_axis, "atlas_detail_mirror_axis"),
            (self._asset_type, "atlas_asset_library"),
            (self._asset_category, "atlas_asset_library"),
            (self._asset_search, "atlas_asset_library"),
            (self._asset_type_filter, "atlas_asset_library"),
            (self._asset_category_filter, "atlas_asset_library"),
            (self._asset_favorites_only, "atlas_asset_library"),
            (self._asset_list, "atlas_asset_library"),
            (self._asset_preview, "atlas_asset_library"),
            (self._asset_status, "atlas_asset_library"),
            (self._btn_asset_import, "atlas_asset_library"),
            (self._btn_asset_save_current, "atlas_asset_library"),
            (self._btn_asset_apply, "atlas_asset_library"),
            (self._btn_asset_browse, "atlas_asset_library"),
            (self._btn_asset_favorite, "atlas_asset_library"),
            (self._btn_asset_export, "atlas_asset_library"),
            (self._btn_asset_delete, "atlas_asset_library"),
        ):
            mgr.register(widget, key)
        for control in self._brush_adaptation.values():
            mgr.register(control, "atlas_brush_adaptation")
        for widget, key in self._shading_tooltips:
            mgr.register(widget, key)
        for button in self._detail_action_buttons:
            mgr.register(button, "atlas_detail_layer_actions")
        mgr.register(
            self._btn_reconstruct_from_reference, "atlas_surface_reconstruction",
        )
        for button in self._surface_workflow_buttons:
            mgr.register(button, "atlas_surface_reconstruction")
        for button in self._detail_mask_buttons:
            mgr.register(button, "atlas_detail_mask_actions")
        for button in self._detail_color_match_buttons:
            mgr.register(button, "atlas_detail_color_match")
        for button in self._detail_conformation_buttons:
            mgr.register(button, "atlas_detail_conformation")
        for key, control in self._detail_controls.items():
            mgr.register(
                control,
                "atlas_detail_tone" if key in ("brightness", "warmth")
                else "atlas_detail_settings",
            )
        for widget in self._region_spins.values():
            mgr.register(widget, "atlas_region_geometry")
        for point in self._material_points:
            for widget in point:
                mgr.register(widget, "atlas_material_perspective_point")
        for point in self._material_mesh_points:
            for widget in point:
                mgr.register(widget, "atlas_material_mesh_point")
        for point in self._material_sampling_points:
            for widget in point:
                mgr.register(widget, "atlas_material_mesh_point")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 4)
        root.setSpacing(3)

        title = QLabel("Atlas Builder")
        title.setObjectName("header")
        title.setWordWrap(True)
        title.setMinimumWidth(0)
        title.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        heading = QHBoxLayout()
        heading.addWidget(title)
        self._btn_project_browser = QPushButton("Files")
        self._btn_project_browser.setAccessibleName(
            "Show or hide the Atlas project browser"
        )
        self._btn_project_browser.setCheckable(True)
        self._btn_project_browser.setChecked(True)
        self._btn_project_browser.setMinimumHeight(24)
        self._btn_project_browser.setMinimumWidth(0)
        self._btn_project_browser.setStyleSheet("padding: 2px 8px;")
        self._btn_project_browser.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        self._btn_project_browser.toggled.connect(self._toggle_project_browser)
        heading.addStretch(1)
        heading.addWidget(self._btn_project_browser)
        root.addLayout(heading)

        primary_toolbar = QHBoxLayout()
        primary_toolbar.setContentsMargins(0, 0, 0, 0)
        primary_toolbar.setSpacing(4)
        primary_actions = (
            ("open_atlas", "Open", self._open_atlas, "Open an atlas texture"),
            ("save_project", "Save", self._save_project_dialog, "Save the current Atlas project"),
            ("undo", "Undo", self.undo, "Undo the last Atlas edit"),
            ("redo", "Redo", self.redo, "Redo the last undone Atlas edit"),
        )
        for key, text, slot, accessible_name in primary_actions:
            button = QPushButton(text)
            button.setAccessibleName(accessible_name)
            button.setToolTip(accessible_name)
            button.setMinimumHeight(32)
            button.setMinimumWidth(0)
            button.setStyleSheet("padding: 2px 8px;")
            button.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            button.clicked.connect(slot)
            primary_toolbar.addWidget(button, 1)
            setattr(self, "_btn_" + key, button)

        self._project_save_progress = QProgressBar()
        self._project_save_progress.setAccessibleName("Atlas project save progress")
        self._project_save_progress.setMaximumWidth(120)
        self._project_save_progress.hide()
        primary_toolbar.addWidget(self._project_save_progress)
        self._btn_cancel_project_save = QPushButton("Cancel Save")
        self._btn_cancel_project_save.clicked.connect(self._cancel_project_save_request)
        self._btn_cancel_project_save.hide()
        primary_toolbar.addWidget(self._btn_cancel_project_save)

        self._import_menu_button = QPushButton("Import")
        self._import_menu_button.setAccessibleName("Import Atlas editing assets")
        self._import_menu_button.setToolTip(
            "Import a material, detail, reference, mask, or depth map. "
            "Open Atlas loads the original texture separately."
        )
        self._import_menu_button.setMinimumHeight(32)
        self._import_menu_button.setMinimumWidth(0)
        self._import_menu_button.setStyleSheet("padding: 2px 8px;")
        self._import_menu_button.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        menu = QMenu(self._import_menu_button)
        for label, slot_name in (
            ("Material / replacement texture…", "_load_material"),
            ("Detail layer…", "_import_detail"),
            ("Reference alpha image…", "_choose_reference_alpha"),
            ("Detail layer mask…", "_import_detail_mask"),
            ("Shading depth map…", "_shading_load_depth_map"),
            ("Offline asset library…", "_import_library_asset"),
        ):
            action = menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, name=slot_name: self._start_import(name)
            )
        self._import_menu_button.setMenu(menu)
        primary_toolbar.insertWidget(1, self._import_menu_button, 1)

        self._btn_export_atlas = QPushButton("Export")
        self._btn_export_atlas.setAccessibleName("Export reconstructed Atlas as PNG")
        self._btn_export_atlas.setToolTip(
            "Save an exported PNG reconstruction at the original UV positions."
        )
        self._btn_export_atlas.setMinimumHeight(32)
        self._btn_export_atlas.setMinimumWidth(0)
        self._btn_export_atlas.setStyleSheet("padding: 2px 8px;")
        self._btn_export_atlas.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._btn_export_atlas.clicked.connect(self._save_reconstruction)
        primary_toolbar.addWidget(self._btn_export_atlas, 1)
        self._btn_cancel_export = QPushButton("Cancel export")
        self._btn_cancel_export.setAccessibleName("Cancel reconstructed Atlas export")
        self._btn_cancel_export.clicked.connect(self._cancel_reconstruction_export)
        self._btn_cancel_export.hide()
        primary_toolbar.addWidget(self._btn_cancel_export)
        root.addLayout(primary_toolbar)

        quick_actions = (
            ("detect", "Detect", self._detect, "Detect atlas regions"),
            ("rectangle", "Select", self._start_rectangle_selection, "Start rectangle region selection"),
            ("open_project", "Project", self._open_project, "Open an Atlas project"),
            ("resize_atlas", "Resize", self._resize_atlas_dialog, "Resize the current atlas"),
            ("create_workspace", "New WS", self._create_atlas_workspace_dialog, "Create a multi-atlas workspace"),
            ("open_workspace", "Open WS", self._open_atlas_workspace_dialog, "Open a multi-atlas workspace"),
            ("save_workspace_member", "Save Member", self._save_workspace_member, "Save the current workspace member"),
            ("recover", "Recovery", self._recover, "Open Atlas recovery"),
        )
        actions_group = QGroupBox("Selection and project actions")
        actions_group.setStyleSheet("padding: 0px;")
        actions_group.setMinimumWidth(0)
        actions_group.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        actions_grid = QGridLayout(actions_group)
        actions_grid.setContentsMargins(5, 3, 5, 3)
        actions_grid.setHorizontalSpacing(4)
        actions_grid.setVerticalSpacing(3)
        for index, (key, text, slot, accessible_name) in enumerate(quick_actions):
            button = QPushButton(text)
            button.setAccessibleName(accessible_name)
            button.setToolTip(accessible_name)
            button.setMinimumHeight(28)
            button.setMinimumWidth(0)
            button.setStyleSheet("padding: 2px 8px;")
            button.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            button.clicked.connect(slot)
            actions_grid.addWidget(button, index // 4, index % 4)
            setattr(self, "_btn_" + key, button)
        root.addWidget(actions_group)
        self._btn_recover.setVisible(False)
        self._btn_save_workspace_member.setEnabled(False)

        self._editor_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._editor_splitter.setObjectName("atlasProjectEditorSplitter")
        self._editor_splitter.setChildrenCollapsible(True)
        project_panel = QWidget()
        project_panel.setAccessibleName("Atlas project browser panel")
        project_panel.setMinimumWidth(0)
        project_panel.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        project_layout = QVBoxLayout(project_panel)
        project_layout.setContentsMargins(4, 4, 4, 4)
        project_layout.setSpacing(4)
        project_heading = QLabel("Project browser")
        project_heading.setObjectName("atlasProjectBrowserHeading")
        project_layout.addWidget(project_heading)
        self._project_browser_summary = QLabel("Open an atlas to browse its contents.")
        self._project_browser_summary.setWordWrap(True)
        self._project_browser_summary.setAccessibleName("Atlas project summary")
        project_layout.addWidget(self._project_browser_summary)
        self._project_browser_filter = QLineEdit()
        self._project_browser_filter.setPlaceholderText("Filter project items")
        self._project_browser_filter.setAccessibleName("Filter Atlas project items")
        self._project_browser_expansion_before_filter = None
        self._project_browser_filter.textChanged.connect(self._filter_project_browser)
        project_layout.addWidget(self._project_browser_filter)
        self._project_browser = QTreeWidget()
        self._project_browser.setObjectName("atlasProjectBrowser")
        self._project_browser.setAccessibleName(
            "Atlas, regions, layers, materials, references, and imported assets"
        )
        self._project_browser.setToolTip(
            "Navigate the current atlas, workspace members, editable regions, "
            "detail and shading layers, loaded material, references, and offline assets."
        )
        self._project_browser.setHeaderHidden(True)
        self._project_browser.setMinimumWidth(0)
        self._project_browser.setUniformRowHeights(True)
        self._project_browser.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self._project_browser.customContextMenuRequested.connect(
            self._show_project_browser_menu
        )
        self._project_browser.itemClicked.connect(
            self._project_browser_item_clicked
        )
        project_layout.addWidget(self._project_browser, 1)
        self._editor_splitter.addWidget(project_panel)

        self._workspace = QSplitter(Qt.Orientation.Horizontal)
        self._workspace.setObjectName("atlasCanvasInspectorSplitter")
        self._workspace.setChildrenCollapsible(False)
        self._canvas = AtlasCanvas()
        self._canvas.image_dropped.connect(self._handle_dropped_image)
        self._canvas.asset_dropped.connect(self._handle_library_asset_drop)
        self._canvas.brush_stroke_finished.connect(self._apply_brush_stroke)
        self._canvas.brush_source_selected.connect(self._set_brush_source)
        self._canvas.selection_finished.connect(self._add_region_from_selection)
        self._canvas.polygon_finished.connect(self._add_region_from_polygon)
        self._canvas.material_point_moved.connect(self._move_material_point)
        self._canvas.material_point_added.connect(self._add_interior_material_handle)
        self._canvas.material_point_drag_finished.connect(
            self._finish_interior_material_drag
        )
        self._canvas.detail_transform_preview.connect(self._preview_detail_transform)
        self._canvas.detail_transform_finished.connect(self._finish_detail_transform)
        self._canvas.region_vertex_moved.connect(self._move_region_vertex)
        self._canvas.region_contour_vertex_moved.connect(
            self._move_region_contour_vertex
        )
        self._canvas.region_vertex_drag_finished.connect(self._finish_region_vertex_drag)
        self._workspace.addWidget(self._canvas)
        inspector_container = QWidget()
        inspector_container.setAccessibleName("Atlas properties inspector")
        inspector_container.setMinimumWidth(220)
        inspector_layout = QVBoxLayout(inspector_container)
        inspector_layout.setContentsMargins(0, 0, 0, 0)
        inspector_layout.setSpacing(4)
        self._inspector_context = QComboBox()
        self._inspector_context.setAccessibleName("Atlas workspace context")
        self._inspector_context.setAccessibleDescription(
            "Choose the inspector workspace. All editing pages are available here; "
            "the atlas canvas remains visible."
        )
        self._inspector_context.setToolTip(
            "Choose an editing workspace. The canvas stays visible while the "
            "inspector changes context."
        )
        inspector_layout.addWidget(QLabel("Editing workspace"))
        inspector_layout.addWidget(self._inspector_context)
        self._inspector = QTabWidget()
        self._inspector.addTab(self._build_region_panel(), "Regions")
        self._material_tab_index = self._inspector.addTab(
            self._build_material_panel(), "Materials & Wrapping"
        )
        self._seam_tab_index = self._inspector.addTab(
            self._build_seam_panel(), "Seams"
        )
        self._tiling_tab_index = self._inspector.addTab(self._build_tiling_panel(), "Tiling")
        self._workspace_tab_index = self._inspector.addTab(
            self._build_reconstruction_panel(), "Workspace / Export"
        )
        self._character_skin_tab_index = self._inspector.addTab(
            self._build_character_skin_panel(), "Character & Skin"
        )
        self._brush_tab_index = self._inspector.addTab(
            self._build_brush_panel(), "Brushes"
        )
        self._details_tab_index = self._inspector.addTab(
            self._build_details_panel(), "Details & Retouching"
        )
        self._shading_tab_index = self._inspector.addTab(
            self._build_shading_panel(), "Shading & Depth"
        )
        self._asset_library_tab_index = self._inspector.addTab(
            self._build_asset_library_panel(), "Asset Library"
        )
        self._clothing_tab_index = self._inspector.addTab(
            self._build_clothing_panel(), "Clothing & Fabric"
        )
        context_names = (
            ("Regions", "Regions & Selection"),
            ("Materials", "Texture & Material Mapping"),
            ("Seams", "Seams"),
            ("Tiling", "Tiling"),
            ("Workspace", "Workspace & Export"),
            ("Character", "Character & Skin"),
            ("Brushes", "Brushes"),
            ("Details", "Details & Retouching"),
            ("Shading", "Shading & Depth"),
            ("Assets", "Asset Library"),
            ("Clothing", "Clothing & Fabric"),
        )
        for index, (label, full_name) in enumerate(context_names):
            self._inspector_context.addItem(label, index)
            self._inspector_context.setItemData(
                index, full_name, Qt.ItemDataRole.ToolTipRole,
            )

        def describe_inspector_context(index):
            if 0 <= index < len(context_names):
                full_name = context_names[index][1]
                self._inspector_context.setAccessibleDescription(
                    f"Current workspace: {full_name}. Choose another workspace; "
                    "the atlas canvas remains visible."
                )
                self._inspector_context.setToolTip(
                    f"{full_name}. The atlas canvas remains visible while the "
                    "inspector changes context."
                )

        self._inspector_context.currentIndexChanged.connect(
            describe_inspector_context
        )
        describe_inspector_context(self._inspector_context.currentIndex())
        self._inspector.tabBar().hide()
        self._inspector_guidance = QLabel()
        self._inspector_guidance.setObjectName("atlasInspectorGuidance")
        self._inspector_guidance.setAccessibleName("Atlas workspace guidance")
        self._inspector_guidance.setWordWrap(True)
        self._inspector_guidance.setMinimumWidth(0)
        inspector_layout.addWidget(self._inspector_guidance)
        self._install_editor_actions()
        self._inspector_context.currentIndexChanged.connect(
            self._inspector.setCurrentIndex
        )
        self._inspector.currentChanged.connect(
            self._inspector_context.setCurrentIndex
        )
        self._inspector.currentChanged.connect(
            self._refresh_contextual_properties
        )
        self._inspector.currentChanged.connect(self._update_inspector_guidance)
        self._inspector.currentChanged.connect(self._material_tab_changed)
        inspector_layout.addWidget(self._inspector, 1)
        self._workspace.addWidget(inspector_container)
        self._workspace.setStretchFactor(0, 1)
        self._workspace.setStretchFactor(1, 0)
        self._workspace.setSizes([700, 300])
        self._workspace.setAccessibleName("Atlas canvas and contextual inspector")
        self._editor_splitter.addWidget(self._workspace)
        self._editor_splitter.setStretchFactor(0, 0)
        self._editor_splitter.setStretchFactor(1, 1)
        self._editor_splitter.setSizes([220, 1000])
        root.addWidget(self._editor_splitter, 1)
        from .workspace_layout import SplitterLayoutMemory

        self._workspace_layout_memory = SplitterLayoutMemory(
            self._workspace, self._settings, "texture_atlas",
        )
        self._browser_layout_memory = SplitterLayoutMemory(
            self._editor_splitter, self._settings, "texture_atlas_browser",
        )
        self._initial_workspace_sized = False
        self._initial_workspace_timer = QTimer(self)
        self._initial_workspace_timer.setSingleShot(True)
        self._initial_workspace_timer.timeout.connect(self._set_initial_workspace_size)
        self._initial_editor_sized = False
        self._initial_editor_timer = QTimer(self)
        self._initial_editor_timer.setSingleShot(True)
        self._initial_editor_timer.timeout.connect(self._set_initial_editor_size)

        self._status = QLabel("Open a texture atlas to begin. Existing UV positions are never repacked.")
        self._status.setWordWrap(True)
        self._status.setAccessibleName("Texture Atlas Builder status")
        root.addWidget(self._status)
        self._update_region_controls()
        self._update_region_filter()
        self._refresh_project_browser()
        self._update_primary_action_state()

    def _set_initial_workspace_size(self) -> None:
        if self._initial_workspace_sized or not self.isVisible():
            return
        self._initial_workspace_sized = True
        if self._workspace_layout_memory.has_saved_layout():
            return
        width = self._workspace.width()
        inspector = min(420, max(270, round(width * 0.37)))
        self._workspace.setSizes([max(1, width - inspector), inspector])

    def _set_initial_editor_size(self) -> None:
        if self._initial_editor_sized or not self.isVisible():
            return
        self._initial_editor_sized = True
        width = self._editor_splitter.width()
        if width < 900:
            self._editor_splitter.setSizes([0, max(1, width)])
            self._sync_project_browser_button(False)
            return
        if self._browser_layout_memory.has_saved_layout():
            self._sync_project_browser_button(
                bool(self._editor_splitter.sizes()[0])
            )
            return
        browser = min(280, max(210, round(width * 0.21)))
        self._editor_splitter.setSizes([browser, max(1, width - browser)])
        self._sync_project_browser_button(True)

    def _toggle_project_browser(self, visible: bool) -> None:
        width = self._editor_splitter.width()
        if visible:
            browser = min(280, max(170, round(width * 0.22)))
            self._editor_splitter.setSizes([browser, max(1, width - browser)])
            self._project_browser.setFocus()
        else:
            self._editor_splitter.setSizes([0, max(1, width)])
        self._sync_project_browser_button(visible)
        if hasattr(self, "_browser_layout_memory"):
            self._browser_layout_memory._save()

    def _sync_project_browser_button(self, visible: bool) -> None:
        self._btn_project_browser.blockSignals(True)
        self._btn_project_browser.setChecked(visible)
        self._btn_project_browser.blockSignals(False)
        self._btn_project_browser.setText("Files")
        self._btn_project_browser.setToolTip(
            "Hide the project browser" if visible else "Show the project browser"
        )

    def _update_primary_action_state(self) -> None:
        if not hasattr(self, "_btn_save_project"):
            return
        has_atlas = self._working_image is not None
        self._btn_save_project.setEnabled(has_atlas)
        self._btn_export_atlas.setEnabled(has_atlas and self._export_worker is None)
        undo_available = self._history_index > 0 or (
            self._active_workspace_transaction(self._workspace_history_index - 1)
            is not None
        )
        redo_available = self._history_index + 1 < len(self._history) or (
            self._active_workspace_transaction(self._workspace_history_index)
            is not None
        )
        self._btn_undo.setEnabled(undo_available)
        self._btn_redo.setEnabled(redo_available)
        if getattr(self, "_large_document_mode", False):
            self._update_large_document_controls()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if hasattr(self, "_workspace_layout_memory"):
            self._workspace_layout_memory.resume_pending_restore()
            self._browser_layout_memory.resume_pending_restore()
        if hasattr(self, "_initial_workspace_timer") and not self._initial_workspace_sized:
            self._initial_workspace_timer.start(0)
        if hasattr(self, "_initial_editor_timer") and not self._initial_editor_sized:
            self._initial_editor_timer.start(0)

    def _refresh_project_browser(self) -> None:
        """Refresh the project browser from the existing Atlas editor state."""
        browser = getattr(self, "_project_browser", None)
        if browser is None or not hasattr(self, "_asset_library_tab_index"):
            return
        expanded = [
            browser.topLevelItem(index).isExpanded()
            for index in range(browser.topLevelItemCount())
        ]
        browser.blockSignals(True)
        browser.clear()

        def section(title: str, context: int | None = None):
            node = QTreeWidgetItem([title])
            node.setData(
                0, Qt.ItemDataRole.UserRole,
                ("context", context) if context is not None else None,
            )
            browser.addTopLevelItem(node)
            index = browser.topLevelItemCount() - 1
            node.setExpanded(expanded[index] if index < len(expanded) else True)
            return node

        atlases = section("Atlases", 4)
        if self._working_image is None:
            QTreeWidgetItem(atlases, ["Open an atlas to begin"])
        else:
            atlas_name = Path(self._source_path).name if self._source_path else "Untitled atlas"
            QTreeWidgetItem(atlases, [atlas_name]).setData(
                0, Qt.ItemDataRole.UserRole, ("context", 4)
            )
            workspace_path = getattr(self, "_atlas_workspace_path", "")
            if workspace_path:
                try:
                    workspace = read_workspace(workspace_path)
                    for entry in workspace["atlases"]:
                        member = QTreeWidgetItem(
                            atlases, [f"Workspace · {entry['project']}"]
                        )
                        member.setToolTip(0, entry["project"])
                        member.setData(
                            0, Qt.ItemDataRole.UserRole,
                            ("workspace_member", workspace_path, entry["id"]),
                        )
                except (OSError, ValueError, TypeError) as error:
                    workspace_error = QTreeWidgetItem(
                        atlases, ["Workspace unavailable · review status"]
                    )
                    workspace_error.setToolTip(0, str(error))
                    workspace_error.setData(
                        0, Qt.ItemDataRole.UserRole, ("workspace_error",)
                    )
                    self._set_status(
                        f"Linked-atlas workspace could not be read: {error}"
                    )

        regions = section(f"Regions ({len(self._regions)})", 0)
        if self._regions:
            for index, region in enumerate(self._regions):
                label = region.get("name") or f"Region {index + 1}"
                if region.get("group"):
                    label = f"{region['group']} / {label}"
                if region.get("locked", False):
                    label = "🔒 " + label
                item = QTreeWidgetItem(regions, [label])
                item.setData(
                    0, Qt.ItemDataRole.UserRole, ("region", index)
                )
                item.setToolTip(
                    0, f"{label}\n{region.get('width', 0)} × {region.get('height', 0)} "
                    f"at ({region.get('x', 0)}, {region.get('y', 0)})"
                )
        else:
            QTreeWidgetItem(regions, ["Select or detect regions on the canvas"]).setData(
                0, Qt.ItemDataRole.UserRole, ("context", 0)
            )

        layers = section(f"Detail layers ({len(self._detail_layers)})", self._details_tab_index)
        if self._detail_layers:
            for index, layer in enumerate(self._detail_layers):
                label = ("● " if layer.get("visible", True) else "○ ") + layer.get(
                    "name", f"Detail {index + 1}"
                )
                item = QTreeWidgetItem(layers, [label])
                item.setData(0, Qt.ItemDataRole.UserRole, ("detail", index))
        else:
            QTreeWidgetItem(layers, ["Import a detail layer to begin"]).setData(
                0, Qt.ItemDataRole.UserRole,
                ("context", self._details_tab_index),
            )

        shading = section(
            f"Shading layers ({len(self._shading_layers)})",
            self._shading_tab_index,
        )
        if self._shading_layers:
            for index, layer in enumerate(self._shading_layers):
                label = ("● " if layer.get("visible", True) else "○ ") + layer.get(
                    "name", layer.get("kind", f"Shading {index + 1}").title()
                )
                item = QTreeWidgetItem(shading, [label])
                item.setData(0, Qt.ItemDataRole.UserRole, ("shading", index))
        else:
            QTreeWidgetItem(shading, ["Add a shading layer in Shading & Depth"]).setData(
                0, Qt.ItemDataRole.UserRole,
                ("context", self._shading_tab_index),
            )

        materials = section("Materials", 1)
        if self._material is None:
            QTreeWidgetItem(materials, ["Import a replacement texture"]).setData(
                0, Qt.ItemDataRole.UserRole, ("import_material",)
            )
        else:
            material_item = QTreeWidgetItem(
                materials,
                [f"Loaded material · {self._material_name.text()}"],
            )
            material_item.setData(
                0, Qt.ItemDataRole.UserRole, ("material",)
            )

        references = section("References", 0)
        reference_path = (
            self._replacement_reference_path.text().strip()
            if hasattr(self, "_replacement_reference_path") else ""
        )
        reference_item = QTreeWidgetItem(
            references,
            [Path(reference_path).name if reference_path else "No reference alpha loaded"],
        )
        reference_item.setData(0, Qt.ItemDataRole.UserRole, ("reference",))

        asset_records = getattr(self, "_asset_library", {}).get("assets", [])
        assets = section(f"Imported assets ({len(asset_records)})", self._asset_library_tab_index)
        if asset_records:
            for asset in asset_records:
                item = QTreeWidgetItem(assets, [asset.get("name", "Untitled asset")])
                item.setData(0, Qt.ItemDataRole.UserRole, ("asset", asset.get("id")))
                item.setToolTip(
                    0, f"{asset.get('name', 'Untitled asset')}\n"
                    f"{asset.get('type', 'Atlas asset').replace('_', ' ').title()}"
                )
        else:
            QTreeWidgetItem(assets, ["Import or browse offline assets"]).setData(
                0, Qt.ItemDataRole.UserRole,
                ("context", self._asset_library_tab_index),
            )

        browser.blockSignals(False)
        self._filter_project_browser()
        if hasattr(self, "_project_browser_summary"):
            if self._working_image is None:
                summary = "No atlas loaded"
            else:
                summary = (
                    f"{Path(self._source_path).name if self._source_path else 'Atlas'} · "
                    f"{len(self._regions)} regions · {len(self._detail_layers)} detail layers"
                )
            self._project_browser_summary.setText(summary)

    def _filter_project_browser(self, *_args) -> None:
        browser = getattr(self, "_project_browser", None)
        if browser is None:
            return
        query = self._project_browser_filter.text().strip().casefold()
        if query and self._project_browser_expansion_before_filter is None:
            self._project_browser_expansion_before_filter = [
                browser.topLevelItem(index).isExpanded()
                for index in range(browser.topLevelItemCount())
            ]
        previous_expansion = self._project_browser_expansion_before_filter
        for index in range(browser.topLevelItemCount()):
            section = browser.topLevelItem(index)
            section_matches = bool(query and query in section.text(0).casefold())
            visible_children = 0
            for child_index in range(section.childCount()):
                child = section.child(child_index)
                matches = not query or section_matches or query in child.text(0).casefold()
                child.setHidden(not matches)
                visible_children += int(matches)
            section.setHidden(bool(query) and not section_matches and not visible_children)
            if query and visible_children:
                section.setExpanded(True)
            elif not query and previous_expansion is not None and index < len(previous_expansion):
                section.setExpanded(previous_expansion[index])
        if not query:
            self._project_browser_expansion_before_filter = None

    def _project_browser_menu(self, item):
        navigation = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(navigation, tuple) or not navigation:
            return None
        kind = navigation[0]
        if kind not in (
                "region", "detail", "shading", "asset", "material", "reference",
                "import_material", "workspace_member"):
            return None
        if kind in ("region", "detail", "shading"):
            index = navigation[1]
            records = {
                "region": self._regions,
                "detail": self._detail_layers,
                "shading": self._shading_layers,
            }[kind]
            if not 0 <= index < len(records):
                return None
            self._project_browser_item_clicked(item)
        elif kind == "asset":
            self._inspector.setCurrentIndex(self._asset_library_tab_index)
            self._select_library_asset(navigation[1])
        elif kind == "material":
            self._inspector.setCurrentIndex(1)
        menu = QMenu(self._project_browser)

        def action(label, callback, enabled=True):
            entry = menu.addAction(label)
            entry.setEnabled(enabled)
            entry.triggered.connect(callback)

        if kind == "region":
            locked = bool(records[index].get("locked", False))
            action("Unlock region" if locked else "Lock region",
                   lambda: self._region_locked.setChecked(not locked))
            action("Duplicate region", self._duplicate_region)
            action("Remove region", self._delete_region, not locked)
        elif kind == "detail":
            visible = bool(records[index].get("visible", True))
            action("Hide layer" if visible else "Show layer",
                   lambda: self._detail_visible.setChecked(not visible))
            action("Mirror copy", self._mirror_detail)
            action("Move down", lambda: self._move_detail(-1), index > 0)
            action("Move up", lambda: self._move_detail(1), index + 1 < len(records))
            action("Remove layer", self._remove_detail)
        elif kind == "shading":
            visible = bool(records[index].get("visible", True))
            action("Hide layer" if visible else "Show layer",
                   lambda: self._shading_visible.setChecked(not visible))
            action("Move down", lambda: self._shading_move(-1), index > 0)
            action("Move up", lambda: self._shading_move(1), index + 1 < len(records))
            action("Remove layer", self._shading_remove_layer)
        elif kind == "asset":
            asset = self._selected_library_asset()
            if asset is None:
                return None
            action("Rename asset…", self._rename_library_asset)
            action("Change category…", self._categorize_library_asset)
            action("Duplicate asset", self._duplicate_library_asset)
            action(
                "Unfavorite asset" if asset["favorite"] else "Favorite asset",
                self._toggle_library_asset_favorite,
            )
            action("Export asset…", self._export_library_asset)
            action("Remove asset", self._delete_library_asset)
        elif kind == "material":
            action("Preview material", self._preview_material_from_toolbar,
                   self._material_targets_available())
            action("Apply material", self._apply_material,
                   self._material_targets_available())
            action("Import or replace material…",
                   lambda: self._start_import("_load_material"))
        elif kind == "reference":
            action(
                "Load or replace reference alpha…",
                lambda: self._start_import("_choose_reference_alpha"),
            )
            action(
                "Clear reference alpha",
                lambda: self._replacement_reference_path.clear(),
                bool(self._replacement_reference_path.text().strip()),
            )
        elif kind == "import_material":
            action("Import or replace material…", lambda: self._start_import("_load_material"))
        elif kind == "workspace_member":
            action(
                "Open linked atlas",
                lambda: self._open_workspace_member(
                    navigation[1], navigation[2]
                ),
            )
            action(
                "Manage linked atlases…",
                lambda: self._inspector.setCurrentIndex(4),
            )
        return menu

    def _show_project_browser_menu(self, position) -> None:
        item = self._project_browser.itemAt(position)
        if item is not None:
            menu = self._project_browser_menu(item)
            if menu is not None:
                menu.exec(self._project_browser.viewport().mapToGlobal(position))
                menu.deleteLater()

    def _project_browser_item_clicked(self, item, _column=0) -> None:
        navigation = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(navigation, tuple) or not navigation:
            return
        kind = navigation[0]
        if kind == "context":
            context = navigation[1]
            if context is not None:
                self._inspector.setCurrentIndex(context)
            return
        if kind == "import_material":
            self._start_import("_load_material")
            return
        if kind == "reference":
            self._inspector.setCurrentIndex(0)
            self._replacement_options_btn.setChecked(True)
            self._replacement_alpha_mode.setCurrentIndex(
                self._replacement_alpha_mode.findData("reference")
            )
            if not self._replacement_reference_path.text().strip():
                self._start_import("_choose_reference_alpha")
            return
        if kind == "region":
            index = navigation[1]
            if 0 <= index < len(self._regions):
                self._inspector.setCurrentIndex(0)
                self._region_list.setCurrentRow(index)
                self._select_region(index)
            return
        if kind == "detail":
            self._inspector.setCurrentIndex(self._details_tab_index)
            self._detail_list.setCurrentRow(navigation[1])
            return
        if kind == "shading":
            self._inspector.setCurrentIndex(self._shading_tab_index)
            self._shading_list.setCurrentRow(navigation[1])
            return
        if kind == "asset":
            self._inspector.setCurrentIndex(self._asset_library_tab_index)
            if not self._select_library_asset(navigation[1]):
                self._set_status("That asset is hidden by the current library filters.")
            return
        if kind == "material":
            self._inspector.setCurrentIndex(1)
            return
        if kind == "workspace_member":
            self._open_workspace_member(navigation[1], navigation[2])

    def _update_inspector_guidance(self, index: int | None = None) -> None:
        """Explain the active workspace and its current editing prerequisites."""
        if not hasattr(self, "_inspector_guidance"):
            return
        index = self._inspector.currentIndex() if index is None else index
        guidance = {
            0: (
                "Select, detect, or refine UV regions. Contour edits change geometry, "
                "not atlas pixels."
            ),
            1: (
                "Material preview is temporary; Apply commits an undoable edit."
            ),
            2: (
                "Link matching edges, review the correction, then apply. Locks protect "
                "their pixels."
            ),
            3: (
                "Preview repeated or radial tiles without changing the source; restore "
                "the atlas view to continue editing."
            ),
            4: (
                "Manage workspace, recovery, reconstruction, and LOD copies. Existing "
                "export files are never overwritten."
            ),
            self._character_skin_tab_index: (
                "Preview complexion or reference matching before applying. Templates are "
                "suggestions, not image detection."
            ),
            self._brush_tab_index: (
                "Choose the base atlas or a detail layer. Select a source for clone or "
                "adaptive-stamp strokes."
            ),
            self._details_tab_index: (
                "Place and transform detail layers on the canvas. Masks and layer history "
                "are independent of the base atlas."
            ),
            self._shading_tab_index: (
                "Build editable highlight and shadow layers. Capture a region to constrain "
                "shading; bake through reconstruction/export."
            ),
            self._asset_library_tab_index: (
                "Browse or import local assets, then choose an editing workflow to apply "
                "the selected asset."
            ),
            self._clothing_tab_index: (
                "Review the fitted material preview before applying. Add fold guides to "
                "an unlocked garment region when useful."
            ),
        }.get(index, "Choose a workspace to edit the current atlas.")
        if index != 1 and self._working_image is None:
            guidance = "Open an atlas to begin. " + guidance
        elif index in (self._character_skin_tab_index, self._clothing_tab_index):
            if not 0 <= self._selected < len(self._regions):
                guidance = "Select or create a region first. " + guidance
            elif self._regions[self._selected].get("locked", False):
                guidance = (
                    "The selected region is locked; unlock it or choose an editable "
                    "region. " + guidance
                )
        region_context = ""
        if 0 <= self._selected < len(self._regions):
            region = self._regions[self._selected]
            name = region.get("name") or f"Region {self._selected + 1}"
            state = "locked" if region.get("locked", False) else "editable"
            region_context = f"{name} · {state}. "
        if index == 1:
            if self._working_image is None:
                region_context = "Open an atlas. "
            elif not 0 <= self._selected < len(self._regions):
                region_context = "Select or create a region. "
            elif self._regions[self._selected].get("locked", False):
                region_context = "Unlock or select an editable region. "
            if self._material is None:
                region_context += "Load or choose a material. "
        self._inspector_guidance.setText(region_context + guidance)

    def _start_import(self, name: str) -> None:
        if name == "_load_material":
            self._inspector.setCurrentIndex(1)
        elif name == "_import_detail":
            self._inspector.setCurrentIndex(self._details_tab_index)
            if self._working_image is None:
                self._set_status("Open an atlas before importing a detail layer.")
                return
        elif name == "_import_detail_mask":
            self._inspector.setCurrentIndex(self._details_tab_index)
            if not 0 <= self._detail_list.currentRow() < len(self._detail_layers):
                self._set_status("Import and select a detail layer before importing its mask.")
                return
        elif name == "_shading_load_depth_map":
            self._inspector.setCurrentIndex(self._shading_tab_index)
            if self._working_image is None or not (
                0 <= self._shading_list.currentRow() < len(self._shading_layers)
            ):
                self._set_status("Open an atlas and add or select a shading layer before importing a depth map.")
                return
        elif name == "_choose_reference_alpha":
            self._inspector.setCurrentIndex(0)
        elif name == "_import_library_asset":
            self._inspector.setCurrentIndex(self._asset_library_tab_index)
        getattr(self, name)()

    @staticmethod
    def _page(title: str) -> tuple[QWidget, QVBoxLayout]:
        contents = QWidget()
        contents.setMinimumWidth(0)
        contents.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        layout = QVBoxLayout(contents)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(7)
        label = QLabel(title)
        label.setWordWrap(True)
        layout.addWidget(label)
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        page.setWidget(contents)
        return page, layout

    @staticmethod
    def _add_disclosure(layout, title, content):
        toggle = QToolButton()
        toggle.setText(title)
        toggle.setAccessibleName("Show or hide " + title.lower())
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        toggle.setCheckable(True)
        toggle.setChecked(False)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        content.hide()
        toggle.toggled.connect(content.setVisible)
        toggle.toggled.connect(
            lambda expanded: toggle.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        )
        layout.addWidget(toggle)
        layout.addWidget(content)
        return toggle

    def _install_editor_actions(self) -> None:
        region = QGroupBox("Selected region")
        region_layout = QVBoxLayout(region)
        region_layout.setContentsMargins(0, 0, 0, 0)
        region_name = QFormLayout()
        region_name.setContentsMargins(0, 0, 0, 0)
        self._region_name.setMinimumHeight(26)
        region_name.addRow("Name", self._region_name)
        region_layout.addLayout(region_name)
        region_actions = QGridLayout()
        region_actions.addWidget(self._btn_duplicate, 0, 0)
        region_actions.addWidget(self._btn_delete, 0, 1)
        for button in (
            self._btn_duplicate, self._btn_delete,
        ):
            button.setMinimumHeight(26)
        region_layout.addLayout(region_actions)
        self._region_advanced_toggle = QToolButton()
        self._region_advanced_toggle.setText("Region properties")
        self._region_advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._region_advanced_toggle.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._region_advanced_toggle.setMinimumHeight(26)
        self._region_advanced_toggle.setAccessibleName(
            "Show advanced region group, geometry and protection properties"
        )
        self._region_advanced_toggle.setCheckable(True)
        self._region_advanced_toggle.setChecked(False)
        self._region_advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        region_layout.addWidget(self._region_advanced_toggle)
        region_advanced = QWidget()
        region_advanced_layout = QVBoxLayout(region_advanced)
        region_advanced_layout.setContentsMargins(0, 0, 0, 0)
        names = QFormLayout()
        names.setContentsMargins(0, 0, 0, 0)
        names.addRow("Group", self._region_group)
        region_advanced_layout.addLayout(names)
        geometry = QGridLayout()
        geometry.setContentsMargins(0, 0, 0, 0)
        for index, key in enumerate(("x", "y", "width", "height")):
            row = (index // 2) * 2
            column = index % 2
            geometry.addWidget(QLabel(key.title()), row, column)
            geometry.addWidget(self._region_spins[key], row + 1, column)
        region_advanced_layout.addLayout(geometry)
        region_advanced_layout.addWidget(self._region_locked)
        region_advanced.setVisible(False)
        self._region_advanced_content = region_advanced
        self._region_advanced_toggle.toggled.connect(region_advanced.setVisible)
        self._region_advanced_toggle.toggled.connect(
            lambda expanded: self._region_advanced_toggle.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        )
        region_layout.addWidget(region_advanced)
        self._region_page_layout.insertWidget(
            self._region_page_layout.indexOf(self._region_list) + 1, region
        )

        material = QGroupBox("Material actions")
        material_layout = QVBoxLayout(material)
        material_layout.setContentsMargins(0, 0, 0, 0)
        self._btn_load_material.setText("Import…")
        self._btn_quick_material_cancel.setText("Cancel")
        self._btn_apply_material.setText("Apply")
        for button in (
            self._btn_load_material, self._btn_quick_material_preview,
            self._btn_quick_material_cancel, self._btn_apply_material,
        ):
            button.setMinimumHeight(26)
        material_layout.addWidget(self._btn_load_material)
        preview_actions = QHBoxLayout()
        preview_actions.addWidget(self._btn_quick_material_preview)
        preview_actions.addWidget(self._btn_quick_material_cancel)
        material_layout.addLayout(preview_actions)
        material_layout.addWidget(self._btn_apply_material)
        self._material_page_layout.insertWidget(
            self._material_page_layout.indexOf(self._material_name) + 1, material
        )

        details = QGroupBox("Selected detail layer")
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        self._contextual_detail_name = QLineEdit()
        self._contextual_detail_name.setAccessibleName("Selected detail layer name")
        self._contextual_detail_name.setPlaceholderText("Select a detail layer")
        self._contextual_detail_name.editingFinished.connect(
            self._rename_selected_detail
        )
        details_layout.addWidget(self._contextual_detail_name)
        detail_actions = QGridLayout()
        detail_actions.addWidget(self._detail_visible, 0, 0)
        for index, button in enumerate(self._detail_action_buttons[1:]):
            button.setMinimumHeight(26)
            detail_actions.addWidget(button, index // 3, index % 3)
        details_layout.addLayout(detail_actions)
        self._details_page_layout.insertWidget(
            self._details_page_layout.indexOf(self._detail_list) + 1, details
        )

        shading = QGroupBox("Shading layer actions")
        shading_layout = QGridLayout(shading)
        shading_layout.setContentsMargins(0, 0, 0, 0)
        shading_layout.addWidget(self._shading_visible, 0, 0)
        for index, button in enumerate(self._shading_action_buttons):
            button.setMinimumHeight(26)
            shading_layout.addWidget(button, (index + 1) // 3, (index + 1) % 3)
        self._shading_page_layout.insertWidget(
            self._shading_page_layout.indexOf(self._shading_list) + 1, shading
        )

        self._refresh_contextual_properties()

    def _refresh_contextual_properties(self, *_args) -> None:
        if not hasattr(self, "_contextual_detail_name"):
            return
        context = self._inspector.currentIndex()
        if context == 0:
            active = 0 <= self._selected < len(self._regions)
            region = self._regions[self._selected] if active else {}
            self._region_name.setEnabled(active and not region.get("locked", False))
            self._region_group.setEnabled(active and not region.get("locked", False))
            self._region_locked.setEnabled(active)
            for spin in self._region_spins.values():
                spin.setEnabled(active and not region.get("locked", False))
            self._btn_duplicate.setEnabled(active)
            self._btn_delete.setEnabled(active and not region.get("locked", False))
            self._btn_extract_selected.setEnabled(active)
            self._btn_replace_selected.setEnabled(
                active and not region.get("locked", False)
            )
        elif context == self._details_tab_index:
            index = self._detail_list.currentRow()
            active = 0 <= index < len(self._detail_layers)
            self._contextual_detail_name.blockSignals(True)
            self._contextual_detail_name.setText(
                self._detail_layers[index]["name"] if active else ""
            )
            self._contextual_detail_name.setEnabled(active)
            self._contextual_detail_name.blockSignals(False)
            self._detail_visible.setEnabled(active)
            self._btn_reconstruct_from_reference.setEnabled(
                self._working_image is not None
                and 0 <= self._selected < len(self._regions)
                and not self._regions[self._selected].get("locked", False)
            )
            for button_index, button in enumerate(self._detail_action_buttons):
                button.setEnabled(
                    (button_index == 0 and self._working_image is not None) or active
                )
            if active:
                self._detail_action_buttons[3].setEnabled(index > 0)
                self._detail_action_buttons[4].setEnabled(
                    index + 1 < len(self._detail_layers)
                )
        elif context == self._shading_tab_index:
            active = 0 <= self._shading_list.currentRow() < len(self._shading_layers)
            self._shading_visible.setEnabled(active)
            self._shading_add.setEnabled(self._working_image is not None)
        elif context == self._asset_library_tab_index:
            self._btn_asset_import.setEnabled(True)
            self._btn_asset_browse.setEnabled(True)
            self._btn_asset_apply.setEnabled(
                self._selected_library_asset() is not None
            )
        if getattr(self, "_large_document_mode", False):
            reason = (
                "Unavailable for large tile-backed documents. Manual region metadata, "
                "undo/redo, save, recovery and export remain available."
            )
            for control in (
                self._btn_detect, self._btn_seed_region, self._btn_split_region,
                self._btn_replace_selected, self._btn_replace_batch,
                self._btn_visual_replace_batch, self._btn_reference_alpha,
                self._btn_segment_material, self._btn_smart_apply,
                self._btn_continuous_material, self._btn_workspace_material,
                self._btn_workspace_seams, self._btn_workspace_export_lod,
                self._btn_extract_selected, self._btn_extract_all,
            ):
                control.setEnabled(False)
                control.setToolTip(reason)
            self._shading_region.setEnabled(False)
            self._shading_region.setToolTip(
                "Embedded full-atlas masks exceed the large-document resource limit."
            )
            self._material_scope.setToolTip(
                "Material application is disabled until large-document rendering is "
                "bounded and responsive."
            )

    def _update_large_document_controls(self):
        if not hasattr(self, "_inspector"):
            return
        large = bool(getattr(self, "_large_document_mode", False))
        unsupported_tabs = (
            self._seam_tab_index, self._tiling_tab_index, self._workspace_tab_index,
            self._character_skin_tab_index,
            self._brush_tab_index, self._clothing_tab_index,
            self._details_tab_index,
        )
        for index in unsupported_tabs:
            self._inspector.setTabEnabled(index, not large)
            self._inspector.setTabToolTip(
                index,
                "Not available for large tile-backed documents yet."
                if large else "",
            )
        self._inspector.setTabEnabled(self._shading_tab_index, True)
        self._inspector.setTabToolTip(
            self._shading_tab_index,
            "Tile-backed color shading is available; embedded full-atlas masks and "
            "depth maps are not supported for large documents."
            if large else "",
        )
        self._shading_cancel_preview.setVisible(large)
        if large:
            if hasattr(self, "_btn_apply_material"):
                self._update_material_action_state()
            self._refresh_contextual_properties()

    def _rename_selected_detail(self) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers):
            return
        name = self._contextual_detail_name.text().strip()
        if not name:
            self._refresh_contextual_properties()
            return
        if name != self._detail_layers[index]["name"]:
            self._detail_layers[index]["name"] = name
            self._detail_commit(index, "Detail layer renamed.")

    def _build_shading_panel(self) -> QWidget:
        page, layout = self._page(
            "Non-destructive color shading below detail layers. Region masks capture "
            "the selected shape; current unlocked regions and locks still protect pixels."
        )
        self._shading_page_layout = layout
        self._shading_tooltips = []

        def tip(widget, key, name):
            widget.setAccessibleName(name)
            self._shading_tooltips.append((widget, "atlas_shading_" + key))
            return widget

        self._shading_list = tip(QListWidget(), "list", "Shading layers, bottom to top")
        self._shading_list.setMaximumHeight(128)
        self._shading_list.currentRowChanged.connect(self._shading_selection_changed)
        layout.addWidget(self._shading_list)
        self._shading_tooltips.append((self._shading_list.viewport(), "atlas_shading_list"))
        self._shading_action_buttons = []
        for attr, text, key, slot in (
            ("_shading_add", "Add", "add", self._shading_add_layer),
            ("_shading_remove", "Remove", "remove", self._shading_remove_layer),
            ("_shading_down", "Down", "down", lambda: self._shading_move(-1)),
            ("_shading_up", "Up", "up", lambda: self._shading_move(1)),
        ):
            button = tip(QPushButton(text), key, text + " shading layer")
            button.clicked.connect(slot)
            setattr(self, attr, button)
            self._shading_action_buttons.append(button)
        self._shading_cancel_preview = tip(
            QPushButton("Cancel preview"), "cancel_preview",
            "Cancel the current large-document shading preview",
        )
        self._shading_cancel_preview.setVisible(False)
        self._shading_cancel_preview.setEnabled(False)
        self._shading_cancel_preview.clicked.connect(
            self._cancel_large_shading_preview_from_ui
        )
        layout.addWidget(self._shading_cancel_preview)
        form = QFormLayout()
        self._shading_kind = tip(QComboBox(), "kind", "Shading kind")
        self._shading_kind.addItem("Highlight", "highlight")
        self._shading_kind.addItem("Shadow", "shadow")
        self._shading_visible = tip(QCheckBox("Visible"), "visible", "Shading layer visible")
        self._shading_strength = tip(QSpinBox(), "strength", "Shading strength")
        self._shading_opacity = tip(QSpinBox(), "opacity", "Shading opacity")
        for control in (self._shading_strength, self._shading_opacity):
            control.setRange(0, 100)
            control.setSuffix(" %")
        self._shading_blend = tip(QComboBox(), "blend", "Shading blend mode")
        for mode in ("normal", "multiply", "screen", "overlay", "add"):
            self._shading_blend.addItem(mode.title(), mode)
        self._shading_color = tip(QPushButton("Choose color…"), "color", "Choose shading color")
        self._shading_clear_color = tip(QPushButton("Default color"), "clear_color", "Use default shading color")
        self._shading_region = tip(QPushButton("Capture selected region"), "region", "Capture selected region for shading")
        self._shading_clear_region = tip(QPushButton("Whole atlas"), "clear_region", "Clear shading region mask")
        for label, control in (
            ("Kind", self._shading_kind),
            ("Strength", self._shading_strength), ("Opacity", self._shading_opacity),
            ("Blend", self._shading_blend), ("Color", self._shading_color),
            ("", self._shading_clear_color), ("Region", self._shading_region),
            ("", self._shading_clear_region),
        ):
            form.addRow(label, control)
        layout.addLayout(form)
        depth_group = QWidget()
        depth_layout = QVBoxLayout(depth_group)
        self._shading_depth_status = QLabel("No depth map embedded in this layer.")
        self._shading_depth_status.setWordWrap(True)
        self._shading_depth_status.setAccessibleName("Shading depth map status")
        depth_layout.addWidget(self._shading_depth_status)
        depth_buttons = QHBoxLayout()
        self._shading_load_depth = tip(
            QPushButton("Load depth map…"), "load_depth", "Load grayscale depth map",
        )
        self._shading_load_depth.clicked.connect(self._shading_load_depth_map)
        self._shading_clear_depth = tip(
            QPushButton("Clear"), "clear_depth", "Clear shading depth map",
        )
        self._shading_clear_depth.clicked.connect(
            lambda: self._shading_set_field("depth_map", None)
        )
        depth_buttons.addWidget(self._shading_load_depth)
        depth_buttons.addWidget(self._shading_clear_depth)
        depth_layout.addLayout(depth_buttons)
        self._shading_create_depth = tip(
            QPushButton("Create flat depth map"), "create_depth", "Create flat depth map",
        )
        self._shading_create_depth.clicked.connect(self._shading_create_depth_map)
        depth_layout.addWidget(self._shading_create_depth)
        self._shading_suggest_depth = tip(
            QPushButton("Suggest from source lightness"), "suggest_depth",
            "Suggest depth from source lightness",
        )
        self._shading_suggest_depth.clicked.connect(self._shading_suggest_depth_map)
        depth_layout.addWidget(self._shading_suggest_depth)
        self._depth_paint = tip(
            QCheckBox("Paint depth on canvas"), "paint_depth", "Paint depth on canvas",
        )
        self._depth_paint.toggled.connect(self._material_tab_changed)
        depth_layout.addWidget(self._depth_paint)
        self._depth_preview = tip(
            QCheckBox("View depth map on canvas"), "preview_depth", "View depth map on canvas",
        )
        self._depth_preview.toggled.connect(self._depth_preview_changed)
        depth_layout.addWidget(self._depth_preview)
        depth_brush_form = QFormLayout()
        self._depth_mode = tip(QComboBox(), "depth_mode", "Depth brush operation")
        for label, mode in (
            ("Raise", "raise"), ("Lower", "lower"), ("Flatten", "flatten"),
            ("Smooth", "smooth"), ("Gradient", "gradient"),
        ):
            self._depth_mode.addItem(label, mode)
        self._depth_size = tip(QSpinBox(), "depth_size", "Depth brush size")
        self._depth_size.setRange(1, 512)
        self._depth_size.setValue(24)
        self._depth_size.setSuffix(" px")
        self._depth_strength = tip(QSpinBox(), "depth_strength", "Depth brush strength")
        self._depth_strength.setRange(0, 255)
        self._depth_strength.setValue(32)
        self._depth_target = tip(QSpinBox(), "depth_target", "Depth brush target height")
        self._depth_target.setRange(0, 255)
        self._depth_target.setValue(128)
        depth_brush_form.addRow("Operation", self._depth_mode)
        depth_brush_form.addRow("Size", self._depth_size)
        depth_brush_form.addRow("Strength", self._depth_strength)
        depth_brush_form.addRow("Target / gradient end", self._depth_target)
        depth_layout.addLayout(depth_brush_form)
        self._depth_export_height = tip(
            QPushButton("Export height PNG…"), "export_height", "Export height map PNG",
        )
        self._depth_export_normal = tip(
            QPushButton("Export normal PNG…"), "export_normal", "Export normal map PNG",
        )
        self._depth_export_height.clicked.connect(lambda: self._shading_export_depth(False))
        self._depth_export_normal.clicked.connect(lambda: self._shading_export_depth(True))
        depth_layout.addWidget(self._depth_export_height)
        depth_layout.addWidget(self._depth_export_normal)
        depth_form = QFormLayout()
        self._shading_azimuth = tip(QSpinBox(), "azimuth", "Directional light azimuth")
        self._shading_azimuth.setRange(0, 359)
        self._shading_azimuth.setSuffix("°")
        self._shading_elevation = tip(QSpinBox(), "elevation", "Directional light elevation")
        self._shading_elevation.setRange(0, 90)
        self._shading_elevation.setSuffix("°")
        self._shading_ambient = tip(QSpinBox(), "ambient", "Ambient light contribution")
        self._shading_ambient.setRange(0, 100)
        self._shading_ambient.setSuffix(" %")
        self._shading_softness = tip(QSpinBox(), "softness", "Shading mask softness")
        self._shading_softness.setRange(0, 64)
        self._shading_softness.setSuffix(" px")
        depth_form.addRow("Azimuth", self._shading_azimuth)
        depth_form.addRow("Elevation", self._shading_elevation)
        depth_form.addRow("Ambient", self._shading_ambient)
        depth_form.addRow("Softness", self._shading_softness)
        depth_layout.addLayout(depth_form)
        depth_hint = QLabel(
            "Depth maps are embedded grayscale PNG data and must match the atlas. "
            "Paint respects visible atlas pixels, selected unlocked regions, locks, "
            "and this layer's captured mask. Gradient runs from zero to the target "
            "along the stroke. Normal PNG uses +X red, +image-down Y green and +Z blue. "
            "Lightness-based depth is only a starting suggestion, not surface recognition. "
            f"Embedded depth maps currently support up to {MAX_SHADING_PIXELS:,} pixels "
            "(4096 × 4096). This is a 2D lighting illusion, not model geometry."
        )
        depth_hint.setWordWrap(True)
        depth_layout.addWidget(depth_hint)
        self._depth_settings_toggle = self._add_disclosure(
            layout, "Depth map and directional lighting", depth_group
        )
        self._shading_profile = tip(QComboBox(), "profile", "Shading profile")
        self._shading_profile.addItem("Character soft volume", "character_soft_volume")
        self._shading_profile.addItem("Woodland canopy", "woodland_canopy")
        for label, profile in (
            ("Fabric folds", "fabric_folds"), ("Stone / masonry", "stone_masonry"),
            ("Wood / furniture", "wood_furniture"), ("Metal / armor", "metal_armor"),
            ("Terrain", "terrain"),
        ):
            self._shading_profile.addItem(label, profile)
        self._shading_apply_profile = tip(QPushButton("Add profile"), "apply_profile", "Add shading profile")
        layout.addWidget(self._shading_profile)
        layout.addWidget(self._shading_apply_profile)
        layout.addStretch(1)
        for control in (self._shading_kind, self._shading_blend):
            control.currentIndexChanged.connect(self._shading_fields_changed)
        for control in (
            self._shading_strength, self._shading_opacity, self._shading_azimuth,
            self._shading_elevation, self._shading_ambient, self._shading_softness,
        ):
            control.valueChanged.connect(self._shading_fields_changed)
        self._shading_visible.toggled.connect(self._shading_fields_changed)
        self._shading_color.clicked.connect(self._shading_choose_color)
        self._shading_clear_color.clicked.connect(lambda: self._shading_set_field("color", None))
        self._shading_region.clicked.connect(self._shading_capture_region)
        self._shading_clear_region.clicked.connect(lambda: self._shading_set_field("mask", None))
        self._shading_apply_profile.clicked.connect(self._shading_add_profile)
        self._shading_list.currentRowChanged.connect(self._depth_preview_changed)
        self._shading_selection_changed(-1)
        return page

    def _shading_selection_changed(self, index):
        self._updating_shading = True
        try:
            selected = 0 <= index < len(self._shading_layers)
            for control in (self._shading_kind, self._shading_visible, self._shading_strength,
                            self._shading_opacity, self._shading_blend, self._shading_color,
                            self._shading_clear_color, self._shading_region,
                            self._shading_clear_region, self._shading_remove,
                            self._shading_down, self._shading_up):
                control.setEnabled(selected)
            if selected:
                layer = self._shading_layers[index]
                self._shading_kind.setCurrentIndex(self._shading_kind.findData(layer["kind"]))
                self._shading_visible.setChecked(layer["visible"])
                self._shading_strength.setValue(layer["strength"])
                self._shading_opacity.setValue(layer.get("opacity", 100))
                self._shading_blend.setCurrentIndex(self._shading_blend.findData(layer.get("blend_mode", "normal")))
                color = layer.get("color")
                self._shading_color.setText("Color: " + ("#%02x%02x%02x" % tuple(color) if color else "default"))
                self._shading_region.setText("Replace region snapshot" if layer.get("mask") else "Capture selected region")
                self._shading_azimuth.setValue(layer.get("azimuth", 315))
                self._shading_elevation.setValue(layer.get("elevation", 45))
                self._shading_ambient.setValue(layer.get("ambient", 20))
                self._shading_softness.setValue(layer.get("softness", 0))
                has_depth = layer.get("depth_map") is not None
                self._shading_depth_status.setText(
                    f"Embedded depth map · {self._working_image.width:,} × "
                    f"{self._working_image.height:,}"
                    if has_depth and self._working_image is not None
                    else "No depth map embedded in this layer."
                )
                self._shading_load_depth.setEnabled(True)
                self._shading_clear_depth.setEnabled(has_depth)
                self._shading_create_depth.setEnabled(not has_depth)
                self._shading_suggest_depth.setEnabled(not has_depth)
                self._depth_paint.setEnabled(has_depth)
                self._depth_preview.setEnabled(has_depth)
                if not has_depth:
                    self._depth_paint.setChecked(False)
                    self._depth_preview.setChecked(False)
                for control in (self._depth_mode, self._depth_size, self._depth_strength,
                                self._depth_target, self._depth_export_height,
                                self._depth_export_normal):
                    control.setEnabled(has_depth)
                self._shading_softness.setEnabled(True)
                for control in (
                    self._shading_azimuth, self._shading_elevation, self._shading_ambient,
                ):
                    control.setEnabled(has_depth)
                if getattr(self, "_large_document_mode", False):
                    self._shading_load_depth.setEnabled(False)
                    self._shading_create_depth.setEnabled(False)
                    self._shading_suggest_depth.setEnabled(False)
                    self._depth_paint.setEnabled(False)
                    self._depth_preview.setEnabled(False)
                    for control in (
                        self._depth_mode, self._depth_size, self._depth_strength,
                        self._depth_target, self._depth_export_height,
                        self._depth_export_normal, self._shading_azimuth,
                        self._shading_elevation, self._shading_ambient,
                    ):
                        control.setEnabled(False)
                    self._shading_load_depth.setToolTip(
                        "Embedded depth maps are limited to 4096 × 4096."
                    )
            else:
                self._shading_depth_status.setText("Select a shading layer to add a depth map.")
                self._shading_load_depth.setEnabled(False)
                self._shading_clear_depth.setEnabled(False)
                self._shading_create_depth.setEnabled(False)
                self._shading_suggest_depth.setEnabled(False)
                self._depth_paint.setChecked(False)
                self._depth_preview.setChecked(False)
                for control in (self._depth_paint, self._depth_preview,
                                self._depth_mode, self._depth_size,
                                self._depth_strength, self._depth_target,
                                self._depth_export_height, self._depth_export_normal):
                    control.setEnabled(False)
                for control in (
                    self._shading_azimuth, self._shading_elevation, self._shading_ambient,
                    self._shading_softness,
                ):
                    control.setEnabled(False)
        finally:
            self._updating_shading = False
        self._refresh_contextual_properties()

    def _refresh_shading(self, index=-1):
        self._shading_list.blockSignals(True)
        self._shading_list.clear()
        for layer in self._shading_layers:
            self._shading_list.addItem(("● " if layer["visible"] else "○ ") + layer["kind"].title())
        self._shading_list.setCurrentRow(index)
        self._shading_list.blockSignals(False)
        self._shading_selection_changed(index)
        self._refresh_project_browser()

    def _shading_commit(self, layers, index):
        try:
            validate_shading_layers(
                layers, self._working_image.size,
                tiled=_supports_atlas_document(self._working_image),
            )
        except ValueError as error:
            self._set_status(f"Shading unchanged: {error}")
            self._refresh_shading(self._shading_list.currentRow())
            return False
        if layers == self._shading_layers:
            return True
        self._shading_layers = layers
        self._refresh_shading(index)
        self._push_history(pixels_unchanged=True)
        if (getattr(self, "_large_document_mode", False) and layers
                and all(layer.get("mask") is None
                        and layer.get("depth_map") is None for layer in layers)):
            self._schedule_large_shading_preview()
        else:
            self._restore_atlas_view()
        self._schedule_autosave()
        self._set_status("Shading updated; original atlas pixels are unchanged.")
        return True

    def _shading_add_layer(self):
        if self._require_image():
            layers = copy.deepcopy(self._shading_layers)
            layers.append({"kind": "highlight", "strength": 30, "visible": True})
            self._shading_commit(layers, len(layers) - 1)

    def _shading_add_profile(self):
        if not self._require_image():
            return
        layers = copy.deepcopy(self._shading_layers)
        for layer in create_shading_profile(self._shading_profile.currentData()):
            if "color" in layer:
                layer["color"] = list(layer["color"])
            layers.append(layer)
        self._shading_commit(layers, len(layers) - 1)

    def _shading_remove_layer(self):
        index = self._shading_list.currentRow()
        if 0 <= index < len(self._shading_layers):
            layers = copy.deepcopy(self._shading_layers)
            layers.pop(index)
            self._shading_commit(layers, min(index, len(layers) - 1))

    def _shading_move(self, delta):
        index = self._shading_list.currentRow()
        target = index + delta
        if 0 <= index < len(self._shading_layers) and 0 <= target < len(self._shading_layers):
            layers = copy.deepcopy(self._shading_layers)
            layers[index], layers[target] = layers[target], layers[index]
            self._shading_commit(layers, target)

    def _shading_set_field(self, key, value):
        index = self._shading_list.currentRow()
        if 0 <= index < len(self._shading_layers):
            layers = copy.deepcopy(self._shading_layers)
            layers[index][key] = value
            return self._shading_commit(layers, index)
        return False

    def _shading_fields_changed(self, *_):
        if self._updating_shading:
            return
        index = self._shading_list.currentRow()
        if 0 <= index < len(self._shading_layers):
            layers = copy.deepcopy(self._shading_layers)
            layers[index].update(kind=self._shading_kind.currentData(),
                                 visible=self._shading_visible.isChecked(),
                                 strength=self._shading_strength.value(),
                                 opacity=self._shading_opacity.value(),
                                 blend_mode=self._shading_blend.currentData(),
                                 azimuth=self._shading_azimuth.value(),
                                 elevation=self._shading_elevation.value(),
                                 ambient=self._shading_ambient.value(),
                                 softness=self._shading_softness.value())
            self._shading_commit(layers, index)

    def _shading_load_depth_map(self):
        index = self._shading_list.currentRow()
        if self._working_image is None or not 0 <= index < len(self._shading_layers):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Load grayscale depth map", "",
            "Images (*.png *.tif *.tiff *.bmp *.jpg *.jpeg);;All files (*)",
        )
        if not path:
            return
        try:
            with Image.open(path) as source:
                if getattr(source, "n_frames", 1) != 1:
                    raise ValueError("Depth maps must be single-frame images.")
                if source.size != self._working_image.size:
                    raise ValueError(
                        "Depth map dimensions must match the current atlas "
                        f"({self._working_image.width} × {self._working_image.height})."
                    )
                if source.width * source.height > MAX_SHADING_PIXELS:
                    raise ValueError("Depth map exceeds the supported pixel limit.")
                with source.convert("L") as depth:
                    encoded = encode_shading_depth_map(depth)
            if self._shading_set_field("depth_map", encoded):
                self._set_status("Depth map embedded in the selected shading layer.")
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            QMessageBox.warning(self, "Cannot load depth map", str(error))

    def _shading_create_depth_map(self):
        index = self._shading_list.currentRow()
        if (self._working_image is None or not 0 <= index < len(self._shading_layers)
                or self._shading_layers[index].get("depth_map") is not None):
            return
        try:
            with create_height_map(self._working_image.size, 128) as depth:
                self._shading_set_field("depth_map", encode_shading_depth_map(depth))
        except ValueError as error:
            self._set_status(f"Cannot create depth map: {error}")

    def _depth_preview_changed(self, *_args):
        if hasattr(self, "_inspector") and self._working_image is not None:
            self._refresh_canvas()

    def _shading_suggest_depth_map(self):
        index = self._shading_list.currentRow()
        if (self._working_image is None or not 0 <= index < len(self._shading_layers)
                or self._shading_layers[index].get("depth_map") is not None):
            return
        try:
            with ExitStack() as stack:
                flat = stack.enter_context(create_height_map(self._working_image.size, 128))
                layer = stack.enter_context(materialize_shading_layers(
                    [self._shading_layers[index]], self._working_image.size
                ))[0]
                alpha = stack.enter_context(self._working_image.getchannel("A"))
                allowed = stack.enter_context(alpha.point(lambda value: 255 if value else 0))
                region_mask = self._brush_allowed_mask()
                if region_mask is not None:
                    stack.enter_context(region_mask)
                    allowed = stack.enter_context(ImageChops.multiply(allowed, region_mask))
                if layer["mask"] is not None:
                    allowed = stack.enter_context(ImageChops.multiply(allowed, layer["mask"]))
                lightness = stack.enter_context(ImageOps.grayscale(self._working_image))
                suggestion = stack.enter_context(Image.composite(lightness, flat, allowed))
                encoded = encode_shading_depth_map(suggestion)
            if self._shading_set_field("depth_map", encoded):
                self._set_status(
                    "Lightness-based depth suggestion added. Review and paint it; "
                    "lightness is not recognized geometry."
                )
        except (ValueError, MemoryError) as error:
            self._set_status(f"Cannot suggest depth: {error}")

    def _shading_paint_depth(self, points):
        index = self._shading_list.currentRow()
        if (self._working_image is None or not 0 <= index < len(self._shading_layers)
                or self._shading_layers[index].get("depth_map") is None):
            return
        try:
            with ExitStack() as stack:
                layer = stack.enter_context(materialize_shading_layers(
                    [self._shading_layers[index]], self._working_image.size
                ))[0]
                alpha = stack.enter_context(self._working_image.getchannel("A"))
                allowed = stack.enter_context(alpha.point(lambda value: 255 if value else 0))
                region_mask = self._brush_allowed_mask()
                if region_mask is not None:
                    stack.enter_context(region_mask)
                    allowed = stack.enter_context(ImageChops.multiply(allowed, region_mask))
                if layer["mask"] is not None:
                    allowed = stack.enter_context(ImageChops.multiply(allowed, layer["mask"]))
                depth = stack.enter_context(paint_height_map(
                    layer["depth_map"], points, mode=self._depth_mode.currentData(),
                    size=self._depth_size.value(), strength=self._depth_strength.value(),
                    target=self._depth_target.value(), permitted_mask=allowed,
                ))
                encoded = encode_shading_depth_map(depth)
            self._shading_set_field("depth_map", encoded)
        except (ValueError, MemoryError) as error:
            self._set_status(f"Depth stroke unchanged: {error}")

    def _shading_export_depth(self, normal):
        index = self._shading_list.currentRow()
        if (self._working_image is None or not 0 <= index < len(self._shading_layers)
                or self._shading_layers[index].get("depth_map") is None):
            return
        title = "normal" if normal else "height"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export {title} map", f"{title}.png", "PNG image (*.png)"
        )
        if not path:
            return
        try:
            if Path(path).suffix.lower() != ".png":
                raise ValueError("Choose a .png filename.")
            with ExitStack() as stack:
                layer = stack.enter_context(materialize_shading_layers(
                    [self._shading_layers[index]], self._working_image.size
                ))[0]
                alpha = stack.enter_context(self._working_image.getchannel("A"))
                if normal:
                    output = stack.enter_context(height_to_normal_map(layer["depth_map"], alpha))
                else:
                    output = stack.enter_context(layer["depth_map"].copy())
                    output.putalpha(alpha)
                staged = stack.enter_context(staged_output_path(Path(path), overwrite=False))
                output.save(staged, format="PNG")
            self._set_status(f"Exported {title} map without changing the atlas.")
        except (OSError, ValueError, MemoryError) as error:
            QMessageBox.warning(self, f"Cannot export {title} map", str(error))

    def _shading_choose_color(self):
        index = self._shading_list.currentRow()
        if not 0 <= index < len(self._shading_layers):
            return
        color = self._shading_layers[index].get("color") or [255, 255, 255]
        chosen = QColorDialog.getColor(QColor(*color), self, "Shading color")
        if chosen.isValid():
            self._shading_set_field("color", [chosen.red(), chosen.green(), chosen.blue()])

    def _shading_capture_region(self):
        if getattr(self, "_large_document_mode", False):
            self._set_status(
                "Region-captured shading masks are unavailable above the embedded mask limit."
            )
            return
        if self._working_image is None or not 0 <= self._selected < len(self._regions):
            self._set_status("Select an unlocked region first.")
            return
        try:
            mask = shading_region_mask(self._working_image.size, self._regions[self._selected])
            self._shading_set_field("mask", mask)
        except ValueError as error:
            self._set_status(f"Cannot capture shading region: {error}")

    def _build_details_panel(self) -> QWidget:
        page, layout = self._page(
            "Imported image layers appear in atlas and PNG previews without changing the base. "
            "Reference reconstruction fits a source to the selected contour, adapts it to "
            "the existing surface, and previews it as an editable layer. Use Brushes for "
            "localized repair, Materials for pattern fitting, Shading & Depth for lighting, "
            "and Seams for edge continuity. Texture edits never deform the model."
        )
        self._details_page_layout = layout
        workflow = QGroupBox("Surface reconstruction workflow")
        workflow_layout = QVBoxLayout(workflow)
        workflow_note = QLabel(
            "Select an unlocked region, add a reference reconstruction below, then refine "
            "the layer and move between existing tools. Each committed edit remains "
            "undoable; canceling its preview leaves the atlas and project unchanged."
        )
        workflow_note.setWordWrap(True)
        workflow_layout.addWidget(workflow_note)
        workflow_actions = QGridLayout()
        self._surface_workflow_buttons = []
        for index, (label, tab_name, accessible) in enumerate((
            ("Brush repair", "_brush_tab_index", "Open localized surface brush repair"),
            ("Material fit", "_material_tab_index", "Open material fitting and wrapping"),
            ("Shading / depth", "_shading_tab_index", "Open surface shading and depth tools"),
            ("Seams", "_seam_tab_index", "Open surface seam correction tools"),
        )):
            button = QPushButton(label)
            button.setAccessibleName(accessible)
            button.clicked.connect(
                lambda _checked=False, key=tab_name:
                    self._inspector.setCurrentIndex(getattr(self, key))
            )
            workflow_actions.addWidget(button, index // 2, index % 2)
            self._surface_workflow_buttons.append(button)
        workflow_layout.addLayout(workflow_actions)
        layout.addWidget(workflow)
        self._detail_list = QListWidget()
        self._detail_list.setAccessibleName("Detail layers, bottom to top")
        self._detail_list.currentRowChanged.connect(self._detail_selection_changed)
        layout.addWidget(self._detail_list)
        self._detail_action_buttons = []
        detail_import_row = QHBoxLayout()
        self._detail_action_buttons.append(
            self._button("Import…", self._import_detail, detail_import_row)
        )
        self._btn_reconstruct_from_reference = QPushButton(
            "Reconstruct from reference…"
        )
        self._btn_reconstruct_from_reference.setAccessibleName(
            "Reconstruct selected surface from reference texture"
        )
        self._btn_reconstruct_from_reference.setAccessibleDescription(
            "Fit an imported reference to the selected region, adapt its color, "
            "lighting and texture to nearby pixels, mask it to the editable contour, "
            "preview the composite, then add it as one undoable Details layer."
        )
        self._btn_reconstruct_from_reference.clicked.connect(
            self._reconstruct_surface_from_reference
        )
        detail_import_row.addWidget(self._btn_reconstruct_from_reference)
        layout.addLayout(detail_import_row)
        for text, name, slot in (
            ("Remove", "Remove selected detail layer", self._remove_detail),
            ("Mirror Copy", "Mirror-copy selected detail layer", self._mirror_detail),
            ("Down", "Move selected detail layer down", lambda: self._move_detail(-1)),
            ("Up", "Move selected detail layer up", lambda: self._move_detail(1)),
        ):
            button = QPushButton(text)
            button.setAccessibleName(name)
            button.clicked.connect(slot)
            self._detail_action_buttons.append(button)
        advanced_group = QWidget()
        advanced_layout = QVBoxLayout(advanced_group)
        mirror_axis_row = QHBoxLayout()
        self._detail_mirror_custom_axis = QCheckBox("Custom mirror axis")
        self._detail_mirror_custom_axis.setAccessibleName("Use custom detail mirror axis")
        self._detail_mirror_axis = QDoubleSpinBox()
        self._detail_mirror_axis.setRange(0, 32768)
        self._detail_mirror_axis.setDecimals(1)
        self._detail_mirror_axis.setSuffix(" px")
        self._detail_mirror_axis.setAccessibleName("Detail mirror axis horizontal position")
        self._detail_mirror_axis.setEnabled(False)
        self._detail_mirror_custom_axis.toggled.connect(self._detail_mirror_axis.setEnabled)
        self._detail_mirror_custom_axis.toggled.connect(self._schedule_autosave)
        self._detail_mirror_axis.valueChanged.connect(self._schedule_autosave)
        mirror_axis_row.addWidget(self._detail_mirror_custom_axis)
        mirror_axis_row.addWidget(self._detail_mirror_axis)
        advanced_layout.addLayout(mirror_axis_row)
        linked_style_row = QHBoxLayout()
        linked_style = QPushButton("Sync Linked Style")
        linked_style.setAccessibleName(
            "Sync selected Details style to linked regions"
        )
        linked_style.clicked.connect(self._sync_detail_style_to_workspace_links)
        if self._tooltip_manager is not None:
            self._tooltip_manager.register(
                linked_style, "atlas_workspace_linked_details",
            )
        linked_style_row.addWidget(linked_style)
        linked_pixels = QPushButton("Sync Linked Pixels + Style")
        linked_pixels.setAccessibleName(
            "Copy selected Details pixels and style to linked regions"
        )
        linked_pixels.clicked.connect(
            lambda: self._sync_detail_style_to_workspace_links(copy_pixels=True)
        )
        if self._tooltip_manager is not None:
            self._tooltip_manager.register(
                linked_pixels, "atlas_workspace_linked_detail_pixels",
            )
        linked_style_row.addWidget(linked_pixels)
        advanced_layout.addLayout(linked_style_row)
        mask_row = QHBoxLayout()
        self._detail_mask_buttons = []
        for text, name, slot in (
            ("Import Mask…", "Import detail mask", self._import_detail_mask),
            ("Clear Mask", "Clear selected detail mask", self._clear_detail_mask),
        ):
            button = QPushButton(text)
            button.setAccessibleName(name)
            button.clicked.connect(slot)
            mask_row.addWidget(button)
            self._detail_mask_buttons.append(button)
        advanced_layout.addLayout(mask_row)
        match_row = QHBoxLayout()
        self._detail_color_match_buttons = []
        for text, name, slot in (
            ("Match Nearby", "Match detail color to nearby pixels", self._sample_detail_color),
            ("Pick Match Color…", "Choose detail color-match sample", self._pick_detail_color),
        ):
            button = QPushButton(text)
            button.setAccessibleName(name)
            button.clicked.connect(slot)
            match_row.addWidget(button)
            self._detail_color_match_buttons.append(button)
        advanced_layout.addLayout(match_row)
        conform_row = QHBoxLayout()
        self._detail_conformation_buttons = []
        for text, name, slot in (
            ("Conform to Selected Region Mesh", "Conform detail to selected region mesh",
             self._conform_detail_to_region),
            ("Clear Conformation", "Clear detail mesh conformation",
             self._clear_detail_conformation),
        ):
            button = QPushButton(text)
            button.setAccessibleName(name)
            button.clicked.connect(slot)
            conform_row.addWidget(button)
            self._detail_conformation_buttons.append(button)
        advanced_layout.addLayout(conform_row)
        self._detail_before_after = QCheckBox("Show original (before)")
        self._detail_before_after.setAccessibleName("Show original atlas before shading and detail layers")
        self._detail_before_after.toggled.connect(self._show_details_original)
        layout.addWidget(self._detail_before_after)
        self._detail_snap = QCheckBox("Snap dragged details to unlocked region bounds")
        self._detail_snap.setAccessibleName("Snap details to region bounds")
        self._detail_snap.toggled.connect(self._refresh_canvas)
        layout.addWidget(self._detail_snap)
        form = QFormLayout()
        advanced_form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        advanced_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._detail_visible = QCheckBox("Visible")
        self._detail_visible.setAccessibleName("Show selected detail layer")
        self._detail_visible.toggled.connect(self._detail_changed)
        self._detail_blend = QComboBox()
        for label, value in (("Normal", "normal"), ("Multiply", "multiply"),
                             ("Screen", "screen"), ("Add", "add")):
            self._detail_blend.addItem(label, value)
        self._detail_blend.setAccessibleName("Detail blend mode")
        self._detail_blend.currentIndexChanged.connect(self._detail_changed)
        form.addRow("Blend mode", self._detail_blend)
        self._detail_controls = {}
        for key, label, low, high, suffix in (
            ("match_strength", "Color match strength", 0, 100, "%"),
            ("match_contrast", "Contrast match strength", 0, 100, "%"),
            ("match_lighting", "Lighting match strength", 0, 100, "%"),
            ("match_grain", "Texture grain strength", 0, 100, "%"),
            ("brightness", "Brightness adjustment", -100, 100, "%"),
            ("warmth", "Warm/cool undertone", -100, 100, "%"),
            ("feather", "Edge feather", 0, 32, " px"),
            ("opacity", "Opacity", 0, 100, "%"),
            ("x", "X", -32768, 32768, " px"),
            ("y", "Y", -32768, 32768, " px"),
            ("scale", "Scale", 1, 400, "%"),
            ("rotation", "Rotation", -180, 180, "°"),
        ):
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setSuffix(suffix)
            spin.setAccessibleName("Detail " + label)
            spin.valueChanged.connect(self._detail_changed)
            self._detail_controls[key] = spin
            (form if key in ("opacity", "x", "y", "scale", "rotation")
             else advanced_form).addRow(label, spin)
        layout.addLayout(form)
        advanced_layout.addLayout(advanced_form)
        self._detail_advanced_toggle = self._add_disclosure(
            layout, "Mirroring, masks and matching", advanced_group
        )
        layout.addStretch(1)
        self._refresh_details()
        return page

    def _build_brush_panel(self) -> QWidget:
        page, layout = self._page(
            "Paint directly on the atlas with protected, undoable clone, healing, "
            "seam-paint, and adaptive detail-stamp strokes. Alt-click the canvas "
            "to choose a source point. Select the atlas or the selected Details "
            "layer as the painting target."
        )
        self._brush_target = QComboBox()
        self._brush_target.addItem("Base atlas", "atlas")
        self._brush_target.addItem("Selected Details layer", "details")
        self._brush_target.setAccessibleName("Brush painting target")
        self._brush_target.currentIndexChanged.connect(
            lambda *_args: self._clear_brush_source()
        )
        layout.addWidget(self._brush_target)
        self._brush_mode = QComboBox()
        for label, value in (
            ("Clone", "clone"), ("Heal", "heal"), ("Seam paint", "seam"),
            ("Adaptive stamp", "stamp"),
        ):
            self._brush_mode.addItem(label, value)
        self._brush_mode.setAccessibleName("Atlas brush mode")
        layout.addWidget(self._brush_mode)
        self._brush_size = QSpinBox()
        self._brush_size.setRange(1, 512)
        self._brush_size.setValue(24)
        self._brush_hardness = QSpinBox()
        self._brush_hardness.setRange(0, 100)
        self._brush_hardness.setValue(75)
        self._brush_opacity = QSpinBox()
        self._brush_opacity.setRange(0, 100)
        self._brush_opacity.setValue(100)
        self._brush_feather = QSpinBox()
        self._brush_feather.setRange(0, 128)
        form = QFormLayout()
        form.addRow("Size (px)", self._brush_size)
        form.addRow("Hardness %", self._brush_hardness)
        form.addRow("Opacity %", self._brush_opacity)
        form.addRow("Feather (px)", self._brush_feather)
        layout.addLayout(form)
        match_group = QGroupBox("Adaptive detail matching")
        match_form = QFormLayout(match_group)
        self._brush_adaptation = {}
        for key, label, default in (
            ("color", "Surrounding color", 100),
            ("brightness", "Brightness", 100),
            ("shading", "Shading", 75),
            ("contrast", "Contrast", 50),
            ("grain", "Source grain", 75),
        ):
            control = QSpinBox()
            control.setRange(0, 100)
            control.setValue(default)
            control.setAccessibleName(f"Adaptive brush {label.lower()}")
            self._brush_adaptation[key] = control
            match_form.addRow(label + " %", control)
        layout.addWidget(match_group)
        self._brush_source_label = QLabel("Source: not set (Alt-click the canvas)")
        self._brush_source_label.setWordWrap(True)
        layout.addWidget(self._brush_source_label)
        self._btn_clear_brush_source = self._button(
            "Clear brush source", self._clear_brush_source, layout,
        )
        self._btn_clear_brush_source.setEnabled(False)
        for control in (
            self._brush_target, self._brush_mode, self._brush_size, self._brush_hardness,
            self._brush_opacity, self._brush_feather,
            *self._brush_adaptation.values(),
        ):
            if isinstance(control, QComboBox):
                control.currentIndexChanged.connect(self._schedule_autosave)
            else:
                control.valueChanged.connect(self._schedule_autosave)
        return page

    def _build_asset_library_panel(self) -> QWidget:
        page, layout = self._page(
            "Search and reuse offline material, fabric, complexion, Details, "
            "brush, mask, and anatomical assets. Imports are copied into the "
            "local library; source files and atlas pixels are not modified."
        )
        form = QFormLayout()
        self._asset_type = QComboBox()
        for kind in ASSET_TYPES:
            self._asset_type.addItem(kind.replace("_", " ").title(), kind)
        self._asset_type.setAccessibleName("Asset type to save or import")
        self._asset_category = QLineEdit()
        self._asset_category.setMaxLength(48)
        self._asset_category.setPlaceholderText("Optional category")
        self._asset_category.setAccessibleName("Asset category")
        form.addRow("Asset type", self._asset_type)
        form.addRow("Category", self._asset_category)
        layout.addLayout(form)

        self._asset_search = QLineEdit()
        self._asset_search.setPlaceholderText("Search names, categories, and types")
        self._asset_search.setAccessibleName("Search Atlas assets")
        layout.addWidget(self._asset_search)
        filters = QHBoxLayout()
        self._asset_type_filter = QComboBox()
        self._asset_type_filter.addItem("All types", "all")
        for kind in ASSET_TYPES:
            self._asset_type_filter.addItem(kind.replace("_", " ").title(), kind)
        self._asset_type_filter.setAccessibleName("Filter Atlas assets by type")
        self._asset_category_filter = QComboBox()
        self._asset_category_filter.addItem("All categories", "all")
        self._asset_category_filter.setAccessibleName(
            "Filter Atlas assets by category"
        )
        filters.addWidget(self._asset_type_filter)
        filters.addWidget(self._asset_category_filter)
        layout.addLayout(filters)
        self._asset_favorites_only = QCheckBox("Favorites only")
        self._asset_favorites_only.setAccessibleName("Show favorite Atlas assets only")
        layout.addWidget(self._asset_favorites_only)

        self._asset_list = _AtlasAssetList()
        self._asset_list.setIconSize(QPixmap(48, 48).size())
        self._asset_list.setAccessibleName("Searchable Atlas asset results")
        self._asset_thumbnail_preview = QLabel()
        self._asset_thumbnail_preview.setAccessibleName("Selected Atlas asset thumbnail")
        self._asset_preview = QLabel("Select an asset to preview its details.")
        self._asset_preview.setWordWrap(True)
        self._asset_preview.setMinimumHeight(70)
        self._asset_preview.setAccessibleName("Atlas asset thumbnail and details")
        self._asset_status = QLabel()
        self._asset_status.setWordWrap(True)
        self._asset_status.setAccessibleName("Atlas asset library status")
        layout.addWidget(self._asset_list, 1)
        self._asset_selection_summary = QLabel(
            "No asset selected · browse or import assets"
        )
        self._asset_selection_summary.setWordWrap(True)
        layout.addWidget(self._asset_selection_summary)
        layout.addWidget(self._asset_thumbnail_preview)
        layout.addWidget(self._asset_preview)
        layout.addWidget(self._asset_status)

        actions = QGridLayout()
        self._btn_asset_import = QPushButton("Import asset…")
        self._btn_asset_import.clicked.connect(self._import_library_asset)
        self._btn_asset_save_current = QPushButton("Save current…")
        self._btn_asset_save_current.clicked.connect(self._save_current_library_asset)
        self._btn_asset_apply = QPushButton("Use selected")
        self._btn_asset_apply.clicked.connect(self._apply_library_asset)
        self._btn_asset_browse = QPushButton("Browse assets visually…")
        self._btn_asset_browse.setAccessibleName(
            "Browse the offline Atlas asset catalog visually"
        )
        self._btn_asset_browse.setToolTip(
            "Review offline Atlas assets with the shared visual browser before applying one."
        )
        self._btn_asset_browse.clicked.connect(self._browse_library_assets)
        self._btn_asset_favorite = QPushButton("Toggle favorite")
        self._btn_asset_favorite.clicked.connect(self._toggle_library_asset_favorite)
        self._btn_asset_export = QPushButton("Export selected…")
        self._btn_asset_export.clicked.connect(self._export_library_asset)
        self._btn_asset_delete = QPushButton("Delete selected")
        self._btn_asset_delete.clicked.connect(self._delete_library_asset)
        for index, button in enumerate((
            self._btn_asset_import, self._btn_asset_save_current,
            self._btn_asset_browse, self._btn_asset_apply,
            self._btn_asset_favorite,
            self._btn_asset_export, self._btn_asset_delete,
        )):
            actions.addWidget(button, index // 2, index % 2)
        layout.insertLayout(layout.indexOf(self._asset_selection_summary) + 1, actions)
        self._asset_search.textChanged.connect(self._refresh_asset_library)
        self._asset_type_filter.currentIndexChanged.connect(
            self._refresh_asset_library
        )
        self._asset_category_filter.currentIndexChanged.connect(
            self._refresh_asset_library
        )
        self._asset_favorites_only.toggled.connect(self._refresh_asset_library)
        self._asset_list.currentItemChanged.connect(
            self._asset_selection_changed
        )
        self._refresh_asset_library()
        return page

    def _refresh_asset_library(self, *_args) -> None:
        if not hasattr(self, "_asset_list"):
            return
        selected_id = self._selected_library_asset_id()
        categories = sorted({
            asset["category"] for asset in self._asset_library["assets"]
            if asset["category"]
        }, key=str.casefold)
        selected_category = self._asset_category_filter.currentData()
        self._asset_category_filter.blockSignals(True)
        self._asset_category_filter.clear()
        self._asset_category_filter.addItem("All categories", "all")
        for category in categories:
            self._asset_category_filter.addItem(category, category)
        category_index = self._asset_category_filter.findData(selected_category)
        self._asset_category_filter.setCurrentIndex(max(0, category_index))
        self._asset_category_filter.blockSignals(False)

        matches = filter_assets(
            self._asset_library["assets"],
            query=self._asset_search.text(),
            kind=self._asset_type_filter.currentData(),
            category=self._asset_category_filter.currentData(),
            favorites_only=self._asset_favorites_only.isChecked(),
        )
        self._asset_list.clear()
        for asset in matches:
            title = ("★ " if asset["favorite"] else "") + asset["name"]
            details = " · ".join(
                value for value in (
                    asset["type"].replace("_", " ").title(),
                    asset["category"],
                ) if value
            )
            item = QListWidgetItem(
                f"{title}\n{details}" if details else title
            )
            item.setData(Qt.ItemDataRole.UserRole, asset["id"])
            if asset["thumbnail"]:
                raw = base64.b64decode(asset["thumbnail"], validate=True)
                pixmap = QPixmap()
                if pixmap.loadFromData(raw, "PNG"):
                    item.setIcon(QIcon(pixmap))
            self._asset_list.addItem(item)
        for index in range(self._asset_list.count()):
            item = self._asset_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == selected_id:
                self._asset_list.setCurrentItem(item)
                break
        self._asset_selection_changed()
        self._asset_status.setText(
            f"{len(matches)} of {len(self._asset_library['assets'])} offline assets"
            + (f" · Library not loaded: {self._asset_library_error}"
               if self._asset_library_error else "")
        )

    def _selected_library_asset_id(self):
        if not hasattr(self, "_asset_list"):
            return None
        item = self._asset_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected_library_asset(self):
        identity = self._selected_library_asset_id()
        return next(
            (asset for asset in self._asset_library["assets"]
             if asset["id"] == identity),
            None,
        )

    @staticmethod
    def _region_contains_canvas_pixel(region, x, y) -> bool:
        local_x = x + 0.5 - region["x"]
        local_y = y + 0.5 - region["y"]
        if not (0 <= local_x < region["width"]
                and 0 <= local_y < region["height"]):
            return False

        def polygon_contains(points):
            inside = False
            previous = points[-1]
            for current in points:
                x1, y1 = previous
                x2, y2 = current
                if ((y1 > local_y) != (y2 > local_y)
                        and local_x < (x2 - x1) * (local_y - y1)
                        / (y2 - y1) + x1):
                    inside = not inside
                previous = current
            return inside

        if region.get("points") is not None:
            return polygon_contains(region["points"])
        if region.get("contours") is not None:
            return sum(
                polygon_contains(contour) for contour in region["contours"]
            ) % 2 == 1
        if region.get("mask_runs") is not None:
            local_pixel_x, local_pixel_y = int(local_x), int(local_y)
            for run_y, left, right in region["mask_runs"]:
                if run_y > local_pixel_y:
                    break
                if (run_y == local_pixel_y
                        and left <= local_pixel_x < right):
                    return True
            return False
        return True

    def _handle_library_asset_drop(self, asset_id: str, position: QPointF) -> None:
        asset = next(
            (item for item in self._asset_library["assets"]
             if item["id"] == asset_id),
            None,
        )
        if asset is None or asset.get("type") not in ("material", "fabric"):
            self._set_status("Drop a material or fabric asset onto an editable region.")
            return
        if (self._working_image is None or self._preview_kind is not None
                or self._material_drop_transaction is not None):
            self._set_status(
                "Return to the atlas view before previewing a dropped material."
            )
            return
        x, y = math.floor(position.x()), math.floor(position.y())
        hits = [
            index for index, region in enumerate(self._regions)
            if self._region_contains_canvas_pixel(region, x, y)
        ]
        if not hits:
            self._set_status("Drop the material inside an atlas region.")
            return
        if any(self._regions[index].get("locked", False) for index in hits):
            self._set_status("A locked region covers that point; material drop refused.")
            return
        target = self._selected if self._selected in hits else hits[-1]
        try:
            encoded = asset["data"].get("image_png")
            raw = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(raw)) as source:
                if (source.width < 1 or source.height < 1
                        or source.width * source.height > MAX_ATLAS_PIXELS
                        or getattr(source, "n_frames", 1) != 1):
                    raise ValueError("Asset material image exceeds its size limit")
                source.load()
                material = source.convert("RGBA")
            settings = validate_material_settings(
                asset["data"].get("settings", {})
            )
        except (KeyError, TypeError, ValueError, OSError) as error:
            self._set_status(f"Material drop unavailable: {error}")
            return

        transaction = {
            "material": self._material,
            "material_name": self._material_name.text(),
            "settings": self._material_history_snapshot(),
            "interior_sampling": copy.deepcopy(self._interior_sampling_records),
            "live_preview": self._material_live_preview.isChecked(),
            "selection": self._selected,
            "scope": self._material_scope.currentData(),
            "inspector_index": self._inspector.currentIndex(),
            "asset_selection": self._selected_library_asset_id(),
            "browser_selection": (
                self._project_browser.currentItem().data(
                    0, Qt.ItemDataRole.UserRole
                )
                if self._project_browser.currentItem() is not None else None
            ),
            "autosave_pending": self._autosave_timer.isActive(),
            "target_index": target,
            "target_token": self._region_token(self._regions[target]),
            "target_region": copy.deepcopy(self._regions[target]),
            "history_index": self._history_index,
        }
        self._material_drop_transaction = transaction
        self._material_preview_timer.stop()
        self._selected = target
        self._region_list.setCurrentRow(target)
        self._select_region(target)
        self._material_scope.setCurrentIndex(
            self._material_scope.findData("selected")
        )
        self._material = material
        self._material_name.setText(
            f"{asset['name']} · {material.width} × {material.height}"
        )
        self._select_library_asset(asset_id)
        self._inspector.setCurrentIndex(1)
        self._refresh_project_browser()
        self._set_project_browser_selection(("region", target))
        self._refresh_clothing_guides()
        preset = {"name": asset["name"], "settings": settings}
        self._material_presets.append(preset)
        try:
            self._refresh_material_preset_list()
            self._material_preset_combo.setCurrentIndex(
                self._material_preset_combo.count() - 1
            )
            applied = self._apply_material_preset(record_history=False)
        finally:
            self._material_presets.remove(preset)
            self._refresh_material_preset_list()
        if not applied:
            self._restore_material_drop_transaction(
                "Material preset could not be staged; prior settings were restored."
            )
            return
        if self._material_drop_transaction is not None:
            self._material_live_preview.setChecked(True)
            self._material_preview_timer.stop()
            self._show_material_preview()

    def _restore_material_drop_transaction(self, message: str) -> None:
        transaction = self._material_drop_transaction
        if transaction is None:
            return
        self._invalidate_material_workers()
        self._material_drop_transaction = None
        self._material_drop_restoring = True
        try:
            self._material_preview_timer.stop()
            self._restore_atlas_view()
            staged_material = self._material
            self._material = transaction["material"]
            if staged_material is not None and staged_material is not self._material:
                staged_material.close()
            self._material_name.setText(transaction["material_name"])
            self._restore_material_history_snapshot(transaction["settings"])
            self._interior_sampling_records = copy.deepcopy(
                transaction["interior_sampling"]
            )
            self._refresh_interior_sampling_controls()
            self._material_live_preview.setChecked(transaction["live_preview"])
            self._material_preview_timer.stop()
            self._inspector.setCurrentIndex(transaction["inspector_index"])
            scope_index = self._material_scope.findData(transaction["scope"])
            if scope_index >= 0:
                self._material_scope.setCurrentIndex(scope_index)
            selection = transaction["selection"]
            if 0 <= selection < len(self._regions):
                self._selected = selection
                self._region_list.setCurrentRow(selection)
                self._select_region(selection)
            if transaction["asset_selection"] is not None:
                self._select_library_asset(transaction["asset_selection"])
            else:
                self._asset_list.setCurrentRow(-1)
                self._asset_selection_changed()
            self._refresh_clothing_guides()
            self._update_material_action_state()
            self._refresh_project_browser()
            self._set_project_browser_selection(
                transaction["browser_selection"]
            )
            self._refresh_canvas()
            self._set_status(message)
        finally:
            self._material_drop_restoring = False
        if transaction["autosave_pending"]:
            self._schedule_autosave()

    def _set_project_browser_selection(self, navigation) -> None:
        browser = self._project_browser
        if navigation is None:
            browser.setCurrentItem(None)
            return
        for section_index in range(browser.topLevelItemCount()):
            section = browser.topLevelItem(section_index)
            for child_index in range(section.childCount()):
                item = section.child(child_index)
                if item.data(0, Qt.ItemDataRole.UserRole) == navigation:
                    browser.setCurrentItem(item)
                    return

    def _asset_selection_changed(self, *_args) -> None:
        asset = self._selected_library_asset()
        enabled = asset is not None
        self._asset_selection_summary.setText(
            f"Selected asset · {asset['name']}"
            if enabled else "No asset selected · browse or import assets"
        )
        for button in (
            self._btn_asset_apply, self._btn_asset_favorite,
            self._btn_asset_export, self._btn_asset_delete,
        ):
            button.setEnabled(enabled)
        if asset is None:
            self._asset_preview.setText("Select an asset to preview its details.")
            self._asset_thumbnail_preview.clear()
            self._refresh_contextual_properties()
            return
        self._asset_thumbnail_preview.clear()
        if asset["thumbnail"]:
            raw = base64.b64decode(asset["thumbnail"], validate=True)
            pixmap = QPixmap()
            if pixmap.loadFromData(raw, "PNG"):
                self._asset_thumbnail_preview.setPixmap(
                    pixmap.scaled(
                        64, 64, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        self._asset_preview.setText(
            f"{asset['name']} · {asset['type'].replace('_', ' ').title()}"
            + (f" · {asset['category']}" if asset["category"] else "")
            + (" · Favorite" if asset["favorite"] else "")
        )
        self._refresh_contextual_properties()

    def _persist_asset_library(self, document=None) -> None:
        document = validate_asset_library(
            self._asset_library if document is None else document
        )
        self._asset_library_path.parent.mkdir(
            parents=True, exist_ok=True, mode=0o700,
        )
        save_asset_library(self._asset_library_path, document)
        self._asset_library = document
        self._asset_library_error = ""

    def _asset_dialog_start(self, filename: str = "") -> str:
        directory = (
            self._settings.get("atlas_asset_dialog_directory", "")
            if self._settings is not None else ""
        )
        if directory and os.path.isdir(directory):
            return str(Path(directory) / filename) if filename else directory
        return filename

    def _remember_asset_dialog_path(self, path: str) -> None:
        if self._settings is not None:
            self._settings.set("atlas_asset_dialog_directory", str(Path(path).parent))

    def _browse_library_assets(self) -> None:
        from .shared_asset_browser import SharedAssetBrowserDialog

        dialog = SharedAssetBrowserDialog(
            self._settings,
            extensions={
                ".atlas-asset.json", ".atlas-body-layout.json", ".json",
                ".png", ".tif", ".tiff", ".bmp", ".webp", ".jpg", ".jpeg",
            },
            native_filter=(
                "Atlas assets and images (*.atlas-asset.json "
                "*.atlas-body-layout.json *.json *.png *.tif *.tiff *.bmp "
                "*.webp *.jpg *.jpeg);;All files (*)"
            ),
            parent=self,
            tooltip_mgr=self._tooltip_manager,
            location_key="atlas_asset_browser_location",
            catalog_assets=self._asset_library["assets"],
        )
        if not dialog.exec():
            return
        asset = dialog.selected_asset()
        if asset is not None:
            answer = QMessageBox.question(
                self, "Review Atlas asset",
                f"Apply “{asset['name']}” ({asset['type'].replace('_', ' ')}) "
                "to the active Atlas Builder panel?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if self._select_library_asset(asset["id"]):
                self._apply_library_asset()
            else:
                self._set_status("The selected catalog asset is no longer available.")
            return
        paths = dialog.selected_paths()
        if paths:
            for path in paths:
                self._import_library_asset_path(path)

    def _asset_thumbnail(self, image) -> str:
        thumbnail = image.copy()
        try:
            thumbnail.thumbnail((64, 64), Image.Resampling.LANCZOS)
            return _encode_png(thumbnail)
        finally:
            thumbnail.close()

    def _material_asset_settings(self) -> dict:
        settings = self._project_settings()
        settings["material_interior_handles"] = self._preset_interior_handles()
        return validate_material_settings({
            key: settings[key] for key in MATERIAL_PRESET_DEFAULTS
        })

    def _capture_library_asset(self, kind: str) -> tuple[dict, str]:
        if kind in ("material", "fabric"):
            if self._material is None:
                raise ValueError("Load a material texture before saving this asset")
            with io.BytesIO() as buffer:
                self._material.save(buffer, format="PNG")
                data = {
                    "image_png": base64.b64encode(buffer.getvalue()).decode("ascii"),
                    "settings": self._material_asset_settings(),
                }
            return data, self._asset_thumbnail(self._material)
        if kind == "complexion":
            return ({
                "color": list(self._complexion_color),
                "strength": self._complexion_strength.value(),
                "preserve_shading": self._complexion_preserve_shading.isChecked(),
            }, "")
        if kind == "detail":
            index = self._detail_list.currentRow()
            if not 0 <= index < len(self._detail_layers):
                raise ValueError("Select a Details layer to save")
            layer = copy.deepcopy(self._detail_layers[index])
            with _decode(layer) as image:
                thumbnail = self._asset_thumbnail(image)
            return {"layer": layer}, thumbnail
        if kind == "mask":
            index = self._detail_list.currentRow()
            if not 0 <= index < len(self._detail_layers):
                raise ValueError("Select a Details layer with a mask to save")
            layer = self._detail_layers[index]
            if not layer["mask_png"]:
                raise ValueError("The selected Details layer has no mask")
            with _decode(layer) as image:
                with _decode_mask(layer, image.size) as mask:
                    thumbnail = self._asset_thumbnail(mask)
                    data = {
                        "mask_png": _encode_png(mask),
                        "width": mask.width,
                        "height": mask.height,
                    }
            return data, thumbnail
        if kind == "brush":
            return ({
                "mode": self._brush_mode.currentData(),
                "target": self._brush_target.currentData(),
                "size": self._brush_size.value(),
                "hardness": self._brush_hardness.value(),
                "opacity": self._brush_opacity.value(),
                "feather": self._brush_feather.value(),
                "adaptation": {
                    key: control.value()
                    for key, control in self._brush_adaptation.items()
                },
            }, "")
        if kind == "anatomy":
            return {"layout": copy.deepcopy(self._body_layout)}, ""
        raise ValueError("This Atlas asset type cannot be captured from the current panel")

    def _save_current_library_asset(self) -> None:
        if len(self._asset_library["assets"]) >= MAX_ASSETS:
            self._set_status("The offline asset library is full; delete an asset first.")
            return
        kind = self._asset_type.currentData()
        name, accepted = QInputDialog.getText(
            self, "Save Atlas Asset", "Asset name:",
        )
        if not accepted:
            return
        try:
            data, thumbnail = self._capture_library_asset(kind)
            asset = create_asset(
                kind, name, data, category=self._asset_category.text(),
                thumbnail=thumbnail,
            )
            document = copy.deepcopy(self._asset_library)
            document["assets"].append(asset)
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._show_error("Cannot save Atlas asset", error)
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        self._set_status(f"Saved “{asset['name']}” to the offline asset library.")

    def _import_library_asset(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Offline Atlas Asset", self._asset_dialog_start(),
            "Atlas assets and images (*.atlas-asset.json *.atlas-body-layout.json "
            "*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg);;All files (*)",
        )
        if not path:
            return
        self._remember_asset_dialog_path(path)
        self._import_library_asset_path(path)

    def _import_library_asset_path(self, path: str, *, image_kind=None):
        if len(self._asset_library["assets"]) >= MAX_ASSETS:
            self._set_status("The offline asset library is full; delete an asset first.")
            return
        try:
            if path.lower().endswith(".atlas-asset.json"):
                imported = load_asset_export(path)
                asset = create_asset(
                    imported["type"], imported["name"], imported["data"],
                    category=imported["category"],
                    thumbnail=imported["thumbnail"],
                    favorite=imported["favorite"],
                )
            elif path.lower().endswith(".atlas-body-layout.json"):
                document = load_body_layout_template(path)
                with open(path, "rb") as stream:
                    raw = stream.read(32 * 1024 + 1)
                if len(raw) > 32 * 1024:
                    raise ValueError("Body-layout template is too large")
                asset = create_asset(
                    "anatomy", document["name"], {"layout": document},
                    category=self._asset_category.text(),
                )
            else:
                asset = self._import_library_image(path, kind=image_kind)
            document = copy.deepcopy(self._asset_library)
            document["assets"].append(asset)
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._show_error("Cannot import Atlas asset", error)
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        if self._select_library_asset(asset["id"]):
            self._asset_list.scrollToItem(self._asset_list.currentItem())
        self._set_status(
            f"Imported “{asset['name']}” into the offline library; source file unchanged."
        )
        return asset

    def _select_library_asset(self, asset_id: str) -> bool:
        self._asset_search.clear()
        self._asset_type_filter.setCurrentIndex(0)
        self._asset_category_filter.setCurrentIndex(0)
        self._asset_favorites_only.setChecked(False)
        self._refresh_asset_library()
        self._refresh_project_browser()
        for index in range(self._asset_list.count()):
            item = self._asset_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == asset_id:
                self._asset_list.setCurrentItem(item)
                return True
        return False

    def _import_library_image(self, path: str, *, kind=None) -> dict:
        kind = kind or self._asset_type.currentData()
        if kind not in ("material", "fabric", "detail", "mask"):
            raise ValueError(
                "Image imports support Material, Fabric, Details, or Mask assets."
            )
        if kind == "detail":
            layer = import_layer(path)
            with _decode(layer) as image:
                thumbnail = self._asset_thumbnail(image)
            return create_asset(
                kind, Path(path).stem[:80] or "Details",
                {"layer": layer}, category=self._asset_category.text(),
                thumbnail=thumbnail,
            )
        limit = MAX_ATLAS_PIXELS
        with _load_import_image(path, pixel_limit=limit) as source:
            image = (
                source.convert("L") if kind == "mask"
                else source.convert("RGBA")
            )
            try:
                with io.BytesIO() as buffer:
                    image.save(buffer, format="PNG")
                    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                thumbnail = self._asset_thumbnail(image)
                if kind == "mask":
                    data = {
                        "mask_png": encoded,
                        "width": image.width, "height": image.height,
                    }
                else:
                    data = {
                        "image_png": encoded,
                        "settings": self._material_asset_settings(),
                    }
            finally:
                image.close()
        return create_asset(
            kind, Path(path).stem[:80] or kind.title(), data,
            category=self._asset_category.text(), thumbnail=thumbnail,
        )

    def _export_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Atlas Asset",
            self._asset_dialog_start(f"{asset['name']}.atlas-asset.json"),
            "Atlas asset (*.atlas-asset.json);;JSON files (*.json)",
        )
        if not path:
            return
        self._remember_asset_dialog_path(path)
        if not path.lower().endswith(".json"):
            path += ".atlas-asset.json"
        try:
            save_asset_export(path, asset)
        except (OSError, TypeError, ValueError) as error:
            self._show_error("Cannot export Atlas asset", error)
            return
        self._set_status(f"Exported offline asset “{asset['name']}”.")

    def _toggle_library_asset_favorite(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        identity = asset["id"]
        document = copy.deepcopy(self._asset_library)
        updated = next(item for item in document["assets"] if item["id"] == identity)
        updated["favorite"] = not updated["favorite"]
        try:
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._show_error("Cannot update Atlas asset", error)
            return
        self._refresh_asset_library()
        for index in range(self._asset_list.count()):
            item = self._asset_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == identity:
                self._asset_list.setCurrentItem(item)
                break

    def _rename_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        name, accepted = QInputDialog.getText(
            self, "Rename Atlas Asset", "Asset name:", text=asset["name"],
        )
        if not accepted:
            return
        document = copy.deepcopy(self._asset_library)
        updated = next(
            item for item in document["assets"] if item["id"] == asset["id"]
        )
        updated["name"] = name.strip()
        try:
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._set_status(f"Asset rename unavailable: {error}")
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        self._select_library_asset(asset["id"])
        self._set_status(f"Renamed Atlas asset to “{name.strip()}”.")

    def _categorize_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        category, accepted = QInputDialog.getText(
            self, "Organize Atlas Asset", "Category:", text=asset["category"],
        )
        if not accepted:
            return
        document = copy.deepcopy(self._asset_library)
        updated = next(
            item for item in document["assets"] if item["id"] == asset["id"]
        )
        updated["category"] = category.strip()
        try:
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._set_status(f"Asset organization unavailable: {error}")
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        self._select_library_asset(asset["id"])
        self._set_status(f"Organized “{asset['name']}” under “{category.strip()}”.")

    def _duplicate_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        suffix = " copy"
        name = (
            f"{asset['name'][:max(1, MAX_ASSET_NAME - len(suffix))]}{suffix}"
        )
        duplicate = create_asset(
            asset["type"], name, copy.deepcopy(asset["data"]),
            category=asset["category"], thumbnail=asset["thumbnail"],
        )
        document = copy.deepcopy(self._asset_library)
        document["assets"].append(duplicate)
        try:
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._set_status(f"Asset duplication unavailable: {error}")
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        self._select_library_asset(duplicate["id"])
        self._set_status(f"Duplicated Atlas asset as “{duplicate['name']}”.")

    def _delete_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        identity = asset["id"]
        document = copy.deepcopy(self._asset_library)
        document["assets"] = [
            item for item in document["assets"]
            if item["id"] != identity
        ]
        try:
            self._persist_asset_library(document)
        except (OSError, TypeError, ValueError) as error:
            self._show_error("Cannot delete Atlas asset", error)
            return
        self._refresh_asset_library()
        self._refresh_project_browser()
        self._set_status(f"Deleted offline asset “{asset['name']}”.")

    def _apply_library_asset(self) -> None:
        asset = self._selected_library_asset()
        if asset is None:
            return
        data = asset["data"]
        kind = asset["type"]
        try:
            if kind in ("material", "fabric"):
                encoded = data.get("image_png")
                raw = base64.b64decode(encoded, validate=True)
                with Image.open(io.BytesIO(raw)) as source:
                    if (source.width < 1 or source.height < 1
                            or source.width * source.height > MAX_ATLAS_PIXELS
                            or getattr(source, "n_frames", 1) != 1):
                        raise ValueError("Asset material image exceeds its size limit")
                    source.load()
                    material = source.convert("RGBA")
                if self._material is not None:
                    self._material.close()
                self._material = material
                self._material_name.setText(
                    f"{asset['name']} · {material.width} × {material.height}"
                )
                self._btn_workspace_material.setEnabled(
                    self._workspace_atlas_id is not None
                )
                self._refresh_clothing_guides()
                settings = validate_material_settings(data.get("settings", {}))
                preset = {"name": asset["name"], "settings": settings}
                self._material_presets.append(preset)
                try:
                    self._refresh_material_preset_list()
                    self._material_preset_combo.setCurrentIndex(
                        self._material_preset_combo.count() - 1
                    )
                    self._apply_material_preset()
                finally:
                    self._material_presets.remove(preset)
                    self._refresh_material_preset_list()
                self._inspector.setCurrentIndex(1)
                self._update_material_action_state()
                self._refresh_project_browser()
                if self._material_targets_available():
                    self._preview_material_from_toolbar()
                    self._set_status(
                        "Material asset preview active; Apply commits an undoable edit."
                    )
                else:
                    self._set_status(
                        "Material loaded. Select an unlocked region to preview or apply."
                    )
                return
            elif kind == "complexion":
                values = data
                color = values.get("color")
                if (type(color) is not list or len(color) != 3
                        or any(type(channel) is not int or not 0 <= channel <= 255
                               for channel in color)
                        or type(values.get("strength")) is not int
                        or not 0 <= values["strength"] <= 100
                        or type(values.get("preserve_shading")) is not bool):
                    raise ValueError("Invalid complexion asset")
                self._complexion_strength.setValue(values["strength"])
                self._complexion_preserve_shading.setChecked(
                    values["preserve_shading"]
                )
                self._set_complexion_color(color)
                self._inspector.setCurrentIndex(self._character_skin_tab_index)
            elif kind == "detail":
                layer = copy.deepcopy(data.get("layer"))
                validate_layers(self._detail_layers + [layer])
                layer["name"] = asset["name"][:256]
                self._detail_layers.append(layer)
                self._detail_commit(
                    len(self._detail_layers) - 1,
                    f"Added reusable Details asset “{asset['name']}”.",
                )
            elif kind == "mask":
                index = self._detail_list.currentRow()
                if not 0 <= index < len(self._detail_layers):
                    raise ValueError("Select a Details layer before applying a mask")
                raw = base64.b64decode(data.get("mask_png"), validate=True)
                with Image.open(io.BytesIO(raw)) as source:
                    if (source.width < 1 or source.height < 1
                            or source.width * source.height > MAX_ATLAS_PIXELS
                            or getattr(source, "n_frames", 1) != 1):
                        raise ValueError("Asset mask exceeds its size limit")
                    source.load()
                    with ImageOps.grayscale(source) as mask:
                        with _decode(self._detail_layers[index]) as detail:
                            normalized = mask.resize(
                                detail.size, Image.Resampling.LANCZOS,
                            )
                try:
                    layers = copy.deepcopy(self._detail_layers)
                    layers[index]["mask_png"] = _encode_png(normalized)
                    validate_layers(layers)
                finally:
                    normalized.close()
                self._detail_layers = layers
                self._detail_commit(index, f"Applied reusable mask “{asset['name']}”.")
            elif kind == "brush":
                mode = data.get("mode")
                if mode not in ("clone", "heal", "seam", "stamp"):
                    raise ValueError("Invalid brush asset mode")
                numeric = (
                    ("size", self._brush_size, 1, 512),
                    ("hardness", self._brush_hardness, 0, 100),
                    ("opacity", self._brush_opacity, 0, 100),
                    ("feather", self._brush_feather, 0, 128),
                )
                for key, control, minimum, maximum in numeric:
                    value = data.get(key)
                    if (type(value) is not int or not minimum <= value <= maximum):
                        raise ValueError(f"Invalid brush asset {key}")
                adaptation = data.get("adaptation")
                if (type(adaptation) is not dict
                        or set(adaptation) != set(self._brush_adaptation)
                        or any(type(value) is not int or not 0 <= value <= 100
                               for value in adaptation.values())):
                    raise ValueError("Invalid brush asset adaptation")
                self._brush_mode.setCurrentIndex(self._brush_mode.findData(mode))
                target = data.get("target", "atlas")
                if target not in ("atlas", "details"):
                    raise ValueError("Invalid brush asset target")
                self._brush_target.setCurrentIndex(
                    self._brush_target.findData(target)
                )
                for key, control, _minimum, _maximum in numeric:
                    control.setValue(data[key])
                for key, value in adaptation.items():
                    self._brush_adaptation[key].setValue(value)
                self._inspector.setCurrentIndex(self._brush_tab_index)
            elif kind == "anatomy":
                self._body_layout = validate_body_layout(data.get("layout"))
                self._refresh_body_layout(
                    0 if self._body_layout["landmarks"] else -1
                )
                self._schedule_autosave()
                self._inspector.setCurrentIndex(self._character_skin_tab_index)
            else:
                raise ValueError("Unsupported Atlas asset type")
        except (Image.DecompressionBombError, OSError, TypeError, ValueError) as error:
            self._show_error("Cannot use Atlas asset", error)
            return
        self._set_status(f"Loaded reusable asset “{asset['name']}”.")

    def _build_character_skin_panel(self) -> QWidget:
        page, layout = self._page(
            "Create and preview a complexion tone on selected region masks while "
            "preserving the original luminance, folds, highlights, alpha, UVs, "
            "locked regions and source image. For cross-atlas reference matching, "
            "reuse workspace source/target selection and its shared undo history."
        )
        self._complexion_color_button = QPushButton(
            f"Complexion tone · #{self._complexion_color[0]:02X}"
            f"{self._complexion_color[1]:02X}{self._complexion_color[2]:02X}"
        )
        self._complexion_color_button.setAccessibleName(
            "Choose complexion base tone"
        )
        self._complexion_color_button.clicked.connect(
            self._choose_complexion_color
        )
        layout.addWidget(self._complexion_color_button)
        sample_row = QHBoxLayout()
        self._btn_skin_sample_region = self._button(
            "Sample selected region", self._sample_complexion_region, sample_row,
        )
        self._btn_skin_sample_image = self._button(
            "Sample reference image…", self._sample_complexion_image, sample_row,
        )
        layout.addLayout(sample_row)
        preset_group = QGroupBox("Complexion presets")
        preset_layout = QVBoxLayout(preset_group)
        self._skin_preset_combo = QComboBox()
        self._skin_preset_combo.setAccessibleName("Complexion preset")
        preset_layout.addWidget(self._skin_preset_combo)
        preset_row = QHBoxLayout()
        self._btn_skin_save_preset = self._button(
            "Save…", self._save_complexion_preset, preset_row,
        )
        self._btn_skin_apply_preset = self._button(
            "Use", self._apply_complexion_preset, preset_row,
        )
        self._btn_skin_delete_preset = self._button(
            "Delete", self._delete_complexion_preset, preset_row,
        )
        preset_layout.addLayout(preset_row)
        layout.addWidget(preset_group)
        self._refresh_complexion_presets()
        self._complexion_scope = QComboBox()
        self._complexion_scope.addItem("Selected region", "selected")
        self._complexion_scope.addItem("All unlocked regions", "all")
        self._complexion_scope.setAccessibleName(
            "Complexion region scope"
        )
        self._complexion_strength = QSpinBox()
        self._complexion_strength.setRange(0, 100)
        self._complexion_strength.setValue(100)
        self._complexion_strength.setSuffix(" %")
        self._complexion_strength.setAccessibleName(
            "Complexion tint strength"
        )
        self._complexion_preserve_shading = QCheckBox(
            "Preserve source shading and highlights"
        )
        self._complexion_preserve_shading.setChecked(True)
        self._complexion_preserve_shading.setAccessibleName(
            "Preserve complexion shading"
        )
        form = QFormLayout()
        form.addRow("Apply to", self._complexion_scope)
        form.addRow("Tone strength", self._complexion_strength)
        form.addRow("", self._complexion_preserve_shading)
        layout.addLayout(form)
        self._complexion_preview = QCheckBox("Preview complexion on the canvas")
        self._complexion_preview.setChecked(True)
        self._complexion_preview.setAccessibleName("Preview complexion tone")
        layout.addWidget(self._complexion_preview)
        self._btn_apply_complexion = self._button(
            "Apply complexion to atlas", self._apply_complexion, layout,
        )
        self._btn_workspace_skin_match = self._button(
            "Match from workspace reference region…",
            self._match_workspace_complexion, layout,
        )
        self._btn_workspace_skin_match.setAccessibleName(
            "Match complexion from a linked workspace reference region"
        )
        body_group = QGroupBox("Anatomical landmarks & body layouts")
        body_layout = QVBoxLayout(body_group)
        body_hint = QLabel(
            "Landmarks are editable normalized points within the selected region's "
            "bounds; starter layouts are guides, not anatomy detection. Save and "
            "load templates offline, then place an un-conformed Details layer at "
            "the selected landmark before using mesh conformation if needed."
        )
        body_hint.setWordWrap(True)
        body_layout.addWidget(body_hint)
        self._body_layout_kind = QComboBox()
        self._body_layout_kind.addItem("Realistic human", "realistic")
        self._body_layout_kind.addItem("Stylized character", "stylized")
        self._body_layout_kind.addItem("Nonhuman character", "nonhuman")
        self._body_layout_kind.addItem("Custom layout", "custom")
        self._body_layout_kind.setAccessibleName("Anatomical body-layout template kind")
        body_layout.addWidget(self._body_layout_kind)
        body_layout_row = QHBoxLayout()
        self._body_layout_name = QLineEdit(self._body_layout["name"])
        self._body_layout_name.setAccessibleName("Anatomical body-layout template name")
        body_layout_row.addWidget(self._body_layout_name, 1)
        self._btn_apply_body_starter = self._button(
            "Use starter", self._apply_body_layout_starter, body_layout_row,
        )
        self._btn_suggest_body_layout = self._button(
            "Suggest for region…", self._suggest_body_layout_for_region,
            body_layout_row,
        )
        self._btn_suggest_body_layout.setAccessibleName(
            "Preview and apply template landmarks for the selected region"
        )
        body_layout.addLayout(body_layout_row)
        self._body_landmark_list = QListWidget()
        self._body_landmark_list.setAccessibleName("Editable anatomical landmarks")
        self._body_landmark_list.currentRowChanged.connect(
            self._body_landmark_selection_changed
        )
        body_layout.addWidget(self._body_landmark_list)
        landmark_form = QFormLayout()
        self._body_landmark_name = QLineEdit()
        self._body_landmark_name.setAccessibleName("Anatomical landmark name")
        self._body_landmark_x = QDoubleSpinBox()
        self._body_landmark_y = QDoubleSpinBox()
        for axis, control in (("X", self._body_landmark_x),
                              ("Y", self._body_landmark_y)):
            control.setRange(0, 100)
            control.setDecimals(2)
            control.setSuffix(" %")
            control.setAccessibleName(f"Anatomical landmark {axis} position")
        landmark_form.addRow("Landmark", self._body_landmark_name)
        landmark_form.addRow("Region-relative X", self._body_landmark_x)
        landmark_form.addRow("Region-relative Y", self._body_landmark_y)
        body_layout.addLayout(landmark_form)
        landmark_buttons = QHBoxLayout()
        self._btn_add_body_landmark = self._button(
            "Add", self._add_body_landmark, landmark_buttons,
        )
        self._btn_remove_body_landmark = self._button(
            "Remove", self._remove_body_landmark, landmark_buttons,
        )
        body_layout.addLayout(landmark_buttons)
        template_buttons = QHBoxLayout()
        self._btn_save_body_layout = self._button(
            "Save template…", self._save_body_layout_dialog, template_buttons,
        )
        self._btn_load_body_layout = self._button(
            "Load template…", self._load_body_layout_dialog, template_buttons,
        )
        body_layout.addLayout(template_buttons)
        self._btn_place_detail_at_landmark = self._button(
            "Place selected Details at landmark",
            self._place_detail_at_landmark, body_layout,
        )
        layout.addWidget(body_group)
        self._refresh_body_layout()
        hint = QLabel(
            "Reference matching opens the existing workspace texture transfer: "
            "choose a reference region and checked/link-connected target regions. "
            "Mapping, preview, protection and durable workspace undo are reused."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        for control in (
            self._complexion_scope, self._complexion_strength,
            self._complexion_preserve_shading,
        ):
            if isinstance(control, QComboBox):
                control.currentIndexChanged.connect(self._complexion_controls_changed)
            elif isinstance(control, QSpinBox):
                control.valueChanged.connect(self._complexion_controls_changed)
            else:
                control.toggled.connect(self._complexion_controls_changed)
        self._complexion_preview.toggled.connect(
            self._complexion_preview_toggled
        )
        self._body_layout_name.textEdited.connect(self._body_layout_edited)
        self._body_landmark_name.textEdited.connect(self._body_landmark_edited)
        self._body_landmark_x.valueChanged.connect(self._body_landmark_edited)
        self._body_landmark_y.valueChanged.connect(self._body_landmark_edited)
        return page

    def _refresh_body_layout(self, selected: int = -1) -> None:
        self._body_layout_updating = True
        try:
            self._body_layout_name.setText(self._body_layout["name"])
            kind_index = self._body_layout_kind.findData(self._body_layout["kind"])
            self._body_layout_kind.setCurrentIndex(
                kind_index if kind_index >= 0 else 0
            )
            self._body_landmark_list.blockSignals(True)
            self._body_landmark_list.clear()
            for landmark in self._body_layout["landmarks"]:
                self._body_landmark_list.addItem(
                    f"{landmark['name']}  ·  {landmark['x']:.1%}, {landmark['y']:.1%}"
                )
            selected = (
                selected if 0 <= selected < len(self._body_layout["landmarks"])
                else -1
            )
            self._body_landmark_list.setCurrentRow(selected)
            self._body_landmark_list.blockSignals(False)
        finally:
            self._body_layout_updating = False
        self._body_landmark_selection_changed(selected)

    def _body_landmark_selection_changed(self, index: int) -> None:
        selected = 0 <= index < len(self._body_layout["landmarks"])
        self._body_layout_updating = True
        try:
            self._body_landmark_name.setEnabled(selected)
            self._body_landmark_x.setEnabled(selected)
            self._body_landmark_y.setEnabled(selected)
            self._btn_remove_body_landmark.setEnabled(selected)
            if selected:
                landmark = self._body_layout["landmarks"][index]
                self._body_landmark_name.setText(landmark["name"])
                self._body_landmark_x.setValue(landmark["x"] * 100)
                self._body_landmark_y.setValue(landmark["y"] * 100)
            else:
                self._body_landmark_name.clear()
                self._body_landmark_x.setValue(50)
                self._body_landmark_y.setValue(50)
        finally:
            self._body_layout_updating = False

    def _body_layout_edited(self, *_args) -> None:
        if self._body_layout_updating:
            return
        document = copy.deepcopy(self._body_layout)
        document["name"] = self._body_layout_name.text()
        try:
            document = validate_body_layout(document)
        except ValueError as error:
            self._set_status(str(error))
            return
        self._body_layout = document
        self._schedule_autosave()

    def _body_landmark_edited(self, *_args) -> None:
        if self._body_layout_updating:
            return
        index = self._body_landmark_list.currentRow()
        if not 0 <= index < len(self._body_layout["landmarks"]):
            return
        document = copy.deepcopy(self._body_layout)
        document["landmarks"][index] = {
            "name": self._body_landmark_name.text(),
            "x": self._body_landmark_x.value() / 100,
            "y": self._body_landmark_y.value() / 100,
        }
        try:
            document = validate_body_layout(document)
        except ValueError as error:
            self._set_status(str(error))
            return
        self._body_layout = document
        self._refresh_body_layout(index)
        self._schedule_autosave()

    def _apply_body_layout_starter(self) -> None:
        kind = self._body_layout_kind.currentData()
        if kind == "custom":
            self._set_status("Choose a built-in body-layout style first.")
            return
        self._body_layout = default_body_layout(kind)
        self._refresh_body_layout(0 if self._body_layout["landmarks"] else -1)
        self._schedule_autosave()
        self._set_status(
            f"Loaded editable {self._body_layout['name']} landmark starter. "
            "Coordinates are relative to the selected region bounds."
        )

    def _suggest_body_layout_for_region(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            self._set_status("Select an atlas region before requesting a layout suggestion.")
            return
        region = self._regions[self._selected]
        if region.get("locked", False):
            self._set_status("Unlock the selected region before changing its layout.")
            return
        kind = self._body_layout_kind.currentData()
        if kind not in ("realistic", "stylized", "nonhuman"):
            self._set_status("Choose a built-in body-layout style for a suggestion.")
            return

        suggestion = default_body_layout(kind)
        projected = []
        for landmark in suggestion["landmarks"]:
            x = region["x"] + round(
                landmark["x"] * max(0, region["width"] - 1)
            )
            y = region["y"] + round(
                landmark["y"] * max(0, region["height"] - 1)
            )
            projected.append(f"{landmark['name']}: ({x}, {y})")

        confirmation = QMessageBox(self)
        confirmation.setIcon(QMessageBox.Icon.Question)
        confirmation.setWindowTitle("Review Landmark Layout Suggestion")
        confirmation.setText(
            f"Project the {suggestion['name']} template onto "
            f"“{region.get('name', 'Region')}”?"
        )
        confirmation.setInformativeText(
            "Review the projected atlas coordinates before replacing the current "
            "editable landmark list. This is a region-relative template, not "
            "image-based anatomy detection."
        )
        confirmation.setDetailedText(
            f"Selected region bounds: ({region['x']}, {region['y']}) · "
            f"{region['width']} × {region['height']} px\n\n"
            + "\n".join(projected)
        )
        confirmation.setStandardButtons(
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel
        )
        confirmation.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if confirmation.exec() != QMessageBox.StandardButton.Apply:
            return

        self._body_layout = suggestion
        self._refresh_body_layout(0 if suggestion["landmarks"] else -1)
        self._schedule_autosave()
        self._set_status(
            f"Applied the {suggestion['name']} template to the selected region. "
            "Review and edit each suggested landmark."
        )

    def _add_body_landmark(self) -> None:
        landmarks = self._body_layout["landmarks"]
        if len(landmarks) >= 32:
            self._set_status("A body layout can contain at most 32 landmarks.")
            return
        used = {item["name"].casefold() for item in landmarks}
        number = len(landmarks) + 1
        name = f"Landmark {number}"
        while name.casefold() in used:
            number += 1
            name = f"Landmark {number}"
        document = copy.deepcopy(self._body_layout)
        document["kind"] = "custom"
        document["landmarks"].append({"name": name, "x": 0.5, "y": 0.5})
        self._body_layout = validate_body_layout(document)
        index = len(self._body_layout["landmarks"]) - 1
        self._refresh_body_layout(index)
        self._schedule_autosave()

    def _remove_body_landmark(self) -> None:
        index = self._body_landmark_list.currentRow()
        if not 0 <= index < len(self._body_layout["landmarks"]):
            return
        document = copy.deepcopy(self._body_layout)
        document["landmarks"].pop(index)
        self._body_layout = validate_body_layout(document)
        self._refresh_body_layout(min(index, len(document["landmarks"]) - 1))
        self._schedule_autosave()

    def _save_body_layout_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Anatomical Body Layout", "",
            "Atlas body-layout templates (*.atlas-body-layout.json)",
        )
        if not path:
            return
        if not path.endswith(".atlas-body-layout.json"):
            path += ".atlas-body-layout.json"
        try:
            save_body_layout_template(path, self._body_layout)
        except Exception as error:
            self._show_error("Cannot save body-layout template", error)
            return
        self._set_status("Saved reusable body-layout template for offline use.")

    def _load_body_layout_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Anatomical Body Layout", "",
            "Atlas body-layout templates (*.atlas-body-layout.json);;JSON files (*.json)",
        )
        if not path:
            return
        try:
            document = load_body_layout_template(path)
        except Exception as error:
            self._show_error("Cannot load body-layout template", error)
            return
        self._body_layout = document
        self._refresh_body_layout(0 if document["landmarks"] else -1)
        self._schedule_autosave()
        self._set_status(
            f"Loaded {document['name']} with {len(document['landmarks'])} editable landmarks."
        )

    def _place_detail_at_landmark(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            self._set_status("Select the body region that uses this landmark layout.")
            return
        layer_index = self._detail_list.currentRow()
        landmark_index = self._body_landmark_list.currentRow()
        if (not 0 <= layer_index < len(self._detail_layers)
                or not 0 <= landmark_index < len(self._body_layout["landmarks"])):
            self._set_status("Select both a Details layer and an anatomical landmark.")
            return
        layer = self._detail_layers[layer_index]
        region = self._regions[self._selected]
        landmark = self._body_layout["landmarks"][landmark_index]
        center_x = region["x"] + round(landmark["x"] * max(0, region["width"] - 1))
        center_y = region["y"] + round(landmark["y"] * max(0, region["height"] - 1))
        uv = None
        conform = layer["conform"]
        if conform is not None:
            if conform["region_index"] != self._selected:
                self._set_status(
                    "Select the region associated with this conformed Details layer."
                )
                return
            try:
                uv = map_atlas_points_to_uv(
                    [(center_x, center_y)], layer, self._regions,
                )[0]
            except (IndexError, KeyError, ValueError) as error:
                self._set_status(
                    f"Cannot place at this landmark on the saved mesh: {error}"
                )
                return
        with _decode(layer) as image:
            width, height = _transformed_size(image.size, layer)
        angle = math.radians(layer["rotation"])
        bounds_width = math.ceil(
            abs(width * math.cos(angle)) + abs(height * math.sin(angle)) - 1e-10
        )
        bounds_height = math.ceil(
            abs(height * math.cos(angle)) + abs(width * math.sin(angle)) - 1e-10
        )
        updated = copy.deepcopy(self._detail_layers)
        if uv is None:
            updated[layer_index]["x"] = round(center_x - bounds_width / 2)
            updated[layer_index]["y"] = round(center_y - bounds_height / 2)
        else:
            updated[layer_index]["x"] = round(
                region["x"] + uv[0] * max(0, region["width"] - 1)
                - (bounds_width - 1) / 2
            )
            updated[layer_index]["y"] = round(
                region["y"] + uv[1] * max(0, region["height"] - 1)
                - (bounds_height - 1) / 2
            )
        try:
            validate_layers(updated)
        except ValueError as error:
            self._set_status(str(error))
            return
        self._detail_layers = updated
        self._detail_commit(
            layer_index,
            f"Placed selected Details at {landmark['name']} in the selected region.",
        )

    def _choose_complexion_color(self) -> None:
        chosen = QColorDialog.getColor(
            QColor(*self._complexion_color), self, "Choose Complexion Tone",
        )
        if not chosen.isValid():
            return
        self._set_complexion_color((chosen.red(), chosen.green(), chosen.blue()))

    def _set_complexion_color(self, color) -> None:
        self._complexion_color = tuple(color)
        red, green, blue = self._complexion_color
        self._complexion_color_button.setText(
            f"Complexion tone · #{red:02X}{green:02X}{blue:02X}"
        )
        self._complexion_controls_changed()
        self._schedule_autosave()

    def _sample_complexion_region(self) -> None:
        if (self._working_image is None or not 0 <= self._selected < len(self._regions)
                or self._regions[self._selected].get("locked", False)):
            self._set_status("Select an unlocked atlas region to sample its tone.")
            return
        region = self._regions[self._selected]
        x, y = region["x"], region["y"]
        width, height = region["width"], region["height"]
        if width * height > MAX_COMPLEXION_PIXELS:
            self._set_status("Reference region exceeds the complexion pixel limit.")
            return
        try:
            with self._working_image.crop((x, y, x + width, y + height)) as image:
                shape = _region_shape_mask((width, height), region)
                if shape is None:
                    shape = Image.new("L", (width, height), 255)
                try:
                    with build_locked_region_mask(
                            self._working_image.size, self._regions) as locked:
                        with locked.crop((x, y, x + width, y + height)) as local_locked:
                            with ImageChops.invert(local_locked) as unprotected:
                                with ImageChops.multiply(shape, unprotected) as allowed:
                                    color = sample_complexion_color(image, allowed)
                finally:
                    shape.close()
            self._set_complexion_color(color)
            self._set_status("Sampled the selected unprotected region's visible colors.")
        except Exception as error:
            self._show_error("Cannot sample complexion region", error)

    def _sample_complexion_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Sample Complexion Reference Image", "",
            "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp);;All files (*)",
        )
        if not path:
            return
        try:
            with Image.open(path) as image:
                color = sample_complexion_color(image)
            self._set_complexion_color(color)
            self._set_status(
                "Sampled the reference image's visible colors; source files were not changed."
            )
        except Exception as error:
            self._show_error("Cannot sample complexion reference", error)

    def _refresh_complexion_presets(self) -> None:
        self._skin_preset_combo.clear()
        for preset in self._complexion_presets:
            self._skin_preset_combo.addItem(preset["name"], preset)
        available = bool(self._complexion_presets)
        self._btn_skin_apply_preset.setEnabled(available)
        self._btn_skin_delete_preset.setEnabled(available)

    def _save_complexion_preset(self) -> None:
        name, accepted = QInputDialog.getText(self, "Save Complexion Preset", "Preset name:")
        if not accepted:
            return
        name = name.strip()
        if not name or len(name) > MAX_PRESET_NAME_LENGTH:
            self._show_error("Invalid complexion preset name", "Choose a non-empty name of at most 80 characters.")
            return
        if any(item["name"].casefold() == name.casefold()
               for item in self._complexion_presets):
            self._show_error("Complexion preset already exists", name)
            return
        if len(self._complexion_presets) >= MAX_MATERIAL_PRESETS:
            self._show_error("Complexion preset limit reached", "Delete a preset before saving another.")
            return
        self._complexion_presets.append({
            "name": name, "color": list(self._complexion_color),
            "strength": self._complexion_strength.value(),
            "preserve_shading": self._complexion_preserve_shading.isChecked(),
        })
        save_complexion_presets(self._settings, self._complexion_presets)
        self._refresh_complexion_presets()
        self._skin_preset_combo.setCurrentIndex(self._skin_preset_combo.findText(name))
        self._set_status(f"Saved complexion preset “{name}”.")

    def _apply_complexion_preset(self) -> None:
        preset = self._skin_preset_combo.currentData()
        if type(preset) is not dict:
            return
        self._complexion_strength.setValue(preset["strength"])
        self._complexion_preserve_shading.setChecked(preset["preserve_shading"])
        self._set_complexion_color(preset["color"])
        self._set_status("Loaded complexion preset controls; apply to edit the atlas.")

    def _delete_complexion_preset(self) -> None:
        index = self._skin_preset_combo.currentIndex()
        if not 0 <= index < len(self._complexion_presets):
            return
        name = self._complexion_presets[index]["name"]
        if QMessageBox.question(
                self, "Delete Complexion Preset", f"Delete preset “{name}”?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self._complexion_presets.pop(index)
        save_complexion_presets(self._settings, self._complexion_presets)
        self._refresh_complexion_presets()
        self._set_status(f"Deleted complexion preset “{name}”.")

    def _complexion_region_indices(self) -> list[int]:
        if self._complexion_scope.currentData() == "selected":
            if (not 0 <= self._selected < len(self._regions)
                    or self._regions[self._selected].get("locked", False)):
                raise ValueError("Select an unlocked region before editing complexion.")
            return [self._selected]
        return [
            index for index, region in enumerate(self._regions)
            if not region.get("locked", False)
        ]

    def _render_complexion(self) -> Image.Image:
        if self._working_image is None:
            raise ValueError("Open an atlas before editing complexion.")
        indices = self._complexion_region_indices()
        if not indices:
            raise ValueError("There are no unlocked atlas regions to edit.")
        return apply_complexion_tone(
            self._working_image,
            self._regions,
            indices,
            self._complexion_color,
            strength=self._complexion_strength.value(),
            preserve_shading=self._complexion_preserve_shading.isChecked(),
        )

    def _complexion_controls_changed(self, *_args) -> None:
        self._schedule_autosave()
        if (self._complexion_preview.isChecked()
                and self._inspector.currentIndex() == self._character_skin_tab_index):
            self._show_complexion_preview()

    def _complexion_preview_toggled(self, enabled: bool) -> None:
        if enabled:
            if self._inspector.currentIndex() == self._character_skin_tab_index:
                self._show_complexion_preview()
        elif self._preview_kind == "complexion":
            self._restore_atlas_view()

    def _show_complexion_preview(self) -> bool:
        if (self._working_image is None
                or self._inspector.currentIndex() != self._character_skin_tab_index
                or not self._complexion_preview.isChecked()):
            return False
        preview = None
        composite = None
        try:
            preview = self._render_complexion()
            composite = _render_atlas(preview, self._regions, self._detail_layers, self._shading_layers)
            if self._preview_image is not None:
                self._preview_image.close()
            self._preview_image = composite
            composite = None
            self._preview_kind = "complexion"
            self._canvas.set_image(
                self._preview_image, self._regions, self._selected,
                candidate_preview=False, preserve_view=True,
            )
            self._set_status(
                "Complexion preview is non-destructive; Apply records one undo step."
            )
            return True
        except Exception as error:
            self._set_status(f"Complexion preview unavailable: {error}")
            return False
        finally:
            if preview is not None:
                preview.close()
            if composite is not None:
                composite.close()

    def _apply_complexion(self) -> None:
        if self._working_image is None:
            self._set_status("Open an atlas before editing complexion.")
            return
        if self._complexion_strength.value() == 0:
            self._set_status("Complexion strength is 0%; no atlas pixels were changed.")
            return
        output = None
        try:
            output = self._render_complexion()
            self._restore_atlas_view()
            previous = self._working_image
            self._working_image = output
            output = None
            previous.close()
            self._after_image_change(
                "Applied complexion tone; source shading, alpha, UV placement, "
                "and protected regions were preserved."
            )
            if self._complexion_preview.isChecked():
                self._show_complexion_preview()
        except Exception as error:
            self._show_error("Cannot apply complexion tone", error)
        finally:
            if output is not None:
                output.close()

    def _match_workspace_complexion(self) -> None:
        previous = self._material_shading.isChecked()
        previous_opacity = self._material_opacity.value()
        self._material_shading.setChecked(True)
        self._material_opacity.setValue(100)
        try:
            self._apply_material_to_workspace_dialog(prefer_workspace_source=True)
        finally:
            self._material_shading.setChecked(previous)
            self._material_opacity.setValue(previous_opacity)

    def _set_brush_source(self, x: float, y: float) -> None:
        if self._working_image is None:
            self._set_status("Open an atlas before choosing a brush source.")
            return
        source = (
            min(max(round(x), 0), self._working_image.width - 1),
            min(max(round(y), 0), self._working_image.height - 1),
        )
        if self._brush_target.currentData() == "details":
            index = self._detail_list.currentRow()
            if not 0 <= index < len(self._detail_layers):
                self._set_status("Select a Details layer before choosing its brush source.")
                return
            layer = self._detail_layers[index]
            try:
                local = map_atlas_points_to_detail(
                    [source], layer, self._regions,
                )[0]
                px, py = round(local[0]), round(local[1])
                with _decode(layer) as image, _decode_mask(
                        layer, image.size) as mask:
                    alpha = image.getchannel("A")
                    try:
                        visible = (
                            0 <= px < image.width and 0 <= py < image.height
                            and alpha.getpixel((px, py)) > 0
                            and mask.getpixel((px, py)) > 0
                        )
                    finally:
                        alpha.close()
                    if not visible:
                        self._set_status(
                            "Choose a visible, unmasked pixel on the selected Details layer."
                        )
                        return
            except Exception as error:
                self._show_error("Cannot choose Details brush source", error)
                return
            self._brush_source_point = source
            self._brush_source_detail_index = index
            self._brush_source_label.setText(
                f"Details source: ({source[0]}, {source[1]})"
            )
            self._btn_clear_brush_source.setEnabled(True)
            self._set_status(
                f"Details brush source set to ({source[0]}, {source[1]}). Paint on the canvas."
            )
            return
        protected = build_locked_region_mask(
            self._working_image.size, self._regions
        )
        try:
            if protected.getpixel(source):
                self._set_status("Choose an unlocked pixel as the brush source.")
                return
        finally:
            protected.close()
        self._brush_source_point = source
        self._brush_source_detail_index = None
        self._brush_source_label.setText(f"Source: ({source[0]}, {source[1]})")
        self._btn_clear_brush_source.setEnabled(True)
        self._set_status(
            f"Brush source set to ({source[0]}, {source[1]}). Paint on the canvas."
        )

    def _clear_brush_source(self) -> None:
        self._brush_source_point = None
        self._brush_source_detail_index = None
        self._brush_source_label.setText("Source: not set (Alt-click the canvas)")
        self._btn_clear_brush_source.setEnabled(False)

    def _brush_allowed_mask(self) -> Image.Image | None:
        if self._working_image is None:
            return None
        if not self._regions:
            return None
        width, height = self._working_image.size
        allowed = Image.new("L", (width, height), 0)
        try:
            selected = (
                [self._regions[self._selected]]
                if 0 <= self._selected < len(self._regions) else self._regions
            )
            for region in selected:
                if region.get("locked", False):
                    continue
                x, y = int(region["x"]), int(region["y"])
                region_width, region_height = int(region["width"]), int(region["height"])
                if region_width <= 0 or region_height <= 0:
                    continue
                shape = _region_shape_mask((region_width, region_height), region)
                if shape is None:
                    shape = Image.new("L", (region_width, region_height), 255)
                try:
                    allowed.paste(shape, (x, y))
                finally:
                    shape.close()
            protected = build_locked_region_mask(self._working_image.size, self._regions)
            try:
                unprotected = ImageChops.invert(protected)
                try:
                    combined = ImageChops.multiply(allowed, unprotected)
                finally:
                    unprotected.close()
            finally:
                protected.close()
            allowed.close()
            return combined
        except Exception:
            allowed.close()
            raise

    def _apply_brush_stroke(self, points) -> None:
        if self._working_image is None or not points:
            return
        if (self._inspector.currentIndex() == self._shading_tab_index
                and self._depth_paint.isChecked()):
            self._shading_paint_depth(points)
            return
        if self._brush_target.currentData() == "details":
            self._apply_detail_brush_stroke(points)
            return
        if self._brush_source_point is None:
            self._set_status("Alt-click an unlocked atlas area to set the brush source.")
            return
        first_x, first_y = round(points[0][0]), round(points[0][1])
        source_x, source_y = self._brush_source_point
        permitted = None
        painted = None
        try:
            permitted = self._brush_allowed_mask()
            painted = paint_texture_brush(
                self._working_image,
                [(round(x), round(y)) for x, y in points],
                mode=self._brush_mode.currentData(),
                source_offset=(source_x - first_x, source_y - first_y),
                size=self._brush_size.value(),
                hardness=self._brush_hardness.value(),
                opacity=self._brush_opacity.value(),
                feather=self._brush_feather.value(),
                permitted_mask=permitted,
                adaptive={
                    key: control.value()
                    for key, control in self._brush_adaptation.items()
                },
            )
            difference = ImageChops.difference(painted, self._working_image)
            try:
                rgb_difference = difference.convert("RGB")
                try:
                    changed = rgb_difference.getbbox() is not None
                finally:
                    rgb_difference.close()
            finally:
                difference.close()
            if not changed:
                painted.close()
                return
            previous = self._working_image
            self._working_image = painted
            painted = None
            previous.close()
            mode = self._brush_mode.currentText().lower()
            self._after_image_change(f"Applied {mode} brush stroke.")
        except Exception as error:
            self._show_error("Cannot apply atlas brush stroke", error)
        finally:
            if permitted is not None:
                permitted.close()
            if painted is not None:
                painted.close()

    def _apply_detail_brush_stroke(self, points) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers):
            self._set_status("Select a Details layer before painting.")
            return
        layer = self._detail_layers[index]
        if self._brush_source_point is None:
            self._set_status("Alt-click a visible Details pixel to set the brush source.")
            return
        if self._brush_source_detail_index != index:
            self._clear_brush_source()
            self._set_status(
                "Details brush source was cleared after changing layers; choose it again."
            )
            return
        image = permitted = painted = difference = rgb_difference = None
        try:
            mapped_points = map_atlas_points_to_detail(
                points, layer, self._regions,
            )
            mapped_source = map_atlas_points_to_detail(
                [self._brush_source_point], layer, self._regions,
            )[0]
            source_offset = (
                round(mapped_source[0] - mapped_points[0][0]),
                round(mapped_source[1] - mapped_points[0][1]),
            )
            image = _decode(layer)
            mask = _decode_mask(layer, image.size)
            try:
                alpha = image.getchannel("A")
                try:
                    permitted = ImageChops.multiply(mask, alpha)
                finally:
                    alpha.close()
            finally:
                mask.close()
            source_x, source_y = map(
                round, mapped_source,
            )
            alpha = image.getchannel("A")
            try:
                source_is_paintable = (
                    0 <= source_x < image.width and 0 <= source_y < image.height
                    and alpha.getpixel((source_x, source_y)) > 0
                    and permitted.getpixel((source_x, source_y)) > 0
                )
            finally:
                alpha.close()
            if not source_is_paintable:
                self._clear_brush_source()
                self._set_status(
                    "Details brush source is no longer paintable; choose a new source."
                )
                return
            brush_scale = 100 / layer["scale"]
            if layer["conform"] is not None:
                center = points[0]
                derivative = []
                for dx, dy in ((1, 0), (0, 1)):
                    mapped_neighbor = None
                    for direction in (1, -1):
                        probe = (
                            center[0] + direction * dx,
                            center[1] + direction * dy,
                        )
                        try:
                            mapped_neighbor = map_atlas_points_to_detail(
                                [center, probe], layer, self._regions,
                            )[1]
                            break
                        except ValueError:
                            continue
                    if mapped_neighbor is None:
                        raise ValueError(
                            "Cannot estimate brush size at this mesh boundary"
                        )
                    derivative.append(math.hypot(
                        mapped_neighbor[0] - mapped_points[0][0],
                        mapped_neighbor[1] - mapped_points[0][1],
                    ))
                brush_scale = min(
                    16.0, max(1 / 16, math.sqrt(derivative[0] * derivative[1]))
                )
            painted = paint_texture_brush(
                image, mapped_points,
                mode=self._brush_mode.currentData(),
                source_offset=source_offset,
                size=min(512, max(1, round(self._brush_size.value() * brush_scale))),
                hardness=self._brush_hardness.value(),
                opacity=self._brush_opacity.value(),
                feather=min(128, round(self._brush_feather.value() * brush_scale)),
                permitted_mask=permitted,
                adaptive={
                    key: control.value()
                    for key, control in self._brush_adaptation.items()
                },
            )
            difference = ImageChops.difference(painted, image)
            rgb_difference = difference.convert("RGB")
            if rgb_difference.getbbox() is None:
                return
            updated = copy.deepcopy(self._detail_layers)
            updated[index]["png"] = _encode_png(painted)
            validate_layers(updated)
            self._detail_layers = updated
            mode = self._brush_mode.currentText().lower()
            self._detail_commit(
                index, f"Applied {mode} brush stroke to the selected Details layer."
            )
        except Exception as error:
            self._show_error("Cannot paint selected Details layer", error)
        finally:
            for resource in (image, permitted, painted, difference, rgb_difference):
                if resource is not None:
                    resource.close()

    def _preview_detail_transform(self, index: int, values: dict) -> None:
        if not 0 <= index < len(self._detail_layers):
            return
        layers = copy.deepcopy(self._detail_layers)
        layers[index].update(values)
        try:
            with _render_atlas(self._working_image, self._regions, layers, self._shading_layers) as composite:
                self._canvas.set_image(
                    composite, self._regions, self._selected,
                    candidate_preview=False, preserve_view=True,
                )
                self._canvas.set_detail_handles(
                    layers, index,
                    enabled=self._inspector.currentIndex() == self._details_tab_index,
                    regions=self._regions, snap=self._detail_snap.isChecked(),
                )
        except Exception as error:
            self._set_status(f"Detail transform preview unavailable: {error}")

    def _finish_detail_transform(self, index: int, values: dict) -> None:
        if not 0 <= index < len(self._detail_layers):
            return
        layers = copy.deepcopy(self._detail_layers)
        layers[index].update(values)
        try:
            validate_layers(layers)
        except ValueError as error:
            self._set_status(str(error))
            self._refresh_canvas()
            return
        if layers != self._detail_layers:
            self._detail_layers = layers
            self._detail_commit(index, "Detail moved or transformed on the canvas.")
        else:
            self._refresh_canvas()

    def _detail_selection_changed(self, index: int) -> None:
        if (self._brush_source_detail_index is not None
                and self._brush_source_detail_index != index):
            self._clear_brush_source()
        self._updating_details = True
        try:
            selected = 0 <= index < len(self._detail_layers)
            self._detail_visible.setEnabled(selected)
            self._detail_blend.setEnabled(selected)
            self._detail_blend.setCurrentIndex(
                max(0, self._detail_blend.findData(
                    self._detail_layers[index]["blend_mode"] if selected else "normal"
                ))
            )
            for control in self._detail_controls.values():
                control.setEnabled(selected)
            if selected:
                layer = self._detail_layers[index]
                self._detail_visible.setChecked(layer["visible"])
                for key, control in self._detail_controls.items():
                    control.setValue(layer[key])
        finally:
            self._updating_details = False
        if self._working_image is not None and self._preview_image is None:
            self._refresh_canvas()
        self._refresh_contextual_properties()

    def _refresh_details(self, selected: int = -1) -> None:
        self._detail_list.blockSignals(True)
        self._detail_list.clear()
        for layer in self._detail_layers:
            self._detail_list.addItem(("● " if layer["visible"] else "○ ") + layer["name"])
        self._detail_list.setCurrentRow(selected)
        self._detail_list.blockSignals(False)
        self._detail_selection_changed(selected)
        self._refresh_project_browser()

    def _detail_commit(self, selected: int, message: str) -> None:
        self._refresh_details(selected)
        self._push_history()
        self._restore_atlas_view()
        self._set_status(message)
        self._schedule_autosave()

    def _sync_detail_style_to_workspace_links(self, *, copy_pixels=False) -> None:
        if (self._workspace_atlas_id is None or not self._atlas_workspace_path
                or not 0 <= self._selected < len(self._regions)):
            self._set_status("Open a workspace and select a linked region first.")
            return
        layer_index = self._detail_list.currentRow()
        if not 0 <= layer_index < len(self._detail_layers):
            self._set_status("Select a Details layer to synchronize.")
            return
        source_region = self._regions[self._selected]
        source_region_id = self._workspace_region_ids_by_token.get(
            self._region_token(source_region)
        )
        if source_region_id is None:
            self._set_status("The selected region has no current stable workspace ID.")
            return
        try:
            workspace_path = Path(self._atlas_workspace_path).absolute()
            workspace = read_workspace(workspace_path)
            links_path = workspace_path.with_name(workspace_path.name + ".links.json")
            links = read_workspace_links(links_path, workspace)
            targets = [
                link["target"] for link in links
                if link["source"] == (self._workspace_atlas_id, source_region_id)
            ]
            if not targets:
                self._set_status("The selected region has no saved outgoing links.")
                return
            if not self._save_workspace_member():
                return

            source_layer = self._detail_layers[layer_index]
            shared_keys = (
                "visible", "opacity", "blend_mode", "match_strength",
                "match_color", "feather", "match_contrast", "match_lighting",
                "match_grain", "match_profile", "brightness", "warmth",
            )
            shared_values = {
                key: copy.deepcopy(source_layer[key]) for key in shared_keys
            }
            atlas_entries = {
                entry["id"]: entry for entry in workspace["atlases"]
            }
            outputs = {}
            before_projects = {}
            settings_overrides = {}
            previews = []
            with open(workspace_path, "rb") as stream:
                before_manifest = stream.read(MAX_WORKSPACE_BYTES + 1)
            if len(before_manifest) > MAX_WORKSPACE_BYTES:
                raise ValueError("Atlas workspace exceeds the 1 MiB limit")
            root = workspace_path.parent.resolve()
            try:
                for atlas_id, region_id in dict.fromkeys(targets):
                    entry = atlas_entries.get(atlas_id)
                    if entry is None:
                        raise ValueError("A linked atlas is no longer in the workspace")
                    region = dict(resolve_region_ids(workspace_path, atlas_id)).get(
                        region_id,
                    )
                    if region is None or region.get("locked", False):
                        raise ValueError("A linked region is locked or unavailable")
                    project_path = (root / entry["project"]).resolve()
                    if not project_path.is_relative_to(root):
                        raise ValueError("Workspace project resolves outside the workspace")
                    project_bytes = self._workspace_project_bytes(project_path)
                    before_projects[project_path] = project_bytes
                    project = _load_project_metadata(project_path)
                    layers = validate_layers(copy.deepcopy(
                        project["settings"].get("details", [])
                    ))
                    matching = [
                        index for index, layer in enumerate(layers)
                        if layer["name"] == source_layer["name"]
                    ]
                    if len(matching) > 1 or (not matching and not copy_pixels):
                        raise ValueError(
                            f"{entry['project']} must contain exactly one matching "
                            f"Details layer named {source_layer['name']!r}, unless "
                            "pixel copying is enabled"
                        )
                    if not matching:
                        if len(layers) >= MAX_LAYERS:
                            raise ValueError(
                                f"{entry['project']} already has the maximum "
                                "number of Details layers"
                            )
                        target_layer = copy.deepcopy(source_layer)
                        layers.append(target_layer)
                    else:
                        target_layer = layers[matching[0]]
                    target_layer.update(copy.deepcopy(shared_values))
                    if copy_pixels:
                        target_layer.update(reframe_layer_to_region(
                            source_layer, source_region, region,
                        ))
                    layers = validate_layers(layers)
                    settings = copy.deepcopy(project["settings"])
                    settings["details"] = layers
                    settings_overrides[project_path] = settings
                    image = self._workspace_project_image(project)
                    preview = None
                    try:
                        preview = _render_atlas(image, project["regions"], layers,
                                                project["settings"].get("shading_layers", []))
                        thumb = preview.copy()
                        thumb.thumbnail((160, 160), Image.Resampling.LANCZOS)
                        previews.append((
                            f"{entry['project']} · {region.get('name', 'Region')}",
                            thumb,
                        ))
                        outputs[project_path] = image.copy()
                    finally:
                        image.close()
                        if preview is not None:
                            preview.close()
                for path, original in before_projects.items():
                    if self._workspace_project_bytes(path) != original:
                        raise ValueError(
                            f"{path.name} changed during the linked Details operation"
                        )
                with open(workspace_path, "rb") as stream:
                    if stream.read(MAX_WORKSPACE_BYTES + 1) != before_manifest:
                        raise ValueError(
                            "Workspace manifest changed during the linked Details operation"
                        )
                if not self._confirm_workspace_material_preview(
                        previews, len(targets),
                        title="Synchronized Linked Details Preview",
                        message=(
                            "Detail pixels and masks are fitted into each target "
                            "region; target alpha, locked regions and unrelated "
                            "pixels remain protected."
                            if copy_pixels else
                            "Only shared appearance settings are copied. Each "
                            "target keeps its own detail pixels, mask, placement "
                            "and conformation."
                        )):
                    return
                self._commit_workspace_project_outputs(
                    workspace_path, before_manifest, before_projects, outputs,
                    settings_overrides=settings_overrides,
                    status_message=(
                        ("Copied Details pixels and style to linked workspace "
                         "regions as one undoable transaction."
                         if copy_pixels else
                         "Synchronized Details appearance across linked workspace "
                         "regions as one undoable transaction.")
                    ),
                )
            finally:
                for image in outputs.values():
                    image.close()
                for _label, image in previews:
                    image.close()
        except Exception as error:
            self._show_error("Cannot synchronize linked Details", error)

    def _reconstruct_surface_from_reference(self) -> None:
        if not self._require_image():
            return
        if not 0 <= self._selected < len(self._regions):
            self._set_status("Select a surface region before reconstructing from a reference.")
            return
        region = self._regions[self._selected]
        if region.get("locked", False):
            self._set_status("Unlock the selected region before reconstructing its surface.")
            return
        if len(self._detail_layers) >= MAX_LAYERS:
            self._set_status("The Details layer limit is reached; remove a layer first.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Surface Reconstruction Reference", "",
            "Images (*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg)",
        )
        if not path:
            return
        before = after = preview_base = preview_protection = None
        try:
            if region["width"] * region["height"] > MAX_LAYER_PIXELS:
                raise ValueError(
                    "Surface reference reconstruction is limited to 1,000,000 "
                    "pixels per Details layer; this region exceeds that existing "
                    "working limit."
                )
            layer = import_layer(path)
            box = (
                region["x"], region["y"],
                region["x"] + region["width"], region["y"] + region["height"],
            )
            layer["name"] = (
                f"{region.get('name', 'Surface')} reference — {Path(path).name}"
            )[:256]
            layer.update({
                "x": region["x"], "y": region["y"], "scale": 100,
                "rotation": 0, "opacity": 100, "blend_mode": "normal",
                "feather": min(24, max(
                    3, min(region["width"], region["height"]) // 8,
                )),
            })
            shape = _region_shape_mask(
                (region["width"], region["height"]), region,
            )
            if shape is None:
                shape = Image.new("L", (region["width"], region["height"]), 255)
            try:
                with build_locked_region_mask(
                        self._working_image.size, self._regions) as protected, \
                        protected.crop(box) as local_protection:
                    preview_protection = local_protection.copy()
                    allowed_shape = ImageChops.subtract(shape, local_protection)
                    try:
                        with _decode(layer) as reference, \
                                fit_reference_to_context(
                                    reference, self._working_image, region,
                                    allowed_shape, protected,
                                ) as fitted:
                            layer["png"] = _encode_png(fitted)
                        layer["mask_png"] = _encode_png(allowed_shape)
                    finally:
                        allowed_shape.close()
            finally:
                shape.close()

            match_note = ""
            try:
                profile = sample_surrounding_profile(
                    self._working_image, self._regions, layer,
                    include_unclassified_context=True,
                )
                layer.update({
                    "match_profile": profile,
                    "match_color": profile["color"],
                    "match_strength": 65,
                    "match_contrast": 0,
                    "match_lighting": 0,
                    "match_grain": 0,
                })
            except ValueError:
                match_note = (
                    " Nearby material was unavailable, so matching remains "
                    "editable but starts disabled."
                )

            if self._material_mapping.currentData() == "silhouette_mesh":
                rows = self._material_mesh_rows.value()
                columns = self._material_mesh_columns.value()
                points = (
                    copy.deepcopy(self._material_sampling_values)
                    if self._material_mesh_custom.isChecked()
                    else self._default_sampling_mesh_values()
                )
                contour_points = self._contour_overrides()
                interior_points = self._interior_handle_entries(pixel_influence=True)
                try:
                    build_silhouette_mapping_triangles(
                        region, points, rows, columns,
                        contour_points, interior_points,
                    )
                except ValueError:
                    match_note += (
                        " The active contour mesh was invalid for this region; "
                        "the fitted reference remains editable without conformation."
                    )
                else:
                    layer["conform"] = {
                        "region_index": self._selected,
                        "region_signature": region_signature(region),
                        "rows": rows, "columns": columns,
                        "mesh_points": points,
                        "contour_points": copy.deepcopy(contour_points),
                        "interior_points": copy.deepcopy(interior_points),
                    }
            layers = validate_layers(self._detail_layers + [layer])
            with _render_atlas(
                    self._working_image, self._regions,
                    self._detail_layers, self._shading_layers) as current:
                preview_base = current.crop(box)
            before = preview_base.copy()
            before.thumbnail((420, 300), Image.Resampling.LANCZOS)
            candidate_layer = layers[-1]
            after = self._render_reconstruction_candidate(
                preview_base, region, candidate_layer, preview_protection,
            )
            after.thumbnail((420, 300), Image.Resampling.LANCZOS)

            def render_candidate():
                return self._render_reconstruction_candidate(
                    preview_base, region, candidate_layer, preview_protection,
                )

            if not self._confirm_reconstruction_preview(
                    before, after, region.get("name", "Selected surface"),
                    candidate_layer=candidate_layer,
                    anchor_bounds=(region["width"], region["height"]),
                    render_candidate=render_candidate):
                self._set_status(
                    "Surface reconstruction cancelled; atlas, Details and history are unchanged."
                )
                return
            layers = validate_layers(layers)
            self._detail_layers = layers
            self._detail_commit(
                len(layers) - 1,
                f"Reference reconstruction added as an editable, undoable Details layer.{match_note}",
            )
        except Exception as error:
            self._show_error("Cannot reconstruct surface from reference", error)
        finally:
            for image in (before, after, preview_base, preview_protection):
                if image is not None:
                    image.close()

    def _render_reconstruction_candidate(
            self, base_preview, region, layer, protected_mask=None):
        local_region = copy.deepcopy(region)
        local_region.update(x=0, y=0)
        local_layer = copy.deepcopy(layer)
        local_layer.update(
            x=layer["x"] - region["x"],
            y=layer["y"] - region["y"],
        )
        if local_layer["conform"] is not None:
            local_layer["conform"]["region_index"] = 0
            local_layer["conform"]["region_signature"] = region_signature(
                local_region
            )
        with render_details(
                base_preview, [local_region], [local_layer],
                protected_mask=protected_mask) as preview:
            return preview.copy()

    def _confirm_reconstruction_preview(
            self, before, after, region_name, *, candidate_layer,
            render_candidate, anchor_bounds=(0, 0)) -> bool:
        dialog = QDialog(self)
        dialog.setWindowTitle("Surface Reconstruction Preview")
        dialog.resize(900, 700)
        layout = QVBoxLayout(dialog)
        note = QLabel(
            f"Reference fitted to {region_name}. Adjust its scale, rotation, "
            "placement and material match; the selected-region preview refreshes "
            "as you adjust. Apply adds one editable Details layer; the base atlas "
            "is unchanged. Texture edits do not change model geometry."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        images = QHBoxLayout()
        after_view = None
        for caption, image in (("Before", before), ("Reference reconstruction", after)):
            panel = QVBoxLayout()
            preview = QLabel()
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setPixmap(_pil_to_pixmap(image))
            if caption == "Reference reconstruction":
                after_view = preview
            label = QLabel(caption)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            panel.addWidget(preview, 1)
            panel.addWidget(label)
            images.addLayout(panel, 1)
        layout.addLayout(images, 2)

        controls_box = QGroupBox("Adaptive match and edge blend")
        controls_layout = QFormLayout(controls_box)
        controls = {}
        specifications = (
            ("scale", "Reference scale", 1, 400, "%"),
            ("rotation", "Reference rotation", -180, 180, "°"),
            ("anchor_x", "Horizontal anchor shift", -anchor_bounds[0],
             anchor_bounds[0], " px"),
            ("anchor_y", "Vertical anchor shift", -anchor_bounds[1],
             anchor_bounds[1], " px"),
            ("match_strength", "Color and undertone", 0, 100, "%"),
            ("match_contrast", "Contrast", 0, 100, "%"),
            ("match_lighting", "Directional lighting", 0, 100, "%"),
            ("match_grain", "Surface grain", 0, 100, "%"),
            ("feather", "Contour edge blend", 0, 32, " px"),
        )
        original_x, original_y = candidate_layer["x"], candidate_layer["y"]
        for key, label, minimum, maximum, suffix in specifications:
            control = QSpinBox(dialog)
            control.setObjectName(f"reconstruction_{key}")
            control.setRange(minimum, maximum)
            control.setSuffix(suffix)
            value = (
                candidate_layer[key] if key not in ("anchor_x", "anchor_y")
                else 0
            )
            control.setValue(value)
            control.setAccessibleName(f"Reconstruction {label.lower()}")
            controls_layout.addRow(label, control)
            controls[key] = control
        layout.addWidget(controls_box)
        preview_status = QLabel("Preview updates after a short pause.")
        preview_status.setWordWrap(True)
        layout.addWidget(preview_status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        refresh_timer = QTimer(dialog)
        refresh_timer.setSingleShot(True)
        refresh_timer.setInterval(180)
        preview_state = {"dirty": False, "image": None}

        def refresh_preview():
            for key in (
                    "scale", "rotation", "match_strength",
                    "match_contrast", "match_lighting", "match_grain", "feather"):
                candidate_layer[key] = controls[key].value()
            candidate_layer["x"] = original_x + controls["anchor_x"].value()
            candidate_layer["y"] = original_y + controls["anchor_y"].value()
            try:
                updated = render_candidate()
                updated.thumbnail((420, 300), Image.Resampling.LANCZOS)
                after_view.setPixmap(_pil_to_pixmap(updated))
            except Exception as error:
                preview_status.setText(f"Preview could not be updated: {error}")
                apply_button.setEnabled(False)
                preview_state["dirty"] = False
                return False
            previous = preview_state["image"]
            preview_state["image"] = updated
            if previous is not None:
                previous.close()
            preview_status.setText(
                "Preview updated. Apply keeps these settings in the editable layer."
            )
            apply_button.setEnabled(True)
            preview_state["dirty"] = False
            return True

        def schedule_preview(_value):
            preview_state["dirty"] = True
            preview_status.setText("Updating selected-region preview…")
            refresh_timer.start()

        def apply_preview():
            if preview_state["dirty"]:
                refresh_timer.stop()
                if not refresh_preview():
                    return
            dialog.accept()

        for control in controls.values():
            control.valueChanged.connect(schedule_preview)
        refresh_timer.timeout.connect(refresh_preview)
        apply_button.clicked.connect(apply_preview)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            refresh_timer.stop()
            if preview_state["image"] is not None:
                preview_state["image"].close()

    def _import_detail(self) -> None:
        if not self._require_image():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Detail Image", "", "Images (*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg)"
        )
        if not path:
            return
        try:
            layers = self._detail_layers + [import_layer(path)]
            validate_layers(layers)
        except Exception as error:
            self._show_error("Cannot import detail", error)
            return
        self._detail_layers = layers
        self._detail_commit(len(layers) - 1, "Detail imported; the base atlas is unchanged.")

    def _detail_changed(self, *_args) -> None:
        index = self._detail_list.currentRow()
        if self._updating_details or not 0 <= index < len(self._detail_layers):
            return
        layers = copy.deepcopy(self._detail_layers)
        layers[index]["visible"] = self._detail_visible.isChecked()
        layers[index]["blend_mode"] = self._detail_blend.currentData()
        for key, control in self._detail_controls.items():
            layers[index][key] = control.value()
        try:
            validate_layers(layers)
        except ValueError as error:
            self._detail_selection_changed(index)
            self._set_status(str(error))
            return
        if layers != self._detail_layers:
            self._detail_layers = layers
            self._detail_commit(index, "Detail updated; the base atlas is unchanged.")

    def _sample_detail_color(self) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers) or self._working_image is None:
            return
        try:
            layers = copy.deepcopy(self._detail_layers)
            profile = sample_surrounding_profile(self._working_image, self._regions, layers[index])
            layers[index]["match_profile"] = profile
            layers[index]["match_color"] = profile["color"]
            if not layers[index]["match_strength"]:
                layers[index]["match_strength"] = 75
            for key in ("match_contrast", "match_lighting", "match_grain"):
                if not layers[index][key]:
                    layers[index][key] = 60
            validate_layers(layers)
        except Exception as error:
            self._show_error("Cannot sample nearby color", error)
            return
        self._detail_layers = layers
        self._detail_commit(index, "Nearby opaque, unlocked material color sampled for live matching.")

    def _pick_detail_color(self) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers):
            return
        current = self._detail_layers[index].get("match_color") or [255, 255, 255]
        color = QColorDialog.getColor(QColor(*current), self, "Choose Detail Match Color")
        if not color.isValid():
            return
        layers = copy.deepcopy(self._detail_layers)
        layers[index]["match_color"] = [color.red(), color.green(), color.blue()]
        if not layers[index]["match_strength"]:
            layers[index]["match_strength"] = 75
        self._detail_layers = layers
        self._detail_commit(index, "Manual color target applied to the live detail preview.")

    def _conform_detail_to_region(self) -> None:
        index = self._detail_list.currentRow()
        if (not 0 <= index < len(self._detail_layers)
                or not 0 <= self._selected < len(self._regions)):
            self._set_status("Select a detected region before conforming a detail layer.")
            return
        region = self._regions[self._selected]
        rows, columns = self._material_mesh_rows.value(), self._material_mesh_columns.value()
        use_active = self._material_mapping.currentData() == "silhouette_mesh"
        points = (
            self._material_sampling_values if use_active and self._material_mesh_custom.isChecked()
            else self._default_sampling_mesh_values()
        )
        contour_points = self._contour_overrides() if use_active else []
        interior_points = (
            self._interior_handle_entries(pixel_influence=True) if use_active else []
        )
        conform = {
            "region_index": self._selected,
            "region_signature": region_signature(region),
            "rows": rows, "columns": columns,
            "mesh_points": copy.deepcopy(points),
            "contour_points": copy.deepcopy(contour_points),
            "interior_points": copy.deepcopy(interior_points),
        }
        try:
            from ..core.texture_atlas import build_silhouette_mapping_triangles
            build_silhouette_mapping_triangles(
                region, conform["mesh_points"], rows, columns, contour_points,
                interior_points,
            )
            layers = copy.deepcopy(self._detail_layers)
            layers[index]["conform"] = conform
            validate_layers(layers)
        except Exception as error:
            self._show_error("Cannot conform detail to region mesh", error)
            return
        self._detail_layers = layers
        self._detail_commit(index, f"Detail conformed to region {region['name']} using its validated contour mesh.")

    def _clear_detail_conformation(self) -> None:
        index = self._detail_list.currentRow()
        if 0 <= index < len(self._detail_layers) and self._detail_layers[index]["conform"] is not None:
            self._detail_layers[index]["conform"] = None
            self._detail_commit(index, "Detail conformation cleared; numeric atlas placement restored.")

    def _show_details_original(self, checked: bool) -> None:
        self._refresh_canvas()
        self._set_status("Showing original atlas before shading and detail layers." if checked
                         else "Showing detail-layer result preview.")

    def _import_detail_mask(self) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Detail Mask", "", "Images (*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg)"
        )
        if not path:
            return
        try:
            layers = copy.deepcopy(self._detail_layers)
            layers[index]["mask_png"] = import_layer_mask(path, layers[index])
            validate_layers(layers)
        except Exception as error:
            self._show_error("Cannot import detail mask", error)
            return
        self._detail_layers = layers
        self._detail_commit(index, "Detail mask imported.")

    def _mirror_detail(self) -> None:
        index = self._detail_list.currentRow()
        if not 0 <= index < len(self._detail_layers) or self._working_image is None:
            return
        try:
            layers = copy.deepcopy(self._detail_layers)
            axis = (
                self._detail_mirror_axis.value()
                if self._detail_mirror_custom_axis.isChecked() else None
            )
            source_layer = layers[index]
            target_region_index = None
            if source_layer.get("conform") is not None:
                resolved_axis = (
                    axis if axis is not None else self._working_image.width / 2
                )
                conform = source_layer["conform"]
                source_region_index = conform["region_index"]
                if not 0 <= source_region_index < len(self._regions):
                    raise ValueError("The conformed source region is unavailable.")
                source_region = self._regions[source_region_index]
                if region_signature(source_region) != conform["region_signature"]:
                    raise ValueError("Update the source mesh association before mirroring.")
                target_x = round(
                    2 * resolved_axis - source_region["x"] - source_region["width"]
                )
                matches = []
                for candidate_index, candidate in enumerate(self._regions):
                    if (candidate_index == source_region_index
                            or candidate.get("locked", False)
                            or candidate["x"] != target_x
                            or candidate["y"] != source_region["y"]
                            or candidate["width"] != source_region["width"]
                            or candidate["height"] != source_region["height"]):
                        continue
                    source_mask = target_mask = mirrored_mask = None
                    try:
                        source_mask = _region_shape_mask(
                            (source_region["width"], source_region["height"]),
                            source_region,
                        )
                        target_mask = _region_shape_mask(
                            (candidate["width"], candidate["height"]), candidate,
                        )
                        if source_mask is None or target_mask is None:
                            if source_mask is None and target_mask is None:
                                matches.append(candidate_index)
                            continue
                        mirrored_mask = ImageOps.mirror(source_mask)
                        if mirrored_mask.tobytes() == target_mask.tobytes():
                            matches.append(candidate_index)
                    finally:
                        if source_mask is not None:
                            source_mask.close()
                        if target_mask is not None:
                            target_mask.close()
                        if mirrored_mask is not None:
                            mirrored_mask.close()
                if len(matches) != 1:
                    raise ValueError(
                        "Conformed symmetry requires one unlocked, horizontally "
                        "mirrored region with matching dimensions and shape."
                    )
                target_region_index = matches[0]
            mirrored = mirror_layer(
                layers[index], self._working_image.width, axis_x=axis,
            )
            if target_region_index is not None:
                mirrored["conform"] = copy.deepcopy(mirrored["conform"])
                mirrored["conform"]["region_index"] = target_region_index
                mirrored["conform"]["region_signature"] = region_signature(
                    self._regions[target_region_index]
                )
            layers.append(mirrored)
            validate_layers(layers)
        except Exception as error:
            self._show_error("Cannot mirror detail", error)
            return
        self._detail_layers = layers
        self._detail_commit(len(layers) - 1, "Mirrored detail copied to the opposite side of the atlas.")

    def _clear_detail_mask(self) -> None:
        index = self._detail_list.currentRow()
        if 0 <= index < len(self._detail_layers) and self._detail_layers[index]["mask_png"]:
            self._detail_layers[index]["mask_png"] = ""
            self._detail_commit(index, "Detail mask cleared.")

    def _remove_detail(self) -> None:
        index = self._detail_list.currentRow()
        if 0 <= index < len(self._detail_layers):
            self._clear_brush_source()
            self._detail_layers.pop(index)
            self._detail_commit(min(index, len(self._detail_layers) - 1), "Detail removed.")

    def _move_detail(self, direction: int) -> None:
        index = self._detail_list.currentRow()
        target = index + direction
        if 0 <= index < len(self._detail_layers) and 0 <= target < len(self._detail_layers):
            self._clear_brush_source()
            self._detail_layers[index], self._detail_layers[target] = self._detail_layers[target], self._detail_layers[index]
            self._detail_commit(target, "Detail layer order changed.")

    def _build_region_panel(self) -> QWidget:
        page, layout = self._page("Regions · select an entry to edit its existing UV bounds.")
        self._region_page_layout = layout
        self._region_filter = QLineEdit()
        self._region_filter.setPlaceholderText("Filter regions by name or group")
        self._region_filter.setClearButtonEnabled(False)
        self._region_filter.setAccessibleName("Filter regions by name or group")
        self._region_filter.textChanged.connect(self._update_region_filter)
        region_filter_row = QHBoxLayout()
        region_filter_row.setContentsMargins(0, 0, 0, 0)
        region_filter_row.addWidget(self._region_filter, 1)
        self._region_filter_clear = QPushButton("×")
        self._region_filter_clear.setFixedSize(32, 32)
        self._region_filter_clear.setAccessibleName("Clear region filter")
        self._region_filter_clear.setToolTip("Clear the region-name filter.")
        self._region_filter_clear.setEnabled(False)
        self._region_filter_clear.clicked.connect(self._region_filter.clear)
        self._region_filter.textChanged.connect(
            lambda text: self._region_filter_clear.setEnabled(bool(text))
        )
        region_filter_row.addWidget(self._region_filter_clear)
        layout.addLayout(region_filter_row)
        self._region_lock_filter = QComboBox()
        self._region_lock_filter.setAccessibleName("Filter regions by lock state")
        self._region_lock_filter.addItem("All regions", "all")
        self._region_lock_filter.addItem("Unlocked regions", "unlocked")
        self._region_lock_filter.addItem("Locked regions", "locked")
        self._region_lock_filter.currentIndexChanged.connect(self._update_region_filter)
        layout.addWidget(self._region_lock_filter)
        self._region_filter_summary = QLabel()
        self._region_filter_summary.setWordWrap(True)
        self._region_filter_summary.setAccessibleName("Region filter summary")
        layout.addWidget(self._region_filter_summary)
        self._region_list = QListWidget()
        self._region_list.setAccessibleName("Atlas regions")
        self._region_list.setMinimumHeight(100)
        self._region_list.setMaximumHeight(120)
        self._region_list.currentRowChanged.connect(self._select_region)
        layout.addWidget(self._region_list)
        self._region_name = QLineEdit()
        self._region_name.editingFinished.connect(self._commit_region_fields)
        self._region_group = QLineEdit()
        self._region_group.editingFinished.connect(self._commit_region_fields)
        self._region_locked = QCheckBox("Lock region")
        self._region_locked.toggled.connect(self._commit_region_fields)
        self._region_spins = {}
        for key in ("x", "y", "width", "height"):
            spin = QSpinBox()
            spin.setRange(0, 8192)
            spin.valueChanged.connect(self._commit_region_fields)
            self._region_spins[key] = spin
        self._btn_duplicate = QPushButton("Duplicate")
        self._btn_duplicate.clicked.connect(self._duplicate_region)
        self._btn_delete = QPushButton("Remove")
        self._btn_delete.clicked.connect(self._delete_region)
        self._btn_extract_selected = QPushButton("Extract…")
        self._btn_extract_selected.clicked.connect(self._extract_selected)
        self._btn_replace_selected = QPushButton("Replace…")
        self._btn_replace_selected.clicked.connect(self._replace_selected)
        layout.addWidget(self._btn_extract_selected)
        layout.addWidget(self._btn_replace_selected)

        layout.addWidget(QLabel("Create or reshape regions"))
        self._selection_mode = QComboBox()
        for label, value in (
            ("Rectangle", "rectangle"),
            ("Polygon", "polygon"),
            ("Freehand", "freehand"),
        ):
            self._selection_mode.addItem(label, value)
        layout.addWidget(QLabel("Canvas selection shape"))
        layout.addWidget(self._selection_mode)
        selection_hint = QLabel("Double-click or right-click to finish polygon selection.")
        selection_hint.setWordWrap(True)
        layout.addWidget(selection_hint)
        self._btn_seed_region = self._button(
            "Select connected color region…", self._select_seed_color_region, layout,
        )
        self._btn_split_region = self._button(
            "Split selected region by seed…", self._split_region_by_seed, layout,
        )
        self._contour_editing = QCheckBox("Edit region contours")
        self._contour_editing.setToolTip(
            "Drag contour handles to reshape polygon and detected mask regions. "
            "Concavities and holes are retained; source alpha is unchanged."
        )
        self._contour_editing.toggled.connect(lambda _checked: self._refresh_canvas())
        layout.addWidget(self._contour_editing)
        self._btn_replace_batch = self._button("Batch replace by region name…", self._replace_batch, layout)
        self._btn_visual_replace_batch = QPushButton(
            "Visual Browse replacements…"
        )
        self._btn_visual_replace_batch.setAccessibleName(
            "Browse batch replacement images visually"
        )
        self._btn_visual_replace_batch.setToolTip(
            "Preview and select images for batch replacement by region name."
        )
        self._btn_visual_replace_batch.clicked.connect(
            self._replace_batch_visually
        )
        layout.addWidget(self._btn_visual_replace_batch)
        self._replacement_options_btn = QPushButton("Alpha: Preserve original alpha")
        self._replacement_options_btn.setCheckable(True)
        self._replacement_options_btn.setAccessibleName("Show replacement alpha options")
        self._replacement_options_btn.setAccessibleDescription(
            "Show or hide alpha options for single and batch region replacement."
        )
        layout.addWidget(self._replacement_options_btn)
        self._replacement_options = QWidget()
        replacement_options_layout = QFormLayout(self._replacement_options)
        replacement_options_layout.setContentsMargins(0, 0, 0, 0)
        self._replacement_alpha_mode = QComboBox()
        self._replacement_alpha_mode.addItem("Preserve original alpha", "original")
        self._replacement_alpha_mode.addItem("Use replacement alpha", "replacement")
        self._replacement_alpha_mode.addItem("Combine both alphas", "combined")
        self._replacement_alpha_mode.addItem("Use reference alpha", "reference")
        self._replacement_alpha_mode.setAccessibleName("Replacement alpha mode")
        self._replacement_alpha_mode.setAccessibleDescription(
            "Choose original, replacement, combined, or external reference alpha."
        )
        self._replacement_alpha_mode.currentTextChanged.connect(
            lambda text: self._replacement_options_btn.setText(f"Alpha: {text}")
        )
        replacement_options_layout.addRow("Alpha:", self._replacement_alpha_mode)
        reference_row = QHBoxLayout()
        self._replacement_reference_path = QLineEdit()
        self._replacement_reference_path.setReadOnly(True)
        self._replacement_reference_path.setAccessibleName("Reference alpha image")
        self._btn_reference_alpha = QPushButton("Choose reference…")
        self._btn_reference_alpha.setAccessibleName("Choose reference alpha image")
        self._btn_reference_alpha.clicked.connect(self._choose_reference_alpha)
        reference_row.addWidget(self._replacement_reference_path, 1)
        reference_row.addWidget(self._btn_reference_alpha)
        replacement_options_layout.addRow("Reference:", reference_row)
        self._replacement_reference_resampling = QComboBox()
        self._replacement_reference_resampling.addItem("Nearest (preserve values)", "nearest")
        self._replacement_reference_resampling.addItem("Smooth", "smooth")
        self._replacement_reference_resampling.setAccessibleName(
            "Reference alpha resampling"
        )
        replacement_options_layout.addRow(
            "Resize reference alpha:", self._replacement_reference_resampling
        )
        self._replacement_reference_placement = QComboBox()
        self._replacement_reference_placement.addItem("Fit (preserve aspect)", "fit")
        self._replacement_reference_placement.addItem("Fill (crop)", "fill")
        self._replacement_reference_placement.addItem("Stretch", "stretch")
        self._replacement_reference_placement.addItem("Native pixels", "native")
        self._replacement_reference_placement.setAccessibleName(
            "Reference alpha placement"
        )
        replacement_options_layout.addRow(
            "Placement:", self._replacement_reference_placement
        )
        self._replacement_reference_offset_x = QSpinBox()
        self._replacement_reference_offset_y = QSpinBox()
        for label, control in (
            ("Reference alpha horizontal offset", self._replacement_reference_offset_x),
            ("Reference alpha vertical offset", self._replacement_reference_offset_y),
        ):
            control.setRange(-8192, 8192)
            control.setAccessibleName(label)
        replacement_options_layout.addRow(
            "Offset X:", self._replacement_reference_offset_x
        )
        replacement_options_layout.addRow(
            "Offset Y:", self._replacement_reference_offset_y
        )
        self._replacement_alpha_mode.currentIndexChanged.connect(
            self._update_reference_alpha_controls
        )
        self._update_reference_alpha_controls()
        self._replacement_options.hide()
        self._replacement_options_btn.toggled.connect(
            self._replacement_options.setVisible
        )
        layout.addWidget(self._replacement_options)
        self._btn_extract_all = self._button("Extract all…", self._extract_all, layout)
        self._detect_min = QSpinBox()
        self._detect_min.setRange(1, 8192)
        self._detect_min.setValue(4)
        self._detect_min.setToolTip(
            "Minimum width and height, in pixels, for a detected region."
        )
        self._detect_alpha = QSpinBox()
        self._detect_alpha.setRange(0, 255)
        self._detect_alpha.setValue(8)
        self._detect_alpha.setToolTip(
            "Pixels with alpha above this value are foreground; lower or equal values "
            "can form transparent gutters."
        )
        self._detect_tolerance = QDoubleSpinBox()
        self._detect_tolerance.setRange(0, 100)
        self._detect_tolerance.setDecimals(2)
        self._detect_tolerance.setSingleStep(0.5)
        self._detect_tolerance.setValue(98)
        self._detect_tolerance.setSuffix(" %")
        self._detect_tolerance.setToolTip(
            "How consistently a candidate line must match a gutter; higher percentages "
            "are stricter."
        )
        self._detect_opaque_gutters = QCheckBox("Detect opaque gutters")
        self._detect_opaque_gutters.setChecked(True)
        self._detect_opaque_gutters.setToolTip(
            "Also use RGB color boundaries to detect gutters in opaque atlases."
        )
        self._detect_color_tolerance = QSpinBox()
        self._detect_color_tolerance.setRange(0, 255)
        self._detect_color_tolerance.setValue(0)
        self._detect_color_tolerance.setToolTip(
            "Maximum per-channel RGB variation allowed along an opaque atlas border; "
            "0 requires an exact color match."
        )
        self._detect_border_seeded = QCheckBox(
            "Try border-seeded textured-background detection"
        )
        self._detect_border_seeded.setToolTip(
            "When enabled, try border-seeded textured-background detection first; if "
            "it finds no candidate, fall back to the legacy flat-border detector. "
            "Successful seeded floods include enclosed background-colored holes, "
            "unlike flat matching. Ambiguous results may need manual correction."
        )
        self._detect_background_tolerance = QSpinBox()
        self._detect_background_tolerance.setRange(0, 255)
        self._detect_background_tolerance.setValue(48)
        self._detect_background_tolerance.setToolTip(
            "Maximum per-channel color drift from the median border color."
        )
        self._detect_gradient_tolerance = QSpinBox()
        self._detect_gradient_tolerance.setRange(0, 255)
        self._detect_gradient_tolerance.setValue(16)
        self._detect_gradient_tolerance.setToolTip(
            "Maximum per-channel color change between neighboring pixels as the "
            "border background grows into the atlas."
        )
        form = QFormLayout()
        form.addRow("Minimum region size (px)", self._detect_min)
        form.addRow("Alpha threshold", self._detect_alpha)
        form.addRow("Gutter tolerance", self._detect_tolerance)
        form.addRow("", self._detect_opaque_gutters)
        form.addRow("Opaque color tolerance", self._detect_color_tolerance)
        layout.addLayout(form)
        self._detect_advanced_group = QGroupBox("Advanced opaque detection")
        self._detect_advanced_group.setCheckable(True)
        self._detect_advanced_group.setChecked(False)
        self._detect_advanced_content = QWidget()
        advanced_form = QFormLayout(self._detect_advanced_content)
        advanced_form.addRow("", self._detect_border_seeded)
        advanced_form.addRow("Background color range", self._detect_background_tolerance)
        advanced_form.addRow("Neighbor edge sensitivity", self._detect_gradient_tolerance)
        self._detect_advanced_content.setVisible(False)
        self._detect_advanced_group.toggled.connect(self._detect_advanced_content.setVisible)
        self._detect_advanced_group.toggled.connect(self._detect_border_seeded.setChecked)
        self._detect_border_seeded.toggled.connect(self._detect_advanced_group.setChecked)
        self._detect_background_tolerance.setEnabled(False)
        self._detect_gradient_tolerance.setEnabled(False)
        self._detect_border_seeded.toggled.connect(
            self._detect_background_tolerance.setEnabled
        )
        self._detect_border_seeded.toggled.connect(
            self._detect_gradient_tolerance.setEnabled
        )
        layout.addWidget(self._detect_advanced_group)
        layout.addWidget(self._detect_advanced_content)
        self._btn_cancel_detection = QPushButton("Cancel background detection")
        self._btn_cancel_detection.setAccessibleName("Cancel Atlas region detection")
        self._btn_cancel_detection.setToolTip(
            "Stop the current high-resolution detection pass. Existing regions and "
            "candidate review are left unchanged."
        )
        self._btn_cancel_detection.clicked.connect(self._cancel_detection)
        self._btn_cancel_detection.hide()
        layout.addWidget(self._btn_cancel_detection)
        self._detect_review_candidates = QCheckBox(
            "Review candidates before adding regions"
        )
        self._detect_review_candidates.setAccessibleName(
            "Review detected candidates before changing regions"
        )
        self._detect_review_candidates.setToolTip(
            "Keep detected regions pending until checked candidates are accepted. "
            "Uncheck false positives; add missed regions with the manual selection tools."
        )
        self._detect_review_candidates.setChecked(True)
        layout.addWidget(self._detect_review_candidates)
        self._detection_review_group = QGroupBox("Detection candidate review")
        review_layout = QVBoxLayout(self._detection_review_group)
        self._detection_review_list = QListWidget()
        self._detection_review_list.setAccessibleName(
            "Detected candidate regions to accept or discard"
        )
        self._detection_review_list.currentRowChanged.connect(
            self._preview_detection_candidate
        )
        self._detection_review_list.itemChanged.connect(
            self._update_detection_review_actions
        )
        review_layout.addWidget(self._detection_review_list)
        review_hint = QLabel(
            "Select a candidate to preview its mask on the atlas. Candidates "
            "without an explicit mask are marked BOUNDS ONLY and show bounds, "
            "not a detected mask. Large run masks use a vector overlay; other "
            "very large shapes may not preview. Refine checked bounds using "
            "alpha to exclude transparent pixels, or merge checked candidates "
            "to combine their shapes (bounds-only candidates use their rectangles). Uncheck false "
            "positives, then add checked regions or explicitly replace "
            "unlocked regions. Detection is geometric, not semantic recognition; "
            "use manual selection for missed regions."
        )
        review_hint.setWordWrap(True)
        review_layout.addWidget(review_hint)
        self._detection_review_count = QLabel()
        self._detection_review_count.setAccessibleName("Checked detection candidates")
        review_layout.addWidget(self._detection_review_count)
        review_buttons = QVBoxLayout()
        self._btn_refine_detection_alpha = QPushButton("Refine checked bounds from alpha")
        self._btn_refine_detection_alpha.setAccessibleName(
            "Refine checked candidate bounds using alpha"
        )
        self._btn_refine_detection_alpha.setToolTip(
            "Preview-only: derive masks from pixels above the current alpha threshold "
            "inside checked bounds-only candidates. Existing masks and atlas pixels "
            "are unchanged; accept the candidates to add them."
        )
        self._btn_refine_detection_alpha.clicked.connect(self._refine_detection_alpha)
        review_buttons.addWidget(self._btn_refine_detection_alpha)
        self._btn_merge_detection = QPushButton("Merge checked candidates")
        self._btn_merge_detection.setAccessibleName("Merge checked detection candidates")
        self._btn_merge_detection.setToolTip(
            "Combine checked candidate masks into one pending region. Bounds-only "
            "candidates contribute their full rectangles; gaps and holes remain "
            "outside the merged mask. Atlas pixels and existing regions are unchanged."
        )
        self._btn_merge_detection.clicked.connect(self._merge_detection_candidates)
        review_buttons.addWidget(self._btn_merge_detection)
        self._btn_accept_detection = QPushButton("Add checked candidates")
        set_primary_action(self._btn_accept_detection)
        self._btn_accept_detection.clicked.connect(
            self._accept_detection_candidates
        )
        self._btn_discard_detection = QPushButton("Discard candidates")
        self._btn_discard_detection.clicked.connect(
            self._discard_detection_candidates
        )
        review_buttons.addWidget(self._btn_accept_detection)
        self._btn_replace_detection = QPushButton("Replace unlocked regions…")
        self._btn_replace_detection.clicked.connect(
            lambda: self._accept_detection_candidates(replace=True)
        )
        review_buttons.addWidget(self._btn_replace_detection)
        review_buttons.addWidget(self._btn_discard_detection)
        review_layout.addLayout(review_buttons)
        self._detection_review_group.hide()
        layout.addWidget(self._detection_review_group)
        self._detect_review_candidates.toggled.connect(self._schedule_autosave)
        hint = QLabel("Settings apply when Detect Regions is clicked.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return page

    def _build_material_panel(self) -> QWidget:
        page, layout = self._page(
            "Select a region → import a texture → preview → apply. "
            "Original atlas alpha is preserved."
        )
        self._material_page_layout = layout
        layout.setContentsMargins(7, 8, 7, 8)
        self._btn_load_material = QPushButton("Import replacement…")
        self._btn_load_material.clicked.connect(self._load_material)
        self._btn_load_material.setAccessibleName("Import material or replacement texture")
        self._material_name = QLabel("No material loaded")
        self._material_name.setWordWrap(True)
        layout.addWidget(self._material_name)
        self._material_progress = QProgressBar()
        self._material_progress.setRange(0, 0)
        self._material_progress.setTextVisible(False)
        self._material_progress.setAccessibleName("Material processing in progress")
        self._material_progress.hide()
        layout.addWidget(self._material_progress)
        self._btn_quick_material_preview = QPushButton("Preview")
        self._btn_quick_material_preview.setAccessibleName("Preview material on selected scope")
        self._btn_quick_material_preview.setToolTip(
            "Show a temporary material preview on the current scope; atlas pixels are unchanged."
        )
        self._btn_quick_material_preview.clicked.connect(self._preview_material_from_toolbar)
        self._btn_quick_material_cancel = QPushButton("Cancel preview")
        self._btn_quick_material_cancel.setAccessibleName("Cancel material preview")
        self._btn_quick_material_cancel.setToolTip(
            "Cancel material processing and return to the committed atlas."
        )
        self._btn_quick_material_cancel.clicked.connect(self._cancel_material_preview)
        self._btn_apply_material = QPushButton("Apply material")
        self._btn_apply_material.clicked.connect(self._apply_material)
        set_primary_action(self._btn_apply_material)
        self._btn_apply_material.setAccessibleName("Apply material to selected scope")
        operations_group = QGroupBox("Additional material operations")
        operations_layout = QVBoxLayout(operations_group)
        layout.addWidget(operations_group)
        self._btn_segment_material = self._button(
            "Select material by features…",
            lambda: self._select_seed_color_region(material_candidate=True),
            operations_layout,
        )
        self._btn_segment_material.setText("Select by features…")
        self._btn_segment_material.setAccessibleName(
            "Select material by features"
        )
        self._btn_segment_material.setAccessibleDescription(
            "Preview confidence-ranked color, texture, and edge candidates, then "
            "accept or reject a mask and correct it manually."
        )
        self._btn_smart_apply = self._button(
            "Smart Apply…", self._smart_apply_material, operations_layout,
        )
        self._btn_smart_apply.setToolTip(
            "Choose an unlocked region and material, then preview an automatically "
            "fitted mapping. Adjust the controls before applying."
        )
        self._btn_smart_apply.setAccessibleDescription(
            "Choose an unlocked region and a material, then review and adjust "
            "the fitted preview before applying it."
        )
        self._btn_continuous_material = self._button(
            "Across copies…",
            self._open_continuous_material_dialog, operations_layout,
        )
        self._btn_continuous_material.setToolTip(
            "Continuous material mapping opens a separate two-image preview "
            "and PNG-copy export. "
            "It does not edit this atlas or its undo history."
        )
        self._btn_continuous_material.setAccessibleName(
            "Continuous material across image copies"
        )
        self._btn_workspace_material = self._button(
            "Apply to workspace…",
            self._apply_material_to_workspace_dialog, operations_layout,
        )
        self._btn_workspace_material.setAccessibleName(
            "Apply material to selected regions across the atlas workspace"
        )
        self._btn_workspace_material.setAccessibleDescription(
            "Apply a loaded material or transfer a workspace region's texture "
            "to selected unlocked regions using the current mapping as one "
            "shared undoable edit."
        )
        self._btn_workspace_material.setEnabled(False)
        preset_form = QFormLayout()
        preset_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._material_preset_combo = QComboBox()
        self._material_preset_combo.setAccessibleName("Saved material presets")
        self._material_preset_combo.setToolTip(
            "Reusable material-mapping settings saved independently of this atlas, "
            "its regions, and the material image."
        )
        self._material_preset_combo.setPlaceholderText("No saved presets")
        preset_form.addRow("Material preset", self._material_preset_combo)
        preset_buttons = QGridLayout()
        self._btn_apply_material_preset = QPushButton("Apply Preset")
        self._btn_apply_material_preset.clicked.connect(self._apply_material_preset)
        self._btn_save_material_preset = QPushButton("Save Preset…")
        self._btn_save_material_preset.clicked.connect(self._save_material_preset)
        self._btn_delete_material_preset = QPushButton("Delete Preset")
        self._btn_delete_material_preset.clicked.connect(self._delete_material_preset)
        for index, button in enumerate((
            self._btn_apply_material_preset,
            self._btn_save_material_preset,
            self._btn_delete_material_preset,
        )):
            preset_buttons.addWidget(button, index // 2, index % 2)
        presets_group = QGroupBox("Material presets")
        presets_layout = QVBoxLayout(presets_group)
        presets_layout.addLayout(preset_form)
        presets_layout.addLayout(preset_buttons)
        layout.addWidget(presets_group)
        form = QFormLayout()
        self._material_opacity = QSpinBox()
        self._material_opacity.setRange(0, 100)
        self._material_opacity.setValue(100)
        self._material_scale = QDoubleSpinBox()
        self._material_scale.setRange(0.05, 16)
        self._material_scale.setSingleStep(0.1)
        self._material_scale.setValue(1.0)
        self._material_rotation = QDoubleSpinBox()
        self._material_rotation.setRange(-180, 180)
        self._material_rotation.setValue(0)
        self._material_offset_x = QSpinBox()
        self._material_offset_x.setRange(-8192, 8192)
        self._material_offset_y = QSpinBox()
        self._material_offset_y.setRange(-8192, 8192)
        self._material_repeat = QCheckBox("Repeat material")
        self._material_repeat.setChecked(True)
        self._material_repeat_x = QSpinBox()
        self._material_repeat_x.setRange(1, 32)
        self._material_repeat_x.setValue(1)
        self._material_repeat_x.setAccessibleName("Horizontal material repeat factor")
        self._material_repeat_y = QSpinBox()
        self._material_repeat_y.setRange(1, 32)
        self._material_repeat_y.setValue(1)
        self._material_repeat_y.setAccessibleName("Vertical material repeat factor")
        self._material_variation = QDoubleSpinBox()
        self._material_variation.setRange(0, 1)
        self._material_variation.setSingleStep(0.1)
        self._material_shading = QCheckBox("Preserve original shading")
        self._material_shading.setChecked(True)
        self._material_neutralize_shading = QCheckBox(
            "Neutralize broad lighting in material"
        )
        self._material_neutralize_shading.setToolTip(
            "Reduce broad illumination baked into the imported material before fitting. "
            "This changes texture pixels, not model geometry."
        )
        self._material_mapping = QComboBox()
        for label, value in (("Planar", "planar"), ("Radial / curved", "radial"),
                             ("Perspective", "perspective"), ("Mesh", "mesh"),
                             ("Contour-constrained silhouette mesh", "silhouette_mesh")):
            self._material_mapping.addItem(label, value)
        self._material_mapping.setAccessibleDescription(
            "Silhouette mesh maps material through a triangulation of the selected "
            "region contours; planar, radial, perspective, and rectangular mesh modes remain available."
        )
        self._material_scope = QComboBox()
        self._material_scope.addItem("Selected region", "selected")
        self._material_scope.addItem("All unlocked regions (shared planar/radial)", "all")
        self._material_direction = QDoubleSpinBox()
        self._material_direction.setRange(-180, 180)
        self._material_radial_center_x = QDoubleSpinBox()
        self._material_radial_center_x.setRange(0, 100)
        self._material_radial_center_x.setValue(50)
        self._material_radial_center_x.setSuffix(" %")
        self._material_radial_center_y = QDoubleSpinBox()
        self._material_radial_center_y.setRange(0, 100)
        self._material_radial_center_y.setValue(50)
        self._material_radial_center_y.setSuffix(" %")
        self._material_radial_radius = QDoubleSpinBox()
        self._material_radial_radius.setRange(5, 400)
        self._material_radial_radius.setValue(100)
        self._material_radial_radius.setSuffix(" %")
        self._material_radial_aspect = QDoubleSpinBox()
        self._material_radial_aspect.setRange(10, 1000)
        self._material_radial_aspect.setValue(100)
        self._material_radial_aspect.setSuffix(" %")
        self._material_radial_seam_width = QSpinBox()
        self._material_radial_seam_width.setRange(0, 64)
        self._material_radial_seam_width.setValue(4)
        self._btn_align_material = QPushButton("Align to region")
        self._btn_align_material.clicked.connect(self._align_material_to_region)
        self._material_bend_x = QDoubleSpinBox()
        self._material_bend_y = QDoubleSpinBox()
        for control in (self._material_bend_x, self._material_bend_y):
            control.setRange(-100, 100)
            control.setSuffix(" %")
            control.setToolTip(
                "Quadratic planar texture-coordinate bend, measured at the opposite-axis edges. "
                "It changes the mapping, not the region shape."
            )
        self._material_mirror_x = QCheckBox("Mirror alternating columns")
        self._material_mirror_y = QCheckBox("Mirror alternating rows")
        self._material_points = []
        point_rows = []
        for name in ("Top left", "Top right", "Bottom right", "Bottom left"):
            row = QHBoxLayout()
            coordinates = []
            for axis in ("X", "Y"):
                spin = QDoubleSpinBox()
                spin.setRange(-8192, 8192)
                spin.setDecimals(1)
                spin.setAccessibleName(f"{name} {axis}")
                row.addWidget(spin)
                coordinates.append(spin)
            self._material_points.append(tuple(coordinates))
            point_rows.append((f"{name} X / Y", row))
        self._material_custom_points = QCheckBox("Use custom perspective corners")
        self._material_custom_points.setToolTip(
            "Enable custom perspective corners. Drag the yellow canvas handles or enter "
            "coordinates relative to the selected region."
        )
        self._material_custom_points.toggled.connect(self._material_custom_points_changed)
        self._material_mesh_custom = QCheckBox("Use custom mesh points")
        self._material_mesh_points = []
        self._material_mesh_rows = QSpinBox()
        self._material_mesh_rows.setRange(2, 16)
        self._material_mesh_rows.setValue(MATERIAL_PRESET_DEFAULTS["material_mesh_rows"])
        self._material_mesh_rows.setAccessibleName("Mesh rows")
        self._material_mesh_columns = QSpinBox()
        self._material_mesh_columns.setRange(2, 16)
        self._material_mesh_columns.setValue(MATERIAL_PRESET_DEFAULTS["material_mesh_columns"])
        self._material_mesh_columns.setAccessibleName("Mesh columns")
        self._material_mesh_resolution = QSpinBox()
        self._material_mesh_resolution.setRange(2, 16)
        self._material_mesh_resolution.setValue(MATERIAL_PRESET_DEFAULTS["material_mesh_resolution"])
        self._material_mesh_resolution.setAccessibleName("Mesh resolution")
        self._material_mesh_controls = QListWidget()
        self._material_mesh_controls.setAccessibleName("Mesh control points")
        self._material_mesh_controls.setMinimumWidth(0)
        self._material_mesh_controls.setMinimumHeight(120)
        self._material_mesh_controls.setMaximumHeight(220)
        self._build_mesh_controls()
        self._material_sampling_points = []
        self._material_sampling_pins = []
        self._material_sampling_values = self._default_sampling_mesh_values()
        self._last_valid_sampling_values = [list(point) for point in self._material_sampling_values]
        self._material_sampling_grid = QWidget()
        self._material_sampling_layout = QGridLayout(self._material_sampling_grid)
        self._material_sampling_layout.setContentsMargins(0, 0, 0, 0)
        self._material_sampling_scroll = QScrollArea()
        self._material_sampling_scroll.setWidgetResizable(True)
        self._material_sampling_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._material_sampling_scroll.setMinimumWidth(0)
        self._material_sampling_scroll.setMinimumHeight(120)
        self._material_sampling_scroll.setMaximumHeight(220)
        self._material_sampling_scroll.setWidget(self._material_sampling_grid)
        self._material_sampling_selection = QComboBox()
        self._material_sampling_selection.currentIndexChanged.connect(
            self._sync_sampling_mesh_selection
        )
        self._material_sampling_pin = QCheckBox("Pin selected mapping handle")
        self._material_sampling_pin.toggled.connect(self._set_sampling_mesh_pin)
        self._btn_reset_sampling_mesh = QPushButton("Reset mapping mesh")
        self._btn_reset_sampling_mesh.clicked.connect(self._reset_sampling_mesh)
        self._contour_sampling_edit = QCheckBox("Edit contour sampling handles")
        self._contour_sampling_edit.setAccessibleName("Edit contour material sampling handles")
        self._contour_sampling_edit.setToolTip(
            "Drag material sampling coordinates for contour vertices; the silhouette stays fixed."
        )
        self._contour_sampling_selection = QComboBox()
        self._contour_sampling_selection.setAccessibleName("Selected contour sampling handle")
        self._contour_sampling_pin = QCheckBox("Pin selected contour handle")
        self._contour_sampling_pin.setAccessibleName("Pin selected contour sampling handle")
        self._contour_sampling_reset = QPushButton("Reset contour sampling")
        self._contour_sampling_reset.setAccessibleName("Reset contour material sampling")
        self._contour_sampling_edit.toggled.connect(self._schedule_material_preview)
        self._contour_sampling_edit.toggled.connect(
            lambda _checked: self._sync_contour_sampling(
                self._contour_sampling_selection.currentIndex()
            )
        )
        self._contour_sampling_selection.currentIndexChanged.connect(self._sync_contour_sampling)
        self._contour_sampling_selection.currentIndexChanged.connect(self._schedule_material_preview)
        self._contour_sampling_pin.toggled.connect(self._pin_contour_sampling)
        self._contour_sampling_reset.clicked.connect(self._reset_contour_sampling)
        self._interior_sampling_edit = QCheckBox("Edit free interior handles")
        self._interior_sampling_edit.setToolTip(
            "Click inside the selected silhouette to add a handle, then drag it to "
            "locally reshape the material mapping without changing region geometry."
        )
        self._interior_sampling_edit.toggled.connect(self._update_interior_sampling_controls)
        self._interior_sampling_edit.toggled.connect(self._schedule_material_preview)
        self._interior_sampling_selection = QComboBox()
        self._interior_sampling_selection.currentIndexChanged.connect(
            self._sync_interior_sampling_selection
        )
        self._interior_sampling_pin = QCheckBox("Pin selected interior handle")
        self._interior_sampling_pin.toggled.connect(self._pin_interior_sampling)
        self._interior_sampling_influence = QDoubleSpinBox()
        self._interior_sampling_influence.setRange(0, 100)
        self._interior_sampling_influence.setSuffix(" %")
        self._interior_sampling_influence.setValue(25)
        self._interior_sampling_influence.setToolTip(
            "Smoothly spread the selected handle's UV displacement to nearby "
            "interior mesh vertices; zero keeps influence on incident triangles."
        )
        self._interior_sampling_influence.valueChanged.connect(
            self._set_interior_sampling_influence
        )
        self._btn_delete_interior_sampling = QPushButton("Delete selected handle")
        self._btn_delete_interior_sampling.clicked.connect(
            self._delete_interior_sampling_handle
        )
        self._btn_reset_interior_sampling = QPushButton("Reset interior handles")
        self._btn_reset_interior_sampling.clicked.connect(
            self._reset_interior_sampling_handles
        )
        self._btn_suggest_flow_handles = QPushButton("Suggest flow handles")
        self._btn_suggest_flow_handles.setToolTip(
            "Place editable free handles along the selected silhouette's dominant "
            "shape flow without changing its boundary."
        )
        self._btn_suggest_flow_handles.clicked.connect(self._suggest_flow_handles)
        self._btn_auto_curved_flow = QPushButton("Auto-fit curved flow")
        self._btn_auto_curved_flow.clicked.connect(self._auto_fit_curved_flow)
        self._build_sampling_mesh_controls()
        self._material_mesh_custom.toggled.connect(self._guard_sampling_mesh_toggle)
        self._material_mesh_custom.toggled.connect(self._material_mapping_changed)
        self._material_live_preview = QCheckBox("Live preview")
        self._material_live_preview.setChecked(True)
        basic_form = QFormLayout()
        basic_form.addRow("Scope", self._material_scope)
        basic_form.addRow("Mapping", self._material_mapping)
        basic_form.addRow("Blend strength %", self._material_opacity)
        basic_form.addRow("Pattern scale", self._material_scale)
        basic_form.addRow("Rotation °", self._material_rotation)
        basic_form.addRow("", self._material_shading)
        basic_form.addRow("", self._material_neutralize_shading)
        basic_form.addRow("", self._material_live_preview)
        layout.insertLayout(layout.indexOf(operations_group) + 1, basic_form)
        form.addRow("Direction °", self._material_direction)
        form.addRow("Radial center X", self._material_radial_center_x)
        form.addRow("Radial center Y", self._material_radial_center_y)
        form.addRow("Radial radius", self._material_radial_radius)
        form.addRow("Ellipse width / height", self._material_radial_aspect)
        form.addRow("Circular seam blend width", self._material_radial_seam_width)
        form.addRow("Orientation help", self._btn_align_material)
        form.addRow("Horizontal bend", self._material_bend_x)
        form.addRow("Vertical bend", self._material_bend_y)
        form.addRow("Pattern offset X", self._material_offset_x)
        form.addRow("Pattern offset Y", self._material_offset_y)
        form.addRow("", self._material_repeat)
        form.addRow("Horizontal repeat factor", self._material_repeat_x)
        form.addRow("Vertical repeat factor", self._material_repeat_y)
        form.addRow("Repeat variation", self._material_variation)
        form.addRow("", self._material_mirror_x)
        form.addRow("", self._material_mirror_y)
        form.addRow("", self._material_custom_points)
        for label, row in point_rows:
            form.addRow(label, row)
        form.addRow("", self._material_mesh_custom)
        form.addRow("Mesh resolution", self._material_mesh_resolution)
        form.addRow("Mesh rows", self._material_mesh_rows)
        form.addRow("Mesh columns", self._material_mesh_columns)
        form.addRow("Mesh control points", self._material_mesh_controls)
        form.addRow("Sampling mesh handle", self._material_sampling_selection)
        form.addRow("", self._material_sampling_pin)
        form.addRow("Sampling mesh controls", self._material_sampling_scroll)
        form.addRow("", self._btn_reset_sampling_mesh)
        form.addRow("", self._contour_sampling_edit)
        form.addRow("Contour handle", self._contour_sampling_selection)
        form.addRow("", self._contour_sampling_pin)
        form.addRow("", self._contour_sampling_reset)
        form.addRow("", self._interior_sampling_edit)
        form.addRow("Interior handle", self._interior_sampling_selection)
        form.addRow("", self._interior_sampling_pin)
        form.addRow("Local influence", self._interior_sampling_influence)
        form.addRow("", self._btn_delete_interior_sampling)
        form.addRow("", self._btn_reset_interior_sampling)
        form.addRow("", self._btn_suggest_flow_handles)
        form.addRow("", self._btn_auto_curved_flow)
        advanced_group = QWidget()
        advanced_group.setLayout(form)
        self._material_advanced_toggle = self._add_disclosure(
            layout, "Advanced mapping and handles", advanced_group
        )
        hint = QLabel(
            "Drag or pin sampling-grid, contour, or free interior handles in the live preview. "
            "Click inside the selected silhouette while free-handle editing is enabled to add a handle. "
            "Contour-constrained "
            "triangles follow the selected silhouette while keeping atlas contours and "
            "alpha fixed. Raster fallback uses pixel-cell triangles; complex geometry "
            "may exceed the bounded mesh budget. Handle edits are settings, not separate "
            "undo steps; atlas undo/redo preserves matching region handles."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        for control in (self._material_opacity, self._material_scale, self._material_rotation,
                        self._material_offset_x, self._material_offset_y, self._material_direction,
                        self._material_repeat_x, self._material_repeat_y,
                        self._material_variation,                         self._material_bend_x, self._material_bend_y,
                        self._material_radial_center_x, self._material_radial_center_y,
                        self._material_radial_radius, self._material_radial_aspect,
                        self._material_radial_seam_width,
                        *(spin for point in self._material_points for spin in point),
                        *(spin for point in self._material_mesh_points for spin in point)):
            control.valueChanged.connect(self._schedule_material_preview)
        self._material_repeat_x.valueChanged.connect(self._schedule_autosave)
        self._material_repeat_y.valueChanged.connect(self._schedule_autosave)
        for control in (self._material_repeat, self._material_shading,
                        self._material_neutralize_shading, self._material_mirror_x,
                        self._material_mirror_y, self._material_custom_points,
                        self._material_live_preview, self._material_mesh_custom):
            control.toggled.connect(self._schedule_material_preview)
        self._material_neutralize_shading.toggled.connect(self._schedule_autosave)
        self._material_mesh_rows.valueChanged.connect(self._resize_sampling_mesh_controls)
        self._material_mesh_columns.valueChanged.connect(self._resize_sampling_mesh_controls)
        self._material_mesh_rows.valueChanged.connect(self._resize_mesh_grid)
        self._material_mesh_columns.valueChanged.connect(self._resize_mesh_grid)
        self._material_mesh_resolution.valueChanged.connect(self._set_mesh_resolution)
        self._material_mapping.currentIndexChanged.connect(self._material_mapping_changed)
        self._material_mapping.currentIndexChanged.connect(
            self._update_material_action_state
        )
        self._material_mapping.currentIndexChanged.connect(self._refresh_sampling_mesh_visibility)
        self._material_mapping.currentIndexChanged.connect(self._update_radial_material_controls)
        self._material_scope.currentIndexChanged.connect(self._schedule_material_preview)
        self._material_scope.currentIndexChanged.connect(
            self._update_material_action_state
        )
        self._material_scope.currentIndexChanged.connect(self._update_interior_sampling_controls)
        self._canvas.material_point_selected.connect(self._canvas_material_point_selected)
        self._material_repeat.toggled.connect(self._material_variation.setEnabled)
        self._material_mapping_changed()
        self._update_radial_material_controls()
        self._refresh_sampling_mesh_visibility()
        self._update_interior_sampling_controls()
        self._refresh_material_preset_list()
        self._update_material_action_state()
        return page

    def _read_material_presets(self) -> list[dict]:
        if self._settings is None:
            return []
        try:
            raw = self._settings.get(MATERIAL_PRESETS_SETTING, "[]")
        except Exception:
            logger.warning("Could not read saved atlas material presets", exc_info=True)
            return []
        return normalize_material_presets(raw)

    def _persist_material_presets(self) -> None:
        try:
            save_material_presets(self._settings, self._material_presets)
        except Exception as error:
            self._show_error("Cannot save material presets", error)

    def _refresh_material_preset_list(self) -> None:
        self._material_preset_combo.clear()
        for preset in self._material_presets:
            self._material_preset_combo.addItem(preset["name"], preset)
        if self._material_presets:
            self._material_preset_combo.setCurrentIndex(0)
        available = bool(self._material_presets)
        self._btn_apply_material_preset.setEnabled(available)
        self._btn_delete_material_preset.setEnabled(available)

    def _save_material_preset(self) -> None:
        name, accepted = QInputDialog.getText(
            self, "Save Material Preset", "Preset name:",
        )
        name = name.strip()
        if not accepted:
            return
        if not name or len(name) > MAX_PRESET_NAME_LENGTH:
            self._show_error(
                "Invalid material preset name",
                f"Enter a name between 1 and {MAX_PRESET_NAME_LENGTH} characters.",
            )
            return
        if any(preset["name"].casefold() == name.casefold()
               for preset in self._material_presets):
            self._show_error("Material preset already exists", name)
            return
        project_settings = self._project_settings()
        project_settings["material_interior_handles"] = self._preset_interior_handles()
        try:
            material_settings = validate_material_settings({
                key: project_settings[key] for key in MATERIAL_PRESET_DEFAULTS
            })
        except (TypeError, ValueError, OverflowError) as error:
            self._show_error("Cannot save material preset", error)
            return
        if len(self._material_presets) >= MAX_MATERIAL_PRESETS:
            self._show_error("Material preset limit reached", "Delete a preset before saving another.")
            return
        self._material_presets.append({"name": name, "settings": material_settings})
        self._persist_material_presets()
        self._refresh_material_preset_list()
        index = self._material_preset_combo.findText(name)
        self._material_preset_combo.setCurrentIndex(index)
        self._set_status(f"Saved material preset “{name}”.")

    def _apply_material_preset(self, *, record_history: bool = True) -> bool:
        preset = self._material_preset_combo.currentData()
        if type(preset) is not dict:
            return False
        try:
            values = validate_material_settings(preset.get("settings"))
            preset_interior_handles = (
                preset.get("settings", {}).get("material_interior_handles", [])
                if type(preset.get("settings")) is dict else []
            )
            if preset_interior_handles and values["material_mapping"] != "silhouette_mesh":
                raise ValueError("Interior handles require silhouette mesh mapping")
            if values["material_mapping"] == "silhouette_mesh" or self._contour_sampling_records:
                rows, columns = values["material_mesh_rows"], values["material_mesh_columns"]
                points = (values["material_sampling_mesh_points"]
                          if values["material_mesh_custom"] else
                          [[x / (columns - 1), y / (rows - 1)]
                           for y in range(rows) for x in range(columns)])
                self._validate_sampling_candidate(points, rows, columns, force=True)
                if preset_interior_handles:
                    if not 0 <= self._selected < len(self._regions):
                        raise ValueError("Select a silhouette region before applying interior handles")
                    region = self._regions[self._selected]
                    if region.get("locked", False):
                        raise ValueError("Unlock the selected region before applying interior handles")
                    existing = self._interior_sampling_record()
                    if existing is None:
                        current_identities = {
                            self._region_token(item): self._contour_region_identity(item)
                            for item in self._regions
                        }
                        active_records = [
                            record for record in self._interior_sampling_records
                            if current_identities.get(record["_token"]) == record["region"]
                        ]
                        if len(active_records) >= 64:
                            raise ValueError(
                                "Too many interior sampling regions; reset one first"
                            )
                    candidate = [
                        {
                            "point": [
                                round(item[0] * (region["width"] - 1), 3),
                                round(item[1] * (region["height"] - 1), 3),
                            ],
                            "uv": [item[2], item[3]],
                            "influence": item[4],
                            "pinned": item[5],
                        }
                        for item in preset_interior_handles
                    ]
                    build_silhouette_mapping_triangles(
                        region, points, rows, columns, self._contour_overrides(),
                        self._interior_handle_entries_for(candidate, region),
                    )
        except (TypeError, ValueError, OverflowError) as error:
            self._show_error("Cannot apply material preset", error)
            return False
        previous_settings = self._material_history_snapshot()
        previous_interior_sampling = copy.deepcopy(
            self._interior_sampling_records
        )
        try:
            for key, control in (
                ("material_opacity", self._material_opacity),
                ("material_scale", self._material_scale),
                ("material_rotation", self._material_rotation),
                ("material_offset_x", self._material_offset_x),
                ("material_offset_y", self._material_offset_y),
                ("material_repeat_x", self._material_repeat_x),
                ("material_repeat_y", self._material_repeat_y),
                ("material_direction", self._material_direction),
                ("material_bend_x", self._material_bend_x),
                ("material_bend_y", self._material_bend_y),
                ("material_variation", self._material_variation),
                ("material_radial_center_x", self._material_radial_center_x),
                ("material_radial_center_y", self._material_radial_center_y),
                ("material_radial_radius", self._material_radial_radius),
                ("material_radial_aspect", self._material_radial_aspect),
                ("material_radial_seam_width", self._material_radial_seam_width),
            ):
                control.setValue(values[key])
            mapping_index = self._material_mapping.findData(values["material_mapping"])
            self._material_mapping.setCurrentIndex(mapping_index)
            for key, control in (
                ("material_repeat", self._material_repeat),
                ("material_shading", self._material_shading),
                ("material_neutralize_shading", self._material_neutralize_shading),
                ("material_mirror_x", self._material_mirror_x),
                ("material_mirror_y", self._material_mirror_y),
                ("material_custom_points", self._material_custom_points),
            ):
                control.setChecked(values[key])
            for controls, point in zip(self._material_points, values["material_points"]):
                for control, value in zip(controls, point):
                    control.setValue(value)
            self._restore_mesh_settings(values)
            if "material_interior_handles" in preset.get("settings", {}):
                self._restore_preset_interior_handles(
                    values["material_interior_handles"],
                    refresh_preview=record_history,
                    schedule_autosave=record_history,
                )
        except Exception as error:
            self._material_drop_restoring = True
            try:
                self._restore_material_history_snapshot(previous_settings)
                self._interior_sampling_records = previous_interior_sampling
                self._refresh_interior_sampling_controls()
            finally:
                self._material_drop_restoring = False
            self._material_preview_timer.stop()
            self._set_status(f"Material preset was not applied: {error}")
            return False
        if record_history:
            if 0 <= self._history_index < len(self._history_material_settings):
                self._history_material_settings[self._history_index] = (
                    previous_settings
                )
                self._history_interior_sampling[self._history_index] = (
                    previous_interior_sampling
                )
            self._push_history(material_settings=self._material_history_snapshot())
            self._schedule_autosave()
        name = preset.get("name", self._material_preset_combo.currentText())
        self._set_status(f"Applied material preset “{name}”; atlas regions were unchanged.")
        return True

    def _delete_material_preset(self) -> None:
        preset = self._material_preset_combo.currentData()
        if type(preset) is not dict:
            return
        name = preset["name"]
        response = QMessageBox.question(
            self, "Delete Material Preset",
            f"Delete the saved material preset “{name}”?",
        )
        if response != QMessageBox.StandardButton.Yes:
            return
        self._material_presets = [
            item for item in self._material_presets if item["name"] != name
        ]
        self._persist_material_presets()
        self._refresh_material_preset_list()
        self._set_status(f"Deleted material preset “{name}”.")

    def _build_clothing_panel(self) -> QWidget:
        page, layout = self._page(
            "Fit fabric to an unlocked clothing region with editable fold guides."
        )
        self._clothing_region_label = QLabel("Select an unlocked region in Regions.")
        self._clothing_region_label.setWordWrap(True)
        layout.addWidget(self._clothing_region_label)
        guide_form = QFormLayout()
        self._fold_guide_controls = []
        for label, x_default, y_default in (
            ("Start", 20, 50), ("End", 80, 50),
        ):
            row = QHBoxLayout()
            coordinates = []
            for axis, value in (("X", x_default), ("Y", y_default)):
                control = QSpinBox()
                control.setRange(0, 100)
                control.setValue(value)
                control.setSuffix("%")
                control.setAccessibleName(f"Fold guide {label.lower()} {axis}")
                row.addWidget(control)
                coordinates.append(control)
            guide_form.addRow(f"{label} X / Y", row)
            self._fold_guide_controls.append(tuple(coordinates))
        self._fold_guide_strength = QSpinBox()
        self._fold_guide_strength.setRange(-100, 100)
        self._fold_guide_strength.setValue(60)
        self._fold_guide_strength.setSuffix("%")
        guide_form.addRow("Fold influence", self._fold_guide_strength)
        layout.addLayout(guide_form)
        self._fold_guide_list = QListWidget()
        self._fold_guide_list.setAccessibleName("Editable clothing fold guides")
        self._fold_guide_list.currentRowChanged.connect(self._select_fold_guide)
        layout.addWidget(self._fold_guide_list, 1)
        guide_buttons = QHBoxLayout()
        self._btn_add_fold_guide = QPushButton("Add fold guide")
        self._btn_add_fold_guide.clicked.connect(self._add_fold_guide)
        self._btn_update_fold_guide = QPushButton("Update selected")
        self._btn_update_fold_guide.clicked.connect(self._update_fold_guide)
        self._btn_remove_fold_guide = QPushButton("Remove selected")
        self._btn_remove_fold_guide.clicked.connect(self._remove_fold_guide)
        for button in (
            self._btn_add_fold_guide, self._btn_update_fold_guide,
            self._btn_remove_fold_guide,
        ):
            guide_buttons.addWidget(button)
        layout.addLayout(guide_buttons)
        guide_hint = QLabel(
            "Guide lines bend material sampling across the selected region. "
            "Review the live preview, preserve source shading, then apply from "
            "Materials & Wrapping. Locked regions and alpha remain protected."
        )
        guide_hint.setWordWrap(True)
        layout.addWidget(guide_hint)
        self._btn_fit_fold_guides = self._button(
            "Fit fabric to fold guides", self._fit_fabric_to_fold_guides, layout,
        )
        self._btn_clothing_smart_apply = self._button(
            "Smart Apply fabric…", self._smart_apply_material, layout,
        )
        self._refresh_clothing_guides()
        return page

    def _refresh_clothing_guides(self) -> None:
        if not hasattr(self, "_fold_guide_list"):
            return
        active = 0 <= self._selected < len(self._regions)
        region = self._regions[self._selected] if active else {}
        editable = active and not region.get("locked", False)
        self._clothing_region_label.setText(
            f"Selected: {region.get('name', 'None')} · "
            f"{region.get('width', 0)} × {region.get('height', 0)} px"
            if active else "Select an unlocked region in Regions."
        )
        guides = region.get("fold_guides", []) if active else []
        self._fold_guide_list.blockSignals(True)
        self._fold_guide_list.clear()
        for index, guide in enumerate(guides):
            start, end = guide["start"], guide["end"]
            self._fold_guide_list.addItem(
                f"Fold {index + 1}: ({start[0]:.0%}, {start[1]:.0%}) → "
                f"({end[0]:.0%}, {end[1]:.0%}) · {guide['strength']:+.0f}%"
            )
        self._fold_guide_list.blockSignals(False)
        for control in (
            *(item for pair in self._fold_guide_controls for item in pair),
            self._fold_guide_strength,
        ):
            control.setEnabled(editable)
        self._btn_add_fold_guide.setEnabled(editable and len(guides) < 32)
        has_guide = editable and bool(guides)
        self._btn_update_fold_guide.setEnabled(
            has_guide and self._fold_guide_list.currentRow() >= 0
        )
        self._btn_remove_fold_guide.setEnabled(
            has_guide and self._fold_guide_list.currentRow() >= 0
        )
        self._btn_fit_fold_guides.setEnabled(
            has_guide and self._material is not None
        )
        self._btn_clothing_smart_apply.setEnabled(editable)

    def _select_fold_guide(self, index: int) -> None:
        if not (0 <= self._selected < len(self._regions)):
            self._refresh_clothing_guides()
            return
        guides = self._regions[self._selected].get("fold_guides", [])
        if 0 <= index < len(guides):
            guide = guides[index]
            for controls, point in zip(
                self._fold_guide_controls, (guide["start"], guide["end"]),
            ):
                for control, value in zip(controls, point):
                    control.setValue(round(value * 100))
            self._fold_guide_strength.setValue(round(guide["strength"]))
        self._refresh_clothing_guides()

    def _fold_guide_control_value(self) -> dict:
        start = self._fold_guide_controls[0]
        end = self._fold_guide_controls[1]
        return {
            "start": [start[0].value() / 100, start[1].value() / 100],
            "end": [end[0].value() / 100, end[1].value() / 100],
            "strength": self._fold_guide_strength.value(),
        }

    def _commit_fold_guides(self, message: str) -> None:
        self._refresh_clothing_guides()
        self._push_history()
        self._schedule_autosave()
        self._schedule_material_preview()
        self._set_status(message)

    def _add_fold_guide(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        region = self._regions[self._selected]
        if region.get("locked", False):
            self._set_status("Unlock the selected clothing region before editing guides.")
            return
        guide = self._fold_guide_control_value()
        try:
            build_fold_guided_sampling_mesh(
                self._default_sampling_mesh_values(),
                self._material_mesh_rows.value(),
                self._material_mesh_columns.value(),
                [guide],
                region=region,
            )
        except ValueError as error:
            self._set_status(f"Fold guide rejected: {error}")
            return
        guides = region.setdefault("fold_guides", [])
        if len(guides) >= 32:
            self._set_status("A clothing region can contain at most 32 fold guides.")
            return
        guides.append(guide)
        self._fold_guide_list.setCurrentRow(len(guides) - 1)
        self._commit_fold_guides("Added editable clothing fold guide.")

    def _update_fold_guide(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        guides = self._regions[self._selected].get("fold_guides", [])
        index = self._fold_guide_list.currentRow()
        if not 0 <= index < len(guides):
            return
        guide = self._fold_guide_control_value()
        try:
            build_fold_guided_sampling_mesh(
                self._default_sampling_mesh_values(),
                self._material_mesh_rows.value(),
                self._material_mesh_columns.value(),
                [guide],
                region=self._regions[self._selected],
            )
        except ValueError as error:
            self._set_status(f"Fold guide rejected: {error}")
            return
        guides[index] = guide
        self._fold_guide_list.setCurrentRow(index)
        self._commit_fold_guides("Updated editable clothing fold guide.")

    def _remove_fold_guide(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        guides = self._regions[self._selected].get("fold_guides", [])
        index = self._fold_guide_list.currentRow()
        if not 0 <= index < len(guides):
            return
        del guides[index]
        if not guides:
            self._regions[self._selected].pop("fold_guides", None)
        self._refresh_clothing_guides()
        self._push_history()
        self._schedule_autosave()
        self._set_status("Removed clothing fold guide.")

    def _fit_fabric_to_fold_guides(self) -> None:
        if (not self._require_image() or self._material is None
                or not 0 <= self._selected < len(self._regions)):
            return
        region = self._regions[self._selected]
        if region.get("locked", False):
            self._set_status("Unlock the selected clothing region before fitting fabric.")
            return
        guides = region.get("fold_guides", [])
        if not guides:
            self._set_status("Add at least one fold guide before fitting fabric.")
            return
        if self._material_mesh_rows.value() < 3:
            self._material_mesh_rows.setValue(3)
        if self._material_mesh_columns.value() < 3:
            self._material_mesh_columns.setValue(3)
        rows, columns = (
            self._material_mesh_rows.value(), self._material_mesh_columns.value()
        )
        try:
            points = build_fold_guided_sampling_mesh(
                self._default_sampling_mesh_values(), rows, columns, guides,
                region=region,
            )
            self._validate_sampling_candidate(points, rows, columns)
        except ValueError as error:
            self._set_status(f"Fold-guided fabric fit failed: {error}")
            return
        self._build_sampling_mesh_controls(points, self._default_sampling_mesh_pins())
        self._material_mesh_custom.setChecked(True)
        self._material_mapping.setCurrentIndex(
            self._material_mapping.findData("silhouette_mesh")
        )
        self._material_shading.setChecked(True)
        self._material_neutralize_shading.setChecked(False)
        self._material_live_preview.setChecked(True)
        self._schedule_material_preview()
        self._set_status(
            "Fold-aware fabric preview ready. Review the contour-constrained mapping "
            "and preserved source shading before applying."
        )

    def _build_seam_panel(self) -> QWidget:
        page, layout = self._page("Correct opposite atlas edges or manually pair edges from two regions.")
        self._btn_linked_edge_dialog = self._button(
            "Correct edges across image copies…",
            self._open_linked_edge_dialog, layout,
        )
        self._btn_linked_edge_dialog.setToolTip(
            "Open a separate two-image preview and PNG-copy export. "
            "It does not edit this atlas or its undo history."
        )
        self._btn_workspace_seams = self._button(
            "Link seams across workspace…",
            self._open_workspace_seam_dialog, layout,
        )
        self._btn_workspace_seams.setAccessibleName(
            "Link and correct seams across workspace atlases"
        )
        self._btn_workspace_seams.setAccessibleDescription(
            "Queue cross-atlas region-edge links and correct them together "
            "with shared corner averaging and locked-region protection."
        )
        self._btn_workspace_seams.setEnabled(False)
        self._linked_first_region = QComboBox()
        self._linked_second_region = QComboBox()
        self._linked_first_edge = QComboBox()
        self._linked_second_edge = QComboBox()
        for edge in ("left", "right", "top", "bottom"):
            self._linked_first_edge.addItem(edge.title(), edge)
            self._linked_second_edge.addItem(edge.title(), edge)
        link_form = QFormLayout()
        link_form.addRow("First region", self._linked_first_region)
        link_form.addRow("First edge", self._linked_first_edge)
        link_form.addRow("Second region", self._linked_second_region)
        link_form.addRow("Second edge", self._linked_second_edge)
        layout.addLayout(link_form)
        self._linked_reverse = QCheckBox("Reverse edge alignment")
        layout.addWidget(self._linked_reverse)
        self._btn_blend_pair = self._button("Blend paired region edges", self._correct_linked_region_edges, layout)
        self._btn_queue_link = self._button("Queue edge link", self._queue_linked_region_edge, layout)
        self._seam_link_list = QListWidget()
        self._seam_link_list.setMaximumHeight(110)
        layout.addWidget(self._seam_link_list)
        link_actions = QHBoxLayout()
        self._btn_remove_link = self._button("Remove queued link", self._remove_queued_seam_link, link_actions)
        self._btn_clear_links = self._button("Clear queued links", self._clear_queued_seam_links, link_actions)
        layout.addLayout(link_actions)
        self._btn_blend_links = self._button("Blend queued links together", self._blend_queued_seam_links, layout)
        self._wrap_horizontal = QCheckBox("Wrap left ↔ right")
        self._wrap_vertical = QCheckBox("Wrap top ↔ bottom")
        self._wrap_horizontal.setChecked(True)
        self._wrap_vertical.setChecked(True)
        self._seam_width = QSpinBox()
        self._seam_width.setRange(1, 1024)
        self._seam_width.setValue(8)
        self._seam_strength = QSpinBox()
        self._seam_strength.setRange(0, 100)
        self._seam_strength.setValue(100)
        layout.addWidget(self._wrap_horizontal)
        layout.addWidget(self._wrap_vertical)
        form = QFormLayout()
        form.addRow("Blend distance (px)", self._seam_width)
        form.addRow("Strength %", self._seam_strength)
        layout.addLayout(form)
        self._btn_correct_wrap = self._button("Correct wrapping edges", self._correct_seams, layout)
        info = QLabel(
            "Queued links blend together from one source snapshot; shared corners "
            "are averaged symmetrically and locked-region pixels stay unchanged. "
            "Automatic confidence scoring and topology-aware 3D correction "
            "are not included."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        for combo in (self._linked_first_region, self._linked_second_region,
                      self._linked_first_edge, self._linked_second_edge):
            combo.currentIndexChanged.connect(self._update_seam_controls)
        self._seam_link_list.currentRowChanged.connect(self._update_seam_controls)
        self._wrap_horizontal.toggled.connect(self._update_seam_controls)
        self._wrap_vertical.toggled.connect(self._update_seam_controls)
        self._update_seam_controls()
        return page

    def _update_seam_controls(self, *_args) -> None:
        image_ready = self._working_image is not None
        first = self._linked_first_region.currentData()
        second = self._linked_second_region.currentData()
        pair_ready = (image_ready and type(first) is int and type(second) is int
                      and 0 <= first < len(self._regions)
                      and 0 <= second < len(self._regions)
                      and not self._regions[first].get("locked")
                      and not self._regions[second].get("locked"))
        if pair_ready:
            pair_ready = self._seam_endpoints_are_compatible(
                self._regions[first], self._linked_first_edge.currentData(),
                self._regions[second], self._linked_second_edge.currentData())
        self._btn_queue_link.setEnabled(pair_ready)
        self._btn_blend_pair.setEnabled(pair_ready)
        self._btn_remove_link.setEnabled(self._seam_link_list.currentRow() >= 0)
        self._btn_clear_links.setEnabled(bool(self._seam_links))
        self._btn_blend_links.setEnabled(image_ready and bool(self._seam_links))
        self._btn_correct_wrap.setEnabled(
            image_ready and (self._wrap_horizontal.isChecked() or
                             self._wrap_vertical.isChecked()))

    @staticmethod
    def _seam_endpoints_are_compatible(first, first_edge, second, second_edge):
        bounds = ("x", "y", "width", "height")
        same_box = all(first.get(key) == second.get(key) for key in bounds)
        opposite = {"left": "right", "right": "left",
                    "top": "bottom", "bottom": "top"}
        return not same_box or opposite.get(first_edge) == second_edge

    def _refresh_linked_region_choices(self) -> None:
        for combo in (self._linked_first_region, self._linked_second_region):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Select region…", -1)
            for index, region in enumerate(self._regions):
                label = region["name"]
                if region.get("group"):
                    label = f"{region['group']} / {label}"
                if region.get("locked"):
                    label = f"🔒 {label}"
                combo.addItem(label, index)
            combo.blockSignals(False)
        self._refresh_queued_seam_link_list()

    def _refresh_queued_seam_link_list(self) -> None:
        if not hasattr(self, "_seam_link_list"):
            return
        self._seam_link_list.clear()
        self._seam_links = self._validated_seam_links(self._seam_links)
        for first_index, first_edge, second_index, second_edge, reverse in self._seam_links:
            first = self._regions[first_index]["name"]
            second = self._regions[second_index]["name"]
            alignment = "reversed" if reverse else "forward"
            self._seam_link_list.addItem(
                f"{first} · {first_edge} ↔ {second} · {second_edge} ({alignment})"
            )
        self._update_seam_controls()

    def _validated_seam_links(self, records) -> list[tuple[int, str, int, str, bool]]:
        if type(records) is not list:
            return []
        valid = []
        for record in records:
            if type(record) not in (list, tuple) or len(record) != 5:
                continue
            first, first_edge, second, second_edge, reverse = record
            if (type(first) is int and 0 <= first < len(self._regions)
                    and type(second) is int and 0 <= second < len(self._regions)
                    and type(first_edge) is str and first_edge in ("left", "right", "top", "bottom")
                    and type(second_edge) is str and second_edge in ("left", "right", "top", "bottom")
                    and type(reverse) is bool):
                valid.append((first, first_edge, second, second_edge, reverse))
        return valid

    def _queue_linked_region_edge(self) -> None:
        first_index = self._linked_first_region.currentData()
        second_index = self._linked_second_region.currentData()
        if (type(first_index) is not int or type(second_index) is not int
                or not 0 <= first_index < len(self._regions)
                or not 0 <= second_index < len(self._regions)):
            self._set_status("Choose two atlas regions before queuing an edge link.")
            return
        if (self._regions[first_index].get("locked")
                or self._regions[second_index].get("locked")):
            self._set_status("Unlock both regions before queuing their edge link.")
            return
        if not self._seam_endpoints_are_compatible(
                self._regions[first_index], self._linked_first_edge.currentData(),
                self._regions[second_index], self._linked_second_edge.currentData()):
            self._set_status("Choose opposite edges for a self-connected region.")
            return
        self._seam_links.append((
            first_index,
            self._linked_first_edge.currentData(),
            second_index,
            self._linked_second_edge.currentData(),
            self._linked_reverse.isChecked(),
        ))
        self._refresh_queued_seam_link_list()
        self._push_history()
        self._set_status(f"Queued {len(self._seam_links)} seam link(s).")
        self._schedule_autosave()

    def _remove_queued_seam_link(self) -> None:
        row = self._seam_link_list.currentRow()
        if 0 <= row < len(self._seam_links):
            self._seam_links.pop(row)
            self._refresh_queued_seam_link_list()
            self._push_history()
            self._schedule_autosave()

    def _clear_queued_seam_links(self, *, record_history: bool = True) -> None:
        changed = bool(self._seam_links)
        self._seam_links.clear()
        self._refresh_queued_seam_link_list()
        if changed:
            if record_history:
                self._push_history()
            self._schedule_autosave()

    def _blend_queued_seam_links(self) -> None:
        if not self._require_image():
            return
        if not self._seam_links:
            self._set_status("Queue at least one edge link before blending.")
            return
        protected = None
        corrected = None
        try:
            protected = build_locked_region_mask(
                self._working_image.size, self._regions
            )
            links = [
                (
                    self._regions[first_index], first_edge,
                    self._regions[second_index], second_edge, reverse,
                )
                for first_index, first_edge, second_index, second_edge, reverse
                in self._seam_links
            ]
            corrected = correct_linked_edges_many(
                self._working_image,
                links,
                blend_width=self._seam_width.value(),
                strength=self._seam_strength.value() / 100,
                protected=protected,
            )
            self._working_image = corrected
            corrected = None
            self._after_image_change(
                f"Blended {len(links)} queued seam link(s) together; locked pixels, "
                "alpha, and UV placement are preserved."
            )
        except Exception as error:
            self._show_error("Multi-edge seam correction failed", error)
        finally:
            if protected is not None:
                protected.close()
            if corrected is not None:
                corrected.close()

    def _build_tiling_panel(self) -> QWidget:
        page, layout = self._page("Preview the current atlas repeated in a grid.")
        self._tile_columns = QSpinBox()
        self._tile_columns.setRange(1, 8)
        self._tile_columns.setValue(3)
        self._tile_rows = QSpinBox()
        self._tile_rows.setRange(1, 8)
        self._tile_rows.setValue(3)
        self._tile_mirror_x = QCheckBox("Mirror alternate columns")
        self._tile_mirror_y = QCheckBox("Mirror alternate rows")
        self._tile_radial = QCheckBox("Radial symmetry preview")
        self._tile_radial_segments = QSpinBox()
        self._tile_radial_segments.setRange(2, 32)
        self._tile_radial_segments.setValue(8)
        form = QFormLayout()
        form.addRow("Columns", self._tile_columns)
        form.addRow("Rows", self._tile_rows)
        form.addRow("", self._tile_mirror_x)
        form.addRow("", self._tile_mirror_y)
        form.addRow("", self._tile_radial)
        form.addRow("Radial sectors", self._tile_radial_segments)
        layout.addLayout(form)
        self._btn_tile_preview = self._button("Show repeated preview", self._show_tiling_preview, layout)
        self._btn_restore_atlas = self._button("Return to atlas", self._restore_atlas_view, layout)
        self._tile_columns.valueChanged.connect(self._refresh_tiling_preview_if_active)
        self._tile_rows.valueChanged.connect(self._refresh_tiling_preview_if_active)
        self._tile_mirror_x.toggled.connect(self._refresh_tiling_preview_if_active)
        self._tile_mirror_y.toggled.connect(self._refresh_tiling_preview_if_active)
        self._tile_radial.toggled.connect(self._update_radial_tiling_controls)
        self._tile_radial_segments.valueChanged.connect(self._refresh_tiling_preview_if_active)
        self._update_radial_tiling_controls()
        return page

    def _update_radial_tiling_controls(self, *_args) -> None:
        radial = self._tile_radial.isChecked()
        for control in (
            self._tile_columns, self._tile_rows,
            self._tile_mirror_x, self._tile_mirror_y,
        ):
            control.setEnabled(not radial)
        self._tile_radial_segments.setEnabled(radial)
        self._refresh_tiling_preview_if_active()

    def _build_reconstruction_panel(self) -> QWidget:
        page, layout = self._page("Rebuild regions at their original coordinates. No automatic repacking.")
        self._upscale = QSpinBox()
        self._upscale.setRange(1, 8)
        self._upscale.setValue(1)
        form = QFormLayout()
        form.addRow("Proportional upscale", self._upscale)
        layout.addLayout(form)
        self._btn_save_reconstruction = self._button("Save reconstructed PNG…", self._save_reconstruction, layout)
        self._btn_export_lod = self._button(
            "Export synchronized LOD variants…", self._export_texture_lods, layout,
        )
        self._btn_workspace_export_lod = self._button(
            "Export all workspace LOD variants…",
            self._export_workspace_texture_lods, layout,
        )
        self._btn_workspace_export_lod.setEnabled(False)
        self._btn_save_template = self._button("Save region template…", self._save_template_dialog, layout)
        return page

    def _export_texture_lods(self) -> None:
        if not self._require_image():
            return
        levels, accepted = QInputDialog.getInt(
            self, "Export texture LOD variants", "Number of halving levels",
            4, 1, MAX_TEXTURE_LOD_LEVELS,
        )
        if not accepted:
            return
        directory = QFileDialog.getExistingDirectory(
            self, "Choose a folder for texture LOD variants",
        )
        if not directory:
            return
        stem = Path(self._source_path).stem or "atlas"
        variants = []
        try:
            with _render_atlas(
                    self._working_image, self._regions, self._detail_layers, self._shading_layers) as atlas:
                variants = generate_texture_lod_variants(atlas, levels)
            destinations = [
                Path(directory) / f"{stem}_LOD{level:02d}.png"
                for level, _image in variants
            ]
            if any(path.exists() for path in destinations):
                raise FileExistsError(
                    "One or more LOD files already exist; choose another folder "
                    "or remove the existing variants."
                )
            for path, (_level, image) in zip(destinations, variants):
                save_texture_variant(image, path)
            self._set_status(
                f"Exported {len(variants)} synchronized LOD textures; the source "
                "atlas and UV layout were not changed."
            )
        except Exception as error:
            self._show_error("Texture LOD export failed", error)
        finally:
            for _level, image in variants:
                image.close()

    def _export_workspace_texture_lods(self) -> None:
        if (not self._atlas_workspace_path or self._workspace_atlas_id is None):
            self._set_status("Open a multi-atlas workspace before exporting workspace LODs.")
            return
        levels, accepted = QInputDialog.getInt(
            self, "Export workspace texture LODs", "Number of halving levels",
            4, 1, MAX_TEXTURE_LOD_LEVELS,
        )
        if not accepted:
            return
        image_format, accepted = QInputDialog.getItem(
            self, "Game texture format", "Alpha-capable format",
            ("PNG", "TGA"), 0, False,
        )
        if not accepted:
            return
        dimensions, accepted = QInputDialog.getItem(
            self, "Game texture dimensions", "Maximum exported side",
            ("2048", "4096", "8192", str(MAX_TEXTURE_EXPORT_DIMENSION)),
            2, False,
        )
        if not accepted:
            return
        layout_choice, accepted = QInputDialog.getItem(
            self, "Game texture layout", "Power-of-two texture dimensions",
            ("Allow rectangular dimensions", "Require power-of-two dimensions"),
            0, False,
        )
        if not accepted:
            return
        directory = QFileDialog.getExistingDirectory(
            self, "Choose a folder for workspace texture variants",
        )
        if not directory:
            return
        if not self._save_workspace_member():
            return

        max_dimension = int(dimensions)
        require_power_of_two = (
            layout_choice == "Require power-of-two dimensions"
        )
        exported = []
        try:
            workspace_path = Path(self._atlas_workspace_path).absolute()
            workspace = read_workspace(workspace_path)
            root = workspace_path.parent.resolve()
            before_manifest = workspace_path.read_bytes()
            project_snapshots = {}
            projects = {}
            members = []
            for atlas in workspace["atlases"]:
                project_path = (root / atlas["project"]).resolve()
                if not project_path.is_relative_to(root):
                    raise ValueError("Workspace project resolves outside the workspace")
                raw = self._workspace_project_bytes(project_path)
                project_snapshots[project_path] = raw
                project = _load_project_metadata(project_path)
                projects[atlas["id"]] = (project_path, project)
                members.append({
                    "atlas_id": atlas["id"], "name": atlas["project"],
                    "size": tuple(project["size"]),
                })
            plan = build_workspace_lod_export_plan(
                members, directory, levels, image_format=image_format,
                max_dimension=max_dimension,
                require_power_of_two=require_power_of_two,
            )
            plans_by_atlas = {}
            for item in plan:
                plans_by_atlas.setdefault(item["atlas_id"], []).append(item)
            for atlas_id, (project_path, project) in projects.items():
                if (workspace_path.read_bytes() != before_manifest
                        or self._workspace_project_bytes(project_path)
                        != project_snapshots[project_path]):
                    raise ValueError(
                        "Workspace or a project changed during LOD export"
                    )
                source = self._workspace_project_image(project)
                try:
                    with _render_atlas(
                            source, project["regions"],
                            project["settings"].get("details", []),
                            project["settings"].get("shading_layers", [])) as atlas:
                        variants = generate_texture_lod_variants(atlas, levels)
                    try:
                        expected = plans_by_atlas.get(atlas_id, [])
                        if len(variants) != len(expected):
                            raise ValueError(
                                "Generated LOD levels no longer match the validated export plan"
                            )
                        for item, (level, image) in zip(expected, variants):
                            if level != item["level"] or image.size != item["size"]:
                                raise ValueError(
                                    "Generated texture dimensions differ from the export plan"
                                )
                            save_texture_variant(
                                image, item["path"], image_format=image_format,
                                max_dimension=max_dimension,
                                require_power_of_two=require_power_of_two,
                            )
                            exported.append(item["path"])
                    finally:
                        for _level, image in variants:
                            image.close()
                finally:
                    source.close()
            if workspace_path.read_bytes() != before_manifest or any(
                    self._workspace_project_bytes(path) != original
                    for path, original in project_snapshots.items()):
                raise ValueError(
                    "Workspace source projects changed while exporting variants"
                )
            self._set_status(
                f"Exported {len(exported)} synchronized workspace textures "
                f"as {image_format}; source files and atlas placement were preserved."
            )
        except Exception as error:
            self._show_error(
                "Workspace texture export failed",
                f"{error}\n{len(exported)} validated output file(s) were already saved."
                if exported else error,
            )

    @staticmethod
    def _button(text: str, slot, layout) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(slot)
        button.setMinimumHeight(28)
        layout.addWidget(button)
        return button

    def _open_linked_edge_dialog(self) -> None:
        self._open_copy_dialog("_linked_edge_dialog", LinkedEdgeDialog)

    def _open_continuous_material_dialog(self) -> None:
        self._open_copy_dialog("_continuous_material_dialog", ContinuousMaterialDialog)

    def _open_copy_dialog(self, attribute: str, dialog_type) -> None:
        dialog = getattr(self, attribute)
        if dialog is None:
            dialog = dialog_type(self)
            setattr(self, attribute, dialog)

            def cleanup(_result):
                setattr(self, attribute, None)
                dialog.deleteLater()

            dialog.finished.connect(cleanup)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _setup_shortcuts(self) -> None:
        self._shortcuts = {}
        for shortcut_id, default, _description, _group in self.SHORTCUT_DEFS:
            key = self._settings.get_shortcut_binding(shortcut_id, default) if self._settings else default
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.undo if shortcut_id == "atlas_undo" else self.redo)
            self._shortcuts[shortcut_id] = shortcut

    @classmethod
    def shortcut_definitions(cls):
        return cls.SHORTCUT_DEFS

    def update_shortcut_binding(self, shortcut_id: str, key_sequence: str) -> None:
        shortcut = getattr(self, "_shortcuts", {}).get(shortcut_id)
        if shortcut is not None:
            shortcut.setKey(QKeySequence(key_sequence))

    def _set_status(self, text: str) -> None:
        self._status.setText(text)

    def dragEnterEvent(self, event):
        if _dropped_image_path(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if _dropped_image_path(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        path = _dropped_image_path(event.mimeData())
        if path:
            self._handle_dropped_image(path)
            event.acceptProposedAction()
        else:
            event.ignore()

    def _handle_dropped_image(self, path: str) -> None:
        if self._working_image is None:
            self.open_dropped_image(path)
            return
        choices = ("Import as material / replacement", "Open as a different atlas")
        choice, accepted = QInputDialog.getItem(
            self, "Dropped image", "How should this image be used?",
            choices, 0, False,
        )
        if not accepted:
            return
        if choice == choices[0]:
            self._inspector.setCurrentIndex(1)
            self._import_material_path(path)
        elif choice == choices[1]:
            self.open_dropped_image(path)

    def open_dropped_image(self, path: str) -> bool:
        """Open one local image dropped on the builder, protecting current work."""
        try:
            path = os.fspath(path)
            if (not isinstance(path, str) or Path(path).suffix.lower() not in SUPPORTED_READ
                    or not Path(path).is_file()):
                self._set_status("Drop one supported local image file.")
                return False
            image = _load_builder_import(path)
        except Exception as error:
            self._show_error("Cannot open dropped atlas", error)
            return False
        if not self._confirm_replace_open_atlas():
            image.close()
            return False
        try:
            self._load_atlas(path, image)
            image = None
        except Exception as error:
            image.close()
            self._show_error("Cannot open dropped atlas", error)
            return False
        return True

    def _confirm_replace_open_atlas(self) -> bool:
        return self._working_image is None or QMessageBox.question(
                self, "Replace open atlas",
                "Replace the open atlas or project? Unsaved work and local undo history "
                "will be lost.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _open_atlas(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Texture Atlas", self._asset_dialog_start(),
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.tim *.xnb);;All Files (*)",
        )
        if not path:
            return
        self._remember_asset_dialog_path(path)
        atlas = None
        try:
            atlas = _load_builder_import(path)
            if not self._confirm_replace_open_atlas():
                return
            self._load_atlas(path, atlas)
            atlas = None
        except Exception as error:
            self._show_error("Cannot open atlas", error)
        finally:
            if atlas is not None:
                atlas.close()

    def _load_atlas(self, path: str, image: Image.Image) -> None:
        if self._manual_project_save_pending():
            raise ValueError(
                "Wait for pending Atlas project saves to finish before replacing the atlas."
            )
        if self._material_drop_transaction is not None:
            self._restore_material_drop_transaction(
                "Material preview cancelled before loading another atlas."
            )
        if (image.width * image.height > MAX_DOCUMENT_PIXELS
                or (isinstance(image, TileDocument) and max(image.size) > MAX_DIMENSION)):
            image.close()
            raise ValueError(
                f"Atlas exceeds the {MAX_DIMENSION:,}-pixel-per-side document limit"
            )
        if (not isinstance(image, TileDocument)
                and image.width * image.height > MAX_ATLAS_PIXELS):
            image.close()
            raise ValueError(f"Atlas exceeds the {MAX_ATLAS_PIXELS:,}-pixel working limit")
        if isinstance(image, TileDocument):
            if image.mode != "RGBA":
                image.close()
                raise ValueError("Large Atlas PNG documents must use RGBA mode")
            source_image = working_image = image
        else:
            source_image = image.convert("RGBA")
            try:
                working_image = source_image.copy()
            except Exception:
                source_image.close()
                raise
        self._cancel_large_shading_preview(wait=True)
        self._autosave_timer.stop()
        self._cancel_project_saves()
        self._recovery_save_failed = False
        self._invalidate_detection_request()
        self._detection_cancel_message = ""
        self._clear_queued_seam_links(record_history=False)
        self._clear_brush_source()
        self._clear_history()
        if self._source_image is not None:
            self._source_image.close()
        if self._working_image is not None:
            self._working_image.close()
        if self._preview_image is not None:
            self._preview_image.close()
            self._preview_image = None
        self._preview_kind = None
        self._material_preview_timer.stop()
        self._source_path = path
        self._source_dimensions = source_image.size
        self._atlas_workspace_path = ""
        self._workspace_atlas_id = None
        self._workspace_region_ids_by_token = {}
        self._workspace_project_fingerprint = None
        self._workspace_clean_state = None
        self._btn_workspace_material.setEnabled(False)
        self._btn_workspace_seams.setEnabled(False)
        self._btn_workspace_export_lod.setEnabled(False)
        self._canvas.set_selection_enabled(False)
        self._source_image = source_image
        self._working_image = working_image
        self._large_shading_preview_displayed = False
        self._large_document_mode = isinstance(working_image, TileDocument) and (
            working_image.width * working_image.height > MAX_ATLAS_PIXELS
        )
        self._regions = []
        self._selected = -1
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        self._contour_sampling_records = []
        self._interior_sampling_records = []
        self._region_tokens = []
        self._detail_layers = []
        self._shading_layers = []
        self._refresh_details()
        self._refresh_shading()
        self._preview_image = None
        self._reset_history()
        self._refresh_region_list()
        self._update_large_document_controls()
        self._refresh_canvas()
        self._autosave_timer.stop()
        message = (
            f"Loaded {Path(path).name} · {image.width} × {image.height} · "
            "original UV placement preserved."
        )
        if self._large_document_mode:
            message += (
                " Tiled mode: resource-free color shading, region metadata, undo/redo, "
                "save, recovery and export are available; pixel tools, material, Details "
                "and workspace editing remain disabled."
            )
        self._set_status(message)
        if not isinstance(image, TileDocument):
            image.close()

    def _require_image(self) -> bool:
        if self._working_image is None:
            self._set_status("Open a texture atlas first.")
            return False
        return True

    def _detection_options(self) -> dict:
        return {
            "min_size": self._detect_min.value(),
            "alpha_threshold": self._detect_alpha.value(),
            "seam_tolerance": self._detect_tolerance.value() / 100,
            "opaque_gutters": self._detect_opaque_gutters.isChecked(),
            "opaque_color_tolerance": self._detect_color_tolerance.value(),
            "opaque_background_seeded": self._detect_border_seeded.isChecked(),
            "opaque_background_tolerance": self._detect_background_tolerance.value(),
            "opaque_gradient_tolerance": self._detect_gradient_tolerance.value(),
        }

    def _cancel_stale_detection(self, *_args) -> None:
        worker = self._detection_worker
        if (worker is not None and worker.isRunning()
                and self._detection_options() != self._detection_worker_options):
            self._invalidate_detection_request(
                "Detection settings changed; the previous result was discarded."
            )

    def _invalidate_detection_request(self, message="") -> None:
        self._detection_generation += 1
        worker = self._detection_worker
        if worker is not None and worker.isRunning():
            self._detection_cancel_message = message
            worker.cancel()

    def _cancel_detection(self) -> None:
        worker = self._detection_worker
        if worker is None or not worker.isRunning():
            return
        self._invalidate_detection_request(
            "Detection cancelled; existing regions and pending review were preserved."
        )
        self._btn_cancel_detection.setEnabled(False)
        self._set_status("Cancelling Atlas detection…")

    def _detection_completed(
        self, generation: int, regions, error: str, cancelled: bool,
    ) -> None:
        if self._close_after_detection:
            return
        if generation != self._detection_generation:
            if self._detection_cancel_message:
                self._set_status(self._detection_cancel_message)
                self._detection_cancel_message = ""
            return
        if self._working_image is None:
            return
        if cancelled:
            self._set_status(
                "Detection cancelled; existing regions and pending review were preserved."
            )
            return
        if error:
            self._show_error("Atlas detection failed", RuntimeError(error))
            return
        self._review_detection_regions(regions or [])

    def _detection_worker_finished(self) -> None:
        worker = self._detection_worker
        self._detection_worker = None
        self._detection_worker_options = None
        self._btn_cancel_detection.hide()
        self._btn_cancel_detection.setEnabled(True)
        self._btn_detect.setEnabled(True)
        if worker is not None:
            worker.deleteLater()
        if self._close_after_detection:
            self.close()

    def _review_detection_regions(self, regions: list[dict]) -> None:
        for region in regions:
            region.update(group="", locked=False)
        if not regions:
            self._set_status(
                "No candidate regions detected; existing regions, pending review "
                "and history are unchanged. Try manual selection or adjust "
                "detection settings."
            )
            return
        self._pending_detection_candidates = regions
        self._refresh_detection_review()
        if self._detect_review_candidates.isChecked():
            self._set_status(
                f"Review {len(regions)} candidate regions; current regions "
                "and history are unchanged until you accept."
            )
            return
        self._accept_detection_candidates()

    def _detect(self) -> None:
        if not self._require_image():
            return
        if self._detection_worker is not None and self._detection_worker.isRunning():
            return
        self._detection_generation += 1
        generation = self._detection_generation
        options = self._detection_options()
        if self._working_image.width * self._working_image.height >= _ASYNC_ATLAS_DETECTION_PIXELS:
            snapshot = self._working_image.copy()
            worker = _AtlasDetectionWorker(generation, snapshot, options, self)
            self._detection_worker = worker
            self._detection_worker_options = options
            self._detection_cancel_message = ""
            worker.result_ready.connect(self._detection_completed)
            worker.finished.connect(self._detection_worker_finished)
            self._btn_detect.setEnabled(False)
            self._btn_cancel_detection.setEnabled(True)
            self._btn_cancel_detection.show()
            self._set_status(
                f"Detecting regions in the background ({snapshot.width:,} × "
                f"{snapshot.height:,}); existing regions remain editable."
            )
            worker.start()
            return
        try:
            regions = detect_regions(self._working_image, **options)
            self._review_detection_regions(regions)
        except Exception as error:
            self._show_error("Atlas detection failed", error)

    def _refresh_detection_review(self) -> None:
        self._detection_review_list.clear()
        candidates = self._pending_detection_candidates
        if candidates is not None:
            for index, region in enumerate(candidates):
                bounds_only = not any(
                    region.get(key) is not None
                    for key in ("points", "contours", "mask_runs")
                )
                description = (
                    " · BOUNDS ONLY" if bounds_only else " · MASK"
                )
                item = QListWidgetItem(
                    f"{region['name']} · {region['width']} × {region['height']} "
                    f"at ({region['x']}, {region['y']}){description}"
                )
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setToolTip(
                    "No explicit pixel mask was returned. This preview shows only "
                    "the rectangular bounds, not a detected mask."
                    if bounds_only else
                    "This candidate has an explicit pixel mask; the atlas preview "
                    "shows that mask."
                )
                self._detection_review_list.addItem(item)
            if candidates:
                self._detection_review_list.setCurrentRow(0)
            else:
                self._canvas.set_detection_candidate_preview(None)
        else:
            self._canvas.set_detection_candidate_preview(None)
        visible = candidates is not None
        self._detection_review_group.setVisible(visible)
        self._update_detection_review_actions()

    def _update_detection_review_actions(self, *_args) -> None:
        count = sum(
            self._detection_review_list.item(row).checkState() == Qt.CheckState.Checked
            for row in range(self._detection_review_list.count())
        )
        total = self._detection_review_list.count()
        self._detection_review_count.setText(f"{count} of {total} candidates checked")
        self._btn_accept_detection.setEnabled(count > 0)
        self._btn_replace_detection.setEnabled(count > 0)
        self._btn_merge_detection.setEnabled(count >= 2)
        self._btn_refine_detection_alpha.setEnabled(
            any(
                self._detection_review_list.item(row).checkState() == Qt.CheckState.Checked
                and not any(
                    self._pending_detection_candidates[row].get(key) is not None
                    for key in ("points", "contours", "mask_runs")
                )
                for row in range(total)
            ) if self._pending_detection_candidates is not None else False
        )

    def _refine_detection_alpha(self) -> None:
        candidates = self._pending_detection_candidates
        if candidates is None or self._working_image is None:
            return
        chosen = [
            row for row in range(self._detection_review_list.count())
            if self._detection_review_list.item(row).checkState() == Qt.CheckState.Checked
            and not any(candidates[row].get(key) is not None
                        for key in ("points", "contours", "mask_runs"))
        ]
        area = sum(candidates[row]["width"] * candidates[row]["height"] for row in chosen)
        if area > _MAX_DETECTION_ALPHA_REFINE_PIXELS:
            self._set_status(
                "Alpha refinement exceeds the 16,000,000-pixel limit; "
                "check fewer candidates and try again."
            )
            return
        updates = {}
        try:
            threshold = self._detect_alpha.value()
            for row in chosen:
                region = candidates[row]
                x, y = region["x"], region["y"]
                width, height = region["width"], region["height"]
                if (any(type(v) is not int for v in (x, y, width, height))
                        or width < 1 or height < 1 or x < 0 or y < 0
                        or x + width > self._working_image.width
                        or y + height > self._working_image.height):
                    raise ValueError("Candidate bounds are invalid")
                with self._working_image.crop((x, y, x + width, y + height)) as crop:
                    with crop.getchannel("A") as alpha:
                        with alpha.point(lambda value: 255 if value > threshold else 0) as mask:
                            if mask.getextrema() != (0, 255):
                                continue
                            updates[row] = mask_runs_from_image(mask)
        except (ValueError, MemoryError) as error:
            self._set_status(f"Alpha refinement failed; review unchanged: {error}")
            return
        for row, runs in updates.items():
            candidates[row]["mask_runs"] = runs
            item = self._detection_review_list.item(row)
            item.setText(item.text().replace(" · BOUNDS ONLY", " · MASK"))
            item.setToolTip(
                "Mask derived from the current alpha threshold; source alpha is "
                "unchanged. Review the overlay before accepting."
            )
        self._preview_detection_candidate(self._detection_review_list.currentRow())
        self._update_detection_review_actions()
        self._set_status(
            f"Refined {len(updates)} checked candidates from alpha; existing "
            "regions and atlas pixels are unchanged until acceptance."
        )

    def _merge_detection_candidates(self) -> None:
        candidates = self._pending_detection_candidates
        if candidates is None or self._working_image is None:
            return
        checked = [
            row for row in range(self._detection_review_list.count())
            if self._detection_review_list.item(row).checkState() == Qt.CheckState.Checked
        ]
        if len(checked) < 2:
            return
        try:
            merged = merge_candidate_regions(
                [candidates[row] for row in checked], self._working_image.size,
            )
        except (ValueError, MemoryError) as error:
            self._set_status(f"Candidate merge failed; review unchanged: {error}")
            return
        merged.update(name=candidates[checked[0]]["name"], group="", locked=False)
        checked_set = set(checked)
        remaining = [
            region for row, region in enumerate(candidates) if row not in checked_set
        ]
        insertion = checked[0]
        remaining.insert(insertion, merged)
        self._pending_detection_candidates = remaining
        self._refresh_detection_review()
        for row in range(len(remaining)):
            if row != insertion:
                self._detection_review_list.item(row).setCheckState(Qt.CheckState.Unchecked)
        self._detection_review_list.setCurrentRow(insertion)
        self._set_status(
            f"Merged {len(checked)} candidates for review; existing regions and "
            "atlas pixels are unchanged until acceptance."
        )

    def _preview_detection_candidate(self, row: int) -> None:
        candidates = self._pending_detection_candidates
        if candidates is None or not 0 <= row < len(candidates):
            self._canvas.set_detection_candidate_preview(None)
            return
        region = candidates[row]
        if self._working_image is None:
            self._canvas.set_detection_candidate_preview(None)
            return
        preview = None
        mask = None
        alpha = None
        mask_path = False
        try:
            width, height = region["width"], region["height"]
            x, y = region["x"], region["y"]
            if any(type(value) is not int for value in (x, y, width, height)):
                raise ValueError("Invalid candidate bounds")
            if (width < 1 or height < 1 or x < 0 or y < 0
                    or x + width > self._working_image.width
                    or y + height > self._working_image.height):
                raise ValueError("Candidate bounds are outside the atlas")
            shape_fields = [
                key for key in ("points", "contours", "mask_runs")
                if region.get(key) is not None
            ]
            if not shape_fields:
                path = QPainterPath()
                path.addRect(QRectF(x, y, width, height))
                bounds_only = True
            else:
                if len(shape_fields) != 1:
                    raise ValueError("Candidate contains conflicting mask data")
                if width * height > _MAX_DETECTION_PREVIEW_PIXELS:
                    if shape_fields != ["mask_runs"]:
                        raise OverflowError("Candidate mask is too large to preview")
                    runs = region["mask_runs"]
                    _validate_mask_runs(runs, (width, height))
                    path = QPainterPath()
                    for row, left, right in runs:
                        path.addRect(QRectF(x + left, y + row, right - left, 1))
                    bounds_only = False
                    mask_path = True
                else:
                    mask = _region_shape_mask((width, height), region)
                    if mask is None:
                        raise ValueError("Candidate mask could not be constructed")
                    preview = Image.new("RGBA", (width, height), (255, 174, 56, 0))
                    alpha = mask.point(lambda value: value * 112 // 255)
                    preview.putalpha(alpha)
            if preview is None:
                self._canvas.set_detection_candidate_preview(
                    path, bounds_only=bounds_only, mask_path=mask_path
                )
            else:
                self._canvas.set_detection_candidate_preview(preview, (x, y))
        except (KeyError, TypeError, ValueError):
            self._canvas.set_detection_candidate_preview(None)
            item = self._detection_review_list.item(row)
            if item is not None and " · MASK" in item.text():
                item.setText(item.text().replace(" · MASK", " · MASK UNAVAILABLE"))
                item.setToolTip("The candidate mask is invalid and cannot be previewed.")
            return
        except OverflowError:
            self._canvas.set_detection_candidate_preview(None)
            item = self._detection_review_list.item(row)
            if item is not None:
                item.setText(item.text().replace(" · MASK", " · MASK TOO COMPLEX"))
                item.setToolTip(
                    "This mask exceeds the 4,000,000-pixel canvas preview limit; "
                    "no mask overlay is shown."
                )
            return
        finally:
            for resource in (mask, alpha, preview):
                if resource is not None:
                    resource.close()

    def _accept_detection_candidates(self, *, replace: bool = False) -> None:
        candidates = self._pending_detection_candidates
        if candidates is None:
            return
        selected = []
        for row in range(self._detection_review_list.count()):
            item = self._detection_review_list.item(row)
            index = item.data(Qt.ItemDataRole.UserRole)
            if (item.checkState() == Qt.CheckState.Checked
                    and type(index) is int and 0 <= index < len(candidates)):
                selected.append(copy.deepcopy(candidates[index]))
        if not selected:
            self._set_status("No candidates checked; existing regions are unchanged.")
            return
        retained = [
            region for region in self._regions
            if not replace or region.get("locked", False)
        ]
        if len(retained) + len(selected) > MAX_REGIONS:
            self._set_status(f"Cannot exceed {MAX_REGIONS:,} regions; select fewer candidates.")
            return
        if replace and self._workspace_atlas_id is not None and any(
                not region.get("locked", False)
                and self._workspace_region_ids_by_token.get(self._region_token(region))
                is not None for region in self._regions):
            self._set_status(
                "Cannot replace workspace-bound regions through detection: their IDs "
                "may be used by links or landmarks. Add candidates instead."
            )
            return
        if replace and self._regions:
            if QMessageBox.question(
                    self, "Replace unlocked regions",
                    "Replace all unlocked regions with the checked candidates? "
                    "Their metadata and queued seam links may be removed. Locked "
                    "regions are retained. This change can be undone.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
        if replace:
            old_to_new = {
                index: new_index for new_index, index in enumerate(
                    index for index, region in enumerate(self._regions)
                    if region.get("locked", False)
                )
            }
            self._seam_links = [
                (old_to_new[a], side_a, old_to_new[b], side_b, reverse)
                for a, side_a, b, side_b, reverse in self._seam_links
                if a in old_to_new and b in old_to_new
            ]
        names = {region["name"] for region in retained}
        next_name = 1
        for region in selected:
            while f"Region {next_name}" in names:
                next_name += 1
            region["name"] = f"Region {next_name}"
            names.add(region["name"])
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        self._regions = retained + selected
        if replace:
            self._refresh_queued_seam_link_list()
        self._selected = len(retained)
        self._after_region_change(
            f"{'Replaced unlocked regions with' if replace else 'Added'} "
            f"{len(selected)} detection candidates.", clear_links=False,
        )

    def _discard_detection_candidates(self) -> None:
        if self._pending_detection_candidates is None:
            return
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        self._set_status(
            "Discarded detection candidates; current regions and history are unchanged."
        )

    def _start_rectangle_selection(self) -> None:
        if not self._require_image():
            return
        mode = self._selection_mode.currentData()
        self._canvas.set_selection_mode(mode)
        self._canvas.set_selection_enabled(True)
        if mode == "polygon":
            self._set_status("Click polygon corners; double-click or right-click to finish the island selection.")
        elif mode == "freehand":
            self._set_status("Drag around the island to draw a freehand region mask.")
        else:
            self._set_status("Drag a rectangle around an atlas island. Drag outside the image is clipped.")

    def _add_region_from_selection(
        self, x: int, y: int, width: int, height: int,
    ) -> None:
        if self._working_image is None:
            return
        self._canvas.set_selection_enabled(False)
        self._regions.append({
            "name": f"Region {len(self._regions) + 1}",
            "group": "", "locked": False,
            "x": x, "y": y, "width": width, "height": height,
        })
        self._selected = len(self._regions) - 1
        self._after_region_change("Added manual region.")

    def _add_region_from_polygon(self, geometry: dict) -> None:
        if self._working_image is None:
            return
        self._canvas.set_selection_enabled(False)
        self._regions.append({
            "name": f"Region {len(self._regions) + 1}",
            "group": "", "locked": False, **geometry,
        })
        self._selected = len(self._regions) - 1
        self._after_region_change("Added polygon/freehand mask region.")

    def _select_seed_color_region(self, *, material_candidate: bool = False) -> None:
        if not self._require_image():
            return
        dialog = SeedColorRegionDialog(self)
        finished = False
        try:
            if material_candidate:
                dialog.texture_mode.setChecked(True)
                dialog.color_tolerance.setValue(24)
            dialog.load_button.setEnabled(False)
            self._register_seed_dialog_tooltips(dialog)
            with self._working_image.copy() as selection_image:
                with build_locked_region_mask(
                        selection_image.size, self._regions) as protected:
                    with ImageChops.invert(protected) as allowed:
                        with selection_image.getchannel("A") as alpha:
                            with ImageChops.multiply(alpha, allowed) as selectable:
                                selection_image.putalpha(selectable)
                dialog.set_image(selection_image)
            dialog.status.setText(
                "Click an unlocked pixel. Locked regions are excluded from selection."
            )
            result = dialog.exec()
            finished = True
            if result != QDialog.DialogCode.Accepted:
                return
            geometry = dialog.selected_region()
            if not geometry or not geometry.get("mask_runs"):
                return
            confidence = dialog.selected_confidence()
            self._canvas.set_selection_enabled(False)
            candidate_number = sum(
                region.get("group") == "Material"
                for region in self._regions
            ) + 1
            self._regions.append({
                "name": (
                    f"Material candidate {candidate_number}" if material_candidate
                    else f"Region {len(self._regions) + 1}"
                ),
                "group": "Material" if material_candidate else "",
                "locked": False, **geometry,
            })
            self._selected = len(self._regions) - 1
            self._after_region_change(
                "Added reviewed material candidate "
                f"({confidence}% heuristic confidence)." if material_candidate
                else "Added connected color region."
            )
        except Exception as error:
            self._show_error("Cannot select connected color region", error)
        finally:
            if not finished:
                dialog.reject()
            dialog.deleteLater()

    def _split_region_by_seed(self) -> None:
        if (not self._require_image()
                or not 0 <= self._selected < len(self._regions)):
            return
        parent = self._regions[self._selected]
        if parent.get("locked", False):
            self._set_status("Unlock the selected region before splitting it.")
            return
        dialog = SeedColorRegionDialog(self, allow_manual_correction=False)
        finished = False
        try:
            dialog.load_button.setEnabled(False)
            self._register_seed_dialog_tooltips(dialog)
            dialog.set_image(self._working_image)
            dialog.setWindowTitle(f"Split {parent['name']} by Seed")
            dialog.status.setText(
                "Click a pixel inside the selected region. Only its connected color "
                "component will become a new region."
            )
            result = dialog.exec()
            finished = True
            if result != QDialog.DialogCode.Accepted:
                return
            seed = dialog.selected_seed()
            if seed is None:
                return
            updated_parent, child = split_region_geometry(
                self._working_image, parent, seed,
                color_tolerance=dialog.color_tolerance.value(),
                alpha_tolerance=dialog.alpha_tolerance.value(),
                gradient_tolerance=(
                    dialog.gradient_tolerance.value()
                    if dialog.gradient_mode.isChecked() else None
                ),
                texture_tolerance=(
                    dialog.texture_tolerance.value()
                    if dialog.texture_mode.isChecked() else None
                ),
            )
            child["name"] = f"{parent['name']} part"
            base_name = child["name"]
            suffix = 2
            names = {item["name"].casefold() for item in self._regions}
            while child["name"].casefold() in names:
                child["name"] = f"{base_name} {suffix}"
                suffix += 1
            self._regions[self._selected] = updated_parent
            self._regions.append(child)
            self._selected = len(self._regions) - 1
            self._after_region_change(
                f"Split {parent['name']} into disjoint connected regions."
            )
        except Exception as error:
            self._show_error("Cannot split atlas region", error)
        finally:
            if not finished:
                dialog.reject()
            dialog.deleteLater()

    def _register_seed_dialog_tooltips(self, dialog) -> None:
        if self._tooltip_manager is None:
            return
        for widget, key in (
            (dialog.canvas, "atlas_seed_canvas"),
            (dialog.color_tolerance, "atlas_seed_color_tolerance"),
            (dialog.alpha_tolerance, "atlas_seed_alpha_tolerance"),
            (dialog.gradient_mode, "atlas_seed_gradient_mode"),
            (dialog.gradient_tolerance, "atlas_seed_gradient_tolerance"),
            (dialog.texture_mode, "atlas_seed_texture_mode"),
            (dialog.texture_tolerance, "atlas_seed_texture_tolerance"),
            (dialog.connectivity, "atlas_seed_connectivity"),
            (dialog.manual_mode, "atlas_seed_manual_mode"),
            (dialog.manual_brush, "atlas_seed_manual_brush"),
            (dialog.sensitivity, "atlas_seed_sensitivity"),
            (dialog.candidates, "atlas_seed_candidates"),
            (dialog.reject_candidate_button, "atlas_seed_reject_candidate"),
        ):
            self._tooltip_manager.register(widget, key)

    def _select_region(self, index: int) -> None:
        transaction = self._material_drop_transaction
        if (transaction is not None
                and index != transaction["target_index"]):
            self._restore_material_drop_transaction(
                "Material preview cancelled because the selected region changed."
            )
        self._selected = index if 0 <= index < len(self._regions) else -1
        self._update_region_filter()
        self._update_region_controls()
        self._refresh_interior_sampling_controls()
        self._refresh_canvas()
        self._schedule_material_preview()

    def _refresh_region_list(self) -> None:
        self._region_list.blockSignals(True)
        self._region_list.clear()
        for region in self._regions:
            label = region["name"]
            if region.get("group"):
                label = f"{region['group']} / {label}"
            if region.get("locked"):
                label = "🔒 " + label
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, region["name"])
            item.setToolTip(
                f"{label}\n{region['width']} × {region['height']} at "
                f"({region['x']}, {region['y']})"
            )
            self._region_list.addItem(item)
        self._region_list.setCurrentRow(self._selected)
        self._region_list.blockSignals(False)
        self._update_region_filter()
        self._update_region_controls()
        self._refresh_linked_region_choices()
        self._refresh_project_browser()

    def _update_region_filter(self, *_args) -> None:
        query = self._region_filter.text().strip().casefold()
        lock_filter = self._region_lock_filter.currentData()
        visible = 0
        selected_hidden = False
        was_blocked = self._region_list.blockSignals(True)
        for index, region in enumerate(self._regions):
            name = region.get("name", "").casefold()
            group = region.get("group", "").casefold()
            locked = bool(region.get("locked", False))
            matches = (
                (not query or query in name or query in group)
                and (lock_filter == "all"
                     or (lock_filter == "locked") == locked)
            )
            self._region_list.item(index).setHidden(not matches)
            visible += int(matches)
            selected_hidden |= index == self._selected and not matches
        self._region_list.setCurrentRow(self._selected)
        self._region_list.blockSignals(was_blocked)
        summary = f"{visible} of {len(self._regions)} regions shown"
        if selected_hidden:
            summary += " · selected region hidden by filter"
        self._region_filter_summary.setText(summary)

    def _update_region_controls(self) -> None:
        active = 0 <= self._selected < len(self._regions)
        region = self._regions[self._selected] if active else {}
        self._updating_region_fields = True
        self._region_name.setText(region.get("name", ""))
        self._region_group.setText(region.get("group", ""))
        for key, spin in self._region_spins.items():
            spin.setMaximum(
                self._working_image.width if key in ("x", "width") and self._working_image else
                self._working_image.height if self._working_image else 8192
            )
            spin.setValue(region.get(key, 0))
        self._region_locked.setChecked(bool(region.get("locked", False)))
        self._updating_region_fields = False
        editable = active and not region.get("locked", False)
        self._btn_split_region.setEnabled(editable)
        self._contour_editing.setEnabled(
            editable and any(
                isinstance(region.get(key), list)
                for key in ("points", "mask_runs", "contours")
            )
        )
        self._region_name.setEnabled(editable)
        self._region_group.setEnabled(editable)
        for spin in self._region_spins.values():
            spin.setEnabled(editable)
        self._region_locked.setEnabled(active)
        self._btn_duplicate.setEnabled(active)
        self._btn_delete.setEnabled(editable)
        self._btn_extract_selected.setEnabled(active and self._working_image is not None)
        self._btn_replace_selected.setEnabled(editable and self._working_image is not None)
        self._refresh_clothing_guides()
        self._update_material_action_state()
        self._update_inspector_guidance()
        self._refresh_contextual_properties()

    def _commit_region_fields(self, *_args) -> None:
        if self._updating_region_fields or not 0 <= self._selected < len(self._regions):
            return
        region = self._regions[self._selected]
        if region.get("locked", False) and not self._region_locked.isChecked():
            pass
        values = {key: spin.value() for key, spin in self._region_spins.items()}
        values["width"] = max(1, values["width"])
        values["height"] = max(1, values["height"])
        if self._working_image and (
            values["x"] + values["width"] > self._working_image.width
            or values["y"] + values["height"] > self._working_image.height
        ):
            self._set_status("Region dimensions must remain within the atlas.")
            return
        points = region.get("points")
        resized_mask_runs = None
        resized_contours = None
        old_width, old_height = region["width"], region["height"]
        if (region.get("mask_runs") is not None
                and (values["width"], values["height"]) != (old_width, old_height)):
            try:
                resized_mask_runs = resize_region_mask_runs(
                    region, (values["width"], values["height"])
                )
            except ValueError as error:
                self._set_status(f"Region shape could not be resized: {error}")
                return
        if (region.get("contours") is not None
                and (values["width"], values["height"]) != (old_width, old_height)):
            try:
                resized_contours = resize_region_contours(
                    region, (values["width"], values["height"])
                )
            except ValueError as error:
                self._set_status(f"Region shape could not be resized: {error}")
                return
        if points is not None:
            region["points"] = [
                [
                    min(values["width"] - 1, round(
                        point[0] * max(0, values["width"] - 1)
                        / max(1, old_width - 1)
                    )),
                    min(values["height"] - 1, round(
                        point[1] * max(0, values["height"] - 1)
                        / max(1, old_height - 1)
                    )),
                ]
                for point in points
            ]
        region["name"] = self._region_name.text().strip() or f"Region {self._selected + 1}"
        region["group"] = self._region_group.text().strip()
        region["locked"] = self._region_locked.isChecked()
        region.update(values)
        if resized_mask_runs is not None:
            region["mask_runs"] = resized_mask_runs
        if resized_contours is not None:
            region["contours"] = resized_contours
        self._push_history()
        self._refresh_region_list()
        self._refresh_canvas()
        self._schedule_autosave()

    def _move_region_vertex(
        self, region_index: int, point_index: int, x: int, y: int,
    ) -> None:
        if (region_index != self._selected
                or not 0 <= region_index < len(self._regions)):
            return
        region = self._regions[region_index]
        if (region.get("locked", False)
                or not isinstance(region.get("points"), list)
                or not 0 <= point_index < len(region["points"])):
            return
        region["points"][point_index] = [x, y]

    def _move_region_contour_vertex(
        self, region_index: int, contour_index: int, point_index: int,
        x: int, y: int,
    ) -> None:
        if (region_index != self._selected
                or not 0 <= region_index < len(self._regions)):
            return
        region = self._regions[region_index]
        if region.get("locked", False):
            return
        if isinstance(region.get("points"), list):
            if contour_index == 0 and 0 <= point_index < len(region["points"]):
                region["points"][point_index] = [x, y]
            return
        if "contours" not in region:
            runs = region.get("mask_runs")
            if not isinstance(runs, list):
                return
            try:
                region["contours"] = mask_runs_to_contours(
                    runs, (region["width"], region["height"])
                )
            except ValueError as error:
                self._set_status(f"Region contour could not be edited: {error}")
                return
            del region["mask_runs"]
        contours = region["contours"]
        if (not 0 <= contour_index < len(contours)
                or not 0 <= point_index < len(contours[contour_index])):
            return
        contours[contour_index][point_index] = [x, y]

    def _finish_region_vertex_drag(self, changed: bool) -> None:
        if not changed:
            return
        self._push_history()
        self._set_status(
            "Updated region contour; atlas pixels and source alpha were not changed."
        )
        self._schedule_autosave()

    def _duplicate_region(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        duplicate = copy.deepcopy(self._regions[self._selected])
        duplicate["name"] += " copy"
        duplicate["locked"] = False
        self._regions.append(duplicate)
        self._selected = len(self._regions) - 1
        self._after_region_change("Duplicated selected region without moving its UVs.")

    def _delete_region(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        if self._regions[self._selected].get("locked", False):
            self._set_status("Unlock this region before deleting it.")
            return
        del self._regions[self._selected]
        self._selected = min(self._selected, len(self._regions) - 1)
        self._after_region_change("Removed region metadata; atlas pixels were not changed.")

    def _load_material(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Material / Replacement Texture", self._asset_dialog_start(),
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.tim *.xnb);;All files (*)",
        )
        if not path:
            return
        self._remember_asset_dialog_path(path)
        self._import_material_path(path)

    def _import_material_path(self, path: str) -> None:
        if self._load_material_path(path):
            asset = self._import_library_asset_path(path, image_kind="material")
            if asset is not None:
                self._set_status(
                    f"Material “{asset['name']}” loaded and added to Asset Library. "
                    "Select an unlocked region, preview, and apply."
                )

    def _load_material_path(self, path: str) -> bool:
        try:
            with _load_import_image(path) as image:
                material = image.convert("RGBA")
            if self._material is not None:
                self._material.close()
            self._material = material
            self._material_name.setText(f"{Path(path).name} · {material.width} × {material.height}")
            self._refresh_clothing_guides()
            self._btn_workspace_material.setEnabled(
                self._workspace_atlas_id is not None
            )
            self._update_material_action_state()
            self._update_inspector_guidance()
            self._set_status("Material loaded. Select an island to preview and apply.")
            self._schedule_material_preview()
            self._refresh_project_browser()
            return True
        except Exception as error:
            self._show_error("Cannot open material", error)
            return False

    def _smart_apply_material(self) -> None:
        if not self._require_image():
            return
        selectable = [
            (index, region)
            for index, region in enumerate(self._regions)
            if not region.get("locked", False)
        ]
        if not selectable:
            self._set_status("Add or unlock an atlas region before using Smart Apply.")
            return
        labels = [
            f"{index + 1}: {region.get('name') or f'Region {index + 1}'}"
            for index, region in selectable
        ]
        selected_label, accepted = QInputDialog.getItem(
            self, "Smart Apply · Select region", "Unlocked atlas region",
            labels, next(
                (position for position, (index, _region) in enumerate(selectable)
                 if index == self._selected), 0,
            ), False,
        )
        if not accepted:
            return
        position = labels.index(selected_label)
        region_index, region = selectable[position]
        use_loaded_material = False
        if self._material is not None:
            material_choices = ("Use loaded material or fabric asset", "Choose another image…")
            choice, accepted = QInputDialog.getItem(
                self, "Smart Apply · Choose material",
                "Material source", material_choices, 0, False,
            )
            if not accepted:
                return
            use_loaded_material = choice == material_choices[0]
        if not use_loaded_material:
            path, _ = QFileDialog.getOpenFileName(
                self, "Smart Apply · Choose material", "",
                "Images (*.png *.tif *.tiff *.bmp *.webp *.jpg *.jpeg)",
            )
            if not path:
                return
            if not self._load_material_path(path):
                return

        self._region_list.setCurrentRow(region_index)
        self._material_scope.setCurrentIndex(
            self._material_scope.findData("selected")
        )
        self._material_opacity.setValue(100)
        self._material_scale.setValue(1.0)
        self._material_rotation.setValue(0)
        self._material_offset_x.setValue(0)
        self._material_offset_y.setValue(0)
        self._material_bend_x.setValue(0)
        self._material_bend_y.setValue(0)
        self._material_repeat.setChecked(False)
        self._material_variation.setValue(0)
        self._material_shading.setChecked(True)
        self._material_neutralize_shading.setChecked(False)
        self._material_mirror_x.setChecked(False)
        self._material_mirror_y.setChecked(False)
        self._material_direction.setValue(0)

        try:
            direction = suggest_material_direction(region)
        except (TypeError, ValueError, MemoryError):
            direction = None
        if direction is not None:
            self._material_direction.setValue(direction)

        try:
            curved_flow = suggest_curved_material_flow(region)
        except (TypeError, ValueError, MemoryError):
            curved_flow = []
        fold_guides = region.get("fold_guides", [])
        if fold_guides:
            if self._material_mesh_rows.value() < 3:
                self._material_mesh_rows.setValue(3)
            if self._material_mesh_columns.value() < 3:
                self._material_mesh_columns.setValue(3)
            rows = self._material_mesh_rows.value()
            columns = self._material_mesh_columns.value()
            try:
                fold_points = build_fold_guided_sampling_mesh(
                    self._default_sampling_mesh_values(), rows, columns,
                    fold_guides, region=region,
                )
                build_silhouette_mapping_triangles(
                    region, fold_points, rows, columns,
                )
            except ValueError as error:
                self._set_status(f"Saved fold guides could not fit this region: {error}")
                return
            self._build_sampling_mesh_controls(
                fold_points, self._default_sampling_mesh_pins(),
            )
            self._material_mesh_custom.setChecked(True)
        mapping = (
            "silhouette_mesh" if curved_flow or fold_guides else "planar"
        )
        self._material_mapping.setCurrentIndex(
            self._material_mapping.findData(mapping)
        )
        self._material_live_preview.setChecked(True)
        self._inspector.setCurrentIndex(1)

        flow_message = ""
        if fold_guides:
            flow_message = f" Applied {len(fold_guides)} saved fold guide(s)."
        elif curved_flow and not self._auto_fit_curved_flow():
            flow_message = f" {self._status.text()}"
        self._material_preview_timer.stop()
        self._show_material_preview(
            success_message=(
                "Smart Apply preview ready. Adjust the mapping if needed, then apply "
                "to commit this reversible atlas edit." + flow_message
            )
        )

    @staticmethod
    def _default_material_points(region: dict) -> tuple:
        width, height = region["width"] - 1, region["height"] - 1
        return ((0, 0), (width, 0), (width, height), (0, height))

    def _material_custom_points_changed(self, checked: bool) -> None:
        if (checked and 0 <= self._selected < len(self._regions)
                and all(spin.value() == 0 for point in self._material_points for spin in point)):
            for controls, values in zip(
                self._material_points, self._default_material_points(self._regions[self._selected])
            ):
                for control, value in zip(controls, values):
                    control.setValue(value)
        self._material_mapping_changed()

    def _build_mesh_controls(self) -> None:
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        self._material_mesh_controls.clear()
        self._material_mesh_points = []
        for grid_y in range(1, rows - 1):
            for grid_x in range(1, columns - 1):
                default = [grid_x / (columns - 1), grid_y / (rows - 1)]
                pair = []
                row_widget = QWidget()
                row_layout = QVBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                point_label = QLabel(f"Mesh {grid_y}:{grid_x}")
                point_label.setMinimumWidth(0)
                point_label.setSizePolicy(
                    QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
                )
                row_layout.addWidget(point_label)
                for axis, value in enumerate(default):
                    axis_layout = QHBoxLayout()
                    axis_layout.setContentsMargins(0, 0, 0, 0)
                    axis_label = QLabel("X" if axis == 0 else "Y")
                    axis_layout.addWidget(axis_label)
                    spin = QDoubleSpinBox()
                    spin.setRange(0, 1)
                    spin.setDecimals(4)
                    spin.setSingleStep(0.01)
                    spin.setValue(value)
                    spin.setMinimumWidth(0)
                    spin.setSizePolicy(
                        QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
                    )
                    spin.setAccessibleName(
                        f"Mesh row {grid_y} column {grid_x} {'X' if axis == 0 else 'Y'}"
                    )
                    spin.valueChanged.connect(self._schedule_material_preview)
                    spin.valueChanged.connect(self._schedule_autosave)
                    pair.append(spin)
                    axis_layout.addWidget(spin, 1)
                    row_layout.addLayout(axis_layout)
                self._material_mesh_points.append(tuple(pair))
                item = QListWidgetItem()
                item.setSizeHint(QSize(0, row_widget.sizeHint().height()))
                self._material_mesh_controls.addItem(item)
                self._material_mesh_controls.setItemWidget(item, row_widget)

    def _default_sampling_mesh_values(self) -> list[list[float]]:
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        return [
            [x / (columns - 1), y / (rows - 1)]
            for y in range(rows) for x in range(columns)
        ]

    def _default_sampling_mesh_pins(self) -> list[bool]:
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        return [
            y in (0, rows - 1) and x in (0, columns - 1)
            for y in range(rows) for x in range(columns)
        ]

    def _build_sampling_mesh_controls(self, values=None, pins=None) -> None:
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        values = values or self._default_sampling_mesh_values()
        pins = pins or self._default_sampling_mesh_pins()
        if len(values) != rows * columns:
            values = self._default_sampling_mesh_values()
        if len(pins) != rows * columns:
            pins = self._default_sampling_mesh_pins()
        while self._material_sampling_layout.count():
            item = self._material_sampling_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._material_sampling_points = []
        self._material_sampling_values = [list(point) for point in values]
        self._last_valid_sampling_values = [list(point) for point in values]
        self._material_sampling_pins = list(pins)
        self._material_sampling_rows = rows
        self._material_sampling_columns = columns
        previous = self._material_sampling_selection.blockSignals(True)
        try:
            self._material_sampling_selection.clear()
            for y in range(rows):
                for x in range(columns):
                    self._material_sampling_selection.addItem(
                        f"Row {y + 1}, column {x + 1}", y * columns + x
                    )
        finally:
            self._material_sampling_selection.blockSignals(previous)
        for index, (y, x) in enumerate(
            (y, x) for y in range(rows) for x in range(columns)
        ):
            pair = []
            for axis, value in enumerate(values[index]):
                spin = QDoubleSpinBox()
                spin.setRange(0, 1)
                spin.setDecimals(4)
                spin.setSingleStep(0.01)
                spin.setValue(value)
                spin.setAccessibleName(
                    f"Sampling mesh row {y + 1} column {x + 1} "
                    f"{'U' if axis == 0 else 'V'}"
                )
                spin.valueChanged.connect(
                    lambda _value, point_index=index:
                    self._sampling_mesh_point_changed(point_index)
                )
                spin.valueChanged.connect(self._schedule_autosave)
                pair.append(spin)
                self._material_sampling_layout.addWidget(spin, y, x * 2 + axis)
            self._material_sampling_points.append(tuple(pair))
        default_selection = (rows // 2) * columns + columns // 2
        self._material_sampling_selection.setCurrentIndex(
            min(default_selection, rows * columns - 1)
        )
        self._sync_sampling_mesh_selection(
            self._material_sampling_selection.currentIndex()
        )

    def _sampling_mesh_point_changed(self, index: int) -> None:
        if getattr(self, "_updating_sampling_mesh", False):
            return
        if (not 0 <= index < len(self._material_sampling_points)
                or self._material_sampling_pins[index]):
            return
        values = [list(point) for point in self._material_sampling_values]
        values[index] = [
            spin.value() for spin in self._material_sampling_points[index]
        ]
        try:
            self._validate_sampling_candidate(
                values, self._material_mesh_rows.value(), self._material_mesh_columns.value()
            )
        except ValueError as error:
            self._updating_sampling_mesh = True
            try:
                for control, value in zip(
                    self._material_sampling_points[index],
                    self._last_valid_sampling_values[index],
                ):
                    previous = control.blockSignals(True)
                    control.setValue(value)
                    control.blockSignals(previous)
            finally:
                self._updating_sampling_mesh = False
            self._set_status(f"Sampling handle rejected: {error}")
            return
        self._material_sampling_values = values
        self._last_valid_sampling_values = [list(point) for point in values]
        if not self._material_mesh_custom.isChecked():
            self._material_mesh_custom.setChecked(True)
        self._schedule_material_preview()

    def _sync_sampling_mesh_selection(self, index: int) -> None:
        valid = 0 <= index < len(self._material_sampling_points)
        pinned = valid and self._material_sampling_pins[index]
        previous = self._material_sampling_pin.blockSignals(True)
        try:
            self._material_sampling_pin.setChecked(bool(pinned))
        finally:
            self._material_sampling_pin.blockSignals(previous)
        enabled = (
            self._material_mapping.currentData() == "silhouette_mesh"
            and self._material_mesh_custom.isChecked()
        )
        self._material_sampling_pin.setEnabled(
            enabled and valid and not (
                index in (
                    0,
                    self._material_mesh_columns.value() - 1,
                    (self._material_mesh_rows.value() - 1)
                    * self._material_mesh_columns.value(),
                    self._material_mesh_rows.value()
                    * self._material_mesh_columns.value() - 1,
                )
            )
        )
        for point_index, pair in enumerate(self._material_sampling_points):
            for control in pair:
                control.setEnabled(
                    enabled and not self._material_sampling_pins[point_index]
                )

    def _set_sampling_mesh_pin(self, pinned: bool) -> None:
        index = self._material_sampling_selection.currentIndex()
        if (not 0 <= index < len(self._material_sampling_pins)
                or index >= len(self._material_sampling_points)):
            return
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        corners = {
            0, columns - 1, (rows - 1) * columns, rows * columns - 1,
        }
        if index in corners and not pinned:
            self._material_sampling_pin.setChecked(True)
            return
        self._material_sampling_pins[index] = bool(pinned)
        self._sync_sampling_mesh_selection(index)
        self._schedule_autosave()

    def _select_sampling_mesh_point(self, index: int) -> None:
        if self._material_mapping.currentData() == "silhouette_mesh":
            if self._contour_sampling_edit.isChecked():
                self._contour_sampling_selection.setCurrentIndex(index)
            else:
                self._material_sampling_selection.setCurrentIndex(index)

    def _reset_sampling_mesh(self) -> None:
        values = self._default_sampling_mesh_values()
        try:
            self._validate_sampling_candidate(
                values, self._material_mesh_rows.value(), self._material_mesh_columns.value()
            )
        except ValueError as error:
            self._set_status(f"Sampling mesh reset rejected: {error}")
            return
        pins = self._default_sampling_mesh_pins()
        self._build_sampling_mesh_controls(values, pins)
        self._material_mesh_custom.setChecked(False)
        self._schedule_material_preview()
        self._schedule_autosave()

    def _resize_sampling_mesh_controls(self, *_args) -> None:
        old_rows = getattr(self, "_material_sampling_rows", 0)
        old_columns = getattr(self, "_material_sampling_columns", 0)
        old_values = getattr(self, "_material_sampling_values", [])
        old_pins = getattr(self, "_material_sampling_pins", [])
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        values = self._default_sampling_mesh_values()
        pins = self._default_sampling_mesh_pins()
        if (old_rows >= 2 and old_columns >= 2
                and len(old_values) == old_rows * old_columns):
            old_grid = [
                old_values[y * old_columns:(y + 1) * old_columns]
                for y in range(old_rows)
            ]
            for y in range(rows):
                source_y = y * (old_rows - 1) / max(1, rows - 1)
                y0 = int(source_y)
                y1 = min(old_rows - 1, y0 + 1)
                fy = source_y - y0
                for x in range(columns):
                    source_x = x * (old_columns - 1) / max(1, columns - 1)
                    x0 = int(source_x)
                    x1 = min(old_columns - 1, x0 + 1)
                    fx = source_x - x0
                    index = y * columns + x
                    for axis in (0, 1):
                        top = old_grid[y0][x0][axis] * (1 - fx) + old_grid[y0][x1][axis] * fx
                        bottom = old_grid[y1][x0][axis] * (1 - fx) + old_grid[y1][x1][axis] * fx
                        values[index][axis] = top * (1 - fy) + bottom * fy
                    if len(old_pins) == old_rows * old_columns:
                        nearest_y = round(source_y)
                        nearest_x = round(source_x)
                        pins[index] = old_pins[nearest_y * old_columns + nearest_x]
            for y in range(rows):
                values[y * columns][0] = 0
                values[y * columns + columns - 1][0] = 1
            for x in range(columns):
                values[x][1] = 0
                values[(rows - 1) * columns + x][1] = 1
            values[0] = [0, 0]
            values[columns - 1] = [1, 0]
            values[(rows - 1) * columns] = [0, 1]
            values[-1] = [1, 1]
        if not getattr(self, "_restoring_mesh_settings", False):
            try:
                self._validate_sampling_candidate(values, rows, columns)
            except ValueError as error:
                for control, old in ((self._material_mesh_rows, old_rows),
                                     (self._material_mesh_columns, old_columns),
                                     (self._material_mesh_resolution, old_rows)):
                    previous = control.blockSignals(True)
                    control.setValue(old)
                    control.blockSignals(previous)
                self._sampling_resize_rejected = True
                self._set_status(f"Sampling mesh resize rejected: {error}")
                return
        self._sampling_resize_rejected = False
        self._build_sampling_mesh_controls(values, pins)
        self._material_sampling_rows = rows
        self._material_sampling_columns = columns

    def _refresh_sampling_mesh_visibility(self, *_args) -> None:
        visible = self._material_mapping.currentData() == "silhouette_mesh"
        self._material_sampling_scroll.setVisible(visible)
        self._material_sampling_selection.setVisible(visible)
        self._material_sampling_pin.setVisible(visible)
        self._btn_reset_sampling_mesh.setVisible(visible)
        for control in (self._contour_sampling_edit, self._contour_sampling_selection,
                        self._contour_sampling_pin, self._contour_sampling_reset):
            control.setVisible(visible)

    @staticmethod
    def _contour_region_identity(region):
        return {key: copy.deepcopy(region[key]) for key in
                ("x", "y", "width", "height", "points", "contours", "mask_runs")
                if key in region}

    def _region_token(self, region):
        for existing, token in self._region_tokens:
            if existing is region:
                return token
        self._next_region_token += 1
        self._region_tokens.append((region, self._next_region_token))
        return self._next_region_token

    def _contour_record(self, create=False):
        if not 0 <= self._selected < len(self._regions):
            return None
        region = self._regions[self._selected]
        identity = self._contour_region_identity(region)
        token = self._region_token(region)
        for record in self._contour_sampling_records:
            if record["_token"] == token and record["region"] == identity:
                return record
        if create:
            live_tokens = {self._region_token(current) for current in self._regions}
            live_tokens.update(token for snapshot in self._history_region_tokens for token in snapshot)
            self._contour_sampling_records = [
                record for record in self._contour_sampling_records
                if record["_token"] in live_tokens
            ]
            if len(self._contour_sampling_records) >= 64:
                stale = next((record for record in self._contour_sampling_records
                              if not any(
                                  record["_token"] == self._region_token(current)
                                  and record["region"] == self._contour_region_identity(current)
                                  for current in self._regions)), None)
                if stale is None:
                    raise ValueError("Too many contour sampling regions; reset one first")
                self._contour_sampling_records.remove(stale)
                self._set_status("Discarded an old contour sampling history record.")
            record = {"region": identity, "handles": [], "_token": token}
            self._contour_sampling_records.append(record)
            return record
        return None

    def _interior_sampling_record(self, create=False):
            if not 0 <= self._selected < len(self._regions):
                return None
            region = self._regions[self._selected]
            identity = self._contour_region_identity(region)
            token = self._region_token(region)
            for record in self._interior_sampling_records:
                if record["_token"] == token and record["region"] == identity:
                    return record
            if not create:
                return None
            current = {
                self._region_token(item): self._contour_region_identity(item)
                for item in self._regions
            }
            self._interior_sampling_records = [
                record for record in self._interior_sampling_records
                if current.get(record["_token"]) == record["region"]
            ]
            if len(self._interior_sampling_records) >= 64:
                raise ValueError("Too many interior sampling regions; reset one first")
            record = {"region": identity, "handles": [], "_token": token}
            self._interior_sampling_records.append(record)
            return record

    def _interior_handle_entries(self, *, pixel_influence=False):
            record = self._interior_sampling_record()
            if record is None or not 0 <= self._selected < len(self._regions):
                return []
            region = self._regions[self._selected]
            extent = min(region["width"], region["height"])
            return [
                [
                    *handle["point"], *handle["uv"],
                    handle["influence"] * extent / 100 if pixel_influence else handle["influence"],
                ]
                for handle in record["handles"]
            ]

    def _saved_interior_sampling(self):
            saved = []
            for record in self._interior_sampling_records:
                for index, region in enumerate(self._regions):
                    if (record["_token"] == self._region_token(region)
                            and record["region"] == self._contour_region_identity(region)):
                        saved.append({
                            "index": index,
                            "region": copy.deepcopy(record["region"]),
                            "handles": copy.deepcopy(record["handles"]),
                        })
                        break
            return saved

    def _preset_interior_handles(self):
            record = self._interior_sampling_record()
            region = self._regions[self._selected] if 0 <= self._selected < len(self._regions) else None
            if record is None or region is None:
                return []
            width, height = max(1, region["width"] - 1), max(1, region["height"] - 1)
            return [
                [
                    handle["point"][0] / width, handle["point"][1] / height,
                    *handle["uv"], handle["influence"], handle["pinned"],
                ]
                for handle in record["handles"]
            ]

    def _restore_preset_interior_handles(
            self, values, *, refresh_preview=True, schedule_autosave=True):
            if not 0 <= self._selected < len(self._regions):
                if values:
                    raise ValueError("Select a silhouette region before applying interior handles")
                return
            region = self._regions[self._selected]
            candidate = [
                {
                    "point": [
                        round(item[0] * (region["width"] - 1), 3),
                        round(item[1] * (region["height"] - 1), 3),
                    ],
                    "uv": [item[2], item[3]],
                    "influence": item[4],
                    "pinned": item[5],
                }
                for item in values
            ]
            if candidate:
                self._validate_interior_handles(region, candidate)
            existing = self._interior_sampling_record()
            if existing is not None:
                self._interior_sampling_records.remove(existing)
            if candidate:
                record = self._interior_sampling_record(create=True)
                record["handles"] = candidate
            self._refresh_interior_sampling_controls()
            if refresh_preview:
                self._schedule_material_preview()
            if schedule_autosave:
                self._schedule_autosave()

    def _current_sampling_base(self):
            return (
                self._material_sampling_values if self._material_mesh_custom.isChecked()
                else self._default_sampling_mesh_values()
            )

    def _validate_interior_handles(self, region, handles):
            from ..core.texture_atlas import build_silhouette_mapping_triangles
            return build_silhouette_mapping_triangles(
                region, self._current_sampling_base(),
                self._material_mesh_rows.value(), self._material_mesh_columns.value(),
                self._contour_overrides(), self._interior_handle_entries_for(handles, region),
            )

    @staticmethod
    def _interior_handle_entries_for(handles, region):
            extent = min(region["width"], region["height"])
            return [
                [*item["point"], *item["uv"], item["influence"] * extent / 100]
                for item in handles
            ]

    def _refresh_interior_sampling_controls(self):
            record = self._interior_sampling_record()
            handles = record["handles"] if record else []
            index = min(max(self._interior_sampling_selection.currentIndex(), 0),
                        len(handles) - 1) if handles else -1
            previous = self._interior_sampling_selection.blockSignals(True)
            try:
                self._interior_sampling_selection.clear()
                for handle_index, item in enumerate(handles):
                    x, y = item["point"]
                    self._interior_sampling_selection.addItem(
                        f"Handle {handle_index + 1} ({x:g}, {y:g})"
                    )
                self._interior_sampling_selection.setCurrentIndex(index)
            finally:
                self._interior_sampling_selection.blockSignals(previous)
            valid = 0 <= index < len(handles)
            self._updating_interior_sampling = True
            try:
                for control, checked in (
                    (self._interior_sampling_pin, handles[index]["pinned"] if valid else False),
                ):
                    previous = control.blockSignals(True)
                    control.setChecked(checked)
                    control.blockSignals(previous)
                previous = self._interior_sampling_influence.blockSignals(True)
                self._interior_sampling_influence.setValue(
                    handles[index]["influence"] if valid else 25
                )
                self._interior_sampling_influence.blockSignals(previous)
            finally:
                self._updating_interior_sampling = False
            editable = (
                self._interior_sampling_edit.isChecked()
                and self._material_mapping.currentData() == "silhouette_mesh"
                and self._material_scope.currentData() == "selected"
                and 0 <= self._selected < len(self._regions)
                and not self._regions[self._selected].get("locked", False)
            )
            self._interior_sampling_selection.setEnabled(valid and editable)
            self._interior_sampling_pin.setEnabled(valid and editable)
            self._interior_sampling_influence.setEnabled(valid and editable)
            self._btn_delete_interior_sampling.setEnabled(valid and editable)
            self._btn_reset_interior_sampling.setEnabled(bool(handles) and editable)

    def _update_interior_sampling_controls(self, *_args):
            enabled = (
                self._interior_sampling_edit.isChecked()
                and self._material_mapping.currentData() == "silhouette_mesh"
                and self._material_scope.currentData() == "selected"
                and 0 <= self._selected < len(self._regions)
                and not self._regions[self._selected].get("locked", False)
            )
            for control in (
                self._interior_sampling_selection, self._interior_sampling_pin,
                self._interior_sampling_influence, self._btn_delete_interior_sampling,
                self._btn_reset_interior_sampling, self._btn_suggest_flow_handles,
                self._btn_auto_curved_flow,
            ):
                control.setVisible(self._material_mapping.currentData() == "silhouette_mesh")
            self._btn_suggest_flow_handles.setEnabled(
                self._material_mapping.currentData() == "silhouette_mesh"
                and self._material_scope.currentData() == "selected"
                and 0 <= self._selected < len(self._regions)
                and not self._regions[self._selected].get("locked", False)
            )
            self._btn_auto_curved_flow.setEnabled(
                self._btn_suggest_flow_handles.isEnabled()
            )
            self._canvas._free_material_handle_edit = enabled
            self._refresh_interior_sampling_controls()

    def _canvas_material_point_selected(self, index):
            if index >= self._canvas._free_material_handle_start:
                free_index = index - self._canvas._free_material_handle_start
                if 0 <= free_index < self._interior_sampling_selection.count():
                    self._interior_sampling_selection.setCurrentIndex(free_index)
                return
            self._select_sampling_mesh_point(index)

    def _sync_interior_sampling_selection(self, index):
            self._refresh_interior_sampling_controls()
            if index >= 0:
                self._schedule_material_preview()

    def _add_interior_material_handle(self, x, y):
            if (not self._interior_sampling_edit.isChecked()
                    or self._material_mapping.currentData() != "silhouette_mesh"
                    or not 0 <= self._selected < len(self._regions)):
                return
            region = self._regions[self._selected]
            if region.get("locked", False):
                return
            point = [round(x, 3), round(y, 3)]
            existing = self._interior_sampling_record()
            if len(existing["handles"] if existing else []) >= 256:
                self._set_status("Interior mapping supports at most 256 free handles.")
                return
            values = self._current_sampling_base()
            uv = self._contour_default_uv(point, region, values)
            candidate = copy.deepcopy(existing["handles"] if existing else [])
            candidate.append({
                "point": point, "uv": [round(uv[0], 6), round(uv[1], 6)],
                "pinned": False, "influence": 25.0,
            })
            try:
                self._validate_interior_handles(region, candidate)
            except (TypeError, ValueError, OverflowError) as error:
                self._set_status(f"Interior handle rejected: {error}")
                return
            try:
                record = existing or self._interior_sampling_record(create=True)
            except ValueError as error:
                self._set_status(str(error))
                return
            if record is None:
                return
            record["handles"] = candidate
            self._refresh_interior_sampling_controls()
            self._interior_sampling_selection.setCurrentIndex(len(candidate) - 1)
            self._canvas.set_free_material_handles(
                [item["point"] for item in candidate],
                len(candidate) - 1,
                enabled=True,
            )
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()

    def _move_interior_material_handle(self, index, x, y):
            record = self._interior_sampling_record()
            if record is None or not 0 <= index < len(record["handles"]):
                return
            handle = record["handles"][index]
            region = self._regions[self._selected]
            previous_point = handle["point"]
            if region.get("locked", False) or handle["pinned"]:
                canvas_index = self._canvas._free_material_handle_start + index
                if canvas_index < len(self._canvas._material_handles):
                    self._canvas._material_handles[canvas_index].setPos(
                        region["x"] + previous_point[0], region["y"] + previous_point[1]
                    )
                return
            point = [round(x, 3), round(y, 3)]
            candidate = copy.deepcopy(record["handles"])
            candidate[index]["point"] = point
            try:
                self._validate_interior_handles(region, candidate)
            except (TypeError, ValueError, OverflowError) as error:
                canvas_index = self._canvas._free_material_handle_start + index
                if canvas_index < len(self._canvas._material_handles):
                    self._canvas._material_handles[canvas_index].setPos(
                        region["x"] + previous_point[0], region["y"] + previous_point[1]
                    )
                self._set_status(f"Interior handle rejected; last valid mapping retained: {error}")
                return
            if point != previous_point:
                record["handles"] = candidate
                self._interior_drag_changed = True
                self._refresh_interior_sampling_controls()
                self._schedule_material_preview()
                self._schedule_autosave()

    def _finish_interior_material_drag(self, _index, changed):
            if changed and getattr(self, "_interior_drag_changed", False):
                self._push_history()
            self._interior_drag_changed = False

    def _pin_interior_sampling(self, pinned):
            if getattr(self, "_updating_interior_sampling", False):
                return
            record = self._interior_sampling_record()
            index = self._interior_sampling_selection.currentIndex()
            if (record is None or not 0 <= index < len(record["handles"])
                    or self._regions[self._selected].get("locked", False)):
                return
            record["handles"][index]["pinned"] = bool(pinned)
            self._push_history()
            self._refresh_interior_sampling_controls()
            self._schedule_autosave()

    def _set_interior_sampling_influence(self, value):
            if getattr(self, "_updating_interior_sampling", False):
                return
            record = self._interior_sampling_record()
            index = self._interior_sampling_selection.currentIndex()
            if (record is None or not 0 <= index < len(record["handles"])
                    or self._regions[self._selected].get("locked", False)):
                return
            candidate = copy.deepcopy(record["handles"])
            candidate[index]["influence"] = float(value)
            try:
                self._validate_interior_handles(self._regions[self._selected], candidate)
            except (TypeError, ValueError, OverflowError) as error:
                self._set_status(f"Influence rejected; last valid mapping retained: {error}")
                self._refresh_interior_sampling_controls()
                return
            record["handles"] = candidate
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()

    def _delete_interior_sampling_handle(self):
            record = self._interior_sampling_record()
            index = self._interior_sampling_selection.currentIndex()
            if (record is None or not 0 <= index < len(record["handles"])
                    or self._regions[self._selected].get("locked", False)):
                return
            record["handles"].pop(index)
            if not record["handles"]:
                self._interior_sampling_records.remove(record)
            self._refresh_interior_sampling_controls()
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()

    def _reset_interior_sampling_handles(self):
            record = self._interior_sampling_record()
            if record is None or self._regions[self._selected].get("locked", False):
                return
            self._interior_sampling_records.remove(record)
            self._refresh_interior_sampling_controls()
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()

    def _suggest_flow_handles(self):
            if (not 0 <= self._selected < len(self._regions)
                    or self._regions[self._selected].get("locked", False)
                    or self._material_scope.currentData() != "selected"):
                return
            region = self._regions[self._selected]
            try:
                suggestions = suggest_material_flow_handles(region)
                direction = suggest_material_direction(region)
            except (TypeError, ValueError, MemoryError) as error:
                self._set_status(f"Could not suggest material flow handles: {error}")
                return
            if not suggestions:
                self._set_status(
                    "No clear dominant flow was found; existing handles and direction are unchanged."
                )
                return
            existing = self._interior_sampling_record()
            candidate = copy.deepcopy(existing["handles"] if existing else [])
            added_indices = []
            values = self._current_sampling_base()
            for suggestion in suggestions:
                point = [round(suggestion[0], 3), round(suggestion[1], 3)]
                if any(math.dist(point, handle["point"]) < 1.5 for handle in candidate):
                    continue
                uv = self._contour_default_uv(point, region, values)
                proposed = candidate + [{
                    "point": point,
                    "uv": [round(uv[0], 6), round(uv[1], 6)],
                    "pinned": False,
                    "influence": 25.0,
                }]
                try:
                    self._validate_interior_handles(region, proposed)
                except (TypeError, ValueError, OverflowError):
                    continue
                candidate = proposed
                added_indices.append(len(candidate) - 1)
            if not added_indices:
                self._set_status(
                    "Suggested flow handles did not fit the current mesh; existing mapping is unchanged."
                )
                return
            try:
                record = existing or self._interior_sampling_record(create=True)
            except ValueError as error:
                self._set_status(str(error))
                return
            if record is None:
                return
            record["handles"] = candidate
            if direction is not None:
                self._material_direction.setValue(direction)
            self._interior_sampling_edit.setChecked(True)
            self._refresh_interior_sampling_controls()
            selected = added_indices[-1]
            self._interior_sampling_selection.setCurrentIndex(selected)
            self._canvas.set_free_material_handles(
                [item["point"] for item in candidate], selected, enabled=True,
            )
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()
            self._set_status(
                f"Added {len(added_indices)} editable flow handle(s); drag them to refine the curve."
            )

    def _auto_fit_curved_flow(self):
            if (self._material_mapping.currentData() != "silhouette_mesh"
                    or self._material_scope.currentData() != "selected"
                    or not 0 <= self._selected < len(self._regions)
                    or self._regions[self._selected].get("locked", False)):
                return False
            region = self._regions[self._selected]
            try:
                suggestions = suggest_curved_material_flow(region)
            except (TypeError, ValueError, MemoryError) as error:
                self._set_status(f"Could not analyze curved flow: {error}")
                return False
            if not suggestions:
                self._set_status("No clear curved flow found; mapping is unchanged.")
                return False
            existing = self._interior_sampling_record()
            original = copy.deepcopy(existing["handles"] if existing else [])
            if len(original) + len(suggestions) > 256 or any(
                math.dist((x, y), handle["point"]) < 1.5
                for x, y, _dx, _dy in suggestions for handle in original
            ):
                self._set_status(
                    "Curved flow overlaps existing handles or exceeds the limit; mapping is unchanged."
                )
                return False
            values = self._current_sampling_base()
            candidate = None
            for strength, influence in (
                (1.0, 25.0), (1.0, 0.0), (0.5, 25.0), (0.5, 0.0),
                (0.25, 25.0), (0.25, 0.0), (0.125, 25.0), (0.125, 0.0),
            ):
                proposed = copy.deepcopy(original)
                for x, y, dx, dy in suggestions:
                    point = [round(x, 3), round(y, 3)]
                    uv = self._contour_default_uv(
                        (x + strength * dx, y + strength * dy), region, values,
                    )
                    proposed.append({
                        "point": point, "uv": [round(uv[0], 6), round(uv[1], 6)],
                        "pinned": False, "influence": influence,
                    })
                try:
                    self._validate_interior_handles(region, proposed)
                except (TypeError, ValueError, OverflowError):
                    continue
                candidate = proposed
                break
            if candidate is None:
                self._set_status(
                    "Curved flow would produce an invalid mesh; mapping is unchanged."
                )
                return False
            try:
                record = existing or self._interior_sampling_record(create=True)
            except ValueError as error:
                self._set_status(str(error))
                return False
            if record is None:
                return False
            record["handles"] = candidate
            self._interior_sampling_edit.setChecked(True)
            self._refresh_interior_sampling_controls()
            self._interior_sampling_selection.setCurrentIndex(len(candidate) - 1)
            self._push_history()
            self._schedule_material_preview()
            self._schedule_autosave()
            self._set_status(
                "Curved flow fitted. Review the preview and adjust handles before applying."
            )
            return True

    def _contour_overrides(self):
        record = self._contour_record()
        return [[*item["point"], *item["uv"]] for item in record["handles"]
                if item["uv"] is not None] if record else []

    def _contour_default_uv(self, point, region, values):
        rows, columns = self._material_mesh_rows.value(), self._material_mesh_columns.value()
        gx = min(max(point[0] / (region["width"] - 1), 0), 1) * (columns - 1)
        gy = min(max(point[1] / (region["height"] - 1), 0), 1) * (rows - 1)
        x, y = min(int(gx), columns - 2), min(int(gy), rows - 2)
        fx, fy = gx - x, gy - y
        if fy <= fx:
            indices, weights = (y * columns + x, y * columns + x + 1,
                                (y + 1) * columns + x + 1), (1 - fx, fx - fy, fy)
        else:
            indices, weights = (y * columns + x, (y + 1) * columns + x + 1,
                                (y + 1) * columns + x), (1 - fy, fx, fy - fx)
        return [sum(values[i][axis] * weight for i, weight in zip(indices, weights))
                for axis in (0, 1)]

    def _contour_handle(self, point, create=False):
        record = self._contour_record(create)
        if record is None:
            return None
        for item in record["handles"]:
            if item["point"] == list(point):
                return item
        if create:
            item = {"point": list(point), "uv": None, "pinned": False}
            record["handles"].append(item)
            return item
        return None

    def _sync_contour_sampling(self, index):
        valid = (self._contour_vertices_current()
                 and 0 <= index < len(self._contour_sampling_vertices))
        item = self._contour_handle(self._contour_sampling_vertices[index]) if valid else None
        previous = self._contour_sampling_pin.blockSignals(True)
        self._contour_sampling_pin.setChecked(bool(item and item["pinned"]))
        self._contour_sampling_pin.blockSignals(previous)
        self._contour_sampling_pin.setEnabled(valid and self._contour_sampling_edit.isChecked())

    def _pin_contour_sampling(self, pinned):
        index = self._contour_sampling_selection.currentIndex()
        if (not self._contour_vertices_current()
                or not 0 <= index < len(self._contour_sampling_vertices)):
            return
        try:
            self._contour_handle(self._contour_sampling_vertices[index], True)["pinned"] = bool(pinned)
        except ValueError as error:
            self._set_status(str(error))
            self._sync_contour_sampling(index)
            return
        self._schedule_autosave()

    def _reset_contour_sampling(self):
        if 0 <= self._selected < len(self._regions):
            token = self._region_token(self._regions[self._selected])
            self._contour_sampling_records = [
                record for record in self._contour_sampling_records
                if record["_token"] != token
            ]
        self._sync_contour_sampling(self._contour_sampling_selection.currentIndex())
        self._schedule_material_preview()
        self._schedule_autosave()

    def _contour_vertices_current(self):
        return (0 <= self._selected < len(self._regions)
                and self._contour_vertices_region is self._regions[self._selected]
                and self._contour_vertices_identity
                == self._contour_region_identity(self._regions[self._selected]))

    def _saved_contour_sampling(self):
        saved = []
        for record in self._contour_sampling_records:
            for index, region in enumerate(self._regions):
                if (record["_token"] == self._region_token(region)
                        and record["region"] == self._contour_region_identity(region)):
                    saved.append({"index": index, "region": copy.deepcopy(record["region"]),
                                  "handles": copy.deepcopy(record["handles"])})
                    break
        return saved

    def _validate_sampling_candidate(self, values, rows, columns, *, force=False):
        validate_material_sampling_mesh(values, rows, columns)
        regions = {}
        if ((force or self._material_mapping.currentData() == "silhouette_mesh")
                and 0 <= self._selected < len(self._regions)):
            regions[self._selected] = []
        for record in self._saved_contour_sampling():
            overrides = [[*item["point"], *item["uv"]] for item in record["handles"]
                         if item["uv"] is not None]
            if overrides:
                regions[record["index"]] = overrides
        for index, overrides in regions.items():
            build_silhouette_mapping_triangles(
                self._regions[index], values, rows, columns, overrides
            )

    def _guard_sampling_mesh_toggle(self, checked):
        if getattr(self, "_restoring_mesh_settings", False):
            return
        values = (self._material_sampling_values if checked
                  else self._default_sampling_mesh_values())
        try:
            self._validate_sampling_candidate(
                values, self._material_mesh_rows.value(), self._material_mesh_columns.value()
            )
        except ValueError as error:
            previous = self._material_mesh_custom.blockSignals(True)
            self._material_mesh_custom.setChecked(not checked)
            self._material_mesh_custom.blockSignals(previous)
            self._set_status(f"Sampling mesh change rejected: {error}")

    def _sanitize_restored_contour_sampling(self):
        rows, columns = self._material_mesh_rows.value(), self._material_mesh_columns.value()
        values = (self._material_sampling_values if self._material_mesh_custom.isChecked()
                  else self._default_sampling_mesh_values())
        records = self._saved_contour_sampling()
        indices = {record["index"] for record in records}
        if (self._material_mapping.currentData() == "silhouette_mesh"
                and 0 <= self._selected < len(self._regions)):
            indices.add(self._selected)
        try:
            for index in indices:
                build_silhouette_mapping_triangles(self._regions[index], values, rows, columns)
        except ValueError:
            values = self._default_sampling_mesh_values()
            self._build_sampling_mesh_controls(values, self._default_sampling_mesh_pins())
            self._set_status("Invalid saved sampling grid was reset.")
        rejected = set()
        for record in records:
            overrides = [[*item["point"], *item["uv"]] for item in record["handles"]
                         if item["uv"] is not None]
            try:
                build_silhouette_mapping_triangles(
                    self._regions[record["index"]], values, rows, columns, overrides
                )
            except ValueError:
                rejected.add(self._region_token(self._regions[record["index"]]))
        if rejected:
            self._contour_sampling_records = [
                record for record in self._contour_sampling_records
                if record["_token"] not in rejected
            ]
            self._set_status("Invalid saved contour sampling was discarded.")

    def _sanitize_restored_interior_sampling(self):
        rejected = set()
        for record in self._interior_sampling_records:
            region = next((
                region for region in self._regions
                if self._region_token(region) == record["_token"]
                and self._contour_region_identity(region) == record["region"]
            ), None)
            if region is None:
                rejected.add(record["_token"])
                continue
            try:
                contour = next((
                    item for item in self._contour_sampling_records
                    if item["_token"] == record["_token"]
                    and item["region"] == record["region"]
                ), None)
                contour_points = [
                    [*item["point"], *item["uv"]]
                    for item in (contour["handles"] if contour else [])
                    if item["uv"] is not None
                ]
                build_silhouette_mapping_triangles(
                    region, self._current_sampling_base(),
                    self._material_mesh_rows.value(), self._material_mesh_columns.value(),
                    contour_points,
                    self._interior_handle_entries_for(record["handles"], region),
                )
            except (TypeError, ValueError, OverflowError):
                rejected.add(record["_token"])
        if rejected:
            self._interior_sampling_records = [
                record for record in self._interior_sampling_records
                if record["_token"] not in rejected
            ]
            self._set_status("Invalid saved interior mapping handles were discarded.")
        self._refresh_interior_sampling_controls()

    def _resize_mesh_grid(self, *_args) -> None:
        if getattr(self, "_sampling_resize_rejected", False):
            self._sampling_resize_rejected = False
            return
        self._build_mesh_controls()
        if self._material_mesh_rows.value() == self._material_mesh_columns.value():
            previous = self._material_mesh_resolution.blockSignals(True)
            try:
                self._material_mesh_resolution.setValue(self._material_mesh_rows.value())
            finally:
                self._material_mesh_resolution.blockSignals(previous)
        if hasattr(self, "_material_mesh_custom"):
            self._material_mesh_custom.setChecked(True)
        self._material_mapping_changed()
        self._schedule_material_preview()

    def _restore_mesh_settings(self, settings: dict) -> None:
        self._restoring_mesh_settings = True
        try:
            self._restore_mesh_settings_unchecked(settings)
        finally:
            self._restoring_mesh_settings = False

    def _restore_mesh_settings_unchecked(self, settings: dict) -> None:
        rows = settings["material_mesh_rows"]
        columns = settings["material_mesh_columns"]
        self._material_mesh_rows.setValue(rows)
        self._material_mesh_columns.setValue(columns)
        previous = self._material_mesh_resolution.blockSignals(True)
        try:
            self._material_mesh_resolution.setValue(rows)
        finally:
            self._material_mesh_resolution.blockSignals(previous)
        points = settings["material_mesh_points"]
        if points and isinstance(points[0][0], (list, tuple)):
            points = [point for row in points[1:-1] for point in row[1:-1]]
        elif len(points) == rows * columns:
            points = [points[y * columns + x]
                      for y in range(1, rows - 1) for x in range(1, columns - 1)]
        for controls, point in zip(self._material_mesh_points, points):
            for control, value in zip(controls, point):
                control.setValue(value)
        self._build_sampling_mesh_controls(
            settings["material_sampling_mesh_points"],
            settings["material_sampling_mesh_pins"],
        )
        self._material_mesh_custom.setChecked(settings["material_mesh_custom"])

    def _set_mesh_resolution(self, value: int) -> None:
        if hasattr(self, "_resizing_mesh_resolution"):
            return
        self._resizing_mesh_resolution = True
        try:
            for control in (self._material_mesh_rows, self._material_mesh_columns):
                previous = control.blockSignals(True)
                control.setValue(value)
                control.blockSignals(previous)
            self._resize_sampling_mesh_controls()
            self._resize_mesh_grid()
        finally:
            del self._resizing_mesh_resolution

    def _material_mapping_changed(self, *_args) -> None:
        perspective = self._material_mapping.currentData() == "perspective"
        mesh = self._material_mapping.currentData() == "mesh"
        sampling_mesh = self._material_mapping.currentData() == "silhouette_mesh"
        planar = self._material_mapping.currentData() == "planar"
        self._material_bend_x.setEnabled(planar)
        self._material_bend_y.setEnabled(planar)
        self._material_custom_points.setEnabled(perspective)
        for point in self._material_points:
            for spin in point:
                spin.setEnabled(perspective and self._material_custom_points.isChecked())
        self._material_mesh_custom.setEnabled(mesh or sampling_mesh)
        self._material_mesh_rows.setEnabled(mesh or sampling_mesh)
        self._material_mesh_columns.setEnabled(mesh or sampling_mesh)
        self._material_mesh_resolution.setEnabled(mesh or sampling_mesh)
        self._material_mesh_controls.setVisible(mesh)
        for point in self._material_mesh_points:
            for spin in point:
                spin.setEnabled(mesh and self._material_mesh_custom.isChecked())
        self._refresh_sampling_mesh_visibility()
        self._update_interior_sampling_controls()
        self._sync_sampling_mesh_selection(
            self._material_sampling_selection.currentIndex()
        )
        self._schedule_material_preview()

    def _update_radial_material_controls(self, *_args) -> None:
        radial = self._material_mapping.currentData() == "radial"
        for control in (
            self._material_radial_center_x, self._material_radial_center_y,
            self._material_radial_radius, self._material_radial_aspect,
            self._material_radial_seam_width,
        ):
            control.setEnabled(radial)

    def _move_material_point(self, index: int, x: float, y: float) -> None:
        if (self._material_mapping.currentData() == "silhouette_mesh"
                and index >= self._canvas._free_material_handle_start):
            self._move_interior_material_handle(
                index - self._canvas._free_material_handle_start, x, y,
            )
            return
        if self._material_mapping.currentData() == "silhouette_mesh":
            region = self._regions[self._selected]
            width, height = region["width"] - 1, region["height"] - 1
            if self._contour_sampling_edit.isChecked():
                if (width <= 0 or height <= 0 or not self._contour_vertices_current()
                        or not 0 <= index < len(self._contour_sampling_vertices)):
                    return
                point = self._contour_sampling_vertices[index]
                item = self._contour_handle(point)
                values = (self._material_sampling_values if self._material_mesh_custom.isChecked()
                          else self._default_sampling_mesh_values())
                old_uv = (item["uv"] if item and item["uv"] is not None
                          else self._contour_default_uv(point, region, values))
                uv = [round(min(max(x / width, 0), 1), 4),
                      round(min(max(y / height, 0), 1), 4)]
                try:
                    if item and item["pinned"]:
                        raise ValueError("Contour sampling handle is pinned.")
                    candidate = [entry for entry in self._contour_overrides()
                                 if entry[:2] != list(point)]
                    candidate.append([*point, *uv])
                    build_silhouette_mapping_triangles(
                        region, values, self._material_mesh_rows.value(),
                        self._material_mesh_columns.value(), candidate,
                    )
                    self._contour_handle(point, True)["uv"] = uv
                except ValueError as error:
                    if index < len(self._canvas._material_handles):
                        self._canvas._material_handles[index].setPos(
                            region["x"] + old_uv[0] * width,
                            region["y"] + old_uv[1] * height,
                        )
                    self._set_status(str(error))
                    return
                self._schedule_material_preview()
                self._schedule_autosave()
                return
            if (width <= 0 or height <= 0
                    or not 0 <= index < len(self._material_sampling_points)):
                return
            if self._material_sampling_pins[index]:
                previous = self._material_sampling_values[index]
                self._canvas._material_handles[index].setPos(
                    region["x"] + previous[0] * width,
                    region["y"] + previous[1] * height,
                )
                return
            rows = self._material_mesh_rows.value()
            columns = self._material_mesh_columns.value()
            row, column = divmod(index, columns)
            sample_x = min(max(x / width, 0), 1)
            sample_y = min(max(y / height, 0), 1)
            if row == 0:
                sample_y = 0
            elif row == rows - 1:
                sample_y = 1
            if column == 0:
                sample_x = 0
            elif column == columns - 1:
                sample_x = 1
            candidate = [list(point) for point in self._material_sampling_values]
            candidate[index] = [round(sample_x, 4), round(sample_y, 4)]
            try:
                self._validate_sampling_candidate(candidate, rows, columns)
            except ValueError as error:
                previous = self._last_valid_sampling_values[index]
                self._canvas._material_handles[index].setPos(
                    region["x"] + previous[0] * width,
                    region["y"] + previous[1] * height,
                )
                self._set_status(f"Sampling handle rejected: {error}")
                return
            self._material_sampling_values = candidate
            self._last_valid_sampling_values = [list(point) for point in candidate]
            self._updating_sampling_mesh = True
            try:
                for control, value in zip(
                    self._material_sampling_points[index], candidate[index]
                ):
                    previous = control.blockSignals(True)
                    control.setValue(value)
                    control.blockSignals(previous)
            finally:
                self._updating_sampling_mesh = False
            if not self._material_mesh_custom.isChecked():
                self._material_mesh_custom.setChecked(True)
            self._schedule_material_preview()
            self._schedule_autosave()
            return
        if self._material_mapping.currentData() == "mesh":
            region = self._regions[self._selected]
            width, height = region["width"] - 1, region["height"] - 1
            if width <= 0 or height <= 0:
                return
            points = (self._mesh_control_values() if self._material_mesh_custom.isChecked()
                      else [list(p) for p in self._default_mesh_control_values()])
            points[index] = [round(x / width, 4), round(y / height, 4)]
            try:
                validate_material_mesh(
                    points,
                    mesh_rows=self._material_mesh_rows.value(),
                    mesh_columns=self._material_mesh_columns.value(),
                )
            except ValueError:
                previous = (self._mesh_control_values() if self._material_mesh_custom.isChecked()
                            else self._default_mesh_control_values())
                self._canvas._material_handles[index].setPos(
                    region["x"] + previous[index][0] * width,
                    region["y"] + previous[index][1] * height)
                self._set_status("Mesh point would fold or collapse a triangle.")
                return
            if not self._material_mesh_custom.isChecked():
                for controls, values in zip(self._material_mesh_points, points):
                    for control, value in zip(controls, values):
                        control.setValue(value)
                self._material_mesh_custom.setChecked(True)
            else:
                for control, value in zip(self._material_mesh_points[index], points[index]):
                    control.setValue(value)
            return
        if self._material_mapping.currentData() != "perspective":
            return
        if (not self._material_custom_points.isChecked()
                and 0 <= self._selected < len(self._regions)):
            for controls, values in zip(
                self._material_points, self._default_material_points(self._regions[self._selected])
            ):
                for control, value in zip(controls, values):
                    control.setValue(value)
        self._material_custom_points.setChecked(True)
        self._material_points[index][0].setValue(x)
        self._material_points[index][1].setValue(y)

    def _mesh_control_values(self) -> list:
        return [[spin.value() for spin in point] for point in self._material_mesh_points]

    def _default_mesh_control_values(self) -> list:
        rows = self._material_mesh_rows.value()
        columns = self._material_mesh_columns.value()
        return [[x / (columns - 1), y / (rows - 1)]
                for y in range(1, rows - 1)
                for x in range(1, columns - 1)]

    def _material_tab_changed(self, *_args) -> None:
        self._canvas.set_brush_enabled(
            self._inspector.currentIndex() == self._brush_tab_index
            or (self._inspector.currentIndex() == self._shading_tab_index
                and self._depth_paint.isChecked())
        )
        if self._inspector.currentIndex() == self._character_skin_tab_index:
            self._show_complexion_preview()
            return
        if self._preview_kind == "complexion":
            self._restore_atlas_view()
        if self._inspector.currentIndex() == 1:
            self._schedule_material_preview()
        elif self._preview_kind == "material":
            self._restore_atlas_view()
        elif (self._working_image is not None
                and not getattr(self, "_large_document_mode", False)):
            self._refresh_canvas()

    def _schedule_material_preview(self, *_args) -> None:
        self._invalidate_material_workers()
        if (not hasattr(self, "_inspector") or not hasattr(self, "_material_live_preview")
                or self._inspector.currentIndex() != 1
                or not self._material_live_preview.isChecked()
                or self._working_image is None or self._material is None
                or not self._material_targets_available()
                or (getattr(self, "_large_document_mode", False)
                    and self._large_document_material_reason())):
            self._material_preview_timer.stop()
            if self._preview_kind == "material":
                self._restore_atlas_view()
            return
        self._material_preview_timer.start()

    def _material_targets_available(self) -> bool:
        if self._material_scope.currentData() == "all":
            return (self._material_mapping.currentData() in ("planar", "radial")
                    and any(not region.get("locked", False) for region in self._regions))
        return (0 <= self._selected < len(self._regions)
                and not self._regions[self._selected].get("locked", False))

    def _large_document_material_regions(self):
        if not 0 <= self._selected < len(self._regions):
            return []
        target = copy.deepcopy(self._regions[self._selected])
        target_bounds = _region_box(target, self._working_image.size)
        regions = [target]
        for region in self._regions:
            if not region.get("locked", False):
                continue
            bounds = _region_box(region, self._working_image.size)
            if (bounds[0] < target_bounds[2] and bounds[2] > target_bounds[0]
                    and bounds[1] < target_bounds[3] and bounds[3] > target_bounds[1]):
                regions.append(copy.deepcopy(region))
        return regions

    def _large_document_material_reason(self):
        if self._material_scope.currentData() != "selected":
            return "Large documents support selected-region material edits only."
        if self._material_mapping.currentData() not in ("planar", "radial"):
            return "Large-document material edits currently support planar or radial mapping."
        if not self._material_repeat.isChecked():
            return "Large-document material edits currently require repeating materials."
        try:
            regions = self._large_document_material_regions()
            area = sum(
                (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
                for bounds in (
                    _region_box(region, self._working_image.size) for region in regions
                )
            )
        except (ValueError, TypeError, KeyError):
            return "Select a valid unlocked region for material editing."
        if not regions or area > MAX_MATERIAL_PIXELS:
            return (
                "The selected region and overlapping locked regions must fit the "
                f"{MAX_MATERIAL_PIXELS:,}-pixel material working limit."
            )
        return ""

    def _update_material_action_state(self, *_args) -> None:
        button = getattr(self, "_btn_apply_material", None)
        if button is None:
            return
        large = getattr(self, "_large_document_mode", False)
        reason = self._large_document_material_reason() if large else ""
        ready = (
            self._working_image is not None
            and self._material is not None
            and self._material_targets_available()
            and not reason
        )
        button.setEnabled(ready)
        if hasattr(self, "_btn_quick_material_preview"):
            self._btn_quick_material_preview.setEnabled(ready)
            if large:
                tooltip = reason or (
                    "Background material editing is available for this selected region."
                )
                button.setToolTip(tooltip)
                self._btn_quick_material_preview.setToolTip(tooltip)
            self._btn_quick_material_cancel.setEnabled(
                self._preview_kind == "material" or bool(self._material_workers)
            )
        self._refresh_contextual_properties()

    def _preview_material_from_toolbar(self) -> None:
        self._material_live_preview.setChecked(True)
        self._material_preview_timer.stop()
        self._show_material_preview()

    def _cancel_material_preview(self) -> None:
        self._invalidate_material_workers()
        self._material_live_preview.setChecked(False)
        self._material_preview_timer.stop()
        if self._material_drop_transaction is not None:
            self._restore_material_drop_transaction(
                "Material preview cancelled; atlas pixels and prior settings are unchanged."
            )
            return
        if self._preview_kind == "material":
            self._restore_atlas_view()
        self._set_status("Material preview cancelled; atlas pixels are unchanged.")

    def _invalidate_material_workers(self):
        self._material_generation += 1
        self._material_pending = None
        for worker in self._material_workers:
            worker.cancel()

    def _material_request_state(self):
        return (
            self._working_image, self._material, self._selected, self._history_index,
            copy.deepcopy(self._regions), self._material_history_snapshot(),
            copy.deepcopy(self._contour_sampling_records),
            copy.deepcopy(self._interior_sampling_records),
            copy.deepcopy(self._detail_layers), copy.deepcopy(self._shading_layers),
            self._atlas_state_generation,
            self._material_drop_transaction,
        )

    def _material_snapshot(self):
        mapping = self._material_mapping.currentData()
        scope = self._material_scope.currentData()
        options = dict(
            opacity=self._material_opacity.value() / 100,
            scale=self._material_scale.value(),
            rotation=self._material_rotation.value(),
            offset=(self._material_offset_x.value(), self._material_offset_y.value()),
            repeat=self._material_repeat.isChecked(),
            repeat_x=self._material_repeat_x.value(),
            repeat_y=self._material_repeat_y.value(),
            preserve_shading=self._material_shading.isChecked(),
            neutralize_material_shading=(
                self._material_neutralize_shading.isChecked()
            ),
            variation=(self._material_variation.value()
                       if self._material_repeat.isChecked() else 0.0),
            mapping=mapping, direction=self._material_direction.value(),
            radial_center=(self._material_radial_center_x.value() / 100,
                           self._material_radial_center_y.value() / 100),
            radial_radius=self._material_radial_radius.value() / 100,
            radial_aspect=self._material_radial_aspect.value() / 100,
            radial_seam_width=self._material_radial_seam_width.value(),
            bend=((self._material_bend_x.value() / 100, self._material_bend_y.value() / 100)
                  if mapping == "planar" or scope == "all" else (0.0, 0.0)),
            mirror=(self._material_mirror_x.isChecked(), self._material_mirror_y.isChecked()),
        )
        if scope != "all":
            region = self._regions[self._selected]
            options.update(
                perspective_points=(
                    (tuple(tuple(spin.value() for spin in point) for point in self._material_points)
                     if self._material_custom_points.isChecked()
                     else self._default_material_points(region))
                    if mapping == "perspective" else None
                ),
                mesh_points=(self._mesh_control_values()
                             if mapping == "mesh" and self._material_mesh_custom.isChecked()
                             else None),
                mesh_rows=self._material_mesh_rows.value(),
                mesh_columns=self._material_mesh_columns.value(),
                mesh_sample_points=(copy.deepcopy(self._material_sampling_values)
                                    if mapping == "silhouette_mesh"
                                    and self._material_mesh_custom.isChecked() else None),
                contour_sample_points=(self._contour_overrides()
                                       if mapping == "silhouette_mesh" else None),
                interior_sample_points=(self._interior_handle_entries(pixel_influence=True)
                                        if mapping == "silhouette_mesh" else None),
            )
        borrow_image = isinstance(self._working_image, TileDocument)
        image = self._working_image if borrow_image else self._working_image.copy()
        regions = copy.deepcopy(self._regions)
        selected = self._selected
        if borrow_image:
            regions = self._large_document_material_regions()
            selected = 0
        material = None
        try:
            material = self._material.copy()
            return dict(image=image, borrow_image=borrow_image,
                        material=material, regions=regions,
                        details=copy.deepcopy(self._detail_layers),
                        shading=copy.deepcopy(self._shading_layers), scope=scope,
                        selected=selected, options=copy.deepcopy(options))
        except Exception:
            if not borrow_image:
                image.close()
            if material is not None:
                material.close()
            raise

    def _start_material_worker(self, preview, success_message=None):
        if (getattr(self, "_large_document_mode", False)
                and self._large_document_material_reason()):
            self._set_status(self._large_document_material_reason())
            return
        self._invalidate_material_workers()
        state = self._material_request_state()
        if self._material_workers:
            self._material_pending = (preview, state, self._material_generation, success_message)
            self._set_status("Cancelling previous material rendering…")
            return
        snapshot = self._material_snapshot()
        worker = _MaterialWorker(snapshot, preview)
        worker.generation = self._material_generation
        worker.state = state
        worker.success_message = success_message
        self._material_workers.add(worker)
        _MATERIAL_WORKERS.add(worker)
        self.destroyed.connect(worker.cancel)
        worker.result_ready.connect(
            lambda result, composite, error, cancelled, w=worker:
                self._material_result(w, result, composite, error, cancelled)
        )
        worker.progress.connect(
            lambda completed, total, w=worker: self._material_progress_changed(
                w, completed, total
            )
        )
        worker.finished.connect(lambda w=worker: self._material_worker_finished(w))
        self._set_status("Rendering material preview…" if preview else "Applying material…")
        self._material_progress.setRange(0, 0)
        self._material_progress.show()
        self._update_material_action_state()
        worker.start()

    def _material_progress_changed(self, worker, completed, total):
        if (sip.isdeleted(self) or worker.generation != self._material_generation
                or total <= 0):
            return
        self._material_progress.setRange(0, 100)
        self._material_progress.setValue(min(100, completed * 100 // total))
        if completed >= total and worker.preview:
            self._set_status("Compositing material preview…")

    def _material_result(self, worker, result, composite, error, cancelled):
        if sip.isdeleted(self):
            if result is not None:
                result.close()
            if composite is not None:
                composite.close()
            return
        try:
            valid = (
                not self._close_after_material
                and worker.generation == self._material_generation
                and self._material_state_matches(worker.state)
            )
            if (valid and not cancelled and not error
                    and not isinstance(self._working_image, TileDocument)):
                valid = (
                    _material_image_fingerprint(self._working_image) == worker.image_fingerprint
                    and _material_image_fingerprint(self._material) == worker.material_fingerprint
                )
        except Exception:
            valid = False
        if not valid or cancelled or error:
            if result is not None:
                result.close()
            if composite is not None:
                composite.close()
            for name in ("preview_thumbnail", "result_thumbnail"):
                thumbnail = getattr(worker, name, None)
                if thumbnail is not None:
                    thumbnail.close()
                    setattr(worker, name, None)
            if valid and error:
                if self._material_drop_transaction is not None:
                    self._restore_material_drop_transaction(
                        f"Material processing failed; prior settings restored: {error}"
                    )
                else:
                    if worker.preview and self._preview_kind == "material":
                        self._restore_atlas_view()
                    if worker.preview:
                        self._set_status(f"Material preview unavailable: {error}")
                    else:
                        self._show_error("Material application failed", RuntimeError(error))
            elif not valid and worker.generation == self._material_generation:
                if self._material_drop_transaction is not None:
                    self._restore_material_drop_transaction(
                        "Material result discarded because its target or settings changed."
                    )
                else:
                    self._set_status("Material result discarded because the atlas or settings changed.")
            return
        if worker.preview:
            result.close()
            thumbnail = getattr(worker, "preview_thumbnail", None)
            worker.preview_thumbnail = None
            if (self._present_material_preview(
                    composite, preview_thumbnail=thumbnail)
                    and worker.success_message):
                self._set_status(worker.success_message)
        else:
            thumbnail = getattr(worker, "result_thumbnail", None)
            worker.result_thumbnail = None
            if thumbnail is not None:
                previous = getattr(self, "_pending_large_canvas_preview", None)
                if previous is not None:
                    previous.close()
                self._pending_large_canvas_preview = thumbnail
            self._commit_material_result(result, self._material_drop_transaction)

    def _material_state_matches(self, state):
        current = self._material_request_state()
        return (current[0] is state[0] and current[1] is state[1]
                and current[-1] is state[-1] and current[2:-1] == state[2:-1])

    def _material_worker_finished(self, worker):
        _MATERIAL_WORKERS.discard(worker)
        self._material_workers.discard(worker)
        worker.deleteLater()
        if sip.isdeleted(self):
            return
        self._material_progress.setVisible(bool(self._material_workers))
        self._update_material_action_state()
        if self._close_after_material and not self._material_workers:
            self.close()
        elif self._material_pending and not self._material_workers:
            preview, state, generation, success_message = self._material_pending
            self._material_pending = None
            try:
                if generation == self._material_generation and self._material_state_matches(state):
                    self._start_material_worker(preview, success_message)
                else:
                    self._set_status("Pending material request discarded because its state changed.")
            except Exception as error:
                if self._material_drop_transaction is not None:
                    self._restore_material_drop_transaction(
                        f"Material processing failed; prior settings restored: {error}"
                    )
                else:
                    self._set_status(f"Material processing failed: {error}")

    def _align_material_to_region(self) -> None:
        if not 0 <= self._selected < len(self._regions):
            return
        try:
            direction = suggest_material_direction(self._regions[self._selected])
        except (TypeError, ValueError, MemoryError) as error:
            self._set_status(f"Could not analyze region orientation: {error}")
            return
        if direction is None:
            self._set_status(
                "No dominant region direction found; the current material direction is unchanged."
            )
            return
        self._material_direction.setValue(direction)
        self._set_status(
            f"Suggested material direction: {direction:g}°. Adjust it as needed."
        )

    def _render_material(self) -> Image.Image:
        if self._material_scope.currentData() == "all":
            return apply_material_regions(
                self._working_image, self._regions, self._material,
                opacity=self._material_opacity.value() / 100,
                scale=self._material_scale.value(),
                rotation=self._material_rotation.value(),
                offset=(self._material_offset_x.value(), self._material_offset_y.value()),
                repeat=self._material_repeat.isChecked(),
                repeat_x=self._material_repeat_x.value(),
                repeat_y=self._material_repeat_y.value(),
                preserve_shading=self._material_shading.isChecked(),
                neutralize_material_shading=(
                    self._material_neutralize_shading.isChecked()
                ),
                variation=(self._material_variation.value()
                           if self._material_repeat.isChecked() else 0.0),
                mapping=self._material_mapping.currentData(),
                direction=self._material_direction.value(),
                radial_center=(
                    self._material_radial_center_x.value() / 100,
                    self._material_radial_center_y.value() / 100,
                ),
                radial_radius=self._material_radial_radius.value() / 100,
                radial_aspect=self._material_radial_aspect.value() / 100,
                radial_seam_width=self._material_radial_seam_width.value(),
                bend=(self._material_bend_x.value() / 100, self._material_bend_y.value() / 100),
                mirror=(self._material_mirror_x.isChecked(), self._material_mirror_y.isChecked()),
            )
        region = self._regions[self._selected]
        box = (region["x"], region["y"],
               region["x"] + region["width"], region["y"] + region["height"])
        original_region = self._working_image.crop(box)
        alpha_mask = original_region.getchannel("A")
        shape_mask = alpha_mask.point(lambda value: 255 if value else 0)
        polygon = None
        if region.get("points") is not None:
            polygon = polygon_mask(
                (region["width"], region["height"]), region["points"]
            )
            combined = ImageChops.multiply(shape_mask, polygon)
            shape_mask.close()
            shape_mask = combined
        material_region = None
        try:
            if any(item.get("locked", False) for item in self._regions):
                with build_locked_region_mask(self._working_image.size, self._regions) as protected:
                    with protected.crop(box) as local_protection:
                        unprotected = ImageChops.subtract(shape_mask, local_protection)
                shape_mask.close()
                shape_mask = unprotected
            mapping = self._material_mapping.currentData()
            points = None
            if mapping == "perspective":
                points = (tuple(tuple(spin.value() for spin in point)
                                for point in self._material_points)
                          if self._material_custom_points.isChecked()
                          else self._default_material_points(region))
            material_region = apply_material(
                self._working_image, region, self._material, mask=shape_mask,
                opacity=self._material_opacity.value() / 100,
                scale=self._material_scale.value(),
                rotation=self._material_rotation.value(),
                offset=(
                    self._material_offset_x.value(),
                    self._material_offset_y.value(),
                ),
                repeat=self._material_repeat.isChecked(),
                repeat_x=self._material_repeat_x.value(),
                repeat_y=self._material_repeat_y.value(),
                preserve_shading=self._material_shading.isChecked(),
                neutralize_material_shading=(
                    self._material_neutralize_shading.isChecked()
                ),
                variation=(self._material_variation.value()
                           if self._material_repeat.isChecked() else 0.0),
                mapping=mapping,
                direction=self._material_direction.value(),
                radial_center=(
                    self._material_radial_center_x.value() / 100,
                    self._material_radial_center_y.value() / 100,
                ),
                radial_radius=self._material_radial_radius.value() / 100,
                radial_aspect=self._material_radial_aspect.value() / 100,
                radial_seam_width=self._material_radial_seam_width.value(),
                bend=((self._material_bend_x.value() / 100, self._material_bend_y.value() / 100)
                      if mapping == "planar" else (0.0, 0.0)),
                mirror=(self._material_mirror_x.isChecked(), self._material_mirror_y.isChecked()),
                perspective_points=points,
                mesh_points=(self._mesh_control_values()
                             if mapping == "mesh" and self._material_mesh_custom.isChecked()
                             else None),
                mesh_rows=self._material_mesh_rows.value(),
                mesh_columns=self._material_mesh_columns.value(),
                mesh_sample_points=(
                    self._material_sampling_values
                    if mapping == "silhouette_mesh"
                    and self._material_mesh_custom.isChecked()
                    else None
                ),
                contour_sample_points=(
                    self._contour_overrides() if mapping == "silhouette_mesh" else None
                ),
                interior_sample_points=(
                    self._interior_handle_entries(pixel_influence=True)
                    if mapping == "silhouette_mesh" else None
                ),
            )
            return reconstruct_atlas(self._working_image, [region], {0: material_region})
        finally:
            original_region.close()
            alpha_mask.close()
            shape_mask.close()
            if polygon is not None:
                polygon.close()
            if material_region is not None:
                material_region.close()

    def _show_material_preview(self, *, success_message=None) -> bool:
        if (self._inspector.currentIndex() != 1 or not self._material_live_preview.isChecked()
                or self._working_image is None or self._material is None
                or not self._material_targets_available()):
            return False
        try:
            self._start_material_worker(True, success_message)
            return True
        except Exception as error:
            if self._material_drop_transaction is not None:
                self._restore_material_drop_transaction(
                    f"Material preview failed; prior settings restored: {error}"
                )
            else:
                self._set_status(f"Material preview unavailable: {error}")
            return False

    def _present_material_preview(self, preview, *, preview_thumbnail=None) -> bool:
        try:
            if self._preview_image is not None:
                self._preview_image.close()
            self._preview_image = preview
            self._preview_kind = "material"
            self._update_material_action_state()
            if isinstance(preview, TileDocument):
                self._canvas.set_image(
                    preview, self._regions, self._selected,
                    candidate_preview=False, take_ownership=True,
                    preserve_view=True, preview_image=preview_thumbnail,
                )
            else:
                self._canvas.set_image(
                    preview, self._regions, self._selected,
                    candidate_preview=False, preserve_view=True,
                )
            if preview_thumbnail is not None:
                preview_thumbnail.close()
                preview_thumbnail = None
            if self._material_mapping.currentData() == "perspective":
                region = self._regions[self._selected]
                points = (tuple(tuple(spin.value() for spin in point)
                                for point in self._material_points)
                          if self._material_custom_points.isChecked()
                          else self._default_material_points(region))
                self._canvas.set_material_points(points, (region["x"], region["y"]))
            elif self._material_mapping.currentData() == "mesh":
                region = self._regions[self._selected]
                points = (self._mesh_control_values() if self._material_mesh_custom.isChecked()
                          else self._default_mesh_control_values())
                self._canvas.set_material_points(
                    [(x * (region["width"] - 1), y * (region["height"] - 1))
                     for x, y in points], (region["x"], region["y"]))
            elif self._material_mapping.currentData() == "silhouette_mesh":
                region = self._regions[self._selected]
                points = (
                    self._material_sampling_values
                    if self._material_mesh_custom.isChecked()
                    else self._default_sampling_mesh_values()
                )
                overrides = self._contour_overrides()
                mesh_triangles = build_silhouette_mapping_triangles(
                    region, points, self._material_mesh_rows.value(),
                    self._material_mesh_columns.value(), overrides,
                    self._interior_handle_entries(pixel_influence=True),
                )
                if self._contour_sampling_edit.isChecked():
                    vertices = silhouette_contour_vertices(region)
                    if len(vertices) > 256:
                        raise ValueError("Contour sampling supports at most 256 vertices")
                    self._contour_sampling_vertices = vertices
                    self._contour_vertices_region = region
                    self._contour_vertices_identity = self._contour_region_identity(region)
                    selection = self._contour_sampling_selection
                    selected = min(max(selection.currentIndex(), 0), len(vertices) - 1)
                    blocked = selection.blockSignals(True)
                    selection.clear()
                    for vertex in vertices:
                        selection.addItem(f"Vertex {vertex[0]}, {vertex[1]}")
                    selection.setCurrentIndex(selected)
                    selection.blockSignals(blocked)
                    self._sync_contour_sampling(selected)
                    points = [
                        (self._contour_handle(vertex)["uv"]
                         if self._contour_handle(vertex) and self._contour_handle(vertex)["uv"] is not None
                         else self._contour_default_uv(vertex, region, points))
                        for vertex in vertices
                    ]
                else:
                    selected = self._material_sampling_selection.currentIndex()
                self._canvas.set_material_points(
                    [(x * (region["width"] - 1), y * (region["height"] - 1))
                     for x, y in points],
                    (region["x"], region["y"]),
                    selected_index=(
                        -1 if self._interior_sampling_edit.isChecked() else selected
                    ),
                )
                interior_record = self._interior_sampling_record()
                interior_handles = (
                    interior_record["handles"] if interior_record else []
                )
                interior_index = self._interior_sampling_selection.currentIndex()
                self._canvas.set_free_material_handles(
                    [item["point"] for item in interior_handles],
                    interior_index,
                    enabled=(
                        self._interior_sampling_edit.isChecked()
                        and self._material_scope.currentData() == "selected"
                        and not region.get("locked", False)
                    ),
                )
                self._canvas.set_silhouette_triangles(
                    [
                        [
                            (x * (region["width"] - 1),
                             y * (region["height"] - 1))
                            for x, y in triangle[0]
                        ]
                        for triangle in mesh_triangles
                    ],
                    (region["x"], region["y"]),
                )
            self._set_status("Material preview only; choose Apply to change the atlas.")
            return True
        except Exception as error:
            if preview_thumbnail is not None:
                preview_thumbnail.close()
            if self._preview_kind == "material":
                self._restore_atlas_view()
            if self._material_drop_transaction is not None:
                self._restore_material_drop_transaction(
                    f"Material preview failed; prior settings restored: {error}"
                )
            else:
                self._set_status(f"Material preview unavailable: {error}")
            return False

    def _apply_material(self) -> None:
        if not self._require_image() or self._material is None:
            self._set_status("Load a material and select an unlocked region.")
            return
        if not self._material_targets_available():
            if self._material_scope.currentData() == "all":
                self._set_status(
                    "All-region application requires planar or radial mapping "
                    "and at least one unlocked region."
                )
            else:
                self._set_status("Select an unlocked region before applying a material.")
            return
        self._material_preview_timer.stop()
        transaction = self._material_drop_transaction
        if transaction is not None:
            target_index = transaction["target_index"]
            if (self._selected != target_index
                    or self._material_scope.currentData() != "selected"
                    or not 0 <= target_index < len(self._regions)
                    or self._region_token(self._regions[target_index])
                    != transaction["target_token"]
                    or self._regions[target_index].get("locked", False)
                    or self._regions[target_index] != transaction["target_region"]):
                self._restore_material_drop_transaction(
                    "Material apply refused because its target region changed or became protected."
                )
                return
        try:
            self._start_material_worker(False)
        except Exception as error:
            if transaction is not None:
                self._restore_material_drop_transaction(
                    f"Material application failed; prior state restored: {error}"
                )
            else:
                self._show_error("Material application failed", error)

    def _commit_material_result(self, rendered, transaction) -> None:
        previous = self._working_image
        try:
            history_index = (
                transaction["history_index"] if transaction is not None
                else self._history_index
            )
            if history_index == self._history_index and 0 <= history_index < len(self._history):
                old_settings = (
                    transaction["settings"] if transaction is not None
                    else self._material_history_snapshot()
                )
                old_sampling = (
                    transaction["interior_sampling"] if transaction is not None
                    else self._interior_sampling_records
                )
                self._history_material_settings[history_index] = copy.deepcopy(
                    old_settings
                )
                self._history_interior_sampling[history_index] = copy.deepcopy(
                    old_sampling
                )
            self._working_image = rendered
            self._material_drop_committing = transaction is not None
            try:
                self._after_image_change(
                    "Material applied to scope; original alpha and UV placement retained.",
                    material_settings=self._material_history_snapshot(),
                )
            finally:
                self._material_drop_committing = False
            rendered = None
            if (previous is not self._working_image
                    and previous is not self._source_image
                    and not any(
                        image is previous for image, _regions in self._history
                        if image is not None
                    )):
                previous.close()
            if transaction is not None:
                self._material_drop_transaction = None
                original_material = transaction["material"]
                if original_material is not None and original_material is not self._material:
                    original_material.close()
                self._schedule_autosave()
        except Exception as error:
            if rendered is not None:
                self._working_image = previous
                rendered.close()
            pending_preview = getattr(self, "_pending_large_canvas_preview", None)
            self._pending_large_canvas_preview = None
            if pending_preview is not None:
                pending_preview.close()
            if transaction is not None:
                self._restore_material_drop_transaction(
                    f"Material application failed; prior material and settings restored: {error}"
                )
                self._set_status(
                    f"Material application failed; prior state restored: {error}"
                )
            else:
                self._show_error("Material application failed", error)

    def _correct_seams(self) -> None:
        if not self._require_image() or self._seam_worker is not None:
            return
        worker = None
        dialog = None
        try:
            source_image = self._working_image
            worker = _SeamCorrectionWorker(
                source_image, self._regions,
                horizontal=self._wrap_horizontal.isChecked(),
                vertical=self._wrap_vertical.isChecked(),
                blend_width=self._seam_width.value(),
                strength=self._seam_strength.value() / 100,
            )
            worker.state_generation = self._atlas_state_generation
            self._seam_worker = worker
            self._close_after_seam_correction = False
            dialog = _SeamProgressDialog(self)
            dialog.setWindowTitle("Seam Correction")
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setModal(True)
            dialog.setAccessibleName("Wrapping seam correction progress")
            dialog_layout = QVBoxLayout(dialog)
            self._seam_progress_label = QLabel(
                "Correcting wrapping edges in the background…", dialog,
            )
            dialog_layout.addWidget(self._seam_progress_label)
            progress = QProgressBar(dialog)
            progress.setRange(0, 0)
            progress.setTextVisible(False)
            dialog_layout.addWidget(progress)
            self._seam_cancel_button = QPushButton("Cancel", dialog)
            self._seam_cancel_button.clicked.connect(
                dialog.request_cancel
            )
            dialog_layout.addWidget(self._seam_cancel_button)
            self._seam_progress_dialog = dialog
            dialog.cancel_requested.connect(self._cancel_seam_correction)
            self.destroyed.connect(worker.cancel)
            worker.result_ready.connect(
                self._seam_correction_result,
                Qt.ConnectionType.QueuedConnection,
            )
            worker.finished.connect(self._seam_correction_finished)
            worker.finished.connect(
                lambda w=worker: _SEAM_WORKERS.discard(w)
            )
            _SEAM_WORKERS.add(worker)
            self._set_status(
                "Correcting wrapping edges in the background; cancel leaves the atlas unchanged."
            )
            dialog.open()
            worker.start()
        except Exception as error:
            if worker is not None and worker.isRunning():
                self._cancel_seam_correction()
                self._set_status(
                    f"Seam correction start failed; cancelling safely: {error}"
                )
                return
            if self._seam_worker is worker:
                self._seam_worker = None
            if worker is not None:
                _SEAM_WORKERS.discard(worker)
                worker.close_unstarted()
            if dialog is not None:
                dialog.finish()
                dialog.deleteLater()
            self._seam_progress_dialog = None
            self._seam_cancel_button = None
            self._seam_progress_label = None
            self._show_error("Seam correction failed", error)

    def _cancel_seam_correction(self):
        worker = self._seam_worker
        if worker is None:
            return
        worker.cancel()
        if self._seam_progress_label is not None:
            self._seam_progress_label.setText(
                "Cancelling seam correction; keeping the atlas unchanged…"
            )
        if self._seam_cancel_button is not None:
            self._seam_cancel_button.setEnabled(False)
        self._set_status("Cancelling seam correction…")

    def _seam_correction_result(self, worker):
        if (not sip.isdeleted(self) and worker.cancel_event.is_set()
                and self._seam_progress_label is not None):
            self._seam_progress_label.setText(
                "Cancellation received; discarding the uncommitted seam result…"
            )

    def _seam_correction_finished(self):
        worker = self._seam_worker
        if worker is None:
            return
        cancelled = worker.cancelled or worker.cancel_event.is_set()
        valid_target = (
            worker.source_image is self._working_image
            and worker.state_generation == self._atlas_state_generation
            and worker.regions == self._regions
            and worker.source_matches_snapshot
        )
        result = worker.result
        if not sip.isdeleted(self):
            if cancelled:
                self._set_status(
                    "Seam correction cancelled; atlas pixels and undo history are unchanged."
                )
            elif worker.error:
                self._show_error(
                    "Seam correction failed", RuntimeError(worker.error)
                )
            elif not valid_target:
                self._set_status(
                    "Seam result discarded because the atlas or its regions changed during correction."
                )
            elif result is not None:
                self._working_image = result
                worker.result = None
                self._after_image_change(
                    "Opposite edge bands blended together; locked pixels and alpha are preserved."
                )
        if worker.result is not None:
            worker.result.close()
            worker.result = None
        if self._seam_progress_dialog is not None:
            self._seam_progress_dialog.finish()
            self._seam_progress_dialog.deleteLater()
            self._seam_progress_dialog = None
        self._seam_cancel_button = None
        self._seam_progress_label = None
        if self._seam_worker is worker:
            self._seam_worker = None
        worker.deleteLater()
        if sip.isdeleted(self):
            return
        if self._close_after_seam_correction:
            self._close_after_seam_correction = False
            self.close()

    def _correct_linked_region_edges(self) -> None:
        if not self._require_image():
            return
        first_index = self._linked_first_region.currentData()
        second_index = self._linked_second_region.currentData()
        if (type(first_index) is not int or type(second_index) is not int
                or not 0 <= first_index < len(self._regions)
                or not 0 <= second_index < len(self._regions)):
            self._set_status("Choose two atlas regions before linking their edges.")
            return
        first_edge = self._linked_first_edge.currentData()
        second_edge = self._linked_second_edge.currentData()
        if not self._seam_endpoints_are_compatible(
                self._regions[first_index], first_edge,
                self._regions[second_index], second_edge):
            self._set_status("Choose opposite edges for a self-connected region.")
            return
        first_region = self._regions[first_index]
        second_region = self._regions[second_index]
        if first_region.get("locked") or second_region.get("locked"):
            self._set_status("Unlock both regions before correcting their linked edges.")
            return
        protected = None
        corrected = None
        try:
            protected = build_locked_region_mask(
                self._working_image.size, self._regions
            )
            corrected = correct_linked_edges(
                self._working_image,
                first_region,
                first_edge,
                second_region,
                second_edge,
                blend_width=self._seam_width.value(),
                strength=self._seam_strength.value() / 100,
                reverse_alignment=self._linked_reverse.isChecked(),
            )
            corrected.paste(self._working_image, (0, 0), protected)
            self._working_image = corrected
            corrected = None
            alignment = "reversed" if self._linked_reverse.isChecked() else "forward"
            self._after_image_change(
                f"Blended {first_region['name']} {first_edge} with "
                f"{second_region['name']} {second_edge} ({alignment} alignment); "
                "locked pixels, alpha, and unrelated pixels are preserved."
            )
        except Exception as error:
            self._show_error("Linked-edge correction failed", error)
        finally:
            if protected is not None:
                protected.close()
            if corrected is not None:
                corrected.close()

    def _show_tiling_preview(self) -> None:
        if not self._require_image():
            return
        self._material_preview_timer.stop()
        preview = None
        try:
            with _render_atlas(self._working_image, self._regions, self._detail_layers, self._shading_layers) as composite:
                preview = tiled_preview(
                    composite,
                    self._tile_columns.value(),
                    self._tile_rows.value(),
                    mirror_x=self._tile_mirror_x.isChecked(),
                    mirror_y=self._tile_mirror_y.isChecked(),
                    radial_segments=(
                        self._tile_radial_segments.value()
                        if self._tile_radial.isChecked() else None
                    ),
                )
            if self._preview_image is not None:
                self._preview_image.close()
            self._preview_image = preview
            self._preview_kind = "tiling"
            preview = None
            self._canvas.set_image(
                self._preview_image, [], candidate_preview=False,
            )
            self._canvas.set_selection_enabled(False)
            if self._tile_radial.isChecked():
                description = f"radial symmetry · {self._tile_radial_segments.value()} sectors"
            else:
                description = (
                    f"{self._tile_columns.value()} × {self._tile_rows.value()} · "
                    f"mirror columns: {'on' if self._tile_mirror_x.isChecked() else 'off'} · "
                    f"mirror rows: {'on' if self._tile_mirror_y.isChecked() else 'off'}"
                )
            self._set_status(f"Repeated preview · {description} · use Return to atlas before editing.")
        except Exception as error:
            self._show_error("Tiling preview failed", error)
        finally:
            if preview is not None:
                preview.close()

    def _refresh_tiling_preview_if_active(self, *_args) -> None:
        if self._preview_kind == "tiling":
            self._show_tiling_preview()

    def _restore_atlas_view(self) -> None:
        self._invalidate_material_workers()
        self._material_preview_timer.stop()
        if self._preview_image is not None:
            self._preview_image.close()
            self._preview_image = None
        self._preview_kind = None
        self._update_material_action_state()
        self._refresh_canvas(refresh_preview=False)
        if self._pending_detection_candidates is not None:
            self._preview_detection_candidate(
                self._detection_review_list.currentRow()
            )

    def _extract_selected(self) -> None:
        if not self._require_image() or not 0 <= self._selected < len(self._regions):
            return
        directory = QFileDialog.getExistingDirectory(self, "Extract Region")
        if not directory:
            return
        try:
            items = extract_regions(self._working_image, [self._regions[self._selected]])
            paths = save_extractions(directory, items)
            self._set_status(f"Extracted region to {paths[0]}")
        except Exception as error:
            self._show_error("Region extraction failed", error)
        finally:
            for _, image in locals().get("items", []):
                image.close()

    def _extract_all(self) -> None:
        if not self._require_image() or not self._regions:
            return
        directory = QFileDialog.getExistingDirectory(self, "Extract All Regions")
        if not directory:
            return
        items = []
        try:
            items = extract_regions(self._working_image, self._regions)
            paths = save_extractions(directory, items)
            self._set_status(f"Extracted {len(paths)} regions.")
        except Exception as error:
            self._show_error("Batch extraction failed", error)
        finally:
            for _, image in items:
                image.close()

    def _replace_selected(self) -> None:
        if not self._require_image() or not 0 <= self._selected < len(self._regions):
            return
        region = self._regions[self._selected]
        if region.get("locked", False):
            self._set_status("Unlock this region before replacing its pixels.")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Replace Region Texture", "",
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.tim *.xnb)",
        )
        if not path:
            return
        replacement = None
        reference_alpha = None
        output = None
        try:
            replacement = load_image(path, pixel_limit=MAX_ATLAS_PIXELS)
            alpha_mode = self._replacement_alpha_mode.currentData()
            reference_alpha = self._load_reference_alpha(alpha_mode)
            output = replace_region(
                self._working_image, region, replacement, alpha_mode=alpha_mode,
                reference_alpha=reference_alpha,
            )
            with build_locked_region_mask(self._working_image.size, self._regions) as protected:
                output.paste(self._working_image, (0, 0), protected)
            self._working_image = output
            output = None
            self._after_image_change(
                f"Replaced {region['name']} at its existing UV coordinates; "
                f"alpha mode: {self._replacement_alpha_mode.currentText()}."
            )
        except Exception as error:
            self._show_error("Region replacement failed", error)
        finally:
            if replacement is not None:
                replacement.close()
            if reference_alpha is not None:
                reference_alpha.close()
            if output is not None:
                output.close()

    def _replace_batch(self) -> None:
        if not self._require_image() or not self._regions:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Batch Replace Regions", "",
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.tim *.xnb)",
        )
        if not paths:
            return
        self._replace_batch_paths(paths)

    def _replace_batch_visually(self) -> None:
        if not self._require_image() or not self._regions:
            return
        from .shared_asset_browser import SharedAssetBrowserDialog

        extensions = {
            ".png", ".tif", ".tiff", ".bmp", ".tga", ".webp",
            ".jpg", ".jpeg", ".dds", ".tim", ".xnb",
        }
        dialog = SharedAssetBrowserDialog(
            self._settings,
            extensions=extensions,
            native_filter=(
                "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg "
                "*.jpeg *.dds *.tim *.xnb);;All Files (*)"
            ),
            parent=self,
            tooltip_mgr=self._tooltip_manager,
            location_key="atlas_replacement_browser_location",
        )
        if dialog.exec():
            paths = dialog.selected_paths()
            if paths:
                self._replace_batch_paths(paths)

    def _replace_batch_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        if len(paths) > len(self._regions):
            self._set_status("Select no more replacement images than atlas regions.")
            return
        loaded = []
        replacements = {}
        reference_alpha = None
        output = None
        try:
            path_by_name = {}
            total_pixels = 0
            for path in paths:
                key = re.sub(r"[^a-z0-9]", "", Path(path).stem.casefold())
                if not key or key in path_by_name:
                    self._set_status(
                        "Replacement filenames must have distinct, nonempty region names."
                    )
                    return
                image = _load_import_image(path, pixel_limit=MAX_ATLAS_PIXELS - total_pixels)
                loaded.append(image)
                total_pixels += image.width * image.height
                if total_pixels > MAX_ATLAS_PIXELS:
                    self._set_status(
                        "Combined replacement images exceed the pixel working limit."
                    )
                    return
                path_by_name[key] = image
            matched_names = set()
            for region in self._regions:
                if region.get("locked", False):
                    continue
                key = re.sub(r"[^a-z0-9]", "", region["name"].casefold())
                if key in path_by_name:
                    if key in matched_names:
                        self._set_status(
                            "Ambiguous region names match a replacement filename. "
                            "Rename the regions before batch replacement."
                        )
                        return
                    matched_names.add(key)
            for index, region in enumerate(self._regions):
                if region.get("locked", False):
                    continue
                key = re.sub(r"[^a-z0-9]", "", region["name"].casefold())
                replacement = path_by_name.get(key)
                if replacement is not None:
                    replacements[index] = replacement
            if not replacements:
                self._set_status("No selected files matched unlocked region names.")
                return
            alpha_mode = self._replacement_alpha_mode.currentData()
            reference_alpha = self._load_reference_alpha(alpha_mode)
            output = replace_regions(
                self._working_image, self._regions, replacements, alpha_mode=alpha_mode,
                reference_alpha=reference_alpha,
            )
            with build_locked_region_mask(self._working_image.size, self._regions) as protected:
                output.paste(self._working_image, (0, 0), protected)
            self._working_image = output
            output = None
            self._after_image_change(
                f"Replaced {len(replacements)} regions by filename; UV coordinates retained; "
                f"alpha mode: {self._replacement_alpha_mode.currentText()}."
            )
        except Exception as error:
            self._show_error("Batch region replacement failed", error)
        finally:
            for image in loaded:
                image.close()
            if reference_alpha is not None:
                reference_alpha.close()
            if output is not None:
                output.close()

    def _choose_reference_alpha(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Reference Alpha Image", self._asset_dialog_start(),
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.tim *.xnb);;All files (*)",
        )
        if path:
            self._remember_asset_dialog_path(path)
            self._replacement_reference_path.setText(path)
            self._replacement_options_btn.setChecked(True)
            self._replacement_alpha_mode.setCurrentIndex(
                self._replacement_alpha_mode.findData("reference")
            )

    def _update_reference_alpha_controls(self, *_args) -> None:
        visible = self._replacement_alpha_mode.currentData() == "reference"
        self._replacement_reference_path.setVisible(visible)
        self._btn_reference_alpha.setVisible(visible)
        self._replacement_reference_resampling.setVisible(visible)
        self._replacement_reference_placement.setVisible(visible)
        self._replacement_reference_offset_x.setVisible(visible)
        self._replacement_reference_offset_y.setVisible(visible)
        self._refresh_project_browser()

    def _load_reference_alpha(self, mode: str) -> Image.Image | None:
        if mode != "reference":
            return None
        path = self._replacement_reference_path.text().strip()
        if not path:
            raise ValueError("Choose a reference-alpha image before replacing.")
        try:
            with Image.open(path) as probe:
                if getattr(probe, "n_frames", 1) != 1:
                    raise ValueError("Reference-alpha image must have one frame.")
        except Image.UnidentifiedImageError:
            pass
        with _load_import_image(path) as source:
            return prepare_reference_alpha(
                source, self._working_image.size,
                resampling=self._replacement_reference_resampling.currentData(),
                placement=self._replacement_reference_placement.currentData(),
                offset=(
                    self._replacement_reference_offset_x.value(),
                    self._replacement_reference_offset_y.value(),
                ),
            )

    def _save_reconstruction(self) -> None:
        if self._export_worker is not None or not self._require_image():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Reconstructed Atlas", "", "PNG Image (*.png)"
        )
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        image = None
        try:
            if self._upscale.value() == 1 and _supports_atlas_document(self._working_image):
                checkpoint = (self._history[self._history_index][0]
                              if self._history_index >= 0 else None)
                if (isinstance(checkpoint, TileDocument)
                        and _atlas_images_equal(checkpoint, self._working_image)):
                    image = checkpoint.copy()
                else:
                    image = TileDocument.from_image(self._working_image)
            else:
                image = self._working_image.copy()
            snapshot = dict(
                image=image, regions=copy.deepcopy(self._regions),
                details=copy.deepcopy(self._detail_layers),
                shading=copy.deepcopy(self._shading_layers), upscale=self._upscale.value(),
            )
            worker = _AtlasExportWorker(snapshot, path)
        except Exception as error:
            if image is not None:
                image.close()
            self._show_error("Atlas reconstruction failed", error)
            return
        self._export_worker = worker
        _EXPORT_WORKERS.add(worker)
        self.destroyed.connect(worker.cancel)
        worker.result_ready.connect(
            lambda error, cancelled, w=worker: self._reconstruction_export_result(w, error, cancelled)
        )
        worker.finished.connect(lambda w=worker: _EXPORT_WORKERS.discard(w))
        worker.finished.connect(lambda w=worker: self._reconstruction_export_finished(w))
        self._btn_export_atlas.setEnabled(False)
        self._btn_save_reconstruction.setEnabled(False)
        self._btn_cancel_export.setEnabled(True)
        self._btn_cancel_export.show()
        self._set_status("Exporting reconstructed PNG…")
        worker.start()

    def _cancel_reconstruction_export(self):
        if self._export_worker is not None:
            self._export_worker.cancel()
            self._btn_cancel_export.setEnabled(False)
            self._set_status("Cancelling reconstructed PNG export…")

    def _reconstruction_export_result(self, worker, error, cancelled):
        if sip.isdeleted(self) or self._close_after_export:
            return
        if cancelled:
            self._set_status("Reconstructed PNG export cancelled.")
        elif error:
            self._show_error("Atlas reconstruction failed", RuntimeError(error))
        else:
            self._set_status(
                f"Reconstructed PNG saved to {worker.path}; all regions kept at their UV coordinates."
            )

    def _reconstruction_export_finished(self, worker):
        worker.deleteLater()
        if sip.isdeleted(self):
            return
        self._export_worker = None
        self._btn_cancel_export.hide()
        self._btn_save_reconstruction.setEnabled(True)
        self._update_primary_action_state()
        if self._close_after_export:
            self.close()

    def _resize_atlas_dialog(self) -> None:
        if not self._require_image():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Resize Atlas")
        layout = QFormLayout(dialog)
        width = QSpinBox()
        height = QSpinBox()
        width.setRange(1, MAX_ATLAS_PIXELS)
        height.setRange(1, MAX_ATLAS_PIXELS)
        width.setAccessibleName("Resized atlas width")
        height.setAccessibleName("Resized atlas height")
        width.setValue(self._working_image.width)
        height.setValue(self._working_image.height)
        proportional = QCheckBox("Keep aspect ratio")
        proportional.setChecked(True)
        proportional.setAccessibleName("Keep atlas aspect ratio")
        height.setEnabled(False)
        aspect = self._working_image.height / self._working_image.width

        def update_height(value):
            if proportional.isChecked():
                previous = height.blockSignals(True)
                height.setValue(max(1, round(value * aspect)))
                height.blockSignals(previous)

        width.valueChanged.connect(update_height)
        proportional.toggled.connect(height.setDisabled)
        proportional.toggled.connect(lambda checked: update_height(width.value()) if checked else None)
        resampling = QComboBox()
        resampling.addItem("Smooth color; preserve alpha values", "smooth")
        resampling.addItem("Nearest neighbor", "nearest")
        resampling.setAccessibleName("Atlas color resampling")
        if self._tooltip_manager is not None:
            for control, key in (
                (width, "atlas_resize_width"),
                (height, "atlas_resize_height"),
                (proportional, "atlas_resize_proportional"),
                (resampling, "atlas_resize_resampling"),
            ):
                self._tooltip_manager.register(control, key)
        layout.addRow("Width", width)
        layout.addRow("Height", height)
        layout.addRow("", proportional)
        layout.addRow("Resampling", resampling)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._resize_atlas_to_size(
                (width.value(), height.value()),
                resampling=resampling.currentData(),
            )

    def _resize_atlas_to_size(self, size, *, resampling="smooth") -> None:
        if not self._require_image():
            return
        self._restore_atlas_view()
        resized_image = None
        try:
            old_image = self._working_image
            old_regions = self._regions
            old_tokens = [self._region_token(region) for region in old_regions]
            if (0 <= self._history_index < len(self._history_material_settings)
                    and self._history_material_settings[self._history_index] is None):
                self._history_material_settings[self._history_index] = (
                    self._material_history_snapshot()
                )
            resized_image, resized_regions = resize_atlas(
                old_image, old_regions, size, resampling=resampling,
            )
            sx, sy = (
                resized_image.width / old_image.width,
                resized_image.height / old_image.height,
            )
            resized_details = resize_layers(
                self._detail_layers, sx, sy, resized_regions, old_regions,
            )
            resized_shading = resize_shading_layers(
                self._shading_layers, old_image.size, resized_image.size,
            )
            token_indexes = {token: index for index, token in enumerate(old_tokens)}

            def remap_sampling_records(records, *, contour):
                retained = []
                for record in records:
                    index = token_indexes.get(record.get("_token"))
                    if index is None:
                        continue
                    old_region = old_regions[index]
                    new_region = resized_regions[index]
                    allowed = (
                        set(silhouette_contour_vertices(new_region))
                        if contour else None
                    )
                    handles = []
                    seen = set()
                    for handle in record["handles"]:
                        x, y = handle["point"]
                        if contour:
                            point = (
                                round(x * new_region["width"] / old_region["width"]),
                                round(y * new_region["height"] / old_region["height"]),
                            )
                            if allowed:
                                point = min(
                                    allowed,
                                    key=lambda candidate: (
                                        (candidate[0] - point[0]) ** 2
                                        + (candidate[1] - point[1]) ** 2
                                    ),
                                )
                        else:
                            point = (
                                x * max(0, new_region["width"] - 1)
                                / max(1, old_region["width"] - 1),
                                y * max(0, new_region["height"] - 1)
                                / max(1, old_region["height"] - 1),
                            )
                        key = tuple(point)
                        if key in seen:
                            continue
                        seen.add(key)
                        updated = copy.deepcopy(handle)
                        updated["point"] = list(point)
                        handles.append(updated)
                    record = copy.deepcopy(record)
                    record["region"] = self._contour_region_identity(new_region)
                    record["handles"] = handles
                    if handles:
                        retained.append(record)
                return retained

            contours = remap_sampling_records(
                self._contour_sampling_records, contour=True,
            )
            interiors = remap_sampling_records(
                self._interior_sampling_records, contour=False,
            )
            resized_details = validate_layers(resized_details)
            self._working_image = resized_image
            resized_image = None
            self._regions = resized_regions
            self._region_tokens = list(zip(self._regions, old_tokens))
            self._contour_sampling_records = contours
            self._interior_sampling_records = interiors
            self._detail_layers = resized_details
            self._shading_layers = resized_shading
            self._contour_vertices_region = None
            self._contour_vertices_identity = None
            self._seam_width.setValue(max(
                1, round(self._seam_width.value() * math.sqrt(sx * sy))
            ))
            self._refresh_details(
                min(self._detail_list.currentRow(), len(self._detail_layers) - 1)
            )
            self._after_region_change(
                f"Resized atlas to {size[0]} × {size[1]}; alpha values and region placement preserved.",
                clear_links=False,
            )
            self._history_material_settings[self._history_index] = (
                self._material_history_snapshot()
            )
        except Exception as error:
            self._show_error("Atlas resize failed", error)
        finally:
            if resized_image is not None:
                resized_image.close()

    def _save_project_dialog(self) -> None:
        self._save_project_dialog_impl(template=False)

    def _save_template_dialog(self) -> None:
        self._save_project_dialog_impl(template=True)

    def _create_atlas_workspace_dialog(self) -> None:
        projects, _ = QFileDialog.getOpenFileNames(
            self, "Select Atlas Projects for Workspace", "",
            "Atlas projects (*.atlas.json)",
        )
        if not projects:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Create Multi-Atlas Workspace", "",
            "Atlas workspace (*.atlas-workspace.json)",
        )
        if not path:
            return
        if not path.endswith(".atlas-workspace.json"):
            path += ".atlas-workspace.json"
        try:
            self._create_atlas_workspace(projects, path)
            self._set_status(
                f"Created workspace with {len(projects)} atlas project(s). "
                "Each project retains its own edit and undo history."
            )
            self._show_atlas_workspace(path)
        except Exception as error:
            self._show_error("Cannot create atlas workspace", error)

    def _create_atlas_workspace(self, projects, workspace_path):
        manifest = Path(workspace_path).absolute()
        root = manifest.parent.resolve()
        inputs = []
        for path in projects:
            project = Path(path).absolute().resolve()
            try:
                reference = project.relative_to(root).as_posix()
            except ValueError as error:
                raise ValueError(
                    "Workspace projects must be inside the workspace folder."
                ) from error
            inputs.append((project, reference))
        document = migrate_legacy_projects(inputs)
        write_workspace(manifest, document)
        self._atlas_workspace_path = str(manifest)
        return document

    def _open_atlas_workspace_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Multi-Atlas Workspace", "",
            "Atlas workspaces (*.atlas-workspace.json)",
        )
        if path:
            self._show_atlas_workspace(path)

    def _show_atlas_workspace(self, path: str) -> None:
        document = read_workspace(path)
        dialog = QDialog(self)
        dialog.setWindowTitle("Multi-Atlas Workspace")
        dialog.resize(620, 420)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "Workspace members retain stable atlas and region IDs. Open a member "
            "to edit it in Atlas Builder. Selected material and seam operations "
            "share durable undo. Unsaved drafts are checkpointed per member; "
            "opening a member with a draft restores it independently."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        members = QListWidget()
        members.setAccessibleName("Workspace atlas projects")
        for atlas in document["atlases"]:
            try:
                resolved = resolve_region_ids(path, atlas["id"])
                state = f"{len(resolved)} regions · IDs verified"
                if self._workspace_member_recovery_file(
                        path, atlas["id"]).is_file():
                    state += " · unsaved draft"
            except (OSError, ValueError) as error:
                state = f"Unavailable or changed · {error}"
            item = QListWidgetItem(f"{atlas['project']}  —  {state}")
            item.setData(Qt.ItemDataRole.UserRole, atlas["id"])
            members.addItem(item)
        if members.count():
            members.setCurrentRow(0)
        if self._tooltip_manager is not None:
            self._tooltip_manager.register(members, "atlas_workspace_members")
        layout.addWidget(members, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open
            | QDialogButtonBox.StandardButton.Cancel
        )
        open_button = buttons.button(QDialogButtonBox.StandardButton.Open)
        open_button.setEnabled(bool(members.count()))
        open_button.setAccessibleName("Open selected workspace atlas")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            current = members.currentItem()
            if current is not None:
                self._open_workspace_member(path, current.data(Qt.ItemDataRole.UserRole))

    def _open_workspace_member(self, workspace_path: str, atlas_id: str) -> None:
        try:
            if (self._workspace_atlas_id is not None
                    and not self._checkpoint_workspace_member()):
                return
            same_workspace = (
                self._atlas_workspace_path
                and Path(self._atlas_workspace_path).resolve()
                == Path(workspace_path).resolve()
            )
            document = read_workspace(workspace_path)
            if not same_workspace:
                self._load_workspace_history(workspace_path, document["id"])
            elif not self._workspace_history_path:
                self._load_workspace_history(workspace_path, document["id"])
            atlas = next(
                (entry for entry in document["atlases"] if entry["id"] == atlas_id),
                None,
            )
            if atlas is None:
                raise ValueError("Selected atlas is no longer in the workspace.")
            root = Path(workspace_path).absolute().parent.resolve()
            project = (root / atlas["project"]).resolve()
            if not project.is_relative_to(root):
                raise ValueError("Workspace project resolves outside the workspace.")
            metadata = _load_project_metadata(project)
            if metadata["size"][0] * metadata["size"][1] > MAX_ATLAS_PIXELS:
                raise ValueError(
                    "Large tile-backed atlases cannot enter a workspace until "
                    "transactional workspace autosave and recovery are supported."
                )
            recovery_path = self._workspace_member_recovery_file(
                workspace_path, atlas_id,
            )
            if recovery_path.is_file():
                recovery = _load_project_metadata(recovery_path)
                metadata = recovery["settings"].get("workspace_recovery")
                if not self._restore_workspace_recovery(
                        recovery, metadata, recovery_path=recovery_path,
                        save_active=False):
                    return
                self._set_status(
                    f"Restored unsaved member draft for {atlas['project']}; "
                    "save the member to publish it."
                )
                return
            resolved = resolve_region_ids(workspace_path, atlas_id)
            if not self._load_project(str(project)):
                return
            if not same_workspace:
                self._workspace_history_path = self._workspace_history_file(
                    workspace_path
                )
            self._atlas_workspace_path = str(Path(workspace_path).absolute())
            self._workspace_atlas_id = atlas_id
            self._workspace_region_ids_by_token = {
                self._region_token(region): region_id
                for (region_id, _saved_region), region
                in zip(resolved, self._regions)
            }
            self._workspace_project_fingerprint = self._workspace_project_digest(project)
            self._workspace_member_dirty = False
            self._workspace_clean_state = self._workspace_state_digest()
            self._btn_workspace_material.setEnabled(True)
            self._btn_workspace_seams.setEnabled(True)
            self._btn_workspace_export_lod.setEnabled(True)
            self._btn_save_workspace_member.setEnabled(True)
            self._set_status(
                f"Opened workspace member {atlas['project']} · "
                f"{len(resolved)} stable region IDs verified."
            )
            self._btn_recover.setVisible(
                self._recovery_path.is_file()
                or self._workspace_has_member_recovery(workspace_path)
            )
        except Exception as error:
            self._show_error("Cannot open workspace atlas", error)

    @staticmethod
    def _workspace_history_file(workspace_path: str | Path) -> Path:
        path = Path(workspace_path).absolute()
        return path.with_name(path.name + ".history.json")

    @staticmethod
    def _workspace_member_recovery_file(
            workspace_path: str | Path, atlas_id: str) -> Path:
        path = Path(workspace_path).absolute()
        return path.with_name(path.name + ".member-recovery") / (
            atlas_id + ".atlas.json"
        )

    @classmethod
    def _workspace_has_member_recovery(cls, workspace_path) -> bool:
        path = Path(workspace_path).absolute()
        directory = path.with_name(path.name + ".member-recovery")
        return directory.is_dir() and any(directory.glob("*.atlas.json"))

    def _update_recovery_button(self) -> None:
        has_workspace_recovery = bool(
            self._atlas_workspace_path
            and self._workspace_has_member_recovery(self._atlas_workspace_path)
        )
        self._btn_recover.setVisible(
            self._recovery_path.is_file() or has_workspace_recovery
        )

    def _checkpoint_workspace_member(self) -> bool:
        if (self._workspace_atlas_id is None or not self._atlas_workspace_path
                or self._working_image is None or not self._workspace_member_dirty):
            return True
        try:
            project = self._workspace_member_path()
            if (self._workspace_project_fingerprint is not None
                    and self._workspace_project_digest(project)
                    != self._workspace_project_fingerprint):
                raise ValueError(
                    "Workspace member changed on disk after it was opened; "
                    "cannot checkpoint over external edits"
                )
            metadata = self._workspace_recovery_settings()
            settings = self._project_settings()
            settings["workspace_recovery"] = metadata
            checkpoint = self._workspace_member_recovery_file(
                self._atlas_workspace_path, self._workspace_atlas_id,
            )
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            save_project(
                checkpoint, self._source_path, self._working_image.size,
                self._regions, settings, self._project_image_for_save(),
            )
            return True
        except Exception as error:
            self._show_error("Cannot checkpoint workspace atlas", error)
            return False

    def _ensure_workspace_members_have_no_drafts(
            self, workspace_path, atlas_ids) -> None:
        for atlas_id in set(atlas_ids):
            if atlas_id == self._workspace_atlas_id:
                continue
            checkpoint = self._workspace_member_recovery_file(
                workspace_path, atlas_id,
            )
            if checkpoint.is_file():
                raise ValueError(
                    "A participating workspace member has an unsaved draft. "
                    "Open that member and use Save Workspace Member before "
                    "running a coordinated operation."
                )

    def _load_workspace_history(self, workspace_path, workspace_id) -> None:
        history_path = self._workspace_history_file(workspace_path)
        self._workspace_history_path = history_path
        self._workspace_history = []
        self._workspace_history_index = 0
        if not history_path.is_file():
            return
        document = read_history(
            history_path, Path(workspace_path).absolute().parent, workspace_id,
        )
        transactions = document["transactions"]
        for transaction in transactions:
            transaction["workspace"] = Path(workspace_path).absolute()
        pending = document["pending"]
        if pending is not None:
            pending["workspace"] = Path(workspace_path).absolute()
            self._recover_pending_workspace_transaction(pending)
        self._workspace_history = transactions
        self._workspace_history_index = document["index"]
        if pending is not None:
            write_history(
                history_path, workspace_id, transactions,
                document["index"],
            )

    def _persist_workspace_history(self, pending=None) -> None:
        if not self._atlas_workspace_path:
            return
        workspace_path = Path(self._atlas_workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        write_history(
            self._workspace_history_file(workspace_path),
            workspace["id"],
            self._workspace_history,
            self._workspace_history_index,
            pending=pending,
        )

    def _recover_pending_workspace_transaction(self, transaction) -> None:
        workspace_path = Path(transaction["workspace"])
        before_projects = transaction["before_projects"]
        after_projects = transaction["after_projects"]
        expected = {
            path: (before_projects[path], after_projects[path])
            for path in before_projects
        }
        with open(workspace_path, "rb") as stream:
            current_manifest = stream.read(MAX_WORKSPACE_BYTES + 1)
        if len(current_manifest) > MAX_WORKSPACE_BYTES:
            raise ValueError("Workspace manifest exceeds its recovery size limit")
        before_manifest = transaction["before_manifest"]
        after_manifest = transaction["after_manifest"]
        if current_manifest not in (before_manifest, after_manifest):
            raise ValueError(
                "Workspace manifest changed during an interrupted transaction; "
                "recovery will not overwrite external changes"
            )
        current_projects = {}
        for path, (before, after) in expected.items():
            current = self._workspace_project_bytes(path)
            if current not in (before, after):
                raise ValueError(
                    f"{path.name} changed during an interrupted transaction; "
                    "recovery will not overwrite external changes"
                )
            current_projects[path] = current
        try:
            for path, (before, _after) in expected.items():
                with staged_output_path(
                        path, preserve_existing_mode=True) as staged:
                    with open(staged, "wb") as stream:
                        stream.write(before)
                        stream.flush()
                        os.fsync(stream.fileno())
            with staged_output_path(
                    workspace_path, preserve_existing_mode=True) as staged:
                with open(staged, "wb") as stream:
                    stream.write(before_manifest)
                    stream.flush()
                    os.fsync(stream.fileno())
        except Exception:
            for path, current in current_projects.items():
                with staged_output_path(
                        path, preserve_existing_mode=True) as staged:
                    with open(staged, "wb") as stream:
                        stream.write(current)
                        stream.flush()
                        os.fsync(stream.fileno())
            with staged_output_path(
                    workspace_path, preserve_existing_mode=True) as staged:
                with open(staged, "wb") as stream:
                    stream.write(current_manifest)
                    stream.flush()
                    os.fsync(stream.fileno())
            self._persist_workspace_history()
            raise

    def _apply_material_to_workspace_dialog(
            self, *, prefer_workspace_source=False) -> None:
        if self._workspace_atlas_id is None or not self._atlas_workspace_path:
            self._set_status("Open a workspace first.")
            return

        try:
            workspace = read_workspace(self._atlas_workspace_path)
            dialog = QDialog(self)
            dialog.setWindowTitle(
                "Match Workspace Complexion Reference"
                if prefer_workspace_source else "Apply Material Across Workspace"
            )
            dialog.resize(520, 480)
            layout = QVBoxLayout(dialog)
            intro = QLabel(
                "Select an unlocked reference skin region and one or more target "
                "body regions, or include saved workspace links. The reference "
                "texture is fitted with the current mapping in one shared "
                "transaction. Destination alpha, placement, locked regions, and "
                "unrelated pixels are preserved."
                if prefer_workspace_source else
                "Select unlocked regions from one or more atlases. Apply the "
                "loaded material or transfer a workspace region's texture using "
                "the current mapping in one shared transaction. Destination "
                "alpha, placement, locked regions, and unrelated pixels are preserved."
            )
            intro.setWordWrap(True)
            layout.addWidget(intro)
            transfer_source = QCheckBox(
                "Use a workspace region as the texture source"
            )
            transfer_source.setToolTip(
                "Fit a selected unlocked workspace region into the checked targets "
                "using the active mapping controls."
            )
            if self._tooltip_manager is not None:
                self._tooltip_manager.register(
                    transfer_source, "atlas_workspace_material"
                )
            transfer_source.setChecked(
                bool(prefer_workspace_source) or self._material is None
            )
            source_region = QComboBox()
            source_region.setAccessibleName("Workspace texture source region")
            if self._tooltip_manager is not None:
                self._tooltip_manager.register(
                    source_region, "atlas_workspace_material"
                )
            for atlas in workspace["atlases"]:
                for region_id, region in resolve_region_ids(
                        self._atlas_workspace_path, atlas["id"]):
                    if region.get("locked", False):
                        continue
                    source_region.addItem(
                        f"{atlas['project']}  ·  {region.get('name', 'Region')}",
                        (atlas["id"], region_id),
                    )
            if source_region.count() == 0:
                transfer_source.setEnabled(False)
            source_region.setEnabled(transfer_source.isChecked())
            transfer_source.toggled.connect(source_region.setEnabled)
            mirror_source = QCheckBox("Mirror texture source horizontally")
            mirror_source.setAccessibleName("Mirror workspace texture source")
            mirror_source.setEnabled(transfer_source.isChecked())
            transfer_source.toggled.connect(mirror_source.setEnabled)
            if self._tooltip_manager is not None:
                self._tooltip_manager.register(
                    mirror_source, "atlas_workspace_mirror",
                )
            include_links = QCheckBox(
                "Include saved links for selected source region"
            )
            include_links.setChecked(True)
            link_mirror = QCheckBox("Mirror linked targets horizontally")
            if self._tooltip_manager is not None:
                self._tooltip_manager.register(
                    include_links, "atlas_workspace_linked_edit",
                )
                self._tooltip_manager.register(
                    link_mirror, "atlas_workspace_linked_edit",
                )
            layout.addWidget(transfer_source)
            layout.addWidget(source_region)
            layout.addWidget(mirror_source)
            layout.addWidget(include_links)
            layout.addWidget(link_mirror)
            members = QListWidget()
            members.setAccessibleName("Workspace material target regions")
            for atlas in workspace["atlases"]:
                resolved = resolve_region_ids(
                    self._atlas_workspace_path, atlas["id"]
                )
                for region_id, region in resolved:
                    item = QListWidgetItem(
                        f"{atlas['project']}  ·  {region.get('name', 'Region')}"
                    )
                    item.setData(
                        Qt.ItemDataRole.UserRole, (atlas["id"], region_id)
                    )
                    item.setFlags(
                        item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                    )
                    item.setCheckState(Qt.CheckState.Unchecked)
                    if region.get("locked", False):
                        item.setFlags(
                            item.flags() & ~Qt.ItemFlag.ItemIsEnabled
                        )
                        item.setText(item.text() + "  ·  locked")
                    members.addItem(item)
            if self._tooltip_manager is not None:
                self._tooltip_manager.register(members, "atlas_workspace_material")
            layout.addWidget(members, 1)
            template_row = QHBoxLayout()
            save_correspondence = QPushButton("Save selection…")
            load_correspondence = QPushButton("Load selection…")
            save_links = QPushButton("Save selected as links")
            save_correspondence.setAccessibleName("Save workspace correspondence")
            load_correspondence.setAccessibleName("Load workspace correspondence")
            save_links.setAccessibleName("Save selected workspace region links")
            if self._tooltip_manager is not None:
                for button in (
                        save_correspondence, load_correspondence, save_links):
                    self._tooltip_manager.register(
                        button,
                        ("atlas_workspace_linked_edit" if button is save_links
                         else "atlas_workspace_correspondence"),
                    )

            def selected_targets():
                return [
                    members.item(index).data(Qt.ItemDataRole.UserRole)
                    for index in range(members.count())
                    if members.item(index).checkState() == Qt.CheckState.Checked
                ]

            def save_selection():
                path, _ = QFileDialog.getSaveFileName(
                    dialog, "Save Workspace Correspondence", "",
                    "Atlas correspondence (*.atlas-correspondence.json)",
                )
                if not path:
                    return
                if not path.endswith(".atlas-correspondence.json"):
                    path += ".atlas-correspondence.json"
                try:
                    source = source_region.currentData()
                    document = {
                        "format": "formatomancer-atlas-correspondence",
                        "version": 1, "workspace_id": workspace["id"],
                        "source": list(source) if source else None,
                        "targets": [list(target) for target in selected_targets()],
                        "mirror": mirror_source.isChecked(),
                    }
                    write_correspondence_template(
                        path, document, read_workspace(self._atlas_workspace_path),
                    )
                except (OSError, ValueError, TypeError) as error:
                    self._show_error("Cannot save workspace correspondence", error)

            def load_selection():
                path, _ = QFileDialog.getOpenFileName(
                    dialog, "Load Workspace Correspondence", "",
                    "Atlas correspondence (*.atlas-correspondence.json)",
                )
                if not path:
                    return
                try:
                    source, targets, mirror = read_correspondence_template(
                        path, read_workspace(self._atlas_workspace_path),
                    )
                    source_index = next(
                        (index for index in range(source_region.count())
                         if source_region.itemData(index) == source), -1,
                    )
                    items = {
                        members.item(index).data(Qt.ItemDataRole.UserRole):
                        members.item(index)
                        for index in range(members.count())
                    }
                    if (source_index < 0 or any(
                            target not in items or not (
                                items[target].flags() & Qt.ItemFlag.ItemIsEnabled
                            ) for target in targets)):
                        raise ValueError("A correspondence region is locked or unavailable")
                    source_region.setCurrentIndex(source_index)
                    transfer_source.setChecked(True)
                    mirror_source.setChecked(mirror)
                    for reference, item in items.items():
                        item.setCheckState(
                            Qt.CheckState.Checked if reference in targets
                            else Qt.CheckState.Unchecked
                        )
                except (OSError, ValueError, TypeError) as error:
                    self._show_error("Cannot load workspace correspondence", error)

            def save_selected_links():
                source = source_region.currentData()
                targets = selected_targets()
                if not source or not targets:
                    self._set_status("Choose a source and at least one target region.")
                    return
                try:
                    current_workspace = read_workspace(self._atlas_workspace_path)
                    links_path = Path(self._atlas_workspace_path).with_name(
                        Path(self._atlas_workspace_path).name + ".links.json"
                    )
                    links = (
                        [{
                            "id": link["id"],
                            "source": list(link["source"]),
                            "target": list(link["target"]),
                            "mirror": link["mirror"],
                        } for link in read_workspace_links(
                            links_path, current_workspace,
                        )]
                        if links_path.is_file() else []
                    )
                    seams = (
                        [{
                            **record,
                            "first": list(record["first"]),
                            "second": list(record["second"]),
                        } for record in read_workspace_seam_links(
                            links_path, current_workspace,
                        )]
                        if links_path.is_file() else []
                    )
                    by_pair = {
                        (tuple(link["source"]), tuple(link["target"])): link
                        for link in links
                    }
                    for target in targets:
                        target = tuple(target)
                        if target == tuple(source):
                            raise ValueError("A region cannot be linked to itself")
                        key = (tuple(source), target)
                        link = by_pair.get(key)
                        if link is None:
                            link = {
                                "id": str(uuid.uuid4()),
                                "source": list(source), "target": list(target),
                                "mirror": link_mirror.isChecked(),
                            }
                            links.append(link)
                            by_pair[key] = link
                        else:
                            link["mirror"] = link_mirror.isChecked()
                    write_workspace_links(
                        links_path,
                        {
                            "format": "formatomancer-texture-atlas-workspace-links",
                            "version": 1, "workspace_id": current_workspace["id"],
                            "links": links, "seams": seams,
                        },
                        current_workspace,
                    )
                    self._set_status(
                        f"Saved {len(targets)} persistent workspace region link(s)."
                    )
                except (OSError, ValueError, TypeError) as error:
                    self._show_error("Cannot save workspace region links", error)

            save_correspondence.clicked.connect(save_selection)
            load_correspondence.clicked.connect(load_selection)
            save_links.clicked.connect(save_selected_links)
            template_row.addWidget(save_correspondence)
            template_row.addWidget(load_correspondence)
            template_row.addWidget(save_links)
            layout.addLayout(template_row)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Apply
                | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            targets = selected_targets()
            if not targets:
                self._set_status("Select at least one unlocked workspace region.")
                return
            mirrored_targets = set()
            if include_links.isChecked():
                source_ref = source_region.currentData()
                links_path = Path(self._atlas_workspace_path).with_name(
                    Path(self._atlas_workspace_path).name + ".links.json"
                )
                if source_ref and links_path.is_file():
                    links = read_workspace_links(
                        links_path, read_workspace(self._atlas_workspace_path),
                    )
                    source_regions = dict(resolve_region_ids(
                        self._atlas_workspace_path, source_ref[0],
                    ))
                    source_region_value = source_regions.get(source_ref[1])
                    if source_region_value is None or (
                            transfer_source.isChecked()
                            and source_region_value.get("locked", False)):
                        raise ValueError(
                            "Linked texture source is locked or unavailable"
                        )
                    for link in links:
                        if link["source"] == tuple(source_ref):
                            if link["target"] not in targets:
                                targets.append(link["target"])
                            if link["mirror"]:
                                mirrored_targets.add(link["target"])
            previous_material = self._material
            source_material = None
            try:
                if transfer_source.isChecked():
                    if not self._save_workspace_member():
                        return
                    source_material = self._workspace_region_texture(
                        self._atlas_workspace_path,
                        source_region.currentData(),
                    )
                    if mirror_source.isChecked():
                        mirrored = ImageOps.mirror(source_material)
                        source_material.close()
                        source_material = mirrored
                    self._material = source_material
                elif self._material is None:
                    self._set_status(
                        "Load a material or select a workspace source region."
                    )
                    return
                landmarks = (
                    self._edit_workspace_perspective_landmarks(
                        targets, source_ref=source_region.currentData(),
                        mirrored_targets=mirrored_targets,
                    )
                    if self._material_mapping.currentData() == "perspective"
                    else {}
                )
                if landmarks is None:
                    return
                self._apply_workspace_material(
                    targets, perspective_landmarks=landmarks,
                    mirrored_targets=mirrored_targets,
                    show_preview=True,
                )
            finally:
                self._material = previous_material
                if source_material is not None:
                    source_material.close()
        except Exception as error:
            self._show_error("Cannot apply workspace texture", error)

    def _workspace_region_texture(self, workspace_path, source_ref):
        if (type(source_ref) is not tuple or len(source_ref) != 2
                or any(type(value) is not str for value in source_ref)):
            raise ValueError("Select a valid workspace source region")
        workspace_path = Path(workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        atlas = next(
            (entry for entry in workspace["atlases"]
             if entry["id"] == source_ref[0]),
            None,
        )
        if atlas is None:
            raise ValueError("Texture source atlas is no longer in the workspace")
        regions = dict(resolve_region_ids(workspace_path, source_ref[0]))
        region = regions.get(source_ref[1])
        if region is None or region.get("locked", False):
            raise ValueError("Texture source region is locked or unavailable")
        project_path = (workspace_path.parent.resolve() / atlas["project"]).resolve()
        if not project_path.is_relative_to(workspace_path.parent.resolve()):
            raise ValueError("Workspace project resolves outside the workspace")
        project = _load_project_metadata(project_path)
        image = self._workspace_project_image(project)
        try:
            box = (
                region["x"], region["y"],
                region["x"] + region["width"],
                region["y"] + region["height"],
            )
            cropped = image.crop(box).convert("RGBA")
            mask = _region_shape_mask(
                (region["width"], region["height"]), region,
            )
            if mask is None:
                return cropped
            try:
                alpha = cropped.getchannel("A")
                try:
                    masked_alpha = ImageChops.multiply(alpha, mask)
                    try:
                        cropped.putalpha(masked_alpha)
                    finally:
                        masked_alpha.close()
                finally:
                    alpha.close()
                return cropped
            finally:
                mask.close()
        finally:
            image.close()

    def _prompt_layout_region_rebinding(
            self, normalized, workspace, source_ref, target_refs):
        if source_ref is None:
            raise ValueError(
                "Choose the current workspace source region before rebinding."
            )
        available = []
        workspace_path = Path(self._atlas_workspace_path).absolute()
        for atlas in workspace["atlases"]:
            for region_id, region in resolve_region_ids(
                    workspace_path, atlas["id"]):
                if region.get("locked", False):
                    continue
                reference = (atlas["id"], region_id)
                available.append((
                    reference,
                    f"{atlas['project']} · {region.get('name', 'Region')}",
                ))
        references = [normalized["source"]] + [
            target["region"] for target in normalized["targets"]
        ]
        if len(available) < len(references):
            raise ValueError("Not enough unlocked destination regions to rebind.")

        dialog = QDialog(self)
        dialog.setWindowTitle("Rebind Workspace Layout Regions")
        dialog.resize(640, 440)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "This layout belongs to another workspace. Map every source and "
            "target region explicitly to an unlocked region in the current "
            "workspace. The mapping is accepted only if it matches the current "
            "source and selected targets."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        combos = {}
        for old_reference in references:
            combo = QComboBox()
            combo.addItem("Choose destination region…", None)
            for reference, label in available:
                combo.addItem(label, reference)
            combo.setCurrentIndex(0)
            form.addRow(
                f"Template region {old_reference[1][:8]}…", combo,
            )
            combos[old_reference] = combo
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            raise ValueError("Workspace layout rebinding was cancelled.")
        mapping = {
            old_reference: combo.currentData()
            for old_reference, combo in combos.items()
        }
        if any(value is None for value in mapping.values()):
            raise ValueError("Map every template region before continuing.")
        if (mapping[normalized["source"]] != tuple(source_ref)
                or {
                    mapping[target["region"]]
                    for target in normalized["targets"]
                } != set(target_refs)):
            raise ValueError(
                "Rebinding must map the template to the current source and "
                "selected target regions."
            )
        return mapping

    def _edit_workspace_perspective_landmarks(
            self, targets, *, source_ref=None, mirrored_targets=None):
        workspace_path = Path(self._atlas_workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        region_labels = {}
        for atlas in workspace["atlases"]:
            for region_id, region in resolve_region_ids(
                    workspace_path, atlas["id"]):
                region_labels[(atlas["id"], region_id)] = (
                    f"{atlas['project']} · {region.get('name', 'Region')}"
                )
        references = [tuple(target) for target in targets]
        if not references or any(reference not in region_labels
                                 for reference in references):
            raise ValueError("A perspective target is no longer available")

        defaults = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
        if (self._material_custom_points.isChecked()
                and 0 <= self._selected < len(self._regions)):
            active = self._regions[self._selected]
            width = max(1, active["width"] - 1)
            height = max(1, active["height"] - 1)
            defaults = tuple(
                (point[0].value() / width, point[1].value() / height)
                for point in self._material_points
            )
        dialog = QDialog(self)
        dialog.setWindowTitle("Perspective Landmarks per Target")
        dialog.resize(460, 300)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "Set normalized destination corners for each selected region. "
            "Values range from 0 to 1; defaults follow the current material mapping."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        target_combo = QComboBox()
        target_combo.setAccessibleName("Perspective landmark target region")
        for reference in references:
            target_combo.addItem(region_labels[reference], reference)
        if self._tooltip_manager is not None:
            self._tooltip_manager.register(
                target_combo, "atlas_workspace_material",
            )
        layout.addWidget(target_combo)
        form = QFormLayout()
        controls = []
        for corner in ("Top left", "Top right", "Bottom right", "Bottom left"):
            pair = []
            for axis in ("X", "Y"):
                control = QDoubleSpinBox()
                control.setRange(0.0, 1.0)
                control.setSingleStep(0.01)
                control.setDecimals(3)
                control.setAccessibleName(f"{corner} landmark {axis.lower()}")
                if self._tooltip_manager is not None:
                    self._tooltip_manager.register(
                        control, "atlas_workspace_material",
                    )
                pair.append(control)
            row = QHBoxLayout()
            row.addWidget(QLabel("X"))
            row.addWidget(pair[0])
            row.addWidget(QLabel("Y"))
            row.addWidget(pair[1])
            form.addRow(corner, row)
            controls.append(pair)
        layout.addLayout(form)
        points_by_target = {}

        def capture_current(reference):
            if reference is not None:
                points_by_target[reference] = tuple(
                    (pair[0].value(), pair[1].value())
                    for pair in controls
                )

        current_index = [target_combo.currentIndex()]

        def show_target(index):
            previous = current_index[0]
            if previous >= 0 and index != previous:
                capture_current(target_combo.itemData(previous))
            current_index[0] = index
            values = points_by_target.get(
                target_combo.itemData(index), defaults,
            )
            for pair, point in zip(controls, values):
                pair[0].setValue(point[0])
                pair[1].setValue(point[1])

        target_combo.currentIndexChanged.connect(show_target)
        show_target(target_combo.currentIndex())
        template_row = QHBoxLayout()
        save_template = QPushButton("Save target mapping…")
        load_template = QPushButton("Load target mapping…")
        save_template.setAccessibleName("Save perspective target mapping")
        load_template.setAccessibleName("Load perspective target mapping")
        if self._tooltip_manager is not None:
            for button in (save_template, load_template):
                self._tooltip_manager.register(button, "atlas_landmark_template")

        def save_mapping():
            path, _ = QFileDialog.getSaveFileName(
                dialog, "Save Perspective Target Mapping", "",
                "Atlas mapping templates (*.atlas-mapping.json)",
            )
            if not path:
                return
            if not path.endswith(".atlas-mapping.json"):
                path += ".atlas-mapping.json"
            try:
                save_landmark_template(
                    path, [(pair[0].value(), pair[1].value()) for pair in controls],
                )
            except (OSError, ValueError, TypeError) as error:
                self._show_error("Cannot save target mapping", error)

        def load_mapping():
            path, _ = QFileDialog.getOpenFileName(
                dialog, "Load Perspective Target Mapping", "",
                "Atlas mapping templates (*.atlas-mapping.json)",
            )
            if not path:
                return
            try:
                points = load_landmark_template(path)
            except (OSError, ValueError, TypeError) as error:
                self._show_error("Cannot load target mapping", error)
                return
            for pair, point in zip(controls, points):
                pair[0].setValue(point[0])
                pair[1].setValue(point[1])

        save_template.clicked.connect(save_mapping)
        load_template.clicked.connect(load_mapping)
        template_row.addWidget(save_template)
        template_row.addWidget(load_template)
        layout.addLayout(template_row)

        layout_row = QHBoxLayout()
        save_layout = QPushButton("Save full workspace layout…")
        load_layout = QPushButton("Load workspace layout…")
        save_layout.setAccessibleName("Save full workspace material layout")
        load_layout.setAccessibleName("Load full workspace material layout")
        if self._tooltip_manager is not None:
            for button in (save_layout, load_layout):
                self._tooltip_manager.register(button, "atlas_workspace_layout")

        def capture_all_targets():
            capture_current(target_combo.currentData())
            for reference in references:
                points_by_target.setdefault(reference, defaults)

        def save_layout_template():
            if source_ref is None:
                self._set_status(
                    "Choose a workspace source before saving a full layout."
                )
                return
            capture_all_targets()
            path, _ = QFileDialog.getSaveFileName(
                dialog, "Save Full Workspace Material Layout", "",
                "Atlas workspace layouts (*.atlas-layout.json)",
            )
            if not path:
                return
            if not path.endswith(".atlas-layout.json"):
                path += ".atlas-layout.json"
            try:
                workspace = read_workspace(workspace_path)
                mapping = self._material_history_snapshot()
                mapping.pop("blend_width", None)
                document = {
                    "format": "formatomancer-atlas-workspace-layout",
                    "version": 1,
                    "workspace_id": workspace["id"],
                    "source": list(source_ref),
                    "targets": [{
                        "region": list(reference),
                        "mirror": (
                            reference[1] in mirrored_targets
                            if mirrored_targets is not None else False
                        ),
                        "landmarks": [
                            [point[0], point[1]]
                            for point in points_by_target[reference]
                        ],
                    } for reference in references],
                    "mapping": mapping,
                }
                write_workspace_layout_template(path, document, workspace)
            except (OSError, ValueError, TypeError) as error:
                self._show_error("Cannot save workspace layout", error)

        def load_layout_template():
            path, _ = QFileDialog.getOpenFileName(
                dialog, "Load Full Workspace Material Layout", "",
                "Atlas workspace layouts (*.atlas-layout.json)",
            )
            if not path:
                return
            try:
                workspace = read_workspace(workspace_path)
                try:
                    document = read_workspace_layout_template(path, workspace)
                except ValueError:
                    raw_document, normalized = (
                        read_workspace_layout_template_for_rebinding(path)
                    )
                    if raw_document["workspace_id"] == workspace["id"]:
                        raise
                    reference_map = self._prompt_layout_region_rebinding(
                        normalized, workspace, source_ref, references,
                    )
                    document = rebind_workspace_layout_template(
                        raw_document, workspace, reference_map,
                    )
                if (document["source"] != source_ref
                        or {item["region"] for item in document["targets"]}
                        != set(references)):
                    raise ValueError(
                        "Layout source and target regions must match this selection"
                    )
                self._restore_material_history_snapshot(document["mapping"])
                if mirrored_targets is not None:
                    mirrored_targets.clear()
                    mirrored_targets.update(
                        item["region"][1] for item in document["targets"]
                        if item["mirror"]
                    )
                for item in document["targets"]:
                    points_by_target[item["region"]] = tuple(
                        tuple(point) for point in item["landmarks"]
                    )
                show_target(target_combo.currentIndex())
            except (OSError, ValueError, TypeError) as error:
                self._show_error("Cannot load workspace layout", error)

        save_layout.clicked.connect(save_layout_template)
        load_layout.clicked.connect(load_layout_template)
        layout_row.addWidget(save_layout)
        layout_row.addWidget(load_layout)
        layout.addLayout(layout_row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        capture_current(target_combo.currentData())
        return points_by_target

    def _open_workspace_seam_dialog(self) -> None:
        if self._workspace_atlas_id is None or not self._atlas_workspace_path:
            self._set_status("Open a multi-atlas workspace first.")
            return
        try:
            workspace = read_workspace(self._atlas_workspace_path)
            links_path = Path(self._atlas_workspace_path).with_name(
                Path(self._atlas_workspace_path).name + ".links.json"
            )
            saved_seams = (
                read_workspace_seam_links(links_path, workspace)
                if links_path.is_file() else []
            )
            endpoints = []
            for atlas in workspace["atlases"]:
                for region_id, region in resolve_region_ids(
                        self._atlas_workspace_path, atlas["id"]):
                    if region.get("locked", False):
                        continue
                    endpoints.append((
                        atlas["id"], region_id,
                        f"{atlas['project']} · {region.get('name', 'Region')}",
                        region,
                    ))
            if len(endpoints) < 2:
                self._set_status(
                    "At least two unlocked workspace regions are needed for seam links."
                )
                return

            dialog = QDialog(self)
            dialog.setWindowTitle("Workspace Seam Links")
            dialog.resize(620, 560)
            layout = QVBoxLayout(dialog)
            intro = QLabel(
                "Queue region-edge pairs, then correct all links together from "
                "one pixel snapshot. Alignment and color tolerance are editable; "
                "locked pixels and source alpha remain protected."
            )
            intro.setWordWrap(True)
            layout.addWidget(intro)
            form = QFormLayout()
            first_region = QComboBox()
            second_region = QComboBox()
            first_region.setObjectName("workspaceSeamFirstRegion")
            second_region.setObjectName("workspaceSeamSecondRegion")
            for atlas_id, region_id, label, _region in endpoints:
                value = (atlas_id, region_id)
                first_region.addItem(label, value)
                second_region.addItem(label, value)
            second_region.setCurrentIndex(min(1, second_region.count() - 1))
            first_edge = QComboBox()
            second_edge = QComboBox()
            first_edge.setObjectName("workspaceSeamFirstEdge")
            second_edge.setObjectName("workspaceSeamSecondEdge")
            for edge in ("left", "right", "top", "bottom"):
                first_edge.addItem(edge.title(), edge)
                second_edge.addItem(edge.title(), edge)
            first_edge.setCurrentIndex(first_edge.findData("right"))
            second_edge.setCurrentIndex(second_edge.findData("left"))
            form.addRow("First region", first_region)
            form.addRow("First edge", first_edge)
            form.addRow("Second region", second_region)
            form.addRow("Second edge", second_edge)
            alignment = QComboBox()
            alignment.setObjectName("workspaceSeamAlignment")
            for label, value in (
                    ("Normalized", "normalized"), ("Start", "start"),
                    ("Center", "center")):
                alignment.addItem(label, value)
            form.addRow("Along-edge alignment", alignment)
            offset = QSpinBox()
            offset.setObjectName("workspaceSeamOffset")
            offset.setRange(-500_000, 500_000)
            form.addRow("Second edge offset", offset)
            width = QSpinBox()
            width.setRange(1, 1024)
            width.setValue(self._seam_width.value())
            form.addRow("Blend distance (px)", width)
            strength = QSpinBox()
            strength.setRange(0, 100)
            strength.setValue(self._seam_strength.value())
            form.addRow("Strength %", strength)
            color_limit = QCheckBox("Limit maximum RGB distance")
            color_tolerance = QDoubleSpinBox()
            color_tolerance.setRange(0, 441.7)
            color_tolerance.setDecimals(1)
            color_tolerance.setEnabled(False)
            color_limit.toggled.connect(color_tolerance.setEnabled)
            form.addRow(color_limit, color_tolerance)
            reverse = QCheckBox("Reverse edge direction")
            wrap = QCheckBox("Wrap offset along second edge")
            corners = QCheckBox("Unify connected seam corners")
            reverse.setObjectName("workspaceSeamReverse")
            wrap.setObjectName("workspaceSeamWrap")
            corners.setObjectName("workspaceSeamCorners")
            for label, control in (
                    ("Reverse", reverse), ("Wrap", wrap), ("Corners", corners)):
                form.addRow(label, control)
            layout.addLayout(form)
            queue = QListWidget()
            queue.setObjectName("workspaceSeamQueue")
            queue.setAccessibleName("Queued cross-atlas seam links")
            layout.addWidget(queue, 1)
            for record in saved_seams:
                first_label = next((
                    label for atlas_id, region_id, label, _region in endpoints
                    if (atlas_id, region_id) == record["first"]
                ), "Unavailable region")
                second_label = next((
                    label for atlas_id, region_id, label, _region in endpoints
                    if (atlas_id, region_id) == record["second"]
                ), "Unavailable region")
                item = QListWidgetItem(
                    f"{first_label} ({record['first_edge']}) ↔ "
                    f"{second_label} ({record['second_edge']})"
                )
                item.setData(Qt.ItemDataRole.UserRole, record)
                queue.addItem(item)
            if saved_seams:
                corners.setChecked(all(
                    record["unify_corners"] for record in saved_seams
                ))
            queue_row = QHBoxLayout()
            add = QPushButton("Queue edge pair")
            update = QPushButton("Update selected pair")
            update.setObjectName("workspaceSeamUpdate")
            update.setEnabled(False)
            remove = QPushButton("Remove selected pair")
            add.clicked.connect(lambda: self._queue_workspace_seam_pair(
                queue, first_region, first_edge, second_region, second_edge,
                alignment, reverse, offset, wrap,
            ))
            def load_selected_pair(row):
                update.setEnabled(row >= 0)
                if row < 0:
                    return
                record = queue.item(row).data(Qt.ItemDataRole.UserRole)
                for control, value in (
                        (first_region, record["first"]),
                        (first_edge, record["first_edge"]),
                        (second_region, record["second"]),
                        (second_edge, record["second_edge"]),
                        (alignment, record["alignment"])):
                    index = control.findData(value)
                    if index >= 0:
                        control.setCurrentIndex(index)
                reverse.setChecked(record["reverse"])
                offset.setValue(record["offset"])
                wrap.setChecked(record["wrap"])

            def update_selected_pair():
                row = queue.currentRow()
                if row < 0:
                    return
                item = queue.item(row)
                previous = item.data(Qt.ItemDataRole.UserRole)
                record = {
                    "id": previous.get("id", str(uuid.uuid4())),
                    "first": first_region.currentData(),
                    "first_edge": first_edge.currentData(),
                    "second": second_region.currentData(),
                    "second_edge": second_edge.currentData(),
                    "alignment": alignment.currentData(),
                    "reverse": reverse.isChecked(),
                    "offset": offset.value(),
                    "wrap": wrap.isChecked(),
                }
                item.setText(
                    f"{first_region.currentText()} ({record['first_edge']}) ↔ "
                    f"{second_region.currentText()} ({record['second_edge']})"
                )
                item.setData(Qt.ItemDataRole.UserRole, record)

            queue.currentRowChanged.connect(load_selected_pair)
            update.clicked.connect(update_selected_pair)
            remove.clicked.connect(
                lambda: queue.takeItem(queue.currentRow())
                if queue.currentRow() >= 0 else None
            )
            queue_row.addWidget(add)
            queue_row.addWidget(update)
            queue_row.addWidget(remove)
            layout.addLayout(queue_row)
            if self._tooltip_manager is not None:
                for widget in (
                        first_region, second_region, first_edge, second_edge,
                        alignment, reverse, offset, wrap, width, strength,
                            color_limit, color_tolerance, corners, queue, update):
                    self._tooltip_manager.register(widget, "atlas_workspace_seams")
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Apply
                | QDialogButtonBox.StandardButton.Cancel
            )
            apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
            apply_button.setText("Correct queued seams")
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            links = [
                copy.deepcopy(queue.item(index).data(Qt.ItemDataRole.UserRole))
                for index in range(queue.count())
            ]
            if not links:
                self._set_status("Queue at least one workspace seam link.")
                return
            for link in links:
                link.setdefault("id", str(uuid.uuid4()))
                link["first"] = list(link["first"])
                link["second"] = list(link["second"])
                link["unify_corners"] = corners.isChecked()
            existing_region_links = (
                [{
                    "id": link["id"], "source": list(link["source"]),
                    "target": list(link["target"]), "mirror": link["mirror"],
                } for link in read_workspace_links(links_path, workspace)]
                if links_path.is_file() else []
            )
            write_workspace_links(
                links_path, {
                    "format": "formatomancer-texture-atlas-workspace-links",
                    "version": 1, "workspace_id": workspace["id"],
                    "links": existing_region_links, "seams": links,
                }, workspace,
            )
            self._apply_workspace_seams(
                links,
                blend_width=width.value(),
                strength=strength.value() / 100,
                color_tolerance=(
                    color_tolerance.value() if color_limit.isChecked() else None
                ),
                unify_corners=corners.isChecked(),
            )
        except Exception as error:
            self._show_error("Cannot prepare workspace seam links", error)

    @staticmethod
    def _queue_workspace_seam_pair(
            queue, first_region, first_edge, second_region, second_edge,
            alignment, reverse, offset, wrap) -> None:
        first = first_region.currentData()
        second = second_region.currentData()
        if first is None or second is None:
            return
        link = {
            "first": first, "first_edge": first_edge.currentData(),
            "second": second, "second_edge": second_edge.currentData(),
            "alignment": alignment.currentData(),
            "reverse": reverse.isChecked(), "offset": offset.value(),
            "wrap": wrap.isChecked(),
        }
        queue.addItem(QListWidgetItem(
            f"{first_region.currentText()} ({link['first_edge']}) ↔ "
            f"{second_region.currentText()} ({link['second_edge']})"
        ))
        queue.item(queue.count() - 1).setData(Qt.ItemDataRole.UserRole, link)

    def _workspace_region_edge_mask(self, image_size, region):
        local = _region_shape_mask(
            (region["width"], region["height"]), region,
        )
        if local is None:
            local = Image.new(
                "L", (region["width"], region["height"]), 255,
            )
        full = Image.new("L", image_size, 0)
        try:
            full.paste(local, (region["x"], region["y"]))
        finally:
            local.close()
        return full

    def _apply_workspace_seams(
            self, links, *, blend_width=8, strength=1.0,
            color_tolerance=None, unify_corners=True) -> bool:
        if (self._workspace_atlas_id is None or not self._atlas_workspace_path
                or not links):
            raise ValueError("Open a workspace and queue at least one seam link")
        workspace_path = Path(self._atlas_workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        atlas_entries = {entry["id"]: entry for entry in workspace["atlases"]}
        projects = {}
        regions_by_atlas = {}
        images = {}
        protections = {}
        masks = []
        outputs = {}
        preview_tiles = []
        edge_links = []
        before_manifest = workspace_path.read_bytes()
        before_projects = {}
        try:
            for record in links:
                for endpoint in ("first", "second"):
                    atlas_id, region_id = record[endpoint]
                    if atlas_id not in atlas_entries:
                        raise ValueError("A selected atlas is no longer in the workspace")
                    if atlas_id in projects:
                        continue
                    entry = atlas_entries[atlas_id]
                    path = (workspace_path.parent.resolve() / entry["project"]).resolve()
                    if not path.is_relative_to(workspace_path.parent.resolve()):
                        raise ValueError("Workspace project resolves outside the workspace")
                    raw = self._workspace_project_bytes(path)
                    before_projects[path] = raw
                    project = _load_project_metadata(path)
                    if atlas_id == self._workspace_atlas_id:
                        regions_by_id = {
                            region_id: region
                            for region in self._regions
                            if (region_id := self._workspace_region_ids_by_token.get(
                                self._region_token(region)
                            )) is not None
                        }
                        image = self._working_image.copy()
                        project_regions = self._regions
                    else:
                        regions_by_id = dict(resolve_region_ids(
                            workspace_path, atlas_id
                        ))
                        image = self._workspace_project_image(project)
                        project_regions = project["regions"]
                    projects[atlas_id] = path
                    regions_by_atlas[atlas_id] = regions_by_id
                    images[atlas_id] = image
                    protections[atlas_id] = build_locked_region_mask(
                        images[atlas_id].size, project_regions,
                    )
                    for endpoint_name in ("first", "second"):
                        if record[endpoint_name][0] != atlas_id:
                            continue
                        region = regions_by_id.get(record[endpoint_name][1])
                        if region is None:
                            raise ValueError("A linked region ID is stale or unavailable")
                        if region.get("locked", False):
                            raise ValueError("Locked regions cannot be linked for editing")

            for record in links:
                refs = []
                for endpoint in ("first", "second"):
                    atlas_id, region_id = record[endpoint]
                    region = regions_by_atlas[atlas_id].get(region_id)
                    if region is None or region.get("locked", False):
                        raise ValueError("A linked region is locked or unavailable")
                    mask = self._workspace_region_edge_mask(
                        images[atlas_id].size, region,
                    )
                    masks.append(mask)
                    refs.append(EdgeRef(
                        atlas_id, region, record[endpoint + "_edge"], mask,
                    ))
                edge_links.append(EdgeLink(
                    refs[0], refs[1],
                    reverse=record["reverse"],
                    alignment=record["alignment"],
                    offset=record["offset"], wrap=record["wrap"],
                ))
            outputs = correct_linked_edges_batch(
                images, edge_links, blend_width=blend_width,
                strength=strength, protected=protections,
                color_tolerance=color_tolerance,
                unify_corners=unify_corners,
            )
            for atlas_id, output in outputs.items():
                preview = output.copy()
                preview.thumbnail((256, 256), Image.Resampling.LANCZOS)
                preview_tiles.append((
                    f"{Path(projects[atlas_id]).name} · {atlas_id[:8]}",
                    preview,
                ))
            if not self._confirm_workspace_material_preview(
                    preview_tiles, len(outputs),
                    title="Synchronized Workspace Seam Preview",
                    message=(
                        "Every linked atlas was corrected from the same original "
                        "pixel snapshot. Cancel leaves project pixels unchanged."
                    )):
                self._set_status("Workspace seam correction cancelled.")
                return False
            active_project = self._workspace_member_path()
            if active_project in before_projects:
                if not self._save_workspace_member():
                    return False
                before_manifest = workspace_path.read_bytes()
                before_projects[active_project] = self._workspace_project_bytes(
                    active_project
                )
            if workspace_path.read_bytes() != before_manifest:
                raise ValueError("Workspace manifest changed during seam correction")
            for atlas_id, path in projects.items():
                if self._workspace_project_bytes(path) != before_projects[path]:
                    raise ValueError(
                        f"{path.name} changed during workspace seam correction"
                    )
            return self._commit_workspace_project_outputs(
                workspace_path, before_manifest, before_projects,
                {projects[atlas_id]: output for atlas_id, output in outputs.items()},
            )
        except Exception as error:
            self._show_error("Workspace seam correction failed", error)
            return False
        finally:
            for image in images.values():
                image.close()
            for mask in protections.values():
                mask.close()
            for mask in masks:
                mask.close()
            for _caption, preview in preview_tiles:
                preview.close()
            for image in outputs.values():
                image.close()

    def _commit_workspace_project_outputs(
            self, workspace_path, before_manifest, before_projects, outputs,
            *, settings_overrides=None, status_message=None):
        staged = {}
        after_projects = {}
        replaced = []
        old_history = list(self._workspace_history)
        old_index = self._workspace_history_index
        settings_overrides = settings_overrides or {}
        try:
            workspace = read_workspace(workspace_path)
            root = Path(workspace_path).absolute().parent.resolve()
            participating = {
                atlas["id"] for atlas in workspace["atlases"]
                if (root / atlas["project"]).resolve() in outputs
            }
            self._ensure_workspace_members_have_no_drafts(
                workspace_path, participating,
            )
            for path, output in outputs.items():
                project = _load_project_metadata(path)
                settings = settings_overrides.get(path, project["settings"])
                with tempfile.NamedTemporaryFile(
                        prefix=".atlas_workspace_txn_", suffix=".atlas.json",
                        dir=path.parent, delete=False) as temporary:
                    staged_path = Path(temporary.name)
                staged[path] = staged_path
                save_project(
                    staged_path, project["source"], output.size,
                    project["regions"], settings, output,
                )
                after_projects[path] = self._workspace_project_bytes(staged_path)
            size = 2 * len(before_manifest) + sum(
                len(payload) for payload in before_projects.values()
            ) + sum(len(payload) for payload in after_projects.values())
            if size > MAX_TRANSACTION_BYTES:
                raise ValueError(
                    "Workspace operation exceeds the 12 MiB durable history limit"
                )
            transaction = {
                "workspace": workspace_path,
                "before_manifest": before_manifest,
                "after_manifest": before_manifest,
                "before_projects": before_projects,
                "after_projects": after_projects,
            }
            if self._workspace_project_bytes(workspace_path) != before_manifest:
                raise ValueError("Workspace manifest changed during commit")
            for path, original in before_projects.items():
                if self._workspace_project_bytes(path) != original:
                    raise ValueError(f"{path.name} changed during workspace commit")
            self._persist_workspace_history(pending=transaction)
            for path, staged_path in staged.items():
                if self._workspace_project_bytes(path) != before_projects[path]:
                    raise ValueError(f"{path.name} changed before workspace commit")
                os.replace(staged_path, path)
                replaced.append(path)
            del self._workspace_history[self._workspace_history_index:]
            self._workspace_history.append(transaction)
            if len(self._workspace_history) > MAX_TRANSACTIONS:
                self._workspace_history.pop(0)
            self._workspace_history_index = len(self._workspace_history)
            self._persist_workspace_history()
            active_entry = next(
                (entry for entry in read_workspace(workspace_path)["atlases"]
                 if entry["id"] == self._workspace_atlas_id),
                None,
            )
            active_path = (
                (workspace_path.parent.resolve() / active_entry["project"]).resolve()
                if active_entry is not None else None
            )
            if active_path in outputs:
                self._reload_active_workspace_member()
            self._set_status(status_message or
                "Corrected linked workspace seams as one undoable transaction."
            )
            return True
        except Exception:
            for path in replaced:
                with staged_output_path(path, preserve_existing_mode=True) as backup:
                    with open(backup, "wb") as stream:
                        stream.write(before_projects[path])
                        stream.flush()
                        os.fsync(stream.fileno())
            self._workspace_history = old_history
            self._workspace_history_index = old_index
            self._persist_workspace_history()
            raise
        finally:
            for path in staged.values():
                path.unlink(missing_ok=True)

    def _apply_workspace_material(
            self, targets, *, perspective_landmarks=None,
            mirrored_targets=(), show_preview=False) -> bool:
        if self._material is None:
            raise ValueError("Load a material before applying it across the workspace")
        if (self._workspace_atlas_id is not None
                and not self._save_workspace_member()):
            return False
        mapping = self._material_mapping.currentData()
        if mapping not in (
                "planar", "radial", "perspective", "mesh", "silhouette_mesh"):
            raise ValueError("Unsupported workspace material mapping")
        workspace_path = Path(self._atlas_workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        entries = {atlas["id"]: atlas for atlas in workspace["atlases"]}
        selected_by_atlas = {}
        for atlas_id, region_id in targets:
            if atlas_id not in entries:
                raise ValueError("A selected atlas is no longer in the workspace")
            if any(region_id == existing for existing in selected_by_atlas.get(atlas_id, [])):
                raise ValueError("A workspace region was selected more than once")
            selected_by_atlas.setdefault(atlas_id, []).append(region_id)
        if not selected_by_atlas:
            raise ValueError("Select at least one unlocked workspace region")
        self._ensure_workspace_members_have_no_drafts(
            workspace_path, selected_by_atlas,
        )

        with open(workspace_path, "rb") as stream:
            before_manifest = stream.read(MAX_WORKSPACE_BYTES + 1)
        if len(before_manifest) > MAX_WORKSPACE_BYTES:
            raise ValueError("Atlas workspace exceeds the 1 MiB limit")
        before_projects = {}
        staged_projects = {}
        preview_tiles = []
        total_bytes = len(before_manifest)
        try:
            for atlas_id, region_ids in selected_by_atlas.items():
                entry = entries[atlas_id]
                project_path = (
                    workspace_path.parent.resolve() / entry["project"]
                ).resolve()
                if not project_path.is_relative_to(workspace_path.parent.resolve()):
                    raise ValueError("Workspace project resolves outside the workspace")
                project_bytes = self._workspace_project_bytes(project_path)
                total_bytes += len(project_bytes)
                if total_bytes > MAX_TRANSACTION_BYTES:
                    raise ValueError(
                        "Workspace material transaction exceeds the 12 MiB durable "
                        "history limit"
                    )
                before_projects[project_path] = project_bytes
                project = _load_project_metadata(project_path)
                resolved = resolve_region_ids(workspace_path, atlas_id)
                ids_to_regions = dict(resolved)
                if any(region_id not in ids_to_regions for region_id in region_ids):
                    raise ValueError("A selected region ID is stale or unavailable")
                if any(
                        region.get("locked", False)
                        for region_id, region in resolved
                        if region_id in region_ids):
                    raise ValueError("Locked regions cannot receive workspace material")
                selected_regions = []
                for region_id, region in resolved:
                    selected_region = copy.deepcopy(region)
                    if region_id not in region_ids:
                        selected_region["locked"] = True
                    selected_regions.append(selected_region)
                region_landmarks = {}
                if mapping == "perspective" and perspective_landmarks is not None:
                    for index, (region_id, _region) in enumerate(resolved):
                        points = perspective_landmarks.get(
                            (atlas_id, region_id),
                        )
                        if points is not None:
                            region_landmarks[index] = points
                mirror_by_region = {
                    index: region_id in mirrored_targets
                    for index, (region_id, _region) in enumerate(resolved)
                    if region_id in region_ids
                }
                image = self._workspace_project_image(project)
                output = None
                try:
                    material_options = dict(
                        opacity=self._material_opacity.value() / 100,
                        scale=self._material_scale.value(),
                        rotation=self._material_rotation.value(),
                        offset=(self._material_offset_x.value(),
                                self._material_offset_y.value()),
                        repeat=self._material_repeat.isChecked(),
                        repeat_x=self._material_repeat_x.value(),
                        repeat_y=self._material_repeat_y.value(),
                        preserve_shading=self._material_shading.isChecked(),
                        neutralize_material_shading=(
                            self._material_neutralize_shading.isChecked()
                        ),
                        variation=(self._material_variation.value()
                                   if self._material_repeat.isChecked() else 0.0),
                        mapping=mapping,
                        direction=self._material_direction.value(),
                        radial_center=(
                            self._material_radial_center_x.value() / 100,
                            self._material_radial_center_y.value() / 100,
                        ),
                        radial_radius=self._material_radial_radius.value() / 100,
                        radial_aspect=self._material_radial_aspect.value() / 100,
                        radial_seam_width=self._material_radial_seam_width.value(),
                        bend=(
                            (self._material_bend_x.value() / 100,
                             self._material_bend_y.value() / 100)
                            if mapping == "planar" else (0.0, 0.0)
                        ),
                        mirror=(self._material_mirror_x.isChecked(),
                                self._material_mirror_y.isChecked()),
                        mirror_by_region=mirror_by_region,
                    )
                    if mapping == "perspective":
                        material_options["perspective_normalized"] = True
                        if region_landmarks:
                            material_options[
                                "perspective_points_by_region"
                            ] = region_landmarks
                        if self._material_custom_points.isChecked():
                            if not 0 <= self._selected < len(self._regions):
                                raise ValueError(
                                    "Select an active region to define perspective landmarks"
                                )
                            active_region = self._regions[self._selected]
                            active_width = max(1, active_region["width"] - 1)
                            active_height = max(1, active_region["height"] - 1)
                            material_options["perspective_points"] = tuple(
                                (point[0].value() / active_width,
                                 point[1].value() / active_height)
                                for point in self._material_points
                            )
                    elif mapping == "mesh":
                        material_options.update(
                            mesh_points=(
                                self._mesh_control_values()
                                if self._material_mesh_custom.isChecked() else None
                            ),
                            mesh_rows=self._material_mesh_rows.value(),
                            mesh_columns=self._material_mesh_columns.value(),
                            mesh_resolution=self._material_mesh_resolution.value(),
                        )
                    elif mapping == "silhouette_mesh":
                        material_options.update(
                            mesh_rows=self._material_mesh_rows.value(),
                            mesh_columns=self._material_mesh_columns.value(),
                            mesh_resolution=self._material_mesh_resolution.value(),
                            mesh_sample_points=(
                                self._material_sampling_values
                                if self._material_mesh_custom.isChecked() else None
                            ),
                        )
                    output = apply_material_regions(
                        image, selected_regions, self._material,
                        **material_options,
                    )
                    if show_preview and len(preview_tiles) < 24:
                        for region_id, region in resolved:
                            if region_id not in region_ids:
                                continue
                            if len(preview_tiles) >= 24:
                                break
                            box = (
                                region["x"], region["y"],
                                region["x"] + region["width"],
                                region["y"] + region["height"],
                            )
                            preview = output.crop(box)
                            preview.thumbnail((160, 160), Image.Resampling.LANCZOS)
                            preview_tiles.append((
                                f"{entry['project']} · {region.get('name', 'Region')}",
                                preview,
                            ))
                    with tempfile.NamedTemporaryFile(
                            prefix=".atlas_workspace_txn_", suffix=".atlas.json",
                            dir=project_path.parent, delete=False) as temporary:
                        staged_path = Path(temporary.name)
                    staged_projects[project_path] = staged_path
                    save_project(
                        staged_path, project["source"], output.size,
                        project["regions"], project["settings"], output,
                    )
                finally:
                    image.close()
                    if output is not None:
                        output.close()

            if show_preview and not self._confirm_workspace_material_preview(
                    preview_tiles, len(targets)):
                return False

            # Detect project changes that raced with the preview/calculation.
            for project_path, original in before_projects.items():
                if self._workspace_project_bytes(project_path) != original:
                    raise ValueError(
                        f"{project_path.name} changed during the workspace operation"
                    )
            with open(workspace_path, "rb") as stream:
                if stream.read(MAX_WORKSPACE_BYTES + 1) != before_manifest:
                    raise ValueError(
                        "Workspace manifest changed during the material operation"
                    )

            after_projects = {
                project_path: self._workspace_project_bytes(staged_path)
                for project_path, staged_path in staged_projects.items()
            }
            transaction_bytes = (
                2 * len(before_manifest)
                + sum(len(data) for data in before_projects.values())
                + sum(len(data) for data in after_projects.values())
            )
            if transaction_bytes > MAX_TRANSACTION_BYTES:
                raise ValueError(
                    "Workspace transaction exceeds the 12 MiB durable history limit"
                )
            transaction = {
                "workspace": workspace_path,
                "before_manifest": before_manifest,
                "after_manifest": before_manifest,
                "before_projects": before_projects,
                "after_projects": after_projects,
            }
            old_history = list(self._workspace_history)
            old_history_index = self._workspace_history_index
            self._persist_workspace_history(pending=transaction)
            replaced = []
            try:
                for path, original in before_projects.items():
                    if self._workspace_project_bytes(path) != original:
                        raise ValueError(
                            f"{path.name} changed before workspace material commit"
                        )
                with open(workspace_path, "rb") as stream:
                    if stream.read(MAX_WORKSPACE_BYTES + 1) != before_manifest:
                        raise ValueError(
                            "Workspace manifest changed before material commit"
                        )
                for project_path, staged_path in staged_projects.items():
                    os.replace(staged_path, project_path)
                    replaced.append(project_path)
            except Exception:
                for project_path in replaced:
                    with staged_output_path(
                            project_path, preserve_existing_mode=True) as staged:
                        with open(staged, "wb") as stream:
                            stream.write(before_projects[project_path])
                            stream.flush()
                            os.fsync(stream.fileno())
                self._persist_workspace_history()
                raise

            del self._workspace_history[self._workspace_history_index:]
            transaction["after_projects"] = after_projects
            self._workspace_history.append(transaction)
            if len(self._workspace_history) > MAX_TRANSACTIONS:
                self._workspace_history.pop(0)
            self._workspace_history_index = len(self._workspace_history)
            try:
                self._persist_workspace_history()
            except Exception:
                for project_path, payload in before_projects.items():
                    with staged_output_path(
                            project_path, preserve_existing_mode=True) as staged:
                        with open(staged, "wb") as stream:
                            stream.write(payload)
                            stream.flush()
                            os.fsync(stream.fileno())
                self._workspace_history = old_history
                self._workspace_history_index = old_history_index
                self._persist_workspace_history()
                raise
            self._set_status(
                f"Applied material to {sum(map(len, selected_by_atlas.values()))} "
                "workspace region(s) as one undoable transaction."
            )
            if self._workspace_atlas_id in selected_by_atlas:
                self._reload_active_workspace_member()
            return True
        except Exception as error:
            self._show_error("Workspace material transaction failed", error)
            return False
        finally:
            for staged_path in staged_projects.values():
                staged_path.unlink(missing_ok=True)
            for _label, image in preview_tiles:
                image.close()

    def _confirm_workspace_material_preview(
            self, previews, total_targets, *,
            title="Synchronized Workspace Material Preview", message=None) -> bool:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(760, 540)
        layout = QVBoxLayout(dialog)
        note = QLabel(
            f"Previewing {len(previews)} of {total_targets} selected targets. "
            "All targets below are calculated together; Apply commits them "
            "as one undoable workspace transaction."
            + (f" {message}" if message else "")
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        grid = QGridLayout(content)
        for index, (caption, image) in enumerate(previews):
            tile = QWidget()
            tile_layout = QVBoxLayout(tile)
            image_label = QLabel()
            image_label.setPixmap(_pil_to_pixmap(image))
            image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label = QLabel(caption)
            label.setWordWrap(True)
            tile_layout.addWidget(image_label)
            tile_layout.addWidget(label)
            grid.addWidget(tile, index // 4, index % 4)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec() == QDialog.DialogCode.Accepted

    @staticmethod
    def _workspace_project_image(project) -> Image.Image:
        path = getattr(project, "embedded_path", None)
        if path is not None:
            if _project_content_digest(path) != project.fingerprint:
                raise ValueError("Workspace project changed while loading")
            owner = load_project(path)
            try:
                if (dict(owner) != project or getattr(owner, "tile_document", None) is None
                        or _project_content_digest(path) != project.fingerprint):
                    raise ValueError("Workspace project changed while loading")
                image = decode_project_image(owner)
            finally:
                _close_project(owner)
        else:
            image = decode_project_image(dict(project))
        if image is not None:
            if image.size != tuple(project["size"]):
                image.close()
                raise ValueError("Workspace atlas project image dimensions are invalid")
            return image
        source_path = project["source"]
        if not source_path or not Path(source_path).is_file():
            raise ValueError("Workspace project has no available image data")
        with Image.open(source_path) as source:
            source.load()
            if source.size != tuple(project["size"]):
                raise ValueError(
                    "Workspace project needs its matching source image to apply material"
                )
            return source.convert("RGBA")

    def _reload_active_workspace_member(self) -> None:
        workspace_path = Path(self._atlas_workspace_path).absolute()
        atlas_id = self._workspace_atlas_id
        project_path = self._workspace_member_path()
        if not self._load_project(str(project_path)):
            raise ValueError("Could not refresh the active workspace atlas preview")
        resolved = resolve_region_ids(workspace_path, atlas_id)
        self._atlas_workspace_path = str(workspace_path)
        self._workspace_atlas_id = atlas_id
        self._workspace_region_ids_by_token = {
            self._region_token(region): region_id
            for (region_id, _saved_region), region
            in zip(resolved, self._regions)
        }
        self._workspace_project_fingerprint = self._workspace_project_digest(project_path)
        self._workspace_member_dirty = False
        self._workspace_clean_state = self._workspace_state_digest()
        self._btn_workspace_material.setEnabled(True)

    @staticmethod
    def _workspace_project_bytes(path: Path) -> bytes:
        with open(path, "rb") as stream:
            payload = stream.read(MAX_PROJECT_BYTES + 1)
        if len(payload) > MAX_PROJECT_BYTES:
            raise ValueError("Workspace atlas project exceeds the 96 MiB limit")
        return payload

    @classmethod
    def _workspace_project_digest(cls, path: Path) -> str:
        return hashlib.sha256(cls._workspace_project_bytes(path)).hexdigest()

    def _workspace_state_digest(self) -> bytes:
        digest = hashlib.sha256()
        digest.update(self._working_image.tobytes())
        region_ids = [
            self._workspace_region_ids_by_token.get(self._region_token(region))
            for region in self._regions
        ]
        digest.update(json.dumps(
            [self._working_image.size, self._regions, region_ids, self._project_settings()],
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8"))
        return digest.digest()

    def _workspace_member_path(self) -> Path:
        if not self._atlas_workspace_path or self._workspace_atlas_id is None:
            raise ValueError("No workspace atlas member is active")
        workspace_path = Path(self._atlas_workspace_path).absolute()
        document = read_workspace(workspace_path)
        atlas = next(
            (entry for entry in document["atlases"]
             if entry["id"] == self._workspace_atlas_id),
            None,
        )
        if atlas is None:
            raise ValueError("Active atlas is no longer in the workspace")
        root = workspace_path.parent.resolve()
        project = (root / atlas["project"]).resolve()
        if not project.is_relative_to(root):
            raise ValueError("Workspace project resolves outside the workspace")
        return project

    def _save_workspace_member(self) -> bool:
        if (self._working_image is None or self._workspace_atlas_id is None
                or not self._atlas_workspace_path):
            return False
        try:
            project = self._workspace_member_path()
            if not project.is_file():
                raise ValueError("Workspace member project is missing")
            current_fingerprint = self._workspace_project_digest(project)
            if (self._workspace_project_fingerprint is not None
                    and current_fingerprint != self._workspace_project_fingerprint):
                raise ValueError(
                    "Workspace member changed on disk after it was opened; "
                    "reopen it before saving to avoid overwriting external edits"
                )

            with open(project, "rb") as stream:
                original_project = stream.read(MAX_PROJECT_BYTES + 1)
            if len(original_project) > MAX_PROJECT_BYTES:
                raise ValueError("Workspace atlas project exceeds the 96 MiB limit")
            save_project(
                project, self._source_path, self._working_image.size, self._regions,
                self._project_settings(), self._project_image_for_save(),
            )
            self._workspace_project_fingerprint = self._workspace_project_digest(project)
            region_mapping = {
                region_id: index
                for index, region in enumerate(self._regions)
                if (region_id := self._workspace_region_ids_by_token.get(
                    self._region_token(region)
                )) is not None
            }
            try:
                workspace = reconcile_atlas(
                    self._atlas_workspace_path, self._workspace_atlas_id,
                    project, project.relative_to(
                        Path(self._atlas_workspace_path).absolute().parent.resolve()
                    ).as_posix(),
                    region_mapping,
                )
            except Exception:
                with staged_output_path(project, preserve_existing_mode=True) as staged:
                    with open(staged, "wb") as stream:
                        stream.write(original_project)
                        stream.flush()
                        os.fsync(stream.fileno())
                self._workspace_project_fingerprint = self._workspace_project_digest(project)
                raise

            atlas = next(
                entry for entry in workspace["atlases"]
                if entry["id"] == self._workspace_atlas_id
            )
            self._workspace_region_ids_by_token = {
                self._region_token(region): region_id
                for region, region_id in zip(self._regions, atlas["region_ids"])
            }
            self._workspace_project_fingerprint = self._workspace_project_digest(project)
            self._workspace_member_dirty = False
            self._workspace_clean_state = self._workspace_state_digest()
            self._remove_workspace_recovery()
            self._recovery_save_failed = False
            return True
        except Exception as error:
            self._show_error("Cannot save workspace atlas", error)
            return False

    def _workspace_recovery_settings(self) -> dict | None:
        if self._workspace_atlas_id is None or not self._atlas_workspace_path:
            return None
        workspace_path = Path(self._atlas_workspace_path).absolute()
        workspace = read_workspace(workspace_path)
        if not any(
                atlas["id"] == self._workspace_atlas_id
                for atlas in workspace["atlases"]):
            raise ValueError("Active atlas is no longer in the workspace")
        region_ids = [
            self._workspace_region_ids_by_token.get(self._region_token(region))
            for region in self._regions
        ]
        return {
            "workspace": str(workspace_path.resolve()),
            "workspace_id": workspace["id"],
            "atlas_id": self._workspace_atlas_id,
            "base_fingerprint": self._workspace_project_fingerprint,
            "region_ids": region_ids,
        }

    def _remove_workspace_recovery(self) -> None:
        if self._workspace_atlas_id is not None and self._atlas_workspace_path:
            checkpoint = self._workspace_member_recovery_file(
                self._atlas_workspace_path, self._workspace_atlas_id,
            )
            checkpoint.unlink(missing_ok=True)
        if self._recovery_path.is_file():
            try:
                recovery = _load_project_metadata(self._recovery_path)
                metadata = recovery["settings"].get("workspace_recovery")
                if (type(metadata) is dict
                        and metadata.get("workspace")
                        == str(Path(self._atlas_workspace_path).resolve())
                        and metadata.get("atlas_id") == self._workspace_atlas_id):
                    self._recovery_path.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError):
                pass
        self._update_recovery_button()

    def _save_project_dialog_impl(self, *, template: bool) -> None:
        if not self._require_image():
            return
        if not template and self._workspace_atlas_id is not None:
            if self._save_workspace_member():
                self._set_status("Workspace atlas and stable region IDs saved.")
            return
        title = "Save Atlas Template" if template else "Save Atlas Project"
        path, _ = QFileDialog.getSaveFileName(self, title, "", "Atlas project (*.atlas.json)")
        if not path:
            return
        if not path.endswith(".atlas.json"):
            path += ".atlas.json"
        try:
            if template:
                save_project(
                    path, self._source_path, self._working_image.size,
                    self._regions, self._project_settings(), None,
                )
                self._set_status(f"Template saved to {path}")
            else:
                self._queue_project_save(path)
        except Exception as error:
            self._show_error("Cannot save atlas project", error)

    def _queue_project_save(self, path, *, autosave=False):
        if self._close_after_project_save:
            return
        path = str(Path(path).absolute())
        image = None
        try:
            image = self._project_image_for_save().copy()
            snapshot = dict(
                image=image, source=self._source_path, size=self._working_image.size,
                regions=copy.deepcopy(self._regions),
                settings=copy.deepcopy(self._project_settings()),
            )
            self._project_save_generation += 1
            token = self._project_save_generation
            worker = _AtlasProjectSaveWorker(snapshot, path, token, autosave=autosave)
        except Exception:
            if image is not None:
                image.close()
            raise
        self._project_save_tokens[path] = token
        previous = self._project_save_pending.pop(path, None)
        if previous is not None:
            previous.dispose_snapshot()
            previous.deleteLater()
        active = self._project_save_worker
        if active is not None and active.path == path:
            active.cancel()
        self._project_save_pending[path] = worker
        self._start_project_save()

    def _start_project_save(self):
        if self._project_save_worker is not None or not self._project_save_pending:
            return
        _path, worker = self._project_save_pending.popitem(last=False)
        self._project_save_worker = worker
        _PROJECT_SAVE_WORKERS.add(worker)
        self.destroyed.connect(worker.cancel)
        worker.progress_ready.connect(
            lambda done, total, w=worker: self._project_save_progress_changed(w, done, total)
        )
        worker.result_ready.connect(
            lambda error, cancelled, w=worker: self._project_save_result(w, error, cancelled)
        )
        worker.finished.connect(lambda w=worker: _PROJECT_SAVE_WORKERS.discard(w))
        worker.finished.connect(lambda w=worker: self._project_save_finished(w))
        self._project_save_progress.setRange(0, 0)
        self._project_save_progress.show()
        self._btn_cancel_project_save.setEnabled(True)
        self._btn_cancel_project_save.show()
        if not worker.autosave:
            self._set_status("Saving Atlas project…")
        worker.start()

    def _project_save_is_current(self, worker):
        return (not sip.isdeleted(self)
                and self._project_save_tokens.get(worker.path) == worker.token)

    def _project_save_progress_changed(self, worker, completed, total):
        if self._project_save_is_current(worker):
            self._project_save_progress.setRange(0, max(1, total))
            self._project_save_progress.setValue(completed)

    def _project_save_result(self, worker, error, cancelled):
        if not self._project_save_is_current(worker):
            return
        closing_failed = bool(error and self._close_after_project_save)
        if closing_failed:
            self._close_after_project_save = False
        if worker.autosave:
            if error:
                self._recovery_save_failed = True
                logger.warning("Texture atlas recovery save failed: %s", error)
                if closing_failed:
                    self._show_error("Cannot save atlas recovery", RuntimeError(error))
            elif not cancelled:
                self._recovery_save_failed = False
                self._update_recovery_button()
        elif error:
            self._show_error("Cannot save atlas project", RuntimeError(error))
        elif cancelled:
            self._set_status("Atlas project save cancelled.")
        else:
            self._set_status(f"Project saved to {worker.path}")

    def _project_save_finished(self, worker):
        worker.deleteLater()
        if sip.isdeleted(self):
            return
        self.destroyed.disconnect(worker.cancel)
        if self._project_save_tokens.get(worker.path) == worker.token:
            self._project_save_tokens.pop(worker.path, None)
        if self._project_save_worker is worker:
            self._project_save_worker = None
        self._project_save_progress.hide()
        self._btn_cancel_project_save.hide()
        if self._close_after_project_save:
            if self._project_save_pending:
                self._start_project_save()
            else:
                self.close()
        else:
            self._start_project_save()

    def _cancel_project_save_request(self):
        self._close_after_project_save = False
        self._cancel_project_saves()
        self._btn_cancel_project_save.setEnabled(False)
        self._set_status("Atlas project save cancelled.")

    def _cancel_project_saves(self):
        self._project_save_tokens.clear()
        _dispose_project_save_pending(self._project_save_pending)
        if self._project_save_worker is not None:
            self._project_save_worker.cancel()

    def _manual_project_save_pending(self) -> bool:
        active = self._project_save_worker
        if active is not None and not active.autosave:
            return True
        return any(not worker.autosave
                   for worker in self._project_save_pending.values())

    def _invalidate_project_autosave(self):
        path = str(self._recovery_path.absolute())
        self._project_save_tokens.pop(path, None)
        pending = self._project_save_pending.pop(path, None)
        if pending is not None:
            pending.dispose_snapshot()
            pending.deleteLater()
        active = self._project_save_worker
        if active is not None and active.autosave:
            active.cancel()

    def _open_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open Atlas Project or Template", "", "Atlas project (*.atlas.json);;All Files (*)")
        if not path:
            return
        self._load_project(path)

    def _load_project(self, path: str) -> None:
        image = None
        document = None
        try:
            document = load_project(path)
            tiled_pixels = isinstance(
                getattr(document, "tile_document", None), TileDocument,
            )
            if (document["size"][0] * document["size"][1]
                    > (MAX_DOCUMENT_PIXELS if tiled_pixels else MAX_ATLAS_PIXELS)):
                raise ValueError(
                    f"Atlas exceeds the {MAX_ATLAS_PIXELS:,}-pixel working limit"
                    if not tiled_pixels else
                    f"Atlas exceeds the {MAX_DOCUMENT_PIXELS:,}-pixel document limit"
                )
            pending = [document["settings"]]
            while pending:
                value = pending.pop()
                if type(value) is dict:
                    pending.extend(value.values())
                elif type(value) is list:
                    pending.extend(value)
                elif type(value) in (int, float):
                    if not -2147483648 <= value <= 2147483647:
                        raise ValueError("Invalid numeric atlas project setting")
            details = copy.deepcopy(validate_layers(document["settings"].get("details", [])))
            shading = copy.deepcopy(validate_shading_layers(
                document["settings"].get("shading_layers", []), document["size"],
                tiled=tiled_pixels,
            ))
            image = decode_project_document(document) if tiled_pixels else decode_project_image(document)
            if image is None:
                if self._working_image is not None and self._working_image.size == tuple(document["size"]):
                    image = self._working_image.copy()
                elif document["source"] and Path(document["source"]).is_file():
                    with Image.open(document["source"]) as source:
                        source.load()
                        source_dimensions = document["settings"].get("source_dimensions")
                        if source.size == tuple(document["size"]):
                            image = source.convert("RGBA")
                        elif (type(source_dimensions) is list and len(source_dimensions) == 2
                              and all(type(value) is int and value > 0
                                      for value in source_dimensions)
                              and source.size == tuple(source_dimensions)):
                            source_rgba = source.convert("RGBA")
                            try:
                                image, _ = resize_atlas(
                                    source_rgba, [], tuple(document["size"]),
                                )
                            finally:
                                source_rgba.close()
                        else:
                            raise ValueError(
                                "Project atlas dimensions do not match its saved region coordinates"
                            )
                else:
                    raise ValueError("This region template needs an open atlas of matching dimensions")
            if image.size != tuple(document["size"]):
                raise ValueError("Project atlas dimensions do not match its saved region coordinates")
            self._load_atlas(document["source"], image)
            image = None
            self._regions = copy.deepcopy(document["regions"])
            self._detail_layers = details
            self._shading_layers = shading
            self._refresh_details(0 if details else -1)
            self._refresh_shading(0 if shading else -1)
            self._selected = 0 if self._regions else -1
            self._restore_project_settings(document["settings"])
            self._after_region_change("Opened saved atlas project/template.", clear_links=False)
            self._reset_history()
            self._autosave_timer.stop()
            return True
        except Exception as error:
            self._show_error("Cannot open atlas project", error)
            return False
        finally:
            if document is not None:
                _close_project(document)
            if image is not None:
                image.close()

    def _project_settings(self) -> dict:
        tolerance = self._detect_tolerance.value()
        source_dimensions = self._source_dimensions
        if source_dimensions is None and self._working_image is not None:
            source_dimensions = self._working_image.size
        return {
            "source_dimensions": list(source_dimensions) if source_dimensions else None,
            "details": copy.deepcopy(self._detail_layers),
            "shading_layers": copy.deepcopy(self._shading_layers),
            "body_layout": copy.deepcopy(self._body_layout),
            "detection_min": self._detect_min.value(),
            "alpha_threshold": self._detect_alpha.value(),
            "seam_tolerance": int(tolerance) if tolerance.is_integer() else tolerance,
            "opaque_gutters": self._detect_opaque_gutters.isChecked(),
            "opaque_color_tolerance": self._detect_color_tolerance.value(),
            "opaque_background_seeded": self._detect_border_seeded.isChecked(),
            "opaque_background_tolerance": self._detect_background_tolerance.value(),
            "opaque_gradient_tolerance": self._detect_gradient_tolerance.value(),
            "detection_review_candidates": self._detect_review_candidates.isChecked(),
            "wrap_horizontal": self._wrap_horizontal.isChecked(),
            "wrap_vertical": self._wrap_vertical.isChecked(),
            "blend_width": self._seam_width.value(),
            "blend_strength": self._seam_strength.value(),
            "seam_links": [list(link) for link in self._validated_seam_links(self._seam_links)],
            "brush_target": self._brush_target.currentData(),
            "brush_mode": self._brush_mode.currentData(),
            "brush_size": self._brush_size.value(),
            "brush_hardness": self._brush_hardness.value(),
            "brush_opacity": self._brush_opacity.value(),
            "brush_feather": self._brush_feather.value(),
            "brush_adaptation": {
                key: control.value()
                for key, control in self._brush_adaptation.items()
            },
            "complexion_color": list(self._complexion_color),
            "complexion_scope": self._complexion_scope.currentData(),
            "complexion_strength": self._complexion_strength.value(),
            "complexion_preserve_shading": (
                self._complexion_preserve_shading.isChecked()
            ),
            "detail_mirror_custom_axis": self._detail_mirror_custom_axis.isChecked(),
            "detail_mirror_axis": self._detail_mirror_axis.value(),
            "upscale": self._upscale.value(),
            "material_opacity": self._material_opacity.value(),
            "material_scale": self._material_scale.value(),
            "material_rotation": self._material_rotation.value(),
            "material_offset_x": self._material_offset_x.value(),
            "material_offset_y": self._material_offset_y.value(),
            "material_repeat": self._material_repeat.isChecked(),
            "material_repeat_x": self._material_repeat_x.value(),
            "material_repeat_y": self._material_repeat_y.value(),
            "material_shading": self._material_shading.isChecked(),
            "material_neutralize_shading": (
                self._material_neutralize_shading.isChecked()
            ),
            "material_mapping": self._material_mapping.currentData(),
            "material_scope": self._material_scope.currentData(),
            "material_direction": self._material_direction.value(),
            "material_radial_center_x": self._material_radial_center_x.value(),
            "material_radial_center_y": self._material_radial_center_y.value(),
            "material_radial_radius": self._material_radial_radius.value(),
            "material_radial_aspect": self._material_radial_aspect.value(),
            "material_radial_seam_width": self._material_radial_seam_width.value(),
            "material_bend_x": self._material_bend_x.value(),
            "material_bend_y": self._material_bend_y.value(),
            "material_variation": self._material_variation.value(),
            "material_mirror_x": self._material_mirror_x.isChecked(),
            "material_mirror_y": self._material_mirror_y.isChecked(),
            "material_custom_points": self._material_custom_points.isChecked(),
            "material_points": [[spin.value() for spin in point] for point in self._material_points],
            "material_mesh_custom": self._material_mesh_custom.isChecked(),
            "material_mesh_points": self._mesh_control_values(),
            "material_mesh_rows": self._material_mesh_rows.value(),
            "material_mesh_columns": self._material_mesh_columns.value(),
            "material_mesh_resolution": self._material_mesh_resolution.value(),
            "material_sampling_mesh_points": [
                list(point) for point in self._material_sampling_values
            ],
            "material_sampling_mesh_pins": list(self._material_sampling_pins),
            "material_contour_sampling": self._saved_contour_sampling(),
            "material_interior_sampling": self._saved_interior_sampling(),
            "material_interior_handles": self._preset_interior_handles(),
            "tile_columns": self._tile_columns.value(),
            "tile_rows": self._tile_rows.value(),
            "tile_mirror_x": self._tile_mirror_x.isChecked(),
            "tile_mirror_y": self._tile_mirror_y.isChecked(),
            "tile_radial": self._tile_radial.isChecked(),
            "tile_radial_segments": self._tile_radial_segments.value(),
        }

    def _restore_project_settings(self, settings: dict) -> None:
        source_dimensions = settings.get("source_dimensions")
        if (type(source_dimensions) is list and len(source_dimensions) == 2
                and all(type(value) is int and value > 0 for value in source_dimensions)
                and source_dimensions[0] * source_dimensions[1] <= MAX_ATLAS_PIXELS):
            self._source_dimensions = tuple(source_dimensions)
        saved_body_layout = settings.get("body_layout")
        if type(saved_body_layout) is dict:
            try:
                self._body_layout = validate_body_layout(saved_body_layout)
                self._refresh_body_layout(
                    0 if self._body_layout["landmarks"] else -1
                )
            except ValueError:
                self._body_layout = default_body_layout("realistic")
                self._refresh_body_layout(0)
        self._contour_sampling_records = []
        self._interior_sampling_records = []
        saved_records = settings.get("material_contour_sampling", [])
        if type(saved_records) is list and len(saved_records) <= 64:
            for record in saved_records:
                if type(record) is not dict or set(record) != {"index", "region", "handles"}:
                    continue
                identity, handles = record["region"], record["handles"]
                index = record["index"]
                if (type(index) is not int or not 0 <= index < len(self._regions)
                        or type(identity) is not dict or type(handles) is not list
                        or len(handles) > 256
                        or self._contour_region_identity(self._regions[index]) != identity):
                    continue
                try:
                    allowed = set(silhouette_contour_vertices(self._regions[index]))
                except (KeyError, TypeError, ValueError):
                    continue
                seen = set()
                valid = True
                for item in handles:
                    if (type(item) is not dict or set(item) != {"point", "uv", "pinned"}
                            or type(item["point"]) is not list or len(item["point"]) != 2
                            or any(type(v) is not int for v in item["point"])
                            or type(item["pinned"]) is not bool
                            or (item["uv"] is not None and (
                                type(item["uv"]) is not list or len(item["uv"]) != 2
                                or any(type(v) not in (int, float) or not 0 <= v <= 1
                                       or not math.isfinite(v) for v in item["uv"])))):
                        valid = False
                        break
                    point = tuple(item["point"])
                    if point in seen or point not in allowed:
                        valid = False
                        break
                    seen.add(point)
                token = self._region_token(self._regions[index])
                if valid and not any(existing["_token"] == token
                                     for existing in self._contour_sampling_records):
                    self._contour_sampling_records.append({
                        "region": copy.deepcopy(identity), "handles": copy.deepcopy(handles),
                        "_token": token,
                    })
        saved_interior = settings.get("material_interior_sampling", [])
        if type(saved_interior) is list and len(saved_interior) <= 64:
            for record in saved_interior:
                if type(record) is not dict or set(record) != {"index", "region", "handles"}:
                    continue
                index, identity, handles = (
                    record["index"], record["region"], record["handles"]
                )
                if (type(index) is not int or not 0 <= index < len(self._regions)
                        or type(identity) is not dict
                        or identity != self._contour_region_identity(self._regions[index])
                        or type(handles) is not list or len(handles) > 256):
                    continue
                valid = True
                seen = set()
                for item in handles:
                    if (type(item) is not dict
                            or set(item) != {"point", "uv", "pinned", "influence"}
                            or type(item["point"]) is not list or len(item["point"]) != 2
                            or any(type(value) not in (int, float) or isinstance(value, bool)
                                   or not _is_finite_number(value) for value in item["point"])
                            or type(item["uv"]) is not list or len(item["uv"]) != 2
                            or any(type(value) not in (int, float) or isinstance(value, bool)
                                   or not _is_finite_number(value) or not 0 <= value <= 1
                                   for value in item["uv"])
                            or type(item["pinned"]) is not bool
                            or type(item["influence"]) not in (int, float)
                            or isinstance(item["influence"], bool)
                            or not _is_finite_number(item["influence"])
                            or not 0 <= item["influence"] <= 100):
                        valid = False
                        break
                    point = tuple(item["point"])
                    if point in seen:
                        valid = False
                        break
                    seen.add(point)
                token = self._region_token(self._regions[index])
                if valid and not any(item["_token"] == token
                                     for item in self._interior_sampling_records):
                    self._interior_sampling_records.append({
                        "region": copy.deepcopy(identity),
                        "handles": copy.deepcopy(handles), "_token": token,
                    })
        self._seam_links = self._validated_seam_links(settings.get("seam_links"))
        self._refresh_queued_seam_link_list()
        for key, control, default in (
            ("detection_min", self._detect_min, 4),
            ("alpha_threshold", self._detect_alpha, 8),
            ("seam_tolerance", self._detect_tolerance, 98),
        ):
            value = settings.get(key)
            valid_type = type(value) is int or (
                key == "seam_tolerance" and type(value) is float
            )
            control.setValue(
                value if valid_type and control.minimum() <= value <= control.maximum()
                else default
            )
        opaque_gutters = settings.get("opaque_gutters")
        self._detect_opaque_gutters.setChecked(
            opaque_gutters if type(opaque_gutters) is bool else True
        )
        color_tolerance = settings.get("opaque_color_tolerance")
        self._detect_color_tolerance.setValue(
            color_tolerance
            if type(color_tolerance) is int and 0 <= color_tolerance <= 255
            else 0
        )
        self._detect_border_seeded.setChecked(
            settings.get("opaque_background_seeded") is True
        )
        background_tolerance = settings.get("opaque_background_tolerance")
        self._detect_background_tolerance.setValue(
            background_tolerance
            if type(background_tolerance) is int and 0 <= background_tolerance <= 255
            else 48
        )
        gradient_tolerance = settings.get("opaque_gradient_tolerance")
        self._detect_gradient_tolerance.setValue(
            gradient_tolerance
            if type(gradient_tolerance) is int and 0 <= gradient_tolerance <= 255
            else 16
        )
        self._detect_review_candidates.setChecked(
            settings.get("detection_review_candidates") is not False
        )
        for key, control in (
            ("blend_width", self._seam_width),
            ("blend_strength", self._seam_strength), ("upscale", self._upscale),
        ):
            if type(settings.get(key)) is int:
                control.setValue(settings[key])
        for key, control in (
            ("material_opacity", self._material_opacity),
            ("material_offset_x", self._material_offset_x),
            ("material_offset_y", self._material_offset_y),
        ):
            if type(settings.get(key)) is int:
                control.setValue(settings[key])
        for key, control in (
            ("material_scale", self._material_scale),
            ("material_rotation", self._material_rotation),
            ("material_direction", self._material_direction),
        ):
            value = settings.get(key)
            if type(value) in (int, float) and math.isfinite(value):
                control.setValue(value)
        variation = settings.get("material_variation")
        for key, control in (("material_bend_x", self._material_bend_x),
                             ("material_bend_y", self._material_bend_y)):
            value = settings.get(key)
            control.setValue(
                value if type(value) in (int, float) and math.isfinite(value) else 0
            )
        self._material_variation.setValue(
            variation if type(variation) in (int, float) and math.isfinite(variation) else 0
        )
        if type(settings.get("material_repeat")) is bool:
            self._material_repeat.setChecked(settings["material_repeat"])
        for key, control in (
            ("material_repeat_x", self._material_repeat_x),
            ("material_repeat_y", self._material_repeat_y),
        ):
            value = settings.get(key)
            if type(value) is int and control.minimum() <= value <= control.maximum():
                control.setValue(value)
        for key, control, default in (
            ("material_radial_center_x", self._material_radial_center_x, 50),
            ("material_radial_center_y", self._material_radial_center_y, 50),
            ("material_radial_radius", self._material_radial_radius, 100),
            ("material_radial_aspect", self._material_radial_aspect, 100),
        ):
            value = settings.get(key)
            control.setValue(
                value if type(value) in (int, float) and math.isfinite(value)
                and control.minimum() <= value <= control.maximum() else default
            )
        radial_seam_width = settings.get("material_radial_seam_width")
        self._material_radial_seam_width.setValue(
            radial_seam_width if type(radial_seam_width) is int
            and self._material_radial_seam_width.minimum() <= radial_seam_width
            <= self._material_radial_seam_width.maximum() else 4
        )
        if type(settings.get("material_shading")) is bool:
            self._material_shading.setChecked(settings["material_shading"])
        if type(settings.get("material_neutralize_shading")) is bool:
            self._material_neutralize_shading.setChecked(
                settings["material_neutralize_shading"]
            )
        mapping = settings.get("material_mapping")
        index = self._material_mapping.findData(mapping)
        self._material_mapping.setCurrentIndex(index if index >= 0 else 0)
        scope = settings.get("material_scope")
        index = self._material_scope.findData(scope) if type(scope) is str else -1
        self._material_scope.setCurrentIndex(index if index >= 0 else 0)
        for key, control in (("material_mirror_x", self._material_mirror_x),
                             ("material_mirror_y", self._material_mirror_y)):
            if type(settings.get(key)) is bool:
                control.setChecked(settings[key])
        points = settings.get("material_points")
        if (isinstance(points, list) and len(points) == 4
                and all(isinstance(point, list) and len(point) == 2
                        and all(type(value) in (int, float) and math.isfinite(value)
                                for value in point) for point in points)):
            for controls, values in zip(self._material_points, points):
                for control, value in zip(controls, values):
                    control.setValue(value)
        if type(settings.get("material_custom_points")) is bool:
            self._material_custom_points.setChecked(settings["material_custom_points"])
        try:
            mesh_keys = (
                "material_mesh_custom", "material_mesh_points",
                "material_mesh_rows", "material_mesh_columns",
                "material_mesh_resolution",
                "material_sampling_mesh_points", "material_sampling_mesh_pins",
            )
            mesh_settings = validate_material_settings({
                key: settings[key] for key in mesh_keys if key in settings
            })
        except (TypeError, ValueError, OverflowError):
            mesh_settings = validate_material_settings({})
        self._restore_mesh_settings(mesh_settings)
        self._sanitize_restored_contour_sampling()
        self._sanitize_restored_interior_sampling()
        self._wrap_horizontal.setChecked(settings.get("wrap_horizontal") is True)
        self._wrap_vertical.setChecked(settings.get("wrap_vertical") is True)
        for key, control, default in (
            ("tile_columns", self._tile_columns, 3),
            ("tile_rows", self._tile_rows, 3),
        ):
            value = settings.get(key)
            control.setValue(value if type(value) is int else default)
        for key, control in (
            ("tile_mirror_x", self._tile_mirror_x),
            ("tile_mirror_y", self._tile_mirror_y),
            ("tile_radial", self._tile_radial),
        ):
            value = settings.get(key)
            control.setChecked(value if type(value) is bool else False)
        radial_segments = settings.get("tile_radial_segments")
        self._tile_radial_segments.setValue(
            radial_segments
            if type(radial_segments) is int and 2 <= radial_segments <= 32
            else 8
        )
        brush_target = self._brush_target.findData(settings.get("brush_target"))
        self._brush_target.setCurrentIndex(brush_target if brush_target >= 0 else 0)
        brush_mode = self._brush_mode.findData(settings.get("brush_mode"))
        self._brush_mode.setCurrentIndex(brush_mode if brush_mode >= 0 else 0)
        for key, control, default in (
            ("brush_size", self._brush_size, 24),
            ("brush_hardness", self._brush_hardness, 75),
            ("brush_opacity", self._brush_opacity, 100),
            ("brush_feather", self._brush_feather, 0),
        ):
            value = settings.get(key)
            control.setValue(
                value if type(value) is int
                and control.minimum() <= value <= control.maximum() else default
            )
        adaptation = settings.get("brush_adaptation")
        if type(adaptation) is dict:
            for key, control in self._brush_adaptation.items():
                value = adaptation.get(key)
                if type(value) is int and 0 <= value <= 100:
                    control.setValue(value)
        complexion_color = settings.get("complexion_color")
        if (type(complexion_color) is list and len(complexion_color) == 3
                and all(type(value) is int and 0 <= value <= 255
                        for value in complexion_color)):
            self._complexion_color = tuple(complexion_color)
            red, green, blue = self._complexion_color
            self._complexion_color_button.setText(
                f"Complexion tone · #{red:02X}{green:02X}{blue:02X}"
            )
        complexion_scope = self._complexion_scope.findData(
            settings.get("complexion_scope")
        )
        self._complexion_scope.setCurrentIndex(
            complexion_scope if complexion_scope >= 0 else 0
        )
        complexion_strength = settings.get("complexion_strength")
        self._complexion_strength.setValue(
            complexion_strength if type(complexion_strength) is int
            and 0 <= complexion_strength <= 100 else 100
        )
        if type(settings.get("complexion_preserve_shading")) is bool:
            self._complexion_preserve_shading.setChecked(
                settings["complexion_preserve_shading"]
            )
        axis = settings.get("detail_mirror_axis")
        self._detail_mirror_axis.setValue(
            axis if type(axis) in (int, float) and _is_finite_number(axis)
            and 0 <= axis <= self._detail_mirror_axis.maximum() else 0
        )
        self._detail_mirror_custom_axis.setChecked(
            settings.get("detail_mirror_custom_axis") is True
        )
        self._update_radial_tiling_controls()

    def _schedule_autosave(self) -> None:
        if (self._material_drop_transaction is not None
                or self._material_drop_restoring):
            return
        if self._source_image is not None and self._working_image is not None:
            self._invalidate_project_autosave()
            if self._workspace_atlas_id is not None:
                self._workspace_member_dirty = True
            self._autosave_timer.start()

    def _autosave(self, *, report_errors=False) -> bool:
        if self._material_drop_transaction is not None:
            self._recovery_save_failed = True
            if report_errors:
                self._show_error(
                    "Cannot save atlas recovery",
                    RuntimeError("Apply or cancel the material preview before closing."),
                )
            return False
        if self._source_image is None or self._working_image is None or not self._source_path:
            return True
        self._recovery_save_failed = True
        try:
            self._recovery_path.parent.mkdir(parents=True, exist_ok=True)
            if self._workspace_atlas_id is None:
                self._queue_project_save(self._recovery_path, autosave=True)
                return True
            # Workspace recovery also persists linked history/checkpoints as a
            # transaction; keep that existing synchronous path together.
            settings = self._project_settings()
            workspace_recovery = self._workspace_recovery_settings()
            if workspace_recovery is not None:
                settings["workspace_recovery"] = workspace_recovery
            save_image = self._project_image_for_save()
            save_project(
                self._recovery_path, self._source_path, self._working_image.size,
                self._regions, settings, save_image,
            )
            if self._workspace_atlas_id is not None:
                checkpoint = self._workspace_member_recovery_file(
                    self._atlas_workspace_path, self._workspace_atlas_id,
                )
                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                save_project(
                    checkpoint, self._source_path, self._working_image.size,
                    self._regions, settings, save_image,
                )
                self._persist_workspace_history()
            self._update_recovery_button()
            self._recovery_save_failed = False
            return True
        except Exception as error:
            logger.warning("Texture atlas recovery save failed: %s", error)
            if report_errors:
                self._show_error("Cannot save atlas recovery", error)
            return False

    def _recover(self) -> None:
        if self._atlas_workspace_path:
            try:
                workspace = read_workspace(self._atlas_workspace_path)
                recoveries = []
                for atlas in workspace["atlases"]:
                    checkpoint = self._workspace_member_recovery_file(
                        self._atlas_workspace_path, atlas["id"],
                    )
                    if checkpoint.is_file():
                        recoveries.append((
                            f"{atlas['project']} · unsaved workspace draft",
                            checkpoint,
                        ))
                if recoveries:
                    labels = [label for label, _path in recoveries]
                    preferred = next(
                        (label for label, _path in recoveries
                         if self._workspace_atlas_id
                         and label.startswith(next(
                             entry["project"] for entry in workspace["atlases"]
                             if entry["id"] == self._workspace_atlas_id
                         ))),
                        labels[0],
                    )
                    label, accepted = QInputDialog.getItem(
                        self, "Recover Workspace Member",
                        "Choose an autosaved member draft to restore:",
                        labels, labels.index(preferred), False,
                    )
                    if not accepted:
                        return
                    recovery_path = dict(recoveries)[label]
                    recovery = _load_project_metadata(recovery_path)
                    metadata = recovery["settings"].get("workspace_recovery")
                    if not self._checkpoint_workspace_member():
                        return
                    self._restore_workspace_recovery(
                        recovery, metadata, recovery_path=recovery_path,
                        save_active=False,
                    )
                    return
            except Exception as error:
                self._show_error("Cannot list workspace recovery drafts", error)
                return
        if not self._recovery_path.is_file():
            return
        response = QMessageBox.question(
            self, "Recover Texture Atlas",
            "Restore the last autosaved Texture Atlas Builder session?",
        )
        if response == QMessageBox.StandardButton.Yes:
            try:
                recovery = _load_project_metadata(self._recovery_path)
                metadata = recovery["settings"].get("workspace_recovery")
                if metadata is not None:
                    self._restore_workspace_recovery(recovery, metadata)
                else:
                    self._load_project(str(self._recovery_path))
            except Exception as error:
                self._show_error("Cannot recover Texture Atlas Builder session", error)

    def _restore_workspace_recovery(
            self, recovery, metadata, *, recovery_path=None, save_active=True) -> bool:
        expected_fields = {
            "workspace", "workspace_id", "atlas_id",
            "base_fingerprint", "region_ids",
        }
        if type(metadata) is not dict or set(metadata) != expected_fields:
            raise ValueError("Invalid workspace recovery metadata")
        if (type(metadata["workspace"]) is not str
                or type(metadata["workspace_id"]) is not str
                or type(metadata["atlas_id"]) is not str
                or type(metadata["base_fingerprint"]) is not str):
            raise ValueError("Invalid workspace recovery identity")
        workspace_path = Path(metadata["workspace"]).absolute()
        workspace = read_workspace(workspace_path)
        if workspace["id"] != metadata["workspace_id"]:
            raise ValueError("Workspace recovery belongs to a different project")
        atlas = next(
            (entry for entry in workspace["atlases"]
             if entry["id"] == metadata["atlas_id"]),
            None,
        )
        if atlas is None:
            raise ValueError("Workspace recovery atlas is no longer available")
        if (self._workspace_atlas_id is not None
                and (self._atlas_workspace_path != str(workspace_path)
                     or self._workspace_atlas_id != atlas["id"])
                and save_active and not self._checkpoint_workspace_member()):
            return False
        self._load_workspace_history(workspace_path, workspace["id"])
        root = workspace_path.parent.resolve()
        project_path = (root / atlas["project"]).resolve()
        if not project_path.is_relative_to(root):
            raise ValueError("Workspace recovery project escapes its directory")
        current = _load_project_metadata(project_path)
        if (self._workspace_project_digest(project_path)
                != metadata["base_fingerprint"]):
            raise ValueError(
                "Workspace member changed after autosave; refusing to overwrite "
                "the newer project"
            )
        if (recovery["source"] != current["source"]
                or (recovery["size"] != current["size"]
                    and recovery["working_png"] is None
                    and getattr(recovery, "embedded_path", None) is None)):
            raise ValueError(
                "Autosaved workspace atlas source or dimensions no longer match"
            )
        resolved_ids = set(atlas["region_ids"])
        region_ids = metadata["region_ids"]
        if (type(region_ids) is not list
                or len(region_ids) != len(recovery["regions"])
                or any(region_id is not None and
                       (type(region_id) is not str or region_id not in resolved_ids)
                       for region_id in region_ids)
                or len([value for value in region_ids if value is not None])
                != len(set(value for value in region_ids if value is not None))):
            raise ValueError("Autosaved workspace region identity data is invalid")
        if not self._load_project(str(recovery_path or self._recovery_path)):
            return False
        self._atlas_workspace_path = str(workspace_path)
        self._workspace_atlas_id = atlas["id"]
        self._workspace_history_path = self._workspace_history_file(workspace_path)
        self._workspace_region_ids_by_token = {
            self._region_token(region): region_id
            for region, region_id in zip(self._regions, region_ids)
            if region_id is not None
        }
        self._workspace_project_fingerprint = metadata["base_fingerprint"]
        self._workspace_member_dirty = True
        self._btn_workspace_material.setEnabled(True)
        self._btn_workspace_seams.setEnabled(True)
        self._btn_save_workspace_member.setEnabled(True)
        self._btn_recover.setVisible(True)
        self._set_status(
            f"Recovered unsaved edits for {atlas['project']}; save the workspace "
            "member to publish them."
        )
        return True

    def _reset_history(self) -> None:
        self._clear_history()
        if self._working_image is not None:
            self._push_history()

    def _material_history_snapshot(self) -> dict:
        settings = self._project_settings()
        snapshot = {
            key: copy.deepcopy(settings[key])
            for key in MATERIAL_PRESET_DEFAULTS if key in settings
        }
        snapshot["blend_width"] = settings["blend_width"]
        if hasattr(self, "_material_scope"):
            snapshot["material_scope"] = self._material_scope.currentData()
        return snapshot

    def _restore_material_history_snapshot(self, settings: dict) -> None:
        if "blend_width" in settings:
            self._seam_width.setValue(settings["blend_width"])
        if "material_scope" in settings:
            scope_index = self._material_scope.findData(settings["material_scope"])
            if scope_index >= 0:
                self._material_scope.setCurrentIndex(scope_index)
        for key, control in (
            ("material_opacity", self._material_opacity),
            ("material_scale", self._material_scale),
            ("material_rotation", self._material_rotation),
            ("material_offset_x", self._material_offset_x),
            ("material_offset_y", self._material_offset_y),
            ("material_repeat_x", self._material_repeat_x),
            ("material_repeat_y", self._material_repeat_y),
            ("material_direction", self._material_direction),
            ("material_bend_x", self._material_bend_x),
            ("material_bend_y", self._material_bend_y),
            ("material_variation", self._material_variation),
            ("material_radial_center_x", self._material_radial_center_x),
            ("material_radial_center_y", self._material_radial_center_y),
            ("material_radial_radius", self._material_radial_radius),
            ("material_radial_aspect", self._material_radial_aspect),
            ("material_radial_seam_width", self._material_radial_seam_width),
        ):
            control.setValue(settings[key])
        mapping_index = self._material_mapping.findData(settings["material_mapping"])
        self._material_mapping.setCurrentIndex(mapping_index)
        for key, control in (
            ("material_repeat", self._material_repeat),
            ("material_shading", self._material_shading),
            ("material_neutralize_shading", self._material_neutralize_shading),
            ("material_mirror_x", self._material_mirror_x),
            ("material_mirror_y", self._material_mirror_y),
            ("material_custom_points", self._material_custom_points),
        ):
            control.setChecked(settings[key])
        for controls, point in zip(self._material_points, settings["material_points"]):
            for control, value in zip(controls, point):
                control.setValue(value)
        mesh_keys = (
            "material_mesh_custom", "material_mesh_points",
            "material_mesh_rows", "material_mesh_columns",
            "material_mesh_resolution", "material_sampling_mesh_points",
            "material_sampling_mesh_pins",
        )
        self._restore_mesh_settings({
            key: settings[key] for key in mesh_keys if key in settings
        })
        self._update_radial_material_controls()
        self._update_interior_sampling_controls()

    def _clear_history(self) -> None:
        closed = set()
        for image, _regions in self._history:
            if (image is not None and image is not self._working_image
                    and id(image) not in closed):
                image.close()
                closed.add(id(image))
        for delta in self._history_deltas:
            _close_atlas_history_delta(delta)
        self._history = []
        self._history_deltas = []
        self._history_region_tokens = []
        self._history_details = []
        self._history_shading = []
        self._history_contour_sampling = []
        self._history_interior_sampling = []
        self._history_material_settings = []
        self._history_seam_links = []
        self._history_index = -1
        self._update_primary_action_state()

    def _history_storage_bytes(self) -> tuple[int, int]:
        # Budget uncompressed pixel payload, irrespective of SQLite sparsity.
        memory = disk = 0
        images = [image for image, _ in self._history if image is not None]
        images.extend(
            image for delta in self._history_deltas
            if delta is not None and not isinstance(delta, TilePatch)
            for _box, before, after in delta for image in (before, after)
        )
        disk += sum(delta.payload_bytes for delta in self._history_deltas
                    if isinstance(delta, TilePatch))
        for image in images:
            size = image.width * image.height * 4
            if isinstance(image, TileDocument):
                disk += size
            else:
                memory += size
        details_bytes = sum(
            len(layer.get("png") or "") + len(layer.get("mask_png") or "")
            for layers in self._history_details for layer in layers
        )
        shading_bytes = sum(
            len(layer.get("mask") or "") + len(layer.get("depth_map") or "")
            for layers in self._history_shading for layer in layers
        )
        return memory + details_bytes + shading_bytes, disk

    def _history_memory_bytes(self) -> int:
        # This historical method is the total logical history budget.
        return sum(self._history_storage_bytes())

    def _history_state_is_resize_boundary(self, index: int) -> bool:
        return (
            (index > 0 and self._history_deltas[index] is None)
            or (index + 1 < len(self._history)
                and self._history_deltas[index + 1] is None)
        )

    def _history_image_at(self, index: int) -> Image.Image:
        checkpoint = self._history[index][0]
        if checkpoint is not None:
            return _atlas_history_pillow(checkpoint)
        if self._working_image is None or index > self._history_index:
            raise RuntimeError("Atlas history checkpoint cannot be reconstructed")
        image = self._working_image.copy()
        for step in range(self._history_index, index, -1):
            delta = self._history_deltas[step]
            if delta is None:
                image.close()
                checkpoint = self._history[step - 1][0]
                if checkpoint is None:
                    raise RuntimeError("Atlas resize checkpoint is missing")
                image = _atlas_history_pillow(checkpoint)
            else:
                _apply_atlas_history_delta(image, delta, forward=False)
        return image

    def _promote_history_state(self, index: int) -> None:
        if self._history[index][0] is not None:
            return
        image = self._history_image_at(index)
        try:
            checkpoint = _atlas_history_checkpoint(image)
        finally:
            image.close()
        self._history[index] = (checkpoint, self._history[index][1])

    def _push_history(
            self, *, material_settings: dict | None = None,
            pixels_unchanged: bool = False) -> None:
        if (self._material_drop_transaction is not None
                and not self._material_drop_committing):
            self._restore_material_drop_transaction(
                "Material preview cancelled because another edit was committed."
            )
        if self._working_image is None:
            return
        self._atlas_state_generation += 1
        for image, _regions in self._history[self._history_index + 1:]:
            if image is not None and image is not self._working_image:
                image.close()
        for delta in self._history_deltas[self._history_index + 1:]:
            _close_atlas_history_delta(delta)
        self._history = self._history[:self._history_index + 1]
        self._history_deltas = self._history_deltas[:self._history_index + 1]
        self._history_region_tokens = self._history_region_tokens[:self._history_index + 1]
        self._history_details = self._history_details[:self._history_index + 1]
        self._history_shading = self._history_shading[:self._history_index + 1]
        self._history_contour_sampling = self._history_contour_sampling[
            :self._history_index + 1
        ]
        self._history_interior_sampling = self._history_interior_sampling[
            :self._history_index + 1
        ]
        self._history_material_settings = self._history_material_settings[
            :self._history_index + 1
        ]
        self._history_seam_links = self._history_seam_links[
            :self._history_index + 1
        ]
        tokens = [self._region_token(region) for region in self._regions]
        self._region_tokens = list(zip(self._regions, tokens))
        delta = None
        checkpoint = None
        previous_image = None
        try:
            regions = copy.deepcopy(self._regions)
            if self._history:
                previous_image = self._history[self._history_index][0]
                if previous_image is None and not pixels_unchanged:
                    raise RuntimeError("Current Atlas history checkpoint is missing")
                if pixels_unchanged:
                    delta = []
                else:
                    delta = _atlas_history_delta(previous_image, self._working_image)
            if pixels_unchanged and self._history:
                checkpoint = previous_image
            elif (isinstance(delta, TilePatch) and delta.count == 0
                    and _supports_atlas_document(self._working_image)):
                delta.close()
                delta = []
                checkpoint = previous_image
            else:
                checkpoint = _atlas_history_checkpoint(self._working_image)
            if previous_image is not None and delta is not None:
                if checkpoint is not previous_image:
                    previous_image.close()
                self._history[self._history_index] = (
                    None, self._history[self._history_index][1],
                )
        except Exception:
            if checkpoint is not None and checkpoint is not previous_image:
                checkpoint.close()
            _close_atlas_history_delta(delta)
            raise
        self._history.append((checkpoint, regions))
        self._history_deltas.append(delta)
        self._history_region_tokens.append(tokens)
        self._history_details.append(copy.deepcopy(self._detail_layers))
        self._history_shading.append(copy.deepcopy(self._shading_layers))
        self._history_contour_sampling.append(
            copy.deepcopy(self._contour_sampling_records)
        )
        self._history_interior_sampling.append(
            copy.deepcopy(self._interior_sampling_records)
        )
        self._history_material_settings.append(
            copy.deepcopy(material_settings) if material_settings is not None else None
        )
        self._history_seam_links.append(copy.deepcopy(self._seam_links))
        self._history_index = len(self._history) - 1
        bytes_per_atlas = self._working_image.width * self._working_image.height * 4
        max_bytes = max(bytes_per_atlas * 3, MAX_ATLAS_PIXELS * 4 * 3)
        while len(self._history) > 2 and (
                sum(isinstance(image, TileDocument) for image, _ in self._history)
                + sum(isinstance(delta, TilePatch) for delta in self._history_deltas)
                > _ATLAS_HISTORY_MAX_DOCUMENTS
                or self._history_memory_bytes() > max_bytes):
            self._promote_history_state(1)
            image, _regions = self._history.pop(0)
            if image is not None and image is not self._working_image:
                image.close()
            _close_atlas_history_delta(self._history_deltas[1])
            self._history_deltas.pop(1)
            self._history_region_tokens.pop(0)
            self._history_details.pop(0)
            self._history_shading.pop(0)
            self._history_contour_sampling.pop(0)
            self._history_interior_sampling.pop(0)
            self._history_material_settings.pop(0)
            self._history_seam_links.pop(0)
            self._history_index -= 1
        self._update_primary_action_state()

    def _project_image_for_save(self):
        image = self._working_image
        if not _supports_atlas_document(image):
            return image
        checkpoint = (
            self._history[self._history_index][0] if self._history_index >= 0 else None
        )
        matches = _atlas_images_equal(checkpoint, image)
        if not matches or not isinstance(checkpoint, TileDocument):
            self._push_history()
            checkpoint = self._history[self._history_index][0]
        return checkpoint

    def _active_workspace_transaction(self, index: int):
        if (not 0 <= index < len(self._workspace_history)
                or not self._atlas_workspace_path):
            return None
        transaction = self._workspace_history[index]
        if (Path(transaction["workspace"]).resolve()
                != Path(self._atlas_workspace_path).resolve()):
            return None
        return transaction

    def _restore_workspace_transaction(self, transaction, *, after: bool) -> bool:
        target_projects = (
            transaction["after_projects"] if after
            else transaction["before_projects"]
        )
        target_manifest = (
            transaction["after_manifest"] if after
            else transaction["before_manifest"]
        )
        workspace_path = Path(transaction["workspace"])
        expected_projects = (
            transaction["before_projects"] if after
            else transaction["after_projects"]
        )
        expected_manifest = (
            transaction["before_manifest"] if after
            else transaction["after_manifest"]
        )
        try:
            current_projects = {
                path: self._workspace_project_bytes(path)
                for path in target_projects
            }
            with open(workspace_path, "rb") as stream:
                current_manifest = stream.read(MAX_WORKSPACE_BYTES + 1)
            if len(current_manifest) > MAX_WORKSPACE_BYTES:
                raise ValueError("Atlas workspace exceeds the 1 MiB limit")
            if (current_projects != expected_projects
                    or current_manifest != expected_manifest):
                raise ValueError(
                    "Workspace files changed since this transaction; refusing "
                    "to overwrite newer edits"
                )
        except Exception as error:
            self._show_error("Workspace history restore failed", error)
            return False
        try:
            self._persist_workspace_history(pending=transaction)
        except Exception as error:
            self._show_error("Workspace history save failed", error)
            return False
        try:
            for path, payload in target_projects.items():
                with staged_output_path(
                        path, preserve_existing_mode=True) as staged:
                    with open(staged, "wb") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
            with staged_output_path(
                    workspace_path, preserve_existing_mode=True) as staged:
                with open(staged, "wb") as stream:
                    stream.write(target_manifest)
                    stream.flush()
                    os.fsync(stream.fileno())
        except Exception:
            for path, payload in current_projects.items():
                with staged_output_path(
                        path, preserve_existing_mode=True) as staged:
                    with open(staged, "wb") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
            with staged_output_path(
                    workspace_path, preserve_existing_mode=True) as staged:
                with open(staged, "wb") as stream:
                    stream.write(current_manifest)
                    stream.flush()
                    os.fsync(stream.fileno())
            raise
        if self._workspace_atlas_id is not None:
            try:
                active_project = self._workspace_member_path()
            except (OSError, ValueError):
                active_project = None
            if active_project in target_projects:
                self._reload_active_workspace_member()
        self._set_status(
            "Restored workspace-wide material transaction."
            if after else "Undid workspace-wide material transaction."
        )
        return True

    def undo(self) -> None:
        if self._material_drop_transaction is not None:
            self._cancel_material_preview()
        transaction = self._active_workspace_transaction(
            self._workspace_history_index - 1
        )
        if transaction is not None:
            try:
                active_path = self._workspace_member_path()
            except (OSError, ValueError):
                active_path = None
            if active_path in transaction["before_projects"]:
                if self._history_index > 0:
                    previous_index = self._history_index
                    self._history_index -= 1
                    self._restore_history(previous_index)
                    return
                if self._workspace_member_dirty:
                    self._set_status(
                        "Save or discard active workspace edits before undoing "
                        "the shared transaction."
                    )
                    return
            if self._restore_workspace_transaction(transaction, after=False):
                self._workspace_history_index -= 1
                try:
                    self._persist_workspace_history()
                except Exception as error:
                    self._workspace_history_index += 1
                    try:
                        self._restore_workspace_transaction(transaction, after=True)
                    except Exception:
                        logger.exception(
                            "Failed to roll back an unpersisted workspace undo"
                        )
                    try:
                        self._persist_workspace_history()
                    except Exception:
                        logger.exception("Failed to persist workspace undo rollback")
                    self._show_error("Workspace history save failed", error)
            return
        if self._history_index <= 0:
            return
        previous_index = self._history_index
        self._history_index -= 1
        self._restore_history(previous_index)

    def redo(self) -> None:
        if self._material_drop_transaction is not None:
            self._cancel_material_preview()
        transaction = self._active_workspace_transaction(
            self._workspace_history_index
        )
        if transaction is not None:
            try:
                active_path = self._workspace_member_path()
            except (OSError, ValueError):
                active_path = None
            if active_path in transaction["before_projects"]:
                if self._history_index + 1 < len(self._history):
                    previous_index = self._history_index
                    self._history_index += 1
                    self._restore_history(previous_index)
                    return
                if self._workspace_member_dirty:
                    self._set_status(
                        "Save or discard active workspace edits before redoing "
                        "the shared transaction."
                    )
                    return
            if self._restore_workspace_transaction(transaction, after=True):
                self._workspace_history_index += 1
                try:
                    self._persist_workspace_history()
                except Exception as error:
                    self._workspace_history_index -= 1
                    try:
                        self._restore_workspace_transaction(transaction, after=False)
                    except Exception:
                        logger.exception(
                            "Failed to roll back an unpersisted workspace redo"
                        )
                    try:
                        self._persist_workspace_history()
                    except Exception:
                        logger.exception("Failed to persist workspace redo rollback")
                    self._show_error("Workspace history save failed", error)
            return
        if self._history_index + 1 >= len(self._history):
            return
        previous_index = self._history_index
        self._history_index += 1
        self._restore_history(previous_index)

    def _restore_history(self, previous_index: int) -> None:
        self._atlas_state_generation += 1
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        self._clear_queued_seam_links(record_history=False)
        saved_image, saved_regions = self._history[self._history_index]
        previous_image = self._working_image
        delta_index = max(previous_index, self._history_index)
        delta = self._history_deltas[delta_index]
        if delta is None:
            if saved_image is None:
                raise RuntimeError("Atlas resize history checkpoint is missing")
            self._working_image = _atlas_history_pillow(saved_image)
        else:
            _apply_atlas_history_delta(
                self._working_image, delta,
                forward=self._history_index > previous_index,
            )
            if saved_image is None:
                saved_image = _atlas_history_checkpoint(self._working_image)
                self._history[self._history_index] = (saved_image, saved_regions)
            source_image, source_regions = self._history[previous_index]
            if (source_image is not None
                    and not self._history_state_is_resize_boundary(previous_index)):
                source_image.close()
                self._history[previous_index] = (None, source_regions)
        self._regions = copy.deepcopy(saved_regions)
        material_settings = self._history_material_settings[self._history_index]
        if material_settings is not None:
            self._restore_material_history_snapshot(material_settings)
        self._detail_layers = copy.deepcopy(self._history_details[self._history_index])
        self._shading_layers = copy.deepcopy(self._history_shading[self._history_index])
        self._contour_sampling_records = copy.deepcopy(
            self._history_contour_sampling[self._history_index]
        )
        self._interior_sampling_records = copy.deepcopy(
            self._history_interior_sampling[self._history_index]
        )
        self._seam_links = self._validated_seam_links(
            copy.deepcopy(self._history_seam_links[self._history_index])
        )
        self._refresh_details(min(self._detail_list.currentRow(), len(self._detail_layers) - 1))
        self._refresh_shading(min(self._shading_list.currentRow(), len(self._shading_layers) - 1))
        self._region_tokens = list(zip(
            self._regions, self._history_region_tokens[self._history_index]
        ))
        self._selected = min(self._selected, len(self._regions) - 1)
        self._refresh_region_list()
        self._refresh_queued_seam_link_list()
        self._refresh_canvas()
        self._refresh_interior_sampling_controls()
        self._schedule_material_preview()
        self._set_status("Restored atlas undo/redo checkpoint.")
        self._schedule_autosave()
        if (self._workspace_atlas_id is not None
                and self._workspace_clean_state is not None
                and self._workspace_state_digest() == self._workspace_clean_state):
            self._workspace_member_dirty = False
            self._autosave_timer.stop()
            self._remove_workspace_recovery()
        if (delta is None and previous_image is not None
                and all(previous_image is not image for image, _ in self._history
                        if image is not None)):
            previous_image.close()

    def _after_region_change(self, message: str, *, clear_links: bool = True) -> None:
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        if clear_links:
            self._clear_queued_seam_links(record_history=False)
        self._push_history()
        self._refresh_region_list()
        self._refresh_canvas()
        self._set_status(message)
        self._schedule_autosave()

    def _after_image_change(
            self, message: str, *, material_settings: dict | None = None) -> None:
        self._pending_detection_candidates = None
        self._refresh_detection_review()
        self._push_history(material_settings=material_settings)
        self._restore_atlas_view()
        self._set_status(message)
        self._schedule_autosave()

    def _refresh_canvas(self, *, refresh_preview: bool = True) -> None:
        if self._preview_kind in ("material", "complexion"):
            self._preview_image.close()
            self._preview_image = None
            self._preview_kind = None
        if self._preview_image is not None:
            return
        if self._working_image is not None:
            try:
                if getattr(self, "_large_document_mode", False):
                    has_shading = bool(self._shading_layers) and not any(
                        layer.get("mask") is not None
                        or layer.get("depth_map") is not None
                        for layer in self._shading_layers
                    )
                    pending_preview = getattr(
                        self, "_pending_large_canvas_preview", None,
                    )
                    self._pending_large_canvas_preview = None
                    try:
                        if not self._large_shading_preview_displayed or not has_shading:
                            self._canvas.set_image(
                                self._working_image, self._regions, self._selected,
                                preserve_view=True, borrow_document=True,
                                preview_image=pending_preview,
                            )
                            self._large_shading_preview_displayed = False
                    finally:
                        if pending_preview is not None:
                            pending_preview.close()
                    self._canvas.set_detail_handles(
                        self._detail_layers, self._detail_list.currentRow(),
                        enabled=False, regions=self._regions,
                        snap=self._detail_snap.isChecked(),
                    )
                    self._schedule_large_shading_preview()
                    return
                index = self._shading_list.currentRow()
                show_depth = (
                    self._inspector.currentIndex() == self._shading_tab_index
                    and self._depth_preview.isChecked()
                    and 0 <= index < len(self._shading_layers)
                    and self._shading_layers[index].get("depth_map") is not None
                )
                if show_depth:
                    with materialize_shading_layers(
                        [self._shading_layers[index]], self._working_image.size
                    ) as layers, layers[0]["depth_map"].copy() as depth:
                        with self._working_image.getchannel("A") as alpha:
                            depth.putalpha(alpha)
                        self._set_canvas_composite(depth)
                else:
                    base = self._working_image
                    temporary = None
                    if _supports_atlas_document(base):
                        checkpoint = (self._history[self._history_index][0]
                                      if self._history_index >= 0 else None)
                        if isinstance(checkpoint, TileDocument) and _atlas_images_equal(checkpoint, base):
                            base = checkpoint
                        else:
                            temporary = TileDocument.from_image(base)
                            base = temporary
                    try:
                        composite = _render_atlas(
                            base, self._regions, self._detail_layers,
                            [] if self._detail_before_after.isChecked() else self._shading_layers,
                            include_details=not self._detail_before_after.isChecked(),
                        )
                    finally:
                        if temporary is not None:
                            temporary.close()
                    try:
                        self._set_canvas_composite(composite)
                        if isinstance(composite, TileDocument):
                            composite = None
                    finally:
                        if composite is not None:
                            composite.close()
            except Exception as error:
                self._canvas.set_image(
                    self._working_image, self._regions, self._selected,
                    preserve_view=True,
                )
                self._set_status(f"Detail preview unavailable: {error}")
            self._canvas.set_detail_handles(
                self._detail_layers, self._detail_list.currentRow(),
                enabled=(
                    self._inspector.currentIndex() == self._details_tab_index
                    and not self._detail_before_after.isChecked()
                ),
                regions=self._regions, snap=self._detail_snap.isChecked(),
            )
            region = (
                self._regions[self._selected]
                if 0 <= self._selected < len(self._regions) else {}
            )
            points = region.get("points")
            origin = (region.get("x", 0), region.get("y", 0))
            width, height = region.get("width", 0), region.get("height", 0)
            enabled = (
                self._inspector.currentIndex() == 0
                and self._contour_editing.isChecked()
                and not region.get("locked", False)
            )
            if isinstance(points, list):
                self._canvas.set_region_vertices(
                    self._selected, points, origin, (width, height),
                    enabled=enabled,
                )
            else:
                contours = region.get("contours")
                if (enabled and contours is None
                        and isinstance(region.get("mask_runs"), list)):
                    try:
                        contours = mask_runs_to_contours(
                            region["mask_runs"], (width, height)
                        )
                    except ValueError as error:
                        contours = []
                        if enabled:
                            self._set_status(
                                f"Region contour could not be displayed: {error}"
                            )
                self._canvas.set_region_contours(
                    self._selected,
                    contours if isinstance(contours, list) else [],
                    origin, (width + 1, height + 1), enabled=enabled,
                )
        if refresh_preview:
            self._schedule_material_preview()
        if (self._inspector.currentIndex() == self._character_skin_tab_index
                and self._complexion_preview.isChecked()):
            self._show_complexion_preview()

    def _schedule_large_shading_preview(self):
        if not getattr(self, "_large_document_mode", False):
            return
        self._large_shading_preview_generation += 1
        worker = self._large_shading_preview_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
        layers = self._shading_layers
        if not layers or any(
                layer.get("mask") is not None or layer.get("depth_map") is not None
                for layer in layers):
            self._large_shading_preview_timer.stop()
            self._shading_cancel_preview.setEnabled(False)
            self._large_shading_preview_pending = False
            if layers:
                self._set_status(
                    "Large tiled shading preview is unavailable for layers with "
                    "embedded masks or depth maps."
                )
            return
        self._large_shading_preview_pending = True
        self._large_shading_preview_timer.start()

    def _start_large_shading_preview(self):
        if (not self._large_document_mode or self._working_image is None
                or not self._shading_layers
                or any(layer.get("mask") is not None or layer.get("depth_map") is not None
                       for layer in self._shading_layers)):
            self._large_shading_preview_pending = False
            return
        if self._large_shading_preview_worker is not None:
            self._large_shading_preview_worker.cancel()
            return
        self._large_shading_preview_pending = False
        worker = _LargeShadingPreviewWorker(
            self._large_shading_preview_generation, self._working_image,
            copy.deepcopy(self._regions), copy.deepcopy(self._shading_layers), self,
        )
        self._large_shading_preview_worker = worker
        self._shading_cancel_preview.setEnabled(True)
        worker.result_ready.connect(self._large_shading_preview_ready)
        worker.progress.connect(self._large_shading_preview_progress)
        worker.finished.connect(
            lambda current=worker: self._large_shading_preview_finished(current)
        )
        worker.start()

    def _large_shading_preview_progress(self, generation, completed, total):
        if generation == self._large_shading_preview_generation:
            self._set_status(
                f"Rendering tiled shading preview · {completed:,} / {total:,} tiles"
            )

    def _large_shading_preview_ready(
            self, generation, image, preview, error, cancelled):
        if (cancelled or generation != self._large_shading_preview_generation
                or self._large_shading_preview_closing):
            if image is not None:
                image.close()
            if preview is not None:
                preview.close()
            return
        if error:
            if image is not None:
                image.close()
            if preview is not None:
                preview.close()
            self._set_status(f"Tiled shading preview unavailable: {error}")
            return
        if image is None or preview is None:
            if image is not None:
                image.close()
            if preview is not None:
                preview.close()
            return
        try:
            self._set_canvas_composite(image, preview_image=preview)
            self._large_shading_preview_displayed = True
            self._set_status("Tiled shading preview updated.")
        except Exception as exception:
            image.close()
            self._set_status(f"Tiled shading preview unavailable: {exception}")
        finally:
            preview.close()

    def _large_shading_preview_finished(self, worker):
        current = self._large_shading_preview_worker is worker
        if current:
            self._large_shading_preview_worker = None
            self._shading_cancel_preview.setEnabled(False)
        worker.deleteLater()
        if (current and not self._large_shading_preview_closing
                and self._large_document_mode and self._shading_layers
                and self._large_shading_preview_pending
                and worker.generation != self._large_shading_preview_generation):
            self._large_shading_preview_timer.start()

    def _cancel_large_shading_preview(self, *, wait=False):
        self._large_shading_preview_generation += 1
        self._large_shading_preview_pending = False
        self._large_shading_preview_timer.stop()
        worker = self._large_shading_preview_worker
        if worker is not None:
            worker.cancel()
            if wait:
                worker.wait()
                if self._large_shading_preview_worker is worker:
                    self._large_shading_preview_worker = None

    def _cancel_large_shading_preview_from_ui(self):
        self._cancel_large_shading_preview()
        self._shading_cancel_preview.setEnabled(False)
        self._set_status(
            "Tiled shading preview cancelled; the last completed preview and source "
            "pixels are unchanged."
        )

    def _set_canvas_composite(self, image, *, preview_image=None):
        if isinstance(image, TileDocument):
            self._canvas.set_image(image, self._regions, self._selected,
                                   take_ownership=True, preserve_view=True,
                                   preview_image=preview_image)
            return
        if not _supports_atlas_document(image):
            self._canvas.set_image(image, self._regions, self._selected,
                                   preserve_view=True)
            return
        document = TileDocument.from_image(image)
        try:
            self._canvas.set_image(document, self._regions, self._selected,
                                   take_ownership=True, preserve_view=True)
        except Exception:
            document.close()
            raise

    @staticmethod
    def _show_error(title: str, error: Exception) -> None:
        QMessageBox.critical(None, title, str(error))

    def closeEvent(self, event) -> None:
        if not self._close_after_project_save:
            flush_recovery = (
                self._autosave_timer.isActive() or self._recovery_save_failed
            )
            self._autosave_timer.stop()
            if flush_recovery:
                if not self._autosave(report_errors=True):
                    event.ignore()
                    return
        if self._project_save_worker is not None:
            self._close_after_project_save = True
            event.ignore()
            return
        if self._export_worker is not None:
            self._close_after_export = True
            self._cancel_reconstruction_export()
            event.ignore()
            return
        if self._material_workers:
            self._close_after_material = True
            self._material_preview_timer.stop()
            self._invalidate_material_workers()
            self._set_status("Cancelling material processing before closing…")
            event.ignore()
            return
        if self._material_drop_transaction is not None:
            self._restore_material_drop_transaction(
                "Uncommitted material preview cancelled before closing."
            )
        worker = self._detection_worker
        if worker is not None and worker.isRunning():
            self._close_after_detection = True
            self._invalidate_detection_request()
            self._set_status("Cancelling detection before closing…")
            self._btn_cancel_detection.setEnabled(False)
            event.ignore()
            return
        worker = self._seam_worker
        if worker is not None and worker.isRunning():
            self._close_after_seam_correction = True
            self._cancel_seam_correction()
            event.ignore()
            return
        for dialog in (self._linked_edge_dialog, self._continuous_material_dialog):
            if dialog is not None:
                dialog.reject()
        self._workspace_layout_memory.cancel_pending_restore()
        self._browser_layout_memory.cancel_pending_restore()
        self._initial_workspace_timer.stop()
        self._initial_editor_timer.stop()
        self._large_shading_preview_closing = True
        self._cancel_large_shading_preview(wait=True)
        self._pending_detection_candidates = None
        self._canvas.set_detection_candidate_preview(None)
        self._canvas._clear_preview_source()
        self._material_preview_timer.stop()
        self._autosave_timer.stop()
        self._clear_history()
        if self._source_image is not None:
            self._source_image.close()
            self._source_image = None
        if self._working_image is not None:
            self._working_image.close()
            self._working_image = None
        if self._material is not None:
            self._material.close()
            self._material = None
        if self._preview_image is not None:
            self._preview_image.close()
            self._preview_image = None
        super().closeEvent(event)
