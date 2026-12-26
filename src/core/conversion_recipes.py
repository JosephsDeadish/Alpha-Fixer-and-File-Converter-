"""Validation and execution for reusable File Converter recipes."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PIL import Image

from .alpha_processor import (
    apply_channel_operation,
    cleanup_transparent_edges,
    load_image,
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
            placement = step.get("placement", "fit")
            resampling = step.get("resampling", "nearest")
            if (not isinstance(reference, str) or not reference.strip()
                    or len(reference) > _MAX_REFERENCE_PATH_LENGTH
                    or not isinstance(placement, str)
                    or placement not in {"fit", "fill", "stretch", "native"}
                    or not isinstance(resampling, str)
                    or resampling not in {"nearest", "smooth"}):
                raise ValueError(f"Recipe step {index + 1} has invalid alpha-transfer settings.")
            normalized.append({
                "operation": operation,
                "reference_path": reference.strip(),
                "placement": placement,
                "resampling": resampling,
            })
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
        if step["operation"] == "channel" and step["target"] == "A":
            return True
    return False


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
                reference_path = Path(step["reference_path"]).expanduser()
                with load_image(str(reference_path), pixel_limit=64_000_000) as reference:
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
