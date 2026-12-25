"""Bounded, offline atlas LOD image generation."""
from __future__ import annotations

from PIL import Image

from .texture_atlas import MAX_ATLAS_PIXELS, resize_atlas

MAX_TEXTURE_LOD_LEVELS = 8


def generate_texture_lod_variants(
        image: Image.Image, levels: int = 4) -> list[tuple[int, Image.Image]]:
    """Create proportionally scaled atlas copies at synchronized power-of-two LODs.

    Alpha uses the atlas resizer's nearest-neighbor path, so cutout coverage
    stays crisp. Each returned image is owned by the caller; ``image`` is never
    modified.
    """
    if (not isinstance(image, Image.Image)
            or image.width < 1 or image.height < 1
            or image.width * image.height > MAX_ATLAS_PIXELS
            or type(levels) is not int or not 1 <= levels <= MAX_TEXTURE_LOD_LEVELS):
        raise ValueError("Invalid texture LOD generation request")

    result = []
    previous_size = image.size
    try:
        for level in range(1, levels + 1):
            divisor = 2 ** level
            size = (
                max(1, round(image.width / divisor)),
                max(1, round(image.height / divisor)),
            )
            if size == previous_size:
                break
            variant, _ = resize_atlas(image, [], size, resampling="smooth")
            result.append((level, variant))
            previous_size = size
    except BaseException:
        for _level, variant in result:
            variant.close()
        raise
    return result
