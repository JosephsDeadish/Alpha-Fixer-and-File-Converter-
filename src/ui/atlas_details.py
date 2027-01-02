"""Bounded, embedded image layers for the atlas Details workspace."""
from __future__ import annotations

import base64
import binascii
import copy
from contextlib import ExitStack
import hashlib
import io
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from ..core.alpha_processor import load_image
from ..core.atlas_processing import check_cancelled, iter_tiles
from ..core.atlas_document import TileDocument
from ..core.atlas_protection import build_locked_region_mask
from ..core.texture_atlas import (
    MAX_ATLAS_PIXELS, MESH_MAX_PIXEL_TESTS, build_silhouette_mapping_triangles,
    silhouette_contour_vertices, validate_material_sampling_mesh,
    _region_shape_mask,
)
from ..core.texture_atlas_shading import render_shading_layers

MAX_LAYERS = 16
MAX_LAYER_PIXELS = 1_000_000
MAX_RENDER_PIXELS = 4_000_000
MAX_EMBEDDED_BYTES = 8 * 1024 * 1024
BLEND_MODES = {"normal", "multiply", "screen", "add"}
MAX_DETAIL_BRUSH_MAP_TESTS = 1_000_000


def _finite_number(value):
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _decode(layer):
    try:
        raw = base64.b64decode(layer["png"], validate=True)
        if len(raw) > MAX_EMBEDDED_BYTES:
            raise ValueError("Detail image is too large")
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != "PNG" or getattr(image, "n_frames", 1) != 1
                    or image.width < 1 or image.height < 1
                    or image.width * image.height > MAX_LAYER_PIXELS):
                raise ValueError("Invalid detail image dimensions or format")
            image.load()
            return image.convert("RGBA")
    except (KeyError, TypeError, binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded detail image") from error


def _decode_mask(layer, size):
    encoded = layer["mask_png"]
    if not encoded:
        return Image.new("L", size, 255)
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > MAX_EMBEDDED_BYTES:
            raise ValueError("Detail mask is too large")
        with Image.open(io.BytesIO(raw)) as image:
            if (image.format != "PNG" or getattr(image, "n_frames", 1) != 1
                    or image.size != size):
                raise ValueError("Invalid detail mask dimensions or format")
            image.load()
            return image.convert("L")
    except (TypeError, binascii.Error, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid embedded detail mask") from error


def _encode_png(image):
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")


def validate_layers(layers):
    if type(layers) is not list or len(layers) > MAX_LAYERS:
        raise ValueError("Invalid or oversized detail layer list")
    total = 0
    legacy = {"name", "png", "visible", "opacity", "x", "y", "scale", "rotation"}
    intermediate = legacy | {"mask_png", "blend_mode"}
    sampled = intermediate | {
        "match_strength", "match_color", "feather",
    }
    extended = sampled | {
        "match_contrast", "match_lighting", "match_grain", "match_profile",
    }
    extended_conform = extended | {"conform"}
    legacy_conform = legacy | {"conform"}
    for layer in layers:
        if type(layer) is not dict or set(layer) - {"brightness", "warmth"} not in (
            legacy, intermediate, sampled, extended, extended_conform,
            legacy_conform,
        ):
            raise ValueError("Invalid detail layer fields")
        layer.setdefault("mask_png", "")
        layer.setdefault("blend_mode", "normal")
        layer.setdefault("match_strength", 0)
        layer.setdefault("match_color", None)
        layer.setdefault("feather", 0)
        layer.setdefault("match_contrast", 0)
        layer.setdefault("match_lighting", 0)
        layer.setdefault("match_grain", 0)
        layer.setdefault("match_profile", None)
        layer.setdefault("conform", None)
        layer.setdefault("brightness", 0)
        layer.setdefault("warmth", 0)
        if (type(layer["name"]) is not str or not 1 <= len(layer["name"]) <= 256
                or type(layer["png"]) is not str or type(layer["mask_png"]) is not str
                or type(layer["blend_mode"]) is not str or layer["blend_mode"] not in BLEND_MODES
                or type(layer["visible"]) is not bool):
            raise ValueError("Invalid detail layer properties")
        for key, lower, upper in (("opacity", 0, 100), ("x", -32768, 32768),
                                  ("y", -32768, 32768), ("scale", 1, 400),
                                  ("rotation", -180, 180), ("match_strength", 0, 100),
                                  ("feather", 0, 32), ("match_contrast", 0, 100),
                                  ("match_lighting", 0, 100), ("match_grain", 0, 100),
                                  ("brightness", -100, 100), ("warmth", -100, 100)):
            if type(layer[key]) is not int or not lower <= layer[key] <= upper:
                raise ValueError(f"Invalid detail {key}")
        target = layer["match_color"]
        if target is not None and (
            type(target) is not list or len(target) != 3
            or any(type(channel) is not int or not 0 <= channel <= 255 for channel in target)
        ):
            raise ValueError("Invalid detail match color")
        profile = layer["match_profile"]
        if profile is not None:
            if type(profile) is not dict or set(profile) != {
                "color", "luminance_std", "gradient_rgb", "grain_std",
            }:
                raise ValueError("Invalid material match profile fields")
            if (type(profile["color"]) is not list or len(profile["color"]) != 3
                    or any(type(value) is not int or not 0 <= value <= 255 for value in profile["color"])):
                raise ValueError("Invalid material profile color")
            if (type(profile["luminance_std"]) is not int
                    or not 0 <= profile["luminance_std"] <= 128
                    or type(profile["grain_std"]) is not int
                    or not 0 <= profile["grain_std"] <= 128):
                raise ValueError("Invalid material profile statistics")
            gradient = profile["gradient_rgb"]
            if (type(gradient) is not list or len(gradient) != 3
                    or any(type(pair) is not list or len(pair) != 2
                           or any(type(value) not in (int, float) or not math.isfinite(value)
                                  or not -128 <= value <= 128 for value in pair)
                           for pair in gradient)):
                raise ValueError("Invalid material profile lighting gradient")
        conform = layer["conform"]
        if conform is not None:
            if (type(conform) is dict and set(conform) == {
                "region_index", "region_signature", "rows", "columns",
                "mesh_points", "contour_points",
            }):
                conform["interior_points"] = []
            if type(conform) is not dict or set(conform) != {
                "region_index", "region_signature", "rows", "columns",
                "mesh_points", "contour_points", "interior_points",
            }:
                raise ValueError("Invalid detail conformation settings")
            if type(conform["region_index"]) is not int or not 0 <= conform["region_index"] < 4096:
                raise ValueError("Invalid detail conformation region")
            signature = conform["region_signature"]
            if (type(signature) is not str or len(signature) != 64
                    or any(char not in "0123456789abcdef" for char in signature)):
                raise ValueError("Invalid detail conformation region signature")
            if (type(conform["rows"]) is not int or not 2 <= conform["rows"] <= 16
                    or type(conform["columns"]) is not int or not 2 <= conform["columns"] <= 16):
                raise ValueError("Invalid detail conformation mesh dimensions")
            validate_material_sampling_mesh(
                conform["mesh_points"], conform["rows"], conform["columns"]
            )
            if (type(conform["contour_points"]) is not list
                    or len(conform["contour_points"]) > 256):
                raise ValueError("Invalid detail contour mapping handles")
            for entry in conform["contour_points"]:
                if (type(entry) is not list or len(entry) != 4
                        or any(type(value) is not int for value in entry[:2])
                        or any(type(value) not in (int, float) or not math.isfinite(value)
                               or not 0 <= value <= 1 for value in entry[2:])):
                    raise ValueError("Invalid detail contour mapping handle")
            if (type(conform["interior_points"]) is not list
                    or len(conform["interior_points"]) > 256):
                raise ValueError("Invalid detail interior mapping handles")
            for entry in conform["interior_points"]:
                if (type(entry) is not list or len(entry) not in (4, 5)
                        or any(type(value) not in (int, float) or isinstance(value, bool)
                               or not _finite_number(value) for value in entry)
                        or not 0 < entry[0] < 1_000_000
                        or not 0 < entry[1] < 1_000_000
                        or not 0 <= entry[2] <= 1 or not 0 <= entry[3] <= 1
                        or (len(entry) == 5 and entry[4] < 0)):
                    raise ValueError("Invalid detail interior mapping handle")
        total += len(layer["png"]) + len(layer["mask_png"])
        if total > (MAX_EMBEDDED_BYTES * 4 // 3 + 4):
            raise ValueError("Detail images exceed the embedded size limit")
        with _decode(layer) as image:
            _transformed_size(image.size, layer)
            with _decode_mask(layer, image.size):
                pass
    return layers


def resize_layers(layers, scale_x, scale_y, regions, original_regions):
    """Scale embedded detail artwork and canvas positions with an atlas."""
    if (not math.isfinite(scale_x) or not math.isfinite(scale_y)
            or scale_x <= 0 or scale_y <= 0):
        raise ValueError("Invalid detail resize scale")
    result = copy.deepcopy(layers)
    try:
        for layer in result:
            with _decode(layer) as source:
                width = max(1, round(source.width * scale_x))
                height = max(1, round(source.height * scale_y))
                if width * height > MAX_LAYER_PIXELS:
                    raise ValueError("Resized detail image exceeds its working limit")
                rgba = source.convert("RGBA")
                try:
                    rgb = rgba.convert("RGB")
                    alpha = rgba.getchannel("A")
                    try:
                        resized_rgb = rgb.resize((width, height), Image.Resampling.LANCZOS)
                        resized_alpha = alpha.resize(
                            (width, height), Image.Resampling.NEAREST
                        )
                        try:
                            channels = resized_rgb.split()
                            try:
                                resized = Image.merge(
                                    "RGBA", (*channels, resized_alpha)
                                )
                            finally:
                                for channel in channels:
                                    channel.close()
                        finally:
                            resized_rgb.close()
                            resized_alpha.close()
                    finally:
                        rgb.close()
                        alpha.close()
                finally:
                    rgba.close()
                try:
                    with io.BytesIO() as buffer:
                        resized.save(buffer, format="PNG")
                        layer["png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
                finally:
                    resized.close()
                if layer["mask_png"]:
                    with _decode_mask(layer, source.size) as mask:
                        resized_mask = mask.resize(
                            (width, height), Image.Resampling.NEAREST
                        )
                        try:
                            with io.BytesIO() as buffer:
                                resized_mask.save(buffer, format="PNG")
                                layer["mask_png"] = base64.b64encode(
                                    buffer.getvalue()
                                ).decode("ascii")
                        finally:
                            resized_mask.close()
            layer["x"] = round(layer["x"] * scale_x)
            layer["y"] = round(layer["y"] * scale_y)
            conform = layer.get("conform")
            if conform is not None:
                index = conform["region_index"]
                if index >= len(regions):
                    raise ValueError("Detail conformation references a missing region")
                region = regions[index]
                conform["region_signature"] = region_signature(region)
                if conform["contour_points"]:
                    vertices = set(silhouette_contour_vertices(region))
                    original_region = original_regions[index]
                    mapped = []
                    for x, y, u, v in conform["contour_points"]:
                        point = (
                            round(x * max(0, region["width"] - 1)
                                  / max(1, original_region["width"] - 1)),
                            round(y * max(0, region["height"] - 1)
                                  / max(1, original_region["height"] - 1)),
                        )
                        if vertices:
                            point = min(
                                vertices,
                                key=lambda candidate: (
                                    (candidate[0] - point[0]) ** 2
                                    + (candidate[1] - point[1]) ** 2
                                ),
                            )
                        mapped.append([point[0], point[1], u, v])
                    conform["contour_points"] = mapped
        validate_layers(result)
        return result
    except Exception:
        raise


def _transformed_size(size, layer):
    width = max(1, round(size[0] * layer["scale"] / 100))
    height = max(1, round(size[1] * layer["scale"] / 100))
    angle = math.radians(layer["rotation"])
    # Pillow's expanded rotation rounds each side independently.
    rotated_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle))) + 2
    rotated_height = math.ceil(abs(height * math.cos(angle)) + abs(width * math.sin(angle))) + 2
    if (width * height > MAX_RENDER_PIXELS
            or rotated_width * rotated_height > MAX_RENDER_PIXELS):
        raise ValueError("Scaled or rotated detail exceeds the working limit")
    return width, height


def _rotated_points_to_detail(points, layer, source_size):
    with _decode(layer) as image:
        scaled_width, scaled_height = _transformed_size(image.size, layer)
        angle = math.radians(layer["rotation"])
        a, b = round(math.cos(angle), 15), round(math.sin(angle), 15)
        d, e = round(-math.sin(angle), 15), round(math.cos(angle), 15)
        center_x, center_y = scaled_width / 2, scaled_height / 2
        c = -a * center_x - b * center_y + center_x
        f = -d * center_x - e * center_y + center_y
        corners = [
            (a * x + b * y + c, d * x + e * y + f)
            for x, y in (
                (0, 0), (scaled_width, 0),
                (scaled_width, scaled_height), (0, scaled_height),
            )
        ]
        left = math.floor(min(point[0] for point in corners))
        top = math.floor(min(point[1] for point in corners))
        rotated_width = math.ceil(max(point[0] for point in corners)) - left
        rotated_height = math.ceil(max(point[1] for point in corners)) - top
        translate_x = -(rotated_width - scaled_width) / 2
        translate_y = -(rotated_height - scaled_height) / 2
        c += a * translate_x + b * translate_y
        f += d * translate_x + e * translate_y
        source_width, source_height = source_size
    mapped = []
    for point in points:
        output_x = point[0] + 0.5
        output_y = point[1] + 0.5
        scaled_x = a * output_x + b * output_y + c
        scaled_y = d * output_x + e * output_y + f
        mapped.append((
            float(scaled_x * source_width / scaled_width - 0.5),
            float(scaled_y * source_height / scaled_height - 0.5),
        ))
    return mapped


def map_atlas_points_to_detail(points, layer, regions=None):
    """Map atlas-canvas points through the layer mesh to embedded image pixels."""
    if type(points) not in (list, tuple) or not 1 <= len(points) <= 4096:
        raise ValueError("A Details brush stroke must contain 1–4096 points")
    normalized = []
    for point in points:
        if (type(point) not in (tuple, list) or len(point) != 2
                or any(type(value) not in (int, float) or isinstance(value, bool)
                       or not math.isfinite(value) for value in point)):
            raise ValueError("Invalid atlas brush point")
        normalized.append((float(point[0]), float(point[1])))
    with _decode(layer) as image:
        source_size = image.size
    conform = layer["conform"]
    if conform is None:
        rotated_points = [
            (x - layer["x"], y - layer["y"]) for x, y in normalized
        ]
        return _rotated_points_to_detail(rotated_points, layer, source_size)
    mapped_uvs = map_atlas_points_to_uv(normalized, layer, regions)
    region = regions[conform["region_index"]]
    width, height = region["width"], region["height"]
    rotated_points = [
        (
            float(u * (width - 1) - (layer["x"] - region["x"])),
            float(v * (height - 1) - (layer["y"] - region["y"])),
        )
        for u, v in mapped_uvs
    ]
    return _rotated_points_to_detail(rotated_points, layer, source_size)


def map_atlas_points_to_uv(points, layer, regions):
    """Map atlas points to normalized saved-mesh UVs without changing the mesh."""
    if type(points) not in (list, tuple) or not 1 <= len(points) <= 4096:
        raise ValueError("A Details mapping must contain 1–4096 points")
    normalized = []
    for point in points:
        if (type(point) not in (tuple, list) or len(point) != 2
                or any(type(value) not in (int, float) or isinstance(value, bool)
                       or not math.isfinite(value) for value in point)):
            raise ValueError("Invalid atlas mapping point")
        normalized.append((float(point[0]), float(point[1])))
    conform = layer.get("conform")
    if type(conform) is not dict:
        raise ValueError("Details layer has no saved mesh association")
    region_index = conform["region_index"]
    if (type(region_index) is not int or type(regions) not in (list, tuple)
            or not 0 <= region_index < len(regions)):
        raise ValueError("Conformed Details mesh region is unavailable")
    region = regions[region_index]
    if region_signature(region) != conform["region_signature"]:
        raise ValueError("Conformed Details region changed; update its mesh association")
    width, height = region["width"], region["height"]
    triangles = build_silhouette_mapping_triangles(
        region, conform["mesh_points"], conform["rows"], conform["columns"],
        conform["contour_points"], conform["interior_points"],
    )
    if (width * height * len(triangles) > MESH_MAX_PIXEL_TESTS
            or len(normalized) * len(triangles) > MAX_DETAIL_BRUSH_MAP_TESTS):
        raise ValueError("Conformed Details mapping exceeds its mesh work limit")
    mapped_points = []
    for atlas_x, atlas_y in normalized:
        local_x, local_y = atlas_x - region["x"], atlas_y - region["y"]
        mapped_uv = None
        for destination, uv, _determinant in triangles:
            vertices = np.asarray(destination, dtype=np.float64) * np.asarray(
                [width - 1, height - 1], dtype=np.float64
            )
            a, b, c = vertices
            min_x, max_x = np.min(vertices[:, 0]), np.max(vertices[:, 0])
            min_y, max_y = np.min(vertices[:, 1]), np.max(vertices[:, 1])
            if (local_x < min_x - 1e-8 or local_x > max_x + 1e-8
                    or local_y < min_y - 1e-8 or local_y > max_y + 1e-8):
                continue
            determinant = (
                (b[0] - a[0]) * (c[1] - a[1])
                - (b[1] - a[1]) * (c[0] - a[0])
            )
            if abs(determinant) < 1e-12:
                continue
            wb = (
                (local_x - a[0]) * (c[1] - a[1])
                - (local_y - a[1]) * (c[0] - a[0])
            ) / determinant
            wc = (
                (b[0] - a[0]) * (local_y - a[1])
                - (b[1] - a[1]) * (local_x - a[0])
            ) / determinant
            if wb >= -1e-8 and wc >= -1e-8 and wb + wc <= 1 + 1e-8:
                uv = np.asarray(uv, dtype=np.float64)
                mapped_uv = (
                    uv[0] + wb * (uv[1] - uv[0])
                    + wc * (uv[2] - uv[0])
                )
                break
        if mapped_uv is None:
            raise ValueError("Point is outside the conformed Details mesh")
        mapped_points.append((float(mapped_uv[0]), float(mapped_uv[1])))
    return mapped_points


def import_layer(path):
    with Image.open(path) as probe:
        if (probe.width < 1 or probe.height < 1
                or probe.width * probe.height > MAX_LAYER_PIXELS
                or getattr(probe, "n_frames", 1) != 1):
            raise ValueError("Detail image exceeds the size limit or has multiple frames")
    with load_image(path, pixel_limit=MAX_LAYER_PIXELS) as image:
        with io.BytesIO() as buffer:
            with image.convert("RGBA") as rgba:
                rgba.save(buffer, format="PNG")
            raw = buffer.getvalue()
    layer = {"name": Path(path).name[:256] or "Detail", "png": base64.b64encode(raw).decode("ascii"),
             "mask_png": "", "blend_mode": "normal", "visible": True, "opacity": 100,
             "x": 0, "y": 0, "scale": 100, "rotation": 0,
             "match_strength": 0, "match_color": None, "feather": 0,
             "match_contrast": 0, "match_lighting": 0, "match_grain": 0,
             "match_profile": None, "conform": None, "brightness": 0, "warmth": 0}
    validate_layers([layer])
    return layer


def import_layer_mask(path, layer):
    with _decode(layer) as detail:
        size = detail.size
    with Image.open(path) as image:
        if (image.width < 1 or image.height < 1 or image.width * image.height > MAX_LAYER_PIXELS
                or getattr(image, "n_frames", 1) != 1):
            raise ValueError("Detail mask exceeds the size limit or has multiple frames")
        with ImageOps.grayscale(image) as mask:
            with mask.resize(size, Image.Resampling.LANCZOS) as normalized:
                with io.BytesIO() as buffer:
                    normalized.save(buffer, format="PNG")
                    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return encoded


def mirror_layer(layer, canvas_width, *, axis_x=None):
    if (type(canvas_width) is not int or canvas_width < 1
            or (axis_x is not None
                and (type(axis_x) not in (int, float)
                     or not math.isfinite(axis_x)
                     or not 0 <= axis_x <= canvas_width))):
        raise ValueError("Invalid detail mirror axis")
    if axis_x is None:
        axis_x = canvas_width / 2
    mirrored = dict(layer)
    with _decode(layer) as image:
        source_size = image.size
        with ImageOps.mirror(image) as flipped:
            with io.BytesIO() as buffer:
                flipped.save(buffer, format="PNG")
                mirrored["png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    if layer["mask_png"]:
        with _decode_mask(layer, source_size) as mask:
            with ImageOps.mirror(mask) as flipped_mask:
                with io.BytesIO() as buffer:
                    flipped_mask.save(buffer, format="PNG")
                    mirrored["mask_png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    if layer["match_profile"] is not None:
        profile = dict(layer["match_profile"])
        profile["gradient_rgb"] = [
            [-pair[0], pair[1]] for pair in profile["gradient_rgb"]
        ]
        mirrored["match_profile"] = profile
    width, height = _transformed_size(source_size, layer)
    angle = math.radians(layer["rotation"])
    rotated_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle)))
    mirrored["x"] = round(2 * axis_x - layer["x"] - rotated_width)
    mirrored["rotation"] = -layer["rotation"]
    mirrored["name"] = layer["name"][:248] + " (mirror)"
    return mirrored


def reframe_layer_to_region(layer, source_region, target_region):
    """Copy a detail layer's visible pixels from one region into another.

    The source is transformed using its saved canvas placement, then fitted to
    the target region. Its mask is combined with the target's actual region
    shape; the target's atlas alpha and protected pixels remain the renderer's
    responsibility.
    """
    width, height = target_region["width"], target_region["height"]
    if width * height > MAX_LAYER_PIXELS:
        raise ValueError("Linked detail target exceeds the layer pixel limit")
    output = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    output_mask = Image.new("L", (width, height), 0)
    try:
        with _decode(layer) as image, _decode_mask(layer, image.size) as mask:
            size = _transformed_size(image.size, layer)
            scaled = image.resize(size, Image.Resampling.LANCZOS)
            scaled_mask = mask.resize(size, Image.Resampling.LANCZOS)
            try:
                rotated = scaled.rotate(
                    -layer["rotation"], resample=Image.Resampling.BICUBIC,
                    expand=True,
                )
                rotated_mask = scaled_mask.rotate(
                    -layer["rotation"], resample=Image.Resampling.LANCZOS,
                    expand=True,
                )
                try:
                    source_left = source_region["x"]
                    source_top = source_region["y"]
                    left = max(source_left, layer["x"], 0)
                    top = max(source_top, layer["y"], 0)
                    right = min(
                        source_region["x"] + source_region["width"],
                        layer["x"] + rotated.width,
                    )
                    bottom = min(
                        source_region["y"] + source_region["height"],
                        layer["y"] + rotated.height,
                    )
                    if right > left and bottom > top:
                        crop_box = (
                            left - layer["x"], top - layer["y"],
                            right - layer["x"], bottom - layer["y"],
                        )
                        with rotated.crop(crop_box) as detail_crop, \
                                rotated_mask.crop(crop_box) as mask_crop:
                            output.paste(
                                detail_crop,
                                (left - source_left, top - source_top),
                            )
                            output_mask.paste(
                                mask_crop,
                                (left - source_left, top - source_top),
                            )
                finally:
                    rotated.close()
                    rotated_mask.close()
            finally:
                scaled.close()
                scaled_mask.close()
        resized = output.resize((width, height), Image.Resampling.LANCZOS)
        resized_mask = output_mask.resize(
            (width, height), Image.Resampling.LANCZOS,
        )
        try:
            shape = _region_shape_mask((width, height), target_region)
            if shape is not None:
                try:
                    constrained = ImageChops.multiply(resized_mask, shape)
                    resized_mask.close()
                    resized_mask = constrained
                finally:
                    shape.close()
            result = copy.deepcopy(layer)
            result.update({
                "png": _encode_png(resized),
                "mask_png": _encode_png(resized_mask),
                "x": target_region["x"], "y": target_region["y"],
                "scale": 100, "rotation": 0, "conform": None,
            })
            validate_layers([result])
            return result
        finally:
            resized.close()
            resized_mask.close()
    finally:
        output.close()
        output_mask.close()


def sample_surrounding_color(base, regions, layer):
    """Return the robust local RGB target for a placed detail."""
    return sample_surrounding_profile(base, regions, layer)["color"]


def fit_reference_to_context(
        reference, base, region, selection_mask, protected_mask=None):
    """Choose a reference crop whose pattern best continues adjacent surface pixels."""
    width, height = region["width"], region["height"]
    x, y = region["x"], region["y"]
    if (width < 1 or height < 1 or x < 0 or y < 0
            or x + width > base.width or y + height > base.height
            or selection_mask.size != (width, height)
            or (protected_mask is not None
                and protected_mask.size != base.size)):
        raise ValueError("Invalid reference reconstruction context")

    baseline = ImageOps.fit(
        reference, (width, height), method=Image.Resampling.LANCZOS,
    )
    try:
        shape = np.asarray(selection_mask, dtype=np.uint8) > 0
        if not np.any(shape):
            return baseline.copy()
        padded = np.pad(shape, 1)
        paired_samples = []
        for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            adjacent_shape = padded[
                1 + dy:1 + dy + height, 1 + dx:1 + dx + width
            ]
            boundary_y, boundary_x = np.nonzero(shape & ~adjacent_shape)
            if not boundary_x.size:
                continue
            context_x = x + boundary_x + dx
            context_y = y + boundary_y + dy
            in_bounds = (
                (context_x >= 0) & (context_x < base.width)
                & (context_y >= 0) & (context_y < base.height)
            )
            boundary_x, boundary_y = boundary_x[in_bounds], boundary_y[in_bounds]
            context_x, context_y = context_x[in_bounds], context_y[in_bounds]
            if not context_x.size:
                continue
            with base.crop((
                    max(0, int(context_x.min())),
                    max(0, int(context_y.min())),
                    min(base.width, int(context_x.max()) + 1),
                    min(base.height, int(context_y.max()) + 1))) as context_crop:
                with context_crop.convert("RGBA") as context_rgba_image:
                    context_rgba = np.asarray(context_rgba_image).copy()
            crop_left = max(0, int(context_x.min()))
            crop_top = max(0, int(context_y.min()))
            context_rgb = context_rgba[
                context_y - crop_top, context_x - crop_left, :3
            ]
            valid = context_rgba[
                context_y - crop_top, context_x - crop_left, 3
            ] > 0
            if protected_mask is not None and np.any(valid):
                with protected_mask.crop((
                        int(context_x.min()), int(context_y.min()),
                        int(context_x.max()) + 1, int(context_y.max()) + 1,
                )) as protected_crop:
                    protected = np.asarray(protected_crop) > 0
                valid &= ~protected[
                    context_y - int(context_y.min()),
                    context_x - int(context_x.min()),
                ]
            boundary_x, boundary_y = boundary_x[valid], boundary_y[valid]
            context_rgb = context_rgb[valid]
            if boundary_x.size > 1024:
                stride = math.ceil(boundary_x.size / 1024)
                boundary_x = boundary_x[::stride]
                boundary_y = boundary_y[::stride]
                context_rgb = context_rgb[::stride]
            if boundary_x.size:
                paired_samples.append((boundary_x, boundary_y, context_rgb))

        if not paired_samples:
            return baseline.copy()

        score_width = min(width, 128)
        score_height = min(height, 128)
        with reference.convert("RGBA") as reference_rgba:
            scoring_source = reference_rgba.copy()
        try:
            scoring_source.thumbnail((512, 512), Image.Resampling.LANCZOS)
            base_scale = max(
                score_width / scoring_source.width,
                score_height / scoring_source.height,
            )
            cover_width = max(score_width, round(scoring_source.width * base_scale))
            cover_height = max(score_height, round(scoring_source.height * base_scale))
            sample_locations = [
                (
                    np.clip(
                        np.rint((points_x + 0.5) * score_width / width - 0.5),
                        0, score_width - 1,
                    ).astype(np.int32),
                    np.clip(
                        np.rint((points_y + 0.5) * score_height / height - 0.5),
                        0, score_height - 1,
                    ).astype(np.int32),
                    context_rgb,
                )
                for points_x, points_y, context_rgb in paired_samples
            ]

            def score_candidate(candidate):
                with candidate.convert("RGBA") as candidate_rgba:
                    pixels = np.asarray(candidate_rgba, dtype=np.float32).copy()
                side_scores = []
                for sample_x, sample_y, context_rgb in sample_locations:
                    sampled_rgba = pixels[sample_y, sample_x]
                    sampled = sampled_rgba[:, :3]
                    target = context_rgb.astype(np.float32)
                    weights = sampled_rgba[:, 3] / 255
                    valid = weights > 0
                    if not np.any(valid):
                        continue
                    sampled, target, weights = (
                        sampled[valid], target[valid], weights[valid]
                    )
                    sampled_mean = np.average(sampled, axis=0, weights=weights)
                    target_mean = np.average(target, axis=0, weights=weights)
                    texture_error = np.average(
                        np.abs(
                            (sampled - sampled_mean)
                            - (target - target_mean)
                        ).mean(axis=1),
                        weights=weights,
                    )
                    color_error = np.abs(sampled_mean - target_mean).mean()
                    side_scores.append(texture_error + 0.2 * color_error)
                return float(np.mean(side_scores)) if side_scores else math.inf

            with baseline.resize(
                    (score_width, score_height), Image.Resampling.LANCZOS
            ) as baseline_score_image:
                best_score = score_candidate(baseline_score_image)
            best_choice = None
            for pattern_scale in (1.15, 1.35, 1.65, 2.0):
                candidate_width = max(
                    score_width, round(cover_width * pattern_scale),
                )
                candidate_height = max(
                    score_height, round(cover_height * pattern_scale),
                )
                excess_x = candidate_width - score_width
                excess_y = candidate_height - score_height
                with scoring_source.resize(
                        (candidate_width, candidate_height),
                        Image.Resampling.LANCZOS) as scaled:
                    for anchor_y in (0.0, 0.25, 0.5, 0.75, 1.0):
                        top = round(excess_y * anchor_y)
                        for anchor_x in (0.0, 0.25, 0.5, 0.75, 1.0):
                            left = round(excess_x * anchor_x)
                            with scaled.crop((
                                    left, top,
                                    left + score_width, top + score_height,
                            )) as candidate:
                                score = score_candidate(candidate)
                            if score < best_score - 1e-6:
                                best_score = score
                                best_choice = (pattern_scale, anchor_x, anchor_y)

            if best_choice is None:
                return baseline.copy()
            pattern_scale, anchor_x, anchor_y = best_choice
            full_scale = max(
                width / reference.width, height / reference.height,
            ) * pattern_scale
            scaled_width = max(width, round(reference.width * full_scale))
            scaled_height = max(height, round(reference.height * full_scale))
            excess_x, excess_y = scaled_width - width, scaled_height - height
            left, top = round(excess_x * anchor_x), round(excess_y * anchor_y)
            source_box = (
                max(0.0, left / full_scale),
                max(0.0, top / full_scale),
                min(reference.width, (left + width) / full_scale),
                min(reference.height, (top + height) / full_scale),
            )
            return reference.transform(
                (width, height), Image.Transform.EXTENT, source_box,
                resample=Image.Resampling.BICUBIC,
            )
        finally:
            scoring_source.close()
    finally:
        baseline.close()


def sample_surrounding_profile(
        base, regions, layer, *, include_unclassified_context=False):
    """Measure bounded local color, contrast, lighting slope, and texture grain."""
    with _decode(layer) as image:
        width, height = _transformed_size(image.size, layer)
    angle = math.radians(layer["rotation"])
    bounds_width = math.ceil(abs(width * math.cos(angle)) + abs(height * math.sin(angle))) + 2
    bounds_height = math.ceil(abs(height * math.cos(angle)) + abs(width * math.sin(angle))) + 2
    x, y = layer["x"], layer["y"]
    pad = 8
    left, top = max(0, x - pad), max(0, y - pad)
    right, bottom = min(base.width, x + bounds_width + pad), min(base.height, y + bounds_height + pad)
    if right <= left or bottom <= top:
        raise ValueError("No nearby atlas pixels are available for color sampling")
    with base.crop((left, top, right, bottom)) as sample:
        with sample.convert("RGBA") as sample_rgba:
            rgba = np.asarray(sample_rgba).copy()
    valid = rgba[:, :, 3] > 0
    ring = Image.new("L", (right - left, bottom - top), 255)
    ImageDraw.Draw(ring).rectangle(
        (x - left, y - top, x + bounds_width - 1 - left, y + bounds_height - 1 - top),
        fill=0,
    )
    ring_pixels = np.asarray(ring) > 0
    ring.close()
    if regions:
        if include_unclassified_context:
            with build_locked_region_mask(base.size, regions) as protected:
                with protected.crop((left, top, right, bottom)) as protected_crop:
                    valid &= np.asarray(protected_crop) == 0
        else:
            unlocked = [
                dict(region, locked=True) for region in regions
                if not region.get("locked", False)
            ]
            with build_locked_region_mask(base.size, unlocked) as allowed:
                with allowed.crop((left, top, right, bottom)) as allowed_crop:
                    valid &= np.asarray(allowed_crop) > 0
            with build_locked_region_mask(base.size, regions) as protected:
                with protected.crop((left, top, right, bottom)) as protected_crop:
                    valid &= np.asarray(protected_crop) == 0
    valid &= ring_pixels
    if not np.any(valid):
        raise ValueError("No opaque, unlocked pixels surround this detail")
    rgb = rgba[:, :, :3][valid].astype(np.float32)
    color = np.median(rgb, axis=0)
    luminance = rgb @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32)
    luminance_std = int(np.clip(round(float(np.std(luminance))), 0, 128))
    sample_y, sample_x = np.nonzero(valid)
    stride = max(1, math.ceil(sample_x.size / 4096))
    sample_x, sample_y = sample_x[::stride], sample_y[::stride]
    sample_x = sample_x.astype(np.float32) + left
    sample_y = sample_y.astype(np.float32) + top
    center_x = x + bounds_width / 2
    center_y = y + bounds_height / 2
    design = np.column_stack((
        np.ones(sample_x.size, dtype=np.float32),
        (sample_x - center_x) / 100,
        (sample_y - center_y) / 100,
    ))
    if sample_x.size >= 3:
        coefficients = np.linalg.lstsq(design, rgb[::stride], rcond=None)[0]
        gradient = coefficients[1:, :].T
    else:
        gradient = np.zeros((3, 2), dtype=np.float32)
    # Estimate grain as the local high-frequency luminance residual.
    rgba_luma = (rgba[:, :, :3] @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32))
    with Image.fromarray(np.clip(rgba_luma, 0, 255).astype(np.uint8)) as luma_image:
        with luma_image.filter(ImageFilter.GaussianBlur(1.0)) as low_frequency:
            residual = rgba_luma[valid] - np.asarray(low_frequency, dtype=np.float32)[valid]
    grain_std = int(np.clip(round(float(np.std(residual))), 0, 128))
    return {
        "color": [int(channel) for channel in np.clip(np.rint(color), 0, 255)],
        "luminance_std": luminance_std,
        "gradient_rgb": np.round(np.clip(gradient, -128, 128), 3).tolist(),
        "grain_std": grain_std,
    }


def region_signature(region):
    payload = json.dumps(
        region, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _bilinear_sample(pixels, x, y):
    height, width = pixels.shape[:2]
    valid = (x >= 0) & (y >= 0) & (x <= width - 1) & (y <= height - 1)
    safe_x = np.clip(x, 0, width - 1)
    safe_y = np.clip(y, 0, height - 1)
    x0, y0 = np.floor(safe_x).astype(np.int32), np.floor(safe_y).astype(np.int32)
    x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
    fx, fy = (safe_x - x0)[..., None], (safe_y - y0)[..., None]
    top = pixels[y0, x0].astype(np.float32) * (1 - fx) + pixels[y0, x1].astype(np.float32) * fx
    bottom = pixels[y1, x0].astype(np.float32) * (1 - fx) + pixels[y1, x1].astype(np.float32) * fx
    sampled = top * (1 - fy) + bottom * fy
    sampled[~valid] = 0
    return sampled


def _warp_detail_to_region(source, source_mask, layer, region, conform):
    width, height = region["width"], region["height"]
    if width < 2 or height < 2 or width * height > MAX_RENDER_PIXELS:
        raise ValueError("Detail conformation region exceeds its working limit")
    triangles = build_silhouette_mapping_triangles(
        region, conform["mesh_points"], conform["rows"], conform["columns"],
        conform["contour_points"], conform["interior_points"],
    )
    if width * height * len(triangles) > MESH_MAX_PIXEL_TESTS:
        raise ValueError("Detail warp exceeds the mesh pixel-work limit")
    with source.convert("RGBA") as source_rgba:
        source_pixels = np.asarray(source_rgba).copy()
    mask_pixels = np.asarray(source_mask).copy()
    output = np.zeros((height, width, 4), dtype=np.uint8)
    output_mask = np.zeros((height, width), dtype=np.uint8)
    gx = np.arange(width, dtype=np.float64)
    gy = np.arange(height, dtype=np.float64)
    source_origin_x = layer["x"] - region["x"]
    source_origin_y = layer["y"] - region["y"]
    for destination, uv, _determinant in triangles:
        vertices = np.asarray(destination, dtype=np.float64) * np.asarray(
            [width - 1, height - 1], dtype=np.float64
        )
        a, b, c = vertices
        x0 = max(0, int(math.floor(min(a[0], b[0], c[0]))))
        x1 = min(width, int(math.ceil(max(a[0], b[0], c[0]))) + 1)
        y0 = max(0, int(math.floor(min(a[1], b[1], c[1]))))
        y1 = min(height, int(math.ceil(max(a[1], b[1], c[1]))) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        xx, yy = np.meshgrid(gx[x0:x1], gy[y0:y1])
        determinant = (
            (b[0] - a[0]) * (c[1] - a[1])
            - (b[1] - a[1]) * (c[0] - a[0])
        )
        wb = ((xx - a[0]) * (c[1] - a[1]) - (yy - a[1]) * (c[0] - a[0])) / determinant
        wc = ((b[0] - a[0]) * (yy - a[1]) - (b[1] - a[1]) * (xx - a[0])) / determinant
        inside = (wb >= -1e-10) & (wc >= -1e-10) & (wb + wc <= 1 + 1e-10)
        if not np.any(inside):
            continue
        uv_vertices = np.asarray(uv, dtype=np.float64)
        mapped_u = uv_vertices[0, 0] + wb * (uv_vertices[1, 0] - uv_vertices[0, 0]) \
            + wc * (uv_vertices[2, 0] - uv_vertices[0, 0])
        mapped_v = uv_vertices[0, 1] + wb * (uv_vertices[1, 1] - uv_vertices[0, 1]) \
            + wc * (uv_vertices[2, 1] - uv_vertices[0, 1])
        sample_x = mapped_u * (width - 1) - source_origin_x
        sample_y = mapped_v * (height - 1) - source_origin_y
        color = _bilinear_sample(source_pixels, sample_x, sample_y)
        mask = _bilinear_sample(mask_pixels[:, :, None], sample_x, sample_y)[:, :, 0]
        alpha = (color[:, :, 3] * inside).astype(np.uint8)
        color[:, :, 3] = alpha
        target = output[y0:y1, x0:x1]
        target[inside] = np.clip(np.rint(color[inside]), 0, 255).astype(np.uint8)
        mask_target = output_mask[y0:y1, x0:x1]
        mask_target[inside] = np.clip(np.rint(mask[inside]), 0, 255).astype(np.uint8)
    return Image.fromarray(output), Image.fromarray(output_mask)


def _render_conformed_layer(layer, regions):
    conform = layer["conform"]
    if conform["region_index"] >= len(regions):
        raise ValueError("Conformed detail references a missing region")
    region = regions[conform["region_index"]]
    if region_signature(region) != conform["region_signature"]:
        raise ValueError("Conformed detail region changed; update its mesh association")
    with ExitStack() as stack:
        image = stack.enter_context(_decode(layer))
        matched = stack.enter_context(_match_detail_color(
            image, layer["match_color"], layer["match_strength"],
            layer["brightness"], layer["warmth"],
        ))
        size = _transformed_size(matched.size, layer)
        scaled = stack.enter_context(matched.resize(size, Image.Resampling.LANCZOS))
        rotated = stack.enter_context(scaled.rotate(
            -layer["rotation"], resample=Image.Resampling.BICUBIC, expand=True
        ))
        adjusted = stack.enter_context(_match_material_features(
            rotated, layer["match_profile"], layer["match_contrast"],
            layer["match_lighting"], layer["match_grain"],
        ))
        mask = stack.enter_context(_decode_mask(layer, image.size))
        mask_scaled = stack.enter_context(mask.resize(size, Image.Resampling.LANCZOS))
        mask_rotated = stack.enter_context(mask_scaled.rotate(
            -layer["rotation"], resample=Image.Resampling.BICUBIC, expand=True
        ))
        warped, warped_mask = _warp_detail_to_region(
            adjusted, mask_rotated, layer, region, conform,
        )
    effective = dict(layer)
    effective.update({
        "conform": None, "x": region["x"], "y": region["y"],
        "scale": 100, "rotation": 0, "match_strength": 0,
        "match_color": None, "match_profile": None, "match_contrast": 0,
        "match_lighting": 0, "match_grain": 0,
    })
    try:
        with io.BytesIO() as buffer:
            warped_mask.save(buffer, format="PNG")
            effective["mask_png"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    finally:
        warped_mask.close()
    return warped, effective


def _match_detail_color(image, target, strength, brightness=0, warmth=0):
    if (target is None or strength <= 0) and not brightness and not warmth:
        return image.copy()
    with image.getchannel("A") as alpha:
        with image.convert("RGB") as rgb:
            pixels = np.asarray(rgb, dtype=np.float32).copy()
        valid = np.asarray(alpha) > 0
        if not np.any(valid):
            return image.copy()
        output = pixels.copy()
        if target is not None and strength > 0:
            mean = pixels[valid].mean(axis=0)
            target_rgb = np.asarray(target, dtype=np.float32)
            output += (target_rgb - mean) * (strength / 100)
        output += brightness * 1.27
        output += np.asarray([warmth * 0.64, 0, -warmth * 0.64], dtype=np.float32)
        with Image.fromarray(np.clip(output, 0, 255).astype(np.uint8)) as matched:
            matched.putalpha(alpha)
            return matched.copy()


def _match_material_features(
        image, profile, contrast_strength, lighting_strength, grain_strength):
    if profile is None or not (contrast_strength or lighting_strength or grain_strength):
        return image.copy()
    with image.convert("RGBA") as rgba:
        pixels = np.asarray(rgba, dtype=np.float32).copy()
    rgb = pixels[:, :, :3]
    luminance = rgb @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32)
    valid = pixels[:, :, 3] > 0
    if not np.any(valid):
        return image.copy()
    if contrast_strength:
        current_std = float(np.std(luminance[valid]))
        target_std = float(profile["luminance_std"])
        if current_std > 1e-3:
            ratio = float(np.clip(target_std / current_std, 0.25, 4.0))
            factor = 1.0 + (ratio - 1.0) * contrast_strength / 100
            mean = np.mean(rgb[valid], axis=0)
            rgb[:] = np.clip(mean + (rgb - mean) * factor, 0, 255)
            luminance = rgb @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32)
    if lighting_strength:
        yy, xx = np.mgrid[0:image.height, 0:image.width].astype(np.float32)
        gradient = np.asarray(profile["gradient_rgb"], dtype=np.float32)
        centered_x = xx - image.width / 2
        centered_y = yy - image.height / 2
        delta = (
            centered_x[:, :, None] * gradient[:, 0]
            + centered_y[:, :, None] * gradient[:, 1]
        ) / 100
        alpha_weight = lighting_strength / 100
        rgb[:] = np.clip(rgb + delta * alpha_weight, 0, 255)
    if grain_strength:
        with Image.fromarray(np.clip(luminance, 0, 255).astype(np.uint8)) as luma_image:
            with luma_image.filter(ImageFilter.GaussianBlur(1.0)) as low_frequency:
                residual = luminance - np.asarray(low_frequency, dtype=np.float32)
        current_grain = float(np.std(residual[valid]))
        target_grain = float(profile["grain_std"])
        if current_grain > 1e-3:
            ratio = float(np.clip(target_grain / current_grain, 0.25, 4.0))
            amount = (ratio - 1.0) * grain_strength / 100
            rgb[:] = np.clip(rgb + residual[:, :, None] * amount, 0, 255)
    with Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8)) as adjusted:
        return adjusted


def _composite_detail(
        result, allowed, layer, image, rotated, box, x, y, *, cancel_check=None):
    with ExitStack() as stack:
        check_cancelled(cancel_check)
        left, top, right, bottom = box
        crop_box = (left - x, top - y, right - x, bottom - y)
        transformed = stack.enter_context(_match_material_features(
            rotated, layer["match_profile"], layer["match_contrast"],
            layer["match_lighting"], layer["match_grain"],
        ))
        part = stack.enter_context(transformed.crop(crop_box))
        mask_image = stack.enter_context(_decode_mask(layer, image.size))
        mask_size = _transformed_size(mask_image.size, layer)
        mask_scaled = stack.enter_context(mask_image.resize(mask_size, Image.Resampling.LANCZOS))
        mask_rotated = stack.enter_context(mask_scaled.rotate(
            -layer["rotation"], resample=Image.Resampling.BICUBIC, expand=True
        ))
        detail_mask = stack.enter_context(mask_rotated.crop(crop_box))
        feather = layer["feather"]
        padding = math.ceil(feather * 3)
        # Pillow's blur needs neighboring pixels; include extra support for its
        # rounded box-filter passes and retain the original zero-padded edges.
        halo_size = padding + 3 if feather else 0
        for tile_box, halo_box in iter_tiles(
                box, halo=halo_size, cancel_check=cancel_check):
            local = (
                tile_box[0] - left, tile_box[1] - top,
                tile_box[2] - left, tile_box[3] - top,
            )
            halo_local = (
                halo_box[0] - left, halo_box[1] - top,
                halo_box[2] - left, halo_box[3] - top,
            )
            with ExitStack() as tile_stack:
                halo_part = tile_stack.enter_context(part.crop(halo_local))
                alpha = tile_stack.enter_context(halo_part.getchannel("A"))
                halo_mask = tile_stack.enter_context(detail_mask.crop(halo_local))
                strength = tile_stack.enter_context(
                    alpha.point(lambda a: a * layer["opacity"] // 100)
                )
                strength = tile_stack.enter_context(
                    ImageChops.multiply(strength, halo_mask)
                )
                if feather:
                    padded = tile_stack.enter_context(Image.new(
                        "L", (strength.width + 2 * padding,
                              strength.height + 2 * padding), 0,
                    ))
                    padded.paste(strength, (padding, padding))
                    blurred = tile_stack.enter_context(
                        padded.filter(ImageFilter.GaussianBlur(feather))
                    )
                    offset_x = local[0] - halo_local[0] + padding
                    offset_y = local[1] - halo_local[1] + padding
                    strength = tile_stack.enter_context(blurred.crop((
                        offset_x, offset_y,
                        offset_x + local[2] - local[0],
                        offset_y + local[3] - local[1],
                    )))
                    fade_width = min(
                        feather * 3, max(1, min(part.size) // 3),
                    )
                    xx = np.arange(local[0], local[2], dtype=np.float32)
                    yy = np.arange(local[1], local[3], dtype=np.float32)
                    x_weight = np.clip(
                        np.minimum(xx, part.width - 1 - xx) / fade_width, 0, 1,
                    )
                    y_weight = np.clip(
                        np.minimum(yy, part.height - 1 - yy) / fade_width, 0, 1,
                    )
                    edge_weight = np.minimum(y_weight[:, None], x_weight[None, :])
                    edge_weight = edge_weight * edge_weight * (3 - 2 * edge_weight)
                    edge = tile_stack.enter_context(Image.fromarray(
                        np.rint(edge_weight * 255).astype(np.uint8), mode="L",
                    ))
                    strength = tile_stack.enter_context(
                        ImageChops.multiply(strength, edge)
                    )
                permit = tile_stack.enter_context(allowed.crop(tile_box))
                effective = tile_stack.enter_context(
                    ImageChops.multiply(strength, permit)
                )
                old_rgba = tile_stack.enter_context(result.crop(tile_box))
                old = tile_stack.enter_context(old_rgba.convert("RGB"))
                source_rgba = tile_stack.enter_context(part.crop(local))
                source = tile_stack.enter_context(source_rgba.convert("RGB"))
                if layer["blend_mode"] == "multiply":
                    blended = tile_stack.enter_context(ImageChops.multiply(old, source))
                elif layer["blend_mode"] == "screen":
                    blended = tile_stack.enter_context(ImageChops.screen(old, source))
                elif layer["blend_mode"] == "add":
                    blended = tile_stack.enter_context(ImageChops.add(old, source))
                else:
                    blended = source
                composite = tile_stack.enter_context(
                    Image.composite(blended, old, effective)
                )
                with old_rgba.getchannel("A") as old_alpha:
                    composite.putalpha(old_alpha)
                result.paste(composite, tile_box)


class _TiledDetailsPermission:
    def __init__(self, base, regions, protected_mask):
        self.base = base
        self.regions = regions
        self._window_options = (
            {"tiled_document": True} if isinstance(base, TileDocument) else {}
        )
        with build_locked_region_mask(
                base.size, regions, box=(0, 0, 1, 1), **self._window_options):
            pass
        self.unlocked = [
            dict(region, locked=True)
            for region in regions if not region.get("locked", False)
        ]
        self.protected_mask = protected_mask
        with build_locked_region_mask(
                base.size, self.unlocked, box=(0, 0, 1, 1), **self._window_options):
            pass
        self._polygon_permission = None
        if any(region.get("points") is not None for region in regions):
            with build_locked_region_mask(base.size, regions) as protected:
                with build_locked_region_mask(base.size, self.unlocked) as allowed:
                    allowed.paste(0, (0, 0), protected)
                    self._polygon_permission = TileDocument.from_image(allowed)

    def close(self):
        if self._polygon_permission is not None:
            self._polygon_permission.close()
            self._polygon_permission = None

    def crop(self, box):
        if self._polygon_permission is not None:
            allowed = self._polygon_permission.crop(box)
            try:
                self._restrict(allowed, box)
                return allowed
            except Exception:
                allowed.close()
                raise
        with build_locked_region_mask(
                self.base.size, self.regions, box=box, **self._window_options) as protected:
            if self.regions:
                allowed = build_locked_region_mask(
                    self.base.size, self.unlocked, box=box,
                    **self._window_options,
                )
            else:
                allowed = Image.new("L", (box[2] - box[0], box[3] - box[1]), 255)
            try:
                allowed.paste(0, (0, 0), protected)
                self._restrict(allowed, box)
                return allowed
            except Exception:
                allowed.close()
                raise

    def _restrict(self, allowed, box):
        if self.protected_mask is not None:
            with self.protected_mask.crop(box) as additional:
                allowed.paste(0, (0, 0), additional)
        with self.base.crop(box) as base_tile:
            with base_tile.getchannel("A") as alpha:
                with alpha.point(lambda a: 0 if a else 255) as transparent:
                    allowed.paste(0, (0, 0), transparent)


def render_details(
        base, regions, layers, *, include_details=True, shading_layers=None,
        cancel_check=None, protected_mask=None, progress_callback=None):
    """Composite shading and detail layers within unlocked shapes without changing alpha."""
    check_cancelled(cancel_check)
    if isinstance(base, TileDocument) and base.mode != "RGBA":
        raise ValueError("Detail documents must use RGBA mode")
    if protected_mask is not None and (
            not isinstance(protected_mask, (Image.Image, TileDocument))
            or protected_mask.mode != "L" or protected_mask.size != base.size):
        raise ValueError("Invalid additional detail protection mask")
    result = None
    if shading_layers is None:
        result = (base.copy(cancel_check=cancel_check)
                  if isinstance(base, TileDocument) else base.copy())
    if shading_layers is None and (
            not include_details or not any(layer["visible"] and layer["opacity"] for layer in layers)):
        return result
    try:
        with ExitStack() as stack:
            original_alpha = None
            if isinstance(base, TileDocument):
                allowed = _TiledDetailsPermission(base, regions, protected_mask)
                stack.callback(allowed.close)
                if shading_layers is not None:
                    permission = stack.enter_context(TileDocument(base.size, "L"))
                    for box, _halo in iter_tiles(
                            (0, 0, *base.size), cancel_check=cancel_check):
                        with allowed.crop(box) as tile:
                            permission.paste(tile, box)
                    shaded = render_shading_layers(
                        base, shading_layers, permitted_mask=permission,
                        cancel_check=cancel_check,
                        progress_callback=progress_callback,
                    )
                    result = shaded
            elif shading_layers is None and not any(
                    region.get("points") is not None
                    for region in regions if isinstance(region, dict)):
                allowed = _TiledDetailsPermission(base, regions, protected_mask)
                stack.callback(allowed.close)
            else:
                protected = stack.enter_context(build_locked_region_mask(base.size, regions))
                if regions:
                    unlocked = [dict(region, locked=True) for region in regions if not region.get("locked", False)]
                    allowed = stack.enter_context(build_locked_region_mask(base.size, unlocked))
                else:
                    allowed = stack.enter_context(Image.new("L", base.size, 255))
                allowed.paste(0, (0, 0), protected)
                if protected_mask is not None:
                    allowed.paste(0, (0, 0), protected_mask)
                original_alpha = stack.enter_context(base.getchannel("A"))
                with original_alpha.point(lambda a: 255 if a else 0) as opaque_shape:
                    with ImageChops.invert(opaque_shape) as transparent:
                        allowed.paste(0, (0, 0), transparent)
                if shading_layers is not None:
                    check_cancelled(cancel_check)
                    shaded = render_shading_layers(
                        base, shading_layers, permitted_mask=allowed,
                        cancel_check=cancel_check,
                        progress_callback=progress_callback,
                    )
                    result = shaded
            for layer in layers if include_details else ():
                check_cancelled(cancel_check)
                if not layer["visible"] or not layer["opacity"]:
                    continue
                if layer["conform"] is not None:
                    image, effective = _render_conformed_layer(layer, regions)
                    with image:
                        x, y = effective["x"], effective["y"]
                        left, top = max(x, 0), max(y, 0)
                        right, bottom = min(x + image.width, base.width), min(y + image.height, base.height)
                        if right > left and bottom > top:
                            _composite_detail(
                                result, allowed, effective, image, image,
                                (left, top, right, bottom), x, y,
                                cancel_check=cancel_check,
                            )
                    continue
                with _decode(layer) as image:
                    with _match_detail_color(
                        image, layer["match_color"], layer["match_strength"],
                        layer["brightness"], layer["warmth"],
                    ) as matched:
                        size = _transformed_size(matched.size, layer)
                        with matched.resize(size, Image.Resampling.LANCZOS) as scaled:
                            with scaled.rotate(-layer["rotation"], resample=Image.Resampling.BICUBIC,
                                               expand=True) as rotated:
                                x, y = layer["x"], layer["y"]
                                left, top = max(x, 0), max(y, 0)
                                right, bottom = min(x + rotated.width, base.width), min(y + rotated.height, base.height)
                                if right <= left or bottom <= top:
                                    continue
                                box = (left, top, right, bottom)
                                _composite_detail(
                                    result, allowed, layer, matched, rotated,
                                    box, x, y, cancel_check=cancel_check,
                                )
            check_cancelled(cancel_check)
            if original_alpha is not None:
                result.putalpha(original_alpha)
        return result
    except Exception:
        if result is not None:
            result.close()
        raise
