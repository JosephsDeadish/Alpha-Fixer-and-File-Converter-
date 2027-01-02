"""Validation and execution for reusable File Converter recipes."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PIL import Image

from .alpha_processor import (
    apply_channel_operation,
    cleanup_transparent_edges,
    load_image,
    plan_alpha_folder_transfer,
    prepare_reference_alpha,
)
from .file_converter import SUPPORTED_OUTPUT_FORMATS

_MAX_RECIPE_STEPS = 16
_MAX_REFERENCE_PATH_LENGTH = 4096
_RESAMPLING = {
    "nearest": Image.Resampling.NEAREST,
    "bilinear": Image.Resampling.BILINEAR,
    "bicubic": Image.Resampling.BICUBIC,
    "lanczos": Image.Resampling.LANCZOS,
}


def validate_recipe(recipe: object) -> dict:
    """Return a normalized recipe or raise ``ValueError`` for invalid data."""
    if not isinstance(recipe, dict):
        raise ValueError("A recipe must be a JSON object.")
    name = recipe.get("name", "Untitled recipe")
    steps = recipe.get("steps")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("Recipe names must contain 1–80 characters.")
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_RECIPE_STEPS:
        raise ValueError(f"Recipes must contain 1–{_MAX_RECIPE_STEPS} steps.")

    normalized = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"Recipe step {index + 1} must be an object.")
        operation = step.get("operation")
        if operation == "resize":
            width, height = step.get("width"), step.get("height")
            if (type(width) is not int or type(height) is not int
                    or not 1 <= width <= 65535 or not 1 <= height <= 65535
                    or width * height > 64_000_000):
                raise ValueError(f"Recipe step {index + 1} has invalid resize dimensions.")
            resampling = step.get("resampling", "lanczos")
            if not isinstance(resampling, str) or resampling not in _RESAMPLING:
                raise ValueError(f"Recipe step {index + 1} has invalid resampling.")
            normalized.append({
                "operation": operation, "width": width, "height": height,
                "resampling": resampling,
            })
        elif operation == "alpha_transfer":
            reference = step.get("reference_path")
            folder = step.get("reference_folder")
            placement = step.get("placement", "fit")
            resampling = step.get("resampling", "nearest")
            if ((reference is None) == (folder is None)
                    or not isinstance(reference if reference is not None else folder, str)
                    or not (reference if reference is not None else folder).strip()
                    or len(reference if reference is not None else folder) > _MAX_REFERENCE_PATH_LENGTH
                    or not isinstance(placement, str)
                    or placement not in {"fit", "fill", "stretch", "native"}
                    or not isinstance(resampling, str)
                    or resampling not in {"nearest", "smooth"}):
                raise ValueError(f"Recipe step {index + 1} has invalid alpha-transfer settings.")
            normalized_step = {
                "operation": operation,
                "placement": placement,
                "resampling": resampling,
            }
            if reference is not None:
                normalized_step["reference_path"] = reference.strip()
            else:
                normalized_step["reference_folder"] = folder.strip()
            normalized.append(normalized_step)
        elif operation == "channel":
            source, target = step.get("source"), step.get("target")
            channel_operation = step.get("channel_operation", "copy")
            if (not isinstance(source, str) or source not in {"R", "G", "B", "A"}
                    or not isinstance(target, str) or target not in {"R", "G", "B", "A"}
                    or not isinstance(channel_operation, str)
                    or channel_operation not in {"copy", "swap"}
                    or (channel_operation == "swap" and source == target)):
                raise ValueError(f"Recipe step {index + 1} has invalid channel settings.")
            normalized.append({
                "operation": operation, "source": source, "target": target,
                "channel_operation": channel_operation,
            })
        elif operation == "edge_cleanup":
            radius = step.get("radius", 4)
            threshold = step.get("alpha_threshold", 0)
            if (type(radius) is not int or not 1 <= radius <= 64
                    or type(threshold) is not int or not 0 <= threshold <= 254):
                raise ValueError(f"Recipe step {index + 1} has invalid edge-cleanup settings.")
            normalized.append({
                "operation": operation, "radius": radius,
                "alpha_threshold": threshold,
            })
        elif operation == "convert":
            target_format = step.get("format")
            if (not isinstance(target_format, str)
                    or target_format not in SUPPORTED_OUTPUT_FORMATS):
                raise ValueError(f"Recipe step {index + 1} has an unsupported output format.")
            if index != len(steps) - 1:
                raise ValueError("Format conversion must be the final recipe step.")
            normalized.append({"operation": operation, "format": target_format})
        else:
            raise ValueError(f"Recipe step {index + 1} has an unknown operation.")

    return {"name": name.strip(), "steps": normalized}


def recipe_target_format(recipe: dict, fallback: str) -> str:
    """Return the recipe's final format, or the Converter selection."""
    normalized = validate_recipe(recipe)
    final_step = normalized["steps"][-1]
    return final_step["format"] if final_step["operation"] == "convert" else fallback


def recipe_may_add_alpha(recipe: dict) -> bool:
    """Whether recipe steps may create non-opaque pixels in the alpha channel."""
    for step in validate_recipe(recipe)["steps"]:
        if step["operation"] == "alpha_transfer":
            return True
        if step["operation"] == "channel" and (
            step["target"] == "A"
            or (step["channel_operation"] == "swap" and step["source"] == "A")
        ):
            return True
    return False


def resolve_folder_references(recipe: dict, source_root: str, sources: list[str]) -> dict[str, dict]:
    """Resolve folder references for selected files; reject ambiguous or missing matches."""
    normalized = validate_recipe(recipe)
    root = Path(source_root).resolve()
    paths = {source: Path(source).resolve() for source in sources}
    if any(not path.is_relative_to(root) for path in paths.values()):
        raise ValueError("Every selected source must be inside the chosen source folder.")
    resolved = {source: deepcopy(normalized) for source in sources}
    for index, step in enumerate(normalized["steps"]):
        if step["operation"] != "alpha_transfer" or "reference_folder" not in step:
            continue
        _, _, pairs, ambiguous, _ = plan_alpha_folder_transfer(step["reference_folder"], root)
        matches = {replacement.resolve(): original for original, replacement, _ in pairs}
        ambiguous_paths = {replacement.resolve() for replacement, _ in ambiguous}
        for source, path in paths.items():
            if path in ambiguous_paths:
                raise ValueError(f"Ambiguous alpha reference for {source}.")
            if path not in matches:
                raise ValueError(f"No alpha reference found for {source}.")
            resolved_step = resolved[source]["steps"][index]
            del resolved_step["reference_folder"]
            resolved_step["reference_path"] = str(matches[path])
    return resolved


def _load_alpha_reference(path: Path) -> Image.Image:
    """Keep normal image modes for luminance masks while retaining specialized loaders."""
    if path.suffix.lower() in {".dds", ".tim", ".xnb", ".svg", ".svgz"}:
        image = load_image(str(path), pixel_limit=64_000_000)
        if image.width * image.height > 64_000_000:
            image.close()
            raise ValueError("Alpha reference exceeds the 64 megapixel limit.")
        return image
    from .file_converter import _load_image_pixels, _normalize_image_orientation

    image = Image.open(path)
    try:
        if image.width * image.height > 64_000_000:
            raise ValueError("Alpha reference exceeds the 64 megapixel limit.")
        _load_image_pixels(image)
        _normalize_image_orientation(image)
        return image
    except Exception:
        image.close()
        raise


def apply_recipe(image: Image.Image, recipe: dict) -> Image.Image:
    """Apply ordered pixel operations and return a detached result image."""
    steps = validate_recipe(recipe)["steps"]
    current = image.copy()
    try:
        for step in steps:
            operation = step["operation"]
            if operation == "resize":
                resized = current.resize(
                    (step["width"], step["height"]),
                    _RESAMPLING[step["resampling"]],
                )
                current.close()
                current = resized
            elif operation == "alpha_transfer":
                if "reference_folder" in step:
                    raise ValueError("Folder alpha references must be reviewed and resolved before conversion.")
                reference_path = Path(step["reference_path"]).expanduser()
                with _load_alpha_reference(reference_path) as reference:
                    alpha = prepare_reference_alpha(
                        reference,
                        current.size,
                        resampling=step["resampling"],
                        placement=step["placement"],
                    )
                transferred = current.convert("RGBA")
                try:
                    transferred.putalpha(alpha)
                except Exception:
                    transferred.close()
                    raise
                finally:
                    alpha.close()
                current.close()
                current = transferred
            elif operation == "channel":
                processed = apply_channel_operation(
                    current,
                    step["source"],
                    step["target"],
                    operation=step["channel_operation"],
                )
                current.close()
                current = processed
            elif operation == "edge_cleanup":
                processed = cleanup_transparent_edges(
                    current,
                    radius=step["radius"],
                    alpha_threshold=step["alpha_threshold"],
                )
                current.close()
                current = processed
        return current
    except Exception:
        current.close()
        raise


def copy_recipe(recipe: dict) -> dict:
    """Return an isolated normalized copy for settings and UI callers."""
    return deepcopy(validate_recipe(recipe))
