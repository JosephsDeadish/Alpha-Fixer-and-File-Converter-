"""Reusable, non-destructive 2D shading primitives for atlas editing."""
from __future__ import annotations

from contextlib import ExitStack
import copy
import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .atlas_processing import check_cancelled, iter_tiles
from .atlas_document import TileDocument, MAX_DOCUMENT_PIXELS
from .texture_atlas_brushes import MAX_BRUSH_SIZE, MAX_BRUSH_WORK_PIXELS, _validate_points

MAX_SHADING_PIXELS = 16_777_216
MAX_SHADING_LAYERS = 16
_TILE_SIZE = 512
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
    "fabric_folds": (
        {"kind": "highlight", "strength": 20, "visible": True,
         "color": (240, 230, 215), "blend_mode": "screen"},
        {"kind": "shadow", "strength": 20, "visible": True,
         "color": (100, 92, 92), "blend_mode": "multiply"},
    ),
    "stone_masonry": (
        {"kind": "highlight", "strength": 18, "visible": True,
         "color": (220, 214, 200), "blend_mode": "screen"},
        {"kind": "shadow", "strength": 26, "visible": True,
         "color": (75, 70, 65), "blend_mode": "multiply"},
    ),
    "wood_furniture": (
        {"kind": "highlight", "strength": 18, "visible": True,
         "color": (245, 212, 165), "blend_mode": "screen"},
        {"kind": "shadow", "strength": 22, "visible": True,
         "color": (90, 60, 40), "blend_mode": "multiply"},
    ),
    "metal_armor": (
        {"kind": "highlight", "strength": 32, "visible": True,
         "color": (235, 240, 245), "blend_mode": "screen"},
        {"kind": "shadow", "strength": 26, "visible": True,
         "color": (65, 75, 85), "blend_mode": "multiply"},
    ),
    "terrain": (
        {"kind": "highlight", "strength": 16, "visible": True,
         "color": (225, 215, 180), "blend_mode": "screen"},
        {"kind": "shadow", "strength": 22, "visible": True,
         "color": (80, 78, 60), "blend_mode": "multiply"},
    ),
}


def _progress_start(size, cancel_check, progress_callback):
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    if progress_callback is not None and not callable(progress_callback):
        raise ValueError("progress_callback must be callable")
    total = math.ceil(size[0] / _TILE_SIZE) * math.ceil(size[1] / _TILE_SIZE)
    _progress_update(0, total, cancel_check, progress_callback)
    return total


def _progress_update(completed, total, cancel_check, progress_callback):
    check_cancelled(cancel_check)
    if progress_callback is not None:
        progress_callback(completed, total)
    check_cancelled(cancel_check)


def _height_gradients(height_map, box, expanded):
    x0, y0, x1, y1 = box
    with height_map.crop(expanded) as crop:
        patch = np.asarray(crop, dtype=np.float32) / 255.0
    padded = np.pad(
        patch,
        ((int(y0 == 0), int(y1 == height_map.height)),
         (int(x0 == 0), int(x1 == height_map.width))),
        mode="edge",
    )
    return ((padded[1:-1, 2:] - padded[1:-1, :-2]) * 0.5,
            (padded[2:, 1:-1] - padded[:-2, 1:-1]) * 0.5)


def create_shading_profile(name: str) -> list[dict]:
    """Return editable renderer layers for a named starting preset.

    Profiles are global color-layer starting points, not anatomical or
    material detection. Every call returns independent editable dictionaries.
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


def paint_height_map(
    height_map: Image.Image, points, *, mode: str, size: int = 24,
    strength: int = 32, target: int = 128, permitted_mask: Image.Image | None = None,
) -> Image.Image:
    """Return one bounded grayscale stroke without changing its input.

    Gradient interpolates from zero to ``target`` along the stroke endpoints.
    A permitted mask supplies fractional coverage; black pixels remain unchanged.
    """
    if (not isinstance(height_map, (Image.Image, TileDocument)) or height_map.mode != "L"
            or min(height_map.size) < 1
            or height_map.width * height_map.height > (
                MAX_DOCUMENT_PIXELS if isinstance(height_map, TileDocument) else MAX_SHADING_PIXELS)):
        raise ValueError("Height map must be a bounded L-mode image")
    if (mode not in ("raise", "lower", "flatten", "smooth", "gradient")
            or type(size) is not int or not 1 <= size <= MAX_BRUSH_SIZE
            or type(strength) is not int or not 0 <= strength <= 255
            or type(target) is not int or not 0 <= target <= 255):
        raise ValueError("Invalid depth brush settings")
    if permitted_mask is not None and (
            not isinstance(permitted_mask, (Image.Image, TileDocument)) or permitted_mask.mode != "L"
            or permitted_mask.size != height_map.size):
        raise ValueError("Depth protection mask must match the height map")
    points = _validate_points(points, height_map.size)
    if mode == "gradient" and len(points) < 2:
        raise ValueError("A gradient needs two distinct endpoints")
    if mode == "gradient" and points[0] == points[-1]:
        raise ValueError("A gradient needs two distinct endpoints")
    estimated_work = len(points) * (size + 1) ** 2 + sum(
        math.hypot(end[0] - start[0], end[1] - start[1]) * size
        for start, end in zip(points, points[1:])
    )
    if estimated_work > MAX_BRUSH_WORK_PIXELS:
        raise ValueError("Depth stroke exceeds the bounded pixel-work limit")
    radius = size / 2
    smooth_radius = max(1, math.ceil(size / 6)) if mode == "smooth" else 0
    halo = 3 * smooth_radius
    left = max(0, math.floor(min(x for x, _ in points) - radius))
    top = max(0, math.floor(min(y for _, y in points) - radius))
    right = min(height_map.width, math.ceil(max(x for x, _ in points) + radius + 1))
    bottom = min(height_map.height, math.ceil(max(y for _, y in points) + radius + 1))
    result = height_map.copy()
    if left >= right or top >= bottom or strength == 0:
        return result
    try:
        with ExitStack() as stack:
            box = (left, top, right, bottom)
            mask = stack.enter_context(Image.new("L", (right - left, bottom - top), 0))
            draw = ImageDraw.Draw(mask)
            local = [(round(x - left), round(y - top)) for x, y in points]
            if len(local) > 1:
                draw.line(local, fill=255, width=size, joint="curve")
            for x, y in local:
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
            if permitted_mask is not None:
                allowed = stack.enter_context(permitted_mask.crop(box))
                mask = stack.enter_context(ImageChops.multiply(mask, allowed))
            if not mask.getbbox():
                return result
            original = stack.enter_context(height_map.crop(box))
            if mode in ("raise", "lower"):
                offset = stack.enter_context(Image.new("L", original.size, strength))
                changed = stack.enter_context(
                    ImageChops.add(original, offset) if mode == "raise"
                    else ImageChops.subtract(original, offset)
                )
            elif mode == "smooth":
                expanded = (
                    max(0, left - halo), max(0, top - halo),
                    min(height_map.width, right + halo),
                    min(height_map.height, bottom + halo),
                )
                source = stack.enter_context(height_map.crop(expanded))
                blurred = stack.enter_context(
                    source.filter(ImageFilter.GaussianBlur(radius=smooth_radius))
                )
                changed = stack.enter_context(blurred.crop((
                    left - expanded[0], top - expanded[1],
                    right - expanded[0], bottom - expanded[1],
                )))
            elif mode == "gradient":
                x0, y0 = points[0]
                dx, dy = points[-1][0] - x0, points[-1][1] - y0
                projection = (
                    (np.arange(left, right, dtype=np.float32)[None, :] - x0) * dx
                    + (np.arange(top, bottom, dtype=np.float32)[:, None] - y0) * dy
                ) / (dx * dx + dy * dy)
                changed = stack.enter_context(Image.fromarray(
                    np.rint(np.clip(projection, 0, 1) * target).astype(np.uint8)
                ))
            else:
                changed = stack.enter_context(Image.new("L", original.size, target))
            if mode in ("flatten", "smooth", "gradient") and strength != 255:
                mask = stack.enter_context(mask.point(lambda value: (value * strength + 127) // 255))
            merged = stack.enter_context(Image.composite(changed, original, mask))
            result.paste(merged, (left, top))
        return result
    except Exception:
        result.close()
        raise


def directional_lighting_mask(
    height_map: Image.Image, *, azimuth: float, elevation: float, ambient: float = 0.0,
    cancel_check=None, progress_callback=None,
) -> Image.Image:
    """Return an L mask from a height map and directional light.

    Azimuth is measured in degrees from image-right toward image-down; elevation
    is measured above the image plane. The output is suitable as a soft layer mask.
    Optional callbacks cancel or report completed/total tiles.
    """
    if (not isinstance(height_map, (Image.Image, TileDocument)) or height_map.mode != "L"
            or height_map.width < 1 or height_map.height < 1
            or height_map.width * height_map.height > (
                MAX_DOCUMENT_PIXELS if isinstance(height_map, TileDocument) else MAX_SHADING_PIXELS)):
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
    total = _progress_start(height_map.size, cancel_check, progress_callback)
    result = (TileDocument(height_map.size, "L") if isinstance(height_map, TileDocument)
              else Image.new("L", height_map.size))
    try:
        tiles = iter_tiles((0, 0, *height_map.size), tile_size=_TILE_SIZE, halo=1,
                           cancel_check=cancel_check)
        for index, (box, expanded) in enumerate(tiles, 1):
            dx, dy = _height_gradients(height_map, box, expanded)
            normal_length = np.sqrt(dx * dx + dy * dy + 1.0)
            illumination = np.maximum(
                0.0, (-dx * light_x - dy * light_y + light_z) / normal_length,
            )
            values = np.rint((ambient + (1.0 - ambient) * illumination) * 255).astype(
                np.uint8
            )
            with Image.fromarray(values, mode="L") as tile:
                result.paste(tile, box[:2])
            _progress_update(index, total, cancel_check, progress_callback)
        return result
    except Exception:
        result.close()
        raise


def height_to_normal_map(
    height_map: Image.Image, alpha: Image.Image, *, cancel_check=None, progress_callback=None,
) -> Image.Image:
    """Create an RGBA normal map: red +X, green +image-down Y, blue +Z.

    Central differences use the same height scale and edge extension as
    directional lighting. The provided alpha is copied exactly. Optional
    callbacks cancel or report completed/total tiles.
    """
    if (not isinstance(height_map, (Image.Image, TileDocument)) or height_map.mode != "L"
            or min(height_map.size) < 1
            or height_map.width * height_map.height > (
                MAX_DOCUMENT_PIXELS if isinstance(height_map, TileDocument) else MAX_SHADING_PIXELS)
            or not isinstance(alpha, (Image.Image, TileDocument)) or alpha.mode != "L"
            or alpha.size != height_map.size):
        raise ValueError("Normal map requires matching bounded grayscale height and alpha")
    total = _progress_start(height_map.size, cancel_check, progress_callback)
    result = (TileDocument(height_map.size) if isinstance(height_map, TileDocument)
              else Image.new("RGBA", height_map.size))
    try:
        tiles = iter_tiles((0, 0, *height_map.size), tile_size=_TILE_SIZE, halo=1,
                           cancel_check=cancel_check)
        for index, (box, expanded) in enumerate(tiles, 1):
            x0, y0, x1, y1 = box
            dx, dy = _height_gradients(height_map, box, expanded)
            length = np.sqrt(dx * dx + dy * dy + 1.0)
            channels = np.empty((y1 - y0, x1 - x0, 4), dtype=np.uint8)
            channels[:, :, 0] = np.rint((-dx / length * 0.5 + 0.5) * 255).astype(np.uint8)
            channels[:, :, 1] = np.rint((-dy / length * 0.5 + 0.5) * 255).astype(np.uint8)
            channels[:, :, 2] = np.rint((1 / length * 0.5 + 0.5) * 255).astype(np.uint8)
            with alpha.crop(box) as opacity:
                channels[:, :, 3] = np.asarray(opacity)
            with Image.fromarray(channels) as tile:
                result.paste(tile, box[:2])
            _progress_update(index, total, cancel_check, progress_callback)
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


def neutralize_texture_shading(
    image: Image.Image, *, strength: int = 100, radius: int = 12,
    mask: Image.Image | None = None, cancel_check=None,
) -> Image.Image:
    """Reduce broad baked-in lighting while retaining local texture and alpha.

    A blurred, alpha-weighted luminance field estimates broad illumination.
    Pixel color is scaled toward the median visible illumination, with bounded
    gain to avoid amplifying near-black areas without limit. A grayscale mask
    localizes the adjustment; inputs and alpha are preserved. Cancellation is
    cooperative between tiles and blur operations, not during a Pillow blur.
    """
    if (not isinstance(image, Image.Image) or image.mode not in ("RGB", "RGBA")
            or image.width < 1 or image.height < 1
            or image.width * image.height > MAX_SHADING_PIXELS):
        raise ValueError("Shading-neutralization input must be a bounded RGB or RGBA image")
    if (type(strength) is not int or not 0 <= strength <= 100
            or type(radius) is not int or not 1 <= radius <= 64):
        raise ValueError("Shading-neutralization strength or radius is invalid")
    if mask is not None and (
            not isinstance(mask, Image.Image) or mask.mode != "L" or mask.size != image.size):
        raise ValueError("Shading-neutralization mask must match the image")
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    check_cancelled(cancel_check)
    result = image.copy()
    if strength == 0:
        return result
    try:
        with ExitStack() as stack:
            if image.mode == "RGBA":
                alpha = stack.enter_context(image.getchannel("A"))
            else:
                alpha = stack.enter_context(Image.new("L", image.size, 255))
            weighted_image = stack.enter_context(Image.new("L", image.size))
            for box, _ in iter_tiles(
                    (0, 0, *image.size), tile_size=_TILE_SIZE, cancel_check=cancel_check):
                with image.crop(box) as band, band.convert("RGB") as rgb, \
                        ImageOps.grayscale(rgb) as luminance, alpha.crop(box) as local_alpha:
                    weighted = np.rint(
                        np.asarray(luminance, dtype=np.float32)
                        * (np.asarray(local_alpha, dtype=np.float32) / 255)
                    ).astype(np.uint8)
                    with Image.fromarray(weighted, "L") as local_weighted:
                        weighted_image.paste(local_weighted, box[:2])
            blurred_weighted = stack.enter_context(
                weighted_image.filter(ImageFilter.GaussianBlur(radius=radius))
            )
            check_cancelled(cancel_check)
            blurred_alpha = stack.enter_context(
                alpha.filter(ImageFilter.GaussianBlur(radius=radius))
            )
            check_cancelled(cancel_check)
            # Each field value depends only on these two 8-bit blurred samples.
            histogram = np.zeros(256 * 256, dtype=np.int64)
            for box, _ in iter_tiles(
                    (0, 0, *image.size), tile_size=_TILE_SIZE, cancel_check=cancel_check):
                with blurred_weighted.crop(box) as weighted, blurred_alpha.crop(box) as blurred, \
                        alpha.crop(box) as local_alpha:
                    visible = np.asarray(local_alpha) > 0
                    keys = (np.asarray(weighted, dtype=np.uint16) * 256
                            + np.asarray(blurred, dtype=np.uint16))
                    histogram += np.bincount(keys[visible], minlength=256 * 256)
            count = int(histogram.sum())
            if not count:
                return result
            keys = np.flatnonzero(histogram)
            values = (keys // 256).astype(np.float32)
            coverage = (keys % 256).astype(np.float32) / 255
            np.divide(values, coverage, out=values, where=coverage > 1e-4)
            order = np.argsort(values)
            cumulative = np.cumsum(histogram[keys[order]])
            median_indices = np.searchsorted(cumulative, [(count - 1) // 2, count // 2], side="right")
            target = float(np.median(values[order[median_indices]]))
            for box, _ in iter_tiles(
                    (0, 0, *image.size), tile_size=_TILE_SIZE, cancel_check=cancel_check):
                with ExitStack() as band_stack:
                    band = band_stack.enter_context(image.crop(box))
                    rgb = band_stack.enter_context(band.convert("RGB"))
                    local_alpha = band_stack.enter_context(alpha.crop(box))
                    weighted = band_stack.enter_context(blurred_weighted.crop(box))
                    blurred = band_stack.enter_context(blurred_alpha.crop(box))
                    field = np.asarray(weighted, dtype=np.float32)
                    coverage = np.asarray(blurred, dtype=np.float32) / 255
                    np.divide(field, coverage, out=field, where=coverage > 1e-4)
                    visible = np.asarray(local_alpha) > 0
                    gain = np.ones_like(field, dtype=np.float32)
                    np.divide(target, field, out=gain, where=field > 1)
                    np.clip(gain, 0.5, 2.0, out=gain)
                    gain = 1 + (gain - 1) * (strength / 100)
                    gain[~visible] = 1
                    source = np.asarray(rgb, dtype=np.float32)
                    corrected = np.clip(source * gain[:, :, None], 0, 255)
                    if mask is not None:
                        local_mask = band_stack.enter_context(mask.crop(box))
                        coverage = np.asarray(local_mask, dtype=np.float32)[:, :, None] / 255
                        corrected = source * (1 - coverage) + corrected * coverage
                    normalized = np.rint(corrected).astype(np.uint8)
                    normalized_rgb = band_stack.enter_context(Image.fromarray(normalized, "RGB"))
                    if image.mode == "RGBA":
                        normalized_rgba = band_stack.enter_context(normalized_rgb.convert("RGBA"))
                        normalized_rgba.putalpha(local_alpha)
                        result.paste(normalized_rgba, box[:2])
                    else:
                        result.paste(normalized_rgb, box[:2])
        return result
    except Exception:
        result.close()
        raise


def render_shading_layers(
    base: Image.Image, layers: list[dict], *, permitted_mask: Image.Image | None = None,
    cancel_check=None, progress_callback=None,
) -> Image.Image:
    """Render bounded highlight/shadow layers; preserve alpha and protected pixels.

    Layers contain ``kind``, ``strength``, ``visible`` and an optional L-mode
    ``mask``. Optional ``opacity`` (0–100), RGB ``color``, and ``blend_mode``
    (normal, multiply, screen, overlay, or add) provide soft, configurable
    shading. A matching grayscale ``depth_map`` gates highlights or shadows
    through its directional illumination; ``softness`` feathers the final mask
    in pixels. Masks and inputs remain caller-owned; the result is a new image.
    Optional callbacks cooperatively cancel and report completed/total tiles;
    cancellation raises ``AtlasProcessingCancelled`` without returning a partial image.
    """
    if (not isinstance(base, (Image.Image, TileDocument)) or base.mode != "RGBA"
            or base.width < 1 or base.height < 1
            or base.width * base.height > (
                MAX_DOCUMENT_PIXELS if isinstance(base, TileDocument) else MAX_SHADING_PIXELS)):
        raise ValueError("Shading input must be a bounded RGBA image")
    if type(layers) is not list or len(layers) > MAX_SHADING_LAYERS:
        raise ValueError("Invalid shading layer list")
    if permitted_mask is not None and (
            not isinstance(permitted_mask, (Image.Image, TileDocument))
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
                not isinstance(mask, (Image.Image, TileDocument))
                or mask.mode != "L" or mask.size != base.size):
            raise ValueError("Shading layer mask must match the atlas")
        depth_map = layer.get("depth_map")
        if depth_map is not None and (
                not isinstance(depth_map, (Image.Image, TileDocument))
                or depth_map.mode != "L" or depth_map.size != base.size):
            raise ValueError("Shading depth map must match the atlas")

    total = _progress_start(base.size, cancel_check, progress_callback)
    active = [layer for layer in layers if layer["visible"] and layer["strength"]]
    halo = max((3 * (layer.get("softness", 0) + 1)
                for layer in active if layer.get("softness", 0)), default=0)
    result = (base.copy(cancel_check=cancel_check) if isinstance(base, TileDocument)
              else base.copy())
    try:
        tiles = iter_tiles((0, 0, *base.size), tile_size=_TILE_SIZE, halo=halo,
                           cancel_check=cancel_check)
        for index, (box, expanded) in enumerate(tiles, 1):
            with ExitStack() as stack:
                expanded_base = stack.enter_context(base.crop(expanded))
                alpha = stack.enter_context(expanded_base.getchannel("A"))
                allowed = stack.enter_context(alpha.point(lambda value: 255 if value else 0))
                if permitted_mask is not None:
                    permitted = stack.enter_context(permitted_mask.crop(expanded))
                    allowed = stack.enter_context(ImageChops.multiply(allowed, permitted))
                local_box = (box[0] - expanded[0], box[1] - expanded[1],
                             box[2] - expanded[0], box[3] - expanded[1])
                core = stack.enter_context(expanded_base.crop(local_box))
                core_alpha = stack.enter_context(core.getchannel("A"))
                rgb = stack.enter_context(core.convert("RGB"))
                for layer in active:
                    check_cancelled(cancel_check)
                    with ExitStack() as layer_stack:
                        color = layer.get("color")
                        if color is None:
                            color = (255, 255, 255) if layer["kind"] == "highlight" else (0, 0, 0)
                        else:
                            color = tuple(color)
                        solid = layer_stack.enter_context(Image.new("RGB", core.size, color))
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
                            layer_mask = layer_stack.enter_context(layer["mask"].crop(expanded))
                            mask = layer_stack.enter_context(ImageChops.multiply(mask, layer_mask))
                        if layer.get("depth_map") is not None:
                            depth_box = (max(0, expanded[0] - 1), max(0, expanded[1] - 1),
                                         min(base.width, expanded[2] + 1),
                                         min(base.height, expanded[3] + 1))
                            depth = layer_stack.enter_context(layer["depth_map"].crop(depth_box))
                            full_light = layer_stack.enter_context(directional_lighting_mask(
                                depth, azimuth=layer.get("azimuth", 315),
                                elevation=layer.get("elevation", 45),
                                ambient=layer.get("ambient", 20) / 100,
                                cancel_check=cancel_check,
                            ))
                            light_box = (expanded[0] - depth_box[0], expanded[1] - depth_box[1],
                                         expanded[2] - depth_box[0], expanded[3] - depth_box[1])
                            illumination = layer_stack.enter_context(full_light.crop(light_box))
                            if layer["kind"] == "shadow":
                                illumination = layer_stack.enter_context(ImageOps.invert(illumination))
                            mask = layer_stack.enter_context(ImageChops.multiply(mask, illumination))
                        softness = layer.get("softness", 0)
                        if softness:
                            softened = layer_stack.enter_context(
                                mask.filter(ImageFilter.GaussianBlur(radius=softness))
                            )
                            mask = layer_stack.enter_context(ImageChops.multiply(allowed, softened))
                        opacity = layer.get("opacity", 100)
                        if opacity != 100:
                            mask = layer_stack.enter_context(
                                mask.point(lambda value: (value * opacity + 50) // 100)
                            )
                        core_mask = layer_stack.enter_context(mask.crop(local_box))
                        composite = stack.enter_context(Image.composite(adjusted, rgb, core_mask))
                        rgb = composite
                rgb.putalpha(core_alpha)
                result.paste(rgb, box[:2])
            _progress_update(index, total, cancel_check, progress_callback)
        return result
    except Exception:
        result.close()
        raise
