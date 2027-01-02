"""Build pixel-accurate protection masks for locked atlas regions."""
from __future__ import annotations

from PIL import Image, ImageDraw

from .atlas_document import MAX_DOCUMENT_PIXELS
from .texture_atlas import (
    MAX_ATLAS_PIXELS, MAX_REGIONS, _region_box, _region_shape_mask,
    _validate_region_shape,
)


def build_locked_region_mask(
    size: tuple[int, int], regions: list[dict], *, box=None, tiled_document=False,
) -> Image.Image:
    """Return a caller-owned L-mode mask containing the union of locked shapes.

    Both atlas size and the aggregate area of locked region bounds are limited
    to the atlas working limit, including overlapping regions. Tile documents
    may opt into 8K dimensions only for windows at most 512 pixels per axis;
    polygon rasterization retains its separate full-mask limit.
    """
    limit = MAX_ATLAS_PIXELS
    if tiled_document:
        if (type(box) not in (tuple, list) or len(box) != 4
                or any(type(value) is not int for value in box)
                or box[2] - box[0] > 512 or box[3] - box[1] > 512):
            raise ValueError("Tile-document protection requires a bounded window")
        limit = MAX_DOCUMENT_PIXELS
    if (type(size) is not tuple or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or size[0] * size[1] > limit
            or type(regions) is not list or len(regions) > MAX_REGIONS):
        raise ValueError("Invalid atlas protection mask size or regions")

    locked = []
    total_area = 0
    for region in regions:
        if type(region) is not dict:
            raise ValueError("Invalid atlas region")
        if not region.get("locked", False):
            continue
        bounds = _region_box(region, size)
        total_area += (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
        if total_area > limit:
            raise ValueError("Locked regions exceed the atlas mask working limit")
        locked.append((region, bounds))

    if box is not None and (
            type(box) not in (tuple, list) or len(box) != 4
            or any(type(value) is not int for value in box)
            or not 0 <= box[0] < box[2] <= size[0]
            or not 0 <= box[1] < box[3] <= size[1]):
        raise ValueError("Invalid atlas protection mask window")
    if box is not None:
        for region, _region_bounds in locked:
            _validate_region_shape(region)
            points = region.get("points")
            if points is not None and (
                    type(points) is not list or not 3 <= len(points) <= 16_384
                    or any(type(point) not in (tuple, list) or len(point) != 2
                           or any(type(value) is not int for value in point)
                           for point in points)):
                raise ValueError("Invalid polygon mask dimensions or points")
    window = tuple(box) if box is not None else (0, 0, *size)
    protection = Image.new(
        "L", (window[2] - window[0], window[3] - window[1]), 0,
    )
    try:
        draw = ImageDraw.Draw(protection)
        for region, region_box in locked:
            left = max(window[0], region_box[0])
            top = max(window[1], region_box[1])
            right = min(window[2], region_box[2])
            bottom = min(window[3], region_box[3])
            if right <= left or bottom <= top:
                continue
            region_size = (
                region_box[2] - region_box[0], region_box[3] - region_box[1],
            )
            if box is None:
                shape = _region_shape_mask(region_size, region)
            else:
                shape = _region_shape_mask(region_size, region, box=(
                    left - region_box[0], top - region_box[1],
                    right - region_box[0], bottom - region_box[1],
                ))
            target = (left - window[0], top - window[1])
            if shape is None:
                draw.rectangle((target[0], target[1],
                                right - window[0] - 1, bottom - window[1] - 1),
                               fill=255)
            else:
                try:
                    protection.paste(255, target, shape)
                finally:
                    shape.close()
        return protection
    except Exception:
        protection.close()
        raise
