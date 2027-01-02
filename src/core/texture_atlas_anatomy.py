"""Offline, editable body-layout landmark templates for Atlas Builder."""
from __future__ import annotations

import json
import math
import os

from .atomic_output import staged_output_path

BODY_LAYOUT_FORMAT = "formatomancer-atlas-body-layout"
BODY_LAYOUT_VERSION = 1
MAX_BODY_LAYOUT_BYTES = 32 * 1024
MAX_BODY_LAYOUT_LANDMARKS = 32
MAX_BODY_LAYOUT_NAME = 80
MAX_LANDMARK_NAME = 64
BODY_LAYOUT_KINDS = ("realistic", "stylized", "nonhuman", "custom")

_DEFAULT_LANDMARKS = {
    "realistic": [
        ("Crown", 0.50, 0.04), ("Chin", 0.50, 0.17),
        ("Neck", 0.50, 0.22), ("Left shoulder", 0.34, 0.25),
        ("Right shoulder", 0.66, 0.25), ("Chest", 0.50, 0.32),
        ("Left elbow", 0.21, 0.40), ("Right elbow", 0.79, 0.40),
        ("Waist", 0.50, 0.49), ("Left wrist", 0.11, 0.52),
        ("Right wrist", 0.89, 0.52), ("Left hip", 0.43, 0.56),
        ("Right hip", 0.57, 0.56), ("Left knee", 0.43, 0.75),
        ("Right knee", 0.57, 0.75), ("Left ankle", 0.43, 0.94),
        ("Right ankle", 0.57, 0.94),
    ],
    "stylized": [
        ("Crown", 0.50, 0.02), ("Chin", 0.50, 0.20),
        ("Neck", 0.50, 0.24), ("Left shoulder", 0.33, 0.29),
        ("Right shoulder", 0.67, 0.29), ("Chest", 0.50, 0.37),
        ("Left elbow", 0.19, 0.44), ("Right elbow", 0.81, 0.44),
        ("Waist", 0.50, 0.54), ("Left wrist", 0.08, 0.58),
        ("Right wrist", 0.92, 0.58), ("Left hip", 0.42, 0.60),
        ("Right hip", 0.58, 0.60), ("Left knee", 0.42, 0.79),
        ("Right knee", 0.58, 0.79), ("Left ankle", 0.42, 0.96),
        ("Right ankle", 0.58, 0.96),
    ],
    "nonhuman": [
        ("Head", 0.73, 0.22), ("Muzzle", 0.88, 0.29),
        ("Neck", 0.62, 0.31), ("Shoulder", 0.52, 0.37),
        ("Foreleg left", 0.53, 0.65), ("Foreleg right", 0.64, 0.66),
        ("Back", 0.38, 0.33), ("Torso", 0.35, 0.45),
        ("Hindquarter", 0.17, 0.43), ("Hindleg left", 0.13, 0.68),
        ("Hindleg right", 0.24, 0.69), ("Tail root", 0.07, 0.38),
    ],
}


def _finite_normalized(value):
    return (
        type(value) in (int, float) and not isinstance(value, bool)
        and math.isfinite(value) and 0 <= value <= 1
    )


def validate_body_layout(document):
    """Validate and normalize a bounded named landmark layout."""
    if (type(document) is not dict
            or set(document) != {"format", "version", "name", "kind", "landmarks"}
            or document["format"] != BODY_LAYOUT_FORMAT
            or type(document["version"]) is not int
            or document["version"] != BODY_LAYOUT_VERSION):
        raise ValueError("Invalid body-layout template")
    name, kind, landmarks = (
        document["name"], document["kind"], document["landmarks"],
    )
    if (type(name) is not str or not 1 <= len(name.strip()) <= MAX_BODY_LAYOUT_NAME
            or type(kind) is not str or kind not in BODY_LAYOUT_KINDS
            or type(landmarks) is not list
            or len(landmarks) > MAX_BODY_LAYOUT_LANDMARKS):
        raise ValueError("Invalid body-layout template fields")
    normalized = []
    seen = set()
    for landmark in landmarks:
        if (type(landmark) is not dict or set(landmark) != {"name", "x", "y"}
                or type(landmark["name"]) is not str
                or not 1 <= len(landmark["name"].strip()) <= MAX_LANDMARK_NAME
                or not _finite_normalized(landmark["x"])
                or not _finite_normalized(landmark["y"])):
            raise ValueError("Invalid anatomical landmark")
        landmark_name = landmark["name"].strip()
        identity = landmark_name.casefold()
        if identity in seen:
            raise ValueError("Anatomical landmark names must be unique")
        seen.add(identity)
        normalized.append({
            "name": landmark_name,
            "x": float(landmark["x"]),
            "y": float(landmark["y"]),
        })
    return {
        "format": BODY_LAYOUT_FORMAT,
        "version": BODY_LAYOUT_VERSION,
        "name": name.strip(),
        "kind": kind,
        "landmarks": normalized,
    }


def default_body_layout(kind):
    """Return an editable starter layout for a broad anatomy style."""
    if type(kind) is not str or kind not in _DEFAULT_LANDMARKS:
        raise ValueError("Unknown body-layout starter")
    return validate_body_layout({
        "format": BODY_LAYOUT_FORMAT,
        "version": BODY_LAYOUT_VERSION,
        "name": {
            "realistic": "Realistic human",
            "stylized": "Stylized character",
            "nonhuman": "Nonhuman character",
        }[kind],
        "kind": kind,
        "landmarks": [
            {"name": name, "x": x, "y": y}
            for name, x, y in _DEFAULT_LANDMARKS[kind]
        ],
    })


def save_body_layout_template(path, document):
    """Write a reusable offline body-layout template atomically."""
    normalized = validate_body_layout(document)
    payload = json.dumps(
        normalized, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    if len(payload) > MAX_BODY_LAYOUT_BYTES:
        raise ValueError("Body-layout template is too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def load_body_layout_template(path):
    """Load a bounded offline template and reject duplicate JSON fields."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_BODY_LAYOUT_BYTES + 1)
    if len(payload) > MAX_BODY_LAYOUT_BYTES:
        raise ValueError("Body-layout template is too large")

    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate body-layout template field")
            result[key] = value
        return result

    try:
        document = json.loads(payload, object_pairs_hook=unique_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid body-layout template JSON") from error
    return validate_body_layout(document)
