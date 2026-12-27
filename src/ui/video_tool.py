"""
Video Builder Dialog.

Provides a lightweight video builder that lets the user:
  • Add one or more video clips (via imageio + imageio-ffmpeg + ffmpeg)
  • Drag clips in the list to reorder them, or use the ↑ / ↓ controls
  • Trim clips with start/end sliders
  • Adjust white point, black point, brightness, contrast, saturation, sharpness
    – all via smooth drag-sliders with live value readouts
  • Apply visual filters: greyscale, sepia, invert, sharpen, blur, vignette, etc.
  • Preview with play/pause/rewind and a position scrubber
  • Export to MP4, animated GIF, WebP, or APNG
  • Keep or mute source audio for MP4 exports and adjust output volume

**Dependency note**: Full video I/O requires imageio, imageio-ffmpeg, and a
working ffmpeg executable, preferably bundled and otherwise from the system PATH.
If video dependencies are unavailable the dialog can still assemble still images and GIFs
into an animated GIF.

UX highlights (Round-90):
  • All numeric controls use drag-sliders – no arrow-button spinboxes.
  • Clips can be reordered by dragging or with the ↑ / ↓ controls; clip data
    stays in sync via item UserRole.
  • Trim sliders auto-update when a clip is selected.
  • Live preview refreshes immediately on any slider change.

Opening the dialog:
  • Right-clicking anywhere on the main window → "Open Video Builder"
"""
from __future__ import annotations

import datetime
import copy
from collections import deque, OrderedDict
from functools import lru_cache, wraps
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import weakref
from threading import Event, Lock, local
from typing import Callable, Optional

from src.core.runtime_validation import external_process_environment

from ._ui_utils import (
    DialogContentScrollArea,
    fit_dialog_to_screen,
    scrollable_dialog_layout,
    reserve_space_for_focused_control,
)
from src.core.video_export import (
    VideoExportSettings, VideoExportWorker, VideoFrameExtractionWorker, mux_mp4_audio,
    source_frame_index, source_frame_indices,
)
from src.core.editor_projects import MAX_TOTAL_PIXELS
from .video_preview_audio import PreviewAudioController, QtAudioBackend, clip_audio_target
from .clock_timecode import ClockTimecodeEdit

from PyQt6.QtCore import (
    Qt, QTimer, QSize, QEvent, QModelIndex, QItemSelectionModel, QSignalBlocker,
    QObject, QRunnable, QThreadPool, pyqtSignal, QRect, QPoint,
)
from PyQt6.QtGui import (
    QImage, QPixmap, QKeySequence, QShortcut, QIcon, QPainter, QColor, QPen,
    QDragEnterEvent, QDropEvent, QDragMoveEvent,
)
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QFileDialog, QSlider,
    QCheckBox, QComboBox, QGroupBox, QGridLayout, QSpinBox, QDoubleSpinBox,
    QMessageBox, QProgressDialog, QSplitter, QWidget, QApplication,
    QFrame, QPlainTextEdit, QTextEdit, QLineEdit, QAbstractSpinBox,
    QScrollArea, QSizePolicy, QLayout, QBoxLayout, QToolButton,
)


def _run_external_media_process(*args, **kwargs):
    environment = external_process_environment()
    if environment is not None:
        kwargs.setdefault("env", environment)
    return subprocess.run(*args, **kwargs)


_VIDEO_EXTS = {
    # Common containers
    ".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".webm",
    ".m4v", ".mpg", ".mpeg", ".3gp", ".3g2", ".ts", ".m2ts",
    ".mts", ".vob", ".ogv", ".ogg", ".rm", ".rmvb", ".divx",
    ".asf", ".f4v", ".mxf", ".dv", ".yuv",
    # PlayStation / handheld console video formats (decoded via ffmpeg)
    ".pmf",    # PSP Movie Format (MPEG-2 based)
    ".pss",    # PlayStation 2 streaming video
    ".str",    # PlayStation 1/2 streaming video
    ".xa",     # PlayStation 1 audio/video
    # Disc images / cue sheets — experimental: ffmpeg can read video streams from these
    # when the image contains a demuxable video track (e.g. PSP UMD .iso
    # with MPEG inside).  Raw sector-level disc images may not load.
    ".cue",    # Cue sheet companion for BIN-style disc images
    ".iso",    # ISO 9660 disc image (PSP UMD / PS2 DVD)
    ".umd",    # PSP UMD disc image (same structure as ISO 9660)
    ".bin",    # CD-ROM disc image (may contain MPEG video sectors)
}
_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif",
    ".gif", ".dds", ".tga", ".ico", ".ppm", ".pgm", ".pbm", ".pnm",
    ".pcx", ".avif", ".qoi", ".svg", ".svgz", ".jp2", ".j2k", ".j2c",
    ".jfif", ".jpe", ".xnb", ".tim",
}
_KNOWN_MEDIA_SUFFIXES = _VIDEO_EXTS | _IMAGE_EXTS | {".gif", ".mp4", ".apng"}
_HISTORY_LIMIT = 50
_HISTORY_PIXEL_LIMIT = 8 * 1024 * 1024
_HISTORY_RESOURCE_LIMIT = 128
_HISTORY_TEMP_BYTES_LIMIT = 256 * 1024 * 1024
_import_worker_context = local()


@dataclass(frozen=True)
class _VideoState:
    clips: tuple
    timing: tuple
    controls: tuple
    selected: tuple
    current: object
    playhead: int


@dataclass(frozen=True)
class _VideoEdit:
    label: str
    before: _VideoState
    after: _VideoState


def _video_edit(label):
    """Record metadata only, once per operation (or held slider gesture)."""
    def decorate(method):
        @wraps(method)
        def edit(self, *args, **kwargs):
            if self._editing_busy() or self._history_depth:
                return
            if label not in ("Trim start", "Trim end", "Clip speed", "Still duration"):
                self._finish_history_gesture()
            before = self._capture_video_state()
            self._history_depth += 1
            self._update_history_controls()
            try:
                return method(self, *args, **kwargs)
            finally:
                self._history_depth -= 1
                if self._history_gesture is None:
                    self._record_video_edit(label, before)
                self._update_history_controls()
        return edit
    return decorate
_EXPERIMENTAL_DISC_VIDEO_EXTS = {".cue", ".iso", ".umd", ".bin"}
_ODD_CONTAINER_RECOVERY_EXTS = _EXPERIMENTAL_DISC_VIDEO_EXTS | {
    ".asf", ".divx", ".dv", ".flv", ".mov", ".rm", ".rmvb", ".ts", ".vob", ".yuv",
}

_FFPROBE_DEEP_ANALYSIS_ARGS = [
    "-probesize",
    "100M",
    "-analyzeduration",
    "100M",
]

_FFMPEG_DEEP_ANALYSIS_ARGS = [
    "-probesize",
    "100M",
    "-analyzeduration",
    "100M",
]
_SEGMENTED_VIDEO_NAME_RE = re.compile(
    r"(?is)^(?P<base>.+?)(?:[._ -]?)(?P<label>part|pt|cd|disc|disk|segment|seg)(?:[._ -]?)(?P<index>\d+)$"
)
_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"(?P<quoted>[^"]+)"|(?P<plain>\S+))\s+\S+', re.IGNORECASE)
_PROBE_FIELD_RE = re.compile(r"(?i)(?:^|[;\n]|\bProbe:)\s*(container|video|audio|preferred-stream|preferred-audio-stream|video-streams|audio-streams)=([^;.\n]+)")
_MAX_VIDEO_LOAD_FAILURE_DETAILS = 3

_PREVIEW_MAX_W = 420
_PREVIEW_MAX_H = 320
_CLIP_ROLE = Qt.ItemDataRole.UserRole  # stores a serializable clip token
_KEEP_STREAM_SELECTION = object()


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


@lru_cache(maxsize=1)
def _has_imageio() -> bool:
    """Return True when imageio is importable for video container I/O."""
    try:
        import imageio  # noqa: F401
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def _has_imageio_ffmpeg() -> bool:
    """Return True when the imageio-ffmpeg plugin is importable."""
    try:
        import imageio_ffmpeg  # noqa: F401
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def _configure_imageio_ffmpeg() -> Optional[str]:
    """Configure imageio to use the bundled/system ffmpeg executable once."""
    ffmpeg_exe = _get_ffmpeg_exe()
    if ffmpeg_exe:
        os.environ.setdefault("IMAGEIO_FFMPEG_EXE", ffmpeg_exe)
    _configure_imageio_ffmpeg_subprocesses()
    return ffmpeg_exe


def _configure_imageio_ffmpeg_subprocesses() -> None:
    """Keep imageio's internal FFmpeg launches clear of PyInstaller's DYLD paths."""
    if external_process_environment() is None:
        return
    try:
        import imageio_ffmpeg._io as ffmpeg_io
        import imageio_ffmpeg._utils as ffmpeg_utils
    except ImportError:
        return

    for module in (ffmpeg_io, ffmpeg_utils):
        original = getattr(module, "_popen_kwargs", None)
        if not callable(original) or getattr(
            original, "_formatomancer_dyld_environment", False
        ):
            continue

        def _popen_kwargs(*args, _original=original, **kwargs):
            options = _original(*args, **kwargs)
            environment = external_process_environment()
            if environment is not None:
                options["env"] = environment
            return options

        _popen_kwargs._formatomancer_dyld_environment = True
        module._popen_kwargs = _popen_kwargs


@lru_cache(maxsize=1)
def _has_ffmpeg() -> bool:
    """Return True if a bundled or PATH ffmpeg executable is available."""
    return _get_ffmpeg_exe() is not None


def _get_ffmpeg_exe() -> Optional[str]:
    """Return the path to the ffmpeg executable, or None."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe:
            return exe
    except Exception:
        pass
    try:
        import shutil
        return shutil.which("ffmpeg")
    except Exception:
        return None


def _ffmpeg_command_candidates() -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()
    for raw in (_get_ffmpeg_exe(), shutil.which("ffmpeg")):
        candidate = str(raw or "").strip()
        if not candidate:
            continue
        normalized = os.path.normcase(os.path.realpath(candidate))
        if normalized in seen:
            continue
        seen.add(normalized)
        candidates.append(candidate)
    return candidates


def _get_ffprobe_exe() -> Optional[str]:
    """Return the path to ffprobe when available alongside ffmpeg or in PATH."""
    try:
        ffmpeg_exe = _get_ffmpeg_exe()
        if ffmpeg_exe:
            ffmpeg_path = Path(ffmpeg_exe)
            for candidate in (
                ffmpeg_path.with_name("ffprobe"),
                ffmpeg_path.with_name("ffprobe.exe"),
            ):
                if candidate.is_file():
                    return str(candidate)
    except Exception:
        pass
    try:
        import shutil
        return shutil.which("ffprobe")
    except Exception:
        return None


def _unlink_file_safely(path: str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except Exception:
        pass


def _segmented_video_group(path: str) -> Optional[tuple[str, int]]:
    candidate = Path(path)
    suffixes = [suffix.lower() for suffix in candidate.suffixes]
    if len(suffixes) >= 2 and suffixes[-1].startswith(".") and suffixes[-1][1:].isdigit():
        preceding_ext = suffixes[-2]
        if preceding_ext in _VIDEO_EXTS or preceding_ext in _ODD_CONTAINER_RECOVERY_EXTS:
            return str(candidate.with_suffix("")).lower(), int(suffixes[-1][1:])
    if candidate.suffix.lower() in _VIDEO_EXTS | _ODD_CONTAINER_RECOVERY_EXTS:
        match = _SEGMENTED_VIDEO_NAME_RE.match(candidate.stem)
        if match:
            base_name = match.group("base").rstrip(" ._-")
            if base_name:
                return str(candidate.with_name(base_name + candidate.suffix)).lower(), int(match.group("index"))
    return None


def _segmented_video_sources(path: str) -> list[str]:
    group = _segmented_video_group(path)
    candidate = Path(path)
    if group is None or not candidate.parent.is_dir():
        return []
    group_key, _ = group
    matches: list[tuple[int, str]] = []
    try:
        for sibling in candidate.parent.iterdir():
            if not sibling.is_file():
                continue
            sibling_group = _segmented_video_group(str(sibling))
            if sibling_group is None:
                continue
            sibling_key, order = sibling_group
            if sibling_key != group_key:
                continue
            matches.append((order, str(sibling)))
    except Exception:
        return []
    if len(matches) <= 1:
        return []
    matches.sort(key=lambda item: (item[0], item[1].lower()))
    deduped: list[str] = []
    seen_orders: set[int] = set()
    for order, sibling_path in matches:
        if order in seen_orders:
            continue
        seen_orders.add(order)
        deduped.append(sibling_path)
    if str(candidate) not in deduped:
        return []
    return deduped


def _is_segmented_video_source(path: str) -> bool:
    return len(_segmented_video_sources(path)) > 1


def _ffconcat_line(path: str) -> str:
    return "file '" + path.replace("\\", "/").replace("'", "'\\''") + "'\n"


def _concat_segmented_video_source(
    segment_paths: list[str],
    details: Optional[dict[str, object]] = None,
    *,
    include_audio: bool = True,
    transcode: bool = False,
) -> Optional[str]:
    ffmpeg_exe = _get_ffmpeg_exe()
    if not ffmpeg_exe or len(segment_paths) <= 1:
        return None
    manifest_file = tempfile.NamedTemporaryFile(
        prefix="alpha_fixer_video_concat_",
        suffix=".ffconcat",
        mode="w",
        encoding="utf-8",
        delete=False,
    )
    output_suffix = ".mp4" if transcode else ".mkv"
    output_file = tempfile.NamedTemporaryFile(
        prefix="alpha_fixer_video_joined_",
        suffix=output_suffix,
        delete=False,
    )
    manifest_path = manifest_file.name
    output_path = output_file.name
    output_file.close()
    try:
        manifest_file.write("ffconcat version 1.0\n")
        for segment_path in segment_paths:
            manifest_file.write(_ffconcat_line(segment_path))
        manifest_file.close()
        command = [
            ffmpeg_exe,
            "-y",
            "-v",
            "error",
            "-fflags",
            "+discardcorrupt",
            "-err_detect",
            "ignore_err",
            *_FFMPEG_DEEP_ANALYSIS_ARGS,
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            manifest_path,
            *_ffmpeg_stream_maps_with_audio(details, include_audio=include_audio),
            "-dn",
            "-sn",
        ]
        if transcode:
            command.extend(
                [
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                ]
            )
            command.extend(["-an"] if not include_audio else ["-c:a", "aac", "-b:a", "160k"])
        else:
            command.extend(["-c", "copy"])
        command.append(output_path)
        result = _run_external_media_process(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
            text=True,
            timeout=180,
        )
        if result.returncode == 0 and Path(output_path).is_file() and Path(output_path).stat().st_size > 0:
            return output_path
    except Exception:
        pass
    finally:
        try:
            manifest_file.close()
        except Exception:
            pass
        _unlink_file_safely(manifest_path)
    _unlink_file_safely(output_path)
    return None


def _parse_ffprobe_rate(value) -> float:
    text = str(value or "").strip()
    if not text or text in {"0/0", "N/A"}:
        return 0.0
    if "/" in text:
        num_text, den_text = text.split("/", 1)
        try:
            num = float(num_text)
            den = float(den_text)
        except Exception:
            return 0.0
        return num / den if den > 0 else 0.0
    try:
        parsed = float(text)
    except Exception:
        return 0.0
    return parsed if parsed > 0 else 0.0


def _coerce_optional_stream_index(value) -> Optional[int]:
    try:
        return int(value)
    except Exception:
        return None


def _join_note_parts(*parts: str) -> str:
    cleaned = [str(part).strip() for part in parts if str(part or "").strip()]
    return "; ".join(cleaned)


def _cue_referenced_files(path: str) -> list[str]:
    cue_path = Path(path)
    results: list[str] = []
    seen: set[str] = set()
    try:
        with cue_path.open("r", encoding="utf-8", errors="ignore") as handle:
            for raw_line in handle:
                match = _CUE_FILE_RE.match(raw_line)
                if not match:
                    continue
                rel_name = match.group("quoted") or match.group("plain") or ""
                if not rel_name:
                    continue
                candidate = cue_path.parent / rel_name
                try:
                    resolved = str(candidate.resolve())
                except Exception:
                    resolved = str(candidate)
                if resolved in seen or not Path(resolved).is_file():
                    continue
                seen.add(resolved)
                results.append(resolved)
    except Exception:
        return []
    return results


def _disc_sidecar_sources(path: str) -> list[str]:
    source = Path(path)
    ext = source.suffix.lower()
    candidates: list[str] = []
    seen: set[str] = {str(source)}

    def _add(candidate_path: Path) -> None:
        raw_candidate = str(candidate_path)
        if raw_candidate in seen or not candidate_path.is_file():
            return
        seen.add(raw_candidate)
        candidates.append(raw_candidate)

    if ext == ".cue":
        for referenced in _cue_referenced_files(path):
            _add(Path(referenced))
        for suffix in (".bin", ".img", ".iso", ".umd"):
            _add(source.with_suffix(suffix))
    elif ext in {".bin", ".img", ".iso", ".umd"}:
        _add(source.with_suffix(".cue"))
    return candidates


def _disc_sidecar_retry_note(original_path: str, alternate_path: str) -> str:
    alt_name = Path(alternate_path).name
    alt_ext = Path(alternate_path).suffix.lower()
    if alt_ext == ".cue":
        return f"cue sidecar retry active ({alt_name})"
    if Path(original_path).suffix.lower() == ".cue":
        return f"referenced disc data retry active ({alt_name})"
    return f"alternate disc source retry active ({alt_name})"


def _stream_flag(stream: dict[str, object], key: str) -> int:
    disposition = stream.get("disposition")
    if not isinstance(disposition, dict):
        return 0
    try:
        return 1 if int(disposition.get(key) or 0) else 0
    except Exception:
        return 0


def _stream_detail_payload(stream: dict[str, object]) -> dict[str, object]:
    tags = stream.get("tags")
    if not isinstance(tags, dict):
        tags = {}
    title = str(tags.get("title") or "").strip()
    try:
        width = max(0, int(stream.get("width") or 0))
        height = max(0, int(stream.get("height") or 0))
    except Exception:
        width = height = 0
    try:
        bit_rate = max(0.0, float(stream.get("bit_rate") or 0.0))
    except Exception:
        bit_rate = 0.0
    try:
        duration = max(0.0, float(stream.get("duration") or 0.0))
    except Exception:
        duration = 0.0
    try:
        channels = max(0, int(stream.get("channels") or 0))
    except Exception:
        channels = 0
    try:
        sample_rate = max(0, int(stream.get("sample_rate") or 0))
    except Exception:
        sample_rate = 0
    title_lower = title.lower()
    return {
        "index": _coerce_optional_stream_index(stream.get("index")),
        "codec_type": str(stream.get("codec_type") or "").strip(),
        "codec_name": str(stream.get("codec_name") or "").strip(),
        "width": width,
        "height": height,
        "fps": max(
            _parse_ffprobe_rate(stream.get("avg_frame_rate")),
            _parse_ffprobe_rate(stream.get("r_frame_rate")),
        ),
        "bit_rate": bit_rate,
        "duration": duration,
        "channels": channels,
        "sample_rate": sample_rate,
        "attached_pic": bool(_stream_flag(stream, "attached_pic")),
        "default": bool(_stream_flag(stream, "default")),
        "original": bool(_stream_flag(stream, "original")),
        "dub": bool(_stream_flag(stream, "dub")) or bool(re.search(r"\bdub\b", title_lower)),
        "commentary": bool(_stream_flag(stream, "comment"))
        or bool(re.search(r"\b(commentary|commentator|director['’]?s?\s+commentary)\b", title_lower)),
        "descriptive": bool(_stream_flag(stream, "descriptions"))
        or bool(re.search(r"\b(description|descriptive|audio description)\b", title_lower)),
        "language": str(tags.get("language") or "").strip(),
        "title": title,
    }


def _describe_stream_choice(stream_info: Optional[dict[str, object]]) -> str:
    if not isinstance(stream_info, dict):
        return ""
    parts = []
    index = _coerce_optional_stream_index(stream_info.get("index"))
    if index is not None:
        parts.append(f"stream #{index}")
    codec = str(stream_info.get("codec_name") or "").strip()
    if codec:
        parts.append(codec)
    width = max(0, int(stream_info.get("width") or 0))
    height = max(0, int(stream_info.get("height") or 0))
    if width > 0 and height > 0:
        parts.append(f"{width}×{height}")
    fps = max(0.0, float(stream_info.get("fps") or 0.0))
    if fps > 0:
        parts.append(f"{fps:.3f}".rstrip("0").rstrip(".") + " fps")
    channels = max(0, int(stream_info.get("channels") or 0))
    if channels > 0:
        parts.append(f"{channels} ch")
    sample_rate = max(0, int(stream_info.get("sample_rate") or 0))
    if sample_rate > 0:
        parts.append(f"{sample_rate} Hz")
    language = str(stream_info.get("language") or "").strip()
    if language:
        parts.append(language)
    title = str(stream_info.get("title") or "").strip()
    if title:
        parts.append(title)
    if bool(stream_info.get("default")):
        parts.append("default")
    if bool(stream_info.get("original")):
        parts.append("original")
    if bool(stream_info.get("dub")):
        parts.append("dub")
    if bool(stream_info.get("commentary")):
        parts.append("commentary")
    if bool(stream_info.get("descriptive")):
        parts.append("descriptive")
    if bool(stream_info.get("attached_pic")):
        parts.append("cover art")
    return " • ".join(parts)


def _selected_stream_choice(
    details: Optional[dict[str, object]],
    choices_key: str,
    index_key: str,
) -> Optional[dict[str, object]]:
    if not details:
        return None
    stream_index = _coerce_optional_stream_index(details.get(index_key))
    if stream_index is None:
        return None
    choices = details.get(choices_key)
    if not isinstance(choices, list):
        return None
    return next(
        (
            choice for choice in choices
            if isinstance(choice, dict)
            and _coerce_optional_stream_index(choice.get("index")) == stream_index
        ),
        None,
    )


def _stream_selection_note(
    details: Optional[dict[str, object]],
    *,
    manual: bool = False,
) -> str:
    if not details:
        return ""
    video_index = _coerce_optional_stream_index(details.get("video_stream_index"))
    video_count = max(0, int(details.get("video_stream_count") or 0))
    if video_index is None or (not manual and video_count <= 1):
        return ""
    choices = details.get("video_stream_choices")
    stream_info = None
    if isinstance(choices, list):
        stream_info = next(
            (
                choice for choice in choices
                if isinstance(choice, dict) and _coerce_optional_stream_index(choice.get("index")) == video_index
            ),
            None,
        )
    prefix = "manual stream" if manual else "preferred stream"
    summary = _describe_stream_choice(stream_info) or f"stream #{video_index}"
    if summary.startswith("stream #"):
        return f"{prefix} {summary[len('stream '):]}"
    return f"{prefix} #{video_index} • {summary}"


def _audio_stream_selection_note(
    details: Optional[dict[str, object]],
    *,
    manual: bool = False,
) -> str:
    if not details:
        return ""
    audio_index = _coerce_optional_stream_index(details.get("audio_stream_index"))
    audio_count = max(0, int(details.get("audio_stream_count") or 0))
    if audio_index is None or (not manual and audio_count <= 1):
        return ""
    choices = details.get("audio_stream_choices")
    stream_info = None
    if isinstance(choices, list):
        stream_info = next(
            (
                choice for choice in choices
                if isinstance(choice, dict) and _coerce_optional_stream_index(choice.get("index")) == audio_index
            ),
            None,
        )
    prefix = "manual audio" if manual else "preferred audio"
    summary = _describe_stream_choice(stream_info) or f"stream #{audio_index}"
    if summary.startswith("stream #"):
        return f"{prefix} {summary[len('stream '):]}"
    return f"{prefix} #{audio_index} • {summary}"


def _probe_media_details(
    path: str,
    preferred_video_stream_index: Optional[int] = None,
    preferred_audio_stream_index: Optional[int] = None,
    timeout: int = 30,
) -> Optional[dict[str, object]]:
    ffprobe_exe = _get_ffprobe_exe()
    if not ffprobe_exe:
        return None
    try:
        result = _run_external_media_process(
            [
                ffprobe_exe,
                "-v", "error",
                *_FFPROBE_DEEP_ANALYSIS_ARGS,
                "-print_format", "json",
                "-show_entries",
                "format=format_name,duration:stream=index,codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,bit_rate,duration,channels,sample_rate,disposition=attached_pic+default+original+dub+comment+descriptions:stream_tags=language,title",
                path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            text=True,
            timeout=max(1, int(timeout)),
        )
    except Exception:
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        payload = json.loads(result.stdout)
    except Exception:
        return None
    streams = payload.get("streams")
    if not isinstance(streams, list):
        streams = []
    format_info = payload.get("format")
    if not isinstance(format_info, dict):
        format_info = {}
    video_streams = [stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "audio"]

    def _stream_index(stream: dict[str, object]) -> int:
        try:
            return int(stream.get("index"))
        except Exception:
            return 999999

    def _video_rank(stream: dict[str, object]) -> tuple[int, int, float, float, float, int]:
        try:
            width = max(0, int(stream.get("width") or 0))
            height = max(0, int(stream.get("height") or 0))
        except Exception:
            width = height = 0
        area = width * height
        fps = max(
            _parse_ffprobe_rate(stream.get("avg_frame_rate")),
            _parse_ffprobe_rate(stream.get("r_frame_rate")),
        )
        try:
            bit_rate = max(0.0, float(stream.get("bit_rate") or 0.0))
        except Exception:
            bit_rate = 0.0
        try:
            duration = max(0.0, float(stream.get("duration") or 0.0))
        except Exception:
            duration = 0.0
        live_video = 1 if area > 0 or fps > 0.5 else 0
        attached_pic = _stream_flag(stream, "attached_pic")
        return 1 - attached_pic, live_video, area, fps, bit_rate, duration - (_stream_index(stream) / 1_000_000.0)

    selected_video_index = _coerce_optional_stream_index(preferred_video_stream_index)
    selected_audio_index = _coerce_optional_stream_index(preferred_audio_stream_index)
    video_stream_choices = [_stream_detail_payload(stream) for stream in video_streams]
    audio_stream_choices = [_stream_detail_payload(stream) for stream in audio_streams]
    video_stream = next(
        (
            stream for stream in video_streams
            if _coerce_optional_stream_index(stream.get("index")) == selected_video_index
        ),
        None,
    ) if selected_video_index is not None else None
    if video_stream is None:
        video_stream = max(video_streams, key=_video_rank, default=None)
    audio_stream = next(
        (
            stream for stream in audio_streams
            if _coerce_optional_stream_index(stream.get("index")) == selected_audio_index
        ),
        None,
    ) if selected_audio_index is not None else None
    if audio_stream is None:
        audio_stream = max(audio_streams, key=lambda stream: _audio_stream_choice_rank(_stream_detail_payload(stream)), default=None)
    fps = 0.0
    width = height = 0
    video_codec = ""
    video_stream_index: Optional[int] = None
    if isinstance(video_stream, dict):
        fps = max(
            _parse_ffprobe_rate(video_stream.get("avg_frame_rate")),
            _parse_ffprobe_rate(video_stream.get("r_frame_rate")),
        )
        try:
            width = max(0, int(video_stream.get("width") or 0))
            height = max(0, int(video_stream.get("height") or 0))
        except Exception:
            width = height = 0
        video_codec = str(video_stream.get("codec_name") or "").strip()
        try:
            video_stream_index = int(video_stream.get("index"))
        except Exception:
            video_stream_index = None
    video_attached_pic_count = sum(_stream_flag(stream, "attached_pic") for stream in video_streams)
    selected_video_attached_pic = _stream_flag(video_stream, "attached_pic") if isinstance(video_stream, dict) else 0
    stream_tags = video_stream.get("tags") if isinstance(video_stream, dict) else {}
    if not isinstance(stream_tags, dict):
        stream_tags = {}
    selected_video_language = str(stream_tags.get("language") or "").strip()
    selected_video_title = str(stream_tags.get("title") or "").strip()
    audio_codec = ""
    audio_stream_index: Optional[int] = None
    if isinstance(audio_stream, dict):
        audio_codec = str(audio_stream.get("codec_name") or "").strip()
        try:
            audio_stream_index = int(audio_stream.get("index"))
        except Exception:
            audio_stream_index = None
    try:
        duration = float(format_info.get("duration") or 0.0)
    except Exception:
        duration = 0.0
    return {
        "format_name": str(format_info.get("format_name") or "").strip(),
        "duration": duration if duration > 0 else 0.0,
        "has_video": video_stream is not None,
        "has_audio": audio_stream is not None,
        "video_codec": video_codec,
        "audio_codec": audio_codec,
        "width": width,
        "height": height,
        "fps": fps,
        "video_stream_index": video_stream_index,
        "audio_stream_index": audio_stream_index,
        "video_stream_count": len(video_streams),
        "audio_stream_count": len(audio_streams),
        "video_attached_pic_count": video_attached_pic_count,
        "selected_video_attached_pic": bool(selected_video_attached_pic),
        "selected_video_language": selected_video_language,
        "selected_video_title": selected_video_title,
        "video_stream_choices": video_stream_choices,
        "audio_stream_choices": audio_stream_choices,
    }


def _format_media_probe_summary(details: Optional[dict[str, object]]) -> str:
    if not details:
        return ""
    format_name = str(details.get("format_name") or "unknown")
    video_codec = str(details.get("video_codec") or "none")
    audio_codec = str(details.get("audio_codec") or "none")
    width = max(0, int(details.get("width") or 0))
    height = max(0, int(details.get("height") or 0))
    fps = max(0.0, float(details.get("fps") or 0.0))
    video_stream_count = max(0, int(details.get("video_stream_count") or 0))
    audio_stream_count = max(0, int(details.get("audio_stream_count") or 0))
    video_stream_index = details.get("video_stream_index")
    audio_stream_index = details.get("audio_stream_index")
    attached_pic_count = max(0, int(details.get("video_attached_pic_count") or 0))
    selected_language = str(details.get("selected_video_language") or "").strip()
    selected_title = str(details.get("selected_video_title") or "").strip()
    parts = [f"Probe: container={format_name}", f"video={video_codec}"]
    if width > 0 and height > 0:
        parts.append(f"size={width}x{height}")
    if fps > 0:
        parts.append(f"fps={fps:.3f}".rstrip("0").rstrip("."))
    parts.append(f"audio={audio_codec}")
    if video_stream_count > 1:
        choice = f" preferred-stream={video_stream_index}" if video_stream_index is not None else ""
        parts.append(f"video-streams={video_stream_count}{choice}")
    if audio_stream_count > 1:
        choice = f" preferred-audio-stream={audio_stream_index}" if audio_stream_index is not None else ""
        parts.append(f"audio-streams={audio_stream_count}{choice}")
    video_choice_note = _stream_selection_note(details, manual=False)
    if video_choice_note:
        parts.append(video_choice_note)
    audio_choice_note = _audio_stream_selection_note(details, manual=False)
    if audio_choice_note:
        parts.append(audio_choice_note)
    if attached_pic_count > 0:
        parts.append(f"attached-pic-streams={attached_pic_count}")
    if selected_language:
        parts.append(f"lang={selected_language}")
    if selected_title:
        parts.append(f"title={selected_title}")
    return "; ".join(parts) + "."


def _frame_dimensions(frame) -> Optional[tuple[int, int]]:
    """Best-effort width/height extraction for imageio/numpy/PIL-like frames."""
    shape = getattr(frame, "shape", None)
    if isinstance(shape, (tuple, list)) and len(shape) >= 2:
        try:
            height = int(shape[0])
            width = int(shape[1])
        except Exception:
            width = height = 0
        if width > 0 and height > 0:
            return width, height
    size = getattr(frame, "size", None)
    if isinstance(size, (tuple, list)) and len(size) >= 2:
        try:
            width = int(size[0])
            height = int(size[1])
        except Exception:
            width = height = 0
        if width > 0 and height > 0:
            return width, height
    if isinstance(frame, (list, tuple)) and frame:
        try:
            height = len(frame)
            first_row = frame[0]
            width = len(first_row) if isinstance(first_row, (list, tuple)) else 0
        except Exception:
            width = height = 0
        if width > 0 and height > 0:
            return width, height
    return None


def _video_io_diagnostics() -> str:
    """Return a human-readable summary of missing video I/O dependencies."""
    missing: list[str] = []
    if not _has_imageio():
        missing.append("imageio")
    if not _has_imageio_ffmpeg():
        missing.append("imageio-ffmpeg")
    ffmpeg_exe = _get_ffmpeg_exe()
    if not ffmpeg_exe:
        missing.append("ffmpeg executable")
    ffprobe_exe = _get_ffprobe_exe()
    summary = "All video dependencies are available."
    if missing:
        summary = "Missing: " + ", ".join(missing) + "."
    ffmpeg_text = ffmpeg_exe or "not found"
    ffprobe_text = ffprobe_exe or "not found"
    return f"{summary} ffmpeg: {ffmpeg_text}. ffprobe: {ffprobe_text}."


def _video_load_failure_hint(
    path: str,
    preferred_video_stream_index: Optional[int] = None,
    preferred_audio_stream_index: Optional[int] = None,
) -> str:
    ext = Path(path).suffix.lower()
    probe = _probe_media_details(
        path,
        preferred_video_stream_index=preferred_video_stream_index,
        preferred_audio_stream_index=preferred_audio_stream_index,
    )
    base = (
        "Ensure imageio-ffmpeg or a bundled/system ffmpeg binary is available,\n"
        "and check that the file is a supported, non-corrupt video."
    )
    lines = [base]
    if _is_segmented_video_source(path):
        segment_count = len(_segmented_video_sources(path))
        lines.append(
            f"This source looks like a segmented / multipart video set ({segment_count} parts detected); the app will also try an ffmpeg concat repair fallback before giving up."
        )
    disc_sidecars = _disc_sidecar_sources(path) if ext in _EXPERIMENTAL_DISC_VIDEO_EXTS else []
    if ext in _EXPERIMENTAL_DISC_VIDEO_EXTS:
        lines.append(
            "Disc-image video inputs are experimental and only work when ffmpeg can demux a playable stream from the image."
        )
        if disc_sidecars:
            preview = ", ".join(Path(candidate).name for candidate in disc_sidecars[:2])
            extra = len(disc_sidecars) - min(len(disc_sidecars), 2)
            if extra > 0:
                preview = f"{preview} +{extra} more"
            lines.append(
                f"Companion disc sidecar files were detected ({preview}); the app will also retry them when track-layout metadata may help expose a playable stream."
            )
        elif ext in {".bin", ".cue"}:
            lines.append(
                "Raw BIN/CUE disc images often need their matching cue/bin companion files to expose tracks correctly."
            )
        if probe and not bool(probe.get("has_video")):
            lines.append("ffprobe did not detect a playable video stream in this disc image.")
        elif probe and bool(probe.get("has_video")):
            lines.append(
                "Direct loading and ffmpeg recovery fallbacks still could not produce a playable clip from this disc image."
            )
        lines.append(
            "If direct loading fails, the app also tries temporary ffmpeg concat repair, remux, transcode, timestamp-rebuild, alternate-audio, audio-drop, and still-frame recovery fallbacks for compatible streams."
        )
    elif ext in _ODD_CONTAINER_RECOVERY_EXTS and probe and bool(probe.get("has_video")):
        lines.append(
            "This odd container reports a video stream, but direct loading and ffmpeg recovery fallbacks still could not produce a playable clip."
        )
        if int(probe.get("video_stream_count") or 0) > 1:
            lines.append(
                "Multiple video streams were detected; recovery will prefer the largest non-cover-art probe-detected video stream and retry alternate non-cover-art streams when needed."
            )
        if int(probe.get("audio_stream_count") or 0) > 1:
            lines.append(
                "Multiple audio streams were detected; recovery will also retry alternate audio tracks and audio-drop mode when broken source audio blocks import."
            )
            audio_note = _audio_stream_selection_note(probe, manual=False)
            if audio_note:
                lines.append(f"Automatic selection active: {audio_note}.")
        if bool(probe.get("selected_video_attached_pic")):
            lines.append("The currently selected stream looks like attached cover art instead of continuous video frames.")
        if _timestamp_rebuild_needed(path, probe):
            lines.append(
                "This container family often fails because of broken timestamps or damaged index metadata; recovery also retries timestamp-rebuild remux/transcode passes when needed."
            )
    elif probe and bool(probe.get("has_audio")) and not bool(probe.get("has_video")):
        lines.append(
            "ffprobe detected audio but no playable video stream, so this file cannot be added to the Video Builder as a video clip."
        )
    elif probe and bool(probe.get("selected_video_attached_pic")):
        lines.append(
            "ffprobe only exposed an attached-picture/cover-art stream, so this source can only be imported when still-frame extraction succeeds."
        )
    elif probe and str(probe.get("format_name") or "").strip() and not bool(probe.get("has_video")):
        lines.append(
            "ffprobe recognized the container but did not expose a playable video stream for the Video Builder."
        )
    elif probe and bool(probe.get("has_video")) and not (
        int(probe.get("width") or 0) > 0 and int(probe.get("height") or 0) > 0
    ):
        lines.append(
            "ffprobe found a video stream but could not resolve stable frame dimensions; the container may be partial, malformed, or use an unsupported stream layout."
        )
    if preferred_video_stream_index is not None:
        selection_note = _stream_selection_note(probe, manual=True)
        if selection_note:
            lines.append(f"Manual selection active: {selection_note}.")
    if preferred_audio_stream_index is not None:
        audio_selection_note = _audio_stream_selection_note(probe, manual=True)
        if audio_selection_note:
            lines.append(f"Manual selection active: {audio_selection_note}.")
    lines.extend(_video_container_guidance(path, probe))
    lines.extend(_video_codec_guidance(path, probe))
    probe_summary = _format_media_probe_summary(probe)
    if probe_summary:
        lines.append(probe_summary)
    lines.append(_video_io_diagnostics())
    return "\n".join(lines)


def _video_container_guidance(path: str, details: Optional[dict[str, object]]) -> list[str]:
    if not details:
        return []
    ext = Path(path).suffix.lower()
    format_name = str(details.get("format_name") or "").lower()
    video_codec = str(details.get("video_codec") or "").lower()
    guidance: list[str] = []
    if ext == ".vob" or ("mpeg" in format_name and ext in {".vob", ".pss", ".str"}):
        guidance.append(
            "DVD/console-program streams like VOB/PSS/STR may carry multiple program streams or broken navigation/index data; remux or transcode recovery may still be required."
        )
    elif "mpegts" in format_name or ext in {".ts", ".m2ts", ".mts"}:
        guidance.append(
            "Transport-stream sources often contain discontinuities or missing timestamps; recovery may rebuild timing, but severe capture gaps can still prevent loading."
        )
    elif "asf" in format_name or ext in {".asf", ".wmv"}:
        guidance.append(
            "ASF/WMV containers rely heavily on index metadata; damaged indexes often need a timestamp-rebuild remux or full transcode instead of direct loading."
        )
    elif "matroska" in format_name or "webm" in format_name or ext in {".mkv", ".webm"}:
        guidance.append(
            "Matroska/WebM files can carry multiple alternate video/audio programs; if one stream fails, the builder will prefer the strongest detected video stream but manual stream reloads may still help."
        )
    elif "mov" in format_name or ext in {".mov", ".qt", ".m4v", ".3gp", ".3g2"}:
        guidance.append(
            "QuickTime/MOV/3GP-family files may depend on edit lists, timecode, or ProRes-style metadata; remux/transcode or timestamp-rebuild recovery is often needed when direct indexing is incomplete."
        )
    elif "avi" in format_name or ext in {".avi", ".divx"}:
        guidance.append(
            "AVI/DivX files often depend on legacy indexes; broken or missing index chunks can require a clean remux, timestamp rebuild, or transcode before timeline playback is reliable."
        )
    elif "mxf" in format_name or ext == ".mxf":
        guidance.append(
            "MXF containers can expose multiple essence streams and metadata tracks; alternate-stream retries, timestamp rebuild, or a clean editorial transcode may be required."
        )
    elif ext == ".dv" or video_codec in {"dvvideo", "dnxhd"}:
        guidance.append(
            "Broadcast/intermediate codecs like DV or DNxHD may arrive in wrappers with unusual fielding/timing metadata; remux or transcode recovery is often safer than direct decode."
        )
    elif ext in {".rm", ".rmvb"} or "rm" in format_name or "realmedia" in format_name:
        guidance.append(
            "RealMedia / RMVB support is best-effort; older RealMedia files often require a clean remux or transcode before frame-accurate loading will work."
        )
    elif "flv" in format_name or ext in {".flv", ".f4v"}:
        guidance.append(
            "FLV/F4V containers can carry brittle keyframe indexes or timestamp jumps; remux, timestamp rebuild, or a full transcode may be required before the clip loads reliably."
        )
    elif "ogg" in format_name or "ogv" in format_name or ext in {".ogg", ".ogv"}:
        guidance.append(
            "Ogg/OGV containers may be chained or carry granule-position timing quirks; alternate-stream retries, timestamp rebuild, or a clean transcode may be required."
        )
    if bool(details.get("selected_video_attached_pic")):
        guidance.append(
            "ffprobe selected an attached-picture/cover-art stream instead of a live video stream; this source may be audio-only metadata, or the builder may only be able to salvage it as a single still frame."
        )
    elif int(details.get("video_attached_pic_count") or 0) > 0:
        guidance.append(
            "Attached-picture/cover-art streams were also detected; recovery prefers a live video stream when possible, but some containers still need a manual remux to drop cover-art tracks."
        )
    if video_codec in {"mjpeg", "jpeg2000", "png"}:
        guidance.append(
            "Still-image or intra-frame-only video codecs can behave like cover-art or slideshow streams; a full transcode or single-frame fallback may be required before timeline playback is reliable."
        )
    elif video_codec in {"hevc", "h265", "av1"}:
        guidance.append(
            "Modern high-efficiency codecs may decode inconsistently in odd containers; if direct loading fails, a clean MP4 remux or H.264 transcode is usually the safest fallback."
        )
    return guidance


def _video_codec_guidance(path: str, details: Optional[dict[str, object]]) -> list[str]:
    if not details:
        return []
    ext = Path(path).suffix.lower()
    format_name = str(details.get("format_name") or "").lower()
    video_codec = str(details.get("video_codec") or "").lower()
    audio_codec = str(details.get("audio_codec") or "").lower()
    audio_stream_count = max(0, int(details.get("audio_stream_count") or 0))
    guidance: list[str] = []
    odd_container = ext in _ODD_CONTAINER_RECOVERY_EXTS or any(
        token in format_name for token in ("mpegts", "matroska", "asf", "realmedia", "avi", "mpeg")
    )
    if video_codec in {"hevc", "h265", "av1"}:
        guidance.append(
            "Detected HEVC/H.265 or AV1 video; when these codecs arrive in AVI/WMV/TS/odd wrappers, remuxing to MP4 or transcoding to H.264/AVC is usually the most reliable import path."
        )
    elif video_codec in {"prores", "dnxhd", "dvvideo"}:
        guidance.append(
            "Detected an intermediate/broadcast codec (ProRes/DNxHD/DV-style); odd wrappers or damaged timing metadata often need a clean editorial transcode before timeline playback is stable."
        )
    elif video_codec in {"mjpeg", "jpeg2000", "png"} and odd_container:
        guidance.append(
            "Detected a still-image style video codec inside a nonstandard container; the builder may only recover this as a slideshow/still-frame source unless ffmpeg can transcode it cleanly."
        )
    elif video_codec in {"mpeg1video", "mpeg2video"} and (ext in _EXPERIMENTAL_DISC_VIDEO_EXTS or ext in {".pss", ".str", ".vob"}):
        guidance.append(
            "Detected legacy MPEG program-stream video commonly used in PSP/PS1/PS2-era assets; alternate tracks, cue/bin metadata, or audio-drop recovery may be needed before the clip becomes playable."
        )
    elif video_codec in {"rv10", "rv20", "rv30", "rv40"}:
        guidance.append(
            "Detected a legacy RealVideo codec; these files often need a full ffmpeg transcode because direct indexing and partial-stream recovery are unreliable."
        )
    if audio_codec in {"ac3", "eac3", "dts", "truehd"}:
        if audio_stream_count > 1:
            guidance.append(
                "Selected audio uses AC3/DTS-style compressed audio and multiple audio tracks are present; if import or export fails, try another audio stream or reload with source audio dropped."
            )
        elif odd_container:
            guidance.append(
                "Source audio uses AC3/DTS-style compressed audio; if the video stream looks valid but recovery still fails, retrying without source audio is often the safest fallback."
            )
    elif audio_codec in {"mp2", "adx", "xa", "adpcm_xa", "adpcm_ima_wav"} and ext in _EXPERIMENTAL_DISC_VIDEO_EXTS | {".pss", ".str", ".vob"}:
        guidance.append(
            "Detected legacy disc-style audio alongside the video stream; if direct loading fails, recovery may need to drop or replace the original audio before the clip can be imported."
        )
    selected_audio = _selected_stream_choice(details, "audio_stream_choices", "audio_stream_index")
    if selected_audio and (bool(selected_audio.get("commentary")) or bool(selected_audio.get("dub")) or bool(selected_audio.get("descriptive"))):
        labels: list[str] = []
        if bool(selected_audio.get("commentary")):
            labels.append("commentary")
        if bool(selected_audio.get("dub")):
            labels.append("dub")
        if bool(selected_audio.get("descriptive")):
            labels.append("descriptive")
        guidance.append(
            f"The currently preferred audio track looks like {'/'.join(labels)} audio; if the wrong track was chosen, reload with another audio stream before exporting."
        )
    return guidance


def _timestamp_rebuild_needed(path: str, details: Optional[dict[str, object]]) -> bool:
    ext = Path(path).suffix.lower()
    format_name = str(details.get("format_name") or "").lower() if details else ""
    return (
        "mpegts" in format_name
        or "asf" in format_name
        or "avi" in format_name
        or "mov" in format_name
        or "mxf" in format_name
        or "flv" in format_name
        or "ogg" in format_name
        or ext in {".ts", ".m2ts", ".mts", ".asf", ".wmv", ".avi", ".divx", ".mov", ".qt", ".m4v", ".3gp", ".3g2", ".mxf", ".flv", ".f4v", ".ogv", ".ogg"}
    )


def _ffmpeg_stream_maps(details: Optional[dict[str, object]]) -> list[str]:
    return _ffmpeg_stream_maps_with_audio(details, include_audio=True)


def _ffmpeg_stream_maps_with_audio(
    details: Optional[dict[str, object]],
    *,
    include_audio: bool,
) -> list[str]:
    maps: list[str] = []
    video_index = details.get("video_stream_index") if details else None
    audio_index = details.get("audio_stream_index") if details else None
    if video_index is None:
        maps.extend(["-map", "0:v:0"])
    else:
        maps.extend(["-map", f"0:{int(video_index)}"])
    if include_audio:
        if audio_index is None:
            maps.extend(["-map", "0:a?"])
        else:
            maps.extend(["-map", f"0:{int(audio_index)}?"])
    return maps


def _video_stream_choice_rank(stream_info: dict[str, object]) -> tuple[int, int, float, float, float, float]:
    width = max(0, int(stream_info.get("width") or 0))
    height = max(0, int(stream_info.get("height") or 0))
    fps = max(0.0, float(stream_info.get("fps") or 0.0))
    bit_rate = max(0.0, float(stream_info.get("bit_rate") or 0.0))
    duration = max(0.0, float(stream_info.get("duration") or 0.0))
    area = width * height
    attached_pic = 0 if bool(stream_info.get("attached_pic")) else 1
    live_video = 1 if area > 0 or fps > 0.5 else 0
    return attached_pic, live_video, area, fps, bit_rate, duration


def _audio_stream_choice_rank(
    stream_info: dict[str, object],
) -> tuple[int, int, int, int, int, int, float, float, int]:
    preferred = 1 if bool(stream_info.get("default")) else 0
    original = 1 if bool(stream_info.get("original")) else 0
    non_commentary = 0 if bool(stream_info.get("commentary")) else 1
    non_descriptive = 0 if bool(stream_info.get("descriptive")) else 1
    non_dub = 0 if bool(stream_info.get("dub")) else 1
    channels = max(0, int(stream_info.get("channels") or 0))
    bit_rate = max(0.0, float(stream_info.get("bit_rate") or 0.0))
    duration = max(0.0, float(stream_info.get("duration") or 0.0))
    index = _coerce_optional_stream_index(stream_info.get("index"))
    normalized_index = -(index if index is not None else 999999)
    return preferred, original, non_commentary, non_descriptive, non_dub, channels, bit_rate, duration, normalized_index


def _recovery_probe_candidates(
    path: str,
    details: Optional[dict[str, object]],
    *,
    allow_alternate_streams: bool = True,
    allow_alternate_audio_streams: bool = True,
) -> list[dict[str, object]]:
    if not details:
        return []
    candidates = [details]
    selected_video_index = _coerce_optional_stream_index(details.get("video_stream_index"))
    selected_audio_index = _coerce_optional_stream_index(details.get("audio_stream_index"))
    seen_pairs = {(selected_video_index, selected_audio_index)}

    def _append_candidate(video_index: Optional[int], audio_index: Optional[int]) -> None:
        pair = (video_index, audio_index)
        if pair in seen_pairs:
            return
        seen_pairs.add(pair)
        candidate = _probe_media_details(
            path,
            preferred_video_stream_index=video_index,
            preferred_audio_stream_index=audio_index,
        )
        if candidate and bool(candidate.get("has_video")):
            candidates.append(candidate)

    if allow_alternate_audio_streams:
        audio_choices = details.get("audio_stream_choices")
        if isinstance(audio_choices, list) and len(audio_choices) > 1:
            alternates = [
                choice
                for choice in audio_choices
                if isinstance(choice, dict)
                and _coerce_optional_stream_index(choice.get("index")) is not None
                and _coerce_optional_stream_index(choice.get("index")) != selected_audio_index
            ]
            alternates.sort(key=_audio_stream_choice_rank, reverse=True)
            for choice in alternates:
                _append_candidate(selected_video_index, _coerce_optional_stream_index(choice.get("index")))

    if not allow_alternate_streams:
        return candidates
    choices = details.get("video_stream_choices")
    if not isinstance(choices, list) or len(choices) <= 1:
        return candidates
    alternates = [
        choice
        for choice in choices
        if isinstance(choice, dict)
        and _coerce_optional_stream_index(choice.get("index")) is not None
        and _coerce_optional_stream_index(choice.get("index")) != selected_video_index
        and not bool(choice.get("attached_pic"))
    ]
    alternates.sort(key=_video_stream_choice_rank, reverse=True)
    for choice in alternates:
        stream_index = _coerce_optional_stream_index(choice.get("index"))
        if stream_index is None:
            continue
        _append_candidate(stream_index, selected_audio_index)
        if allow_alternate_audio_streams:
            audio_choices = details.get("audio_stream_choices")
            if isinstance(audio_choices, list) and len(audio_choices) > 1:
                alternates = [
                    audio_choice
                    for audio_choice in audio_choices
                    if isinstance(audio_choice, dict)
                    and _coerce_optional_stream_index(audio_choice.get("index")) is not None
                    and _coerce_optional_stream_index(audio_choice.get("index")) != selected_audio_index
                ]
                alternates.sort(key=_audio_stream_choice_rank, reverse=True)
                for audio_choice in alternates:
                    _append_candidate(
                        stream_index,
                        _coerce_optional_stream_index(audio_choice.get("index")),
                    )
    return candidates


def _recovery_selection_note(
    details: Optional[dict[str, object]],
    *,
    primary_video_index: Optional[int] = None,
    primary_audio_index: Optional[int] = None,
) -> str:
    if not details:
        return ""
    note_parts: list[str] = []
    selected_video_index = _coerce_optional_stream_index(details.get("video_stream_index"))
    if selected_video_index is not None:
        video_stream_count = max(0, int(details.get("video_stream_count") or 0))
        if primary_video_index is not None and selected_video_index != primary_video_index:
            note_parts.append(f"alternate stream #{selected_video_index}")
        elif video_stream_count > 1:
            note_parts.append(f"preferred stream #{selected_video_index}")
    selected_audio_index = _coerce_optional_stream_index(details.get("audio_stream_index"))
    if selected_audio_index is not None:
        audio_stream_count = max(0, int(details.get("audio_stream_count") or 0))
        if primary_audio_index is not None and selected_audio_index != primary_audio_index:
            audio_note = _audio_stream_selection_note(details, manual=True)
            if audio_note.startswith("manual "):
                audio_note = "alternate " + audio_note[len("manual "):]
            note_parts.append(audio_note or f"alternate audio #{selected_audio_index}")
        elif audio_stream_count > 1:
            note_parts.append(_audio_stream_selection_note(details, manual=False) or f"preferred audio #{selected_audio_index}")
    return "; ".join(part for part in note_parts if part)


def _remux_video_source(
    path: str,
    details: Optional[dict[str, object]] = None,
    *,
    include_audio: bool = True,
    rebuild_timestamps: bool = False,
) -> Optional[str]:
    ffmpeg_candidates = _ffmpeg_command_candidates()
    if not ffmpeg_candidates:
        return None
    temp_file = tempfile.NamedTemporaryFile(
        prefix="alpha_fixer_video_src_",
        suffix=".mkv",
        delete=False,
    )
    remux_path = temp_file.name
    temp_file.close()
    for ffmpeg_exe in ffmpeg_candidates:
        try:
            result = _run_external_media_process(
                [
                    ffmpeg_exe,
                    "-y",
                    "-v",
                    "error",
                    "-fflags",
                    "+genpts+igndts+discardcorrupt" if rebuild_timestamps else "+discardcorrupt",
                    "-err_detect",
                    "ignore_err",
                    *_FFMPEG_DEEP_ANALYSIS_ARGS,
                    "-i",
                    path,
                    *_ffmpeg_stream_maps_with_audio(details, include_audio=include_audio),
                    "-dn",
                    "-sn",
                    "-c",
                    "copy",
                    *(["-avoid_negative_ts", "make_zero", "-muxpreload", "0", "-muxdelay", "0"] if rebuild_timestamps else []),
                    remux_path,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
                text=True,
                timeout=180,
            )
        except Exception:
            _unlink_file_safely(remux_path)
            continue
        try:
            if result.returncode == 0 and Path(remux_path).is_file() and Path(remux_path).stat().st_size > 0:
                return remux_path
        except Exception:
            pass
        _unlink_file_safely(remux_path)
    _unlink_file_safely(remux_path)
    return None


def _visual_still_fallback_note(details: Optional[dict[str, object]]) -> str:
    if details and bool(details.get("selected_video_attached_pic")):
        return "temporary cover-art still-frame fallback active"
    if details and int(details.get("video_attached_pic_count") or 0) > 0:
        return "temporary visual still-frame fallback active"
    video_codec = str(details.get("video_codec") or "").lower() if details else ""
    if video_codec in {"mjpeg", "jpeg2000", "png"}:
        return "temporary slideshow still-frame fallback active"
    return "temporary single-frame salvage fallback active"


def _extract_visual_still_frame(path: str, details: Optional[dict[str, object]] = None):
    ffmpeg_exe = _get_ffmpeg_exe()
    if not ffmpeg_exe:
        return None
    if details is not None and not bool(details.get("has_video")) and not bool(details.get("selected_video_attached_pic")):
        return None
    temp_file = tempfile.NamedTemporaryFile(
        prefix="alpha_fixer_video_still_",
        suffix=".png",
        delete=False,
    )
    still_path = temp_file.name
    temp_file.close()
    try:
        result = _run_external_media_process(
            [
                ffmpeg_exe,
                "-y",
                "-v",
                "error",
                "-fflags",
                "+discardcorrupt",
                "-err_detect",
                "ignore_err",
                *_FFMPEG_DEEP_ANALYSIS_ARGS,
                "-i",
                path,
                *(_ffmpeg_stream_maps(details)[:2] if details else ["-map", "0:v:0"]),
                "-an",
                "-dn",
                "-sn",
                "-frames:v",
                "1",
                still_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
            text=True,
            timeout=180,
        )
        if result.returncode != 0 or not Path(still_path).is_file() or Path(still_path).stat().st_size <= 0:
            return None
        from PIL import Image

        with Image.open(still_path) as still:
            return still.convert("RGBA")
    except Exception:
        return None
    finally:
        _unlink_file_safely(still_path)


def _transcode_video_source(
    path: str,
    details: Optional[dict[str, object]] = None,
    *,
    include_audio: bool = True,
    rebuild_timestamps: bool = False,
) -> Optional[str]:
    ffmpeg_candidates = _ffmpeg_command_candidates()
    if not ffmpeg_candidates:
        return None
    temp_file = tempfile.NamedTemporaryFile(
        prefix="alpha_fixer_video_recode_",
        suffix=".mp4",
        delete=False,
    )
    transcode_path = temp_file.name
    temp_file.close()
    for ffmpeg_exe in ffmpeg_candidates:
        try:
            result = _run_external_media_process(
                [
                    ffmpeg_exe,
                    "-y",
                    "-v",
                    "error",
                    "-fflags",
                    "+discardcorrupt",
                    "-err_detect",
                    "ignore_err",
                    *_FFMPEG_DEEP_ANALYSIS_ARGS,
                    "-i",
                    path,
                    *_ffmpeg_stream_maps_with_audio(details, include_audio=include_audio),
                    "-dn",
                    "-sn",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                    *(["-an"] if not include_audio else ["-c:a", "aac", "-b:a", "160k"]),
                    *(["-avoid_negative_ts", "make_zero"] if rebuild_timestamps else []),
                    transcode_path,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
                text=True,
                timeout=180,
            )
        except Exception:
            _unlink_file_safely(transcode_path)
            continue
        try:
            if result.returncode == 0 and Path(transcode_path).is_file() and Path(transcode_path).stat().st_size > 0:
                return transcode_path
        except Exception:
            pass
        _unlink_file_safely(transcode_path)
    _unlink_file_safely(transcode_path)
    return None


def _attempt_video_recovery(
    path: str,
    probe: Optional[dict[str, object]] = None,
    *,
    force_recovery: bool = False,
    allow_alternate_streams: bool = True,
) -> tuple[Optional[str], str, Optional[dict[str, object]]]:
    ext = Path(path).suffix.lower()
    details = probe if probe is not None else _probe_media_details(path)
    segment_paths = _segmented_video_sources(path)
    if not force_recovery and not segment_paths and ext not in _ODD_CONTAINER_RECOVERY_EXTS and not bool(details and details.get("has_video")):
        return None, "", details
    primary_video_index = _coerce_optional_stream_index(details.get("video_stream_index")) if details else None
    primary_audio_index = _coerce_optional_stream_index(details.get("audio_stream_index")) if details else None
    recovery_candidates = _recovery_probe_candidates(
        path,
        details,
        allow_alternate_streams=allow_alternate_streams,
        allow_alternate_audio_streams=True,
    ) or [details]
    for include_audio, mode_label in ((True, ""), (False, "source audio dropped")):
        for candidate in recovery_candidates:
            if candidate and bool(candidate.get("selected_video_attached_pic")) and int(candidate.get("video_attached_pic_count") or 0) >= int(candidate.get("video_stream_count") or 0):
                continue
            has_audio = bool(candidate and candidate.get("has_audio"))
            if not include_audio and not has_audio:
                continue
            if len(segment_paths) > 1:
                concat_remux_path = _concat_segmented_video_source(
                    segment_paths,
                    candidate,
                    include_audio=include_audio,
                    transcode=False,
                )
                if concat_remux_path:
                    strategy = "temporary segmented concat remux fallback active"
                    note_parts = [f"{len(segment_paths)} joined parts"]
                    selection_note = _recovery_selection_note(
                        candidate,
                        primary_video_index=primary_video_index,
                        primary_audio_index=primary_audio_index,
                    )
                    if selection_note:
                        note_parts.append(selection_note)
                    if mode_label:
                        note_parts.append(mode_label)
                    strategy += f" ({'; '.join(note_parts)})"
                    return concat_remux_path, strategy, candidate
                if candidate is None or bool(candidate.get("has_video")):
                    concat_transcode_path = _concat_segmented_video_source(
                        segment_paths,
                        candidate,
                        include_audio=include_audio,
                        transcode=True,
                    )
                    if concat_transcode_path:
                        strategy = "temporary segmented concat transcode fallback active"
                        note_parts = [f"{len(segment_paths)} joined parts"]
                        selection_note = _recovery_selection_note(
                            candidate,
                            primary_video_index=primary_video_index,
                            primary_audio_index=primary_audio_index,
                        )
                        if selection_note:
                            note_parts.append(selection_note)
                        if mode_label:
                            note_parts.append(mode_label)
                        strategy += f" ({'; '.join(note_parts)})"
                        return concat_transcode_path, strategy, candidate
            remux_path = _remux_video_source(path, candidate, include_audio=include_audio)
            if remux_path:
                strategy = "temporary ffmpeg remux fallback active"
                note_parts = []
                selection_note = _recovery_selection_note(
                    candidate,
                    primary_video_index=primary_video_index,
                    primary_audio_index=primary_audio_index,
                )
                if selection_note:
                    note_parts.append(selection_note)
                if mode_label:
                    note_parts.append(mode_label)
                if note_parts:
                    strategy += f" ({'; '.join(note_parts)})"
                return remux_path, strategy, candidate
            if candidate and bool(candidate.get("has_video")):
                transcode_path = _transcode_video_source(path, candidate, include_audio=include_audio)
                if transcode_path:
                    strategy = "temporary ffmpeg transcode fallback active"
                    note_parts = []
                    selection_note = _recovery_selection_note(
                        candidate,
                        primary_video_index=primary_video_index,
                        primary_audio_index=primary_audio_index,
                    )
                    if selection_note:
                        note_parts.append(selection_note)
                    if mode_label:
                        note_parts.append(mode_label)
                    if note_parts:
                        strategy += f" ({'; '.join(note_parts)})"
                    return transcode_path, strategy, candidate
            if _timestamp_rebuild_needed(path, candidate):
                remux_path = _remux_video_source(
                    path,
                    candidate,
                    include_audio=include_audio,
                    rebuild_timestamps=True,
                )
                if remux_path:
                    strategy = "temporary ffmpeg timestamp-rebuild remux fallback active"
                    note_parts = []
                    selection_note = _recovery_selection_note(
                        candidate,
                        primary_video_index=primary_video_index,
                        primary_audio_index=primary_audio_index,
                    )
                    if selection_note:
                        note_parts.append(selection_note)
                    note_parts.append("timestamp/index rebuild")
                    if mode_label:
                        note_parts.append(mode_label)
                    strategy += f" ({'; '.join(note_parts)})"
                    return remux_path, strategy, candidate
                if candidate and bool(candidate.get("has_video")):
                    transcode_path = _transcode_video_source(
                        path,
                        candidate,
                        include_audio=include_audio,
                        rebuild_timestamps=True,
                    )
                    if transcode_path:
                        strategy = "temporary ffmpeg timestamp-rebuild transcode fallback active"
                        note_parts = []
                        selection_note = _recovery_selection_note(
                            candidate,
                            primary_video_index=primary_video_index,
                            primary_audio_index=primary_audio_index,
                        )
                        if selection_note:
                            note_parts.append(selection_note)
                        note_parts.append("timestamp/index rebuild")
                        if mode_label:
                            note_parts.append(mode_label)
                        strategy += f" ({'; '.join(note_parts)})"
                        return transcode_path, strategy, candidate
    return None, "", details


def _video_capability_summary() -> str:
    deps_ok = _has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg()
    ffprobe_ok = _get_ffprobe_exe() is not None
    if deps_ok:
        return (
            "Ready: video import, MP4 export, and image/GIF clip assembly are available. "
            + (
                "Odd-container probing and recovery are enabled. "
                if ffprobe_ok else
                "Odd-container recovery is available, but probe detail stays limited until ffprobe is available. "
            )
            + "Audio-only containers still cannot be added as video clips."
        )
    return (
        "Limited: images and animated GIFs still work, but video import/MP4 export need imageio, imageio-ffmpeg, and ffmpeg. "
        "Odd-container recovery and detailed probing stay unavailable until those dependencies are present."
    )


def _video_capability_has_limits() -> bool:
    return not (_has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg() and _get_ffprobe_exe())


def _video_capability_details() -> str:
    deps_ok = _has_ffmpeg() and _has_imageio() and _has_imageio_ffmpeg()
    ffprobe_exe = _get_ffprobe_exe()
    lines = [_video_capability_summary(), "", _video_io_diagnostics()]
    if deps_ok:
        lines.extend([
            "",
            "Current behavior:",
            "• Standard video import and MP4 export are available.",
            "• Odd-container/disc-image recovery can remux, transcode, retry without source audio, rebuild damaged timestamps/indexes, retry matching cue/bin sidecars, or salvage a still frame when ffmpeg can expose usable video data.",
            "• Multipart/segmented sources like clip.part1.vob + clip.part2.vob or movie.vob.001 + movie.vob.002 can also be concat-repaired automatically when all parts are present together.",
            "• Automatic preferred-stream selection is used for multi-stream containers when ffprobe is available, and the Selected Stream panel can reload a clip from manually chosen video and audio streams.",
            "• Audio-only containers still cannot be added as timeline video clips.",
        ])
        if ffprobe_exe:
            lines.append(f"• ffprobe detail/probing ready: {ffprobe_exe}")
        else:
            lines.append("• ffprobe detail/probing limited: recovery still works, but stream diagnostics stay less specific.")
    else:
        lines.extend([
            "",
            "Limited mode details:",
            "• Images and animated GIFs can still be added to the timeline.",
            "• MP4 export, video-source import, odd-container probing, and recovery fallbacks need imageio, imageio-ffmpeg, and ffmpeg.",
            "• Manual multi-stream selection appears only after ffprobe can inspect a loaded multi-stream clip.",
        ])
    return "\n".join(lines)


def _classify_video_import_failure(name: str, detail: str) -> str:
    ext = Path(name).suffix.lower()
    lower = detail.lower()
    if "segmented / multipart video set" in lower or "joined parts" in lower or "concat repair fallback" in lower:
        return "segmented container"
    if "dvd/console-program streams like vob/pss/str" in lower or "legacy mpeg program-stream video" in lower:
        return "program stream layout"
    if "transport-stream sources often contain discontinuities or missing timestamps" in lower:
        return "transport stream timing"
    if "matroska/webm files can carry multiple alternate video/audio programs" in lower:
        return "matroska/webm program"
    if "quicktime/mov-family files may depend on edit lists" in lower:
        return "quicktime metadata"
    if "asf/wmv containers rely heavily on index metadata" in lower or "avi/divx files often depend on legacy indexes" in lower:
        return "legacy index container"
    if "flv/f4v containers can carry brittle keyframe indexes or timestamp jumps" in lower or "ogg/ogv containers may be chained or carry granule-position timing quirks" in lower:
        return "timestamp-sensitive container"
    if "realmedia / rmvb support is best-effort" in lower:
        return "realmedia container"
    if "multiple video streams were detected" in lower or "preferred-stream=" in lower:
        return "multi-stream container"
    if "pixel import limit" in lower:
        return "retained image size"
    if "cue sidecar" in lower or "cue/bin companion" in lower or "disc sidecar files were detected" in lower:
        return "disc sidecar"
    if "attached-picture/cover-art stream" in lower or "attached cover art" in lower:
        return "cover-art stream"
    if "still-image or intra-frame-only video codecs can behave like cover-art or slideshow streams" in lower or "still-image style video codec inside a nonstandard container" in lower:
        return "still-image video"
    if "hevc/h.265 or av1" in lower or "transcoding to h.264/avc" in lower:
        return "high-efficiency codec"
    if "intermediate/broadcast codec" in lower or "editorial transcode" in lower:
        return "broadcast codec"
    if "legacy realvideo codec" in lower:
        return "legacy codec"
    if "ac3/dts-style compressed audio" in lower or "retrying without source audio" in lower:
        return "source audio track"
    if "legacy disc-style audio" in lower:
        return "legacy audio track"
    if ("codec" in lower and "unsupported" in lower) or "unsupported pixel format" in lower or "could not determine codec parameters" in lower:
        return "video codec"
    if "invalid data found when processing input" in lower or "container may be partial, malformed" in lower:
        return "container codec mismatch"
    if "audio but no playable video stream" in lower:
        return "audio-only container"
    if "did not detect a playable video stream" in lower or "did not expose a playable video stream" in lower:
        return "no playable video stream"
    if "could not resolve stable frame dimensions" in lower or "partial, malformed" in lower:
        return "partial / malformed video"
    if "recovery fallbacks still could not produce a playable clip" in lower:
        return "recovery exhausted"
    if "missing:" in lower or "imageio" in lower or "ffmpeg executable" in lower or "ffprobe" in lower:
        return "video dependency"
    if ext in _VIDEO_EXTS or "supported, non-corrupt video" in lower:
        return "video decode"
    return "video import"


def _video_failure_guidance(category: str) -> str:
    guidance = {
        "video dependency": "Install or bundle imageio, imageio-ffmpeg, ffmpeg, and ffprobe for full video probing and import.",
        "retained image size": "Still images and GIF/TIFF sequences share an 8,388,608-pixel retained-image limit; remove earlier image clips or use smaller images/fewer frames.",
        "segmented container": "Multipart or segmented sources need every part present together; if automatic concat repair still fails, try a manual ffmpeg concat/remux first.",
        "program stream layout": "DVD/PSP/PS1/PS2-era program streams often carry broken navigation/index data, alternate tracks, or nontrivial stream layouts; remux, transcode, cue/bin sidecars, or audio-drop retries may be required.",
        "transport stream timing": "Transport streams often fail because of discontinuities, missing timestamps, or damaged capture timing; a clean remux/transcode usually works better than direct indexing.",
        "matroska/webm program": "Matroska/WebM containers may carry alternate video/audio programs or attachments; if the preferred stream still fails, retry a different stream selection or remux only the needed streams.",
        "quicktime metadata": "QuickTime/MOV-family files may depend on edit lists, timecode, or ProRes-style metadata that direct indexing can miss; a clean remux or transcode is often the safest fallback.",
        "legacy index container": "Legacy AVI/DivX/ASF/WMV indexes are brittle; when the index is damaged or incomplete, rebuilding the file with ffmpeg is usually more reliable than direct loading.",
        "timestamp-sensitive container": "This container family often fails because of timestamp jumps, missing granule positions, or brittle keyframe indexes; timestamp-rebuild remux/transcode passes are usually safer than direct indexing.",
        "realmedia container": "Older RealMedia/RMVB files are best handled with a full ffmpeg transcode because direct indexing and partial-stream recovery are often unreliable.",
        "disc sidecar": "BIN/CUE-style disc images often need their matching companion metadata files kept together so the track layout can be recovered correctly.",
        "multi-stream container": "This container exposes multiple video streams; the app already prefers the largest detected stream and the Selected Stream panel can retry a manual override, but a manual ffmpeg remux may still be needed.",
        "cover-art stream": "This source exposed only cover-art style video metadata instead of continuous frames; dropping attached-picture streams with ffmpeg may help.",
        "still-image video": "This source looks more like a slideshow/cover-art style video stream than continuous motion; a transcode or single-frame fallback may be the only reliable import path.",
        "high-efficiency codec": "HEVC/H.265 or AV1 streams in awkward wrappers often import more reliably after a clean MP4 remux or H.264/AVC transcode.",
        "broadcast codec": "Intermediate/editing codecs in damaged or unusual wrappers often need a clean editorial transcode before timeline playback stays stable.",
        "legacy codec": "Legacy RealVideo-style codecs are best handled with a full ffmpeg transcode because partial recovery and direct indexing are often unreliable.",
        "source audio track": "If the video stream appears valid, retrying another audio stream or dropping the original compressed audio track can unblock import/export.",
        "legacy audio track": "Legacy disc-era audio tracks often need to be dropped or replaced before the video can be recovered cleanly.",
        "video codec": "The container exposed a video stream, but the codec or pixel format still could not be decoded reliably in this runtime. Remuxing or transcoding to H.264/AVC is usually the safest fallback.",
        "container codec mismatch": "The container metadata and embedded stream data do not line up cleanly. A full ffmpeg remux/transcode often fixes these damaged index/timestamp mismatches.",
        "audio-only container": "The Video Builder only accepts clips with playable video frames; audio-only files cannot be added to the timeline.",
        "no playable video stream": "The container was recognized, but ffprobe could not expose a playable video stream for the builder.",
        "partial / malformed video": "The file appears incomplete or malformed; re-copying, remuxing, or re-encoding the source may be required.",
        "recovery exhausted": "Direct load plus ffmpeg remux/transcode/still-frame recovery could not produce a usable visual clip from this source.",
        "video decode": "The source looks like a video, but the current decode path still could not open it reliably.",
        "video import": "The source could not be imported as a supported video clip.",
    }
    return guidance.get(category, "The source could not be imported as a supported video clip.")


def _video_recovery_bucket(note: str) -> str:
    lower = note.lower()
    if "still-frame" in lower or "single-frame" in lower:
        return "still-frame"
    if "timestamp-rebuild" in lower and "transcode" in lower:
        return "timestamp-transcode"
    if "timestamp-rebuild" in lower and "remux" in lower:
        return "timestamp-remux"
    if "transcode" in lower:
        return "transcode"
    if "remux" in lower:
        return "remux"
    return "recovery"


def _summarize_recovery_notes(recovered: list[tuple[str, str]]) -> str:
    recovery_counts: dict[str, int] = {}
    for _name, note in recovered:
        bucket = _video_recovery_bucket(note)
        recovery_counts[bucket] = recovery_counts.get(bucket, 0) + 1
    if not recovery_counts:
        return "direct only"
    return ", ".join(f"{bucket} ×{count}" for bucket, count in sorted(recovery_counts.items()))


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


def _video_import_next_step_text(
    *,
    added: int,
    recovered: list[tuple[str, str]],
    failures: list[tuple[str, str]],
    skipped: list[str],
    video_io_available: bool,
) -> str:
    steps: list[str] = []
    grouped: dict[str, int] = {}
    for name, detail in failures:
        category = _classify_video_import_failure(name, detail)
        grouped[category] = grouped.get(category, 0) + 1
    if not video_io_available:
        steps.append("image/GIF clips and GIF export still work here even without video/MP4 runtime pieces")
    if "multi-stream container" in grouped:
        steps.append("use Selected Stream → Reload Selected Streams for alternate video/audio tracks")
    if "disc sidecar" in grouped:
        steps.append("keep matching cue/bin sidecars beside disc-image samples before retrying")
    if "audio-only container" in grouped:
        steps.append("audio-only files cannot be added because the timeline needs playable video frames")
    if any(
        category in grouped
        for category in (
            "transport stream timing",
            "program stream layout",
            "quicktime metadata",
            "legacy index container",
            "container codec mismatch",
            "partial / malformed video",
            "video codec",
            "recovery exhausted",
        )
    ):
        steps.append("remux/transcode damaged sources first, then keep the copied details with the sample for retesting")
    if recovered and failures:
        steps.append("recovered clips are already usable; you can keep editing/exporting while reviewing the failed files")
    elif recovered:
        steps.append("recovered clips loaded successfully and keep their original source paths in history")
    if skipped:
        steps.append("unsupported files were skipped; Show details lists exactly which ones")
    if failures:
        steps.append("use Show details or Copy details for grouped per-container guidance")
    elif added:
        steps.append("trim, choose streams, preview, or export when ready")
    ready_steps = _unique_summary_parts(steps)
    if not ready_steps:
        return "Next step: add clips to start a timeline, then preview or export."
    return "Next step: " + "  •  ".join(ready_steps)


def _probe_fields_from_detail(detail: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for match in _PROBE_FIELD_RE.finditer(str(detail or "")):
        key = str(match.group(1) or "").strip().lower()
        value = str(match.group(2) or "").strip()
        if key and value:
            fields[key] = value
    return fields


def _summarize_failure_probe_fields(failures: list[tuple[str, str]]) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    containers: dict[str, int] = {}
    video_codecs: dict[str, int] = {}
    audio_codecs: dict[str, int] = {}
    for _name, detail in failures:
        fields = _probe_fields_from_detail(detail)
        container = str(fields.get("container") or "").strip().lower()
        video_codec = str(fields.get("video") or "").strip().lower()
        audio_codec = str(fields.get("audio") or "").strip().lower()
        if container and container != "unknown":
            containers[container] = containers.get(container, 0) + 1
        if video_codec and video_codec != "none":
            video_codecs[video_codec] = video_codecs.get(video_codec, 0) + 1
        if audio_codec and audio_codec != "none":
            audio_codecs[audio_codec] = audio_codecs.get(audio_codec, 0) + 1
    return containers, video_codecs, audio_codecs


def _summarize_clip_types(clip_snapshot: list[dict[str, object]]) -> str:
    counts: dict[str, int] = {}
    for clip in clip_snapshot:
        clip_type = str(clip.get("clip_type") or "unknown").strip().lower() or "unknown"
        counts[clip_type] = counts.get(clip_type, 0) + 1
    if not counts:
        return ""
    return ", ".join(f"{kind} ×{count}" for kind, count in sorted(counts.items()))


def _clip_stream_history_detail(clip: dict[str, object]) -> str:
    source_name = os.path.basename(str(clip.get("source_path") or clip.get("path") or "")).strip()
    if not source_name:
        return ""
    probe = clip.get("source_probe")
    probe = probe if isinstance(probe, dict) else {}
    preferred_video_index = _coerce_optional_stream_index(clip.get("preferred_video_stream_index"))
    preferred_audio_index = _coerce_optional_stream_index(clip.get("preferred_audio_stream_index"))
    selected_video_index = preferred_video_index
    if selected_video_index is None:
        selected_video_index = _coerce_optional_stream_index(probe.get("video_stream_index"))
    selected_audio_index = preferred_audio_index
    if selected_audio_index is None:
        selected_audio_index = _coerce_optional_stream_index(probe.get("audio_stream_index"))
    video_count = max(0, int(probe.get("video_stream_count") or 0))
    audio_count = max(0, int(probe.get("audio_stream_count") or 0))
    if preferred_video_index is None and preferred_audio_index is None and video_count <= 1 and audio_count <= 1:
        return ""
    parts = []
    if selected_video_index is not None:
        prefix = "manual" if preferred_video_index is not None else "auto"
        parts.append(f"{prefix} video #{selected_video_index}")
    elif video_count > 1:
        parts.append(f"auto video ({video_count} streams)")
    if selected_audio_index is not None and audio_count > 1:
        prefix = "manual" if preferred_audio_index is not None else "auto"
        parts.append(f"{prefix} audio #{selected_audio_index}")
    elif audio_count > 1:
        parts.append(f"auto audio ({audio_count} streams)")
    return f"{source_name}: " + ", ".join(parts) if parts else ""


def _clip_history_detail(clip: dict[str, object]) -> str:
    source_name = os.path.basename(str(clip.get("source_path") or clip.get("path") or "")).strip()
    if not source_name:
        return ""
    parts: list[str] = []
    load_note = str(clip.get("load_note") or "").strip()
    if load_note:
        parts.append(load_note)
    stream_detail = _clip_stream_history_detail(clip)
    if stream_detail:
        stream_text = stream_detail.split(": ", 1)[1] if ": " in stream_detail else stream_detail
        parts.append(f"streams={stream_text}")
    if not parts:
        return ""
    return f"{source_name}: " + " | ".join(parts)


def _clip_export_value(clip: object, key: str, default=None):
    if isinstance(clip, dict):
        return clip.get(key, default)
    return getattr(clip, key, default)


def _audio_source_plan(clips: list[object]) -> dict[str, int | str]:
    video_clips = 0
    audio_source_clips = 0
    silent_video_clips = 0
    silent_still_sections = 0
    dropped_audio_recovery_clips = 0
    manual_audio_override_clips = 0
    for clip in clips:
        try:
            active_frames = max(0, int(_clip_export_value(clip, "active_frames") or 0))
        except Exception:
            active_frames = 0
        if active_frames <= 0:
            continue
        clip_type = str(_clip_export_value(clip, "clip_type") or "").strip().lower()
        has_audio = bool(_clip_export_value(clip, "has_audio"))
        load_note = str(_clip_export_value(clip, "load_note") or "").strip().lower()
        preferred_audio_index = _coerce_optional_stream_index(_clip_export_value(clip, "preferred_audio_stream_index"))
        if clip_type == "video":
            video_clips += 1
            if has_audio:
                audio_source_clips += 1
            else:
                silent_video_clips += 1
            if "audio dropped" in load_note:
                dropped_audio_recovery_clips += 1
            if preferred_audio_index is not None:
                manual_audio_override_clips += 1
        else:
            silent_still_sections += 1
    if audio_source_clips <= 0:
        mode = "silent"
    elif silent_video_clips > 0 or silent_still_sections > 0:
        mode = "mixed-source+silence"
    else:
        mode = "all-source-audio"
    return {
        "mode": mode,
        "video_clips": video_clips,
        "audio_source_clips": audio_source_clips,
        "silent_video_clips": silent_video_clips,
        "silent_still_sections": silent_still_sections,
        "dropped_audio_recovery_clips": dropped_audio_recovery_clips,
        "manual_audio_override_clips": manual_audio_override_clips,
    }


def _audio_source_plan_hint(plan: dict[str, int | str]) -> str:
    parts: list[str] = []
    audio_source_clips = max(0, int(plan.get("audio_source_clips") or 0))
    video_clips = max(0, int(plan.get("video_clips") or 0))
    silent_video_clips = max(0, int(plan.get("silent_video_clips") or 0))
    silent_still_sections = max(0, int(plan.get("silent_still_sections") or 0))
    dropped_audio_recovery_clips = max(0, int(plan.get("dropped_audio_recovery_clips") or 0))
    manual_audio_override_clips = max(0, int(plan.get("manual_audio_override_clips") or 0))
    if video_clips > 1:
        parts.append(f"{audio_source_clips}/{video_clips} video clips provide source audio.")
    if silent_video_clips > 0:
        parts.append(
            f"{silent_video_clips} video clip{'s' if silent_video_clips != 1 else ''} without usable source audio will stay silent."
        )
    if silent_still_sections > 0:
        parts.append(
            f"{silent_still_sections} still-image/GIF section{'s' if silent_still_sections != 1 else ''} will be filled with silence."
        )
    if dropped_audio_recovery_clips > 0:
        parts.append(
            f"{dropped_audio_recovery_clips} recovered clip{'s' if dropped_audio_recovery_clips != 1 else ''} already dropped source audio during import."
        )
    if manual_audio_override_clips > 0:
        parts.append(
            f"{manual_audio_override_clips} clip{'s use' if manual_audio_override_clips != 1 else ' uses'} manual audio stream override{'s' if manual_audio_override_clips != 1 else ''}."
        )
    return " ".join(parts)


def _audio_source_plan_history_notes(plan: dict[str, int | str]) -> list[str]:
    notes = [f"audio-source-plan={str(plan.get('mode') or 'silent')}"]
    video_clips = max(0, int(plan.get("video_clips") or 0))
    audio_source_clips = max(0, int(plan.get("audio_source_clips") or 0))
    notes.append(f"audio-source-clips={audio_source_clips}/{video_clips}")
    silent_video_clips = max(0, int(plan.get("silent_video_clips") or 0))
    silent_still_sections = max(0, int(plan.get("silent_still_sections") or 0))
    dropped_audio_recovery_clips = max(0, int(plan.get("dropped_audio_recovery_clips") or 0))
    manual_audio_override_clips = max(0, int(plan.get("manual_audio_override_clips") or 0))
    if silent_video_clips > 0:
        notes.append(f"audio-silent-video-clips={silent_video_clips}")
    if silent_still_sections > 0:
        notes.append(f"audio-silent-still-sections={silent_still_sections}")
    if dropped_audio_recovery_clips > 0:
        notes.append(f"audio-dropped-recovery-clips={dropped_audio_recovery_clips}")
    if manual_audio_override_clips > 0:
        notes.append(f"audio-manual-stream-overrides={manual_audio_override_clips}")
    return notes


def _open_video_reader(path: str):
    """Open an imageio ffmpeg reader, preferring the bundled ffmpeg binary."""
    import imageio

    _configure_imageio_ffmpeg()
    return imageio.get_reader(path, format="FFMPEG")


def _coerce_frame_count(value) -> int:
    """Return a positive integer frame count, or 0 when unavailable."""
    try:
        count = int(value)
    except Exception:
        return 0
    return count if count > 0 else 0


def _coerce_frame_size(value) -> Optional[tuple[int, int]]:
    """Return a positive (width, height) tuple when metadata provides one."""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            width = int(value[0])
            height = int(value[1])
        except Exception:
            return None
        if width > 0 and height > 0:
            return width, height
    return None


def _is_probably_video_source(path: str, probe: Optional[dict[str, object]] = None) -> bool:
    ext = Path(path).suffix.lower()
    if ext in _VIDEO_EXTS:
        return True
    if _is_segmented_video_source(path):
        return True
    details = probe if probe is not None else _probe_media_details(path)
    if not details or not details.get("has_video"):
        return False
    if bool(details.get("selected_video_attached_pic")) and int(details.get("video_attached_pic_count") or 0) >= int(details.get("video_stream_count") or 0):
        return False
    return True


class _ImportScanInterrupted(Exception):
    pass


def _count_import_frames(path, cancel):
    """Count decoded frames with a cancellable, time-bounded FFmpeg process."""
    executable = _get_ffmpeg_exe()
    if not executable:
        return 0
    kwargs = {}
    environment = external_process_environment()
    if environment is not None:
        kwargs["env"] = environment
    process = subprocess.Popen(
        [executable, "-v", "error", "-i", path, "-map", "0:v:0",
         "-vf", "null", "-progress", "pipe:1", "-nostats", "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kwargs,
    )
    deadline = time.monotonic() + 120
    try:
        while True:
            if cancel.is_set():
                raise _ImportScanInterrupted("Import cancelled.")
            if time.monotonic() >= deadline:
                raise _ImportScanInterrupted("Frame indexing timed out after 120 seconds.")
            try:
                output, _ = process.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            return 0
        counts = re.findall(rb"(?m)^frame=\s*(\d+)", output)
        return int(counts[-1]) if counts else 0
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def _probe_video_clip(path: str) -> tuple[float, int, Optional[tuple[int, int]], object | None]:
    """Return (fps, frame_count, frame_size, first_frame) for a video."""
    reader = _open_video_reader(path)
    first_frame = None
    try:
        meta = reader.get_meta_data()
        try:
            fps = float(meta.get("fps") or 25.0)
        except Exception:
            fps = 25.0
        fps = fps if fps > 0 else 25.0
        frame_size = (
            _coerce_frame_size(meta.get("source_size"))
            or _coerce_frame_size(meta.get("size"))
        )
        frame_count = _coerce_frame_count(meta.get("nframes"))
        if frame_count <= 0:
            cancel = getattr(_import_worker_context, "cancel", None)
            if cancel is not None:
                frame_count = _count_import_frames(path, cancel)
            else:
                try:
                    frame_count = _coerce_frame_count(reader.count_frames())
                except Exception:
                    pass
        if frame_count <= 0 and getattr(_import_worker_context, "cancel", None) is None:
            try:
                import imageio_ffmpeg

                counted, secs = imageio_ffmpeg.count_frames_and_secs(path)
                frame_count = _coerce_frame_count(counted)
                if frame_count <= 0 and secs > 0 and fps > 0:
                    frame_count = max(1, int(round(secs * fps)))
            except Exception:
                pass
        if frame_count <= 0:
            try:
                duration = float(meta.get("duration") or 0.0)
            except Exception:
                duration = 0.0
            if duration > 0 and fps > 0:
                frame_count = max(1, int(round(duration * fps)))
        if frame_count <= 0:
            try:
                first_frame = reader.get_data(0)
            except Exception:
                first_frame = None
            if first_frame is not None:
                frame_size = _frame_dimensions(first_frame)
                frame_count = 1
        elif frame_size is None:
            try:
                first_frame = reader.get_data(0)
            except Exception:
                first_frame = None
            if first_frame is not None:
                frame_size = _frame_dimensions(first_frame)
        return fps, frame_count, frame_size, first_frame
    finally:
        reader.close()


class _VideoDecodePixelLimitExceeded(Exception):
    """Raised when expanding a video would exceed an importer's pixel budget."""


class _VideoDecodeCancelled(Exception):
    """Raised when the user cancels an in-progress video frame expansion."""


def _load_video_frames(
    path: str,
    *,
    preferred_video_stream_index: Optional[int] = None,
    preferred_audio_stream_index: Optional[int] = None,
    load_note: Optional[list[str]] = None,
    pixel_limit: Optional[int] = None,
    cancel_check: Optional[Callable[[int, int], bool]] = None,
) -> tuple[list["PIL.Image.Image"], float]:
    """Decode a whole video into RGBA frames for reuse in GIF Builder."""
    from PIL import Image

    if preferred_video_stream_index is not None or preferred_audio_stream_index is not None:
        clip = _load_video_clip(
            path,
            preferred_video_stream_index=preferred_video_stream_index,
            preferred_audio_stream_index=preferred_audio_stream_index,
        )
        if clip is None:
            raise ValueError(_video_load_failure_hint(
                path,
                preferred_video_stream_index=preferred_video_stream_index,
                preferred_audio_stream_index=preferred_audio_stream_index,
            ))
        frames: list[Image.Image] = []
        try:
            total_frames = max(0, int(clip.total_frames))
            for frame_index in range(total_frames):
                try:
                    frame = clip.get_frame(frame_index)
                except IndexError:
                    break
                except Exception:
                    if frame_index == 0:
                        raise
                    break
                try:
                    if pixel_limit is not None:
                        pixel_limit -= frame.width * frame.height
                        if pixel_limit < 0:
                            raise _VideoDecodePixelLimitExceeded
                    frames.append(frame.convert("RGBA"))
                finally:
                    frame.close()
                if cancel_check is not None and cancel_check(frame_index + 1, total_frames):
                    raise _VideoDecodeCancelled
            if not frames:
                raise ValueError("No readable frames found in the selected video stream.")
            if load_note is not None and clip.load_note:
                load_note.append(str(clip.load_note))
            return frames, max(0.1, float(clip.fps or 25.0))
        except Exception:
            for frame in frames:
                frame.close()
            raise
        finally:
            clip.close()

    reader = _open_video_reader(path)
    frames: list[Image.Image] = []
    try:
        meta = reader.get_meta_data()
        try:
            fps = float(meta.get("fps") or 25.0)
        except Exception:
            fps = 25.0
        fps = fps if fps > 0 else 25.0
        try:
            total_frames = max(0, int(meta.get("nframes") or 0))
        except (TypeError, ValueError, OverflowError):
            total_frames = 0
        frame_index = 0
        while True:
            try:
                frame = reader.get_data(frame_index)
            except IndexError:
                break
            except Exception:
                if frame_index == 0:
                    raise
                break
            if pixel_limit is not None:
                pixel_limit -= int(frame.shape[0]) * int(frame.shape[1])
                if pixel_limit < 0:
                    for decoded in frames:
                        decoded.close()
                    raise _VideoDecodePixelLimitExceeded
            pil = Image.fromarray(frame)
            try:
                frames.append(pil.convert("RGBA"))
            finally:
                pil.close()
            frame_index += 1
            if cancel_check is not None and cancel_check(frame_index, total_frames):
                raise _VideoDecodeCancelled
        if not frames:
            raise ValueError("No readable frames found in video.")
        return frames, fps
    except Exception:
        for frame in frames:
            frame.close()
        raise
    finally:
        reader.close()


def _pil_to_pixmap(pil_img) -> QPixmap:
    from PIL import Image  # noqa: F401
    rgba = pil_img.convert("RGBA")
    try:
        data = rgba.tobytes("raw", "RGBA")
        qi = QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888)
        return QPixmap.fromImage(qi)
    finally:
        rgba.close()


def _apply_adjustments(pil_img, brightness: float, contrast: float,
                       black_point: int, white_point: int,
                       saturation: float, sharpness: float) -> "PIL.Image.Image":
    """Adjust RGB channels while retaining the source alpha channel exactly."""
    from PIL import Image, ImageEnhance, ImageOps
    rgba = pil_img.convert("RGBA")
    alpha = rgba.getchannel("A")
    img = rgba.convert("RGB")
    if black_point > 0 or white_point < 255:
        def _levels(v: int) -> int:
            bp = max(0, min(254, black_point))
            wp = max(bp + 1, min(255, white_point))
            return max(0, min(255, int((v - bp) * 255 / max(1, wp - bp))))
        img = img.point(lambda v: _levels(v))
    if abs(brightness - 1.0) > 0.01:
        img = ImageEnhance.Brightness(img).enhance(brightness)
    if abs(contrast - 1.0) > 0.01:
        img = ImageEnhance.Contrast(img).enhance(contrast)
    if abs(saturation - 1.0) > 0.01:
        img = ImageEnhance.Color(img).enhance(saturation)
    if abs(sharpness - 1.0) > 0.01:
        img = ImageEnhance.Sharpness(img).enhance(sharpness)
    result = img.convert("RGBA")
    result.putalpha(alpha)
    alpha.close()
    img.close()
    rgba.close()
    return result


@lru_cache(maxsize=16)
def _cached_vignette_mask(size: tuple[int, int]) -> "PIL.Image.Image":
    from PIL import Image
    import numpy as np

    w, h = max(1, int(size[0])), max(1, int(size[1]))
    yy, xx = np.ogrid[:h, :w]
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    rx = max(w / 2.0, 1.0)
    ry = max(h / 2.0, 1.0)
    dist = np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2)
    mask_arr = np.clip(1.0 - dist, 0.0, 1.0)
    return Image.fromarray((mask_arr * 255).astype("uint8"), mode="L")


def _apply_filter(pil_img, filter_name: str) -> "PIL.Image.Image":
    """Filter RGB channels while retaining the source alpha channel exactly."""
    from PIL import Image, ImageFilter, ImageOps
    rgba = pil_img.convert("RGBA")
    alpha = rgba.getchannel("A")
    img = rgba.convert("RGB")
    if filter_name == "none":
        pass
    elif filter_name == "greyscale":
        img = img.convert("L").convert("RGB")
    elif filter_name == "sepia":
        img = ImageOps.colorize(img.convert("L"), black=(32, 18, 0), white=(255, 228, 185))
    elif filter_name == "invert":
        img = ImageOps.invert(img)
    elif filter_name == "sharpen":
        img = img.filter(ImageFilter.SHARPEN)
    elif filter_name == "blur":
        img = img.filter(ImageFilter.GaussianBlur(radius=2))
    elif filter_name == "edge_enhance":
        img = img.filter(ImageFilter.EDGE_ENHANCE)
    elif filter_name == "emboss":
        img = img.filter(ImageFilter.EMBOSS)
    elif filter_name == "vignette":
        mask = _cached_vignette_mask(img.size)
        dark = Image.new("RGB", img.size, (0, 0, 0))
        img = Image.composite(img, dark, mask)
    result = img.convert("RGBA")
    result.putalpha(alpha)
    alpha.close()
    img.close()
    rgba.close()
    return result


def _transform_video_frame(pil_img, crop_mode="none", rotation=0,
                           flip_horizontal=False, flip_vertical=False):
    """Apply centered aspect crop, rotation and flips without flattening alpha."""
    from PIL import Image

    result = pil_img.convert("RGBA")
    if flip_horizontal:
        flipped = result.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        result.close()
        result = flipped
    if flip_vertical:
        flipped = result.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        result.close()
        result = flipped
    angle = int(rotation) % 360
    if angle:
        rotated = result.rotate(-angle, expand=True)
        result.close()
        result = rotated
    ratios = {"square": (1, 1), "4:3": (4, 3), "16:9": (16, 9)}
    ratio = ratios.get(crop_mode)
    if ratio:
        width, height = result.size
        target = ratio[0] / ratio[1]
        current = width / height
        if current > target:
            cropped_width = max(1, int(round(height * target)))
            left = (width - cropped_width) // 2
            box = (left, 0, left + cropped_width, height)
        else:
            cropped_height = max(1, int(round(width / target)))
            top = (height - cropped_height) // 2
            box = (0, top, width, top + cropped_height)
        cropped = result.crop(box)
        result.close()
        result = cropped
    return result


def _transformed_frame_size(size, crop_mode="none", rotation=0):
    width, height = map(int, size)
    if int(rotation) % 180:
        width, height = height, width
    ratios = {"square": (1, 1), "4:3": (4, 3), "16:9": (16, 9)}
    ratio = ratios.get(crop_mode)
    if ratio:
        target = ratio[0] / ratio[1]
        if width / height > target:
            width = max(1, int(round(height * target)))
        else:
            height = max(1, int(round(width / target)))
    return width, height


def _coerce_export_size(size: tuple[int, int], fmt: str) -> tuple[int, int]:
    """Clamp export size and round MP4 output up to even dimensions."""
    width = max(1, int(size[0]))
    height = max(1, int(size[1]))
    if fmt == "mp4":
        if width % 2:
            width += 1
        if height % 2:
            height += 1
    return width, height


def _fit_frame_to_canvas(pil_img, canvas_size: tuple[int, int], fmt: str) -> "PIL.Image.Image":
    """Resize a frame to fit inside a shared export canvas with letterboxing."""
    from PIL import Image, ImageOps

    canvas_size = _coerce_export_size(canvas_size, fmt)
    if pil_img.size == canvas_size and pil_img.mode == "RGBA":
        return pil_img.copy()

    rgba = pil_img if pil_img.mode == "RGBA" else pil_img.convert("RGBA")
    fitted = rgba
    canvas = None
    try:
        if rgba.size != canvas_size:
            fitted = ImageOps.contain(rgba, canvas_size, method=Image.Resampling.LANCZOS)
        background = (0, 0, 0, 255) if fmt == "mp4" else (0, 0, 0, 0)
        canvas = Image.new("RGBA", canvas_size, background)
        offset = (
            max(0, (canvas_size[0] - fitted.width) // 2),
            max(0, (canvas_size[1] - fitted.height) // 2),
        )
        canvas.alpha_composite(fitted, dest=offset)
        return canvas
    finally:
        if fitted is not rgba:
            fitted.close()
        if rgba is not pil_img:
            rgba.close()


def _format_extension_filter(label: str, extensions: set[str]) -> str:
    patterns = " ".join(f"*{ext}" for ext in sorted(extensions))
    return f"{label} ({patterns});;All Files (*)"


@lru_cache(maxsize=128)
def _video_has_audio_stream(path: str) -> bool:
    ffprobe_exe = _get_ffprobe_exe()
    if ffprobe_exe:
        try:
            result = _run_external_media_process(
                [
                    ffprobe_exe,
                    "-v", "error",
                    "-select_streams", "a:0",
                    "-show_entries", "stream=index",
                    "-of", "csv=p=0",
                    path,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                text=True,
                timeout=20,
            )
            if result.returncode == 0 and result.stdout.strip():
                return True
        except Exception:
            pass
    ffmpeg_exe = _get_ffmpeg_exe()
    if not ffmpeg_exe:
        return False
    try:
        result = _run_external_media_process(
            [ffmpeg_exe, "-v", "error", "-i", path, "-map", "0:a:0", "-f", "null", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=20,
        )
    except Exception:
        return False
    return result.returncode == 0


def _build_atempo_filters(speed_factor: float) -> list[str]:
    def _fmt(value: float) -> str:
        return f"{value:.6f}".rstrip("0").rstrip(".")

    remaining = max(0.01, float(speed_factor))
    filters: list[str] = []
    while remaining < 0.5:
        filters.append(f"atempo={_fmt(0.5)}")
        remaining /= 0.5
    while remaining > 2.0:
        filters.append(f"atempo={_fmt(2.0)}")
        remaining /= 2.0
    filters.append(f"atempo={_fmt(remaining)}")
    return filters


class _ImageFrameGetter:
    """Picklable frame getter for a single-image clip.

    Using a module-level class instead of a local closure avoids the
    ``AttributeError: Can't pickle local object '_load_image_as_clip.<locals>._get'``
    that occurs when Qt serialises QListWidgetItem UserRole data during a
    drag-to-reorder operation.
    """

    def __init__(self, img: "PIL.Image.Image") -> None:
        self._img = img

    def __call__(self, idx: int) -> "PIL.Image.Image":
        return self._img.copy()

    def _close_reader(self) -> None:
        try:
            self._img.close()
        except Exception:
            pass


class _SequenceFrameGetter:
    """Picklable frame getter backed by one or more in-memory PIL frames."""

    def __init__(self, frames: list["PIL.Image.Image"]) -> None:
        self._frames = list(frames)

    def __call__(self, idx: int) -> "PIL.Image.Image":
        clamped = max(0, min(len(self._frames) - 1, int(idx)))
        return self._frames[clamped].copy()

    def _close_reader(self) -> None:
        for frame in self._frames:
            try:
                frame.close()
            except Exception:
                pass
        self._frames.clear()


class _SnapshotFrameGetter:
    """Owned export images keyed by their original source frame indices."""

    def __init__(self):
        self._frames = {}

    def __call__(self, index):
        return self._frames[int(index)].copy()

    def _close_reader(self):
        for frame in self._frames.values():
            frame.close()
        self._frames.clear()


class _VideoFrameGetter:
    """Picklable frame getter for a multi-frame video clip."""

    def __init__(
        self,
        path: str,
        total_frames: int,
        first_frame=None,
        cleanup_paths: Optional[list[str]] = None,
    ) -> None:
        self._path = path
        self._total_frames = max(1, int(total_frames))
        self._prefetched_frame = first_frame
        self._cleanup_paths = list(cleanup_paths or [])
        self._reader = None
        self._last_idx = -1
        self._last_frame = None
        self._lock = Lock()

    def _open_reader(self) -> None:
        self._reader = _open_video_reader(self._path)

    def _close_reader(self) -> None:
        if self._reader is not None:
            try:
                self._reader.close()
            except Exception:
                pass
            self._reader = None
        self._last_idx = -1
        self._last_frame = None
        self._prefetched_frame = None

    def _release_resources(self) -> None:
        self._close_reader()
        for cleanup_path in self._cleanup_paths:
            _unlink_file_safely(cleanup_path)
        self._cleanup_paths.clear()

    def __call__(self, idx: int) -> "PIL.Image.Image":
        from PIL import Image

        clamped = max(0, min(self._total_frames - 1, int(idx)))
        with self._lock:
            if clamped == self._last_idx and self._last_frame is not None:
                frame = self._last_frame
            elif clamped == 0 and self._prefetched_frame is not None and self._reader is None:
                frame = self._prefetched_frame
                self._last_idx = 0
                self._last_frame = frame
                self._prefetched_frame = None
            else:
                reopened = self._reader is None
                if reopened:
                    self._close_reader()
                    self._open_reader()
                try:
                    if clamped == self._last_idx and self._last_frame is not None:
                        frame = self._last_frame
                    elif not reopened and clamped == self._last_idx + 1:
                        frame = self._reader.get_next_data()
                    else:
                        frame = self._reader.get_data(clamped)
                    self._last_idx = clamped
                    self._last_frame = frame
                except Exception:
                    self._close_reader()
                    raise
        return Image.fromarray(frame).convert("RGBA")

    def __getstate__(self) -> dict:
        return {
            "_path": self._path,
            "_total_frames": self._total_frames,
            "_cleanup_paths": list(self._cleanup_paths),
        }

    def __setstate__(self, state: dict) -> None:
        self._path = state["_path"]
        self._total_frames = max(1, int(state["_total_frames"]))
        self._prefetched_frame = None
        self._cleanup_paths = list(state.get("_cleanup_paths") or [])
        self._reader = None
        self._last_idx = -1
        self._last_frame = None
        self._lock = Lock()


class _ClipEntry:
    """One video clip or image in the video tool's timeline."""

    def __init__(self, path: str, total_frames: int,
                 get_frame_fn, fps: float = 25.0,
                 frame_size: Optional[tuple[int, int]] = None,
                 clip_type: str = "video",
                 has_audio: bool = False,
                 source_path: Optional[str] = None,
                 load_note: str = "",
                 load_strategy: str = "",
                 source_probe: Optional[dict[str, object]] = None,
                 preferred_video_stream_index: Optional[int] = None,
                 preferred_audio_stream_index: Optional[int] = None,
                 preview_audio_probe: Optional[dict[str, object]] = None,
                 preview_audio_selection_valid: bool = True,
                 decoded_pixel_count: Optional[int] = None):
        self.path = path
        self.source_path = source_path or path
        from src.core.editor_projects import _source_stamp
        try:
            self._source_stamp = _source_stamp(os.stat(self.source_path))
        except OSError:
            self._source_stamp = None
        self._source_sha256 = None
        self.total_frames = total_frames
        self.fps = fps
        self._get_frame = get_frame_fn   # callable(frame_idx) → PIL RGBA image
        self.frame_size = frame_size
        self.decoded_pixel_count = decoded_pixel_count
        self.clip_type = clip_type
        self.has_audio = has_audio
        self.load_note = load_note
        self.load_strategy = load_strategy or ("direct" if not load_note else load_note)
        self.source_probe = source_probe
        self.preview_audio_probe = preview_audio_probe if preview_audio_probe is not None else (
            source_probe if self.path == self.source_path else None)
        self.preview_audio_selection_valid = preview_audio_selection_valid
        self.preferred_video_stream_index = _coerce_optional_stream_index(preferred_video_stream_index)
        self.preferred_audio_stream_index = _coerce_optional_stream_index(preferred_audio_stream_index)
        self.speed_percent: int = 100
        self.still_duration_frames: int = 25 if clip_type == "image" else 1
        self.trim_start: int = 0
        self.trim_end: int = max(0, total_frames - 1)
        self._split_timing: Optional[tuple[int, int, int, int, int, int, int, int]] = None

    def _split_render_range(self) -> Optional[tuple[int, int, int]]:
        timing = self._split_timing
        if timing is not None and timing[3:6] == (self.trim_start, self.trim_end, self.speed_percent):
            return timing[:3]
        return None

    def _split_audio_range(self) -> tuple[int, int, int]:
        if self._split_render_range() is not None:
            return self._split_timing[0], self._split_timing[6], self._split_timing[7]
        return self.trim_start, self.trim_end, self.active_frames

    def _set_split_render_range(self, origin: int, output_start: int, count: int,
                                audio_end: int, audio_count: int) -> None:
        # Audio follows the original continuous span, not the rounded video samples.
        self._split_timing = (
            origin, output_start, count, self.trim_start, self.trim_end, self.speed_percent,
            audio_end, audio_count,
        )

    @property
    def base_active_frames(self) -> int:
        return max(0, self.trim_end - self.trim_start + 1)

    @property
    def active_frames(self) -> int:
        if self.clip_type == "image":
            return max(1, int(self.still_duration_frames))
        split_range = self._split_render_range()
        if split_range is not None:
            return split_range[2]
        base = self.base_active_frames
        if base <= 0:
            return 0
        speed = max(0.1, self.speed_percent / 100.0)
        return max(1, int(round(base / speed)))

    def output_index_to_source_offset(self, idx: int) -> int:
        if self.clip_type == "image":
            return 0
        base = self.base_active_frames
        if base <= 0:
            return 0
        speed = max(0.1, self.speed_percent / 100.0)
        split_range = self._split_render_range()
        origin, output_start = split_range[:2] if split_range is not None else (self.trim_start, 0)
        mapped = origin + int((idx + output_start) * speed) - self.trim_start
        return max(0, min(base - 1, mapped))

    def split_second_half_offset(self, output_idx: int) -> Optional[int]:
        if self.clip_type == "image":
            return None
        base = self.base_active_frames
        if base <= 1:
            return None
        current = self.output_index_to_source_offset(output_idx)
        for next_idx in range(max(0, int(output_idx)) + 1, self.active_frames):
            candidate = self.output_index_to_source_offset(next_idx)
            if candidate > current:
                return candidate
        return None

    def get_frame(self, idx: int) -> "PIL.Image.Image":
        return self._get_frame(self.trim_start + self.output_index_to_source_offset(idx))

    def close(self) -> None:
        close_fn = getattr(self._get_frame, "_release_resources", None)
        if callable(close_fn):
            close_fn()
            return
        close_fn = getattr(self._get_frame, "_close_reader", None)
        if callable(close_fn):
            close_fn()


class _ClipOutputFrameIndices:
    """Lazily map every timeline output frame to its corresponding source index."""

    def __init__(self, clip: _ClipEntry):
        self.clip = clip
        self.count = clip.active_frames

    def __len__(self):
        return self.count

    def __iter__(self):
        for output_index in range(self.count):
            yield (
                self.clip.trim_start
                + self.clip.output_index_to_source_offset(output_index)
            )


def _format_clip_label(clip: "_ClipEntry", path: str, icon: str) -> str:
    size = clip.frame_size
    size_text = f"{size[0]}×{size[1]}  •  " if size else ""
    if clip.clip_type == "image":
        return f"{icon}  {Path(path).name}  [{size_text}still • {clip.still_duration_frames} fr]"
    speed_suffix = "" if clip.speed_percent == 100 else f" • {clip.speed_percent}% speed"
    return f"{icon}  {Path(path).name}  [{size_text}{clip.active_frames} fr @ {clip.fps:.1f} fps{speed_suffix}]"


_ADJUSTMENT_DEFAULT_VALUES = {
    "brightness": 100,
    "contrast": 100,
    "saturation": 100,
    "sharpness": 100,
    "black_point": 0,
    "white_point": 255,
}


def _load_video_clip(
    path: str,
    *,
    preferred_video_stream_index: Optional[int] = None,
    preferred_audio_stream_index: Optional[int] = None,
) -> Optional["_ClipEntry"]:
    return _load_identified_clip(path, lambda: _decode_video_clip(
        path, preferred_video_stream_index=preferred_video_stream_index,
        preferred_audio_stream_index=preferred_audio_stream_index))


def _load_identified_clip(path, decode):
    from src.core.editor_projects import _source_stamp
    try:
        stamp = _source_stamp(os.stat(path))
    except OSError:
        stamp = None
    clip = decode()
    if clip is not None:
        try:
            if stamp is not None and stamp != _source_stamp(os.stat(path)):
                raise ValueError("Media changed during import")
            clip._source_stamp = stamp
        except (OSError, ValueError):
            clip.close()
            return None
    return clip


def _decode_video_clip(
    path: str,
    *,
    preferred_video_stream_index: Optional[int] = None,
    preferred_audio_stream_index: Optional[int] = None,
) -> Optional["_ClipEntry"]:
    """Try to load a video file using imageio-ffmpeg.  Returns None on failure."""
    preferred_video_stream_index = _coerce_optional_stream_index(preferred_video_stream_index)
    preferred_audio_stream_index = _coerce_optional_stream_index(preferred_audio_stream_index)
    allow_direct_open = preferred_video_stream_index is None and preferred_audio_stream_index is None

    def _try_load_candidate(actual_path: str, *, source_retry_note: str = "") -> Optional["_ClipEntry"]:
        probe = _probe_media_details(
            actual_path,
            preferred_video_stream_index=preferred_video_stream_index,
            preferred_audio_stream_index=preferred_audio_stream_index,
        )
        if allow_direct_open:
            try:
                fps, frame_count, frame_size, first_frame = _probe_video_clip(actual_path)
                if frame_count <= 0:
                    return None
                if probe and bool(probe.get("selected_video_attached_pic")):
                    raise RuntimeError("Attached-picture stream selected")
                note = _join_note_parts(source_retry_note)
                return _ClipEntry(
                    actual_path,
                    frame_count,
                    _VideoFrameGetter(actual_path, frame_count, first_frame),
                    fps,
                    frame_size=frame_size,
                    clip_type="video",
                    has_audio=_video_has_audio_stream(actual_path),
                    source_path=path,
                    load_note=note,
                    load_strategy=note or "direct",
                    source_probe=probe,
                    preview_audio_probe=probe,
                    preferred_video_stream_index=preferred_video_stream_index if preferred_video_stream_index is not None else _coerce_optional_stream_index(probe.get("video_stream_index") if probe else None),
                    preferred_audio_stream_index=preferred_audio_stream_index if preferred_audio_stream_index is not None else _coerce_optional_stream_index(probe.get("audio_stream_index") if probe else None),
                )
            except _ImportScanInterrupted:
                raise
            except Exception:
                probe = _probe_media_details(
                    actual_path,
                    preferred_video_stream_index=preferred_video_stream_index,
                    preferred_audio_stream_index=preferred_audio_stream_index,
                )
        manual_stream_note = _stream_selection_note(probe, manual=preferred_video_stream_index is not None)
        recovered_path, recovery_note, recovery_probe = _attempt_video_recovery(
            actual_path,
            probe,
            force_recovery=not allow_direct_open,
            allow_alternate_streams=preferred_video_stream_index is None,
        )
        if recovered_path:
            try:
                fps, frame_count, frame_size, first_frame = _probe_video_clip(recovered_path)
                if frame_count <= 0:
                    _unlink_file_safely(recovered_path)
                    recovered_path = None
                else:
                    active_probe = recovery_probe or probe
                    playable_probe = _probe_media_details(recovered_path)
                    note = _join_note_parts(source_retry_note, manual_stream_note, recovery_note)
                    return _ClipEntry(
                        recovered_path,
                        frame_count,
                        _VideoFrameGetter(recovered_path, frame_count, first_frame, cleanup_paths=[recovered_path]),
                        fps,
                        frame_size=frame_size,
                        clip_type="video",
                        has_audio=bool(playable_probe.get("has_audio")) if playable_probe else _video_has_audio_stream(recovered_path),
                        source_path=path,
                        load_note=note,
                        load_strategy=note,
                        source_probe=active_probe,
                        preferred_video_stream_index=preferred_video_stream_index if preferred_video_stream_index is not None else _coerce_optional_stream_index(active_probe.get("video_stream_index") if active_probe else None),
                        preferred_audio_stream_index=preferred_audio_stream_index if preferred_audio_stream_index is not None else _coerce_optional_stream_index(active_probe.get("audio_stream_index") if active_probe else None),
                        preview_audio_probe=playable_probe,
                        preview_audio_selection_valid=(
                            preferred_audio_stream_index is None or
                            preferred_audio_stream_index == _coerce_optional_stream_index(
                                active_probe.get("audio_stream_index") if active_probe else None)),
                    )
            except _ImportScanInterrupted:
                _unlink_file_safely(recovered_path)
                raise
            except Exception:
                _unlink_file_safely(recovered_path)
                recovered_path = None
        still_frame = _extract_visual_still_frame(actual_path, probe)
        if still_frame is None:
            return None
        try:
            note = _join_note_parts(source_retry_note, manual_stream_note, _visual_still_fallback_note(probe))
            return _ClipEntry(
                actual_path,
                1,
                _ImageFrameGetter(still_frame),
                25.0,
                frame_size=still_frame.size,
                clip_type="image",
                has_audio=bool(probe.get("has_audio")) if probe else False,
                source_path=path,
                load_note=note,
                load_strategy=note,
                source_probe=probe,
                preferred_video_stream_index=preferred_video_stream_index,
                preferred_audio_stream_index=preferred_audio_stream_index,
            )
        except Exception:
            try:
                still_frame.close()
            except Exception:
                pass
            return None

    clip = _try_load_candidate(path)
    if clip is not None:
        return clip
    for alternate_path in _disc_sidecar_sources(path):
        clip = _try_load_candidate(
            alternate_path,
            source_retry_note=_disc_sidecar_retry_note(path, alternate_path),
        )
        if clip is not None:
            return clip
    return None


def _load_image_as_clip(
        path: str, *, pixel_limit: Optional[int] = None) -> Optional["_ClipEntry"]:
    return _load_identified_clip(
        path, lambda: _decode_image_as_clip(path, pixel_limit=pixel_limit)
    )


def _retained_image_pixel_count(clip: "_ClipEntry") -> int:
    """Count eagerly retained still and sequence pixels for one clip."""
    if clip.clip_type not in ("image", "gif"):
        return 0
    if clip.decoded_pixel_count is not None:
        return clip.decoded_pixel_count
    if clip.frame_size:
        return clip.frame_size[0] * clip.frame_size[1]
    return 0


def _timeline_image_pixel_count(clips: list["_ClipEntry"]) -> int:
    """Count eagerly retained still and sequence pixels in the Video timeline."""
    return sum(_retained_image_pixel_count(clip) for clip in clips)


class _ImageImportPixelLimitError(ValueError):
    """Image sources exceed the amount that can be retained safely."""


def _decode_image_as_clip(
        path: str, *, pixel_limit: Optional[int] = None) -> Optional["_ClipEntry"]:
    """Wrap a still image or animated GIF file as a clip."""
    frames = []
    decoded_pixel_count = 0
    pixel_limit = MAX_TOTAL_PIXELS if pixel_limit is None else max(0, pixel_limit)

    def append_sequence_frame(image) -> None:
        nonlocal decoded_pixel_count
        width, height = image.size
        frame_pixels = width * height
        if frame_pixels > pixel_limit - decoded_pixel_count:
            raise _ImageImportPixelLimitError(
                f"Image sources exceed the {MAX_TOTAL_PIXELS:,}-pixel import limit"
            )
        frames.append(image.convert("RGBA"))
        decoded_pixel_count += frame_pixels

    try:
        from PIL import Image

        ext = Path(path).suffix.lower()
        if ext == ".gif":
            gif = Image.open(path)
            durations: list[int] = []
            try:
                n = getattr(gif, "n_frames", 1)
                if n <= 1:
                    append_sequence_frame(gif)
                else:
                    # Pillow seek already applies palette transparency and rectangle-scoped
                    # disposal. Re-compositing its full frames loses retained background pixels.
                    for i in range(n):
                        gif.seek(i)
                        append_sequence_frame(gif)
                        durations.append(max(1, int(gif.info.get("duration", 100) or 100)))
            finally:
                gif.close()
            fps = 25.0
            if durations:
                avg_duration = sum(durations) / len(durations)
                if avg_duration > 0:
                    fps = max(0.1, min(60.0, 1000.0 / avg_duration))
            total_frames = max(1, len(frames))
            getter = _SequenceFrameGetter(frames)
            return _ClipEntry(
                path,
                total_frames,
                getter,
                fps,
                frame_size=frames[0].size if frames else None,
                clip_type="gif",
                decoded_pixel_count=decoded_pixel_count,
            )

        if ext in (".tif", ".tiff"):
            with Image.open(path) as tiff:
                frame_count = getattr(tiff, "n_frames", 1)
                if tiff.format == "TIFF" and frame_count > 1:
                    for index in range(frame_count):
                        if index:
                            tiff.info.clear()
                            tiff.palette = None
                        tiff.seek(index)
                        append_sequence_frame(tiff)
                    return _ClipEntry(
                        path,
                        len(frames),
                        _SequenceFrameGetter(frames),
                        25.0,
                        frame_size=(max(frame.width for frame in frames),
                                    max(frame.height for frame in frames)),
                        clip_type="gif",
                        decoded_pixel_count=decoded_pixel_count,
                    )

        # Check ordinary still-image dimensions from the file header before decoding
        # pixels. Custom game/vector formats may not be Pillow-readable, so those
        # receive the same check after their format-specific loader returns.
        if ext not in (".svg", ".svgz"):
            try:
                with Image.open(path) as source_image:
                    width, height = source_image.size
                if width * height > pixel_limit:
                    raise _ImageImportPixelLimitError(
                        f"Image sources exceed the {MAX_TOTAL_PIXELS:,}-pixel import limit"
                    )
            except _ImageImportPixelLimitError:
                raise
            except Exception:
                pass

        from ..core.alpha_processor import load_image
        from ..core.file_converter import SVGPixelLimitError
        try:
            if ext in (".svg", ".svgz"):
                img = load_image(path, pixel_limit=pixel_limit)
            else:
                img = load_image(path)
        except SVGPixelLimitError as exc:
            raise _ImageImportPixelLimitError(
                f"Image sources exceed the {MAX_TOTAL_PIXELS:,}-pixel import limit"
            ) from exc
        if img.width * img.height > pixel_limit:
            img.close()
            raise _ImageImportPixelLimitError(
                f"Image sources exceed the {MAX_TOTAL_PIXELS:,}-pixel import limit"
            )
        return _ClipEntry(
            path, 1, _ImageFrameGetter(img), 25.0, frame_size=img.size,
            clip_type="image", decoded_pixel_count=img.width * img.height,
        )
    except _ImageImportPixelLimitError:
        for frame in frames:
            frame.close()
        raise
    except Exception:
        for frame in frames:
            frame.close()
        return None


def _make_hslider(lo: int, hi: int, val: int) -> QSlider:
    """Return a horizontal QSlider."""
    s = QSlider(Qt.Orientation.Horizontal)
    s.setRange(lo, hi)
    s.setValue(val)
    s.setTracking(True)
    return s


class _ClipListWidget(QListWidget):
    """Drag-to-reorder clip list that also accepts dropped video/image files.

    Each item stores a serializable token in ``_CLIP_ROLE`` and resolves it to
    the original ``_ClipEntry``. ``order_changed`` fires after internal drags.
    """

    files_dropped = pyqtSignal(list, int)  # list[str], insert_row
    order_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clip_tokens: weakref.WeakValueDictionary[int, _ClipEntry] = (
            weakref.WeakValueDictionary()
        )
        self._next_clip_token = 0
        # InternalMove keeps _ClipEntry objects intact across drags (same
        # reasoning as _FrameListWidget in gif_builder.py); MIME data must not
        # serialize clip objects because their readers and temp-file ownership
        # are not safe to duplicate.
        self.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)
        self.setAcceptDrops(True)
        self.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.model().rowsMoved.connect(lambda *_: self.order_changed.emit())

    def set_clip(self, item: QListWidgetItem, clip: "_ClipEntry") -> None:
        self._next_clip_token += 1
        token = self._next_clip_token
        self._clip_tokens[token] = clip
        item.setData(_CLIP_ROLE, token)

    def clip_for_item(self, item: Optional[QListWidgetItem]) -> Optional["_ClipEntry"]:
        if item is None:
            return None
        value = item.data(_CLIP_ROLE)
        if isinstance(value, int) and not isinstance(value, bool):
            return self._clip_tokens.get(value)
        # Keep compatibility with integrations/tests that populate the list
        # directly rather than using set_clip().
        return value if isinstance(value, _ClipEntry) else None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls()
                     if url.toLocalFile()]
            if paths:
                pos = event.position().toPoint()
                row = self.count()
                index = self.indexAt(pos)
                if index.isValid():
                    row = index.row()
                    rect = self.visualRect(index)
                    if pos.y() > rect.center().y():
                        row += 1
                self.files_dropped.emit(paths, row)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class _ThumbnailSignals(QObject):
    completed = pyqtSignal(object, object)


class _MediaImportResult:
    def __init__(self):
        self.clips = []
        self.failures = []
        self.skipped = []

    def close(self):
        for clip, _path in self.clips:
            clip.close()
        self.clips.clear()

    def __del__(self):
        self.close()


class _MediaImportSignals(QObject):
    completed = pyqtSignal(object, object)


class _MediaImportTask(QRunnable):
    """Load at most one batch at a time, without using Qt widgets in the worker."""

    def __init__(self, paths, video_only, pixel_limit):
        super().__init__()
        self.paths = list(paths)
        self.video_only = video_only
        self.pixel_limit = pixel_limit
        self.cancelled = Event()
        self.signals = _MediaImportSignals()

    def run(self):
        result = _MediaImportResult()
        _import_worker_context.cancel = self.cancelled
        try:
            for path in self.paths:
                if self.cancelled.is_set():
                    break
                name = Path(path).name
                ext = Path(path).suffix.lower()
                try:
                    if ext in _IMAGE_EXTS:
                        if self.video_only:
                            result.skipped.append(name)
                            continue
                        clip = _load_image_as_clip(path, pixel_limit=self.pixel_limit)
                        if clip is None:
                            result.skipped.append(name)
                            continue
                        self.pixel_limit = max(0, self.pixel_limit - _retained_image_pixel_count(clip))
                    else:
                        if ext not in _VIDEO_EXTS:
                            probe = _probe_media_details(path)
                            if not _is_probably_video_source(path, probe):
                                if probe:
                                    result.failures.append((name, _video_load_failure_hint(path)))
                                else:
                                    result.skipped.append(name)
                                continue
                        clip = _load_video_clip(path)
                        if clip is None:
                            result.failures.append((name, _video_load_failure_hint(path)))
                            continue
                        if self.cancelled.is_set():
                            clip.close()
                            break
                        if isinstance(clip._get_frame, _VideoFrameGetter):
                            try:
                                clip.get_frame(0).close()
                                first_frame = clip._get_frame._last_frame
                                clip._get_frame._close_reader()
                                clip._get_frame._prefetched_frame = first_frame
                            except Exception:
                                clip.close()
                                result.failures.append((name, "Could not decode the first video frame."))
                                continue
                    result.clips.append((clip, path))
                except _ImportScanInterrupted as exc:
                    if not self.cancelled.is_set():
                        result.failures.append((name, str(exc)))
                    break
                except Exception as exc:
                    result.failures.append((name, str(exc)))
        finally:
            del _import_worker_context.cancel
            if self.cancelled.is_set():
                result.close()
            self.signals.completed.emit(self, result)


_media_import_pool = None


class _ThumbnailTask(QRunnable):
    def __init__(self, key, image, render, signals):
        super().__init__()
        self._key = key
        self._image = image
        self._render = render
        self._signals = signals

    def run(self):
        try:
            result = self._render(self._image)
        except Exception:
            result = None
        finally:
            try:
                self._image.close()
            except Exception:
                pass
        self._signals.completed.emit(self._key, result)


class _HorizontalTimeline(QWidget):
    """A frame-based view of the builder's existing clip sequence."""

    seek_requested = pyqtSignal(int, int)
    reorder_requested = pyqtSignal(int, int)
    _MAX_WIDTH = 1000000
    _THUMB_SIZE = QSize(80, 45)
    _THUMB_LIMIT = 128
    _THUMB_WORKERS = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clips = []
        self._fps = 25
        self._playhead = 0
        self._selected = -1
        self._zoom = 80
        self._thumbnails = OrderedDict()
        self._thumbnail_pending = OrderedDict()
        self._thumbnail_inflight = set()
        self._thumbnail_missing = set()
        self._thumbnail_pool = QThreadPool(self)
        self._thumbnail_pool.setMaxThreadCount(self._THUMB_WORKERS)
        self._thumbnail_signals = _ThumbnailSignals(self)
        self._thumbnail_signals.completed.connect(self._thumbnail_completed)
        self._thumbnail_timer = QTimer(self)
        self._thumbnail_timer.setSingleShot(True)
        self._thumbnail_timer.timeout.connect(self._render_next_thumbnail)
        self._pressed_row = None
        self._pressed_clip = None
        self._press_pos = None
        self._insertion = None
        self._drag_view_x = None
        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(40)
        self._drag_scroll_timer.timeout.connect(self._scroll_drag)
        self.setAccessibleName("Video timeline")
        self.setToolTip("Click to select and seek; drag a clip to reorder. Use the scrollbar and zoom to navigate.")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumHeight(72)

    def set_state(self, clips, fps, playhead, selected):
        self._clips = list(clips)
        if (self._pressed_row is not None
                and (self._pressed_row >= len(self._clips)
                     or self._clips[self._pressed_row] is not self._pressed_clip)):
            self._cancel_drag()
        self._thumbnail_missing = {
            key for key in self._thumbnail_missing
            if key[0]() in self._clips and key[0]().trim_start == key[1]
        }
        self._thumbnail_pending = OrderedDict(
            (key, value) for key, value in self._thumbnail_pending.items()
            if key[0]() in self._clips and key[0]().trim_start == key[1]
        )
        self._fps = max(1, fps)
        self._playhead = playhead
        self._selected = selected
        self._resize_track()
        self.update()

    def set_zoom(self, value):
        self._zoom = value
        self._resize_track()
        self.update()

    @staticmethod
    def _thumbnail_key(clip):
        return weakref.ref(clip), clip.trim_start

    def _store_thumbnail(self, key, pixmap):
        if pixmap.isNull():
            return
        self._thumbnails[key] = pixmap.scaled(
            self._THUMB_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        self._thumbnails.move_to_end(key)
        self._thumbnail_missing.discard(key)
        while len(self._thumbnails) > self._THUMB_LIMIT:
            self._thumbnails.popitem(last=False)
        self.update()

    def cache_preview(self, clip, pixmap):
        key = self._thumbnail_key(clip)
        if key not in self._thumbnails:
            self._store_thumbnail(key, pixmap)

    def _thumbnail_source(self, clip):
        """Snapshot decoded source pixels before the bounded thumbnail worker runs."""
        from PIL import Image

        getter = clip._get_frame
        if isinstance(getter, _ImageFrameGetter):
            return getter._img.copy()
        if isinstance(getter, _SequenceFrameGetter) and getter._frames:
            return getter._frames[min(clip.trim_start, len(getter._frames) - 1)].copy()
        elif isinstance(getter, _VideoFrameGetter):
            with getter._lock:
                array = getter._prefetched_frame if clip.trim_start == 0 else None
                if array is None and getter._last_idx == clip.trim_start:
                    array = getter._last_frame
                if array is not None:
                    array = array.copy()
            if array is not None:
                return Image.fromarray(array)
        return None

    @classmethod
    def _render_thumbnail(cls, image):
        """Resize already-decoded pixels off the UI thread; never open a reader."""
        from PIL import Image

        thumbnail = None
        try:
            width, height = image.size
            scale = min(
                cls._THUMB_SIZE.width() / max(1, width),
                cls._THUMB_SIZE.height() / max(1, height), 1,
            )
            thumbnail = image.resize((max(1, round(width * scale)),
                                      max(1, round(height * scale))),
                                     Image.Resampling.BILINEAR).convert("RGBA")
            return thumbnail.width, thumbnail.height, thumbnail.tobytes()
        except Exception:
            return None
        finally:
            if thumbnail is not None:
                thumbnail.close()

    def prime_video_thumbnail(self, clip):
        self._queue_thumbnail(clip)

    def _mark_thumbnail_missing(self, key):
        self._thumbnail_missing.add(key)
        if len(self._thumbnail_missing) > self._THUMB_LIMIT:
            self._thumbnail_missing.pop()

    def _queue_thumbnail(self, clip):
        key = self._thumbnail_key(clip)
        if (key not in self._thumbnails and key not in self._thumbnail_missing
                and key not in self._thumbnail_pending
                and key not in self._thumbnail_inflight
                and len(self._thumbnail_pending) + len(self._thumbnail_inflight)
                < self._THUMB_LIMIT):
            self._thumbnail_pending[key] = None
            if not self._thumbnail_timer.isActive():
                self._thumbnail_timer.start(0)

    def _render_next_thumbnail(self):
        while (self._thumbnail_pending
               and self._thumbnail_pool.activeThreadCount() < self._THUMB_WORKERS):
            key, _ = self._thumbnail_pending.popitem(last=False)
            clip = key[0]()
            if clip is None or clip not in self._clips or clip.trim_start != key[1]:
                continue
            try:
                image = self._thumbnail_source(clip)
            except Exception:
                image = None
            if image is None:
                self._mark_thumbnail_missing(key)
                continue
            self._thumbnail_inflight.add(key)
            self._thumbnail_pool.start(_ThumbnailTask(
                key, image, self._render_thumbnail, self._thumbnail_signals,
            ))
        if self._thumbnail_pending and not self._thumbnail_timer.isActive():
            delay = 0 if (
                self._thumbnail_pool.activeThreadCount() < self._THUMB_WORKERS
            ) else 10
            self._thumbnail_timer.start(delay)

    def _thumbnail_completed(self, key, result):
        self._thumbnail_inflight.discard(key)
        clip = key[0]()
        if clip is not None and clip in self._clips and clip.trim_start == key[1]:
            if result is None:
                self._mark_thumbnail_missing(key)
            else:
                width, height, data = result
                image = QImage(
                    data, width, height, width * 4, QImage.Format.Format_RGBA8888,
                ).copy()
                self._store_thumbnail(key, QPixmap.fromImage(image))
        if self._thumbnail_pending and not self._thumbnail_timer.isActive():
            self._thumbnail_timer.start(0)

    def _scale(self):
        frames = sum(c.active_frames for c in self._clips)
        desired = self._zoom / self._fps
        return min(desired, (self._MAX_WIDTH - 16) / max(1, frames))

    def _resize_track(self):
        frames = sum(c.active_frames for c in self._clips)
        width = min(self._MAX_WIDTH, max(240, int(frames * self._scale()) + 16))
        height = max(72, self.fontMetrics().height() * 2 + 27)
        if self.size() != QSize(width, height):
            self.resize(width, height)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().base())
        painter.setPen(self.palette().text().color())
        scale = self._scale()
        # Choose a readable ruler interval and draw only the exposed portion.
        interval = 1
        while interval * self._fps * scale < 65:
            interval *= 2
        left = max(0, int((event.rect().left() - 8) / (self._fps * scale * interval)))
        right = int((event.rect().right() - 8) / (self._fps * scale * interval)) + 1
        for tick in range(left, right + 1):
            seconds = tick * interval
            x = 8 + int(seconds * self._fps * scale)
            painter.drawLine(x, 15, x, 21)
            painter.drawText(x + 2, 13, f"{seconds}s")
        start = 0
        top = 23
        height = self.height() - top - 4
        for index, clip in enumerate(self._clips):
            end = start + clip.active_frames
            x1, x2 = 8 + int(start * scale), 8 + int(end * scale)
            rect = QRect(x1, top, max(1, x2 - x1), height)
            if rect.intersects(event.rect()):
                painter.fillRect(rect, self.palette().highlight() if index == self._selected
                                 else self.palette().alternateBase())
                key = self._thumbnail_key(clip)
                pixmap = self._thumbnails.get(key)
                if pixmap is None:
                    self._queue_thumbnail(clip)
                else:
                    self._thumbnails.move_to_end(key)
                    painter.save()
                    painter.setClipRect(rect.intersected(event.rect()))
                    step = max(1, pixmap.width())
                    first = max(0, (event.rect().left() - x1) // step)
                    last = min((rect.width() + step - 1) // step,
                               (event.rect().right() - x1) // step + 1)
                    for tile in range(first, last):
                        painter.drawPixmap(x1 + tile * step, top + 1, pixmap)
                    painter.restore()
                painter.setPen(self.palette().text().color())
                painter.drawRect(rect.adjusted(0, 0, -1, -1))
                painter.save()
                painter.setClipRect(rect.adjusted(3, 1, -2, -1))
                name = Path(clip.source_path or "").name or f"Clip {index + 1}"
                painter.fillRect(rect.adjusted(1, 1, -1, -1), QColor(0, 0, 0, 130))
                painter.setPen(QColor("white"))
                painter.drawText(rect.adjusted(4, 2, -2, -2), int(Qt.AlignmentFlag.AlignTop),
                                 f"{name}\n{clip.active_frames / self._fps:.2f} s")
                painter.restore()
            start = end
        if start:
            x = 8 + int(self._playhead * scale)
            painter.setPen(QPen(QColor("#e5484d"), 2))
            painter.drawLine(x, 0, x, self.height())
        if self._insertion is not None:
            frame = sum(c.active_frames for c in self._clips[:self._insertion])
            x = 8 + int(frame * scale)
            painter.setPen(QPen(self.palette().highlight().color(), 3))
            painter.drawLine(x, top, x, self.height() - 2)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._clips:
            frame = self._frame_at(event.position().x())
            self._pressed_row = self._row_at(frame)
            self._pressed_clip = self._clips[self._pressed_row]
            self._press_pos = event.position().toPoint()
            self._insertion = None
            event.accept()
            return
        super().mousePressEvent(event)

    def _frame_at(self, x):
        return max(0, min(sum(c.active_frames for c in self._clips) - 1,
                          int((x - 8) / self._scale())))

    def _row_at(self, frame):
        end = 0
        for row, clip in enumerate(self._clips):
            end += clip.active_frames
            if frame < end:
                return row
        return max(0, len(self._clips) - 1)

    def _insertion_at(self, x):
        frame = (x - 8) / self._scale()
        start = 0
        for row, clip in enumerate(self._clips):
            if frame < start + clip.active_frames / 2:
                return row
            start += clip.active_frames
        return len(self._clips)

    def mouseMoveEvent(self, event):
        if self._pressed_row is not None:
            if (self._insertion is not None or
                    (event.position().toPoint() - self._press_pos).manhattanLength()
                    >= QApplication.startDragDistance()):
                self._insertion = self._insertion_at(event.position().x())
                viewport = self.parentWidget()
                self._drag_view_x = self.mapTo(viewport, event.position().toPoint()).x()
                self._drag_scroll_timer.start()
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_row is not None:
            row, insertion = self._pressed_row, self._insertion
            self._cancel_drag()
            if insertion is None:
                frame = self._frame_at(event.position().x())
                self.seek_requested.emit(self._row_at(frame), frame)
            else:
                self.reorder_requested.emit(row, insertion)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _scroll_drag(self):
        if self._insertion is None or self._drag_view_x is None:
            return
        viewport = self.parentWidget()
        scroll = viewport.parentWidget()
        if not isinstance(scroll, QScrollArea):
            return
        margin = 30
        direction = (-1 if self._drag_view_x < margin else
                     1 if self._drag_view_x >= viewport.width() - margin else 0)
        bar = scroll.horizontalScrollBar()
        old = bar.value()
        bar.setValue(old + direction * 24)
        if old != bar.value():
            x = self.mapFrom(viewport, QPoint(self._drag_view_x, 0)).x()
            self._insertion = self._insertion_at(x)
            self.update()

    def _cancel_drag(self):
        self._drag_scroll_timer.stop()
        self._pressed_row = self._pressed_clip = self._press_pos = self._insertion = None
        self._drag_view_x = None
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._pressed_row is not None:
            self._cancel_drag()
            event.accept()
            return
        super().keyPressEvent(event)


class VideoToolDialog(QDialog):
    """Lightweight video editor dialog.

    Combines multiple clips, applies visual adjustments and filters, and
    exports the result. MP4 exports can optionally carry over source audio
    from video clips while still-image/GIF sections render as silence. Video
    clips and MP4 export require imageio, imageio-ffmpeg, and a working
    ffmpeg executable. Animated WebP/APNG export needs imageio-ffmpeg, FFmpeg,
    and NumPy; GIF export also works without those video dependencies.
    """
    status_notice = pyqtSignal(str, int)
    queue_status_changed = pyqtSignal(str)
    export_finished = pyqtSignal()
    SHORTCUT_DEFS = (
        ("video_remove_selected", "Delete", "Remove selected clip", "Video Builder"),
        ("video_toggle_play", "Space", "Play or pause preview", "Video Builder"),
        ("video_export", "Ctrl+S", "Export video or GIF", "Video Builder"),
        ("video_split_clip", "Ctrl+E", "Split clip at playhead", "Video Builder"),
        ("video_undo", "Ctrl+Z", "Undo timeline edit", "Video Builder"),
        ("video_redo", "Ctrl+Shift+Z", "Redo timeline edit", "Video Builder"),
    )

    def __init__(self, parent=None, tooltip_mgr=None):
        super().__init__(parent)
        self.setWindowTitle("🎬 Video Builder")
        self.setMinimumSize(480, 320)
        self.resize(1320, 820)
        self.setModal(False)
        self._tooltip_mgr = tooltip_mgr
        _configure_imageio_ffmpeg()
        self._clips: list[_ClipEntry] = []
        self._undo_stack = []
        self._redo_stack = []
        self._history_entries = set()
        self._history_restoring = False
        self._history_depth = 0
        self._history_gesture = None
        self._preview_video_getter = None
        self._export_worker = None
        self._extract_worker = None
        self._extract_progress = None
        self._extract_close_after = False
        self._media_import_task = None
        self._media_import_progress = None
        self._export_selecting = False
        self._export_canceling = False
        self._close_after_export = False
        self._export_deferred_result = None
        self._close_cleanup_complete = False
        self._export_progress = None
        self._export_copy_jobs = deque()
        self._export_poll = QTimer(self)
        self._export_poll.timeout.connect(self._poll_export_cancel)
        self._preview_timer = QTimer(self)
        self._preview_timer.timeout.connect(self._advance_preview)
        self._is_playing: bool = False
        self._preview_clock = time.monotonic
        self._preview_anchor = self._preview_clock()
        self._preview_anchor_frame = 0
        self._preview_loop = 0
        self._preview_advancing = False
        self._preview_audio = None
        self._preview_audio_clip = None
        self._preview_audio_error = ""
        self._ffmpeg_available = _has_ffmpeg()
        self._imageio_available = _has_imageio()
        self._imageio_ffmpeg_available = _has_imageio_ffmpeg()
        self._numpy_available = _has_numpy()
        self._video_io_diagnostics = _video_io_diagnostics()
        self._import_detail_expanded = False
        self._video_io_available = (
            self._ffmpeg_available
            and self._imageio_available
            and self._imageio_ffmpeg_available
        )
        self._mp4_export_available = self._video_io_available
        self._animated_export_available = (
            self._imageio_ffmpeg_available
            and self._ffmpeg_available
            and self._numpy_available
        )
        from src.core.settings_manager import SettingsManager
        from src.core.video_presets import VideoExportPresets
        self._export_presets = VideoExportPresets(self._resolve_settings() or SettingsManager())
        self._workspace_settings = self._export_presets.settings
        self._build_ui()
        self.queue_status_changed.connect(self._refresh_session_status)
        mgr = self._resolve_tooltip_mgr()
        if mgr is not None:
            self.register_tooltips(mgr)
        self._setup_shortcuts()
        self._refresh_session_status()
        from .editor_project import EditorProjectController
        self._project = EditorProjectController(self, "video")
        self._history_controls = tuple(self._project.controls().items())
        for name in self._project.rules:
            control = getattr(self, name)
            signal = (control.toggled if isinstance(control, QCheckBox) else
                      control.currentIndexChanged if isinstance(control, QComboBox) else
                      control.valueChanged)
            signal.connect(self._on_history_control_changed)
        for control in self.findChildren(QSlider):
            if control is not self._scrubber:
                control.sliderPressed.connect(self._begin_history_gesture)
                control.sliderReleased.connect(self._finish_history_gesture)
        self._update_history_controls()
        self._project._observed = self._project.fingerprint()
        self._project._saved = self._project._observed
        self._project._autosaved = self._project._observed

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = scrollable_dialog_layout(self)
        self._export_content = root.parentWidget()

        title = QLabel("🎬  Video Builder")
        title.setObjectName("subheader")
        root.addWidget(title)

        self._capability_lbl = QLabel(_video_capability_summary())
        self._capability_lbl.setWordWrap(True)
        self._capability_lbl.setProperty(
            "capabilityState", "limited" if _video_capability_has_limits() else "ready"
        )
        self._capability_lbl.setToolTip(_video_capability_details())
        self._capability_lbl.clear()
        self._capability_lbl.hide()
        root.addWidget(self._capability_lbl)
        self._session_status_lbl = QLabel("")
        self._session_status_lbl.setWordWrap(True)
        self._session_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._session_status_lbl.setProperty("toolGuidance", True)
        self._session_status_lbl.hide()
        root.addWidget(self._session_status_lbl)

        if not self._video_io_available:
            fallback_formats = (
                "animated GIF, WebP and APNG"
                if self._animated_export_available else "animated GIF"
            )
            warn = QLabel(
                "⚠  Video import and MP4 export need imageio, imageio-ffmpeg, and a working ffmpeg executable.  "
                f"You can still add images/GIFs and export {fallback_formats}.\n"
                f"{self._video_io_diagnostics}"
            )
            warn.setWordWrap(True)
            warn.setProperty("statusTone", "warning")
            root.addWidget(warn)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        from .workspace_layout import configure_splitter_accessibility

        root.addWidget(splitter, 1)

        # ── Left: clip list ──────────────────────────────────────────────
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(5)

        tb = QHBoxLayout()
        self._btn_add_video = QPushButton("🎞  Add Clip")
        self._btn_add_video.setAccessibleName("Add video clip")
        self._btn_add_video.setEnabled(self._video_io_available)
        self._btn_add_video.setToolTip("Add a video clip to the timeline. Requires ffmpeg, imageio, and imageio-ffmpeg.")
        self._btn_add_video.clicked.connect(self._add_video)
        tb.addWidget(self._btn_add_video)

        self._btn_add_img = QPushButton("🖼  Add Images & GIFs")
        self._btn_add_img.setAccessibleName("Add images and GIFs")
        self._btn_add_img.setToolTip("Add still images, animated GIFs, or other supported image files.")
        self._btn_add_img.clicked.connect(self._add_images)
        tb.addWidget(self._btn_add_img)

        self._btn_remove = QPushButton("🗑  Remove Clip")
        self._btn_remove.setAccessibleName("Remove selected clip")
        self._btn_remove.setToolTip("Remove the selected clip. Shortcut: Delete")
        self._btn_remove.clicked.connect(lambda _checked: self._remove_selected())
        tb.addWidget(self._btn_remove)

        self._btn_split = QPushButton("✂  Split Clip")
        self._btn_split.setAccessibleName("Split clip at playhead")
        self._btn_split.setToolTip(
            "Split the clip under the current playhead so you can insert media between the two parts. Shortcut: Ctrl+E"
        )
        self._btn_split.clicked.connect(lambda _checked: self._split_clip_at_playhead())
        tb.addWidget(self._btn_split)
        self._btn_visual_browse = QPushButton("Visual Browse…")
        self._btn_visual_browse.setAccessibleName("Browse video media visually")
        self._btn_visual_browse.setToolTip(
            "Preview and select supported videos and images for the timeline."
        )
        self._btn_visual_browse.clicked.connect(self._open_visual_browser)
        self._btn_extract_frame = QPushButton("Extract Frame…")
        self._btn_extract_frame.setAccessibleName("Extract current Video Builder frame")
        self._btn_extract_frame.setToolTip("Save the playhead frame as a PNG without changing the source.")
        self._btn_extract_frame.clicked.connect(self._extract_current_frame)
        self._btn_extract_sequence = QPushButton("Extract Clip Frames…")
        self._btn_extract_sequence.setAccessibleName("Extract selected clip image sequence")
        self._btn_extract_sequence.setToolTip(
            "Save source frames within the selected clip's trim range as numbered PNG files."
        )
        self._btn_extract_sequence.clicked.connect(self._extract_selected_sequence)
        left_layout.addLayout(tb)
        browse_row = QHBoxLayout()
        browse_row.addWidget(self._btn_visual_browse)
        browse_row.addStretch(1)
        left_layout.addLayout(browse_row)
        extract_row = QHBoxLayout()
        extract_row.addWidget(self._btn_extract_frame)
        extract_row.addWidget(self._btn_extract_sequence)
        left_layout.addLayout(extract_row)
        history_row = QHBoxLayout()
        self._btn_undo = QPushButton("Undo")
        self._btn_redo = QPushButton("Redo")
        self._btn_clear = QPushButton("Clear Timeline")
        self._btn_undo.setAccessibleName("Undo last Video Builder edit")
        self._btn_redo.setAccessibleName("Redo last Video Builder edit")
        self._btn_clear.setAccessibleName("Clear Video Builder timeline")
        for button, slot in ((self._btn_undo, self._undo), (self._btn_redo, self._redo),
                             (self._btn_clear, self._clear_all)):
            button.clicked.connect(lambda _checked, action=slot: action())
            history_row.addWidget(button)
        left_layout.addLayout(history_row)

        insert_row = QHBoxLayout()
        insert_row.addWidget(QLabel("Insert clips:"))
        self._insert_mode_combo = QComboBox()
        self._insert_mode_combo.addItem("After selected clip", userData="after")
        self._insert_mode_combo.addItem("Before selected clip", userData="before")
        self._insert_mode_combo.addItem("At end of timeline", userData="end")
        self._insert_mode_combo.setToolTip(
            "Controls where newly added media is inserted when using the Add buttons.\n"
            "Dropping files onto the timeline still inserts exactly at the drop position."
        )
        insert_row.addWidget(self._insert_mode_combo, 1)
        left_layout.addLayout(insert_row)

        self._import_status_lbl = QLabel("")
        self._import_status_lbl.setWordWrap(True)
        self._import_status_lbl.setProperty("statusTone", "neutral")
        self._import_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._import_status_lbl.hide()
        left_layout.addWidget(self._import_status_lbl)
        self._import_detail_box = QPlainTextEdit()
        self._import_detail_box.setAccessibleName("Video import diagnostics")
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
        self._import_copy_btn.setToolTip("Copy the current import summary and diagnostics to the clipboard.")
        self._import_copy_btn.clicked.connect(self._copy_import_details)
        self._import_copy_btn.setVisible(False)
        import_detail_actions.addWidget(self._import_copy_btn)
        left_layout.addLayout(import_detail_actions)
        self._next_step_lbl = QLabel("Next step: add clips to start a timeline, then preview, trim, or export.")
        self._next_step_lbl.setWordWrap(True)
        self._next_step_lbl.setProperty("statusTone", "neutral")
        self._next_step_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_step_lbl.clear()
        self._next_step_lbl.hide()
        left_layout.addWidget(self._next_step_lbl)

        self._timeline_summary_lbl = QLabel("Timeline: 0 clips  •  0.00 s  •  0 frames")
        self._timeline_summary_lbl.setWordWrap(True)
        self._timeline_summary_lbl.setProperty("toolGuidance", True)
        self._timeline_summary_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        timeline_summary_row = QHBoxLayout()
        timeline_summary_row.addWidget(self._timeline_summary_lbl, 1)
        self._btn_move_clip_up = QPushButton("↑")
        self._btn_move_clip_up.setEnabled(False)
        self._btn_move_clip_up.setAccessibleName("Move selected clip earlier")
        self._btn_move_clip_up.setToolTip("Move the selected clip one position earlier.")
        self._btn_move_clip_up.clicked.connect(lambda: self._move_selected_clip(-1))
        timeline_summary_row.addWidget(self._btn_move_clip_up)
        self._btn_move_clip_down = QPushButton("↓")
        self._btn_move_clip_down.setEnabled(False)
        self._btn_move_clip_down.setAccessibleName("Move selected clip later")
        self._btn_move_clip_down.setToolTip("Move the selected clip one position later.")
        self._btn_move_clip_down.clicked.connect(lambda: self._move_selected_clip(1))
        timeline_summary_row.addWidget(self._btn_move_clip_down)
        left_layout.addLayout(timeline_summary_row)
        self._clip_order_hint = QLabel(
            "Drag clips to reorder, or select one and use ↑ / ↓."
        )
        self._clip_order_hint.setWordWrap(True)
        self._clip_order_hint.setProperty("toolGuidance", True)
        self._clip_order_hint.setAccessibleName("Clip reorder instructions")
        left_layout.addWidget(self._clip_order_hint)

        self._clip_list = _ClipListWidget()
        self._clip_list.setMinimumHeight(90)
        self._clip_list.files_dropped.connect(self._start_dropped_import)
        self._clip_list.order_changed.connect(self._sync_clips_from_list)
        self._clip_list.currentRowChanged.connect(self._on_clip_selected)
        left_layout.addWidget(self._clip_list, 1)

        # Trim sliders
        grp_trim = QGroupBox("Trim Selected Clip")
        trim_vl = QVBoxLayout(grp_trim)
        trim_vl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        trim_vl.setSpacing(5)

        # Start trim
        start_row = QHBoxLayout()
        start_label = QLabel("In:")
        start_row.addWidget(start_label)
        self._trim_start_slider = _make_hslider(0, 0, 0)
        self._trim_start_slider.setToolTip("Drag to set the clip's start (in) point.")
        self._trim_start_slider.valueChanged.connect(self._on_trim_start_changed)
        start_row.addWidget(self._trim_start_slider, 1)
        self._trim_start_lbl = QLabel("0")
        self._trim_start_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._trim_start_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        start_row.addWidget(self._trim_start_lbl)
        self._trim_start_spin = QSpinBox()
        self._trim_start_spin.setRange(0, 0)
        self._trim_start_spin.setKeyboardTracking(False)
        self._trim_start_spin.setToolTip("Inclusive trim start: source frame index, starting at 0.")
        self._trim_start_spin.valueChanged.connect(self._trim_start_slider.setValue)
        start_label.setBuddy(self._trim_start_spin)
        start_row.addWidget(self._trim_start_spin)
        self._trim_start_seconds = self._make_seconds_entry(
            "Inclusive trim start timestamp in source seconds (source FPS).")
        self._trim_start_seconds.valueChanged.connect(
            lambda value: self._on_trim_seconds_changed(value, start=True))
        start_row.addWidget(self._trim_start_seconds)
        trim_vl.addLayout(start_row)

        # End trim
        end_row = QHBoxLayout()
        end_label = QLabel("Out:")
        end_row.addWidget(end_label)
        self._trim_end_slider = _make_hslider(0, 0, 0)
        self._trim_end_slider.setToolTip("Drag to set the clip's end (out) point.")
        self._trim_end_slider.valueChanged.connect(self._on_trim_end_changed)
        end_row.addWidget(self._trim_end_slider, 1)
        self._trim_end_lbl = QLabel("0")
        self._trim_end_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._trim_end_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        end_row.addWidget(self._trim_end_lbl)
        self._trim_end_spin = QSpinBox()
        self._trim_end_spin.setRange(0, 0)
        self._trim_end_spin.setKeyboardTracking(False)
        self._trim_end_spin.setToolTip("Inclusive trim end: source frame index, starting at 0.")
        self._trim_end_spin.valueChanged.connect(self._trim_end_slider.setValue)
        end_label.setBuddy(self._trim_end_spin)
        end_row.addWidget(self._trim_end_spin)
        self._trim_end_seconds = self._make_seconds_entry(
            "Inclusive trim end frame timestamp in source seconds (source FPS), "
            "not the exclusive clip duration.")
        self._trim_end_seconds.valueChanged.connect(
            lambda value: self._on_trim_seconds_changed(value, start=False))
        end_row.addWidget(self._trim_end_seconds)
        trim_vl.addLayout(end_row)
        self._trim_start_timecode = ClockTimecodeEdit(
            "Inclusive trim start at source FPS")
        self._trim_start_timecode.secondsCommitted.connect(
            lambda value: self._on_trim_seconds_changed(value, start=True))
        self._trim_start_timecode.framesCommitted.connect(
            lambda value: self._on_timecode_frame_committed(value, "trim_start"))
        start_clock_row = QHBoxLayout()
        start_clock_label = QLabel("In timecode:")
        start_clock_label.setWordWrap(True)
        start_clock_label.setBuddy(self._trim_start_timecode)
        start_clock_row.addWidget(start_clock_label)
        start_clock_row.addWidget(self._trim_start_timecode, 1)
        trim_vl.addLayout(start_clock_row)
        self._trim_end_timecode = ClockTimecodeEdit(
            "Inclusive trim end frame timestamp at source FPS, not duration")
        self._trim_end_timecode.secondsCommitted.connect(
            lambda value: self._on_trim_seconds_changed(value, start=False))
        self._trim_end_timecode.framesCommitted.connect(
            lambda value: self._on_timecode_frame_committed(value, "trim_end"))
        end_clock_row = QHBoxLayout()
        end_clock_label = QLabel("Out timecode:")
        end_clock_label.setWordWrap(True)
        end_clock_label.setBuddy(self._trim_end_timecode)
        end_clock_row.addWidget(end_clock_label)
        end_clock_row.addWidget(self._trim_end_timecode, 1)
        trim_vl.addLayout(end_clock_row)
        trim_units = QLabel(
            "In / Out: 0-based source frames, seconds or timecode at source FPS. "
            "Clock: HH:MM:SS.mmm. SMPTE: HH:MM:SS:FF; drop-frame: HH:MM:SS;FF "
            "(29.97/59.94 only). Right-click, Shift+F10 or Menu on timecode to change its display. "
            "Out is the included last frame's timestamp, not duration.")
        trim_units.setWordWrap(True)
        trim_vl.addWidget(trim_units)

        self._clip_info_lbl = QLabel("")
        self._clip_info_lbl.setProperty("toolGuidance", True)
        self._clip_info_lbl.setWordWrap(True)
        trim_vl.addWidget(self._clip_info_lbl)
        left_layout.addWidget(grp_trim)

        grp_stream = QGroupBox("Selected Stream")
        stream_vl = QVBoxLayout(grp_stream)
        stream_vl.setSpacing(5)
        self._stream_summary_lbl = QLabel("Select a loaded video clip to inspect its available video/audio streams.")
        self._stream_summary_lbl.setWordWrap(True)
        self._stream_summary_lbl.setProperty("toolGuidance", True)
        stream_vl.addWidget(self._stream_summary_lbl)
        stream_row = QVBoxLayout()
        video_stream_row = QHBoxLayout()
        video_stream_row.addWidget(QLabel("Video stream:"))
        self._stream_picker_combo = QComboBox()
        self._stream_picker_combo.setAccessibleName("Video stream selection")
        self._stream_picker_combo.setAccessibleDescription(
            "Choose the detected video stream for the selected clip. Reload Streams applies the choice."
        )
        self._stream_picker_combo.setToolTip(
            "Choose which detected video stream to reload for the selected clip.\n"
            "Auto keeps the probe-preferred stream; explicit picks force a remux/transcode path when needed."
        )
        self._stream_picker_combo.currentIndexChanged.connect(self._on_stream_picker_changed)
        video_stream_row.addWidget(self._stream_picker_combo, 1)
        stream_row.addLayout(video_stream_row)
        audio_stream_row = QHBoxLayout()
        audio_stream_row.addWidget(QLabel("Audio stream:"))
        self._audio_stream_picker_combo = QComboBox()
        self._audio_stream_picker_combo.setAccessibleName("Audio stream selection")
        self._audio_stream_picker_combo.setAccessibleDescription(
            "Choose the detected audio stream to use for MP4 export when available."
        )
        self._audio_stream_picker_combo.setToolTip(
            "Choose which detected audio stream should stay attached to the selected clip.\n"
            "Auto keeps the probe-preferred audio stream; explicit picks are preserved through reload/export when possible."
        )
        self._audio_stream_picker_combo.currentIndexChanged.connect(self._on_stream_picker_changed)
        audio_stream_row.addWidget(self._audio_stream_picker_combo, 1)
        stream_row.addLayout(audio_stream_row)
        stream_vl.addLayout(stream_row)
        self._btn_apply_stream = QPushButton("Reload Streams")
        self._btn_apply_stream.setAccessibleName("Reload selected clip streams")
        self._btn_apply_stream.setAccessibleDescription(
            "Reload the selected clip using the chosen video and audio streams."
        )
        self._btn_apply_stream.setToolTip(
            "Reload the selected clip from the chosen video/audio stream combination while preserving trim and timing settings when possible."
        )
        self._btn_apply_stream.clicked.connect(self._apply_selected_stream_choice)
        stream_vl.addWidget(self._btn_apply_stream)
        self._stream_hint_lbl = QLabel("Use Auto to keep the probe-preferred video/audio streams, or choose explicit streams to preserve a manual override.")
        self._stream_hint_lbl.setWordWrap(True)
        self._stream_hint_lbl.setProperty("toolGuidance", True)
        stream_vl.addWidget(self._stream_hint_lbl)
        left_layout.addWidget(grp_stream)
        self._stream_group = grp_stream

        grp_timing = QGroupBox("Selected Clip Timing")
        timing_vl = QVBoxLayout(grp_timing)
        timing_vl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        timing_vl.setSpacing(5)

        clip_speed_row = QHBoxLayout()
        clip_speed_row.addWidget(QLabel("Clip speed:"))
        self._clip_speed_slider = _make_hslider(10, 400, 100)
        self._clip_speed_slider.setToolTip(
            "Adjust playback speed for the selected video or animated GIF clip.\n"
            "100% = original speed, lower = slower, higher = faster."
        )
        self._clip_speed_slider.valueChanged.connect(self._on_clip_speed_changed)
        clip_speed_row.addWidget(self._clip_speed_slider, 1)
        self._clip_speed_lbl = QLabel("1.00×")
        self._clip_speed_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._clip_speed_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        clip_speed_row.addWidget(self._clip_speed_lbl)
        timing_vl.addLayout(clip_speed_row)

        still_row = QHBoxLayout()
        self._still_duration_label = QLabel("Still duration (frames):")
        self._still_duration_spin = QSpinBox()
        self._still_duration_label.setBuddy(self._still_duration_spin)
        self._still_duration_spin.setRange(1, 3600)
        self._still_duration_spin.setValue(25)
        self._still_duration_spin.setToolTip(
            "How many timeline frames a still image should stay on screen.\n"
            "At 25 FPS, 25 frames = about 1 second."
        )
        self._still_duration_spin.valueChanged.connect(self._on_still_duration_changed)
        still_row.addWidget(self._still_duration_label)
        still_row.addWidget(self._still_duration_spin)
        self._still_duration_lbl = QLabel("1.00 s")
        self._still_duration_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        still_row.addWidget(self._still_duration_lbl, 1)
        timing_vl.addLayout(still_row)

        self._timing_hint_lbl = QLabel("")
        self._timing_hint_lbl.setWordWrap(True)
        self._timing_hint_lbl.setProperty("toolGuidance", True)
        timing_vl.addWidget(self._timing_hint_lbl)
        left_layout.addWidget(grp_timing)

        splitter.addWidget(left)

        # ── Centre: preview ──────────────────────────────────────────────
        centre = QWidget()
        centre_layout = QVBoxLayout(centre)
        centre_layout.setContentsMargins(0, 0, 0, 0)
        centre_layout.setSpacing(5)

        grp_preview = QGroupBox("Preview")
        pv_layout = QVBoxLayout(grp_preview)
        pv_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        pv_layout.setSpacing(5)

        self._preview_lbl = QLabel()
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setMinimumSize(100, 60)
        self._preview_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._preview_lbl.setWordWrap(True)
        self._preview_pixmap = None
        self._preview_lbl.installEventFilter(self)
        self._preview_lbl.setFrameShape(QFrame.Shape.StyledPanel)
        self._preview_lbl.setText("Add clips to preview and export.")
        pv_layout.addWidget(self._preview_lbl, 1)

        # Scrubber
        self._scrubber = _make_hslider(0, 0, 0)
        self._scrubber.setToolTip("Drag to scrub through the timeline.")
        self._scrubber.valueChanged.connect(self._on_scrub)
        scrub_row = QHBoxLayout()
        scrub_label = QLabel("Output frame (0-based):")
        scrub_label.setWordWrap(True)
        scrub_row.addWidget(scrub_label)
        scrub_row.addWidget(self._scrubber, 1)
        self._playhead_spin = QSpinBox()
        self._playhead_spin.setRange(0, 0)
        self._playhead_spin.setKeyboardTracking(False)
        self._playhead_spin.setToolTip(
            "Rendered output frame index, starting at 0; includes clip speed and still-image holds.")
        self._playhead_spin.valueChanged.connect(self._scrubber.setValue)
        scrub_label.setBuddy(self._playhead_spin)
        scrub_row.addWidget(self._playhead_spin)
        self._playhead_seconds = self._make_seconds_entry(
            "Rendered timeline timestamp in seconds at output FPS, after trims, "
            "speed changes and splits.")
        self._playhead_seconds.valueChanged.connect(self._on_playhead_seconds_changed)
        scrub_row.addWidget(self._playhead_seconds)
        pv_layout.addLayout(scrub_row)
        self._playhead_timecode = ClockTimecodeEdit(
            "Rendered timeline seek at output FPS, after trims, speed changes and splits")
        self._playhead_timecode.secondsCommitted.connect(self._on_playhead_seconds_changed)
        self._playhead_timecode.framesCommitted.connect(
            lambda value: self._on_timecode_frame_committed(value, "playhead"))
        seek_clock_row = QHBoxLayout()
        seek_clock_label = QLabel("Seek timecode:")
        seek_clock_label.setWordWrap(True)
        seek_clock_label.setBuddy(self._playhead_timecode)
        seek_clock_row.addWidget(seek_clock_label)
        seek_clock_row.addWidget(self._playhead_timecode, 1)
        pv_layout.addLayout(seek_clock_row)

        # Transport
        ctrl = QHBoxLayout()
        self._btn_rewind = QPushButton("⏮")
        self._btn_rewind.setMinimumWidth(36)
        self._btn_rewind.setAccessibleName("Rewind video preview")
        self._btn_rewind.setToolTip("Rewind to beginning")
        self._btn_rewind.clicked.connect(self._rewind)
        ctrl.addWidget(self._btn_rewind)

        self._btn_play = QPushButton("▶  Play")
        self._btn_play.setAccessibleName("Play or pause video preview")
        self._btn_play.setCheckable(True)
        self._btn_play.setToolTip("Play / Pause.  Space bar also works.")
        self._btn_play.toggled.connect(self._on_play_toggled)
        ctrl.addWidget(self._btn_play)

        self._pos_lbl = QLabel("0 / 0")
        self._pos_lbl.setObjectName("subheader")
        self._pos_lbl.setToolTip("Current frame / total frames (1-based display count).")
        ctrl.addWidget(self._pos_lbl)
        ctrl.addStretch()
        pv_layout.addLayout(ctrl)

        audio_row = QHBoxLayout()
        self._preview_audio_check = QCheckBox("Preview audio")
        self._preview_audio_check.setToolTip(
            "Opt in to source audio while playing. Independent of MP4 export audio. "
            "Unverified multi-track sources stay silent; select a stream and reload first.")
        self._preview_mute_check = QCheckBox("Mute")
        self._preview_mute_check.setAccessibleName("Mute preview audio")
        self._preview_volume_slider = _make_hslider(0, 100, 70)
        self._preview_volume_slider.setAccessibleName("Preview audio volume")
        self._preview_volume_slider.setToolTip("Preview volume only; does not change export volume.")
        self._preview_volume_lbl = QLabel("70%")
        self._preview_volume_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._preview_volume_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        audio_row.addWidget(self._preview_audio_check)
        audio_row.addWidget(self._preview_mute_check)
        audio_row.addStretch()
        pv_layout.addLayout(audio_row)
        preview_volume_row = QHBoxLayout()
        preview_volume_row.addWidget(self._preview_volume_slider, 1)
        preview_volume_row.addWidget(self._preview_volume_lbl)
        pv_layout.addLayout(preview_volume_row)
        self._preview_audio_status = QLabel("Preview audio off (export audio unchanged).")
        self._preview_audio_status.setWordWrap(True)
        pv_layout.addWidget(self._preview_audio_status)
        self._preview_audio_check.toggled.connect(self._configure_preview_audio)
        self._preview_mute_check.toggled.connect(self._configure_preview_audio)
        self._preview_volume_slider.valueChanged.connect(self._configure_preview_audio)

        # FPS row
        fps_row = QHBoxLayout()
        fps_row.addWidget(QLabel("Preview FPS:"))
        self._fps_slider = _make_hslider(1, 60, 25)
        self._fps_slider.setToolTip("Playback speed for preview and export.")
        self._fps_val_lbl = QLabel("25 fps")
        self._fps_val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._fps_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._fps_slider.valueChanged.connect(self._on_preview_fps_changed)
        fps_row.addWidget(self._fps_slider, 1)
        fps_row.addWidget(self._fps_val_lbl)
        pv_layout.addLayout(fps_row)

        centre_layout.addWidget(grp_preview, 1)
        splitter.addWidget(centre)

        # ── Right: adjustments + export ──────────────────────────────────
        right_inner = QWidget()
        right_layout = QVBoxLayout(right_inner)
        right_layout.setContentsMargins(2, 0, 2, 0)
        right_layout.setSpacing(5)
        self._right_layout = right_layout

        for group in (grp_trim, grp_timing, grp_stream):
            right_layout.addWidget(group)

        grp_adj = QGroupBox("Visual Adjustments")
        adj_vl = QVBoxLayout(grp_adj)
        adj_vl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        adj_vl.setSpacing(6)

        def _adj_row(label: str, lo: int, hi: int, val: int,
                     fmt_fn=None, tooltip: str = "") -> QSlider:
            """Add a labelled slider row; return the slider."""
            row = QHBoxLayout()
            lbl = QLabel(label)
            lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
            row.addWidget(lbl)
            slider = _make_hslider(lo, hi, val)
            lbl.setBuddy(slider)
            slider.setAccessibleName(f"Video {label.rstrip(':')}")
            slider.setAccessibleDescription(tooltip)
            if tooltip:
                slider.setToolTip(tooltip)
            row.addWidget(slider, 1)
            val_lbl = QLabel()
            val_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if fmt_fn is None:
                fmt_fn = str
            val_lbl.setText(fmt_fn(val))
            slider.valueChanged.connect(lambda v, fn=fmt_fn, lb=val_lbl: lb.setText(fn(v)))
            slider.valueChanged.connect(self._refresh_preview_adjustments)
            row.addWidget(val_lbl)
            adj_vl.addLayout(row)
            return slider

        # Float sliders use ×100 integer range, divide by 100.0 when reading
        def _f(v: int) -> str:  # format 100-scale int as 2-dp float
            return f"{v / 100:.2f}"

        self._brightness_slider = _adj_row(
            "Brightness:", 10, 400, _ADJUSTMENT_DEFAULT_VALUES["brightness"], _f,
            "1.00 = original  •  >1 = brighter  •  <1 = darker"
        )
        self._contrast_slider = _adj_row(
            "Contrast:", 10, 400, _ADJUSTMENT_DEFAULT_VALUES["contrast"], _f,
            "1.00 = original  •  >1 = more contrast"
        )
        self._saturation_slider = _adj_row(
            "Saturation:", 0, 400, _ADJUSTMENT_DEFAULT_VALUES["saturation"], _f,
            "1.00 = original  •  0.00 = greyscale  •  >1 = vivid"
        )
        self._sharpness_slider = _adj_row(
            "Sharpness:", 0, 400, _ADJUSTMENT_DEFAULT_VALUES["sharpness"], _f,
            "1.00 = original  •  >1 = sharper  •  <1 = softer"
        )
        self._black_slider = _adj_row(
            "Black point:", 0, 254, _ADJUSTMENT_DEFAULT_VALUES["black_point"],
            tooltip="Input level mapped to black — lifts shadows"
        )
        self._white_slider = _adj_row(
            "White point:", 1, 255, _ADJUSTMENT_DEFAULT_VALUES["white_point"],
            tooltip="Input level mapped to white — pulls down highlights"
        )

        self._btn_reset_adjustments = QPushButton("↺  Reset All")
        self._btn_reset_adjustments.setAccessibleName("Reset all video adjustments")
        self._btn_reset_adjustments.setAccessibleDescription(
            "Restore all visual adjustment sliders to their defaults."
        )
        self._btn_reset_adjustments.setToolTip(
            "Restore all visual adjustment sliders to their defaults."
        )
        self._btn_reset_adjustments.clicked.connect(self._reset_adjustments)
        adj_vl.addWidget(self._btn_reset_adjustments)

        right_layout.addWidget(grp_adj)

        grp_filter = QGroupBox("Visual Filter")
        fl_layout = QHBoxLayout(grp_filter)
        fl_layout.addWidget(QLabel("Filter:"))
        self._filter_combo = QComboBox()
        _FILTERS = [
            ("None", "none"), ("Greyscale", "greyscale"), ("Sepia", "sepia"),
            ("Invert", "invert"), ("Sharpen", "sharpen"), ("Blur", "blur"),
            ("Edge Enhance", "edge_enhance"), ("Emboss", "emboss"),
            ("Vignette", "vignette"),
        ]
        for label, key in _FILTERS:
            self._filter_combo.addItem(label, userData=key)
        self._filter_combo.currentIndexChanged.connect(self._refresh_preview_adjustments)
        fl_layout.addWidget(self._filter_combo, 1)
        right_layout.addWidget(grp_filter)

        grp_transform = QGroupBox("Frame Transform")
        transform_layout = QVBoxLayout(grp_transform)
        crop_row = QHBoxLayout()
        crop_row.addWidget(QLabel("Center crop:"))
        self._crop_mode_combo = QComboBox()
        for label, key in (("None", "none"), ("Square (1:1)", "square"),
                           ("4:3", "4:3"), ("16:9", "16:9")):
            self._crop_mode_combo.addItem(label, userData=key)
        crop_row.addWidget(self._crop_mode_combo, 1)
        transform_layout.addLayout(crop_row)
        rotation_row = QHBoxLayout()
        rotation_row.addWidget(QLabel("Rotate:"))
        self._rotation_combo = QComboBox()
        for angle in (0, 90, 180, 270):
            self._rotation_combo.addItem(f"{angle}°", userData=str(angle))
        rotation_row.addWidget(self._rotation_combo, 1)
        transform_layout.addLayout(rotation_row)
        flip_row = QHBoxLayout()
        self._flip_horizontal_check = QCheckBox("Flip horizontal")
        self._flip_vertical_check = QCheckBox("Flip vertical")
        flip_row.addWidget(self._flip_horizontal_check)
        flip_row.addWidget(self._flip_vertical_check)
        transform_layout.addLayout(flip_row)
        self._crop_mode_combo.setToolTip(
            "Crop symmetrically around the center after rotation; source media is unchanged."
        )
        self._rotation_combo.setToolTip("Rotate rendered frames clockwise; source media is unchanged.")
        self._flip_horizontal_check.setToolTip("Mirror rendered frames left to right.")
        self._flip_vertical_check.setToolTip("Mirror rendered frames top to bottom.")
        for control in (
            self._crop_mode_combo, self._rotation_combo,
            self._flip_horizontal_check, self._flip_vertical_check,
        ):
            if isinstance(control, QComboBox):
                control.currentIndexChanged.connect(self._on_video_transform_changed)
            else:
                control.toggled.connect(self._on_video_transform_changed)
        right_layout.addWidget(grp_transform)

        grp_export = QGroupBox("Export")
        ex_vl = QVBoxLayout(grp_export)
        ex_vl.setSpacing(6)
        ex_vl.setContentsMargins(0, 0, 0, 0)

        preset_row = QHBoxLayout()
        preset_label = QLabel("Preset:")
        self._export_preset_combo = QComboBox()
        self._export_preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._export_preset_combo.setMinimumContentsLength(8)
        preset_label.setBuddy(self._export_preset_combo)
        preset_row.addWidget(preset_label)
        preset_row.addWidget(self._export_preset_combo, 1)
        self._btn_apply_export_preset = QPushButton("Apply")
        self._btn_delete_export_preset = QPushButton("Delete")
        self._btn_apply_export_preset.clicked.connect(self._apply_export_preset)
        self._btn_delete_export_preset.clicked.connect(self._delete_export_preset)
        preset_row.addWidget(self._btn_apply_export_preset)
        preset_row.addWidget(self._btn_delete_export_preset)
        ex_vl.addLayout(preset_row)
        preset_save_row = QHBoxLayout()
        self._export_preset_name = QLineEdit()
        self._export_preset_name.setMaxLength(80)
        self._export_preset_name.setPlaceholderText("New preset name")
        self._btn_save_export_preset = QPushButton("Save new")
        self._btn_save_export_preset.clicked.connect(self._save_export_preset)
        for button in (self._btn_apply_export_preset, self._btn_delete_export_preset,
                       self._btn_save_export_preset):
            button.setAutoDefault(False)
        self._export_preset_combo.setToolTip("Select a saved export preset, then choose Apply.")
        self._btn_apply_export_preset.setToolTip(
            "Apply format, FPS, audio, crop and frame transform preferences without changing clip edits."
        )
        self._btn_delete_export_preset.setToolTip("Delete only the selected export preset.")
        self._btn_save_export_preset.setToolTip(
            "Save current export preferences under a new name. Existing presets are not overwritten."
        )
        preset_save_row.addWidget(self._export_preset_name, 1)
        preset_save_row.addWidget(self._btn_save_export_preset)
        ex_vl.addLayout(preset_save_row)
        self._export_preset_status = QLabel(
            "Saves format, FPS, audio and transforms; canvas auto-fits."
        )
        self._export_preset_status.setWordWrap(True)
        self._export_preset_status.setProperty("toolGuidance", True)
        ex_vl.addWidget(self._export_preset_status)

        fmt_row = QHBoxLayout()
        self._export_fmt_label = QLabel("Format:")
        fmt_row.addWidget(self._export_fmt_label)
        self._export_fmt_combo = QComboBox()
        self._export_fmt_combo.addItem("Animated GIF (.gif)", userData="gif")
        if self._mp4_export_available:
            self._export_fmt_combo.addItem("MP4 Video (.mp4)", userData="mp4")
        if self._animated_export_available:
            self._export_fmt_combo.addItem("Animated WebP (.webp)", userData="webp")
            self._export_fmt_combo.addItem("Animated PNG (.apng)", userData="apng")
        self._export_fmt_combo.currentIndexChanged.connect(self._update_export_summary)
        fmt_row.addWidget(self._export_fmt_combo, 1)
        ex_vl.addLayout(fmt_row)
        self._fmt_row = fmt_row

        self._export_size_lbl = QLabel("Canvas: auto once clips are added")
        self._export_size_lbl.setWordWrap(True)
        self._export_size_lbl.setProperty("toolGuidance", True)
        ex_vl.addWidget(self._export_size_lbl)

        self._export_pad_lbl = QLabel(
            "Mixed-size clips are resized to fit and centred automatically."
        )
        self._export_pad_lbl.setWordWrap(True)
        self._export_pad_lbl.setProperty("toolGuidance", True)
        ex_vl.addWidget(self._export_pad_lbl)

        self._audio_group = QGroupBox("MP4 Audio")
        audio_vl = QVBoxLayout(self._audio_group)
        audio_vl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        audio_vl.setSpacing(5)

        self._audio_scope_lbl = QLabel(
            "These controls only affect exported MP4 audio. Preview playback stays silent."
        )
        self._audio_scope_lbl.setWordWrap(True)
        self._audio_scope_lbl.setProperty("toolGuidance", True)
        audio_vl.addWidget(self._audio_scope_lbl)

        self._audio_enable_check = QCheckBox("Keep source audio")
        self._audio_enable_check.setChecked(True)
        self._audio_enable_check.setToolTip(
            "When enabled, MP4 export keeps audio from source video clips where available.\n"
            "Still-image and GIF sections stay silent."
        )
        self._audio_enable_check.toggled.connect(self._update_audio_controls)
        audio_vl.addWidget(self._audio_enable_check)

        self._audio_mute_check = QCheckBox("Mute exported audio")
        self._audio_mute_check.setToolTip("Disable audio in the exported MP4 without changing the picture.")
        self._audio_mute_check.toggled.connect(self._update_audio_controls)
        audio_vl.addWidget(self._audio_mute_check)

        audio_volume_row = QHBoxLayout()
        audio_volume_row.addWidget(QLabel("Volume:"))
        self._audio_volume_slider = _make_hslider(0, 200, 100)
        self._audio_volume_slider.setToolTip(
            "Adjust MP4 audio loudness.\n100% = original volume, 0% = silent, 200% = twice as loud."
        )
        self._audio_volume_slider.valueChanged.connect(
            lambda v: self._audio_volume_lbl.setText(f"{v}%")
        )
        self._audio_volume_slider.valueChanged.connect(lambda _v: self._update_audio_controls())
        audio_volume_row.addWidget(self._audio_volume_slider, 1)
        self._audio_volume_lbl = QLabel("100%")
        self._audio_volume_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self._audio_volume_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        audio_volume_row.addWidget(self._audio_volume_lbl)
        audio_vl.addLayout(audio_volume_row)

        self._audio_hint_lbl = QLabel("")
        self._audio_hint_lbl.setWordWrap(True)
        self._audio_hint_lbl.setProperty("toolGuidance", True)
        audio_vl.addWidget(self._audio_hint_lbl)

        ex_vl.addWidget(self._audio_group)

        self._btn_export = QPushButton("💾  Export…")
        self._btn_export.setAccessibleName("Export Video Builder timeline")
        self._btn_export.setToolTip("Render and export the current timeline. Shortcut: Ctrl+S")
        self._btn_export.setMinimumHeight(34)
        self._btn_export.clicked.connect(self._export)
        ex_vl.addWidget(self._btn_export)

        right_layout.addWidget(grp_export)
        right_layout.addStretch()

        self._section_buttons = []
        for group, name in ((grp_stream, "Streams"), (grp_adj, "Adjustments"),
                            (grp_filter, "Filter"), (grp_transform, "Transform"),
                            (grp_export, "Export")):
            toggle = QToolButton()
            toggle.setText(name)
            toggle.setAccessibleName(f"Toggle {name.lower()} controls")
            toggle.setCheckable(True)
            toggle.setChecked(True)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            toggle.setArrowType(Qt.ArrowType.DownArrow)
            toggle.toggled.connect(group.setVisible)
            toggle.toggled.connect(
                lambda expanded, button=toggle: button.setArrowType(
                    Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow))
            right_layout.insertWidget(right_layout.indexOf(group), toggle)
            self._section_buttons.append(toggle)

        splitter.addWidget(right_inner)
        configure_splitter_accessibility(splitter)
        splitter.setSizes([240, 420, 260])
        self._responsive_rows = [
            tb, extract_row, history_row, insert_row, import_detail_actions, start_row, end_row,
            video_stream_row, audio_stream_row, clip_speed_row, still_row,
            scrub_row, ctrl, audio_row, preview_volume_row, fps_row, fl_layout,
            preset_row, preset_save_row, fmt_row, audio_volume_row,
            crop_row, rotation_row, flip_row,
        ]
        self._responsive_rows.extend(
            adj_vl.itemAt(i).layout() for i in range(adj_vl.count())
            if adj_vl.itemAt(i).layout() is not None
        )
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._reflow_controls)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._reveal_focused_control)
        self._content_scroll = self.findChild(QScrollArea, "dialogContentScroll")
        self._content_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._export_content.setMinimumWidth(0)
        if self._export_content.layout() is not None:
            self._export_content.layout().setSizeConstraint(
                QLayout.SizeConstraint.SetNoConstraint
            )
        controls_content = QWidget()
        controls_layout = QVBoxLayout(controls_content)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(6)
        while root.count() > 1:
            item = root.takeAt(1)
            if item.widget() is not None:
                item.widget().setParent(controls_content)
            controls_layout.addItem(item)

        self._workspace_splitter = QSplitter(Qt.Orientation.Horizontal)
        configure_splitter_accessibility(self._workspace_splitter)
        self._workspace_splitter.addWidget(controls_content)
        picture = QGroupBox("Preview")
        picture_layout = QVBoxLayout(picture)
        picture_layout.setContentsMargins(4, 4, 4, 4)
        picture_layout.addWidget(self._preview_lbl)
        self._workspace_splitter.addWidget(picture)
        configure_splitter_accessibility(self._workspace_splitter)
        self._workspace_splitter.setSizes([760, 500])
        root.addWidget(self._workspace_splitter, 1)

        timeline_panel = QWidget()
        timeline_layout = QVBoxLayout(timeline_panel)
        timeline_layout.setContentsMargins(0, 0, 0, 0)
        timeline_layout.setSpacing(2)
        timeline_header = QHBoxLayout()
        timeline_header.addWidget(QLabel("Timeline"))
        timeline_header.addStretch()
        zoom_label = QLabel("Zoom")
        self._timeline_zoom = _make_hslider(20, 300, 80)
        self._timeline_zoom.setAccessibleName("Timeline zoom")
        self._timeline_zoom.setMaximumWidth(150)
        zoom_label.setBuddy(self._timeline_zoom)
        timeline_header.addWidget(zoom_label)
        timeline_header.addWidget(self._timeline_zoom)
        timeline_layout.addLayout(timeline_header)
        self._timeline_scroll = QScrollArea()
        self._timeline_scroll.setWidgetResizable(False)
        self._timeline_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._timeline_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._timeline = _HorizontalTimeline()
        self._timeline_scroll.setWidget(self._timeline)
        self._timeline_scroll.setFixedHeight(100)
        self._timeline_zoom.valueChanged.connect(self._timeline.set_zoom)
        self._timeline.seek_requested.connect(self._seek_timeline)
        self._timeline.reorder_requested.connect(self._move_clip_to)
        timeline_layout.addWidget(self._timeline_scroll)
        root.addWidget(timeline_panel)
        self._workspace_splitter.splitterMoved.connect(self._save_workspace_sizes)
        self._splitter.splitterMoved.connect(self._save_control_sizes)
        self._restore_workspace_sizes()
        self._content_scroll.viewport().installEventFilter(self)
        self._export_content.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._schedule_focus_reveal)
        self._layout_timer.start(0)
        for control, name in (
            (self._insert_mode_combo, "New clip insertion position"),
            (self._stream_picker_combo, "Selected clip video stream"),
            (self._audio_stream_picker_combo, "Selected clip audio stream"),
            (self._trim_start_slider, "Clip trim start (frames)"),
            (self._trim_end_slider, "Clip trim end (frames)"),
            (self._trim_start_spin, "Inclusive trim start (0-based source frame)"),
            (self._trim_end_spin, "Inclusive trim end (0-based source frame)"),
            (self._trim_start_seconds, "Inclusive trim start (source seconds)"),
            (self._trim_end_seconds, "Inclusive trim end frame timestamp (source seconds)"),
            (self._clip_speed_slider, "Selected clip speed (percent)"),
            (self._still_duration_spin, "Still image duration (frames)"),
            (self._scrubber, "Video preview frame"),
            (self._playhead_spin, "Playhead (0-based rendered output frame)"),
            (self._playhead_seconds, "Playhead (rendered output seconds)"),
            (self._fps_slider, "Timeline frame rate (frames per second)"),
            (self._filter_combo, "Video filter"),
            (self._crop_mode_combo, "Video center crop"),
            (self._rotation_combo, "Video frame rotation"),
            (self._flip_horizontal_check, "Flip video frames horizontally"),
            (self._flip_vertical_check, "Flip video frames vertically"),
            (self._export_fmt_combo, "Video export format"),
            (self._export_preset_combo, "Saved video export preset"),
            (self._export_preset_name, "New video export preset name"),
            (self._btn_apply_export_preset, "Apply video export preset"),
            (self._btn_delete_export_preset, "Delete selected video export preset"),
            (self._btn_save_export_preset, "Save new video export preset"),
            (self._audio_volume_slider, "MP4 audio volume (percent)"),
        ):
            control.setAccessibleName(name)
            control.setAccessibleDescription(control.toolTip())
        self._update_audio_controls()
        self._refresh_stream_controls()
        self._update_ui_state()
        self._export_preset_combo.currentIndexChanged.connect(self._update_export_preset_actions)
        self._reload_export_presets()
        # Reparenting the inspector must not place its trim controls after
        # transport in the keyboard traversal order.
        tab_order = (
            self._clip_list, self._trim_start_slider, self._trim_start_spin,
            self._trim_start_seconds, self._trim_end_slider, self._trim_end_spin,
            self._trim_end_seconds, self._trim_start_timecode, self._trim_end_timecode,
            self._clip_speed_slider, self._still_duration_spin, self._scrubber,
            self._playhead_spin, self._playhead_seconds, self._playhead_timecode,
            self._btn_rewind, self._btn_play, self._preview_audio_check,
            self._preview_mute_check, self._preview_volume_slider, self._fps_slider,
            self._brightness_slider, self._contrast_slider, self._saturation_slider,
            self._sharpness_slider, self._black_slider, self._white_slider,
            self._btn_reset_adjustments, self._filter_combo, self._crop_mode_combo,
            self._rotation_combo, self._flip_horizontal_check, self._flip_vertical_check,
            self._export_preset_combo,
            self._btn_apply_export_preset, self._btn_delete_export_preset,
            self._export_preset_name, self._btn_save_export_preset,
            self._export_fmt_combo, self._audio_enable_check, self._audio_mute_check,
            self._audio_volume_slider, self._btn_export,
        )
        for first, second in zip(tab_order, tab_order[1:]):
            QWidget.setTabOrder(first, second)

    def _export_preferences(self):
        return {
            "format": self._export_fmt_combo.currentData(),
            "fps": self._fps_slider.value(),
            "keep_audio": self._audio_enable_check.isChecked(),
            "mute_audio": self._audio_mute_check.isChecked(),
            "volume": self._audio_volume_slider.value(),
            "crop_mode": self._crop_mode_combo.currentData(),
            "rotation": int(self._rotation_combo.currentData() or "0"),
            "flip_horizontal": self._flip_horizontal_check.isChecked(),
            "flip_vertical": self._flip_vertical_check.isChecked(),
        }

    def _reload_export_presets(self, selected=None):
        self._export_preset_combo.clear()
        self._export_preset_combo.addItem("Select preset…", None)
        try:
            for name in sorted(self._export_presets.available()):
                self._export_preset_combo.addItem(name, name)
        except ValueError as exc:
            self._export_preset_status.setText(str(exc))
        if selected:
            self._export_preset_combo.setCurrentIndex(self._export_preset_combo.findData(selected))
        self._update_export_preset_actions()

    def _update_export_preset_actions(self):
        selected = self._export_preset_combo.currentData() is not None
        self._btn_apply_export_preset.setEnabled(selected)
        self._btn_delete_export_preset.setEnabled(selected)

    def _save_export_preset(self):
        if self._editing_busy():
            return
        try:
            name = self._export_presets.save(self._export_preset_name.text(), self._export_preferences())
        except ValueError as exc:
            self._export_preset_status.setText(str(exc))
            return
        self._export_preset_name.clear()
        self._reload_export_presets(name)
        self._export_preset_status.setText(f"Saved “{name}”.")

    def _delete_export_preset(self):
        if self._editing_busy():
            return
        name = self._export_preset_combo.currentData()
        try:
            self._export_presets.delete(name)
        except ValueError as exc:
            self._export_preset_status.setText(str(exc))
            return
        self._reload_export_presets()
        self._export_preset_status.setText(f"Deleted “{name}”.")

    def _apply_export_preset(self):
        if self._editing_busy() or self._history_depth:
            return
        name = self._export_preset_combo.currentData()
        try:
            record = self._export_presets.available().get(name)
            record = self._export_presets.validate(record)
            index = self._export_fmt_combo.findData(record["format"])
            if index < 0:
                if record["format"] == "mp4":
                    raise ValueError("This preset needs the unavailable MP4 export backend; nothing was changed.")
                raise ValueError(
                    f"This preset needs the unavailable {record['format'].upper()} export backend; nothing was changed."
                )
        except ValueError as exc:
            self._export_preset_status.setText(str(exc))
            return
        if record == self._export_preferences():
            self._export_preset_status.setText(f"“{name}” already matches the export settings.")
            return
        self._finish_history_gesture()
        before = self._capture_video_state()
        controls = (
            self._export_fmt_combo, self._fps_slider, self._audio_enable_check,
            self._audio_mute_check, self._audio_volume_slider, self._crop_mode_combo,
            self._rotation_combo, self._flip_horizontal_check, self._flip_vertical_check,
        )
        blockers = [QSignalBlocker(control) for control in controls]
        self._export_fmt_combo.setCurrentIndex(index)
        self._fps_slider.setValue(record["fps"])
        self._audio_enable_check.setChecked(record["keep_audio"])
        self._audio_mute_check.setChecked(record["mute_audio"])
        self._audio_volume_slider.setValue(record["volume"])
        self._crop_mode_combo.setCurrentIndex(self._crop_mode_combo.findData(record["crop_mode"]))
        self._rotation_combo.setCurrentIndex(
            self._rotation_combo.findData(str(record["rotation"]))
        )
        self._flip_horizontal_check.setChecked(record["flip_horizontal"])
        self._flip_vertical_check.setChecked(record["flip_vertical"])
        del blockers
        self._audio_volume_lbl.setText(f'{record["volume"]}%')
        self._on_preview_fps_changed(record["fps"])
        self._on_video_transform_changed()
        self._record_video_edit("Apply export preset", before)
        self._update_history_controls()
        self._export_preset_status.setText(
            f"Applied “{name}”. Clip edits and automatic canvas unchanged."
        )

    def _stored_splitter_sizes(self, key, count):
        try:
            sizes = json.loads(self._workspace_settings.get(key, "[]"))
            if (isinstance(sizes, list) and len(sizes) == count
                    and all(type(value) is int and 0 < value < 100000 for value in sizes)):
                return sizes
        except (TypeError, ValueError):
            pass
        return None

    @staticmethod
    def _splitter_key(prefix, splitter):
        suffix = "horizontal" if splitter.orientation() == Qt.Orientation.Horizontal else "vertical"
        return f"video_workspace_{prefix}_{suffix}"

    def _save_workspace_sizes(self, *_):
        sizes = self._workspace_splitter.sizes()
        if all(sizes):
            self._workspace_settings.set(
                self._splitter_key("preview", self._workspace_splitter), json.dumps(sizes))

    def _save_control_sizes(self, *_):
        sizes = self._splitter.sizes()
        if all(sizes):
            self._workspace_settings.set(
                self._splitter_key("controls", self._splitter), json.dumps(sizes))

    def _restore_workspace_sizes(self):
        sizes = self._stored_splitter_sizes(
            self._splitter_key("preview", self._workspace_splitter), 2)
        if sizes:
            self._workspace_splitter.setSizes(sizes)
        sizes = self._stored_splitter_sizes(self._splitter_key("controls", self._splitter), 3)
        if sizes:
            self._splitter.setSizes(sizes)

    def _seek_timeline(self, row, frame):
        if self.is_exporting():
            return
        self._clip_list.setCurrentRow(row)
        self._scrubber.setValue(frame)

    def _sync_timeline(self):
        self._timeline.set_state(self._clips, self._fps_slider.value(),
                                 self._scrubber.value(), self._clip_list.currentRow())

    def _reflow_controls(self) -> None:
        self._refresh_readout_minimum_heights()
        self._timeline._resize_track()
        self._timeline_scroll.setFixedHeight(max(
            100, self._timeline.height()
            + self._timeline_scroll.horizontalScrollBar().sizeHint().height()
            + 2 * self._timeline_scroll.frameWidth()))
        self._export_content.setMinimumWidth(0)
        available = self._content_scroll.viewport().width()
        self._export_content.setMaximumWidth(max(1, available))
        self._export_content.resize(max(1, available), self._export_content.height())
        self._export_fmt_combo.setMinimumWidth(0)
        self._export_fmt_combo.setMinimumWidth(
            self._export_fmt_combo.minimumSizeHint().width()
        )
        if available <= 500:
            self._right_layout.setContentsMargins(0, 0, 0, 0)
            self._fmt_row.setContentsMargins(-8, 0, 0, 0)
        else:
            self._right_layout.setContentsMargins(2, 0, 2, 0)
            self._fmt_row.setContentsMargins(0, 0, 0, 0)
        orientation = (Qt.Orientation.Horizontal if self.width() >= 900
                       else Qt.Orientation.Vertical)
        if self._workspace_splitter.orientation() != orientation:
            self._workspace_splitter.setOrientation(orientation)
            self._workspace_splitter.setSizes(
                [1600, 400] if orientation == Qt.Orientation.Horizontal else [500, 220])
            self._restore_workspace_sizes()
        for control in self._export_content.findChildren(QWidget):
            if isinstance(control, (QPushButton, QCheckBox, QComboBox, QLineEdit, QAbstractSpinBox,
                                    ClockTimecodeEdit, QSlider)):
                control.setMaximumHeight(16777215)
                control.setMinimumHeight(control.minimumSizeHint().height())
        # Stack before measuring pane minima, otherwise a wide toolbar keeps
        # the splitter permanently horizontal after increasing the font.
        for row in self._responsive_rows:
            widgets = [row.itemAt(i).widget() for i in range(row.count())
                       if row.itemAt(i).widget() is not None]
            required = sum(w.minimumSizeHint().width() for w in widgets)
            required += max(0, len(widgets) - 1) * row.spacing()
            row.setDirection(
                QBoxLayout.Direction.LeftToRight if required <= available - 80
                else QBoxLayout.Direction.TopToBottom
            )
        required = sum(self._splitter.widget(i).minimumSizeHint().width() for i in range(3))
        orientation = (Qt.Orientation.Horizontal
                       if required + 2 * self._splitter.handleWidth() <= available
                       else Qt.Orientation.Vertical)
        if self._splitter.orientation() != orientation:
            self._splitter.setOrientation(orientation)
            sizes = self._stored_splitter_sizes(self._splitter_key("controls", self._splitter), 3)
            if sizes:
                self._splitter.setSizes(sizes)
        for row in self._responsive_rows:
            widgets = [row.itemAt(i).widget() for i in range(row.count())
                       if row.itemAt(i).widget() is not None]
            required = sum(w.minimumSizeHint().width() for w in widgets)
            required += max(0, len(widgets) - 1) * row.spacing()
            row.setDirection(
                QBoxLayout.Direction.LeftToRight
                if required <= min(available, row.parentWidget().width()) - 80
                else QBoxLayout.Direction.TopToBottom
            )
        if available <= 500:
            combo_right = self._export_fmt_combo.mapTo(
                self._content_scroll.viewport(), self._export_fmt_combo.rect().bottomRight()
            ).x()
            if combo_right >= self._content_scroll.viewport().width():
                self._export_fmt_combo.move(
                    self._export_fmt_combo.x()
                    - (combo_right - self._content_scroll.viewport().width() + 1),
                    self._export_fmt_combo.y(),
                )
        self._focus_timer.start(0)

    def _refresh_readout_minimum_heights(self) -> None:
        labels = [self._trim_start_lbl, self._trim_end_lbl]
        for slider in (
            self._brightness_slider, self._contrast_slider, self._saturation_slider,
            self._sharpness_slider, self._black_slider, self._white_slider,
        ):
            label = next(
                (candidate for candidate in self.findChildren(QLabel)
                 if candidate.buddy() is slider),
                None,
            )
            if label is not None:
                labels.append(label)
        for label in labels:
            label.setMinimumHeight(0)
            label.setMinimumHeight(label.sizeHint().height())

    def _schedule_focus_reveal(self, _previous, current) -> None:
        if current is not None and self._export_content.isAncestorOf(current):
            self._focus_timer.start(0)

    def _reveal_focused_control(self) -> None:
        current = QApplication.focusWidget()
        if current is None or not self._export_content.isAncestorOf(current):
            return
        if current is self._export_fmt_combo:
            viewport = self._content_scroll.viewport()
            right = current.mapTo(viewport, current.rect().bottomRight()).x()
            if right > viewport.width():
                current.move(
                    current.x() - (right - viewport.width() + 1),
                    current.y(),
                )
        # A reflowed group can briefly retain its old allocation even when
        # its children need more room. Grow the vertical inspector before
        # scrolling, otherwise its descendants are clipped by their parents.
        inspector = self._splitter.widget(2)
        if (self._splitter.orientation() == Qt.Orientation.Vertical
                and inspector.isAncestorOf(current)):
            inspector_bottom = current.mapTo(
                inspector, current.rect().bottomRight()
            ).y()
            if inspector_bottom >= inspector.height():
                inspector.setMinimumHeight(
                    max(inspector.minimumHeight(),
                        inspector.height(), inspector_bottom + 2)
                )
                self._focus_timer.start(0)
                return
            parent = current.parentWidget()
            overflow = 0
            while parent is not None:
                bottom = current.mapTo(parent, current.rect().bottomLeft()).y()
                if bottom >= parent.height():
                    overflow = max(overflow, bottom - parent.height() + 1)
                    if isinstance(parent, QGroupBox):
                        parent.setMinimumHeight(max(parent.minimumHeight(),
                                                    parent.minimumSizeHint().height(),
                                                    bottom + 1))
                if parent is inspector:
                    break
                parent = parent.parentWidget()
            if overflow:
                inspector.setMinimumHeight(inspector.height() + overflow + self.fontMetrics().height())
                self._focus_timer.start(0)
                return
        workspace = self._workspace_splitter
        controls = workspace.widget(0)
        if (workspace.orientation() == Qt.Orientation.Vertical
                and controls.isAncestorOf(current)):
            bottom = current.mapTo(
                workspace, current.rect().bottomRight()
            ).y()
            if bottom >= workspace.height():
                overflow = bottom - workspace.height() + self.fontMetrics().height()
                controls.setMinimumHeight(
                    max(controls.minimumHeight(), controls.height()) + overflow
                )
                self._focus_timer.start(0)
                return
        viewport = self._content_scroll.viewport()
        rect = current.rect()
        rect.moveTopLeft(current.mapTo(viewport, rect.topLeft()))
        for bar, leading, trailing, extent in (
            (self._content_scroll.horizontalScrollBar(), rect.left(), rect.right(), viewport.width()),
            (self._content_scroll.verticalScrollBar(), rect.top(), rect.bottom(), viewport.height()),
        ):
            delta = leading if leading < 0 else max(0, trailing - extent + 1)
            bar.setValue(bar.value() + delta)

    def _fit_preview_pixmap(self) -> None:
        if self._preview_pixmap is not None:
            size = self._preview_lbl.contentsRect().size().boundedTo(
                QSize(_PREVIEW_MAX_W, _PREVIEW_MAX_H)
            )
            self._preview_lbl.setPixmap(self._preview_pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            if watched is self._preview_lbl:
                self._fit_preview_pixmap()
            elif hasattr(self, "_content_scroll") and watched is self._content_scroll.viewport():
                self._layout_timer.start(0)
        if (watched is getattr(self, "_export_content", None)
                and event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest)
                and hasattr(self, "_focus_timer")):
            self._focus_timer.start(0)
        return super().eventFilter(watched, event)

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

    @classmethod
    def resolved_shortcut_bindings(cls, settings, registry=None) -> dict[str, str]:
        bindings = {
            shortcut_id: (settings.get_shortcut_binding(shortcut_id, default)
                          if settings is not None else default)
            for shortcut_id, default, _description, _group in cls.SHORTCUT_DEFS
        }
        history_ids = {"video_undo", "video_redo"}
        reserved = {QKeySequence(key).toString() for shortcut_id, key in bindings.items()
                    if shortcut_id not in history_ids}
        for shortcut_id, info in (registry or {}).items():
            if info.get("group") != "Global":
                continue
            key = (settings.get_shortcut_binding(shortcut_id, info["default"])
                   if settings is not None else info["current"])
            reserved.add(QKeySequence(key).toString())
        saved_history = {
            shortcut_id for shortcut_id in history_ids
            if settings is not None and settings.get_shortcut_binding(shortcut_id, "")
        }
        reserved.update(QKeySequence(bindings[shortcut_id]).toString()
                        for shortcut_id in saved_history)
        for shortcut_id in ("video_undo", "video_redo"):
            if shortcut_id in saved_history:
                continue
            key = QKeySequence(bindings[shortcut_id]).toString()
            # Keep the action customizable, but never shadow an existing assignment.
            if key in reserved:
                bindings[shortcut_id] = ""
            else:
                reserved.add(key)
        return bindings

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
        registry = None
        parent = self.parentWidget()
        while parent is not None:
            registry = getattr(parent, "_shortcut_map", None)
            if registry is not None:
                break
            parent = parent.parentWidget()
        self._resolved_shortcut_bindings = self.resolved_shortcut_bindings(
            self._resolve_settings(), registry)
        self._bind_shortcut("video_remove_selected", "Delete", self._remove_selected)
        self._bind_shortcut("video_toggle_play", "Space", self._toggle_play)
        self._bind_shortcut("video_export", "Ctrl+S", self._export)
        self._bind_shortcut("video_split_clip", "Ctrl+E", self._split_clip_at_playhead)
        self._bind_shortcut("video_undo", "Ctrl+Z", lambda: self._history_shortcut(False))
        self._bind_shortcut("video_redo", "Ctrl+Shift+Z", lambda: self._history_shortcut(True))

    def update_shortcut_binding(self, shortcut_id: str, key_sequence: str) -> None:
        shortcut = getattr(self, "_shortcut_objects", {}).get(shortcut_id)
        if shortcut is not None:
            shortcut.setKey(QKeySequence(key_sequence))

    def event(self, event):
        if reserve_space_for_focused_control(self, event):
            return True
        if (event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and hasattr(self, "_playhead_spin")):
            focused = QApplication.focusWidget()
            if any(focused is spin or (focused is not None and spin.isAncestorOf(focused))
                   for spin in (self._trim_start_spin, self._trim_end_spin, self._playhead_spin,
                                self._trim_start_seconds, self._trim_end_seconds,
                                self._playhead_seconds)):
                # The spin box already committed the entry; do not activate a
                # dialog default button when its Return event bubbles up.
                event.accept()
                return True
        if (event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange)
                and hasattr(self, "_layout_timer")):
            self._layout_timer.start(0)
        return super().event(event)

    def _bind_shortcut(self, shortcut_id: str, default: str, slot) -> None:
        key_sequence = self._resolved_shortcut_bindings.get(shortcut_id, default)
        shortcut = QShortcut(QKeySequence(key_sequence), self)
        shortcut.activated.connect(slot)
        self._shortcut_objects[shortcut_id] = shortcut

    def register_tooltips(self, mgr) -> None:
        """Register dialog widgets with the shared TooltipManager."""
        self._tooltip_mgr = mgr
        from .workspace_layout import register_splitter_tooltips

        register_splitter_tooltips(self._splitter, mgr)
        register_splitter_tooltips(self._workspace_splitter, mgr)
        mgr.register(self._capability_lbl, "runtime_capability")
        mgr.register(self._btn_add_video, "video_media_add")
        mgr.register(self._btn_add_img, "video_media_add")
        mgr.register(self._btn_visual_browse, "asset_browser_controls")
        mgr.register(self._btn_remove, "video_timeline")
        mgr.register(self._btn_split, "video_timeline")
        mgr.register(self._btn_extract_frame, "video_frame_extract")
        mgr.register(self._btn_extract_sequence, "video_frame_extract")
        mgr.register(self._btn_undo, "video_undo")
        mgr.register(self._btn_redo, "video_redo")
        mgr.register(self._btn_clear, "video_timeline_clear")
        mgr.register(self._insert_mode_combo, "video_timeline")
        mgr.register(self._clip_list, "video_timeline")
        mgr.register(self._import_detail_toggle_btn, "video_import_diagnostics")
        mgr.register(self._import_copy_btn, "video_import_diagnostics")
        mgr.register(self._import_status_lbl, "video_import_status")
        mgr.register(self._import_detail_box, "video_import_diagnostics")
        mgr.register(self._btn_move_clip_up, "timeline_move_earlier")
        mgr.register(self._btn_move_clip_down, "timeline_move_later")
        mgr.register(self._stream_picker_combo, "video_stream_selection")
        mgr.register(self._audio_stream_picker_combo, "video_stream_selection")
        mgr.register(self._btn_apply_stream, "video_stream_selection")
        mgr.register(self._trim_start_slider, "video_trim")
        mgr.register(self._trim_end_slider, "video_trim")
        mgr.register(self._trim_start_spin, "video_trim")
        mgr.register(self._trim_end_spin, "video_trim")
        mgr.register(self._trim_start_seconds, "video_trim_start_seconds")
        mgr.register(self._trim_end_seconds, "video_trim_end_seconds")
        mgr.register(self._trim_start_timecode, "video_trim")
        mgr.register(self._trim_end_timecode, "video_trim")
        mgr.register(self._clip_info_lbl, "video_trim")
        mgr.register(self._clip_speed_slider, "video_trim")
        mgr.register(self._still_duration_spin, "video_trim")
        mgr.register(self._timing_hint_lbl, "video_trim")
        mgr.register(self._pos_lbl, "video_preview")
        mgr.register(self._preview_lbl, "video_preview")
        mgr.register(self._scrubber, "video_preview")
        mgr.register(self._playhead_spin, "video_preview")
        mgr.register(self._playhead_seconds, "video_playhead_seconds")
        mgr.register(self._playhead_timecode, "video_preview")
        mgr.register(self._btn_rewind, "video_preview")
        mgr.register(self._btn_play, "video_preview")
        mgr.register(self._fps_slider, "video_preview")
        mgr.register(self._preview_audio_check, "video_preview_audio")
        mgr.register(self._preview_mute_check, "video_preview_audio")
        mgr.register(self._preview_volume_slider, "video_preview_audio")
        mgr.register(self._filter_combo, "video_filter")
        for control in (
            self._crop_mode_combo, self._rotation_combo,
            self._flip_horizontal_check, self._flip_vertical_check,
        ):
            mgr.register(control, "video_transform")
        for slider in (
            self._brightness_slider, self._contrast_slider, self._saturation_slider,
            self._sharpness_slider, self._black_slider, self._white_slider,
            self._btn_reset_adjustments,
        ):
            mgr.register(slider, "video_adjustment")
        for control in (
            self._export_preset_combo, self._btn_apply_export_preset,
            self._btn_delete_export_preset, self._export_preset_name,
            self._btn_save_export_preset,
        ):
            mgr.register(control, "video_export_presets")
        mgr.register(self._export_fmt_combo, "video_export")
        mgr.register(self._audio_enable_check, "video_export")
        mgr.register(self._audio_mute_check, "video_export")
        mgr.register(self._audio_volume_slider, "video_export")
        mgr.register(self._audio_hint_lbl, "video_export")
        mgr.register(self._btn_export, "video_export")
        for button in self._section_buttons:
            mgr.register(button, "video_section_toggle")
        for control, context in (
            (self._crop_mode_combo,
             "Choose a centered crop ratio. Cropping is applied after rotation; source media is unchanged."),
            (self._rotation_combo,
             "Rotate rendered frames clockwise by the selected angle; source media is unchanged."),
            (self._flip_horizontal_check,
             "Mirror rendered frames from left to right."),
            (self._flip_vertical_check,
             "Mirror rendered frames from top to bottom."),
            (self._brightness_slider,
             "Adjust timeline brightness for preview and export."),
            (self._contrast_slider,
             "Adjust timeline contrast for preview and export."),
            (self._saturation_slider,
             "Adjust timeline color saturation for preview and export."),
            (self._sharpness_slider,
             "Adjust timeline sharpness for preview and export."),
            (self._black_slider,
             "Adjust the timeline black level for preview and export."),
            (self._white_slider,
             "Adjust the timeline white level for preview and export."),
            (self._btn_reset_adjustments,
             "Restore all visual adjustment sliders to their defaults."),
            (self._export_fmt_combo,
             "Choose the output format. Available formats depend on installed media support."),
            (self._audio_enable_check,
             "Include available source-video audio in MP4 exports; still-image and GIF sections remain silent."),
            (self._audio_mute_check,
             "Mute MP4 export audio without changing the picture."),
            (self._audio_volume_slider,
             "Set MP4 export audio volume: 100% is original, 0% is silent, and 200% is twice as loud."),
            (self._audio_hint_lbl,
             "Status guidance for the current MP4 audio options; it does not change export settings."),
            (self._btn_export,
             "Render and save the current timeline using its selected output settings; Ctrl+S is the default shortcut."),
        ):
            control.setToolTip(context)
            control.setAccessibleDescription(context)

    # ------------------------------------------------------------------
    # Clip management
    # ------------------------------------------------------------------

    def _editing_busy(self) -> bool:
        project = getattr(self, "_project", None)
        return bool(self.is_exporting() or self._extract_worker is not None
                    or self._history_restoring
                    or (project is not None and project._loading))

    def _history_shortcut(self, redo: bool) -> None:
        focused = QApplication.focusWidget()
        while focused is not None and focused is not self:
            if isinstance(focused, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
                return
            focused = focused.parentWidget()
        (self._redo if redo else self._undo)()

    def _capture_video_state(self) -> _VideoState:
        current = self._clip_list.currentItem()
        return _VideoState(
            tuple(self._clips),
            tuple((c.trim_start, c.trim_end, c.speed_percent, c.still_duration_frames,
                   c._split_timing) for c in self._clips),
            tuple(self._project.controls().items()) if hasattr(self, "_project") else (),
            tuple(self._clip_list.clip_for_item(item)
                  for item in self._clip_list.selectedItems()),
            self._clip_list.clip_for_item(current), self._scrubber.value(),
        )

    def _restore_video_state(self, state: _VideoState) -> None:
        self._history_restoring = True
        self._clip_list.blockSignals(True)
        try:
            self._clips = list(state.clips)
            self._clip_list.clear()
            for clip, timing in zip(state.clips, state.timing):
                (clip.trim_start, clip.trim_end, clip.speed_percent,
                 clip.still_duration_frames, clip._split_timing) = timing
                item = QListWidgetItem(_format_clip_label(
                    clip, clip.source_path, "🎞" if clip.clip_type == "video" else "🖼"))
                self._clip_list.set_clip(item, clip)
                self._clip_list.addItem(item)
                if clip is state.current:
                    self._clip_list.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
            for index, clip in enumerate(state.clips):
                self._clip_list.item(index).setSelected(clip in state.selected)
            for name, value in state.controls:
                control = getattr(self, name)
                control.blockSignals(True)
                if isinstance(control, QCheckBox):
                    control.setChecked(value)
                elif isinstance(control, QComboBox):
                    control.setCurrentIndex(control.findData(value))
                else:
                    control.setValue(value)
                control.blockSignals(False)
            # Refresh existing value labels without rewriting any per-clip timing.
            for name, value in state.controls:
                control = getattr(self, name)
                if isinstance(control, QSlider):
                    control.valueChanged.emit(value)
            self._on_clip_selected(self._clip_list.currentRow())
            self._update_scrubber()
            self._scrubber.setValue(state.playhead)
            self._update_preview()
            self._update_ui_state()
        finally:
            self._clip_list.blockSignals(False)
            self._history_restoring = False
        self._history_controls = tuple(self._project.controls().items())
        self._project.poll()

    def _record_video_edit(self, label: str, before: _VideoState) -> None:
        after = self._capture_video_state()
        self._history_controls = after.controls
        if (before.clips, before.timing, before.controls) == (after.clips, after.timing, after.controls):
            return
        self._undo_stack.append(_VideoEdit(label, before, after))
        self._redo_stack.clear()
        self._history_entries.update(before.clips)
        self._history_entries.update(after.clips)
        self._trim_video_history()
        self._release_unused_history()
        self._project.poll()

    def _trim_video_history(self) -> None:
        while self._undo_stack or self._redo_stack:
            retained = {c for edit in self._undo_stack + self._redo_stack
                        for state in (edit.before, edit.after) for c in state.clips}
            extra = retained.difference(self._clips)
            images = {}
            paths = set()
            for clip in extra:
                getter = clip._get_frame
                frames = ([getter._img] if isinstance(getter, _ImageFrameGetter) else
                          getter._frames if isinstance(getter, _SequenceFrameGetter) else [])
                if isinstance(getter, _VideoFrameGetter):
                    frames = [im for im in (getter._prefetched_frame, getter._last_frame) if im is not None]
                    paths.update(getter._cleanup_paths)
                for image in frames:
                    images[id(image)] = image
            pixels = sum(im.width * im.height if hasattr(im, "width")
                         else int(im.shape[0]) * int(im.shape[1])
                         for im in images.values())
            temp_bytes = 0
            for path in paths:
                try:
                    temp_bytes += os.path.getsize(path)
                except OSError:
                    pass
            if (len(self._undo_stack) + len(self._redo_stack) <= _HISTORY_LIMIT
                    and len(extra) <= _HISTORY_RESOURCE_LIMIT and pixels <= _HISTORY_PIXEL_LIMIT
                    and temp_bytes <= _HISTORY_TEMP_BYTES_LIMIT):
                break
            (self._undo_stack or self._redo_stack).pop(0)

    def _release_unused_history(self) -> None:
        retained = set(self._clips)
        for edit in self._undo_stack + self._redo_stack:
            retained.update(edit.before.clips)
            retained.update(edit.after.clips)
        for clip in self._history_entries - retained:
            if self._preview_video_getter is clip._get_frame:
                self._preview_video_getter = None
            clip.close()
        # Retained video sources can reopen their reader on demand.
        for clip in retained.difference(self._clips):
            if isinstance(clip._get_frame, _VideoFrameGetter):
                clip._get_frame._close_reader()
        self._history_entries.intersection_update(retained)

    def _reset_video_history(self) -> None:
        self._history_gesture = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._release_unused_history()
        self._history_controls = tuple(self._project.controls().items())
        self._update_history_controls()

    def _update_history_controls(self) -> None:
        if not hasattr(self, "_btn_undo"):
            return
        busy = self._editing_busy() or bool(self._history_depth)
        for button, stack, verb in ((self._btn_undo, self._undo_stack, "Undo"),
                                    (self._btn_redo, self._redo_stack, "Redo")):
            button.setEnabled(bool(stack) and not busy)
            detail = f"{verb}: {stack[-1].label}" if stack else f"Nothing to {verb.lower()}"
            if self._tooltip_mgr is None:
                button.setToolTip(detail)
            button.setAccessibleDescription(detail)
        self._btn_clear.setEnabled(bool(self._clips) and not busy)

    def _undo(self) -> None:
        self._move_video_history(False)

    def _redo(self) -> None:
        self._move_video_history(True)

    def _move_video_history(self, redo: bool) -> None:
        if self._editing_busy() or self._history_depth:
            return
        self._finish_history_gesture()
        source, target = ((self._redo_stack, self._undo_stack) if redo else
                          (self._undo_stack, self._redo_stack))
        if source:
            edit = source.pop()
            self._restore_video_state(edit.after if redo else edit.before)
            target.append(edit)
            self._trim_video_history()
            self._release_unused_history()
            self.status_notice.emit(f"Video Builder: {'Redid' if redo else 'Undid'} {edit.label}", 4000)
        self._update_history_controls()

    def _begin_history_gesture(self) -> None:
        if not self._editing_busy() and not self._history_depth:
            self._finish_history_gesture()
            self._history_gesture = self._capture_video_state()

    def _finish_history_gesture(self) -> None:
        before, self._history_gesture = self._history_gesture, None
        if before is not None:
            self._record_video_edit("Adjust timing / settings", before)
            self._update_history_controls()

    def _on_history_control_changed(self, *_args) -> None:
        if not hasattr(self, "_history_controls"):
            return
        state = self._capture_video_state()
        before = _VideoState(state.clips, state.timing, self._history_controls,
                             state.selected, state.current, state.playhead)
        if not self._editing_busy() and not self._history_depth and self._history_gesture is None:
            self._record_video_edit("Export / preview settings", before)
            self._update_history_controls()
        self._history_controls = state.controls

    @_video_edit("Clear timeline")
    def _clear_all(self) -> None:
        self._history_entries.update(self._clips)
        self._clips.clear()
        self._clip_list.clear()
        self._on_clip_selected(-1)
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()

    def _next_insert_row(self) -> int:
        row = self._clip_list.currentRow()
        mode = self._insert_mode_combo.currentData() or "after"
        if mode == "end" or row < 0:
            return len(self._clips)
        if mode == "before":
            return max(0, row)
        return row + 1

    def _insert_clip(self, clip: "_ClipEntry", label: str, row: Optional[int] = None) -> int:
        insert_row = len(self._clips) if row is None else max(0, min(len(self._clips), row))
        self._clips.insert(insert_row, clip)
        self._timeline.prime_video_thumbnail(clip)
        item = QListWidgetItem(label)
        self._clip_list.set_clip(item, clip)
        self._clip_list.insertItem(insert_row, item)
        self._clip_list.setCurrentRow(insert_row)
        return insert_row + 1

    def _set_import_status(self, message: str, *, detail: str = "", tone: str = "neutral") -> None:
        from ._ui_utils import set_status_tone

        rendered = str(message or "").strip()
        if rendered.lower() == "ready" or rendered.lower().startswith("ready:"):
            rendered = ""
        self._import_status_lbl.setText(rendered)
        self._import_status_lbl.setVisible(bool(rendered))
        set_status_tone(self._import_status_lbl, tone)
        detail = str(detail or "").strip()
        self._import_status_lbl.setToolTip(detail or rendered)
        self._import_status_lbl.setAccessibleDescription(detail or rendered)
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
        added: int,
        attempted: int,
        recovered: list[tuple[str, str]],
        failures: list[tuple[str, str]],
        skipped: list[str],
    ) -> None:
        if attempted <= 0:
            self._set_import_status("")
            self._set_next_step_text("")
            return
        parts = [f"Added {added} clip{'s' if added != 1 else ''} in this import"]
        if recovered:
            recovery_summary = _summarize_recovery_notes(recovered)
            parts.append(f"{len(recovered)} recovered")
            if recovery_summary:
                parts.append(recovery_summary)
        if failures:
            grouped: dict[str, int] = {}
            for name, detail in failures:
                category = _classify_video_import_failure(name, detail)
                grouped[category] = grouped.get(category, 0) + 1
            parts.append(f"{len(failures)} failed")
            parts.append(_summarize_count_buckets(grouped, limit=2))
        if skipped:
            parts.append(f"{len(skipped)} skipped")
        tone = "success" if added and not failures and not skipped else "warning" if added else "error"
        detail_lines = []
        if recovered:
            detail_lines.append(
                "Recovery paths: " + _summarize_recovery_notes(recovered)
            )
            detail_lines.append(
                "Recovery fallbacks used:\n  "
                + "\n  ".join(f"{name}: {note}" for name, note in recovered)
                + "\nOriginal source paths stay attached for labeling and export history."
            )
        if failures:
            failure_containers, failure_video_codecs, failure_audio_codecs = _summarize_failure_probe_fields(failures)
            detail_lines.append(
                "Failure types: "
                + ", ".join(f"{category} ×{count}" for category, count in grouped.items())
            )
            if failure_containers:
                detail_lines.append("Probe-detected containers: " + _summarize_count_buckets(failure_containers))
            if failure_video_codecs:
                detail_lines.append("Probe-detected video codecs: " + _summarize_count_buckets(failure_video_codecs))
            if failure_audio_codecs:
                detail_lines.append("Probe-detected audio codecs: " + _summarize_count_buckets(failure_audio_codecs))
            detail_lines.append(
                "Failure guidance:\n  "
                + "\n  ".join(f"{category}: {_video_failure_guidance(category)}" for category in grouped)
            )
            failure_lines = [f"{name}: {hint}" for name, hint in failures[:_MAX_VIDEO_LOAD_FAILURE_DETAILS]]
            if len(failures) > len(failure_lines):
                failure_lines.append(f"…and {len(failures) - len(failure_lines)} more file(s).")
            detail_lines.append("Load failures:\n  " + "\n  ".join(failure_lines))
        if skipped:
            detail_lines.append("Skipped unsupported files:\n  " + "\n  ".join(skipped))
        summary = "Import summary: " + "  •  ".join(parts)
        self._set_import_status(summary, detail="\n\n".join(detail_lines), tone=tone)
        self._set_next_step_text(
            _video_import_next_step_text(
                added=added,
                recovered=recovered,
                failures=failures,
                skipped=skipped,
                video_io_available=self._video_io_available,
            ),
            tone=tone,
        )
        self.status_notice.emit(f"Video Builder: {summary}", 7000)

    def _format_clip_info_text(self, clip: "_ClipEntry") -> str:
        text = (
            f"{clip.total_frames} total  •  {clip.active_frames} timeline  •  "
            f"{clip.fps:.1f} fps"
            + (f"  •  {clip.frame_size[0]}×{clip.frame_size[1]}" if clip.frame_size else "")
        )
        if clip.load_note:
            text += f"  •  {clip.load_note}"
        return text

    def _set_stream_controls_state(
        self,
        summary: str,
        hint: str,
        *,
        enable_picker: bool = False,
        enable_apply: bool = False,
    ) -> None:
        self._stream_picker_combo.blockSignals(True)
        self._stream_picker_combo.clear()
        self._stream_picker_combo.addItem("Auto")
        self._stream_picker_combo.setEnabled(enable_picker)
        self._stream_picker_combo.blockSignals(False)
        self._audio_stream_picker_combo.blockSignals(True)
        self._audio_stream_picker_combo.clear()
        self._audio_stream_picker_combo.addItem("Auto")
        self._audio_stream_picker_combo.setEnabled(enable_picker)
        self._audio_stream_picker_combo.blockSignals(False)
        self._btn_apply_stream.setEnabled(enable_apply)
        self._stream_summary_lbl.setText(summary)
        self._stream_hint_lbl.setText(hint)
        self._stream_group.setEnabled(enable_picker or enable_apply)

    def _refresh_stream_controls(self, row: Optional[int] = None) -> None:
        row = self._clip_list.currentRow() if row is None else row
        if row < 0 or row >= len(self._clips):
            self._set_stream_controls_state(
                "Select a loaded video clip to inspect its available video and audio streams.",
                "Audio track selection becomes available after ffprobe inspects a loaded multi-stream clip.",
            )
            return
        clip = self._clips[row]
        if clip.clip_type != "video":
            self._set_stream_controls_state(
                "Still images and GIF clips only expose a single visual source sequence.",
                "Manual stream selection applies only to imported video clips.",
            )
            return
        details = clip.source_probe if isinstance(clip.source_probe, dict) else None
        if details is None:
            details = _probe_media_details(
                clip.source_path,
                preferred_video_stream_index=clip.preferred_video_stream_index,
                preferred_audio_stream_index=clip.preferred_audio_stream_index,
            )
        if not details:
            self._set_stream_controls_state(
                "ffprobe details are unavailable for this clip, so manual stream selection cannot be offered here.",
                "Install or bundle ffprobe to inspect multi-stream containers inside the Video Builder.",
            )
            return
        clip.source_probe = details
        video_choices = details.get("video_stream_choices")
        if not isinstance(video_choices, list):
            video_choices = []
        video_count = max(0, int(details.get("video_stream_count") or 0))
        audio_count = max(0, int(details.get("audio_stream_count") or 0))
        auto_index = _coerce_optional_stream_index(details.get("video_stream_index"))
        auto_audio_index = _coerce_optional_stream_index(details.get("audio_stream_index"))
        auto_choice = next(
            (
                choice for choice in video_choices
                if isinstance(choice, dict) and _coerce_optional_stream_index(choice.get("index")) == auto_index
            ),
            None,
        )
        auto_label = "Auto"
        auto_desc = _describe_stream_choice(auto_choice)
        if auto_desc:
            auto_label = f"Auto — {auto_desc}"
        elif auto_index is not None:
            auto_label = f"Auto — stream #{auto_index}"
        self._stream_picker_combo.blockSignals(True)
        self._stream_picker_combo.clear()
        self._stream_picker_combo.addItem(auto_label, userData=None)
        for choice in video_choices:
            if not isinstance(choice, dict):
                continue
            index = _coerce_optional_stream_index(choice.get("index"))
            if index is None:
                continue
            label = _describe_stream_choice(choice) or f"stream #{index}"
            self._stream_picker_combo.addItem(label if label.lower().startswith("stream #") else f"Stream #{index} — {label}", userData=index)
        target_index = clip.preferred_video_stream_index
        match = 0
        for combo_index in range(self._stream_picker_combo.count()):
            if _coerce_optional_stream_index(self._stream_picker_combo.itemData(combo_index)) == target_index:
                match = combo_index
                break
        self._stream_picker_combo.setCurrentIndex(match)
        self._stream_picker_combo.blockSignals(False)
        audio_choices = details.get("audio_stream_choices")
        if not isinstance(audio_choices, list):
            audio_choices = []
        auto_audio_choice = next(
            (
                choice for choice in audio_choices
                if isinstance(choice, dict) and _coerce_optional_stream_index(choice.get("index")) == auto_audio_index
            ),
            None,
        )
        auto_audio_label = "Auto"
        auto_audio_desc = _describe_stream_choice(auto_audio_choice)
        if auto_audio_desc:
            auto_audio_label = f"Auto — {auto_audio_desc}"
        elif auto_audio_index is not None:
            auto_audio_label = f"Auto — stream #{auto_audio_index}"
        self._audio_stream_picker_combo.blockSignals(True)
        self._audio_stream_picker_combo.clear()
        self._audio_stream_picker_combo.addItem(auto_audio_label, userData=None)
        for choice in audio_choices:
            if not isinstance(choice, dict):
                continue
            index = _coerce_optional_stream_index(choice.get("index"))
            if index is None:
                continue
            label = _describe_stream_choice(choice) or f"stream #{index}"
            self._audio_stream_picker_combo.addItem(label if label.lower().startswith("stream #") else f"Stream #{index} — {label}", userData=index)
        target_audio_index = clip.preferred_audio_stream_index
        audio_match = 0
        for combo_index in range(self._audio_stream_picker_combo.count()):
            if _coerce_optional_stream_index(self._audio_stream_picker_combo.itemData(combo_index)) == target_audio_index:
                audio_match = combo_index
                break
        self._audio_stream_picker_combo.setCurrentIndex(audio_match)
        self._audio_stream_picker_combo.blockSignals(False)
        enable_video_picker = video_count > 1
        enable_audio_picker = audio_count > 1
        selected_label = _stream_selection_note(details, manual=target_index is not None)
        selected_audio_label = _audio_stream_selection_note(details, manual=target_audio_index is not None)
        summary_parts = []
        if video_count > 1:
            summary_parts.append(f"{video_count} video streams detected.")
            if selected_label:
                summary_parts.append(f"Video override: {selected_label}.")
            elif auto_desc:
                summary_parts.append(f"Auto video currently prefers {auto_desc}.")
        else:
            summary_parts.append("This clip exposes a single detected video stream.")
        if audio_count > 1:
            summary_parts.append(f"{audio_count} audio streams detected.")
            if selected_audio_label:
                summary_parts.append(f"Audio override: {selected_audio_label}.")
            elif auto_audio_desc:
                summary_parts.append(f"Auto audio currently prefers {auto_audio_desc}.")
        else:
            summary_parts.append("A single audio stream is currently selected automatically." if bool(details.get("has_audio")) else "No source audio stream was detected for this clip.")
        summary = " ".join(summary_parts)
        hint_parts = []
        if audio_count > 1:
            hint_parts.append("Audio overrides are preserved on reload and export history when possible.")
        else:
            hint_parts.append("Auto keeps the detected audio stream unless you choose an explicit override.")
        if bool(details.get("selected_video_attached_pic")):
            hint_parts.append("The currently selected stream looks like cover art, so still-frame fallback may be the only usable path.")
        elif int(details.get("video_attached_pic_count") or 0) > 0:
            hint_parts.append("Cover-art style streams were also detected alongside the playable video choices.")
        self._stream_summary_lbl.setText(summary)
        self._stream_hint_lbl.setText(" ".join(hint_parts))
        self._stream_picker_combo.setEnabled(enable_video_picker)
        self._audio_stream_picker_combo.setEnabled(enable_audio_picker)
        self._btn_apply_stream.setEnabled(
            (enable_video_picker and target_index != _coerce_optional_stream_index(self._stream_picker_combo.currentData()))
            or (enable_audio_picker and target_audio_index != _coerce_optional_stream_index(self._audio_stream_picker_combo.currentData()))
        )
        self._stream_group.setEnabled(enable_video_picker or enable_audio_picker)

    def _on_stream_picker_changed(self, _index: int) -> None:
        row = self._clip_list.currentRow()
        if row < 0 or row >= len(self._clips):
            self._btn_apply_stream.setEnabled(False)
            return
        clip = self._clips[row]
        if clip.clip_type != "video":
            self._btn_apply_stream.setEnabled(False)
            return
        self._btn_apply_stream.setEnabled(
            (
                self._stream_picker_combo.isEnabled()
                and clip.preferred_video_stream_index != _coerce_optional_stream_index(self._stream_picker_combo.currentData())
            )
            or (
                self._audio_stream_picker_combo.isEnabled()
                and clip.preferred_audio_stream_index != _coerce_optional_stream_index(self._audio_stream_picker_combo.currentData())
            )
        )

    @_video_edit("Source stream selection")
    def _apply_selected_stream_choice(self) -> None:
        if self.is_exporting():
            return
        row = self._clip_list.currentRow()
        if row < 0 or row >= len(self._clips):
            return
        clip = self._clips[row]
        if clip.clip_type != "video":
            return
        selected_index = _coerce_optional_stream_index(self._stream_picker_combo.currentData())
        selected_audio_index = _coerce_optional_stream_index(self._audio_stream_picker_combo.currentData())
        if (
            selected_index == clip.preferred_video_stream_index
            and selected_audio_index == clip.preferred_audio_stream_index
        ):
            self._btn_apply_stream.setEnabled(False)
            return
        new_clip = self._reload_clip(
            clip,
            preferred_video_stream_index=selected_index,
            preferred_audio_stream_index=selected_audio_index,
        )
        if new_clip is None:
            detail = _video_load_failure_hint(
                clip.source_path,
                preferred_video_stream_index=selected_index,
                preferred_audio_stream_index=selected_audio_index,
            )
            selected_text = "auto stream choice" if selected_index is None else f"video stream #{selected_index}"
            selected_audio_text = "auto audio choice" if selected_audio_index is None else f"audio stream #{selected_audio_index}"
            self._set_import_status(
                f"Stream reload failed for {Path(clip.source_path).name} ({selected_text}; {selected_audio_text}).",
                detail=detail,
                tone="error",
            )
            self.status_notice.emit(f"Video Builder: stream reload failed for {Path(clip.source_path).name}", 7000)
            self._refresh_stream_controls(row)
            return
        self._clips[row] = new_clip
        item = self._clip_list.item(row)
        if item is not None:
            self._clip_list.set_clip(item, new_clip)
        self._refresh_clip_item(row)
        self._clip_list.setCurrentRow(row)
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()
        self._refresh_stream_controls(row)
        selected_text = _stream_selection_note(new_clip.source_probe, manual=selected_index is not None)
        if not selected_text:
            selected_text = "auto video choice restored" if selected_index is None else f"manual video #{selected_index}"
        selected_audio_text = _audio_stream_selection_note(new_clip.source_probe, manual=selected_audio_index is not None)
        if not selected_audio_text:
            selected_audio_text = "auto audio choice restored" if selected_audio_index is None else f"manual audio #{selected_audio_index}"
        detail_lines = [f"Reloaded from {selected_text}.", f"Audio selection: {selected_audio_text}."]
        probe_summary = _format_media_probe_summary(new_clip.source_probe)
        if probe_summary:
            detail_lines.append(probe_summary)
        if new_clip.load_note:
            detail_lines.append(f"Load note: {new_clip.load_note}")
        self._set_import_status(
            f"Reloaded {Path(new_clip.source_path).name} from {selected_text} with {selected_audio_text}.",
            detail="\n\n".join(detail_lines),
            tone="success",
        )
        self.status_notice.emit(f"Video Builder: reloaded {Path(new_clip.source_path).name} from {selected_text}", 7000)

    def _update_timeline_summary(self) -> None:
        total_frames = self._total_preview_frames()
        fps = max(0.1, float(self._fps_slider.value()))
        seconds = total_frames / fps if total_frames else 0.0
        recovered = sum(1 for clip in self._clips if getattr(clip, "load_note", ""))
        extra = f"  •  {recovered} recovery fallback{'s' if recovered != 1 else ''}" if recovered else ""
        self._timeline_summary_lbl.setText(
            f"Timeline: {len(self._clips)} clip{'s' if len(self._clips) != 1 else ''}  •  "
            f"{seconds:.2f} s  •  {total_frames} frames{extra}"
        )
        self._sync_timeline()
        self.queue_status_changed.emit(self.get_queue_status_text())

    def get_queue_status_text(self) -> str:
        if not self._clips:
            return ""
        summary = self._timeline_summary_lbl.text().strip()
        if summary.lower().startswith("timeline:"):
            summary = summary.split(":", 1)[1].strip()
        return "🎬 Video Builder: " + summary

    def _status_bar_import_summary(self) -> str:
        text = self._import_status_lbl.text().strip()
        if not text or text.lower().startswith("ready:"):
            return ""
        if text.startswith("Import summary: "):
            return "import " + text[len("Import summary: "):]
        return text

    def get_status_bar_text(self) -> str:
        import_summary = self._status_bar_import_summary()
        if not self._clips:
            return import_summary
        summary = self.get_queue_status_text()
        extras = []
        preview = self._pos_lbl.text().strip()
        if preview and preview != "0 / 0":
            extras.append(f"preview {preview}")
        if self._is_playing:
            extras.append("playing")
        if import_summary:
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
        self.status_notice.emit("Video Builder: copied import diagnostics", 4000)

    def _update_ui_state(self) -> None:
        has_clips = bool(self._clips)
        can_play = self._total_preview_frames() > 1
        row = self._clip_list.currentRow()
        has_selection = 0 <= row < len(self._clips)

        if not can_play:
            if self._is_playing:
                self._preview_timer.stop()
                self._is_playing = False
            self._btn_play.blockSignals(True)
            self._btn_play.setChecked(False)
            self._btn_play.blockSignals(False)
            self._btn_play.setText("▶  Play")
            self._sync_preview_audio(force=True)

        self._btn_remove.setEnabled(has_selection)
        self._btn_extract_frame.setEnabled(has_clips and self._total_preview_frames() > 0)
        self._btn_extract_sequence.setEnabled(has_selection)
        self._btn_rewind.setEnabled(has_clips)
        self._btn_play.setEnabled(can_play)
        self._scrubber.setEnabled(can_play)
        self._playhead_spin.setEnabled(can_play)
        self._playhead_seconds.setEnabled(can_play)
        self._playhead_timecode.setEnabled(can_play)
        self._btn_export.setEnabled(has_clips)
        self._trim_start_slider.setEnabled(has_selection)
        self._trim_end_slider.setEnabled(has_selection)
        self._sync_trim_frame_entries()
        if not has_selection:
            self._trim_start_lbl.setText("0")
            self._trim_end_lbl.setText("0")
            self._clip_info_lbl.setText("Select a clip to adjust trim and timing.")

        self._update_timeline_summary()
        self._update_audio_controls()
        self._update_history_controls()

    def _refresh_clip_item(self, row: int) -> None:
        if row < 0 or row >= len(self._clips):
            return
        clip = self._clips[row]
        item = self._clip_list.item(row)
        if item is None:
            return
        icon = "🎞" if clip.clip_type == "video" else "🖼"
        item.setText(_format_clip_label(clip, clip.source_path, icon))

    def _reload_clip(
        self,
        clip: "_ClipEntry",
        *,
        preferred_video_stream_index=_KEEP_STREAM_SELECTION,
        preferred_audio_stream_index=_KEEP_STREAM_SELECTION,
    ) -> Optional["_ClipEntry"]:
        from src.core.editor_projects import _source_stamp
        source_stamp = clip._source_stamp
        if source_stamp is not None:
            try:
                if source_stamp != _source_stamp(os.stat(clip.source_path)):
                    return None
            except OSError:
                return None
        if clip.clip_type == "video":
            video_index = (
                clip.preferred_video_stream_index
                if preferred_video_stream_index is _KEEP_STREAM_SELECTION
                else preferred_video_stream_index
            )
            audio_index = (
                clip.preferred_audio_stream_index
                if preferred_audio_stream_index is _KEEP_STREAM_SELECTION
                else preferred_audio_stream_index
            )
            new_clip = _load_video_clip(
                clip.source_path,
                preferred_video_stream_index=video_index,
                preferred_audio_stream_index=audio_index,
            )
        else:
            pixel_limit = max(
                0, MAX_TOTAL_PIXELS - self._retained_image_pixel_count()
            )
            new_clip = (
                _load_image_as_clip(clip.source_path)
                if pixel_limit == MAX_TOTAL_PIXELS
                else _load_image_as_clip(clip.source_path, pixel_limit=pixel_limit)
            )
        if new_clip is None:
            return None
        if source_stamp is not None:
            try:
                if source_stamp != _source_stamp(os.stat(clip.source_path)):
                    new_clip.close()
                    return None
            except OSError:
                new_clip.close()
                return None
        new_clip._source_sha256 = clip._source_sha256
        new_clip._source_stamp = source_stamp
        new_clip.speed_percent = clip.speed_percent
        new_clip.still_duration_frames = clip.still_duration_frames
        new_clip.trim_start = max(0, min(clip.trim_start, new_clip.total_frames - 1))
        new_clip.trim_end = max(new_clip.trim_start, min(clip.trim_end, new_clip.total_frames - 1))
        if (new_clip.trim_start, new_clip.trim_end) == (clip.trim_start, clip.trim_end):
            new_clip._split_timing = clip._split_timing
        return new_clip

    def _retained_image_pixel_count(self) -> int:
        retained = set(self._clips)
        retained.update(getattr(self, "_history_entries", ()))
        return _timeline_image_pixel_count(retained)

    def _start_dropped_import(self, paths: list[str], insert_row: int) -> None:
        self._start_media_import(paths, insert_row, video_only=False)

    def _start_media_import(self, paths, insert_row, *, video_only):
        global _media_import_pool
        if not paths or self.is_exporting():
            return
        if self._media_import_task is not None:
            self._set_import_status("The previous import is still finishing. Try again shortly.")
            return
        if _media_import_pool is None:
            _media_import_pool = QThreadPool()
            _media_import_pool.setMaxThreadCount(1)
        task = _MediaImportTask(
            paths, video_only, max(0, MAX_TOTAL_PIXELS - self._retained_image_pixel_count()),
        )
        task.signals.completed.connect(self._media_import_finished)
        self._media_import_task = task
        self._media_import_row = insert_row
        if not _media_import_pool.tryStart(task):
            self._media_import_task = None
            self._set_import_status("Another video import is still finishing. Try again shortly.")
            return
        progress = QProgressDialog("Importing media…", "Cancel", 0, 0, self)
        progress.setWindowTitle("Import media")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.canceled.connect(self._cancel_media_import)
        self._media_import_progress = progress
        self._set_import_status("Importing media…")
        progress.show()

    def _cancel_media_import(self):
        task = self._media_import_task
        if task is not None:
            task.cancelled.set()
            self._set_import_status("Import cancelled.")
        if self._media_import_progress is not None:
            self._media_import_progress.close()
            self._media_import_progress = None

    def _media_import_finished(self, task, result):
        if task is not self._media_import_task:
            result.close()
            return
        self._media_import_task = None
        if self._media_import_progress is not None:
            self._media_import_progress.close()
            self._media_import_progress = None
        if task.cancelled.is_set() or self._close_cleanup_complete:
            result.close()
            return
        self._commit_media_import(result, self._media_import_row, len(task.paths))

    @_video_edit("Import media")
    def _commit_media_import(self, result, insert_row, attempted):
        next_row = max(0, min(len(self._clips), insert_row))
        recovered = []
        added = 0
        while result.clips:
            clip, path = result.clips.pop(0)
            icon = "🎞" if clip.clip_type == "video" else "🖼"
            next_row = self._insert_clip(clip, _format_clip_label(clip, path, icon), next_row)
            added += 1
            if clip.load_note:
                recovered.append((Path(path).name, clip.load_note))
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()
        self._update_import_status(
            added=added, attempted=attempted, recovered=recovered,
            failures=result.failures, skipped=result.skipped,
        )

    @_video_edit("Import media")
    def _on_files_dropped(self, paths: list[str], insert_row: int) -> None:
        if self.is_exporting():
            return
        skipped = []
        fallback_loaded: list[tuple[str, str]] = []
        failed_videos: list[tuple[str, str]] = []
        next_row = max(0, min(len(self._clips), insert_row))
        retained_pixels = self._retained_image_pixel_count()
        added = 0
        for path in paths:
            ext = Path(path).suffix.lower()
            if ext in _VIDEO_EXTS:
                clip = _load_video_clip(path)
                if clip is None:
                    failed_videos.append((Path(path).name, _video_load_failure_hint(path)))
                    continue
                label = _format_clip_label(clip, path, "🎞")
                next_row = self._insert_clip(clip, label, next_row)
                added += 1
                if clip.load_note:
                    fallback_loaded.append((Path(path).name, clip.load_note))
            elif ext in _IMAGE_EXTS:
                try:
                    pixel_limit = max(
                        0, MAX_TOTAL_PIXELS - retained_pixels
                    )
                    clip = (
                        _load_image_as_clip(path)
                        if pixel_limit == MAX_TOTAL_PIXELS
                        else _load_image_as_clip(path, pixel_limit=pixel_limit)
                    )
                except _ImageImportPixelLimitError as exc:
                    failed_videos.append((Path(path).name, str(exc)))
                    continue
                if clip is None:
                    skipped.append(Path(path).name)
                    continue
                label = _format_clip_label(clip, path, "🖼")
                next_row = self._insert_clip(clip, label, next_row)
                retained_pixels += _retained_image_pixel_count(clip)
                added += 1
            else:
                probe = _probe_media_details(path)
                if _is_probably_video_source(path, probe):
                    clip = _load_video_clip(path)
                    if clip is None:
                        failed_videos.append((Path(path).name, _video_load_failure_hint(path)))
                        continue
                    label = _format_clip_label(clip, path, "🎞")
                    next_row = self._insert_clip(clip, label, next_row)
                    added += 1
                    if clip.load_note:
                        fallback_loaded.append((Path(path).name, clip.load_note))
                elif probe:
                    failed_videos.append((Path(path).name, _video_load_failure_hint(path)))
                else:
                    skipped.append(Path(path).name)
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()
        self._update_import_status(
            added=added,
            attempted=len(paths),
            recovered=fallback_loaded,
            failures=failed_videos,
            skipped=skipped,
        )

    def _add_video(self) -> None:
        if self.is_exporting():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Video / Odd-Container Files", "",
            _format_extension_filter("Video Files", _VIDEO_EXTS),
        )
        self._start_media_import(paths, self._next_insert_row(), video_only=True)

    @_video_edit("Import videos")
    def _load_video_paths(self, paths: list[str], insert_row: Optional[int] = None) -> None:
        if self.is_exporting():
            return
        next_row = len(self._clips) if insert_row is None else max(0, min(len(self._clips), insert_row))
        fallback_loaded: list[tuple[str, str]] = []
        failed_videos: list[tuple[str, str]] = []
        skipped: list[str] = []
        added = 0
        for path in paths:
            ext = Path(path).suffix.lower()
            if ext in _IMAGE_EXTS:
                skipped.append(Path(path).name)
                continue
            probe = None
            if ext not in _VIDEO_EXTS:
                probe = _probe_media_details(path)
                if not _is_probably_video_source(path, probe):
                    if probe:
                        failed_videos.append((Path(path).name, _video_load_failure_hint(path)))
                    else:
                        skipped.append(Path(path).name)
                    continue
            clip = _load_video_clip(path)
            if clip is None:
                failed_videos.append((Path(path).name, _video_load_failure_hint(path)))
                continue
            label = _format_clip_label(clip, path, "🎞")
            next_row = self._insert_clip(clip, label, next_row)
            added += 1
            if clip.load_note:
                fallback_loaded.append((Path(path).name, clip.load_note))
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()
        self._update_import_status(
            added=added,
            attempted=len(paths),
            recovered=fallback_loaded,
            failures=failed_videos,
            skipped=skipped,
        )

    def _record_export_history(
        self,
        out_path: str,
        fmt: str,
        clip_snapshot: list[dict[str, object]],
        success: int,
        errors: int,
        *,
        canvas_size: Optional[tuple[int, int]] = None,
        audio_mode_override: Optional[str] = None,
        extra_notes: Optional[list[str]] = None,
        preferences: Optional[VideoExportSettings] = None,
    ) -> None:
        settings = self._resolve_settings()
        if settings is None:
            return
        files = [os.path.basename(str(clip.get("source_path") or clip.get("path") or "")) for clip in clip_snapshot]
        entry = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "output": out_path,
            "format": fmt.upper(),
            "clip_count": len(clip_snapshot),
            "success": success,
            "errors": errors,
            "files": files,
            "first_file": str(clip_snapshot[0].get("source_path") or clip_snapshot[0].get("path") or "") if clip_snapshot else "",
            "sources": _summarize_clip_types(clip_snapshot),
            "filter": preferences.filter if preferences else str(self._filter_combo.currentData() or "none"),
            "audio": audio_mode_override or ("kept" if self._should_mux_audio(fmt, clip_snapshot) else "off"),
            "fps": str(int(preferences.fps if preferences else self._fps_slider.value())),
        }
        if canvas_size and len(canvas_size) == 2:
            try:
                width = max(0, int(canvas_size[0]))
                height = max(0, int(canvas_size[1]))
            except Exception:
                width = height = 0
            if width > 0 and height > 0:
                entry["canvas"] = f"{width}×{height}"
        recovered = [
            (
                os.path.basename(str(clip.get("source_path") or clip.get("path") or "")),
                str(clip.get("load_note") or "").strip(),
            )
            for clip in clip_snapshot
            if str(clip.get("load_note") or "").strip()
        ]
        entry["recovery"] = _summarize_recovery_notes(recovered)
        noted = [
            f"{os.path.basename(str(clip.get('source_path') or clip.get('path') or ''))}: {clip.get('load_note')}"
            for clip in clip_snapshot
            if str(clip.get("load_note") or "").strip()
        ]
        selected_streams = [
            detail for detail in (_clip_stream_history_detail(clip) for clip in clip_snapshot) if detail
        ]
        clip_details = [
            detail for detail in (_clip_history_detail(clip) for clip in clip_snapshot) if detail
        ]
        stream_summary = "manual" if selected_streams else ""
        if selected_streams:
            stream_summary = "; ".join(selected_streams[:3]) + (" …" if len(selected_streams) > 3 else "")
            entry["streams"] = stream_summary
        if clip_details:
            entry["clips"] = "; ".join(clip_details[:3]) + (" …" if len(clip_details) > 3 else "")
        notes = [
            f"filter={entry['filter']}",
            f"audio={entry['audio']}",
            f"fps={entry['fps']}",
        ]
        if entry.get("canvas"):
            notes.append(f"canvas={entry['canvas']}")
        if entry["sources"]:
            notes.append(f"sources={entry['sources']}")
        if entry["recovery"] and entry["recovery"] != "direct only":
            notes.append(f"recovery={entry['recovery']}")
        if clip_details:
            notes.append(f"clips={entry['clips']}")
        elif noted:
            notes.append("clips=" + ("; ".join(noted[:3]) + (" …" if len(noted) > 3 else "")))
        if stream_summary:
            notes.append("streams=" + stream_summary)
        if extra_notes:
            notes.extend(str(note).strip() for note in extra_notes if str(note).strip())
        if notes:
            entry["notes"] = " | ".join(notes)
        try:
            settings.add_video_builder_history(entry)
        except Exception:
            pass

    def _add_images(self) -> None:
        if self.is_exporting():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Images / GIFs", "",
            _format_extension_filter("Images", _IMAGE_EXTS),
        )
        self._load_image_paths(paths, insert_row=self._next_insert_row())

    def _open_visual_browser(self) -> None:
        if self.is_exporting():
            return
        from .shared_asset_browser import SharedAssetBrowserDialog

        extensions = _VIDEO_EXTS | _IMAGE_EXTS
        dialog = SharedAssetBrowserDialog(
            self._workspace_settings,
            extensions=extensions,
            native_filter=_format_extension_filter("Media", extensions),
            parent=self,
            tooltip_mgr=getattr(self, "_tooltip_mgr", None),
            location_key="video_asset_browser_location",
        )
        if dialog.exec():
            paths = dialog.selected_paths()
            if paths:
                self._start_media_import(paths, self._next_insert_row(), video_only=False)

    @_video_edit("Import images / GIFs")
    def _load_image_paths(self, paths: list[str], insert_row: Optional[int] = None) -> None:
        if self.is_exporting():
            return
        skipped = []
        failures = []
        next_row = len(self._clips) if insert_row is None else max(0, min(len(self._clips), insert_row))
        retained_pixels = self._retained_image_pixel_count()
        added = 0
        for path in paths:
            try:
                pixel_limit = max(
                    0, MAX_TOTAL_PIXELS - retained_pixels
                )
                clip = (
                    _load_image_as_clip(path)
                    if pixel_limit == MAX_TOTAL_PIXELS
                    else _load_image_as_clip(path, pixel_limit=pixel_limit)
                )
            except _ImageImportPixelLimitError as exc:
                failures.append((Path(path).name, str(exc)))
                continue
            if clip is None:
                skipped.append(Path(path).name)
                continue
            label = _format_clip_label(clip, path, "🖼")
            next_row = self._insert_clip(clip, label, next_row)
            retained_pixels += _retained_image_pixel_count(clip)
            added += 1
        self._update_scrubber()
        self._update_preview()
        self._update_ui_state()
        self._update_import_status(
            added=added,
            attempted=len(paths),
            recovered=[],
            failures=failures,
            skipped=skipped,
        )

    @_video_edit("Remove clip")
    def _remove_selected(self) -> None:
        if self.is_exporting():
            return
        row = self._clip_list.currentRow()
        if row < 0 or row >= len(self._clips):
            return
        clip = self._clips[row]
        removed_start = sum(entry.active_frames for entry in self._clips[:row])
        removed_frames = clip.active_frames
        playhead = self._scrubber.value()
        if playhead >= removed_start + removed_frames:
            playhead -= removed_frames
        elif playhead >= removed_start:
            playhead = removed_start
        del self._clips[row]
        self._clip_list.takeItem(row)
        if self._clip_list.count():
            self._clip_list.setCurrentRow(min(row, self._clip_list.count() - 1))
        else:
            self._clip_list.setCurrentRow(-1)
        self._update_scrubber()
        blocked = self._scrubber.blockSignals(True)
        self._scrubber.setValue(playhead)
        self._scrubber.blockSignals(blocked)
        self._update_preview()
        self._update_ui_state()

    @_video_edit("Reorder clips")
    def _sync_clips_from_list(self) -> None:
        """Rebuild ``self._clips`` from current list-item order."""
        if self.is_exporting():
            return
        self._clips = []
        for i in range(self._clip_list.count()):
            clip = self._clip_list.clip_for_item(self._clip_list.item(i))
            if clip is not None:
                self._clips.append(clip)
        self._update_scrubber()
        self._update_preview()
        self._on_clip_selected(self._clip_list.currentRow())

    def _move_selected_clip(self, offset: int) -> None:
        if self.is_exporting():
            return
        row = self._clip_list.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self._clip_list.count():
            return
        destination = target if target < row else target + 1
        self._move_clip_to(row, destination)

    def _move_clip_to(self, row: int, destination: int) -> None:
        if (self.is_exporting() or not 0 <= row < self._clip_list.count()
                or not 0 <= destination <= self._clip_list.count()
                or destination in (row, row + 1)):
            return
        self._clip_list.setCurrentRow(row)
        self._clip_list.model().moveRows(
            QModelIndex(), row, 1, QModelIndex(), destination
        )

    def _on_clip_selected(self, row: int) -> None:
        self._btn_move_clip_up.setEnabled(0 < row < self._clip_list.count())
        self._btn_move_clip_down.setEnabled(
            0 <= row < self._clip_list.count() - 1
        )
        if row < 0 or row >= len(self._clips):
            self._trim_start_slider.blockSignals(True)
            self._trim_end_slider.blockSignals(True)
            self._trim_start_slider.setRange(0, 0)
            self._trim_end_slider.setRange(0, 0)
            self._trim_start_slider.blockSignals(False)
            self._trim_end_slider.blockSignals(False)
            self._update_timing_controls()
            self._refresh_stream_controls(row)
            self._update_ui_state()
            return
        clip = self._clips[row]
        self._trim_start_slider.blockSignals(True)
        self._trim_end_slider.blockSignals(True)
        mx = max(0, clip.total_frames - 1)
        self._trim_start_slider.setRange(0, mx)
        self._trim_end_slider.setRange(0, mx)
        self._trim_start_slider.setValue(clip.trim_start)
        self._trim_end_slider.setValue(clip.trim_end)
        self._trim_start_lbl.setText(str(clip.trim_start))
        self._trim_end_lbl.setText(str(clip.trim_end))
        self._trim_start_slider.blockSignals(False)
        self._trim_end_slider.blockSignals(False)
        self._clip_info_lbl.setText(self._format_clip_info_text(clip))
        self._update_timing_controls()
        self._refresh_stream_controls(row)
        self._update_ui_state()

    @_video_edit("Trim start")
    def _on_trim_start_changed(self, val: int) -> None:
        row = self._clip_list.currentRow()
        if 0 <= row < len(self._clips):
            clip = self._clips[row]
            if clip.trim_start == min(val, clip.trim_end):
                self._trim_start_slider.blockSignals(True)
                self._trim_start_slider.setValue(clip.trim_start)
                self._trim_start_slider.blockSignals(False)
                self._trim_start_lbl.setText(str(clip.trim_start))
                self._sync_trim_frame_entries()
                return
            clip._split_timing = None
            clip.trim_start = min(val, clip.trim_end)
            self._trim_start_slider.blockSignals(True)
            self._trim_start_slider.setValue(clip.trim_start)
            self._trim_start_slider.blockSignals(False)
            self._trim_start_lbl.setText(str(clip.trim_start))
            self._clip_info_lbl.setText(self._format_clip_info_text(clip))
            self._refresh_clip_item(row)
            self._update_timing_controls()
            self._update_scrubber()
            self._update_preview()
            self._update_ui_state()
        else:
            self._trim_start_lbl.setText(str(val))

    @_video_edit("Trim end")
    def _on_trim_end_changed(self, val: int) -> None:
        row = self._clip_list.currentRow()
        if 0 <= row < len(self._clips):
            clip = self._clips[row]
            if clip.trim_end == max(val, clip.trim_start):
                self._trim_end_slider.blockSignals(True)
                self._trim_end_slider.setValue(clip.trim_end)
                self._trim_end_slider.blockSignals(False)
                self._trim_end_lbl.setText(str(clip.trim_end))
                self._sync_trim_frame_entries()
                return
            clip._split_timing = None
            clip.trim_end = max(val, clip.trim_start)
            self._trim_end_slider.blockSignals(True)
            self._trim_end_slider.setValue(clip.trim_end)
            self._trim_end_slider.blockSignals(False)
            self._trim_end_lbl.setText(str(clip.trim_end))
            self._clip_info_lbl.setText(self._format_clip_info_text(clip))
            self._refresh_clip_item(row)
            self._update_timing_controls()
            self._update_scrubber()
            self._update_preview()
            self._update_ui_state()
        else:
            self._trim_end_lbl.setText(str(val))

    @staticmethod
    def _make_seconds_entry(description: str) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setDecimals(9)
        spin.setRange(0, 0)
        spin.setSuffix(" s")
        spin.setKeyboardTracking(False)
        spin.setToolTip(description + " Rounded to nearest frame; half-frame ties go forward.")
        return spin

    @staticmethod
    def _seconds_to_frame(seconds: float, fps: float) -> int:
        # Preserve decimal UI timestamps rather than binary-float half-frame drift.
        frames = Decimal(str(seconds)) * Decimal(str(fps))
        return max(0, int(frames.to_integral_value(rounding=ROUND_HALF_UP)))

    def _on_trim_seconds_changed(self, value: float, *, start: bool) -> None:
        row = self._clip_list.currentRow()
        if 0 <= row < len(self._clips):
            fps = max(0.1, float(self._clips[row].fps))
            slider = self._trim_start_slider if start else self._trim_end_slider
            frame = self._seconds_to_frame(value, fps)
            slider.setValue(max(slider.minimum(), min(slider.maximum(), frame)))
        self._sync_trim_frame_entries()

    def _on_playhead_seconds_changed(self, value: float) -> None:
        frame = self._seconds_to_frame(value, max(0.1, float(self._fps_slider.value())))
        self._scrubber.setValue(
            max(self._scrubber.minimum(), min(self._scrubber.maximum(), frame)))
        self._sync_playhead_frame_entry()

    def _on_timecode_frame_committed(self, frame: int, control: str) -> None:
        spin = getattr(self, f"_{control}_spin")
        spin.setValue(max(spin.minimum(), min(spin.maximum(), frame)))
        if control == "playhead":
            self._sync_playhead_frame_entry()
        else:
            self._sync_trim_frame_entries()

    def _sync_trim_frame_entries(self) -> None:
        row = self._clip_list.currentRow()
        clip = self._clips[row] if 0 <= row < len(self._clips) else None
        for spin, minimum, maximum, value in (
            (self._trim_start_spin, 0, clip.trim_end if clip else 0,
             clip.trim_start if clip else 0),
            (self._trim_end_spin, clip.trim_start if clip else 0,
             max(0, clip.total_frames - 1) if clip else 0, clip.trim_end if clip else 0),
        ):
            blocked = spin.blockSignals(True)
            spin.setRange(minimum, maximum)
            spin.setValue(value)
            spin.blockSignals(blocked)
            spin.setEnabled(clip is not None)
        fps = max(0.1, float(clip.fps)) if clip else 25.0
        for spin, frame_spin in (
            (self._trim_start_seconds, self._trim_start_spin),
            (self._trim_end_seconds, self._trim_end_spin),
        ):
            blocked = spin.blockSignals(True)
            spin.setRange(frame_spin.minimum() / fps, frame_spin.maximum() / fps)
            spin.setSingleStep(1 / fps)
            spin.setValue(frame_spin.value() / fps)
            spin.blockSignals(blocked)
            spin.setEnabled(clip is not None)

        for entry, frame_spin in (
            (self._trim_start_timecode, self._trim_start_spin),
            (self._trim_end_timecode, self._trim_end_spin),
        ):
            entry.setFrame(frame_spin.value(), fps)
            entry.setEnabled(clip is not None)

    def _update_timing_controls(self) -> None:
        row = self._clip_list.currentRow()
        if row < 0 or row >= len(self._clips):
            self._clip_speed_slider.setEnabled(False)
            self._still_duration_spin.setEnabled(False)
            self._btn_split.setEnabled(False)
            self._clip_speed_lbl.setText("1.00×")
            self._still_duration_lbl.setText("0.00 s")
            self._timing_hint_lbl.setText("Select a clip to adjust its timing.")
            return
        clip = self._clips[row]
        fps = max(0.1, float(self._fps_slider.value()))
        self._clip_speed_slider.blockSignals(True)
        self._clip_speed_slider.setValue(max(10, min(400, int(clip.speed_percent))))
        self._clip_speed_slider.blockSignals(False)
        self._clip_speed_lbl.setText(f"{clip.speed_percent / 100:.2f}×")
        self._still_duration_spin.blockSignals(True)
        self._still_duration_spin.setValue(max(1, int(clip.still_duration_frames)))
        self._still_duration_spin.blockSignals(False)
        self._still_duration_lbl.setText(f"{clip.still_duration_frames / fps:.2f} s")
        is_still = clip.clip_type == "image"
        self._clip_speed_slider.setEnabled(not is_still)
        self._still_duration_spin.setEnabled(is_still)
        self._btn_split.setEnabled(not is_still and clip.base_active_frames > 1)
        if is_still:
            self._timing_hint_lbl.setText(
                "Still images stay on screen for the selected number of timeline frames."
            )
        else:
            self._timing_hint_lbl.setText(
                "Clip speed affects preview and export timing for the selected moving clip."
            )

    def _timeline_has_video_clips(self) -> bool:
        return any(clip.clip_type == "video" and clip.active_frames > 0 for clip in self._clips)

    def _timeline_has_detected_audio(self) -> bool:
        return any(
            clip.clip_type == "video"
            and clip.active_frames > 0
            and clip.has_audio
            for clip in self._clips
        )

    def _update_audio_controls(self) -> None:
        export_fmt = self._export_fmt_combo.currentData() if hasattr(self, "_export_fmt_combo") else "gif"
        is_mp4 = export_fmt == "mp4"
        has_video_clips = self._timeline_has_video_clips()
        has_audio_source = has_video_clips and self._timeline_has_detected_audio()
        audio_plan = _audio_source_plan(list(self._clips))
        audio_plan_hint = _audio_source_plan_hint(audio_plan)
        allow_audio_controls = is_mp4 and self._mp4_export_available and has_video_clips
        allow_audio_source_controls = allow_audio_controls and has_audio_source

        if hasattr(self, "_audio_group"):
            self._audio_group.setVisible(self._mp4_export_available and is_mp4)

        self._audio_enable_check.setEnabled(allow_audio_source_controls)
        audio_enabled = allow_audio_source_controls and self._audio_enable_check.isChecked()
        self._audio_mute_check.setEnabled(audio_enabled)
        volume_enabled = audio_enabled and not self._audio_mute_check.isChecked()
        self._audio_volume_slider.setEnabled(volume_enabled)
        self._audio_volume_lbl.setEnabled(volume_enabled)

        if not is_mp4:
            hint = "Animated image exports are always silent."
            if audio_plan_hint:
                hint += " " + audio_plan_hint
        elif not self._mp4_export_available:
            hint = "MP4 export audio controls are unavailable until the video backend is installed and working."
        elif not has_video_clips:
            hint = "Audio controls only apply when the timeline contains at least one video clip."
        elif not has_audio_source:
            hint = "No source audio stream was detected in the current video clips, so volume and mute controls stay disabled."
            if audio_plan_hint:
                hint += " " + audio_plan_hint
        elif not self._audio_enable_check.isChecked():
            hint = "MP4 export will stay silent until source audio is enabled."
            if audio_plan_hint:
                hint += " " + audio_plan_hint
        elif self._audio_mute_check.isChecked() or self._audio_volume_slider.value() <= 0:
            hint = "MP4 export will render without sound because audio is muted."
            if audio_plan_hint:
                hint += " " + audio_plan_hint
        else:
            hint = (
                "Source audio is trimmed, time-matched, and volume-adjusted per video clip. "
                "Still-image and GIF sections are filled with silence."
            )
            if audio_plan_hint:
                hint += " " + audio_plan_hint
        self._audio_hint_lbl.setText(hint)

    @_video_edit("Clip speed")
    def _on_clip_speed_changed(self, value: int) -> None:
        row = self._clip_list.currentRow()
        if row < 0 or row >= len(self._clips):
            self._clip_speed_lbl.setText(f"{value / 100:.2f}×")
            return
        clip = self._clips[row]
        if clip.clip_type == "image":
            return
        if clip.speed_percent == max(10, min(400, int(value))):
            return
        clip._split_timing = None
        clip.speed_percent = max(10, min(400, int(value)))
        self._clip_speed_lbl.setText(f"{clip.speed_percent / 100:.2f}×")
        self._after_selected_clip_timing_changed(row)

    def _after_selected_clip_timing_changed(self, row: int) -> None:
        self._refresh_clip_item(row)
        self._update_scrubber()
        self._update_preview()
        self._on_clip_selected(row)
        self._update_ui_state()

    @_video_edit("Still duration")
    def _on_still_duration_changed(self, value: int) -> None:
        row = self._clip_list.currentRow()
        fps = max(0.1, float(self._fps_slider.value()))
        self._still_duration_lbl.setText(f"{max(1, int(value)) / fps:.2f} s")
        if row < 0 or row >= len(self._clips):
            return
        clip = self._clips[row]
        if clip.clip_type != "image":
            return
        clip.still_duration_frames = max(1, int(value))
        self._after_selected_clip_timing_changed(row)

    @_video_edit("Split clip")
    def _split_clip_at_playhead(self) -> None:
        if self.is_exporting():
            return
        total = self._total_preview_frames()
        if total <= 1 or not self._clips:
            QMessageBox.information(self, "Split Clip", "Load a multi-frame clip before splitting.")
            return
        clip_row, frame_idx = self._global_frame_to_clip(max(0, min(self._scrubber.value(), total - 1)))
        clip = self._clips[clip_row]
        if clip.clip_type == "image" or clip.base_active_frames <= 1:
            QMessageBox.information(
                self,
                "Split Clip",
                "Move the playhead onto a video or animated GIF clip with at least two frames.",
            )
            return
        second_half_offset = clip.split_second_half_offset(frame_idx)
        if second_half_offset is None:
            QMessageBox.information(
                self,
                "Split Clip",
                "Move the playhead earlier in the clip so there is room to split after the current frame.",
            )
            return
        original_trim_start = clip.trim_start
        original_trim_end = clip.trim_end
        original_count = clip.active_frames
        split_range = clip._split_render_range()
        origin, output_start = split_range[:2] if split_range is not None else (original_trim_start, 0)
        _, audio_end, audio_count = clip._split_audio_range()
        first_count = max(0, int(frame_idx)) + 1
        while clip.output_index_to_source_offset(first_count) != second_half_offset:
            first_count += 1
        try:
            second_half = self._reload_clip(clip)
        except _ImageImportPixelLimitError:
            QMessageBox.warning(
                self,
                "Split Clip",
                "Splitting this animated clip would exceed Video Builder's "
                "8,388,608-pixel retained-image limit. Remove other image clips "
                "or clear undo history before splitting.",
            )
            return
        if second_half is None:
            QMessageBox.warning(self, "Split Clip", "Could not duplicate the selected clip for splitting.")
            return
        clip.trim_end = original_trim_start + second_half_offset - 1
        second_half.trim_start = original_trim_start + second_half_offset
        second_half.trim_end = original_trim_end
        clip._set_split_render_range(origin, output_start, first_count, audio_end, audio_count)
        second_half._set_split_render_range(
            origin, output_start + first_count, original_count - first_count, audio_end, audio_count,
        )
        insert_row = clip_row + 1
        self._clips.insert(insert_row, second_half)
        item = QListWidgetItem(_format_clip_label(second_half, second_half.path, "🎞" if second_half.clip_type == "video" else "🖼"))
        self._clip_list.set_clip(item, second_half)
        self._clip_list.insertItem(insert_row, item)
        self._refresh_clip_item(clip_row)
        self._clip_list.setCurrentRow(clip_row)
        self._on_clip_selected(clip_row)
        self._update_scrubber()
        self._update_preview()
        self._update_timing_controls()
        self._update_ui_state()

    # ------------------------------------------------------------------
    # Preview / transport
    # ------------------------------------------------------------------

    def _total_preview_frames(self) -> int:
        return sum(c.active_frames for c in self._clips)

    def _update_scrubber(self) -> None:
        total_frames = self._total_preview_frames()
        total = max(0, total_frames - 1)
        current = min(self._scrubber.value(), total)
        self._scrubber.blockSignals(True)
        self._scrubber.setRange(0, total)
        self._scrubber.setValue(current)
        self._scrubber.blockSignals(False)
        self._sync_playhead_frame_entry()
        self._pos_lbl.setText(f"{(current + 1) if total_frames else 0} / {total_frames}")
        self._update_export_summary()

    def _sync_playhead_frame_entry(self) -> None:
        blocked = self._playhead_spin.blockSignals(True)
        self._playhead_spin.setRange(0, self._scrubber.maximum())
        self._playhead_spin.setValue(self._scrubber.value())
        self._playhead_spin.blockSignals(blocked)
        fps = max(0.1, float(self._fps_slider.value()))
        blocked = self._playhead_seconds.blockSignals(True)
        self._playhead_seconds.setRange(0, self._scrubber.maximum() / fps)
        self._playhead_seconds.setSingleStep(1 / fps)
        self._playhead_seconds.setValue(self._scrubber.value() / fps)
        self._playhead_seconds.blockSignals(blocked)
        self._playhead_timecode.setFrame(self._scrubber.value(), fps)
        self._sync_timeline()

    def _global_frame_to_clip(self, global_idx: int):
        idx = global_idx
        for ci, clip in enumerate(self._clips):
            n = clip.active_frames
            if idx < n:
                return ci, idx
            idx -= n
        return max(0, len(self._clips) - 1), 0

    def _update_preview(self) -> None:
        self._sync_playhead_frame_entry()
        if not self._preview_advancing:
            self._reset_preview_clock()
        self._sync_preview_audio(
            force=not self._preview_advancing, retry=not self._preview_advancing)
        total = self._total_preview_frames()
        if total == 0 or not self._clips:
            self._preview_pixmap = None
            if self._preview_video_getter is not None:
                self._preview_video_getter._close_reader()
                self._preview_video_getter = None
            self._preview_lbl.setText("Add clips to preview and export.")
            self._pos_lbl.setText("0 / 0")
            self.queue_status_changed.emit(self.get_queue_status_text())
            return
        g = max(0, min(self._scrubber.value(), total - 1))
        ci, fi = self._global_frame_to_clip(g)
        getter = self._clips[ci]._get_frame
        if getter is not self._preview_video_getter:
            if self._preview_video_getter is not None:
                self._preview_video_getter._close_reader()
            self._preview_video_getter = getter if isinstance(getter, _VideoFrameGetter) else None
        source = None
        adjusted = None
        filtered = None
        transformed = None
        try:
            source = self._clips[ci].get_frame(fi)
            adjusted = _apply_adjustments(
                source,
                brightness=self._brightness_slider.value() / 100.0,
                contrast=self._contrast_slider.value() / 100.0,
                black_point=self._black_slider.value(),
                white_point=self._white_slider.value(),
                saturation=self._saturation_slider.value() / 100.0,
                sharpness=self._sharpness_slider.value() / 100.0,
            )
            filter_key = self._filter_combo.currentData() or "none"
            filtered = _apply_filter(adjusted, filter_key)
            transformed = _transform_video_frame(
                filtered, self._crop_mode_combo.currentData() or "none",
                self._rotation_combo.currentData() or "0",
                self._flip_horizontal_check.isChecked(),
                self._flip_vertical_check.isChecked(),
            )
            pix = _pil_to_pixmap(transformed).scaled(
                _PREVIEW_MAX_W, _PREVIEW_MAX_H,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._preview_pixmap = pix
            self._timeline.cache_preview(self._clips[ci], pix)
            self._fit_preview_pixmap()
        except Exception as exc:
            self._preview_pixmap = None
            self._preview_lbl.setText(f"(preview error: {exc})")
        finally:
            for image in (transformed, filtered, adjusted, source):
                if image is not None:
                    image.close()

        self._pos_lbl.setText(f"{g + 1} / {total}")
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _refresh_preview_adjustments(self) -> None:
        self._update_preview()

    def _on_video_transform_changed(self, *_args) -> None:
        self._update_export_summary()
        self._update_preview()

    def _on_scrub(self, _value: int) -> None:
        self._update_preview()

    def _toggle_play(self) -> None:
        if self.is_exporting():
            return
        self._btn_play.setChecked(not self._btn_play.isChecked())

    def _on_play_toggled(self, playing: bool) -> None:
        self._is_playing = playing
        self._reset_preview_clock()
        if playing:
            if self._total_preview_frames() < 2:
                self._btn_play.setChecked(False)
                return
            fps = max(0.1, float(self._fps_slider.value()))
            self._preview_timer.start(int(1000 / fps))
            self._btn_play.setText("⏸  Pause")
        else:
            self._preview_timer.stop()
            self._btn_play.setText("▶  Play")
        self._sync_preview_audio(force=True, retry=True)
        self.queue_status_changed.emit(self.get_queue_status_text())

    def _on_preview_fps_changed(self, value: int) -> None:
        self._reset_preview_clock()
        self._fps_val_lbl.setText(f"{value} fps")
        if self._preview_timer.isActive():
            self._preview_timer.setInterval(max(1, int(1000 / max(1, value))))
        self._update_timing_controls()
        self._sync_trim_frame_entries()
        self._sync_playhead_frame_entry()
        self._update_timeline_summary()
        self._update_export_summary()
        self._sync_preview_audio(force=True, retry=True)

    def _advance_preview(self) -> None:
        total = self._total_preview_frames()
        if total == 0:
            return
        elapsed = max(0.0, self._preview_clock() - self._preview_anchor)
        absolute = self._preview_anchor_frame + int(elapsed * self._fps_slider.value())
        nxt = absolute % total
        loop = absolute // total
        wrapped = loop != self._preview_loop
        self._preview_loop = loop
        self._preview_advancing = True
        try:
            self._scrubber.blockSignals(True)
            self._scrubber.setValue(nxt)
            self._scrubber.blockSignals(False)
            self._update_preview()
            if wrapped:
                self._sync_preview_audio(force=True)
        finally:
            self._preview_advancing = False

    def _rewind(self) -> None:
        self._scrubber.setValue(0)
        self._update_preview()

    def _reset_preview_clock(self) -> None:
        self._preview_anchor = self._preview_clock()
        self._preview_anchor_frame = self._scrubber.value()
        self._preview_loop = 0

    def _configure_preview_audio(self, *_args) -> None:
        self._preview_volume_lbl.setText(f"{self._preview_volume_slider.value()}%")
        if self._preview_audio is None and self._preview_audio_check.isChecked():
            try:
                self._preview_audio = PreviewAudioController(
                    QtAudioBackend(self), self._preview_audio_status.setText, self._preview_clock)
            except Exception as exc:
                self._preview_audio_error = f"Preview audio unavailable: {exc}. Video continues silently."
        if self._preview_audio is not None:
            self._preview_audio.configure(
                self._preview_audio_check.isChecked(),
                self._preview_volume_slider.value() / 100.0,
                self._preview_mute_check.isChecked())
        self._sync_preview_audio(force=True)

    def _sync_preview_audio(self, force=False, retry=False) -> None:
        if self._preview_audio is None:
            if self._preview_audio_check.isChecked() and self._preview_audio_error:
                self._preview_audio_status.setText(self._preview_audio_error)
            elif not self._preview_audio_check.isChecked():
                self._preview_audio_status.setText("Preview audio off (export audio unchanged).")
            return
        target = None
        clip = None
        if self._clips and self._total_preview_frames():
            row, frame = self._global_frame_to_clip(self._scrubber.value())
            clip = self._clips[row]
            target = clip_audio_target(clip, frame, self._fps_slider.value())
        force = force or clip is not self._preview_audio_clip
        self._preview_audio_clip = clip
        self._preview_audio.sync(target, self._is_playing, force=force, retry=retry)

    def _extraction_options(self):
        return {
            "adjustments": {
                "brightness": self._brightness_slider.value() / 100.0,
                "contrast": self._contrast_slider.value() / 100.0,
                "black_point": self._black_slider.value(),
                "white_point": self._white_slider.value(),
                "saturation": self._saturation_slider.value() / 100.0,
                "sharpness": self._sharpness_slider.value() / 100.0,
            },
            "filter_name": self._filter_combo.currentData() or "none",
            "crop_mode": self._crop_mode_combo.currentData() or "none",
            "rotation": int(self._rotation_combo.currentData() or "0"),
            "flip_horizontal": self._flip_horizontal_check.isChecked(),
            "flip_vertical": self._flip_vertical_check.isChecked(),
        }

    def _make_extraction_worker(self, clip, indices, output, *, sequence):
        getter = clip._get_frame
        owns_getter = isinstance(getter, _VideoFrameGetter)
        if isinstance(getter, _VideoFrameGetter):
            getter = _VideoFrameGetter(getter._path, getter._total_frames)
        return VideoFrameExtractionWorker(
            getter, indices, output, sequence=sequence,
            stem=Path(clip.source_path).stem or "frame",
            owns_getter=owns_getter, parent=self, **self._extraction_options(),
        )

    def _start_extraction(self, worker, total, title):
        if self._editing_busy():
            return
        self._extract_worker = worker
        self._extract_progress = QProgressDialog(title, "Cancel", 0, total, self)
        self._extract_progress.setWindowModality(Qt.WindowModality.WindowModal)
        self._extract_progress.setMinimumDuration(500)
        self._extract_progress.setAutoClose(False)
        self._extract_progress.setAutoReset(False)
        self._extract_progress.canceled.connect(worker.cancel)
        worker.progress.connect(self._update_extraction_progress)
        worker.finished.connect(self._on_extraction_finished)
        self._export_content.setEnabled(False)
        self._extract_progress.show()
        worker.start()

    def _update_extraction_progress(self, done, total):
        if self._extract_progress is not None:
            self._extract_progress.setMaximum(total)
            self._extract_progress.setValue(done)

    def _on_extraction_finished(self):
        worker, self._extract_worker = self._extract_worker, None
        progress, self._extract_progress = self._extract_progress, None
        if progress is not None:
            progress.close()
        self._export_content.setEnabled(True)
        if worker is not None and worker.error:
            QMessageBox.warning(
                self, "Frame Extraction",
                f"{worker.error}\n\nOnly files created by this extraction were eligible for cleanup.",
            )
        elif worker is not None and not worker.canceled.is_set():
            QMessageBox.information(self, "Frame Extraction", "PNG extraction completed.")
        self._update_history_controls()
        if self._extract_close_after:
            self._extract_close_after = False
            QTimer.singleShot(0, self.close)

    def _extract_current_frame(self):
        if self._editing_busy() or not self._clips or not self._total_preview_frames():
            return
        clip_row, frame_offset = self._global_frame_to_clip(self._scrubber.value())
        clip = self._clips[clip_row]
        source_index = clip.trim_start + clip.output_index_to_source_offset(frame_offset)
        output, _ = QFileDialog.getSaveFileName(
            self, "Extract frame as PNG", "frame.png", "PNG Images (*.png)",
        )
        if not output:
            return
        target = Path(output)
        if target.suffix.lower() != ".png":
            target = target.with_suffix(".png")
        if target.resolve() in {Path(clip.path).resolve(), Path(clip.source_path).resolve()}:
            QMessageBox.warning(self, "Frame Extraction", "Choose a new file; source media is never overwritten.")
            return
        if target.exists():
            QMessageBox.warning(
                self, "Frame Extraction",
                f"Refusing to overwrite the existing file:\n{target}",
            )
            return
        worker = self._make_extraction_worker(clip, (source_index,), target, sequence=False)
        self._start_extraction(worker, 1, "Extracting frame…")

    def _extract_selected_sequence(self):
        row = self._clip_list.currentRow()
        if self._editing_busy() or not 0 <= row < len(self._clips):
            return
        clip = self._clips[row]
        indices = _ClipOutputFrameIndices(clip)
        output = QFileDialog.getExistingDirectory(self, "Extract selected clip frames")
        if not output:
            return
        worker = self._make_extraction_worker(clip, indices, output, sequence=True)
        self._start_extraction(worker, len(indices), "Extracting selected clip frames…")

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def _snapshot_clip_render_state(self, clip: "_ClipEntry", output_fps: float) -> dict[str, object]:
        trim_start = clip.trim_start
        trim_end = clip.trim_end
        clip_type = clip.clip_type
        speed_percent = clip.speed_percent
        frame_size = clip.frame_size
        base_active_frames = max(0, trim_end - trim_start + 1)
        active_frames = clip.active_frames
        split_range = clip._split_render_range()
        origin, output_start = split_range[:2] if split_range is not None else (trim_start, 0)
        timeline_seconds = active_frames / max(0.1, output_fps) if active_frames > 0 else 0.0
        source_duration_seconds = base_active_frames / max(0.1, clip.fps) if base_active_frames > 0 else 0.0
        audio_origin, audio_end, audio_count = clip._split_audio_range()
        audio_step = (audio_end + 1 - audio_origin) / max(0.1, clip.fps) / max(1, audio_count)
        audio_start_seconds = audio_origin / max(0.1, clip.fps) + output_start * audio_step
        audio_end_seconds = audio_origin / max(0.1, clip.fps) + (output_start + active_frames) * audio_step
        return {
            "frame_getter": clip._get_frame,
            "active_frames": active_frames,
            "frame_size": frame_size,
            "clip_type": clip_type,
            "path": clip.path,
            "source_path": clip.source_path,
            "trim_start": trim_start,
            "trim_end": trim_end,
            "clip_fps": clip.fps,
            "base_active_frames": base_active_frames,
            "speed_percent": speed_percent,
            "mapping_origin": origin,
            "output_start": output_start,
            "timeline_seconds": timeline_seconds,
            "source_duration_seconds": source_duration_seconds,
            "audio_start_seconds": audio_start_seconds,
            "audio_end_seconds": audio_end_seconds,
            "audio_tempo": audio_step * max(0.1, output_fps),
            "has_audio": clip_type == "video" and clip.has_audio,
            "load_note": clip.load_note,
            "source_probe": copy.deepcopy(clip.source_probe),
            "preferred_video_stream_index": clip.preferred_video_stream_index,
            "preferred_audio_stream_index": clip.preferred_audio_stream_index,
        }

    def _get_snapshot_frame(self, clip: dict[str, object], output_idx: int):
        return clip["frame_getter"](source_frame_index(clip, output_idx))

    def _should_mux_audio(self, fmt: str, clip_snapshot: list[dict[str, object]]) -> bool:
        return (
            fmt == "mp4"
            and self._audio_enable_check.isEnabled()
            and self._audio_enable_check.isChecked()
            and not self._audio_mute_check.isChecked()
            and self._audio_volume_slider.value() > 0
            and any(bool(clip["has_audio"]) for clip in clip_snapshot)
        )

    def _mux_mp4_audio(
        self,
        silent_video_path: str,
        out_path: str,
        clip_snapshot: list[dict[str, object]],
        output_fps: float,
    ) -> list[str]:
        return mux_mp4_audio(
            silent_video_path, out_path, clip_snapshot, output_fps,
            self._audio_volume_slider.value() / 100.0,
        )

    def _export(self) -> None:
        if self.is_exporting() or self._export_selecting:
            return
        self._export_selecting = True
        try:
            self._select_export()
        finally:
            self._export_selecting = False

    def _select_export(self) -> None:
        self._finish_history_gesture()
        output_fps = max(0.1, float(self._fps_slider.value()))
        clip_snapshot = [
            self._snapshot_clip_render_state(clip, output_fps)
            for clip in self._clips
            if clip.active_frames > 0
        ]
        total = sum(int(clip["active_frames"]) for clip in clip_snapshot)
        if total == 0:
            QMessageBox.information(self, "No Clips", "Add at least one clip or image first.")
            return

        fmt = self._export_fmt_combo.currentData() or "gif"
        fps = output_fps
        filter_key = self._filter_combo.currentData() or "none"
        canvas_size = self._timeline_canvas_size(fmt)
        if canvas_size is None:
            QMessageBox.warning(self, "Export Error", "Could not determine an output size.")
            return
        if fmt == "mp4" and not self._mp4_export_available:
            QMessageBox.warning(
                self,
                "MP4 Export Unavailable",
                "MP4 export requires imageio, imageio-ffmpeg, and a working ffmpeg executable. Animated GIF export is still available.\n\n"
                f"{self._video_io_diagnostics}",
            )
            return
        if fmt == "gif":
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export as GIF", "output.gif",
                "GIF Files (*.gif);;All Files (*)",
            )
        elif fmt == "mp4":
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export as MP4", "output.mp4",
                "MP4 Files (*.mp4);;All Files (*)",
            )
        elif fmt == "webp":
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export as Animated WebP", "output.webp",
                "Animated WebP Files (*.webp);;All Files (*)",
            )
        else:
            out_path, _ = QFileDialog.getSaveFileName(
                self, "Export as Animated PNG", "output.apng",
                "Animated PNG Files (*.apng);;All Files (*)",
            )
        if not out_path:
            return
        chosen_path = out_path
        target_suffix = {"gif": ".gif", "mp4": ".mp4", "webp": ".webp", "apng": ".apng"}[fmt]
        current_suffix = Path(out_path).suffix.lower()
        if current_suffix != target_suffix:
            known_media_suffixes = _KNOWN_MEDIA_SUFFIXES
            if current_suffix in known_media_suffixes:
                out_path = str(Path(out_path).with_suffix(target_suffix))
            else:
                out_path = f"{out_path}{target_suffix}"
        from ._ui_utils import confirm_normalized_save_path
        if not confirm_normalized_save_path(self, chosen_path, out_path):
            return
        self._btn_play.setChecked(False)
        settings = VideoExportSettings(
            out_path, fmt, fps, canvas_size, filter_key,
            {
                "brightness": self._brightness_slider.value() / 100.0,
                "contrast": self._contrast_slider.value() / 100.0,
                "black_point": self._black_slider.value(),
                "white_point": self._white_slider.value(),
                "saturation": self._saturation_slider.value() / 100.0,
                "sharpness": self._sharpness_slider.value() / 100.0,
            },
            self._should_mux_audio(fmt, clip_snapshot),
            self._audio_volume_slider.value() / 100.0,
            self._crop_mode_combo.currentData() or "none",
            int(self._rotation_combo.currentData() or "0"),
            self._flip_horizontal_check.isChecked(),
            self._flip_vertical_check.isChecked(),
        )
        worker = VideoExportWorker(settings, self)
        self._export_worker = worker
        self._export_canceling = False
        self._export_snapshot = clip_snapshot
        self._export_copy_jobs = deque()
        for snapshot in clip_snapshot:
            getter = snapshot.pop("frame_getter")
            if isinstance(getter, _VideoFrameGetter):
                snapshot["frame_getter"] = _VideoFrameGetter(getter._path, getter._total_frames)
            else:
                owned = _SnapshotFrameGetter()
                snapshot["frame_getter"] = owned
                # Copy only source frames selected by the frozen trim/speed
                # mapping. Sparse indices retain their original source identity.
                self._export_copy_jobs.append((owned, getter, iter(source_frame_indices(snapshot))))
        worker.clips = clip_snapshot
        self._export_content_enabled = self._export_content.isEnabled()
        self._export_content.setEnabled(False)
        self._export_shortcuts = [(shortcut, shortcut.isEnabled())
                                  for shortcut in self.findChildren(QShortcut)]
        for shortcut, _ in self._export_shortcuts:
            shortcut.setEnabled(False)
        progress = QProgressDialog("Copying render sources…", "Cancel", 0, total, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(300)
        progress.setAutoReset(False)
        progress.setAutoClose(False)
        self._export_progress = progress
        progress.canceled.connect(self._cancel_export)
        worker.progress.connect(self._on_export_progress)
        worker.finished.connect(self._on_export_finished)
        progress.show()
        self._export_poll.start(25)
        QTimer.singleShot(0, self._copy_export_source)

    def is_exporting(self) -> bool:
        return self._export_worker is not None

    def request_export_cancel(self) -> None:
        if self.is_exporting():
            self._close_after_export = True
        self._cancel_export()

    def _copy_export_source(self) -> None:
        worker = self._export_worker
        if worker is None:
            return
        self._poll_export_cancel()
        if self._export_copy_jobs and not self._export_canceling:
            owned, source, indices = self._export_copy_jobs[0]
            try:
                index = next(indices)
            except StopIteration:
                self._export_copy_jobs.popleft()
                QTimer.singleShot(0, self._copy_export_source)
                return
            try:
                owned._frames[index] = source(index)
            except Exception as exc:
                worker.error = str(exc)
                self._export_copy_jobs.clear()
                # Cleanup still happens in run(), then native finished().
                worker.outcome = "snapshot error"
            else:
                QTimer.singleShot(0, self._copy_export_source)
                return
        self._export_copy_jobs.clear()
        worker.start()

    def _poll_export_cancel(self) -> None:
        if self._export_progress is not None and self._export_progress.wasCanceled():
            self._cancel_export()
        if self._export_canceling and self._export_progress is not None:
            self._export_progress.show()

    def _cancel_export(self) -> None:
        worker = self._export_worker
        if worker is None or self._export_canceling or not worker.cancel():
            return
        self._export_canceling = True
        self._export_progress.setLabelText("Canceling… Waiting for encoder and source cleanup.")
        self._export_progress.setCancelButton(None)

    def _on_export_progress(self, value: int, text: str) -> None:
        if self._export_progress is not None and not self._export_canceling:
            self._export_progress.setLabelText(text)
            self._export_progress.setValue(value)

    def _on_export_finished(self) -> None:
        worker = self._export_worker
        if worker is None:
            return
        settings = worker.settings
        self._export_poll.stop()
        progress, self._export_progress = self._export_progress, None
        progress.canceled.disconnect(self._cancel_export)
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.hide()
        progress.close()
        progress.deleteLater()
        self._export_content.setEnabled(self._export_content_enabled)
        for shortcut, enabled in self._export_shortcuts:
            shortcut.setEnabled(enabled)
        self._export_worker = None
        self._update_history_controls()
        self._export_copy_jobs.clear()
        if worker.outcome == "success":
            self._record_export_history(
                settings.output, settings.format, self._export_snapshot,
                len(self._export_snapshot), worker.issue_count,
                canvas_size=settings.canvas_size, audio_mode_override=worker.audio_mode,
                extra_notes=worker.notes, preferences=settings,
            )
            suffix = f" — {worker.completion_note}" if worker.completion_note else ""
            self.status_notice.emit(
                f"Video Builder export saved: {Path(settings.output).name} "
                f"({len(self._export_snapshot)} clips, {settings.format.upper()}){suffix}", 8000,
            )
            if not self._close_after_export:
                QMessageBox.information(self, "Export Complete", f"Saved to:\n{settings.output}{suffix}")
        elif worker.outcome == "error" and not self._close_after_export:
            QMessageBox.critical(self, "Export Error",
                                 f"Could not save output during {worker.stage}:\n{worker.error}")
        self._export_snapshot = []
        worker.deleteLater()
        self.export_finished.emit()
        if self._close_after_export:
            self._close_after_export = False
            result, self._export_deferred_result = self._export_deferred_result, None
            if result is None:
                self.close()
            else:
                self.done(result)

    def showEvent(self, event) -> None:
        self._close_cleanup_complete = False
        super().showEvent(event)
        if hasattr(self, "_project"):
            self._project.resume_session()
        fit_dialog_to_screen(self)
        QTimer.singleShot(0, lambda: fit_dialog_to_screen(self))
        if hasattr(self, "_layout_timer"):
            QTimer.singleShot(0, self._reflow_controls)
        self.queue_status_changed.emit(self.get_queue_status_text())

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.queue_status_changed.emit("")

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------

    @_video_edit("Reset adjustments")
    def _reset_adjustments(self) -> None:
        for slider, val in [
            (self._brightness_slider, _ADJUSTMENT_DEFAULT_VALUES["brightness"]),
            (self._contrast_slider, _ADJUSTMENT_DEFAULT_VALUES["contrast"]),
            (self._saturation_slider, _ADJUSTMENT_DEFAULT_VALUES["saturation"]),
            (self._sharpness_slider, _ADJUSTMENT_DEFAULT_VALUES["sharpness"]),
            (self._black_slider, _ADJUSTMENT_DEFAULT_VALUES["black_point"]),
            (self._white_slider, _ADJUSTMENT_DEFAULT_VALUES["white_point"]),
        ]:
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
        self._filter_combo.blockSignals(True)
        self._filter_combo.setCurrentIndex(0)
        self._filter_combo.blockSignals(False)
        self._update_preview()

    def _clip_canvas_size(self, clip: "_ClipEntry") -> Optional[tuple[int, int]]:
        if clip.active_frames <= 0:
            return None
        if clip.frame_size and clip.frame_size[0] > 0 and clip.frame_size[1] > 0:
            return clip.frame_size
        probe = None
        try:
            probe = clip.get_frame(0)
            clip.frame_size = probe.size
            return clip.frame_size
        except Exception:
            return None
        finally:
            if probe is not None:
                try:
                    probe.close()
                except Exception:
                    pass

    def _active_clip_canvas_sizes(self) -> list[tuple[int, int]]:
        active = [clip for clip in self._clips if clip.active_frames > 0]
        sizes = [self._clip_canvas_size(clip) for clip in active]
        return [
            _transformed_frame_size(
                size, self._crop_mode_combo.currentData() if hasattr(self, "_crop_mode_combo") else "none",
                self._rotation_combo.currentData() if hasattr(self, "_rotation_combo") else "0",
            )
            for size in sizes if size is not None
        ]

    def _timeline_canvas_size(self, fmt: Optional[str] = None) -> Optional[tuple[int, int]]:
        sizes = self._active_clip_canvas_sizes()
        if not sizes:
            return None
        width = max(size[0] for size in sizes)
        height = max(size[1] for size in sizes)
        export_fmt = fmt or (self._export_fmt_combo.currentData() or "gif")
        return _coerce_export_size((width, height), export_fmt)

    def _update_export_summary(self) -> None:
        self._update_audio_controls()
        natural_sizes = self._active_clip_canvas_sizes()
        if not natural_sizes:
            self._export_size_lbl.setText("Canvas: auto once clips are added")
            self._export_pad_lbl.setText("Mixed-size clips are resized to fit and centred automatically.")
            return
        natural_width = max(size[0] for size in natural_sizes)
        natural_height = max(size[1] for size in natural_sizes)
        canvas_size = _coerce_export_size(
            (natural_width, natural_height),
            self._export_fmt_combo.currentData() or "gif",
        )
        if canvas_size == (natural_width, natural_height):
            detail = "Canvas: auto from the largest clip"
        else:
            detail = "Canvas: auto from the largest clip (rounded for MP4 compatibility)"
        self._export_size_lbl.setText(f"{detail}: {canvas_size[0]} × {canvas_size[1]}")
        self._export_pad_lbl.setText(
            "Mixed-size clips are scaled to fit this canvas and letterboxed automatically."
        )

    def _release_clips(self) -> None:
        self._preview_timer.stop()
        self._btn_play.setChecked(False)
        if self._preview_audio is not None:
            self._preview_audio.close()
            self._preview_audio = None
        self._preview_audio_check.setChecked(False)
        self._history_entries.update(self._clips)
        self._clips.clear()
        self._clip_list.clear()
        self._clip_list.setCurrentRow(-1)
        self._on_clip_selected(-1)
        self._update_scrubber()
        self._update_preview()
        self._reset_video_history()

    def _finish_close_cleanup(self) -> None:
        if self._close_cleanup_complete:
            return
        self._close_cleanup_complete = True
        self._cancel_media_import()
        parent = self.parentWidget()
        parent_is_closing = bool(
            parent is not None
            and (
                getattr(parent, "_shutdown_complete", False)
                or getattr(parent, "_builder_shutdown_requested", False)
                or self in (getattr(parent, "_builder_shutdown_pending", None) or ())
            )
        )
        try:
            if not parent_is_closing:
                self._workspace_settings.sync()
        finally:
            self._release_clips()

    def closeEvent(self, event) -> None:
        self._preview_timer.stop()
        self._layout_timer.stop()
        self._focus_timer.stop()
        if self.is_exporting():
            self.request_export_cancel()
            event.ignore()
            return
        if self._extract_worker is not None:
            self._extract_close_after = True
            self._extract_worker.cancel()
            event.ignore()
            return
        if hasattr(self, "_project") and not getattr(self._project, "path", ""):
            self._project._closing_approved = True
        if hasattr(self, "_project") and not self._project.allow_close(self.close):
            event.ignore()
            return
        self._finish_close_cleanup()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._preview_timer.stop()
        self._layout_timer.stop()
        self._focus_timer.stop()
        if self.is_exporting():
            self._export_deferred_result = result
            self.request_export_cancel()
            return
        if self._extract_worker is not None:
            self._extract_close_after = True
            self._extract_worker.cancel()
            return
        if hasattr(self, "_project") and not self._project.allow_close(lambda: self.done(result)):
            return
        self._finish_close_cleanup()
        super().done(result)
