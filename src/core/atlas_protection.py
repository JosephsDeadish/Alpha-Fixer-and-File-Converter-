"""Build pixel-accurate protection masks for locked atlas regions."""
from __future__ import annotations

from PIL import Image, ImageDraw

from .texture_atlas import (
    MAX_ATLAS_PIXELS, MAX_REGIONS, _region_box, _region_shape_mask,
)


def build_locked_region_mask(
    size: tuple[int, int], regions: list[dict],
) -> Image.Image:
    """Return a caller-owned L-mode mask containing the union of locked shapes.

    Both atlas size and the aggregate area of locked region bounds are limited
    to the atlas working limit, including overlapping regions.
    """
    if (type(size) is not tuple or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or size[0] * size[1] > MAX_ATLAS_PIXELS
            or type(regions) is not list or len(regions) > MAX_REGIONS):
        raise ValueError("Invalid atlas protection mask size or regions")

    locked = []
    total_area = 0
    for region in regions:
        if type(region) is not dict:
            raise ValueError("Invalid atlas region")
        if not region.get("locked", False):
            continue
        box = _region_box(region, size)
        total_area += (box[2] - box[0]) * (box[3] - box[1])
        if total_area > MAX_ATLAS_PIXELS:
            raise ValueError("Locked regions exceed the atlas mask working limit")
        locked.append((region, box))

    protection = Image.new("L", size, 0)
    try:
        draw = ImageDraw.Draw(protection)
        for region, box in locked:
            shape = _region_shape_mask((box[2] - box[0], box[3] - box[1]), region)
            if shape is None:
                draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=255)
            else:
                try:
                    protection.paste(255, box[:2], shape)
                finally:
                    shape.close()
        return protection
    except Exception:
        protection.close()
        raise
