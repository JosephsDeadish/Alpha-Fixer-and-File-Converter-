"""Bounded connected color selection for atlas regions."""
from __future__ import annotations

from PIL import Image, ImageFilter
import numpy as np


MAX_SEED_IMAGE_PIXELS = 16_000_000
MAX_SEED_REGION_RUNS = 8192
_WORK_CHUNK_PIXELS = 262_144


class SeedSelectionCancelled(Exception):
    """Raised when a caller cancels connected-region processing."""


def _check_cancelled(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise SeedSelectionCancelled("Region selection was cancelled")


def _tiles(height, width):
    """Yield rectangular slices whose area is bounded even for very wide images."""
    columns = min(width, _WORK_CHUNK_PIXELS)
    if not columns:
        return
    rows = max(1, _WORK_CHUNK_PIXELS // columns)
    for top in range(0, height, rows):
        for left in range(0, width, columns):
            yield (slice(top, min(height, top + rows)),
                   slice(left, min(width, left + columns)))


def _neighbor_links(first, second, tolerance: int, cancel_check=None) -> np.ndarray:
    links = np.empty(first.shape[:2], dtype=bool)
    for tile in _tiles(*first.shape[:2]):
        _check_cancelled(cancel_check)
        result = links[tile]
        result.fill(True)
        for channel in range(3):
            difference = np.subtract(
                first[tile][:, :, channel], second[tile][:, :, channel],
                dtype=np.int16,
            )
            np.abs(difference, out=difference)
            result &= difference <= tolerance
    return links


def _luminance_u8(pixels, cancel_check=None, progress_callback=None) -> np.ndarray:
    height, width = pixels.shape[:2]
    luminance = np.empty((height, width), dtype=np.uint8)
    flat_pixels = pixels.reshape((-1, 4))
    flat_luminance = luminance.reshape(-1)
    chunk_size = 262_144
    weights = np.asarray((0.2126, 0.7152, 0.0722), dtype=np.float32)
    for start in range(0, flat_pixels.shape[0], chunk_size):
        _check_cancelled(cancel_check)
        if progress_callback is not None:
            progress_callback(0, max(1, height))
        end = min(flat_pixels.shape[0], start + chunk_size)
        rgb = flat_pixels[start:end, :3].astype(np.float32)
        flat_luminance[start:end] = np.clip(
            rgb @ weights, 0, 255,
        ).astype(np.uint8)
    _check_cancelled(cancel_check)
    return luminance


def _weighted_box_mean(values, alpha, cancel_check=None):
    """Box mean of straight colors weighted by alpha, in bounded tiles."""
    height, width = alpha.shape
    result = np.empty_like(values)
    for rows, cols in _tiles(height, width):
        _check_cancelled(cancel_check)
        top, bottom = max(0, rows.start - 2), min(height, rows.stop + 2)
        left, right = max(0, cols.start - 2), min(width, cols.stop + 2)
        padding = (
            (max(0, 2 - rows.start), max(0, rows.stop + 2 - height)),
            (max(0, 2 - cols.start), max(0, cols.stop + 2 - width)),
        )
        weights = np.pad(alpha[top:bottom, left:right], padding, mode="edge")

        def sums(plane):
            integral = np.pad(
                np.cumsum(np.cumsum(plane, axis=0, dtype=np.int64),
                          axis=1, dtype=np.int64),
                ((1, 0), (1, 0)),
            )
            return (integral[5:, 5:] - integral[:-5, 5:]
                    - integral[5:, :-5] + integral[:-5, :-5])

        denominator = sums(weights)
        channels = 1 if values.ndim == 2 else values.shape[2]
        for channel in range(channels):
            source = values if values.ndim == 2 else values[:, :, channel]
            plane = np.pad(source[top:bottom, left:right], padding, mode="edge")
            numerator = sums(plane.astype(np.int32) * weights)
            mean = np.zeros_like(denominator)
            np.floor_divide(numerator + denominator // 2, denominator,
                            out=mean, where=denominator != 0)
            target = result[rows, cols]
            if values.ndim != 2:
                target = target[:, :, channel]
            target[:] = mean
    return result


def _material_features(pixels, cancel_check=None, progress_callback=None):
    """Compute local color and texture without sampling invisible RGB."""
    alpha = pixels[:, :, 3]
    _check_cancelled(cancel_check)
    opaque = bool(np.all(alpha == 255))

    def mean(values, mode):
        _check_cancelled(cancel_check)
        if not opaque:
            return _weighted_box_mean(values, alpha, cancel_check)
        with Image.fromarray(values, mode) as source:
            with source.filter(ImageFilter.BoxBlur(2)) as filtered:
                return np.asarray(filtered).copy()

    color = mean(pixels[:, :, :3], "RGB")
    luminance = _luminance_u8(pixels, cancel_check, progress_callback)
    local_mean = mean(luminance, "L")
    residual = np.subtract(luminance, local_mean, dtype=np.int16)
    np.abs(residual, out=residual)
    texture = mean(residual.astype(np.uint8), "L")
    _check_cancelled(cancel_check)
    return color, texture


def _material_direction(pixels, cancel_check=None, progress_callback=None):
    """Estimate an alpha-aware local structure tensor in bounded haloed tiles."""
    height, width = pixels.shape[:2]
    output = np.empty((height, width, 3), dtype=np.uint8)
    for rows, cols in _tiles(height, width):
        _check_cancelled(cancel_check)
        if progress_callback is not None:
            progress_callback(0, max(1, height))
            _check_cancelled(cancel_check)
        top, bottom = max(0, rows.start - 3), min(height, rows.stop + 3)
        left, right = max(0, cols.start - 3), min(width, cols.stop + 3)
        tile = pixels[top:bottom, left:right]
        alpha = tile[:, :, 3]
        rgb = tile[:, :, :3].astype(np.float32)
        luminance = np.rint(
            rgb[:, :, 0] * 0.2126 + rgb[:, :, 1] * 0.7152
            + rgb[:, :, 2] * 0.0722
        ).astype(np.int16)
        padded_luma = np.pad(luminance, 1, mode="edge")
        padded_alpha = np.pad(alpha, 1, mode="edge")
        gx = padded_luma[1:-1, 2:] - padded_luma[1:-1, :-2]
        gy = padded_luma[2:, 1:-1] - padded_luma[:-2, 1:-1]
        weights = np.minimum.reduce((
            alpha, padded_alpha[1:-1, 2:], padded_alpha[1:-1, :-2],
            padded_alpha[2:, 1:-1], padded_alpha[:-2, 1:-1],
        ))
        gx = gx.astype(np.int32)
        gy = gy.astype(np.int32)
        tensor = np.stack((
            gx * gx // 255,
            gy * gy // 255,
            (gx * gy + 65025) // 510,
        ), axis=-1).astype(np.uint8)
        averaged = _weighted_box_mean(tensor, weights, cancel_check).astype(np.int16)
        xx, yy = averaged[:, :, 0], averaged[:, :, 1]
        xy = (averaged[:, :, 2] - 127) * 2
        energy = xx + yy
        denominator = np.maximum(energy, 1)
        direction_x = np.clip(
            np.rint((xx - yy) * 127.0 / denominator) + 128, 0, 255,
        ).astype(np.uint8)
        direction_y = np.clip(
            np.rint(xy * 127.0 / denominator) + 128, 0, 255,
        ).astype(np.uint8)
        inner = (
            slice(rows.start - top, rows.stop - top),
            slice(cols.start - left, cols.stop - left),
        )
        output[rows, cols, 0] = direction_x[inner]
        output[rows, cols, 1] = direction_y[inner]
        output[rows, cols, 2] = np.clip(energy[inner], 0, 255)
    _check_cancelled(cancel_check)
    return output


def detect_seed_color_region(
    image: Image.Image,
    seed: tuple[int, int],
    *,
    color_tolerance: int = 0,
    alpha_tolerance: int = 255,
    gradient_tolerance: int | None = None,
    texture_tolerance: int | None = None,
    direction_tolerance: int | None = None,
    connectivity: int = 4,
    cancel_check=None,
    progress_callback=None,
    _prepared=None,
) -> dict | None:
    """Return the seed's bounded connected color region, or None for transparency.

    The seed is an (x, y) image coordinate. By default, RGB channels and alpha
    are compared independently to the *seed*, with inclusive 0..255 tolerances.
    If ``gradient_tolerance`` is set, RGB must also stay within that inclusive
    per-channel difference between each pair of neighboring pixels; color and
    alpha tolerances still bound drift from the seed. Fully transparent pixels
    are always excluded, regardless of their hidden RGB. Partially transparent
    pixels are selected normally; their original alpha is not changed. Texture
    mode uses alpha-weighted local color and texture, so invisible RGB cannot
    distort material matching near soft or transparent boundaries.
    Optional direction matching compares local gradient structure against the
    seed where both samples have enough texture energy to estimate orientation.

    The result has atlas-compatible x, y, width, height, and mask_runs fields.
    Runs are sorted [relative_y, inclusive_left, exclusive_right] spans; their
    binary membership must be applied to the original alpha, not substituted
    for it. Excluded pixels, including holes, are absent from the runs.
    ``connectivity`` selects four- or eight-neighbor growth; four-connected is
    the default.
    Invalid arguments, oversized images, and overly fragmented regions raise
    ValueError rather than returning an incomplete result. A caller may provide
    ``cancel_check`` and ``progress_callback`` for cooperative cancellation and
    progress updates while the component is traversed.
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
    if (direction_tolerance is not None
            and (type(direction_tolerance) is not int
                 or not 0 <= direction_tolerance <= 255)):
        raise ValueError("direction tolerance must be an integer between 0 and 255")
    if type(connectivity) is not int or connectivity not in (4, 8):
        raise ValueError("connectivity must be 4 or 8")
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    if progress_callback is not None and not callable(progress_callback):
        raise ValueError("progress_callback must be callable")

    _check_cancelled(cancel_check)
    rgba = image.convert("RGBA") if _prepared is None else None
    try:
        pixels = np.asarray(rgba).copy() if rgba is not None else _prepared[0]
        _check_cancelled(cancel_check)
        x, y = seed
        reference = pixels[y, x]
        if reference[3] == 0:
            return None

        comparison_rgb = pixels[:, :, :3] if _prepared is None else _prepared[1]
        texture = None if _prepared is None else _prepared[2]
        direction = None if _prepared is None else _prepared[3]
        if texture_tolerance is not None and _prepared is None:
            comparison_rgb, texture = _material_features(
                pixels, cancel_check,
                (lambda _completed, _total: progress_callback(0, height))
                if progress_callback is not None else None,
            )
        if texture_tolerance is not None:
            texture_seed = int(texture[y, x])
        if direction_tolerance is not None and _prepared is None:
            direction = _material_direction(
                pixels, cancel_check, progress_callback,
            )

        eligible = np.empty((height, width), dtype=bool)
        color_reference = comparison_rgb[y, x]
        for tile in _tiles(height, width):
            _check_cancelled(cancel_check)
            alpha = pixels[tile][:, :, 3]
            result = eligible[tile]
            result[:] = alpha != 0
            result &= alpha >= max(0, int(reference[3]) - alpha_tolerance)
            result &= alpha <= min(255, int(reference[3]) + alpha_tolerance)
            for channel in range(3):
                value = int(color_reference[channel])
                plane = comparison_rgb[tile][:, :, channel]
                result &= plane >= max(0, value - color_tolerance)
                result &= plane <= min(255, value + color_tolerance)
            if texture is not None:
                plane = texture[tile]
                result &= plane >= max(0, texture_seed - texture_tolerance)
                result &= plane <= min(255, texture_seed + texture_tolerance)
            if direction is not None and direction[y, x, 2] >= 8:
                local = direction[tile]
                confident = local[:, :, 2] >= 8
                difference_x = np.abs(
                    local[:, :, 0].astype(np.int16) - int(direction[y, x, 0])
                )
                difference_y = np.abs(
                    local[:, :, 1].astype(np.int16) - int(direction[y, x, 1])
                )
                result &= ~confident | (
                    (difference_x <= direction_tolerance)
                    & (difference_y <= direction_tolerance)
                )
    finally:
        if rgba is not None:
            rgba.close()

    horizontal_links = vertical_links = None
    diagonal_down_right = diagonal_down_left = None
    if gradient_tolerance is not None:
        rgb = comparison_rgb
        horizontal_links = _neighbor_links(
            rgb[:, 1:, :], rgb[:, :-1, :], gradient_tolerance, cancel_check,
        )
        vertical_links = _neighbor_links(
            rgb[1:, :, :], rgb[:-1, :, :], gradient_tolerance, cancel_check,
        )
        if connectivity == 8:
            diagonal_down_right = _neighbor_links(
                rgb[1:, 1:, :], rgb[:-1, :-1, :], gradient_tolerance, cancel_check,
            )
            diagonal_down_left = _neighbor_links(
                rgb[1:, :-1, :], rgb[:-1, 1:, :], gradient_tolerance, cancel_check,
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
            if left % 4096 == 0:
                _check_cancelled(cancel_check)
        right = column + 1
        while (right < width and eligible[row, right]
               and (horizontal_links is None or horizontal_links[row, right - 1])):
            right += 1
            if right % 4096 == 0:
                _check_cancelled(cancel_check)
        eligible[row, left:right] = False
        if len(runs) >= MAX_SEED_REGION_RUNS:
            raise ValueError(f"region exceeds the {MAX_SEED_REGION_RUNS:,}-run limit")
        runs.append((row, left, right))
        return right

    discover(y, x)
    index = 0
    last_progress_run = 0
    while index < len(runs):
        row, left, right = runs[index]
        index += 1
        _check_cancelled(cancel_check)
        if (progress_callback is not None
                and (index - last_progress_run >= 32 or index == len(runs))):
            progress_callback(min(height - 1, index), height)
            last_progress_run = index
        for adjacent in (row - 1, row + 1):
            if not 0 <= adjacent < height:
                continue
            start = max(0, left - 1) if connectivity == 8 else left
            end = min(width, right + 1) if connectivity == 8 else right
            column = start
            while column < end:
                if column % 4096 == 0:
                    _check_cancelled(cancel_check)
                if left <= column < right:
                    connected = (vertical_links is None
                                 or vertical_links[min(row, adjacent), column])
                    if not connected and connectivity == 8:
                        connected = (
                            (column > left and diagonal_connected(
                                row, column - 1, adjacent, column,
                            ))
                            or (column + 1 < right and diagonal_connected(
                                row, column + 1, adjacent, column,
                            ))
                        )
                else:
                    source_column = left if column < left else right - 1
                    connected = diagonal_connected(
                        row, source_column, adjacent, column,
                    )
                if eligible[adjacent, column] and connected:
                    column = discover(adjacent, column)
                else:
                    column += 1

    _check_cancelled(cancel_check)
    if progress_callback is not None:
        progress_callback(height, height)
        _check_cancelled(cancel_check)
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


def _region_iou(first: dict, first_pixels: int, second: dict, second_pixels: int) -> float:
    """Compare run masks without allocating a full-image boolean mask."""
    first_runs = first["mask_runs"]
    second_runs = second["mask_runs"]
    first_index = second_index = 0
    intersection = 0
    while first_index < len(first_runs) and second_index < len(second_runs):
        first_row, first_left, first_right = first_runs[first_index]
        second_row, second_left, second_right = second_runs[second_index]
        first_row += first["y"]
        second_row += second["y"]
        if first_row < second_row:
            first_index += 1
            continue
        if first_row > second_row:
            second_index += 1
            continue
        first_left += first["x"]
        first_right += first["x"]
        second_left += second["x"]
        second_right += second["x"]
        intersection += max(
            0, min(first_right, second_right) - max(first_left, second_left),
        )
        if first_right <= second_right:
            first_index += 1
        else:
            second_index += 1
    union = first_pixels + second_pixels - intersection
    return intersection / union if union else 1.0


def rank_seed_color_candidates(
    image: Image.Image,
    seed: tuple[int, int],
    *,
    color_tolerance: int = 0,
    alpha_tolerance: int = 255,
    gradient_tolerance: int | None = None,
    texture_tolerance: int | None = None,
    direction_tolerance: int | None = None,
    connectivity: int = 4,
    sensitivity: int = 100,
    detector=None,
    cancel_check=None,
    progress_callback=None,
) -> list[dict]:
    """Return distinct sensitivity candidates ranked by heuristic confidence.

    Boundary strength includes alpha changes, and discounts RGB contrast where
    either side is translucent. Confidence is a relative heuristic, not a
    calibrated probability.
    """
    if not isinstance(image, Image.Image):
        raise ValueError("image must be a Pillow image")
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_SEED_IMAGE_PIXELS:
        raise ValueError(f"image exceeds the {MAX_SEED_IMAGE_PIXELS:,}-pixel limit")
    if type(sensitivity) is not int or not 25 <= sensitivity <= 200:
        raise ValueError("sensitivity must be an integer between 25 and 200")
    if (direction_tolerance is not None
            and (type(direction_tolerance) is not int
                 or not 0 <= direction_tolerance <= 255)):
        raise ValueError("direction tolerance must be an integer between 0 and 255")
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    if progress_callback is not None and not callable(progress_callback):
        raise ValueError("progress_callback must be callable")
    _check_cancelled(cancel_check)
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
    _check_cancelled(cancel_check)
    feature_rgb = pixels[:, :, :3]
    texture_feature = None
    if texture_tolerance is not None:
        feature_rgb, texture_feature = _material_features(
            pixels, cancel_check,
            (lambda _completed, _total: progress_callback(
                0, len(profiles) * (height + 7),
            ))
            if progress_callback is not None else None,
        )
    direction_feature = (
        _material_direction(
            pixels, cancel_check,
            (lambda _completed, _total: progress_callback(
                0, len(profiles) * (height + 7),
            )) if progress_callback is not None else None,
        )
        if direction_tolerance is not None else None
    )
    x, y = seed
    candidates = []
    detect = detector or detect_seed_color_region
    seen = {}
    profile_candidates = []
    work_per_candidate = height + 7
    for candidate_index, (label, profile) in enumerate(profiles):
        _check_cancelled(cancel_check)
        profile_candidates.append(None)
        if progress_callback is not None:
            progress_callback(
                candidate_index * work_per_candidate,
                len(profiles) * work_per_candidate,
            )

        def candidate_progress(completed, _total):
            if progress_callback is not None:
                progress_callback(
                    candidate_index * work_per_candidate + completed,
                    len(profiles) * work_per_candidate,
                )

        factor = profile * sensitivity / 100
        detect_options = dict(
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
        if direction_tolerance is not None:
            detect_options["direction_tolerance"] = min(
                255, round(direction_tolerance * factor),
            )
        if detect is detect_seed_color_region:
            detect_options["_prepared"] = (
                pixels, feature_rgb, texture_feature, direction_feature,
            )
        if cancel_check is not None and detect is detect_seed_color_region:
            detect_options["cancel_check"] = cancel_check
        if progress_callback is not None and detect is detect_seed_color_region:
            detect_options["progress_callback"] = candidate_progress
        region = detect(image, seed, **detect_options)
        if region is None:
            continue
        signature = (
            region["x"], region["y"],
            tuple(tuple(run) for run in region["mask_runs"]),
        )
        existing_index = seen.get(signature)
        if existing_index is not None:
            profile_candidates[candidate_index] = existing_index
            continue
        _check_cancelled(cancel_check)
        mask = np.zeros(pixels.shape[:2], dtype=bool)
        count = 0
        color_distance_sum = 0
        texture_distance_sum = 0
        direction_distance_sum = 0
        direction_count = 0
        seed_rgb = feature_rgb[y, x]
        seed_texture = (
            int(texture_feature[y, x]) if texture_feature is not None else 0
        )
        for row, left, right in region["mask_runs"]:
            _check_cancelled(cancel_check)
            absolute_y = region["y"] + row
            absolute_left = region["x"] + left
            absolute_right = region["x"] + right
            run_count = right - left
            count += run_count
            for start in range(absolute_left, absolute_right, _WORK_CHUNK_PIXELS):
                _check_cancelled(cancel_check)
                end = min(absolute_right, start + _WORK_CHUNK_PIXELS)
                mask[absolute_y, start:end] = True
                for channel in range(3):
                    differences = np.subtract(
                        feature_rgb[absolute_y, start:end, channel],
                        seed_rgb[channel], dtype=np.int16,
                    )
                    np.abs(differences, out=differences)
                    color_distance_sum += int(differences.sum(dtype=np.uint64))
                if texture_feature is not None:
                    differences = np.subtract(
                        texture_feature[absolute_y, start:end],
                        seed_texture, dtype=np.int16,
                    )
                    np.abs(differences, out=differences)
                    texture_distance_sum += int(differences.sum(dtype=np.uint64))
                if direction_feature is not None and direction_feature[y, x, 2] >= 8:
                    values = direction_feature[absolute_y, start:end]
                    valid_direction = values[:, 2] >= 8
                    if np.any(valid_direction):
                        difference = np.abs(
                            values[valid_direction, :2].astype(np.int16)
                            - direction_feature[y, x, :2].astype(np.int16)
                        )
                        direction_distance_sum += int(difference.sum(dtype=np.uint64))
                        direction_count += int(valid_direction.sum()) * 2
        if progress_callback is not None:
            progress_callback(
                candidate_index * work_per_candidate + height + 1,
                len(profiles) * work_per_candidate,
            )
        _check_cancelled(cancel_check)
        mean_distance = color_distance_sum / max(1, count * 3)
        color_score = 100 * max(
            0.0, 1.0 - mean_distance / max(1.0, color_tolerance * factor),
        )
        texture_score = 100.0
        if texture_feature is not None:
            texture_distance = texture_distance_sum / max(1, count)
            texture_score = 100 * max(
                0.0,
                1.0 - texture_distance / max(1.0, texture_tolerance * factor),
            )
        direction_score = None
        if direction_count:
            direction_score = 100 * max(
                0.0, 1.0 - direction_distance_sum / direction_count
                / max(1.0, direction_tolerance * factor),
            )
        if progress_callback is not None:
            progress_callback(
                candidate_index * work_per_candidate + height + 2,
                len(profiles) * work_per_candidate,
            )
        edge_sum = 0.0
        edge_count = 0
        for edge_index, (dy, dx) in enumerate(
                ((-1, 0), (1, 0), (0, -1), (0, 1))):
            # Compare only valid neighboring coordinates; image borders are
            # not material edges, matching the original roll-based scoring.
            for tile in _tiles(height - abs(dy), width - abs(dx)):
                _check_cancelled(cancel_check)
                row, col = tile
                current = (
                    slice(row.start + max(dy, 0), row.stop + max(dy, 0)),
                    slice(col.start + max(dx, 0), col.stop + max(dx, 0)),
                )
                neighbor = (
                    slice(row.start + max(-dy, 0), row.stop + max(-dy, 0)),
                    slice(col.start + max(-dx, 0), col.stop + max(-dx, 0)),
                )
                boundary = mask[current] & ~mask[neighbor]
                if np.any(boundary):
                    edge_count += int(boundary.sum()) * 3
                    alpha_difference = np.subtract(
                        pixels[current][:, :, 3], pixels[neighbor][:, :, 3],
                        dtype=np.int16,
                    )
                    np.abs(alpha_difference, out=alpha_difference)
                    shared_alpha = np.minimum(
                        pixels[current][:, :, 3], pixels[neighbor][:, :, 3],
                    ).astype(np.int16)
                    for channel in range(3):
                        difference = np.subtract(
                            feature_rgb[current][:, :, channel],
                            feature_rgb[neighbor][:, :, channel],
                            dtype=np.int32,
                        )
                        np.abs(difference, out=difference)
                        difference *= shared_alpha
                        difference //= 255
                        np.maximum(difference, alpha_difference, out=difference)
                        edge_sum += int(np.sum(
                            difference, where=boundary, dtype=np.uint64,
                        ))
            if progress_callback is not None:
                progress_callback(
                    candidate_index * work_per_candidate + height + 3 + edge_index,
                    len(profiles) * work_per_candidate,
                )
        edge_limit = max(1.0, float(gradient_tolerance or 24) * factor)
        edge_score = min(
            100.0, (edge_sum / max(1, edge_count) / edge_limit) * 100,
        ) if edge_count else 0.0
        candidates.append({
            "label": label, "region": region, "pixels": count,
            "factor": factor, "color_score": color_score,
            "texture_score": texture_score, "edge_score": edge_score,
            "direction_score": direction_score,
        })
        seen[signature] = len(candidates) - 1
        profile_candidates[candidate_index] = len(candidates) - 1
        _check_cancelled(cancel_check)
        del mask
        if progress_callback is not None:
            progress_callback(
                (candidate_index + 1) * work_per_candidate,
                len(profiles) * work_per_candidate,
            )
    if not candidates:
        _check_cancelled(cancel_check)
        return []
    for candidate_index, candidate in enumerate(candidates):
        profile_positions = [
            profile_index for profile_index, candidate_position
            in enumerate(profile_candidates)
            if candidate_position == candidate_index
        ]
        comparisons = []
        for profile_index in profile_positions:
            for neighbor_index in (profile_index - 1, profile_index + 1):
                if not 0 <= neighbor_index < len(profile_candidates):
                    continue
                neighbor_position = profile_candidates[neighbor_index]
                if neighbor_position is None:
                    continue
                neighbor = candidates[neighbor_position]
                comparisons.append(_region_iou(
                    candidate["region"], candidate["pixels"],
                    neighbor["region"], neighbor["pixels"],
                ))
        stability = sum(comparisons) / len(comparisons) if comparisons else 0.0
        color_weight, texture_weight = (
            (0.40, 0.15) if texture_tolerance is not None else (0.55, 0.0)
        )
        direction_weight = 0.0
        if candidate["direction_score"] is not None:
            direction_weight = 0.10
            color_weight -= direction_weight
        candidate["stability_score"] = round(stability * 100)
        candidate["confidence"] = round(
            color_weight * candidate["color_score"]
            + texture_weight * candidate["texture_score"]
            + direction_weight * (candidate["direction_score"] or 0)
            + 0.20 * candidate["edge_score"]
            + 0.25 * candidate["stability_score"]
        )
    candidates.sort(key=lambda candidate: (
        -candidate["confidence"], candidate["pixels"], candidate["label"],
    ))
    _check_cancelled(cancel_check)
    return candidates
