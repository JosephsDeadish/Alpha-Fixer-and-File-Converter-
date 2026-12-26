import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from src.version import APP_NAME, __version__

logger = logging.getLogger(__name__)


def external_process_environment() -> dict[str, str] | None:
    """Use bundled FFmpeg libraries for subprocesses launched by frozen macOS apps."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    environment = os.environ.copy()
    library_dirs = []
    for variable in ("IMAGEIO_FFMPEG_EXE", "ALPHA_FIXER_FFPROBE_EXE"):
        executable = environment.get(variable)
        if executable and Path(executable).is_file():
            executable_path = Path(executable).resolve()
            bundle_root = getattr(sys, "_MEIPASS", None)
            if bundle_root:
                library_dir = str(Path(bundle_root).resolve())
            elif (len(executable_path.parents) > 2
                    and executable_path.parents[1].name == "imageio_ffmpeg"):
                library_dir = str(executable_path.parents[2])
            else:
                library_dir = str(executable_path.parent)
            if library_dir not in library_dirs:
                library_dirs.append(library_dir)
    for variable in ("DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH"):
        environment.pop(variable, None)
        environment.pop(f"{variable}_ORIG", None)
    if library_dirs:
        environment["DYLD_LIBRARY_PATH"] = os.pathsep.join(library_dirs)
    return environment


def load_manifest_entries(raw_or_path: str) -> list[dict[str, object]]:
    raw = str(raw_or_path or "").strip()
    if not raw:
        return []
    payload = None
    manifest_dir = ""
    try:
        if os.path.isfile(raw):
            manifest_dir = os.path.dirname(os.path.abspath(raw))
            with open(raw, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        else:
            payload = json.loads(raw)
    except Exception as exc:
        logger.warning("Ignoring unreadable manifest %r: %s", raw, exc)
        return []
    base_dir = ""
    if isinstance(payload, dict):
        base_dir = str(payload.get("base_dir") or "").strip()
        payload = payload.get("entries", payload.get("samples"))
    if manifest_dir and base_dir and not os.path.isabs(base_dir):
        base_dir = os.path.normpath(os.path.join(manifest_dir, base_dir))
    if not isinstance(payload, list):
        logger.warning("Ignoring malformed manifest %r: expected list entries", raw)
        return []
    def _resolve_manifest_path(raw_path: object) -> str:
        resolved = str(raw_path or "").strip()
        if not resolved:
            return ""
        if not os.path.isabs(resolved):
            if base_dir:
                resolved = os.path.normpath(os.path.join(base_dir, resolved))
            elif manifest_dir:
                resolved = os.path.normpath(os.path.join(manifest_dir, resolved))
        return resolved

    def _normalize_manifest_entry(entry: dict[str, object]) -> dict[str, object]:
        normalized = dict(entry)
        for key in ("path", "input", "input_path", "source", "source_path"):
            resolved = _resolve_manifest_path(entry.get(key))
            if resolved:
                normalized[key] = resolved
        for key in ("companions", "sidecars"):
            raw_related = entry.get(key)
            if not isinstance(raw_related, list):
                continue
            normalized_related: list[dict[str, object]] = []
            for item in raw_related:
                if isinstance(item, str):
                    item = {"path": item}
                if isinstance(item, dict):
                    normalized_related.append(_normalize_manifest_entry(item))
            normalized[key] = normalized_related
        return normalized

    entries: list[dict[str, object]] = []
    for entry in payload:
        if isinstance(entry, dict):
            entries.append(_normalize_manifest_entry(entry))
    return entries


def manifest_downloads_enabled() -> bool:
    for env_name in (
        "ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS",
        "ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS",
    ):
        raw = os.environ.get(env_name, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
    return False


def manifest_cache_dir_from_env() -> str:
    for env_name in (
        "ALPHA_FIXER_RUNTIME_SAMPLE_CACHE_DIR",
        "ALPHA_FIXER_SAMPLE_CACHE_DIR",
    ):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    return os.path.join(tempfile.gettempdir(), "alpha_fixer_manifest_cache")


def load_manifest_entries_from_env(env_name: str) -> list[dict[str, object]]:
    return load_manifest_entries(os.environ.get(env_name, ""))


def manifest_sample_limit_from_env(
    env_name: str = "ALPHA_FIXER_RUNTIME_SAMPLE_LIMIT",
    *,
    default: int = 0,
    maximum: int = 256,
) -> int:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return max(0, int(default))
    try:
        limit = int(raw)
    except ValueError:
        limit = default
    return max(0, min(int(maximum), int(limit)))


def corpus_roots_from_env(*env_names: str) -> list[str]:
    roots: list[str] = []
    seen: set[str] = set()
    for env_name in env_names:
        raw = os.environ.get(env_name, "")
        if not raw:
            continue
        for part in raw.split(os.pathsep):
            candidate = os.path.abspath(part.strip())
            if candidate and os.path.isdir(candidate) and candidate not in seen:
                seen.add(candidate)
                roots.append(candidate)
    return roots


def iter_corpus_files(
    roots: list[str],
    suffixes: tuple[str, ...],
    *,
    limit: int = 0,
) -> list[str]:
    wanted = tuple(str(suffix or "").lower() for suffix in suffixes if str(suffix or "").strip())
    matches: list[str] = []
    seen: set[str] = set()
    for root in roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in sorted(filenames):
                lower = name.lower()
                if wanted and not any(lower.endswith(suffix) for suffix in wanted):
                    continue
                path = os.path.abspath(os.path.join(dirpath, name))
                if path in seen:
                    continue
                seen.add(path)
                matches.append(path)
                if limit > 0 and len(matches) >= limit:
                    return matches
    return matches


def _limited_entries(entries: list[dict[str, object]], limit: int) -> list[dict[str, object]]:
    if limit <= 0:
        return list(entries)
    return list(entries[:limit])


def manifest_group_check_suffix(label: object) -> str:
    tokens = re.findall(r"[A-Za-z0-9]+", str(label or "").strip().lower())
    return "_".join(token for token in tokens if token) or "group"


def manifest_grouped_entries(
    entries: list[dict[str, object]],
    *keys: str,
) -> list[tuple[str, str, list[dict[str, object]]]]:
    grouped: dict[str, dict[str, object]] = {}
    ordered_suffixes: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        label = ""
        for key in keys:
            candidate = str(entry.get(key) or "").strip()
            if candidate:
                label = candidate
                break
        if not label:
            continue
        suffix = manifest_group_check_suffix(label)
        if suffix not in grouped:
            grouped[suffix] = {"label": label, "entries": []}
            ordered_suffixes.append(suffix)
        grouped[suffix]["entries"].append(entry)
    return [
        (
            suffix,
            str(grouped[suffix].get("label") or suffix),
            list(grouped[suffix].get("entries") or []),
        )
        for suffix in ordered_suffixes
    ]


def manifest_coverage_review(
    entries: list[dict[str, object]],
    required_labels: list[str] | tuple[str, ...] | None = None,
    *keys: str,
) -> dict[str, object]:
    grouped = manifest_grouped_entries(entries, *keys)
    present_labels = [label for _suffix, label, _group_entries in grouped]
    present_suffixes = [suffix for suffix, _label, _group_entries in grouped]
    label_by_suffix = {
        manifest_group_check_suffix(label): label
        for label in present_labels
    }
    normalized_required = [
        str(label or "").strip()
        for label in (required_labels or [])
        if str(label or "").strip()
    ]
    matched_labels: dict[str, str] = {}
    missing_labels: list[str] = []
    for label in normalized_required:
        suffix = manifest_group_check_suffix(label)
        matched = str(label_by_suffix.get(suffix) or "").strip()
        if matched:
            matched_labels[label] = matched
        else:
            missing_labels.append(label)
    return {
        "present_labels": present_labels,
        "present_suffixes": present_suffixes,
        "required_labels": normalized_required,
        "matched_labels": matched_labels,
        "missing_labels": missing_labels,
        "ok": not missing_labels,
    }


def _entry_source_path(entry: dict[str, object]) -> str:
    for key in ("path", "input", "input_path", "source", "source_path"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value
    return ""


def _entry_source_key(entry: dict[str, object]) -> str:
    for key in ("path", "input", "input_path", "source", "source_path"):
        value = str(entry.get(key) or "").strip()
        if value:
            return key
    return "path"


def _entry_tokens(entry: dict[str, object], key: str) -> list[str]:
    tokens = entry.get(key) or []
    if isinstance(tokens, str):
        tokens = [tokens]
    if not isinstance(tokens, list):
        return []
    return [str(token) for token in tokens if str(token).strip()]


def _entry_bool(entry: dict[str, object], key: str, default: bool = False) -> bool:
    value = entry.get(key, default)
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return bool(default)


def _entry_int(entry: dict[str, object], key: str) -> int | None:
    try:
        return int(entry.get(key))
    except Exception as exc:
        logger.warning("Ignoring malformed manifest integer for %s: %r (%s)", key, entry.get(key), exc)
        return None


def _entry_float(entry: dict[str, object], key: str) -> float | None:
    try:
        return float(entry.get(key))
    except Exception as exc:
        logger.warning("Ignoring malformed manifest float for %s: %r (%s)", key, entry.get(key), exc)
        return None


def _entry_size(entry: dict[str, object], key: str) -> tuple[int, int] | None:
    value = entry.get(key)
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return (int(value[0]), int(value[1]))
        except Exception as exc:
            logger.warning("Ignoring malformed manifest size for %s: %r (%s)", key, value, exc)
            return None
    text = str(value or "").strip().lower()
    if "x" in text:
        left, right = text.split("x", 1)
        try:
            return (int(left.strip()), int(right.strip()))
        except Exception as exc:
            logger.warning("Ignoring malformed manifest size for %s: %r (%s)", key, value, exc)
            return None
    if text:
        logger.warning("Ignoring malformed manifest size for %s: %r", key, value)
    return None


def _entry_label(entry: dict[str, object], sample_path: str) -> str:
    parts = [
        str(entry.get("platform") or "").strip(),
        str(entry.get("sample_id") or entry.get("label") or entry.get("name") or "").strip(),
        Path(sample_path).name,
    ]
    return " / ".join(part for part in parts if part)


def render_manifest_payload(entries: list[dict[str, object]], *, base_dir: str = "") -> str:
    payload: dict[str, object] = {"entries": list(entries)}
    if base_dir:
        payload["base_dir"] = base_dir
    return json.dumps(payload, indent=2, sort_keys=True)


def _sample_id_from_path(path: str) -> str:
    name = Path(path).name.lower()
    for suffix in (".umd.iso", ".001.vob", ".vob.001"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    else:
        name = Path(name).stem
    tokens = re.findall(r"[a-z0-9]+", name)
    return "-".join(tokens[:6]) or "sample"


def _path_has_tokens(path: str, *tokens: str) -> bool:
    lower = str(path or "").replace("\\", "/").lower()
    return any(token in lower for token in tokens if token)


def _guess_disc_platform(path: str) -> str:
    lower = str(path or "").replace("\\", "/").lower()
    if any(token in lower for token in ("/psp/", "psp", ".umd", ".pmf")):
        return "PSP"
    if any(token in lower for token in ("/ps1/", "ps1", "playstation1", ".str")):
        return "PS1"
    if any(token in lower for token in ("/ps2/", "ps2", "playstation2", ".pss", ".vob")):
        return "PS2"
    return "Console video"


def _disc_entry_for_path(path: str) -> dict[str, object] | None:
    resolved = os.path.abspath(path)
    lower_name = Path(resolved).name.lower()
    lower_path = resolved.lower()
    ext = Path(resolved).suffix.lower()
    platform = _guess_disc_platform(resolved)
    entry: dict[str, object] = {
        "platform": platform,
        "sample_id": _sample_id_from_path(resolved),
        "path": resolved,
        "required": True,
        "expect": "load_or_explain",
    }
    if lower_name.endswith(".umd.iso") or ext == ".umd":
        entry["group"] = "umd disc image" if lower_name.endswith(".umd.iso") else "raw umd container"
        entry["expect_probe_has_video"] = True
        entry["hint_contains"] = ["Disc-image video inputs are experimental"]
    elif ext == ".iso":
        entry["group"] = "dvd disc image"
        entry["expect_probe_has_video"] = True
        entry["hint_contains"] = ["Disc-image video inputs are experimental"]
    elif ext == ".bin":
        entry["group"] = "bin/cue disc image"
        entry["expect_probe_has_video"] = True
        entry["hint_contains"] = ["Disc-image video inputs are experimental"]
        cue_path = os.path.splitext(resolved)[0] + ".cue"
        if os.path.isfile(cue_path):
            entry["companions"] = [{"path": cue_path}]
    elif ext == ".pmf":
        entry["group"] = "pmf movie asset"
        entry["expect_probe_has_video"] = True
        entry["expect_video_codec_contains"] = ["mpeg"]
    elif ext == ".pss":
        entry["group"] = "pss movie asset"
        entry["expect_probe_has_video"] = True
        entry["expect_video_codec_contains"] = ["mpeg"]
    elif ext == ".str":
        entry["group"] = "str movie asset"
        entry["expect_probe_has_video"] = True
        entry["expect_video_codec_contains"] = ["mpeg"]
    elif ".cue" in lower_path:
        return None
    else:
        return None
    return entry


def _is_segmented_video_name(name: str) -> bool:
    lower = str(name or "").lower()
    return bool(
        re.search(r"\.\d{3}\.[a-z0-9]+$", lower)
        or re.search(r"\.[a-z0-9]+\.\d{3}$", lower)
        or re.search(r"\.\d{3}$", lower)
    )


def _odd_video_entry_for_path(path: str) -> dict[str, object] | None:
    resolved = os.path.abspath(path)
    lower_name = Path(resolved).name.lower()
    ext = Path(resolved).suffix.lower()
    entry: dict[str, object] = {
        "sample_id": _sample_id_from_path(resolved),
        "path": resolved,
        "required": True,
    }
    if ext == ".wma":
        entry.update(
            {
                "platform": "Audio-only",
                "group": "audio-only",
                "expect": "fail",
                "expect_probe_has_video": False,
                "expect_probe_has_audio": True,
                "hint_contains": ["audio but no playable video stream"],
            }
        )
        return entry
    if _is_segmented_video_name(lower_name):
        entry.update(
            {
                "platform": "Segmented video",
                "group": "segmented container",
                "expect": "load_or_explain",
                "hint_contains": ["segmented / multipart video set"],
            }
        )
        return entry
    if ext == ".dat":
        entry.update(
            {
                "platform": "Odd extension",
                "group": "unknown-extension playable video",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
            }
        )
        return entry
    if ext in {".wmv", ".asf"}:
        entry.update(
            {
                "platform": "Windows legacy",
                "group": "legacy container",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
            }
        )
        return entry
    if ext == ".mxf":
        entry.update(
            {
                "platform": "Editorial",
                "group": "odd container",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
            }
        )
        return entry
    if ext == ".mov":
        entry.update(
            {
                "platform": "QuickTime",
                "group": "quicktime edge case",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
            }
        )
        return entry
    if ext == ".avi":
        entry.update(
            {
                "platform": "Legacy index container",
                "group": "legacy index container",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
            }
        )
        return entry
    if ext == ".vob":
        entry.update(
            {
                "platform": "Program stream",
                "group": "program stream",
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
                "expect_video_codec_contains": ["mpeg"],
            }
        )
        return entry
    if ext == ".mkv" and _path_has_tokens(lower_name, "multi", "stream"):
        entry.update(
            {
                "platform": "Matroska",
                "group": "multi-stream container",
                "expect": "load_or_explain",
            }
        )
        return entry
    if ext == ".mkv" and _path_has_tokens(lower_name, "cover", "art", "poster"):
        entry.update(
            {
                "platform": "Matroska",
                "group": "cover-art or attached-picture",
                "expect": "load_or_explain",
                "hint_contains": ["attached-picture/cover-art stream"],
            }
        )
        return entry
    if ext in {".pmf", ".pss", ".str"}:
        entry.update(
            {
                "platform": _guess_disc_platform(resolved),
                "group": {
                    ".pmf": "pmf movie asset",
                    ".pss": "legacy program stream",
                    ".str": "legacy stream",
                }[ext],
                "expect": "load_or_explain",
                "expect_probe_has_video": True,
                "expect_video_codec_contains": ["mpeg"],
            }
        )
        return entry
    return None


def _dds_entry_for_path(path: str) -> dict[str, object] | None:
    resolved = os.path.abspath(path)
    lower = resolved.lower().replace("\\", "/")
    entry: dict[str, object] = {
        "sample_id": _sample_id_from_path(resolved),
        "path": resolved,
        "required": True,
    }
    if any(token in lower for token in ("cubemap", "cube")):
        entry.update({"group": "cubemap", "expect": "fail", "detail_contains": ["cubemap"]})
        return enrich_dds_manifest_entry(entry)
    if "array" in lower:
        entry.update({"group": "array", "expect": "fail", "detail_contains": ["array"]})
        return enrich_dds_manifest_entry(entry)
    if any(token in lower for token in ("volume", "/3d/", "_3d", "-3d")):
        entry.update({"group": "volume", "expect": "fail", "detail_contains": ["volume texture"]})
        return enrich_dds_manifest_entry(entry)
    if "bc6h" in lower:
        entry.update({"group": "BC6H", "expect": "load_or_fail_clearly", "detail_contains": ["BC6H", "ImageMagick/wand"]})
        return enrich_dds_manifest_entry(entry)
    if "bc7" in lower:
        entry.update({"group": "BC7", "expect": "load_or_fail_clearly", "detail_contains": ["BC7", "ImageMagick/wand"]})
        return enrich_dds_manifest_entry(entry)
    if "mip" in lower:
        entry.update({"group": "mipmap", "expect": "load_or_fail_clearly"})
        return enrich_dds_manifest_entry(entry)
    if any(token in lower for token in ("dx10", "dxgi")):
        entry.update({"group": "DX10", "expect": "load_or_fail_clearly"})
        return enrich_dds_manifest_entry(entry)
    return None


def _dds_entry_text(entry: dict[str, object]) -> str:
    parts = [
        str(_entry_source_path(entry) or "").strip(),
        str(entry.get("sample_id") or "").strip(),
        str(entry.get("group") or "").strip(),
        str(entry.get("family") or "").strip(),
        str(entry.get("platform") or "").strip(),
        str(entry.get("notes") or "").strip(),
    ]
    return " ".join(part for part in parts if part).lower().replace("\\", "/")


def _dds_surface_kind(entry: dict[str, object]) -> str:
    lower = _dds_entry_text(entry)
    if any(token in lower for token in ("cubemap", "cube")):
        return "cubemap"
    if "array" in lower:
        return "array"
    if any(token in lower for token in ("volume", "/3d/", "_3d", "-3d")):
        return "volume"
    if "mip" in lower:
        return "mipmap"
    return "2d"


def _dds_decode_policy(entry: dict[str, object]) -> str:
    surface_kind = _dds_surface_kind(entry)
    if surface_kind == "mipmap":
        return "base-level-only"
    if surface_kind in {"cubemap", "array", "volume"}:
        return "fail-clearly"
    lower = _dds_entry_text(entry)
    if any(token in lower for token in ("bc6h", "bc7")):
        return "runtime-dependent"
    if any(token in lower for token in ("dx10", "dxgi")):
        return "load-or-fail-clearly"
    return "direct-2d"


def _dds_export_policy(entry: dict[str, object]) -> str:
    surface_kind = _dds_surface_kind(entry)
    if surface_kind in {"cubemap", "array", "volume"}:
        return "complex-surface-not-supported"
    if surface_kind == "mipmap":
        return "2d-only-no-mipmap-chain"
    return "2d-only"


def _dds_policy_status(entry: dict[str, object]) -> str:
    surface_kind = _dds_surface_kind(entry)
    if surface_kind in {"cubemap", "array", "volume"}:
        return "pending-design"
    if surface_kind == "mipmap":
        return "implemented-with-limits"
    lower = _dds_entry_text(entry)
    if any(token in lower for token in ("bc6h", "bc7")):
        return "runtime-dependent"
    return "implemented"


def enrich_dds_manifest_entry(entry: dict[str, object]) -> dict[str, object]:
    enriched = dict(entry)
    enriched.setdefault("surface_kind", _dds_surface_kind(enriched))
    enriched.setdefault("decode_policy", _dds_decode_policy(enriched))
    enriched.setdefault("export_policy", _dds_export_policy(enriched))
    enriched.setdefault("policy_status", _dds_policy_status(enriched))
    return enriched


def enrich_dds_manifest_entries(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    return [enrich_dds_manifest_entry(entry) if isinstance(entry, dict) else entry for entry in entries]


def discover_private_disc_video_entries(roots: list[str], *, limit: int = 32) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for path in iter_corpus_files(roots, (".iso", ".umd", ".bin", ".pmf", ".pss", ".str"), limit=0):
        entry = _disc_entry_for_path(path)
        if entry is None:
            continue
        entries.append(entry)
        if limit > 0 and len(entries) >= limit:
            break
    return entries


def discover_private_odd_video_entries(roots: list[str], *, limit: int = 32) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for path in iter_corpus_files(
        roots,
        (".pmf", ".pss", ".str", ".vob", ".wmv", ".asf", ".mxf", ".mov", ".avi", ".dat", ".mkv", ".wma"),
        limit=0,
    ):
        entry = _odd_video_entry_for_path(path)
        if entry is None:
            continue
        entries.append(entry)
        if limit > 0 and len(entries) >= limit:
            break
    return entries


def discover_private_dds_entries(roots: list[str], *, limit: int = 32) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for path in iter_corpus_files(roots, (".dds",), limit=0):
        entry = _dds_entry_for_path(path)
        if entry is None:
            continue
        entries.append(entry)
        if limit > 0 and len(entries) >= limit:
            break
    return entries


def build_private_local_manifests_from_env(*, limit: int = 32) -> dict[str, list[dict[str, object]]]:
    video_roots = corpus_roots_from_env(
        "ALPHA_FIXER_REAL_DISC_VIDEO_CORPUS",
        "ALPHA_FIXER_REAL_VIDEO_CORPUS",
        "ALPHA_FIXER_VIDEO_CORPUS_DIR",
    )
    dds_roots = corpus_roots_from_env(
        "ALPHA_FIXER_REAL_DDS_DX10_CORPUS",
        "ALPHA_FIXER_REAL_DDS_CORPUS",
        "ALPHA_FIXER_DDS_CORPUS_DIR",
    )
    return {
        "disc_video": discover_private_disc_video_entries(video_roots, limit=limit),
        "odd_video": discover_private_odd_video_entries(video_roots, limit=limit),
        "dds": discover_private_dds_entries(dds_roots, limit=limit),
    }


def _disc_manifest_group(entry: dict[str, object]) -> str:
    for key in ("group", "platform", "system"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value
    return ""


def _disc_recovery_bucket(note: str) -> str:
    lower = str(note or "").strip().lower()
    if not lower:
        return ""
    if "concat" in lower:
        return "concat"
    if "sidecar" in lower or "cue" in lower:
        return "sidecar"
    if "audio-drop" in lower or "without source audio" in lower:
        return "audio-drop"
    if "still-frame" in lower or "single-frame" in lower:
        return "still-frame"
    if "transcode" in lower:
        return "transcode"
    if "remux" in lower:
        return "remux"
    return "recovery"


def _entry_download_url(entry: dict[str, object]) -> str:
    return str(entry.get("url") or entry.get("download_url") or "").strip()


def _entry_sha256(entry: dict[str, object]) -> str:
    return str(entry.get("sha256") or entry.get("checksum") or "").strip().lower()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_entry_checksum(path: str, entry: dict[str, object]) -> None:
    expected = _entry_sha256(entry)
    if not expected:
        return
    actual = _sha256_file(path)
    if actual.lower() != expected:
        raise ValueError(
            f"{Path(path).name}: sha256 mismatch (expected {expected}, got {actual})"
        )


def _materialized_target_path(
    entry: dict[str, object],
    *,
    cache_dir: str,
) -> str:
    source_path = _entry_source_path(entry)
    explicit_name = str(entry.get("download_name") or "").strip()
    explicit_subdir = str(entry.get("cache_subdir") or "").strip()
    if explicit_name:
        rel_name = explicit_name
    elif source_path:
        rel_name = os.path.basename(source_path)
    else:
        parsed = urlparse(_entry_download_url(entry))
        rel_name = os.path.basename(parsed.path) or "sample.bin"
    target_dir = cache_dir
    if explicit_subdir:
        target_dir = os.path.join(target_dir, explicit_subdir)
    return os.path.join(target_dir, rel_name)


def materialize_manifest_entry(
    entry: dict[str, object],
    *,
    cache_dir: str = "",
    allow_download: bool = False,
    copy_local: bool = False,
    timeout: int = 120,
) -> dict[str, object]:
    normalized = dict(entry)
    source_key = _entry_source_key(normalized)
    source_path = _entry_source_path(normalized)

    def _materialize_related_entries(parent_target_dir: str = "") -> None:
        for key in ("companions", "sidecars"):
            raw_related = normalized.get(key)
            if not isinstance(raw_related, list):
                continue
            materialized_related: list[dict[str, object]] = []
            for item in raw_related:
                if isinstance(item, str):
                    item = {"path": item}
                if not isinstance(item, dict):
                    continue
                related_cache_dir = parent_target_dir or cache_dir or manifest_cache_dir_from_env()
                materialized_related.append(
                    materialize_manifest_entry(
                        item,
                        cache_dir=related_cache_dir,
                        allow_download=allow_download,
                        copy_local=copy_local,
                        timeout=timeout,
                    )
                )
            normalized[key] = materialized_related

    if source_path and os.path.isfile(source_path):
        _verify_entry_checksum(source_path, normalized)
        if not copy_local:
            _materialize_related_entries()
            return normalized
        target_path = _materialized_target_path(
            normalized,
            cache_dir=cache_dir or manifest_cache_dir_from_env(),
        )
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        if os.path.abspath(source_path) != os.path.abspath(target_path):
            shutil.copy2(source_path, target_path)
        normalized[source_key] = target_path
        _materialize_related_entries(os.path.dirname(target_path))
        return normalized
    download_url = _entry_download_url(normalized)
    if not (allow_download and download_url):
        _materialize_related_entries()
        return normalized
    target_path = _materialized_target_path(
        normalized,
        cache_dir=cache_dir or manifest_cache_dir_from_env(),
    )
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    needs_download = True
    if os.path.isfile(target_path):
        try:
            _verify_entry_checksum(target_path, normalized)
        except Exception as exc:
            logger.warning(
                "Replacing stale cached manifest file after checksum failure for %s: %s",
                target_path,
                exc,
            )
        else:
            needs_download = False
    if needs_download:
        request = Request(
            download_url,
            headers={"User-Agent": f"{APP_NAME}/{__version__} manifest-fetch"},
        )
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(target_path), delete=False) as handle:
                temp_path = handle.name
                with urlopen(request, timeout=max(5, int(timeout))) as response:
                    shutil.copyfileobj(response, handle)
            _verify_entry_checksum(temp_path, normalized)
            os.replace(temp_path, target_path)
            temp_path = ""
        finally:
            if temp_path:
                os.remove(temp_path)
    _verify_entry_checksum(target_path, normalized)
    normalized[source_key] = target_path
    _materialize_related_entries(os.path.dirname(target_path))
    return normalized


def materialize_manifest_entries(
    entries: list[dict[str, object]],
    *,
    cache_dir: str = "",
    allow_download: bool = False,
    copy_local: bool = False,
    timeout: int = 120,
) -> list[dict[str, object]]:
    return [
        materialize_manifest_entry(
            entry,
            cache_dir=cache_dir,
            allow_download=allow_download,
            copy_local=copy_local,
            timeout=timeout,
        )
        for entry in entries
    ]


def _manifest_sample_stub(
    entry: dict[str, object],
    sample_path: str,
    *,
    label: str = "",
    expected: str = "",
) -> dict[str, object]:
    result: dict[str, object] = {
        "label": label or _entry_label(entry, sample_path),
        "path": sample_path,
        "sample_id": str(entry.get("sample_id") or "").strip(),
        "expected": expected or str(entry.get("expect") or "").strip().lower(),
    }
    group = str(entry.get("group") or entry.get("family") or "").strip()
    if group:
        result["group"] = group
    platform = str(entry.get("platform") or entry.get("system") or "").strip()
    if platform:
        result["platform"] = platform
    for key in ("surface_kind", "decode_policy", "export_policy", "policy_status"):
        value = str(entry.get(key) or "").strip()
        if value:
            result[key] = value
    return result


def _disc_manifest_report_detail(report: dict[str, object]) -> str:
    group_counts = dict(report.get("group_counts") or {})
    platform_counts = dict(report.get("platform_counts") or {})
    recovery_counts = dict(report.get("recovery_counts") or {})
    detail = (
        f"entries={int(report.get('exercised') or 0)} "
        f"loaded={int(report.get('loaded') or 0)} "
        f"expected_failures={int(report.get('expected_failures') or 0)} "
        f"explained={int(report.get('explained') or 0)} "
        f"missing={int(report.get('missing') or 0)}"
    )
    if group_counts:
        detail += " groups=" + ",".join(f"{name}:{count}" for name, count in sorted(group_counts.items()))
    if platform_counts:
        detail += " platforms=" + ",".join(f"{name}:{count}" for name, count in sorted(platform_counts.items()))
    if recovery_counts:
        detail += " recoveries=" + ",".join(f"{name}:{count}" for name, count in sorted(recovery_counts.items()))
    return detail


def _dds_manifest_report_detail(report: dict[str, object]) -> str:
    group_counts = dict(report.get("group_counts") or {})
    surface_counts = dict(report.get("surface_counts") or {})
    decode_policy_counts = dict(report.get("decode_policy_counts") or {})
    export_policy_counts = dict(report.get("export_policy_counts") or {})
    policy_status_counts = dict(report.get("policy_status_counts") or {})
    detail = (
        f"entries={int(report.get('exercised') or 0)} "
        f"decoded={int(report.get('decoded') or 0)} "
        f"expected_failures={int(report.get('expected_failures') or 0)} "
        f"missing={int(report.get('missing') or 0)}"
    )
    if group_counts:
        detail += " groups=" + ",".join(f"{name}:{count}" for name, count in sorted(group_counts.items()))
    if surface_counts:
        detail += " surfaces=" + ",".join(f"{name}:{count}" for name, count in sorted(surface_counts.items()))
    if decode_policy_counts:
        detail += " decode_policies=" + ",".join(f"{name}:{count}" for name, count in sorted(decode_policy_counts.items()))
    if export_policy_counts:
        detail += " export_policies=" + ",".join(f"{name}:{count}" for name, count in sorted(export_policy_counts.items()))
    if policy_status_counts:
        detail += " policy_status=" + ",".join(f"{name}:{count}" for name, count in sorted(policy_status_counts.items()))
    return detail


def _format_manifest_report_detail(report: dict[str, object]) -> str:
    format_counts = dict(report.get("format_counts") or {})
    detail = (
        f"entries={int(report.get('exercised') or 0)} "
        f"converted={int(report.get('converted') or 0)} "
        f"expected_failures={int(report.get('expected_failures') or 0)} "
        f"missing={int(report.get('missing') or 0)}"
    )
    if format_counts:
        detail += " formats=" + ",".join(f"{name}:{count}" for name, count in sorted(format_counts.items()))
    return detail


def execute_disc_video_manifest_report(
    entries: list[dict[str, object]],
    video_tool,
    *,
    limit: int = 0,
) -> dict[str, object]:
    report: dict[str, object] = {
        "kind": "disc_video",
        "ok": True,
        "detail": "",
        "exercised": 0,
        "loaded": 0,
        "explained": 0,
        "expected_failures": 0,
        "missing": 0,
        "group_counts": {},
        "platform_counts": {},
        "recovery_counts": {},
        "sample_results": [],
    }

    def _fail(result: dict[str, object], stage: str, detail: str) -> dict[str, object]:
        result["status"] = "failed"
        result["stage"] = stage
        result["detail"] = detail
        report["sample_results"].append(result)
        report["ok"] = False
        report["detail"] = detail
        return report

    for raw_entry in _limited_entries(entries, limit):
        try:
            entry = materialize_manifest_entry(
                raw_entry,
                cache_dir=manifest_cache_dir_from_env(),
                allow_download=manifest_downloads_enabled(),
            )
        except Exception as exc:
            logger.warning("Manifest materialization failed during disc-video report for %s: %s", _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or "sample", exc)
            sample_path = _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or ""
            result = _manifest_sample_stub(raw_entry, sample_path, label=Path(sample_path or "sample").name)
            return _fail(result, "materialize", f"manifest materialization failed: {exc}")
        sample_path = _entry_source_path(entry)
        expected = str(entry.get("expect") or "load_or_explain").strip().lower()
        sample_label = _entry_label(entry, sample_path or _entry_source_path(raw_entry) or "sample")
        result = _manifest_sample_stub(entry, sample_path, label=sample_label, expected=expected)
        if not sample_path or not os.path.isfile(sample_path):
            if _entry_bool(entry, "required"):
                return _fail(result, "missing", "required sample missing")
            result["status"] = "missing"
            result["detail"] = "optional sample missing"
            report["sample_results"].append(result)
            report["missing"] = int(report.get("missing") or 0) + 1
            continue
        preferred_video = entry.get("preferred_video_stream_index")
        preferred_audio = entry.get("preferred_audio_stream_index")
        probe = None
        probe_loader = getattr(video_tool, "_probe_media_details", None)
        if callable(probe_loader):
            probe = probe_loader(
                sample_path,
                preferred_video_stream_index=preferred_video,
                preferred_audio_stream_index=preferred_audio,
            )
        clip = video_tool._load_video_clip(
            sample_path,
            preferred_video_stream_index=preferred_video,
            preferred_audio_stream_index=preferred_audio,
        )
        hint = video_tool._video_load_failure_hint(
            sample_path,
            preferred_video_stream_index=preferred_video,
            preferred_audio_stream_index=preferred_audio,
        )
        report["exercised"] = int(report.get("exercised") or 0) + 1
        platform = str(entry.get("platform") or entry.get("system") or "").strip()
        if platform:
            platform_counts = dict(report.get("platform_counts") or {})
            platform_counts[platform] = platform_counts.get(platform, 0) + 1
            report["platform_counts"] = platform_counts
        group = _disc_manifest_group(entry)
        if group:
            group_counts = dict(report.get("group_counts") or {})
            group_counts[group] = group_counts.get(group, 0) + 1
            report["group_counts"] = group_counts
        if expected == "load":
            if clip is None:
                return _fail(result, "load", f"expected load, got failure hint: {hint}")
        elif expected == "fail":
            if clip is not None:
                try:
                    clip.close()
                finally:
                    return _fail(result, "load", "expected failure, but clip loaded")
            result["status"] = "expected_failure"
            result["detail"] = hint or "expected failure"
            report["sample_results"].append(result)
            report["expected_failures"] = int(report.get("expected_failures") or 0) + 1
            continue
        elif clip is None and not str(hint).strip():
            return _fail(result, "hint", "expected load_or_explain, but no clip or hint was produced")
        for token in _entry_tokens(entry, "hint_contains"):
            if token not in hint:
                return _fail(result, "hint", f"missing required hint token: {token}")
        if probe is not None:
            expected_probe_size = _entry_size(entry, "expect_probe_frame_size")
            if expected_probe_size is not None:
                actual_probe_size = (
                    max(0, int(probe.get("width") or 0)),
                    max(0, int(probe.get("height") or 0)),
                )
                if actual_probe_size != expected_probe_size:
                    return _fail(result, "probe", f"expected probed size {expected_probe_size}, got {actual_probe_size}")
            for key, label in (
                ("expect_video_stream_count", "video stream count"),
                ("expect_audio_stream_count", "audio stream count"),
                ("expect_video_stream_index", "selected video stream"),
                ("expect_audio_stream_index", "selected audio stream"),
            ):
                expected_value = _entry_int(entry, key)
                if expected_value is None:
                    continue
                probe_key = {
                    "expect_video_stream_count": "video_stream_count",
                    "expect_audio_stream_count": "audio_stream_count",
                    "expect_video_stream_index": "video_stream_index",
                    "expect_audio_stream_index": "audio_stream_index",
                }[key]
                actual_value = _entry_int(probe, probe_key)
                if actual_value != expected_value:
                    return _fail(result, "probe", f"expected {label} {expected_value}, got {actual_value}")
            for key, probe_key, label in (
                ("expect_probe_has_video", "has_video", "probe video"),
                ("expect_probe_has_audio", "has_audio", "probe audio"),
            ):
                if key not in entry:
                    continue
                expected_value = _entry_bool(entry, key)
                actual_value = bool(probe.get(probe_key))
                if actual_value != expected_value:
                    return _fail(result, "probe", f"expected {label}={expected_value}, got {actual_value}")
            for key, probe_key, label in (
                ("expect_format_name_contains", "format_name", "format"),
                ("expect_video_codec_contains", "video_codec", "video codec"),
                ("expect_audio_codec_contains", "audio_codec", "audio codec"),
            ):
                for token in _entry_tokens(entry, key):
                    if token.lower() not in str(probe.get(probe_key) or "").lower():
                        return _fail(result, "probe", f"missing expected {label} token: {token}")
        if clip is not None:
            try:
                if clip.source_path != sample_path:
                    return _fail(result, "load", "loaded clip lost original source path")
                min_frames = _entry_int(entry, "min_frames")
                if min_frames is not None and int(getattr(clip, "total_frames", 0) or 0) < min_frames:
                    return _fail(result, "load", f"expected at least {min_frames} frames, got {getattr(clip, 'total_frames', 0)}")
                min_duration = _entry_float(entry, "min_duration_seconds")
                if min_duration is not None:
                    fps = max(0.0, float(getattr(clip, "fps", 0.0) or 0.0))
                    duration = (float(getattr(clip, "total_frames", 0) or 0) / fps) if fps > 0 else 0.0
                    if duration + 1e-9 < min_duration:
                        return _fail(result, "load", f"expected duration >= {min_duration}s, got {duration:.3f}s")
                if "expect_has_audio" in entry:
                    expected_audio = _entry_bool(entry, "expect_has_audio")
                    if bool(getattr(clip, "has_audio", False)) != expected_audio:
                        return _fail(result, "load", f"expected has_audio={expected_audio}, got {bool(getattr(clip, 'has_audio', False))}")
                expected_size = _entry_size(entry, "expect_frame_size")
                if expected_size is not None and tuple(getattr(clip, "frame_size", ()) or ()) != expected_size:
                    return _fail(result, "load", f"expected frame size {expected_size}, got {getattr(clip, 'frame_size', None)}")
                if _entry_bool(entry, "require_recovery") and not str(getattr(clip, "load_note", "") or "").strip():
                    return _fail(result, "load", "expected a recovery path, but clip loaded directly")
                for key, source_attr, label in (
                    ("expect_load_note_contains", "load_note", "load note"),
                    ("expect_load_strategy_contains", "load_strategy", "load strategy"),
                ):
                    for token in _entry_tokens(entry, key):
                        if token.lower() not in str(getattr(clip, source_attr, "") or "").lower():
                            return _fail(result, "load", f"missing expected {label} token: {token}")
                for key, attr_name, label in (
                    ("expect_preferred_video_stream_index", "preferred_video_stream_index", "preferred video stream"),
                    ("expect_preferred_audio_stream_index", "preferred_audio_stream_index", "preferred audio stream"),
                ):
                    expected_value = _entry_int(entry, key)
                    if expected_value is None:
                        continue
                    actual_value = _entry_int({key: getattr(clip, attr_name, None)}, key)
                    if actual_value != expected_value:
                        return _fail(result, "load", f"expected {label} {expected_value}, got {actual_value}")
                recovery_note = str(getattr(clip, "load_note", "") or "").strip()
                recovery_bucket = _disc_recovery_bucket(recovery_note)
                if recovery_bucket:
                    recovery_counts = dict(report.get("recovery_counts") or {})
                    recovery_counts[recovery_bucket] = recovery_counts.get(recovery_bucket, 0) + 1
                    report["recovery_counts"] = recovery_counts
                result["status"] = "loaded"
                result["detail"] = f"frames={getattr(clip, 'total_frames', 0)} fps={float(getattr(clip, 'fps', 0.0) or 0.0):.3f}".rstrip("0").rstrip(".")
                if recovery_note:
                    result["load_note"] = recovery_note
                report["sample_results"].append(result)
                report["loaded"] = int(report.get("loaded") or 0) + 1
            finally:
                clip.close()
        else:
            result["status"] = "explained"
            result["detail"] = hint
            report["sample_results"].append(result)
            report["explained"] = int(report.get("explained") or 0) + 1
    if int(report.get("exercised") or 0) == 0:
        report["ok"] = False
        report["detail"] = f"no available samples matched manifest (missing={int(report.get('missing') or 0)})"
        return report
    report["detail"] = _disc_manifest_report_detail(report)
    return report


def execute_disc_video_manifest(
    entries: list[dict[str, object]],
    video_tool,
    *,
    limit: int = 0,
) -> tuple[bool, str]:
    report = execute_disc_video_manifest_report(entries, video_tool, limit=limit)
    return bool(report.get("ok")), str(report.get("detail") or "")


def execute_dds_manifest_report(
    entries: list[dict[str, object]],
    load_dds_raw,
    *,
    limit: int = 0,
) -> dict[str, object]:
    entries = enrich_dds_manifest_entries(entries)
    report: dict[str, object] = {
        "kind": "dds",
        "ok": True,
        "detail": "",
        "exercised": 0,
        "decoded": 0,
        "expected_failures": 0,
        "missing": 0,
        "group_counts": {},
        "surface_counts": {},
        "decode_policy_counts": {},
        "export_policy_counts": {},
        "policy_status_counts": {},
        "sample_results": [],
    }

    def _fail(result: dict[str, object], stage: str, detail: str) -> dict[str, object]:
        result["status"] = "failed"
        result["stage"] = stage
        result["detail"] = detail
        report["sample_results"].append(result)
        report["ok"] = False
        report["detail"] = detail
        return report

    for raw_entry in _limited_entries(entries, limit):
        try:
            entry = materialize_manifest_entry(
                raw_entry,
                cache_dir=manifest_cache_dir_from_env(),
                allow_download=manifest_downloads_enabled(),
            )
        except Exception as exc:
            logger.warning("Manifest materialization failed during DDS report for %s: %s", _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or "sample", exc)
            sample_path = _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or ""
            result = _manifest_sample_stub(raw_entry, sample_path, label=Path(sample_path or "sample").name)
            return _fail(result, "materialize", f"manifest materialization failed: {exc}")
        sample_path = _entry_source_path(entry)
        expected = str(entry.get("expect") or "load_or_fail_clearly").strip().lower()
        sample_label = _entry_label(entry, sample_path or _entry_source_path(raw_entry) or "sample")
        result = _manifest_sample_stub(entry, sample_path, label=sample_label, expected=expected)
        if not sample_path or not os.path.isfile(sample_path):
            if _entry_bool(entry, "required"):
                return _fail(result, "missing", "required sample missing")
            result["status"] = "missing"
            result["detail"] = "optional sample missing"
            report["sample_results"].append(result)
            report["missing"] = int(report.get("missing") or 0) + 1
            continue
        report["exercised"] = int(report.get("exercised") or 0) + 1
        group = str(entry.get("group") or entry.get("platform") or entry.get("family") or "").strip()
        if group:
            group_counts = dict(report.get("group_counts") or {})
            group_counts[group] = group_counts.get(group, 0) + 1
            report["group_counts"] = group_counts
        for report_key, entry_key in (
            ("surface_counts", "surface_kind"),
            ("decode_policy_counts", "decode_policy"),
            ("export_policy_counts", "export_policy"),
            ("policy_status_counts", "policy_status"),
        ):
            value = str(entry.get(entry_key) or "").strip()
            if not value:
                continue
            counts = dict(report.get(report_key) or {})
            counts[value] = counts.get(value, 0) + 1
            report[report_key] = counts
        try:
            img = load_dds_raw(sample_path)
        except Exception as exc:
            detail = str(exc)
            if expected == "load":
                return _fail(result, "decode", f"expected decode, got: {detail}")
            for token in _entry_tokens(entry, "detail_contains"):
                if token.lower() not in detail.lower():
                    return _fail(result, "decode", f"missing DDS failure token: {token}")
            result["status"] = "expected_failure"
            result["detail"] = detail
            report["sample_results"].append(result)
            report["expected_failures"] = int(report.get("expected_failures") or 0) + 1
            continue
        try:
            if img.size[0] <= 0 or img.size[1] <= 0:
                return _fail(result, "decode", f"decoded image had invalid size {img.size}")
            if expected == "fail":
                return _fail(result, "decode", "expected failure, but DDS decoded")
            expected_size = _entry_size(entry, "expect_size")
            if expected_size is not None and tuple(img.size) != expected_size:
                return _fail(result, "decode", f"expected decoded size {expected_size}, got {img.size}")
            result["status"] = "decoded"
            result["detail"] = f"size={img.size}"
            report["sample_results"].append(result)
            report["decoded"] = int(report.get("decoded") or 0) + 1
        finally:
            img.close()
    if int(report.get("exercised") or 0) == 0:
        report["ok"] = False
        report["detail"] = f"no available samples matched manifest (missing={int(report.get('missing') or 0)})"
        return report
    report["detail"] = _dds_manifest_report_detail(report)
    return report


def execute_dds_manifest(
    entries: list[dict[str, object]],
    load_dds_raw,
    *,
    limit: int = 0,
) -> tuple[bool, str]:
    report = execute_dds_manifest_report(entries, load_dds_raw, limit=limit)
    return bool(report.get("ok")), str(report.get("detail") or "")


def execute_format_matrix_manifest_report(
    entries: list[dict[str, object]],
    *,
    convert_file,
    load_dds,
    image_module,
    output_formats: dict[str, str],
    tmpdir: str,
    limit: int = 0,
) -> dict[str, object]:
    report: dict[str, object] = {
        "kind": "format_matrix",
        "ok": True,
        "detail": "",
        "exercised": 0,
        "converted": 0,
        "expected_failures": 0,
        "missing": 0,
        "format_counts": {},
        "sample_results": [],
    }

    def _fail(result: dict[str, object], stage: str, detail: str) -> dict[str, object]:
        result["status"] = "failed"
        result["stage"] = stage
        result["detail"] = detail
        report["sample_results"].append(result)
        report["ok"] = False
        report["detail"] = detail
        return report

    for index, raw_entry in enumerate(_limited_entries(entries, limit), start=1):
        try:
            entry = materialize_manifest_entry(
                raw_entry,
                cache_dir=manifest_cache_dir_from_env(),
                allow_download=manifest_downloads_enabled(),
            )
        except Exception as exc:
            logger.warning("Manifest materialization failed during format-matrix report for %s: %s", _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or "sample", exc)
            sample_path = _entry_source_path(raw_entry) or _entry_download_url(raw_entry) or ""
            result = _manifest_sample_stub(raw_entry, sample_path, label=Path(sample_path or "sample").name)
            return _fail(result, "materialize", f"manifest materialization failed: {exc}")
        input_path = _entry_source_path(entry)
        target_format = str(entry.get("target_format") or entry.get("output_format") or entry.get("format") or "").strip().upper()
        result = _manifest_sample_stub(
            entry,
            input_path,
            label=_entry_label(entry, input_path or _entry_source_path(raw_entry) or "sample"),
            expected=str(entry.get("expect") or "convert").strip().lower(),
        )
        if target_format:
            result["target_format"] = target_format
        if not input_path or not os.path.isfile(input_path):
            result["status"] = "missing"
            result["detail"] = "sample missing"
            report["sample_results"].append(result)
            report["missing"] = int(report.get("missing") or 0) + 1
            continue
        if not target_format:
            return _fail(result, "manifest", f"{Path(input_path).name}: manifest entry missing target_format/output_format")
        output_ext = str(entry.get("output_ext") or output_formats.get(target_format) or "").strip()
        if not output_ext:
            return _fail(result, "manifest", f"{Path(input_path).name}: unsupported target format {target_format}")
        quality = int(entry.get("quality") or 90)
        keep_metadata = bool(entry.get("keep_metadata"))
        dds_variant = str(entry.get("dds_variant") or "auto")
        resize = entry.get("resize")
        if isinstance(resize, list):
            resize = tuple(resize)
        if resize is not None and not isinstance(resize, tuple):
            return _fail(result, "manifest", f"{Path(input_path).name}: invalid resize value {resize!r}")
        expected = str(entry.get("expect") or "convert").strip().lower()
        result["expected"] = expected
        output_path = os.path.join(tmpdir, f"matrix_{index}{output_ext}")
        report["exercised"] = int(report.get("exercised") or 0) + 1
        format_counts = dict(report.get("format_counts") or {})
        format_counts[target_format] = format_counts.get(target_format, 0) + 1
        report["format_counts"] = format_counts
        try:
            result_path = convert_file(
                input_path,
                output_path,
                target_format,
                quality=quality,
                resize=resize,
                keep_metadata=keep_metadata,
                dds_variant=dds_variant,
            )
        except Exception as exc:
            detail = str(exc)
            if expected == "fail":
                for token in _entry_tokens(entry, "detail_contains"):
                    if token.lower() not in detail.lower():
                        return _fail(result, "convert", f"{Path(input_path).name}: missing conversion failure token: {token}")
                result["status"] = "expected_failure"
                result["detail"] = detail
                report["sample_results"].append(result)
                report["expected_failures"] = int(report.get("expected_failures") or 0) + 1
                continue
            return _fail(result, "convert", f"{Path(input_path).name}: conversion to {target_format} failed: {detail}")
        if expected == "fail":
            return _fail(result, "convert", f"{Path(input_path).name}: expected failure, but conversion to {target_format} succeeded")
        result_text = str(result_path)
        if not os.path.isfile(result_text) or os.path.getsize(result_text) <= 0:
            return _fail(result, "convert", f"{Path(input_path).name}: conversion to {target_format} produced no output file")
        if output_ext.lower() == ".dds":
            img = load_dds(result_text)
            try:
                if img.size[0] <= 0 or img.size[1] <= 0:
                    return _fail(result, "verify", f"{Path(input_path).name}: DDS output had invalid size {img.size}")
            finally:
                img.close()
        elif output_ext.lower() not in {".xnb", ".tim", ".svg"}:
            with image_module.open(result_text) as img:
                img.load()
                if img.size[0] <= 0 or img.size[1] <= 0:
                    return _fail(result, "verify", f"{Path(input_path).name}: converted image had invalid size {img.size}")
                actual_format = str(getattr(img, "format", "") or "").upper()
                expected_format = {
                    "JPG": "JPEG",
                    "TIF": "TIFF",
                    "JP2": "JPEG2000",
                }.get(target_format, target_format)
                if actual_format != expected_format:
                    return _fail(
                        result,
                        "verify",
                        f"{Path(input_path).name}: expected {expected_format} output, got {actual_format or 'unknown format'}",
                    )
        result["status"] = "converted"
        result["detail"] = f"output={target_format}"
        report["sample_results"].append(result)
        report["converted"] = int(report.get("converted") or 0) + 1
    if int(report.get("exercised") or 0) == 0:
        report["ok"] = False
        report["detail"] = f"no available samples matched manifest (missing={int(report.get('missing') or 0)})"
        return report
    report["detail"] = _format_manifest_report_detail(report)
    return report


def execute_format_matrix_manifest(
    entries: list[dict[str, object]],
    *,
    convert_file,
    load_dds,
    image_module,
    output_formats: dict[str, str],
    tmpdir: str,
    limit: int = 0,
) -> tuple[bool, str]:
    report = execute_format_matrix_manifest_report(
        entries,
        convert_file=convert_file,
        load_dds=load_dds,
        image_module=image_module,
        output_formats=output_formats,
        tmpdir=tmpdir,
        limit=limit,
    )
    return bool(report.get("ok")), str(report.get("detail") or "")
