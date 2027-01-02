"""
Theme engine – generates Qt stylesheets from a theme dictionary
and provides helper utilities.
"""
from typing import Optional

try:
    from ..version import APP_DISPLAY_NAME
except Exception:
    try:
        from src.version import APP_DISPLAY_NAME  # type: ignore[no-redef]
    except Exception:
        APP_DISPLAY_NAME = "FORMATOMANCER"

_LEGACY_APP_BANNER = "Alpha & RGBA Adjuster  |  File Converter"


def _brand_banner(text: str) -> str:
    return text.replace(_LEGACY_APP_BANNER, APP_DISPLAY_NAME)


_NAMED_COLORS = {
    "black": (0, 0, 0, 255),
    "white": (255, 255, 255, 255),
    "red": (255, 0, 0, 255),
    "green": (0, 128, 0, 255),
    "blue": (0, 0, 255, 255),
    "gray": (128, 128, 128, 255),
    "grey": (128, 128, 128, 255),
    "transparent": (0, 0, 0, 0),
}


def _parse_color(value) -> tuple[int, int, int, int]:
    """Parse a Qt-style color string into RGBA components."""
    if isinstance(value, (tuple, list)) and len(value) in (3, 4):
        channels = [max(0, min(255, int(channel))) for channel in value]
        if len(channels) == 3:
            channels.append(255)
        return tuple(channels)  # type: ignore[return-value]

    text = str(value).strip().lower()
    if text in _NAMED_COLORS:
        return _NAMED_COLORS[text]
    if text.startswith("rgba(") and text.endswith(")"):
        parts = [part.strip() for part in text[5:-1].split(",")]
        if len(parts) == 4:
            r, g, b = (max(0, min(255, int(part))) for part in parts[:3])
            alpha_text = parts[3]
            alpha = float(alpha_text)
            if alpha <= 1:
                a = int(round(max(0.0, min(1.0, alpha)) * 255))
            else:
                a = max(0, min(255, int(alpha)))
            return r, g, b, a
    if text.startswith("rgb(") and text.endswith(")"):
        parts = [part.strip() for part in text[4:-1].split(",")]
        if len(parts) == 3:
            r, g, b = (max(0, min(255, int(part))) for part in parts)
            return r, g, b, 255
    if text.startswith("#"):
        hex_value = text[1:]
        if len(hex_value) in (3, 4):
            expanded = "".join(ch * 2 for ch in hex_value)
            hex_value = expanded
        if len(hex_value) == 6:
            hex_value = "ff" + hex_value
        if len(hex_value) == 8:
            alpha = int(hex_value[0:2], 16)
            red = int(hex_value[2:4], 16)
            green = int(hex_value[4:6], 16)
            blue = int(hex_value[6:8], 16)
            return red, green, blue, alpha
    raise ValueError(f"Unsupported color value: {value!r}")


def _to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _luminance(value) -> float:
    r, g, b, _ = _parse_color(value)
    channels = (r / 255.0, g / 255.0, b / 255.0)
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def get_theme_hold_effect(theme: dict) -> str:
    """Resolve the hold-click style shared by settings and the runtime."""
    effect = theme.get("_effect", "default")
    if effect == "gore":
        return "blood"
    if effect in ("bat", "goth"):
        return "shake"
    return "bubble"


# Default panda-themed dark palette
DEFAULT_THEME = {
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
    "panda_white": "#f0f0f0",
    "panda_black": "#1a1a1a",
    "progress_bar": "#e94560",
    "input_bg": "#0d1b3e",
    "scrollbar": "#2a2a4a",
    "scrollbar_handle": "#e94560",
    "_effect": "panda",
    "_cursor": "Pointing Hand",
    "_trail_color": "#e94560",
    "_banner_anim": "spin",
    "_button_anim": "press",
    "_trail": "dots",
}

LIGHT_THEME = {
    "name": "Panda Light",
    "background": "#f5f5f5",
    "surface": "#ffffff",
    "primary": "#3d5a80",
    "accent": "#e94560",
    "text": "#1a1a2e",
    "text_secondary": "#555577",
    "border": "#c8c8d8",
    "success": "#2e7d32",
    "warning": "#e65100",
    "error": "#c62828",
    "tab_selected": "#e94560",
    "button_bg": "#3d5a80",
    "button_hover": "#e94560",
    "panda_white": "#ffffff",
    "panda_black": "#1a1a1a",
    "progress_bar": "#e94560",
    "input_bg": "#e8eaf6",
    "scrollbar": "#c8c8d8",
    "scrollbar_handle": "#e94560",
    "_effect": "panda",
    "_cursor": "Pointing Hand",
    "_trail_color": "#e94560",
    "_banner_anim": "spin",
    "_button_anim": "press",
    "_trail": "dots",
}

NEON_THEME = {
    "name": "Neon Panda",
    "background": "#0d0d0d",
    "surface": "#111111",
    "primary": "#1a003a",
    "accent": "#00ff88",
    "text": "#e0ffe0",
    "text_secondary": "#80c080",
    "border": "#003322",
    "success": "#00ff88",
    "warning": "#ffdd00",
    "error": "#ff3355",
    "tab_selected": "#00ff88",
    "button_bg": "#1a003a",
    "button_hover": "#00ff88",
    "panda_white": "#e0ffe0",
    "panda_black": "#0d0d0d",
    "progress_bar": "#00ff88",
    "input_bg": "#050505",
    "scrollbar": "#111111",
    "scrollbar_handle": "#00ff88",
    "_effect": "neon",
    "_cursor": "emoji:⚡",
    "_trail_color": "#00ff88",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "plasma",
}

GORE_THEME = {
    "name": "Gore",
    "background": "#1a0000",
    "surface": "#2b0000",
    "primary": "#4a0000",
    "accent": "#cc0000",
    "text": "#ffcccc",
    "text_secondary": "#aa6666",
    "border": "#660000",
    "success": "#228822",
    "warning": "#cc5500",
    "error": "#ff0000",
    "tab_selected": "#cc0000",
    "button_bg": "#4a0000",
    "button_hover": "#cc0000",
    "panda_white": "#ffcccc",
    "panda_black": "#1a0000",
    "progress_bar": "#cc0000",
    "input_bg": "#220000",
    "scrollbar": "#330000",
    "scrollbar_handle": "#cc0000",
    "_effect": "gore",
    "_cursor": "emoji:💀",
    "_trail_color": "#cc0000",
    "_banner_anim": "drip",
    "_button_anim": "shatter",
    "_trail": "dots",
}

BAT_THEME = {
    "name": "Bat Cave",
    "background": "#0a0a1a",
    "surface": "#10102a",
    "primary": "#1e003a",
    "accent": "#7b2dff",
    "text": "#ddddf0",
    "text_secondary": "#8888bb",
    "border": "#2a1a4a",
    "success": "#44aa77",
    "warning": "#cc8800",
    "error": "#ff3366",
    "tab_selected": "#7b2dff",
    "button_bg": "#1e003a",
    "button_hover": "#7b2dff",
    "panda_white": "#ddddf0",
    "panda_black": "#0a0a1a",
    "progress_bar": "#7b2dff",
    "input_bg": "#08081a",
    "scrollbar": "#1a1a2e",
    "scrollbar_handle": "#7b2dff",
    "_effect": "bat",
    "_cursor": "emoji:🦇",
    "_trail_color": "#7b2dff",
    "_banner_anim": "flock",
    "_button_anim": "fall",
    "_trail": "comet",
    "_flock": "bats",
}

RAINBOW_THEME = {
    "name": "Rainbow Chaos",
    "background": "#ff00ff",
    "surface": "#ff88ff",
    "primary": "#ff44cc",
    "accent": "#ffff00",
    "text": "#1a001a",
    "text_secondary": "#550055",
    "border": "#ff00cc",
    "success": "#00ff88",
    "warning": "#ff8800",
    "error": "#ff0000",
    "tab_selected": "#ffff00",
    "button_bg": "#ff44cc",
    "button_hover": "#ffff00",
    "panda_white": "#ffffff",
    "panda_black": "#1a001a",
    "progress_bar": "#00ffff",
    "input_bg": "#ff66ff",
    "scrollbar": "#ff44cc",
    "scrollbar_handle": "#ffff00",
    "_effect": "rainbow",
    "_cursor": "emoji:🌈",
    "_trail_color": "#ffff00",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "rainbow",
}

OTTER_THEME = {
    "name": "Otter Cove",
    "background": "#1a1206",
    "surface": "#2e1f09",
    "primary": "#4a3210",
    "accent": "#e8a040",
    "text": "#f0e8d0",
    "text_secondary": "#c0a880",
    "border": "#6a4820",
    "success": "#4caf50",
    "warning": "#ff9800",
    "error": "#f44336",
    "tab_selected": "#e8a040",
    "button_bg": "#4a3210",
    "button_hover": "#e8a040",
    "panda_white": "#f0e8d0",
    "panda_black": "#1a1206",
    "progress_bar": "#e8a040",
    "input_bg": "#120c04",
    "scrollbar": "#2e1f09",
    "scrollbar_handle": "#e8a040",
    "_effect": "otter",
    "_cursor": "emoji:🤘",
    "_trail": "noodle",
    "_trail_color": "#e8a040",
    "_banner_anim": "bounce",
    "_button_anim": "press",
}

GALAXY_THEME = {
    "name": "Galaxy",
    "background": "#03030f",
    "surface": "#070720",
    "primary": "#0d0d3a",
    "accent": "#4477ff",
    "text": "#e0e8ff",
    "text_secondary": "#8090cc",
    "border": "#1a1a60",
    "success": "#00ddaa",
    "warning": "#ffcc00",
    "error": "#ff4477",
    "tab_selected": "#4477ff",
    "button_bg": "#0d0d3a",
    "button_hover": "#4477ff",
    "panda_white": "#e0e8ff",
    "panda_black": "#03030f",
    "progress_bar": "#4477ff",
    "input_bg": "#020210",
    "scrollbar": "#070720",
    "scrollbar_handle": "#4477ff",
    "_effect": "galaxy",
    "_cursor": "emoji:🌟",
    "_trail_color": "#4477ff",
    "_banner_anim": "flock",
    "_button_anim": "fall",
    "_trail": "comet",
    "_flock": "stars",
}

GALAXY_OTTER_THEME = {
    "name": "Galaxy Otter",
    "background": "#04030f",
    "surface": "#0f0820",
    "primary": "#1a1040",
    "accent": "#a06aff",
    "text": "#ece0f8",
    "text_secondary": "#9080b0",
    "border": "#2a1a50",
    "success": "#44ddaa",
    "warning": "#ffaa44",
    "error": "#ff4477",
    "tab_selected": "#a06aff",
    "button_bg": "#1a1040",
    "button_hover": "#a06aff",
    "panda_white": "#ece0f8",
    "panda_black": "#04030f",
    "progress_bar": "#a06aff",
    "input_bg": "#030210",
    "scrollbar": "#0f0820",
    "scrollbar_handle": "#a06aff",
    "_effect": "galaxy_otter",
    "_cursor": "emoji:🤘",
    "_flock": "stars",
    "_trail": "comet",
    "_trail_color": "#a06aff",
    "_banner_anim": "orbit",
    "_button_anim": "bounce",
}

GOTH_THEME = {
    "name": "Goth",
    "background": "#0a0a0a",
    "surface": "#111111",
    "primary": "#1a001a",
    "accent": "#8800aa",
    "text": "#e8d8ee",
    "text_secondary": "#aa88bb",
    "border": "#330033",
    "success": "#336633",
    "warning": "#664400",
    "error": "#cc0044",
    "tab_selected": "#8800aa",
    "button_bg": "#1a001a",
    "button_hover": "#8800aa",
    "panda_white": "#e8d8ee",
    "panda_black": "#0a0a0a",
    "progress_bar": "#8800aa",
    "input_bg": "#080808",
    "scrollbar": "#111111",
    "scrollbar_handle": "#8800aa",
    "_effect": "goth",
    "_cursor": "emoji:💀",
    "_trail_color": "#8800aa",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "smoke",
}

VOLCANO_THEME = {
    "name": "Volcano",
    "background": "#1a0800",
    "surface": "#2a1000",
    "primary": "#3a1800",
    "accent": "#ff4400",
    "text": "#ffddcc",
    "text_secondary": "#cc8866",
    "border": "#6a2800",
    "success": "#559933",
    "warning": "#ff8800",
    "error": "#ff1100",
    "tab_selected": "#ff4400",
    "button_bg": "#3a1800",
    "button_hover": "#ff6600",
    "panda_white": "#ffddcc",
    "panda_black": "#1a0800",
    "progress_bar": "#ff5500",
    "input_bg": "#120500",
    "scrollbar": "#2a1000",
    "scrollbar_handle": "#ff4400",
    "_effect": "fire",
    "_cursor": "emoji:🌋",
    "_trail_color": "#ff4400",
    "_banner_anim": "shake",
    "_button_anim": "shatter",
    "_trail": "comet",
}

ARCTIC_THEME = {
    "name": "Arctic",
    "background": "#030d1a",
    "surface": "#071525",
    "primary": "#0d2040",
    "accent": "#44aaff",
    "text": "#e8f4ff",
    "text_secondary": "#88aabb",
    "border": "#1a3a5a",
    "success": "#33ddaa",
    "warning": "#aaccff",
    "error": "#ff4488",
    "tab_selected": "#44aaff",
    "button_bg": "#0d2040",
    "button_hover": "#66ccff",
    "panda_white": "#e8f4ff",
    "panda_black": "#030d1a",
    "progress_bar": "#44aaff",
    "input_bg": "#020810",
    "scrollbar": "#071525",
    "scrollbar_handle": "#44aaff",
    "_effect": "ice",
    "_cursor": "emoji:❄",
    "_trail_color": "#44aaff",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "sparkle",
}

# Hidden / unlockable themes  (not shown in normal selector until unlocked)
SECRET_SKELETON_THEME = {
    "name": "Secret Skeleton",
    "background": "#ffffff",
    "surface": "#f0f0f0",
    "primary": "#dddddd",
    "accent": "#1a1a1a",
    "text": "#1a1a1a",
    "text_secondary": "#444444",
    "border": "#cccccc",
    "success": "#336633",
    "warning": "#886600",
    "error": "#990000",
    "tab_selected": "#1a1a1a",
    "button_bg": "#dddddd",
    "button_hover": "#1a1a1a",
    "panda_white": "#ffffff",
    "panda_black": "#1a1a1a",
    "progress_bar": "#1a1a1a",
    "input_bg": "#f8f8f8",
    "scrollbar": "#dddddd",
    "scrollbar_handle": "#1a1a1a",
    "_effect": "goth",
    "_cursor": "emoji:💀",
    "_trail_color": "#1a1a1a",
    "_unlock": "skeleton",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "smoke",
}

SECRET_SAKURA_THEME = {
    "name": "Secret Sakura",
    "background": "#1a0810",
    "surface": "#2a1020",
    "primary": "#3d1530",
    "accent": "#ff6699",
    "text": "#ffe8f4",
    "text_secondary": "#cc88aa",
    "border": "#6a2045",
    "success": "#88cc88",
    "warning": "#ffcc88",
    "error": "#ff4477",
    "tab_selected": "#ff6699",
    "button_bg": "#3d1530",
    "button_hover": "#ff88bb",
    "panda_white": "#ffe8f4",
    "panda_black": "#1a0810",
    "progress_bar": "#ff6699",
    "input_bg": "#120510",
    "scrollbar": "#2a1020",
    "scrollbar_handle": "#ff6699",
    "_effect": "sakura",
    "_cursor": "emoji:🌸",
    "_trail_color": "#ff6699",
    "_unlock": "sakura",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "sakura",
    "_flock": "petals",
}

FAIRY_THEME = {
    "name": "Fairy Garden",
    "background": "#0d0022",
    "surface": "#160038",
    "primary": "#2a0055",
    "accent": "#dd44ff",
    "text": "#f8e8ff",
    "text_secondary": "#cc99ee",
    "border": "#5500aa",
    "success": "#88ffcc",
    "warning": "#ffdd88",
    "error": "#ff55aa",
    "tab_selected": "#dd44ff",
    "button_bg": "#2a0055",
    "button_hover": "#dd44ff",
    "panda_white": "#f8e8ff",
    "panda_black": "#0d0022",
    "progress_bar": "#dd44ff",
    "input_bg": "#08001a",
    "scrollbar": "#160038",
    "scrollbar_handle": "#dd44ff",
    "_effect": "fairy",
    "_cursor": "emoji:🪄",
    "_trail_color": "#ffccee",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
    "_flock": "fairies",
}

SECRET_DEEP_OCEAN_THEME = {
    "name": "Deep Ocean",
    "background": "#020d1a",
    "surface": "#051828",
    "primary": "#082840",
    "accent": "#00d4ff",
    "text": "#b0f0ff",
    "text_secondary": "#5aa8c0",
    "border": "#0a3a55",
    "success": "#00ffaa",
    "warning": "#ffdd00",
    "error": "#ff4488",
    "tab_selected": "#00d4ff",
    "button_bg": "#082840",
    "button_hover": "#00d4ff",
    "panda_white": "#b0f0ff",
    "panda_black": "#020d1a",
    "progress_bar": "#00d4ff",
    "input_bg": "#010810",
    "scrollbar": "#051828",
    "scrollbar_handle": "#00d4ff",
    "_effect": "ocean",
    "_cursor": "emoji:🦑",
    "_trail_color": "#00d4ff",
    "_unlock": "ocean",
    "_banner_anim": "bounce",
    "_button_anim": "fall",
    "_trail": "wave",
    "_flock": "fish",
}

PRESET_THEMES = {
    "Panda Dark": DEFAULT_THEME,
    "Panda Light": LIGHT_THEME,
    "Neon Panda": NEON_THEME,
    "Gore": GORE_THEME,
    "Bat Cave": BAT_THEME,
    "Rainbow Chaos": RAINBOW_THEME,
    "Otter Cove": OTTER_THEME,
    "Galaxy": GALAXY_THEME,
    "Galaxy Otter": GALAXY_OTTER_THEME,
    "Goth": GOTH_THEME,
    "Volcano": VOLCANO_THEME,
    "Arctic": ARCTIC_THEME,
    "Fairy Garden": FAIRY_THEME,
}

# ---------------------------------------------------------------------------
# New preset themes
# ---------------------------------------------------------------------------

MERMAID_THEME = {
    "name": "Mermaid",
    "background": "#050f1a",
    "surface": "#0a1e2e",
    "primary": "#0d2c40",
    "accent": "#00ccaa",
    "text": "#ccffee",
    "text_secondary": "#66ddbb",
    "border": "#0a3344",
    "success": "#00cc88",
    "warning": "#ffcc44",
    "error": "#ff4488",
    "tab_selected": "#00ccaa",
    "button_bg": "#0d2c40",
    "button_hover": "#00ccaa",
    "panda_white": "#ccffee",
    "panda_black": "#050f1a",
    "progress_bar": "#00ccaa",
    "input_bg": "#040d16",
    "scrollbar": "#0a1e2e",
    "scrollbar_handle": "#00ccaa",
    "_effect": "mermaid",
    "_cursor": "emoji:🧜",
    "_trail_color": "#00ccaa",
    "_banner_anim": "bounce",
    "_button_anim": "fall",
    "_trail": "wave",
    "_flock": "fish",
}

SHARK_BAIT_THEME = {
    "name": "Shark Bait",
    "background": "#020c18",
    "surface": "#041828",
    "primary": "#062040",
    "accent": "#1177cc",
    "text": "#aaddff",
    "text_secondary": "#5599bb",
    "border": "#0a2244",
    "success": "#1199aa",
    "warning": "#cc8800",
    "error": "#cc1133",
    "tab_selected": "#1177cc",
    "button_bg": "#062040",
    "button_hover": "#1177cc",
    "panda_white": "#aaddff",
    "panda_black": "#020c18",
    "progress_bar": "#1177cc",
    "input_bg": "#010810",
    "scrollbar": "#041828",
    "scrollbar_handle": "#1177cc",
    "_effect": "shark",
    "_cursor": "emoji:🦈",
    "_trail_color": "#1177cc",
    "_banner_anim": "drip",
    "_button_anim": "bite",
    "_trail": "wave",
    # No _flock: the "shark" effect already spawns its own shark-fin background
    # animation (_SharkFin).  Having both _flock:"sharks" and _SharkFin active
    # simultaneously produced two overlapping shark effects (item 32).
}

ALIEN_THEME = {
    "name": "Alien",
    "background": "#030a04",
    "surface": "#071a08",
    "primary": "#0a240d",
    "accent": "#00ff88",
    "text": "#ccffdd",
    "text_secondary": "#44cc66",
    "border": "#0a3010",
    "success": "#00ff88",
    "warning": "#aaff00",
    "error": "#ff2255",
    "tab_selected": "#00ff88",
    "button_bg": "#0a240d",
    "button_hover": "#00ff88",
    "panda_white": "#ccffdd",
    "panda_black": "#030a04",
    "progress_bar": "#00ff88",
    "input_bg": "#020804",
    "scrollbar": "#071a08",
    "scrollbar_handle": "#00ff88",
    "_effect": "alien",
    "_cursor": "emoji:🛸",
    "_trail_color": "#00ff88",
    "_banner_anim": "bounce",
    "_button_anim": "abduct",
    "_trail": "sparkle",
}

PRESET_THEMES.update({
    "Mermaid": MERMAID_THEME,
    "Shark Bait": SHARK_BAIT_THEME,
    "Alien": ALIEN_THEME,
})

# ---------------------------------------------------------------------------
# Noodle theme (dangling noodle cursor, ribbon trail)
# ---------------------------------------------------------------------------

NOODLE_THEME = {
    "name": "Noodle",
    "background": "#1a1200",
    "surface": "#2a1e00",
    "primary": "#3d2d00",
    "accent": "#ffdd44",
    "text": "#fff8cc",
    "text_secondary": "#ccaa44",
    "border": "#554400",
    "success": "#88cc44",
    "warning": "#ff9900",
    "error": "#ff4422",
    "tab_selected": "#ffdd44",
    "button_bg": "#3d2d00",
    "button_hover": "#ffdd44",
    "panda_white": "#fff8cc",
    "panda_black": "#1a1200",
    "progress_bar": "#ffdd44",
    "input_bg": "#140e00",
    "scrollbar": "#2a1e00",
    "scrollbar_handle": "#ffdd44",
    "_effect": "noodle",
    "_cursor": "emoji:🍜",
    "_trail_color": "#ffdd44",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "noodle",
}

# ---------------------------------------------------------------------------
# Pancake theme (pancake cursor, syrup drip ribbon trail)
# ---------------------------------------------------------------------------

PANCAKE_THEME = {
    "name": "Pancake",
    "background": "#1a0e00",
    "surface": "#2e1800",
    "primary": "#3d2200",
    "accent": "#d4860a",
    "text": "#ffecc0",
    "text_secondary": "#cc9944",
    "border": "#663300",
    "success": "#88bb33",
    "warning": "#ffaa22",
    "error": "#cc3300",
    "tab_selected": "#d4860a",
    "button_bg": "#3d2200",
    "button_hover": "#d4860a",
    "panda_white": "#ffecc0",
    "panda_black": "#1a0e00",
    "progress_bar": "#d4860a",
    "input_bg": "#110900",
    "scrollbar": "#2e1800",
    "scrollbar_handle": "#d4860a",
    "_effect": "default",
    "_cursor": "emoji:🥞",
    "_trail_color": "#d4860a",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "ribbon",
}

PRESET_THEMES.update({
    "Noodle": NOODLE_THEME,
    "Pancake": PANCAKE_THEME,
})

SECRET_BLOOD_MOON_THEME = {
    "name": "Blood Moon",
    "background": "#110005",
    "surface": "#1e0008",
    "primary": "#300010",
    "accent": "#cc1133",
    "text": "#ffcccc",
    "text_secondary": "#aa5566",
    "border": "#550015",
    "success": "#994422",
    "warning": "#cc6600",
    "error": "#ff0033",
    "tab_selected": "#cc1133",
    "button_bg": "#300010",
    "button_hover": "#cc1133",
    "panda_white": "#ffcccc",
    "panda_black": "#110005",
    "progress_bar": "#cc1133",
    "input_bg": "#0a0003",
    "scrollbar": "#1e0008",
    "scrollbar_handle": "#cc1133",
    "_effect": "gore",
    "_cursor": "emoji:🩸",
    "_trail_color": "#cc1133",
    "_unlock": "blood_moon",
    "_banner_anim": "drip",
    "_button_anim": "shatter",
    "_trail": "dots",
}

SECRET_ICE_CAVE_THEME = {
    "name": "Ice Cave",
    "background": "#020a14",
    "surface": "#061828",
    "primary": "#0d2a40",
    "accent": "#88ddff",
    "text": "#ddf8ff",
    "text_secondary": "#6699bb",
    "border": "#1a4060",
    "success": "#44ddaa",
    "warning": "#ffcc44",
    "error": "#ff4488",
    "tab_selected": "#88ddff",
    "button_bg": "#0d2a40",
    "button_hover": "#88ddff",
    "panda_white": "#ddf8ff",
    "panda_black": "#020a14",
    "progress_bar": "#88ddff",
    "input_bg": "#010810",
    "scrollbar": "#061828",
    "scrollbar_handle": "#88ddff",
    "_unlock": "ice_cave",
    "_effect": "ice",
    "_cursor": "emoji:❄",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "sparkle",
    "_trail_color": "#88ddff",
}

SECRET_CYBER_OTTER_THEME = {
    "name": "Cyber Otter",
    "background": "#030d18",
    "surface": "#071a2e",
    "primary": "#0a2840",
    "accent": "#00ffcc",
    "text": "#ccfff8",
    "text_secondary": "#44aaaa",
    "border": "#0f3a55",
    "success": "#00ffaa",
    "warning": "#ffdd00",
    "error": "#ff4488",
    "tab_selected": "#00ffcc",
    "button_bg": "#0a2840",
    "button_hover": "#00ffcc",
    "panda_white": "#ccfff8",
    "panda_black": "#030d18",
    "progress_bar": "#00ffcc",
    "input_bg": "#020b14",
    "scrollbar": "#071a2e",
    "scrollbar_handle": "#00ffcc",
    "_effect": "sparkle",
    "_cursor": "emoji:🦦",
    "_trail_color": "#00ffcc",
    "_unlock": "cyber_otter",
    "_banner_anim": "bounce",
    "_button_anim": "fall",
    "_trail": "sparkle",
}

SECRET_TOXIC_NEON_THEME = {
    "name": "Toxic Neon",
    "background": "#050a00",
    "surface": "#0a1400",
    "primary": "#142000",
    "accent": "#aaff00",
    "text": "#ddffaa",
    "text_secondary": "#88aa44",
    "border": "#2a4400",
    "success": "#66ff33",
    "warning": "#ffee00",
    "error": "#ff3300",
    "tab_selected": "#aaff00",
    "button_bg": "#142000",
    "button_hover": "#aaff00",
    "panda_white": "#ddffaa",
    "panda_black": "#050a00",
    "progress_bar": "#aaff00",
    "input_bg": "#030700",
    "scrollbar": "#0a1400",
    "scrollbar_handle": "#aaff00",
    "_effect": "neon",
    "_cursor": "emoji:☢",
    "_trail_color": "#aaff00",
    "_unlock": "toxic_neon",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "plasma",
}

SECRET_LAVA_CAVE_THEME = {
    "name": "Lava Cave",
    "background": "#0f0400",
    "surface": "#1e0800",
    "primary": "#2e1000",
    "accent": "#ff6600",
    "text": "#ffd4aa",
    "text_secondary": "#aa6633",
    "border": "#551f00",
    "success": "#dd9900",
    "warning": "#ffcc00",
    "error": "#ff2200",
    "tab_selected": "#ff6600",
    "button_bg": "#2e1000",
    "button_hover": "#ff6600",
    "panda_white": "#ffd4aa",
    "panda_black": "#0f0400",
    "progress_bar": "#ff6600",
    "input_bg": "#0a0300",
    "scrollbar": "#1e0800",
    "scrollbar_handle": "#ff6600",
    "_unlock": "lava_cave",
    "_effect": "fire",
    "_cursor": "emoji:🌋",
    "_banner_anim": "shake",
    "_button_anim": "shatter",
    "_trail": "comet",
    "_trail_color": "#ff6600",
}

SECRET_SUNSET_BEACH_THEME = {
    "name": "Sunset Beach",
    "background": "#110a00",
    "surface": "#1e1200",
    "primary": "#2e1c00",
    "accent": "#ff9944",
    "text": "#ffeecc",
    "text_secondary": "#cc8844",
    "border": "#553300",
    "success": "#88cc44",
    "warning": "#ffcc00",
    "error": "#ff4422",
    "tab_selected": "#ff9944",
    "button_bg": "#2e1c00",
    "button_hover": "#ff9944",
    "panda_white": "#ffeecc",
    "panda_black": "#110a00",
    "progress_bar": "#ff9944",
    "input_bg": "#0c0800",
    "scrollbar": "#1e1200",
    "scrollbar_handle": "#ff9944",
    "_unlock": "sunset_beach",
    "_effect": "ocean",
    "_cursor": "emoji:🌅",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "wave",
    "_trail_color": "#ff9944",
}

SECRET_MIDNIGHT_FOREST_THEME = {
    "name": "Midnight Forest",
    "background": "#020a04",
    "surface": "#05140a",
    "primary": "#082010",
    "accent": "#44cc66",
    "text": "#aaffcc",
    "text_secondary": "#447755",
    "border": "#0f3320",
    "success": "#44ff88",
    "warning": "#aacc00",
    "error": "#ff4444",
    "tab_selected": "#44cc66",
    "button_bg": "#082010",
    "button_hover": "#44cc66",
    "panda_white": "#aaffcc",
    "panda_black": "#020a04",
    "progress_bar": "#44cc66",
    "input_bg": "#010703",
    "scrollbar": "#05140a",
    "scrollbar_handle": "#44cc66",
    "_effect": "fairy",
    "_cursor": "emoji:🌲",
    "_trail_color": "#44cc66",
    "_unlock": "midnight_forest",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
}

HIDDEN_THEMES = {
    "Secret Skeleton": SECRET_SKELETON_THEME,
    "Secret Sakura": SECRET_SAKURA_THEME,
    "Deep Ocean": SECRET_DEEP_OCEAN_THEME,
    "Blood Moon": SECRET_BLOOD_MOON_THEME,
    "Ice Cave": SECRET_ICE_CAVE_THEME,
    "Cyber Otter": SECRET_CYBER_OTTER_THEME,
    "Toxic Neon": SECRET_TOXIC_NEON_THEME,
    "Lava Cave": SECRET_LAVA_CAVE_THEME,
    "Sunset Beach": SECRET_SUNSET_BEACH_THEME,
    "Midnight Forest": SECRET_MIDNIGHT_FOREST_THEME,
}

# ---------------------------------------------------------------------------
# Extra hidden themes (unlocked at higher click milestones 1250–5000)
# ---------------------------------------------------------------------------

SECRET_CANDY_LAND_THEME = {
    "name": "Candy Land",
    "background": "#1a0020",
    "surface": "#2a0030",
    "primary": "#380040",
    "accent": "#ff55bb",
    "text": "#ffddff",
    "text_secondary": "#cc77cc",
    "border": "#550044",
    "success": "#ff88cc",
    "warning": "#ffcc00",
    "error": "#ff2255",
    "tab_selected": "#ff55bb",
    "button_bg": "#380040",
    "button_hover": "#ff55bb",
    "panda_white": "#ffddff",
    "panda_black": "#1a0020",
    "progress_bar": "#ff55bb",
    "input_bg": "#120015",
    "scrollbar": "#2a0030",
    "scrollbar_handle": "#ff55bb",
    "_effect": "rainbow",
    "_cursor": "emoji:🍭",
    "_trail_color": "#ff55bb",
    "_unlock": "candy_land",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
}

SECRET_ZOMBIE_THEME = {
    "name": "Zombie Apocalypse",
    "background": "#0a0f00",
    "surface": "#111800",
    "primary": "#1a2200",
    "accent": "#55cc00",
    "text": "#bbff44",
    "text_secondary": "#557722",
    "border": "#223300",
    "success": "#66ff00",
    "warning": "#aacc00",
    "error": "#ff4444",
    "tab_selected": "#55cc00",
    "button_bg": "#1a2200",
    "button_hover": "#55cc00",
    "panda_white": "#bbff44",
    "panda_black": "#0a0f00",
    "progress_bar": "#55cc00",
    "input_bg": "#070c00",
    "scrollbar": "#111800",
    "scrollbar_handle": "#55cc00",
    "_effect": "gore",
    "_cursor": "emoji:🧟",
    "_trail_color": "#55cc00",
    "_unlock": "zombie",
    "_banner_anim": "drip",
    "_button_anim": "shatter",
    "_trail": "dots",
}

SECRET_DRAGON_THEME = {
    "name": "Dragon Fire",
    "background": "#110500",
    "surface": "#1e0a00",
    "primary": "#2e1000",
    "accent": "#ff6600",
    "text": "#ffcc88",
    "text_secondary": "#cc7733",
    "border": "#441500",
    "success": "#ff9900",
    "warning": "#ffcc00",
    "error": "#ff2200",
    "tab_selected": "#ff6600",
    "button_bg": "#2e1000",
    "button_hover": "#ff6600",
    "panda_white": "#ffcc88",
    "panda_black": "#110500",
    "progress_bar": "#ff6600",
    "input_bg": "#0c0400",
    "scrollbar": "#1e0a00",
    "scrollbar_handle": "#ff6600",
    "_effect": "fire",
    "_cursor": "emoji:🐉",
    "_trail_color": "#ff6600",
    "_unlock": "dragon_fire",
    "_banner_anim": "shake",
    "_button_anim": "shatter",
    "_trail": "comet",
}

SECRET_BUBBLEGUM_THEME = {
    "name": "Bubblegum",
    "background": "#140020",
    "surface": "#220030",
    "primary": "#300045",
    "accent": "#ff77ff",
    "text": "#ffccff",
    "text_secondary": "#cc88cc",
    "border": "#440055",
    "success": "#ff99ff",
    "warning": "#ffee44",
    "error": "#ff2255",
    "tab_selected": "#ff77ff",
    "button_bg": "#300045",
    "button_hover": "#ff77ff",
    "panda_white": "#ffccff",
    "panda_black": "#140020",
    "progress_bar": "#ff77ff",
    "input_bg": "#0e0018",
    "scrollbar": "#220030",
    "scrollbar_handle": "#ff77ff",
    "_effect": "fairy",
    "_cursor": "emoji:🫧",
    "_trail_color": "#ff77ff",
    "_unlock": "bubblegum",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "wave",
}

SECRET_THUNDER_THEME = {
    "name": "Thunder Storm",
    "background": "#080810",
    "surface": "#101020",
    "primary": "#181830",
    "accent": "#aaaaff",
    "text": "#ccccff",
    "text_secondary": "#7777cc",
    "border": "#222244",
    "success": "#88aaff",
    "warning": "#ffcc44",
    "error": "#ff4444",
    "tab_selected": "#aaaaff",
    "button_bg": "#181830",
    "button_hover": "#aaaaff",
    "panda_white": "#ccccff",
    "panda_black": "#080810",
    "progress_bar": "#aaaaff",
    "input_bg": "#05050c",
    "scrollbar": "#101020",
    "scrollbar_handle": "#aaaaff",
    "_effect": "neon",
    "_cursor": "emoji:⚡",
    "_trail_color": "#aaaaff",
    "_unlock": "thunder_storm",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "plasma",
}

SECRET_ROSE_GOLD_THEME = {
    "name": "Rose Gold",
    "background": "#160808",
    "surface": "#221210",
    "primary": "#301818",
    "accent": "#cc7766",
    "text": "#ffddcc",
    "text_secondary": "#bb8877",
    "border": "#442222",
    "success": "#cc9977",
    "warning": "#ffcc44",
    "error": "#ff4444",
    "tab_selected": "#cc7766",
    "button_bg": "#301818",
    "button_hover": "#cc7766",
    "panda_white": "#ffddcc",
    "panda_black": "#160808",
    "progress_bar": "#cc7766",
    "input_bg": "#100606",
    "scrollbar": "#221210",
    "scrollbar_handle": "#cc7766",
    "_effect": "sakura",
    "_cursor": "emoji:🌹",
    "_trail_color": "#cc7766",
    "_unlock": "rose_gold",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "sakura",
}

SECRET_SPACE_CAT_THEME = {
    "name": "Space Cat",
    "background": "#050510",
    "surface": "#0a0a20",
    "primary": "#100f30",
    "accent": "#ff99ff",
    "text": "#ffccff",
    "text_secondary": "#cc88cc",
    "border": "#220044",
    "success": "#aa77ff",
    "warning": "#ffaa44",
    "error": "#ff4488",
    "tab_selected": "#ff99ff",
    "button_bg": "#100f30",
    "button_hover": "#ff99ff",
    "panda_white": "#ffccff",
    "panda_black": "#050510",
    "progress_bar": "#ff99ff",
    "input_bg": "#03030c",
    "scrollbar": "#0a0a20",
    "scrollbar_handle": "#ff99ff",
    "_effect": "galaxy",
    "_cursor": "emoji:🐱",
    "_trail_color": "#ff99ff",
    "_unlock": "space_cat",
    "_banner_anim": "flock",
    "_button_anim": "fall",
    "_trail": "sparkle",
}

SECRET_MUSHROOM_THEME = {
    "name": "Magic Mushroom",
    "background": "#0a0514",
    "surface": "#140a22",
    "primary": "#1e1030",
    "accent": "#ff5599",
    "text": "#ffccee",
    "text_secondary": "#cc7799",
    "border": "#330033",
    "success": "#88ff44",
    "warning": "#ffcc00",
    "error": "#ff2255",
    "tab_selected": "#ff5599",
    "button_bg": "#1e1030",
    "button_hover": "#ff5599",
    "panda_white": "#ffccee",
    "panda_black": "#0a0514",
    "progress_bar": "#ff5599",
    "input_bg": "#07030e",
    "scrollbar": "#140a22",
    "scrollbar_handle": "#ff5599",
    "_effect": "rainbow",
    "_cursor": "emoji:🍄",
    "_trail_color": "#ff5599",
    "_unlock": "magic_mushroom",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
}

SECRET_ABYSSAL_THEME = {
    "name": "Abyssal Void",
    "background": "#000000",
    "surface": "#050505",
    "primary": "#0a0a0a",
    "accent": "#5500aa",
    "text": "#9966ff",
    "text_secondary": "#553388",
    "border": "#220044",
    "success": "#7744cc",
    "warning": "#884400",
    "error": "#aa0044",
    "tab_selected": "#5500aa",
    "button_bg": "#0a0a0a",
    "button_hover": "#5500aa",
    "panda_white": "#9966ff",
    "panda_black": "#000000",
    "progress_bar": "#5500aa",
    "input_bg": "#000000",
    "scrollbar": "#050505",
    "scrollbar_handle": "#5500aa",
    "_effect": "goth",
    "_cursor": "emoji:🕳",
    "_trail_color": "#5500aa",
    "_unlock": "abyssal_void",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "smoke",
}

SECRET_SPRING_THEME = {
    "name": "Spring Bloom",
    "background": "#051205",
    "surface": "#0a1e0a",
    "primary": "#102a10",
    "accent": "#88dd44",
    "text": "#ccffcc",
    "text_secondary": "#66aa44",
    "border": "#1a4410",
    "success": "#88ff44",
    "warning": "#ffcc22",
    "error": "#ff4444",
    "tab_selected": "#88dd44",
    "button_bg": "#102a10",
    "button_hover": "#88dd44",
    "panda_white": "#ccffcc",
    "panda_black": "#051205",
    "progress_bar": "#88dd44",
    "input_bg": "#030c03",
    "scrollbar": "#0a1e0a",
    "scrollbar_handle": "#88dd44",
    "_effect": "fairy",
    "_cursor": "emoji:🌷",
    "_trail_color": "#88dd44",
    "_unlock": "spring_bloom",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
}

SECRET_GOLD_RUSH_THEME = {
    "name": "Gold Rush",
    "background": "#120c00",
    "surface": "#1e1400",
    "primary": "#2e1e00",
    "accent": "#ffcc00",
    "text": "#ffeeaa",
    "text_secondary": "#cc9900",
    "border": "#443300",
    "success": "#ffaa00",
    "warning": "#ff8800",
    "error": "#ff2200",
    "tab_selected": "#ffcc00",
    "button_bg": "#2e1e00",
    "button_hover": "#ffcc00",
    "panda_white": "#ffeeaa",
    "panda_black": "#120c00",
    "progress_bar": "#ffcc00",
    "input_bg": "#0c0800",
    "scrollbar": "#1e1400",
    "scrollbar_handle": "#ffcc00",
    "_effect": "sparkle",
    "_cursor": "emoji:💰",
    "_trail_color": "#ffcc00",
    "_unlock": "gold_rush",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "sparkle",
}

SECRET_NEBULA_THEME = {
    "name": "Nebula",
    "background": "#030510",
    "surface": "#060a1e",
    "primary": "#0a102c",
    "accent": "#cc44ff",
    "text": "#eeccff",
    "text_secondary": "#9966cc",
    "border": "#220044",
    "success": "#8844ff",
    "warning": "#ff9900",
    "error": "#ff3366",
    "tab_selected": "#cc44ff",
    "button_bg": "#0a102c",
    "button_hover": "#cc44ff",
    "panda_white": "#eeccff",
    "panda_black": "#030510",
    "progress_bar": "#cc44ff",
    "input_bg": "#02040c",
    "scrollbar": "#060a1e",
    "scrollbar_handle": "#cc44ff",
    "_effect": "galaxy",
    "_cursor": "emoji:🌌",
    "_trail_color": "#cc44ff",
    "_unlock": "nebula",
    "_banner_anim": "flock",
    "_button_anim": "fall",
    "_trail": "comet",
}

HIDDEN_THEMES.update({
    "Candy Land":        SECRET_CANDY_LAND_THEME,
    "Zombie Apocalypse": SECRET_ZOMBIE_THEME,
    "Dragon Fire":       SECRET_DRAGON_THEME,
    "Bubblegum":         SECRET_BUBBLEGUM_THEME,
    "Thunder Storm":     SECRET_THUNDER_THEME,
    "Rose Gold":         SECRET_ROSE_GOLD_THEME,
    "Space Cat":         SECRET_SPACE_CAT_THEME,
    "Magic Mushroom":    SECRET_MUSHROOM_THEME,
    "Abyssal Void":      SECRET_ABYSSAL_THEME,
    "Spring Bloom":      SECRET_SPRING_THEME,
    "Gold Rush":         SECRET_GOLD_RUSH_THEME,
    "Nebula":            SECRET_NEBULA_THEME,
})

# ---------------------------------------------------------------------------
# Even more hidden themes (unlocked at very high milestones 2000–10000)
# ---------------------------------------------------------------------------

SECRET_CRYSTAL_CAVE_THEME = {
    "name": "Crystal Cave",
    "background": "#060010",
    "surface": "#0e0025",
    "primary": "#16003a",
    "accent": "#99aaff",
    "text": "#dde0ff",
    "text_secondary": "#6677bb",
    "border": "#22005a",
    "success": "#7788ff",
    "warning": "#ffcc44",
    "error": "#ff4466",
    "tab_selected": "#99aaff",
    "button_bg": "#16003a",
    "button_hover": "#99aaff",
    "panda_white": "#dde0ff",
    "panda_black": "#060010",
    "progress_bar": "#99aaff",
    "input_bg": "#040008",
    "scrollbar": "#0e0025",
    "scrollbar_handle": "#99aaff",
    "_effect": "sparkle",
    "_cursor": "emoji:💎",
    "_trail_color": "#99aaff",
    "_unlock": "crystal_cave",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "sparkle",
}

SECRET_GLITCH_THEME = {
    "name": "Glitch",
    "background": "#000000",
    "surface": "#0a0010",
    "primary": "#100020",
    "accent": "#ff00ff",
    "text": "#00ffcc",
    "text_secondary": "#ff00aa",
    "border": "#330033",
    "success": "#00ffaa",
    "warning": "#ffff00",
    "error": "#ff0000",
    "tab_selected": "#ff00ff",
    "button_bg": "#100020",
    "button_hover": "#ff00ff",
    "panda_white": "#00ffcc",
    "panda_black": "#000000",
    "progress_bar": "#ff00ff",
    "input_bg": "#000008",
    "scrollbar": "#0a0010",
    "scrollbar_handle": "#ff00ff",
    "_effect": "neon",
    "_cursor": "emoji:📡",
    "_trail_color": "#ff00ff",
    "_unlock": "glitch",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "plasma",
}

SECRET_WILD_WEST_THEME = {
    "name": "Wild West",
    "background": "#120a00",
    "surface": "#1e1200",
    "primary": "#2e1e00",
    "accent": "#cc8833",
    "text": "#ffe0aa",
    "text_secondary": "#aa8844",
    "border": "#442800",
    "success": "#88cc44",
    "warning": "#ffcc00",
    "error": "#cc2200",
    "tab_selected": "#cc8833",
    "button_bg": "#2e1e00",
    "button_hover": "#cc8833",
    "panda_white": "#ffe0aa",
    "panda_black": "#120a00",
    "progress_bar": "#cc8833",
    "input_bg": "#0c0700",
    "scrollbar": "#1e1200",
    "scrollbar_handle": "#cc8833",
    "_effect": "default",
    "_cursor": "emoji:🤠",
    "_trail_color": "#cc8833",
    "_unlock": "wild_west",
    "_banner_anim": "bounce",
    "_button_anim": "fall",
    "_trail": "dots",
}

SECRET_PIRATE_THEME = {
    "name": "Pirate",
    "background": "#08080e",
    "surface": "#12121e",
    "primary": "#1e1e2e",
    "accent": "#ddaa22",
    "text": "#eeddaa",
    "text_secondary": "#998844",
    "border": "#333322",
    "success": "#44aa44",
    "warning": "#ddaa22",
    "error": "#cc2222",
    "tab_selected": "#ddaa22",
    "button_bg": "#1e1e2e",
    "button_hover": "#ddaa22",
    "panda_white": "#eeddaa",
    "panda_black": "#08080e",
    "progress_bar": "#ddaa22",
    "input_bg": "#050508",
    "scrollbar": "#12121e",
    "scrollbar_handle": "#ddaa22",
    "_unlock": "pirate",
    "_effect": "ocean",
    "_cursor": "emoji:🏴‍☠️",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "wave",
    "_trail_color": "#ddaa22",
}

SECRET_DEEP_SPACE_THEME = {
    "name": "Deep Space",
    "background": "#000005",
    "surface": "#03030f",
    "primary": "#06061a",
    "accent": "#4466ff",
    "text": "#aabbff",
    "text_secondary": "#3344aa",
    "border": "#111133",
    "success": "#4488ff",
    "warning": "#ffaa44",
    "error": "#ff4466",
    "tab_selected": "#4466ff",
    "button_bg": "#06061a",
    "button_hover": "#4466ff",
    "panda_white": "#aabbff",
    "panda_black": "#000005",
    "progress_bar": "#4466ff",
    "input_bg": "#020208",
    "scrollbar": "#03030f",
    "scrollbar_handle": "#4466ff",
    "_unlock": "deep_space",
    "_effect": "galaxy",
    "_cursor": "emoji:🌌",
    "_banner_anim": "flock",
    "_button_anim": "fall",
    "_trail": "comet",
    "_trail_color": "#4466ff",
}

SECRET_WITCHS_BREW_THEME = {
    "name": "Witch's Brew",
    "background": "#050010",
    "surface": "#0e0025",
    "primary": "#190040",
    "accent": "#44ff88",
    "text": "#ccffcc",
    "text_secondary": "#33aa55",
    "border": "#003322",
    "success": "#44ff88",
    "warning": "#ffdd00",
    "error": "#ff2255",
    "tab_selected": "#44ff88",
    "button_bg": "#190040",
    "button_hover": "#44ff88",
    "panda_white": "#ccffcc",
    "panda_black": "#050010",
    "progress_bar": "#44ff88",
    "input_bg": "#030008",
    "scrollbar": "#0e0025",
    "scrollbar_handle": "#44ff88",
    "_unlock": "witchs_brew",
    "_effect": "ghost",
    "_cursor": "emoji:🧙",
    "_banner_anim": "pendulum",
    "_button_anim": "bounce",
    "_trail": "smoke",
    "_trail_color": "#44ff88",
}

SECRET_LAVA_LAMP_THEME = {
    "name": "Lava Lamp",
    "background": "#1a0a00",
    "surface": "#280f00",
    "primary": "#3a1800",
    "accent": "#ff7700",
    "text": "#ffddaa",
    "text_secondary": "#cc8844",
    "border": "#551500",
    "success": "#ffaa00",
    "warning": "#ffdd00",
    "error": "#ff2200",
    "tab_selected": "#ff7700",
    "button_bg": "#3a1800",
    "button_hover": "#ff7700",
    "panda_white": "#ffddaa",
    "panda_black": "#1a0a00",
    "progress_bar": "#ff7700",
    "input_bg": "#110600",
    "scrollbar": "#280f00",
    "scrollbar_handle": "#ff7700",
    "_effect": "fire",
    "_cursor": "emoji:🪔",
    "_trail_color": "#ff7700",
    "_unlock": "lava_lamp",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "ribbon",
}

SECRET_CORAL_REEF_THEME = {
    "name": "Coral Reef",
    "background": "#001a22",
    "surface": "#00263a",
    "primary": "#003550",
    "accent": "#ff6655",
    "text": "#ffeecc",
    "text_secondary": "#cc8866",
    "border": "#005577",
    "success": "#44ddaa",
    "warning": "#ffcc44",
    "error": "#ff2244",
    "tab_selected": "#ff6655",
    "button_bg": "#003550",
    "button_hover": "#ff6655",
    "panda_white": "#ffeecc",
    "panda_black": "#001a22",
    "progress_bar": "#ff6655",
    "input_bg": "#00131a",
    "scrollbar": "#00263a",
    "scrollbar_handle": "#ff6655",
    "_effect": "ripple",
    "_cursor": "emoji:🪸",
    "_trail_color": "#ff6655",
    "_unlock": "coral_reef",
    "_banner_anim": "bounce",
    "_button_anim": "fall",
    "_trail": "wave",
}

SECRET_STORM_CLOUD_THEME = {
    "name": "Storm Cloud",
    "background": "#080810",
    "surface": "#101018",
    "primary": "#181828",
    "accent": "#8899cc",
    "text": "#ccccdd",
    "text_secondary": "#6677aa",
    "border": "#222244",
    "success": "#88aacc",
    "warning": "#ffcc44",
    "error": "#ff4444",
    "tab_selected": "#8899cc",
    "button_bg": "#181828",
    "button_hover": "#8899cc",
    "panda_white": "#ccccdd",
    "panda_black": "#080810",
    "progress_bar": "#8899cc",
    "input_bg": "#05050c",
    "scrollbar": "#101018",
    "scrollbar_handle": "#8899cc",
    "_effect": "neon",
    "_cursor": "emoji:⛈",
    "_trail_color": "#8899cc",
    "_unlock": "storm_cloud",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "plasma",
}

SECRET_GOLDEN_HOUR_THEME = {
    "name": "Golden Hour",
    "background": "#140800",
    "surface": "#201200",
    "primary": "#301c00",
    "accent": "#ffaa00",
    "text": "#fff0cc",
    "text_secondary": "#ddaa44",
    "border": "#442200",
    "success": "#ffdd44",
    "warning": "#ffee88",
    "error": "#ff4422",
    "tab_selected": "#ffaa00",
    "button_bg": "#301c00",
    "button_hover": "#ffaa00",
    "panda_white": "#fff0cc",
    "panda_black": "#140800",
    "progress_bar": "#ffaa00",
    "input_bg": "#0c0600",
    "scrollbar": "#201200",
    "scrollbar_handle": "#ffaa00",
    "_effect": "sparkle",
    "_cursor": "emoji:🌇",
    "_trail_color": "#ffaa00",
    "_unlock": "golden_hour",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
}

HIDDEN_THEMES.update({
    "Crystal Cave":  SECRET_CRYSTAL_CAVE_THEME,
    "Glitch":        SECRET_GLITCH_THEME,
    "Wild West":     SECRET_WILD_WEST_THEME,
    "Pirate":        SECRET_PIRATE_THEME,
    "Deep Space":    SECRET_DEEP_SPACE_THEME,
    "Witch's Brew":  SECRET_WITCHS_BREW_THEME,
    "Lava Lamp":     SECRET_LAVA_LAMP_THEME,
    "Coral Reef":    SECRET_CORAL_REEF_THEME,
    "Storm Cloud":   SECRET_STORM_CLOUD_THEME,
    "Golden Hour":   SECRET_GOLDEN_HOUR_THEME,
})

# ---------------------------------------------------------------------------
# Cat theme — warm orange & cream, soft rounded, purring cats
# ---------------------------------------------------------------------------
SECRET_CAT_THEME = {
    "name": "Purrfect Cats",
    "background": "#1a0e08",
    "surface": "#2e1a0e",
    "primary": "#3d2410",
    "accent": "#e87a2a",
    "text": "#fff0cc",
    "text_secondary": "#cc9966",
    "border": "#7a3c14",
    "success": "#88cc44",
    "warning": "#ffcc22",
    "error": "#ff4422",
    "tab_selected": "#e87a2a",
    "button_bg": "#3d2410",
    "button_hover": "#e87a2a",
    "panda_white": "#fff0cc",
    "panda_black": "#1a0e08",
    "progress_bar": "#e87a2a",
    "input_bg": "#110900",
    "scrollbar": "#2e1a0e",
    "scrollbar_handle": "#e87a2a",
    "_effect": "default",
    "_cursor": "emoji:🐱",
    "_trail_color": "#e87a2a",
    "_unlock": "cat",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "dots",
}

# ---------------------------------------------------------------------------
# Dog theme — warm golden & brown, rounded playful, happy dogs
# ---------------------------------------------------------------------------
SECRET_DOG_THEME = {
    "name": "Good Dog",
    "background": "#100c04",
    "surface": "#221a08",
    "primary": "#332510",
    "accent": "#cc9933",
    "text": "#fff4cc",
    "text_secondary": "#bbaa55",
    "border": "#664d18",
    "success": "#88bb33",
    "warning": "#ffaa22",
    "error": "#cc3300",
    "tab_selected": "#cc9933",
    "button_bg": "#332510",
    "button_hover": "#cc9933",
    "panda_white": "#fff4cc",
    "panda_black": "#100c04",
    "progress_bar": "#cc9933",
    "input_bg": "#0c0a04",
    "scrollbar": "#221a08",
    "scrollbar_handle": "#cc9933",
    "_effect": "default",
    "_cursor": "emoji:🐶",
    "_trail_color": "#cc9933",
    "_unlock": "dog",
    "_banner_anim": "shake",
    "_button_anim": "bounce",
    "_trail": "dots",
}

HIDDEN_THEMES.update({
    "Purrfect Cats": SECRET_CAT_THEME,
    "Good Dog":      SECRET_DOG_THEME,
})

# ── New unlockable themes: Snake, Ghost, Anime, Waifu, Slime ───────────────
SECRET_SNAKE_THEME = {
    "name": "Snake Pit",
    "background": "#0a1a0a",
    "surface": "#112211",
    "primary": "#1a3a1a",
    "accent": "#44dd44",
    "text": "#ccffcc",
    "text_secondary": "#88bb88",
    "border": "#226622",
    "success": "#00ff44",
    "warning": "#ddff00",
    "error": "#ff4400",
    "tab_selected": "#44dd44",
    "button_bg": "#1a3a1a",
    "button_hover": "#44dd44",
    "panda_white": "#ccffcc",
    "panda_black": "#0a1a0a",
    "progress_bar": "#44dd44",
    "input_bg": "#060e06",
    "scrollbar": "#112211",
    "scrollbar_handle": "#44dd44",
    "_effect": "slither",
    "_cursor": "emoji:🐍",
    "_trail_color": "#44dd44",
    "_banner_anim": "shake",
    "_button_anim": "shake",
    "_trail": "sparkle",
    "_unlock": "snake",
}

SECRET_GHOST_THEME = {
    "name": "Ghost",
    "background": "#0e0e12",
    "surface": "#18181f",
    "primary": "#26263a",
    "accent": "#aaaaff",
    "text": "#eeeeff",
    "text_secondary": "#9999bb",
    "border": "#44445a",
    "success": "#88ffaa",
    "warning": "#ffffaa",
    "error": "#ff88aa",
    "tab_selected": "#aaaaff",
    "button_bg": "#26263a",
    "button_hover": "#aaaaff",
    "panda_white": "#eeeeff",
    "panda_black": "#0e0e12",
    "progress_bar": "#aaaaff",
    "input_bg": "#090910",
    "scrollbar": "#18181f",
    "scrollbar_handle": "#aaaaff",
    "_effect": "ghost",
    "_cursor": "emoji:👻",
    "_trail_color": "#ccccff",
    "_banner_anim": "pendulum",
    "_button_anim": "bounce",
    "_trail": "smoke",
    "_unlock": "ghost",
}

ANIME_THEME = {
    "name": "Anime",
    "background": "#0d0020",
    "surface": "#1a0030",
    "primary": "#2e005a",
    "accent": "#ff55cc",
    "text": "#ffe6ff",
    "text_secondary": "#cc88cc",
    "border": "#660099",
    "success": "#88ffcc",
    "warning": "#ffee88",
    "error": "#ff3388",
    "tab_selected": "#ff55cc",
    "button_bg": "#2e005a",
    "button_hover": "#ff55cc",
    "panda_white": "#ffe6ff",
    "panda_black": "#0d0020",
    "progress_bar": "#ff55cc",
    "input_bg": "#07000f",
    "scrollbar": "#1a0030",
    "scrollbar_handle": "#ff55cc",
    "_effect": "sparkle",
    "_cursor": "emoji:✨",
    "_trail_color": "#ff88ee",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "sparkle",
    "_unlock": "anime",
}

WAIFU_THEME = {
    "name": "Waifu",
    "background": "#1a0010",
    "surface": "#2a0020",
    "primary": "#440030",
    "accent": "#ff77bb",
    "text": "#ffe0f0",
    "text_secondary": "#cc88aa",
    "border": "#880044",
    "success": "#aaffdd",
    "warning": "#ffeeaa",
    "error": "#ff2266",
    "tab_selected": "#ff77bb",
    "button_bg": "#440030",
    "button_hover": "#ff77bb",
    "panda_white": "#ffe0f0",
    "panda_black": "#1a0010",
    "progress_bar": "#ff77bb",
    "input_bg": "#0d0008",
    "scrollbar": "#2a0020",
    "scrollbar_handle": "#ff77bb",
    "_effect": "sparkle",
    "_cursor": "emoji:🌸",
    "_trail_color": "#ffaacc",
    "_banner_anim": "bounce",
    "_button_anim": "bounce",
    "_trail": "fairy",
    "_unlock": "waifu",
}

SECRET_SLIME_THEME = {
    "name": "Slime",
    "background": "#061208",
    "surface": "#0d2010",
    "primary": "#153020",
    "accent": "#55ee44",
    "text": "#ccffcc",
    "text_secondary": "#88cc88",
    "border": "#2a6630",
    "success": "#00ffaa",
    "warning": "#eeff44",
    "error": "#ff4422",
    "tab_selected": "#55ee44",
    "button_bg": "#153020",
    "button_hover": "#55ee44",
    "panda_white": "#ccffcc",
    "panda_black": "#061208",
    "progress_bar": "#55ee44",
    "input_bg": "#03080a",
    "scrollbar": "#0d2010",
    "scrollbar_handle": "#55ee44",
    "_effect": "slime",
    "_cursor": "emoji:🟢",
    "_trail_color": "#55ee44",
    "_banner_anim": "pendulum",
    "_button_anim": "fall",
    "_trail": "sparkle",
    "_unlock": "slime",
}

# Anime/Waifu are secret/unlockable themes — moved to HIDDEN_THEMES alongside Snake/Ghost/Slime
HIDDEN_THEMES.update({
    "Anime":      ANIME_THEME,
    "Waifu":      WAIFU_THEME,
    "Snake Pit":  SECRET_SNAKE_THEME,
    "Ghost":      SECRET_GHOST_THEME,
    "Slime":      SECRET_SLIME_THEME,
})

# Which effects each theme uses (name → effect key)
THEME_EFFECTS = {t["name"]: t.get("_effect", "default") for t in {
    **PRESET_THEMES, **HIDDEN_THEMES,
}.values()}


def resolve_click_effect(settings, theme: dict | None = None) -> str:
    """Resolve the manual click preference separately from theme metadata."""
    theme = theme if theme is not None else settings.get_theme()
    theme_effect = theme.get("_effect") or "default"
    if settings.get("use_theme_effect", False):
        return THEME_EFFECTS.get(theme.get("name", ""), theme_effect)
    if not settings.get("click_effect_manual_independent", False):
        return theme_effect
    return settings.get("last_effect_key_pref", theme_effect) or theme_effect


# Which ambient background style each theme is associated with.
# Only themes explicitly listed here get an automatic ambient when
# "Use theme ambient" is checked.  Themes not listed = no themed ambient.
THEME_AMBIENT_MAP: dict[str, str] = {
    # Preset themes
    "Gore":              "ember",
    "Bat Cave":          "ghost",
    "Rainbow Chaos":     "rainbow",
    "Galaxy":            "stars",
    "Galaxy Otter":      "stars",
    "Goth":              "ghost",
    "Volcano":           "ember",
    "Arctic":            "snow",
    "Fairy Garden":      "sakura",
    # Hidden themes
    "Secret Skeleton":   "ghost",
    "Secret Sakura":     "sakura",
    "Deep Ocean":        "bubbles",
    "Blood Moon":        "ember",
    "Ice Cave":          "snow",
    "Cyber Otter":       "matrix",
    "Toxic Neon":        "neon",
    "Lava Cave":         "ember",
    "Sunset Beach":      "confetti",
    "Midnight Forest":   "firefly",
    "Candy Land":        "confetti",
    "Zombie Apocalypse": "matrix",
    "Dragon Fire":       "ember",
    "Bubblegum":         "confetti",
    "Thunder Storm":     "neon",
    "Rose Gold":         "sakura",
    "Space Cat":         "stars",
    "Magic Mushroom":    "firefly",
    "Abyssal Void":      "ghost",
    "Spring Bloom":      "sakura",
    "Gold Rush":         "firefly",
    "Nebula":            "stars",
    "Mermaid":           "bubbles",
    "Shark Bait":        "bubbles",
    "Alien":             "neon",
    # Very hidden themes
    "Crystal Cave":      "stars",
    "Witch's Brew":      "ghost",
    "Slime":             "neon",
    # Panda themes use bamboo leaf drift as their ambient
    "Panda":             "bamboo",
    "Panda Dark":        "bamboo",
}

# Short descriptions for each theme, shown as per-item tooltips in the theme combo.
THEME_DESCRIPTIONS: dict[str, str] = {
    # ─── Preset themes ─────────────────────────────────────────────────
    "Panda Dark":       "Dark navy & crimson panda theme. The default. Classic.",
    "Panda Light":      "White & rose panda theme. Clean and bright.",
    "Neon Panda":       "Electric neon-pink panda on deep black. Eye-catching.",
    "Gore":             "Blood red & black with sharp edges and drip styling.",
    "Bat Cave":         "Deep purple gothic cave. Asymmetric bat-wing shapes.",
    "Rainbow Chaos":    "Maximum colour chaos. Pill-shaped buttons, wild hues.",
    "Otter Cove":       "Warm sandy beach tones. Smooth rounded pebble shapes.",
    "Galaxy":           "Dark blue cosmic space. Angular star-map precision.",
    "Galaxy Otter":     "Playful space-otter fusion. Purple cosmic shapes.",
    "Goth":             "All-caps black & violet angular brutalism.",
    "Volcano":          "Molten orange-red with jagged eruption shapes.",
    "Arctic":           "Clean bright whites and icy blues. Minimal sharp corners.",
    "Fairy Garden":     "Soft lavender & pink. Large rounded magical shapes.",
    "Noodle":           "Warm yellow-tan. Wavy organic dangling noodle shapes.",
    "Mermaid":          "Teal & seafoam iridescent. Wave-scale alternating radius.",
    "Shark Bait":       "Ocean blue with blood-red bite marks on button edges.",
    "Alien":            "Neon green sci-fi. Hexagonal angular uppercase tech UI.",
    # ─── Hidden themes (shown when unlocked) ──────────────────────────
    "Secret Skeleton":  "Bone-white on black. Stark angular skull energy. 💀",
    "Secret Sakura":    "Delicate pink cherry blossoms. Soft rounded petals. 🌸",
    "Deep Ocean":       "Bioluminescent deep-sea teal. Smooth bubble shapes. 🌊",
    "Blood Moon":       "Crimson lunar gothic. Dramatic top-glow red edges. 🩸",
    "Ice Cave":         "Crystal blue stalactites. Alternating sharp corners. ❄",
    "Cyber Otter":      "Amber & cyan retro-digital. Warm organic digital blend. 🦦",
    "Toxic Neon":       "Radioactive green. Glowing poisonous UI elements. ☢",
    "Lava Cave":        "Deep orange volcanic rock. Rough glowing seam shapes. 🌋",
    "Sunset Beach":     "Golden orange-pink sunset gradient. Warm rounded forms. 🌅",
    "Midnight Forest":  "Deep forest green. Vertical gradient, rounded leaves. 🌲",
    "Candy Land":       "Deep magenta candy swirls. Diagonal pastel wash. 🍭",
    "Zombie Apocalypse":"Sickly green apocalyptic. Gore-meets-nature decay. 🧟",
    "Dragon Fire":      "Fiery gold on deep black. Dramatic dragon-scale shapes. 🐉",
    "Bubblegum":        "Pink & lavender candy bubbles. Bouncy diagonal wash. 🫧",
    "Thunder Storm":    "Electric stormy blue. Charged high-voltage edges. ⚡",
    "Rose Gold":        "Warm blush & metallic gold. Elegant curved shapes. 🌹",
    "Space Cat":        "Deep space purple with cat-eye accents. Cosmic kitty. 🐱",
    "Magic Mushroom":   "Psychedelic purple-red. Spacey vertical gradient glow. 🍄",
    "Abyssal Void":     "Ultra-dark zero-colour void. Stark left-accent bars. 🕳",
    "Spring Bloom":     "Soft flower-petal pastels. Diagonal spring bloom wash. 🌷",
    "Gold Rush":        "Warm amber & deep brown. Rich golden theme. 💰",
    "Nebula":           "Purple-magenta cosmic cloud. Alternating rounded forms. 🌌",
    # ─── New hidden themes ────────────────────────────────────────────
    "Crystal Cave":     "Deep indigo with blue-violet crystal accents. Icy alternating gem corners. 💎",
    "Glitch":           "Black background, neon magenta + cyan chaos. Full digital corruption. 📡",
    "Wild West":        "Warm sepia brown & amber. Rugged frontier vibe. 🤠",
    "Pirate":           "Dark navy & gold doubloon. Plundering the high seas. 🏴‍☠️",
    "Deep Space":       "Near-black with electric blue. Coldest void in the galaxy. 🛸",
    "Witch's Brew":     "Near-black purple with toxic green cauldron glow. 🧙",
    "Lava Lamp":        "Deep brown with molten orange blobs. Warm retro flow. 🪔",
    "Coral Reef":       "Dark teal ocean floor with vivid coral-red accents. 🪸",
    "Storm Cloud":      "Stormy steel-blue on near-black. Low-key charged atmosphere. ⛈",
    "Golden Hour":      "Deep amber-black with warm golden-orange sundown glow. 🌇",
    # ─── Pancake (preset, easy to miss) ───────────────────────────────
    "Pancake":          "Syrupy brown stacked pancake shapes. Thick rounded borders.",
    # ─── Animal themes ────────────────────────────────────────────────
    "Purrfect Cats":    "Warm orange & cream. Soft rounded shapes. Cats everywhere. 🐱",
    "Good Dog":         "Golden warm brown. Playful rounded shapes. Very good dog. 🐶",
    # ─── Anime / Waifu preset themes ──────────────────────────────────
    "Anime":            "Deep purple with hot-pink accents. Kawaii sparkle bounce effects. 🌸",
    "Waifu":            "Dark rose-black with blush-pink candy. Fairy trail & petal showers. 💖",
    # ─── New hidden themes (Snake Pit / Ghost / Slime) ────────────────
    "Snake Pit":        "Near-black forest-green with venom-green accents. Serpent cursor & shake effects. 🐍",
    "Ghost":            "Dark indigo with pale lavender. Ethereal pendulum banner & comet trail. 👻",
    "Slime":            "Deep green swamp with bright lime accents. Oozy slime cursor & drip effects. 🟢",
}

import os as _os
_SVG_DIR = _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), "assets", "svg")

# SVG decoration file for each theme (name → relative filename in assets/svg/)
THEME_SVG = {
    "Panda Dark":       "panda_dark.svg",
    "Panda Light":      "panda_light.svg",
    "Neon Panda":       "neon.svg",
    "Gore":             "gore.svg",
    "Bat Cave":         "bat_cave.svg",
    "Rainbow Chaos":    "rainbow.svg",
    "Otter Cove":       "otter_cove.svg",
    "Galaxy":           "galaxy.svg",
    "Galaxy Otter":     "galaxy_otter.svg",
    "Goth":             "goth.svg",
    "Volcano":          "volcano.svg",
    "Arctic":           "arctic.svg",
    "Fairy Garden":     "fairy_garden.svg",
    "Secret Skeleton":  "secret_skeleton.svg",
    "Secret Sakura":    "secret_sakura.svg",
    "Deep Ocean":       "deep_ocean.svg",
    "Blood Moon":       "blood_moon.svg",
    "Ice Cave":         "ice_cave.svg",
    "Cyber Otter":      "cyber_otter.svg",
    "Lava Cave":        "lava_cave.svg",
    "Sunset Beach":     "sunset_beach.svg",
    "Midnight Forest":  "midnight_forest.svg",
    # New preset themes (dedicated SVGs)
    "Mermaid":          "mermaid.svg",
    "Shark Bait":       "shark_bait.svg",
    "Alien":            "alien.svg",
    "Noodle":           "noodle.svg",
    "Pancake":          "pancake.svg",
    # New hidden themes (dedicated SVGs)
    "Candy Land":        "candy_land.svg",
    "Zombie Apocalypse": "zombie_apocalypse.svg",
    "Dragon Fire":       "dragon_fire.svg",
    "Bubblegum":         "bubblegum.svg",
    "Thunder Storm":     "thunder_storm.svg",
    "Rose Gold":         "rose_gold.svg",
    "Space Cat":         "space_cat.svg",
    "Magic Mushroom":    "magic_mushroom.svg",
    "Abyssal Void":      "abyssal_void.svg",
    "Spring Bloom":      "spring_bloom.svg",
    "Gold Rush":         "gold_rush.svg",
    "Nebula":            "nebula.svg",
    "Toxic Neon":        "toxic_neon.svg",
    # New hidden themes share existing SVGs where appropriate (no dedicated asset yet)
    "Crystal Cave":      "ice_cave.svg",
    "Glitch":            "neon.svg",
    "Wild West":         "otter_cove.svg",
    "Pirate":            "bat_cave.svg",
    "Deep Space":        "galaxy.svg",
    "Witch's Brew":      "midnight_forest.svg",
    "Lava Lamp":         "lava_cave.svg",
    "Coral Reef":        "deep_ocean.svg",
    "Storm Cloud":       "thunder_storm.svg",
    "Golden Hour":       "sunset_beach.svg",
    "Purrfect Cats":     "otter_cove.svg",
    "Good Dog":          "otter_cove.svg",
    # Newest themes (share visually similar existing SVGs)
    "Anime":             "fairy_garden.svg",
    "Waifu":             "secret_sakura.svg",
    "Snake Pit":         "midnight_forest.svg",
    "Ghost":             "abyssal_void.svg",
    "Slime":             "toxic_neon.svg",
}


def get_theme_svg_path(theme_name: str) -> str:
    """Return the absolute path of the SVG decoration for *theme_name*, or ''."""
    filename = THEME_SVG.get(theme_name, "")
    if not filename:
        return ""
    path = _os.path.join(_SVG_DIR, filename)
    return path if _os.path.isfile(path) else ""


# ---------------------------------------------------------------------------
# Per-theme banner text and status-bar flavor messages
# ---------------------------------------------------------------------------

THEME_BANNER = {
    "Panda Dark":      "🐼  Alpha & RGBA Adjuster  |  File Converter",
    "Panda Light":     "🐼  Alpha & RGBA Adjuster  |  File Converter  🤍",
    "Neon Panda":      "⚡🐼  Alpha & RGBA Adjuster  |  File Converter  🐼⚡",
    "Gore":            "🩸  Alpha & RGBA Adjuster  |  File Converter  🩸",
    "Bat Cave":        "🦇  Alpha & RGBA Adjuster  |  File Converter  🦇",
    "Rainbow Chaos":   "🌈  Alpha & RGBA Adjuster  |  File Converter  🌈",
    "Otter Cove":      "🦦🤘  Alpha & RGBA Adjuster  |  File Converter  🤘🦦",
    "Galaxy":          "✦  Alpha & RGBA Adjuster  |  File Converter  ✦",
    "Galaxy Otter":    "🦦✦  Alpha & RGBA Adjuster  |  File Converter  ✦🦦",
    "Goth":            "💀  Alpha & RGBA Adjuster  |  File Converter  💀",
    "Volcano":         "🌋  Alpha & RGBA Adjuster  |  File Converter  🔥",
    "Arctic":          "❄  Alpha & RGBA Adjuster  |  File Converter  ❄",
    "Fairy Garden":    "🧚✨🪄  Alpha & RGBA Adjuster  |  File Converter  🪄✨🧚",
    "Secret Skeleton": "☠  Alpha & RGBA Adjuster  |  File Converter  ☠",
    "Secret Sakura":   "🌸  Alpha & RGBA Adjuster  |  File Converter  🌸",
    "Deep Ocean":      "🌊🦑  Alpha & RGBA Adjuster  |  File Converter  🦑🌊",
    "Blood Moon":      "🩸🌕  Alpha & RGBA Adjuster  |  File Converter  🌕🩸",
    "Ice Cave":        "❄🧊  Alpha & RGBA Adjuster  |  File Converter  🧊❄",
    "Cyber Otter":     "🦦💻  Alpha & RGBA Adjuster  |  File Converter  💻🦦",
    "Toxic Neon":      "☢⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡☢",
    "Lava Cave":       "🌋🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🌋",
    "Sunset Beach":    "🌅🏖  Alpha & RGBA Adjuster  |  File Converter  🏖🌅",
    "Midnight Forest": "🌲🌙  Alpha & RGBA Adjuster  |  File Converter  🌙🌲",
    # New preset themes
    "Mermaid":         "🧜🐚  Alpha & RGBA Adjuster  |  File Converter  🐚🧜",
    "Shark Bait":      "🦈🩸  Alpha & RGBA Adjuster  |  File Converter  🩸🦈",
    "Alien":           "🛸👽  Alpha & RGBA Adjuster  |  File Converter  👽🛸",
    "Noodle":          "🍜🥢  Alpha & RGBA Adjuster  |  File Converter  🥢🍜",
    "Pancake":         "🥞🍯  Alpha & RGBA Adjuster  |  File Converter  🍯🥞",
    # New hidden themes
    "Candy Land":        "🍭🌈  Alpha & RGBA Adjuster  |  File Converter  🌈🍭",
    "Zombie Apocalypse": "🧟💀  Alpha & RGBA Adjuster  |  File Converter  💀🧟",
    "Dragon Fire":       "🐉🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🐉",
    "Bubblegum":         "🫧🍬  Alpha & RGBA Adjuster  |  File Converter  🍬🫧",
    "Thunder Storm":     "⚡🌩  Alpha & RGBA Adjuster  |  File Converter  🌩⚡",
    "Rose Gold":         "🌹✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌹",
    "Space Cat":         "🐱🚀  Alpha & RGBA Adjuster  |  File Converter  🚀🐱",
    "Magic Mushroom":    "🍄✨  Alpha & RGBA Adjuster  |  File Converter  ✨🍄",
    "Abyssal Void":      "🕳🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🕳",
    "Spring Bloom":      "🌷🌿  Alpha & RGBA Adjuster  |  File Converter  🌿🌷",
    "Gold Rush":         "💰✦  Alpha & RGBA Adjuster  |  File Converter  ✦💰",
    "Nebula":            "🌌💫  Alpha & RGBA Adjuster  |  File Converter  💫🌌",
    # Animal themes
    "Purrfect Cats":     "🐱🧶  Alpha & RGBA Adjuster  |  File Converter  🧶🐱",
    "Good Dog":          "🐶🦴  Alpha & RGBA Adjuster  |  File Converter  🦴🐶",
    # Hidden anime-style themes
    "Anime":             "🌸⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🌸",
    "Waifu":             "💖🌸  Alpha & RGBA Adjuster  |  File Converter  🌸💖",
    # Latest hidden themes
    "Crystal Cave":      "💎❄  Alpha & RGBA Adjuster  |  File Converter  ❄💎",
    "Glitch":            "📡⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡📡",
    "Wild West":         "🤠⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🤠",
    "Pirate":            "🏴‍☠️⚓  Alpha & RGBA Adjuster  |  File Converter  ⚓🏴‍☠️",
    "Deep Space":        "🛸🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🛸",
    "Witch's Brew":      "🧙🫧  Alpha & RGBA Adjuster  |  File Converter  🫧🧙",
    "Lava Lamp":         "🪔🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🪔",
    "Coral Reef":        "🪸🐠  Alpha & RGBA Adjuster  |  File Converter  🐠🪸",
    "Storm Cloud":       "⛈⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡⛈",
    "Golden Hour":       "🌇✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌇",
    "Ghost":             "👻🌙  Alpha & RGBA Adjuster  |  File Converter  🌙👻",
    "Snake Pit":         "🐍☠  Alpha & RGBA Adjuster  |  File Converter  ☠🐍",
    "Slime":             "🟢🫧  Alpha & RGBA Adjuster  |  File Converter  🫧🟢",
}
THEME_BANNER = {name: _brand_banner(text) for name, text in THEME_BANNER.items()}

THEME_STATUS_MESSAGES = {
    "Panda Dark":      "🐼  Panda Dark — Ready to chew some bamboo!",
    "Panda Light":     "🐼  Panda Light — Squeaky clean and ready!",
    "Neon Panda":      "⚡  Neon Panda — Electrifying and ready!",
    "Gore":            "🩸  Gore — Proceed with caution…",
    "Bat Cave":        "🦇  Bat Cave — Darkness welcome here.",
    "Rainbow Chaos":   "🌈  Rainbow Chaos — Pure chromatic madness!",
    "Otter Cove":      "🦦  Otter Cove — Chillin' by the water. 🤘",
    "Galaxy":          "✦  Galaxy — Lost in space, found in pixels.",
    "Galaxy Otter":    "🦦✦  Galaxy Otter — Rockin' the cosmos!",
    "Goth":            "💀  Goth — Into the abyss we go.",
    "Volcano":         "🌋  Volcano — Things are heating up!",
    "Arctic":          "❄  Arctic — Stay frosty.",
    "Fairy Garden":    "🧚✨  Fairy Garden — Sprinkle some magic!",
    "Secret Skeleton": "☠  Secret Skeleton — The dead have awakened…",
    "Secret Sakura":   "🌸  Secret Sakura — Petals on the wind.",
    "Deep Ocean":      "🌊  Deep Ocean — Something stirs in the deep…",
    "Blood Moon":      "🩸  Blood Moon — The crimson tide rises.",
    "Ice Cave":        "❄  Ice Cave — Stay cool, it's freezing in here.",
    "Cyber Otter":     "🦦  Cyber Otter — Hacking the planet, one fish at a time.",
    "Toxic Neon":      "☢  Toxic Neon — Radioactively ready.",
    "Lava Cave":       "🌋  Lava Cave — Things are melting down nicely.",
    "Sunset Beach":    "🌅  Sunset Beach — Golden hour, every hour.",
    "Midnight Forest": "🌲  Midnight Forest — Rustling in the dark.",
    # New preset themes
    "Mermaid":         "🧜  Mermaid — Dive in, the water's divine.",
    "Shark Bait":      "🦈  Shark Bait — You're gonna need a bigger app.",
    "Alien":           "🛸  Alien — They've come for your pixels.",
    "Noodle":          "🍜  Noodle — Slurp your images to perfection.",
    "Pancake":         "🥞  Pancake — Stack those conversions high.",
    # New hidden themes
    "Candy Land":        "🍭  Candy Land — Everything is sweet here.",
    "Zombie Apocalypse": "🧟  Zombie Apocalypse — Brains… and bitmaps.",
    "Dragon Fire":       "🐉  Dragon Fire — Scorching hot processing.",
    "Bubblegum":         "🫧  Bubblegum — Pop!",
    "Thunder Storm":     "⚡  Thunder Storm — Charged up and crackling.",
    "Rose Gold":         "🌹  Rose Gold — Elegant and timeless.",
    "Space Cat":         "🐱  Space Cat — Exploring the final meow-tier.",
    "Magic Mushroom":    "🍄  Magic Mushroom — Reality is optional.",
    "Abyssal Void":      "🕳  Abyssal Void — There is no escape.",
    "Spring Bloom":      "🌷  Spring Bloom — Fresh pixels, fresh start.",
    "Gold Rush":         "💰  Gold Rush — Pixel gold guaranteed.",
    "Nebula":            "🌌  Nebula — Stardust and secrets.",
    # Animal themes
    "Purrfect Cats":     "🐱  Purrfect Cats — Meow, your pixels look great.",
    "Good Dog":          "🐶  Good Dog — Such image. Very convert. Wow.",
    # Hidden anime-style themes
    "Anime":             "🌸  Anime — Kawaii conversions unlocked!",
    "Waifu":             "💖  Waifu — Your perfect pixel companion.",
    # Latest hidden themes
    "Crystal Cave":      "💎  Crystal Cave — Crystalline precision in every pixel.",
    "Glitch":            "📡  Glitch — Error 404: normalcy not found.",
    "Wild West":         "🤠  Wild West — Rounding up them alphas, partner.",
    "Pirate":            "🏴‍☠️  Pirate — Arr, ye files shall be converted, matey.",
    "Deep Space":        "🛸  Deep Space — Boldly processing where none have gone.",
    "Witch's Brew":      "🧙  Witch's Brew — Bubbling with pure image magic.",
    "Lava Lamp":         "🪔  Lava Lamp — Slow, hypnotic, and surprisingly functional.",
    "Coral Reef":        "🪸  Coral Reef — Vibrant depths, vivid output.",
    "Storm Cloud":       "⛈  Storm Cloud — Charged and crackling with energy.",
    "Golden Hour":       "🌇  Golden Hour — That perfect warm glow at its best.",
    "Ghost":             "👻  Ghost — Boo! Processing through the ethereal plane.",
    "Snake Pit":         "🐍  Snake Pit — Ssslithering through your file queue.",
    "Slime":             "🟢  Slime — Oozing through your files with slimy efficiency.",
}


def get_theme_banner(theme_name: str) -> str:
    """Return the header banner text for *theme_name*, falling back to default."""
    return _brand_banner(THEME_BANNER.get(theme_name, f"🐼  {APP_DISPLAY_NAME}"))


# Single representative emoji for each theme — used for the animated banner icon.
THEME_ICON: dict[str, str] = {
    "Panda Dark":        "🐼",
    "Panda Light":       "🐼",
    "Neon Panda":        "🐼",
    "Gore":              "🩸",
    "Bat Cave":          "🦇",
    "Rainbow Chaos":     "🌈",
    "Otter Cove":        "🦦",
    "Galaxy":            "✦",
    "Galaxy Otter":      "🦦",
    "Goth":              "💀",
    "Volcano":           "🌋",
    "Arctic":            "❄",
    "Fairy Garden":      "🧚",
    "Secret Skeleton":   "☠",
    "Secret Sakura":     "🌸",
    "Deep Ocean":        "🌊",
    "Blood Moon":        "🌕",
    "Ice Cave":          "🧊",
    "Cyber Otter":       "🦦",
    "Toxic Neon":        "☢",
    "Lava Cave":         "🌋",
    "Sunset Beach":      "🌅",
    "Midnight Forest":   "🌲",
    "Mermaid":           "🧜",
    "Shark Bait":        "🦈",
    "Alien":             "🛸",
    "Noodle":            "🍜",
    "Pancake":           "🥞",
    "Candy Land":        "🍭",
    "Zombie Apocalypse": "🧟",
    "Dragon Fire":       "🐉",
    "Bubblegum":         "🫧",
    "Thunder Storm":     "⚡",
    "Rose Gold":         "🌹",
    "Space Cat":         "🐱",
    "Magic Mushroom":    "🍄",
    "Abyssal Void":      "🕳",
    "Spring Bloom":      "🌷",
    "Gold Rush":         "💰",
    "Nebula":            "🌌",
    "Purrfect Cats":     "🐱",
    "Good Dog":          "🐶",
    # Newest themes
    "Anime":             "🌸",
    "Waifu":             "💖",
    "Snake Pit":         "🐍",
    "Ghost":             "👻",
    "Slime":             "🟢",
    # Latest hidden themes
    "Crystal Cave":      "💎",
    "Glitch":            "📡",
    "Wild West":         "🤠",
    "Pirate":            "🏴‍☠️",
    "Deep Space":        "🛸",
    "Witch's Brew":      "🧙",
    "Lava Lamp":         "🪔",
    "Coral Reef":        "🪸",
    "Storm Cloud":       "⛈",
    "Golden Hour":       "🌇",
}


def get_theme_icon(theme_name: str) -> str:
    """Return the single representative emoji for *theme_name* (used for the animated banner)."""
    return THEME_ICON.get(theme_name, "🐼")


def get_theme_status(theme_name: str) -> str:
    """Return the status-bar flavor message for *theme_name*."""
    return THEME_STATUS_MESSAGES.get(theme_name, "Ready  🐼")


# Per-theme tab label emojis.  Each entry is a 3-tuple:
#   (alpha_fixer_emoji, converter_emoji, history_emoji)
# Themes not listed use the default panda/gear/scroll emojis.
_THEME_TAB_EMOJIS: dict[str, tuple[str, str, str]] = {
    "Panda Dark":       ("🖼🐼", "🔄🐼", "📋🐼"),
    "Panda Light":      ("🖼🐼", "🔄🐼", "📋🐼"),
    "Neon Panda":       ("🖼⚡", "🔄⚡", "📋⚡"),
    "Gore":             ("🩸🖼", "🩸🔄", "🩸📋"),
    "Bat Cave":         ("🦇🖼", "🦇🔄", "🦇📋"),
    "Rainbow Chaos":    ("🌈🖼", "🌈🔄", "🌈📋"),
    "Otter Cove":       ("🦦🖼", "🦦🔄", "🦦📋"),
    "Galaxy":           ("✦🖼", "✦🔄", "✦📋"),
    "Galaxy Otter":     ("✦🦦🖼", "✦🦦🔄", "✦🦦📋"),
    "Goth":             ("💀🖼", "💀🔄", "💀📋"),
    "Volcano":          ("🌋🖼", "🌋🔄", "🌋📋"),
    "Arctic":           ("❄🖼", "❄🔄", "❄📋"),
    "Fairy Garden":     ("🧚🖼", "🧚🔄", "🧚📋"),
    "Mermaid":          ("🧜🖼", "🧜🔄", "🧜📋"),
    "Shark Bait":       ("🦈🖼", "🦈🔄", "🦈📋"),
    "Alien":            ("👽🖼", "👽🔄", "👽📋"),
    "Noodle":           ("🍜🖼", "🍜🔄", "🍜📋"),
    "Pancake":          ("🥞🖼", "🥞🔄", "🥞📋"),
    "Secret Skeleton":  ("☠🖼", "☠🔄", "☠📋"),
    "Secret Sakura":    ("🌸🖼", "🌸🔄", "🌸📋"),
    "Deep Ocean":       ("🌊🖼", "🌊🔄", "🌊📋"),
    "Blood Moon":       ("🌕🖼", "🌕🔄", "🌕📋"),
    "Ice Cave":         ("🧊🖼", "🧊🔄", "🧊📋"),
    "Cyber Otter":      ("🦦💻🖼", "🦦💻🔄", "🦦💻📋"),
    "Toxic Neon":       ("☢🖼", "☢🔄", "☢📋"),
    "Lava Cave":        ("🔥🖼", "🔥🔄", "🔥📋"),
    "Sunset Beach":     ("🌅🖼", "🌅🔄", "🌅📋"),
    "Midnight Forest":  ("🌙🖼", "🌙🔄", "🌙📋"),
    "Candy Land":       ("🍭🖼", "🍭🔄", "🍭📋"),
    "Zombie Apocalypse":("🧟🖼", "🧟🔄", "🧟📋"),
    "Dragon Fire":      ("🐉🖼", "🐉🔄", "🐉📋"),
    "Bubblegum":        ("🫧🖼", "🫧🔄", "🫧📋"),
    "Thunder Storm":    ("⚡🖼", "⚡🔄", "⚡📋"),
    "Rose Gold":        ("🌹🖼", "🌹🔄", "🌹📋"),
    "Space Cat":        ("🐱🖼", "🐱🔄", "🐱📋"),
    "Magic Mushroom":   ("🍄🖼", "🍄🔄", "🍄📋"),
    "Abyssal Void":     ("🕳🖼", "🕳🔄", "🕳📋"),
    "Spring Bloom":     ("🌷🖼", "🌷🔄", "🌷📋"),
    "Gold Rush":        ("💰🖼", "💰🔄", "💰📋"),
    "Nebula":           ("🌌🖼", "🌌🔄", "🌌📋"),
    "Purrfect Cats":    ("🐱🖼", "🐱🔄", "🐱📋"),
    "Good Dog":         ("🐶🖼", "🐶🔄", "🐶📋"),
    # Newest themes
    "Anime":            ("🌸🖼", "🌸🔄", "🌸📋"),
    "Waifu":            ("💖🖼", "💖🔄", "💖📋"),
    "Snake Pit":        ("🐍🖼", "🐍🔄", "🐍📋"),
    "Ghost":            ("👻🖼", "👻🔄", "👻📋"),
    "Slime":            ("🟢🖼", "🟢🔄", "🟢📋"),
    # Latest hidden themes
    "Crystal Cave":     ("💎🖼", "💎🔄", "💎📋"),
    "Glitch":           ("📡🖼", "📡🔄", "📡📋"),
    "Wild West":        ("🤠🖼", "🤠🔄", "🤠📋"),
    "Pirate":           ("🏴‍☠️🖼", "🏴‍☠️🔄", "🏴‍☠️📋"),
    "Deep Space":       ("🛸🖼", "🛸🔄", "🛸📋"),
    "Witch's Brew":     ("🧙🖼", "🧙🔄", "🧙📋"),
    "Lava Lamp":        ("🪔🖼", "🪔🔄", "🪔📋"),
    "Coral Reef":       ("🪸🖼", "🪸🔄", "🪸📋"),
    "Storm Cloud":      ("⛈🖼", "⛈🔄", "⛈📋"),
    "Golden Hour":      ("🌇🖼", "🌇🔄", "🌇📋"),
}

_DEFAULT_TAB_EMOJIS = ("🖼", "🔄", "📋")


def get_theme_tab_labels(theme_name: str) -> tuple[str, str, str]:
    """Return theme-specific labels for the Alpha, Converter, and History tabs.

    Each theme has its own emoji prefix from ``_THEME_TAB_EMOJIS``, so the
    tabs visually reflect the active theme.  The labels are *static* per theme
    (no cycling) — only the emoji prefix changes when a different theme is
    selected.
    """
    e = _THEME_TAB_EMOJIS.get(theme_name, _DEFAULT_TAB_EMOJIS)
    return (
        f"{e[0]}  Alpha Fixer",
        f"{e[1]}  Converter",
        f"{e[2]}  History",
    )


# Per-theme animated banner frames.  Themes listed here have a cycling banner;
# each element in the list is displayed in turn (one frame per ~800 ms).
# Themes not listed fall back to their single THEME_BANNER entry.
THEME_BANNER_FRAMES: dict[str, list[str]] = {
    # ---------------------------------------------------------------------------
    # Original preset themes
    # ---------------------------------------------------------------------------
    "Panda Dark": [
        "🐼  Alpha & RGBA Adjuster  |  File Converter",
        "🐼🎋  Alpha & RGBA Adjuster  |  File Converter  🎋🐼",
        "🐼✨  Alpha & RGBA Adjuster  |  File Converter  ✨🐼",
    ],
    "Panda Light": [
        "🐼  Alpha & RGBA Adjuster  |  File Converter  🤍",
        "🤍🐼  Alpha & RGBA Adjuster  |  File Converter  🐼🤍",
        "🐼🌸🤍  Alpha & RGBA Adjuster  |  File Converter  🤍🌸🐼",
    ],
    "Neon Panda": [
        "⚡🐼  Alpha & RGBA Adjuster  |  File Converter  🐼⚡",
        "🐼⚡🌟  Alpha & RGBA Adjuster  |  File Converter  🌟⚡🐼",
        "⚡✦🐼  Alpha & RGBA Adjuster  |  File Converter  🐼✦⚡",
    ],
    "Gore": [
        "🩸  Alpha & RGBA Adjuster  |  File Converter  🩸",
        "💀🩸  Alpha & RGBA Adjuster  |  File Converter  🩸💀",
        "🩸☠💀  Alpha & RGBA Adjuster  |  File Converter  💀☠🩸",
    ],
    "Bat Cave": [
        "🦇🌙💜  Alpha & RGBA Adjuster  |  File Converter  💜🌙🦇",
        "🌙🦇  Alpha & RGBA Adjuster  |  File Converter  🦇🌙",
        "💜🦇🌙  Alpha & RGBA Adjuster  |  File Converter  🌙🦇💜",
    ],
    "Rainbow Chaos": [
        "🌈  Alpha & RGBA Adjuster  |  File Converter  🌈",
        "🌈🦄  Alpha & RGBA Adjuster  |  File Converter  🦄🌈",
        "🌈✨🦄  Alpha & RGBA Adjuster  |  File Converter  🦄✨🌈",
    ],
    "Otter Cove": [
        "🦦🤘  Alpha & RGBA Adjuster  |  File Converter  🤘🦦",
        "🤘🦦🐟  Alpha & RGBA Adjuster  |  File Converter  🐟🦦🤘",
        "🦦💧🤘  Alpha & RGBA Adjuster  |  File Converter  🤘💧🦦",
    ],
    "Galaxy": [
        "✦  Alpha & RGBA Adjuster  |  File Converter  ✦",
        "⭐✦  Alpha & RGBA Adjuster  |  File Converter  ✦⭐",
        "✦🌌⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🌌✦",
    ],
    "Galaxy Otter": [
        "🦦✦  Alpha & RGBA Adjuster  |  File Converter  ✦🦦",
        "✦🦦⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🦦✦",
        "🦦🌌✦  Alpha & RGBA Adjuster  |  File Converter  ✦🌌🦦",
    ],
    "Goth": [
        "💀  Alpha & RGBA Adjuster  |  File Converter  💀",
        "💀🕷  Alpha & RGBA Adjuster  |  File Converter  🕷💀",
        "💀🖤🕷  Alpha & RGBA Adjuster  |  File Converter  🕷🖤💀",
    ],
    "Volcano": [
        "🌋  Alpha & RGBA Adjuster  |  File Converter  🔥",
        "🔥🌋  Alpha & RGBA Adjuster  |  File Converter  🌋🔥",
        "🌋💥🔥  Alpha & RGBA Adjuster  |  File Converter  🔥💥🌋",
    ],
    "Arctic": [
        "❄  Alpha & RGBA Adjuster  |  File Converter  ❄",
        "❄🧊  Alpha & RGBA Adjuster  |  File Converter  🧊❄",
        "❄✦🧊  Alpha & RGBA Adjuster  |  File Converter  🧊✦❄",
    ],
    "Fairy Garden": [
        "🧚✨🪄  Alpha & RGBA Adjuster  |  File Converter  🪄✨🧚",
        "✨🌟🧚  Alpha & RGBA Adjuster  |  File Converter  🧚🌟✨",
        "🪄💜✨  Alpha & RGBA Adjuster  |  File Converter  ✨💜🪄",
        "🌸🧚🌟  Alpha & RGBA Adjuster  |  File Converter  🌟🧚🌸",
    ],
    # ---------------------------------------------------------------------------
    # New preset themes
    # ---------------------------------------------------------------------------
    "Mermaid": [
        "🧜🐚  Alpha & RGBA Adjuster  |  File Converter  🐚🧜",
        "🐚🌊🧜  Alpha & RGBA Adjuster  |  File Converter  🧜🌊🐚",
        "🧜🐠🐚  Alpha & RGBA Adjuster  |  File Converter  🐚🐠🧜",
        "🌊🧜✨  Alpha & RGBA Adjuster  |  File Converter  ✨🧜🌊",
    ],
    "Shark Bait": [
        "🦈🩸  Alpha & RGBA Adjuster  |  File Converter  🩸🦈",
        "🩸🦈💦  Alpha & RGBA Adjuster  |  File Converter  💦🦈🩸",
        "🦈💥🩸  Alpha & RGBA Adjuster  |  File Converter  🩸💥🦈",
    ],
    "Alien": [
        "🛸👽  Alpha & RGBA Adjuster  |  File Converter  👽🛸",
        "👽🌌🛸  Alpha & RGBA Adjuster  |  File Converter  🛸🌌👽",
        "🛸⭐👽  Alpha & RGBA Adjuster  |  File Converter  👽⭐🛸",
    ],
    "Noodle": [
        "🍜🥢  Alpha & RGBA Adjuster  |  File Converter  🥢🍜",
        "🥢🍜♨  Alpha & RGBA Adjuster  |  File Converter  ♨🍜🥢",
        "🍜🫕🥢  Alpha & RGBA Adjuster  |  File Converter  🥢🫕🍜",
    ],
    "Pancake": [
        "🥞🍯  Alpha & RGBA Adjuster  |  File Converter  🍯🥞",
        "🥞🧈🍯  Alpha & RGBA Adjuster  |  File Converter  🍯🧈🥞",
        "🥞💛🍯  Alpha & RGBA Adjuster  |  File Converter  🍯💛🥞",
    ],
    # ---------------------------------------------------------------------------
    # Hidden / unlockable themes
    # ---------------------------------------------------------------------------
    "Secret Skeleton": [
        "☠  Alpha & RGBA Adjuster  |  File Converter  ☠",
        "☠💀  Alpha & RGBA Adjuster  |  File Converter  💀☠",
        "💀☠🦴  Alpha & RGBA Adjuster  |  File Converter  🦴☠💀",
    ],
    "Secret Sakura": [
        "🌸  Alpha & RGBA Adjuster  |  File Converter  🌸",
        "🌸🌺  Alpha & RGBA Adjuster  |  File Converter  🌺🌸",
        "🌺🌸🌷  Alpha & RGBA Adjuster  |  File Converter  🌷🌸🌺",
    ],
    "Deep Ocean": [
        "🌊🦑  Alpha & RGBA Adjuster  |  File Converter  🦑🌊",
        "🦑🐙🌊  Alpha & RGBA Adjuster  |  File Converter  🌊🐙🦑",
        "🌊🐠🦑  Alpha & RGBA Adjuster  |  File Converter  🦑🐠🌊",
        "🐙🌊🐟  Alpha & RGBA Adjuster  |  File Converter  🐟🌊🐙",
    ],
    "Blood Moon": [
        "🩸🌕  Alpha & RGBA Adjuster  |  File Converter  🌕🩸",
        "🌕🩸🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🩸🌕",
        "🩸🌑💀  Alpha & RGBA Adjuster  |  File Converter  💀🌑🩸",
    ],
    "Ice Cave": [
        "❄🧊  Alpha & RGBA Adjuster  |  File Converter  🧊❄",
        "🧊❄💎  Alpha & RGBA Adjuster  |  File Converter  💎❄🧊",
        "❄✦🧊  Alpha & RGBA Adjuster  |  File Converter  🧊✦❄",
    ],
    "Cyber Otter": [
        "🦦💻  Alpha & RGBA Adjuster  |  File Converter  💻🦦",
        "💻🦦⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡🦦💻",
        "🦦✦💻  Alpha & RGBA Adjuster  |  File Converter  💻✦🦦",
    ],
    "Toxic Neon": [
        "☢⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡☢",
        "⚡☢💚  Alpha & RGBA Adjuster  |  File Converter  💚☢⚡",
        "☢✦⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡✦☢",
    ],
    "Lava Cave": [
        "🌋🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🌋",
        "🔥🌋💥  Alpha & RGBA Adjuster  |  File Converter  💥🌋🔥",
        "🌋🔴🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🔴🌋",
    ],
    "Sunset Beach": [
        "🌅🏖  Alpha & RGBA Adjuster  |  File Converter  🏖🌅",
        "🏖🌅🌊  Alpha & RGBA Adjuster  |  File Converter  🌊🌅🏖",
        "🌅🌴🏖  Alpha & RGBA Adjuster  |  File Converter  🏖🌴🌅",
    ],
    "Midnight Forest": [
        "🌲🌙  Alpha & RGBA Adjuster  |  File Converter  🌙🌲",
        "🌙🌲🦉  Alpha & RGBA Adjuster  |  File Converter  🦉🌲🌙",
        "🌲✨🌙  Alpha & RGBA Adjuster  |  File Converter  🌙✨🌲",
    ],
    "Candy Land": [
        "🍭🌈  Alpha & RGBA Adjuster  |  File Converter  🌈🍭",
        "🌈🍭🍬  Alpha & RGBA Adjuster  |  File Converter  🍬🍭🌈",
        "🍭✨🌈  Alpha & RGBA Adjuster  |  File Converter  🌈✨🍭",
    ],
    "Zombie Apocalypse": [
        "🧟💀  Alpha & RGBA Adjuster  |  File Converter  💀🧟",
        "💀🧟🦠  Alpha & RGBA Adjuster  |  File Converter  🦠🧟💀",
        "🧟☣💀  Alpha & RGBA Adjuster  |  File Converter  💀☣🧟",
    ],
    "Dragon Fire": [
        "🐉🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🐉",
        "🔥🐉💥  Alpha & RGBA Adjuster  |  File Converter  💥🐉🔥",
        "🐉🔥🌋  Alpha & RGBA Adjuster  |  File Converter  🌋🔥🐉",
    ],
    "Bubblegum": [
        "🫧🍬  Alpha & RGBA Adjuster  |  File Converter  🍬🫧",
        "🍬🫧💜  Alpha & RGBA Adjuster  |  File Converter  💜🫧🍬",
        "🫧✨🍬  Alpha & RGBA Adjuster  |  File Converter  🍬✨🫧",
    ],
    "Thunder Storm": [
        "⚡🌩  Alpha & RGBA Adjuster  |  File Converter  🌩⚡",
        "🌩⚡🌪  Alpha & RGBA Adjuster  |  File Converter  🌪⚡🌩",
        "⚡🌑🌩  Alpha & RGBA Adjuster  |  File Converter  🌩🌑⚡",
    ],
    "Rose Gold": [
        "🌹✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌹",
        "✨🌹💫  Alpha & RGBA Adjuster  |  File Converter  💫🌹✨",
        "🌹🌸✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌸🌹",
    ],
    "Space Cat": [
        "🐱🚀  Alpha & RGBA Adjuster  |  File Converter  🚀🐱",
        "🚀🐱⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🐱🚀",
        "🐱🌌🚀  Alpha & RGBA Adjuster  |  File Converter  🚀🌌🐱",
    ],
    "Magic Mushroom": [
        "🍄✨  Alpha & RGBA Adjuster  |  File Converter  ✨🍄",
        "✨🍄🌟  Alpha & RGBA Adjuster  |  File Converter  🌟🍄✨",
        "🍄🌈✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌈🍄",
    ],
    "Abyssal Void": [
        "🕳🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🕳",
        "🌑🕳💜  Alpha & RGBA Adjuster  |  File Converter  💜🕳🌑",
        "🕳✦🌑  Alpha & RGBA Adjuster  |  File Converter  🌑✦🕳",
    ],
    "Spring Bloom": [
        "🌷🌿  Alpha & RGBA Adjuster  |  File Converter  🌿🌷",
        "🌿🌷🌸  Alpha & RGBA Adjuster  |  File Converter  🌸🌷🌿",
        "🌷✨🌿  Alpha & RGBA Adjuster  |  File Converter  🌿✨🌷",
    ],
    "Gold Rush": [
        "💰✦  Alpha & RGBA Adjuster  |  File Converter  ✦💰",
        "✦💰⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐💰✦",
        "💰🌟✦  Alpha & RGBA Adjuster  |  File Converter  ✦🌟💰",
    ],
    "Nebula": [
        "🌌💫  Alpha & RGBA Adjuster  |  File Converter  💫🌌",
        "💫🌌✦  Alpha & RGBA Adjuster  |  File Converter  ✦🌌💫",
        "🌌⭐💫  Alpha & RGBA Adjuster  |  File Converter  💫⭐🌌",
        "💫🔮🌌  Alpha & RGBA Adjuster  |  File Converter  🌌🔮💫",
    ],
    "Crystal Cave": [
        "💎❄  Alpha & RGBA Adjuster  |  File Converter  ❄💎",
        "✦💎🔷  Alpha & RGBA Adjuster  |  File Converter  🔷💎✦",
        "❄💎✨  Alpha & RGBA Adjuster  |  File Converter  ✨💎❄",
        "🔷✦💎  Alpha & RGBA Adjuster  |  File Converter  💎✦🔷",
    ],
    "Glitch": [
        "📡⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡📡",
        "⚡📡💀  Alpha & RGBA Adjuster  |  File Converter  💀📡⚡",
        "📡🔴⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡🔴📡",
        "⚡💜📡  Alpha & RGBA Adjuster  |  File Converter  📡💜⚡",
    ],
    "Wild West": [
        "🤠⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🤠",
        "⭐🤠🌵  Alpha & RGBA Adjuster  |  File Converter  🌵🤠⭐",
        "🤠🌟⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🌟🤠",
        "🌵⭐🤠  Alpha & RGBA Adjuster  |  File Converter  🤠⭐🌵",
    ],
    "Pirate": [
        "🏴‍☠️⚓  Alpha & RGBA Adjuster  |  File Converter  ⚓🏴‍☠️",
        "⚓🏴‍☠️💀  Alpha & RGBA Adjuster  |  File Converter  💀🏴‍☠️⚓",
        "🏴‍☠️⚔️⚓  Alpha & RGBA Adjuster  |  File Converter  ⚓⚔️🏴‍☠️",
        "💀⚓🏴‍☠️  Alpha & RGBA Adjuster  |  File Converter  🏴‍☠️⚓💀",
    ],
    "Deep Space": [
        "🛸🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🛸",
        "🌑🛸⭐  Alpha & RGBA Adjuster  |  File Converter  ⭐🛸🌑",
        "🛸🪐🌑  Alpha & RGBA Adjuster  |  File Converter  🌑🪐🛸",
        "⭐🌑🛸  Alpha & RGBA Adjuster  |  File Converter  🛸🌑⭐",
    ],
    "Witch's Brew": [
        "🧙🫧  Alpha & RGBA Adjuster  |  File Converter  🫧🧙",
        "🫧🧙🍄  Alpha & RGBA Adjuster  |  File Converter  🍄🧙🫧",
        "🧙🌿🫧  Alpha & RGBA Adjuster  |  File Converter  🫧🌿🧙",
        "🍄🫧🧙  Alpha & RGBA Adjuster  |  File Converter  🧙🫧🍄",
    ],
    "Lava Lamp": [
        "🪔🔥  Alpha & RGBA Adjuster  |  File Converter  🔥🪔",
        "🔥🪔🫧  Alpha & RGBA Adjuster  |  File Converter  🫧🪔🔥",
        "🪔✨🔥  Alpha & RGBA Adjuster  |  File Converter  🔥✨🪔",
        "🫧🔥🪔  Alpha & RGBA Adjuster  |  File Converter  🪔🔥🫧",
    ],
    "Coral Reef": [
        "🪸🐠  Alpha & RGBA Adjuster  |  File Converter  🐠🪸",
        "🐠🪸🌊  Alpha & RGBA Adjuster  |  File Converter  🌊🪸🐠",
        "🪸🫧🐠  Alpha & RGBA Adjuster  |  File Converter  🐠🫧🪸",
        "🌊🐠🪸  Alpha & RGBA Adjuster  |  File Converter  🪸🐠🌊",
    ],
    "Storm Cloud": [
        "⛈⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡⛈",
        "⚡⛈🌧  Alpha & RGBA Adjuster  |  File Converter  🌧⛈⚡",
        "⛈💨⚡  Alpha & RGBA Adjuster  |  File Converter  ⚡💨⛈",
        "🌧⚡⛈  Alpha & RGBA Adjuster  |  File Converter  ⛈⚡🌧",
    ],
    "Golden Hour": [
        "🌇✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌇",
        "✨🌇🌅  Alpha & RGBA Adjuster  |  File Converter  🌅🌇✨",
        "🌇🌟✨  Alpha & RGBA Adjuster  |  File Converter  ✨🌟🌇",
        "🌅✨🌇  Alpha & RGBA Adjuster  |  File Converter  🌇✨🌅",
    ],
}
THEME_BANNER_FRAMES = {
    name: [_brand_banner(frame) for frame in frames]
    for name, frames in THEME_BANNER_FRAMES.items()
}


def get_theme_banner_frames(theme_name: str) -> list[str]:
    """Return the banner frame list for *theme_name*.

    Always returns a single-element list — the static themed banner text.
    Emoji cycling was removed because the animated SVG badge in the toolbar
    already provides visual animation, and cycling text in the header is
    distracting rather than useful.
    """
    return [get_theme_banner(theme_name)]


def _get_tooltip_css(t: dict, tooltip_style: str = "Auto (follow theme)") -> str:
    """Return a per-theme QToolTip CSS rule that matches each theme's visual style.

    When *tooltip_style* is "Auto (follow theme)" (the default) the style is
    derived from the active theme's visual identity.  Any other value forces a
    fixed style regardless of the current theme:
      Angular   – zero radius, left-accent bar, bold
      Bubbly    – large radius (14 px), prominent coloured border
      Rounded   – medium radius (10 px), standard border
      Icy       – alternating corners (0 / 10 px), top-accent bar
      Wavy      – alternating wide/narrow corners (12/2 px)
      Neon      – zero radius, double-thick glow border, monospace text
      Classic   – plain black background, white text, grey border
    """
    name    = t.get("name",    "")
    accent  = t.get("accent",  "#e94560")
    surface = t.get("surface", "#16213e")
    text    = t.get("text",    "#eaeaea")

    # ── Forced style overrides ──────────────────────────────────────────────
    if tooltip_style == "Angular":
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-left: 3px solid {accent};
    border-radius: 0px;
    padding: 4px 8px;
    font-weight: 700;
    letter-spacing: 0.5px;
}}"""
    if tooltip_style == "Bubbly":
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 2px solid {accent};
    border-radius: 14px;
    padding: 5px 12px;
}}"""
    if tooltip_style == "Rounded":
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-radius: 10px;
    padding: 5px 11px;
}}"""
    if tooltip_style == "Icy":
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-top: 2px solid {accent};
    border-radius: 0px 10px 0px 10px;
    padding: 4px 10px;
}}"""
    if tooltip_style == "Wavy":
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 2px solid {accent};
    border-radius: 12px 2px 12px 2px;
    padding: 4px 10px;
}}"""
    if tooltip_style == "Neon":
        return f"""QToolTip {{
    background-color: #0a0a0a;
    color: {accent};
    border: 2px solid {accent};
    border-radius: 0px;
    padding: 4px 10px;
    font-family: "Courier New", monospace;
    font-weight: 700;
    letter-spacing: 1px;
}}"""
    if tooltip_style == "Classic":
        return """QToolTip {
    background-color: #1e1e1e;
    color: #f0f0f0;
    border: 1px solid #555555;
    border-radius: 4px;
    padding: 4px 8px;
}"""
    # ── Angular/grim themes – zero radius, left-accent bar, bold text ──────
    _ANGULAR = {
        "Gore", "Goth", "Galaxy", "Abyssal Void", "Alien", "Zombie Apocalypse",
        "Thunder Storm", "Blood Moon", "Toxic Neon", "Lava Cave", "Volcano",
        "Dragon Fire", "Secret Skeleton", "Gold Rush", "Bat Cave",
        "Glitch", "Pirate", "Storm Cloud",
    }
    if name in _ANGULAR:
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-left: 3px solid {accent};
    border-radius: 0px;
    padding: 4px 8px;
    font-weight: 700;
    letter-spacing: 0.5px;
}}"""

    # ── Very rounded/playful themes – large radius, prominent border ────────
    _BUBBLY = {
        "Candy Land", "Bubblegum", "Fairy Garden", "Rainbow Chaos",
        "Pancake", "Secret Sakura", "Magic Mushroom", "Spring Bloom",
        "Sunset Beach", "Midnight Forest",
        "Witch's Brew", "Lava Lamp", "Golden Hour",
    }
    if name in _BUBBLY:
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 2px solid {accent};
    border-radius: 14px;
    padding: 5px 12px;
}}"""

    # ── Wavy/organic themes – alternating corner radius ─────────────────────
    _WAVY = {
        "Noodle", "Nebula", "Galaxy Otter", "Mermaid", "Wild West",
    }
    if name in _WAVY:
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 2px solid {accent};
    border-radius: 12px 2px 12px 2px;
    padding: 4px 10px;
}}"""

    # ── Ice/Crystal themes – top & right accent, angled corners ────────────
    _ICE = {
        "Ice Cave", "Arctic", "Cyber Otter", "Deep Ocean", "Crystal Cave",
    }
    if name in _ICE:
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-top: 2px solid {accent};
    border-radius: 0px 10px 0px 10px;
    padding: 4px 10px;
}}"""

    # ── Ocean/water themes – smooth bubbles ─────────────────────────────────
    _OCEAN = {
        "Otter Cove", "Shark Bait", "Coral Reef",
    }
    if name in _OCEAN:
        return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-bottom: 3px solid {accent};
    border-radius: 10px;
    padding: 4px 10px;
}}"""

    # ── Space/cosmos themes – glowing dark ──────────────────────────────────
    _SPACE = {
        "Deep Space",
    }
    if name in _SPACE:
        return f"""QToolTip {{
    background-color: #030308;
    color: {text};
    border: 1px solid {accent};
    border-radius: 4px;
    padding: 4px 10px;
    font-family: "Courier New", monospace;
}}"""

    # ── Default – slightly more padding than the base stylesheet ────────────
    return f"""QToolTip {{
    background-color: {surface};
    color: {text};
    border: 1px solid {accent};
    border-radius: 6px;
    padding: 5px 10px;
}}"""


def _get_theme_extra_css(t: dict) -> str:
    """Return extra theme-specific CSS overrides that go beyond simple colour swaps.

    These rules give each theme a distinct *visual shape* — rounded vs angular,
    grim vs playful, fiery vs icy — so themes feel truly different rather than
    just recoloured versions of the default layout.
    """
    name = t.get("name", "")

    # ------------------------------------------------------------------ Gore
    if name == "Gore":
        return """
/* Gore: sharp-edged, blood-drip buttons */
QPushButton {
    border-radius: 2px;
    border-bottom: 3px solid #880000;
    border-right: 2px solid #660000;
    letter-spacing: 1px;
    text-transform: uppercase;
}
QPushButton:hover { border-bottom-color: #cc0000; }
QGroupBox {
    border: 1px dashed #660000;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 2px; }
"""

    # ----------------------------------------------------------------- Bat Cave
    if name == "Bat Cave":
        return """
/* Bat Cave: asymmetric sharp-cornered gothic widgets */
QPushButton {
    border-radius: 0px 8px 0px 8px;
    border-left: 3px solid #7b2dff;
}
QGroupBox {
    border: 1px solid #2a1a4a;
    border-top: 2px solid #7b2dff;
    border-radius: 0px;
    font-weight: 700;
}
QTabBar::tab { border-radius: 8px 0px 0px 0px; }
"""

    # ---------------------------------------------------------------- Rainbow Chaos
    if name == "Rainbow Chaos":
        return """
/* Rainbow Chaos: maximum rounded pill shapes */
QPushButton {
    border-radius: 20px;
    border: 3px solid #ff00cc;
    font-weight: 900;
}
QPushButton:hover { border-color: #00ffff; }
QTabBar::tab {
    border-radius: 16px 16px 0px 0px;
    min-width: 80px;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 14px; }
QGroupBox { border-radius: 14px; }
"""

    # --------------------------------------------------------------- Fairy Garden
    if name == "Fairy Garden":
        return """
/* Fairy Garden: very soft rounded magical elements */
QPushButton {
    border-radius: 14px;
    border: 1px solid #cc88ff;
    padding: 8px 20px;
}
QPushButton:hover { border: 2px solid #ffaaff; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 10px; }
QGroupBox { border-radius: 12px; border: 1px solid #aa44ff; }
QTabBar::tab { border-radius: 12px 12px 0px 0px; }
"""

    # -------------------------------------------------------------------- Goth
    if name == "Goth":
        return """
/* Goth: angular with double-border accent */
QPushButton {
    border-radius: 0px;
    border: 2px solid #8800aa;
    border-bottom: 4px solid #660088;
    text-transform: uppercase;
    letter-spacing: 2px;
}
QGroupBox {
    border: 2px solid #8800aa;
    border-radius: 0px;
    font-weight: 700;
    text-transform: uppercase;
}
QTabBar::tab { border-radius: 0px; }
QLineEdit, QComboBox { border-radius: 0px; }
"""

    # ----------------------------------------------------------------- Mermaid
    if name == "Mermaid":
        return """
/* Mermaid: iridescent wave-scale alternating radius */
QPushButton {
    border-radius: 14px 2px 14px 2px;
    border: 1px solid #00ccaa;
    font-weight: 600;
}
QPushButton:hover { border: 2px solid #00ffcc; }
QTabBar::tab { border-radius: 14px 2px 0px 0px; }
QGroupBox { border-radius: 12px; border: 1px solid #00aacc; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 10px; }
"""

    # ----------------------------------------------------------------- Deep Ocean
    if name == "Deep Ocean":
        return """
/* Deep Ocean: smooth bioluminescent round shapes */
QPushButton {
    border-radius: 18px;
    border: 1px solid #0088cc;
    border-bottom: 2px solid #005599;
    font-weight: 600;
}
QPushButton:hover { border-color: #00aaee; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
QGroupBox { border-radius: 16px; border: 1px solid #0088cc; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 14px; }
"""

    # ---------------------------------------------------------------- Volcano
    if name == "Volcano":
        return """
/* Volcano: dramatic jagged fire-mouth bottom-glow shapes */
QPushButton {
    border-radius: 0px 8px 0px 8px;
    border-bottom: 4px solid #cc2200;
    border: 2px solid #ff4400;
    font-weight: 700;
    letter-spacing: 1px;
}
QPushButton:hover { border-bottom-color: #ff4400; border-color: #ff6622; }
QTabBar::tab { border-radius: 0px 6px 0px 0px; }
QGroupBox { border: 1px solid #ff4400; border-top: 2px solid #ff6600; border-radius: 0px; }
QLineEdit, QComboBox { border-radius: 0px; }
"""

    # ---------------------------------------------------------------- Lava Cave
    if name == "Lava Cave":
        return """
/* Lava Cave: rough volcanic rock corners, glowing seams */
QPushButton {
    border-radius: 4px 0px 4px 0px;
    border-bottom: 3px solid #992200;
    border: 1px solid #cc3300;
    font-weight: 600;
}
QPushButton:hover { border-bottom-color: #ee4400; border-color: #ee4400; }
QTabBar::tab { border-radius: 4px 4px 0px 0px; }
QGroupBox { border: 1px solid #cc3300; border-radius: 0px; }
"""

    # ------------------------------------------------------------------ Arctic
    if name == "Arctic":
        return """
/* Arctic: clean crisp minimal ice-shelf shapes */
QPushButton {
    border-radius: 0px 10px 0px 10px;
    border: 1px solid #44aaff;
    letter-spacing: 0.5px;
}
QPushButton:hover { border: 2px solid #aaddff; }
QGroupBox { border: 1px solid #22aaff; border-radius: 0px 8px 0px 8px; }
QTabBar::tab { border-radius: 8px 0px 0px 0px; }
QLineEdit, QComboBox { border-radius: 0px 8px 0px 8px; }
"""

    # ------------------------------------------------------------------ Ice Cave
    if name == "Ice Cave":
        return """
/* Ice Cave: crystalline stalactite-inspired angular shapes */
QPushButton {
    border-radius: 12px 0px 12px 0px;
    border: 1px solid #88ddff;
    border-top: 2px solid #aaddff;
    letter-spacing: 0.5px;
}
QPushButton:hover { border-color: #bbddff; }
QGroupBox { border: 1px solid #66ccff; border-top: 3px solid #aaddff; border-radius: 0px 12px 0px 12px; }
QTabBar::tab { border-radius: 0px 12px 0px 0px; }
QLineEdit, QComboBox { border-radius: 10px 0px 10px 0px; }
"""

    # --------------------------------------------------------------- Otter Cove
    if name == "Otter Cove":
        return """
/* Otter Cove: warm rounded beach-rock organic shapes */
QPushButton {
    border-radius: 16px;
    border: 2px solid #a06030;
}
QPushButton:hover { border-color: #e8a040; }
QGroupBox { border-radius: 12px; border: 1px solid #a06030; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 12px; }
"""

    # --------------------------------------------------------------- Galaxy Otter
    if name == "Galaxy Otter":
        return """
/* Galaxy Otter: playful cosmic-organic blend shapes */
QPushButton {
    border-radius: 12px 2px 12px 2px;
    border: 2px solid #a06aff;
}
QPushButton:hover { border-color: #cc99ff; }
QGroupBox { border-radius: 10px 2px 10px 2px; border: 1px solid #a06aff; }
QTabBar::tab { border-radius: 10px 2px 0px 0px; }
"""

    # -------------------------------------------------------------- Galaxy
    if name == "Galaxy":
        return """
/* Galaxy: angular cosmic shapes with star-map precision */
QPushButton {
    border-radius: 2px;
    border: 1px solid #4477ff;
    border-left: 3px solid #6699ff;
    letter-spacing: 1px;
    font-weight: 700;
}
QPushButton:hover { border-color: #88aaff; border-left-color: #aabbff; }
QGroupBox { border: 1px solid #4477ff; border-top: 2px solid #6699ff; border-radius: 2px; }
QTabBar::tab { border-radius: 2px 8px 0px 0px; }
QLineEdit, QComboBox { border-radius: 2px; }
"""

    # -------------------------------------------------------------- Nebula
    if name == "Nebula":
        return """
/* Nebula: soft cosmic cloud shapes with purple-magenta glow */
QPushButton {
    border-radius: 16px 4px 16px 4px;
    border: 2px solid #aa44ff;
}
QPushButton:hover { border-color: #cc88ff; }
QGroupBox { border: 1px solid #aa44ff; border-top: 3px solid #cc88ff; border-radius: 14px 4px 14px 4px; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 12px; }
"""

    # -------------------------------------------------------------- Abyssal Void
    if name == "Abyssal Void":
        return """
/* Abyssal Void: ultra-minimal zero-radius void shapes */
QPushButton {
    border-radius: 0px;
    border: 1px solid #4400aa;
    border-left: 3px solid #6600cc;
    letter-spacing: 2px;
    text-transform: uppercase;
    font-weight: 700;
}
QPushButton:hover { border-left-color: #8844ff; }
QGroupBox { border: 1px solid #4400aa; border-top: 2px solid #6600cc; border-radius: 0px; }
QTabBar::tab { border-radius: 0px; }
QLineEdit, QComboBox { border-radius: 0px; }
"""

    # --------------------------------------------------------------- Panda themes
    if name == "Panda Dark":
        return """
/* Panda Dark: bold rounded panda-style with contrast border */
QPushButton {
    border-radius: 10px;
    border: 2px solid #e94560;
    font-weight: 700;
}
QPushButton:hover { border-color: #ff6680; }
QGroupBox { border: 1px solid #e94560; border-top: 2px solid #e94560; border-radius: 8px; }
QTabBar::tab { border-radius: 10px 10px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 8px; }
"""

    if name == "Panda Light":
        return """
/* Panda Light: soft white rounded panda shapes */
QPushButton {
    border-radius: 12px;
    border: 2px solid #e94560;
    font-weight: 600;
}
QPushButton:hover { border-color: #ff6680; }
QGroupBox { border: 1px solid #e94560; border-top: 2px solid #e94560; border-radius: 10px; }
QTabBar::tab { border-radius: 12px 12px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 10px; }
"""

    if name == "Neon Panda":
        return """
/* Neon Panda: electric neon glow panda shapes */
QPushButton {
    border-radius: 8px;
    border: 2px solid #ff44aa;
    letter-spacing: 0.5px;
}
QPushButton:hover { border-color: #ff88cc; }
QTabBar::tab { border-radius: 8px 8px 0px 0px; }
QGroupBox { border: 1px solid #ff44aa; border-radius: 8px; }
"""

    # --------------------------------------------------------------- Shark Bait
    if name == "Shark Bait":
        return """
/* Shark Bait: jagged bitten edges, ocean-predator style */
QPushButton {
    border-radius: 2px 10px 2px 10px;
    border-top: 2px solid #1177aa;
    border-bottom: 3px solid #cc0033;
}
QPushButton:hover { border-bottom-color: #ff0044; border-top-color: #44aadd; }
QGroupBox {
    border: 1px solid #1177aa;
    border-top: 2px solid #cc0033;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 6px 2px 0px 0px; }
"""

    # --------------------------------------------------------------- Alien
    if name == "Alien":
        return """
/* Alien: hexagonal/tech shapes with green glow */
QPushButton {
    border-radius: 0px 8px 0px 8px;
    border: 1px solid #00cc44;
    letter-spacing: 1px;
    text-transform: uppercase;
}
QPushButton:hover { border: 2px solid #00ff66; }
QGroupBox {
    border: 1px solid #00cc44;
    border-top: 2px solid #00ff66;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 0px 8px 0px 0px; }
QLineEdit, QComboBox, QSpinBox { border-radius: 0px; border: 1px solid #00cc44; }
"""

    # --------------------------------------------------------------- Secret Skeleton
    if name == "Secret Skeleton":
        return """
/* Skeleton: stark angular bone-white on black */
QPushButton {
    border-radius: 0px;
    border: 2px solid #888888;
    border-bottom: 4px solid #444444;
    letter-spacing: 2px;
    text-transform: uppercase;
}
QPushButton:hover { border-color: #ffffff; border-bottom-color: #aaaaaa; }
QGroupBox {
    border: 1px dashed #666666;
    border-radius: 0px;
    font-weight: 700;
}
QTabBar::tab { border-radius: 0px; }
QLineEdit, QComboBox { border-radius: 0px; border: 1px solid #666666; }
"""

    # --------------------------------------------------------------- Secret Sakura
    if name == "Secret Sakura":
        return """
/* Sakura: delicate soft pink petals, very rounded */
QPushButton {
    border-radius: 16px;
    border: 1px solid #ffaacc;
    padding: 8px 18px;
}
QPushButton:hover { border: 2px solid #ff77aa; }
QLineEdit, QComboBox, QSpinBox { border-radius: 12px; border: 1px solid #ffaacc; }
QGroupBox { border-radius: 14px; border: 1px solid #ffaacc; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
"""

    # --------------------------------------------------------------- Blood Moon
    if name == "Blood Moon":
        return """
/* Blood Moon: dramatic dark crimson with sharp glowing base */
QPushButton {
    border-radius: 4px 4px 0px 0px;
    border: 1px solid #880000;
    border-bottom: 3px solid #cc0000;
    letter-spacing: 1px;
}
QPushButton:hover { border-bottom-color: #ff2200; border-color: #cc0000; }
QGroupBox {
    border: 1px solid #660000;
    border-top: 2px solid #cc0000;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 4px 4px 0px 0px; }
"""

    # --------------------------------------------------------------- Cyber Otter
    if name == "Cyber Otter":
        return """
/* Cyber Otter: warm organic rounded shapes with digital accent */
QPushButton {
    border-radius: 10px;
    border: 2px solid #4488ff;
    letter-spacing: 0.5px;
}
QPushButton:hover { border-color: #88aaff; }
QGroupBox { border-radius: 10px; border: 1px solid #4488ff; }
QTabBar::tab { border-radius: 10px 10px 0px 0px; }
"""

    # --------------------------------------------------------------- Toxic Neon
    if name == "Toxic Neon":
        return """
/* Toxic Neon: radioactive sharp edges with green/yellow glow */
QPushButton {
    border-radius: 2px;
    border: 2px solid #44ff00;
    border-bottom: 3px solid #88ff00;
    letter-spacing: 1px;
}
QPushButton:hover { border-color: #aaff44; }
QGroupBox {
    border: 1px solid #44ff00;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 2px 2px 0px 0px; }
QLineEdit, QComboBox { border-radius: 0px; border: 1px solid #44ff00; }
"""

    # --------------------------------------------------------------- Sunset Beach
    if name == "Sunset Beach":
        return """
/* Sunset Beach: warm organic rounded with beach vibes */
QPushButton {
    border-radius: 12px;
    border: 1px solid #ff8844;
    padding: 8px 18px;
}
QPushButton:hover { border: 2px solid #ffaa66; }
QLineEdit, QComboBox, QSpinBox { border-radius: 10px; }
QGroupBox { border-radius: 12px; border: 1px solid #ff8844; }
QTabBar::tab { border-radius: 12px 12px 0px 0px; }
"""

    # --------------------------------------------------------------- Midnight Forest
    if name == "Midnight Forest":
        return """
/* Midnight Forest: organic mossy rounded dark shapes */
QPushButton {
    border-radius: 8px;
    border: 1px solid #336622;
    border-bottom: 2px solid #224411;
}
QPushButton:hover { border-color: #559933; }
QGroupBox {
    border: 1px solid #336622;
    border-top: 2px solid #559933;
    border-radius: 6px;
}
QTabBar::tab { border-radius: 8px 8px 0px 0px; }
"""

    # --------------------------------------------------------------- Candy Land
    if name == "Candy Land":
        return """
/* Candy Land: bright pill shapes, super rounded candy style */
QPushButton {
    border-radius: 22px;
    border: 3px solid #ff44aa;
    font-weight: 900;
    padding: 6px 20px;
}
QPushButton:hover { border-color: #ff88cc; }
QLineEdit, QComboBox, QSpinBox { border-radius: 16px; }
QGroupBox { border-radius: 16px; border: 2px solid #ff44aa; }
QTabBar::tab { border-radius: 16px 16px 0px 0px; min-width: 80px; }
"""

    # --------------------------------------------------------------- Zombie Apocalypse
    if name == "Zombie Apocalypse":
        return """
/* Zombie Apocalypse: decayed rough cracked UI */
QPushButton {
    border-radius: 2px;
    border: 2px dashed #446633;
    border-bottom: 3px solid #223322;
    letter-spacing: 1px;
}
QPushButton:hover { border-style: solid; border-color: #55aa44; }
QGroupBox {
    border: 1px dashed #446633;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 2px; }
QLineEdit, QComboBox { border-radius: 0px; border: 1px dashed #446633; }
"""

    # --------------------------------------------------------------- Dragon Fire
    if name == "Dragon Fire":
        return """
/* Dragon Fire: fierce angular with bottom-glow fire */
QPushButton {
    border-radius: 4px 4px 0px 0px;
    border: 1px solid #cc4400;
    border-bottom: 4px solid #ff6600;
    letter-spacing: 1px;
    text-transform: uppercase;
}
QPushButton:hover { border-bottom-color: #ff9900; border-color: #ff6600; }
QGroupBox {
    border: 1px solid #cc4400;
    border-top: 2px solid #ff6600;
    border-radius: 2px;
}
QTabBar::tab { border-radius: 4px 4px 0px 0px; }
"""

    # --------------------------------------------------------------- Bubblegum
    if name == "Bubblegum":
        return """
/* Bubblegum: bubble-soft very rounded pink shapes */
QPushButton {
    border-radius: 18px;
    border: 2px solid #ff66bb;
    padding: 7px 20px;
}
QPushButton:hover { border: 3px solid #ff99dd; }
QLineEdit, QComboBox, QSpinBox { border-radius: 14px; }
QGroupBox { border-radius: 16px; border: 2px solid #ff66bb; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
"""

    # --------------------------------------------------------------- Thunder Storm
    if name == "Thunder Storm":
        return """
/* Thunder Storm: lightning-bolt jagged edges */
QPushButton {
    border-radius: 0px 8px 0px 8px;
    border: 2px solid #6644cc;
    border-left: 3px solid #9966ff;
    letter-spacing: 1px;
}
QPushButton:hover { border-left-color: #bbaaff; border-color: #9966ff; }
QGroupBox {
    border: 1px solid #6644cc;
    border-top: 3px solid #9966ff;
    border-radius: 0px;
}
QTabBar::tab { border-radius: 0px 8px 0px 0px; }
QLineEdit, QComboBox { border-radius: 2px; }
"""

    # --------------------------------------------------------------- Rose Gold
    if name == "Rose Gold":
        return """
/* Rose Gold: elegant soft gold-pink rounded */
QPushButton {
    border-radius: 10px;
    border: 1px solid #cc8866;
    letter-spacing: 0.5px;
}
QPushButton:hover { border: 2px solid #ffaa88; }
QLineEdit, QComboBox, QSpinBox { border-radius: 8px; border: 1px solid #cc8866; }
QGroupBox { border-radius: 10px; border: 1px solid #cc8866; }
QTabBar::tab { border-radius: 10px 10px 0px 0px; }
"""

    # --------------------------------------------------------------- Space Cat
    if name == "Space Cat":
        return """
/* Space Cat: cosmic rounded with orbit-ring accents */
QPushButton {
    border-radius: 10px;
    border: 1px solid #5533cc;
    border-top: 2px solid #8866ff;
}
QPushButton:hover { border-top-color: #aaaaff; border-color: #8866ff; }
QGroupBox {
    border: 1px solid #5533cc;
    border-top: 2px solid #8866ff;
    border-radius: 8px;
}
QTabBar::tab { border-radius: 10px 10px 0px 0px; }
"""

    # --------------------------------------------------------------- Magic Mushroom
    if name == "Magic Mushroom":
        return """
/* Magic Mushroom: psychedelic caps, mushroom-dome rounded */
QPushButton {
    border-radius: 16px 16px 4px 4px;
    border: 2px solid #aa44cc;
    padding: 8px 18px;
}
QPushButton:hover { border-color: #cc66ee; }
QLineEdit, QComboBox, QSpinBox { border-radius: 12px; }
QGroupBox { border-radius: 14px 14px 4px 4px; border: 1px solid #aa44cc; }
QTabBar::tab { border-radius: 14px 14px 0px 0px; }
"""

    # --------------------------------------------------------------- Spring Bloom
    if name == "Spring Bloom":
        return """
/* Spring Bloom: fresh floral soft rounded shapes */
QPushButton {
    border-radius: 14px;
    border: 1px solid #66aa44;
    padding: 8px 18px;
}
QPushButton:hover { border: 2px solid #88cc66; }
QLineEdit, QComboBox, QSpinBox { border-radius: 10px; }
QGroupBox { border-radius: 12px; border: 1px solid #66aa44; }
QTabBar::tab { border-radius: 12px 12px 0px 0px; }
"""

    # --------------------------------------------------------------- Gold Rush
    if name == "Gold Rush":
        return """
/* Gold Rush: bold sharp western-style with gold bottom accent */
QPushButton {
    border-radius: 4px;
    border: 1px solid #cc8800;
    border-bottom: 3px solid #ffaa00;
    letter-spacing: 1px;
    text-transform: uppercase;
    font-weight: 700;
}
QPushButton:hover { border-bottom-color: #ffcc00; border-color: #ffaa00; }
QGroupBox {
    border: 1px solid #cc8800;
    border-top: 2px solid #ffaa00;
    border-radius: 2px;
}
QTabBar::tab { border-radius: 4px 4px 0px 0px; }
"""

    # ----------------------------------------------------------------- Noodle
    if name == "Noodle":
        return """
/* Noodle: wavy organic shapes like dangling noodles */
QPushButton {
    border-radius: 20px 4px 20px 4px;
    border: 2px solid #ffdd44;
    font-weight: 600;
}
QPushButton:hover { border-color: #ffe77a; }
QGroupBox { border: 1px solid #ffdd44; border-radius: 16px 4px 16px 4px; }
QTabBar::tab { border-radius: 16px 4px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 14px 2px 14px 2px; }
"""

    # ----------------------------------------------------------------- Pancake
    if name == "Pancake":
        return """
/* Pancake: thick round stacked shapes like a stack of pancakes */
QPushButton {
    border-radius: 18px;
    border: 3px solid #d4860a;
    border-bottom: 5px solid #994400;
    font-weight: 700;
}
QPushButton:hover { border-color: #ffaa33; border-bottom-color: #cc5500; }
QGroupBox {
    border: 2px solid #d4860a;
    border-bottom: 4px solid #994400;
    border-radius: 14px;
}
QTabBar::tab { border-radius: 18px 18px 0px 0px; min-height: 32px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 14px; }
"""

    # ----------------------------------------------------------------- Purrfect Cats
    if name == "Purrfect Cats":
        return """
/* Purrfect Cats: warm rounded shapes, cosy cat vibes */
QPushButton {
    border-radius: 12px;
    border-bottom: 3px solid #b05a1a;
}
QPushButton:hover { border-bottom-color: #e87a2a; }
QGroupBox { border-radius: 10px; }
QTabBar::tab { border-radius: 12px 12px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 10px; }
"""

    # ----------------------------------------------------------------- Good Dog
    if name == "Good Dog":
        return """
/* Good Dog: friendly rounded, warm golden */
QPushButton {
    border-radius: 10px;
    border-bottom: 3px solid #996620;
}
QPushButton:hover { border-bottom-color: #cc9933; }
QGroupBox { border-radius: 10px; }
QTabBar::tab { border-radius: 10px 10px 0px 0px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { border-radius: 10px; }
"""

    return ""


def _get_theme_gradient_css(t: dict) -> str:
    """Return a QMainWindow background gradient for themes that benefit from it.

    Using CSS ``qlineargradient`` on QMainWindow gives themes a subtle depth
    that makes them look far more designed than a flat solid colour.  Only
    applied where it genuinely improves the look; returns "" for flat themes.
    """
    name = t.get("name", "")
    bg   = t.get("background", "#1a1a2e")
    surf = t.get("surface",    "#16213e")
    acc  = t.get("accent",     "#e94560")

    # ── Deep, dark themes — subtle top→bottom gradient ──────────────────
    if name in {"Abyssal Void", "Galaxy", "Nebula", "Blood Moon"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {bg}, stop:1 {surf});
}}"""

    # ── Watery themes — soft diagonal ocean-depth gradient ──────────────
    if name in {"Deep Ocean", "Mermaid", "Otter Cove", "Shark Bait"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0, y1:0, x2:0.3, y2:1,
        stop:0 {bg}, stop:0.6 {surf}, stop:1 {bg});
}}"""

    # ── Fire / lava themes — bottom glow effect ──────────────────────────
    if name in {"Volcano", "Lava Cave", "Dragon Fire", "Gore"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0, y1:1, x2:0, y2:0,
        stop:0 {acc}22, stop:0.4 {bg}, stop:1 {surf});
}}"""

    # ── Ice / crystal themes — top light, bottom dark ────────────────────
    if name in {"Ice Cave", "Arctic", "Cyber Otter"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {surf}, stop:0.5 {bg}, stop:1 {bg});
}}"""

    # ── Candy / pastel themes — diagonal pastel wash ─────────────────────
    if name in {"Candy Land", "Fairy Garden", "Secret Sakura", "Spring Bloom",
                "Rainbow Chaos", "Bubblegum"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {bg}, stop:0.5 {surf}, stop:1 {bg});
}}"""

    # ── Night / space themes — radial depth glow ─────────────────────────
    if name in {"Midnight Forest", "Alien", "Magic Mushroom", "Toxic Neon"}:
        return f"""QMainWindow {{
    background: qlineargradient(x1:0.5, y1:0, x2:0.5, y2:1,
        stop:0 {surf}, stop:0.4 {bg}, stop:1 {bg});
}}"""

    # Flat themes: no gradient needed
    return ""


def _painted_color(foreground, background):
    """Composite QColor's ARGB colors in Qt's painted sRGB space."""
    fr, fg, fb, fa = _parse_color(foreground)
    br, bg, bb, _ = _parse_color(background)
    alpha = fa / 255.0
    return _to_hex(tuple(
        int(round(front * alpha + back * (1 - alpha)))
        for front, back in ((fr, br), (fg, bg), (fb, bb))
    ))


def _readable_color(backgrounds, *candidates) -> str:
    """Choose text on resolved solid fills, including foreground alpha.

    Custom images/gradients and unknown parent surfaces cannot be guaranteed.
    """
    backgrounds = list(backgrounds)
    background_luminances = [_luminance(value) for value in backgrounds]
    for candidate in (*candidates, "#000000", "#ffffff"):
        foregrounds = [_luminance(_painted_color(candidate, bg)) for bg in backgrounds]
        if all((max(fg, bg) + 0.05) / (min(fg, bg) + 0.05) >= 4.5
               for fg, bg in zip(foregrounds, background_luminances)):
            return candidate
    # Unusually contrasting custom surfaces may have no mutually readable color.
    surface = background_luminances[0]
    return "#000000" if surface > 0.179 else "#ffffff"


def _readable_disabled_color(theme: dict) -> str:
    """Keep disabled text legible while preferring the theme's muted color."""
    background = _painted_color(theme["background"], DEFAULT_THEME["background"])
    surface = _painted_color(theme["surface"], background)
    return _readable_color(
        (surface, background), theme["text_secondary"], theme["text"])


def build_stylesheet(theme: Optional[dict] = None, tooltip_style: str = "Auto (follow theme)") -> str:
    """Generate a full Qt stylesheet from the given theme dictionary.

    *tooltip_style* controls the visual shape of tooltips.  Pass
    "Auto (follow theme)" (the default) to derive the style from the current
    theme; or pass one of "Angular", "Bubbly", "Rounded", "Icy", "Wavy",
    "Neon", "Classic" to force a fixed visual style for all tooltips.
    """
    t = {**DEFAULT_THEME, **(theme or {})}
    disabled_text = _readable_disabled_color(t)
    background = _painted_color(t["background"], DEFAULT_THEME["background"])
    surface = _painted_color(t["surface"], background)

    def action_fills(key):
        return tuple(_painted_color(t[key], parent) for parent in (surface, background))

    button_text = _readable_color(action_fills("button_bg"), t["text"], t["panda_white"])
    tab_text = _readable_color((_painted_color(t["primary"], background),),
                               t["text_secondary"], t["text"], t["panda_white"])
    selected_text = _readable_color((_painted_color(t["tab_selected"], background),),
                                    t["panda_white"], t["text"])
    hover_text = _readable_color(action_fills("button_hover"), t["panda_white"], t["text"])
    accent_text = _readable_color(action_fills("accent"), t["panda_white"], t["text"])
    accent_focus = _readable_color(
        (*action_fills("accent"), *action_fills("button_hover")),
        t["text_secondary"], t["text"])
    combo_selected_text = _readable_color(
        (_painted_color(t["accent"], surface),), t["text"], t["panda_white"])
    return f"""
/* ===== Global ===== */
QWidget {{
    background-color: {t['background']};
    color: {t['text']};
    font-family: "Segoe UI", "Ubuntu", "Arial", sans-serif;
    font-size: 13px;
}}

QMainWindow, QDialog {{
    background-color: {t['background']};
}}

/* ===== Tabs ===== */
QTabWidget {{
    background-color: {t['background']};
}}
QTabWidget::pane {{
    border-left: 2px solid {t['border']};
    border-right: 2px solid {t['border']};
    border-bottom: 2px solid {t['border']};
    border-top: 2px solid {t['tab_selected']};
    background-color: {t['surface']};
    border-radius: 0px 4px 4px 4px;
}}
QTabWidget::tab-bar {{
    alignment: left;
}}
QTabBar {{
    background-color: {t['background']};
    background: {t['background']};
    border: none;
    border-bottom: 2px solid {t['primary']};
    qproperty-drawBase: 0;
}}
/* Named QTabBar child so Qt renders the full strip in the theme background */
QTabBar[objectName="qt_tabwidget_tabbar"] {{
    background-color: {t['background']};
}}
QTabBar::tab {{
    background: {t['primary']};
    color: {tab_text};
    padding: 7px 16px;
    min-width: 108px;
    min-height: 28px;
    margin-right: 3px;
    border: 2px solid {t['border']};
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    font-weight: 600;
    font-size: 12px;
}}
QTabBar::tab:selected {{
    background: {t['tab_selected']};
    color: {selected_text};
    border: 2px solid {t['tab_selected']};
    border-bottom: none;
    margin-bottom: -2px;
}}
QTabBar::tab:hover:!selected {{
    background: {t['button_hover']};
    color: {hover_text};
    border-color: {t['accent']};
}}
/* Fill the space to the right of the last tab with the background colour */
QTabBar::tear {{
    background: {t['background']};
    border: none;
    width: 8px;
}}
QTabBar::scroller {{
    background: {t['background']};
    border: none;
    width: 20px;
}}
/* Styled arrow buttons for tab bar overflow (item 43) */
QTabBar QToolButton {{
    background: {t['surface']};
    border: 1px solid {t['border']};
    border-radius: 4px;
    padding: 2px 4px;
    font-size: 11px;
    min-width: 18px;
    min-height: 18px;
}}
QTabBar QToolButton:hover {{
    background: {t['button_hover']};
    border-color: {t['accent']};
    color: {hover_text};
}}
QTabBar QToolButton:pressed {{
    background: {t['accent']};
    color: {accent_text};
}}
QTabBar QToolButton:disabled {{
    background: {t['background']};
    border-color: {t['border']};
    color: {t['text_secondary']};
}}

/* ===== Buttons ===== */
QToolButton {{
    border: 1px solid transparent;
}}
QPushButton {{
    background-color: {t['button_bg']};
    color: {button_text};
    border: 1px solid {t['border']};
    border-radius: 6px;
    padding: 7px 16px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: {t['button_hover']};
    color: {hover_text};
    border-color: {t['accent']};
}}
QPushButton:pressed {{
    background-color: {t['accent']};
    color: {accent_text};
}}
QPushButton:checked {{
    background-color: {t['accent']};
    color: {accent_text};
    border: 2px solid {t['button_hover']};
    font-weight: 700;
}}
QPushButton:checked:hover {{
    background-color: {t['button_hover']};
    color: {hover_text};
    border-color: {t['panda_white']};
}}
QPushButton:disabled {{
    background-color: {t['border']};
    color: {t['text_secondary']};
}}
QPushButton:focus {{
    border: 2px solid {t['accent']};
}}

/* ===== Accent Buttons ===== */
QPushButton#accent {{
    background-color: {t['accent']};
    color: {accent_text};
    border: 1px solid transparent;
    font-size: 14px;
    padding: 9px 20px;
}}
QPushButton#accent:hover {{
    background-color: {t['button_hover']};
    color: {hover_text};
}}
QPushButton[primaryAction="true"] {{
    background-color: {t['accent']};
    color: {accent_text};
    border: 1px solid transparent;
    font-weight: 700;
    padding: 8px 16px;
}}
QPushButton[primaryAction="true"]:hover {{
    background-color: {t['button_hover']};
    color: {hover_text};
    border-color: {t['accent']};
}}
QPushButton[primaryAction="true"]:pressed {{
    background-color: {t['accent']};
    color: {accent_text};
}}
QPushButton[primaryAction="true"]:disabled {{
    background-color: {t['border']};
    color: {t['text_secondary']};
}}
QPushButton[primaryAction="true"]:focus {{
    border: 2px solid {accent_focus};
}}

/* ===== Line Edits / Inputs ===== */
QLineEdit, QTextEdit, QPlainTextEdit {{
    background-color: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 5px;
    padding: 5px 8px;
    selection-background-color: {t['accent']};
}}
QLineEdit:focus, QTextEdit:focus {{
    border-color: {t['accent']};
}}

/* ===== Combo Boxes ===== */
QComboBox {{
    background-color: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 5px;
    padding: 5px 8px;
    padding-right: 28px;
    min-height: 28px;
}}
QComboBox:hover {{
    border-color: {t['accent']};
}}
QComboBox::drop-down {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    border: none;
    border-left: 1px solid {t['border']};
    width: 22px;
    border-top-right-radius: 5px;
    border-bottom-right-radius: 5px;
    background: {t['primary']};
}}
QComboBox::down-arrow {{
    image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 6'%3E%3Cpath d='M0 0L10 0L5 6z' fill='{t['text'].replace('#','%23')}'/%3E%3C/svg%3E");
    width: 10px;
    height: 6px;
}}
QComboBox QAbstractItemView {{
    background-color: {t['surface']};
    color: {t['text']};
    border: 1px solid {t['border']};
    selection-background-color: {t['accent']};
    selection-color: {combo_selected_text};
    padding: 2px;
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: {t['accent']};
    color: {combo_selected_text};
}}

/* ===== Spin Boxes ===== */
QSpinBox, QDoubleSpinBox {{
    background-color: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 5px;
    padding: 5px 8px;
    padding-right: 24px;
    min-height: 26px;
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {t['accent']};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    height: 16px;
    background: {t['primary']};
    border: 1px solid {t['border']};
    border-top-right-radius: 4px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    height: 16px;
    background: {t['primary']};
    border: 1px solid {t['border']};
    border-bottom-right-radius: 4px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {t['accent']};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 7'%3E%3Cpath d='M5 0L10 7H0z' fill='{t['text'].replace('#','%23')}'/%3E%3C/svg%3E");
    width: 10px;
    height: 7px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 7'%3E%3Cpath d='M0 0L10 0L5 7z' fill='{t['text'].replace('#','%23')}'/%3E%3C/svg%3E");
    width: 10px;
    height: 7px;
}}

/* ===== Sliders ===== */
QSlider::groove:horizontal {{
    height: 6px;
    background: {t['border']};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {t['accent']};
    border: 1px solid transparent;
    width: 18px;
    height: 18px;
    margin: -6px 0;
    border-radius: 9px;
}}
QSlider::sub-page:horizontal {{
    background: {t['accent']};
    border-radius: 3px;
}}

/* ===== Progress Bar ===== */
QProgressBar {{
    background-color: {t['border']};
    border-radius: 5px;
    text-align: center;
    color: {t['text']};
    height: 16px;
}}
QProgressBar::chunk {{
    background-color: {t['progress_bar']};
    border-radius: 5px;
}}

/* ===== Labels ===== */
QLabel {{
    color: {t['text']};
}}
QLabel#header {{
    font-size: 18px;
    font-weight: 700;
    color: {t['accent']};
}}
QLabel#subheader {{
    font-size: 14px;
    font-weight: 600;
    color: {t['text_secondary']};
}}
QLabel[settingsHint="true"] {{
    color: {t['text']};
    margin-left: 4px;
}}
QLabel[toolGuidance="true"], QLabel[previewZoomValue="true"] {{
    color: {t['text']};
}}
QFrame#zoomOverlayBar, QFrame#zoomOverlay, QFrame#historyOverlay {{
    background-color: {t['surface']};
    border: 1px solid {t['border']};
    border-radius: 6px;
}}
QPushButton[previewOverlay="true"] {{
    background-color: {t['surface']};
    color: {t['text']};
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 2px 3px;
    min-width: 24px;
    min-height: 20px;
}}
QPushButton[previewOverlay="true"]:hover {{
    background-color: {t['button_hover']};
    color: {hover_text};
}}
QLabel[statusTone] {{
    color: {t['text']};
}}
QLabel[statusTone="success"], QLabel[statusTone="warning"], QLabel[statusTone="error"] {{
    background-color: {t['surface']};
    padding: 4px 6px;
    border: 1px solid {t['success']};
    border-radius: 4px;
}}
QLabel[statusTone="warning"] {{
    border-color: {t['warning']};
}}
QLabel[statusTone="error"] {{
    border-color: {t['error']};
}}
QLabel[capabilityState="limited"], QLabel[capabilityState="ready"] {{
    color: {t['text']};
    background-color: {t['surface']};
    padding: 4px 6px;
    border: 1px solid {t['warning']};
    border-radius: 4px;
}}
QLabel[capabilityState="ready"] {{
    border-color: {t['success']};
}}
QLabel[settingsGuide="true"] {{
    color: {t['text']};
    background-color: {t['surface']};
    padding: 6px 8px;
    border: 1px solid {t['border']};
    border-radius: 6px;
}}
QPushButton#resetBtn {{
    background-color: {t['surface']};
    color: {t['error']};
    border: 1px solid {t['error']};
    border-radius: 4px;
    padding: 4px 8px;
}}
QPushButton#resetBtn:hover, QPushButton#resetBtn:pressed {{
    color: {t['text']};
    background-color: {t['surface']};
    border-color: {t['error']};
}}
QLabel#section {{
    font-size: 13px;
    font-weight: 700;
    color: {t['accent']};
    padding: 4px 0;
}}
QLabel#stats_panel {{
    font-size: 11px;
    color: {t['text_secondary']};
    background-color: {t['surface']};
    border: 1px solid {t['border']};
    border-radius: 4px;
    padding: 4px 2px;
}}
QLabel#rom_banner {{
    font-size: 11px;
    color: {t['text']};
    background-color: {t['primary']};
    border: 1px solid {t['accent']};
    border-radius: 4px;
    padding: 4px 6px;
}}

/* ===== Group Box ===== */
QGroupBox {{
    border: 1px solid {t['border']};
    border-radius: 6px;
    margin-top: 14px;
    padding: 14px 10px 10px 10px;
    font-weight: 600;
    color: {t['text_secondary']};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {t['accent']};
    font-size: 13px;
}}

/* ===== List Widget ===== */
QListWidget {{
    background-color: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 5px;
}}
QListWidget[drag_active="true"] {{
    border: 2px dashed {t['accent']};
    background-color: {t['primary']};
}}
QListWidget::item:selected {{
    background-color: {t['accent']};
    color: {t['panda_white']};
}}
QListWidget::item:hover {{
    background-color: {t['primary']};
}}

/* ===== Tree Widget ===== */
QTreeWidget {{
    background-color: {t['input_bg']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: 5px;
    alternate-background-color: {t['surface']};
}}
QTreeWidget::item:selected {{
    background-color: {t['accent']};
    color: {t['panda_white']};
}}
QHeaderView::section {{
    background-color: {t['primary']};
    color: {t['text']};
    padding: 5px;
    border: none;
    font-weight: 600;
}}

/* ===== Scrollbars ===== */
QScrollBar:vertical {{
    background: {t['scrollbar']};
    width: 10px;
    border-radius: 5px;
}}
QScrollBar::handle:vertical {{
    background: {t['scrollbar_handle']};
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar:horizontal {{
    background: {t['scrollbar']};
    height: 10px;
    border-radius: 5px;
}}
QScrollBar::handle:horizontal {{
    background: {t['scrollbar_handle']};
    border-radius: 5px;
    min-width: 30px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

/* ===== Check Box ===== */
QCheckBox {{
    color: {t['text']};
    spacing: 6px;
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border: 2px solid {t['border']};
    border-radius: 4px;
    background: {t['input_bg']};
}}
QCheckBox::indicator:checked {{
    background: {t['accent']};
    border-color: {t['accent']};
}}

/* ===== Radio Button ===== */
QRadioButton {{
    color: {t['text']};
    spacing: 6px;
}}
QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border: 2px solid {t['border']};
    border-radius: 8px;
    background: {t['input_bg']};
}}
QRadioButton::indicator:checked {{
    background: {t['accent']};
    border-color: {t['accent']};
}}

/* ===== Splitter ===== */
QSplitter::handle {{
    background-color: {t['border']};
}}

/* ===== Status Bar ===== */
QStatusBar {{
    background-color: {t['surface']};
    color: {t['text_secondary']};
    border-top: 1px solid {t['border']};
}}

/* ===== Tool Bar ===== */
QToolBar {{
    background-color: {t['surface']};
    border-bottom: 1px solid {t['border']};
    spacing: 6px;
    padding: 4px 8px;
}}
QToolBar QPushButton {{
    padding: 5px 12px;
    font-size: 12px;
    min-height: 26px;
}}
QToolBar QLabel {{
    padding: 0 6px;
    color: {t['text_secondary']};
    font-size: 12px;
}}

/* ===== Dialog ===== */
QDialog {{
    background-color: {t['background']};
}}

/* ===== Menu ===== */
QMenuBar {{
    background-color: {t['surface']};
    color: {t['text']};
    border-bottom: 1px solid {t['border']};
}}
QMenuBar::item:selected {{
    background-color: {t['accent']};
    color: {t['panda_white']};
}}
QMenu {{
    background-color: {t['surface']};
    color: {t['text']};
    border: 1px solid {t['border']};
}}
QMenu::item:selected {{
    background-color: {t['accent']};
    color: {t['panda_white']};
}}

/* ===== Frame ===== */
QFrame#card {{
    background-color: {t['surface']};
    border: 1px solid {t['border']};
    border-radius: 8px;
}}

/* ===== Tooltip ===== */
{_get_tooltip_css(t, tooltip_style)}
{_get_theme_gradient_css(t)}
{_get_theme_extra_css(t)}

/* ===== Keyboard Focus (preserve existing border widths) ===== */
QToolButton:enabled:focus, QTabBar QToolButton:enabled:focus {{
    border-style: dotted;
    border-color: {t['text']};
}}
QSlider::handle:horizontal:enabled:focus {{
    border-style: dotted;
    border-color: {accent_focus};
}}
QPushButton:enabled:focus, QPushButton#accent:enabled:focus,
QPushButton#resetBtn:enabled:focus,
QLineEdit:enabled:focus, QTextEdit:enabled:focus, QPlainTextEdit:enabled:focus,
QComboBox:enabled:focus, QSpinBox:enabled:focus, QDoubleSpinBox:enabled:focus {{
    border-style: dotted;
    border-color: {t['text']};
}}
QPushButton:enabled:focus {{
    border-color: {button_text};
}}
QPushButton:enabled:hover:focus, QTabBar QToolButton:enabled:hover:focus {{
    border-color: {hover_text};
}}
QPushButton#accent:enabled:focus, QPushButton:enabled:checked:focus {{
    border-style: dotted;
    border-color: {accent_focus};
}}
QPushButton#accent:enabled:hover:focus, QPushButton:enabled:checked:hover:focus {{
    border-color: {hover_text};
}}
QPushButton#resetBtn:enabled:focus {{
    border-color: {t['text']};
}}
QPushButton[previewOverlay="true"]:enabled:focus {{
    border-style: dotted;
    border-color: {t['text']};
}}
QPushButton[previewOverlay="true"]:enabled:hover:focus {{
    border-color: {hover_text};
}}
QCheckBox::indicator:enabled:focus, QRadioButton::indicator:enabled:focus {{
    border-style: dotted;
    border-color: {t['text']};
}}

/* ===== Disabled Controls (after theme-specific decorations) ===== */
QPushButton:disabled, QPushButton:disabled:hover, QPushButton:disabled:checked,
QPushButton#accent:disabled, QPushButton#accent:disabled:hover,
QPushButton#resetBtn:disabled, QPushButton#resetBtn:disabled:hover,
QToolButton:disabled, QToolButton:disabled:hover {{
    background-color: {t['surface']};
    color: {disabled_text};
    border: 1px dashed {t['border']};
}}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled,
QComboBox:disabled, QComboBox:disabled:hover,
QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background-color: {t['surface']};
    color: {disabled_text};
    border: 1px dashed {t['border']};
}}
QComboBox::drop-down:disabled,
QSpinBox::up-button:disabled, QSpinBox::down-button:disabled,
QDoubleSpinBox::up-button:disabled, QDoubleSpinBox::down-button:disabled {{
    background-color: {t['surface']};
    border-color: {t['border']};
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {disabled_text};
}}
QSlider::handle:horizontal:disabled, QSlider::sub-page:horizontal:disabled {{
    background-color: {t['text_secondary']};
}}
"""
