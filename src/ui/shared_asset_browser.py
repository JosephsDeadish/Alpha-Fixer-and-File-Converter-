"""Shared, responsive file browser for image and media selections."""
from __future__ import annotations

import os
import threading
import base64
from datetime import datetime

from PIL import Image
from PyQt6.QtCore import (
    QEvent, QObject, QItemSelectionModel, QRunnable, QThreadPool, QTimer, Qt,
    pyqtSignal, pyqtSlot,
)
from PyQt6.QtGui import QIcon, QImage, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView, QStyle,
)

from .drop_list import DropFileList, _open_video_thumbnail

_MAX_DIRECTORY_ENTRIES = 20_000
_RENDER_BATCH_SIZE = 200
_MAX_FAVORITES = 100
_VIDEO_EXTENSIONS = {
    ".3g2", ".3gp", ".asf", ".avi", ".divx", ".dv", ".f4v", ".flv",
    ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".mxf",
    ".mts", ".ogv", ".pss", ".rm", ".rmvb", ".str", ".ts", ".vob",
    ".webm", ".wmv", ".xa",
}


class _BrowserSignals(QObject):
    finished = pyqtSignal(int, list, bool, str)


class _DirectoryScan(QRunnable):
    def __init__(self, generation, path, extensions, cancel, signals):
        super().__init__()
        self._generation = generation
        self._path = path
        self._extensions = extensions
        self._cancel = cancel
        self._signals = signals
        self._sorted_extensions = sorted(extensions, key=len, reverse=True)

    @pyqtSlot()
    def run(self):
        entries = []
        truncated = False
        error = ""
        try:
            with os.scandir(self._path) as iterator:
                for entry in iterator:
                    if self._cancel.is_set():
                        return
                    try:
                        is_dir = entry.is_dir()
                        if not is_dir and not entry.is_file():
                            continue
                        lowered_name = entry.name.lower()
                        matched_suffix = next(
                            (
                                extension for extension in self._sorted_extensions
                                if lowered_name.endswith(extension)
                            ),
                            None,
                        )
                        if not is_dir and self._extensions and matched_suffix is None:
                            continue
                        suffix = (
                            matched_suffix
                            if matched_suffix is not None
                            else os.path.splitext(entry.name)[1].lower()
                        )
                        stat = entry.stat()
                    except OSError:
                        continue
                    entries.append({
                        "path": entry.path,
                        "name": entry.name,
                        "suffix": suffix,
                        "size": stat.st_size,
                        "modified": stat.st_mtime,
                        "is_dir": is_dir,
                    })
                    if len(entries) >= _MAX_DIRECTORY_ENTRIES:
                        truncated = True
                        break
            entries.sort(key=lambda record: (not record["is_dir"], record["name"].casefold()))
        except OSError as exc:
            error = str(exc)
        if not self._cancel.is_set():
            try:
                self._signals.finished.emit(
                    self._generation, entries, truncated, error,
                )
            except RuntimeError:
                pass


class _PreviewSignals(QObject):
    finished = pyqtSignal(int, str, object, tuple, str)


class _FilePreview(QRunnable):
    def __init__(self, generation, path, cancel, signals):
        super().__init__()
        self._generation = generation
        self._path = path
        self._cancel = cancel
        self._signals = signals

    @pyqtSlot()
    def run(self):
        image = None
        dimensions = ()
        error = ""
        try:
            if self._cancel.is_set():
                return
            suffix = os.path.splitext(self._path)[1].lower()
            from .video_tool import _VIDEO_EXTS, _probe_media_details

            if suffix in _VIDEO_EXTS:
                details = _probe_media_details(self._path, timeout=8)
                if details:
                    duration = float(details.get("duration") or 0)
                    width = int(details.get("width") or 0)
                    height = int(details.get("height") or 0)
                    fps = float(details.get("fps") or 0)
                    video = str(details.get("video_codec") or "unknown video")
                    audio = str(details.get("audio_codec") or "no audio")
                    format_name = str(details.get("format_name") or "unknown")
                    error = (
                        "Media metadata: "
                        f"{format_name} · {duration:.1f} s · {video} "
                        f"{width} × {height} at {fps:.2f} fps · audio: {audio}"
                    )
                else:
                    error = "Media metadata unavailable"
                qimage = QImage()
                try:
                    image = _open_video_thumbnail(self._path, 320, self._cancel)
                    rgba = image.convert("RGBA")
                    try:
                        data = rgba.tobytes("raw", "RGBA")
                        qimage = QImage(
                            data, rgba.width, rgba.height, rgba.width * 4,
                            QImage.Format.Format_RGBA8888,
                        ).copy()
                    finally:
                        rgba.close()
                except Exception:
                    pass
                if not self._cancel.is_set():
                    try:
                        self._signals.finished.emit(
                            self._generation, self._path, qimage,
                            dimensions, error,
                        )
                    except RuntimeError:
                        pass
                return

            from src.core.file_converter import _open_image_for_preview

            try:
                with Image.open(self._path) as source:
                    dimensions = source.size
            except Exception:
                dimensions = ()
            image = _open_image_for_preview(self._path, 320)
            image.thumbnail((320, 320), Image.Resampling.LANCZOS)
            rgba = image.convert("RGBA")
            has_transparency = rgba.getchannel("A").getextrema()[0] < 255
            data = rgba.tobytes("raw", "RGBA")
            qimage = QImage(
                data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888,
            ).copy()
            rgba.close()
            if dimensions:
                dimensions = (*dimensions, has_transparency)
        except Exception as exc:
            qimage = QImage()
            error = str(exc).strip() or "Preview unavailable"
        finally:
            if image is not None:
                image.close()
        if not self._cancel.is_set():
            try:
                self._signals.finished.emit(
                    self._generation, self._path, qimage, dimensions, error,
                )
            except RuntimeError:
                pass


class SharedAssetBrowserDialog(QDialog):
    """Choose files with asynchronous previews, metadata, and saved locations."""

    def __init__(
        self, settings, *, extensions=None, native_filter="All Files (*)",
        parent=None, tooltip_mgr=None, location_key="asset_browser_location",
        catalog_assets=None,
    ):
        super().__init__(parent)
        if settings is None:
            from src.core.settings_manager import SettingsManager

            settings = SettingsManager()
        self._settings = settings
        self._location_key = str(location_key or "asset_browser_location")
        self._extensions = {
            (extension if extension.startswith(".") else f".{extension}").lower()
            for extension in (extensions or ())
        }
        self._native_filter = native_filter
        self._catalog_assets = list(catalog_assets or ())
        self._has_catalog = catalog_assets is not None
        self._selected_catalog_asset = None
        self._comparison_paths = ()
        self._comparison_images = {}
        self._entries = []
        self._selected_paths = set()
        self._visible_paths = set()
        self._rendered_paths = set()
        self._render_generation = 0
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_next_batch)
        self._render_pending = None
        self._deferred_plain_click = None
        self._selection_timer = QTimer(self)
        self._selection_timer.setSingleShot(True)
        self._selection_timer.timeout.connect(self._selection_changed)
        self._native_paths = None
        self._scan_truncated = False
        self._scan_error = ""
        self._scan_generation = 0
        self._scan_cancel = threading.Event()
        self._preview_generation = 0
        self._preview_cancel = threading.Event()
        self._pool = QThreadPool.globalInstance()
        # Workers retain these signal objects until they finish, even if the
        # dialog is destroyed between their cancellation check and emit.
        self._scan_signals = _BrowserSignals()
        self._scan_signals.finished.connect(self._scan_finished)
        self._preview_signals = _PreviewSignals()
        self._preview_signals.finished.connect(self._preview_finished)
        self._favorites = self._load_favorites()
        self.setWindowTitle("Visual File Browser")
        self.setAccessibleName("Visual File Browser")
        self.setMinimumSize(480, 360)
        self.resize(920, 640)

        root = QVBoxLayout(self)
        self._location = QLineEdit()
        self._location.setAccessibleName("Current file browser location")
        self._location.setPlaceholderText("Folder path")
        location_row = QHBoxLayout()
        self._back_button = QPushButton("Back")
        self._back_button.setAccessibleName("Return to previous folder")
        self._back_button.setEnabled(False)
        self._forward_button = QPushButton("Forward")
        self._forward_button.setAccessibleName("Open next folder in history")
        self._forward_button.setEnabled(False)
        location_row.addWidget(self._location, 1)
        location_row.addWidget(self._back_button)
        location_row.addWidget(self._forward_button)
        self._up_button = QPushButton("Up")
        self._up_button.setAccessibleName("Open parent folder")
        self._go_button = QPushButton("Go")
        self._go_button.setAccessibleName("Open entered folder")
        location_row.addWidget(self._up_button)
        location_row.addWidget(self._go_button)
        root.addLayout(location_row)

        self._favorite_button = QPushButton("☆ Favorite")
        self._favorite_button.setAccessibleName("Favorite selected files or current folder")
        self._favorites_combo = QComboBox()
        self._favorites_combo.setAccessibleName("Favorite locations and files")
        self._native_button = QPushButton("Native dialog…")
        self._native_button.setAccessibleName("Open the native file dialog")
        self._filter = QLineEdit()
        self._filter.setAccessibleName("Filter files by name and metadata")
        self._filter.setPlaceholderText("Filter by name, type, size, or date")
        self._view = QComboBox()
        self._view.addItem("Thumbnails", "thumbnails")
        self._view.addItem("List", "list")
        self._view.addItem("Details", "details")
        self._view.setAccessibleName("File browser view")
        toolbar = QVBoxLayout()
        favorite_row = QHBoxLayout()
        favorite_row.addWidget(self._favorite_button)
        favorite_row.addWidget(self._favorites_combo, 1)
        filter_row = QHBoxLayout()
        filter_row.addWidget(self._filter, 1)
        filter_row.addWidget(self._view)
        filter_row.addWidget(self._native_button)
        toolbar.addLayout(favorite_row)
        toolbar.addLayout(filter_row)
        root.addLayout(toolbar)

        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._views = QStackedWidget()
        self._files = DropFileList()
        self._files.setAccessibleName("Selectable files")
        self._files.setAccessibleDescription(
            "Choose one or more files. Thumbnail work is asynchronous and limited "
            "to visible rows."
        )
        self._files.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._files.itemSelectionChanged.connect(self._selection_changed)
        self._files.itemActivated.connect(
            lambda item: self._activate_path(self._files._path_for_item(item))
        )
        self._details = QTableWidget(0, 4)
        self._details.setHorizontalHeaderLabels(
            ["Name", "Type", "Size", "Modified"]
        )
        header = self._details.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, self._details.columnCount()):
            header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents,
            )
        self._details.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._details.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._details.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self._details.setAccessibleName("File details")
        self._details.setAccessibleDescription(
            "Select one or more files by name, type, size, and modified time."
        )
        self._details.itemSelectionChanged.connect(self._selection_changed)
        self._details.itemActivated.connect(
            lambda item: self._activate_path(
                self._details.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
            )
        )
        for widget in (self._files, self._files.viewport(),
                       self._details, self._details.viewport()):
            widget.installEventFilter(self)
        self._views.addWidget(self._files)
        self._views.addWidget(self._details)
        self._catalog_list = QListWidget()
        self._catalog_list.setAccessibleName("Atlas asset catalog results")
        self._catalog_list.setAccessibleDescription(
            "Select one offline Atlas asset to review and apply."
        )
        self._catalog_list.itemSelectionChanged.connect(
            self._catalog_selection_changed
        )
        self._views.addWidget(self._catalog_list)
        self._splitter.addWidget(self._views)

        info = QWidget()
        info_layout = QVBoxLayout(info)
        self._preview = QLabel("Select a file to preview")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setMinimumSize(150, 120)
        self._preview.setAccessibleName("Selected file preview")
        from .preview_pane import BeforeAfterWidget

        self._comparison = BeforeAfterWidget()
        self._comparison.setAccessibleName("Original and replacement comparison")
        self._comparison.setAccessibleDescription(
            "Compare the first selected image as Original with the second as "
            "Replacement. Zoom and pan are synchronized within this divider."
        )
        self._comparison.setToolTip(
            "The first selected image is Original; the second is Replacement. "
            "Use the divider, zoom, and pan controls to compare them."
        )
        self._comparison.hide()
        self._metadata = QLabel("File information appears here.")
        self._metadata.setWordWrap(True)
        self._metadata.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._metadata.setAccessibleName("Selected file metadata")
        info_layout.addWidget(self._preview, 1)
        info_layout.addWidget(self._comparison, 1)
        info_layout.addWidget(self._metadata)
        self._splitter.addWidget(info)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 1)
        root.addWidget(self._splitter, 1)

        self._status = QLabel()
        self._status.setWordWrap(True)
        self._status.setAccessibleName("File browser status")
        root.addWidget(self._status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._cancel_button = QPushButton("Cancel")
        self._cancel_button.setAccessibleName("Cancel file selection")
        self._select_button = QPushButton("Add Selected")
        self._select_button.setObjectName("accent")
        self._select_button.setAccessibleName("Add selected files")
        self._select_button.setEnabled(False)
        if self._has_catalog:
            self._source = QComboBox()
            self._source.addItem("Files", "files")
            self._source.addItem("Atlas catalog", "catalog")
            self._source.setAccessibleName("Choose files or Atlas catalog")
            root.insertWidget(2, self._source)
        else:
            self._source = None
        buttons.addWidget(self._cancel_button)
        buttons.addWidget(self._select_button)
        root.addLayout(buttons)

        self._up_button.clicked.connect(self._go_up)
        self._back_button.clicked.connect(self._go_back)
        self._forward_button.clicked.connect(self._go_forward)
        self._go_button.clicked.connect(self._open_location)
        self._location.returnPressed.connect(self._open_location)
        self._favorite_button.clicked.connect(self._toggle_favorite)
        self._favorites_combo.activated.connect(self._open_favorite)
        self._native_button.clicked.connect(self._open_native_dialog)
        self._filter.textChanged.connect(self._apply_filter)
        self._view.currentIndexChanged.connect(self._change_view)
        if self._source is not None:
            self._source.currentIndexChanged.connect(self._change_view)
        self._cancel_button.clicked.connect(self.reject)
        self._select_button.clicked.connect(self.accept)
        if tooltip_mgr is not None:
            self.register_tooltips(tooltip_mgr)

        self._change_view()
        saved_location = self._settings.get(self._location_key, "")
        if (
            not os.path.isdir(saved_location)
            and self._location_key != "asset_browser_location"
        ):
            saved_location = self._settings.get("asset_browser_location", "")
        fallback = self._settings.get("last_input_dir", "")
        initial = saved_location if os.path.isdir(saved_location) else fallback
        if not os.path.isdir(initial):
            initial = os.path.expanduser("~")
        self._set_favorite_options()
        self._set_location(initial)
        self._update_favorite_button()

    def register_tooltips(self, manager):
        for widget in (
            self._location, self._back_button, self._forward_button,
            self._up_button, self._go_button,
            self._favorite_button, self._favorites_combo, self._filter,
            self._view, self._native_button, self._files, self._details,
            self._catalog_list,
            self._select_button, self._cancel_button,
        ):
            manager.register(widget, "asset_browser_controls")
        if self._source is not None:
            manager.register(self._source, "asset_browser_controls")
        manager.register(self._comparison, "asset_browser_controls")

    def selected_paths(self):
        if self._selected_catalog_asset is not None:
            return []
        if self._native_paths is not None:
            return list(self._native_paths)
        return sorted(self._selected_paths)

    def selected_asset(self):
        return self._selected_catalog_asset

    def _active_view_paths(self):
        if self._view.currentData() == "details":
            return {
                item.data(Qt.ItemDataRole.UserRole)
                for item in self._details.selectedItems()
                if item.column() == 0
            }.intersection(self._visible_paths)
        return set(self._files.selected_paths()).intersection(self._visible_paths)

    def eventFilter(self, watched, event):
        if self._render_pending is not None:
            modifiers = (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.MetaModifier
                | Qt.KeyboardModifier.ShiftModifier
            )
            viewport = watched in (self._files.viewport(), self._details.viewport())
            plain_click = (
                viewport
                and event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
                and not event.modifiers() & modifiers
            )
            if viewport and event.type() == QEvent.Type.MouseButtonPress:
                self._deferred_plain_click = None
            if plain_click:
                view = self._files if watched is self._files.viewport() else self._details
                index = view.indexAt(event.position().toPoint())
                if index.isValid() and view.selectionModel().isSelected(index):
                    self._deferred_plain_click = (watched, event.position().toPoint())
                    plain_click = False
            if viewport and self._deferred_plain_click is not None:
                original_view, position = self._deferred_plain_click
                if (watched is original_view and event.type() == QEvent.Type.MouseMove
                        and (event.position().toPoint() - position).manhattanLength()
                        >= QApplication.startDragDistance()):
                    self._deferred_plain_click = None
                elif (watched is original_view
                      and event.type() == QEvent.Type.MouseButtonRelease
                      and event.button() == Qt.MouseButton.LeftButton):
                    plain_click = not event.modifiers() & modifiers
                    self._deferred_plain_click = None
            plain_navigation = (
                watched in (self._files, self._details)
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (
                    Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
                    Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageUp,
                    Qt.Key.Key_PageDown, Qt.Key.Key_Space,
                )
                and not event.modifiers() & modifiers
            )
            if plain_click or plain_navigation:
                unrendered = self._visible_paths - self._rendered_paths
                if self._selected_paths.intersection(unrendered):
                    self._selected_paths.difference_update(unrendered)
                    self._selection_changed()
        return super().eventFilter(watched, event)

    def _activate_path(self, path):
        if any(entry["path"] == path and entry["is_dir"] for entry in self._entries):
            self._set_location(path)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        orientation = (
            Qt.Orientation.Horizontal if self.width() >= 760
            else Qt.Orientation.Vertical
        )
        if self._splitter.orientation() != orientation:
            self._splitter.setOrientation(orientation)
            self._splitter.setSizes([3, 1])
        compact = self.width() < 680
        for widget in (
            self._back_button, self._forward_button,
            self._favorite_button, self._favorites_combo, self._filter,
            self._view, self._native_button,
        ):
            widget.setMinimumWidth(0 if compact else 80)

    def _load_favorites(self):
        values = self._settings.get("asset_browser_favorites", [])
        if not isinstance(values, (list, tuple)):
            return []
        result = []
        for value in values:
            if isinstance(value, str) and os.path.exists(value) and value not in result:
                result.append(value)
            if len(result) >= _MAX_FAVORITES:
                break
        return result

    def _set_favorite_options(self):
        current = self._favorites_combo.currentData()
        self._favorites_combo.blockSignals(True)
        self._favorites_combo.clear()
        self._favorites_combo.addItem("Favorites…", "")
        for path in self._favorites:
            self._favorites_combo.addItem(
                f"★ {os.path.basename(path) or path}", path,
            )
            self._favorites_combo.setItemData(
                self._favorites_combo.count() - 1, path,
                Qt.ItemDataRole.ToolTipRole,
            )
        index = self._favorites_combo.findData(current)
        self._favorites_combo.setCurrentIndex(max(0, index))
        self._favorites_combo.blockSignals(False)

    def _persist_favorites(self):
        self._settings.set("asset_browser_favorites", self._favorites[:_MAX_FAVORITES])
        self._set_favorite_options()
        self._apply_filter()

    def _set_location(self, path):
        absolute = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(absolute):
            return
        history = getattr(self, "_location_history", [])
        history_index = getattr(self, "_location_history_index", -1)
        if not history or history[history_index] != absolute:
            history = history[:history_index + 1]
            history.append(absolute)
            self._location_history = history
            self._location_history_index = len(history) - 1
        self._scan_cancel.set()
        self._scan_cancel = threading.Event()
        self._scan_generation += 1
        self._selected_paths.clear()
        self._native_paths = None
        self._scan_truncated = False
        self._scan_error = ""
        self._location.setText(absolute)
        self._update_navigation_buttons()
        self._settings.set(self._location_key, absolute)
        self._status.setText("Loading files…")
        self._entries = []
        self._render_entries()
        worker = _DirectoryScan(
            self._scan_generation, absolute, self._extensions,
            self._scan_cancel, self._scan_signals,
        )
        self._pool.start(worker)

    def _update_navigation_buttons(self):
        index = getattr(self, "_location_history_index", -1)
        history = getattr(self, "_location_history", [])
        self._back_button.setEnabled(index > 0)
        self._forward_button.setEnabled(index >= 0 and index < len(history) - 1)

    def _navigate_history(self, index):
        history = getattr(self, "_location_history", [])
        if not 0 <= index < len(history):
            return
        self._location_history_index = index
        path = history[index]
        self._scan_cancel.set()
        self._scan_cancel = threading.Event()
        self._scan_generation += 1
        self._selected_paths.clear()
        self._native_paths = None
        self._scan_truncated = False
        self._scan_error = ""
        self._location.setText(path)
        self._update_navigation_buttons()
        self._settings.set(self._location_key, path)
        self._update_favorite_button()
        self._status.setText("Loading files…")
        self._entries = []
        self._render_entries()
        self._pool.start(_DirectoryScan(
            self._scan_generation, path, self._extensions,
            self._scan_cancel, self._scan_signals,
        ))

    def _go_back(self):
        self._navigate_history(getattr(self, "_location_history_index", 0) - 1)

    def _go_forward(self):
        self._navigate_history(getattr(self, "_location_history_index", -1) + 1)

    def _open_location(self):
        path = self._location.text().strip()
        if not os.path.isdir(path):
            self._status.setText("Choose an existing folder.")
            return
        self._set_location(path)

    def _go_up(self):
        path = os.path.dirname(self._location.text().rstrip(os.sep))
        if path and os.path.isdir(path):
            self._set_location(path)

    def _open_favorite(self, index):
        path = self._favorites_combo.itemData(index)
        if not path:
            return
        self._filter.clear()
        if os.path.isdir(path):
            self._set_location(path)
            return
        self._set_location(os.path.dirname(path))
        self._selected_paths = {path}

    def _scan_finished(self, generation, entries, truncated, error):
        if generation != self._scan_generation:
            return
        self._entries = entries
        self._scan_truncated = truncated
        self._scan_error = error
        self._apply_filter()

    def _apply_filter(self, *_args):
        query = self._filter.text().strip().casefold()
        if self._source is not None and self._source.currentData() == "catalog":
            self._render_catalog(query)
            return
        visible = [
            entry for entry in self._entries
            if query in " ".join((
                entry["name"], "Folder" if entry["is_dir"] else entry["suffix"],
                _format_size(entry["size"]),
                _format_modified(entry["modified"]),
            )).casefold()
        ]
        self._render_entries(visible)
        if self._scan_error:
            self._status.setText(f"Could not read this folder: {self._scan_error}")
        elif self._scan_truncated:
            self._status.setText(
                f"{len(visible):,} shown; limited to the first "
                f"{_MAX_DIRECTORY_ENTRIES:,} folders and supported files."
            )
        else:
            selected = len(self._selected_paths)
            selection = f" · {selected} selected" if selected else ""
            status = (
                f"{len(visible):,} of {len(self._entries):,} folders and supported files{selection}"
            )
            if not any(not entry["is_dir"] for entry in visible):
                if query:
                    status += " · No files match this filter; clear it or choose another folder."
                else:
                    status += (
                        " · No supported files in this folder. Open a folder, enter "
                        "another location, or use Native dialog."
                    )
                    if self._extensions:
                        status += " Supported: " + ", ".join(sorted(self._extensions))
            self._status.setText(status)

    def _render_catalog(self, query=""):
        selected_id = (
            self._selected_catalog_asset.get("id")
            if self._selected_catalog_asset is not None else None
        )
        self._catalog_list.clear()
        for asset in self._catalog_assets:
            searchable = " ".join((
                str(asset.get("name", "")),
                str(asset.get("type", "")),
                str(asset.get("category", "")),
                "favorite" if asset.get("favorite") else "",
            )).casefold()
            if query and query not in searchable:
                continue
            title = ("★ " if asset.get("favorite") else "") + str(
                asset.get("name", "Unnamed asset")
            )
            details = " · ".join(
                value for value in (
                    str(asset.get("type", "")).replace("_", " ").title(),
                    str(asset.get("category", "")),
                ) if value
            )
            item = QListWidgetItem(f"{title}\n{details}" if details else title)
            item.setData(Qt.ItemDataRole.UserRole, asset.get("id"))
            thumbnail = asset.get("thumbnail", "")
            if thumbnail:
                try:
                    image_data = base64.b64decode(thumbnail, validate=True)
                    pixmap = QPixmap()
                    if pixmap.loadFromData(image_data, "PNG"):
                        item.setIcon(QIcon(pixmap))
                except (ValueError, TypeError):
                    pass
            self._catalog_list.addItem(item)
        if selected_id is not None:
            for index in range(self._catalog_list.count()):
                item = self._catalog_list.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == selected_id:
                    self._catalog_list.setCurrentItem(item)
                    break
        status = f"{self._catalog_list.count()} of {len(self._catalog_assets)} Atlas assets"
        if not self._catalog_list.count():
            status += (
                " · Clear the filter or choose Files to browse folders."
                if query else
                " · Catalog is empty; choose Files to browse and import assets."
            )
        self._status.setText(status)
        self._select_button.setEnabled(self._selected_catalog_asset is not None)

    def _catalog_selection_changed(self):
        item = self._catalog_list.currentItem()
        identity = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self._selected_catalog_asset = next(
            (asset for asset in self._catalog_assets if asset.get("id") == identity),
            None,
        )
        self._selected_paths.clear()
        self._native_paths = None
        asset = self._selected_catalog_asset
        if asset is None:
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Select an Atlas asset to preview")
            self._metadata.setText("Atlas asset information appears here.")
            self._select_button.setEnabled(False)
            return
        thumbnail = asset.get("thumbnail", "")
        pixmap = QPixmap()
        if thumbnail:
            try:
                pixmap.loadFromData(base64.b64decode(thumbnail, validate=True), "PNG")
            except (ValueError, TypeError):
                pass
        if pixmap.isNull():
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Asset has no image preview")
        else:
            self._preview.setPixmap(pixmap.scaled(
                self._preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
            self._preview.setText("")
        self._metadata.setText(
            f"Name: {asset.get('name', '')}\n"
            f"Type: {str(asset.get('type', '')).replace('_', ' ').title()}\n"
            f"Category: {asset.get('category', '') or 'Uncategorized'}\n"
            f"Favorite: {'Yes' if asset.get('favorite') else 'No'}"
        )
        self._select_button.setText("Use Selected Asset")
        self._select_button.setAccessibleName("Use selected Atlas asset")
        self._select_button.setEnabled(True)

    def _render_entries(self, entries=None):
        entries = self._entries if entries is None else entries
        self._render_generation += 1
        self._render_timer.stop()
        self._selection_timer.stop()
        self._render_pending = None
        self._deferred_plain_click = None
        self._visible_paths = {entry["path"] for entry in entries if not entry["is_dir"]}
        self._rendered_paths = set()
        self._files.blockSignals(True)
        self._details.blockSignals(True)
        try:
            self._files.add_browser_entries([])
            self._details.setRowCount(0)
        finally:
            self._files.blockSignals(False)
            self._details.blockSignals(False)
        if entries:
            self._render_pending = (self._render_generation, entries, 0)
            self._render_next_batch()
        self._select_button.setEnabled(bool(self._selected_paths))
        self._update_favorite_button()
        if self._selected_paths.intersection(self._visible_paths):
            pass
        elif self._selected_paths:
            self._preview_cancel.set()
            self._preview_cancel = threading.Event()
            self._preview_generation += 1
            self._comparison.hide()
            self._comparison.clear()
            self._preview.show()
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Selection is hidden by the current filter")
            self._metadata.setText(
                f"{len(self._selected_paths)} selected file(s) are outside the current filter."
            )
        else:
            self._preview_cancel.set()
            self._preview_cancel = threading.Event()
            self._preview_generation += 1
            self._comparison.hide()
            self._comparison.clear()
            self._preview.show()
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Select a file to preview")
            self._metadata.setText("File information appears here.")

    def _render_next_batch(self):
        if self._render_pending is None:
            return
        generation, entries, start = self._render_pending
        if generation != self._render_generation:
            return
        batch = entries[start:start + _RENDER_BATCH_SIZE]
        self._files.blockSignals(True)
        self._details.blockSignals(True)
        self._details.setUpdatesEnabled(False)
        try:
            self._files.add_browser_entries(
                [entry["path"] for entry in batch], append=True,
                favorite_paths=self._favorites,
                directory_paths=(entry["path"] for entry in batch if entry["is_dir"]),
            )
            self._details.setRowCount(start + len(batch))
            folder_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
            for row, entry in enumerate(batch, start):
                if entry["is_dir"]:
                    self._files.item(row).setIcon(folder_icon)
                values = (
                    entry["name"], "Folder" if entry["is_dir"] else (
                        entry["suffix"].lstrip(".").upper() or "File"
                    ),
                    "" if entry["is_dir"] else _format_size(entry["size"]),
                    _format_modified(entry["modified"]),
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, entry["path"])
                    self._details.setItem(row, column, item)
                if entry["path"] in self._selected_paths:
                    self._files.item(row).setSelected(True)
                    self._details.selectionModel().select(
                        self._details.model().index(row, 0),
                        QItemSelectionModel.SelectionFlag.Select
                        | QItemSelectionModel.SelectionFlag.Rows,
                    )
                if not entry["is_dir"]:
                    self._rendered_paths.add(entry["path"])
        finally:
            self._files.blockSignals(False)
            self._details.blockSignals(False)
            self._details.setUpdatesEnabled(True)
        end = start + len(batch)
        if end < len(entries):
            self._render_pending = (generation, entries, end)
            self._render_timer.start(0)
        else:
            self._render_pending = None
            if self._selected_paths.intersection(self._visible_paths):
                self._selection_timer.start(0)

    def _change_view(self, *_args):
        if self._source is not None and self._source.currentData() == "catalog":
            self._views.setCurrentWidget(self._catalog_list)
            for widget in (
                self._location, self._back_button, self._forward_button,
                self._up_button, self._go_button, self._native_button,
                self._favorite_button, self._favorites_combo, self._view,
            ):
                widget.setEnabled(False)
            self._comparison.hide()
            self._preview.show()
            self._render_catalog(self._filter.text().strip().casefold())
            self._catalog_selection_changed()
            return
        for widget in (
            self._location, self._back_button, self._forward_button,
            self._up_button, self._go_button, self._native_button,
            self._favorite_button, self._favorites_combo, self._view,
        ):
            widget.setEnabled(True)
        if self._select_button.text() != "Add Selected":
            self._select_button.setText("Add Selected")
            self._select_button.setAccessibleName("Add selected files")
        view = self._view.currentData()
        if view == "details":
            self._views.setCurrentWidget(self._details)
            self._details.blockSignals(True)
            try:
                selection = self._details.selectionModel()
                selection.clearSelection()
                for row in range(self._details.rowCount()):
                    item = self._details.item(row, 0)
                    if item and item.data(Qt.ItemDataRole.UserRole) in self._selected_paths:
                        selection.select(
                            self._details.model().index(row, 0),
                            QItemSelectionModel.SelectionFlag.Select
                            | QItemSelectionModel.SelectionFlag.Rows,
                        )
            finally:
                self._details.blockSignals(False)
        else:
            self._files.set_browser_view_mode(view)
            self._views.setCurrentWidget(self._files)
            self._files.blockSignals(True)
            try:
                self._files.clearSelection()
                for row in range(self._files.count()):
                    item = self._files.item(row)
                    if self._files._path_for_item(item) in self._selected_paths:
                        item.setSelected(True)
            finally:
                self._files.blockSignals(False)
        self._select_button.setEnabled(bool(self._selected_paths))
        self._selected_catalog_asset = None
        self._update_favorite_button()
        self._selection_changed()

    def _selection_changed(self):
        if self._source is not None and self._source.currentData() == "catalog":
            return
        self._selected_catalog_asset = None
        self._native_paths = None
        active_paths = self._active_view_paths()
        self._selected_paths.difference_update(self._rendered_paths)
        self._selected_paths.update(active_paths)
        paths = sorted(self._selected_paths)
        self._select_button.setEnabled(bool(paths))
        self._update_favorite_button()
        if not active_paths:
            self._preview_cancel.set()
            self._preview_cancel = threading.Event()
            self._preview_generation += 1
            self._comparison_paths = ()
            self._comparison_images = {}
            self._comparison.hide()
            self._comparison.clear()
            self._preview.show()
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Selection is hidden by the current filter"
                                  if paths else "Select a file to preview")
            self._metadata.setText(
                f"{len(paths)} selected file(s) are outside the current filter."
                if paths else "File information appears here."
            )
            return
        ordered_paths = sorted(active_paths)
        path = ordered_paths[0]
        comparison_paths = (
            tuple(ordered_paths[:2])
            if len(ordered_paths) > 1
            and all(os.path.splitext(value)[1].lower() not in _VIDEO_EXTENSIONS
                    for value in ordered_paths[:2])
            else ()
        )
        self._comparison_paths = comparison_paths
        self._comparison_images = {}
        if comparison_paths:
            self._preview.hide()
            self._comparison.show()
            self._comparison.clear()
        else:
            self._comparison.hide()
            self._comparison.clear()
            self._preview.show()
        self._preview_cancel.set()
        self._preview_cancel = threading.Event()
        self._preview_generation += 1
        generation = self._preview_generation
        self._preview.setText("Loading preview…")
        self._metadata.setText(f"Name: {os.path.basename(path)}\nLoading metadata…")
        paths_to_preview = comparison_paths or (path,)
        for preview_path in paths_to_preview:
            self._pool.start(_FilePreview(
                generation, preview_path, self._preview_cancel,
                self._preview_signals,
            ))

    def _preview_finished(self, generation, path, image, dimensions, error):
        if (generation != self._preview_generation
                or self._preview_cancel.is_set()
                or path not in self._selected_paths):
            return
        if path in self._comparison_paths:
            if isinstance(image, QImage) and not image.isNull():
                self._comparison_images[path] = image
                if path == self._comparison_paths[0]:
                    self._comparison.set_before(image)
                else:
                    self._comparison.set_after(image)
            if len(self._comparison_images) == 2:
                self._metadata.setText(
                    f"Original: {os.path.basename(self._comparison_paths[0])}\n"
                    f"Replacement: {os.path.basename(self._comparison_paths[1])}\n"
                    "Divider, zoom, and pan are synchronized."
                )
            return
        media_metadata = (error.removeprefix("Media metadata: ").strip()
                          if error and error.startswith("Media metadata: ") else "")
        if isinstance(image, QImage) and not image.isNull():
            pixmap = QPixmap.fromImage(image)
            if image.hasAlphaChannel() and len(dimensions) > 2 and dimensions[2]:
                palette = self.palette()
                base = palette.color(QPalette.ColorRole.Base)
                alternate = palette.color(QPalette.ColorRole.AlternateBase)
                if alternate == base:
                    alternate = base.darker(115)
                pixmap = QPixmap(image.size())
                painter = QPainter(pixmap)
                painter.fillRect(pixmap.rect(), base)
                cell_size = 8
                for y in range(0, image.height(), cell_size):
                    for x in range(0, image.width(), cell_size):
                        if (x // cell_size + y // cell_size) % 2:
                            painter.fillRect(
                                x, y, cell_size, cell_size, alternate,
                            )
                painter.drawImage(0, 0, image)
                painter.end()
            self._preview.setPixmap(pixmap.scaled(
                self._preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        elif error and error.startswith("Media metadata: "):
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Video file")
        else:
            self._preview.setPixmap(QPixmap())
            self._preview.setText("Preview unavailable")
        try:
            size = os.path.getsize(path)
            modified = datetime.fromtimestamp(os.path.getmtime(path)).strftime(
                "%Y-%m-%d %H:%M"
            )
            details = [
                f"Name: {os.path.basename(path)}",
                f"Type: {os.path.splitext(path)[1].lstrip('.').upper() or 'File'}",
                f"Size: {_format_size(size)}",
                f"Modified: {modified}",
            ]
            if dimensions:
                details.append(f"Dimensions: {dimensions[0]} × {dimensions[1]}")
            if media_metadata:
                details.append(f"Media: {media_metadata}")
            elif error:
                details.append(f"Preview: {error}")
            self._metadata.setText("\n".join(details))
        except OSError as exc:
            self._metadata.setText(f"{os.path.basename(path)}\nMetadata unavailable: {exc}")

    def _toggle_favorite(self):
        paths = self.selected_paths() or [self._location.text()]
        if paths and all(path in self._favorites for path in paths):
            self._favorites = [path for path in self._favorites if path not in paths]
        else:
            for path in paths:
                if path not in self._favorites and len(self._favorites) < _MAX_FAVORITES:
                    self._favorites.append(path)
        self._persist_favorites()
        self._status.setText(
            f"{len(self._favorites):,} favorite locations/files saved"
        )

    def _update_favorite_button(self):
        paths = self.selected_paths() or [self._location.text()]
        is_favorite = bool(paths) and all(path in self._favorites for path in paths)
        self._favorite_button.setText(
            "★ Unfavorite" if is_favorite else "☆ Favorite"
        )
        self._favorite_button.setAccessibleName(
            "Remove favorite files or folder" if is_favorite
            else "Favorite selected files or current folder"
        )

    def _open_native_dialog(self):
        if self._source is not None and self._source.currentData() == "catalog":
            return
        self._selected_catalog_asset = None
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Files", self._location.text(), self._native_filter,
        )
        if paths:
            self._selected_paths = set(paths)
            self._native_paths = list(paths)
            self.accept()

    def accept(self):
        if self._selected_catalog_asset is not None:
            self._render_timer.stop()
            self._selection_timer.stop()
            self._render_pending = None
            self._scan_cancel.set()
            self._preview_cancel.set()
            super().accept()
            return
        paths = self.selected_paths() or sorted(self._selected_paths)
        if not paths:
            QMessageBox.information(self, "No files selected", "Select one or more files.")
            return
        self._render_timer.stop()
        self._selection_timer.stop()
        self._render_pending = None
        self._selected_paths = set(paths)
        self._scan_cancel.set()
        self._preview_cancel.set()
        super().accept()

    def reject(self):
        self._render_timer.stop()
        self._selection_timer.stop()
        self._render_pending = None
        self._scan_cancel.set()
        self._preview_cancel.set()
        super().reject()


def _format_size(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _format_modified(timestamp):
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "Unknown"
