"""Dependency-free triangulation for even-odd contour sets and binary masks."""
from __future__ import annotations

from fractions import Fraction
from itertools import permutations
from math import isfinite
from typing import Iterable, Sequence


MAX_CONTOUR_VERTICES = 4096
MAX_CONTOUR_TRIANGLES = 8192
MAX_CONTOUR_OPERATIONS = 2_000_000
MAX_MASK_PIXELS = 262_144
MAX_MASK_TRIANGLES = 8192

Point = tuple[int | float, int | float]
Triangle = tuple[Point, Point, Point]


class _Budget:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def spend(self, amount: int = 1) -> None:
        self.used += amount
        if self.used > self.limit:
            raise ValueError(f"Triangulation exceeds the {self.limit:,}-operation limit")


def _validate_limit(value: int, maximum: int, label: str) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{label} must be an integer from 1 to {maximum:,}")
    return value


def _valid_coordinate(value: object) -> bool:
    if type(value) is int:
        return abs(value) <= 1e150
    return type(value) is float and isfinite(value) and abs(value) <= 1e150


def _orient(a: Point, b: Point, c: Point) -> float:
    if any(
        type(value) is Fraction or (type(value) is int and abs(value) > 2**53)
        for point in (a, b, c)
        for value in point
    ):
        exact = (
            (Fraction(b[0]) - Fraction(a[0])) * (Fraction(c[1]) - Fraction(a[1]))
            - (Fraction(b[1]) - Fraction(a[1])) * (Fraction(c[0]) - Fraction(a[0]))
        )
        return 1.0 if exact > 0 else (-1.0 if exact < 0 else 0.0)
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    cx, cy = float(c[0]), float(c[1])
    value = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if isfinite(value) and value != 0.0:
        # A nonzero floating result has the right sign except near cancellation.
        scale = abs((bx - ax) * (cy - ay)) + abs((by - ay) * (cx - ax))
        if scale and abs(value) / scale > 1e-14:
            return value
    exact = (
        (Fraction(b[0]) - Fraction(a[0])) * (Fraction(c[1]) - Fraction(a[1]))
        - (Fraction(b[1]) - Fraction(a[1])) * (Fraction(c[0]) - Fraction(a[0]))
    )
    return 1.0 if exact > 0 else (-1.0 if exact < 0 else 0.0)


def _on_segment(a: Point, b: Point, p: Point) -> bool:
    return (_orient(a, b, p) == 0
            and min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def _segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    o1, o2, o3, o4 = _orient(a, b, c), _orient(a, b, d), _orient(c, d, a), _orient(c, d, b)
    return (
        (o1 > 0 > o2 or o2 > 0 > o1) and (o3 > 0 > o4 or o4 > 0 > o3)
    ) or (o1 == 0 and _on_segment(a, b, c)) or (o2 == 0 and _on_segment(a, b, d)) or (
        o3 == 0 and _on_segment(c, d, a)
    ) or (o4 == 0 and _on_segment(c, d, b))


def _ring_area2(ring: Sequence[Point]) -> Fraction:
    return sum(
        Fraction(ring[index][0]) * Fraction(ring[(index + 1) % len(ring)][1])
        - Fraction(ring[(index + 1) % len(ring)][0]) * Fraction(ring[index][1])
        for index in range(len(ring))
    )


def _point_in_ring(point: Point, ring: Sequence[Point], budget: _Budget) -> bool:
    inside = False
    for index, a in enumerate(ring):
        budget.spend()
        b = ring[(index + 1) % len(ring)]
        if _on_segment(a, b, point):
            raise ValueError("Contour rings may not touch or overlap")
        if (a[1] > point[1]) != (b[1] > point[1]):
            turn = _orient(a, b, point)
            if (b[1] > a[1] and turn > 0) or (b[1] < a[1] and turn < 0):
                inside = not inside
    return inside


def _canonical_ring(ring: list[Point], counterclockwise: bool) -> list[Point]:
    if (_ring_area2(ring) > 0) != counterclockwise:
        ring.reverse()
    start = min(range(len(ring)), key=lambda index: ring[index])
    return ring[start:] + ring[:start]


def _validate_rings(contours: Iterable[Iterable[Sequence[int | float]]], budget: _Budget) -> list[list[Point]]:
    try:
        iterator = iter(contours)
    except TypeError:
        raise ValueError("Contours must be a non-empty sequence of rings") from None

    rings: list[list[Point]] = []
    total = 0
    for raw in iterator:
        if len(rings) >= MAX_CONTOUR_VERTICES:
            raise ValueError(f"Contours exceed the {MAX_CONTOUR_VERTICES:,}-vertex limit")
        try:
            point_iterator = iter(raw)
            ring = []
            for point in point_iterator:
                if len(ring) > MAX_CONTOUR_VERTICES:
                    raise ValueError(f"Contours exceed the {MAX_CONTOUR_VERTICES:,}-vertex limit")
                ring.append(tuple(point))
        except (TypeError, ValueError):
            raise ValueError("Each contour must be a sequence of coordinate pairs") from None
        if ring and len(ring[0]) == 2 and len(ring) > 1 and ring[0] == ring[-1]:
            ring.pop()
        if len(ring) < 3 or any(len(point) != 2 for point in ring):
            raise ValueError("Each contour ring must contain at least three coordinate pairs")
        for point in ring:
            if any(not _valid_coordinate(value) for value in point):
                raise ValueError("Contour coordinates must be finite integers or floats")
        if len(set(ring)) != len(ring) or any(ring[index] == ring[(index + 1) % len(ring)] for index in range(len(ring))):
            raise ValueError("Contour rings may not contain duplicate vertices")
        total += len(ring)
        if total > MAX_CONTOUR_VERTICES:
            raise ValueError(f"Contours exceed the {MAX_CONTOUR_VERTICES:,}-vertex limit")
        if _ring_area2(ring) == 0:
            raise ValueError("Contour rings must have non-zero area")
        for index, middle in enumerate(ring):
            previous, following = ring[index - 1], ring[(index + 1) % len(ring)]
            if (_orient(previous, middle, following) == 0
                    and (_on_segment(previous, middle, following)
                         or _on_segment(middle, following, previous))):
                raise ValueError("Contour rings may not have overlapping adjacent edges")
        for i in range(len(ring)):
            for j in range(i + 1, len(ring)):
                budget.spend()
                if j == i + 1 or (i == 0 and j == len(ring) - 1):
                    continue
                if _segments_intersect(ring[i], ring[(i + 1) % len(ring)], ring[j], ring[(j + 1) % len(ring)]):
                    raise ValueError("Contour rings must be simple and non-self-intersecting")
        rings.append(ring)

    # Distinct rings cannot cross or touch; this also makes containment unambiguous.
    for first in range(len(rings)):
        for second in range(first + 1, len(rings)):
            for i, a in enumerate(rings[first]):
                b = rings[first][(i + 1) % len(rings[first])]
                for j, c in enumerate(rings[second]):
                    budget.spend()
                    d = rings[second][(j + 1) % len(rings[second])]
                    if _segments_intersect(a, b, c, d):
                        raise ValueError("Contour rings may not cross or touch")
    return rings


def _inside_triangle(point: Point, a: Point, b: Point, c: Point) -> bool:
    return _orient(a, b, point) >= 0 and _orient(b, c, point) >= 0 and _orient(c, a, point) >= 0


def _visible_bridge(
    hole_point: Point,
    outer_point: Point,
    rings: Sequence[Sequence[Point]],
    merged: Sequence[Point],
    budget: _Budget,
) -> bool:
    if hole_point == outer_point:
        return False
    for ring in rings:
        for index, a in enumerate(ring):
            budget.spend()
            b = ring[(index + 1) % len(ring)]
            if a in (hole_point, outer_point) or b in (hole_point, outer_point):
                # A bridge may meet a contour at its endpoint, but not run along it.
                if _orient(hole_point, outer_point, a) == 0 and _orient(hole_point, outer_point, b) == 0:
                    if _on_segment(hole_point, outer_point, a) or _on_segment(hole_point, outer_point, b):
                        return False
                continue
            if _segments_intersect(hole_point, outer_point, a, b):
                return False
    for index, a in enumerate(merged):
        budget.spend()
        b = merged[(index + 1) % len(merged)]
        if a in (hole_point, outer_point) or b in (hole_point, outer_point):
            continue
        if _segments_intersect(hole_point, outer_point, a, b):
            return False
    midpoint = (
        (Fraction(hole_point[0]) + Fraction(outer_point[0])) / 2,
        (Fraction(hole_point[1]) + Fraction(outer_point[1])) / 2,
    )
    parity = False
    for ring in rings:
        inside = False
        for index, a in enumerate(ring):
            budget.spend()
            b = ring[(index + 1) % len(ring)]
            if (a[1] > midpoint[1]) != (b[1] > midpoint[1]):
                turn = _orient(a, b, midpoint)
                if (b[1] > a[1] and turn > 0) or (b[1] < a[1] and turn < 0):
                    inside = not inside
        parity ^= inside
    return parity


def _ear_clip(poly: list[Point], budget: _Budget) -> list[Triangle]:
    # Remove redundant collinear nodes while retaining the original source vertices
    # in the input rings (triangulation never edits those rings).
    changed = True
    while changed and len(poly) > 3:
        changed = False
        for index in range(len(poly)):
            budget.spend()
            prev, point, nxt = poly[index - 1], poly[index], poly[(index + 1) % len(poly)]
            if point in (prev, nxt) or (_orient(prev, point, nxt) == 0 and _on_segment(prev, nxt, point)):
                del poly[index]
                changed = True
                break
    if len(poly) < 3:
        raise ValueError("Contour component is degenerate")
    if _ring_area2(poly) < 0:
        poly.reverse()

    triangles: list[Triangle] = []
    while len(poly) > 3:
        found = False
        for index in range(len(poly)):
            budget.spend()
            a, b, c = poly[index - 1], poly[index], poly[(index + 1) % len(poly)]
            if _orient(a, b, c) <= 0:
                continue
            blocked = False
            for other_index, other in enumerate(poly):
                budget.spend()
                if other_index in ((index - 1) % len(poly), index, (index + 1) % len(poly)):
                    continue
                if (_inside_triangle(other, a, b, c)
                        and _orient(poly[other_index - 1], other, poly[(other_index + 1) % len(poly)]) <= 0):
                    blocked = True
                    break
            if blocked:
                continue
            triangles.append((a, b, c))
            del poly[index]
            found = True
            break
        if not found:
            raise ValueError("Unable to triangulate contour component with a valid ear")
    if _orient(poly[0], poly[1], poly[2]) <= 0:
        raise ValueError("Contour component is degenerate")
    triangles.append((poly[0], poly[1], poly[2]))
    return triangles


def _triangulate_component(
    shell: Sequence[Point],
    holes: Sequence[Sequence[Point]],
    rings: Sequence[Sequence[Point]],
    budget: _Budget,
) -> list[Triangle]:
    if len(holes) <= 5:
        orders = list(permutations(holes))
        preferred = tuple(holes)
        orders.sort(key=lambda order: (order != preferred, tuple(tuple(ring) for ring in order)))
    else:
        orders = [tuple(holes), tuple(reversed(holes))]

    for order in orders:
        merged = list(shell)
        bridge_vertices: set[Point] = set()
        for original_hole in order:
            hole = list(original_hole)
            h_index = max(range(len(hole)), key=lambda i: (hole[i][0], -hole[i][1], hole[i]))
            hole = hole[h_index:] + hole[:h_index]
            candidates = sorted(
                range(len(merged)),
                key=lambda i: (
                    merged[i] in bridge_vertices,
                    (float(merged[i][0]) - float(hole[0][0])) ** 2
                    + (float(merged[i][1]) - float(hole[0][1])) ** 2,
                    merged[i],
                    i,
                ),
            )
            bridge_index = next((
                index for index in candidates
                if _visible_bridge(hole[0], merged[index], rings, merged, budget)
            ), None)
            if bridge_index is None:
                break
            bridge_vertices.add(merged[bridge_index])
            merged = (
                merged[:bridge_index + 1]
                + hole
                + [hole[0], merged[bridge_index]]
                + merged[bridge_index + 1:]
            )
        else:
            try:
                return _ear_clip(merged, budget)
            except ValueError as error:
                if "operation limit" in str(error):
                    raise
    raise ValueError("Unable to triangulate contour component with valid hole bridges")


def triangulate_contours(
    contours: Iterable[Iterable[Sequence[int | float]]],
    *,
    max_vertices: int = MAX_CONTOUR_VERTICES,
    max_triangles: int = MAX_CONTOUR_TRIANGLES,
    max_operations: int = MAX_CONTOUR_OPERATIONS,
) -> list[Triangle]:
    """Triangulate closed rings using even-odd fill, preserving input coordinates.

    Rings may be in any order or winding. Their boundaries must be simple and
    mutually disjoint. Nested rings alternate filled and empty; disjoint outer
    rings and nested islands are supported. Output is deterministic and consists
    only of triangles whose vertices are source coordinate tuples.
    """
    vertex_limit = _validate_limit(max_vertices, MAX_CONTOUR_VERTICES, "max_vertices")
    triangle_limit = _validate_limit(max_triangles, MAX_CONTOUR_TRIANGLES, "max_triangles")
    operation_limit = _validate_limit(max_operations, MAX_CONTOUR_OPERATIONS, "max_operations")
    budget = _Budget(operation_limit)
    rings = _validate_rings(contours, budget)
    if sum(map(len, rings)) > vertex_limit:
        raise ValueError(f"Contours exceed the configured {vertex_limit:,}-vertex limit")

    parents: list[int | None] = [None] * len(rings)
    areas = [abs(_ring_area2(ring)) for ring in rings]
    for index, ring in enumerate(rings):
        containers = [
            other for other, candidate in enumerate(rings)
            if other != index and areas[other] > areas[index]
            and _point_in_ring(ring[0], candidate, budget)
        ]
        if containers:
            parents[index] = min(containers, key=lambda parent: areas[parent])
    depths: list[int] = []
    for index in range(len(rings)):
        depth, parent = 0, parents[index]
        while parent is not None:
            depth += 1
            parent = parents[parent]
            if depth > len(rings):
                raise ValueError("Contour nesting is invalid")
        depths.append(depth)

    canonical = [
        _canonical_ring(ring[:], counterclockwise=(depths[index] % 2 == 0))
        for index, ring in enumerate(rings)
    ]
    components: list[tuple[tuple[Point, ...], list[Triangle]]] = []
    for outer_index, shell in enumerate(canonical):
        if depths[outer_index] % 2:
            continue
        holes = [
            index for index, parent in enumerate(parents)
            if parent == outer_index and depths[index] == depths[outer_index] + 1
        ]
        holes.sort(key=lambda index: (
            -max(point[0] for point in canonical[index]),
            min(point[1] for point in canonical[index]),
            tuple(canonical[index]),
        ))
        component_triangles = _triangulate_component(
            shell,
            [canonical[index] for index in holes],
            rings,
            budget,
        )
        if len(component_triangles) + sum(len(item[1]) for item in components) > triangle_limit:
            raise ValueError(f"Triangulation exceeds the configured {triangle_limit:,}-triangle limit")
        components.append((tuple(shell), component_triangles))

    components.sort(key=lambda item: item[0])
    result = [triangle for _, triangles in components for triangle in triangles]
    if len(result) > triangle_limit:
        raise ValueError(f"Triangulation exceeds the configured {triangle_limit:,}-triangle limit")
    return result


def insert_interior_vertices(
    triangles: Iterable[Sequence[Sequence[int | float]]],
    points: Iterable[Sequence[int | float]],
    *,
    max_vertices: int = MAX_CONTOUR_VERTICES,
    max_triangles: int = MAX_CONTOUR_TRIANGLES,
    max_operations: int = MAX_CONTOUR_OPERATIONS,
) -> list[Triangle]:
    """Insert interior points into a triangle mesh using deterministic splits.

    A point strictly inside a triangle creates three triangles. A point on a
    shared interior edge splits both incident triangles, preserving a conforming
    mesh. Existing vertices, boundary-edge points, and points outside the mesh
    are rejected. The input mesh is expected to be a non-overlapping
    triangulation; its triangles are not modified.
    """
    vertex_limit = _validate_limit(max_vertices, MAX_CONTOUR_VERTICES, "max_vertices")
    triangle_limit = _validate_limit(max_triangles, MAX_CONTOUR_TRIANGLES, "max_triangles")
    operation_limit = _validate_limit(max_operations, MAX_CONTOUR_OPERATIONS, "max_operations")
    budget = _Budget(operation_limit)

    mesh: list[Triangle] = []
    try:
        triangle_iterator = iter(triangles)
    except TypeError:
        raise ValueError("Triangles must be a non-empty sequence of coordinate triples") from None
    for raw_triangle in triangle_iterator:
        if len(mesh) >= triangle_limit:
            raise ValueError(f"Input mesh exceeds the configured {triangle_limit:,}-triangle limit")
        try:
            triangle = tuple(tuple(point) for point in raw_triangle)
        except (TypeError, ValueError):
            raise ValueError("Each triangle must contain three coordinate pairs") from None
        if len(triangle) != 3 or any(len(point) != 2 for point in triangle):
            raise ValueError("Each triangle must contain three coordinate pairs")
        if any(not _valid_coordinate(value) for point in triangle for value in point):
            raise ValueError("Triangle coordinates must be finite integers or floats")
        if len(set(triangle)) != 3:
            raise ValueError("Triangles must have three distinct vertices")
        orientation = _orient(triangle[0], triangle[1], triangle[2])
        if orientation == 0:
            raise ValueError("Triangles must have non-zero area")
        if orientation < 0:
            triangle = (triangle[0], triangle[2], triangle[1])
        mesh.append(triangle)  # type: ignore[arg-type]
    if not mesh:
        raise ValueError("Triangles must contain at least one triangle")

    vertices = {point for triangle in mesh for point in triangle}
    if len(vertices) > vertex_limit:
        raise ValueError(f"Input mesh exceeds the configured {vertex_limit:,}-vertex limit")
    point_values: list[Point] = []
    try:
        point_iterator = iter(points)
    except TypeError:
        raise ValueError("Interior points must be a sequence of coordinate pairs") from None
    for raw_point in point_iterator:
        if len(point_values) >= vertex_limit:
            raise ValueError(f"Interior points exceed the configured {vertex_limit:,}-vertex limit")
        try:
            point = tuple(raw_point)
        except TypeError:
            raise ValueError("Interior points must be coordinate pairs") from None
        if len(point) != 2 or any(not _valid_coordinate(value) for value in point):
            raise ValueError("Interior points must contain finite integer or float coordinates")
        point_values.append(point)  # type: ignore[arg-type]
    if len(set(point_values)) != len(point_values):
        raise ValueError("Interior points must be unique")
    point_values.sort()

    for point in point_values:
        if point in vertices:
            raise ValueError("Interior point duplicates an existing mesh vertex")
        strictly_containing: list[int] = []
        edge_containing: list[tuple[int, int, tuple[Point, Point]]] = []
        for triangle_index, triangle in enumerate(mesh):
            budget.spend()
            turns = [
                _orient(triangle[index], triangle[(index + 1) % 3], point)
                for index in range(3)
            ]
            if all(turn >= 0 for turn in turns):
                zero_edges = [index for index, turn in enumerate(turns) if turn == 0]
                if not zero_edges:
                    strictly_containing.append(triangle_index)
                elif len(zero_edges) == 1:
                    edge_index = zero_edges[0]
                    edge_containing.append((
                        triangle_index,
                        edge_index,
                        (triangle[edge_index], triangle[(edge_index + 1) % 3]),
                    ))
                else:
                    raise ValueError("Interior point duplicates an existing mesh vertex")

        if strictly_containing and edge_containing:
            raise ValueError("Interior point falls on an overlapping or non-conforming mesh")
        if len(strictly_containing) == 1 and not edge_containing:
            triangle_index = strictly_containing[0]
            a, b, c = mesh[triangle_index]
            mesh[triangle_index:triangle_index + 1] = [
                (a, b, point), (b, c, point), (c, a, point)
            ]
        elif not strictly_containing and edge_containing:
            if len(edge_containing) != 2 or edge_containing[0][2] not in (
                edge_containing[1][2], tuple(reversed(edge_containing[1][2]))
            ):
                raise ValueError("Interior point must lie on a shared interior mesh edge")
            replacements: dict[int, tuple[Triangle, Triangle]] = {}
            for triangle_index, edge_index, _ in edge_containing:
                a = mesh[triangle_index][edge_index]
                b = mesh[triangle_index][(edge_index + 1) % 3]
                c = mesh[triangle_index][(edge_index + 2) % 3]
                replacements[triangle_index] = ((a, point, c), (point, b, c))
            split_mesh: list[Triangle] = []
            for triangle_index, triangle in enumerate(mesh):
                split_mesh.extend(replacements.get(triangle_index, (triangle,)))
            mesh = split_mesh
        else:
            raise ValueError("Interior point lies outside the triangulated polygon")

        if len(mesh) > triangle_limit:
            raise ValueError(f"Point insertion exceeds the configured {triangle_limit:,}-triangle limit")
        vertices.add(point)
        if len(vertices) > vertex_limit:
            raise ValueError(f"Point insertion exceeds the configured {vertex_limit:,}-vertex limit")
    return mesh


def triangulate_mask(
    mask: object,
    *,
    max_pixels: int = MAX_MASK_PIXELS,
    max_triangles: int = MAX_MASK_TRIANGLES,
) -> list[Triangle]:
    """Triangulate a 2-D boolean mask as two triangles per occupied pixel cell.

    This bounded alternative preserves raster coverage exactly at pixel-cell
    resolution, but produces staircase boundaries, does not simplify adjacent
    cells, and may emit internal shared edges. Mask entries are truth-tested;
    the accepted input must expose a rectangular ``shape`` and index by row/column.
    """
    pixel_limit = _validate_limit(max_pixels, MAX_MASK_PIXELS, "max_pixels")
    triangle_limit = _validate_limit(max_triangles, MAX_MASK_TRIANGLES, "max_triangles")
    shape = getattr(mask, "shape", None)
    if (not isinstance(shape, tuple) or len(shape) != 2
            or any(type(value) is not int or value < 0 for value in shape)):
        raise ValueError("Mask must be a two-dimensional array-like value")
    height, width = shape
    if width * height > pixel_limit:
        raise ValueError(f"Mask exceeds the configured {pixel_limit:,}-pixel limit")
    triangles: list[Triangle] = []
    for y in range(height):
        for x in range(width):
            try:
                occupied = bool(mask[y, x])  # type: ignore[index]
            except (IndexError, TypeError, ValueError):
                raise ValueError("Mask must support rectangular row/column indexing") from None
            if occupied:
                if len(triangles) + 2 > triangle_limit:
                    raise ValueError(f"Mask triangulation exceeds the configured {triangle_limit:,}-triangle limit")
                upper_left = (x, y)
                upper_right = (x + 1, y)
                lower_right = (x + 1, y + 1)
                lower_left = (x, y + 1)
                triangles.extend(((upper_left, upper_right, lower_right), (upper_left, lower_right, lower_left)))
    return triangles


__all__ = [
    "MAX_CONTOUR_OPERATIONS",
    "MAX_CONTOUR_TRIANGLES",
    "MAX_CONTOUR_VERTICES",
    "MAX_MASK_PIXELS",
    "MAX_MASK_TRIANGLES",
    "Triangle",
    "insert_interior_vertices",
    "triangulate_contours",
    "triangulate_mask",
]
