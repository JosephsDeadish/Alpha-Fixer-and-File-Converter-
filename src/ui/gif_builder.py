"""
GIF Builder Dialog.

Lets the user build an animated GIF from scratch by selecting any mix of
image files (PNG, JPEG, WEBP, BMP, TIFF, GIF frame, etc.), ordering them,
setting per-frame or global delay, and previewing the animation live before
exporting.

Opening the dialog:
  • Selecting "GIF" in the Converter output combo and clicking Process
  • Right-clicking anywhere on the main window → "Open GIF Builder"

UX highlights (Round-90):
  • Drag frames inside the grid to reorder them, or use Move Earlier / Move Later
    for precise moves. External file drops are also accepted.
  • Frame order stays in sync via item UserRole data and reorder notifications.
  • Global delay + FPS controlled by a smooth drag-slider; per-frame delay
    also uses a slider (no arrow-button spinboxes).
  • Scrubber slider lets you jump to any frame without playing.
  • Live preview updates immediately when sliders are moved.
"""
from __future__ import annotations

import datetime
import os
import threading
import uuid
import weakref
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from src.core.gif_export import SINGLE_PLAY, GifExportSettings, GifExportWorker
from src.core.editor_projects import MAX_TOTAL_PIXELS
from src.core.sprite_sheets import (
    compose_sprite_sheet, slice_sprite_sheet, validate_sprite_sheet_grid,
)
from ._ui_utils import (
    fit_dialog_to_screen, scrollable_dialog_layout,
    reserve_space_for_focused_control, set_primary_action,
)

from PyQt6.QtCore import (
    Qt, QTimer, QSize, QEvent, QModelIndex, QItemSelectionModel, QThread, QPoint, QRect, pyqtSignal,
)
from PyQt6.QtGui import (
    QImage, QPixmap, QDragEnterEvent, QDropEvent, QDragMoveEvent,
    QIcon, QKeySequence, QShortcut, QContextMenuEvent, QDrag, QPainter, QPen,
)
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QFileDialog, QSlider,
    QCheckBox, QGroupBox, QGridLayout, QMessageBox,
    QProgressDialog, QSplitter, QWidget, QApplication,
    QFrame, QPlainTextEdit, QSpinBox, QAbstractSpinBox, QSizePolicy, QLayout, QBoxLayout,
    QLineEdit, QTextEdit, QComboBox, QDialogButtonBox, QMenu, QInputDialog,
)
from .video_tool import (
    _VideoDecodeCancelled,
    _VideoDecodePixelLimitExceeded,
    _VIDEO_EXTS,
    _classify_video_import_failure,
    _coerce_optional_stream_index,
    _describe_stream_choice,
    _extract_visual_still_frame,
    _get_ffprobe_exe,
    _has_ffmpeg,
    _has_imageio,
    _has_imageio_ffmpeg,
    _is_probably_video_source,
    _load_video_frames,
    _probe_media_details,
    _video_failure_guidance,
    _video_io_diagnostics,
    _video_load_failure_hint,
    _visual_still_fallback_note,
)

# Supported image inputs, including vector files decoded by the shared loader.
_IMAGE_EXTS = {
    ".png", ".apng", ".jpg", ".jpeg", ".jfif", ".jpe", ".webp", ".bmp", ".tiff", ".tif",
    ".gif", ".ico", ".ppm", ".pcx", ".tga", ".avif", ".svgz",
}
_SUPPORTED_EXTS = _IMAGE_EXTS | _VIDEO_EXTS

_THUMB_W = 120
_THUMB_H = 100

# UserRole key for the serializable frame-entry token in QListWidgetItem.
_ENTRY_ROLE = Qt.ItemDataRole.UserRole
_HISTORY_LIMIT = 50
_HISTORY_PIXEL_LIMIT = 32_000_000


class _GifStreamPickerDialog(QDialog):
    """Choose video/audio streams before a multi-stream source is expanded."""

    def __init__(self, path: str, probe: dict[str, object], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Choose Streams — {Path(path).name}")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        summary = QLabel(
            f"Choose which streams to use when importing {Path(path).name}. "
            "Auto keeps ffprobe's preferred stream."
        )
        summary.setWordWrap(True)
        layout.addWidget(summary)

        self._video_combo = QComboBox()
        self._video_combo.setAccessibleName("GIF Builder video stream")
        self._video_combo.setAccessibleDescription(
            "Choose the detected video stream to expand into GIF frames."
        )
        self._video_combo.setToolTip("Choose the visual stream to expand into GIF frames.")
        self._add_choices(
            self._video_combo,
            probe.get("video_stream_choices"),
            probe.get("video_stream_index"),
        )
        video_label = QLabel("Video stream:")
        video_label.setBuddy(self._video_combo)
        layout.addWidget(video_label)
        layout.addWidget(self._video_combo)

        self._audio_combo = QComboBox()
        self._audio_combo.setAccessibleName("GIF Builder audio stream")
        self._audio_combo.setAccessibleDescription(
            "Choose a preferred source audio stream. GIF output is always silent."
        )
        self._audio_combo.setToolTip("Select the preferred source audio stream. GIF output remains silent.")
        self._add_choices(
            self._audio_combo,
            probe.get("audio_stream_choices"),
            probe.get("audio_stream_index"),
        )
        audio_label = QLabel("Audio stream (GIF output is silent):")
        audio_label.setBuddy(self._audio_combo)
        layout.addWidget(audio_label)
        layout.addWidget(self._audio_combo)

        tooltip_mgr = getattr(parent, "_resolve_tooltip_mgr", lambda: None)()
        if tooltip_mgr is not None:
            tooltip_mgr.register(self._video_combo, "gif_stream_selection")
            tooltip_mgr.register(self._audio_combo, "gif_stream_selection")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Use Selected Streams")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _add_choices(combo: QComboBox, raw_choices, preferred_index) -> None:
        choices = raw_choices if isinstance(raw_choices, list) else []
        preferred = _coerce_optional_stream_index(preferred_index)
        preferred_choice = next(
            (
                choice for choice in choices
                if isinstance(choice, dict)
                and _coerce_optional_stream_index(choice.get("index")) == preferred
            ),
            None,
        )
        preferred_label = _describe_stream_choice(preferred_choice)
        auto_label = f"Auto — {preferred_label}" if preferred_label else "Auto (probe preference)"
        combo.addItem(auto_label, userData=None)
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            index = _coerce_optional_stream_index(choice.get("index"))
            if index is None:
                continue
            description = _describe_stream_choice(choice)
            label = f"Stream #{index}"
            if description:
                label += f" — {description}"
            combo.addItem(label, userData=index)

    @property
    def selected_video_stream_index(self) -> Optional[int]:
        return _coerce_optional_stream_index(self._video_combo.currentData())

    @property
    def selected_audio_stream_index(self) -> Optional[int]:
        return _coerce_optional_stream_index(self._audio_combo.currentData())


@dataclass(frozen=True)
class _FrameState:
    frames: tuple
    delays: tuple
    labels: tuple
    selected: tuple
    current: object
    preview: object


@dataclass(frozen=True)
class _FrameEdit:
    label: str
    before: _FrameState
    after: _FrameState


class _PillowDecodeCancelled(Exception):
    """Raised when an in-progress animated/image decode is cancelled."""


class _PillowDecodePixelLimitExceeded(Exception):
    """Raised when a source would exceed the retained-frame pixel budget."""


def _load_pillow_rgba(
    path: str,
    cancel_check: Optional[Callable[[int, int], bool]] = None,
    pixel_limit: Optional[int] = None,
) -> list["PIL.Image.Image"]:
    """Decode independent RGBA pages/frames, publishing only a complete source.

    Pillow handles animated disposal/compositing during seek; TIFF pages must
    retain their own dimensions and alpha rather than sharing an animation canvas.
    """
    from PIL import Image
    frames: list[Image.Image] = []
    page_index = 0
    try:
        if Path(path).suffix.lower() == ".svg":
            raise ValueError("Plain SVG is not supported by GIF Builder.")
        if Path(path).suffix.lower() == ".svgz":
            from ..core.alpha_processor import load_image
            from ..core.file_converter import SVGPixelLimitError
            try:
                img = load_image(path, pixel_limit=pixel_limit)
            except SVGPixelLimitError as exc:
                raise _PillowDecodePixelLimitExceeded from exc
            with img:
                if pixel_limit is not None and img.width * img.height > pixel_limit:
                    raise _PillowDecodePixelLimitExceeded
                frames.append(img.copy())
            if cancel_check is not None and cancel_check(1, 1):
                raise _PillowDecodeCancelled
            return frames
        with closing(Image.open(path)) as img:
            first_page = 1 if img.format == "PNG" and img.info.get("default_image") else 0
            for page_index in range(first_page, getattr(img, "n_frames", 1)):
                if page_index and img.format == "TIFF":
                    # TIFF pages are independent; Pillow can retain the preceding
                    # palette and info keys when the next page does not define them.
                    img.info.clear()
                    img.palette = None
                img.seek(page_index)
                if pixel_limit is not None:
                    pixel_limit -= img.width * img.height
                    if pixel_limit < 0:
                        raise _PillowDecodePixelLimitExceeded
                frames.append(img.convert("RGBA"))
                if cancel_check is not None and cancel_check(
                    page_index + 1, getattr(img, "n_frames", 1)
                ):
                    raise _PillowDecodeCancelled
    except _PillowDecodeCancelled:
        for frame in frames:
            frame.close()
        raise
    except _PillowDecodePixelLimitExceeded:
        for frame in frames:
            frame.close()
        raise
    except Exception as exc:
        for frame in frames:
            frame.close()
        raise ValueError(f"Cannot decode page/frame {page_index + 1}: {exc}") from exc
    return frames


def _pil_to_pixmap(pil_img) -> QPixmap:
    from PIL import Image  # noqa: F401 – needed for convert
    rgba = pil_img.convert("RGBA")
    try:
        data = rgba.tobytes("raw", "RGBA")
        qi = QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888)
        return QPixmap.fromImage(qi)
    finally:
        rgba.close()


def _gif_builder_capability_summary() -> str:
    if _has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg():
        if _get_ffprobe_exe():
            odd_container_text = " Odd-container probing is enabled."
        else:
            odd_container_text = " Odd-container detail stays limited until ffprobe is available."
        return (
            "Ready: image, animated GIF, and video-source imports are available."
            + odd_container_text
            + " Video clips expand into GIF frames automatically; audio is ignored for GIF import/export."
        )
    return (
        "Limited: images and animated GIFs work, but video-source imports need imageio, imageio-ffmpeg, and ffmpeg.\n"
        + _video_io_diagnostics()
    )


def _gif_builder_capability_has_limits() -> bool:
    return not (_has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg() and _get_ffprobe_exe())


def _gif_builder_capability_details() -> str:
    deps_ok = _has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg()
    ffprobe_exe = _get_ffprobe_exe()
    lines = [_gif_builder_capability_summary(), "", _video_io_diagnostics()]
    if deps_ok:
        lines.extend([
            "",
            "Current behavior:",
            "• Images and frames in animated GIF, WebP, and APNG files (.png or .apng) are available.",
            "• Video imports expand decoded visual frames into GIF frames automatically; audio is ignored on import/export.",
            "• Odd-container probing/recovery is best-effort when ffmpeg can expose a playable stream or salvageable still frame.",
        ])
        if ffprobe_exe:
            lines.append(f"• ffprobe detail/probing ready: {ffprobe_exe}")
            lines.append("• Multi-stream video imports offer manual video/audio stream selection or the automatic preference.")
        else:
            lines.append("• Manual stream selection is unavailable while ffprobe is missing; grouped failure diagnostics stay less specific.")
    else:
        lines.extend([
            "",
            "Limited mode details:",
            "• Image, animated-GIF, and animated-WebP workflows remain available.",
            "• Video-source imports and odd-container probing need imageio, imageio-ffmpeg, and ffmpeg.",
            "• When video tools are available, ffmpeg may expose a playable stream or salvageable still frame.",
            "• Manual stream selection is unavailable while ffprobe is missing.",
        ])
    return "\n".join(lines)


class _FrameEntry:
    """A single frame in the GIF builder's frame list."""

    def __init__(self, source_path: str, frame_index: int,
                 pil_image: "PIL.Image.Image", delay_ms: Optional[int] = None,
                 source_delay_ms: Optional[int] = None, source_kind: str = ""):
        self.source_path = source_path
        self.source_kind = source_kind
        self.frame_index = frame_index  # 0-based index within a multi-frame source
        self._pil = pil_image           # RGBA PIL image; ownership transferred here
        self.delay_ms: Optional[int] = delay_ms  # None = use global delay
        self.source_delay_ms: Optional[int] = source_delay_ms if source_delay_ms is not None else delay_ms
        self._thumb_cache: dict[tuple[int, int], QPixmap] = {}

    def thumbnail(self, w: int, h: int) -> QPixmap:
        from PIL import Image
        key = (w, h)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        tmp = self._pil.copy()
        try:
            tmp.thumbnail((w, h), Image.LANCZOS)
            pix = _pil_to_pixmap(tmp)
        finally:
            tmp.close()
        self._thumb_cache = {key: pix}
        return pix

    def close(self) -> None:
        self._thumb_cache.clear()
        try:
            self._pil.close()
        except Exception:
            pass


def _frame_source_path(entry) -> str:
    return str(getattr(entry, "source_path", getattr(entry, "path", "")) or "")


def _png_source_identity(entry) -> str:
    path = _frame_source_path(entry)
    return os.path.normcase(os.path.realpath(path)) if path else ""


@dataclass(frozen=True)
class _PngExportSettings:
    output: str
    sequence: bool = False


class _PngExportWorker(QThread):
    """Export embedded RGBA snapshots, never replacing an existing destination."""

    progress = pyqtSignal(int, str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.frames = ()
        self.outcome = ""
        self.error = ""
        self._cancel = threading.Event()
        self._publish_lock = threading.Lock()
        self._published = False

    def cancel(self):
        if not self._publish_lock.acquire(blocking=False):
            return False
        try:
            if self._published:
                return False
            self._cancel.set()
            return True
        finally:
            self._publish_lock.release()

    def run(self):
        destination = Path(self.settings.output)
        owned = []
        directory_created = False
        published = False
        try:
            if self._cancel.is_set():
                self.outcome = "cancelled"
                return
            if self.settings.sequence:
                destination.mkdir()
                directory_created = True
            for index, (image, _) in enumerate(self.frames):
                if self._cancel.is_set():
                    self.outcome = "cancelled"
                    return
                target = (destination / f"frame-{index + 1:06d}.png"
                          if self.settings.sequence else
                          destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part"))
                with target.open("xb") as handle:
                    owned.append(target)
                    image.save(handle, format="PNG")
                self.progress.emit(index + 1, f"Saving PNG frames… {index + 1} / {len(self.frames)}")
            with self._publish_lock:
                if self._cancel.is_set():
                    self.outcome = "cancelled"
                    return
                if not self.settings.sequence:
                    # A hard link publishes a complete file atomically and refuses
                    # collisions even if one appears after the destination prompt.
                    os.link(owned[0], destination)
                published = self._published = True
            if not self.settings.sequence:
                owned[0].unlink()
                owned.clear()
            self.outcome = "success"
        except Exception as exc:
            self.outcome = "error"
            self.error = str(exc)
        finally:
            if not published:
                try:
                    for path in owned:
                        path.unlink(missing_ok=True)
                    if directory_created:
                        destination.rmdir()
                except OSError as exc:
                    self.error += f"\nCould not remove incomplete output at {destination}: {exc}"
                    self.outcome = "error"
            for image, _ in self.frames:
                image.close()
            self.frames = ()


@dataclass(frozen=True)
class _SpriteExportSettings:
    output: str
    columns: int
    rows: int
    sequence: bool = False


class _SpriteExportWorker(_PngExportWorker):
    def run(self):
        originals = self.frames
        self.frames = ()
        try:
            if self._cancel.is_set():
                self.outcome = "cancelled"
                return
            sheet = compose_sprite_sheet(
                [image for image, _ in originals], self.settings.columns,
                self.settings.rows, max_pixels=MAX_TOTAL_PIXELS,
            )
            self.frames = ((sheet, 0),)
            super().run()
        except Exception as exc:
            self.outcome = "error"
            self.error = str(exc)
        finally:
            for image, _ in originals:
                image.close()


class _SpriteSliceWorker(QThread):
    def __init__(self, source, columns, rows, count, parent=None):
        super().__init__(parent)
        self.source = source
        self.columns, self.rows, self.count = columns, rows, count
        self.frames = ()
        self.error = ""
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            if not self._cancel.is_set():
                self.frames = slice_sprite_sheet(
                    self.source, self.columns, self.rows, self.count,
                    max_pixels=MAX_TOTAL_PIXELS,
                )
            if self._cancel.is_set():
                for image in self.frames:
                    image.close()
                self.frames = ()
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.source.close()


def _frame_source_kind(path: str, source_frames: int = 1) -> str:
    ext = Path(path).suffix.lower()
    if ext in _VIDEO_EXTS:
        return "video"
    if ext == ".gif" and source_frames > 1:
        return "animated gif"
    if ext == ".webp" and source_frames > 1:
        return "animated WebP"
    if ext == ".apng" and source_frames > 1:
        return "animated APNG"
    return "image"


def _classify_import_failure(name: str, detail: str) -> str:
    ext = Path(name).suffix.lower()
    lower = detail.lower()
    if (
        ext in _VIDEO_EXTS
        or "ffprobe" in lower
        or "playable video stream" in lower
        or "cover-art" in lower
        or "non-corrupt video" in lower
    ):
        return _classify_video_import_failure(name, detail)
    if "truncated" in lower or "corrupt" in lower or "cannot identify image file" in lower:
        return "image decode"
    return "image import"


def _import_failure_guidance(category: str) -> str:
    if category == "image decode":
        return "The image or animated GIF could not be decoded cleanly; the source may be corrupt, truncated, or unsupported by the current Pillow build."
    if category == "image import":
        return "The source could not be imported as a supported image, animated GIF, or video-expanded frame set."
    return _video_failure_guidance(category)


def _summarize_count_buckets(counts: dict[str, int], limit: int = 3) -> str:
    if not counts:
        return ""
    parts = [f"{label} ×{count}" for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]
    if len(parts) <= limit:
        return ", ".join(parts)
    remaining = len(parts) - limit
    return ", ".join(parts[:limit]) + f", +{remaining} more"


def _unique_summary_parts(parts: list[str], limit: int = 4) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        text = str(part or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
        if len(ordered) >= limit:
            break
    return ordered


def _gif_import_next_step_text(
    *,
    loaded_sources: int,
    recovered: list[tuple[str, str]],
    failures: list[tuple[str, str]],
    skipped: list[str],
) -> str:
    steps: list[str] = []
    grouped: dict[str, int] = {}
    for name, detail in failures:
        category = _classify_import_failure(name, detail)
        grouped[category] = grouped.get(category, 0) + 1
    video_runtime_ready = _has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg()
    if not video_runtime_ready:
        steps.append("images and animated GIFs still work here; video-source expansion needs ffmpeg/imageio support")
    if "audio-only container" in grouped:
        steps.append("audio-only files cannot be added because GIF Builder needs visual frames")
    if any(
        category in grouped
        for category in (
            "transport stream timing",
            "program stream layout",
            "quicktime metadata",
            "legacy index container",
            "matroska/webm program",
            "multi-stream container",
            "still-image video",
            "video codec",
            "video decode",
            "container codec mismatch",
            "partial / malformed video",
        )
    ):
        steps.append("retry the sample with Show details open so you can keep the grouped guidance with the asset")
    if recovered:
        steps.append("recovered sources already contributed frames, so you can keep arranging/exporting while reviewing failures")
    if skipped:
        steps.append("files were skipped or their stream selection was cancelled; Show details lists which ones")
    if failures:
        steps.append("use Show details or Copy details for grouped import guidance")
    elif loaded_sources > 0:
        steps.append("reorder frames, adjust timing, preview, or export when ready")
    ready_steps = _unique_summary_parts(steps)
    if not ready_steps:
        return "Next step: add media to build a frame timeline, then preview or export."
    return "Next step: " + "  •  ".join(ready_steps)


def _scaled_size_for_export(size: tuple[int, int], max_w: int, max_h: int) -> tuple[int, int]:
    width, height = size
    if width <= 0 or height <= 0:
        return 0, 0
    scale_w = (max_w / width) if max_w > 0 else 1.0
    scale_h = (max_h / height) if max_h > 0 else 1.0
    scale = min(scale_w, scale_h, 1.0)
    if scale >= 1.0:
        return width, height
    return max(1, int(round(width * scale))), max(1, int(round(height * scale)))


class _FrameListWidget(QListWidget):
    """Icon-grid list widget with drag-to-reorder AND external file drop support.

    Each ``QListWidgetItem`` stores an integer token in ``_ENTRY_ROLE`` and
    resolves it through a weak map. Qt serializes item roles into drag MIME
    data, so storing a ``_FrameEntry`` there would try to pickle its cached
    ``QPixmap`` and fail with ``TypeError: cannot pickle 'QPixmap' object``.
    The ``order_changed`` signal fires after every internal reorder.
    """

    files_dropped = pyqtSignal(list)   # list[str]
    order_changed = pyqtSignal()       # emitted after internal drag-reorder
    frame_context_requested = pyqtSignal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entry_tokens: weakref.WeakValueDictionary[int, _FrameEntry] = (
            weakref.WeakValueDictionary()
        )
        self._next_entry_token = 0
        self._drop_position = None
        self._drop_row = None
        self._drop_marker = QRect()
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(40)
        self._scroll_timer.timeout.connect(self._scroll_drag)
        # External file drops are handled by the overridden drag/drop events.
        self.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)
        self.setAcceptDrops(True)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setIconSize(QSize(_THUMB_W, _THUMB_H))
        self.setSpacing(6)
        self.setUniformItemSizes(True)
        self._grid_size_timer = QTimer(self)
        self._grid_size_timer.setSingleShot(True)
        self._grid_size_timer.timeout.connect(self._update_frame_grid_size)
        self._update_frame_grid_size()
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setMovement(QListWidget.Movement.Snap)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setWrapping(True)
        self.setWordWrap(True)
        self.setAutoScroll(False)
        self.verticalScrollBar().valueChanged.connect(
            lambda _: self._update_drop_indicator() if self._drop_position is not None else None
        )
        # Fire order_changed whenever rows move (internal drag-reorder)
        self.model().rowsMoved.connect(lambda *_: self.order_changed.emit())
        self.setAccessibleName("GIF frame grid")
        self.setToolTip(
            "Drag frames to reorder them; the insertion marker shows where they "
            "will land. Use Move Earlier / Move Later for precise moves. "
            "Right-click a frame to export it or its source's retained frames as PNG."
        )

    def _update_frame_grid_size(self) -> None:
        # A fixed cell prevents long labels or changing font metrics from
        # giving neighboring drag targets different geometry.
        self.setGridSize(QSize(
            _THUMB_W + 32,
            _THUMB_H + self.fontMetrics().height() * 2 + 20,
        ))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            # Defer layout mutation until Qt finishes propagating style/font
            # changes through the widget tree.
            self._grid_size_timer.start(0)

    def set_entry(self, item: QListWidgetItem, entry: _FrameEntry) -> None:
        self._next_entry_token += 1
        token = self._next_entry_token
        self._entry_tokens[token] = entry
        item.setData(_ENTRY_ROLE, token)

    def entry_for_item(self, item: Optional[QListWidgetItem]) -> Optional[_FrameEntry]:
        if item is None:
            return None
        token = item.data(_ENTRY_ROLE)
        return self._entry_tokens.get(token) if isinstance(token, int) else None

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            item = self.currentItem()
            position = (self.viewport().mapToGlobal(self.visualItemRect(item).center())
                        if item is not None else event.globalPos())
        else:
            item = self.itemAt(self.viewport().mapFromGlobal(event.globalPos()))
            position = event.globalPos()
        if item is not None:
            self.frame_context_requested.emit(self.entry_for_item(item), position)
        event.accept()

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        indexes = self.selectedIndexes()
        if not indexes or not supported_actions & Qt.DropAction.MoveAction:
            return
        # The base implementation may remove source rows after a custom drop.
        drag = QDrag(self)
        drag.setMimeData(self.model().mimeData(indexes))
        icon = self.item(indexes[0].row()).icon()
        if not icon.isNull():
            pixmap = icon.pixmap(self.iconSize())
            drag.setPixmap(pixmap)
            scale = pixmap.devicePixelRatio()
            drag.setHotSpot(QPoint(round(pixmap.width() / scale / 2),
                                   round(pixmap.height() / scale / 2)))
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._clear_drop_indicator()
            drag.deleteLater()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        elif event.source() is self and event.possibleActions() & Qt.DropAction.MoveAction:
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if event.mimeData().hasUrls():
            self._clear_drop_indicator()
            event.acceptProposedAction()
        elif event.source() is self and event.possibleActions() & Qt.DropAction.MoveAction:
            self._drop_position = event.position().toPoint()
            self._update_drop_indicator()
            if not self._scroll_timer.isActive():
                self._scroll_timer.start()
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            self._clear_drop_indicator()
            event.ignore()

    def _update_drop_indicator(self) -> None:
        """Resolve a viewport position against the actual, scrolled item rectangles."""
        if self._drop_position is None or not self.count():
            self._drop_row, self._drop_marker = None, QRect()
            self.viewport().update()
            return
        rows = []
        for index in range(self.count()):
            rect = self.visualItemRect(self.item(index))
            if not rows or rect.center().y() != rows[-1][0][1].center().y():
                rows.append([])
            rows[-1].append((index, rect))
        pos = self._drop_position
        if pos.y() < rows[0][0][1].top():
            group, slot = rows[0], 0
        elif pos.y() > rows[-1][0][1].bottom():
            group, slot = rows[-1], len(rows[-1])
        else:
            group = min(rows, key=lambda row: abs(pos.y() - row[0][1].center().y()))
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            slot = next((i for i, (_, rect) in enumerate(group)
                         if (pos.x() > rect.center().x() if rtl
                             else pos.x() < rect.center().x())), len(group))
        self._drop_row = group[0][0] + slot
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        rect = group[min(slot, len(group) - 1)][1]
        at_start = slot < len(group)
        x = (rect.right() if rtl else rect.left()) if at_start else (
            rect.left() if rtl else rect.right()
        )
        self._drop_marker = QRect(x - 2, rect.top(), 4, rect.height())
        self.viewport().update()

    def _clear_drop_indicator(self) -> None:
        self._scroll_timer.stop()
        self._drop_position = self._drop_row = None
        self._drop_marker = QRect()
        self.viewport().update()

    def _scroll_drag(self) -> None:
        if self._drop_position is None:
            return
        bar = self.verticalScrollBar()
        margin = min(36, self.viewport().height() // 3)
        y = self._drop_position.y()
        direction = -1 if y < margin else 1 if y >= self.viewport().height() - margin else 0
        if direction:
            bar.setValue(bar.value() + direction * max(1, bar.singleStep()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._drop_position is not None:
            self._update_drop_indicator()
            QTimer.singleShot(0, self._update_drop_indicator)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._drop_marker.isNull():
            painter = QPainter(self.viewport())
            painter.fillRect(self._drop_marker, self.palette().highlight())
            painter.setPen(QPen(self.palette().highlightedText(), 1))
            painter.drawRect(self._drop_marker.adjusted(0, 0, -1, -1))

    def dragLeaveEvent(self, event) -> None:
        self._clear_drop_indicator()
        super().dragLeaveEvent(event)

    def _move_selection_to(self, destination: int) -> None:
        items = [self.item(i) for i in range(self.count())]
        selected = [item for item in items if item.isSelected()]
        if not selected:
            return
        remaining = [item for item in items if not item.isSelected()]
        destination -= sum(item.isSelected() for item in items[:destination])
        desired = remaining[:destination] + selected + remaining[destination:]
        if desired == items:
            return
        current = self.currentItem()
        blocked = self.blockSignals(True)
        try:
            for target, item in enumerate(desired):
                source = self.row(item)
                if source != target:
                    self.model().moveRows(
                        QModelIndex(), source, 1, QModelIndex(),
                        target if source > target else target + 1,
                    )
            self.setCurrentItem(current, QItemSelectionModel.SelectionFlag.NoUpdate)
            for item in items:
                item.setSelected(item in selected)
        finally:
            self.blockSignals(blocked)
        self.order_changed.emit()

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = []
            for url in event.mimeData().urls():
                p = url.toLocalFile()
                if p:
                    paths.append(p)
            if paths:
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
            else:
                event.ignore()
        elif event.source() is self and event.possibleActions() & Qt.DropAction.MoveAction:
            self._drop_position = event.position().toPoint()
            self._update_drop_indicator()
            if self._drop_row is not None:
                self._move_selection_to(self._drop_row)
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()
        self._clear_drop_indicator()


def _loop_display(loop: int) -> str:
    return "Once" if loop == SINGLE_PLAY else "∞" if loop == 0 else str(loop)


def _make_hslider(lo: int, hi: int, val: int,
                  tick_interval: int = 0) -> QSlider:
    """Return a horizontal QSlider pre-configured with the given range."""
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(lo, hi)
    s.setValue(val)
    s.setTracking(True)
    if tick_interval:
        s.setTickPosition(QSlider.TickPosition.TicksBelow)
        s.setTickInterval(tick_interval)
    return s


class GifBuilderDialog(QDialog):
    """Full-featured animated GIF builder.

    Provides:
    • Add images from any supported format (PNG, JPEG, WEBP, GIF, etc.)
    • Drag-and-drop for file import and grid reordering, with Move Earlier /
      Move Later controls for precise frame placement
    • Global frame delay set by a smooth slider – live preview updates
    • Per-frame delay override also via slider
    • Scrubber to jump to any frame
    • Loop count and optional resize on export
    • Export (Process) to a user-chosen GIF file

    :param initial_files: Optional list of file paths to pre-populate.
    :param parent:        Optional parent widget.
    """

    exported = pyqtSignal(str)  # emitted with output path on successful export
    export_finished = pyqtSignal()  # all outcomes, after worker/resource cleanup
    status_notice = pyqtSignal(str, int)
    queue_status_changed = pyqtSignal(str)
    SHORTCUT_DEFS = (
        ("gif_undo", "Ctrl+Z", "Undo frame edit", "GIF Builder"),
        ("gif_redo", "Ctrl+Shift+Z", "Redo frame edit", "GIF Builder"),
        ("gif_remove_selected", "Delete", "Remove selected frame", "GIF Builder"),
        ("gif_export", "Ctrl+S", "Export GIF", "GIF Builder"),
        ("gif_toggle_play", "Space", "Play or pause preview", "GIF Builder"),
    )

    def __init__(
            self, initial_files: Optional[list[str]] = None, parent=None,
            tooltip_mgr=None, settings=None):
        super().__init__(parent)
        self.setWindowTitle("🎞 GIF Builder")
        self.setMinimumSize(480, 320)
        self.resize(860, 620)
        self.setModal(False)
        self._tooltip_mgr = tooltip_mgr
        self._settings = settings or getattr(tooltip_mgr, "_settings", None)
        if self._settings is None:
            from src.core.settings_manager import SettingsManager

            self._settings = SettingsManager()
        self._import_detail_expanded = False
        self._frames: list[_FrameEntry] = []
        self._undo_stack: list[_FrameEdit] = []
        self._redo_stack: list[_FrameEdit] = []
        self._history_entries: set[_FrameEntry] = set()
        self._history_restoring = False
        self._delay_gesture = None
        self._importing = False
        self._sprite_worker = None
        self._close_after_import = False
        self._export_worker: Optional[GifExportWorker] = None
        self._export_selecting = False
        self._export_canceling = False
        self._close_after_export = False
        self._export_progress = None
        self._export_snapshot = []
        self._export_poll = QTimer(self)
        self._export_poll.timeout.connect(self._poll_export_cancel)
        self._preview_idx: int = 0
        self._preview_timer = QTimer(self)
        self._preview_timer.timeout.connect(self._advance_preview)
        self._build_ui()
        self._pf_slider.sliderPressed.connect(self._begin_delay_gesture)
        self._pf_slider.sliderReleased.connect(self._finish_delay_gesture)
        self._update_history_controls()
        self._on_selection_changed(-1)
        self._update_preview_frame()
        self.queue_status_changed.connect(self._refresh_session_status)
        mgr = self._resolve_tooltip_mgr()
        if mgr is not None:
            self.register_tooltips(mgr)
        self._setup_shortcuts()
        self._refresh_session_status()
        from .editor_project import EditorProjectController
        self._project = EditorProjectController(self, "gif")
        if initial_files:
            self._add_paths(initial_files)

    def add_media_paths(self, paths: list[str]) -> None:
        """Append media files to the current builder session."""
        clean_paths = [str(path) for path in (paths or []) if str(path or "").strip()]
        if clean_paths:
            self._add_paths(clean_paths)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = scrollable_dialog_layout(self)
        self._export_content = root.parentWidget()

        # Title bar row
        title_row = QHBoxLayout()
        title = QLabel("🎞  GIF Builder")
        title.setObjectName("subheader")
        title_row.addWidget(title)
        title_row.addStretch()
        self._frame_count_lbl = QLabel("0 frames")
        self._frame_count_lbl.setObjectName("subheader")
        title_row.addWidget(self._frame_count_lbl)
        self._btn_move_frame_up = QPushButton("↑")
        self._btn_move_frame_up.setEnabled(False)
        self._btn_move_frame_up.setAccessibleName("Move selected frame earlier")
        self._btn_move_frame_up.setToolTip("Move the selected frame one position earlier.")
        self._btn_move_frame_up.clicked.connect(lambda: self._move_selected_frame(-1))
        title_row.addWidget(self._btn_move_frame_up)
        self._btn_move_frame_down = QPushButton("↓")
        self._btn_move_frame_down.setEnabled(False)
        self._btn_move_frame_down.setAccessibleName("Move selected frame later")
        self._btn_move_frame_down.setToolTip("Move the selected frame one position later.")
        self._btn_move_frame_down.clicked.connect(lambda: self._move_selected_frame(1))
        title_row.addWidget(self._btn_move_frame_down)
        root.addLayout(title_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, 1)

        # ── Left: frame grid ─────────────────────────────────────────────
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(5)

        # Toolbar
        tb = QHBoxLayout()
        self._btn_add = QPushButton("➕  Add Media")
        self._btn_add.setAccessibleName("Add media to GIF timeline")
        self._btn_add.setToolTip(
            "Add one or more images or video files to the GIF timeline.\n"
            "Supports PNG, APNG, JPEG, WEBP (including animation frames), BMP, TIFF, GIF (all frames), "
            "MP4, WEBM, AVI, MOV, and more.\n"
            "You can also drag supported media files directly onto the grid below."
        )
        self._btn_add.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._btn_add.clicked.connect(self._on_add_clicked)
        tb.addWidget(self._btn_add, 2)

        self._btn_remove = QPushButton("🗑  Remove")
        self._btn_remove.setAccessibleName("Remove selected frame")
        self._btn_remove.setToolTip("Remove selected frame(s).  Shortcut: Delete")
        self._btn_remove.clicked.connect(self._remove_selected)
        tb.addWidget(self._btn_remove, 1)

        self._btn_clear = QPushButton("✖  Clear All")
        self._btn_clear.setAccessibleName("Clear GIF frame timeline")
        self._btn_clear.setToolTip("Remove all frames.")
        self._btn_clear.clicked.connect(self._clear_all)
        tb.addWidget(self._btn_clear, 1)
        left_layout.addLayout(tb)
        self._btn_visual_browse = QPushButton("Visual Browse…")
        self._btn_visual_browse.setAccessibleName("Browse GIF media visually")
        self._btn_visual_browse.setToolTip(
            "Preview and select supported images and videos for the GIF timeline."
        )
        self._btn_visual_browse.clicked.connect(self._open_visual_browser)
        browse_row = QHBoxLayout()
        browse_row.addWidget(self._btn_visual_browse)
        browse_row.addStretch(1)
        left_layout.addLayout(browse_row)
        edit_row = QHBoxLayout()
        self._btn_duplicate = QPushButton("Duplicate")
        self._btn_duplicate.setToolTip(
            "Duplicate selected frames immediately after each original, preserving timing and transparency."
        )
        self._btn_duplicate.clicked.connect(self._duplicate_selected)
        edit_row.addWidget(self._btn_duplicate)
        self._btn_reverse = QPushButton("Reverse")
        self._btn_reverse.setToolTip("Reverse the entire timeline.")
        self._btn_reverse.clicked.connect(self._reverse_frames)
        edit_row.addWidget(self._btn_reverse)
        self._btn_ping_pong = QPushButton("Ping-pong")
        self._btn_ping_pong.setToolTip(
            "Append reversed copies of the interior frames for a seamless back-and-forth sequence."
        )
        self._btn_ping_pong.clicked.connect(self._ping_pong_frames)
        edit_row.addWidget(self._btn_ping_pong)
        left_layout.addLayout(edit_row)
        sprite_row = QHBoxLayout()
        self._btn_sprite_slice = QPushButton("Slice Sprite Sheet…")
        self._btn_sprite_slice.setAccessibleName("Slice current frame as sprite sheet")
        self._btn_sprite_slice.setToolTip(
            "Slice the current frame into a row-major grid and append independent frames. "
            "The original remains in the timeline."
        )
        self._btn_sprite_slice.clicked.connect(self._slice_sprite_frame)
        sprite_row.addWidget(self._btn_sprite_slice)
        self._btn_sprite_export = QPushButton("Export Sprite Sheet…")
        self._btn_sprite_export.setAccessibleName("Export timeline as sprite sheet")
        self._btn_sprite_export.setToolTip(
            "Export the timeline as a row-major PNG sheet. Frames must have equal dimensions; "
            "unused cells are transparent. Timing is not stored in a sprite sheet."
        )
        self._btn_sprite_export.clicked.connect(self._export_sprite_sheet)
        sprite_row.addWidget(self._btn_sprite_export)
        left_layout.addLayout(sprite_row)
        history_row = QHBoxLayout()
        history_scope = (
            "Frame edits only: add, remove, clear, reorder, duplicate, reverse, ping-pong, and per-frame delay. "
            "Global export settings are not included. Keeps up to 50 edits and "
            "32 million history-only pixels; older edits may be released."
        )
        self._btn_undo = QPushButton("Undo")
        self._btn_redo = QPushButton("Redo")
        for button, label, slot in (
            (self._btn_undo, "Undo frame edit", self._undo),
            (self._btn_redo, "Redo frame edit", self._redo),
        ):
            button.setAccessibleName(label)
            button.setAccessibleDescription(history_scope)
            button.clicked.connect(slot)
            history_row.addWidget(button)
        left_layout.addLayout(history_row)

        self._import_status_lbl = QLabel("")
        self._import_status_lbl.setWordWrap(True)
        self._import_status_lbl.setProperty("statusTone", "neutral")
        self._import_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._import_status_lbl.hide()
        left_layout.addWidget(self._import_status_lbl)
        self._import_detail_box = QPlainTextEdit()
        self._import_detail_box.setAccessibleName("GIF import diagnostics")
        self._import_detail_box.setReadOnly(True)
        self._import_detail_box.setPlaceholderText("Detailed import diagnostics will appear here.")
        self._import_detail_box.setMinimumHeight(70)
        self._import_detail_box.setMaximumHeight(110)
        self._import_detail_box.setVisible(False)
        left_layout.addWidget(self._import_detail_box)
        import_detail_actions = QHBoxLayout()
        import_detail_actions.addStretch()
        self._import_detail_toggle_btn = QPushButton("Show details")
        self._import_detail_toggle_btn.setToolTip("Show or hide the grouped import diagnostics without opening a popup.")
        self._import_detail_toggle_btn.clicked.connect(self._toggle_import_details)
        self._import_detail_toggle_btn.setVisible(False)
        import_detail_actions.addWidget(self._import_detail_toggle_btn)
        self._import_copy_btn = QPushButton("Copy details")
        self._import_copy_btn.setToolTip("Copy the current import summary and diagnostics to the clipboard for sharing or bug reports.")
        self._import_copy_btn.clicked.connect(self._copy_import_details)
        self._import_copy_btn.setVisible(False)
        import_detail_actions.addWidget(self._import_copy_btn)
        left_layout.addLayout(import_detail_actions)
        self._next_step_lbl = QLabel("Next step: add media to build a frame timeline, then arrange frames, preview, or export.")
        self._next_step_lbl.setWordWrap(True)
        self._next_step_lbl.setProperty("statusTone", "neutral")
        self._next_step_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_step_lbl.clear()
        self._next_step_lbl.hide()
        left_layout.addWidget(self._next_step_lbl)

        self._capability_lbl = QLabel(_gif_builder_capability_summary())
        self._capability_lbl.setWordWrap(True)
        self._capability_lbl.setProperty(
            "capabilityState", "limited" if _gif_builder_capability_has_limits() else "ready"
        )
        self._capability_lbl.setToolTip(_gif_builder_capability_details())
        self._capability_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._capability_lbl.clear()
        self._capability_lbl.hide()
        left_layout.addWidget(self._capability_lbl)
        self._session_status_lbl = QLabel("")
        self._session_status_lbl.setWordWrap(True)
        self._session_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._session_status_lbl.setProperty("toolGuidance", True)
        self._session_status_lbl.hide()
        left_layout.addWidget(self._session_status_lbl)

        # Frame grid
        self._frame_list = _FrameListWidget()
        self._frame_list.setMinimumHeight(160)
        self._frame_list.files_dropped.connect(self._add_paths)
        self._frame_list.order_changed.connect(self._sync_frames_from_list)
        self._frame_list.currentRowChanged.connect(self._on_selection_changed)
        self._frame_list.itemSelectionChanged.connect(self._finish_delay_gesture)
        self._frame_list.itemSelectionChanged.connect(
            lambda: self._on_selection_changed(self._frame_list.currentRow(), update_preview=False)
        )
        self._frame_list.itemSelectionChanged.connect(self._update_count)
        self._frame_list.frame_context_requested.connect(self._show_frame_context_menu)
        self._frame_order_hint = QLabel(
            "Drag frames to reorder, or select one and use ↑ / ↓."
        )
        self._frame_order_hint.setWordWrap(True)
        self._frame_order_hint.setProperty("toolGuidance", True)
        self._frame_order_hint.setAccessibleName("Frame reorder instructions")
        left_layout.addWidget(self._frame_order_hint)
        left_layout.addWidget(self._frame_list, 1)

        # Per-frame delay override  (slider-based)
        pf_box = QGroupBox("Per-Frame Delay")
        pf_layout = QVBoxLayout(pf_box)
        pf_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        pf_top = QHBoxLayout()
        self._pf_check = QCheckBox("Override frame delay")
        self._pf_check.setToolTip(
            "Override delay for all selected frames. The controls show the current selected frame's delay, "
            "or the first selected frame's delay if the current frame is not selected."
        )
        self._pf_check.toggled.connect(self._on_pf_check)
        pf_top.addWidget(self._pf_check)
        self._pf_val_lbl = QLabel("100 ms")
        self._pf_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._pf_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        pf_top.addWidget(self._pf_val_lbl)
        pf_layout.addLayout(pf_top)
        self._pf_slider = _make_hslider(10, 3000, 100)
        self._pf_slider.setAccessibleName("Selected frame delay (milliseconds)")
        self._pf_slider.setEnabled(False)
        self._pf_slider.setToolTip("Set the delay of all selected frames in milliseconds. Drag left = faster.")
        self._pf_slider.valueChanged.connect(self._on_pf_slider_changed)
        pf_layout.addWidget(self._pf_slider)
        left_layout.addWidget(pf_box)

        splitter.addWidget(left)

        # ── Right: settings + preview ─────────────────────────────────────
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(5)

        # Global settings
        grp_settings = QGroupBox("GIF Settings")
        gl = QGridLayout(grp_settings)
        gl.setHorizontalSpacing(6)
        gl.setVerticalSpacing(6)

        # Delay slider  (10–3000 ms)
        delay_label = QLabel("Frame speed:")
        gl.addWidget(delay_label, 0, 0)
        delay_row = QHBoxLayout()
        self._delay_slider = _make_hslider(10, 3000, 100)
        delay_label.setBuddy(self._delay_slider)
        self._delay_slider.setAccessibleName("Global frame delay (milliseconds)")
        self._delay_slider.setToolTip(
            "How long each frame is shown (milliseconds).\n"
            "Drag left for faster animation, right for slower.\n"
            "100 ms ≈ 10 fps  |  50 ms ≈ 20 fps  |  33 ms ≈ 30 fps"
        )
        self._delay_val_lbl = QLabel("100 ms")
        self._delay_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._delay_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._delay_slider.valueChanged.connect(self._on_delay_changed)
        delay_row.addWidget(self._delay_slider, 1)
        delay_row.addWidget(self._delay_val_lbl)
        gl.addLayout(delay_row, 0, 1)

        # Loop count
        loop_label = QLabel("Repeats:")
        gl.addWidget(loop_label, 1, 0)
        loop_row = QHBoxLayout()
        self._loop_slider = _make_hslider(SINGLE_PLAY, 20, 0)
        loop_label.setBuddy(self._loop_slider)
        self._loop_slider.setAccessibleName("Animation repeat count")
        self._loop_slider.setAccessibleDescription(
            "The leftmost setting, Once, plays once without repeats. "
            "0 repeats forever; N repeats N additional times after the first play."
        )
        self._loop_slider.setToolTip(self._loop_slider.accessibleDescription())
        self._loop_val_lbl = QLabel("∞")
        self._loop_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._loop_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._loop_slider.valueChanged.connect(
            lambda v: self._loop_val_lbl.setText(_loop_display(v))
        )
        loop_row.addWidget(self._loop_slider, 1)
        loop_row.addWidget(self._loop_val_lbl)
        gl.addLayout(loop_row, 1, 1)

        # Max width
        width_label = QLabel("Max width:")
        gl.addWidget(width_label, 2, 0)
        w_row = QHBoxLayout()
        self._width_slider = _make_hslider(0, 3840, 0)
        width_label.setBuddy(self._width_slider)
        self._width_slider.setAccessibleName("Maximum GIF width (pixels)")
        self._width_slider.setAccessibleDescription("0 keeps the original width.")
        self._width_slider.setToolTip("Resize frames to this width (preserves aspect ratio).  0 = no resize.")
        self._width_val_lbl = QLabel("original")
        self._width_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._width_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._width_slider.valueChanged.connect(
            lambda v: self._width_val_lbl.setText("original" if v == 0 else f"{v} px")
        )
        self._width_slider.valueChanged.connect(lambda _v: self._update_frame_diagnostics())
        w_row.addWidget(self._width_slider, 1)
        w_row.addWidget(self._width_val_lbl)
        gl.addLayout(w_row, 2, 1)

        # Max height
        height_label = QLabel("Max height:")
        gl.addWidget(height_label, 3, 0)
        h_row = QHBoxLayout()
        self._height_slider = _make_hslider(0, 2160, 0)
        height_label.setBuddy(self._height_slider)
        self._height_slider.setAccessibleName("Maximum GIF height (pixels)")
        self._height_slider.setAccessibleDescription("0 keeps the original height.")
        self._height_slider.setToolTip("Resize frames to this height (preserves aspect ratio).  0 = no resize.")
        self._height_val_lbl = QLabel("original")
        self._height_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._height_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._height_slider.valueChanged.connect(
            lambda v: self._height_val_lbl.setText("original" if v == 0 else f"{v} px")
        )
        self._height_slider.valueChanged.connect(lambda _v: self._update_frame_diagnostics())
        h_row.addWidget(self._height_slider, 1)
        h_row.addWidget(self._height_val_lbl)
        gl.addLayout(h_row, 3, 1)

        self._optimize_check = QCheckBox("Optimize palette")
        self._optimize_check.setToolTip("Optimize palette (smaller file, slightly slower export)")
        self._optimize_check.setAccessibleDescription(
            "Use palette optimization to reduce exported GIF size at the cost of slower encoding."
        )
        self._optimize_check.setChecked(True)
        gl.addWidget(self._optimize_check, 4, 0, 1, 2)

        format_label = QLabel("Output format:")
        self._format_combo = QComboBox()
        self._format_combo.setAccessibleName("Animation output format")
        self._format_combo.addItems(["GIF", "WebP", "APNG"])
        self._format_combo.setToolTip(
            "GIF uses binary transparency. WebP and APNG preserve full alpha and require "
            "at least two frames of matching dimensions after resizing. WebP encoding "
            "requires a Pillow build with animated WebP support. APNG export uses .png."
        )
        self._format_combo.setAccessibleDescription(
            "Choose GIF, WebP, or APNG animation. APNG export uses the .png extension."
        )
        format_label.setBuddy(self._format_combo)
        gl.addWidget(format_label, 5, 0)
        gl.addWidget(self._format_combo, 5, 1)

        right_layout.addWidget(grp_settings)

        # Live preview
        grp_preview = QGroupBox("Live Preview")
        pv_layout = QVBoxLayout(grp_preview)
        pv_layout.setSpacing(5)

        self._preview_lbl = QLabel()
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setMinimumSize(280, 220)
        self._preview_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._preview_lbl.setFrameShape(QFrame.Shape.StyledPanel)
        self._preview_lbl.setText("(no frames yet)")
        pv_layout.addWidget(self._preview_lbl, 1)

        self._onion_check = QCheckBox("Onion skin")
        self._onion_check.setToolTip(
            "Overlay the previous frame at 30% opacity while paused. "
            "The first frame uses the last frame to help inspect the loop seam."
        )
        self._onion_check.toggled.connect(lambda _checked: self._update_preview_frame())
        pv_layout.addWidget(self._onion_check)

        # Scrubber
        self._scrubber = _make_hslider(0, 0, 0)
        self._scrubber.setAccessibleName("GIF preview frame")
        self._scrubber.setToolTip("Drag to jump to any frame.")
        self._scrubber.valueChanged.connect(self._on_scrub)
        pv_layout.addWidget(self._scrubber)

        # Transport controls
        pv_ctrl = QHBoxLayout()
        self._btn_rewind = QPushButton("⏮  Rewind")
        self._btn_rewind.setAccessibleName("Rewind GIF preview")
        self._btn_rewind.setMinimumWidth(96)
        self._btn_rewind.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._btn_rewind.setToolTip("Rewind to first frame (jump to frame 1)")
        self._btn_rewind.clicked.connect(self._rewind)
        pv_ctrl.addWidget(self._btn_rewind)

        self._btn_play = QPushButton("▶  Play")
        self._btn_play.setAccessibleName("Play or pause GIF preview")
        self._btn_play.setCheckable(True)
        self._btn_play.setToolTip("Start / stop the animated preview.  Space bar also works.")
        self._btn_play.toggled.connect(self._on_play_toggled)
        pv_ctrl.addWidget(self._btn_play)

        self._preview_frame_lbl = QLabel("0 / 0")
        self._preview_frame_lbl.setObjectName("subheader")
        pv_ctrl.addWidget(self._preview_frame_lbl)
        pv_ctrl.addStretch()
        pv_layout.addLayout(pv_ctrl)

        self._frame_diag_lbl = QLabel("Frame diagnostics: select media or a frame to review source, size, and timing.")
        self._frame_diag_lbl.setWordWrap(True)
        self._frame_diag_lbl.setProperty("toolGuidance", True)
        pv_layout.addWidget(self._frame_diag_lbl)

        right_layout.addWidget(grp_preview, 1)

        # Export row
        export_row = QHBoxLayout()
        self._btn_export = QPushButton("💾  Export Animation…")
        set_primary_action(self._btn_export)
        self._btn_export.setAccessibleName("Export animation timeline")
        self._btn_export.setToolTip(
            "Export the current frame timeline in the selected format. GIF supports binary "
            "transparency; WebP and APNG preserve full alpha. Shortcut: Ctrl+S"
        )
        self._format_combo.currentTextChanged.connect(
            lambda value: self._optimize_check.setEnabled(value == "GIF")
        )
        self._btn_export.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._btn_export.clicked.connect(self._export)
        export_row.addStretch()
        export_row.addWidget(self._btn_export)
        right_layout.addLayout(export_row)

        splitter.addWidget(right)
        splitter.setSizes([520, 340])
        from .workspace_layout import SplitterLayoutMemory

        self._workspace_layout_memory = SplitterLayoutMemory(
            splitter, self._settings, "gif_builder",
        )
        self._responsive_rows = (
            (tb, (self._btn_add, self._btn_remove, self._btn_clear)),
            (edit_row, (self._btn_duplicate, self._btn_reverse, self._btn_ping_pong)),
            (sprite_row, (self._btn_sprite_slice, self._btn_sprite_export)),
            (import_detail_actions, (self._import_detail_toggle_btn, self._import_copy_btn)),
            (pf_top, (self._pf_check, self._pf_val_lbl)),
            (pv_ctrl, (self._btn_rewind, self._btn_play, self._preview_frame_lbl)),
        )
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._reflow_controls)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._reveal_current_focus)
        self._content_scroll = self.findChild(QWidget, "dialogContentScroll")
        self._content_scroll.viewport().installEventFilter(self)
        self._export_content.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._schedule_focus_reveal)
        self._layout_timer.start(0)

    def _reflow_controls(self) -> None:
        available = self._content_scroll.viewport().width()
        for control in self._export_content.findChildren(QWidget):
            if isinstance(control, (QPushButton, QCheckBox, QComboBox)):
                control.setMinimumHeight(control.minimumSizeHint().height())
        for layout, controls in self._responsive_rows:
            required = sum(control.minimumSizeHint().width() for control in controls)
            required += layout.spacing() * (len(controls) - 1)
            layout.setDirection(
                QBoxLayout.Direction.LeftToRight if required <= available - 40
                else QBoxLayout.Direction.TopToBottom
            )
        # Measure the panes independently of their current splitter orientation.
        panes = [self._splitter.widget(i) for i in range(2)]
        required = sum(pane.minimumSizeHint().width() for pane in panes)
        orientation = (
            Qt.Orientation.Horizontal
            if required + self._splitter.handleWidth() <= available
            else Qt.Orientation.Vertical
        )
        if self._splitter.orientation() != orientation:
            self._splitter.setOrientation(orientation)
            self._workspace_layout_memory.restore_current()
        for layout, controls in self._responsive_rows:
            required = sum(control.minimumSizeHint().width() for control in controls)
            required += layout.spacing() * (len(controls) - 1)
            margins = layout.contentsMargins()
            row_available = min(available, layout.parentWidget().width())
            row_available -= margins.left() + margins.right() + 40
            layout.setDirection(
                QBoxLayout.Direction.LeftToRight if required <= row_available
                else QBoxLayout.Direction.TopToBottom
            )
        self._focus_timer.start(0)

    def _reveal_focused_control(self, _previous, current) -> None:
        if current is not None and self._export_content.isAncestorOf(current):
            viewport = self._content_scroll.viewport()
            rect = current.rect()
            rect.moveTopLeft(current.mapTo(viewport, rect.topLeft()))
            for bar, leading, trailing, extent in (
                (self._content_scroll.horizontalScrollBar(), rect.left(), rect.right(), viewport.width()),
                (self._content_scroll.verticalScrollBar(), rect.top(), rect.bottom(), viewport.height()),
            ):
                delta = leading if leading < 0 else max(0, trailing - extent + 1)
                bar.setValue(bar.value() + delta)

    def _reveal_current_focus(self) -> None:
        current = QApplication.focusWidget()
        self._reveal_focused_control(None, current)

    def _schedule_focus_reveal(self, _previous, current) -> None:
        if current is not None and self._export_content.isAncestorOf(current):
            self._layout_timer.start(0)

    def eventFilter(self, watched, event):
        if (watched is self._content_scroll.viewport()
                and event.type() == QEvent.Type.Resize):
            self._layout_timer.start(0)
        if (watched is self._export_content
                and event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest)):
            self._focus_timer.start(0)
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------
    # Frame management
    # ------------------------------------------------------------------

    def _on_add_clicked(self) -> None:
        if self._editing_busy():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Media", "",
            "Media (*.png *.apng *.jpg *.jpeg *.jfif *.jpe *.webp *.bmp *.tiff *.tif *.gif "
            "*.ico *.ppm *.pcx *.tga *.avif *.svgz *.mp4 *.avi *.mov *.mkv *.wmv *.flv *.webm "
            "*.m4v *.mpg *.mpeg *.3gp *.3g2 *.ts *.m2ts *.mts *.vob *.ogv *.ogg "
            "*.rm *.rmvb *.divx *.asf *.f4v *.mxf *.dv *.pmf *.pss *.str *.xa *.iso *.umd *.bin);;All Files (*)",
        )
        if paths:
            self._add_paths(paths)

    def _open_visual_browser(self) -> None:
        if self._editing_busy():
            return
        from .shared_asset_browser import SharedAssetBrowserDialog

        dialog = SharedAssetBrowserDialog(
            self._resolve_settings(),
            extensions=_SUPPORTED_EXTS,
            native_filter=(
                "Media (*.png *.apng *.jpg *.jpeg *.jfif *.jpe *.webp *.bmp "
                "*.tiff *.tif *.gif *.ico *.ppm *.pcx *.tga *.avif *.svgz "
                "*.mp4 *.avi *.mov *.mkv *.wmv *.flv *.webm *.m4v *.mpg "
                "*.mpeg *.3gp *.3g2 *.ts *.m2ts *.mts *.vob *.ogv *.ogg "
                "*.rm *.rmvb *.divx *.asf *.f4v *.mxf *.dv *.pmf *.pss "
                "*.str *.xa *.iso *.umd *.bin);;All Files (*)"
            ),
            parent=self,
            tooltip_mgr=self._resolve_tooltip_mgr(),
            location_key="gif_asset_browser_location",
        )
        if dialog.exec():
            paths = dialog.selected_paths()
            if paths:
                self._add_paths(paths)

    def _add_paths(self, paths: list[str]) -> None:
        """Load image/video files and append their frames to the list."""
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        self._importing = True
        self._update_history_controls()
        try:
            self._import_paths(paths)
        finally:
            self._importing = False
            self._record_frame_edit("Add media", before)
            self._update_history_controls()
            if self._close_after_import:
                self._close_after_import = False
                QTimer.singleShot(0, self.close)

    def _import_paths(self, paths: list[str]) -> None:
        progress = QProgressDialog("Loading media…", "Cancel", 0, len(paths), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(500)
        loaded_sources = 0
        added_frames = 0
        failures: list[tuple[str, str]] = []
        skipped: list[str] = []
        loaded_details: list[str] = []
        source_type_counts: dict[str, int] = {}
        frame_size_counts: dict[str, int] = {}
        alpha_source_count = 0
        largest_frame: tuple[int, int] = (0, 0)
        recovered_sources: list[tuple[str, str]] = []
        retained_pixels = self._retained_frame_pixel_count()
        for i, path in enumerate(paths):
            progress.setValue(i)
            if progress.wasCanceled():
                skipped.extend(
                    f"{Path(cancelled_path).name} (cancelled by user)"
                    for cancelled_path in paths[i:]
                )
                break
            ext = Path(path).suffix.lower()
            probe = None
            treat_as_video = ext in _VIDEO_EXTS
            if not treat_as_video and ext not in _IMAGE_EXTS:
                probe = _probe_media_details(path)
                if _is_probably_video_source(path, probe):
                    treat_as_video = True
                elif probe:
                    failures.append((Path(path).name, _video_load_failure_hint(path)))
                    continue
                else:
                    skipped.append(Path(path).name)
                    continue
            preferred_video_stream_index = None
            preferred_audio_stream_index = None
            stream_note = ""
            recovery_note = ""
            if treat_as_video:
                if probe is None:
                    probe = _probe_media_details(path)
                if probe:
                    try:
                        video_stream_count = int(probe.get("video_stream_count") or 0)
                        audio_stream_count = int(probe.get("audio_stream_count") or 0)
                    except (TypeError, ValueError):
                        video_stream_count = audio_stream_count = 0
                    if video_stream_count > 1 or audio_stream_count > 1:
                        picker = _GifStreamPickerDialog(path, probe, self)
                        if picker.exec() != QDialog.DialogCode.Accepted:
                            skipped.append(f"{Path(path).name} (stream selection cancelled)")
                            continue
                        preferred_video_stream_index = picker.selected_video_stream_index
                        preferred_audio_stream_index = picker.selected_audio_stream_index
                        selected_streams = []
                        if preferred_video_stream_index is not None:
                            selected_streams.append(f"video stream #{preferred_video_stream_index}")
                        if preferred_audio_stream_index is not None:
                            selected_streams.append(f"audio stream #{preferred_audio_stream_index}")
                        if selected_streams:
                            stream_note = "Selected " + " and ".join(selected_streams) + "."
            try:
                def check_video_cancelled(frame_index: int, frame_count: int) -> bool:
                    suffix = f" / {frame_count}" if frame_count else ""
                    progress.setLabelText(
                        f"Loading {Path(path).name} — video frame {frame_index}{suffix}"
                    )
                    QApplication.processEvents()
                    return progress.wasCanceled()

                if treat_as_video:
                    load_notes = []
                    if (
                        preferred_video_stream_index is not None
                        or preferred_audio_stream_index is not None
                    ):
                        pil_frames, fps = _load_video_frames(
                            path,
                            preferred_video_stream_index=preferred_video_stream_index,
                            preferred_audio_stream_index=preferred_audio_stream_index,
                            load_note=load_notes,
                            pixel_limit=MAX_TOTAL_PIXELS - retained_pixels,
                            cancel_check=check_video_cancelled,
                        )
                    else:
                        pil_frames, fps = _load_video_frames(
                            path, pixel_limit=MAX_TOTAL_PIXELS - retained_pixels,
                            cancel_check=check_video_cancelled,
                        )
                    frame_delay_ms = max(10, int(round(1000.0 / max(1.0, fps))))
                    recovery_note = "; ".join(note for note in load_notes if note)
                else:
                    def check_page_cancelled(page_index: int, page_count: int) -> bool:
                        progress.setLabelText(
                            f"Loading {Path(path).name} — frame {page_index} / {page_count}"
                        )
                        progress.setValue(i)
                        return progress.wasCanceled()

                    pil_frames = _load_pillow_rgba(
                        path, cancel_check=check_page_cancelled,
                        pixel_limit=MAX_TOTAL_PIXELS - retained_pixels,
                    )
                    frame_delay_ms = None
                    recovery_note = ""
            except (_PillowDecodeCancelled, _VideoDecodeCancelled):
                skipped.extend(
                    f"{Path(cancelled_path).name} (cancelled by user)"
                    for cancelled_path in paths[i:]
                )
                break
            except _PillowDecodePixelLimitExceeded:
                failures.append((
                    Path(path).name,
                    f"Image frames exceed the {MAX_TOTAL_PIXELS:,}-pixel retained-image limit.",
                ))
                continue
            except _VideoDecodePixelLimitExceeded:
                failures.append((
                    Path(path).name,
                    f"Video frames exceed the {MAX_TOTAL_PIXELS:,}-pixel retained-image limit.",
                ))
                continue
            except Exception as exc:
                detail = str(exc)
                if treat_as_video:
                    fallback_probe = probe
                    if (
                        preferred_video_stream_index is not None
                        or preferred_audio_stream_index is not None
                    ):
                        fallback_probe = _probe_media_details(
                            path,
                            preferred_video_stream_index=preferred_video_stream_index,
                            preferred_audio_stream_index=preferred_audio_stream_index,
                        ) or probe
                    recovery_note = _visual_still_fallback_note(fallback_probe)
                    still_frame = _extract_visual_still_frame(path, fallback_probe)
                    if still_frame is not None:
                        pil_frames = [still_frame]
                        frame_delay_ms = None
                    else:
                        hint = _video_load_failure_hint(
                            path,
                            preferred_video_stream_index=preferred_video_stream_index,
                            preferred_audio_stream_index=preferred_audio_stream_index,
                        )
                        detail = f"{detail}\n{hint}" if detail else hint
                        failures.append((Path(path).name, detail))
                        continue
                else:
                    failures.append((Path(path).name, detail))
                    continue
            if progress.wasCanceled():
                for frame in pil_frames:
                    frame.close()
                skipped.extend(
                    f"{Path(cancelled_path).name} (cancelled by user)"
                    for cancelled_path in paths[i:]
                )
                break
            source_pixels = sum(frame.width * frame.height for frame in pil_frames)
            if source_pixels > MAX_TOTAL_PIXELS - retained_pixels:
                for frame in pil_frames:
                    frame.close()
                failures.append((
                    Path(path).name,
                    f"Image frames exceed the {MAX_TOTAL_PIXELS:,}-pixel retained-image limit.",
                ))
                continue
            if recovery_note:
                recovered_sources.append((Path(path).name, recovery_note))
            loaded_sources += 1
            added_frames += len(pil_frames)
            source_kind = "video" if treat_as_video else _frame_source_kind(path, len(pil_frames))
            source_type_counts[source_kind] = source_type_counts.get(source_kind, 0) + 1
            frame_width = frame_height = 0
            if pil_frames:
                try:
                    frame_width, frame_height = pil_frames[0].size
                except Exception:
                    frame_width = frame_height = 0
            for frame in pil_frames:
                width, height = frame.size
                if width * height > largest_frame[0] * largest_frame[1]:
                    largest_frame = (width, height)
                size_key = f"{width}×{height}"
                frame_size_counts[size_key] = frame_size_counts.get(size_key, 0) + 1
            if any(("A" in frame.getbands()) or ("transparency" in getattr(frame, "info", {})) for frame in pil_frames):
                alpha_source_count += 1
            source_note = (
                f"{Path(path).name}: {len(pil_frames)} frame{'s' if len(pil_frames) != 1 else ''}"
                f"  •  {source_kind}"
            )
            if frame_width > 0 and frame_height > 0:
                source_note += f"  •  {frame_width}×{frame_height}"
            if frame_delay_ms is not None:
                source_note += f" @ ~{frame_delay_ms} ms"
            if stream_note:
                source_note += f"  •  {stream_note}"
            if recovery_note:
                source_note += f"  •  {recovery_note}"
            loaded_details.append(source_note)
            for frame_idx, pil_frame in enumerate(pil_frames):
                source_delay_ms = frame_delay_ms
                if ext in {".gif", ".webp", ".png", ".apng"} and not treat_as_video:
                    duration = pil_frame.info.get("duration", 0)
                    if duration > 0:
                        source_delay_ms = max(10, int(duration))
                entry = _FrameEntry(
                    path,
                    frame_idx,
                    pil_frame,
                    delay_ms=source_delay_ms,
                    source_delay_ms=source_delay_ms,
                    source_kind=source_kind,
                )
                self._frames.append(entry)
                item = QListWidgetItem()
                item.setIcon(QIcon(entry.thumbnail(_THUMB_W, _THUMB_H)))
                label = Path(path).stem
                if len(pil_frames) > 1:
                    label += f"\n[{frame_idx + 1}]"
                item.setText(label)
                item.setToolTip(f"{path}\nFrame {frame_idx + 1} / {len(pil_frames)}")
                self._frame_list.set_entry(item, entry)
                self._frame_list.addItem(item)
            retained_pixels += source_pixels
        progress.setValue(len(paths))
        self._update_count()
        self._update_scrubber()
        self._update_preview_frame()
        self._update_import_status(
            attempted=len(paths),
            loaded_sources=loaded_sources,
            added_frames=added_frames,
            recovered=recovered_sources,
            failures=failures,
            skipped=skipped,
            loaded_details=loaded_details,
            source_type_counts=source_type_counts,
            frame_size_counts=frame_size_counts,
            alpha_source_count=alpha_source_count,
            largest_frame=largest_frame,
        )

    def _resolve_tooltip_mgr(self):
        if self._tooltip_mgr is not None:
            return self._tooltip_mgr
        parent = self.parentWidget()
        while parent is not None:
            mgr = getattr(parent, "_tooltip_mgr", None)
            if mgr is not None:
                self._tooltip_mgr = mgr
                return mgr
            parent = parent.parentWidget()
        return None

    @classmethod
    def shortcut_definitions(cls) -> tuple[tuple[str, str, str, str], ...]:
        return cls.SHORTCUT_DEFS

    def _resolve_settings(self):
        parent = self.parentWidget()
        while parent is not None:
            settings = getattr(parent, "_settings", None)
            if settings is not None:
                return settings
            parent = parent.parentWidget()
        return None

    def _setup_shortcuts(self) -> None:
        self._shortcut_objects: dict[str, QShortcut] = {}
        self._bind_shortcut("gif_undo", "Ctrl+Z", lambda: self._history_shortcut(False))
        self._bind_shortcut("gif_redo", "Ctrl+Shift+Z", lambda: self._history_shortcut(True))
        self._bind_shortcut("gif_remove_selected", "Delete", self._remove_selected)
        self._bind_shortcut("gif_export", "Ctrl+S", self._export)
        self._bind_shortcut(
            "gif_toggle_play",
            "Space",
            lambda: self._btn_play.setChecked(not self._btn_play.isChecked()),
        )

    def event(self, event):
        if reserve_space_for_focused_control(self, event):
            return True
        if (event.type() == QEvent.Type.ShortcutOverride
                and self._text_control_focused()
                and (event.matches(QKeySequence.StandardKey.Undo)
                     or event.matches(QKeySequence.StandardKey.Redo))):
            event.accept()
            return True
        result = super().event(event)
        if (event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange,
                             QEvent.Type.LayoutRequest)
                and hasattr(self, "_layout_timer")):
            self._layout_timer.start(0)
        return result

    def update_shortcut_binding(self, shortcut_id: str, key_sequence: str) -> None:
        shortcut = getattr(self, "_shortcut_objects", {}).get(shortcut_id)
        if shortcut is not None:
            shortcut.setKey(QKeySequence(key_sequence))

    def _bind_shortcut(self, shortcut_id: str, default: str, slot) -> None:
        settings = self._resolve_settings()
        key_sequence = default
        if settings is not None:
            key_sequence = settings.get_shortcut_binding(shortcut_id, default)
        shortcut = QShortcut(QKeySequence(key_sequence), self)
        shortcut.activated.connect(slot)
        self._shortcut_objects[shortcut_id] = shortcut

    def _record_export_history(
        self,
        out_path: str,
        delay_ms: int,
        loop: int,
        optimize: bool,
        resize: tuple[int, int],
        output_format: str = "GIF",
    ) -> None:
        settings = self._resolve_settings()
        if settings is None:
            return
        files = [os.path.basename(_frame_source_path(entry)) for entry in self._frames if _frame_source_path(entry)]
        source_counts: dict[str, int] = {}
        seen_sources: set[str] = set()
        for entry in self._frames:
            source_path = _frame_source_path(entry)
            if not source_path or source_path in seen_sources:
                continue
            seen_sources.add(source_path)
            source_frames = sum(1 for candidate in self._frames if _frame_source_path(candidate) == source_path)
            kind = entry.source_kind or _frame_source_kind(source_path, source_frames)
            source_counts[kind] = source_counts.get(kind, 0) + 1
        source_summary = ", ".join(f"{kind} ×{count}" for kind, count in sorted(source_counts.items()))
        alpha_frames = sum(
            1
            for entry in self._frames
            if ("A" in entry._pil.getbands()) or ("transparency" in getattr(entry._pil, "info", {}))
        )
        largest_frame = (0, 0)
        for entry in self._frames:
            try:
                width, height = entry._pil.size
            except Exception:
                continue
            if width * height > largest_frame[0] * largest_frame[1]:
                largest_frame = (width, height)
        alpha_summary = f"{alpha_frames}/{len(self._frames)}" if self._frames else "0/0"
        resize_summary = (
            f"≤{resize[0] if resize[0] > 0 else 'auto'}×{resize[1] if resize[1] > 0 else 'auto'}"
            if resize[0] > 0 or resize[1] > 0 else
            "original"
        )
        delay_summary = f"{max(1, int(delay_ms))} ms"
        approx_fps = 1000.0 / max(1, int(delay_ms))
        notes = [
            f"delay={delay_summary}",
            f"loop={_loop_display(loop)}",
            f"format={output_format}",
        ]
        if output_format == "GIF":
            notes.append(f"optimize={'on' if optimize else 'off'}")
        if resize[0] > 0 or resize[1] > 0:
            notes.append(f"resize{resize_summary}")
        if source_summary:
            notes.append(f"sources={source_summary}")
        if alpha_frames:
            notes.append(f"{alpha_frames}/{len(self._frames)} frame(s) carried alpha before export")
        entry = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "output": out_path,
            "frame_count": len(self._frames),
            "success": len(self._frames),
            "errors": 0,
            "files": files,
            "first_file": _frame_source_path(self._frames[0]) if self._frames else "",
            "sources": source_summary,
            "largest_frame": f"{largest_frame[0]}×{largest_frame[1]}" if largest_frame[0] > 0 and largest_frame[1] > 0 else "",
            "alpha_summary": alpha_summary,
            "delay": delay_summary,
            "fps": f"{approx_fps:.2f}".rstrip("0").rstrip("."),
            "loop": _loop_display(loop),
            "optimize": ("on" if optimize else "off") if output_format == "GIF" else "n/a",
            "resize": resize_summary,
            "notes": "; ".join(notes),
        }
        try:
            settings.add_gif_builder_history(entry)
        except Exception:
            pass

    def register_tooltips(self, mgr) -> None:
        """Register dialog widgets with the shared TooltipManager."""
        self._tooltip_mgr = mgr
        from .workspace_layout import register_splitter_tooltips

        register_splitter_tooltips(self._splitter, mgr)
        mgr.register(self._capability_lbl, "runtime_capability")
        mgr.register(self._btn_add, "gif_media_add")
        mgr.register(self._btn_visual_browse, "asset_browser_controls")
        mgr.register(self._btn_remove, "gif_frame_list")
        mgr.register(self._btn_clear, "gif_frame_list")
        mgr.register(self._btn_duplicate, "gif_duplicate_frames")
        mgr.register(self._btn_reverse, "gif_reverse_frames")
        mgr.register(self._btn_ping_pong, "gif_ping_pong_frames")
        mgr.register(self._onion_check, "gif_onion_skin")
        mgr.register(self._format_combo, "gif_output_format")
        mgr.register(self._btn_sprite_slice, "gif_sprite_slice")
        mgr.register(self._btn_sprite_export, "gif_sprite_export")
        mgr.register(self._frame_list, "gif_frame_list")
        mgr.register(self._btn_move_frame_up, "timeline_move_earlier")
        mgr.register(self._btn_move_frame_down, "timeline_move_later")
        mgr.register(self._optimize_check, "gif_export_settings")
        mgr.register(self._pf_check, "gif_frame_delay")
        mgr.register(self._pf_slider, "gif_frame_delay")
        mgr.register(self._delay_slider, "gif_frame_delay")
        mgr.register(self._loop_slider, "gif_export_settings")
        mgr.register(self._width_slider, "gif_export_settings")
        mgr.register(self._height_slider, "gif_export_settings")
        mgr.register(self._preview_lbl, "gif_preview")
        mgr.register(self._scrubber, "gif_preview")
        mgr.register(self._btn_rewind, "gif_preview")
        mgr.register(self._btn_play, "gif_preview")
        mgr.register(self._btn_export, "gif_export")
        mgr.register(self._frame_diag_lbl, "gif_frame_diagnostics")
        mgr.register(self._import_status_lbl, "gif_import_status")
        mgr.register(self._import_detail_toggle_btn, "gif_import_details_toggle")
        mgr.register(self._import_copy_btn, "gif_import_details_copy")
        mgr.register(self._import_detail_box, "gif_import_status")
        for control, context in (
            (self._optimize_check,
             "Optimize GIF palette for smaller files; this can slow export and does not apply to WebP or APNG."),
            (self._loop_slider,
             "Set playback behavior: Once plays a single time, 0 loops forever, and a positive count repeats after the first play."),
            (self._width_slider,
             "Set the maximum exported GIF width in pixels; 0 leaves width unbounded and aspect ratio is preserved."),
            (self._height_slider,
             "Set the maximum exported GIF height in pixels; 0 leaves height unbounded and aspect ratio is preserved."),
            (self._preview_lbl,
             "Displays the assembled animation preview."),
            (self._scrubber,
             "Drag to select the GIF preview frame without changing timeline order."),
            (self._btn_rewind,
             "Return the GIF preview to its first frame."),
            (self._btn_play,
             "Toggle GIF preview playback; Space also starts or pauses playback."),
        ):
            control.setToolTip(context)
            control.setAccessibleDescription(context)

    def _editing_busy(self) -> bool:
        project = getattr(self, "_project", None)
        return bool(self._export_worker is not None or self._export_selecting
                    or self._importing or (project is not None and project._loading))

    def _text_control_focused(self) -> bool:
        focused = QApplication.focusWidget()
        return (focused is not None and self.isAncestorOf(focused)
                and isinstance(focused, (QLineEdit, QTextEdit, QPlainTextEdit,
                                         QAbstractSpinBox)))

    def _history_shortcut(self, redo: bool) -> None:
        if not self._text_control_focused():
            (self._redo if redo else self._undo)()

    def _capture_frame_state(self) -> _FrameState:
        items = {
            entry: item
            for i in range(self._frame_list.count())
            if (item := self._frame_list.item(i)) is not None
            if (entry := self._frame_list.entry_for_item(item)) is not None
        }
        current = self._frame_list.currentItem()
        return _FrameState(
            tuple(self._frames), tuple(entry.delay_ms for entry in self._frames),
            tuple((items[entry].text(), items[entry].toolTip())
                  for entry in self._frames),
            tuple(
                entry for item in self._frame_list.selectedItems()
                if (entry := self._frame_list.entry_for_item(item)) is not None
            ),
            self._frame_list.entry_for_item(current),
            self._frames[self._preview_idx] if 0 <= self._preview_idx < len(self._frames) else None,
        )

    def _restore_frame_state(self, state: _FrameState) -> None:
        self._history_restoring = True
        self._frame_list.blockSignals(True)
        try:
            self._frame_list.clear()
            self._frames = list(state.frames)
            for entry, delay, (label, tooltip) in zip(state.frames, state.delays, state.labels):
                entry.delay_ms = delay
                item = QListWidgetItem(label)
                item.setToolTip(tooltip)
                item.setIcon(QIcon(entry.thumbnail(_THUMB_W, _THUMB_H)))
                self._frame_list.set_entry(item, entry)
                self._frame_list.addItem(item)
                if entry is state.current:
                    self._frame_list.setCurrentItem(
                        item, QItemSelectionModel.SelectionFlag.NoUpdate
                    )
            for index, entry in enumerate(state.frames):
                self._frame_list.item(index).setSelected(entry in state.selected)
            self._preview_idx = (state.frames.index(state.preview)
                                 if state.preview in state.frames else 0)
        finally:
            self._frame_list.blockSignals(False)
            self._history_restoring = False
        self._on_selection_changed(self._frame_list.currentRow(), update_preview=False)
        self._update_count()
        self._update_scrubber()
        self._update_preview_frame()

    def _record_frame_edit(self, label: str, before: _FrameState) -> None:
        if self._history_restoring:
            return
        after = self._capture_frame_state()
        if before.frames == after.frames and before.delays == after.delays:
            return
        self._undo_stack.append(_FrameEdit(label, before, after))
        self._redo_stack.clear()
        self._history_entries.update(before.frames)
        self._history_entries.update(after.frames)
        self._trim_frame_history()
        self._release_unused_history()
        self._update_history_controls()

    def _retained_frame_pixel_count(self) -> int:
        retained = set(self._frames) | self._history_entries
        return sum(entry._pil.width * entry._pil.height for entry in retained)

    def _trim_frame_history(self) -> None:
        while len(self._undo_stack) + len(self._redo_stack) > _HISTORY_LIMIT:
            (self._undo_stack or self._redo_stack).pop(0)
        # Bound history-only pixels, not the user's live timeline. Commands keep
        # references and timing metadata; they never duplicate image buffers.
        while self._undo_stack or self._redo_stack:
            retained = {entry for edit in self._undo_stack + self._redo_stack
                        for state in (edit.before, edit.after) for entry in state.frames}
            pixels = sum(entry._pil.width * entry._pil.height
                         for entry in retained.difference(self._frames))
            if pixels <= _HISTORY_PIXEL_LIMIT:
                break
            (self._undo_stack or self._redo_stack).pop(0)

    def _release_unused_history(self) -> None:
        retained = set(self._frames)
        for edit in self._undo_stack + self._redo_stack:
            retained.update(edit.before.frames)
            retained.update(edit.after.frames)
        for entry in self._history_entries - retained:
            entry.close()
        self._history_entries.intersection_update(retained)

    def _reset_frame_history(self) -> None:
        self._delay_gesture = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._release_unused_history()
        self._update_history_controls()

    def _release_frames(self) -> None:
        self._history_entries.update(self._frames)
        self._frames.clear()
        self._frame_list.clear()
        self._reset_frame_history()
        self._preview_idx = 0
        self._update_count()
        self._update_scrubber()
        self._update_preview_frame()

    def _update_history_controls(self) -> None:
        busy = self._editing_busy()
        for button, stack, verb in (
            (self._btn_undo, self._undo_stack, "Undo"),
            (self._btn_redo, self._redo_stack, "Redo"),
        ):
            button.setEnabled(bool(stack) and not busy)
            action = f"{verb}: {stack[-1].label}" if stack else f"Nothing to {verb.lower()}"
            button.setToolTip(action + "\n" + button.accessibleDescription())

    def _undo(self) -> None:
        self._move_frame_history(False)

    def _redo(self) -> None:
        self._move_frame_history(True)

    def _move_frame_history(self, redo: bool) -> None:
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        source, target = ((self._redo_stack, self._undo_stack) if redo
                          else (self._undo_stack, self._redo_stack))
        if source:
            edit = source.pop()
            self._restore_frame_state(edit.after if redo else edit.before)
            target.append(edit)
            self._trim_frame_history()
            self._release_unused_history()
            self.status_notice.emit(f"GIF Builder: {'Redid' if redo else 'Undid'} {edit.label}", 4000)
        self._update_history_controls()

    def _begin_delay_gesture(self) -> None:
        if not self._editing_busy():
            self._delay_gesture = self._capture_frame_state()

    def _finish_delay_gesture(self) -> None:
        before, self._delay_gesture = self._delay_gesture, None
        if before is not None:
            self._record_frame_edit("Frame delay", before)

    def _sync_frames_from_list(self) -> None:
        """Rebuild ``self._frames`` from current list-widget item order."""
        if self._history_restoring:
            return
        if self._editing_busy():
            self._restore_frame_state(self._capture_frame_state())
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        preview_entry = (
            self._frames[self._preview_idx]
            if 0 <= self._preview_idx < len(self._frames) else None
        )
        self._frames = []
        for i in range(self._frame_list.count()):
            entry = self._frame_list.entry_for_item(self._frame_list.item(i))
            if entry is not None:
                self._frames.append(entry)
        for index, entry in enumerate(self._frames):
            if entry is preview_entry:
                self._preview_idx = index
                break
        self._on_selection_changed(self._frame_list.currentRow(), update_preview=False)
        self._update_scrubber()
        self._update_preview_frame()
        self._record_frame_edit("Reorder frames", before)

    def _move_selected_frame(self, offset: int) -> None:
        if self._editing_busy():
            return
        row = self._frame_list.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self._frame_list.count():
            return
        destination = target if target < row else target + 1
        self._frame_list.model().moveRows(
            QModelIndex(), row, 1, QModelIndex(), destination
        )

    def _slice_sprite_frame(self) -> None:
        if self._editing_busy():
            return
        entry = self._frame_list.entry_for_item(self._frame_list.currentItem())
        if entry not in self._frames:
            QMessageBox.information(self, "Sprite Sheet", "Add and select a sheet frame first.")
            return
        self._export_selecting = True
        try:
            columns, ok = QInputDialog.getInt(self, "Slice Sprite Sheet", "Columns:", 1, 1, 256)
            if not ok:
                return
            rows, ok = QInputDialog.getInt(self, "Slice Sprite Sheet", "Rows:", 1, 1, 256)
            if not ok:
                return
            capacity = columns * rows
            if capacity > 256:
                QMessageBox.warning(self, "Sprite Sheet", "The slice grid is limited to 256 cells.")
                return
            count, ok = QInputDialog.getInt(
                self, "Slice Sprite Sheet", "Frames to import (row-major):",
                capacity, 1, capacity,
            )
            if not ok:
                return
            try:
                grid = validate_sprite_sheet_grid(
                    columns, rows, count, sheet_width=entry._pil.width,
                    sheet_height=entry._pil.height, max_pixels=MAX_TOTAL_PIXELS,
                )
                pixels = grid.sprite_width * grid.sprite_height * count
                if self._retained_frame_pixel_count() + pixels > MAX_TOTAL_PIXELS:
                    raise ValueError("Sliced frames would exceed the project pixel limit.")
                snapshot = entry._pil.copy()
            except Exception as exc:
                QMessageBox.warning(self, "Sprite Sheet", str(exc))
                return
        finally:
            self._export_selecting = False
        self._finish_delay_gesture()
        self._sprite_before = self._capture_frame_state()
        self._sprite_source = entry
        self._importing = True
        self._update_history_controls()
        self._sprite_content_enabled = self._export_content.isEnabled()
        self._export_content.setEnabled(False)
        worker = self._sprite_worker = _SpriteSliceWorker(snapshot, columns, rows, count, self)
        progress = self._sprite_progress = QProgressDialog(
            "Slicing sprite sheet…", "Cancel", 0, 0, self
        )
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.setAutoClose(False)
        progress.canceled.connect(worker.cancel)
        worker.finished.connect(self._sprite_slice_finished)
        progress.show()
        worker.start()

    def _sprite_slice_finished(self) -> None:
        worker = self._sprite_worker
        images = worker.frames
        worker.frames = ()
        entry = self._sprite_source
        progress = self._sprite_progress
        cancelled = progress.wasCanceled() or worker._cancel.is_set()
        progress.close()
        progress.deleteLater()
        self._sprite_worker = None
        self._export_content.setEnabled(self._sprite_content_enabled)
        self._importing = False
        try:
            if cancelled or self._close_after_import:
                for image in images:
                    image.close()
            elif worker.error:
                QMessageBox.warning(self, "Sprite Sheet", worker.error)
            else:
                entries = []
                items = []
                try:
                    for index, image in enumerate(images):
                        frame = _FrameEntry(entry.source_path, index, image, entry.delay_ms,
                                            entry.source_delay_ms, "sprite sheet")
                        frame.source_delay_ms = entry.source_delay_ms
                        entries.append(frame)
                        item = QListWidgetItem(f"{Path(entry.source_path).stem}\n[slice {index + 1}]")
                        item.setToolTip(f"{entry.source_path}\nSprite slice {index + 1} / {len(images)}")
                        item.setIcon(QIcon(frame.thumbnail(_THUMB_W, _THUMB_H)))
                        self._frame_list.set_entry(item, frame)
                        items.append(item)
                except Exception:
                    for image in images:
                        image.close()
                    raise
                self._frame_list.blockSignals(True)
                try:
                    self._frames.extend(entries)
                    for item in items:
                        self._frame_list.addItem(item)
                except Exception:
                    self._frame_list.blockSignals(False)
                    self._restore_frame_state(self._sprite_before)
                    for image in images:
                        image.close()
                    raise
                finally:
                    self._frame_list.blockSignals(False)
                self._update_count()
                self._update_scrubber()
                self._update_preview_frame()
                self._record_frame_edit("Slice sprite sheet", self._sprite_before)
        except Exception as exc:
            QMessageBox.warning(self, "Sprite Sheet", str(exc))
        finally:
            self._update_history_controls()
            worker.deleteLater()
            if self._close_after_import:
                self._close_after_import = False
                QTimer.singleShot(0, self.close)

    def _export_sprite_sheet(self) -> None:
        if self._editing_busy():
            return
        if not self._frames:
            QMessageBox.information(self, "Sprite Sheet", "Add frames to export first.")
            return
        self._finish_delay_gesture()
        self._export_selecting = True
        try:
            count = len(self._frames)
            if count > 4096:
                QMessageBox.warning(self, "Sprite Sheet", "A sheet can contain at most 4096 cells.")
                return
            columns, ok = QInputDialog.getInt(
                self, "Export Sprite Sheet", "Columns:", min(count, 8), 1, count
            )
            if not ok:
                return
            rows = (count + columns - 1) // columns
            try:
                size = self._frames[0]._pil.size
                if any(frame._pil.size != size for frame in self._frames):
                    raise ValueError("All frames must have identical dimensions.")
                validate_sprite_sheet_grid(columns, rows, count, sprite_width=size[0],
                                           sprite_height=size[1], max_pixels=MAX_TOTAL_PIXELS)
                if columns * rows * size[0] * size[1] > MAX_TOTAL_PIXELS:
                    raise ValueError("The sheet exceeds the project pixel limit.")
            except Exception as exc:
                QMessageBox.warning(self, "Sprite Sheet", str(exc))
                return
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Export Sprite Sheet (new file only)", "sprites.png",
                "PNG Files (*.png)", options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if not chosen:
                return
            destination = chosen if chosen.lower().endswith(".png") else chosen + ".png"
            if os.path.lexists(destination):
                QMessageBox.warning(self, "Destination Exists", "Choose a new PNG filename; no files were changed.")
                return
        finally:
            self._export_selecting = False
        worker = _SpriteExportWorker(_SpriteExportSettings(destination, columns, rows), self)
        self._start_export_worker(worker, tuple((frame._pil, 0) for frame in self._frames),
                                  "Copying sprite frames…")

    def _selected_frame_entries(self) -> list[_FrameEntry]:
        selected = {
            self._frame_list.entry_for_item(item)
            for item in self._frame_list.selectedItems()
        }
        return [entry for entry in self._frames if entry in selected]

    def _duplicate_selected(self) -> None:
        selected = self._selected_frame_entries()
        if selected:
            self._copy_frames(selected, ping_pong=False)

    def _ping_pong_frames(self) -> None:
        if len(self._frames) >= 3:
            self._copy_frames(list(reversed(self._frames[1:-1])), ping_pong=True)

    def _copy_frames(self, sources: list[_FrameEntry], *, ping_pong: bool) -> None:
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        pixels = sum(entry._pil.width * entry._pil.height for entry in sources)
        if self._retained_frame_pixel_count() + pixels > MAX_TOTAL_PIXELS:
            QMessageBox.warning(self, "Frame limit", "Duplicating these frames would exceed the project pixel limit.")
            return
        before = self._capture_frame_state()
        copies = []
        try:
            for entry in sources:
                copy = _FrameEntry(
                    entry.source_path, entry.frame_index, entry._pil.copy(),
                    entry.delay_ms, entry.source_delay_ms, entry.source_kind,
                )
                copy.source_delay_ms = entry.source_delay_ms
                copies.append(copy)
        except Exception as exc:
            for entry in copies:
                entry.close()
            QMessageBox.warning(self, "Duplicate frames", f"Could not duplicate frames: {exc}")
            return
        labels = dict(zip(before.frames, before.labels))
        copied_labels = [labels[entry] for entry in sources]
        if ping_pong:
            frames = before.frames + tuple(copies)
            frame_labels = before.labels + tuple(copied_labels)
            selected = before.selected
            current = before.current
        else:
            copy_by_source = dict(zip(sources, copies))
            frames = tuple(item for entry in before.frames
                           for item in ((entry, copy_by_source[entry])
                                        if entry in copy_by_source else (entry,)))
            labels.update(zip(copies, copied_labels))
            frame_labels = tuple(labels[entry] for entry in frames)
            selected = tuple(copies)
            current = copy_by_source.get(before.current, copies[0])
        state = _FrameState(frames, tuple(entry.delay_ms for entry in frames),
                            frame_labels, selected, current, before.preview)
        self._restore_frame_state(state)
        self._record_frame_edit("Ping-pong frames" if ping_pong else "Duplicate frames", before)

    def _reverse_frames(self) -> None:
        if self._editing_busy() or len(self._frames) < 2:
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        state = _FrameState(tuple(reversed(before.frames)), tuple(reversed(before.delays)),
                            tuple(reversed(before.labels)), before.selected,
                            before.current, before.preview)
        self._restore_frame_state(state)
        self._record_frame_edit("Reverse frames", before)

    def _remove_selected(self) -> None:
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        rows = sorted(
            {self._frame_list.row(item) for item in self._frame_list.selectedItems()},
            reverse=True,
        )
        playing = self._preview_timer.isActive()
        preview_idx = self._preview_idx
        for row in rows:
            if 0 <= row < len(self._frames):
                del self._frames[row]
            self._frame_list.takeItem(row)
        if playing and rows:
            self._preview_idx = min(
                preview_idx - sum(row < preview_idx for row in rows),
                max(0, len(self._frames) - 1),
            )
        self._update_count()
        self._update_scrubber()
        self._on_selection_changed(self._frame_list.currentRow())
        self._update_preview_frame(restart_timer=playing and preview_idx in rows)
        self._record_frame_edit("Remove frames", before)

    def _clear_all(self) -> None:
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        self._frames.clear()
        self._frame_list.clear()
        self._update_count()
        self._update_scrubber()
        self._update_preview_frame()
        self._record_frame_edit("Clear frames", before)

    def _update_count(self) -> None:
        n = len(self._frames)
        source_count = len({path for path in (_frame_source_path(entry) for entry in self._frames) if path})
        extra = f"  •  {source_count} source{'s' if source_count != 1 else ''}" if source_count else ""
        self._frame_count_lbl.setText(f"{n} frame{'s' if n != 1 else ''}{extra}")
        self.queue_status_changed.emit(self.get_queue_status_text())

    def get_queue_status_text(self) -> str:
        n = len(self._frames)
        source_count = len({path for path in (_frame_source_path(entry) for entry in self._frames) if path})
        if n <= 0:
            return ""
        parts = [f"{n} frame{'s' if n != 1 else ''}"]
        selected_count = len(self._frame_list.selectedItems())
        if selected_count:
            parts.append(f"{selected_count} selected")
        if source_count:
            parts.append(f"{source_count} source{'s' if source_count != 1 else ''}")
        return "🎞 GIF Builder: " + "  •  ".join(parts)

    def _status_bar_import_summary(self) -> str:
        text = self._import_status_lbl.text().strip()
        if not text or text.lower().startswith("ready:"):
            return ""
        if text.startswith("Import summary: "):
            return "import " + text[len("Import summary: "):]
        return text

    def get_status_bar_text(self) -> str:
        summary = self.get_queue_status_text()
        extras = []
        import_summary = self._status_bar_import_summary()
        if self._frames:
            preview = self._preview_frame_lbl.text().strip()
            if preview and preview != "0 / 0":
                extras.append(f"preview {preview}")
            if self._preview_timer.isActive():
                extras.append("playing")
            if import_summary:
                extras.append(import_summary)
        if import_summary and import_summary not in extras:
            extras.append(import_summary)
        if extras:
            summary += "  •  " + "  •  ".join(extras)
        return summary

    def _refresh_session_status(self, *_args) -> None:
        self._session_status_lbl.clear()
        self._next_step_lbl.clear()

    def _apply_import_detail_visibility(self) -> None:
        detail = self._import_detail_box.toPlainText().strip()
        has_detail = bool(detail)
        expanded = bool(has_detail and self._import_detail_expanded)
        self._import_detail_box.setVisible(expanded)
        self._import_detail_toggle_btn.setVisible(has_detail)
        self._import_copy_btn.setVisible(has_detail)
        self._import_copy_btn.setEnabled(has_detail)
        self._import_detail_toggle_btn.setText("Hide details" if expanded else "Show details")

    def _toggle_import_details(self) -> None:
        if not self._import_detail_box.toPlainText().strip():
            return
        self._import_detail_expanded = not self._import_detail_expanded
        self._apply_import_detail_visibility()

    def _copy_import_details(self) -> None:
        detail = self._import_detail_box.toPlainText().strip()
        if not detail:
            return
        summary = self._import_status_lbl.text().strip()
        payload = summary if not summary else f"{summary}\n\n{detail}"
        QApplication.clipboard().setText(payload)
        self.status_notice.emit("GIF Builder: copied import diagnostics", 4000)

    def _set_import_status(self, message: str, *, detail: str = "", tone: str = "neutral") -> None:
        from ._ui_utils import set_status_tone

        rendered = str(message or "").strip()
        if rendered.lower() == "ready" or rendered.lower().startswith("ready:"):
            rendered = ""
        self._import_status_lbl.setText(rendered)
        self._import_status_lbl.setVisible(bool(rendered))
        set_status_tone(self._import_status_lbl, tone)
        self._import_status_lbl.setToolTip(detail or rendered)
        detail = str(detail or "").strip()
        self._import_detail_box.setPlainText(detail)
        if not detail:
            self._import_detail_expanded = False
        elif tone in {"warning", "error"}:
            self._import_detail_expanded = True
        self._apply_import_detail_visibility()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _set_next_step_text(self, text: str, *, tone: str = "neutral") -> None:
        from ._ui_utils import set_status_tone

        self._next_step_lbl.clear()
        self._next_step_lbl.hide()
        set_status_tone(self._next_step_lbl, tone)
        self._refresh_session_status()

    def _update_import_status(
        self,
        *,
        attempted: int,
        loaded_sources: int,
        added_frames: int,
        recovered: list[tuple[str, str]],
        failures: list[tuple[str, str]],
        skipped: list[str],
        loaded_details: list[str],
        source_type_counts: dict[str, int],
        frame_size_counts: dict[str, int],
        alpha_source_count: int,
        largest_frame: tuple[int, int],
    ) -> None:
        if attempted <= 0:
            self._set_import_status("")
            self._set_next_step_text("")
            return
        parts = [
            f"Loaded {loaded_sources} source{'s' if loaded_sources != 1 else ''}",
            f"{added_frames} frame{'s' if added_frames != 1 else ''}",
        ]
        if recovered:
            parts.append(f"{len(recovered)} recovered")
        if failures:
            parts.append(f"{len(failures)} failed")
        if skipped:
            parts.append(f"{len(skipped)} skipped")
        if source_type_counts:
            parts.append(_summarize_count_buckets(source_type_counts, limit=2))
        if len(frame_size_counts) > 1:
            parts.append(f"{len(frame_size_counts)} frame sizes")
        if alpha_source_count > 0:
            parts.append(f"{alpha_source_count} alpha source{'s' if alpha_source_count != 1 else ''}")
        tone = "success" if loaded_sources and not failures and not skipped else "warning" if loaded_sources else "error"
        detail_lines = []
        if recovered:
            detail_lines.append(
                "Recovery fallbacks used:\n  " + "\n  ".join(f"{name}: {note}" for name, note in recovered)
            )
        if loaded_details:
            loaded_lines = loaded_details[:10]
            if len(loaded_details) > len(loaded_lines):
                loaded_lines.append(f"…and {len(loaded_details) - len(loaded_lines)} more source(s).")
            detail_lines.append("Loaded sources:\n  " + "\n  ".join(loaded_lines))
        if source_type_counts:
            detail_lines.append(
                "Source types: "
                + ", ".join(f"{kind} ×{count}" for kind, count in sorted(source_type_counts.items()))
            )
        if frame_size_counts:
            detail_lines.append("Frame sizes: " + _summarize_count_buckets(frame_size_counts, limit=4))
        if largest_frame[0] > 0 and largest_frame[1] > 0:
            detail_lines.append(f"Largest imported frame: {largest_frame[0]}×{largest_frame[1]}")
        if alpha_source_count > 0:
            detail_lines.append(
                f"Alpha-capable sources: {alpha_source_count} / {loaded_sources or max(1, alpha_source_count)}"
            )
        if failures:
            grouped: dict[str, int] = {}
            for name, detail in failures:
                category = _classify_import_failure(name, detail)
                grouped[category] = grouped.get(category, 0) + 1
            detail_lines.append(
                "Failure types: "
                + ", ".join(f"{category} ×{count}" for category, count in grouped.items())
            )
            detail_lines.append(
                "Failure guidance:\n  "
                + "\n  ".join(f"{category}: {_import_failure_guidance(category)}" for category in grouped)
            )
            detail_lines.append(
                "Import failures:\n  " + "\n  ".join(f"{name}: {detail}" for name, detail in failures)
            )
        if skipped:
            detail_lines.append("Skipped or cancelled files:\n  " + "\n  ".join(skipped))
        summary = "Import summary: " + "  •  ".join(parts)
        self._set_import_status(summary, detail="\n\n".join(detail_lines), tone=tone)
        self._set_next_step_text(
            _gif_import_next_step_text(
                loaded_sources=loaded_sources,
                recovered=recovered,
                failures=failures,
                skipped=skipped,
            ),
            tone=tone,
        )
        self.status_notice.emit(f"GIF Builder: {summary}", 7000)

    def _update_frame_diagnostics(self) -> None:
        total = len(self._frames)
        if total <= 0:
            self._frame_diag_lbl.setText(
                "Frame diagnostics: add or select media to inspect frame size, source, and timing."
            )
            self._frame_diag_lbl.setToolTip(self._frame_diag_lbl.text())
            return
        row = max(0, min(self._preview_idx, total - 1))
        entry = self._frames[row]
        source_path = _frame_source_path(entry)
        source_name = os.path.basename(source_path) if source_path else "unknown source"
        width, height = entry._pil.size
        effective_delay = entry.delay_ms if entry.delay_ms is not None else self._delay_slider.value()
        alpha = "yes" if "A" in entry._pil.getbands() else "no"
        source_frames = sum(1 for candidate in self._frames if _frame_source_path(candidate) == source_path)
        source_kind = entry.source_kind or _frame_source_kind(source_path, source_frames)
        export_w, export_h = _scaled_size_for_export(
            (width, height),
            self._width_slider.value(),
            self._height_slider.value(),
        )
        if entry.delay_ms is None:
            timing_mode = "global timing"
        elif entry.source_delay_ms is not None and entry.delay_ms == entry.source_delay_ms:
            timing_mode = "source timing"
        elif entry.source_delay_ms is None:
            timing_mode = "per-frame override"
        else:
            timing_mode = "per-frame override"
        details = (
            f"Frame diagnostics: {source_name}  •  {source_kind} source  •  preview frame {row + 1}/{total}  •  "
            f"source frame {entry.frame_index + 1}"
        )
        if source_frames > 1:
            details += f"/{source_frames}"
        details += f"  •  {width}×{height}  •  {effective_delay} ms ({timing_mode})  •  alpha={alpha}"
        if export_w > 0 and export_h > 0:
            details += f"  •  export {export_w}×{export_h}"
            if (export_w, export_h) != (width, height):
                details += " (resized)"
        self._frame_diag_lbl.setText(details)
        tooltip = details if not source_path else f"{source_path}\n{details}"
        self._frame_diag_lbl.setToolTip(tooltip)

    # ------------------------------------------------------------------
    # Per-frame delay override (slider-based)
    # ------------------------------------------------------------------

    def _timing_control_entry(self) -> Optional[_FrameEntry]:
        current = self._frame_list.currentItem()
        if current is not None and current.isSelected():
            return self._frame_list.entry_for_item(current)
        selected = self._selected_frame_entries()
        return selected[0] if selected else None

    def _on_selection_changed(self, row: int, *, update_preview: bool = True) -> None:
        self._finish_delay_gesture()
        self._btn_move_frame_up.setEnabled(0 < row < self._frame_list.count())
        self._btn_move_frame_down.setEnabled(
            0 <= row < self._frame_list.count() - 1
        )
        entry = self._timing_control_entry()
        self._pf_check.setEnabled(entry is not None)
        if entry is None:
            self._pf_check.blockSignals(True)
            self._pf_check.setChecked(False)
            self._pf_check.blockSignals(False)
            self._pf_slider.setEnabled(False)
            self._update_frame_diagnostics()
            return
        # Show the selected frame in the preview when playback is not running (item 39)
        if update_preview and 0 <= row < len(self._frames) and not self._preview_timer.isActive():
            self._preview_idx = row
            self._update_scrubber()
            self._update_preview_frame()
        delay = entry.delay_ms
        self._pf_check.blockSignals(True)
        self._pf_slider.blockSignals(True)
        self._pf_check.setChecked(delay is not None)
        val = delay if delay is not None else self._delay_slider.value()
        self._pf_slider.setMaximum(max(3000, val))
        self._pf_slider.setValue(max(10, val))
        self._pf_val_lbl.setText(f"{self._pf_slider.value()} ms")
        self._pf_slider.setEnabled(delay is not None)
        self._pf_check.blockSignals(False)
        self._pf_slider.blockSignals(False)
        self._update_frame_diagnostics()

    def _on_pf_check(self, checked: bool) -> None:
        if self._editing_busy():
            self._on_selection_changed(self._frame_list.currentRow(), update_preview=False)
            return
        self._finish_delay_gesture()
        before = self._capture_frame_state()
        self._pf_slider.setEnabled(checked and self._timing_control_entry() is not None)
        for entry in self._selected_frame_entries():
            entry.delay_ms = self._pf_slider.value() if checked else None
        if not checked:
            self._sync_inherited_delay_control()
        self._sync_preview_delay()
        self._update_frame_diagnostics()
        self._record_frame_edit("Frame delay override", before)

    def _on_pf_slider_changed(self, value: int) -> None:
        if self._editing_busy():
            self._on_selection_changed(self._frame_list.currentRow(), update_preview=False)
            return
        before = self._capture_frame_state()
        self._pf_val_lbl.setText(f"{value} ms")
        if self._pf_check.isChecked():
            for entry in self._selected_frame_entries():
                entry.delay_ms = value
        self._sync_preview_delay()
        self._update_frame_diagnostics()
        if self._delay_gesture is None:
            self._record_frame_edit("Frame delay", before)

    # ------------------------------------------------------------------
    # Global delay slider
    # ------------------------------------------------------------------

    def _on_delay_changed(self, value: int) -> None:
        self._delay_val_lbl.setText(f"{value} ms")
        self._sync_inherited_delay_control()
        self._sync_preview_delay()
        self._update_frame_diagnostics()

    def _sync_inherited_delay_control(self) -> None:
        entry = self._timing_control_entry()
        if entry is not None and entry.delay_ms is None:
            self._pf_slider.blockSignals(True)
            self._pf_slider.setValue(self._delay_slider.value())
            self._pf_slider.blockSignals(False)
            self._pf_val_lbl.setText(f"{self._pf_slider.value()} ms")

    # ------------------------------------------------------------------
    # Preview / transport
    # ------------------------------------------------------------------

    def _update_scrubber(self) -> None:
        total = len(self._frames)
        self._scrubber.blockSignals(True)
        self._scrubber.setRange(0, max(0, total - 1))
        self._scrubber.setValue(min(self._preview_idx, max(0, total - 1)))
        self._scrubber.blockSignals(False)

    def _on_scrub(self, value: int) -> None:
        self._preview_idx = value
        self._update_preview_frame(restart_timer=True)

    def _rewind(self) -> None:
        self._preview_idx = 0
        self._update_scrubber()
        self._update_preview_frame(restart_timer=True)

    def _on_play_toggled(self, playing: bool) -> None:
        if playing:
            if len(self._frames) < 2:
                self._btn_play.setChecked(False)
                return
            self._preview_timer.start(self._current_preview_delay())
            self._btn_play.setText("⏸  Pause")
        else:
            self._preview_timer.stop()
            self._btn_play.setText("▶  Play")
        self._update_preview_frame()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _current_preview_delay(self) -> int:
        delay = self._delay_slider.value()
        if self._frames:
            entry = self._frames[max(0, min(self._preview_idx, len(self._frames) - 1))]
            if entry.delay_ms is not None:
                delay = entry.delay_ms
        return max(10, delay)

    def _sync_preview_delay(self) -> None:
        delay = self._current_preview_delay()
        # setInterval restarts an active timer, even when the value is unchanged.
        if self._preview_timer.isActive() and self._preview_timer.interval() != delay:
            self._preview_timer.setInterval(delay)

    def _advance_preview(self) -> None:
        if not self._frames:
            self._preview_timer.stop()
            self._btn_play.setChecked(False)
            return
        self._preview_idx = (self._preview_idx + 1) % len(self._frames)
        self._scrubber.blockSignals(True)
        self._scrubber.setValue(self._preview_idx)
        self._scrubber.blockSignals(False)
        self._update_preview_frame()

    def _update_preview_frame(self, *, restart_timer: bool = False) -> None:
        total = len(self._frames)
        self._btn_play.setEnabled(total >= 2)
        self._btn_rewind.setEnabled(total > 0)
        self._scrubber.setEnabled(total > 1)
        if total < 2:
            self._preview_timer.stop()
            self._btn_play.setChecked(False)
        elif self._preview_timer.isActive():
            if restart_timer:
                self._preview_timer.start(self._current_preview_delay())
            else:
                self._sync_preview_delay()
        if total == 0:
            self._preview_lbl.setText("(no frames yet)")
            self._preview_frame_lbl.setText("0 / 0")
            self._update_frame_diagnostics()
            self.queue_status_changed.emit(self.get_queue_status_text())
            return
        self._preview_idx = max(0, min(self._preview_idx, total - 1))
        entry = self._frames[self._preview_idx]
        pix = entry.thumbnail(
            max(60, self._preview_lbl.width() - 8),
            max(60, self._preview_lbl.height() - 8),
        )
        if self._onion_check.isChecked() and total > 1 and not self._preview_timer.isActive():
            previous = self._frames[(self._preview_idx - 1) % total].thumbnail(
                max(60, self._preview_lbl.width() - 8),
                max(60, self._preview_lbl.height() - 8),
            )
            pix = pix.copy()
            painter = QPainter(pix)
            painter.setOpacity(0.3)
            painter.drawPixmap((pix.width() - previous.width()) // 2,
                               (pix.height() - previous.height()) // 2, previous)
            painter.end()
        self._preview_lbl.setPixmap(pix)
        self._preview_frame_lbl.setText(f"{self._preview_idx + 1} / {total}")
        self._update_frame_diagnostics()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview_frame()

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def is_exporting(self) -> bool:
        return self._export_worker is not None

    def request_export_cancel(self) -> None:
        if self._export_worker is not None:
            # Parent/application shutdown must not open a completion dialog,
            # even when publication has already made cancellation too late.
            self._close_after_export = True
        self._cancel_export()

    def _show_frame_context_menu(self, entry, position) -> None:
        if self._editing_busy() or entry not in self._frames:
            return
        source_frames = self._png_source_frames(entry)
        menu = QMenu(self._frame_list)
        frame_action = menu.addAction("Export This Frame as &PNG…")
        source_action = menu.addAction(
            f"Export &Source Frames as PNG… ({len(source_frames)} frames)"
        )
        source_action.setEnabled(bool(_png_source_identity(entry)))
        menu.setToolTipsVisible(True)
        source_action.setToolTip(
            "Export all retained frames from this source path, including repeated "
            "imports, in current timeline order. Original size and alpha are kept; "
            "removed frames are not restored. A new folder is required."
        )
        tooltip_manager = self._resolve_tooltip_mgr()
        if tooltip_manager is not None:
            tooltip_manager.register_menu_actions(menu, {
                frame_action: "gif_menu_export_frame",
                source_action: "gif_menu_export_source_frames",
            })
        action = menu.exec(position)
        if action is frame_action:
            self._export_png(entry)
        elif action is source_action:
            self._export_png(entry, sequence=True)
        menu.deleteLater()

    def _png_source_frames(self, entry):
        identity = _png_source_identity(entry)
        return [frame for frame in self._frames
                if identity and _png_source_identity(frame) == identity]

    def _export_png(self, entry, sequence=False) -> None:
        """PNG export is a copy operation: timeline, edits and project stay intact."""
        if self._editing_busy() or entry not in self._frames:
            return
        frames = self._png_source_frames(entry) if sequence else [entry]
        if not frames:
            return
        self._export_selecting = True
        try:
            if sequence:
                parent = QFileDialog.getExistingDirectory(
                    self, "Choose Parent Folder for PNG Frames (new subfolder)"
                )
                if not parent:
                    return
                stem = Path(_frame_source_path(entry)).stem or "source"
                destination = Path(parent) / f"{stem}-png-frames"
                suffix = 2
                while destination.exists():
                    destination = Path(parent) / f"{stem}-png-frames-{suffix}"
                    suffix += 1
                if QMessageBox.question(
                    self, "Export Source Frames",
                    f"Export {len(frames)} retained frame(s) in timeline order to a new folder:\n"
                    f"{destination}\n\nNative size and alpha are preserved. "
                    "Repeated imports are included; no existing files will be replaced.",
                    QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                ) != QMessageBox.StandardButton.Ok:
                    return
            else:
                chosen, _ = QFileDialog.getSaveFileName(
                    self, "Export Frame as PNG (new file only)",
                    f"{Path(_frame_source_path(entry)).stem}-frame-{entry.frame_index + 1}.png",
                    "PNG Files (*.png)",
                    options=QFileDialog.Option.DontConfirmOverwrite,
                )
                if not chosen:
                    return
                destination = Path(chosen if chosen.lower().endswith(".png") else chosen + ".png")
                if os.path.lexists(destination):
                    QMessageBox.warning(
                        self, "Destination Exists",
                        f"No files were changed. Choose a new PNG filename:\n{destination}",
                    )
                    return
        finally:
            self._export_selecting = False
        worker = _PngExportWorker(_PngExportSettings(str(destination), sequence), self)
        self._start_export_worker(
            worker, tuple((frame._pil, 0) for frame in frames), "Copying PNG frames…"
        )

    def _export(self) -> None:
        if self._editing_busy():
            return
        self._finish_delay_gesture()
        if not self._frames:
            QMessageBox.information(self, "No Frames", "Add at least one image first.")
            return

        output_format = self._format_combo.currentText().upper()
        extension = {"GIF": ".gif", "WEBP": ".webp", "APNG": ".png"}[output_format]
        display_format = {"GIF": "GIF", "WEBP": "WebP", "APNG": "APNG"}[output_format]
        self._export_selecting = True
        try:
            out_path, _ = QFileDialog.getSaveFileName(
                self, f"Save Animated {display_format}", f"animation{extension}",
                f"{display_format} Files (*{extension});;All Files (*)",
            )
            if not out_path:
                return
            chosen_path = out_path
            if not out_path.lower().endswith(extension):
                out_path += extension
            from ._ui_utils import confirm_normalized_save_path
            if not confirm_normalized_save_path(self, chosen_path, out_path):
                return
        finally:
            self._export_selecting = False
        self._btn_play.setChecked(False)

        settings = GifExportSettings(
            out_path, self._width_slider.value(), self._height_slider.value(),
            self._delay_slider.value(), self._loop_slider.value(),
            self._optimize_check.isChecked(),
            output_format=output_format,
        )
        worker = GifExportWorker(settings, self)
        self._start_export_worker(
            worker, tuple(
                (entry._pil, entry.delay_ms if entry.delay_ms is not None else settings.delay)
                for entry in self._frames
            ), f"Copying {display_format} frames…",
        )

    def _start_export_worker(self, worker, sources, label) -> None:
        self._btn_play.setChecked(False)
        self._export_worker = worker
        self._update_history_controls()
        self._export_canceling = False
        self._export_snapshot = []
        self._export_sources = sources
        self._export_copy_label = label
        self._export_content_enabled = self._export_content.isEnabled()
        self._export_content.setEnabled(False)
        self._export_shortcuts = [(shortcut, shortcut.isEnabled())
                                  for shortcut in self._shortcut_objects.values()]
        for shortcut, _ in self._export_shortcuts:
            shortcut.setEnabled(False)
        progress = QProgressDialog(label, "Cancel", 0, len(sources), self)
        # Non-modal setValue() does not pump a nested event loop.
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.setMinimumDuration(0)
        progress.setAutoReset(False)
        progress.setAutoClose(False)
        self._export_progress = progress
        progress.canceled.connect(self._cancel_export)
        worker.progress.connect(self._on_export_progress)
        worker.finished.connect(self._on_export_finished)
        progress.show()
        self._export_poll.start(25)
        QTimer.singleShot(0, self._copy_export_frame)

    def _copy_export_frame(self) -> None:
        """Yield between snapshot copies; all heavy transformations run off-thread."""
        worker = self._export_worker
        if worker is None:
            return
        self._poll_export_cancel()
        index = len(self._export_snapshot)
        if not self._export_canceling and index < len(self._export_sources):
            try:
                source, delay = self._export_sources[index]
                self._export_snapshot.append((source.copy(), delay))
                self._on_export_progress(index, f"{self._export_copy_label} {index + 1} / {len(self._export_sources)}")
            except Exception as exc:
                worker.outcome = "error"
                worker.error = str(exc)
                for frame, _ in self._export_snapshot:
                    frame.close()
                self._on_export_finished()
                return
            QTimer.singleShot(0, self._copy_export_frame)
            return
        worker.frames = tuple(self._export_snapshot)
        self._export_snapshot = []
        self._export_sources = ()
        worker.start()

    def _poll_export_cancel(self) -> None:
        # QProgressDialog.cancel() (as opposed to clicking Cancel) does not emit
        # canceled; also honor that path without touching widgets in the worker.
        if self._export_progress is not None and self._export_progress.wasCanceled():
            self._cancel_export()
        if self._export_canceling and self._export_progress is not None:
            self._export_progress.show()

    def _cancel_export(self) -> None:
        worker = self._export_worker
        if worker is None or self._export_progress is None or self._export_canceling or not worker.cancel():
            return
        self._export_canceling = True
        self._export_progress.setLabelText(
            "Cancelling export… Waiting for any active encoding to finish; output will be discarded."
        )
        self._export_progress.setCancelButton(None)
        # The native Cancel action hides its dialog before emitting canceled.
        QTimer.singleShot(0, self._show_canceling_export)

    def _show_canceling_export(self) -> None:
        if self._export_progress is not None:
            self._export_progress.show()

    def _on_export_progress(self, value: int, text: str) -> None:
        if self._export_progress is not None and not self._export_canceling:
            self._export_progress.setLabelText(text)
            self._export_progress.setValue(value)

    def _on_export_finished(self) -> None:
        worker = self._export_worker
        if worker is None:
            return
        settings = worker.settings
        outcome, error = worker.outcome, worker.error
        self._export_poll.stop()
        progress = self._export_progress
        self._export_progress = None
        progress.canceled.disconnect(self._cancel_export)
        progress.close()
        progress.deleteLater()
        self._export_content.setEnabled(self._export_content_enabled)
        for shortcut, enabled in self._export_shortcuts:
            shortcut.setEnabled(enabled)
        self._export_snapshot = []
        self._export_sources = ()
        # Native QThread.finished is emitted after run() and image cleanup.
        self._export_worker = None
        self._update_history_controls()
        worker.deleteLater()
        if isinstance(worker, _PngExportWorker):
            output_label = "Sprite sheet" if isinstance(worker, _SpriteExportWorker) else "PNG"
            if outcome == "success":
                self.status_notice.emit(f"{output_label} saved: {settings.output}", 8000)
                if not self._close_after_export:
                    QMessageBox.information(self, f"{output_label} Saved", f"{output_label} output saved to:\n{settings.output}")
            elif outcome == "error" and not self._close_after_export:
                QMessageBox.critical(self, f"{output_label} Export Error", f"Could not export {output_label}:\n{error}")
        elif outcome == "success":
            self._record_export_history(
                settings.output, delay_ms=settings.delay, loop=settings.loop,
                optimize=settings.optimize, resize=(settings.max_width, settings.max_height),
                output_format=settings.output_format,
            )
            self.exported.emit(settings.output)
            self.status_notice.emit(
                f"GIF Builder export saved: {Path(settings.output).name} ({len(self._frames)} frame(s))",
                8000,
            )
            if not self._close_after_export:
                QMessageBox.information(
                    self, f"{settings.output_format} Saved", f"Animated {settings.output_format} saved to:\n{settings.output}\n\n"
                    f"{len(self._frames)} frame(s), loop={_loop_display(settings.loop)}",
                )
        elif outcome == "error" and not self._close_after_export:
            QMessageBox.critical(self, f"{settings.output_format} Export Error",
                                 f"Could not export {settings.output_format}:\n{error}")
        self.export_finished.emit()
        if self._close_after_export:
            self._close_after_export = False
            self.close()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if hasattr(self, "_project"):
            self._project.resume_session()
        fit_dialog_to_screen(self)
        QTimer.singleShot(0, self._fit_to_screen)
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _fit_to_screen(self) -> None:
        fit_dialog_to_screen(self)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.queue_status_changed.emit("")

    def _has_closeable_project_content(self) -> bool:
        return bool(self._frames)

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:
        if self._importing:
            self._close_after_import = True
            if self._sprite_worker is not None:
                self._sprite_worker.cancel()
            event.ignore()
            return
        if self._export_worker is not None:
            self._close_after_export = True
            self._cancel_export()
            event.ignore()
            return
        if (hasattr(self, "_project") and self._has_closeable_project_content()
                and not self._project.allow_close(self.close)):
            event.ignore()
            return
        self._preview_timer.stop()
        self._release_frames()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        # Escape/reject/accept can bypass closeEvent on QDialog.
        if self._importing:
            self._close_after_import = True
            if self._sprite_worker is not None:
                self._sprite_worker.cancel()
            return
        if self._export_worker is not None:
            self._close_after_export = True
            self._cancel_export()
            return
        if (hasattr(self, "_project") and self._has_closeable_project_content()
                and not self._project.allow_close(lambda: self.done(result))):
            return
        self._preview_timer.stop()
        self._release_frames()
        super().done(result)
