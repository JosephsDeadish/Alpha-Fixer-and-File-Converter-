from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw

from src.core.atlas_processing import (
    AtlasProcessingCancelled, iter_tiles,
)
from src.ui import atlas_details
from src.ui.texture_atlas_builder import _AtlasExportWorker


def test_tile_traversal_covers_offset_bounds_with_clipped_halo():
    tiles = list(iter_tiles((7, 11, 19, 20), tile_size=5, halo=2))
    assert tiles[0] == ((7, 11, 12, 16), (7, 11, 14, 18))
    assert tiles[-1] == ((17, 16, 19, 20), (15, 14, 19, 20))
    coverage = np.zeros((9, 12), dtype=np.uint8)
    for (left, top, right, bottom), _expanded in tiles:
        coverage[top - 11:bottom - 11, left - 7:right - 7] += 1
    assert np.all(coverage == 1)


@pytest.mark.parametrize("kwargs", [
    {"box": (0, 0, -1, 1)}, {"box": (0, 0, 1, 1), "tile_size": 0},
    {"box": (0, 0, 1, 1), "tile_size": True},
    {"box": (0, 0, 1, 1), "halo": -1},
    {"box": (0, 0, 1, 1), "cancel_check": 1},
])
def test_invalid_tile_traversal(kwargs):
    with pytest.raises(ValueError):
        list(iter_tiles(**kwargs))


@pytest.mark.parametrize("blend_mode", ["normal", "multiply", "screen", "add"])
def test_tiled_details_match_full_box_with_feather_alpha_and_protection(
        tmp_path, blend_mode):
    width, height = 1000, 780
    yy, xx = np.mgrid[:height, :width]
    original = np.empty((height, width, 4), dtype=np.uint8)
    original[:, :, 0] = xx % 251
    original[:, :, 1] = yy % 251
    original[:, :, 2] = (xx + yy) % 251
    original[:, :, 3] = (xx * 3 + yy * 5) % 256
    reference = np.empty((height, width, 4), dtype=np.uint8)
    reference[:, :, 0] = (xx * 7) % 256
    reference[:, :, 1] = (yy * 3) % 256
    reference[:, :, 2] = (xx + yy * 2) % 256
    reference[:, :, 3] = (xx + yy) % 256
    path = tmp_path / "detail.png"
    with Image.fromarray(reference, "RGBA") as image:
        image.save(path)
    layer = atlas_details.import_layer(path)
    layer.update(feather=9, opacity=73, blend_mode=blend_mode)
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).ellipse((17, 13, 973, 760), fill=255)
    layer["mask_png"] = atlas_details._encode_png(mask)
    mask.close()
    regions = [
        {"x": 0, "y": 0, "width": width, "height": height, "locked": False},
        {"x": 510, "y": 375, "width": 8, "height": 20, "locked": True},
    ]
    with Image.fromarray(original, "RGBA") as base:
        with atlas_details.render_details(base, regions, [layer]) as tiled:
            with atlas_details.render_details(
                    base, regions, [layer], shading_layers=[]) as full_mask:
                assert tiled.tobytes() == full_mask.tobytes()
            with patch.object(
                    atlas_details, "iter_tiles",
                    side_effect=lambda box, **kwargs: iter_tiles(
                        box, tile_size=4096, **kwargs,
                    )):
                with atlas_details.render_details(base, regions, [layer]) as whole:
                    assert tiled.tobytes() == whole.tobytes()
            np.testing.assert_array_equal(np.asarray(tiled)[:, :, 3], original[:, :, 3])
            np.testing.assert_array_equal(
                np.asarray(tiled)[375:395, 510:518], original[375:395, 510:518],
            )


def test_detail_tile_cancellation_keeps_source_unchanged(tmp_path):
    with Image.new("RGBA", (900, 600), (90, 40, 20, 200)) as reference:
        path = tmp_path / "reference.png"
        reference.save(path)
    layer = atlas_details.import_layer(path)
    with Image.new("RGBA", (900, 600), (20, 30, 40, 150)) as base:
        original = base.tobytes()
        calls = 0

        def cancel():
            nonlocal calls
            calls += 1
            return calls >= 5

        with pytest.raises(AtlasProcessingCancelled):
            atlas_details.render_details(base, [], [layer], cancel_check=cancel)
        assert base.tobytes() == original


def test_details_protection_masks_are_built_only_for_requested_tiles(tmp_path):
    with Image.new("RGBA", (900, 600), (90, 40, 20, 200)) as reference:
        path = tmp_path / "reference.png"
        reference.save(path)
    layer = atlas_details.import_layer(path)
    regions = [
        {"x": 0, "y": 0, "width": 900, "height": 600, "locked": False},
        {"x": 510, "y": 10, "width": 8, "height": 20, "locked": True},
    ]
    with Image.new("RGBA", (900, 600), (20, 30, 40, 150)) as base:
        with patch.object(
            atlas_details, "build_locked_region_mask",
            wraps=atlas_details.build_locked_region_mask,
        ) as masks:
            with atlas_details.render_details(base, regions, [layer]) as result:
                assert result.getpixel((511, 12)) == (20, 30, 40, 150)
                assert result.getpixel((520, 12))[3] == 150
        assert masks.call_count > 2
        for call in masks.call_args_list:
            left, top, right, bottom = call.kwargs["box"]
            assert right - left <= 512 and bottom - top <= 512


def test_polygon_details_use_one_full_mask_instead_of_one_per_tile(tmp_path):
    with Image.new("RGBA", (900, 600), (90, 40, 20, 200)) as reference:
        path = tmp_path / "reference.png"
        reference.save(path)
    layer = atlas_details.import_layer(path)
    regions = [{
        "x": 0, "y": 0, "width": 900, "height": 600, "locked": False,
        "points": [[0, 0], [899, 0], [899, 599], [0, 599]],
    }]
    with Image.new("RGBA", (900, 600), (20, 30, 40, 150)) as base:
        with patch.object(
            atlas_details, "build_locked_region_mask",
            wraps=atlas_details.build_locked_region_mask,
        ) as masks:
            with atlas_details.render_details(base, regions, [layer]) as result:
                assert result.getpixel((511, 12))[3] == 150
        assert masks.call_count == 2
        assert all("box" not in call.kwargs for call in masks.call_args_list)


def test_export_cancellation_during_detail_tiles_preserves_existing_file(tmp_path):
    with Image.new("RGBA", (900, 600), (90, 40, 20, 200)) as reference:
        path = tmp_path / "reference.png"
        reference.save(path)
    target = tmp_path / "existing.png"
    target.write_bytes(b"existing")
    snapshot = {
        "image": Image.new("RGBA", (900, 600), (20, 30, 40, 150)),
        "regions": [], "details": [atlas_details.import_layer(path)],
        "shading": [], "upscale": 1,
    }
    worker = _AtlasExportWorker(snapshot, str(target))
    outcomes = []
    worker.result_ready.connect(lambda error, cancelled: outcomes.append((error, cancelled)))

    def cancel_after_first(box, **kwargs):
        for index, tile in enumerate(iter_tiles(box, **kwargs)):
            if index == 1:
                worker.cancel_event.set()
            yield tile

    with patch.object(atlas_details, "iter_tiles", side_effect=cancel_after_first):
        worker.run()
    assert outcomes == [("", True)]
    assert target.read_bytes() == b"existing"


def test_detail_renderer_passes_cancellation_to_shading():
    cancel_check = lambda: False
    with Image.new("RGBA", (4, 4), (20, 30, 40, 150)) as base:
        with patch.object(
                atlas_details, "render_shading_layers",
                side_effect=lambda image, _layers, **_kwargs: image.copy(),
        ) as shading:
            with atlas_details.render_details(
                    base, [], [], shading_layers=[{}], cancel_check=cancel_check):
                pass
        assert shading.call_args.kwargs["cancel_check"] is cancel_check
