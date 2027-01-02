"""Versioned, reference-only JSON projects for the standalone material dialog.

Schema v1: ``schema``, ``version``, ``sources`` (first/second, each with path,
integer [x, y] origin and [x, y, width, height] region), ``material`` path,
and ``controls``. Source ``masks`` (region/protected paths or null) and
``live_preview`` are optional in v1, defaulting to no masks and true.
All v1 controls are required except optional repeat factors and ``fit_mode``,
which default to 1 and ``cover`` respectively for older v1 projects; unknown
fields and versions are rejected.
Relative asset paths are resolved from the project directory, never the cwd.
Projects contain references, not embedded images or generated output.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from .continuous_material_options import validate_contain_transform

SCHEMA = "formatomancer.continuous-material"
VERSION = 1
MAX_PROJECT_BYTES = 64 * 1024

REPEAT_CONTROLS = {"repeat_x", "repeat_y"}
OPTIONAL_CONTROLS = REPEAT_CONTROLS | {"fit_mode"}
INTEGER_CONTROLS = {"offset_x", "offset_y"} | REPEAT_CONTROLS
BOOLEAN_CONTROLS = {"preserve_shading", "mirror_x", "mirror_y"}
NUMBER_RANGES = {
    "scale": (0.05, 16),
    "rotation": (-3600, 3600),
    "offset_x": (-1_000_000, 1_000_000),
    "offset_y": (-1_000_000, 1_000_000),
    "repeat_x": (1, 32),
    "repeat_y": (1, 32),
    "opacity": (0, 1),
    "variation": (0, 1),
    "direction": (-3600, 3600),
    "bend_x": (-1, 1),
    "bend_y": (-1, 1),
}


def _fields(value, required, optional, name):
    if (type(value) is not dict or not required <= value.keys()
            or value.keys() - required - optional):
        raise ValueError(f"Invalid {name} fields")


def _path(value, name):
    if type(value) is not str or not value or len(value) > 4096 or "\0" in value:
        raise ValueError(f"Invalid {name} file reference")


def validate_project(data):
    """Validate without coercion or clamping; return normalized optional fields."""
    _fields(data, {"schema", "version", "sources", "material", "controls"},
            {"live_preview"}, "project")
    if data["schema"] != SCHEMA:
        raise ValueError("Not a continuous-material project")
    if type(data["version"]) is not int or data["version"] != VERSION:
        raise ValueError(f"Unsupported continuous-material project version: {data['version']}")
    _path(data["material"], "material")
    _fields(data["sources"], {"first", "second"}, set(), "sources")
    sources = {}
    for slot, source in data["sources"].items():
        _fields(source, {"path", "origin", "region"}, {"masks"}, f"{slot} source")
        _path(source["path"], f"{slot} source")
        for key, count in (("origin", 2), ("region", 4)):
            values = source[key]
            if (type(values) is not list or len(values) != count
                    or any(type(value) is not int for value in values)):
                raise ValueError(f"Invalid {slot} {key}: expected {count} integers")
        if any(not -1_000_000 <= value <= 1_000_000 for value in source["origin"]):
            raise ValueError(f"{slot} origin exceeds the coordinate limit")
        x, y, width, height = source["region"]
        if x < 0 or y < 0 or width < 1 or height < 1:
            raise ValueError(f"Invalid {slot} region dimensions")
        masks = source.get("masks", {"region": None, "protected": None})
        _fields(masks, {"region", "protected"}, set(), f"{slot} masks")
        for kind, path in masks.items():
            if path is not None:
                _path(path, f"{slot} {kind} mask")
        sources[slot] = {**source, "masks": dict(masks)}
    controls = dict(data["controls"]) if type(data["controls"]) is dict else data["controls"]
    required_controls = (
        set(NUMBER_RANGES) - REPEAT_CONTROLS | BOOLEAN_CONTROLS | {"mapping"}
    )
    _fields(controls, required_controls, OPTIONAL_CONTROLS, "mapping controls")
    controls.setdefault("repeat_x", 1)
    controls.setdefault("repeat_y", 1)
    controls.setdefault("fit_mode", "cover")
    if controls["mapping"] not in ("repeat", "fit"):
        raise ValueError("Invalid mapping mode")
    if controls["fit_mode"] not in ("cover", "contain", "stretch"):
        raise ValueError("Invalid fit mode")
    for name in BOOLEAN_CONTROLS:
        if type(controls[name]) is not bool:
            raise ValueError(f"Invalid {name}: expected a boolean")
    for name, (minimum, maximum) in NUMBER_RANGES.items():
        value = controls[name]
        allowed = (int,) if name in INTEGER_CONTROLS else (int, float)
        if (type(value) not in allowed or not minimum <= value <= maximum
                or not math.isfinite(value)):
            raise ValueError(f"Invalid {name}: expected a number in [{minimum}, {maximum}]")
        if name not in INTEGER_CONTROLS and abs(value * 100 - round(value * 100)) > 1e-7:
            raise ValueError(f"Invalid {name}: at most two decimal places are supported")
    validate_contain_transform(
        repeat=controls["mapping"] == "repeat",
        fit_mode=controls["fit_mode"],
        rotation=controls["rotation"],
        direction=controls["direction"],
        offset=(controls["offset_x"], controls["offset_y"]),
        bend=(controls["bend_x"], controls["bend_y"]),
    )
    live = data.get("live_preview", True)
    if type(live) is not bool:
        raise ValueError("Invalid live_preview: expected a boolean")
    return {**data, "sources": sources, "controls": controls, "live_preview": live}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate project field: {key}")
        result[key] = value
    return result


def read_project(path):
    """Bound the input before JSON decoding, rejecting ambiguous JSON."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_PROJECT_BYTES + 1)
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError(f"Project exceeds the {MAX_PROJECT_BYTES:,}-byte limit")
    try:
        data = json.loads(payload, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid project JSON: {exc}") from exc
    return validate_project(data)


def asset_path(reference, project_path):
    path = Path(reference)
    return path if path.is_absolute() else Path(project_path).absolute().parent / path


def portable_reference(path, project_path):
    """Use relative references where the filesystem permits them."""
    try:
        return os.path.relpath(Path(path).absolute(), Path(project_path).absolute().parent)
    except ValueError:  # Different Windows drives.
        return str(Path(path).absolute())
