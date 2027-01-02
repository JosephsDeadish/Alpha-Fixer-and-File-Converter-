"""Local 2D texture-atlas operations with non-destructive region coordinates."""
from __future__ import annotations

import base64
from bisect import bisect_right
from contextlib import ExitStack, closing, nullcontext
import copy
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import zipfile
import zlib

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

from .alpha_processor import (
    AtlasDetectionCancelled as GridDetectionCancelled,
    compose_alpha_channels, detect_atlas_cells,
)
from .atomic_output import staged_output_path
from .atlas_document_import import import_document_png
from .atlas_processing import AtlasProcessingCancelled, check_cancelled, iter_tiles
from .contour_triangulation import (
    MAX_CONTOUR_OPERATIONS, MAX_CONTOUR_TRIANGLES, MAX_CONTOUR_VERTICES,
    insert_interior_vertices, triangulate_contours, triangulate_mask,
)
from .seed_color_region import detect_seed_color_region
from .texture_atlas_shading import (
    neutralize_texture_shading, preserve_reference_shading,
)

MAX_ATLAS_PIXELS = 4096 * 4096
MAX_REGIONS = 4096
MAX_PROJECT_BYTES = 96 * 1024 * 1024
MAX_ISLAND_PIXELS = 262_144
MAX_ISLAND_RUNS = 8192
_DETECTION_TILE_SIZE = 512
MAX_MATERIAL_PIXELS = 4_000_000
MAX_RADIAL_PREVIEW_WORK = 64_000_000
MATERIAL_MAP_CHUNK_PIXELS = 65_536
MESH_MAX_TRIANGLES = 8192
MESH_MAX_BOUNDING_AREA_FRAMES = 16.0
# Rasterization tests every pixel against each triangle; bound that work
# independently of the size of each triangle's bounding box.
MESH_MAX_PIXEL_TESTS = 72_000_000


class AtlasDetectionCancelled(Exception):
    """Raised when a cooperative Atlas detection request is cancelled."""


def _check_detection_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AtlasDetectionCancelled("Atlas detection was cancelled")


def _read_detection_arrays(
    image: Image.Image, *, include_rgb: bool, cancel_event=None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Read alpha and optional RGB planes in bounded, cancellable tiles."""
    alpha = np.empty((image.height, image.width), dtype=np.uint8)
    rgb = (
        np.empty((image.height, image.width, 3), dtype=np.uint8)
        if include_rgb else None
    )
    cancel_check = cancel_event.is_set if cancel_event is not None else None
    try:
        for (left, top, right, bottom), _expanded in iter_tiles(
                (0, 0, image.width, image.height),
                tile_size=_DETECTION_TILE_SIZE,
                cancel_check=cancel_check):
            _check_detection_cancel(cancel_event)
            with image.crop((left, top, right, bottom)) as tile:
                with tile.convert("RGBA") as rgba:
                    pixels = np.asarray(rgba)
                    alpha[top:bottom, left:right] = pixels[:, :, 3]
                    if rgb is not None:
                        rgb[top:bottom, left:right] = pixels[:, :, :3]
    except AtlasProcessingCancelled as error:
        raise AtlasDetectionCancelled("Atlas detection was cancelled") from error
    return alpha, rgb


def _validate_atlas(image: Image.Image) -> None:
    if image.width < 1 or image.height < 1 or image.width * image.height > MAX_ATLAS_PIXELS:
        raise ValueError(f"Atlas exceeds the {MAX_ATLAS_PIXELS:,}-pixel working limit")


class _ProjectPayloadWriter:
    def __init__(self, handle, cancel_check=None):
        self.handle = handle
        self.size = 0
        self.cancel_check = cancel_check

    def write(self, data: bytes) -> int:
        check_cancelled(self.cancel_check)
        size = len(data)
        if self.size + size > MAX_PROJECT_BYTES:
            raise ValueError("Atlas project exceeds the 96 MiB limit")
        self.handle.write(data)
        self.size += size
        return size


class _Base64ProjectWriter:
    def __init__(self, payload_writer: _ProjectPayloadWriter, raw_sink=None):
        self.payload_writer = payload_writer
        self.raw_sink = raw_sink
        self.pending = b""
        self.raw_size = 0

    def write(self, data: bytes) -> int:
        input_size = len(data)
        self.raw_size += len(data)
        if self.raw_size > MAX_ATLAS_PIXELS * 4 + 1024 * 1024:
            raise ValueError("Embedded atlas image exceeds the size limit")
        if self.raw_sink is not None and self.raw_sink.write(data) != input_size:
            raise OSError("Could not stage embedded atlas image for validation")
        data = self.pending + data
        complete_size = len(data) - len(data) % 3
        if complete_size:
            self.payload_writer.write(base64.b64encode(data[:complete_size]))
        self.pending = data[complete_size:]
        return input_size

    def finish(self) -> None:
        if self.pending:
            self.payload_writer.write(base64.b64encode(self.pending))
            self.pending = b""


class _BytesViewReader(io.RawIOBase):
    """Seekable, read-only view over bytes without copying the whole buffer."""

    def __init__(self, data: bytes):
        super().__init__()
        self._data = memoryview(data)
        self._position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        self._checkClosed()
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._checkClosed()
        if whence == os.SEEK_SET:
            position = offset
        elif whence == os.SEEK_CUR:
            position = self._position + offset
        elif whence == os.SEEK_END:
            position = len(self._data) + offset
        else:
            raise ValueError("Invalid seek mode")
        if position < 0:
            raise ValueError("Negative seek position")
        self._position = position
        return position

    def readinto(self, buffer) -> int:
        self._checkClosed()
        size = min(len(buffer), max(0, len(self._data) - self._position))
        if size:
            buffer[:size] = self._data[self._position:self._position + size]
            self._position += size
        return size


def _region_box(region: dict, size: tuple[int, int]) -> tuple[int, int, int, int]:
    if type(region) is not dict:
        raise ValueError("Invalid atlas region")
    x, y, width, height = (region.get(key) for key in ("x", "y", "width", "height"))
    if any(type(value) is not int for value in (x, y, width, height)):
        raise ValueError("Region coordinates must be integers")
    if width < 1 or height < 1 or x < 0 or y < 0 or x + width > size[0] or y + height > size[1]:
        raise ValueError("Region lies outside the atlas")
    return x, y, x + width, y + height


def _validate_mask_runs(runs: list, size: tuple[int, int]) -> None:
    width, height = size
    if type(runs) is not list or len(runs) > MAX_ISLAND_RUNS:
        raise ValueError("Invalid or oversized region mask")
    previous_y = previous_right = -1
    for run in runs:
        if (type(run) is not list or len(run) != 3
                or any(type(value) is not int for value in run)):
            raise ValueError("Region mask runs must contain integer row spans")
        y, left, right = run
        if (not 0 <= y < height or not 0 <= left < right <= width
                or y < previous_y
                or (y == previous_y and left <= previous_right)):
            raise ValueError("Region mask runs must be sorted, disjoint, and in bounds")
        previous_y, previous_right = y, right


def _validate_contours(contours: list, size: tuple[int, int]) -> None:
    width, height = size
    if type(contours) is not list or not contours or len(contours) > MAX_ISLAND_RUNS:
        raise ValueError("Invalid or oversized region contours")
    total_points = 0
    for contour in contours:
        if type(contour) is not list or len(contour) < 3:
            raise ValueError("Region contours must contain at least three points")
        total_points += len(contour)
        if total_points > 16_384:
            raise ValueError("Region contours exceed the configured point limit")
        if any(
            type(point) is not list or len(point) != 2
            or any(type(value) is not int for value in point)
            or not 0 <= point[0] <= width or not 0 <= point[1] <= height
            for point in contour
        ):
            raise ValueError("Region contour points must be integer pixel-edge coordinates")


def _validate_region_shape(region: dict) -> None:
    shape_fields = ("points", "mask_runs", "contours")
    if sum(field in region for field in shape_fields) > 1:
        raise ValueError("A region cannot have multiple shape representations")
    if "mask_runs" in region:
        _validate_mask_runs(
            region["mask_runs"], (region["width"], region["height"])
        )
    if "contours" in region:
        _validate_contours(
            region["contours"], (region["width"], region["height"])
        )


def detect_regions(
    image: Image.Image,
    *,
    min_size: int = 4,
    alpha_threshold: int = 8,
    seam_tolerance: float = 0.985,
    opaque_gutters: bool = True,
    opaque_color_tolerance: int = 0,
    opaque_background_seeded: bool = False,
    opaque_background_tolerance: int = 48,
    opaque_gradient_tolerance: int = 16,
    cancel_event=None,
) -> list[dict]:
    """Detect grid cells first, then bounded alpha or opaque-background islands.

    The default opaque-background detector requires a flat border; pixels that
    match it are treated as background. When border-seeded detection is enabled,
    it first tries a bounded color-and-gradient flood, then falls back to the
    flat-border detector if that finds no regions. The flood treats enclosed
    background-colored areas as foreground, whereas the flat detector treats
    them as holes. Neither method recognizes object semantics, and grid detection
    still takes priority over both.
    """
    _validate_atlas(image)
    if (type(min_size) is not int or min_size < 1
            or type(alpha_threshold) is not int or not 0 <= alpha_threshold <= 255
            or not math.isfinite(seam_tolerance) or not 0 <= seam_tolerance <= 1
            or type(opaque_color_tolerance) is not int
            or not 0 <= opaque_color_tolerance <= 255
            or type(opaque_background_seeded) is not bool
            or type(opaque_background_tolerance) is not int
            or not 0 <= opaque_background_tolerance <= 255
            or type(opaque_gradient_tolerance) is not int
            or not 0 <= opaque_gradient_tolerance <= 255):
        raise ValueError("Invalid atlas detection settings")
    _check_detection_cancel(cancel_event)
    alpha, rgb = _read_detection_arrays(
        image, include_rgb=opaque_gutters, cancel_event=cancel_event,
    )
    try:
        try:
            boxes = detect_atlas_cells(
                alpha,
                min_size=min_size,
                alpha_threshold=alpha_threshold,
                seam_tolerance=seam_tolerance,
                rgb=rgb,
                **({"cancel_check": cancel_event.is_set} if cancel_event is not None else {}),
            )
        except GridDetectionCancelled as error:
            raise AtlasDetectionCancelled("Atlas detection was cancelled") from error
        _check_detection_cancel(cancel_event)
        opaque_regions = []
        if (not boxes and opaque_gutters and alpha_threshold < 255
                and np.all(alpha[0, :] == 255)
                and np.all(alpha[-1, :] == 255)
                and np.all(alpha[:, 0] == 255)
                and np.all(alpha[:, -1] == 255)
                and image.width * image.height <= MAX_ISLAND_PIXELS):
            with image.convert("RGBA") as rgba:
                pixels = np.asarray(rgba)
                if opaque_background_seeded:
                    opaque_regions = _detect_border_seeded_opaque_regions(
                        pixels, min_size, alpha_threshold,
                        opaque_background_tolerance, opaque_gradient_tolerance,
                        cancel_event=cancel_event,
                    )
                if not opaque_regions:
                    opaque_regions = _detect_opaque_background_islands(
                        pixels, min_size, alpha_threshold, opaque_color_tolerance,
                        cancel_event=cancel_event,
                    )
    finally:
        del alpha
        del rgb
    if boxes:
        return [
            {"name": f"Region {index + 1}", "x": x, "y": y, "width": width, "height": height}
            for index, (x, y, width, height) in enumerate(boxes[:MAX_REGIONS])
        ]

    _check_detection_cancel(cancel_event)
    regions = opaque_regions or detect_islands(
        image, min_size=min_size, alpha_threshold=alpha_threshold,
        cancel_event=cancel_event,
    )
    for index, region in enumerate(regions):
        region["name"] = f"Region {index + 1}"
    return regions


def _detect_border_seeded_opaque_regions(
    pixels: np.ndarray,
    min_size: int,
    alpha_threshold: int,
    background_tolerance: int,
    gradient_tolerance: int,
    *,
    cancel_event=None,
) -> list[dict]:
    """Segment foreground only when a bounded color field reaches every border.

    All border pixels must be opaque and remain within the configured RGB range
    of the robust border median. A bounded four-connected flood then grows the
    background from the border across local color steps. Pixels with partial
    alpha above the threshold and opaque pixels unreached by the flood become
    candidate foreground; enclosed background-colored areas remain foreground.
    """
    height, width = pixels.shape[:2]
    border = np.concatenate((
        pixels[0, :, :3], pixels[-1, :, :3],
        pixels[1:-1, 0, :3], pixels[1:-1, -1, :3],
    )).astype(np.int16)
    if (not len(border) or np.any(pixels[0, :, 3] != 255)
            or np.any(pixels[-1, :, 3] != 255)
            or np.any(pixels[:, 0, 3] != 255)
            or np.any(pixels[:, -1, 3] != 255)):
        return []
    reference = np.median(border, axis=0).astype(np.int16)
    if np.any(np.max(np.abs(border - reference), axis=1) > background_tolerance):
        return []

    rgb = pixels[:, :, :3].astype(np.int16)
    eligible = (
        (pixels[:, :, 3] == 255)
        & (np.max(np.abs(rgb - reference), axis=2) <= background_tolerance)
    )
    background = np.zeros((height, width), dtype=bool)
    queue = np.empty(width * height, dtype=np.int32)
    tail = 0

    def seed(row: int, column: int) -> None:
        nonlocal tail
        if eligible[row, column] and not background[row, column]:
            background[row, column] = True
            queue[tail] = row * width + column
            tail += 1

    for column in range(width):
        seed(0, column)
        seed(height - 1, column)
    for row in range(1, height - 1):
        seed(row, 0)
        seed(row, width - 1)

    head = 0
    while head < tail:
        if head % 8192 == 0:
            _check_detection_cancel(cancel_event)
        position = int(queue[head])
        head += 1
        row, column = divmod(position, width)
        current = rgb[row, column]
        for next_row, next_column in (
            (row - 1, column), (row + 1, column),
            (row, column - 1), (row, column + 1),
        ):
            if (not 0 <= next_row < height or not 0 <= next_column < width
                    or background[next_row, next_column]
                    or not eligible[next_row, next_column]):
                continue
            if np.max(np.abs(rgb[next_row, next_column] - current)) > gradient_tolerance:
                continue
            background[next_row, next_column] = True
            queue[tail] = next_row * width + next_column
            tail += 1

    foreground = (pixels[:, :, 3] > alpha_threshold) & ~background
    if not np.any(foreground):
        return []
    foreground_alpha = Image.fromarray(foreground.astype(np.uint8) * 255, "L")
    foreground_image = Image.new("RGBA", (width, height))
    try:
        foreground_image.putalpha(foreground_alpha)
        return detect_islands(
            foreground_image, min_size=min_size, alpha_threshold=0,
            cancel_event=cancel_event,
        )
    finally:
        foreground_image.close()
        foreground_alpha.close()


def _detect_opaque_background_islands(
    pixels: np.ndarray,
    min_size: int,
    alpha_threshold: int,
    color_tolerance: int = 0,
    *,
    cancel_event=None,
) -> list[dict]:
    """Find components against a flat, optionally noisy opaque image border."""
    border = np.concatenate((
        pixels[0], pixels[-1], pixels[1:-1, 0], pixels[1:-1, -1],
    ))
    if not np.all(border[:, 3] == 255):
        return []
    border_rgb = border[:, :3].astype(np.int16)
    background = np.median(border_rgb, axis=0).astype(np.int16)
    if np.any(np.max(np.abs(border_rgb - background), axis=1) > color_tolerance):
        return []
    rgb = pixels[:, :, :3].astype(np.int16)
    color_distance = np.max(np.abs(rgb - background), axis=2)
    foreground = (
        (pixels[:, :, 3] > alpha_threshold)
        & ((color_distance > color_tolerance) | (pixels[:, :, 3] != 255))
    )
    count = int(np.count_nonzero(foreground))
    _check_detection_cancel(cancel_event)
    if not count:
        return []
    run_count = (np.count_nonzero(foreground[:, 0])
                 + np.count_nonzero(foreground[:, 1:] & ~foreground[:, :-1]))
    if run_count > MAX_ISLAND_RUNS:
        return []

    alpha = Image.fromarray(foreground.astype(np.uint8) * 255, "L")
    mask_image = Image.new("RGBA", alpha.size)
    try:
        mask_image.putalpha(alpha)
        regions = detect_islands(
            mask_image, min_size=min_size, alpha_threshold=0,
            cancel_event=cancel_event,
        )
    finally:
        mask_image.close()
        alpha.close()

    return regions


def detect_islands(
    image: Image.Image,
    *,
    min_size: int = 4,
    alpha_threshold: int = 8,
    cancel_event=None,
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
    _check_detection_cancel(cancel_event)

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
    _check_detection_cancel(cancel_event)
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
        if current % 4096 == 0:
            _check_detection_cancel(cancel_event)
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
            bounds[component] = [left, y, right, y + 1, [[y, left, right]]]
        else:
            box = bounds[component]
            box[0] = min(box[0], left)
            box[2] = max(box[2], right)
            box[3] = y + 1
            box[4].append([y, left, right])

    islands = []
    for left, top, right, bottom, runs in bounds.values():
        if len(islands) % 4096 == 0:
            _check_detection_cancel(cancel_event)
        box_width, box_height = right - left, bottom - top
        if box_width >= min_size and box_height >= min_size:
            islands.append({
                "x": left, "y": top, "width": box_width, "height": box_height,
                "mask_runs": [
                    [run_y - top, run_left - left, run_right - left]
                    for run_y, run_left, run_right in runs
                ],
            })
    islands.sort(key=lambda region: (region["y"], region["x"]))
    for index, island in enumerate(islands):
        island["name"] = f"Island {index + 1}"
    return islands[:MAX_REGIONS]


def extract_region(image: Image.Image, region: dict) -> Image.Image:
    _validate_atlas(image)
    cropped = image.crop(_region_box(region, image.size)).convert("RGBA")
    try:
        mask = _region_shape_mask(cropped.size, region)
    except Exception:
        cropped.close()
        raise
    if mask is None:
        return cropped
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
                shape = _region_shape_mask(
                    (box[2] - box[0], box[3] - box[1]), region
                )
                if shape is not None:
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
    *,
    alpha_mode: str = "original",
    reference_alpha: Image.Image | None = None,
) -> Image.Image:
    """Fit a replacement to one region, preserving source alpha by default."""
    _validate_atlas(original)
    fitted = _fit_replacement(
        original, region, replacement, alpha_mode=alpha_mode,
        reference_alpha=reference_alpha,
    )
    try:
        return reconstruct_atlas(original, [region], {0: fitted})
    finally:
        fitted.close()


def _fit_replacement(
    original: Image.Image,
    region: dict,
    replacement: Image.Image,
    *,
    alpha_mode: str = "original",
    reference_alpha: Image.Image | None = None,
) -> Image.Image:
    if alpha_mode not in ("original", "replacement", "combined", "reference"):
        raise ValueError("Invalid replacement alpha mode")
    if alpha_mode == "reference" and (
        not isinstance(reference_alpha, Image.Image)
        or reference_alpha.mode != "L" or reference_alpha.size != original.size
    ):
        raise ValueError("Reference alpha must match the atlas dimensions")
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
            reference = reference_alpha.crop(box) if alpha_mode == "reference" else None
            try:
                alpha = compose_alpha_channels(
                    source_alpha, replacement_alpha, mode=alpha_mode,
                    reference=reference,
                )
                channels = fitted.split()
                try:
                    return Image.merge("RGBA", (*channels[:3], alpha))
                finally:
                    for channel in channels:
                        channel.close()
                    alpha.close()
            finally:
                if reference is not None:
                    reference.close()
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
    *,
    alpha_mode: str = "original",
    reference_alpha: Image.Image | None = None,
) -> Image.Image:
    """Reconstruct multiple region replacements in one atlas pass."""
    _validate_atlas(original)
    if type(regions) is not list or len(regions) > MAX_REGIONS or type(replacements) is not dict:
        raise ValueError("Invalid or oversized replacement request")
    if alpha_mode not in ("original", "replacement", "combined", "reference"):
        raise ValueError("Invalid replacement alpha mode")
    if alpha_mode == "reference" and (
        not isinstance(reference_alpha, Image.Image)
        or reference_alpha.mode != "L" or reference_alpha.size != original.size
    ):
        raise ValueError("Reference alpha must match the atlas dimensions")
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
                prepared[index] = _fit_replacement(
                    original, region, replacement, alpha_mode=alpha_mode,
                    reference_alpha=reference_alpha,
                )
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


def _region_shape_mask(
    size: tuple[int, int], region: dict, *, box=None,
) -> Image.Image | None:
    """Create the exact local shape mask for a polygon, contour, or run-length region."""
    _validate_region_shape(region)
    if box is None:
        box = (0, 0, *size)
    if (type(box) not in (tuple, list) or len(box) != 4
            or any(type(value) is not int for value in box)
            or not 0 <= box[0] < box[2] <= size[0]
            or not 0 <= box[1] < box[3] <= size[1]):
        raise ValueError("Invalid region mask window")
    left, top, right, bottom = box
    window_size = (right - left, bottom - top)
    points = region.get("points")
    if points is not None:
        if (type(points) is not list or len(points) < 3 or len(points) > 16_384
                or any(type(point) not in (tuple, list) or len(point) != 2
                       or any(type(value) is not int for value in point)
                       for point in points)):
            raise ValueError("Invalid polygon mask dimensions or points")
        if tuple(box) == (0, 0, *size):
            return polygon_mask(size, points)
        with polygon_mask(size, points) as full:
            return full.crop(box)
    contours = region.get("contours")
    if contours is not None:
        _validate_contours(contours, size)
        pixels = np.zeros((window_size[1], window_size[0]), dtype=np.uint8)
        centers = np.arange(left, right, dtype=np.float64) + 0.5
        starts: dict[int, list[tuple[int, int, int, int]]] = {}
        ends: dict[int, list[tuple[int, int, int, int]]] = {}
        for contour in contours:
            for first, second in zip(contour, contour[1:] + contour[:1]):
                x1, y1 = first
                x2, y2 = second
                if y1 == y2:
                    continue
                edge_top, edge_bottom = min(y1, y2), max(y1, y2)
                starts.setdefault(edge_top, []).append((x1, y1, x2, y2))
                ends.setdefault(edge_bottom, []).append((x1, y1, x2, y2))
        active = [
            edge for start, edges in starts.items() if start < top
            for edge in edges if max(edge[1], edge[3]) > top
        ]
        for y in range(top, bottom):
            if y in ends:
                ending = set(ends[y])
                active = [edge for edge in active if edge not in ending]
            active.extend(starts.get(y, ()))
            scan_y = y + 0.5
            crossings = []
            for x1, y1, x2, y2 in active:
                crossings.append(
                    x1 + (scan_y - y1) * (x2 - x1) / (y2 - y1)
                )
            crossings.sort()
            for crossing_left, crossing_right in zip(crossings[::2], crossings[1::2]):
                start = int(np.searchsorted(centers, crossing_left, side="right"))
                end = int(np.searchsorted(centers, crossing_right, side="left"))
                pixels[y - top, start:end] = 255
        return Image.fromarray(pixels, "L")
    runs = region.get("mask_runs")
    if runs is None:
        return None
    _validate_mask_runs(runs, size)
    mask = Image.new("L", window_size, 0)
    draw = ImageDraw.Draw(mask)
    for y, run_left, run_right in runs:
        if top <= y < bottom and run_left < right and run_right > left:
            draw.rectangle((
                max(run_left, left) - left, y - top,
                min(run_right, right) - left - 1, y - top,
            ), fill=255)
    return mask


def split_region_by_seed(
    image: Image.Image,
    region: dict,
    seed: tuple[int, int],
    *,
    color_tolerance: int = 0,
    alpha_tolerance: int = 255,
    gradient_tolerance: int | None = None,
    texture_tolerance: int | None = None,
) -> tuple[dict, dict]:
    """Split an editable region into a seed-connected child and its remainder."""
    _validate_atlas(image)
    box = _region_box(region, image.size)
    x0, y0, x1, y1 = box
    if (type(seed) is not tuple or len(seed) != 2
            or any(type(value) is not int for value in seed)
            or not (x0 <= seed[0] < x1 and y0 <= seed[1] < y1)):
        raise ValueError("Seed must lie inside the selected region")
    shape = _region_shape_mask((x1 - x0, y1 - y0), region)
    cropped = image.crop(box).convert("RGBA")
    try:
        if shape is None:
            parent_mask = Image.new("L", cropped.size, 255)
        else:
            parent_mask = shape.copy()
        try:
            pixels = np.asarray(cropped).copy()
            parent = np.asarray(parent_mask) > 0
            pixels[:, :, 3][~parent] = 0
            bounded = Image.fromarray(pixels, "RGBA")
            try:
                selected = detect_seed_color_region(
                    bounded, (seed[0] - x0, seed[1] - y0),
                    color_tolerance=color_tolerance,
                    alpha_tolerance=alpha_tolerance,
                    gradient_tolerance=gradient_tolerance,
                    texture_tolerance=texture_tolerance,
                )
            finally:
                bounded.close()
        finally:
            parent_mask.close()
    finally:
        cropped.close()
        if shape is not None:
            shape.close()
    if selected is None:
        raise ValueError("The selected seed is transparent or outside the region shape")
    child_mask = np.zeros((y1 - y0, x1 - x0), dtype=bool)
    sx, sy = selected["x"], selected["y"]
    for row, left, right in selected["mask_runs"]:
        child_mask[sy + row, sx + left:sx + right] = True
    remainder = parent & ~child_mask
    if not remainder.any():
        raise ValueError("Seed selection consumes the entire region; nothing to split")
    child = {
        key: copy.deepcopy(region[key])
        for key in ("name", "group") if key in region
    }
    child.update(
        x=x0 + sx, y=y0 + sy,
        width=selected["width"], height=selected["height"],
        locked=False,
        mask_runs=selected["mask_runs"],
    )
    remainder_image = Image.fromarray(remainder.astype(np.uint8) * 255, "L")
    try:
        remainder_runs = mask_runs_from_image(remainder_image)
    finally:
        remainder_image.close()
    parent_result = {
        key: copy.deepcopy(value)
        for key, value in region.items()
        if key not in ("points", "mask_runs", "contours")
    }
    parent_result["mask_runs"] = remainder_runs
    _region_box(parent_result, image.size)
    _region_box(child, image.size)
    _validate_region_shape(parent_result)
    _validate_region_shape(child)
    return parent_result, child


def suggest_material_direction(region: dict) -> float | None:
    """Suggest dominant image-space axis for a region, or None if ambiguous.

    This is orientation assistance only; it does not infer a 3D surface or UV
    topology. Shape analysis is bounded to a 4-megapixel source mask and a
    128-by-128 moment sample.
    """
    if type(region) is not dict:
        raise ValueError("Region must be an object")
    width, height = region.get("width"), region.get("height")
    if (type(width) is not int or type(height) is not int
            or width < 1 or height < 1
            or width * height > MAX_MATERIAL_PIXELS):
        raise ValueError("Region dimensions exceed the orientation-analysis limit")
    _validate_region_shape(region)
    shape = _region_shape_mask((width, height), region)
    if shape is None:
        variance_x = (width * width - 1) / 12
        variance_y = (height * height - 1) / 12
        if max(variance_x, variance_y) < max(1.0, min(variance_x, variance_y)) * 1.15:
            return None
        return 0.0 if variance_x > variance_y else -90.0
    try:
        shape.thumbnail((128, 128), Image.Resampling.NEAREST)
        ys, xs = np.nonzero(np.asarray(shape, dtype=np.uint8))
        if len(xs) < 2:
            return None
        coordinates = np.column_stack((
            (xs + 0.5) * width / shape.width,
            (ys + 0.5) * height / shape.height,
        ))
        covariance = np.cov(coordinates, rowvar=False, bias=True)
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        minor, major = max(0.0, float(eigenvalues[0])), max(0.0, float(eigenvalues[1]))
        if major <= max(1.0, minor) * 1.15:
            return None
        axis_x, axis_y = eigenvectors[:, 1]
        angle = math.degrees(math.atan2(float(axis_y), float(axis_x)))
        return round((angle + 90) % 180 - 90, 2)
    except np.linalg.LinAlgError:
        return None
    finally:
        shape.close()


def suggest_material_flow_handles(
    region: dict, count: int = 3,
) -> list[tuple[float, float]]:
    """Suggest editable interior mesh handles along a region's dominant flow.

    Suggestions follow the sampled mask's transverse median rather than
    changing the region silhouette. Shape analysis is bounded to a 128-by-128
    sample of regions up to four megapixels; ambiguous shapes return no points.
    """
    if type(region) is not dict:
        raise ValueError("Region must be an object")
    width, height = region.get("width"), region.get("height")
    if (type(width) is not int or type(height) is not int
            or width < 1 or height < 1
            or width * height > MAX_MATERIAL_PIXELS):
        raise ValueError("Region dimensions exceed the flow-analysis limit")
    if type(count) is not int or not 1 <= count <= 16:
        raise ValueError("Flow handle count must be between 1 and 16")
    _validate_region_shape(region)
    shape = _region_shape_mask((width, height), region)
    if shape is None:
        variance_x = (width * width - 1) / 12
        variance_y = (height * height - 1) / 12
        if max(variance_x, variance_y) < max(1.0, min(variance_x, variance_y)) * 1.15:
            return []
        if variance_x > variance_y:
            return [
                (round((index + 1) * (width - 1) / (count + 1), 3),
                 round((height - 1) / 2, 3))
                for index in range(count)
            ]
        return [
            (round((width - 1) / 2, 3),
             round((index + 1) * (height - 1) / (count + 1), 3))
            for index in range(count)
        ]
    try:
        shape.thumbnail((128, 128), Image.Resampling.NEAREST)
        ys, xs = np.nonzero(np.asarray(shape, dtype=np.uint8))
        if len(xs) < 2:
            return []
        coordinates = np.column_stack((
            (xs + 0.5) * width / shape.width,
            (ys + 0.5) * height / shape.height,
        ))
        covariance = np.cov(coordinates, rowvar=False, bias=True)
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        minor, major = max(0.0, float(eigenvalues[0])), max(0.0, float(eigenvalues[1]))
        if major <= max(1.0, minor) * 1.15:
            return []
        axis = eigenvectors[:, 1]
        primary_axis = 0 if abs(axis[0]) >= abs(axis[1]) else 1
        if axis[primary_axis] < 0:
            axis = -axis
        if abs(axis[1 - primary_axis]) < 0.2:
            line_pixels = ys if primary_axis == 1 else xs
            cross_pixels = xs if primary_axis == 1 else ys
            centers = []
            for line in np.unique(line_pixels):
                selected = cross_pixels[line_pixels == line]
                centers.append((
                    float(np.median(selected)),
                    float(line),
                ))
            centers = np.asarray(centers, dtype=np.float64)
            if len(centers) >= count + 1:
                line_extent = centers[:, 1]
                cross_extent = centers[:, 0]
                line_scale = height / shape.height if primary_axis == 1 else width / shape.width
                cross_scale = width / shape.width if primary_axis == 1 else height / shape.height
                targets = np.linspace(
                    line_extent.min(), line_extent.max(), count + 2,
                )[1:-1]
                points = []
                for target in targets:
                    index = int(np.argmin(np.abs(line_extent - target)))
                    cross = (cross_extent[index] + 0.5) * cross_scale
                    line = (line_extent[index] + 0.5) * line_scale
                    point = (cross, line) if primary_axis == 1 else (line, cross)
                    point = tuple(round(float(value), 3) for value in point)
                    if all(math.dist(point, previous) >= 1.5 for previous in points):
                        points.append(point)
                if len(points) >= 3:
                    return points
        cross_axis = np.array((-axis[1], axis[0]))
        along = coordinates @ axis
        across = coordinates @ cross_axis
        lower, upper = float(along.min()), float(along.max())
        span = upper - lower
        if span < count + 1:
            return []
        points = []
        for index in range(count):
            target = lower + (index + 1) * span / (count + 1)
            half_width = span / (2 * (count + 1))
            candidates = np.flatnonzero(np.abs(along - target) <= half_width)
            if not len(candidates):
                candidates = np.array([int(np.argmin(np.abs(along - target)))])
            across_target = float(np.median(across[candidates]))
            nearest = candidates[np.lexsort((
                across[candidates], coordinates[candidates, 0],
                np.abs(across[candidates] - across_target),
                np.abs(along[candidates] - target),
            ))[0]]
            point = tuple(round(float(value), 3) for value in coordinates[nearest])
            if all(math.dist(point, previous) >= 1.5 for previous in points):
                points.append(point)
        return points
    except np.linalg.LinAlgError:
        return []
    finally:
        shape.close()


def suggest_curved_material_flow(region: dict) -> list[tuple[float, float, float, float]]:
    """Suggest editable centerline handles and transverse sampling offsets.

    The bounded dominant-axis mask analysis is a 2D heuristic. It does not infer
    topology, and ambiguous or nearly straight centerlines return no suggestion.
    """
    points = suggest_material_flow_handles(region, count=5)
    if len(points) < 3:
        return []
    start, end = points[0], points[-1]
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if length_squared < 4:
        return []
    suggestions = []
    largest_offset = 0.0
    for x, y in points:
        t = ((x - start[0]) * dx + (y - start[1]) * dy) / length_squared
        offset_x = start[0] + t * dx - x
        offset_y = start[1] + t * dy - y
        largest_offset = max(largest_offset, math.hypot(offset_x, offset_y))
        suggestions.append((x, y, offset_x, offset_y))
    return suggestions if largest_offset >= 0.75 else []


def mask_runs_to_contours(
    runs: list, size: tuple[int, int],
) -> list[list[list[int]]]:
    """Trace pixel-edge rings from row spans, retaining concavities and holes."""
    width, height = size
    _validate_mask_runs(runs, size)
    rows: dict[int, list[tuple[int, int]]] = {}
    for y, left, right in runs:
        rows.setdefault(y, []).append((left, right))
    row_ends = {
        y: [right for _left, right in spans] for y, spans in rows.items()
    }

    def uncovered(left, right, cover, cover_ends):
        cursor = left
        index = bisect_right(cover_ends, left)
        for cover_index in range(index, len(cover)):
            cover_left, cover_right = cover[cover_index]
            if cover_left >= right:
                break
            if cover_left > cursor:
                yield cursor, min(cover_left, right)
            cursor = max(cursor, cover_right)
            if cursor >= right:
                break
        if cursor < right:
            yield cursor, right

    edges = set()
    for y, left, right in runs:
        above = rows.get(y - 1, ())
        below = rows.get(y + 1, ())
        edges.update(
            ((segment_left, y), (segment_right, y))
            for segment_left, segment_right in uncovered(
                left, right, above, row_ends.get(y - 1, ())
            )
        )
        edges.update(
            ((segment_right, y + 1), (segment_left, y + 1))
            for segment_left, segment_right in uncovered(
                left, right, below, row_ends.get(y + 1, ())
            )
        )
        edges.add(((left, y + 1), (left, y)))
        edges.add(((right, y), (right, y + 1)))

    outgoing: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for start, end in edges:
        outgoing.setdefault(start, []).append(end)

    def direction(start, end):
        dx, dy = end[0] - start[0], end[1] - start[1]
        return {
            (1, 0): 0, (0, 1): 1, (-1, 0): 2, (0, -1): 3,
        }[(int(np.sign(dx)), int(np.sign(dy)))]

    rings = []
    while edges:
        first_edge = next(iter(edges))
        start, current = first_edge
        ring = [start]
        edge = first_edge
        while edge in edges:
            edges.remove(edge)
            previous, current = edge
            if current == start:
                break
            ring.append(current)
            candidates = [candidate for candidate in outgoing.get(current, ())
                          if (current, candidate) in edges]
            if not candidates:
                raise ValueError("Could not trace region mask boundary")
            incoming = direction(previous, current)
            # Keep foreground on the right at diagonal boundary junctions.
            turn_rank = {1: 0, 0: 1, 3: 2, 2: 3}
            next_point = min(
                candidates,
                key=lambda candidate: turn_rank[
                    (direction(current, candidate) - incoming) % 4
                ],
            )
            edge = (current, next_point)

        if len(ring) < 3:
            continue
        simplified = []
        for index, point in enumerate(ring):
            previous = ring[index - 1]
            following = ring[(index + 1) % len(ring)]
            if ((point[0] - previous[0]) * (following[1] - point[1])
                    != (point[1] - previous[1]) * (following[0] - point[0])):
                simplified.append([point[0], point[1]])
        if len(simplified) >= 3:
            rings.append(simplified)
    if sum(map(len, rings)) > 16_384:
        raise ValueError("Region contours exceed the configured point limit")
    return rings


def mask_runs_from_image(mask: Image.Image) -> list[list[int]]:
    """Encode a binary image as bounded, sorted row spans."""
    if (not isinstance(mask, Image.Image) or mask.width < 1 or mask.height < 1
            or mask.width * mask.height > MAX_ATLAS_PIXELS):
        raise ValueError("Invalid region mask image")
    def changes_by_band():
        for top in range(0, mask.height, 64):
            bottom = min(mask.height, top + 64)
            with mask.crop((0, top, mask.width, bottom)) as band, band.convert("L") as grayscale:
                pixels = np.asarray(grayscale) > 0
            padded = np.pad(pixels, ((0, 0), (1, 1)))
            yield top, np.diff(padded.astype(np.int8), axis=1)

    count = 0
    for _, changes in changes_by_band():
        count += np.count_nonzero(changes == 1)
        if count > MAX_ISLAND_RUNS:
            raise ValueError("Region mask exceeds the configured run limit")
    runs = []
    stride = mask.width + 1
    for top, changes in changes_by_band():
        starts = np.flatnonzero(changes == 1)
        ends = np.flatnonzero(changes == -1)
        runs.extend(
            [int(top + start // stride), int(start % stride), int(end % stride)]
            for start, end in zip(starts, ends)
        )
    return runs


def merge_candidate_regions(regions: list[dict], atlas_size: tuple[int, int]) -> dict:
    """Union candidate shapes in atlas coordinates without changing source pixels.

    Bounds-only candidates contribute their entire rectangle. The returned run
    mask retains disconnected pieces and holes, subject to the mask run limit.
    """
    if (type(regions) is not list or not 2 <= len(regions) <= MAX_REGIONS
            or type(atlas_size) is not tuple or len(atlas_size) != 2
            or any(type(value) is not int or value < 1 for value in atlas_size)
            or atlas_size[0] * atlas_size[1] > MAX_ATLAS_PIXELS):
        raise ValueError("Invalid candidate merge")
    boxes = [_region_box(region, atlas_size) for region in regions]
    if sum((right - left) * (bottom - top)
           for left, top, right, bottom in boxes) > MAX_ATLAS_PIXELS:
        raise ValueError("Combined candidate areas exceed the pixel working limit")
    left = min(box[0] for box in boxes)
    top = min(box[1] for box in boxes)
    right = max(box[2] for box in boxes)
    bottom = max(box[3] for box in boxes)
    with Image.new("L", (right - left, bottom - top), 0) as merged:
        draw = ImageDraw.Draw(merged)
        for region, (x, y, x2, y2) in zip(regions, boxes):
            mask = _region_shape_mask((x2 - x, y2 - y), region)
            if mask is None:
                draw.rectangle((x - left, y - top, x2 - left - 1, y2 - top - 1),
                               fill=255)
            else:
                try:
                    merged.paste(255, (x - left, y - top), mask)
                finally:
                    mask.close()
        runs = mask_runs_from_image(merged)
    if not runs:
        raise ValueError("Merged candidates have no covered pixels")
    return {
        "x": left, "y": top, "width": right - left, "height": bottom - top,
        "mask_runs": runs,
    }


def resize_region_mask_runs(region: dict, size: tuple[int, int]) -> list[list[int]]:
    """Resize a run-length region shape with nearest-neighbor sampling."""
    width, height = size
    if (type(width) is not int or type(height) is not int
            or width < 1 or height < 1
            or width * height > MAX_ATLAS_PIXELS
            or "mask_runs" not in region):
        raise ValueError("Invalid region mask resize")
    mask = _region_shape_mask((region["width"], region["height"]), region)
    if mask is None:
        raise ValueError("Region does not have a run-length mask")
    try:
        resized = mask.resize(size, Image.Resampling.NEAREST)
        try:
            return mask_runs_from_image(resized)
        finally:
            resized.close()
    finally:
        mask.close()


def resize_region_contours(region: dict, size: tuple[int, int]) -> list[list[list[int]]]:
    """Scale pixel-edge contour coordinates to a new local region size."""
    width, height = size
    old_width, old_height = region.get("width"), region.get("height")
    if (type(width) is not int or type(height) is not int or width < 1 or height < 1
            or width * height > MAX_ATLAS_PIXELS
            or type(old_width) is not int or type(old_height) is not int
            or old_width < 1 or old_height < 1 or "contours" not in region):
        raise ValueError("Invalid region contour resize")
    _validate_contours(region["contours"], (old_width, old_height))
    return [
        [
            [
                round(x * width / old_width),
                round(y * height / old_height),
            ]
            for x, y in contour
        ]
        for contour in region["contours"]
    ]


def resize_atlas(
    image: Image.Image,
    regions: list[dict],
    size: tuple[int, int],
    *,
    resampling: str = "smooth",
) -> tuple[Image.Image, list[dict]]:
    """Resize an atlas and its region geometry without interpolating alpha."""
    _validate_atlas(image)
    width, height = size
    if (type(width) is not int or type(height) is not int
            or width < 1 or height < 1
            or type(regions) is not list or len(regions) > MAX_REGIONS
            or resampling not in ("nearest", "smooth")):
        raise ValueError("Invalid atlas resize request")
    if width * height > MAX_ATLAS_PIXELS:
        raise ValueError(f"Resized atlas exceeds the {MAX_ATLAS_PIXELS:,}-pixel working limit")
    sx, sy = width / image.width, height / image.height
    method = Image.Resampling.NEAREST if resampling == "nearest" else Image.Resampling.LANCZOS
    rgba = image.convert("RGBA")
    resized = None
    try:
        rgb = rgba.convert("RGB")
        alpha = rgba.getchannel("A")
        try:
            resized_rgb = rgb.resize((width, height), method)
            resized_alpha = alpha.resize((width, height), Image.Resampling.NEAREST)
            try:
                channels = resized_rgb.split()
                try:
                    resized = Image.merge("RGBA", (*channels, resized_alpha))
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
        mapped_regions = []
        for source in regions:
            _region_box(source, image.size)
            region = copy.deepcopy(source)
            old_x, old_y = source["x"], source["y"]
            old_width, old_height = source["width"], source["height"]
            left = min(width - 1, max(0, round(old_x * sx)))
            top = min(height - 1, max(0, round(old_y * sy)))
            right = round((old_x + old_width) * sx)
            bottom = round((old_y + old_height) * sy)
            right = min(width, max(left + 1, right))
            bottom = min(height, max(top + 1, bottom))
            new_width, new_height = right - left, bottom - top
            region.update(x=left, y=top, width=new_width, height=new_height)
            if "points" in source:
                region["points"] = [
                    [
                        min(new_width - 1, round(
                            point[0] * max(0, new_width - 1) / max(1, old_width - 1)
                        )),
                        min(new_height - 1, round(
                            point[1] * max(0, new_height - 1) / max(1, old_height - 1)
                        )),
                    ]
                    for point in source["points"]
                ]
                distinct = set(map(tuple, region["points"]))
                area = sum(
                    first[0] * second[1] - second[0] * first[1]
                    for first, second in zip(
                        region["points"], region["points"][1:] + region["points"][:1]
                    )
                )
                if len(distinct) < 3 or area == 0:
                    raise ValueError("Atlas resize collapsed a polygon region")
            if "mask_runs" in source:
                region["mask_runs"] = resize_region_mask_runs(
                    source, (new_width, new_height)
                )
                if source["mask_runs"] and not region["mask_runs"]:
                    raise ValueError("Atlas resize collapsed a region mask")
                before_rings = mask_runs_to_contours(
                    source["mask_runs"], (old_width, old_height)
                )
                after_rings = mask_runs_to_contours(
                    region["mask_runs"], (new_width, new_height)
                )
                if len(before_rings) != len(after_rings):
                    raise ValueError(
                        "Atlas resize would collapse a disconnected component or mask hole"
                    )
            if "contours" in source:
                region["contours"] = resize_region_contours(
                    source, (new_width, new_height)
                )
                for contour in region["contours"]:
                    distinct = set(map(tuple, contour))
                    area = sum(
                        first[0] * second[1] - second[0] * first[1]
                        for first, second in zip(contour, contour[1:] + contour[:1])
                    )
                    if len(distinct) < 3 or area == 0:
                        raise ValueError("Atlas resize collapsed a region contour")
            _validate_region_shape(region)
            mapped_regions.append(region)
        return resized, mapped_regions
    except Exception:
        if resized is not None:
            resized.close()
        raise


def _material_perspective_transform(
    points: tuple[tuple[float, float], ...],
) -> np.ndarray:
    """Return a destination-to-unit-square homography for a four-corner quad."""
    targets = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    rows = []
    values = []
    for (x, y), (u, v) in zip(points, targets):
        rows.extend(((x, y, 1, 0, 0, 0, -u * x, -u * y),
                     (0, 0, 0, x, y, 1, -v * x, -v * y)))
        values.extend((u, v))
    try:
        return np.append(np.linalg.solve(np.asarray(rows), np.asarray(values)), 1.0)
    except np.linalg.LinAlgError as error:
        raise ValueError("Perspective points must form a non-degenerate quadrilateral") from error


def validate_material_mesh(points, mesh_rows=None, mesh_columns=None, **resolution) -> tuple:
    """Validate and triangulate an arbitrary normalized fixed-boundary grid.

    Legacy callers pass four interior points for the 4x4 vertex grid.  New
    callers may pass a rows-by-columns nested grid, or use ``mesh_rows`` /
    ``mesh_columns`` with flat row-major interior or full-grid points.
    ``resolution`` and ``grid_size`` are accepted aliases for project adapters.
    """
    if "resolution" in resolution:
        resolution_value = resolution["resolution"]
        if type(resolution_value) is int:
            if mesh_rows is None:
                mesh_rows = resolution_value
            if mesh_columns is None:
                mesh_columns = resolution_value
        elif type(resolution_value) in (tuple, list) and len(resolution_value) == 2:
            if mesh_rows is None:
                mesh_rows = resolution_value[0]
            if mesh_columns is None:
                mesh_columns = resolution_value[1]
    if "grid_size" in resolution:
        grid_size = resolution["grid_size"]
        if type(grid_size) in (tuple, list) and len(grid_size) == 2:
            if mesh_rows is None:
                mesh_rows = grid_size[0]
            if mesh_columns is None:
                mesh_columns = grid_size[1]

    if (type(points) not in (tuple, list) or len(points) > 4096
            or any(type(row) in (tuple, list) and len(row) > 64 for row in points)):
        raise ValueError("Invalid or oversized mesh points")
    nested = (
        type(points) in (tuple, list)
        and bool(points)
        and all(type(row) in (tuple, list) for row in points)
        and all(
            type(point) in (tuple, list)
            and len(point) == 2
            for row in points
            for point in row
        )
    )
    if nested:
        rows = len(points)
        if rows < 2 or rows > 64 or any(len(row) != len(points[0]) for row in points):
            raise ValueError("Mesh grid rows must contain the same number of points")
        columns = len(points[0])
        if columns < 2 or columns > 64:
            raise ValueError("Mesh grid requires at least 2 rows and 2 columns")
        flat = ()
        if mesh_rows is not None or mesh_columns is not None:
            if (type(mesh_rows) is not int or type(mesh_columns) is not int
                    or (rows, columns) != (mesh_rows, mesh_columns)):
                raise ValueError("Mesh grid resolution does not match the mesh points")
        grid = tuple(tuple(row) for row in points)
    else:
        if mesh_rows is None and mesh_columns is None:
            if type(points) not in (tuple, list) or len(points) != 4:
                raise ValueError("Mesh requires legacy four-point or explicit-grid points")
            rows = columns = 4
        else:
            if (type(mesh_rows) is not int or type(mesh_columns) is not int
                    or mesh_rows < 2 or mesh_columns < 2
                    or mesh_rows > 64 or mesh_columns > 64):
                raise ValueError("Mesh resolution must contain 2 to 64 rows and columns")
            rows, columns = mesh_rows, mesh_columns
        flat = tuple(points) if type(points) in (tuple, list) else ()

    if nested:
        candidates = [point for row in grid for point in row]
    elif len(flat) == (rows - 2) * (columns - 2):
        candidates = list(flat)
        grid = [[(x / (columns - 1), y / (rows - 1))
                 for x in range(columns)] for y in range(rows)]
        index = 0
        for y in range(1, rows - 1):
            for x in range(1, columns - 1):
                grid[y][x] = flat[index]
                index += 1
    elif len(flat) == rows * columns:
        candidates = list(flat)
        grid = [[flat[y * columns + x] for x in range(columns)] for y in range(rows)]
    elif rows == columns == 4 and len(flat) == 4:
        candidates = list(flat)
        grid = [[(x / 3, y / 3) for x in range(4)] for y in range(4)]
        for (x, y), point in zip(((1, 1), (2, 1), (1, 2), (2, 2)), flat):
            grid[y][x] = point
    else:
        raise ValueError("Mesh points do not match the configured grid resolution")

    if any(type(point) not in (tuple, list) or len(point) != 2
           or any(type(v) not in (int, float) or isinstance(v, bool)
                  or not 0 <= v <= 1 or not math.isfinite(v)
                  for v in point)
           for point in candidates):
        raise ValueError("Mesh requires finite normalized points")
    grid = [[(float(point[0]), float(point[1])) for point in row] for row in grid]

    if nested or len(flat) == rows * columns:
        for y in range(rows):
            for x in range(columns):
                if x == 0 and grid[y][x][0] != 0:
                    raise ValueError("Mesh grid left boundary must remain fixed")
                if x == columns - 1 and grid[y][x][0] != 1:
                    raise ValueError("Mesh grid right boundary must remain fixed")
                if y == 0 and grid[y][x][1] != 0:
                    raise ValueError("Mesh grid top boundary must remain fixed")
                if y == rows - 1 and grid[y][x][1] != 1:
                    raise ValueError("Mesh grid bottom boundary must remain fixed")

    triangles = []
    bounded_area = 0.0
    for y in range(rows - 1):
        for x in range(columns - 1):
            for vertices in (((x, y), (x + 1, y), (x + 1, y + 1)),
                             ((x, y), (x + 1, y + 1), (x, y + 1))):
                dst = tuple(grid[vy][vx] for vx, vy in vertices)
                a, b, c = dst
                determinant = ((b[0] - a[0]) * (c[1] - a[1])
                               - (b[1] - a[1]) * (c[0] - a[0]))
                determinant_scale = 1000 * (columns - 1) * (rows - 1)
                if not math.isfinite(determinant) or determinant <= 1 / determinant_scale:
                    raise ValueError("Mesh triangles must not fold or become singular")
                src = tuple((vx / (columns - 1), vy / (rows - 1)) for vx, vy in vertices)
                triangles.append((dst, src, determinant))
                bounded_area += (
                    (max(p[0] for p in dst) - min(p[0] for p in dst))
                    * (max(p[1] for p in dst) - min(p[1] for p in dst))
                )
    if len(triangles) > MESH_MAX_TRIANGLES:
        raise ValueError("Mesh resolution exceeds the configured triangle budget")
    if bounded_area > MESH_MAX_BOUNDING_AREA_FRAMES:
        raise ValueError("Mesh geometry exceeds the configured raster work budget")
    return tuple(triangles)


def validate_material_sampling_mesh(points, mesh_rows: int, mesh_columns: int) -> tuple:
    """Triangulate a bounded regular sampling grid without moving atlas geometry.

    The returned triangles map fixed region coordinates to material coordinates.
    Perimeter handles may slide along the material-domain boundary, but corners
    and edge order stay fixed so the sampling map cannot fold at the boundary.
    """
    if (type(mesh_rows) is not int or type(mesh_columns) is not int
            or not 2 <= mesh_rows <= 64 or not 2 <= mesh_columns <= 64
            or (mesh_rows - 1) * (mesh_columns - 1) * 2 > MESH_MAX_TRIANGLES):
        raise ValueError("Sampling mesh resolution exceeds the triangle budget")

    def finite_normalized(value) -> bool:
        if type(value) not in (int, float) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(value) and 0 <= value <= 1
        except OverflowError:
            return False

    nested = (
        type(points) in (tuple, list) and len(points) == mesh_rows
        and all(type(row) in (tuple, list) and len(row) == mesh_columns for row in points)
    )
    if nested:
        grid = [list(row) for row in points]
    elif (type(points) in (tuple, list)
          and len(points) == mesh_rows * mesh_columns):
        grid = [
            list(points[row * mesh_columns:(row + 1) * mesh_columns])
            for row in range(mesh_rows)
        ]
    else:
        raise ValueError("Sampling mesh points do not match the configured grid")
    if any(
        type(point) not in (tuple, list) or len(point) != 2
        or any(not finite_normalized(value) for value in point)
        for row in grid for point in row
    ):
        raise ValueError("Sampling mesh requires finite normalized points")
    grid = [[(float(point[0]), float(point[1])) for point in row] for row in grid]

    corners = {
        (0, 0): (0.0, 0.0),
        (0, mesh_columns - 1): (1.0, 0.0),
        (mesh_rows - 1, 0): (0.0, 1.0),
        (mesh_rows - 1, mesh_columns - 1): (1.0, 1.0),
    }
    if any(grid[row][column] != point
           for (row, column), point in corners.items()):
        raise ValueError("Sampling mesh corners must remain pinned")
    edge_epsilon = 1e-10
    if (any(abs(point[1]) > edge_epsilon for point in grid[0])
            or any(abs(point[1] - 1) > edge_epsilon for point in grid[-1])
            or any(abs(row[0][0]) > edge_epsilon for row in grid)
            or any(abs(row[-1][0] - 1) > edge_epsilon for row in grid)
            or any(grid[0][x][0] >= grid[0][x + 1][0]
                   or grid[-1][x][0] >= grid[-1][x + 1][0]
                   for x in range(mesh_columns - 1))
            or any(grid[y][0][1] >= grid[y + 1][0][1]
                   or grid[y][-1][1] >= grid[y + 1][-1][1]
                   for y in range(mesh_rows - 1))):
        raise ValueError("Sampling mesh boundary handles must stay ordered on their edges")

    triangles = []
    determinant_floor = 1 / (1000 * (mesh_rows - 1) * (mesh_columns - 1))
    for y in range(mesh_rows - 1):
        for x in range(mesh_columns - 1):
            for vertices in (((x, y), (x + 1, y), (x + 1, y + 1)),
                             ((x, y), (x + 1, y + 1), (x, y + 1))):
                source = tuple(grid[vy][vx] for vx, vy in vertices)
                a, b, c = source
                source_determinant = (
                    (b[0] - a[0]) * (c[1] - a[1])
                    - (b[1] - a[1]) * (c[0] - a[0])
                )
                if not math.isfinite(source_determinant) or source_determinant <= determinant_floor:
                    raise ValueError("Sampling mesh triangles must not fold or collapse")
                destination = tuple(
                    (vx / (mesh_columns - 1), vy / (mesh_rows - 1))
                    for vx, vy in vertices
                )
                determinant = 1 / ((mesh_rows - 1) * (mesh_columns - 1))
                triangles.append((destination, source, determinant))
    return tuple(triangles)


def build_fold_guided_sampling_mesh(
    points, mesh_rows: int, mesh_columns: int, guides, *, region=None,
) -> list[list[float]]:
    """Bend an editable material sampling grid around bounded fold-guide lines.

    Guide endpoints and the sampling grid use normalized region coordinates.
    Grid boundaries remain pinned; invalid/folded candidates are progressively
    attenuated until the existing mesh validator accepts them.
    """
    validate_material_sampling_mesh(points, mesh_rows, mesh_columns)
    if type(guides) not in (tuple, list) or len(guides) > 32:
        raise ValueError("Fold guides must be a list with at most 32 entries")
    normalized = []
    for guide in guides:
        if type(guide) is not dict or set(guide) != {"start", "end", "strength"}:
            raise ValueError("Invalid fold guide")
        start, end, strength = guide["start"], guide["end"], guide["strength"]
        if (type(start) not in (tuple, list) or len(start) != 2
                or type(end) not in (tuple, list) or len(end) != 2
                or any(type(value) not in (int, float) or isinstance(value, bool)
                       or not math.isfinite(value) or not 0 <= value <= 1
                       for value in (*start, *end))
                or type(strength) not in (int, float) or isinstance(strength, bool)
                or not math.isfinite(strength) or not -100 <= strength <= 100):
            raise ValueError("Fold guide coordinates and strength are out of range")
        dx, dy = end[0] - start[0], end[1] - start[1]
        if math.hypot(dx, dy) < 0.02:
            raise ValueError("Fold guide endpoints must be distinct")
        length = math.hypot(dx, dy)
        normalized.append((
            (float(start[0]), float(start[1])),
            (dx / length, dy / length), length, float(strength) / 100,
        ))
    base = [[float(point[0]), float(point[1])] for point in points]
    if not normalized or mesh_rows < 3 or mesh_columns < 3:
        return base

    for attenuation in (1.0, 0.5, 0.25, 0.125, 0.0625, 0.0):
        candidate = [point[:] for point in base]
        for row in range(1, mesh_rows - 1):
            for column in range(1, mesh_columns - 1):
                index = row * mesh_columns + column
                x, y = column / (mesh_columns - 1), row / (mesh_rows - 1)
                shift_x = shift_y = 0.0
                for ((start_x, start_y), (tangent_x, tangent_y),
                     length, strength) in normalized:
                    relative_x, relative_y = x - start_x, y - start_y
                    along = max(0.0, min(
                        length, relative_x * tangent_x + relative_y * tangent_y,
                    ))
                    closest_x = start_x + along * tangent_x
                    closest_y = start_y + along * tangent_y
                    distance_x, distance_y = x - closest_x, y - closest_y
                    signed_distance = (
                        tangent_x * distance_y - tangent_y * distance_x
                    )
                    falloff = math.exp(-((signed_distance / 0.24) ** 2))
                    displacement = 0.65 * strength * attenuation * signed_distance * falloff
                    shift_x += tangent_x * displacement
                    shift_y += tangent_y * displacement
                candidate[index][0] = max(
                    0.001, min(0.999, base[index][0] + shift_x)
                )
                candidate[index][1] = max(
                    0.001, min(0.999, base[index][1] + shift_y)
                )
        try:
            validate_material_sampling_mesh(candidate, mesh_rows, mesh_columns)
            if region is not None:
                build_silhouette_mapping_triangles(
                    region, candidate, mesh_rows, mesh_columns,
                )
            return candidate
        except ValueError:
            continue
    return base


def triangulate_region_contours(region: dict) -> list:
    """Return a bounded even-odd triangulation for a region's editable silhouette."""
    if type(region) is not dict:
        raise ValueError("Invalid atlas region")
    width, height = region.get("width"), region.get("height")
    if (type(width) is not int or type(height) is not int
            or width < 2 or height < 2
            or width * height > MAX_MATERIAL_PIXELS):
        raise ValueError("Silhouette mesh requires a bounded region at least 2 by 2")
    _validate_region_shape(region)
    if "contours" in region:
        contours = region["contours"]
    elif "mask_runs" in region:
        contours = mask_runs_to_contours(
            region["mask_runs"], (width, height),
        )
        try:
            return triangulate_contours(contours)
        except ValueError as contour_error:
            shape = _region_shape_mask((width, height), region)
            try:
                raster = np.asarray(shape, dtype=np.uint8) > 0
                try:
                    return triangulate_mask(raster)
                except ValueError as raster_error:
                    raise ValueError(
                        f"Raster-derived silhouette is too detailed for bounded "
                        f"triangulation ({raster_error})"
                    ) from contour_error
            finally:
                shape.close()
    elif "points" in region:
        points = region["points"]
        polygon = polygon_mask((width, height), points)
        polygon.close()
        if any(
            not 0 <= point[0] <= width or not 0 <= point[1] <= height
            for point in points
        ):
            raise ValueError("Polygon points lie outside the region bounds")
        contours = [points]
    else:
        contours = [[
            [0, 0], [width - 1, 0],
            [width - 1, height - 1], [0, height - 1],
        ]]
    return triangulate_contours(contours)


def _split_silhouette_boundary_vertices(triangles, points):
    """Split only contour-boundary edges at regular material-grid handles."""
    mesh = list(triangles)
    operations = 0
    for point in sorted(set(points)):
        if any(point == vertex for triangle in mesh for vertex in triangle):
            continue
        edge_counts: dict[tuple, list[tuple[int, int]]] = {}
        for triangle_index, triangle in enumerate(mesh):
            for edge_index in range(3):
                edge = (
                    triangle[edge_index],
                    triangle[(edge_index + 1) % 3],
                )
                key = tuple(sorted(edge))
                edge_counts.setdefault(key, []).append((triangle_index, edge_index))

        candidates = []
        for edge, incidences in edge_counts.items():
            operations += 1
            if operations > MAX_CONTOUR_OPERATIONS:
                raise ValueError("Silhouette boundary refinement exceeds the operation budget")
            first, second = edge
            dx, dy = second[0] - first[0], second[1] - first[1]
            cross = dx * (point[1] - first[1]) - dy * (point[0] - first[0])
            tolerance = 1e-9 * max(1.0, abs(dx), abs(dy)) ** 2
            on_segment = (
                abs(cross) <= tolerance
                and min(first[0], second[0]) - 1e-9 <= point[0] <= max(first[0], second[0]) + 1e-9
                and min(first[1], second[1]) - 1e-9 <= point[1] <= max(first[1], second[1]) + 1e-9
            )
            if on_segment and len(incidences) == 1:
                candidates.append((edge, incidences[0]))
        if len(candidates) != 1:
            continue
        (first, second), (triangle_index, edge_index) = candidates[0]
        triangle = mesh[triangle_index]
        third = triangle[(edge_index + 2) % 3]
        split = [(first, point, third), (point, second, third)]
        if any(
            (b[0] - a[0]) * (c[1] - a[1])
            - (b[1] - a[1]) * (c[0] - a[0]) <= 0
            for a, b, c in split
        ):
            split = [(a, c, b) for a, b, c in split]
        mesh[triangle_index:triangle_index + 1] = split
        if len(mesh) > MAX_CONTOUR_TRIANGLES:
            raise ValueError("Silhouette boundary refinement exceeds the triangle budget")
    return mesh


def silhouette_contour_vertices(region: dict) -> list[tuple[int, int]]:
    """Return unique explicit silhouette vertices, including hole boundaries."""
    width, height = region["width"], region["height"]
    _validate_region_shape(region)
    contours = (
        region.get("contours")
        or ([region["points"]] if "points" in region else None)
        or (mask_runs_to_contours(region["mask_runs"], (width, height))
            if "mask_runs" in region else [[
                [0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1],
            ]])
    )
    return list(dict.fromkeys(tuple(point) for contour in contours for point in contour))


def build_silhouette_mapping_triangles(
    region: dict,
    mesh_sample_points,
    mesh_rows: int,
    mesh_columns: int,
    contour_sample_points=None,
    interior_sample_points=None,
) -> tuple:
    """Build a contour-constrained output mesh sampled through the editable grid.

    The region silhouette stays fixed. Interior sampling-grid handles are
    inserted into the contour triangulation and their validated UV coordinates
    drive deterministic piecewise-linear material sampling. Optional contour
    handles are (local x, local y, normalized u, normalized v) quadruples.
    A handle must identify an explicit contour vertex; at most 256 may be set.
    Interior handles use the same coordinates, but their positions are free
    strictly inside the triangulated silhouette and may not duplicate vertices.
    Their optional fifth value is a local-pixel radius for smooth UV falloff.
    Overlapping falloffs combine with bounded, deterministic displacement weights.
    Existing pixel-cell-edge degeneracies are permitted but cannot worsen.
    """
    width, height = region.get("width"), region.get("height")
    if (type(width) is not int or type(height) is not int
            or width < 2 or height < 2):
        raise ValueError("Silhouette mesh requires a region at least 2 by 2")
    validate_material_sampling_mesh(mesh_sample_points, mesh_rows, mesh_columns)
    if type(mesh_sample_points) in (tuple, list) and len(mesh_sample_points) == mesh_rows:
        samples = [list(row) for row in mesh_sample_points]
        if not all(len(row) == mesh_columns for row in samples):
            samples = [
                list(mesh_sample_points[y * mesh_columns:(y + 1) * mesh_columns])
                for y in range(mesh_rows)
            ]
    else:
        samples = [
            list(mesh_sample_points[y * mesh_columns:(y + 1) * mesh_columns])
            for y in range(mesh_rows)
        ]
    # Validation above guarantees finite normalized coordinate pairs.
    samples = [[(float(point[0]), float(point[1])) for point in row] for row in samples]

    def sample_uv(x: float, y: float) -> tuple[float, float]:
        gx = min(max(x / (width - 1), 0.0), 1.0) * (mesh_columns - 1)
        gy = min(max(y / (height - 1), 0.0), 1.0) * (mesh_rows - 1)
        column = min(int(gx), mesh_columns - 2)
        row = min(int(gy), mesh_rows - 2)
        fx, fy = gx - column, gy - row
        top_left = samples[row][column]
        top_right = samples[row][column + 1]
        bottom_left = samples[row + 1][column]
        bottom_right = samples[row + 1][column + 1]
        if fy <= fx:
            weights = (1 - fx, fx - fy, fy)
            vertices = (top_left, top_right, bottom_right)
        else:
            weights = (1 - fy, fx, fy - fx)
            vertices = (top_left, bottom_right, bottom_left)
        return tuple(
            sum(weight * vertex[axis] for weight, vertex in zip(weights, vertices))
            for axis in (0, 1)
        )

    raw_triangles = triangulate_region_contours(region)
    grid_points = [
        (
            x * (width - 1) / (mesh_columns - 1),
            y * (height - 1) / (mesh_rows - 1),
        )
        for y in range(mesh_rows)
        for x in range(mesh_columns)
    ]
    if contour_sample_points is None:
        contour_sample_points = []
    if type(contour_sample_points) not in (list, tuple) or len(contour_sample_points) > 256:
        raise ValueError("Invalid or oversized contour sampling handles")
    allowed = set(silhouette_contour_vertices(region)) if contour_sample_points else set()
    overrides = {}
    for entry in contour_sample_points:
        if (type(entry) not in (list, tuple) or len(entry) != 4
                or any(type(v) is not int for v in entry[:2])
                or any(type(v) not in (int, float) or not 0 <= v <= 1
                       or not math.isfinite(v) for v in entry[2:])):
            raise ValueError("Contour sampling handles require finite normalized UV coordinates")
        point = tuple(entry[:2])
        if point not in allowed or point in overrides:
            raise ValueError("Contour sampling handle must identify a unique contour vertex")
        overrides[point] = tuple(float(v) for v in entry[2:])
    if interior_sample_points is None:
        interior_sample_points = []
    if type(interior_sample_points) not in (list, tuple) or len(interior_sample_points) > 256:
        raise ValueError("Invalid or oversized interior sampling handles")
    interior_overrides = {}
    interior_influences = {}
    for entry in interior_sample_points:
        if (type(entry) not in (list, tuple) or len(entry) not in (4, 5)
                or any(type(v) not in (int, float) or isinstance(v, bool)
                       for v in entry)
                or not 0 < entry[0] < width - 1
                or not 0 < entry[1] < height - 1
                or not 0 <= entry[2] <= 1 or not 0 <= entry[3] <= 1
                or (len(entry) == 5 and not 0 <= entry[4] <= max(width, height))
                or any(not math.isfinite(v) for v in entry)):
            raise ValueError("Interior sampling handles require finite in-region positions and normalized UV coordinates")
        point = (float(entry[0]), float(entry[1]))
        if point in interior_overrides:
            raise ValueError("Interior sampling handle positions must be unique")
        interior_overrides[point] = (float(entry[2]), float(entry[3]))
        interior_influences[point] = float(entry[4]) if len(entry) == 5 else 0.0
    overrides = {point: uv for point, uv in overrides.items()
                 if uv != sample_uv(*point)}
    mesh = _split_silhouette_boundary_vertices(
        raw_triangles, grid_points + list(overrides)
    )
    present = {point for triangle in mesh for point in triangle}
    interior_points = [
        point
        for y in range(1, mesh_rows - 1)
        for x in range(1, mesh_columns - 1)
        for point in (grid_points[y * mesh_columns + x],)
        if point not in present
    ]
    shape_mask = _region_shape_mask((width, height), region)
    try:
        if shape_mask is not None:
            interior_points = [
                point for point in interior_points
                if shape_mask.getpixel((
                    min(width - 1, max(0, round(point[0]))),
                    min(height - 1, max(0, round(point[1]))),
                )) > 0
            ]
    finally:
        if shape_mask is not None:
            shape_mask.close()

    insertion_count = len(interior_points) + len(interior_overrides)
    estimated_work = insertion_count * (
        len(mesh) + insertion_count
    )
    if estimated_work > MAX_CONTOUR_OPERATIONS:
        raise ValueError(
            "Silhouette mesh refinement exceeds the operation budget; "
            "reduce mesh density or simplify the contour"
        )
    for point in sorted(set(interior_points)):
        try:
            mesh = insert_interior_vertices(
                mesh, [point],
                max_vertices=MAX_CONTOUR_VERTICES,
                max_triangles=MAX_CONTOUR_TRIANGLES,
                max_operations=MAX_CONTOUR_OPERATIONS,
            )
        except ValueError as error:
            if str(error).startswith((
                "Interior point lies outside",
                "Interior point must lie on a shared interior mesh edge",
            )):
                continue
            raise

    if interior_overrides:
        ordered_handles = sorted(interior_overrides.items())
        mesh = insert_interior_vertices(
            mesh, [point for point, _uv in ordered_handles],
            max_vertices=MAX_CONTOUR_VERTICES,
            max_triangles=MAX_CONTOUR_TRIANGLES,
            max_operations=MAX_CONTOUR_OPERATIONS,
        )
        influence_deltas = {}
        for point, uv in ordered_handles:
            radius = interior_influences[point]
            if radius <= 0:
                continue
            baseline_uv = sample_uv(*point)
            delta = (uv[0] - baseline_uv[0], uv[1] - baseline_uv[1])
            for y in range(1, mesh_rows - 1):
                for x in range(1, mesh_columns - 1):
                    vertex = grid_points[y * mesh_columns + x]
                    distance = math.hypot(vertex[0] - point[0], vertex[1] - point[1])
                    if distance >= radius:
                        continue
                    t = distance / radius
                    weight = 1 - 3 * t * t + 2 * t * t * t
                    accumulated, total = influence_deltas.get(vertex, ((0.0, 0.0), 0.0))
                    influence_deltas[vertex] = (
                        (accumulated[0] + delta[0] * weight,
                         accumulated[1] + delta[1] * weight),
                        total + weight,
                    )
        for vertex, (accumulated, total) in influence_deltas.items():
            base = overrides.get(vertex, sample_uv(*vertex))
            divisor = max(1.0, total)
            overrides[vertex] = (
                base[0] + accumulated[0] / divisor,
                base[1] + accumulated[1] / divisor,
            )
        overrides.update(interior_overrides)

    present = {point for triangle in mesh for point in triangle}
    if not overrides.keys() <= present:
        raise ValueError("Contour sampling vertex is unavailable in this triangulation")
    mapped = []
    for triangle in mesh:
        target = tuple(
            (point[0] / (width - 1), point[1] / (height - 1))
            for point in triangle
        )
        source = tuple(
            overrides.get(point, sample_uv(point[0], point[1]))
            for point in triangle
        )
        a, b, c = target
        determinant = (
            (b[0] - a[0]) * (c[1] - a[1])
            - (b[1] - a[1]) * (c[0] - a[0])
        )
        if not math.isfinite(determinant) or determinant <= 0:
            raise ValueError("Silhouette mesh contains a folded or degenerate triangle")
        baseline = tuple(sample_uv(point[0], point[1]) for point in triangle)
        a0, b0, c0 = baseline
        baseline_determinant = (
            (b0[0] - a0[0]) * (c0[1] - a0[1])
            - (b0[1] - a0[1]) * (c0[0] - a0[0])
        )
        a, b, c = source
        source_determinant = (
            (b[0] - a[0]) * (c[1] - a[1])
            - (b[1] - a[1]) * (c[0] - a[0])
        )
        tolerance = 1e-10 * determinant
        clipped = tuple((min(x, 1.0), min(y, 1.0)) for x, y in target)
        p, q, r = clipped
        clipped_determinant = (
            (q[0] - p[0]) * (r[1] - p[1])
            - (q[1] - p[1]) * (r[0] - p[0])
        )
        clipped_degeneracy = (abs(clipped_determinant) <= tolerance
                              and abs(baseline_determinant) <= tolerance)
        if (not math.isfinite(source_determinant)
                or source_determinant < -tolerance
                or (source_determinant <= tolerance and not clipped_degeneracy)):
            raise ValueError("Contour sampling would fold or collapse the mesh")
        mapped.append((target, source, determinant))
    if width * height * len(mapped) > MESH_MAX_PIXEL_TESTS:
        raise ValueError(
            "Silhouette mesh exceeds the raster work budget; "
            "reduce region size, mesh density, or contour detail"
        )
    return tuple(mapped)


_MATERIAL_FULL_RES_BUDGET_BYTES = 384 * 1024 * 1024
_MATERIAL_RENDER_BLOCK_WIDTH = 1024
_MATERIAL_RENDER_BLOCK_HEIGHT = 256


class AtlasMaterialCancelled(Exception):
    """Raised when a cooperative material mapping request is cancelled."""


def _check_material_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AtlasMaterialCancelled("Atlas material mapping was cancelled")


def _material_blocks(width: int, height: int, cancel_event=None):
    cancel_check = cancel_event.is_set if cancel_event is not None else None
    try:
        for top in range(0, height, _MATERIAL_RENDER_BLOCK_HEIGHT):
            band = (0, top, width, min(height, top + _MATERIAL_RENDER_BLOCK_HEIGHT))
            for block, _ in iter_tiles(
                band, tile_size=_MATERIAL_RENDER_BLOCK_WIDTH, cancel_check=cancel_check,
            ):
                yield block
    except AtlasProcessingCancelled as error:
        raise AtlasMaterialCancelled("Atlas material mapping was cancelled") from error


def _material_map(
    size: tuple[int, int],
    tile: Image.Image | None,
    *,
    mapping: str,
    angle: float,
    offset: tuple[int, int],
    repeat: bool,
    mirror: tuple[bool, bool],
    variation: float,
    perspective_points: tuple[tuple[float, float], ...] | None,
    mesh_triangles: tuple | None,
    bend: tuple[float, float],
    coordinate_origin: tuple[int, int] = (0, 0),
    coordinate_size: tuple[int, int] | None = None,
    tile_pixels: np.ndarray | None = None,
    tile_size: tuple[int, int] | None = None,
    repeat_x: int = 1,
    repeat_y: int = 1,
    radial_center: tuple[float, float] = (0.5, 0.5),
    radial_radius: float = 1.0,
    radial_aspect: float = 1.0,
    cancel_event=None,
    output_box: tuple[int, int, int, int] | None = None,
) -> Image.Image:
    """Sample a bounded-size texture map in chunks of target coordinates."""
    width, height = size
    _check_material_cancel(cancel_event)
    if tile_pixels is None:
        tile_pixels = np.asarray(tile, dtype=np.uint8)
    tile_width, tile_height = tile_size or tile.size
    left, output_top, right, bottom = output_box or (0, 0, width, height)
    block_width, block_height = right - left, bottom - output_top
    mapped = np.empty((block_height, block_width, 3), dtype=np.uint8)
    homography = (
        _material_perspective_transform(perspective_points)
        if perspective_points is not None else None
    )
    radians = math.radians(angle)
    cosine, sine = math.cos(radians), math.sin(radians)
    coordinate_width, coordinate_height = coordinate_size or size
    center_x, center_y = (coordinate_width - 1) / 2, (coordinate_height - 1) / 2
    radial_scale = max(1.0, min(coordinate_width, coordinate_height) / 2) * radial_radius
    quad_width = quad_height = None
    if perspective_points is not None:
        quad_width = max(1.0, max(point[0] for point in perspective_points)
                         - min(point[0] for point in perspective_points))
        quad_height = max(1.0, max(point[1] for point in perspective_points)
                          - min(point[1] for point in perspective_points))

    for start in range(0, block_width * block_height, MATERIAL_MAP_CHUNK_PIXELS):
        _check_material_cancel(cancel_event)
        indices = np.arange(
            start, min(start + MATERIAL_MAP_CHUNK_PIXELS, block_width * block_height),
            dtype=np.int64,
        )
        y = indices // block_width
        x = indices - y * block_width + left
        y = y + output_top
        dx, dy = x - center_x, y - center_y

        if mapping == "radial":
            radial_x = (
                x + coordinate_origin[0] - radial_center[0] * (coordinate_width - 1)
            ) / radial_aspect
            radial_y = (
                y + coordinate_origin[1] - radial_center[1] * (coordinate_height - 1)
            )
            radius = np.hypot(radial_x, radial_y)
            angle_at_pixel = np.arctan2(radial_y, radial_x) - radians
            if repeat:
                sample_x = (
                    np.mod(angle_at_pixel, 2 * math.pi) / (2 * math.pi) * tile_width
                    - 0.5
                )
                sample_y = radius / radial_scale * tile_height
            else:
                sample_x = (angle_at_pixel % (2 * math.pi)) * tile_width / (2 * math.pi)
                sample_y = radius / radial_scale * (tile_height - 1)
        elif mapping == "perspective":
            assert homography is not None and perspective_points is not None
            denominator = homography[6] * x + homography[7] * y + 1
            safe_denominator = np.where(
                np.abs(denominator) < 1e-12, 1.0, denominator
            )
            u = (homography[0] * x + homography[1] * y + homography[2]) / safe_denominator
            v = (homography[3] * x + homography[4] * y + homography[5]) / safe_denominator
            if repeat:
                sample_x, sample_y = u * quad_width, v * quad_height
            else:
                sample_x, sample_y = u * (tile_width - 1), v * (tile_height - 1)
        else:
            mapped_x, mapped_y = x, y
            if mesh_triangles is not None:
                px, py = x / (width - 1), y / (height - 1)
                mapped_x = np.zeros_like(px)
                mapped_y = np.zeros_like(py)
                for (a, b, c), (sa, sb, sc), determinant in mesh_triangles:
                    _check_material_cancel(cancel_event)
                    bbox_min_x = max(0, math.floor(min(a[0], b[0], c[0]) * (width - 1)))
                    bbox_max_x = min(width - 1, math.ceil(max(a[0], b[0], c[0]) * (width - 1)))
                    bbox_min_y = max(0, math.floor(min(a[1], b[1], c[1]) * (height - 1)))
                    bbox_max_y = min(height - 1, math.ceil(max(a[1], b[1], c[1]) * (height - 1)))
                    local = (
                        (x >= bbox_min_x) & (x <= bbox_max_x)
                        & (y >= bbox_min_y) & (y <= bbox_max_y)
                    )
                    if not np.any(local):
                        continue
                    lx = px[local]
                    ly = py[local]
                    wb = ((lx - a[0]) * (c[1] - a[1])
                          - (ly - a[1]) * (c[0] - a[0])) / determinant
                    wc = ((b[0] - a[0]) * (ly - a[1])
                          - (b[1] - a[1]) * (lx - a[0])) / determinant
                    inside = (wb >= -1e-10) & (wc >= -1e-10) & (wb + wc <= 1 + 1e-10)
                    local_indices = np.flatnonzero(local)
                    matched = local_indices[inside]
                    mapped_x[matched] = (
                        sa[0] + wb[inside] * (sb[0] - sa[0])
                        + wc[inside] * (sc[0] - sa[0])
                    ) * (width - 1)
                    mapped_y[matched] = (
                        sa[1] + wb[inside] * (sb[1] - sa[1])
                        + wc[inside] * (sc[1] - sa[1])
                    ) * (height - 1)
            atlas_dx = mapped_x + coordinate_origin[0] - center_x
            atlas_dy = mapped_y + coordinate_origin[1] - center_y
            normalized_x = atlas_dx / (center_x or 1.0)
            normalized_y = atlas_dy / (center_y or 1.0)
            atlas_dx = atlas_dx + bend[0] * coordinate_width * normalized_y ** 2
            atlas_dy = atlas_dy + bend[1] * coordinate_height * normalized_x ** 2
            sample_x = atlas_dx * cosine - atlas_dy * sine + center_x
            sample_y = atlas_dx * sine + atlas_dy * cosine + center_y

        if repeat:
            sample_x = sample_x * repeat_x
            sample_y = sample_y * repeat_y
        sample_x = np.clip(
            sample_x - (offset[0] % tile_width),
            -MAX_ATLAS_PIXELS * 1024, MAX_ATLAS_PIXELS * 1024,
        )
        sample_y = np.clip(
            sample_y - (offset[1] % tile_height),
            -MAX_ATLAS_PIXELS * 1024, MAX_ATLAS_PIXELS * 1024,
        )
        cell_variation = None
        if repeat:
            x0_unwrapped = np.floor(sample_x).astype(np.int64)
            y0_unwrapped = np.floor(sample_y).astype(np.int64)
            x_fraction = sample_x - x0_unwrapped
            y_fraction = sample_y - y0_unwrapped
            if variation:
                cell_hash = np.mod(
                    np.mod(np.floor_divide(x0_unwrapped, tile_width), 2_147_483_647)
                    * 73_856_093
                    + np.mod(np.floor_divide(y0_unwrapped, tile_height), 2_147_483_647)
                    * 19_349_663,
                    2_147_483_647,
                )
                cell_variation = (
                    1 + variation * (cell_hash / 2_147_483_647 * 0.5 - 0.25)
                )

            def wrap_indices(indices: np.ndarray, extent: int, mirrored: bool) -> np.ndarray:
                cells = np.floor_divide(indices, extent)
                within = np.mod(indices, extent)
                if mirrored:
                    within = np.where(np.mod(cells, 2) == 0, within, extent - 1 - within)
                return within

            x0 = wrap_indices(x0_unwrapped, tile_width, mirror[0])
            x1 = wrap_indices(x0_unwrapped + 1, tile_width, mirror[0])
            y0 = wrap_indices(y0_unwrapped, tile_height, mirror[1])
            y1 = wrap_indices(y0_unwrapped + 1, tile_height, mirror[1])
        else:
            sample_x = np.clip(sample_x, 0, tile_width - 1)
            sample_y = np.clip(sample_y, 0, tile_height - 1)
            x0 = np.floor(sample_x).astype(np.int64)
            y0 = np.floor(sample_y).astype(np.int64)
            x1 = np.minimum(x0 + 1, tile_width - 1)
            y1 = np.minimum(y0 + 1, tile_height - 1)
            x_fraction = sample_x - x0
            y_fraction = sample_y - y0

        top = (tile_pixels[y0, x0, :3] * (1 - x_fraction[:, None])
               + tile_pixels[y0, x1, :3] * x_fraction[:, None])
        bottom = (tile_pixels[y1, x0, :3] * (1 - x_fraction[:, None])
                  + tile_pixels[y1, x1, :3] * x_fraction[:, None])
        sampled = top * (1 - y_fraction[:, None]) + bottom * y_fraction[:, None]
        if cell_variation is not None:
            sampled *= cell_variation[:, None]
        mapped.reshape((-1, 3))[start:start + len(indices)] = np.clip(
            np.rint(sampled), 0, 255
        ).astype(np.uint8)
    _check_material_cancel(cancel_event)
    return Image.fromarray(mapped, "RGB")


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
    repeat_x: int = 1,
    repeat_y: int = 1,
    preserve_shading: bool = True,
    neutralize_material_shading: bool = False,
    variation: float = 0.0,
    mapping: str = "planar",
    direction: float = 0.0,
    mirror: bool | tuple[bool, bool] = False,
    perspective_points: tuple[tuple[float, float], ...] | None = None,
    mesh_points: tuple[tuple[float, float], ...] | None = None,
    mesh_sample_points: tuple[tuple[float, float], ...] | None = None,
    contour_sample_points=None,
    interior_sample_points=None,
    mesh_rows: int | None = None,
    mesh_columns: int | None = None,
    mesh_resolution: int | None = None,
    coordinate_space: str = "region",
    bend: tuple[float, float] = (0.0, 0.0),
    radial_center: tuple[float, float] = (0.5, 0.5),
    radial_radius: float = 1.0,
    radial_aspect: float = 1.0,
    radial_seam_width: int = 4,
    cancel_event=None,
    progress_callback=None,
    _tile_cache: dict | None = None,
) -> Image.Image:
    """Apply a repeating or fitted 2D material within an atlas region.

    ``mapping`` supports planar coordinates, radial polar coordinates, or a
    four-corner perspective quad, or a fixed-boundary mesh. Mesh points may be
    normalized interior vertices in row-major order or a complete grid. Legacy
    four-point inputs imply a 4x4 grid; None is exact planar identity. The mesh
    linearly warps texture coordinates, not
    the region silhouette. ``direction`` and ``rotation`` are degrees
    and combine as the mapped pattern orientation.     ``scale`` sizes repeated tiles; ``variation`` deterministically varies
    repeated tile-cell brightness by up to 25% when set to 1 (it must be zero
    when ``repeat=False``). With ``repeat=False``, planar mapping fits one material to the
    region, while radial and perspective modes map one material over their
    mapped extent.     ``repeat_x`` and ``repeat_y`` independently multiply horizontal and vertical
    pattern frequency when repeating is enabled; both default to 1.
    ``mirror`` alternates mirrored tiles horizontally and/or vertically.
    Perspective points are region-local corners ordered top-left,
    top-right, bottom-right, bottom-left. Polygon masks may describe any
    organic silhouette. For planar mapping, ``bend`` gives horizontal and
    vertical quadratic sampling displacement as fractions of the coordinate
    width and height, in [-1, 1]. Each displacement grows from zero at the
    center to the given fraction at the opposite-axis edges, before rotation.
    Atlas coordinates use the full atlas dimensions and origin. This bends
    texture coordinates, not the region silhouette; it is not a mesh warp.

    The result retains source alpha and, by default, modulates material color
    with source luminance. ``neutralize_material_shading`` optionally reduces
    broad illumination baked into the supplied material before mapping; this
    is a texture adjustment, not geometry deformation. The returned image is
    the region crop, not a full atlas. Sampling and compositing use bounded
    blocks, subject to the atlas pixel limit, a conservative memory estimate
    and mesh raster-work limits.
    Atlas coordinates are available for planar mapping;
    a non-repeating material is fitted to the atlas instead of the region.
    ``contour_sample_points`` optionally overrides material coordinates at
    silhouette vertices without changing the region geometry or source alpha.
    ``interior_sample_points`` places local interior silhouette sampling
    handles with normalized material coordinates.
    ``cancel_event`` may be a threading.Event-like object. Cancellation raises
    ``AtlasMaterialCancelled`` without returning a partial image. Checks occur
    between mask blocks, sampling chunks and preparation stages, not inside
    Pillow calls or shape rasterization. The result, shape and perspective
    masks, and prepared material tile can still be full resolution.
    ``progress_callback(completed_pixels, total_pixels)`` receives an initial
    zero, updates after blocks, and the total only after successful rendering.
    An RGBA TileDocument may also supply the source, with a region bounded by
    ``MAX_MATERIAL_PIXELS``; only source windows are read. The return value is
    still a Pillow region crop. Atlas-fit material preparation retains its
    existing pixel limit.
    """
    from .atlas_document import TileDocument

    _check_material_cancel(cancel_event)
    document_source = isinstance(original, TileDocument)
    if document_source:
        if original.mode != "RGBA":
            raise ValueError("Material document must be RGBA")
    else:
        _validate_atlas(original)
    _validate_atlas(material)
    if progress_callback is not None and not callable(progress_callback):
        raise ValueError("Material progress callback must be callable")
    box = _region_box(region, original.size)
    width, height = box[2] - box[0], box[3] - box[1]
    if document_source and width * height > MAX_MATERIAL_PIXELS:
        raise ValueError("Material document region exceeds the 4,000,000-pixel working limit")
    transform_numbers = (opacity, scale, rotation, direction, variation)
    if (any(not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(value) for value in transform_numbers)
            or not 0 <= opacity <= 1
            or not 0.05 <= scale <= 16
            or not 0 <= variation <= 1
            or type(offset) not in (tuple, list) or len(offset) != 2
            or any(type(value) is not int for value in offset)
            or type(repeat_x) is not int or not 1 <= repeat_x <= 32
            or type(repeat_y) is not int or not 1 <= repeat_y <= 32
            or mapping not in ("planar", "radial", "perspective", "mesh", "silhouette_mesh")
            or coordinate_space not in ("region", "atlas")
            or (coordinate_space == "atlas" and mapping not in ("planar", "radial"))
            or type(bend) not in (tuple, list) or len(bend) != 2
            or any(type(value) not in (int, float) or not math.isfinite(value)
                   or not -1 <= value <= 1 for value in bend)
            or type(radial_center) not in (tuple, list) or len(radial_center) != 2
            or any(type(value) not in (int, float) or isinstance(value, bool)
                   or not math.isfinite(value) or not 0 <= value <= 1
                   for value in radial_center)
            or type(radial_radius) not in (int, float) or isinstance(radial_radius, bool)
            or not math.isfinite(radial_radius) or not 0.05 <= radial_radius <= 4
            or type(radial_aspect) not in (int, float) or isinstance(radial_aspect, bool)
            or not math.isfinite(radial_aspect) or not 0.1 <= radial_aspect <= 10
            or type(radial_seam_width) is not int or not 0 <= radial_seam_width <= 64
            or (mapping != "planar" and any(bend))
            or type(repeat) is not bool or type(preserve_shading) is not bool
            or type(neutralize_material_shading) is not bool
            or (variation > 0 and not repeat)):
        raise ValueError("Invalid material transform")
    if type(mirror) is bool:
        mirror_axes = (mirror, mirror)
    elif (type(mirror) in (tuple, list) and len(mirror) == 2
          and all(type(value) is bool for value in mirror)):
        mirror_axes = tuple(mirror)
    else:
        raise ValueError("mirror must be a bool or a horizontal/vertical bool pair")
    if mask is not None and (not isinstance(mask, Image.Image) or mask.size != (width, height)):
        raise ValueError("Material mask must match the region dimensions")
    perspective_quad = None
    if mapping == "perspective":
        if (type(perspective_points) not in (tuple, list) or len(perspective_points) != 4
                or any(type(point) not in (tuple, list) or len(point) != 2
                       or any(not isinstance(value, (int, float)) or isinstance(value, bool)
                              or not math.isfinite(value) for value in point)
                       for point in perspective_points)):
            raise ValueError("Perspective mapping requires four finite region-local points")
        perspective_quad = tuple((float(point[0]), float(point[1]))
                                 for point in perspective_points)
    elif perspective_points is not None:
        raise ValueError("perspective_points are only valid for perspective mapping")

    mesh_triangles = None
    if mapping != "silhouette_mesh" and contour_sample_points is not None:
        raise ValueError("contour_sample_points are only valid for silhouette mesh mapping")
    if mapping != "silhouette_mesh" and interior_sample_points is not None:
        raise ValueError("interior_sample_points are only valid for silhouette mesh mapping")
    if mapping == "mesh":
        if mesh_sample_points is not None:
            raise ValueError("mesh_sample_points are only valid for silhouette mesh mapping")
        if width < 2 or height < 2:
            raise ValueError("Mesh mapping requires a region at least 2 by 2")
        if mesh_points is not None:
            mesh_triangles = validate_material_mesh(
                mesh_points,
                mesh_rows=mesh_rows,
                mesh_columns=mesh_columns,
                resolution=mesh_resolution,
            )
            identity = ((1/3, 1/3), (2/3, 1/3), (1/3, 2/3), (2/3, 2/3))
            if tuple(tuple(p) for p in mesh_points) in (
                    identity, tuple(tuple(round(v, 4) for v in p) for p in identity)):
                mesh_triangles = None
            if (mesh_triangles is not None
                    and width * height * len(mesh_triangles) > MESH_MAX_PIXEL_TESTS):
                raise ValueError("Mesh exceeds the raster work budget; reduce region size or grid resolution")
    elif mapping == "silhouette_mesh":
        if mesh_points is not None:
            raise ValueError("mesh_points are only valid for fixed-boundary mesh mapping")
        if width < 2 or height < 2 or mesh_rows is None or mesh_columns is None:
            raise ValueError("Silhouette mesh mapping requires a region and explicit grid resolution")
        if mesh_sample_points is None:
            mesh_sample_points = [
                (x / (mesh_columns - 1), y / (mesh_rows - 1))
                for y in range(mesh_rows) for x in range(mesh_columns)
            ]
        mesh_triangles = build_silhouette_mapping_triangles(
            region, mesh_sample_points, mesh_rows, mesh_columns,
            contour_sample_points, interior_sample_points,
        )
    elif mesh_points is not None:
        raise ValueError("mesh_points are only valid for mesh mapping")
    elif mesh_sample_points is not None:
        raise ValueError("mesh_sample_points are only valid for silhouette mesh mapping")

    if perspective_quad is not None:
        _material_perspective_transform(perspective_quad)

    _check_material_cancel(cancel_event)
    if repeat:
        tile_width = max(1, round(material.width * scale))
        tile_height = max(1, round(material.height * scale))
        if tile_width * tile_height > MAX_ATLAS_PIXELS:
            raise ValueError("Scaled material tile exceeds the pixel working limit")
    elif mapping in ("planar", "mesh"):
        tile_width, tile_height = (
            original.size if coordinate_space == "atlas" else (width, height)
        )
    else:
        tile_width, tile_height = material.size
    if document_source and tile_width * tile_height > MAX_ATLAS_PIXELS:
        raise ValueError("Fitted material tile exceeds the pixel working limit")
    # Account for the result, full-region masks, caller-owned multi-region
    # intermediates, tile preparation/cache, and bounded block/sampling work.
    block_pixels = min(width, _MATERIAL_RENDER_BLOCK_WIDTH) * min(
    height, _MATERIAL_RENDER_BLOCK_HEIGHT
    )
    estimated_bytes = (
        width * height * 9 + tile_width * tile_height * 24
        + material.width * material.height * 4
        + (3 * original.cache_bytes + width * height * 9
           if document_source else original.width * original.height * 9)
        + block_pixels * 48 + 16 * 1024 * 1024
    )
    if neutralize_material_shading:
        estimated_bytes += material.width * material.height * 48
    if estimated_bytes > _MATERIAL_FULL_RES_BUDGET_BYTES:
        raise ValueError("Material region exceeds the estimated memory working limit")
    generated_mask = None
    perspective_mask = None
    tile = None
    result = None
    tile_pixels = None
    tile_size = None
    try:
        if progress_callback is not None:
            progress_callback(0, width * height)
            _check_material_cancel(cancel_event)
        generated_mask = _region_shape_mask((width, height), region)
        if perspective_quad is not None:
            perspective_mask = Image.new("L", (width, height), 0)
            ImageDraw.Draw(perspective_mask).polygon(
                [(round(x), round(y)) for x, y in perspective_quad], fill=255
            )

        _check_material_cancel(cancel_event)
        if (_tile_cache is not None and "pixels" in _tile_cache
                and "size" in _tile_cache):
            tile_pixels = _tile_cache["pixels"]
            tile_size = _tile_cache["size"]
        else:
            material_for_tile = material.convert("RGBA")
            try:
                if neutralize_material_shading:
                    try:
                        normalized = neutralize_texture_shading(
                            material_for_tile,
                            cancel_check=cancel_event.is_set if cancel_event is not None else None,
                        )
                    except AtlasProcessingCancelled as error:
                        raise AtlasMaterialCancelled(
                            "Atlas material mapping was cancelled"
                        ) from error
                    material_for_tile.close()
                    material_for_tile = normalized
                if repeat:
                    tile = material_for_tile.resize(
                        (tile_width, tile_height), Image.Resampling.LANCZOS
                    )
                elif mapping in ("planar", "mesh"):
                    tile = ImageOps.fit(
                        material_for_tile,
                        original.size if coordinate_space == "atlas" else (width, height),
                        method=Image.Resampling.LANCZOS, centering=(0.5, 0.5),
                    )
                else:
                    tile = material_for_tile.copy()
            finally:
                material_for_tile.close()
            if tile.width * tile.height > MAX_ATLAS_PIXELS:
                raise ValueError("Scaled material tile exceeds the pixel working limit")
            if mapping == "radial" and radial_seam_width:
                seamless = correct_wrapping(
                    tile, horizontal=True, blend_width=radial_seam_width,
                )
                tile.close()
                tile = seamless
            tile_size = tile.size
            with closing(tile.convert("RGB")) as tile_rgb:
                tile_pixels = np.asarray(tile_rgb, dtype=np.uint8)
            tile.close()
            tile = None
            if _tile_cache is not None:
                _tile_cache["size"] = tile_size
                _tile_cache["pixels"] = tile_pixels
        _check_material_cancel(cancel_event)
        result = Image.new("RGBA", (width, height))
        try:
            completed = 0
            for block in _material_blocks(width, height, cancel_event):
                _check_material_cancel(cancel_event)
                source_box = (box[0] + block[0], box[1] + block[1],
                              box[0] + block[2], box[1] + block[3])
                material_rgb = _material_map(
                    (width, height), tile, mapping=mapping, angle=rotation + direction,
                    offset=offset, repeat=repeat, mirror=mirror_axes, variation=variation,
                    repeat_x=repeat_x, repeat_y=repeat_y,
                    perspective_points=perspective_quad, mesh_triangles=mesh_triangles,
                    bend=tuple(bend),
                    coordinate_origin=box[:2] if coordinate_space == "atlas" else (0, 0),
                    coordinate_size=original.size if coordinate_space == "atlas" else None,
                    tile_pixels=tile_pixels, tile_size=tile_size,
                    radial_center=tuple(radial_center),
                    radial_radius=radial_radius, radial_aspect=radial_aspect,
                    cancel_event=cancel_event, output_box=block,
                )
                try:
                    with closing(original.crop(source_box)) as crop, \
                            closing(crop.convert("RGBA")) as source, \
                            closing(source.convert("RGB")) as original_rgb:
                        if preserve_shading:
                            shaded = preserve_reference_shading(material_rgb, original_rgb)
                            material_rgb.close()
                            material_rgb = shaded
                        with ExitStack() as masks:
                            opacity_mask = masks.enter_context(
                                closing(Image.new("L", source.size, round(opacity * 255)))
                            )
                            region_mask = None
                            for part in (mask, generated_mask, perspective_mask):
                                if part is not None:
                                    mask_crop = masks.enter_context(closing(part.crop(block)))
                                    part_mask = masks.enter_context(closing(mask_crop.convert("L")))
                                    if region_mask is None:
                                        region_mask = part_mask
                                    else:
                                        region_mask = masks.enter_context(closing(
                                            ImageChops.multiply(region_mask, part_mask)
                                        ))
                            if region_mask is not None:
                                blend_mask = ImageChops.multiply(opacity_mask, region_mask)
                            else:
                                blend_mask = opacity_mask.copy()
                            with closing(blend_mask), \
                                    closing(Image.composite(material_rgb, original_rgb, blend_mask)) as blended, \
                                    closing(source.getchannel("A")) as alpha:
                                channels = blended.split()
                                try:
                                    with closing(Image.merge("RGBA", (*channels, alpha))) as merged:
                                        result.paste(merged, block[:2])
                                finally:
                                    for channel in channels:
                                        channel.close()
                finally:
                    material_rgb.close()
                completed += (block[2] - block[0]) * (block[3] - block[1])
                if progress_callback is not None and completed < width * height:
                    progress_callback(completed, width * height)
            _check_material_cancel(cancel_event)
            if progress_callback is not None:
                progress_callback(width * height, width * height)
                _check_material_cancel(cancel_event)
            return result
        except BaseException:
            result.close()
            raise
    finally:
        if tile is not None:
            tile.close()
        if generated_mask is not None:
            generated_mask.close()
        if perspective_mask is not None:
            perspective_mask.close()


def apply_material_regions(
    original: Image.Image,
    regions: list[dict],
    material: Image.Image,
    **options,
) -> Image.Image:
    """Apply one material mapping to unlocked regions in one atlas.

    Locked shapes take precedence over overlapping unlocked shapes. Overlapping
    unlocked shapes are sampled from the original, so they are blended once.
    Planar and radial mapping share atlas coordinates across regions. Perspective,
    fixed mesh, and silhouette mesh mappings are evaluated independently in each
    selected region's local coordinates. Perspective points may be supplied as
    normalized region coordinates with ``perspective_normalized=True``; omitted
    points use each region's full rectangular extent.
    ``cancel_event`` is passed to each mapping; cancellation closes intermediate
    images and never returns a partially modified atlas. Mask preparation checks
    cancellation between blocks; the output, protection mask, each region mask,
    and each mapped region remain full-resolution allocations.
    Progress counts the bounding-box pixels of unlocked regions, including
    overlaps and masked pixels; the total is reported only after all are pasted.
    RGBA TileDocument inputs dispatch to ``apply_material_document`` and return
    an independent document, subject to that API's smaller region-work limit.
    """
    from .atlas_document import TileDocument

    if isinstance(original, TileDocument):
        return apply_material_document(original, regions, material, **options)
    return _apply_material_regions(original, regions, material, **options)


def apply_material_document(original, regions: list[dict], material: Image.Image, **options):
    """Return an independent RGBA TileDocument with selected material edits.

    Options and pixel/protection semantics match ``apply_material_regions``.
    Source sampling uses a private disk-backed snapshot, never a full atlas
    image. All region bounding boxes, including locked ones, must total at most
    ``MAX_MATERIAL_PIXELS``. Region masks and mapped crops remain bounded Pillow
    allocations; mappings are not split into artificial tiles or re-originated.
    Non-repeating planar atlas-fit is rejected above ``MAX_ATLAS_PIXELS`` because
    the existing sampler prepares an atlas-sized material tile. The Builder's
    Pillow atlas cap is unchanged. Close the returned document explicitly.
    Cancellation or callback errors close every private document.
    """
    from .atlas_document import TileDocument

    if not isinstance(original, TileDocument) or original.mode != "RGBA":
        raise ValueError("Material document must be an RGBA TileDocument")
    cancel_event = options.get("cancel_event")
    _check_material_cancel(cancel_event)

    def cancel_check():
        _check_material_cancel(cancel_event)
        return False

    with original.snapshot(cancel_check=cancel_check) as source:
        return _apply_material_regions(source, copy.deepcopy(regions), material, **options)


def _apply_material_regions(original, regions, material, **options):
    from .atlas_document import TileDocument

    document_source = isinstance(original, TileDocument)
    cancel_event = options.get("cancel_event")
    _check_material_cancel(cancel_event)
    if not document_source:
        _validate_atlas(original)
    if type(regions) is not list or len(regions) > MAX_REGIONS:
        raise ValueError("Invalid or oversized region list")
    mapping = options.get("mapping", "planar")
    if ("coordinate_space" in options or "_tile_cache" in options
            or mapping not in (
                "planar", "radial", "perspective", "mesh", "silhouette_mesh",
            )):
        raise ValueError("Invalid multi-region material mapping")
    perspective_normalized = options.get("perspective_normalized", False)
    if (type(perspective_normalized) is not bool
            or (perspective_normalized and mapping != "perspective")):
        raise ValueError("Invalid normalized perspective option")
    perspective_points_by_region = options.get(
        "perspective_points_by_region", {},
    )
    mirror_by_region = options.get("mirror_by_region", {})
    if type(mirror_by_region) is not dict:
        raise ValueError("Invalid per-region mirror settings")
    for index, mirror_value in mirror_by_region.items():
        if (type(index) is not int or not 0 <= index < len(regions)
                or type(mirror_value) is not bool):
            raise ValueError("Invalid per-region mirror settings")
    if type(perspective_points_by_region) is not dict:
        raise ValueError("Invalid per-region perspective landmarks")
    for index, points in perspective_points_by_region.items():
        if (type(index) is not int or not 0 <= index < len(regions)
                or mapping != "perspective" or not perspective_normalized
                or type(points) not in (tuple, list) or len(points) != 4
                or any(
                    type(point) not in (tuple, list) or len(point) != 2
                    or any(type(value) not in (int, float)
                           or not math.isfinite(value) or not 0 <= value <= 1
                           for value in point)
                    for point in points
                )):
            raise ValueError("Invalid per-region perspective landmarks")
    material_options = dict(options)
    material_options.pop("perspective_normalized", None)
    material_options.pop("perspective_points_by_region", None)
    material_options.pop("mirror_by_region", None)
    progress_callback = material_options.pop("progress_callback", None)
    if progress_callback is not None and not callable(progress_callback):
        raise ValueError("Material progress callback must be callable")
    boxes = [_region_box(region, original.size) for region in regions]
    unlocked = [(index, region, box)
                for index, (region, box) in enumerate(zip(regions, boxes))
                if not region.get("locked", False)]
    if not unlocked:
        raise ValueError("No unlocked regions")
    region_limit = MAX_MATERIAL_PIXELS if document_source else MAX_ATLAS_PIXELS
    if sum((box[2] - box[0]) * (box[3] - box[1])
           for box in boxes) > region_limit:
        raise ValueError("Material regions exceed the total pixel working limit")
    total_pixels = sum((box[2] - box[0]) * (box[3] - box[1])
                       for _, _, box in unlocked)

    def cancel_check():
        _check_material_cancel(cancel_event)
        return False

    protected = (TileDocument(original.size, "L", original.tile_size, original.cache_bytes)
                 if document_source else Image.new("L", original.size, 0))
    output = None
    tile_cache = {}
    mirrored_material = None
    mirrored_tile_cache = {}
    try:
        if progress_callback is not None:
            progress_callback(0, total_pixels)
            _check_material_cancel(cancel_event)
        for region, box in zip(regions, boxes):
            _check_material_cancel(cancel_event)
            if not region.get("locked", False):
                continue
            shape = _region_shape_mask(
                (region["width"], region["height"]), region
            )
            if shape is not None:
                try:
                    if document_source:
                        with protected.crop(box) as previous:
                            previous.paste(255, (0, 0), shape)
                            protected.paste(previous, box, cancel_check=cancel_check)
                    else:
                        protected.paste(255, box[:2], shape)
                finally:
                    shape.close()
            else:
                if document_source:
                    with Image.new("L", (region["width"], region["height"]), 255) as full:
                        protected.paste(full, box, cancel_check=cancel_check)
                else:
                    ImageDraw.Draw(protected).rectangle(
                        (box[0], box[1], box[2] - 1, box[3] - 1), fill=255
                    )
        output = (original.copy(cancel_check=cancel_check) if document_source
                  else original.convert("RGBA"))
        completed_pixels = 0
        for index, region, box in unlocked:
            _check_material_cancel(cancel_event)
            width, height = region["width"], region["height"]
            shape = Image.new("L", (width, height))
            try:
                region_mask = _region_shape_mask(shape.size, region)
                with closing(region_mask) if region_mask is not None else nullcontext():
                    for block in _material_blocks(width, height, cancel_event):
                        _check_material_cancel(cancel_event)
                        source_box = (box[0] + block[0], box[1] + block[1],
                                      box[0] + block[2], box[1] + block[3])
                        with ExitStack() as masks:
                            crop = masks.enter_context(closing(original.crop(source_box)))
                            rgba = masks.enter_context(closing(crop.convert("RGBA")))
                            alpha = masks.enter_context(closing(rgba.getchannel("A")))
                            block_shape = masks.enter_context(
                                closing(alpha.point(lambda value: 255 if value else 0))
                            )
                            if region_mask is not None:
                                local_mask = masks.enter_context(closing(region_mask.crop(block)))
                                block_shape = masks.enter_context(
                                    closing(ImageChops.multiply(block_shape, local_mask))
                                )
                            locked = masks.enter_context(closing(protected.crop(source_box)))
                            allowed = masks.enter_context(closing(ImageChops.invert(locked)))
                            block_shape = masks.enter_context(
                                closing(ImageChops.multiply(block_shape, allowed))
                            )
                            shape.paste(block_shape, block[:2])
                region_options = material_options
                region_material = material
                region_tile_cache = tile_cache
                if mirror_by_region.get(index, False):
                    if mirrored_material is None:
                        mirrored_material = ImageOps.mirror(material)
                    region_material = mirrored_material
                    region_tile_cache = mirrored_tile_cache
                coordinate_space = (
                    "atlas" if mapping in ("planar", "radial") else "region"
                )
                if mapping == "perspective":
                    region_options = dict(region_options)
                    points = perspective_points_by_region.get(
                        index, material_options.get("perspective_points"),
                    )
                    if points is None:
                        region_options["perspective_points"] = (
                            (0, 0), (region["width"] - 1, 0),
                            (region["width"] - 1, region["height"] - 1),
                            (0, region["height"] - 1),
                        )
                    elif perspective_normalized:
                        region_options["perspective_points"] = tuple(
                            (float(point[0]) * max(0, region["width"] - 1),
                             float(point[1]) * max(0, region["height"] - 1))
                            for point in points
                        )
                if progress_callback is not None:
                    region_options = dict(region_options)

                    def report_region_progress(completed, _total):
                        progress = completed_pixels + completed
                        if completed and progress < total_pixels:
                            progress_callback(progress, total_pixels)

                    region_options["progress_callback"] = report_region_progress
                with closing(apply_material(
                    original, region, region_material, mask=shape,
                    coordinate_space=coordinate_space,
                    _tile_cache=region_tile_cache, **region_options,
                )) as replacement:
                    _check_material_cancel(cancel_event)
                    if document_source:
                        with output.crop(box) as previous:
                            previous.paste(replacement, (0, 0), shape)
                            output.paste(previous, box, cancel_check=cancel_check)
                    else:
                        output.paste(replacement, box[:2], shape)
                completed_pixels += region["width"] * region["height"]
            finally:
                shape.close()
        _check_material_cancel(cancel_event)
        if progress_callback is not None:
            progress_callback(total_pixels, total_pixels)
            _check_material_cancel(cancel_event)
        return output
    except BaseException:
        if output is not None:
            output.close()
        raise
    finally:
        protected.close()
        for cache in (tile_cache, mirrored_tile_cache):
            cache.clear()
        if mirrored_material is not None:
            mirrored_material.close()


def correct_wrapping(
    image: Image.Image,
    *,
    horizontal: bool = False,
    vertical: bool = False,
    blend_width: int = 8,
    strength: float = 1.0,
    protected: Image.Image | None = None,
    cancel_event=None,
    _in_place: bool = False,
) -> Image.Image:
    """Blend opposite edge bands with bounded memory and alpha preservation.

    ``_in_place`` is reserved for callers that own a private image snapshot;
    cancellation may leave that private image partially corrected.
    """
    _validate_atlas(image)
    if (type(horizontal) is not bool or type(vertical) is not bool
            or type(blend_width) is not int or blend_width < 1
            or not math.isfinite(strength) or not 0 <= strength <= 1
            or (protected is not None and protected.size != image.size)
            or type(_in_place) is not bool
            or (_in_place and image.mode != "RGBA")):
        raise ValueError("Invalid wrapping correction settings")
    source = (
        image if _in_place or image.mode == "RGBA"
        else image.convert("RGBA")
    )
    owns_source = source is not image
    output = source if _in_place else source.copy()
    height, width = image.height, image.width
    horizontal_band = min(blend_width, width // 2) if horizontal else 0
    vertical_band = min(blend_width, height // 2) if vertical else 0

    def read_pixels(source_image, box, *, flip_x=False, flip_y=False):
        with source_image.crop(box) as crop:
            with crop.convert("RGBA") as rgba:
                pixels = np.asarray(rgba).copy()
        if flip_y:
            pixels = pixels[::-1]
        if flip_x:
            pixels = pixels[:, ::-1]
        return pixels

    def read_protection(box, *, flip_x=False, flip_y=False):
        if protected is None:
            return None
        with protected.crop(box) as crop:
            with crop.convert("L") as mask:
                pixels = np.asarray(mask) > 0
        if flip_y:
            pixels = pixels[::-1]
        if flip_x:
            pixels = pixels[:, ::-1]
        return pixels

    def write_pixels(box, pixels, *, flip_x=False, flip_y=False):
        if flip_y:
            pixels = pixels[::-1]
        if flip_x:
            pixels = pixels[:, ::-1]
        with Image.fromarray(pixels, "RGBA") as tile:
            output.paste(tile, box[:2])

    def blend_pair(first, second, weights):
        weights = np.asarray(weights, dtype=np.float32)
        if weights.ndim == 1:
            weights = weights[None, :, None]
        elif weights.ndim == 2:
            weights = weights[:, :, None]
        first_rgb = first[:, :, :3].copy()
        second_rgb = second[:, :, :3].copy()
        average = (first_rgb.astype(np.float32)
                   + second_rgb.astype(np.float32)) * 0.5
        first[:, :, :3] = np.rint(
            first_rgb * (1 - weights) + average * weights
        ).astype(np.uint8)
        second[:, :, :3] = np.rint(
            second_rgb * (1 - weights) + average * weights
        ).astype(np.uint8)
        return first_rgb, second_rgb

    try:
        if horizontal_band:
            first_row = vertical_band if vertical_band else 0
            last_row = height - vertical_band if vertical_band else height
            for (left, top, right, bottom), _expanded in iter_tiles(
                    (0, first_row, horizontal_band, last_row),
                    cancel_check=(cancel_event.is_set if cancel_event is not None else None)):
                first_box = (left, top, right, bottom)
                second_box = (width - right, top, width - left, bottom)
                first = read_pixels(source, first_box)
                second = read_pixels(source, second_box, flip_x=True)
                depths = np.arange(left, right, dtype=np.float32)
                weights = strength * (1.0 - depths / horizontal_band)
                first_original, second_original = blend_pair(first, second, weights)
                first_protection = read_protection(first_box)
                second_protection = read_protection(second_box, flip_x=True)
                if first_protection is not None:
                    first[:, :, :3] = np.where(
                        first_protection[:, :, None],
                        first_original, first[:, :, :3],
                    )
                    second[:, :, :3] = np.where(
                        second_protection[:, :, None],
                        second_original,
                        second[:, :, :3],
                    )
                write_pixels(first_box, first)
                write_pixels(second_box, second, flip_x=True)

        if vertical_band:
            first_column = horizontal_band if horizontal_band else 0
            last_column = width - horizontal_band if horizontal_band else width
            for (left, top, right, bottom), _expanded in iter_tiles(
                    (first_column, 0, last_column, vertical_band),
                    cancel_check=(cancel_event.is_set if cancel_event is not None else None)):
                first_box = (left, top, right, bottom)
                second_box = (left, height - bottom, right, height - top)
                first = read_pixels(source, first_box)
                second = read_pixels(source, second_box, flip_y=True)
                depths = np.arange(top, bottom, dtype=np.float32)
                weights = strength * (1.0 - depths / vertical_band)
                first_original, second_original = blend_pair(first, second, weights[:, None])
                first_protection = read_protection(first_box)
                second_protection = read_protection(second_box, flip_y=True)
                if first_protection is not None:
                    first[:, :, :3] = np.where(
                        first_protection[:, :, None],
                        first_original, first[:, :, :3],
                    )
                    second[:, :, :3] = np.where(
                        second_protection[:, :, None],
                        second_original,
                        second[:, :, :3],
                    )
                write_pixels(first_box, first)
                write_pixels(second_box, second, flip_y=True)

        if horizontal_band and vertical_band:
            for (left, top, right, bottom), _expanded in iter_tiles(
                    (0, 0, horizontal_band, vertical_band),
                    cancel_check=(cancel_event.is_set if cancel_event is not None else None)):
                boxes = (
                    (left, top, right, bottom),
                    (width - right, top, width - left, bottom),
                    (left, height - bottom, right, height - top),
                    (width - right, height - bottom, width - left, height - top),
                )
                flips = ((False, False), (False, True), (True, False), (True, True))
                corners = [
                    read_pixels(source, box, flip_x=flip_x, flip_y=flip_y)
                    for box, (flip_y, flip_x) in zip(boxes, flips)
                ]
                h_weights = strength * (
                    1 - np.arange(left, right, dtype=np.float32) / horizontal_band
                )
                v_weights = strength * (
                    1 - np.arange(top, bottom, dtype=np.float32) / vertical_band
                )
                weights = np.maximum(v_weights[:, None], h_weights[None, :])[:, :, None]
                average = np.zeros((bottom - top, right - left, 3), dtype=np.float32)
                for corner in corners:
                    average += corner[:, :, :3].astype(np.float32)
                average *= 0.25
                for box, corner, (flip_y, flip_x) in zip(boxes, corners, flips):
                    original_rgb = corner[:, :, :3].copy()
                    blended = np.rint(
                        original_rgb * (1 - weights) + average * weights
                    ).astype(np.uint8)
                    corner[:, :, :3] = blended
                    corner_protection = read_protection(
                        box, flip_x=flip_x, flip_y=flip_y
                    )
                    if corner_protection is not None:
                        corner[:, :, :3] = np.where(
                            corner_protection[:, :, None],
                            original_rgb, corner[:, :, :3],
                        )
                    write_pixels(box, corner, flip_x=flip_x, flip_y=flip_y)
        return output
    except Exception:
        if not _in_place:
            output.close()
        raise
    finally:
        if owns_source:
            source.close()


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
        mask = _region_shape_mask(
            (box[2] - box[0], box[3] - box[1]), region
        )
        if mask is None:
            return None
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


def correct_linked_edges_many(
    image: Image.Image,
    links: list[tuple[dict, str, dict, str, bool]],
    *,
    blend_width: int = 1,
    strength: float = 1.0,
    protected: Image.Image | None = None,
) -> Image.Image:
    """Blend several linked edges simultaneously, averaging shared corner edits."""
    _validate_atlas(image)
    if (type(links) is not list or not links or len(links) > 1024
            or type(blend_width) is not int or not 1 <= blend_width <= 1024
            or not math.isfinite(strength) or not 0 <= strength <= 1
            or (protected is not None and protected.size != image.size)):
        raise ValueError("Invalid multi-edge correction settings")

    rgba = image.convert("RGBA")
    try:
        original = np.asarray(rgba, dtype=np.uint8).copy()
    finally:
        rgba.close()
    protection = None
    if protected is not None:
        protected_l = protected.convert("L")
        try:
            protection = np.asarray(protected_l) > 0
        finally:
            protected_l.close()

    edge_names = {"left", "right", "top", "bottom"}
    height, width = original.shape[:2]
    endpoint_indices = []
    endpoint_targets = []
    endpoint_weights = []
    sample_count = 0

    def edge_shape(edge: str, box: tuple[int, int, int, int]) -> tuple[int, int]:
        box_width, box_height = box[2] - box[0], box[3] - box[1]
        return (box_height, box_width) if edge in {"left", "right"} else (box_width, box_height)

    def positions(
        edge: str, box: tuple[int, int, int, int],
        along: np.ndarray, depth: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        x0, y0, x1, y1 = box
        if edge == "left":
            return x0 + depth, y0 + along
        if edge == "right":
            return x1 - 1 - depth, y0 + along
        if edge == "top":
            return x0 + along, y0 + depth
        return x0 + along, y1 - 1 - depth

    def shape_mask(region: dict, box: tuple[int, int, int, int]) -> np.ndarray | None:
        mask = _region_shape_mask((box[2] - box[0], box[3] - box[1]), region)
        if mask is None:
            return None
        try:
            return np.asarray(mask) > 0
        finally:
            mask.close()

    for link in links:
        if (type(link) not in (tuple, list) or len(link) != 5
                or type(link[1]) is not str or link[1] not in edge_names
                or type(link[3]) is not str or link[3] not in edge_names
                or type(link[4]) is not bool):
            raise ValueError("Invalid multi-edge link")
        first_region, first_edge, second_region, second_edge, reverse_alignment = link
        first_box = _region_box(first_region, image.size)
        second_box = _region_box(second_region, image.size)
        first_length, first_depth = edge_shape(first_edge, first_box)
        second_length, second_depth = edge_shape(second_edge, second_box)
        band_width = min(blend_width, first_depth, second_depth)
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
            extent = (
                first_box[2] - first_box[0]
                if first_edge in {"left", "right"}
                else first_box[3] - first_box[1]
            )
            band_width = min(band_width, extent // 2)
        pair_samples = first_length * band_width
        sample_count += pair_samples
        if sample_count > 500_000:
            raise ValueError("Multi-edge correction exceeds the sample working limit")

        along_first = np.arange(first_length, dtype=np.int64)
        if first_length == 1 or second_length == 1:
            along_second = np.zeros(first_length, dtype=np.int64)
        else:
            fraction = along_first / (first_length - 1)
            if reverse_alignment:
                fraction = 1 - fraction
            along_second = np.rint(fraction * (second_length - 1)).astype(np.int64)
        depths = np.arange(band_width, dtype=np.int64)[None, :]
        first_x, first_y = positions(first_edge, first_box, along_first[:, None], depths)
        second_x, second_y = positions(second_edge, second_box, along_second[:, None], depths)
        first_x, first_y = np.broadcast_arrays(first_x, first_y)
        second_x, second_y = np.broadcast_arrays(second_x, second_y)
        valid = (first_x != second_x) | (first_y != second_y)

        first_mask = shape_mask(first_region, first_box)
        second_mask = shape_mask(second_region, second_box)
        if first_mask is not None:
            valid &= first_mask[
                first_y - first_box[1], first_x - first_box[0]
            ]
        if second_mask is not None:
            valid &= second_mask[
                second_y - second_box[1], second_x - second_box[0]
            ]
        if not np.any(valid):
            continue

        first_colors = original[first_y, first_x, :3]
        second_colors = original[second_y, second_x, :3]
        targets = (
            first_colors.astype(np.float32) + second_colors.astype(np.float32)
        ) * 0.5
        weights = np.broadcast_to(
            strength * (blend_width - depths) / blend_width, valid.shape
        )
        valid &= weights > 0
        if not np.any(valid):
            continue
        target_colors = targets[valid]
        pair_weights = weights[valid]
        first_indices = first_y[valid] * width + first_x[valid]
        second_indices = second_y[valid] * width + second_x[valid]
        if protection is None:
            first_allowed = second_allowed = np.ones(first_indices.size, dtype=bool)
        else:
            first_allowed = ~protection.ravel()[first_indices]
            second_allowed = ~protection.ravel()[second_indices]
        endpoint_indices.extend((first_indices[first_allowed], second_indices[second_allowed]))
        endpoint_targets.extend((target_colors[first_allowed], target_colors[second_allowed]))
        endpoint_weights.extend((pair_weights[first_allowed], pair_weights[second_allowed]))

    if not endpoint_indices:
        return Image.fromarray(original, "RGBA")

    indices = np.concatenate(endpoint_indices)
    targets = np.concatenate(endpoint_targets)
    weights = np.concatenate(endpoint_weights).astype(np.float32, copy=False)
    unique_indices, inverse = np.unique(indices, return_inverse=True)
    target_sums = np.zeros((unique_indices.size, 3), dtype=np.float32)
    weight_sums = np.zeros(unique_indices.size, dtype=np.float32)
    strongest_weights = np.zeros(unique_indices.size, dtype=np.float32)
    np.add.at(target_sums, inverse, targets * weights[:, None])
    np.add.at(weight_sums, inverse, weights)
    np.maximum.at(strongest_weights, inverse, weights)
    target_average = target_sums / weight_sums[:, None]
    original_flat = original.reshape(-1, 4)
    source_colors = original_flat[unique_indices, :3].astype(np.float32)
    original_flat[unique_indices, :3] = np.rint(
        source_colors * (1 - strongest_weights[:, None])
        + target_average * strongest_weights[:, None]
    ).astype(np.uint8)
    return Image.fromarray(original, "RGBA")


def tiled_preview(
    image: Image.Image,
    columns: int = 3,
    rows: int = 3,
    *,
    mirror_x: bool = False,
    mirror_y: bool = False,
    radial_segments: int | None = None,
) -> Image.Image:
    _validate_atlas(image)
    if (type(columns) is not int or type(rows) is not int
            or not 1 <= columns <= 8 or not 1 <= rows <= 8
            or type(mirror_x) is not bool or type(mirror_y) is not bool
            or (radial_segments is None
                and image.width * columns * image.height * rows > MAX_ATLAS_PIXELS)):
        raise ValueError("Tile preview exceeds supported dimensions")
    if radial_segments is not None and (
        type(radial_segments) is not int or not 2 <= radial_segments <= 32
        or image.width * image.height * radial_segments > MAX_RADIAL_PREVIEW_WORK
    ):
        raise ValueError("Radial preview exceeds supported dimensions")
    preview = None
    source = None
    try:
        source = image if image.mode == "RGBA" else image.convert("RGBA")
        if radial_segments is not None:
            width, height = image.size
            center = (width / 2, height / 2)
            radius = math.hypot(width, height)
            angle_step = 360 / radial_segments
            preview = Image.new("RGBA", image.size, (0, 0, 0, 0))
            for segment in range(radial_segments):
                start = math.radians(segment * angle_step)
                end = math.radians((segment + 1) * angle_step)
                arc_steps = max(2, math.ceil(radius * (end - start) / 2))
                points = [center]
                points.extend(
                    (
                        center[0] + radius * math.cos(start + (end - start) * step / arc_steps),
                        center[1] + radius * math.sin(start + (end - start) * step / arc_steps),
                    )
                    for step in range(arc_steps + 1)
                )
                mask = Image.new("L", image.size, 0)
                try:
                    ImageDraw.Draw(mask).polygon(points, fill=255)
                    rotated = source.rotate(
                        -segment * angle_step,
                        resample=Image.Resampling.BICUBIC,
                        expand=False,
                        fillcolor=(0, 0, 0, 0),
                    )
                    try:
                        preview.paste(rotated, (0, 0), mask)
                    finally:
                        rotated.close()
                finally:
                    mask.close()
            return preview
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


def _validate_project(document: dict, *, max_pixels=None) -> dict:
    if max_pixels is None:
        max_pixels = MAX_ATLAS_PIXELS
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
            or size[0] * size[1] > max_pixels):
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
        allowed = {
            "name", "x", "y", "width", "height", "group", "locked",
            "points", "mask_runs", "contours", "fold_guides",
        }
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
        if "mask_runs" in region:
            _validate_mask_runs(
                region["mask_runs"], (region["width"], region["height"])
            )
        if "contours" in region:
            _validate_contours(
                region["contours"], (region["width"], region["height"])
            )
        if "fold_guides" in region:
            guides = region["fold_guides"]
            if type(guides) is not list or len(guides) > 32:
                raise ValueError("Invalid or oversized clothing fold-guide list")
            for guide in guides:
                if (type(guide) is not dict
                        or set(guide) != {"start", "end", "strength"}):
                    raise ValueError("Invalid saved clothing fold guide")
                start, end, strength = (
                    guide["start"], guide["end"], guide["strength"]
                )
                if (type(start) is not list or len(start) != 2
                        or type(end) is not list or len(end) != 2
                        or any(type(value) not in (int, float)
                               or isinstance(value, bool)
                               or not math.isfinite(value)
                               or not 0 <= value <= 1
                               for value in (*start, *end))
                        or type(strength) not in (int, float)
                        or isinstance(strength, bool)
                        or not math.isfinite(strength)
                        or not -100 <= strength <= 100
                        or math.dist(start, end) < 0.02):
                    raise ValueError("Invalid saved clothing fold-guide values")
        if sum(field in region for field in ("points", "mask_runs", "contours")) > 1:
            raise ValueError("Saved regions cannot combine shape representations")
        names.add(name)
    if type(document["settings"]) is not dict:
        raise ValueError("Invalid atlas project settings")
    if "shading_layers" in document["settings"]:
        from .texture_atlas_shading_layers import validate_shading_layers
        layers = document["settings"]["shading_layers"]
        # Unmasked layers have no size-dependent data. Keep existing mask and
        # depth-map limits for larger tile documents.
        layer_size = size
        if (size[0] * size[1] > MAX_ATLAS_PIXELS and type(layers) is list
                and all(type(layer) is dict and layer.get("mask") is None
                        and layer.get("depth_map") is None for layer in layers)):
            layer_size = (1, 1)
        validate_shading_layers(layers, layer_size)
    working_png = document["working_png"]
    if working_png is not None:
        if type(working_png) is not str or len(working_png) > MAX_PROJECT_BYTES:
            raise ValueError("Invalid embedded atlas image")
        try:
            raw = base64.b64decode(working_png, validate=True)
            if len(raw) > MAX_ATLAS_PIXELS * 4 + 1024 * 1024:
                raise ValueError("Embedded atlas image exceeds the size limit")
            with _BytesViewReader(raw) as stream:
                with closing(Image.open(stream)) as image:
                    if image.format != "PNG" or list(image.size) != size or getattr(image, "n_frames", 1) != 1:
                        raise ValueError("Embedded atlas image does not match project dimensions")
                    image.verify()
        except Exception as error:
            raise ValueError(f"Invalid embedded atlas image: {error}") from error
    return document


_MAX_PROJECT_TILES = 65_536
_MAX_PROJECT_CENTRAL_DIRECTORY_BYTES = 8 * 1024 * 1024


class _TiledProject(dict):
    """Project metadata with an independently owned, non-JSON tile document."""

    def __init__(self, metadata, tile_document):
        super().__init__(metadata)
        self.tile_document = tile_document

    def close(self):
        if getattr(self, "tile_document", None) is not None:
            self.tile_document.close()
            self.tile_document = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        self.close()

    def copy(self):
        return type(self)(self, None if self.tile_document is None
                          else self.tile_document.copy())

    def __copy__(self):
        return self.copy()

    def __deepcopy__(self, memo):
        result = type(self)(copy.deepcopy(dict(self), memo),
                            None if self.tile_document is None
                            else self.tile_document.copy())
        memo[id(self)] = result
        return result


def _project_tiles(size, tile_size):
    if type(tile_size) is not int or tile_size < 1:
        raise ValueError("Invalid project tile size")
    width, height = size
    count = ((width + tile_size - 1) // tile_size
             * ((height + tile_size - 1) // tile_size))
    if count > _MAX_PROJECT_TILES:
        raise ValueError("Too many project tiles")
    for y in range(0, height, tile_size):
        for x in range(0, width, tile_size):
            right, bottom = min(x + tile_size, width), min(y + tile_size, height)
            yield {"path": f"tiles/{x}_{y}.rgba", "x": x, "y": y,
                   "width": right - x, "height": bottom - y}


def _project_progress(progress, completed, total):
    if progress is not None:
        progress(completed, total)


def _save_tiled_project(path, document, working_image, cancel_check, progress):
    if working_image.mode != "RGBA":
        raise ValueError("Tiled project image must be RGBA")
    tiles = list(_project_tiles(document["size"], working_image.tile_size))
    manifest = {"format": "formatomancer-texture-atlas-tiles", "version": 2,
                "project": document, "mode": "RGBA",
                "tile_size": working_image.tile_size, "tiles": tiles}
    encoded = json.dumps(manifest, ensure_ascii=True, separators=(",", ":"),
                         allow_nan=False).encode("ascii")
    if len(encoded) > MAX_PROJECT_BYTES:
        raise ValueError("Atlas project metadata exceeds the 96 MiB limit")
    check_cancelled(cancel_check)
    _project_progress(progress, 0, len(tiles))
    # A snapshot prevents edits made during compression from mixing revisions.
    snapshot = working_image.copy(cancel_check=cancel_check)
    try:
        with staged_output_path(path, preserve_existing_mode=True) as staged:
            with open(staged, "w+b") as handle:
                with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED,
                                     allowZip64=True) as archive:
                    archive.writestr("metadata.json", encoded)
                    for index, tile in enumerate(tiles, 1):
                        check_cancelled(cancel_check)
                        x, y = tile["x"], tile["y"]
                        box = (x, y, x + tile["width"], y + tile["height"])
                        with snapshot.crop(box) as image:
                            archive.writestr(tile["path"], image.tobytes())
                        _project_progress(progress, index, len(tiles))
                handle.flush()
                os.fsync(handle.fileno())
            check_cancelled(cancel_check)
    finally:
        snapshot.close()


def save_project(path: str | os.PathLike, source_path: str, image_size: tuple[int, int],
                 regions: list[dict], settings: dict | None = None,
                 working_image: Image.Image | None = None, *,
                 cancel_check=None, progress=None) -> None:
    """Atomically save legacy JSON or a tile-document ZIP.

    Progress receives (completed, total); cancellation raises
    AtlasProcessingCancelled without replacing the destination.
    """
    from .atlas_document import MAX_DOCUMENT_PIXELS, TileDocument

    check_cancelled(cancel_check)
    document = {
        "format": "formatomancer-texture-atlas",
        "version": 1,
        "source": str(Path(source_path).resolve()),
        "size": list(image_size),
        "regions": regions,
        "settings": settings or {},
        "working_png": None,
    }
    if working_image is not None:
        if not isinstance(working_image, TileDocument):
            _validate_atlas(working_image)
        if working_image.size != tuple(image_size):
            raise ValueError("Embedded atlas image dimensions do not match project")
    _validate_project(document, max_pixels=MAX_DOCUMENT_PIXELS
                      if isinstance(working_image, TileDocument) else None)
    if isinstance(working_image, TileDocument):
        _save_tiled_project(path, document, working_image, cancel_check, progress)
        return
    encoder = json.JSONEncoder(
        ensure_ascii=True, separators=(",", ":"), allow_nan=False,
    )
    _project_progress(progress, 0, 1)
    with staged_output_path(path, preserve_existing_mode=True) as staged:
        with (nullcontext(None) if working_image is None else
              tempfile.TemporaryFile(mode="w+b", dir=Path(staged).parent)) as png_copy:
            with open(staged, "wb") as handle:
                writer = _ProjectPayloadWriter(handle, cancel_check)
                if working_image is None:
                    for chunk in encoder.iterencode(document):
                        writer.write(chunk.encode("ascii"))
                else:
                    metadata = {key: value for key, value in document.items()
                                if key != "working_png"}
                    final_chunk = ""
                    for chunk in encoder.iterencode(metadata):
                        if final_chunk:
                            writer.write(final_chunk.encode("ascii"))
                        final_chunk = chunk
                    if not final_chunk.endswith("}"):
                        raise ValueError("Invalid atlas project serialization")
                    writer.write((final_chunk[:-1] + ',"working_png":"').encode("ascii"))
                    png_writer = _Base64ProjectWriter(writer, png_copy)
                    working_image.save(png_writer, format="PNG")
                    png_writer.finish()
                    writer.write(b'"}')
                handle.flush()
                os.fsync(handle.fileno())
            if png_copy is not None:
                png_copy.flush()
                png_copy.seek(0)
                try:
                    with closing(Image.open(png_copy)) as image:
                        if (image.format != "PNG" or list(image.size) != list(image_size)
                                or getattr(image, "n_frames", 1) != 1):
                            raise ValueError(
                                "Embedded atlas image does not match project dimensions"
                            )
                        image.verify()
                except Exception as error:
                    raise ValueError(f"Invalid embedded atlas image: {error}") from error
            _project_progress(progress, 1, 1)
            check_cancelled(cancel_check)


def _strict_project_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate atlas project JSON field")
        result[key] = value
    return result


def _invalid_project_constant(value):
    raise ValueError("Invalid atlas project JSON constant")


def _finite_project_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid atlas project JSON number")
    return number


def _preflight_project_zip(handle):
    """Bound and count central-directory records before ZipFile allocates them."""
    from .atlas_document import MAX_DOCUMENT_PIXELS

    file_size = os.fstat(handle.fileno()).st_size
    if file_size > MAX_PROJECT_BYTES + MAX_DOCUMENT_PIXELS * 4 + 16 * 1024 * 1024:
        raise ValueError("Atlas project archive exceeds the size limit")
    end = zipfile._EndRecData(handle)
    if end is None:
        raise ValueError("Invalid atlas project archive end record")
    count = end[zipfile._ECD_ENTRIES_TOTAL]
    directory_size = end[zipfile._ECD_SIZE]
    directory_offset = end[zipfile._ECD_OFFSET]
    directory_end = end[zipfile._ECD_LOCATION]
    if (end[zipfile._ECD_DISK_NUMBER] != 0
            or end[zipfile._ECD_DISK_START] != 0
            or end[zipfile._ECD_ENTRIES_THIS_DISK] != count
            or not 1 <= count <= _MAX_PROJECT_TILES + 1
            or directory_size > _MAX_PROJECT_CENTRAL_DIRECTORY_BYTES
            or directory_offset + directory_size != directory_end
            or directory_end > file_size
            or len(end[zipfile._ECD_COMMENT]) != end[zipfile._ECD_COMMENT_SIZE]):
        raise ValueError("Invalid atlas project central directory")
    handle.seek(directory_offset)
    actual = 0
    while handle.tell() < directory_end:
        remaining = directory_end - handle.tell()
        if remaining < zipfile.sizeCentralDir:
            raise ValueError("Invalid atlas project central directory")
        header = handle.read(zipfile.sizeCentralDir)
        if len(header) != zipfile.sizeCentralDir:
            raise ValueError("Truncated atlas project central directory")
        fields = struct.unpack(zipfile.structCentralDir, header)
        if fields[zipfile._CD_SIGNATURE] != zipfile.stringCentralDir:
            raise ValueError("Invalid atlas project central directory entry")
        length = (fields[zipfile._CD_FILENAME_LENGTH]
                  + fields[zipfile._CD_EXTRA_FIELD_LENGTH]
                  + fields[zipfile._CD_COMMENT_LENGTH])
        if length > directory_end - handle.tell():
            raise ValueError("Invalid atlas project central directory entry")
        handle.seek(length, os.SEEK_CUR)
        actual += 1
        if actual > count or actual > _MAX_PROJECT_TILES + 1:
            raise ValueError("Too many atlas project archive entries")
    if actual != count:
        raise ValueError("Invalid atlas project archive entry count")
    return handle


def _load_tiled_project(path, cancel_check, progress):
    from .atlas_document import MAX_DIMENSION, MAX_DOCUMENT_PIXELS, MAX_TILE_SIZE, TileDocument

    result = None
    try:
        with open(path, "rb") as handle, zipfile.ZipFile(_preflight_project_zip(handle), "r") as archive:
            infos = archive.infolist()
            if not infos or len(infos) > _MAX_PROJECT_TILES + 1:
                raise ValueError("Invalid atlas project archive entries")
            names = [info.filename for info in infos]
            if len(set(names)) != len(names) or "metadata.json" not in names:
                raise ValueError("Duplicate or missing atlas project entries")
            for info in infos:
                if (info.is_dir() or info.flag_bits & 1
                        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or info.file_size < 0 or info.compress_size < 0):
                    raise ValueError("Unsupported atlas project entry")
            meta_info = archive.getinfo("metadata.json")
            if meta_info.file_size > MAX_PROJECT_BYTES:
                raise ValueError("Atlas project metadata exceeds the 96 MiB limit")
            check_cancelled(cancel_check)
            with archive.open(meta_info) as stream:
                raw = stream.read(MAX_PROJECT_BYTES + 1)
            if len(raw) != meta_info.file_size:
                raise ValueError("Invalid atlas project metadata size")
            manifest = json.loads(raw, object_pairs_hook=_strict_project_object,
                                  parse_constant=_invalid_project_constant,
                                  parse_float=_finite_project_float)
            if (type(manifest) is not dict
                    or set(manifest) != {"format", "version", "project", "mode", "tile_size", "tiles"}
                    or manifest["format"] != "formatomancer-texture-atlas-tiles"
                    or type(manifest["version"]) is not int or manifest["version"] != 2
                    or manifest["mode"] != "RGBA"):
                raise ValueError("Invalid tiled atlas project metadata")
            metadata = manifest["project"]
            if (type(metadata) is not dict or type(metadata.get("version")) is not int
                    or metadata.get("working_png") is not None):
                raise ValueError("Invalid tiled atlas project fields")
            _validate_project(metadata, max_pixels=MAX_DOCUMENT_PIXELS)
            if (max(metadata["size"]) > MAX_DIMENSION
                    or type(manifest["tile_size"]) is not int
                    or not 1 <= manifest["tile_size"] <= MAX_TILE_SIZE):
                raise ValueError("Invalid atlas project tile dimensions")
            expected = list(_project_tiles(metadata["size"], manifest["tile_size"]))
            tiles = manifest["tiles"]
            if type(tiles) is not list or len(tiles) != len(expected):
                raise ValueError("Invalid atlas project tile list")
            for tile, required in zip(tiles, expected):
                if (type(tile) is not dict or set(tile) != set(required)
                        or any(type(tile[key]) is not type(value) or tile[key] != value
                               for key, value in required.items())):
                    raise ValueError("Invalid atlas project tile description")
            if set(names) != {"metadata.json", *(tile["path"] for tile in expected)}:
                raise ValueError("Unexpected atlas project archive entries")
            for tile in expected:
                info = archive.getinfo(tile["path"])
                if info.file_size != tile["width"] * tile["height"] * 4:
                    raise ValueError("Invalid atlas project tile byte size")
            _project_progress(progress, 0, len(expected))
            check_cancelled(cancel_check)
            result = TileDocument(tuple(metadata["size"]), mode="RGBA",
                                  tile_size=manifest["tile_size"])
            for index, tile in enumerate(expected, 1):
                check_cancelled(cancel_check)
                size = tile["width"] * tile["height"] * 4
                with archive.open(tile["path"]) as stream:
                    pixels = stream.read(size + 1)
                if len(pixels) != size:
                    raise ValueError("Invalid atlas project tile byte size")
                with Image.frombytes("RGBA", (tile["width"], tile["height"]), pixels) as image:
                    result.paste(image, (tile["x"], tile["y"]))
                _project_progress(progress, index, len(expected))
            check_cancelled(cancel_check)
            loaded = _TiledProject(metadata, result)
            result = None
            return loaded
    except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeError, json.JSONDecodeError,
            RecursionError, NotImplementedError) as error:
        raise ValueError("Invalid tiled atlas project archive") from error
    finally:
        if result is not None:
            result.close()


def load_project(path: str | os.PathLike, *, cancel_check=None, progress=None) -> dict:
    """Load project metadata; tiled results own a closeable tile_document."""
    check_cancelled(cancel_check)
    with open(path, "rb") as handle:
        signature = handle.read(4)
    if signature.startswith(b"PK"):
        return _load_tiled_project(path, cancel_check, progress)
    _project_progress(progress, 0, 1)
    with open(path, "rb") as handle:
        payload = handle.read(MAX_PROJECT_BYTES + 1)
    check_cancelled(cancel_check)
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError("Atlas project exceeds the 96 MiB limit")
    try:
        document = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid atlas project JSON") from error
    del payload
    result = _validate_project(document)
    _project_progress(progress, 1, 1)
    check_cancelled(cancel_check)
    return result


def decode_project_image(document: dict) -> Image.Image | None:
    if isinstance(document, _TiledProject):
        from .atlas_document import MAX_DOCUMENT_PIXELS
        _validate_project(dict(document), max_pixels=MAX_DOCUMENT_PIXELS)
        if document.tile_document is None:
            raise ValueError("Tiled atlas project is closed")
        return document.tile_document.to_image()
    document = _validate_project(document)
    if document["working_png"] is None:
        return None
    raw = base64.b64decode(document["working_png"], validate=True)
    with _BytesViewReader(raw) as stream, closing(Image.open(stream)) as image:
        image.load()
        return image.convert("RGBA")


def decode_project_document(document: dict, *, cancel_check=None, progress=None):
    """Return an independently owned disk-backed image, or None if absent."""
    from .atlas_document import MAX_DOCUMENT_PIXELS, TileDocument

    check_cancelled(cancel_check)
    if isinstance(document, _TiledProject):
        _validate_project(dict(document), max_pixels=MAX_DOCUMENT_PIXELS)
        if document.tile_document is None:
            raise ValueError("Tiled atlas project is closed")
        return document.tile_document.copy(cancel_check=cancel_check, progress=progress)
    document = _validate_project(document)
    if document["working_png"] is None:
        return None
    raw = base64.b64decode(document["working_png"], validate=True)
    with _BytesViewReader(raw) as stream, closing(Image.open(stream)) as image:
        image.load()
        if image.mode == "RGBA":
            return TileDocument.from_image(image, cancel_check=cancel_check, progress=progress)
        with image.convert("RGBA") as rgba:
            return TileDocument.from_image(rgba, cancel_check=cancel_check, progress=progress)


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
