"""
DropFileList – a QListWidget subclass that:
  • Accepts drag-and-drop of files / folders from the OS
  • Supports Delete key and right-click → Remove Selected / Select All / Open Containing Folder
  • Emits paths_dropped(list[str]) so the parent can do dedup/counting
  • Emits count_changed(int) whenever the item count changes
  • Shows 56×56 thumbnails lazily (only for visible rows) via a background
    loader queue – capable of handling 50,000+ files without lag or crashes
"""
import os
import threading
import logging
import subprocess
import time
from io import BytesIO
from collections import OrderedDict

from PyQt6 import sip
from PyQt6.QtCore import (
    Qt, QEvent, QPoint, pyqtSignal, QTimer, QSize, QRunnable, QThreadPool,
    QObject, pyqtSlot,
)
from PyQt6.QtGui import QAction, QIcon, QPixmap, QImage, QPainter, QColor, QFont
from PyQt6.QtWidgets import (
    QListWidget, QListWidgetItem, QMenu, QApplication, QStyledItemDelegate,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_THUMB_SIZE    = 56          # px – width & height of in-list thumbnail
_CACHE_MAX     = 600         # max thumbnails kept in memory
_BATCH_PER_TICK = 15         # max thumbs to enqueue per timer tick
_SCROLL_DEBOUNCE_MS = 220    # ms quiet time after scroll before loading thumbs
_LOAD_DEBOUNCE_MS   = 60     # ms between consecutive load ticks

# QEvent.Type.ScreenChangeInternal is not exposed by name in all PyQt6 builds.
# Resolve it once at import time to avoid AttributeError in changeEvent().
try:
    _SCREEN_CHANGE_INTERNAL: QEvent.Type = QEvent.Type.ScreenChangeInternal
except AttributeError:
    _SCREEN_CHANGE_INTERNAL = QEvent.Type(214)  # type: ignore[assignment]

# Thumbnail mode is disabled when the list has more items than this limit, to
# avoid excessive memory use.  The user can still toggle it off manually.
_THUMB_AUTO_DISABLE = 3000
_BROWSER_PATH_ROLE = Qt.ItemDataRole.UserRole + 1
_BROWSER_DIRECTORY_ROLE = Qt.ItemDataRole.UserRole + 2
_VIDEO_DECODERS = threading.BoundedSemaphore(2)
_BASE_TOOLTIP = (
    "Files queued for conversion.\n"
    "• Drag files/folders here from Explorer/Finder\n"
    "• Delete key or right-click → Remove Selected\n"
    "• Right-click → Thumbnails to toggle image previews"
)


def _open_video_thumbnail(path, size, cancel):
    """Decode a bounded first frame without creating GUI objects off-thread."""
    from PIL import Image
    from .video_tool import _get_ffmpeg_exe
    from src.core.runtime_validation import external_process_environment

    executable = _get_ffmpeg_exe()
    if not executable or cancel.is_set():
        raise ValueError("Video preview unavailable: ffmpeg not found or cancelled")
    deadline = time.monotonic() + 8
    while not _VIDEO_DECODERS.acquire(timeout=0.1):
        if cancel.is_set():
            raise ValueError("Video preview cancelled")
        if time.monotonic() >= deadline:
            raise TimeoutError("Video preview timed out")
    try:
        if cancel.is_set():
            raise ValueError("Video preview cancelled")
        process = subprocess.Popen(
            [executable, "-v", "error", "-protocol_whitelist", "file,pipe",
             "-i", path, "-map", "0:v:0", "-frames:v", "1", "-vf",
             f"scale={size}:{size}:force_original_aspect_ratio=decrease",
             "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=external_process_environment(),
        )
        try:
            while True:
                if cancel.is_set():
                    raise ValueError("Video preview cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Video preview timed out")
                try:
                    data, _ = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise ValueError("Video frame could not be decoded")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    finally:
        _VIDEO_DECODERS.release()
    if cancel.is_set():
        raise ValueError("Video preview cancelled")
    with Image.open(BytesIO(data)) as frame:
        frame.load()
        return frame.copy()


def _open_thumbnail_image(path, size, cancel):
    from .video_tool import _VIDEO_EXTS
    if os.path.splitext(path)[1].lower() in _VIDEO_EXTS:
        return _open_video_thumbnail(path, size, cancel)
    from src.core.file_converter import _open_image_for_preview
    return _open_image_for_preview(path, size)


# ---------------------------------------------------------------------------
# Thumbnail worker (runs one image per Runnable in a shared QThreadPool)
# ---------------------------------------------------------------------------

class _ThumbSignals(QObject):
    # Emits QImage instead of QIcon so the heavy QPixmap/QIcon objects are
    # always constructed on the main (GUI) thread.  QImage is safe to create
    # and pass across threads; QPixmap and QPainter on a QPixmap are not.
    loaded = pyqtSignal(str, QImage)  # path, composite QImage
    failed = pyqtSignal(str, str)  # path, reason
    loaded_for_generation = pyqtSignal(int, str, QImage)
    failed_for_generation = pyqtSignal(int, str, str)


class _ThumbRunnable(QRunnable):
    """QRunnable that loads one thumbnail and emits a signal when done.

    *cancel* is a :class:`threading.Event` shared with the owning
    :class:`DropFileList`.  If the list is cleared while this runnable is
    queued or running, the event is set and the runnable bails out early
    without emitting, saving CPU and avoiding work for items that no longer
    exist.

    *thumb_px* is the physical pixel size of the thumbnail cell (logical
    size × device-pixel-ratio).  The resulting pixmap has its
    ``devicePixelRatio`` set so Qt scales it correctly on HiDPI displays.
    """

    def __init__(self, path: str, signals: _ThumbSignals,
                 cancel: threading.Event, thumb_px: int = _THUMB_SIZE,
                 dpr: float = 1.0, generation: int | None = None):
        super().__init__()
        self._path = path
        self._signals = signals
        self._cancel = cancel
        self._thumb_px = thumb_px
        self._dpr = dpr
        self._generation = generation
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self):
        # Bail out immediately if the list was cleared before we started.
        if self._cancel.is_set():
            return
        img = None
        try:
            from PIL import Image
            img = _open_thumbnail_image(self._path, self._thumb_px, self._cancel)
            img.thumbnail((self._thumb_px, self._thumb_px), Image.LANCZOS)
            converted = img.convert("RGBA")
            img.close()
            img = converted
            data = img.tobytes("raw", "RGBA")
            qimg = QImage(data, img.width, img.height, img.width * 4,
                          QImage.Format.Format_RGBA8888)
            # Scale the image to fit within the physical thumbnail cell while
            # preserving its aspect ratio, then letterbox it into an exact
            # _thumb_px square transparent QImage.
            #
            # IMPORTANT: QPixmap and QPainter-on-QPixmap are NOT thread-safe —
            # they must only be used on the main (GUI) thread.  QImage and
            # QPainter-on-QImage are thread-safe for raster paint devices, so
            # we build the composite QImage here and let _on_thumb_loaded
            # (which runs on the main thread) convert it to a QIcon.
            phys = self._thumb_px
            scaled = qimg.scaled(
                phys, phys,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            # Create a transparent ARGB32 QImage for the letterbox composite.
            out = QImage(phys, phys, QImage.Format.Format_ARGB32_Premultiplied)
            out.fill(Qt.GlobalColor.transparent)
            painter = QPainter(out)
            if painter.isActive():
                painter.drawImage(
                    (phys - scaled.width()) // 2,
                    (phys - scaled.height()) // 2,
                    scaled,
                )
                painter.end()
            # Tag the image with the device-pixel ratio so Qt renders it at
            # the correct logical size on HiDPI / Retina displays.
            out.setDevicePixelRatio(self._dpr)
            # Final cancel check before emitting so we don't deliver the image
            # to a list that was cleared while the thumbnail was being built.
            if not self._cancel.is_set():
                try:
                    if self._generation is None:
                        self._signals.loaded.emit(self._path, out)
                    else:
                        self._signals.loaded_for_generation.emit(
                            self._generation, self._path, out)
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
        except Exception as exc:
            if not self._cancel.is_set():
                try:
                    reason = str(exc).strip() or "Unreadable image or thumbnail generation failed."
                    if self._generation is None:
                        self._signals.failed.emit(self._path, reason)
                    else:
                        self._signals.failed_for_generation.emit(
                            self._generation, self._path, reason)
                except RuntimeError:
                    pass
        finally:
            if img is not None:
                img.close()


# ---------------------------------------------------------------------------
# DropFileList
# ---------------------------------------------------------------------------

class _QueueItemDelegate(QStyledItemDelegate):
    """Display queue filenames without changing the paths used by callers."""

    def initStyleOption(self, option, index):  # noqa: N802
        super().initStyleOption(option, index)
        if index.data(_BROWSER_PATH_ROLE) is None:
            path = index.data(Qt.ItemDataRole.DisplayRole)
            if isinstance(path, str):
                name = os.path.basename(path) or path
                parent = os.path.basename(os.path.dirname(path))
                option.text = f"{name} — {parent}" if parent else name


class DropFileList(QListWidget):
    """QListWidget with built-in file drag-drop, remove support, and lazy
    thumbnails.  Tested up to 50,000 entries without UI lag."""

    paths_dropped = pyqtSignal(list)   # list[str] – new paths dragged in
    count_changed = pyqtSignal(int)    # emitted after any add/remove
    file_removed  = pyqtSignal()       # emitted when items are explicitly removed by the user
    list_cleared  = pyqtSignal()       # emitted when all items are cleared at once
    drag_entered  = pyqtSignal()       # emitted when files are first dragged over the list
    thumbnail_failed = pyqtSignal(str, str)  # path, reason
    thumbnail_status_changed = pyqtSignal(bool, int, int, int)  # paused, pending, failed, loaded
    thumbnails_auto_paused = pyqtSignal(int, int)  # item_count, threshold
    batch_import_completed = pyqtSignal(int, int, int)  # added, deduped, requested

    # Icon shown in the centre of the list when no files have been added yet
    _EMPTY_STATE_ICON = "📂"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setUniformItemSizes(True)   # critical for scroll performance
        self.setItemDelegate(_QueueItemDelegate(self))
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setMinimumHeight(160)
        self.setToolTip(_BASE_TOOLTIP)

        # Compute DPI-aware thumbnail dimensions once at construction time.
        # Qt uses logical pixels for setIconSize, but the pixmap backing each
        # icon must be created at physical pixels (logical × DPR) so thumbnails
        # stay sharp on HiDPI / Retina displays.
        self._dpr: float = self._current_dpr()
        self._thumb_px: int = max(1, round(_THUMB_SIZE * self._dpr))

        # Thumbnail state
        self._thumb_enabled: bool = True
        self._browser_entries = False
        self._thumb_cache: OrderedDict[str, QIcon] = OrderedDict()
        self._pending: set[str] = set()   # paths currently being loaded
        self._items_by_path: dict[str, QListWidgetItem] = {}
        self._reported_thumb_failures: set[str] = set()
        self._thumb_failure_reasons: OrderedDict[str, str] = OrderedDict()
        self._pool = QThreadPool.globalInstance()
        self._import_generation = 0
        self._thumb_generation = 0

        # Shared signals object (must live on the main thread)
        self._signals = _ThumbSignals()
        self._signals.loaded.connect(self._on_thumb_loaded)
        self._signals.failed.connect(self._on_thumb_failed)
        self._signals.loaded_for_generation.connect(self._on_generation_thumb_loaded)
        self._signals.failed_for_generation.connect(self._on_generation_thumb_failed)

        # Cancellation event shared with all _ThumbRunnable tasks.  When the
        # list is cleared, we retire the current event (set it so running
        # runnables bail out) and create a fresh one for future requests.
        self._cancel_event: threading.Event = threading.Event()

        # Scroll-debounce timer: wait for user to stop scrolling
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(_SCROLL_DEBOUNCE_MS)
        self._scroll_timer.timeout.connect(self._load_visible_thumbs)

        # Periodic tick to drip-feed items that need thumbnails
        self._load_tick = QTimer(self)
        self._load_tick.setInterval(_LOAD_DEBOUNCE_MS)
        self._load_tick.timeout.connect(self._load_visible_thumbs)

        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.itemSelectionChanged.connect(self._on_selection_changed)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.model().rowsInserted.connect(self._index_inserted_rows)
        self.model().rowsAboutToBeRemoved.connect(self._unindex_removed_rows)
        self.model().modelReset.connect(self._clear_item_index)

        # Set icon size (logical pixels – Qt scales to physical automatically)
        self.setIconSize(QSize(_THUMB_SIZE, _THUMB_SIZE))

    @staticmethod
    def _current_dpr() -> float:
        """Return the device-pixel ratio of the primary screen (≥ 1.0)."""
        screen = QApplication.primaryScreen()
        return screen.devicePixelRatio() if screen is not None else 1.0

    def changeEvent(self, event) -> None:  # noqa: N802
        """Refresh DPI-dependent thumbnail dimensions when the screen changes.

        Qt fires ``QEvent.Type.ScreenChangeInternal`` when the widget moves
        to a monitor with a different device-pixel ratio or when the user
        changes the system display-scale setting.  We invalidate the thumbnail
        cache and recalculate the physical pixel size so newly-loaded thumbs
        are sharp on the new display.
        """
        super().changeEvent(event)
        if event.type() == _SCREEN_CHANGE_INTERNAL:
            new_dpr = self._current_dpr()
            if new_dpr != self._dpr:
                self._dpr = new_dpr
                self._thumb_px = max(1, round(self.iconSize().width() * self._dpr))
                self._invalidate_thumbnails()
                # Re-queue visible rows so fresh sharp icons are loaded.
                QTimer.singleShot(200, self._load_visible_thumbs)

    # ------------------------------------------------------------------
    # Empty-state hint overlay
    # ------------------------------------------------------------------

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = self.viewport().rect()

            # Big icon
            icon_font = QFont(painter.font())
            icon_font.setPointSize(28)
            painter.setFont(icon_font)
            painter.setPen(QColor(128, 128, 128, 80))
            painter.drawText(
                rect.adjusted(0, 0, 0, -30),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                self._EMPTY_STATE_ICON,
            )

            # Hint text
            hint_font = QFont(painter.font())
            hint_font.setPointSize(9)
            painter.setFont(hint_font)
            painter.setPen(QColor(128, 128, 128, 120))
            painter.drawText(
                rect.adjusted(0, 40, 0, 0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                "Drop files or folders here\nor use the Add Files button",
            )
            painter.end()
            return
        summary = self._thumbnail_status_summary()
        if summary:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            hint_rect = self.viewport().rect().adjusted(10, 0, -10, -8)
            painter.setFont(QFont(painter.font().family(), 9))
            painter.setPen(QColor(255, 214, 102, 215))
            painter.drawText(
                hint_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                summary,
            )
            painter.end()

    # ------------------------------------------------------------------
    # Thumbnail helpers
    # ------------------------------------------------------------------

    def set_thumbnails_enabled(self, enabled: bool) -> None:
        """Enable or disable thumbnail loading."""
        self._thumb_enabled = enabled
        if enabled:
            self._scroll_timer.start()
        else:
            self._cancel_thumbnail_work()
        self._update_dynamic_tooltip()
        self._refresh_item_tooltips()
        self._emit_thumbnail_status_changed()

    def _on_scroll(self, _value: int) -> None:
        if self._thumb_enabled:
            self._scroll_timer.start()  # restart debounce

    def _on_selection_changed(self) -> None:
        self._update_dynamic_tooltip()
        self.viewport().update()

    def get_pending_thumbnail_count(self) -> int:
        return len(self._pending)

    def get_thumbnail_failures(self) -> dict[str, str]:
        return dict(self._thumb_failure_reasons)

    @staticmethod
    def _classify_thumbnail_failure(reason: str) -> str:
        text = (reason or "").strip().lower()
        if any(token in text for token in ("no such file", "not found", "missing")):
            return "missing"
        if any(token in text for token in ("memory", "too large", "megapixel")):
            return "memory"
        if any(token in text for token in ("unsupported", "format", "decoder", "decode")):
            return "decode"
        if any(token in text for token in ("permission", "denied")):
            return "permission"
        return "other"

    def _thumbnail_failure_categories(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for reason in self._thumb_failure_reasons.values():
            key = self._classify_thumbnail_failure(reason)
            counts[key] = counts.get(key, 0) + 1
        return counts

    def get_thumbnail_summary(self) -> dict[str, object]:
        return {
            "enabled": self._thumb_enabled,
            "pending_count": len(self._pending),
            "failure_count": len(self._reported_thumb_failures),
            "loaded_count": len(self._thumb_cache),
            "auto_paused": not self._browser_entries and self.count() > _THUMB_AUTO_DISABLE,
            "selected_count": len(self.selectedItems()),
            "failure_categories": self._thumbnail_failure_categories(),
            "failures": [
                {"path": path, "reason": reason}
                for path, reason in self._thumb_failure_reasons.items()
            ],
        }

    def _emit_thumbnail_status_changed(self) -> None:
        try:
            self.thumbnail_status_changed.emit(
                self._thumb_enabled and not self._browser_entries
                and self.count() > _THUMB_AUTO_DISABLE,
                len(self._pending),
                len(self._reported_thumb_failures),
                len(self._thumb_cache),
            )
        except RuntimeError:
            pass

    def _load_visible_thumbs(self) -> None:
        """Enqueue thumbnail loads for currently visible rows."""
        if not self._thumb_enabled:
            self._emit_thumbnail_status_changed()
            return
        # Auto-disable thumbnails when list is very large to prevent RAM spikes
        if not self._browser_entries and self.count() > _THUMB_AUTO_DISABLE:
            self._load_tick.stop()
            try:
                self.thumbnails_auto_paused.emit(self.count(), _THUMB_AUTO_DISABLE)
            except RuntimeError:
                pass
            self._emit_thumbnail_status_changed()
            return

        rect = self.viewport().rect()
        # Probe both viewport edges as well as the interior, so clipped cells
        # at arbitrary scroll offsets are not missed. Browser grid items fill
        # their cells; half-cell steps keep this independent of folder size.
        if self.viewMode() == QListWidget.ViewMode.IconMode:
            cell = self.gridSize()
            x_step = max(1, cell.width() // 2)
            y_step = max(1, cell.height() // 2)
            xs = list(range(rect.left(), rect.right() + 1, x_step)) + [rect.right()]
        else:
            y_step = max(1, self.sizeHintForRow(0) // 2)
            xs = [rect.left() + 1]
        ys = list(range(rect.top(), rect.bottom() + 1, y_step)) + [rect.bottom()]
        rows = set()
        for y in ys:
            for x in xs:
                index = self.indexAt(QPoint(x, y))
                if index.isValid():
                    rows.add(index.row())
        rows = sorted(rows)
        loaded_any = False
        batch = 0
        for row in rows:
            if batch >= _BATCH_PER_TICK:
                break
            item = self.item(row)
            if item is None:
                continue
            path = self._path_for_item(item)
            if (not path or item.data(_BROWSER_DIRECTORY_ROLE)
                    or path in self._pending or path in self._reported_thumb_failures):
                continue
            if path in self._thumb_cache:
                if item.icon().isNull():
                    item.setIcon(self._thumb_cache[path])
                self._thumb_cache.move_to_end(path)
                continue
            # Kick off background load
            self._pending.add(path)
            runnable = _ThumbRunnable(path, self._signals, self._cancel_event,
                                       thumb_px=self._thumb_px, dpr=self._dpr,
                                       generation=self._thumb_generation)
            self._pool.start(runnable)
            batch += 1
            loaded_any = True

        if loaded_any:
            self._load_tick.start()
        else:
            self._load_tick.stop()
        self._emit_thumbnail_status_changed()

    @pyqtSlot(int, str, QImage)
    def _on_generation_thumb_loaded(self, generation: int, path: str, image: QImage) -> None:
        if generation == self._thumb_generation:
            self._on_thumb_loaded(path, image)

    @pyqtSlot(int, str, str)
    def _on_generation_thumb_failed(self, generation: int, path: str, reason: str) -> None:
        if generation == self._thumb_generation:
            self._on_thumb_failed(path, reason)

    @pyqtSlot(str, QImage)
    def _on_thumb_loaded(self, path: str, qimg: QImage) -> None:
        """Called from _ThumbSignals (main thread) when a thumbnail is ready.

        The runnable emits a QImage (thread-safe); we convert it to QPixmap
        and QIcon here on the main thread where QPixmap construction is safe.
        """
        self._pending.discard(path)
        item = self._find_item_by_path(path)
        if item is None:
            return

        # Convert QImage → QIcon on the main thread (QPixmap is GUI-thread only)
        pixmap = QPixmap.fromImage(qimg)
        icon = QIcon(pixmap)

        # Evict oldest entry if cache is full
        if len(self._thumb_cache) >= _CACHE_MAX:
            evicted_path, _ = self._thumb_cache.popitem(last=False)
            evicted_item = self._find_item_by_path(evicted_path)
            if evicted_item is not None:
                evicted_item.setIcon(QIcon())

        self._thumb_cache[path] = icon
        self._thumb_cache.move_to_end(path)  # mark as recently used

        # Apply to matching list item(s)
        item.setIcon(icon)
        item.setToolTip(self._build_item_tooltip(path))
        item.setForeground(QColor())
        self._emit_thumbnail_status_changed()

    @pyqtSlot(str, str)
    def _on_thumb_failed(self, path: str, reason: str) -> None:
        self._pending.discard(path)
        item = self._find_item_by_path(path)
        if not path or item is None or path in self._reported_thumb_failures:
            return
        self._reported_thumb_failures.add(path)
        short_reason = reason.splitlines()[0].strip() if reason else "thumbnail generation failed"
        self._thumb_failure_reasons[path] = short_reason
        self._thumb_failure_reasons.move_to_end(path)
        while len(self._thumb_failure_reasons) > 5:
            self._thumb_failure_reasons.popitem(last=False)
        item.setToolTip(self._build_item_tooltip(path))
        item.setForeground(QColor(214, 153, 52))
        self._update_dynamic_tooltip()
        self._emit_thumbnail_status_changed()
        self.viewport().update()
        logger.warning("Thumbnail skipped for %s: %s", path, reason)
        try:
            self.thumbnail_failed.emit(path, reason)
        except RuntimeError:
            pass

    def _thumbnail_failure_summary(self) -> str:
        count = len(self._reported_thumb_failures)
        if count <= 0:
            return ""
        noun = "thumbnail" if count == 1 else "thumbnails"
        if not self._thumb_failure_reasons:
            return f"⚠ {count} {noun} unavailable"
        latest_path, latest_reason = next(reversed(self._thumb_failure_reasons.items()))
        latest_name = os.path.basename(latest_path) or latest_path
        if count == 1:
            return f"⚠ 1 {noun} unavailable — {latest_name}: {latest_reason}"
        return f"⚠ {count} {noun} unavailable — latest: {latest_name}"

    def _thumbnail_mode_summary(self) -> str:
        if not self._thumb_enabled:
            return "🖼 Thumbnails off"
        if not self._browser_entries and self.count() > _THUMB_AUTO_DISABLE:
            selected = len(self.selectedItems())
            selected_text = f"; {selected:,} selected" if selected else ""
            return (
                f"🖼 Thumbnail previews paused for large lists "
                f"({self.count():,} queued{selected_text}; auto-pause at {_THUMB_AUTO_DISABLE:,}+)"
            )
        return ""

    def _thumbnail_status_summary(self) -> str:
        parts = [part for part in (
            self._thumbnail_mode_summary(),
            self._thumbnail_failure_summary(),
        ) if part]
        return "  •  ".join(parts)

    def _find_item_by_path(self, path: str):
        return self._items_by_path.get(path)

    @staticmethod
    def _path_for_item(item) -> str:
        if item is None:
            return ""
        return item.data(_BROWSER_PATH_ROLE) or item.text()

    def _index_inserted_rows(self, _parent, first: int, last: int) -> None:
        for row in range(first, last + 1):
            item = self.item(row)
            if item is not None:
                self._items_by_path[self._path_for_item(item)] = item

    def _unindex_removed_rows(self, _parent, first: int, last: int) -> None:
        for row in range(first, last + 1):
            item = self.item(row)
            path = self._path_for_item(item) if item is not None else ""
            if item is not None and self._items_by_path.get(path) is item:
                self._items_by_path.pop(path, None)

    def _clear_item_index(self) -> None:
        self._items_by_path.clear()

    def _build_item_tooltip(self, path: str) -> str:
        lines = [path]
        failure = self._thumb_failure_reasons.get(path)
        if failure:
            lines.extend(["", "⚠ Thumbnail preview unavailable", failure])
        elif not self._thumb_enabled:
            lines.extend(["", "🖼 Thumbnail previews are turned off for this list."])
        elif not self._browser_entries and self.count() > _THUMB_AUTO_DISABLE:
            lines.extend([
                "",
                "🖼 Thumbnail preview paused because this queue is above the auto-preview limit.",
                f"Trim the list below {_THUMB_AUTO_DISABLE:,} files or toggle thumbnails back on after narrowing it.",
            ])
        return "\n".join(lines)

    def _refresh_item_tooltips(self) -> None:
        for row in range(self.count()):
            item = self.item(row)
            if item:
                item.setToolTip(self._build_item_tooltip(self._path_for_item(item)))

    def _update_dynamic_tooltip(self) -> None:
        summary = self._thumbnail_status_summary()
        if summary:
            self.setToolTip(f"{_BASE_TOOLTIP}\n• {summary}")
        else:
            self.setToolTip(_BASE_TOOLTIP)

    # ------------------------------------------------------------------
    # Public batch-add helper (avoids UI freeze for large imports)
    # ------------------------------------------------------------------

    def add_paths_batch(self, paths: list[str]) -> int:
        """Add paths in batches, processing events periodically so the UI
        stays responsive when adding tens of thousands of files (item 25).

        For very large imports (> 10 000 files) the chunk size and processEvents
        frequency are automatically scaled up to reduce overhead while still
        keeping the Stop button responsive.
        """
        existing = {self._path_for_item(self.item(i)) for i in range(self.count())}
        seen = set(existing)
        new_paths: list[str] = []
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            new_paths.append(path)
        if not new_paths:
            try:
                self.batch_import_completed.emit(0, len(paths), len(paths))
            except RuntimeError:
                pass
            return 0
        # Scale chunk size with import size so we don't call processEvents()
        # every 500 items when importing 500 000 files (item 25).
        total = len(new_paths)
        generation = self._import_generation
        if total > 100_000:
            CHUNK = 5_000
        elif total > 10_000:
            CHUNK = 2_000
        else:
            CHUNK = 500
        added = 0
        was_auto_paused = self.count() > _THUMB_AUTO_DISABLE
        for start in range(0, total, CHUNK):
            chunk = new_paths[start:start + CHUNK]
            self.setUpdatesEnabled(False)
            try:
                for p in chunk:
                    self.addItem(p)
                    self.item(self.count() - 1).setToolTip(self._build_item_tooltip(p))
                    added += 1
            finally:
                self.setUpdatesEnabled(True)
            self.viewport().update()
            # Process events every chunk so the UI stays alive and the
            # Stop button remains responsive on very large imports.
            QApplication.processEvents()
            if sip.isdeleted(self) or generation != self._import_generation:
                return 0
        if added:
            self.count_changed.emit(self.count())
            if self._thumb_enabled and self.count() <= _THUMB_AUTO_DISABLE:
                self._scroll_timer.start()
        if was_auto_paused != (self.count() > _THUMB_AUTO_DISABLE):
            self._refresh_item_tooltips()
        self._emit_thumbnail_status_changed()
        try:
            self.batch_import_completed.emit(added, max(0, len(paths) - added), len(paths))
        except RuntimeError:
            pass
        return added

    def add_browser_entries(self, paths: list[str], *, favorite_paths=(),
                            directory_paths=(), append=False) -> None:
        """Show file paths by name while retaining full paths for preview work."""
        if not append:
            self.clear()
        self._browser_entries = True
        self.setUpdatesEnabled(False)
        try:
            favorites = set(favorite_paths)
            directories = set(directory_paths)
            for path in paths:
                name = os.path.basename(path) or path
                label = f"★ {name}" if path in favorites else name
                item = QListWidgetItem(label)
                item.setData(_BROWSER_PATH_ROLE, path)
                item.setData(_BROWSER_DIRECTORY_ROLE, path in directories)
                if self.viewMode() == QListWidget.ViewMode.IconMode:
                    item.setSizeHint(self.gridSize())
                item.setToolTip(self._build_item_tooltip(path))
                self.addItem(item)
        finally:
            self.setUpdatesEnabled(True)
        if paths and self._thumb_enabled:
            self._scroll_timer.start()

    def selected_paths(self) -> list[str]:
        """Return selected full paths for normal queues and browser entries."""
        return [self._path_for_item(item) for item in self.selectedItems()]

    def set_browser_view_mode(self, mode: str) -> None:
        """Switch between the existing lazy-thumbnail list and icon-grid views."""
        if mode == "thumbnails":
            self.setViewMode(QListWidget.ViewMode.IconMode)
            self.setFlow(QListWidget.Flow.LeftToRight)
            self.setWrapping(True)
            self.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.setGridSize(QSize(148, 140))
            self.setIconSize(QSize(88, 88))
            self.setWordWrap(True)
            self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        else:
            self.setViewMode(QListWidget.ViewMode.ListMode)
            self.setFlow(QListWidget.Flow.TopToBottom)
            self.setWrapping(False)
            self.setResizeMode(QListWidget.ResizeMode.Fixed)
            self.setGridSize(QSize())
            self.setIconSize(QSize(48, 48))
            self.setWordWrap(False)
            self.setTextElideMode(Qt.TextElideMode.ElideRight)
        for row in range(self.count()):
            self.item(row).setSizeHint(
                self.gridSize() if mode == "thumbnails" else QSize())
        thumb_px = max(1, round(self.iconSize().width() * self._dpr))
        if thumb_px != self._thumb_px:
            self._thumb_px = thumb_px
            self._invalidate_thumbnails()
        self.doItemsLayout()
        self._load_visible_thumbs()

    # ------------------------------------------------------------------
    # Drag-and-drop
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self.setProperty("drag_active", True)
            self.style().unpolish(self)
            self.style().polish(self)
            self.drag_entered.emit()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setProperty("drag_active", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setProperty("drag_active", False)
        self.style().unpolish(self)
        self.style().polish(self)
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
            if paths:
                self.paths_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    # ------------------------------------------------------------------
    # Keyboard
    # ------------------------------------------------------------------

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete:
            self._remove_selected()
        elif (event.key() == Qt.Key.Key_A and
              event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            self.selectAll()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------

    def _show_context_menu(self, pos):
        menu = QMenu(self)
        act_remove = QAction("🗑  Remove Selected", menu)
        act_remove.setEnabled(bool(self.selectedItems()))
        act_remove.triggered.connect(self._remove_selected)
        menu.addAction(act_remove)

        menu.addSeparator()

        # Select-all / Deselect-all
        act_select_all = QAction("Select All", menu)
        act_select_all.setShortcut("Ctrl+A")
        act_select_all.setEnabled(self.count() > 0)
        act_select_all.triggered.connect(self.selectAll)
        menu.addAction(act_select_all)

        act_deselect = QAction("Deselect All", menu)
        act_deselect.setEnabled(bool(self.selectedItems()))
        act_deselect.triggered.connect(self.clearSelection)
        menu.addAction(act_deselect)

        menu.addSeparator()

        act_clear = QAction("Clear All", menu)
        act_clear.setEnabled(self.count() > 0)
        act_clear.triggered.connect(self._clear_all)
        menu.addAction(act_clear)

        # Open containing folder for single selection
        selected = self.selectedItems()
        if len(selected) == 1:
            menu.addSeparator()
            act_open = QAction("📂  Open Containing Folder", menu)
            act_open.triggered.connect(
                lambda: self._open_containing_folder(self._path_for_item(selected[0]))
            )
            menu.addAction(act_open)

        menu.addSeparator()

        act_thumbs = QAction(
            "✓ Thumbnails" if self._thumb_enabled else "  Thumbnails",
            menu,
        )
        act_thumbs.setCheckable(True)
        act_thumbs.setChecked(self._thumb_enabled)
        act_thumbs.triggered.connect(self._toggle_thumbs)
        menu.addAction(act_thumbs)

        try:
            menu.exec(self.mapToGlobal(pos))
        finally:
            menu.deleteLater()

    def _toggle_thumbs(self) -> None:
        self.set_thumbnails_enabled(not self._thumb_enabled)
        if not self._thumb_enabled:
            # Clear all icons to free memory
            for row in range(self.count()):
                item = self.item(row)
                if item and not item.data(_BROWSER_DIRECTORY_ROLE):
                    item.setIcon(QIcon())
            self._thumb_cache.clear()
            self._pending.clear()
            self._reported_thumb_failures.clear()
            self._thumb_failure_reasons.clear()
            self.viewport().update()
        for row in range(self.count()):
            item = self.item(row)
            if item:
                item.setToolTip(self._build_item_tooltip(self._path_for_item(item)))
                item.setForeground(QColor())
        self._update_dynamic_tooltip()
        self._emit_thumbnail_status_changed()

    # ------------------------------------------------------------------
    # Remove helpers (can also be called externally)
    # ------------------------------------------------------------------

    def _open_containing_folder(self, path: str) -> None:
        """Open the folder containing *path* in the OS file manager."""
        import subprocess
        import sys
        abs_path = os.path.abspath(path)
        folder = os.path.dirname(abs_path)
        try:
            if sys.platform == "win32":
                # Highlight the specific file in Explorer
                subprocess.run(
                    ["explorer", "/select,", abs_path],
                    check=False, timeout=5,
                )
            elif sys.platform == "darwin":
                subprocess.run(
                    ["open", "-R", abs_path],
                    check=False, timeout=5,
                )
            else:
                subprocess.run(
                    ["xdg-open", folder],
                    check=False, timeout=5,
                )
        except Exception:
            pass

    def _remove_selected(self):
        rows = sorted(
            (self.row(item) for item in self.selectedItems()),
            reverse=True,
        )
        if not rows:
            return
        for row in rows:
            item = self.item(row)
            if item is None:
                continue
            path = self._path_for_item(item)
            self._thumb_cache.pop(path, None)
            self._pending.discard(path)
            self._reported_thumb_failures.discard(path)
            self._thumb_failure_reasons.pop(path, None)
            self.takeItem(row)
        self._cancel_thumbnail_work()
        self._update_dynamic_tooltip()
        self._emit_thumbnail_status_changed()
        self.viewport().update()
        self.count_changed.emit(self.count())
        self.file_removed.emit()
        if self.count():
            self._load_tick.start(0)

    def _clear_all(self):
        self.clear()

    def _cancel_thumbnail_work(self) -> None:
        self._scroll_timer.stop()
        self._load_tick.stop()
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._thumb_generation += 1
        self._pending.clear()

    def _invalidate_thumbnails(self) -> None:
        self._cancel_thumbnail_work()
        for path in self._thumb_cache:
            item = self._find_item_by_path(path)
            if item is not None:
                item.setIcon(QIcon())
        self._thumb_cache.clear()

    # Keep external callers and the Clear All action on the same cleanup path.
    def clear(self):
        self._browser_entries = False
        self._import_generation += 1
        had_items = self.count() > 0
        self._thumb_cache.clear()
        self._reported_thumb_failures.clear()
        self._thumb_failure_reasons.clear()
        # Cancel outstanding thumbnail work before accepting another batch.
        self._cancel_thumbnail_work()
        if not had_items:
            return
        super().clear()
        self._update_dynamic_tooltip()
        self._emit_thumbnail_status_changed()
        self.viewport().update()
        self.count_changed.emit(0)
        self.list_cleared.emit()
