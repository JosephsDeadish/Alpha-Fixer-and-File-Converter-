import base64
import io
import json
from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw

from src.core.texture_atlas import (
    AtlasDetectionCancelled,
    MAX_ATLAS_PIXELS,
    MAX_ISLAND_PIXELS,
    apply_material,
    correct_wrapping,
    correct_linked_edges,
    correct_linked_edges_many,
    detect_islands,
    detect_regions,
    extract_region,
    extract_regions,
    load_project,
    mask_runs_from_image,
    mask_runs_to_contours,
    merge_candidate_regions,
    polygon_mask,
    reconstruct_atlas,
    replace_region,
    replace_regions,
    resize_atlas,
    resize_region_mask_runs,
    save_extractions,
    save_project,
    split_region_by_seed,
    tiled_preview,
)


def test_project_base64_writer_returns_input_lengths_and_flushes_chunk_remainders():
    from src.core import texture_atlas

    output = io.BytesIO()
    writer = texture_atlas._Base64ProjectWriter(
        texture_atlas._ProjectPayloadWriter(output)
    )
    chunks = [b"a", b"bc", b"defg", b"hij"]
    assert [writer.write(chunk) for chunk in chunks] == [
        len(chunk) for chunk in chunks
    ]
    writer.finish()
    assert output.getvalue() == base64.b64encode(b"abcdefghij")


def test_project_image_save_streams_and_round_trips_transactionally(
        tmp_path, monkeypatch):
    from src.core import texture_atlas

    original_bytesio = io.BytesIO
    buffered_copies = []

    class TrackingBytesIO(original_bytesio):
        def __init__(self, *args, **kwargs):
            buffered_copies.append(True)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(texture_atlas.io, "BytesIO", TrackingBytesIO)
    project = tmp_path / "streamed.atlas.json"
    original_payload = b"previous valid project"
    project.write_bytes(original_payload)
    with Image.new("RGBA", (32, 24), (10, 20, 30, 40)) as image:
        save_project(project, "source.png", image.size, [], {}, image)
        document = load_project(project)
        restored = texture_atlas.decode_project_image(document)
        try:
            assert buffered_copies == []
            assert restored is not None
            assert restored.size == image.size
            assert restored.tobytes() == image.tobytes()
        finally:
            if restored is not None:
                restored.close()

        def fail_save(*args, **kwargs):
            raise OSError("simulated PNG write failure")

        before_failure = project.read_bytes()

        def write_truncated_png(image, file, format=None, **kwargs):
            file.write(b"\x89PNG\r\n\x1a\ntruncated")

        with patch.object(Image.Image, "save", write_truncated_png):
            with pytest.raises(ValueError, match="Invalid embedded atlas image"):
                save_project(project, "source.png", image.size, [], {}, image)
        assert project.read_bytes() == before_failure

        with patch.object(Image.Image, "save", fail_save):
            with pytest.raises(OSError, match="simulated"):
                save_project(project, "source.png", image.size, [], {}, image)
        assert project.read_bytes() == before_failure


def test_merge_candidate_shapes_preserves_holes_gaps_and_alpha():
    pixels = np.full((8, 12, 4), (30, 60, 90, 137), dtype=np.uint8)
    pixels[2, 2, 3] = 45
    regions = [
        {"x": 1, "y": 1, "width": 4, "height": 4,
         "mask_runs": [[0, 0, 4], [1, 0, 1], [1, 2, 4],
                       [2, 0, 4], [3, 0, 4]]},
        {"x": 7, "y": 2, "width": 3, "height": 2},
        {"x": 4, "y": 4, "width": 3, "height": 3,
         "points": [[0, 0], [2, 0], [0, 2]]},
    ]
    with Image.fromarray(pixels, "RGBA") as image:
        merged = merge_candidate_regions(regions, image.size)
        assert (merged["x"], merged["y"], merged["width"], merged["height"]) == (1, 1, 9, 6)
        with extract_region(image, merged) as extracted:
            assert extracted.getpixel((1, 1))[3] == 0
            assert extracted.getpixel((5, 1))[3] == 0
            assert extracted.getpixel((6, 1))[3] == 137
            assert extracted.getpixel((3, 3))[3] == 137
        with Image.new("RGBA", (1, 1), (200, 20, 10, 255)) as material, \
                replace_region(image, merged, material) as changed:
            assert changed.getpixel((2, 2)) == tuple(pixels[2, 2])
            assert changed.getpixel((6, 2)) == tuple(pixels[2, 6])
            assert changed.getpixel((7, 2)) == (200, 20, 10, 137)
        np.testing.assert_array_equal(np.asarray(image), pixels)


def test_merge_candidate_rejects_invalid_or_over_complex_masks():
    valid = {"x": 0, "y": 0, "width": 2, "height": 2}
    invalid = {"x": 2, "y": 0, "width": 2, "height": 2, "mask_runs": [[0, 0, 3]]}
    with pytest.raises(ValueError, match="mask runs"):
        merge_candidate_regions([valid, invalid], (4, 2))
    with patch("src.core.texture_atlas.MAX_ISLAND_RUNS", 1):
        with pytest.raises(ValueError, match="run limit"):
            merge_candidate_regions([valid, {"x": 3, "y": 0, "width": 1, "height": 2}], (4, 2))
    with patch("src.core.texture_atlas.MAX_ATLAS_PIXELS", 8):
        with pytest.raises(ValueError, match="Combined candidate areas"):
            merge_candidate_regions([valid, valid, valid], (4, 2))


def test_fragmented_mask_refuses_before_allocating_run_index_arrays():
    pixels = np.indices((256, 256)).sum(axis=0) % 2 * 255
    with Image.fromarray(pixels.astype(np.uint8)) as mask, \
            patch("src.core.texture_atlas.np.flatnonzero") as flatnonzero:
        with pytest.raises(ValueError, match="run limit"):
            mask_runs_from_image(mask)
    flatnonzero.assert_not_called()


@pytest.mark.parametrize("mode", ["L", "RGB", "RGBA", "P"])
def test_mask_runs_match_full_image_reference_across_bands(mode):
    rng = np.random.default_rng(1284)
    pixels = rng.choice([0, 0, 0, 0, 1, 200], size=(137, 23)).astype(np.uint8)
    pixels[0, :] = 0
    pixels[63:66, 0] = 255
    pixels[127:, -1] = 255
    with Image.fromarray(pixels, "L") as source, source.convert(mode) as mask:
        with mask.convert("L") as grayscale:
            active = np.asarray(grayscale) > 0
        expected = []
        for y, row in enumerate(active):
            starts = np.flatnonzero(np.diff(np.r_[False, row, False].astype(np.int8)) == 1)
            ends = np.flatnonzero(np.diff(np.r_[False, row, False].astype(np.int8)) == -1)
            expected.extend([[y, int(start), int(end)] for start, end in zip(starts, ends)])
        before = mask.tobytes()
        assert mask_runs_from_image(mask) == expected
        assert mask.tobytes() == before


def test_4k_mask_run_encoding_uses_bounded_bands(monkeypatch):
    seen = []
    convert = Image.Image.convert

    def tracked_convert(image, *args, **kwargs):
        seen.append(image.size)
        return convert(image, *args, **kwargs)

    with Image.new("L", (4096, 4096), 255) as mask:
        monkeypatch.setattr(Image.Image, "convert", tracked_convert)
        runs = mask_runs_from_image(mask)
    assert runs == [[y, 0, 4096] for y in range(4096)]
    assert len(seen) == 128
    assert all(width == 4096 and height <= 64 for width, height in seen)


def test_mask_run_complexity_limit_is_global_across_bands(monkeypatch):
    from src.core import texture_atlas

    with Image.new("L", (3, 130), 0) as mask:
        for y in (0, 63, 64, 129):
            mask.putpixel((1, y), 255)
        monkeypatch.setattr(texture_atlas, "MAX_ISLAND_RUNS", 4)
        assert mask_runs_from_image(mask) == [[y, 1, 2] for y in (0, 63, 64, 129)]
        monkeypatch.setattr(texture_atlas, "MAX_ISLAND_RUNS", 3)
        with patch.object(texture_atlas.np, "flatnonzero") as flatnonzero:
            with pytest.raises(ValueError, match="run limit"):
                mask_runs_from_image(mask)
        flatnonzero.assert_not_called()


def test_detection_extraction_and_reconstruction_keep_exact_rgba_and_uvs(tmp_path):
    pixels = np.zeros((14, 24, 4), dtype=np.uint8)
    pixels[2:10, 2:10] = (40, 100, 220, 91)
    pixels[2:10, 14:22] = (220, 50, 90, 173)
    original = Image.fromarray(pixels, "RGBA")
    regions = detect_regions(original, alpha_threshold=0, opaque_gutters=False)
    assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
        (2, 2, 8, 8), (14, 2, 8, 8)
    ]
    assert np.array_equal(np.asarray(reconstruct_atlas(original, regions)),
                          np.asarray(original))
    extracted = extract_region(original, regions[0])
    assert extracted.getpixel((0, 0)) == (40, 100, 220, 91)
    assert np.array_equal(
        np.asarray(reconstruct_atlas(original, regions, {0: extracted})),
        np.asarray(original),
    )
    scaled = reconstruct_atlas(original, regions, upscale=2)
    assert scaled.size == (48, 28)
    assert scaled.getpixel((4, 4)) == original.getpixel((2, 2))
    with pytest.raises(ValueError, match="dimensions"):
        reconstruct_atlas(original, regions, {0: Image.new("RGBA", (2, 2))})
    with pytest.raises(ValueError, match="outside"):
        extract_region(original, {"x": 20, "y": 2, "width": 8, "height": 8})
    original.close()
    extracted.close()
    scaled.close()


def test_region_detection_honors_cooperative_cancellation():
    cancellation = Event()
    cancellation.set()
    with Image.new("RGBA", (32, 24), (20, 30, 40, 255)) as image:
        with pytest.raises(AtlasDetectionCancelled, match="cancelled"):
            detect_regions(image, cancel_event=cancellation)


def test_region_detection_cancels_during_grid_scan_without_mutating_source():
    class CancelDuringGrid:
        def __init__(self):
            self.checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks >= 5

    cancellation = CancelDuringGrid()
    with Image.new("RGBA", (256, 256), (40, 60, 80, 255)) as image:
        before = image.tobytes()
        with pytest.raises(AtlasDetectionCancelled, match="cancelled"):
            detect_regions(image, cancel_event=cancellation)
        assert image.tobytes() == before
    assert cancellation.checks >= 5


def test_uhd_region_detection_reads_bounded_tiles_and_keeps_exact_global_coordinates(
        monkeypatch):
    from src.core import texture_atlas

    original_crop = Image.Image.crop
    crop_sizes = []

    def track_crop(image, box=None):
        if box is not None:
            crop_sizes.append((box[2] - box[0], box[3] - box[1]))
        return original_crop(image, box)

    monkeypatch.setattr(texture_atlas, "_DETECTION_TILE_SIZE", 512)
    monkeypatch.setattr(Image.Image, "crop", track_crop)
    with Image.new("RGBA", (3840, 2160), (0, 0, 0, 0)) as image:
        draw = ImageDraw.Draw(image)
        draw.rectangle((500, 500, 599, 599), fill=(20, 40, 60, 255))
        draw.rectangle((800, 900, 899, 999), fill=(70, 90, 110, 255))

        regions = detect_regions(
            image, alpha_threshold=0,
        )

    assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
        (500, 500, 100, 100), (800, 900, 100, 100),
    ]
    assert len(crop_sizes) == 40
    assert all(width <= 512 and height <= 512 for width, height in crop_sizes)


def test_region_detection_cancels_between_tiles_without_mutating_source(monkeypatch):
    from src.core import texture_atlas

    class CancelDuringTiles:
        def __init__(self):
            self.checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks >= 4

    original_crop = Image.Image.crop
    crops = []

    def track_crop(image, box=None):
        crops.append(box)
        return original_crop(image, box)

    monkeypatch.setattr(texture_atlas, "_DETECTION_TILE_SIZE", 512)
    monkeypatch.setattr(Image.Image, "crop", track_crop)
    cancellation = CancelDuringTiles()
    with Image.new("RGBA", (1024, 1024), (20, 30, 40, 255)) as image:
        before = image.tobytes()
        with pytest.raises(AtlasDetectionCancelled, match="cancelled"):
            detect_regions(
                image, opaque_gutters=False, cancel_event=cancellation,
            )
        assert image.tobytes() == before
    assert cancellation.checks >= 4
    assert len(crops) == 1


def test_alpha_island_detection_handles_irregular_separate_islands_and_noise():
    pixels = np.zeros((16, 24, 4), dtype=np.uint8)
    pixels[1:7, 2:8, :3] = (40, 80, 120)
    pixels[1:7, 2:8, 3] = 200
    pixels[4:7, 5:8, 3] = 0
    pixels[10:14, 15:20, :3] = (220, 30, 50)
    pixels[10:14, 15:20, 3] = 255
    pixels[8, 1, 3] = 100
    pixels[8, 2, 3] = 100
    image = Image.fromarray(pixels, "RGBA")

    islands = detect_islands(image, min_size=4, alpha_threshold=8)

    assert [(r["x"], r["y"], r["width"], r["height"]) for r in islands] == [
        (2, 1, 6, 6),
        (15, 10, 5, 4),
    ]
    with pytest.raises(ValueError, match="island detection"):
        detect_islands(image, min_size=True)
    image.close()


def test_alpha_island_masks_preserve_concavity_holes_material_and_project_data(tmp_path):
    pixels = np.zeros((12, 12, 4), dtype=np.uint8)
    pixels[1:10, 1:10] = (40, 80, 120, 200)
    pixels[3:8, 3:8, 3] = 0
    pixels[1:4, 6:10, 3] = 0
    original = Image.fromarray(pixels, "RGBA")
    material = Image.new("RGBA", (2, 2), (220, 30, 70, 255))
    replacement = Image.new("RGBA", (8, 9), (10, 200, 90, 255))
    try:
        regions = detect_islands(original, min_size=4)
        assert len(regions) == 1
        region = regions[0]
        assert (region["x"], region["y"], region["width"], region["height"]) == (
            1, 1, 9, 9,
        )
        extracted = extract_region(original, region)
        try:
            assert extracted.getpixel((3, 3))[3] == 0
            assert extracted.getpixel((6, 0))[3] == 0
            assert extracted.getpixel((0, 5))[3] == 200
        finally:
            extracted.close()

        applied = apply_material(
            original, region, material, opacity=1, preserve_shading=False,
        )
        try:
            assert applied.getpixel((4, 4)) == original.getpixel((5, 5))
            assert applied.getpixel((6, 0)) == original.getpixel((7, 1))
            assert applied.getpixel((1, 1)) == (220, 30, 70, 200)
        finally:
            applied.close()

        rebuilt = replace_region(original, region, replacement)
        try:
            assert rebuilt.getpixel((4, 4)) == original.getpixel((4, 4))
            assert rebuilt.getpixel((0, 0)) == original.getpixel((0, 0))
            assert rebuilt.getpixel((2, 2)) == (10, 200, 90, 200)
        finally:
            rebuilt.close()

        project = tmp_path / "masked.atlas.json"
        save_project(project, "masked.png", original.size, regions)
        loaded = load_project(project)
        assert loaded["regions"] == regions
        resized = resize_region_mask_runs(region, (5, 5))
        assert resized
        assert all(0 <= y < 5 and 0 <= left < right <= 5
                   for y, left, right in resized)
    finally:
        original.close()
        material.close()
        replacement.close()


def test_island_fallback_when_grid_has_no_separators():
    pixels = np.zeros((12, 12, 4), dtype=np.uint8)
    pixels[1:5, 1:5] = (1, 2, 3, 255)
    pixels[5:9, 5:9] = (4, 5, 6, 255)
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_regions(image, opaque_gutters=False)
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (1, 1, 4, 4), (5, 5, 4, 4),
        ]
    finally:
        image.close()


def _opaque_irregular_atlas():
    pixels = np.full((18, 18, 4), (7, 11, 13, 255), dtype=np.uint8)
    y, x = np.indices(pixels.shape[:2])
    first = ((y >= 2) & (y < 5) & (x >= 2) & (x < 11)
             | (y >= 5) & (y < 10) & (x >= 2) & (x < 5))
    second = ((y >= 7) & (y < 14) & (x >= 12) & (x < 15)
              | (y >= 11) & (y < 14) & (x >= 7) & (x < 15))
    pixels[first | second, 0] = 24 + x[first | second] % 3
    pixels[first | second, 1] = 27 + y[first | second] % 3
    pixels[first | second, 2] = 29
    pixels[3, 3] = (7, 11, 13, 255)
    return pixels


def test_opaque_textured_islands_preserve_shapes_holes_and_reconstruction():
    pixels = _opaque_irregular_atlas()
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_regions(image)
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (2, 2, 9, 8), (7, 7, 8, 7),
        ]
        assert [r["name"] for r in regions] == ["Region 1", "Region 2"]
        assert [(r["x"], r["y"]) for r in detect_regions(image, min_size=8)] == [
            (2, 2),
        ]
        piece = extract_region(image, regions[0])
        rebuilt = reconstruct_atlas(image, regions, {0: piece})
        replacement = Image.new("RGBA", piece.size, (200, 30, 50, 255))
        changed = replace_region(image, regions[0], replacement)
        try:
            assert piece.getpixel((1, 1))[3] == 0
            assert piece.getpixel((7, 7))[3] == 0
            assert np.array_equal(np.asarray(rebuilt), pixels)
            assert changed.getpixel((3, 3)) == image.getpixel((3, 3))
            assert changed.getpixel((9, 9)) == image.getpixel((9, 9))
            assert changed.getpixel((2, 2)) == (200, 30, 50, 255)
        finally:
            piece.close()
            rebuilt.close()
            replacement.close()
            changed.close()
    finally:
        image.close()


def test_opaque_background_detection_keeps_antialiased_alpha_edges_and_holes():
    pixels = np.full((18, 18, 4), (7, 11, 13, 255), dtype=np.uint8)
    _, x = np.indices((10, 10))
    texture = np.zeros((10, 10, 4), dtype=np.uint8)
    texture[:, :, 0] = 24
    texture[:, :, 1] = 27
    texture[:, :, 2] = 29
    texture[:, :, 3] = 255
    texture[:, 6:, 0] = 24 + x[:, 6:] % 2
    texture[0, :, 3] = 96
    texture[-1, :, 3] = 96
    texture[:, 0, 3] = 96
    texture[:, -1, 3] = 96
    texture[4:6, 4:6] = (7, 11, 13, 0)
    pixels[4:14, 4:14] = texture
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_regions(image)
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in regions] == [(4, 4, 10, 10)]
        thresholded = detect_regions(image, alpha_threshold=100)
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in thresholded] == [(5, 5, 8, 8)]
        extracted = extract_region(image, regions[0])
        rebuilt = reconstruct_atlas(image, regions, {0: extracted})
        try:
            assert extracted.getpixel((1, 0))[3] == 96
            assert extracted.getpixel((4, 4))[3] == 0
            assert np.array_equal(np.asarray(rebuilt), pixels)
        finally:
            extracted.close()
            rebuilt.close()
    finally:
        image.close()


def test_opaque_fallback_requires_opt_in_and_reliable_background():
    pixels = _opaque_irregular_atlas()
    image = Image.fromarray(pixels, "RGBA")
    try:
        assert detect_regions(image, opaque_gutters=False) == []
        assert detect_regions(image, alpha_threshold=255) == []
        image.putpixel((0, 9), (8, 11, 13, 255))
        assert detect_regions(image) == []
    finally:
        image.close()


def test_opaque_fallback_tolerates_configured_border_noise():
    pixels = _opaque_irregular_atlas()
    pixels[0, 9, :3] = (11, 15, 17)
    image = Image.fromarray(pixels, "RGBA")
    try:
        with patch("src.core.texture_atlas.detect_atlas_cells", return_value=[]):
            assert detect_regions(image) == []
            regions = detect_regions(image, opaque_color_tolerance=4)
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in regions] == [(2, 2, 9, 8), (7, 7, 8, 7)]
    finally:
        image.close()


def test_opaque_fallback_detects_flat_irregular_objects(monkeypatch):
    pixels = np.full((14, 14, 4), (7, 11, 13, 255), dtype=np.uint8)
    pixels[2:5, 2:5] = (200, 40, 30, 255)
    pixels[4:8, 2:9] = (200, 40, 30, 255)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_regions(image)
        assert len(regions) == 1
        assert (regions[0]["x"], regions[0]["y"], regions[0]["width"],
                regions[0]["height"]) == (2, 2, 7, 6)
        assert len(regions[0]["mask_runs"]) == 6
    finally:
        image.close()


def test_border_seeded_opaque_fallback_handles_gradient_texture_and_irregular_edges(monkeypatch):
    height, width = 32, 36
    y, x = np.indices((height, width))
    pixels = np.empty((height, width, 4), dtype=np.uint8)
    pixels[:, :, 0] = 18 + x // 3
    pixels[:, :, 1] = 32 + y // 3
    pixels[:, :, 2] = 48 + (x + y) // 6
    pixels[:, :, 3] = 255
    object_mask = (
        ((x >= 7) & (x < 21) & (y >= 7) & (y < 13))
        | ((x >= 7) & (x < 13) & (y >= 13) & (y < 25))
    )
    pixels[object_mask, :3] = (180, 90, 45)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    image = Image.fromarray(pixels, "RGBA")
    try:
        assert detect_regions(image) == []
        regions = detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=4,
        )
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in regions] == [(7, 7, 14, 18)]
        extracted = extract_region(image, regions[0])
        try:
            assert extracted.getpixel((0, 0))[3] == 255
            assert extracted.getpixel((13, 17))[3] == 0
        finally:
            extracted.close()
    finally:
        image.close()


def test_border_seeded_detection_overrides_flat_border_and_preserves_partial_alpha():
    height = width = 32
    y, x = np.indices((height, width))
    pixels = np.full((height, width, 4), (20, 30, 40, 255), dtype=np.uint8)
    gradient = np.minimum.reduce((x, y, width - 1 - x, height - 1 - y))
    pixels[:, :, :3] += (gradient // 2).clip(0, 7).astype(np.uint8)[:, :, None]
    foreground = (
        ((x >= 8) & (x < 22) & (y >= 8) & (y < 13))
        | ((x >= 8) & (x < 13) & (y >= 13) & (y < 24))
    )
    pixels[foreground, :3] = (180, 90, 45)
    pixels[8, 9] = (24, 34, 44, 96)
    with Image.fromarray(pixels, "RGBA") as image:
        regions = detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=4,
        )
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (8, 8, 14, 16),
        ]
        assert "mask_runs" in regions[0]
        with extract_region(image, regions[0]) as extracted:
            assert extracted.getpixel((1, 0)) == (24, 34, 44, 96)
            assert extracted.getpixel((13, 15))[3] == 0
            with reconstruct_atlas(image, regions, {0: extracted}) as rebuilt:
                assert np.array_equal(np.asarray(rebuilt), pixels)
            with Image.new("RGBA", extracted.size, (1, 2, 3, 255)) as replacement:
                with replace_region(image, regions[0], replacement) as changed:
                    assert changed.getpixel((21, 23)) == image.getpixel((21, 23))
                    assert changed.getpixel((9, 8)) == (1, 2, 3, 96)
        thresholded = detect_regions(
            image, alpha_threshold=100, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=4,
        )
        with extract_region(image, thresholded[0]) as extracted:
            assert extracted.getpixel((1, 0))[3] == 0
        assert np.array_equal(np.asarray(image), pixels)


def test_border_seeded_without_candidates_preserves_flat_detector_fallback():
    height = width = 32
    y, x = np.indices((height, width))
    gradient = np.minimum.reduce((x, y, width - 1 - x, height - 1 - y))
    pixels = np.full((height, width, 4), (20, 30, 40, 255), dtype=np.uint8)
    pixels[:, :, :3] += (gradient // 2).clip(0, 7).astype(np.uint8)[:, :, None]
    with Image.fromarray(pixels, "RGBA") as image:
        legacy_regions = detect_regions(image)
        assert legacy_regions
        assert detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=4,
        ) == legacy_regions


def test_border_seeded_rejected_border_preserves_flat_tolerance_fallback():
    height = width = 32
    y, x = np.indices((height, width))
    gradient = np.minimum.reduce((x, y, width - 1 - x, height - 1 - y))
    pixels = np.full((height, width, 4), (20, 30, 40, 255), dtype=np.uint8)
    pixels[:, :, :3] += (gradient // 2).clip(0, 7).astype(np.uint8)[:, :, None]
    pixels[0, 9, :3] = (21, 31, 41)
    with Image.fromarray(pixels, "RGBA") as image:
        legacy_regions = detect_regions(image, opaque_color_tolerance=4)
        assert len(legacy_regions) == 1
        assert "mask_runs" in legacy_regions[0]
        assert detect_regions(
            image, opaque_color_tolerance=4, opaque_background_seeded=True,
            opaque_background_tolerance=0,
        ) == legacy_regions


def test_border_seeded_and_flat_detection_differ_for_enclosed_background_holes():
    pixels = _opaque_irregular_atlas()
    with Image.fromarray(pixels, "RGBA") as image:
        flat = detect_regions(image)
        seeded = detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=48, opaque_gradient_tolerance=8,
        )
        with extract_region(image, flat[0]) as flat_piece:
            with extract_region(image, seeded[0]) as seeded_piece:
                assert flat_piece.getpixel((1, 1))[3] == 0
                assert seeded_piece.getpixel((1, 1))[3] == 255


def test_border_seeded_fallback_rejects_ambiguous_border_and_respects_gradient_edge(monkeypatch):
    pixels = np.full((18, 18, 4), (20, 30, 40, 255), dtype=np.uint8)
    pixels[5:13, 5:13] = (140, 80, 35, 255)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    image = Image.fromarray(pixels, "RGBA")
    try:
        # A saturated border outlier exceeds the conservative global range.
        image.putpixel((0, 8), (250, 1, 200, 255))
        assert detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=8,
        ) == []
        image.putpixel((0, 8), (20, 30, 40, 255))
        assert detect_regions(
            image, opaque_background_seeded=True,
            opaque_background_tolerance=24, opaque_gradient_tolerance=8,
        )[0]["width"] == 8
    finally:
        image.close()


def test_border_seeded_detection_settings_are_validated():
    image = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
    try:
        for kwargs in (
            {"opaque_background_seeded": 1},
            {"opaque_background_tolerance": True},
            {"opaque_background_tolerance": 256},
            {"opaque_gradient_tolerance": -1},
        ):
            with pytest.raises(ValueError, match="detection settings"):
                detect_regions(image, **kwargs)
    finally:
        image.close()


def test_opaque_fallback_detects_majority_foreground_object_with_hole(monkeypatch):
    pixels = np.full((12, 12, 4), (7, 11, 13, 255), dtype=np.uint8)
    pixels[1:11, 1:11] = (200, 40, 30, 255)
    pixels[5:7, 5:7] = (7, 11, 13, 255)
    monkeypatch.setattr(
        "src.core.texture_atlas.detect_atlas_cells", lambda *_args, **_kwargs: [],
    )
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_regions(image)
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in regions] == [(1, 1, 10, 10)]
        extracted = extract_region(image, regions[0])
        try:
            assert extracted.getpixel((4, 4))[3] == 0
            assert extracted.getpixel((0, 0))[3] == 255
        finally:
            extracted.close()
    finally:
        image.close()


def test_opaque_fallback_does_not_invent_regions_for_uniform_images():
    image = Image.new("RGBA", (14, 14), (24, 27, 29, 255))
    try:
        assert detect_regions(image) == []
    finally:
        image.close()


@pytest.mark.parametrize("tolerance", [True, -1, 256, 1.5])
def test_opaque_color_tolerance_rejects_invalid_values(tolerance):
    image = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
    try:
        with pytest.raises(ValueError, match="detection settings"):
            detect_regions(image, opaque_color_tolerance=tolerance)
    finally:
        image.close()


def test_opaque_fragmentation_is_bounded():
    y, x = np.indices((256, 256))
    pixels = np.full((256, 256, 4), (7, 11, 13, 255), dtype=np.uint8)
    foreground = ((y + x) % 2 == 0) & (y > 0) & (x > 0) & (y < 255) & (x < 255)
    pixels[foreground, 0] = 24 + (x[foreground] % 3)
    image = Image.fromarray(pixels, "RGBA")
    try:
        assert detect_regions(image, min_size=1) == []
    finally:
        image.close()


def test_opaque_fallback_skips_images_above_island_pixel_limit():
    pixels = np.full((513, 512, 4), (7, 11, 13, 255), dtype=np.uint8)
    pixels[20:38, 20:38] = _opaque_irregular_atlas()
    image = Image.fromarray(pixels, "RGBA")
    try:
        with patch("src.core.texture_atlas._detect_opaque_background_islands",
                   side_effect=AssertionError):
            assert detect_regions(image) == []
    finally:
        image.close()


def test_opaque_grid_detection_keeps_priority_over_background_islands():
    pixels = np.full((18, 18, 4), (7, 11, 13, 255), dtype=np.uint8)
    y, x = np.indices(pixels.shape[:2])
    for top, left in ((2, 2), (2, 11), (11, 2), (11, 11)):
        pixels[top:top + 5, left:left + 5, 0] = 24 + x[top:top + 5, left:left + 5] % 3
        pixels[top:top + 5, left:left + 5, 1] = 27 + y[top:top + 5, left:left + 5] % 3
        pixels[top:top + 5, left:left + 5, 2] = 29
    image = Image.fromarray(pixels, "RGBA")
    try:
        with patch("src.core.texture_atlas._detect_opaque_background_islands",
                   side_effect=AssertionError):
            regions = detect_regions(image)
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (2, 2, 5, 5), (11, 2, 5, 5), (2, 11, 5, 5), (11, 11, 5, 5),
        ]
        assert all("mask_runs" not in region for region in regions)
    finally:
        image.close()


def test_partially_transparent_image_keeps_alpha_fallback():
    pixels = _opaque_irregular_atlas()
    pixels[0, 0, 3] = 0
    image = Image.fromarray(pixels, "RGBA")
    try:
        expected = detect_islands(image)
        with patch("src.core.texture_atlas._detect_opaque_background_islands",
                   side_effect=AssertionError):
            regions = detect_regions(image)
        assert len(regions) == 1
        assert regions[0]["mask_runs"] == expected[0]["mask_runs"]
        assert (regions[0]["x"], regions[0]["y"],
                regions[0]["width"], regions[0]["height"]) == (0, 0, 18, 18)
    finally:
        image.close()


def test_transparent_border_keeps_both_textured_and_flat_alpha_islands():
    pixels = np.zeros((20, 28, 4), dtype=np.uint8)
    pixels[2:8, 2:8] = (40, 80, 120, 255)
    pixels[11:17, 18:24] = (40, 80, 120, 255)
    pixels[11:17, 21:24, 0] = np.array(
        [[60, 70, 80]] * 6, dtype=np.uint8,
    )
    image = Image.fromarray(pixels, "RGBA")
    try:
        expected = detect_islands(image)
        with (patch("src.core.texture_atlas.detect_atlas_cells", return_value=[]),
              patch("src.core.texture_atlas._detect_opaque_background_islands",
                    side_effect=AssertionError)):
            regions = detect_regions(image)
        assert [(region["x"], region["y"], region["width"], region["height"])
                for region in regions] == [(2, 2, 6, 6), (18, 11, 6, 6)]
        assert [region["mask_runs"] for region in regions] == [
            region["mask_runs"] for region in expected
        ]
    finally:
        image.close()


def test_grid_results_are_preserved_and_skip_island_detection():
    pixels = np.zeros((16, 24, 4), dtype=np.uint8)
    pixels[1:7, 2:8, 3] = 200
    pixels[10:14, 15:20, 3] = 255
    pixels[8, 1:3, 3] = 100
    image = Image.fromarray(pixels, "RGBA")
    try:
        with patch("src.core.texture_atlas.detect_islands", side_effect=AssertionError):
            regions = detect_regions(image, opaque_gutters=False)
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (1, 1, 7, 6), (15, 10, 5, 4),
        ]
    finally:
        image.close()


def test_island_fallback_limits_and_opaque_fast_path():
    size = (1024, 1024)
    assert size[0] * size[1] > MAX_ISLAND_PIXELS
    image = Image.new("RGBA", size, (20, 30, 40, 255))
    try:
        assert detect_islands(image) == []
        assert detect_regions(image) == []
        with patch("src.core.texture_atlas.detect_atlas_cells", return_value=[]):
            image.putpixel((0, 0), (0, 0, 0, 0))
            with pytest.raises(ValueError, match="limited to.*manual selection"):
                detect_regions(image)
    finally:
        image.close()


def test_large_grid_skips_island_fallback():
    pixels = np.zeros((1024, 1024, 4), dtype=np.uint8)
    pixels[20:500, 20:500] = (10, 20, 30, 255)
    pixels[20:500, 524:1004] = (40, 50, 60, 255)
    pixels[524:1004, 20:500] = (70, 80, 90, 255)
    pixels[524:1004, 524:1004] = (100, 110, 120, 255)
    image = Image.fromarray(pixels, "RGBA")
    try:
        with patch("src.core.texture_atlas.detect_islands", side_effect=AssertionError):
            regions = detect_regions(image, opaque_gutters=False)
        assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
            (20, 20, 480, 480), (524, 20, 480, 480),
            (20, 524, 480, 480), (524, 524, 480, 480),
        ]
    finally:
        image.close()


def test_island_fragmentation_is_bounded():
    pixels = np.zeros((256, 256, 4), dtype=np.uint8)
    pixels[::2, ::2, 3] = 255
    image = Image.fromarray(pixels, "RGBA")
    try:
        with pytest.raises(ValueError, match="complexity limit"):
            detect_islands(image, min_size=1)
    finally:
        image.close()


def test_island_fallback_at_complexity_limit_is_bounded_and_sorted():
    pixels = np.zeros((512, 512, 4), dtype=np.uint8)
    pixels[::2, ::16, 3] = 255
    image = Image.fromarray(pixels, "RGBA")
    try:
        regions = detect_islands(image, min_size=1)
        assert len(regions) == 4096
        assert (regions[0]["x"], regions[0]["y"]) == (0, 0)
        assert (regions[-1]["x"], regions[-1]["y"]) == (496, 254)
    finally:
        image.close()


def test_islands_join_adjacent_runs_without_joining_diagonals():
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    pixels[1, 1:4, 3] = 255
    pixels[1, 6:9, 3] = 255
    pixels[2, 3:7, 3] = 255
    pixels[3, 6, 3] = 255
    pixels[4, 7, 3] = 255
    image = Image.fromarray(pixels, "RGBA")
    try:
        assert [(r["x"], r["y"], r["width"], r["height"])
                for r in detect_islands(image, min_size=1)] == [
            (1, 1, 8, 3), (7, 4, 1, 1),
        ]
    finally:
        image.close()


def test_shape_aware_material_application_preserves_alpha_and_protected_pixels():
    original = Image.new("RGBA", (12, 12), (80, 90, 100, 177))
    material = Image.new("RGBA", (3, 3), (240, 40, 20, 255))
    region = {"name": "island", "x": 2, "y": 2, "width": 8, "height": 8}
    mask = polygon_mask((8, 8), [(0, 0), (7, 0), (0, 7)])
    result = apply_material(
        original, region, material, mask=mask, opacity=1, repeat=True,
        preserve_shading=False,
    )
    assert result.getpixel((0, 0))[:3] == (240, 40, 20)
    assert result.getpixel((7, 7))[:3] == (80, 90, 100)
    assert {result.getpixel((x, y))[3] for x in range(8) for y in range(8)} == {177}
    assert original.getpixel((2, 2)) == (80, 90, 100, 177)
    original.close()
    material.close()
    mask.close()
    result.close()


def test_repeated_material_offset_is_region_sized_and_preserves_source_alpha():
    original = Image.new("RGBA", (6, 3), (30, 40, 50, 173))
    material = Image.new("RGBA", (2, 1))
    material.putpixel((0, 0), (250, 10, 20, 255))
    material.putpixel((1, 0), (5, 230, 40, 255))
    region = {"name": "island", "x": 1, "y": 1, "width": 4, "height": 1}

    result = apply_material(
        original, region, material, repeat=True, offset=(1, 0),
        preserve_shading=False,
    )
    assert [result.getpixel((x, 0))[:3] for x in range(4)] == [
        (5, 230, 40), (250, 10, 20), (5, 230, 40), (250, 10, 20),
    ]
    assert np.all(np.asarray(result)[..., 3] == 173)
    original.close()
    material.close()
    result.close()


def test_material_scale_rejects_oversized_tile_before_resizing():
    original = Image.new("RGBA", (8, 8), (20, 30, 40, 150))
    material = Image.new("RGBA", (300, 300), (200, 80, 60, 255))
    region = {"name": "small", "x": 2, "y": 2, "width": 4, "height": 4}

    with pytest.raises(ValueError, match="pixel working limit"):
        apply_material(original, region, material, scale=16, repeat=True)
    assert original.getpixel((2, 2)) == (20, 30, 40, 150)
    original.close()
    material.close()


def test_polygon_region_extraction_and_replacement_respect_the_shape_mask():
    original = Image.new("RGBA", (12, 12), (20, 40, 60, 200))
    region = {
        "name": "triangle", "x": 2, "y": 2, "width": 8, "height": 8,
        "points": [[0, 0], [7, 0], [0, 7]],
    }
    extracted = extract_region(original, region)
    assert extracted.getpixel((1, 1))[3] == 200
    assert extracted.getpixel((7, 7))[3] == 0
    replacement = Image.new("RGBA", (8, 8), (200, 30, 50, 255))
    reconstructed = reconstruct_atlas(original, [region], {0: replacement})
    assert reconstructed.getpixel((3, 3)) == (200, 30, 50, 255)
    assert reconstructed.getpixel((9, 9)) == original.getpixel((9, 9))
    original.close()
    extracted.close()
    replacement.close()
    reconstructed.close()


def test_replace_region_fits_image_and_preserves_original_transparency():
    original = Image.new("RGBA", (8, 8), (20, 40, 60, 180))
    original.putpixel((3, 3), (20, 40, 60, 0))
    replacement = Image.new("RGBA", (2, 4), (200, 30, 50, 255))
    region = {"name": "island", "x": 1, "y": 1, "width": 4, "height": 4}
    result = replace_region(original, region, replacement)
    assert result.getpixel((2, 2)) == (200, 30, 50, 180)
    assert result.getpixel((3, 3))[3] == 0
    assert result.getpixel((0, 0)) == original.getpixel((0, 0))
    original.close()
    replacement.close()
    result.close()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("original", [0, 64, 128, 255]),
        ("replacement", [96, 96, 96, 96]),
        ("combined", [0, 24, 48, 96]),
    ],
)
def test_replace_region_alpha_modes_keep_partial_values_and_shape(mode, expected):
    original = Image.new("RGBA", (6, 4), (20, 40, 60, 222))
    for x, alpha in enumerate([0, 64, 128, 255], start=1):
        original.putpixel((x, 1), (20, 40, 60, alpha))
    replacement = Image.new("RGBA", (16, 8), (190, 80, 30, 96))
    region = {"name": "texture", "x": 1, "y": 1, "width": 4, "height": 2}
    try:
        with replace_region(original, region, replacement, alpha_mode=mode) as result:
            assert [result.getpixel((x, 1))[3] for x in range(1, 5)] == expected
            assert result.getpixel((0, 0)) == original.getpixel((0, 0))
        assert [original.getpixel((x, 1))[3] for x in range(1, 5)] == [0, 64, 128, 255]
    finally:
        original.close()
        replacement.close()


def test_shared_alpha_composition_supports_reference_without_mutation():
    from src.core.alpha_processor import compose_alpha_channels

    original = Image.frombytes("L", (4, 1), bytes([0, 64, 128, 255]))
    replacement = Image.frombytes("L", (4, 1), bytes([255, 96, 32, 0]))
    reference = Image.frombytes("L", (4, 1), bytes([5, 33, 99, 254]))
    try:
        with compose_alpha_channels(original, replacement, mode="reference", reference=reference) as result:
            assert result.tobytes() == reference.tobytes()
            result.putpixel((0, 0), 0)
            assert reference.getpixel((0, 0)) == 5
        with pytest.raises(ValueError):
            compose_alpha_channels(original, replacement, mode="reference")
        with pytest.raises(ValueError):
            compose_alpha_channels(original, replacement, mode="invalid")
    finally:
        original.close()
        replacement.close()
        reference.close()


def test_batch_region_replacement_can_use_exact_full_atlas_reference_alpha():
    original = Image.new("RGBA", (6, 4), (20, 40, 60, 180))
    replacement = Image.new("RGBA", (2, 2), (200, 30, 50, 255))
    reference = Image.frombytes("L", (6, 4), bytes(range(24)))
    invalid_reference = Image.new("L", (1, 1))
    region = {"name": "island", "x": 2, "y": 1, "width": 2, "height": 2}
    try:
        with replace_regions(
                original, [region], {0: replacement},
                alpha_mode="reference", reference_alpha=reference) as result:
            assert [result.getpixel((x, y))[3]
                    for y in range(1, 3) for x in range(2, 4)] == [
                        reference.getpixel((x, y))
                        for y in range(1, 3) for x in range(2, 4)
                    ]
            assert result.getpixel((0, 0)) == original.getpixel((0, 0))
        with pytest.raises(ValueError, match="atlas dimensions"):
            replace_regions(
                original, [region], {0: replacement}, alpha_mode="reference",
                reference_alpha=invalid_reference,
            )
    finally:
        original.close()
        replacement.close()
        reference.close()
        invalid_reference.close()


@pytest.mark.parametrize("resampling", ["nearest", "smooth"])
def test_prepare_reference_alpha_resizes_channel_with_explicit_sampling(resampling):
    from src.core.alpha_processor import prepare_reference_alpha

    reference = Image.frombytes("RGBA", (2, 2), bytes([
        20, 30, 40, 0, 20, 30, 40, 64,
        20, 30, 40, 128, 20, 30, 40, 255,
    ]))
    try:
        with prepare_reference_alpha(reference, (4, 4), resampling=resampling) as alpha:
            assert alpha.mode == "L"
            assert alpha.size == (4, 4)
            if resampling == "nearest":
                assert alpha.getpixel((0, 0)) == 0
                assert alpha.getpixel((3, 0)) == 64
                assert alpha.getpixel((0, 3)) == 128
                assert alpha.getpixel((3, 3)) == 255
            else:
                assert set(alpha.getdata()) - {0, 64, 128, 255}
        with pytest.raises(ValueError):
            prepare_reference_alpha(reference, (4, 4), resampling="invalid")
    finally:
        reference.close()


def test_prepare_reference_alpha_preserves_aspect_ratio_and_origin_placement():
    from src.core.alpha_processor import prepare_reference_alpha

    reference = Image.frombytes("L", (2, 1), bytes([64, 128]))
    try:
        with prepare_reference_alpha(reference, (4, 4)) as alpha:
            assert alpha.size == (4, 4)
            with alpha.crop((0, 1, 4, 3)) as center:
                assert list(center.getdata()) == [64, 64, 128, 128] * 2
            with alpha.crop((0, 0, 4, 1)) as top, alpha.crop((0, 3, 4, 4)) as bottom:
                assert list(top.getdata()) == [0] * 4
                assert list(bottom.getdata()) == [0] * 4
    finally:
        reference.close()


def test_resize_atlas_remaps_shapes_and_preserves_exact_alpha_values():
    image = Image.new("RGBA", (8, 6), (30, 50, 70, 0))
    for y in range(6):
        for x in range(8):
            image.putpixel((x, y), (30, 50, 70, (0, 64, 128, 255)[(x + y) % 4]))
    regions = [
        {
            "name": "polygon", "x": 1, "y": 1, "width": 3, "height": 3,
            "points": [[0, 0], [2, 0], [2, 2], [0, 2]],
        },
        {
            "name": "masked", "x": 4, "y": 1, "width": 3, "height": 3,
            "mask_runs": [[0, 0, 3], [1, 0, 1], [1, 2, 3], [2, 0, 3]],
        },
    ]
    resized = nearest = None
    try:
        resized, mapped = resize_atlas(image, regions, (16, 12))
        nearest, _ = resize_atlas(image, regions, (16, 12), resampling="nearest")
        with resized.getchannel("A") as resized_alpha, \
                nearest.getchannel("A") as nearest_alpha:
            assert resized.size == (16, 12)
            assert set(resized_alpha.getdata()) == {0, 64, 128, 255}
            assert np.asarray(resized_alpha).tolist() == np.asarray(nearest_alpha).tolist()
            assert [(item["x"], item["y"], item["width"], item["height"])
                    for item in mapped] == [(2, 2, 6, 6), (8, 2, 6, 6)]
            assert mapped[0]["points"] == [[0, 0], [5, 0], [5, 5], [0, 5]]
            assert mapped[1]["mask_runs"]
            assert len(mask_runs_to_contours(
                mapped[1]["mask_runs"], (mapped[1]["width"], mapped[1]["height"])
            )) == 2
            assert [item["name"] for item in mapped] == ["polygon", "masked"]
        custom, custom_regions = resize_atlas(image, regions, (12, 12))
        try:
            assert custom.size == (12, 12)
            assert (custom_regions[0]["x"], custom_regions[0]["y"],
                    custom_regions[0]["width"], custom_regions[0]["height"]) == (
                        2, 2, 4, 6
                    )
        finally:
            custom.close()
        with pytest.raises(ValueError, match="pixel working limit"):
            resize_atlas(image, regions, (MAX_ATLAS_PIXELS + 1, 1))
    finally:
        if resized is not None:
            resized.close()
        if nearest is not None:
            nearest.close()
        image.close()


def test_split_touching_opaque_region_by_seed_is_disjoint_and_preserves_source():
    pixels = np.empty((4, 8, 4), dtype=np.uint8)
    pixels[:, :4] = (40, 180, 70, 173)
    pixels[:, 4:] = (160, 90, 35, 91)
    image = Image.fromarray(pixels, "RGBA")
    parent = {
        "name": "touching", "group": "props", "locked": False,
        "x": 0, "y": 0, "width": 8, "height": 4,
    }
    try:
        remainder, child = split_region_by_seed(
            image, parent, (1, 1), color_tolerance=0,
        )
        assert (child["x"], child["y"], child["width"], child["height"]) == (0, 0, 4, 4)
        assert (remainder["x"], remainder["y"],
                remainder["width"], remainder["height"]) == (0, 0, 8, 4)
        assert child["group"] == remainder["group"] == "props"
        assert child["locked"] is False
        child_pixels = {
            (child["x"] + x, child["y"] + y)
            for y, left, right in child["mask_runs"]
            for x in range(left, right)
        }
        remaining_pixels = {
            (remainder["x"] + x, remainder["y"] + y)
            for y, left, right in remainder["mask_runs"]
            for x in range(left, right)
        }
        assert child_pixels.isdisjoint(remaining_pixels)
        assert child_pixels | remaining_pixels == {
            (x, y) for y in range(4) for x in range(8)
        }
        assert np.array_equal(np.asarray(image), pixels)
        with pytest.raises(ValueError, match="inside the selected region"):
            split_region_by_seed(image, parent, (9, 1))
        with pytest.raises(ValueError, match="entire region"):
            split_region_by_seed(image, parent, (1, 1), color_tolerance=255)
    finally:
        image.close()


def test_batch_replace_regions_preserves_positions_alpha_and_unmatched_regions():
    original = Image.new("RGBA", (12, 8), (20, 40, 60, 180))
    original.putpixel((8, 3), (20, 40, 60, 0))
    first = Image.new("RGBA", (2, 2), (200, 30, 50, 255))
    second = Image.new("RGBA", (2, 2), (10, 200, 80, 255))
    regions = [
        {"name": "first", "x": 1, "y": 1, "width": 4, "height": 4},
        {"name": "second", "x": 7, "y": 1, "width": 4, "height": 4},
        {"name": "untouched", "x": 0, "y": 0, "width": 1, "height": 1},
    ]
    result = replace_regions(original, regions, {0: first, "second": second})
    assert result.getpixel((2, 2)) == (200, 30, 50, 180)
    assert result.getpixel((8, 3))[3] == 0
    assert result.getpixel((9, 2)) == (10, 200, 80, 180)
    assert result.getpixel((0, 0)) == original.getpixel((0, 0))
    original.close()
    first.close()
    second.close()
    result.close()


def test_wrapping_blends_edges_and_corners_once_while_protecting_alpha():
    pixels = np.zeros((8, 10, 4), dtype=np.uint8)
    pixels[..., 3] = 137
    pixels[:, 0, :3] = (0, 20, 40)
    pixels[:, -1, :3] = (200, 220, 240)
    pixels[0, :, :3] = (20, 40, 60)
    pixels[-1, :, :3] = (180, 200, 220)
    original = Image.fromarray(pixels, "RGBA")
    protected = Image.new("L", original.size, 0)
    protected.putpixel((0, 2), 255)
    result = correct_wrapping(
        original, horizontal=True, vertical=True, blend_width=2, protected=protected
    )
    array = np.asarray(result)
    assert np.array_equal(array[:2, 0], array[:2, -1])
    assert np.array_equal(array[3:, 0], array[3:, -1])
    assert np.array_equal(array[0], array[-1])
    assert array[2, 0, 3] == 137
    assert np.array_equal(array[2, 0], pixels[2, 0])
    assert np.array_equal(np.asarray(original), pixels)
    preview = tiled_preview(result, 3, 2)
    assert preview.size == (30, 16)
    assert preview.getpixel((0, 0)) == result.getpixel((0, 0))
    original.close()
    protected.close()
    result.close()
    preview.close()


def test_wrapping_uses_symmetric_four_corner_blend_from_original_pixels():
    pixels = np.full((6, 8, 4), (17, 23, 31, 101), dtype=np.uint8)
    pixels[:2, :2, :3] = 10
    pixels[:2, -2:, :3] = 50
    pixels[-2:, :2, :3] = 90
    pixels[-2:, -2:, :3] = 130
    pixels[:, :, 3] = np.arange(48, dtype=np.uint8).reshape(6, 8)
    original = Image.fromarray(pixels, "RGBA")
    protected = Image.new("L", original.size, 0)
    protected.putpixel((0, 0), 255)
    try:
        result = correct_wrapping(
            original, horizontal=True, vertical=True, blend_width=2,
            protected=protected,
        )
        try:
            output = np.asarray(result)
            corner_average = np.array((70, 70, 70), dtype=np.uint8)
            assert np.array_equal(output[0, 0], pixels[0, 0])
            for point in ((0, 7), (5, 0), (5, 7)):
                assert np.array_equal(output[point], (*corner_average, pixels[point][3]))
            assert np.array_equal(output[1, 1, :3], (40, 40, 40))
            assert np.array_equal(output[2, 3], pixels[2, 3])
            assert np.array_equal(output[:, :, 3], pixels[:, :, 3])
            assert np.array_equal(np.asarray(original), pixels)
        finally:
            result.close()
    finally:
        protected.close()
        original.close()


def test_wrapping_corner_chunks_match_single_chunk_result(monkeypatch):
    pixels = np.random.default_rng(91).integers(0, 256, (12, 14, 4), dtype=np.uint8)
    original = Image.fromarray(pixels, "RGBA")
    try:
        baseline = correct_wrapping(
            original, horizontal=True, vertical=True, blend_width=3,
        )
        try:
            monkeypatch.setattr(
                "src.core.texture_atlas.MATERIAL_MAP_CHUNK_PIXELS", 7
            )
            chunked = correct_wrapping(
                original, horizontal=True, vertical=True, blend_width=3,
            )
            try:
                assert np.array_equal(np.asarray(chunked), np.asarray(baseline))
            finally:
                chunked.close()
        finally:
            baseline.close()
    finally:
        original.close()


def test_tiled_preview_mirrors_alternate_columns_and_rows_without_mutating_source():
    pixels = np.array(
        [
            [[1, 2, 3, 4], [5, 6, 7, 8]],
            [[9, 10, 11, 12], [13, 14, 15, 16]],
        ],
        dtype=np.uint8,
    )
    original = Image.fromarray(pixels, "RGBA")
    preview = tiled_preview(original, 2, 2, mirror_x=True, mirror_y=True)
    expected = np.concatenate(
        [
            np.concatenate([pixels, pixels[:, ::-1]], axis=1),
            np.concatenate([pixels[::-1], pixels[::-1, ::-1]], axis=1),
        ],
        axis=0,
    )
    assert np.array_equal(np.asarray(preview), expected)
    assert np.array_equal(np.asarray(original), pixels)
    original.close()
    preview.close()


def test_tiled_preview_radial_symmetry_repeats_sector_and_preserves_source():
    original = Image.new("RGBA", (5, 5), (0, 0, 0, 0))
    original.putpixel((4, 4), (220, 30, 40, 173))
    try:
        preview = tiled_preview(original, radial_segments=4)
        try:
            assert preview.size == original.size
            assert [preview.getpixel(point) for point in (
                (4, 4), (0, 4), (0, 0), (4, 0),
            )] == [(220, 30, 40, 173)] * 4
            assert np.array_equal(np.asarray(original), np.pad(
                np.array([[[220, 30, 40, 173]]], dtype=np.uint8),
                ((4, 0), (4, 0), (0, 0)),
            ))
        finally:
            preview.close()
    finally:
        original.close()


@pytest.mark.parametrize("radial_segments", [True, 1, 33, 2.0])
def test_tiled_preview_rejects_invalid_radial_sector_counts(radial_segments):
    original = Image.new("RGBA", (2, 2), (10, 20, 30, 40))
    try:
        with pytest.raises(ValueError, match="Radial preview"):
            tiled_preview(original, radial_segments=radial_segments)
    finally:
        original.close()


def test_tiled_preview_bounds_radial_render_work(monkeypatch):
    original = Image.new("RGBA", (2, 2), (10, 20, 30, 40))
    try:
        monkeypatch.setattr("src.core.texture_atlas.MAX_RADIAL_PREVIEW_WORK", 15)
        with pytest.raises(ValueError, match="Radial preview"):
            tiled_preview(original, radial_segments=4)
    finally:
        original.close()


def test_radial_preview_ignores_unused_grid_output_bound(monkeypatch):
    original = Image.new("RGBA", (2, 2), (10, 20, 30, 40))
    try:
        monkeypatch.setattr("src.core.texture_atlas._validate_atlas", lambda _image: None)
        monkeypatch.setattr("src.core.texture_atlas.MAX_ATLAS_PIXELS", 16)
        preview = tiled_preview(original, 3, 3, radial_segments=2)
        try:
            assert preview.size == original.size
        finally:
            preview.close()
    finally:
        original.close()


@pytest.mark.parametrize("mirror_x,mirror_y", [(1, False), (False, None)])
def test_tiled_preview_requires_boolean_mirror_modes(mirror_x, mirror_y):
    original = Image.new("RGBA", (2, 2), (10, 20, 30, 40))
    with pytest.raises(ValueError, match="Tile preview"):
        tiled_preview(original, mirror_x=mirror_x, mirror_y=mirror_y)
    original.close()


def test_linked_edge_correction_preserves_alpha_and_unlinked_pixels():
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    pixels[..., :] = (10, 20, 30, 77)
    pixels[2:6, 3, :3] = (20, 40, 60)
    pixels[2:6, 7, :3] = (220, 200, 180)
    image = Image.fromarray(pixels, "RGBA")
    first = {"name": "left", "x": 1, "y": 2, "width": 3, "height": 4}
    second = {"name": "right", "x": 7, "y": 2, "width": 3, "height": 4}

    corrected = correct_linked_edges(
        image, first, "right", second, "left", blend_width=2
    )
    result = np.asarray(corrected)
    assert np.array_equal(result[2:6, 3, :3], result[2:6, 7, :3])
    assert np.array_equal(result[..., 3], pixels[..., 3])
    assert np.array_equal(result[:, :1], pixels[:, :1])
    assert np.array_equal(result[:, 4:7], pixels[:, 4:7])
    assert np.array_equal(result[:, 9:], pixels[:, 9:])
    assert np.array_equal(np.asarray(image), pixels)

    reversed_result = correct_linked_edges(
        image, first, "right", second, "left", reverse_alignment=True
    )
    reversed_pixels = np.asarray(reversed_result)
    assert np.array_equal(reversed_pixels[2, 3, :3], reversed_pixels[5, 7, :3])
    assert np.array_equal(reversed_pixels[5, 3, :3], reversed_pixels[2, 7, :3])
    image.close()
    corrected.close()
    reversed_result.close()


def test_linked_edge_correction_respects_irregular_region_mask():
    image = Image.new("RGBA", (10, 6), (0, 0, 0, 123))
    for y in range(4):
        image.putpixel((3, y + 1), (20, 30, 40, 123))
        image.putpixel((6, y + 1), (220, 210, 200, 123))
    first = {
        "name": "triangle", "x": 0, "y": 1, "width": 4, "height": 4,
        "points": [[0, 0], [3, 0], [0, 3]],
    }
    second = {"name": "rectangle", "x": 6, "y": 1, "width": 2, "height": 4}

    corrected = correct_linked_edges(image, first, "right", second, "left")
    assert corrected.getpixel((3, 1))[:3] == corrected.getpixel((6, 1))[:3]
    for y in range(2, 5):
        assert corrected.getpixel((3, y)) == image.getpixel((3, y))
        assert corrected.getpixel((6, y)) == image.getpixel((6, y))
    image.close()
    corrected.close()


def test_linked_opposite_edges_of_one_region_limit_overlapping_blend_bands():
    pixels = np.zeros((8, 10, 4), dtype=np.uint8)
    pixels[..., 3] = 91
    pixels[2:6, 2, :3] = (0, 20, 40)
    pixels[2:6, 7, :3] = (200, 220, 240)
    image = Image.fromarray(pixels, "RGBA")
    region = {"name": "connected", "x": 2, "y": 2, "width": 6, "height": 4}

    corrected = correct_linked_edges(
        image, region, "left", region, "right", blend_width=8
    )
    result = np.asarray(corrected)
    assert np.array_equal(result[2:6, 2, :3], result[2:6, 7, :3])
    assert np.array_equal(result[..., 3], pixels[..., 3])
    assert np.array_equal(result[2:6, 4:6], pixels[2:6, 4:6])
    image.close()
    corrected.close()


def test_multiple_linked_edges_average_shared_corners_and_preserve_alpha():
    pixels = np.full((14, 14, 4), (30, 40, 50, 117), dtype=np.uint8)
    pixels[2:6, 2:6, :3] = (20, 40, 60)
    pixels[2:6, 9:13, :3] = (220, 180, 140)
    pixels[9:13, 2:6, :3] = (100, 160, 220)
    image = Image.fromarray(pixels, "RGBA")
    first = {"name": "corner", "x": 2, "y": 2, "width": 4, "height": 4}
    right = {"name": "right", "x": 9, "y": 2, "width": 4, "height": 4}
    bottom = {"name": "bottom", "x": 2, "y": 9, "width": 4, "height": 4}
    links = [
        (first, "right", right, "left", False),
        (first, "bottom", bottom, "top", False),
    ]
    try:
        corrected = correct_linked_edges_many(
            image, links, blend_width=2, strength=1,
        )
        try:
            result = np.asarray(corrected)
            # The shared corner is influenced by both pairings from the same
            # source snapshot rather than whichever edge happened to run last.
            expected = np.rint(
                ((pixels[5, 5, :3].astype(np.float32)
                  + pixels[5, 9, :3].astype(np.float32)) / 2
                 + (pixels[5, 5, :3].astype(np.float32)
                    + pixels[9, 5, :3].astype(np.float32)) / 2) / 2
            ).astype(np.uint8)
            assert np.array_equal(result[5, 5, :3], expected)
            assert np.array_equal(result[..., 3], pixels[..., 3])
            assert np.array_equal(result[0, :], pixels[0, :])
            assert np.array_equal(np.asarray(image), pixels)
        finally:
            corrected.close()

        protected = Image.new("L", image.size, 0)
        protected.putpixel((5, 5), 255)
        try:
            protected_result = correct_linked_edges_many(
                image, links, blend_width=2, strength=0.5,
                protected=protected,
            )
            try:
                protected_pixels = np.asarray(protected_result)
                assert np.array_equal(protected_pixels[5, 5], pixels[5, 5])
                assert not np.array_equal(protected_pixels[5, 9, :3], pixels[5, 9, :3])
                assert np.array_equal(protected_pixels[..., 3], pixels[..., 3])
            finally:
                protected_result.close()
        finally:
            protected.close()
    finally:
        image.close()


def test_multiple_linked_edges_validate_controls_and_bound_work():
    image = Image.new("RGBA", (8, 8), (1, 2, 3, 4))
    region = {"name": "r", "x": 0, "y": 0, "width": 4, "height": 4}
    link = (region, "right", region, "left", False)
    try:
        with pytest.raises(ValueError, match="multi-edge"):
            correct_linked_edges_many(image, [])
        with pytest.raises(ValueError, match="multi-edge"):
            correct_linked_edges_many(image, [link], blend_width=True)
        with pytest.raises(ValueError, match="self-connected"):
            correct_linked_edges_many(
                image, [(region, "left", region, "top", False)]
            )
    finally:
        image.close()


def test_project_template_and_batch_extraction_persist_safely(tmp_path):
    image = Image.new("RGBA", (8, 8), (10, 20, 30, 40))
    regions = [
        {"name": "Face/Front", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Face/Front", "x": 4, "y": 4, "width": 4, "height": 4},
    ]
    project = tmp_path / "atlas.atlas.json"
    save_project(project, str(tmp_path / "atlas.png"), image.size, regions,
                 {"wrap_horizontal": True, "strength": 0.6})
    loaded = load_project(project)
    assert loaded["regions"] == regions
    assert loaded["settings"]["wrap_horizontal"] is True
    extracted = extract_regions(image, regions)
    assert [name for name, _ in extracted] == ["Face_Front", "Face_Front_2"]
    outputs = save_extractions(tmp_path / "regions", extracted)
    sizes = []
    for path in outputs:
        with Image.open(path) as piece:
            sizes.append(piece.size)
    assert sizes == [(4, 4), (4, 4)]
    with pytest.raises(FileExistsError):
        save_extractions(tmp_path / "regions", extracted)

    raw = json.loads(project.read_text())
    raw["regions"][0]["x"] = -1
    project.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="outside"):
        load_project(project)
    image.close()
    for _, piece in extracted:
        piece.close()
