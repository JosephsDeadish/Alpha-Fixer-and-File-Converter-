"""Local 2D texture-atlas operations with non-destructive region coordinates."""
from __future__ import annotations

import base64
from contextlib import closing
import io
import json
import math
import os
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

from .alpha_processor import detect_atlas_cells
from .atomic_output import staged_output_path

MAX_ATLAS_PIXELS = 16_000_000
MAX_REGIONS = 4096
MAX_PROJECT_BYTES = 96 * 1024 * 1024
MAX_ISLAND_PIXELS = 262_144
MAX_ISLAND_RUNS = 8192


def _validate_atlas(image: Image.Image) -> None:
    if image.width < 1 or image.height < 1 or image.width * image.height > MAX_ATLAS_PIXELS:
        raise ValueError(f"Atlas exceeds the {MAX_ATLAS_PIXELS:,}-pixel working limit")


def _region_box(region: dict, size: tuple[int, int]) -> tuple[int, int, int, int]:
    if type(region) is not dict:
        raise ValueError("Invalid atlas region")
    x, y, width, height = (region.get(key) for key in ("x", "y", "width", "height"))
    if any(type(value) is not int for value in (x, y, width, height)):
        raise ValueError("Region coordinates must be integers")
    if width < 1 or height < 1 or x < 0 or y < 0 or x + width > size[0] or y + height > size[1]:
        raise ValueError("Region lies outside the atlas")
    return x, y, x + width, y + height


def detect_regions(
    image: Image.Image,
    *,
    min_size: int = 4,
    alpha_threshold: int = 8,
    seam_tolerance: float = 0.985,
    opaque_gutters: bool = True,
) -> list[dict]:
    """Run FORMATOMANCER's existing atlas detector and return editable regions."""
    _validate_atlas(image)
    if (type(min_size) is not int or min_size < 1
            or type(alpha_threshold) is not int or not 0 <= alpha_threshold <= 255
            or not math.isfinite(seam_tolerance) or not 0 <= seam_tolerance <= 1):
        raise ValueError("Invalid atlas detection settings")
    rgba = image.convert("RGBA")
    try:
        pixels = np.asarray(rgba)
        boxes = detect_atlas_cells(
            pixels[:, :, 3].copy(),
            min_size=min_size,
            alpha_threshold=alpha_threshold,
            seam_tolerance=seam_tolerance,
            rgb=pixels[:, :, :3] if opaque_gutters else None,
        )
    finally:
        rgba.close()
    if boxes:
        return [
            {"name": f"Region {index + 1}", "x": x, "y": y, "width": width, "height": height}
            for index, (x, y, width, height) in enumerate(boxes[:MAX_REGIONS])
        ]

    regions = detect_islands(image, min_size=min_size, alpha_threshold=alpha_threshold)
    for index, region in enumerate(regions):
        region["name"] = f"Region {index + 1}"
    return regions


def detect_islands(
    image: Image.Image,
    *,
    min_size: int = 4,
    alpha_threshold: int = 8,
) -> list[dict]:
    """Return bounded 4-connected alpha-component boxes, not polygon masks.

    Uniformly foreground or background images have no distinguishable islands.
    Large or highly fragmented inputs are rejected rather than blocking the UI.
    """
    _validate_atlas(image)
    if (type(min_size) is not int or min_size < 1
            or type(alpha_threshold) is not int
            or not 0 <= alpha_threshold <= 255):
        raise ValueError("Invalid atlas island detection settings")

    if (alpha_threshold == 255
            or (image.mode in ("1", "L", "RGB", "CMYK", "YCbCr")
                and "transparency" not in image.info)):
        return []
    if "A" in image.getbands():
        alpha_image = image.getchannel("A")
    else:
        rgba = image.convert("RGBA")
        try:
            alpha_image = rgba.getchannel("A")
        finally:
            rgba.close()
    try:
        low, high = alpha_image.getextrema()
        if low > alpha_threshold or high <= alpha_threshold:
            return []
        if image.width * image.height > MAX_ISLAND_PIXELS:
            raise ValueError(
                f"Alpha island detection is limited to {MAX_ISLAND_PIXELS:,} pixels; "
                "use manual selection for this atlas"
            )
        foreground = np.asarray(alpha_image) > alpha_threshold
    finally:
        alpha_image.close()
    # Identify horizontal runs in NumPy; union overlapping runs in adjacent rows.
    padded = np.pad(foreground, ((0, 0), (1, 1)))
    changes = np.diff(padded.astype(np.int8), axis=1)
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    if len(starts) > MAX_ISLAND_RUNS:
        raise ValueError(
            f"Alpha island detection exceeds the {MAX_ISLAND_RUNS:,}-run complexity limit; "
            "use manual selection for this atlas"
        )
    stride = image.width + 1
    parents = list(range(len(starts)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    previous_start = previous_end = 0
    current = 0
    previous_y = -2
    while current < len(starts):
        y = int(starts[current] // stride)
        end = current
        while end < len(starts) and starts[end] // stride == y:
            end += 1
        if y == previous_y + 1:
            candidate = previous_start
            for index in range(current, end):
                left = int(starts[index] % stride)
                right = int(ends[index] % stride)
                while candidate < previous_end and ends[candidate] % stride <= left:
                    candidate += 1
                other = candidate
                while other < previous_end and starts[other] % stride < right:
                    first_root, other_root = root(index), root(other)
                    if first_root != other_root:
                        parents[first_root] = other_root
                    other += 1
        previous_start, previous_end = current, end
        previous_y, current = y, end

    bounds = {}
    for index, (start, end) in enumerate(zip(starts, ends)):
        y = int(start // stride)
        left, right = int(start % stride), int(end % stride)
        component = root(index)
        if component not in bounds:
            bounds[component] = [left, y, right, y + 1]
        else:
            box = bounds[component]
            box[0] = min(box[0], left)
            box[2] = max(box[2], right)
            box[3] = y + 1

    islands = []
    for left, top, right, bottom in bounds.values():
        box_width, box_height = right - left, bottom - top
        if box_width >= min_size and box_height >= min_size:
            islands.append({
                "x": left, "y": top, "width": box_width, "height": box_height,
            })
    islands.sort(key=lambda region: (region["y"], region["x"]))
    for index, island in enumerate(islands):
        island["name"] = f"Island {index + 1}"
    return islands[:MAX_REGIONS]


def extract_region(image: Image.Image, region: dict) -> Image.Image:
    _validate_atlas(image)
    cropped = image.crop(_region_box(region, image.size)).convert("RGBA")
    points = region.get("points")
    if points is None:
        return cropped
    mask = polygon_mask(cropped.size, points)
    alpha = cropped.getchannel("A")
    try:
        clipped = ImageChops.multiply(alpha, mask)
        channels = cropped.split()
        try:
            result = Image.merge("RGBA", (*channels[:3], clipped))
        finally:
            for channel in channels:
                channel.close()
            clipped.close()
        return result
    finally:
        cropped.close()
        alpha.close()
        mask.close()


def extract_regions(image: Image.Image, regions: list[dict]) -> list[tuple[str, Image.Image]]:
    if type(regions) is not list or len(regions) > MAX_REGIONS:
        raise ValueError("Invalid or oversized region list")
    result = []
    seen = set()
    for index, region in enumerate(regions):
        name = region.get("name", f"Region {index + 1}") if type(region) is dict else ""
        if type(name) is not str:
            raise ValueError("Invalid region name")
        filename = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or f"region_{index + 1}"
        base = filename
        suffix = 2
        while filename.casefold() in seen:
            filename = f"{base}_{suffix}"
            suffix += 1
        seen.add(filename.casefold())
        result.append((filename, extract_region(image, region)))
    return result


def reconstruct_atlas(
    original: Image.Image,
    regions: list[dict],
    replacements: dict[int | str, Image.Image] | None = None,
    *,
    upscale: int = 1,
) -> Image.Image:
    """Rebuild at original UV positions; never changes the atlas layout."""
    _validate_atlas(original)
    if type(upscale) is not int or not 1 <= upscale <= 8:
        raise ValueError("Upscale factor must be between 1 and 8")
    if original.width * original.height * upscale * upscale > MAX_ATLAS_PIXELS:
        raise ValueError("Upscaled atlas exceeds the pixel working limit")
    if type(regions) is not list or len(regions) > MAX_REGIONS:
        raise ValueError("Invalid or oversized region list")
    replacements = replacements or {}
    output = original.convert("RGBA")
    try:
        for index, region in enumerate(regions):
            box = _region_box(region, original.size)
            replacement = replacements.get(index)
            name = region.get("name") if type(region) is dict else None
            if replacement is None and type(name) is str:
                replacement = replacements.get(name)
            if replacement is None:
                continue
            if not isinstance(replacement, Image.Image):
                raise ValueError("Region replacements must be images")
            resized = replacement.convert("RGBA")
            try:
                if resized.size != (box[2] - box[0], box[3] - box[1]):
                    raise ValueError("Replacement dimensions must match the original region")
                if region.get("points") is not None:
                    shape = polygon_mask(
                        (box[2] - box[0], box[3] - box[1]), region["points"]
                    )
                    try:
                        output.paste(resized, box[:2], shape)
                    finally:
                        shape.close()
                else:
                    output.paste(resized, box[:2])
            finally:
                resized.close()
        if upscale > 1:
            scaled = output.resize(
                (output.width * upscale, output.height * upscale),
                Image.Resampling.NEAREST,
            )
            output.close()
            return scaled
        return output
    except Exception:
        output.close()
        raise


def replace_region(
    original: Image.Image,
    region: dict,
    replacement: Image.Image,
) -> Image.Image:
    """Fit a replacement image to one region while preserving source alpha."""
    _validate_atlas(original)
    fitted = _fit_replacement(original, region, replacement)
    try:
        return reconstruct_atlas(original, [region], {0: fitted})
    finally:
        fitted.close()


def _fit_replacement(
    original: Image.Image,
    region: dict,
    replacement: Image.Image,
) -> Image.Image:
    if not isinstance(replacement, Image.Image):
        raise ValueError("Region replacements must be images")
    _validate_atlas(replacement)
    box = _region_box(region, original.size)
    size = (box[2] - box[0], box[3] - box[1])
    replacement_rgba = replacement.convert("RGBA")
    try:
        fitted = ImageOps.fit(
            replacement_rgba, size, method=Image.Resampling.LANCZOS,
        )
    finally:
        replacement_rgba.close()
    try:
        source = original.crop(box).convert("RGBA")
        try:
            replacement_alpha = fitted.getchannel("A")
            source_alpha = source.getchannel("A")
            try:
                alpha = ImageChops.multiply(replacement_alpha, source_alpha)
                channels = fitted.split()
                try:
                    return Image.merge("RGBA", (*channels[:3], alpha))
                finally:
                    for channel in channels:
                        channel.close()
                    alpha.close()
            finally:
                replacement_alpha.close()
                source_alpha.close()
        finally:
            source.close()
    finally:
        fitted.close()


def replace_regions(
    original: Image.Image,
    regions: list[dict],
    replacements: dict[int | str, Image.Image],
) -> Image.Image:
    """Reconstruct multiple region replacements in one atlas pass."""
    _validate_atlas(original)
    if type(regions) is not list or len(regions) > MAX_REGIONS or type(replacements) is not dict:
        raise ValueError("Invalid or oversized replacement request")
    prepared = {}
    total_pixels = 0
    try:
        for index, region in enumerate(regions):
            replacement = replacements.get(index)
            name = region.get("name") if type(region) is dict else None
            if replacement is None and type(name) is str:
                replacement = replacements.get(name)
            if replacement is not None:
                _validate_atlas(replacement)
                total_pixels += replacement.width * replacement.height
                if total_pixels > MAX_ATLAS_PIXELS:
                    raise ValueError("Combined replacements exceed the pixel working limit")
                prepared[index] = _fit_replacement(original, region, replacement)
        return reconstruct_atlas(original, regions, prepared)
    finally:
        for replacement in prepared.values():
            replacement.close()


def polygon_mask(size: tuple[int, int], points: list[tuple[int, int]]) -> Image.Image:
    """Create a region-local binary mask from polygon points."""
    width, height = size
    if (type(width) is not int or type(height) is not int or width < 1 or height < 1
            or width * height > MAX_ATLAS_PIXELS or type(points) is not list
            or len(points) < 3 or len(points) > 16_384):
        raise ValueError("Invalid polygon mask dimensions or points")
    if any(type(point) not in (tuple, list) or len(point) != 2
           or any(type(value) is not int for value in point) for point in points):
        raise ValueError("Polygon points must be integer coordinate pairs")
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).polygon(points, fill=255)
    return mask


def apply_material(
    original: Image.Image,
    region: dict,
    material: Image.Image,
    *,
    mask: Image.Image | None = None,
    opacity: float = 1.0,
    scale: float = 1.0,
    rotation: float = 0.0,
    offset: tuple[int, int] = (0, 0),
    repeat: bool = True,
    preserve_shading: bool = True,
) -> Image.Image:
    """Return a region image with fitted material color and original alpha."""
    _validate_atlas(original)
    _validate_atlas(material)
    box = _region_box(region, original.size)
    width, height = box[2] - box[0], box[3] - box[1]
    if (not math.isfinite(opacity) or not 0 <= opacity <= 1
            or not math.isfinite(scale) or not 0.05 <= scale <= 16
            or not math.isfinite(rotation) or len(offset) != 2
            or any(type(value) is not int for value in offset)):
        raise ValueError("Invalid material transform")
    if mask is not None and (not isinstance(mask, Image.Image) or mask.size != (width, height)):
        raise ValueError("Material mask must match the region dimensions")
    generated_mask = None
    if mask is None and region.get("points") is not None:
        generated_mask = polygon_mask((width, height), region["points"])
        mask = generated_mask
    source = original.crop(box).convert("RGBA")
    material_rgba = material.convert("RGBA")
    try:
        if repeat:
            tile_width = max(1, round(material_rgba.width * scale))
            tile_height = max(1, round(material_rgba.height * scale))
            if tile_width * tile_height > MAX_ATLAS_PIXELS:
                raise ValueError("Scaled material tile exceeds the pixel working limit")
            tile = material_rgba.resize(
                (tile_width, tile_height), Image.Resampling.LANCZOS
            )
            try:
                tile_pixels = np.asarray(tile, dtype=np.uint8)
                x_indices = (
                    np.arange(width, dtype=np.int64) - (offset[0] % tile_width)
                ) % tile_width
                y_indices = (
                    np.arange(height, dtype=np.int64) - (offset[1] % tile_height)
                ) % tile_height
                fitted = Image.fromarray(
                    tile_pixels[y_indices[:, None], x_indices[None, :]], "RGBA"
                )
            finally:
                tile.close()
        else:
            fitted = ImageOps.fit(
                material_rgba, (width, height), method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
        if rotation:
            rotated = fitted.rotate(rotation, resample=Image.Resampling.BICUBIC)
            fitted.close()
            fitted = rotated
        original_rgb = source.convert("RGB")
        material_rgb = fitted.convert("RGB")
        try:
            if preserve_shading:
                luminance = ImageOps.grayscale(original_rgb)
                shade = Image.merge("RGB", (luminance, luminance, luminance))
                shaded = ImageChops.multiply(material_rgb, shade)
                shade.close()
                material_rgb.close()
                material_rgb = shaded
            blend_mask = Image.new("L", (width, height), round(opacity * 255))
            if mask is not None:
                region_mask = mask.convert("L")
                combined_mask = ImageChops.multiply(blend_mask, region_mask)
                blend_mask.close()
                region_mask.close()
                blend_mask = combined_mask
            blended = Image.composite(material_rgb, original_rgb, blend_mask)
            alpha = source.getchannel("A")
            try:
                result = Image.merge("RGBA", (*blended.split(), alpha))
            finally:
                alpha.close()
                blended.close()
                blend_mask.close()
            return result
        finally:
            original_rgb.close()
            material_rgb.close()
            fitted.close()
    finally:
        source.close()
        material_rgba.close()
        if generated_mask is not None:
            generated_mask.close()


def correct_wrapping(
    image: Image.Image,
    *,
    horizontal: bool = False,
    vertical: bool = False,
    blend_width: int = 8,
    strength: float = 1.0,
    protected: Image.Image | None = None,
) -> Image.Image:
    """Blend opposite edge bands in place-independent, alpha-preserving form."""
    _validate_atlas(image)
    if (type(horizontal) is not bool or type(vertical) is not bool
            or type(blend_width) is not int or blend_width < 1
            or not math.isfinite(strength) or not 0 <= strength <= 1
            or (protected is not None and protected.size != image.size)):
        raise ValueError("Invalid wrapping correction settings")
    rgba = image.convert("RGBA")
    pixels = np.array(rgba, dtype=np.uint8, copy=True)
    rgba.close()
    if protected is not None:
        protected_l = protected.convert("L")
        protection = np.asarray(protected_l) > 0
        protected_l.close()
    else:
        protection = None
    height, width = pixels.shape[:2]
    for axis, enabled, extent in ((1, horizontal, width), (0, vertical, height)):
        if not enabled:
            continue
        band = min(blend_width, extent // 2)
        if band < 1:
            continue
        for offset in range(band):
            left = offset
            right = extent - 1 - offset
            weight = strength * (1.0 - offset / band)
            if axis == 1:
                first = pixels[:, left, :3].astype(np.float32)
                second = pixels[:, right, :3].astype(np.float32)
                average = (first + second) * 0.5
                pfirst = protection[:, left] if protection is not None else np.zeros(height, bool)
                psecond = protection[:, right] if protection is not None else np.zeros(height, bool)
                pixels[:, left, :3] = np.where(
                    pfirst[:, None], pixels[:, left, :3],
                    np.rint(first * (1 - weight) + average * weight),
                ).astype(np.uint8)
                pixels[:, right, :3] = np.where(
                    psecond[:, None], pixels[:, right, :3],
                    np.rint(second * (1 - weight) + average * weight),
                ).astype(np.uint8)
            else:
                first = pixels[left, :, :3].astype(np.float32)
                second = pixels[right, :, :3].astype(np.float32)
                average = (first + second) * 0.5
                pfirst = protection[left, :] if protection is not None else np.zeros(width, bool)
                psecond = protection[right, :] if protection is not None else np.zeros(width, bool)
                pixels[left, :, :3] = np.where(
                    pfirst[:, None], pixels[left, :, :3],
                    np.rint(first * (1 - weight) + average * weight),
                ).astype(np.uint8)
                pixels[right, :, :3] = np.where(
                    psecond[:, None], pixels[right, :, :3],
                    np.rint(second * (1 - weight) + average * weight),
                ).astype(np.uint8)
    return Image.fromarray(pixels, "RGBA")


def correct_linked_edges(
    image: Image.Image,
    first_region: dict,
    first_edge: str,
    second_region: dict,
    second_edge: str,
    *,
    blend_width: int = 1,
    strength: float = 1.0,
    reverse_alignment: bool = False,
) -> Image.Image:
    """Blend a manually paired edge strip without changing alpha or other pixels."""
    _validate_atlas(image)
    edges = {"left", "right", "top", "bottom"}
    if (type(first_edge) is not str or first_edge not in edges
            or type(second_edge) is not str or second_edge not in edges
            or type(blend_width) is not int or not 1 <= blend_width <= 1024
            or not math.isfinite(strength) or not 0 <= strength <= 1
            or type(reverse_alignment) is not bool):
        raise ValueError("Invalid linked-edge correction settings")

    first_box = _region_box(first_region, image.size)
    second_box = _region_box(second_region, image.size)

    def edge_shape(edge: str, box: tuple[int, int, int, int]) -> tuple[int, int]:
        width, height = box[2] - box[0], box[3] - box[1]
        return (height, width) if edge in {"left", "right"} else (width, height)

    first_length, first_depth = edge_shape(first_edge, first_box)
    second_length, second_depth = edge_shape(second_edge, second_box)
    width = min(blend_width, first_depth, second_depth)
    if first_box == second_box:
        same_axis = (
            first_edge in {"left", "right"}
            and second_edge in {"left", "right"}
        ) or (
            first_edge in {"top", "bottom"}
            and second_edge in {"top", "bottom"}
        )
        if not same_axis or first_edge == second_edge:
            raise ValueError("A self-connected region must link opposite edges")
        region_extent = (
            first_box[2] - first_box[0]
            if first_edge in {"left", "right"}
            else first_box[3] - first_box[1]
        )
        width = min(width, region_extent // 2)

    rgba = image.convert("RGBA")
    try:
        original = np.asarray(rgba, dtype=np.uint8).copy()
    finally:
        rgba.close()
    output = original.copy()

    def shape_mask(region: dict, box: tuple[int, int, int, int]) -> np.ndarray | None:
        points = region.get("points")
        if points is None:
            return None
        mask = polygon_mask((box[2] - box[0], box[3] - box[1]), points)
        try:
            return np.asarray(mask) > 0
        finally:
            mask.close()

    first_mask = shape_mask(first_region, first_box)
    second_mask = shape_mask(second_region, second_box)

    def position(
        edge: str, box: tuple[int, int, int, int], along: int, depth: int,
    ) -> tuple[int, int]:
        x0, y0, x1, y1 = box
        if edge == "left":
            return x0 + depth, y0 + along
        if edge == "right":
            return x1 - 1 - depth, y0 + along
        if edge == "top":
            return x0 + along, y0 + depth
        return x0 + along, y1 - 1 - depth

    for along_first in range(first_length):
        if first_length == 1 or second_length == 1:
            along_second = 0
        else:
            fraction = along_first / (first_length - 1)
            if reverse_alignment:
                fraction = 1 - fraction
            along_second = round(fraction * (second_length - 1))
        for depth in range(width):
            first_xy = position(first_edge, first_box, along_first, depth)
            second_xy = position(second_edge, second_box, along_second, depth)
            first_local = (first_xy[0] - first_box[0], first_xy[1] - first_box[1])
            second_local = (second_xy[0] - second_box[0], second_xy[1] - second_box[1])
            if (first_xy == second_xy
                    or (first_mask is not None and not first_mask[first_local[1], first_local[0]])
                    or (second_mask is not None and not second_mask[second_local[1], second_local[0]])):
                continue
            first_color = original[first_xy[1], first_xy[0], :3].astype(np.float32)
            second_color = original[second_xy[1], second_xy[0], :3].astype(np.float32)
            average = (first_color + second_color) * 0.5
            weight = strength * (blend_width - depth) / blend_width
            output[first_xy[1], first_xy[0], :3] = np.rint(
                first_color * (1 - weight) + average * weight
            ).astype(np.uint8)
            output[second_xy[1], second_xy[0], :3] = np.rint(
                second_color * (1 - weight) + average * weight
            ).astype(np.uint8)
    return Image.fromarray(output, "RGBA")


def tiled_preview(
    image: Image.Image,
    columns: int = 3,
    rows: int = 3,
    *,
    mirror_x: bool = False,
    mirror_y: bool = False,
) -> Image.Image:
    _validate_atlas(image)
    if (type(columns) is not int or type(rows) is not int
            or not 1 <= columns <= 8 or not 1 <= rows <= 8
            or type(mirror_x) is not bool or type(mirror_y) is not bool
            or image.width * columns * image.height * rows > MAX_ATLAS_PIXELS):
        raise ValueError("Tile preview exceeds supported dimensions")
    preview = None
    source = None
    try:
        source = image if image.mode == "RGBA" else image.convert("RGBA")
        preview = Image.new("RGBA", (image.width * columns, image.height * rows))
        for y in range(rows):
            for x in range(columns):
                flip_x = mirror_x and x % 2 == 1
                flip_y = mirror_y and y % 2 == 1
                if flip_x and flip_y:
                    tile = source.transpose(Image.Transpose.ROTATE_180)
                elif flip_x:
                    tile = source.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                elif flip_y:
                    tile = source.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                else:
                    tile = source
                try:
                    preview.paste(tile, (x * image.width, y * image.height))
                finally:
                    if tile is not source:
                        tile.close()
        return preview
    except Exception:
        if preview is not None:
            preview.close()
        raise
    finally:
        if source is not None and source is not image:
            source.close()


def _validate_project(document: dict) -> dict:
    expected = {"format", "version", "source", "size", "regions", "settings", "working_png"}
    if type(document) is not dict or set(document) != expected:
        raise ValueError("Invalid atlas project fields")
    if document["format"] != "formatomancer-texture-atlas" or document["version"] != 1:
        raise ValueError("Unsupported atlas project format/version")
    if type(document["source"]) is not str or len(document["source"]) > 4096:
        raise ValueError("Invalid atlas project source path")
    size = document["size"]
    if (type(size) is not list or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or size[0] * size[1] > MAX_ATLAS_PIXELS):
        raise ValueError("Invalid atlas project dimensions")
    regions = document["regions"]
    if type(regions) is not list or len(regions) > MAX_REGIONS:
        raise ValueError("Invalid or oversized atlas region list")
    names = set()
    for region in regions:
        _region_box(region, tuple(size))
        name = region.get("name")
        if type(name) is not str or not name.strip() or len(name) > 256:
            raise ValueError("Invalid atlas region name")
        allowed = {"name", "x", "y", "width", "height", "group", "locked", "points"}
        if not set(region) <= allowed:
            raise ValueError("Unsupported atlas region data")
        if ("group" in region and (type(region["group"]) is not str or len(region["group"]) > 256)
                or "locked" in region and type(region["locked"]) is not bool):
            raise ValueError("Invalid atlas region properties")
        if "points" in region:
            points = region["points"]
            if (type(points) is not list or len(points) < 3 or len(points) > 16_384
                    or any(type(point) is not list or len(point) != 2
                           or any(type(value) is not int for value in point)
                           or not 0 <= point[0] < region["width"]
                           or not 0 <= point[1] < region["height"]
                           for point in points)):
                raise ValueError("Invalid saved polygon selection")
        names.add(name)
    if type(document["settings"]) is not dict:
        raise ValueError("Invalid atlas project settings")
    working_png = document["working_png"]
    if working_png is not None:
        if type(working_png) is not str or len(working_png) > MAX_PROJECT_BYTES:
            raise ValueError("Invalid embedded atlas image")
        try:
            raw = base64.b64decode(working_png, validate=True)
            if len(raw) > MAX_ATLAS_PIXELS * 4 + 1024 * 1024:
                raise ValueError("Embedded atlas image exceeds the size limit")
            with io.BytesIO(raw) as stream:
                with closing(Image.open(stream)) as image:
                    if image.format != "PNG" or list(image.size) != size or getattr(image, "n_frames", 1) != 1:
                        raise ValueError("Embedded atlas image does not match project dimensions")
                    image.verify()
        except Exception as error:
            raise ValueError(f"Invalid embedded atlas image: {error}") from error
    return document


def save_project(path: str | os.PathLike, source_path: str, image_size: tuple[int, int],
                 regions: list[dict], settings: dict | None = None,
                 working_image: Image.Image | None = None) -> None:
    working_png = None
    if working_image is not None:
        _validate_atlas(working_image)
        if working_image.size != tuple(image_size):
            raise ValueError("Embedded atlas image dimensions do not match project")
        buffer = io.BytesIO()
        working_image.save(buffer, format="PNG")
        working_png = base64.b64encode(buffer.getvalue()).decode("ascii")
    document = _validate_project({
        "format": "formatomancer-texture-atlas",
        "version": 1,
        "source": str(Path(source_path).resolve()),
        "size": list(image_size),
        "regions": regions,
        "settings": settings or {},
        "working_png": working_png,
    })
    payload = json.dumps(document, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError("Atlas project exceeds the 96 MiB limit")
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with open(staged, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())


def load_project(path: str | os.PathLike) -> dict:
    with open(path, "rb") as handle:
        payload = handle.read(MAX_PROJECT_BYTES + 1)
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError("Atlas project exceeds the 96 MiB limit")
    try:
        document = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid atlas project JSON") from error
    return _validate_project(document)


def decode_project_image(document: dict) -> Image.Image | None:
    document = _validate_project(document)
    if document["working_png"] is None:
        return None
    raw = base64.b64decode(document["working_png"], validate=True)
    with io.BytesIO(raw) as stream, closing(Image.open(stream)) as image:
        image.load()
        return image.convert("RGBA")


def save_extractions(directory: str | os.PathLike, regions: list[tuple[str, Image.Image]]) -> list[str]:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    outputs = []
    for name, image in regions:
        path = target / f"{name}.png"
        with staged_output_path(path, overwrite=False) as staged:
            image.save(staged, format="PNG")
        outputs.append(str(path))
    return outputs
