import base64
import copy
import io
import os

import numpy as np
import pytest
from PIL import Image

from src.core.atlas_document import TileDocument
from src.core.atlas_processing import AtlasProcessingCancelled
from src.core import texture_atlas_shading_layers as shading
from src.core.texture_atlas_shading import paint_height_map, render_shading_layers


def test_tiled_large_unmasked_layers_are_opt_in_and_keep_resource_limits():
    size = (8192, 8192)
    layers = [{"kind": "highlight", "strength": 30, "visible": True}]
    before = copy.deepcopy(layers)
    with pytest.raises(ValueError):
        shading.validate_shading_layers(layers, size)
    with pytest.raises(ValueError):
        with shading.materialize_shading_layers(layers, size):
            pass
    assert shading.validate_shading_layers(layers, size, tiled=True) == layers
    with shading.materialize_shading_layers(layers, size, tiled=True) as ready:
        assert ready[0]["mask"] is None and ready[0]["depth_map"] is None
    assert layers == before
    for field in ("mask", "depth_map"):
        with pytest.raises(ValueError, match="pixel limit"):
            with shading.materialize_shading_layers(
                    [{**layers[0], field: "not-an-image"}], size, tiled=True):
                pass
    with pytest.raises(ValueError):
        shading.validate_shading_layers(layers, (8193, 1), tiled=True)


def test_document_depth_serialization_round_trip_and_alpha():
    values = np.arange(33 * 20, dtype=np.uint16).reshape(20, 33).astype("uint8")
    with Image.fromarray(values) as original, TileDocument.from_image(
            original, tile_size=8, cache_bytes=0) as document:
        with paint_height_map(document, [(7, 5), (10, 5)], mode="raise",
                              size=4, strength=40) as edited:
            encoded = shading.encode_shading_depth_map(edited)
            with Image.open(io.BytesIO(base64.b64decode(encoded))) as loaded:
                assert loaded.mode == "L"
                assert loaded.tobytes() == edited.tobytes()
            layers = [{"kind": "highlight", "strength": 70, "visible": True,
                       "depth_map": encoded}]
            assert shading.validate_shading_layers(layers, original.size) == layers
            with shading.materialize_shading_layers(layers, original.size, tiled=True) as ready:
                with Image.new("RGBA", original.size, (60, 70, 80, 127)) as base:
                    base.putpixel((0, 0), (12, 34, 56, 0))
                    with TileDocument.from_image(base) as tiled_base:
                        with render_shading_layers(tiled_base, ready) as result:
                            with result.to_image() as rendered:
                                assert rendered.getpixel((0, 0)) == (12, 34, 56, 0)
                                with base.getchannel("A") as a, rendered.getchannel("A") as b:
                                    assert a.tobytes() == b.tobytes()
        assert document.tobytes() == original.tobytes()


def test_document_encoding_cancellation_and_budget_release_snapshot(monkeypatch):
    with TileDocument((24, 24), mode="L", tile_size=8) as document:
        snapshots = []
        copy_document = document.copy

        def capture_snapshot(**kwargs):
            snapshot = copy_document(**kwargs)
            snapshots.append(snapshot)
            return snapshot

        monkeypatch.setattr(document, "copy", capture_snapshot)
        checks = 0

        def cancel():
            nonlocal checks
            if snapshots:
                checks += 1
            return checks > 4

        with pytest.raises(AtlasProcessingCancelled):
            shading.encode_shading_depth_map(document, cancel_check=cancel)
        assert snapshots and snapshots[0]._closed and not os.path.exists(snapshots[0].path)
        assert not document._closed

        monkeypatch.setattr(shading, "MAX_TOTAL_DEPTH_MAP_BASE64_BYTES", 40)
        with pytest.raises(ValueError, match="project size budget"):
            shading.encode_shading_depth_map(document)
        assert snapshots[-1]._closed and not os.path.exists(snapshots[-1].path)


def test_document_encoding_uses_a_consistent_snapshot(monkeypatch):
    with TileDocument((8, 8), mode="L", tile_size=4) as document:
        with Image.new("L", document.size, 42) as initial:
            document.paste(initial, (0, 0))
        original_chunk = shading._chunk
        edited = False

        def mutate_after_snapshot(stream, kind, data):
            nonlocal edited
            if kind == b"IHDR" and not edited:
                with Image.new("L", document.size, 200) as new:
                    document.paste(new, (0, 0))
                edited = True
            original_chunk(stream, kind, data)

        monkeypatch.setattr(shading, "_chunk", mutate_after_snapshot)
        encoded = shading.encode_shading_depth_map(document)
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as loaded:
            assert loaded.getpixel((0, 0)) == 42
        assert document.getpixel((0, 0)) == 200


def test_document_encoding_preserves_legacy_size_and_mode_limits():
    with TileDocument((4097, 4096), mode="L") as oversized:
        with pytest.raises(ValueError):
            shading.encode_shading_depth_map(oversized)
    with TileDocument((8, 8), mode="RGBA") as rgba:
        with pytest.raises(ValueError):
            shading.encode_shading_depth_map(rgba)
