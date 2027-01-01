from collections import deque
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

import src.core.seed_color_region as seed_region
from src.core.seed_color_region import (
    MAX_SEED_IMAGE_PIXELS,
    MAX_SEED_REGION_RUNS,
    SeedSelectionCancelled,
    detect_seed_color_region,
    rank_seed_color_candidates,
)
from src.core.texture_atlas import extract_region


def selected(region, size):
    mask = np.zeros((size[1], size[0]), dtype=bool)
    if region is not None:
        for y, left, right in region["mask_runs"]:
            mask[region["y"] + y, region["x"] + left:region["x"] + right] = True
    return mask


def test_irregular_transparent_region_preserves_alpha_holes_and_placement():
    pixels = np.zeros((10, 12, 4), dtype=np.uint8)
    pixels[2:8, 3:10] = (40, 120, 60, 200)
    pixels[4:6, 5:7, 3] = 0
    pixels[2:4, 8:10, 3] = 0
    pixels[7, 3:6, 3] = [1, 50, 128]
    pixels[1, 2] = (40, 120, 60, 255)  # diagonal only
    pixels[4, 5, :3] = (40, 120, 60)  # hidden color in hole
    image = Image.fromarray(pixels)

    region = detect_seed_color_region(image, (3, 2))
    assert {key: region[key] for key in ("x", "y", "width", "height")} == {
        "x": 3, "y": 2, "width": 7, "height": 6,
    }
    expected = pixels[:, :, 3] != 0
    expected[1, 2] = False
    assert np.array_equal(selected(region, image.size), expected)
    extracted = extract_region(image, region)
    try:
        expected_alpha = pixels[2:8, 3:10, 3]
        assert np.array_equal(np.asarray(extracted)[:, :, 3], expected_alpha)
    finally:
        extracted.close()
        image.close()


def test_eight_connected_selection_includes_diagonals_only_when_requested():
    pixels = np.asarray([
        [(80, 100, 120, 255), (10, 20, 30, 255)],
        [(40, 50, 60, 255), (81, 100, 120, 255)],
    ], dtype=np.uint8)
    image = Image.fromarray(pixels, "RGBA")
    try:
        four = detect_seed_color_region(image, (0, 0), color_tolerance=1)
        eight = detect_seed_color_region(
            image, (0, 0), color_tolerance=1, connectivity=8,
        )
        assert selected(four, image.size).sum() == 1
        assert selected(eight, image.size).sum() == 2

        gradient_limited = detect_seed_color_region(
            image, (0, 0), color_tolerance=255, gradient_tolerance=0,
            connectivity=8,
        )
        assert selected(gradient_limited, image.size).sum() == 1
        gradient_open = detect_seed_color_region(
            image, (0, 0), color_tolerance=255, gradient_tolerance=255,
            connectivity=8,
        )
        assert selected(gradient_open, image.size).sum() == 4
    finally:
        image.close()


def test_material_candidates_rank_distinct_sensitivity_previews():
    pixels = np.full((12, 16, 4), (24, 26, 28, 255), dtype=np.uint8)
    pixels[2:10, 2:14, :3] = (110, 85, 55)
    pixels[2:10, 2:8, :3] = (112, 86, 56)
    pixels[2:10, 8:14, :3] = (120, 92, 60)
    image = Image.fromarray(pixels, "RGBA")
    try:
        candidates = rank_seed_color_candidates(
            image, (3, 4), color_tolerance=12, alpha_tolerance=0,
            gradient_tolerance=18, texture_tolerance=18, connectivity=4,
        )
        assert candidates
        assert [item["confidence"] for item in candidates] == sorted(
            (item["confidence"] for item in candidates), reverse=True
        )
        assert all(0 <= item["confidence"] <= 100 for item in candidates)
        assert all(item["pixels"] > 0 for item in candidates)
        assert len({
            tuple(tuple(run) for run in item["region"]["mask_runs"])
            for item in candidates
        }) == len(candidates)
        assert {item["label"] for item in candidates} <= {
            "Conservative", "Balanced", "Exploratory",
        }
    finally:
        image.close()


def test_direction_aware_material_selection_separates_touching_stripes():
    yy, xx = np.mgrid[:64, :64]
    vertical = np.where((xx // 3) % 2, 170, 70)
    horizontal = np.where((yy // 3) % 2, 170, 70)
    value = np.where(xx < 32, vertical, horizontal).astype(np.uint8)
    pixels = np.dstack((
        value, value, value, np.full((64, 64), 199, dtype=np.uint8),
    ))
    pixels[20:24, 16:20, 3] = 0
    with Image.fromarray(pixels, "RGBA") as image:
        options = dict(color_tolerance=255, texture_tolerance=255)
        plain = detect_seed_color_region(image, (12, 30), **options)
        directional = detect_seed_color_region(
            image, (12, 30), direction_tolerance=64, **options,
        )
        candidates = rank_seed_color_candidates(
            image, (12, 30), direction_tolerance=64, **options,
        )
        plain_mask = selected(plain, image.size)
        mask = selected(directional, image.size)
        assert plain_mask[:, 40:].sum() > 1000
        assert mask[:, :28].sum() > 1500
        assert mask[:, 40:].sum() == 0
        assert not mask[20:24, 16:20].any()
        assert any(item["direction_score"] is not None for item in candidates)
        assert all(0 <= item["confidence"] <= 100 for item in candidates)
        with extract_region(image, directional) as extracted:
            with extracted.getchannel("A") as alpha:
                alpha_pixels = np.asarray(alpha)
                assert 199 in alpha_pixels
                assert set(np.unique(alpha_pixels)) <= {0, 199}


def test_direction_features_match_across_tile_boundaries_and_ignore_hidden_rgb():
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, (33, 47, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    pixels[8:17, 15:23, 3] = 0
    altered = pixels.copy()
    altered[8:17, 15:23, :3] = 255 - altered[8:17, 15:23, :3]
    with patch.object(seed_region, "_WORK_CHUNK_PIXELS", 100_000):
        expected = seed_region._material_direction(pixels)
    with patch.object(seed_region, "_WORK_CHUNK_PIXELS", 141):
        tiled = seed_region._material_direction(pixels)
        hidden_changed = seed_region._material_direction(altered)
    np.testing.assert_array_equal(tiled, expected)
    np.testing.assert_array_equal(hidden_changed, expected)


def test_material_candidate_features_are_prepared_once_and_cancellable():
    _, xx = np.mgrid[:64, :64]
    value = np.where((xx // 3) % 2, 170, 70).astype(np.uint8)
    pixels = np.dstack((
        value, value, value, np.full((64, 64), 255, dtype=np.uint8),
    ))
    with Image.fromarray(pixels, "RGBA") as image, patch.object(
            seed_region, "_material_features",
            wraps=seed_region._material_features) as features, patch.object(
                seed_region, "_material_direction",
                wraps=seed_region._material_direction) as direction:
        candidates = rank_seed_color_candidates(
            image, (12, 30), color_tolerance=255, texture_tolerance=255,
            direction_tolerance=64,
        )
        assert candidates
        assert features.call_count == 1
        assert direction.call_count == 1
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        return checks > 4

    with patch.object(seed_region, "_WORK_CHUNK_PIXELS", 512):
        with pytest.raises(SeedSelectionCancelled):
            seed_region._material_direction(pixels, cancel)


@pytest.mark.parametrize("value", [-1, 256, True, 2.5])
def test_invalid_direction_tolerance(value):
    with Image.new("RGBA", (4, 4), (0, 0, 0, 255)) as image:
        with pytest.raises(ValueError, match="direction tolerance"):
            detect_seed_color_region(image, (0, 0), direction_tolerance=value)
        with pytest.raises(ValueError, match="direction tolerance"):
            rank_seed_color_candidates(image, (0, 0), direction_tolerance=value)


def test_candidate_confidence_rewards_mask_stability_across_sensitivity():
    pixels = np.full((8, 8, 4), (70, 80, 90, 255), dtype=np.uint8)
    image = Image.fromarray(pixels)

    def candidate_region(size):
        return {
            "x": 0, "y": 0, "width": size, "height": size,
            "mask_runs": [[row, 0, size] for row in range(size)],
        }

    def rank_with_sizes(sizes):
        profile_index = 0

        def detector(_image, _seed, **_options):
            nonlocal profile_index
            size = sizes[profile_index]
            profile_index += 1
            return candidate_region(size)

        return rank_seed_color_candidates(
            image, (0, 0), color_tolerance=10, alpha_tolerance=0,
            detector=detector,
        )

    try:
        stable = rank_with_sizes((3, 3, 3))
        drifting = rank_with_sizes((2, 3, 4))

        assert len(stable) == 1
        assert stable[0]["stability_score"] == 100
        balanced = next(item for item in drifting if item["label"] == "Balanced")
        assert balanced["stability_score"] == 50
        assert stable[0]["confidence"] > balanced["confidence"]
    finally:
        image.close()


def test_candidate_color_score_handles_rgb_decreases_without_uint8_wrap():
    pixels = np.asarray([[
        (240, 240, 240, 255), (250, 250, 250, 255),
    ]], dtype=np.uint8)
    with Image.fromarray(pixels, "RGBA") as image:
        candidate = rank_seed_color_candidates(
            image, (1, 0), color_tolerance=20, alpha_tolerance=0,
        )[0]
    assert candidate["label"] == "Conservative"
    assert candidate["pixels"] == 2
    assert candidate["color_score"] == pytest.approx(
        100 * (1 - 5 / (20 * candidate["factor"]))
    )


def test_opaque_wood_seed_relative_color_and_alpha_tolerances():
    pixels = np.full((5, 9, 4), (30, 30, 30, 255), dtype=np.uint8)
    pixels[1:4, 1:8] = (100, 65, 30, 255)
    pixels[1:4, 2] = (105, 63, 30, 255)
    pixels[1:4, 3] = (110, 63, 30, 255)
    pixels[1:4, 4] = (111, 63, 30, 255)
    image = Image.fromarray(pixels).convert("RGB")
    try:
        region = detect_seed_color_region(image, (1, 2), color_tolerance=10,
                                          alpha_tolerance=0)
        assert (region["x"], region["y"], region["width"], region["height"]) == (
            1, 1, 3, 3,
        )
        assert selected(region, image.size).sum() == 9
        # The region cannot drift through 111 into later seed-colored wood.
        assert not selected(region, image.size)[2, 5]
    finally:
        image.close()


def test_local_gradient_grows_texture_but_stops_at_edges_and_seed_bound():
    pixels = np.zeros((3, 8, 4), dtype=np.uint8)
    pixels[1, :, 3] = 255
    pixels[1, :, :3] = np.array(
        [(10, 20, 30), (20, 30, 40), (30, 40, 50), (40, 50, 60),
         (60, 70, 80), (70, 80, 90), (80, 90, 100), (90, 100, 110)],
        dtype=np.uint8,
    )
    image = Image.fromarray(pixels)
    try:
        # Local steps join the gradual texture; the 20-level edge stops growth.
        region = detect_seed_color_region(
            image, (0, 1), color_tolerance=80, gradient_tolerance=10,
        )
        assert np.array_equal(selected(region, image.size)[1], [1, 1, 1, 1, 0, 0, 0, 0])

        # Even without an edge, color drift cannot exceed the seed-relative bound.
        bounded = detect_seed_color_region(
            image, (0, 1), color_tolerance=20, gradient_tolerance=10,
        )
        assert np.array_equal(selected(bounded, image.size)[1], [1, 1, 1, 0, 0, 0, 0, 0])
        assert detect_seed_color_region(
            image, (0, 1), color_tolerance=80, gradient_tolerance=9,
        )["mask_runs"] == [[0, 0, 1]]
    finally:
        image.close()


def test_local_gradient_keeps_alpha_holes_and_excludes_transparent_seed():
    pixels = np.zeros((1, 5, 4), dtype=np.uint8)
    pixels[0, :, :3] = [(10, 10, 10), (15, 15, 15), (20, 20, 20),
                         (25, 25, 25), (30, 30, 30)]
    pixels[0, :, 3] = [100, 80, 0, 80, 100]
    image = Image.fromarray(pixels)
    try:
        region = detect_seed_color_region(
            image, (0, 0), color_tolerance=20, alpha_tolerance=255,
            gradient_tolerance=5,
        )
        assert np.array_equal(selected(region, image.size), [[1, 1, 0, 0, 0]])
        assert detect_seed_color_region(
            image, (2, 0), color_tolerance=20, gradient_tolerance=5,
        ) is None
    finally:
        image.close()


def test_local_pattern_matching_separates_repeating_texture_from_flat_material():
    pixels = np.full((15, 30, 4), (150, 150, 150, 255), dtype=np.uint8)
    checker = np.indices((15, 16)).sum(axis=0) % 2
    pixels[:, :16, :3] = np.where(
        checker[:, :, None] == 0, (120, 120, 120), (180, 180, 180),
    )
    image = Image.fromarray(pixels)
    try:
        region = detect_seed_color_region(
            image, (5, 7), color_tolerance=8, texture_tolerance=2,
        )
        mask = selected(region, image.size)
        assert mask[7, 7]
        assert not mask[:, 20:].any()
        assert mask.sum() > 100
        assert mask.sum() < 15 * 16
        assert region["x"] == 0
        assert region["x"] + region["width"] < 30
    finally:
        image.close()


def test_foliage_soft_edges_and_alpha_tolerance():
    pixels = np.zeros((7, 8, 4), dtype=np.uint8)
    pixels[1:6, 1:7] = (30, 130, 45, 200)
    pixels[1, 2:6, 3] = [20, 70, 130, 200]
    pixels[3, 4] = (90, 130, 45, 200)
    image = Image.fromarray(pixels)
    try:
        broad = detect_seed_color_region(image, (2, 2), color_tolerance=5)
        mask = selected(broad, image.size)
        assert mask[1, 2] and mask[1, 3] and not mask[3, 4]
        narrow = detect_seed_color_region(image, (2, 2), color_tolerance=5,
                                           alpha_tolerance=70)
        assert not selected(narrow, image.size)[1, 2]
        assert selected(narrow, image.size)[1, 4]
        assert detect_seed_color_region(image, (0, 0)) is None
    finally:
        image.close()


def test_palette_transparency_and_inclusive_seed_alpha_tolerance():
    image = Image.new("P", (5, 1))
    image.putpalette([30, 130, 45, 30, 130, 45, 30, 130, 45] + [0] * 759)
    image.putdata([0, 1, 2, 1, 0])
    image.info["transparency"] = bytes([0, 100, 150])
    try:
        region = detect_seed_color_region(image, (1, 0), alpha_tolerance=50)
        assert region == {
            "x": 1, "y": 0, "width": 3, "height": 1,
            "mask_runs": [[0, 0, 3]],
        }
        extracted = extract_region(image, region)
        try:
            assert np.asarray(extracted)[0, :, 3].tolist() == [100, 150, 100]
        finally:
            extracted.close()
        narrow = detect_seed_color_region(image, (1, 0), alpha_tolerance=49)
        assert narrow["mask_runs"] == [[0, 0, 1]]
    finally:
        image.close()


def test_matches_reference_flood_fill_for_random_images():
    rng = np.random.default_rng(42)
    for _ in range(50):
        pixels = rng.integers(0, 4, (9, 11, 4), dtype=np.uint8) * 40
        x, y = int(rng.integers(11)), int(rng.integers(9))
        tolerance, alpha_tolerance = 40, 80
        image = Image.fromarray(pixels)
        try:
            region = detect_seed_color_region(
                image, (x, y), color_tolerance=tolerance,
                alpha_tolerance=alpha_tolerance,
            )
            expected = np.zeros((9, 11), dtype=bool)
            if pixels[y, x, 3]:
                reference = pixels[y, x].astype(int)
                queue = deque([(y, x)])
                while queue:
                    row, col = queue.popleft()
                    if not (0 <= row < 9 and 0 <= col < 11) or expected[row, col]:
                        continue
                    pixel = pixels[row, col].astype(int)
                    diff = abs(pixel - reference)
                    if not pixel[3] or max(diff[:3]) > tolerance or diff[3] > alpha_tolerance:
                        continue
                    expected[row, col] = True
                    queue.extend(((row - 1, col), (row + 1, col),
                                  (row, col - 1), (row, col + 1)))
            assert np.array_equal(selected(region, image.size), expected)
            if region:
                ys, xs = np.where(expected)
                assert (region["x"], region["y"], region["width"], region["height"]) == (
                    xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1,
                )
        finally:
            image.close()


@pytest.mark.parametrize("connectivity", [4, 8])
def test_local_gradient_matches_bounded_reference_flood_fill(connectivity):
    rng = np.random.default_rng(7)
    for _ in range(40):
        pixels = rng.integers(0, 6, (7, 9, 4), dtype=np.uint8) * 40
        x, y = int(rng.integers(9)), int(rng.integers(7))
        color_tolerance, alpha_tolerance, gradient_tolerance = 80, 120, 40
        image = Image.fromarray(pixels)
        try:
            region = detect_seed_color_region(
                image, (x, y), color_tolerance=color_tolerance,
                alpha_tolerance=alpha_tolerance,
                gradient_tolerance=gradient_tolerance,
                connectivity=connectivity,
            )
            expected = np.zeros((7, 9), dtype=bool)
            reference = pixels[y, x].astype(int)
            queue = deque([(y, x)])
            while queue:
                row, col = queue.popleft()
                if not (0 <= row < 7 and 0 <= col < 9) or expected[row, col]:
                    continue
                pixel = pixels[row, col].astype(int)
                diff = np.abs(pixel - reference)
                if (not pixel[3] or np.any(diff[:3] > color_tolerance)
                        or diff[3] > alpha_tolerance):
                    continue
                expected[row, col] = True
                neighbors = [(row - 1, col), (row + 1, col),
                             (row, col - 1), (row, col + 1)]
                if connectivity == 8:
                    neighbors.extend((row + dy, col + dx)
                                     for dy in (-1, 1) for dx in (-1, 1))
                for next_row, next_col in neighbors:
                    if 0 <= next_row < 7 and 0 <= next_col < 9:
                        neighbor = pixels[next_row, next_col].astype(int)
                        if np.all(np.abs(pixel[:3] - neighbor[:3])
                                  <= gradient_tolerance):
                            queue.append((next_row, next_col))
            assert np.array_equal(selected(region, image.size), expected)
        finally:
            image.close()


@pytest.mark.parametrize("seed", [None, [0, 0], (True, 0), (0.0, 0), (-1, 0), (2, 0), (0, 2), (0,)])
def test_invalid_seeds(seed):
    with Image.new("RGB", (2, 2)) as image, pytest.raises(ValueError, match="seed"):
        detect_seed_color_region(image, seed)


@pytest.mark.parametrize("settings", [
    {"color_tolerance": -1}, {"color_tolerance": 256}, {"color_tolerance": True},
    {"alpha_tolerance": -1}, {"alpha_tolerance": 256}, {"alpha_tolerance": 1.0},
])
def test_invalid_tolerances(settings):
    with Image.new("RGB", (2, 2)) as image, pytest.raises(ValueError, match="tolerances"):
        detect_seed_color_region(image, (0, 0), **settings)


@pytest.mark.parametrize("value", [-1, 256, True, 1.0])
def test_invalid_gradient_tolerance(value):
    with Image.new("RGB", (2, 2)) as image, pytest.raises(ValueError, match="gradient tolerance"):
        detect_seed_color_region(image, (0, 0), gradient_tolerance=value)


@pytest.mark.parametrize("value", [-1, 256, True, 1.0])
def test_invalid_texture_tolerance(value):
    with Image.new("RGB", (2, 2)) as image, pytest.raises(ValueError, match="texture tolerance"):
        detect_seed_color_region(image, (0, 0), texture_tolerance=value)


def test_pixel_and_fragmentation_limits_are_explicit():
    with pytest.raises(ValueError, match="Pillow"):
        detect_seed_color_region(None, (0, 0))
    with Image.new("1", (MAX_SEED_IMAGE_PIXELS + 1, 1)) as image:
        with pytest.raises(ValueError, match="pixel limit"):
            detect_seed_color_region(image, (0, 0))
    # One connected comb has more runs than the cap despite its small area.
    height = 2 * (MAX_SEED_REGION_RUNS // 129 + 2) + 1
    pixels = np.zeros((height, 257, 4), dtype=np.uint8)
    pixels[::2, :, :] = 255
    pixels[1::2, ::2, :] = 255
    with Image.fromarray(pixels) as image:
        with pytest.raises(ValueError, match="run limit"):
            detect_seed_color_region(image, (0, 0))


def test_full_size_uniform_region_stays_within_limits():
    with Image.new("RGBA", (1024, 1024), (8, 9, 10, 127)) as image:
        region = detect_seed_color_region(image, (1023, 1023))
    assert (region["x"], region["y"], region["width"], region["height"]) == (
        0, 0, 1024, 1024,
    )
    assert len(region["mask_runs"]) == 1024
    assert region["mask_runs"][0] == [0, 0, 1024]
    assert region["mask_runs"][-1] == [1023, 0, 1024]


def test_hd_connected_selection_exceeds_legacy_pixel_limit():
    with Image.new("RGBA", (4096, 2048), (8, 9, 10, 127)) as image:
        region = detect_seed_color_region(image, (4095, 2047))
    assert image.width * image.height > 1_048_576
    assert image.width * image.height <= MAX_SEED_IMAGE_PIXELS
    assert (region["x"], region["y"], region["width"], region["height"]) == (
        0, 0, 4096, 2048,
    )
    assert len(region["mask_runs"]) == 2048
    assert region["mask_runs"][-1] == [2047, 0, 4096]


def test_connected_selection_cooperatively_reports_and_honors_cancel():
    progress = []
    image = Image.new("RGBA", (128, 128), (8, 9, 10, 255))
    try:
        with pytest.raises(SeedSelectionCancelled, match="cancelled"):
            detect_seed_color_region(
                image, (0, 0),
                cancel_check=lambda: bool(progress),
                progress_callback=lambda current, total: progress.append(
                    (current, total)
                ),
            )
    finally:
        image.close()
    assert progress
    assert progress[0][1] == 128
    assert 0 < progress[0][0] < progress[0][1]


def test_eight_connected_gradient_can_cross_diagonally_inside_a_span():
    pixels = np.array([
        [(100, 100, 100, 255), (104, 104, 104, 255)],
        [(0, 0, 0, 0), (96, 96, 96, 255)],
    ], dtype=np.uint8)
    with Image.fromarray(pixels) as image:
        region = detect_seed_color_region(
            image, (0, 0), color_tolerance=10, gradient_tolerance=4,
            connectivity=8,
        )
        assert np.array_equal(selected(region, image.size), [[1, 1], [0, 1]])


def test_link_work_is_tiled_and_cancellable(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 8)
    pixels = np.arange(60, dtype=np.uint8).reshape(4, 5, 3)
    expected = np.max(np.abs(
        pixels[:, 1:].astype(int) - pixels[:, :-1].astype(int),
    ), axis=2) <= 3
    assert np.array_equal(seed_region._neighbor_links(
        pixels[:, 1:], pixels[:, :-1], 3,
    ), expected)
    tiles = list(seed_region._tiles(4, 17))
    assert all((rows.stop - rows.start) * (cols.stop - cols.start) <= 8
               for rows, cols in tiles)
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        return checks == 2

    with pytest.raises(SeedSelectionCancelled):
        seed_region._neighbor_links(pixels[:, 1:], pixels[:, :-1], 3, cancel)
    assert checks == 2


def test_cancellation_during_eligibility_preparation(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 8)
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        return checks == 4

    with Image.new("RGBA", (16, 2), "white") as image:
        with pytest.raises(SeedSelectionCancelled):
            detect_seed_color_region(image, (0, 0), cancel_check=cancel)
    assert checks == 4


def test_candidate_edge_scoring_matches_reference_across_tiles(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 5)
    rng = np.random.default_rng(912)
    pixels = rng.integers(0, 256, (5, 7, 4), dtype=np.uint8)
    mask = np.array([
        [1, 1, 0, 0, 0, 1, 1],
        [0, 1, 1, 0, 1, 1, 0],
        [0, 0, 1, 1, 1, 0, 0],
        [1, 0, 0, 1, 0, 1, 1],
        [1, 1, 0, 0, 0, 1, 1],
    ], dtype=bool)
    runs = []
    for y, row in enumerate(mask):
        for x in range(len(row)):
            if row[x] and (x == 0 or not row[x - 1]):
                end = x + 1
                while end < len(row) and row[end]:
                    end += 1
                runs.append([y, x, end])
    region = {"x": 0, "y": 0, "width": 7, "height": 5, "mask_runs": runs}
    with Image.fromarray(pixels) as image:
        candidate = rank_seed_color_candidates(
            image, (0, 0), gradient_tolerance=255,
            detector=lambda *_args, **_kwargs: region,
        )[0]
    differences = []
    for y, x in zip(*np.where(mask)):
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < 5 and 0 <= nx < 7 and not mask[ny, nx]:
                alpha = int(pixels[y, x, 3])
                neighbor_alpha = int(pixels[ny, nx, 3])
                rgb_difference = np.abs(
                    pixels[y, x, :3].astype(int) - pixels[ny, nx, :3].astype(int)
                ) * min(alpha, neighbor_alpha) // 255
                differences.extend(np.maximum(
                    rgb_difference, abs(alpha - neighbor_alpha),
                ))
    expected = min(100.0, np.mean(differences) / (255 * 0.72) * 100)
    assert candidate["edge_score"] == pytest.approx(expected)


def test_alpha_weighted_box_mean_matches_reference_across_tiles(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 7)
    rng = np.random.default_rng(42)
    rgb = rng.integers(0, 256, (6, 9, 3), dtype=np.uint8)
    alpha = rng.integers(0, 256, (6, 9), dtype=np.uint8)
    alpha[:3, :3] = 0
    expected = np.zeros_like(rgb)
    padded_rgb = np.pad(rgb, ((2, 2), (2, 2), (0, 0)), mode="edge")
    padded_alpha = np.pad(alpha, 2, mode="edge").astype(np.int64)
    for y in range(6):
        for x in range(9):
            weights = padded_alpha[y:y + 5, x:x + 5]
            denominator = weights.sum()
            if denominator:
                total = (padded_rgb[y:y + 5, x:x + 5].astype(np.int64)
                         * weights[:, :, None]).sum(axis=(0, 1))
                expected[y, x] = (total + denominator // 2) // denominator
    assert np.array_equal(seed_region._weighted_box_mean(rgb, alpha), expected)


def test_alpha_weighted_box_mean_cancels_between_tiles(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 8)
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        return checks == 2

    with pytest.raises(SeedSelectionCancelled):
        seed_region._weighted_box_mean(
            np.ones((5, 5, 3), dtype=np.uint8),
            np.ones((5, 5), dtype=np.uint8), cancel,
        )
    assert checks == 2


@pytest.mark.parametrize("texture_tolerance", [None, 4])
def test_hidden_rgb_does_not_change_selection_or_suggestion_confidence(texture_tolerance):
    rng = np.random.default_rng(13)
    pixels = np.zeros((14, 18, 4), dtype=np.uint8)
    pixels[3:11, 4:14] = (100, 145, 75, 255)
    pixels[3, 5:13, 3] = np.arange(8, dtype=np.uint8) * 28 + 20
    variant = pixels.copy()
    hidden = variant[:, :, 3] == 0
    variant[hidden, :3] = rng.integers(0, 256, (hidden.sum(), 3), dtype=np.uint8)
    options = dict(color_tolerance=10, texture_tolerance=texture_tolerance)
    with Image.fromarray(pixels) as first, Image.fromarray(variant) as second:
        region = detect_seed_color_region(first, (8, 6), **options)
        assert region == detect_seed_color_region(second, (8, 6), **options)
        assert selected(region, first.size)[3:11, 4:14].all()
        assert rank_seed_color_candidates(first, (8, 6), **options) == (
            rank_seed_color_candidates(second, (8, 6), **options)
        )


def test_candidate_edge_confidence_recognizes_alpha_boundary():
    region = {"x": 1, "y": 1, "width": 3, "height": 3,
              "mask_runs": [[row, 0, 3] for row in range(3)]}
    pixels = np.full((5, 5, 4), (80, 90, 100, 255), dtype=np.uint8)

    def score(data):
        with Image.fromarray(data) as image:
            return rank_seed_color_candidates(
                image, (2, 2), gradient_tolerance=24,
                detector=lambda *_args, **_kwargs: region,
            )[0]

    flat = score(pixels)
    pixels[:, :, 3] = 0
    pixels[1:4, 1:4, 3] = 255
    outlined = score(pixels)
    assert flat["edge_score"] == 0
    assert outlined["edge_score"] == 100
    assert outlined["confidence"] > flat["confidence"]


def test_candidate_scoring_cancels_within_long_run(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 4)
    original_subtract = np.subtract
    cancelled = False

    def subtract(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return original_subtract(*args, **kwargs)

    monkeypatch.setattr(seed_region.np, "subtract", subtract)
    region = {"x": 0, "y": 0, "width": 12, "height": 1,
              "mask_runs": [[0, 0, 12]]}
    with Image.new("RGBA", (12, 1), "white") as image:
        with pytest.raises(SeedSelectionCancelled):
            rank_seed_color_candidates(
                image, (0, 0), detector=lambda *_args, **_kwargs: region,
                cancel_check=lambda: cancelled,
            )


def test_candidate_edge_scoring_cancels_between_tiles(monkeypatch):
    monkeypatch.setattr(seed_region, "_WORK_CHUNK_PIXELS", 4)
    original_tiles = seed_region._tiles
    cancelled = False

    def tiles(*args):
        nonlocal cancelled
        for tile in original_tiles(*args):
            yield tile
            cancelled = True

    monkeypatch.setattr(seed_region, "_tiles", tiles)
    region = {"x": 0, "y": 0, "width": 4, "height": 4,
              "mask_runs": [[row, 0, 4] for row in range(4)]}
    with Image.new("RGBA", (4, 4), "white") as image:
        with pytest.raises(SeedSelectionCancelled):
            rank_seed_color_candidates(
                image, (0, 0), detector=lambda *_args, **_kwargs: region,
                cancel_check=lambda: cancelled,
            )
    assert cancelled


def test_long_span_honors_cancel_during_discovery():
    checks = 0

    def cancel():
        nonlocal checks
        checks += 1
        return checks == 4

    with Image.new("RGBA", (16_384, 1), "white") as image:
        with pytest.raises(SeedSelectionCancelled):
            detect_seed_color_region(image, (0, 0), cancel_check=cancel)
    assert checks == 4


def test_cancellation_requested_by_final_progress_callback_is_honored():
    cancelled = False

    def progress(current, total):
        nonlocal cancelled
        cancelled = current == total

    with Image.new("RGBA", (1, 1), "white") as image:
        with pytest.raises(SeedSelectionCancelled):
            detect_seed_color_region(
                image, (0, 0), cancel_check=lambda: cancelled,
                progress_callback=progress,
            )
