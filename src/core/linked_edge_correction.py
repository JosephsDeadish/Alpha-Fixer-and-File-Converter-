"""Transactional cross-image linked-edge seam correction primitives."""
from __future__ import annotations

from dataclasses import dataclass
import math
from collections.abc import Hashable, Mapping, Sequence
from contextlib import ExitStack

import numpy as np
from PIL import Image

from .atlas_document import TileDocument
from .atlas_processing import check_cancelled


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
    mask: Image.Image | TileDocument | None = None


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


def correct_linked_edges_document_batch(
    images: Mapping[Hashable, TileDocument],
    links: Sequence[EdgeLink],
    *,
    blend_width: int = 1,
    strength: float = 1.0,
    protected: Mapping[Hashable, TileDocument] | None = None,
    color_tolerance: float | None = None,
    unify_corners: bool = False,
    anchor_protected: bool = False,
    cancel_check=None,
    progress=None,
) -> dict[Hashable, TileDocument]:
    """Correct RGBA documents from one immutable snapshot; caller closes results.

    Edge and protection masks must be matching L documents. Pillow inputs and
    mixed backends are deliberately rejected. The PIL algorithm's sample limit
    also bounds shape scans and proposal memory, independently of image size.
    Progress is reported as (completed links, total links); cancellation is also
    checked during snapshotting, tile reads and writes. All results are closed
    on failure, and caller-owned documents are never changed.

    Inputs are locked together while snapshots are made. Callbacks must not
    mutate inputs during snapshotting; such mutations are detected and rejected.
    """
    if not isinstance(images, Mapping) or not 1 <= len(images) <= MAX_IMAGES:
        raise ValueError(f"images must contain 1 to {MAX_IMAGES} images")
    if type(blend_width) is not int or not 1 <= blend_width <= 1024:
        raise ValueError("blend_width must be an integer from 1 to 1024")
    if type(unify_corners) is not bool or type(anchor_protected) is not bool:
        raise ValueError("unify_corners and anchor_protected must be booleans")
    if (type(strength) not in (int, float) or not math.isfinite(strength)
            or not 0 <= strength <= 1):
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
    if ((cancel_check is not None and not callable(cancel_check))
            or (progress is not None and not callable(progress))):
        raise ValueError("Invalid cancellation or progress callback")

    image_ids = list(images)
    id_to_index = {key: index for index, key in enumerate(image_ids)}
    documents = [images[key] for key in image_ids]
    if any(not isinstance(doc, TileDocument) or doc.mode != "RGBA" for doc in documents):
        raise ValueError("Every input must be an RGBA TileDocument")
    masks = []
    protections = [None] * len(documents)
    if protected is not None:
        for key, mask in protected.items():
            if key not in id_to_index:
                raise ValueError("A protected mask refers to an unknown image")
            index = id_to_index[key]
            if (not isinstance(mask, TileDocument) or mask.mode != "L"
                    or mask.size != documents[index].size):
                raise ValueError("Protected masks must be matching L TileDocuments")
            protections[index] = mask
            masks.append(mask)

    def region_box(region, size):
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
    samples = 0
    for link in links:
        if (not isinstance(link, EdgeLink)
                or not isinstance(link.first, EdgeRef)
                or not isinstance(link.second, EdgeRef)
                or type(link.reverse) is not bool
                or type(link.alignment) is not str
                or link.alignment not in ("normalized", "start", "center")
                or type(link.offset) is not int or abs(link.offset) > MAX_SAMPLES
                or type(link.wrap) is not bool
                or type(link.first.edge) is not str or link.first.edge not in _EDGES
                or type(link.second.edge) is not str or link.second.edge not in _EDGES):
            raise ValueError("Each link must contain two valid edge references")
        try:
            a, b = id_to_index[link.first.image_id], id_to_index[link.second.image_id]
        except (KeyError, TypeError) as exc:
            raise ValueError("An edge link refers to an unknown image") from exc
        boxes = (region_box(link.first.region, documents[a].size),
                 region_box(link.second.region, documents[b].size))
        shapes = []
        for ref, index, box in zip((link.first, link.second), (a, b), boxes):
            if ref.mask is not None:
                if (not isinstance(ref.mask, TileDocument) or ref.mask.mode != "L"
                        or ref.mask.size != documents[index].size):
                    raise ValueError("Edge masks must be matching L TileDocuments")
                masks.append(ref.mask)
            width, height = box[2] - box[0], box[3] - box[1]
            shapes.append((height, width) if ref.edge in ("left", "right")
                          else (width, height))
        (length_a, depth_a), (length_b, depth_b) = shapes
        band = min(blend_width, depth_a, depth_b)
        if a == b and boxes[0] == boxes[1]:
            same_axis = ((link.first.edge in ("left", "right"))
                         == (link.second.edge in ("left", "right")))
            if not same_axis or link.first.edge == link.second.edge:
                raise ValueError("A same-region self-link must pair opposite edges")
            band = min(band, depth_a // 2)
        samples += length_a * band
        if link.first.mask is not None:
            samples += length_a * depth_a
        if link.second.mask is not None:
            samples += length_b * depth_b
        if samples > MAX_SAMPLES:
            raise ValueError(f"Correction exceeds the {MAX_SAMPLES:,}-sample limit")
        prepared.append((link, a, b, boxes, length_a, length_b, band))

    # Lock all inputs in a stable order, including masks shared between links.
    inputs = sorted(set(documents + masks), key=id)
    snapshots = {}
    with ExitStack() as cleanup, ExitStack() as output_cleanup:
        with ExitStack() as locks:
            for doc in inputs:
                locks.enter_context(doc._lock)
                doc._ensure_open()
            revisions = {doc: doc.revision for doc in inputs}
            check_cancelled(cancel_check)
            original = []
            for doc in documents:
                snapshot = doc.snapshot(cancel_check=cancel_check)
                output_cleanup.callback(snapshot.close)
                original.append(snapshot)
            for doc in set(masks):
                snapshots[doc] = doc.snapshot(cancel_check=cancel_check)
                cleanup.callback(snapshots[doc].close)
            if any(doc.revision != revisions[doc] for doc in inputs):
                raise ValueError("Inputs changed during snapshot creation")
        protection = [snapshots[doc] if doc is not None else None for doc in protections]
        indices = [[] for _ in documents]
        targets = [[] for _ in documents]
        weights = [[] for _ in documents]
        parents = {}

        def root(node):
            while parents[node] != node:
                parents[node] = parents[parents[node]]
                node = parents[node]
            return node

        def gather(doc, x, y):
            """Gather coordinates grouped by tile without reading full images."""
            x, y = np.broadcast_arrays(x, y)
            shape = x.shape
            x, y = x.ravel(), y.ravel()
            channels = 4 if doc.mode == "RGBA" else 1
            out = np.empty((x.size, channels), dtype=np.uint8)
            if not x.size:
                return out.reshape((*shape, channels))
            tile = doc.tile_size
            columns = (doc.width + tile - 1) // tile
            keys = (y // tile) * columns + x // tile
            order = np.argsort(keys, kind="stable")
            sorted_keys = keys[order]
            boundaries = np.r_[0, np.flatnonzero(np.diff(sorted_keys)) + 1, len(order)]
            for start, end in zip(boundaries[:-1], boundaries[1:]):
                check_cancelled(cancel_check)
                selection = order[start:end]
                tile_x = int(x[selection[0]] // tile * tile)
                tile_y = int(y[selection[0]] // tile * tile)
                box = doc._tile_box(tile_x, tile_y)
                with doc.crop(box) as window:
                    pixels = np.asarray(window).reshape(box[3] - box[1], box[2] - box[0], channels)
                    out[selection] = pixels[y[selection] - tile_y, x[selection] - tile_x]
            return out.reshape((*shape, channels))

        def positions(edge, box, along, depth, mask):
            x0, y0, x1, y1 = box
            valid = np.ones((along.size, depth.size), dtype=bool)
            if mask is not None:
                mask_doc = snapshots[mask]
                region = np.empty((y1 - y0, x1 - x0), dtype=bool)
                for core, _ in mask_doc.iter_tiles(box, cancel_check=cancel_check):
                    area = (max(x0, core[0]), max(y0, core[1]),
                            min(x1, core[2]), min(y1, core[3]))
                    with mask_doc.crop(area) as window:
                        region[area[1] - y0:area[3] - y0,
                               area[0] - x0:area[2] - x0] = np.asarray(window) > 0
                if edge == "left":
                    scan = region
                elif edge == "right":
                    scan = region[:, ::-1]
                elif edge == "top":
                    scan = region.T
                else:
                    scan = region[::-1, :].T
                offsets = scan.argmax(axis=1)
                present = scan.any(axis=1)
                rows = along.ravel()
                valid &= present[rows, None]
                depth = offsets[rows, None] + depth
                valid &= depth < scan.shape[1]
                in_shape = scan[rows[:, None], np.minimum(depth, scan.shape[1] - 1)]
                valid &= np.logical_and.accumulate(in_shape, axis=1)
            if edge == "left":
                x, y = x0 + depth, y0 + along
            elif edge == "right":
                x, y = x1 - 1 - depth, y0 + along
            elif edge == "top":
                x, y = x0 + along, y0 + depth
            else:
                x, y = x0 + along, y1 - 1 - depth
            x, y = np.broadcast_arrays(np.clip(x, x0, x1 - 1),
                                       np.clip(y, y0, y1 - 1))
            return x, y, valid

        for done, (link, a, b, boxes, length_a, length_b, band) in enumerate(prepared, 1):
            check_cancelled(cancel_check)
            if band:
                along_a = np.arange(length_a, dtype=np.int64)
                if link.alignment == "normalized":
                    if length_b == 1:
                        along_b = np.zeros(length_a, dtype=np.int64)
                    elif length_a == 1:
                        along_b = np.full(length_a, length_b - 1 if link.reverse else 0,
                                          dtype=np.int64)
                    else:
                        fractions = along_a / (length_a - 1)
                        if link.reverse:
                            fractions = 1 - fractions
                        along_b = np.rint(fractions * (length_b - 1)).astype(np.int64)
                else:
                    along_b = along_a + (0 if link.alignment == "start"
                                         else (length_b - length_a) // 2)
                    if link.reverse:
                        along_b = length_b - 1 - along_b
                along_b = along_b + link.offset
                if link.wrap:
                    along_b %= length_b
                    along_valid = np.ones(length_a, dtype=bool)
                else:
                    along_valid = (along_b >= 0) & (along_b < length_b)
                safe_b = np.clip(along_b, 0, length_b - 1)
                depths = np.arange(band, dtype=np.int64)[None, :]
                ax, ay, av = positions(link.first.edge, boxes[0], along_a[:, None],
                                       depths, link.first.mask)
                bx, by, bv = positions(link.second.edge, boxes[1], safe_b[:, None],
                                       depths, link.second.mask)
                pa, pb = gather(original[a], ax, ay), gather(original[b], bx, by)
                valid = av & bv & along_valid[:, None]
                if a == b:
                    valid &= (ax != bx) | (ay != by)
                valid &= (pa[:, :, 3] > 0) & (pb[:, :, 3] > 0)
                if color_tolerance is not None:
                    delta = pa[:, :, :3].astype(np.int32) - pb[:, :, :3].astype(np.int32)
                    valid &= np.sum(delta * delta, axis=2) <= color_tolerance ** 2
                weight = np.broadcast_to(strength * (blend_width - depths) / blend_width,
                                         valid.shape)
                valid &= weight > 0
                if np.any(valid):
                    flat_a = ay[valid] * original[a].width + ax[valid]
                    flat_b = by[valid] * original[b].width + bx[valid]
                    allowed_a = (np.ones(flat_a.size, dtype=bool) if protection[a] is None
                                 else gather(protection[a], ax[valid], ay[valid])[:, 0] == 0)
                    allowed_b = (np.ones(flat_b.size, dtype=bool) if protection[b] is None
                                 else gather(protection[b], bx[valid], by[valid])[:, 0] == 0)
                    proposal = ((pa[:, :, :3].astype(np.float32)
                                 + pb[:, :, :3].astype(np.float32)) * 0.5)[valid]
                    if anchor_protected:
                        anchored_a = ~allowed_a & allowed_b
                        anchored_b = allowed_a & ~allowed_b
                        proposal[anchored_a] = pa[:, :, :3][valid][anchored_a]
                        proposal[anchored_b] = pb[:, :, :3][valid][anchored_b]
                    if unify_corners:
                        for k in {0, length_a - 1}:
                            if not valid[k, 0] or safe_b[k] not in (0, length_b - 1):
                                continue
                            nodes = ((a, int(ay[k, 0] * original[a].width + ax[k, 0])),
                                     (b, int(by[k, 0] * original[b].width + bx[k, 0])))
                            if any(protection[i] is not None and
                                   gather(protection[i], np.array([flat % original[i].width]),
                                          np.array([flat // original[i].width]))[0, 0]
                                   for i, flat in nodes):
                                continue
                            for node in nodes:
                                parents.setdefault(node, node)
                            first_root, second_root = map(root, nodes)
                            if first_root != second_root:
                                parents[second_root] = first_root
                    for index, flat, allowed in ((a, flat_a, allowed_a), (b, flat_b, allowed_b)):
                        if np.any(allowed):
                            indices[index].append(flat[allowed])
                            targets[index].append(proposal[allowed])
                            weights[index].append(weight[valid][allowed])
            if progress is not None:
                progress(done, len(prepared))
            check_cancelled(cancel_check)

        corner_targets = [{} for _ in documents]
        groups = {}
        for node in parents:
            groups.setdefault(root(node), []).append(node)
        for nodes in groups.values():
            colors = []
            for index, flat in nodes:
                width = original[index].width
                colors.append(gather(original[index], np.array([flat % width]),
                                     np.array([flat // width]))[0, :3].astype(np.float32))
            mean = np.mean(colors, axis=0)
            for index, flat in nodes:
                corner_targets[index][flat] = mean

        for index, doc in enumerate(original):
            if not indices[index]:
                continue
            flat = np.concatenate(indices[index])
            proposal = np.concatenate(targets[index])
            weight = np.concatenate(weights[index]).astype(np.float32, copy=False)
            if corner_targets[index]:
                keys = np.array(sorted(corner_targets[index]), dtype=np.int64)
                pos = np.searchsorted(keys, flat)
                safe = np.minimum(pos, len(keys) - 1)
                matches = (pos < len(keys)) & (keys[safe] == flat)
                lookup = np.array([corner_targets[index][int(key)] for key in keys])
                proposal[matches] = lookup[safe[matches]]
            unique, inverse = np.unique(flat, return_inverse=True)
            sums = np.zeros((unique.size, 3), dtype=np.float32)
            weight_sums = np.zeros(unique.size, dtype=np.float32)
            strongest = np.zeros(unique.size, dtype=np.float32)
            np.add.at(sums, inverse, proposal * weight[:, None])
            np.add.at(weight_sums, inverse, weight)
            np.maximum.at(strongest, inverse, weight)
            xs, ys = unique % doc.width, unique // doc.width
            rgb = gather(doc, xs, ys)[:, :3].astype(np.float32)
            corrected = np.rint(rgb * (1 - strongest[:, None])
                                + (sums / weight_sums[:, None]) * strongest[:, None]).astype(np.uint8)
            tile = doc.tile_size
            columns = (doc.width + tile - 1) // tile
            tile_keys = (ys // tile) * columns + xs // tile
            order = np.argsort(tile_keys, kind="stable")
            boundaries = np.r_[0, np.flatnonzero(np.diff(tile_keys[order])) + 1, len(order)]
            for start, end in zip(boundaries[:-1], boundaries[1:]):
                check_cancelled(cancel_check)
                selection = order[start:end]
                tx = int(xs[selection[0]] // tile * tile)
                ty = int(ys[selection[0]] // tile * tile)
                box = doc._tile_box(tx, ty)
                with doc.crop(box) as window:
                    pixels = np.array(window, dtype=np.uint8, copy=True)
                pixels[ys[selection] - ty, xs[selection] - tx, :3] = corrected[selection]
                with Image.fromarray(pixels, "RGBA") as window:
                    doc.paste(window, box, cancel_check=cancel_check)

        check_cancelled(cancel_check)
        results = dict(zip(image_ids, original))
        output_cleanup.pop_all()
        return results
