"""Bounded connected color selection for atlas regions."""
from __future__ import annotations

from PIL import Image, ImageFilter
import numpy as np


MAX_SEED_IMAGE_PIXELS = 1_048_576
MAX_SEED_REGION_RUNS = 8192


def detect_seed_color_region(
    image: Image.Image,
    seed: tuple[int, int],
    *,
    color_tolerance: int = 0,
    alpha_tolerance: int = 255,
    gradient_tolerance: int | None = None,
    texture_tolerance: int | None = None,
    connectivity: int = 4,
) -> dict | None:
    """Return the seed's bounded connected color region, or None for transparency.

    The seed is an (x, y) image coordinate. By default, RGB channels and alpha
    are compared independently to the *seed*, with inclusive 0..255 tolerances.
    If ``gradient_tolerance`` is set, RGB must also stay within that inclusive
    per-channel difference between each pair of neighboring pixels; color and
    alpha tolerances still bound drift from the seed. Fully transparent pixels
    are always excluded, regardless of their hidden RGB. Partially transparent
    pixels are selected normally; their original alpha is not changed.

    The result has atlas-compatible x, y, width, height, and mask_runs fields.
    Runs are sorted [relative_y, inclusive_left, exclusive_right] spans; their
    binary membership must be applied to the original alpha, not substituted
    for it. Excluded pixels, including holes, are absent from the runs.
    ``connectivity`` selects four- or eight-neighbor growth; four-connected is
    the default.
    Invalid arguments, oversized images, and overly fragmented regions raise
    ValueError rather than returning an incomplete result.
    """
    if not isinstance(image, Image.Image):
        raise ValueError("image must be a Pillow image")
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_SEED_IMAGE_PIXELS:
        raise ValueError(f"image exceeds the {MAX_SEED_IMAGE_PIXELS:,}-pixel limit")
    if (type(seed) is not tuple or len(seed) != 2
            or any(type(value) is not int for value in seed)
            or not (0 <= seed[0] < width and 0 <= seed[1] < height)):
        raise ValueError("seed must be an in-bounds (x, y) integer tuple")
    if (type(color_tolerance) is not int or not 0 <= color_tolerance <= 255
            or type(alpha_tolerance) is not int or not 0 <= alpha_tolerance <= 255):
        raise ValueError("tolerances must be integers between 0 and 255")
    if (gradient_tolerance is not None
            and (type(gradient_tolerance) is not int
                 or not 0 <= gradient_tolerance <= 255)):
        raise ValueError("gradient tolerance must be an integer between 0 and 255")
    if (texture_tolerance is not None
            and (type(texture_tolerance) is not int
                 or not 0 <= texture_tolerance <= 255)):
        raise ValueError("texture tolerance must be an integer between 0 and 255")
    if type(connectivity) is not int or connectivity not in (4, 8):
        raise ValueError("connectivity must be 4 or 8")

    rgba = image.convert("RGBA")
    try:
        pixels = np.asarray(rgba).copy()
        x, y = seed
        reference = pixels[y, x]
        if reference[3] == 0:
            return None

        eligible = pixels[:, :, 3] != 0
        alpha = pixels[:, :, 3]
        eligible &= (alpha >= max(0, int(reference[3]) - alpha_tolerance))
        eligible &= (alpha <= min(255, int(reference[3]) + alpha_tolerance))
        comparison_rgb = pixels[:, :, :3].astype(np.int16)
        if texture_tolerance is None:
            for channel in range(3):
                value = int(reference[channel])
                plane = pixels[:, :, channel]
                eligible &= (plane >= max(0, value - color_tolerance))
                eligible &= (plane <= min(255, value + color_tolerance))
        else:
            with Image.fromarray(pixels[:, :, :3], "RGB") as color_image:
                with color_image.filter(ImageFilter.BoxBlur(2)) as smooth:
                    local_rgb = np.asarray(smooth, dtype=np.int16).copy()
            comparison_rgb = local_rgb
            local_reference = local_rgb[y, x]
            eligible &= np.all(
                np.abs(local_rgb - local_reference) <= color_tolerance,
                axis=2,
            )
            luminance = np.clip(
                pixels[:, :, :3].astype(np.float32)
                @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32),
                0, 255,
            ).astype(np.uint8)
            with Image.fromarray(luminance, "L") as luma_image:
                with luma_image.filter(ImageFilter.BoxBlur(2)) as local_mean_image:
                    local_mean = np.asarray(local_mean_image, dtype=np.int16).copy()
            residual = np.abs(
                luminance.astype(np.int16) - local_mean
            ).astype(np.uint8)
            with Image.fromarray(residual, "L") as residual_image:
                with residual_image.filter(ImageFilter.BoxBlur(2)) as texture_image:
                    texture = np.asarray(texture_image, dtype=np.int16).copy()
            eligible &= (
                np.abs(texture - texture[y, x]) <= texture_tolerance
            )
    finally:
        rgba.close()

    horizontal_links = vertical_links = None
    diagonal_down_right = diagonal_down_left = None
    if gradient_tolerance is not None:
        rgb = comparison_rgb
        horizontal_links = np.all(
            np.abs(rgb[:, 1:] - rgb[:, :-1]) <= gradient_tolerance, axis=2
        )
        vertical_links = np.all(
            np.abs(rgb[1:, :, :] - rgb[:-1, :, :]) <= gradient_tolerance, axis=2
        )
        if connectivity == 8:
            diagonal_down_right = np.all(
                np.abs(rgb[1:, 1:, :] - rgb[:-1, :-1, :])
                <= gradient_tolerance, axis=2,
            )
            diagonal_down_left = np.all(
                np.abs(rgb[1:, :-1, :] - rgb[:-1, 1:, :])
                <= gradient_tolerance, axis=2,
            )

    def diagonal_connected(row, column, adjacent, adjacent_column):
        if diagonal_down_right is None:
            return True
        upper_row = min(row, adjacent)
        left_column = min(column, adjacent_column)
        links = (
            diagonal_down_right if (column - adjacent_column) *
            (row - adjacent) > 0 else diagonal_down_left
        )
        return bool(links[upper_row, left_column])

    # Each maximal horizontal span is removed on discovery, so even a complex
    # component is traversed only once and the queue is bounded by the run cap.
    runs = []

    def discover(row: int, column: int) -> int:
        left = column
        while (left > 0 and eligible[row, left - 1]
               and (horizontal_links is None or horizontal_links[row, left - 1])):
            left -= 1
        right = column + 1
        while (right < width and eligible[row, right]
               and (horizontal_links is None or horizontal_links[row, right - 1])):
            right += 1
        eligible[row, left:right] = False
        if len(runs) >= MAX_SEED_REGION_RUNS:
            raise ValueError(f"region exceeds the {MAX_SEED_REGION_RUNS:,}-run limit")
        runs.append((row, left, right))
        return right

    discover(y, x)
    index = 0
    while index < len(runs):
        row, left, right = runs[index]
        index += 1
        for adjacent in (row - 1, row + 1):
            if not 0 <= adjacent < height:
                continue
            start = max(0, left - 1) if connectivity == 8 else left
            end = min(width, right + 1) if connectivity == 8 else right
            column = start
            while column < end:
                if left <= column < right:
                    connected = (vertical_links is None
                                 or vertical_links[min(row, adjacent), column])
                else:
                    source_column = left if column < left else right - 1
                    connected = diagonal_connected(
                        row, source_column, adjacent, column,
                    )
                if eligible[adjacent, column] and connected:
                    column = discover(adjacent, column)
                else:
                    column += 1

    top = min(run[0] for run in runs)
    bottom = max(run[0] for run in runs) + 1
    left = min(run[1] for run in runs)
    right = max(run[2] for run in runs)
    runs.sort()
    return {
        "x": left, "y": top, "width": right - left, "height": bottom - top,
        "mask_runs": [[row - top, start - left, end - left]
                      for row, start, end in runs],
    }


def rank_seed_color_candidates(
    image: Image.Image,
    seed: tuple[int, int],
    *,
    color_tolerance: int = 0,
    alpha_tolerance: int = 255,
    gradient_tolerance: int | None = None,
    texture_tolerance: int | None = None,
    connectivity: int = 4,
    sensitivity: int = 100,
    detector=None,
) -> list[dict]:
    """Return distinct sensitivity candidates ranked by heuristic confidence."""
    if not isinstance(image, Image.Image):
        raise ValueError("image must be a Pillow image")
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_SEED_IMAGE_PIXELS:
        raise ValueError(f"image exceeds the {MAX_SEED_IMAGE_PIXELS:,}-pixel limit")
    if type(sensitivity) is not int or not 25 <= sensitivity <= 200:
        raise ValueError("sensitivity must be an integer between 25 and 200")
    if (type(seed) is not tuple or len(seed) != 2
            or any(type(value) is not int for value in seed)
            or not (0 <= seed[0] < width and 0 <= seed[1] < height)):
        raise ValueError("seed must be an in-bounds (x, y) integer tuple")
    profiles = (("Conservative", 0.72), ("Balanced", 1.0), ("Exploratory", 1.35))
    rgba = image.convert("RGBA")
    try:
        pixels = np.asarray(rgba).copy()
    finally:
        rgba.close()
    feature_rgb = pixels[:, :, :3].astype(np.int16)
    texture_feature = None
    if texture_tolerance is not None:
        with Image.fromarray(pixels[:, :, :3], "RGB") as color_image:
            with color_image.filter(ImageFilter.BoxBlur(2)) as smooth:
                feature_rgb = np.asarray(smooth, dtype=np.int16).copy()
        luminance = np.clip(
            pixels[:, :, :3].astype(np.float32)
            @ np.asarray([0.2126, 0.7152, 0.0722], dtype=np.float32),
            0, 255,
        ).astype(np.uint8)
        with Image.fromarray(luminance, "L") as luma_image:
            with luma_image.filter(ImageFilter.BoxBlur(2)) as local_mean_image:
                local_mean = np.asarray(local_mean_image, dtype=np.int16).copy()
        residual = np.abs(luminance.astype(np.int16) - local_mean).astype(np.uint8)
        with Image.fromarray(residual, "L") as residual_image:
            with residual_image.filter(ImageFilter.BoxBlur(2)) as texture_image:
                texture_feature = np.asarray(texture_image, dtype=np.int16).copy()
    x, y = seed
    candidates = []
    detect = detector or detect_seed_color_region
    seen = set()
    for label, profile in profiles:
        factor = profile * sensitivity / 100
        region = detect(
            image, seed,
            color_tolerance=min(255, round(color_tolerance * factor)),
            alpha_tolerance=min(255, round(alpha_tolerance * factor)),
            gradient_tolerance=(
                None if gradient_tolerance is None
                else min(255, round(gradient_tolerance * factor))
            ),
            texture_tolerance=(
                None if texture_tolerance is None
                else min(255, round(texture_tolerance * factor))
            ),
            connectivity=connectivity,
        )
        if region is None:
            continue
        signature = (
            region["x"], region["y"],
            tuple(tuple(run) for run in region["mask_runs"]),
        )
        if signature in seen:
            continue
        seen.add(signature)
        mask = np.zeros(pixels.shape[:2], dtype=bool)
        for row, left, right in region["mask_runs"]:
            mask[region["y"] + row, region["x"] + left:region["x"] + right] = True
        count = int(mask.sum())
        selected_rgb = feature_rgb[mask]
        seed_rgb = feature_rgb[y, x]
        mean_distance = float(np.abs(selected_rgb - seed_rgb).mean())
        color_score = 100 * max(
            0.0, 1.0 - mean_distance / max(1.0, color_tolerance * factor),
        )
        texture_score = 100.0
        if texture_feature is not None:
            texture_distance = float(np.abs(
                texture_feature[mask] - texture_feature[y, x]
            ).mean())
            texture_score = 100 * max(
                0.0,
                1.0 - texture_distance / max(1.0, texture_tolerance * factor),
            )
        edge_sum = 0.0
        edge_count = 0
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            shifted = np.roll(mask, (dy, dx), axis=(0, 1))
            boundary = mask & ~shifted
            if dy == -1:
                boundary[-1, :] = False
            elif dy == 1:
                boundary[0, :] = False
            elif dx == -1:
                boundary[:, -1] = False
            else:
                boundary[:, 0] = False
            if np.any(boundary):
                neighbor = np.roll(feature_rgb, (dy, dx), axis=(0, 1))
                difference = np.abs(
                    feature_rgb - neighbor
                )
                edge_values = difference[boundary].mean(axis=1)
                edge_sum += float(edge_values.sum())
                edge_count += len(edge_values)
        edge_limit = max(1.0, float(gradient_tolerance or 24) * factor)
        edge_score = min(
            100.0, (edge_sum / max(1, edge_count) / edge_limit) * 100,
        ) if edge_count else 0.0
        candidates.append({
            "label": label, "region": region, "pixels": count,
            "factor": factor, "color_score": color_score,
            "texture_score": texture_score, "edge_score": edge_score,
        })
    if not candidates:
        return []
    widest = max(candidate["pixels"] for candidate in candidates)
    for candidate in candidates:
        stability = candidate["pixels"] / max(1, widest)
        color_weight, texture_weight = (
            (0.40, 0.20) if texture_tolerance is not None else (0.55, 0.0)
        )
        candidate["confidence"] = round(
            color_weight * candidate["color_score"]
            + texture_weight * candidate["texture_score"]
            + 0.25 * candidate["edge_score"]
            + 0.15 * stability * 100
        )
    candidates.sort(key=lambda candidate: (
        -candidate["confidence"], candidate["pixels"], candidate["label"],
    ))
    return candidates
