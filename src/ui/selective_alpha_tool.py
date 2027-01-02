"""
Selective Alpha editor tab.

Lets the user paint seven visible coloured mask zones on top of a single image
and assign a distinct alpha value to each zone.  On "Apply" the alpha
channel of every painted pixel is replaced with its zone's alpha value.

Drawing tools
─────────────
  Freehand  – paint a brush stroke (circle of configurable radius)
  Line      – click-and-drag to draw a straight line
  Rectangle – click-and-drag to paint a filled axis-aligned rectangle
  Ellipse   – click-and-drag to paint a filled ellipse
  Fill      – click to flood-fill from a point (edge-detection aware)

Auto-correct
────────────
When the "Auto-correct" checkbox is ticked, freehand and line strokes are
snapped toward any strong image edges within a search radius after the
mouse is released.  This lets an approximate stroke hug the actual object
boundary automatically.
"""

import logging
import base64
import hashlib
import json
import math
import os
import re
import time
import uuid
import weakref
import zlib
from pathlib import Path
from typing import Optional

# File extensions that do not support a full per-pixel alpha channel.
# Opening one of these shows a warning so the user can decide whether to
# continue (the image is still loaded) or cancel; the result should be
# saved as PNG to preserve the alpha channel.
_NO_ALPHA_EXTS = frozenset({".jpg", ".jpeg", ".jfif", ".jpe", ".bmp", ".gif"})

import numpy as np
from PIL import Image, ImageDraw
from ..core.settings_manager import SELECTIVE_ALPHA_UI_ZONE_COUNT
from ..core.app_paths import user_data_directory
from ..core.atomic_output import staged_output_path
from ..core.alpha_processor import prepare_reference_alpha, load_image
from ._ui_utils import set_primary_action

from PyQt6.QtCore import (
    Qt, QEvent, QPoint, QPointF, QRect, QRectF, QSize, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen,
    QBrush, QKeySequence, QShortcut, QPixmap, QIcon, QIconEngine,
    QPalette, QPolygonF,
)
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QBoxLayout, QGridLayout, QLayout,
    QLabel, QPushButton, QSpinBox, QCheckBox, QGroupBox,
    QFileDialog, QMessageBox, QScrollArea, QSizePolicy,
    QButtonGroup, QFrame, QColorDialog, QMenu, QComboBox, QSplitter,
    QAbstractSpinBox, QInputDialog, QSlider, QLineEdit, QStyle, QApplication, QToolButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QTabWidget,
    QDialog, QDialogButtonBox, QWidgetAction,
)

from ..core.selective_alpha_processor import (
    NUM_ZONES,
    ZONE_COLORS,
    ZONE_NAMES,
    detect_edges,
    edge_flood_fill,
    autocorrect_mask,
    apply_selective_alpha,
    composite_zones,
    detect_alpha_zones,
    shift_mask,
    rotate_mask,
    scale_mask,
)

logger = logging.getLogger(__name__)


class _PainterToolIconEngine(QIconEngine):
    """Draw a theme-aware vector icon for one Alpha Painter tool."""

    def __init__(self, tool: str, normal_color: QColor, checked_color: QColor) -> None:
        super().__init__()
        self._tool = tool
        self._normal_color = QColor(normal_color)
        self._checked_color = QColor(checked_color)

    def clone(self):
        return _PainterToolIconEngine(
            self._tool, self._normal_color, self._checked_color
        )

    def pixmap(self, size: QSize, mode, state) -> QPixmap:
        image = QPixmap(size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        self.paint(
            painter, QRect(0, 0, size.width(), size.height()), mode, state
        )
        painter.end()
        return image

    def paint(self, painter, rect, mode, state) -> None:
        painter.save()
        painter.translate(rect.x(), rect.y())
        painter.scale(rect.width() / 24.0, rect.height() / 24.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(
            self._checked_color if state == QIcon.State.On else self._normal_color
        )
        if mode == QIcon.Mode.Disabled:
            color.setAlpha(120)
        pen = QPen(color, 2.0, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))

        if self._tool == "canvas":
            for x, y, dx, dy in ((4, 4, 1, 1), (20, 4, -1, 1),
                                 (4, 20, 1, -1), (20, 20, -1, -1)):
                painter.drawLine(QPointF(x, y), QPointF(x + dx * 5, y))
                painter.drawLine(QPointF(x, y), QPointF(x, y + dy * 5))
        elif self._tool == "freehand":
            path = QPainterPath(QPointF(4, 19))
            path.cubicTo(8, 16, 8, 8, 14, 8)
            path.cubicTo(17, 8, 18, 10, 20, 5)
            painter.drawPath(path)
            painter.drawLine(QPointF(4, 19), QPointF(8, 19))
        elif self._tool == "line":
            painter.drawLine(QPointF(4, 20), QPointF(20, 4))
        elif self._tool == "rect":
            painter.drawRect(QRectF(4, 5, 16, 14))
        elif self._tool == "ellipse":
            painter.drawEllipse(QRectF(4, 5, 16, 14))
        elif self._tool == "fill":
            path = QPainterPath(QPointF(5, 10))
            path.lineTo(12, 4)
            path.lineTo(20, 12)
            path.lineTo(14, 18)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawLine(QPointF(8, 9), QPointF(15, 16))
            painter.drawLine(QPointF(5, 19), QPointF(19, 19))
            painter.drawPoint(QPointF(18, 7))
        elif self._tool == "polygon":
            painter.drawPolygon(QPolygonF([
                QPointF(12, 3), QPointF(20, 9), QPointF(17, 19),
                QPointF(7, 19), QPointF(4, 9),
            ]))
        elif self._tool == "eraser":
            painter.drawPolygon(QPolygonF([
                QPointF(8, 4), QPointF(20, 12), QPointF(12, 20),
                QPointF(4, 14),
            ]))
            painter.drawLine(QPointF(8, 7), QPointF(16, 15))
            painter.drawLine(QPointF(7, 19), QPointF(18, 19))
        elif self._tool == "transform":
            painter.drawLine(QPointF(12, 4), QPointF(12, 20))
            painter.drawLine(QPointF(4, 12), QPointF(20, 12))
            painter.drawLine(QPointF(12, 4), QPointF(9, 7))
            painter.drawLine(QPointF(12, 4), QPointF(15, 7))
            painter.drawLine(QPointF(20, 12), QPointF(17, 9))
            painter.drawLine(QPointF(20, 12), QPointF(17, 15))
            painter.drawLine(QPointF(12, 20), QPointF(9, 17))
            painter.drawLine(QPointF(12, 20), QPointF(15, 17))
            painter.drawLine(QPointF(4, 12), QPointF(7, 9))
            painter.drawLine(QPointF(4, 12), QPointF(7, 15))
        elif self._tool in ("linear_gradient", "radial_gradient"):
            if self._tool == "linear_gradient":
                painter.drawLine(QPointF(4, 5), QPointF(20, 19))
                painter.drawLine(QPointF(7, 4), QPointF(4, 7))
                painter.drawLine(QPointF(20, 17), QPointF(17, 20))
            else:
                painter.drawEllipse(QRectF(4, 4, 16, 16))
                painter.drawEllipse(QRectF(9, 9, 6, 6))
        elif self._tool == "restore":
            painter.drawArc(QRectF(4, 4, 16, 16), 30 * 16, 300 * 16)
            painter.drawLine(QPointF(4, 5), QPointF(4, 11))
            painter.drawLine(QPointF(4, 5), QPointF(10, 5))
        elif self._tool in ("zoom_in", "zoom_out"):
            painter.drawEllipse(QRectF(3.5, 3.5, 13, 13))
            painter.drawLine(QPointF(15.5, 15.5), QPointF(21, 21))
            painter.drawLine(QPointF(7, 10), QPointF(13, 10))
            if self._tool == "zoom_in":
                painter.drawLine(QPointF(10, 7), QPointF(10, 13))
        elif self._tool == "zoom_fit":
            painter.drawRect(QRectF(5, 5, 14, 14))
            for x1, y1, x2, y2 in (
                (2.5, 8, 2.5, 2.5), (2.5, 2.5, 8, 2.5),
                (16, 2.5, 21.5, 2.5), (21.5, 2.5, 21.5, 8),
                (2.5, 16, 2.5, 21.5), (2.5, 21.5, 8, 21.5),
                (16, 21.5, 21.5, 21.5), (21.5, 16, 21.5, 21.5),
            ):
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        painter.restore()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _pil_to_qimage(img: Image.Image) -> QImage:
    """Convert a PIL image to a detached RGBA QImage."""
    rgba = img.convert("RGBA") if img.mode != "RGBA" else img
    try:
        data = rgba.tobytes("raw", "RGBA")
        qi = QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888)
        return qi.copy()
    finally:
        if rgba is not img:
            rgba.close()


def _np_to_qimage(arr: np.ndarray) -> QImage:
    """Convert a uint8 (h, w, 4) numpy RGBA array to a detached QImage."""
    h, w = arr.shape[:2]
    qi = QImage(arr.tobytes(), w, h, QImage.Format.Format_RGBA8888)
    return qi.copy()


def _mask_digest(mask: np.ndarray) -> bytes:
    """Fingerprint a mask without allocating another full-sized image."""
    digest = hashlib.blake2b()
    digest.update(repr((mask.shape, mask.dtype.str)).encode("ascii"))
    for chunk in np.nditer(mask, flags=["external_loop", "buffered", "zerosize_ok"],
                           order="C", buffersize=65536):
        digest.update(chunk.tobytes())
    return digest.digest()


def _mask_preview_pixmap(mask: np.ndarray, max_size: int = 256) -> QPixmap:
    """Render a bounded, nearest-neighbour binary coverage thumbnail."""
    h, w = mask.shape
    scale = min(1.0, max_size / max(h, w))
    out_w, out_h = max(1, round(w * scale)), max(1, round(h * scale))
    ys = np.minimum((np.arange(out_h) * h // out_h), h - 1)
    xs = np.minimum((np.arange(out_w) * w // out_w), w - 1)
    sampled = mask[np.ix_(ys, xs)].astype(np.uint8, copy=False)
    pixels = np.ascontiguousarray((sampled != 0).astype(np.uint8) * 255)
    image = QImage(pixels.data, out_w, out_h, pixels.strides[0],
                   QImage.Format.Format_Grayscale8).copy()
    return QPixmap.fromImage(image)


def _mask_coverage(before: np.ndarray, after: np.ndarray) -> tuple[int, int, int, int]:
    old_count = new_count = added = removed = 0
    for old, new in np.nditer(
            [before, after], flags=["external_loop", "buffered", "zerosize_ok"],
            order="C", buffersize=65536):
        old_set, new_set = old != 0, new != 0
        old_count += int(np.count_nonzero(old_set))
        new_count += int(np.count_nonzero(new_set))
        added += int(np.count_nonzero(new_set & ~old_set))
        removed += int(np.count_nonzero(old_set & ~new_set))
    return old_count, new_count, added, removed


class _MaskPastePreview(QDialog):
    def __init__(self, parent, zone_idx, before, proposed, sizing_label, mode):
        super().__init__(parent)
        self.setWindowTitle("Preview single-zone paste")
        self.setAccessibleName("Preview single-zone mask paste")
        self.setModal(True)
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        body = QVBoxLayout(content)
        old_count, new_count, added, removed = _mask_coverage(before, proposed)
        action = ("Apply adds coverage to this zone's mask."
                  if mode == "add" else "Apply replaces this zone's mask.")
        explanation = QLabel(
            f"Zone {zone_idx + 1} — {sizing_label} — {'Add coverage' if mode == 'add' else 'Replace'}\n"
            f"{action} Its alpha and all other zones stay unchanged. "
            "Undo once to restore the previous mask. White is masked; black is unmasked. "
            "These are downsampled overviews; small features may not appear.\n"
            f"Exact coverage: before {old_count:,}, after {new_count:,} pixels; "
            f"added {added:,}, removed {removed:,}."
        )
        explanation.setWordWrap(True)
        body.addWidget(explanation)
        for title, mask, count in (("Destination mask (before)", before, old_count),
                                   ("Proposed mask (after)", proposed, new_count)):
            label = QLabel(f"{title}: {count:,} masked pixels")
            body.addWidget(label)
            image = QLabel()
            image.setAccessibleName(title)
            image.setAccessibleDescription(
                f"{count:,} masked pixels. White is masked; black is unmasked. "
                "Downsampled overview; small features may not appear."
            )
            image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image.setPixmap(_mask_preview_pixmap(mask))
            body.addWidget(image)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self._cancel_button.setDefault(True)
        layout.addWidget(buttons)
        self.resize(420, 600)

    def showEvent(self, event):
        super().showEvent(event)
        self._cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)


def _selective_alpha_capability_summary() -> str:
    return (
        "Ready: paint zones, import shared zones, copy or reuse the zone clipboard, and preview/export the edited image."
    )


def _selective_alpha_capability_has_limits() -> bool:
    return False


def _selective_alpha_capability_details() -> str:
    return "\n".join(
        [
            _selective_alpha_capability_summary(),
            "",
            "Alpha Painter tools available here:",
            f"• Paint, flood-fill, move, and transform {SELECTIVE_ALPHA_UI_ZONE_COUNT} independent alpha zones.",
            "• Import shared zones from Alpha Fixer, bring them onto the canvas, save them to a full zone layout slot, or copy a single zone to the zone clipboard.",
            "• Preview overlays, alpha labels, and the saved result before exporting the edited image.",
        ]
    )


def _zone_qcolor(
    zone_idx: int,
    alpha: int = 200,
    color_override: Optional[tuple[int, int, int, int]] = None,
) -> QColor:
    """Return a QColor for *zone_idx* with the given *alpha*.

    If *color_override* is provided it is used in place of the default
    ``ZONE_COLORS`` palette entry for that zone.
    """
    if color_override is not None:
        r, g, b = color_override[0], color_override[1], color_override[2]
    else:
        zone_idx = max(0, min(len(ZONE_COLORS) - 1, zone_idx))
        r, g, b, _ = ZONE_COLORS[zone_idx]
    return QColor(r, g, b, alpha)


# ---------------------------------------------------------------------------
# Drawing canvas
# ---------------------------------------------------------------------------

_MAX_HISTORY = 50   # maximum number of undo steps kept


class SelectiveAlphaCanvas(QWidget):
    """Interactive drawing canvas for zone-based selective alpha editing.

    Displays a PIL image and lets the user paint up to NUM_ZONES coloured
    alpha-zone masks using multiple drawing tools.  Each zone can be
    independently assigned an alpha value; pressing "Apply" replaces the
    alpha channel of every painted pixel with its zone's alpha value.

    Public attributes accessed by SelectiveAlphaTool
    ─────────────────────────────────────────────────
    _tool         – current drawing tool name (str)
    _active_zone  – currently selected zone index (int)
    _zone_alphas  – per-zone alpha values (list[int], len=NUM_ZONES)
    _zone_visible – per-zone visibility flags (list[bool], len=NUM_ZONES)
    """

    # ── PyQt signals ─────────────────────────────────────────────────────
    mask_changed        = pyqtSignal(int)   # zone index whose mask was modified
    mask_edit_finished  = pyqtSignal(int)
    zone_alpha_changed  = pyqtSignal(int)
    zone_color_changed  = pyqtSignal(int)
    active_zone_changed = pyqtSignal(int)
    image_changed       = pyqtSignal()
    reference_restore_changed = pyqtSignal()
    history_alphas_restored = pyqtSignal()
    undo_available      = pyqtSignal(bool)  # whether Ctrl+Z is available
    redo_available      = pyqtSignal(bool)  # whether Ctrl+Y is available
    undo_count_changed  = pyqtSignal(int)   # number of steps on undo stack
    redo_count_changed  = pyqtSignal(int)   # number of steps on redo stack
    zoom_changed        = pyqtSignal(float) # emitted whenever the canvas zoom changes
    copy_requested      = pyqtSignal(int)   # context-menu: copy zone mask
    paste_requested     = pyqtSignal(int)   # context-menu: paste zone mask
    copy_all_requested          = pyqtSignal()      # context-menu: copy all zones
    paste_all_requested         = pyqtSignal()      # context-menu: paste all zones
    paste_from_alpha_requested  = pyqtSignal()      # context-menu: paste single zone from Alpha/RGBA tool
    paste_all_from_alpha_requested = pyqtSignal()   # context-menu: paste all zones from Alpha/RGBA tool
    cursor_moved        = pyqtSignal(int, int)  # image (x, y) when mouse moves over canvas (item 50)
    files_dropped       = pyqtSignal(list)
    edit_blocked        = pyqtSignal(str)

    _OVERLAY_ALPHA = 160  # zone colour overlay opacity (0–255) — class default

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(200, 200)
        self.setAcceptDrops(True)
        self.setAccessibleName("Alpha Painter image canvas")
        self.setAccessibleDescription(
            "Drop one image here or use Open Image. Choose a zone and paint, then save."
        )

        # ── image / masks ─────────────────────────────────────────────
        self._src_img: Optional[Image.Image] = None
        self._img_w: int = 0
        self._img_h: int = 0
        self._masks: list[np.ndarray] = [
            np.zeros((1, 1), dtype=np.uint8) for _ in range(NUM_ZONES)
        ]
        self._reference_restore_mask: np.ndarray | None = None
        self._reference_restore_brush_enabled = False
        self._reference_alpha_stroke = False
        self._soft_coverage_zones = [False] * NUM_ZONES
        self._src_qimage: Optional[QImage] = None   # source cached as QImage
        self._src_arr: Optional[np.ndarray] = None

        # ── zone display settings ─────────────────────────────────────
        self._zone_alphas:  list[int]  = [255] * NUM_ZONES
        self._zone_visible: list[bool] = [True] * NUM_ZONES
        self._zone_output_enabled: list[bool] = [True] * NUM_ZONES
        self._zone_priorities: list[int] = [
            NUM_ZONES - index for index in range(NUM_ZONES)
        ]
        self._zone_locked: list[bool] = [False] * NUM_ZONES
        # Per-zone colour override (r, g, b) – None → use ZONE_COLORS default
        self._zone_colors: list[Optional[tuple[int, int, int]]] = [None] * NUM_ZONES
        # Overlay opacity (0–255); instance variable so it can be changed at runtime
        self._overlay_alpha: int = self._OVERLAY_ALPHA

        # ── tool state ────────────────────────────────────────────────
        self._tool:         str  = "freehand"
        self._active_zone:  int  = 0
        self._brush_size:   int  = 10
        self._eraser_size:  int  = 10
        self._brush_stabilization: int = 0
        self._brush_hardness = 100
        self._brush_opacity = 100
        self._brush_flow = 100
        self._brush_spacing = 25
        self._brush_feather = 0
        self._brush_symmetry = "none"
        self._refine_radius = 12
        self._refine_threshold = 25
        self._autocorrect:        bool = False
        self._show_zero_alpha:    bool = True
        self._show_alpha_labels:  bool = False
        self._alpha_label_size: int = 10
        self._alpha_label_background: bool = False
        self._alpha_label_selected_only: bool = False
        self._paste_available:    bool = False
        self._paste_all_available: bool = False
        self._alpha_paste_available: bool = False

        # ── drawing state ─────────────────────────────────────────────
        self._drawing:        bool = False
        self._last_img_pt:    Optional[tuple[int, int]] = None
        self._drag_start_img: Optional[tuple[int, int]] = None
        self._poly_pts:       list[tuple[int, int]]     = []
        self._transform_start_mouse: Optional[tuple[float, float]] = None
        self._transform_orig_mask:   Optional[np.ndarray]          = None
        self._transform_center: Optional[tuple[float, float]] = None
        self._transform_modifiers = Qt.KeyboardModifier.NoModifier

        # ── zoom / pan ────────────────────────────────────────────────
        self._zoom:  float = 1.0
        self._fit_zoom_exceeded_limit = False
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._panning:          bool = False
        self._pan_start_mouse:  Optional[tuple[float, float]] = None
        self._pan_start_offset: Optional[tuple[float, float]] = None

        # ── rendering cache ───────────────────────────────────────────
        self._composite_dirty:  bool = True
        self._composite_qimage: Optional[QImage] = None
        self._composite_regions: list[tuple[int, int, int, int]] = []
        self._composite_mask_presence = [False] * NUM_ZONES
        self._composite_reference_presence = False
        self._composite_mask_counts = [0] * NUM_ZONES
        self._composite_reference_count = 0
        self._composite_generation = 0
        self._reference_preview_args = None
        self._reference_preview_region_args = None
        self._live_preview_error = False
        self._view_mode = "result"
        self._drag_preview:     Optional[QImage] = None  # line/rect/ellipse preview

        # ── cursor circle for brush size indicator ─────────────────────
        self._cursor_wx: float = -1.0
        self._cursor_wy: float = -1.0
        self._cursor_on_canvas: bool = False

        # Label geometry caches (computed in _rebuild_composite)
        self._zone_centroids:    list[Optional[tuple[int, int]]] = [None] * NUM_ZONES
        self._zone_label_points: list[list[tuple[int, int]]]     = [[] for _ in range(NUM_ZONES)]

        # ── undo / redo ───────────────────────────────────────────────
        # Alpha values are included only for edits that change them.
        self._undo_stack: list[tuple[list[np.ndarray], dict[int, int]]] = []
        self._redo_stack: list[tuple[list[np.ndarray], dict[int, int]]] = []

        # ── repaint throttle (item 86) ────────────────────────────────
        # Limit canvas redraws to ~30 fps during freehand/eraser strokes so
        # composite updates do not run on every mouse-move event.
        self._repaint_pending: bool = False
        self._repaint_timer = QTimer(self)
        self._repaint_timer.setInterval(33)   # ~30 fps
        self._repaint_timer.setSingleShot(False)
        self._repaint_timer.timeout.connect(self._flush_repaint)

        # ── opacity debounce (item 85) ────────────────────────────────
        # The overlay-opacity slider fires valueChanged on every pixel of
        # movement; each change triggers a full composite rebuild.  We apply
        # the new value only after a short idle period to avoid rebuilding on
        # every intermediate slider position.
        self._pending_overlay_alpha: Optional[int] = None
        self._opacity_debounce = QTimer(self)
        self._opacity_debounce.setInterval(50)
        self._opacity_debounce.setSingleShot(True)
        self._opacity_debounce.timeout.connect(self._apply_pending_opacity)

    # ── public setters ────────────────────────────────────────────────────

    def set_brush_size(self, v: int) -> None:
        self._brush_size = max(1, int(v))

    def set_eraser_size(self, v: int) -> None:
        self._eraser_size = max(1, int(v))

    def set_brush_stabilization(self, value: int) -> None:
        self._brush_stabilization = max(0, min(10, int(value)))

    def set_brush_symmetry(self, mode: str) -> None:
        if mode in ("none", "horizontal", "vertical", "both"):
            self._brush_symmetry = mode

    def set_brush_dynamics(self, *, hardness=None, opacity=None, flow=None,
                           spacing=None, feather=None) -> None:
        for name, value, low, high in (
            ("_brush_hardness", hardness, 0, 100),
            ("_brush_opacity", opacity, 0, 100),
            ("_brush_flow", flow, 1, 100),
            ("_brush_spacing", spacing, 1, 100),
            ("_brush_feather", feather, 0, 100),
        ):
            if value is not None:
                setattr(self, name, max(low, min(high, int(value))))

    def set_autocorrect(self, v: bool) -> None:
        self._autocorrect = bool(v)

    def set_show_zero_alpha(self, v: bool) -> None:
        self._show_zero_alpha = bool(v)
        self._composite_dirty = True
        self.update()

    def set_view_mode(self, mode: str) -> None:
        if mode in ("original", "result", "alpha", "split"):
            self._view_mode = mode
            self._composite_dirty = True
            self.update()

    def set_show_alpha_labels(self, v: bool) -> None:
        self._show_alpha_labels = bool(v)
        self._composite_dirty = True   # need to recompute label-point geometry
        self.update()

    def set_alpha_label_size(self, size: int) -> None:
        self._alpha_label_size = max(8, min(24, int(size)))
        self.update()

    def set_alpha_label_background(self, enabled: bool) -> None:
        self._alpha_label_background = bool(enabled)
        self.update()

    def set_alpha_label_selected_only(self, enabled: bool) -> None:
        self._alpha_label_selected_only = bool(enabled)
        self.update()

    def set_paste_available(self, v: bool) -> None:
        self._paste_available = bool(v)

    def set_paste_all_available(self, v: bool) -> None:
        self._paste_all_available = bool(v)

    def set_alpha_paste_available(self, v: bool) -> None:
        """Signal whether zones from the Alpha/RGBA Adjuster tool are ready to paste."""
        self._alpha_paste_available = bool(v)

    def _end_interrupted_gesture(self) -> None:
        drawing = self._drawing
        needs_update = drawing or bool(self._poly_pts)
        self._drawing = False
        self._last_img_pt = None
        self._drag_start_img = None
        self._drag_preview = None
        self._transform_start_mouse = None
        self._transform_orig_mask = None
        self._transform_center = None
        self._poly_pts.clear()
        if drawing:
            if self._reference_alpha_stroke:
                self.reference_restore_changed.emit()
            self._reference_alpha_stroke = False
            self._repaint_timer.stop()
            self._repaint_pending = False
            self.mask_edit_finished.emit(self._active_zone)
        if needs_update:
            self.update()

    def set_tool(self, key: str) -> None:
        if key != self._tool:
            self._end_interrupted_gesture()
        self._tool = key
        if key == "transform":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        elif key == "fill":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def set_active_zone(self, idx: int) -> None:
        if 0 <= idx < NUM_ZONES:
            changed = idx != self._active_zone
            if changed:
                self._end_interrupted_gesture()
            self._active_zone = idx
            if changed:
                self.active_zone_changed.emit(idx)
            if self._show_alpha_labels and self._alpha_label_selected_only:
                self.update()

    def get_active_zone(self) -> int:
        return self._active_zone

    def set_zone_alpha_label(self, idx: int, alpha: int) -> None:
        if 0 <= idx < NUM_ZONES:
            value = max(0, min(255, int(alpha)))
            if self._zone_alphas[idx] == value:
                return
            self._zone_alphas[idx] = value
            self._composite_dirty = True
            self.zone_alpha_changed.emit(idx)
            self.update()

    def set_zone_color(self, idx: int, r: int, g: int, b: int) -> None:
        if 0 <= idx < NUM_ZONES:
            self._zone_colors[idx] = (int(r), int(g), int(b))
            self._composite_dirty = True
            self.zone_color_changed.emit(idx)
            self.update()

    def get_zone_color(self, idx: int) -> tuple[int, int, int, int]:
        """Return *(r, g, b, 255)* for zone *idx* (override or palette default)."""
        if 0 <= idx < NUM_ZONES and self._zone_colors[idx] is not None:
            r, g, b = self._zone_colors[idx]
        else:
            zi = max(0, min(len(ZONE_COLORS) - 1, idx))
            r, g, b, _ = ZONE_COLORS[zi]
        return (int(r), int(g), int(b), 255)

    def set_zone_visible(self, idx: int, visible: bool) -> None:
        if 0 <= idx < NUM_ZONES:
            self._zone_visible[idx] = bool(visible)
            self._composite_dirty = True
            self.update()

    def set_zone_output_enabled(self, idx: int, enabled: bool) -> None:
        if 0 <= idx < NUM_ZONES:
            self._zone_output_enabled[idx] = bool(enabled)
            self._composite_dirty = True
            self.update()

    def set_zone_priority(self, idx: int, priority: int) -> None:
        if 0 <= idx < NUM_ZONES:
            self._zone_priorities[idx] = max(1, min(NUM_ZONES, int(priority)))
            self._composite_dirty = True
            self.update()

    def set_zone_locked(self, idx: int, locked: bool) -> None:
        if 0 <= idx < NUM_ZONES:
            if locked and idx == self._active_zone:
                self._end_interrupted_gesture()
            self._zone_locked[idx] = bool(locked)
            self._composite_dirty = True
            self.update()

    def is_zone_locked(self, idx: int) -> bool:
        return 0 <= idx < NUM_ZONES and self._zone_locked[idx]

    def set_overlay_alpha(self, value: int) -> None:
        """Set the zone colour overlay opacity — debounced (item 85).

        The label in the sidebar updates immediately, but the expensive
        composite rebuild is deferred until the slider is idle for ~50 ms.
        """
        v = max(0, min(255, int(value)))
        self._pending_overlay_alpha = v
        self._opacity_debounce.start()   # restarts the 50 ms countdown

    def _apply_pending_opacity(self) -> None:
        """Flush any pending overlay-opacity change after the debounce period."""
        if self._pending_overlay_alpha is None:
            return
        v = self._pending_overlay_alpha
        self._pending_overlay_alpha = None
        if v != self._overlay_alpha:
            self._overlay_alpha = v
            self._composite_dirty = True
            self.update()

    # ── repaint throttle helpers (item 86) ────────────────────────────────

    def _schedule_repaint(self) -> None:
        """Request a throttled repaint.  Redraws at most once per ~33 ms."""
        self._repaint_pending = True
        if not self._repaint_timer.isActive():
            self._repaint_timer.start()

    def _flush_repaint(self) -> None:
        """Timer callback — call update() if a repaint is pending, then stop."""
        if self._repaint_pending:
            self._repaint_pending = False
            self.update()
        else:
            self._repaint_timer.stop()

    # ── image management ──────────────────────────────────────────────────

    def has_image(self) -> bool:
        return self._src_img is not None

    def load_image(self, path: str) -> bool:
        """Load an image from *path*.  Returns True on success."""
        img: Optional[Image.Image] = None
        rgba: Optional[Image.Image] = None
        try:
            img = Image.open(path)
            img.load()
            rgba = img.convert("RGBA") if img.mode != "RGBA" else img
            if rgba is not img:
                img.close()
            new_arr = np.array(rgba, dtype=np.uint8).copy()
            src_qimage = _pil_to_qimage(rgba)
            new_masks = [
                np.zeros((rgba.height, rgba.width), dtype=np.uint8)
                for _ in range(NUM_ZONES)
            ]
            new_reference_mask = np.zeros((rgba.height, rgba.width), dtype=np.uint8)
        except MemoryError:
            if rgba is not None and rgba is not img:
                rgba.close()
            if img is not None:
                img.close()
            raise
        except Exception:
            if rgba is not None and rgba is not img:
                rgba.close()
            if img is not None:
                img.close()
            return False

        self.unload_image()
        self._src_img = rgba
        rgba = None
        self._src_arr = new_arr
        self._img_w, self._img_h = self._src_img.size
        self._masks = new_masks
        self._reference_restore_mask = new_reference_mask
        self._soft_coverage_zones = [False] * NUM_ZONES
        self._src_qimage = src_qimage
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._emit_undo_redo_state()
        self._composite_dirty = True
        self._poly_pts.clear()
        self._zoom_fit()
        self.update()
        self.image_changed.emit()
        return True

    def unload_image(self) -> None:
        if self._src_img is not None:
            self._src_img.close()
            self._src_img = None
        self._src_arr = None
        self._reference_restore_mask = None
        self._soft_coverage_zones = [False] * NUM_ZONES
        for i, mask in enumerate(self._masks):
            if mask is not None and hasattr(mask, "close"):
                mask.close()
            self._masks[i] = None
        self._src_qimage = None
        self._img_w = self._img_h = 0
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._emit_undo_redo_state()
        self._composite_dirty = True
        self._composite_qimage = None
        self._composite_regions.clear()
        self._drag_preview = None
        self._drawing = False
        self._last_img_pt = None
        self._drag_start_img = None
        self._transform_start_mouse = None
        self._transform_orig_mask = None
        self._panning = False
        self._pan_start_mouse = None
        self._pan_start_offset = None
        self._poly_pts.clear()
        self.update()
        self.image_changed.emit()

    def get_source_image(self) -> Optional[Image.Image]:
        return self._src_img

    # ── mask access ───────────────────────────────────────────────────────

    def get_mask_as_array(self, zone_idx: int) -> Optional[np.ndarray]:
        """Return a copy of zone *zone_idx*'s mask, or None if empty."""
        if not self.has_image() or not self._masks[zone_idx].any():
            return None
        return self._masks[zone_idx].copy()

    @staticmethod
    def _validate_mask(arr: np.ndarray) -> None:
        if (not isinstance(arr, np.ndarray) or arr.ndim != 2
                or not all(arr.shape) or arr.dtype.kind not in "buif"
                or not np.isfinite(arr).all()
                or np.any(arr < 0) or np.any(arr > 255)):
            raise ValueError("Expected a non-empty two-dimensional numeric mask.")

    def _prepare_mask(self, arr: np.ndarray, *, sizing: str = "stretch",
                      preserve_coverage: bool = False) -> np.ndarray:
        """Validate and detach a mask before committing any editing state."""
        self._validate_mask(arr)
        if sizing not in ("stretch", "fit", "fill", "center"):
            raise ValueError("Invalid mask paste sizing.")
        h, w = self._img_h, self._img_w
        if arr.shape == (h, w):
            return arr.astype(np.uint8)
        src_h, src_w = arr.shape
        if sizing == "center":
            scaled_w, scaled_h = src_w, src_h
        elif sizing == "stretch":
            scaled_w, scaled_h = w, h
        elif (w * src_h <= h * src_w) == (sizing == "fit"):
            scaled_w = w
            scaled_h = max(1, (src_h * w + (src_w - 1 if sizing == "fill" else 0)) // src_w)
        else:
            scaled_h = h
            scaled_w = max(1, (src_w * h + (src_h - 1 if sizing == "fill" else 0)) // src_h)
        if sizing == "fill":
            # Sample only the visible crop, not the potentially enormous scaled image.
            x = np.arange(w, dtype=np.int64) + (scaled_w - w) // 2
            y = np.arange(h, dtype=np.int64) + (scaled_h - h) // 2
            x = ((2 * x + 1) * src_w) // (2 * scaled_w)
            y = ((2 * y + 1) * src_h) // (2 * scaled_h)
            return arr[np.ix_(y, x)].astype(np.uint8)
        if sizing == "center":
            scaled = arr.astype(np.uint8)
        else:
            with Image.fromarray(arr.astype(np.uint8)) as src:
                with src.resize((scaled_w, scaled_h), Image.Resampling.NEAREST) as resized:
                    scaled = np.array(resized, dtype=np.uint8)
        if sizing == "stretch":
            return scaled
        result = np.zeros((h, w), dtype=np.uint8)
        copy_h, copy_w = min(h, scaled_h), min(w, scaled_w)
        src_y, src_x = (scaled_h - copy_h) // 2, (scaled_w - copy_w) // 2
        dst_y, dst_x = (h - copy_h) // 2, (w - copy_w) // 2
        result[dst_y:dst_y + copy_h, dst_x:dst_x + copy_w] = (
            scaled[src_y:src_y + copy_h, src_x:src_x + copy_w]
        )
        return result

    @staticmethod
    def _binary_compat_mask(mask: np.ndarray) -> np.ndarray:
        """Normalize version-1 saved masks to their historical binary meaning."""
        return np.where(mask == 255, 255, (mask > 0).astype(np.uint8)).astype(np.uint8)

    def set_mask_from_array(self, zone_idx: int, arr: np.ndarray, *,
                            sizing: str = "stretch",
                            preserve_coverage: bool = False) -> bool:
        if (not self.has_image() or not 0 <= zone_idx < NUM_ZONES
                or self._zone_locked[zone_idx]):
            return False
        try:
            mask = self._prepare_mask(
                arr, sizing=sizing, preserve_coverage=preserve_coverage
            )
        except (ValueError, TypeError):
            return False
        self._commit_prepared_mask(
            zone_idx, mask, soft_coverage=preserve_coverage
        )
        return True

    def duplicate_zone(self, source_idx: int, destination_idx: int) -> bool:
        if (
            not self.has_image()
            or not 0 <= source_idx < NUM_ZONES
            or not 0 <= destination_idx < NUM_ZONES
            or source_idx == destination_idx
            or self._zone_locked[source_idx]
            or self._zone_locked[destination_idx]
            or not self._masks[source_idx].any()
            or self._masks[destination_idx].any()
        ):
            return False
        self._push_history(alpha_zones=(destination_idx,))
        self._masks[destination_idx] = self._masks[source_idx].copy()
        self._soft_coverage_zones[destination_idx] = self._soft_coverage_zones[source_idx]
        self._zone_alphas[destination_idx] = self._zone_alphas[source_idx]
        self._composite_dirty = True
        self.zone_alpha_changed.emit(destination_idx)
        self.mask_changed.emit(destination_idx)
        self.update()
        return True

    def _commit_prepared_mask(self, zone_idx: int, mask: np.ndarray, *,
                              soft_coverage: bool = False) -> None:
        snapshot = self._history_snapshot()
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > _MAX_HISTORY:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._masks[zone_idx] = mask
        self._soft_coverage_zones[zone_idx] = bool(soft_coverage)
        self._composite_dirty = True
        self._emit_undo_redo_state()
        self.mask_changed.emit(zone_idx)
        self.update()

    def get_masks_as_bool(self) -> list[np.ndarray]:
        return [m.astype(bool) for m in self._masks]

    def get_masks_for_output(self) -> list[np.ndarray]:
        """Return soft coverage where authored, otherwise legacy binary masks."""
        return [
            m.copy() if self._soft_coverage_zones[index] else m.astype(bool)
            for index, m in enumerate(self._masks)
        ]

    def get_all_masks(self) -> list[np.ndarray]:
        """Return a snapshot of all masks as a list of array copies."""
        return [m.copy() for m in self._masks]

    def set_all_masks(self, snapshot: list[np.ndarray], *, alpha_zones=(),
                      sizing: str = "stretch",
                      preserve_coverage: bool = False) -> bool:
        """Restore all masks from a *snapshot* produced by get_all_masks().

        Different-sized masks are stretched by default; paste callers may choose
        another sizing mode. Resizing uses nearest-neighbour sampling.
        """
        if (not self.has_image() or not isinstance(snapshot, (list, tuple))
                or not 0 < len(snapshot) <= NUM_ZONES):
            return False
        h, w = self._img_h, self._img_w
        try:
            masks = []
            soft_flags = []
            for index, mask in enumerate(snapshot):
                if self._zone_locked[index]:
                    masks.append(self._masks[index].copy())
                    soft_flags.append(self._soft_coverage_zones[index])
                else:
                    masks.append(
                        np.zeros((h, w), dtype=np.uint8) if mask is None
                        else self._prepare_mask(
                            mask, sizing=sizing,
                            preserve_coverage=preserve_coverage,
                        )
                    )
                    soft_flags.append(
                        preserve_coverage[index] if isinstance(preserve_coverage, (list, tuple))
                        else bool(preserve_coverage)
                    )
            masks.extend(np.zeros((h, w), dtype=np.uint8)
                         for _ in range(NUM_ZONES - len(masks)))
        except (ValueError, TypeError):
            return False
        self._push_history(alpha_zones)
        self._masks = masks
        self._soft_coverage_zones = soft_flags + [False] * (
            NUM_ZONES - len(soft_flags)
        )
        self._composite_dirty = True
        for i in range(NUM_ZONES):
            self.mask_changed.emit(i)
        self.update()
        return True

    def populate_zones_from_detection(self, zones: list, *, undo_alphas=False, sizing: str = "stretch") -> bool:
        """Fill zone masks from *zones* = [(alpha_val, bool_mask), ...]."""
        zones = zones[:NUM_ZONES]
        return self.set_all_masks(
            [mask for _, mask in zones],
            alpha_zones=range(len(zones)) if undo_alphas else (),
            sizing=sizing,
        )

    # ── undo / redo ───────────────────────────────────────────────────────

    def _history_snapshot(self, alpha_zones=(), include_reference=False):
        return ([m.copy() for m in self._masks],
                {i: self._zone_alphas[i] for i in alpha_zones},
                list(self._soft_coverage_zones),
                None if not include_reference or self._reference_restore_mask is None
                else self._reference_restore_mask.copy())

    def _push_history(self, alpha_zones=(), include_reference=False) -> None:
        """Snapshot current masks and any alpha values changed by the edit."""
        self._undo_stack.append(self._history_snapshot(
            alpha_zones, include_reference=include_reference
        ))
        if len(self._undo_stack) > _MAX_HISTORY:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._emit_undo_redo_state()

    def _emit_undo_redo_state(self) -> None:
        self.undo_available.emit(bool(self._undo_stack))
        self.redo_available.emit(bool(self._redo_stack))
        self.undo_count_changed.emit(len(self._undo_stack))
        self.redo_count_changed.emit(len(self._redo_stack))

    def _restore_history(self, source, destination) -> None:
        if not source:
            return
        snapshot, alphas, soft_coverage, reference_restore_mask = source.pop()
        destination.append(self._history_snapshot(
            alphas, include_reference=reference_restore_mask is not None
        ))
        for i, m in enumerate(snapshot):
            self._masks[i] = m.copy()
        self._soft_coverage_zones = list(soft_coverage)
        if reference_restore_mask is not None:
            self._reference_restore_mask = reference_restore_mask.copy()
            self.reference_restore_changed.emit()
        for i, alpha in alphas.items():
            self.set_zone_alpha_label(i, alpha)
        self._composite_dirty = True
        self._emit_undo_redo_state()
        for i in range(NUM_ZONES):
            self.mask_changed.emit(i)
        if alphas:
            self.history_alphas_restored.emit()
        self.update()

    def undo_mask(self) -> None:
        self._restore_history(self._undo_stack, self._redo_stack)

    def redo_mask(self) -> None:
        self._restore_history(self._redo_stack, self._undo_stack)

    # ── zone mask operations ──────────────────────────────────────────────

    def clear_mask(self, zone_idx: int) -> None:
        if (not self.has_image() or not 0 <= zone_idx < NUM_ZONES
                or self._zone_locked[zone_idx] or not self._masks[zone_idx].any()):
            return
        self._push_history()
        self._masks[zone_idx].fill(0)
        self._soft_coverage_zones[zone_idx] = False
        self._composite_dirty = True
        self.mask_changed.emit(zone_idx)
        self.update()

    def clear_all_masks(self) -> None:
        if (not self.has_image() or not any(
                mask.any() and not self._zone_locked[index]
                for index, mask in enumerate(self._masks))):
            return
        self._push_history()
        for i in range(NUM_ZONES):
            if not self._zone_locked[i]:
                self._masks[i].fill(0)
                self._soft_coverage_zones[i] = False
        self._composite_dirty = True
        for i in range(NUM_ZONES):
            self.mask_changed.emit(i)
        self.update()

    # ── zoom / pan ────────────────────────────────────────────────────────

    def _zoom_fit(self) -> None:
        """Fit and centre the image within the current widget dimensions."""
        if not self.has_image() or self.width() <= 0 or self.height() <= 0:
            self._zoom  = 1.0
            self._fit_zoom_exceeded_limit = False
            self._pan_x = self._pan_y = 0.0
            self.zoom_changed.emit(self._zoom)
            return
        scale_x = self.width()  / self._img_w
        scale_y = self.height() / self._img_h
        fit_zoom = min(scale_x, scale_y) * 0.97
        self._fit_zoom_exceeded_limit = fit_zoom > 32.0
        self._zoom  = min(fit_zoom, 32.0)
        self._pan_x = (self.width()  - self._img_w * self._zoom) / 2.0
        self._pan_y = (self.height() - self._img_h * self._zoom) / 2.0
        self.zoom_changed.emit(self._zoom)

    def zoom_by(self, factor: float) -> None:
        cx, cy   = self.width() / 2.0, self.height() / 2.0
        new_zoom = max(0.05, min(32.0, self._zoom * factor))
        self._pan_x = cx - (cx - self._pan_x) * (new_zoom / self._zoom)
        self._pan_y = cy - (cy - self._pan_y) * (new_zoom / self._zoom)
        self._zoom  = new_zoom
        self._fit_zoom_exceeded_limit = False
        self.zoom_changed.emit(self._zoom)
        self.update()

    def zoom_reset(self) -> None:
        self._zoom_fit()
        self.update()

    def center_on_zone(self, zone_idx: int) -> None:
        """Pan the canvas to center on zone *zone_idx*'s centroid (item 49).

        Does nothing if the zone has no painted pixels (centroid is None).
        """
        c = self._zone_centroids[zone_idx]
        if c is None:
            return
        ix, iy = c
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        self._pan_x = cx - ix * self._zoom
        self._pan_y = cy - iy * self._zoom
        self.update()

    # ── coordinate helpers ────────────────────────────────────────────────

    def _w2i(self, wx: float, wy: float) -> tuple[float, float]:
        """Widget coordinates → image coordinates (float)."""
        return (wx - self._pan_x) / self._zoom, (wy - self._pan_y) / self._zoom

    def _clamp_img(self, ix: float, iy: float) -> tuple[int, int]:
        """Clamp float image coordinates to valid integer pixel indices."""
        return (
            max(0, min(self._img_w - 1, math.floor(ix))),
            max(0, min(self._img_h - 1, math.floor(iy))),
        )

    # ── rendering ─────────────────────────────────────────────────────────

    def _compose_region(self, box: tuple[int, int, int, int]) -> QImage:
        """Render an image-space rectangle using the same operations as export."""
        x0, y0, x1, y1 = box
        full = box == (0, 0, self._img_w, self._img_h)
        source = self._src_img if full else self._src_img.crop(box)
        try:
            masks = [
                (region if self._soft_coverage_zones[index] else region.astype(bool))
                if region.any() else None
                for index, mask in enumerate(self._masks)
                for region in (mask[y0:y1, x0:x1],)
            ]
            callback = (self._reference_preview_args if full
                        else self._reference_preview_region_args)
            reference = callback(masks) if full and callback else (
                callback(masks, box) if callback else {}
            )
            with apply_selective_alpha(
                source, masks, self._zone_alphas,
                self._zone_output_enabled, self._zone_priorities, **reference,
            ) as result:
                if self._view_mode == "original":
                    composite = _pil_to_qimage(source)
                elif self._view_mode == "alpha":
                    with result.getchannel("A") as channel:
                        composite = _pil_to_qimage(channel)
                else:
                    composite = _pil_to_qimage(result)
            if full:
                self._live_preview_error = False
        except Exception:
            if not full:
                raise
            logger.exception("Could not render live alpha preview")
            composite = _pil_to_qimage(source)
            self._live_preview_error = True
        finally:
            if not full:
                source.close()

        painter = QPainter(composite)
        if self._view_mode == "split":
            painter.setClipRect(0, 0, max(0, self._img_w // 2 - x0), y1 - y0)
            painter.drawImage(-x0, -y0, self._src_qimage)
            painter.setClipping(False)
            split = max(0, self._img_w // 2 - x0)
            painter.setClipRect(split, 0, max(0, x1 - x0 - split), y1 - y0)
        for i in range(NUM_ZONES):
            if self._view_mode in ("original", "alpha"):
                break
            if not self._zone_visible[i]:
                continue
            if not self._show_zero_alpha and self._zone_alphas[i] == 0:
                continue
            mask = self._masks[i][y0:y1, x0:x1]
            if not (mask.any() if full else self._composite_mask_presence[i]):
                continue
            r, g, b, _ = self.get_zone_color(i)
            values = mask.astype(np.uint8, copy=False)
            if self._soft_coverage_zones[i]:
                strength = np.where(values == 1, 255, values).astype(np.float32)
            else:
                strength = (values > 0).astype(np.float32) * 255.0
            where = strength > 0
            overlay = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
            overlay[where, :3] = (r, g, b)
            overlay[where, 3] = np.rint(
                strength[where] * self._overlay_alpha / 255.0
            ).astype(np.uint8)
            painter.drawImage(0, 0, _np_to_qimage(overlay))

        if (self._view_mode not in ("original", "alpha")
                and self._reference_restore_brush_enabled
                and self._reference_restore_mask is not None
                and (self._reference_restore_mask.any() if full
                     else self._composite_reference_presence)):
            reference_coverage = self._reference_restore_mask[y0:y1, x0:x1]
            where = reference_coverage > 0
            overlay = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
            overlay[where, :3] = (40, 230, 210)
            overlay[where, 3] = np.rint(
                0.35 * reference_coverage[where]
            ).astype(np.uint8)
            painter.drawImage(0, 0, _np_to_qimage(overlay))
        painter.end()
        return composite

    def _rebuild_composite(self) -> QImage:
        """Compose source image + visible zone overlays into a QImage."""
        if not self.has_image():
            qi = QImage(max(1, self.width()), max(1, self.height()),
                        QImage.Format.Format_RGBA8888)
            qi.fill(Qt.GlobalColor.black)
            return qi

        composite = self._compose_region((0, 0, self._img_w, self._img_h))
        # Presence changes affect Qt's full-image overlay result. Keep exact
        # counts so stroke updates only need to examine their modified dabs.
        self._composite_mask_counts = [int(np.count_nonzero(mask)) for mask in self._masks]
        self._composite_mask_presence = [count > 0 for count in self._composite_mask_counts]
        self._composite_reference_count = (
            int(np.count_nonzero(self._reference_restore_mask))
            if self._reference_restore_mask is not None else 0
        )
        self._composite_reference_presence = self._composite_reference_count > 0
        self._composite_generation += 1

        # Recompute label-point geometry (used by _draw_alpha_labels)
        self._zone_centroids    = [None] * NUM_ZONES
        self._zone_label_points = [[] for _ in range(NUM_ZONES)]
        if self._show_alpha_labels:
            total_px = self._img_w * self._img_h
            # Use a consistent stride so all zones get similar label density
            label_stride = max(16, min(self._img_w, self._img_h) // 8)
            half = label_stride // 2
            for i in range(NUM_ZONES):
                mask = self._masks[i]
                if not mask.any():
                    continue
                ys, xs = np.where(mask)
                self._zone_centroids[i] = (int(xs.mean()), int(ys.mean()))
                # Sparse grid at uniform stride; cap at 40 to stay fast
                pts: list[tuple[int, int]] = []
                for sy in range(half, self._img_h, label_stride):
                    for sx in range(half, self._img_w, label_stride):
                        if mask[sy, sx]:
                            pts.append((sx, sy))
                self._zone_label_points[i] = pts[:40]

        return composite

    def _mark_stroke_region(self, start: tuple[int, int],
                            end: tuple[int, int], radius: int, *,
                            zone_deltas: dict[int, int], reference_delta: int,
                            generation: int | None) -> None:
        """Queue conservative dab bounds, or retain an existing full invalidation."""
        if (self._composite_dirty or self._composite_qimage is None
                or self._live_preview_error or self._show_alpha_labels
                or (self._reference_preview_args is not None
                    and self._reference_preview_region_args is None)
                or generation != self._composite_generation):
            self._composite_dirty = True
            return
        for index, delta in zone_deltas.items():
            self._composite_mask_counts[index] += delta
        self._composite_reference_count += reference_delta
        size = self._img_w * self._img_h
        if (any(not 0 <= self._composite_mask_counts[i] <= size
                or (self._composite_mask_counts[i] > 0) != self._composite_mask_presence[i]
                for i in zone_deltas)
                or not 0 <= self._composite_reference_count <= size
                or (self._composite_reference_count > 0)
                != self._composite_reference_presence):
            self._composite_dirty = True
            return
        extent = math.ceil(max(radius * self._brush_hardness / 100.0 + 1.0,
                               radius + self._brush_feather))
        points = [(start, end)]
        if self._brush_symmetry in ("vertical", "both"):
            points.append(tuple((x, self._img_h - 1 - y) for x, y in (start, end)))
        for (x0, y0), (x1, y1) in points:
            # Qt's RGBA SourceOver rounding can depend on the raster span's
            # horizontal alignment. Full-width strips preserve full-render bytes.
            self._composite_regions.append((
                0,
                max(0, min(y0, y1) - extent),
                self._img_w,
                min(self._img_h, max(y0, y1) + extent + 1),
            ))
        merged = []
        for _, top, _, bottom in sorted(self._composite_regions, key=lambda r: r[1]):
            if merged and top <= merged[-1][3]:
                previous = merged[-1]
                merged[-1] = (0, previous[1], self._img_w, max(bottom, previous[3]))
            else:
                merged.append((0, top, self._img_w, bottom))
        self._composite_regions = merged
        area = sum((x1 - x0) * (y1 - y0)
                   for x0, y0, x1, y1 in self._composite_regions)
        if len(self._composite_regions) > 32 or area > self._img_w * self._img_h // 2:
            self._composite_dirty = True

    def _refresh_composite(self) -> None:
        if not self._composite_dirty and self._composite_qimage is not None:
            try:
                for x0, y0, x1, y1 in self._composite_regions:
                    patch = self._compose_region((x0, y0, x1, y1))
                    # Copy raw RGBA bytes: SourceOver would retain stale transparent pixels.
                    dst_bits = self._composite_qimage.bits()
                    dst_bits.setsize(self._composite_qimage.sizeInBytes())
                    dst = np.frombuffer(dst_bits, dtype=np.uint8).reshape(
                        self._img_h, self._composite_qimage.bytesPerLine())
                    src_bits = patch.constBits()
                    src_bits.setsize(patch.sizeInBytes())
                    src = np.frombuffer(src_bits, dtype=np.uint8).reshape(
                        y1 - y0, patch.bytesPerLine())
                    dst[y0:y1, x0 * 4:x1 * 4] = src[:, :(x1 - x0) * 4]
            except Exception:
                logger.exception("Could not update live alpha preview incrementally")
                self._composite_dirty = True
        if self._composite_dirty or self._composite_qimage is None:
            self._composite_qimage = self._rebuild_composite()
            self._composite_dirty = False
        self._composite_regions.clear()
        self._composite_generation += 1

    def _draw_alpha_labels(self, painter: QPainter) -> None:
        """Draw alpha-value text over each visible zone (in widget space).
        
        Labels use white text with either a black outline or a solid background.
        """
        if not self._show_alpha_labels:
            return
        z, px, py = self._zoom, self._pan_x, self._pan_y
        # Point sizes stay bounded at extreme zooms and never undercut UI scaling.
        ui_fonts = (self.font(), QApplication.font())
        device = painter.device()

        def point_size(font):
            if font.pointSizeF() > 0:
                return math.ceil(font.pointSizeF())
            return math.ceil(max(0, font.pixelSize()) * 72 / max(1, device.logicalDpiY()))

        ui_min = max(8, *(point_size(font) for font in ui_fonts))
        min_height = max(QFontMetrics(font, device).height() for font in ui_fonts)
        while QFontMetrics(QFont("Arial", ui_min, QFont.Weight.Bold), device).height() < min_height:
            ui_min += 1
        scale = max(0.5, min(1.6, z))
        size = max(ui_min, min(32, int(self._alpha_label_size * scale)))
        big_size = max(ui_min, 10, min(32, int(self._alpha_label_size * 1.4 * scale)))
        font = QFont("Arial", size, QFont.Weight.Bold)
        big_font = QFont("Arial", big_size, QFont.Weight.Bold)
        outline_color = QColor(0, 0, 0, 200)
        text_color = QColor(255, 255, 255, 230)
        _offsets = ((-1, 0), (1, 0), (0, -1), (0, 1))

        def _draw_labeled(f, wx, wy, text):
            painter.setFont(f)
            if self._alpha_label_background:
                bounds = painter.fontMetrics().boundingRect(text)
                bounds.translate(round(wx), round(wy))
                painter.fillRect(bounds.adjusted(-2, -1, 2, 1), QColor(0, 0, 0))
            painter.setPen(outline_color)
            for ox, oy in _offsets:
                painter.drawText(QPointF(wx + ox, wy + oy), text)
            painter.setPen(text_color)
            painter.drawText(QPointF(wx, wy), text)

        for i in range(NUM_ZONES):
            if (not self._zone_visible[i]
                    or (self._alpha_label_selected_only and i != self._active_zone)):
                continue
            text = str(self._zone_alphas[i])

            # Grid-point labels (small) at pre-computed sparse positions
            for ix, iy in self._zone_label_points[i]:
                wx, wy = ix * z + px, iy * z + py
                _draw_labeled(font, wx, wy, text)

            # Centroid label (larger, one per zone)
            c = self._zone_centroids[i]
            if c is not None:
                wx, wy = c[0] * z + px, c[1] * z + py
                _draw_labeled(big_font, wx, wy, text)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(40, 40, 40))

        if not self.has_image():
            painter.setPen(QColor(225, 225, 225))
            painter.drawText(
                self.rect().adjusted(20, 20, -20, -20),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Drop one image here or choose Open Image\n\n"
                "Choose a zone and paint its alpha, then Save.\n\n"
                "Ctrl+O: open  ·  Ctrl+S: save",
            )
            return

        if self._composite_dirty or self._composite_qimage is None or self._composite_regions:
            self._refresh_composite()

        dest = QRectF(
            self._pan_x, self._pan_y,
            self._img_w * self._zoom, self._img_h * self._zoom,
        )
        checker_size = 12
        checker_bounds = dest.toAlignedRect().intersected(self.rect())
        light = QColor(205, 205, 205)
        dark = QColor(145, 145, 145)
        left = checker_bounds.left() - (checker_bounds.left() % checker_size)
        top = checker_bounds.top() - (checker_bounds.top() % checker_size)
        for y in range(top, checker_bounds.bottom() + 1, checker_size):
            for x in range(left, checker_bounds.right() + 1, checker_size):
                color = light if ((x // checker_size) + (y // checker_size)) % 2 == 0 else dark
                painter.fillRect(
                    QRectF(x, y, checker_size, checker_size).toAlignedRect()
                    .intersected(checker_bounds),
                    color,
                )
        painter.drawImage(dest, self._composite_qimage)
        if self._live_preview_error:
            painter.fillRect(QRectF(0, self.height() - 28, self.width(), 28),
                             QColor(100, 0, 0, 230))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(
                self.rect().adjusted(6, self.height() - 28, -6, 0),
                Qt.AlignmentFlag.AlignVCenter,
                "Live alpha preview unavailable; displayed image is original.",
            )

        # Drag-tool preview (line / rect / ellipse while mouse held)
        if self._drag_preview is not None and self._drawing:
            painter.drawImage(dest, self._drag_preview)

        # In-progress polygon outline
        if self._tool == "polygon" and self._poly_pts:
            self._paint_polygon_preview(painter)

        # Alpha-value labels
        if self._view_mode in ("result", "split"):
            if self._view_mode == "split":
                painter.save()
                painter.setClipRect(QRectF(
                    self._pan_x + (self._img_w // 2) * self._zoom,
                    self._pan_y, (self._img_w - self._img_w // 2) * self._zoom,
                    self._img_h * self._zoom,
                ))
            self._draw_alpha_labels(painter)
            if self._view_mode == "split":
                painter.restore()

        # Brush, eraser and restore size cursor ring
        self._draw_cursor_ring(painter)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        urls = event.mimeData().urls()
        if urls:
            self.files_dropped.emit([url.toLocalFile() for url in urls])
            event.acceptProposedAction()

    def _draw_cursor_ring(self, painter: QPainter) -> None:
        """Draw a circle at the cursor position showing the current brush radius."""
        if not self._cursor_on_canvas or not self.has_image():
            return
        if self._tool not in ("freehand", "eraser", "restore"):
            return
        is_erase = self._tool == "eraser"
        radius_px = (self._eraser_size if is_erase else self._brush_size) * self._zoom
        cx, cy = self._cursor_wx, self._cursor_wy
        # Outer ring: contrasting outline so it's visible on any background
        pen_out = QPen(QColor(0, 0, 0, 140), 2.0)
        pen_in  = QPen(QColor(255, 255, 255, 200), 1.0)
        pen_out.setStyle(Qt.PenStyle.SolidLine)
        pen_in.setStyle(Qt.PenStyle.SolidLine)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Draw dark outer ring then white inner ring for contrast
        painter.setPen(pen_out)
        painter.drawEllipse(QPointF(cx, cy), radius_px + 1, radius_px + 1)
        painter.setPen(pen_in)
        painter.drawEllipse(QPointF(cx, cy), radius_px, radius_px)

    def _paint_polygon_preview(self, painter: QPainter) -> None:
        z, px, py = self._zoom, self._pan_x, self._pan_y
        pen = QPen(QColor(255, 220, 0, 220), max(1.0, z))
        painter.setPen(pen)
        pts_w = [QPointF(ix * z + px, iy * z + py) for ix, iy in self._poly_pts]
        for j in range(len(pts_w) - 1):
            painter.drawLine(pts_w[j], pts_w[j + 1])
        for p in pts_w:
            painter.drawEllipse(p, 3.0, 3.0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        # Re-fit on first proper resize (widget area was 0×0 at load_image time).
        if self.has_image() and self._zoom <= 1.0 and self._pan_x == 0.0:
            self._zoom_fit()
        super().resizeEvent(event)

    # ── input events ──────────────────────────────────────────────────────

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta    = event.angleDelta().y()
            factor   = 1.15 if delta > 0 else (1.0 / 1.15)
            mx, my   = event.position().x(), event.position().y()
            new_zoom = max(0.05, min(32.0, self._zoom * factor))
            self._pan_x = mx - (mx - self._pan_x) * (new_zoom / self._zoom)
            self._pan_y = my - (my - self._pan_y) * (new_zoom / self._zoom)
            self._zoom  = new_zoom
            self._fit_zoom_exceeded_limit = False
            self.zoom_changed.emit(self._zoom)
            self.update()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos  = event.position()
        wx, wy = pos.x(), pos.y()
        btn  = event.button()
        mods = event.modifiers()

        # Middle-mouse or Alt+Left → start pan
        if btn == Qt.MouseButton.MiddleButton or (
                btn == Qt.MouseButton.LeftButton
                and (mods & Qt.KeyboardModifier.AltModifier)):
            self._panning          = True
            self._pan_start_mouse  = (wx, wy)
            self._pan_start_offset = (self._pan_x, self._pan_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if btn != Qt.MouseButton.LeftButton:
            return
        if not self.has_image():
            self.edit_blocked.emit("Open an image before painting.")
            return
        if self._tool == "restore":
            if (all(self._zone_locked)
                    and not (self._reference_restore_brush_enabled
                             and getattr(self, "_reference_alpha_available", False))):
                self.edit_blocked.emit(
                    "All zones are protected from editing. Disable protection in advanced zone options."
                )
                return
        elif self._zone_locked[self._active_zone]:
            self.edit_blocked.emit(
                "Active zone is protected from editing. Disable protection in advanced zone options."
            )
            return

        self._reference_alpha_stroke = False
        ix, iy       = self._w2i(wx, wy)
        if not (0 <= ix < self._img_w and 0 <= iy < self._img_h):
            return
        img_x, img_y = self._clamp_img(ix, iy)
        mask = self._masks[self._active_zone]

        if self._tool == "polygon":
            self._poly_pts.append((img_x, img_y))
            self.update()
            return

        if self._tool in ("line", "rect", "ellipse", "linear_gradient",
                          "radial_gradient"):
            self._drawing        = True
            self._drag_start_img = (img_x, img_y)
            self._drag_preview   = None
            return

        if self._tool == "transform":
            if not mask.any():
                self.edit_blocked.emit("The active zone has no painted coverage to move.")
                return
            self._drawing = True
            self._push_history()
            self._transform_start_mouse = (wx, wy)
            self._transform_orig_mask   = mask.copy()
            self._transform_modifiers = mods
            ys, xs = np.nonzero(mask)
            self._transform_center = (
                (float(xs.mean()), float(ys.mean())) if xs.size else None
            )
            return

        # freehand / eraser / fill
        if self._tool != "fill":
            self._push_history(
                include_reference=(
                    self._tool == "restore"
                    and self._reference_restore_brush_enabled
                    and getattr(self, "_reference_alpha_available", False)
                )
            )
        self._drawing = True
        is_erase = self._tool == "eraser"
        generation = (self._composite_generation
                      if (not self._composite_dirty and self._composite_qimage is not None
                          and mask is self._masks[self._active_zone])
                      else None)
        zone_deltas = {}
        reference_delta = 0

        if self._tool == "fill":
            if not self._do_fill(mask, img_x, img_y):
                self._drawing = False
                return
            if self._autocorrect:
                self._do_autocorrect(mask)
        elif self._tool == "restore":
            if (self._reference_restore_brush_enabled
                    and getattr(self, "_reference_alpha_available", False)
                    and self._reference_restore_mask is not None):
                reference_delta = self._stamp_brush(
                    self._reference_restore_mask, img_x, img_y,
                    self._brush_size, erase=False, track_presence=generation is not None,
                )
                self._reference_alpha_stroke = True
            else:
                for index, zone_mask in enumerate(self._masks):
                    if self._zone_locked[index]:
                        continue
                    empty = (generation is not None and not self._composite_dirty
                             and generation == self._composite_generation
                             and self._composite_mask_counts[index] == 0)
                    if not self._soft_coverage_zones[index]:
                        if not empty:
                            zone_mask[:] = np.where(zone_mask > 0, 255, 0).astype(np.uint8)
                        self._soft_coverage_zones[index] = True
                    if not empty:
                        zone_deltas[index] = self._stamp_brush(
                            zone_mask, img_x, img_y, self._brush_size, erase=True,
                            track_presence=generation is not None,
                        )
                    self.mask_changed.emit(index)
            self._last_img_pt = (img_x, img_y)
        else:
            if not self._soft_coverage_zones[self._active_zone]:
                mask[:] = np.where(mask > 0, 255, 0).astype(np.uint8)
                self._soft_coverage_zones[self._active_zone] = True
            zone_deltas[self._active_zone] = self._stamp_brush(
                mask, img_x, img_y,
                self._eraser_size if is_erase else self._brush_size,
                erase=is_erase, track_presence=generation is not None,
            )
            self._last_img_pt = (img_x, img_y)

        if self._tool in ("freehand", "eraser", "restore"):
            self._mark_stroke_region(
                (img_x, img_y), (img_x, img_y),
                self._eraser_size if is_erase else self._brush_size,
                zone_deltas=zone_deltas, reference_delta=reference_delta,
                generation=generation,
            )
        else:
            self._composite_dirty = True
        self.mask_changed.emit(self._active_zone)
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos  = event.position()
        wx, wy = pos.x(), pos.y()

        # Always track cursor position for the brush-size indicator circle
        self._cursor_wx = wx
        self._cursor_wy = wy
        self._cursor_on_canvas = True

        # Emit image-space coordinates for the info panel (item 50)
        if self.has_image():
            ix, iy = self._w2i(wx, wy)
            ix = max(0, min(int(ix), self._img_w - 1))
            iy = max(0, min(int(iy), self._img_h - 1))
            self.cursor_moved.emit(ix, iy)

        if self._panning and self._pan_start_mouse is not None:
            dx = wx - self._pan_start_mouse[0]
            dy = wy - self._pan_start_mouse[1]
            self._pan_x = self._pan_start_offset[0] + dx
            self._pan_y = self._pan_start_offset[1] + dy
            self.update()
            return

        if not self._drawing or not self.has_image():
            self.update()  # redraw cursor ring even when not drawing
            return

        ix, iy       = self._w2i(wx, wy)
        img_x, img_y = self._clamp_img(ix, iy)
        mask = self._masks[self._active_zone]

        if self._tool in ("freehand", "eraser", "restore"):
            is_erase = self._tool == "eraser"
            sz = self._eraser_size if is_erase else self._brush_size
            start = self._last_img_pt
            generation = (self._composite_generation
                          if not self._composite_dirty and self._composite_qimage is not None
                          else None)
            zone_deltas = {}
            reference_delta = 0
            if self._last_img_pt is not None and self._brush_stabilization:
                blend = 1.0 / (self._brush_stabilization + 1.0)
                img_x = round(self._last_img_pt[0] + (img_x - self._last_img_pt[0]) * blend)
                img_y = round(self._last_img_pt[1] + (img_y - self._last_img_pt[1]) * blend)
            if self._last_img_pt is not None:
                if self._tool == "restore":
                    if (self._reference_restore_brush_enabled
                            and getattr(self, "_reference_alpha_available", False)
                            and self._reference_restore_mask is not None):
                        reference_delta = self._paint_dynamic_line(
                            self._reference_restore_mask,
                            self._last_img_pt[0], self._last_img_pt[1],
                            img_x, img_y, self._brush_size,
                            track_presence=generation is not None,
                        )
                        self._reference_alpha_stroke = True
                    else:
                        for index, zone_mask in enumerate(self._masks):
                            if not self._zone_locked[index]:
                                empty = (generation is not None and not self._composite_dirty
                                         and generation == self._composite_generation
                                         and self._composite_mask_counts[index] == 0)
                                if not empty:
                                    zone_deltas[index] = self._paint_dynamic_line(
                                        zone_mask, self._last_img_pt[0],
                                        self._last_img_pt[1], img_x, img_y,
                                        self._brush_size, erase=True,
                                        track_presence=generation is not None,
                                    )
                                self.mask_changed.emit(index)
                else:
                    zone_deltas[self._active_zone] = self._paint_dynamic_line(
                        mask, self._last_img_pt[0], self._last_img_pt[1],
                        img_x, img_y, sz, erase=is_erase,
                        track_presence=generation is not None,
                    )
            self._last_img_pt     = (img_x, img_y)
            self._mark_stroke_region(
                start or (img_x, img_y), (img_x, img_y), sz,
                zone_deltas=zone_deltas, reference_delta=reference_delta,
                generation=generation,
            )
            self.mask_changed.emit(self._active_zone)
            self._schedule_repaint()   # throttled to ~30 fps (item 86)

        elif self._tool in ("line", "rect", "ellipse", "linear_gradient",
                            "radial_gradient") and self._drag_start_img is not None:
            self._drag_preview = self._build_drag_preview(
                self._drag_start_img, (img_x, img_y))
            self.update()

        elif self._tool == "transform" and self._transform_start_mouse is not None:
            dx = int((wx - self._transform_start_mouse[0]) / self._zoom)
            dy = int((wy - self._transform_start_mouse[1]) / self._zoom)
            if self._transform_orig_mask is not None:
                center = self._transform_center
                if center is not None and self._transform_modifiers & Qt.KeyboardModifier.ShiftModifier:
                    self._masks[self._active_zone] = rotate_mask(
                        self._transform_orig_mask, dx, (center[0] + 0.5, center[1] + 0.5))
                elif center is not None and self._transform_modifiers & Qt.KeyboardModifier.ControlModifier:
                    factor = 2 ** max(-4.0, min(4.0, dx / 100.0))
                    self._masks[self._active_zone] = scale_mask(
                        self._transform_orig_mask, factor, center)
                else:
                    self._masks[self._active_zone] = shift_mask(
                        self._transform_orig_mask, dx, dy)
                self._composite_dirty = True
                self.mask_changed.emit(self._active_zone)
                self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos  = event.position()
        wx, wy = pos.x(), pos.y()
        btn = event.button()

        if btn == Qt.MouseButton.MiddleButton or self._panning:
            self._panning          = False
            self._pan_start_mouse  = None
            self._pan_start_offset = None
            self.set_tool(self._tool)   # restore normal cursor
            return

        if btn != Qt.MouseButton.LeftButton or not self.has_image():
            return
        if not self._drawing:
            return

        ix, iy       = self._w2i(wx, wy)
        img_x, img_y = self._clamp_img(ix, iy)
        mask = self._masks[self._active_zone]

        if self._tool in ("line", "rect", "ellipse", "linear_gradient",
                          "radial_gradient") and self._drag_start_img is not None:
            self._push_history()
            sx, sy = self._drag_start_img
            if self._tool == "linear_gradient" or self._tool == "radial_gradient":
                self._paint_gradient(
                    mask, (sx, sy), (img_x, img_y),
                    radial=self._tool == "radial_gradient",
                )
            elif self._tool == "line":
                self._paint_line(mask, sx, sy, img_x, img_y, self._brush_size)
                if self._autocorrect:
                    self._do_autocorrect(mask)
            elif self._tool == "rect":
                self._paint_rect(mask, sx, sy, img_x, img_y)
            elif self._tool == "ellipse":
                self._paint_ellipse(mask, sx, sy, img_x, img_y)
            self._drag_start_img  = None
            self._drag_preview    = None
            self._composite_dirty = True
            self.mask_changed.emit(self._active_zone)
            self.update()

        elif self._tool == "freehand" and self._autocorrect:
            self._do_autocorrect(mask)
            self._composite_dirty = True
            self.mask_changed.emit(self._active_zone)
            self.update()

        elif self._tool == "transform":
            self._transform_start_mouse = None
            self._transform_orig_mask   = None

        self._drawing     = False
        self._last_img_pt = None
        if self._reference_alpha_stroke:
            self.reference_restore_changed.emit()
        self._reference_alpha_stroke = False
        # Flush any pending throttled repaint so the final stroke is shown
        # immediately (item 86).
        self._repaint_timer.stop()
        self._repaint_pending = False
        self.update()
        self.mask_edit_finished.emit(self._active_zone)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self._tool == "polygon" and event.button() == Qt.MouseButton.LeftButton:
            self.close_polygon()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._tool == "polygon" and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.close_polygon()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and (
                self._poly_pts or (
                    self._drawing and self._tool in (
                        "line", "rect", "ellipse", "linear_gradient", "radial_gradient"
                    )
                )):
            self._end_interrupted_gesture()
            self.edit_blocked.emit("Pending shape cancelled; no shape was applied.")
            event.accept()
            return
        super().keyPressEvent(event)

    def close_polygon(self) -> None:
        """Close and fill the in-progress polygon (≥3 points required)."""
        if not self.has_image():
            self.edit_blocked.emit("Open an image before painting.")
            return
        if self._zone_locked[self._active_zone]:
            self.edit_blocked.emit(
                "Active zone is protected from editing. Disable protection in advanced zone options."
            )
            return
        if len(self._poly_pts) < 3:
            self.edit_blocked.emit(
                "Add at least three polygon points; press Enter to finish or Escape to cancel."
            )
            return
        self._push_history()
        mask = self._masks[self._active_zone]
        self._do_paint_polygon(mask, self._poly_pts)
        self._poly_pts.clear()
        self._composite_dirty = True
        self.mask_changed.emit(self._active_zone)
        self.update()
        self.mask_edit_finished.emit(self._active_zone)

    def leaveEvent(self, event) -> None:  # noqa: N802
        """Hide the brush circle when the cursor leaves the canvas."""
        self._cursor_on_canvas = False
        self.update()

    # ── drawing primitives ────────────────────────────────────────────────

    def _paint_circle(self, mask: np.ndarray, cx: int, cy: int,
                      radius: int, erase: bool = False) -> None:
        h, w = mask.shape
        r    = max(0, radius)
        x0, x1 = max(0, cx - r), min(w, cx + r + 1)
        y0, y1 = max(0, cy - r), min(h, cy + r + 1)
        if x0 >= x1 or y0 >= y1:
            return
        yy, xx = np.ogrid[y0:y1, x0:x1]
        circle = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
        mask[y0:y1, x0:x1][circle] = 0 if erase else 1

    def _stamp_brush(self, mask: np.ndarray, cx: int, cy: int,
                     radius: int, *, erase: bool = False,
                     track_presence: bool = False) -> int:
        points = {(cx, cy)}
        if self._brush_symmetry in ("horizontal", "both"):
            points.add((self._img_w - 1 - cx, cy))
        if self._brush_symmetry in ("vertical", "both"):
            points.add((cx, self._img_h - 1 - cy))
        if self._brush_symmetry == "both":
            points.add((self._img_w - 1 - cx, self._img_h - 1 - cy))
        delta = 0
        for px, py in points:
            delta += self._stamp_brush_dab(
                mask, px, py, radius, erase=erase, track_presence=track_presence
            )
        return delta

    def _stamp_brush_dab(self, mask: np.ndarray, cx: int, cy: int,
                         radius: int, *, erase: bool = False,
                         track_presence: bool = False) -> int:
        """Accumulate one feathered brush dab into an 8-bit coverage mask."""
        radius = max(1, int(radius))
        inner = radius * self._brush_hardness / 100.0
        outer = max(inner + 1.0, radius + self._brush_feather)
        extent = int(math.ceil(outer))
        h, w = mask.shape
        x0, x1 = max(0, cx - extent), min(w, cx + extent + 1)
        y0, y1 = max(0, cy - extent), min(h, cy + extent + 1)
        if x0 >= x1 or y0 >= y1:
            return 0
        yy, xx = np.ogrid[y0:y1, x0:x1]
        distance = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        shape = np.clip((outer - distance) / (outer - inner), 0.0, 1.0)
        shape[distance <= inner] = 1.0
        strength = shape * (self._brush_opacity / 100.0) * (self._brush_flow / 100.0)
        if not np.any(strength):
            return 0
        region = mask[y0:y1, x0:x1]
        old_count = int(np.count_nonzero(region)) if track_presence else 0
        current = np.where(
            (region == 1) | (region == 255), 255, region
        ).astype(np.float32)
        if erase:
            updated = current * (1.0 - strength)
        else:
            updated = current + (255.0 - current) * strength
        result = np.clip(np.rint(updated), 0, 255).astype(np.uint8)
        # Value 1 is reserved for legacy binary masks, where it means full coverage.
        result[(result == 1) & (updated < 2)] = 2
        if not erase:
            result[(strength > 0) & (result == 0)] = 2
        delta = int(np.count_nonzero(result)) - old_count if track_presence else 0
        region[:] = result
        return delta

    def _paint_dynamic_line(self, mask: np.ndarray, x0: int, y0: int,
                            x1: int, y1: int, radius: int,
                            *, erase: bool = False,
                            track_presence: bool = False) -> int:
        distance = math.hypot(x1 - x0, y1 - y0)
        spacing = max(1.0, max(1, radius) * self._brush_spacing / 100.0)
        steps = max(1, int(math.ceil(distance / spacing)))
        delta = 0
        for index in range(steps + 1):
            fraction = index / steps
            delta += self._stamp_brush(
                mask,
                int(round(x0 + (x1 - x0) * fraction)),
                int(round(y0 + (y1 - y0) * fraction)),
                radius,
                erase=erase, track_presence=track_presence,
            )
        return delta

    def _paint_line(self, mask: np.ndarray,
                    x0: int, y0: int, x1: int, y1: int,
                    radius: int, erase: bool = False) -> None:
        """Bresenham line of brush circles between two image-coord points."""
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            t = i / steps
            x = int(round(x0 + (x1 - x0) * t))
            y = int(round(y0 + (y1 - y0) * t))
            self._paint_circle(mask, x, y, radius, erase=erase)

    def _paint_rect(self, mask: np.ndarray,
                    x0: int, y0: int, x1: int, y1: int) -> None:
        h, w = mask.shape
        lx, rx = sorted((x0, x1))
        ty, by = sorted((y0, y1))
        lx = max(0, lx);  rx = min(w - 1, rx)
        ty = max(0, ty);  by = min(h - 1, by)
        mask[ty:by + 1, lx:rx + 1] = 1

    def _paint_ellipse(self, mask: np.ndarray,
                       x0: int, y0: int, x1: int, y1: int) -> None:
        h, w  = mask.shape
        lx, rx = sorted((x0, x1))
        ty, by = sorted((y0, y1))
        cx_f  = (lx + rx) / 2.0
        cy_f  = (ty + by) / 2.0
        rx_f  = max(1.0, (rx - lx) / 2.0)
        ry_f  = max(1.0, (by - ty) / 2.0)
        y_min = max(0, ty);   y_max = min(h, by + 1)
        x_min = max(0, lx);   x_max = min(w, rx + 1)
        if y_min >= y_max or x_min >= x_max:
            return
        yy, xx = np.ogrid[y_min:y_max, x_min:x_max]
        ell = ((xx - cx_f) / rx_f) ** 2 + ((yy - cy_f) / ry_f) ** 2 <= 1.0
        mask[y_min:y_max, x_min:x_max][ell] = 1

    def _do_paint_polygon(self, mask: np.ndarray,
                          pts: list[tuple[int, int]]) -> None:
        """Fill a polygon using PIL ImageDraw."""
        with Image.fromarray(mask) as img:
            draw = ImageDraw.Draw(img)
            draw.polygon(pts, fill=1)
            mask[:] = np.asarray(img)

    def _do_fill(self, mask: np.ndarray, x: int, y: int) -> bool:
        if self._src_img is None:
            return False
        edges = detect_edges(self._src_img)
        result = edge_flood_fill((x, y), edges)
        if not result.any():
            self.edit_blocked.emit(
                "Fill starts on an edge. Click inside a region away from its boundary."
            )
            return False
        if np.all((mask[result] == 1) | (mask[result] == 255)):
            self.edit_blocked.emit("This region already has full coverage in the active zone.")
            return False
        self._push_history()
        mask[result] = 1
        return True

    def _do_autocorrect(self, mask: np.ndarray) -> None:
        if self._src_img is None:
            return
        try:
            edges     = detect_edges(self._src_img)
            corrected = autocorrect_mask(
                mask.astype(bool), edges,
                search_radius=self._refine_radius,
                edge_threshold=self._refine_threshold / 100.0,
            )
            added = corrected & ~mask.astype(bool)
            if self._soft_coverage_zones[self._active_zone]:
                mask[added] = 255
            else:
                mask[added] = 1
        except Exception:
            logger.warning("Selective Alpha autocorrect skipped after failure", exc_info=True)

    def _build_drag_preview(self, start: tuple[int, int],
                             end: tuple[int, int]) -> QImage:
        """Build a translucent preview QImage for drag-based tools."""
        if self._tool in ("linear_gradient", "radial_gradient"):
            coverage = self._gradient_coverage(
                start, end, radial=self._tool == "radial_gradient"
            )
            r, g, b, _ = self.get_zone_color(self._active_zone)
            rgba = np.empty((self._img_h, self._img_w, 4), dtype=np.uint8)
            rgba[:, :, 0] = r
            rgba[:, :, 1] = g
            rgba[:, :, 2] = b
            rgba[:, :, 3] = (
                coverage.astype(np.uint16) * self._overlay_alpha // 255
            ).astype(np.uint8)
            return _np_to_qimage(rgba)
        preview = np.zeros((self._img_h, self._img_w), dtype=np.uint8)
        sx, sy  = start
        ex, ey  = end
        if self._tool == "line":
            self._paint_line(preview, sx, sy, ex, ey, self._brush_size)
        elif self._tool == "rect":
            self._paint_rect(preview, sx, sy, ex, ey)
        elif self._tool == "ellipse":
            self._paint_ellipse(preview, sx, sy, ex, ey)
        r, g, b, _ = self.get_zone_color(self._active_zone)
        rgba = np.zeros((self._img_h, self._img_w, 4), dtype=np.uint8)
        rgba[preview.astype(bool)] = (r, g, b, 100)
        return _np_to_qimage(rgba)

    def _gradient_coverage(self, start: tuple[int, int], end: tuple[int, int],
                           *, radial: bool) -> np.ndarray:
        """Create an exact 8-bit linear or radial coverage ramp."""
        sx, sy = start
        ex, ey = end
        dx, dy = ex - sx, ey - sy
        denom = max(1.0, float(dx * dx + dy * dy))
        result = np.zeros((self._img_h, self._img_w), dtype=np.uint8)
        x = np.arange(self._img_w, dtype=np.float32)[None, :]
        scale = (self._brush_opacity / 100.0) * (self._brush_flow / 100.0)
        for y0 in range(0, self._img_h, 256):
            y1 = min(self._img_h, y0 + 256)
            y = np.arange(y0, y1, dtype=np.float32)[:, None]
            if radial:
                distance = np.sqrt((x - sx) ** 2 + (y - sy) ** 2)
                radius = max(1.0, math.sqrt(denom))
                ramp = np.clip(1.0 - distance / radius, 0.0, 1.0)
            else:
                progress = ((x - sx) * dx + (y - sy) * dy) / denom
                ramp = np.clip(1.0 - progress, 0.0, 1.0)
            result[y0:y1] = np.rint(ramp * scale * 255.0).astype(np.uint8)
        if self._brush_symmetry in ("horizontal", "both"):
            result = np.maximum(result, np.fliplr(result))
        if self._brush_symmetry in ("vertical", "both"):
            result = np.maximum(result, np.flipud(result))
        return result

    def _paint_gradient(self, mask: np.ndarray, start: tuple[int, int],
                        end: tuple[int, int], *, radial: bool) -> None:
        if not self._soft_coverage_zones[self._active_zone]:
            mask[:] = np.where(mask > 0, 255, 0).astype(np.uint8)
        self._soft_coverage_zones[self._active_zone] = True
        coverage = self._gradient_coverage(start, end, radial=radial)
        for y0 in range(0, self._img_h, 256):
            y1 = min(self._img_h, y0 + 256)
            region = mask[y0:y1]
            current = np.where(region == 1, 255, region).astype(np.float32)
            incoming = coverage[y0:y1].astype(np.float32) / 255.0
            combined = current + (255.0 - current) * incoming
            result = np.clip(np.rint(combined), 0, 255).astype(np.uint8)
            result[result == 1] = 2
            region[:] = result

    # ── context menu ──────────────────────────────────────────────────────

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        act_copy      = menu.addAction("Copy Zone")
        act_copy.setEnabled(self.has_image())
        act_paste     = menu.addAction("Paste Zone")
        act_paste.setEnabled(self.has_image() and self._paste_available)
        menu.addSeparator()
        act_copy_all  = menu.addAction("Copy All Zones")
        act_copy_all.setEnabled(self.has_image())
        act_paste_all = menu.addAction("Paste All Zones")
        act_paste_all.setEnabled(self.has_image() and self._paste_all_available)
        menu.addSeparator()
        act_paste_alpha = menu.addAction("📋  Paste Shared Zone from Alpha Fixer")
        act_paste_alpha.setEnabled(self.has_image() and self._alpha_paste_available)
        act_paste_alpha.setToolTip(
            "Paste the shared zone received from Alpha Fixer\n"
            "into the currently active zone, keeping its current alpha value."
        )
        act_paste_all_alpha = menu.addAction("📋  Paste All Shared Zones from Alpha Fixer")
        act_paste_all_alpha.setEnabled(self.has_image() and self._alpha_paste_available)
        act_paste_all_alpha.setToolTip(
            "Replace the current masks with the shared zones from Alpha Fixer,\n"
            "including their alpha values. Undo restores the previous masks and alpha values."
        )
        menu.setToolTipsVisible(True)
        tooltip_manager = getattr(self.window(), "_tooltip_mgr", None)
        if tooltip_manager is not None:
            tooltip_manager.register_menu_actions(menu, {
                act_copy: "sa_zone_copy_mask",
                act_paste: "sa_zone_paste_mask",
                act_copy_all: "sa_copy_all_zones",
                act_paste_all: "sa_paste_all_zones",
                act_paste_alpha: "sa_menu_paste_shared_zone",
                act_paste_all_alpha: "sa_menu_paste_all_shared_zones",
            })
        try:
            chosen = menu.exec(self.mapToGlobal(pos))
            if chosen is act_copy:
                self.copy_requested.emit(self._active_zone)
            elif chosen is act_paste:
                self.paste_requested.emit(self._active_zone)
            elif chosen is act_copy_all:
                self.copy_all_requested.emit()
            elif chosen is act_paste_all:
                self.paste_all_requested.emit()
            elif chosen is act_paste_alpha:
                self.paste_from_alpha_requested.emit()
            elif chosen is act_paste_all_alpha:
                self.paste_all_from_alpha_requested.emit()
        finally:
            menu.deleteLater()


class _CanvasActionBar(QScrollArea):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("Painter canvas actions")
        self._content = QWidget()
        self._row = QHBoxLayout(self._content)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(4)
        self._row.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self.setWidget(self._content)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._resize_to_content)
        self._content.installEventFilter(self)
        self.viewport().installEventFilter(self)

    def addWidget(self, widget):
        self._row.addWidget(widget)
        for control in widget.findChildren(QWidget):
            control.installEventFilter(self)
        self._resize_timer.start(0)

    def _resize_to_content(self):
        self._row.activate()
        self._content.adjustSize()
        extent = self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        self.setFixedHeight(self._content.height() + extent + 2 * self.frameWidth())

    def eventFilter(self, obj, event):
        if obj is self._content and event.type() in (
            QEvent.Type.LayoutRequest, QEvent.Type.FontChange, QEvent.Type.StyleChange,
        ):
            self._resize_timer.start(0)
        elif obj is self.viewport() and event.type() == QEvent.Type.Resize:
            for index in range(self._row.count()):
                widget = self._row.itemAt(index).widget()
                timer = getattr(widget, "_position_timer", None)
                if timer is not None:
                    timer.start(0)
        elif event.type() == QEvent.Type.FocusIn and isinstance(obj, QWidget):
            self.ensureWidgetVisible(obj, 0, 0)
        return super().eventFilter(obj, event)


class _FloatingZoomOverlay(QFrame):
    """Themed floating overlay with Zoom In / Fit / Zoom Out buttons.

    Positioned at the top-right corner of its parent widget.  Reparent to the
    widget you want it to float over and call ``reposition()`` from the parent's
    ``resizeEvent`` to keep it pinned.
    """

    def __init__(self, zoom_in_cb, zoom_out_cb, zoom_fit_cb, parent=None, *, docked=False):
        super().__init__(parent)
        self._docked = docked
        self.setObjectName("zoomOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        row = QGridLayout(self)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(3)
        btn_out = QPushButton()
        btn_out.setToolTip("Zoom out  (Ctrl+scroll)")
        btn_out.setAccessibleDescription(btn_out.toolTip())
        btn_out.clicked.connect(zoom_out_cb)
        btn_fit = QPushButton()
        btn_fit.setToolTip("Reset zoom / fit to window")
        btn_fit.setAccessibleDescription(btn_fit.toolTip())
        btn_fit.clicked.connect(zoom_fit_cb)
        btn_in = QPushButton()
        btn_in.setToolTip("Zoom in  (Ctrl+scroll)")
        btn_in.setAccessibleDescription(btn_in.toolTip())
        btn_in.clicked.connect(zoom_in_cb)
        self._zoom_buttons = (btn_out, btn_fit, btn_in)
        self._zoom_icon_keys = ("zoom_out", "zoom_fit", "zoom_in")
        for column, (button, name) in enumerate(zip(
            self._zoom_buttons, ("Zoom out", "Fit Painter canvas to window", "Zoom in"),
        )):
            button.setProperty("previewOverlay", True)
            button.setAccessibleName(name)
            button.setIconSize(QSize(18, 18))
            button.setFixedSize(38, 28)
            row.addWidget(button, 0, column)
        self._zoom_lbl = QLabel("100%")
        self._zoom_lbl.setProperty("previewZoomValue", True)
        self._zoom_lbl.setAccessibleName("Painter canvas zoom percentage")
        self._zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self._zoom_lbl, 0, 3)
        self._compact = False
        self._position_timer = QTimer(self)
        self._position_timer.setSingleShot(True)
        self._position_timer.timeout.connect(self._refresh_position)
        if parent is not None and not docked:
            parent.installEventFilter(self)
        self.refresh_icons()
        self.adjustSize()
        self.raise_()

    def refresh_icons(self) -> None:
        for button, key in zip(self._zoom_buttons, self._zoom_icon_keys):
            palette = button.palette()
            normal = palette.color(QPalette.ColorRole.ButtonText)
            checked = palette.color(QPalette.ColorRole.HighlightedText)
            if checked == normal:
                checked = palette.color(QPalette.ColorRole.Highlight)
            button.setIcon(QIcon(_PainterToolIconEngine(key, normal, checked)))

    def set_zoom(self, zoom: float) -> None:
        """Update the zoom percentage label."""
        self._zoom_lbl.setText(f"{int(round(zoom * 100))}%")
        self._position_timer.start(0)

    def reposition(self, parent_size) -> None:
        """Pin the overlay to the top-right corner of *parent_size*."""
        if self._docked:
            return
        margin = 6
        row = self.layout()
        margins = row.contentsMargins()
        needed = (sum(button.sizeHint().width() for button in self._zoom_buttons)
                  + self._zoom_lbl.sizeHint().width() + 3 * row.horizontalSpacing()
                  + margins.left() + margins.right() + 12)
        compact = parent_size.width() < needed
        if compact != self._compact:
            row.removeWidget(self._zoom_lbl)
            if compact:
                row.addWidget(self._zoom_lbl, 1, 0, 1, 3)
            else:
                row.addWidget(self._zoom_lbl, 0, 3)
            self._compact = compact
        row.activate()
        self.adjustSize()
        self.move(max(margin, parent_size.width() - self.width() - margin), margin)
        parent = self.parentWidget()
        history = parent.findChild(QFrame, "historyOverlay") if parent is not None else None
        if isinstance(history, _FloatingHistoryOverlay) and not history.isHidden():
            history.reposition(parent_size)
        if history is not None and not history.isHidden() and self.geometry().intersects(history.geometry()):
            self.move(self.x(), history.geometry().bottom() + margin)

    def _refresh_position(self):
        if self.parentWidget() is not None:
            self.reposition(self.parentWidget().size())

    def event(self, event):
        result = super().event(event)
        timer = getattr(self, "_position_timer", None)
        if timer is not None and event.type() in (
            QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
        ):
            timer.start(0)
        return result

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._position_timer.start(0)
        return super().eventFilter(obj, event)


class _FloatingHistoryOverlay(QFrame):
    """Themed floating overlay with Undo / Redo canvas-drawing buttons
    and visibility toggles (Highlight transparent pixels, Show α values, Hide/Show all zones).

    Positioned at the top-left corner of its parent widget.  Reparent to the
    canvas widget and call ``reposition()`` from the parent's ``resizeEvent``.
    Short canvases scroll the controls at their normal font size, leaving room
    for the zoom overlay below when the two cannot fit side by side.
    """

    highlight_toggled    = pyqtSignal(bool)
    labels_toggled       = pyqtSignal(bool)
    all_zones_toggled    = pyqtSignal(bool)   # True = show all, False = hide all

    def __init__(self, undo_cb, redo_cb, parent=None, *, docked=False):
        super().__init__(parent)
        self._docked = docked
        self.setObjectName("historyOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._scroll_area = QScrollArea(self)
        self._scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll_area.setWidgetResizable(docked)
        self._scroll_content = QWidget()
        self._scroll_area.setWidget(self._scroll_content)
        outer.addWidget(self._scroll_area)
        vlay = QHBoxLayout(self._scroll_content) if docked else QVBoxLayout(self._scroll_content)
        vlay.setContentsMargins(4, 3, 4, 3)
        vlay.setSpacing(3)

        # Row 1: Undo / Redo buttons
        row = QHBoxLayout()
        row.setSpacing(3)
        row.setContentsMargins(0, 0, 0, 0)
        self._history_button_row = row
        self._btn_undo = QPushButton("↩")
        self._btn_undo.setProperty("previewOverlay", True)
        self._btn_undo.setAccessibleName("Undo Painter action")
        self._btn_undo.setToolTip("Undo the last brush/erase action  (Ctrl+Z)")
        self._btn_undo.setEnabled(False)
        self._btn_undo.clicked.connect(undo_cb)
        self._btn_redo = QPushButton("↪")
        self._btn_redo.setProperty("previewOverlay", True)
        self._btn_redo.setAccessibleName("Redo Painter action")
        self._btn_redo.setToolTip("Redo the last undone action  (Ctrl+Y)")
        self._btn_redo.setEnabled(False)
        self._btn_redo.clicked.connect(redo_cb)
        row.addWidget(self._btn_undo)
        row.addWidget(self._btn_redo)
        vlay.addLayout(row)

        # Row 2: Highlight transparent pixels checkbox
        self._chk_highlight = QCheckBox("Highlight transparent")
        self._chk_highlight.setAccessibleName("Highlight transparent Painter pixels")
        self._chk_highlight.setChecked(True)
        self._chk_highlight.setToolTip(
            "By default, show painted zones whose target alpha is 0, including on "
            "fully transparent source pixels. This preview overlay is independent "
            "of the checkerboard and exported alpha."
        )
        self._chk_highlight.toggled.connect(self.highlight_toggled)
        vlay.addWidget(self._chk_highlight)

        # Row 3: Show α values checkbox
        self._chk_labels = QCheckBox("Show α values")
        self._chk_labels.setAccessibleName("Show Painter zone alpha values")
        self._chk_labels.setChecked(False)
        self._chk_labels.setToolTip(
            "Show alpha values on visible painted zones in the canvas preview. "
            "Use Alpha Zones → Labels to adjust their appearance or show only the active zone. "
            "Labels are not exported. Off by default."
        )
        self._chk_labels.setAccessibleDescription(self._chk_labels.toolTip())
        self._chk_labels.toggled.connect(self.labels_toggled)
        vlay.addWidget(self._chk_labels)

        # Row 4: Hide / Show all zone highlights toggle button (item 83)
        self._btn_all_vis = QPushButton("👁  Hide All Zones")
        self._btn_all_vis.setProperty("previewOverlay", True)
        self._btn_all_vis.setAccessibleName("Toggle all Painter zone highlights")
        self._btn_all_vis.setCheckable(True)
        self._btn_all_vis.setChecked(False)
        self._btn_all_vis.setToolTip(
            "Hide or show all zone colour overlays on the canvas at once.\n"
            "Hidden zones keep their painted zones — only the display is toggled."
        )
        self._btn_all_vis.clicked.connect(self._on_all_vis_clicked)
        vlay.addWidget(self._btn_all_vis)

        self._position_timer = QTimer(self)
        self._position_timer.setSingleShot(True)
        self._position_timer.timeout.connect(self._refresh_position)
        self._scroll_content.installEventFilter(self)
        for control in (self._btn_undo, self._btn_redo, self._chk_highlight,
                        self._chk_labels, self._btn_all_vis):
            control.installEventFilter(self)
        if parent is not None and not docked:
            parent.installEventFilter(self)
        self.raise_()

    def _sync_visibility_tooltip(self) -> None:
        manager = getattr(self, "_tooltip_mgr", None)
        if manager is not None:
            key = "sa_show_all_zones" if self._btn_all_vis.isChecked() else "sa_hide_all_zones"
            manager.register(self._btn_all_vis, key)

    def _refresh_position(self):
        if self._docked:
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, _CanvasActionBar):
                parent = parent.parentWidget()
            available = parent.viewport().width() if parent is not None else self.width()
            full_width = max(
                self._chk_highlight.fontMetrics().horizontalAdvance("Highlight transparent") + 64,
                self._btn_all_vis.fontMetrics().horizontalAdvance("👁  Show All Zones") + 24,
            )
            compact = available < full_width
            for control, text in (
                (self._chk_highlight, "α=0" if compact else "Highlight transparent"),
                (self._chk_labels, "α labels" if compact else "Show α values"),
                (self._btn_all_vis, "👁" if compact else (
                    "👁  Show All Zones" if self._btn_all_vis.isChecked()
                    else "👁  Hide All Zones")),
            ):
                if control.text() != text:
                    control.setText(text)
            self._scroll_content.layout().activate()
            hint = self._scroll_content.sizeHint()
            self._scroll_area.setFixedSize(hint)
            self.adjustSize()
            return
        parent = self.parentWidget()
        if parent is not None:
            zoom = parent.findChild(_FloatingZoomOverlay)
            if zoom is not None:
                zoom.reposition(parent.size())
            else:
                self.reposition(parent.size())

    def event(self, event):
        result = super().event(event)
        timer = getattr(self, "_position_timer", None)
        if timer is not None and event.type() in (
            QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
        ):
            timer.start(0)
        return result

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._position_timer.start(0)
        elif obj is self._scroll_content and event.type() in (
            QEvent.Type.LayoutRequest, QEvent.Type.StyleChange, QEvent.Type.FontChange,
        ):
            self._position_timer.start(0)
        elif event.type() == QEvent.Type.FocusIn and isinstance(obj, QWidget):
            self._scroll_area.ensureWidgetVisible(obj, 0, 0)
            self._position_timer.start(0)
        return super().eventFilter(obj, event)

    def _on_all_vis_clicked(self, checked: bool) -> None:
        """Hide all zones when checked, show all when unchecked."""
        if checked:
            self._btn_all_vis.setText("👁  Show All Zones")
        else:
            self._btn_all_vis.setText("👁  Hide All Zones")
        self._sync_visibility_tooltip()
        self._position_timer.start(0)
        # Emit True = show all (not checked = visible), False = hide all (checked = hidden)
        self.all_zones_toggled.emit(not checked)

    def set_all_zones_visible(self, visible: bool) -> None:
        """Sync the button text to reflect current all-zones visibility state."""
        self._btn_all_vis.blockSignals(True)
        self._btn_all_vis.setChecked(not visible)
        self._btn_all_vis.setText("👁  Show All Zones" if not visible else "👁  Hide All Zones")
        self._btn_all_vis.blockSignals(False)
        self._sync_visibility_tooltip()
        self._position_timer.start(0)

    def set_undo_enabled(self, enabled: bool) -> None:
        self._btn_undo.setEnabled(enabled)

    def set_redo_enabled(self, enabled: bool) -> None:
        self._btn_redo.setEnabled(enabled)

    def set_undo_count(self, count: int) -> None:
        """Update undo button to reflect the number of available undo steps."""
        self._btn_undo.setEnabled(count > 0)
        self._btn_undo.setToolTip(
            f"Undo the last brush/erase action  (Ctrl+Z)\n"
            f"{count} step{'s' if count != 1 else ''} available"
            if count > 0 else "Nothing to undo  (Ctrl+Z)"
        )
        label = f"↩ {count}" if count > 0 else "↩"
        self._btn_undo.setText(label)
        self._btn_undo.setAccessibleDescription(self._btn_undo.toolTip())
        self._position_timer.start(0)

    def set_redo_count(self, count: int) -> None:
        """Update redo button to reflect the number of available redo steps."""
        self._btn_redo.setEnabled(count > 0)
        self._btn_redo.setToolTip(
            f"Redo the last undone action  (Ctrl+Y)\n"
            f"{count} step{'s' if count != 1 else ''} available"
            if count > 0 else "Nothing to redo  (Ctrl+Y)"
        )
        label = f"↪ {count}" if count > 0 else "↪"
        self._btn_redo.setText(label)
        self._btn_redo.setAccessibleDescription(self._btn_redo.toolTip())
        self._position_timer.start(0)

    def set_highlight_checked(self, v: bool) -> None:
        self._chk_highlight.blockSignals(True)
        self._chk_highlight.setChecked(v)
        self._chk_highlight.blockSignals(False)

    def set_labels_checked(self, v: bool) -> None:
        self._chk_labels.blockSignals(True)
        self._chk_labels.setChecked(v)
        self._chk_labels.blockSignals(False)

    def highlight_checked(self) -> bool:
        return self._chk_highlight.isChecked()

    def labels_checked(self) -> bool:
        return self._chk_labels.isChecked()

    def reposition(self, parent_size) -> None:
        """Keep controls scrollable within the canvas, reserving room for zoom."""
        if self._docked:
            self._refresh_position()
            return
        from PyQt6.QtWidgets import QBoxLayout

        margin = 6
        available = max(1, parent_size.width() - 2 * margin)
        full_width = max(
            self._chk_highlight.fontMetrics().horizontalAdvance("Highlight transparent") + 64,
            self._btn_all_vis.fontMetrics().horizontalAdvance("👁  Show All Zones") + 24,
        )
        compact = available < full_width
        for control, text in [
            (self._chk_highlight, "α=0" if compact else "Highlight transparent"),
            (self._chk_labels, "α labels" if compact else "Show α values"),
            (self._btn_all_vis, "👁" if compact else (
                "👁  Show All Zones" if self._btn_all_vis.isChecked() else "👁  Hide All Zones")),
        ]:
            if control.text() != text:
                control.setText(text)
        row = self._history_button_row
        needed = self._btn_undo.sizeHint().width() + self._btn_redo.sizeHint().width() + 16
        direction = (QBoxLayout.Direction.TopToBottom if available < needed
                     else QBoxLayout.Direction.LeftToRight)
        if row.direction() != direction:
            row.setDirection(direction)
        self._scroll_content.layout().activate()
        self._scroll_content.adjustSize()
        self._scroll_content.layout().activate()
        content_size = self._scroll_content.size()
        border = 2 * self.frameWidth()
        height = max(1, parent_size.height() - 2 * margin)
        width = min(available, content_size.width() + border)
        parent = self.parentWidget()
        zoom = parent.findChild(_FloatingZoomOverlay) if parent is not None else None
        if zoom is not None and not zoom.isHidden():
            if width + zoom.width() + margin > available:
                height = max(1, height - zoom.height() - margin)
        if content_size.height() + border > height:
            width = min(available, content_size.width() + border
                        + self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent))
            if zoom is not None and not zoom.isHidden() and width + zoom.width() + margin > available:
                height = max(1, parent_size.height() - 3 * margin - zoom.height())
        horizontal = (self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
                      if content_size.width() + border > width else 0)
        self.resize(width, min(height, content_size.height() + border + horizontal))
        self.layout().activate()
        self.move(margin, margin)
        focused = self._scroll_content.focusWidget()
        if focused is not None and focused.hasFocus():
            self._scroll_area.ensureWidgetVisible(focused, 0, 0)

# ---------------------------------------------------------------------------
# Zone row widget
# ---------------------------------------------------------------------------


class _ZoneRow(QWidget):
    """A two-row widget showing zone colour swatch, name, alpha spinbox,
    visibility toggle, Clear button, and Copy/Paste zone buttons."""

    selected          = pyqtSignal(int)        # zone_idx  (or -(idx+1) for clear)
    color_changed     = pyqtSignal(int, object) # zone_idx, (r,g,b) tuple
    visibility_changed = pyqtSignal(int, bool) # zone_idx, visible
    copy_requested    = pyqtSignal(int)        # zone_idx
    paste_requested   = pyqtSignal(int)        # zone_idx

    def __init__(self, zone_idx: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._idx = zone_idx
        r0, g0, b0, _ = ZONE_COLORS[zone_idx]
        self._cur_rgb: tuple[int, int, int] = (r0, g0, b0)
        color_name = ZONE_NAMES[zone_idx]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 3, 2, 3)
        outer.setSpacing(3)

        # ── Row 1: visibility toggle + swatch + name + alpha spinbox ────
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)

        # Visibility toggle (eye icon)
        self._vis_btn = QPushButton("👁")
        self._vis_btn.setCheckable(True)
        self._vis_btn.setChecked(True)
        self._vis_btn.setFixedSize(28, 24)
        self._vis_btn.setToolTip(
            f"Toggle visibility of the {color_name} overlay in the canvas.\n"
            "Hidden zones keep their painted shape; they are just not shown."
        )
        self._vis_btn.setAccessibleName(f"Toggle {color_name} zone visibility")
        self._vis_btn.setAccessibleDescription(self._vis_btn.toolTip())
        self._vis_btn.clicked.connect(self._on_vis_toggled)
        top.addWidget(self._vis_btn)

        # Colour swatch — clickable to open colour picker
        self._swatch = QPushButton()
        self._swatch.setFixedSize(18, 18)
        self._swatch.setToolTip(
            f"Click to choose a custom overlay colour for {color_name}."
        )
        self._swatch.setAccessibleName(f"{color_name} zone colour swatch")
        self._swatch.setAccessibleDescription(self._swatch.toolTip())
        self._swatch.setFlat(True)
        self._update_swatch_style()
        self._swatch.clicked.connect(self._on_pick_color)
        top.addWidget(self._swatch)

        # Name label — expanding so it fills available space; wraps if needed
        name_lbl = QLabel(color_name)
        name_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        name_lbl.setWordWrap(True)
        name_lbl.setAccessibleName(f"{color_name} zone name")
        name_lbl.setAccessibleDescription(
            f"Displays the editable name for the {color_name} zone."
        )
        top.addWidget(name_lbl)

        # Alpha label + spinbox
        alpha_label = QLabel("α:")
        top.addWidget(alpha_label)
        self._alpha_spin = QSpinBox()
        alpha_label.setBuddy(self._alpha_spin)
        self._alpha_spin.setAccessibleName(f"{color_name} zone alpha (0–255)")
        self._alpha_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._alpha_spin.setRange(0, 255)
        self._alpha_spin.setValue(128)
        self._alpha_spin.setMinimumWidth(62)
        self._alpha_spin.setToolTip(
            "Alpha value applied to all pixels painted in this zone "
            "(0=transparent, 255=opaque)."
        )
        top.addWidget(self._alpha_spin)
        outer.addLayout(top)

        # ── Row 2: Clear button ───────────────────────────────────────────
        bot = QHBoxLayout()
        bot.setContentsMargins(0, 0, 0, 0)
        bot.setSpacing(4)
        self._clear_btn = QPushButton("🗑  Clear")
        self._clear_btn.setMinimumHeight(26)
        self._clear_btn.setToolTip(f"Erase all painted pixels in {color_name}.")
        self._clear_btn.setAccessibleName(f"Clear {color_name} zone")
        self._clear_btn.setAccessibleDescription(
            f"Erases all painted pixels in the {color_name} zone only."
        )
        self._clear_btn.clicked.connect(self._on_clear)
        bot.addWidget(self._clear_btn)

        outer.addLayout(bot)

        # ── Row 3: Copy + Paste zone buttons ─────────────────────────────
        cp_row = QHBoxLayout()
        cp_row.setContentsMargins(0, 0, 0, 0)
        cp_row.setSpacing(4)

        self._copy_btn = QPushButton("📋  Copy Zone to Clipboard")
        self._copy_btn.setMinimumHeight(24)
        self._copy_btn.setToolTip(
            f"Copy the painted zone for {color_name} into the zone clipboard.\n"
            "Use 'Paste Zone from Clipboard' on any zone to apply this copy."
        )
        self._copy_btn.setAccessibleName(f"Copy {color_name} zone to clipboard")
        self._copy_btn.setAccessibleDescription(
            f"Copies the painted zone for {color_name} into the zone clipboard so it can be pasted elsewhere."
        )
        self._copy_btn.clicked.connect(lambda: self.copy_requested.emit(self._idx))
        cp_row.addWidget(self._copy_btn)

        self._paste_btn = QPushButton("📌  Paste Zone from Clipboard")
        self._paste_btn.setMinimumHeight(24)
        self._paste_btn.setEnabled(False)
        self._paste_btn.setToolTip(
            f"Paste the copied zone into {color_name} using the single-zone paste mode."
        )
        self._paste_btn.setAccessibleName(f"Paste zone from clipboard into {color_name}")
        self._paste_btn.setAccessibleDescription(
            f"Pastes the zone clipboard into {color_name} using the single-zone paste mode."
        )
        self._paste_btn.clicked.connect(lambda: self.paste_requested.emit(self._idx))
        cp_row.addWidget(self._paste_btn)

        outer.addLayout(cp_row)

    # ---------------------------------------------------------------- helpers

    def _update_swatch_style(self) -> None:
        r, g, b = self._cur_rgb
        self._swatch.setStyleSheet(
            f"background:{QColor(r, g, b).name()};"
            "border:1px solid #666; border-radius:3px;"
            "padding:0;"
        )

    def _on_vis_toggled(self, checked: bool) -> None:
        self._vis_btn.setText("👁" if checked else "🚫")
        self.visibility_changed.emit(self._idx, checked)

    def _on_pick_color(self) -> None:
        """Open a colour-picker dialog and emit color_changed if the user confirms."""
        r, g, b = self._cur_rgb
        initial = QColor(r, g, b)
        chosen = QColorDialog.getColor(
            initial, self, f"Choose colour for {ZONE_NAMES[self._idx]}"
        )
        if chosen.isValid():
            self._cur_rgb = (chosen.red(), chosen.green(), chosen.blue())
            self._update_swatch_style()
            self.color_changed.emit(self._idx, self._cur_rgb)

    def _on_clear(self) -> None:
        # Bubbles up to SelectiveAlphaTool via canvas
        self.selected.emit(-(self._idx + 1))  # negative = clear signal

    # ---------------------------------------------------------------- public

    def alpha_value(self) -> int:
        return self._alpha_spin.value()

    def set_alpha(self, value: int) -> None:
        """Set the alpha spinbox value (0-255) without emitting extra signals."""
        self._alpha_spin.blockSignals(True)
        self._alpha_spin.setValue(max(0, min(255, value)))
        self._alpha_spin.blockSignals(False)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("active", str(selected).lower())
        self.style().unpolish(self)
        self.style().polish(self)

    def set_zone_color(self, rgb: tuple[int, int, int]) -> None:
        """Update the swatch colour without opening a dialog."""
        self._cur_rgb = (rgb[0], rgb[1], rgb[2])
        self._update_swatch_style()

    def set_vis_state(self, visible: bool) -> None:
        """Set visibility checked state and sync the eye/block icon."""
        self._vis_btn.setChecked(visible)
        self._vis_btn.setText("👁" if visible else "🚫")

    def set_paste_enabled(self, enabled: bool) -> None:
        """Enable or disable the Paste Zone button."""
        self._paste_btn.setEnabled(enabled)

    def register_tooltips(self, mgr) -> None:
        """Register zone-row widgets with the TooltipManager for cycling tips."""
        mgr.register(self._alpha_spin,  "sa_zone_alpha_spin")
        mgr.register(self._clear_btn,   "sa_zone_clear")
        mgr.register(self._vis_btn,     "sa_zone_visibility")
        mgr.register(self._swatch,      "sa_zone_color")
        mgr.register(self._copy_btn,    "sa_zone_copy_mask")
        mgr.register(self._paste_btn,   "sa_zone_paste_mask")


# ---------------------------------------------------------------------------
# Main tab widget
# ---------------------------------------------------------------------------


class SelectiveAlphaTool(QWidget):
    """Tab widget for the Alpha Painter editor."""
    queue_status_changed = pyqtSignal(str)

    _MASK_SLOT_COUNT: int = 150  # Maximum number of saved-zone slots
    _MASK_SLOT_INIT:  int = 3    # Number of slots created on first launch
    _AZ_SLOT_COUNT:   int = 150  # Maximum number of full-layout slots
    _AZ_SLOT_INIT:    int = 3    # Number of full-layout slots created on first launch
    SHORTCUT_DEFS = (
        ("sa_undo", "Ctrl+Z", "Undo last stroke", "Alpha Painter"),
        ("sa_redo", "Ctrl+Y", "Redo last stroke", "Alpha Painter"),
        ("sa_redo_alt", "Ctrl+Shift+Z", "Redo last stroke", "Alpha Painter"),
        ("sa_open", "Ctrl+O", "Open an image", "Alpha Painter"),
        ("sa_save", "Ctrl+S", "Save result", "Alpha Painter"),
        ("sa_apply", "Ctrl+Return", "Apply painted alpha", "Alpha Painter"),
        ("sa_tool_brush", "B", "Select brush tool", "Alpha Painter"),
        ("sa_tool_eraser", "E", "Select eraser tool", "Alpha Painter"),
        ("sa_tool_line", "L", "Select line tool", "Alpha Painter"),
        ("sa_tool_rect", "R", "Select rectangle tool", "Alpha Painter"),
        ("sa_tool_ellipse", "X", "Select ellipse tool", "Alpha Painter"),
        ("sa_tool_fill", "F", "Select fill tool", "Alpha Painter"),
        ("sa_tool_polygon", "P", "Select polygon tool", "Alpha Painter"),
        ("sa_tool_transform", "T", "Select transform tool", "Alpha Painter"),
        ("sa_brush_smaller", "[", "Decrease brush or eraser size", "Alpha Painter"),
        ("sa_brush_larger", "]", "Increase brush or eraser size", "Alpha Painter"),
        ("sa_toggle_highlights", "H", "Toggle zone highlights", "Alpha Painter"),
        ("sa_next_zone", "N", "Select next zone", "Alpha Painter"),
        ("sa_prev_zone", "Shift+N", "Select previous zone", "Alpha Painter"),
    )

    @staticmethod
    def _next_step_text(src_path: str, has_shared_zones: bool, result_ready: bool) -> str:
        if not src_path:
            if has_shared_zones:
                return (
                    "Next step: open an image, then import the shared zones. If you want to reuse the layout later, save it to a full zone layout slot or copy one zone to the zone clipboard."
                )
            return "Next step: open an image, or import shared zones from Alpha Fixer if you already copied them."
        if result_ready:
            if has_shared_zones:
                return (
                    "Next step: save the current result now, or keep refining the zones and save again once you're satisfied. "
                    "To reuse the imported layout, save it to a full zone layout slot or copy one zone to the zone clipboard first."
                )
            return "Next step: save the current result now, or keep refining the zones and save again once you're satisfied."
        if has_shared_zones:
            return (
                "Next step: import the shared zones, then either save them to a full zone layout slot for later reuse or copy one zone to the zone clipboard if you only need one shape. Keep refining and save when the preview looks right."
            )
        return "Next step: paint or refine your zones, then save when the preview looks right."

    @staticmethod
    def _shared_zone_import_instructions() -> str:
        return (
            "In Alpha Fixer: enable 'Highlight Alpha Values', right-click the preview area, then choose 'Copy zones → Alpha Painter tool' to send the highlighted zones into Alpha Painter's shared-zone import buffer."
        )

    @classmethod
    def _empty_single_zone_slot_text(cls) -> str:
        return (
            "Empty — save the active zone here, or bring in one shared zone and use 'Copy One Zone → Zone Clipboard' before pasting into another zone."
        )

    @classmethod
    def _filled_single_zone_slot_text(cls, info: str) -> str:
        detail = str(info or "saved zone").strip()
        return f"Saved from: {detail} — paste into the active zone, rename for reuse, or clear this slot."

    @classmethod
    def _empty_full_layout_slot_text(cls) -> str:
        return (
            "Empty — save all current zones here, or store imported shared zones in this slot so the full layout can be reused on another image."
        )

    @classmethod
    def _filled_full_layout_slot_text(cls, info: str) -> str:
        detail = str(info or "saved layout").strip()
        if detail.casefold() in {"(empty)", "empty"}:
            return (
                "Empty — save all current zones here, or store imported shared "
                "zones in this slot so the full layout can be reused on another image."
            )
        return f"Saved: {detail} — paste all zones onto the current image, rename for reuse, or clear this slot."

    def __init__(self, settings_manager=None, sound_engine=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings_manager
        self._tooltip_mgr = None
        self._sound = sound_engine
        # Throttle zone-paint sound: play at most once per 200 ms during strokes.
        self._last_zone_paint_sound_t: float = 0.0
        self._src_path: str = ""
        self._saved_workspace_signature = None
        # Current applied result and history stack for the Undo Process feature.
        # _result_img holds the most recently applied image; _result_history
        # is a capped stack of prior results that can be restored via Undo Process.
        self._result_img: Image.Image | None = None
        # Stack of previously applied result images for Undo Process
        self._result_history: list[Image.Image] = []
        # Flag set during settings restoration to suppress spurious auto-saves.
        self._restoring: bool = False
        self._zone_count = SELECTIVE_ALPHA_UI_ZONE_COUNT
        self._zone_ids = [
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"alpha-painter-zone-{index}"))
            for index in range(NUM_ZONES)
        ]
        self._canvas_only = False
        self._canvas_only_state = None
        self._last_workspace_focus_ref = None
        # Remember the last non-eraser tool so pressing E twice toggles back.
        self._prev_non_eraser_tool: str = "freehand"
        # Zone clipboard: stores a single uint8 ndarray (the most recent
        # Copy Zone action).  Copying again silently replaces the previous entry.
        self._mask_clipboard: Optional[np.ndarray] = None
        self._mask_clipboard_preserves_coverage = False
        self._shared_alpha_channel: np.ndarray | None = None
        self._mask_slot_soft_coverage: list[bool] = [False] * self._MASK_SLOT_INIT
        # All-zones clipboard: multi-slot store that survives image changes.
        # Each slot holds a snapshot of every zone mask.
        _AZ_SLOT_INIT = self._AZ_SLOT_INIT
        self._az_slots: list["list | None"] = [None] * _AZ_SLOT_INIT
        self._az_slot_soft_coverage: list[list[bool] | None] = [None] * _AZ_SLOT_INIT
        self._az_slot_alphas: list[dict[int, int]] = [{} for _ in range(_AZ_SLOT_INIT)]
        self._az_slot_info: list[str] = ["(empty)"] * _AZ_SLOT_INIT
        self._az_slot_names: list[str] = [""] * _AZ_SLOT_INIT
        # Per-zone display names: start from the static defaults but update
        # whenever the user picks a new colour so the active-zone combo always
        # shows the correct colour label.
        self._zone_display_names: list[str] = list(ZONE_NAMES)
        # Per-zone custom names set by the user (None = auto-derived from colour).
        self._zone_custom_names: list[Optional[str]] = [None] * NUM_ZONES
        self._setup_ui()
        self._restore_slot_store()
        self._restore_settings()
        self._adapt_timer.start(0)

    # ----------------------------------------------------------------- setup

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)
        self._context_toolbar = QWidget()
        self._context_toolbar.setAccessibleName("Alpha Painter contextual toolbar")
        self._context_toolbar.setAccessibleDescription(
            "Contains image actions, active-tool guidance, brush and eraser sizes, and edge snapping."
        )
        toolbar_layout = QVBoxLayout(self._context_toolbar)
        toolbar_layout.setContentsMargins(4, 2, 4, 2)
        toolbar_layout.setSpacing(6)
        toolbar_main = QHBoxLayout()
        toolbar_main.setContentsMargins(0, 0, 0, 0)
        toolbar_main.setSpacing(6)
        self._toolbar_main = toolbar_main
        self._tool_context_lbl = QLabel("Brush · choose a tool to begin")
        self._tool_context_lbl.setAccessibleName("Active painting tool")
        self._tool_context_lbl.setAccessibleDescription(
            "Shows the active drawing tool and its primary keyboard shortcut."
        )
        self._tool_context_lbl.setMinimumWidth(0)
        self._tool_context_lbl.setWordWrap(True)
        self._tool_context_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._canvas_only_btn = QToolButton()
        self._canvas_only_btn.setText("Canvas only")
        self._canvas_only_btn.setCheckable(True)
        self._canvas_only_btn.setMinimumWidth(0)
        self._canvas_only_btn.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        self._canvas_only_btn.setAccessibleName("Toggle canvas-only mode")
        self._canvas_only_btn.setAccessibleDescription(
            "Hide the tool palette and inspector for an expanded canvas; toggle again to restore them."
        )
        self._canvas_only_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._canvas_only_btn.setIcon(self._tool_icon_for(self._canvas_only_btn, "canvas"))
        self._canvas_only_btn.setIconSize(QSize(24, 24))
        self._canvas_only_btn.setMinimumSize(36, 36)
        self._canvas_only_btn.setStyleSheet(
            "QToolButton { background-color: palette(window); color: palette(window-text); "
            "border: 1px solid palette(window-text); border-radius: 4px; padding: 4px; }"
            "QToolButton:checked { border: 2px solid palette(highlight); "
            "background-color: palette(highlight); color: palette(highlighted-text); }"
        )
        toolbar_main.addStretch(1)
        toolbar_main.addWidget(self._tool_context_lbl, 1)
        toolbar_main.addWidget(self._canvas_only_btn)
        toolbar_layout.addLayout(toolbar_main)
        root.addWidget(self._context_toolbar)
        self._main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._main_splitter.setChildrenCollapsible(False)
        self._main_splitter.setAccessibleName("Alpha Painter workspace layout")
        self._main_splitter.setAccessibleDescription(
            "Keeps the tool palette and image canvas in the central workspace, "
            "beside a scrollable zone inspector. The layout stacks when narrow."
        )
        root.addWidget(self._main_splitter, 1)
        from .workspace_layout import configure_splitter_accessibility


        # ── Left panel (controls) ─────────────────────────────────────────
        left_panel = QWidget()
        left_panel.setMinimumWidth(0)
        left_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        lv = QVBoxLayout(left_panel)
        lv.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)

        self._capability_lbl = QLabel(_selective_alpha_capability_summary())
        self._capability_lbl.setWordWrap(True)
        self._capability_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._capability_lbl.setProperty(
            "capabilityState", "limited" if _selective_alpha_capability_has_limits() else "ready"
        )
        self._capability_lbl.setToolTip(_selective_alpha_capability_details())
        self._capability_lbl.setAccessibleName("Alpha Painter capability summary")
        self._capability_lbl.setAccessibleDescription(
            "Summarizes what the Alpha Painter can currently do and whether any tools are limited."
        )
        self._capability_lbl.clear()
        self._capability_lbl.hide()
        lv.addWidget(self._capability_lbl)

        # ── Workflow group: Open → Paint → Save ───────────────────────────
        # All primary actions are grouped here at the top so the workflow
        # is immediately obvious.
        wf_box = QGroupBox("Image")
        wf_box.setAccessibleName("Alpha Painter workflow")
        wf_box.setAccessibleDescription(
            "Keeps the open, import, paint, clipboard, and save actions together so the main workflow is easy to scan."
        )
        wf_box.setToolTip(
            "Open an image first, import shared zones if you already copied them in Alpha Fixer, paint or edit the alpha zones, use the clipboard helpers when needed, and save the result."
        )
        wf_lay = QVBoxLayout(wf_box)
        wf_lay.setContentsMargins(6, 6, 6, 6)
        wf_lay.setSpacing(4)

        # Row 1: Open image
        self._btn_open = QPushButton("Open Image…")
        self._open_full_text = self._btn_open.text()
        self._btn_open.setMinimumHeight(26)
        self._btn_open.setToolTip("Open an image in Alpha Painter so you have something to paint (Ctrl+O).")
        self._btn_open.setAccessibleName("Open image for Alpha Painter")
        self._btn_open.setAccessibleDescription(
            "Opens an image so you can paint alpha zones on it."
        )
        self._btn_open.clicked.connect(self._on_open)
        toolbar_main.insertWidget(0, self._btn_open)
        self._session_status_lbl = QLabel("")
        self._session_status_lbl.setWordWrap(True)
        self._session_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._session_status_lbl.setProperty("toolGuidance", True)
        self._session_status_lbl.setAccessibleName("Alpha Painter session status")
        self._session_status_lbl.setAccessibleDescription(
            "Summarizes the current tool, loaded image, shared zones, clipboard state, and what to do next."
        )
        self._session_status_lbl.hide()
        wf_lay.addWidget(self._session_status_lbl)
        self._next_step_lbl = QLabel(
            "Next step: open an image to start painting, or import shared zones from Alpha Fixer if you already copied them."
        )
        self._next_step_lbl.setWordWrap(True)
        self._next_step_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_step_lbl.setProperty("toolGuidance", True)
        self._next_step_lbl.setAccessibleName("Alpha Painter next step")
        self._next_step_lbl.setAccessibleDescription(
            "Short action hint that explains whether to open an image, import shared zones, save the current result, or copy one zone to the zone clipboard for reuse."
        )
        self._next_step_lbl.clear()
        self._next_step_lbl.hide()
        wf_lay.addWidget(self._next_step_lbl)

        # Row 1b: Overlay opacity slider (item 16)
        _ov_row = QHBoxLayout()
        _ov_row.setSpacing(4)
        _ov_lbl = QLabel("Overlay opacity:")
        _ov_lbl.setAccessibleName("Overlay opacity label")
        _ov_lbl.setAccessibleDescription("Label for the slider that controls how strongly zone colours overlay the image.")
        _ov_lbl.setToolTip(
            "Controls how strongly the zone colours are blended over the image.\n"
            "0 = invisible zones (no tint), 255 = fully opaque colour overlay.\n"
            "The default (160) gives a clear tint while the image is still visible."
        )
        _ov_row.addWidget(_ov_lbl)
        self._overlay_opacity_slider = QSlider(Qt.Orientation.Horizontal)
        _ov_lbl.setBuddy(self._overlay_opacity_slider)
        self._overlay_opacity_slider.setAccessibleName("Zone overlay opacity (0–255)")
        self._overlay_opacity_slider.setRange(0, 255)
        self._overlay_opacity_slider.setValue(160)
        self._overlay_opacity_slider.setToolTip(_ov_lbl.toolTip())
        self._overlay_opacity_slider.setFixedHeight(20)
        _ov_row.addWidget(self._overlay_opacity_slider, 1)
        self._overlay_opacity_lbl = QLabel("160")
        self._overlay_opacity_lbl.setMinimumWidth(26)
        _ov_row.addWidget(self._overlay_opacity_lbl)
        wf_lay.addLayout(_ov_row)

        # Row 2: Save — alpha zones are applied automatically on save
        self._btn_save = QPushButton("\U0001f4be Save\u2026")
        self._save_full_text = self._btn_save.text()
        set_primary_action(self._btn_save)
        self._btn_save.setMinimumHeight(26)
        self._btn_save.setToolTip(
            "Apply the painted zones and save the result to disk (Ctrl+S)\n"
            "Alpha zones are applied automatically — no separate Apply step needed."
        )
        self._btn_save.setAccessibleName("Save edited image")
        self._btn_save.setAccessibleDescription(
            "Applies the painted zones and saves the result to disk."
        )
        self._btn_save.clicked.connect(self._on_save)
        self._btn_save.setEnabled(False)
        self._btn_save.setStyleSheet("QPushButton:enabled { font-weight: bold; }")
        toolbar_main.insertWidget(1, self._btn_save)
        # Row 3: Clear All Zones
        self._btn_clear_all = QPushButton("Clear All")
        self._clear_all_full_text = self._btn_clear_all.text()
        self._btn_clear_all.setMinimumHeight(26)
        self._btn_clear_all.setToolTip("Erase all painted zones and start over.")
        self._btn_clear_all.setAccessibleName("Clear all zones")
        self._btn_clear_all.setAccessibleDescription(
            "Erases every painted zone and starts over."
        )
        self._btn_clear_all.clicked.connect(self._on_clear_all)

        lv.addWidget(wf_box)

        # Note: Undo / Redo drawing buttons are in a floating canvas overlay
        # (_FloatingHistoryOverlay, top-left of canvas) — not in the sidebar.

        # ── Drawing tools ─────────────────────────────────────────────────
        tools_box = QGroupBox("Drawing Tools")
        self._tools_box = tools_box
        self._tools_box.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._tools_box_full_title = "Drawing Tools"
        tools_box.setAccessibleName("Alpha Painter drawing tools")
        tools_box.setAccessibleDescription(
            "Contains the brush, line, shape, fill, erase, and move tools used to edit alpha zones."
        )
        tools_layout = QVBoxLayout(tools_box)
        tools_layout.setContentsMargins(4, 4, 4, 4)
        tools_layout.setSpacing(4)
        tool_header = QHBoxLayout()
        tool_header.setContentsMargins(0, 0, 0, 0)
        tool_header.addStretch(1)
        self._tool_labels_toggle = QToolButton()
        self._tool_labels_toggle.setText("Labels")
        self._tool_labels_toggle.setCheckable(True)
        self._tool_labels_toggle.setChecked(True)
        self._tool_labels_toggle.setAccessibleName("Show drawing-tool labels")
        self._tool_labels_toggle.setAccessibleDescription(
            "Show or hide tool names beside the scalable icons."
        )
        self._tool_labels_toggle.setStyleSheet(
            "QToolButton:checked { border: 2px solid palette(highlight); "
            "background-color: palette(alternate-base); }"
        )
        tool_header.addWidget(self._tool_labels_toggle)
        tools_layout.addLayout(tool_header)
        tg = QGridLayout()
        tg.setSpacing(4)
        tools_layout.addLayout(tg)

        self._tool_btns: dict[str, QToolButton] = {}
        tool_defs = [
            ("freehand",   "Brush",     0, 0),
            ("line",       "Line",      0, 1),
            ("rect",       "Rectangle", 1, 0),
            ("ellipse",    "Ellipse",   1, 1),
            ("fill",       "Fill",      2, 0),
            ("polygon",    "Polygon",   2, 1),
            ("eraser",     "Erase",     3, 0),
            ("transform",  "Move",      3, 1),
            ("linear_gradient", "Linear gradient", 4, 0),
            ("radial_gradient", "Radial gradient", 4, 1),
            ("restore", "Restore", 5, 0),
        ]
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)

        for key, label, row, col in tool_defs:
            btn = QToolButton()
            btn.setText(label)
            btn.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
                if self._tool_labels_toggle.isChecked()
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )
            btn.setCheckable(True)
            btn.setStyleSheet(
                "QToolButton:checked { background-color: palette(highlight); "
                "color: palette(highlighted-text); border: 2px solid palette(highlight); "
                "border-radius: 4px; font-weight: bold; }"
            )
            btn.setMinimumHeight(24)
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            btn.setIconSize(QSize(18, 18))
            btn.setIcon(self._tool_icon_for(btn, key))
            btn.setToolTip(self._tool_tooltip(key))
            btn.setAccessibleName(f"{label} tool")
            if key == "linear_gradient":
                btn.setAccessibleName("Linear alpha gradient tool")
            elif key == "radial_gradient":
                btn.setAccessibleName("Radial alpha gradient tool")
            elif key == "restore":
                btn.setAccessibleName("Restore original alpha tool")
            btn.setAccessibleDescription(btn.toolTip())
            self._tool_btns[key] = btn
            tg.addWidget(btn, row, col)
            self._tool_group.addButton(btn)
            btn.clicked.connect(lambda checked, k=key: self._on_tool_selected(k))
        self._tool_labels = {
            key: label for key, label, _row, _col in tool_defs
        }
        self._tool_icons_compact = not self._tool_labels_toggle.isChecked()
        if self._tool_icons_compact:
            self._tools_box.setTitle("Tools")
        # Default tool
        self._tool_btns["freehand"].setChecked(True)

        # Close Polygon button
        self._btn_close_poly = QPushButton("Close Polygon")
        self._btn_close_poly_full_text = "Close Polygon"
        self._btn_close_poly.setToolTip("Close and fill the in-progress polygon")
        self._btn_close_poly.setAccessibleName("Close polygon shape")
        self._btn_close_poly.setAccessibleDescription(
            "Closes the polygon tool path and fills the finished shape."
        )
        self._btn_close_poly.setMinimumHeight(28)
        self._btn_close_poly.setVisible(False)
        self._btn_close_poly.clicked.connect(self._on_close_polygon)
        self._btn_close_poly.setIconSize(QSize(18, 18))
        self._btn_close_poly.setIcon(self._tool_icon_for(self._btn_close_poly, "polygon"))
        tg.addWidget(self._btn_close_poly, 4, 0, 1, 2)

        # Brush and eraser sizing stays in the palette; edge snapping is a
        # frequent contextual action kept directly in the top toolbar.
        size_box = QGroupBox("Tool Size")
        self._size_box = size_box
        self._size_box.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        size_box.setMinimumWidth(0)
        size_box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        size_box.setAccessibleName("Alpha Painter tool size settings")
        size_box.setAccessibleDescription(
            "Contains brush and eraser sizes for the active drawing tool."
        )
        sg = QGridLayout(size_box)
        sg.setSpacing(4)
        brush_label = QLabel("Brush (px):")
        brush_label.setAccessibleName("Brush size label")
        brush_label.setAccessibleDescription("Label for the brush size control.")
        sg.addWidget(brush_label, 0, 0)
        self._brush_spin = QSpinBox()
        brush_label.setBuddy(self._brush_spin)
        self._brush_spin.setAccessibleName("Paint brush size (image pixels)")
        self._brush_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._brush_spin.setRange(1, 200)
        self._brush_spin.setValue(10)
        self._brush_spin.setToolTip("Brush size in image pixels for freehand, line, and shape tools.")
        self._brush_spin.valueChanged.connect(
            lambda v: self._canvas.set_brush_size(v)
        )
        sg.addWidget(self._brush_spin, 0, 1)
        eraser_label = QLabel("Eraser (px):")
        eraser_label.setAccessibleName("Eraser size label")
        eraser_label.setAccessibleDescription("Label for the eraser size control.")
        sg.addWidget(eraser_label, 0, 2)
        self._eraser_spin = QSpinBox()
        eraser_label.setBuddy(self._eraser_spin)
        self._eraser_spin.setAccessibleName("Eraser radius (image pixels)")
        self._eraser_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._eraser_spin.setRange(1, 200)
        self._eraser_spin.setValue(10)
        self._eraser_spin.setToolTip("Radius of the eraser brush in image pixels.")
        self._eraser_spin.valueChanged.connect(
            lambda v: self._canvas.set_eraser_size(v)
        )
        sg.addWidget(self._eraser_spin, 0, 3)
        stabilization_label = QLabel("Stabilization:")
        stabilization_label.setAccessibleName("Brush stabilization label")
        stabilization_label.setAccessibleDescription(
            "Label for the freehand and eraser stroke stabilization control."
        )
        sg.addWidget(stabilization_label, 1, 0)
        self._stabilization_spin = QSpinBox()
        stabilization_label.setBuddy(self._stabilization_spin)
        self._stabilization_spin.setAccessibleName("Brush stroke stabilization")
        self._stabilization_spin.setAccessibleDescription(
            "Smooths freehand brush and eraser movement. Zero follows the pointer "
            "directly; higher values smooth more but add cursor lag."
        )
        self._stabilization_spin.setRange(0, 10)
        self._stabilization_spin.setValue(0)
        self._stabilization_spin.setToolTip(
            "Smooth freehand and eraser strokes. 0 follows the pointer directly; "
            "higher values smooth more but add cursor lag."
        )
        self._stabilization_spin.valueChanged.connect(
            self._on_brush_stabilization_changed
        )
        sg.addWidget(self._stabilization_spin, 1, 1)
        self._brush_dynamics_spins = {}
        for column, (key, text, low, high, default, description) in enumerate((
            ("hardness", "Hardness %:", 0, 100, 100,
             "Controls the hard core versus soft edge of each brush dab."),
            ("opacity", "Opacity %:", 0, 100, 100,
             "Caps the coverage deposited by each brush dab."),
            ("flow", "Flow %:", 1, 100, 100,
             "Controls how much coverage each repeated dab accumulates."),
            ("spacing", "Spacing %:", 1, 100, 25,
             "Controls the distance between interpolated brush dabs."),
            ("feather", "Feather px:", 0, 100, 0,
             "Adds a soft falloff outside the brush's hardness radius."),
        )):
            row, pair = divmod(column, 2)
            label = QLabel(text)
            label.setAccessibleName(f"Brush {key} label")
            label.setAccessibleDescription(f"Label for brush {key}.")
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setValue(default)
            spin.setAccessibleName(f"Brush {key}")
            spin.setAccessibleDescription(description)
            spin.setToolTip(description)
            sg.addWidget(label, 2 + row, pair * 2)
            sg.addWidget(spin, 2 + row, pair * 2 + 1)
            self._brush_dynamics_spins[key] = spin
            spin.valueChanged.connect(
                lambda _value, k=key: self._on_brush_dynamics_changed(k)
            )
        self._brush_preset_combo = QComboBox()
        self._brush_preset_combo.setAccessibleName("Reusable brush preset")
        self._brush_preset_combo.setAccessibleDescription(
            "Select a built-in or saved brush profile."
        )
        self._brush_preset_combo.setToolTip(
            "Apply a reusable brush profile. Save Current stores the current settings."
        )
        self._brush_preset_save_btn = QPushButton("Save Current")
        self._brush_preset_save_btn.setAccessibleName("Save brush preset")
        self._brush_preset_save_btn.setAccessibleDescription(
            "Save the current brush settings as a reusable named preset."
        )
        sg.addWidget(QLabel("Brush preset:"), 5, 0)
        sg.addWidget(self._brush_preset_combo, 5, 1, 1, 2)
        sg.addWidget(self._brush_preset_save_btn, 5, 3)
        self._brush_preset_combo.currentIndexChanged.connect(
            self._apply_selected_brush_preset
        )
        self._brush_preset_save_btn.clicked.connect(self._save_brush_preset)

        # Auto-correct sits inside the Tool Size group so it is clearly
        # associated with the drawing tools and is never hidden by the
        # zone list scrolling out of view.
        self._autocorrect_chk = QCheckBox("Snap to edges")
        self._autocorrect_full_text = "Snap to edges"
        self._autocorrect_chk.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self._autocorrect_chk.setToolTip(
            "When checked, freehand and line strokes snap toward nearby strong edges after you release.\n"
            "Use it to make rough strokes hug object boundaries without painstaking tracing."
        )
        self._autocorrect_chk.setAccessibleName("Auto-correct edge snapping")
        self._autocorrect_chk.setAccessibleDescription(
            "Makes freehand and line strokes snap toward nearby edges after you release the mouse."
        )
        self._autocorrect_chk.toggled.connect(
            lambda v: self._canvas.set_autocorrect(v)
        )
        self._brush_symmetry_combo = QComboBox()
        self._brush_symmetry_combo.setAccessibleName("Brush symmetry")
        self._brush_symmetry_combo.setAccessibleDescription(
            "Mirror brush and restoration strokes horizontally, vertically, or both."
        )
        for label, value in (
            ("Off", "none"), ("Horizontal", "horizontal"),
            ("Vertical", "vertical"), ("Both", "both"),
        ):
            self._brush_symmetry_combo.addItem(label, value)
        self._brush_symmetry_combo.currentIndexChanged.connect(
            self._on_brush_symmetry_changed
        )
        self._refine_radius_spin = QSpinBox()
        self._refine_radius_spin.setRange(1, 64)
        self._refine_radius_spin.setValue(12)
        self._refine_radius_spin.setAccessibleName("Selection refinement radius")
        self._refine_radius_spin.setAccessibleDescription(
            "Maximum pixel distance for snapping a selection boundary to detected edges."
        )
        self._refine_radius_spin.valueChanged.connect(self._on_refine_options_changed)
        self._refine_threshold_spin = QSpinBox()
        self._refine_threshold_spin.setRange(1, 100)
        self._refine_threshold_spin.setValue(25)
        self._refine_threshold_spin.setAccessibleName("Selection refinement threshold")
        self._refine_threshold_spin.setAccessibleDescription(
            "Minimum detected edge strength, as a percentage, for selection refinement."
        )
        self._refine_threshold_spin.valueChanged.connect(
            self._on_refine_options_changed
        )
        context_settings = QWidget()
        context_settings_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        context_settings_layout.setContentsMargins(2, 0, 2, 0)
        context_settings_layout.setSpacing(6)
        context_settings_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        context_settings.setLayout(context_settings_layout)
        context_settings.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        context_settings.setAccessibleName("Active tool settings")
        context_settings.setAccessibleDescription(
            "Brush and eraser size, stroke stabilization, edge snapping, and tool-label display."
        )
        self._context_settings_widget = context_settings
        self._context_settings_layout = context_settings_layout
        size_box.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._autocorrect_chk.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self._tool_labels_toggle.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        context_settings_layout.addWidget(size_box)
        context_settings_layout.addWidget(self._autocorrect_chk)
        context_settings_layout.addWidget(QLabel("Symmetry:"))
        context_settings_layout.addWidget(self._brush_symmetry_combo)
        context_settings_layout.addWidget(QLabel("Refine px:"))
        context_settings_layout.addWidget(self._refine_radius_spin)
        context_settings_layout.addWidget(QLabel("Edge %:"))
        context_settings_layout.addWidget(self._refine_threshold_spin)
        tool_header.removeWidget(self._tool_labels_toggle)
        tools_layout.removeItem(tool_header)
        context_settings_layout.addWidget(self._tool_labels_toggle)
        self._tool_settings_menu = QMenu(self)
        tool_settings_action = QWidgetAction(self._tool_settings_menu)
        tool_settings_action.setDefaultWidget(context_settings)
        self._tool_settings_menu.addAction(tool_settings_action)
        self._tool_settings_btn = QToolButton()
        self._tool_settings_btn.setText("Tool settings")
        self._tool_settings_btn.setAccessibleName("Active tool settings")
        self._tool_settings_btn.setAccessibleDescription(
            "Open brush size, symmetry, edge refinement, stroke stabilization, and tool-label controls."
        )
        self._tool_settings_btn.setIcon(
            self._tool_icon_for(self._tool_settings_btn, "freehand")
        )
        self._tool_settings_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._tool_settings_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self._tool_settings_btn.setMenu(self._tool_settings_menu)
        self._tool_settings_btn.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        self._tool_settings_btn.setMinimumWidth(0)
        toolbar_main.addWidget(self._tool_settings_btn)

        # Zoom controls
        # Zoom controls are in a floating overlay on the canvas (see _zoom_overlay below).

        # Zone rows
        zones_box = QGroupBox("Alpha Zones")
        zones_box.setAccessibleName("Alpha Painter alpha zones")
        zones_box.setAccessibleDescription(
            "Contains the active zone selector, zone visibility controls, and per-zone settings."
        )
        zv = QVBoxLayout(zones_box)
        zv.setSpacing(2)

        # "Show Highlights" checkbox — master visibility for all zone overlays (item 61)
        self._btn_show_highlights = QCheckBox("\U0001f441  Show Highlights")
        self._btn_show_highlights.setChecked(False)
        self._btn_show_highlights.setToolTip(
            "Toggle visibility of all alpha-zone highlight overlays on the canvas.\n"
            "Turn off to see the image without coloured highlights and alpha labels.\n"
            "Automatically turns on when multiple alpha zones are detected in an image.\n"
            "Keyboard shortcut: H"
        )
        self._btn_show_highlights.setAccessibleName("Show all zone highlights")
        self._btn_show_highlights.setAccessibleDescription(
            "Shows or hides every alpha-zone highlight overlay on the canvas."
        )
        self._btn_show_highlights.clicked.connect(self._on_show_highlights_toggled)
        # The canvas overlay is the single visible master visibility control.
        # Keep this action for the existing H shortcut and theme registration.
        self._btn_show_highlights.hide()

        # Thin separator
        sep0 = QFrame()
        sep0.setFrameShape(QFrame.Shape.HLine)
        sep0.setFrameShadow(QFrame.Shadow.Sunken)
        sep0.setFixedHeight(1)
        zv.addWidget(sep0)

        # Active zone selector dropdown (replaces per-row Paint buttons)
        az_sel_row = QHBoxLayout()
        az_sel_row.setContentsMargins(0, 2, 0, 2)
        az_sel_row.setSpacing(4)
        active_label = QLabel("Active:")
        active_label.setAccessibleName("Active zone label")
        active_label.setAccessibleDescription("Label for the active zone selector.")
        az_sel_row.addWidget(active_label)
        self._active_zone_combo = QComboBox()
        active_label.setBuddy(self._active_zone_combo)
        self._active_zone_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._active_zone_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for i in range(SELECTIVE_ALPHA_UI_ZONE_COUNT):
            r, g, b, _ = ZONE_COLORS[i]
            self._active_zone_combo.addItem(
                self._make_zone_color_icon(r, g, b), ZONE_NAMES[i],
                userData=self._zone_ids[i],
            )
        self._active_zone_combo.setToolTip(
            "Choose the zone to edit. The selected zone becomes the active target for every drawing tool."
        )
        self._active_zone_combo.setAccessibleName("Active zone selector")
        self._active_zone_combo.setAccessibleDescription(
            "Chooses which zone the drawing tools will edit, copy, paste, rename, or clear."
        )
        self._active_zone_combo.currentIndexChanged.connect(
            lambda idx: self._on_zone_action(idx)
        )
        az_sel_row.addWidget(self._active_zone_combo)
        zv.addLayout(az_sel_row)

        self._zone_groups = ["Ungrouped"] * SELECTIVE_ALPHA_UI_ZONE_COUNT
        self._zone_layers = QTableWidget(SELECTIVE_ALPHA_UI_ZONE_COUNT, 6)
        self._zone_layers.setHorizontalHeaderLabels(
            ["Layer", "View", "Protect", "Group", "Output", "Priority"]
        )
        self._zone_layers.setAccessibleName("Alpha zone layers")
        self._zone_layers.setAccessibleDescription(
            "Lists each alpha mask with its alpha value, preview visibility, edit lock, "
            "organizational group, output enablement, and overlap priority."
        )
        self._zone_layers.setToolTip(
            "Visibility only hides the preview overlay. Output independently controls "
            "whether a zone affects saved pixels. Protect prevents edits without changing output. Higher "
            "priority values win where enabled masks overlap."
        )
        self._zone_layers.setAlternatingRowColors(True)
        self._zone_layers.setMinimumWidth(0)
        self._zone_layers.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._zone_layers.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._zone_layers.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._zone_layers.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self._zone_layers.setTabKeyNavigation(False)
        self._zone_layers.verticalHeader().hide()
        self._zone_layers.horizontalHeader().setMinimumSectionSize(18)
        self._zone_layers.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Fixed
        )
        self._zone_layers.setColumnWidth(0, 130)
        for column, width in ((1, 34), (2, 34), (3, 48), (4, 38), (5, 48)):
            self._zone_layers.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.Fixed
            )
            self._zone_layers.setColumnWidth(column, width)
        self._zone_layers.setMinimumHeight(150)
        self._zone_layer_items: list[QTableWidgetItem] = []
        self._zone_group_combos: list[QComboBox] = []
        for zone_index in range(SELECTIVE_ALPHA_UI_ZONE_COUNT):
            name_item = QTableWidgetItem()
            name_item.setData(Qt.ItemDataRole.UserRole, self._zone_ids[zone_index])
            name_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )
            name_item.setToolTip(
                "Mask thumbnail: white pixels are painted; black pixels are unpainted."
            )
            self._zone_layers.setItem(zone_index, 0, name_item)
            for column, label in (
                (1, "Show mask preview"),
                (2, "Protect mask from edits"),
                (4, "Include this zone when applying output"),
            ):
                state_item = QTableWidgetItem()
                state_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                checked = column in (1, 4)
                state_item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                state_item.setText("")
                state_item.setToolTip(label)
                if column != 4:
                    self._zone_layers.setItem(zone_index, column, state_item)
                else:
                    self._zone_layers.setItem(zone_index, column, state_item)
            priority_spin = QSpinBox()
            priority_spin.setRange(1, SELECTIVE_ALPHA_UI_ZONE_COUNT)
            priority_spin.setValue(SELECTIVE_ALPHA_UI_ZONE_COUNT - zone_index)
            priority_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            priority_spin.setAccessibleName(
                f"Overlap priority for {ZONE_NAMES[zone_index]} (higher wins)"
            )
            priority_spin.setToolTip(
                "Higher values win when enabled zone masks overlap; equal values favor the lower zone number."
            )
            priority_spin.valueChanged.connect(
                lambda value, idx=zone_index: self._on_zone_priority_changed(idx, value)
            )
            self._zone_layers.setCellWidget(zone_index, 5, priority_spin)
            group_combo = QComboBox()
            group_combo.addItem("—", "Ungrouped")
            group_combo.addItem("1", "Group 1")
            group_combo.addItem("2", "Group 2")
            group_combo.addItem("3", "Group 3")
            group_combo.setMinimumWidth(0)
            group_combo.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
            )
            group_combo.setMinimumContentsLength(1)
            group_combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            group_combo.setAccessibleName(f"Group for {ZONE_NAMES[zone_index]} layer")
            group_combo.setAccessibleDescription(
                "Assigns this layer to an organizational group without changing "
                "mask order or how overlapping zones are applied."
            )
            group_combo.setToolTip(
                "Organize related masks together. Grouping does not change draw order."
            )
            group_combo.currentTextChanged.connect(
                lambda _label, idx=zone_index, combo=group_combo:
                self._on_zone_group_changed(idx, combo.currentData())
            )
            self._zone_layers.setCellWidget(zone_index, 3, group_combo)
            self._zone_layer_items.append(name_item)
            self._zone_group_combos.append(group_combo)
        self._zone_priority_spins = [
            self._zone_layers.cellWidget(row, 5)
            for row in range(SELECTIVE_ALPHA_UI_ZONE_COUNT)
        ]
        self._zone_layers.itemChanged.connect(self._on_zone_layer_item_changed)
        self._zone_layers.currentCellChanged.connect(
            lambda row, _column, _prev_row, _prev_column:
            self._select_zone_from_layer_row(row)
        )
        self._size_zone_layer_rows()
        self._zone_advanced_toggle = QCheckBox("Advanced: show protection controls")
        self._zone_advanced_toggle.setAccessibleName("Show zone protection controls")
        self._zone_advanced_toggle.setToolTip(
            "Show the optional Protect column. Protected zones remain visible and "
            "included in output according to their separate settings."
        )
        self._zone_advanced_toggle.toggled.connect(
            lambda visible: self._zone_layers.setColumnHidden(2, not visible)
        )
        self._zone_layers.setColumnHidden(2, True)
        zv.addWidget(self._zone_advanced_toggle)
        zv.addWidget(self._zone_layers)
        self._btn_zone_add = QPushButton("Add alpha zone")
        self._btn_zone_add.setAccessibleName("Add alpha zone")
        self._btn_zone_add.setAccessibleDescription(
            "Create a new stable-ID alpha zone without changing the legacy seven zones."
        )
        self._btn_zone_add.setToolTip(
            "Add another editable zone, up to the 40-zone engine limit."
        )
        self._btn_zone_add.clicked.connect(self._add_dynamic_zone)
        zv.addWidget(self._btn_zone_add)
        self._btn_zone_duplicate = QPushButton("Duplicate into next empty layer")
        self._zone_duplicate_full_text = "Duplicate into next empty layer"
        self._btn_zone_duplicate.setMinimumWidth(0)
        self._btn_zone_duplicate.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self._btn_zone_duplicate.setAccessibleName("Duplicate active zone to next empty layer")
        self._btn_zone_duplicate.setAccessibleDescription(
            "Copies the active zone mask and alpha into the next empty layer without "
            "overwriting any existing zone."
        )
        self._btn_zone_duplicate.setToolTip(
            "Copy this mask to the next empty layer; existing painted layers are never overwritten."
        )
        self._btn_zone_duplicate.clicked.connect(self._duplicate_active_zone)
        zv.addWidget(self._btn_zone_duplicate)
        zv.addWidget(self._btn_clear_all)
        self._zone_layer_status_lbl = QLabel("")
        self._zone_layer_status_lbl.setWordWrap(True)
        self._zone_layer_status_lbl.setAccessibleName("Alpha zone layer status")
        self._zone_layer_status_lbl.setAccessibleDescription(
            "Reports the result of duplicating or protecting an alpha zone."
        )
        zv.addWidget(self._zone_layer_status_lbl)

        self._zone_coverage_lbl = QLabel("No image loaded.")
        self._zone_coverage_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._zone_coverage_lbl.setWordWrap(True)
        self._zone_coverage_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._zone_coverage_lbl.setAccessibleName("Active zone mask coverage")
        coverage_description = (
            "Geometric coverage counts nonzero mask pixels, including zero-alpha paint. "
            "Hidden overlays do not change the count. It is not opacity, effective output, "
            "or overlap composition."
        )
        self._zone_coverage_lbl.setAccessibleDescription(coverage_description)
        self._zone_coverage_lbl.setToolTip(coverage_description)
        zv.addWidget(self._zone_coverage_lbl)

        label_options = QGroupBox()
        label_layout = QVBoxLayout(label_options)
        label_layout.setContentsMargins(2, 2, 2, 2)
        size_label = QLabel("Size (pt):")
        self._alpha_label_size_spin = QSpinBox()
        size_label.setBuddy(self._alpha_label_size_spin)
        self._alpha_label_size_spin.setRange(8, 24)
        self._alpha_label_size_spin.setValue(10)
        self._alpha_label_size_spin.setAccessibleName("Alpha label font size")
        size_tip = (
            "Base point size for canvas alpha labels. Zoom changes their size within bounds; "
            "the application font size is a minimum. Preview only."
        )
        self._alpha_label_size_spin.setToolTip(size_tip)
        self._alpha_label_size_spin.setAccessibleDescription(size_tip)
        self._alpha_label_size_spin.valueChanged.connect(lambda value: self._canvas.set_alpha_label_size(value))
        label_layout.addWidget(size_label)
        label_layout.addWidget(self._alpha_label_size_spin)
        self._alpha_label_background_chk = QCheckBox("Background")
        background_tip = "Draw white alpha values on a solid black background in the canvas preview."
        self._alpha_label_background_chk.setToolTip(background_tip)
        self._alpha_label_background_chk.setAccessibleName("Alpha label solid background")
        self._alpha_label_background_chk.setAccessibleDescription(background_tip)
        self._alpha_label_background_chk.toggled.connect(
            lambda checked: self._canvas.set_alpha_label_background(checked)
        )
        label_layout.addWidget(self._alpha_label_background_chk)
        self._alpha_label_selected_chk = QCheckBox("Active only")
        selected_tip = (
            "Show alpha labels only for the active zone, if it is visible. "
            "The Show α values control must also be on. Preview only."
        )
        self._alpha_label_selected_chk.setToolTip(selected_tip)
        self._alpha_label_selected_chk.setAccessibleName("Alpha labels for active zone only")
        self._alpha_label_selected_chk.setAccessibleDescription(selected_tip)
        self._alpha_label_selected_chk.toggled.connect(
            lambda checked: self._canvas.set_alpha_label_selected_only(checked)
        )
        label_layout.addWidget(self._alpha_label_selected_chk)
        self._label_options_toggle = self._add_collapsible_section(zv, "Labels", label_options)

        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.HLine)
        sep1.setFrameShadow(QFrame.Shadow.Sunken)
        sep1.setFixedHeight(1)
        zv.addWidget(sep1)

        self._zone_rows: list[_ZoneRow] = []
        self._ze_cur_idx: int = 0

        ze_frame = QFrame()
        ze_frame.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        ze_frame.setStyleSheet("QFrame { border: 1px solid #444; border-radius: 4px; padding: 2px; }")
        ze_vlay = QVBoxLayout(ze_frame)
        ze_vlay.setSpacing(4)
        ze_vlay.setContentsMargins(4, 4, 4, 4)

        # Row 1: color swatch + name label + alpha spinbox
        ze_row1 = QHBoxLayout()
        ze_row1.setSpacing(4)
        self._ze_swatch_btn = QPushButton()
        self._ze_swatch_btn.setFlat(True)
        self._ze_swatch_btn.setFixedSize(18, 18)
        self._ze_swatch_btn.setStyleSheet(
            "background:#ff4444;border:1px solid #666;border-radius:3px;padding:0;"
        )
        self._ze_swatch_btn.setToolTip("Click to choose a colour for this zone")
        self._ze_swatch_btn.setAccessibleName("Choose active zone overlay color")
        self._ze_swatch_btn.setAccessibleDescription(
            "Opens a colour picker to change the active zone overlay colour."
        )
        ze_row1.addWidget(self._ze_swatch_btn)
        self._ze_name_edit = QLineEdit(ZONE_NAMES[0])
        self._ze_name_edit.setAccessibleName("Active zone name")
        self._ze_name_edit.setPlaceholderText("Zone name…")
        self._ze_name_edit.setToolTip(
            "Custom name for this zone.\n"
            "Leave blank to keep the auto-derived colour name.\n"
            "Press Enter or Tab to confirm."
        )
        self._ze_name_edit.setAccessibleDescription(
            "Renames the active zone without changing its paint or alpha value."
        )
        self._ze_name_edit.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        ze_row1.addWidget(self._ze_name_edit)
        zone_alpha_label = QLabel("α:")
        zone_alpha_label.setAccessibleName("Zone alpha label")
        zone_alpha_label.setAccessibleDescription("Label for the active zone alpha spin box.")
        ze_row1.addWidget(zone_alpha_label)
        self._ze_alpha_spin = QSpinBox()
        zone_alpha_label.setBuddy(self._ze_alpha_spin)
        self._ze_alpha_spin.setAccessibleName("Active zone alpha (0–255)")
        self._ze_alpha_spin.setAccessibleDescription(
            "Sets the transparency level used for target output alpha on pixels "
            "covered by the active zone. "
            "This is distinct from mask coverage and highlight overlay opacity. "
            "0 is transparent; 255 is opaque."
        )
        self._ze_alpha_spin.setToolTip(
            "Target output alpha written to covered pixels; not mask coverage or "
            "highlight overlay opacity. 0 is transparent; 255 is opaque."
        )
        self._ze_alpha_spin.setRange(0, 255)
        self._ze_alpha_spin.setValue(128)
        self._ze_alpha_spin.setMinimumWidth(62)
        ze_row1.addWidget(self._ze_alpha_spin)
        ze_vlay.addLayout(ze_row1)

        # Row 2: Clear button
        self._ze_clear_btn = QPushButton("🗑  Clear")
        self._ze_clear_btn.setAccessibleName("Clear active zone")
        self._ze_clear_btn.setAccessibleDescription(
            "Clears the active zone's painted area without changing its name or alpha value."
        )
        ze_vlay.addWidget(self._ze_clear_btn)

        # Row 3: Copy + Paste buttons
        ze_row3 = QHBoxLayout()
        ze_row3.setSpacing(4)
        self._ze_copy_btn = QPushButton("Copy Zone")
        self._ze_copy_btn.setAccessibleName("Copy active zone to clipboard")
        self._ze_paste_btn = QPushButton("Paste Zone")
        self._ze_paste_btn.setAccessibleName("Paste active zone from clipboard")
        self._ze_copy_btn.setAccessibleDescription(
            "Copies the active zone into the zone clipboard so it can be pasted into another zone."
        )
        self._ze_paste_btn.setAccessibleDescription(
            "Pastes the copied zone from the zone clipboard into the active zone."
        )
        self._ze_paste_btn.setEnabled(False)
        ze_row3.addWidget(self._ze_copy_btn)
        ze_row3.addWidget(self._ze_paste_btn)
        ze_vlay.addLayout(ze_row3)

        sizing_label = QLabel("Paste sizing:")
        sizing_label.setWordWrap(True)
        self._paste_sizing_combo = QComboBox()
        sizing_label.setBuddy(self._paste_sizing_combo)
        self._paste_sizing_combo.setAccessibleName("Paste sizing")
        sizing_help = (
            "Choose how pasted or imported zones fit the image. Fit adds zero padding; "
            "Fill crops; Center uses the original size. Odd extra pixels go on the "
            "right or bottom. Single-zone paste keeps its alpha; "
            "full layouts and shared imports also restore their stored alpha values. "
            "This choice lasts only for this session."
        )
        self._paste_sizing_combo.setAccessibleDescription(sizing_help)
        self._paste_sizing_combo.setToolTip(sizing_help)
        self._paste_sizing_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._paste_sizing_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for label, value in (
            ("Stretch to image", "stretch"),
            ("Fit preserve aspect centered", "fit"),
            ("Fill preserve aspect centered", "fill"),
            ("Center original size", "center"),
        ):
            self._paste_sizing_combo.addItem(label, value)
        ze_vlay.addWidget(sizing_label)
        ze_vlay.addWidget(self._paste_sizing_combo)
        mode_label = QLabel("Single-zone paste mode:")
        mode_label.setWordWrap(True)
        self._paste_mode_combo = QComboBox()
        mode_label.setBuddy(self._paste_mode_combo)
        self._paste_mode_combo.setAccessibleName("Single-zone paste mode")
        mode_help = (
            "Replace overwrites the destination mask. Add coverage retains existing "
            "paint and adds the sized source where the destination is empty. "
            "Single-zone alpha is unchanged. Full and shared layout pastes are "
            "unaffected. Session only; default Replace."
        )
        self._paste_mode_combo.setAccessibleDescription(mode_help)
        self._paste_mode_combo.setToolTip(mode_help)
        self._paste_mode_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._paste_mode_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._paste_mode_combo.addItem("Replace", "replace")
        self._paste_mode_combo.addItem("Add coverage", "add")
        ze_vlay.addWidget(mode_label)
        ze_vlay.addWidget(self._paste_mode_combo)
        self._paste_preview_check = QCheckBox("Preview paste")
        self._paste_preview_check.setAccessibleName("Preview single-zone paste")
        preview_help = (
            "Optional for clipboard, single-zone slots and shared single-zone pastes. "
            "Full-layout and shared-layout pastes are not previewed. Session only; default off."
        )
        self._paste_preview_check.setAccessibleDescription(preview_help)
        self._paste_preview_check.setToolTip(preview_help)
        ze_vlay.addWidget(self._paste_preview_check)
        preview_note = QLabel("Mode and preview apply only to single zones; full and shared layouts paste unchanged and immediately.")
        preview_note.setWordWrap(True)
        ze_vlay.addWidget(preview_note)
        self._paste_preview_open = False

        zv.addWidget(ze_frame)
        self._zone_section_toggle = self._add_collapsible_section(
            lv, "Alpha Zones", zones_box
        )
        self._zone_section_toggle.setChecked(True)

        # ── Saved Masks Collection ─────────────────────────────────────────
        # Compact dropdown-based slot chooser.  Slots survive image changes so
        # the user can copy zones from one image and paste onto another.
        # The user can grow the list with "＋ Add Slot".
        _MASK_SLOT_INIT = self._MASK_SLOT_INIT
        self._mask_slots: list[Optional[np.ndarray]] = [None] * _MASK_SLOT_INIT
        self._mask_slot_info: list[str] = ["(empty)"] * _MASK_SLOT_INIT
        self._mask_slot_names: list[str] = [""] * _MASK_SLOT_INIT

        slots_box = QGroupBox("Single-Zone Slots")
        slots_box.setAccessibleName("Alpha Painter single-zone slots")
        slots_box.setAccessibleDescription(
            "Stores reusable copies of one painted zone at a time for later paste, rename, or clear operations."
        )
        sv = QVBoxLayout(slots_box)
        sv.setSpacing(4)
        sv.setContentsMargins(4, 4, 4, 4)

        # Short description so users know what this section is for
        _sz_hint = QLabel(
            "Save and paste one painted zone at a time.\n"
            "Keep reusable zone shapes ready for the active zone."
        )
        _sz_hint.setProperty("toolGuidance", True)
        _sz_hint.setWordWrap(True)
        _sz_hint.setAccessibleName("Single-zone slot guidance")
        _sz_hint.setAccessibleDescription(
            "Explains how single-zone slots store one painted zone at a time for later reuse."
        )
        sv.addWidget(_sz_hint)

        # Slot selector row (combo on its own row so the name shows in full)
        sel_row = QHBoxLayout()
        sel_row.setSpacing(4)
        slot_label = QLabel("Slot:")
        slot_label.setAccessibleName("Single-zone slot label")
        slot_label.setAccessibleDescription("Label for the single-zone slot selector.")
        sel_row.addWidget(slot_label)
        self._slot_combo = QComboBox()
        slot_label.setBuddy(self._slot_combo)
        self._slot_combo.setAccessibleName("Single-zone slot selector")
        self._slot_combo.setAccessibleDescription(
            "Chooses which single-zone slot will store, paste, rename, or clear one painted zone."
        )
        self._slot_combo.setToolTip(
            "Choose the single-zone slot used to save or restore one painted zone.\n"
            "This keeps a reusable zone ready for later use."
        )
        self._slot_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._slot_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for i in range(_MASK_SLOT_INIT):
            self._slot_combo.addItem(f"Slot {i + 1}  —  (empty)")
        self._slot_combo.currentIndexChanged.connect(self._on_slot_selected)
        sel_row.addWidget(self._slot_combo)
        sv.addLayout(sel_row)

        # Add / Delete buttons on a separate row so neither is cut off
        slot_btn_row = QHBoxLayout()
        slot_btn_row.setSpacing(4)
        self._btn_slot_add = QPushButton("＋ Add Slot")
        self._btn_slot_add.setMinimumHeight(26)
        self._btn_slot_add.setToolTip(
            "Add a new empty slot to the list.\n"
            "Useful when all existing slots are in use."
        )
        self._btn_slot_add.clicked.connect(self._on_slot_add)
        slot_btn_row.addWidget(self._btn_slot_add)

        self._btn_slot_del = QPushButton("✕ Delete Slot")
        self._btn_slot_del.setMinimumHeight(26)
        self._btn_slot_del.setToolTip(
            "Delete the currently selected single-zone slot from the list.\n"
            "Any painted zone stored in it will be lost; occupied slots require confirmation."
        )
        self._btn_slot_del.clicked.connect(self._on_slot_del)
        slot_btn_row.addWidget(self._btn_slot_del)
        sv.addLayout(slot_btn_row)

        # Status label for the selected slot
        self._slot_info_lbl = QLabel(self._empty_single_zone_slot_text())
        self._slot_info_lbl.setProperty("toolGuidance", True)
        self._slot_info_lbl.setWordWrap(True)
        self._slot_info_lbl.setAccessibleName("Single-zone slot status")
        self._slot_info_lbl.setAccessibleDescription(
            "Shows the selected single-zone slot's stored zone summary and whether it is empty or ready to paste."
        )
        sv.addWidget(self._slot_info_lbl)

        self._slot_dimensions_lbl = QLabel()
        self._slot_dimensions_lbl.setWordWrap(True)
        self._slot_dimensions_lbl.setAccessibleName("Saved single-zone mask dimensions")
        sv.addWidget(self._slot_dimensions_lbl)
        self._slot_thumbnail = QLabel()
        self._slot_thumbnail.setAccessibleName("Saved single-zone mask thumbnail")
        self._slot_thumbnail.setAccessibleDescription(
            "Mask coverage thumbnail, not the image or zone alpha. White is masked; "
            "black is unmasked. Downsampling may hide small details."
        )
        self._slot_thumbnail.hide()
        sv.addWidget(self._slot_thumbnail, alignment=Qt.AlignmentFlag.AlignLeft)
        self._slot_thumbnail_note = QLabel()
        self._slot_thumbnail_note.setWordWrap(True)
        self._slot_thumbnail_note.setProperty("toolGuidance", True)
        sv.addWidget(self._slot_thumbnail_note)

        # Row 1: Save | Paste
        act_row = QHBoxLayout()
        act_row.setSpacing(4)
        self._btn_slot_save = QPushButton("💾  Save Zone")
        self._btn_slot_save.setMinimumHeight(26)
        self._btn_slot_save.setToolTip(
            "Save the active zone into the selected slot.\n"
            "Replacing a previously saved zone requires confirmation."
        )
        self._btn_slot_save.clicked.connect(self._on_save_to_slot_current)
        act_row.addWidget(self._btn_slot_save)

        self._btn_slot_paste = QPushButton("📌  Paste Zone")
        self._btn_slot_paste.setMinimumHeight(26)
        self._btn_slot_paste.setEnabled(False)
        self._btn_slot_paste.setToolTip(
            "Paste the zone stored in the selected slot into the currently active zone,\n"
            "using the selected single-zone paste mode."
        )
        self._btn_slot_paste.clicked.connect(self._on_paste_from_slot_current)
        act_row.addWidget(self._btn_slot_paste)
        sv.addLayout(act_row)

        # Row 2: Rename | Clear
        rename_row = QHBoxLayout()
        rename_row.setSpacing(4)
        self._btn_slot_rename = QPushButton("✏  Rename")
        self._btn_slot_rename.setMinimumHeight(26)
        self._btn_slot_rename.setToolTip(
            "Give the selected slot a custom name so you can identify it easily."
        )
        self._btn_slot_rename.clicked.connect(self._on_slot_rename)
        rename_row.addWidget(self._btn_slot_rename)

        self._btn_slot_clear = QPushButton("✕  Clear")
        self._btn_slot_clear.setMinimumHeight(26)
        self._btn_slot_clear.setToolTip(
            "Erase the zone stored in the selected slot.\n"
            "The slot stays in the list; clearing an occupied slot requires confirmation."
        )
        self._btn_slot_clear.clicked.connect(self._on_clear_slot_current)
        rename_row.addWidget(self._btn_slot_clear)
        sv.addLayout(rename_row)

        self._single_slots_toggle = self._add_collapsible_section(lv, "Zone Slots", slots_box)

        # ── Copy / Paste all zones ──────────────────────────────────────────
        all_zones_box = QGroupBox("📋 Full Layout Slots")
        all_zones_box.setAccessibleName("Alpha Painter full zone layout slots")
        all_zones_box.setAccessibleDescription(
            "Stores complete zone layouts so every painted zone can be copied and restored together."
        )
        azv = QVBoxLayout(all_zones_box)
        azv.setSpacing(4)
        azv.setContentsMargins(4, 4, 4, 4)

        # Short description so users know what this section is for
        _az_hint = QLabel(
            "Copy or restore every painted zone at once.\n"
            "Each slot stores one full zone layout you can reuse on another image."
        )
        _az_hint.setProperty("toolGuidance", True)
        _az_hint.setWordWrap(True)
        _az_hint.setAccessibleName("Full zone layout guidance")
        _az_hint.setAccessibleDescription(
            "Explains how full zone layout slots store and restore every painted zone together."
        )
        azv.addWidget(_az_hint)

        # Slot selector row (combo on its own row so the name shows in full)
        az_sel_row2 = QHBoxLayout()
        az_sel_row2.setSpacing(4)
        layout_slot_label = QLabel("Slot:")
        layout_slot_label.setAccessibleName("Full zone layout slot label")
        layout_slot_label.setAccessibleDescription("Label for the full zone layout slot selector.")
        az_sel_row2.addWidget(layout_slot_label)
        self._az_slot_combo = QComboBox()
        layout_slot_label.setBuddy(self._az_slot_combo)
        self._az_slot_combo.setAccessibleName("Full zone layout slot")
        self._az_slot_combo.setAccessibleDescription(
            "Chooses which full zone layout slot will store, paste, rename, or clear every painted zone together."
        )
        self._az_slot_combo.setToolTip(
            "Choose the full zone layout slot used to save or restore every painted zone.\n"
            "This keeps a complete layout ready for reuse on another image."
        )
        self._az_slot_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._az_slot_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        for i in range(len(self._az_slots)):
            self._az_slot_combo.addItem(f"Slot {i + 1}  —  (empty)")
        self._az_slot_combo.currentIndexChanged.connect(self._on_az_slot_selected)
        az_sel_row2.addWidget(self._az_slot_combo)
        azv.addLayout(az_sel_row2)

        # Add / Delete buttons on a separate row so neither is cut off
        az_slot_btn_row = QHBoxLayout()
        az_slot_btn_row.setSpacing(4)
        self._btn_az_slot_add = QPushButton("＋ Add Slot")
        self._btn_az_slot_add.setMinimumHeight(26)
        self._btn_az_slot_add.setToolTip(
            "Add a new empty full zone layout slot to the list."
        )
        self._btn_az_slot_add.clicked.connect(self._on_az_slot_add)
        az_slot_btn_row.addWidget(self._btn_az_slot_add)

        self._btn_az_slot_del = QPushButton("✕ Delete Slot")
        self._btn_az_slot_del.setMinimumHeight(26)
        self._btn_az_slot_del.setToolTip(
            "Delete the currently selected full zone layout slot from the list.\n"
            "Any saved zone layout stored in it will be lost."
        )
        self._btn_az_slot_del.clicked.connect(self._on_az_slot_del)
        az_slot_btn_row.addWidget(self._btn_az_slot_del)
        azv.addLayout(az_slot_btn_row)

        self._az_slot_info_lbl = QLabel(self._empty_full_layout_slot_text())
        self._az_slot_info_lbl.setProperty("toolGuidance", True)
        self._az_slot_info_lbl.setWordWrap(True)
        self._az_slot_info_lbl.setAccessibleName("Full zone layout slot status")
        self._az_slot_info_lbl.setAccessibleDescription(
            "Shows the selected full zone layout slot's stored zone summary and whether it is empty or ready to restore."
        )
        azv.addWidget(self._az_slot_info_lbl)

        # Row 1: Copy All | Paste All
        az_act_row = QHBoxLayout()
        az_act_row.setSpacing(4)
        self._btn_copy_all_zones = QPushButton("Copy All Zones")
        self._btn_copy_all_zones.setMinimumHeight(26)
        self._btn_copy_all_zones.setToolTip(
            "Copy ALL painted zones into the selected slot.\n"
            "Save the masks and their alpha values so you can restore them later,\n"
            "even on a different image."
        )
        self._btn_copy_all_zones.clicked.connect(self._on_copy_all_zones)
        az_act_row.addWidget(self._btn_copy_all_zones)

        self._btn_paste_all_zones = QPushButton("Paste All Zones")
        self._btn_paste_all_zones.setMinimumHeight(26)
        self._btn_paste_all_zones.setEnabled(False)
        self._btn_paste_all_zones.setToolTip(
            "Paste all zones from the selected slot back onto the current image.\n"
            "Paste sizing controls mask placement; saved alpha values are restored."
        )
        self._btn_paste_all_zones.clicked.connect(self._on_paste_all_zones)
        az_act_row.addWidget(self._btn_paste_all_zones)
        azv.addLayout(az_act_row)

        # Row 2: Rename | Clear
        az_rename_row = QHBoxLayout()
        az_rename_row.setSpacing(4)
        self._btn_az_slot_rename = QPushButton("✏  Rename")
        self._btn_az_slot_rename.setMinimumHeight(26)
        self._btn_az_slot_rename.setToolTip(
            "Give the selected full zone layout slot a custom name."
        )
        self._btn_az_slot_rename.clicked.connect(self._on_az_slot_rename)
        az_rename_row.addWidget(self._btn_az_slot_rename)

        self._btn_az_slot_clear = QPushButton("✕  Clear")
        self._btn_az_slot_clear.setMinimumHeight(26)
        self._btn_az_slot_clear.setToolTip(
            "Erase the zone layout stored in the selected slot."
        )
        self._btn_az_slot_clear.clicked.connect(self._on_az_slot_clear)
        az_rename_row.addWidget(self._btn_az_slot_clear)
        azv.addLayout(az_rename_row)

        for control, name in (
            (self._btn_slot_add, "Add single-zone slot"),
            (self._btn_slot_del, "Delete single-zone slot"),
            (self._btn_slot_save, "Save active zone to slot"),
            (self._btn_slot_paste, "Paste zone from slot into active zone"),
            (self._btn_slot_rename, "Rename single-zone slot"),
            (self._btn_slot_clear, "Clear single-zone slot"),
            (self._btn_az_slot_add, "Add full zone layout slot"),
            (self._btn_az_slot_del, "Delete full zone layout slot"),
            (self._btn_copy_all_zones, "Save all zones to layout slot"),
            (self._btn_paste_all_zones, "Restore all zones from layout slot"),
            (self._btn_az_slot_rename, "Rename full zone layout slot"),
            (self._btn_az_slot_clear, "Clear full zone layout slot"),
        ):
            control.setAccessibleName(name)
            if control is self._btn_slot_add:
                control.setAccessibleDescription(
                    "Adds a new empty single-zone slot so you can store one painted zone."
                )
            elif control is self._btn_slot_del:
                control.setAccessibleDescription(
                    "Deletes the selected single-zone slot and any painted zone stored in it."
                )
            elif control is self._btn_slot_save:
                control.setAccessibleDescription(
                    "Saves the currently active zone into the selected single-zone slot."
                )
            elif control is self._btn_slot_paste:
                control.setAccessibleDescription(
                    "Restores the selected single-zone slot into the active zone on the canvas."
                )
            elif control is self._btn_slot_rename:
                control.setAccessibleDescription(
                    "Lets you change the selected single-zone slot name."
                )
            elif control is self._btn_slot_clear:
                control.setAccessibleDescription(
                    "Removes the stored zone from the selected single-zone slot without deleting the slot itself."
                )
            elif control is self._btn_az_slot_add:
                control.setAccessibleDescription(
                    "Adds an empty full zone layout slot for storing all painted zones together."
                )
            elif control is self._btn_az_slot_del:
                control.setAccessibleDescription(
                    "Deletes the selected full zone layout slot and the whole zone layout stored inside it."
                )
            elif control is self._btn_copy_all_zones:
                control.setAccessibleDescription(
                    "Saves every painted zone into the selected full zone layout slot."
                )
            elif control is self._btn_paste_all_zones:
                control.setAccessibleDescription(
                    "Restores every painted zone from the selected full zone layout slot back onto the canvas."
                )
            elif control is self._btn_az_slot_rename:
                control.setAccessibleDescription(
                    "Lets you change the selected full zone layout slot name."
                )
            elif control is self._btn_az_slot_clear:
                control.setAccessibleDescription(
                    "Removes the stored layout from the selected full zone layout slot without deleting the slot."
                )
            else:
                control.setAccessibleDescription(control.toolTip())

        self._layout_slots_toggle = self._add_collapsible_section(lv, "Layout Slots", all_zones_box)

        # ── Import from Alpha & RGBA Adjuster Tool ─────────────────────────
        # When the user right-clicks the compare preview in the Alpha &
        # RGBA Adjuster tab and selects "Copy zones → Alpha Painter tool",
        # the zone data is deposited here so the user can import it into the
        # painting canvas with a single button click.
        import_box = QGroupBox("Import Shared Zones")
        import_box.setAccessibleName("Alpha Painter shared zone import")
        import_box.setAccessibleDescription(
            "Imports shared zones from Alpha Fixer, then lets you bring them onto the canvas, save them to a full zone layout slot, or copy one zone to the zone clipboard for reuse."
        )
        iv = QVBoxLayout(import_box)
        iv.setContentsMargins(10, 8, 10, 8)
        iv.setSpacing(8)

        import_note = QLabel(
            "Import shared zones from Alpha Fixer, then bring them onto the canvas, save them to a full zone layout slot, or copy one zone to the zone clipboard for quick reuse."
        )
        import_note.setWordWrap(True)
        import_note.setProperty("toolGuidance", True)
        import_note.setToolTip(self._shared_zone_import_instructions())
        import_note.setAccessibleName("Shared zone import guidance")
        import_note.setAccessibleDescription(
            "Explains how to import shared zones, send them to the canvas, save them to a full zone layout slot, or copy one zone to the zone clipboard."
        )
        iv.addWidget(import_note)

        self._import_shared_status = QLabel("")
        self._import_shared_status.setWordWrap(True)
        self._import_shared_status.setProperty("toolGuidance", True)
        self._import_shared_status.setToolTip(self._shared_zone_import_instructions())
        self._import_shared_status.setAccessibleName("Shared zone import status")
        self._import_shared_status.setAccessibleDescription(
            "Confirms shared-zone transfer, import, saving to a full zone layout slot, "
            "and copying to the zone clipboard."
        )
        self._import_shared_status.hide()
        iv.addWidget(self._import_shared_status)

        self._use_shared_alpha = QCheckBox(
            "Restore reference alpha over painted zones"
        )
        self._use_shared_alpha.setAccessibleName("Use shared reference alpha")
        self._use_shared_alpha.setAccessibleDescription(
            "When applying, restore exact reference alpha values on painted, enabled zones."
        )
        self._use_shared_alpha.setEnabled(False)
        iv.addWidget(self._use_shared_alpha)
        self._btn_load_reference_alpha = QPushButton("Load ref…")
        self._btn_load_reference_alpha.setAccessibleName("Load external reference texture")
        self._btn_load_reference_alpha.setAccessibleDescription(
            "Loads a texture alpha channel, or grayscale values when the image "
            "has no alpha channel, as the reference for comparison and restoration."
        )
        self._btn_load_reference_alpha.clicked.connect(self._load_reference_alpha_file)
        iv.addWidget(self._btn_load_reference_alpha)
        self._reference_alpha_source_lbl = QLabel("No external reference loaded")
        self._reference_alpha_source_lbl.setWordWrap(True)
        self._reference_alpha_source_lbl.setAccessibleName("Reference alpha source")
        iv.addWidget(self._reference_alpha_source_lbl)
        self._reference_brush_check = QCheckBox(
            "Restore alpha with Restore brush"
        )
        self._reference_brush_check.setAccessibleName(
            "Restore reference alpha with brush"
        )
        self._reference_brush_check.setAccessibleDescription(
            "Uses Restore brush strokes as a separate localized reference-alpha mask, "
            "without erasing zone coverage."
        )
        self._reference_brush_check.setToolTip(
            "When the Restore brush is selected, paint a localized reference-alpha restoration area. "
            "This does not erase zone coverage."
        )
        self._reference_brush_check.setEnabled(False)
        self._reference_brush_check.toggled.connect(
            self._set_reference_restore_brush_enabled
        )
        iv.addWidget(self._reference_brush_check)
        self._reference_restore_status = QLabel(
            "Reference restore coverage: 0 px (0.0%)"
        )
        self._reference_restore_status.setAccessibleName(
            "Reference restore mask coverage"
        )
        self._reference_restore_status.setAccessibleDescription(
            "Reports pixels covered by the localized reference restoration mask; "
            "this is mask coverage, not the target alpha value or preview highlight opacity."
        )
        iv.addWidget(self._reference_restore_status)
        self._reference_alpha_advanced_toggle = QPushButton(
            "Ref. alpha"
        )
        self._reference_alpha_advanced_toggle.setCheckable(True)
        self._reference_alpha_advanced_toggle.setAccessibleName(
            "Show reference alpha placement options"
        )
        iv.addWidget(self._reference_alpha_advanced_toggle)
        self._reference_alpha_advanced = QWidget()
        reference_layout = QVBoxLayout(self._reference_alpha_advanced)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_form = QGridLayout()
        self._reference_alpha_placement = QComboBox()
        self._reference_alpha_placement.addItem("Fit (preserve aspect)", "fit")
        self._reference_alpha_placement.addItem("Fill (crop to canvas)", "fill")
        self._reference_alpha_placement.addItem("Stretch", "stretch")
        self._reference_alpha_placement.addItem("Native pixels", "native")
        self._reference_alpha_placement.setAccessibleName(
            "Reference alpha placement"
        )
        self._reference_alpha_offset_x = QSpinBox()
        self._reference_alpha_offset_y = QSpinBox()
        for label, control in (
            ("Horizontal offset", self._reference_alpha_offset_x),
            ("Vertical offset", self._reference_alpha_offset_y),
        ):
            control.setRange(-8192, 8192)
            control.setAccessibleName(label)
        self._reference_alpha_resampling = QComboBox()
        self._reference_alpha_resampling.addItem("Nearest (exact values)", "nearest")
        self._reference_alpha_resampling.addItem("Smooth", "smooth")
        self._reference_alpha_resampling.setAccessibleName(
            "Reference alpha resampling"
        )
        reference_form.addWidget(QLabel("Placement"), 0, 0)
        reference_form.addWidget(self._reference_alpha_placement, 0, 1)
        reference_form.addWidget(QLabel("Offset X"), 1, 0)
        reference_form.addWidget(self._reference_alpha_offset_x, 1, 1)
        reference_form.addWidget(QLabel("Offset Y"), 2, 0)
        reference_form.addWidget(self._reference_alpha_offset_y, 2, 1)
        reference_form.addWidget(QLabel("Resampling"), 3, 0)
        reference_form.addWidget(self._reference_alpha_resampling, 3, 1)
        reference_layout.addLayout(reference_form)
        self._btn_preview_alpha_difference = QPushButton(
            "Preview transparency difference"
        )
        self._btn_preview_alpha_difference.setAccessibleName(
            "Preview reference alpha difference"
        )
        self._btn_preview_alpha_difference.setEnabled(False)
        self._btn_preview_alpha_difference.clicked.connect(
            self._preview_reference_alpha_difference
        )
        reference_layout.addWidget(self._btn_preview_alpha_difference)
        self._reference_alpha_advanced.hide()
        self._reference_alpha_advanced_toggle.toggled.connect(
            self._reference_alpha_advanced.setVisible
        )
        iv.addWidget(self._reference_alpha_advanced_toggle)
        iv.addWidget(self._reference_alpha_advanced)

        self._btn_import_shared = QPushButton("Import")
        self._btn_import_shared.setEnabled(False)
        self._btn_import_shared.setToolTip(
            "Import the shared zones from Alpha Fixer into the Alpha Painter canvas.\n\n"
            "Each detected alpha value becomes its own editable zone on the canvas, ready to refine, save to a full zone layout slot, or reuse from the zone clipboard."
        )
        self._btn_import_shared.setAccessibleName("Import shared zones to canvas")
        self._btn_import_shared.setAccessibleDescription(
            "Imports shared zones from Alpha Fixer into the Alpha Painter canvas and turns them into editable zones you can refine, save to a full zone layout slot, or copy to the zone clipboard."
        )
        self._btn_import_shared.clicked.connect(self._on_import_shared_zones)
        iv.addWidget(self._btn_import_shared)

        # Item 22: save ALL shared zones into the current full-layout slot
        self._btn_import_to_az_slot = QPushButton("Save Layout")
        self._btn_import_to_az_slot.setMinimumHeight(26)
        self._btn_import_to_az_slot.setEnabled(False)
        self._btn_import_to_az_slot.setToolTip(
            "Save every shared zone into the selected full zone layout slot.\n\n"
            "Use this when you want to reuse the whole zone layout on another image later."
        )
        self._btn_import_to_az_slot.setAccessibleName("Save shared zones to full zone layout slot")
        self._btn_import_to_az_slot.setAccessibleDescription(
            "Saves every shared zone into the selected full zone layout slot so the layout can be reused later."
        )
        self._btn_import_to_az_slot.clicked.connect(self._on_import_to_az_slot)
        iv.addWidget(self._btn_import_to_az_slot)

        # Item 23: copy one shared zone to the zone clipboard
        self._btn_import_zone_to_clipboard = QPushButton("Copy Zone")
        self._btn_import_zone_to_clipboard.setMinimumHeight(26)
        self._btn_import_zone_to_clipboard.setEnabled(False)
        self._btn_import_zone_to_clipboard.setToolTip(
            "Copy one shared zone into the Alpha Painter zone clipboard.\n"
            "If several zones are ready, you can pick which one to copy.\n\n"
            "Then paste it into the active zone below with 'Paste Zone'."
        )
        self._btn_import_zone_to_clipboard.setAccessibleName("Copy one shared zone to Alpha Painter zone clipboard")
        self._btn_import_zone_to_clipboard.setAccessibleDescription(
            "Copies one shared zone into the Alpha Painter zone clipboard so it can be pasted into the active zone or reused later."
        )
        self._btn_import_zone_to_clipboard.clicked.connect(self._on_import_zone_to_clipboard)
        iv.addWidget(self._btn_import_zone_to_clipboard)

        self._import_toggle = self._add_collapsible_section(lv, "Import Zones", import_box)

        # Internal storage for zones received from the Alpha tool.
        self._shared_zones: list[tuple[int, "np.ndarray"]] = []

        lv.addStretch()

        # Split the icon rail from the zone inspector.
        palette_panel = QWidget()
        palette_layout = QVBoxLayout(palette_panel)
        palette_layout.setContentsMargins(1, 2, 1, 2)
        palette_layout.setSpacing(3)
        palette_layout.addWidget(tools_box)
        palette_layout.addStretch(1)
        palette_scroll = QScrollArea()
        palette_scroll.setWidget(palette_panel)
        palette_scroll.setWidgetResizable(True)
        palette_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        palette_scroll.setObjectName("painterToolPalette")
        palette_scroll.setAccessibleName("Alpha Painter tool palette")
        palette_scroll.setAccessibleDescription(
            "Choose a drawing tool from the narrow icon toolbar."
        )
        palette_scroll.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
        )
        palette_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        palette_scroll.setMinimumWidth(150)
        palette_scroll.setMaximumWidth(150)
        self._palette_scroll = palette_scroll

        # Keep the active zone and alpha visible while the inspector tabs change.
        inspector_panel = QWidget()
        inspector_layout = QVBoxLayout(inspector_panel)
        inspector_layout.setContentsMargins(2, 2, 2, 2)
        inspector_layout.setSpacing(4)
        active_zone_card = QGroupBox("Active Zone")
        active_zone_card.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        active_zone_card.setMinimumWidth(0)
        self._active_zone_card = active_zone_card
        active_zone_layout = QVBoxLayout(active_zone_card)
        active_zone_layout.setContentsMargins(4, 4, 4, 4)
        active_zone_layout.setSpacing(2)
        zv.removeItem(az_sel_row)
        ze_vlay.removeItem(ze_row1)
        active_zone_layout.addLayout(az_sel_row)
        active_zone_layout.addLayout(ze_row1)
        inspector_layout.addWidget(active_zone_card)
        zv.removeWidget(ze_frame)
        zv.removeWidget(label_options)
        wf_lay.removeItem(_ov_row)

        inspector_tabs = QTabWidget()
        inspector_tabs.setObjectName("painterInspectorTabs")
        inspector_tabs.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
        )
        inspector_tabs.setMinimumSize(0, 0)
        inspector_tabs.setAccessibleName("Alpha Painter inspector sections")
        inspector_tabs.setAccessibleDescription(
            "Switch among Zones, Clipboard, Saved Masks and Layouts, and View settings."
        )
        self._inspector_tabs = inspector_tabs
        inspector_tabs.setStyleSheet(
            "QTabWidget#painterInspectorTabs QTabBar::tab {"
            " min-width: 0px; padding-left: 5px; padding-right: 5px; }"
        )
        zones_page = QWidget()
        zones_layout = QVBoxLayout(zones_page)
        zones_layout.setContentsMargins(4, 4, 4, 4)
        zones_layout.setSpacing(4)
        zones_layout.addWidget(self._zone_section_toggle)
        zones_layout.addWidget(zones_box)
        zones_layout.addStretch(1)
        inspector_tabs.addTab(zones_page, "Zones")

        clipboard_page = QWidget()
        clipboard_layout = QVBoxLayout(clipboard_page)
        clipboard_layout.setContentsMargins(4, 4, 4, 4)
        clipboard_layout.setSpacing(4)
        clipboard_layout.addWidget(ze_frame)
        clipboard_layout.addWidget(self._import_toggle)
        clipboard_layout.addWidget(import_box)
        clipboard_layout.addStretch(1)
        inspector_tabs.addTab(clipboard_page, "Clipboard")
        self._clipboard_page = clipboard_page

        saved_page = QWidget()
        saved_layout = QVBoxLayout(saved_page)
        saved_layout.setContentsMargins(4, 4, 4, 4)
        saved_layout.setSpacing(4)
        saved_layout.addWidget(self._single_slots_toggle)
        saved_layout.addWidget(slots_box)
        saved_layout.addWidget(self._layout_slots_toggle)
        saved_layout.addWidget(all_zones_box)
        saved_layout.addStretch(1)
        inspector_tabs.addTab(saved_page, "Saved")
        inspector_tabs.setTabToolTip(2, "Saved Masks/Layouts")

        view_page = QWidget()
        view_layout = QVBoxLayout(view_page)
        view_layout.setContentsMargins(4, 4, 4, 4)
        view_layout.setSpacing(4)
        view_layout.addWidget(label_options)
        view_layout.addLayout(_ov_row)
        view_layout.addStretch(1)
        inspector_tabs.addTab(view_page, "View")
        for page in (zones_page, clipboard_page, saved_page, view_page):
            page.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        inspector_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        inspector_layout.addWidget(inspector_tabs, 1)
        wf_box.hide()
        self._capability_lbl.setParent(self)
        self._session_status_lbl.setParent(self)
        self._next_step_lbl.setParent(self)
        left_panel.deleteLater()

        # ── Keep the inspector reachable with a single scroll surface.
        left_scroll = QScrollArea()
        left_scroll.setWidget(inspector_panel)
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        left_scroll.setObjectName("painterControlsScroll")
        left_scroll.setAccessibleName("Alpha Painter controls")
        left_scroll.setAccessibleDescription(
            "Contains a pinned active-zone alpha control and organized Painter inspector tabs."
        )
        left_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        left_scroll.setMinimumWidth(0)
        left_scroll.setMinimumHeight(0)
        left_scroll.setMaximumWidth(360)
        left_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._controls_scroll = left_scroll
        self._inspector_panel = inspector_panel
        self._import_reveal_timer = QTimer(self)
        self._import_reveal_timer.setSingleShot(True)
        self._import_reveal_timer.timeout.connect(self._reveal_import_status)
        self._responsive_rows = (
            _ov_row, az_sel_row, ze_row1, ze_row3, slot_btn_row, act_row,
            rename_row, az_slot_btn_row, az_act_row, az_rename_row,
        )
        self._tools_grid = tg
        self._tool_columns = 2
        self._size_grid = sg
        self._size_labels = (brush_label, eraser_label)
        self._size_label_texts = tuple(
            label.text() for label in self._size_labels
        )
        self._size_compact = False
        self._adapt_timer = QTimer(self)
        self._adapt_timer.setSingleShot(True)
        self._adapt_timer.timeout.connect(self._adapt_controls)
        self._tool_labels_toggle.toggled.connect(self._on_tool_labels_toggled)
        self._canvas_only_btn.toggled.connect(self._set_canvas_only)
        self._canvas_only_btn.installEventFilter(self)
        self._tool_settings_btn.installEventFilter(self)
        left_scroll.viewport().installEventFilter(self)
        palette_scroll.viewport().installEventFilter(self)
        palette_panel.installEventFilter(self)
        inspector_panel.installEventFilter(self)
        context_settings.installEventFilter(self)
        self._tool_labels_toggle.installEventFilter(self)
        for control in inspector_panel.findChildren(QWidget):
            control.installEventFilter(self)
        for control in palette_panel.findChildren(QWidget):
            control.installEventFilter(self)
        self._size_box.installEventFilter(self)
        for control in self._size_box.findChildren(QWidget):
            control.installEventFilter(self)
        # ── Canvas ───────────────────────────────────────────────────────
        self._canvas = SelectiveAlphaCanvas()
        self._canvas._reference_preview_args = self._reference_output_args
        self._canvas._reference_preview_region_args = self._reference_output_args
        self._view_mode_combo = QComboBox()
        self._view_mode_combo.setAccessibleName("Alpha Painter preview mode")
        self._view_mode_combo.setAccessibleDescription(
            "Choose live Result, Original, Alpha Channel, or a split Original and Result view. "
            "Zone highlights appear over Result and do not change saved alpha."
        )
        self._view_mode_combo.setToolTip(self._view_mode_combo.accessibleDescription())
        self._view_mode_combo.addItem("Result", "result")
        self._view_mode_combo.addItem("Original", "original")
        self._view_mode_combo.addItem("Alpha Channel", "alpha")
        self._view_mode_combo.addItem("Before / After", "split")
        self._view_mode_combo.currentIndexChanged.connect(
            lambda _index: self._canvas.set_view_mode(self._view_mode_combo.currentData())
        )
        toolbar_main.insertWidget(toolbar_main.indexOf(self._canvas_only_btn), self._view_mode_combo)
        self._use_shared_alpha.toggled.connect(self._invalidate_live_preview)
        self._reference_alpha_placement.currentIndexChanged.connect(self._invalidate_live_preview)
        self._reference_alpha_resampling.currentIndexChanged.connect(self._invalidate_live_preview)
        self._reference_alpha_offset_x.valueChanged.connect(self._invalidate_live_preview)
        self._reference_alpha_offset_y.valueChanged.connect(self._invalidate_live_preview)
        self._canvas.files_dropped.connect(self._on_canvas_files_dropped)
        self._zone_coverage_counts = [None] * NUM_ZONES
        self._zone_coverage_timer = QTimer(self)
        self._zone_coverage_timer.setSingleShot(True)
        self._zone_coverage_timer.setInterval(50)
        self._zone_coverage_timer.timeout.connect(self._update_zone_coverage)
        self._canvas.setToolTip(
            "Paint alpha zones on the image.\n\n"
            "Choose an unlocked zone and show zone highlights to see your paint.\n"
            "For a zone with alpha 0, enable Highlight transparent.\n\n"
            "🖱  Hold middle-mouse (scroll wheel button) to pan\n"
            "Alt+drag also pans\n"
            "Ctrl+scroll to zoom in/out\n"
            "[ / ] keys: decrease / increase brush size\n"
            "H: toggle zone highlights  ·  N / Shift+N: cycle zones\n"
            "Right-click for copy/paste menu"
        )
        self._canvas.mask_changed.connect(self._on_mask_changed)
        self._canvas.mask_changed.connect(self._refresh_zone_layer_thumbnail)
        self._canvas.reference_restore_changed.connect(
            self._update_reference_restore_coverage
        )
        self._canvas.mask_edit_finished.connect(self._on_mask_edit_finished)
        self._canvas.zone_alpha_changed.connect(self._invalidate_result)
        self._canvas.zone_alpha_changed.connect(
            self._on_canvas_zone_alpha_changed
        )
        self._canvas.zone_alpha_changed.connect(self._schedule_zone_coverage)
        self._canvas.zone_color_changed.connect(self._schedule_zone_coverage)
        self._canvas.zone_color_changed.connect(
            lambda _idx: self._refresh_zone_layers()
        )
        self._canvas.active_zone_changed.connect(self._schedule_zone_coverage)
        self._canvas.image_changed.connect(self._on_coverage_image_changed)
        self._canvas.image_changed.connect(self._refresh_zone_layers)
        self._canvas.history_alphas_restored.connect(self._on_history_alphas_restored)
        # undo_available / redo_available are connected to the history overlay
        # below, after the overlay itself is instantiated.
        # Wire canvas context-menu copy/paste signals.
        self._canvas.copy_requested.connect(self._on_copy_mask)
        self._canvas.paste_requested.connect(self._on_paste_mask)
        # Wire canvas context-menu copy/paste all-zones signals.
        self._canvas.copy_all_requested.connect(self._on_copy_all_zones)
        self._canvas.paste_all_requested.connect(self._on_paste_all_zones)
        # Wire canvas cross-tool paste signals (item 67).
        self._canvas.paste_from_alpha_requested.connect(self._on_paste_zone_from_alpha)
        self._canvas.paste_all_from_alpha_requested.connect(self._on_paste_all_zones_from_alpha)

        # Wire overlay opacity slider (item 16)
        def _on_overlay_opacity(val: int) -> None:
            self._overlay_opacity_lbl.setText(str(val))
            self._canvas.set_overlay_alpha(val)
        self._overlay_opacity_slider.valueChanged.connect(_on_overlay_opacity)

        # Wire single zone editor controls
        self._ze_swatch_btn.clicked.connect(self._on_ze_pick_color)
        self._ze_clear_btn.clicked.connect(self._on_ze_clear)
        self._ze_copy_btn.clicked.connect(self._on_ze_copy_mask)
        self._ze_paste_btn.clicked.connect(self._on_ze_paste_mask)
        self._ze_alpha_spin.valueChanged.connect(self._on_ze_alpha_changed)
        # Zone name editor (item 33) – save custom name when text changes
        self._ze_name_edit.textEdited.connect(self._on_ze_name_edited)

        # Wire show-zero-alpha and show-alpha-labels — now in the history overlay.
        # The overlay is connected after creation below (at the _history_overlay block).

        # Wrap canvas + status label in a vertical layout.
        right_widget = QWidget()
        rv = QVBoxLayout(right_widget)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(2)
        self._canvas_action_bar = _CanvasActionBar(right_widget)
        rv.addWidget(self._canvas_action_bar)
        rv.addWidget(self._canvas, 1)
        self._status_lbl = QLabel("")
        self._status_lbl.setProperty("toolGuidance", True)
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setContentsMargins(4, 2, 4, 2)
        self._status_lbl.setAccessibleName("Alpha Painter canvas status")
        self._status_lbl.hide()
        self._status_lbl.setAccessibleDescription(
            "Shows the active tool, active zone, brush size, and zoom level for the Alpha Painter canvas."
        )
        self._status_lbl.show()
        self._status_lbl.setToolTip(
            "Shows the active tool, zone, brush size, and cursor position.\n\n"
            "Navigation tips:\n"
            "🖱 Hold middle-mouse button (scroll wheel) and drag to pan the canvas\n"
            "Alt + drag: alternative pan (no scroll wheel needed)\n"
            "Ctrl + scroll wheel: zoom in / out\n"
            "Keyboard shortcuts: B Brush · E Eraser · L Line · R Rect · X Ellipse · F Fill · P Polygon · T Transform\n"
            "[ / ] keys: decrease / increase brush size\n"
            "H: toggle zone highlights  ·  N / Shift+N: cycle zones"
        )
        # Coordinate label next to status bar (item 50)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(4)
        status_row.addWidget(self._status_lbl, 1)
        self._coord_lbl = QLabel("—")
        self._coord_lbl.setProperty("toolGuidance", True)
        self._coord_lbl.setContentsMargins(6, 2, 6, 2)
        self._coord_lbl.setToolTip("Cursor position in image pixel coordinates (x, y).")
        self._coord_lbl.setAccessibleName("Canvas cursor position")
        self._coord_lbl.setAccessibleDescription(
            "Shows the current cursor position in image pixel coordinates."
        )
        self._coord_lbl.setMinimumWidth(80)
        self._coord_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self._coord_lbl)
        root.addLayout(status_row)
        # Wire cursor position signal to coordinate label (item 50)
        self._canvas.cursor_moved.connect(
            lambda x, y: self._coord_lbl.setText(f"x:{x}  y:{y}")
        )
        central_workspace = QWidget()
        central_layout = QHBoxLayout(central_workspace)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(4)
        central_layout.addWidget(palette_scroll)
        central_layout.addWidget(right_widget, 1)
        central_workspace.setAccessibleName("Alpha Painter canvas workspace")
        central_workspace.setAccessibleDescription(
            "Combines the compact drawing-tool palette and persistent image canvas."
        )
        self._central_workspace = central_workspace
        self._main_splitter.addWidget(central_workspace)
        self._main_splitter.addWidget(left_scroll)
        configure_splitter_accessibility(self._main_splitter)
        self._main_splitter.setStretchFactor(0, 1)
        self._main_splitter.setStretchFactor(1, 0)
        self._main_splitter.splitterMoved.connect(lambda *_args: self._save_settings())
        self._inspector_tabs.currentChanged.connect(lambda _index: self._save_settings())
        self._reference_alpha_advanced_toggle.toggled.connect(
            lambda _checked: self._save_settings()
        )

        # Canvas actions are separate from the editing surface.
        self._zoom_overlay = _FloatingZoomOverlay(
            self._zoom_in, self._zoom_out, self._zoom_reset,
            self._canvas_action_bar._content, docked=True,
        )
        self._zoom_overlay.adjustSize()
        # Keep the zoom percentage label in the overlay in sync with the canvas.
        self._canvas.zoom_changed.connect(self._zoom_overlay.set_zoom)

        self._history_overlay = _FloatingHistoryOverlay(
            self._on_undo_mask, self._on_redo_mask,
            self._canvas_action_bar._content, docked=True,
        )
        self._history_overlay.adjustSize()
        self._history_overlay._refresh_position()
        self._canvas_action_bar.addWidget(self._history_overlay)
        self._canvas_action_bar.addWidget(self._zoom_overlay)
        QWidget.setTabOrder(self._history_overlay._btn_all_vis, self._zoom_overlay._zoom_buttons[0])
        # Connect canvas undo/redo availability signals to the floating overlay.
        self._canvas.undo_available.connect(self._history_overlay.set_undo_enabled)
        self._canvas.redo_available.connect(self._history_overlay.set_redo_enabled)
        # Connect count signals so the overlay shows how many steps are available.
        self._canvas.undo_count_changed.connect(self._history_overlay.set_undo_count)
        self._canvas.redo_count_changed.connect(self._history_overlay.set_redo_count)
        # Connect overlay checkbox signals to canvas (item 69 — moved from sidebar).
        self._history_overlay.highlight_toggled.connect(self._canvas.set_show_zero_alpha)
        self._history_overlay.labels_toggled.connect(self._canvas.set_show_alpha_labels)
        # Connect all-zones visibility toggle (item 83).
        self._history_overlay.all_zones_toggled.connect(self._on_all_zones_from_overlay)
        self._history_overlay.set_all_zones_visible(self._btn_show_highlights.isChecked())

        self._canvas.installEventFilter(self)

        # Sync initial tool to canvas
        self._canvas.set_tool("freehand")
        self._canvas.set_active_zone(0)

        # Connect spinboxes to status updates (after _status_lbl is created).
        self._brush_spin.valueChanged.connect(lambda _: self._update_status())
        self._eraser_spin.valueChanged.connect(lambda _: self._update_status())
        # Connect zoom changes so the status bar always shows the current zoom level (item 47).
        self._canvas.zoom_changed.connect(lambda _z: self._update_status())
        self._canvas.active_zone_changed.connect(lambda _idx: self._update_status())
        self._canvas.image_changed.connect(lambda *_args: self._update_status())
        self._canvas.edit_blocked.connect(self._show_edit_blocked)

        # Auto-save settings when the user adjusts tool options.
        self._brush_spin.valueChanged.connect(lambda _: self._save_settings())
        self._eraser_spin.valueChanged.connect(lambda _: self._save_settings())
        self._autocorrect_chk.toggled.connect(lambda _: self._save_settings())
        self._history_overlay.highlight_toggled.connect(lambda _: self._save_settings())
        self._history_overlay.labels_toggled.connect(lambda _: self._save_settings())
        self._alpha_label_size_spin.valueChanged.connect(lambda _: self._save_settings())
        self._alpha_label_background_chk.toggled.connect(lambda _: self._save_settings())
        self._alpha_label_selected_chk.toggled.connect(lambda _: self._save_settings())
        # _ze_alpha_spin is intentionally absent here: _on_ze_alpha_changed (line 2307) already calls _save_settings().
        self._refresh_zone_editor(0)
        self._refresh_zone_combo_icons()
        self._setup_shortcuts()
        self._refresh_session_status()
        self._update_status()

    def _add_collapsible_section(self, layout, title, content):
        """Keep infrequent operations reachable without occupying the paint workspace."""
        toggle = QToolButton()
        toggle.setText(title)
        toggle.setAccessibleName(title)
        toggle.setAccessibleDescription(f"Expand or collapse {title}.")
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.setCheckable(True)
        toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        content.setTitle("")
        content.hide()

        def set_expanded(expanded):
            content.setVisible(expanded)
            toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
            timer = getattr(self, "_adapt_timer", None)
            if timer is not None:
                timer.start(0)

        toggle.toggled.connect(set_expanded)
        layout.addWidget(toggle)
        layout.addWidget(content)
        return toggle

    def _reveal_import_status(self):
        self._inspector_tabs.setCurrentWidget(self._clipboard_page)
        self._controls_scroll.ensureWidgetVisible(self._import_shared_status, 0, 0)

    def _adapt_controls(self):
        if not hasattr(self, "_responsive_rows"):
            return
        width = self._controls_scroll.viewport().width()
        panel = self._controls_scroll.widget()
        for group in panel.findChildren(QGroupBox):
            if group.sizePolicy().horizontalPolicy() != QSizePolicy.Policy.Ignored:
                group.setSizePolicy(
                    QSizePolicy.Policy.Ignored,
                    group.sizePolicy().verticalPolicy(),
                )
        self._size_zone_layer_rows()
        large_font = self.font().pixelSize() >= 20
        compact_toolbar = large_font or self.width() < 820
        self._inspector_tabs.setTabText(2, "Saved")
        self._toolbar_main.setDirection(QBoxLayout.Direction.LeftToRight)
        self._btn_open.setText(self._open_full_text)
        self._btn_save.setText("Save" if compact_toolbar else self._save_full_text)
        self._btn_clear_all.setText(self._clear_all_full_text)
        self._tool_settings_btn.setText(
            "" if large_font else
            "Settings" if compact_toolbar else "Tool settings"
        )
        self._tool_context_lbl.setVisible(not compact_toolbar)
        self._canvas_only_btn.setText(
            "" if large_font else
            ("Show" if self._canvas_only else "Canvas")
            if compact_toolbar else
            ("Show panels" if self._canvas_only else "Canvas only")
        )
        self._autocorrect_chk.setText(
            "Snap" if compact_toolbar else self._autocorrect_full_text
        )
        compact_layer_headers = width < 420 or self.font().pixelSize() >= 20
        header_labels = (
            ["Zone", "View", "Protect", "Group", "Use", "Order"]
            if compact_layer_headers
            else ["Layer", "View", "Protect", "Group", "Output", "Priority"]
        )
        if any(
            self._zone_layers.horizontalHeaderItem(column).text() != text
            for column, text in enumerate(header_labels)
        ):
            self._zone_layers.setHorizontalHeaderLabels(header_labels)
        duplicate_text = (
            "Duplicate" if compact_layer_headers
            else self._zone_duplicate_full_text
        )
        if self._btn_zone_duplicate.text() != duplicate_text:
            self._btn_zone_duplicate.setText(duplicate_text)
        metrics = self._zone_layers.horizontalHeader().fontMetrics()
        widths = [
            max(38, metrics.horizontalAdvance(label) + 18)
            for label in header_labels[1:]
        ]
        widths[2] = max(widths[2], self._zone_group_combos[0].sizeHint().width())
        widths[4] = max(widths[4], self._zone_priority_spins[0].sizeHint().width())
        for column, section_width in enumerate(widths, 1):
            if self._zone_layers.columnWidth(column) != section_width:
                self._zone_layers.setColumnWidth(column, section_width)

        def available_for(layout, scroll=None):
            layout.activate()
            if scroll is None:
                panel = layout.parentWidget()
                width = panel.width()
            else:
                width = scroll.viewport().width()
                panel = scroll.widget()
            # Use the space actually consumed by the row's ancestors, including
            # style-dependent group/frame margins, rather than a fixed allowance.
            margins = layout.contentsMargins()
            return max(
                1, width - max(0, panel.width() - layout.geometry().width())
                - margins.left() - margins.right()
            )

        changed = False
        for row in self._responsive_rows:
            widgets = [row.itemAt(i).widget() for i in range(row.count())]
            needed = sum(
                w.minimumSizeHint().width() if w is self._ze_name_edit
                else w.width() if w is self._ze_swatch_btn
                else w.sizeHint().width()
                for w in widgets if w is not None
            )
            needed += max(0, len(widgets) - 1) * max(0, row.spacing())
            direction = (QBoxLayout.Direction.LeftToRight if needed <= available_for(row)
                         else QBoxLayout.Direction.TopToBottom)
            if row.direction() != direction:
                row.setDirection(direction)
                self._active_zone_card.updateGeometry()
                changed = True
        buttons = list(self._tool_btns.values())
        show_labels = self._tool_labels_toggle.isChecked()
        full_button_width = max(
            button.fontMetrics().horizontalAdvance(self._tool_labels[key])
            + button.iconSize().width() + 28
            for key, button in self._tool_btns.items()
        )
        palette_width = min(260, max(150, full_button_width + 24)) if show_labels else 68
        self._palette_scroll.setMinimumWidth(palette_width)
        self._palette_scroll.setMaximumWidth(palette_width)
        available = max(1, self._palette_scroll.viewport().width() - 8)
        compact_icons = not show_labels or available < full_button_width
        for key, button in self._tool_btns.items():
            text = "" if compact_icons else self._tool_labels[key]
            button.setText(text)
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonIconOnly
                if compact_icons
                else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
        if compact_icons != self._tool_icons_compact:
            self._tools_box.setTitle(
                "Tools" if compact_icons else self._tools_box_full_title
            )
            self._tool_icons_compact = compact_icons
            changed = True
        close_text = "" if compact_icons else self._btn_close_poly_full_text
        if self._btn_close_poly.text() != close_text:
            self._btn_close_poly.setText(close_text)
            changed = True
        button_width = max(
            max(button.sizeHint().width(), button.minimumSizeHint().width(), 64)
            for button in buttons
        )
        columns = (
            1 if self.width() < 820 else
            max(1, min(4, (available + self._tools_grid.spacing()) //
                       (button_width + self._tools_grid.spacing())))
        )
        if columns != self._tool_columns:
            for index, button in enumerate(buttons):
                self._tools_grid.addWidget(button, index // columns, index % columns)
            self._tools_grid.addWidget(self._btn_close_poly, (len(buttons) + columns - 1) // columns, 0, 1, columns)
            self._tool_columns = columns
            changed = True
        context_needed = (
            self._size_box.sizeHint().width()
            + self._autocorrect_chk.sizeHint().width()
            + self._tool_labels_toggle.sizeHint().width()
            + 2 * self._context_settings_layout.spacing()
        )
        context_available = max(200, self.width() - 24)
        context_direction = (
            QBoxLayout.Direction.LeftToRight
            if context_needed <= context_available
            else QBoxLayout.Direction.TopToBottom
        )
        if self._context_settings_layout.direction() != context_direction:
            self._context_settings_layout.setDirection(context_direction)
            changed = True
        size_needed = (
            max(label.sizeHint().width() for label in self._size_labels)
            + max(self._brush_spin.sizeHint().width(), self._eraser_spin.sizeHint().width())
            + self._size_grid.spacing()
        )
        size_compact = size_needed > available_for(self._size_grid)
        if size_compact != self._size_compact:
            for index, (label, spin) in enumerate(zip(
                    self._size_labels, (self._brush_spin, self._eraser_spin))):
                if size_compact:
                    label.setText(("Brush", "Erase")[index])
                    self._size_grid.addWidget(label, index * 2, 0)
                    self._size_grid.addWidget(spin, index * 2 + 1, 0)
                else:
                    label.setText(self._size_label_texts[index])
                    self._size_grid.addWidget(label, index, 0)
                    self._size_grid.addWidget(spin, index, 1)
            self._size_compact = size_compact
            changed = True
        if changed:
            QTimer.singleShot(0, self._reveal_focused_control)

    def _size_zone_layer_rows(self) -> None:
        if not hasattr(self, "_zone_layers"):
            return
        font_height = self._zone_layers.fontMetrics().height()
        icon_extent = max(32, min(56, font_height))
        icon_size = QSize(icon_extent, icon_extent)
        if self._zone_layers.iconSize() != icon_size:
            self._zone_layers.setIconSize(icon_size)
        row_height = max(icon_extent + 8, font_height + 8)
        for row in range(self._zone_layers.rowCount()):
            if self._zone_layers.rowHeight(row) != row_height:
                self._zone_layers.setRowHeight(row, row_height)

    def _sync_zone_layer_alternate_color(self) -> None:
        palette = self._zone_layers.palette()
        base = palette.color(QPalette.ColorRole.Base)
        if palette.color(QPalette.ColorRole.AlternateBase) != base:
                palette.setColor(QPalette.ColorRole.AlternateBase, base)
                self._zone_layers.setPalette(palette)

    def _on_tool_labels_toggled(self, _visible: bool) -> None:
        self._palette_scroll.setMinimumWidth(144 if _visible else 60)
        self._palette_scroll.setMaximumWidth(190 if _visible else 68)
        self._adapt_timer.start(0)
        self._save_settings()

    def _on_brush_symmetry_changed(self, _index: int) -> None:
        self._canvas.set_brush_symmetry(
            self._brush_symmetry_combo.currentData() or "none"
        )
        self._save_settings()

    def _on_refine_options_changed(self, _value: int) -> None:
        self._canvas._refine_radius = self._refine_radius_spin.value()
        self._canvas._refine_threshold = self._refine_threshold_spin.value()
        self._save_settings()

    def _update_canvas_only_button_text(self) -> None:
        large_font = self.font().pixelSize() >= 20
        compact = large_font or self.width() < 820
        if large_font:
            text = ""
        elif compact:
            text = "Show" if self._canvas_only else "Canvas"
        else:
            text = "Show panels" if self._canvas_only else "Canvas only"
        self._canvas_only_btn.setText(text)

    def _set_canvas_only(self, enabled: bool) -> None:
        if enabled == self._canvas_only:
            return
        self._canvas_only = enabled
        if enabled:
            focus_ref = self._last_workspace_focus_ref
            self._canvas_only_state = {
                "palette_hidden": self._palette_scroll.isHidden(),
                "inspector_hidden": self._controls_scroll.isHidden(),
                "splitter_sizes": self._main_splitter.sizes(),
                "focus_ref": focus_ref,
            }
            self._palette_scroll.hide()
            self._controls_scroll.hide()
            self._update_canvas_only_button_text()
            self._canvas.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return

        state = self._canvas_only_state or {}
        self._palette_scroll.setVisible(not state.get("palette_hidden", False))
        self._controls_scroll.setVisible(not state.get("inspector_hidden", False))
        self._update_canvas_only_button_text()
        sizes = state.get("splitter_sizes")
        if sizes and any(sizes):
            QTimer.singleShot(0, lambda sizes=sizes: self._main_splitter.setSizes(sizes))
        self._canvas_only_state = None

        def restore_focus():
            focus_ref = state.get("focus_ref")
            target = focus_ref() if focus_ref is not None else None
            if target is not None and target.isVisible() and target.isEnabled():
                target.setFocus(Qt.FocusReason.OtherFocusReason)
            else:
                self._canvas.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, restore_focus)

    def _tool_icon_for(self, widget: QWidget, key: str) -> QIcon:
        palette = widget.palette()
        normal = palette.color(
            QPalette.ColorRole.WindowText if key == "canvas" else QPalette.ColorRole.ButtonText
        )
        checked = palette.color(QPalette.ColorRole.HighlightedText)
        if checked == normal and key != "canvas":
            checked = palette.color(QPalette.ColorRole.Highlight)
        return QIcon(_PainterToolIconEngine(key, normal, checked))

    def _refresh_tool_icons(self) -> None:
        for key, button in getattr(self, "_tool_btns", {}).items():
            button.setIcon(self._tool_icon_for(button, key))
        close_button = getattr(self, "_btn_close_poly", None)
        if close_button is not None:
            close_button.setIcon(self._tool_icon_for(close_button, "polygon"))
        canvas_button = getattr(self, "_canvas_only_btn", None)
        if canvas_button is not None:
            canvas_button.setIcon(self._tool_icon_for(canvas_button, "canvas"))
        zoom_overlay = getattr(self, "_zoom_overlay", None)
        if zoom_overlay is not None:
            zoom_overlay.refresh_icons()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()
        QTimer.singleShot(0, self._reveal_focused_control)

    def _update_responsive_layout(self) -> None:
        margins = self.layout().contentsMargins()
        available_width = max(
            1, self.width() - margins.left() - margins.right() - self.layout().spacing()
        )
        available_height = max(
            1, self.height() - margins.top() - margins.bottom() - self.layout().spacing()
        )
        narrow = available_width < 820
        desired = Qt.Orientation.Vertical if narrow else Qt.Orientation.Horizontal
        if self._main_splitter.orientation() != desired:
            self._main_splitter.setOrientation(desired)
        if narrow:
            self._controls_scroll.setMaximumWidth(available_width)
            self._main_splitter.setSizes([
                max(200, int(available_height * 0.68)),
                max(110, int(available_height * 0.32)),
            ])
        else:
            self._controls_scroll.setMaximumWidth(360)
            controls_width = min(360, max(300, int(available_width * 0.32)))
            self._main_splitter.setSizes([
                max(250, available_width - controls_width),
                controls_width,
            ])

    def _setup_shortcuts(self) -> None:
        """Bind common keyboard shortcuts for the Alpha Painter editor."""
        self._shortcut_objects: dict[str, QShortcut] = {}
        self._bind_shortcut("sa_undo", "Ctrl+Z", self._on_undo_mask)
        self._bind_shortcut("sa_redo", "Ctrl+Y", self._on_redo_mask)
        self._bind_shortcut("sa_redo_alt", "Ctrl+Shift+Z", self._on_redo_mask)
        self._bind_shortcut("sa_open", "Ctrl+O", self._on_open)
        self._bind_shortcut("sa_save", "Ctrl+S", self._on_save)
        self._bind_shortcut("sa_apply", "Ctrl+Return", self._on_apply)
        self._bind_shortcut("sa_tool_brush", "B", lambda: self._select_tool_by_key("freehand"))
        self._bind_shortcut("sa_tool_eraser", "E", lambda: self._select_tool_by_key("eraser"))
        self._bind_shortcut("sa_tool_line", "L", lambda: self._select_tool_by_key("line"))
        self._bind_shortcut("sa_tool_rect", "R", lambda: self._select_tool_by_key("rect"))
        self._bind_shortcut("sa_tool_ellipse", "X", lambda: self._select_tool_by_key("ellipse"))
        self._bind_shortcut("sa_tool_fill", "F", lambda: self._select_tool_by_key("fill"))
        self._bind_shortcut("sa_tool_polygon", "P", lambda: self._select_tool_by_key("polygon"))
        self._bind_shortcut("sa_tool_transform", "T", lambda: self._select_tool_by_key("transform"))
        self._bind_shortcut("sa_brush_smaller", "[", lambda: self._adjust_brush_size(-2))
        self._bind_shortcut("sa_brush_larger", "]", lambda: self._adjust_brush_size(2))
        self._bind_shortcut("sa_toggle_highlights", "H", lambda: self._btn_show_highlights.click())
        self._bind_shortcut("sa_next_zone", "N", lambda: self._cycle_zone(+1))
        self._bind_shortcut("sa_prev_zone", "Shift+N", lambda: self._cycle_zone(-1))

    @classmethod
    def shortcut_definitions(cls) -> tuple[tuple[str, str, str, str], ...]:
        return cls.SHORTCUT_DEFS

    def update_shortcut_binding(self, shortcut_id: str, key_sequence: str) -> None:
        shortcut = getattr(self, "_shortcut_objects", {}).get(shortcut_id)
        if shortcut is not None:
            shortcut.setKey(QKeySequence(key_sequence))

    def _bind_shortcut(self, shortcut_id: str, default: str, slot) -> None:
        key_sequence = (
            self._settings.get_shortcut_binding(shortcut_id, default)
            if self._settings is not None else default
        )
        shortcut = QShortcut(QKeySequence(key_sequence), self)
        shortcut.activated.connect(slot)
        self._shortcut_objects[shortcut_id] = shortcut

    def _cycle_zone(self, direction: int) -> None:
        """Cycle the active zone editor to the next (+1) or previous (-1) zone."""
        new_idx = (self._ze_cur_idx + direction) % self._zone_count
        self._active_zone_combo.setCurrentIndex(new_idx)
        self._refresh_zone_editor(new_idx)

    def _restore_settings(self) -> None:
        """Restore previously saved Alpha Painter settings."""
        if self._settings is None:
            return
        self._restoring = True
        try:
            saved_count = self._settings.get("sa_zone_count", SELECTIVE_ALPHA_UI_ZONE_COUNT)
            try:
                saved_count = int(saved_count)
            except (TypeError, ValueError):
                saved_count = SELECTIVE_ALPHA_UI_ZONE_COUNT
            saved_count = max(SELECTIVE_ALPHA_UI_ZONE_COUNT, min(NUM_ZONES, saved_count))
            saved_ids = self._settings.get("sa_zone_ids", [])
            if isinstance(saved_ids, str):
                try:
                    saved_ids = json.loads(saved_ids)
                except ValueError:
                    saved_ids = []
            if isinstance(saved_ids, (list, tuple)):
                seen_ids = set()
                for index, stable_id in enumerate(saved_ids[:saved_count]):
                    try:
                        stable_id = str(uuid.UUID(str(stable_id)))
                    except (ValueError, TypeError, AttributeError):
                        continue
                    if stable_id not in seen_ids:
                        self._zone_ids[index] = stable_id
                        seen_ids.add(stable_id)
            while self._zone_count < saved_count:
                self._add_dynamic_zone(restoring=True)
            # Restore zone alpha values
            alphas = self._settings.get_sa_zone_alphas()
            for idx, alpha in enumerate(alphas):
                self._canvas.set_zone_alpha_label(idx, alpha)
            saved_dynamic_alphas = self._settings.get("sa_zone_dynamic_alphas", [])
            if isinstance(saved_dynamic_alphas, str):
                try:
                    saved_dynamic_alphas = json.loads(saved_dynamic_alphas)
                except ValueError:
                    saved_dynamic_alphas = []
            if isinstance(saved_dynamic_alphas, (list, tuple)):
                for idx, alpha in enumerate(saved_dynamic_alphas[:self._zone_count - SELECTIVE_ALPHA_UI_ZONE_COUNT], SELECTIVE_ALPHA_UI_ZONE_COUNT):
                    try:
                        self._canvas.set_zone_alpha_label(idx, int(alpha))
                    except (TypeError, ValueError):
                        pass
            # Restore custom zone colours
            saved_colors = self._settings.get_sa_zone_colors()
            if saved_colors is not None:
                for idx, c in enumerate(saved_colors):
                    rgb = (c[0], c[1], c[2])
                    self._canvas.set_zone_color(idx, rgb[0], rgb[1], rgb[2])
            saved_locks = self._settings.get(
                "sa_zone_locked", [False] * self._zone_count
            )
            if isinstance(saved_locks, (list, tuple)):
                for idx, locked in enumerate(
                        saved_locks[:self._zone_count]):
                    self._canvas.set_zone_locked(idx, bool(locked))
            saved_output = self._settings.get(
                "sa_zone_output_enabled",
                json.dumps([True] * self._zone_count),
            )
            if isinstance(saved_output, str):
                try:
                    saved_output = json.loads(saved_output)
                except ValueError:
                    saved_output = []
            if isinstance(saved_output, (list, tuple)):
                for idx, enabled in enumerate(
                        saved_output[:self._zone_count]):
                    self._canvas.set_zone_output_enabled(idx, bool(enabled))
            saved_priorities = self._settings.get(
                "sa_zone_priorities",
                json.dumps([
                    self._zone_count - idx
                    for idx in range(self._zone_count)
                ]),
            )
            if isinstance(saved_priorities, str):
                try:
                    saved_priorities = json.loads(saved_priorities)
                except ValueError:
                    saved_priorities = []
            if isinstance(saved_priorities, (list, tuple)):
                for idx, priority in enumerate(
                        saved_priorities[:self._zone_count]):
                    try:
                        self._canvas.set_zone_priority(idx, int(priority))
                    except (TypeError, ValueError):
                        pass
            saved_groups = self._settings.get(
                "sa_zone_groups", ["Ungrouped"] * self._zone_count
            )
            if isinstance(saved_groups, (list, tuple)):
                allowed_groups = {"Ungrouped", "Group 1", "Group 2", "Group 3"}
                for idx, group in enumerate(
                        saved_groups[:self._zone_count]):
                    self._zone_groups[idx] = (
                        group if group in allowed_groups else "Ungrouped"
                    )
            workspace = self._settings.get("sa_workspace_layout", {})
            if isinstance(workspace, str):
                try:
                    workspace = json.loads(workspace)
                except (TypeError, ValueError):
                    workspace = {}
            if isinstance(workspace, dict):
                tab_index = workspace.get("inspector_tab")
                if isinstance(tab_index, int) and 0 <= tab_index < self._inspector_tabs.count():
                    self._inspector_tabs.setCurrentIndex(tab_index)
                self._reference_alpha_advanced_toggle.setChecked(
                    bool(workspace.get("advanced_reference_alpha", False))
                )
                sizes = workspace.get("splitter_sizes")
                if (
                    isinstance(sizes, (list, tuple))
                    and len(sizes) == 2
                    and all(isinstance(size, int) and size >= 0 for size in sizes)
                    and any(sizes)
                ):
                    QTimer.singleShot(
                        0, lambda sizes=list(sizes): self._main_splitter.setSizes(sizes)
                    )
            self._refresh_zone_layers()
            self._refresh_zone_editor(self._ze_cur_idx)
            self._refresh_zone_combo_icons()
            self._refresh_zone_display_names()
            self._brush_spin.setValue(int(self._settings.get("sa_brush_size", 10)))
            self._eraser_spin.setValue(int(self._settings.get("sa_eraser_size", 10)))
            self._stabilization_spin.setValue(
                int(self._settings.get("sa_brush_stabilization", 0))
            )
            self._brush_symmetry_combo.setCurrentIndex(max(
                0, self._brush_symmetry_combo.findData(
                    self._settings.get("sa_brush_symmetry", "none")
                )
            ))
            self._refine_radius_spin.setValue(int(
                self._settings.get("sa_refine_radius", 12)
            ))
            self._refine_threshold_spin.setValue(int(
                self._settings.get("sa_refine_threshold", 25)
            ))
            for key in {
                "hardness": (0, 100), "opacity": (0, 100), "flow": (1, 100),
                "spacing": (1, 100), "feather": (0, 100),
            }:
                spin = self._brush_dynamics_spins[key]
                spin.setValue(int(self._settings.get(
                    f"sa_brush_{key}", spin.value()
                )))
            self._refresh_brush_presets()
            self._tool_labels_toggle.setChecked(
                bool(self._settings.get("sa_tool_labels", True))
            )
            # Restore autocorrect toggle
            self._autocorrect_chk.setChecked(bool(self._settings.get("sa_autocorrect", False)))
            # Restore show-zero-alpha toggle (now in history overlay)
            self._history_overlay.set_highlight_checked(
                bool(self._settings.get("sa_show_zero_alpha", True))
            )
            self._canvas.set_show_zero_alpha(bool(self._settings.get("sa_show_zero_alpha", True)))
            # Restore show-alpha-labels toggle (now in history overlay)
            self._history_overlay.set_labels_checked(
                bool(self._settings.get("sa_show_alpha_labels", False))
            )
            self._canvas.set_show_alpha_labels(bool(self._settings.get("sa_show_alpha_labels", False)))
            self._alpha_label_size_spin.setValue(int(self._settings.get("sa_alpha_label_size", 10)))
            self._alpha_label_background_chk.setChecked(
                bool(self._settings.get("sa_alpha_label_background", False))
            )
            self._alpha_label_selected_chk.setChecked(
                bool(self._settings.get("sa_alpha_label_selected_only", False))
            )
            # Restore last-used drawing tool
            last_tool = str(self._settings.get("sa_last_tool", "freehand"))
            if last_tool in self._tool_btns:
                self._tool_btns[last_tool].setChecked(True)
                self._on_tool_selected(last_tool)
        finally:
            self._restoring = False

    def _save_settings(self) -> None:
        """Persist the current Alpha Painter settings."""
        if self._settings is None or self._restoring:
            return
        self._settings.set_sa_zone_alphas(
        [self._canvas._zone_alphas[i] for i in range(SELECTIVE_ALPHA_UI_ZONE_COUNT)]
        )
        # Persist custom zone colours: read from canvas which is the source of truth.
        self._settings.set_sa_zone_colors(
            [list(self._canvas.get_zone_color(i)) for i in range(NUM_ZONES)]
        )
        self._settings.set(
            "sa_zone_locked",
            self._canvas._zone_locked[:self._zone_count],
        )
        self._settings.set("sa_zone_count", self._zone_count)
        self._settings.set("sa_zone_ids", self._zone_ids[:self._zone_count])
        self._settings.set(
            "sa_zone_dynamic_alphas",
            self._canvas._zone_alphas[SELECTIVE_ALPHA_UI_ZONE_COUNT:self._zone_count],
        )
        self._settings.set(
            "sa_zone_output_enabled",
            json.dumps(
                self._canvas._zone_output_enabled[:self._zone_count]
            ),
        )
        self._settings.set(
            "sa_zone_priorities",
            json.dumps(
                self._canvas._zone_priorities[:self._zone_count]
            ),
        )
        self._settings.set("sa_zone_groups", list(self._zone_groups[:self._zone_count]))
        self._settings.set("sa_brush_size",  self._brush_spin.value())
        self._settings.set("sa_eraser_size", self._eraser_spin.value())
        self._settings.set(
            "sa_brush_stabilization", self._stabilization_spin.value()
        )
        self._settings.set(
            "sa_brush_symmetry", self._brush_symmetry_combo.currentData()
        )
        self._settings.set("sa_refine_radius", self._refine_radius_spin.value())
        self._settings.set(
            "sa_refine_threshold", self._refine_threshold_spin.value()
        )
        for key, spin in self._brush_dynamics_spins.items():
            self._settings.set(f"sa_brush_{key}", spin.value())
        self._settings.set("sa_autocorrect", self._autocorrect_chk.isChecked())
        self._settings.set("sa_tool_labels", self._tool_labels_toggle.isChecked())
        self._settings.set("sa_show_zero_alpha", self._history_overlay.highlight_checked())
        self._settings.set("sa_show_alpha_labels", self._history_overlay.labels_checked())
        self._settings.set("sa_alpha_label_size", self._alpha_label_size_spin.value())
        self._settings.set("sa_alpha_label_background", self._alpha_label_background_chk.isChecked())
        self._settings.set("sa_alpha_label_selected_only", self._alpha_label_selected_chk.isChecked())
        self._settings.set("sa_last_tool",   self._canvas._tool)
        self._settings.set(
            "sa_workspace_layout",
            {
                "inspector_tab": self._inspector_tabs.currentIndex(),
                "splitter_sizes": self._main_splitter.sizes(),
                "advanced_reference_alpha": (
                    self._reference_alpha_advanced_toggle.isChecked()
                ),
            },
        )

    def closeEvent(self, event) -> None:  # noqa: N802
        """Save settings and release canvas PIL images on widget close."""
        self._save_settings()
        self._canvas.unload_image()
        if self._result_img is not None:
            self._result_img.close()
            self._result_img = None
        for img in self._result_history:
            img.close()
        self._result_history.clear()
        super().closeEvent(event)

    # ---------------------------------------------------------------- helpers

    def register_tooltips(self, mgr) -> None:
        """Register all Alpha Painter tab widgets with the TooltipManager."""
        self._tooltip_mgr = mgr
        from .workspace_layout import register_splitter_tooltips

        register_splitter_tooltips(self._main_splitter, mgr)
        self._history_overlay._tooltip_mgr = mgr
        mgr.register(self._capability_lbl, "runtime_capability")
        mgr.register(self._history_overlay._btn_undo, "sa_undo")
        mgr.register(self._history_overlay._btn_redo, "sa_redo")
        mgr.register(self._history_overlay._chk_highlight, "sa_zero_alpha_highlight")
        mgr.register(self._view_mode_combo, "sa_preview_view")
        mgr.register(self._history_overlay._chk_labels, "sa_alpha_values")
        self._history_overlay._sync_visibility_tooltip()
        mgr.register(self._btn_open,            "sa_open_btn")
        mgr.register(self._btn_show_highlights, "sa_show_highlights")
        mgr.register(self._btn_save,            "sa_save_btn")
        mgr.register(self._tool_labels_toggle,  "sa_tool_labels")
        mgr.register(self._tool_settings_btn,   "sa_tool_settings")
        mgr.register(self._canvas_only_btn,     "sa_canvas_only")
        mgr.register(self._tool_btns["freehand"], "sa_tool_freehand")
        mgr.register(self._tool_btns["line"],     "sa_tool_line")
        mgr.register(self._tool_btns["rect"],     "sa_tool_rect")
        mgr.register(self._tool_btns["ellipse"],  "sa_tool_ellipse")
        mgr.register(self._tool_btns["fill"],     "sa_tool_fill")
        mgr.register(self._tool_btns["polygon"],  "sa_tool_polygon")
        mgr.register(self._tool_btns["eraser"],     "sa_tool_eraser")
        mgr.register(self._tool_btns["transform"],  "sa_tool_transform")
        mgr.register(self._tool_btns["linear_gradient"], "sa_tool_linear_gradient")
        mgr.register(self._tool_btns["radial_gradient"], "sa_tool_radial_gradient")
        mgr.register(self._tool_btns["restore"], "sa_tool_restore")
        mgr.register(self._btn_close_poly,   "sa_close_poly")
        mgr.register(self._brush_spin,       "sa_brush_spin")
        mgr.register(self._eraser_spin,      "sa_eraser_spin")
        mgr.register(self._stabilization_spin, "sa_brush_stabilization")
        mgr.register(self._brush_dynamics_spins["hardness"], "sa_brush_hardness")
        mgr.register(self._brush_dynamics_spins["opacity"], "sa_brush_opacity")
        mgr.register(self._brush_dynamics_spins["flow"], "sa_brush_flow")
        mgr.register(self._brush_dynamics_spins["spacing"], "sa_brush_spacing")
        mgr.register(self._brush_dynamics_spins["feather"], "sa_brush_feather")
        mgr.register(self._brush_preset_combo, "sa_brush_preset")
        mgr.register(self._brush_preset_save_btn, "sa_brush_preset_save")
        mgr.register(self._autocorrect_chk,  "sa_autocorrect")
        mgr.register(self._brush_symmetry_combo, "sa_brush_symmetry")
        mgr.register(self._refine_radius_spin, "sa_refine_radius")
        mgr.register(self._refine_threshold_spin, "sa_refine_threshold")
        # Zoom buttons are in the floating overlay; register the overlay frame itself
        mgr.register(self._zoom_overlay, "sa_zoom_overlay")
        mgr.register(self._ze_alpha_spin, "sa_zone_alpha_spin")
        mgr.register(self._ze_clear_btn,  "sa_zone_clear")
        mgr.register(self._ze_copy_btn,   "sa_zone_copy_mask")
        mgr.register(self._ze_paste_btn,  "sa_zone_paste_mask")
        mgr.register(self._history_overlay,  "sa_history_overlay")
        mgr.register(self._btn_clear_all,    "sa_clear_all")
        mgr.register(self._btn_copy_all_zones,  "sa_copy_all_zones")
        mgr.register(self._btn_paste_all_zones, "sa_paste_all_zones")
        mgr.register(self._az_slot_combo,       "sa_az_slot_combo")
        mgr.register(self._btn_az_slot_add,     "sa_az_slot_add")
        mgr.register(self._btn_az_slot_del,     "sa_az_slot_del")
        mgr.register(self._btn_az_slot_clear,   "sa_az_slot_clear")
        mgr.register(self._btn_az_slot_rename,  "sa_az_slot_rename")
        mgr.register(self._slot_combo,          "sa_slot_combo")
        mgr.register(self._btn_slot_save,       "sa_slot_save")
        mgr.register(self._btn_slot_paste,      "sa_slot_paste")
        mgr.register(self._btn_slot_add,        "sa_slot_add")
        mgr.register(self._btn_slot_del,        "sa_slot_del")
        mgr.register(self._btn_slot_clear,      "sa_slot_clear")
        mgr.register(self._btn_slot_rename,     "sa_slot_rename")
        mgr.register(self._active_zone_combo,   "sa_active_zone_combo")
        mgr.register(self._zone_layers,         "sa_zone_layers")
        mgr.register(self._btn_zone_add,        "sa_zone_add")
        mgr.register(self._btn_zone_duplicate,  "sa_zone_duplicate")
        mgr.register(self._overlay_opacity_slider, "sa_overlay_opacity")
        mgr.register(self._zone_coverage_lbl, "sa_zone_coverage")
        mgr.register(self._alpha_label_size_spin, "sa_alpha_label_size")
        mgr.register(self._alpha_label_background_chk, "sa_alpha_label_background")
        mgr.register(self._alpha_label_selected_chk, "sa_alpha_label_active_only")
        mgr.register(self._ze_swatch_btn, "sa_zone_color")
        mgr.register(self._ze_name_edit, "sa_zone_name")
        mgr.register(self._paste_sizing_combo, "sa_paste_sizing")
        mgr.register(self._paste_mode_combo, "sa_paste_mode")
        mgr.register(self._paste_preview_check, "sa_paste_preview")
        mgr.register(self._import_shared_status, "sa_import_shared")
        mgr.register(self._coord_lbl, "sa_canvas")
        for group_combo in self._zone_group_combos:
            mgr.register(group_combo, "sa_zone_group")
        mgr.register(self._canvas,              "sa_canvas")
        mgr.register(self._status_lbl,       "sa_status_lbl")
        mgr.register(self._btn_import_shared,            "sa_import_shared")
        mgr.register(self._btn_import_to_az_slot,        "sa_import_to_az_slot")
        mgr.register(self._btn_import_zone_to_clipboard, "sa_import_zone_clipboard")
        mgr.register(self._use_shared_alpha, "sa_reference_alpha_apply")
        mgr.register(self._btn_load_reference_alpha, "sa_reference_alpha_load")
        mgr.register(self._reference_brush_check, "sa_reference_alpha_brush")
        mgr.register(self._reference_alpha_advanced_toggle, "sa_reference_alpha_options")
        mgr.register(self._reference_alpha_placement, "sa_reference_alpha_placement")
        mgr.register(self._reference_alpha_offset_x, "sa_reference_alpha_offset")
        mgr.register(self._reference_alpha_offset_y, "sa_reference_alpha_offset")
        mgr.register(self._reference_alpha_resampling, "sa_reference_alpha_resampling")
        mgr.register(self._btn_preview_alpha_difference, "sa_reference_alpha_difference")

    @staticmethod
    def _tool_tooltip(key: str) -> str:
        tips = {
            "freehand":  "Brush: drag to paint the active zone. Release to commit one undo step.  [B]",
            "line":      "Line: drag from start to finish to paint a straight zone stroke.  [L]",
            "rect":      "Rectangle: drag corner-to-corner to fill a rectangular zone.  [R]",
            "ellipse":   "Ellipse: drag the bounding box to paint an oval zone.  [X]",
            "fill":      "Fill: click to flood-fill the selected region for the active zone.  [F]",
            "polygon":   "Polygon: click vertices; double-click to close and fill.\n"
                         "Press Esc to cancel.  [P]",
            "eraser":    "Erase: drag to remove painted zone coverage from the active area.\n"
                         "Hold and drag to clean up overlaps or mistakes.  [E]",
            "transform": "Move: drag the painted zone to reposition it.\n"
                         "Shift+drag rotates.  Ctrl+drag scales.  [T]\n"
                         "One undo entry is created per drag gesture.",
            "linear_gradient": "Linear gradient: drag to place full coverage at the first endpoint and fade toward zero at the second.",
            "radial_gradient": "Radial gradient: drag from the center to set the radius of a soft coverage fade.",
            "restore": "Restore alpha: drag to remove coverage from every unlocked zone, revealing the source alpha.",
        }
        return tips.get(key, "")

    def _update_status(self) -> None:
        """Refresh the persistent workspace status and active-tool context."""
        if not self._canvas.has_image():
            tool = getattr(self._canvas, "_tool", "freehand")
            label = self._tool_labels.get(tool, "Brush")
            self._tool_context_lbl.setText(f"{label} · open an image to begin")
            self._status_lbl.setText(f"{label} selected · open an image to begin")
            self._status_lbl.show()
            self._refresh_session_status()
            return
        if self._canvas._fit_zoom_exceeded_limit:
            self._status_lbl.clear()
            self._status_lbl.hide()
            self._refresh_session_status()
            return
        tool = getattr(self._canvas, "_tool", "freehand")
        tool_names = {
            "freehand": "Brush · B",
            "line": "Line · L",
            "rect": "Rectangle · R",
            "ellipse": "Ellipse · X",
            "fill": "Fill · F",
            "polygon": "Polygon · P",
            "eraser": "Eraser · E",
            "transform": "Move · T",
            "linear_gradient": "Linear gradient",
            "radial_gradient": "Radial gradient",
            "restore": "Restore alpha",
        }
        zone_index = min(max(getattr(self, "_ze_cur_idx", 0), 0), NUM_ZONES - 1)
        zone_name = (
            self._zone_custom_names[zone_index]
            or self._zone_display_names[zone_index]
            or f"Zone {zone_index + 1}"
        )
        size = self._eraser_spin.value() if tool == "eraser" else self._brush_spin.value()
        zoom = round(getattr(self._canvas, "_zoom", 1.0) * 100)
        active_tool = tool_names.get(tool, "Brush · B")
        alpha = self._canvas._zone_alphas[zone_index]
        protected = self._canvas.is_zone_locked(zone_index)
        flags = []
        if protected:
            flags.append("protected")
        if not self._canvas._zone_visible[zone_index]:
            flags.append("overlay hidden")
        if not self._canvas._zone_output_enabled[zone_index]:
            flags.append("excluded from output")
        state = f" · {', '.join(flags)}" if flags else ""
        self._tool_context_lbl.setText(f"{active_tool} · {zone_name} · α {alpha}{state}")
        guidance = (
            "  ·  Click points; Enter finishes, Esc cancels" if tool == "polygon" else
            "  ·  Drag; Esc cancels" if tool in (
                "line", "rect", "ellipse", "linear_gradient", "radial_gradient"
            ) else ""
        )
        self._status_lbl.setText(
            f"{active_tool.split(' · ', 1)[0]}  ·  {zone_name}  ·  α {alpha}{state}"
            f"  ·  {size} px  ·  {zoom}%{guidance}"
            + (f"  ·  {os.path.basename(self._src_path)}" if self._src_path else "")
        )
        self._status_lbl.setAccessibleDescription(
            "Shows the active tool, zone, brush size, zoom, and loaded image path: "
            + (self._src_path or "none")
        )
        self._status_lbl.show()
        self._sync_guidance_palette()
        self._refresh_session_status()

    def get_status_bar_text(self) -> str:
        return self._status_lbl.text() if hasattr(self, "_status_lbl") else ""

    def _show_edit_blocked(self, message: str) -> None:
        self._status_lbl.setText(message)
        self._status_lbl.setAccessibleDescription(message)
        self._status_lbl.show()

    def _sync_guidance_palette(self) -> None:
        stylesheet = self.styleSheet()
        global_rule = re.search(r"QWidget\s*\{([^}]*)\}", stylesheet)
        pane_rule = re.search(r"QTabWidget::pane\s*\{([^}]*)\}", stylesheet)
        if global_rule is None:
            return
        text = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", global_rule.group(1))
        surface = (
            re.search(r"(?:^|;)\s*background-color\s*:\s*([^;]+)", pane_rule.group(1))
            if pane_rule is not None else None
        )
        if text is None:
            return
        text_color = QColor(text.group(1).strip())
        surface_color = QColor(surface.group(1).strip()) if surface else QColor()
        if not text_color.isValid():
            return
        for label in self.findChildren(QLabel):
            if not label.property("toolGuidance") and label is not self._capability_lbl:
                continue
            palette = label.palette()
            palette.setColor(QPalette.ColorRole.WindowText, text_color)
            if surface_color.isValid() and label is self._capability_lbl:
                palette.setColor(QPalette.ColorRole.Window, surface_color)
            label.setPalette(palette)

    def _refresh_session_status(self, *_args) -> None:
        self._sync_guidance_palette()
        self._sync_paste_actions()
        self._session_status_lbl.clear()
        self._next_step_lbl.clear()
        self.queue_status_changed.emit("")

    def _sync_paste_actions(self) -> None:
        can_paste = self._canvas.has_image() and self._mask_clipboard is not None
        self._ze_paste_btn.setEnabled(can_paste)
        self._canvas.set_paste_available(can_paste)
        idx = self._az_slot_combo.currentIndex()
        can_paste_all = (
            self._canvas.has_image()
            and 0 <= idx < len(self._az_slots)
            and self._az_slots[idx] is not None
        )
        self._canvas.set_paste_all_available(can_paste_all)
        self._btn_paste_all_zones.setEnabled(can_paste_all)
        slot_idx = self._slot_combo.currentIndex()
        self._btn_slot_paste.setEnabled(
            self._canvas.has_image()
            and 0 <= slot_idx < len(self._mask_slots)
            and self._mask_slots[slot_idx] is not None
        )

    def _set_btn_save_enabled(self, v: bool) -> None:
        self._btn_save.setEnabled(v)

    # ---------------------------------------------------------------- slots

    def _on_show_highlights_toggled(self, checked: bool) -> None:
        """Master toggle: show or hide all zone overlays from the top button."""
        if checked:
            self._on_show_all_zones()
        else:
            self._on_hide_all_zones()
        # Keep the floating overlay Hide/Show button in sync.
        if hasattr(self, "_history_overlay"):
            self._history_overlay.set_all_zones_visible(checked)

    def _on_show_all_zones(self) -> None:
        """Make all zone overlays visible and sync the zone editor."""
        for idx in range(NUM_ZONES):
            self._canvas.set_zone_visible(idx, True)
        if hasattr(self, "_history_overlay"):
            self._history_overlay.set_all_zones_visible(True)
        self._refresh_zone_editor(self._ze_cur_idx)

    def _on_hide_all_zones(self) -> None:
        """Hide all zone overlays and sync the zone editor."""
        for idx in range(NUM_ZONES):
            self._canvas.set_zone_visible(idx, False)
        if hasattr(self, "_history_overlay"):
            self._history_overlay.set_all_zones_visible(False)
        self._refresh_zone_editor(self._ze_cur_idx)

    def _on_all_zones_from_overlay(self, show: bool) -> None:
        """Called by the Hide/Show All Zones button in the floating overlay (item 83)."""
        if show:
            self._on_show_all_zones()
        else:
            self._on_hide_all_zones()
        # Keep the sidebar Show Highlights checkbox in sync if present.
        if hasattr(self, "_btn_show_highlights"):
            self._btn_show_highlights.blockSignals(True)
            self._btn_show_highlights.setChecked(show)
            self._btn_show_highlights.blockSignals(False)

    def _on_zone_color_changed(self, zone_idx: int, rgb: tuple) -> None:
        """Propagate a user-chosen zone colour to the canvas and save settings."""
        r, g, b = rgb
        self._canvas.set_zone_color(zone_idx, r, g, b)
        self._save_settings()

    def _on_copy_mask(self, zone_idx: int) -> None:
        """Copy the painted zone of *zone_idx* into the single-slot clipboard."""
        arr = self._canvas.get_mask_as_array(zone_idx)
        if arr is None:
            QMessageBox.information(
                self, "Nothing to copy",
                f"Zone {zone_idx + 1} has no painted zone to copy."
            )
            return
        self._mask_clipboard = arr
        self._mask_clipboard_preserves_coverage = (
            self._canvas._soft_coverage_zones[zone_idx]
        )
        # Enable Paste button and the canvas context menu.
        self._sync_paste_actions()
        if self._sound is not None:
            self._sound.play_mask_copy()
        self._refresh_session_status()

    def _paste_single_zone(self, zone_idx: int, source, source_getter,
                           invalid_message: str, *,
                           preserve_coverage: Optional[bool] = None) -> bool:
        canvas = self._canvas
        if self._paste_preview_open:
            return False
        if not 0 <= zone_idx < NUM_ZONES or canvas.is_zone_locked(zone_idx):
            return False
        mode = self._paste_mode_combo.currentData()
        if preserve_coverage is None:
            preserve_coverage = (
                source is self._mask_clipboard
                and self._mask_clipboard_preserves_coverage
            )
        if mode not in ("replace", "add"):
            QMessageBox.warning(self, "Invalid Zone", "Choose a valid single-zone paste mode.")
            return False
        if not self._paste_preview_check.isChecked():
            if mode == "replace":
                success = canvas.set_mask_from_array(
                    zone_idx, source, sizing=self._paste_sizing_combo.currentData(),
                    preserve_coverage=preserve_coverage,
                )
            elif canvas.has_image() and 0 <= zone_idx < NUM_ZONES:
                try:
                    prepared = canvas._prepare_mask(
                        source, sizing=self._paste_sizing_combo.currentData(),
                        preserve_coverage=preserve_coverage,
                    )
                    destination_soft = canvas._soft_coverage_zones[zone_idx]
                    self._add_destination_coverage(
                        prepared, canvas._masks[zone_idx],
                        source_soft=preserve_coverage,
                        destination_soft=destination_soft,
                    )
                    result_soft = preserve_coverage or destination_soft
                except (ValueError, TypeError):
                    success = False
                except (MemoryError, OverflowError) as exc:
                    logger.warning("Cannot add zone coverage: %s", exc)
                    success = False
                else:
                    destination = canvas._masks[zone_idx]
                    undo_len, redo_len = len(canvas._undo_stack), len(canvas._redo_stack)
                    undo_top = canvas._undo_stack[-1] if undo_len else None
                    redo_top = canvas._redo_stack[-1] if redo_len else None
                    try:
                        canvas._commit_prepared_mask(zone_idx, prepared)
                        canvas._soft_coverage_zones[zone_idx] = result_soft
                    except (MemoryError, OverflowError) as exc:
                        # Do not disguise an exception after editing state has changed.
                        if (canvas._masks[zone_idx] is not destination
                                or len(canvas._undo_stack) != undo_len
                                or len(canvas._redo_stack) != redo_len
                                or (undo_len and canvas._undo_stack[-1] is not undo_top)
                                or (redo_len and canvas._redo_stack[-1] is not redo_top)):
                            raise
                        logger.warning("Cannot add zone coverage: %s", exc)
                        success = False
                    else:
                        success = True
            else:
                success = False
            if success:
                return True
            QMessageBox.warning(self, "Invalid Zone", invalid_message)
            return False
        if not canvas.has_image() or not 0 <= zone_idx < NUM_ZONES:
            return False
        self._paste_preview_open = True
        dialog = None
        changed = [False]
        commit_started = False

        def mark_changed(*_args):
            changed[0] = True

        try:
            image_ref = weakref.ref(canvas.get_source_image())
            active_zone = canvas.get_active_zone()
            destination = canvas._masks[zone_idx]
            alphas = tuple(canvas._zone_alphas)
            undo, redo = tuple(canvas._undo_stack), tuple(canvas._redo_stack)
            sizing = self._paste_sizing_combo.currentData()
            canvas._validate_mask(source)
            source_digest = _mask_digest(source)
            destination_digest = _mask_digest(destination)
            prepared = canvas._prepare_mask(
                source, sizing=sizing,
                preserve_coverage=preserve_coverage,
            )
            if mode == "add":
                destination_soft = canvas._soft_coverage_zones[zone_idx]
                self._add_destination_coverage(
                    prepared, destination,
                    source_soft=preserve_coverage,
                    destination_soft=destination_soft,
                )
                result_soft = preserve_coverage or destination_soft
            else:
                result_soft = preserve_coverage
            dialog = _MaskPastePreview(self, zone_idx, destination, prepared,
                                       self._paste_sizing_combo.currentText(), mode)
            canvas.mask_changed.connect(mark_changed)
            self._paste_mode_combo.currentIndexChanged.connect(mark_changed)
            self._paste_sizing_combo.currentIndexChanged.connect(mark_changed)
            try:
                accepted = dialog.exec() == QDialog.DialogCode.Accepted
            finally:
                canvas.mask_changed.disconnect(mark_changed)
                self._paste_mode_combo.currentIndexChanged.disconnect(mark_changed)
                self._paste_sizing_combo.currentIndexChanged.disconnect(mark_changed)
            if not accepted:
                return False
            try:
                stale = (changed[0] or image_ref() is None
                         or canvas.get_source_image() is not image_ref()
                         or canvas.get_active_zone() != active_zone
                         or canvas._masks[zone_idx] is not destination
                         or tuple(canvas._zone_alphas) != alphas
                         or len(canvas._undo_stack) != len(undo)
                         or len(canvas._redo_stack) != len(redo)
                         or any(a is not b for a, b in zip(canvas._undo_stack, undo))
                         or any(a is not b for a, b in zip(canvas._redo_stack, redo))
                         or self._paste_sizing_combo.currentData() != sizing
                         or self._paste_mode_combo.currentData() != mode
                         or _mask_digest(destination) != destination_digest
                         or source_getter() is not source
                         or _mask_digest(source) != source_digest)
            except (IndexError, TypeError, AttributeError, ValueError):
                stale = True
            if stale:
                QMessageBox.warning(self, "Paste preview expired",
                                    "The image, zone, source, sizing, or mode changed. Please preview the paste again.")
                return False
            commit_started = True
            canvas._commit_prepared_mask(zone_idx, prepared)
            canvas._soft_coverage_zones[zone_idx] = result_soft
            return True
        except (ValueError, TypeError, AttributeError, RuntimeError, MemoryError, OverflowError) as exc:
            if commit_started and (canvas._masks[zone_idx] is not destination
                                   or len(canvas._undo_stack) != len(undo)
                                   or len(canvas._redo_stack) != len(redo)
                                   or any(a is not b for a, b in zip(canvas._undo_stack, undo))
                                   or any(a is not b for a, b in zip(canvas._redo_stack, redo))):
                raise
            logger.warning("Cannot preview zone paste: %s", exc)
            QMessageBox.warning(self, "Invalid Zone", invalid_message)
            return False
        finally:
            if dialog is not None:
                dialog.deleteLater()
            self._paste_preview_open = False

    @staticmethod
    def _add_destination_coverage(
        prepared: np.ndarray, destination: np.ndarray, *,
        source_soft: bool = False, destination_soft: bool = False,
    ) -> None:
        # Preserve the long-standing add-paste priority: destination values win
        # at overlaps, while source values remain untouched elsewhere.
        if destination_soft and not source_soft:
            np.copyto(prepared, 255, where=prepared != 0)
        if source_soft and not destination_soft:
            np.copyto(prepared, 255, where=destination != 0)
        else:
            np.copyto(prepared, destination, where=destination != 0)

    def _on_paste_mask(self, zone_idx: int) -> None:
        """Paste the clipboard zone into *zone_idx* using the selected mode."""
        if self._mask_clipboard is None:
            QMessageBox.information(
                self, "Nothing to paste",
                "Copy a zone first using the 📋 Copy Zone button."
            )
            return
        if not self._canvas.has_image():
            return
        if not self._paste_single_zone(
                zone_idx, self._mask_clipboard, lambda: self._mask_clipboard,
                "The clipboard zone is not a valid two-dimensional zone."):
            return
        if self._sound is not None:
            self._sound.play_mask_paste()

    def _confirm_single_slot_change(self, idx: int, action: str) -> bool:
        """Confirm an occupied-slot change, rejecting state changed in the modal loop."""
        if getattr(self, "_slot_confirmation_open", False):
            return False
        canvas = self._canvas
        try:
            slots = tuple(self._mask_slots)
            names, info = tuple(self._mask_slot_names), tuple(self._mask_slot_info)
            target = slots[idx]
            target_digest = _mask_digest(target) if isinstance(target, np.ndarray) else None
            selected = self._slot_combo.currentIndex()
            image = canvas.get_source_image()
            source = canvas._src_arr
            zone = canvas.get_active_zone()
            masks = tuple(canvas._masks)
            source_mask = masks[zone] if action == "Replace" else None
            source_digest = _mask_digest(source_mask) if source_mask is not None else None
            alphas = tuple(canvas._zone_alphas)
            undo, redo = tuple(canvas._undo_stack), tuple(canvas._redo_stack)
        except (IndexError, TypeError, ValueError, AttributeError, MemoryError, OverflowError):
            return False

        changed = [False]

        def mark_changed(*_args):
            changed[0] = True

        model = self._slot_combo.model()
        signals = (canvas.mask_changed, canvas.zone_alpha_changed,
                   self._active_zone_combo.currentIndexChanged, self._slot_combo.currentIndexChanged,
                   model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged)
        for signal in signals:
            signal.connect(mark_changed)
        self._slot_confirmation_open = True
        try:
            name = names[idx] or f"Slot {idx + 1}"
            question = (f"Delete single-zone slot \"{name}\" (Slot {idx + 1})?"
                        if action == "Delete" else
                        f"{action} the saved zone in \"{name}\" (Slot {idx + 1})?")
            reply = QMessageBox.question(
                self, f"{action} single-zone slot?",
                f"{question}\n\n"
                "The existing session slot data will be lost. This does not change "
                "the image, canvas, or undo history.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
        finally:
            self._slot_confirmation_open = False
            for signal in signals:
                signal.disconnect(mark_changed)
        if reply != QMessageBox.StandardButton.Yes:
            return False
        try:
            valid = (
                not changed[0]
                and len(self._mask_slots) == len(slots)
                and all(a is b for a, b in zip(self._mask_slots, slots))
                and tuple(self._mask_slot_names) == names
                and tuple(self._mask_slot_info) == info
                and self._slot_combo.currentIndex() == selected
                and (target_digest is None or _mask_digest(target) == target_digest)
                and canvas.get_source_image() is image
                and canvas._src_arr is source
                and canvas.get_active_zone() == zone
                and len(canvas._masks) == len(masks)
                and all(a is b for a, b in zip(canvas._masks, masks))
                and (source_mask is None or _mask_digest(source_mask) == source_digest)
                and tuple(canvas._zone_alphas) == alphas
                and len(canvas._undo_stack) == len(undo)
                and len(canvas._redo_stack) == len(redo)
                and all(a is b for a, b in zip(canvas._undo_stack, undo))
                and all(a is b for a, b in zip(canvas._redo_stack, redo))
            )
        except (IndexError, TypeError, ValueError, AttributeError, MemoryError, OverflowError):
            valid = False
        if not valid:
            QMessageBox.warning(
                self, "Slot action expired",
                "The slot or canvas changed while the confirmation was open. "
                "Nothing was changed by this action; please try again.",
            )
        return valid

    def _on_save_to_slot(self, slot_idx: int) -> None:
        """Save the active zone into slot *slot_idx* (internal helper)."""
        if not 0 <= slot_idx < len(self._mask_slots):
            return
        active_zone = self._canvas.get_active_zone() if self._canvas.has_image() else -1
        if not self._canvas.has_image() or not 0 <= active_zone < NUM_ZONES:
            QMessageBox.information(
                self, "No image loaded",
                "Please open an image and paint a zone before saving to a slot."
            )
            return
        arr = self._canvas.get_mask_as_array(active_zone)
        if arr is None:
            QMessageBox.information(
                self, "Nothing to save",
                f"Zone {active_zone + 1} has no painted zone to save."
            )
            return
        try:
            self._canvas._validate_mask(arr)
        except (ValueError, TypeError, MemoryError, OverflowError):
            QMessageBox.warning(self, "Invalid Zone", "The active zone is not a valid mask.")
            return
        if self._mask_slots[slot_idx] is not None and not self._confirm_single_slot_change(slot_idx, "Replace"):
            return
        self._mask_slots[slot_idx] = arr.copy()
        self._mask_slot_soft_coverage[slot_idx] = (
            self._canvas._soft_coverage_zones[active_zone]
        )
        zone_name = ZONE_NAMES[active_zone] if active_zone < len(ZONE_NAMES) else f"Zone {active_zone + 1}"
        self._mask_slot_info[slot_idx] = zone_name
        self._update_slot_combo_item(slot_idx)
        self._persist_slot_store()
        # Refresh info label if this slot is currently selected
        if self._slot_combo.currentIndex() == slot_idx:
            self._on_slot_selected(slot_idx)
        if self._sound is not None:
            self._sound.play_mask_copy()

    def _on_paste_from_slot(self, slot_idx: int) -> None:
        """Paste the zone stored in slot *slot_idx* into the currently active zone."""
        if slot_idx < 0 or slot_idx >= len(self._mask_slots):
            return
        if self._mask_slots[slot_idx] is None:
            QMessageBox.information(
                self, "Slot empty",
                f"Slot {slot_idx + 1} is empty. Save a zone there first."
            )
            return
        if not self._canvas.has_image():
            QMessageBox.information(
                self, "No image loaded",
                "Please open an image before pasting a saved zone."
            )
            return
        active_zone = self._canvas.get_active_zone()
        if not self._paste_single_zone(
                active_zone, self._mask_slots[slot_idx], lambda: self._mask_slots[slot_idx],
                "The saved zone is not a valid two-dimensional zone.",
                preserve_coverage=self._mask_slot_soft_coverage[slot_idx]):
            return
        if self._sound is not None:
            self._sound.play_mask_paste()

    # ---- dropdown slot helpers -----------------------------------------

    def _update_slot_combo_item(self, idx: int) -> None:
        """Refresh the combo text for a single slot index."""
        custom = self._mask_slot_names[idx] if idx < len(self._mask_slot_names) else ""
        prefix = custom if custom else f"Slot {idx + 1}"
        info = self._mask_slot_info[idx]
        if self._mask_slots[idx] is None:
            label = f"{prefix}  —  (empty)"
        else:
            label = f"{prefix}  —  {info}"
        self._slot_combo.setItemText(idx, label)

    @staticmethod
    def _decode_slot_mask(record: object, budget: list[int]) -> Optional[np.ndarray]:
        if record is None:
            return None
        if not isinstance(record, dict):
            raise ValueError("Invalid saved mask record")
        shape = record.get("shape")
        encoded = record.get("data")
        if (not isinstance(shape, list) or len(shape) != 2
                or any(type(value) is not int or value <= 0 for value in shape)
                or not isinstance(encoded, str)):
            raise ValueError("Invalid saved mask dimensions")
        height, width = shape
        byte_count = height * width
        budget[0] += byte_count
        if byte_count > 32_000_000 or budget[0] > 128 * 1024 * 1024:
            raise ValueError("Saved masks exceed the storage limit")
        compressed = base64.b64decode(encoded, validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(compressed, byte_count + 1)
        if (len(raw) != byte_count or not decoder.eof
                or decoder.unused_data or decoder.unconsumed_tail):
            raise ValueError("Invalid compressed saved mask")
        return np.frombuffer(raw, dtype=np.uint8).reshape((height, width)).copy()

    @staticmethod
    def _encode_slot_mask(mask: Optional[np.ndarray], budget: list[int],
                          soft_coverage: bool = False):
        if mask is None:
            return None
        if (not isinstance(mask, np.ndarray) or mask.ndim != 2
                or mask.dtype != np.uint8 or not all(mask.shape)):
            raise ValueError("Invalid saved mask")
        height, width = map(int, mask.shape)
        byte_count = height * width
        budget[0] += byte_count
        if byte_count > 32_000_000 or budget[0] > 128 * 1024 * 1024:
            raise ValueError("Saved masks exceed the storage limit")
        raw = np.ascontiguousarray(mask).tobytes()
        return {
            "shape": [height, width],
            "data": base64.b64encode(zlib.compress(raw)).decode("ascii"),
            "soft_coverage": bool(soft_coverage),
        }

    def _slot_store_path(self) -> Path:
        return Path(user_data_directory()) / "alpha_painter_slots.json"

    def _restore_slot_store(self) -> None:
        path = self._slot_store_path()
        try:
            if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
                return
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(payload, dict)
                    or type(payload.get("version")) is not int
                    or payload.get("version") not in (1, 2)):
                raise ValueError("Unsupported saved-slot format")
            store_version = payload["version"]

            def decode_mask(record, budget):
                decoded = self._decode_slot_mask(record, budget)
                if decoded is not None and store_version == 1:
                    decoded = self._binary_compat_mask(decoded)
                return decoded

            def decode_soft_coverage(record):
                if store_version == 1 or record is None:
                    return False
                if not isinstance(record, dict):
                    raise ValueError("Invalid saved mask metadata")
                value = record.get("soft_coverage", False)
                if type(value) is not bool:
                    raise ValueError("Invalid saved coverage metadata")
                return value

            single = payload.get("single")
            layouts = payload.get("layouts")
            if (not isinstance(single, list) or not single
                    or len(single) > self._MASK_SLOT_COUNT
                    or not isinstance(layouts, list) or not layouts
                    or len(layouts) > self._AZ_SLOT_COUNT):
                raise ValueError("Invalid saved-slot collections")
            budget = [0]
            masks, mask_soft_coverage, infos, names = [], [], [], []
            for entry in single:
                if not isinstance(entry, dict):
                    raise ValueError("Invalid single-zone slot")
                info, name = entry.get("info"), entry.get("name")
                if (not isinstance(info, str) or len(info) > 160
                        or not isinstance(name, str) or len(name) > 80):
                    raise ValueError("Invalid single-zone slot metadata")
                mask_record = entry.get("mask")
                masks.append(decode_mask(mask_record, budget))
                mask_soft_coverage.append(decode_soft_coverage(mask_record))
                infos.append(info)
                names.append(name)

            (layout_masks, layout_soft, layout_alphas,
             layout_infos, layout_names) = [], [], [], [], []
            for entry in layouts:
                if not isinstance(entry, dict):
                    raise ValueError("Invalid full-layout slot")
                info, name = entry.get("info"), entry.get("name")
                records, alpha_data = entry.get("masks"), entry.get("alphas")
                if (not isinstance(info, str) or len(info) > 160
                        or not isinstance(name, str) or len(name) > 80
                        or not isinstance(records, list) or len(records) != NUM_ZONES
                        or not isinstance(alpha_data, dict)):
                    raise ValueError("Invalid full-layout slot metadata")
                decoded_alphas = {}
                for key, value in alpha_data.items():
                    if (not isinstance(key, str) or not key.isdecimal()
                            or type(value) is not int
                            or not 0 <= int(key) < NUM_ZONES or not 0 <= value <= 255):
                        raise ValueError("Invalid saved alpha value")
                    decoded_alphas[int(key)] = value
                layout_masks.append([
                    decode_mask(mask_record, budget)
                    for mask_record in records
                ])
                layout_soft.append([
                    decode_soft_coverage(mask_record) for mask_record in records
                ])
                layout_alphas.append(decoded_alphas)
                layout_infos.append(info)
                layout_names.append(name)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError,
                zlib.error, MemoryError, OverflowError, RecursionError) as exc:
            logger.warning("Ignoring invalid Alpha Painter saved slots at %s: %s", path, exc)
            return

        self._mask_slots, self._mask_slot_info, self._mask_slot_names = masks, infos, names
        self._mask_slot_soft_coverage = mask_soft_coverage
        self._az_slots, self._az_slot_alphas = layout_masks, layout_alphas
        self._az_slot_soft_coverage = layout_soft
        self._az_slot_info, self._az_slot_names = layout_infos, layout_names
        self._slot_combo.clear()
        for idx in range(len(masks)):
            self._slot_combo.addItem("")
            self._update_slot_combo_item(idx)
        self._az_slot_combo.clear()
        for idx in range(len(layout_masks)):
            self._az_slot_combo.addItem("")
            self._update_az_slot_combo_item(idx)
        self._btn_slot_del.setEnabled(len(masks) > 1)
        self._btn_slot_add.setEnabled(len(masks) < self._MASK_SLOT_COUNT)
        self._btn_az_slot_del.setEnabled(len(layout_masks) > 1)
        self._btn_az_slot_add.setEnabled(len(layout_masks) < self._AZ_SLOT_COUNT)
        self._on_slot_selected(self._slot_combo.currentIndex())
        self._on_az_slot_selected(self._az_slot_combo.currentIndex())

    def _persist_slot_store(self) -> None:
        budget = [0]
        try:
            if (not 1 <= len(self._mask_slots) <= self._MASK_SLOT_COUNT
                    or len(self._mask_slots) != len(self._mask_slot_info)
                    or len(self._mask_slots) != len(self._mask_slot_names)
                    or len(self._mask_slots) != len(self._mask_slot_soft_coverage)
                    or not 1 <= len(self._az_slots) <= self._AZ_SLOT_COUNT
                    or len(self._az_slots) != len(self._az_slot_alphas)
                    or len(self._az_slots) != len(self._az_slot_soft_coverage)
                    or len(self._az_slots) != len(self._az_slot_info)
                    or len(self._az_slots) != len(self._az_slot_names)):
                raise ValueError("Saved-slot collections are inconsistent")
            for snapshot, soft_flags, alphas in zip(
                    self._az_slots, self._az_slot_soft_coverage, self._az_slot_alphas):
                if snapshot is not None and (
                        not isinstance(snapshot, list) or len(snapshot) != NUM_ZONES):
                    raise ValueError("Invalid full-layout slot")
                if (snapshot is None) != (soft_flags is None) or (
                        soft_flags is not None and (
                            not isinstance(soft_flags, list)
                            or len(soft_flags) != NUM_ZONES
                            or any(type(value) is not bool for value in soft_flags)
                        )):
                    raise ValueError("Invalid full-layout coverage metadata")
                if (not isinstance(alphas, dict)
                        or any(type(zone) is not int or not 0 <= zone < NUM_ZONES
                               or type(alpha) is not int or not 0 <= alpha <= 255
                               for zone, alpha in alphas.items())):
                    raise ValueError("Invalid saved alpha values")
            payload = {
                "version": 2,
                "single": [
                    {
                        "name": self._mask_slot_names[index],
                        "info": self._mask_slot_info[index],
                        "mask": self._encode_slot_mask(
                            mask, budget, self._mask_slot_soft_coverage[index]
                        ),
                    }
                    for index, mask in enumerate(self._mask_slots)
                ],
                "layouts": [
                    {
                        "name": self._az_slot_names[index],
                        "info": self._az_slot_info[index],
                        "masks": [
                            self._encode_slot_mask(
                                mask, budget, self._az_slot_soft_coverage[index][zone]
                            ) for zone, mask in enumerate(snapshot)
                        ] if snapshot is not None else [None] * NUM_ZONES,
                        "alphas": {
                            str(zone): alpha
                            for zone, alpha in self._az_slot_alphas[index].items()
                        } if snapshot is not None else {},
                    }
                    for index, snapshot in enumerate(self._az_slots)
                ],
            }
            serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            encoded = serialized.encode("utf-8")
            if len(encoded) > 64 * 1024 * 1024:
                raise ValueError("Saved slots exceed the storage limit")
            path = self._slot_store_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with staged_output_path(path) as staged:
                Path(staged).write_bytes(encoded)
        except (OSError, ValueError, TypeError, MemoryError, OverflowError,
                RecursionError, IndexError) as exc:
            logger.warning("Could not persist Alpha Painter saved slots: %s", exc)

    def _on_slot_selected(self, idx: int) -> None:
        """Update info label and paste button state when the combo selection changes."""
        preview_ok = self._update_slot_thumbnail(idx)
        if idx < 0 or idx >= len(self._mask_slots):
            return
        if self._mask_slots[idx] is None:
            self._slot_info_lbl.setText(self._empty_single_zone_slot_text())
            self._btn_slot_paste.setEnabled(False)
        else:
            text = self._filled_single_zone_slot_text(self._mask_slot_info[idx])
            if not preview_ok:
                text += " Saved mask preview unavailable."
            self._slot_info_lbl.setText(text)
            self._btn_slot_paste.setEnabled(True)
        self._sync_paste_actions()

    def _update_slot_thumbnail(self, idx: int) -> bool:
        self._slot_dimensions_lbl.clear()
        self._slot_thumbnail.clear()
        self._slot_thumbnail.hide()
        self._slot_thumbnail_note.clear()
        if not 0 <= idx < len(self._mask_slots):
            return False
        mask = self._mask_slots[idx]
        if mask is None:
            return False
        try:
            if (not isinstance(mask, np.ndarray) or mask.ndim != 2
                    or not all(mask.shape) or mask.dtype.kind not in "buif"):
                return False
            # Validate in bounded chunks instead of allocating full-sized boolean arrays.
            if mask.dtype.kind not in "bu" or mask.dtype.itemsize > 1:
                for chunk in np.nditer(mask, flags=["external_loop", "buffered"],
                                       order="C", buffersize=65536):
                    if (not np.isfinite(chunk).all() or np.any(chunk < 0)
                            or np.any(chunk > 255)):
                        return False
            pixmap = _mask_preview_pixmap(mask, 128)
            if pixmap.isNull():
                return False
        except (ValueError, TypeError, MemoryError, OverflowError):
            return False
        height, width = mask.shape
        self._slot_dimensions_lbl.setText(f"Saved mask: {width:,} × {height:,} pixels")
        self._slot_thumbnail.setPixmap(pixmap)
        self._slot_thumbnail.show()
        note = "Mask coverage only: white is masked; black is unmasked."
        if max(height, width) > 128:
            note += " Downsampled thumbnail; small details may be hidden."
        self._slot_thumbnail_note.setText(note)
        return True

    def _on_save_to_slot_current(self) -> None:
        """Save active zone into the currently selected slot."""
        self._on_save_to_slot(self._slot_combo.currentIndex())

    def _on_paste_from_slot_current(self) -> None:
        """Paste the currently selected slot's zone into the active zone."""
        self._on_paste_from_slot(self._slot_combo.currentIndex())

    def _on_clear_slot_current(self) -> None:
        """Erase the stored zone from the currently selected slot."""
        idx = self._slot_combo.currentIndex()
        if idx < 0 or idx >= len(self._mask_slots):
            return
        if self._mask_slots[idx] is not None and not self._confirm_single_slot_change(idx, "Clear"):
            return
        self._mask_slots[idx] = None
        self._mask_slot_soft_coverage[idx] = False
        self._mask_slot_info[idx] = "(empty)"
        self._update_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_slot_selected(idx)

    def _on_slot_add(self) -> None:
        """Append a new empty slot to the list (max _MASK_SLOT_COUNT)."""
        if len(self._mask_slots) >= self._MASK_SLOT_COUNT:
            return
        idx = len(self._mask_slots)
        self._mask_slots.append(None)
        self._mask_slot_soft_coverage.append(False)
        self._mask_slot_info.append("(empty)")
        self._mask_slot_names.append("")
        self._slot_combo.addItem(f"Slot {idx + 1}  —  (empty)")
        self._slot_combo.setCurrentIndex(idx)
        self._persist_slot_store()
        self._btn_slot_del.setEnabled(len(self._mask_slots) > 1)
        self._btn_slot_add.setEnabled(len(self._mask_slots) < self._MASK_SLOT_COUNT)

    def _on_slot_del(self) -> None:
        """Delete the currently selected slot from the list."""
        if len(self._mask_slots) <= 1:
            return
        idx = self._slot_combo.currentIndex()
        if idx < 0 or idx >= len(self._mask_slots):
            return
        if self._mask_slots[idx] is not None and not self._confirm_single_slot_change(idx, "Delete"):
            return
        self._mask_slots.pop(idx)
        self._mask_slot_soft_coverage.pop(idx)
        self._mask_slot_info.pop(idx)
        self._mask_slot_names.pop(idx)
        self._slot_combo.removeItem(idx)
        # Renumber remaining combo items so labels stay accurate.
        for i in range(self._slot_combo.count()):
            custom = self._mask_slot_names[i] if self._mask_slot_names[i] else f"Slot {i + 1}"
            if self._mask_slots[i] is None:
                self._slot_combo.setItemText(i, f"{custom}  —  (empty)")
            else:
                self._slot_combo.setItemText(i, f"{custom}  —  {self._mask_slot_info[i]}")
        self._persist_slot_store()
        new_idx = min(idx, self._slot_combo.count() - 1)
        self._slot_combo.setCurrentIndex(new_idx)
        self._on_slot_selected(new_idx)
        self._btn_slot_del.setEnabled(len(self._mask_slots) > 1)
        self._btn_slot_add.setEnabled(len(self._mask_slots) < self._MASK_SLOT_COUNT)

    def _on_slot_rename(self) -> None:
        """Rename the currently selected saved-zone slot."""
        idx = self._slot_combo.currentIndex()
        if idx < 0 or idx >= len(self._mask_slots):
            return
        current_name = self._mask_slot_names[idx] if self._mask_slot_names[idx] else f"Slot {idx + 1}"
        new_name, ok = QInputDialog.getText(
            self, "Rename Slot", "Enter a new name for this slot:", text=current_name
        )
        if not ok:
            return
        new_name = new_name.strip()
        self._mask_slot_names[idx] = new_name
        self._update_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_slot_selected(idx)

    def _on_copy_all_zones(self) -> None:
        """Copy all painted zones into the currently selected full-layout slot."""
        if getattr(self, "_az_confirmation_open", False) or not self._canvas.has_image():
            return
        idx = self._az_slot_combo.currentIndex()
        if not self._valid_az_slot_index(idx):
            return
        try:
            snapshot = self._canvas.get_all_masks()
            if len(snapshot) != NUM_ZONES:
                raise ValueError("Invalid canvas layout")
            for mask in snapshot:
                self._canvas._validate_mask(mask)
            alphas = dict(enumerate(self._canvas._zone_alphas))
            if len(alphas) != NUM_ZONES or any(not 0 <= a <= 255 for a in alphas.values()):
                raise ValueError("Invalid canvas alpha values")
        except (ValueError, TypeError, AttributeError, MemoryError, OverflowError):
            QMessageBox.warning(self, "Invalid Zone Layout", "The canvas layout could not be saved.")
            return
        if self._az_slots[idx] is not None and not self._confirm_az_slot_change(idx, "Replace", snapshot):
            return
        self._az_slots[idx] = snapshot
        self._az_slot_soft_coverage[idx] = list(
            self._canvas._soft_coverage_zones
        )
        self._az_slot_alphas[idx] = alphas
        self._az_slot_info[idx] = "all zones"
        self._update_az_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_az_slot_selected(idx)
        if self._sound is not None:
            self._sound.play_mask_copy()

    def _on_paste_all_zones(self) -> None:
        """Paste all zones from the currently selected full-layout slot."""
        idx = self._az_slot_combo.currentIndex()
        if idx < 0 or idx >= len(self._az_slots):
            return
        if self._az_slots[idx] is None:
            return
        if not self._canvas.has_image():
            QMessageBox.information(
                self, "No image loaded",
                "Please open an image before pasting zones."
            )
            return
        alphas = self._az_slot_alphas[idx]
        if not self._canvas.set_all_masks(
                self._az_slots[idx], alpha_zones=alphas,
                sizing=self._paste_sizing_combo.currentData(),
                preserve_coverage=self._az_slot_soft_coverage[idx] or False):
            QMessageBox.warning(self, "Invalid Zone Layout", "The saved layout contains invalid zone data.")
            return
        for zone, alpha in alphas.items():
            if not self._canvas.is_zone_locked(zone):
                self._canvas.set_zone_alpha_label(zone, alpha)
        if alphas:
            self._refresh_zone_editor(self._ze_cur_idx)
            self._save_settings()
        if self._sound is not None:
            self._sound.play_mask_paste()

    def _on_paste_zone_from_alpha(self) -> None:
        """Paste the first shared zone from the Alpha/RGBA tool into the active zone (item 67)."""
        if not self._shared_zones:
            QMessageBox.information(
                self, "No zone from Alpha Fixer",
                "No zones have been copied from Alpha Fixer yet.\n\n"
                "In the Alpha Fixer tab, right-click the preview and\n"
                "choose 'Copy zones → Alpha Painter tool'."
            )
            return
        if not self._canvas.has_image():
            QMessageBox.information(self, "No image loaded",
                                    "Please open an image before pasting a zone.")
            return
        _alpha_val, bool_mask = self._shared_zones[0]
        if not self._paste_single_zone(
                self._canvas._active_zone, bool_mask, lambda: self._shared_zones[0][1],
                "The shared zone contains invalid zone data."):
            return
        if self._sound is not None:
            self._sound.play_mask_paste()

    def _on_paste_all_zones_from_alpha(self) -> None:
        """Paste all shared zones from the Alpha/RGBA tool into corresponding canvas zones (item 67)."""
        self._on_import_shared_zones()

    # ---- full-layout slot helpers ----------------------------------------

    def _valid_az_slot_index(self, idx: int) -> bool:
        count = len(self._az_slots)
        return (0 <= idx < count
                and len(self._az_slot_names) == len(self._az_slot_info)
                == len(self._az_slot_alphas) == self._az_slot_combo.count() == count)

    def _confirm_az_slot_change(self, idx: int, action: str, canvas_snapshot=None,
                                shared_snapshot=None) -> bool:
        """Confirm an occupied layout change and reject changes during the modal loop."""
        if getattr(self, "_az_confirmation_open", False):
            return False
        canvas = self._canvas

        def fingerprint(layout):
            return tuple(None if mask is None else _mask_digest(mask) for mask in layout)

        try:
            slot_list, names_list = self._az_slots, self._az_slot_names
            info_list, alpha_list = self._az_slot_info, self._az_slot_alphas
            slots = tuple(self._az_slots)
            names, info = tuple(self._az_slot_names), tuple(self._az_slot_info)
            slot_alphas = tuple(dict(a) for a in self._az_slot_alphas)
            target = slots[idx]
            target_masks = tuple(target)
            target_digest = fingerprint(target_masks)
            selected = self._az_slot_combo.currentIndex()
            image, source = canvas.get_source_image(), canvas._src_arr
            masks = tuple(canvas._masks)
            mask_list = canvas._masks
            alphas = tuple(canvas._zone_alphas)
            undo, redo = tuple(canvas._undo_stack), tuple(canvas._redo_stack)
            shared = tuple(self._shared_zones) if shared_snapshot is not None else None
            shared_list = self._shared_zones if shared is not None else None
            shared_alphas = tuple(alpha for alpha, _ in shared) if shared is not None else None
            shared_masks = tuple(mask for _, mask in shared) if shared is not None else None
            shared_digest = fingerprint(mask for _, mask in shared) if shared is not None else None
            canvas_digest = fingerprint(canvas_snapshot) if canvas_snapshot is not None else None
        except (IndexError, TypeError, ValueError, AttributeError, MemoryError, OverflowError):
            QMessageBox.warning(self, "Slot action unavailable",
                                "The slot or source could not be safely checked. Nothing was changed.")
            return False

        changed = [False]

        def mark_changed(*_args):
            changed[0] = True

        model = self._az_slot_combo.model()
        signals = (canvas.mask_changed, canvas.zone_alpha_changed,
                   self._az_slot_combo.currentIndexChanged, model.rowsInserted,
                   model.rowsRemoved, model.modelReset, model.dataChanged)
        for signal in signals:
            signal.connect(mark_changed)
        self._az_confirmation_open = True
        try:
            name = names[idx] or f"Slot {idx + 1}"
            reply = QMessageBox.question(
                self, f"{action} full-layout slot?",
                f'{action} full-layout slot "{name}" (Slot {idx + 1})?\n\n'
                "The existing session slot masks and saved alpha values will be lost. "
                "Slot changes cannot be undone. This does not change the image, canvas, or undo history.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
        finally:
            self._az_confirmation_open = False
            for signal in signals:
                signal.disconnect(mark_changed)
        if reply != QMessageBox.StandardButton.Yes:
            return False
        try:
            valid = (
                not changed[0]
                and self._az_slots is slot_list and self._az_slot_names is names_list
                and self._az_slot_info is info_list and self._az_slot_alphas is alpha_list
                and len(self._az_slots) == len(slots)
                and all(a is b for a, b in zip(self._az_slots, slots))
                and tuple(self._az_slot_names) == names
                and tuple(self._az_slot_info) == info
                and tuple(self._az_slot_alphas) == slot_alphas
                and self._az_slot_combo.currentIndex() == selected
                and len(target) == len(target_masks)
                and all(a is b for a, b in zip(target, target_masks))
                and fingerprint(target) == target_digest
                and canvas.get_source_image() is image and canvas._src_arr is source
                and canvas._masks is mask_list
                and len(canvas._masks) == len(masks)
                and all(a is b for a, b in zip(canvas._masks, masks))
                and tuple(canvas._zone_alphas) == alphas
                and len(canvas._undo_stack) == len(undo) and len(canvas._redo_stack) == len(redo)
                and all(a is b for a, b in zip(canvas._undo_stack, undo))
                and all(a is b for a, b in zip(canvas._redo_stack, redo))
                and (canvas_digest is None or fingerprint(canvas._masks) == canvas_digest)
                and (shared is None or (
                    self._shared_zones is shared_list
                    and len(self._shared_zones) == len(shared)
                    and all(a is b for a, b in zip(self._shared_zones, shared))
                    and tuple(alpha for alpha, _ in self._shared_zones) == shared_alphas
                    and all(mask is old for (_, mask), old in zip(self._shared_zones, shared_masks))
                    and fingerprint(mask for _, mask in self._shared_zones) == shared_digest))
            )
        except (IndexError, TypeError, ValueError, AttributeError, MemoryError, OverflowError):
            valid = False
        if not valid:
            QMessageBox.warning(self, "Slot action expired",
                                "The slot or source changed while confirmation was open. "
                                "Nothing was changed by this action; please try again.")
        return valid

    def _update_az_slot_combo_item(self, idx: int) -> None:
        """Refresh the combo text for a single full-layout slot index."""
        custom = self._az_slot_names[idx] if idx < len(self._az_slot_names) else ""
        prefix = custom if custom else f"Slot {idx + 1}"
        if self._az_slots[idx] is None:
            label = f"{prefix}  —  (empty)"
        else:
            label = f"{prefix}  —  {self._az_slot_info[idx]}"
        self._az_slot_combo.setItemText(idx, label)

    def _on_az_slot_selected(self, idx: int) -> None:
        """Update info label and paste button when the all-zones combo changes."""
        if idx < 0 or idx >= len(self._az_slots):
            return
        if self._az_slots[idx] is None:
            self._az_slot_info_lbl.setText(self._empty_full_layout_slot_text())
            self._btn_paste_all_zones.setEnabled(False)
        else:
            self._az_slot_info_lbl.setText(
                self._filled_full_layout_slot_text(self._az_slot_info[idx])
            )
            self._btn_paste_all_zones.setEnabled(True)
        self._sync_paste_actions()

    def _on_az_slot_clear(self) -> None:
        """Erase the snapshot stored in the currently selected full-layout slot."""
        if getattr(self, "_az_confirmation_open", False):
            return
        idx = self._az_slot_combo.currentIndex()
        if not self._valid_az_slot_index(idx):
            return
        if self._az_slots[idx] is not None and not self._confirm_az_slot_change(idx, "Clear"):
            return
        self._az_slots[idx] = None
        self._az_slot_soft_coverage[idx] = None
        self._az_slot_alphas[idx] = {}
        self._az_slot_info[idx] = "(empty)"
        self._update_az_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_az_slot_selected(idx)

    def _on_az_slot_add(self) -> None:
        """Append a new empty full-layout slot to the list (max _AZ_SLOT_COUNT)."""
        if len(self._az_slots) >= self._AZ_SLOT_COUNT:
            return
        idx = len(self._az_slots)
        self._az_slots.append(None)
        self._az_slot_soft_coverage.append(None)
        self._az_slot_alphas.append({})
        self._az_slot_info.append("(empty)")
        self._az_slot_names.append("")
        self._az_slot_combo.addItem(f"Slot {idx + 1}  —  (empty)")
        self._az_slot_combo.setCurrentIndex(idx)
        self._persist_slot_store()
        self._btn_az_slot_del.setEnabled(len(self._az_slots) > 1)
        self._btn_az_slot_add.setEnabled(len(self._az_slots) < self._AZ_SLOT_COUNT)

    def _on_az_slot_del(self) -> None:
        """Delete the currently selected full-layout slot from the list."""
        if getattr(self, "_az_confirmation_open", False) or len(self._az_slots) <= 1:
            return
        idx = self._az_slot_combo.currentIndex()
        if not self._valid_az_slot_index(idx):
            return
        if self._az_slots[idx] is not None and not self._confirm_az_slot_change(idx, "Delete"):
            return
        self._az_slots.pop(idx)
        self._az_slot_soft_coverage.pop(idx)
        self._az_slot_alphas.pop(idx)
        self._az_slot_info.pop(idx)
        self._az_slot_names.pop(idx)
        self._az_slot_combo.removeItem(idx)
        # Renumber remaining combo items so labels stay accurate.
        for i in range(self._az_slot_combo.count()):
            custom = self._az_slot_names[i] if self._az_slot_names[i] else f"Slot {i + 1}"
            if self._az_slots[i] is None:
                self._az_slot_combo.setItemText(i, f"{custom}  —  (empty)")
            else:
                self._az_slot_combo.setItemText(i, f"{custom}  —  {self._az_slot_info[i]}")
        self._persist_slot_store()
        new_idx = min(idx, self._az_slot_combo.count() - 1)
        self._az_slot_combo.setCurrentIndex(new_idx)
        self._on_az_slot_selected(new_idx)
        self._btn_az_slot_del.setEnabled(len(self._az_slots) > 1)
        self._btn_az_slot_add.setEnabled(len(self._az_slots) < self._AZ_SLOT_COUNT)

    def _on_az_slot_rename(self) -> None:
        """Rename the currently selected full-layout slot."""
        idx = self._az_slot_combo.currentIndex()
        if idx < 0 or idx >= len(self._az_slots):
            return
        current_name = self._az_slot_names[idx] if self._az_slot_names[idx] else f"Slot {idx + 1}"
        new_name, ok = QInputDialog.getText(
            self, "Rename Slot", "Enter a new name for this slot:", text=current_name
        )
        if not ok:
            return
        new_name = new_name.strip()
        self._az_slot_names[idx] = new_name
        self._update_az_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_az_slot_selected(idx)

    # ------------------------------------------------------------------
    # Cross-tool zone sharing: receive zones from the Alpha & RGBA tool
    # ------------------------------------------------------------------

    def receive_shared_zones(self, zones: list) -> None:
        """Store alpha zone data shared from the Alpha & RGBA Adjuster tool.

        Called by MainWindow when the user right-clicks the compare preview
        in the Alpha & RGBA Adjuster and selects "Copy zones → Selective Alpha
        tool".  The zones are held in memory until the user explicitly clicks
        the Import button.

        When exactly one zone is received it is also automatically copied to
        the zone clipboard so the user can paste it directly without any
        extra clicks (item 23).

        Parameters
        ----------
        zones : list of ``(alpha_value, bool_mask)`` tuples as produced by
                :func:`~selective_alpha_processor.detect_alpha_zones`.
        """
        if not zones:
            return
        import numpy as np_imp
        try:
            shared = []
            for alpha, mask in zones:
                self._canvas._validate_mask(mask)
                if not 0 <= alpha <= 255:
                    raise ValueError("Invalid zone alpha.")
                shared.append((int(alpha), mask.astype(bool)))
        except (ValueError, TypeError):
            QMessageBox.warning(self, "Invalid Shared Zones", "The shared zones contain invalid alpha or zone data.")
            return
        self._shared_zones = zones = shared
        # Mark the canvas alpha-paste menu items as available (item 67).
        self._canvas.set_alpha_paste_available(True)
        count = len(zones)
        _display_max = 7
        displayed = zones[:_display_max]
        suffix = "…" if count > _display_max else ""

        # Auto-copy to zone clipboard when exactly one zone is sent (item 23).
        if count == 1:
            alpha_val, bool_mask = zones[0]
            self._mask_clipboard = (bool_mask.astype(np_imp.uint8) * 255)
            self._mask_clipboard_preserves_coverage = False
            self._ze_paste_btn.setEnabled(True)
            clipboard_note = f"\n📋 α={alpha_val} copied to the zone clipboard."
        else:
            clipboard_note = ""

        self._import_shared_status.setText(
            f"✅ {count} shared zone(s) received"
            f" (α: {', '.join(str(v) for v, _ in displayed)}{suffix})"
            f"{clipboard_note}"
        )
        self._import_shared_status.show()
        self._btn_import_shared.setEnabled(True)
        self._btn_import_to_az_slot.setEnabled(True)
        self._btn_import_zone_to_clipboard.setEnabled(True)
        self._import_toggle.setChecked(True)
        self._import_reveal_timer.start(0)
        self._refresh_session_status()

    def receive_shared_alpha_channel(self, alpha_channel: np.ndarray) -> None:
        """Store a detached 8-bit reference channel received from Alpha Fixer."""
        if (not isinstance(alpha_channel, np.ndarray)
                or alpha_channel.ndim != 2
                or not all(alpha_channel.shape)
                or alpha_channel.dtype != np.uint8
                or alpha_channel.size > 64_000_000):
            QMessageBox.warning(
                self, "Invalid Reference Alpha",
                "The shared alpha channel must be a bounded two-dimensional 8-bit image.",
            )
            return
        self._shared_alpha_channel = np.array(alpha_channel, dtype=np.uint8, copy=True)
        self._invalidate_live_preview()
        self._canvas._reference_alpha_available = True
        self._use_shared_alpha.setEnabled(True)
        self._reference_brush_check.setEnabled(True)
        self._reference_alpha_source_lbl.setText("Reference alpha source: Alpha Fixer")
        self._btn_preview_alpha_difference.setEnabled(self._canvas.has_image())
        self._import_shared_status.setText(
            "Full alpha channel received "
            f"({alpha_channel.shape[1]} × {alpha_channel.shape[0]}). "
            "Enable reference restoration to apply exact 8-bit values over painted zones."
        )
        self._import_shared_status.show()
        self._reference_alpha_advanced_toggle.setChecked(True)
        self._refresh_session_status()

    def _load_reference_alpha_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Reference Texture", "",
            "Images (*.png *.tif *.tiff *.bmp *.tga *.webp *.jpg *.jpeg *.dds *.gif *.ico *.pcx *.avif *.qoi *.jp2 *.xnb *.tim)",
        )
        if not path:
            return
        source = None
        channel = None
        try:
            source = load_image(path, pixel_limit=64_000_000)
            if "A" in source.getbands():
                channel = source.getchannel("A")
            else:
                channel = source.convert("L")
            self.receive_shared_alpha_channel(
                np.asarray(channel, dtype=np.uint8).copy()
            )
            if self._shared_alpha_channel is not None:
                self._reference_alpha_source_lbl.setText(
                    f"Reference alpha source: {Path(path).name}"
                )
                self._reference_brush_check.setChecked(True)
        except Exception as error:
            QMessageBox.warning(self, "Cannot Load Reference Texture", str(error))
        finally:
            if channel is not None:
                channel.close()
            if source is not None:
                source.close()

    def _set_reference_restore_brush_enabled(self, enabled: bool) -> None:
        self._canvas._reference_restore_brush_enabled = bool(enabled)
        if enabled:
            self._canvas.set_tool("restore")
        self._canvas._composite_dirty = True
        self._canvas.update()
        self._update_reference_restore_coverage()
        self._update_status()

    def _prepare_shared_alpha_for_canvas(self) -> np.ndarray:
        if self._shared_alpha_channel is None or not self._canvas.has_image():
            raise ValueError("Receive a reference alpha channel and open a canvas image first.")
        with Image.fromarray(self._shared_alpha_channel, mode="L") as source:
            with prepare_reference_alpha(
                source, (self._canvas._img_w, self._canvas._img_h),
                resampling=self._reference_alpha_resampling.currentData(),
                placement=self._reference_alpha_placement.currentData(),
                offset=(
                    self._reference_alpha_offset_x.value(),
                    self._reference_alpha_offset_y.value(),
                ),
            ) as aligned:
                return np.asarray(aligned, dtype=np.uint8).copy()

    def _invalidate_live_preview(self, *_args) -> None:
        self._canvas._composite_dirty = True
        self._canvas.update()

    def _reference_output_args(self, coverage_masks, box=None) -> dict:
        has_brush = (
            self._reference_brush_check.isChecked()
            and self._canvas._reference_restore_mask is not None
            and (self._canvas._composite_reference_count > 0 if box is not None
                 else bool(np.any(self._canvas._reference_restore_mask)))
        )
        if not self._use_shared_alpha.isChecked() and not has_brush:
            return {}
        reference_alpha = self._prepare_shared_alpha_for_canvas()
        if box is None:
            box = (0, 0, self._canvas._img_w, self._canvas._img_h)
        x0, y0, x1, y1 = box
        reference_alpha = reference_alpha[y0:y1, x0:x1]
        reference_mask = (
            np.asarray(self._canvas._reference_restore_mask[y0:y1, x0:x1],
                       dtype=np.uint8).copy()
            if has_brush else np.zeros(
                (y1 - y0, x1 - x0), dtype=np.uint8
            )
        )
        if self._use_shared_alpha.isChecked():
            locked_coverage = np.zeros_like(reference_mask, dtype=bool)
            for index, mask in enumerate(coverage_masks):
                if mask is None or not self._canvas._zone_output_enabled[index]:
                    continue
                values = np.asarray(mask, dtype=np.uint8)
                strength = np.where(
                    (values == 1) | (values == 255), 255, values
                ).astype(np.uint8)
                if self._canvas._zone_locked[index]:
                    locked_coverage |= strength > 0
                    continue
                reference_mask = np.maximum(reference_mask, strength)
            reference_mask[locked_coverage] = 0
        return {"reference_alpha": reference_alpha, "reference_mask": reference_mask}

    def _preview_reference_alpha_difference(self) -> None:
        if not self._canvas.has_image() or self._shared_alpha_channel is None:
            return
        try:
            reference = self._prepare_shared_alpha_for_canvas()
            with self._canvas.get_source_image().getchannel("A") as source_alpha:
                source = np.asarray(source_alpha, dtype=np.uint8).copy()
            difference = np.abs(
                source.astype(np.int16) - reference.astype(np.int16)
            ).astype(np.uint8)
            changed = int(np.count_nonzero(difference))
            maximum = int(difference.max(initial=0))
            mean = float(difference.mean())
            dialog = QDialog(self)
            dialog.setWindowTitle("Reference Alpha Difference")
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel(
                f"{changed:,} differing pixels · mean difference {mean:.2f} · "
                f"maximum {maximum}/255"
            ))
            preview_row = QHBoxLayout()
            for title, pixels in (
                ("Canvas alpha", source),
                ("Aligned reference", reference),
                ("Absolute difference", difference),
            ):
                column = QVBoxLayout()
                column.addWidget(QLabel(title))
                height, width = pixels.shape
                qimage = QImage(
                    pixels.data, width, height, pixels.strides[0],
                    QImage.Format.Format_Grayscale8,
                ).copy()
                pixmap = QPixmap.fromImage(qimage).scaled(
                    320, 320, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
                image_label = QLabel()
                image_label.setPixmap(pixmap)
                image_label.setAccessibleName(f"{title} preview")
                column.addWidget(image_label)
                preview_row.addLayout(column)
            layout.addLayout(preview_row)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.reject)
            buttons.accepted.connect(dialog.accept)
            layout.addWidget(buttons)
            dialog.exec()
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, "Cannot Compare Alpha", str(error))

    def _on_import_shared_zones(self) -> None:
        """Import the zones previously received from the Alpha & RGBA Adjuster.

        Populates the canvas masks and syncs the zone UI rows (alpha spinboxes
        and visibility toggles) for each received zone.  The entire operation
        is a single undo step so the user can revert with Ctrl+Z.
        """
        if not self._shared_zones:
            QMessageBox.information(
                self, "No zones to import",
                "No zones have been copied from Alpha Fixer yet.\n\n"
                + self._shared_zone_import_instructions()
            )
            return
        if not self._canvas.has_image():
            QMessageBox.information(
                self, "No image loaded",
                "Please open an image in Alpha Painter before importing zones."
            )
            return

        # populate_zones_from_detection handles undo snapshotting.
        if not self._canvas.populate_zones_from_detection(
                self._shared_zones, undo_alphas=True, sizing=self._paste_sizing_combo.currentData()):
            QMessageBox.warning(self, "Invalid Zone Layout", "The shared zones contain invalid zone data.")
            return

        # Sync UI for each imported zone.
        for i, (alpha_val, _) in enumerate(self._shared_zones):
            if i >= NUM_ZONES:
                break
            if not self._canvas.is_zone_locked(i):
                self._canvas.set_zone_alpha_label(i, alpha_val)
            self._canvas.set_zone_visible(i, True)
        self._refresh_zone_editor(self._ze_cur_idx)

        self._on_show_all_zones()
        self._btn_show_highlights.setChecked(True)
        self._save_settings()

        if self._sound is not None:
            self._sound.play_mask_paste()

        # Update import status to reflect that zones have been applied.
        count = len(self._shared_zones)
        self._import_shared_status.setText(
            f"✅ {count} shared zone(s) imported to the canvas."
        )
        self._import_shared_status.show()
        self._refresh_session_status()

    def _on_import_to_az_slot(self) -> None:
        """Save all shared zones to the currently selected full-layout slot (item 22).

        Converts the (alpha_value, bool_mask) pairs from the Alpha tool into the
        snapshot format expected by _az_slots and stores them in the active slot.
        """
        if getattr(self, "_az_confirmation_open", False) or not self._shared_zones:
            return
        idx = self._az_slot_combo.currentIndex()
        if not self._valid_az_slot_index(idx):
            return
        # Build a NUM_ZONES-length snapshot list (same format as get_all_masks())
        try:
            num_z = len(self._shared_zones)
            snapshot: list = [None] * NUM_ZONES
            alphas = {}
            for i, (alpha, mask) in enumerate(self._shared_zones):
                self._canvas._validate_mask(mask)
                if not 0 <= alpha <= 255:
                    raise ValueError("Invalid shared alpha")
                if i < NUM_ZONES:
                    snapshot[i] = mask.astype(np.uint8) * 255
                    alphas[i] = alpha
        except (ValueError, TypeError, AttributeError, MemoryError, OverflowError):
            QMessageBox.warning(self, "Invalid Zone Layout", "The shared zones could not be saved.")
            return
        if self._az_slots[idx] is not None and not self._confirm_az_slot_change(
                idx, "Replace", shared_snapshot=snapshot):
            return
        self._az_slots[idx] = snapshot
        self._az_slot_alphas[idx] = alphas
        self._az_slot_info[idx] = f"{num_z} zone(s) from Alpha tool"
        self._update_az_slot_combo_item(idx)
        self._persist_slot_store()
        self._on_az_slot_selected(idx)
        self._import_shared_status.setText(
            f"✅ {num_z} shared zone(s) saved to Full Layout Slot {idx + 1}."
        )
        self._import_shared_status.show()
        if self._sound is not None:
            self._sound.play_mask_copy()
        self._refresh_session_status()

    def _on_import_zone_to_clipboard(self) -> None:
        """Copy one zone from shared zones to the zone clipboard (item 23).

        If more than one zone was imported, a small picker dialog is shown so
        the user can select which zone to copy.  The mask is placed in
        ``_mask_clipboard`` so it can be pasted via the 'Paste Zone' button.
        """
        if not self._shared_zones:
            return
        import numpy as np_imp
        if len(self._shared_zones) == 1:
            zone_idx = 0
        else:
            from ._ui_utils import fit_dialog_to_screen
            items = [
                f"Zone {i + 1}  (α = {av})"
                for i, (av, _) in enumerate(self._shared_zones)
            ]
            dialog = QInputDialog(self)
            dialog.setWindowTitle("Select Zone")
            dialog.setLabelText("Choose a zone to copy to the zone clipboard:")
            dialog.setComboBoxItems(items)
            dialog.setComboBoxEditable(False)
            label = dialog.findChild(QLabel)
            label.setWordWrap(True)
            screen = dialog.screen()
            if screen is not None:
                label.setMaximumWidth(max(1, screen.availableGeometry().width() - 64))
            dialog.setSizeGripEnabled(True)
            fit_dialog_to_screen(dialog)
            fit_timer = QTimer(dialog)
            fit_timer.setSingleShot(True)
            fit_timer.timeout.connect(lambda: fit_dialog_to_screen(dialog))
            fit_timer.start(0)
            try:
                if dialog.exec() != QInputDialog.DialogCode.Accepted:
                    return
                zone_idx = items.index(dialog.textValue())
            finally:
                dialog.deleteLater()
        _alpha_val, bool_mask = self._shared_zones[zone_idx]
        self._mask_clipboard = (bool_mask.astype(np_imp.uint8) * 255)
        self._mask_clipboard_preserves_coverage = False
        self._ze_paste_btn.setEnabled(True)
        self._import_shared_status.setText(
            f"✅ Zone {zone_idx + 1} copied to the zone clipboard."
        )
        self._import_shared_status.show()
        if self._sound is not None:
            self._sound.play_mask_copy()
        self._refresh_session_status()

    def _on_open(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Image",
            "",
            "Images (*.png *.jpg *.jpeg *.jfif *.jpe *.bmp *.tiff *.tif *.webp *.tga *.gif *.ico *.dds);;All Files (*)",
        )
        if path:
            self.open_image_path(path)

    def _workspace_signature(self) -> bytes:
        """Capture editable output state without retaining another copy of the masks."""
        canvas = self._canvas
        digest = hashlib.sha256()
        settings = (
            canvas._zone_alphas, canvas._zone_output_enabled,
            canvas._zone_priorities, canvas._zone_locked,
            canvas._soft_coverage_zones,
            self._use_shared_alpha.isChecked(),
            self._reference_brush_check.isChecked(),
            self._reference_alpha_placement.currentData(),
            self._reference_alpha_resampling.currentData(),
            self._reference_alpha_offset_x.value(),
            self._reference_alpha_offset_y.value(),
        )
        digest.update(repr(settings).encode("utf-8"))
        for array in (*canvas._masks, canvas._reference_restore_mask,
                      self._shared_alpha_channel):
            if array is None:
                digest.update(b"none")
            else:
                digest.update(repr((array.shape, array.dtype.str)).encode("ascii"))
                digest.update(np.ascontiguousarray(array).tobytes())
        return digest.digest()

    def _on_canvas_files_dropped(self, paths: list[str]) -> None:
        if len(paths) != 1 or not paths[0]:
            QMessageBox.warning(
                self, "Open Image",
                "Drop one local image at a time into Alpha Painter.",
            )
            return
        self.open_image_path(paths[0])

    def open_image_path(self, path: str) -> bool:
        """Open one image, protecting the current unsaved painting."""
        path = os.fspath(path)
        if (not os.path.isfile(path)
                or Path(path).suffix.lower() not in Image.registered_extensions()):
            QMessageBox.warning(
                self, "Open Image",
                "Choose one supported local image, such as PNG, JPEG, TIFF, WebP or DDS.",
            )
            return False
        if (self._canvas.has_image()
                and self._saved_workspace_signature is not None
                and self._workspace_signature() != self._saved_workspace_signature):
            answer = QMessageBox.question(
                self, "Discard unsaved changes?",
                "Opening another image will discard your unsaved painting. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        # Warn the user if the selected format does not support alpha channels.
        _, ext = os.path.splitext(path)
        if ext.lower() in _NO_ALPHA_EXTS:
            ans = QMessageBox.warning(
                self,
                "Format Does Not Support Alpha",
                f"The file you selected ({ext.upper() or 'unknown format'}) does not support a full "
                f"per-pixel alpha (transparency) channel.\n\n"
                f"The image will be loaded as-is for zone painting.\n"
                f"To preserve the alpha output you must save the result as PNG.\n\n"
                f"The Save dialog will suggest a PNG filename automatically.",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            )
            if ans == QMessageBox.StandardButton.Cancel:
                return False
        try:
            loaded = self._canvas.load_image(path)
        except MemoryError:
            QMessageBox.critical(
                self, "Load Error",
                "Not enough memory to load this image.\n"
                "Try a smaller file or close other applications."
            )
            return False
        except Exception as exc:
            QMessageBox.critical(
                self, "Load Error",
                f"An unexpected error occurred while loading the image:\n{exc}\n\n"
                "Please try a different file."
            )
            return False
        if not loaded:
            QMessageBox.warning(self, "Load Error", f"Could not load:\n{path}")
            return False
        self._src_path = path
        self._btn_save.setEnabled(True)
        # Clear result history
        if self._result_img is not None:
            self._result_img.close()
            self._result_img = None
        for img in self._result_history:
            img.close()
        self._result_history.clear()
        # Auto-populate zone masks if the image has multiple distinct alphas.
        try:
            self._auto_populate_zones_from_image()
        except Exception as _exc:
            import logging as _log
            _log.getLogger(__name__).warning(
                "Auto-populate zones skipped after load error: %s", _exc
            )
            # Non-fatal: image is loaded; auto-detection just skipped
        self._zone_coverage_timer.stop()
        self._update_zone_coverage()
        self._refresh_session_status()
        self._saved_workspace_signature = self._workspace_signature()
        self._update_status()
        return True

    def _auto_populate_zones_from_image(self) -> int:
        """Auto-detect distinct alpha zones in the loaded image and populate them.

        When the source image contains 2–20 significant distinct alpha values
        (each covering ≥ 0.5 % of pixels) the method automatically:
          - Paints each zone mask to cover pixels sharing that alpha value.
          - Sets the corresponding alpha spinbox to the detected value.
          - Makes all populated zones visible.

        If the image has more than NUM_ZONES significant alpha values (continuous
        gradient), the NUM_ZONES most pixel-dominant zones are used.
        The entire operation is a single undo step.
        """
        src_img = self._canvas.get_source_image()
        if src_img is None:
            return 0

        # Build RGBA array for analysis.
        if src_img.mode == "RGBA":
            arr = np.array(src_img, dtype=np.uint8)
        else:
            tmp = src_img.convert("RGBA")
            try:
                arr = np.array(tmp, dtype=np.uint8)
            finally:
                tmp.close()

        zones = detect_alpha_zones(arr)
        del arr  # free memory; masks will be stored inside the canvas

        if not zones:
            self._btn_show_highlights.blockSignals(True)
            self._btn_show_highlights.setChecked(True)
            self._btn_show_highlights.blockSignals(False)
            self._on_show_all_zones()
            return 0

        # Populate canvas masks in one undo step.
        self._canvas.populate_zones_from_detection(zones, undo_alphas=True)

        # Sync alpha values and zone visibility.
        for i, (alpha_val, _) in enumerate(zones):
            if i >= NUM_ZONES:
                break
            if not self._canvas.is_zone_locked(i):
                self._canvas.set_zone_alpha_label(i, alpha_val)
            self._canvas.set_zone_visible(i, True)

        # Sample per-zone colors from the source image pixels
        src_img = self._canvas.get_source_image()
        if src_img is not None:
            try:
                rgba_arr = np.array(src_img.convert("RGBA"), dtype=np.uint8)
                for i, (_, bool_mask) in enumerate(zones):
                    if i >= NUM_ZONES:
                        break
                    if not bool_mask.any():
                        continue
                    avg_r = int(rgba_arr[bool_mask, 0].mean())
                    avg_g = int(rgba_arr[bool_mask, 1].mean())
                    avg_b = int(rgba_arr[bool_mask, 2].mean())
                    self._canvas.set_zone_color(i, avg_r, avg_g, avg_b)
            except Exception:
                pass  # Fall back to preset colors

        self._refresh_zone_editor(self._ze_cur_idx)
        self._refresh_zone_combo_icons()
        self._refresh_zone_display_names()

        # Reveal populated zones only when multiple alpha values were detected.
        show_highlights = len(zones) > 1
        self._btn_show_highlights.blockSignals(True)
        self._btn_show_highlights.setChecked(show_highlights)
        self._btn_show_highlights.blockSignals(False)
        if show_highlights:
            self._on_show_all_zones()
        else:
            self._on_hide_all_zones()
        return len(zones)

    def _on_save(self) -> None:
        if not self._canvas.has_image():
            return
        if not self._on_apply():
            return

        # Always default to a .png path – PNG is the only widely-supported
        # format that preserves a full per-pixel alpha channel.
        base = os.path.splitext(self._src_path)[0] if self._src_path else ""
        default_path = (base + "_alpha_painter.png") if base else ""
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Save Result",
            default_path,
            "PNG (*.png);;WebP (*.webp);;TIFF (*.tiff *.tif);;TGA (*.tga);;All Files (*)",
        )
        if not path:
            return
        chosen_path = path
        if not os.path.splitext(path)[1]:
            filter_extensions = {
                "PNG": ".png", "WebP": ".webp", "TIFF": ".tiff", "TGA": ".tga",
            }
            path += next(
                (ext for name, ext in filter_extensions.items() if selected_filter.startswith(name)),
                ".png",
            )
        # Ensure the chosen path ends in a supported alpha-capable extension;
        # if the user typed a non-alpha extension warn and append .png.
        _, save_ext = os.path.splitext(path)
        if save_ext.lower() in _NO_ALPHA_EXTS:
            QMessageBox.warning(
                self,
                "Format Cannot Store Alpha",
                f"The chosen format ({save_ext.upper()}) cannot store alpha channel data.\n"
                f"The file will be saved as PNG instead.",
            )
            path = os.path.splitext(path)[0] + ".png"
        from ._ui_utils import confirm_normalized_save_path
        if not confirm_normalized_save_path(self, chosen_path, path):
            return
        try:
            from ._ui_utils import staged_output_path
            with staged_output_path(path) as staged_path:
                self._result_img.save(staged_path)
            self._saved_workspace_signature = self._workspace_signature()
            # Record in history
            if self._settings is not None:
                from datetime import datetime as _dt
                import os as _os
                n_zones = sum(
                    1 for a in self._canvas._zone_alphas if a != 255
                )
                entry = {
                    "timestamp": _dt.now().isoformat(timespec="seconds"),
                    "mode": f"{n_zones} zone{'s' if n_zones != 1 else ''} painted",
                    "file_count": 1,
                    "success": 1,
                    "errors": 0,
                    "files": [_os.path.basename(path)],
                    # Store source path for thumbnail display (item 9)
                    "first_file": str(self._src_path) if self._src_path else str(path),
                    "source": self._src_path,
                    "output": path,
                    "zone_alphas": list(self._canvas._zone_alphas),
                }
                if self._settings.get("history_track_selective_alpha", True):
                    self._settings.add_selective_alpha_history(entry)
            # Offer to delete the original source file (item 33)
            if self._src_path and os.path.normcase(os.path.abspath(self._src_path)) \
                    != os.path.normcase(os.path.abspath(path)):
                self._offer_delete_original(self._src_path)
        except MemoryError:
            QMessageBox.critical(
                self, "Save Error",
                "Not enough memory to save the image.\n"
                "Try closing other applications and try again."
            )
        except Exception as exc:
            QMessageBox.critical(self, "Save Error", str(exc))

    def _on_apply(self) -> bool:
        """Apply alpha zones and cache the result for saving/undo."""
        if not self._canvas.has_image():
            return False
        try:
            coverage_masks = self._canvas.get_masks_for_output()
            zone_alphas = list(self._canvas._zone_alphas)
        except Exception as exc:
            QMessageBox.critical(self, "Apply Error",
                                 f"Could not read zone data:\n{exc}")
            return False

        has_reference_brush = (
            self._reference_brush_check.isChecked()
            and self._canvas._reference_restore_mask is not None
            and bool(np.any(self._canvas._reference_restore_mask))
        )
        if all(m is None or not m.any() for m in coverage_masks) and not has_reference_brush:
            QMessageBox.information(
                self, "No zones painted",
                "Paint a zone or use the reference Restore brush before saving."
            )
            return False

        try:
            from main import log_action
            zones_used = sum(1 for m in coverage_masks if m is not None and m.any())
            log_action(f"Selective alpha: applied {zones_used} zone(s) to '{self._src_path}'")
        except Exception:
            pass

        result = None
        try:
            src_img = self._canvas.get_source_image()
            result = apply_selective_alpha(
                src_img,
                coverage_masks,
                zone_alphas,
                self._canvas._zone_output_enabled,
                self._canvas._zone_priorities,
                **self._reference_output_args(coverage_masks),
            )
            if self._result_img is not None:
                self._result_history.append(self._result_img)
                if len(self._result_history) > _MAX_HISTORY:
                    self._result_history.pop(0).close()
            self._result_img = result
            result = None
            self._refresh_session_status()
            return True
        except MemoryError:
            if result is not None:
                result.close()
            QMessageBox.critical(
                self, "Apply Error",
                "Not enough memory to apply alpha zones to this image.\n"
                "Try reducing the image size or closing other applications."
            )
            return False
        except Exception as exc:
            if result is not None:
                result.close()
            QMessageBox.critical(self, "Apply Error", str(exc))
            return False

    def _offer_delete_original(self, src_path: str) -> None:
        """Ask the user whether to delete the original source file (item 33)."""
        import pathlib
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Original File?")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(
            "Result saved successfully.\n\n"
            "Would you like to delete the original source file?\n\n"
            "⚠  This cannot be undone."
        )
        msg.setDetailedText(f"File that will be deleted:\n{src_path}")
        btn_delete = msg.addButton("🗑  Delete Original", QMessageBox.ButtonRole.DestructiveRole)
        btn_keep = msg.addButton("Keep Original", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(btn_keep)
        msg.setEscapeButton(btn_keep)
        msg.exec()
        if msg.clickedButton() is btn_delete:
            try:
                os.remove(src_path)
            except OSError as exc:
                QMessageBox.warning(
                    self, "Delete Failed",
                    f"Could not delete '{pathlib.Path(src_path).name}':\n{exc}"
                )

    def _on_mask_changed(self, zone_idx: int) -> None:
        # Invalidate apply state when masks change
        if 0 <= zone_idx < NUM_ZONES:
            self._zone_coverage_counts[zone_idx] = None
            if zone_idx == self._canvas.get_active_zone():
                self._schedule_zone_coverage()
        self._invalidate_result()
        if self._sound is not None:
            now = time.monotonic()
            if now - self._last_zone_paint_sound_t >= 0.2:
                self._last_zone_paint_sound_t = now
                self._sound.play_zone_paint()

    def _schedule_zone_coverage(self, *_args) -> None:
        if not self._zone_coverage_timer.isActive():
            self._zone_coverage_timer.start()

    def _on_mask_edit_finished(self, zone_idx: int) -> None:
        if zone_idx == self._canvas.get_active_zone():
            self._zone_coverage_timer.stop()
            self._update_zone_coverage()

    def _on_coverage_image_changed(self) -> None:
        self._zone_coverage_counts = [None] * NUM_ZONES
        self._zone_coverage_timer.stop()
        self._update_zone_coverage()
        self._update_reference_restore_coverage()
        self._btn_preview_alpha_difference.setEnabled(
            self._canvas.has_image() and self._shared_alpha_channel is not None
        )

    def _update_reference_restore_coverage(self) -> None:
        canvas = self._canvas
        mask = canvas._reference_restore_mask
        if not canvas.has_image() or mask is None:
            self._reference_restore_status.setText(
                "Reference restore coverage: 0 px (0.0%)"
            )
            return
        covered = int(np.count_nonzero(mask))
        total = max(1, canvas._img_w * canvas._img_h)
        percentage = covered * 100.0 / total
        self._reference_restore_status.setText(
            f"Reference restore coverage: {covered:,} px ({percentage:.1f}%)"
        )

    def _update_zone_coverage(self) -> None:
        canvas = self._canvas
        if not canvas.has_image():
            self._zone_coverage_lbl.setText("No image loaded.")
            return
        idx = canvas.get_active_zone()
        count = self._zone_coverage_counts[idx]
        if count is None:
            count = int(np.count_nonzero(canvas._masks[idx]))
            self._zone_coverage_counts[idx] = count
        total = canvas._img_w * canvas._img_h
        r, g, b, _ = canvas.get_zone_color(idx)
        name = self._zone_custom_names[idx] or f"Zone {idx + 1} – {self._color_name_for(r, g, b)}"
        self._zone_coverage_lbl.setText(
            f"Active zone {idx + 1}: {name}\n"
            f"Alpha: {canvas._zone_alphas[idx]} / 255\n"
            f"Geometric mask coverage: {count:,} / {total:,} pixels ({count / total * 100:.2f}%).\n"
            "Not opacity or overlap output; hidden and zero-alpha paint still counts."
        )

    def _invalidate_result(self, *_args) -> None:
        if self._result_img is not None:
            self._result_img.close()
            self._result_img = None
            self._refresh_session_status()

    def _on_history_alphas_restored(self) -> None:
        self._refresh_zone_editor(self._ze_cur_idx)
        self._save_settings()

    def _on_undo_mask(self) -> None:
        """Undo the last drawing / erase action on the canvas.

        Does nothing (lets Qt handle the event natively) if the current focus
        widget is a text-editing control such as QLineEdit or QSpinBox, so that
        Ctrl+Z undoes typed text rather than canvas strokes (item 29).
        """
        from PyQt6.QtWidgets import QLineEdit as _LE, QSpinBox as _SB, QAbstractSpinBox as _ASB
        fw = self.focusWidget()
        if isinstance(fw, (_LE, _SB, _ASB)):
            # Native undo (text widget) — do nothing here; Qt handles it.
            return
        self._canvas.undo_mask()

    def _on_redo_mask(self) -> None:
        """Redo the last undone drawing / erase action.

        Same focus-aware guard as _on_undo_mask (item 29).
        """
        from PyQt6.QtWidgets import QLineEdit as _LE, QSpinBox as _SB, QAbstractSpinBox as _ASB
        fw = self.focusWidget()
        if isinstance(fw, (_LE, _SB, _ASB)):
            return
        self._canvas.redo_mask()

    def _on_undo_process(self) -> None:
        """Undo the last Apply operation (kept for backward compatibility)."""
        if not self._result_history:
            return
        # Close the current result without pushing it forward (discard).
        if self._result_img is not None:
            self._result_img.close()
        self._result_img = self._result_history.pop()
        self._refresh_session_status()

    @staticmethod
    def _make_zone_color_icon(r: int, g: int, b: int) -> QIcon:
        """Return a 14×14 solid-color QIcon for use in zone combo items."""
        pm = QPixmap(14, 14)
        pm.fill(QColor(r, g, b))
        return QIcon(pm)

    # Palette used by _color_name_for to map arbitrary RGB to a human-readable
    # colour label (nearest Euclidean distance in RGB space).
    _COLOR_PALETTE: list[tuple[str, tuple[int, int, int]]] = [
        ("Red",        (220,  20,  20)),
        ("Green",      ( 30, 180,  30)),
        ("Blue",       ( 30,  30, 210)),
        ("Yellow",     (230, 220,   0)),
        ("Orange",     (230, 115,   0)),
        ("Purple",     (130,   0, 200)),
        ("Pink",       (255, 100, 160)),
        ("Cyan",       (  0, 210, 210)),
        ("Magenta",    (200,   0, 200)),
        ("Lime",       ( 50, 230,  50)),
        ("Teal",       (  0, 180, 150)),
        ("Indigo",     ( 60,   0, 160)),
        ("Violet",     (150,   0, 210)),
        ("Gold",       (210, 170,   0)),
        ("Brown",      (130,  70,  30)),
        ("Navy",       (  0,   0, 130)),
        ("Coral",      (255,  80,  70)),
        ("Salmon",     (255, 140, 110)),
        ("Olive",      (100, 100,   0)),
        ("Maroon",     (130,   0,   0)),
        ("Sky Blue",   ( 80, 160, 220)),
        ("Forest",     (  0, 100,  50)),
        ("Rose",       (230,  50, 100)),
        ("Lavender",   (170, 130, 220)),
        ("Peach",      (255, 190, 140)),
        ("Mint",       (150, 230, 180)),
        ("Crimson",    (180,   0,  40)),
        ("Amber",      (255, 180,   0)),
        ("Slate",      ( 80, 100, 120)),
        ("Silver",     (190, 190, 190)),
        ("Steel Blue", ( 70, 130, 180)),
        ("Dark Red",   (150,   0,   0)),
        ("Dark Green", (  0, 110,   0)),
        ("Dark Blue",  (  0,   0, 139)),
        ("Dark Gray",  ( 80,  80,  80)),
        ("Light Gray", (200, 200, 200)),
        ("Tan",        (210, 180, 140)),
        ("Turquoise",  ( 64, 224, 208)),
        ("White",      (255, 255, 255)),
        ("Black",      (  0,   0,   0)),
    ]

    @classmethod
    def _color_name_for(cls, r: int, g: int, b: int) -> str:
        """Return the nearest named colour for the given (r, g, b) value."""
        best, best_d = "Color", float("inf")
        for name, (cr, cg, cb) in cls._COLOR_PALETTE:
            d = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
            if d < best_d:
                best_d, best = d, name
        return best

    def _add_dynamic_zone(self, *, restoring: bool = False) -> None:
        """Append one stable-identity zone while leaving the original seven intact."""
        if self._zone_count >= NUM_ZONES:
            return
        index = self._zone_count
        self._zone_count += 1
        self._zone_groups.append("Ungrouped")
        if not restoring:
            self._zone_ids[index] = str(uuid.uuid4())
            self._canvas.set_zone_locked(index, False)
            self._canvas.set_zone_visible(index, True)
            self._canvas.set_zone_output_enabled(index, True)
        self._canvas.set_zone_priority(index, self._zone_count)
        for spin in self._zone_priority_spins:
            spin.setMaximum(self._zone_count)
        color = self._canvas.get_zone_color(index)
        label = ZONE_NAMES[index]
        self._active_zone_combo.addItem(
            self._make_zone_color_icon(*color[:3]), label, self._zone_ids[index]
        )
        self._zone_layers.insertRow(index)
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        item.setData(Qt.ItemDataRole.UserRole, self._zone_ids[index])
        self._zone_layers.setItem(index, 0, item)
        for column, label_text in (
            (1, "Show mask preview"),
            (2, "Protect mask from edits"),
            (4, "Include this zone when applying output"),
        ):
            state = QTableWidgetItem()
            state.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            state.setCheckState(
                Qt.CheckState.Unchecked if column == 2 else Qt.CheckState.Checked
            )
            state.setText("")
            state.setToolTip(label_text)
            self._zone_layers.setItem(index, column, state)
        priority = QSpinBox()
        priority.setRange(1, self._zone_count)
        priority.setValue(self._zone_count)
        priority.setAlignment(Qt.AlignmentFlag.AlignCenter)
        priority.setAccessibleName(f"Overlap priority for {label} (higher wins)")
        priority.setToolTip(
            "Higher values win when enabled zone masks overlap; equal values favor the lower zone number."
        )
        priority.valueChanged.connect(
            lambda value, idx=index: self._on_zone_priority_changed(idx, value)
        )
        self._zone_layers.setCellWidget(index, 5, priority)
        group = QComboBox()
        for text, value in (("—", "Ungrouped"), ("1", "Group 1"),
                            ("2", "Group 2"), ("3", "Group 3")):
            group.addItem(text, value)
        group.setMinimumWidth(0)
        group.setMaximumWidth(48)
        group.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        group.setMinimumContentsLength(1)
        group.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        group.setAccessibleName(f"Group for {label} layer")
        group.setAccessibleDescription(
            "Assigns this layer to an organizational group without changing mask order."
        )
        group.setToolTip("Organize related masks together. Grouping does not change draw order.")
        group.currentTextChanged.connect(
            lambda _text, idx=index, combo=group:
            self._on_zone_group_changed(idx, combo.currentData())
        )
        self._zone_layers.setCellWidget(index, 3, group)
        self._zone_layer_items.append(item)
        self._zone_group_combos.append(group)
        if self._tooltip_mgr is not None:
            self._tooltip_mgr.register(group, "sa_zone_group")
        self._zone_priority_spins.append(priority)
        self._zone_display_names[index] = label
        self._btn_zone_add.setEnabled(self._zone_count < NUM_ZONES)
        self._refresh_zone_layers()
        self._active_zone_combo.setCurrentIndex(index)
        self._save_settings()

    def _refresh_zone_display_names(self) -> None:
        """Derive zone display names from current canvas colours and update the
        active-zone combo so names always reflect the real colour of each zone.
        Custom names (set via the Zone Editor name field) take precedence (item 33)."""
        for i in range(NUM_ZONES):
            r, g, b, _ = self._canvas.get_zone_color(i)
            color_name = self._color_name_for(r, g, b)
            auto_label = f"Zone {i + 1} – {color_name}"
            custom = self._zone_custom_names[i] if i < len(self._zone_custom_names) else None
            label = custom if custom else auto_label
            self._zone_display_names[i] = label
            if i < self._active_zone_combo.count():
                self._active_zone_combo.setItemText(i, label)
        self._refresh_zone_layers()

    def _refresh_zone_layers(self) -> None:
        """Refresh names, mask thumbnails, visibility, locks, and group labels."""
        if not hasattr(self, "_zone_layers"):
            return
        self._zone_layers.blockSignals(True)
        for index, item in enumerate(self._zone_layer_items):
            if index >= self._zone_count:
                break
            item.setData(Qt.ItemDataRole.UserRole, self._zone_ids[index])
            mask = self._canvas._masks[index]
            if mask is None:
                mask = np.zeros((1, 1), dtype=np.uint8)
            item.setText(
                f"{self._zone_display_names[index]} · α {self._canvas._zone_alphas[index]}"
            )
            item.setIcon(QIcon(_mask_preview_pixmap(
                mask, max_size=self._zone_layers.iconSize().width()
            )))
            visible_item = self._zone_layers.item(index, 1)
            visible_item.setCheckState(
                Qt.CheckState.Checked if self._canvas._zone_visible[index]
                else Qt.CheckState.Unchecked
            )
            locked_item = self._zone_layers.item(index, 2)
            locked_item.setCheckState(
                Qt.CheckState.Checked if self._canvas.is_zone_locked(index)
                else Qt.CheckState.Unchecked
            )
            output_item = self._zone_layers.item(index, 4)
            output_item.setCheckState(
                Qt.CheckState.Checked
                if self._canvas._zone_output_enabled[index]
                else Qt.CheckState.Unchecked
            )
            priority_spin = self._zone_priority_spins[index]
            priority_spin.blockSignals(True)
            priority_spin.setValue(self._canvas._zone_priorities[index])
            priority_spin.blockSignals(False)
            combo = self._zone_group_combos[index]
            combo.blockSignals(True)
            combo.setCurrentIndex(combo.findData(self._zone_groups[index]))
            combo.blockSignals(False)
        active = self._canvas.get_active_zone()
        self._zone_layers.setCurrentCell(active, 0)
        self._zone_layers.blockSignals(False)
        self._zone_layers.setEnabled(self._canvas.has_image())
        self._update_zone_duplicate_enabled(active)

    def _update_zone_duplicate_enabled(self, active: int) -> None:
        self._btn_zone_duplicate.setEnabled(
            self._canvas.has_image()
            and bool(self._canvas._masks[active].any())
            and not self._canvas.is_zone_locked(active)
            and any(
                not self._canvas._masks[index].any()
                and not self._canvas.is_zone_locked(index)
                for index in range(self._zone_count)
                if index != active
            )
        )

    def _refresh_zone_layer_thumbnail(self, zone_idx: int) -> None:
        if 0 <= zone_idx < self._zone_count:
            mask = self._canvas._masks[zone_idx]
            if mask is None:
                mask = np.zeros((1, 1), dtype=np.uint8)
            item = self._zone_layer_items[zone_idx]
            item.setIcon(QIcon(_mask_preview_pixmap(
                mask, max_size=self._zone_layers.iconSize().width()
            )))
            self._update_zone_duplicate_enabled(self._canvas.get_active_zone())

    def _select_zone_from_layer_row(self, row: int) -> None:
        if 0 <= row < self._zone_count:
            if self._active_zone_combo.currentIndex() != row:
                self._active_zone_combo.setCurrentIndex(row)
            else:
                self._refresh_zone_editor(row)

    def _on_zone_layer_item_changed(self, item: QTableWidgetItem) -> None:
        row, column = item.row(), item.column()
        if not 0 <= row < self._zone_count:
            return
        if column == 1:
            visible = item.checkState() == Qt.CheckState.Checked
            self._canvas.set_zone_visible(row, visible)
            all_visible = all(
                self._canvas._zone_visible[index]
                for index in range(self._zone_count)
            )
            self._history_overlay.set_all_zones_visible(all_visible)
            self._update_status()
        elif column == 2:
            self._canvas.set_zone_locked(
                row, item.checkState() == Qt.CheckState.Checked
            )
            if row == self._ze_cur_idx:
                self._refresh_zone_editor(row)
            self._update_status()
            self._save_settings()
        elif column == 4:
            self._canvas.set_zone_output_enabled(
                row, item.checkState() == Qt.CheckState.Checked
            )
            self._invalidate_result()
            self._update_status()
            self._save_settings()

    def _on_zone_priority_changed(self, zone_idx: int, priority: int) -> None:
        if not 0 <= zone_idx < self._zone_count:
            return
        previous = self._canvas._zone_priorities[zone_idx]
        other = next(
            (idx for idx, value in enumerate(
                self._canvas._zone_priorities[:self._zone_count])
             if idx != zone_idx and value == priority),
            None,
        )
        if other is not None:
            self._canvas.set_zone_priority(other, previous)
            self._zone_priority_spins[other].blockSignals(True)
            self._zone_priority_spins[other].setValue(previous)
            self._zone_priority_spins[other].blockSignals(False)
        self._canvas.set_zone_priority(zone_idx, priority)
        self._invalidate_result()
        self._save_settings()

    def _on_zone_group_changed(self, zone_idx: int, group: str) -> None:
        if not 0 <= zone_idx < self._zone_count:
            return
        if group not in {"Ungrouped", "Group 1", "Group 2", "Group 3"}:
            return
        self._zone_groups[zone_idx] = group
        self._save_settings()

    def _duplicate_active_zone(self) -> None:
        source = self._canvas.get_active_zone()
        if not self._canvas.has_image() or self._canvas.is_zone_locked(source):
            return
        destination = next((
            index for index in range(self._zone_count)
            if index != source and not self._canvas._masks[index].any()
            and not self._canvas.is_zone_locked(index)
        ), None)
        if destination is None:
            self._zone_layer_status_lbl.setText(
                "No empty unlocked layer is available; existing masks were left unchanged."
            )
            return
        if not self._canvas.duplicate_zone(source, destination):
            self._zone_layer_status_lbl.setText(
                "The active zone could not be duplicated."
            )
            return
        self._zone_groups[destination] = self._zone_groups[source]
        self._refresh_zone_display_names()
        self._active_zone_combo.setCurrentIndex(destination)
        self._zone_layer_status_lbl.setText(
            f"Copied Zone {source + 1} into empty Zone {destination + 1}; overlap order is unchanged."
        )
        self._save_settings()

    def _refresh_zone_combo_icons(self) -> None:
        """Sync all active-zone combo item icons to current canvas zone colors."""
        for i in range(NUM_ZONES):
            r, g, b, _ = self._canvas.get_zone_color(i)
            self._active_zone_combo.setItemIcon(i, self._make_zone_color_icon(r, g, b))

    def _on_zone_action(self, val: int) -> None:
        if val >= 0:
            self._canvas.set_active_zone(val)
            # Keep the dropdown in sync when activated by other means
            if self._active_zone_combo.currentIndex() != val:
                self._active_zone_combo.blockSignals(True)
                self._active_zone_combo.setCurrentIndex(val)
                self._active_zone_combo.blockSignals(False)
            self._refresh_zone_editor(val)
            self._update_status()
        else:
            zone_idx = -(val + 1)
            if 0 <= zone_idx < NUM_ZONES:
                self._canvas.clear_mask(zone_idx)

    def _refresh_zone_editor(self, idx: int) -> None:
        """Update the single zone editor panel to reflect zone *idx*."""
        self._ze_cur_idx = idx
        # Populate the editable name field with the custom name (if set)
        # and the placeholder with the auto-derived colour name (item 33).
        r_c, g_c, b_c, _ = self._canvas.get_zone_color(idx)
        color_name = self._color_name_for(r_c, g_c, b_c)
        auto_label = f"Zone {idx + 1} – {color_name}"
        custom = self._zone_custom_names[idx] if 0 <= idx < len(self._zone_custom_names) else None
        self._ze_name_edit.blockSignals(True)
        self._ze_name_edit.setText(custom or "")
        self._ze_name_edit.setPlaceholderText(auto_label)
        self._ze_name_edit.blockSignals(False)
        self._ze_swatch_btn.setStyleSheet(
            f"background:{QColor(r_c, g_c, b_c).name()};"
            "border:1px solid #666;border-radius:3px;padding:0;"
        )
        self._ze_alpha_spin.blockSignals(True)
        self._ze_alpha_spin.setValue(self._canvas._zone_alphas[idx])
        self._ze_alpha_spin.blockSignals(False)
        locked = self._canvas.is_zone_locked(idx)
        self._ze_name_edit.setEnabled(not locked)
        self._ze_alpha_spin.setEnabled(not locked)
        self._ze_clear_btn.setEnabled(not locked)
        self._ze_paste_btn.setEnabled(
            not locked and self._mask_clipboard is not None
        )
        self._refresh_zone_layers()

    def _on_canvas_zone_alpha_changed(self, idx: int) -> None:
        self._refresh_zone_layers()
        if idx == self._ze_cur_idx:
            self._ze_alpha_spin.blockSignals(True)
            self._ze_alpha_spin.setValue(self._canvas._zone_alphas[idx])
            self._ze_alpha_spin.blockSignals(False)
            if hasattr(self, "_status_lbl"):
                self._update_status()

    def _on_ze_pick_color(self) -> None:
        r, g, b, _ = self._canvas.get_zone_color(self._ze_cur_idx)
        chosen = QColorDialog.getColor(
            QColor(r, g, b), self,
            f"Choose colour for {self._zone_display_names[self._ze_cur_idx]}"
        )
        if chosen.isValid():
            self._canvas.set_zone_color(
                self._ze_cur_idx, chosen.red(), chosen.green(), chosen.blue()
            )
            self._ze_swatch_btn.setStyleSheet(
                f"background:{chosen.name()};"
                "border:1px solid #666;border-radius:3px;padding:0;"
            )
            self._active_zone_combo.setItemIcon(
                self._ze_cur_idx,
                self._make_zone_color_icon(chosen.red(), chosen.green(), chosen.blue())
            )
            # Update the display name to reflect the new colour (if no custom name)
            color_name = self._color_name_for(chosen.red(), chosen.green(), chosen.blue())
            auto_label = f"Zone {self._ze_cur_idx + 1} – {color_name}"
            custom = self._zone_custom_names[self._ze_cur_idx]
            display = custom if custom else auto_label
            self._zone_display_names[self._ze_cur_idx] = display
            self._active_zone_combo.setItemText(self._ze_cur_idx, display)
            self._ze_name_edit.setPlaceholderText(auto_label)
            self._save_settings()

    def _on_ze_clear(self) -> None:
        self._canvas.clear_mask(self._ze_cur_idx)

    def _on_ze_copy_mask(self) -> None:
        self._on_copy_mask(self._ze_cur_idx)

    def _on_ze_paste_mask(self) -> None:
        self._on_paste_mask(self._ze_cur_idx)

    def _on_ze_alpha_changed(self, value: int) -> None:
        self._canvas.set_zone_alpha_label(self._ze_cur_idx, value)
        self._save_settings()

    def _on_brush_stabilization_changed(self, value: int) -> None:
        self._canvas.set_brush_stabilization(value)
        self._save_settings()

    def _on_brush_dynamics_changed(self, _key: str) -> None:
        values = {
            key: spin.value() for key, spin in self._brush_dynamics_spins.items()
        }
        self._canvas.set_brush_dynamics(**values)
        self._save_settings()

    def _brush_profile(self) -> dict[str, int]:
        return {
            "size": self._brush_spin.value(),
            "eraser_size": self._eraser_spin.value(),
            "stabilization": self._stabilization_spin.value(),
            **{key: spin.value() for key, spin in self._brush_dynamics_spins.items()},
        }

    def _refresh_brush_presets(self, selected: str = "Default") -> None:
        builtins = (
            ("Default", {"hardness": 100, "opacity": 100, "flow": 100,
                         "spacing": 25, "feather": 0}),
            ("Soft airbrush", {"hardness": 15, "opacity": 55, "flow": 18,
                               "spacing": 12, "feather": 12}),
            ("Feathered edge", {"hardness": 70, "opacity": 100, "flow": 100,
                                "spacing": 18, "feather": 8}),
            ("Fine detail", {"size": 2, "hardness": 100, "opacity": 100,
                             "flow": 100, "spacing": 20, "feather": 0,
                             "stabilization": 2}),
        )
        self._brush_preset_combo.blockSignals(True)
        self._brush_preset_combo.clear()
        for name, values in builtins:
            self._brush_preset_combo.addItem(name, values)
        presets = self._settings.get("sa_brush_presets", []) if self._settings else []
        if isinstance(presets, str):
            try:
                presets = json.loads(presets)
            except (TypeError, ValueError):
                presets = []
        if isinstance(presets, list):
            for record in presets[:24]:
                if (isinstance(record, dict) and isinstance(record.get("name"), str)
                        and isinstance(record.get("values"), dict)):
                    self._brush_preset_combo.addItem(
                        record["name"], record["values"]
                    )
        index = self._brush_preset_combo.findText(selected)
        self._brush_preset_combo.setCurrentIndex(max(0, index))
        self._brush_preset_combo.blockSignals(False)

    def _apply_selected_brush_preset(self, index: int) -> None:
        values = self._brush_preset_combo.itemData(index)
        if not isinstance(values, dict):
            return
        for key, spin in self._brush_dynamics_spins.items():
            if key in values:
                spin.setValue(int(values[key]))
        if "size" in values:
            self._brush_spin.setValue(int(values["size"]))
        if "eraser_size" in values:
            self._eraser_spin.setValue(int(values["eraser_size"]))
        if "stabilization" in values:
            self._stabilization_spin.setValue(int(values["stabilization"]))
        self._on_brush_dynamics_changed("")

    def _save_brush_preset(self) -> None:
        if self._settings is None:
            return
        name, accepted = QInputDialog.getText(
            self, "Save Brush Preset", "Preset name:"
        )
        name = name.strip()
        if not accepted or not name or len(name) > 40:
            return
        presets = self._settings.get("sa_brush_presets", []) if self._settings else []
        if isinstance(presets, str):
            try:
                presets = json.loads(presets)
            except (TypeError, ValueError):
                presets = []
        if not isinstance(presets, list):
            presets = []
        presets = [
            record for record in presets
            if isinstance(record, dict)
            and str(record.get("name", "")).casefold() != name.casefold()
        ]
        if len(presets) >= 24:
            QMessageBox.information(
                self, "Brush Presets Full",
                "Remove a saved brush preset before adding another."
            )
            return
        presets.append({"name": name, "values": self._brush_profile()})
        self._settings.set("sa_brush_presets", json.dumps(presets))
        self._refresh_brush_presets(name)
        self._save_settings()

    def _on_ze_name_edited(self, text: str) -> None:
        """Store the custom zone name and refresh the combo/display (item 33)."""
        idx = self._ze_cur_idx
        if 0 <= idx < NUM_ZONES:
            custom = text.strip() or None
            self._zone_custom_names[idx] = custom
            # Recompute the display label for this zone
            r, g, b, _ = self._canvas.get_zone_color(idx)
            color_name = self._color_name_for(r, g, b)
            auto_label = f"Zone {idx + 1} – {color_name}"
            display = custom if custom else auto_label
            self._zone_display_names[idx] = display
            self._active_zone_combo.setItemText(idx, display)
            self._schedule_zone_coverage()

    def _on_tool_selected(self, key: str) -> None:
        # Track the previous tool so E can toggle back to it
        current = getattr(self._canvas, "_tool", "freehand")
        if key != current and current != "eraser":
            self._prev_non_eraser_tool = current
        self._canvas.set_tool(key)
        self._btn_close_poly.setVisible(key == "polygon")
        self._update_status()
        self._save_settings()

    def _select_tool_by_key(self, tool: str) -> None:
        """Select a drawing tool by key name and update the UI button state.

        Special case: pressing E while the eraser is already active toggles
        back to the previously used non-eraser tool (usually freehand/brush).
        """
        if tool not in self._tool_btns:
            return
        current_tool = getattr(self._canvas, "_tool", "freehand")
        if tool == "eraser" and current_tool == "eraser":
            # Toggle back to the previous non-eraser tool
            tool = getattr(self, "_prev_non_eraser_tool", "freehand")
        self._tool_btns[tool].setChecked(True)
        self._on_tool_selected(tool)

    def _adjust_brush_size(self, delta: int) -> None:
        """Adjust the active brush size spinbox by *delta* pixels (clamped)."""
        current_tool = getattr(self._canvas, "_tool", "freehand")
        if current_tool == "eraser":
            new_val = max(1, min(200, self._eraser_spin.value() + delta))
            self._eraser_spin.setValue(new_val)
        else:
            new_val = max(1, min(200, self._brush_spin.value() + delta))
            self._brush_spin.setValue(new_val)

    def _on_close_polygon(self) -> None:
        """Programmatically close the in-progress polygon."""
        self._canvas.close_polygon()

    def _on_clear_all(self) -> None:
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self,
            "Clear All Zones?",
            "This will erase all painted zones.\n\n"
            "Are you sure you want to start over?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._canvas.clear_all_masks()

    def _zoom_in(self) -> None:
        self._canvas.zoom_by(1.25)

    def _zoom_out(self) -> None:
        self._canvas.zoom_by(1.0 / 1.25)

    def _zoom_reset(self) -> None:
        self._canvas.zoom_reset()

    def eventFilter(self, obj, event) -> bool:
        """Keep canvas overlays pinned and focused sidebar controls reachable."""
        if (obj is self._zone_layers
                and event.type() in (
                    QEvent.Type.StyleChange, QEvent.Type.PaletteChange,
                    QEvent.Type.ApplicationPaletteChange,
                )):
            QTimer.singleShot(0, self._sync_zone_layer_alternate_color)
        if obj is self._controls_scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._adapt_timer.start(0)
        if obj is self._palette_scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._adapt_timer.start(0)
        if (obj in (self._tools_box, self._size_box)
                and event.type() in (
                    QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
                    QEvent.Type.StyleChange,
                )):
            self._adapt_timer.start(0)
        if (obj is self._tools_box or obj in self._tool_btns.values()
                or obj is self._canvas_only_btn
                or obj is getattr(self, "_btn_close_poly", None)):
            if event.type() in (
                    QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange,
                    QEvent.Type.StyleChange):
                self._refresh_tool_icons()
        if (obj is self._controls_scroll.widget()
                and event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange)):
            self._adapt_timer.start(0)
        if event.type() == QEvent.Type.FocusIn and isinstance(obj, QWidget):
            if (obj is self._canvas
                    or obj is self._tool_settings_btn
                    or self._controls_scroll.widget().isAncestorOf(obj)
                    or self._palette_scroll.widget().isAncestorOf(obj)
                    or self._size_box.isAncestorOf(obj)):
                self._last_workspace_focus_ref = weakref.ref(obj)
            if self._controls_scroll.widget().isAncestorOf(obj):
                QTimer.singleShot(0, self._reveal_focused_control)
        return False

    def _reveal_focused_control(self) -> None:
        control = QApplication.focusWidget()
        if control is None or not self._controls_scroll.widget().isAncestorOf(control):
            return
        # Run after Qt's focus scrolling, which reveals only a spin box's
        # internal editor and can leave the increment/decrement arrows clipped.
        if isinstance(control.parentWidget(), QAbstractSpinBox):
            control = control.parentWidget()
        self._controls_scroll.ensureWidgetVisible(control, 0, 0)
        viewport = self._controls_scroll.viewport()
        pos = control.mapTo(viewport, QPoint())
        for bar, start, length, extent in (
            (self._controls_scroll.horizontalScrollBar(), pos.x(), control.width(), viewport.width()),
            (self._controls_scroll.verticalScrollBar(), pos.y(), control.height(), viewport.height()),
        ):
            if length <= extent:
                if start < 0:
                    bar.setValue(bar.value() + start)
                elif start + length > extent:
                    bar.setValue(bar.value() + start + length - extent)
