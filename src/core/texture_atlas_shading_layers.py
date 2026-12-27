"""Serializable shading layers and region-mask snapshots for atlas projects.

The renderer accepts caller-owned PIL masks; this module keeps project and
history state JSON-compatible and materializes those masks only while rendering.
"""
from __future__ import annotations

import base64
import binascii
import copy
from contextlib import ExitStack, closing, contextmanager
import io

from PIL import Image

from .texture_atlas import MAX_ATLAS_PIXELS, _region_box, _region_shape_mask
from .texture_atlas_shading import MAX_SHADING_LAYERS, _BLEND_MODES

MAX_MASK_BYTES = 16 * 1024 * 1024
MAX_TOTAL_MASK_PIXELS = MAX_ATLAS_PIXELS * 2


def _validate_size(size):
    if (type(size) not in (tuple, list) or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or size[0] * size[1] > MAX_ATLAS_PIXELS):
        raise ValueError("Invalid shading atlas dimensions")
    return tuple(size)


def _decode_mask(encoded, size):
    if type(encoded) is not str or len(encoded) > (MAX_MASK_BYTES + 2) // 3 * 4:
        raise ValueError("Invalid or oversized shading mask")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_MASK_BYTES:
            raise ValueError("Shading mask is too large")
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != "PNG" or image.mode != "L"
                    or image.size != size or getattr(image, "n_frames", 1) != 1):
                raise ValueError("Shading mask must be a matching grayscale PNG")
            image.load()
            return image.copy()
    except (binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded shading mask") from error


def validate_shading_layers(layers, size):
    """Validate JSON-compatible layers, including embedded masks, without mutation."""
    size = _validate_size(size)
    if type(layers) is not list or len(layers) > MAX_SHADING_LAYERS:
        raise ValueError("Invalid shading layer list")
    mask_count = 0
    encoded_bytes = 0
    for layer in layers:
        if (type(layer) is not dict
                or set(layer) - {
                    "kind", "strength", "visible", "mask", "opacity", "color", "blend_mode",
                }
                or layer.get("kind") not in ("highlight", "shadow")
                or type(layer.get("strength")) is not int
                or not 0 <= layer["strength"] <= 100
                or type(layer.get("visible")) is not bool
                or type(layer.get("opacity", 100)) is not int
                or not 0 <= layer.get("opacity", 100) <= 100
                or type(layer.get("blend_mode", "normal")) is not str
                or layer.get("blend_mode", "normal") not in _BLEND_MODES):
            raise ValueError("Invalid shading layer")
        color = layer.get("color")
        if color is not None and (
                type(color) is not list or len(color) != 3
                or any(type(channel) is not int or not 0 <= channel <= 255
                       for channel in color)):
            raise ValueError("Shading color must be a JSON RGB array")
        mask = layer.get("mask")
        if mask is not None:
            mask_count += 1
            if mask_count * size[0] * size[1] > MAX_TOTAL_MASK_PIXELS:
                raise ValueError("Shading masks exceed the pixel budget")
            if type(mask) is not str:
                raise ValueError("Invalid shading mask")
            encoded_bytes += len(mask)
            if encoded_bytes > (MAX_MASK_BYTES + 2) // 3 * 4:
                raise ValueError("Shading masks exceed the size budget")
            with closing(_decode_mask(mask, size)):
                pass
    return layers


def shading_region_mask(size, region):
    """Capture a selected unlocked region's shape as a project-safe PNG mask."""
    size = _validate_size(size)
    x, y, right, bottom = _region_box(region, size)
    if "locked" in region and type(region["locked"]) is not bool:
        raise ValueError("Invalid region lock state")
    if region.get("locked", False):
        raise ValueError("Cannot create a shading mask from a locked region")
    points = region.get("points")
    if points is not None and (
            type(points) is not list or not 3 <= len(points) <= 16_384
            or any(type(point) is not list or len(point) != 2
                   or any(type(value) is not int for value in point)
                   or not 0 <= point[0] < right - x
                   or not 0 <= point[1] < bottom - y for point in points)):
        raise ValueError("Invalid region polygon")
    with closing(Image.new("L", size, 0)) as mask:
        shape = _region_shape_mask((right - x, bottom - y), region)
        if shape is None:
            mask.paste(255, (x, y, right, bottom))
        else:
            with closing(shape):
                mask.paste(shape, (x, y))
        with io.BytesIO() as buffer:
            mask.save(buffer, format="PNG")
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    if len(encoded) > (MAX_MASK_BYTES + 2) // 3 * 4:
        raise ValueError("Shading mask is too large")
    return encoded


@contextmanager
def materialize_shading_layers(layers, size):
    """Yield renderer-ready layers and close the temporary masks on exit."""
    size = _validate_size(size)
    validate_shading_layers(layers, size)
    with ExitStack() as stack:
        result = []
        for layer in layers:
            mask = layer.get("mask")
            materialized = {
                **layer,
                "mask": stack.enter_context(closing(_decode_mask(mask, size)))
                if mask is not None else None,
            }
            if layer.get("color") is not None:
                materialized["color"] = tuple(layer["color"])
            result.append(materialized)
        yield result


def resize_shading_layers(layers, old_size, new_size):
    """Resize captured masks using nearest-neighbor sampling, without mutation."""
    old_size = _validate_size(old_size)
    new_size = _validate_size(new_size)
    validate_shading_layers(layers, old_size)
    result = copy.deepcopy(layers)
    for layer in result:
        if layer.get("mask") is not None:
            with closing(_decode_mask(layer["mask"], old_size)) as mask:
                with closing(mask.resize(new_size, Image.Resampling.NEAREST)) as resized:
                    with io.BytesIO() as buffer:
                        resized.save(buffer, format="PNG")
                        layer["mask"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    validate_shading_layers(result, new_size)
    return result
