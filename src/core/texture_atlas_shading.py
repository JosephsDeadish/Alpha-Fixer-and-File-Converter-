"""Reusable, non-destructive 2D shading primitives for atlas editing."""
from __future__ import annotations

from contextlib import ExitStack

from PIL import Image, ImageChops, ImageOps

MAX_SHADING_PIXELS = 16_777_216
MAX_SHADING_LAYERS = 16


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
    ``mask``. Masks and inputs remain caller-owned; the result is a new image.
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
                or set(layer) - {"kind", "strength", "visible", "mask"}
                or layer.get("kind") not in ("highlight", "shadow")
                or type(layer.get("strength")) is not int
                or not 0 <= layer["strength"] <= 100
                or type(layer.get("visible")) is not bool):
            raise ValueError("Invalid shading layer")
        mask = layer.get("mask")
        if mask is not None and (
                not isinstance(mask, Image.Image)
                or mask.mode != "L" or mask.size != base.size):
            raise ValueError("Shading layer mask must match the atlas")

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
                    color = "white" if layer["kind"] == "highlight" else "black"
                    solid = layer_stack.enter_context(Image.new("RGB", base.size, color))
                    adjusted = layer_stack.enter_context(
                        Image.blend(rgb, solid, layer["strength"] / 100)
                    )
                    mask = allowed
                    if layer.get("mask") is not None:
                        mask = layer_stack.enter_context(
                            ImageChops.multiply(mask, layer["mask"])
                        )
                    composite = layer_stack.enter_context(Image.composite(adjusted, rgb, mask))
                    result.paste(composite, (0, 0), mask=None)
            result.putalpha(alpha)
        return result
    except Exception:
        result.close()
        raise
