"""
preview_pane.py – image preview components.

• ImagePreviewPane   – compact thumbnail + metadata panel (used by Converter tab).
• BeforeAfterWidget  – side-by-side comparison with a draggable divider
                       (used by Alpha & RGBA Adjuster tab).

All image loading is done in background QThreads so the UI is never blocked.
"""
import os
import weakref
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QObject, QRect, QSize, QTimer, QEvent, pyqtSignal, pyqtSlot
try:
    from PyQt6.QtGui import (
        QPainter, QPen, QBrush, QFont, QFontMetrics,
        QPixmap, QImage, QColor, QMovie,
    )
except (ImportError, OSError, RuntimeError):
    class _QtFallbackObject:
        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, *args, **kwargs):
            return self

        def __getattr__(self, _name):
            return self

    class QColor(_QtFallbackObject):
        def __init__(self, value="#000000", *args, **kwargs):
            super().__init__()
            self._value = str(value)

        def name(self):
            return self._value.lower()

        def __eq__(self, other):
            if hasattr(other, "name"):
                try:
                    return self.name() == other.name()
                except Exception:
                    return False
            return str(self._value) == str(other)

        @classmethod
        def fromHsv(cls, *args, **kwargs):
            return cls(f"hsv:{args!r}:{kwargs!r}")

    class QImage(_QtFallbackObject):
        class Format:
            Format_RGBA8888 = 0

        def __init__(self, *args, **kwargs):
            super().__init__()
            self.width = args[1] if len(args) > 1 else 0
            self.height = args[2] if len(args) > 2 else 0

        def copy(self):
            return self

    class QPixmap(_QtFallbackObject):
        def __init__(self, *args, **kwargs):
            super().__init__()

        @classmethod
        def fromImage(cls, _img):
            return cls()

        def copy(self):
            return self

    class QPainter(_QtFallbackObject):
        class RenderHint:
            Antialiasing = 0

    class QPen(_QtFallbackObject):
        pass

    class QBrush(_QtFallbackObject):
        pass

    class QFont(_QtFallbackObject):
        pass

    class QFontMetrics(_QtFallbackObject):
        def horizontalAdvance(self, text):
            return len(str(text)) * 8

        def height(self):
            return 12

    class QMovie(_QtFallbackObject):
        def __init__(self, *args, **kwargs):
            super().__init__()
            self._started = False

        def start(self):
            self._started = True

        def stop(self):
            self._started = False

        def currentPixmap(self):
            return QPixmap()

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QSizePolicy, QFrame,
    QPushButton, QHBoxLayout, QDialog, QStyle, QStyleOptionButton, QMenu, QApplication,
)

_UNDOCK_TOOLTIP = (
    "Undock the preview into a separate floating window.\n"
    "The embedded preview stays available here while the floating window is open.\n"
    "Click ⇙ Redock (or close the floating window) to return to the embedded preview."
)

_REDOCK_TOOLTIP = (
    "Redock the preview back into the main panel.\n"
    "Closes the floating window and restores the embedded preview."
)


# ---------------------------------------------------------------------------
# Floating zoom overlay reused by preview widgets
# ---------------------------------------------------------------------------

class _ZoomOverlayBar(QFrame):
    """Compact themed zoom control bar (－ / ⊡ / ＋).

    Create as a *child* of the widget it should float over, then call
    ``reposition(parent_size)`` in the parent's ``resizeEvent`` to keep it
    pinned to the top-right corner.
    """

    def __init__(self, zoom_in_cb, zoom_out_cb, zoom_fit_cb, parent=None):
        super().__init__(parent)
        self.setObjectName("zoomOverlayBar")
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(3)
        for label, name, tip, cb in [
            ("－", "Zoom out", "Zoom out  (Ctrl + scroll-down)", zoom_out_cb),
            ("⊡", "Fit preview to window", "Reset zoom / fit to window", zoom_fit_cb),
            ("＋", "Zoom in", "Zoom in  (Ctrl + scroll-up)", zoom_in_cb),
        ]:
            btn = QPushButton(label)
            btn.setProperty("previewOverlay", True)
            btn.setAccessibleName(name)
            btn.setToolTip(tip)
            btn.clicked.connect(cb)
            row.addWidget(btn)
        self.adjustSize()
        self.raise_()

    def reposition(self, parent_size) -> None:
        """Pin to top-right corner of *parent_size*."""
        margin = 6
        self.move(max(margin, parent_size.width() - self.width() - margin), margin)


def _pil_to_qimage(img) -> QImage:
    """Convert any PIL Image to a detached RGBA QImage."""
    # Only create a new RGBA image when the mode is not already RGBA so we
    # can close the temporary conversion image and release its backing store
    # early instead of relying on the garbage collector.
    img_rgba = img.convert("RGBA") if img.mode != "RGBA" else img
    try:
        data = img_rgba.tobytes("raw", "RGBA")
        qimg = QImage(data, img_rgba.width, img_rgba.height,
                      QImage.Format.Format_RGBA8888)
        return qimg.copy()  # detach from the bytes buffer
    finally:
        if img_rgba is not img:
            img_rgba.close()


def _make_checker(w: int, h: int, sq: int = 12) -> QPixmap:
    """Render a w×h checkerboard pixmap.

    Parameters
    ----------
    w, h : int   Pixel dimensions of the output pixmap.
    sq   : int   Side length of each checker square in pixels (default 12).
    """
    w, h = max(w, 1), max(h, 1)
    pix = QPixmap(w, h)
    p = QPainter(pix)
    c1, c2 = QColor("#3a3a4a"), QColor("#2a2a3a")
    for row in range(0, h, sq):
        for col in range(0, w, sq):
            color = c1 if (row // sq + col // sq) % 2 == 0 else c2
            p.fillRect(col, row, min(sq, w - col), min(sq, h - row), color)
    p.end()
    return pix


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 ** 2:.1f} MB"


# ---------------------------------------------------------------------------
# Background loader – thumbnail only (used by ImagePreviewPane)
# ---------------------------------------------------------------------------

#: Formats that use the ``quality`` parameter when saving.
_QUALITY_FORMATS = {"JPEG", "WEBP"}

# Parentless ownership must outlive a pane destroyed while decoding is blocked.
_active_preview_loads: set["_PreviewLoadConnection"] = set()


class _PreviewLoadConnection(QObject):
    """Deliver results on the GUI thread and own the worker until finished."""

    def __init__(self, pane, loader, request_id):
        super().__init__()
        self._pane_ref = weakref.ref(pane)
        self._loader = loader
        self._request_id = request_id
        loader.loaded.connect(self.loaded, Qt.ConnectionType.QueuedConnection)
        loader.failed.connect(self.failed, Qt.ConnectionType.QueuedConnection)
        loader.finished.connect(self.finished, Qt.ConnectionType.QueuedConnection)
        pane.destroyed.connect(self.pane_destroyed)
        _active_preview_loads.add(self)

    @pyqtSlot()
    def stop(self):
        pane = self._pane_ref() if self._pane_ref is not None else None
        if pane is not None:
            pane.destroyed.disconnect(self.pane_destroyed)
        self.pane_destroyed()

    @pyqtSlot()
    def pane_destroyed(self):
        self._pane_ref = None
        self._loader.stop()

    @pyqtSlot(QImage, str)
    def loaded(self, image, meta):
        pane = self._pane_ref() if self._pane_ref is not None else None
        if pane is not None:
            pane._on_loaded(self._request_id, image, meta)

    @pyqtSlot(str)
    def failed(self, error):
        pane = self._pane_ref() if self._pane_ref is not None else None
        if pane is not None:
            pane._on_failed(self._request_id, error)

    @pyqtSlot()
    def finished(self):
        pane = self._pane_ref() if self._pane_ref is not None else None
        if pane is not None:
            pane.destroyed.disconnect(self.pane_destroyed)
            if pane._loader_connection is self:
                pane._loader = None
                pane._loader_connection = None
        self._pane_ref = None
        self._loader.deleteLater()
        _active_preview_loads.discard(self)
        self.deleteLater()


class _ThumbLoader(QThread):
    """Load + scale an image to a thumbnail in a worker thread."""
    loaded = pyqtSignal(QImage, str)   # (thumbnail_qimage, metadata_text)
    failed = pyqtSignal(str)           # error message

    def __init__(self, path: str, max_size: int = 512):
        super().__init__()
        self._path = path
        self._max_size = max_size
        self._abort = False

    def stop(self) -> None:
        """Request that the thread abandon work as soon as it can check."""
        self._abort = True

    def run(self):
        img = None
        try:
            from PIL import Image
            from src.core.file_converter import _open_image_for_preview, tiff_preview_note
            img = _open_image_for_preview(self._path, self._max_size)
            mode = img.mode
            width, height = img.size
            file_size = os.path.getsize(self._path)

            # Bail out if a newer file has been selected before we decoded.
            if self._abort:
                return

            # Check for alpha channel
            has_alpha = mode in ("RGBA", "LA", "PA") or (
                mode == "P" and img.info.get("transparency") is not None
            )
            alpha_note = "  ·  α" if has_alpha else ""

            # Check for embedded metadata
            meta_keys = []
            if "exif" in img.info:
                meta_keys.append("EXIF")
            if "icc_profile" in img.info:
                meta_keys.append("ICC")
            if "dpi" in img.info:
                dpi = img.info["dpi"]
                meta_keys.append(f"DPI {float(dpi[0]):.0f}×{float(dpi[1]):.0f}")
            meta_note = ("  ·  " + "/".join(meta_keys)) if meta_keys else ""

            img.thumbnail((self._max_size, self._max_size), Image.LANCZOS)
            qimg = _pil_to_qimage(img)
            if self._abort:
                return

            meta_text = (
                f"{Path(self._path).name}\n"
                f"{width} × {height}  ·  {mode}{alpha_note}\n"
                f"{_fmt_size(file_size)}{meta_note}"
            )
            page_note = tiff_preview_note(img.info.get("tiff_page_count", 1))
            if page_note:
                meta_text += "\n" + page_note
            if not self._abort:
                try:
                    self.loaded.emit(qimg, meta_text)
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
        except Exception as exc:
            if not self._abort:
                try:
                    self.failed.emit(str(exc))
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
        finally:
            if img is not None:
                img.close()


class _ConvertedThumbLoader(QThread):
    """Load, convert in-memory to *target_fmt*, then scale to thumbnail.

    Used by :meth:`ImagePreviewPane.show_converted` to give a live preview
    of what the output file will look like after conversion (especially
    useful for lossy formats like JPEG/WEBP where quality matters).
    """
    loaded = pyqtSignal(QImage, str)
    failed = pyqtSignal(str)

    def __init__(self, path: str, target_fmt: str, quality: int,
                 max_size: int = 512):
        super().__init__()
        self._path = path
        self._target_fmt = target_fmt.upper()
        self._quality = quality
        self._max_size = max_size
        self._abort = False

    def stop(self) -> None:
        """Request that the thread abandon work as soon as it can check."""
        self._abort = True

    def run(self):
        img = None
        buf = save_img = preview_img = None
        try:
            import io
            from PIL import Image
            from src.core.file_converter import _open_image_for_preview

            img = _open_image_for_preview(self._path, self._max_size)
            orig_mode = img.mode
            orig_w, orig_h = img.size

            # Bail out early if a newer format/file was selected before the
            # image header was even decoded.
            if self._abort:
                img.close()
                img = None
                return

            # Convert to target format in-memory so the preview reflects
            # actual encoding artefacts (e.g. JPEG chroma subsampling).
            buf = io.BytesIO()
            save_img = img
            fmt = self._target_fmt
            if fmt == "JPEG":
                # JPEG does not support alpha; flatten to RGB.
                if save_img.mode != "RGB":
                    save_img = save_img.convert("RGB")
            elif fmt == "BMP":
                if save_img.mode == "RGBA":
                    save_img = save_img.convert("RGB")
            elif fmt == "GIF":
                save_img = save_img.convert("P")
            elif fmt == "ICO":
                save_img = save_img.convert("RGBA")

            save_kwargs: dict = {}
            if fmt in _QUALITY_FORMATS:
                save_kwargs["quality"] = self._quality

            preview_img = None
            try:
                save_img.save(buf, format=fmt, **save_kwargs)
                converted_size = buf.tell()
                buf.seek(0)
                preview_img = Image.open(buf)
                preview_img.load()  # fully decode into memory; buf can be closed now
                buf.close()
            except Exception:
                # Fallback: show the source image if in-memory conversion fails
                # (e.g. unsupported format like DDS which requires wand).
                buf.close()
                if preview_img is not None:
                    preview_img.close()
                    preview_img = None
                if save_img is not img:
                    save_img.close()
                img.thumbnail((self._max_size, self._max_size), Image.LANCZOS)
                qimg = _pil_to_qimage(img)
                img.close()
                img = None
                if self._abort:
                    return
                meta = (
                    f"{Path(self._path).name}\n"
                    f"{orig_w} × {orig_h}  ·  {orig_mode}\n"
                    f"Preview as {fmt}  (source shown)"
                )
                if not self._abort:
                    try:
                        self.loaded.emit(qimg, meta)
                    except RuntimeError:
                        pass  # receiver destroyed; nothing to do
                return

            if save_img is not img:
                save_img.close()
            img.close()
            img = None
            preview_img.thumbnail((self._max_size, self._max_size), Image.LANCZOS)
            qimg = _pil_to_qimage(preview_img)
            preview_img.close()
            if self._abort:
                return

            quality_note = f"  ·  Q {self._quality}" if fmt in _QUALITY_FORMATS else ""
            meta = (
                f"{Path(self._path).name}\n"
                f"{orig_w} × {orig_h}  ·  {orig_mode}\n"
                f"Preview as {fmt}{quality_note}  ·  ~{_fmt_size(converted_size)}"
            )
            if not self._abort:
                try:
                    self.loaded.emit(qimg, meta)
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
        except Exception as exc:
            if not self._abort:
                try:
                    self.failed.emit(str(exc))
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
        finally:
            for image in (img, save_img, preview_img):
                if image is not None:
                    image.close()
            if buf is not None:
                buf.close()


# ---------------------------------------------------------------------------
# Before / After comparison widget
# ---------------------------------------------------------------------------

class BeforeAfterWidget(QWidget):
    """
    Drag the central handle left/right to reveal more of the 'before'
    (original) image or the 'after' (processed) image.
    Tab to the comparison, then use Left/Right or Home/End to move the divider.

    Public API
    ----------
    set_before(QImage)  – update the left (original) side
    set_after(QImage)   – update the right (processed) side
    set_loading()       – show a "Processing…" indicator on the right side
    clear()             – reset to empty placeholder

    Signals
    -------
    popout_requested()  – emitted when the ⤢ pop-out button is clicked.
                          The parent tool should open a floating dialog.
    """

    #: Emitted when the user clicks the ⤢ pop-out button.
    popout_requested = pyqtSignal()

    _HANDLE_R = 14    # handle circle radius (px)
    _DIVIDER_W = 2    # divider line width (px)
    _ARROW_W = 6      # arrow chevron reach from centre
    _ARROW_H = 4      # arrow head height
    # Below this widget width the compact overlay stats are shown as text
    # painted inside the widget itself instead of relying on the external side
    # panel QLabels in alpha_tool.py (those labels always occupy 84 px each).
    _COMPACT_OVERLAY_WIDTH_THRESHOLD = 500
    # Default divider / handle accent color (matches the default "Panda Dark" theme).
    _DEFAULT_DIVIDER_COLOR = "#e94560"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pix_before: QPixmap | None = None
        self._pix_after: QPixmap | None = None
        self._split: float = 0.5     # divider position 0–1
        self._dragging: bool = False
        self._loading: bool = False
        self._checker: QPixmap | None = None  # lazily built / invalidated
        # Alpha-channel stats shown as bottom-corner overlays inside the widget
        # so they don't need external QLabel widgets (which have opaque backgrounds).
        self._stats_before: str = ""
        self._stats_after: str = ""
        # Raw (unmodified) images stored so callers can toggle overlays without
        # re-running the background worker.
        self._raw_before: QImage | None = None
        self._raw_after: QImage | None = None
        # QMovie used to animate the "before" side when the source is a GIF.
        self._movie: QMovie | None = None
        self._movie_path: str = ""
        self._movie_speed: int = 100
        # Zoom & pan state
        self._zoom: float = 1.0          # 1.0 = fit-to-widget
        self._pan_x: float = 0.0         # pixel offset (applied when _zoom > 1)
        self._pan_y: float = 0.0
        self._panning: bool = False
        self._pan_start_pos: "QPoint | None" = None
        # Theme-tinted divider colour (updated by set_divider_color).
        self._divider_color: str = self._DEFAULT_DIVIDER_COLOR
        # Floating pop-out dialog (kept alive while open so images persist).
        self._popout_dialog: "QDialog | None" = None
        self._inspection_text = ""

        self.setMinimumSize(180, 120)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Comparison divider")
        self.setAccessibleDescription(
            "Use Left and Right to move the divider; Home and End reveal each side. "
            "Tab to the zoom and undock buttons; Space activates them."
        )
        self.setToolTip(
            "Drag the ◀▶ handle to compare original and processed image.\n"
            "Tab to the comparison; Left/Right move the divider, Home/End reveal each side.\n"
            "Ctrl+Scroll to zoom; middle-drag to pan when zoomed.\n"
            "Click ⤢ (top-left) to pop out a resizable floating window."
        )
        self._comparison_tooltip = self.toolTip()
        self._comparison_description = (
            self.accessibleDescription()
            + " Hover to inspect original and adjusted RGBA values. Right-click or Ctrl+C copies the inspected values."
        )
        self.setAccessibleDescription(self._comparison_description)
        self.setToolTip(self._comparison_tooltip + "\nHover to inspect RGBA; right-click or Ctrl+C to copy.")

        # Floating zoom overlay (top-right corner)
        self._zoom_bar = _ZoomOverlayBar(
            self.zoom_in, self.zoom_out, self.zoom_reset, self
        )
        self._zoom_bar.reposition(self.size())

        # Floating pop-out button (top-left corner)
        self._popout_btn = self._make_popout_button()
        self._reposition_popout_btn()
        self._overlay_update_timer = QTimer(self)
        self._overlay_update_timer.setSingleShot(True)
        self._overlay_update_timer.timeout.connect(self._refresh_overlays)

    # ------------------------------------------------------------------
    # Pop-out overlay button
    # ------------------------------------------------------------------

    def _make_popout_button(self) -> "QPushButton":
        btn = QPushButton("⇗ Undock", self)
        btn.setObjectName("popoutBtn")
        self._apply_popout_button_state(btn, undocked=False)
        btn.setProperty("previewOverlay", True)
        btn.clicked.connect(self._on_popout_clicked)
        btn.raise_()
        return btn

    @staticmethod
    def _apply_popout_button_state(btn: "QPushButton", *, undocked: bool,
                                  available_width=None) -> None:
        """Keep pop-out button text and tooltip in sync from one source of truth."""
        text = "⇙ Redock" if undocked else "⇗ Undock"
        if available_width is not None:
            option = QStyleOptionButton()
            btn.initStyleOption(option)
            option.text = text
            content_size = btn.fontMetrics().size(Qt.TextFlag.TextShowMnemonic, text)
            full_size = btn.style().sizeFromContents(
                QStyle.ContentsType.CT_PushButton, option, content_size, btn,
            )
            if full_size.width() > available_width:
                text = "⇙" if undocked else "⇗"
        if btn.text() != text:
            btn.setText(text)
        btn.setAccessibleName("Redock preview" if undocked else "Undock preview")
        btn.setToolTip(_REDOCK_TOOLTIP if undocked else _UNDOCK_TOOLTIP)
        btn.adjustSize()

    def _reposition_popout_btn(self) -> None:
        margin = 6
        self._popout_btn.move(margin, margin)

    def _refresh_overlays(self):
        self._zoom_bar.adjustSize()
        self._zoom_bar.reposition(self.size())
        undocked = self._popout_dialog is not None and not self._popout_dialog.isHidden()
        # Prefer a named icon button to a second row covering compact previews.
        self._apply_popout_button_state(
            self._popout_btn, undocked=undocked,
            available_width=max(0, self.width() - self._zoom_bar.width() - 18),
        )
        self._reposition_popout_btn()
        if (not self._popout_btn.isHidden()
                and self._popout_btn.geometry().adjusted(-3, -3, 3, 3).intersects(
                    self._zoom_bar.geometry())):
            self._zoom_bar.move(self._zoom_bar.x(), self._popout_btn.geometry().bottom() + 6)
        self._zoom_bar.raise_()
        self._popout_btn.raise_()

    def event(self, event):
        result = super().event(event)
        timer = getattr(self, "_overlay_update_timer", None)
        if timer is not None and event.type() in (
            QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
        ):
            timer.start(0)
        return result

    def _on_popout_clicked(self) -> None:
        """Undock or redock the floating comparison window.

        Clicking once undocks.  Clicking again (when the dialog is open)
        redocks the preview — the button text changes to "⇙ Redock"
        as a visual cue.  This also fixes the infinite-popout bug where
        closing the dialog via its ✕ button would leave _popout_dialog
        pointing to a hidden dialog, allowing a new one to be opened on the
        next click instead of re-using the existing reference.
        """
        from ._ui_utils import fit_dialog_to_screen

        # If a pop-out dialog is already visible, dock it back.
        if self._popout_dialog is not None and not self._popout_dialog.isHidden():
            self._popout_dialog.close()
            return

        dlg = QDialog(self.window())
        dlg.setWindowTitle("Preview — Undocked Comparison")
        dlg.resize(900, 600)
        dlg.setMinimumSize(400, 300)
        # Add minimize button hint so the floating window can be minimized (item 17)
        dlg.setWindowFlags(
            dlg.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        dlg_layout = QVBoxLayout(dlg)
        dlg_layout.setContentsMargins(6, 6, 6, 6)
        dlg_layout.setSpacing(4)

        # Stand-alone BeforeAfterWidget with the same images
        compare = BeforeAfterWidget(dlg)
        if self._pix_before is not None:
            compare._pix_before = self._pix_before.copy()
        if self._pix_after is not None:
            compare._pix_after = self._pix_after.copy()
        if self._raw_before is not None:
            compare._raw_before = self._raw_before.copy()
        if self._raw_after is not None:
            compare._raw_after = self._raw_after.copy()
        compare._divider_color = self._divider_color
        compare._stats_before = self._stats_before
        compare._stats_after = self._stats_after
        compare._movie_path = self._movie_path
        compare._loading = self._loading
        dlg_layout.addWidget(compare, 1)

        self._popout_dialog = dlg

        # Update button to reflect the "undocked" state so the user knows
        # clicking it again will redock the preview.
        self._apply_popout_button_state(self._popout_btn, undocked=True)

        def _on_dialog_finished(_result=None) -> None:
            """Reset button and stored reference when dialog closes for any reason."""
            self._popout_dialog = None
            self._apply_popout_button_state(self._popout_btn, undocked=False)
            self._refresh_overlays()
            dlg.deleteLater()

        dlg.finished.connect(_on_dialog_finished)

        # Emit signal so the parent tool can attach extra widgets (e.g. checkboxes)
        self.popout_requested.emit()
        dlg.show()
        fit_dialog_to_screen(dlg)
        # Recheck once native decorations and attached tool controls are laid out.
        fit_timer = QTimer(dlg)
        fit_timer.setSingleShot(True)
        fit_timer.timeout.connect(lambda: fit_dialog_to_screen(dlg))
        fit_timer.start(0)
        self._refresh_overlays()

    # ------------------------------------------------------------------
    # Pop-out button visibility
    # ------------------------------------------------------------------

    def hide_popout_button(self) -> None:
        """Hide the pop-out overlay button (e.g. when widget is already inside a pop-out dialog)."""
        self._popout_btn.hide()
        self._refresh_overlays()

    def _sync_popout_state(self) -> None:
        dlg = self._popout_dialog
        if dlg is None:
            return
        compare = dlg.findChild(BeforeAfterWidget)
        if compare is None:
            return
        compare._pix_before = QPixmap(self._pix_before) if self._pix_before is not None else None
        compare._pix_after = QPixmap(self._pix_after) if self._pix_after is not None else None
        compare._raw_before = QImage(self._raw_before) if self._raw_before is not None else None
        compare._raw_after = QImage(self._raw_after) if self._raw_after is not None else None
        compare._stats_before = self._stats_before
        compare._stats_after = self._stats_after
        compare._loading = self._loading
        compare._movie_path = self._movie_path
        compare._divider_color = self._divider_color
        compare._clear_inspection()
        compare.update()

    def close_popout_dialog(self) -> None:
        dlg = self._popout_dialog
        if dlg is None:
            return
        try:
            dlg.close()
        except RuntimeError:
            self._popout_dialog = None

    def closeEvent(self, event):
        self.close_popout_dialog()
        self._stop_movie()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Theme tinting
    # ------------------------------------------------------------------

    def set_divider_color(self, color: str) -> None:
        """Update the divider / handle accent color to match the active theme."""
        self._divider_color = color or self._DEFAULT_DIVIDER_COLOR
        self._sync_popout_state()
        self.update()

    # ------------------------------------------------------------------
    # Zoom API
    # ------------------------------------------------------------------

    def zoom_in(self) -> None:
        """Zoom in by 25%."""
        self._zoom = min(8.0, self._zoom * 1.25)
        self._clamp_pan()
        self._clear_inspection()
        self.update()

    def zoom_out(self) -> None:
        """Zoom out by 25%."""
        self._zoom = max(0.2, self._zoom / 1.25)
        self._clamp_pan()
        self._clear_inspection()
        self.update()

    def zoom_reset(self) -> None:
        """Reset zoom to fit-to-widget and clear pan offset."""
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._clear_inspection()
        self.update()

    def _clamp_pan(self) -> None:
        """Clamp pan offsets so the image cannot be dragged completely off-screen."""
        w, h = self.width(), self.height()
        pixmaps = [
            pix for pix in (self._pix_before, self._pix_after)
            if pix is not None and not pix.isNull()
        ]
        if not pixmaps or w <= 0 or h <= 0:
            self._pan_x = 0.0
            self._pan_y = 0.0
            return
        scaled_widths = []
        scaled_heights = []
        for pix in pixmaps:
            fit_ratio = min(w / max(1, pix.width()), h / max(1, pix.height()))
            scaled_widths.append(pix.width() * fit_ratio * self._zoom)
            scaled_heights.append(pix.height() * fit_ratio * self._zoom)
        max_px = max(0.0, (max(scaled_widths) - w) / 2)
        max_py = max(0.0, (max(scaled_heights) - h) / 2)
        self._pan_x = max(-max_px, min(max_px, self._pan_x))
        self._pan_y = max(-max_py, min(max_py, self._pan_y))


    def set_before(self, qimg: QImage, *, store_raw: bool = True, stop_movie: bool = True) -> None:
        """Set the 'before' (original) side."""
        if stop_movie:
            self._stop_movie()
        if store_raw:
            self._raw_before = qimg.copy()
        self._pix_before = QPixmap.fromImage(qimg)
        self._clear_inspection()
        self._loading = False
        self._sync_popout_state()
        self.update()

    def set_after(self, qimg: QImage, *, store_raw: bool = True) -> None:
        """Set the 'after' (processed) side."""
        if store_raw:
            self._raw_after = qimg.copy()
        self._pix_after = QPixmap.fromImage(qimg)
        self._clear_inspection()
        self._loading = False
        self._sync_popout_state()
        self.update()

    def set_loading(self) -> None:
        """Show a processing indicator on the 'after' side."""
        self._pix_after = None
        self._clear_inspection()
        self._loading = True
        self._sync_popout_state()
        self.update()

    def set_stats(self, before: dict, after: dict) -> None:
        """Store alpha-channel stats to be painted at the bottom corners.

        *before* and *after* are dicts with keys 'min', 'max', 'mean'.
        Passing empty dicts clears the overlaid text.
        """
        def _fmt(s: dict) -> str:
            if not s:
                return ""
            return f"min {s['min']}  max {s['max']}  mean {s['mean']:.1f}"

        self._stats_before = _fmt(before)
        self._stats_after = _fmt(after)
        self._sync_popout_state()
        self.update()

    def clear(self) -> None:
        """Reset to empty / placeholder state."""
        self._stop_movie()
        self._pix_before = None
        self._pix_after = None
        self._loading = False
        self._stats_before = ""
        self._stats_after = ""
        self._raw_before = None
        self._raw_after = None
        self._clear_inspection()
        self._sync_popout_state()
        self.update()

    def store_raw_images(self, before: QImage, after: QImage) -> None:
        """Store the unmodified before/after images so overlay toggles can
        re-apply or remove visualisation without re-running the worker."""
        self._raw_before = before
        self._raw_after = after
        self._clear_inspection()
        self._sync_popout_state()

    def before_image(self) -> QImage | None:
        """Return the stored raw 'before' image, or None if not set."""
        return self._raw_before

    def after_image(self) -> QImage | None:
        """Return the stored raw 'after' image, or None if not set."""
        return self._raw_after

    def has_images(self) -> bool:
        """Return True when raw images have been stored (i.e. a preview was loaded)."""
        return self._raw_before is not None and self._raw_after is not None

    def _image_rect(self, pix: QPixmap) -> QRect:
        """Use the same fit, rounded zoom, and pan geometry for paint and inspection."""
        w, h = self.width(), self.height()
        ratio = min(w / max(1, pix.width()), h / max(1, pix.height()))
        fitted = QSize(max(1, round(pix.width() * ratio)), max(1, round(pix.height() * ratio)))
        target = QSize(max(1, round(fitted.width() * self._zoom)),
                       max(1, round(fitted.height() * self._zoom)))
        scaled = pix.size().scaled(target, Qt.AspectRatioMode.KeepAspectRatio)
        x, y = (w - scaled.width()) // 2, (h - scaled.height()) // 2
        if self._zoom > 1:
            x += int(self._pan_x)
            y += int(self._pan_y)
        return QRect(x, y, scaled.width(), scaled.height())

    def inspect_pixel(self, position) -> str:
        """Report raw RGBA samples, never the highlight overlay or interpolated display."""
        parts = []
        for name, pix, raw in (
            ("Original", self._pix_before, self._raw_before),
            ("Adjusted", self._pix_after, self._raw_after),
        ):
            if pix is None or pix.isNull():
                continue
            rect = self._image_rect(pix)
            if not rect.contains(position):
                continue
            image = raw
            if image is None or image.isNull() or (name == "Original" and self._movie_path):
                image = pix.toImage()
            x = min(image.width() - 1, (position.x() - rect.x()) * image.width() // rect.width())
            y = min(image.height() - 1, (position.y() - rect.y()) * image.height() // rect.height())
            color = image.pixelColor(x, y)
            parts.append(f"{name} x:{x} y:{y} RGBA "
                         f"({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})")
        return "\n".join(parts)

    def _clear_inspection(self) -> None:
        self._inspection_text = ""
        self.setToolTip(self._comparison_tooltip + "\nHover to inspect RGBA; right-click or Ctrl+C to copy.")
        self.setAccessibleDescription(self._comparison_description)

    def contextMenuEvent(self, event):  # noqa: N802
        if event.reason() == event.Reason.Mouse:
            self._inspection_text = self.inspect_pixel(event.pos())
        inspection = self._inspection_text
        menu = QMenu(self)
        copy = menu.addAction("Copy inspected RGBA values")
        copy.setEnabled(bool(inspection))
        menu.setToolTipsVisible(True)
        tooltip_manager = getattr(self.window(), "_tooltip_mgr", None)
        if tooltip_manager is not None:
            tooltip_manager.register_menu_actions(
                menu, {copy: "preview_menu_copy_rgba"},
            )
        try:
            if menu.exec(event.globalPos()) is copy:
                QApplication.clipboard().setText(inspection)
        finally:
            menu.deleteLater()
        event.accept()

    def leaveEvent(self, event):  # noqa: N802
        self._clear_inspection()
        super().leaveEvent(event)

    # ------------------------------------------------------------------
    # Qt events
    # ------------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._checker = None  # invalidate; rebuilt lazily in paintEvent
        self._clamp_pan()
        self._clear_inspection()
        self._refresh_overlays()

    def wheelEvent(self, event):  # noqa: N802
        """Ctrl+scroll zooms in/out; plain scroll bubbles to the parent."""
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta > 0:
                self.zoom_in()
            elif delta < 0:
                self.zoom_out()
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event):  # noqa: N802
        if (event.key() == Qt.Key.Key_C and event.modifiers() == Qt.KeyboardModifier.ControlModifier
                and self._inspection_text):
            QApplication.clipboard().setText(self._inspection_text)
            event.accept()
            return
        if self.hasFocus() and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            key = event.key()
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End):
                if key == Qt.Key.Key_Home:
                    x = 0
                elif key == Qt.Key.Key_End:
                    x = self.width()
                else:
                    step = -0.02 if key == Qt.Key.Key_Left else 0.02
                    x = (self._split + step) * self.width()
                self._update_split(x)
                event.accept()
                return
        super().keyPressEvent(event)

    def focusInEvent(self, event):  # noqa: N802
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):  # noqa: N802
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        split_x = int(w * self._split)

        # ── Checkerboard background ──────────────────────────────────
        if self._checker is None:
            self._checker = _make_checker(w, h)
        painter.drawPixmap(0, 0, self._checker)

        # ── Helper: draw pixmap scaled to widget, clipped to x-band ─
        def _draw_pix(pix: QPixmap, clip_x: int, clip_w: int):
            if clip_w <= 0:
                return
            rect = self._image_rect(pix)
            scaled = pix.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.setClipRect(QRect(clip_x, 0, clip_w, h))
            painter.drawPixmap(rect.topLeft(), scaled)
            painter.setClipping(False)

        # ── Before (left of divider) ─────────────────────────────────
        if self._pix_before:
            _draw_pix(self._pix_before, 0, split_x)

        # ── After (right of divider) or loading indicator ────────────
        if self._pix_after:
            _draw_pix(self._pix_after, split_x, w - split_x)
        elif self._loading:
            painter.setClipRect(QRect(split_x, 0, w - split_x, h))
            painter.fillRect(split_x, 0, w - split_x, h, QColor(0, 0, 0, 110))
            painter.setClipping(False)
            painter.setPen(QColor(self._divider_color))
            loading_font = QFont(self.font())
            loading_font.setBold(True)
            painter.setFont(loading_font)
            painter.drawText(
                QRect(split_x, 0, w - split_x, h),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Processing…",
            )

        # ── Placeholder when no images at all ────────────────────────
        if not self._pix_before and not self._loading:
            painter.setPen(QColor("#a0a0b0"))
            painter.setFont(self.font())
            painter.drawText(
                QRect(0, 0, w, h),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Select a file to compare",
            )

        # ── BEFORE / AFTER labels ─────────────────────────────────────
        if self._pix_before or self._pix_after or self._loading:
            lbl_font = QFont(self.font())
            lbl_font.setBold(True)
            painter.setFont(lbl_font)
            fm = QFontMetrics(lbl_font)
            lh = fm.height() + 4

            if split_x > 16:
                btext = fm.elidedText("BEFORE", Qt.TextElideMode.ElideRight, split_x - 16)
                bw = fm.horizontalAdvance(btext) + 8
                # Offset BEFORE downward to clear the pop-out button in the top-left corner.
                by = (self._popout_btn.geometry().bottom() + 6
                      if self._popout_btn.isVisible() else 6)
                painter.fillRect(4, by, bw, lh, QColor(0, 0, 0, 150))
                painter.setPen(QColor("#dddddd"))
                painter.drawText(8, by + fm.ascent() + 2, btext)

            if w - split_x > 16:
                atext = fm.elidedText("AFTER", Qt.TextElideMode.ElideRight, w - split_x - 16)
                aw2 = fm.horizontalAdvance(atext) + 8
                ax = w - aw2 - 4
                # Offset AFTER downward to clear the zoom overlay bar in the top-right corner.
                ay = self._zoom_bar.geometry().bottom() + 6
                painter.fillRect(ax, ay, aw2, lh, QColor(0, 0, 0, 150))
                painter.setPen(QColor(self._divider_color))
                painter.drawText(ax + 4, ay + fm.ascent() + 2, atext)

        # ── Alpha stats overlay (compact, below divider handle) ──────────
        # The primary stats display is now in the side panels in alpha_tool.py;
        # this compact overlay serves as a fallback when the widget is used
        # standalone (e.g. in other contexts) or the window is too narrow.
        if (self._stats_before or self._stats_after) and w < self._COMPACT_OVERLAY_WIDTH_THRESHOLD:
            stats_font = QFont(self.font())
            painter.setFont(stats_font)
            sfm = QFontMetrics(stats_font)
            slh = sfm.height() + 4
            margin = 4

            if self._stats_before and split_x > 10:
                sb_w = min(sfm.horizontalAdvance(self._stats_before) + 8,
                           split_x - margin)
                sb_y = h - slh - margin
                painter.fillRect(margin, sb_y, sb_w, slh, QColor(0, 0, 0, 150))
                painter.setPen(QColor("#dddddd"))
                painter.setClipRect(QRect(margin, sb_y, sb_w, slh))
                painter.drawText(margin + 4, sb_y + sfm.ascent() + 2,
                                 sfm.elidedText(self._stats_before, Qt.TextElideMode.ElideRight,
                                                max(0, sb_w - 8)))
                painter.setClipping(False)

            if self._stats_after and w - split_x > 10:
                sa_w = min(sfm.horizontalAdvance(self._stats_after) + 8,
                           w - split_x - margin)
                sa_x = w - sa_w - margin
                sa_y = h - slh - margin
                painter.fillRect(sa_x, sa_y, sa_w, slh, QColor(0, 0, 0, 150))
                painter.setPen(QColor(self._divider_color))
                painter.setClipRect(QRect(sa_x, sa_y, sa_w, slh))
                painter.drawText(sa_x + 4, sa_y + sfm.ascent() + 2,
                                 sfm.elidedText(self._stats_after, Qt.TextElideMode.ElideRight,
                                                max(0, sa_w - 8)))
                painter.setClipping(False)

        # ── Divider line ──────────────────────────────────────────────
        painter.setPen(QPen(QColor(self._divider_color), self._DIVIDER_W))
        painter.drawLine(split_x, 0, split_x, h)

        # ── Handle circle ─────────────────────────────────────────────
        hr = self._HANDLE_R
        hy = h // 2
        painter.setPen(QPen(QColor(self._divider_color), 2))
        painter.setBrush(QBrush(QColor("#1a1a2e")))
        painter.drawEllipse(split_x - hr, hy - hr, hr * 2, hr * 2)

        # Chevron arrows inside the handle
        aw_v, ah_v = self._ARROW_W, self._ARROW_H
        painter.setPen(QPen(QColor(self._divider_color), 2))
        painter.setBrush(QBrush())
        # Left-pointing arrow
        painter.drawLine(split_x - 2, hy, split_x - aw_v, hy)
        painter.drawLine(split_x - aw_v, hy, split_x - aw_v + ah_v, hy - ah_v)
        painter.drawLine(split_x - aw_v, hy, split_x - aw_v + ah_v, hy + ah_v)
        # Right-pointing arrow
        painter.drawLine(split_x + 2, hy, split_x + aw_v, hy)
        painter.drawLine(split_x + aw_v, hy, split_x + aw_v - ah_v, hy - ah_v)
        painter.drawLine(split_x + aw_v, hy, split_x + aw_v - ah_v, hy + ah_v)

        if self.hasFocus():
            # A two-tone inset ring stays visible over both light and dark images.
            focus_rect = self.rect().adjusted(2, 2, -3, -3)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#000000"), 3))
            painter.drawRect(focus_rect)
            painter.setPen(QPen(QColor("#ffffff"), 1, Qt.PenStyle.DashLine))
            painter.drawRect(focus_rect)

        painter.end()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._near_divider(event.pos().x()):
                self._dragging = True
                self._update_split(event.pos().x())
        if event.button() == Qt.MouseButton.MiddleButton and self._zoom > 1.0:
            self._panning = True
            self._pan_start_pos = event.pos()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._panning and self._pan_start_pos is not None:
            delta = event.pos() - self._pan_start_pos
            self._pan_x += delta.x()
            self._pan_y += delta.y()
            self._pan_start_pos = event.pos()
            self._clamp_pan()
            self.update()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif self._dragging:
            self._update_split(event.pos().x())
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif self._near_divider(event.pos().x()):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif self._zoom > 1.0:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self._inspection_text = self.inspect_pixel(event.pos())
        if self._inspection_text:
            self.setToolTip(self._inspection_text + "\nRight-click or Ctrl+C to copy.")
            self.setAccessibleDescription(self._comparison_description + " " + self._inspection_text)
        else:
            self._clear_inspection()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = False
            self._pan_start_pos = None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _near_divider(self, x: int) -> bool:
        split_x = int(self.width() * self._split)
        return abs(x - split_x) <= self._HANDLE_R + 6

    def _update_split(self, x: int) -> None:
        self._split = max(0.02, min(0.98, x / max(self.width(), 1)))
        self.update()

    # ------------------------------------------------------------------
    # Animated GIF support
    # ------------------------------------------------------------------

    def animate_before(self, path: str) -> None:
        """Animate an animated GIF on the 'before' side using QMovie.

        Each decoded frame is captured as a QPixmap and painted into the
        split-view's left panel so the animation plays inside the normal
        before/after comparison widget.  Any previously running movie is
        stopped first.  The 'after' side (converted output) is not affected.
        """
        self._stop_movie()
        movie = QMovie(path)
        if not movie.isValid():
            movie.deleteLater()
            return
        self._movie = movie
        self._movie_path = path
        self._movie.frameChanged.connect(self._on_movie_frame)
        self._movie.setSpeed(self._movie_speed)
        self._movie.start()
        self._loading = False
        self._sync_popout_state()
        self.update()

    def set_animation_speed(self, percent: int) -> None:
        """Set the playback speed of the GIF animation as a percentage of normal speed.

        100 = normal speed, 200 = twice as fast, 50 = half speed.
        Has no effect when no animation is currently playing.
        """
        self._movie_speed = max(1, int(percent))
        if self._movie is not None:
            self._movie.setSpeed(self._movie_speed)

    def _stop_movie(self) -> None:
        """Stop and clean up any running QMovie."""
        if self._movie is not None:
            try:
                self._movie.stop()
                self._movie.frameChanged.disconnect(self._on_movie_frame)
            except (RuntimeError, TypeError):
                pass  # already disconnected / destroyed
            self._movie.deleteLater()
            self._movie = None
        self._movie_path = ""
        self._sync_popout_state()

    def _on_movie_frame(self, _frame_no: int) -> None:
        """Slot called by QMovie on each new frame; updates the before pixmap."""
        if self._movie is not None:
            pix = self._movie.currentPixmap()
            if not pix.isNull():
                self._pix_before = pix
                self._clear_inspection()
                self._sync_popout_state()
                self.update()


# ---------------------------------------------------------------------------
# Before/After preview loader for the Converter tab
# ---------------------------------------------------------------------------

class _ConverterPreviewLoader(QThread):
    """Load the source image AND an in-memory converted version.

    Emits both images as QImages together with compact metadata strings
    so the Converter tab can display a side-by-side before/after view
    matching the Alpha & RGBA Adjuster tab's preview style.
    """
    ready = pyqtSignal(QImage, QImage, str, str)   # (src_qi, out_qi, src_meta, out_meta)
    failed = pyqtSignal(str)
    _live_threads: set = set()

    def __init__(self, path: str, target_fmt: str, quality: int, max_size: int = 512,
                 *, resize: tuple[int, int] | None = None, keep_metadata: bool = False,
                 recipe: dict | None = None):
        super().__init__()
        self._path = path
        self._target_fmt = target_fmt.upper()
        self._quality = quality
        self._max_size = max_size
        self._resize = resize
        self._keep_metadata = keep_metadata
        self._recipe = recipe
        self._abort = False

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
        """Request that the thread abandon work as soon as it can check."""
        self._abort = True

    def run(self):
        img = None
        try:
            import io
            from PIL import Image
            from src.core.file_converter import (
                SUPPORTED_OUTPUT_FORMATS, _image_metadata, _open_image, tiff_first_page_note,
                _is_compressed_svg, SVGZ_PREVIEW_PIXEL_LIMIT, SVGPixelLimitError,
            )
            if self._recipe:
                from src.core.conversion_recipes import validate_recipe

                normalized_recipe = validate_recipe(self._recipe)
                if any(
                    step["operation"] == "resize"
                    and step["width"] * step["height"] > 4_000_000
                    for step in normalized_recipe["steps"]
                ):
                    raise SVGPixelLimitError(
                        "Recipe preview is limited to 4,000,000 output pixels."
                    )

            def metadata_labels(image):
                labels = []
                try:
                    exif = image.getexif()
                    storage_tags = {
                        254, 255, 256, 257, 258, 259, 262, 266, 273, 277, 278, 279,
                        284, 288, 289, 292, 293, 297, 301, 317, 320, 322, 323, 324,
                        325, 330, 338, 339, 347, 34675, 40962, 40963,
                    }
                    if any(tag not in storage_tags for tag in exif):
                        labels.append("EXIF")
                except Exception:
                    if "exif" in image.info:
                        labels.append("EXIF")
                if "icc_profile" in image.info:
                    labels.append("ICC")
                if "dpi" in image.info:
                    labels.append("DPI")
                return ", ".join(labels)

            compressed_svg = _is_compressed_svg(self._path)
            if compressed_svg:
                if self._resize and self._resize[0] * self._resize[1] > SVGZ_PREVIEW_PIXEL_LIMIT:
                    raise SVGPixelLimitError("SVGZ preview exceeds the 4,000,000-pixel limit.")
                img = _open_image(self._path, pixel_limit=SVGZ_PREVIEW_PIXEL_LIMIT)
            else:
                img = _open_image(self._path)
            orig_mode = img.mode
            orig_w, orig_h = img.size
            src_file_size = os.path.getsize(self._path)
            source_metadata = metadata_labels(img)
            page_note = tiff_first_page_note(img.info.get("tiff_page_count", 1))
            if page_note and self._target_fmt == "TIFF":
                count = img.info.get("tiff_page_count")
                total = f" of {count}" if count is not None else " (total page count unavailable)"
                page_note = (
                    f"TIFF preview: page 1{total} only — TIFF export preserves all decodable pages; "
                    "size estimate is for page 1 only."
                )

            # Early abort: if the request is already stale (user moved to a
            # different file before we even decoded the header), skip all work.
            if self._abort:
                img.close()
                img = None
                return
            metadata_kwargs = {}
            if self._keep_metadata:
                output_extension = SUPPORTED_OUTPUT_FORMATS.get(self._target_fmt, "")
                metadata_kwargs = _image_metadata(
                    img, img, output_extension, True, output_size=self._resize,
                )

            # --- Source side ---
            src_thumb = img.copy()
            try:
                src_thumb.thumbnail((self._max_size, self._max_size), Image.LANCZOS)
                src_qi = _pil_to_qimage(src_thumb)
            finally:
                src_thumb.close()
            src_meta = (
                f"{Path(self._path).name}\n"
                f"{orig_w} × {orig_h}  ·  {orig_mode}\n"
                f"{_fmt_size(src_file_size)}"
            )
            if source_metadata:
                src_meta += f"\nMetadata: {source_metadata}"
            if page_note:
                src_meta += "\n" + page_note

            # If a newer selection or format change arrived, bail out before
            # running the expensive in-memory conversion step.
            if self._abort:
                img.close()
                img = None
                return

            # --- Output side: convert in-memory to see encoding artefacts ---
            if self._resize is not None:
                resized = img.resize(self._resize, Image.LANCZOS)
                img.close()
                img = resized
            if self._recipe:
                from src.core.conversion_recipes import apply_recipe, validate_recipe

                processed = apply_recipe(img, validate_recipe(self._recipe))
                img.close()
                img = processed
            fmt = self._target_fmt
            save_img = img
            if fmt == "JPEG":
                if save_img.mode != "RGB":
                    save_img = save_img.convert("RGB")
            elif fmt == "BMP":
                if save_img.mode == "RGBA":
                    save_img = save_img.convert("RGB")
            elif fmt == "GIF":
                save_img = save_img.convert("P")
            elif fmt == "ICO":
                save_img = save_img.convert("RGBA")
            elif fmt == "TIFF":
                # Match export: don't let source TIFF layout/orientation tags
                # silently alter the single-page output raster.
                save_img = save_img.copy()

            save_kwargs: dict = {}
            if fmt in _QUALITY_FORMATS:
                save_kwargs["quality"] = self._quality
            if not self._keep_metadata:
                for key in ("exif", "icc_profile", "dpi", "xmp", "Raw profile type exif"):
                    save_img.info.pop(key, None)
            else:
                save_kwargs.update(metadata_kwargs)

            # Allocate the buffer outside the try so it is always in scope for
            # the except block and can be closed on both success and error paths.
            buf = io.BytesIO()
            out_img = None
            try:
                save_img.save(buf, format=fmt, **save_kwargs)
                converted_size = buf.tell()
                buf.seek(0)
                out_img = Image.open(buf)
                out_img.load()  # fully decode into memory; buf can be closed now
                buf.close()
            except Exception:
                # Fallback: show source image again if conversion fails
                buf.close()
                if out_img is not None:
                    out_img.close()
                    out_img = None
                if save_img is not img:
                    save_img.close()
                out_qi = src_qi
                quality_note = (
                    f"  ·  Q {self._quality}" if fmt in _QUALITY_FORMATS else ""
                )
                out_meta = (
                    f"{orig_w} × {orig_h}  ·  {orig_mode}\n"
                    f"Preview as {fmt}{quality_note}\n"
                    f"(source shown – conversion unsupported)"
                )
                if page_note:
                    out_meta += "\n" + page_note
                img.close()
                img = None
                if self._abort:
                    return
                try:
                    self.ready.emit(src_qi, out_qi, src_meta, out_meta)
                except RuntimeError:
                    pass  # receiver destroyed; nothing to do
                return

            if save_img is not img:
                save_img.close()
            img.close()
            img = None
            out_mode = out_img.mode
            out_w, out_h = out_img.size
            output_metadata = metadata_labels(out_img) if self._keep_metadata else ""
            out_thumb = None
            try:
                out_thumb = out_img.copy()
                out_thumb.thumbnail((self._max_size, self._max_size), Image.LANCZOS)
                out_qi = _pil_to_qimage(out_thumb)
            finally:
                if out_thumb is not None:
                    out_thumb.close()
                out_img.close()

            quality_note = f"  ·  Q {self._quality}" if fmt in _QUALITY_FORMATS else ""
            out_meta = (
                f"{out_w} × {out_h}  ·  {out_mode}\n"
                f"Preview as {fmt}{quality_note}\n"
                f"~{_fmt_size(converted_size)}"
            )
            if output_metadata:
                out_meta += f"\nMetadata: {output_metadata}"
            elif source_metadata:
                out_meta += "\nMetadata: not preserved"
            if page_note:
                out_meta += "\n" + page_note
            if self._abort:
                return
            try:
                self.ready.emit(src_qi, out_qi, src_meta, out_meta)
            except RuntimeError:
                pass  # receiver destroyed; nothing to do
        except Exception as exc:
            try:
                self.failed.emit(str(exc))
            except RuntimeError:
                pass  # receiver destroyed; nothing to do
        finally:
            if img is not None:
                img.close()


# ---------------------------------------------------------------------------
# Simple thumbnail preview pane (kept for backward compatibility)
# ---------------------------------------------------------------------------

class ImagePreviewPane(QWidget):
    """
    Drop-in side-panel.  Call ``show_file(path)`` to load a preview.
    Call ``clear()`` to reset to the placeholder.

    The loaded pixmap is kept in ``_current_pix`` and re-scaled every time the
    widget is resized so the image always fills the available space without
    being clipped.
    """

    # Minimum dimensions (px) used when the label has not been laid out yet.
    _PLACEHOLDER_MIN_WIDTH: int = 200
    _PLACEHOLDER_MIN_HEIGHT: int = 140
    # Ignore resize events where the label is thinner/shorter than this (px).
    _MIN_DISPLAY_SIZE: int = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loader: _ThumbLoader | _ConvertedThumbLoader | None = None
        self._loader_connection: _PreviewLoadConnection | None = None
        self._load_request_id: int = 0
        # Full-resolution pixmap received from the loader thread.  Stored so
        # it can be re-scaled to whatever size the pane has at any given time.
        self._current_pix: QPixmap | None = None
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        title = QLabel("Preview")
        title.setObjectName("section")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl = title
        layout.addWidget(title)

        frame = QFrame()
        frame.setObjectName("card")
        frame.setFrameShape(QFrame.Shape.Box)
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(4, 4, 4, 4)

        self._img_label = QLabel()
        self._img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_label.setMinimumSize(160, 140)
        self._img_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        self._img_label.setScaledContents(False)
        fl.addWidget(self._img_label)
        layout.addWidget(frame, 1)

        self._meta_label = QLabel("Select a file to preview")
        self._meta_label.setObjectName("subheader")
        self._meta_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._meta_label.setWordWrap(True)
        layout.addWidget(self._meta_label)

        self._set_placeholder()

    def _set_placeholder(self):
        w = max(self._img_label.width(), self._PLACEHOLDER_MIN_WIDTH)
        h = max(self._img_label.height(), self._PLACEHOLDER_MIN_HEIGHT)
        checker = _make_checker(w, h, sq=20)
        self._img_label.setPixmap(checker)

    def _update_display_pix(self):
        """Scale ``_current_pix`` to fill the current label size."""
        if self._current_pix is None:
            return
        available = self._img_label.size()
        if available.width() < self._MIN_DISPLAY_SIZE or available.height() < self._MIN_DISPLAY_SIZE:
            return
        scaled = self._current_pix.scaled(
            available,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._img_label.setPixmap(scaled)

    # ------------------------------------------------------------------
    # Qt event override
    # ------------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._current_pix is not None:
            self._update_display_pix()
        else:
            self._set_placeholder()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def update_theme(self, icon: str) -> None:
        """Update the Preview title label to include *icon* (the theme emoji)."""
        self._title_lbl.setText(f"{icon}  Preview")

    def show_file(self, path: str):
        if not path or not os.path.isfile(path):
            self.clear()
            return
        self._start_loader(_ThumbLoader(path))

    def show_converted(self, path: str, target_fmt: str, quality: int):
        """Show a live preview of *path* as it would appear after conversion.

        Converts the image in-memory to *target_fmt* (with *quality* for
        JPEG/WEBP) so the user sees any encoding artefacts before committing
        to the conversion.  Falls back to the source thumbnail if the
        in-memory conversion fails (e.g. for DDS).
        """
        if not path or not os.path.isfile(path):
            self.clear()
            return
        self._start_loader(_ConvertedThumbLoader(path, target_fmt, quality))

    def _start_loader(self, loader):
        """Disconnect and stop any stale loader, then start *loader*."""
        self._stop_loader()
        request_id = self._load_request_id
        self._meta_label.setText("Loading…")
        self._loader = loader
        self._loader_connection = _PreviewLoadConnection(self, loader, request_id)
        self._loader.start()

    def clear(self):
        self._stop_loader()
        self._current_pix = None
        self._set_placeholder()
        self._meta_label.setText("Select a file to preview")

    def closeEvent(self, event):
        self._stop_loader()
        super().closeEvent(event)

    def _stop_loader(self) -> None:
        self._load_request_id += 1
        connection = self._loader_connection
        self._loader = None
        self._loader_connection = None
        if connection is not None:
            connection.stop()

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_loaded(self, request_id: int, qimg: QImage, meta: str):
        if request_id != self._load_request_id:
            return
        # Store the full pixmap so _update_display_pix can re-scale it any
        # time the pane changes size (e.g., window resize or splitter drag).
        self._current_pix = QPixmap.fromImage(qimg)
        # Guard against a zero/tiny label size when the widget hasn't been
        # laid out yet (the thread may finish before the first layout pass).
        available = self._img_label.size()
        if available.width() < 20 or available.height() < 20:
            available = QSize(
                max(self._current_pix.width(), self._PLACEHOLDER_MIN_WIDTH),
                max(self._current_pix.height(), self._PLACEHOLDER_MIN_HEIGHT),
            )
            scaled = self._current_pix.scaled(
                available,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_label.setPixmap(scaled)
        else:
            self._update_display_pix()
        self._meta_label.setText(meta)

    def _on_failed(self, request_id: int, err: str):
        if request_id != self._load_request_id:
            return
        self._current_pix = None
        self._set_placeholder()
        self._meta_label.setText(f"Preview unavailable\n{err[:80]}")
