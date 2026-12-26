"""Bounded, offline atlas LOD image generation."""
from __future__ import annotations

import re
from pathlib import Path
import uuid

from PIL import Image

from .atomic_output import staged_output_path
from .texture_atlas import MAX_ATLAS_PIXELS, resize_atlas

MAX_TEXTURE_LOD_LEVELS = 8
MAX_TEXTURE_EXPORT_DIMENSION = 16_384
MAX_LOD_OUTPUT_FILES = 512
_TEXTURE_FORMATS = {"PNG": ".png", "TGA": ".tga"}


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


def validate_game_texture_export(
        image: Image.Image, path, *, image_format="PNG",
        max_dimension=MAX_TEXTURE_EXPORT_DIMENSION,
        require_power_of_two=False) -> None:
    """Validate dimensions, alpha-capable format, and matching output suffix."""
    if (not isinstance(image, Image.Image)
            or type(image_format) is not str or image_format not in _TEXTURE_FORMATS
            or type(max_dimension) is not int
            or not 1 <= max_dimension <= MAX_TEXTURE_EXPORT_DIMENSION
            or type(require_power_of_two) is not bool):
        raise ValueError("Invalid game-texture export profile")
    destination = Path(path)
    if (not destination.name or destination.suffix.casefold()
            != _TEXTURE_FORMATS[image_format]):
        raise ValueError("Texture filename extension does not match the selected format")
    if (image.width < 1 or image.height < 1
            or image.width * image.height > MAX_ATLAS_PIXELS
            or image.width > max_dimension or image.height > max_dimension):
        raise ValueError(
            f"Texture dimensions exceed the {max_dimension}-pixel profile limit"
        )
    if require_power_of_two and any(
            dimension & (dimension - 1) for dimension in image.size):
        raise ValueError("Texture dimensions must be powers of two for this profile")
    if "A" not in image.getbands():
        raise ValueError("Texture export must retain an alpha channel")
    if image_format not in ("PNG", "TGA"):
        raise ValueError("Selected texture format cannot preserve alpha")


def build_workspace_lod_export_plan(
        members, output_directory, levels, *, image_format="PNG",
        max_dimension=MAX_TEXTURE_EXPORT_DIMENSION,
        require_power_of_two=False) -> list[dict]:
    """Validate and name a bounded set of per-member LOD outputs before writing."""
    if (type(members) is not list or not members
            or type(levels) is not int
            or not 1 <= levels <= MAX_TEXTURE_LOD_LEVELS):
        raise ValueError("Invalid workspace LOD export request")
    if (type(image_format) is not str or image_format not in _TEXTURE_FORMATS
            or type(max_dimension) is not int
            or not 1 <= max_dimension <= MAX_TEXTURE_EXPORT_DIMENSION
            or type(require_power_of_two) is not bool):
        raise ValueError("Invalid game-texture export profile")
    root = Path(output_directory)
    planned = []
    seen_atlases = set()
    for member in members:
        if (type(member) is not dict
                or set(member) != {"atlas_id", "name", "size"}):
            raise ValueError("Invalid workspace LOD member")
        try:
            identity = uuid.UUID(member["atlas_id"])
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("Invalid workspace atlas identifier") from error
        if str(identity) != member["atlas_id"] or identity in seen_atlases:
            raise ValueError("Duplicate or invalid workspace atlas identifier")
        seen_atlases.add(identity)
        name = member["name"]
        size = member["size"]
        if (type(name) is not str or not name
                or type(size) not in (tuple, list) or len(size) != 2
                or any(type(value) is not int or value < 1 for value in size)
                or size[0] * size[1] > MAX_ATLAS_PIXELS):
            raise ValueError("Invalid workspace atlas dimensions or filename")
        source_stem = Path(name).stem
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", source_stem).strip("._")
        if not safe_stem:
            safe_stem = "atlas"
        previous_size = tuple(size)
        for level in range(1, levels + 1):
            divisor = 2 ** level
            lod_size = (
                max(1, round(size[0] / divisor)),
                max(1, round(size[1] / divisor)),
            )
            if lod_size == previous_size:
                break
            if (lod_size[0] > max_dimension or lod_size[1] > max_dimension):
                raise ValueError(
                    f"LOD{level:02d} for {name} exceeds the "
                    f"{max_dimension}-pixel profile limit"
                )
            if require_power_of_two and any(
                    dimension & (dimension - 1) for dimension in lod_size):
                raise ValueError(
                    f"LOD{level:02d} for {name} is not power-of-two sized"
                )
            path = root / (
                f"{safe_stem}_{str(identity)[:8]}_LOD{level:02d}"
                f"{_TEXTURE_FORMATS[image_format]}"
            )
            planned.append({
                "atlas_id": str(identity), "level": level,
                "size": lod_size, "path": path,
            })
            previous_size = lod_size
            if len(planned) > MAX_LOD_OUTPUT_FILES:
                raise ValueError(
                    f"Workspace LOD export exceeds the {MAX_LOD_OUTPUT_FILES}-file limit"
                )
    paths = [entry["path"] for entry in planned]
    if len(set(paths)) != len(paths):
        raise ValueError("Workspace LOD filenames are not unique")
    if any(path.exists() for path in paths):
        raise FileExistsError(
            "One or more LOD files already exist; choose another folder "
            "or remove the existing variants."
        )
    return planned


def save_texture_variant(image: Image.Image, path, *, image_format="PNG",
                         max_dimension=MAX_TEXTURE_EXPORT_DIMENSION,
                         require_power_of_two=False) -> None:
    """Validate and atomically save one alpha-preserving game-texture copy."""
    validate_game_texture_export(
        image, path, image_format=image_format,
        max_dimension=max_dimension,
        require_power_of_two=require_power_of_two,
    )
    with staged_output_path(path, overwrite=False) as staged:
        image.save(staged, format=image_format)
