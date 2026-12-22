"""
Alpha & RGBA Adjuster tab widget.
"""
import datetime
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QSpinBox, QCheckBox, QFileDialog, QColorDialog,
    QProgressBar, QGroupBox, QScrollArea,
    QGridLayout, QLineEdit, QSplitter,
    QMessageBox, QTextEdit, QMenu,
    QAbstractSpinBox, QApplication, QBoxLayout, QSizePolicy, QComboBox,
    QStackedWidget, QToolButton,
)

from ..core.presets import PresetManager
from ..core.alpha_processor import collect_files, SUPPORTED_READ, _has_wand
from ..core.worker import AlphaWorker
from .drop_list import DropFileList
from .preview_pane import BeforeAfterWidget
from ..core.file_converter import svg_input_available


def _alpha_capability_summary() -> str:
    svg_ready = svg_input_available()
    parts = [
        "Ready: raster alpha/RGBA processing and preview tools are available.",
    ]
    if svg_ready:
        parts.append("SVG inputs ready (bundled QtSvg or an available renderer).")
    else:
        parts.append("SVG inputs unavailable: SVG renderer runtime missing.")
    if _has_wand():
        parts.append("Complex DDS helpers ready.")
    else:
        parts.append("Complex DDS helpers limited without ImageMagick/wand.")
    return " ".join(parts)


def _alpha_capability_has_limits() -> bool:
    return not svg_input_available() or not _has_wand()


def _alpha_capability_details() -> str:
    lines = [
        _alpha_capability_summary(),
        "",
        "Optional alpha-path dependencies:",
        "• SVG input: "
        + ("ready" if svg_input_available() else "limited (SVG renderer runtime missing)"),
        "• ImageMagick/wand: "
        + ("ready" if _has_wand() else "limited (complex DDS inspection / compressed DDS helpers unavailable)"),
    ]
    return "\n".join(lines)


def _alpha_next_step_text(has_files: bool, preview_path: str, helper_text: str) -> str:
    if not has_files:
        return "Next step: add image files to preview or process, then choose a preset or manual adjustments."
    if preview_path:
        if "atlas" in helper_text.lower() or "heat-map" in helper_text.lower():
            return "Next step: review the preview helpers, fine-tune the adjustments, then process the batch or send zones to Alpha Painter."
        return "Next step: review the before/after preview, fine-tune the adjustments, then process the batch when ready."
    return "Next step: select a queued image to inspect the preview, then adjust settings or run the batch."


# ---------------------------------------------------------------------------
# Background worker: load + process one image for the comparison pane
# ---------------------------------------------------------------------------

class _AlphaPreviewLoader(QThread):
    """
    Load a single image, apply the current preset/manual settings,
    and emit both the original and processed images as QImages,
    plus numeric alpha statistics (min, max, mean) for each.
    """
    preview_ready = pyqtSignal(QImage, QImage)   # (before, after)
    stats_ready = pyqtSignal(dict, dict)          # (before_stats, after_stats)
    failed = pyqtSignal(str)

    def __init__(self, path: str, preset=None, manual_params: dict | None = None):
        super().__init__()
        self._path = path
        self._preset = preset
        self._manual = manual_params
        self._abort = False

    def stop(self) -> None:
        """Request that the thread abandon work as soon as it can check."""
        self._abort = True

    @staticmethod
    def _alpha_stats(img) -> dict:
        """Return alpha summary and per-value pixel counts for a PIL image."""
        import numpy as np
        img_rgba = img.convert("RGBA") if img.mode != "RGBA" else img
        try:
            arr = np.array(img_rgba, dtype=np.uint8)
            alpha = arr[:, :, 3]
            total_pixels = alpha.size
            nonzero = int(np.count_nonzero(alpha))
            histogram = np.bincount(alpha.ravel(), minlength=256)
            transparent = int(histogram[0])
            opaque = int(histogram[255])
            partial = total_pixels - transparent - opaque
            return {
                "min": int(alpha.min()),
                "max": int(alpha.max()),
                "mean": float(alpha.mean()),
                "percent_nonzero": round(nonzero / max(total_pixels, 1) * 100, 1),
                "histogram": histogram.tolist(),
                "transparent_count": transparent,
                "transparent_percent": round(transparent / max(total_pixels, 1) * 100, 1),
                "partial_count": partial,
                "partial_percent": round(partial / max(total_pixels, 1) * 100, 1),
                "opaque_count": opaque,
                "opaque_percent": round(opaque / max(total_pixels, 1) * 100, 1),
            }
        finally:
            if img_rgba is not img:
                img_rgba.close()

    def run(self):
        try:
            from ..core.alpha_processor import (
                load_image,
                apply_alpha_preset,
                apply_manual_alpha,
                apply_rgba_adjust,
            )
            from .preview_pane import _pil_to_qimage
            from ..core.file_converter import _is_compressed_svg, SVGZ_PREVIEW_PIXEL_LIMIT

            if _is_compressed_svg(self._path):
                orig = load_image(self._path, pixel_limit=SVGZ_PREVIEW_PIXEL_LIMIT)
            else:
                orig = load_image(self._path)  # always RGBA PIL image
            processed = None
            try:
                # If the user has already moved to a different file, bail out now
                # before spending CPU on the expensive numpy processing step.
                if self._abort:
                    return

                before_qi = _pil_to_qimage(orig)
                before_stats = self._alpha_stats(orig)

                if self._preset is not None:
                    processed = apply_alpha_preset(orig, self._preset)
                elif self._manual is not None:
                    processed = apply_manual_alpha(
                        orig,
                        threshold=self._manual.get("threshold", 0),
                        invert=self._manual.get("invert", False),
                        clamp_min=self._manual.get("clamp_min", 0),
                        clamp_max=self._manual.get("clamp_max", 255),
                        binary_cut=self._manual.get("binary_cut", False),
                    )
                else:
                    processed = orig

                # Apply optional RGBA channel adjustments
                rgb = self._manual.get("rgb") if self._manual else None
                if rgb and (rgb.get("r") or rgb.get("g") or rgb.get("b") or rgb.get("a")):
                    _tmp = apply_rgba_adjust(
                        processed,
                        red_delta=rgb.get("r", 0),
                        green_delta=rgb.get("g", 0),
                        blue_delta=rgb.get("b", 0),
                        alpha_delta=rgb.get("a", 0),
                    )
                    if processed is not orig:
                        processed.close()
                    processed = _tmp

                after_qi = _pil_to_qimage(processed)
                after_stats = self._alpha_stats(processed)
                try:
                    self.preview_ready.emit(before_qi, after_qi)
                    self.stats_ready.emit(before_stats, after_stats)
                except RuntimeError:
                    return  # receiver destroyed; abort
            finally:
                orig.close()
                if processed is not None and processed is not orig:
                    processed.close()
        except Exception:
            import traceback
            try:
                self.failed.emit(traceback.format_exc())
            except RuntimeError:
                pass  # receiver destroyed; nothing to do



# ---------------------------------------------------------------------------
# Background worker: expand directories to file lists without blocking the UI
# ---------------------------------------------------------------------------

class _FileCollectThread(QThread):
    """Walk directories in a background thread, emitting batches of found paths.

    Use this whenever the incoming paths might include large directories that
    would block the Qt event loop if scanned synchronously.  The caller should
    connect ``files_found`` to process batches of paths as they arrive, and
    ``finished`` (inherited from QThread) to perform final clean-up.
    """

    #: Emitted with a list of newly discovered file paths every CHUNK files.
    files_found = pyqtSignal(list)
    #: Total number of files found (emitted once on completion).
    scan_done = pyqtSignal(int)
    scan_failed = pyqtSignal(str)

    _CHUNK = 500  # emit a signal every N files so the UI can add them progressively
    _live_threads: set = set()

    def __init__(self, paths: list[str], extensions: set, recursive: bool):
        super().__init__()
        self._paths = paths
        self._extensions = extensions
        self._recursive = recursive
        self._stop = False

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
        """Request early termination (e.g. when the user adds another batch)."""
        self._stop = True

    def run(self) -> None:
        try:
            self._scan()
        except Exception as exc:
            logger.exception("Folder scan failed")
            try:
                self.scan_failed.emit(str(exc).strip() or "Folder scan failed.")
            except RuntimeError:
                pass

    def _scan(self) -> None:
        buffer: list[str] = []
        total = 0
        for p in self._paths:
            if self._stop:
                break
            p = os.path.normpath(p)
            if os.path.isfile(p):
                if Path(p).suffix.lower() in self._extensions:
                    buffer.append(p)
                    total += 1
                    if len(buffer) >= self._CHUNK:
                        try:
                            self.files_found.emit(list(buffer))
                        except RuntimeError:
                            return
                        buffer.clear()
            elif os.path.isdir(p):
                if self._recursive:
                    for root, _, files in os.walk(p):
                        if self._stop:
                            break
                        for f in files:
                            if self._stop:
                                break
                            if Path(f).suffix.lower() in self._extensions:
                                buffer.append(os.path.join(root, f))
                                total += 1
                                if len(buffer) >= self._CHUNK:
                                    try:
                                        self.files_found.emit(list(buffer))
                                    except RuntimeError:
                                        return
                                    buffer.clear()
                else:
                    for f in os.listdir(p):
                        if self._stop:
                            break
                        fp = os.path.join(p, f)
                        if os.path.isfile(fp) and Path(f).suffix.lower() in self._extensions:
                            buffer.append(fp)
                            total += 1
                            if len(buffer) >= self._CHUNK:
                                try:
                                    self.files_found.emit(list(buffer))
                                except RuntimeError:
                                    return
                                buffer.clear()
        if buffer and not self._stop:
            try:
                self.files_found.emit(buffer)
            except RuntimeError:
                return
        try:
            self.scan_done.emit(total)
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------
# Main tab widget
# ---------------------------------------------------------------------------

class AlphaFixerTab(QWidget):
    """Tab widget for batch alpha-channel processing."""

    # Maximum number of paths passed to ROM detection (keeps scan fast for
    # very large file imports — the first few paths usually have enough
    # context to identify the console).
    _ROM_SCAN_LIMIT = 50

    # Emitted after every successful batch: carries the count of files processed.
    # MainWindow connects this to check for processing-based theme unlocks.
    processing_done = pyqtSignal(int)
    # Emitted when a batch finishes with at least one error (carries error count).
    processing_error = pyqtSignal(int)
    # Emitted when a batch starts (before the worker thread is launched).
    processing_started = pyqtSignal()
    # Emitted the very first time a batch completes successfully.
    # MainWindow uses this to trigger the 'first alpha fix' theme unlock.
    first_alpha_fix = pyqtSignal()
    # Emitted whenever at least one file is added to the queue.
    files_added = pyqtSignal()
    # Emitted whenever files are removed from the queue.
    files_removed = pyqtSignal()
    # Emitted when the entire file queue is cleared at once.
    list_cleared = pyqtSignal()
    # Emitted when files are first dragged over the drop zone.
    drag_entered = pyqtSignal()
    preview_refreshed = pyqtSignal()
    # Emitted when the user right-clicks the alpha-vis preview and chooses to
    # share detected zone masks with the Selective Alpha tool.
    # Carries a list of (alpha_value: int, bool_mask: np.ndarray) tuples.
    zone_masks_shared = pyqtSignal(list)
    # Emitted when the output directory is changed (browse or typed).
    # Carries the new path string (empty string = same as source).
    output_dir_changed = pyqtSignal(str)
    status_notice = pyqtSignal(str, int)
    queue_status_changed = pyqtSignal(str)
    SHORTCUT_DEFS = (
        ("alpha_run", "F5", "Start processing batch", "Alpha & RGBA"),
        ("alpha_stop", "Escape", "Stop the current operation", "Alpha & RGBA"),
        ("alpha_add_files", "Ctrl+O", "Add image files to the queue", "Alpha & RGBA"),
        ("alpha_add_folder", "Ctrl+Shift+O", "Add a folder to the queue", "Alpha & RGBA"),
    )

    def __init__(self, preset_manager: PresetManager, settings_manager, parent=None):
        super().__init__(parent)
        self._presets = preset_manager
        self._settings = settings_manager
        self._worker = None
        # Background file-collection thread (avoids UI freeze on large folders)
        self._collect_thread: _FileCollectThread | None = None
        self._last_thumb_pause_count = 0
        # ETA tracking for large batch runs
        self._batch_start_time: float = 0.0
        self._batch_total: int = 0
        self._stop_requested = False
        self._batch_outputs: dict[str, str] = {}
        # Compare preview state
        self._preview_path: str | None = None
        self._preview_loader: _AlphaPreviewLoader | None = None
        self._preview_request_id = 0
        self._retired_preview_loaders: set[_AlphaPreviewLoader] = set()
        # Debounce timer so rapid fine-tune slider changes don't flood with threads
        self._preview_debounce = QTimer(self)
        self._preview_debounce.setSingleShot(True)
        self._preview_debounce.setInterval(150)  # ms -- wait for user to settle
        self._preview_debounce.timeout.connect(self._update_compare)
        self._rom_detection_paths: list[str] = []
        self._rom_detection_timer = QTimer(self)
        self._rom_detection_timer.setSingleShot(True)
        self._rom_detection_timer.setInterval(200)
        self._rom_detection_timer.timeout.connect(self._flush_rom_detection)
        # Spinner timer: animates the run button text while processing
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
        self._content_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._content_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        outer_layout.addWidget(self._content_scroll)
        self._content = QWidget()
        self._content_scroll.setWidget(self._content)
        main_layout = QVBoxLayout(self._content)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # Header – uses the default-theme label; updated to the active theme via update_theme()
        from .theme_engine import get_theme_tab_labels
        _default_labels = get_theme_tab_labels("Panda Dark")
        hdr = QLabel(_default_labels[0])
        hdr.setObjectName("header")
        self._hdr = hdr
        main_layout.addWidget(hdr)

        self._capability_lbl = QLabel(_alpha_capability_summary())
        self._capability_lbl.setWordWrap(True)
        self._capability_lbl.setProperty(
            "capabilityState", "limited" if _alpha_capability_has_limits() else "ready"
        )
        self._capability_lbl.setToolTip(_alpha_capability_details())
        self._capability_lbl.clear()
        self._capability_lbl.hide()
        main_layout.addWidget(self._capability_lbl)
        self._session_status_lbl = QLabel("")
        self._session_status_lbl.setWordWrap(True)
        self._session_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._session_status_lbl.setProperty("toolGuidance", True)
        self._session_status_lbl.hide()
        main_layout.addWidget(self._session_status_lbl)
        self._next_step_lbl = QLabel("", self._content)
        self._next_step_lbl.setWordWrap(True)
        self._next_step_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_step_lbl.setProperty("toolGuidance", True)
        self._next_step_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._next_step_lbl.setAccessibleName("Alpha Painter next step")
        self._next_step_lbl.setAccessibleDescription(
            "Short guided next step that explains what to do in the Alpha Painter."
        )
        self._next_step_lbl.hide()
        main_layout.addWidget(self._next_step_lbl)

        outer_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = outer_splitter
        outer_splitter.setChildrenCollapsible(False)

        # ==============================================================
        # Left panel: file list  +  before/after comparison
        # ==============================================================
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 4, 0)
        lv.setSpacing(5)

        lbl_files = QLabel("Input Files / Folders  (drag & drop supported)")
        lbl_files.setObjectName("section")
        self._lbl_files = lbl_files
        lv.addWidget(lbl_files)

        btn_row = QHBoxLayout()
        self._btn_add_files = QPushButton("Add Files")
        self._btn_add_folder = QPushButton("Add Folder")
        self._btn_clear = QPushButton("Clear")
        btn_row.addWidget(self._btn_add_files)
        btn_row.addWidget(self._btn_add_folder)
        btn_row.addWidget(self._btn_clear)
        lv.addLayout(btn_row)

        self._recursive_check = QCheckBox("Include subfolders")
        self._recursive_check.setChecked(
            self._settings.get("batch_recursive", True)
        )
        lv.addWidget(self._recursive_check)

        # Output section – placed here (near input) so it's obvious where
        # processed files will land without hunting to the far right panel.
        grp_out = QGroupBox("Output")
        self._grp_out = grp_out
        go_layout = QGridLayout(grp_out)
        go_layout.setContentsMargins(8, 12, 8, 10)
        go_layout.setColumnStretch(0, 0)
        go_layout.setColumnStretch(1, 1)
        go_layout.setHorizontalSpacing(12)
        go_layout.setVerticalSpacing(10)
        # Explicit row minimum heights prevent the nested QHBoxLayout in row 0
        # from causing the two rows to visually overlap on some platforms.
        # 40 px gives comfortable clearance for 28 px widgets plus any
        # platform-default margins the nested QHBoxLayout may add.
        go_layout.setRowMinimumHeight(0, 40)
        go_layout.setRowMinimumHeight(1, 40)

        lbl_out_folder = QLabel("Output folder:")
        lbl_out_folder.setMinimumHeight(24)
        go_layout.addWidget(lbl_out_folder, 0, 0)
        self._out_dir_edit = QLineEdit()
        lbl_out_folder.setBuddy(self._out_dir_edit)
        self._out_dir_edit.setPlaceholderText("Same as source (default)")
        self._out_dir_edit.setMinimumHeight(28)
        self._btn_out_dir = QPushButton("Browse…")
        self._btn_out_dir.setMinimumHeight(28)
        self._btn_out_dir.setMinimumWidth(80)
        go_layout.addWidget(self._out_dir_edit, 0, 1)
        go_layout.addWidget(self._btn_out_dir, 0, 2)

        lbl_suffix = QLabel("Filename suffix:")
        lbl_suffix.setMinimumHeight(24)
        go_layout.addWidget(lbl_suffix, 1, 0)
        self._suffix_edit = QLineEdit()
        lbl_suffix.setBuddy(self._suffix_edit)
        self._suffix_edit.setPlaceholderText("e.g. _fixed  (blank = overwrite source)")
        self._suffix_edit.setMinimumHeight(28)
        saved_suffix = self._settings.get("output_suffix", "")
        if saved_suffix:
            self._suffix_edit.setText(saved_suffix)
        go_layout.addWidget(self._suffix_edit, 1, 1)

        # ---- File list area (inside the scrollable controls panel) ----
        list_area = QWidget()
        la_layout = QVBoxLayout(list_area)
        la_layout.setContentsMargins(0, 0, 0, 0)
        la_layout.setSpacing(4)

        self._file_list = DropFileList()
        self._file_list.setMinimumHeight(180)
        self._file_list.setToolTip(
            "Files queued for processing.\n"
            "• Drag files/folders here from Explorer/Finder\n"
            "• Delete key or right-click → Remove Selected\n"
            "• Right-click → Thumbnails to toggle image previews"
        )
        la_layout.addWidget(self._file_list, 1)

        self._file_count_lbl = QLabel("0 files  |  F5 to process  |  Esc to stop")
        self._file_count_lbl.setObjectName("subheader")
        la_layout.addWidget(self._file_count_lbl)

        # ROM / game folder detection banner (hidden when no game is detected)
        self._rom_banner = QLabel()
        self._rom_banner.setObjectName("rom_banner")
        self._rom_banner.setWordWrap(True)
        self._rom_banner.setAccessibleName("Game folder detection banner")
        self._rom_banner.setAccessibleDescription(
            "Shows the detected console, disc ID, title guess, and optional cover art for game folders."
        )
        self._rom_banner.hide()
        la_layout.addWidget(self._rom_banner)

        lv.addWidget(list_area, 1)
        lv.addWidget(grp_out)

        # Keep separate controls/preview sizing on wide windows; compact mode
        # expands the controls viewport and scrolls the entire tab vertically.
        left_scroll = QScrollArea()
        left_scroll.setWidget(left)
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        left_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._left_scroll = left_scroll

        # ---- Before/after compare panel ----
        compare_area = QWidget()
        self._compare_area = compare_area   # kept for show/hide when popping out
        ca_layout = QVBoxLayout(compare_area)
        ca_layout.setContentsMargins(0, 0, 0, 0)
        ca_layout.setSpacing(2)

        compare_lbl = QLabel("Before / After Comparison  ◀▶ drag to compare")
        compare_lbl.setObjectName("section")
        compare_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._compare_lbl = compare_lbl
        ca_layout.addWidget(compare_lbl)

        # Alpha visualization toggle – off by default, does not affect processing
        self._alpha_vis_check = QCheckBox("🎨  Highlight Alpha Values")
        self._alpha_vis_check.setChecked(False)
        self._alpha_vis_check.setToolTip(
            "Overlay a false-colour heat-map on the alpha channel in both preview images.\n"
            "Red = fully transparent (α 0), Yellow = semi-transparent (α 128),\n"
            "Green = fully opaque (α 255).\n"
            "The heat-map is opaque so transparent pixels remain visible.\n"
            "This is purely a visual aid — it does NOT change how files are processed."
        )
        ca_layout.addWidget(self._alpha_vis_check)
        # Atlas detection toggle (item 11)
        self._atlas_detect_check = QCheckBox("🗺  Detect Atlas")
        self._atlas_detect_check.setChecked(False)
        self._atlas_detect_check.setToolTip(
            "Detect sprite atlas cells in the preview image.\n"
            "Draws colored bounding boxes around each detected sprite region.\n"
            "Works by finding mostly transparent seam rows/columns that\n"
            "separate individual sprites in a texture atlas/sprite sheet.\n"
            "Works with or independently of 'Highlight Alpha Values'."
        )
        ca_layout.addWidget(self._atlas_detect_check)
        self._atlas_opaque_check = QCheckBox("Opaque atlas fallback")
        self._atlas_opaque_check.setToolTip(
            "Experimental fallback for opaque sheets: detects solid-color gutters "
            "or strong, aligned color boundaries. Best for regular grids; it may "
            "miss irregular or touching sprites and does not change file output."
        )
        self._atlas_opaque_check.setAccessibleName("Try opaque atlas grid detection")
        ca_layout.addWidget(self._atlas_opaque_check)
        preview_hint = QLabel(
            "Preview helpers only change the viewer, not the processed file."
        )
        self._preview_hint_lbl = preview_hint
        preview_hint.setProperty("toolGuidance", True)
        preview_hint.setWordWrap(True)
        ca_layout.addWidget(preview_hint)
        self._preview_helper_lbl = QLabel("Preview helpers idle.")
        self._preview_helper_lbl.setObjectName("alphaPreviewHelperStatus")
        self._preview_helper_lbl.setProperty("toolGuidance", True)
        self._preview_helper_lbl.setWordWrap(True)
        ca_layout.addWidget(self._preview_helper_lbl)
        self._atlas_evidence_lbl = QLabel()
        self._atlas_evidence_lbl.setObjectName("atlasDetectionEvidence")
        self._atlas_evidence_lbl.setAccessibleName("Automatic atlas detection evidence")
        self._atlas_evidence_lbl.setProperty("toolGuidance", True)
        self._atlas_evidence_lbl.setWordWrap(True)
        self._atlas_evidence_lbl.hide()
        ca_layout.addWidget(self._atlas_evidence_lbl)
        self._atlas_edit_toggle = QToolButton()
        self._atlas_edit_toggle.setText("Atlas section editing")
        self._atlas_edit_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._atlas_edit_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self._atlas_edit_toggle.setCheckable(True)
        self._atlas_edit_toggle.setAccessibleName(
            "Atlas section editing controls"
        )
        self._atlas_edit_toggle.setAccessibleDescription(
            "Collapsed. Activate to show controls for adding and editing atlas sections."
        )
        self._atlas_edit_toggle.setToolTip(
            "Show controls for adding, moving, resizing, splitting, duplicating, removing, and rescanning atlas sections."
        )
        ca_layout.addWidget(self._atlas_edit_toggle)
        self._atlas_manual_widget = QWidget()
        atlas_edit_layout = QGridLayout(self._atlas_manual_widget)
        atlas_edit_layout.setContentsMargins(0, 0, 0, 0)
        atlas_edit_layout.setHorizontalSpacing(4)
        atlas_edit_layout.setVerticalSpacing(3)
        self._atlas_edit_layout = atlas_edit_layout
        self._atlas_cell_combo = QComboBox()
        self._atlas_cell_combo.setAccessibleName("Atlas rectangle")
        self._atlas_cell_combo.setToolTip(
            "Select an automatic or manual atlas rectangle to move, resize, split, duplicate, or remove."
        )
        self._atlas_cell_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._atlas_cell_combo.setMinimumContentsLength(8)
        self._atlas_manual_label = QLabel("Atlas rectangle:")
        atlas_edit_layout.addWidget(self._atlas_manual_label, 0, 0)
        atlas_edit_layout.addWidget(self._atlas_cell_combo, 0, 1, 1, 2)
        self._atlas_cell_spins = {}
        self._atlas_field_widgets = {}
        for column, key, label in ((0, "x", "X"), (1, "y", "Y"),
                                   (0, "width", "W"), (1, "height", "H")):
            row = 1 if key in ("x", "y") else 2
            spin = QSpinBox()
            spin.setRange(0, 100000)
            spin.setKeyboardTracking(False)
            spin.setAccessibleName({
                "x": "Atlas cell left position",
                "y": "Atlas cell top position",
                "width": "Atlas cell width",
                "height": "Atlas cell height",
            }[key])
            spin.setToolTip({
                "x": "Horizontal pixel coordinate from the image's left edge.",
                "y": "Vertical pixel coordinate from the image's top edge.",
                "width": "Cell width in image pixels; minimum 1.",
                "height": "Cell height in image pixels; minimum 1.",
            }[key])
            if key in ("width", "height"):
                spin.setMinimum(1)
            self._atlas_cell_spins[key] = spin
            field = QWidget(self._atlas_manual_widget)
            field_layout = QHBoxLayout(field)
            field_layout.setContentsMargins(0, 0, 0, 0)
            field_layout.setSpacing(3)
            field_layout.addWidget(QLabel(label + ":"))
            field_layout.addWidget(spin, 1)
            self._atlas_field_widgets[key] = field
            atlas_edit_layout.addWidget(field, row, column)
        self._btn_atlas_add = QPushButton("Add cell")
        self._btn_atlas_update = QPushButton("Update selected")
        self._btn_atlas_split_vertical = QPushButton("Split vertically")
        self._btn_atlas_split_horizontal = QPushButton("Split horizontally")
        self._btn_atlas_duplicate = QPushButton("Duplicate selected")
        for button in (self._btn_atlas_split_vertical, self._btn_atlas_split_horizontal,
                       self._btn_atlas_duplicate):
            button.setEnabled(False)
        self._btn_atlas_remove = QPushButton("Remove selected")
        self._btn_atlas_clear = QPushButton("Clear manual")
        self._btn_atlas_rescan = QPushButton("Rescan automatic")
        self._btn_atlas_restore = QPushButton("Restore removed")
        self._atlas_tuning_widget = QWidget(self._atlas_manual_widget)
        tuning_layout = QVBoxLayout(self._atlas_tuning_widget)
        tuning_layout.setContentsMargins(0, 0, 0, 0)
        tuning_layout.setSpacing(3)
        tuning_hint = QLabel(
            "Scan settings are session-only. Adjust, then rescan automatic. "
            "Detected cells are estimates; seam tolerance is not a confidence probability. "
            "File output is unchanged."
        )
        tuning_hint.setWordWrap(True)
        tuning_layout.addWidget(tuning_hint)
        for attr, label_text, minimum, maximum, default, suffix, tip in (
            ("_atlas_threshold_spin", "Alpha threshold:", 0, 255, 12, "",
             "Pixels with alpha at or below this value count as transparent for seam detection."),
            ("_atlas_tolerance_spin", "Seam tolerance (%):", 1, 100, 98, "%",
             "Minimum percentage of pixels in a row or column at or below the alpha "
             "threshold for that line to count as a transparent seam. This is not a confidence probability."),
            ("_atlas_min_size_spin", "Minimum cell size (pixels):", 1, 8192, 4, "",
             "Minimum width and minimum height in pixels for an automatic cell, including the opaque fallback."),
        ):
            label = QLabel(label_text)
            spin = QSpinBox()
            spin.setRange(minimum, maximum)
            spin.setValue(default)
            spin.setSuffix(suffix)
            spin.setKeyboardTracking(False)
            spin.setAccessibleName(label_text.rstrip(":"))
            spin.setAccessibleDescription(tip + " Adjust, then rescan automatic.")
            spin.setToolTip(tip)
            label.setBuddy(spin)
            tuning_layout.addWidget(label)
            tuning_layout.addWidget(spin)
            setattr(self, attr, spin)
        for button, name, tip in (
            (self._btn_atlas_add, "Add manual atlas cell",
             "Create a cell using the X, Y, width, and height pixel values."),
            (self._btn_atlas_update, "Resize or move selected atlas rectangle",
             "Apply the X, Y, width, and height values to the selected automatic or manual rectangle."),
            (self._btn_atlas_split_vertical, "Split selected atlas rectangle vertically",
             "Split the selected rectangle left/right using its saved geometry. "
             "Uncommitted field changes must first be applied with Update selected. "
             "The right half gets any extra pixel; width must be at least 2."),
            (self._btn_atlas_split_horizontal, "Split selected atlas rectangle horizontally",
             "Split the selected rectangle top/bottom using its saved geometry. "
             "Uncommitted field changes must first be applied with Update selected. "
             "The bottom half gets any extra pixel; height must be at least 2."),
            (self._btn_atlas_duplicate, "Duplicate selected atlas rectangle",
             "Copy the saved geometry into a manual rectangle, shifted by its width right "
             "then left, or its height down then up, using the first position within the image. "
             "If none fits, the copy exactly overlaps the source. Placement does not avoid "
             "other rectangles, so it may overlap them. Adjust the copy with Update selected. "
             "Uncommitted field changes must first be applied with Update selected. Preview only."),
            (self._btn_atlas_remove, "Remove selected atlas rectangle",
             "Remove only the selected rectangle. Automatic removals are remembered for this image."),
            (self._btn_atlas_clear, "Clear manual atlas cells",
             "Remove all manual cells for this image. Automatic removals, including split sources, remain suppressed."),
            (self._btn_atlas_rescan, "Rescan atlas automatically",
             "Replace automatic results with a fresh scan. Matching automatic edits/removals and all manual cells are retained."),
            (self._btn_atlas_restore, "Restore removed atlas detections",
             "Rescan and restore matching removed automatic rectangles, including split sources. "
             "Unmatched removals remain suppressed until a later matching restore. "
             "Manual cells, including split halves, remain and may overlap restored rectangles; "
             "edits to a removed source are not restored."),
        ):
            button.setAccessibleName(name)
            button.setToolTip(tip)
            button.setAccessibleDescription(tip)
        atlas_edit_layout.addWidget(self._btn_atlas_add, 3, 0)
        atlas_edit_layout.addWidget(self._btn_atlas_update, 3, 1)
        atlas_edit_layout.addWidget(self._btn_atlas_split_vertical, 4, 0)
        atlas_edit_layout.addWidget(self._btn_atlas_split_horizontal, 4, 1)
        atlas_edit_layout.addWidget(self._btn_atlas_duplicate, 5, 0, 1, 2)
        atlas_edit_layout.addWidget(self._btn_atlas_remove, 6, 0)
        atlas_edit_layout.addWidget(self._btn_atlas_clear, 6, 1)
        atlas_edit_layout.addWidget(self._btn_atlas_rescan, 7, 0, 1, 2)
        atlas_edit_layout.addWidget(self._btn_atlas_restore, 8, 0, 1, 2)
        atlas_edit_layout.addWidget(self._atlas_tuning_widget, 9, 0, 1, 2)
        ca_layout.addWidget(self._atlas_manual_widget)
        self._atlas_manual_widget.hide()
        self._atlas_edit_toggle.toggled.connect(self._set_atlas_editor_expanded)

        # Automatic and manual cells are kept separately so rescans never
        # discard edits and ordinary preview refreshes can retain them.
        self._atlas_cells: list[tuple[int, int, int, int]] = []
        self._atlas_auto_cells: list[tuple[int, int, int, int]] = []
        self._atlas_auto_source_cells: list[tuple[int, int, int, int]] = []
        self._atlas_scan_detected_count = 0
        self._atlas_evidence_text = ""
        self._atlas_scan_settings = None
        self._atlas_manual_cells: list[tuple[int, int, int, int]] = []
        self._atlas_manual_by_path: dict[str, list[tuple[int, int, int, int]]] = {}
        self._atlas_auto_edits_by_path: dict[
            str, dict[tuple[int, int, int, int], tuple[int, int, int, int]]
        ] = {}
        self._atlas_auto_removed_by_path: dict[
            str, set[tuple[int, int, int, int]]
        ] = {}
        self._atlas_error = False

        # Row: [Before stats panel] [BeforeAfterWidget] [After stats panel]
        compare_row = QHBoxLayout()
        self._compare_row = compare_row
        compare_row.setContentsMargins(0, 0, 0, 0)
        compare_row.setSpacing(4)

        def _make_stats_panel() -> QLabel:
            """Return a small label used for alpha statistics."""
            lbl = QLabel()
            lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            # Use font metrics so the panel stays wide enough regardless of
            # system font size or DPI.  "Min: 255" is the widest typical text.
            from PyQt6.QtGui import QFontMetrics
            from PyQt6.QtWidgets import QApplication
            fm = QFontMetrics(QApplication.font())
            lbl.setMinimumWidth(fm.horizontalAdvance("Min: 255") + 8)
            lbl.setWordWrap(True)
            lbl.setObjectName("stats_panel")
            lbl.setContentsMargins(2, 4, 2, 4)
            return lbl

        self._before_stats_lbl = _make_stats_panel()
        self._after_stats_lbl = _make_stats_panel()

        self._compare = BeforeAfterWidget()
        self._compare.setMinimumHeight(180)
        # Right-click on the compare preview lets users export detected alpha
        # zones directly to the Selective Alpha tool (cross-tool clipboard).
        self._compare.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._compare.customContextMenuRequested.connect(self._on_compare_context_menu)

        compare_row.addWidget(self._before_stats_lbl, 0)
        compare_row.addWidget(self._compare, 1)
        compare_row.addWidget(self._after_stats_lbl, 0)
        ca_layout.addLayout(compare_row, 1)

        # "Redock" button shown when the compare panel is popped out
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
        ca_layout.addWidget(self._btn_dock_back)

        # Left column: controls/file-list above the independent compare panel.
        left_vsplit = QSplitter(Qt.Orientation.Vertical)
        left_vsplit.setChildrenCollapsible(False)
        left_vsplit.addWidget(left_scroll)
        left_vsplit.addWidget(compare_area)
        left_vsplit.setSizes([420, 380])
        self._left_vsplit = left_vsplit          # saved so pop-out can resize it
        self._left_vsplit_normal_sizes: list[int] = [420, 380]
        outer_splitter.addWidget(left_vsplit)

        # ==============================================================
        # Right panel: run controls + alpha settings
        # ==============================================================
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 0, 0, 0)
        rv.setSpacing(10)

        # Run controls – at the very top so the Process button is always
        # immediately visible when the tab is opened.
        run_heading = QLabel("Process batch")
        run_heading.setObjectName("section")
        rv.addWidget(run_heading)
        run_row = QHBoxLayout()
        self._btn_run = QPushButton("▶  Process  [F5]")
        self._btn_run.setObjectName("accent")
        self._btn_run.setMinimumHeight(40)
        self._btn_run.setAccessibleName("Process queued files")
        self._btn_run.setAccessibleDescription(
            "Start processing the queued files with the selected alpha settings."
        )
        self._btn_stop = QPushButton("■  Stop  [Esc]")
        self._btn_stop.setEnabled(False)
        self._btn_stop.setAccessibleName("Stop processing")
        self._btn_stop.setAccessibleDescription("Stop the current alpha processing batch.")
        run_row.addWidget(self._btn_run, 1)
        run_row.addWidget(self._btn_stop)
        rv.addLayout(run_row)

        self._progress = QProgressBar()
        self._progress.setTextVisible(True)
        self._progress.setRange(0, 100)
        rv.addWidget(self._progress)

        self._status_lbl = QLabel("Ready.")
        self._status_lbl.setObjectName("subheader")
        rv.addWidget(self._status_lbl)

        # Undo Last Batch button — hidden until a successful in-place batch (item 10)
        self._btn_undo_batch = QPushButton("↩  Undo Last Batch")
        self._btn_undo_batch.setStyleSheet(
            "QPushButton { background: #7a4800; color: #ffe0a0; border: 1px solid #ff9800; "
            "border-radius: 4px; padding: 4px 8px; }"
            "QPushButton:hover { background: #a05800; }"
            "QPushButton:pressed { background: #5a3000; }"
        )
        self._btn_undo_batch.setMinimumHeight(30)
        self._btn_undo_batch.setToolTip(
            "Restore the original files from the last batch that was processed in-place.\n"
            "The backup is kept until the next batch replaces it."
        )
        self._btn_undo_batch.setAccessibleName("Undo last batch")
        self._btn_undo_batch.setAccessibleDescription(self._btn_undo_batch.toolTip())
        self._btn_undo_batch.setVisible(False)
        self._btn_undo_batch.clicked.connect(self._on_undo_batch)
        rv.addWidget(self._btn_undo_batch)
        # Track backup manifest: list of (original_path, backup_path) tuples
        self._last_backup_pairs: list[tuple[str, str]] = []
        self._last_backup_dir: str = ""

        # Alpha channel settings section
        grp_tune = QGroupBox("Alpha Channel Settings")
        self._grp_tune = grp_tune
        gt_layout = QGridLayout(grp_tune)
        gt_layout.setContentsMargins(8, 12, 8, 10)
        gt_layout.setColumnStretch(0, 0)
        gt_layout.setColumnStretch(1, 1)
        gt_layout.setHorizontalSpacing(12)
        gt_layout.setVerticalSpacing(8)

        # Brief hint so users immediately understand the workflow.
        range_help = (
            "ℹ  Normalize the alpha channel to a new range.  "
            "The image's darkest pixel maps to Min, the brightest maps to Max — "
            "all others scale proportionally in between.  "
            "For images where every pixel shares the same alpha value, the value is "
            "clamped: below Min → Min, above Max → Max, within [Min, Max] → unchanged.  "
            "Set Min = Max to force every pixel to exactly that value."
        )
        hint_lbl = QLabel(
            "Set the alpha range; Min = Max gives a fixed opacity."
        )
        hint_lbl.setToolTip(range_help)
        hint_lbl.setObjectName("subheader")
        hint_lbl.setWordWrap(True)
        hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        gt_layout.addWidget(hint_lbl, 0, 0, 1, 2)

        # ── Output range ─────────────────────────────────────────────────────────
        lbl_cmin = QLabel("Min alpha (0–255):")
        lbl_cmin.setMinimumHeight(24)
        gt_layout.addWidget(lbl_cmin, 1, 0)
        self._clamp_min_spin = QSpinBox()
        self._clamp_min_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._clamp_min_spin.setRange(0, 255)
        self._clamp_min_spin.setValue(0)
        self._clamp_min_spin.setMinimumHeight(26)
        self._clamp_min_spin.setToolTip(
            "Minimum alpha in the output.\n"
            "For images with a range of alpha values: the darkest pixel maps to this\n"
            "value and all others are stretched proportionally above it.\n"
            "For uniform-alpha images (every pixel already the same value): the single\n"
            "value is clamped — below-Min → Min, above-Max → Max, in-range → unchanged.\n"
            "0 = fully transparent minimum (most common).\n"
            "Set Min = Max to force every pixel to the same alpha value."
        )
        gt_layout.addWidget(self._clamp_min_spin, 1, 1)

        lbl_cmax = QLabel("Max alpha (0–255):")
        lbl_cmax.setMinimumHeight(24)
        gt_layout.addWidget(lbl_cmax, 2, 0)
        self._clamp_max_spin = QSpinBox()
        self._clamp_max_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._clamp_max_spin.setRange(0, 255)
        self._clamp_max_spin.setValue(255)
        self._clamp_max_spin.setMinimumHeight(26)
        self._clamp_max_spin.setToolTip(
            "Maximum alpha in the output.\n"
            "For images with a range of alpha values: the brightest pixel maps to this\n"
            "value and all others are stretched proportionally below it.\n"
            "For uniform-alpha images (every pixel already the same value): the single\n"
            "value is clamped — below-Min → Min, above-Max → Max, in-range → unchanged.\n"
            "Example: set Max to 128 to cap maximum alpha at 128 (PS2 native full opacity).\n"
            "Set Min = Max to force every pixel to the same alpha value."
        )
        gt_layout.addWidget(self._clamp_max_spin, 2, 1)

        lbl_alpha_profile = QLabel("Alpha profile:")
        lbl_alpha_profile.setMinimumHeight(24)
        self._alpha_profile_combo = QComboBox()
        self._alpha_profile_combo.addItem("Manual settings", None)
        for preset in self._presets.all_presets():
            self._alpha_profile_combo.addItem(preset.name, preset.name)
            self._alpha_profile_combo.setItemData(
                self._alpha_profile_combo.count() - 1,
                preset.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        self._alpha_profile_combo.setMinimumHeight(28)
        self._alpha_profile_combo.setMinimumWidth(0)
        self._alpha_profile_combo.setMinimumContentsLength(8)
        self._alpha_profile_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._alpha_profile_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        profile_help = (
            "Apply a documented built-in alpha operation to both preview and output. "
            "N64 binary alpha and PS2 0–128 profiles are included. PSP, PS1, and "
            "Bethesda pipelines vary by format/game; use a profile only when its "
            "description matches your target. Manual settings preserves direct control."
        )
        self._alpha_profile_combo.setToolTip(profile_help)
        self._alpha_profile_combo.setAccessibleName("Alpha processing profile")
        self._alpha_profile_combo.setAccessibleDescription(profile_help)
        lbl_alpha_profile.setBuddy(self._alpha_profile_combo)
        gt_layout.addWidget(lbl_alpha_profile, 3, 0)
        gt_layout.addWidget(self._alpha_profile_combo, 3, 1)
        self._updating_alpha_profile = False

        lbl_quick_range = QLabel("Quick range:")
        lbl_quick_range.setMinimumHeight(24)
        self._quick_range_combo = QComboBox()
        self._quick_range_combo.addItem("Custom range", None)
        self._quick_range_combo.addItem("PS2 0–128", (0, 128))
        self._quick_range_combo.addItem("PS2 opaque 128", (128, 128))
        self._quick_range_combo.addItem("PS2 semi 0–64", (0, 64))
        self._quick_range_combo.addItem("PC 0–255", (0, 255))
        self._quick_range_combo.addItem("Floor 128–255", (128, 255))
        self._quick_range_combo.setMinimumHeight(28)
        self._quick_range_combo.setMinimumWidth(0)
        self._quick_range_combo.setMinimumContentsLength(8)
        self._quick_range_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._quick_range_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self._quick_range_combo.setToolTip(
            "Quickly set the output alpha range. Manual Min/Max edits switch this back "
            "to Custom range; advanced options remain unchanged."
        )
        self._quick_range_combo.setAccessibleName("Quick alpha range preset")
        self._quick_range_combo.setAccessibleDescription(self._quick_range_combo.toolTip())
        lbl_quick_range.setBuddy(self._quick_range_combo)
        gt_layout.addWidget(lbl_quick_range, 4, 0)
        gt_layout.addWidget(self._quick_range_combo, 4, 1)
        self._updating_quick_range = False

        # ── Simple checkboxes ───────────────────────────────────────────────────
        self._invert_check = QCheckBox("Invert alpha (swap transparent ↔ opaque)")
        self._invert_check.setToolTip(
            "Flip every alpha value: 0 becomes 255 and 255 becomes 0.\n"
            "Use this when a texture's transparency is inside-out —\n"
            "e.g. the opaque area should be transparent and vice versa."
        )
        gt_layout.addWidget(self._invert_check, 5, 0, 1, 2)

        self._binary_cut_check = QCheckBox("Binary cut (hard transparent / opaque split)")
        self._binary_cut_check.setToolTip(
            "After inversion and range normalization, alpha ≥ cutoff becomes 255,\n"
            "and alpha below cutoff becomes 0. The result is then clamped to Min/Max.\n"
            "At threshold 0, every pixel becomes opaque before the final range clamp.\n"
            "Used by N64 1-bit alpha textures and similar hard-edge formats."
        )
        gt_layout.addWidget(self._binary_cut_check, 6, 0, 1, 2)

        # ── Advanced disclosure ─────────────────────────────────────────────────
        adv_sep = QPushButton("▶  Advanced")
        self._advanced_toggle = adv_sep
        adv_sep.setCheckable(True)
        adv_sep.installEventFilter(self)
        adv_sep.setAccessibleName("Show advanced alpha and RGBA settings")
        adv_sep.setAccessibleDescription(
            "Expand or collapse binary cut, threshold and channel adjustments. "
            "Collapsing keeps all values and enabled processing settings."
        )
        gt_layout.addWidget(adv_sep, 7, 0, 1, 2)
        self._advanced_hint = QLabel(
            "Collapsing only hides controls; enabled settings still apply."
        )
        self._advanced_hint.setWordWrap(True)
        self._advanced_hint.setProperty("toolGuidance", True)
        gt_layout.addWidget(self._advanced_hint, 10, 0, 1, 2)
        self._advanced_status = QLabel()
        self._advanced_status.setWordWrap(True)
        self._advanced_status.setProperty("toolGuidance", True)
        gt_layout.addWidget(self._advanced_status, 11, 0, 1, 2)

        # ── Threshold (advanced) ────────────────────────────────────────────────
        lbl_thresh = QLabel("Selective threshold (0–255):")
        self._threshold_label = lbl_thresh
        lbl_thresh.setMinimumHeight(24)
        lbl_thresh.setToolTip(
            "When set above 0 (and Binary cut is OFF): pixels with alpha >= threshold\n"
            "are protected from the alpha fix — only pixels with alpha\n"
            "below this value are inverted/scaled.\n"
            "0 (default) means every pixel is processed regardless of its current alpha.\n"
            "Example: threshold=128 leaves already-opaque areas unchanged.\n"
            "When Binary cut is ON: cuts after inversion and range normalization,\n"
            "then clamps to Min/Max. Enabled RGBA deltas apply afterwards to all pixels."
        )
        gt_layout.addWidget(lbl_thresh, 8, 0)
        self._threshold_spin = QSpinBox()
        self._threshold_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._threshold_spin.setRange(0, 255)
        self._threshold_spin.setValue(0)
        self._threshold_spin.setMinimumHeight(26)
        gt_layout.addWidget(self._threshold_spin, 8, 1)

        # ── Live params summary ─────────────────────────────────────────────────
        self._finetune_params_lbl = QLabel("")
        self._finetune_params_lbl.setObjectName("subheader")
        self._finetune_params_lbl.setWordWrap(True)
        self._finetune_params_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        gt_layout.addWidget(self._finetune_params_lbl, 9, 0, 1, 2)

        # ── RGBA channel adjustments ────────────────────────────────────────────
        rgb_sep = QLabel("─── RGBA Channel Adjust (delta −255 to +255) ───")
        rgb_sep.setObjectName("subheader")
        rgb_sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
        gt_layout.addWidget(rgb_sep, 12, 0, 1, 2)

        self._rgba_mode_toggle = QCheckBox("Use color wheel")
        self._rgba_mode_toggle.setToolTip(
            "Switch between individual RGBA delta inputs and a color-wheel picker. "
            "In wheel mode, channel value 128 is neutral; lower/higher values decrease/increase "
            "that channel, including alpha."
        )
        self._rgba_mode_toggle.setAccessibleName("Use RGBA color wheel")
        self._rgba_mode_toggle.setAccessibleDescription(self._rgba_mode_toggle.toolTip())
        gt_layout.addWidget(self._rgba_mode_toggle, 13, 0, 1, 2)

        self._rgba_controls_stack = QStackedWidget()
        self._rgba_controls_stack.setAccessibleName("RGBA adjustment controls")

        self._rgba_individual_widget = QWidget()
        rgba_individual_layout = QGridLayout(self._rgba_individual_widget)
        rgba_individual_layout.setContentsMargins(0, 0, 0, 0)

        lbl_red = QLabel("Red adjust:")
        lbl_red.setMinimumHeight(24)
        rgba_individual_layout.addWidget(lbl_red, 0, 0)
        self._red_spin = QSpinBox()
        self._red_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._red_spin.setRange(-255, 255)
        self._red_spin.setValue(0)
        self._red_spin.setPrefix("R ")
        self._red_spin.setMinimumHeight(28)
        rgba_individual_layout.addWidget(self._red_spin, 0, 1)

        lbl_green = QLabel("Green adjust:")
        lbl_green.setMinimumHeight(24)
        rgba_individual_layout.addWidget(lbl_green, 1, 0)
        self._green_spin = QSpinBox()
        self._green_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._green_spin.setRange(-255, 255)
        self._green_spin.setValue(0)
        self._green_spin.setPrefix("G ")
        self._green_spin.setMinimumHeight(28)
        rgba_individual_layout.addWidget(self._green_spin, 1, 1)

        lbl_blue = QLabel("Blue adjust:")
        lbl_blue.setMinimumHeight(24)
        rgba_individual_layout.addWidget(lbl_blue, 2, 0)
        self._blue_spin = QSpinBox()
        self._blue_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._blue_spin.setRange(-255, 255)
        self._blue_spin.setValue(0)
        self._blue_spin.setPrefix("B ")
        self._blue_spin.setMinimumHeight(28)
        rgba_individual_layout.addWidget(self._blue_spin, 2, 1)

        lbl_alpha_adj = QLabel("Alpha adjust:")
        lbl_alpha_adj.setMinimumHeight(24)
        rgba_individual_layout.addWidget(lbl_alpha_adj, 3, 0)
        self._alpha_delta_spin = QSpinBox()
        self._alpha_delta_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._alpha_delta_spin.setRange(-255, 255)
        self._alpha_delta_spin.setValue(0)
        self._alpha_delta_spin.setPrefix("A\u25b3 ")
        self._alpha_delta_spin.setMinimumHeight(28)
        rgba_individual_layout.addWidget(self._alpha_delta_spin, 3, 1)

        self._rgba_wheel_widget = QWidget()
        rgba_wheel_layout = QVBoxLayout(self._rgba_wheel_widget)
        rgba_wheel_layout.setContentsMargins(0, 0, 0, 0)
        self._rgba_wheel_hint = QLabel(
            "Choose an RGBA color. Each channel at 128 is neutral; values toward 0 or 255 "
            "apply negative or positive adjustments."
        )
        self._rgba_wheel_hint.setWordWrap(True)
        self._rgba_wheel_hint.setProperty("toolGuidance", True)
        rgba_wheel_layout.addWidget(self._rgba_wheel_hint)
        self._rgba_wheel_color = QColor(128, 128, 128, 128)
        self._rgba_wheel_button = QPushButton("Pick color…")
        self._rgba_wheel_button.setAccessibleName("Choose RGBA adjustment color")
        self._rgba_wheel_button.setToolTip(self._rgba_mode_toggle.toolTip())
        self._update_rgba_wheel_button()
        rgba_wheel_layout.addWidget(self._rgba_wheel_button)

        self._rgba_controls_stack.addWidget(self._rgba_individual_widget)
        self._rgba_controls_stack.addWidget(self._rgba_wheel_widget)
        gt_layout.addWidget(self._rgba_controls_stack, 14, 0, 1, 2)

        self._apply_rgb_check = QCheckBox("Apply RGBA adjustments")
        self._apply_rgb_check.setChecked(False)
        self._apply_rgb_check.setToolTip(
            "When checked, the RGBA deltas selected above are applied on top of the alpha fix. "
            "In color-wheel mode, channel value 128 means no change."
        )
        gt_layout.addWidget(self._apply_rgb_check, 15, 0, 1, 2)

        for label, control in (
            (lbl_cmin, self._clamp_min_spin), (lbl_cmax, self._clamp_max_spin),
            (lbl_thresh, self._threshold_spin), (lbl_red, self._red_spin),
            (lbl_green, self._green_spin), (lbl_blue, self._blue_spin),
            (lbl_alpha_adj, self._alpha_delta_spin),
        ):
            label.setBuddy(control)
            control.setAccessibleName(label.text().rstrip(":"))
        self._threshold_spin.setAccessibleDescription(lbl_thresh.toolTip())
        self._advanced_controls = (
            self._binary_cut_check, lbl_thresh, self._threshold_spin, rgb_sep,
            self._rgba_mode_toggle, self._rgba_controls_stack, self._apply_rgb_check,
        )
        for control in self._advanced_controls:
            control.hide()
        QWidget.setTabOrder(self._clamp_max_spin, self._alpha_profile_combo)
        QWidget.setTabOrder(self._alpha_profile_combo, self._quick_range_combo)
        QWidget.setTabOrder(self._quick_range_combo, self._invert_check)
        QWidget.setTabOrder(self._invert_check, self._advanced_toggle)
        QWidget.setTabOrder(self._advanced_toggle, self._binary_cut_check)
        QWidget.setTabOrder(self._binary_cut_check, self._threshold_spin)
        QWidget.setTabOrder(self._threshold_spin, self._rgba_mode_toggle)
        QWidget.setTabOrder(self._rgba_mode_toggle, self._red_spin)
        self._advanced_toggle.toggled.connect(self._set_advanced_expanded)

        rv.addWidget(grp_tune)

        # Log
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMinimumHeight(90)
        self._log.setPlaceholderText("Processing log…")
        rv.addWidget(self._log, 1)

        # Wrap right-panel content in a scroll area so it never clips on
        # small/tight window heights — user can scroll down to see all controls.
        right_scroll = QScrollArea()
        right_scroll.setWidget(right)
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        right_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._right_scroll = right_scroll
        outer_splitter.addWidget(right_scroll)
        outer_splitter.setSizes([460, 580])
        main_layout.addWidget(outer_splitter, 1)
        self._responsive_rows = (
            (btn_row, (self._btn_add_files, self._btn_add_folder, self._btn_clear)),
            (run_row, (self._btn_run, self._btn_stop)),
        )
        self._responsive_grids = (
            (go_layout, ((lbl_out_folder, self._out_dir_edit, self._btn_out_dir),
                         (lbl_suffix, self._suffix_edit))),
            (gt_layout, ((hint_lbl,), (lbl_cmin, self._clamp_min_spin),
                         (lbl_cmax, self._clamp_max_spin),
                         (lbl_alpha_profile, self._alpha_profile_combo),
                         (lbl_quick_range, self._quick_range_combo), (self._invert_check,),
                         (adv_sep,), (self._advanced_hint,), (self._advanced_status,),
                         (self._binary_cut_check,), (lbl_thresh, self._threshold_spin),
                         (rgb_sep,), (self._rgba_mode_toggle,),
                         (self._rgba_controls_stack,), (self._apply_rgb_check,),
                         (self._finetune_params_lbl,))),
            (rgba_individual_layout, ((lbl_red, self._red_spin),
                                      (lbl_green, self._green_spin),
                                      (lbl_blue, self._blue_spin),
                                      (lbl_alpha_adj, self._alpha_delta_spin))),
        )
        self._compact_texts = (
            (self._invert_check, "Invert alpha"),
            (self._binary_cut_check, "Binary cut"),
            (self._alpha_vis_check, "Highlight alpha"),
            (self._apply_rgb_check, "Apply RGBA deltas"),
            (self._btn_atlas_add, "Add"),
            (self._btn_atlas_update, "Update"),
            (self._btn_atlas_split_vertical, "Split vertical"),
            (self._btn_atlas_split_horizontal, "Split horizontal"),
            (self._btn_atlas_duplicate, "Duplicate"),
            (self._btn_atlas_remove, "Remove"),
            (self._btn_atlas_clear, "Clear"),
            (self._btn_atlas_rescan, "Rescan"),
            (self._btn_atlas_restore, "Restore"),
        )
        self._full_control_texts = {control: control.text() for control, _ in self._compact_texts}
        QWidget.setTabOrder(self._btn_atlas_restore, self._atlas_threshold_spin)
        QWidget.setTabOrder(self._atlas_threshold_spin, self._atlas_tolerance_spin)
        QWidget.setTabOrder(self._atlas_tolerance_spin, self._atlas_min_size_spin)
        QWidget.setTabOrder(self._atlas_min_size_spin, self._compare)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._reflow_controls)
        self._reveal_after_reflow = False
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._reveal_focus)
        for widget in (self._content, self._content_scroll.viewport(), left, right,
                       left_scroll.viewport(), right_scroll.viewport(), compare_area):
            widget.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._schedule_focus_reveal)
        self._layout_timer.start(0)

        # ==============================================================
        # Connections
        # ==============================================================
        self._btn_add_files.clicked.connect(self._add_files)
        self._btn_add_folder.clicked.connect(self._add_folder)
        self._btn_clear.clicked.connect(self._clear_files)
        self._btn_run.clicked.connect(self._run)
        self._btn_stop.clicked.connect(self._stop)
        self._btn_out_dir.clicked.connect(self._browse_out_dir)
        # DropFileList signals
        self._file_list.paths_dropped.connect(self._add_to_list)
        self._file_list.count_changed.connect(self._update_file_count)
        self._file_list.file_removed.connect(self.files_removed)
        self._file_list.file_removed.connect(self._prune_removed_atlas_edits)
        self._file_list.list_cleared.connect(self.list_cleared)
        self._file_list.list_cleared.connect(self._clear_atlas_edits)
        self._file_list.list_cleared.connect(self._stop_collect_thread)
        self._file_list.list_cleared.connect(self._clear_rom_detection)
        self._file_list.drag_entered.connect(self.drag_entered)
        self._file_list.thumbnail_failed.connect(self._on_thumbnail_failed)
        self._file_list.thumbnail_status_changed.connect(self._on_thumbnail_status_changed)
        self._file_list.thumbnails_auto_paused.connect(self._on_thumbnails_auto_paused)
        self._file_list.batch_import_completed.connect(self._on_batch_import_completed)
        # Selection → compare preview
        self._file_list.currentRowChanged.connect(self._on_selection_changed)
        # Fine-tune controls → refresh compare preview AND live params label
        self._threshold_spin.valueChanged.connect(self._on_alpha_parameter_changed)
        self._clamp_min_spin.valueChanged.connect(self._on_clamp_changed)
        self._clamp_max_spin.valueChanged.connect(self._on_clamp_changed)
        self._quick_range_combo.currentIndexChanged.connect(self._apply_quick_range)
        self._alpha_profile_combo.currentIndexChanged.connect(self._apply_alpha_profile)
        self._invert_check.toggled.connect(self._on_alpha_parameter_changed)
        self._binary_cut_check.toggled.connect(self._on_alpha_parameter_changed)
        self._red_spin.valueChanged.connect(self._on_finetune_changed)
        self._green_spin.valueChanged.connect(self._on_finetune_changed)
        self._blue_spin.valueChanged.connect(self._on_finetune_changed)
        self._alpha_delta_spin.valueChanged.connect(self._on_finetune_changed)
        self._rgba_mode_toggle.toggled.connect(self._on_rgba_mode_changed)
        self._rgba_wheel_button.clicked.connect(self._choose_rgba_wheel_color)
        self._apply_rgb_check.toggled.connect(self._on_finetune_changed)
        # Alpha visualization toggle → re-apply overlay without re-processing
        self._alpha_vis_check.toggled.connect(self._on_alpha_vis_toggled)
        # Atlas detection toggle → re-detect atlas and update overlay (item 11)
        self._atlas_detect_check.toggled.connect(self._on_atlas_detect_toggled)
        self._atlas_opaque_check.toggled.connect(
            lambda _checked: self._on_atlas_detect_toggled(
                self._atlas_detect_check.isChecked()
            )
        )
        for spin in (self._atlas_threshold_spin, self._atlas_tolerance_spin,
                     self._atlas_min_size_spin):
            spin.valueChanged.connect(self._refresh_atlas_evidence)
        self._atlas_cell_combo.currentIndexChanged.connect(self._on_atlas_cell_selected)
        self._btn_atlas_add.clicked.connect(self._add_manual_atlas_cell)
        self._btn_atlas_update.clicked.connect(self._update_manual_atlas_cell)
        self._btn_atlas_split_vertical.clicked.connect(lambda: self._split_atlas_cell(vertical=True))
        self._btn_atlas_split_horizontal.clicked.connect(lambda: self._split_atlas_cell(vertical=False))
        self._btn_atlas_duplicate.clicked.connect(self._duplicate_atlas_cell)
        self._btn_atlas_remove.clicked.connect(self._remove_manual_atlas_cell)
        self._btn_atlas_clear.clicked.connect(self._clear_current_manual_atlas_cells)
        self._btn_atlas_rescan.clicked.connect(self._rescan_atlas)
        self._btn_atlas_restore.clicked.connect(self._restore_removed_atlas_cells)
        self._alpha_vis_check.toggled.connect(
            lambda checked: self._settings.set("alpha_preview_highlight", checked)
        )
        self._atlas_detect_check.toggled.connect(
            lambda checked: self._settings.set("alpha_preview_detect_atlas", checked)
        )
        # Pop-out button: include the Highlight Alpha Values checkbox in the
        # floating window so users can toggle the overlay there too.
        self._compare.popout_requested.connect(self._on_compare_popout)
        # Persist batch options so they survive app restarts
        self._recursive_check.toggled.connect(
            lambda v: self._settings.set("batch_recursive", v)
        )
        self._suffix_edit.textChanged.connect(
            lambda t: self._settings.set("output_suffix", t)
        )
        self._alpha_vis_check.setChecked(self._settings.get("alpha_preview_highlight", False))
        self._atlas_detect_check.setChecked(self._settings.get("alpha_preview_detect_atlas", False))
        # Initialise the live params label
        self._refresh_finetune_label()
        self._refresh_preview_helper_status()

    def _reflow_controls(self):
        available = self._content_scroll.viewport().width()
        compact = available < max(760, self.fontMetrics().height() * 38)
        self._reflow_atlas_editor_layout(available)
        self._grp_tune.setTitle("Alpha Settings" if compact else "Alpha Channel Settings")
        self._splitter.setOrientation(
            Qt.Orientation.Vertical if compact else Qt.Orientation.Horizontal
        )
        self._compare_row.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        for control, text in self._compact_texts:
            control.setText(text if compact else self._full_control_texts[control])
        for grid, rows in self._responsive_grids:
            grid.setColumnStretch(0, 1 if compact else 0)
            grid.setColumnStretch(1, 0 if compact else 1)
            for row in rows:
                for control in row:
                    grid.removeWidget(control)
            next_row = 0
            for row in rows:
                for column, control in enumerate(row):
                    grid.addWidget(control, next_row + column if compact else next_row,
                                   0 if compact else column, 1,
                                   1 if compact or len(row) > 1 else 2)
                next_row += len(row) if compact else 1
        for layout, controls in self._responsive_rows:
            required = sum(control.minimumSizeHint().width() for control in controls)
            required += layout.spacing() * (len(controls) - 1)
            layout.setDirection(
                QBoxLayout.Direction.TopToBottom
                if required > min(available, layout.parentWidget().width()) - 40
                else QBoxLayout.Direction.LeftToRight
            )
        for control in self._content.findChildren(QWidget):
            if isinstance(control, (QPushButton, QCheckBox, QLineEdit, QAbstractSpinBox, QComboBox)):
                control.setMinimumHeight(control.minimumSizeHint().height())
            elif isinstance(control, QLabel):
                control.setWordWrap(True)
                policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
                policy.setHeightForWidth(True)
                control.setSizePolicy(policy)
                # Splitter/scroll layouts can shrink wrapped labels below their
                # height-for-width hint; keep the text's current width protected.
                # QLabel clamps its hint to the existing minimum, so clear it first.
                control.setMinimumHeight(0)
                control.setMinimumHeight(max(0, control.heightForWidth(control.width())))
                control.installEventFilter(self)
        # Compact overflow belongs to the outer scroll, not tiny nested viewports.
        for scroll in (self._left_scroll, self._right_scroll):
            scroll.setMinimumHeight(scroll.widget().minimumSizeHint().height() if compact else 0)
        if self._reveal_after_reflow:
            self._focus_timer.start(0)

    def _reflow_atlas_editor_layout(self, available: int) -> None:
        """Stack editor fields and actions when the preview panel is narrow."""
        layout = self._atlas_edit_layout
        while layout.count():
            layout.takeAt(0)
        if available < 620:
            layout.addWidget(self._atlas_manual_label, 0, 0)
            layout.addWidget(self._atlas_cell_combo, 1, 0)
            for row, key in enumerate(("x", "y", "width", "height"), start=2):
                layout.addWidget(self._atlas_field_widgets[key], row, 0)
            for row, button in enumerate((
                self._btn_atlas_add, self._btn_atlas_update,
                self._btn_atlas_split_vertical, self._btn_atlas_split_horizontal,
                self._btn_atlas_duplicate, self._btn_atlas_remove,
                self._btn_atlas_clear, self._btn_atlas_rescan, self._btn_atlas_restore,
            ), start=6):
                layout.addWidget(button, row, 0)
            layout.addWidget(self._atlas_tuning_widget, 15, 0)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 0)
            return
        layout.addWidget(self._atlas_manual_label, 0, 0)
        layout.addWidget(self._atlas_cell_combo, 0, 1)
        layout.addWidget(self._atlas_field_widgets["x"], 1, 0)
        layout.addWidget(self._atlas_field_widgets["y"], 1, 1)
        layout.addWidget(self._atlas_field_widgets["width"], 2, 0)
        layout.addWidget(self._atlas_field_widgets["height"], 2, 1)
        layout.addWidget(self._btn_atlas_add, 3, 0)
        layout.addWidget(self._btn_atlas_update, 3, 1)
        layout.addWidget(self._btn_atlas_split_vertical, 4, 0)
        layout.addWidget(self._btn_atlas_split_horizontal, 4, 1)
        layout.addWidget(self._btn_atlas_duplicate, 5, 0, 1, 2)
        layout.addWidget(self._btn_atlas_remove, 6, 0)
        layout.addWidget(self._btn_atlas_clear, 6, 1)
        layout.addWidget(self._btn_atlas_rescan, 7, 0, 1, 2)
        layout.addWidget(self._btn_atlas_restore, 8, 0, 1, 2)
        layout.addWidget(self._atlas_tuning_widget, 9, 0, 1, 2)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

    def _set_advanced_expanded(self, expanded: bool) -> None:
        focused = QApplication.focusWidget()
        if not expanded and any(
            focused is control or (focused is not None and control.isAncestorOf(focused))
            for control in self._advanced_controls
        ):
            self._advanced_toggle.setFocus()
        for control in self._advanced_controls:
            control.setVisible(expanded)
        self._refresh_advanced_status()
        self._layout_timer.start(0)

    def _set_atlas_editor_expanded(self, expanded: bool) -> None:
        self._atlas_edit_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        state = "Expanded. Activate to hide" if expanded else "Collapsed. Activate to show"
        self._atlas_edit_toggle.setAccessibleDescription(
            f"{state} controls for adding and editing atlas sections."
        )
        self._atlas_manual_widget.setVisible(expanded)

    def _refresh_advanced_status(self) -> None:
        binary = self._binary_cut_check.isChecked()
        threshold = self._threshold_spin.value()
        label = "Binary cutoff (0–255):" if binary else "Selective threshold (0–255):"
        self._threshold_label.setText(label)
        self._threshold_spin.setAccessibleName(label.rstrip(":"))
        meaning = (
            "After inversion and range normalization, alpha at or above the cutoff "
            "becomes 255; below it becomes 0, before the output range clamp. "
            "At 0, all pixels become opaque."
            if binary else
            "0 processes all pixels. Above 0, alpha at or above the threshold "
            "is protected from the alpha fix; only lower values are inverted or scaled."
        )
        meaning += " Enabled RGBA deltas apply afterwards to all pixels."
        self._threshold_label.setToolTip(meaning)
        self._threshold_spin.setToolTip(meaning)
        self._threshold_spin.setAccessibleDescription(meaning)
        active = []
        if binary:
            active.append(f"binary cut at {threshold}")
        elif threshold:
            active.append(f"selective threshold {threshold}")
        current_deltas = self._rgba_adjustment_deltas()
        deltas = ", ".join(
            f"{name} {current_deltas[channel]:+d}"
            for name, channel in (("R", "r"), ("G", "g"), ("B", "b"), ("A", "a"))
            if current_deltas[channel]
        )
        if self._rgba_mode_toggle.isChecked() and deltas:
            deltas = "wheel " + deltas
        if self._apply_rgb_check.isChecked() and deltas:
            active.append(f"RGBA {deltas}")
        retained = (
            f" Saved RGBA deltas (disabled): {deltas}."
            if deltas and not self._apply_rgb_check.isChecked() else ""
        )
        if self._apply_rgb_check.isChecked() and not deltas:
            retained = " RGBA enabled (zero deltas)."
        summary = (
            ("Advanced active: " + "; ".join(active) + "." if active
             else "Advanced: no processing changes.") + retained
        )
        self._advanced_status.setText(summary)
        self._advanced_status.setToolTip(summary + " " + meaning)
        self._advanced_status.setAccessibleDescription(meaning)
        expanded = self._advanced_toggle.isChecked()
        self._advanced_toggle.setText(
            f"{'▼' if expanded else '▶'}  Advanced"
            + (f" · {len(active)} on" if active else "")
        )
        self._advanced_toggle.setAccessibleName(
            ("Hide" if expanded else "Show") + " advanced alpha and RGBA settings"
        )
        self._advanced_toggle.setAccessibleDescription(
            "Collapsing only hides controls; enabled settings still apply. "
            + self._advanced_status.toolTip()
        )

    @staticmethod
    def _rgba_channel_to_delta(value: int) -> int:
        """Map a 0–255 wheel channel to the existing signed RGBA delta range."""
        if value == 128:
            return 0
        scale = 128 if value < 128 else 127
        return max(-255, min(255, round((value - 128) * 255 / scale)))

    def _rgba_adjustment_deltas(self) -> dict[str, int]:
        if self._rgba_mode_toggle.isChecked():
            return {
                channel: self._rgba_channel_to_delta(value)
                for channel, value in zip(
                    ("r", "g", "b", "a"),
                    (self._rgba_wheel_color.red(), self._rgba_wheel_color.green(),
                     self._rgba_wheel_color.blue(), self._rgba_wheel_color.alpha()),
                )
            }
        return {
            "r": self._red_spin.value(),
            "g": self._green_spin.value(),
            "b": self._blue_spin.value(),
            "a": self._alpha_delta_spin.value(),
        }

    def _on_rgba_mode_changed(self, use_wheel: bool) -> None:
        self._rgba_controls_stack.setCurrentWidget(
            self._rgba_wheel_widget if use_wheel else self._rgba_individual_widget
        )
        self._on_finetune_changed()

    def _update_rgba_wheel_button(self) -> None:
        pixmap = QPixmap(20, 20)
        pixmap.fill(self._rgba_wheel_color)
        self._rgba_wheel_button.setIcon(QIcon(pixmap))
        description = (
            f"Selected RGBA color: red {self._rgba_wheel_color.red()}, "
            f"green {self._rgba_wheel_color.green()}, blue {self._rgba_wheel_color.blue()}, "
            f"alpha {self._rgba_wheel_color.alpha()}."
        )
        self._rgba_wheel_button.setAccessibleDescription(description)
        self._rgba_wheel_button.setToolTip(
            self._rgba_mode_toggle.toolTip() + "\n" + description
        )

    def _choose_rgba_wheel_color(self) -> None:
        chosen = QColorDialog.getColor(
            self._rgba_wheel_color,
            self,
            "Choose RGBA adjustment color",
            QColorDialog.ColorDialogOption.ShowAlphaChannel,
        )
        if not chosen.isValid():
            return
        self._rgba_wheel_color = QColor(chosen)
        self._update_rgba_wheel_button()
        self._on_finetune_changed()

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
                for bar, leading, trailing, extent in (
                    (scroll.horizontalScrollBar(), rect.left(), rect.right(), viewport.width()),
                    (scroll.verticalScrollBar(), rect.top(), rect.bottom(), viewport.height()),
                ):
                    delta = leading if leading < 0 else max(0, trailing - extent + 1)
                    bar.setValue(bar.value() + delta)

    def eventFilter(self, watched, event):
        if (watched is getattr(self, "_advanced_toggle", None)
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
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
        self._bind_shortcut("alpha_run", "F5", self._run)
        self._bind_shortcut("alpha_stop", "Escape", self._stop)
        self._bind_shortcut("alpha_add_files", "Ctrl+O", self._add_files)
        self._bind_shortcut("alpha_add_folder", "Ctrl+Shift+O", self._add_folder)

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
        mgr.register(self._btn_add_files, "add_files")
        mgr.register(self._btn_add_folder, "add_folder")
        mgr.register(self._btn_clear, "clear_list")
        mgr.register(self._btn_run, "process_btn")
        mgr.register(self._btn_stop, "stop_btn")
        mgr.register(self._threshold_spin, "threshold_spin")
        mgr.register(self._finetune_params_lbl, "finetune_params_lbl")
        mgr.register(self._clamp_min_spin, "clamp_min_spin")
        mgr.register(self._clamp_max_spin, "clamp_max_spin")
        mgr.register(self._invert_check, "invert_check")
        mgr.register(self._binary_cut_check, "binary_cut_check")
        mgr.register(self._out_dir_edit, "out_dir")
        mgr.register(self._btn_out_dir, "out_dir_browse")
        mgr.register(self._suffix_edit, "suffix_edit")
        mgr.register(self._recursive_check, "recursive_check")
        mgr.register(self._file_list, "file_list")
        mgr.register(self._compare, "compare_widget")
        mgr.register(self._red_spin, "red_spin")
        mgr.register(self._green_spin, "green_spin")
        mgr.register(self._blue_spin, "blue_spin")
        mgr.register(self._alpha_delta_spin, "alpha_delta_spin")
        mgr.register(self._rgba_mode_toggle, "rgba_mode_toggle")
        mgr.register(self._rgba_wheel_button, "rgba_wheel_button")
        mgr.register(self._apply_rgb_check, "apply_rgb_check")
        mgr.register(self._before_stats_lbl, "before_stats_panel")
        mgr.register(self._after_stats_lbl, "after_stats_panel")
        mgr.register(self._rom_banner, "rom_banner")
        mgr.register(self._file_count_lbl, "alpha_file_count_lbl")
        mgr.register(self._log, "processing_log")
        mgr.register(self._progress, "processing_progress")
        mgr.register(self._status_lbl, "alpha_status_lbl")
        mgr.register(self._alpha_vis_check, "alpha_vis_check")
        mgr.register(self._atlas_detect_check, "alpha_atlas_detect_check")
        # Group boxes (prevent stale-id tooltip bleed from settings dialog widgets)
        mgr.register(self._grp_out, "alpha_output_group")
        mgr.register(self._grp_tune, "alpha_tune_group")

    def update_theme(self, theme_name: str) -> None:
        """Update inner header, section labels and group-box titles to match the active theme."""
        from .theme_engine import get_theme_tab_labels, get_theme_icon
        labels = get_theme_tab_labels(theme_name)
        # labels[0] is e.g. "🩸🖼  Alpha & RGBA Adjuster" – use it directly as the header
        self._hdr.setText(labels[0])
        # Decorate section labels and group-box titles with the theme's representative icon.
        icon = get_theme_icon(theme_name)
        self._lbl_files.setText(f"{icon}  Input Files / Folders  (drag & drop supported)")
        self._grp_out.setTitle(f"{icon}  Output")
        self._grp_tune.setTitle(f"{icon}  Alpha Channel Settings")
        self._compare_lbl.setText(f"{icon}  Before / After Comparison  ◀▶ drag to compare")

    # ------------------------------------------------------------------
    # File management
    # ------------------------------------------------------------------

    def _add_files(self):
        last_dir = self._settings.get("last_input_dir", "")
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Files", last_dir,
            "Images (*.png *.dds *.jpg *.jpeg *.jfif *.jpe *.bmp *.tiff *.tif *.webp *.tga *.ico *.gif *.ppm *.pcx *.avif *.qoi *.svg *.svgz *.jp2);;All Files (*)",
        )
        if paths:
            self._settings.set("last_input_dir", os.path.dirname(paths[0]))
            self._add_to_list(paths)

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
        # Fast path: individual files only → expand synchronously (no thread overhead)
        individual = [p for p in paths if os.path.isfile(p)]
        dirs = [p for p in paths if os.path.isdir(p)]

        unsupported_count = sum(
            1 for p in individual
            if Path(p).suffix.lower() not in SUPPORTED_READ
        )
        valid_files = [p for p in individual if Path(p).suffix.lower() in SUPPORTED_READ]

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
                f"(supported: {', '.join(sorted(SUPPORTED_READ))})"
            )

        if dirs:
            self._stop_collect_thread()
            recursive = self._recursive_check.isChecked()
            thread = _FileCollectThread(dirs, SUPPORTED_READ, recursive)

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
                    self.status_notice.emit(f"Alpha folder scan failed: {error}", 10000)

            def _on_scan_finished(current_thread=thread) -> None:
                if not sip.isdeleted(self) and self._collect_thread is current_thread:
                    self._collect_thread = None

            thread.files_found.connect(_on_files_found)
            thread.scan_done.connect(_on_scan_done)
            thread.scan_failed.connect(_on_scan_failed)
            thread.finished.connect(_on_scan_finished)
            self._collect_thread = thread
            thread.start()

        # Trigger game/ROM folder detection for the added paths
        self._detect_rom(paths)

    def _stop_collect_thread(self) -> None:
        thread = self._collect_thread
        self._collect_thread = None
        if thread is not None and thread.isRunning():
            thread.stop()

    def _clear_files(self) -> None:
        self._stop_collect_thread()
        self._clear_rom_detection()
        self._file_list._clear_all()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._preview_debounce.stop()
        self._clear_rom_detection()
        self._stop_preview_loader()
        self._stop_collect_thread()
        super().closeEvent(event)

    @pyqtSlot(int)
    def _update_file_count(self, n: int):
        parts = [f"{n} file{'s' if n != 1 else ''}", "F5 to process", "Esc to stop"]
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
        return ""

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
        self._update_file_count(self._file_list.count())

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
        self._update_file_count(self._file_list.count())

    @pyqtSlot(int, int, int)
    def _on_batch_import_completed(self, added: int, deduped: int, requested: int) -> None:
        if requested <= 0:
            return
        note = (
            f"Added {added} new file{'s' if added != 1 else ''}"
            + (f"; skipped {deduped} duplicate{'s' if deduped != 1 else ''}" if deduped else "")
            + "."
        )
        self._log_msg(f"📥 {note}")
        self.status_notice.emit(f"Alpha queue: {note}", 6000)
        self._update_file_count(self._file_list.count())

    @pyqtSlot(int)
    def _on_selection_changed(self, row: int):
        self._preview_debounce.stop()
        self._stop_preview_loader()
        self._compare.clear()
        self._before_stats_lbl.setText("")
        self._after_stats_lbl.setText("")
        for label in (self._before_stats_lbl, self._after_stats_lbl):
            label.setToolTip("")
            label.setAccessibleDescription("")
        self._save_manual_atlas_cells()
        self._atlas_auto_cells = []
        self._atlas_auto_source_cells = []
        self._atlas_scan_detected_count = 0
        self._clear_atlas_evidence()
        self._atlas_error = False
        item = self._file_list.item(row)
        if item and os.path.isfile(item.text()):
            self._preview_path = item.text()
            self._atlas_manual_cells = list(
                self._atlas_manual_by_path.get(self._atlas_path_key(self._preview_path), ())
            )
            self._preview_debounce.start()
        else:
            self._preview_path = None
            self._atlas_manual_cells = []
        self._refresh_atlas_cells()
        self._refresh_atlas_editor()
        self._refresh_preview_helper_status()
        self.queue_status_changed.emit(self.get_queue_status_text())

    @staticmethod
    def _atlas_path_key(path: str) -> str:
        return os.path.normcase(os.path.abspath(os.path.normpath(path)))

    def _save_manual_atlas_cells(self) -> None:
        if self._preview_path:
            self._atlas_manual_by_path[self._atlas_path_key(self._preview_path)] = list(
                self._atlas_manual_cells
            )

    def _refresh_atlas_cells(self) -> None:
        self._atlas_cells = list(self._atlas_auto_cells) + list(self._atlas_manual_cells)

    def _atlas_settings_snapshot(self) -> tuple[int, int, int, bool]:
        return (self._atlas_threshold_spin.value(), self._atlas_tolerance_spin.value(),
                self._atlas_min_size_spin.value(), self._atlas_opaque_check.isChecked())

    @staticmethod
    def _summarize_atlas_evidence(cells: list[tuple[int, int, int, int]]) -> str:
        """Summarize overlapping projected intervals, without inspecting pixels again."""
        def bands_and_gaps(axis: int) -> tuple[int, int]:
            intervals = sorted((cell[axis], cell[axis] + cell[axis + 2]) for cell in cells)
            bands, gaps = 1, 0
            end = intervals[0][1]
            for start, stop in intervals[1:]:
                if start >= end:
                    bands += 1
                    gaps += start > end
                    end = stop
                else:
                    end = max(end, stop)
            return bands, gaps

        columns, column_gaps = bands_and_gaps(0)
        rows, row_gaps = bands_and_gaps(1)
        return (
            f"Last automatic scan evidence: {len(cells)} unedited detected "
            f"rectangle{'s' if len(cells) != 1 else ''}; "
            f"estimated {rows} row band{'s' if rows != 1 else ''} and "
            f"{columns} column band{'s' if columns != 1 else ''}. "
            f"Inferred gaps between detected cell bands: {row_gaps} between row bands and "
            f"{column_gaps} between column bands; these are not verified seams. "
            "Bands can touch without a gap. "
            "Uncertain estimates, not an exact grid or a confidence probability: "
            "the layout may be irregular or incomplete. "
            "Active boxes can differ after edits or removals; manual cells are separate."
        )

    @staticmethod
    def _format_atlas_candidates(evidence: dict) -> str:
        if not evidence:
            return "Candidate seam evidence unavailable for this scan."

        methods = {
            "transparent": "transparent candidate seams",
            "opaque_gutters": "opaque constant gutter fallback",
            "opaque_boundaries": "opaque strong boundaries fallback",
            "inconclusive": "inconclusive; no successful method",
        }
        parts = [f"Method: {methods[evidence['method']]}.",
                 "Candidate evidence below includes attempted methods, even if unsuccessful."]

        def runs(summary):
            def group(label):
                item = summary[label]
                suffix = ", truncated" if item["count"] > len(item["samples"]) else ""
                return f"{label} {item['count']} {item['samples']}{suffix}"
            return f"{group('edge')}; {group('interior')}"

        for key, label in (("transparent", "Transparent candidates"),
                           ("opaque_gutters", "Opaque constant gutter candidates")):
            if key in evidence:
                data = evidence[key]
                parts.append(f"{label} (start, length): rows {runs(data['rows'])}; "
                             f"columns {runs(data['columns'])}.")
        if "opaque_boundaries" in evidence:
            def boundaries(item):
                suffix = ", truncated" if item["count"] > len(item["samples"]) else ""
                return (f"{item['count']} groups, {item['accepted']} pass edge minimum, "
                        f"{item['samples']}{suffix}")
            data = evidence["opaque_boundaries"]
            parts.append(
                "Strong boundary candidate groups (start, length, peak position, "
                "passes edge minimum): "
                f"rows {boundaries(data['rows'])}; columns {boundaries(data['columns'])}."
            )
        parts.append(
            "Candidates are recorded before cell filtering, not verified seams or calibrated confidence. Edge runs touch "
            "the image boundary; interior runs do not. Minimum cell size and other "
            "filters can exclude candidates from detected rectangles."
        )
        return " ".join(parts)

    def _clear_atlas_evidence(self) -> None:
        self._atlas_evidence_text = ""
        self._atlas_scan_settings = None
        self._refresh_atlas_evidence()

    def _refresh_atlas_evidence(self, *_args) -> None:
        text = ""
        if self._atlas_scan_settings is not None:
            text = self._atlas_evidence_text
            if self._atlas_scan_settings != self._atlas_settings_snapshot():
                text = ((text + " ") if text else "Last automatic scan found no clear cells. ") + (
                    "Scan settings have changed since that scan; rescan automatic to apply them."
                )
        self._atlas_evidence_lbl.setText(text)
        self._atlas_evidence_lbl.setAccessibleDescription(text)
        self._atlas_evidence_lbl.setVisible(bool(text))

    def _atlas_image_size(self) -> tuple[int, int] | None:
        raw = self._compare.before_image()
        if raw is None or raw.isNull():
            return None
        return raw.width(), raw.height()

    def _refresh_atlas_editor(self, selected: int | None = None) -> None:
        """Sync the keyboard-accessible geometry editor to active atlas rectangles."""
        combo = self._atlas_cell_combo
        combo.blockSignals(True)
        combo.clear()
        for index, (x, y, width, height) in enumerate(self._atlas_auto_cells, start=1):
            combo.addItem(
                f"Detected {index}: {x}, {y} — {width} × {height}",
                ("automatic", index - 1),
            )
        for index, (x, y, width, height) in enumerate(self._atlas_manual_cells, start=1):
            combo.addItem(
                f"Manual {index}: {x}, {y} — {width} × {height}",
                ("manual", index - 1),
            )
        if selected is not None and 0 <= selected < combo.count():
            combo.setCurrentIndex(selected)
        elif combo.count():
            combo.setCurrentIndex(min(max(combo.currentIndex(), 0), combo.count() - 1))
        combo.blockSignals(False)

        image_size = self._atlas_image_size()
        has_image = image_size is not None and bool(self._preview_path)
        if image_size:
            image_width, image_height = image_size
            self._atlas_cell_spins["x"].setRange(0, max(0, image_width - 1))
            self._atlas_cell_spins["y"].setRange(0, max(0, image_height - 1))
            self._atlas_cell_spins["width"].setRange(1, max(1, image_width))
            self._atlas_cell_spins["height"].setRange(1, max(1, image_height))
        for spin in self._atlas_cell_spins.values():
            spin.setEnabled(has_image)
        has_cells = bool(self._atlas_auto_cells or self._atlas_manual_cells)
        path_key = self._atlas_path_key(self._preview_path) if self._preview_path else None
        has_removed = bool(
            path_key and self._atlas_auto_removed_by_path.get(path_key)
        )
        combo.setEnabled(has_image and has_cells)
        self._btn_atlas_add.setEnabled(has_image)
        has_selection = has_image and 0 <= combo.currentIndex() < combo.count()
        self._btn_atlas_update.setEnabled(has_selection)
        self._btn_atlas_remove.setEnabled(has_selection)
        self._btn_atlas_clear.setEnabled(has_image and bool(self._atlas_manual_cells))
        self._btn_atlas_rescan.setEnabled(has_image)
        self._btn_atlas_restore.setEnabled(has_image and has_removed)
        self._refresh_atlas_split_buttons()

        if combo.currentIndex() >= 0:
            cell = self._selected_atlas_cell()
            for key, value in zip(("x", "y", "width", "height"), cell):
                spin = self._atlas_cell_spins[key]
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
        else:
            for key, value in (("x", 0), ("y", 0), ("width", 1), ("height", 1)):
                spin = self._atlas_cell_spins[key]
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)

    def _on_atlas_cell_selected(self, index: int) -> None:
        self._refresh_atlas_split_buttons()
        if index < 0 or index >= self._atlas_cell_combo.count():
            return
        cell = self._selected_atlas_cell()
        for key, value in zip(
            ("x", "y", "width", "height"), cell
        ):
            spin = self._atlas_cell_spins[key]
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)

    def _selected_atlas_cell(self) -> tuple[int, int, int, int]:
        index = self._atlas_cell_combo.currentIndex()
        if index < len(self._atlas_auto_cells):
            return self._atlas_auto_cells[index]
        return self._atlas_manual_cells[index - len(self._atlas_auto_cells)]

    def _valid_atlas_split_selection(self) -> tuple[int, int, int, int] | None:
        size = self._atlas_image_size()
        index = self._atlas_cell_combo.currentIndex()
        total = len(self._atlas_auto_cells) + len(self._atlas_manual_cells)
        if not self._preview_path or size is None or not 0 <= index < min(total, self._atlas_cell_combo.count()):
            return None
        if index < len(self._atlas_auto_cells) and index >= len(self._atlas_auto_source_cells):
            return None
        x, y, width, height = self._selected_atlas_cell()
        if x < 0 or y < 0 or width < 1 or height < 1 or x + width > size[0] or y + height > size[1]:
            return None
        return x, y, width, height

    def _refresh_atlas_split_buttons(self) -> None:
        cell = self._valid_atlas_split_selection()
        self._btn_atlas_split_vertical.setEnabled(cell is not None and cell[2] >= 2)
        self._btn_atlas_split_horizontal.setEnabled(cell is not None and cell[3] >= 2)
        self._btn_atlas_duplicate.setEnabled(cell is not None)

    def _atlas_geometry_fields_dirty(self, cell: tuple[int, int, int, int]) -> bool:
        for key, value in zip(("x", "y", "width", "height"), cell):
            spin = self._atlas_cell_spins[key]
            if spin.value() != value or spin.lineEdit().text() != spin.textFromValue(spin.value()):
                return True
        return False

    def _duplicate_atlas_cell(self) -> None:
        cell = self._valid_atlas_split_selection()
        if cell is None:
            return
        if self._atlas_geometry_fields_dirty(cell):
            self._status_lbl.setText(
                "Atlas fields have uncommitted changes. Use Update selected before duplicating, "
                "or reset the fields to the selected rectangle's geometry."
            )
            return
        x, y, width, height = cell
        image_width, image_height = self._atlas_image_size()
        candidates = ((x + width, y), (x - width, y),
                      (x, y + height), (x, y - height))
        position = next(((cx, cy) for cx, cy in candidates
                         if 0 <= cx and 0 <= cy and cx + width <= image_width
                         and cy + height <= image_height), None)
        overlap = position is None
        new_x, new_y = position if position is not None else (x, y)
        self._atlas_manual_cells.append((new_x, new_y, width, height))
        self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor(len(self._atlas_auto_cells) + len(self._atlas_manual_cells) - 1)
        self._apply_alpha_vis_to_compare()
        self._refresh_preview_helper_status()
        placement = ("The copy exactly overlaps its source; adjust with Update selected."
                     if overlap else "The copy may overlap other rectangles; adjust with Update selected.")
        if overlap:
            placement += " Placement does not avoid other rectangles."
        self._status_lbl.setText(f"Duplicated selected atlas rectangle as a manual cell (preview only). {placement}")

    def _split_atlas_cell(self, *, vertical: bool) -> None:
        cell = self._valid_atlas_split_selection()
        if cell is None:
            return
        if self._atlas_geometry_fields_dirty(cell):
            self._status_lbl.setText(
                "Atlas fields have uncommitted changes. Use Update selected before splitting, "
                "or reset the fields to the selected rectangle's geometry."
            )
            return
        x, y, width, height = cell
        extent = width if vertical else height
        if extent < 2:
            return
        first = extent // 2
        if vertical:
            halves = [(x, y, first, height), (x + first, y, width - first, height)]
        else:
            halves = [(x, y, width, first), (x, y + first, width, height - first)]
        index = self._atlas_cell_combo.currentIndex()
        if index < len(self._atlas_auto_cells):
            source = self._atlas_auto_source_cells.pop(index)
            key = self._atlas_path_key(self._preview_path)
            self._atlas_auto_edits_by_path.setdefault(key, {}).pop(source, None)
            self._atlas_auto_removed_by_path.setdefault(key, set()).add(source)
            del self._atlas_auto_cells[index]
            manual_index = len(self._atlas_manual_cells)
        else:
            manual_index = index - len(self._atlas_auto_cells)
            del self._atlas_manual_cells[manual_index]
        self._atlas_manual_cells[manual_index:manual_index] = halves
        self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor(len(self._atlas_auto_cells) + manual_index)
        self._apply_alpha_vis_to_compare()
        self._refresh_preview_helper_status()
        self._status_lbl.setText("Split selected atlas rectangle into two manual cells (preview only).")

    def _manual_atlas_cell_from_controls(self) -> tuple[int, int, int, int] | None:
        size = self._atlas_image_size()
        if not self._preview_path or size is None:
            return None
        image_width, image_height = size
        x = self._atlas_cell_spins["x"].value()
        y = self._atlas_cell_spins["y"].value()
        width = self._atlas_cell_spins["width"].value()
        height = self._atlas_cell_spins["height"].value()
        if x + width > image_width or y + height > image_height:
            self._status_lbl.setText("Atlas cell must fit within the current image.")
            return None
        return x, y, width, height

    def _add_manual_atlas_cell(self) -> None:
        cell = self._manual_atlas_cell_from_controls()
        if cell is None:
            return
        self._atlas_manual_cells.append(cell)
        self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor(len(self._atlas_auto_cells) + len(self._atlas_manual_cells) - 1)
        self._apply_alpha_vis_to_compare()

    def _update_manual_atlas_cell(self) -> None:
        index = self._atlas_cell_combo.currentIndex()
        cell = self._manual_atlas_cell_from_controls()
        if cell is None or index < 0 or index >= self._atlas_cell_combo.count():
            return
        if index < len(self._atlas_auto_cells):
            source = self._atlas_auto_source_cells[index]
            key = self._atlas_path_key(self._preview_path)
            edits = self._atlas_auto_edits_by_path.setdefault(key, {})
            removed = self._atlas_auto_removed_by_path.setdefault(key, set())
            edits[source] = cell
            removed.discard(source)
            self._atlas_auto_cells[index] = cell
        else:
            manual_index = index - len(self._atlas_auto_cells)
            self._atlas_manual_cells[manual_index] = cell
            self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor(index)
        self._apply_alpha_vis_to_compare()

    def _remove_manual_atlas_cell(self) -> None:
        index = self._atlas_cell_combo.currentIndex()
        if index < 0 or index >= self._atlas_cell_combo.count():
            return
        if index < len(self._atlas_auto_cells):
            source = self._atlas_auto_source_cells.pop(index)
            key = self._atlas_path_key(self._preview_path)
            self._atlas_auto_edits_by_path.setdefault(key, {}).pop(source, None)
            self._atlas_auto_removed_by_path.setdefault(key, set()).add(source)
            del self._atlas_auto_cells[index]
        else:
            manual_index = index - len(self._atlas_auto_cells)
            del self._atlas_manual_cells[manual_index]
            self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor(
            min(index, len(self._atlas_auto_cells) + len(self._atlas_manual_cells) - 1)
        )
        self._apply_alpha_vis_to_compare()

    def _clear_current_manual_atlas_cells(self) -> None:
        self._atlas_manual_cells = []
        self._save_manual_atlas_cells()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor()
        self._apply_alpha_vis_to_compare()

    def _clear_atlas_edits(self) -> None:
        self._atlas_manual_by_path.clear()
        self._atlas_auto_edits_by_path.clear()
        self._atlas_auto_removed_by_path.clear()
        self._atlas_manual_cells = []
        self._refresh_atlas_cells()
        self._refresh_atlas_editor()
        self._apply_alpha_vis_to_compare()

    def _prune_removed_atlas_edits(self) -> None:
        queued = {
            self._atlas_path_key(self._file_list.item(index).text())
            for index in range(self._file_list.count())
        }
        self._atlas_manual_by_path = {
            path: cells for path, cells in self._atlas_manual_by_path.items()
            if path in queued
        }
        self._atlas_auto_edits_by_path = {
            path: edits for path, edits in self._atlas_auto_edits_by_path.items()
            if path in queued
        }
        self._atlas_auto_removed_by_path = {
            path: removed for path, removed in self._atlas_auto_removed_by_path.items()
            if path in queued
        }

    # ------------------------------------------------------------------
    # ROM / game folder detection
    # ------------------------------------------------------------------

    def _clear_rom_detection(self) -> None:
        self._rom_detection_timer.stop()
        self._rom_detection_paths.clear()
        self._rom_banner.hide()

    def _detect_rom(self, paths: list[str]) -> None:
        """Run ROM detection on *paths* and update the banner (non-blocking)."""
        if not paths:
            return
        try:
            from ..core.rom_detector import detect_from_paths  # noqa: F401 – probe
        except ImportError:
            return

        self._rom_detection_paths = paths[:self._ROM_SCAN_LIMIT]
        self._rom_detection_timer.start()

    def _flush_rom_detection(self) -> None:
        paths = self._rom_detection_paths
        self._rom_detection_paths = []
        self._run_rom_detection(paths)

    def _run_rom_detection(self, paths: list[str]) -> None:
        try:
            from ..core.rom_detector import detect_from_paths
            # Limit the scan for performance when users drop thousands of files.
            # _ROM_SCAN_LIMIT paths are enough to fingerprint any single-game
            # folder while keeping the detection latency below ~50 ms.
            if len(paths) > self._ROM_SCAN_LIMIT:
                logger.debug(
                    "ROM detection limited to first %d of %d paths for performance",
                    self._ROM_SCAN_LIMIT, len(paths),
                )
            scan_paths = paths[:self._ROM_SCAN_LIMIT]
            result = detect_from_paths(scan_paths)
            if result.detected:
                text = result.description()
                if result.cover_art_hint:
                    text += f"  🖼 Cover art: {result.cover_art_hint}"
                self._rom_banner.setText(text)
                self._rom_banner.setAccessibleDescription(text)
                self._rom_banner.show()
            else:
                self._rom_banner.hide()
        except Exception:
            self._rom_banner.hide()

    @staticmethod
    def _clamp_range_label(lo: int, hi: int) -> str:
        """Return a compact clamp range string."""
        return f"{lo}–{hi}"

    def _refresh_finetune_label(self) -> None:
        """Update the live fine-tune params summary label."""
        cmin   = self._clamp_min_spin.value()
        cmax   = self._clamp_max_spin.value()
        lo, hi = min(cmin, cmax), max(cmin, cmax)
        parts  = [f"scale → [{self._clamp_range_label(lo, hi)}]"]
        if self._invert_check.isChecked():
            parts.append("invert=yes")
        self._finetune_params_lbl.setText("  ·  ".join(parts))
        self._refresh_advanced_status()

    @pyqtSlot()
    def _on_finetune_changed(self, *args):
        """Refresh live params label and debounce the compare preview update."""
        self._refresh_finetune_label()
        self._preview_debounce.start()

    def _on_clamp_changed(self, *_args):
        self._set_alpha_profile_manual()
        if not self._updating_quick_range and self._quick_range_combo.currentIndex() != 0:
            self._quick_range_combo.blockSignals(True)
            self._quick_range_combo.setCurrentIndex(0)
            self._quick_range_combo.blockSignals(False)
        self._on_finetune_changed()

    def _on_alpha_parameter_changed(self, *_args):
        self._set_alpha_profile_manual()
        self._on_finetune_changed()

    def _selected_alpha_preset(self):
        name = self._alpha_profile_combo.currentData()
        return self._presets.get_preset(name) if name else None

    def _set_alpha_profile_manual(self):
        if self._alpha_profile_combo.currentIndex() > 0:
            self._alpha_profile_combo.blockSignals(True)
            self._alpha_profile_combo.setCurrentIndex(0)
            self._alpha_profile_combo.blockSignals(False)

    def _apply_alpha_profile(self, index: int):
        if index <= 0:
            return
        preset = self._selected_alpha_preset()
        if preset is None:
            self._set_alpha_profile_manual()
            self._refresh_finetune_label()
            self._preview_debounce.start()
            return
        self._updating_alpha_profile = True
        try:
            for control, value in (
                (self._threshold_spin, preset.threshold),
                (self._clamp_min_spin, preset.clamp_min),
                (self._clamp_max_spin, preset.clamp_max),
            ):
                control.blockSignals(True)
                control.setValue(value)
                control.blockSignals(False)
            for control, value in (
                (self._invert_check, preset.invert),
                (self._binary_cut_check, preset.binary_cut),
            ):
                control.blockSignals(True)
                control.setChecked(value)
                control.blockSignals(False)
            self._quick_range_combo.blockSignals(True)
            self._quick_range_combo.setCurrentIndex(0)
            self._quick_range_combo.blockSignals(False)
        finally:
            self._updating_alpha_profile = False
        self._refresh_finetune_label()
        self._preview_debounce.start()

    def _apply_quick_range(self, index: int):
        value = self._quick_range_combo.itemData(index)
        if value is None:
            self._set_alpha_profile_manual()
            return
        self._set_alpha_profile_manual()
        self._updating_quick_range = True
        try:
            self._clamp_min_spin.blockSignals(True)
            self._clamp_max_spin.blockSignals(True)
            self._clamp_min_spin.setValue(value[0])
            self._clamp_max_spin.setValue(value[1])
        finally:
            self._clamp_min_spin.blockSignals(False)
            self._clamp_max_spin.blockSignals(False)
            self._updating_quick_range = False
        self._on_finetune_changed()

    # ------------------------------------------------------------------
    # Compare preview
    # ------------------------------------------------------------------

    def _build_manual_params(self) -> dict:
        """Return a manual-params dict from the current fine-tune UI controls."""
        return {
            "threshold": self._threshold_spin.value(),
            "invert": self._invert_check.isChecked(),
            "clamp_min": self._clamp_min_spin.value(),
            "clamp_max": self._clamp_max_spin.value(),
            "binary_cut": self._binary_cut_check.isChecked(),
        }


    def _update_compare(self, *args):
        """Start a background load+process to update the before/after comparison."""
        if not self._preview_path:
            return

        # Disconnect the previous loader's signals before replacing it so that
        # a stale thread finishing late cannot overwrite the current result.
        # Also ask the thread to abandon its work so CPU is freed quickly.
        self._stop_preview_loader()
        request_id = self._preview_request_id
        path = self._preview_path

        manual = self._build_manual_params()

        # Attach RGBA adjustments when enabled
        if self._apply_rgb_check.isChecked():
            manual["rgb"] = self._rgba_adjustment_deltas()

        self._compare.set_loading()
        self._preview_loader = _AlphaPreviewLoader(
            self._preview_path, preset=self._selected_alpha_preset(), manual_params=manual
        )
        self._preview_loader.preview_ready.connect(
            lambda before, after: self._apply_preview_result(
                request_id, path, self._on_compare_ready, before, after,
            )
        )
        self._preview_loader.stats_ready.connect(
            lambda before, after: self._apply_preview_result(
                request_id, path, self._on_stats_ready, before, after,
            )
        )
        self._preview_loader.failed.connect(
            lambda error: self._apply_preview_result(
                request_id, path, self._on_compare_failed, error,
            )
        )
        self._preview_loader.start()

    def _apply_preview_result(self, request_id, path, callback, *args) -> None:
        if request_id == self._preview_request_id and path == self._preview_path:
            callback(*args)

    def _stop_preview_loader(self) -> None:
        self._preview_request_id += 1
        loader = self._preview_loader
        self._preview_loader = None
        if loader is None:
            return
        loader.stop()
        for signal in (loader.preview_ready, loader.stats_ready, loader.failed):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        if loader.isRunning():
            self._retired_preview_loaders.add(loader)
            loader.finished.connect(lambda: self._release_preview_loader(loader))
            # The thread may finish between isRunning() and connecting finished.
            if not loader.isRunning():
                self._release_preview_loader(loader)
        else:
            loader.deleteLater()

    def _release_preview_loader(self, loader) -> None:
        if loader in self._retired_preview_loaders:
            self._retired_preview_loaders.remove(loader)
            loader.deleteLater()

    # ------------------------------------------------------------------
    # Alpha visualization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _alpha_vis_overlay(qi: QImage) -> QImage:
        """
        Return a copy of *qi* (Format_ARGB32) with a false-colour heat-map
        blended over the alpha channel, plus compact badges showing dominant
        alpha values without flooding busy previews with overlapping labels.

        Colour key:
          α = 0   → vivid red    (fully transparent)
          α = 128 → yellow       (semi-transparent)
          α = 255 → vivid green  (fully opaque)

        The heat-map is drawn with moderate opacity so the underlying colours
        remain visible while the alpha structure stays legible. Text badges are
        omitted for images smaller than 32 × 32 pixels.
        """
        import numpy as np
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QBrush, QImage as _QI, QPainter, QColor, QFont, QPen

        # Work in Format_ARGB32 so we have direct byte access
        src = qi.convertToFormat(_QI.Format.Format_ARGB32)
        w, h = src.width(), src.height()
        if w == 0 or h == 0:
            return qi

        # Extract raw bytes → ARGB array (Qt stores BGRA in little-endian)
        ptr = src.bits()
        ptr.setsize(h * w * 4)
        arr = np.frombuffer(ptr, dtype=np.uint8).reshape((h, w, 4)).copy()

        # Save the raw alpha channel before we modify the colour channels so
        # the text labels can read the original (unmodified) alpha values.
        alpha_raw = arr[:, :, 3].copy()

        # Qt ARGB32: channels are [B, G, R, A] per pixel
        alpha = alpha_raw.astype(np.float32) / 255.0  # 0.0 … 1.0

        # Heat-map colours (R, G, B):
        #   0.0 → red   (255, 0, 0)
        #   0.5 → yellow (255, 255, 0)
        #   1.0 → green  (0, 255, 0)
        heat_r = np.where(alpha < 0.5,
                          255,
                          np.clip((1.0 - alpha) * 2 * 255, 0, 255)).astype(np.uint8)
        heat_g = np.where(alpha < 0.5,
                          np.clip(alpha * 2 * 255, 0, 255),
                          255).astype(np.uint8)
        heat_b = np.zeros((h, w), dtype=np.uint8)

        # Blend: keep enough of the source visible that image structure does
        # not disappear under the helper overlay.
        blend = 0.58
        source_weight = (1 - blend) * alpha
        arr[:, :, 2] = np.clip(heat_r * blend + arr[:, :, 2] * source_weight, 0, 255).astype(np.uint8)
        arr[:, :, 1] = np.clip(heat_g * blend + arr[:, :, 1] * source_weight, 0, 255).astype(np.uint8)
        arr[:, :, 0] = np.clip(heat_b * blend + arr[:, :, 0] * source_weight, 0, 255).astype(np.uint8)
        # An opaque visualization is needed to show even fully transparent pixels.
        arr[:, :, 3] = 255

        out = _QI(arr.tobytes(), w, h, w * 4, _QI.Format.Format_ARGB32)
        out = out.copy()  # detach from numpy buffer

        # --- Draw alpha-value text labels at region centroids ----------------
        # Only add labels when the image is large enough to be legible.
        _MIN_LABEL_DIM = 32
        if w >= _MIN_LABEL_DIM and h >= _MIN_LABEL_DIM:
            total_px = w * h
            min_fraction = 0.0025  # skip values covering < 0.25% of pixels

            # Pre-filter to only significant values to avoid O(256 * H*W) work
            # on gradient images.  Count pixels per value in one pass.
            val_counts = {int(v): int(c)
                         for v, c in zip(*np.unique(alpha_raw, return_counts=True))
                         if c >= max(1, int(total_px * min_fraction))}
            # Cap the number of values and badges so the overlay stays legible.
            top_vals = sorted(val_counts, key=lambda v: (-val_counts[v], v))[:12]

            # Font size: scale with image size up to a legible cap
            px_size = max(8, min(18, min(w, h) // 12))
            font = QFont()
            font.setPixelSize(px_size)
            font.setBold(True)
            painter = QPainter(out)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            occupied: list[tuple[float, float, float, float]] = []

            def _draw_badge(cx: int, cy: int, text: str, fill: QColor, *, alpha_text: int) -> bool:
                tw = fm.horizontalAdvance(text)
                th = fm.height()
                pad_x = max(4, px_size // 3)
                pad_y = max(2, px_size // 5)
                left = float(max(2, min(w - (tw + pad_x * 2) - 2, cx - (tw + pad_x * 2) / 2)))
                top = float(max(2, min(h - (th + pad_y * 2) - 2, cy - (th + pad_y * 2) / 2)))
                right = left + tw + pad_x * 2
                bottom = top + th + pad_y * 2
                for ox1, oy1, ox2, oy2 in occupied:
                    if not (right < ox1 or left > ox2 or bottom < oy1 or top > oy2):
                        return False
                occupied.append((left, top, right, bottom))
                text_color = QColor(20, 24, 30) if alpha_text >= 168 else QColor(255, 255, 255)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(fill))
                painter.drawRoundedRect(QRectF(left, top, right - left, bottom - top), 4.0, 4.0)
                painter.setPen(QPen(QColor(0, 0, 0, 150), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(left, top, right - left, bottom - top), 4.0, 4.0)
                painter.setPen(QPen(text_color))
                painter.drawText(int(left + pad_x), int(top + pad_y + fm.ascent()), text)
                return True

            # Compact legend so the colour meaning stays visible after the
            # numeric overlay was reduced.
            legend = QRectF(6.0, 6.0, min(178.0, w - 12.0), 34.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 18, 25, 150))
            painter.drawRoundedRect(legend, 6.0, 6.0)
            legend_items = (
                ("α0", QColor(255, 74, 74, 225)),
                ("α128", QColor(255, 211, 77, 225)),
                ("α255", QColor(84, 224, 120, 225)),
            )
            lx = int(legend.left()) + 10
            ly = int(legend.top()) + 10
            swatch_size = 10
            small_font = QFont(font)
            small_font.setPixelSize(max(8, px_size - 2))
            painter.setFont(small_font)
            small_metrics = painter.fontMetrics()
            for text, color in legend_items:
                painter.setBrush(color)
                painter.drawRoundedRect(QRectF(float(lx), float(ly + 2), swatch_size, swatch_size), 2.0, 2.0)
                painter.setPen(QPen(QColor(245, 247, 250)))
                painter.drawText(lx + swatch_size + 5, ly + small_metrics.ascent() + 1, text)
                lx += swatch_size + 5 + small_metrics.horizontalAdvance(text) + 10
            painter.setFont(font)

            for a_val in top_vals:
                mask = alpha_raw == a_val
                px_count = val_counts[a_val]
                text = str(int(a_val))
                ys, xs = np.where(mask)
                if xs.size == 0:
                    continue
                candidate_points = [(int(xs.mean()), int(ys.mean()))]
                target_badges = 2 if px_count > total_px * 0.18 else 1
                sample_count = min(xs.size, max(6, target_badges * 4))
                if sample_count > 1:
                    for idx in np.linspace(0, xs.size - 1, num=sample_count, dtype=int):
                        candidate_points.append((int(xs[idx]), int(ys[idx])))
                fill = QColor(
                    255 if a_val < 128 else max(84, int((255 - a_val) * 2)),
                    255 if a_val >= 128 else min(255, int(a_val * 2)),
                    40,
                    190,
                )
                shown = 0
                for cx, cy in candidate_points:
                    if 0 <= cy < h and 0 <= cx < w and mask[cy, cx] and _draw_badge(cx, cy, text, fill, alpha_text=a_val):
                        shown += 1
                        if shown >= target_badges:
                           break
            painter.end()

        return out

    def _refresh_preview_helper_status(self) -> None:
        if not hasattr(self, "_preview_helper_lbl"):
            return
        if not self._compare.has_images():
            text = (
                "Preview helpers ready: alpha heat-map and atlas overlays will update when a preview loads."
            )
            self._preview_helper_lbl.setText(text)
            self._preview_helper_lbl.setAccessibleDescription(text)
            self._preview_helper_lbl.hide()
            self.queue_status_changed.emit(self.get_queue_status_text())
            return
        parts: list[str] = []
        if self._alpha_vis_check.isChecked():
            parts.append("alpha heat-map on")
        if self._atlas_detect_check.isChecked():
            if self._atlas_error:
                parts.append("atlas scan failed (see log)")
            elif self._atlas_auto_cells:
                parts.append(
                    f"atlas boxes on ({len(self._atlas_auto_cells)} cell"
                    f"{'s' if len(self._atlas_auto_cells) != 1 else ''})"
                )
            elif self._atlas_scan_detected_count:
                parts.append(
                    f"all {self._atlas_scan_detected_count} automatic detections removed"
                )
            else:
                parts.append(
                    "automatic atlas scan is inconclusive (no clear cells; this does not "
                    "confirm there is no atlas; add cells manually or rescan)"
                )
        if self._atlas_manual_cells:
            parts.append(
                f"{len(self._atlas_manual_cells)} manual cell"
                f"{'s' if len(self._atlas_manual_cells) != 1 else ''} retained"
            )
        if not parts:
            self._preview_helper_lbl.setText(
                "Preview helpers off: showing the raw before/after preview."
            )
            self._preview_helper_lbl.hide()
            self.queue_status_changed.emit(self.get_queue_status_text())
            return
        self._preview_helper_lbl.setText("Preview helpers: " + " • ".join(parts) + ".")
        self._preview_helper_lbl.setAccessibleDescription(self._preview_helper_lbl.text())
        self._preview_helper_lbl.show()
        self.queue_status_changed.emit(self.get_queue_status_text())

    @pyqtSlot(bool)
    def _on_alpha_vis_toggled(self, _checked: bool) -> None:
        """Re-apply (or remove) the alpha visualization when the toggle changes."""
        if self._compare.has_images():
            self._apply_alpha_vis_to_compare()
        self._refresh_preview_helper_status()

    def _on_compare_popout(self) -> None:
        """Called when the ⤢ pop-out button is clicked on the compare widget.

        Hides the embedded compare area to free up space, adds a 'Highlight
        Alpha Values' checkbox to the floating dialog, and restores everything
        when the floating dialog is closed.
        """
        dlg = self._compare._popout_dialog
        if dlg is None:
            return

        # Hide the embedded compare area to give room to the rest of the UI.
        self._compare.setVisible(False)
        self._compare_lbl.setVisible(False)
        self._alpha_vis_check.setVisible(False)
        self._atlas_detect_check.setVisible(False)
        self._atlas_edit_toggle.setVisible(False)
        self._atlas_manual_widget.setVisible(False)
        self._preview_hint_lbl.setVisible(False)
        self._preview_helper_lbl.setVisible(False)
        self._before_stats_lbl.setVisible(False)
        self._after_stats_lbl.setVisible(False)
        self._btn_dock_back.setVisible(True)

        # Collapse the compare panel in the splitter so the controls panel
        # expands to fill the reclaimed space (item 27).
        if hasattr(self, "_left_vsplit"):
            current = self._left_vsplit.sizes()
            if current and len(current) == 2:
                self._left_vsplit_normal_sizes = current[:]
                total = current[0] + current[1]
                # Give controls panel all space except enough for the dock button
                dock_h = max(self._btn_dock_back.minimumSizeHint().height(), 38)
                self._left_vsplit.setSizes([total - dock_h, dock_h])

        # Restore everything when the floating dialog is closed.
        dlg.finished.connect(self._on_compare_docked_back)

        from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QPushButton as _QPB, QWidget as _QW
        # Top row: preview helper checkboxes + Dock Back button
        row_w = _QW(dlg)
        row = QHBoxLayout(row_w)
        row.setContentsMargins(4, 4, 4, 4)
        chk = QCheckBox("🎨  Highlight Alpha Values", row_w)
        chk.setChecked(self._alpha_vis_check.isChecked())
        chk.setToolTip(self._alpha_vis_check.toolTip())
        row.addWidget(chk)
        atlas_chk = QCheckBox("🗺  Detect Atlas", row_w)
        atlas_chk.setChecked(self._atlas_detect_check.isChecked())
        atlas_chk.setToolTip(self._atlas_detect_check.toolTip())
        row.addWidget(atlas_chk)
        row.addStretch(1)
        # Redock button inside the dialog so users can re-dock from within it.
        btn_dock = _QPB("⇙  Redock", row_w)
        btn_dock.setObjectName("popoutBtn")
        btn_dock.setProperty("previewOverlay", True)
        btn_dock.setAccessibleName("Redock preview")
        btn_dock.setToolTip(
            "Close this floating window and redock the preview back into the main panel."
        )
        btn_dock.clicked.connect(self._on_dock_back_clicked)
        row.addWidget(btn_dock)
        # The dialog layout is a QVBoxLayout; insert the top row before
        # the compare widget (index 0) so it appears at the top.
        dlg.layout().insertWidget(0, row_w)

        # Hide the pop-out button inside the dialog's compare widget to prevent
        # infinite pop-outs (clicking it would create another dialog).
        pop_compare = None
        for child in dlg.findChildren(type(self._compare)):
            pop_compare = child
            break
        if pop_compare is not None:
            pop_compare.hide_popout_button()

        def _toggle(checked: bool) -> None:
            # Keep the main checkbox in sync.
            self._alpha_vis_check.setChecked(checked)
            if pop_compare is not None and pop_compare.has_images():
                self._apply_alpha_vis_to_widget(pop_compare)

        def _toggle_atlas(checked: bool) -> None:
            self._atlas_detect_check.setChecked(checked)
            if pop_compare is not None and pop_compare.has_images():
                self._apply_alpha_vis_to_widget(pop_compare)

        chk.toggled.connect(_toggle)
        atlas_chk.toggled.connect(_toggle_atlas)
        # Also keep pop-out in sync when main checkbox changes.
        def _sync_alpha(checked: bool) -> None:
            chk.setChecked(checked)
            if pop_compare is not None and pop_compare.has_images():
                self._apply_alpha_vis_to_widget(pop_compare)

        def _sync_atlas(checked: bool) -> None:
            atlas_chk.setChecked(checked)
            if pop_compare is not None and pop_compare.has_images():
                self._apply_alpha_vis_to_widget(pop_compare)

        self._alpha_vis_check.toggled.connect(_sync_alpha)
        self._atlas_detect_check.toggled.connect(_sync_atlas)

        def _disconnect_helpers(_result) -> None:
            self._alpha_vis_check.toggled.disconnect(_sync_alpha)
            self._atlas_detect_check.toggled.disconnect(_sync_atlas)

        dlg.finished.connect(_disconnect_helpers)

    def _on_compare_docked_back(self) -> None:
        """Restore the embedded compare area after the floating dialog is closed."""
        self._compare.setVisible(True)
        self._compare_lbl.setVisible(True)
        self._alpha_vis_check.setVisible(True)
        self._atlas_detect_check.setVisible(True)
        self._atlas_edit_toggle.setVisible(True)
        self._atlas_manual_widget.setVisible(self._atlas_edit_toggle.isChecked())
        self._preview_hint_lbl.setVisible(True)
        self._before_stats_lbl.setVisible(True)
        self._after_stats_lbl.setVisible(True)
        self._btn_dock_back.setVisible(False)
        # Restore the splitter sizes so the compare panel is fully visible again.
        if hasattr(self, "_left_vsplit") and hasattr(self, "_left_vsplit_normal_sizes"):
            self._left_vsplit.setSizes(self._left_vsplit_normal_sizes)
        self._refresh_preview_helper_status()

    def _on_dock_back_clicked(self) -> None:
        """Close the floating pop-out dialog and dock the preview back."""
        dlg = self._compare._popout_dialog
        if dlg is not None:
            dlg.close()
        else:
            # Dialog already gone; just restore the UI
            self._on_compare_docked_back()

    def _apply_alpha_vis_to_compare(self) -> None:
        """Apply the alpha heat-map overlay and/or atlas overlay to the current compare images."""
        self._apply_alpha_vis_to_widget(self._compare)

    def _apply_alpha_vis_to_widget(self, widget) -> None:
        before_raw = widget.before_image()
        after_raw = widget.after_image()
        if before_raw is None or after_raw is None:
            return
        if self._alpha_vis_check.isChecked():
            before_img = self._alpha_vis_overlay(before_raw)
            after_img = self._alpha_vis_overlay(after_raw)
        else:
            before_img = before_raw
            after_img = after_raw
        # Apply atlas overlay on top if detect atlas is checked (item 11)
        if ((self._atlas_detect_check.isChecked() or self._atlas_manual_cells)
                and self._atlas_cells):
            before_img = self._draw_atlas_overlay(before_img)
            after_img = self._draw_atlas_overlay(after_img)
        widget.set_before(before_img, store_raw=False, stop_movie=False)
        widget.set_after(after_img, store_raw=False)
        self._refresh_preview_helper_status()

    def _draw_atlas_overlay(self, img: "QImage") -> "QImage":
        """Draw colored bounding boxes for detected atlas cells onto *img* (item 11)."""
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QBrush, QPainter, QPen, QColor, QFont
        result = img.copy()
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Cyan/teal boxes with a drop shadow for visibility
        shadow_pen = QPen(QColor(0, 0, 0, 100), 3)
        box_pen = QPen(QColor(0, 220, 255, 230), 2)
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        for idx, (bx, by, bw, bh) in enumerate(self._atlas_cells, start=1):
            painter.setPen(shadow_pen)
            painter.drawRect(bx + 1, by + 1, bw, bh)
            painter.setPen(box_pen)
            painter.drawRect(bx, by, bw, bh)
            label = f"#{idx}"
            label_w = metrics.horizontalAdvance(label) + 10
            label_h = metrics.height() + 4
            label_rect = QRectF(float(bx + 3), float(max(3, by + 3)), float(label_w), float(label_h))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(0, 220, 255, 215)))
            painter.drawRoundedRect(label_rect, 4.0, 4.0)
            painter.setPen(QPen(QColor(14, 18, 24)))
            painter.drawText(
                int(label_rect.left()) + 5,
                int(label_rect.top()) + 2 + metrics.ascent(),
                label,
            )
        painter.end()
        return result

    @pyqtSlot(bool)
    def _on_atlas_detect_toggled(self, checked: bool) -> None:
        """Detect atlas cells and update the preview overlay (item 11)."""
        self._atlas_error = False
        if not checked:
            self._atlas_auto_cells = []
            self._atlas_auto_source_cells = []
            self._atlas_scan_detected_count = 0
            self._clear_atlas_evidence()
            self._refresh_atlas_cells()
            self._refresh_atlas_editor()
            self._apply_alpha_vis_to_compare()
            self._refresh_preview_helper_status()
            return
        raw = self._compare.before_image()
        if raw is None or raw.isNull():
            self._clear_atlas_evidence()
            self._refresh_preview_helper_status()
            return
        try:
            import numpy as np
            from ..core.alpha_processor import capture_atlas_evidence, detect_atlas_cells
            self._atlas_auto_cells = []
            src = raw.convertToFormat(QImage.Format.Format_ARGB32)
            w, h = src.width(), src.height()
            if w == 0 or h == 0:
                self._clear_atlas_evidence()
                return
            ptr = src.bits()
            ptr.setsize(h * w * 4)
            bgra = np.frombuffer(ptr, dtype=np.uint8).reshape((h, w, 4))
            alpha = bgra[:, :, 3].copy()
            with capture_atlas_evidence() as evidence:
                detected = detect_atlas_cells(
                    alpha,
                    min_size=self._atlas_min_size_spin.value(),
                    alpha_threshold=self._atlas_threshold_spin.value(),
                    seam_tolerance=self._atlas_tolerance_spin.value() / 100.0,
                    rgb=bgra[:, :, [2, 1, 0]] if self._atlas_opaque_check.isChecked() else None,
                )
            self._atlas_scan_detected_count = len(detected)
            self._atlas_evidence_text = (
                self._summarize_atlas_evidence(detected) if detected else
                "Last automatic scan evidence: 0 detected rectangles; the scan is inconclusive, "
                "not proof that there is no atlas."
            ) + " " + self._format_atlas_candidates(evidence)
            self._atlas_scan_settings = self._atlas_settings_snapshot()
            self._refresh_atlas_evidence()
            path_key = self._atlas_path_key(self._preview_path) if self._preview_path else None
            edits = self._atlas_auto_edits_by_path.get(path_key, {}) if path_key else {}
            removed = self._atlas_auto_removed_by_path.get(path_key, set()) if path_key else set()
            self._atlas_auto_source_cells = [
                cell for cell in detected if cell not in removed
            ]
            self._atlas_auto_cells = [
                edits.get(cell, cell) for cell in self._atlas_auto_source_cells
            ]
        except Exception:
            logger.exception("Atlas detection failed")
            self._atlas_auto_cells = []
            self._atlas_auto_source_cells = []
            self._atlas_scan_detected_count = 0
            self._clear_atlas_evidence()
            self._refresh_atlas_cells()
            self._atlas_error = True
            self._status_lbl.setText("Atlas detection failed; see the log for details.")
            self._log_msg("⚠ Atlas detection failed; see the application log for details.")
            self._refresh_atlas_editor()
            self._apply_alpha_vis_to_compare()
            self._refresh_preview_helper_status()
            return
        self._refresh_atlas_cells()
        self._refresh_atlas_editor()
        if not self._atlas_auto_cells:
            if self._atlas_scan_detected_count:
                self._status_lbl.setText(
                    f"🗺 All {self._atlas_scan_detected_count} automatic detections are "
                    "removed for this image; matching removals are kept on rescan."
                )
            else:
                self._status_lbl.setText(
                    "🗺 Automatic atlas scan is inconclusive: no clear cells were found. "
                    "This does not mean the image has no atlas; add cells manually or rescan "
                    "with the opaque-grid fallback for suitable regular grids."
                )
            self._apply_alpha_vis_to_compare()
            self._refresh_preview_helper_status()
            return
        n = len(self._atlas_auto_cells)
        self._status_lbl.setText(f"🗺 Atlas detected: {n} sprite cell{'s' if n != 1 else ''} found.")
        self._apply_alpha_vis_to_compare()
        self._refresh_preview_helper_status()

    def _rescan_atlas(self) -> None:
        """Rerun automatic detection while retaining per-image rectangle decisions."""
        if not self._atlas_detect_check.isChecked():
            self._atlas_detect_check.setChecked(True)
        else:
            self._on_atlas_detect_toggled(True)
        if not self._atlas_error and self._preview_path and self._atlas_scan_settings is not None:
            no_matches = not self._atlas_scan_detected_count
            self._status_lbl.setText(
                "Atlas rescan complete: fresh automatic results replace the previous scan; "
                + (
                    (
                        "no clear cells were found (inconclusive, not proof there is no atlas); "
                        if no_matches else
                        "all detected rectangles are currently removed; "
                    )
                    if not self._atlas_auto_cells else ""
                )
                + "matching edits/removals and all manual cells for this image are retained."
            )

    def _restore_removed_atlas_cells(self) -> None:
        """Restore automatically detected cells suppressed for the current image."""
        key = self._atlas_path_key(self._preview_path) if self._preview_path else None
        removed = self._atlas_auto_removed_by_path.get(key, set()) if key else set()
        if not removed or self._atlas_image_size() is None:
            return
        self._atlas_auto_removed_by_path.pop(key, None)
        self._rescan_atlas()
        if self._atlas_error:
            self._atlas_auto_removed_by_path[key] = removed
        else:
            unmatched = removed.difference(self._atlas_auto_source_cells)
            if unmatched:
                self._atlas_auto_removed_by_path[key] = unmatched
            restored_count = len(removed) - len(unmatched)
            self._status_lbl.setText(
                f"Restored {restored_count} matching automatic detection"
                f"{'' if restored_count == 1 else 's'}; "
                f"{len(unmatched)} unmatched suppression record"
                f"{'' if len(unmatched) == 1 else 's'} kept. "
                "Manual cells and other edits were retained and may overlap restored detections."
            )
        self._refresh_atlas_editor()

    def _on_compare_context_menu(self, pos) -> None:
        """Right-click on the compare preview: offer to copy detected alpha zones
        to the Selective Alpha tool via the ``zone_masks_shared`` signal.

        The context menu is only shown when the alpha visualization overlay is
        active *and* a preview image is available, so users see the zones they
        are about to copy.
        """
        import numpy as np
        from ..core.selective_alpha_processor import detect_alpha_zones

        raw = self._compare.before_image()
        if raw is None:
            return

        # Convert the stored raw QImage to a numpy RGBA array for zone analysis.
        src = raw.convertToFormat(QImage.Format.Format_ARGB32)
        w, h = src.width(), src.height()
        if w == 0 or h == 0:
            return
        ptr = src.bits()
        ptr.setsize(h * w * 4)
        # Qt ARGB32 LE stores bytes as [B, G, R, A]; alpha is always index 3.
        bgra = np.frombuffer(ptr, dtype=np.uint8).reshape((h, w, 4)).copy()

        zones = detect_alpha_zones(bgra)

        menu = QMenu(self)

        if not zones:
            no_act = menu.addAction("No distinct alpha zones detected in this image")
            no_act.setEnabled(False)
            menu.addSeparator()
            menu.addAction(
                "Hint: enable 'Highlight Alpha Values' to see the zone structure"
            ).setEnabled(False)
        else:
            total_px = w * h
            copy_all = menu.addAction(
                f"📋 Copy all {len(zones)} detected zone(s) → Alpha Painter"
            )
            copy_all.setToolTip(
                "Sends all detected alpha-value zones to Alpha Painter.\n"
                "The app switches to the Alpha Painter tab automatically.\n"
                "Use 'Import Shared Zones to Canvas' or 'Save Shared Zones → Full Zone Layout Slot' there."
            )
            copy_all.triggered.connect(lambda: self.zone_masks_shared.emit(zones))

            menu.addSeparator()
            menu.addAction("Copy single zone → Alpha Painter clipboard:").setEnabled(False)
            for idx, (alpha_val, bool_mask) in enumerate(zones):
                pct = round(bool_mask.sum() / max(total_px, 1) * 100, 1)
                act = menu.addAction(
                    f"   📋 Zone {idx + 1}:  α = {alpha_val}  ({pct}% of pixels)"
                )
                act.setToolTip(
                    f"Send Zone {idx + 1} (α={alpha_val}) directly to the Alpha Painter\n"
                    "zone clipboard. The app switches there automatically.\n"
                    "Use 'Paste Mask' on any zone to apply it immediately."
                )
                # Capture loop variables explicitly to avoid late-binding closure issues.
                def _make_single_zone_handler(av, bm):
                    def _handler():
                        self.zone_masks_shared.emit([(av, bm)])
                    return _handler
                act.triggered.connect(_make_single_zone_handler(alpha_val, bool_mask))

        menu.exec(self._compare.mapToGlobal(pos))

    @pyqtSlot(QImage, QImage)
    def _on_compare_ready(self, before_qi: QImage, after_qi: QImage):
        # Store the raw (unmodified) images so the vis toggle can toggle on/off
        # without needing to re-run the background worker.
        self._compare.store_raw_images(before_qi, after_qi)
        self._refresh_atlas_editor()
        # Re-detect atlas if the checkbox is still checked from previous run
        if self._atlas_detect_check.isChecked():
            self._on_atlas_detect_toggled(True)
        else:
            self._atlas_auto_cells = []
            self._atlas_auto_source_cells = []
            self._atlas_scan_detected_count = 0
            self._clear_atlas_evidence()
            self._refresh_atlas_cells()
        self._apply_alpha_vis_to_compare()
        self._refresh_preview_helper_status()
        # Notify main window so it can play the preview sound (opt-in, off by default)
        self.preview_refreshed.emit()

    @pyqtSlot(dict, dict)
    def _on_stats_ready(self, before: dict, after: dict):
        self._compare.set_stats(before, after)
        # Update the side stat panels with formatted channel values
        def _panel_text(label: str, s: dict) -> str:
            if not s:
                return ""
            pct = s.get("percent_nonzero", None)
            pct_line = f"vis%<br><b>{pct}%</b><br>" if pct is not None else ""
            distribution = ""
            for name in ("transparent", "partial", "opaque"):
                count, percent = s.get(f"{name}_count"), s.get(f"{name}_percent")
                if count is not None and percent is not None:
                    formatted_count = f"{count:,}".replace(",", ",\u200b")
                    distribution += f"{name.capitalize()}<br><b>{formatted_count} ({percent:.1f}%)</b><br>"
            histogram = s.get("histogram")
            histogram_line = ""
            if histogram is not None and len(histogram) == 256:
                bins = [sum(histogram[start:start + 32]) for start in range(0, 256, 32)]
                peak = max(bins)
                bars = "".join(
                    "·" if not count else "▁▂▃▄▅▆▇█"[(count * 7 + peak - 1) // peak]
                    for count in bins
                )
                histogram_line = (
                    f"Histogram<br>0–127<br>{bars[:4]}<br>"
                    f"128–255<br>{bars[4:]}<br>"
                )
            return (
                f"<b>{label}</b><br>"
                f"min<br><b>{s['min']}</b><br>"
                f"max<br><b>{s['max']}</b><br>"
                f"mean<br><b>{s['mean']:.1f}</b><br>"
                f"{pct_line}"
                f"{distribution}{histogram_line}"
            )
        for label, title, stats in (
            (self._before_stats_lbl, "BEFORE", before),
            (self._after_stats_lbl, "AFTER", after),
        ):
            label.setText(_panel_text(title, stats))
            histogram = stats.get("histogram") if stats else None
            tooltip = ""
            if histogram is not None and len(histogram) == 256:
                bins = [sum(histogram[start:start + 16]) for start in range(0, 256, 16)]
                peak = max(bins)
                ranges = [
                    f"{start}–{start + 15}: {count} "
                    + ("█" * ((count * 8 + peak - 1) // peak) if count else "·")
                    for start, count in zip(range(0, 256, 16), bins)
                ]
                summary = [
                    f"{name.capitalize()}: {stats[f'{name}_count']} pixels "
                    f"({stats[f'{name}_percent']:.1f}%)"
                    for name in ("transparent", "partial", "opaque")
                    if f"{name}_count" in stats and f"{name}_percent" in stats
                ]
                tooltip = (
                    f"{title.capitalize()} alpha histogram: bars show relative pixel counts "
                    "in 32-value ranges from left to right, 0 to 255. "
                    "Detailed counts and bars per 16-value range "
                    "(0 is transparent, 255 is opaque):\n"
                    + "\n".join(summary + ranges)
                )
            label.setToolTip(tooltip)
            label.setAccessibleDescription(tooltip)

    @pyqtSlot(str)
    def _on_compare_failed(self, err: str):
        self._compare.clear()
        self._before_stats_lbl.setText("")
        self._after_stats_lbl.setText("")
        for label in (self._before_stats_lbl, self._after_stats_lbl):
            label.setToolTip("")
            label.setAccessibleDescription("")
        self._atlas_auto_cells = []
        self._atlas_auto_source_cells = []
        self._atlas_scan_detected_count = 0
        self._clear_atlas_evidence()
        self._refresh_atlas_cells()
        self._refresh_atlas_editor()
        self._refresh_preview_helper_status()
        self._log_msg(f"⚠ Preview failed: {err.splitlines()[0]}")

    # ------------------------------------------------------------------
    # Output dir
    # ------------------------------------------------------------------

    def _browse_out_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Output Folder")
        if folder:
            self._out_dir_edit.setText(folder)
            self.output_dir_changed.emit(folder)

    def set_output_dir(self, path: str) -> None:
        """Set the output directory from an external source without emitting output_dir_changed."""
        self._out_dir_edit.blockSignals(True)
        self._out_dir_edit.setText(path)
        self._out_dir_edit.blockSignals(False)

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

        expanded = collect_files(files, recursive=self._recursive_check.isChecked())
        if not expanded:
            QMessageBox.information(self, "No Files", "No supported image files found.")
            return

        # Log the action for crash reporting
        try:
            from main import log_action
            log_action(f"Alpha tool: started processing {len(expanded)} file(s)")
        except Exception:
            pass

        manual = self._build_manual_params()
        preset = self._selected_alpha_preset()
        if self._apply_rgb_check.isChecked():
            manual["rgb"] = self._rgba_adjustment_deltas()

        out_dir = self._out_dir_edit.text().strip() or None
        suffix = self._suffix_edit.text().strip()

        # Determine a common root directory for relative path preservation.
        # When an output_dir is set and files come from multiple subdirectories,
        # this allows AlphaWorker to mirror the source tree so that same-named
        # files from different subdirs never overwrite each other.
        input_root = None
        if len(expanded) > 1:
            try:
                dirs = [os.path.dirname(f) for f in expanded]
                input_root = os.path.commonpath(dirs)
            except ValueError:
                pass

        # Remember for history recording in _on_finished
        self._last_run_files = expanded
        self._last_run_preset = preset.name if preset else "manual"

        self._log.clear()
        self._progress.setValue(0)
        self._stop_requested = False
        self._batch_outputs.clear()
        self._btn_run.setEnabled(False)
        self._btn_stop.setEnabled(True)
        self._btn_undo_batch.setVisible(False)
        self._status_lbl.setText("Processing…")
        self._spinner_idx = 0
        self._spinner_timer.start()
        self._batch_start_time = time.monotonic()
        self._batch_total = len(expanded)
        # Notify main window so it can play the process-start sound
        self.processing_started.emit()

        # Clean up any previous backup dir
        if self._last_backup_dir and os.path.isdir(self._last_backup_dir):
            try:
                shutil.rmtree(self._last_backup_dir, ignore_errors=True)
            except Exception:
                pass
        self._last_backup_pairs = []
        self._last_backup_dir = ""

        # Create a temporary backup dir for in-place processing (item 10)
        backup_dir = None
        if (suffix == "") and (not out_dir):
            try:
                backup_dir = tempfile.mkdtemp(prefix="alpha_undo_")
                self._last_backup_dir = backup_dir
            except Exception:
                backup_dir = None

        # Disconnect the previous worker's signals before replacing it to
        # prevent the signal connection table from growing across multiple
        # run → stop → run cycles in a long session.
        if self._worker is not None:
            try:
                self._worker.progress.disconnect()
                self._worker.file_done.disconnect()
                self._worker.finished.disconnect()
                self._worker.backup_manifest.disconnect()
                self._worker.output_manifest.disconnect()
            except RuntimeError:
                pass  # already disconnected

        self._worker = AlphaWorker(
            files=expanded,
            preset=preset,
            manual_params=manual,
            output_dir=out_dir,
            input_root=input_root,
            overwrite=(suffix == ""),
            suffix=suffix,
            backup_dir=backup_dir,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.file_done.connect(self._on_file_done)
        self._worker.finished.connect(self._on_finished)
        self._worker.backup_manifest.connect(self._on_backup_manifest)
        self._worker.output_manifest.connect(self._on_output_manifest)
        self._worker.start()

    def _stop(self):
        if self._worker and self._btn_stop.isEnabled():
            self._stop_requested = True
            self._worker.stop()
            self._btn_stop.setEnabled(False)
            self._status_lbl.setText("Stopping…")

    # ------------------------------------------------------------------
    # Worker slots
    # ------------------------------------------------------------------

    @pyqtSlot(list)
    def _on_backup_manifest(self, pairs: list) -> None:
        """Receive the list of (original, backup) pairs from the worker (item 10)."""
        self._last_backup_pairs = list(pairs)

    def _on_undo_batch(self) -> None:
        """Restore original files from the last in-place batch backup (item 10)."""
        if not self._last_backup_pairs:
            QMessageBox.information(self, "Nothing to Undo",
                                    "No backup available for the last batch.")
            return
        count = len(self._last_backup_pairs)
        reply = QMessageBox.question(
            self, "Undo Last Batch",
            f"Restore {count} file(s) from the last backup?\n"
            "The processed files will be replaced with their originals.\n"
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        restored = 0
        errors = []
        for orig, bk in self._last_backup_pairs:
            try:
                shutil.copy2(bk, orig)
                restored += 1
            except Exception as exc:
                errors.append(f"{Path(orig).name}: {exc}")
        # Clean up backup dir
        if self._last_backup_dir and os.path.isdir(self._last_backup_dir):
            try:
                shutil.rmtree(self._last_backup_dir, ignore_errors=True)
            except Exception:
                pass
        self._last_backup_pairs = []
        self._last_backup_dir = ""
        self._btn_undo_batch.setVisible(False)
        # Report result
        msg = f"Restored {restored}/{count} file(s)."
        if errors:
            msg += "\n\nErrors:\n" + "\n".join(errors[:10])
        QMessageBox.information(self, "Undo Complete", msg)
        # Refresh the compare preview
        if self._preview_path:
            self._update_compare()

    @pyqtSlot(int, int, str)
    def _on_progress(self, current: int, total: int, path: str):
        from ._ui_utils import format_eta
        pct = int(current / max(total, 1) * 100)
        self._progress.setValue(pct)
        elapsed = time.monotonic() - self._batch_start_time
        eta_str = format_eta(current, total, elapsed)
        file_name = Path(path).name
        action = "Stopping…" if self._stop_requested else "Processing"
        self._status_lbl.setText(
            f"{action} {current + 1}/{total}: {file_name}{eta_str}"
        )
        # Update window title so the progress is visible in the taskbar
        win = self.window()
        if win is not None:
            win.setWindowTitle(
                f"[{pct}%] {action} {current + 1}/{total}: {file_name}"
            )

    @pyqtSlot(str, bool, str)
    def _on_file_done(self, src: str, ok: bool, msg: str):
        icon = "✔" if ok else "✘"
        name = Path(src).name
        if ok and msg:
            # Success but with a warning (e.g. JPEG/BMP discards alpha).
            self._log_msg(f"{icon} {name}  ⚠ {msg}")
        elif ok:
            self._log_msg(f"{icon} {name}")
        else:
            self._log_msg(f"{icon} {name}" + (f"  →  {msg.splitlines()[-1] if msg else ''}"))

    @pyqtSlot(dict)
    def _on_output_manifest(self, outputs: dict) -> None:
        self._batch_outputs = outputs

    @pyqtSlot(int, int)
    def _on_finished(self, success: int, errors: int):
        from ._ui_utils import batch_completion_summary
        self._spinner_timer.stop()
        self._btn_run.setText("▶  Process  [F5]")
        progress, status = batch_completion_summary(
            success, errors, self._batch_total, self._stop_requested,
        )
        self._progress.setValue(progress)
        self._btn_run.setEnabled(True)
        self._btn_stop.setEnabled(False)
        self._status_lbl.setText(status)
        self._log_msg(f"─── {status} ───")
        # Show "Undo Last Batch" button when a backup was created (item 10)
        if self._last_backup_pairs and success > 0:
            self._btn_undo_batch.setVisible(True)
            self._btn_undo_batch.setText(
                f"↩  Undo Last Batch  ({len(self._last_backup_pairs)} files)"
            )
        # Restore the window title after processing
        try:
            from ..version import __version__, APP_NAME
        except Exception:
            try:
                from src.version import __version__, APP_NAME  # type: ignore[no-redef]
            except Exception:
                __version__ = ""
                APP_NAME = "FORMATOMANCER: Alpha & Media Alchemy"
        win = self.window()
        if win is not None:
            ver_str = f"  v{__version__}" if __version__ else ""
            win.setWindowTitle(
                f"🐼 {APP_NAME}{ver_str}"
            )
        # Refresh compare for currently selected file to show the processed result
        if self._preview_path and success > 0:
            self._update_compare()

        # Record in history
        _last_files = getattr(self, "_last_run_files", [])
        entry = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "preset": getattr(self, "_last_run_preset", "manual"),
            "file_count": len(_last_files),
            "success": success,
            "errors": errors,
            "stopped": self._stop_requested or success + errors < self._batch_total,
            "not_processed": max(0, self._batch_total - success - errors),
            "files": [Path(f).name for f in _last_files[:10]],
            # Store first file path for thumbnail display (item 9)
            "first_file": str(_last_files[0]) if _last_files else "",
        }
        if self._settings.get("history_track_alpha", True):
            self._settings.add_alpha_history(entry)
        # Notify main window so processing-based theme unlocks can fire
        if success > 0:
            self.processing_done.emit(success)
            # Emit first_alpha_fix signal the very first time processing succeeds
            if not self._settings.get("alpha_fix_done_once", False):
                self._settings.set("alpha_fix_done_once", True)
                self.first_alpha_fix.emit()
            # Offer to delete the original source files when output is separate.
            if not errors and success == self._batch_total:
                from ._ui_utils import verified_originals
                originals = verified_originals(self._batch_outputs)
                if originals:
                    self._offer_delete_originals(originals, len(originals))
        if errors > 0:
            self.processing_error.emit(errors)

    @pyqtSlot(str, str)
    def _on_thumbnail_failed(self, path: str, reason: str) -> None:
        name = os.path.basename(path) or path
        short_reason = reason.splitlines()[0].strip() if reason else "thumbnail generation failed"
        self._log_msg(f"⚠ Thumbnail skipped for {name} — {short_reason}")

    def _log_msg(self, msg: str):
        """Append a message to the log with colour coding (item 36/37)."""
        stripped = msg.strip()
        if stripped.startswith(("✔", "✅")):
            color = "#4caf50"
        elif stripped.startswith(("✘", "❌", "⚠")):
            color = "#f44336" if stripped.startswith(("✘", "❌")) else "#ff9800"
        elif stripped.startswith("───"):
            color = "#888"
        elif stripped.startswith(("📁", "Output")):
            color = "#64b5f6"
        else:
            color = ""
        if color:
            import html as _html
            escaped = _html.escape(msg)
            self._log.append(f'<span style="color:{color};">{escaped}</span>')
        else:
            self._log.append(msg)
        sb = self._log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _tick_spinner(self) -> None:
        """Advance the spinner animation on the run button by one frame."""
        frame = self._spinner_frames[self._spinner_idx % len(self._spinner_frames)]
        self._btn_run.setText(f"{frame}  Processing…")
        self._spinner_idx += 1

    def _offer_delete_originals(self, source_files: list, success_count: int) -> None:
        """Ask the user whether to delete the original source files.

        Only called after a batch that produced separate output files (i.e. a
        filename suffix or a different output directory was configured).
        """
        n = len(source_files)
        if n == 0:
            return
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Original Files?")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(
            f"Processing finished with {success_count} file(s) completed successfully.\n\n"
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
