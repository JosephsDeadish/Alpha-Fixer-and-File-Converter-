"""Mask-aware 2D complexion tone replacement for atlas regions."""
from __future__ import annotations

import numpy as np
from PIL import Image

from .atlas_protection import build_locked_region_mask
from .texture_atlas import _region_shape_mask

MAX_COMPLEXION_PIXELS = 16_777_216


def sample_complexion_color(image: Image.Image, mask: Image.Image | None = None):
    """Return the alpha-weighted RGB mean of an explicitly chosen reference."""
    if not isinstance(image, Image.Image):
        raise ValueError("Reference must be an image")
    if (image.width < 1 or image.height < 1
            or image.width * image.height > MAX_COMPLEXION_PIXELS):
        raise ValueError("Reference exceeds the complexion pixel limit")
    if mask is not None and (
            not isinstance(mask, Image.Image) or mask.size != image.size):
        raise ValueError("Reference mask must match the image")
    rgba = image.convert("RGBA")
    mask_image = None
    try:
        pixels = np.asarray(rgba, dtype=np.uint8)
        weights = pixels[:, :, 3].astype(np.float64)
        if mask is not None:
            mask_image = mask.convert("L")
            weights *= np.asarray(mask_image, dtype=np.uint8) / 255.0
        total = weights.sum()
        if total <= 0:
            raise ValueError("Reference has no visible, unprotected pixels")
        return tuple(
            int(round(float(np.sum(pixels[:, :, channel] * weights) / total)))
            for channel in range(3)
        )
    finally:
        if mask_image is not None:
            mask_image.close()
        rgba.close()


def apply_complexion_tone(
    image: Image.Image,
    regions,
    region_indices,
    color,
    *,
    strength=100,
    preserve_shading=True,
) -> Image.Image:
    """Tint selected region shapes while preserving alpha and luminance detail."""
    if not isinstance(image, Image.Image) or image.mode not in ("RGB", "RGBA"):
        raise ValueError("Complexion input must be an RGB or RGBA image")
    if image.width * image.height > MAX_COMPLEXION_PIXELS:
        raise ValueError("Complexion operation exceeds the pixel working limit")
    if (type(color) not in (tuple, list) or len(color) != 3
            or any(type(value) is not int or not 0 <= value <= 255 for value in color)):
        raise ValueError("Complexion tone must be an RGB color")
    if (type(strength) is not int or not 0 <= strength <= 100
            or type(preserve_shading) is not bool):
        raise ValueError("Invalid complexion controls")
    if type(region_indices) not in (list, tuple) or not region_indices:
        raise ValueError("Select at least one region for complexion editing")
    if (type(regions) is not list
            or any(type(region) is not dict for region in regions)
            or any(type(index) is not int or not 0 <= index < len(regions)
                   for index in region_indices)
            or len(set(region_indices)) != len(region_indices)):
        raise ValueError("Invalid complexion region selection")
    if any(regions[index].get("locked", False) for index in region_indices):
        raise ValueError("Locked regions cannot receive complexion edits")
    for index in region_indices:
        region = regions[index]
        x, y, region_width, region_height = (
            region.get("x"), region.get("y"),
            region.get("width"), region.get("height"),
        )
        if (any(type(value) is not int
                for value in (x, y, region_width, region_height))
                or region_width <= 0 or region_height <= 0
                or x < 0 or y < 0
                or x + region_width > image.width
                or y + region_height > image.height):
            raise ValueError("Complexion region lies outside the atlas")

    rgba = image.convert("RGBA")
    try:
        original = np.asarray(rgba, dtype=np.uint8).copy()
    finally:
        rgba.close()
    result = original.copy()
    target = np.asarray(color, dtype=np.float32)
    target_luminance = float(
        target[0] * 0.299 + target[1] * 0.587 + target[2] * 0.114
    )
    width, height = image.size
    seen = np.zeros((height, width), dtype=np.bool_)
    protected = build_locked_region_mask(image.size, regions)
    try:
        protected_pixels = np.asarray(protected, dtype=np.uint8).copy() > 0
    finally:
        protected.close()
    for index in region_indices:
        region = regions[index]
        x, y = region["x"], region["y"]
        region_width, region_height = region["width"], region["height"]
        shape = _region_shape_mask((region_width, region_height), region)
        if shape is None:
            shape = Image.new("L", (region_width, region_height), 255)
        try:
            mask = np.asarray(shape, dtype=np.uint8).copy() > 0
        finally:
            shape.close()
        y_slice = slice(y, y + region_height)
        x_slice = slice(x, x + region_width)
        available = ~seen[y_slice, x_slice]
        selected = mask & available & ~protected_pixels[y_slice, x_slice]
        seen[y_slice, x_slice] |= mask
        if not np.any(selected):
            continue
        patch = original[y_slice, x_slice]
        alpha = patch[:, :, 3] > 0
        selected &= alpha
        if not np.any(selected):
            continue
        if preserve_shading:
            luminance = (
                patch[:, :, 0].astype(np.float32) * 0.299
                + patch[:, :, 1].astype(np.float32) * 0.587
                + patch[:, :, 2].astype(np.float32) * 0.114
            )
            baseline = float(luminance[selected].mean())
            if baseline > 0:
                shaded = target[None, None, :] * (
                    luminance[:, :, None] / baseline
                )
            else:
                shaded = np.broadcast_to(target, patch[:, :, :3].shape)
        else:
            shaded = np.broadcast_to(target, patch[:, :, :3].shape)
        blend = strength / 100
        before = patch[:, :, :3].astype(np.float32)
        after = before * (1 - blend) + shaded * blend
        region_output = result[y_slice, x_slice, :3]
        region_output[selected] = np.uint8(np.clip(
            np.round(after[selected]), 0, 255
        ))
        result[y_slice, x_slice, :3] = region_output

    return Image.fromarray(result, "RGBA")
