"""Shared bounded tile traversal for atlas image operations."""
from __future__ import annotations


class AtlasProcessingCancelled(Exception):
    """Raised when an atlas processing operation is cancelled."""


def check_cancelled(cancel_check):
    if cancel_check is not None and cancel_check():
        raise AtlasProcessingCancelled("Atlas processing was cancelled")


def iter_tiles(box, *, tile_size=512, halo=0, cancel_check=None):
    """Yield core and halo boxes clipped to the supplied image-space bounds."""
    if (type(box) not in (tuple, list) or len(box) != 4
            or any(type(value) is not int for value in box)
            or box[2] < box[0] or box[3] < box[1]
            or type(tile_size) is not int or tile_size < 1
            or type(halo) is not int or halo < 0
            or (cancel_check is not None and not callable(cancel_check))):
        raise ValueError("Invalid atlas tile bounds or processing options")
    left, top, right, bottom = box
    for y in range(top, bottom, tile_size):
        for x in range(left, right, tile_size):
            check_cancelled(cancel_check)
            core = (x, y, min(right, x + tile_size), min(bottom, y + tile_size))
            expanded = (
                max(left, core[0] - halo), max(top, core[1] - halo),
                min(right, core[2] + halo), min(bottom, core[3] + halo),
            )
            yield core, expanded
    check_cancelled(cancel_check)
