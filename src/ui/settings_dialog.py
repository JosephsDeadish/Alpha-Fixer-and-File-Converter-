"""
Settings / Customization dialog.
"""
import json
import os

from PyQt6 import sip
from PyQt6.QtCore import pyqtSignal, Qt, QPoint, QPointF, QRect, QSize, QTimer, QSignalBlocker, QEvent
from PyQt6.QtGui import QColor, QImage, QImageReader, QMovie, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QTabWidget, QWidget, QGridLayout, QCheckBox as QtCheckBox,
    QLineEdit, QColorDialog, QGroupBox, QScrollArea,
    QMessageBox, QInputDialog, QSpinBox, QFileDialog, QSlider,
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox,
    QFrame, QPlainTextEdit, QTextEdit, QSizePolicy, QStyle, QStyleOptionButton,
)

from .theme_engine import (DEFAULT_THEME, PRESET_THEMES, HIDDEN_THEMES, THEME_DESCRIPTIONS,
                           THEME_EFFECTS, resolve_click_effect, _painted_color, _readable_color)
from .tooltip_manager import TOOLTIP_MODES, TOOLTIP_MODE_ITEM_TIPS, normalize_tooltip_mode
from ..core.settings_manager import (
    DEFAULT_CUSTOM_EMOJI,
    get_ui_scale_factor,
    get_ui_scale_presets,
)
from .video_tool import _IMAGE_EXTS, _VIDEO_EXTS

# Maximum character length accepted as a directly-typed custom emoji.
# Emoji can be multi-codepoint sequences (e.g. 🏴‍☠️ = 7 code units) but are
# never longer than ~8 chars; this guards against adding entire search strings.
_MAX_CUSTOM_EMOJI_LEN = 8
_MAX_CUSTOM_BG_RECENTS = 5
_SETTINGS_BACKUP_SCOPE_NOTE = "History and unlock progress stay in the app."

# Trail slider range constants
_TRAIL_LENGTH_MIN = 10
_TRAIL_LENGTH_MAX = 200
_TRAIL_LENGTH_DEFAULT = 50
_TRAIL_FADE_MIN = 1
_TRAIL_FADE_MAX = 10
_TRAIL_FADE_DEFAULT = 5
_TRAIL_INTENSITY_MIN = 10
_TRAIL_INTENSITY_MAX = 100
_TRAIL_INTENSITY_DEFAULT = 100

_APPLICATION_GUARD: QApplication | None = None


class QCheckBox(QtCheckBox):
    """Paint a legible state mark independently of Qt's stylesheet indicator."""

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        theme = {**DEFAULT_THEME, **getattr(self.window(), "_theme", {})}
        background = _painted_color(theme["background"], DEFAULT_THEME["background"])
        surface = _painted_color(theme["surface"], background)
        fill = _painted_color(
            theme["surface"] if not self.isEnabled() else
            theme["accent"] if self.isChecked() else theme["input_bg"], surface)
        ink = _readable_color((fill,), theme["text"], theme["panda_white"])
        border = _readable_color((fill,), theme["border"], theme["text"])
        if self.isEnabled() and (self.hasFocus() or self.underMouse()):
            border = ink

        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(rect, QColor(surface))
        pen = QPen(QColor(border), 2)
        if not self.isEnabled():
            pen.setStyle(Qt.PenStyle.DashLine)
        elif self.hasFocus():
            pen.setStyle(Qt.PenStyle.DotLine)
        elif self.underMouse():
            pen.setWidth(3)
        painter.setPen(pen)
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 3, 3)
        if self.isChecked():
            painter.setPen(QPen(QColor(ink), 2.5, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(QPointF(rect.left() + rect.width() * .25, rect.center().y()),
                             QPointF(rect.left() + rect.width() * .43, rect.top() + rect.height() * .68))
            painter.drawLine(QPointF(rect.left() + rect.width() * .43, rect.top() + rect.height() * .68),
                             QPointF(rect.left() + rect.width() * .77, rect.top() + rect.height() * .32))


def _ensure_qapplication() -> QApplication:
    global _APPLICATION_GUARD
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
        _APPLICATION_GUARD = app
    return app


def _label_width(text_sample: str) -> int:
    """Return a minimum pixel width wide enough for *text_sample* at the
    current application font, plus a small 4-pixel margin.  This replaces
    ``setFixedWidth(N)`` hard-codes so slider value labels scale with the
    system font size and HiDPI settings.
    """
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QFontMetrics
    fm = QFontMetrics(QApplication.font())
    return fm.horizontalAdvance(text_sample) + 4


def _background_file_filter() -> str:
    """Return the file-picker filter for custom background media."""
    image_patterns = " ".join(f"*{ext}" for ext in sorted(_IMAGE_EXTS))
    video_patterns = " ".join(f"*{ext}" for ext in sorted(_VIDEO_EXTS))
    return ";;".join([
        f"All Supported Media ({image_patterns} {video_patterns})",
        f"Images ({image_patterns})",
        f"Videos ({video_patterns})",
        "All Files (*)",
    ])


def _parse_recent_background_paths(raw) -> list[str]:
    """Return a de-duplicated list of recent custom background paths."""
    if not raw:
        return []
    try:
        paths = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(paths, list):
        return []
    result: list[str] = []
    for item in paths:
        if isinstance(item, str):
            path = item.strip()
            if path and path not in result:
                result.append(path)
    return result[:_MAX_CUSTOM_BG_RECENTS]

# Human-friendly labels for click-effect keys, in display order
_EFFECT_OPTIONS = [
    ("default",      "Default — Pink sparks ✨"),
    ("gore",         "Gore — Blood splatter 🩸"),
    ("bat",          "Bat Cave — Bats fly out 🦇"),
    ("rainbow",      "Rainbow Chaos — Unicorns & rainbows 🌈"),
    ("otter",        "Otter Cove — Cute otter burst 🦦"),
    ("galaxy",       "Galaxy — Stars & space dust ✦"),
    ("galaxy_otter", "Galaxy Otter — Space otters 🦦✦"),
    ("goth",         "Goth — Skulls & shadows 💀"),
    ("neon",         "Neon — Electric lightning bolts ⚡"),
    ("fire",         "Fire — Rising flames 🔥"),
    ("ice",          "Ice — Snowflakes & frost ❄"),
    ("sparkle",      "Sparkle — Glittering star crystals ✨❄"),
    ("panda",        "Panda — Cute panda shower 🐼"),
    ("sakura",       "Sakura — Cherry blossom petals 🌸"),
    ("fairy",        "Fairy Garden — Glitter & magic wands 🪄✨"),
    ("ocean",        "Deep Ocean — Bubbles & sea creatures 🦑🫧"),
    ("ripple",       "Ripple — Water splash & waves 💧🌊"),
    ("mermaid",      "Mermaid — Magical sea creatures 🧜🐠"),
    ("shark",        "Shark — Bite & oceanic carnage 🦈🩸"),
    ("alien",        "Alien — UFO abduction beams 🛸👽"),
    ("slither",      "Snake Pit — Slithering serpent trail 🐍"),
    ("ghost",        "Ghost — Ghostly wisps 👻"),
    ("slime",        "Slime — Gooey drips and blobs 🟢"),
    ("noodle",       "Noodle — Noodles and food 🍜"),
    ("custom",       "Custom — Your own emoji 🎨"),
]

class ColorButton(QPushButton):
    """A button that shows a color swatch and opens a color picker."""
    color_changed = pyqtSignal(str)

    def __init__(self, color: str = "#ffffff", parent=None):
        super().__init__(parent)
        self._color = color
        self._update_style()
        self.clicked.connect(self._pick)
        # Size is font-relative so it scales correctly on HiDPI / large-font
        # systems.  em ≈ point size of the application font in pixels.
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(QApplication.font())
        em = fm.height()
        self.setFixedSize(int(em * 3.2), int(em * 1.6))

    def color(self) -> str:
        return self._color

    def set_color(self, color: str):
        self._color = color
        self._update_style()

    def _update_style(self):
        self.setStyleSheet(
            f"QPushButton {{ background-color: {self._color}; border: 1px solid #888; border-radius: 4px; }}"
        )

    def _pick(self):
        c = QColorDialog.getColor(QColor(self._color), self, "Pick Color")
        if c.isValid():
            self._color = c.name()
            self._update_style()
            self.color_changed.emit(self._color)


class _BackgroundPathEdit(QLineEdit):
    """Line edit that accepts dropped local files for background selection."""

    def __init__(self, parent=None):
        _ensure_qapplication()
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.setText(url.toLocalFile())
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class _BackgroundPreviewLabel(QLabel):
    """Preview label that rescales the loaded background pixmap on resize."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source_pixmap = QPixmap()
        self._movie: QMovie | None = None
        self._movie_scaled_size = QSize()
        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(False)
        self._frame_timer.timeout.connect(self._advance_frame)
        self._frames: list[QPixmap] = []
        self._frame_delays: list[int] = []
        self._frame_index = 0

    def _fit_movie_size(self, movie: QMovie, target: QSize) -> QSize:
        source = movie.currentPixmap().size()
        if source.isEmpty():
            source = QImageReader(movie.fileName()).size()
        if source.isEmpty():
            source = movie.frameRect().size()
        if source.isEmpty() or target.isEmpty():
            return QSize()
        return source.scaled(target, Qt.AspectRatioMode.KeepAspectRatio)

    def _sync_preview_size(self) -> None:
        if self._movie is not None:
            target = self.contentsRect().size()
            scaled_size = self._fit_movie_size(self._movie, target)
            if not scaled_size.isEmpty() and scaled_size != self._movie_scaled_size:
                self._movie.setScaledSize(scaled_size)
                self._movie_scaled_size = scaled_size
        elif self._frames:
            self._refresh_animated_frame()
        else:
            self._refresh_pixmap()

    def set_preview_pixmap(self, pixmap: QPixmap) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        self._frame_timer.stop()
        self._frames = []
        self._frame_delays = []
        self._movie_scaled_size = QSize()
        self._source_pixmap = QPixmap(pixmap)
        self._refresh_pixmap()

    def set_preview_movie(self, movie: QMovie) -> None:
        self._source_pixmap = QPixmap()
        self._frame_timer.stop()
        self._frames = []
        self._frame_delays = []
        if self._movie is not None:
            self._movie.stop()
        self._movie = movie
        movie.setParent(self)
        target = self.contentsRect().size()
        self._movie_scaled_size = self._fit_movie_size(movie, target)
        if not self._movie_scaled_size.isEmpty():
            movie.setScaledSize(self._movie_scaled_size)
        self.setText("")
        self.setMovie(movie)
        movie.start()

    def set_preview_frames(self, frames: list[QPixmap], delays_ms: list[int]) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        self._movie_scaled_size = QSize()
        self._source_pixmap = QPixmap()
        self._frame_timer.stop()
        self._frames = [QPixmap(frame) for frame in frames if not frame.isNull()]
        self._frame_delays = [max(20, int(delay)) for delay in delays_ms[:len(self._frames)]]
        self._frame_index = 0
        if not self._frames:
            self.set_preview_message("Preview unavailable")
            return
        self._refresh_animated_frame()
        if len(self._frames) > 1:
            self._schedule_next_frame()

    def set_preview_message(self, message: str) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        self._movie_scaled_size = QSize()
        self._source_pixmap = QPixmap()
        self._frame_timer.stop()
        self._frames = []
        self._frame_delays = []
        self.setPixmap(QPixmap())
        self.setText(message)

    def clear_preview(self) -> None:
        self.set_preview_message("No preview available")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_preview_size()

    def resize(self, *args) -> None:  # noqa: A003
        super().resize(*args)
        self._sync_preview_size()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self._sync_preview_size()
        return super().event(event)

    def _refresh_pixmap(self) -> None:
        if self._source_pixmap.isNull():
            return
        if self._movie is not None:
            return
        if self._frames:
            return
        target = self.contentsRect().size()
        if target.width() <= 0 or target.height() <= 0:
            return
        self.setText("")
        self.setPixmap(
            self._source_pixmap.scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _refresh_animated_frame(self) -> None:
        if not self._frames:
            return
        target = self.contentsRect().size()
        if target.width() <= 0 or target.height() <= 0:
            return
        frame = self._frames[self._frame_index % len(self._frames)]
        self.setText("")
        self.setPixmap(
            frame.scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _schedule_next_frame(self) -> None:
        if not self._frames:
            self._frame_timer.stop()
            return
        delay = self._frame_delays[self._frame_index % len(self._frame_delays)] if self._frame_delays else 100
        self._frame_timer.start(delay)

    def _advance_frame(self) -> None:
        if not self._frames:
            self._frame_timer.stop()
            return
        self._frame_index = (self._frame_index + 1) % len(self._frames)
        self._refresh_animated_frame()
        self._schedule_next_frame()


class SettingsDialog(QDialog):
    theme_changed = pyqtSignal(dict)
    settings_changed = pyqtSignal()
    # Emitted the very first time the user changes the tooltip mode.
    # MainWindow connects this to trigger the Secret Skeleton unlock.
    first_tooltip_mode_change = pyqtSignal()
    # Emitted the very first time the user enables cursor animation.
    # MainWindow connects this to trigger the Toxic Neon unlock.
    first_cursor_anim_enabled = pyqtSignal()
    # Emitted the very first time the user selects a different theme preset.
    # MainWindow connects this to trigger the Candy Land unlock.
    first_theme_changed = pyqtSignal()
    # Emitted the very first time the user enables the mouse trail.
    # MainWindow connects this to trigger the Midnight Forest unlock.
    first_trail_enabled = pyqtSignal()

    def __init__(self, settings_manager, parent=None, tooltip_mgr=None):
        super().__init__(parent)
        self._settings = settings_manager
        self._tooltip_mgr = None
        self._theme = settings_manager.get_theme()
        name = self._theme.get("name", "")
        saved = settings_manager.get_saved_themes()
        self._active_theme_selection = (
            ("saved", name) if saved.get(name) == self._theme else
            ("preset", name) if name in PRESET_THEMES else
            ("hidden", name) if name in HIDDEN_THEMES else None
        )
        self._color_buttons: dict[str, ColorButton] = {}
        # Debounce timer for theme preset combo: delay live theme apply by
        # 120 ms to prevent lag when the user scrolls quickly through themes.
        from PyQt6.QtCore import QTimer
        self._theme_debounce = QTimer(self)
        self._theme_debounce.setSingleShot(True)
        self._theme_debounce.setInterval(350)  # item 54: increased for less scrolling lag; was 200 ms
        self._theme_debounce.timeout.connect(self._on_preset_selected_live)
        # Debounce timer for small combos (tooltip mode/style, sound profile etc.)
        # so rapid scroll events don't cause repeated QSettings I/O (item 79).
        self._misc_combo_debounce = QTimer(self)
        self._misc_combo_debounce.setSingleShot(True)
        self._misc_combo_debounce.setInterval(200)
        self._misc_combo_debounce.timeout.connect(self._flush_misc_combo_changes)
        # Pending values accumulated until the debounce fires.
        self._misc_combo_pending: dict[str, str] = {}
        # Last-used values for "Use theme" combos (item 1): restored when
        # the user unchecks "Use theme X" to revert to their manual choice.
        self._last_trail_style = "dots"
        self._last_effect_key = "default"
        self._last_cursor_key = "Default"
        self._last_sound_profile = "soft"
        self._last_btn_anim = "press"
        self.setWindowTitle("Settings & Customization 🐼")
        # Adaptive minimum size: shrink proportionally on small or low-resolution
        # screens so the dialog is never forced off the visible area.  We keep the
        # floor generous enough that all content remains usable; the scroll areas
        # inside each tab mean even a 400×320 window can reach every control.
        screen = (self.parent().screen() if self.parent() is not None
                  else None) or QApplication.primaryScreen()
        if screen is not None:
            ag = screen.availableGeometry()
            min_w = max(1, min(ag.width(), 480, max(440, int(ag.width() * 0.45))))
            min_h = max(1, min(ag.height(), 520, max(340, int(ag.height() * 0.45))))
        else:
            min_w, min_h = 480, 520
            ag = None
        self.setMinimumSize(min_w, min_h)
        # Set an initial size that fits the screen; the showEvent also clamps it
        # but this avoids an initial oversized paint on some platforms.  Leave at
        # least 100 px of margin so the dialog doesn't crowd the desktop.
        init_w = min(1020, max(min_w, ag.width() - 80)) if ag is not None else min_w
        init_h = min(680, max(min_h, ag.height() - 100)) if ag is not None else min_h
        self.resize(init_w, init_h)
        self._setup_ui()
        self._setup_effect_modes()
        self._load_values()
        self.theme_changed.connect(self._update_checkbox_indicators)
        if tooltip_mgr is not None:
            self.register_tooltips(tooltip_mgr)

    def _update_checkbox_indicators(self, _theme):
        for checkbox in self.findChildren(QCheckBox):
            checkbox.update()

    def _flush_pending_preferences(self) -> None:
        if self._theme_debounce.isActive():
            self._theme_debounce.stop()
            self._on_preset_selected_live()
        self._misc_combo_debounce.stop()
        if self._misc_combo_pending:
            self._flush_misc_combo_changes()

    def done(self, result: int) -> None:
        self._flush_pending_preferences()
        self._settings.sync()
        super().done(result)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        search_row = QHBoxLayout()
        search_label = QLabel("Search settings:")
        self._settings_search = QLineEdit()
        self._settings_search.setClearButtonEnabled(True)
        self._settings_search.setPlaceholderText("Find a setting, control, or category…")
        self._settings_search.setAccessibleName("Search settings")
        self._settings_search.setAccessibleDescription(
            "Search all settings categories and reveal the matching controls."
        )
        search_label.setBuddy(self._settings_search)
        search_row.addWidget(search_label)
        search_row.addWidget(self._settings_search, 1)
        self._settings_search_status = QLabel("")
        search_row.addWidget(self._settings_search_status)
        layout.addLayout(search_row)
        self._custom_bg_overlay = _BackgroundPreviewLabel(self)
        self._custom_bg_overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._custom_bg_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._custom_bg_overlay.hide()
        self._custom_bg_overlay.lower()
        self._custom_bg_overlay.setStyleSheet("background: transparent; border: none;")
        self._settings_bg_overlay = self._custom_bg_overlay
        self._settings_bg_overlay_path = ""
        self._settings_bg_transparency_targets: list[QWidget] = []
        self.setStyleSheet(
            self.styleSheet()
            + (
                '\nQWidget[customBgTransparent="true"],'
                '\nQLabel[customBgTransparent="true"],'
                '\nQGroupBox[customBgTransparent="true"],'
                '\nQAbstractScrollArea[customBgTransparent="true"],'
                '\nQAbstractScrollArea[customBgTransparent="true"] > QWidget,'
                '\nQAbstractItemView[customBgTransparent="true"],'
                '\nQAbstractItemView[customBgTransparent="true"] > QWidget {'
                '\n    background: transparent;'
                '\n    background-color: transparent;'
                '\n    border-image: none;'
                '\n}'
                '\nQTabWidget[customBgTransparent="true"],'
                '\nQTabWidget[customBgTransparent="true"]::pane,'
                '\nQTabBar[customBgTransparent="true"] {'
                '\n    background: transparent;'
                '\n    background-color: transparent;'
                '\n}'
            )
        )
        self._live_settings_note = QLabel(
            "Changes save automatically; toggles and previews update live. "
            "Close keeps your changes."
        )
        self._live_settings_note.setWordWrap(True)
        layout.addWidget(self._live_settings_note)
        self._settings_tabs = QTabWidget()
        tabs = self._settings_tabs
        tabs.setDocumentMode(True)
        tabs.setUsesScrollButtons(True)
        tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        tabs.tabBar().setExpanding(False)

        # ================================================================
        # ---- Theme tab ----
        # ================================================================
        theme_tab = QWidget()
        tv = QVBoxLayout(theme_tab)
        tv.setContentsMargins(4, 4, 4, 4)  # item 50: tighter margins for more content on screen
        tv.setSpacing(4)  # item 50: reduced spacing between GroupBoxes
        effects_tab = QWidget()
        ev = QVBoxLayout(effects_tab)
        ev.setContentsMargins(6, 6, 6, 6)
        ev.setSpacing(6)
        master_effects_group = QGroupBox("Master Visual Effects")
        master_effects_layout = QVBoxLayout(master_effects_group)
        effects_intro = QLabel(
            "Visual effects are optional. Enable only the effects you want. "
            "Use theme keeps the active look; turn it off to choose a custom style. "
            "Turning an effect off keeps its saved preferences."
        )
        effects_intro.setWordWrap(True)
        master_effects_layout.addWidget(effects_intro)
        self._master_effects_check = QCheckBox("Master disable: turn off all visual effects")
        self._master_effects_check.setObjectName("masterEffectsCheck")
        self._master_effects_check.setAccessibleName("Master disable visual effects")
        self._master_effects_check.setAccessibleDescription(
            "Immediately suppress all decorative visual effects while preserving every saved individual effect preference."
        )
        self._master_effects_check.setToolTip(
            "Off/disabled effects are unmistakable: check to stop every decorative visual effect immediately.\n"
            "Uncheck to restore the saved enabled settings below; this control never clears saved choices."
        )
        master_effects_layout.addWidget(self._master_effects_check)
        ev.addWidget(master_effects_group)

        # ---- Preset GroupBox ----
        self._grp_preset_select = QGroupBox("Theme Presets, Backup, and Recovery")
        self._grp_preset_select.setAccessibleName("Theme preset, backup, and recovery tools")
        self._grp_preset_select.setAccessibleDescription(
            "Search, choose, save, export, and import theme presets and preferences backups from one place. "
            f"Export and import buttons create and restore JSON recovery backups without changing the active theme first. {_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        ps_vl = QVBoxLayout(self._grp_preset_select)
        ps_vl.setSpacing(4)
        ps_vl.setContentsMargins(6, 4, 6, 4)

        # Search/filter row
        search_row = QHBoxLayout()
        filter_label = QLabel("🔍 &Search:")
        search_row.addWidget(filter_label)
        self._theme_search = QLineEdit()
        filter_label.setBuddy(self._theme_search)
        self._theme_search.setAccessibleName("Search theme presets")
        self._theme_search.setPlaceholderText("Search themes or saved presets…")
        self._theme_search.setClearButtonEnabled(True)
        self._theme_search.setToolTip(
            "Type part of a theme or preset name to filter the list below.\n"
            "Press Enter to focus the first match; filtering only changes the list view, not the active theme."
        )
        self._theme_search.setAccessibleDescription(
            "Search theme presets and saved preferences backups by name. Press Enter to jump to the first match."
        )
        self._theme_search.installEventFilter(self)
        search_row.addWidget(self._theme_search, 1)
        ps_vl.addLayout(search_row)

        # Preset selection row
        psl = QGridLayout()
        psl.setHorizontalSpacing(8)
        psl.setVerticalSpacing(6)
        theme_label = QLabel("&Theme:")
        psl.addWidget(theme_label, 0, 0)
        self._theme_preset_combo = QComboBox()
        theme_label.setBuddy(self._theme_preset_combo)
        self._theme_preset_combo.setAccessibleName("Theme preset list")
        self._theme_preset_combo.setMinimumWidth(200)
        self._theme_preset_combo.setToolTip(
            "Choose an application theme.\n"
            "Locked entries stay greyed out until they are unlocked; hidden themes show unlock markers.\n"
            "Use the live preview pane below to compare layouts before applying a preset."
        )
        self._theme_preset_combo.setAccessibleDescription(
            "Select a theme preset. Use the search field above to filter the list, then compare the current theme with the live preview."
        )
        self._rebuild_theme_combo()
        psl.addWidget(self._theme_preset_combo, 0, 1, 1, 3)
        self._btn_save_theme = QPushButton("Save Theme Preset…")
        self._btn_delete_theme = QPushButton("Delete Theme Preset")
        self._btn_export_theme = QPushButton("Export Preferences Backup…")
        self._btn_import_theme = QPushButton("Import Preferences Backup…")
        self._btn_save_theme.setAccessibleName("Save theme preset")
        self._btn_save_theme.setAccessibleDescription(
            "Saves the current appearance settings as a custom theme preset for later reuse."
        )
        self._btn_delete_theme.setAccessibleName("Delete theme preset")
        self._btn_delete_theme.setAccessibleDescription(
            "Deletes the selected custom theme preset if it is not built in."
        )
        self._btn_save_theme.setMinimumWidth(75)
        self._btn_delete_theme.setMinimumWidth(62)
        self._btn_export_theme.setMinimumWidth(110)
        self._btn_import_theme.setMinimumWidth(110)
        self._btn_export_theme.setToolTip(
            "Export the current preferences to a JSON recovery backup.\n"
            "Use it to restore this install or move your look, layout, and other saved preferences to another install.\n"
            f"{_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        self._btn_import_theme.setToolTip(
            "Import preferences from a JSON recovery backup and apply them immediately.\n"
            "Use it to restore a saved look or bring preferences in from another install.\n"
            f"{_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        self._btn_export_theme.setAccessibleName("Export preferences backup")
        self._btn_export_theme.setAccessibleDescription(
            f"Exports the current preferences to a JSON recovery backup for safekeeping, recovery, or transfer. {_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        self._btn_import_theme.setAccessibleName("Import preferences backup")
        self._btn_import_theme.setAccessibleDescription(
            f"Imports a JSON recovery backup and applies it immediately so you can recover saved preferences or transfer them from another install. {_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        psl.addWidget(self._btn_save_theme, 1, 0)
        psl.addWidget(self._btn_delete_theme, 1, 1)
        psl.addWidget(self._btn_export_theme, 1, 2)
        psl.addWidget(self._btn_import_theme, 1, 3)
        psl.setColumnStretch(1, 1)
        psl.setColumnStretch(2, 1)
        psl.setColumnStretch(3, 1)
        ps_vl.addLayout(psl)
        self._preset_backup_note = QLabel(
            "Backups save theme, layout, shortcut, sound, and other preferences. "
            "Use export or import to keep a recovery copy before a big change, reinstalling, or moving to another install. "
            "Export and import apply immediately; the reset buttons below require a restart afterward. "
            f"{_SETTINGS_BACKUP_SCOPE_NOTE}"
        )
        self._preset_backup_note.setWordWrap(True)
        self._preset_backup_note.setProperty("settingsHint", True)
        self._preset_backup_note.setAccessibleName("Theme backup guidance")
        self._preset_backup_note.setAccessibleDescription(
            "Explains which settings are included in a recovery backup and which data stays local."
        )
        ps_vl.addWidget(self._preset_backup_note)
        tv.addWidget(self._grp_preset_select)

        # ---- Custom Background GroupBox (item 81) ----
        self._grp_custom_bg = QGroupBox("Custom Background & Live Preview")
        self._grp_custom_bg.setAccessibleName("Custom background and live preview settings")
        self._grp_custom_bg.setAccessibleDescription(
            "Choose a custom background file, compare the live preview, or follow the active theme background."
        )
        self._grp_custom_bg.setAcceptDrops(True)
        custom_bg_layout = QVBoxLayout(self._grp_custom_bg)
        custom_bg_layout.setSpacing(6)
        self._custom_bg_check = QCheckBox("Enable custom background (image / GIF / video)")
        self._custom_bg_check.setToolTip(
            "When enabled the application window background uses a custom image,\n"
            "animated GIF, or video file instead of the solid theme colour.\n"
            "Supported: the app's image formats plus the video formats supported by Video Builder.\n"
            "Drag a file into the path field below or browse for one; the preview updates when a valid file is chosen."
        )
        self._custom_bg_check.setAccessibleDescription(
            "Turns on a custom image, animated image, GIF, or video background and reveals the file picker, recent-file list, and live preview."
        )
        self._custom_bg_check.setAccessibleName("Enable custom background media")
        self._custom_bg_check.setAccessibleDescription(
            "Turns on a custom image, animated image, GIF, or video background instead of the solid theme colour. You can also drag a local file into the path field below."
        )
        custom_bg_layout.addWidget(self._custom_bg_check)
        # Sub-container: hidden when custom bg is disabled
        self._custom_bg_sub = QWidget()
        _cbg_vl = QVBoxLayout(self._custom_bg_sub)
        _cbg_vl.setContentsMargins(16, 0, 0, 0)
        _cbg_vl.setSpacing(4)
        self._use_theme_bg_check = QCheckBox(
            "Follow active theme background instead of a custom file"
        )
        self._use_theme_bg_check.setToolTip(
            "Use the active theme's built-in background instead of the custom file below.\n"
            "Uncheck it to return to a custom file or the plain solid colour."
        )
        self._use_theme_bg_check.setAccessibleName("Use theme background instead of custom file")
        self._use_theme_bg_check.setAccessibleDescription(
            "Uses the active theme's built-in background instead of a custom background file."
        )
        self._use_theme_bg_check.setChecked(False)
        _cbg_vl.addWidget(self._use_theme_bg_check)
        self._custom_bg_theme_info_lbl = QLabel(
            "The active theme background is overriding the custom file. Turn it off to use the selected media file."
        )
        self._custom_bg_theme_info_lbl.setProperty("settingsHint", True)
        self._custom_bg_theme_info_lbl.setWordWrap(True)
        self._custom_bg_theme_info_lbl.setVisible(False)
        self._custom_bg_theme_info_lbl.setAccessibleName("Theme background override notice")
        self._custom_bg_theme_info_lbl.setAccessibleDescription(
            "Explains that the active theme's built-in background is overriding the custom file selection."
        )
        _cbg_vl.addWidget(self._custom_bg_theme_info_lbl)
        self._custom_bg_status_lbl = QLabel("")
        self._custom_bg_status_lbl.setProperty("settingsHint", True)
        self._custom_bg_status_lbl.setWordWrap(True)
        self._custom_bg_status_lbl.setWordWrap(True)
        self._custom_bg_status_lbl.setVisible(False)
        self._custom_bg_status_lbl.setAccessibleName("Custom background status")
        self._custom_bg_status_lbl.setAccessibleDescription(
            "Shows whether the selected custom background file can be used and previews it when possible."
        )
        _cbg_vl.addWidget(self._custom_bg_status_lbl)
        # File picker row (hidden when use-theme is on)
        self._custom_bg_file_row = QWidget()
        _cbg_file_hl = QHBoxLayout(self._custom_bg_file_row)
        _cbg_file_hl.setContentsMargins(0, 0, 0, 0)
        _cbg_file_hl.addWidget(QLabel("Background file:"))
        self._custom_bg_path_edit = _BackgroundPathEdit()
        self._custom_bg_path_edit.setPlaceholderText(
            "Path to image, GIF, or video file…"
        )
        self._custom_bg_path_edit.setClearButtonEnabled(True)
        self._custom_bg_path_edit.setToolTip(
            "Full path to the background image, animated image, or video file.\n"
            "You can also drag a local file from Explorer/Finder onto this field.\n"
            "Use the clear button to remove the path."
        )
        self._custom_bg_path_edit.setAccessibleName("Custom background file path")
        self._custom_bg_path_edit.setAccessibleDescription(
            "Path to the custom background file that will be previewed live when custom backgrounds are enabled."
        )
        self._custom_bg_path_edit.setReadOnly(False)
        _cbg_file_hl.addWidget(self._custom_bg_path_edit, 1)
        self._custom_bg_browse_btn = QPushButton("Browse…")
        self._custom_bg_browse_btn.setMinimumWidth(90)
        self._custom_bg_browse_btn.setToolTip("Browse for a custom background image, GIF, or video file.")
        self._custom_bg_browse_btn.setAccessibleName("Browse custom background file")
        self._custom_bg_browse_btn.setAccessibleDescription(
            "Opens a file picker to choose a custom background image, animated image, GIF, or video."
        )
        _cbg_file_hl.addWidget(self._custom_bg_browse_btn)
        _cbg_vl.addWidget(self._custom_bg_file_row)
        self._custom_bg_preview = _BackgroundPreviewLabel()
        self._custom_bg_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._custom_bg_preview_path = ""
        self._custom_bg_preview.setFrameShape(QFrame.Shape.StyledPanel)
        self._custom_bg_preview.setMinimumSize(220, 124)
        self._custom_bg_preview.setWordWrap(True)
        self._custom_bg_preview.setVisible(False)
        self._custom_bg_preview.setAccessibleName("Custom background live preview")
        self._custom_bg_preview.setAccessibleDescription(
            "Shows a live preview of the selected background image, GIF, or video when one is available."
        )
        _cbg_vl.addWidget(self._custom_bg_preview)
        self._custom_bg_recent_row = QWidget()
        _cbg_recent_hl = QHBoxLayout(self._custom_bg_recent_row)
        _cbg_recent_hl.setContentsMargins(0, 0, 0, 0)
        _cbg_recent_hl.addWidget(QLabel("Recent backgrounds:"))
        self._custom_bg_recent_combo = QComboBox()
        self._custom_bg_recent_combo.setMinimumWidth(220)
        self._custom_bg_recent_combo.setToolTip(
            "Choose from recently used background files.\n"
            "Selecting an entry fills the background path field."
        )
        self._custom_bg_recent_combo.setAccessibleName("Recent background files")
        self._custom_bg_recent_combo.setAccessibleDescription(self._custom_bg_recent_combo.toolTip())
        _cbg_recent_hl.addWidget(self._custom_bg_recent_combo, 1)
        _cbg_vl.addWidget(self._custom_bg_recent_row)
        custom_bg_layout.addWidget(self._custom_bg_sub)

        def _background_status_text(enabled: bool, use_theme: bool, path: str) -> str:
            if not enabled or use_theme:
                return ""
            if not path:
                return "Choose an image, animated image, or video file to replace the solid theme background."
            if not os.path.isfile(path):
                return "Selected background file was not found."
            ext = os.path.splitext(path)[1].lower()
            if ext == ".gif":
                kind = "Animated GIF"
            elif ext in _VIDEO_EXTS:
                kind = "Video"
            elif ext in _IMAGE_EXTS:
                try:
                    from PIL import Image as _PILImage
                    with _PILImage.open(path) as img:
                        kind = "Animated image" if int(getattr(img, "n_frames", 1) or 1) > 1 else "Image"
                except Exception:
                    kind = "Image"
            else:
                kind = "Media"
            return f"{kind} selected: {os.path.basename(path)}"

        def _background_preview_pixmap(path: str) -> QPixmap:
            if not path or not os.path.isfile(path):
                return QPixmap()
            try:
                from ..core.file_converter import _is_compressed_svg, _open_image_for_preview
                if _is_compressed_svg(path):
                    from PIL.ImageQt import ImageQt

                    with _open_image_for_preview(path, 2048) as image:
                        return QPixmap.fromImage(ImageQt(image))
            except Exception:
                return QPixmap()
            pixmap = QPixmap(path)
            if not pixmap.isNull():
                return pixmap
            ext = os.path.splitext(path)[1].lower()
            if ext not in _VIDEO_EXTS:
                return QPixmap()
            try:
                import imageio.v2 as imageio
                from PyQt6.QtGui import QImage

                reader = imageio.get_reader(path)
                try:
                    frame = reader.get_data(0)
                finally:
                    reader.close()
                if getattr(frame, "ndim", 0) == 2:
                    h, w = frame.shape
                    qimg = QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_Grayscale8)
                else:
                    h, w = frame.shape[:2]
                    fmt = QImage.Format.Format_RGBA8888 if frame.shape[2] == 4 else QImage.Format.Format_RGB888
                    qimg = QImage(frame.data, w, h, frame.strides[0], fmt)
                return QPixmap.fromImage(qimg.copy())
            except Exception:
                return QPixmap()

        def _background_preview_movie(path: str) -> QMovie | None:
            if os.path.splitext(path)[1].lower() != ".gif":
                return None
            movie = QMovie(path)
            return movie if movie.isValid() else None

        def _refresh_recent_background_combo(selected_path: str = "") -> None:
            recent_paths = _parse_recent_background_paths(
                self._settings.get("custom_bg_recent_paths", "[]")
            )
            selected_path = selected_path.strip()
            with QSignalBlocker(self._custom_bg_recent_combo):
                self._custom_bg_recent_combo.clear()
                self._custom_bg_recent_combo.addItem("Choose a recent background…", "")
                for path in recent_paths:
                    label = os.path.basename(path) or path
                    if not os.path.isfile(path):
                        label = f"{label} (missing)"
                    self._custom_bg_recent_combo.addItem(label, path)
                if selected_path:
                    idx = self._custom_bg_recent_combo.findData(selected_path)
                    if idx >= 0:
                        self._custom_bg_recent_combo.setCurrentIndex(idx)
                    else:
                        self._custom_bg_recent_combo.setCurrentIndex(0)
                else:
                    self._custom_bg_recent_combo.setCurrentIndex(0)

        def _remember_recent_background(path: str) -> None:
            path = path.strip()
            if not path or not os.path.isfile(path):
                return
            recent_paths = [p for p in _parse_recent_background_paths(
                self._settings.get("custom_bg_recent_paths", "[]")
            ) if p != path and os.path.isfile(p)]
            recent_paths.insert(0, path)
            self._settings.set("custom_bg_recent_paths", json.dumps(recent_paths[:_MAX_CUSTOM_BG_RECENTS]))
            _refresh_recent_background_combo(path)

        def _on_recent_background_selected(index: int) -> None:
            path = self._custom_bg_recent_combo.itemData(index)
            if isinstance(path, str) and path:
                self._custom_bg_path_edit.setText(path)

        def _background_preview_frames(path: str) -> tuple[list[QPixmap], list[int]]:
            try:
                from PIL import Image as _PILImage

                with _PILImage.open(path) as img:
                    frame_count = int(getattr(img, "n_frames", 1) or 1)
                    if frame_count <= 1:
                        return [], []
                    frames: list[QPixmap] = []
                    delays: list[int] = []
                    for idx in range(frame_count):
                        img.seek(idx)
                        rgba = img.convert("RGBA")
                        qimg = QImage(
                            rgba.tobytes("raw", "RGBA"),
                            rgba.width,
                            rgba.height,
                            rgba.width * 4,
                            QImage.Format.Format_RGBA8888,
                        )
                        frames.append(QPixmap.fromImage(qimg.copy()))
                        delays.append(max(20, int(img.info.get("duration", 100) or 100)))
                    return frames, delays
            except Exception:
                return [], []

        def _background_preview_video_frames(path: str, max_frames: int = 24) -> tuple[list[QPixmap], list[int]]:
            try:
                import imageio.v2 as imageio

                reader = imageio.get_reader(path)
                try:
                    meta = reader.get_meta_data()
                    try:
                        fps = float(meta.get("fps") or 24.0)
                    except Exception:
                        fps = 24.0
                    fps = fps if fps > 0 else 24.0
                    delay = max(20, int(round(1000.0 / fps)))
                    frames: list[QPixmap] = []
                    for frame_index in range(max_frames):
                        try:
                            frame = reader.get_data(frame_index)
                        except IndexError:
                            break
                        except Exception:
                            if frame_index == 0:
                                raise
                            break
                        if getattr(frame, "ndim", 0) == 2:
                            h, w = frame.shape
                            qimg = QImage(
                                frame.data,
                                w,
                                h,
                                frame.strides[0],
                                QImage.Format.Format_Grayscale8,
                            )
                        else:
                            h, w = frame.shape[:2]
                            fmt = (
                                QImage.Format.Format_RGBA8888
                                if frame.shape[2] == 4
                                else QImage.Format.Format_RGB888
                            )
                            qimg = QImage(frame.data, w, h, frame.strides[0], fmt)
                        frames.append(QPixmap.fromImage(qimg.copy()))
                    if len(frames) > 1:
                        return frames, [delay] * len(frames)
                finally:
                    reader.close()
            except Exception:
                return [], []
            return [], []

        def _settings_background_transparency_targets() -> list[QWidget]:
            targets: list[QWidget] = []
            seen: set[int] = set()

            def _track(widget: QWidget | None) -> None:
                if widget is None or widget is self._settings_bg_overlay:
                    return
                ident = id(widget)
                if ident in seen:
                    return
                seen.add(ident)
                targets.append(widget)

            # Use the known container widgets directly rather than walking the
            # entire QObject tree. This keeps the overlay transparency list
            # stable even when tests repeatedly construct and destroy dialogs.
            for widget in (
                self,
                self._settings_tabs,
                self._settings_tabs.tabBar(),
                theme_tab,
                theme_scroll,
                effects_tab,
                effects_scroll,
                gen_tab,
                gen_scroll,
                sound_tab,
                sound_scroll,
                self._grp_preset_select,
                self._grp_custom_bg,
                self._grp_misc,
                self._grp_sound,
                grp_colors,
                grp_effect,
                grp_emoji,
                grp_hold,
                grp_bg_drip,
                grp_notif,
                grp_trail,
                grp_cursor,
                grp_btn_anim,
                grp_banner,
                grp_scale,
                grp_history,
                self._sound_sub_widget,
                self._click_effect_sub,
                self._hold_effect_sub,
                self._banner_anim_sub,
                self._btn_anim_sub,
                self._trail_sub,
                self._cursor_sub,
                self._bg_drip_sub,
                self._bg_flock_sub,
                self._bg_ambient_sub,
                self._notif_overlay_sub,
                self._custom_bg_sub,
                self._custom_bg_file_row,
                self._custom_bg_recent_row,
            ):
                _track(widget)
            return targets

        def _refresh_settings_background_transparency(enabled: bool) -> None:
            changed = False
            for widget in _settings_background_transparency_targets():
                try:
                    if bool(widget.property("customBgTransparent")) == enabled:
                        continue
                    if enabled:
                        widget._custom_bg_auto_fill_background = widget.autoFillBackground()
                    widget.setProperty("customBgTransparent", enabled)
                    widget.setAutoFillBackground(
                        False if enabled else widget._custom_bg_auto_fill_background
                    )
                    changed = True
                except Exception:
                    pass
            if changed:
                self.setStyleSheet(self.styleSheet())
            self._settings_bg_transparency_targets = _settings_background_transparency_targets()

        def _update_settings_background_overlay(enabled: bool, use_theme: bool, path: str) -> None:
            overlay = self._settings_bg_overlay
            geometry = self.rect()
            if overlay.geometry() != geometry:
                overlay.setGeometry(geometry)
            if not enabled or use_theme:
                overlay.clear_preview()
                overlay.hide()
                self._settings_bg_overlay_path = ""
                _refresh_settings_background_transparency(False)
                return
            if not path or not os.path.isfile(path):
                overlay.clear_preview()
                overlay.hide()
                self._settings_bg_overlay_path = ""
                _refresh_settings_background_transparency(False)
                return
            if self._settings_bg_overlay_path == path and not overlay.isHidden():
                _refresh_settings_background_transparency(True)
                return
            was_hidden = overlay.isHidden()

            def _show_settings_overlay() -> None:
                overlay.show()
                if was_hidden:
                    overlay.lower()
                self._settings_bg_overlay_path = path

            movie = _background_preview_movie(path)
            if movie is not None:
                overlay.set_preview_movie(movie)
                _show_settings_overlay()
                _refresh_settings_background_transparency(True)
                return
            if os.path.splitext(path)[1].lower() in _VIDEO_EXTS:
                frames, delays = _background_preview_video_frames(path)
                if frames:
                    overlay.set_preview_frames(frames, delays)
                    _show_settings_overlay()
                    _refresh_settings_background_transparency(True)
                    return
            frames, delays = _background_preview_frames(path)
            if frames:
                overlay.set_preview_frames(frames, delays)
                _show_settings_overlay()
                _refresh_settings_background_transparency(True)
                return
            pixmap = _background_preview_pixmap(path)
            if pixmap.isNull():
                overlay.clear_preview()
                overlay.hide()
                self._settings_bg_overlay_path = ""
                _refresh_settings_background_transparency(False)
                return
            overlay.set_preview_pixmap(pixmap)
            _show_settings_overlay()
            _refresh_settings_background_transparency(True)

        def _update_custom_bg_preview(enabled: bool, use_theme: bool, path: str) -> None:
            if not enabled or use_theme:
                self._custom_bg_preview.clear_preview()
                self._custom_bg_preview.setVisible(False)
                self._custom_bg_preview_path = ""
                return
            self._custom_bg_preview.setVisible(True)
            if not path:
                self._custom_bg_preview.set_preview_message("Choose a background file to preview it here.")
                self._custom_bg_preview_path = ""
                return
            if not os.path.isfile(path):
                self._custom_bg_preview.set_preview_message("Selected background file was not found.")
                self._custom_bg_preview_path = ""
                return
            if self._custom_bg_preview_path == path and not self._custom_bg_preview.isHidden():
                self._custom_bg_preview._sync_preview_size()
                return
            movie = _background_preview_movie(path)
            if movie is not None:
                self._custom_bg_preview.set_preview_movie(movie)
                self._custom_bg_preview_path = path
                return
            if os.path.splitext(path)[1].lower() in _VIDEO_EXTS:
                frames, delays = _background_preview_video_frames(path)
                if frames:
                    self._custom_bg_preview.set_preview_frames(frames, delays)
                    self._custom_bg_preview_path = path
                    return
            frames, delays = _background_preview_frames(path)
            if frames:
                self._custom_bg_preview.set_preview_frames(frames, delays)
                self._custom_bg_preview_path = path
                return
            pixmap = _background_preview_pixmap(path)
            if pixmap.isNull():
                self._custom_bg_preview.set_preview_message(f"Preview unavailable\n{os.path.basename(path)}")
                self._custom_bg_preview_path = ""
                return
            self._custom_bg_preview.set_preview_pixmap(pixmap)
            self._custom_bg_preview_path = path

        def _update_custom_bg_state():
            enabled = self._custom_bg_check.isChecked()
            use_theme = self._use_theme_bg_check.isChecked()
            path = self._custom_bg_path_edit.text().strip()
            self._custom_bg_sub.setVisible(enabled)
            self._custom_bg_file_row.setVisible(enabled and not use_theme)
            self._custom_bg_recent_row.setVisible(enabled and not use_theme)
            self._custom_bg_theme_info_lbl.setVisible(enabled and use_theme)
            self._custom_bg_path_edit.setEnabled(enabled and not use_theme)
            self._custom_bg_browse_btn.setEnabled(enabled and not use_theme)
            status_text = _background_status_text(enabled, use_theme, path)
            self._custom_bg_status_lbl.setText(status_text)
            self._custom_bg_status_lbl.setVisible(bool(status_text))
            _refresh_recent_background_combo(path)
            preview_enabled = enabled and not self._master_effects_check.isChecked()
            _update_custom_bg_preview(preview_enabled, use_theme, path)
            _update_settings_background_overlay(preview_enabled, use_theme, path)

        self._custom_bg_check.toggled.connect(lambda _: _update_custom_bg_state())
        self._use_theme_bg_check.toggled.connect(lambda _: _update_custom_bg_state())
        self._custom_bg_path_edit.textChanged.connect(lambda _: _update_custom_bg_state())
        self._custom_bg_recent_combo.currentIndexChanged.connect(_on_recent_background_selected)
        self._refresh_recent_background_combo = _refresh_recent_background_combo
        self._remember_recent_background = _remember_recent_background
        self._update_custom_bg_state = _update_custom_bg_state
        self._custom_bg_sub.setVisible(False)  # hidden until enabled

        def _browse_bg_file():
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Background File", "",
                _background_file_filter()
            )
            if path:
                self._custom_bg_path_edit.setText(path)
                self._on_custom_bg_changed()

        self._custom_bg_browse_btn.clicked.connect(_browse_bg_file)
        self._custom_bg_group = self._grp_custom_bg
        self._grp_custom_bg.installEventFilter(self)
        tv.addWidget(self._grp_custom_bg)

        grp_colors = QGroupBox("Theme Colors")
        color_grid = QGridLayout(grp_colors)
        color_grid.setHorizontalSpacing(6)
        color_grid.setVerticalSpacing(4)
        color_grid.setContentsMargins(6, 4, 6, 4)
        color_keys = [
            ("background", "Background"),
            ("surface", "Surface"),
            ("primary", "Primary"),
            ("accent", "Accent"),
            ("text", "Text"),
            ("text_secondary", "Text Sec."),
            ("border", "Border"),
            ("success", "Success"),
            ("warning", "Warning"),
            ("error", "Error"),
            ("button_bg", "Button BG"),
            ("button_hover", "Btn Hover"),
            ("progress_bar", "Progress"),
            ("input_bg", "Input BG"),
            ("scrollbar_handle", "Scrollbar"),
        ]
        # 5-column layout for compact appearance (item 70)
        _COLS = 5
        for i, (key, label) in enumerate(color_keys):
            row, col = divmod(i, _COLS)
            lbl = QLabel(label + ":")
            lbl.setToolTip(f"Custom colour for the '{key}' theme slot.")
            color_grid.addWidget(lbl, row, col * 2)
            btn = ColorButton(self._theme.get(key, "#888888"))
            lbl.setBuddy(btn)
            btn.setAccessibleName(f"{label} theme color")
            btn.setAccessibleDescription(lbl.toolTip())
            btn.color_changed.connect(lambda c, k=key: self._on_color_changed(k, c))
            self._color_buttons[key] = btn
            color_grid.addWidget(btn, row, col * 2 + 1)
        # Equal stretch between column pairs
        for c in range(_COLS):
            color_grid.setColumnStretch(c * 2 + 1, 1)

        scroll = QScrollArea()
        scroll.setWidget(grp_colors)
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(110)
        scroll.setMinimumHeight(80)
        tv.addWidget(scroll)

        # ---- Effect + Emoji in a single row of GroupBoxes ----
        effect_emoji_row = QHBoxLayout()
        effect_emoji_row.setSpacing(8)

        grp_effect = QGroupBox("Click Effect Style")
        effect_layout = QVBoxLayout(grp_effect)
        effect_layout.setSpacing(4)
        effect_layout.setContentsMargins(6, 4, 6, 4)
        effect_layout.setSpacing(6)
        # On/off + use-theme row (mirrors the Mouse Trail group layout)
        self._click_effects_theme_check = QCheckBox("Enable click effects")
        self._click_effects_theme_check.setToolTip(
            "Show the click-effect controls and let you pick a particle style for the active theme."
        )
        self._click_effects_theme_check.setAccessibleName("Enable click effects")
        self._click_effects_theme_check.setAccessibleDescription(
            "Enables click effects and reveals the manual particle style picker plus the theme-matching toggle."
        )
        effect_layout.addWidget(self._click_effects_theme_check)
        # Sub-container: hidden until click effects are enabled
        self._click_effect_sub = QWidget()
        _ce_sub_vl = QVBoxLayout(self._click_effect_sub)
        _ce_sub_vl.setContentsMargins(16, 0, 0, 0)
        _ce_sub_vl.setSpacing(4)
        self._use_theme_effect_check = QCheckBox(
            "Use theme effect"
        )
        self._use_theme_effect_check.setToolTip(
            "When enabled the click effect is chosen automatically to match the active theme.\n"
            "The manual effect picker stays visible but is disabled until you turn this off."
        )
        self._use_theme_effect_check.setAccessibleDescription(
            "Automatically matches the active theme's click effect and keeps the manual effect picker disabled until unchecked."
        )
        _ce_sub_vl.addWidget(self._use_theme_effect_check)
        # Info label shown when "Use theme effect" is ON (replaces manual combo, item 4)
        self._effect_theme_info_lbl = QLabel("Theme effect: —")
        self._effect_theme_info_lbl.setProperty("settingsHint", True)
        self._effect_theme_info_lbl.setWordWrap(True)
        self._effect_theme_info_lbl.setVisible(False)
        _ce_sub_vl.addWidget(self._effect_theme_info_lbl)
        self._effect_inner_widget = QWidget()
        effect_inner = QHBoxLayout(self._effect_inner_widget)
        effect_inner.setContentsMargins(0, 0, 0, 0)
        effect_inner.addWidget(QLabel("Effect:"))
        self._effect_combo = QComboBox()
        self._effect_combo.setMinimumWidth(220)
        _EFFECT_TIPS = {
            "default":      "Pink sparks burst from click point. Light and fast.",
            "gore":         "Blood splatter sprays outward. Dark and dramatic.",
            "bat":          "Bats fly across the top of the window periodically.",
            "rainbow":      "Unicorns and rainbow arcs fly from click point.",
            "otter":        "Cute otter emojis burst and fall with gravity.",
            "galaxy":       "Stars and cosmic dust scatter outward.",
            "galaxy_otter": "Space otters emerge from a cosmic burst.",
            "goth":         "Skulls and shadow sparks fall from click point.",
            "neon":         "Electric lightning bolts crackle outward.",
            "fire":         "Rising flame particles shoot upward from click.",
            "ice":          "Snowflakes and frost crystals scatter outward.",
            "sparkle":      "Glittering star crystals burst and fade.",
            "panda":        "Cute panda emojis shower down from click point.",
            "sakura":       "Cherry blossom petals drift down gracefully.",
            "fairy":        "Glitter, magic wands, and fairies flutter across.",
            "ocean":        "Bubbles rise and sea creatures pop from click.",
            "ripple":       "Water droplets and wave rings spread from click.",
            "mermaid":      "Magical sea creatures and sparkles float up.",
            "shark":        "Shark bites with blood splatter effects.",
            "alien":        "UFO abduction beams and alien emojis burst out.",
            "custom":       "Use your own emoji (set in 'Custom Emoji' below).",
        }
        for key, label in _EFFECT_OPTIONS:
            self._effect_combo.addItem(label, userData=key)
            idx = self._effect_combo.count() - 1
            tip = _EFFECT_TIPS.get(key, "")
            if tip:
                self._effect_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._effect_combo.setToolTip(
            "Choose the click particle effect for this theme when Use theme effect is off.\n"
            "Select 'Custom' to use your own emoji as particles."
        )
        self._effect_combo.setAccessibleDescription(
            "Chooses the click particle effect used when click effects are enabled and theme matching is off."
        )
        effect_inner.addWidget(self._effect_combo, 1)
        _ce_sub_vl.addWidget(self._effect_inner_widget)
        effect_layout.addWidget(self._click_effect_sub)
        # Show/hide sub-container and combo enable state
        def _update_effect_sub():
            enabled = self._click_effects_theme_check.isChecked()
            use_theme = self._use_theme_effect_check.isChecked()
            self._click_effect_sub.setVisible(enabled)
            # Item 1: keep the combo visible but disabled when "Use theme" is on,
            # so the dropdown always reflects what is active (never turns into a label).
            self._effect_inner_widget.setVisible(True)
            self._effect_combo.setEnabled(enabled and not use_theme)
            self._effect_theme_info_lbl.setVisible(use_theme)
            if use_theme:
                self._update_effect_theme_info()
        self._click_effects_theme_check.toggled.connect(lambda _: _update_effect_sub())
        self._use_theme_effect_check.toggled.connect(lambda _: _update_effect_sub())
        self._click_effect_sub.setVisible(False)
        effect_emoji_row.addWidget(grp_effect, 3)

        # Curated emoji palette for the custom click-effect picker.
        # Each entry is (emoji_char, display_label).  The label is shown in the
        # dropdown so users know exactly what they're selecting without needing
        # an emoji keyboard.
        _EMOJI_PALETTE = [
            # ── Sparkles & Stars ────────────────────────────────────────────
            ("✨", "✨  Sparkle"),
            ("⭐", "⭐  Star"),
            ("💫", "💫  Dizzy Star"),
            ("🌟", "🌟  Glowing Star"),
            ("🌠", "🌠  Shooting Star"),
            # ── Fire & Elements ─────────────────────────────────────────────
            ("🔥", "🔥  Fire"),
            ("❄", "❄  Snowflake"),
            ("💧", "💧  Water Drop"),
            ("⚡", "⚡  Lightning"),
            ("💥", "💥  Explosion"),
            ("💨", "💨  Wind"),
            # ── Hearts & Gems ────────────────────────────────────────────────
            ("❤️", "❤️  Red Heart"),
            ("💜", "💜  Purple Heart"),
            ("💙", "💙  Blue Heart"),
            ("💚", "💚  Green Heart"),
            ("💛", "💛  Yellow Heart"),
            ("🧡", "🧡  Orange Heart"),
            ("🖤", "🖤  Black Heart"),
            ("💎", "💎  Diamond"),
            # ── Celebration ─────────────────────────────────────────────────
            ("🎉", "🎉  Party Popper"),
            ("🎊", "🎊  Confetti Ball"),
            ("🎈", "🎈  Balloon"),
            ("🎀", "🎀  Ribbon"),
            ("🌈", "🌈  Rainbow"),
            # ── Nature & Flowers ────────────────────────────────────────────
            ("🌸", "🌸  Cherry Blossom"),
            ("🌺", "🌺  Hibiscus"),
            ("🌼", "🌼  Blossom"),
            ("🌻", "🌻  Sunflower"),
            ("🍀", "🍀  Four Leaf Clover"),
            ("🍁", "🍁  Maple Leaf"),
            # ── Animals ──────────────────────────────────────────────────────
            ("🐼", "🐼  Panda"),
            ("🦦", "🦦  Otter"),
            ("🦋", "🦋  Butterfly"),
            ("🐱", "🐱  Cat"),
            ("🐸", "🐸  Frog"),
            ("🦊", "🦊  Fox"),
            ("🦄", "🦄  Unicorn"),
            ("🐝", "🐝  Bee"),
            # ── Sea Creatures ────────────────────────────────────────────────
            ("🐟", "🐟  Fish"),
            ("🦈", "🦈  Shark"),
            ("🐙", "🐙  Octopus"),
            ("🦑", "🦑  Squid"),
            ("🐬", "🐬  Dolphin"),
            ("🦀", "🦀  Crab"),
            # ── Space & Sci-Fi ───────────────────────────────────────────────
            ("🌙", "🌙  Crescent Moon"),
            ("🪐", "🪐  Planet"),
            ("🛸", "🛸  UFO"),
            ("👽", "👽  Alien"),
            ("🤖", "🤖  Robot"),
            # ── Spooky ───────────────────────────────────────────────────────
            ("💀", "💀  Skull"),
            ("👻", "👻  Ghost"),
            ("🦇", "🦇  Bat"),
            ("🕷️", "🕷️  Spider"),
            ("👾", "👾  Alien Monster"),
            ("😈", "😈  Smiling Devil"),
            # ── Fun & Misc ────────────────────────────────────────────────────
            ("🎮", "🎮  Game Controller"),
            ("🍕", "🍕  Pizza"),
            ("🍩", "🍩  Donut"),
            ("🍭", "🍭  Lollipop"),
            ("🩸", "🩸  Blood Drop"),
            ("💩", "💩  Poop"),
            ("🤡", "🤡  Clown"),
            ("🥳", "🥳  Partying Face"),
            ("🤓", "🤓  Nerd Face"),
        ]

        grp_emoji = QGroupBox("Custom Click Emoji  ·  used when effect = 'Custom'")
        emoji_v = QVBoxLayout(grp_emoji)
        emoji_v.setSpacing(6)
        _emoji_hint = QLabel(
            "Pick an emoji, click Add.  "
            "Set the Click Effect to 'Custom' (above) to fire these on every click."
        )
        _emoji_hint.setWordWrap(True)
        _emoji_hint.setObjectName("subheader")
        emoji_v.addWidget(_emoji_hint)
        emoji_row = QHBoxLayout()
        self._emoji_combo = QComboBox()
        self._emoji_combo.setMinimumWidth(160)
        self._emoji_combo.setEditable(True)
        self._emoji_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._emoji_combo.lineEdit().setPlaceholderText("Search emoji…")
        self._emoji_combo.setToolTip(
            "Type to search emoji by name, then click Add to include it in your "
            "custom click-effect pool.\nSet the Click Effect dropdown to "
            "'Custom' to fire these emoji as particles on every click."
        )
        for emoji_char, label in _EMOJI_PALETTE:
            self._emoji_combo.addItem(label, userData=emoji_char)
        # Configure the auto-created completer for contains-mode filtering so
        # the user can search by any part of the label (e.g. "heart", "fire").
        emoji_completer = self._emoji_combo.completer()
        if emoji_completer is not None:
            try:
                emoji_completer.setFilterMode(Qt.MatchFlag.MatchContains)
                emoji_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            except AttributeError:
                pass
        self._btn_emoji_add = QPushButton("Add")
        self._btn_emoji_clear = QPushButton("Clear All")
        self._btn_emoji_add.setMinimumWidth(60)
        self._btn_emoji_clear.setMinimumWidth(80)
        emoji_row.addWidget(self._emoji_combo, 1)
        emoji_row.addWidget(self._btn_emoji_add)
        emoji_row.addWidget(self._btn_emoji_clear)
        emoji_v.addLayout(emoji_row)
        self._emoji_display = QLabel("")
        self._emoji_display.setWordWrap(True)
        self._emoji_display.setObjectName("subheader")
        emoji_v.addWidget(self._emoji_display)
        effect_emoji_row.addWidget(grp_emoji, 2)


        ev.addLayout(effect_emoji_row)

        # ---- Hold-Click Effects GroupBox (item 48/49) ----
        grp_hold = QGroupBox("Hold-Click Effects")
        hold_layout = QVBoxLayout(grp_hold)
        hold_layout.setSpacing(4)
        hold_layout.setContentsMargins(6, 4, 6, 4)
        self._hold_effects_check = QCheckBox("Enable hold-click effects")
        self._hold_effects_check.setToolTip(
            "When enabled, holding the mouse button triggers a special effect:\n"
            "Bubble: a circle grows at your click point and pops when released.\n"
            "Blood: blood drips from the cursor while held.\n"
            "Shake: the window shakes with increasing intensity while held."
        )
        self._hold_effects_check.setAccessibleDescription(
            "Enables hold-click effects and reveals the hold-key selector and theme-matching toggle."
        )
        hold_layout.addWidget(self._hold_effects_check)
        self._hold_effect_sub = QWidget()
        _hold_sub_vl = QVBoxLayout(self._hold_effect_sub)
        _hold_sub_vl.setContentsMargins(16, 0, 0, 0)
        _hold_sub_vl.setSpacing(4)
        self._use_theme_hold_check = QCheckBox(
            "Use theme hold effect (auto-selects the hold effect to match the active theme)"
        )
        _hold_sub_vl.addWidget(self._use_theme_hold_check)
        self._use_theme_hold_check.setAccessibleDescription(
            "Automatically matches the active theme's hold effect and keeps the manual hold selector disabled until unchecked."
        )
        self._hold_inner_widget = QWidget()
        hold_inner = QHBoxLayout(self._hold_inner_widget)
        hold_inner.setContentsMargins(0, 0, 0, 0)
        hold_inner.addWidget(QLabel("Hold effect:"))
        self._hold_key_combo = QComboBox()
        self._hold_key_combo.addItem("🫧  Bubble (grows and pops)", userData="bubble")
        self._hold_key_combo.addItem("🩸  Blood Drip (cursor drip while held)", userData="blood")
        self._hold_key_combo.addItem("📳  Screen Shake (intensifies while held)", userData="shake")
        self._hold_key_combo.setToolTip(
            "Choose the hold-click effect:\n"
            "  Bubble — a translucent circle grows while held; releases with a pop burst\n"
            "  Blood Drip — blood drops fall from your cursor while the button is held\n"
            "  Screen Shake — the whole window shakes, getting more violent over time"
        )
        hold_inner.addWidget(self._hold_key_combo, 1)
        _hold_sub_vl.addWidget(self._hold_inner_widget)
        hold_layout.addWidget(self._hold_effect_sub)

        def _update_hold_sub():
            enabled = self._hold_effects_check.isChecked()
            use_theme = self._use_theme_hold_check.isChecked()
            self._hold_effect_sub.setVisible(enabled)
            # Item 1: keep the hold-key combo visible but disabled when "Use theme" is on.
            self._hold_inner_widget.setVisible(True)
            self._hold_key_combo.setEnabled(enabled and not use_theme)
        self._hold_effects_check.toggled.connect(lambda _: _update_hold_sub())
        self._use_theme_hold_check.toggled.connect(lambda _: _update_hold_sub())
        self._hold_effect_sub.setVisible(False)
        ev.addWidget(grp_hold)

        # ---- Background Effects GroupBox ----
        grp_bg_drip = QGroupBox("Background Effects")
        bg_drip_layout = QVBoxLayout(grp_bg_drip)
        bg_drip_layout.setSpacing(4)
        bg_drip_layout.setContentsMargins(6, 4, 6, 4)
        self._bg_drip_check = QCheckBox("Enable background drip effect (off by default)")
        self._bg_drip_check.setToolTip(
            "When enabled, a continuous drip animation plays in the background\n"
            "independently of click effects. Blood drip for gore/dark themes;\n"
            "water drip for ocean/aquatic themes."
        )
        bg_drip_layout.addWidget(self._bg_drip_check)
        # Container widget for "Use theme" checkbox + style combo – shown/hidden as a unit
        self._bg_drip_sub = QWidget()
        bg_drip_sub_layout = QVBoxLayout(self._bg_drip_sub)
        bg_drip_sub_layout.setContentsMargins(16, 0, 0, 0)
        bg_drip_sub_layout.setSpacing(4)
        self._use_theme_drip_check = QCheckBox("Use theme drip")
        self._use_theme_drip_check.setToolTip(
            "When enabled the drip type is chosen automatically:\n"
            "Gore / Shark themes → Blood Drip\n"
            "Ocean / Ripple / Mermaid themes → Water Drip\n"
            "All other themes → no drip (this theme has no drip effect)."
        )
        bg_drip_sub_layout.addWidget(self._use_theme_drip_check)
        # Info label shown when use-theme is on (replaces the manual drip combo)
        self._bg_drip_theme_lbl = QLabel("Theme drip: —")
        self._bg_drip_theme_lbl.setProperty("settingsHint", True)
        self._bg_drip_theme_lbl.setWordWrap(True)
        self._bg_drip_theme_lbl.setVisible(False)
        bg_drip_sub_layout.addWidget(self._bg_drip_theme_lbl)
        bg_drip_inner = QHBoxLayout()
        bg_drip_inner.addWidget(QLabel("Drip Style:"))
        self._bg_drip_combo = QComboBox()
        self._bg_drip_combo.setMinimumWidth(180)
        self._bg_drip_combo.addItem("🩸 Blood Drip", userData="blood")
        self._bg_drip_combo.addItem("💧 Water Drip", userData="water")
        self._bg_drip_combo.setToolTip(
            "Choose the drip style in Custom mode.\n"
            "Blood Drip: crimson tear-shaped drops fall from the top.\n"
            "Water Drip: translucent cyan drops fall from the top.\n"
            "Choose Off above to disable drip."
        )
        bg_drip_inner.addWidget(self._bg_drip_combo, 1)
        bg_drip_sub_layout.addLayout(bg_drip_inner)
        bg_drip_layout.addWidget(self._bg_drip_sub)
        # Hide/show sub-container based on enable checkbox; enable/disable combo on use-theme
        # (item 1/4): drip combo stays visible — disabled + shows themed value when use-theme is on
        def _update_drip_combo_state():
            enabled = self._bg_drip_check.isChecked()
            use_theme = self._use_theme_drip_check.isChecked()
            self._bg_drip_sub.setVisible(enabled)
            self._bg_drip_combo.setEnabled(enabled and not use_theme)
            self._bg_drip_theme_lbl.setVisible(use_theme)
            if use_theme and enabled:
                # Derive drip type from the current theme's effect key
                try:
                    theme = self._settings.get_theme()
                    theme_name = theme.get("name", "")
                    eff = theme.get("_effect", "default")
                    if eff in ("gore", "shark"):
                        idx = self._bg_drip_combo.findData("blood")
                        self._bg_drip_theme_lbl.setText(
                            f"🩸 Auto-set by '{theme_name}' theme  →  Blood Drip"
                        )
                    elif eff in ("ocean", "ripple", "mermaid"):
                        idx = self._bg_drip_combo.findData("water")
                        self._bg_drip_theme_lbl.setText(
                            f"💧 Auto-set by '{theme_name}' theme  →  Water Drip"
                        )
                    else:
                        idx = -1
                        self._bg_drip_theme_lbl.setText(
                            f"🚫 '{theme_name}' theme has no drip effect"
                        )
                    if idx >= 0:
                        self._bg_drip_combo.blockSignals(True)
                        self._bg_drip_combo.setCurrentIndex(idx)
                        self._bg_drip_combo.blockSignals(False)
                except Exception:
                    pass
        self._bg_drip_check.toggled.connect(lambda _: _update_drip_combo_state())
        self._use_theme_drip_check.toggled.connect(lambda _: _update_drip_combo_state())
        self._bg_drip_sub.setVisible(False)  # hidden until drip is enabled

        # Separator between drip and flock sections
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.HLine)
        sep1.setFrameShadow(QFrame.Shadow.Sunken)
        bg_drip_layout.addWidget(sep1)

        # ---- Flock sub-section ----
        self._bg_flock_check = QCheckBox("Enable background flock (emoji fly across the window)")
        self._bg_flock_check.setToolTip(
            "When enabled, themed emoji periodically fly across the top of the window\n"
            "as a background animation, independent of click effects."
        )
        bg_drip_layout.addWidget(self._bg_flock_check)
        self._bg_flock_sub = QWidget()
        _bf_sub_vl = QVBoxLayout(self._bg_flock_sub)
        _bf_sub_vl.setContentsMargins(16, 0, 0, 0)
        _bf_sub_vl.setSpacing(4)
        self._use_theme_flock_check = QCheckBox("Use theme flock")
        self._use_theme_flock_check.setToolTip(
            "When enabled the flock style is chosen automatically from the active theme.\n"
            "Themes without a defined flock (e.g. Panda, Goth) will disable the flock\n"
            "entirely — no random bats will appear on themes that don't call for them.\n"
            "Uncheck to manually pick an emoji style from the list below."
        )
        _bf_sub_vl.addWidget(self._use_theme_flock_check)
        # Info label shown when "Use theme flock" is ON (replaces the manual combo, item 4)
        self._bg_flock_theme_lbl = QLabel("Theme flock: —")
        self._bg_flock_theme_lbl.setProperty("settingsHint", True)
        self._bg_flock_theme_lbl.setWordWrap(True)
        self._bg_flock_theme_lbl.setVisible(False)
        _bf_sub_vl.addWidget(self._bg_flock_theme_lbl)
        self._bg_flock_combo = QComboBox()
        self._bg_flock_combo.setMinimumWidth(180)
        self._bg_flock_combo.addItem("🦇 Bats", userData="bats")
        self._bg_flock_combo.addItem("🧚 Fairies", userData="fairies")
        self._bg_flock_combo.addItem("🐟 Fish", userData="fish")
        self._bg_flock_combo.addItem("🦋 Butterflies", userData="butterflies")
        self._bg_flock_combo.addItem("🐦 Birds", userData="birds")
        self._bg_flock_combo.addItem("⭐ Stars", userData="stars")
        self._bg_flock_combo.addItem("🌸 Petals", userData="petals")
        self._bg_flock_combo.addItem("🦈 Sharks", userData="sharks")
        self._bg_flock_combo.setToolTip(
            "Choose the emoji used for the background flock.\n"
            "Visible but disabled in Use Theme mode.\n"
            "Choose Custom to restore your manual flock style."
        )
        self._bg_flock_inner_widget = QWidget()
        _bfi_row = QHBoxLayout(self._bg_flock_inner_widget)
        _bfi_row.setContentsMargins(0, 0, 0, 0)
        _bfi_row.addWidget(QLabel("Flock Style:"))
        _bfi_row.addWidget(self._bg_flock_combo, 1)
        _bf_sub_vl.addWidget(self._bg_flock_inner_widget)
        bg_drip_layout.addWidget(self._bg_flock_sub)
        # Hide/show sub-container; show info label vs combo row based on use-theme toggle
        def _update_flock_combo_state():
            enabled = self._bg_flock_check.isChecked()
            use_theme = self._use_theme_flock_check.isChecked()
            self._bg_flock_sub.setVisible(enabled)
            self._bg_flock_theme_lbl.setVisible(use_theme)
            # item 1/4: inner widget stays visible — just disable combo when use-theme is on
            self._bg_flock_inner_widget.setVisible(True)
            self._bg_flock_combo.setEnabled(enabled and not use_theme)
        self._bg_flock_check.toggled.connect(lambda _: _update_flock_combo_state())
        self._use_theme_flock_check.toggled.connect(lambda _: _update_flock_combo_state())
        self._bg_flock_sub.setVisible(False)  # hidden until flock is enabled

        # Separator
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setFrameShadow(QFrame.Shadow.Sunken)
        bg_drip_layout.addWidget(sep2)

        # ---- Ambient Effect sub-section ----
        self._bg_ambient_check = QCheckBox("Enable background ambient effect")
        self._bg_ambient_check.setToolTip(
            "When enabled, a continuous ambient animation plays in the background\n"
            "regardless of the active theme. Pairs beautifully with any theme."
        )
        bg_drip_layout.addWidget(self._bg_ambient_check)
        self._bg_ambient_sub = QWidget()
        _ba_sub_vl = QVBoxLayout(self._bg_ambient_sub)
        _ba_sub_vl.setContentsMargins(16, 0, 0, 0)
        _ba_sub_vl.setSpacing(4)
        self._use_theme_ambient_check = QCheckBox("Use theme ambient")
        self._use_theme_ambient_check.setToolTip(
            "When enabled the ambient style is chosen automatically from the active theme.\n"
            "Themes without a defined ambient will disable the effect automatically.\n"
            "Panda themes use Bamboo Leaves when theme ambient is enabled.\n"
            "Uncheck to manually pick an ambient style from the list below."
        )
        _ba_sub_vl.addWidget(self._use_theme_ambient_check)
        # Info label shown when "Use theme ambient" is ON (replaces the manual combo, item 4)
        self._bg_ambient_theme_lbl = QLabel("Theme ambient: —")
        self._bg_ambient_theme_lbl.setProperty("settingsHint", True)
        self._bg_ambient_theme_lbl.setWordWrap(True)
        self._bg_ambient_theme_lbl.setVisible(False)
        _ba_sub_vl.addWidget(self._bg_ambient_theme_lbl)
        self._bg_ambient_combo = QComboBox()
        self._bg_ambient_combo.setMinimumWidth(180)
        self._bg_ambient_combo.addItem("❄️ Snow Drift", userData="snow")
        self._bg_ambient_combo.addItem("🔥 Ember Drift", userData="ember")
        self._bg_ambient_combo.addItem("🌸 Sakura Petals", userData="sakura")
        self._bg_ambient_combo.addItem("✨ Shooting Stars", userData="stars")
        self._bg_ambient_combo.addItem("🫧 Rising Bubbles", userData="bubbles")
        self._bg_ambient_combo.addItem("🌈 Neon Flicker", userData="neon")
        self._bg_ambient_combo.addItem("👻 Ghost Wisps", userData="ghost")
        self._bg_ambient_combo.addItem("🎊 Confetti Fall", userData="confetti")
        self._bg_ambient_combo.addItem("🪲 Fireflies", userData="firefly")
        self._bg_ambient_combo.addItem("💻 Matrix Rain", userData="matrix")
        self._bg_ambient_combo.addItem("🍂 Autumn Leaves", userData="leaves")
        self._bg_ambient_combo.addItem("🌈 Rainbow Sparkle", userData="rainbow")
        self._bg_ambient_combo.addItem("🎋 Bamboo Leaves", userData="bamboo")
        self._bg_ambient_combo.setToolTip(
            "Choose the ambient background animation style.\n"
            "Visible but disabled in Use Theme mode.\n"
            "Choose Custom to restore your manual ambient style."
        )
        self._bg_ambient_inner_widget = QWidget()
        _bai_row = QHBoxLayout(self._bg_ambient_inner_widget)
        _bai_row.setContentsMargins(0, 0, 0, 0)
        _bai_row.addWidget(QLabel("Ambient Style:"))
        _bai_row.addWidget(self._bg_ambient_combo, 1)
        _ba_sub_vl.addWidget(self._bg_ambient_inner_widget)
        bg_drip_layout.addWidget(self._bg_ambient_sub)

        def _update_ambient_combo_state():
            enabled = self._bg_ambient_check.isChecked()
            use_theme = self._use_theme_ambient_check.isChecked()
            self._bg_ambient_sub.setVisible(enabled)
            self._bg_ambient_theme_lbl.setVisible(use_theme)
            # item 1/4: inner widget stays visible — just disable combo when use-theme is on
            self._bg_ambient_inner_widget.setVisible(True)
            self._bg_ambient_combo.setEnabled(enabled and not use_theme)

        self._bg_ambient_check.toggled.connect(lambda _: _update_ambient_combo_state())
        self._use_theme_ambient_check.toggled.connect(lambda _: _update_ambient_combo_state())
        self._bg_ambient_sub.setVisible(False)  # hidden until ambient is enabled

        ev.addWidget(grp_bg_drip)

        # ---- Notifications & Pop-ups Overlay GroupBox (item 66) ----
        grp_notif = QGroupBox("Achievement && Unlock Notifications")
        notif_layout = QVBoxLayout(grp_notif)
        notif_layout.setSpacing(6)
        self._notif_overlay_check = QCheckBox(
            "Enable floating notification overlay (on by default)"
        )
        self._notif_overlay_check.setToolTip(
            "When enabled, achievement and unlock notifications appear as a\n"
            "floating overlay banner above the main window.\n"
            "A short status-bar summary is still shown separately so notifications do not compete with the tab row."
        )
        self._notif_overlay_check.setAccessibleDescription(
            "Shows achievement and unlock notifications as a floating overlay and reveals the theme-style toggle."
        )
        self._notif_overlay_check.setChecked(True)
        notif_layout.addWidget(self._notif_overlay_check)
        # Sub-container: hidden when notifications are disabled
        self._notif_overlay_sub = QWidget()
        _notif_sub_vl = QVBoxLayout(self._notif_overlay_sub)
        _notif_sub_vl.setContentsMargins(16, 0, 0, 0)
        _notif_sub_vl.setSpacing(4)
        self._use_theme_notif_check = QCheckBox("Use theme notification style")
        self._use_theme_notif_check.setToolTip(
            "When enabled the floating notification style (colors, emoji) is chosen\n"
            "automatically to match the active theme.\n"
            "Uncheck to use the default notification style regardless of theme."
        )
        self._use_theme_notif_check.setChecked(True)
        _notif_sub_vl.addWidget(self._use_theme_notif_check)
        # Info label shown when "Use theme" is ON
        self._notif_theme_info_lbl = QLabel("Using theme styling for floating notifications")
        self._notif_theme_info_lbl.setProperty("settingsHint", True)
        self._notif_theme_info_lbl.setWordWrap(True)
        self._notif_theme_info_lbl.setVisible(True)
        _notif_sub_vl.addWidget(self._notif_theme_info_lbl)
        notif_layout.addWidget(self._notif_overlay_sub)

        def _update_notif_state():
            enabled = self._notif_overlay_check.isChecked()
            use_theme = self._use_theme_notif_check.isChecked()
            self._notif_overlay_sub.setVisible(enabled)
            self._notif_theme_info_lbl.setVisible(use_theme)

        self._notif_overlay_check.toggled.connect(lambda _: _update_notif_state())
        self._use_theme_notif_check.toggled.connect(lambda _: _update_notif_state())
        # Default: sub visible (enabled=True), theme info visible (use_theme=True)
        self._notif_overlay_sub.setVisible(True)
        ev.addWidget(grp_notif)


        mouse_row = QHBoxLayout()
        mouse_row.setSpacing(4)  # item 50: tighter horizontal spacing

        grp_trail = QGroupBox("Mouse Trail")
        trail_gl = QGridLayout(grp_trail)
        trail_gl.setSpacing(4)
        trail_gl.setContentsMargins(6, 4, 6, 4)
        trail_gl.setColumnStretch(1, 1)
        trail_gl.setHorizontalSpacing(10)
        trail_gl.setVerticalSpacing(6)
        self._trail_check = QCheckBox("Enable mouse trail")
        self._trail_check.setAccessibleDescription(
            "Enables the mouse trail controls and reveals the manual colour, style, and preview options."
        )
        trail_gl.addWidget(self._trail_check, 0, 0, 1, 2)
        # Sub-container: hidden until trail is enabled
        self._trail_sub = QWidget()
        _trail_sub_vl = QVBoxLayout(self._trail_sub)
        _trail_sub_vl.setContentsMargins(0, 0, 0, 0)
        _trail_sub_vl.setSpacing(4)
        self._use_theme_trail_check = QCheckBox("Use theme trail")
        self._use_theme_trail_check.setToolTip(
            "When enabled the trail color and style are chosen automatically to match\n"
            "the active theme effect.  Fairy Garden gets sparkle fairy dust (✨💫⭐),\n"
            "Ocean/Mermaid get wave emoji (🫧💧🌊), Ice/Sparkle get crystal emoji (✦❄✧)."
        )
        self._use_theme_trail_check.setAccessibleDescription(
            "Automatically matches the active theme's trail colour and style and keeps the manual trail controls disabled until unchecked."
        )
        _trail_sub_vl.addWidget(self._use_theme_trail_check)
        # Info label shown when "Use theme trail" is ON (replaces manual color/style, item 4)
        self._trail_theme_info_lbl = QLabel("Theme trail: —")
        self._trail_theme_info_lbl.setProperty("settingsHint", True)
        self._trail_theme_info_lbl.setWordWrap(True)
        self._trail_theme_info_lbl.setVisible(False)
        _trail_sub_vl.addWidget(self._trail_theme_info_lbl)
        # Manual color + style widget (hidden when use_theme is ON)
        self._trail_manual_widget = QWidget()
        _tmw_gl = QGridLayout(self._trail_manual_widget)
        _tmw_gl.setContentsMargins(0, 0, 0, 0)
        _tmw_gl.setColumnStretch(1, 1)
        _tmw_gl.setHorizontalSpacing(10)
        _tmw_gl.setVerticalSpacing(6)
        _tmw_gl.addWidget(QLabel("Trail Color:"), 0, 0)
        self._trail_color_btn = ColorButton("#e94560")
        _tmw_gl.addWidget(self._trail_color_btn, 0, 1, Qt.AlignmentFlag.AlignLeft)
        _tmw_gl.addWidget(QLabel("Trail Style:"), 1, 0)
        self._trail_style_combo = QComboBox()
        _TRAIL_STYLE_OPTIONS = [
            ("Dots ·",             "Dots  – Small colored dots fade out behind the cursor."),
            ("Ribbon 🎀",          "Ribbon  – Smooth connected line trails the cursor like a ribbon."),
            ("Noodle 🍜",          "Noodle  – Physics-simulated dangling chain that wobbles and swings as you move the mouse."),
            ("Comet Tail ☄",       "Comet Tail  – Tapered bright streak that fades to nothing behind the cursor."),
            ("Fairy Dust ✨",       "Fairy Dust  – ✨💫⭐ emoji sparkles float and fade as you move."),
            ("Ocean Wave 🌊",      "Ocean Wave  – 🫧💧🌊🐠 emoji drift and ripple behind the cursor."),
            ("Sparkle Ice ❄",      "Sparkle Ice  – ✦❄✧💎 glittering ice crystals trail behind the cursor."),
            ("Rainbow 🌈",         "Rainbow  – Full spectrum hue cycle: trail sweeps through the entire colour wheel."),
            ("Wavy Ribbon 〰",      "Wavy Ribbon  – A sinusoidal ribbon that writhes and ripples as you move the cursor."),
            ("Fire 🔥",            "Fire  – Glowing embers drift upward behind the cursor, hot yellow to deep red."),
            ("Lightning ⚡",       "Lightning  – Brief bright bolt-flashes crackle along the trail and vanish instantly."),
            ("Plasma Arc 🔵",      "Plasma Arc  – Electric arc sparks crackle in purple and cyan, fading fast like a static discharge."),
            ("Sakura 🌸",          "Sakura  – Soft pink petals drift and spin behind the cursor, fading gently as they fall."),
            ("Smoke 💨",           "Smoke  – Soft gray puffs expand and rise behind the cursor, dissipating into nothing."),
        ]
        for label, tip in _TRAIL_STYLE_OPTIONS:
            self._trail_style_combo.addItem(label)
            idx = self._trail_style_combo.count() - 1
            self._trail_style_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._trail_style_combo.setToolTip(
            "Choose the visual style of the mouse trail.\n"
            "Ribbon – smooth line, Noodle – physics chain, Comet Tail – tapered streak,\n"
            "Fairy Dust / Ocean Wave / Sparkle Ice – themed emoji trails,\n"
            "Wavy Ribbon – sinusoidal ribbon, Fire – rising embers,\n"
            "Lightning – crackle bolts, Plasma Arc – electric arc sparks,\n"
            "Sakura – drifting petals, Smoke – rising gray puffs."
        )
        _tmw_gl.addWidget(self._trail_style_combo, 1, 1)
        _trail_sub_vl.addWidget(self._trail_manual_widget)
        def _update_trail_sub():
            enabled = self._trail_check.isChecked()
            use_theme = self._use_theme_trail_check.isChecked()
            # Item 1: keep trail controls visible but disabled when "Use theme" is on.
            self._trail_manual_widget.setVisible(True)
            self._trail_style_combo.setEnabled(enabled and not use_theme)
            self._trail_color_btn.setEnabled(enabled and not use_theme)
            self._trail_theme_info_lbl.setVisible(use_theme)
            if use_theme:
                self._update_trail_theme_info()
        self._use_theme_trail_check.toggled.connect(lambda _: _update_trail_sub())

        # Slider sub-widget for length / fade / intensity
        _trail_sliders_widget = QWidget()
        _trail_sliders_gl = QGridLayout(_trail_sliders_widget)
        _trail_sliders_gl.setContentsMargins(0, 0, 0, 0)
        _trail_sliders_gl.setColumnStretch(1, 1)
        _trail_sliders_gl.setHorizontalSpacing(10)
        _trail_sliders_gl.setVerticalSpacing(6)
        # Trail Length slider (10–200 points)
        _trail_sliders_gl.addWidget(QLabel("Trail Length:"), 0, 0)
        self._trail_length_slider = QSlider(Qt.Orientation.Horizontal)
        self._trail_length_slider.setRange(_TRAIL_LENGTH_MIN, _TRAIL_LENGTH_MAX)
        self._trail_length_slider.setValue(_TRAIL_LENGTH_DEFAULT)
        self._trail_length_slider.setToolTip(
            "Controls how many trail points are kept.\n"
            "Short = snappy; Long = lingering ghost trail."
        )
        self._trail_length_val_lbl = QLabel(str(_TRAIL_LENGTH_DEFAULT))
        self._trail_length_val_lbl.setMinimumWidth(_label_width("200"))
        length_row = QHBoxLayout()
        length_row.addWidget(self._trail_length_slider)
        length_row.addWidget(self._trail_length_val_lbl)
        _trail_sliders_gl.addLayout(length_row, 0, 1)
        self._trail_length_slider.valueChanged.connect(
            lambda v: self._trail_length_val_lbl.setText(str(v))
        )
        self._trail_length_slider.valueChanged.connect(self._on_trail_length_changed)

        # Trail Fade Speed slider (1 slow … 10 fast)
        _trail_sliders_gl.addWidget(QLabel("Fade Speed:"), 1, 0)
        self._trail_fade_slider = QSlider(Qt.Orientation.Horizontal)
        self._trail_fade_slider.setRange(_TRAIL_FADE_MIN, _TRAIL_FADE_MAX)
        self._trail_fade_slider.setValue(_TRAIL_FADE_DEFAULT)
        self._trail_fade_slider.setToolTip(
            "How quickly the trail fades out.\n"
            "1 = very slow (long ghost), 10 = very fast (sharp snap)."
        )
        self._trail_fade_val_lbl = QLabel(str(_TRAIL_FADE_DEFAULT))
        self._trail_fade_val_lbl.setMinimumWidth(_label_width("10"))
        fade_row = QHBoxLayout()
        fade_row.addWidget(self._trail_fade_slider)
        fade_row.addWidget(self._trail_fade_val_lbl)
        _trail_sliders_gl.addLayout(fade_row, 1, 1)
        self._trail_fade_slider.valueChanged.connect(
            lambda v: self._trail_fade_val_lbl.setText(str(v))
        )
        self._trail_fade_slider.valueChanged.connect(self._on_trail_fade_changed)

        # Trail Intensity slider (10–100 %)
        _trail_sliders_gl.addWidget(QLabel("Intensity:"), 2, 0)
        self._trail_intensity_slider = QSlider(Qt.Orientation.Horizontal)
        self._trail_intensity_slider.setRange(_TRAIL_INTENSITY_MIN, _TRAIL_INTENSITY_MAX)
        self._trail_intensity_slider.setValue(_TRAIL_INTENSITY_DEFAULT)
        self._trail_intensity_slider.setToolTip(
            "Maximum opacity of the trail (10 % = very faint, 100 % = fully bright)."
        )
        self._trail_intensity_val_lbl = QLabel(f"{_TRAIL_INTENSITY_DEFAULT}%")
        self._trail_intensity_val_lbl.setMinimumWidth(_label_width("100%"))
        intensity_row = QHBoxLayout()
        intensity_row.addWidget(self._trail_intensity_slider)
        intensity_row.addWidget(self._trail_intensity_val_lbl)
        _trail_sliders_gl.addLayout(intensity_row, 2, 1)
        self._trail_intensity_slider.valueChanged.connect(
            lambda v: self._trail_intensity_val_lbl.setText(f"{v}%")
        )
        self._trail_intensity_slider.valueChanged.connect(self._on_trail_intensity_changed)
        _trail_sub_vl.addWidget(_trail_sliders_widget)
        # Add sub-container to trail_gl and connect visibility to enable checkbox.
        # Visibility is managed by _on_trail_changed (connected later at line ~1385).
        trail_gl.addWidget(self._trail_sub, 1, 0, 1, 2)
        self._trail_sub.setVisible(False)

        mouse_row.addWidget(grp_trail, 1)

        grp_cursor = QGroupBox("Cursor")
        cursor_gl = QVBoxLayout(grp_cursor)
        cursor_gl.setSpacing(4)
        cursor_gl.setContentsMargins(6, 4, 6, 4)
        self._cursor_enable_check = QCheckBox("Enable custom cursor  (off by default)")
        self._cursor_enable_check.setToolTip(
            "When off the system default cursor is always used.\n"
            "Turn on to select a custom cursor style or let the active theme choose one."
        )
        cursor_gl.addWidget(self._cursor_enable_check)
        # Sub-container: hidden until custom cursor is enabled (item 71)
        self._cursor_sub = QWidget()
        _cursor_sub_vl = QVBoxLayout(self._cursor_sub)
        _cursor_sub_vl.setContentsMargins(8, 0, 0, 0)
        _cursor_sub_vl.setSpacing(4)
        self._use_theme_cursor_check = QCheckBox("Use theme cursor")
        self._use_theme_cursor_check.setToolTip(
            "When enabled the cursor shape is chosen automatically to match the\n"
            "active theme — e.g. Otter Cove gets the 🤘 rock cursor."
        )
        _cursor_sub_vl.addWidget(self._use_theme_cursor_check)
        # Info label shown when "Use theme cursor" is ON (item 4)
        self._cursor_theme_info_lbl = QLabel("Theme cursor: —")
        self._cursor_theme_info_lbl.setProperty("settingsHint", True)
        self._cursor_theme_info_lbl.setWordWrap(True)
        self._cursor_theme_info_lbl.setVisible(False)
        _cursor_sub_vl.addWidget(self._cursor_theme_info_lbl)
        # Manual style widget (hidden when use_theme is ON)
        self._cursor_manual_widget = QWidget()
        _cmw_gl = QGridLayout(self._cursor_manual_widget)
        _cmw_gl.setContentsMargins(0, 0, 0, 0)
        _cmw_gl.setColumnStretch(1, 1)
        _cmw_gl.setHorizontalSpacing(10)
        _cmw_gl.addWidget(QLabel("Cursor Style:"), 0, 0)
        self._cursor_combo = QComboBox()
        self._cursor_combo.addItems([
            # Standard system cursors
            "Default", "Cross", "Pointing Hand", "Open Hand",
            "Hourglass", "Forbidden", "IBeam", "Size All", "Blank",
            # Emoji text cursors (rendered via _make_emoji_cursor() in main window)
            "🐼 Panda", "🦦 Otter", "🐱 Cat", "🦈 Shark",
            "🧜 Mermaid Trident", "🛸 UFO", "🦇 Bat",
            "🌊 Wave", "🔥 Fire", "❄ Snowflake", "⚡ Lightning",
            "💀 Skull", "🌸 Sakura", "✨ Sparkle",
            # Extended emoji cursors
            "🐉 Dragon", "🌈 Rainbow", "🧚 Fairy", "👽 Alien",
            "🌙 Moon", "🍭 Candy", "🌿 Leaf", "🎯 Target",
            "🔮 Crystal Ball", "🦋 Butterfly", "🐙 Octopus",
            "🪄 Magic Wand", "🌺 Flower", "💎 Diamond",
            "🍄 Mushroom", "🤠 Cowboy", "☠ Crossbones",
            "🐠 Fish", "🍀 Clover", "🌟 Star", "🦴 Bone",
            "🎃 Pumpkin", "🧿 Evil Eye", "⚗ Flask", "🪸 Coral",
        ])
        self._cursor_combo.setToolTip(
            "Choose the mouse cursor shape used throughout the application.\n"
            "Emoji cursors animate when 'Animate cursor' is enabled.\n"
            "Shows the theme cursor and is disabled when 'Use theme cursor' is checked."
        )
        _cmw_gl.addWidget(self._cursor_combo, 0, 1)
        _cursor_sub_vl.addWidget(self._cursor_manual_widget)
        self._cursor_anim_check = QCheckBox(
            "Animate cursor  (cycles themed frames for emoji cursors)"
        )
        self._cursor_anim_check.setToolTip(
            "When enabled, emoji cursors with defined animation sequences cycle\n"
            "through frames at ~4 fps (e.g. 🦈 snapping, 🔥 flickering, ✨ sparkling).\n"
            "Disable if you prefer a static cursor or need to reduce CPU usage."
        )
        _cursor_sub_vl.addWidget(self._cursor_anim_check)
        cursor_gl.addWidget(self._cursor_sub)
        self._cursor_sub.setVisible(False)  # hidden until custom cursor is enabled
        # Wire enable check → show/hide sub and use_theme check → show/hide manual/info
        def _update_cursor_sub():
            cursor_en = self._cursor_enable_check.isChecked()
            use_theme = self._use_theme_cursor_check.isChecked()
            self._cursor_sub.setVisible(cursor_en)
            # item 1/4: keep combo visible (disabled) when use-theme is on
            self._cursor_manual_widget.setVisible(True)
            self._cursor_combo.setEnabled(cursor_en and not use_theme)
            self._cursor_theme_info_lbl.setVisible(use_theme)
            if use_theme:
                self._sync_use_theme_combos()
            else:
                # Restore last-used cursor when "Use theme" is turned off (item 1).
                last = getattr(self, "_last_cursor_key", "Default")
                with QSignalBlocker(self._cursor_combo):
                    self._set_cursor_combo(last)
        self._cursor_enable_check.toggled.connect(lambda _: _update_cursor_sub())
        self._use_theme_cursor_check.toggled.connect(lambda _: _update_cursor_sub())
        mouse_row.addWidget(grp_cursor, 1)

        ev.addLayout(mouse_row)

        # ---- Sound GroupBox (theme-related — click sounds follow the theme) ----
        grp_sound = QGroupBox("Sound")
        sound_gl = QGridLayout(grp_sound)
        sound_gl.setColumnStretch(1, 1)
        sound_gl.setHorizontalSpacing(10)
        sound_gl.setVerticalSpacing(6)
        self._sound_check = QCheckBox("Enable sounds (off by default)")
        self._sound_check.setToolTip(
            "Master switch — enables all application sounds.\n"
            "Off by default. Individual events can still be muted below."
        )
        self._sound_check.setAccessibleDescription(
            "Enables application sounds and reveals the theme sound profile, volume, and event sound controls."
        )
        sound_gl.addWidget(self._sound_check, 0, 0, 1, 2)

        # Sub-controls container — shown only when sounds are enabled (item 68).
        self._sound_sub_widget = QWidget()
        sub_sound_gl = QGridLayout(self._sound_sub_widget)
        sub_sound_gl.setColumnStretch(1, 1)
        sub_sound_gl.setHorizontalSpacing(10)
        sub_sound_gl.setVerticalSpacing(6)
        sub_sound_gl.setContentsMargins(0, 0, 0, 0)
        self._sound_sub_widget.setVisible(False)  # hidden until sounds enabled
        sound_gl.addWidget(self._sound_sub_widget, 1, 0, 1, 2)

        # Redirect further adds to sub_sound_gl so they appear inside the container.
        _s = sub_sound_gl
        self._use_theme_sound_check = QCheckBox("Use theme sound")
        self._use_theme_sound_check.setToolTip(
            "When enabled the click sound automatically uses the sound profile\n"
            "associated with the currently active visual theme.\n"
            "Each theme has a distinct profile (e.g. Gore = growl, Panda = soft,\n"
            "Alien = bright).  The info label below shows the current profile.\n"
            "Disable to choose a profile manually from the dropdown below."
        )
        _s.addWidget(self._use_theme_sound_check, 0, 0, 1, 2)

        # Informational tooltip still exists on the combo itself.
        # The separate info label is only shown as a fallback when theme
        # detection fails (item 1 — combo stays visible, not replaced by label).
        self._sound_theme_info_lbl = QLabel("")
        self._sound_theme_info_lbl.setWordWrap(True)
        self._sound_theme_info_lbl.setProperty("settingsHint", True)
        self._sound_theme_info_lbl.setWordWrap(True)
        _s.addWidget(self._sound_theme_info_lbl, 1, 0, 1, 2)
        self._sound_theme_info_lbl.setVisible(False)

        # Sound profile dropdown — stays visible in both manual and use-theme
        # modes (item 1).  When "Use theme sound" is ON the combo is disabled
        # and shows the theme's auto-selected profile; when OFF it is enabled
        # and lets the user pick manually.
        self._sound_profile_lbl = QLabel("Sound profile:")
        _s.addWidget(self._sound_profile_lbl, 2, 0)
        self._sound_profile_combo = QComboBox()
        _SOUND_PROFILE_OPTIONS = [
            ("soft",    "Soft — gentle chime 🎵"),
            ("bright",  "Bright — snappy ping ✨"),
            ("dark",    "Dark — low thud 🌑"),
            ("hard",    "Hard — punchy hit 💥"),
            ("warm",    "Warm — mellow tone 🌅"),
            ("icy",     "Icy — crystalline click ❄"),
            ("sparkle", "Sparkle — shimmery tinkle 🌟"),
            ("growl",   "Growl — gritty bass 🩸"),
            ("bubble",  "Bubble — pop 🫧"),
            ("chirp",   "Chirp — bird-like tweet 🐦"),
            ("crunch",  "Crunch — bone snap 💀"),
            ("purr",    "Purr — cat rumble 🐱"),
            ("meow",    "Meow — cat cry 🐱"),
            ("roar",    "Roar — fierce growl 🐉"),
            ("bark",    "Bark — dog bark 🐶"),
            ("howl",    "Howl — wolf howl 🐺"),
            ("hiss",    "Hiss — serpent hiss 🐍"),
            ("rock",    "Rock — cycling guitar riff 🎸"),
            ("splash",  "Splash — water drop 💧"),
            ("tweet",   "Tweet — forest bird 🌿"),
        ]
        for key, label in _SOUND_PROFILE_OPTIONS:
            self._sound_profile_combo.addItem(label, userData=key)
        self._sound_profile_combo.setToolTip(
            "Click-sound profile used when 'Use theme sound' is disabled.\n"
            "Each profile has a distinct tone that matches different moods.\n"
            "Ignored when 'Use theme sound' is enabled."
        )
        _s.addWidget(self._sound_profile_combo, 2, 1)
        self._sound_profile_lbl.setBuddy(self._sound_profile_combo)
        self._sound_profile_combo.setAccessibleName("Sound profile")
        self._sound_profile_combo.setAccessibleDescription(self._sound_profile_combo.toolTip())

        # Custom click sound file (item 3/52 — user-supplied WAV overrides profile)
        click_sound_label = QLabel("Custom click WAV:")
        _s.addWidget(click_sound_label, 3, 0)
        _cw_row = QHBoxLayout()
        self._click_sound_path_edit = QLineEdit()
        click_sound_label.setBuddy(self._click_sound_path_edit)
        self._click_sound_path_edit.setAccessibleName("Custom click WAV path")
        self._click_sound_path_edit.setPlaceholderText("Optional: path to a .wav file…")
        self._click_sound_path_edit.setToolTip(
            "Optional: path to a WAV file to use instead of the profile's synthesised sound.\n"
            "Leave blank to keep using the built-in synthesised sound for the selected profile.\n"
            "The file must be a valid WAV or OGG audio file."
        )
        self._click_sound_path_edit.setAccessibleDescription(self._click_sound_path_edit.toolTip())
        _cw_row.addWidget(self._click_sound_path_edit, 1)
        _cw_browse = self._click_sound_browse_btn = QPushButton("…")
        _cw_browse.setAccessibleName("Browse custom click sound")
        _cw_browse.setToolTip("Browse for a WAV or OGG sound file.")
        _cw_browse.setAccessibleDescription(_cw_browse.toolTip())
        _cw_row.addWidget(_cw_browse)
        _cw_clear = self._click_sound_clear_btn = QPushButton("✕")
        _cw_clear.setAccessibleName("Clear custom click sound")
        _cw_clear.setToolTip("Clear the custom sound path and revert to the built-in synthesised sound.")
        _cw_clear.setAccessibleDescription(_cw_clear.toolTip())
        _cw_clear.clicked.connect(lambda: self._click_sound_path_edit.clear())
        _cw_row.addWidget(_cw_clear)
        _s.addLayout(_cw_row, 3, 1)

        def _browse_click_sound():
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Click Sound File", "",
                "Audio Files (*.wav *.ogg *.mp3 *.flac);;All Files (*)"
            )
            if path:
                self._click_sound_path_edit.setText(path)
        _cw_browse.clicked.connect(_browse_click_sound)
        self._click_sound_path_edit.textChanged.connect(self._on_sound_changed)

        # Volume slider
        volume_label = QLabel("Volume:")
        _s.addWidget(volume_label, 4, 0)
        vol_row = QHBoxLayout()
        self._sound_volume_slider = QSlider(Qt.Orientation.Horizontal)
        volume_label.setBuddy(self._sound_volume_slider)
        self._sound_volume_slider.setRange(0, 100)
        self._sound_volume_slider.setValue(50)
        self._sound_volume_slider.setToolTip(
            "Master volume for all application sounds (0 = silent, 100 = full).\n"
            "Only affects the Qt Multimedia backend; subprocess fallback ignores this."
        )
        self._sound_volume_lbl = QLabel("50%")
        self._sound_volume_lbl.setMinimumWidth(_label_width("100%"))
        self._sound_volume_slider.valueChanged.connect(
            lambda v: self._sound_volume_lbl.setText(f"{v}%")
        )
        vol_row.addWidget(self._sound_volume_slider, 1)
        vol_row.addWidget(self._sound_volume_lbl)
        _s.addLayout(vol_row, 4, 1)

        # Sound event toggles (off by default; each controls a specific app event)
        events_lbl = QLabel("Event sounds:")
        events_lbl.setToolTip(
            "Enable or disable individual application sound events.\n"
            "All are off by default to keep the app unobtrusive."
        )
        _s.addWidget(events_lbl, 5, 0)
        self._btn_mute_all_events = QPushButton("Mute all events")
        self._btn_mute_all_events.setMinimumWidth(140)
        self._btn_mute_all_events.setToolTip(
            "Turn off all three event-sound checkboxes at once.\n"
            "Does not affect the master Enable sounds toggle."
        )
        self._btn_mute_all_events.clicked.connect(self._on_mute_all_events)
        _s.addWidget(self._btn_mute_all_events, 8, 0, 1, 2)
        self._sound_theme_change_chk = QCheckBox("Play sound when theme changes")
        self._sound_theme_change_chk.setToolTip(
            "Play a short whoosh sound whenever the active theme is switched.\n"
            "Off by default."
        )
        _s.addWidget(self._sound_theme_change_chk, 5, 1)

        self._sound_tab_switch_chk = QCheckBox("Play sound when switching tabs")
        self._sound_tab_switch_chk.setToolTip(
            "Play a soft tick when you click between the main tabs.\n"
            "Off by default."
        )
        _s.addWidget(self._sound_tab_switch_chk, 6, 1)

        self._sound_drag_enter_chk = QCheckBox("Play sound when files are dragged in")
        self._sound_drag_enter_chk.setToolTip(
            "Play a ping when files are dragged into the file list.\n"
            "Off by default."
        )
        _s.addWidget(self._sound_drag_enter_chk, 7, 1)
        QWidget.setTabOrder(self._sound_volume_slider, self._sound_theme_change_chk)
        QWidget.setTabOrder(self._sound_drag_enter_chk, self._btn_mute_all_events)

        # grp_sound is added to the dedicated Sound tab below; keep the reference.
        self._grp_sound = grp_sound

        # ---- Button Press Animation GroupBox ----
        grp_btn_anim = QGroupBox("Button Press Animation")
        btn_anim_gl = QGridLayout(grp_btn_anim)
        btn_anim_gl.setColumnStretch(1, 1)
        btn_anim_gl.setHorizontalSpacing(10)
        btn_anim_gl.setVerticalSpacing(6)
        self._button_anim_check = QCheckBox(
            "Enable button press animations"
        )
        self._button_anim_check.setToolTip(
            "When enabled every QPushButton in the app plays a short animation\n"
            "when clicked — a subtle slide, bounce, shake, or particle burst.\n"
            "Off by default. Enable it only if you want button motion."
        )
        self._button_anim_check.setAccessibleDescription(
            "Enables button press animations and reveals the manual animation picker plus the theme-matching toggle."
        )
        btn_anim_gl.addWidget(self._button_anim_check, 0, 0, 1, 2)
        # Container for sub-options — hidden until button animation is enabled
        self._btn_anim_sub = QWidget()
        _ba_vl = QVBoxLayout(self._btn_anim_sub)
        _ba_vl.setContentsMargins(16, 0, 0, 0)
        _ba_vl.setSpacing(4)
        self._use_theme_button_anim_check = QCheckBox(
            "Use theme animation (each theme picks its own style)"
        )
        self._use_theme_button_anim_check.setToolTip(
            "When checked the animation style is chosen automatically by the\n"
            "active theme — e.g. Gore/Zombie/Dragon gets 'Shatter', Alien/Neon\n"
            "gets 'Shake', Fairy/Sakura gets 'Bounce'.\n"
            "Uncheck to force a fixed style from the dropdown below."
        )
        _ba_vl.addWidget(self._use_theme_button_anim_check)
        _ba_style_row = QHBoxLayout()
        _ba_style_row.addWidget(QLabel("Animation style:"))
        self._button_anim_style_combo = QComboBox()
        _BUTTON_ANIM_OPTIONS = [
            ("press",   "Press — 4 px downward nudge"),
            ("fall",    "Fall — 12 px drop and spring back"),
            ("bounce",  "Bounce — button leaps up and bounces back"),
            ("shake",   "Shake — rapid left/right vibration"),
            ("shatter", "Shatter — particle burst from button centre"),
            ("vanish",  "Vanish — shrinks to nothing then snaps back"),
            ("explode", "Explode — expands outward then collapses"),
            ("bite",    "Bite — progressive shark bite marks"),
            ("abduct",  "Abduct — lifts the button in a tractor beam"),
        ]
        _BUTTON_ANIM_TIPS = {
            "press":   "The button shifts 4 pixels down on press then springs back.\n"
                       "Subtle and satisfying — closest to a real physical button.",
            "fall":    "The button slides 12 pixels down over ~260 ms then springs back.\n"
                       "Heavier feel, great for ocean/cave/goth themes.",
            "bounce":  "The button shoots up 6 pixels then bounces back down.\n"
                       "Playful and energetic — great for fairy/candy/sakura themes.",
            "shake":   "Rapid left/right vibration (~5 px over ~300 ms).\n"
                       "Aggressive energy — great for neon/alien/storm themes.",
            "shatter": "Spawns themed click-effect particles from the button centre.\n"
                       "Requires click effects to be enabled for best results.\n"
                       "Dramatic — great for gore/volcano/dragon themes.",
            "vanish":  "The button shrinks toward its centre then elastically snaps back.\n"
                       "Fun and punchy — great for fairy/candy/panda themes.",
            "explode": "The button rapidly expands outward then bounces back to size.\n"
                       "Big impact energy — great for volcano/storm/neon themes.",
            "bite": "Shark bite marks accumulate on the button and fade after inactivity.",
            "abduct": "The button rises in an alien tractor beam, then returns to its position.",
        }
        for key, label in _BUTTON_ANIM_OPTIONS:
            self._button_anim_style_combo.addItem(label, userData=key)
            idx = self._button_anim_style_combo.count() - 1
            tip = _BUTTON_ANIM_TIPS.get(key, "")
            if tip:
                self._button_anim_style_combo.setItemData(
                    idx, tip, Qt.ItemDataRole.ToolTipRole
                )
        self._button_anim_style_combo.setToolTip(
            "Choose the press-animation style applied to every button.\n"
            "Visible but disabled while 'Use theme animation' is checked.\n"
            "Uncheck it to restore your manual button animation."
        )
        self._button_anim_style_combo.setMinimumWidth(220)
        _ba_style_row.addWidget(self._button_anim_style_combo, 1)
        # Wrap style row in a container so we can hide it as a unit (item 4)
        self._btn_anim_style_widget = QWidget()
        _bas_vl = QVBoxLayout(self._btn_anim_style_widget)
        _bas_vl.setContentsMargins(0, 0, 0, 0)
        _bas_vl.addLayout(_ba_style_row)
        _ba_vl.addWidget(self._btn_anim_style_widget)
        self._btn_anim_theme_info_lbl = QLabel("Theme button animation: —")
        self._btn_anim_theme_info_lbl.setProperty("settingsHint", True)
        self._btn_anim_theme_info_lbl.setWordWrap(True)
        self._btn_anim_theme_info_lbl.setVisible(False)
        _ba_vl.addWidget(self._btn_anim_theme_info_lbl)
        btn_anim_gl.addWidget(self._btn_anim_sub, 1, 0, 1, 2)
        # Show/hide sub-container when enable checkbox changes
        def _update_btn_anim_sub():
            enabled = self._button_anim_check.isChecked()
            use_theme = self._use_theme_button_anim_check.isChecked()
            self._btn_anim_sub.setVisible(enabled)
            # Item 1: keep combo visible but disabled when "Use theme" is on.
            self._btn_anim_style_widget.setVisible(True)
            self._button_anim_style_combo.setEnabled(enabled and not use_theme)
            self._btn_anim_theme_info_lbl.setVisible(use_theme)
            if use_theme and enabled:
                self._update_btn_anim_theme_info()
        self._button_anim_check.toggled.connect(lambda _: _update_btn_anim_sub())
        self._use_theme_button_anim_check.toggled.connect(lambda _: _update_btn_anim_sub())
        self._btn_anim_sub.setVisible(False)  # hidden by default

        ev.addWidget(grp_btn_anim)

        # ---- Banner & SVG Animation GroupBox (moved here from General tab) ----
        grp_banner = QGroupBox("Banner && SVG Badge Animation")
        banner_gl = QGridLayout(grp_banner)
        banner_gl.setColumnStretch(1, 1)
        banner_gl.setHorizontalSpacing(10)
        banner_gl.setVerticalSpacing(6)

        self._animated_banner_check = QCheckBox(
            "Enable animated banner emojis && SVG badge (off by default)"
        )
        self._animated_banner_check.setToolTip(
            "When enabled: the banner emoji in the header animates continuously\n"
            "and the theme SVG badge in the tab bar plays its built-in animation.\n"
            "When disabled: both are rendered statically, saving CPU/GPU resources."
        )
        self._animated_banner_check.setAccessibleDescription(
            "Enables the animated banner and reveals the banner animation picker plus the theme-matching toggle."
        )
        banner_gl.addWidget(self._animated_banner_check, 0, 0, 1, 2)

        # Sub-container: hidden until banner animation is enabled (item 68)
        self._banner_anim_sub = QWidget()
        _ban_sub_gl = QGridLayout(self._banner_anim_sub)
        _ban_sub_gl.setContentsMargins(16, 0, 0, 0)
        _ban_sub_gl.setColumnStretch(1, 1)
        _ban_sub_gl.setHorizontalSpacing(10)
        _ban_sub_gl.setVerticalSpacing(6)
        self._banner_anim_combo = QComboBox()
        _BANNER_ANIM_OPTIONS = [
            ("spin",     "Spin – continuous 360° rotation"),
            ("bounce",   "Bounce – gentle vertical bobbing"),
            ("shake",    "Shake – rapid horizontal quiver"),
            ("pendulum", "Pendulum – swinging back and forth"),
            ("pulse",    "Pulse – rhythmic scale in/out"),
            ("float",    "Float – slow dreamy vertical drift"),
            ("flip",     "Flip – horizontal squeeze-and-flip"),
            ("orbit",    "Orbit – emoji circles around the centre point"),
            ("glitch",   "Glitch – jittery digital glitch stutter"),
            ("drip",     "Drip – slowly falls and shrinks then resets"),
        ]
        _BANNER_ANIM_TIPS = {
            "spin":     "The emoji rotates continuously like a gear (~6 s per full turn).",
            "bounce":   "The emoji bobs up and down with a smooth sine-wave motion.",
            "shake":    "The emoji vibrates rapidly side to side — great for aggressive themes.",
            "pendulum": "The emoji swings back and forth like a pendulum clock.",
            "pulse":    "The emoji slowly breathes in and out, pulsing between 75% and 125% size.",
            "float":    "The emoji drifts up and down lazily — perfect for calm or dreamy themes.",
            "flip":     "The emoji periodically squishes flat and pops back, like a coin flip.",
            "orbit":    "The emoji circles around its centre point in a small orbit — great for\n"
                        "themes like space, alien, or mermaid.",
            "glitch":   "The emoji stutters and jumps to random nearby positions each frame —\n"
                        "great for gore, alien, or cyber/glitch themes.",
            "drip":     "The emoji slowly falls downward while shrinking and wobbling, then\n"
                        "resets to the top — perfect for blood/water drip themes like Gore or Ocean.",
        }
        for key, label in _BANNER_ANIM_OPTIONS:
            self._banner_anim_combo.addItem(label, userData=key)
            idx = self._banner_anim_combo.count() - 1
            tip = _BANNER_ANIM_TIPS.get(key, "")
            if tip:
                self._banner_anim_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._banner_anim_combo.setToolTip(
            "Choose the animation style for the banner emoji when animation is enabled.\n"
            "Visible but disabled while 'Use theme animation' is checked.\n"
            "Uncheck it to restore your manual banner animation."
        )
        self._banner_anim_combo.setMinimumWidth(220)

        # Wrap animation label+combo in a container so we can hide it (item 4)
        self._banner_manual_widget = QWidget()
        _bman_row = QHBoxLayout(self._banner_manual_widget)
        _bman_row.setContentsMargins(0, 0, 0, 0)
        _bman_row.addWidget(QLabel("Banner animation:"))
        _bman_row.addWidget(self._banner_anim_combo, 1)
        _ban_sub_gl.addWidget(self._banner_manual_widget, 0, 0, 1, 2)

        self._banner_use_theme_anim_check = QCheckBox(
            "Use theme animation (each theme has its own style)"
        )
        self._banner_use_theme_anim_check.setToolTip(
            "When checked the animation style is chosen automatically by the active\n"
            "theme (e.g. Bat Cave uses bounce, Alien uses orbit, Goth uses pendulum).\n"
            "Uncheck to override with your own style from the dropdown above."
        )
        _ban_sub_gl.addWidget(self._banner_use_theme_anim_check, 1, 0, 1, 2)
        # Info label shown when use-theme is ON (item 4)
        self._banner_theme_info_lbl = QLabel("Theme banner animation: —")
        self._banner_theme_info_lbl.setProperty("settingsHint", True)
        self._banner_theme_info_lbl.setWordWrap(True)
        self._banner_theme_info_lbl.setVisible(False)
        _ban_sub_gl.addWidget(self._banner_theme_info_lbl, 2, 0, 1, 2)
        # Add sub-container to banner_gl and wire visibility to enable checkbox
        banner_gl.addWidget(self._banner_anim_sub, 1, 0, 1, 2)
        def _update_banner_anim_sub(checked: bool = None):
            enabled = self._animated_banner_check.isChecked()
            use_theme = self._banner_use_theme_anim_check.isChecked()
            self._banner_anim_sub.setVisible(enabled)
            # Item 1: keep combo visible but disabled when "Use theme" is on.
            self._banner_manual_widget.setVisible(True)
            self._banner_anim_combo.setEnabled(enabled and not use_theme)
            self._banner_theme_info_lbl.setVisible(use_theme)
            if use_theme and enabled:
                self._update_banner_theme_info()
        self._animated_banner_check.toggled.connect(_update_banner_anim_sub)
        self._banner_use_theme_anim_check.toggled.connect(lambda _: _update_banner_anim_sub())
        self._banner_anim_sub.setVisible(False)  # hidden until banner is enabled

        self._show_splash_check = QCheckBox(
            "Show themed splash screen on startup (next launch; off by default)"
        )
        self._show_splash_check.setToolTip(
            "When enabled: an animated themed splash screen is shown while the\n"
            "app loads on startup.  Disable to skip straight to the main window.\n"
            "Saved now; takes effect the next time you launch the application."
        )
        banner_gl.addWidget(self._show_splash_check, 2, 0, 1, 2)

        tv.addWidget(grp_banner)

        # Wrap the theme tab contents in a scroll area so all controls are always
        # reachable regardless of screen/window size.
        theme_scroll = QScrollArea()
        theme_scroll.setWidget(theme_tab)
        theme_scroll.setWidgetResizable(True)
        theme_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        theme_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tabs.addTab(theme_scroll, "🎨 Theme")

        # ================================================================
        # ---- General tab ----
        # ================================================================
        gen_tab = QWidget()
        gv = QVBoxLayout(gen_tab)
        gv.setContentsMargins(6, 6, 6, 6)
        gv.setSpacing(6)

        general_intro = QLabel(
            "Quick guide: Theme handles colors and visuals, General handles layout, scaling, tooltip wording, and history, "
            "Sound controls clicks and ambience, and Effects controls optional visual effects. "
            "Most changes apply immediately."
        )
        general_intro.setWordWrap(True)
        general_intro.setProperty("settingsGuide", True)
        general_intro.setAccessibleName("Settings overview")
        general_intro.setAccessibleDescription(
            "Summarizes which settings live on each tab and notes that most changes apply immediately."
        )
        gv.addWidget(general_intro)

        # ---- Tooltip Wording & Style GroupBox ----
        self._grp_misc = QGroupBox("Tooltip Wording & Style")
        self._grp_misc.setAccessibleName("Tooltip wording and style settings")
        self._grp_misc.setAccessibleDescription(
            "Adjust tooltip font size, wording mode, and popup box style."
        )
        misc_gl = QGridLayout(self._grp_misc)
        misc_gl.setColumnStretch(1, 1)
        misc_gl.setHorizontalSpacing(10)
        misc_gl.setVerticalSpacing(6)
        misc_gl.addWidget(QLabel("Tooltip Font Size (pt):"), 0, 0)
        self._font_size_spin = QSpinBox()
        self._font_size_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._font_size_spin.setRange(8, 24)
        self._font_size_spin.setValue(10)
        self._font_size_spin.setMaximumWidth(80)
        self._font_size_spin.setToolTip(
            "Sets the tooltip font size in points.\n"
            "The UI Scale setting (General → UI Scaling) does NOT change tooltips;\n"
            "tooltips always use this exact size regardless of UI Scale."
        )
        misc_gl.addWidget(self._font_size_spin, 0, 1, Qt.AlignmentFlag.AlignLeft)
        misc_gl.addWidget(QLabel("Tooltip Wording:"), 1, 0)
        self._tooltip_mode_combo = QComboBox()
        for mode in TOOLTIP_MODES:
            self._tooltip_mode_combo.addItem(mode)
            idx = self._tooltip_mode_combo.count() - 1
            tip = TOOLTIP_MODE_ITEM_TIPS.get(mode, "")
            if tip:
                self._tooltip_mode_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._tooltip_mode_combo.setAccessibleName("Tooltip wording mode")
        self._tooltip_mode_combo.setAccessibleDescription(
            "Choose how tooltip text is written. No Filter 🤬 is the fully unfiltered option. Use Tooltip Box Style to change the tooltip box appearance."
        )
        self._tooltip_mode_combo.setToolTip(
            "Controls how tooltips appear throughout the app.\n"
            "Tooltip Wording changes the text; No Filter 🤬 is the fully unfiltered option.\n"
            "Tooltip Box Style changes the popup appearance."
        )
        self._tooltip_mode_combo.setMaximumWidth(220)
        misc_gl.addWidget(self._tooltip_mode_combo, 1, 1, Qt.AlignmentFlag.AlignLeft)
        misc_gl.addWidget(QLabel("Tooltip Box Style:"), 2, 0)
        self._tooltip_style_combo = QComboBox()
        _TOOLTIP_STYLE_ENTRIES = [
            ("Auto (follow theme)",  "Tooltip style follows the active theme automatically."),
            ("Angular",              "Sharp rectangular corners. Clean and minimal."),
            ("Bubbly",               "Rounded corners, bold text. Friendly and playful."),
            ("Rounded",              "Soft medium-radius corners. Works well with most themes."),
            ("Icy",                  "Frosted blue tint with subtle glow. For ice/arctic themes."),
            ("Wavy",                 "Alternating radius corners for a wavy feel. Ocean/mermaid themes."),
            ("Neon",                 "Bold glowing border that pulses with the accent color."),
            ("Classic",              "Traditional solid border. Familiar and unobtrusive."),
        ]
        for style_name, style_tip in _TOOLTIP_STYLE_ENTRIES:
            self._tooltip_style_combo.addItem(style_name)
            idx = self._tooltip_style_combo.count() - 1
            self._tooltip_style_combo.setItemData(idx, style_tip, Qt.ItemDataRole.ToolTipRole)
        self._tooltip_style_combo.setAccessibleName("Tooltip box style")
        self._tooltip_style_combo.setAccessibleDescription(
            "Choose the tooltip popup shape and appearance. Use Tooltip Wording to change the text."
        )
        self._tooltip_style_combo.setToolTip(
            "Controls the visual shape and appearance of tooltip boxes.\n"
            "Auto follows the active theme. Other options force a fixed style."
        )
        self._tooltip_style_combo.setMaximumWidth(220)
        misc_gl.addWidget(self._tooltip_style_combo, 2, 1, Qt.AlignmentFlag.AlignLeft)
        tooltip_note = QLabel(
            "ℹ  Tooltip Wording changes the text; No Filter 🤬 is the fully unfiltered option. Tooltip Box Style changes the popup appearance."
        )
        tooltip_note.setWordWrap(True)
        tooltip_note.setProperty("settingsHint", True)
        misc_gl.addWidget(tooltip_note, 3, 0, 1, 2)

        gv.addWidget(self._grp_misc)

        # ---- UI Scaling GroupBox ----
        grp_scale = QGroupBox("UI Scaling")
        grp_scale.setAccessibleName("Layout and scaling settings")
        grp_scale.setAccessibleDescription(
            "Adjust UI scale, button height, spacing, border radius, and panel padding."
        )
        scale_gl = QGridLayout(grp_scale)
        scale_gl.setColumnStretch(1, 1)
        scale_gl.setHorizontalSpacing(10)
        scale_gl.setVerticalSpacing(6)

        scale_gl.addWidget(QLabel("UI Scale:"), 0, 0)
        self._ui_scale_combo = QComboBox()
        for _key, label, _factor, tip in get_ui_scale_presets():
            self._ui_scale_combo.addItem(label)
            idx = self._ui_scale_combo.count() - 1
            self._ui_scale_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._ui_scale_combo.setToolTip(
            "Scale the application's base font size for all UI elements.\n"
            "Changes apply immediately — no restart needed."
        )
        self._ui_scale_combo.setMaximumWidth(220)
        scale_gl.addWidget(self._ui_scale_combo, 0, 1, Qt.AlignmentFlag.AlignLeft)

        scale_note = QLabel(
            "ℹ  Scales all text and controls. Tooltip size is controlled separately in Tooltip Wording & Style above."
        )
        scale_note.setWordWrap(True)
        scale_note.setProperty("settingsHint", True)
        scale_note.setAccessibleName("UI scaling guidance")
        scale_note.setAccessibleDescription(
            "Explains that UI scale affects text and controls while tooltip size is controlled separately."
        )
        scale_gl.addWidget(scale_note, 1, 0, 1, 2)

        self._scale_preview_frame = QFrame()
        self._scale_preview_frame.setObjectName("scalePreviewFrame")
        self._scale_preview_frame.setAccessibleName("UI scale live preview")
        self._scale_preview_frame.setAccessibleDescription(
            "Shows how button height, spacing, border radius, and padding change live as you adjust the layout controls."
        )
        scale_preview_layout = QVBoxLayout(self._scale_preview_frame)
        scale_preview_layout.setContentsMargins(8, 8, 8, 8)
        scale_preview_layout.setSpacing(6)
        self._scale_preview_title = QLabel("Live preview")
        self._scale_preview_title.setWordWrap(True)
        self._scale_preview_title.setAccessibleName("Live preview heading")
        self._scale_preview_title.setAccessibleDescription(
            "Heading for the live preview area that shows the current UI scale."
        )
        scale_preview_layout.addWidget(self._scale_preview_title)
        self._scale_preview_sample_label = QLabel("Sample label follows the current UI scale.")
        self._scale_preview_sample_label.setWordWrap(True)
        self._scale_preview_sample_label.setAccessibleName("UI scale preview sample label")
        self._scale_preview_sample_label.setAccessibleDescription(
            "Sample text that changes with the current UI scale settings."
        )
        scale_preview_layout.addWidget(self._scale_preview_sample_label)
        sample_row = QHBoxLayout()
        sample_row.setContentsMargins(0, 0, 0, 0)
        sample_row.setSpacing(6)
        self._scale_preview_button = QPushButton("Sample button")
        self._scale_preview_button.setAccessibleName("Scale preview sample button")
        self._scale_preview_button.setAccessibleDescription(
            "Sample button used to preview the current UI scale."
        )
        self._scale_preview_combo = QComboBox()
        self._scale_preview_combo.addItems(["Sample A", "Sample B", "Sample C"])
        self._scale_preview_combo.setMaximumWidth(160)
        self._scale_preview_combo.setAccessibleName("Scale preview sample combo box")
        self._scale_preview_combo.setAccessibleDescription(
            "Sample combo box used to preview the current UI scale."
        )
        sample_row.addWidget(self._scale_preview_button)
        sample_row.addWidget(self._scale_preview_combo, 1)
        scale_preview_layout.addLayout(sample_row)
        self._scale_preview_detail = QLabel(
            "Adjust button height, spacing, border radius, and padding to see the preview update immediately."
        )
        self._scale_preview_detail.setWordWrap(True)
        self._scale_preview_detail.setAccessibleName("UI scale preview details")
        self._scale_preview_detail.setAccessibleDescription(
            "Explains how the live preview reflects the current layout controls, including button height, spacing, border radius, and padding."
        )
        scale_preview_layout.addWidget(self._scale_preview_detail)
        scale_gl.addWidget(self._scale_preview_frame, 6, 0, 1, 2)

        # Button / Control Height (items 6/7)
        scale_gl.addWidget(QLabel("Button Height:"), 2, 0)
        self._btn_height_combo = QComboBox()
        _BTN_HEIGHT_OPTIONS = [
            ("Compact  (22 px min)",   "Compact",     "Shorter buttons and controls — fits more on screen."),
            ("Normal   (26 px min)",   "Normal",      "Default button height. Comfortable for most displays."),
            ("Comfortable  (32 px min)", "Comfortable", "Taller buttons — easier to click, especially on touch screens."),
        ]
        for label, _key, tip in _BTN_HEIGHT_OPTIONS:
            self._btn_height_combo.addItem(label, userData=_key)
            idx = self._btn_height_combo.count() - 1
            self._btn_height_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._btn_height_combo.setToolTip(
            "Set the minimum height for buttons and combo boxes.\n"
            "Compact fits more controls on screen; Comfortable is easier to click."
        )
        self._btn_height_combo.setMaximumWidth(220)
        scale_gl.addWidget(self._btn_height_combo, 2, 1, Qt.AlignmentFlag.AlignLeft)

        # Widget Spacing (items 6/7)
        scale_gl.addWidget(QLabel("Widget Spacing:"), 3, 0)
        self._widget_spacing_combo = QComboBox()
        _SPACING_OPTIONS = [
            ("Tight  (2 px)",   "Tight",   "Minimal spacing between widgets — maximise screen use."),
            ("Normal  (4 px)",  "Normal",  "Default spacing. Balanced and readable."),
            ("Relaxed  (8 px)", "Relaxed", "More breathing room between controls — easier to read."),
        ]
        for label, _key, tip in _SPACING_OPTIONS:
            self._widget_spacing_combo.addItem(label, userData=_key)
            idx = self._widget_spacing_combo.count() - 1
            self._widget_spacing_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._widget_spacing_combo.setToolTip(
            "Set the spacing between widgets in tool panels.\n"
            "Tight fits more controls; Relaxed is easier to read."
        )
        self._widget_spacing_combo.setMaximumWidth(220)
        scale_gl.addWidget(self._widget_spacing_combo, 3, 1, Qt.AlignmentFlag.AlignLeft)

        # Panel / group box border radius (item 7)
        scale_gl.addWidget(QLabel("Border Radius:"), 4, 0)
        self._border_radius_combo = QComboBox()
        _BR_OPTIONS = [
            ("None  (0 px)",        "None",     "Square corners on all panels and buttons."),
            ("Subtle  (3 px)",      "Subtle",   "Very slight rounding — barely noticeable."),
            ("Normal  (6 px)",      "Normal",   "Default rounding. Balanced and modern."),
            ("Rounded  (10 px)",    "Rounded",  "Noticeably rounded corners — friendly look."),
            ("Pill  (16 px)",       "Pill",     "Maximum rounding — very soft, bubbly feel."),
        ]
        for label, _key, tip in _BR_OPTIONS:
            self._border_radius_combo.addItem(label, userData=_key)
            idx = self._border_radius_combo.count() - 1
            self._border_radius_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._border_radius_combo.setToolTip(
            "Set the corner rounding radius for buttons, panels, and input fields.\n"
            "'None' gives a clean square look; 'Pill' gives a very soft rounded look."
        )
        self._border_radius_combo.setMaximumWidth(220)
        scale_gl.addWidget(self._border_radius_combo, 4, 1, Qt.AlignmentFlag.AlignLeft)

        # Group box content padding (item 7)
        scale_gl.addWidget(QLabel("Panel Padding:"), 5, 0)
        self._panel_padding_combo = QComboBox()
        _PAD_OPTIONS = [
            ("Minimal  (2 px)",  "Minimal",  "Very little padding inside panels — fits more content."),
            ("Normal  (6 px)",   "Normal",   "Default padding. Comfortable and readable."),
            ("Spacious  (12 px)", "Spacious", "Generous padding — easier to scan at a glance."),
        ]
        for label, _key, tip in _PAD_OPTIONS:
            self._panel_padding_combo.addItem(label, userData=_key)
            idx = self._panel_padding_combo.count() - 1
            self._panel_padding_combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)
        self._panel_padding_combo.setToolTip(
            "Set the internal padding inside group boxes and panels.\n"
            "'Minimal' fits more on screen; 'Spacious' is easier to scan."
        )
        self._panel_padding_combo.setMaximumWidth(220)
        scale_gl.addWidget(self._panel_padding_combo, 5, 1, Qt.AlignmentFlag.AlignLeft)

        def _update_scale_preview() -> None:
            btn_height_map = {"Compact": 22, "Normal": 26, "Comfortable": 32}
            spacing_map = {"Tight": 2, "Normal": 4, "Relaxed": 8}
            radius_map = {"None": 0, "Subtle": 3, "Normal": 6, "Rounded": 10, "Pill": 16}
            padding_map = {"Minimal": 2, "Normal": 6, "Spacious": 12}
            theme = self._theme if isinstance(self._theme, dict) else {}
            bg = theme.get("background", "#1a1a2e")
            surface = theme.get("surface", "#16213e")
            accent = theme.get("accent", "#e94560")
            text = theme.get("text", "#eaeaea")
            scale_key = self._settings.get("ui_scale", "Normal")
            self._scale_preview_title.setText(
                f"Live preview — {scale_key} scale, "
                f"{self._font_size_spin.value()} pt tooltip font, "
                f"{self._btn_height_combo.currentText().split('  ', 1)[0]} buttons"
            )
            self._scale_preview_sample_label.setText(
                "Sample label follows the current UI scale. "
                "Try changing scale, height, spacing, radius, or padding."
            )
            btn_h_key = self._btn_height_combo.currentData() or "Normal"
            spacing_key = self._widget_spacing_combo.currentData() or "Normal"
            radius_key = self._border_radius_combo.currentData() or "Normal"
            padding_key = self._panel_padding_combo.currentData() or "Normal"
            btn_h = btn_height_map.get(btn_h_key, 26)
            spacing = spacing_map.get(spacing_key, 4)
            radius = radius_map.get(radius_key, 6)
            padding = padding_map.get(padding_key, 6)
            self._scale_preview_combo.setStyleSheet(
                f"QComboBox {{ min-height: {btn_h}px; background-color: {bg}; color: {text}; border-radius: {radius}px; }}"
            )
            self._scale_preview_button.setStyleSheet(
                f"QPushButton {{ min-height: {btn_h}px; background-color: {accent}; color: {text}; border-radius: {radius}px; }}"
            )
            self._scale_preview_button.setMinimumHeight(btn_h)
            self._scale_preview_combo.setMinimumHeight(btn_h)
            self._scale_preview_frame.setStyleSheet(
                f"#scalePreviewFrame {{ background-color: {surface}; color: {text}; border: 1px solid {accent}; border-radius: {radius}px; }}"
            )
            layout = self._scale_preview_frame.layout()
            if layout is not None:
                layout.setSpacing(spacing)
                layout.setContentsMargins(padding, padding, padding, padding)
            self._scale_preview_detail.setText(
                f"Live preview: button height {btn_h}px • widget spacing {spacing}px • border radius {radius}px • panel padding {padding}px."
            )
            self._scale_preview_sample_label.setStyleSheet(f"color: {text}; background: transparent;")
            self._scale_preview_title.setStyleSheet(f"color: {text}; background: transparent;")
            self._scale_preview_detail.setStyleSheet(f"color: {text}; background: transparent;")

        self._update_scale_preview = _update_scale_preview
        self.settings_changed.connect(lambda: _update_scale_preview())
        self.theme_changed.connect(lambda *_: _update_scale_preview())
        self.theme_changed.connect(
            lambda *_: _update_settings_background_overlay(
                self._custom_bg_check.isChecked(),
                self._use_theme_bg_check.isChecked(),
                self._custom_bg_path_edit.text().strip(),
            )
        )

        gv.addWidget(grp_scale)

        # ---- History GroupBox (items 8/9) ----
        grp_history = QGroupBox("📋  History")
        grp_history.setAccessibleName("History settings")
        grp_history.setAccessibleDescription(
            "Set history limits and choose which tools or builders save history entries."
        )
        hist_gl = QGridLayout(grp_history)
        hist_gl.setColumnStretch(1, 1)
        hist_gl.setHorizontalSpacing(10)
        hist_gl.setVerticalSpacing(6)

        # Default max entries
        hist_gl.addWidget(QLabel("Default history limit per tool or builder:"), 0, 0)
        self._history_max_spin = QSpinBox()
        self._history_max_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self._history_max_spin.setRange(10, 5000)
        self._history_max_spin.setValue(50)
        self._history_max_spin.setSingleStep(10)
        self._history_max_spin.setSuffix("  entries")
        self._history_max_spin.setMaximumWidth(130)
        self._history_max_spin.setToolTip(
            "Default maximum number of history entries kept per tool or builder.\n"
            "Non-zero per-tool limits below override this value.\n"
            "Oldest entries are automatically removed when the limit is reached.\n"
            "Default: 50. Maximum: 5000."
        )
        hist_gl.addWidget(self._history_max_spin, 0, 1, Qt.AlignmentFlag.AlignLeft)

        # Per-tool max entries
        per_lbl = QLabel("Per-tool / per-builder overrides (0 keeps the default above):")
        per_lbl.setProperty("settingsHint", True)
        per_lbl.setWordWrap(True)
        per_lbl.setAccessibleName("History limit overrides guidance")
        per_lbl.setAccessibleDescription(
            "Explains that zero keeps the shared default history limit."
        )
        hist_gl.addWidget(per_lbl, 1, 0, 1, 2)

        hist_gl.addWidget(QLabel("  Converter:"), 2, 0)
        self._history_max_conv_spin = QSpinBox()
        self._history_max_conv_spin.setRange(0, 5000)
        self._history_max_conv_spin.setSpecialValueText("default")
        self._history_max_conv_spin.setValue(0)
        self._history_max_conv_spin.setSuffix("  entries")
        self._history_max_conv_spin.setMaximumWidth(130)
        self._history_max_conv_spin.setToolTip(
            "Maximum history entries for the File Converter (0 keeps the default above)."
        )
        hist_gl.addWidget(self._history_max_conv_spin, 2, 1, Qt.AlignmentFlag.AlignLeft)

        hist_gl.addWidget(QLabel("  Alpha Fixer:"), 3, 0)
        self._history_max_alpha_spin = QSpinBox()
        self._history_max_alpha_spin.setRange(0, 5000)
        self._history_max_alpha_spin.setSpecialValueText("default")
        self._history_max_alpha_spin.setValue(0)
        self._history_max_alpha_spin.setSuffix("  entries")
        self._history_max_alpha_spin.setMaximumWidth(130)
        self._history_max_alpha_spin.setToolTip(
            "Maximum history entries for Alpha Fixer (0 keeps the default above)."
        )
        hist_gl.addWidget(self._history_max_alpha_spin, 3, 1, Qt.AlignmentFlag.AlignLeft)

        hist_gl.addWidget(QLabel("  Alpha Painter:"), 4, 0)
        self._history_max_sel_spin = QSpinBox()
        self._history_max_sel_spin.setRange(0, 5000)
        self._history_max_sel_spin.setSpecialValueText("default")
        self._history_max_sel_spin.setValue(0)
        self._history_max_sel_spin.setSuffix("  entries")
        self._history_max_sel_spin.setMaximumWidth(130)
        self._history_max_sel_spin.setToolTip(
            "Maximum history entries for Alpha Painter (0 keeps the default above)."
        )
        hist_gl.addWidget(self._history_max_sel_spin, 4, 1, Qt.AlignmentFlag.AlignLeft)

        hist_gl.addWidget(QLabel("  GIF Builder:"), 5, 0)
        self._history_max_gif_spin = QSpinBox()
        self._history_max_gif_spin.setRange(0, 5000)
        self._history_max_gif_spin.setSpecialValueText("default")
        self._history_max_gif_spin.setValue(0)
        self._history_max_gif_spin.setSuffix("  entries")
        self._history_max_gif_spin.setMaximumWidth(130)
        self._history_max_gif_spin.setToolTip(
            "Maximum history entries for the GIF Builder (0 keeps the default above)."
        )
        hist_gl.addWidget(self._history_max_gif_spin, 5, 1, Qt.AlignmentFlag.AlignLeft)

        hist_gl.addWidget(QLabel("  Video Builder:"), 6, 0)
        self._history_max_video_spin = QSpinBox()
        self._history_max_video_spin.setRange(0, 5000)
        self._history_max_video_spin.setSpecialValueText("default")
        self._history_max_video_spin.setValue(0)
        self._history_max_video_spin.setSuffix("  entries")
        self._history_max_video_spin.setMaximumWidth(130)
        self._history_max_video_spin.setToolTip(
            "Maximum history entries for the Video Builder (0 keeps the default above)."
        )
        hist_gl.addWidget(self._history_max_video_spin, 6, 1, Qt.AlignmentFlag.AlignLeft)

        # Track history checkboxes
        track_lbl = QLabel("Record history for these tools and builders:")
        track_lbl.setProperty("settingsHint", True)
        track_lbl.setWordWrap(True)
        track_lbl.setAccessibleName("History tracking options")
        track_lbl.setAccessibleDescription(
            "Introduces the switches that decide whether each tool and builder records history entries."
        )
        hist_gl.addWidget(track_lbl, 7, 0, 1, 2)

        self._chk_track_converter = QCheckBox("Converter")
        self._chk_track_converter.setChecked(True)
        self._chk_track_converter.setToolTip(
            "Save File Converter batches to history when enabled."
        )
        self._chk_track_converter.setAccessibleName("Save Converter history")
        self._chk_track_converter.setAccessibleDescription(
            self._chk_track_converter.toolTip()
        )
        hist_gl.addWidget(self._chk_track_converter, 8, 0)

        self._chk_track_alpha = QCheckBox("Alpha Fixer")
        self._chk_track_alpha.setChecked(True)
        self._chk_track_alpha.setToolTip(
            "Save Alpha Fixer batches to history when enabled."
        )
        self._chk_track_alpha.setAccessibleName("Save Alpha Fixer history")
        self._chk_track_alpha.setAccessibleDescription(self._chk_track_alpha.toolTip())
        hist_gl.addWidget(self._chk_track_alpha, 9, 0)

        self._chk_track_sel_alpha = QCheckBox("Alpha Painter")
        self._chk_track_sel_alpha.setChecked(True)
        self._chk_track_sel_alpha.setToolTip(
            "Save Alpha Painter runs to history when enabled."
        )
        self._chk_track_sel_alpha.setAccessibleName("Save Alpha Painter history")
        self._chk_track_sel_alpha.setAccessibleDescription(
            self._chk_track_sel_alpha.toolTip()
        )
        hist_gl.addWidget(self._chk_track_sel_alpha, 10, 0)

        self._chk_track_gif = QCheckBox("GIF Builder")
        self._chk_track_gif.setChecked(True)
        self._chk_track_gif.setToolTip(
            "Save GIF Builder exports to history when enabled."
        )
        self._chk_track_gif.setAccessibleName("Save GIF Builder history")
        self._chk_track_gif.setAccessibleDescription(self._chk_track_gif.toolTip())
        hist_gl.addWidget(self._chk_track_gif, 8, 1)

        self._chk_track_video = QCheckBox("Video Builder")
        self._chk_track_video.setChecked(True)
        self._chk_track_video.setToolTip(
            "Save Video Builder exports to history when enabled."
        )
        self._chk_track_video.setAccessibleName("Save Video Builder history")
        self._chk_track_video.setAccessibleDescription(self._chk_track_video.toolTip())
        hist_gl.addWidget(self._chk_track_video, 9, 1)

        hist_note = QLabel(
            "ℹ  Existing history entries are not trimmed immediately. Updated limits only apply to new entries, "
            "and turning tracking off does not delete entries already saved."
        )
        hist_note.setWordWrap(True)
        hist_note.setProperty("settingsHint", True)
        hist_note.setAccessibleName("History retention note")
        hist_note.setAccessibleDescription(
            "Explains that history limits only affect new entries and that disabling tracking does not erase saved history."
        )
        hist_gl.addWidget(hist_note, 11, 0, 1, 2)

        gv.addWidget(grp_history)

        # Wrap the general tab contents in a scroll area so checkboxes
        # are always reachable regardless of screen/window size.
        gen_scroll = QScrollArea()
        gen_scroll.setWidget(gen_tab)
        gen_scroll.setWidgetResizable(True)
        gen_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        gen_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tabs.addTab(gen_scroll, "⚙ General")

        # ================================================================
        # ---- Sound tab ----
        # ================================================================
        sound_tab = QWidget()
        sv = QVBoxLayout(sound_tab)
        sv.setContentsMargins(6, 6, 6, 6)
        sv.setSpacing(6)
        sound_intro = QLabel(
            "Sound settings are kept separate from visual theme controls so it is easier to tell "
            "what affects ambience, clicks, and notifications."
        )
        sound_intro.setWordWrap(True)
        sound_intro.setProperty("settingsGuide", True)
        sv.addWidget(sound_intro)
        sv.addWidget(self._grp_sound)
        sv.addStretch(1)
        sound_scroll = QScrollArea()
        sound_scroll.setWidget(sound_tab)
        sound_scroll.setWidgetResizable(True)
        sound_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        sound_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tabs.addTab(sound_scroll, "🔊 Sound")
        effects_scroll = QScrollArea()
        effects_scroll.setWidget(effects_tab)
        effects_scroll.setWidgetResizable(True)
        effects_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        effects_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tabs.addTab(effects_scroll, "✨ Effects")
        tabs.setTabToolTip(0, "Theme presets, palette editing, custom backgrounds, backup/recovery, and reset tools.")
        tabs.setTabToolTip(1, "Layout, scaling, tooltip wording, history controls, and live preview.")
        tabs.setTabToolTip(2, "Sound toggles, profiles, and event volumes.")
        tabs.setTabToolTip(3, "Optional click, background, cursor, and button effects.")

        for grid, rows in ((misc_gl, (0, 1, 2)), (scale_gl, (0, 2, 3, 4, 5)),
                           (hist_gl, (0, 2, 3, 4, 5, 6))):
            for row in rows:
                label = grid.itemAtPosition(row, 0).widget()
                control = grid.itemAtPosition(row, 1).widget()
                label.setBuddy(control)
                name = label.text().strip().rstrip(":")
                if grid is hist_gl:
                    name += " history limit"
                control.setAccessibleName(name)
                control.setAccessibleDescription(control.toolTip())
        for control, name in (
            (self._sound_volume_slider, "Application sound volume (percent)"),
            (self._trail_length_slider, "Mouse trail length (points)"),
            (self._trail_fade_slider, "Mouse trail fade speed"),
            (self._trail_intensity_slider, "Mouse trail intensity (percent)"),
        ):
            control.setAccessibleName(name)
            control.setAccessibleDescription(control.toolTip())

        layout.addWidget(tabs, 1)

        # ---- Dialog button: just "Close" (settings already saved live) ----
        btn_row = QHBoxLayout()
        self._btn_reset = QPushButton("⚠  Reset All Preferences…")
        self._btn_reset.setObjectName("resetBtn")
        self._btn_reset.setToolTip(
            "⚠ Reset all preferences, unlock flags, and history to factory defaults.\n"
            "This clears custom themes and saved history from this install.\n"
            "Export a preferences backup first if you want a recovery copy.\n"
            "This cannot be undone. Restart afterward to fully apply the reset and reload the app."
        )
        self._btn_reset.setAccessibleName("Reset all preferences")
        self._btn_reset.setAccessibleDescription(
            "Resets all preferences, unlock flags, custom themes, and history to factory defaults after you save a preferences backup you want to keep. Restart the app afterward to fully reload the reset state."
        )
        btn_row.addWidget(self._btn_reset)
        self._btn_reset_unlocks = QPushButton("Reset Unlocks & Clicks…")
        self._btn_reset_unlocks.setToolTip(
            "Reset only the unlock flags and click counter to zero.\n"
            "Theme, sound, appearance, and other settings are preserved.\n"
            "Useful for re-testing hidden theme unlocks without losing your setup."
        )
        self._btn_reset_unlocks.setAccessibleName("Reset unlocks and clicks")
        self._btn_reset_unlocks.setAccessibleDescription(
            "Resets unlock flags and click count while preserving the rest of your settings, theme choices, and live preview setup."
        )
        btn_row.addWidget(self._btn_reset_unlocks)
        self._individual_reset_combo = QComboBox()
        self._individual_reset_combo.setAccessibleName("Individual setting to reset")
        self._individual_reset_combo.addItem("UI scale", "ui_scale")
        self._individual_reset_combo.addItem("Tooltip wording", "tooltip")
        self._individual_reset_combo.addItem("Application sounds", "sound")
        self._individual_reset_combo.addItem("Mouse trail", "trail")
        self._individual_reset_combo.addItem("Custom cursor", "cursor")
        self._individual_reset_combo.addItem("Click effects", "click_effects")
        self._individual_reset_combo.addItem("Hold-click effects", "hold_effects")
        self._individual_reset_combo.addItem("Background drip", "background_drip")
        self._individual_reset_combo.addItem("Background flock", "background_flock")
        self._individual_reset_combo.addItem("Background ambient", "background_ambient")
        self._individual_reset_combo.addItem("Background effects", "background_effects")
        self._individual_reset_combo.addItem("Achievement notifications", "notifications")
        self._individual_reset_combo.addItem("Button press animation", "button_animation")
        self._individual_reset_combo.addItem("Banner animation", "banner_animation")
        self._individual_reset_combo.addItem("Custom background", "custom_background")
        self._btn_reset_setting = QPushButton("Reset Selected Setting…")
        self._btn_reset_setting.setAccessibleName("Reset selected setting")
        self._btn_reset_setting.setToolTip("Reset only the selected setting category; other saved preferences remain unchanged.")
        reset_group = QGroupBox("Reset an Individual Setting")
        individual_reset_layout = QVBoxLayout(reset_group)
        self._individual_reset_combo.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._btn_reset_setting.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        individual_reset_layout.addWidget(self._individual_reset_combo)
        individual_reset_layout.addWidget(self._btn_reset_setting)
        gv.addWidget(reset_group)
        btn_row.addStretch(1)
        self._btn_close = QPushButton("Close")
        self._btn_close.setObjectName("accent")
        self._btn_close.setMinimumWidth(100)
        btn_row.addWidget(self._btn_close)
        self._footer_layout = btn_row
        layout.addLayout(btn_row)
        QWidget.setTabOrder(self._theme_search, self._theme_preset_combo)
        QWidget.setTabOrder(self._theme_preset_combo, self._btn_save_theme)
        QWidget.setTabOrder(self._btn_save_theme, self._btn_delete_theme)
        QWidget.setTabOrder(self._btn_delete_theme, self._btn_export_theme)
        QWidget.setTabOrder(self._btn_export_theme, self._btn_import_theme)
        QWidget.setTabOrder(self._custom_bg_check, self._custom_bg_path_edit)
        QWidget.setTabOrder(self._custom_bg_path_edit, self._custom_bg_browse_btn)
        QWidget.setTabOrder(self._custom_bg_browse_btn, self._custom_bg_recent_combo)
        QWidget.setTabOrder(self._btn_reset, self._btn_reset_unlocks)
        QWidget.setTabOrder(self._btn_reset_unlocks, self._btn_close)
        self._footer_update_timer = QTimer(self)
        self._footer_update_timer.setSingleShot(True)
        self._footer_update_timer.timeout.connect(self._refresh_footer_layout)
        self._settings_search_reveal_timer = QTimer(self)
        self._settings_search_reveal_timer.setSingleShot(True)
        self._settings_search_reveal_timer.timeout.connect(self._reveal_settings_search_match)
        QApplication.instance().focusChanged.connect(self._on_settings_focus_changed)

        # Connections
        # Preset combo: debounced live apply (120 ms) so quickly scrolling
        # through themes doesn't apply every intermediate theme and lag the UI
        self._theme_preset_combo.currentTextChanged.connect(
            lambda _: self._theme_debounce.start()
        )
        self._theme_preset_combo.currentIndexChanged.connect(self._update_delete_btn)
        self._theme_search.textChanged.connect(self._on_theme_search_changed)
        self._settings_search.textChanged.connect(self._on_settings_search_changed)
        self._btn_save_theme.clicked.connect(self._save_custom_theme)
        self._btn_delete_theme.clicked.connect(self._delete_custom_theme)
        self._btn_export_theme.clicked.connect(self._export_preferences_backup)
        self._btn_import_theme.clicked.connect(self._import_preferences_backup)
        self._btn_close.clicked.connect(self.accept)
        self._btn_reset.clicked.connect(self._reset_all_settings)
        self._btn_reset_unlocks.clicked.connect(self._reset_unlocks_only)
        self._btn_reset_setting.clicked.connect(self._reset_selected_setting)
        self._master_effects_check.toggled.connect(self._on_master_effects_changed)
        self._effect_combo.currentIndexChanged.connect(self._on_effect_changed_live)
        self._btn_emoji_add.clicked.connect(self._add_emoji)
        self._btn_emoji_clear.clicked.connect(self._clear_emoji)
        # All controls save+emit live
        self._sound_check.toggled.connect(self._on_sound_changed)
        self._use_theme_sound_check.toggled.connect(self._on_use_theme_sound_changed)
        self._use_theme_sound_check.toggled.connect(self._on_use_theme_sound_toggled)
        self._sound_theme_change_chk.toggled.connect(self._on_sound_theme_change_changed)
        self._sound_tab_switch_chk.toggled.connect(self._on_sound_tab_switch_changed)
        self._sound_drag_enter_chk.toggled.connect(self._on_sound_drag_enter_changed)
        self._sound_profile_combo.currentIndexChanged.connect(self._on_sound_profile_changed)
        self._sound_volume_slider.valueChanged.connect(self._on_sound_volume_changed)
        self._trail_check.toggled.connect(self._on_trail_changed)
        self._trail_color_btn.color_changed.connect(self._on_trail_color_changed)
        self._use_theme_trail_check.toggled.connect(self._on_use_theme_trail_changed)
        self._trail_style_combo.currentIndexChanged.connect(self._on_trail_style_changed)
        self._cursor_combo.currentTextChanged.connect(self._on_cursor_changed)
        self._cursor_enable_check.toggled.connect(self._on_cursor_changed)
        self._use_theme_cursor_check.toggled.connect(self._on_cursor_changed)
        self._cursor_anim_check.toggled.connect(self._on_cursor_anim_changed)
        self._font_size_spin.valueChanged.connect(self._on_font_size_changed)
        self._ui_scale_combo.currentTextChanged.connect(self._on_ui_scale_changed)
        self._btn_height_combo.currentTextChanged.connect(self._on_btn_height_changed)
        self._widget_spacing_combo.currentTextChanged.connect(self._on_widget_spacing_changed)
        self._border_radius_combo.currentTextChanged.connect(self._on_border_radius_changed)
        self._panel_padding_combo.currentTextChanged.connect(self._on_panel_padding_changed)
        self._history_max_spin.valueChanged.connect(self._on_history_max_changed)
        self._history_max_conv_spin.valueChanged.connect(
            lambda v: self._settings.set("history_max_entries_converter", v)
        )
        self._history_max_alpha_spin.valueChanged.connect(
            lambda v: self._settings.set("history_max_entries_alpha", v)
        )
        self._history_max_sel_spin.valueChanged.connect(
            lambda v: self._settings.set("history_max_entries_selective_alpha", v)
        )
        self._history_max_gif_spin.valueChanged.connect(
            lambda v: self._settings.set("history_max_entries_gif_builder", v)
        )
        self._history_max_video_spin.valueChanged.connect(
            lambda v: self._settings.set("history_max_entries_video_builder", v)
        )
        self._chk_track_converter.toggled.connect(
            lambda v: self._settings.set("history_track_converter", v)
        )
        self._chk_track_alpha.toggled.connect(
            lambda v: self._settings.set("history_track_alpha", v)
        )
        self._chk_track_sel_alpha.toggled.connect(
            lambda v: self._settings.set("history_track_selective_alpha", v)
        )
        self._chk_track_gif.toggled.connect(
            lambda v: self._settings.set("history_track_gif_builder", v)
        )
        self._chk_track_video.toggled.connect(
            lambda v: self._settings.set("history_track_video_builder", v)
        )
        self._click_effects_theme_check.toggled.connect(self._on_effects_enabled_changed)
        self._use_theme_effect_check.toggled.connect(self._on_use_theme_effect_changed)
        # Hold effects (item 48/49)
        self._hold_effects_check.toggled.connect(self._on_hold_effects_changed)
        self._use_theme_hold_check.toggled.connect(self._on_hold_effects_changed)
        self._hold_key_combo.currentIndexChanged.connect(self._on_hold_effects_changed)
        self._tooltip_mode_combo.currentTextChanged.connect(self._on_tooltip_mode_changed)
        self._tooltip_style_combo.currentTextChanged.connect(self._on_tooltip_style_changed)
        self._animated_banner_check.toggled.connect(self._on_animated_banner_changed)
        self._banner_anim_combo.currentIndexChanged.connect(self._on_banner_anim_style_changed)
        self._banner_use_theme_anim_check.toggled.connect(self._on_banner_use_theme_anim_changed)
        self._show_splash_check.toggled.connect(self._on_show_splash_changed)
        self._button_anim_check.toggled.connect(self._on_button_anim_changed)
        self._button_anim_style_combo.currentIndexChanged.connect(self._on_button_anim_style_changed)
        self._use_theme_button_anim_check.toggled.connect(self._on_use_theme_button_anim_changed)
        self._bg_drip_check.toggled.connect(self._on_bg_drip_changed)
        self._use_theme_drip_check.toggled.connect(self._on_bg_drip_changed)
        self._bg_drip_combo.currentIndexChanged.connect(self._on_bg_drip_changed)
        self._bg_flock_check.toggled.connect(self._on_bg_flock_changed)
        self._use_theme_flock_check.toggled.connect(self._on_bg_flock_changed)
        self._bg_flock_combo.currentIndexChanged.connect(self._on_bg_flock_changed)
        self._bg_ambient_check.toggled.connect(self._on_bg_ambient_changed)
        self._use_theme_ambient_check.toggled.connect(self._on_bg_ambient_changed)
        self._bg_ambient_combo.currentIndexChanged.connect(self._on_bg_ambient_changed)
        self._notif_overlay_check.toggled.connect(self._on_notif_overlay_changed)
        self._use_theme_notif_check.toggled.connect(self._on_notif_overlay_changed)
        self._custom_bg_check.toggled.connect(self._on_custom_bg_changed)
        self._use_theme_bg_check.toggled.connect(self._on_custom_bg_changed)
        self._custom_bg_path_edit.textChanged.connect(self._on_custom_bg_changed)

    # ------------------------------------------------------------------
    # Theme combo helpers
    # ------------------------------------------------------------------

    def _on_theme_search_changed(self, text: str) -> None:
        """Filter the theme combo to show only themes matching *text*."""
        self._flush_pending_preferences()
        self._rebuild_theme_combo(filter_text=text)

    def _setting_widget_text(self, widget: QWidget) -> str:
        """Collect readable text for settings search, without changing tooltip source."""
        parts = []
        try:
            parts.append(widget.text())
        except AttributeError:
            pass
        if isinstance(widget, QGroupBox):
            parts.append(widget.title())
        try:
            parts.append(widget.accessibleName())
            parts.append(widget.accessibleDescription())
            parts.append(widget.toolTip())
        except AttributeError:
            pass
        if isinstance(widget, QComboBox):
            parts.extend(str(widget.itemText(i)) for i in range(widget.count()))
            parts.extend(str(widget.itemData(i)) for i in range(widget.count()))
        return " ".join(str(part) for part in parts if part)

    def _settings_search_wrapper(self, group: QGroupBox) -> QWidget | None:
        wrappers = getattr(self, "_settings_search_wrappers", None)
        if wrappers is None:
            wrappers = self._settings_search_wrappers = {}
        if group in wrappers:
            return wrappers[group]

        target = group
        parent = group.parentWidget()
        if parent is not None and isinstance(parent.parentWidget(), QScrollArea):
            scroll = parent.parentWidget()
            if scroll.widget() is group:
                target = scroll
                parent = scroll.parentWidget()
        layout = parent.layout() if parent is not None else None
        if layout is None:
            return None

        hidden = target.isHidden()
        wrapper = QWidget(parent)
        wrapper.setProperty("customBgTransparent", True)
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 0, 0, 0)
        wrapper_layout.setSpacing(0)
        item = layout.replaceWidget(target, wrapper)
        if item is None:
            wrapper.deleteLater()
            return None
        wrapper_layout.addWidget(target)
        target.setVisible(not hidden)
        wrappers[group] = wrapper
        return wrapper

    def _on_settings_search_changed(self, text: str) -> None:
        """Filter categorized settings and reveal the first matching page."""
        needle = text.casefold().strip()
        first_match = -1
        first_wrapper = None
        match_count = 0
        self._settings_search_reveal_timer.stop()
        for tab_index in range(self._settings_tabs.count()):
            tab = self._settings_tabs.widget(tab_index)
            tab_match = False
            groups = tab.findChildren(QGroupBox)
            for group in groups:
                wrapper = (self._settings_search_wrapper(group) if needle else
                           getattr(self, "_settings_search_wrappers", {}).get(group))
                if wrapper is None:
                    continue
                if not needle:
                    wrapper.setVisible(True)
                    continue
                if group.isHidden():
                    wrapper.setVisible(False)
                    continue
                haystack = self._setting_widget_text(group)
                for child in group.findChildren(QWidget):
                    haystack += " " + self._setting_widget_text(child)
                matched = needle in haystack.casefold()
                wrapper.setVisible(matched)
                if matched:
                    tab_match = True
                    match_count += 1
                    if first_match < 0 and first_wrapper is None:
                        first_wrapper = wrapper
            if tab_match and first_match < 0:
                first_match = tab_index
        if needle and first_match >= 0:
            self._settings_tabs.setCurrentIndex(first_match)
            self._settings_search_status.setText(
                f"{match_count} match{'es' if match_count != 1 else ''}"
            )
            if first_wrapper is not None:
                self._settings_search_reveal_target = (first_match, first_wrapper)
                self._settings_search_reveal_timer.start(0)
        elif needle:
            self._settings_search_status.setText("No matches")
        else:
            self._settings_search_status.setText("")

    def _reveal_settings_search_match(self) -> None:
        index, wrapper = self._settings_search_reveal_target
        if self._settings_tabs.currentIndex() != index or not wrapper.isVisible():
            return
        scroll = self._settings_tabs.widget(index)
        point = wrapper.mapTo(scroll.widget(), QPoint(0, 0))
        scroll.ensureVisible(point.x(), point.y(), 0, 0)

    def _apply_master_effects_state(self, disabled: bool) -> None:
        """Suppress visual effect controls without clearing their saved values."""
        effect_controls = (
            getattr(self, "_click_effects_theme_check", None),
            getattr(self, "_hold_effects_check", None),
            getattr(self, "_bg_drip_check", None),
            getattr(self, "_bg_flock_check", None),
            getattr(self, "_bg_ambient_check", None),
            getattr(self, "_cursor_enable_check", None),
            getattr(self, "_cursor_anim_check", None),
            getattr(self, "_trail_check", None),
            getattr(self, "_button_anim_check", None),
            getattr(self, "_animated_banner_check", None),
            getattr(self, "_notif_overlay_check", None),
            getattr(self, "_custom_bg_check", None),
            getattr(self, "_click_effect_sub", None),
            getattr(self, "_hold_effect_sub", None),
            getattr(self, "_bg_drip_sub", None),
            getattr(self, "_bg_flock_sub", None),
            getattr(self, "_bg_ambient_sub", None),
        )
        for control in effect_controls:
            if control is not None:
                control.setEnabled(not disabled)
        for mode, _enabled, _themed in getattr(self, "_effect_modes", ()):
            mode.setEnabled(not disabled)

    def _setup_effect_modes(self) -> None:
        """Present theme-aware preferences as independent three-state controls."""
        self._effect_modes = []
        self._mode_tooltip_keys = {}
        for attr, label, enabled, themed, tip_key, next_control in (
            ("_click_effect_mode", "Click effect", self._click_effects_theme_check,
             self._use_theme_effect_check, "settings_click_effect_mode", self._effect_combo),
            ("_hold_effect_mode", "Hold-click effect", self._hold_effects_check,
             self._use_theme_hold_check, "settings_hold_effect_mode", self._hold_key_combo),
            ("_drip_effect_mode", "Background drip", self._bg_drip_check,
             self._use_theme_drip_check, "settings_drip_effect_mode", self._bg_drip_combo),
            ("_flock_effect_mode", "Background flock", self._bg_flock_check,
             self._use_theme_flock_check, "settings_flock_effect_mode", self._bg_flock_combo),
            ("_ambient_effect_mode", "Background ambient", self._bg_ambient_check,
             self._use_theme_ambient_check, "settings_ambient_effect_mode", self._bg_ambient_combo),
            ("_notification_mode", "Notifications", self._notif_overlay_check,
             self._use_theme_notif_check, "settings_notification_mode", None),
            ("_trail_mode", "Mouse trail", self._trail_check, self._use_theme_trail_check,
             "settings_trail_mode", self._trail_color_btn),
            ("_cursor_mode", "Cursor", self._cursor_enable_check, self._use_theme_cursor_check,
             "settings_cursor_mode", self._cursor_combo),
            ("_sound_mode", "Sound", self._sound_check, self._use_theme_sound_check,
             "settings_sound_mode", self._sound_profile_combo),
            ("_button_anim_mode", "Button animation", self._button_anim_check,
             self._use_theme_button_anim_check, "settings_button_animation_mode",
             self._button_anim_style_combo),
            ("_banner_anim_mode", "Banner animation", self._animated_banner_check,
             self._banner_use_theme_anim_check, "settings_banner_animation_mode",
             self._banner_anim_combo),
            ("_background_mode", "Background", self._custom_bg_check,
             self._use_theme_bg_check, "settings_background_mode", self._custom_bg_path_edit),
        ):
            row = QWidget()
            row.setProperty("customBgTransparent", True)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            caption = QLabel(f"{label} mode:")
            mode = QComboBox()
            mode.setAccessibleName(f"{label} mode")
            mode.setToolTip(
                f"Off disables {label.lower()}; Use Theme follows the active theme; "
                "Custom keeps your saved choices. Changes preview live."
            )
            mode.setAccessibleDescription(mode.toolTip())
            for text, value in (("Off", "off"), ("Use Theme", "theme"), ("Custom", "custom")):
                mode.addItem(text, value)
            caption.setBuddy(mode)
            layout.addWidget(caption)
            layout.addWidget(mode, 1)
            enabled.parentWidget().layout().replaceWidget(enabled, row)
            if next_control is not None:
                QWidget.setTabOrder(mode, next_control)
            enabled.hide()
            themed.hide()
            setattr(self, attr, mode)
            self._effect_modes.append((mode, enabled, themed))
            self._mode_tooltip_keys[attr] = tip_key

            def sync_mode(_checked=False, *, mode=mode, enabled=enabled, themed=themed):
                value = "off" if not enabled.isChecked() else (
                    "theme" if themed.isChecked() else "custom")
                with QSignalBlocker(mode):
                    mode.setCurrentIndex(mode.findData(value))

            def change_mode(_index, *, mode=mode, enabled=enabled, themed=themed):
                value = mode.currentData()
                # The legacy controls each emit settings_changed. Publish only
                # after both preferences have reached the selected mode.
                with QSignalBlocker(self):
                    if value == "off":
                        enabled.setChecked(False)
                    else:
                        themed.setChecked(value == "theme")
                        enabled.setChecked(True)
                self.settings_changed.emit()

            enabled.toggled.connect(sync_mode)
            themed.toggled.connect(sync_mode)
            mode.currentIndexChanged.connect(change_mode)

        sound_focus_order = (
            self._sound_mode,
            self._sound_profile_combo,
            self._click_sound_path_edit,
            self._click_sound_browse_btn,
            self._click_sound_clear_btn,
            self._sound_volume_slider,
            self._sound_theme_change_chk,
            self._sound_tab_switch_chk,
            self._sound_drag_enter_chk,
            self._btn_mute_all_events,
            self._btn_reset,
            self._btn_reset_unlocks,
            self._btn_close,
        )
        for current, following in zip(sound_focus_order, sound_focus_order[1:]):
            QWidget.setTabOrder(current, following)

    def _sync_effect_modes(self) -> None:
        for mode, enabled, themed in self._effect_modes:
            value = "off" if not enabled.isChecked() else (
                "theme" if themed.isChecked() else "custom")
            with QSignalBlocker(mode):
                mode.setCurrentIndex(mode.findData(value))

    def _on_master_effects_changed(self, checked: bool) -> None:
        self._settings.set("effects_disabled", bool(checked))
        self._apply_master_effects_state(bool(checked))
        self._update_custom_bg_state()
        self.settings_changed.emit()

    def _reset_selected_setting(self) -> None:
        setting_id = self._individual_reset_combo.currentData()
        label = self._individual_reset_combo.currentText()
        reply = QMessageBox.question(
            self,
            f"Reset {label}?",
            f"Reset only '{label}' to its factory default.\n\n"
            "All other saved preferences will remain unchanged.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._reset_setting(setting_id)
            QMessageBox.information(
                self, "Setting Reset",
                f"{label} reset to its factory default.",
            )

    def _reset_setting(self, setting_id: str) -> None:
        """Reset one setting category and reload controls while preserving unrelated values."""
        self._flush_pending_preferences()
        category_defaults = {
            "ui_scale": {"ui_scale": "Normal"},
            "tooltip": {"tooltip_mode": "No Filter 🤬"},
            "sound": {"sound_enabled": False, "sound_volume": 50, "click_sound_path": "",
                      "use_theme_sound": False, "sound_manual_profile": "soft",
                      "sound_theme_change": False, "sound_tab_switch": False, "sound_drag_enter": False},
            "trail": {"trail_enabled": False, "trail_color": "#e94560", "trail_style": "dots",
                      "use_theme_trail": False, "trail_length": 50, "trail_fade_speed": 5, "trail_intensity": 100},
            "cursor": {"cursor_enabled": False, "cursor": "Default", "use_theme_cursor": False,
                       "cursor_anim_enabled": True},
            "click_effects": {"click_effects_enabled": False, "use_theme_effect": False,
                              "last_effect_key_pref": "default", "click_effect_manual_independent": True},
            "hold_effects": {"hold_effects_enabled": False, "hold_effects_key": "bubble",
                             "use_theme_hold_effects": False},
            "background_drip": {"bg_drip_enabled": False, "bg_drip_type": "blood", "use_theme_drip": False},
            "background_flock": {"bg_flock_enabled": False, "bg_flock_style": "bats", "use_theme_flock": False},
            "background_ambient": {"bg_ambient_enabled": False, "bg_ambient_type": "none", "use_theme_ambient": False},
            "background_effects": {"bg_drip_enabled": False, "bg_drip_type": "blood", "use_theme_drip": False,
                                   "bg_flock_enabled": False, "bg_flock_style": "bats", "use_theme_flock": False,
                                   "bg_ambient_enabled": False, "bg_ambient_type": "none", "use_theme_ambient": False},
            "notifications": {"notif_overlay_enabled": True, "use_theme_notif": True},
            "button_animation": {"button_anim_enabled": False, "button_anim_style": "press",
                                 "use_theme_button_anim": True},
            "banner_animation": {"animated_banner_enabled": False, "banner_anim_style": "spin",
                                 "banner_use_theme_anim": True},
            "custom_background": {"custom_bg_enabled": False, "use_theme_bg": False, "custom_bg_path": ""},
        }
        for key, value in category_defaults.get(setting_id, {}).items():
            self._settings.set(key, value)
        if setting_id == "tooltip":
            self._notify_tooltip_mode_change()
        self._settings.sync()
        self._load_values()
        self.settings_changed.emit()

    def eventFilter(self, watched, event):
        if (watched is self._theme_search and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            if self._theme_preset_combo.isEnabled():
                self._theme_preset_combo.setFocus()
            return True
        if watched is getattr(self, "_custom_bg_group", None) and event.type() in (
            QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop,
        ):
            mime = event.mimeData()
            if mime.hasUrls() and any(url.isLocalFile() for url in mime.urls()):
                if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                    event.acceptProposedAction()
                else:
                    for url in mime.urls():
                        if url.isLocalFile():
                            self._custom_bg_check.setChecked(True)
                            self._use_theme_bg_check.setChecked(False)
                            self._custom_bg_path_edit.setText(url.toLocalFile())
                            event.acceptProposedAction()
                            return True
            return False
        return super().eventFilter(watched, event)

    def _active_theme_combo_index(self) -> int:
        if self._active_theme_selection is None:
            return self._theme_preset_combo.findText("— Custom (unsaved) —")
        for index in range(self._theme_preset_combo.count()):
            if self._theme_preset_combo.itemData(index) == self._active_theme_selection:
                return index
        return -1

    def _current_filter_text(self) -> str:
        """Return the current theme search filter text."""
        return self._theme_search.text()

    def _rebuild_theme_combo(self, select: str = "", filter_text: str = ""):
        blocker = QSignalBlocker(self._theme_preset_combo)
        self._theme_preset_combo.clear()
        needle = filter_text.casefold().strip()

        def _matches(name: str) -> bool:
            return not needle or needle in name.casefold()

        def _set_tip(idx: int, name: str) -> None:
            """Set a tooltip on a just-added combo item using THEME_DESCRIPTIONS."""
            desc = THEME_DESCRIPTIONS.get(name, "")
            if desc:
                self._theme_preset_combo.setItemData(
                    idx, desc, Qt.ItemDataRole.ToolTipRole
                )

        for name in PRESET_THEMES:
            if _matches(name):
                idx = self._theme_preset_combo.count()
                self._theme_preset_combo.addItem(name, ("preset", name))
                _set_tip(idx, name)
        # Show hidden themes that have been unlocked
        for name, t in HIDDEN_THEMES.items():
            unlock_key = f"unlock_{t.get('_unlock', '')}"
            if self._settings.get(unlock_key, False) and _matches(name):
                idx = self._theme_preset_combo.count()
                self._theme_preset_combo.addItem(f"🔓 {name}", ("hidden", name))
                _set_tip(idx, name)
        current_hidden = self._theme.get("name", "")
        if (
            current_hidden in HIDDEN_THEMES
            and not self._settings.get(f"unlock_{HIDDEN_THEMES[current_hidden].get('_unlock', '')}", False)
            and _matches(current_hidden)
        ):
            idx = self._theme_preset_combo.count()
            self._theme_preset_combo.addItem(f"🔒 {current_hidden}", ("hidden", current_hidden))
            _set_tip(idx, current_hidden)
        saved = self._settings.get_saved_themes()
        filtered_saved = [n for n in sorted(saved) if _matches(n)]
        if filtered_saved:
            self._theme_preset_combo.insertSeparator(self._theme_preset_combo.count())
            for name in filtered_saved:
                self._theme_preset_combo.addItem(f"★ {name}", ("saved", name))
        if not needle:
            self._theme_preset_combo.addItem("— Custom (unsaved) —")
        idx = self._theme_preset_combo.findText(select) if select else -1
        if idx < 0:
            idx = self._active_theme_combo_index()
        self._theme_preset_combo.setCurrentIndex(idx)
        has_results = self._theme_preset_combo.count() > 0
        self._theme_preset_combo.setEnabled(has_results)
        self._theme_preset_combo.setPlaceholderText(
            "Active theme is filtered out" if has_results else "No matching themes — clear the filter"
        )
        del blocker
        self._update_delete_btn()

    def _update_delete_btn(self):
        if not hasattr(self, "_btn_delete_theme"):
            return
        selection = self._theme_preset_combo.currentData()
        is_user = bool(selection and selection[0] == "saved"
                       and selection[1] in self._settings.get_saved_themes())
        self._btn_delete_theme.setEnabled(is_user)

    # ------------------------------------------------------------------
    # Load persisted values into controls
    # ------------------------------------------------------------------

    def _load_values(self):
        """Populate all controls from persisted settings WITHOUT firing live-update signals."""
        t = self._theme
        # Block signals for all controls so loading initial values doesn't
        # trigger save-and-emit loops.
        controls = [
            self._theme_preset_combo, self._effect_combo, self._sound_check, self._master_effects_check,
            self._use_theme_sound_check, self._trail_check,
            self._trail_color_btn, self._trail_style_combo, self._use_theme_trail_check,
            self._cursor_enable_check, self._cursor_combo, self._use_theme_cursor_check,
            self._cursor_anim_check, self._font_size_spin,
            self._ui_scale_combo, self._history_max_spin, self._click_sound_path_edit,
            self._click_effects_theme_check,
            self._use_theme_effect_check, self._tooltip_mode_combo, self._tooltip_style_combo,
            self._animated_banner_check, self._banner_anim_combo,
            self._banner_use_theme_anim_check, self._show_splash_check,
            self._button_anim_check, self._button_anim_style_combo,
            self._use_theme_button_anim_check,
            self._sound_theme_change_chk, self._sound_tab_switch_chk,
            self._sound_drag_enter_chk,
            # Sliders must also be signal-blocked during load; their valueChanged
            # is connected to _on_trail_*_changed which emits settings_changed.
            self._trail_length_slider, self._trail_fade_slider, self._trail_intensity_slider,
            self._sound_volume_slider,
            # Background effects controls – their handlers write to QSettings and
            # emit settings_changed, so they must be blocked during initial load.
            self._bg_drip_check, self._use_theme_drip_check, self._bg_drip_combo,
            self._bg_flock_check, self._use_theme_flock_check, self._bg_flock_combo,
            self._bg_ambient_check, self._use_theme_ambient_check, self._bg_ambient_combo,
            self._notif_overlay_check, self._use_theme_notif_check,
            self._custom_bg_check, self._use_theme_bg_check, self._custom_bg_path_edit,
            # Sound profile combo also saves settings on currentIndexChanged.
            self._sound_profile_combo,
            self._hold_effects_check, self._use_theme_hold_check, self._hold_key_combo,
            # UI density combos
            self._btn_height_combo, self._widget_spacing_combo,
            self._border_radius_combo, self._panel_padding_combo,
            self._history_max_conv_spin, self._history_max_alpha_spin,
            self._history_max_sel_spin, self._history_max_gif_spin,
            self._history_max_video_spin, self._chk_track_converter,
            self._chk_track_alpha, self._chk_track_sel_alpha,
            self._chk_track_gif, self._chk_track_video,
        ]
        for c in controls:
            c.blockSignals(True)

        for key, btn in self._color_buttons.items():
            btn.set_color(t.get(key, "#888888"))

        self._theme_preset_combo.setCurrentIndex(self._active_theme_combo_index())
        self._update_delete_btn()

        self._set_effect_combo(resolve_click_effect(self._settings, t))
        self._update_emoji_display()

        self._sound_check.setChecked(self._settings.get("sound_enabled", False))
        use_theme_sound = self._settings.get("use_theme_sound", False)
        self._use_theme_sound_check.setChecked(use_theme_sound)
        sound_enabled = self._settings.get("sound_enabled", False)
        # Show/hide sub-controls based on enable state (item 68)
        self._sound_sub_widget.setVisible(sound_enabled)
        vol = int(self._settings.get("sound_volume", 50))
        self._sound_volume_slider.setValue(max(0, min(100, vol)))
        self._sound_volume_lbl.setText(f"{self._sound_volume_slider.value()}%")
        # Load sound profile combo
        saved_profile = str(self._settings.get("sound_manual_profile", "soft"))
        _profile_idx = self._sound_profile_combo.findData(saved_profile)
        if _profile_idx >= 0:
            self._sound_profile_combo.setCurrentIndex(_profile_idx)
        # Item 1: combo stays visible in both modes; just toggle enabled state.
        if use_theme_sound:
            self._update_sound_theme_info()
            self._sound_profile_combo.setEnabled(False)
        else:
            self._sound_theme_info_lbl.setVisible(False)
            self._sound_profile_combo.setEnabled(True)
        # Load custom click sound path (item 3/52)
        self._click_sound_path_edit.setText(
            str(self._settings.get("click_sound_path", ""))
        )
        # Load sound event toggles
        self._sound_theme_change_chk.setChecked(
            bool(self._settings.get("sound_theme_change", False))
        )
        self._sound_tab_switch_chk.setChecked(
            bool(self._settings.get("sound_tab_switch", False))
        )
        self._sound_drag_enter_chk.setChecked(
            bool(self._settings.get("sound_drag_enter", False))
        )
        trail_enabled = self._settings.get("trail_enabled", False)
        self._trail_check.setChecked(trail_enabled)
        self._trail_color_btn.set_color(self._settings.get("trail_color", "#e94560"))
        use_theme_trail = self._settings.get("use_theme_trail", False)
        self._use_theme_trail_check.setChecked(use_theme_trail)
        self._trail_sub.setVisible(trail_enabled)
        # Item 1: keep trail controls visible but disabled when "Use theme" is on.
        self._trail_manual_widget.setVisible(True)
        self._trail_style_combo.setEnabled(trail_enabled and not use_theme_trail)
        self._trail_color_btn.setEnabled(trail_enabled and not use_theme_trail)
        self._trail_theme_info_lbl.setVisible(use_theme_trail)
        if use_theme_trail:
            self._update_trail_theme_info()
        # Load persisted trail style into combo (or theme trail if use-theme is on)
        _TRAIL_STYLE_MAP = {
            "dots": 0, "ribbon": 1, "noodle": 2, "comet": 3,
            "fairy": 4, "wave": 5, "sparkle": 6, "rainbow": 7,
            "distortion": 8, "fire": 9, "lightning": 10,
            "plasma": 11, "sakura": 12, "smoke": 13,
        }
        if use_theme_trail:
            theme_trail = self._settings.get_theme().get("_trail", "dots")
            self._trail_style_combo.setCurrentIndex(_TRAIL_STYLE_MAP.get(theme_trail, 0))
        else:
            saved_style = self._settings.get("trail_style", "dots")
            self._trail_style_combo.setCurrentIndex(_TRAIL_STYLE_MAP.get(saved_style, 0))
        # Load trail sliders
        saved_length = int(self._settings.get("trail_length", _TRAIL_LENGTH_DEFAULT))
        self._trail_length_slider.setValue(max(_TRAIL_LENGTH_MIN, min(_TRAIL_LENGTH_MAX, saved_length)))
        self._trail_length_val_lbl.setText(str(self._trail_length_slider.value()))
        saved_fade = int(self._settings.get("trail_fade_speed", _TRAIL_FADE_DEFAULT))
        self._trail_fade_slider.setValue(max(_TRAIL_FADE_MIN, min(_TRAIL_FADE_MAX, saved_fade)))
        self._trail_fade_val_lbl.setText(str(self._trail_fade_slider.value()))
        saved_intensity = int(self._settings.get("trail_intensity", _TRAIL_INTENSITY_DEFAULT))
        self._trail_intensity_slider.setValue(max(_TRAIL_INTENSITY_MIN, min(_TRAIL_INTENSITY_MAX, saved_intensity)))
        self._trail_intensity_val_lbl.setText(f"{self._trail_intensity_slider.value()}%")
        cursor_enabled = self._settings.get("cursor_enabled", False)
        self._cursor_enable_check.setChecked(cursor_enabled)
        self._cursor_sub.setVisible(cursor_enabled)
        cursor_val = self._settings.get("cursor", "Default")
        self._set_cursor_combo(cursor_val)
        use_theme_cur = self._settings.get("use_theme_cursor", False)
        self._use_theme_cursor_check.setChecked(use_theme_cur)
        # item 1/4: keep manual widget visible — just disable combo when use-theme is on
        self._cursor_manual_widget.setVisible(True)
        self._cursor_combo.setEnabled(cursor_enabled and not use_theme_cur)
        self._cursor_theme_info_lbl.setVisible(use_theme_cur)
        if use_theme_cur:
            self._update_cursor_theme_info()
        self._cursor_anim_check.setChecked(bool(self._settings.get("cursor_anim_enabled", True)))
        self._font_size_spin.setValue(self._settings.get("font_size", 10))
        # UI Scale
        scale_val = self._settings.get("ui_scale", "Normal")
        _scale_map = {key: idx for idx, (key, _label, _factor, _tip) in enumerate(get_ui_scale_presets())}
        self._ui_scale_combo.setCurrentIndex(_scale_map.get(scale_val, _scale_map.get("Normal", 0)))
        # Button height
        btn_h_val = self._settings.get("btn_height", "Normal")
        _btn_h_map = {"Compact": 0, "Normal": 1, "Comfortable": 2}
        self._btn_height_combo.setCurrentIndex(_btn_h_map.get(btn_h_val, 1))
        # Widget spacing
        ws_val = self._settings.get("widget_spacing", "Normal")
        _ws_map = {"Tight": 0, "Normal": 1, "Relaxed": 2}
        self._widget_spacing_combo.setCurrentIndex(_ws_map.get(ws_val, 1))
        # Border radius (item 7)
        br_val = self._settings.get("border_radius", "Normal")
        _br_map = {"None": 0, "Subtle": 1, "Normal": 2, "Rounded": 3, "Pill": 4}
        self._border_radius_combo.setCurrentIndex(_br_map.get(br_val, 2))
        # Panel padding (item 7)
        pp_val = self._settings.get("panel_padding", "Normal")
        _pp_map = {"Minimal": 0, "Normal": 1, "Spacious": 2}
        self._panel_padding_combo.setCurrentIndex(_pp_map.get(pp_val, 1))
        self._update_scale_preview()
        # History max entries
        self._history_max_spin.setValue(self._settings.get("history_max_entries", 50))
        self._history_max_conv_spin.setValue(
            int(self._settings.get("history_max_entries_converter", 0))
        )
        self._history_max_alpha_spin.setValue(
            int(self._settings.get("history_max_entries_alpha", 0))
        )
        self._history_max_sel_spin.setValue(
            int(self._settings.get("history_max_entries_selective_alpha", 0))
        )
        self._history_max_gif_spin.setValue(
            int(self._settings.get("history_max_entries_gif_builder", 0))
        )
        self._history_max_video_spin.setValue(
            int(self._settings.get("history_max_entries_video_builder", 0))
        )
        self._chk_track_converter.setChecked(
            bool(self._settings.get("history_track_converter", True))
        )
        self._chk_track_alpha.setChecked(
            bool(self._settings.get("history_track_alpha", True))
        )
        self._chk_track_sel_alpha.setChecked(
            bool(self._settings.get("history_track_selective_alpha", True))
        )
        self._chk_track_gif.setChecked(
            bool(self._settings.get("history_track_gif_builder", True))
        )
        self._chk_track_video.setChecked(
            bool(self._settings.get("history_track_video_builder", True))
        )
        # Sync Theme-tab on/off + use-theme checkboxes with persisted values
        effects_disabled = bool(self._settings.get("effects_disabled", False))
        self._master_effects_check.setChecked(effects_disabled)
        self._apply_master_effects_state(effects_disabled)
        click_effects_enabled = self._settings.get("click_effects_enabled", False)
        self._click_effects_theme_check.setChecked(click_effects_enabled)
        use_theme_effect = self._settings.get("use_theme_effect", False)
        self._use_theme_effect_check.setChecked(use_theme_effect)
        self._click_effect_sub.setVisible(click_effects_enabled)
        # Item 1: keep the combo visible but disabled when "Use theme" is on.
        self._effect_inner_widget.setVisible(True)
        self._effect_combo.setEnabled(click_effects_enabled and not use_theme_effect)
        self._effect_theme_info_lbl.setVisible(use_theme_effect)
        if use_theme_effect:
            self._update_effect_theme_info()
        # Hold effects (item 48/49)
        hold_enabled = self._settings.get("hold_effects_enabled", False)
        self._hold_effects_check.setChecked(hold_enabled)
        use_theme_hold = self._settings.get("use_theme_hold_effects", False)
        self._use_theme_hold_check.setChecked(use_theme_hold)
        self._hold_effect_sub.setVisible(hold_enabled)
        # Item 1: keep hold-key combo visible but disabled when "Use theme" is on.
        self._hold_inner_widget.setVisible(True)
        self._hold_key_combo.setEnabled(hold_enabled and not use_theme_hold)
        hold_key_val = self._settings.get("hold_effects_key", "bubble")
        hold_key_idx = self._hold_key_combo.findData(hold_key_val)
        self._hold_key_combo.setCurrentIndex(max(hold_key_idx, 0))
        mode_val = normalize_tooltip_mode(self._settings.get("tooltip_mode"))
        idx_m = self._tooltip_mode_combo.findText(mode_val)
        self._tooltip_mode_combo.setCurrentIndex(max(idx_m, 0))
        style_val = self._settings.get("tooltip_style", "Auto (follow theme)")
        idx_s = self._tooltip_style_combo.findText(style_val)
        self._tooltip_style_combo.setCurrentIndex(max(idx_s, 0))
        banner_enabled = self._settings.get("animated_banner_enabled", False)
        self._animated_banner_check.setChecked(banner_enabled)
        # Load banner animation style combo (show theme anim if "use theme" is on)
        _BANNER_ANIM_IDX_MAP = {
            "spin": 0, "bounce": 1, "shake": 2, "pendulum": 3,
            "pulse": 4, "float": 5, "flip": 6, "orbit": 7, "glitch": 8, "drip": 9, "flock": 1,
        }
        banner_use_theme = self._settings.get("banner_use_theme_anim", True)
        if banner_use_theme:
            theme_anim = self._settings.get_theme().get("_banner_anim", "spin")
            self._banner_anim_combo.setCurrentIndex(_BANNER_ANIM_IDX_MAP.get(theme_anim, 0))
        else:
            saved_banner_anim = self._settings.get("banner_anim_style", "spin")
            self._banner_anim_combo.setCurrentIndex(
                _BANNER_ANIM_IDX_MAP.get(saved_banner_anim, 0)
            )
        self._banner_use_theme_anim_check.setChecked(banner_use_theme)
        self._banner_anim_sub.setVisible(banner_enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._banner_manual_widget.setVisible(True)
        self._banner_anim_combo.setEnabled(banner_enabled and not banner_use_theme)
        self._banner_theme_info_lbl.setVisible(banner_use_theme)
        if banner_use_theme and banner_enabled:
            self._update_banner_theme_info()
        self._show_splash_check.setChecked(
            self._settings.get("show_splash_screen", False)
        )
        # Load button animation settings
        btn_anim_enabled = self._settings.get("button_anim_enabled")
        self._button_anim_check.setChecked(btn_anim_enabled)
        use_theme_btn_anim = self._settings.get("use_theme_button_anim", True)
        self._use_theme_button_anim_check.setChecked(use_theme_btn_anim)
        _BUTTON_ANIM_IDX_MAP = {
            "press": 0, "fall": 1, "bounce": 2, "shake": 3, "shatter": 4,
            "vanish": 5, "explode": 6, "bite": 7, "abduct": 8,
        }
        if use_theme_btn_anim:
            theme_btn_anim = self._settings.get_theme().get("_button_anim", "press")
            self._button_anim_style_combo.setCurrentIndex(
                _BUTTON_ANIM_IDX_MAP.get(theme_btn_anim, 0)
            )
        else:
            saved_btn_anim = self._settings.get("button_anim_style", "press")
            self._button_anim_style_combo.setCurrentIndex(
                _BUTTON_ANIM_IDX_MAP.get(saved_btn_anim, 0)
            )
        self._btn_anim_sub.setVisible(btn_anim_enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._btn_anim_style_widget.setVisible(True)
        self._button_anim_style_combo.setEnabled(btn_anim_enabled and not use_theme_btn_anim)
        self._btn_anim_theme_info_lbl.setVisible(use_theme_btn_anim)
        if use_theme_btn_anim and btn_anim_enabled:
            self._update_btn_anim_theme_info()

        # Load background drip settings
        bg_drip_enabled = self._settings.get("bg_drip_enabled", False)
        self._bg_drip_check.setChecked(bg_drip_enabled)
        use_theme_drip = self._settings.get("use_theme_drip", False)
        self._use_theme_drip_check.setChecked(use_theme_drip)
        # item 1/4: combo stays visible — disabled + shows themed value when use-theme is on
        if use_theme_drip:
            eff = self._settings.get_theme().get("_effect", "default")
            theme_name = self._settings.get_theme().get("name", "")
            if eff in ("gore", "shark"):
                theme_drip = "blood"
                drip_label = f"🩸 Auto-set by '{theme_name}' theme  →  Blood Drip"
            elif eff in ("ocean", "ripple", "mermaid"):
                theme_drip = "water"
                drip_label = f"💧 Auto-set by '{theme_name}' theme  →  Water Drip"
            else:
                theme_drip = None
                drip_label = f"🚫 '{theme_name}' theme has no drip effect"
            self._bg_drip_theme_lbl.setText(drip_label)
            self._bg_drip_theme_lbl.setVisible(True)
            if theme_drip:
                for i in range(self._bg_drip_combo.count()):
                    if self._bg_drip_combo.itemData(i) == theme_drip:
                        self._bg_drip_combo.setCurrentIndex(i)
                        break
        else:
            manual_drip = self._settings.get("bg_drip_type", "blood")
            self._bg_drip_theme_lbl.setVisible(False)
            for i in range(self._bg_drip_combo.count()):
                if self._bg_drip_combo.itemData(i) == manual_drip:
                    self._bg_drip_combo.setCurrentIndex(i)
                    break
        self._bg_drip_sub.setVisible(bg_drip_enabled)
        self._bg_drip_combo.setEnabled(bg_drip_enabled and not use_theme_drip)

        # Load background flock settings
        bg_flock_enabled = self._settings.get("bg_flock_enabled", False)
        self._bg_flock_check.setChecked(bg_flock_enabled)
        use_theme_flock = self._settings.get("use_theme_flock", False)
        self._use_theme_flock_check.setChecked(use_theme_flock)
        bg_flock_style = self._settings.get("bg_flock_style", "bats")
        for i in range(self._bg_flock_combo.count()):
            if self._bg_flock_combo.itemData(i) == bg_flock_style:
                self._bg_flock_combo.setCurrentIndex(i)
                break
        self._bg_flock_sub.setVisible(bg_flock_enabled)
        # item 1/4: inner widget stays visible — disable combo when use-theme is on
        self._bg_flock_theme_lbl.setVisible(use_theme_flock)
        self._bg_flock_inner_widget.setVisible(True)
        self._bg_flock_combo.setEnabled(bg_flock_enabled and not use_theme_flock)
        if use_theme_flock:
            # Initialise info label text from the current theme
            _FLOCK_LABELS = {
                "bats": "🦇 Bats", "fairies": "🧚 Fairies", "fish": "🐟 Fish",
                "butterflies": "🦋 Butterflies", "birds": "🐦 Birds",
                "stars": "⭐ Stars", "petals": "🌸 Petals", "sharks": "🦈 Sharks",
            }
            _th = self._settings.get_theme()
            _tf = _th.get("_flock")
            if _tf:
                self._bg_flock_theme_lbl.setText(
                    f"Using theme flock: {_FLOCK_LABELS.get(_tf, _tf)}  "
                    f"(set by '{_th.get('name', '')}' theme)"
                )
            else:
                self._bg_flock_theme_lbl.setText(
                    f"🚫  '{_th.get('name', '')}' theme has no flock"
                )

        # Load background ambient settings
        bg_ambient_enabled = self._settings.get("bg_ambient_enabled", False)
        self._bg_ambient_check.setChecked(bg_ambient_enabled)
        bg_ambient_type = self._settings.get("bg_ambient_type", "none")
        for i in range(self._bg_ambient_combo.count()):
            if self._bg_ambient_combo.itemData(i) == bg_ambient_type:
                self._bg_ambient_combo.setCurrentIndex(i)
                break
        use_theme_ambient = self._settings.get("use_theme_ambient", False)
        self._use_theme_ambient_check.setChecked(use_theme_ambient)
        self._bg_ambient_sub.setVisible(bg_ambient_enabled)
        # item 1/4: inner widget stays visible — disable combo when use-theme is on
        self._bg_ambient_theme_lbl.setVisible(use_theme_ambient)
        self._bg_ambient_inner_widget.setVisible(True)
        self._bg_ambient_combo.setEnabled(bg_ambient_enabled and not use_theme_ambient)
        if use_theme_ambient:
            # Initialise info label text from the current theme
            _AMBIENT_LABELS = {
                "snow": "❄️ Snow Drift", "ember": "🔥 Ember Drift",
                "sakura": "🌸 Sakura Petals", "stars": "✨ Shooting Stars",
                "bubbles": "🫧 Rising Bubbles", "neon": "🌈 Neon Flicker",
                "ghost": "👻 Ghost Wisps", "confetti": "🎊 Confetti Fall",
                "firefly": "🪲 Fireflies", "matrix": "💻 Matrix Rain",
                "leaves": "🍂 Autumn Leaves", "rainbow": "🌈 Rainbow Sparkle",
                "bamboo": "🎋 Bamboo Leaves",
            }
            try:
                from .theme_engine import THEME_AMBIENT_MAP
                _th = self._settings.get_theme()
                _ak = THEME_AMBIENT_MAP.get(_th.get("name", ""))
                if _ak:
                    self._bg_ambient_theme_lbl.setText(
                        f"Using theme ambient: {_AMBIENT_LABELS.get(_ak, _ak)}  "
                        f"(set by '{_th.get('name', '')}' theme)"
                    )
                else:
                    self._bg_ambient_theme_lbl.setText(
                        f"🚫  '{_th.get('name', '')}' theme has no ambient"
                    )
            except Exception:
                pass

        # Load last-used preferences for "Use theme" combos (item 1).
        self._last_trail_style = str(
            self._settings.get("last_trail_style_pref",
                               self._settings.get("trail_style", "dots")))
        legacy_manual = (not self._settings.get("click_effect_manual_independent", False)
                         and not self._settings.get("use_theme_effect", False))
        self._last_effect_key = str(
            (None if legacy_manual else self._settings.get("last_effect_key_pref", ""))
            or self._theme.get("_effect", "default"))
        self._last_cursor_key = str(
            self._settings.get("last_cursor_key_pref",
                               self._settings.get("cursor", "Default")))
        self._last_sound_profile = str(
            self._settings.get("last_sound_profile_pref",
                               self._settings.get("sound_manual_profile", "soft")))
        self._last_btn_anim = str(
            self._settings.get("last_btn_anim_pref",
                               self._settings.get("button_anim_style", "press")))

        # Load notification overlay settings (item 66)
        notif_enabled = bool(self._settings.get("notif_overlay_enabled", True))
        self._notif_overlay_check.setChecked(notif_enabled)
        use_theme_notif = bool(self._settings.get("use_theme_notif", True))
        self._use_theme_notif_check.setChecked(use_theme_notif)
        self._notif_overlay_sub.setVisible(notif_enabled)
        self._notif_theme_info_lbl.setVisible(use_theme_notif)

        # Load custom background settings (item 81)
        custom_bg_enabled = bool(self._settings.get("custom_bg_enabled", False))
        self._custom_bg_check.setChecked(custom_bg_enabled)
        use_theme_bg = bool(self._settings.get("use_theme_bg", False))
        self._use_theme_bg_check.setChecked(use_theme_bg)
        self._custom_bg_path_edit.setText(
            str(self._settings.get("custom_bg_path", ""))
        )
        self._custom_bg_sub.setVisible(custom_bg_enabled)
        self._custom_bg_file_row.setVisible(custom_bg_enabled and not use_theme_bg)
        self._custom_bg_recent_row.setVisible(custom_bg_enabled and not use_theme_bg)
        self._custom_bg_theme_info_lbl.setVisible(custom_bg_enabled and use_theme_bg)
        self._custom_bg_path_edit.setEnabled(custom_bg_enabled and not use_theme_bg)
        self._custom_bg_browse_btn.setEnabled(custom_bg_enabled and not use_theme_bg)
        self._refresh_recent_background_combo(self._custom_bg_path_edit.text().strip())
        self._update_custom_bg_state()
        self._sync_use_theme_combos()
        self._sync_effect_modes()
        for c in controls:
            c.blockSignals(False)

    # ------------------------------------------------------------------
    # Tooltip registration
    # ------------------------------------------------------------------

    def register_tooltips(self, mgr) -> None:
        """Register dialog widgets with the TooltipManager for cycling tips."""
        self._tooltip_mgr = mgr
        mgr.mode()
        mgr.register(self._settings_search, "settings_search")
        mgr.register(self._master_effects_check, "settings_master_effects")
        mgr.register(self._theme_search, "theme_search")
        mgr.register(self._theme_preset_combo, "theme_combo")
        mgr.register(self._custom_bg_check, "settings_custom_bg")
        mgr.register(self._use_theme_bg_check, "settings_use_theme_bg")
        mgr.register(self._custom_bg_path_edit, "settings_bg_path")
        mgr.register(self._custom_bg_browse_btn, "settings_bg_browse")
        mgr.register(self._custom_bg_recent_combo, "settings_bg_recent")
        mgr.register(self._effect_combo, "effect_combo")
        for attr, tip_key in self._mode_tooltip_keys.items():
            mgr.register(getattr(self, attr), tip_key)
        mgr.register(self._emoji_combo, "custom_emoji")
        mgr.register(self._btn_emoji_add, "emoji_add_btn")
        mgr.register(self._btn_emoji_clear, "emoji_clear_btn")
        mgr.register(self._bg_drip_check, "bg_drip_check")
        mgr.register(self._use_theme_drip_check, "use_theme_drip")
        mgr.register(self._bg_drip_combo, "bg_drip_combo")
        mgr.register(self._bg_flock_check, "bg_flock_check")
        mgr.register(self._use_theme_flock_check, "settings_use_theme_flock")
        mgr.register(self._bg_flock_combo, "bg_flock_combo")
        mgr.register(self._hold_effects_check, "settings_hold_effects")
        mgr.register(self._use_theme_hold_check, "settings_use_theme_hold")
        mgr.register(self._hold_key_combo, "settings_hold_style")
        mgr.register(self._bg_ambient_check, "bg_ambient_check")
        mgr.register(self._use_theme_ambient_check, "use_theme_ambient")
        mgr.register(self._bg_ambient_combo, "bg_ambient_combo")
        mgr.register(self._tooltip_mode_combo, "tooltip_mode_combo")
        mgr.register(self._tooltip_style_combo, "tooltip_style_combo")
        mgr.register(self._sound_check, "sound_check")
        mgr.register(self._use_theme_sound_check, "use_theme_sound")
        mgr.register(self._sound_profile_combo, "sound_profile_combo")
        mgr.register(self._click_sound_path_edit, "settings_sound_path")
        mgr.register(self._click_sound_browse_btn, "settings_sound_browse")
        mgr.register(self._click_sound_clear_btn, "settings_sound_clear")
        mgr.register(self._sound_volume_slider, "sound_volume_slider")
        mgr.register(self._sound_theme_change_chk, "sound_theme_change_check")
        mgr.register(self._sound_tab_switch_chk, "sound_tab_switch_check")
        mgr.register(self._sound_drag_enter_chk, "sound_drag_enter_check")
        mgr.register(self._btn_mute_all_events, "sound_mute_all_btn")
        mgr.register(self._trail_check, "trail_check")
        mgr.register(self._trail_color_btn, "trail_color")
        mgr.register(self._trail_style_combo, "trail_style")
        mgr.register(self._use_theme_trail_check, "use_theme_trail")
        mgr.register(self._trail_length_slider, "trail_length_slider")
        mgr.register(self._trail_fade_slider, "trail_fade_slider")
        mgr.register(self._trail_intensity_slider, "trail_intensity_slider")
        mgr.register(self._cursor_combo, "cursor_combo")
        mgr.register(self._cursor_enable_check, "settings_cursor_enable")
        mgr.register(self._use_theme_cursor_check, "use_theme_cursor")
        mgr.register(self._cursor_anim_check, "cursor_anim")
        mgr.register(self._notif_overlay_check, "notif_overlay_check")
        mgr.register(self._use_theme_notif_check, "use_theme_notif_check")
        mgr.register(self._font_size_spin, "font_size")
        mgr.register(self._ui_scale_combo, "ui_scale_combo")
        mgr.register(self._btn_height_combo, "settings_button_height")
        mgr.register(self._widget_spacing_combo, "settings_widget_spacing")
        mgr.register(self._border_radius_combo, "settings_border_radius")
        mgr.register(self._panel_padding_combo, "settings_panel_padding")
        mgr.register(self._history_max_spin, "history_max_spin")
        mgr.register(self._history_max_conv_spin, "history_max_conv_spin")
        mgr.register(self._history_max_alpha_spin, "history_max_alpha_spin")
        mgr.register(self._history_max_sel_spin, "history_max_sel_spin")
        mgr.register(self._history_max_gif_spin, "history_max_gif_spin")
        mgr.register(self._history_max_video_spin, "history_max_video_spin")
        mgr.register(self._chk_track_converter, "history_track_converter")
        mgr.register(self._chk_track_alpha, "history_track_alpha")
        mgr.register(self._chk_track_sel_alpha, "history_track_sel_alpha")
        mgr.register(self._chk_track_gif, "history_track_gif")
        mgr.register(self._chk_track_video, "history_track_video")
        mgr.register(self._click_effects_theme_check, "click_effects_check")
        mgr.register(self._use_theme_effect_check, "use_theme_effect")
        mgr.register(self._animated_banner_check, "animated_banner_check")
        mgr.register(self._banner_anim_combo, "banner_anim_combo")
        mgr.register(self._banner_use_theme_anim_check, "banner_use_theme_anim_check")
        mgr.register(self._show_splash_check, "show_splash_check")
        mgr.register(self._button_anim_check, "button_anim_check")
        mgr.register(self._button_anim_style_combo, "button_anim_style_combo")
        mgr.register(self._use_theme_button_anim_check, "use_theme_button_anim_check")
        # Additional widget registrations
        mgr.register(self._btn_save_theme, "save_custom_theme")
        mgr.register(self._btn_delete_theme, "delete_custom_theme")
        mgr.register(self._btn_export_theme, "export_custom_theme")
        mgr.register(self._btn_import_theme, "import_custom_theme")
        mgr.register(self._btn_reset, "reset_all_settings")
        mgr.register(self._btn_reset_unlocks, "reset_unlocks_btn")
        mgr.register(self._individual_reset_combo, "settings_reset_category")
        mgr.register(self._btn_reset_setting, "settings_reset_selected")
        mgr.register(self._btn_close, "settings_close")
        # Settings dialog own tab bar
        mgr.register_tab_bar(
            self._settings_tabs.tabBar(),
            ["settings_theme_tab", "settings_general_tab", "settings_sound_tab",
             "settings_effects_tab"],
        )
        # Register all color swatch buttons with the same generic key
        for btn in self._color_buttons.values():
            mgr.register(btn, "theme_color_btn")

    # ------------------------------------------------------------------
    # Window positioning
    # ------------------------------------------------------------------

    def showEvent(self, event):  # noqa: N802
        """Center the dialog on the screen it will appear on and clamp its
        size to the available geometry so no part is hidden off-screen."""
        super().showEvent(event)
        self._fit_to_screen()
        QTimer.singleShot(0, self._fit_to_screen)

    def _fit_to_screen(self):
        from ._ui_utils import fit_dialog_to_screen

        screen = self.screen()
        if screen is not None:
            self._update_footer_layout(min(self.width(), screen.availableGeometry().width() - 16))
        fit_dialog_to_screen(self)
        screen = self.screen()
        if screen is not None:
            delta = screen.availableGeometry().center() - self.frameGeometry().center()
            self.move(self.pos() + delta)

    def _update_footer_layout(self, width):
        from PyQt6.QtWidgets import QBoxLayout

        footer = getattr(self, "_footer_layout", None)
        if footer is None:
            return
        buttons = (self._btn_reset, self._btn_reset_unlocks, self._btn_close)
        margins = self.layout().contentsMargins()
        needed = (sum(max(button.minimumWidth(), button.sizeHint().width()) for button in buttons)
                  + 3 * footer.spacing() + margins.left() + margins.right() + 16)
        direction = (QBoxLayout.Direction.TopToBottom if width < needed
                     else QBoxLayout.Direction.LeftToRight)
        if footer.direction() != direction:
            footer.setDirection(direction)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._update_footer_layout(event.size().width())
        overlay = getattr(self, "_settings_bg_overlay", None)
        if overlay is not None:
            overlay.setGeometry(self.rect())

    def _refresh_footer_layout(self):
        self._update_footer_layout(self.width())

    def _on_settings_focus_changed(self, previous, focused):
        if focused is not None and self.isAncestorOf(focused):
            QTimer.singleShot(0, self._reveal_focused_setting)

    def _reveal_focused_setting(self):
        focused = QApplication.focusWidget()
        if focused is None or not self.isAncestorOf(focused):
            return
        parent = focused.parentWidget()
        while parent is not None and parent is not self:
            if isinstance(parent, QScrollArea):
                # Qt's default 50px margins can crop a control which would fit.
                parent.ensureWidgetVisible(focused, 0, 0)
                rect = QRect(focused.mapTo(parent.viewport(), focused.rect().topLeft()),
                             focused.size())
                for bar, start, end, size, available in (
                    (parent.horizontalScrollBar(), rect.left(), rect.right(),
                     rect.width(), parent.viewport().width()),
                    (parent.verticalScrollBar(), rect.top(), rect.bottom(),
                     rect.height(), parent.viewport().height()),
                ):
                    if size <= available:
                        if start < 0:
                            bar.setValue(bar.value() + start)
                        elif end >= available:
                            bar.setValue(bar.value() + end - available + 1)
            parent = parent.parentWidget()

    def event(self, event):
        result = super().event(event)
        timer = getattr(self, "_footer_update_timer", None)
        if timer is not None and event.type() in (
            QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
        ):
            timer.start(0)
        return result

    # ------------------------------------------------------------------
    # Color-button callback — live apply
    # ------------------------------------------------------------------

    def _on_color_changed(self, key: str, color: str):
        self._theme[key] = color
        self._settings.set_theme(self._theme)
        self.theme_changed.emit(self._theme)

    # ------------------------------------------------------------------
    # Preset & custom theme management
    # ------------------------------------------------------------------

    def _preserve_legacy_click_effect(self) -> None:
        if (self._settings.get("click_effects_enabled", False)
                and not self._settings.get("use_theme_effect", False)
                and not self._settings.get("click_effect_manual_independent", False)):
            self._settings.set("last_effect_key_pref", self._theme.get("_effect", "default"))
            self._settings.set("click_effect_manual_independent", True)

    def _on_preset_selected_live(self, _text: str = "") -> None:
        """Immediately load + apply the selected preset when combo changes."""
        selection = self._theme_preset_combo.currentData()
        if not selection:
            return
        kind, name = selection
        if kind == "preset" and name in PRESET_THEMES:
            theme = dict(PRESET_THEMES[name])
        elif kind == "hidden" and name in HIDDEN_THEMES:
            theme = dict(HIDDEN_THEMES[name])
        else:
            saved = self._settings.get_saved_themes()
            if name in saved:
                theme = dict(saved[name])
            else:
                return  # "— Custom (unsaved) —" or separator line
        self._preserve_legacy_click_effect()
        self._theme = theme
        if (not self._settings.get("click_effect_manual_independent", False)
                and (not self._settings.get("use_theme_effect", False)
                     or not self._settings.get("last_effect_key_pref", ""))):
            self._last_effect_key = self._theme.get("_effect", "default")
        self._active_theme_selection = selection
        # Update color swatches to reflect the new preset
        for key, btn in self._color_buttons.items():
            btn.set_color(self._theme.get(key, "#888888"))
        with QSignalBlocker(self._effect_combo):
            self._set_effect_combo(resolve_click_effect(self._settings, self._theme))
        # Persist and broadcast immediately
        self._settings.set_theme(self._theme)
        # These controls read the persisted theme, so save before synchronizing.
        self._sync_use_theme_combos()
        # Emit first-change signal before theme_changed so unlock fires once.
        if not self._settings.get("theme_changed_once", False):
            self._settings.set("theme_changed_once", True)
            self.theme_changed.emit(self._theme)
            self.first_theme_changed.emit()
        else:
            self.theme_changed.emit(self._theme)
        self._update_delete_btn()

    def _save_custom_theme(self):
        self._flush_pending_preferences()
        name, ok = QInputDialog.getText(self, "Save Theme", "Theme name:")
        if not ok or not name.strip():
            return
        name = name.strip()
        if name in PRESET_THEMES:
            QMessageBox.warning(self, "Save Theme",
                                f"'{name}' is a built-in theme name. Choose a different name.")
            return
        if not self._confirm_saved_theme_replacement(name):
            return
        self._theme["name"] = name
        saved_theme = dict(self._theme)
        saved_theme["_effect"] = resolve_click_effect(self._settings, self._theme)
        self._settings.save_named_theme(name, saved_theme)
        self._settings.set_theme(self._theme)
        self._sync_use_theme_combos()
        self._active_theme_selection = ("saved", name)
        self.theme_changed.emit(self._theme)
        self._theme_search.clear()
        self._rebuild_theme_combo(select=f"★ {name}", filter_text=self._current_filter_text())
        QMessageBox.information(self, "Save Theme", f"Theme '{name}' saved.")

    def _confirm_saved_theme_replacement(self, name: str) -> bool:
        if name not in self._settings.get_saved_themes():
            return True
        return QMessageBox.question(
            self, "Replace Saved Theme?",
            f"A saved theme named '{name}' already exists.\n\nReplace it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _delete_custom_theme(self):
        self._flush_pending_preferences()
        selection = self._theme_preset_combo.currentData()
        if not selection or selection[0] != "saved":
            return
        raw_name = selection[1]
        reply = QMessageBox.question(
            self, "Delete Theme",
            f"Delete saved theme '{raw_name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._settings.delete_named_theme(raw_name)
            if self._active_theme_selection == ("saved", raw_name):
                self._active_theme_selection = None
            self._rebuild_theme_combo(filter_text=self._current_filter_text())

    def _export_preferences_backup(self) -> None:
        self._flush_pending_preferences()
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Preferences Backup", "alpha_fixer_settings.json",
            "JSON Files (*.json);;All Files (*)",
        )
        if not path:
            return
        chosen_path = path
        if not path.lower().endswith(".json"):
            path += ".json"
        from ._ui_utils import confirm_normalized_save_path
        if not confirm_normalized_save_path(self, chosen_path, path):
            return
        try:
            self._settings.export_settings(path)
            QMessageBox.information(
                self, "Export Preferences Backup",
                f"Preferences exported to:\n{path}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _import_preferences_backup(self) -> None:
        self._flush_pending_preferences()
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Preferences Backup", "",
            "JSON Files (*.json);;All Files (*)",
        )
        if not path:
            return
        try:
            keys = self._settings.import_settings(path)
            self._theme = self._settings.get_theme()
            name = self._theme.get("name", "")
            saved = self._settings.get_saved_themes()
            self._active_theme_selection = (
                ("saved", name) if saved.get(name) == self._theme else
                ("preset", name) if name in PRESET_THEMES else
                ("hidden", name) if name in HIDDEN_THEMES else None
            )
            self._theme_search.clear()
            self._rebuild_theme_combo(filter_text=self._current_filter_text())
            self._load_values()
            self.theme_changed.emit(self._theme)
            self.settings_changed.emit()
            QMessageBox.information(
                self, "Import Preferences Backup",
                f"Imported {len(keys)} preferences from:\n{path}\n\n"
                "Restart the app to fully apply all changes.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Import Failed", str(exc))

    def _export_theme(self):
        """Export the current theme to a JSON file chosen by the user."""
        self._flush_pending_preferences()
        theme_name = self._theme.get("name", "my_theme")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Theme",
            f"{theme_name}.json",
            "Theme Files (*.json);;All Files (*)",
        )
        if not path:
            return
        chosen_path = path
        if not path.lower().endswith(".json"):
            path += ".json"
        from ._ui_utils import confirm_normalized_save_path, staged_output_path
        if not confirm_normalized_save_path(self, chosen_path, path):
            return
        export_data = dict(self._theme)
        export_data["_effect"] = resolve_click_effect(self._settings, self._theme)
        try:
            with staged_output_path(path, preserve_existing_mode=True) as staged_path, \
                    open(staged_path, "w", encoding="utf-8") as f:
                json.dump(export_data, f, indent=2, ensure_ascii=False)
            QMessageBox.information(self, "Export Theme", f"Theme exported to:\n{path}")
        except OSError as exc:
            QMessageBox.warning(self, "Export Failed", f"Could not write file:\n{exc}")

    def _import_theme(self):
        """Import a theme from a JSON file and apply it."""
        self._flush_pending_preferences()
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Theme", "",
            "Theme Files (*.json);;All Files (*)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not read theme file:\n{exc}")
            return
        _REQUIRED_KEYS = ("background", "surface", "primary", "accent", "text")
        if not isinstance(data, dict) or not all(k in data for k in _REQUIRED_KEYS):
            QMessageBox.warning(
                self, "Import Failed",
                "The selected file does not appear to be a valid theme JSON.\n"
                "A valid theme must contain at least these color keys:\n"
                + ", ".join(_REQUIRED_KEYS),
            )
            return
        name = data.get("name", os.path.splitext(os.path.basename(path))[0])
        invalid_fields = []
        if not isinstance(name, str) or not name.strip():
            invalid_fields.append("name")
        for key, value in data.items():
            if key in DEFAULT_THEME and not key.startswith("_") and key != "name":
                if not isinstance(value, str) or not QColor(value).isValid():
                    invalid_fields.append(key)
            elif key == "_trail_color":
                if not isinstance(value, str) or not QColor(value).isValid():
                    invalid_fields.append(key)
            elif key.startswith("_") and not isinstance(value, str):
                invalid_fields.append(key)
        if invalid_fields:
            QMessageBox.warning(
                self, "Import Failed",
                "Invalid theme values: " + ", ".join(invalid_fields)
                + ".\nUse a non-empty name, valid Qt colors, and text effect/cursor settings.",
            )
            return
        # Work on a copy so the parsed data dict is never mutated
        theme_data = {**DEFAULT_THEME, **data}
        # Use filename as display name if the JSON has no "name" key
        theme_data["name"] = name.strip()
        name = theme_data["name"]
        if not self._confirm_saved_theme_replacement(name):
            return
        self._preserve_legacy_click_effect()
        self._settings.save_named_theme(name, theme_data)
        self._active_theme_selection = ("saved", name)
        self._theme_search.clear()
        self._rebuild_theme_combo(select=f"★ {name}", filter_text=self._current_filter_text())
        # Apply immediately
        self._theme = dict(theme_data)
        if (not self._settings.get("click_effect_manual_independent", False)
                and (not self._settings.get("use_theme_effect", False)
                     or not self._settings.get("last_effect_key_pref", ""))):
            self._last_effect_key = self._theme.get("_effect", "default")
        # Sync color buttons to the imported theme
        for key, btn in self._color_buttons.items():
            btn.set_color(self._theme.get(key, "#888888"))
        with QSignalBlocker(self._effect_combo):
            self._set_effect_combo(resolve_click_effect(self._settings, self._theme))
        self._settings.set_theme(self._theme)
        self._sync_use_theme_combos()
        self.theme_changed.emit(self._theme)
        self.settings_changed.emit()
        QMessageBox.information(self, "Import Theme", f"Theme '{name}' imported and applied.")

    # ------------------------------------------------------------------
    # Effect combo helpers — live apply
    # ------------------------------------------------------------------

    def _set_effect_combo(self, effect_key: str) -> None:
        """Set the effect combo to the entry matching effect_key."""
        for i in range(self._effect_combo.count()):
            if self._effect_combo.itemData(i) == effect_key:
                self._effect_combo.setCurrentIndex(i)
                return
        self._effect_combo.setCurrentIndex(0)

    def _set_cursor_combo(self, cursor_spec: str) -> None:
        """Show named and emoji cursors without losing custom theme glyphs."""
        label = cursor_spec.removeprefix("emoji:")
        idx = self._cursor_combo.findText(label)
        if idx < 0 and cursor_spec.startswith("emoji:"):
            idx = next(
                (i for i in range(self._cursor_combo.count())
                 if self._cursor_combo.itemText(i).split(" ", 1)[0] == label),
                -1,
            )
            if idx < 0:
                self._cursor_combo.addItem(label, userData=cursor_spec)
                idx = self._cursor_combo.count() - 1
        self._cursor_combo.setCurrentIndex(max(0, idx))

    def _sync_use_theme_combos(self) -> None:
        """Refresh all 'use theme' combo selections to reflect the current theme.

        Called whenever the active theme changes (preset selection, import,
        custom-colour save) so that every 'Use theme X' combo immediately shows
        what value the NEW theme will provide, rather than the previous one.
        Only combos whose matching 'use theme' checkbox is currently checked
        are updated — unchecked combos retain the user's manual selection.
        """
        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        _TRAIL_STYLE_MAP = {
            "dots": 0, "ribbon": 1, "noodle": 2, "comet": 3,
            "fairy": 4, "wave": 5, "sparkle": 6, "rainbow": 7,
            "distortion": 8, "fire": 9, "lightning": 10,
            "plasma": 11, "sakura": 12, "smoke": 13,
        }
        _BANNER_ANIM_IDX_MAP = {
            "spin": 0, "bounce": 1, "shake": 2, "pendulum": 3,
            "pulse": 4, "float": 5, "flip": 6, "orbit": 7, "glitch": 8, "drip": 9, "flock": 1,
        }
        _BUTTON_ANIM_IDX_MAP = {
            "press": 0, "fall": 1, "bounce": 2, "shake": 3, "shatter": 4,
            "vanish": 5, "explode": 6, "bite": 7, "abduct": 8,
        }
        # cascading settings_changed emissions for each individual combo change.
        _combos = [
            self._effect_combo,
            self._trail_style_combo,
            self._banner_anim_combo,
            self._button_anim_style_combo,
            self._bg_drip_combo,
            self._hold_key_combo,
        ]
        for c in _combos:
            c.blockSignals(True)
        try:
            if self._use_theme_hold_check.isChecked():
                from .theme_engine import get_theme_hold_effect

                key = get_theme_hold_effect(theme)
                self._hold_key_combo.setCurrentIndex(self._hold_key_combo.findData(key))
            # Trail combo
            if self._use_theme_trail_check.isChecked():
                trail_key = theme.get("_trail", "dots")
                self._trail_style_combo.setCurrentIndex(_TRAIL_STYLE_MAP.get(trail_key, 0))
            # Banner animation combo
            if self._banner_use_theme_anim_check.isChecked():
                anim_key = theme.get("_banner_anim", "spin")
                self._banner_anim_combo.setCurrentIndex(_BANNER_ANIM_IDX_MAP.get(anim_key, 0))
            # Button animation combo
            if self._use_theme_button_anim_check.isChecked():
                btn_key = theme.get("_button_anim", "press")
                self._button_anim_style_combo.setCurrentIndex(
                    _BUTTON_ANIM_IDX_MAP.get(btn_key, 0)
                )
            # Click effect combo (via existing helper)
            if self._use_theme_effect_check.isChecked():
                from .theme_engine import THEME_EFFECTS
                effect_key = THEME_EFFECTS.get(theme_name, theme.get("_effect", "default"))
                self._set_effect_combo(effect_key)
            # Bg drip combo / info label
            if self._use_theme_drip_check.isChecked():
                eff = theme.get("_effect", "default")
                if eff in ("gore", "shark"):
                    drip_key = "blood"
                    drip_label = "🩸 Blood Drip  (set by theme)"
                elif eff in ("ocean", "ripple", "mermaid"):
                    drip_key = "water"
                    drip_label = "💧 Water Drip  (set by theme)"
                else:
                    # This theme has no defined drip — show info message (item 4).
                    drip_key = None
                    drip_label = f"🚫  This theme has no drip effect."
                # Update info label that replaces the combo when use-theme is on.
                if hasattr(self, "_bg_drip_theme_lbl"):
                    self._bg_drip_theme_lbl.setText(drip_label)
                # Select the matching combo item (used as fallback if label hidden)
                if drip_key:
                    for i in range(self._bg_drip_combo.count()):
                        if self._bg_drip_combo.itemData(i) == drip_key:
                            self._bg_drip_combo.setCurrentIndex(i)
                            break
            # Flock info label — update to show which flock (or none) the theme uses (item 4)
            if self._use_theme_flock_check.isChecked():
                _FLOCK_LABELS = {
                    "bats": "🦇 Bats", "fairies": "🧚 Fairies", "fish": "🐟 Fish",
                    "butterflies": "🦋 Butterflies", "birds": "🐦 Birds",
                    "stars": "⭐ Stars", "petals": "🌸 Petals", "sharks": "🦈 Sharks",
                }
                _FLOCK_IDX = {
                    "bats": 0, "fairies": 1, "fish": 2, "butterflies": 3,
                    "birds": 4, "stars": 5, "petals": 6, "sharks": 7,
                }
                theme_flock = theme.get("_flock")
                if theme_flock:
                    self._bg_flock_combo.blockSignals(True)
                    self._bg_flock_combo.setCurrentIndex(_FLOCK_IDX.get(theme_flock, 0))
                    self._bg_flock_combo.blockSignals(False)
                    flock_label = _FLOCK_LABELS.get(theme_flock, theme_flock)
                    self._bg_flock_theme_lbl.setText(
                        f"Using theme flock: {flock_label}  (set by '{theme_name}' theme)"
                    )
                else:
                    # Theme has no flock — show info label (item 4)
                    self._bg_flock_theme_lbl.setText(
                        f"🚫  '{theme_name}' theme has no flock"
                    )
            # Ambient info label — update to show which ambient (or none) the theme uses (item 4)
            if self._use_theme_ambient_check.isChecked():
                from .theme_engine import THEME_AMBIENT_MAP
                _AMBIENT_LABELS = {
                    "snow": "❄️ Snow Drift", "ember": "🔥 Ember Drift",
                    "sakura": "🌸 Sakura Petals", "stars": "✨ Shooting Stars",
                    "bubbles": "🫧 Rising Bubbles", "neon": "🌈 Neon Flicker",
                    "ghost": "👻 Ghost Wisps", "confetti": "🎊 Confetti Fall",
                    "firefly": "🪲 Fireflies", "matrix": "💻 Matrix Rain",
                    "leaves": "🍂 Autumn Leaves", "rainbow": "🌈 Rainbow Sparkle",
                    "bamboo": "🎋 Bamboo Leaves",
                }
                _AMBIENT_IDX = {
                    "snow": 0, "ember": 1, "sakura": 2, "stars": 3,
                    "bubbles": 4, "neon": 5, "ghost": 6, "confetti": 7,
                    "firefly": 8, "matrix": 9, "leaves": 10, "rainbow": 11,
                    "bamboo": 12,
                }
                ambient_key = THEME_AMBIENT_MAP.get(theme_name)
                if ambient_key:
                    self._bg_ambient_combo.blockSignals(True)
                    self._bg_ambient_combo.setCurrentIndex(_AMBIENT_IDX.get(ambient_key, 0))
                    self._bg_ambient_combo.blockSignals(False)
                    ambient_label = _AMBIENT_LABELS.get(ambient_key, ambient_key)
                    self._bg_ambient_theme_lbl.setText(
                        f"Using theme ambient: {ambient_label}  (set by '{theme_name}' theme)"
                    )
                else:
                    # Theme has no ambient — show info label (item 4)
                    self._bg_ambient_theme_lbl.setText(
                        f"🚫  '{theme_name}' theme has no ambient"
                    )
        finally:
            for c in _combos:
                c.blockSignals(False)
        # Update the sound theme info label if "Use theme sound" is currently checked
        if self._use_theme_sound_check.isChecked():
            self._update_sound_theme_info()
        for checkbox, update in (
            (self._use_theme_trail_check, self._update_trail_theme_info),
            (self._use_theme_effect_check, self._update_effect_theme_info),
            (self._use_theme_button_anim_check, self._update_btn_anim_theme_info),
            (self._banner_use_theme_anim_check, self._update_banner_theme_info),
        ):
            if checkbox.isChecked():
                update()
        # Update cursor combo if "Use theme cursor" is on (item 1)
        if self._use_theme_cursor_check.isChecked():
            self._update_cursor_theme_info()
            cursor_spec = theme.get("_cursor", "Default")
            # Select the matching item in the combo so the UI reflects the theme cursor
            with QSignalBlocker(self._cursor_combo):
                self._set_cursor_combo(cursor_spec)

    def _on_effect_changed_live(self) -> None:
        """Persist the manual effect without changing the active theme."""
        if not self._use_theme_effect_check.isChecked():
            self._last_effect_key = self._effect_combo.currentData() or "default"
            self._settings.set("last_effect_key_pref", self._last_effect_key)
            self._settings.set("click_effect_manual_independent", True)
        self.settings_changed.emit()

    # ------------------------------------------------------------------
    # Custom emoji helpers
    # ------------------------------------------------------------------

    def _get_emoji_list(self) -> list[str]:
        raw = self._settings.get("custom_emoji", DEFAULT_CUSTOM_EMOJI)
        return raw.split() if raw.strip() else []

    def _update_emoji_display(self) -> None:
        items = self._get_emoji_list()
        self._emoji_display.setText(
            "  ".join(items) if items else "(none — add some emoji above)"
        )

    def _add_emoji(self) -> None:
        # Prefer the userData (emoji char) of the currently selected palette item.
        # Fall back to the raw text in the line edit so that the user can type a
        # custom emoji (not in the palette) directly into the search box and click
        # Add to include it.
        emoji_char = self._emoji_combo.currentData()
        if not emoji_char:
            typed = self._emoji_combo.currentText().strip()
            # Only accept the fallback text if it looks like an emoji / short symbol
            # (≤_MAX_CUSTOM_EMOJI_LEN chars) to avoid accidentally adding search
            # strings like "fire".
            if typed and len(typed) <= _MAX_CUSTOM_EMOJI_LEN:
                emoji_char = typed
        if not emoji_char:
            return
        current = self._get_emoji_list()
        current.append(emoji_char)
        self._settings.set("custom_emoji", " ".join(current))
        self._update_emoji_display()
        self.settings_changed.emit()

    def _clear_emoji(self) -> None:
        self._settings.set("custom_emoji", "")
        self._update_emoji_display()
        self.settings_changed.emit()

    def _reset_all_settings(self) -> None:
        """Ask the user then wipe all settings back to factory defaults."""
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self,
            "Reset All Preferences?",
            "This will erase ALL preferences, unlock flags, history, and custom themes.\n\n"
            "Unlock events like easter eggs will be re-triggerable from scratch.\n\n"
            "Restart the application afterward to fully apply factory defaults.\n\n"
            "Are you sure?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._theme_debounce.stop()
        self._misc_combo_debounce.stop()
        self._misc_combo_pending.clear()
        self._settings.reset_all()
        self._notify_tooltip_mode_change()
        self._theme = self._settings.get_theme()
        self.theme_changed.emit(self._theme)
        self.settings_changed.emit()
        QMessageBox.information(
            self,
            "Settings Reset",
            "All settings have been reset to defaults.\n"
            "Restart the application to fully apply the changes.",
        )
        self.accept()

    def _reset_unlocks_only(self) -> None:
        """Ask the user then reset only unlock flags and click counter."""
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self,
            "Reset Unlocks & Clicks?",
            "This will reset ONLY the unlock flags and click/file counter to zero.\n\n"
            "All other settings (theme, sound, trail, cursor, etc.) are kept as-is.\n\n"
            "Hidden themes and easter eggs will become re-triggerable from scratch.\n\n"
            "Are you sure?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._settings.reset_unlocks_only()
        self.settings_changed.emit()
        # Rebuild the theme combo so locked hidden themes are removed
        self._rebuild_theme_combo(
            select=self._theme_preset_combo.currentText(),
            filter_text=self._current_filter_text(),
        )
        QMessageBox.information(
            self,
            "Unlocks Reset",
            "Unlock flags and click counter have been reset.\n"
            "Your theme, sound, and appearance settings are unchanged.\n"
            "Start clicking or processing files to re-unlock hidden themes!",
        )

    # ------------------------------------------------------------------
    # Live-update handlers for the General tab
    # ------------------------------------------------------------------

    def _on_sound_changed(self) -> None:
        enabled = self._sound_check.isChecked()
        self._settings.set("sound_enabled", enabled)
        # Show/hide all sub-controls depending on the enabled state (item 68).
        self._sound_sub_widget.setVisible(enabled)
        # Item 1: keep the profile combo and label visible; just disable combo when use-theme is on.
        if enabled:
            use_theme = self._use_theme_sound_check.isChecked()
            self._sound_theme_info_lbl.setVisible(use_theme)
            self._sound_profile_combo.setVisible(True)
            self._sound_profile_combo.setEnabled(not use_theme)
            self._sound_profile_lbl.setVisible(True)
        # Save custom click sound path if edited (item 3/52)
        try:
            path = self._click_sound_path_edit.text().strip()
            self._settings.set("click_sound_path", path)
        except AttributeError:
            pass
        self.settings_changed.emit()

    def _update_sound_theme_info(self) -> None:
        """Update the sound profile combo to show the current theme's profile (item 1).

        When 'Use theme sound' is on the combo is disabled and set to the
        profile the active theme would auto-select so the user can see at a
        glance which profile is in use without any separate label.
        """
        try:
            from .sound_engine import _THEME_SOUND_PROFILES
            theme_name = self._settings.get_theme().get("name", "")
            profile = _THEME_SOUND_PROFILES.get(theme_name, "soft")
            idx = self._sound_profile_combo.findData(profile)
            if idx >= 0:
                with QSignalBlocker(self._sound_profile_combo):
                    self._sound_profile_combo.setCurrentIndex(idx)
            # Show a small hint below so the user knows this is auto-set.
            self._sound_theme_info_lbl.setText(
                f"🎵 Auto-set by '{theme_name}' theme  →  {profile}"
            )
            self._sound_theme_info_lbl.setVisible(True)
        except Exception:
            self._sound_theme_info_lbl.setVisible(False)

    def _on_use_theme_sound_changed(self) -> None:
        self._settings.set("use_theme_sound", self._use_theme_sound_check.isChecked())
        self.settings_changed.emit()

    def _on_use_theme_sound_toggled(self, checked: bool) -> None:
        """When 'Use theme sound' is toggled: disable/enable the combo (item 1).

        The sound profile combo stays visible regardless of this toggle.  When
        use-theme is ON the combo is disabled and updated to show the theme's
        auto-selected profile.  When OFF the combo is re-enabled so the user
        can pick manually.
        """
        if checked:
            self._update_sound_theme_info()
        else:
            # Restore the manually-saved profile in the combo.
            saved = str(self._settings.get("sound_manual_profile", "soft"))
            idx = self._sound_profile_combo.findData(saved)
            if idx >= 0:
                self._sound_profile_combo.setCurrentIndex(idx)
        # Always keep combo and its label visible; just toggle enabled state.
        self._sound_profile_combo.setEnabled(not checked)
        self._sound_profile_lbl.setVisible(True)
        # Show theme info label when use-theme is on.
        self._sound_theme_info_lbl.setVisible(checked)

    def _on_sound_profile_changed(self) -> None:
        """Save the manually selected sound profile."""
        profile = self._sound_profile_combo.currentData()
        if profile:
            self._settings.set("sound_manual_profile", profile)

    def _on_sound_volume_changed(self, value: int) -> None:
        self._settings.set("sound_volume", value)
        # No settings_changed emit needed — volume is read at play time.

    def _on_sound_theme_change_changed(self) -> None:
        self._settings.set("sound_theme_change", self._sound_theme_change_chk.isChecked())

    def _on_sound_tab_switch_changed(self) -> None:
        self._settings.set("sound_tab_switch", self._sound_tab_switch_chk.isChecked())

    def _on_sound_drag_enter_changed(self) -> None:
        self._settings.set("sound_drag_enter", self._sound_drag_enter_chk.isChecked())

    def _on_mute_all_events(self) -> None:
        """Turn off all individual event-sound checkboxes at once."""
        for chk in (
            self._sound_theme_change_chk,
            self._sound_tab_switch_chk,
            self._sound_drag_enter_chk,
        ):
            chk.setChecked(False)

    def _update_trail_theme_info(self) -> None:
        """Refresh the trail theme info label."""
        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        trail_style = theme.get("_trail", "dots")
        trail_color = theme.get("_trail_color", "#e94560")
        if trail_style:
            self._trail_theme_info_lbl.setText(
                f"Theme trail:  '{theme_name}'  →  style: {trail_style},  color: {trail_color}"
            )
        else:
            self._trail_theme_info_lbl.setText(
                f"Theme trail:  '{theme_name}'  →  (no trail defined for this theme)"
            )

    def _update_effect_theme_info(self) -> None:
        """Refresh the click effect theme info label."""
        from .theme_engine import THEME_EFFECTS

        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        effect_key = THEME_EFFECTS.get(theme_name, theme.get("_effect", "default"))
        # Look up a human-friendly label for the effect key
        _effect_labels = {k: lbl.split("—")[0].strip() for k, lbl in _EFFECT_OPTIONS}
        effect_label = _effect_labels.get(effect_key, effect_key)
        self._effect_theme_info_lbl.setText(
            f"Theme effect:  '{theme_name}'  →  {effect_label}"
        )

    def _update_cursor_theme_info(self) -> None:
        """Refresh the cursor theme info label."""
        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        cursor_spec = theme.get("_cursor", "Default")
        if cursor_spec.startswith("emoji:"):
            cursor_label = cursor_spec[len("emoji:"):]
        else:
            cursor_label = cursor_spec
        self._cursor_theme_info_lbl.setText(
            f"Theme cursor:  '{theme_name}'  →  {cursor_label}"
        )

    def _update_btn_anim_theme_info(self) -> None:
        """Refresh the button animation theme info label."""
        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        anim_key = theme.get("_button_anim", "press")
        _anim_labels = {
            "press": "Press", "fall": "Fall", "bounce": "Bounce",
            "shake": "Shake", "shatter": "Shatter", "vanish": "Vanish", "explode": "Explode",
            "bite": "Bite", "abduct": "Abduct",
        }
        self._btn_anim_theme_info_lbl.setText(
            f"Theme button animation:  '{theme_name}'  →  {_anim_labels.get(anim_key, anim_key)}"
        )

    def _update_banner_theme_info(self) -> None:
        """Refresh the banner animation theme info label."""
        theme = self._settings.get_theme()
        theme_name = theme.get("name", "")
        anim_key = theme.get("_banner_anim", "spin")
        if anim_key == "flock":
            anim_key = "bounce"
        _anim_labels = {
            "spin": "Spin", "bounce": "Bounce", "shake": "Shake",
            "pendulum": "Pendulum", "pulse": "Pulse", "float": "Float",
            "flip": "Flip", "orbit": "Orbit", "glitch": "Glitch", "drip": "Drip",
        }
        self._banner_theme_info_lbl.setText(
            f"Theme banner animation:  '{theme_name}'  →  {_anim_labels.get(anim_key, anim_key)}"
        )

    def _on_trail_changed(self) -> None:
        enabled = self._trail_check.isChecked()
        use_theme = self._use_theme_trail_check.isChecked()
        self._settings.set("trail_enabled", enabled)
        self._settings.set("use_theme_trail", use_theme)
        self._trail_sub.setVisible(enabled)
        # Item 1: keep trail controls visible but disabled when "Use theme" is on.
        self._trail_manual_widget.setVisible(True)
        self._trail_style_combo.setEnabled(enabled and not use_theme)
        self._trail_color_btn.setEnabled(enabled and not use_theme)
        self._trail_theme_info_lbl.setVisible(use_theme)
        if use_theme:
            self._update_trail_theme_info()
        if enabled and not self._settings.get("trail_enabled_once", False):
            self._settings.set("trail_enabled_once", True)
            self.settings_changed.emit()
            self.first_trail_enabled.emit()
        else:
            self.settings_changed.emit()

    def _on_use_theme_trail_changed(self) -> None:
        """Handle the 'use theme trail' checkbox independently."""
        enabled = self._trail_check.isChecked()
        use_theme = self._use_theme_trail_check.isChecked()
        self._settings.set("trail_enabled", enabled)
        self._settings.set("use_theme_trail", use_theme)
        # Item 1: keep trail controls visible but disabled when "Use theme" is on.
        self._trail_manual_widget.setVisible(True)
        self._trail_style_combo.setEnabled(enabled and not use_theme)
        self._trail_color_btn.setEnabled(enabled and not use_theme)
        self._trail_theme_info_lbl.setVisible(use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            # Restore last-used trail style when "Use theme" is turned off (item 1).
            _TRAIL_STYLE_MAP = {
                "dots": 0, "ribbon": 1, "noodle": 2, "comet": 3,
                "fairy": 4, "wave": 5, "sparkle": 6, "rainbow": 7,
                "distortion": 8, "fire": 9, "lightning": 10,
                "plasma": 11, "sakura": 12, "smoke": 13,
            }
            idx = _TRAIL_STYLE_MAP.get(self._last_trail_style, 0)
            self._trail_style_combo.blockSignals(True)
            self._trail_style_combo.setCurrentIndex(idx)
            self._trail_style_combo.blockSignals(False)
            self._settings.set("trail_style", self._last_trail_style)
        self.settings_changed.emit()

    def _on_trail_style_changed(self) -> None:
        _IDX_TO_STYLE = ["dots", "ribbon", "noodle", "comet", "fairy", "wave",
                         "sparkle", "rainbow", "distortion", "fire", "lightning",
                         "plasma", "sakura", "smoke"]
        idx = self._trail_style_combo.currentIndex()
        style = _IDX_TO_STYLE[idx] if 0 <= idx < len(_IDX_TO_STYLE) else "dots"
        self._settings.set("trail_style", style)
        # Track last manual selection so it can be restored on "Use theme" uncheck (item 1).
        if not self._use_theme_trail_check.isChecked():
            self._last_trail_style = style
            self._settings.set("last_trail_style_pref", style)
        self.settings_changed.emit()

    def _on_trail_color_changed(self, color: str) -> None:
        self._settings.set("trail_color", color)
        self.settings_changed.emit()

    def _on_trail_length_changed(self, value: int) -> None:
        self._settings.set("trail_length", value)
        self.settings_changed.emit()

    def _on_trail_fade_changed(self, value: int) -> None:
        self._settings.set("trail_fade_speed", value)
        self.settings_changed.emit()

    def _on_trail_intensity_changed(self, value: int) -> None:
        self._settings.set("trail_intensity", value)
        self.settings_changed.emit()

    def _on_cursor_changed(self) -> None:
        use_theme = self._use_theme_cursor_check.isChecked()
        self._settings.set("cursor_enabled", self._cursor_enable_check.isChecked())
        self._settings.set("use_theme_cursor", use_theme)
        # Track last manual selection so it can be restored on "Use theme" uncheck (item 1).
        if not use_theme:
            self._last_cursor_key = self._cursor_combo.currentData() or self._cursor_combo.currentText()
            self._settings.set("cursor", self._last_cursor_key)
            self._settings.set("last_cursor_key_pref", self._last_cursor_key)
        self.settings_changed.emit()

    def _on_cursor_anim_changed(self) -> None:
        enabled = self._cursor_anim_check.isChecked()
        # Emit first-enable signal before persisting so the unlock fires once.
        if enabled and not self._settings.get("cursor_anim_used_once", False):
            self._settings.set("cursor_anim_used_once", True)
            self._settings.set("cursor_anim_enabled", enabled)
            self.settings_changed.emit()
            self.first_cursor_anim_enabled.emit()
        else:
            self._settings.set("cursor_anim_enabled", enabled)
            self.settings_changed.emit()

    def _on_font_size_changed(self, value: int) -> None:
        self._settings.set("font_size", value)
        self.settings_changed.emit()

    def _on_ui_scale_changed(self) -> None:
        _scale_keys = [key for key, _label, _factor, _tip in get_ui_scale_presets()]
        idx = self._ui_scale_combo.currentIndex()
        key = _scale_keys[idx] if 0 <= idx < len(_scale_keys) else "Normal"
        self._settings.set("ui_scale", key)
        # UI Scale adjusts the app font from its own fixed baseline. The
        # Tooltip Font Size preference only controls QToolTip text.
        factor = get_ui_scale_factor(key)
        scaled_pt = max(7, int(round(10 * factor)))
        try:
            from PyQt6.QtWidgets import QApplication
            from PyQt6.QtGui import QFont
            app = QApplication.instance()
            if app is not None:
                f = app.font()
                f.setPointSize(scaled_pt)
                app.setFont(f)
                # Force all open windows to re-polish so the font change is
                # visible without a restart.
                app.setStyle(app.style())
        except Exception:
            pass
        self.settings_changed.emit()

    def _on_btn_height_changed(self) -> None:
        _keys = ["Compact", "Normal", "Comfortable"]
        idx = self._btn_height_combo.currentIndex()
        key = _keys[idx] if 0 <= idx < len(_keys) else "Normal"
        self._settings.set("btn_height", key)
        self.settings_changed.emit()

    def _on_widget_spacing_changed(self) -> None:
        _keys = ["Tight", "Normal", "Relaxed"]
        idx = self._widget_spacing_combo.currentIndex()
        key = _keys[idx] if 0 <= idx < len(_keys) else "Normal"
        self._settings.set("widget_spacing", key)
        self.settings_changed.emit()

    def _on_border_radius_changed(self) -> None:
        _keys = ["None", "Subtle", "Normal", "Rounded", "Pill"]
        idx = self._border_radius_combo.currentIndex()
        key = _keys[idx] if 0 <= idx < len(_keys) else "Normal"
        self._settings.set("border_radius", key)
        self.settings_changed.emit()

    def _on_panel_padding_changed(self) -> None:
        _keys = ["Minimal", "Normal", "Spacious"]
        idx = self._panel_padding_combo.currentIndex()
        key = _keys[idx] if 0 <= idx < len(_keys) else "Normal"
        self._settings.set("panel_padding", key)
        self.settings_changed.emit()

    def _on_history_max_changed(self, value: int) -> None:
        self._settings.set("history_max_entries", value)

    def _on_effects_enabled_changed(self) -> None:
        enabled = self._click_effects_theme_check.isChecked()
        self._settings.set("click_effects_enabled", enabled)
        use_theme = self._use_theme_effect_check.isChecked()
        if enabled and not use_theme and not self._settings.get("click_effect_manual_independent", False):
            self._last_effect_key = self._effect_combo.currentData() or "default"
            self._settings.set("last_effect_key_pref", self._last_effect_key)
            self._settings.set("click_effect_manual_independent", True)
        self._click_effect_sub.setVisible(enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._effect_inner_widget.setVisible(True)
        self._effect_combo.setEnabled(enabled and not use_theme)
        self._effect_theme_info_lbl.setVisible(use_theme)
        if use_theme and enabled:
            self._update_effect_theme_info()
        self.settings_changed.emit()

    def _on_hold_effects_changed(self) -> None:
        """Save hold-click effect settings and notify main window (item 48/49)."""
        was_themed = self._settings.get("use_theme_hold_effects", False)
        enabled = self._hold_effects_check.isChecked()
        use_theme = self._use_theme_hold_check.isChecked()
        self._settings.set("hold_effects_enabled", enabled)
        self._settings.set("use_theme_hold_effects", use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            if was_themed:
                key = self._settings.get("hold_effects_key", "bubble")
                with QSignalBlocker(self._hold_key_combo):
                    self._hold_key_combo.setCurrentIndex(
                        max(0, self._hold_key_combo.findData(key))
                    )
            key = self._hold_key_combo.currentData()
            if key:
                self._settings.set("hold_effects_key", key)
        self._hold_effect_sub.setVisible(enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._hold_inner_widget.setVisible(True)
        self._hold_key_combo.setEnabled(enabled and not use_theme)
        self.settings_changed.emit()

    def _on_use_theme_effect_changed(self) -> None:
        use_theme = self._use_theme_effect_check.isChecked()
        enabled = self._click_effects_theme_check.isChecked()
        self._settings.set("use_theme_effect", use_theme)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._effect_inner_widget.setVisible(True)
        self._effect_combo.setEnabled(enabled and not use_theme)
        self._effect_theme_info_lbl.setVisible(use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            # Restore last-used effect when "Use theme" is turned off (item 1).
            self._effect_combo.blockSignals(True)
            self._set_effect_combo(self._last_effect_key)
            self._effect_combo.blockSignals(False)
            self._settings.set("last_effect_key_pref", self._last_effect_key)
            self._settings.set("click_effect_manual_independent", True)
        self.settings_changed.emit()

    def _on_tooltip_mode_changed(self) -> None:
        # Track first-ever tooltip mode change to trigger the Secret Skeleton unlock.
        # Both settings saves complete before the signal fires, so the unlock
        # only triggers after the flag and mode have been persisted.
        should_unlock = not self._settings.get("tooltip_mode_changed_once", False)
        if should_unlock:
            self._settings.set("tooltip_mode_changed_once", True)
        mode = self._tooltip_mode_combo.currentText()
        # QSettings writes are buffered; update the value now so all windows
        # resolve the new mode before the debounced general settings refresh.
        self._settings.set("tooltip_mode", mode)
        self._notify_tooltip_mode_change()
        self._misc_combo_pending["tooltip_mode"] = mode
        self._misc_combo_debounce.start()
        if should_unlock:
            self.first_tooltip_mode_change.emit()

    def _notify_tooltip_mode_change(self) -> None:
        if self._tooltip_mgr is not None:
            self._tooltip_mgr.mode()

    def _on_tooltip_style_changed(self) -> None:
        # Debounce the settings write to avoid per-step I/O lag (item 79)
        self._misc_combo_pending["tooltip_style"] = self._tooltip_style_combo.currentText()
        self._misc_combo_debounce.start()

    def _flush_misc_combo_changes(self) -> None:
        """Write debounced combo changes to settings and emit settings_changed."""
        for key, value in self._misc_combo_pending.items():
            self._settings.set(key, value)
        self._misc_combo_pending.clear()
        self.settings_changed.emit()

    def _on_animated_banner_changed(self) -> None:
        enabled = self._animated_banner_check.isChecked()
        self._settings.set("animated_banner_enabled", enabled)
        use_theme = self._banner_use_theme_anim_check.isChecked()
        self._banner_anim_sub.setVisible(enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._banner_manual_widget.setVisible(True)
        self._banner_anim_combo.setEnabled(enabled and not use_theme)
        self._banner_theme_info_lbl.setVisible(use_theme)
        if use_theme and enabled:
            self._update_banner_theme_info()
        self.settings_changed.emit()

    def _on_banner_anim_style_changed(self) -> None:
        key = self._banner_anim_combo.currentData() or "spin"
        self._settings.set("banner_anim_style", key)
        self.settings_changed.emit()

    def _on_banner_use_theme_anim_changed(self) -> None:
        use_theme = self._banner_use_theme_anim_check.isChecked()
        enabled = self._animated_banner_check.isChecked()
        self._settings.set("banner_use_theme_anim", use_theme)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._banner_manual_widget.setVisible(True)
        self._banner_anim_combo.setEnabled(enabled and not use_theme)
        self._banner_theme_info_lbl.setVisible(use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            manual = self._settings.get("banner_anim_style", "spin")
            self._banner_anim_combo.blockSignals(True)
            self._banner_anim_combo.setCurrentIndex(max(0, self._banner_anim_combo.findData(manual)))
            self._banner_anim_combo.blockSignals(False)
        self.settings_changed.emit()

    def _on_show_splash_changed(self) -> None:
        self._settings.set("show_splash_screen", self._show_splash_check.isChecked())
        self.settings_changed.emit()

    def _on_button_anim_changed(self) -> None:
        enabled = self._button_anim_check.isChecked()
        self._settings.set("button_anim_enabled", enabled)
        use_theme = self._use_theme_button_anim_check.isChecked()
        self._btn_anim_sub.setVisible(enabled)
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._btn_anim_style_widget.setVisible(True)
        self._button_anim_style_combo.setEnabled(enabled and not use_theme)
        self._btn_anim_theme_info_lbl.setVisible(use_theme)
        if use_theme and enabled:
            self._update_btn_anim_theme_info()
        self.settings_changed.emit()

    def _on_button_anim_style_changed(self) -> None:
        key = self._button_anim_style_combo.currentData() or "press"
        self._settings.set("button_anim_style", key)
        # Track last manual selection so it can be restored on "Use theme" uncheck (item 1).
        if not self._use_theme_button_anim_check.isChecked():
            self._last_btn_anim = key
            self._settings.set("last_btn_anim_pref", key)
        self.settings_changed.emit()

    def _on_use_theme_button_anim_changed(self) -> None:
        use_theme = self._use_theme_button_anim_check.isChecked()
        self._settings.set("use_theme_button_anim", use_theme)
        enabled = self._button_anim_check.isChecked()
        # Item 1: keep combo visible but disabled when "Use theme" is on.
        self._btn_anim_style_widget.setVisible(True)
        self._button_anim_style_combo.setEnabled(enabled and not use_theme)
        self._btn_anim_theme_info_lbl.setVisible(use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            # Restore last-used button animation when "Use theme" is turned off (item 1).
            _BUTTON_ANIM_IDX_MAP = {
                "press": 0, "fall": 1, "bounce": 2, "shake": 3,
                "shatter": 4, "vanish": 5, "explode": 6, "bite": 7, "abduct": 8,
            }
            idx = _BUTTON_ANIM_IDX_MAP.get(self._last_btn_anim, 0)
            self._button_anim_style_combo.blockSignals(True)
            self._button_anim_style_combo.setCurrentIndex(idx)
            self._button_anim_style_combo.blockSignals(False)
            self._settings.set("button_anim_style", self._last_btn_anim)
        self.settings_changed.emit()


    def _on_bg_drip_changed(self) -> None:
        was_themed = self._settings.get("use_theme_drip", False)
        enabled = self._bg_drip_check.isChecked()
        self._settings.set("bg_drip_enabled", enabled)
        use_theme_drip = self._use_theme_drip_check.isChecked()
        self._settings.set("use_theme_drip", use_theme_drip)
        if not use_theme_drip:
            if was_themed:
                idx = self._bg_drip_combo.findData(self._settings.get("bg_drip_type", "blood"))
                with QSignalBlocker(self._bg_drip_combo):
                    self._bg_drip_combo.setCurrentIndex(max(0, idx))
            self._settings.set("bg_drip_type", self._bg_drip_combo.currentData() or "blood")
        # Keep sub-controls in sync with the enabled/use-theme state.
        self._use_theme_drip_check.setEnabled(enabled)
        # item 1/4: combo stays visible — disabled + shows themed value when use-theme is on
        self._bg_drip_combo.setEnabled(enabled and not use_theme_drip)
        self._bg_drip_theme_lbl.setVisible(use_theme_drip)
        # Update info label and combo to reflect theme drip when "use theme" is on
        if use_theme_drip:
            theme = self._settings.get_theme()
            effect_key = theme.get("_effect", "default")
            theme_name = theme.get("name", "")
            if effect_key in ("gore", "shark"):
                theme_drip = "blood"
                drip_label = f"🩸 Auto-set by '{theme_name}' theme  →  Blood Drip"
            elif effect_key in ("ocean", "ripple", "mermaid"):
                theme_drip = "water"
                drip_label = f"💧 Auto-set by '{theme_name}' theme  →  Water Drip"
            else:
                # Theme has no drip — show info message (item 4)
                theme_drip = None
                drip_label = f"🚫 '{theme_name}' theme has no drip effect"
            self._bg_drip_theme_lbl.setText(drip_label)
            # Sync combo to theme drip value if there is one
            if theme_drip:
                for i in range(self._bg_drip_combo.count()):
                    if self._bg_drip_combo.itemData(i) == theme_drip:
                        with QSignalBlocker(self._bg_drip_combo):
                            self._bg_drip_combo.setCurrentIndex(i)
                        break
        self.settings_changed.emit()

    def _on_bg_flock_changed(self) -> None:
        was_themed = self._settings.get("use_theme_flock", False)
        enabled = self._bg_flock_check.isChecked()
        self._settings.set("bg_flock_enabled", enabled)
        use_theme_flock = self._use_theme_flock_check.isChecked()
        self._settings.set("use_theme_flock", use_theme_flock)
        if use_theme_flock:
            self._sync_use_theme_combos()
        else:
            if was_themed:
                idx = self._bg_flock_combo.findData(self._settings.get("bg_flock_style", "bats"))
                with QSignalBlocker(self._bg_flock_combo):
                    self._bg_flock_combo.setCurrentIndex(max(0, idx))
            self._settings.set("bg_flock_style", self._bg_flock_combo.currentData() or "bats")
        # item 1/4: inner widget stays visible — disable combo when use-theme is on
        self._use_theme_flock_check.setEnabled(enabled)
        self._bg_flock_theme_lbl.setVisible(use_theme_flock)
        self._bg_flock_inner_widget.setVisible(True)
        self._bg_flock_combo.setEnabled(enabled and not use_theme_flock)
        self.settings_changed.emit()

    def _on_bg_ambient_changed(self) -> None:
        was_themed = self._settings.get("use_theme_ambient", False)
        enabled = self._bg_ambient_check.isChecked()
        self._settings.set("bg_ambient_enabled", enabled)
        use_theme = self._use_theme_ambient_check.isChecked()
        self._settings.set("use_theme_ambient", use_theme)
        if use_theme:
            self._sync_use_theme_combos()
        else:
            if was_themed:
                idx = self._bg_ambient_combo.findData(self._settings.get("bg_ambient_type", "snow"))
                with QSignalBlocker(self._bg_ambient_combo):
                    self._bg_ambient_combo.setCurrentIndex(max(0, idx))
            ambient_type = self._bg_ambient_combo.currentData() or "snow"
            self._settings.set("bg_ambient_type", ambient_type)
        # item 1/4: inner widget stays visible — disable combo when use-theme is on
        self._use_theme_ambient_check.setEnabled(enabled)
        self._bg_ambient_theme_lbl.setVisible(use_theme)
        self._bg_ambient_inner_widget.setVisible(True)
        self._bg_ambient_combo.setEnabled(enabled and not use_theme)
        self.settings_changed.emit()

    def _on_notif_overlay_changed(self) -> None:
        """Persist notification overlay settings when toggles change (item 66)."""
        enabled = self._notif_overlay_check.isChecked()
        use_theme = self._use_theme_notif_check.isChecked()
        self._settings.set("notif_overlay_enabled", enabled)
        self._settings.set("use_theme_notif", use_theme)
        # Show/hide sub-settings
        self._notif_overlay_sub.setVisible(enabled)
        self._notif_theme_info_lbl.setVisible(use_theme)
        self.settings_changed.emit()

    def _on_custom_bg_changed(self) -> None:
        """Persist custom background settings when controls change (item 81)."""
        enabled = self._custom_bg_check.isChecked()
        use_theme = self._use_theme_bg_check.isChecked()
        path = self._custom_bg_path_edit.text().strip()
        self._settings.set("custom_bg_enabled", enabled)
        self._settings.set("use_theme_bg", use_theme)
        self._settings.set("custom_bg_path", path)
        if enabled and not use_theme and path:
            self._remember_recent_background(path)
        # Show/hide sub-settings
        self._custom_bg_sub.setVisible(enabled)
        self._custom_bg_file_row.setVisible(enabled and not use_theme)
        self._custom_bg_recent_row.setVisible(enabled and not use_theme)
        self._custom_bg_theme_info_lbl.setVisible(enabled and use_theme)
        self._custom_bg_path_edit.setEnabled(enabled and not use_theme)
        self._custom_bg_browse_btn.setEnabled(enabled and not use_theme)
        update_overlay = getattr(self, "_settings_bg_overlay", None)
        if update_overlay is not None:
            update_overlay.setGeometry(self.rect())
            update_overlay.lower()
        updater = getattr(self, "_update_settings_background_overlay", None)
        if callable(updater):
            updater(enabled, use_theme, path)
        self.settings_changed.emit()
