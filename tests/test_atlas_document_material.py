from pathlib import Path
from threading import Event
import tempfile
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from src.core import texture_atlas as atlas
from src.core.atlas_document import TileDocument


@pytest.fixture(autouse=True)
def local_storage(monkeypatch):
    directory = Path.cwd() / ".atlas-material-test-storage"
    directory.mkdir(exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    yield directory
    assert not list(directory.iterdir())
    directory.rmdir()


def fixtures():
    rng = np.random.default_rng(723)
    pixels = rng.integers(0, 256, (37, 43, 4), dtype=np.uint8)
    pixels[::3, ::2, 3] = 0
    pixels[1::4, 1::3, 3] = 1
    original = Image.fromarray(pixels, "RGBA")
    material = Image.fromarray(rng.integers(0, 256, (9, 11, 4), dtype=np.uint8), "RGBA")
    regions = [
        {"x": 2, "y": 3, "width": 30, "height": 27,
         "points": [[0, 0], [29, 3], [24, 26], [2, 23]]},
        {"x": 18, "y": 14, "width": 21, "height": 20,
         "contours": [[[0, 0], [21, 0], [21, 20], [0, 20]],
                      [[4, 4], [10, 4], [10, 10], [4, 10]]]},
        {"x": 7, "y": 5, "width": 17, "height": 19, "locked": True,
         "mask_runs": [[y, 1, 15] for y in range(2, 17)]},
        {"x": 15, "y": 11, "width": 9, "height": 8, "locked": True,
         "points": [[0, 0], [8, 0], [3, 7]]},
    ]
    return original, material, regions


@pytest.mark.parametrize("mapping,repeat", [
    ("planar", True), ("planar", False), ("radial", True), ("radial", False),
    ("mesh", True), ("mesh", False), ("perspective", True),
    ("silhouette_mesh", True),
])
def test_document_matches_pillow_mapping_and_protection(mapping, repeat):
    original, material, regions = fixtures()
    options = dict(mapping=mapping, repeat=repeat, opacity=.63, rotation=23,
                   offset=(-4, 7), preserve_shading=True,
                   neutralize_material_shading=True, mirror=(True, False),
                   repeat_x=2, repeat_y=3, mirror_by_region={1: True})
    if repeat:
        options["variation"] = .28
    if mapping == "planar":
        options["bend"] = (.13, -.21)
    elif mapping == "radial":
        options.update(radial_center=(.3, .7), radial_aspect=1.8,
                       radial_radius=.75, radial_seam_width=2)
    elif mapping == "mesh":
        options["mesh_points"] = [(.42, .38), (2/3, 1/3), (1/3, 2/3), (2/3, 2/3)]
    elif mapping == "perspective":
        options.update(perspective_normalized=True,
                       perspective_points_by_region={1: ((.05, .08), (.95, 0),
                                                          (.9, .9), (0, 1))})
    elif mapping == "silhouette_mesh":
        regions = [{key: value for key, value in region.items() if key != "contours"}
                   for region in regions]
        options.update(mesh_rows=2, mesh_columns=2,
                       mesh_sample_points=[(0, 0), (1, 0), (0, 1), (1, 1)])
    progress = []
    with original, material, TileDocument.from_image(original, tile_size=8) as document:
        before = document.tobytes()
        revision, dirty = document.revision, document.dirty_box
        with atlas.apply_material_regions(original, regions, material, **options) as expected:
            with atlas.apply_material_document(
                    document, regions, material, **options,
                    progress_callback=lambda done, total: progress.append((done, total))) as result:
                assert result.tobytes() == expected.tobytes()
                assert result is not document
                assert result.mode == "RGBA"
                assert document.tobytes() == before
                assert (document.revision, document.dirty_box) == (revision, dirty)
                with result.to_image() as rendered:
                    a, b = np.asarray(original), np.asarray(rendered)
                    assert np.array_equal(a[:, :, 3], b[:, :, 3])
                    assert np.array_equal(a[a[:, :, 3] == 0], b[a[:, :, 3] == 0])
    total = 30 * 27 + 21 * 20
    assert progress[0] == (0, total)
    assert progress[-1] == (total, total)
    assert sum(done == total for done, _ in progress) == 1
    assert [done for done, _ in progress] == sorted(done for done, _ in progress)


def test_8k_selected_region_never_allocates_full_atlas():
    region = {"x": 8037, "y": 8075, "width": 73, "height": 61}
    with TileDocument((8192, 8192), tile_size=32) as document, \
            Image.new("RGBA", (73, 61), (63, 84, 105, 137)) as window, \
            Image.new("RGB", (7, 5), (231, 40, 19)) as material:
        document.paste(window, (region["x"], region["y"]))
        revision = document.revision
        image_new, document_crop = Image.new, TileDocument.crop

        def bounded_new(mode, size, *args, **kwargs):
            assert size[0] * size[1] <= atlas.MAX_MATERIAL_PIXELS
            return image_new(mode, size, *args, **kwargs)

        def bounded_crop(self, box):
            assert (box[2] - box[0]) * (box[3] - box[1]) <= atlas.MAX_MATERIAL_PIXELS
            return document_crop(self, box)

        with patch.object(Image, "new", side_effect=bounded_new), \
                patch.object(TileDocument, "crop", bounded_crop), \
                patch.object(TileDocument, "to_image", side_effect=AssertionError("full atlas")):
            with atlas.apply_material_document(
                    document, [region], material, preserve_shading=False) as result:
                assert result.size == (8192, 8192)
                assert result.getpixel((8050, 8080)) == (231, 40, 19, 137)
                assert result.getpixel((0, 0)) == (0, 0, 0, 0)
                assert result.getpixel((8110, 8080)) == (0, 0, 0, 0)
                assert document.getpixel((8050, 8080)) == (63, 84, 105, 137)
                assert document.revision == revision


@pytest.mark.parametrize("mapping,repeat", [
    ("planar", True), ("radial", True), ("radial", False),
])
def test_8k_sampling_uses_full_document_coordinates(mapping, repeat):
    region = {"x": 6117, "y": 7049, "width": 83, "height": 67}
    rng = np.random.default_rng(159)
    with TileDocument((8192, 8192), tile_size=32) as document, \
            Image.new("RGBA", (83, 67), (70, 80, 90, 193)) as window, \
            Image.fromarray(rng.integers(0, 256, (17, 19, 3), dtype=np.uint8), "RGB") as material:
        document.paste(window, (region["x"], region["y"]))
        options = dict(mapping=mapping, repeat=repeat, rotation=31, offset=(-12, 19),
                       repeat_x=3, repeat_y=2, mirror=(True, False),
                       radial_center=(.3, .7), radial_aspect=1.8, radial_radius=.75,
                       radial_seam_width=0, preserve_shading=False)
        with atlas._material_map(
                window.size, material, mapping=mapping, repeat=repeat, angle=31,
                offset=(-12, 19), mirror=(True, False), variation=0,
                repeat_x=3, repeat_y=2, bend=(0, 0),
                perspective_points=None, mesh_triangles=None,
                coordinate_origin=(region["x"], region["y"]), coordinate_size=document.size,
                radial_center=(.3, .7), radial_aspect=1.8, radial_radius=.75) as expected_rgb, \
                atlas.apply_material_document(document, [region], material, **options) as result, \
                result.crop((6117, 7049, 6200, 7116)) as actual, \
                actual.convert("RGB") as actual_rgb:
            assert actual_rgb.tobytes() == expected_rgb.tobytes()
            with actual.getchannel("A") as alpha:
                assert alpha.getextrema() == (193, 193)


def test_4k_document_result_can_materialize_and_matches_pillow():
    region = {"x": 4007, "y": 4023, "width": 61, "height": 49}
    with Image.new("RGBA", (4096, 4096), (29, 61, 82, 143)) as original, \
            Image.new("RGB", (5, 7), (211, 54, 12)) as material, \
            TileDocument.from_image(original) as document:
        with atlas.apply_material_regions(original, [region], material,
                                          preserve_shading=False) as expected, \
                atlas.apply_material_document(document, [region], material,
                                              preserve_shading=False) as result, \
                result.to_image() as actual:
            assert actual.tobytes() == expected.tobytes()


@pytest.mark.parametrize("mapping", ["planar", "radial", "mesh"])
def test_render_block_and_document_tile_boundaries_have_no_seams(mapping):
    rng = np.random.default_rng(925)
    pixels = rng.integers(0, 256, (302, 1151, 4), dtype=np.uint8)
    pixels[::7, ::5, 3] = 0
    region = {"x": 13, "y": 9, "width": 1129, "height": 281,
              "points": [[0, 0], [1128, 7], [1120, 280], [4, 275]]}
    options = dict(mapping=mapping, rotation=19, scale=.83, opacity=.71,
                   variation=.33, offset=(-23, 11), preserve_shading=False)
    if mapping == "mesh":
        options["mesh_points"] = [(.42, .38), (2/3, 1/3), (1/3, 2/3), (2/3, 2/3)]
    with Image.fromarray(pixels, "RGBA") as original, \
            Image.fromarray(rng.integers(0, 256, (13, 17, 3), dtype=np.uint8), "RGB") as material, \
            TileDocument.from_image(original, tile_size=31) as document:
        with atlas.apply_material_regions(original, [region], material, **options) as expected, \
                atlas.apply_material_document(document, [region], material, **options) as result:
            assert result.tobytes() == expected.tobytes()


def test_document_rejects_unbounded_regions_and_atlas_fit():
    with TileDocument((8192, 8192)) as document, Image.new("RGB", (3, 3)) as material:
        with pytest.raises(ValueError, match="total pixel working limit"):
            atlas.apply_material_document(document, [
                {"x": 0, "y": 0, "width": 2001, "height": 2000}], material)
        with pytest.raises(ValueError, match="total pixel working limit"):
            atlas.apply_material_document(document, [
                {"x": 0, "y": 0, "width": 1, "height": 1},
                {"x": 0, "y": 0, "width": 8192, "height": 8192, "locked": True}], material)
        with pytest.raises(ValueError, match="Fitted material tile"):
            atlas.apply_material_document(document, [
                {"x": 8000, "y": 8000, "width": 32, "height": 32}], material, repeat=False)
        with pytest.raises(ValueError, match="Material document region"):
            atlas.apply_material(document, {
                "x": 0, "y": 0, "width": 2001, "height": 2000}, material)
    assert atlas.MAX_ATLAS_PIXELS == 4096 * 4096


def test_single_document_region_renderer_matches_pillow_with_fractional_mask():
    original, material, regions = fixtures()
    with original, material, TileDocument.from_image(original) as document, \
            Image.fromarray(np.arange(810, dtype=np.uint8).reshape(27, 30), "L") as mask:
        with atlas.apply_material(original, regions[0], material, mask=mask) as expected, \
                atlas.apply_material(document, regions[0], material, mask=mask) as result:
            assert result.tobytes() == expected.tobytes()


@pytest.mark.parametrize("failure", ["cancel", "callback", "paste"])
def test_failure_rolls_back_private_output_and_cleans_storage(failure, local_storage):
    original, material, regions = fixtures()
    event = Event()
    with original, material, TileDocument.from_image(original, tile_size=8) as document:
        before = document.tobytes()
        paths = set(local_storage.iterdir())
        original_paste = TileDocument.paste
        paste_count = 0

        def progress(done, total):
            if done:
                if failure == "cancel":
                    event.set()
                elif failure == "callback":
                    raise RuntimeError("callback failure")

        def broken_paste(self, *args, **kwargs):
            nonlocal paste_count
            if self.mode == "RGBA":
                paste_count += 1
                if paste_count == 2:
                    raise RuntimeError("paste failure")
            return original_paste(self, *args, **kwargs)

        context = (patch.object(TileDocument, "paste", new=broken_paste)
                   if failure == "paste" else patch.object(atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 7))
        with context, pytest.raises(
                atlas.AtlasMaterialCancelled if failure == "cancel" else RuntimeError):
            atlas.apply_material_document(document, regions, material, cancel_event=event,
                                          progress_callback=progress)
        assert document.tobytes() == before
        assert set(local_storage.iterdir()) == paths
        if failure == "paste":
            assert paste_count == 2


def test_document_source_is_snapshotted_before_callback_mutation():
    with TileDocument((64, 64)) as document, \
            Image.new("RGBA", (10, 10), (80, 60, 40, 201)) as window, \
            Image.new("RGBA", (10, 10), (0, 0, 0, 0)) as erase, \
            Image.new("RGB", (3, 3), (200, 20, 10)) as material:
        document.paste(window, (7, 9))

        def progress(done, total):
            if done == 0:
                document.paste(erase, (7, 9))

        with atlas.apply_material_document(
                document, [{"x": 7, "y": 9, "width": 10, "height": 10}], material,
                preserve_shading=False, progress_callback=progress) as result:
            assert result.getpixel((8, 10)) == (200, 20, 10, 201)
            assert document.getpixel((8, 10)) == (0, 0, 0, 0)
