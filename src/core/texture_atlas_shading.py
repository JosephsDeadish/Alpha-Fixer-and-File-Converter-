"""Reusable, non-destructive 2D shading primitives for atlas editing."""
from __future__ import annotations

from contextlib import ExitStack
import copy
import math

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps

MAX_SHADING_PIXELS = 16_777_216
MAX_SHADING_LAYERS = 16
_BLEND_MODES = {"normal", "multiply", "screen", "overlay", "add"}
_SHADING_PROFILES = {
    "character_soft_volume": (
        {
            "kind": "highlight", "strength": 24, "visible": True,
            "color": (255, 224, 190), "blend_mode": "screen",
        },
        {
            "kind": "shadow", "strength": 18, "visible": True,
            "color": (105, 76, 66), "blend_mode": "multiply",
        },
    ),
    "woodland_canopy": (
        {
            "kind": "highlight", "strength": 20, "visible": True,
            "color": (205, 220, 145), "blend_mode": "screen",
        },
        {
            "kind": "shadow", "strength": 22, "visible": True,
            "color": (45, 76, 50), "blend_mode": "multiply",
        },
    ),
}


def create_shading_profile(name: str) -> list[dict]:
    """Return editable renderer layers for a named starting preset.

    ``character_soft_volume`` adds restrained warm screen highlights and
    multiply shadows; ``woodland_canopy`` adds muted green highlights and
    shadows. These are global color-layer starting points, not anatomical or
    environmental detection. Every call returns independent layer dictionaries
    that callers can tune or add masks to before rendering.
    """
    if type(name) is not str or name not in _SHADING_PROFILES:
        raise ValueError("Unknown shading profile")
    return copy.deepcopy(list(_SHADING_PROFILES[name]))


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

    azimuth_radians = math.radians(azimuth)
    elevation_radians = math.radians(elevation)
    light_x = math.cos(elevation_radians) * math.cos(azimuth_radians)
    light_y = math.cos(elevation_radians) * math.sin(azimuth_radians)
    light_z = math.sin(elevation_radians)
    result = Image.new("L", height_map.size)
    try:
        tile_width = tile_height = 512
        for y0 in range(0, height_map.height, tile_height):
            y1 = min(y0 + tile_height, height_map.height)
            ylo, yhi = max(0, y0 - 1), min(height_map.height, y1 + 1)
            for x0 in range(0, height_map.width, tile_width):
                x1 = min(x0 + tile_width, height_map.width)
                xlo, xhi = max(0, x0 - 1), min(height_map.width, x1 + 1)
                with height_map.crop((xlo, ylo, xhi, yhi)) as crop:
                    patch = np.asarray(crop, dtype=np.float32) / 255.0
                padded = np.pad(
                    patch,
                    ((int(y0 == 0), int(y1 == height_map.height)),
                     (int(x0 == 0), int(x1 == height_map.width))),
                    mode="edge",
                )
                dx = (padded[1:-1, 2:] - padded[1:-1, :-2]) * 0.5
                dy = (padded[2:, 1:-1] - padded[:-2, 1:-1]) * 0.5
                normal_length = np.sqrt(dx * dx + dy * dy + 1.0)
                illumination = np.maximum(
                    0.0, (-dx * light_x - dy * light_y + light_z) / normal_length,
                )
                values = np.rint((ambient + (1.0 - ambient) * illumination) * 255).astype(
                    np.uint8
                )
                with Image.fromarray(values, mode="L") as tile:
                    result.paste(tile, (x0, y0))
        return result
    except Exception:
        result.close()
        raise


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
    shading. A matching grayscale ``depth_map`` gates highlights or shadows
    through its directional illumination; ``softness`` feathers the final mask
    in pixels. Masks and inputs remain caller-owned; the result is a new image.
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
                type(color) not in (tuple, list) or len(color) != 3
                or any(type(channel) is not int or not 0 <= channel <= 255 for channel in color)):
            raise ValueError("Shading color must be an RGB triple")
        mask = layer.get("mask")
        if mask is not None and (
                not isinstance(mask, Image.Image)
                or mask.mode != "L" or mask.size != base.size):
            raise ValueError("Shading layer mask must match the atlas")
        depth_map = layer.get("depth_map")
        if depth_map is not None and (
                not isinstance(depth_map, Image.Image)
                or depth_map.mode != "L" or depth_map.size != base.size):
            raise ValueError("Shading depth map must match the atlas")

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
                    else:
                        color = tuple(color)
                    solid = layer_stack.enter_context(Image.new("RGB", base.size, color))
                    blend_mode = layer.get("blend_mode", "normal")
                    if blend_mode == "normal":
                        blended = solid
                    elif blend_mode == "multiply":
                        blended = layer_stack.enter_context(ImageChops.multiply(rgb, solid))
                    elif blend_mode == "screen":
                        blended = layer_stack.enter_context(ImageChops.screen(rgb, solid))
                    elif blend_mode == "overlay":
                        blended = layer_stack.enter_context(ImageChops.overlay(rgb, solid))
                    elif blend_mode == "add":
                        blended = layer_stack.enter_context(ImageChops.add(rgb, solid))
                    adjusted = layer_stack.enter_context(
                        Image.blend(rgb, blended, layer["strength"] / 100)
                    )
                    mask = allowed
                    if layer.get("mask") is not None:
                        mask = layer_stack.enter_context(
                            ImageChops.multiply(mask, layer["mask"])
                        )
                    if layer.get("depth_map") is not None:
                        illumination = layer_stack.enter_context(
                            directional_lighting_mask(
                                layer["depth_map"],
                                azimuth=layer.get("azimuth", 315),
                                elevation=layer.get("elevation", 45),
                                ambient=layer.get("ambient", 20) / 100,
                            )
                        )
                        if layer["kind"] == "shadow":
                            illumination = layer_stack.enter_context(
                                ImageOps.invert(illumination)
                            )
                        mask = layer_stack.enter_context(
                            ImageChops.multiply(mask, illumination)
                        )
                    softness = layer.get("softness", 0)
                    if softness:
                        softened = layer_stack.enter_context(
                            mask.filter(ImageFilter.GaussianBlur(radius=softness))
                        )
                        mask = layer_stack.enter_context(
                            ImageChops.multiply(allowed, softened)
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
