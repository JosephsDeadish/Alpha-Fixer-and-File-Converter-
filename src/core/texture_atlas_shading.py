"""Reusable, non-destructive 2D shading primitives for atlas editing."""
from __future__ import annotations

from contextlib import ExitStack
import math

import numpy as np
from PIL import Image, ImageChops, ImageOps

MAX_SHADING_PIXELS = 16_777_216
MAX_SHADING_LAYERS = 16
_BLEND_MODES = {"normal", "multiply", "screen", "overlay", "add"}


def create_height_map(size: tuple[int, int], value: int = 0) -> Image.Image:
    """Create a bounded, editable 8-bit height map for lighting masks."""
    if (type(size) is not tuple or len(size) != 2
            or any(type(dimension) is not int or dimension < 1 for dimension in size)
            or size[0] * size[1] > MAX_SHADING_PIXELS
            or type(value) is not int or not 0 <= value <= 255):
        raise ValueError("Height map dimensions and initial value are invalid")
    return Image.new("L", size, value)


def directional_lighting_mask(
    height_map: Image.Image, *, azimuth: float, elevation: float, ambient: float = 0.0,
) -> Image.Image:
    """Return an L mask from a height map and directional light.

    Azimuth is measured in degrees from image-right toward image-down; elevation
    is measured above the image plane. The output is suitable as a soft layer mask.
    """
    if (not isinstance(height_map, Image.Image) or height_map.mode != "L"
            or height_map.width < 1 or height_map.height < 1
            or height_map.width * height_map.height > MAX_SHADING_PIXELS):
        raise ValueError("Height map must be a bounded L-mode image")
    if (type(azimuth) not in (int, float) or not math.isfinite(azimuth)
            or type(elevation) not in (int, float) or not math.isfinite(elevation)
            or not 0 <= elevation <= 90
            or type(ambient) not in (int, float) or not math.isfinite(ambient)
            or not 0 <= ambient <= 1):
        raise ValueError("Directional light parameters are invalid")

    height = np.asarray(height_map, dtype=np.float32) / 255.0
    padded = np.pad(height, ((1, 1), (1, 1)), mode="edge")
    dx = (padded[1:-1, 2:] - padded[1:-1, :-2]) * 0.5
    dy = (padded[2:, 1:-1] - padded[:-2, 1:-1]) * 0.5

    azimuth_radians = math.radians(azimuth)
    elevation_radians = math.radians(elevation)
    light_x = math.cos(elevation_radians) * math.cos(azimuth_radians)
    light_y = math.cos(elevation_radians) * math.sin(azimuth_radians)
    light_z = math.sin(elevation_radians)
    normal_length = np.sqrt(dx * dx + dy * dy + 1.0)
    illumination = np.maximum(
        0.0, (-dx * light_x - dy * light_y + light_z) / normal_length,
    )
    values = np.rint((ambient + (1.0 - ambient) * illumination) * 255).astype(np.uint8)
    return Image.fromarray(values, mode="L")


def preserve_reference_shading(material: Image.Image, reference: Image.Image) -> Image.Image:
    """Apply the existing material shading transfer without modifying either input."""
    if (not isinstance(material, Image.Image) or material.mode != "RGB"
            or not isinstance(reference, Image.Image) or reference.mode != "RGB"
            or material.size != reference.size):
        raise ValueError("Material and shading reference must be matching RGB images")
    with ImageOps.grayscale(reference) as luminance:
        with Image.merge("RGB", (luminance, luminance, luminance)) as shade:
            return ImageChops.multiply(material, shade)


def render_shading_layers(
    base: Image.Image, layers: list[dict], *, permitted_mask: Image.Image | None = None,
) -> Image.Image:
    """Render bounded highlight/shadow layers; preserve alpha and protected pixels.

    Layers contain ``kind``, ``strength``, ``visible`` and an optional L-mode
    ``mask``. Optional ``opacity`` (0–100), RGB ``color``, and ``blend_mode``
    (normal, multiply, screen, overlay, or add) provide soft, configurable
    shading. Masks and inputs remain caller-owned; the result is a new image.
    """
    if (not isinstance(base, Image.Image) or base.mode != "RGBA"
            or base.width < 1 or base.height < 1
            or base.width * base.height > MAX_SHADING_PIXELS):
        raise ValueError("Shading input must be a bounded RGBA image")
    if type(layers) is not list or len(layers) > MAX_SHADING_LAYERS:
        raise ValueError("Invalid shading layer list")
    if permitted_mask is not None and (
            not isinstance(permitted_mask, Image.Image)
            or permitted_mask.mode != "L" or permitted_mask.size != base.size):
        raise ValueError("Shading protection mask must match the atlas")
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
                type(color) not in (tuple, list) or len(color) != 3
                or any(type(channel) is not int or not 0 <= channel <= 255 for channel in color)):
            raise ValueError("Shading color must be an RGB triple")
        mask = layer.get("mask")
        if mask is not None and (
                not isinstance(mask, Image.Image)
                or mask.mode != "L" or mask.size != base.size):
            raise ValueError("Shading layer mask must match the atlas")

    result = base.copy()
    try:
        with ExitStack() as stack:
            alpha = stack.enter_context(base.getchannel("A"))
            visible_pixels = stack.enter_context(alpha.point(lambda value: 255 if value else 0))
            allowed = visible_pixels
            if permitted_mask is not None:
                allowed = stack.enter_context(ImageChops.multiply(allowed, permitted_mask))
            for layer in layers:
                if not layer["visible"] or not layer["strength"]:
                    continue
                with ExitStack() as layer_stack:
                    rgb = layer_stack.enter_context(result.convert("RGB"))
                    color = layer.get("color")
                    if color is None:
                        color = (255, 255, 255) if layer["kind"] == "highlight" else (0, 0, 0)
                    solid = layer_stack.enter_context(Image.new("RGB", base.size, color))
                    blend_mode = layer.get("blend_mode", "normal")
                    if blend_mode == "normal":
                        blended = solid
                    elif blend_mode == "multiply":
                        blended = layer_stack.enter_context(ImageChops.multiply(rgb, solid))
                    elif blend_mode == "screen":
                        blended = layer_stack.enter_context(ImageChops.screen(rgb, solid))
                    elif blend_mode == "add":
                        blended = layer_stack.enter_context(ImageChops.add(rgb, solid))
                    else:
                        base_values = np.asarray(rgb, dtype=np.float32)
                        color_values = np.asarray(solid, dtype=np.float32)
                        low = 2 * base_values * color_values / 255
                        high = 255 - 2 * (255 - base_values) * (255 - color_values) / 255
                        values = np.where(base_values <= 127.5, low, high)
                        blended = layer_stack.enter_context(
                            Image.fromarray(np.clip(np.rint(values), 0, 255).astype(np.uint8), "RGB")
                        )
                    adjusted = layer_stack.enter_context(
                        Image.blend(rgb, blended, layer["strength"] / 100)
                    )
                    mask = allowed
                    if layer.get("mask") is not None:
                        mask = layer_stack.enter_context(
                            ImageChops.multiply(mask, layer["mask"])
                        )
                    opacity = layer.get("opacity", 100)
                    if opacity != 100:
                        mask = layer_stack.enter_context(
                            mask.point(lambda value: (value * opacity + 50) // 100)
                        )
                    composite = layer_stack.enter_context(Image.composite(adjusted, rgb, mask))
                    result.paste(composite, (0, 0), mask=None)
            result.putalpha(alpha)
        return result
    except Exception:
        result.close()
        raise
