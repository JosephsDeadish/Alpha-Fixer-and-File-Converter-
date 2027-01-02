"""Equivalence and bounded-allocation checks for tile-backed rendering."""
from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest

from src.core.atlas_document import TileDocument
from src.core.atlas_processing import AtlasProcessingCancelled
from src.core.atlas_protection import build_locked_region_mask
from src.core.texture_atlas_shading import (
    directional_lighting_mask, height_to_normal_map, paint_height_map,
    render_shading_layers,
)
from src.ui import atlas_details


def _assert_equal(image, document):
    assert image.size == document.size
    for y in range(0, image.height, 117):
        box = (0, y, image.width, min(image.height, y + 117))
        with image.crop(box) as expected, document.crop(box) as actual:
            assert actual.tobytes() == expected.tobytes()


def test_document_shading_depth_and_masks_match_pillow():
    rng = np.random.default_rng(31)
    with Image.fromarray(rng.integers(0, 256, (535, 517, 4), dtype=np.uint8)) as base:
        with Image.fromarray(rng.integers(0, 256, (535, 517), dtype=np.uint8)) as height:
            with base.getchannel("A") as alpha, Image.new("L", base.size, 193) as permit:
                with (TileDocument.from_image(base) as doc,
                      TileDocument.from_image(height) as depth,
                      TileDocument.from_image(alpha) as opacity,
                      TileDocument.from_image(permit) as mask):
                    with directional_lighting_mask(height, azimuth=27, elevation=36) as expected:
                        with directional_lighting_mask(depth, azimuth=27, elevation=36) as actual:
                            _assert_equal(expected, actual)
                    with height_to_normal_map(height, alpha) as expected:
                        with height_to_normal_map(depth, opacity) as actual:
                            _assert_equal(expected, actual)
                    settings = dict(mode="smooth", size=24, strength=150)
                    with paint_height_map(height, [(250, 255), (280, 290)], **settings) as expected:
                        with paint_height_map(depth, [(250, 255), (280, 290)], **settings) as actual:
                            _assert_equal(expected, actual)
                    layers = [dict(
                        kind="highlight", strength=43, visible=True, softness=7,
                        depth_map=height, mask=permit, blend_mode="screen",
                    )]
                    tiled = [dict(layers[0], depth_map=depth, mask=mask)]
                    with render_shading_layers(base, layers, permitted_mask=permit) as expected:
                        with render_shading_layers(doc, tiled, permitted_mask=mask) as actual:
                            _assert_equal(expected, actual)
                    _assert_equal(base, doc)


@pytest.mark.parametrize("polygon", [False, True])
def test_document_details_and_shading_keep_protection_and_alpha(tmp_path, polygon):
    path = tmp_path / "detail.png"
    with Image.new("RGBA", (530, 450), (217, 68, 39, 173)) as texture:
        texture.save(path)
    first = atlas_details.import_layer(path)
    first.update(x=10, y=5, feather=3, blend_mode="multiply")
    second = dict(first, x=100, y=120, opacity=43, blend_mode="screen")
    regions = [
        dict(name="editable", x=0, y=0, width=620, height=580, locked=False),
        dict(name="protected", x=255, y=250, width=40, height=40, locked=True),
    ]
    if polygon:
        regions[0]["points"] = [[0, 0], [619, 20], [600, 579], [5, 550]]
    shading = [dict(kind="shadow", strength=12, visible=True)]
    with Image.new("RGBA", (620, 580), (117, 84, 29, 139)) as base:
        base.putpixel((260, 260), (19, 28, 37, 0))
        with TileDocument.from_image(base) as doc:
            with atlas_details.render_details(base, regions, [first, second],
                                               shading_layers=shading) as expected:
                with atlas_details.render_details(doc, regions, [first, second],
                                                   shading_layers=shading) as actual:
                    _assert_equal(expected, actual)
            _assert_equal(base, doc)


def test_document_render_cancellation_does_not_mutate_input():
    with Image.new("RGBA", (600, 530), (17, 38, 95, 61)) as image:
        with TileDocument.from_image(image) as doc:
            calls = 0

            def cancel():
                nonlocal calls
                calls += 1
                return calls > 5

            with pytest.raises(AtlasProcessingCancelled):
                render_shading_layers(
                    doc, [dict(kind="highlight", strength=31, visible=True)],
                    cancel_check=cancel,
                )
            _assert_equal(image, doc)


def test_8k_document_depth_render_never_allocates_full_pillow_image():
    original = Image.new
    allocated = []

    def bounded(mode, size, *args, **kwargs):
        allocated.append(size[0] * size[1])
        assert size[0] * size[1] <= 514 * 514
        return original(mode, size, *args, **kwargs)

    with TileDocument((8192, 8192), "L") as depth:
        with patch("PIL.Image.new", side_effect=bounded):
            with directional_lighting_mask(depth, azimuth=0, elevation=90) as light:
                with light.crop((255, 255, 258, 258)) as sample:
                    assert sample.tobytes() == b"\xff" * 9
        assert allocated


def test_8k_document_details_keep_full_size_protected_alpha_and_limits(tmp_path):
    path = tmp_path / "detail.png"
    with Image.new("RGBA", (21, 19), (219, 87, 61, 137)) as texture:
        texture.save(path)
    detail = atlas_details.import_layer(path)
    detail.update(x=250, y=250)
    regions = [
        dict(name="UV", x=0, y=0, width=8192, height=8192, locked=False),
        dict(name="locked", x=255, y=255, width=2, height=2, locked=True),
    ]
    with TileDocument((8192, 8192)) as document:
        with Image.new("RGBA", (21, 19), (40, 50, 60, 128)) as base:
            document.paste(base, (250, 250))
        with atlas_details.render_details(document, regions, [detail]) as result:
            assert result.size == document.size
            assert result.getpixel((255, 255)) == (40, 50, 60, 128)
            assert result.getpixel((254, 255)) != (40, 50, 60, 128)
            assert result.getpixel((254, 255))[3] == 128
            assert result.getpixel((0, 0)) == (0, 0, 0, 0)
        with pytest.raises(ValueError):
            build_locked_region_mask(document.size, regions)
        with pytest.raises(ValueError):
            build_locked_region_mask(document.size, regions, tiled_document=True)
