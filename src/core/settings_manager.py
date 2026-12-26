"""
Settings manager – persists all application settings using QSettings.

Settings are stored in an INI file next to the executable so they are easy
to find, back-up, and delete when testing.  When running from source the INI
file lands next to main.py; when frozen by PyInstaller it lands next to the
.exe when writable, otherwise in the per-user application data directory.
"""
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from PyQt6.QtCore import QSettings

from .app_paths import writable_app_directory
from .atomic_output import staged_output_path
from ..version import APP_INTERNAL_NAME, LEGACY_APP_IDENTIFIER

APP_NAME = LEGACY_APP_IDENTIFIER
ORG_NAME = "PandaTools"
logger = logging.getLogger(__name__)

# Default custom emoji used when none have been configured yet
DEFAULT_CUSTOM_EMOJI = "✨ ⭐ 💫"
SELECTIVE_ALPHA_UI_ZONE_COUNT = 7

UI_SCALE_PRESETS: tuple[tuple[str, str, float, str], ...] = (
    ("Micro", "Micro  (60%)", 0.60, "Smallest size — dense layouts and very high DPI screens."),
    ("Tiny", "Tiny  (70%)", 0.70, "Minimum size — tiny text and controls. For very small screens or ultra-high DPI."),
    ("Compact", "Compact  (85%)", 0.85, "Slightly smaller text and controls — useful on small or dense-DPI screens."),
    ("Normal", "Normal  (100%)", 1.00, "Default size. Best for most standard 1080p and larger displays."),
    ("Large", "Large  (115%)", 1.15, "Slightly larger — good for high-DPI displays or accessibility needs."),
    ("Extra Large", "Extra Large  (130%)", 1.30, "Large size. Great for 4K monitors or accessibility."),
    ("Huge", "Huge  (150%)", 1.50, "Maximum size. Very large text and controls — best for 4K or low-vision users."),
    ("Giant", "Giant  (175%)", 1.75, "Very large size — oversized controls for extremely large displays."),
)

_UI_SCALE_FACTORS = {key: factor for key, _label, factor, _tip in UI_SCALE_PRESETS}
_UI_SCALE_LABELS = {key: label for key, label, _factor, _tip in UI_SCALE_PRESETS}
_UI_SCALE_TIPS = {key: tip for key, _label, _factor, tip in UI_SCALE_PRESETS}

_CONVERTER_HISTORY_ITEM_LIMIT = 500
_CONVERTER_HISTORY_RESULTS_BYTE_LIMIT = 96 * 1024
_CONVERTER_HISTORY_FAILURES_BYTE_LIMIT = 32 * 1024
_CONVERTER_HISTORY_REASON_LIMIT = 512
_CONVERTER_HISTORY_DETAIL_LIMIT = 2048


def _is_valid_qcolor(value: str) -> bool:
    """Return True when *value* looks like a supported color string."""
    text = str(value).strip().lower()
    if not text:
        return False
    if text in {"black", "white", "red", "green", "blue", "gray", "grey", "transparent"}:
        return True
    if text.startswith("#"):
        hex_value = text[1:]
        if len(hex_value) in (3, 4):
            return all(ch in "0123456789abcdef" for ch in hex_value)
        if len(hex_value) in (6, 8):
            return all(ch in "0123456789abcdef" for ch in hex_value)
        return False
    if text.startswith("rgb(") and text.endswith(")"):
        parts = [part.strip() for part in text[4:-1].split(",")]
        return len(parts) == 3 and all(part.isdigit() and 0 <= int(part) <= 255 for part in parts)
    if text.startswith("rgba(") and text.endswith(")"):
        parts = [part.strip() for part in text[5:-1].split(",")]
        if len(parts) != 4:
            return False
        if not all(part.isdigit() and 0 <= int(part) <= 255 for part in parts[:3]):
            return False
        try:
            alpha = float(parts[3])
        except ValueError:
            return False
        return 0.0 <= alpha <= 1.0 or 0 <= alpha <= 255
    return False


def _json_name(expected_type: type | tuple[type, ...]) -> str:
    if isinstance(expected_type, tuple):
        return " or ".join(t.__name__ for t in expected_type)
    return expected_type.__name__


def _load_json_setting(raw: object, fallback, *, label: str, expected_type: type | tuple[type, ...]):
    if raw in ("", None):
        return fallback
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring malformed %s setting: %s", label, exc)
        return fallback
    if not isinstance(value, expected_type):
        logger.warning(
            "Ignoring malformed %s setting: expected %s, got %s",
            label,
            _json_name(expected_type),
            type(value).__name__,
        )
        return fallback
    return value


def _history_nonnegative_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _compact_converter_history_records(
    entry: dict,
    *,
    key: str,
    total_key: str,
    omitted_key: str,
    byte_limit: int,
    fallback_total: object = 0,
) -> None:
    if key not in entry:
        return
    raw_records = entry.get(key)
    records = raw_records if isinstance(raw_records, list) else []
    previous_omitted = _history_nonnegative_int(entry.get(omitted_key))
    total = max(
        len(records) + previous_omitted,
        _history_nonnegative_int(entry.get(total_key)),
        _history_nonnegative_int(fallback_total),
    )
    allowed_fields = (
        {"source", "working_source", "output", "output_format", "status", "reason", "detail"}
        if key == "results"
        else {"source", "source_label", "reason", "detail"}
    )
    compacted = []
    used_bytes = 2
    for raw_record in records[:_CONVERTER_HISTORY_ITEM_LIMIT]:
        if not isinstance(raw_record, dict):
            continue
        record = {
            field: str(value)
            for field, value in raw_record.items()
            if field in allowed_fields and value is not None
        }
        for field, limit in (
            ("reason", _CONVERTER_HISTORY_REASON_LIMIT),
            ("detail", _CONVERTER_HISTORY_DETAIL_LIMIT),
        ):
            value = record.get(field, "")
            if len(value) > limit:
                record[field] = value[:limit] + "… [truncated]"
        record_bytes = len(
            json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        ) + 1
        if used_bytes + record_bytes > byte_limit:
            continue
        compacted.append(record)
        used_bytes += record_bytes
    entry[key] = compacted
    entry[total_key] = total
    entry[omitted_key] = max(0, total - len(compacted))
    entry[f"{key}_text_truncated"] = sum(
        any(record.get(field, "").endswith("… [truncated]") for field in ("reason", "detail"))
        for record in compacted
    )


def get_ui_scale_presets() -> tuple[tuple[str, str, float, str], ...]:
    """Return the supported UI scale presets."""
    return UI_SCALE_PRESETS


def get_ui_scale_factor(scale_key: str) -> float:
    """Return the font-size multiplier for *scale_key*."""
    return _UI_SCALE_FACTORS.get(scale_key, 1.0)


def get_ui_scale_label(scale_key: str) -> str:
    """Return the menu label for *scale_key*."""
    return _UI_SCALE_LABELS.get(scale_key, scale_key)


def get_ui_scale_tip(scale_key: str) -> str:
    """Return the explanatory tip for *scale_key*."""
    return _UI_SCALE_TIPS.get(scale_key, "")


def _settings_ini_path() -> str:
    """Return the absolute path to the INI file that stores all settings.

    GUI acceptance mode uses a private, process-lifetime directory under its
    report output instead, including writes made during window teardown.

    Normal-launch priority:
    1. Next to the frozen executable (sys.frozen / PyInstaller).
    2. Next to main.py when running from source (three levels up from this
       file: src/core/settings_manager.py → src/core → src → project root).
    """
    if output_directory := os.environ.get("ALPHA_FIXER_GUI_ACCEPTANCE_OUT"):
        from .gui_acceptance import acceptance_settings_ini_path
        return acceptance_settings_ini_path(output_directory)
    if getattr(sys, "frozen", False):
        # Running as a PyInstaller bundle – place the INI next to the .exe
        exe_dir = os.path.dirname(sys.executable)
    else:
        # Running from source – project root is three directories above this file
        exe_dir = os.path.normpath(
            os.path.join(os.path.dirname(__file__), "..", "..")
        )
    directory = writable_app_directory(Path(exe_dir))
    settings_path = directory / f"{APP_NAME}.ini"
    if settings_path.exists() or not getattr(sys, "frozen", False):
        return str(settings_path)

    install_directory = Path(exe_dir)
    legacy_directory = install_directory.parent / LEGACY_APP_IDENTIFIER
    legacy_path = legacy_directory / f"{LEGACY_APP_IDENTIFIER}.ini"
    if (
        install_directory.name.casefold() == APP_INTERNAL_NAME.casefold()
        and legacy_directory != install_directory
        and legacy_path.is_file()
    ):
        if writable_app_directory(legacy_directory) == legacy_directory:
            return str(legacy_path)
        try:
            with staged_output_path(settings_path, overwrite=False) as staged:
                shutil.copyfile(legacy_path, staged)
                with open(staged, "rb+") as stream:
                    os.fsync(stream.fileno())
        except FileExistsError:
            pass
        except OSError:
            logger.warning(
                "Could not copy legacy portable preferences from %s",
                legacy_path,
                exc_info=True,
            )
            return str(legacy_path)
        if settings_path.is_file():
            return str(settings_path)
        return str(legacy_path)
    return str(settings_path)


class SettingsManager:
    """Central settings manager backed by QSettings."""

    _DEFAULT_THEME = {
        "name": "Panda Dark",
        "background": "#1a1a2e",
        "surface": "#16213e",
        "primary": "#0f3460",
        "accent": "#e94560",
        "text": "#eaeaea",
        "text_secondary": "#a0a0b0",
        "border": "#2a2a4a",
        "success": "#4caf50",
        "warning": "#ff9800",
        "error": "#f44336",
        "tab_selected": "#e94560",
        "button_bg": "#0f3460",
        "button_hover": "#e94560",
        "progress_bar": "#e94560",
        "input_bg": "#0d1b3e",
        "scrollbar": "#2a2a4a",
        "scrollbar_handle": "#e94560",
        "panda_white": "#f0f0f0",
        "panda_black": "#1a1a1a",
        "_effect": "panda",
    }

    _DEFAULTS = {
        "theme": "Panda Dark",
        "theme_data": json.dumps(_DEFAULT_THEME),
        # Sound
        "sound_enabled": False,
        "sound_volume": 50,           # 0–100 master volume
        "click_sound_path": "",
        "use_theme_sound": False,
        "sound_theme_preset": "",         # name of theme whose sounds to use (empty = follow active theme)
        "sound_manual_profile": "soft",   # click-sound profile used when use_theme_sound=False
        # Per-event sound toggles (all on by default when sound_enabled=True)
        "sound_success": True,
        "sound_error": True,
        "sound_unlock": True,
        "sound_file_add": True,
        "sound_preview": False,
        "sound_process_start": False,
        "sound_file_remove": False,
        "sound_theme_change": False,
        "sound_tab_switch": False,
        "sound_drag_enter": False,
        "sound_zone_paint": False,
        "sound_mask_copy": False,
        "sound_mask_paste": False,
        "sound_bat_screech": False,
        "sound_cat_meow": False,
        "sound_dog_bark": False,
        "sound_frog_croak": False,
        "sound_batch_done": False,
        # Cursor & trail
        "cursor_enabled": False,       # master toggle for custom cursor (off by default)
        "cursor": "Default",
        "use_theme_cursor": False,
        "cursor_anim_enabled": True,   # animate emoji cursors that have frame sequences
        "cursor_anim_used_once": False, # set True the first time cursor animation is enabled
        "trail_enabled": False,
        "trail_color": "#e94560",
        "trail_style": "dots",
        "use_theme_trail": False,
        "trail_enabled_once": False,  # set True the first time the trail is enabled
        "trail_length": 50,       # number of trail points kept (deque maxlen)
        "trail_fade_speed": 5,    # 1=slowest fade … 10=fastest fade
        "trail_intensity": 100,   # 10–100 % max trail opacity
        # Appearance
        "font_size": 10,
        "ui_scale": "Normal",          # Micro / Tiny / Compact / Normal / Large / Extra Large / Huge / Giant
        "btn_height": "Normal",
        "widget_spacing": "Normal",
        "border_radius": "Normal",
        "panel_padding": "Normal",
        "notif_overlay_enabled": True,
        "use_theme_notif": True,
        # History settings
        "history_max_entries": 50,      # Max history entries saved per tool
        "history_track_converter": True,          # Record Converter history
        "history_track_alpha": True,              # Record Alpha & RGBA Adjuster history
        "history_track_selective_alpha": True,    # Record Selective Alpha Tool history
        "history_track_gif_builder": True,        # Record GIF Builder history
        "history_track_video_builder": True,      # Record Video Builder history
        # Last-used state
        "last_input_dir": "",
        "last_output_dir": "",
        "last_alpha_preset": "",
        "last_converter_format": "PNG",
        "last_converter_quality": 90,
        "last_converter_dds_variant": "auto",
        # Batch options
        "batch_recursive": True,
        "output_suffix": "",
        "overwrite_originals": False,
        "converter_output_dir": "",
        "converter_recursive": True,
        "converter_keep_metadata": False,
        # Window geometry
        # Window geometry – default to 960×700 which fits comfortably on common
        # laptop displays (1366×768) as well as larger 1080p monitors while
        # staying above the 900×700 enforced minimum.
        "window_x": 80,
        "window_y": 60,
        "window_w": 960,
        "window_h": 700,
        "window_maximized": False,
        # Tooltip
        "tooltip_mode": "No Filter 🤬",
        "tooltip_mode_changed_once": False,
        "alpha_fix_done_once": False,
        "conversion_done_once": False,
        "theme_changed_once": False,   # set True the first time the user picks a different theme
        # Click effects
        "click_effects_enabled": False,
        "use_theme_effect": False,
        # Older versions used theme_data._effect as the active manual style;
        # their last-effect preference could be stale.
        "click_effect_manual_independent": False,
        # Master override for the visual-effects category.  When true, saved
        # individual effect preferences remain untouched but every decorative
        # effect is suppressed.
        "effects_disabled": False,
        # Custom emoji particles
        "custom_emoji": DEFAULT_CUSTOM_EMOJI,
        # Unlock flags
        "unlock_skeleton": False,
        "unlock_sakura": False,
        "unlock_ocean": False,
        "unlock_blood_moon": False,
        "unlock_ice_cave": False,
        "unlock_cyber_otter": False,
        "unlock_toxic_neon": False,
        "unlock_lava_cave": False,
        "unlock_sunset_beach": False,
        "unlock_midnight_forest": False,
        "unlock_candy_land": False,
        "unlock_zombie": False,
        "unlock_dragon_fire": False,
        "unlock_bubblegum": False,
        "unlock_thunder_storm": False,
        "unlock_rose_gold": False,
        "unlock_space_cat": False,
        "unlock_magic_mushroom": False,
        "unlock_abyssal_void": False,
        "unlock_spring_bloom": False,
        "unlock_gold_rush": False,
        "unlock_nebula": False,
        "total_clicks": 0,
        # Counters for alternative unlock paths
        "alpha_fixes_total": 0,
        "conversions_total": 0,
        # Tooltip visual style (separate from tooltip text mode)
        "tooltip_style": "Auto (follow theme)",
        # Animated banner SVGs / spinning emojis (off by default for performance)
        "animated_banner_enabled": False,
        # Banner animation style when animated_banner_enabled is True.
        # Valid values: "spin", "bounce", "shake", "pendulum", "pulse", "float", "flip", "orbit", "glitch".
        # (Note: "flock" has moved to Background Effects – see bg_flock_enabled.)
        "banner_anim_style": "spin",
        # When True the banner animation mode comes from the active theme's
        # _banner_anim key rather than the manual banner_anim_style setting.
        "banner_use_theme_anim": True,
        # Splash screen on startup (off by default)
        "show_splash_screen": False,
        # New hidden theme unlock flags
        "unlock_crystal_cave": False,
        "unlock_glitch": False,
        "unlock_wild_west": False,
        "unlock_pirate": False,
        "unlock_deep_space": False,
        "unlock_witchs_brew": False,
        "unlock_lava_lamp": False,
        "unlock_coral_reef": False,
        "unlock_storm_cloud": False,
        "unlock_golden_hour": False,
        "unlock_cat": False,
        "unlock_dog": False,
        "unlock_snake": False,
        "unlock_ghost": False,
        "unlock_slime": False,
        # Themes unlockable via easter-egg spots (Preset themes, so unlock
        # only controls whether the fanfare/banner fires on first discovery)
        "unlock_alien": False,
        "unlock_shark_bait": False,
        "unlock_noodle": False,
        "unlock_anime": False,
        "unlock_waifu": False,
        # ------------------------------------------------------------------
        # Button press animation settings
        # ------------------------------------------------------------------
        # Optional button-press decoration is off by default.
        "button_anim_enabled": False,
        # Animation style: "none", "press", "fall", "shake", "shatter", "bounce"
        "button_anim_style": "press",
        # When True the animation mode comes from the active theme's _button_anim key.
        "use_theme_button_anim": True,
        # ------------------------------------------------------------------
        # Background drip effects (independent of click effects)
        # ------------------------------------------------------------------
        # When True the drip overlay is active (off by default).
        "bg_drip_enabled": False,
        # Drip style: "blood" (gore red teardrops) or "water" (translucent cyan teardrops).
        "bg_drip_type": "blood",
        # When True the drip type is auto-selected based on the active theme.
        "use_theme_drip": False,
        # Background flock (independent animated flock of themed emoji)
        "bg_flock_enabled": False,
        "use_theme_flock": False,        # True → use theme icon emoji; False → use bg_flock_style
        "bg_flock_style": "bats",        # emoji key: bats/fairies/fish/butterflies/birds/stars/petals
        # Background ambient effect (independent ambient overlay)
        "bg_ambient_enabled": False,
        "bg_ambient_type": "none",   # snow/ember/sakura/stars/bubbles/neon/ghost/none
        "use_theme_ambient": False,  # True → auto-select ambient from active theme
        # Custom background media
        "custom_bg_enabled": False,
        "use_theme_bg": False,
        "custom_bg_path": "",
        # ------------------------------------------------------------------
        # Selective Alpha Tool settings
        # ------------------------------------------------------------------
        # Visible zone alpha values, defaulting to 128 each – 50% transparent.
        "sa_zone_alphas": json.dumps([128] * SELECTIVE_ALPHA_UI_ZONE_COUNT),
        # Custom zone overlay colors: list of [R,G,B,overlay_alpha] per zone.
        # Empty string = use built-in ZONE_COLORS palette.
        "sa_zone_colors": "",
        "sa_zone_output_enabled": json.dumps([True] * SELECTIVE_ALPHA_UI_ZONE_COUNT),
        "sa_zone_priorities": json.dumps([
            SELECTIVE_ALPHA_UI_ZONE_COUNT - index
            for index in range(SELECTIVE_ALPHA_UI_ZONE_COUNT)
        ]),
        # Brush and eraser sizes in pixels
        "sa_brush_size": 10,
        "sa_eraser_size": 10,
        "sa_brush_stabilization": 0,
        "sa_brush_symmetry": "none",
        "sa_refine_radius": 12,
        "sa_refine_threshold": 25,
        "sa_brush_hardness": 100,
        "sa_brush_opacity": 100,
        "sa_brush_flow": 100,
        "sa_brush_spacing": 25,
        "sa_brush_feather": 0,
        "sa_brush_presets": "[]",
        # Auto-correct (snap to edges) enabled
        "sa_autocorrect": False,
        # Show/hide zero-alpha highlight on canvas
        "sa_show_zero_alpha": False,
        # Show alpha value text at zone centroids on canvas
        "sa_show_alpha_labels": False,
        "sa_alpha_label_size": 10,
        "sa_alpha_label_background": False,
        "sa_alpha_label_selected_only": False,
        # Last-used drawing tool key
        "sa_last_tool": "freehand",
        # Whether to display text labels beside the Alpha Painter tool icons
        "sa_tool_labels": False,
        # Customizable keyboard shortcuts (item 20): JSON dict of {shortcut_id: key_sequence_str}
        "custom_shortcuts": "{}",
        # Hold-click effects (item 48)
        "hold_effects_enabled": False,
        "hold_effects_key": "bubble",    # "bubble" | "blood" | "shake"
        "use_theme_hold_effects": False,
        # Alpha preview helpers
        "alpha_preview_highlight": False,
        "alpha_preview_detect_atlas": False,
    }

    def __init__(self):
        self._qs = QSettings(_settings_ini_path(), QSettings.Format.IniFormat)

    # ------------------------------------------------------------------
    # Generic helpers
    # ------------------------------------------------------------------

    def get(self, key, fallback=None):
        default = fallback if fallback is not None else self._DEFAULTS.get(key)
        val = self._qs.value(key, default)
        # QSettings may return strings for bool/int; cast accordingly
        if isinstance(default, bool):
            if isinstance(val, str):
                val = val.lower() in ("true", "1", "yes")
            else:
                val = bool(val)
        elif isinstance(default, int):
            try:
                val = int(val)
            except (TypeError, ValueError):
                val = default
        return val

    def set(self, key, value):
        self._qs.setValue(key, value)
        # Intentionally do not call _qs.sync() here: syncing after every
        # individual write causes disk I/O on every click and every settings
        # widget interaction, producing severe lag and crash-like
        # unresponsiveness.  QSettings syncs automatically when the
        # application exits and can also be called explicitly on quit.

    def sync(self) -> None:
        """Flush all pending settings writes to disk.

        Design note on sync strategy:
        - ``set()`` deliberately does **not** call ``_qs.sync()`` because
          ``set()`` is invoked on every click and every widget interaction;
          syncing there would cause per-click disk I/O and noticeable lag.
        - Important mutation methods (``save_named_theme``,
          ``save_custom_presets``, ``add_converter_history``, etc.) call
          ``_qs.sync()`` individually to protect user data from crash-induced
          data loss.  Those are infrequent, deliberate user actions, so the
          disk-I/O cost is acceptable.
        - This method handles the final close-time flush to persist any
          remaining in-flight changes (e.g., UI preferences updated through
          ``set()``) before the application exits.
        """
        self._qs.sync()

    def get_custom_shortcuts(self) -> dict[str, str]:
        """Return the persisted custom-shortcut override map."""
        raw = self.get("custom_shortcuts", "{}")
        try:
            data = json.loads(raw) if raw else {}
        except (json.JSONDecodeError, TypeError) as exc:
            logger.warning("Ignoring malformed custom_shortcuts setting: %s", exc)
            return {}
        if not isinstance(data, dict):
            logger.warning(
                "Ignoring malformed custom_shortcuts setting: expected dict, got %s",
                type(data).__name__,
            )
            return {}
        return data

    def get_shortcut_binding(self, shortcut_id: str, default: str) -> str:
        """Return the current key sequence string for *shortcut_id*."""
        value = self.get_custom_shortcuts().get(shortcut_id, default)
        return value if isinstance(value, str) and value else default

    def set_shortcut_binding(self, shortcut_id: str, key_sequence: str,
                             default: str) -> None:
        """Persist *key_sequence* for *shortcut_id* or clear it if default."""
        custom = self.get_custom_shortcuts()
        if key_sequence == default:
            custom.pop(shortcut_id, None)
        else:
            custom[shortcut_id] = key_sequence
        self.set("custom_shortcuts", json.dumps(custom))

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------

    @classmethod
    def _normalize_theme(cls, data: dict, name: str | None = None) -> dict:
        theme = {**cls._DEFAULT_THEME, **data}
        for key, default in cls._DEFAULT_THEME.items():
            value = theme[key]
            if key == "name":
                if not isinstance(value, str) or not value.strip():
                    theme[key] = name or default
            elif not key.startswith("_"):
                if not isinstance(value, str) or not _is_valid_qcolor(value):
                    theme[key] = default
        for key in list(theme):
            if key.startswith("_") and not isinstance(theme[key], str):
                if key in cls._DEFAULT_THEME:
                    theme[key] = cls._DEFAULT_THEME[key]
                else:
                    del theme[key]
        if "_trail_color" in theme and not _is_valid_qcolor(theme["_trail_color"]):
            del theme["_trail_color"]
        if name is not None:
            theme["name"] = name
        return theme

    def get_theme(self) -> dict:
        raw = self.get("theme_data", json.dumps(self._DEFAULT_THEME))
        data = _load_json_setting(raw, {}, label="theme_data", expected_type=dict)
        # Merge with defaults so all required keys are always present, even if
        # the stored theme was saved by an older app version.
        return self._normalize_theme(data) if data else dict(self._DEFAULT_THEME)

    def set_theme(self, theme_dict: dict):
        self.set("theme_data", json.dumps(theme_dict))

    # ------------------------------------------------------------------
    # Named custom themes
    # ------------------------------------------------------------------

    def _saved_theme_records(self) -> dict:
        raw = self._qs.value("saved_themes", "{}")
        return _load_json_setting(raw, {}, label="saved_themes", expected_type=dict)

    def get_saved_themes(self) -> dict:
        """Return usable themes without rewriting malformed records on disk."""
        return {
            name: self._normalize_theme(theme, name=name)
            for name, theme in self._saved_theme_records().items()
            if isinstance(theme, dict)
        }

    def save_named_theme(self, name: str, theme: dict) -> None:
        saved = self._saved_theme_records()
        saved[name] = theme
        self._qs.setValue("saved_themes", json.dumps(saved))
        self._qs.sync()

    def delete_named_theme(self, name: str) -> bool:
        saved = self._saved_theme_records()
        if name in saved:
            del saved[name]
            self._qs.setValue("saved_themes", json.dumps(saved))
            self._qs.sync()
            return True
        return False

    # ------------------------------------------------------------------
    # Alpha presets
    # ------------------------------------------------------------------

    def get_custom_presets(self) -> list:
        raw = self._qs.value("custom_presets", "[]")
        # Protect callers that call .insert() / .append() on the result
        return _load_json_setting(raw, [], label="custom_presets", expected_type=list)

    def save_custom_presets(self, presets: list):
        self._qs.setValue("custom_presets", json.dumps(presets))
        self._qs.sync()

    # ------------------------------------------------------------------
    # Converter history
    # ------------------------------------------------------------------

    def get_converter_history(self) -> list:
        raw = self._qs.value("converter_history", "[]")
        return _load_json_setting(raw, [], label="converter_history", expected_type=list)

    def add_converter_history(self, entry: dict, max_entries: int = 50):
        history = self.get_converter_history()
        bounded_entry = dict(entry)
        _compact_converter_history_records(
            bounded_entry,
            key="results",
            total_key="results_total",
            omitted_key="results_omitted",
            byte_limit=_CONVERTER_HISTORY_RESULTS_BYTE_LIMIT,
            fallback_total=bounded_entry.get("file_count", 0),
        )
        _compact_converter_history_records(
            bounded_entry,
            key="failure_details",
            total_key="failure_details_total",
            omitted_key="failure_details_omitted",
            byte_limit=_CONVERTER_HISTORY_FAILURES_BYTE_LIMIT,
        )
        history.insert(0, bounded_entry)
        for existing in history[1:]:
            if not isinstance(existing, dict):
                continue
            _compact_converter_history_records(
                existing,
                key="results",
                total_key="results_total",
                omitted_key="results_omitted",
                byte_limit=_CONVERTER_HISTORY_RESULTS_BYTE_LIMIT,
                fallback_total=existing.get("file_count", 0),
            )
            _compact_converter_history_records(
                existing,
                key="failure_details",
                total_key="failure_details_total",
                omitted_key="failure_details_omitted",
                byte_limit=_CONVERTER_HISTORY_FAILURES_BYTE_LIMIT,
            )
        # Per-tool limit takes priority over global limit when > 0 (item 8)
        per_tool = int(self.get("history_max_entries_converter", 0))
        limit = per_tool if per_tool > 0 else int(self.get("history_max_entries", max_entries))
        history = history[:limit]
        self._qs.setValue("converter_history", json.dumps(history))
        self._qs.sync()

    # ------------------------------------------------------------------
    # Alpha & RGBA Adjuster history
    # ------------------------------------------------------------------

    def get_alpha_history(self) -> list:
        raw = self._qs.value("alpha_history", "[]")
        return _load_json_setting(raw, [], label="alpha_history", expected_type=list)

    def add_alpha_history(self, entry: dict, max_entries: int = 50):
        history = self.get_alpha_history()
        history.insert(0, entry)
        # Per-tool limit takes priority over global limit when > 0 (item 8)
        per_tool = int(self.get("history_max_entries_alpha", 0))
        limit = per_tool if per_tool > 0 else int(self.get("history_max_entries", max_entries))
        history = history[:limit]
        self._qs.setValue("alpha_history", json.dumps(history))
        self._qs.sync()

    def clear_converter_history(self) -> None:
        """Erase all converter history entries."""
        self._qs.setValue("converter_history", "[]")
        self._qs.sync()

    def clear_alpha_history(self) -> None:
        """Erase all alpha-fixer history entries."""
        self._qs.setValue("alpha_history", "[]")
        self._qs.sync()

    # ------------------------------------------------------------------
    # Selective Alpha Tool processing history
    # ------------------------------------------------------------------

    def get_selective_alpha_history(self) -> list:
        raw = self._qs.value("selective_alpha_history", "[]")
        return _load_json_setting(raw, [], label="selective_alpha_history", expected_type=list)

    def add_selective_alpha_history(self, entry: dict, max_entries: int = 50):
        history = self.get_selective_alpha_history()
        history.insert(0, entry)
        # Per-tool limit takes priority over global limit when > 0 (item 8)
        per_tool = int(self.get("history_max_entries_selective_alpha", 0))
        limit = per_tool if per_tool > 0 else int(self.get("history_max_entries", max_entries))
        history = history[:limit]
        self._qs.setValue("selective_alpha_history", json.dumps(history))
        self._qs.sync()

    def clear_selective_alpha_history(self) -> None:
        """Erase all selective-alpha history entries."""
        self._qs.setValue("selective_alpha_history", "[]")
        self._qs.sync()

    # ------------------------------------------------------------------
    # GIF Builder history (item 74)
    # ------------------------------------------------------------------

    def get_gif_builder_history(self) -> list:
        raw = self._qs.value("gif_builder_history", "[]")
        return _load_json_setting(raw, [], label="gif_builder_history", expected_type=list)

    def add_gif_builder_history(self, entry: dict, max_entries: int = 50):
        if not self.get("history_track_gif_builder", True):
            return
        history = self.get_gif_builder_history()
        history.insert(0, entry)
        per_tool = int(self.get("history_max_entries_gif_builder", 0))
        limit = per_tool if per_tool > 0 else int(self.get("history_max_entries", max_entries))
        history = history[:limit]
        self._qs.setValue("gif_builder_history", json.dumps(history))
        self._qs.sync()

    def clear_gif_builder_history(self) -> None:
        self._qs.setValue("gif_builder_history", "[]")
        self._qs.sync()

    # ------------------------------------------------------------------
    # Video Builder history (item 74)
    # ------------------------------------------------------------------

    def get_video_builder_history(self) -> list:
        raw = self._qs.value("video_builder_history", "[]")
        return _load_json_setting(raw, [], label="video_builder_history", expected_type=list)

    def add_video_builder_history(self, entry: dict, max_entries: int = 50):
        if not self.get("history_track_video_builder", True):
            return
        history = self.get_video_builder_history()
        history.insert(0, entry)
        per_tool = int(self.get("history_max_entries_video_builder", 0))
        limit = per_tool if per_tool > 0 else int(self.get("history_max_entries", max_entries))
        history = history[:limit]
        self._qs.setValue("video_builder_history", json.dumps(history))
        self._qs.sync()

    def clear_video_builder_history(self) -> None:
        self._qs.setValue("video_builder_history", "[]")
        self._qs.sync()

    # ------------------------------------------------------------------
    # Selective Alpha Tool settings
    # ------------------------------------------------------------------

    def get_sa_zone_alphas(self) -> list[int]:
        """Return the zone alpha values as a list of ints (0-255), up to NUM_ZONES."""
        raw = self._qs.value(
            "sa_zone_alphas",
            self._DEFAULTS["sa_zone_alphas"],
        )
        try:
            data = _load_json_setting(raw, [], label="sa_zone_alphas", expected_type=list)
            if data:
                result = [max(0, min(255, int(v))) for v in data[:SELECTIVE_ALPHA_UI_ZONE_COUNT]]
                if len(result) < SELECTIVE_ALPHA_UI_ZONE_COUNT:
                    result += [128] * (SELECTIVE_ALPHA_UI_ZONE_COUNT - len(result))
                return result
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring malformed sa_zone_alphas setting: %s", exc)
        return [128] * SELECTIVE_ALPHA_UI_ZONE_COUNT

    def set_sa_zone_alphas(self, alphas: list[int]) -> None:
        """Persist the visible zone alpha values."""
        self._qs.setValue("sa_zone_alphas", json.dumps(
            [max(0, min(255, int(v))) for v in alphas]
        ))

    # ------------------------------------------------------------------
    # Custom zone colors  (R, G, B, overlay_alpha) per zone
    # ------------------------------------------------------------------

    def get_sa_zone_colors(self) -> list[list[int]] | None:
        """Return persisted zone overlay colors as list of [R,G,B,A] lists.

        Returns *None* when no custom colors have been saved, signalling the
        caller to fall back to the built-in ZONE_COLORS palette.
        """
        raw = self._qs.value("sa_zone_colors", "")
        if not raw:
            return None
        try:
            data = _load_json_setting(raw, None, label="sa_zone_colors", expected_type=list)
            if isinstance(data, list) and 1 <= len(data) <= 40 and all(isinstance(c, list) and len(c) == 4 for c in data):
                return [[max(0, min(255, int(v))) for v in c] for c in data]
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring malformed sa_zone_colors setting: %s", exc)
        return None

    def set_sa_zone_colors(self, colors: list[list[int]]) -> None:
        """Persist zone overlay colors as [[R,G,B,A], …]."""
        self._qs.setValue("sa_zone_colors", json.dumps(
            [[max(0, min(255, int(v))) for v in c] for c in colors]
        ))

    def reset_all(self) -> None:
        """Erase every setting and reset to factory defaults.

        Useful for testing/debugging: removes all unlock flags, click counts,
        history, and UI preferences so easter eggs can be re-triggered.
        Equivalent to deleting the active settings INI file.
        """
        self._qs.clear()
        self._qs.sync()

    def reset_unlocks_only(self) -> None:
        """Reset only unlock flags, click counter, and first-use flags.

        Preserves all other preferences (theme, sound, trail, cursor, etc.)
        so the user can test easter-egg triggers without losing their setup.
        """
        _unlock_keys = [k for k in self._DEFAULTS if k.startswith("unlock_")]
        _progress_keys = [k for k in self._DEFAULTS if k in (
            "total_clicks", "alpha_fixes_total", "conversions_total",
            "alpha_fix_done_once", "conversion_done_once",
            "theme_changed_once", "cursor_anim_used_once",
            "trail_enabled_once", "tooltip_mode_changed_once",
        )]
        for key in _unlock_keys + _progress_keys:
            self._qs.setValue(key, self._DEFAULTS[key])
        self._qs.sync()

    # ------------------------------------------------------------------
    # Export / import all settings to a JSON file
    # ------------------------------------------------------------------

    _IMPORT_INTEGER_RANGES = {
        "sound_volume": (0, 100),
        "trail_length": (10, 200),
        "trail_fade_speed": (1, 10),
        "trail_intensity": (10, 100),
        "font_size": (8, 24),
        "history_max_entries": (10, 5000),
        "history_max_entries_converter": (0, 5000),
        "history_max_entries_alpha": (0, 5000),
        "history_max_entries_selective_alpha": (0, 5000),
        "history_max_entries_gif_builder": (0, 5000),
        "history_max_entries_video_builder": (0, 5000),
        "last_converter_quality": (1, 100),
        "sa_brush_size": (1, 200),
        "sa_eraser_size": (1, 200),
        "sa_brush_stabilization": (0, 10),
        "sa_refine_radius": (1, 64),
        "sa_refine_threshold": (1, 100),
        "sa_brush_hardness": (0, 100),
        "sa_brush_opacity": (0, 100),
        "sa_brush_flow": (1, 100),
        "sa_brush_spacing": (1, 100),
        "sa_brush_feather": (0, 100),
        "sa_alpha_label_size": (8, 24),
    }

    EXPORT_KEYS = [
        "theme", "theme_data", "saved_themes",
        # Sound settings
        "sound_enabled", "sound_volume", "click_sound_path", "use_theme_sound",
        "sound_theme_preset", "sound_manual_profile",
        "sound_success", "sound_error", "sound_unlock", "sound_file_add",
        "sound_preview", "sound_process_start", "sound_file_remove",
        "sound_theme_change", "sound_tab_switch", "sound_drag_enter",
        "sound_zone_paint", "sound_mask_copy", "sound_mask_paste",
        "sound_bat_screech", "sound_cat_meow", "sound_dog_bark",
        "sound_frog_croak", "sound_batch_done",
        "cursor_enabled", "cursor", "use_theme_cursor", "cursor_anim_enabled", "trail_enabled", "trail_color", "trail_style", "use_theme_trail",
        "trail_length", "trail_fade_speed", "trail_intensity",
        "font_size", "ui_scale", "history_max_entries",
        "btn_height", "widget_spacing", "border_radius", "panel_padding",
        "history_max_entries_converter", "history_max_entries_alpha",
        "history_max_entries_selective_alpha", "history_max_entries_gif_builder",
        "history_max_entries_video_builder",
        "history_track_converter", "history_track_alpha",
        "history_track_selective_alpha", "history_track_gif_builder", "history_track_video_builder",
        "notif_overlay_enabled", "use_theme_notif", "custom_shortcuts",
        "hold_effects_enabled", "hold_effects_key", "use_theme_hold_effects",
        "last_trail_style_pref", "last_effect_key_pref", "last_cursor_key_pref",
        "last_sound_profile_pref", "last_btn_anim_pref",
        "click_effects_enabled", "use_theme_effect", "click_effect_manual_independent",
        "effects_disabled", "tooltip_mode", "tooltip_style",
        "bg_drip_enabled", "bg_drip_type", "use_theme_drip",
        "bg_flock_enabled", "use_theme_flock", "bg_flock_style",
        "bg_ambient_enabled", "bg_ambient_type", "use_theme_ambient",
        "custom_bg_enabled", "use_theme_bg", "custom_bg_path",
        "animated_banner_enabled", "banner_anim_style", "banner_use_theme_anim",
        "show_splash_screen",
        "button_anim_enabled", "button_anim_style", "use_theme_button_anim",
        "custom_emoji",
        "batch_recursive", "output_suffix", "overwrite_originals",
        "converter_output_dir", "converter_recursive", "converter_keep_metadata",
        "last_alpha_preset", "last_converter_format", "last_converter_quality",
        "last_converter_dds_variant",
        "custom_presets",
        # Selective Alpha Tool
        "sa_zone_alphas", "sa_zone_colors", "sa_brush_size", "sa_eraser_size",
        "sa_brush_stabilization",
        "sa_brush_symmetry", "sa_refine_radius", "sa_refine_threshold",
        "sa_brush_hardness", "sa_brush_opacity", "sa_brush_flow",
        "sa_brush_spacing", "sa_brush_feather", "sa_brush_presets",
        "sa_zone_output_enabled", "sa_zone_priorities",
        "sa_autocorrect", "sa_show_zero_alpha", "sa_show_alpha_labels",
        "sa_alpha_label_size", "sa_alpha_label_background", "sa_alpha_label_selected_only",
        "sa_last_tool", "sa_tool_labels",
    ]

    def export_settings(self, path: str) -> None:
        """Atomically write a subset of settings to *path* as JSON."""
        data = {}
        for key in self.EXPORT_KEYS:
            val = self._qs.value(key, None)
            if val is not None:
                data[key] = val
        with staged_output_path(path, preserve_existing_mode=True) as staged_path, \
                open(staged_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    @classmethod
    def _validate_backup_theme(cls, theme: dict, label: str) -> None:
        if not isinstance(theme, dict):
            raise ValueError(f"Invalid theme preference: {label} (expected an object)")
        for field, value in theme.items():
            if field == "name":
                valid = isinstance(value, str) and bool(value.strip())
            elif field.startswith("_"):
                valid = isinstance(value, str)
                if field == "_trail_color":
                    valid = valid and _is_valid_qcolor(value)
            elif field in cls._DEFAULT_THEME:
                valid = isinstance(value, str) and _is_valid_qcolor(value)
            else:
                continue
            if not valid:
                raise ValueError(f"Invalid theme preference: {label}.{field}")

    @classmethod
    def _validate_backup_presets(cls, data) -> None:
        from .presets import AlphaPreset

        if not isinstance(data, list):
            raise ValueError("Invalid custom_presets (expected a list)")
        for index, record in enumerate(data):
            label = f"custom_presets[{index}]"
            if not isinstance(record, dict):
                raise ValueError(f"Invalid {label} (expected an object)")
            if not isinstance(record.get("name"), str) or not record["name"].strip():
                raise ValueError(f"Invalid {label}.name (expected a non-empty name)")
            if not isinstance(record.get("description"), str):
                raise ValueError(f"Invalid {label}.description (expected text)")
            for field in ("builtin", "invert", "binary_cut"):
                if field in record and not isinstance(record[field], bool):
                    raise ValueError(f"Invalid {label}.{field} (expected a boolean)")
            for field in ("clamp_min", "clamp_max", "alpha_value"):
                value = record.get(field)
                if value is not None and type(value) not in (int, str):
                    raise ValueError(f"Invalid {label}.{field} (expected an integer)")
            try:
                preset = AlphaPreset.from_dict(record)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"Invalid {label} (unusable alpha range)") from None
            for field in ("clamp_min", "clamp_max", "threshold"):
                value = getattr(preset, field)
                if type(value) is not int or not 0 <= value <= 255:
                    raise ValueError(f"Invalid {label}.{field} (expected an integer 0–255)")

    @classmethod
    def _validate_backup_structure(cls, key: str, value: str) -> None:
        if key not in ("custom_shortcuts", "sa_zone_alphas", "sa_zone_colors",
                       "sa_zone_output_enabled", "sa_zone_priorities",
                       "theme_data", "saved_themes", "custom_presets",
                       "sa_brush_presets"):
            return
        # Empty shortcut maps, saved themes and zone colors mean "use defaults".
        if not value and key in (
                "custom_shortcuts", "sa_zone_colors", "saved_themes",
                "custom_presets", "sa_brush_presets"):
            return
        try:
            data = json.loads(value)
        except ValueError:
            raise ValueError(f"Invalid JSON preference: {key}") from None
        if key == "custom_presets":
            cls._validate_backup_presets(data)
            return
        if key == "sa_brush_presets":
            allowed = {
                "size": (1, 200), "eraser_size": (1, 200),
                "stabilization": (0, 10), "hardness": (0, 100),
                "opacity": (0, 100), "flow": (1, 100),
                "spacing": (1, 100), "feather": (0, 100),
            }
            if not isinstance(data, list) or len(data) > 24:
                raise ValueError("Invalid brush presets (expected at most 24)")
            names = set()
            for record in data:
                if (not isinstance(record, dict)
                        or not isinstance(record.get("name"), str)
                        or not record["name"].strip()
                        or len(record["name"]) > 40
                        or not isinstance(record.get("values"), dict)):
                    raise ValueError("Invalid brush preset record")
                folded_name = record["name"].casefold()
                if folded_name in names:
                    raise ValueError("Duplicate brush preset name")
                names.add(folded_name)
                values = record["values"]
                if (not values or set(values) - allowed.keys()
                        or any(type(value) is not int
                               or not allowed[field][0] <= value <= allowed[field][1]
                               for field, value in values.items())):
                    raise ValueError("Invalid brush preset values")
            return
        if key == "theme_data":
            cls._validate_backup_theme(data, key)
            return
        if key == "saved_themes":
            if not isinstance(data, dict):
                raise ValueError(f"Invalid theme preference: {key} (expected an object)")
            for name, theme in data.items():
                if not name.strip():
                    raise ValueError(f"Invalid theme preference: {key} (empty theme name)")
                cls._validate_backup_theme(theme, f"{key}[{name}]")
            return
        if key == "custom_shortcuts":
            if not isinstance(data, dict) or not all(
                isinstance(binding, str) for binding in data.values()
            ):
                raise ValueError(f"Invalid shortcut map: {key} (expected text bindings)")
            return
        if key in ("sa_zone_output_enabled", "sa_zone_priorities"):
            if not isinstance(data, list) or not 1 <= len(data) <= 40:
                raise ValueError(f"Invalid zone preference: {key} (expected 1–40 zones)")
            if key == "sa_zone_output_enabled":
                if not all(isinstance(enabled, bool) for enabled in data):
                    raise ValueError(f"Invalid zone preference: {key} (expected boolean flags)")
            elif not all(type(priority) is int and 1 <= priority <= 40
                         for priority in data):
                raise ValueError(f"Invalid zone preference: {key} (expected priorities 1–40)")
            return
        if not isinstance(data, list) or not 1 <= len(data) <= 40:
            raise ValueError(f"Invalid zone preference: {key} (expected 1–40 zones)")
        rows = data if key == "sa_zone_colors" else [data]
        for row in rows:
            if not isinstance(row, list) or (key == "sa_zone_colors" and len(row) != 4):
                raise ValueError(f"Invalid zone preference: {key} (expected RGBA rows)")
            for component in row:
                if type(component) not in (int, str):
                    raise ValueError(f"Invalid zone preference: {key} (expected integers 0–255)")
                try:
                    number = int(component)
                except ValueError:
                    raise ValueError(f"Invalid zone preference: {key} (expected integers 0–255)") from None
                if not 0 <= number <= 255:
                    raise ValueError(f"Invalid zone preference: {key} (expected integers 0–255)")

    def import_settings(self, path: str) -> list[str]:
        """
        Load settings from a JSON file exported by export_settings().
        Returns a list of keys that were imported.
        Raises OSError on file-read failure, json.JSONDecodeError if the
        file contains invalid JSON syntax, or ValueError if the JSON root
        is not an object (dict) or a recognized preference has an invalid type
        or is outside its supported numeric range.
        All recognized values are validated before any preferences are changed.
        """
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError(
                f"Settings file must contain a JSON object, "
                f"got {type(data).__name__!r} instead."
            )
        validated = {}
        for key in self.EXPORT_KEYS:
            if key in data:
                value = data[key]
                default = self._DEFAULTS.get(key, "")
                if key.startswith("history_max_entries_"):
                    default = 0
                if isinstance(default, bool):
                    if isinstance(value, str):
                        normalized = value.lower()
                        if normalized not in ("true", "false", "1", "0", "yes", "no"):
                            raise ValueError(f"Invalid boolean preference: {key}")
                        value = normalized in ("true", "1", "yes")
                    elif type(value) is int and value in (0, 1):
                        value = bool(value)
                    elif not isinstance(value, bool):
                        raise ValueError(f"Invalid boolean preference: {key}")
                elif isinstance(default, int):
                    if isinstance(value, str):
                        try:
                            value = int(value)
                        except ValueError:
                            raise ValueError(f"Invalid integer preference: {key}") from None
                    elif type(value) is not int:
                        raise ValueError(f"Invalid integer preference: {key}")
                    # QSettings stores integer variants as signed 64-bit values.
                    if not -(2**63) <= value < 2**63:
                        raise ValueError(f"Integer preference out of range: {key}")
                    if key in self._IMPORT_INTEGER_RANGES:
                        minimum, maximum = self._IMPORT_INTEGER_RANGES[key]
                        if not minimum <= value <= maximum:
                            raise ValueError(
                                f"Integer preference out of range: {key} "
                                f"(expected {minimum}–{maximum}, got {value})"
                            )
                elif not isinstance(value, str):
                    raise ValueError(f"Invalid text preference: {key}")
                if isinstance(value, str):
                    self._validate_backup_structure(key, value)
                validated[key] = value
        for key, value in validated.items():
            self._qs.setValue(key, value)
        if ("theme_data" in validated
                and "click_effect_manual_independent" not in validated
                and ("use_theme_effect" in validated or "last_effect_key_pref" in validated)):
            self._qs.setValue("click_effect_manual_independent", False)
        self._qs.sync()
        return list(validated)
