"""Bounded, alpha-preserving pixel brushes for atlas texture cleanup."""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageFilter

MAX_BRUSH_POINTS = 4096
MAX_BRUSH_DABS = 65536
MAX_BRUSH_WORK_PIXELS = 64_000_000
MAX_BRUSH_SIZE = 512
_BRUSH_MODES = {"clone", "heal", "seam", "stamp"}
_ADAPTIVE_KEYS = {
    "color", "brightness", "shading", "contrast", "grain",
}


def _finite(value):
    try:
        return math.isfinite(value)
    except (TypeError, OverflowError):
        return False


def _validate_points(points, size):
    if type(points) not in (list, tuple) or not points or len(points) > MAX_BRUSH_POINTS:
        raise ValueError("A brush stroke must contain 1–4096 points")
    normalized = []
    for point in points:
        if (type(point) not in (list, tuple) or len(point) != 2
                or any(type(value) not in (int, float) or not _finite(value)
                       for value in point)):
            raise ValueError("Brush stroke contains an invalid point")
        x, y = point
        if not -size[0] <= x <= 2 * size[0] or not -size[1] <= y <= 2 * size[1]:
            raise ValueError("Brush stroke point is outside the supported bounds")
        normalized.append((float(x), float(y)))
    return normalized


def _stroke_dabs(points, radius):
    yield points[0]
    count = 0
    spacing = max(1.0, radius * 0.25)
    for start, end in zip(points, points[1:]):
        distance = math.hypot(end[0] - start[0], end[1] - start[1])
        steps = max(1, math.ceil(distance / spacing))
        count += steps
        if count > MAX_BRUSH_DABS:
            raise ValueError("Brush stroke is too long")
        for step in range(1, steps + 1):
            ratio = step / steps
            yield (
                start[0] + (end[0] - start[0]) * ratio,
                start[1] + (end[1] - start[1]) * ratio,
            )


def _match_patch(source, target, *, adaptive, mode):
    if mode == "clone":
        return source
    source = source.astype(np.float32, copy=True)
    target = target.astype(np.float32, copy=False)
    settings = adaptive
    color = settings["color"] / 100
    brightness = settings["brightness"] / 100
    contrast = settings["contrast"] / 100
    shading = settings["shading"] / 100
    grain = settings["grain"] / 100

    source_mean = source.mean(axis=(0, 1), keepdims=True)
    source_std = source.std(axis=(0, 1), keepdims=True)
    target_std = target.std(axis=(0, 1), keepdims=True)
    ratio = np.clip(target_std / np.maximum(source_std, 1.0), 0.25, 4.0)
    contrast_matched = (source - source_mean) * ratio + source_mean
    source = source * (1.0 - contrast) + contrast_matched * contrast
    source_luma = (
        source[:, :, 0] * 0.299 + source[:, :, 1] * 0.587
        + source[:, :, 2] * 0.114
    )
    target_luma = (
        target[:, :, 0] * 0.299 + target[:, :, 1] * 0.587
        + target[:, :, 2] * 0.114
    )
    source_chroma = source - source_luma[:, :, None]
    target_chroma = target - target_luma[:, :, None]
    source += (
        target_chroma.mean(axis=(0, 1), keepdims=True)
        - source_chroma.mean(axis=(0, 1), keepdims=True)
    ) * color
    source_brightness = float(source_luma.mean())
    target_brightness = float(target_luma.mean())
    source += (target_brightness - source_brightness) * brightness

    def low_frequency(values):
        patch = Image.fromarray(np.clip(values, 0, 255).astype(np.uint8), "RGB")
        try:
            blurred = patch.filter(ImageFilter.GaussianBlur(
                radius=max(1.0, min(values.shape[:2]) / 6.0)
            ))
            try:
                return np.asarray(blurred, dtype=np.float32).copy()
            finally:
                blurred.close()
        finally:
            patch.close()

    if shading:
        source_low = low_frequency(source)
        target_low = low_frequency(target)
        source += (target_low - source_low) * shading

    if grain:
        source_low = low_frequency(source)
        target_low = low_frequency(target)
        source_detail = source - source_low
        target_detail = target - target_low
        source += (target_detail - source_detail) * (1.0 - grain)
    return np.clip(source, 0, 255)


def paint_texture_brush(
    image: Image.Image,
    points,
    *,
    mode="clone",
    source_offset=(0, 0),
    size=24,
    hardness=75,
    opacity=100,
    feather=0,
    permitted_mask: Image.Image | None = None,
    adaptive=None,
) -> Image.Image:
    """Paint one bounded stroke, preserving source alpha and masked pixels.

    ``source_offset`` maps destination pixels to the immutable stroke-start
    image. Heal, seam, and stamp modes adapt local color and texture statistics.
    """
    if not isinstance(image, Image.Image) or image.mode not in ("RGB", "RGBA"):
        raise ValueError("Brush input must be an RGB or RGBA image")
    if type(mode) is not str or mode not in _BRUSH_MODES:
        raise ValueError("Unsupported texture brush mode")
    if (type(size) is not int or not 1 <= size <= MAX_BRUSH_SIZE
            or type(hardness) is not int or not 0 <= hardness <= 100
            or type(opacity) is not int or not 0 <= opacity <= 100
            or type(feather) is not int or not 0 <= feather <= 128):
        raise ValueError("Invalid texture brush settings")
    if (type(source_offset) not in (tuple, list) or len(source_offset) != 2
            or any(type(value) is not int or abs(value) > max(image.size)
                   for value in source_offset)):
        raise ValueError("Invalid brush source offset")
    points = _validate_points(points, image.size)
    if adaptive is None:
        adaptive = {key: 100 for key in _ADAPTIVE_KEYS}
    if (type(adaptive) is not dict or set(adaptive) != _ADAPTIVE_KEYS
            or any(type(value) is not int or not 0 <= value <= 100
                   for value in adaptive.values())):
        raise ValueError("Invalid adaptive brush settings")
    if permitted_mask is not None and (
            not isinstance(permitted_mask, Image.Image)
            or permitted_mask.size != image.size):
        raise ValueError("Brush protection mask size does not match the image")

    output = image.convert("RGBA")
    if opacity == 0:
        return output
    original = np.asarray(output, dtype=np.uint8).copy()
    output.close()
    result = original.copy()
    allowed = None
    if permitted_mask is not None:
        mask = permitted_mask.convert("L")
        try:
            allowed = np.asarray(mask, dtype=np.uint8) > 0
        finally:
            mask.close()
    width, height = image.size
    radius = size / 2
    offset_x, offset_y = source_offset
    work_pixels = 0
    for center_x, center_y in _stroke_dabs(points, radius):
        pad = max(1, math.ceil(radius + feather * 2))
        left = max(0, math.floor(center_x - pad))
        top = max(0, math.floor(center_y - pad))
        right = min(width, math.ceil(center_x + pad + 1))
        bottom = min(height, math.ceil(center_y + pad + 1))
        if left >= right or top >= bottom:
            continue
        work_pixels += (right - left) * (bottom - top)
        if work_pixels > MAX_BRUSH_WORK_PIXELS:
            raise ValueError("Brush stroke exceeds the bounded pixel-work limit")
        yy, xx = np.mgrid[top:bottom, left:right]
        distance = np.hypot(xx + 0.5 - center_x, yy + 0.5 - center_y)
        inner = radius * hardness / 100
        transition = max(radius - inner, 0.5)
        alpha = np.clip((radius - distance) / transition, 0, 1)
        if hardness == 100:
            alpha = (distance <= radius).astype(np.float32)
        if feather:
            local = Image.fromarray(np.uint8(np.round(alpha * 255)), "L")
            try:
                softened = local.filter(ImageFilter.GaussianBlur(feather / 2))
                try:
                    alpha = np.asarray(softened, dtype=np.float32) / 255
                finally:
                    softened.close()
            finally:
                local.close()
        source_x = xx + offset_x
        source_y = yy + offset_y
        valid = (
            (source_x >= 0) & (source_x < width)
            & (source_y >= 0) & (source_y < height)
        )
        source = original[
            np.clip(source_y, 0, height - 1),
            np.clip(source_x, 0, width - 1),
            :3,
        ]
        target = result[top:bottom, left:right, :3]
        if mode == "seam":
            alpha = alpha * alpha
        if mode != "clone":
            source = _match_patch(source, target, adaptive=adaptive, mode=mode)
        alpha = alpha * (opacity / 100) * valid
        if allowed is not None:
            alpha = alpha * allowed[top:bottom, left:right]
        mixed = target * (1 - alpha[:, :, None]) + source * alpha[:, :, None]
        result[top:bottom, left:right, :3] = np.uint8(np.clip(
            np.round(mixed), 0, 255
        ))

    painted = Image.fromarray(result, "RGBA")
    if image.mode == "RGB":
        converted = painted.convert("RGB")
        painted.close()
        return converted
    return painted
