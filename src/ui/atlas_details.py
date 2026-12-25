"""Bounded, embedded image layers for the atlas Details workspace."""
from __future__ import annotations

import base64
import binascii
from contextlib import ExitStack
import io
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageOps

from ..core.alpha_processor import load_image
from ..core.atlas_protection import build_locked_region_mask

MAX_LAYERS = 16
MAX_LAYER_PIXELS = 1_000_000
MAX_RENDER_PIXELS = 4_000_000
MAX_EMBEDDED_BYTES = 8 * 1024 * 1024
BLEND_MODES = {"normal", "multiply", "screen", "add"}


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


def _decode_mask(layer, size):
    encoded = layer["mask_png"]
    if not encoded:
        return Image.new("L", size, 255)
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_EMBEDDED_BYTES:
            raise ValueError("Detail mask is too large")
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != "PNG" or getattr(image, "n_frames", 1) != 1
                    or image.size != size):
                raise ValueError("Invalid detail mask dimensions or format")
            image.load()
            return image.convert("L")
    except (TypeError, binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded detail mask") from error


def validate_layers(layers):
    if type(layers) is not list or len(layers) > MAX_LAYERS:
        raise ValueError("Invalid or oversized detail layer list")
    total = 0
    legacy = {"name", "png", "visible", "opacity", "x", "y", "scale", "rotation"}
    expected = legacy | {"mask_png", "blend_mode"}
    for layer in layers:
        if type(layer) is not dict or set(layer) not in (legacy, expected):
            raise ValueError("Invalid detail layer fields")
        layer.setdefault("mask_png", "")
        layer.setdefault("blend_mode", "normal")
        if (type(layer["name"]) is not str or not 1 <= len(layer["name"]) <= 256
                or type(layer["png"]) is not str or type(layer["mask_png"]) is not str
                or type(layer["blend_mode"]) is not str or layer["blend_mode"] not in BLEND_MODES
                or type(layer["visible"]) is not bool):
            raise ValueError("Invalid detail layer properties")
        for key, lower, upper in (("opacity", 0, 100), ("x", -32768, 32768),
                                  ("y", -32768, 32768), ("scale", 1, 400),
                                  ("rotation", -180, 180)):
            if type(layer[key]) is not int or not lower <= layer[key] <= upper:
                raise ValueError(f"Invalid detail {key}")
        total += len(layer["png"]) + len(layer["mask_png"])
        if total > (MAX_EMBEDDED_BYTES * 4 // 3 + 4):
            raise ValueError("Detail images exceed the embedded size limit")
        with _decode(layer) as image:
            _transformed_size(image.size, layer)
            with _decode_mask(layer, image.size):
                pass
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
             "mask_png": "", "blend_mode": "normal", "visible": True, "opacity": 100,
             "x": 0, "y": 0, "scale": 100, "rotation": 0}
    validate_layers([layer])
    return layer


def import_layer_mask(path, layer):
    with _decode(layer) as detail:
        size = detail.size
    with Image.open(path) as image:
        if (image.width < 1 or image.height < 1 or image.width * image.height > MAX_LAYER_PIXELS
                or getattr(image, "n_frames", 1) != 1):
            raise ValueError("Detail mask exceeds the size limit or has multiple frames")
        with ImageOps.grayscale(image) as mask:
            with mask.resize(size, Image.Resampling.LANCZOS) as normalized:
                with io.BytesIO() as buffer:
                    normalized.save(buffer, format="PNG")
                    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return encoded


def mirror_layer(layer, canvas_width):
    mirrored = dict(layer)
    with _decode(layer) as image:
        source_size = image.size
        with ImageOps.mirror(image) as flipped:
            with io.BytesIO() as buffer:
                flipped.save(buffer, format="PNG")
                mirrored["png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    if layer["mask_png"]:
        with _decode_mask(layer, source_size) as mask:
            with ImageOps.mirror(mask) as flipped_mask:
                with io.BytesIO() as buffer:
                    flipped_mask.save(buffer, format="PNG")
                    mirrored["mask_png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    width, height = _transformed_size(source_size, layer)
    angle = math.radians(layer["rotation"])
    rotated_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle)))
    mirrored["x"] = canvas_width - layer["x"] - rotated_width
    mirrored["rotation"] = -layer["rotation"]
    mirrored["name"] = layer["name"][:248] + " (mirror)"
    return mirrored


def _composite_detail(result, allowed, layer, image, rotated, box, x, y):
    with ExitStack() as stack:
        left, top, right, bottom = box
        crop_box = (left - x, top - y, right - x, bottom - y)
        part = stack.enter_context(rotated.crop(crop_box))
        alpha = stack.enter_context(part.getchannel("A"))
        mask_image = stack.enter_context(_decode_mask(layer, image.size))
        mask_size = _transformed_size(mask_image.size, layer)
        mask_scaled = stack.enter_context(mask_image.resize(mask_size, Image.Resampling.LANCZOS))
        mask_rotated = stack.enter_context(mask_scaled.rotate(
            -layer["rotation"], resample=Image.Resampling.BICUBIC, expand=True
        ))
        detail_mask = stack.enter_context(mask_rotated.crop(crop_box))
        strength = stack.enter_context(alpha.point(lambda a: a * layer["opacity"] // 100))
        strength = stack.enter_context(ImageChops.multiply(strength, detail_mask))
        permit = stack.enter_context(allowed.crop(box))
        strength = stack.enter_context(ImageChops.multiply(strength, permit))
        old_rgba = stack.enter_context(result.crop(box))
        old = stack.enter_context(old_rgba.convert("RGB"))
        source = stack.enter_context(part.convert("RGB"))
        if layer["blend_mode"] == "multiply":
            blended = stack.enter_context(ImageChops.multiply(old, source))
        elif layer["blend_mode"] == "screen":
            blended = stack.enter_context(ImageChops.screen(old, source))
        elif layer["blend_mode"] == "add":
            blended = stack.enter_context(ImageChops.add(old, source))
        else:
            blended = source
        composite = stack.enter_context(Image.composite(blended, old, strength))
        result.paste(composite, box)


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
                                    _composite_detail(result, allowed, layer, image, rotated, box, x, y)
                    result.putalpha(original_alpha)
        return result
    except Exception:
        result.close()
        raise
