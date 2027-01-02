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
from src.ui.atlas_details import render_details


def _encoded(image):
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")


def _layers(size):
    x = np.arange(size[0], dtype=np.uint32)[None, :]
    y = np.arange(size[1], dtype=np.uint32)[:, None]
    with Image.fromarray(((x * 7 + y * 3) % 256).astype("uint8")) as first:
        with Image.fromarray(((x * 2 + y * 11) % 256).astype("uint8")) as second:
            mask, depth = _encoded(first), _encoded(second)
    return [
        dict(kind="highlight", strength=67, visible=True, mask=mask, depth_map=depth,
             color=[210, 170, 90], opacity=71, blend_mode="screen", softness=2,
             azimuth=35, elevation=25, ambient=15),
        dict(kind="shadow", strength=53, visible=True, mask=depth, depth_map=mask,
             color=[30, 60, 110], opacity=86, blend_mode="multiply",
             azimuth=210, elevation=55, ambient=20),
    ]


def _track_documents(monkeypatch):
    created = []

    class TrackedDocument(TileDocument):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(shading, "TileDocument", TrackedDocument)
    return created


def _assert_closed(documents):
    assert documents
    for doc in documents:
        assert doc._closed
        assert not os.path.exists(doc.path)


def test_tiled_materialization_renders_identically_and_releases_masks(monkeypatch):
    size = (520, 515)
    layers = _layers(size)
    original = copy.deepcopy(layers)
    documents = _track_documents(monkeypatch)
    decoded_images = []
    tracking = False
    for name in ("_decode_mask", "_decode_depth_map"):
        decoder = getattr(shading, name)

        def tracked(*args, decoder=decoder):
            if tracking:
                for previous in decoded_images:
                    with pytest.raises(ValueError):
                        previous.getpixel((0, 0))
            image = decoder(*args)
            if tracking:
                decoded_images.append(image)
            return image

        monkeypatch.setattr(shading, name, tracked)

    rgba = np.empty((size[1], size[0], 4), dtype="uint8")
    rgba[:, :, :3] = (70, 120, 160)
    rgba[:, :, 3] = 137
    rgba[10, 10, 3] = 0
    regions = [
        dict(x=0, y=0, width=520, height=515, locked=False),
        dict(x=250, y=250, width=30, height=30, locked=True),
    ]
    with Image.fromarray(rgba) as base, TileDocument.from_image(base) as tiled_base:
        with shading.materialize_shading_layers(layers, size) as pillow_layers:
            with render_details(base, regions, [], shading_layers=pillow_layers) as expected:
                # The default path owns its Pillow images until its context exits.
                tracking = True
                with shading.materialize_shading_layers(layers, size, tiled=True) as tiled_layers:
                    assert len(documents) == 4
                    assert len(decoded_images) == 4
                    assert all(doc.mode == "L" and doc.cache_bytes == 0 for doc in documents)
                    for plain, tiled in zip(pillow_layers, tiled_layers):
                        for key in ("mask", "depth_map"):
                            assert tiled[key].tobytes() == plain[key].tobytes()
                    with render_details(tiled_base, regions, [], shading_layers=tiled_layers) as actual:
                        assert actual.tobytes() == expected.tobytes()
                        assert actual.getpixel((255, 255)) == base.getpixel((255, 255))
                        assert actual.getpixel((10, 10)) == base.getpixel((10, 10))
    _assert_closed(documents)
    assert layers == original


def test_invalid_later_layer_checks_earlier_png_and_releases_documents(monkeypatch):
    size = (8, 8)
    layers = _layers(size)
    documents = _track_documents(monkeypatch)
    layers[1]["strength"] = 101
    with pytest.raises(ValueError, match="Invalid shading layer"):
        with shading.materialize_shading_layers(layers, size, tiled=True):
            pytest.fail("invalid layers must not be yielded")
    _assert_closed(documents)

    broken = _layers(size)
    broken[0]["mask"] = base64.b64encode(b"\x89PNG\r\n\x1a\nbroken").decode()
    broken[1]["strength"] = 101
    with pytest.raises(ValueError, match="Invalid embedded shading mask"):
        with shading.materialize_shading_layers(broken, size, tiled=True):
            pytest.fail("corrupt PNG must not be yielded")
    broken = _layers(size)
    broken[0]["depth_map"] = base64.b64encode(b"\x89PNG\r\n\x1a\nbroken").decode()
    broken[1]["strength"] = 101
    with pytest.raises(ValueError, match="Invalid embedded shading depth map"):
        with shading.materialize_shading_layers(broken, size, tiled=True):
            pytest.fail("corrupt PNG must not be yielded")
    _assert_closed(documents)


def test_cancellation_during_second_document_releases_everything(monkeypatch):
    size = (520, 515)
    documents = _track_documents(monkeypatch)
    calls = 0

    def cancel():
        nonlocal calls
        calls += 1
        return len(documents) >= 2 and calls > 20

    with pytest.raises(AtlasProcessingCancelled):
        with shading.materialize_shading_layers(_layers(size), size, tiled=True,
                                                cancel_check=cancel):
            pytest.fail("cancelled layers must not be yielded")
    assert len(documents) == 2
    _assert_closed(documents)


def test_context_exception_and_validation_limits_close_documents(monkeypatch):
    layers = _layers((8, 8))
    documents = _track_documents(monkeypatch)
    with pytest.raises(RuntimeError, match="renderer"):
        with shading.materialize_shading_layers(layers, (8, 8), tiled=True):
            raise RuntimeError("renderer")
    _assert_closed(documents)

    with pytest.raises(ValueError):
        with shading.materialize_shading_layers(layers, (4097, 4096), tiled=True):
            pass
    monkeypatch.setattr(shading, "MAX_TOTAL_MASK_PIXELS", 64)
    with pytest.raises(ValueError, match="pixel budget"):
        with shading.materialize_shading_layers(layers, (8, 8), tiled=True):
            pass
    _assert_closed(documents)


@pytest.mark.parametrize("tiled", [False, True])
def test_each_embedded_png_decoded_once_and_cancel_checked(monkeypatch, tiled):
    layers = _layers((8, 8))
    count = []
    for name in ("_decode_mask", "_decode_depth_map"):
        decoder = getattr(shading, name)

        def tracked(*args, decoder=decoder):
            count.append(1)
            return decoder(*args)

        monkeypatch.setattr(shading, name, tracked)
    with shading.materialize_shading_layers(layers, (8, 8), tiled=tiled):
        assert len(count) == 4
    with pytest.raises(AtlasProcessingCancelled):
        with shading.materialize_shading_layers(layers, (8, 8), tiled=tiled,
                                                cancel_check=lambda: True):
            pytest.fail("cancelled layers must not be yielded")
    with pytest.raises(ValueError, match="cancel_check"):
        with shading.materialize_shading_layers([], (8, 8), tiled=tiled, cancel_check=1):
            pass
