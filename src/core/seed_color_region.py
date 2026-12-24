"""Bounded connected color selection for atlas regions."""
from __future__ import annotations

from PIL import Image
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
) -> dict | None:
    """Return the seed's bounded four-connected color region, or None for a transparent seed.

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

    rgba = image.convert("RGBA")
    try:
        pixels = np.asarray(rgba).copy()
        x, y = seed
        reference = pixels[y, x]
        if reference[3] == 0:
            return None

        eligible = pixels[:, :, 3] != 0
        for channel, tolerance in enumerate(
            (color_tolerance, color_tolerance, color_tolerance, alpha_tolerance)
        ):
            value = int(reference[channel])
            plane = pixels[:, :, channel]
            eligible &= (plane >= max(0, value - tolerance))
            eligible &= (plane <= min(255, value + tolerance))
    finally:
        rgba.close()

    horizontal_links = vertical_links = None
    if gradient_tolerance is not None:
        rgb = pixels[:, :, :3].astype(np.int16)
        horizontal_links = np.all(
            np.abs(rgb[:, 1:] - rgb[:, :-1]) <= gradient_tolerance, axis=2
        )
        vertical_links = np.all(
            np.abs(rgb[1:, :, :] - rgb[:-1, :, :]) <= gradient_tolerance, axis=2
        )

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
            column = left
            while column < right:
                connected = (vertical_links is None
                             or vertical_links[min(row, adjacent), column])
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
