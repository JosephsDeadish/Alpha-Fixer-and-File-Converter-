"""Bounded, embedded image layers for the atlas Details workspace."""
from __future__ import annotations

import base64
import binascii
import io
import math
from pathlib import Path

from PIL import Image, ImageChops

from ..core.alpha_processor import load_image
from ..core.atlas_protection import build_locked_region_mask

MAX_LAYERS = 16
MAX_LAYER_PIXELS = 1_000_000
MAX_RENDER_PIXELS = 4_000_000
MAX_EMBEDDED_BYTES = 8 * 1024 * 1024


def _decode(layer):
    try:
        raw = base64.b64decode(layer["png"], validate=True)
        if len(raw) > MAX_EMBEDDED_BYTES:
            raise ValueError("Detail image is too large")
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != "PNG" or getattr(image, "n_frames", 1) != 1
                    or image.width < 1 or image.height < 1
                    or image.width * image.height > MAX_LAYER_PIXELS):
                raise ValueError("Invalid detail image dimensions or format")
            image.load()
            return image.convert("RGBA")
    except (KeyError, TypeError, binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded detail image") from error


def validate_layers(layers):
    if type(layers) is not list or len(layers) > MAX_LAYERS:
        raise ValueError("Invalid or oversized detail layer list")
    total = 0
    expected = {"name", "png", "visible", "opacity", "x", "y", "scale", "rotation"}
    for layer in layers:
        if type(layer) is not dict or set(layer) != expected:
            raise ValueError("Invalid detail layer fields")
        if (type(layer["name"]) is not str or not 1 <= len(layer["name"]) <= 256
                or type(layer["png"]) is not str
                or type(layer["visible"]) is not bool):
            raise ValueError("Invalid detail layer properties")
        for key, lower, upper in (("opacity", 0, 100), ("x", -32768, 32768),
                                  ("y", -32768, 32768), ("scale", 1, 400),
                                  ("rotation", -180, 180)):
            if type(layer[key]) is not int or not lower <= layer[key] <= upper:
                raise ValueError(f"Invalid detail {key}")
        total += len(layer["png"])
        if total > (MAX_EMBEDDED_BYTES * 4 // 3 + 4):
            raise ValueError("Detail images exceed the embedded size limit")
        with _decode(layer) as image:
            _transformed_size(image.size, layer)
    return layers


def _transformed_size(size, layer):
    width = max(1, round(size[0] * layer["scale"] / 100))
    height = max(1, round(size[1] * layer["scale"] / 100))
    angle = math.radians(layer["rotation"])
    # Pillow's expanded rotation rounds each side independently.
    rotated_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle))) + 2
    rotated_height = math.ceil(abs(height * math.cos(angle)) + abs(width * math.sin(angle))) + 2
    if (width * height > MAX_RENDER_PIXELS
            or rotated_width * rotated_height > MAX_RENDER_PIXELS):
        raise ValueError("Scaled or rotated detail exceeds the working limit")
    return width, height


def import_layer(path):
    with Image.open(path) as probe:
        if (probe.width < 1 or probe.height < 1
                or probe.width * probe.height > MAX_LAYER_PIXELS
                or getattr(probe, "n_frames", 1) != 1):
            raise ValueError("Detail image exceeds the size limit or has multiple frames")
    with load_image(path, pixel_limit=MAX_LAYER_PIXELS) as image:
        with io.BytesIO() as buffer:
            with image.convert("RGBA") as rgba:
                rgba.save(buffer, format="PNG")
            raw = buffer.getvalue()
    layer = {"name": Path(path).name[:256] or "Detail", "png": base64.b64encode(raw).decode("ascii"),
             "visible": True, "opacity": 100, "x": 0, "y": 0, "scale": 100, "rotation": 0}
    validate_layers([layer])
    return layer


def render_details(base, regions, layers):
    """Composite layers within unlocked shapes, without changing atlas alpha."""
    result = base.copy()
    if not any(layer["visible"] and layer["opacity"] for layer in layers):
        return result
    try:
        with build_locked_region_mask(base.size, regions) as protected:
            if regions:
                unlocked = [dict(region, locked=True) for region in regions if not region.get("locked", False)]
                allowed = build_locked_region_mask(base.size, unlocked)
            else:
                allowed = Image.new("L", base.size, 255)
            with allowed:
                allowed.paste(0, (0, 0), protected)
                with base.getchannel("A") as original_alpha:
                    with original_alpha.point(lambda a: 255 if a else 0) as opaque_shape:
                        with ImageChops.invert(opaque_shape) as transparent:
                            allowed.paste(0, (0, 0), transparent)
                    for layer in layers:
                        if not layer["visible"] or not layer["opacity"]:
                            continue
                        with _decode(layer) as image:
                            size = _transformed_size(image.size, layer)
                            with image.resize(size, Image.Resampling.LANCZOS) as scaled:
                                with scaled.rotate(-layer["rotation"], resample=Image.Resampling.BICUBIC,
                                                   expand=True) as rotated:
                                    x, y = layer["x"], layer["y"]
                                    left, top = max(x, 0), max(y, 0)
                                    right, bottom = min(x + rotated.width, base.width), min(y + rotated.height, base.height)
                                    if right <= left or bottom <= top:
                                        continue
                                    box = (left, top, right, bottom)
                                    with rotated.crop((left - x, top - y, right - x, bottom - y)) as part:
                                        with part.getchannel("A") as alpha, allowed.crop(box) as permit:
                                            with alpha.point(lambda a: a * layer["opacity"] // 100) as strength:
                                                with ImageChops.multiply(strength, permit) as mask, result.crop(box) as old:
                                                    with Image.composite(part, old, mask) as blended:
                                                        result.paste(blended, box)
                    result.putalpha(original_alpha)
        return result
    except Exception:
        result.close()
        raise
