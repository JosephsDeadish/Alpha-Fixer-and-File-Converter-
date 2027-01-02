from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageDraw

from src.core import texture_atlas


def test_fold_guides_deform_sampling_mesh_without_moving_boundary():
    rows = columns = 5
    identity = [
        [x / (columns - 1), y / (rows - 1)]
        for y in range(rows) for x in range(columns)
    ]
    folded = texture_atlas.build_fold_guided_sampling_mesh(
        identity, rows, columns, [{
            "start": [0.1, 0.5], "end": [0.9, 0.5], "strength": 90,
        }],
    )
    assert folded != identity
    assert folded[0] == identity[0]
    assert folded[columns - 1] == identity[columns - 1]
    assert folded[-columns:] == identity[-columns:]
    assert all(folded[row * columns][0] == identity[row * columns][0]
               for row in range(rows))
    texture_atlas.validate_material_sampling_mesh(folded, rows, columns)


@pytest.mark.parametrize("guide", [
    {"start": [-0.1, 0.5], "end": [0.9, 0.5], "strength": 30},
    {"start": [0.2, 0.5], "end": [0.2, 0.5], "strength": 30},
    {"start": [0.2, 0.5], "end": [0.8, 0.5], "strength": 101},
])
def test_fold_guide_mesh_rejects_invalid_guides(guide):
    identity = [[0, 0], [1, 0], [0, 1], [1, 1]]
    with pytest.raises(ValueError):
        texture_atlas.build_fold_guided_sampling_mesh(identity, 2, 2, [guide])


@pytest.mark.parametrize("repeat", [True, False])
def test_mesh_identity_and_warp_preserve_placement_and_alpha(repeat):
    original = Image.fromarray(np.dstack((
        np.full((13, 16, 3), 80, dtype=np.uint8),
        np.arange(208, dtype=np.uint8).reshape(13, 16),
    )), "RGBA")
    material = Image.fromarray(np.random.default_rng(42).integers(
        0, 256, (5, 6, 3), dtype=np.uint8), "RGB")
    region = {"x": 2, "y": 2, "width": 13, "height": 10}
    options = dict(repeat=repeat, rotation=17, offset=(1, 2), preserve_shading=False)
    planar = texture_atlas.apply_material(original, region, material, **options)
    identity = texture_atlas.apply_material(original, region, material, mapping="mesh", **options)
    ui_identity = texture_atlas.apply_material(
        original, region, material, mapping="mesh",
        mesh_points=[[.3333, .3333], [.6667, .3333], [.3333, .6667], [.6667, .6667]],
        **options)
    warp = texture_atlas.apply_material(
        original, region, material, mapping="mesh",
        mesh_points=[(.42, .38), (2/3, 1/3), (1/3, 2/3), (2/3, 2/3)],
        **options)
    assert identity.tobytes() == planar.tobytes()
    assert ui_identity.tobytes() == planar.tobytes()
    assert warp.tobytes() != planar.tobytes()
    assert warp.getchannel("A").tobytes() == original.crop((2, 2, 15, 12)).getchannel("A").tobytes()


def test_arbitrary_mesh_resolution_identity_and_2x2_roundtrip():
    image = Image.new("RGBA", (12, 12), (40, 50, 60, 180))
    material = Image.new("RGB", (3, 3), (220, 30, 10))
    region = {"x": 0, "y": 0, "width": 12, "height": 12}

    for rows, columns in ((2, 2), (5, 7), (16, 16)):
        grid = [[
            (float(x / (columns - 1)), float(y / (rows - 1)))
            for x in range(columns)
        ] for y in range(rows)]
        flat = [point for row in grid for point in row]
        result = texture_atlas.apply_material(
            image, region, material, mapping="mesh",
            mesh_points=(grid if rows != 5 else flat),
            mesh_rows=rows, mesh_columns=columns,
            repeat=False, preserve_shading=False,
        )
        assert result.size == (12, 12)
        assert result.getpixel((11, 11))[3] == 180
        result.close()


def test_material_repeat_factors_adjust_horizontal_and_vertical_frequency():
    image = Image.new("RGBA", (8, 8), (0, 0, 0, 173))
    material = Image.new("RGB", (2, 2))
    material.putdata([
        (255, 0, 0), (0, 255, 0),
        (0, 0, 255), (255, 255, 0),
    ])
    region = {"x": 0, "y": 0, "width": 8, "height": 8}
    try:
        horizontal = texture_atlas.apply_material(
            image, region, material, repeat_x=2, preserve_shading=False,
        )
        vertical = texture_atlas.apply_material(
            image, region, material, repeat_y=2, preserve_shading=False,
        )
        defaults = texture_atlas.apply_material(
            image, region, material, preserve_shading=False,
        )
        assert horizontal.getpixel((1, 0)) == horizontal.getpixel((0, 0))
        assert defaults.getpixel((1, 0)) != defaults.getpixel((0, 0))
        assert vertical.getpixel((0, 1)) == vertical.getpixel((0, 0))
        assert defaults.getpixel((0, 1)) != defaults.getpixel((0, 0))
        assert horizontal.getchannel("A").getpixel((1, 1)) == 173
        horizontal.close()
        vertical.close()
        defaults.close()
    finally:
        image.close()
        material.close()


@pytest.mark.parametrize(("key", "value"), [
    ("repeat_x", 0), ("repeat_x", 33), ("repeat_x", True),
    ("repeat_y", -1), ("repeat_y", 1.5),
])
def test_material_repeat_factors_reject_invalid_values(key, value):
    image = Image.new("RGBA", (4, 4))
    with pytest.raises(ValueError, match="Invalid material transform"):
        texture_atlas.apply_material(
            image, {"x": 0, "y": 0, "width": 4, "height": 4},
            image, **{key: value},
        )


def test_radial_mapping_supports_center_radius_ellipse_and_angular_repeats():
    alpha = np.arange(21 * 21, dtype=np.uint8).reshape(21, 21)
    original = Image.fromarray(np.dstack((
        np.full((21, 21, 3), 80, dtype=np.uint8), alpha,
    )), "RGBA")
    material = Image.new("RGB", (16, 12))
    for y in range(12):
        for x in range(16):
            material.putpixel((x, y), (x * 16, y * 20, (x * 13 + y * 7) % 256))
    region = {"x": 0, "y": 0, "width": 21, "height": 21}
    try:
        default = texture_atlas.apply_material(
            original, region, material, mapping="radial",
            preserve_shading=False, radial_seam_width=0,
        )
        customized = texture_atlas.apply_material(
            original, region, material, mapping="radial",
            radial_center=(0.3, 0.6), radial_radius=0.75,
            radial_aspect=1.8, repeat_x=5, repeat_y=2,
            rotation=27, preserve_shading=False, radial_seam_width=2,
        )
        assert default.tobytes() != customized.tobytes()
        actual_alpha = customized.getchannel("A")
        expected_alpha = original.getchannel("A")
        try:
            assert actual_alpha.tobytes() == expected_alpha.tobytes()
        finally:
            actual_alpha.close()
            expected_alpha.close()
        default.close()
        customized.close()
    finally:
        original.close()
        material.close()


@pytest.mark.parametrize(("key", "value"), [
    ("radial_center", (True, 0.5)),
    ("radial_center", (0.5, 1.1)),
    ("radial_radius", 0),
    ("radial_radius", float("nan")),
    ("radial_aspect", 0.01),
    ("radial_aspect", True),
    ("radial_seam_width", True),
    ("radial_seam_width", 65),
])
def test_radial_mapping_rejects_invalid_controls(key, value):
    image = Image.new("RGBA", (8, 8), (40, 50, 60, 170))
    material = Image.new("RGB", (4, 4), (200, 20, 40))
    with pytest.raises(ValueError, match="Invalid material transform"):
        texture_atlas.apply_material(
            image, {"x": 0, "y": 0, "width": 8, "height": 8},
            material, mapping="radial", **{key: value},
        )
    image.close()
    material.close()


def test_radial_seam_blending_reduces_discontinuity_at_angular_wrap():
    image = Image.new("RGBA", (17, 17), (30, 40, 50, 173))
    material = Image.new("RGB", (16, 4))
    for y in range(4):
        for x in range(16):
            material.putpixel((x, y), (255 if x == 0 else 0, 20, 30))
    region = {"x": 0, "y": 0, "width": 17, "height": 17}
    try:
        hard_seam = texture_atlas.apply_material(
            image, region, material, mapping="radial", repeat_x=1,
            preserve_shading=False, radial_seam_width=0,
        )
        blended_seam = texture_atlas.apply_material(
            image, region, material, mapping="radial", repeat_x=1,
            preserve_shading=False, radial_seam_width=3,
        )
        try:
            hard_gap = abs(
                hard_seam.getpixel((16, 7))[0] - hard_seam.getpixel((16, 9))[0]
            )
            blended_gap = abs(
                blended_seam.getpixel((16, 7))[0]
                - blended_seam.getpixel((16, 9))[0]
            )
            assert blended_gap < hard_gap
            assert blended_seam.getpixel((16, 8))[3] == 173
        finally:
            hard_seam.close()
            blended_seam.close()
    finally:
        image.close()
        material.close()


def test_suggest_material_direction_handles_axis_aligned_rotated_and_ambiguous_regions():
    assert texture_atlas.suggest_material_direction({
        "width": 24, "height": 5,
    }) == 0
    assert texture_atlas.suggest_material_direction({
        "width": 5, "height": 24,
    }) == -90
    rotated = texture_atlas.suggest_material_direction({
        "width": 40,
        "height": 40,
        "points": [[8, 14], [14, 8], [32, 26], [26, 32]],
    })
    assert rotated is not None
    assert 40 <= rotated <= 50
    with_hole = texture_atlas.suggest_material_direction({
        "width": 40,
        "height": 40,
        "contours": [
            [[8, 14], [14, 8], [32, 26], [26, 32]],
            [[18, 19], [21, 16], [24, 19], [21, 22]],
        ],
    })
    assert with_hole is not None and 40 <= with_hole <= 50
    assert texture_atlas.suggest_material_direction({
        "width": 20, "height": 20,
    }) is None
    assert texture_atlas.suggest_material_direction({
        "width": 8, "height": 8,
        "mask_runs": [[2, 2, 3]],
    }) is None


def test_suggest_material_flow_handles_are_deterministic_and_follow_a_curved_mask():
    runs = []
    for y in range(40):
        left = 7 + round(3 * np.sin(y / 8))
        runs.append([y, left, left + 9])
    region = {"width": 24, "height": 40, "mask_runs": runs}

    suggestions = texture_atlas.suggest_material_flow_handles(region)

    assert len(suggestions) == 3
    assert suggestions == texture_atlas.suggest_material_flow_handles(region)
    assert [point[1] for point in suggestions] == sorted(
        point[1] for point in suggestions
    )
    for x, y in suggestions:
        row = int(y)
        assert runs[row][1] <= int(x) < runs[row][2]
    assert texture_atlas.suggest_material_flow_handles({
        "width": 20, "height": 20,
    }) == []


def test_curved_flow_suggestion_bends_sampling_toward_the_centerline_chord():
    runs = [
        [y, 4 + round(5 * np.sin(np.pi * y / 39)),
         15 + round(5 * np.sin(np.pi * y / 39))]
        for y in range(40)
    ]
    region = {"width": 26, "height": 40, "mask_runs": runs}
    suggestion = texture_atlas.suggest_curved_material_flow(region)
    assert len(suggestion) == 5
    assert suggestion == texture_atlas.suggest_curved_material_flow(region)
    assert suggestion[2][2] < -1
    assert suggestion[0][2:] == pytest.approx((0, 0))
    assert suggestion[-1][2:] == pytest.approx((0, 0))
    assert texture_atlas.suggest_curved_material_flow({
        "width": 10, "height": 40,
    }) == []
    assert texture_atlas.suggest_curved_material_flow({
        "width": 20, "height": 20,
    }) == []


@pytest.mark.parametrize("count", [0, 17, True, 1.5])
def test_suggest_material_flow_handles_rejects_invalid_counts(count):
    with pytest.raises(ValueError, match="count"):
        texture_atlas.suggest_material_flow_handles(
            {"width": 24, "height": 5}, count,
        )


@pytest.mark.parametrize("region", [
    None, {"width": 0, "height": 5}, {"width": True, "height": 5},
    {"width": 2_049, "height": 2_049},
    {"width": 10, "height": 10, "mask_runs": [[10, 0, 1]]},
])
def test_suggest_material_direction_rejects_malformed_or_oversized_regions(region):
    with pytest.raises((TypeError, ValueError)):
        texture_atlas.suggest_material_direction(region)


def test_silhouette_sampling_mesh_deforms_material_without_deforming_region():
    image = Image.new("RGBA", (18, 14), (80, 90, 100, 0))
    for y in range(2, 12):
        for x in range(3, 15):
            image.putpixel((x, y), (80, 90, 100, 40 + (x * 11 + y * 7) % 216))
    region = {
        "name": "Disconnected", "x": 3, "y": 2, "width": 12, "height": 10,
        "contours": [
            [[0, 0], [5, 0], [5, 10], [0, 10]],
            [[2, 3], [3, 3], [3, 4], [2, 4]],
            [[8, 1], [12, 1], [12, 9], [8, 9]],
        ],
    }
    material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            material.putpixel((x, y), (x * 70, y * 70, 30))
    points = [
        [(0, 0), (.6, 0), (1, 0)],
        [(0, .5), (.43, .56), (1, .5)],
        [(0, 1), (.5, 1), (1, 1)],
    ]
    try:
        expected_crop = image.crop((3, 2, 15, 12))
        expected_alpha = expected_crop.getchannel("A")
        planar = texture_atlas.apply_material(
            image, region, material, mapping="silhouette_mesh",
            mesh_rows=3, mesh_columns=3, preserve_shading=False,
        )
        warped = texture_atlas.apply_material(
            image, region, material, mapping="silhouette_mesh",
            mesh_sample_points=points, mesh_rows=3, mesh_columns=3,
            preserve_shading=False,
        )
        rebuilt = texture_atlas.reconstruct_atlas(image, [region], {0: warped})
        try:
            assert warped.tobytes() != planar.tobytes()
            assert warped.getchannel("A").tobytes() == expected_alpha.tobytes()
            assert rebuilt.getpixel((5, 5)) == image.getpixel((5, 5))
            assert rebuilt.getpixel((9, 3)) == image.getpixel((9, 3))
            assert rebuilt.getpixel((0, 0)) == image.getpixel((0, 0))
            assert rebuilt.getpixel((13, 3)) != image.getpixel((13, 3))
        finally:
            expected_alpha.close()
            planar.close()
            warped.close()
            rebuilt.close()
    finally:
        image.close()
        material.close()


def test_free_interior_sampling_handle_is_local_and_preserves_shape_and_alpha():
    region = {
        "x": 1, "y": 1, "width": 21, "height": 21,
        "contours": [
            [[0, 0], [20, 0], [20, 20], [0, 20]],
            [[14, 14], [18, 14], [18, 18], [14, 18]],
        ],
    }
    original = Image.new("RGBA", (23, 23), (20, 40, 60, 127))
    material = Image.new("RGB", (21, 21))
    for y in range(21):
        for x in range(21):
            material.putpixel((x, y), (x * 11, y * 11, (x * 7 + y * 5) % 256))
    baseline = [[4, 6, .2, .3]]
    moved = [[4, 6, .25, .32]]
    options = dict(mapping="silhouette_mesh", mesh_rows=2, mesh_columns=2,
                   repeat=False, preserve_shading=False)
    identity = texture_atlas.build_silhouette_mapping_triangles(
        region, [[0, 0], [1, 0], [0, 1], [1, 1]], 2, 2,
        interior_sample_points=baseline,
    )
    deformed = texture_atlas.build_silhouette_mapping_triangles(
        region, [[0, 0], [1, 0], [0, 1], [1, 1]], 2, 2,
        interior_sample_points=moved,
    )
    assert len(identity) == len(deformed)
    assert any(first[1] != second[1] for first, second in zip(identity, deformed))
    for first, second in zip(identity, deformed):
        assert first[0] == second[0]
        if (0.2, 0.3) not in first[0]:
            assert first == second
    before = texture_atlas.apply_material(
        original, region, material, interior_sample_points=baseline, **options,
    )
    after = texture_atlas.apply_material(
        original, region, material, interior_sample_points=moved, **options,
    )
    try:
        assert before.tobytes() != after.tobytes()
        assert after.getpixel((16, 16)) == original.getpixel((17, 17))
        assert np.all(np.asarray(after)[:, :, 3] == 127)
        assert original.getpixel((1, 1)) == (20, 40, 60, 127)
    finally:
        for image in (before, after, original, material):
            image.close()


@pytest.mark.parametrize("handles", [
    [[0, 2, .2, .2]], [[2, 2, True, .2]], [[float("nan"), 2, .2, .2]],
    [[10**1000, 2, .2, .2]], [[2, 2, 1.1, .2]],
    [[2, 2, .2, .2], [2, 2, .3, .3]], [[5, 5, .5, .5]],
    [[4, 5, .4, .5]], [[2, 2, .9, .9]], [[2, 2, .2, .2]] * 257,
])
def test_free_interior_sampling_rejects_invalid_hole_and_folded_handles(handles):
    region = {
        "x": 0, "y": 0, "width": 11, "height": 11,
        "contours": [
            [[0, 0], [10, 0], [10, 10], [0, 10]],
            [[4, 4], [6, 4], [6, 6], [4, 6]],
        ],
    }
    with pytest.raises(ValueError):
        texture_atlas.build_silhouette_mapping_triangles(
            region, [[0, 0], [1, 0], [0, 1], [1, 1]], 2, 2,
            interior_sample_points=handles,
        )


def test_free_interior_handle_influence_smoothly_reaches_nearby_mesh_vertices():
    region = {
        "x": 0, "y": 0, "width": 22, "height": 22,
        "points": [[0, 0], [21, 0], [21, 21], [0, 21]],
    }
    grid = [[x / 3, y / 3] for y in range(4) for x in range(4)]
    baseline = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 4, 4,
    )
    local = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 4, 4, interior_sample_points=[[11, 11, .52, .5, 6]],
    )
    baseline_uvs = {point: uv for triangle in baseline for point, uv
                    in zip(triangle[0], triangle[1])}
    local_uvs = {point: uv for triangle in local for point, uv
                 in zip(triangle[0], triangle[1])}
    assert local_uvs[(1 / 3, 1 / 3)] != baseline_uvs[(1 / 3, 1 / 3)]
    assert local_uvs[(0.0, 0.0)] == baseline_uvs[(0.0, 0.0)]


def test_overlapping_interior_handle_influence_is_order_independent():
    region = {
        "x": 0, "y": 0, "width": 22, "height": 22,
        "points": [[0, 0], [21, 0], [21, 21], [0, 21]],
    }
    grid = [[x / 3, y / 3] for y in range(4) for x in range(4)]
    handles = [
        [8, 9, .39, .43, 12],
        [13, 12, .63, .58, 12],
    ]
    forward = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 4, 4, interior_sample_points=handles,
    )
    reversed_order = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 4, 4, interior_sample_points=handles[::-1],
    )
    baseline = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 4, 4,
    )
    assert forward == reversed_order
    baseline_uvs = {
        point: uv for triangle in baseline for point, uv
        in zip(triangle[0], triangle[1])
    }
    deformed_uvs = {
        point: uv for triangle in forward for point, uv
        in zip(triangle[0], triangle[1])
    }
    assert deformed_uvs[(1 / 3, 1 / 3)] != baseline_uvs[(1 / 3, 1 / 3)]
    assert deformed_uvs[(0.0, 0.0)] == baseline_uvs[(0.0, 0.0)]


def test_free_interior_sampling_enforces_work_budget_and_mapping_mode(monkeypatch):
    region = {"x": 0, "y": 0, "width": 11, "height": 11}
    grid = [[0, 0], [1, 0], [0, 1], [1, 1]]
    monkeypatch.setattr(texture_atlas, "MAX_CONTOUR_OPERATIONS", 1)
    with pytest.raises(ValueError, match="operation budget"):
        texture_atlas.build_silhouette_mapping_triangles(
            region, grid, 2, 2, interior_sample_points=[[2, 3, .2, .3]],
        )
    image = Image.new("RGBA", (11, 11), "white")
    try:
        with pytest.raises(ValueError, match="only valid for silhouette"):
            texture_atlas.apply_material(
                image, region, image, mapping="planar",
                interior_sample_points=[[2, 3, .2, .3]],
            )
    finally:
        image.close()


def test_silhouette_mesh_triangulates_concavity_holes_and_nested_islands():
    image = Image.new("RGBA", (18, 14), (80, 90, 100, 0))
    for y in range(2, 12):
        for x in range(3, 15):
            image.putpixel((x, y), (80, 90, 100, 40 + (x * 11 + y * 7) % 216))
    material = Image.new("RGB", (4, 4))
    for y in range(4):
        for x in range(4):
            material.putpixel((x, y), (x * 70, y * 70, 30))
    region = {
        "x": 3, "y": 2, "width": 12, "height": 10,
        "contours": [
            [[0, 0], [12, 0], [12, 10], [0, 10]],
            [[2, 2], [2, 8], [10, 8], [10, 2]],
            [[5, 4], [7, 4], [7, 6], [5, 6]],
        ],
    }
    points = [
        [(0, 0), (.6, 0), (1, 0)],
        [(0, .5), (.43, .56), (1, .5)],
        [(0, 1), (.5, 1), (1, 1)],
    ]
    try:
        original = image.tobytes()
        with patch(
            "src.core.texture_atlas.triangulate_region_contours",
            wraps=texture_atlas.triangulate_region_contours,
        ) as triangulate:
            mapped = texture_atlas.apply_material(
                image, region, material, mapping="silhouette_mesh",
                mesh_sample_points=points, mesh_rows=3, mesh_columns=3,
                repeat=False, preserve_shading=False,
            )
        expected_crop = image.crop((3, 2, 15, 12))
        expected_alpha = expected_crop.getchannel("A")
        try:
            assert triangulate.call_count == 1
            mapped_alpha = mapped.getchannel("A")
            try:
                assert mapped_alpha.tobytes() == expected_alpha.tobytes()
            finally:
                mapped_alpha.close()
            assert mapped.getpixel((4, 4)) == image.getpixel((7, 6))
            assert mapped.getpixel((6, 5)) != image.getpixel((9, 7))
            assert image.tobytes() == original
        finally:
            expected_alpha.close()
            expected_crop.close()
            mapped.close()
    finally:
        image.close()
        material.close()


def test_invalid_contour_does_not_change_source_or_disable_planar_mapping():
    image = Image.new("RGBA", (10, 10), (80, 90, 100, 170))
    material = Image.new("RGB", (2, 2), (220, 30, 10))
    region = {
        "x": 1, "y": 1, "width": 8, "height": 8,
        "contours": [[[0, 0], [8, 8], [0, 6], [6, 0]]],
    }
    original = image.tobytes()
    try:
        with pytest.raises(ValueError, match="non-self-intersecting"):
            texture_atlas.apply_material(
                image, region, material, mapping="silhouette_mesh",
                mesh_rows=3, mesh_columns=3,
            )
        planar = texture_atlas.apply_material(image, region, material)
        try:
            assert planar.size == (8, 8)
            assert image.tobytes() == original
        finally:
            planar.close()
    finally:
        image.close()
        material.close()


def test_raster_silhouette_fallback_handles_diagonal_pixel_contacts():
    mask = Image.new("L", (4, 4), 0)
    mask.putpixel((1, 1), 255)
    mask.putpixel((2, 2), 255)
    runs = texture_atlas.mask_runs_from_image(mask)
    region = {
        "width": 4, "height": 4, "mask_runs": runs,
    }
    try:
        triangles = texture_atlas.triangulate_region_contours(region)
        assert len(triangles) == 4
        assert sum(
            abs(
                (triangle[1][0] - triangle[0][0])
                * (triangle[2][1] - triangle[0][1])
                - (triangle[1][1] - triangle[0][1])
                * (triangle[2][0] - triangle[0][0])
            ) / 2
            for triangle in triangles
        ) == 2
    finally:
        mask.close()


@pytest.mark.parametrize("points", [
    [[(0, 0), (.5, 0), (1, 0)],
     [(0, .5), (.9, .1), (1, .5)],
     [(0, 1), (.5, 1), (1, 1)]],
    [[(0, 0), (.5, .1), (1, 0)],
     [(0, .5), (.5, .2), (1, .5)],
     [(0, 1), (.5, 1), (1, 1)]],
    [[(0, 0), (0, 0), (1, 0)],
     [(0, .5), (.5, .5), (1, .5)],
     [(0, 1), (.5, 1), (1, 1)]],
])
def test_silhouette_sampling_mesh_rejects_folded_or_invalid_boundary(points):
    with pytest.raises(ValueError):
        texture_atlas.validate_material_sampling_mesh(points, 3, 3)


def test_silhouette_sampling_mesh_rejects_nonfinite_and_oversized_input():
    points = [[(x / 2, y / 2) for x in range(3)] for y in range(3)]
    points[1][1] = (10**1000, .5)
    with pytest.raises(ValueError, match="finite normalized"):
        texture_atlas.validate_material_sampling_mesh(points, 3, 3)
    with pytest.raises(ValueError, match="triangle budget"):
        texture_atlas.validate_material_sampling_mesh(
            [[(x / 63, y / 64) for x in range(64)] for y in range(65)],
            65, 64,
        )


def test_maximum_mesh_grid_stays_within_bounded_triangle_budget():
    rows = columns = 64
    grid = [[
        (float(x / (columns - 1)), float(y / (rows - 1)))
        for x in range(columns)
    ] for y in range(rows)]
    triangles = texture_atlas.validate_material_mesh(
        grid, mesh_rows=rows, mesh_columns=columns,
    )
    assert len(triangles) == 7938
    assert len(triangles) <= texture_atlas.MESH_MAX_TRIANGLES
    with pytest.raises(ValueError):
        texture_atlas.validate_material_mesh(
            grid, mesh_rows=65, mesh_columns=64,
        )


def test_arbitrary_mesh_rejects_malformed_resolution_and_work_bounds():
    image = Image.new("RGBA", (12, 12))
    region = {"x": 0, "y": 0, "width": 12, "height": 12}
    for bad in (
        ([[0, 0]], 2, 2),
        ([[0, 0], [1, 0], [0, 1], [1, 1], [True, 1]], 2, 3),
    ):
        points, rows, columns = bad
        with pytest.raises(ValueError):
            texture_atlas.apply_material(
                image, region, image, mapping="mesh",
                mesh_points=points, mesh_rows=rows, mesh_columns=columns,
            )


def test_mesh_work_budget_rejects_before_sampling(monkeypatch):
    image = Image.new("RGBA", (30, 30))
    grid = [[x / 4, y / 4] for y in range(1, 4) for x in range(1, 4)]
    grid[0] = [.27, .27]
    monkeypatch.setattr(texture_atlas, "MESH_MAX_PIXEL_TESTS", 100)
    monkeypatch.setattr(texture_atlas, "_material_map", lambda *a, **k: pytest.fail("sampled"))
    with pytest.raises(ValueError, match="work budget"):
        texture_atlas.apply_material(
            image, {"x": 0, "y": 0, "width": 30, "height": 30}, image,
            mapping="mesh", mesh_points=grid, mesh_rows=5, mesh_columns=5,
        )


@pytest.mark.parametrize("points", [
    [], [[float("nan"), .3]] * 4, [[True, .3]] * 4, [[10**1000, 0]] * 4,
    [[0, 0]] * 4, [[.8, .8], [.2, .2], [.3, .7], [.7, .7]],
    [[1/3, 1/3], [1/3 + 1e-8, 1/3], [1/3, 2/3], [2/3, 2/3]],
])
def test_mesh_rejects_bad_or_folded_geometry(points):
    image = Image.new("RGBA", (12, 12))
    with pytest.raises(ValueError):
        texture_atlas.apply_material(image, {"x": 0, "y": 0, "width": 12, "height": 12},
                                     image, mapping="mesh", mesh_points=points)


def test_mesh_rejects_incompatible_space_points_and_tiny_region():
    image = Image.new("RGBA", (4, 4))
    region = {"x": 0, "y": 0, "width": 4, "height": 4}
    with pytest.raises(ValueError):
        texture_atlas.apply_material(image, region, image, mapping="mesh", coordinate_space="atlas")
    with pytest.raises(ValueError):
        texture_atlas.apply_material(image, region, image, mesh_points=[[.3, .3]] * 4)
    with pytest.raises(ValueError):
        texture_atlas.apply_material(image, {"x": 0, "y": 0, "width": 1, "height": 4},
                                     image, mapping="mesh")


def test_mesh_respects_mask():
    image = Image.new("RGBA", (13, 13), (12, 15, 20, 99))
    material = Image.new("RGB", (2, 2), "red")
    region = {"x": 0, "y": 0, "width": 13, "height": 13,
              "points": [[0, 0], [12, 0], [0, 12]]}
    result = texture_atlas.apply_material(
        image, region, material, mapping="mesh", preserve_shading=False,
        mesh_points=[[.4, .4], [.67, .33], [.33, .67], [.67, .67]])
    assert result.getpixel((1, 1)) == (255, 0, 0, 99)
    assert result.getpixel((12, 12)) == (12, 15, 20, 99)


def _color_grid():
    colors = np.array(
        [
            [[255, 0, 0, 255], [0, 255, 0, 255]],
            [[0, 0, 255, 255], [255, 255, 0, 255]],
        ],
        dtype=np.uint8,
    )
    return Image.fromarray(colors, "RGBA"), colors


def test_organic_polygon_preserves_exact_pixels_outside_and_source_alpha():
    pixels = np.zeros((6, 7, 4), dtype=np.uint8)
    pixels[:, :, :3] = (80, 100, 120)
    pixels[:, :, 3] = np.arange(42, dtype=np.uint8).reshape((6, 7)) * 5
    original = Image.fromarray(pixels, "RGBA")
    material = Image.new("RGB", (2, 2), (240, 30, 10))
    region = {
        "x": 1,
        "y": 1,
        "width": 5,
        "height": 4,
        "points": [(0, 0), (4, 0), (4, 1), (2, 2), (4, 3), (0, 3)],
    }

    result = texture_atlas.apply_material(
        original, region, material, preserve_shading=False
    )
    before = np.asarray(original)
    after = np.asarray(result)
    mask_image = texture_atlas.polygon_mask((5, 4), region["points"])
    mask = np.asarray(mask_image) > 0
    expected = before[1:5, 1:6].copy()
    expected[:, :, :3][mask] = (240, 30, 10)

    assert np.array_equal(after, expected)
    mask_image.close()
    result.close()
    original.close()
    material.close()


def test_contour_vertex_sampling_changes_uv_without_changing_triangulation():
    region = {"x": 0, "y": 0, "width": 16, "height": 16,
              "points": [[2, 2], [13, 2], [2, 13]]}
    grid = [[0, 0], [1, 0], [0, 1], [1, 1]]
    baseline = texture_atlas.build_silhouette_mapping_triangles(region, grid, 2, 2)
    edited = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 2, 2, [[2, 2, .3, .3]]
    )
    assert [triangle[0] for triangle in edited] == [triangle[0] for triangle in baseline]
    assert edited[0][1] != baseline[0][1]
    with pytest.raises(ValueError, match="fold or collapse"):
        texture_atlas.build_silhouette_mapping_triangles(
            region, grid, 2, 2, [[2, 2, .9, .9]]
        )
    for bad in ([[3, 3, .2, .2]], [[2, 2, float("nan"), .2]],
                [[2, 2, .2, .2], [2, 2, .3, .3]]):
        with pytest.raises(ValueError):
            texture_atlas.build_silhouette_mapping_triangles(region, grid, 2, 2, bad)


def test_contour_vertex_sampling_preserves_mask_and_alpha():
    region = {"x": 0, "y": 0, "width": 16, "height": 16,
              "points": [[2, 2], [13, 2], [2, 13]]}
    original = Image.new("RGBA", (16, 16), (90, 90, 90, 127))
    material = Image.new("RGB", (16, 16))
    material.putdata([(x * 15, y * 15, 20) for y in range(16) for x in range(16)])
    kwargs = dict(mapping="silhouette_mesh", mesh_rows=2, mesh_columns=2,
                  repeat=False, preserve_shading=False)
    baseline = texture_atlas.apply_material(original, region, material, **kwargs)
    edited = texture_atlas.apply_material(
        original, region, material, contour_sample_points=[[2, 2, .3, .3]], **kwargs
    )
    assert edited.tobytes() != baseline.tobytes()
    assert edited.getchannel("A").tobytes() == original.getchannel("A").tobytes()
    assert edited.getpixel((15, 15)) == original.getpixel((15, 15))
    with pytest.raises(ValueError, match="only valid"):
        texture_atlas.apply_material(original, region, material,
                                     contour_sample_points=[[2, 2, .3, .3]])
    original.close()
    material.close()
    baseline.close()
    edited.close()


@pytest.mark.parametrize("shape", [
    {"contours": [[[0, 0], [10, 0], [10, 10], [0, 10]]]},
    {"mask_runs": [[y, 0, 10] for y in range(10)]},
])
def test_contour_sampling_pixel_cell_edges_accept_noop_and_valid_edit(shape):
    region = {"x": 0, "y": 0, "width": 10, "height": 10, **shape}
    grid = [[0, 0], [1, 0], [0, 1], [1, 1]]
    vertices = texture_atlas.silhouette_contour_vertices(region)
    assert any(x == 10 for x, _ in vertices)
    assert any(y == 10 for _, y in vertices)
    baseline = texture_atlas.build_silhouette_mapping_triangles(region, grid, 2, 2)
    unchanged = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 2, 2,
        [[x, y, min(x / 9, 1), min(y / 9, 1)] for x, y in vertices],
    )
    assert unchanged == baseline
    edited = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 2, 2, [[0, 0, .03, .03]]
    )
    assert [triangle[0] for triangle in edited] == [triangle[0] for triangle in baseline]
    assert edited != baseline
    original = Image.new("RGBA", (10, 10), (100, 100, 100, 127))
    material = Image.new("RGB", (10, 10), (240, 40, 20))
    options = dict(mapping="silhouette_mesh", mesh_rows=2, mesh_columns=2)
    normal = texture_atlas.apply_material(original, region, material, **options)
    noop = texture_atlas.apply_material(
        original, region, material,
        contour_sample_points=[[x, y, min(x / 9, 1), min(y / 9, 1)] for x, y in vertices],
        **options,
    )
    assert noop.tobytes() == normal.tobytes()
    normal.close()
    noop.close()
    original.close()
    material.close()


def test_contour_sampling_supports_hole_vertices():
    region = {"x": 0, "y": 0, "width": 20, "height": 20, "contours": [
        [[1, 1], [18, 1], [18, 18], [1, 18]],
        [[6, 6], [6, 13], [13, 13], [13, 6]],
    ]}
    grid = [[0, 0], [1, 0], [0, 1], [1, 1]]
    baseline = texture_atlas.build_silhouette_mapping_triangles(region, grid, 2, 2)
    edited = texture_atlas.build_silhouette_mapping_triangles(
        region, grid, 2, 2, [[6, 6, .3, .3]]
    )
    assert [triangle[0] for triangle in edited] == [triangle[0] for triangle in baseline]
    assert edited != baseline


@pytest.mark.parametrize("overrides", [None, [[0, 0, .001, .001]]])
def test_silhouette_rejects_inverted_triangles_even_with_valid_grid(overrides):
    region = {"x": 0, "y": 0, "width": 10, "height": 10,
              "points": [[0, 0], [9, 0], [0, 9]]}
    grid = [[x / 3, y / 3] for y in range(4) for x in range(4)]
    for index, point in {5: [.18, .12], 6: [.52, .36],
                         9: [.3, .77], 10: [.45, .84]}.items():
        grid[index] = point
    texture_atlas.validate_material_sampling_mesh(grid, 4, 4)
    with pytest.raises(ValueError, match="fold or collapse"):
        texture_atlas.build_silhouette_mapping_triangles(region, grid, 4, 4, overrides)


def test_repeated_mapping_supports_offset_direction_and_mirroring():
    original = Image.new("RGBA", (6, 2), (0, 0, 0, 255))
    material = Image.new(
        "RGB", (2, 1), color="black"
    )
    material.putpixel((0, 0), (255, 0, 0))
    material.putpixel((1, 0), (0, 255, 0))
    region = {"x": 0, "y": 0, "width": 6, "height": 2}

    regular = texture_atlas.apply_material(
        original, region, material, preserve_shading=False
    )
    shifted = texture_atlas.apply_material(
        original, region, material, offset=(1, 0), preserve_shading=False
    )
    mirrored = texture_atlas.apply_material(
        original, region, material, mirror=(True, False),
        preserve_shading=False,
    )
    regular_row = [tuple(pixel) for pixel in np.asarray(regular.convert("RGB"))[0]]
    shifted_row = [tuple(pixel) for pixel in np.asarray(shifted.convert("RGB"))[0]]
    mirrored_row = [tuple(pixel) for pixel in np.asarray(mirrored.convert("RGB"))[0]]
    red, green = (255, 0, 0), (0, 255, 0)
    assert regular_row == [red, green, red, green, red, green]
    assert shifted_row == [green, red, green, red, green, red]
    assert mirrored_row == [red, green, green, red, red, green]

    for image in (regular, shifted, mirrored, original, material):
        image.close()


def test_radial_mapping_is_distinct_and_retains_original_alpha():
    original = Image.new("RGBA", (9, 9), (40, 60, 80, 123))
    material, _ = _color_grid()
    region = {"x": 0, "y": 0, "width": 9, "height": 9}

    planar = texture_atlas.apply_material(
        original, region, material, preserve_shading=False
    )
    radial = texture_atlas.apply_material(
        original, region, material, mapping="radial",
        preserve_shading=False,
    )

    assert not np.array_equal(np.asarray(planar), np.asarray(radial))
    assert np.all(np.asarray(radial)[:, :, 3] == 123)
    planar.close()
    radial.close()
    original.close()
    material.close()


def test_direction_rotates_planar_material_mapping():
    original = Image.new("RGBA", (5, 5), (0, 0, 0, 255))
    material, _ = _color_grid()
    region = {"x": 0, "y": 0, "width": 5, "height": 5}

    planar = texture_atlas.apply_material(
        original, region, material, preserve_shading=False
    )
    directed = texture_atlas.apply_material(
        original, region, material, direction=90, preserve_shading=False
    )

    assert not np.array_equal(np.asarray(planar), np.asarray(directed))
    planar.close()
    directed.close()
    original.close()
    material.close()


def test_planar_bend_changes_sampling_not_region_or_alpha():
    pixels = np.full((7, 8, 4), (11, 22, 33, 99), dtype=np.uint8)
    pixels[:, :, 3] = np.arange(56, dtype=np.uint8).reshape(7, 8)
    texture = np.zeros((5, 5, 3), dtype=np.uint8)
    texture[:, :, 0] = np.arange(5) * 40
    texture[:, :, 1] = np.arange(5)[:, None] * 40
    original = Image.fromarray(pixels, "RGBA")
    material = Image.fromarray(texture, "RGB")
    region = {"x": 2, "y": 1, "width": 5, "height": 5,
              "points": [[0, 0], [4, 0], [4, 4], [0, 4]]}
    try:
        result = texture_atlas.apply_material(
            original, region, material, repeat=False, bend=(0.2, -0.2),
            preserve_shading=False,
        )
        try:
            assert result.getpixel((2, 2))[:3] == (80, 80, 0)
            assert result.getpixel((2, 0))[:3] == (120, 0, 0)
            assert result.getpixel((0, 2))[:3] == (0, 40, 0)
            assert np.array_equal(np.asarray(result)[:, :, 3], pixels[1:6, 2:7, 3])
            assert np.array_equal(np.asarray(original), pixels)
        finally:
            result.close()
    finally:
        original.close()
        material.close()


def test_planar_bend_respects_polygon_and_zero_bend_is_unchanged():
    original = Image.new("RGBA", (7, 7), (15, 25, 35, 75))
    material, _ = _color_grid()
    region = {"x": 1, "y": 1, "width": 5, "height": 5,
              "points": [[0, 0], [4, 0], [0, 4]]}
    try:
        default = texture_atlas.apply_material(original, region, material)
        zero = texture_atlas.apply_material(original, region, material, bend=(0, 0))
        bent = texture_atlas.apply_material(
            original, region, material, bend=(0.4, 0.3), preserve_shading=False,
        )
        try:
            assert default.tobytes() == zero.tobytes()
            assert bent.getpixel((4, 4)) == original.getpixel((5, 5))
            assert bent.getpixel((0, 0)) != original.getpixel((1, 1))
            assert np.all(np.asarray(bent)[:, :, 3] == 75)
        finally:
            default.close()
            zero.close()
            bent.close()
    finally:
        original.close()
        material.close()


@pytest.mark.parametrize("bend", [(float("nan"), 0), (1.01, 0), (True, 0),
                                  (0,), "bad", None])
def test_planar_bend_rejects_invalid_values(bend):
    with Image.new("RGBA", (2, 2), "white") as original, \
            Image.new("RGB", (2, 2), "red") as material:
        with pytest.raises(ValueError, match="Invalid material transform"):
            texture_atlas.apply_material(
                original, {"x": 0, "y": 0, "width": 2, "height": 2},
                material, bend=bend,
            )
        with pytest.raises(ValueError, match="Invalid material transform"):
            texture_atlas.apply_material(
                original, {"x": 0, "y": 0, "width": 2, "height": 2},
                material, mapping="radial", bend=(0.1, 0),
            )


@pytest.mark.parametrize("repeat", [True, False])
def test_atlas_coordinate_bend_is_continuous_across_regions(repeat):
    original = Image.new("RGBA", (9, 7), (20, 40, 60, 123))
    material = Image.fromarray(np.random.default_rng(42).integers(
        0, 256, (3, 5, 3), dtype=np.uint8), "RGB")
    regions = [{"x": 0, "y": 0, "width": 4, "height": 7},
               {"x": 4, "y": 0, "width": 5, "height": 7}]
    options = dict(bend=(0.23, -0.19), rotation=17, repeat=repeat,
                   offset=(1, -2), preserve_shading=False)
    try:
        result = texture_atlas.apply_material_regions(original, regions, material, **options)
        whole = texture_atlas.apply_material(
            original, {"x": 0, "y": 0, "width": 9, "height": 7},
            material, coordinate_space="atlas", **options,
        )
        try:
            assert np.array_equal(np.asarray(result), np.asarray(whole))
        finally:
            result.close()
            whole.close()
    finally:
        original.close()
        material.close()


def test_atlas_coordinate_radial_mapping_is_continuous_across_regions():
    original = Image.new("RGBA", (15, 11), (40, 70, 100, 173))
    material = Image.new("RGB", (9, 5))
    for y in range(material.height):
        for x in range(material.width):
            material.putpixel((x, y), (x * 25, y * 45, (x * 19 + y * 31) % 256))
    regions = [
        {"x": 1, "y": 1, "width": 5, "height": 9},
        {"x": 9, "y": 0, "width": 5, "height": 8},
    ]
    options = dict(
        mapping="radial", radial_center=(0.42, 0.57), radial_radius=0.8,
        radial_aspect=1.4, radial_seam_width=2, repeat_x=3, repeat_y=2,
        rotation=23, preserve_shading=False,
    )
    result = texture_atlas.apply_material_regions(original, regions, material, **options)
    whole = texture_atlas.apply_material(
        original, {"x": 0, "y": 0, "width": 15, "height": 11},
        material, coordinate_space="atlas", **options,
    )
    try:
        result_pixels = np.asarray(result)
        whole_pixels = np.asarray(whole)
        for region in regions:
            x, y = region["x"], region["y"]
            width, height = region["width"], region["height"]
            assert np.array_equal(
                result_pixels[y:y + height, x:x + width],
                whole_pixels[y:y + height, x:x + width],
            )
        assert result.getpixel((0, 0)) == original.getpixel((0, 0))
        assert result.getpixel((7, 5)) == original.getpixel((7, 5))
        assert np.array_equal(result_pixels[:, :, 3], np.asarray(original)[:, :, 3])
    finally:
        for image in (result, whole, original, material):
            image.close()


def test_variation_is_deterministic_and_changes_repeated_tile_cells():
    original = Image.new("RGBA", (8, 2), (0, 0, 0, 255))
    material = Image.new("RGB", (2, 1), (128, 128, 128))
    region = {"x": 0, "y": 0, "width": 8, "height": 2}

    baseline = texture_atlas.apply_material(
        original, region, material, preserve_shading=False
    )
    varied_a = texture_atlas.apply_material(
        original, region, material, preserve_shading=False, variation=1.0
    )
    varied_b = texture_atlas.apply_material(
        original, region, material, preserve_shading=False, variation=1.0
    )
    baseline_pixels = np.asarray(baseline)
    varied_pixels = np.asarray(varied_a)

    assert np.array_equal(varied_pixels, np.asarray(varied_b))
    assert np.all(baseline_pixels[:, :, 0] == 128)
    assert len(np.unique(varied_pixels[:, :, 0])) > 1
    assert varied_pixels[:, :, 0].min() >= 96
    assert varied_pixels[:, :, 0].max() <= 160
    for image in (baseline, varied_a, varied_b, original, material):
        image.close()


@pytest.mark.parametrize("variation", [-0.01, 1.01, float("nan")])
def test_variation_rejects_values_outside_supported_range(variation):
    original = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
    material = Image.new("RGB", (1, 1), (255, 255, 255))
    with pytest.raises(ValueError, match="Invalid material transform"):
        texture_atlas.apply_material(
            original, {"x": 0, "y": 0, "width": 2, "height": 2},
            material, variation=variation,
        )
    with pytest.raises(ValueError, match="Invalid material transform"):
        texture_atlas.apply_material(
            original, {"x": 0, "y": 0, "width": 2, "height": 2},
            material, repeat=False, variation=0.5,
        )
    original.close()
    material.close()


def test_perspective_quad_maps_corners_and_leaves_outside_pixels_unchanged():
    original = Image.new("RGBA", (8, 8), (12, 34, 56, 78))
    material, colors = _color_grid()
    points = ((1, 1), (6, 0), (7, 6), (0, 7))
    result = texture_atlas.apply_material(
        original,
        {"x": 0, "y": 0, "width": 8, "height": 8},
        material,
        mapping="perspective",
        perspective_points=points,
        repeat=False,
        preserve_shading=False,
    )
    actual = np.asarray(result)
    mask = Image.new("L", (8, 8), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    inside = np.asarray(mask) > 0

    assert tuple(actual[1, 1, :3]) == tuple(colors[0, 0, :3])
    assert tuple(actual[0, 6, :3]) == tuple(colors[0, 1, :3])
    assert np.array_equal(actual[~inside], np.asarray(original)[~inside])
    result.close()
    mask.close()
    original.close()
    material.close()


def test_perspective_rejects_degenerate_quad():
    original = Image.new("RGBA", (4, 4), (0, 0, 0, 255))
    material = Image.new("RGB", (1, 1), (255, 255, 255))
    region = {"x": 0, "y": 0, "width": 4, "height": 4}

    with pytest.raises(ValueError, match="non-degenerate"):
        texture_atlas.apply_material(
            original,
            region,
            material,
            mapping="perspective",
            perspective_points=((0, 0), (2, 0), (4, 0), (6, 0)),
        )

    original.close()
    material.close()


@pytest.mark.parametrize("repeat", [True, False])
def test_atlas_coordinate_regions_match_whole_atlas_transform(repeat):
    pixels = np.full((9, 13, 4), (120, 80, 40, 127), dtype=np.uint8)
    pixels[0, 0, 3] = 0
    original = Image.fromarray(pixels, "RGBA")
    material = Image.fromarray(np.random.default_rng(42).integers(
        0, 256, (3, 5, 4), dtype=np.uint8), "RGBA")
    regions = [
        {"x": 0, "y": 0, "width": 4, "height": 5},
        {"x": 4, "y": 1, "width": 6, "height": 7,
         "points": [[0, 0], [5, 0], [5, 6], [0, 4]]},
        {"x": 10, "y": 2, "width": 3, "height": 4, "locked": True},
        {"x": 2, "y": 2, "width": 2, "height": 2, "locked": True},
        {"x": 1, "y": 1, "width": 3, "height": 3},
    ]
    options = dict(rotation=37, direction=13, offset=(-2, 3), scale=1.4,
                   repeat=repeat, mirror=(True, True), opacity=0.65,
                   preserve_shading=True, variation=0.5 if repeat else 0)
    result = texture_atlas.apply_material_regions(original, regions, material, **options)
    whole = texture_atlas.apply_material(
        original, {"x": 0, "y": 0, "width": 13, "height": 9}, material, **options
    )
    coverage = Image.new("L", original.size, 0)
    draw = ImageDraw.Draw(coverage)
    draw.rectangle((0, 0, 3, 4), fill=255)
    draw.polygon([(4, 1), (9, 1), (9, 7), (4, 5)], fill=255)
    draw.rectangle((1, 1, 3, 3), fill=255)
    draw.rectangle((2, 2, 3, 3), fill=0)
    draw.rectangle((10, 2, 12, 5), fill=0)
    mask = (np.asarray(coverage) > 0) & (pixels[:, :, 3] > 0)
    expected = pixels.copy()
    expected[mask] = np.asarray(whole)[mask]
    assert np.array_equal(np.asarray(result), expected)
    for image in (original, material, result, whole, coverage):
        image.close()


def test_multi_region_application_preserves_detected_mask_runs_and_locked_pixels():
    original = Image.new("RGBA", (5, 5), (20, 40, 60, 180))
    material = Image.new("RGBA", (2, 2), (220, 30, 70, 255))
    regions = [
        {
            "x": 0, "y": 0, "width": 5, "height": 5,
            "mask_runs": [[y, 0, 5] for y in range(5)],
        },
        {
            "x": 0, "y": 0, "width": 5, "height": 5, "locked": True,
            "mask_runs": [[2, 2, 3]],
        },
    ]
    try:
        result = texture_atlas.apply_material_regions(
            original, regions, material, opacity=1, preserve_shading=False,
        )
        try:
            assert result.getpixel((0, 0)) == (220, 30, 70, 180)
            assert result.getpixel((2, 2)) == original.getpixel((2, 2))
        finally:
            result.close()
    finally:
        material.close()
        original.close()


def test_atlas_region_scope_validates_mapping_and_total_work(monkeypatch):
    original = Image.new("RGBA", (8, 8), "white")
    material = Image.new("RGB", (2, 2), "red")
    regions = [{"x": 0, "y": 0, "width": 6, "height": 6},
               {"x": 1, "y": 1, "width": 6, "height": 6}]
    with pytest.raises(ValueError, match="Invalid multi-region"):
        texture_atlas.apply_material_regions(original, regions, material, mapping="unknown")
    with pytest.raises(ValueError, match="No unlocked"):
        texture_atlas.apply_material_regions(original, [{**regions[0], "locked": True}], material)
    monkeypatch.setattr(texture_atlas, "MAX_ATLAS_PIXELS", 64)
    with pytest.raises(ValueError, match="total pixel"):
        texture_atlas.apply_material_regions(original, regions, material)
    original.close()
    material.close()


@pytest.mark.parametrize("mapping", ["perspective", "mesh", "silhouette_mesh"])
def test_multi_region_local_mapping_support_preserves_each_alpha(mapping):
    original = Image.new("RGBA", (12, 7), (30, 60, 90, 0))
    original.paste((30, 60, 90, 73), (1, 1, 5, 5))
    original.paste((100, 130, 160, 191), (7, 1, 11, 5))
    material = Image.new("RGBA", (3, 2), (220, 80, 40, 255))
    regions = [
        {"name": "first", "x": 1, "y": 1, "width": 4, "height": 4},
        {"name": "second", "x": 7, "y": 1, "width": 4, "height": 4},
    ]
    options = {
        "mapping": mapping,
        "repeat": False,
        "preserve_shading": False,
    }
    if mapping == "perspective":
        options.update(
            perspective_normalized=True,
            perspective_points=((0.05, 0.05), (0.95, 0.05),
                                (0.75, 0.95), (0.25, 0.95)),
        )
    elif mapping == "mesh":
        options.update(mesh_rows=2, mesh_columns=2, mesh_resolution=2)
    else:
        options.update(mesh_rows=2, mesh_columns=2, mesh_resolution=2)

    result = texture_atlas.apply_material_regions(
        original, regions, material, **options,
    )
    try:
        assert result.getpixel((2, 2))[3] == 73
        assert result.getpixel((8, 2))[3] == 191
        assert result.getpixel((0, 0)) == original.getpixel((0, 0))
        assert result.getpixel((2, 2))[:3] != original.getpixel((2, 2))[:3]
        assert result.getpixel((8, 2))[:3] != original.getpixel((8, 2))[:3]
    finally:
        result.close()
        original.close()
        material.close()


def test_multi_region_perspective_uses_distinct_normalized_target_landmarks():
    original = Image.new("RGBA", (12, 7), (35, 55, 75, 255))
    material = Image.new("RGBA", (8, 8))
    for y in range(material.height):
        for x in range(material.width):
            material.putpixel((x, y), (x * 25, y * 25, (x + y) * 12, 255))
    regions = [
        {"x": 1, "y": 1, "width": 4, "height": 4},
        {"x": 7, "y": 1, "width": 4, "height": 4},
    ]
    result = texture_atlas.apply_material_regions(
        original, regions, material, mapping="perspective", repeat=False,
        preserve_shading=False, perspective_normalized=True,
        perspective_points_by_region={
            0: ((0, 0), (1, 0), (1, 1), (0, 1)),
            1: ((0.2, 0.1), (0.8, 0.2), (0.75, 0.9), (0.15, 0.8)),
        },
    )
    try:
        first_crop = result.crop((1, 1, 5, 5))
        second_crop = result.crop((7, 1, 11, 5))
        first = np.asarray(first_crop).copy()
        second = np.asarray(second_crop).copy()
        first_crop.close()
        second_crop.close()
        assert not np.array_equal(first, second)
        assert result.getpixel((0, 0)) == original.getpixel((0, 0))
    finally:
        result.close()
        material.close()
        original.close()


def test_multi_region_perspective_rejects_invalid_per_target_landmarks():
    original = Image.new("RGBA", (6, 6), "white")
    material = Image.new("RGBA", (2, 2), "red")
    with pytest.raises(ValueError, match="per-region perspective landmarks"):
        texture_atlas.apply_material_regions(
            original, [{"x": 0, "y": 0, "width": 4, "height": 4}], material,
            mapping="perspective", perspective_normalized=True,
            perspective_points_by_region={
                0: ((0, 0), (1.2, 0), (1, 1), (0, 1)),
            },
        )
    original.close()
    material.close()


def test_multi_region_mirror_setting_is_target_specific_and_preserves_alpha():
    original = Image.new("RGBA", (10, 4), (30, 40, 50, 173))
    material = Image.new("RGB", (4, 2))
    for y in range(2):
        for x in range(4):
            material.putpixel((x, y), (x * 70, 20, 10))
    regions = [
        {"x": 0, "y": 1, "width": 4, "height": 2},
        {"x": 6, "y": 1, "width": 4, "height": 2},
    ]
    result = texture_atlas.apply_material_regions(
        original, regions, material, mapping="perspective", repeat=False,
        preserve_shading=False, mirror_by_region={1: True},
    )
    try:
        assert result.getpixel((0, 1))[:3] == result.getpixel((9, 1))[:3]
        assert result.getpixel((0, 1))[3] == 173
        assert result.getpixel((9, 1))[3] == 173
        assert result.getpixel((4, 1)) == original.getpixel((4, 1))
    finally:
        result.close()
        original.close()
        material.close()


def test_atlas_region_scope_accepts_rgb_original():
    original = Image.new("RGB", (3, 2), "white")
    material = Image.new("RGB", (1, 1), "red")
    result = texture_atlas.apply_material_regions(
        original, [{"x": 0, "y": 0, "width": 2, "height": 2}], material,
        preserve_shading=False,
    )
    assert result.getpixel((1, 1)) == (255, 0, 0, 255)
    assert result.getpixel((2, 1)) == (255, 255, 255, 255)
    result.close()
    original.close()
    material.close()


@pytest.mark.parametrize("fail", [False, True])
def test_atlas_fitted_tile_and_pixels_are_prepared_once_and_closed(monkeypatch, fail):
    original = Image.new("RGBA", (16, 8), (120, 80, 40, 127))
    material = Image.new("RGBA", (2, 3), (200, 30, 60, 255))
    regions = [{"x": x, "y": y, "width": 1, "height": 1}
               for y in range(8) for x in range(16)]
    fits = []
    pixel_arrays = []
    fit = texture_atlas.ImageOps.fit
    sample = texture_atlas._material_map

    def record_fit(*args, **kwargs):
        tile = fit(*args, **kwargs)
        fits.append(tile)
        return tile

    def record_sample(*args, **kwargs):
        pixel_arrays.append(kwargs["tile_pixels"])
        if fail and len(pixel_arrays) == 2:
            raise ValueError("sampling failed")
        return sample(*args, **kwargs)

    monkeypatch.setattr(texture_atlas.ImageOps, "fit", record_fit)
    monkeypatch.setattr(texture_atlas, "_material_map", record_sample)
    if fail:
        with pytest.raises(ValueError, match="sampling failed"):
            texture_atlas.apply_material_regions(original, regions, material, repeat=False)
    else:
        result = texture_atlas.apply_material_regions(original, regions, material, repeat=False)
        assert len(pixel_arrays) == len(regions)
        assert result.getpixel((15, 7))[3] == 127
        result.close()
    assert len(fits) == 1
    assert all(pixels is pixel_arrays[0] for pixels in pixel_arrays)
    with pytest.raises(ValueError, match="closed"):
        fits[0].getpixel((0, 0))
    original.close()
    material.close()


def test_material_cancelled_during_chunk_sampling_closes_tile(monkeypatch):
    original = Image.new("RGBA", (16, 16), (20, 30, 40, 100))
    material = Image.new("RGBA", (2, 2), "red")
    region = {"x": 0, "y": 0, "width": 16, "height": 16,
              "points": [[0, 0], [15, 0], [0, 15]]}
    event = Event()
    tiles = []
    resize = Image.Image.resize
    arange = texture_atlas.np.arange

    def record_resize(*args, **kwargs):
        tile = resize(*args, **kwargs)
        tiles.append(tile)
        return tile

    def cancel_after_chunk(*args, **kwargs):
        result = arange(*args, **kwargs)
        event.set()
        return result

    monkeypatch.setattr(texture_atlas, "MATERIAL_MAP_CHUNK_PIXELS", 8)
    monkeypatch.setattr(Image.Image, "resize", record_resize)
    monkeypatch.setattr(texture_atlas.np, "arange", cancel_after_chunk)
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material(original, region, material, cancel_event=event)
    assert len(tiles) == 1
    with pytest.raises(ValueError, match="closed"):
        tiles[0].getpixel((0, 0))
    assert original.getpixel((0, 0)) == (20, 30, 40, 100)
    assert material.getpixel((0, 0)) == (255, 0, 0, 255)
    original.close()
    material.close()


def test_multi_region_cancellation_discards_output_and_cached_tile(monkeypatch):
    original = Image.new("RGBA", (8, 4), (20, 30, 40, 127))
    material = Image.new("RGBA", (2, 2), "red")
    regions = [{"x": x, "y": 0, "width": 4, "height": 4} for x in (0, 4)]
    event = Event()
    sampled = []
    outputs = []
    apply = texture_atlas.apply_material
    paste = Image.Image.paste

    def cancel_after_first(*args, **kwargs):
        result = apply(*args, **kwargs)
        sampled.append(kwargs["_tile_cache"])
        if len(sampled) == 2:
            event.set()
        return result

    def record_paste(image, *args, **kwargs):
        if image.size == original.size and image.mode == "RGBA":
            outputs.append(image)
        return paste(image, *args, **kwargs)

    monkeypatch.setattr(texture_atlas, "apply_material", cancel_after_first)
    monkeypatch.setattr(Image.Image, "paste", record_paste)
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material_regions(
            original, regions, material, preserve_shading=False, cancel_event=event,
        )
    assert len(outputs) == 1 and sampled[0] is sampled[1]
    assert sampled[0] == {}
    with pytest.raises(ValueError, match="closed"):
        outputs[0].getpixel((0, 0))
    assert original.getpixel((0, 0)) == (20, 30, 40, 127)
    original.close()
    material.close()


def test_material_pixel_cache_preserves_rgba_resampling_edges():
    original = Image.new("RGBA", (4, 2), (30, 40, 50, 128))
    material = Image.new("RGBA", (2, 1))
    material.putpixel((0, 0), (255, 0, 0, 0))
    material.putpixel((1, 0), (0, 0, 255, 255))
    region = {"x": 0, "y": 0, "width": 4, "height": 2}
    cache = {}
    try:
        with material.resize((4, 2), Image.Resampling.LANCZOS) as resized:
            expected = np.asarray(resized.convert("RGB"))
        result = texture_atlas.apply_material(
            original, region, material, repeat=False, preserve_shading=False,
            _tile_cache=cache,
        )
        try:
            assert np.array_equal(np.asarray(result)[..., :3], expected)
            assert np.all(np.asarray(result)[..., 3] == 128)
            assert set(cache) == {"pixels", "size"}
            assert cache["size"] == (4, 2)
            assert cache["pixels"].shape == (2, 4, 3)
        finally:
            result.close()
    finally:
        original.close()
        material.close()
        cache.clear()


def test_material_preflight_rejects_oversized_tile_before_allocations(monkeypatch):
    original = Image.new("RGBA", (4, 4))
    material = Image.new("RGBA", (2, 2))
    region = {"x": 0, "y": 0, "width": 4, "height": 4}
    monkeypatch.setattr(texture_atlas, "MAX_ATLAS_PIXELS", 16)
    with patch.object(material, "convert", side_effect=AssertionError("allocated")):
        with pytest.raises(ValueError, match="Scaled material tile"):
            texture_atlas.apply_material(original, region, material, scale=3)
    event = Event()
    event.set()
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material(original, region, material, cancel_event=event)
    original.close()
    material.close()


def test_full_2k_material_regions_preserve_alpha_and_locked_pixels():
    original = Image.new("RGBA", (2048, 2048), (20, 30, 40, 127))
    original.putpixel((3, 3), (10, 20, 30, 0))
    material = Image.new("RGB", (2, 2), "red")
    regions = [
        {"x": 0, "y": 0, "width": 2048, "height": 2048},
        {"x": 1, "y": 1, "width": 1, "height": 1, "locked": True},
    ]
    result = texture_atlas.apply_material_regions(
        original, regions, material, preserve_shading=False,
    )
    assert result.getpixel((0, 0)) == (255, 0, 0, 127)
    assert result.getpixel((1, 1)) == (20, 30, 40, 127)
    assert result.getpixel((3, 3)) == (10, 20, 30, 0)
    assert original.getpixel((0, 0)) == (20, 30, 40, 127)
    result.close()
    original.close()
    material.close()


def test_full_resolution_memory_budget_rejects_before_image_allocation(monkeypatch):
    original = Image.new("RGBA", (4, 4))
    material = Image.new("RGBA", (2, 2))
    region = {"x": 0, "y": 0, "width": 4, "height": 4}
    monkeypatch.setattr(texture_atlas, "_MATERIAL_FULL_RES_BUDGET_BYTES", 1)
    with patch.object(original, "crop", side_effect=AssertionError("allocated")):
        with pytest.raises(ValueError, match="memory working limit"):
            texture_atlas.apply_material(original, region, material)
    original.close()
    material.close()


@pytest.mark.parametrize("mapping,extra", [
    ("planar", {"bend": (.3, -.2), "coordinate_space": "atlas"}),
    ("radial", {"radial_center": (.2, .7), "radial_aspect": 1.4}),
    ("perspective", {"perspective_points": ((0, 0), (12, 1), (11, 9), (1, 8))}),
    ("mesh", {"mesh_points": [[.4, .4], [.67, .33], [.33, .67], [.67, .67]]}),
    ("silhouette_mesh", {"mesh_rows": 3, "mesh_columns": 3}),
])
@pytest.mark.parametrize("repeat", [True, False])
def test_material_blocks_match_whole_region_across_seams(monkeypatch, mapping, extra, repeat):
    monkeypatch.setattr(texture_atlas, "MATERIAL_MAP_CHUNK_PIXELS", 7)
    rng = np.random.default_rng(42)
    original = Image.fromarray(rng.integers(0, 256, (13, 17, 4), dtype=np.uint8), "RGBA")
    material = Image.fromarray(rng.integers(0, 256, (4, 5, 4), dtype=np.uint8), "RGBA")
    mask = Image.fromarray(rng.integers(0, 256, (10, 13), dtype=np.uint8), "L")
    region = {"x": 2, "y": 2, "width": 13, "height": 10,
              "points": [[0, 0], [12, 0], [9, 9], [0, 8]]}
    options = dict(mapping=mapping, mask=mask, opacity=.63, rotation=23,
                   repeat=repeat, mirror=(True, False), preserve_shading=True, **extra)
    if repeat:
        options["variation"] = .4
    with texture_atlas.apply_material(original, region, material, **options) as whole:
        monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 4)
        monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 3)
        with texture_atlas.apply_material(original, region, material, **options) as tiled:
            assert tiled.tobytes() == whole.tobytes()
            with original.crop((2, 2, 15, 12)) as crop:
                assert tiled.getchannel("A").tobytes() == crop.getchannel("A").tobytes()
    mask.close()
    original.close()
    material.close()


def test_material_blocks_are_bounded_and_cancel_closes_partial_result(monkeypatch):
    original = Image.new("RGBA", (30, 20), (10, 20, 30, 87))
    material = Image.new("RGBA", (3, 3), "red")
    event = Event()
    sizes = []
    outputs = []
    sample = texture_atlas._material_map
    new = Image.new

    def capture_new(mode, size, *args, **kwargs):
        image = new(mode, size, *args, **kwargs)
        if mode == "RGBA" and size == original.size:
            outputs.append(image)
        return image

    def cancel_after_second(*args, **kwargs):
        result = sample(*args, **kwargs)
        sizes.append(result.size)
        if len(sizes) == 2:
            event.set()
        return result

    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 7)
    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 5)
    monkeypatch.setattr(texture_atlas, "_material_map", cancel_after_second)
    monkeypatch.setattr(Image, "new", capture_new)
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material(
            original, {"x": 0, "y": 0, "width": 30, "height": 20},
            material, cancel_event=event,
        )
    assert sizes == [(7, 5), (7, 5)]
    assert len(outputs) == 1
    with pytest.raises(ValueError, match="closed"):
        outputs[0].getpixel((0, 0))
    assert original.getpixel((0, 0)) == (10, 20, 30, 87)
    original.close()
    material.close()


def test_uhd_material_mapping_is_bounded_and_preserves_alpha(monkeypatch):
    original = Image.new("RGBA", (3840, 2160), (60, 120, 180, 91))
    original.putpixel((1024, 256), (10, 20, 30, 0))
    material = Image.new("RGBA", (2, 2), (200, 30, 10, 3))
    region = {"x": 0, "y": 0, "width": 3840, "height": 2160}
    sizes = []
    sample = texture_atlas._material_map

    def track_blocks(*args, **kwargs):
        result = sample(*args, **kwargs)
        sizes.append(result.size)
        return result

    monkeypatch.setattr(texture_atlas, "_material_map", track_blocks)
    with texture_atlas.apply_material(original, region, material, preserve_shading=False) as result:
        for point in ((0, 0), (1023, 255), (1024, 255), (1023, 256), (3839, 2159)):
            assert result.getpixel(point) == (200, 30, 10, 91)
        assert result.getpixel((1024, 256)) == (200, 30, 10, 0)
    assert len(sizes) > 1
    assert all(w <= 1024 and h <= 256 for w, h in sizes)
    assert original.getpixel((0, 0)) == (60, 120, 180, 91)
    original.close()
    material.close()


@pytest.mark.parametrize("size", [(4097, 4096), (7680, 4320)])
def test_material_mapping_rejects_images_above_global_atlas_limit(size):
    with Image.new("1", size) as original, Image.new("RGB", (1, 1)) as material:
        with pytest.raises(ValueError, match="16,777,216-pixel working limit"):
            texture_atlas.apply_material(
                original, {"x": 0, "y": 0, "width": size[0], "height": size[1]}, material,
            )


def test_material_application_can_neutralize_broad_input_lighting():
    original = Image.new("RGBA", (32, 5), (80, 80, 80, 73))
    material = Image.new("RGBA", (32, 5), (0, 0, 0, 255))
    for y in range(5):
        for x in range(32):
            value = 48 if x < 16 else 160
            material.putpixel((x, y), (value, value, value, 255))
    region = {"x": 0, "y": 0, "width": 32, "height": 5}
    before = material.tobytes()
    with texture_atlas.apply_material(
        original, region, material, repeat=False, preserve_shading=False,
    ) as untreated, texture_atlas.apply_material(
        original, region, material, repeat=False, preserve_shading=False,
        neutralize_material_shading=True,
    ) as neutralized:
        assert neutralized.getpixel((4, 2))[0] > untreated.getpixel((4, 2))[0]
        assert neutralized.getpixel((27, 2))[0] < untreated.getpixel((27, 2))[0]
        with neutralized.getchannel("A") as output_alpha, original.getchannel("A") as source_alpha:
            assert output_alpha.tobytes() == source_alpha.tobytes()
    assert material.tobytes() == before
    original.close()
    material.close()


def test_material_cancellation_during_neutralization_preserves_inputs(monkeypatch):
    event = Event()
    original_neutralize = texture_atlas.neutralize_texture_shading
    inputs = []

    def cancel_during_neutralization(image, **kwargs):
        inputs.append(image)
        event.set()
        return original_neutralize(image, **kwargs)

    monkeypatch.setattr(texture_atlas, "neutralize_texture_shading", cancel_during_neutralization)
    with Image.new("RGBA", (16, 16), (20, 30, 40, 100)) as original, \
            Image.new("RGBA", (8, 8), (140, 70, 30, 160)) as material:
        before = original.tobytes(), material.tobytes()
        with pytest.raises(texture_atlas.AtlasMaterialCancelled):
            texture_atlas.apply_material(
                original, {"x": 0, "y": 0, "width": 16, "height": 16}, material,
                neutralize_material_shading=True, cancel_event=event,
            )
        assert (original.tobytes(), material.tobytes()) == before
    assert len(inputs) == 1
    with pytest.raises(ValueError, match="closed"):
        inputs[0].getpixel((0, 0))


def test_material_progress_reports_pixels_and_stops_before_completion_on_cancel(monkeypatch):
    original = Image.new("RGBA", (11, 8), "white")
    material = Image.new("RGB", (2, 2), "red")
    regions = [{"x": 0, "y": 0, "width": 7, "height": 8},
               {"x": 7, "y": 0, "width": 4, "height": 8}]
    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 3)
    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 3)
    updates = []
    with texture_atlas.apply_material_regions(
        original, regions, material, progress_callback=lambda done, total: updates.append((done, total))
    ):
        pass
    assert updates[0] == (0, 88)
    assert updates[-1] == (88, 88)
    assert all(total == 88 for _, total in updates)
    assert all(a[0] < b[0] for a, b in zip(updates, updates[1:]))
    event = Event()
    updates.clear()

    def cancel(done, total):
        updates.append((done, total))
        if done:
            event.set()

    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material_regions(
            original, regions, material, progress_callback=cancel, cancel_event=event,
        )
    assert updates[0] == (0, 88)
    assert updates[-1][0] < 88
    original.close()
    material.close()


def test_material_combines_masks_per_block_with_legacy_rounding(monkeypatch):
    rng = np.random.default_rng(938)
    original = Image.fromarray(rng.integers(0, 256, (12, 16, 4), dtype=np.uint8))
    material = Image.fromarray(rng.integers(0, 256, (4, 5, 3), dtype=np.uint8))
    mask = Image.fromarray(rng.integers(0, 256, (9, 13, 3), dtype=np.uint8))
    region = {"x": 1, "y": 2, "width": 13, "height": 9,
              "points": [[0, 0], [12, 1], [10, 8], [1, 7]]}
    quad = ((1, 0), (12, 1), (10, 8), (0, 7))
    polygon = texture_atlas._region_shape_mask((13, 9), region)
    perspective = Image.new("L", (13, 9), 0)
    ImageDraw.Draw(perspective).polygon(quad, fill=255)
    with mask.convert("L") as provided, ImageChops.multiply(provided, polygon) as first, \
            ImageChops.multiply(first, perspective) as combined:
        rectangular = {key: region[key] for key in ("x", "y", "width", "height")}
        with texture_atlas.apply_material(
            original, rectangular, material, mask=combined, mapping="perspective",
            perspective_points=quad, opacity=.47, preserve_shading=True,
        ) as expected:
            monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 4)
            monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 3)
            multiply = ImageChops.multiply
            sizes = []

            def track_multiply(a, b):
                sizes.append(a.size)
                return multiply(a, b)

            monkeypatch.setattr(ImageChops, "multiply", track_multiply)
            with texture_atlas.apply_material(
                original, region, material, mask=mask, mapping="perspective",
                perspective_points=quad, opacity=.47, preserve_shading=True,
            ) as actual:
                assert actual.tobytes() == expected.tobytes()
            assert sizes and all(w <= 4 and h <= 3 for w, h in sizes)
    for image in (polygon, perspective, mask, original, material):
        image.close()


def test_multi_region_mask_preparation_matches_full_region_and_is_bounded(monkeypatch):
    rng = np.random.default_rng(102)
    original = Image.fromarray(rng.integers(0, 256, (12, 17, 4), dtype=np.uint8))
    original.putpixel((3, 3), (10, 20, 30, 0))
    material = Image.fromarray(rng.integers(0, 256, (3, 4, 3), dtype=np.uint8))
    region = {"x": 1, "y": 1, "width": 13, "height": 9,
              "mask_runs": [[y, 1, 12] for y in range(9)]}
    locked_region = {"x": 5, "y": 3, "width": 5, "height": 5, "locked": True,
                     "points": [[0, 0], [4, 1], [1, 4]]}
    with original.crop((1, 1, 14, 10)) as crop, crop.getchannel("A") as alpha, \
            alpha.point(lambda value: 255 if value else 0) as visible, \
            texture_atlas._region_shape_mask((13, 9), region) as region_mask, \
            texture_atlas._region_shape_mask((5, 5), locked_region) as locked_shape, \
            Image.new("L", original.size, 0) as protected:
        protected.paste(255, (5, 3), locked_shape)
        with ImageChops.multiply(visible, region_mask) as shaped, \
                protected.crop((1, 1, 14, 10)) as locked, \
                ImageChops.invert(locked) as allowed, \
                ImageChops.multiply(shaped, allowed) as shape, \
                original.convert("RGBA") as expected:
            with texture_atlas.apply_material(
                original, region, material, mask=shape, coordinate_space="atlas",
                opacity=.53, preserve_shading=True,
            ) as replacement:
                expected.paste(replacement, (1, 1), shape)
            monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 4)
            monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 3)
            crop_sizes = []
            crop_method = Image.Image.crop

            def track_crop(image, box=None):
                result = crop_method(image, box)
                if image is original:
                    crop_sizes.append(result.size)
                return result

            monkeypatch.setattr(Image.Image, "crop", track_crop)
            with texture_atlas.apply_material_regions(
                original, [region, locked_region], material,
                opacity=.53, preserve_shading=True,
            ) as actual:
                assert actual.tobytes() == expected.tobytes()
            assert crop_sizes and all(w <= 4 and h <= 3 for w, h in crop_sizes)
    original.close()
    material.close()


def test_multi_region_cancel_during_mask_preparation_closes_partial_images(monkeypatch):
    original = Image.new("RGBA", (12, 8), (1, 2, 3, 100))
    material = Image.new("RGB", (2, 2), "red")
    event = Event()
    images = []
    new = Image.new
    crop = Image.Image.crop

    def capture_new(mode, size, *args, **kwargs):
        image = new(mode, size, *args, **kwargs)
        if size == original.size:
            images.append(image)
        return image

    def cancel_crop(image, box=None):
        result = crop(image, box)
        if image is original:
            event.set()
        return result

    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_WIDTH", 4)
    monkeypatch.setattr(texture_atlas, "_MATERIAL_RENDER_BLOCK_HEIGHT", 3)
    monkeypatch.setattr(Image, "new", capture_new)
    monkeypatch.setattr(Image.Image, "crop", cancel_crop)
    monkeypatch.setattr(texture_atlas, "_material_map", lambda *a, **k: pytest.fail("sampled"))
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        texture_atlas.apply_material_regions(
            original, [{"x": 0, "y": 0, "width": 12, "height": 8}],
            material, cancel_event=event,
        )
    assert len(images) == 2  # protected atlas and partial region mask
    for image in images:
        with pytest.raises(ValueError, match="closed"):
            image.getpixel((0, 0))
    assert original.getpixel((0, 0)) == (1, 2, 3, 100)
    original.close()
    material.close()


@pytest.mark.parametrize("multi", [False, True])
def test_final_progress_cancellation_discards_result_and_tile(monkeypatch, multi):
    original = Image.new("RGBA", (7, 5), (10, 20, 30, 100))
    material = Image.new("RGB", (2, 2), "red")
    region = {"x": 0, "y": 0, "width": 7, "height": 5}
    event = Event()
    outputs = []
    updates = []
    new, convert, sample = Image.new, Image.Image.convert, texture_atlas._material_map

    def capture_new(mode, size, *args, **kwargs):
        image = new(mode, size, *args, **kwargs)
        if not multi and mode == "RGBA" and size == original.size:
            outputs.append(image)
        return image

    def capture_convert(image, *args, **kwargs):
        result = convert(image, *args, **kwargs)
        if multi and image is original and args and args[0] == "RGBA":
            outputs.append(result)
        return result

    def cancel_on_completion(done, total):
        updates.append((done, total))
        if done == total:
            event.set()

    monkeypatch.setattr(Image, "new", capture_new)
    monkeypatch.setattr(Image.Image, "convert", capture_convert)
    monkeypatch.setattr(texture_atlas, "_material_map", sample)
    operation = texture_atlas.apply_material_regions if multi else texture_atlas.apply_material
    with pytest.raises(texture_atlas.AtlasMaterialCancelled):
        operation(original, [region] if multi else region, material,
                  cancel_event=event, progress_callback=cancel_on_completion)
    assert updates[-1] == (35, 35)
    assert len(outputs) == 1
    with pytest.raises(ValueError, match="closed"):
        outputs[0].getpixel((0, 0))
    assert original.getpixel((0, 0)) == (10, 20, 30, 100)
    original.close()
    material.close()
