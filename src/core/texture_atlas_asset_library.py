"""Bounded, portable offline assets shared by Atlas Builder workflows."""
from __future__ import annotations

import base64
import binascii
import io
import json
import os
from pathlib import Path
import uuid

from PIL import Image

from .atomic_output import staged_output_path

ASSET_LIBRARY_FORMAT = "formatomancer-atlas-asset-library"
ASSET_LIBRARY_VERSION = 1
ASSET_TYPES = (
    "material", "complexion", "detail", "fabric", "brush", "mask", "anatomy",
)
MAX_ASSETS = 256
MAX_ASSET_BYTES = 8 * 1024 * 1024
MAX_LIBRARY_BYTES = 32 * 1024 * 1024
MAX_ASSET_NAME = 80
MAX_ASSET_CATEGORY = 48
MAX_THUMBNAIL_BYTES = 48 * 1024


def empty_asset_library() -> dict:
    return {
        "format": ASSET_LIBRARY_FORMAT,
        "version": ASSET_LIBRARY_VERSION,
        "assets": [],
    }


def _unique_json_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate Atlas asset-library JSON field")
        result[key] = value
    return result


def _compact_json(value) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise ValueError("Atlas asset data must be finite JSON") from error


def validate_asset(record: object) -> dict:
    """Validate one portable asset, including bounded embedded payloads."""
    if (type(record) is not dict
            or set(record) != {
                "id", "type", "name", "category", "favorite", "thumbnail", "data",
            }):
        raise ValueError("Invalid Atlas asset record")
    try:
        identity = uuid.UUID(record["id"])
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("Invalid Atlas asset identifier") from error
    if str(identity) != record["id"]:
        raise ValueError("Invalid Atlas asset identifier")
    kind = record["type"]
    name = record["name"]
    category = record["category"]
    favorite = record["favorite"]
    thumbnail = record["thumbnail"]
    data = record["data"]
    if (type(kind) is not str or kind not in ASSET_TYPES
            or type(name) is not str or not 1 <= len(name.strip()) <= MAX_ASSET_NAME
            or type(category) is not str or len(category.strip()) > MAX_ASSET_CATEGORY
            or type(favorite) is not bool or type(thumbnail) is not str
            or type(data) is not dict):
        raise ValueError("Invalid Atlas asset fields")
    payload = _compact_json(data)
    if len(payload) > MAX_ASSET_BYTES:
        raise ValueError("Atlas asset payload is too large")
    if thumbnail:
        try:
            image_bytes = base64.b64decode(thumbnail, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("Invalid Atlas asset thumbnail") from error
        if len(image_bytes) > MAX_THUMBNAIL_BYTES:
            raise ValueError("Atlas asset thumbnail is too large")
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                if (image.format != "PNG" or not 1 <= image.width <= 128
                        or not 1 <= image.height <= 128):
                    raise ValueError("Atlas asset thumbnail must be a small PNG")
                image.verify()
        except (Image.DecompressionBombError, OSError, ValueError) as error:
            raise ValueError("Invalid Atlas asset thumbnail") from error
    normalized = {
        "id": str(identity),
        "type": kind,
        "name": name.strip(),
        "category": category.strip(),
        "favorite": favorite,
        "thumbnail": thumbnail,
        "data": data,
    }
    if len(_compact_json(normalized)) > MAX_ASSET_BYTES:
        raise ValueError("Atlas asset record is too large")
    return normalized


def validate_asset_library(document: object) -> dict:
    if (type(document) is not dict
            or set(document) != {"format", "version", "assets"}
            or document["format"] != ASSET_LIBRARY_FORMAT
            or type(document["version"]) is not int
            or document["version"] != ASSET_LIBRARY_VERSION
            or type(document["assets"]) is not list
            or len(document["assets"]) > MAX_ASSETS):
        raise ValueError("Invalid Atlas asset library")
    assets = []
    identifiers = set()
    for record in document["assets"]:
        asset = validate_asset(record)
        if asset["id"] in identifiers:
            raise ValueError("Duplicate Atlas asset identifier")
        identifiers.add(asset["id"])
        assets.append(asset)
    normalized = {
        "format": ASSET_LIBRARY_FORMAT,
        "version": ASSET_LIBRARY_VERSION,
        "assets": assets,
    }
    if len(_compact_json(normalized)) > MAX_LIBRARY_BYTES:
        raise ValueError("Atlas asset library is too large")
    return normalized


def create_asset(kind, name, data, *, category="", thumbnail="", favorite=False):
    return validate_asset({
        "id": str(uuid.uuid4()),
        "type": kind,
        "name": name,
        "category": category,
        "favorite": favorite,
        "thumbnail": thumbnail,
        "data": data,
    })


def filter_assets(
        assets, *, query="", kind=None, category=None, favorites_only=False):
    """Return matching assets without modifying the catalog."""
    if type(query) is not str or type(favorites_only) is not bool:
        raise ValueError("Invalid Atlas asset search")
    needle = query.strip().casefold()
    result = []
    for asset in assets:
        if kind not in (None, "all", asset.get("type")):
            continue
        if category not in (None, "", "all", asset.get("category")):
            continue
        if favorites_only and not asset.get("favorite", False):
            continue
        searchable = " ".join((
            asset.get("name", ""), asset.get("category", ""),
            asset.get("type", ""),
        )).casefold()
        if needle and needle not in searchable:
            continue
        result.append(asset)
    return result


def load_asset_library(path) -> dict:
    path = Path(path)
    if not path.exists():
        return empty_asset_library()
    with open(path, "rb") as stream:
        payload = stream.read(MAX_LIBRARY_BYTES + 1)
    if len(payload) > MAX_LIBRARY_BYTES:
        raise ValueError("Atlas asset library is too large")
    try:
        document = json.loads(payload, object_pairs_hook=_unique_json_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid Atlas asset library JSON") from error
    return validate_asset_library(document)


def save_asset_library(path, document) -> None:
    normalized = validate_asset_library(document)
    payload = _compact_json(normalized)
    if len(payload) > MAX_LIBRARY_BYTES:
        raise ValueError("Atlas asset library is too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())


def load_asset_export(path) -> dict:
    """Read one portable asset envelope from an offline JSON file."""
    with open(path, "rb") as stream:
        payload = stream.read(MAX_ASSET_BYTES + 1)
    if len(payload) > MAX_ASSET_BYTES:
        raise ValueError("Atlas asset export is too large")
    try:
        document = json.loads(payload, object_pairs_hook=_unique_json_fields)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid Atlas asset export JSON") from error
    if (type(document) is not dict
            or set(document) != {"format", "version", "asset"}
            or document["format"] != ASSET_LIBRARY_FORMAT
            or type(document["version"]) is not int
            or document["version"] != ASSET_LIBRARY_VERSION):
        raise ValueError("Invalid Atlas asset export")
    return validate_asset(document["asset"])


def save_asset_export(path, record) -> None:
    asset = validate_asset(record)
    payload = _compact_json({
        "format": ASSET_LIBRARY_FORMAT,
        "version": ASSET_LIBRARY_VERSION,
        "asset": asset,
    })
    if len(payload) > MAX_ASSET_BYTES:
        raise ValueError("Atlas asset export is too large")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
