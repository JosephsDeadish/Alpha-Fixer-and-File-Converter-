"""Transactional cross-image linked-edge seam correction primitives."""
from __future__ import annotations

from dataclasses import dataclass
import math
from collections.abc import Hashable, Mapping, Sequence

import numpy as np
from PIL import Image


MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGES = 64
MAX_TOTAL_IMAGE_PIXELS = 32_000_000
MAX_LINKS = 1024
MAX_SAMPLES = 500_000
_EDGES = frozenset({"left", "right", "top", "bottom"})


@dataclass(frozen=True)
class EdgeRef:
    """An edge of a rectangular region in one named input image.

    ``region`` uses the atlas convention: integer ``x``, ``y``, ``width``,
    and ``height`` values. Image identifiers are keys in the ``images`` map.
    """

    image_id: Hashable
    region: Mapping
    edge: str
    mask: Image.Image | None = None


@dataclass(frozen=True)
class EdgeLink:
    """A pair of edges to match.

    ``alignment`` selects how along-edge coordinates correspond. ``normalized``
    maps both full edge spans (the legacy behavior); ``start`` pairs matching
    indices from the beginning; and ``center`` offsets the shorter span to the
    center of the longer span, rounding a half-pixel shift toward the lower
    coordinate. ``offset`` then shifts the second edge's
    coordinate in its own along-edge direction; out-of-range pairs are ignored.
    ``reverse`` reverses that coordinate direction before applying ``offset``.
    ``wrap=True`` wraps shifted coordinates around the second edge instead of
    ignoring coordinates that fall beyond its ends.
    """

    first: EdgeRef
    second: EdgeRef
    reverse: bool = False
    alignment: str = "normalized"
    offset: int = 0
    wrap: bool = False


def correct_linked_edges_batch(
    images: Mapping[Hashable, Image.Image],
    links: Sequence[EdgeLink],
    *,
    blend_width: int = 1,
    strength: float = 1.0,
    protected: Mapping[Hashable, Image.Image] | None = None,
    color_tolerance: float | None = None,
    unify_corners: bool = False,
    anchor_protected: bool = False,
) -> dict[Hashable, Image.Image]:
    """Return corrected RGBA copies for all images, using a shared snapshot.

    Every edge match is sampled from the original inputs, not from intermediate
    edits. Overlapping proposals (including corners and self-links) are
    averaged together per pixel, so link ordering cannot affect the result.
    Protected mask pixels are left byte-for-byte unchanged, and alpha is never
    modified. Validation and computation finish before any result is returned;
    caller-owned images and masks are never mutated.

    ``links`` contains :class:`EdgeLink` values. By default, along-edge
    coordinates are matched by normalized position, optionally reversed,
    retaining legacy behavior. Links may instead use start- or center-alignment,
    an integer offset, and optional wrapping on the second edge. Without
    wrapping, shifted samples outside the second edge are skipped. When
    ``color_tolerance`` is set, paired pixels whose Euclidean RGB distance in
    the original RGB channel values exceeds that threshold (0–441.7) are not
    corrected; ``None`` disables color filtering. This is not a perceptual
    color-space comparison. Regions are bounded rectangles in image
    coordinates. An optional image-sized L mask on an
    EdgeRef restricts correction to its shape: each scan starts at the first
    nonzero mask pixel from the selected side. Transparent pixels do not
    contribute or receive RGB corrections. ``protected`` maps image
    identifiers to same-sized masks (any nonzero mask value protects that pixel).
    Input count, total input pixels and edge samples have fixed working limits.
    With ``unify_corners``, pairs that map endpoints on both edges join
    unprotected endpoint groups sharing their original-color mean.
    Full-strength matches then agree at these junctions; protected pixels and
    partially blended seams need not.
    With ``anchor_protected``, a protected pixel supplies the target color
    for its unprotected partner instead of their average. This applies per
    paired sample and does not change protected or transparent pixels.
    """
    if not isinstance(images, Mapping) or not 1 <= len(images) <= MAX_IMAGES:
        raise ValueError(f"images must contain 1 to {MAX_IMAGES} images")
    if type(blend_width) is not int or not 1 <= blend_width <= 1024:
        raise ValueError("blend_width must be an integer from 1 to 1024")
    if type(unify_corners) is not bool:
        raise ValueError("unify_corners must be a boolean")
    if type(anchor_protected) is not bool:
        raise ValueError("anchor_protected must be a boolean")
    if (type(strength) not in (int, float)
            or not math.isfinite(strength) or not 0 <= strength <= 1):
        raise ValueError("strength must be a finite number from 0 to 1")
    if color_tolerance is not None and (
        type(color_tolerance) not in (int, float)
        or not math.isfinite(color_tolerance)
        or not 0 <= color_tolerance <= math.sqrt(3 * 255 ** 2)
    ):
        raise ValueError("color_tolerance must be None or a finite number from 0 to 441.7")
    if (not isinstance(links, Sequence) or isinstance(links, (str, bytes))
            or not 1 <= len(links) <= MAX_LINKS):
        raise ValueError(f"links must contain 1 to {MAX_LINKS} edge links")
    if protected is not None and not isinstance(protected, Mapping):
        raise ValueError("protected must map image identifiers to masks")

    image_ids = list(images)
    id_to_index = {}
    sizes = []
    total_pixels = 0
    for index, image_id in enumerate(image_ids):
        try:
            id_to_index[image_id] = index
        except TypeError as exc:
            raise ValueError("Image identifiers must be hashable") from exc
        image = images[image_id]
        if not isinstance(image, Image.Image):
            raise ValueError("Every input must be a Pillow image")
        if (image.width < 1 or image.height < 1
                or image.width * image.height > MAX_IMAGE_PIXELS):
            raise ValueError(f"Images are limited to {MAX_IMAGE_PIXELS:,} pixels")
        total_pixels += image.width * image.height
        if total_pixels > MAX_TOTAL_IMAGE_PIXELS:
            raise ValueError(
                f"Images exceed the {MAX_TOTAL_IMAGE_PIXELS:,}-pixel total working limit"
            )
        sizes.append(image.size)

    if protected is not None:
        for image_id, mask in protected.items():
            if image_id not in id_to_index:
                raise ValueError("A protected mask refers to an unknown image")
            if not isinstance(mask, Image.Image) or mask.size != sizes[id_to_index[image_id]]:
                raise ValueError("Protected masks must match their image dimensions")

    def region_box(region: Mapping, size: tuple[int, int]) -> tuple[int, int, int, int]:
        if not isinstance(region, Mapping):
            raise ValueError("Edge regions must be coordinate mappings")
        values = tuple(region.get(key) for key in ("x", "y", "width", "height"))
        if any(type(value) is not int for value in values):
            raise ValueError("Region coordinates must be integers")
        x, y, width, height = values
        if (width < 1 or height < 1 or x < 0 or y < 0
                or x + width > size[0] or y + height > size[1]):
            raise ValueError("Edge region lies outside its image")
        return x, y, x + width, y + height

    prepared = []
    sample_count = 0
    for link in links:
        if (not isinstance(link, EdgeLink)
                or not isinstance(link.first, EdgeRef)
                or not isinstance(link.second, EdgeRef)
                or type(link.reverse) is not bool
                or type(link.alignment) is not str
                or link.alignment not in ("normalized", "start", "center")
                or type(link.offset) is not int
                or abs(link.offset) > MAX_SAMPLES
                or type(link.wrap) is not bool
                or type(link.first.edge) is not str
                or type(link.second.edge) is not str
                or link.first.edge not in _EDGES
                or link.second.edge not in _EDGES):
            raise ValueError("Each link must contain two valid edge references")
        try:
            first_index = id_to_index[link.first.image_id]
            second_index = id_to_index[link.second.image_id]
        except (KeyError, TypeError) as exc:
            raise ValueError("An edge link refers to an unknown image") from exc
        first_box = region_box(link.first.region, sizes[first_index])
        second_box = region_box(link.second.region, sizes[second_index])
        for ref, index in ((link.first, first_index), (link.second, second_index)):
            if ref.mask is not None and (
                not isinstance(ref.mask, Image.Image) or ref.mask.size != sizes[index]
            ):
                raise ValueError("Edge masks must match their image dimensions")

        def edge_shape(edge: str, box: tuple[int, int, int, int]) -> tuple[int, int]:
            box_width, box_height = box[2] - box[0], box[3] - box[1]
            return (box_height, box_width) if edge in ("left", "right") else (box_width, box_height)

        first_length, first_depth = edge_shape(link.first.edge, first_box)
        second_length, second_depth = edge_shape(link.second.edge, second_box)
        band_width = min(blend_width, first_depth, second_depth)
        if first_index == second_index and first_box == second_box:
            same_axis = (
                link.first.edge in ("left", "right")
                and link.second.edge in ("left", "right")
            ) or (
                link.first.edge in ("top", "bottom")
                and link.second.edge in ("top", "bottom")
            )
            if not same_axis or link.first.edge == link.second.edge:
                raise ValueError("A same-region self-link must pair opposite edges")
            extent = (first_box[2] - first_box[0]
                      if link.first.edge in ("left", "right")
                      else first_box[3] - first_box[1])
            band_width = min(band_width, extent // 2)
        sample_count += first_length * band_width
        # Shape boundary discovery scans the region, not just its blend band.
        if link.first.mask is not None:
            sample_count += first_length * first_depth
        if link.second.mask is not None:
            sample_count += second_length * second_depth
        if sample_count > MAX_SAMPLES:
            raise ValueError(f"Correction exceeds the {MAX_SAMPLES:,}-sample limit")
        prepared.append((
            first_index, second_index, first_box, second_box,
            link.first.edge, link.second.edge, first_length, second_length,
            band_width, link.reverse, link.alignment, link.offset, link.wrap,
            link.first.mask, link.second.mask,
        ))

    # Snapshot all source pixels and masks before calculating any proposals.
    originals = []
    protections = []
    for image_id in image_ids:
        rgba = images[image_id].convert("RGBA")
        try:
            originals.append(np.array(rgba, dtype=np.uint8, copy=True))
        finally:
            rgba.close()
        mask = protected.get(image_id) if protected is not None else None
        if mask is None:
            protections.append(None)
        else:
            mask_l = mask.convert("L")
            try:
                protections.append(np.asarray(mask_l) > 0)
            finally:
                mask_l.close()

    proposal_indices = [[] for _ in image_ids]
    proposal_targets = [[] for _ in image_ids]
    proposal_weights = [[] for _ in image_ids]
    corner_parents = {}

    def corner_root(node):
        while corner_parents[node] != node:
            corner_parents[node] = corner_parents[corner_parents[node]]
            node = corner_parents[node]
        return node

    def positions(edge: str, box: tuple[int, int, int, int],
                  along: np.ndarray, depth: np.ndarray,
                  mask: Image.Image | None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        x0, y0, x1, y1 = box
        valid = np.ones((along.size, depth.size), dtype=bool)
        if mask is not None:
            cropped = mask.crop(box)
            try:
                mask_l = cropped.convert("L")
                try:
                    region = np.array(mask_l, dtype=np.uint8, copy=True) > 0
                finally:
                    mask_l.close()
            finally:
                cropped.close()
            if edge == "left":
                scan = region
            elif edge == "right":
                scan = region[:, ::-1]
            elif edge == "top":
                scan = region.T
            else:
                scan = region[::-1, :].T
            selected = scan[along.ravel()]
            offsets = selected.argmax(axis=1)
            valid &= selected.any(axis=1)[:, None]
            indices = offsets[:, None] + depth
            valid &= indices < scan.shape[1]
            in_shape = np.take_along_axis(
                selected, np.minimum(indices, scan.shape[1] - 1), axis=1
            )
            valid &= np.logical_and.accumulate(in_shape, axis=1)
            depth = indices
        if edge == "left":
            x, y = x0 + depth, y0 + along
        elif edge == "right":
            x, y = x1 - 1 - depth, y0 + along
        elif edge == "top":
            x, y = x0 + along, y0 + depth
        else:
            x, y = x0 + along, y1 - 1 - depth
        # Invalid samples still need safe indices for vectorized reads.
        return np.clip(x, x0, x1 - 1), np.clip(y, y0, y1 - 1), valid

    for (first_index, second_index, first_box, second_box, first_edge,
         second_edge, first_length, second_length, band_width, reverse,
         alignment, offset, wrap, first_mask, second_mask) in prepared:
        if band_width == 0:
            continue
        along_first = np.arange(first_length, dtype=np.int64)
        if alignment == "normalized":
            if second_length == 1:
                along_second = np.zeros(first_length, dtype=np.int64)
            elif first_length == 1:
                along_second = np.full(
                    first_length, second_length - 1 if reverse else 0,
                    dtype=np.int64,
                )
            else:
                fractions = along_first / (first_length - 1)
                if reverse:
                    fractions = 1 - fractions
                along_second = np.rint(
                    fractions * (second_length - 1)
                ).astype(np.int64)
        else:
            start_offset = (
                0 if alignment == "start"
                else (second_length - first_length) // 2
            )
            along_second = along_first + start_offset
            if reverse:
                along_second = second_length - 1 - along_second
        along_second = along_second + offset
        if wrap:
            along_second %= second_length
            along_valid = np.ones(first_length, dtype=bool)
        else:
            along_valid = (along_second >= 0) & (along_second < second_length)
        safe_along_second = np.clip(along_second, 0, second_length - 1)
        depths = np.arange(band_width, dtype=np.int64)[None, :]
        first_x, first_y, first_valid = positions(
            first_edge, first_box, along_first[:, None], depths, first_mask)
        second_x, second_y, second_valid = positions(
            second_edge, second_box, safe_along_second[:, None], depths, second_mask)
        first_x, first_y = np.broadcast_arrays(first_x, first_y)
        second_x, second_y = np.broadcast_arrays(second_x, second_y)
        if first_index == second_index:
            valid = (first_x != second_x) | (first_y != second_y)
        else:
            valid = np.ones(first_x.shape, dtype=bool)
        valid &= first_valid & second_valid & along_valid[:, None]
        first_pixels = originals[first_index]
        second_pixels = originals[second_index]
        valid &= (first_pixels[first_y, first_x, 3] > 0)
        valid &= (second_pixels[second_y, second_x, 3] > 0)
        if color_tolerance is not None:
            color_delta = (
                first_pixels[first_y, first_x, :3].astype(np.int32)
                - second_pixels[second_y, second_x, :3].astype(np.int32)
            )
            valid &= np.sum(color_delta * color_delta, axis=2) <= color_tolerance ** 2
        weights = np.broadcast_to(
            strength * (blend_width - depths) / blend_width, valid.shape
        )
        valid &= weights > 0
        if not np.any(valid):
            continue

        targets = (
            first_pixels[first_y, first_x, :3].astype(np.float32)
            + second_pixels[second_y, second_x, :3].astype(np.float32)
        ) * 0.5
        first_flat = first_y[valid] * first_pixels.shape[1] + first_x[valid]
        second_flat = second_y[valid] * second_pixels.shape[1] + second_x[valid]
        valid_targets = targets[valid]
        valid_weights = weights[valid]
        first_allowed = (np.ones(first_flat.size, dtype=bool)
                         if protections[first_index] is None
                         else ~protections[first_index].ravel()[first_flat])
        second_allowed = (np.ones(second_flat.size, dtype=bool)
                          if protections[second_index] is None
                          else ~protections[second_index].ravel()[second_flat])
        if anchor_protected:
            first_anchored = ~first_allowed & second_allowed
            second_anchored = first_allowed & ~second_allowed
            first_colors = first_pixels[first_y, first_x, :3][valid]
            second_colors = second_pixels[second_y, second_x, :3][valid]
            valid_targets[first_anchored] = first_colors[first_anchored]
            valid_targets[second_anchored] = second_colors[second_anchored]
        if unify_corners:
            for along_index in {0, first_length - 1}:
                if (not valid[along_index, 0]
                        or safe_along_second[along_index] not in (0, second_length - 1)):
                    continue
                first_node = (
                    first_index,
                    int(first_y[along_index, 0] * first_pixels.shape[1]
                        + first_x[along_index, 0]),
                )
                second_node = (
                    second_index,
                    int(second_y[along_index, 0] * second_pixels.shape[1]
                        + second_x[along_index, 0]),
                )
                if any(
                    protections[index] is not None
                    and protections[index].ravel()[flat]
                    for index, flat in (first_node, second_node)
                ):
                    continue
                for node in (first_node, second_node):
                    corner_parents.setdefault(node, node)
                first_root, second_root = map(corner_root, (first_node, second_node))
                if first_root != second_root:
                    corner_parents[second_root] = first_root
        if np.any(first_allowed):
            proposal_indices[first_index].append(first_flat[first_allowed])
            proposal_targets[first_index].append(valid_targets[first_allowed])
            proposal_weights[first_index].append(valid_weights[first_allowed])
        if np.any(second_allowed):
            proposal_indices[second_index].append(second_flat[second_allowed])
            proposal_targets[second_index].append(valid_targets[second_allowed])
            proposal_weights[second_index].append(valid_weights[second_allowed])

    corrected = [pixels.copy() for pixels in originals]
    corner_targets = [{} for _ in image_ids]
    if corner_parents:
        groups = {}
        for node in corner_parents:
            groups.setdefault(corner_root(node), []).append(node)
        for nodes in groups.values():
            target = np.mean([
                originals[index].reshape(-1, 4)[flat, :3].astype(np.float32)
                for index, flat in nodes
            ], axis=0)
            for index, flat in nodes:
                corner_targets[index][flat] = target
    for index, pixels in enumerate(corrected):
        if not proposal_indices[index]:
            continue
        flat_indices = np.concatenate(proposal_indices[index])
        targets = np.concatenate(proposal_targets[index])
        weights = np.concatenate(proposal_weights[index]).astype(np.float32, copy=False)
        if corner_targets[index]:
            keys = np.array(sorted(corner_targets[index]), dtype=np.int64)
            positions_in_keys = np.searchsorted(keys, flat_indices)
            safe_positions = np.minimum(positions_in_keys, len(keys) - 1)
            matches = (positions_in_keys < len(keys)) & (keys[safe_positions] == flat_indices)
            lookup = np.array([corner_targets[index][int(key)] for key in keys])
            targets[matches] = lookup[safe_positions[matches]]
        unique_indices, inverse = np.unique(flat_indices, return_inverse=True)
        target_sums = np.zeros((unique_indices.size, 3), dtype=np.float32)
        weight_sums = np.zeros(unique_indices.size, dtype=np.float32)
        strongest_weights = np.zeros(unique_indices.size, dtype=np.float32)
        np.add.at(target_sums, inverse, targets * weights[:, None])
        np.add.at(weight_sums, inverse, weights)
        np.maximum.at(strongest_weights, inverse, weights)
        target_average = target_sums / weight_sums[:, None]
        flat = pixels.reshape(-1, 4)
        original_rgb = flat[unique_indices, :3].astype(np.float32)
        flat[unique_indices, :3] = np.rint(
            original_rgb * (1 - strongest_weights[:, None])
            + target_average * strongest_weights[:, None]
        ).astype(np.uint8)

    results = {}
    try:
        for image_id, pixels in zip(image_ids, corrected):
            results[image_id] = Image.fromarray(pixels, "RGBA")
    except Exception:
        for result in results.values():
            result.close()
        raise
    return results
