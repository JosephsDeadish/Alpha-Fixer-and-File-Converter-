"""Bounded planar material mapping shared by independently placed images."""
from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from contextlib import ExitStack, closing
import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

from . import texture_atlas


MAX_IMAGES = 64
MAX_TOTAL_SOURCE_PIXELS = texture_atlas.MAX_ATLAS_PIXELS
MAX_TOTAL_REGION_PIXELS = texture_atlas.MAX_ATLAS_PIXELS
MAX_TOTAL_SAMPLE_PIXELS = texture_atlas.MAX_MATERIAL_PIXELS


def apply_continuous_material(
    images: Mapping[Hashable, Image.Image],
    regions: Mapping[Hashable, Sequence[dict]],
    material: Image.Image,
    *,
    origins: Mapping[Hashable, tuple[int, int]] | None = None,
    protected: Mapping[Hashable, Image.Image] | None = None,
    opacity: float = 1.0,
    scale: float = 1.0,
    rotation: float = 0.0,
    direction: float = 0.0,
    offset: tuple[int, int] = (0, 0),
    repeat: bool = True,
    repeat_x: int = 1,
    repeat_y: int = 1,
    mirror: bool | tuple[bool, bool] = False,
    fit_mode: str = "cover",
    preserve_shading: bool = True,
    variation: float = 0.0,
    bend: tuple[float, float] = (0.0, 0.0),
) -> dict[Hashable, Image.Image]:
    """Return RGBA copies with one planar material mapped across source images.

    ``images`` maps arbitrary hashable IDs to Pillow images. ``regions`` maps
    IDs to lists of atlas-style region dictionaries in each source image's
    local pixel coordinates. An image's optional ``origins`` entry is its
    top-left ``(x, y)`` in a shared planar coordinate system; omitted origins
    are ``(0, 0)``. Thus pixels at the same shared coordinates sample the same
    material point, including when a region crosses between source images.

    Region dictionaries support rectangular bounds, ``points``, ``contours``,
    ``mask_runs``, and ``locked=True``. ``protected`` optionally maps image
    IDs to same-sized masks; every nonzero mask pixel is copied unchanged.
    Locked regions and transparent source pixels are also left unchanged.
    Mapping uses the existing atlas planar sampler/options. The source mapping,
    images, and masks are never mutated. Results are returned only after every
    image succeeds; a failure closes all partial results.
    ``repeat_x`` and ``repeat_y`` independently scale horizontal and vertical
    pattern frequency when repeating is enabled; both default to 1.
    For non-repeating mappings, ``fit_mode`` selects how the material fits the
    shared coordinate plane: ``"cover"`` crops to fill (the default),
    ``"contain"`` preserves the full material and leaves uncovered pixels
    unchanged, and ``"stretch"`` fills the plane without preserving aspect
    ratio.

    Work is capped at 16 million aggregate source/plane pixels, 16 million
    aggregate region bounds, and 4 million aggregate sampled pixels. This
    initial API intentionally supports one shared material/options set and
    planar mapping only; it does not persist projects or write files.
    """
    if not isinstance(images, Mapping) or not images or len(images) > MAX_IMAGES:
        raise ValueError(f"images must contain 1 to {MAX_IMAGES} source images")
    if not isinstance(regions, Mapping):
        raise ValueError("regions must map image IDs to region lists")
    if any(image_id not in images for image_id in regions):
        raise ValueError("A region list refers to an unknown image")
    if origins is not None and (
        not isinstance(origins, Mapping) or any(image_id not in images for image_id in origins)
    ):
        raise ValueError("origins must map known image IDs to coordinates")
    if protected is not None and (
        not isinstance(protected, Mapping)
        or any(image_id not in images for image_id in protected)
    ):
        raise ValueError("protected must map known image IDs to masks")
    if not isinstance(material, Image.Image):
        raise ValueError("material must be a Pillow image")
    texture_atlas._validate_atlas(material)

    def finite_number(value, low=None, high=None):
        if type(value) not in (int, float):
            return False
        try:
            return (
                math.isfinite(value)
                and (low is None or value >= low)
                and (high is None or value <= high)
            )
        except OverflowError:
            return False

    if (not finite_number(opacity, 0, 1)
            or not finite_number(scale, 0.05, 16)
            or not finite_number(rotation)
            or not finite_number(direction)
            or type(offset) not in (tuple, list) or len(offset) != 2
            or any(type(value) is not int for value in offset)
            or type(repeat) is not bool
            or type(repeat_x) is not int or not 1 <= repeat_x <= 32
            or type(repeat_y) is not int or not 1 <= repeat_y <= 32
            or fit_mode not in ("cover", "contain", "stretch")
            or type(preserve_shading) is not bool
            or not finite_number(variation, 0, 1)
            or (variation and not repeat)
            or type(bend) not in (tuple, list) or len(bend) != 2
            or any(not finite_number(value, -1, 1) for value in bend)
            or not finite_number(rotation + direction)):
        raise ValueError("Invalid planar material transform")
    if type(mirror) is bool:
        mirror_axes = (mirror, mirror)
    elif (type(mirror) in (tuple, list) and len(mirror) == 2
          and all(type(value) is bool for value in mirror)):
        mirror_axes = tuple(mirror)
    else:
        raise ValueError("mirror must be a bool or a horizontal/vertical bool pair")
    if not repeat and fit_mode == "contain" and (
        tuple(offset) != (0, 0)
        or tuple(bend) != (0.0, 0.0)
        or not math.isclose(math.sin(math.radians(rotation + direction)), 0.0, abs_tol=1e-12)
        or not math.isclose(math.cos(math.radians(rotation + direction)), 1.0, abs_tol=1e-12)
    ):
        raise ValueError(
            "contain fit does not support rotation, offset, or bend when repeating is disabled"
        )

    image_ids = list(images)
    normalized_origins = {}
    image_sizes = {}
    total_source_pixels = 0
    min_x = min_y = None
    max_x = max_y = None
    for image_id in image_ids:
        image = images[image_id]
        if not isinstance(image, Image.Image):
            raise ValueError("Every source must be a Pillow image")
        texture_atlas._validate_atlas(image)
        image_sizes[image_id] = image.size
        total_source_pixels += image.width * image.height
        if total_source_pixels > MAX_TOTAL_SOURCE_PIXELS:
            raise ValueError("Source images exceed the total pixel working limit")
        origin = origins.get(image_id, (0, 0)) if origins is not None else (0, 0)
        if (type(origin) not in (tuple, list) or len(origin) != 2
                or any(type(value) is not int for value in origin)):
            raise ValueError("Each image origin must contain two integer coordinates")
        normalized_origins[image_id] = tuple(origin)
        left, top = origin
        right, bottom = left + image.width, top + image.height
        min_x = left if min_x is None else min(min_x, left)
        min_y = top if min_y is None else min(min_y, top)
        max_x = right if max_x is None else max(max_x, right)
        max_y = bottom if max_y is None else max(max_y, bottom)
    plane_size = (max_x - min_x, max_y - min_y)
    if plane_size[0] * plane_size[1] > texture_atlas.MAX_ATLAS_PIXELS:
        raise ValueError("Shared planar coordinate extent exceeds the pixel working limit")

    if protected is not None:
        for image_id, mask in protected.items():
            if not isinstance(mask, Image.Image) or mask.size != image_sizes[image_id]:
                raise ValueError("Protected masks must match their source image dimensions")

    prepared = {}
    total_region_pixels = 0
    total_sample_pixels = 0
    total_regions = 0
    for image_id in image_ids:
        entries = regions.get(image_id, ())
        if (not isinstance(entries, Sequence) or isinstance(entries, (str, bytes))
                or len(entries) > texture_atlas.MAX_REGIONS):
            raise ValueError("Each region list must be a bounded sequence")
        records = []
        sample_bounds = []
        width, height = image_sizes[image_id]
        for region in entries:
            box = texture_atlas._region_box(region, (width, height))
            texture_atlas._validate_region_shape(region)
            shape = texture_atlas._region_shape_mask(
                (region["width"], region["height"]), region
            )
            if shape is not None:
                shape.close()
            if "locked" in region and type(region["locked"]) is not bool:
                raise ValueError("Region locked flags must be booleans")
            total_regions += 1
            if total_regions > texture_atlas.MAX_REGIONS:
                raise ValueError("Too many regions across source images")
            region_pixels = (box[2] - box[0]) * (box[3] - box[1])
            total_region_pixels += region_pixels
            if total_region_pixels > MAX_TOTAL_REGION_PIXELS:
                raise ValueError("Regions exceed the total pixel working limit")
            records.append((region, box))
            if not region.get("locked", False):
                sample_bounds.append(box)
        if sample_bounds:
            bx0 = min(box[0] for box in sample_bounds)
            by0 = min(box[1] for box in sample_bounds)
            bx1 = max(box[2] for box in sample_bounds)
            by1 = max(box[3] for box in sample_bounds)
            sample_pixels = (bx1 - bx0) * (by1 - by0)
            total_sample_pixels += sample_pixels
            if total_sample_pixels > MAX_TOTAL_SAMPLE_PIXELS:
                raise ValueError("Material sampling exceeds the pixel working limit")
            sample_box = (bx0, by0, bx1, by1)
        else:
            sample_box = None
        prepared[image_id] = (records, sample_box)

    tile = None
    fit_bounds = None
    tile_pixels = None
    results = {}
    try:
        with closing(material.convert("RGBA")) as material_rgba:
            if repeat:
                tile_size = (
                    max(1, round(material_rgba.width * scale)),
                    max(1, round(material_rgba.height * scale)),
                )
                if tile_size[0] * tile_size[1] > texture_atlas.MAX_ATLAS_PIXELS:
                    raise ValueError("Scaled material tile exceeds the pixel working limit")
                tile = material_rgba.resize(tile_size, Image.Resampling.LANCZOS)
            elif fit_mode == "contain":
                with closing(ImageOps.contain(
                    material_rgba, plane_size, method=Image.Resampling.LANCZOS
                )) as fitted:
                    contained_size = fitted.size
                tile = Image.new("RGBA", plane_size, (0, 0, 0, 0))
                with closing(material_rgba.resize(
                    contained_size, Image.Resampling.LANCZOS
                )) as contained:
                    fit_bounds = (
                        (plane_size[0] - contained_size[0]) // 2,
                        (plane_size[1] - contained_size[1]) // 2,
                        (plane_size[0] + contained_size[0]) // 2,
                        (plane_size[1] + contained_size[1]) // 2,
                    )
                    tile.paste(contained, fit_bounds[:2])
            elif fit_mode == "stretch":
                tile = material_rgba.resize(plane_size, Image.Resampling.LANCZOS)
            else:
                tile = ImageOps.fit(
                    material_rgba, plane_size, method=Image.Resampling.LANCZOS,
                    centering=(0.5, 0.5),
                )
        if tile.width * tile.height > texture_atlas.MAX_ATLAS_PIXELS:
            raise ValueError("Scaled material tile exceeds the pixel working limit")
        tile_pixels = np.asarray(tile, dtype=np.uint8)

        for image_id in image_ids:
            records, sample_box = prepared[image_id]
            with closing(images[image_id].convert("RGBA")) as source:
                output = source.copy()
            results[image_id] = output
            if sample_box is None:
                continue
            source = output

            source_width, source_height = image_sizes[image_id]
            unlocked = Image.new("L", (source_width, source_height), 0)
            locked = Image.new("L", (source_width, source_height), 0)
            try:
                for region, box in records:
                    target = locked if region.get("locked", False) else unlocked
                    shape = texture_atlas._region_shape_mask(
                        (region["width"], region["height"]), region
                    )
                    try:
                        if shape is None:
                            ImageDraw.Draw(target).rectangle(
                                (box[0], box[1], box[2] - 1, box[3] - 1), fill=255
                            )
                        else:
                            target.paste(255, box[:2], shape)
                    finally:
                        if shape is not None:
                            shape.close()
                with closing(source.getchannel("A")) as alpha:
                    with closing(alpha.point(lambda value: 255 if value else 0)) as visible:
                        allowed = ImageChops.multiply(unlocked, visible)
                try:
                    if protected is not None and image_id in protected:
                        with closing(protected[image_id].convert("L")) as protection:
                            with closing(protection.point(
                                lambda value: 255 if value else 0
                            )) as protected_pixels:
                                with closing(ImageOps.invert(protected_pixels)) as unprotected:
                                    next_allowed = ImageChops.multiply(allowed, unprotected)
                        allowed.close()
                        allowed = next_allowed
                    with closing(ImageOps.invert(locked)) as unlocked_pixels:
                        next_allowed = ImageChops.multiply(allowed, unlocked_pixels)
                    allowed.close()
                    allowed = next_allowed
                    bx0, by0, bx1, by1 = sample_box
                    with closing(allowed.crop(sample_box)) as active:
                        if active.getbbox() is None:
                            continue
                        image_origin = normalized_origins[image_id]
                        coordinate_origin = (
                            image_origin[0] - min_x + bx0,
                            image_origin[1] - min_y + by0,
                        )
                        if fit_bounds is not None:
                            fit_mask = Image.new("L", active.size, 0)
                            try:
                                fit_x0 = max(coordinate_origin[0], fit_bounds[0])
                                fit_y0 = max(coordinate_origin[1], fit_bounds[1])
                                fit_x1 = min(
                                    coordinate_origin[0] + active.width, fit_bounds[2]
                                )
                                fit_y1 = min(
                                    coordinate_origin[1] + active.height, fit_bounds[3]
                                )
                                if fit_x0 < fit_x1 and fit_y0 < fit_y1:
                                    ImageDraw.Draw(fit_mask).rectangle(
                                        (
                                            fit_x0 - coordinate_origin[0],
                                            fit_y0 - coordinate_origin[1],
                                            fit_x1 - coordinate_origin[0] - 1,
                                            fit_y1 - coordinate_origin[1] - 1,
                                        ),
                                        fill=255,
                                    )
                                with closing(ImageChops.multiply(active, fit_mask)) as fitted:
                                    active.paste(fitted)
                            finally:
                                fit_mask.close()
                            if active.getbbox() is None:
                                continue
                        mapped = texture_atlas._material_map(
                            (bx1 - bx0, by1 - by0), tile, mapping="planar",
                            angle=rotation + direction, offset=tuple(offset),
                            repeat=repeat, mirror=mirror_axes, variation=variation,
                            repeat_x=repeat_x, repeat_y=repeat_y,
                            perspective_points=None, mesh_triangles=None,
                            bend=tuple(bend), coordinate_origin=coordinate_origin,
                            coordinate_size=plane_size, tile_pixels=tile_pixels,
                        )
                        try:
                            with closing(source.crop(sample_box).convert("RGBA")) as source_crop:
                                with closing(source_crop.convert("RGB")) as source_rgb:
                                    material_rgb = mapped
                                    if preserve_shading:
                                        with closing(ImageOps.grayscale(source_rgb)) as luminance:
                                            with closing(Image.merge(
                                                "RGB", (luminance, luminance, luminance)
                                            )) as shade:
                                                material_rgb = ImageChops.multiply(mapped, shade)
                                    try:
                                        blend_mask = active.point(
                                            lambda value: round(value * opacity)
                                        )
                                        try:
                                            with closing(source_rgb.copy()) as blended:
                                                blended.paste(material_rgb, mask=blend_mask)
                                                with ExitStack() as stack:
                                                    channels = [
                                                        stack.enter_context(closing(channel))
                                                        for channel in blended.split()
                                                    ]
                                                    alpha = stack.enter_context(
                                                        closing(source_crop.getchannel("A"))
                                                    )
                                                    replacement = Image.merge(
                                                        "RGBA", (*channels, alpha)
                                                    )
                                                try:
                                                    output.paste(replacement, (bx0, by0))
                                                finally:
                                                    replacement.close()
                                        finally:
                                            blend_mask.close()
                                    finally:
                                        if material_rgb is not mapped:
                                            material_rgb.close()
                        finally:
                            mapped.close()
                finally:
                    allowed.close()
            finally:
                unlocked.close()
                locked.close()
        return results
    except Exception:
        for result in results.values():
            result.close()
        raise
    finally:
        if tile is not None:
            tile.close()


__all__ = ["apply_continuous_material"]
