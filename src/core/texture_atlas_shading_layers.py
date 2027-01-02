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
import struct
import zlib

from PIL import Image

from .atlas_document import MAX_DIMENSION, TileDocument
from .atlas_document_export import _chunk
from .atlas_processing import check_cancelled
from .texture_atlas import MAX_ATLAS_PIXELS, _region_box, _region_shape_mask
from .texture_atlas_shading import (
    MAX_SHADING_LAYERS, MAX_SHADING_PIXELS, _BLEND_MODES,
)

MAX_MASK_BYTES = 16 * 1024 * 1024
MAX_TOTAL_MASK_PIXELS = MAX_ATLAS_PIXELS * 2
MAX_TOTAL_DEPTH_MAP_PIXELS = MAX_ATLAS_PIXELS * 2
MAX_TOTAL_DEPTH_MAP_BASE64_BYTES = 64 * 1024 * 1024


def _validate_size(size, *, tiled=False):
    if (type(size) not in (tuple, list) or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or (any(value > MAX_DIMENSION for value in size) if tiled
                else size[0] * size[1] > MAX_ATLAS_PIXELS)):
        raise ValueError("Invalid shading atlas dimensions")
    return tuple(size)


def _decode_mask(encoded, size):
    if type(encoded) is not str or len(encoded) > (MAX_MASK_BYTES + 2) // 3 * 4:
        raise ValueError("Invalid or oversized shading mask")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_MASK_BYTES:
            raise ValueError("Shading mask is too large")
        with io.BytesIO(raw) as stream:
            image = Image.open(stream)
            try:
                if (image.format != "PNG" or image.mode != "L"
                        or image.size != size or getattr(image, "n_frames", 1) != 1):
                    raise ValueError("Shading mask must be a matching grayscale PNG")
                image.load()
                return image
            except BaseException:
                image.close()
                raise
    except (binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded shading mask") from error


def _decode_depth_map(encoded, size):
    if (type(encoded) is not str
            or len(encoded) > (MAX_TOTAL_DEPTH_MAP_BASE64_BYTES + 2) // 3 * 4):
        raise ValueError("Invalid or oversized shading depth map")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_TOTAL_DEPTH_MAP_BASE64_BYTES:
            raise ValueError("Shading depth maps are too large")
        with io.BytesIO(raw) as stream:
            image = Image.open(stream)
            try:
                if (image.format != "PNG" or image.mode != "L"
                        or image.size != size or getattr(image, "n_frames", 1) != 1):
                    raise ValueError("Shading depth map must be a matching grayscale PNG")
                image.load()
                return image
            except BaseException:
                image.close()
                raise
    except (binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded shading depth map") from error


def encode_shading_depth_map(image, *, cancel_check=None):
    """Encode a grayscale depth map, borrowing tile documents via a snapshot.

    The existing project and renderer budgets apply to both input types.
    """
    if (not isinstance(image, (Image.Image, TileDocument)) or image.mode != "L"
            or (cancel_check is not None and not callable(cancel_check))):
        raise ValueError("Shading depth maps must be grayscale images")
    _validate_size(image.size)
    if image.width * image.height > MAX_SHADING_PIXELS:
        raise ValueError("Shading depth map exceeds the renderer pixel limit")
    check_cancelled(cancel_check)
    if isinstance(image, TileDocument):
        with image.copy(cancel_check=cancel_check) as snapshot, io.BytesIO() as buffer:
            buffer.write(b"\x89PNG\r\n\x1a\n")
            _chunk(buffer, b"IHDR", struct.pack(">IIBBBBB", *snapshot.size, 8, 0, 0, 0, 0))
            compressor = zlib.compressobj()

            def write_data(data):
                if data:
                    if buffer.tell() + len(data) + 12 > MAX_TOTAL_DEPTH_MAP_BASE64_BYTES:
                        raise ValueError("Shading depth map exceeds the project size budget")
                    _chunk(buffer, b"IDAT", data)

            for top in range(0, snapshot.height, snapshot.tile_size):
                check_cancelled(cancel_check)
                bottom = min(top + snapshot.tile_size, snapshot.height)
                with snapshot.crop((0, top, snapshot.width, bottom)) as band:
                    pixels = band.tobytes()
                for offset in range(0, len(pixels), snapshot.width):
                    check_cancelled(cancel_check)
                    write_data(compressor.compress(b"\0" + pixels[offset:offset + snapshot.width]))
            write_data(compressor.flush())
            _chunk(buffer, b"IEND", b"")
            check_cancelled(cancel_check)
            raw = buffer.getvalue()
    else:
        with io.BytesIO() as buffer:
            image.save(buffer, format="PNG")
            raw = buffer.getvalue()
        check_cancelled(cancel_check)
    if len(raw) > MAX_TOTAL_DEPTH_MAP_BASE64_BYTES:
        raise ValueError("Shading depth map exceeds the project size budget")
    return base64.b64encode(raw).decode("ascii")


def validate_shading_layers(layers, size, *, tiled=False):
    """Validate JSON-compatible layers without mutation.

    Tiled mode accepts document dimensions for resource-free layers only;
    embedded PNGs retain the existing pixel and size budgets.
    """
    return _validate_shading_layers(layers, size, tiled=tiled)


def _validate_shading_layers(layers, size, *, on_decoded=None, cancel_check=None,
                             tiled=False):
    size = _validate_size(size, tiled=tiled)
    if type(layers) is not list or len(layers) > MAX_SHADING_LAYERS:
        raise ValueError("Invalid shading layer list")
    mask_count = 0
    encoded_bytes = 0
    depth_map_pixels = 0
    depth_map_bytes = 0
    for index, layer in enumerate(layers):
        check_cancelled(cancel_check)
        if (type(layer) is not dict
                or set(layer) - {
                    "kind", "strength", "visible", "mask", "opacity", "color", "blend_mode",
                    "depth_map", "azimuth", "elevation", "ambient", "softness",
                }
                or layer.get("kind") not in ("highlight", "shadow")
                or type(layer.get("strength")) is not int
                or not 0 <= layer["strength"] <= 100
                or type(layer.get("visible")) is not bool
                or type(layer.get("opacity", 100)) is not int
                or not 0 <= layer.get("opacity", 100) <= 100
                or type(layer.get("blend_mode", "normal")) is not str
                or layer.get("blend_mode", "normal") not in _BLEND_MODES
                or type(layer.get("azimuth", 315)) is not int
                or not 0 <= layer.get("azimuth", 315) <= 359
                or type(layer.get("elevation", 45)) is not int
                or not 0 <= layer.get("elevation", 45) <= 90
                or type(layer.get("ambient", 20)) is not int
                or not 0 <= layer.get("ambient", 20) <= 100
                or type(layer.get("softness", 0)) is not int
                or not 0 <= layer.get("softness", 0) <= 64):
            raise ValueError("Invalid shading layer")
        color = layer.get("color")
        if color is not None and (
                type(color) is not list or len(color) != 3
                or any(type(channel) is not int or not 0 <= channel <= 255
                       for channel in color)):
            raise ValueError("Shading color must be a JSON RGB array")
        mask = layer.get("mask")
        if mask is not None:
            if size[0] * size[1] > MAX_ATLAS_PIXELS:
                raise ValueError("Shading mask exceeds the embedded pixel limit")
            mask_count += 1
            if mask_count * size[0] * size[1] > MAX_TOTAL_MASK_PIXELS:
                raise ValueError("Shading masks exceed the pixel budget")
            if type(mask) is not str:
                raise ValueError("Invalid shading mask")
            encoded_bytes += len(mask)
            if encoded_bytes > (MAX_MASK_BYTES + 2) // 3 * 4:
                raise ValueError("Shading masks exceed the size budget")
            image = _decode_mask(mask, size)
            if on_decoded is None:
                image.close()
            else:
                try:
                    on_decoded(index, "mask", image)
                except BaseException:
                    image.close()
                    raise
        check_cancelled(cancel_check)
        depth_map = layer.get("depth_map")
        if depth_map is not None:
            if size[0] * size[1] > MAX_SHADING_PIXELS:
                raise ValueError("Shading depth map exceeds the renderer pixel limit")
            depth_map_pixels += size[0] * size[1]
            if depth_map_pixels > MAX_TOTAL_DEPTH_MAP_PIXELS:
                raise ValueError("Shading depth maps exceed the pixel budget")
            if type(depth_map) is not str:
                raise ValueError("Invalid shading depth map")
            depth_map_bytes += len(depth_map) * 3 // 4
            if depth_map_bytes > MAX_TOTAL_DEPTH_MAP_BASE64_BYTES:
                raise ValueError("Shading depth maps exceed the size budget")
            image = _decode_depth_map(depth_map, size)
            if on_decoded is None:
                image.close()
            else:
                try:
                    on_decoded(index, "depth_map", image)
                except BaseException:
                    image.close()
                    raise
    check_cancelled(cancel_check)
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
def materialize_shading_layers(layers, size, *, tiled=False, cancel_check=None):
    """Yield renderer-ready layers, closing temporary images/documents on exit.

    Tiled masks and depth maps still require one full Pillow PNG decode each;
    each decoded image is released as soon as its tiles have been written.
    Larger document dimensions are supported only without embedded resources.
    """
    size = _validate_size(size, tiled=tiled)
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    with ExitStack() as stack:
        decoded = {}

        def retain(index, key, image):
            if tiled:
                with closing(image):
                    decoded[index, key] = stack.enter_context(
                        TileDocument.from_image(image, cancel_check=cancel_check, cache_bytes=0)
                    )
            else:
                decoded[index, key] = stack.enter_context(closing(image))

        _validate_shading_layers(layers, size, on_decoded=retain, cancel_check=cancel_check,
                                 tiled=tiled)
        result = []
        for index, layer in enumerate(layers):
            check_cancelled(cancel_check)
            materialized = {
                **layer,
                "mask": decoded.get((index, "mask")),
                "depth_map": decoded.get((index, "depth_map")),
            }
            if layer.get("color") is not None:
                materialized["color"] = tuple(layer["color"])
            result.append(materialized)
        check_cancelled(cancel_check)
        yield result


def resize_shading_layers(layers, old_size, new_size):
    """Resize captured masks using nearest-neighbor sampling, without mutation."""
    old_size = _validate_size(old_size)
    new_size = _validate_size(new_size)
    validate_shading_layers(layers, old_size)
    if (new_size[0] * new_size[1] > MAX_SHADING_PIXELS
            and any(layer.get("depth_map") is not None for layer in layers)):
        raise ValueError("Resized depth maps exceed the shading renderer pixel limit")
    result = copy.deepcopy(layers)
    for layer in result:
        for key, decoder in (("mask", _decode_mask), ("depth_map", _decode_depth_map)):
            if layer.get(key) is not None:
                with closing(decoder(layer[key], old_size)) as image:
                    with closing(image.resize(new_size, Image.Resampling.NEAREST)) as resized:
                        with io.BytesIO() as buffer:
                            resized.save(buffer, format="PNG")
                            layer[key] = base64.b64encode(buffer.getvalue()).decode("ascii")
    validate_shading_layers(result, new_size)
    return result
