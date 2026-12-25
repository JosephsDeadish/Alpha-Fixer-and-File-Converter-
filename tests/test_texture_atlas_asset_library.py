import base64
import io
import json
from copy import deepcopy

import pytest
from PIL import Image

from src.core.texture_atlas_asset_library import (
    ASSET_LIBRARY_FORMAT, ASSET_LIBRARY_VERSION, MAX_ASSETS,
    create_asset, empty_asset_library, filter_assets, load_asset_export,
    load_asset_library, save_asset_export, save_asset_library,
    validate_asset, validate_asset_library,
)


def test_asset_library_search_categories_favorites_and_roundtrip(tmp_path):
    wood = create_asset(
        "fabric", "Oak planks", {"mapping": {"direction": 90}},
        category="Wood", favorite=True,
    )
    cloth = create_asset(
        "fabric", "Blue weave", {"mapping": {"direction": 0}},
        category="Cloth",
    )
    catalog = empty_asset_library()
    catalog["assets"] = [wood, cloth]
    path = tmp_path / "assets.json"

    save_asset_library(path, catalog)
    restored = load_asset_library(path)

    assert restored["format"] == ASSET_LIBRARY_FORMAT
    assert restored["version"] == ASSET_LIBRARY_VERSION
    assert [item["name"] for item in filter_assets(
        restored["assets"], query="OAK", kind="fabric", category="Wood",
    )] == ["Oak planks"]
    assert [item["name"] for item in filter_assets(
        restored["assets"], favorites_only=True,
    )] == ["Oak planks"]
    assert filter_assets(
        restored["assets"], query="brush", favorites_only=True,
    ) == []


def test_asset_export_is_portable_and_preserves_metadata(tmp_path):
    asset = create_asset(
        "complexion", "Warm", {"color": [190, 130, 105], "strength": 75},
        category="Skin", favorite=True,
    )
    path = tmp_path / "warm.atlas-asset.json"

    save_asset_export(path, asset)

    assert load_asset_export(path) == asset


def test_asset_validation_rejects_unknown_kinds_duplicate_ids_and_bad_thumbnails():
    good = create_asset("brush", "Soft heal", {"size": 16})
    unknown = deepcopy(good)
    unknown["type"] = "unknown"
    with pytest.raises(ValueError):
        validate_asset(unknown)
    invalid_thumbnail = deepcopy(good)
    invalid_thumbnail["thumbnail"] = "not base64"
    with pytest.raises(ValueError, match="thumbnail"):
        validate_asset(invalid_thumbnail)
    duplicate = empty_asset_library()
    duplicate["assets"] = [good, deepcopy(good)]
    with pytest.raises(ValueError, match="Duplicate"):
        validate_asset_library(duplicate)


def test_asset_thumbnail_must_be_a_small_png():
    with io.BytesIO() as buffer:
        Image.new("RGB", (129, 8), (1, 2, 3)).save(buffer, format="PNG")
        oversized = base64.b64encode(buffer.getvalue()).decode("ascii")
    asset = create_asset("detail", "Scar", {"image": "embedded"})
    asset["thumbnail"] = oversized
    with pytest.raises(ValueError, match="thumbnail"):
        validate_asset(asset)


def test_library_rejects_oversized_and_duplicate_json_fields(tmp_path):
    too_many = empty_asset_library()
    too_many["assets"] = [
        create_asset("brush", f"Brush {index}", {"size": index})
        for index in range(MAX_ASSETS + 1)
    ]
    with pytest.raises(ValueError, match="Invalid Atlas asset library"):
        validate_asset_library(too_many)

    path = tmp_path / "duplicate.json"
    path.write_text(
        '{"format":"formatomancer-atlas-asset-library",'
        '"format":"formatomancer-atlas-asset-library",'
        '"version":1,"assets":[]}'
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_asset_library(path)

    path.write_text(json.dumps({
        "format": ASSET_LIBRARY_FORMAT,
        "version": ASSET_LIBRARY_VERSION,
        "assets": [],
    }))
    assert load_asset_library(path)["assets"] == []
