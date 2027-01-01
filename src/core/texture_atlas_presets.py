"""Validation and persistence helpers for reusable atlas material presets."""
from __future__ import annotations

import json
import math
import os

from .atomic_output import staged_output_path


MATERIAL_PRESETS_SETTING = "texture_atlas_material_presets"
COMPLEXION_PRESETS_SETTING = "texture_atlas_complexion_presets"
MAX_MATERIAL_PRESETS = 100
MAX_PRESET_NAME_LENGTH = 80
MAX_LANDMARK_TEMPLATE_BYTES = 16 * 1024


def normalize_complexion_presets(raw: object) -> list[dict]:
    """Load bounded, uniquely named complexion controls from settings."""
    if isinstance(raw, str):
        if len(raw) > 128_000:
            return []
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, RecursionError):
            return []
    if type(raw) is not list:
        return []
    presets = []
    names = set()
    for record in raw[:MAX_MATERIAL_PRESETS]:
        if type(record) is not dict:
            continue
        name, color = record.get("name"), record.get("color")
        strength = record.get("strength")
        shading = record.get("preserve_shading")
        if (type(name) is not str or not name.strip()
                or len(name) > MAX_PRESET_NAME_LENGTH
                or name.strip().casefold() in names
                or type(color) is not list or len(color) != 3
                or any(type(value) is not int or not 0 <= value <= 255
                       for value in color)
                or type(strength) is not int or not 0 <= strength <= 100
                or type(shading) is not bool):
            continue
        name = name.strip()
        names.add(name.casefold())
        presets.append({
            "name": name, "color": list(color), "strength": strength,
            "preserve_shading": shading,
        })
    return presets


def save_complexion_presets(settings_manager, presets: list[dict]) -> None:
    if settings_manager is None:
        return
    settings_manager.set(
        COMPLEXION_PRESETS_SETTING,
        json.dumps(presets, allow_nan=False),
    )
    sync = getattr(settings_manager, "sync", None)
    if callable(sync):
        sync()


def _validate_landmark_template(document):
    from .texture_atlas import _material_perspective_transform

    if (type(document) is not dict
            or set(document) != {"format", "version", "points"}
            or document["format"] != "formatomancer-atlas-perspective-template"
            or type(document["version"]) is not int or document["version"] != 1):
        raise ValueError("Invalid perspective landmark template")
    points = document["points"]
    if (type(points) is not list or len(points) != 4
            or any(type(point) is not list or len(point) != 2
                   or any(type(value) not in (int, float)
                          or not _finite_number(value) or not 0 <= value <= 1
                          for value in point)
                   for point in points)):
        raise ValueError("Invalid perspective landmark template points")
    _material_perspective_transform(tuple(tuple(point) for point in points))
    return tuple(tuple(float(value) for value in point) for point in points)


def save_landmark_template(path, points):
    document = {
        "format": "formatomancer-atlas-perspective-template",
        "version": 1,
        "points": [list(point) for point in points],
    }
    _validate_landmark_template(document)
    payload = json.dumps(document, allow_nan=False, separators=(",", ":")).encode("utf-8")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def load_landmark_template(path):
    with open(path, "rb") as stream:
        payload = stream.read(MAX_LANDMARK_TEMPLATE_BYTES + 1)
    if len(payload) > MAX_LANDMARK_TEMPLATE_BYTES:
        raise ValueError("Perspective landmark template is too large")

    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate perspective template field")
            result[key] = value
        return result

    try:
        document = json.loads(payload, object_pairs_hook=unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid perspective landmark template JSON") from error
    return _validate_landmark_template(document)

MATERIAL_PRESET_DEFAULTS = {
    "material_opacity": 100,
    "material_scale": 1.0,
    "material_rotation": 0.0,
    "material_offset_x": 0,
    "material_offset_y": 0,
    "material_repeat": True,
    "material_repeat_x": 1,
    "material_repeat_y": 1,
    "material_shading": True,
    "material_neutralize_shading": False,
    "material_mapping": "planar",
    "material_direction": 0.0,
    "material_bend_x": 0.0,
    "material_bend_y": 0.0,
    "material_variation": 0.0,
    "material_radial_center_x": 50.0,
    "material_radial_center_y": 50.0,
    "material_radial_radius": 100.0,
    "material_radial_aspect": 100.0,
    "material_radial_seam_width": 4,
    "material_mirror_x": False,
    "material_mirror_y": False,
    "material_custom_points": False,
    "material_points": [[0.0, 0.0] for _ in range(4)],
    "material_mesh_custom": False,
    "material_mesh_points": [[1/3, 1/3], [2/3, 1/3], [1/3, 2/3], [2/3, 2/3]],
    "material_mesh_rows": 4,
    "material_mesh_columns": 4,
    "material_mesh_resolution": 4,
    "material_sampling_mesh_points": [
        [x / 3, y / 3] for y in range(4) for x in range(4)
    ],
    "material_sampling_mesh_pins": [
        y in (0, 3) and x in (0, 3)
        for y in range(4) for x in range(4)
    ],
    "material_interior_handles": [],
}

_INTEGER_RANGES = {
    "material_opacity": (0, 100),
    "material_offset_x": (-8192, 8192),
    "material_offset_y": (-8192, 8192),
    "material_repeat_x": (1, 32),
    "material_repeat_y": (1, 32),
    "material_radial_seam_width": (0, 64),
}
_FLOAT_RANGES = {
    "material_scale": (0.05, 16),
    "material_rotation": (-180, 180),
    "material_direction": (-180, 180),
    "material_bend_x": (-100, 100),
    "material_bend_y": (-100, 100),
    "material_variation": (0, 1),
    "material_radial_center_x": (0, 100),
    "material_radial_center_y": (0, 100),
    "material_radial_radius": (5, 400),
    "material_radial_aspect": (10, 1000),
}
_BOOLEAN_KEYS = {
    "material_repeat",
    "material_shading",
    "material_neutralize_shading",
    "material_mirror_x",
    "material_mirror_y",
    "material_custom_points",
    "material_mesh_custom",
}
_MESH_RESOLUTION_RANGES = {
    "material_mesh_rows": (2, 16),
    "material_mesh_columns": (2, 16),
    "material_mesh_resolution": (2, 16),
}


def _finite_number(value: object) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_material_settings(settings: object) -> dict:
    """Return a complete settings snapshot, rejecting malformed values."""
    if type(settings) is not dict:
        raise ValueError("Material preset settings must be an object")

    validated = dict(MATERIAL_PRESET_DEFAULTS)
    for key, (minimum, maximum) in _INTEGER_RANGES.items():
        if key not in settings:
            continue
        value = settings[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"Invalid material preset setting: {key}")
        validated[key] = value

    for key, (minimum, maximum) in _FLOAT_RANGES.items():
        if key not in settings:
            continue
        value = settings[key]
        if (type(value) not in (int, float) or not _finite_number(value)
                or not minimum <= value <= maximum):
            raise ValueError(f"Invalid material preset setting: {key}")
        validated[key] = float(value)

    mapping = settings.get("material_mapping", validated["material_mapping"])
    if mapping not in ("planar", "radial", "perspective", "mesh", "silhouette_mesh"):
        raise ValueError("Invalid material preset setting: material_mapping")
    validated["material_mapping"] = mapping

    for key in _BOOLEAN_KEYS:
        if key not in settings:
            continue
        if type(settings[key]) is not bool:
            raise ValueError(f"Invalid material preset setting: {key}")
        validated[key] = settings[key]

    for key, (minimum, maximum) in _MESH_RESOLUTION_RANGES.items():
        if key not in settings:
            continue
        value = settings[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"Invalid material preset setting: {key}")
        validated[key] = value
    if ("material_mesh_resolution" in settings
            and "material_mesh_rows" not in settings
            and "material_mesh_columns" not in settings):
        validated["material_mesh_rows"] = validated["material_mesh_resolution"]
        validated["material_mesh_columns"] = validated["material_mesh_resolution"]

    points = settings.get("material_points", validated["material_points"])
    if (type(points) is not list or len(points) != 4
            or any(type(point) is not list or len(point) != 2 for point in points)
            or any(type(value) not in (int, float) or not _finite_number(value)
                   or not -8192 <= value <= 8192
                   for point in points for value in point)):
        raise ValueError("Invalid material preset setting: material_points")
    validated["material_points"] = [
        [float(value) for value in point] for point in points
    ]
    points = settings.get("material_mesh_points", validated["material_mesh_points"])
    if type(points) is not list or len(points) > 256:
        raise ValueError("Invalid material preset setting: material_mesh_points")
    nested = (
        all(type(row) in (list, tuple) for row in points)
        and bool(points)
        and all(
            type(value) in (list, tuple)
            for row in points
            for value in row
        )
    )
    if nested:
        if (not 2 <= len(points) <= 16
                or any(type(row) not in (list, tuple)
                                   or len(row) != len(points[0]) or not 2 <= len(row) <= 16
                                   for row in points)):
            raise ValueError("Invalid material preset setting: material_mesh_points")
        rows = validated["material_mesh_rows"]
        columns = validated["material_mesh_columns"]
        if len(points) != rows or len(points[0]) != columns:
            raise ValueError("Invalid material preset setting: material_mesh_points")
        candidates = [point for row in points for point in row]
    else:
        if (any(type(point) not in (list, tuple) or len(point) != 2
                for point in points)):
            raise ValueError("Invalid material preset setting: material_mesh_points")
        rows = validated["material_mesh_rows"]
        columns = validated["material_mesh_columns"]
        if len(points) not in ((rows - 2) * (columns - 2), rows * columns):
            raise ValueError("Invalid material preset setting: material_mesh_points")
        candidates = points
    if (any(type(point) not in (list, tuple) or len(point) != 2 for point in candidates)
            or any(type(value) not in (int, float) or not 0 <= value <= 1
           or not _finite_number(value)
           for point in candidates for value in point)):
        raise ValueError("Invalid material preset setting: material_mesh_points")
    validated["material_mesh_points"] = (
        [[[float(v) for v in point] for point in row] for row in points]
        if nested else [[float(v) for v in point] for point in points]
    )

    rows = validated["material_mesh_rows"]
    columns = validated["material_mesh_columns"]
    default_sampling = [
        [x / (columns - 1), y / (rows - 1)]
        for y in range(rows) for x in range(columns)
    ]
    sampling_points = settings.get(
        "material_sampling_mesh_points", default_sampling
    )
    if (type(sampling_points) not in (list, tuple)
            or len(sampling_points) not in (rows * columns, rows)):
        raise ValueError("Invalid material preset setting: material_sampling_mesh_points")
    if len(sampling_points) == rows and sampling_points and all(
        type(row) in (list, tuple) and len(row) == columns
        and all(type(point) in (list, tuple) and len(point) == 2 for point in row)
        for row in sampling_points
    ):
        sampling_points = [
            point for row in sampling_points for point in row
        ]
    if (len(sampling_points) != rows * columns
            or any(type(point) not in (list, tuple) or len(point) != 2
                   or any(type(value) not in (int, float)
                          or isinstance(value, bool) or not _finite_number(value)
                          or not 0 <= value <= 1 for value in point)
                   for point in sampling_points)):
        raise ValueError("Invalid material preset setting: material_sampling_mesh_points")
    normalized_sampling = [
        [float(value) for value in point] for point in sampling_points
    ]
    try:
        from .texture_atlas import validate_material_sampling_mesh

        validate_material_sampling_mesh(normalized_sampling, rows, columns)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(
            "Invalid material preset setting: material_sampling_mesh_points"
        ) from error
    validated["material_sampling_mesh_points"] = normalized_sampling

    default_pins = [
        y in (0, rows - 1) and x in (0, columns - 1)
        for y in range(rows) for x in range(columns)
    ]
    pins = settings.get("material_sampling_mesh_pins", default_pins)
    if (type(pins) not in (list, tuple) or len(pins) != rows * columns
            or any(type(value) is not bool for value in pins)):
        raise ValueError("Invalid material preset setting: material_sampling_mesh_pins")
    if any(not pins[index] for index in (
        0, columns - 1, (rows - 1) * columns, rows * columns - 1,
    )):
        raise ValueError("Sampling mesh corners must remain pinned")
    validated["material_sampling_mesh_pins"] = list(pins)
    interior_handles = settings.get("material_interior_handles", [])
    if type(interior_handles) not in (list, tuple) or len(interior_handles) > 256:
        raise ValueError("Invalid material preset setting: material_interior_handles")
    normalized_handles = []
    for item in interior_handles:
        if (type(item) not in (list, tuple) or len(item) != 6
                or any(type(value) not in (int, float) or isinstance(value, bool)
                       or not _finite_number(value) for value in item[:5])
                or not all(0 <= value <= 1 for value in item[:4])
                or not 0 <= item[4] <= 100 or type(item[5]) is not bool):
            raise ValueError("Invalid material preset setting: material_interior_handles")
        normalized_handles.append([
            float(value) for value in item[:5]
        ] + [item[5]])
    validated["material_interior_handles"] = normalized_handles
    return validated


def normalize_material_presets(raw: object) -> list[dict]:
    """Load valid saved records, ignoring malformed and duplicate entries."""
    if isinstance(raw, str):
        if len(raw) > 512_000:
            return []
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, RecursionError):
            return []
    if type(raw) is not list:
        return []

    records = []
    names = set()
    for record in raw[:MAX_MATERIAL_PRESETS]:
        if type(record) is not dict:
            continue
        name = record.get("name")
        if (type(name) is not str or not name.strip()
                or len(name) > MAX_PRESET_NAME_LENGTH):
            continue
        key = name.strip().casefold()
        if key in names:
            continue
        try:
            settings = validate_material_settings(record.get("settings"))
        except (TypeError, ValueError, OverflowError):
            continue
        records.append({"name": name.strip(), "settings": settings})
        names.add(key)
    return records


def save_material_presets(settings_manager, presets: list[dict]) -> None:
    """Persist a validated preset list when a settings manager is available."""
    if settings_manager is None:
        return
    settings_manager.set(MATERIAL_PRESETS_SETTING, json.dumps(presets, allow_nan=False))
    sync = getattr(settings_manager, "sync", None)
    if callable(sync):
        sync()
