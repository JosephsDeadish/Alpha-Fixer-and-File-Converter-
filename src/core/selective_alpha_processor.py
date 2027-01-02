"""
Selective Alpha processor.

Provides utilities for the Selective Alpha editor:
  - Edge detection (Sobel on grayscale)
  - Edge-constrained flood fill (smart-fill tool)
  - Mask auto-correct (snap drawn mask boundary to nearby edges)
  - Applying per-zone alpha values to the final image
  - Auto-detection of distinct alpha zones in a source image
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from PIL import Image

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NUM_ZONES = 40

# Semi-transparent overlay colors (R, G, B, overlay-alpha) for up to 40 zones.
# overlay-alpha = 130 ≈ 51 % opacity so the source image stays visible.
# The palette cycles through a range of well-separated hues so that even images
# with many distinct alpha levels get clearly distinguishable highlight colours.
ZONE_COLORS: list[tuple[int, int, int, int]] = [
    (255,  50,  50, 170),   # zone 0  – Red
    ( 50, 210,  50, 170),   # zone 1  – Green
    ( 50, 120, 255, 170),   # zone 2  – Blue
    (255, 220,  30, 170),   # zone 3  – Yellow
    (210,  50, 255, 170),   # zone 4  – Purple
    ( 30, 230, 230, 170),   # zone 5  – Cyan
    (255, 130,  30, 170),   # zone 6  – Orange
    (255,  80, 190, 170),   # zone 7  – Pink
    ( 80, 255, 170, 170),   # zone 8  – Mint
    (180, 110,  40, 170),   # zone 9  – Brown
    (255, 255,  50, 170),   # zone 10 – Lime Yellow
    ( 50, 255, 255, 170),   # zone 11 – Sky Cyan
    (255,  50, 255, 170),   # zone 12 – Magenta
    (155, 255,  50, 170),   # zone 13 – Yellow-Green
    ( 50, 155, 255, 170),   # zone 14 – Cornflower
    (255, 155,  50, 170),   # zone 15 – Peach
    (155,  50, 255, 170),   # zone 16 – Violet
    ( 50, 255, 155, 170),   # zone 17 – Sea Green
    (255,  50, 155, 170),   # zone 18 – Rose
    (155, 200, 255, 170),   # zone 19 – Periwinkle
    (230,  50,  50, 170),   # zone 20 – Crimson
    ( 50, 230, 110, 170),   # zone 21 – Jade
    ( 80,  80, 255, 170),   # zone 22 – Indigo
    (255, 210,  50, 170),   # zone 23 – Gold
    (190,  80, 240, 170),   # zone 24 – Lavender
    ( 50, 210, 210, 170),   # zone 25 – Teal
    (240, 110,  40, 170),   # zone 26 – Tangerine
    (240, 130, 180, 170),   # zone 27 – Blush
    (120, 240, 200, 170),   # zone 28 – Seafoam
    (175,  90,  40, 170),   # zone 29 – Copper
    (210, 240,  40, 170),   # zone 30 – Chartreuse
    ( 40, 230, 255, 170),   # zone 31 – Aqua
    (255,  40, 230, 170),   # zone 32 – Fuchsia
    (100, 240,  40, 170),   # zone 33 – Grass
    ( 40, 130, 240, 170),   # zone 34 – Denim
    (240, 150,  40, 170),   # zone 35 – Amber
    (150,  40, 240, 170),   # zone 36 – Plum
    ( 40, 240, 130, 170),   # zone 37 – Emerald
    (240,  40, 130, 170),   # zone 38 – Berry
    (120, 180, 240, 170),   # zone 39 – Steel Blue
]

# Human-readable zone names shown in the UI.
ZONE_NAMES: list[str] = [
    "Zone 1 – Red",
    "Zone 2 – Green",
    "Zone 3 – Blue",
    "Zone 4 – Yellow",
    "Zone 5 – Purple",
    "Zone 6 – Cyan",
    "Zone 7 – Orange",
    "Zone 8 – Pink",
    "Zone 9 – Mint",
    "Zone 10 – Brown",
    "Zone 11 – Lime Yellow",
    "Zone 12 – Sky Cyan",
    "Zone 13 – Magenta",
    "Zone 14 – Yellow-Green",
    "Zone 15 – Cornflower",
    "Zone 16 – Peach",
    "Zone 17 – Violet",
    "Zone 18 – Sea Green",
    "Zone 19 – Rose",
    "Zone 20 – Periwinkle",
    "Zone 21 – Crimson",
    "Zone 22 – Jade",
    "Zone 23 – Indigo",
    "Zone 24 – Gold",
    "Zone 25 – Lavender",
    "Zone 26 – Teal",
    "Zone 27 – Tangerine",
    "Zone 28 – Blush",
    "Zone 29 – Seafoam",
    "Zone 30 – Copper",
    "Zone 31 – Chartreuse",
    "Zone 32 – Aqua",
    "Zone 33 – Fuchsia",
    "Zone 34 – Grass",
    "Zone 35 – Denim",
    "Zone 36 – Amber",
    "Zone 37 – Plum",
    "Zone 38 – Emerald",
    "Zone 39 – Berry",
    "Zone 40 – Steel Blue",
]

# ---------------------------------------------------------------------------
# Edge detection
# ---------------------------------------------------------------------------


def detect_edges(img: Image.Image) -> np.ndarray:
    """Return a float32 edge-strength map in [0, 1] for *img*.

    Uses a vectorised 3×3 Sobel operator applied to the BT.601 luminance
    channel.  The result array has shape ``(height, width)``.

    Parameters
    ----------
    img : PIL Image (any mode)

    Returns
    -------
    float32 ndarray, shape (h, w), values in [0.0, 1.0]
    """
    rgba = img.convert("RGBA") if img.mode != "RGBA" else img
    try:
        arr = np.asarray(rgba, dtype=np.float32)
    finally:
        if rgba is not img:
            rgba.close()

    # BT.601 luminance
    lum = (0.299 * arr[:, :, 0]
           + 0.587 * arr[:, :, 1]
           + 0.114 * arr[:, :, 2])

    # Pad with edge-reflection so the output has the same size as the input.
    padded = np.pad(lum, 1, mode="edge")

    # Sobel X (horizontal gradient)
    gx = (
        (padded[:-2, 2:] - padded[:-2, :-2])
        + 2.0 * (padded[1:-1, 2:] - padded[1:-1, :-2])
        + (padded[2:, 2:] - padded[2:, :-2])
    )
    # Sobel Y (vertical gradient)
    gy = (
        (padded[2:, :-2] - padded[:-2, :-2])
        + 2.0 * (padded[2:, 1:-1] - padded[:-2, 1:-1])
        + (padded[2:, 2:] - padded[:-2, 2:])
    )

    mag = np.sqrt(gx * gx + gy * gy)
    max_val = float(mag.max())
    if max_val > 0.0:
        mag /= max_val
    return mag.astype(np.float32)


# ---------------------------------------------------------------------------
# Edge-constrained flood fill
# ---------------------------------------------------------------------------


def edge_flood_fill(
    seed: tuple[int, int],
    edge_map: np.ndarray,
    threshold: float = 0.15,
) -> np.ndarray:
    """Return a boolean mask from *seed* that stops at strong edges.

    Uses an iterative DFS (depth-first stack) so it never hits Python
    recursion limits on large images.

    Parameters
    ----------
    seed      : ``(x, y)`` pixel coordinate in image space (col, row).
    edge_map  : float32 (h, w) array from :func:`detect_edges`.
    threshold : pixels with edge strength >= threshold block expansion.
                Must be in [0.0, 1.0].

    Returns
    -------
    bool ndarray, shape (h, w)
    """
    if not (0.0 <= threshold <= 1.0):
        import warnings
        warnings.warn(
            f"edge_flood_fill: threshold={threshold!r} is outside [0.0, 1.0]; "
            "clamping to valid range.",
            UserWarning,
            stacklevel=2,
        )
        threshold = max(0.0, min(1.0, threshold))

    h, w = edge_map.shape
    x0, y0 = int(seed[0]), int(seed[1])
    result = np.zeros((h, w), dtype=bool)

    if not (0 <= x0 < w and 0 <= y0 < h):
        return result
    if edge_map[y0, x0] >= threshold:
        return result

    visited = np.zeros((h, w), dtype=bool)
    stack: list[tuple[int, int]] = [(x0, y0)]
    visited[y0, x0] = True

    while stack:
        x, y = stack.pop()
        result[y, x] = True
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < w and 0 <= ny < h and not visited[ny, nx]:
                visited[ny, nx] = True
                if edge_map[ny, nx] < threshold:
                    stack.append((nx, ny))

    return result


# ---------------------------------------------------------------------------
# Mask dilation helper (pure numpy, no scipy)
# ---------------------------------------------------------------------------


def _dilate_mask(mask: np.ndarray, radius: int) -> np.ndarray:
    """4-connected binary dilation of *mask* by *radius* pixels.

    Each iteration expands the mask by one pixel in all four cardinal
    directions.  Implemented with numpy pad/slice arithmetic to avoid
    per-pixel Python loops.
    """
    if radius <= 0 or not mask.any():
        return mask.copy()
    result = mask.copy()
    for _ in range(radius):
        padded = np.pad(result, 1, constant_values=False)
        result = (
            padded[1:-1, 1:-1]              # original pixels (keep existing set)
            | padded[:-2, 1:-1] | padded[2:, 1:-1]
            | padded[1:-1, :-2] | padded[1:-1, 2:]
        )
    return result


# ---------------------------------------------------------------------------
# Auto-correct: snap drawn mask to nearby strong edges
# ---------------------------------------------------------------------------


def autocorrect_mask(
    drawn_mask: np.ndarray,
    edge_map: np.ndarray,
    search_radius: int = 12,
    edge_threshold: float = 0.25,
) -> np.ndarray:
    """Snap the boundary of *drawn_mask* toward nearby strong edges.

    After a freehand stroke is drawn *approximately* around an object, this
    function incorporates any strong-edge pixels that fall within
    *search_radius* pixels of the current mask boundary.  This lets the
    selection "snap" to the object's actual silhouette without requiring
    perfect tracing.

    Parameters
    ----------
    drawn_mask     : bool (h, w) ndarray – the user's drawn selection.
    edge_map       : float32 (h, w) from :func:`detect_edges`.
    search_radius  : maximum search distance in pixels.
    edge_threshold : minimum edge strength to qualify as a snap target.

    Returns
    -------
    bool ndarray (h, w) – original mask expanded to include nearby edges.
    """
    if not drawn_mask.any():
        return drawn_mask.copy()

    strong = edge_map >= edge_threshold
    if not strong.any():
        return drawn_mask.copy()

    # Boundary = 1-pixel shell just outside the current mask.
    dilated_1 = _dilate_mask(drawn_mask, 1)
    boundary = dilated_1 & ~drawn_mask

    if not boundary.any():
        return drawn_mask.copy()

    # Expand the boundary outward by search_radius to create a search zone.
    search_zone = _dilate_mask(boundary, search_radius)
    search_zone &= ~drawn_mask          # exclude the mask interior

    # Any strong-edge pixel inside the search zone is added to the mask.
    new_edges = search_zone & strong
    return drawn_mask | new_edges


# ---------------------------------------------------------------------------
# Apply per-zone alpha values
# ---------------------------------------------------------------------------


def apply_selective_alpha(
    img: Image.Image,
    zone_masks: list[Optional[np.ndarray]],
    zone_alphas: list[int],
    zone_enabled: Optional[list[bool]] = None,
    zone_priorities: Optional[list[int]] = None,
    reference_alpha: Optional[np.ndarray] = None,
    reference_mask: Optional[np.ndarray] = None,
) -> Image.Image:
    """Return a new RGBA image with per-zone alpha values applied.

    By default, Zone 0 has the *highest* priority, preserving legacy output.
    Optional ``zone_enabled`` values exclude masks from output without
    changing their stored coverage. Optional ``zone_priorities`` values use
    larger integers for higher priority; ties are resolved by lower zone
    index. Pixels not covered by an enabled zone keep their original alpha.

    Parameters
    ----------
    img         : source PIL Image (any mode).
    zone_masks  : list of :data:`NUM_ZONES` bool ndarray (h, w), or ``None``
                  for an empty / unused zone.
    zone_alphas : list of :data:`NUM_ZONES` int values in [0, 255].
    zone_enabled: optional list of per-zone output flags.
    zone_priorities: optional list of integer priorities; larger values win.

    Returns
    -------
    A new RGBA PIL Image.

    Raises
    ------
    ValueError
        If ``zone_masks`` or ``zone_alphas`` do not each have exactly
        :data:`NUM_ZONES` elements.
    """
    if len(zone_masks) != NUM_ZONES:
        raise ValueError(
            f"zone_masks must have exactly {NUM_ZONES} elements, "
            f"got {len(zone_masks)}"
        )
    if len(zone_alphas) != NUM_ZONES:
        raise ValueError(
            f"zone_alphas must have exactly {NUM_ZONES} elements, "
            f"got {len(zone_alphas)}"
        )
    if zone_enabled is not None and len(zone_enabled) != NUM_ZONES:
        raise ValueError(
            f"zone_enabled must have exactly {NUM_ZONES} elements, "
            f"got {len(zone_enabled)}"
        )
    if zone_priorities is not None and len(zone_priorities) != NUM_ZONES:
        raise ValueError(
            f"zone_priorities must have exactly {NUM_ZONES} elements, "
            f"got {len(zone_priorities)}"
        )
    if reference_alpha is not None and (
        not isinstance(reference_alpha, np.ndarray)
        or reference_alpha.ndim != 2
        or reference_alpha.shape != (img.height, img.width)
        or reference_alpha.dtype != np.uint8
    ):
        raise ValueError("Reference alpha must be a same-sized uint8 channel.")
    if reference_mask is not None and (
        not isinstance(reference_mask, np.ndarray)
        or reference_mask.ndim != 2
        or reference_mask.shape != (img.height, img.width)
        or reference_mask.dtype.kind not in "bui"
        or not np.isfinite(reference_mask).all()
        or np.any(reference_mask < 0)
        or np.any(reference_mask > 255)
    ):
        raise ValueError("Reference mask must be a same-sized coverage array.")
    if reference_alpha is not None and reference_mask is None:
        raise ValueError("Reference alpha requires an explicit target mask.")
    out = img.convert("RGBA") if img.mode != "RGBA" else img
    try:
        arr = np.array(out, dtype=np.uint8)
        enabled = zone_enabled if zone_enabled is not None else [True] * NUM_ZONES
        priorities = (
            zone_priorities
            if zone_priorities is not None
            else [NUM_ZONES - index for index in range(NUM_ZONES)]
        )
        order = sorted(
            range(NUM_ZONES),
            key=lambda index: (priorities[index], -index),
        )
        for index in order:
            mask, alpha_val = zone_masks[index], zone_alphas[index]
            if not enabled[index]:
                continue
            if mask is not None and mask.any():
                if mask.dtype == np.bool_:
                    coverage = mask.astype(np.float32)
                else:
                    values = np.asarray(mask, dtype=np.uint8)
                    # Historical masks use 1 or 255 for full coverage. New
                    # brush masks use 2–254 for fractional coverage.
                    strength = np.where(
                        (values == 1) | (values == 255), 255, values
                    )
                    coverage = strength.astype(np.float32) / 255.0
                covered = coverage > 0
                source_alpha = arr[covered, 3].astype(np.float32)
                target_alpha = float(np.clip(alpha_val, 0, 255))
                arr[covered, 3] = np.clip(
                    np.rint(source_alpha * (1.0 - coverage[covered])
                            + target_alpha * coverage[covered]),
                    0, 255,
                ).astype(np.uint8)
        if reference_alpha is not None:
            coverage = (
                np.asarray(reference_mask, dtype=np.float32)
                if reference_mask.dtype == np.bool_
                else np.asarray(reference_mask, dtype=np.float32) / 255.0
            )
            target = coverage > 0
            weights = coverage[target]
            source_values = arr[target, 3].astype(np.float32)
            reference_values = reference_alpha[target].astype(np.float32)
            arr[target, 3] = np.clip(np.rint(
                source_values * (1.0 - weights) + reference_values * weights
            ), 0, 255).astype(np.uint8)
        return Image.fromarray(arr, "RGBA")
    finally:
        if out is not img:
            out.close()


# ---------------------------------------------------------------------------
# Composite helper (used by the canvas for live preview)
# ---------------------------------------------------------------------------


def composite_zones(
    src_rgba: np.ndarray,
    zone_masks: list[Optional[np.ndarray]],
    zone_colors: Optional[list[tuple[int, int, int, int]]] = None,
    show_zero_alpha: bool = False,
) -> np.ndarray:
    """Blend zone-colour overlays onto *src_rgba* and return uint8 RGBA.

    Parameters
    ----------
    src_rgba        : uint8 (h, w, 4) ndarray – source RGBA image.
    zone_masks      : list of :data:`NUM_ZONES` bool (h, w) ndarray or ``None``.
    zone_colors     : optional list of ``(R, G, B, overlay_alpha)`` tuples, one
                      per zone.  When *None* (default) the module-level
                      :data:`ZONE_COLORS` palette is used.  Pass a custom list to
                      support user-chosen zone colours.
    show_zero_alpha : when *True*, pixels whose source alpha is 0 but that fall
                      inside a painted zone have their output alpha lifted to
                      the zone's overlay-alpha so the highlight is visible even
                      on fully-transparent source areas.  Defaults to *False*.

    Returns
    -------
    uint8 ndarray (h, w, 4) – blended composite.

    Raises
    ------
    ValueError
        If ``zone_masks`` does not have exactly :data:`NUM_ZONES` elements.
    """
    if len(zone_masks) != NUM_ZONES:
        raise ValueError(
            f"zone_masks must have exactly {NUM_ZONES} elements, "
            f"got {len(zone_masks)}"
        )
    colors = zone_colors if zone_colors is not None else ZONE_COLORS
    out = src_rgba.astype(np.float32, copy=True)
    for mask, (r, g, b, oa) in zip(zone_masks, colors):
        if mask is None or not mask.any():
            continue
        a = oa / 255.0
        inv_a = 1.0 - a
        out[mask, 0] = out[mask, 0] * inv_a + r * a
        out[mask, 1] = out[mask, 1] * inv_a + g * a
        out[mask, 2] = out[mask, 2] * inv_a + b * a
        if show_zero_alpha:
            # Lift fully-transparent masked pixels so the overlay is visible.
            zero_mask = mask & (src_rgba[:, :, 3] == 0)
            if zero_mask.any():
                out[zero_mask, 3] = float(oa)
    np.clip(out, 0, 255, out=out)
    return out.astype(np.uint8)


# ---------------------------------------------------------------------------
# Auto-detection of distinct alpha zones
# ---------------------------------------------------------------------------


def detect_alpha_zones(
    arr: np.ndarray,
    min_pixel_fraction: float = 0.005,
) -> list[tuple[int, np.ndarray]]:
    """Detect distinct alpha-value zones in an RGBA uint8 array.

    Looks at the alpha channel and identifies pixel groups that share the same
    alpha value.  Only *significant* alpha values — those covering at least
    *min_pixel_fraction* of all pixels — are returned.

    The function returns an empty list when:
      - The array is not RGBA (fewer than 4 channels).
      - Fewer than 2 distinct significant alpha values exist (i.e. the image is
        uniformly transparent or uniformly opaque).

    When the image has more distinct significant alpha values than :data:`NUM_ZONES`
    (e.g. a smooth gradient), the :data:`NUM_ZONES` most pixel-dominant zones are
    still returned so the tool can auto-populate even for complex images.

    Parameters
    ----------
    arr               : uint8 ndarray (h, w, 4) – RGBA source array.
    min_pixel_fraction: minimum fraction of total pixels a unique alpha value
                        must occupy to be considered a zone.  Default 0.5%.

    Returns
    -------
    list of ``(alpha_value, bool_mask)`` tuples, sorted by pixel count
    (largest zone first), at most :data:`NUM_ZONES` entries.
    """
    if arr.ndim != 3 or arr.shape[2] < 4:
        return []

    alpha = arr[:, :, 3]
    total = alpha.size
    min_pixels = max(1, int(total * min_pixel_fraction))

    unique_vals, counts = np.unique(alpha, return_counts=True)

    # Keep only alpha values that represent at least min_pixel_fraction of pixels.
    significant = [
        (int(v), int(c))
        for v, c in zip(unique_vals, counts)
        if c >= min_pixels
    ]

    # Need at least 2 distinct values to auto-populate zones.
    if len(significant) < 2:
        return []

    # Sort by descending pixel count (most common zone first).
    # When there are more distinct values than NUM_ZONES, take only the
    # most significant ones rather than silently giving up – this lets
    # the tool auto-populate even for images with many distinct alpha
    # levels, picking the zones that cover the most pixels.
    significant.sort(key=lambda x: -x[1])
    significant = significant[:NUM_ZONES]

    result: list[tuple[int, np.ndarray]] = []
    for alpha_val, _ in significant:
        bool_mask = alpha == alpha_val
        result.append((alpha_val, bool_mask))

    return result


# ---------------------------------------------------------------------------
# Mask geometric transforms (shift / rotate / scale)
# ---------------------------------------------------------------------------


def shift_mask(mask: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """Translate a uint8 or bool mask by (dx, dy) pixels.

    Pixels that shift outside the image boundary are discarded; the vacated
    area is filled with zeros.  Positive *dx* shifts right, positive *dy*
    shifts down.

    Parameters
    ----------
    mask : uint8 or bool ndarray, shape (h, w)
    dx   : horizontal shift in pixels (right-positive)
    dy   : vertical shift in pixels (down-positive)

    Returns
    -------
    Same dtype ndarray, shape (h, w)
    """
    h, w = mask.shape[:2]
    result = np.zeros_like(mask)
    src_x0 = max(0, -dx)
    src_x1 = min(w, w - dx)
    dst_x0 = max(0,  dx)
    dst_x1 = min(w, w + dx)
    src_y0 = max(0, -dy)
    src_y1 = min(h, h - dy)
    dst_y0 = max(0,  dy)
    dst_y1 = min(h, h + dy)
    if src_x0 < src_x1 and src_y0 < src_y1 and dst_x0 < dst_x1 and dst_y0 < dst_y1:
        result[dst_y0:dst_y1, dst_x0:dst_x1] = mask[src_y0:src_y1, src_x0:src_x1]
    return result


def rotate_mask(mask: np.ndarray, angle_degrees: float,
                center: tuple[float, float] | None = None) -> np.ndarray:
    """Rotate a uint8 or bool mask around *center*, or the image centre.

    Uses PIL nearest-neighbour resampling so the mask stays binary.  Positive
    *angle_degrees* rotates **counter-clockwise** (PIL convention).  The image
    size is unchanged; pixels that rotate outside the bounds are discarded.

    Parameters
    ----------
    mask           : uint8 or bool ndarray, shape (h, w)
    angle_degrees  : rotation angle in degrees (positive = counter-clockwise)

    Returns
    -------
    Same dtype ndarray, shape (h, w)
    """
    original_dtype = mask.dtype
    pil_src = Image.fromarray(mask.astype(np.uint8), mode="L")
    try:
        rotated = pil_src.rotate(
            angle_degrees,
            resample=Image.Resampling.NEAREST,
            expand=False,
            fillcolor=0,
            center=center,
        )
        result = np.array(rotated, dtype=np.uint8)
        rotated.close()
    finally:
        pil_src.close()
    if original_dtype == bool:
        return result > 0
    return result


def scale_mask(mask: np.ndarray, factor: float,
               center: tuple[float, float] | None = None) -> np.ndarray:
    """Scale a uint8 or bool mask about *center*, or the image centre, by *factor*.

    Uses a PIL affine transform with nearest-neighbour resampling so the mask
    stays binary.  *factor* > 1 enlarges the masked region; 0 < *factor* < 1
    shrinks it.  The image size is unchanged.

    Parameters
    ----------
    mask   : uint8 or bool ndarray, shape (h, w)
    factor : scale factor (must be > 0)

    Returns
    -------
    Same dtype ndarray, shape (h, w)

    Raises
    ------
    ValueError
        If *factor* is not positive.
    """
    if factor <= 0.0:
        raise ValueError(f"scale_mask: factor must be positive, got {factor!r}")
    original_dtype = mask.dtype
    h, w = mask.shape[:2]
    inv_f = 1.0 / factor
    cx, cy = center if center is not None else ((w - 1) / 2.0, (h - 1) / 2.0)
    tx = cx * (1.0 - inv_f)
    ty = cy * (1.0 - inv_f)
    pil_src = Image.fromarray(mask.astype(np.uint8), mode="L")
    try:
        transformed = pil_src.transform(
            (w, h),
            Image.Transform.AFFINE,
            (inv_f, 0.0, tx, 0.0, inv_f, ty),
            resample=Image.Resampling.NEAREST,
            fillcolor=0,
        )
        result = np.array(transformed, dtype=np.uint8)
        transformed.close()
    finally:
        pil_src.close()
    if original_dtype == bool:
        return result > 0
    return result

