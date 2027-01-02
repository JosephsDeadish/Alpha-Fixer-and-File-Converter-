import random

import pytest

from src.core.contour_triangulation import (
    insert_interior_vertices,
    triangulate_contours,
    triangulate_mask,
)


class _Mask:
    def __init__(self, rows):
        self.rows = rows
        self.shape = (len(rows), len(rows[0]) if rows else 0)

    def __getitem__(self, index):
        row, column = index
        return self.rows[row][column]

    def sum(self):
        return sum(sum(row) for row in self.rows)


def _area(triangle):
    a, b, c = triangle
    return abs(
        (b[0] - a[0]) * (c[1] - a[1])
        - (b[1] - a[1]) * (c[0] - a[0])
    ) / 2


def _parity(point, rings):
    x, y = point
    inside = False
    for ring in rings:
        ring_inside = False
        for index, (x1, y1) in enumerate(ring):
            x2, y2 = ring[(index + 1) % len(ring)]
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                ring_inside = not ring_inside
        inside ^= ring_inside
    return inside


def _strictly_in_triangle(point, triangle):
    a, b, c = triangle
    crosses = [
        (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0]),
        (c[0] - b[0]) * (point[1] - b[1]) - (c[1] - b[1]) * (point[0] - b[0]),
        (a[0] - c[0]) * (point[1] - c[1]) - (a[1] - c[1]) * (point[0] - c[0]),
    ]
    return all(value > 0 for value in crosses) or all(value < 0 for value in crosses)


def _on_triangle_boundary(point, triangle):
    a, b, c = triangle
    for start, end in ((a, b), (b, c), (c, a)):
        cross = (end[0] - start[0]) * (point[1] - start[1]) - (end[1] - start[1]) * (point[0] - start[0])
        if (cross == 0 and min(start[0], end[0]) <= point[0] <= max(start[0], end[0])
                and min(start[1], end[1]) <= point[1] <= max(start[1], end[1])):
            return True
    return False


def _assert_exact_coverage(rings, triangles, expected_area):
    assert sum(_area(triangle) for triangle in triangles) == expected_area
    assert all(
        _parity(tuple(sum(point[axis] for point in triangle) / 3 for axis in (0, 1)), rings)
        for triangle in triangles
    )
    min_x = min(point[0] for ring in rings for point in ring)
    max_x = max(point[0] for ring in rings for point in ring)
    min_y = min(point[1] for ring in rings for point in ring)
    max_y = max(point[1] for ring in rings for point in ring)
    sample_offsets = ((1 / 7, 2 / 9), (2 / 5, 3 / 11), (4 / 13, 5 / 17))
    for x in range(min_x, max_x):
        for y in range(min_y, max_y):
            for dx, dy in sample_offsets:
                point = (x + dx, y + dy)
                if any(_on_triangle_boundary(point, triangle) for triangle in triangles):
                    continue
                coverage = sum(_strictly_in_triangle(point, triangle) for triangle in triangles)
                assert coverage == int(_parity(point, rings)), (point, coverage)


def test_concave_contour_triangulates_with_exact_area_and_parity():
    concave = [(0, 0), (8, 0), (8, 2), (3, 2), (3, 7), (0, 7)]
    triangles = triangulate_contours([concave])
    _assert_exact_coverage([concave], triangles, 31)
    assert len(triangles) == len(concave) - 2


def test_multiple_holes_and_disjoint_outer_components():
    rings = [
        [(0, 0), (12, 0), (12, 10), (0, 10)],
        [(2, 2), (2, 4), (5, 4), (5, 2)],
        [(8, 5), (10, 5), (10, 8), (8, 8)],
        [(20, 0), (23, 0), (23, 4), (20, 4)],
    ]
    triangles = triangulate_contours(rings)
    _assert_exact_coverage(rings, triangles, 120 - 6 - 6 + 12)
    assert triangulate_contours(rings) == triangles


def test_concave_shell_with_multiple_holes_and_separate_bridges():
    rings = [
        [(0, 0), (12, 0), (12, 3), (5, 3), (5, 10), (0, 10)],
        [(1, 1), (4, 1), (4, 2), (1, 2)],
        [(1, 5), (4, 5), (4, 8), (1, 8)],
    ]
    triangles = triangulate_contours(rings)
    _assert_exact_coverage(rings, triangles, 71 - 3 - 9)


def test_concave_shell_four_holes_use_deterministic_bridge_fallback():
    rings = [
        [(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)],
        [(2, 4), (4, 4), (4, 5), (2, 5)],
        [(5, 17), (7, 17), (7, 20), (5, 20)],
        [(3, 1), (5, 1), (5, 3), (3, 3)],
        [(1, 7), (2, 7), (2, 9), (1, 9)],
    ]
    triangles = triangulate_contours(rings)
    _assert_exact_coverage(rings, triangles, 500 - 2 - 6 - 4 - 2)


def test_nested_island_and_unordered_reversed_rings_are_canonical():
    outer = [(0, 0), (20, 0), (20, 20), (0, 20)]
    hole = [(3, 3), (3, 17), (17, 17), (17, 3)]
    island = [(7, 7), (13, 7), (13, 13), (7, 13)]
    rings = [outer, hole, island]
    original = [ring[:] for ring in rings]
    expected_area = 400 - 196 + 36
    expected = triangulate_contours(rings)
    _assert_exact_coverage(rings, expected, expected_area)
    reordered = triangulate_contours([list(reversed(island)), list(reversed(outer)), list(reversed(hole))])
    assert reordered == expected
    assert rings == original


@pytest.mark.parametrize(
    "rings",
    [
        [[(0, 0), (4, 4), (0, 4), (4, 0)]],
        [[(0, 0), (4, 0), (2, 0), (2, 3)]],
        [[(0, 0), (5, 0), (5, 5), (0, 5)], [(3, 3), (6, 3), (6, 6), (3, 6)]],
        [[(0, 0), (2, 0), (4, 0)]],
        [[(0, 0), (2, 0), (2, 2), (0, 2)], [(2, 0), (4, 0), (4, 2), (2, 2)]],
        [[(10**400, 0), (1, 0), (0, 1)]],
    ],
)
def test_malformed_or_crossing_contours_are_rejected(rings):
    with pytest.raises(ValueError):
        triangulate_contours(rings)


def test_vertex_triangle_and_operation_budgets_are_enforced():
    ring = [(0, 0), (4, 0), (4, 4), (0, 4)]
    with pytest.raises(ValueError, match="vertex limit"):
        triangulate_contours([ring], max_vertices=3)
    with pytest.raises(ValueError, match="triangle limit"):
        triangulate_contours([ring], max_triangles=1)
    with pytest.raises(ValueError, match="operation limit"):
        triangulate_contours([ring], max_operations=1)


def test_interior_vertex_splits_triangle_deterministically():
    rings = [[(0, 0), (2, 0), (2, 2), (0, 2)]]
    original = triangulate_contours(rings)
    refined = insert_interior_vertices(original, [(1, 0.5)])
    assert len(refined) == 4
    _assert_exact_coverage(rings, refined, 4)
    assert insert_interior_vertices(original, [(1, 0.5)]) == refined
    assert original == triangulate_contours(rings)


def test_interior_vertex_on_shared_edge_splits_both_incident_triangles():
    rings = [[(0, 0), (2, 0), (2, 2), (0, 2)]]
    original = triangulate_contours(rings)
    refined = insert_interior_vertices(original, [(1, 1)])
    assert len(refined) == 4
    _assert_exact_coverage(rings, refined, 4)
    assert insert_interior_vertices(original, [(1, 1)]) == refined


def test_multiple_grid_vertices_are_inserted_independent_of_input_order():
    rings = [[(0, 0), (2, 0), (2, 2), (0, 2)]]
    original = triangulate_contours(rings)
    points = [(0.5, 0.5), (1.5, 1.5), (0.5, 1.5), (1.5, 0.5)]
    refined = insert_interior_vertices(original, points)
    assert len(refined) == 10
    assert insert_interior_vertices(original, list(reversed(points))) == refined
    _assert_exact_coverage(rings, refined, 4)


@pytest.mark.parametrize("point", [[(1, 0)], [(3, 1)], [(0, 0)]])
def test_interior_vertex_rejects_boundary_outside_and_existing_vertices(point):
    base = triangulate_contours([[(0, 0), (2, 0), (2, 2), (0, 2)]])
    with pytest.raises(ValueError):
        insert_interior_vertices(base, point)


def test_interior_vertex_helper_enforces_output_budgets():
    base = triangulate_contours([[(0, 0), (2, 0), (2, 2), (0, 2)]])
    with pytest.raises(ValueError, match="triangle limit"):
        insert_interior_vertices(base, [(1, 0.5)], max_triangles=3)
    with pytest.raises(ValueError, match="vertex limit"):
        insert_interior_vertices(base, [(1, 0.5)], max_vertices=4)
    with pytest.raises(ValueError, match="operation limit"):
        insert_interior_vertices(base, [(1, 0.5)], max_operations=1)


def test_deterministic_output_for_same_input():
    rings = [[(0, 0), (9, 0), (9, 8), (0, 8)], [(2, 2), (2, 5), (5, 5), (5, 2)]]
    assert triangulate_contours(rings) == triangulate_contours(rings)


def test_random_mask_triangulation_has_exact_cell_coverage():
    randomizer = random.Random(29012)
    for height, width in ((1, 1), (3, 5), (8, 9)):
        mask = _Mask([[bool(randomizer.randrange(2)) for _ in range(width)] for _ in range(height)])
        triangles = triangulate_mask(mask)
        assert len(triangles) == 2 * mask.sum()
        assert sum(_area(triangle) for triangle in triangles) == mask.sum()
        for triangle in triangles:
            centroid = tuple(sum(point[axis] for point in triangle) / 3 for axis in (0, 1))
            x, y = int(centroid[0]), int(centroid[1])
            assert mask[y, x]
        for y in range(height):
            for x in range(width):
                for dx, dy in ((0.2, 0.3), (0.8, 0.6)):
                    point = (x + dx, y + dy)
                    covered = sum(_strictly_in_triangle(point, triangle) for triangle in triangles)
                    assert covered == int(mask[y, x])


def test_mask_pixel_and_triangle_budgets_are_enforced():
    mask = _Mask([[True, True], [True, True]])
    with pytest.raises(ValueError, match="pixel limit"):
        triangulate_mask(mask, max_pixels=3)
    with pytest.raises(ValueError, match="triangle limit"):
        triangulate_mask(mask, max_triangles=7)
