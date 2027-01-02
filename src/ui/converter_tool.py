"""
File Converter tab widget.
"""
import datetime
import html
import json
import os
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QFileSystemWatcher, QEvent, QThread, Qt, QTimer, pyqtSignal, pyqtSlot
from .alpha_tool import _FileCollectThread
from PyQt6.QtGui import QImage, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QSpinBox, QCheckBox, QFileDialog, QDialog,
    QProgressBar, QGroupBox, QGridLayout, QScrollArea,
    QLineEdit, QSplitter, QMessageBox, QTextEdit,
    QAbstractSpinBox, QSlider, QApplication, QBoxLayout, QSizePolicy,
)

from ..core.alpha_processor import collect_files, SUPPORTED_READ
from ..core.atomic_output import staged_output_path
from ..core.conversion_recipes import (
    recipe_target_format, resolve_folder_references, validate_recipe,
)
from ..core.converter_batch_jobs import (
    BatchJobError, BatchJournalUnavailable, ConverterBatchJournal,
)
from ..core.file_converter import (
    OUTPUT_FORMAT_LIST, SUPPORTED_OUTPUT_FORMATS, FORMAT_DESCRIPTIONS, DDS_VARIANT_OPTIONS,
    dds_compression_available, get_gif_frame_count, optional_pillow_output_limits,
    output_format_discards_alpha, output_format_unavailable_reason,
)
from ..core.worker import ConverterWorker
from .drop_list import DropFileList
from .gif_frame_picker import GifFramePickerDialog
from .gif_builder import GifBuilderDialog
from .preview_pane import BeforeAfterWidget, _ConverterPreviewLoader
from .converter_recipe_dialog import ConverterRecipeDialog
from ._ui_utils import set_primary_action
from .video_tool import _VIDEO_EXTS


def _converter_capability_summary() -> str:
    unavailable = optional_pillow_output_limits()
    compressed_dds = dds_compression_available()
    parts: list[str] = []
    if unavailable:
        formats = ", ".join(name for name, _reason in unavailable)
        parts.append(f"optional exports limited ({formats} fall back to PNG)")
    if compressed_dds:
        parts.append("standard image conversion and raw/compressed DDS output are ready")
    else:
        parts.append(
            "standard image conversion and raw DDS output are ready; "
            "compressed BC1/DXT1, BC2/DXT3, and BC3/DXT5 variants need ImageMagick/wand"
        )
    prefix = "Limited:" if unavailable or not compressed_dds else "Ready:"
    return prefix + " " + " ".join(parts)


def _converter_capability_has_limits() -> bool:
    return bool(optional_pillow_output_limits() or not dds_compression_available())


def _converter_capability_details() -> str:
    unavailable = optional_pillow_output_limits()
    lines = [_converter_capability_summary()]
    if unavailable:
        lines.append("")
        lines.append("Unavailable optional exports in this Pillow build:")
        for name, reason in unavailable:
            lines.append(f"• {name}: {reason}")
    if not dds_compression_available():
        lines.append("")
        lines.append(
            "Compressed DDS output requires ImageMagick/wand runtime support; Auto, RGB, and RGBA DDS output still work."
        )
    return "\n".join(lines)


def _converter_next_step_text(has_files: bool, preview_path: str, preview_loading: bool) -> str:
    if not has_files:
        return "Next step: add files or a folder, choose an output format, then preview or convert."
    if preview_loading:
        return "Next step: wait for the live preview to finish, then confirm the output settings and run the batch."
    if preview_path:
        return "Next step: review the live preview, adjust output settings, then convert or export any grouped failure details."
    return "Next step: select a queued file to preview the current output format, then convert when ready."


def _has_folder_references(recipe: dict | None) -> bool:
    return bool(recipe and any(
        step["operation"] == "alpha_transfer" and "reference_folder" in step
        for step in recipe["steps"]
    ))


class _FolderReferenceMonitor(QThread):
    """Recheck recursive matching off the UI thread when folder membership changes."""

    changed = pyqtSignal()
    updated = pyqtSignal(object, str)
    _live_threads: set = set()
    poll_interval = 1.0

    def __init__(self, recipe: dict, source_root: str, source: str,
                 initial_recipe: dict | None, initial_error: str):
        super().__init__()
        self._recipe = recipe
        self._source_root = source_root
        self._source = source
        self._initial = (initial_recipe, initial_error)
        self._stopped = threading.Event()
        self._roots = [Path(source_root).resolve()]
        self._roots.extend(
            Path(step["reference_folder"]).resolve() for step in recipe["steps"]
            if step["operation"] == "alpha_transfer" and "reference_folder" in step
        )

    def start(self, priority=QThread.Priority.InheritPriority) -> None:
        self._live_threads.add(self)
        self.finished.connect(self._release)
        try:
            super().start(priority)
        except Exception:
            self._live_threads.discard(self)
            raise

    def _release(self) -> None:
        self._live_threads.discard(self)
        self.deleteLater()

    def stop(self) -> None:
        self._stopped.set()

    def _membership(self) -> tuple:
        trees = []
        for root in self._roots:
            entries = []
            pending = [("", root)]
            while pending and not self._stopped.is_set():
                relative, directory = pending.pop()
                with os.scandir(directory) as children:
                    for child in children:
                        if self._stopped.is_set():
                            return ()
                        name = os.path.join(relative, child.name)
                        is_dir = child.is_dir(follow_symlinks=False)
                        entries.append((name, is_dir, child.is_symlink()))
                        if is_dir:
                            pending.append((name, Path(child.path)))
            trees.append(tuple(sorted(entries)))
        return tuple(trees)

    def run(self) -> None:
        previous = None
        initial = True
        while not self._stopped.is_set():
            try:
                membership = self._membership()
                scan_error = ""
            except OSError as exc:
                scan_error = str(exc)
                membership = ("error", scan_error)
            if self._stopped.is_set():
                return
            if membership != previous:
                if not initial:
                    self.changed.emit()
                try:
                    if scan_error:
                        raise OSError(scan_error)
                    result = resolve_folder_references(
                        self._recipe, self._source_root, [self._source]
                    )[self._source]
                    error = ""
                    if self._membership() != membership:
                        if initial:
                            self.changed.emit()
                        initial = False
                        previous = None
                        continue
                except (OSError, ValueError) as exc:
                    result, error = None, str(exc)
                if self._stopped.is_set():
                    return
                if not initial or (result, error) != self._initial:
                    if initial:
                        self.changed.emit()
                    self.updated.emit(result, error)
                previous = membership
                initial = False
            self._stopped.wait(self.poll_interval)


def _gif_frame_rect(gif, frame_img) -> tuple[int, int, int, int]:
    """Return the logical update rectangle for the current GIF frame."""
    rect = getattr(gif, "dispose_extent", None)
    if isinstance(rect, tuple) and len(rect) == 4:
        return rect
    tile = getattr(gif, "tile", None)
    if tile:
        candidate = tile[0][1]
        if isinstance(candidate, tuple) and len(candidate) == 4:
            return candidate
    return (0, 0, frame_img.width, frame_img.height)


class _ConverterJournalCreateThread(QThread):
    created = pyqtSignal(str)
    failed = pyqtSignal(object)

    def __init__(self, journal, config: dict, files: list[str], aliases: dict[str, str], parent=None):
        super().__init__(parent)
        self._journal = journal
        self._config = config
        self._files = files
        self._aliases = aliases

    def run(self):
        try:
            self.created.emit(
                self._journal.create(self._config, self._files, self._aliases)
            )
        except Exception as exc:
            self.failed.emit(exc)


class ConverterTab(QWidget):
    """Tab widget for batch file-format conversion."""

    # Emitted after every successful batch: carries the count of files converted.
    # MainWindow connects this to check for processing-based theme unlocks.
    processing_done = pyqtSignal(int)
    # Emitted when a batch finishes with at least one error (carries error count).
    processing_error = pyqtSignal(int)
    # Emitted when a batch starts (before the worker thread is launched).
    processing_started = pyqtSignal()
    # Emitted the very first time a conversion batch completes successfully.
    # MainWindow uses this to trigger the 'first conversion' theme unlock.
    first_conversion = pyqtSignal()
    # Emitted whenever at least one file is added to the queue.
    files_added = pyqtSignal()
    # Emitted whenever files are removed from the queue.
    files_removed = pyqtSignal()
    # Emitted when the entire file queue is cleared at once.
    list_cleared = pyqtSignal()
    # Emitted when files are first dragged over the drop zone.
    drag_entered = pyqtSignal()
    # Emitted when the output directory is changed (browse or typed).
    # Carries the new path string (empty string = same as source).
    output_dir_changed = pyqtSignal(str)
    status_notice = pyqtSignal(str, int)
    queue_status_changed = pyqtSignal(str)
    SHORTCUT_DEFS = (
        ("converter_run", "F5", "Start conversion batch", "Converter"),
        ("converter_stop", "Escape", "Stop the current operation", "Converter"),
        ("converter_add_files", "Ctrl+O", "Add files to the queue", "Converter"),
        ("converter_add_folder", "Ctrl+Shift+O", "Add a folder to the queue", "Converter"),
    )

    def __init__(self, settings_manager, parent=None):
        super().__init__(parent)
        self._settings = settings_manager
        self._batch_journal = ConverterBatchJournal()
        self._batch_create_thread = None
        self._pending_batch_config = None
        self._pending_format_unavailable = ""
        self._closing = False
        self._worker = None
        # Background file-collection thread (avoids UI freeze on large folders)
        self._collect_thread: _FileCollectThread | None = None
        # ETA tracking for large batch runs
        self._batch_start_time: float = 0.0
        self._batch_total: int = 0
        self._stop_requested = False
        self._batch_outputs: dict[str, str] = {}
        # Track source files so we can record history
        self._last_run_files: list[str] = []
        self._last_run_format: str = ""
        self._last_run_source_aliases: dict[str, str] = {}
        self._last_run_options: dict[str, object] = {}
        self._last_failed_files: list[str] = []
        # Cached aspect ratio (w, h) of the currently selected file
        # to avoid re-opening the image on every width spinbox tick.
        self._cached_aspect: tuple[int, int] | None = None
        # Active preview loader (kept so signals can be disconnected when
        # a new file or format is selected before the old thread finishes).
        self._preview_loader: _ConverterPreviewLoader | None = None
        self._preview_request_id: int = 0
        self._current_preview_path: str = ""
        self._preview_file_signatures: dict[str, tuple | None] = {}
        self._preview_folder_reference = False
        self._folder_preview_monitor: _FolderReferenceMonitor | None = None
        self._folder_preview_generation = 0
        self._preview_watcher = QFileSystemWatcher(self)
        self._preview_watcher.fileChanged.connect(self._on_preview_input_changed)
        # Debounce timer: waits 150 ms after the last format/quality change
        # before refreshing the preview so rapid spin-box steps don't each
        # kick off a separate background conversion.
        self._preview_debounce = QTimer(self)
        self._preview_debounce.setSingleShot(True)
        self._preview_debounce.setInterval(150)
        self._preview_debounce.timeout.connect(self._update_converted_preview)
        # Persistent staging for selected GIF frames so interrupted batches can
        # be resumed after the application exits.
        self._gif_temp_dir: Path | None = None
        self._gif_frame_sources: dict[str, str] = {}
        # Flag: True when the 'before' side of the compare widget is showing an
        # animated GIF via QMovie.  When set, _on_preview_ready skips
        # set_before() so the animation isn't replaced by a static first-frame.
        self._before_is_animated: bool = False
        # Track the effective output directory used for the last run so the
        # completion message can tell the user where files were saved.
        self._last_run_out_dir: str | None = None
        # Spinner timer: animates the run button text while converting
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(150)
        self._spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self._spinner_idx = 0
        self._spinner_timer.timeout.connect(self._tick_spinner)
        self._setup_ui()
        self.queue_status_changed.connect(self._refresh_session_status)
        self._setup_shortcuts()
        self._refresh_session_status()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _setup_ui(self):
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(10, 10, 10, 10)
        outer_layout.setSpacing(8)
        self._content_scroll = QScrollArea()
        self._content_scroll.setWidgetResizable(True)
        self._content_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._content_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer_layout.addWidget(self._content_scroll)
        self._content = QWidget()
        self._content_scroll.setWidget(self._content)
        main_layout = QVBoxLayout(self._content)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # Header – uses the default-theme label; updated to the active theme via update_theme()
        from .theme_engine import get_theme_tab_labels
        _default_labels = get_theme_tab_labels("Panda Dark")
        _conv_prefix = _default_labels[1].split("  ", 1)[0] if "  " in _default_labels[1] else "🔄"
        hdr = QLabel(f"{_conv_prefix}  File Converter")
        hdr.setObjectName("header")
        hdr.setWordWrap(True)
        self._hdr = hdr
        main_layout.addWidget(hdr)

        self._capability_lbl = QLabel(_converter_capability_summary())
        self._capability_lbl.setWordWrap(True)
        self._capability_lbl.setProperty(
            "capabilityState", "limited" if _converter_capability_has_limits() else "ready"
        )
        self._capability_lbl.setToolTip(_converter_capability_details())
        self._capability_lbl.clear()
        self._capability_lbl.hide()
        main_layout.addWidget(self._capability_lbl)
        self._session_status_lbl = QLabel("")
        self._session_status_lbl.setWordWrap(True)
        self._session_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._session_status_lbl.setProperty("toolGuidance", True)
        self._session_status_lbl.hide()
        main_layout.addWidget(self._session_status_lbl)
        self._next_step_lbl = QLabel("Next step: add files or a folder, choose an output format, then preview or convert.", self._content)
        self._next_step_lbl.setWordWrap(True)
        self._next_step_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_step_lbl.setProperty("toolGuidance", True)
        self._next_step_lbl.clear()
        self._next_step_lbl.hide()

        self._workspace_layout = main_layout
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.setChildrenCollapsible(False)

        # ---- Left: input files (scrollable) + preview (always visible) ----
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 4, 0)
        lv.setSpacing(5)

        lbl_files = QLabel("Input Files / Folders  (drag & drop supported)")
        lbl_files.setWordWrap(True)
        lbl_files.setObjectName("section")
        self._lbl_files = lbl_files
        lv.addWidget(lbl_files)

        btn_row = QHBoxLayout()
        self._btn_add_files = QPushButton("Add Files")
        self._btn_add_files.setAccessibleName("Add files to conversion queue")
        self._btn_asset_browser = QPushButton("Visual Browse…")
        self._btn_asset_browser.setAccessibleName("Browse files visually")
        self._btn_add_folder = QPushButton("Add Folder")
        self._btn_add_folder.setAccessibleName("Add folder to conversion queue")
        self._btn_clear = QPushButton("Clear")
        self._btn_clear.setAccessibleName("Clear conversion queue")
        btn_row.addWidget(self._btn_add_files)
        btn_row.addWidget(self._btn_asset_browser)
        btn_row.addWidget(self._btn_add_folder)
        btn_row.addWidget(self._btn_clear)
        lv.addLayout(btn_row)

        self._recursive_check = QCheckBox("Include subfolders")
        self._recursive_check.setChecked(
            self._settings.get("converter_recursive", True)
        )
        lv.addWidget(self._recursive_check)

        # Output folder – placed here (adjacent to input) so source and
        # destination are together and the layout reads top-to-bottom.
        grp_out = QGroupBox("Output")
        self._grp_out = grp_out
        go_layout = QGridLayout(grp_out)
        go_layout.setContentsMargins(8, 12, 8, 10)
        go_layout.setColumnStretch(0, 0)
        go_layout.setColumnStretch(1, 1)
        go_layout.setColumnStretch(2, 0)
        go_layout.setHorizontalSpacing(12)
        go_layout.setVerticalSpacing(10)

        lbl_out = QLabel("Output folder:")
        lbl_out.setMinimumWidth(100)
        lbl_out.setMinimumHeight(24)
        self._lbl_out = lbl_out
        go_layout.addWidget(lbl_out, 0, 0)
        self._out_dir_edit = QLineEdit()
        lbl_out.setBuddy(self._out_dir_edit)
        self._out_dir_edit.setAccessibleName("Output folder")
        self._out_dir_edit.setPlaceholderText("Same as source (default)")
        self._out_dir_edit.setMinimumHeight(28)
        saved_out = self._settings.get("converter_output_dir", "")
        if saved_out:
            self._out_dir_edit.setText(saved_out)
        self._btn_out_dir = QPushButton("Browse…")
        self._btn_out_dir.setAccessibleName("Choose output folder")
        self._btn_out_dir.setMinimumWidth(80)
        self._btn_out_dir.setMinimumHeight(28)
        go_layout.addWidget(self._out_dir_edit, 0, 1)
        go_layout.addWidget(self._btn_out_dir, 0, 2)

        lbl_suffix = QLabel("Filename suffix:")
        lbl_suffix.setMinimumHeight(24)
        self._lbl_suffix = lbl_suffix
        go_layout.addWidget(lbl_suffix, 1, 0)
        self._suffix_edit = QLineEdit()
        lbl_suffix.setBuddy(self._suffix_edit)
        self._suffix_edit.setAccessibleName("Filename suffix")
        self._suffix_edit.setPlaceholderText("e.g. _converted  (blank = overwrite source)")
        self._suffix_edit.setMinimumHeight(28)
        saved_suffix = self._settings.get("output_suffix", "")
        if saved_suffix:
            self._suffix_edit.setText(saved_suffix)
        go_layout.addWidget(self._suffix_edit, 1, 1, 1, 2)

        self._lbl_collision = QLabel("If output exists:")
        self._lbl_collision.setMinimumHeight(24)
        go_layout.addWidget(self._lbl_collision, 2, 0)
        self._collision_policy_combo = QComboBox()
        self._collision_policy_combo.addItem("Overwrite", userData="overwrite")
        self._collision_policy_combo.addItem("Skip existing", userData="skip")
        self._collision_policy_combo.addItem("Keep both", userData="keep_both")
        self._collision_policy_combo.setAccessibleName("Output collision policy")
        self._collision_policy_combo.setToolTip(
            "Choose whether an existing destination is replaced, skipped, or preserved "
            "by writing a numbered copy. Identical output bytes are not rewritten."
        )
        self._collision_policy_combo.setAccessibleDescription(
            self._collision_policy_combo.toolTip()
        )
        self._lbl_collision.setBuddy(self._collision_policy_combo)
        saved_collision_policy = self._settings.get(
            "converter_collision_policy", "overwrite"
        )
        collision_index = self._collision_policy_combo.findData(saved_collision_policy)
        self._collision_policy_combo.setCurrentIndex(max(0, collision_index))
        go_layout.addWidget(self._collision_policy_combo, 2, 1, 1, 2)

        # ---- File list area (inside the scrollable controls panel) ----
        list_area = QWidget()
        la_layout = QVBoxLayout(list_area)
        la_layout.setContentsMargins(0, 0, 0, 0)
        la_layout.setSpacing(4)

        self._file_list = DropFileList()
        self._file_list.setMinimumHeight(180)
        self._file_list.setToolTip(
            "Files queued for conversion.\n"
            "• Drag files/folders here from Explorer/Finder\n"
            "• Delete key or right-click → Remove Selected\n"
            "• Right-click → Thumbnails to toggle image previews"
        )
        la_layout.addWidget(self._file_list, 1)

        self._file_count_lbl = QLabel("0 files  |  F5 to convert  |  Esc to stop")
        self._file_count_lbl.setWordWrap(True)
        self._file_count_lbl.setObjectName("subheader")
        la_layout.addWidget(self._file_count_lbl)

        lv.addWidget(list_area, 1)
        self._file_list_area = list_area
        self._left_layout = lv
        lv.addWidget(grp_out)

        # Wrap controls + file-list in a scroll area so they remain
        # accessible on smaller windows.  The preview pane lives OUTSIDE
        # this scroll area so it is never hidden by a layout size constraint.
        # Do NOT set an explicit minimum height here: the QVBoxLayout already
        # computes a natural minimum (~370 px) from its children, and the
        # scroll area respects that value.  An explicit override smaller than
        # the natural minimum (e.g. 300 px) would allow the scroll area to
        # squish the widget below its natural minimum, causing rows in the
        # Output group-box and the file list to visually overlap.
        left_scroll = QScrollArea()
        left_scroll.setWidget(left)
        left_scroll.setWidgetResizable(True)
        left_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        left_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._left_scroll = left_scroll

        # ---- Preview area (outside scroll area, always visible) ----
        # Mirrors the Alpha & RGBA Adjuster tab's before/after compare layout:
        # [source info panel] [BeforeAfterWidget] [output info panel]
        preview_area = QWidget()
        pa_layout = QVBoxLayout(preview_area)
        pa_layout.setContentsMargins(0, 0, 0, 0)
        pa_layout.setSpacing(2)

        preview_lbl = QLabel("Source / Output Preview  ◀▶ drag to compare")
        preview_lbl.setObjectName("section")
        preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_lbl.setWordWrap(True)
        self._preview_lbl = preview_lbl
        pa_layout.addWidget(preview_lbl)

        # Row: [Source info panel] [BeforeAfterWidget] [Output info panel]
        preview_row = QHBoxLayout()
        self._preview_row = preview_row
        preview_row.setContentsMargins(0, 0, 0, 0)
        preview_row.setSpacing(4)

        def _make_info_panel() -> QLabel:
            """Return a small label for source/output metadata."""
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            # Font-metric width so the panel stays wide enough at any DPI /
            # font-size combination.
            from PyQt6.QtGui import QFontMetrics
            from PyQt6.QtWidgets import QApplication
            fm = QFontMetrics(QApplication.font())
            lbl.setMinimumWidth(fm.horizontalAdvance("9999×9999") + 8)
            lbl.setWordWrap(True)
            lbl.setObjectName("stats_panel")
            lbl.setContentsMargins(2, 4, 2, 4)
            return lbl

        self._source_info_lbl = _make_info_panel()
        self._output_info_lbl = _make_info_panel()

        self._compare = BeforeAfterWidget()
        self._compare.setMinimumHeight(180)
        self._compare.setToolTip(
            "Drag the ◀▶ handle to compare the source image with the converted output.\n"
            "Left side = source (original format).  Right side = output (target format)."
        )

        preview_row.addWidget(self._source_info_lbl, 0)
        preview_row.addWidget(self._compare, 1)
        preview_row.addWidget(self._output_info_lbl, 0)
        pa_layout.addLayout(preview_row, 1)

        # Redock button: shown when compare is popped out (item 15)
        self._btn_dock_back = QPushButton("⇙  Redock Preview")
        self._btn_dock_back.setMinimumHeight(30)
        self._btn_dock_back.setToolTip(
            "The preview is currently in a floating window.\n"
            "Click to close the floating window and redock the preview here."
        )
        self._btn_dock_back.setAccessibleName("Redock preview")
        self._btn_dock_back.setAccessibleDescription(self._btn_dock_back.toolTip())
        self._btn_dock_back.setVisible(False)
        self._btn_dock_back.clicked.connect(self._on_dock_back_clicked)
        pa_layout.addWidget(self._btn_dock_back)

        # GIF speed slider – only visible when the selected source is an
        # animated GIF; hidden for all other file types.
        self._gif_speed_widget = QWidget()
        self._gif_speed_widget.setVisible(False)
        self._batch_error_reasons: Counter[str] = Counter()
        self._batch_error_files: dict[str, list[str]] = {}
        self._batch_failure_details: list[dict[str, str]] = []
        self._thumbnail_failure_log_count = 0
        self._last_batch_import_note = ""
        self._last_thumb_pause_count = 0
        self._dds_compression_available = dds_compression_available()
        self._recipe_presets = self._load_recipe_presets()
        speed_layout = QHBoxLayout(self._gif_speed_widget)
        speed_layout.setContentsMargins(4, 2, 4, 2)
        speed_layout.setSpacing(8)

        speed_lbl = QLabel("GIF Speed:")
        speed_layout.addWidget(speed_lbl)

        self._gif_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self._gif_speed_slider.setRange(10, 500)
        self._gif_speed_slider.setValue(100)
        self._gif_speed_slider.setTickInterval(50)
        self._gif_speed_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self._gif_speed_slider.setToolTip(
            "Adjust GIF playback speed in the preview.\n"
            "100 % = normal speed.  Drag right to speed up, left to slow down."
        )
        speed_layout.addWidget(self._gif_speed_slider, 1)

        self._gif_speed_value_lbl = QLabel("100 %")
        self._gif_speed_value_lbl.setMinimumWidth(48)
        self._gif_speed_value_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        speed_layout.addWidget(self._gif_speed_value_lbl)
        pa_layout.addWidget(self._gif_speed_widget)

        # Left column: vertical splitter – controls/file-list on top
        # (scrollable), preview on the bottom (always fully visible).
        # This matches the layout structure used by the Alpha & RGBA Adjuster tab.
        left_vsplit = QSplitter(Qt.Orientation.Vertical)
        left_vsplit.setChildrenCollapsible(False)
        left_vsplit.addWidget(left_scroll)
        left_vsplit.addWidget(preview_area)
        left_vsplit.setSizes([420, 280])
        self._left_vsplit = left_vsplit
        self._preview_area = preview_area
        splitter.addWidget(left_vsplit)

        # ---- Right: options ----
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 0, 0, 0)
        rv.setSpacing(6)

        # Run controls – at the very top so the Convert button is always
        # immediately visible when the tab is opened.
        run_row = QHBoxLayout()
        self._btn_run = QPushButton("▶  Convert  [F5]")
        self._btn_run.setObjectName("accent")
        set_primary_action(self._btn_run)
        self._btn_run.setMinimumHeight(40)
        self._btn_run.setAccessibleName("Convert queued files")
        self._btn_run.setAccessibleDescription(
            "Start converting the queued files using the selected output format."
        )
        self._btn_stop = QPushButton("■  Stop  [Esc]")
        self._btn_stop.setEnabled(False)
        self._btn_stop.setAccessibleName("Stop conversion")
        self._btn_stop.setAccessibleDescription(
            "Stop the current conversion batch."
        )
        self._btn_resume_batch = QPushButton("↻")
        self._btn_resume_batch.setAccessibleName("Resume saved batch")
        self._btn_resume_batch.setMinimumWidth(40)
        self._btn_resume_batch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_resume_batch.setToolTip(
            "Resume the newest interrupted batch after verifying its inputs and outputs (Ctrl+Shift+R)."
        )
        self._btn_resume_batch.setEnabled(
            bool(self._batch_journal.list_resumable())
        )
        run_row.addWidget(self._btn_run, 1)
        run_row.addWidget(self._btn_stop)
        run_row.addWidget(self._btn_resume_batch)
        rv.addLayout(run_row)

        self._progress = QProgressBar()
        self._progress.setTextVisible(True)
        rv.addWidget(self._progress)

        self._status_lbl = QLabel("")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setObjectName("subheader")
        rv.addWidget(self._status_lbl)

        # Output format
        grp_fmt = QGroupBox("Basic · Output Format")
        self._grp_fmt = grp_fmt
        self._grp_fmt_full_title = grp_fmt.title()
        gf_layout = QGridLayout(grp_fmt)
        gf_layout.setContentsMargins(8, 12, 8, 10)
        gf_layout.setColumnStretch(0, 0)
        gf_layout.setColumnStretch(1, 1)
        gf_layout.setHorizontalSpacing(12)
        gf_layout.setVerticalSpacing(10)

        lbl_fmt = QLabel("Convert to:")
        lbl_fmt.setMinimumHeight(24)
        self._lbl_fmt = lbl_fmt
        gf_layout.addWidget(lbl_fmt, 0, 0)
        self._fmt_combo = QComboBox()
        self._fmt_combo.setMinimumWidth(140)
        self._fmt_combo.setMinimumHeight(28)
        for i, (name, ext) in enumerate(OUTPUT_FORMAT_LIST):
            self._fmt_combo.addItem(f"{name}  ({ext})", userData=(name, ext))
            desc = FORMAT_DESCRIPTIONS.get(name, "")
            unavailable_reason = output_format_unavailable_reason(name)
            if unavailable_reason:
                desc = (
                    f"{desc}\n\nUnavailable in this build:\n{unavailable_reason}"
                    if desc else unavailable_reason
                )
            if desc:
                self._fmt_combo.setItemData(i, desc, Qt.ItemDataRole.ToolTipRole)
        gf_layout.addWidget(self._fmt_combo, 0, 1)

        # Restore last-used format
        last_fmt = self._settings.get("last_converter_format", "PNG")
        idx = self._fmt_combo.findText(last_fmt, Qt.MatchFlag.MatchContains)
        if idx >= 0:
            self._fmt_combo.setCurrentIndex(idx)

        rv.addWidget(grp_fmt)
        self._advanced_toggle = QPushButton("▶  Advanced")
        self._advanced_toggle.setCheckable(True)
        self._advanced_toggle.installEventFilter(self)
        advanced_group = QWidget()
        advanced_layout = QVBoxLayout(advanced_group)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setSpacing(4)
        advanced_layout.addWidget(self._advanced_toggle)
        self._advanced_hint = QLabel(
            "Collapsing only hides controls; enabled settings still apply."
        )
        self._advanced_hint.setWordWrap(True)
        self._advanced_hint.setProperty("toolGuidance", True)
        advanced_layout.addWidget(self._advanced_hint)
        self._advanced_status = QLabel()
        self._advanced_status.setWordWrap(True)
        self._advanced_status.setProperty("toolGuidance", True)
        advanced_layout.addWidget(self._advanced_status)
        self._advanced_group = advanced_group
        rv.addWidget(advanced_group)
        self._grp_encoding = QGroupBox("Encoding & Metadata")
        self._grp_encoding_full_title = self._grp_encoding.title()
        ge_layout = QGridLayout(self._grp_encoding)
        ge_layout.setContentsMargins(8, 12, 8, 10)
        ge_layout.setHorizontalSpacing(12)
        ge_layout.setVerticalSpacing(10)
        ge_layout.setColumnStretch(1, 1)

        lbl_quality = QLabel("Quality (JPEG/WEBP/AVIF/JPEG2000):")
        lbl_quality.setWordWrap(True)
        lbl_quality.setMinimumHeight(24)
        self._lbl_quality = lbl_quality
        ge_layout.addWidget(lbl_quality, 0, 0)
        self._quality_spin = QSpinBox()
        self._quality_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._quality_spin.setRange(1, 100)
        self._quality_spin.setMinimumHeight(28)
        self._quality_spin.setValue(self._settings.get("last_converter_quality", 90))
        ge_layout.addWidget(self._quality_spin, 0, 1)

        self._lbl_dds_variant = QLabel("DDS variant:")
        self._lbl_dds_variant.setMinimumHeight(24)
        ge_layout.addWidget(self._lbl_dds_variant, 1, 0)
        self._dds_variant_combo = QComboBox()
        self._dds_variant_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._dds_variant_combo.setMinimumContentsLength(10)
        self._dds_variant_combo.setMinimumHeight(28)
        for label, value in DDS_VARIANT_OPTIONS:
            self._dds_variant_combo.addItem(label, userData=value)
            if value in {"dxt1", "dxt3", "dxt5"} and not self._dds_compression_available:
                idx = self._dds_variant_combo.count() - 1
                self._dds_variant_combo.setItemData(
                    idx,
                    f"{label} requires ImageMagick/wand; choose Auto/RGB/RGBA if unavailable.",
                    Qt.ItemDataRole.ToolTipRole,
                )
        saved_dds_variant = self._settings.get("last_converter_dds_variant", "auto")
        dds_idx = max(0, self._dds_variant_combo.findData(saved_dds_variant))
        self._dds_variant_combo.setCurrentIndex(dds_idx)
        self._sync_dds_variant_availability()
        self._dds_variant_combo.setToolTip(
            "Choose how DDS output should be written.\n"
            "Auto keeps opaque images as RGB DDS and transparent images as RGBA DDS.\n"
            "Compressed BC1/DXT1, BC2/DXT3, and BC3/DXT5 variants need ImageMagick/wand."
        )
        self._dds_variant_combo.setAccessibleDescription(
            "Choose raw DDS output or compressed BC1/DXT1, BC2/DXT3, and BC3/DXT5 variants. "
            "Compressed variants need ImageMagick/wand."
        )
        ge_layout.addWidget(self._dds_variant_combo, 1, 1)

        self._dds_array_layer_check = QCheckBox("DDS array layer:")
        self._dds_array_layer_check.setAccessibleName("Select DDS DX10 2D array layer")
        self._dds_array_layer_check.setChecked(
            bool(self._settings.get("converter_dds_array_layer_enabled", False))
        )
        self._dds_array_layer_check.setToolTip(
            "Explicitly choose one layer from a DX10 2D texture array when reading DDS input. "
            "Disabled by default so arrays are never silently reduced to an arbitrary surface. "
            "Only BC1–BC5 UNORM and supported uncompressed DXGI formats are handled. "
            "DDS previews are disabled while a layer is selected; queue thumbnails use Auto. "
            "GIF Builder cannot use this selection and will not open until it is disabled."
        )
        ge_layout.addWidget(self._dds_array_layer_check, 2, 0)
        self._dds_array_layer_spin = QSpinBox()
        self._dds_array_layer_spin.setRange(0, 2047)
        self._dds_array_layer_spin.setValue(
            int(self._settings.get("converter_dds_array_layer", 0))
        )
        self._dds_array_layer_spin.setEnabled(self._dds_array_layer_check.isChecked())
        self._dds_array_layer_spin.setAccessibleName("DDS array layer index")
        self._dds_array_layer_spin.setToolTip(
            "Zero-based DX10 array layer index (maximum 2047)."
        )
        ge_layout.addWidget(self._dds_array_layer_spin, 2, 1)
        self._dds_array_layer_check.toggled.connect(
            lambda checked: self._settings.set("converter_dds_array_layer_enabled", checked)
        )
        self._dds_array_layer_check.toggled.connect(self._dds_array_layer_spin.setEnabled)
        self._dds_array_layer_spin.valueChanged.connect(
            lambda value: self._settings.set("converter_dds_array_layer", value)
        )

        self._keep_metadata_check = QCheckBox("Preserve metadata (EXIF/ICC)")
        self._keep_metadata_check.setAccessibleName("Preserve metadata (EXIF/ICC)")
        self._keep_metadata_check.setChecked(
            bool(self._settings.get("converter_keep_metadata", False))
        )
        self._keep_metadata_check.setToolTip(
            "Copy EXIF, ICC profile, and DPI data from the source file to the output.\n"
            "Supported for JPEG, PNG, WEBP, TIFF, and AVIF outputs.\n"
            "TIFF-to-TIFF preserves all decodable pages and supported per-page metadata.\n"
            "Other outputs export page 1 only. Previews show page 1 only.\n"
            "Private TIFF tags and original compression/layout are not guaranteed."
        )
        ge_layout.addWidget(self._keep_metadata_check, 3, 0, 1, 2)
        self._tim_palette_check = QCheckBox("TIM palette: off=Auto")
        self._tim_palette_check.setAccessibleName("Select TIM input palette")
        self._tim_palette_check.setToolTip(
            "Auto uses the default TIM palette. When enabled, the same zero-based "
            "palette index applies to every TIM input in the batch; non-TIM files "
            "are unaffected. Direct-color TIM files and files without that palette "
            "fail individually. TIM previews and thumbnails do not show the selected palette. "
            "GIF Builder cannot use this selection and will not open until it is disabled."
        )
        self._tim_palette_check.setAccessibleDescription(self._tim_palette_check.toolTip())
        ge_layout.addWidget(self._tim_palette_check, 4, 0)
        self._tim_palette_spin = QSpinBox()
        self._tim_palette_spin.setRange(0, 2147483647)
        self._tim_palette_spin.setEnabled(False)
        self._tim_palette_spin.setAccessibleName("TIM palette index, zero based")
        self._tim_palette_spin.setToolTip(
            "Zero-based palette index, in CLUT row-major order, for every TIM input."
        )
        ge_layout.addWidget(self._tim_palette_spin, 4, 1)
        self._tim_palette_check.toggled.connect(self._tim_palette_spin.setEnabled)
        rv.addWidget(self._grp_encoding)

        # Resize (optional)
        grp_resize = QGroupBox("Resize (optional)")
        self._grp_resize = grp_resize
        gr_layout = QGridLayout(grp_resize)
        gr_layout.setContentsMargins(8, 12, 8, 10)
        gr_layout.setColumnStretch(0, 0)
        gr_layout.setColumnStretch(1, 1)
        gr_layout.setHorizontalSpacing(12)
        gr_layout.setVerticalSpacing(10)

        self._resize_check = QCheckBox("Enable resize")
        gr_layout.addWidget(self._resize_check, 0, 0, 1, 2)

        lbl_w = QLabel("Width:")
        lbl_w.setMinimumHeight(24)
        gr_layout.addWidget(lbl_w, 1, 0)
        self._width_spin = QSpinBox()
        self._width_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._width_spin.setRange(1, 32768)
        self._width_spin.setValue(1024)
        self._width_spin.setMinimumHeight(26)
        self._width_spin.setEnabled(False)
        gr_layout.addWidget(self._width_spin, 1, 1)

        lbl_h = QLabel("Height:")
        lbl_h.setMinimumHeight(24)
        gr_layout.addWidget(lbl_h, 2, 0)
        self._height_spin = QSpinBox()
        self._height_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._height_spin.setRange(1, 32768)
        self._height_spin.setValue(1024)
        self._height_spin.setMinimumHeight(26)
        self._height_spin.setEnabled(False)
        gr_layout.addWidget(self._height_spin, 2, 1)

        self._lock_aspect_check = QCheckBox("Lock aspect ratio")
        self._lock_aspect_check.setEnabled(False)
        self._lock_aspect_check.setChecked(True)
        gr_layout.addWidget(self._lock_aspect_check, 3, 0, 1, 2)

        for label, control, name in (
            (lbl_fmt, self._fmt_combo, "Output format"),
            (lbl_quality, self._quality_spin, "Output quality (1–100)"),
            (self._lbl_dds_variant, self._dds_variant_combo, "DDS output variant"),
            (lbl_w, self._width_spin, "Output width (pixels)"),
            (lbl_h, self._height_spin, "Output height (pixels)"),
        ):
            label.setBuddy(control)
            control.setAccessibleName(name)

        rv.addWidget(grp_resize)

        self._grp_recipe = QGroupBox("Conversion Recipe (optional)")
        self._grp_recipe_full_title = self._grp_recipe.title()
        recipe_layout = QGridLayout(self._grp_recipe)
        recipe_layout.setContentsMargins(8, 12, 8, 10)
        recipe_layout.setHorizontalSpacing(8)
        recipe_layout.setVerticalSpacing(6)
        self._recipe_combo = QComboBox()
        self._recipe_combo.setAccessibleName("Named conversion recipe")
        self._recipe_combo.setToolTip(
            "Choose a remembered recipe. Its ordered pixel operations run after the "
            "Resize controls; a final Convert step can select the output format."
        )
        recipe_layout.addWidget(self._recipe_combo, 0, 0, 1, 2)
        self._btn_recipe_edit = QPushButton("Edit JSON…")
        self._btn_recipe_import = QPushButton("Import…")
        self._btn_recipe_export = QPushButton("Export…")
        self._btn_recipe_remove = QPushButton("Remove")
        for button, name, tip in (
            (self._btn_recipe_edit, "Edit conversion recipe",
             "Create or edit a named recipe as ordered JSON steps."),
            (self._btn_recipe_import, "Import conversion recipe",
             "Import and validate one named recipe from a JSON file."),
            (self._btn_recipe_export, "Export conversion recipe",
             "Export the selected named recipe as a JSON file."),
            (self._btn_recipe_remove, "Remove conversion recipe",
             "Remove the selected saved recipe. This does not change output files."),
        ):
            button.setAccessibleName(name)
            button.setToolTip(tip)
            button.setAccessibleDescription(tip)
        recipe_buttons = QHBoxLayout()
        for button in (
            self._btn_recipe_edit, self._btn_recipe_import,
            self._btn_recipe_export, self._btn_recipe_remove,
        ):
            recipe_buttons.addWidget(button)
        recipe_layout.addLayout(recipe_buttons, 1, 0, 1, 2)
        self._recipe_summary = QLabel("No recipe selected.")
        self._recipe_summary.setWordWrap(True)
        self._recipe_summary.setProperty("toolGuidance", True)
        recipe_layout.addWidget(self._recipe_summary, 2, 0, 1, 2)
        source_root_label = QLabel("Folder reference source root")
        source_root_label.setWordWrap(True)
        self._recipe_source_root_edit = QLineEdit()
        self._recipe_source_root_edit.setMinimumWidth(0)
        self._recipe_source_root_edit.setPlaceholderText("Choose the source folder for matching")
        self._recipe_source_root_edit.setAccessibleName("Folder reference source root")
        root_tip = (
            "Choose the source folder used to match folder alpha references for preview and batch. "
            "Batch matches still require review."
        )
        self._recipe_source_root_edit.setToolTip(root_tip)
        self._recipe_source_root_edit.setAccessibleDescription(root_tip)
        source_root_label.setBuddy(self._recipe_source_root_edit)
        saved_root = self._settings.get("converter_recipe_source_root", "")
        self._recipe_source_root_edit.setText(saved_root if isinstance(saved_root, str) else "")
        self._btn_recipe_source_root = QPushButton("Browse…")
        self._btn_recipe_source_root.setAccessibleName("Choose folder reference source root")
        browse_tip = "Choose the folder containing the source images for alpha reference matching."
        self._btn_recipe_source_root.setToolTip(browse_tip)
        self._btn_recipe_source_root.setAccessibleDescription(browse_tip)
        source_root_row = QHBoxLayout()
        source_root_row.addWidget(self._recipe_source_root_edit, 1)
        source_root_row.addWidget(self._btn_recipe_source_root)
        recipe_layout.addWidget(source_root_label, 3, 0, 1, 2)
        recipe_layout.addLayout(source_root_row, 4, 0, 1, 2)
        rv.addWidget(self._grp_recipe)
        self._populate_recipe_combo()
        self._advanced_controls = (self._grp_encoding, grp_resize, self._grp_recipe)
        for control in self._advanced_controls:
            control.hide()
        QWidget.setTabOrder(self._fmt_combo, self._advanced_toggle)
        QWidget.setTabOrder(self._advanced_toggle, self._quality_spin)

        # Log
        log_btn_row = QHBoxLayout()
        self._failure_actions_lbl = QLabel("")
        self._failure_actions_lbl.setProperty("toolGuidance", True)
        self._failure_actions_lbl.setWordWrap(True)
        log_btn_row.addWidget(self._failure_actions_lbl, 1)
        self._btn_retry_failed = QPushButton("Retry Failed Files")
        self._btn_retry_failed.setEnabled(False)
        self._btn_retry_failed.setToolTip(
            "Replace the current queue with only the files that failed in the last batch and rerun them."
        )
        self._btn_retry_failed.setAccessibleDescription(self._btn_retry_failed.toolTip())
        log_btn_row.addWidget(self._btn_retry_failed)
        self._btn_keep_failed = QPushButton("Keep Failed Files")
        self._btn_keep_failed.setEnabled(False)
        self._btn_keep_failed.setToolTip(
            "Replace the current queue with only the files that failed in the last batch so you can continue working on them."
        )
        self._btn_keep_failed.setAccessibleDescription(self._btn_keep_failed.toolTip())
        log_btn_row.addWidget(self._btn_keep_failed)
        self._btn_skip_failed = QPushButton("Remove Failed Files")
        self._btn_skip_failed.setEnabled(False)
        self._btn_skip_failed.setToolTip(
            "Remove the last batch's failed files from the current queue and keep the rest."
        )
        self._btn_skip_failed.setAccessibleDescription(self._btn_skip_failed.toolTip())
        log_btn_row.addWidget(self._btn_skip_failed)
        self._btn_export_failures = QPushButton("Export Failure Report…")
        self._btn_export_failures.setAccessibleName("Export Failure Report")
        self._btn_export_failures.setEnabled(False)
        self._btn_export_failures.setToolTip(
            "Save the most recent batch failure details as a text or JSON report."
        )
        self._btn_export_failures.setAccessibleDescription(self._btn_export_failures.toolTip())
        log_btn_row.addWidget(self._btn_export_failures)
        rv.addLayout(log_btn_row)
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMinimumHeight(80)
        self._log.setPlaceholderText("Conversion log…")
        rv.addWidget(self._log, 1)

        right_scroll = QScrollArea()
        right_scroll.setWidget(right)
        right_scroll.setWidgetResizable(True)
        right_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._right_scroll = right_scroll
        splitter.addWidget(right_scroll)
        splitter.setSizes([440, 580])
        main_layout.addWidget(splitter, 1)
        from .workspace_layout import SplitterLayoutMemory

        self._workspace_layout_memory = SplitterLayoutMemory(
            splitter, self._settings, "converter",
        )
        self._responsive_rows = (
            (btn_row, [
                self._btn_add_files, self._btn_asset_browser,
                self._btn_add_folder, self._btn_clear,
            ]),
            (run_row, [self._btn_run, self._btn_stop, self._btn_resume_batch]),
            (log_btn_row, [self._failure_actions_lbl, self._btn_retry_failed,
                           self._btn_keep_failed, self._btn_skip_failed,
                           self._btn_export_failures]),
            (recipe_buttons, [
                self._btn_recipe_edit, self._btn_recipe_import,
                self._btn_recipe_export, self._btn_recipe_remove,
            ]),
            (source_root_row, [self._recipe_source_root_edit, self._btn_recipe_source_root]),
        )
        self._right_layout = rv
        self._responsive_grids = (
            (go_layout, [(lbl_out, self._out_dir_edit, self._btn_out_dir),
                         (lbl_suffix, self._suffix_edit),
                         (self._lbl_collision, self._collision_policy_combo)]),
            (gf_layout, [(lbl_fmt, self._fmt_combo)]),
            (ge_layout, [(lbl_quality, self._quality_spin),
                         (self._lbl_dds_variant, self._dds_variant_combo),
                         (self._dds_array_layer_check, self._dds_array_layer_spin),
                         (self._keep_metadata_check,),
                         (self._tim_palette_check, self._tim_palette_spin)]),
            (gr_layout, [(self._resize_check,), (lbl_w, self._width_spin),
                         (lbl_h, self._height_spin), (self._lock_aspect_check,)]),
        )
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._reflow_controls)
        self._reveal_after_reflow = False
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._reveal_focus)
        for widget in (self._content, self._content_scroll.viewport(),
                       left, right, left_scroll.viewport(), right_scroll.viewport()):
            widget.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._schedule_focus_reveal)
        self._layout_timer.start(0)

        # ---- Connections ----
        self._btn_add_files.clicked.connect(self._add_files)
        self._btn_asset_browser.clicked.connect(self._open_asset_browser)
        self._btn_add_folder.clicked.connect(self._add_folder)
        self._btn_clear.clicked.connect(self._clear_files)
        self._btn_run.clicked.connect(self._run)
        self._btn_stop.clicked.connect(self._stop)
        self._btn_resume_batch.clicked.connect(self._resume_saved_batch)
        self._resume_shortcut = QShortcut(QKeySequence("Ctrl+Shift+R"), self)
        self._resume_shortcut.activated.connect(self._resume_saved_batch)
        self._btn_retry_failed.clicked.connect(self._retry_failed_batch)
        self._btn_keep_failed.clicked.connect(self._keep_failed_only)
        self._btn_skip_failed.clicked.connect(self._skip_failed_files)
        self._btn_export_failures.clicked.connect(self._export_failure_report)
        self._btn_out_dir.clicked.connect(self._browse_out_dir)
        self._resize_check.toggled.connect(self._width_spin.setEnabled)
        self._resize_check.toggled.connect(self._height_spin.setEnabled)
        self._resize_check.toggled.connect(self._lock_aspect_check.setEnabled)
        # When width or height changes and lock is on, update the other dimension
        # proportionally.  Both directions must be handled so the user can type
        # in either field and have the other update automatically.
        self._width_spin.valueChanged.connect(self._on_width_changed)
        self._height_spin.valueChanged.connect(self._on_height_changed)
        self._resize_check.toggled.connect(lambda _checked: self._preview_debounce.start())
        self._width_spin.valueChanged.connect(lambda _value: self._preview_debounce.start())
        self._height_spin.valueChanged.connect(lambda _value: self._preview_debounce.start())
        # DropFileList signals
        self._file_list.paths_dropped.connect(self._add_to_list)
        self._file_list.count_changed.connect(self._update_count)
        self._file_list.itemSelectionChanged.connect(
            lambda: self._update_count(self._file_list.count())
        )
        self._file_list.file_removed.connect(self.files_removed)
        self._file_list.list_cleared.connect(self.list_cleared)
        self._file_list.list_cleared.connect(self._stop_collect_thread)
        self._file_list.drag_entered.connect(self.drag_entered)
        self._file_list.thumbnail_failed.connect(self._on_thumbnail_failed)
        self._file_list.thumbnail_status_changed.connect(self._on_thumbnail_status_changed)
        self._file_list.thumbnails_auto_paused.connect(self._on_thumbnails_auto_paused)
        self._file_list.batch_import_completed.connect(self._on_batch_import_completed)
        self._file_list.list_cleared.connect(self._reset_thumbnail_failure_log)
        # Persist format/quality on change; also refresh live preview
        self._fmt_combo.currentIndexChanged.connect(self._save_format_setting)
        self._fmt_combo.currentIndexChanged.connect(self._on_format_changed)
        self._quality_spin.valueChanged.connect(self._on_quality_changed)
        self._dds_variant_combo.currentIndexChanged.connect(self._on_dds_variant_changed)
        self._dds_array_layer_check.toggled.connect(self._on_dds_layer_preview_changed)
        self._dds_array_layer_spin.valueChanged.connect(self._on_dds_layer_preview_changed)
        self._tim_palette_check.toggled.connect(self._on_tim_palette_changed)
        self._tim_palette_spin.valueChanged.connect(self._on_tim_palette_changed)
        self._keep_metadata_check.toggled.connect(
            lambda v: self._settings.set("converter_keep_metadata", v)
        )
        self._keep_metadata_check.toggled.connect(lambda _value: self._preview_debounce.start())
        self._advanced_toggle.toggled.connect(self._set_advanced_expanded)
        self._recipe_combo.currentIndexChanged.connect(self._on_recipe_changed)
        self._recipe_source_root_edit.textChanged.connect(self._on_recipe_source_root_changed)
        self._btn_recipe_source_root.clicked.connect(self._browse_recipe_source_root)
        self._btn_recipe_edit.clicked.connect(self._edit_recipe)
        self._btn_recipe_import.clicked.connect(self._import_recipe)
        self._btn_recipe_export.clicked.connect(self._export_recipe)
        self._btn_recipe_remove.clicked.connect(self._remove_recipe)
        for signal in (self._quality_spin.valueChanged,
                       self._dds_variant_combo.currentIndexChanged,
                       self._keep_metadata_check.toggled, self._resize_check.toggled,
                       self._width_spin.valueChanged, self._height_spin.valueChanged,
                       self._lock_aspect_check.toggled, self._tim_palette_check.toggled,
                       self._tim_palette_spin.valueChanged,
                       self._dds_array_layer_check.toggled):
            signal.connect(self._refresh_advanced_status)
        # Persist recursive checkbox and suffix on change
        self._recursive_check.toggled.connect(
            lambda v: self._settings.set("converter_recursive", v)
        )
        self._suffix_edit.textChanged.connect(
            lambda t: self._settings.set("output_suffix", t)
        )
        self._collision_policy_combo.currentIndexChanged.connect(
            lambda _index: self._settings.set(
                "converter_collision_policy",
                self._collision_policy_combo.currentData() or "overwrite",
            )
        )
        # GIF speed slider
        self._gif_speed_slider.valueChanged.connect(self._on_gif_speed_changed)
        # Preview on selection change
        self._file_list.currentRowChanged.connect(self._on_selection_changed)
        # Initialise quality spinbox enabled state for the default format
        self._on_format_changed(self._fmt_combo.currentIndex())
        # Pop-out/dock-back for compare widget (item 15)
        self._compare.popout_requested.connect(self._on_compare_popout)

    def _set_advanced_expanded(self, expanded: bool) -> None:
        focused = QApplication.focusWidget()
        if not expanded and focused is not None and any(
            control is focused or control.isAncestorOf(focused)
            for control in self._advanced_controls
        ):
            self._advanced_toggle.setFocus()
        for control in self._advanced_controls:
            control.setVisible(expanded)
        self._refresh_advanced_status()
        self._layout_timer.start(0)

    def _refresh_advanced_status(self, *_args) -> None:
        fmt_data = self._fmt_combo.currentData()
        fmt = fmt_data[0] if fmt_data else ""
        quality = self._quality_spin.value()
        variant = self._dds_variant_combo.currentText()
        metadata = "metadata not copied"
        if self._keep_metadata_check.isChecked():
            metadata = (
                "preserve supported metadata"
                if fmt in ("JPEG", "PNG", "WEBP", "TIFF", "AVIF")
                else f"metadata enabled, retained (not supported for {fmt})"
            )
        parts = [
            f"quality {quality}" if fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000")
            else f"quality {quality} retained (not used for {fmt})",
            f"DDS {variant}" if fmt == "DDS" else f"DDS {variant} retained (not used for {fmt})",
            metadata,
            (f"resize {self._width_spin.value()} × {self._height_spin.value()} px"
             + (" (aspect locked)" if self._lock_aspect_check.isChecked() else "")
             if self._resize_check.isChecked() else "resize off (original dimensions)"),
        ]
        prefix = ("Retained settings (GIF Builder uses its own settings): "
                  if fmt == "GIF" else "Advanced settings: ")
        detail = prefix + "; ".join(parts) + "."
        current = []
        if fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000"):
            current.append(parts[0])
        if fmt == "DDS":
            current.append(parts[1])
        current.extend(parts[2:])
        if self._tim_palette_check.isChecked():
            palette = f"TIM input palette {self._tim_palette_spin.value()} for each TIM file"
            detail += " " + palette + "; previews unavailable for selected TIM files."
            current.append(palette)
        self._advanced_status.setText(
            ("GIF Builder cannot use explicit DDS layer or TIM palette selections; "
             "disable them before opening."
             if self._dds_array_layer_check.isChecked() or self._tim_palette_check.isChecked()
             else "GIF Builder uses its own settings; conversion settings retained.")
            if fmt == "GIF" else "Advanced settings: " + "; ".join(current) + "."
        )
        self._advanced_status.setToolTip(detail)
        self._advanced_status.setAccessibleDescription(detail)
        expanded = self._advanced_toggle.isChecked()
        active_count = 0 if fmt == "GIF" else sum((
            fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000"),
            fmt == "DDS",
            self._keep_metadata_check.isChecked()
            and fmt in ("JPEG", "PNG", "WEBP", "TIFF", "AVIF"),
            self._resize_check.isChecked(),
            self._tim_palette_check.isChecked(),
        ))
        self._advanced_toggle.setText(
            f"{'▼' if expanded else '▶'}  Advanced"
            + (f" · {active_count} on" if active_count else "")
        )
        self._advanced_toggle.setAccessibleName(
            ("Hide" if expanded else "Show") + " advanced conversion settings"
        )
        self._advanced_toggle.setAccessibleDescription(
            self._advanced_hint.text() + " " + detail
        )
        if hasattr(self, "_layout_timer"):
            self._layout_timer.start(0)

    def _is_compact_layout(self) -> bool:
        available = self._content_scroll.viewport().width()
        return available < max(900, self.fontMetrics().height() * 42)

    @staticmethod
    def _responsive_grid_minimum_width(grid, rows) -> int:
        column_widths = [0] * max((len(row) for row in rows), default=0)
        for row in rows:
            for column, control in enumerate(row):
                if control.isHidden():
                    continue
                column_widths[column] = max(
                    column_widths[column], control.minimumSizeHint().width()
                )
        spacing = grid.horizontalSpacing()
        if spacing < 0:
            spacing = grid.spacing()
        margins = grid.contentsMargins()
        grid_width = (
            sum(column_widths)
            + max(0, len(column_widths) - 1) * spacing
            + margins.left() + margins.right()
        )
        return max(grid_width, grid.parentWidget().minimumSizeHint().width())

    def _reflow_controls(self):
        available = self._content_scroll.viewport().width()
        compact = self._is_compact_layout()
        if compact and self._workspace_layout.indexOf(self._file_list_area) < 0:
            self._left_layout.removeWidget(self._file_list_area)
            self._workspace_layout.insertWidget(
                self._workspace_layout.indexOf(self._splitter),
                self._file_list_area,
            )
        elif not compact and self._left_layout.indexOf(self._file_list_area) < 0:
            self._workspace_layout.removeWidget(self._file_list_area)
            output_index = self._left_layout.indexOf(self._grp_out)
            self._left_layout.insertWidget(
                max(0, output_index), self._file_list_area, 1,
            )
        if compact and self._workspace_layout.indexOf(self._advanced_group) < 0:
            self._right_layout.removeWidget(self._advanced_group)
            self._workspace_layout.insertWidget(3, self._advanced_group)
        elif not compact and self._right_layout.indexOf(self._advanced_group) < 0:
            self._workspace_layout.removeWidget(self._advanced_group)
            self._right_layout.insertWidget(4, self._advanced_group)
        self._grp_fmt.setTitle(
            "Format" if compact else self._grp_fmt_full_title
        )
        self._grp_encoding.setTitle(
            "Encoding" if compact else self._grp_encoding_full_title
        )
        self._grp_recipe.setTitle(
            "Recipe" if compact else self._grp_recipe_full_title
        )
        self._keep_metadata_check.setText(
            "Preserve metadata" if compact else "Preserve metadata (EXIF/ICC)"
        )
        self._btn_export_failures.setText(
            "Export Report…" if compact else "Export Failure Report…"
        )
        orientation = Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        if self._splitter.orientation() != orientation:
            self._splitter.setOrientation(orientation)
            self._workspace_layout_memory.restore_current()
        self._preview_row.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        for grid, rows in self._responsive_grids:
            scrollbar_width = self._right_scroll.verticalScrollBar().sizeHint().width()
            right_width = (
                self._right_scroll.width() - 2 * self._right_scroll.frameWidth()
                - scrollbar_width
            )
            stack_grid = compact or (
                right_width < self._responsive_grid_minimum_width(grid, rows)
            )
            grid.setColumnStretch(0, 1 if stack_grid else 0)
            grid.setColumnStretch(1, 0 if stack_grid else 1)
            for row in rows:
                for control in row:
                    grid.removeWidget(control)
            for row_index, row in enumerate(rows):
                for column, control in enumerate(row):
                    grid.addWidget(
                        control,
                        row_index * 3 + column if stack_grid else row_index,
                        0 if stack_grid else column,
                        1, 1 if stack_grid or len(row) > 1 else 2,
                    )
        for layout, controls in self._responsive_rows:
            width = min(available, layout.parentWidget().width()) - 40
            required = sum(control.minimumSizeHint().width() for control in controls)
            required += max(0, layout.spacing()) * (len(controls) - 1)
            layout.setDirection(
                QBoxLayout.Direction.TopToBottom if required > width
                else QBoxLayout.Direction.LeftToRight
            )
        for control in self._content.findChildren(QWidget):
            if isinstance(control, (QPushButton, QCheckBox, QLineEdit, QComboBox, QAbstractSpinBox)):
                control.setMinimumHeight(control.minimumSizeHint().height())
            if isinstance(control, QComboBox):
                control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                control.setMinimumContentsLength(10)
            if isinstance(control, QLabel):
                control.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        for label in (self._advanced_hint, self._advanced_status):
            policy = label.sizePolicy()
            policy.setHeightForWidth(True)
            label.setSizePolicy(policy)
            label.setMinimumHeight(0)
            label.setMinimumHeight(max(0, label.heightForWidth(label.width())))
        # Let the outer scroll area carry compact overflow instead of squeezing
        # the two inner viewports into unusable slivers above the preview.
        for scroll in (self._left_scroll, self._right_scroll):
            scroll.setMinimumHeight(scroll.widget().minimumSizeHint().height() if compact else 0)
        if self._reveal_after_reflow:
            self._focus_timer.start(0)

    def _schedule_focus_reveal(self, _previous, current):
        if current is not None and self._content.isAncestorOf(current):
            self._focus_timer.start(0)

    def _reveal_focus(self):
        if self._layout_timer.isActive():
            self._focus_timer.start(0)
            return
        self._reveal_after_reflow = False
        current = QApplication.focusWidget()
        if current is None or not self._content.isAncestorOf(current):
            return
        if isinstance(current.parentWidget(), QAbstractSpinBox):
            current = current.parentWidget()
        for scroll in (self._left_scroll, self._right_scroll, self._content_scroll):
            if scroll.widget().isAncestorOf(current):
                viewport = scroll.viewport()
                rect = current.rect()
                rect.moveTopLeft(current.mapTo(viewport, rect.topLeft()))
                margin = 12
                for bar, leading, trailing, extent in (
                    (scroll.horizontalScrollBar(), rect.left(), rect.right(), viewport.width()),
                    (scroll.verticalScrollBar(), rect.top(), rect.bottom(), viewport.height()),
                ):
                    if leading < margin:
                        delta = leading - margin
                    elif trailing > extent - margin:
                        delta = trailing - extent + margin
                    else:
                        delta = 0
                    if delta:
                        bar.setValue(bar.value() + delta)

    def eventFilter(self, watched, event):
        if (watched is getattr(self, "_advanced_toggle", None)
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            if not event.isAutoRepeat():
                self._advanced_toggle.click()
            return True
        if hasattr(self, "_layout_timer"):
            if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.StyleChange):
                # Child resizes from status text must not undo manual scrolling.
                if watched is self._content_scroll.viewport() or event.type() != QEvent.Type.Resize:
                    self._reveal_after_reflow = True
                self._layout_timer.start(0)
        return super().eventFilter(watched, event)

    def _setup_shortcuts(self):
        self._shortcut_objects: dict[str, QShortcut] = {}
        self._bind_shortcut("converter_run", "F5", self._run)
        self._bind_shortcut("converter_stop", "Escape", self._stop)
        self._bind_shortcut("converter_add_files", "Ctrl+O", self._add_files)
        self._bind_shortcut("converter_add_folder", "Ctrl+Shift+O", self._add_folder)

    @classmethod
    def shortcut_definitions(cls) -> tuple[tuple[str, str, str, str], ...]:
        return cls.SHORTCUT_DEFS

    def update_shortcut_binding(self, shortcut_id: str, key_sequence: str) -> None:
        shortcut = getattr(self, "_shortcut_objects", {}).get(shortcut_id)
        if shortcut is not None:
            shortcut.setKey(QKeySequence(key_sequence))

    def _bind_shortcut(self, shortcut_id: str, default: str, slot) -> None:
        key_sequence = self._settings.get_shortcut_binding(shortcut_id, default)
        shortcut = QShortcut(QKeySequence(key_sequence), self)
        shortcut.activated.connect(slot)
        self._shortcut_objects[shortcut_id] = shortcut

    # ------------------------------------------------------------------
    # Tooltip registration
    # ------------------------------------------------------------------

    def register_tooltips(self, mgr) -> None:
        """Register tab widgets with the TooltipManager for cycling tips."""
        self._tooltip_mgr = mgr
        from .workspace_layout import register_splitter_tooltips

        register_splitter_tooltips(self._splitter, mgr)
        mgr.register(self._capability_lbl, "runtime_capability")
        mgr.register(self._btn_resume_batch, "conv_resume_batch")
        mgr.register(self._advanced_status, "conv_advanced_status")
        mgr.register(self._btn_add_files, "add_files")
        mgr.register(self._btn_asset_browser, "asset_browser_controls")
        mgr.register(self._btn_add_folder, "add_folder")
        mgr.register(self._btn_clear, "clear_list")
        mgr.register(self._btn_run, "convert_btn")
        mgr.register(self._btn_stop, "stop_btn")
        mgr.register(self._fmt_combo, "format_combo")
        mgr.register(self._quality_spin, "quality_spin")
        mgr.register(self._resize_check, "resize_check")
        mgr.register(self._width_spin, "width_spin")
        mgr.register(self._height_spin, "height_spin")
        mgr.register(self._out_dir_edit, "out_dir")
        mgr.register(self._btn_out_dir, "out_dir_browse")
        mgr.register(self._collision_policy_combo, "conv_collision_policy")
        mgr.register(self._recursive_check, "recursive_check")
        mgr.register(self._file_list, "file_list")
        mgr.register(self._suffix_edit, "suffix_edit")
        mgr.register(self._keep_metadata_check, "keep_metadata_check")
        mgr.register(self._file_count_lbl, "conv_file_count_lbl")
        mgr.register(self._log, "processing_log")
        mgr.register(self._progress, "processing_progress")
        mgr.register(self._status_lbl, "conv_status_lbl")
        mgr.register(self._lock_aspect_check, "lock_aspect_check")
        mgr.register(self._advanced_toggle, "conv_advanced_toggle")
        mgr.register(self._recipe_combo, "conv_recipe_controls")
        mgr.register(self._recipe_source_root_edit, "conv_recipe_source_root")
        mgr.register(self._btn_recipe_source_root, "conv_recipe_source_root_browse")
        for button in (
            self._btn_recipe_edit, self._btn_recipe_import,
            self._btn_recipe_export, self._btn_recipe_remove,
        ):
            mgr.register(button, "conv_recipe_controls")
        mgr.register(self._dds_variant_combo, "conv_dds_variant")
        mgr.register(self._dds_array_layer_check, "conv_dds_layer_check")
        mgr.register(self._dds_array_layer_spin, "conv_dds_layer_index")
        mgr.register(self._tim_palette_check, "conv_tim_palette_check")
        mgr.register(self._tim_palette_spin, "conv_tim_palette_index")
        mgr.register(self._btn_retry_failed, "conv_retry_failed")
        mgr.register(self._btn_keep_failed, "conv_keep_failed")
        mgr.register(self._btn_skip_failed, "conv_remove_failed")
        mgr.register(self._btn_export_failures, "conv_export_failures")
        mgr.register(self._compare, "conv_compare")
        mgr.register(self._btn_dock_back, "conv_redock")
        mgr.register(self._gif_speed_slider, "conv_gif_speed")
        # Group boxes and section labels (prevent tooltip propagation to wrong parents)
        mgr.register(self._grp_fmt, "conv_output_format_group")
        mgr.register(self._grp_out, "conv_output_group")
        mgr.register(self._grp_resize, "conv_resize_group")
        mgr.register(self._grp_recipe, "conv_recipe_group")
        mgr.register(self._lbl_files, "conv_files_lbl")
        mgr.register(self._lbl_out, "conv_out_dir_lbl")
        mgr.register(self._lbl_collision, "conv_collision_policy")
        mgr.register(self._lbl_suffix, "conv_suffix_lbl")
        mgr.register(self._lbl_fmt, "conv_format_lbl")
        mgr.register(self._lbl_quality, "conv_quality_lbl")
        mgr.register(self._preview_lbl, "conv_preview_lbl")

    def update_theme(self, theme_name: str) -> None:
        """Update inner header, section labels and group-box titles to match the active theme."""
        from .theme_engine import get_theme_tab_labels, get_theme_icon
        labels = get_theme_tab_labels(theme_name)
        # labels[1] is e.g. "🩸🔄  Converter" – extract the emoji prefix by splitting on
        # the first double-space separator, then rebuild with "File Converter" as the title.
        converter_label = labels[1]
        prefix = converter_label.split("  ", 1)[0] if "  " in converter_label else ""
        self._hdr.setText(f"{prefix}  File Converter")
        # Decorate section labels and group-box titles with the theme's representative icon.
        icon = get_theme_icon(theme_name)
        self._lbl_files.setText(f"{icon}  Input Files / Folders  (drag & drop supported)")
        self._grp_out.setTitle(f"{icon}  Output")
        self._grp_fmt_full_title = f"{icon}  Output Format"
        self._grp_fmt.setTitle(
            "Format" if self._is_compact_layout() else self._grp_fmt_full_title
        )
        self._grp_resize.setTitle(f"{icon}  Resize (optional)")
        self._grp_recipe_full_title = f"{icon}  Conversion Recipe (optional)"
        self._grp_recipe.setTitle(
            "Recipe" if self._is_compact_layout() else self._grp_recipe_full_title
        )
        self._preview_lbl.setText(f"{icon}  Source / Output Preview  ◀▶ drag to compare")

    # ------------------------------------------------------------------
    # File management
    # ------------------------------------------------------------------

    def _add_files(self):
        last_dir = self._settings.get("last_input_dir", "")
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Files", last_dir,
            self._input_file_dialog_filter(),
        )
        if paths:
            self._settings.set("last_input_dir", os.path.dirname(paths[0]))
            self._add_to_list(paths)

    def _open_asset_browser(self):
        from .shared_asset_browser import SharedAssetBrowserDialog

        extensions = self._supported_input_exts()
        dialog = SharedAssetBrowserDialog(
            self._settings,
            extensions=extensions,
            native_filter=self._input_file_dialog_filter(),
            parent=self,
            tooltip_mgr=getattr(
                self, "_tooltip_mgr",
                getattr(self.window(), "_tooltip_mgr", None),
            ),
            location_key="converter_asset_browser_location",
        )
        if dialog.exec():
            paths = dialog.selected_paths()
            if paths:
                self._settings.set("last_input_dir", os.path.dirname(paths[0]))
                self._add_to_list(paths)

    def _selected_target_format(self) -> str:
        fmt_data = self._fmt_combo.currentData()
        return fmt_data[0] if fmt_data else ""

    def _supported_input_exts(self) -> set[str]:
        if self._selected_target_format() == "GIF":
            return SUPPORTED_READ | _VIDEO_EXTS
        return SUPPORTED_READ

    def _input_file_dialog_filter(self) -> str:
        exts = " ".join(sorted(f"*{ext}" for ext in self._supported_input_exts()))
        label = "Media" if self._selected_target_format() == "GIF" else "Images"
        return f"{label} ({exts});;All Files (*)"

    def _add_folder(self):
        last_dir = self._settings.get("last_input_dir", "")
        folder = QFileDialog.getExistingDirectory(self, "Select Folder", last_dir)
        if folder:
            self._settings.set("last_input_dir", folder)
            self._add_to_list([folder])

    def _add_to_list(self, paths: list[str]):
        """Expand directories, filter to supported formats, then add to list.

        Individual file paths are added synchronously (fast path).
        Directory paths are expanded in a background ``_FileCollectThread``
        so the Qt event loop stays responsive even when scanning very large
        folders (100 000+ files).
        """
        individual = [p for p in paths if os.path.isfile(p)]
        dirs = [p for p in paths if os.path.isdir(p)]

        supported_exts = self._supported_input_exts()
        unsupported_count = sum(
            1 for p in individual
            if Path(p).suffix.lower() not in supported_exts
        )
        valid_files = [p for p in individual if Path(p).suffix.lower() in supported_exts]

        was_empty = self._file_list.count() == 0
        if valid_files:
            added = self._file_list.add_paths_batch(valid_files)
            if sip.isdeleted(self) or sip.isdeleted(self._file_list):
                return
            if was_empty and added:
                self._file_list.setCurrentRow(0)
            if added:
                self.files_added.emit()
        if unsupported_count:
            self._log_msg(
                f"⚠ {unsupported_count} file(s) skipped — format not supported "
                f"(supported: {', '.join(sorted(supported_exts))})"
            )

        if dirs:
            self._stop_collect_thread()

            recursive = self._recursive_check.isChecked()
            thread = _FileCollectThread(dirs, supported_exts, recursive)

            def _on_files_found(batch: list[str], current_thread=thread) -> None:
                if sip.isdeleted(self) or self._collect_thread is not current_thread:
                    return
                pre = self._file_list.count() == 0
                added = self._file_list.add_paths_batch(batch)
                if (sip.isdeleted(self) or sip.isdeleted(self._file_list)
                        or current_thread._stop or not added):
                    return
                if pre and self._file_list.count() > 0:
                    self._file_list.setCurrentRow(0)
                self.files_added.emit()

            def _on_scan_done(total: int, current_thread=thread) -> None:
                if sip.isdeleted(self) or self._collect_thread is not current_thread:
                    return
                self._collect_thread = None
                if total:
                    self._log_msg(f"📁 Folder scan complete — {total} image(s) found.")

            def _on_scan_failed(error: str, current_thread=thread) -> None:
                if not sip.isdeleted(self) and self._collect_thread is current_thread:
                    self._log_msg(f"⚠ Folder scan failed: {error}")
                    self.status_notice.emit(f"Converter folder scan failed: {error}", 10000)

            def _on_scan_finished(current_thread=thread) -> None:
                if not sip.isdeleted(self) and self._collect_thread is current_thread:
                    self._collect_thread = None

            thread.files_found.connect(_on_files_found)
            thread.scan_done.connect(_on_scan_done)
            thread.scan_failed.connect(_on_scan_failed)
            thread.finished.connect(_on_scan_finished)
            self._collect_thread = thread
            thread.start()

    @pyqtSlot(int)
    def _update_count(self, n: int):
        parts = [f"{n} file{'s' if n != 1 else ''}", "F5 to convert", "Esc to stop"]
        selected = len(self._file_list.selectedItems())
        if selected:
            parts.append(f"{selected} selected")
        summary = self._file_list.get_thumbnail_summary()
        pending = int(summary.get("pending_count", 0) or 0)
        failed = int(summary.get("failure_count", 0) or 0)
        if bool(summary.get("auto_paused")):
            parts.append("thumbnail previews paused")
        elif pending > 0:
            parts.append(f"{pending} preview{'s' if pending != 1 else ''} pending")
        if failed > 0:
            parts.append(self._thumbnail_failure_status_text(summary))
        self._file_count_lbl.setText("  |  ".join(parts))
        self.queue_status_changed.emit(self.get_queue_status_text())

    def get_queue_status_text(self) -> str:
        count = int(self._file_list.count())
        if count <= 0:
            return ""
        parts = [f"📁 {count} queued"]
        selected = len(self._file_list.selectedItems())
        if selected:
            parts.append(f"{selected} selected")
        summary = self._file_list.get_thumbnail_summary()
        pending = int(summary.get("pending_count", 0) or 0)
        failed = int(summary.get("failure_count", 0) or 0)
        if bool(summary.get("auto_paused")):
            parts.append("thumbnail previews paused")
        elif pending > 0:
            parts.append(f"{pending} preview{'s' if pending != 1 else ''} pending")
        if failed > 0:
            parts.append(self._thumbnail_failure_status_text(summary))
        return "  •  ".join(parts)

    def get_status_bar_text(self) -> str:
        fmt_data = self._fmt_combo.currentData()
        fmt = fmt_data[0] if fmt_data else "output"
        summary = self.get_queue_status_text()
        extras = [f"output {fmt}"]
        if self._preview_loader is not None:
            extras.append("preview loading")
        elif self._current_preview_path:
            extras.append(f"preview {os.path.basename(self._current_preview_path)}")
            if self._before_is_animated:
                extras.append("animated source")
        output_info = self._output_info_lbl.text().lower()
        if "preview<br><b>unavailable</b>" in output_info:
            extras.append("preview unavailable")
        if not summary and not self._preview_loader and not self._current_preview_path:
            return ""
        return summary + ("  •  " + "  •  ".join(extras) if extras else "")

    def _refresh_session_status(self, *_args) -> None:
        self._session_status_lbl.clear()
        self._next_step_lbl.clear()

    def _thumbnail_failure_status_text(self, summary: dict[str, object]) -> str:
        failed = int(summary.get("failure_count", 0) or 0)
        categories = summary.get("failure_categories") or {}
        if isinstance(categories, dict):
            if categories.get("decode"):
                return f"{failed} preview failure{'s' if failed != 1 else ''} (decode)"
            if categories.get("memory"):
                return f"{failed} preview failure{'s' if failed != 1 else ''} (memory)"
            if categories.get("missing"):
                return f"{failed} preview failure{'s' if failed != 1 else ''} (missing)"
        return f"{failed} preview failure{'s' if failed != 1 else ''}"

    @pyqtSlot(bool, int, int, int)
    def _on_thumbnail_status_changed(self, _paused: bool, _pending: int, _failed: int, _loaded: int) -> None:
        self._update_count(self._file_list.count())

    @pyqtSlot(int, int)
    def _on_thumbnails_auto_paused(self, item_count: int, threshold: int) -> None:
        if item_count == self._last_thumb_pause_count:
            return
        self._last_thumb_pause_count = item_count
        message = (
            f"⚠ Thumbnail previews auto-paused for large queue — {item_count:,} queued (threshold {threshold:,})."
        )
        self._log_msg(message)
        self.status_notice.emit(message, 10000)
        self._update_count(self._file_list.count())

    @pyqtSlot(int, int, int)
    def _on_batch_import_completed(self, added: int, deduped: int, requested: int) -> None:
        if requested <= 0:
            return
        self._last_batch_import_note = (
            f"Added {added} new file{'s' if added != 1 else ''}"
            + (f"; skipped {deduped} duplicate{'s' if deduped != 1 else ''}" if deduped else "")
            + "."
        )
        self._log_msg(f"📥 {self._last_batch_import_note}")
        self.status_notice.emit(f"Converter queue: {self._last_batch_import_note}", 6000)
        self._update_count(self._file_list.count())

    @pyqtSlot(int)
    def _on_selection_changed(self, row: int):
        item = self._file_list.item(row)
        # Invalidate cached aspect ratio whenever the selection changes
        self._cached_aspect = None
        self._before_is_animated = False
        if item:
            self._refresh_preview(item.text())
        else:
            self._clear_preview_state()
        self.queue_status_changed.emit(self.get_queue_status_text())

    @pyqtSlot(int)
    def _on_format_changed(self, _index: int):
        """Enable quality spinbox only for formats that support it."""
        fmt_data = self._fmt_combo.currentData()
        fmt = fmt_data[0] if fmt_data else ""
        self._quality_spin.setEnabled(fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000"))
        dds_selected = fmt == "DDS"
        self._lbl_dds_variant.setVisible(dds_selected)
        self._dds_variant_combo.setVisible(dds_selected)
        self._refresh_advanced_status()
        format_unavailable = output_format_unavailable_reason(fmt)
        self._fmt_combo.setToolTip(format_unavailable or "")
        busy = not self._btn_run.isEnabled()
        ready_text = ""
        if format_unavailable:
            ready_text = f"{fmt} export unavailable here — batch will fall back to PNG."
        elif dds_selected and not self._dds_compression_available:
            ready_text = (
                "DDS raw variants are available; compressed BC1/DXT1, BC2/DXT3, "
                "and BC3/DXT5 need ImageMagick/wand."
            )
        elif output_format_discards_alpha(fmt):
            ready_text = f"Transparent sources will be auto-saved as PNG because {fmt} does not preserve alpha."
        if not busy:
            self._status_lbl.setText(ready_text)
        if dds_selected and not self._dds_compression_available:
            self._dds_variant_combo.setToolTip(
                "Compressed DDS variants (BC1/DXT1, BC2/DXT3, BC3/DXT5) "
                "require ImageMagick/wand.\n"
                "Auto, RGB, and RGBA DDS output still work without it."
            )
        elif dds_selected:
            self._dds_variant_combo.setToolTip(
                "Choose how DDS output should be written.\n"
                "Compressed BC1/DXT1, BC2/DXT3, and BC3/DXT5 variants are available."
            )
        # When GIF is selected, the Process button opens the GIF Builder instead
        if not busy:
            self._sync_run_button()
        self._preview_debounce.start()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _sync_run_button(self) -> None:
        fmt_data = self._fmt_combo.currentData()
        if fmt_data and fmt_data[0] == "GIF":
            self._btn_run.setText("🎞  Open GIF Builder  [F5]")
            self._btn_run.setAccessibleName("Open GIF Builder")
            self._btn_run.setAccessibleDescription(
                "Open the GIF Builder to compose an animated GIF from the files in the queue."
            )
            self._btn_run.setToolTip(
                "Open the GIF Builder to compose an animated GIF from the files in the queue."
            )
        else:
            self._btn_run.setText("▶  Convert  [F5]")
            self._btn_run.setAccessibleName("Convert queued files")
            self._btn_run.setAccessibleDescription(
                "Start converting the queued files using the selected output format."
            )
            self._btn_run.setToolTip("")

    @pyqtSlot(int)
    def _on_quality_changed(self, value: int):
        self._settings.set("last_converter_quality", value)
        # Only debounce the preview refresh if quality affects the output format
        fmt_data = self._fmt_combo.currentData()
        fmt = fmt_data[0] if fmt_data else ""
        if fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000"):
            self._preview_debounce.start()

    @pyqtSlot(int)
    def _on_dds_variant_changed(self, _index: int):
        variant = self._dds_variant_combo.currentData()
        if variant:
            self._settings.set("last_converter_dds_variant", variant)

    def _on_tim_palette_changed(self, *_args) -> None:
        item = self._file_list.currentItem()
        if item and Path(item.text()).suffix.lower() == ".tim":
            self._preview_debounce.stop()
            self._refresh_preview(item.text())

    def _on_dds_layer_preview_changed(self, *_args) -> None:
        item = self._file_list.currentItem()
        if item and Path(item.text()).suffix.lower() == ".dds":
            self._preview_debounce.stop()
            self._refresh_preview(item.text())

    def _sync_dds_variant_availability(self) -> None:
        model = self._dds_variant_combo.model()
        disabled_selected = False
        for idx in range(self._dds_variant_combo.count()):
            value = self._dds_variant_combo.itemData(idx)
            enabled = self._dds_compression_available or value not in {"dxt1", "dxt3", "dxt5"}
            item = model.item(idx) if hasattr(model, "item") else None
            if item is not None:
                item.setEnabled(enabled)
            if not enabled and self._dds_variant_combo.currentIndex() == idx:
                disabled_selected = True
        if disabled_selected:
            auto_idx = max(0, self._dds_variant_combo.findData("auto"))
            self._dds_variant_combo.setCurrentIndex(auto_idx)

    def _reset_thumbnail_failure_log(self) -> None:
        self._thumbnail_failure_log_count = 0
        self._last_batch_import_note = ""
        self._last_thumb_pause_count = 0

    def _clear_preview_state(self, *, preserve_folder_monitor: bool = False) -> None:
        self._preview_debounce.stop()
        self._stop_preview_loader()
        if not preserve_folder_monitor:
            self._stop_folder_preview_monitor()
        watched = self._preview_watcher.files()
        if watched:
            self._preview_watcher.removePaths(watched)
        self._preview_file_signatures = {}
        self._preview_folder_reference = False
        self._current_preview_path = ""
        self._before_is_animated = False
        self._compare.close_popout_dialog()
        self._compare.clear()
        self._source_info_lbl.setText("")
        self._output_info_lbl.setText("")
        self._gif_speed_widget.setVisible(False)
        self.queue_status_changed.emit(self.get_queue_status_text())

    @pyqtSlot(int)
    def _on_width_changed(self, width: int) -> None:
        """Update height proportionally when lock aspect ratio is checked."""
        if not (self._lock_aspect_check.isChecked() and
                self._resize_check.isChecked()):
            return
        # Use cached aspect ratio to avoid re-opening the file on every tick
        if self._cached_aspect is None:
            row = self._file_list.currentRow()
            item = self._file_list.item(row)
            if item:
                try:
                    from PIL import Image
                    with Image.open(item.text()) as im:
                        self._cached_aspect = im.size
                except Exception:
                    return
        if self._cached_aspect is None:
            return
        orig_w, orig_h = self._cached_aspect
        if orig_w > 0:
            new_h = max(1, round(width * orig_h / orig_w))
            # Block signals to avoid recursive update
            self._height_spin.blockSignals(True)
            self._height_spin.setValue(new_h)
            self._height_spin.blockSignals(False)

    def _on_height_changed(self, height: int) -> None:
        """Update width proportionally when lock aspect ratio is checked."""
        if not (self._lock_aspect_check.isChecked() and
                self._resize_check.isChecked()):
            return
        # Use cached aspect ratio to avoid re-opening the file on every tick
        if self._cached_aspect is None:
            row = self._file_list.currentRow()
            item = self._file_list.item(row)
            if item:
                try:
                    from PIL import Image
                    with Image.open(item.text()) as im:
                        self._cached_aspect = im.size
                except Exception:
                    return
        if self._cached_aspect is None:
            return
        orig_w, orig_h = self._cached_aspect
        if orig_h > 0:
            new_w = max(1, round(height * orig_w / orig_h))
            # Block signals to avoid recursive update
            self._width_spin.blockSignals(True)
            self._width_spin.setValue(new_w)
            self._width_spin.blockSignals(False)

    def _update_converted_preview(self):
        """Refresh the preview pane to reflect the current format and quality."""
        row = self._file_list.currentRow()
        item = self._file_list.item(row)
        if item:
            self._refresh_preview(item.text())

    @staticmethod
    def _preview_file_signature(path: str) -> tuple | None:
        try:
            stat = os.stat(path)
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        except OSError:
            return None

    def _on_preview_input_changed(self, _path: str) -> None:
        self._clear_preview_state()
        self._preview_debounce.start()

    def _preview_inputs_are_current(self) -> bool:
        return all(self._preview_file_signature(path) == signature
                   for path, signature in self._preview_file_signatures.items())

    def _stop_folder_preview_monitor(self) -> None:
        self._folder_preview_generation += 1
        monitor = self._folder_preview_monitor
        self._folder_preview_monitor = None
        if monitor is not None:
            monitor.stop()

    def _start_folder_preview_monitor(
        self, recipe: dict, source_root: str, path: str,
        resolved: dict | None, error: str,
    ) -> None:
        self._stop_folder_preview_monitor()
        generation = self._folder_preview_generation
        monitor = _FolderReferenceMonitor(recipe, source_root, path, resolved, error)
        self._folder_preview_monitor = monitor
        monitor.changed.connect(
            lambda: self._on_folder_membership_changed(generation)
        )
        monitor.updated.connect(
            lambda result, reason: self._on_folder_matches_updated(
                generation, path, result, reason
            )
        )
        monitor.start()

    def _on_folder_membership_changed(self, generation: int) -> None:
        if sip.isdeleted(self) or generation != self._folder_preview_generation:
            return
        self._clear_preview_state(preserve_folder_monitor=True)
        self._output_info_lbl.setText("<b>Preview</b><br>Updating folder matches…")

    def _on_folder_matches_updated(
        self, generation: int, path: str, recipe: dict | None, error: str,
    ) -> None:
        if sip.isdeleted(self) or generation != self._folder_preview_generation:
            return
        if error:
            self._show_folder_reference_preview_unavailable(
                f"{error} Choose the source root containing this file and check the references.",
                preserve_folder_monitor=True,
            )
        else:
            self._refresh_preview(path, _resolved_recipe=recipe)

    def _refresh_preview(self, path: str, *, _resolved_recipe: dict | None = None) -> None:
        """Show *path* in the compare pane using the current format and quality.

        For animated GIFs the 'before' side is animated via QMovie.  For all
        other files the source image is loaded statically.  The 'after' side
        always shows an in-memory converted version so the user can see the
        effect of the chosen format and quality before committing.
        """
        if not path:
            self._clear_preview_state()
            return
        recipe = self._active_recipe()
        folder_references = _has_folder_references(recipe)
        if _resolved_recipe is None:
            self._stop_folder_preview_monitor()
        if not os.path.isfile(path):
            self._clear_preview_state()
            source_root = self._recipe_source_root_edit.text().strip()
            if folder_references and source_root:
                reason = "The selected source file is missing."
                self._show_folder_reference_preview_unavailable(reason)
                self._start_folder_preview_monitor(recipe, source_root, path, None, reason)
            return
        if folder_references and _resolved_recipe is None:
            source_root = self._recipe_source_root_edit.text().strip()
            if not source_root or not os.path.isdir(source_root):
                self._show_folder_reference_preview_unavailable(
                    "Choose a valid source root using Folder reference source root below."
                )
                if source_root:
                    self._start_folder_preview_monitor(recipe, source_root, path, None, "")
                return
            if Path(path).suffix.lower() == ".gif" and get_gif_frame_count(path) > 1:
                self._show_folder_reference_preview_unavailable(
                    "Animated GIF batches match the selected extracted frames; "
                    "preview is unavailable before frame selection."
                )
                return
            try:
                resolved = resolve_folder_references(recipe, source_root, [path])[path]
            except (OSError, ValueError) as exc:
                self._show_folder_reference_preview_unavailable(
                    f"{exc} Choose the source root containing this file and check the references."
                )
                self._start_folder_preview_monitor(recipe, source_root, path, None, str(exc))
                return
            self._start_folder_preview_monitor(recipe, source_root, path, resolved, "")
            recipe = resolved
        elif folder_references:
            recipe = _resolved_recipe
        if Path(path).suffix.lower() == ".tim" and self._tim_palette_check.isChecked():
            self._clear_preview_state()
            self._output_info_lbl.setText(
                "<b>Preview unavailable</b><br>Explicit TIM palette selected; "
                "queue thumbnails use Auto."
            )
            return
        if Path(path).suffix.lower() == ".dds" and self._dds_array_layer_check.isChecked():
            self._clear_preview_state()
            self._output_info_lbl.setText(
                "<b>Preview unavailable</b><br>Explicit DDS layer selected; "
                "queue thumbnails use Auto."
            )
            return

        # Disconnect any stale previous loader to prevent it from overwriting
        # the current preview after the selection or format has changed.
        self._stop_preview_loader()
        watched = self._preview_watcher.files()
        if watched:
            self._preview_watcher.removePaths(watched)
        self._preview_folder_reference = folder_references
        preview_inputs = [path]
        if folder_references:
            preview_inputs.extend(
                os.path.expanduser(step["reference_path"]) for step in recipe["steps"]
                if step["operation"] == "alpha_transfer" and "reference_path" in step
            )
        self._preview_file_signatures = {
            name: self._preview_file_signature(name) for name in preview_inputs
        }
        watchable = [
            name for name, signature in self._preview_file_signatures.items()
            if signature is not None
        ]
        if watchable:
            self._preview_watcher.addPaths(watchable)

        fmt_data = self._fmt_combo.currentData()
        selected_fmt = fmt_data[0] if fmt_data else "PNG"
        target_fmt = recipe_target_format(recipe, selected_fmt) if recipe else selected_fmt
        if output_format_unavailable_reason(target_fmt):
            target_fmt = "PNG"
        if recipe:
            from ..core.conversion_recipes import recipe_may_add_alpha

            if recipe_may_add_alpha(recipe) and output_format_discards_alpha(target_fmt):
                target_fmt = "PNG"
        quality = self._quality_spin.value()
        self._preview_request_id += 1
        request_id = self._preview_request_id
        source_changed = path != self._current_preview_path
        self._current_preview_path = path

        # Detect animated GIF so we can play it in the before side
        is_animated_gif = (
            Path(path).suffix.lower() == ".gif"
            and get_gif_frame_count(path) > 1
        )

        if is_animated_gif:
            self._before_is_animated = True
            # Animate the source side using Qt's built-in QMovie so every
            # frame plays back at the correct delay.
            self._compare.animate_before(path)
            # Set the after side to "loading" while we convert the first frame.
            self._compare.set_loading()
            # Only a new source resets playback; format/quality edits preserve it.
            if source_changed:
                self._gif_speed_slider.blockSignals(True)
                self._gif_speed_slider.setValue(100)
                self._gif_speed_slider.blockSignals(False)
            self._on_gif_speed_changed(self._gif_speed_slider.value())
            self._gif_speed_widget.setVisible(True)
            # Populate source info panel directly (frame count etc.) since the
            # background loader only gets the first PIL frame.
            try:
                from PIL import Image
                with Image.open(path) as _im:
                    _w, _h = _im.size
                    _n = getattr(_im, "n_frames", 1)
                    _sz = os.path.getsize(path)
                _sz_str = (
                    f"{_sz} B" if _sz < 1024
                    else (f"{_sz / 1024:.1f} KB" if _sz < 1024 ** 2
                          else f"{_sz / 1024 ** 2:.1f} MB")
                )
                self._source_info_lbl.setText(
                    f"<b>Source</b><br>size<br><b>{_w} × {_h}</b><br>"
                    f"mode<br><b>GIF · {_n} frames</b><br>"
                    f"<b>{_sz_str}</b>"
                )
            except Exception:
                self._source_info_lbl.setText("<b>Source</b><br>GIF animation")
        else:
            self._before_is_animated = False
            self._compare.set_loading()
            # Hide GIF speed slider for non-animated sources.
            self._gif_speed_widget.setVisible(False)

        resize = (
            (self._width_spin.value(), self._height_spin.value())
            if self._resize_check.isChecked() else None
        )
        self._preview_loader = _ConverterPreviewLoader(
            path, target_fmt, quality, resize=resize,
            keep_metadata=self._keep_metadata_check.isChecked(),
            recipe=recipe,
        )
        self._preview_loader.ready.connect(
            lambda src_qi, out_qi, src_meta, out_meta, rid=request_id, expected_path=path:
            self._on_preview_ready_if_current(rid, expected_path, src_qi, out_qi, src_meta, out_meta)
        )
        self._preview_loader.failed.connect(
            lambda err, rid=request_id, expected_path=path:
            self._on_preview_failed_if_current(rid, expected_path, err)
        )
        self._preview_loader.start()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _browse_out_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Output Folder")
        if folder:
            self._out_dir_edit.setText(folder)
            self._settings.set("converter_output_dir", folder)
            self.output_dir_changed.emit(folder)

    def set_output_dir(self, path: str) -> None:
        """Set the output directory from an external source without emitting output_dir_changed."""
        self._out_dir_edit.blockSignals(True)
        self._out_dir_edit.setText(path)
        self._out_dir_edit.blockSignals(False)
        self._settings.set("converter_output_dir", path)

    @pyqtSlot(QImage, QImage, str, str)
    def _on_preview_ready(self, src_qi: QImage, out_qi: QImage, src_meta: str, out_meta: str):
        """Called when the converter preview loader finishes loading both images."""
        # When the source is an animated GIF, the 'before' side is already
        # playing via QMovie.  Only update the 'after' (converted output) side
        # so the animation is not replaced by a static first-frame snapshot.
        if not self._before_is_animated:
            self._compare.set_before(src_qi)
        self._compare.set_after(out_qi)

        def _info_text(label: str, meta: str, skip_first: bool = False) -> str:
            """Format metadata as label+bold-value pairs, matching the Alpha & RGBA Adjuster style.

            Each data line becomes a label row followed by a bold-value row (e.g.
            ``size<br><b>640 × 480</b>``), mirroring the BEFORE/AFTER stats panels
            in the Alpha & RGBA Adjuster tab.  Lines containing ``  ·  `` are split into two
            rows (size + mode).  Lines starting with ``Preview as`` become a ``fmt``
            row.  All other lines are shown as plain bold values.
            """
            lines = meta.strip().splitlines()
            # src_meta starts with the filename – skip it; out_meta has no such line.
            data_lines = lines[1:] if skip_first and len(lines) > 1 else lines
            parts = []
            for raw in data_lines:
                raw = raw.strip()
                if not raw:
                    continue
                if raw.startswith("Preview as "):
                    # e.g. "Preview as PNG" or "Preview as JPEG  ·  Q 90"
                    rest = raw[len("Preview as "):]
                    parts.append(f"fmt<br><b>{rest.strip()}</b>")
                elif "  ·  " in raw:
                    # "W × H  ·  MODE" → split into a size row and a mode row.
                    left, right = raw.split("  ·  ", 1)
                    parts.append(f"size<br><b>{left.strip()}</b>")
                    parts.append(f"mode<br><b>{right.strip()}</b>")
                else:
                    parts.append(f"<b>{raw}</b>")
            return f"<b>{label}</b><br>" + "<br>".join(parts)

        # src_meta: filename \n dims·mode \n filesize  → skip the filename line.
        # out_meta: dims·mode \n fmt \n estsize        → all lines are data.
        self._source_info_lbl.setText(_info_text("Source", src_meta, skip_first=True))
        self._output_info_lbl.setText(_info_text("Output", out_meta, skip_first=False))
        if self._preview_folder_reference:
            self._output_info_lbl.setText(
                self._output_info_lbl.text()
                + "<br>Preview only; batch matches still require review."
            )
        self.queue_status_changed.emit(self.get_queue_status_text())

    @pyqtSlot(str)
    def _on_preview_failed(self, err: str):
        """Called when the converter preview loader encounters an error."""
        self._compare.clear()
        self._source_info_lbl.setText("")
        err_snippet = err.strip()[:40] if err.strip() else "unknown error"
        self._output_info_lbl.setText(
            f"<b>Output</b><br>Preview<br><b>unavailable</b><br><b>{err_snippet}</b>"
        )
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _on_preview_ready_if_current(
        self,
        request_id: int,
        expected_path: str,
        src_qi: QImage,
        out_qi: QImage,
        src_meta: str,
        out_meta: str,
    ) -> None:
        if sip.isdeleted(self):
            return
        if request_id != self._preview_request_id or expected_path != self._current_preview_path:
            return
        if not self._preview_inputs_are_current():
            self._on_preview_input_changed(expected_path)
            return
        self._preview_loader = None
        self._on_preview_ready(src_qi, out_qi, src_meta, out_meta)

    def _on_preview_failed_if_current(self, request_id: int, expected_path: str, err: str) -> None:
        if sip.isdeleted(self):
            return
        if request_id != self._preview_request_id or expected_path != self._current_preview_path:
            return
        if not self._preview_inputs_are_current():
            self._on_preview_input_changed(expected_path)
            return
        self._preview_loader = None
        self._on_preview_failed(err)

    @pyqtSlot(str, str)
    def _on_thumbnail_failed(self, path: str, reason: str) -> None:
        name = os.path.basename(path) or path
        short_reason = reason.splitlines()[0].strip() if reason else "thumbnail generation failed"
        if self._thumbnail_failure_log_count < 5:
            self._log_msg(f"⚠ Thumbnail skipped for {name} — {short_reason}")
        elif self._thumbnail_failure_log_count == 5:
            self._log_msg("⚠ Additional thumbnail failures suppressed — see list overlay for the latest affected file.")
        self._thumbnail_failure_log_count += 1

    def _save_format_setting(self):
        fmt_data = self._fmt_combo.currentData()
        if fmt_data:
            self._settings.set("last_converter_format", fmt_data[0])

    def _load_recipe_presets(self) -> list[dict]:
        raw = self._settings.get("converter_named_recipes", "[]")
        if isinstance(raw, str) and len(raw.encode("utf-8")) > 512 * 1024:
            return []
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return []
        if not isinstance(payload, list) or len(payload) > 100:
            return []
        recipes = []
        seen_names = set()
        for item in payload:
            try:
                recipe = validate_recipe(item)
            except (TypeError, ValueError):
                continue
            key = recipe["name"].casefold()
            if key in seen_names:
                continue
            seen_names.add(key)
            recipes.append(recipe)
        return recipes

    def _populate_recipe_combo(self, selected_name: str | None = None) -> None:
        if selected_name is None:
            selected_name = self._settings.get("converter_selected_recipe", "")
        self._recipe_combo.blockSignals(True)
        self._recipe_combo.clear()
        self._recipe_combo.addItem("No recipe", userData=None)
        selected_index = 0
        for recipe in self._recipe_presets:
            self._recipe_combo.addItem(recipe["name"], userData=recipe)
            if recipe["name"] == selected_name:
                selected_index = self._recipe_combo.count() - 1
        self._recipe_combo.setCurrentIndex(selected_index)
        self._recipe_combo.blockSignals(False)
        self._on_recipe_changed(selected_index)

    def _persist_recipe_presets(self) -> None:
        serialized = json.dumps(self._recipe_presets, ensure_ascii=False)
        if len(serialized.encode("utf-8")) > 512 * 1024:
            raise ValueError("Saved recipes exceed the 512 KiB settings limit.")
        self._settings.set("converter_named_recipes", serialized)
        if hasattr(self._settings, "sync"):
            self._settings.sync()

    def _active_recipe(self) -> dict | None:
        recipe = self._recipe_combo.currentData()
        return validate_recipe(recipe) if recipe else None

    def _on_recipe_changed(self, index: int) -> None:
        recipe = self._recipe_combo.itemData(index) if index >= 0 else None
        name = recipe["name"] if isinstance(recipe, dict) else ""
        if self._settings.get("converter_selected_recipe", "") != name:
            self._settings.set("converter_selected_recipe", name)
        self._btn_recipe_export.setEnabled(bool(recipe))
        self._btn_recipe_remove.setEnabled(bool(recipe))
        if not recipe:
            self._recipe_summary.setText("No recipe selected.")
        else:
            steps = []
            for step in recipe["steps"]:
                operation = step["operation"].replace("_", " ").title()
                if operation == "Resize":
                    operation += f" {step['width']} × {step['height']}"
                elif operation == "Convert":
                    operation += f" to {step['format']}"
                steps.append(operation)
            self._recipe_summary.setText("Order: " + " → ".join(steps))
        if hasattr(self, "_file_list"):
            self._clear_preview_state()
            if (_has_folder_references(recipe)
                    and not os.path.isdir(self._recipe_source_root_edit.text().strip())):
                self._show_folder_reference_preview_unavailable(
                    "Choose a valid source root using Folder reference source root below."
                )
            else:
                self._preview_debounce.start()

    def _show_folder_reference_preview_unavailable(
        self, reason: str, *, preserve_folder_monitor: bool = False,
    ) -> None:
        self._clear_preview_state(preserve_folder_monitor=preserve_folder_monitor)
        self._output_info_lbl.setText(
            "<b>Preview unavailable</b><br>" + html.escape(reason)
        )

    def _on_recipe_source_root_changed(self, value: str) -> None:
        self._settings.set("converter_recipe_source_root", value)
        if _has_folder_references(self._active_recipe()):
            self._clear_preview_state()
            if os.path.isdir(value.strip()):
                self._preview_debounce.start()
            else:
                self._show_folder_reference_preview_unavailable(
                    "Choose a valid source root using Folder reference source root below."
                )

    def _browse_recipe_source_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Source Folder for Alpha Reference Matching",
            self._recipe_source_root_edit.text().strip(),
        )
        if folder:
            self._recipe_source_root_edit.setText(folder)

    def _edit_recipe(self) -> None:
        current = self._active_recipe()
        draft = current or {
            "name": "New recipe",
            "steps": [{"operation": "edge_cleanup", "radius": 4}],
        }
        dialog = ConverterRecipeDialog(draft, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            recipe = validate_recipe(dialog.recipe())
        except (TypeError, ValueError, RecursionError) as exc:
            QMessageBox.warning(self, "Invalid Recipe", str(exc))
            return

        old_name = current["name"] if current else None
        duplicate = next(
            (item for item in self._recipe_presets
             if item["name"].casefold() == recipe["name"].casefold()
             and item["name"] != old_name),
            None,
        )
        if duplicate:
            QMessageBox.warning(self, "Recipe Name Exists", "Choose a unique recipe name.")
            return
        if old_name:
            self._recipe_presets = [
                recipe if item["name"] == old_name else item
                for item in self._recipe_presets
            ]
        else:
            self._recipe_presets.append(recipe)
        try:
            self._persist_recipe_presets()
        except ValueError as exc:
            QMessageBox.warning(self, "Recipe Not Saved", str(exc))
            return
        self._populate_recipe_combo(recipe["name"])

    def _import_recipe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Conversion Recipe", "", "Recipe JSON (*.json)"
        )
        if not path:
            return
        try:
            if os.path.getsize(path) > 256 * 1024:
                raise ValueError("Recipe files are limited to 256 KiB.")
            with open(path, "r", encoding="utf-8") as stream:
                recipe = validate_recipe(json.load(stream))
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
            QMessageBox.warning(self, "Recipe Import Failed", str(exc))
            return
        existing = next(
            (item for item in self._recipe_presets
             if item["name"].casefold() == recipe["name"].casefold()),
            None,
        )
        if existing and QMessageBox.question(
            self, "Replace Recipe?",
            f"A recipe named “{recipe['name']}” already exists. Replace it?",
        ) != QMessageBox.StandardButton.Yes:
            return
        if existing:
            self._recipe_presets = [
                recipe if item["name"].casefold() == recipe["name"].casefold() else item
                for item in self._recipe_presets
            ]
        else:
            self._recipe_presets.append(recipe)
        try:
            self._persist_recipe_presets()
        except ValueError as exc:
            QMessageBox.warning(self, "Recipe Not Saved", str(exc))
            return
        self._populate_recipe_combo(recipe["name"])

    def _export_recipe(self) -> None:
        recipe = self._active_recipe()
        if not recipe:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Conversion Recipe", f"{recipe['name']}.json",
            "Recipe JSON (*.json)",
        )
        if not path:
            return
        if Path(path).suffix.lower() != ".json":
            path += ".json"
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with staged_output_path(path) as staged:
                Path(staged).write_text(
                    json.dumps(recipe, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        except OSError as exc:
            QMessageBox.warning(self, "Recipe Export Failed", str(exc))

    def _remove_recipe(self) -> None:
        recipe = self._active_recipe()
        if not recipe:
            return
        if QMessageBox.question(
            self, "Remove Recipe?",
            f"Remove the saved recipe “{recipe['name']}”?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._recipe_presets = [
            item for item in self._recipe_presets if item["name"] != recipe["name"]
        ]
        self._persist_recipe_presets()
        self._populate_recipe_combo("")

    # ------------------------------------------------------------------
    # Processing
    # ------------------------------------------------------------------

    def _run(self):
        if self._worker and self._worker.isRunning():
            return

        files = [self._file_list.item(i).text() for i in range(self._file_list.count())]
        if not files:
            QMessageBox.information(self, "No Files", "Please add files or a folder first.")
            return

        fmt_data = self._fmt_combo.currentData()
        if not fmt_data:
            return
        selected_format, selected_ext = fmt_data
        recipe = self._active_recipe()
        target_format = recipe_target_format(recipe, selected_format) if recipe else selected_format
        target_ext = SUPPORTED_OUTPUT_FORMATS.get(target_format, selected_ext)
        actual_target_format = target_format
        actual_target_ext = target_ext
        format_unavailable = output_format_unavailable_reason(target_format)
        if format_unavailable:
            actual_target_format = "PNG"
            actual_target_ext = ".png"
            QMessageBox.information(
                self,
                "Output Format Fallback",
                f"{target_format} export is unavailable in this build.\n"
                f"{format_unavailable}\n\n"
                "This batch will be saved as PNG instead.",
            )

        supported_exts = self._supported_input_exts()
        expanded = collect_files(
            files,
            extensions=supported_exts,
            recursive=self._recursive_check.isChecked(),
        )
        if not expanded:
            noun = "media" if target_format == "GIF" else "image"
            QMessageBox.information(self, "No Files", f"No supported {noun} files found.")
            return

        # ------------------------------------------------------------------
        # When the target format is GIF, open the GIF Builder so the user can
        # compose a proper animated GIF from the selected files.  Pre-populate
        # it with the files already in the queue.
        # ------------------------------------------------------------------
        if actual_target_format == "GIF":
            if recipe and any(
                step["operation"] != "convert" for step in recipe["steps"]
            ):
                QMessageBox.warning(
                    self,
                    "GIF Recipe Not Supported",
                    "GIF output is composed in GIF Builder. Remove pixel-operation "
                    "steps from this recipe or choose a single-frame output format.",
                )
                return
            selected = []
            if self._dds_array_layer_check.isChecked():
                selected.append("DDS array layer")
            if self._tim_palette_check.isChecked():
                selected.append("TIM palette")
            if selected:
                QMessageBox.warning(
                    self,
                    "GIF Builder Input Selection",
                    f"GIF Builder cannot use the selected {' and '.join(selected)}.\n\n"
                    "Disable the explicit input selection in Advanced to open GIF Builder, "
                    "or choose another output format to use it.",
                )
                return
            self._open_gif_builder(expanded)
            return

        out_dir = self._out_dir_edit.text().strip() or None
        suffix = self._suffix_edit.text().strip()
        quality = self._quality_spin.value()
        dds_variant = self._dds_variant_combo.currentData() or "auto"
        collision_policy = self._collision_policy_combo.currentData() or "overwrite"
        dds_array_layer = (
            self._dds_array_layer_spin.value()
            if self._dds_array_layer_check.isChecked()
            else None
        )
        tim_palette_index = (
            self._tim_palette_spin.value() if self._tim_palette_check.isChecked() else None
        )
        if actual_target_format == "DDS" and dds_variant in {"dxt1", "dxt3", "dxt5"} and not self._dds_compression_available:
            QMessageBox.warning(
                self,
                "DDS Compression Unavailable",
                "Compressed DDS output variants require ImageMagick/wand.\n"
                "Install it or choose Auto, RGB, or RGBA in the DDS variant selector.",
            )
            return
        resize = None
        if self._resize_check.isChecked():
            resize = (self._width_spin.value(), self._height_spin.value())

        # ------------------------------------------------------------------
        # GIF frame picker: for each animated GIF in the file list, show the
        # frame-picker dialog so the user can choose which frames to export.
        # Selected frames are extracted to a temp directory and the GIF path
        # is replaced in the expanded list with one path per chosen frame.
        # ------------------------------------------------------------------
        expanded, logical_sources = self._expand_gif_frames(expanded)
        if expanded is None:
            # User cancelled the frame-picker dialog for at least one GIF.
            return
        if not expanded:
            QMessageBox.information(self, "No Frames Selected",
                                    "No frames were selected for export.")
            return

        # Determine a common root directory for relative path preservation
        input_root = None
        logical_files = [logical_sources.get(path, path) for path in expanded]
        if len(logical_files) > 1:
            try:
                dirs = [os.path.dirname(f) for f in logical_files]
                input_root = os.path.commonpath(dirs)
            except ValueError:
                pass

        recipes_by_source = None
        if _has_folder_references(recipe):
            source_root = self._recipe_source_root_edit.text().strip()
            if not source_root:
                self._browse_recipe_source_root()
                source_root = self._recipe_source_root_edit.text().strip()
                if not source_root:
                    return
            if not os.path.isdir(source_root):
                QMessageBox.warning(
                    self, "Cannot Match Alpha References",
                    "Choose a valid Folder reference source root before converting.",
                )
                return
            try:
                resolved = resolve_folder_references(recipe, source_root, logical_files)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Cannot Match Alpha References", str(exc))
                return
            recipes_by_source = {
                path: resolved[logical_sources.get(path, path)] for path in expanded
            }
            lines = []
            for source, resolved_recipe in resolved.items():
                references = [
                    step["reference_path"] for original, step in zip(
                        recipe["steps"], resolved_recipe["steps"]
                    )
                    if original["operation"] == "alpha_transfer"
                    and "reference_folder" in original
                ]
                lines.append(f"{os.path.relpath(source, source_root)}  ←  " + ", ".join(references))
            review = QMessageBox(self)
            review.setWindowTitle("Review Alpha Reference Matches")
            review.setIcon(QMessageBox.Icon.Question)
            review.setText(f"Use these alpha references for {len(lines)} source file(s)?")
            review.setInformativeText(
                "Check the detailed matches before converting. Output folders preserve "
                "paths relative to the selected source folder."
            )
            review.setDetailedText("\n".join(lines))
            review.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            review.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if review.exec() != QMessageBox.StandardButton.Yes:
                return
            input_root = source_root

        config = {
            "files": list(expanded),
            "target_format": actual_target_format,
            "target_ext": actual_target_ext,
            "requested_format": target_format,
            "output_dir": out_dir,
            "input_root": input_root,
            "quality": quality,
            "resize": list(resize) if resize else None,
            "keep_metadata": self._keep_metadata_check.isChecked(),
            "dds_variant": self._dds_variant_combo.currentData() or "auto",
            "dds_array_layer": dds_array_layer,
            "tim_palette_index": tim_palette_index,
            "suffix": suffix,
            "source_aliases": logical_sources,
            "recipe": recipe,
            "collision_policy": collision_policy,
            "recipes_by_source": recipes_by_source,
            "recursive": self._recursive_check.isChecked(),
        }
        config["frame_sources"] = dict(self._gif_frame_sources)
        if not self._batch_snapshot_needs_thread(config, expanded, logical_sources):
            try:
                job_id = self._batch_journal.create(config, expanded, logical_sources)
            except BatchJobError as exc:
                self._launch_saved_batch(
                    config, None, format_unavailable=format_unavailable,
                    persistence_notice=(
                        f"⚠ This batch could not be safely journaled ({exc}); "
                        "running normal non-resumable conversion."
                    ),
                )
            except Exception as exc:
                QMessageBox.warning(
                    self, "Cannot Save Converter Batch",
                    f"The batch was not started because its journal could not be durably written:\n{exc}",
                )
            else:
                self._launch_saved_batch(
                    config, job_id, format_unavailable=format_unavailable
                )
            return
        self._pending_batch_config = config
        self._pending_format_unavailable = format_unavailable
        self._btn_run.setEnabled(False)
        self._btn_resume_batch.setEnabled(False)
        self._btn_stop.setEnabled(False)
        self._status_lbl.setText("Preparing resumable batch…")
        self._spinner_timer.start()
        self._batch_create_thread = _ConverterJournalCreateThread(
            self._batch_journal, config, expanded, logical_sources, self
        )
        self._batch_create_thread.created.connect(self._on_batch_journal_created)
        self._batch_create_thread.failed.connect(self._on_batch_journal_create_failed)
        self._batch_create_thread.start()

    @staticmethod
    def _batch_snapshot_needs_thread(
        config: dict, files: list[str], aliases: dict[str, str]
    ) -> bool:
        paths = set(files)
        paths.update(aliases.values())
        paths.update((config.get("frame_sources") or {}).values())
        recipes = [config.get("recipe"), *(config.get("recipes_by_source") or {}).values()]
        for recipe in recipes:
            if not isinstance(recipe, dict):
                continue
            for step in recipe.get("steps", []):
                if isinstance(step, dict) and step.get("reference_path"):
                    paths.add(step["reference_path"])
        if len(paths) > 8:
            return True
        total_bytes = 0
        for path in paths:
            try:
                total_bytes += os.path.getsize(path)
            except OSError:
                return True
            if total_bytes > 8 * 1024 * 1024:
                return True
        return False

    def _on_batch_journal_created(self, job_id: str) -> None:
        thread = self._batch_create_thread
        if thread is not None:
            thread.wait()
        config = self._pending_batch_config
        format_unavailable = self._pending_format_unavailable
        self._pending_batch_config = None
        self._pending_format_unavailable = ""
        self._batch_create_thread = None
        if self._closing:
            self._pending_batch_config = None
            self._pending_format_unavailable = ""
            return
        if config is None:
            return
        self._launch_saved_batch(
            config, job_id, format_unavailable=format_unavailable
        )

    def _on_batch_journal_create_failed(self, error: Exception) -> None:
        thread = self._batch_create_thread
        if thread is not None:
            thread.wait()
        config = self._pending_batch_config
        format_unavailable = self._pending_format_unavailable
        self._pending_batch_config = None
        self._pending_format_unavailable = ""
        self._batch_create_thread = None
        if self._closing:
            self._pending_batch_config = None
            self._pending_format_unavailable = ""
            return
        if config is None:
            return
        if isinstance(error, BatchJobError):
            self._launch_saved_batch(
                config, None, format_unavailable=format_unavailable,
                persistence_notice=(
                    f"⚠ This batch could not be safely journaled ({error}); "
                    "running normal non-resumable conversion."
                ),
            )
            return
        self._spinner_timer.stop()
        self._btn_run.setEnabled(True)
        self._btn_stop.setEnabled(False)
        self._btn_resume_batch.setEnabled(
            bool(self._batch_journal.list_resumable())
        )
        self._status_lbl.setText("Batch not started; durable journal write failed.")
        QMessageBox.warning(
            self, "Cannot Save Converter Batch",
            f"The batch was not started because its journal could not be durably written:\n{error}",
        )

    def _resume_saved_batch(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        jobs = self._batch_journal.list_resumable()
        if not jobs:
            self._btn_resume_batch.setEnabled(False)
            return
        record = jobs[0]
        try:
            self._launch_saved_batch(record["config"], record["job_id"], resumed=True)
        except (BatchJobError, KeyError, TypeError, ValueError) as exc:
            QMessageBox.warning(
                self, "Cannot Resume Converter Batch",
                f"The saved batch could not be resumed safely:\n{exc}",
            )
            self._btn_resume_batch.setEnabled(
                bool(self._batch_journal.list_resumable())
            )

    def _launch_saved_batch(
        self, config: dict, job_id: str, *, resumed: bool = False,
        format_unavailable: str = "", persistence_notice: str = "",
    ) -> None:
        expanded = list(config["files"])
        logical_sources = dict(config.get("source_aliases") or {})
        recipe = config.get("recipe")
        target_format = config.get("requested_format", config["target_format"])
        actual_target_format = config["target_format"]
        self._last_run_files = expanded
        self._last_run_format = actual_target_format
        self._last_run_source_aliases = logical_sources
        self._last_run_options = {
            "requested_format": target_format,
            "actual_batch_format": actual_target_format,
            "quality": config["quality"],
            "resize": config.get("resize"),
            "preserve_metadata": config.get("keep_metadata", False),
            "dds_variant": config.get("dds_variant", "auto"),
            "dds_array_layer": config.get("dds_array_layer"),
            "tim_palette_index": config.get("tim_palette_index"),
            "suffix": config.get("suffix", ""),
            "output_dir": config.get("output_dir") or "",
            "recursive": config.get("recursive", False),
            "recipe": recipe,
            "collision_policy": config["collision_policy"],
        }
        self._last_run_out_dir = config.get("output_dir") or None
        self._log.clear()
        self._last_failed_files = []
        self._batch_error_reasons.clear()
        self._batch_error_files.clear()
        self._batch_failure_details.clear()
        self._reset_failure_actions()
        if resumed:
            self._log_msg("↻ Resuming saved Converter batch; inputs and prior outputs will be verified.")
        if persistence_notice:
            self._log_msg(persistence_notice)
        if format_unavailable:
            self._log_msg(
                f"⚠ {target_format} export unavailable — falling back to PNG for this batch."
            )
        self._progress.setValue(0)
        self._stop_requested = False
        self._batch_outputs.clear()
        self._btn_run.setEnabled(False)
        self._btn_stop.setEnabled(True)
        self._btn_resume_batch.setEnabled(False)
        self._status_lbl.setText("Resuming…" if resumed else "Converting…")
        self._spinner_idx = 0
        self._spinner_timer.start()
        self._batch_start_time = time.monotonic()
        self._batch_total = len(expanded)
        self.processing_started.emit()
        self._disconnect_worker_signals()
        self._worker = ConverterWorker(
            files=expanded,
            target_format=config["target_format"],
            target_ext=config["target_ext"],
            output_dir=config.get("output_dir"),
            input_root=config.get("input_root"),
            quality=config["quality"],
            resize=tuple(config["resize"]) if config.get("resize") else None,
            keep_metadata=config.get("keep_metadata", False),
            dds_variant=config.get("dds_variant", "auto"),
            dds_array_layer=config.get("dds_array_layer"),
            tim_palette_index=config.get("tim_palette_index"),
            suffix=config.get("suffix", ""),
            source_aliases=logical_sources,
            recipe=recipe,
            collision_policy=config["collision_policy"],
            recipes_by_source=config.get("recipes_by_source"),
            batch_journal=self._batch_journal if job_id else None,
            batch_job_id=job_id,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.file_done.connect(self._on_file_done)
        self._worker.finished.connect(self._on_finished)
        self._worker.output_manifest.connect(self._on_output_manifest)
        self._worker.start()

    @staticmethod
    def _ordered_unique_paths(paths: list[str]) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            ordered.append(path)
        return ordered

    def _current_queue_paths(self) -> list[str]:
        return [self._file_list.item(i).text() for i in range(self._file_list.count())]

    def _failed_source_paths(self) -> list[str]:
        if self._last_failed_files:
            return list(self._last_failed_files)
        return self._ordered_unique_paths([
            entry["source"] for entry in self._batch_failure_details if entry.get("source")
        ])

    def _successful_source_paths(self) -> list[str]:
        failed = set(self._failed_source_paths())
        return [path for path in self._last_run_files if path not in failed]

    def _reset_failure_actions(self) -> None:
        self._failure_actions_lbl.setText("")
        self._btn_retry_failed.setEnabled(False)
        self._btn_keep_failed.setEnabled(False)
        self._btn_skip_failed.setEnabled(False)
        self._btn_export_failures.setEnabled(False)

    def _refresh_failure_actions(self) -> None:
        failed_files = self._failed_source_paths()
        if not failed_files:
            self._reset_failure_actions()
            return
        repeated_groups = sum(1 for count in self._batch_error_reasons.values() if count > 1)
        top_reason = ""
        if self._batch_error_reasons:
            reason, count = self._batch_error_reasons.most_common(1)[0]
            top_reason = f" Most common: {reason} ({count}×)."
        repeat_text = (
            f" {repeated_groups} repeated issue group{'s' if repeated_groups != 1 else ''}."
            if repeated_groups else
            ""
        )
        self._failure_actions_lbl.setText(
            f"Recovery actions ready: {len(failed_files)} failed file{'s' if len(failed_files) != 1 else ''}.{repeat_text}{top_reason}"
        )
        self._btn_retry_failed.setEnabled(True)
        self._btn_keep_failed.setEnabled(True)
        self._btn_skip_failed.setEnabled(True)
        self._btn_export_failures.setEnabled(True)

    def _replace_queue_paths(self, paths: list[str]) -> int:
        deduped = self._ordered_unique_paths(paths)
        self._file_list._clear_all()
        if not deduped:
            self._clear_preview_state()
            return 0
        added = self._file_list.add_paths_batch(deduped)
        if added:
            self._file_list.setCurrentRow(0)
            self.files_added.emit()
        return added

    def _keep_failed_only(self) -> None:
        failed_files = self._failed_source_paths()
        if not failed_files:
            QMessageBox.information(self, "No Failed Files", "There are no failed files from the last batch to keep.")
            return
        kept = self._replace_queue_paths(failed_files)
        self._status_lbl.setText(f"Kept {kept} failed file{'s' if kept != 1 else ''} in the queue.")
        self._log_msg(f"↻ Queue reduced to {kept} failed file{'s' if kept != 1 else ''} for follow-up.")

    def _skip_failed_files(self) -> None:
        failed = set(self._failed_source_paths())
        if not failed:
            QMessageBox.information(self, "No Failed Files", "There are no failed files from the last batch to remove.")
            return
        current = self._current_queue_paths()
        remaining = [path for path in current if path not in failed]
        removed = len(current) - len(remaining)
        self._replace_queue_paths(remaining)
        self._status_lbl.setText(f"Removed {removed} failed file{'s' if removed != 1 else ''} from the queue.")
        self._log_msg(f"⏭ Removed {removed} failed file{'s' if removed != 1 else ''} from the queue.")

    def _retry_failed_batch(self) -> None:
        failed_files = self._failed_source_paths()
        if not failed_files:
            QMessageBox.information(self, "No Failed Files", "There are no failed files from the last batch to retry.")
            return
        kept = self._replace_queue_paths(failed_files)
        self._log_msg(f"↻ Retrying {kept} failed file{'s' if kept != 1 else ''} from the last batch.")
        self._run()

    def _expand_gif_frames(self, files: list[str]) -> tuple[list[str] | None, dict[str, str]]:
        """
        For every animated GIF in *files*, show :class:`GifFramePickerDialog`
        and replace the GIF path with one temporary PNG path per selected frame.

        Non-GIF files (and single-frame GIFs) are passed through unchanged.

        Returns a tuple ``(expanded, logical_sources)``:
        - *expanded* is the new file list on success, or ``None`` if the user
          cancelled the dialog for any GIF.
        - *logical_sources* maps extracted frame paths back to the
          original per-frame logical source path so output routing still treats
          them as if they came from the source GIF's directory tree.
        """
        from PIL import Image

        self._gif_frame_sources = {}
        # Collect GIFs that actually have multiple frames
        animated_gifs = [f for f in files if get_gif_frame_count(f) > 1]
        if not animated_gifs:
            return files, {}  # nothing to expand

        # A selected frame must outlive the UI process so an interrupted batch
        # can be resumed. Keep it beside the durable journal, not in OS temp.
        self._cleanup_gif_temp_dir()
        frame_root = self._batch_journal.root / "selected_frames"
        frame_root.mkdir(parents=True, exist_ok=True)
        self._gif_temp_dir = Path(tempfile.mkdtemp(prefix="frames_", dir=frame_root))
        tmp_root = self._gif_temp_dir
        self._gif_frame_sources = {}

        result: list[str] = []
        logical_sources: dict[str, str] = {}
        for src in files:
            if get_gif_frame_count(src) <= 1:
                result.append(src)
                continue

            # Show frame picker for this GIF
            dlg = GifFramePickerDialog(src, parent=self)
            if dlg.exec() != dlg.DialogCode.Accepted:
                # User cancelled – abort the whole run
                self._cleanup_gif_temp_dir()
                return None, {}

            chosen = dlg.selected_indices()
            if not chosen:
                # User left everything unchecked for this GIF; skip it
                continue

            # Extract chosen frames as temporary PNG files.
            #
            # For correct output each frame must be built by compositing onto an
            # accumulating RGBA canvas from frame 0 (GIF delta encoding stores
            # only the changed pixels; drawing them straight from seek() produces
            # frames that look identical or show only a small patch).
            stem = Path(src).stem
            try:
                gif = Image.open(src)
                canvas = curr = previous_canvas = composite = paste_img = None
                try:
                    canvas_size = gif.size
                    n_frames = getattr(gif, 'n_frames', 1)
                    canvas = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
                    chosen_set = set(chosen)
                    max_idx = max(chosen_set, default=-1)

                    for frame_no in range(min(max_idx + 1, n_frames)):
                        gif.seek(frame_no)
                        curr = gif.convert("RGBA")
                        previous_canvas = canvas.copy()
                        composite = canvas.copy()
                        rect = _gif_frame_rect(gif, curr)
                        left, top, right, bottom = rect
                        rect_size = (max(0, right - left), max(0, bottom - top))
                        if curr.size == rect_size:
                            paste_img = curr
                        elif curr.width >= right and curr.height >= bottom:
                            paste_img = curr.crop(rect)
                        else:
                            paste_img = curr
                        try:
                            composite.paste(paste_img, (left, top), paste_img)
                        finally:
                            if paste_img is not curr:
                                paste_img.close()
                            curr.close()

                        if frame_no in chosen_set:
                            frame_path = str(
                                tmp_root / f"{len(logical_sources):08d}_{stem}_frame{frame_no + 1:04d}.png"
                            )
                            logical_path = str(
                                Path(src).parent / f"{stem}_frame{frame_no + 1:04d}.png"
                            )
                            with staged_output_path(frame_path, durable=True) as staged:
                                composite.save(staged, format="PNG")
                            result.append(frame_path)
                            logical_sources[frame_path] = logical_path
                            self._gif_frame_sources[frame_path] = str(Path(src).resolve())

                        disposal = getattr(gif, "disposal_method", gif.info.get('disposal', 0))
                        canvas.close()
                        if disposal == 2:
                            # Restore-to-background: next frame starts fresh.
                            canvas = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
                            composite.close()
                            previous_canvas.close()
                        elif disposal == 3:
                            canvas = previous_canvas
                            composite.close()
                        else:
                            # disposal 0, 1 – carry the composite forward.
                            canvas = composite
                            previous_canvas.close()

                    canvas.close()
                finally:
                    for image in (canvas, curr, previous_canvas, composite, paste_img):
                        if image is not None:
                            image.close()
                    gif.close()
            except Exception as exc:
                self._cleanup_gif_temp_dir()
                QMessageBox.warning(
                    self, "GIF Frame Extraction Error",
                    f"Could not extract frames from {Path(src).name}:\n{exc}"
                )
                return None, {}
        return result, logical_sources

    def _open_gif_builder(self, initial_files: list[str]) -> None:
        """Open the GIF Builder dialog pre-populated with *initial_files*."""
        host = self.window()
        opener = getattr(host, "_open_or_focus_gif_builder", None)
        if callable(opener):
            opener(initial_files)
            return
        dlg = GifBuilderDialog(
            initial_files=initial_files,
            parent=self,
            tooltip_mgr=getattr(self.window(), "_tooltip_mgr", None),
            settings=self._settings,
        )
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _stop(self):
        if self._worker and self._btn_stop.isEnabled():
            self._stop_requested = True
            self._worker.stop()
            self._btn_stop.setEnabled(False)
            self._status_lbl.setText("Stopping…")

    def _stop_preview_loader(self) -> None:
        self._preview_request_id += 1
        loader = self._preview_loader
        if loader is None:
            return
        self._preview_loader = None
        loader.stop()
        try:
            loader.ready.disconnect()
            loader.failed.disconnect()
        except (RuntimeError, TypeError):
            pass

    def _stop_collect_thread(self) -> None:
        thread = self._collect_thread
        if thread is None:
            return
        self._collect_thread = None
        if thread.isRunning():
            thread.stop()
            thread.wait(200)

    def _clear_files(self) -> None:
        self._stop_collect_thread()
        self._file_list._clear_all()

    def _cleanup_gif_temp_dir(self) -> None:
        temp_dir = self._gif_temp_dir
        if temp_dir is None:
            return
        try:
            root = temp_dir.resolve()
            for record in self._batch_journal.list_resumable():
                if any(
                    Path(entry["source"]).resolve().is_relative_to(root)
                    for entry in record.get("entries", [])
                ):
                    self._gif_temp_dir = None
                    return
        except OSError:
            # A journal/path that cannot be inspected is not grounds to delete
            # potentially recoverable user data.
            self._gif_temp_dir = None
            return
        self._gif_temp_dir = None
        try:
            import shutil

            shutil.rmtree(temp_dir)
        except Exception:
            pass

    def _disconnect_worker_signals(self) -> None:
        worker = self._worker
        if worker is None:
            return
        try:
            worker.progress.disconnect()
            worker.file_done.disconnect()
            worker.finished.disconnect()
            worker.output_manifest.disconnect()
        except (RuntimeError, TypeError):
            pass

    # ------------------------------------------------------------------
    # Worker slots
    # ------------------------------------------------------------------

    @pyqtSlot(int, int, str)
    def _on_progress(self, current: int, total: int, path: str):
        from ._ui_utils import format_eta
        pct = int(current / max(total, 1) * 100)
        self._progress.setValue(pct)
        elapsed = time.monotonic() - self._batch_start_time
        eta_str = format_eta(current, total, elapsed)
        file_name = Path(path).name
        action = "Stopping…" if self._stop_requested else "Converting"
        self._status_lbl.setText(
            f"{action} {current + 1}/{total}: {file_name}{eta_str}"
        )
        # Update window title so the progress is visible in the taskbar
        win = self.window()
        if win is not None:
            win.setWindowTitle(
                f"[{pct}%] {action} {current + 1}/{total}: {file_name}"
            )

    @pyqtSlot(int)
    def _on_gif_speed_changed(self, value: int) -> None:
        """Update GIF speed label and apply the new speed to the preview animation."""
        self._gif_speed_value_lbl.setText(f"{value} %")
        self._compare.set_animation_speed(value)

    @pyqtSlot(str, bool, str)
    def _on_file_done(self, src: str, ok: bool, msg: str):
        name = Path(src).name
        if ok:
            # msg contains the destination path on success; show both names so
            # the user always knows where the converted file landed.
            parts = msg.splitlines() if msg else []
            dest_path = parts[0] if parts else ""
            dest_name = Path(dest_path).name if dest_path else "?"
            note = " ".join(part.strip() for part in parts[1:]) if len(parts) > 1 else ""
            if note:
                self._log_msg(f"✔ {name}  →  {dest_name}  ({note})")
            else:
                self._log_msg(f"✔ {name}  →  {dest_name}")
        else:
            reason = msg.splitlines()[-1].strip() if msg else "conversion failed"
            self._batch_error_reasons[reason] += 1
            self._batch_error_files.setdefault(reason, []).append(src)
            self._batch_failure_details.append({
                "source": src,
                "reason": reason,
                "detail": msg.strip() if msg else reason,
            })
            self._log_msg(f"✘ {name}  →  {reason}")

    @pyqtSlot(dict)
    def _on_output_manifest(self, outputs: dict) -> None:
        self._batch_outputs = outputs

    @pyqtSlot(int, int)
    def _on_finished(self, success: int, errors: int):
        from ._ui_utils import batch_completion_summary
        self._spinner_timer.stop()
        self._sync_run_button()
        progress, status = batch_completion_summary(
            success, errors, self._batch_total, self._stop_requested,
        )
        self._progress.setValue(progress)
        self._btn_run.setEnabled(True)
        self._btn_stop.setEnabled(False)
        self._btn_resume_batch.setEnabled(
            bool(self._batch_journal.list_resumable())
        )
        summary_note = ""
        if errors > 0 and self._batch_error_reasons:
            top_reason, top_count = self._batch_error_reasons.most_common(1)[0]
            summary_note = f" Most common issue: {top_reason} ({top_count} file{'s' if top_count != 1 else ''})."
        self._status_lbl.setText(f"{status}{summary_note}")
        self._log_msg(f"─── {status} ───")
        self._last_failed_files = self._failed_source_paths()
        self._cleanup_gif_temp_dir()
        if errors > 0 and self._batch_error_reasons:
            parts = [
                f"{count}× {reason}"
                for reason, count in self._batch_error_reasons.most_common(3)
            ]
            self._log_msg(f"Failure summary: {'  •  '.join(parts)}")
            successful = len(self._successful_source_paths())
            self._log_msg(
                f"Recovery actions ready: Retry Failed Files, Keep Failed Files, or Remove Failed Files. {successful} succeeded / {len(self._last_failed_files)} failed."
            )
            self._refresh_failure_actions()
        else:
            self._reset_failure_actions()
        # Restore the window title after processing
        try:
            from ..version import APP_DISPLAY_NAME
        except Exception:
            try:
                from src.version import APP_DISPLAY_NAME  # type: ignore[no-redef]
            except Exception:
                APP_DISPLAY_NAME = "FORMATOMANCER"
        win = self.window()
        if win is not None:
            win.setWindowTitle(
                f"🐼 {APP_DISPLAY_NAME}"
            )
        # Tell the user where converted files were saved so they don't have to
        # hunt for them (especially when no output folder was explicitly set).
        if self._last_run_out_dir:
            self._log_msg(f"Output folder: {self._last_run_out_dir}")
        else:
            self._log_msg("Output: saved next to each source file")

        # Refresh preview for the currently selected file so the pane stays
        # in sync after conversion (e.g. if the file was converted in-place).
        row = self._file_list.currentRow()
        item = self._file_list.item(row)
        if item:
            self._refresh_preview(item.text())

        # Record in history
        failure_by_source = {
            str(item.get("source") or ""): item
            for item in self._batch_failure_details
            if isinstance(item, dict)
        }
        results = []
        for source in self._last_run_files:
            logical_source = self._last_run_source_aliases.get(source, source)
            output = self._batch_outputs.get(source, "")
            failure = failure_by_source.get(source, {})
            if output:
                result_status = "success"
            elif failure:
                result_status = "failed"
            else:
                result_status = "not processed"
            results.append({
                "source": logical_source,
                "working_source": source if logical_source != source else "",
                "output": output,
                "output_format": Path(output).suffix.lower().lstrip(".") if output else "",
                "status": result_status,
                "reason": str(failure.get("reason") or ""),
                "detail": str(failure.get("detail") or failure.get("reason") or ""),
            })
        entry = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "format": self._last_run_format,
            "options": dict(self._last_run_options),
            "file_count": len(self._last_run_files),
            "success": success,
            "errors": errors,
            "stopped": self._stop_requested or success + errors < self._batch_total,
            "not_processed": max(0, self._batch_total - success - errors),
            "files": [
                Path(self._last_run_source_aliases.get(f, f)).name
                for f in self._last_run_files[:10]
            ],
            "results": results,
            "failure_details": [
                {
                    **failure,
                    "source_label": self._last_run_source_aliases.get(
                        str(failure.get("source") or ""),
                        str(failure.get("source") or ""),
                    ),
                }
                for failure in self._batch_failure_details
                if isinstance(failure, dict)
            ],
            # Store first file path for thumbnail display (item 9)
            "first_file": (
                self._last_run_source_aliases.get(
                    self._last_run_files[0], self._last_run_files[0]
                )
                if self._last_run_files else ""
            ),
        }
        if self._settings.get("history_track_converter", True):
            self._settings.add_converter_history(entry)
        # Notify main window so processing-based theme unlocks can fire
        if success > 0:
            self.processing_done.emit(success)
            # Emit first_conversion signal the very first time conversion succeeds
            if not self._settings.get("conversion_done_once", False):
                self._settings.set("conversion_done_once", True)
                self.first_conversion.emit()
            # Offer to delete the original source files when the conversion
            # produced separate output files (suffix set or different output dir).
            if not errors and success == self._batch_total:
                from ._ui_utils import verified_originals
                originals = verified_originals(self._batch_outputs)
                if originals:
                    self._offer_delete_originals(originals, len(originals))
        if errors > 0:
            self.processing_error.emit(errors)

    def _build_failure_report_payload(self) -> dict:
        grouped = []
        for reason, count in self._batch_error_reasons.most_common():
            files = [Path(path).name for path in self._batch_error_files.get(reason, [])]
            grouped.append({
                "reason": reason,
                "count": count,
                "files": files,
            })
        return {
            "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "format": self._last_run_format,
            "total_files": len(self._last_run_files),
            "error_count": sum(self._batch_error_reasons.values()),
            "failure_groups": grouped,
            "failures": list(self._batch_failure_details),
        }

    def _build_failure_report_text(self) -> str:
        payload = self._build_failure_report_payload()
        lines = [
            "FORMATOMANCER Conversion Failure Report",
            f"Generated: {payload['generated_at']}",
            f"Target format: {payload['format'] or 'Unknown'}",
            f"Batch size: {payload['total_files']}",
            f"Failures: {payload['error_count']}",
            "",
            "Failure groups:",
        ]
        for group in payload["failure_groups"]:
            lines.append(f"- {group['count']}× {group['reason']}")
            for file_name in group["files"][:20]:
                lines.append(f"    • {file_name}")
            if len(group["files"]) > 20:
                lines.append(f"    • … and {len(group['files']) - 20} more")
        if payload["failures"]:
            lines.extend(["", "Per-file failures:"])
            for entry in payload["failures"]:
                lines.append(f"- {Path(entry['source']).name}: {entry['reason']}")
                detail = str(entry.get("detail") or "").strip()
                if detail and detail != entry["reason"]:
                    lines.extend(f"    {line}" for line in detail.splitlines())
        return "\n".join(lines)

    def _export_failure_report(self) -> None:
        if not self._batch_failure_details:
            QMessageBox.information(self, "No Failures", "There is no failure report to export yet.")
            return
        default_name = "formatomancer-failure-report.txt"
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Failure Report",
            default_name,
            "Text Report (*.txt);;JSON Report (*.json)",
        )
        if not path:
            return
        chosen_path = path
        is_json = path.lower().endswith(".json") or "json" in selected_filter.lower()
        extension = ".json" if is_json else ".txt"
        if not path.lower().endswith(extension):
            path = f"{path}{extension}"
        from ._ui_utils import confirm_normalized_save_path, staged_output_path
        if not confirm_normalized_save_path(self, chosen_path, path):
            return
        try:
            if is_json:
                payload = self._build_failure_report_payload()
                with staged_output_path(path) as staged_path, open(staged_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2)
            else:
                with staged_output_path(path) as staged_path, open(staged_path, "w", encoding="utf-8") as f:
                    f.write(self._build_failure_report_text())
            self._log_msg(f"📁 Failure report exported: {path}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", f"Could not save failure report:\n{exc}")

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._preview_debounce.stop()
        self._stop_preview_loader()
        self._stop_folder_preview_monitor()
        self._stop_collect_thread()
        if self._batch_create_thread is not None:
            try:
                self._batch_create_thread.wait()
            except RuntimeError:
                pass
            self._batch_create_thread = None
            self._pending_batch_config = None
        self._cleanup_gif_temp_dir()
        if self._worker is not None:
            self._worker.stop()
            self._disconnect_worker_signals()
            try:
                self._worker.wait(200)
            except RuntimeError:
                pass
        super().closeEvent(event)

    _LOG_MAX_LINES = 2_000

    def _offer_delete_originals(self, source_files: list[str], success_count: int) -> None:
        """Ask the user whether to delete the original source files.

        Only called after a batch that produced separate output files (i.e. a
        filename suffix or a different output directory was configured).  The
        dialog makes the irreversible nature of the operation very clear.
        """
        n = len(source_files)
        if n == 0:
            return

        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Original Files?")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(
            f"Conversion finished with {success_count} file(s) converted successfully.\n\n"
            "Would you like to delete the original source file(s)?\n\n"
            "⚠  This cannot be undone."
        )
        detail_lines = [str(Path(p).resolve()) for p in source_files[:20]]
        if n > 20:
            detail_lines.append(f"… and {n - 20} more")
        msg.setDetailedText("Files that will be deleted:\n" + "\n".join(detail_lines))
        btn_delete = msg.addButton("🗑  Delete Originals", QMessageBox.ButtonRole.DestructiveRole)
        btn_keep = msg.addButton("Keep Originals", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(btn_keep)
        msg.setEscapeButton(btn_keep)
        msg.exec()

        if msg.clickedButton() is btn_delete:
            deleted = 0
            failed = 0
            for path in source_files:
                try:
                    os.remove(path)
                    deleted += 1
                except OSError:
                    failed += 1
            self._log_msg(
                f"─── Deleted {deleted} original file(s)"
                + (f", {failed} could not be deleted" if failed else "")
                + " ───"
            )

    def _log_msg(self, msg: str) -> None:
        """Append a message to the log with optional colour coding (item 36/37).

        Lines starting with ✔ or ✅ are shown in green.
        Lines starting with ✘ or ⚠ or 'Error' are shown in red/amber.
        Separator lines (─) are shown in a muted colour.
        Plain text is shown in the default text colour.
        """
        # Detect message type from first character(s) for colour coding.
        stripped = msg.strip()
        if stripped.startswith(("✔", "✅")):
            color = "#4caf50"   # green
        elif stripped.startswith(("✘", "⚠", "Error", "❌")):
            color = "#f44336" if stripped.startswith(("✘", "❌")) else "#ff9800"
        elif stripped.startswith("───"):
            color = "#888"     # muted separator
        elif stripped.startswith("📁") or stripped.startswith("Output"):
            color = "#64b5f6"  # info blue
        else:
            color = ""

        if color:
            # Escape HTML special characters and wrap in a coloured span.
            import html as _html
            escaped = _html.escape(msg)
            self._log.append(f'<span style="color:{color};">{escaped}</span>')
        else:
            self._log.append(msg)

        # Trim the log when it grows too large to prevent unbounded memory
        # use and UI lag when scrolling through thousands of lines.
        doc = self._log.document()
        if doc.blockCount() > self._LOG_MAX_LINES:
            cursor = self._log.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            cursor.movePosition(
                cursor.MoveOperation.Down,
                cursor.MoveMode.KeepAnchor,
                doc.blockCount() - self._LOG_MAX_LINES,
            )
            cursor.removeSelectedText()
        sb = self._log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _tick_spinner(self) -> None:
        """Advance the spinner animation on the run button by one frame."""
        frame = self._spinner_frames[self._spinner_idx % len(self._spinner_frames)]
        self._btn_run.setText(f"{frame}  Converting…")
        self._spinner_idx += 1

    # ------------------------------------------------------------------
    # Pop-out / dock-back helpers (item 15)
    # ------------------------------------------------------------------

    def _on_compare_popout(self) -> None:
        """Called when the ⤢ pop-out/undock button is clicked on the compare widget.

        Hides the embedded compare widget and surrounding info labels to free
        up space, shows a Redock button, and restores everything when the
        floating dialog is closed.
        """
        dlg = self._compare._popout_dialog
        if dlg is None:
            return

        # Hide just the compare widget and its companion labels; keep
        # preview_area (and the redock button inside it) visible.
        self._compare.setVisible(False)
        self._preview_lbl.setVisible(False)
        self._source_info_lbl.setVisible(False)
        self._output_info_lbl.setVisible(False)
        self._gif_speed_widget.setVisible(False)
        self._btn_dock_back.setVisible(True)

        # Collapse the preview section in the splitter to reclaim space.
        current = self._left_vsplit.sizes()
        if current and len(current) == 2:
            self._left_vsplit_normal_sizes = current[:]
            total = current[0] + current[1]
            dock_h = max(self._btn_dock_back.minimumSizeHint().height(), 38)
            self._left_vsplit.setSizes([total - dock_h, dock_h])

        dlg.finished.connect(self._on_compare_docked_back)

        # Add a "⇙  Redock" button inside the floating
        # dialog so the user can redock from the dialog itself (item 15).
        row_w = QWidget(dlg)
        row_w.setObjectName("dlgDockRow")
        row = QHBoxLayout(row_w)
        row.setContentsMargins(4, 2, 4, 2)
        row.addStretch(1)
        btn_dock = QPushButton("⇙  Redock", row_w)
        btn_dock.setObjectName("popoutBtn")
        btn_dock.setProperty("previewOverlay", True)
        btn_dock.setAccessibleName("Redock preview")
        btn_dock.setToolTip(
            "Close this floating window and redock the preview back into the main panel."
        )
        btn_dock.clicked.connect(self._on_dock_back_clicked)
        row.addWidget(btn_dock)
        # Insert the redock row at the top of the dialog layout.
        if dlg.layout() is not None:
            dlg.layout().insertWidget(0, row_w)

        # Hide the pop-out button inside the dialog's compare widget to
        # prevent infinite pop-outs.
        for child in dlg.findChildren(type(self._compare)):
            child.hide_popout_button()
            break

    def _on_compare_docked_back(self) -> None:
        """Restore the embedded preview area after the floating dialog closes."""
        self._compare.setVisible(True)
        self._preview_lbl.setVisible(True)
        self._source_info_lbl.setVisible(True)
        self._output_info_lbl.setVisible(True)
        self._gif_speed_widget.setVisible(self._before_is_animated)
        self._btn_dock_back.setVisible(False)
        if hasattr(self, "_left_vsplit_normal_sizes"):
            self._left_vsplit.setSizes(self._left_vsplit_normal_sizes)

    def _on_dock_back_clicked(self) -> None:
        """Close the floating pop-out dialog and dock the preview back."""
        dlg = self._compare._popout_dialog
        if dlg is not None:
            dlg.close()
        else:
            self._on_compare_docked_back()
