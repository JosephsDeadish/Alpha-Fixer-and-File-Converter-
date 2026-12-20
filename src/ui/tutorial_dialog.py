"""
Interactive Tutorial Dialog (item 35).

Opens a step-by-step tutorial that introduces the main tools and features of
the application with fun, friendly descriptions and keyboard-shortcut hints.
"""

from html import escape
from ..core.settings_manager import SELECTIVE_ALPHA_UI_ZONE_COUNT

from ._ui_utils import fit_dialog_to_screen

from PyQt6.QtCore import Qt, QTimer, QEvent
from PyQt6.QtGui import QFont, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QProgressBar, QScrollArea, QWidget, QBoxLayout, QSizePolicy, QLayout,
)


_TUTORIAL_STEPS = [
    {
        "icon": "🐼",
        "title": "Welcome to FORMATOMANCER: Alpha & Media Alchemy!",
        "body": (
            "This app lets you <b>convert images between formats</b>, "
            "<b>fix or adjust transparency (alpha channels)</b>, and "
            "<b>paint custom alpha zones</b> on individual images.\n\n"
            "Use the tabs at the top to switch between tools.\n\n"
            "Press <b>Next</b> to begin the tour, or press <b>Esc</b> to close."
        ),
        "tip": "💡  Tip: You can drag & drop files directly onto the file list in any tool.",
        "body_is_html": True,
        "shortcut": None,
    },
    {
        "icon": "🔄",
        "title": "File Converter",
        "body": (
            "The <b>File Converter</b> tab lets you convert one or many images "
            "to a different format all at once — PNG, JPEG, WebP, TIFF, BMP, TGA, and more.\n\n"
            "1. <b>Add Files</b> — click 'Add Files' or drag images onto the list.\n"
            "2. <b>Choose a Format</b> — pick the output format from the dropdown.\n"
            "3. <b>Run Conversion</b> — click the Convert button and watch the progress.\n\n"
            "After conversion you can choose to delete the originals."
        ),
        "tip": "💡  Tip: Hold Ctrl and click to select multiple files at once.",
        "body_is_html": True,
        "shortcut": "Ctrl+Enter to start conversion",
    },
    {
        "icon": "🖼",
        "title": "Alpha & RGBA Adjuster",
        "body": (
            "The <b>Alpha & RGBA Adjuster</b> lets you globally change the "
            "transparency of images — increase it, decrease it, or clamp it to "
            "a specific range.\n\n"
            "• Use the <b>Alpha sliders</b> to set min / max / target values.\n"
            "• Click <b>Detect Atlas</b> to find individual sprites in a sprite sheet.\n"
            "• Enable <b>Highlight Alpha Values</b> to see a heat-map of the "
            "transparency across the image.\n\n"
            "The live preview updates as you drag the sliders."
        ),
        "tip": "💡  Tip: Right-click the preview to copy alpha zones to Alpha Painter.",
        "body_is_html": True,
        "shortcut": "Ctrl+Z to undo; Ctrl+Enter to process",
    },
    {
        "icon": "🎭",
        "title": "Alpha Painter",
        "body": (
            "The <b>Alpha Painter</b> tool lets you <b>paint zones</b> on an "
            "image and assign a different alpha (transparency) value to each zone.\n\n"
            "• Choose a drawing tool: Freehand, Line, Rectangle, Ellipse, or Fill.\n"
            "• Set the zone's alpha (0 = fully transparent, 255 = fully opaque).\n"
            f"• Use {SELECTIVE_ALPHA_UI_ZONE_COUNT} independent colour-coded zones per image.\n"
            "• Press <b>Ctrl+Z</b> to undo strokes, or the floating Undo button.\n\n"
            "When you're happy, click <b>Save Result</b> to write the new PNG."
        ),
        "tip": "💡  Tip: Right-click on the canvas to paste zones from the Alpha Adjuster.",
        "body_is_html": True,
        "shortcut": "Ctrl+Z undo · Ctrl+Y redo · Ctrl+S save",
    },
    {
        "icon": "🎞",
        "title": "GIF Builder",
        "body": (
            "The <b>GIF Builder</b> lets you assemble animated GIFs from still "
            "images, animated GIFs, animated WebP files, and video.\n\n"
            "1. Add frames from files or folders; animations contribute all their frames.\n"
            "2. Drag them to reorder the sequence.\n"
            "3. Set the frame delay (speed) and loop count.\n"
            "4. Click <b>Build GIF</b> to generate the animated file.\n\n"
            "Your built GIFs show up in the History tab with an animated thumbnail."
        ),
        "tip": "💡  Tip: You can right-click frames to remove or duplicate them.",
        "body_is_html": True,
        "shortcut": None,
    },
    {
        "icon": "🎬",
        "title": "Video Builder",
        "body": (
            "The <b>Video Builder</b> dialog lets you combine video clips and "
            "still images or GIFs into a single export.\n\n"
            "• Add source clips, split a moving clip at the playhead, and insert media between the halves.\n"
            "• Adjust per-clip speed for videos/GIFs or how long still images stay on screen.\n"
            "• MP4 export can keep source audio from video clips, mute it, or change the output volume. Preview playback stays silent.\n"
            "• Set the export format (MP4 or GIF) and frame rate.\n"
            "• Click <b>Export</b> to render the output.\n\n"
            "Note: Video import and MP4 export need imageio, imageio-ffmpeg, and "
            "FFmpeg, ideally bundled or available from the system. If those video "
            "dependencies are unavailable, GIF export from images/GIFs still works."
        ),
        "tip": "💡  Tip: Disc-image formats (.iso, .umd, .bin) are experimental — "
               "they work when the image contains a demuxable video track.",
        "body_is_html": True,
        "shortcut": None,
    },
    {
        "icon": "⚙",
        "title": "Settings & Themes",
        "body": (
            "Click the <b>⚙ Settings</b> button (top-right) to customise everything:\n\n"
            "• <b>Theme</b> — choose from dozens of preset themes or build your own.\n"
            "• <b>Effects</b> — click animations, mouse trails, background drips, and more.\n"
            "• <b>Sounds</b> — enable sound effects for actions like conversion and errors.\n"
            "• <b>UI Scaling</b> — adjust font size, button height, spacing, and border style.\n"
            "• <b>History</b> — control how many past runs are saved per tool.\n"
            "• <b>Shortcuts</b> — remap keyboard shortcuts to your liking (press F1)."
        ),
        "tip": "💡  Tip: Hover over any control to see a helpful tooltip.",
        "body_is_html": True,
        "shortcut": "F1 for keyboard shortcuts · ⚙ for settings",
    },
]


class TutorialDialog(QDialog):
    """Step-by-step interactive tutorial dialog (item 35)."""

    def __init__(self, parent=None, theme_name: str = ""):
        super().__init__(parent)
        self._step = 0
        self._total = len(_TUTORIAL_STEPS)
        self._theme_name = theme_name

        self.setWindowTitle("📚  Interactive Tutorial")
        self.setMinimumSize(320, 240)
        self.resize(640, 480)
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self._build_ui()
        self._show_step(0)

        # Keyboard navigation: Left/Right arrows advance steps.
        self._shortcut_next = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        self._shortcut_next.activated.connect(self._next)
        self._shortcut_prev = QShortcut(QKeySequence(Qt.Key.Key_Left), self)
        self._shortcut_prev.activated.connect(self._prev)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        # Progress bar
        self._progress = QProgressBar()
        self._progress.setRange(0, self._total - 1)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(6)
        root.addWidget(self._progress)

        # Scroll all guidance together: large-font tips and headings can exceed
        # a short screen even when the body alone is scrollable.
        outer = root
        scroll = self._body_scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        root.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        # Step counter label
        self._counter_lbl = QLabel("Step 1 / " + str(self._total))
        self._counter_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._counter_lbl.setProperty("toolGuidance", True)
        self._counter_lbl.setWordWrap(True)
        root.addWidget(self._counter_lbl)

        # Icon + title row
        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        self._icon_lbl = QLabel("🐼")
        icon_font = QFont()
        icon_font.setFamilies(["Segoe UI Emoji", "Noto Color Emoji", "Apple Color Emoji", "sans-serif"])
        icon_font.setPointSize(32)
        self._icon_lbl.setFont(icon_font)
        self._icon_lbl.setFixedWidth(56)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(self._icon_lbl)

        self._title_lbl = QLabel()
        title_font = QFont()
        title_font.setPointSize(14)
        title_font.setBold(True)
        self._title_lbl.setFont(title_font)
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        header_row.addWidget(self._title_lbl, 1)
        root.addLayout(header_row)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        root.addWidget(sep)

        self._body_lbl = QLabel()
        self._body_lbl.setWordWrap(True)
        self._body_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._body_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._body_lbl.setOpenExternalLinks(False)
        self._body_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._body_lbl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        root.addWidget(self._body_lbl)

        # Tip label
        self._tip_lbl = QLabel()
        self._tip_lbl.setWordWrap(True)
        self._tip_lbl.setProperty("toolGuidance", True)
        root.addWidget(self._tip_lbl)

        # Shortcut hint
        self._shortcut_lbl = QLabel()
        self._shortcut_lbl.setWordWrap(True)
        self._shortcut_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._shortcut_lbl.setProperty("toolGuidance", True)
        root.addWidget(self._shortcut_lbl)
        root.addStretch(1)

        # Navigation buttons
        nav_host = QWidget()
        nav_host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        nav_row = QHBoxLayout(nav_host)
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self._btn_prev = QPushButton("◀  Previous")
        self._btn_prev.setMinimumHeight(30)
        self._btn_prev.setToolTip("Go to the previous tutorial step.  (← arrow key)")
        self._btn_prev.clicked.connect(self._prev)

        self._btn_next = QPushButton("Next  ▶")
        self._btn_next.setMinimumHeight(30)
        self._btn_next.setDefault(True)
        self._btn_next.setToolTip("Go to the next tutorial step.  (→ arrow key)")
        self._btn_next.clicked.connect(self._next)

        btn_close = self._btn_close = QPushButton("✕  Close")
        btn_close.setMinimumHeight(30)
        btn_close.setToolTip("Close the tutorial.")
        btn_close.clicked.connect(self.close)

        nav_row.addWidget(self._btn_prev)
        nav_row.addStretch(1)
        nav_row.addWidget(btn_close)
        nav_row.addStretch(1)
        nav_row.addWidget(self._btn_next)
        nav_row.setDirection(QBoxLayout.Direction.TopToBottom)
        self._nav_layout = nav_row
        outer.addWidget(nav_host)
        QWidget.setTabOrder(self._body_lbl, self._btn_prev)
        QWidget.setTabOrder(self._btn_prev, self._btn_close)
        QWidget.setTabOrder(self._btn_close, self._btn_next)
        self._nav_update_timer = QTimer(self)
        self._nav_update_timer.setSingleShot(True)
        self._nav_update_timer.timeout.connect(self._update_navigation_layout)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(lambda: fit_dialog_to_screen(self))

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    def _show_step(self, idx: int) -> None:
        idx = max(0, min(idx, self._total - 1))
        self._step = idx
        step = _TUTORIAL_STEPS[idx]

        self._icon_lbl.setText(step["icon"])
        self._title_lbl.setText(step["title"])

        body_text = step["body"]
        if step.get("body_is_html"):
            body_html = body_text.replace("\n", "<br>")
        else:
            body_html = escape(body_text).replace("\n", "<br>")
        self._body_lbl.setText(body_html)
        self._body_scroll.verticalScrollBar().setValue(0)
        self._body_scroll.horizontalScrollBar().setValue(0)

        tip = step.get("tip", "")
        self._tip_lbl.setText(tip)
        self._tip_lbl.setVisible(bool(tip))

        sc = step.get("shortcut")
        if sc:
            self._shortcut_lbl.setText(f"⌨  {sc}")
            self._shortcut_lbl.setVisible(True)
        else:
            self._shortcut_lbl.setVisible(False)

        self._progress.setValue(idx)
        self._counter_lbl.setText(f"Step {idx + 1} / {self._total}")
        self._btn_prev.setEnabled(idx > 0)
        self._btn_next.setText(
            "Finish  ✓" if idx == self._total - 1 else "Next  ▶"
        )
        self._update_navigation_layout()

    def _update_navigation_layout(self):
        row = getattr(self, "_nav_layout", None)
        if row is None:
            return
        margins = self.layout().contentsMargins()
        needed = (sum(max(button.minimumWidth(), button.sizeHint().width())
                      for button in (self._btn_prev, self._btn_close, self._btn_next))
                  + 4 * row.spacing() + margins.left() + margins.right() + 16)
        direction = (QBoxLayout.Direction.TopToBottom if self.width() < needed
                     else QBoxLayout.Direction.LeftToRight)
        if row.direction() != direction:
            row.setDirection(direction)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._update_navigation_layout()

    def event(self, event):
        result = super().event(event)
        timer = getattr(self, "_nav_update_timer", None)
        if timer is not None and event.type() in (
            QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
        ):
            timer.start(0)
        return result

    def _next(self) -> None:
        if self._step < self._total - 1:
            self._show_step(self._step + 1)
        else:
            self.close()

    def _prev(self) -> None:
        if self._step > 0:
            self._show_step(self._step - 1)

    def showEvent(self, event):
        super().showEvent(event)
        self._update_navigation_layout()
        fit_dialog_to_screen(self)
        self._fit_timer.start(0)
