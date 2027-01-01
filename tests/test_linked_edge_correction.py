import math
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import src.core.linked_edge_correction as correction
from src.core.linked_edge_correction import (
    EdgeLink,
    EdgeRef,
    correct_linked_edges_batch,
)


def solid_image(size, color, alpha=255):
    pixels = np.empty((size[1], size[0], 4), dtype=np.uint8)
    pixels[:, :, :3] = color
    pixels[:, :, 3] = alpha
    return Image.fromarray(pixels, "RGBA")


class LinkedEdgeCorrectionTests(unittest.TestCase):
    def test_protected_anchor_matches_both_directions_without_changing_alpha(self):
        first = solid_image((1, 4), (20, 40, 60), alpha=80)
        second = solid_image((1, 4), (220, 140, 80), alpha=180)
        first.putpixel((0, 3), (20, 40, 60, 0))
        first_mask = Image.new("L", (1, 4))
        second_mask = Image.new("L", (1, 4))
        first_mask.putpixel((0, 0), 255)
        second_mask.putpixel((0, 1), 255)
        first_mask.putpixel((0, 2), 255)
        second_mask.putpixel((0, 2), 255)
        region = {"x": 0, "y": 0, "width": 1, "height": 4}
        link = EdgeLink(EdgeRef("a", region, "left"), EdgeRef("b", region, "left"))
        results = []
        try:
            for options in ({}, {"anchor_protected": True},
                            {"anchor_protected": True, "strength": 0.5},
                            {"anchor_protected": True, "color_tolerance": 10}):
                results.append(correct_linked_edges_batch(
                    {"a": first, "b": second}, [link],
                    protected={"a": first_mask, "b": second_mask}, **options))
            self.assertEqual(results[0]["b"].getpixel((0, 0)), (120, 90, 70, 180))
            self.assertEqual(results[1]["b"].getpixel((0, 0)), (20, 40, 60, 180))
            self.assertEqual(results[1]["a"].getpixel((0, 1)), (220, 140, 80, 80))
            self.assertEqual(results[1]["a"].getpixel((0, 2)), (20, 40, 60, 80))
            self.assertEqual(results[1]["b"].getpixel((0, 2)), (220, 140, 80, 180))
            self.assertEqual(results[1]["b"].getpixel((0, 3)), (220, 140, 80, 180))
            self.assertEqual(results[2]["b"].getpixel((0, 0)), (120, 90, 70, 180))
            self.assertEqual(results[3]["b"].getpixel((0, 0)), (220, 140, 80, 180))
            with self.assertRaisesRegex(ValueError, "anchor_protected"):
                correct_linked_edges_batch({"a": first, "b": second}, [link],
                                           anchor_protected=1)
        finally:
            for image in (first, second, first_mask, second_mask):
                image.close()
            for result in results:
                for image in result.values():
                    image.close()

    def test_corner_unification_excludes_offset_interior_pixels(self):
        first = solid_image((1, 3), (0, 0, 0))
        second = solid_image((1, 3), (100, 0, 0))
        third = solid_image((1, 1), (200, 0, 0))
        tall = {"x": 0, "y": 0, "width": 1, "height": 3}
        corner = {"x": 0, "y": 0, "width": 1, "height": 1}
        results = {}
        try:
            results = correct_linked_edges_batch(
                {"a": first, "b": second, "c": third},
                [
                    EdgeLink(EdgeRef("a", tall, "left"),
                             EdgeRef("b", tall, "left"),
                             alignment="start", offset=1),
                    EdgeLink(EdgeRef("a", corner, "left"),
                             EdgeRef("c", corner, "left")),
                ],
                unify_corners=True,
            )
            self.assertEqual(results["a"].getpixel((0, 0))[0], 100)
            self.assertEqual(results["b"].getpixel((0, 1))[0], 50)
            self.assertEqual(results["c"].getpixel((0, 0))[0], 100)
        finally:
            for image in (first, second, third, *results.values()):
                image.close()

    def test_corner_unification_handles_opposite_edge_self_links(self):
        image = solid_image((2, 2), (0, 0, 0), alpha=92)
        for point, value in zip(((0, 0), (1, 0), (0, 1), (1, 1)), (0, 40, 80, 120)):
            image.putpixel(point, (value, 0, 0, 92))
        region = {"x": 0, "y": 0, "width": 2, "height": 2}
        result = {}
        try:
            result = correct_linked_edges_batch(
                {"a": image},
                [EdgeLink(EdgeRef("a", region, "left"), EdgeRef("a", region, "right")),
                 EdgeLink(EdgeRef("a", region, "top"), EdgeRef("a", region, "bottom"))],
                unify_corners=True,
            )
            self.assertTrue(np.all(np.array(result["a"]) == (60, 0, 0, 92)))
        finally:
            image.close()
            for corrected in result.values():
                corrected.close()

    def test_connected_corner_colors_are_unified_across_files(self):
        images = {
            "a": solid_image((1, 1), (0, 0, 0), alpha=30),
            "b": solid_image((1, 1), (90, 0, 0), alpha=100),
            "c": solid_image((1, 1), (210, 0, 0), alpha=200),
        }
        region = {"x": 0, "y": 0, "width": 1, "height": 1}
        links = [
            EdgeLink(EdgeRef("a", region, "left"), EdgeRef("b", region, "left")),
            EdgeLink(EdgeRef("b", region, "left"), EdgeRef("c", region, "left")),
        ]
        results = []
        protection = Image.new("L", (1, 1), 255)
        try:
            for batch, kwargs in (
                (links, {}),
                (list(reversed(links)), {}),
                (links, {"protected": {"b": protection}}),
                (links, {"strength": 0.5}),
                (links, {"color_tolerance": 100}),
            ):
                results.append(correct_linked_edges_batch(
                    images, batch, unify_corners=True, **kwargs,
                ))
            for result in results[:2]:
                self.assertEqual(
                    [result[key].getpixel((0, 0)) for key in ("a", "b", "c")],
                    [(100, 0, 0, 30), (100, 0, 0, 100), (100, 0, 0, 200)],
                )
            self.assertEqual(results[2]["b"].getpixel((0, 0)), (90, 0, 0, 100))
            self.assertEqual(results[3]["a"].getpixel((0, 0)), (50, 0, 0, 30))
            self.assertEqual(results[4]["c"].getpixel((0, 0)), (210, 0, 0, 200))
            self.assertEqual(images["a"].getpixel((0, 0)), (0, 0, 0, 30))
            with self.assertRaisesRegex(ValueError, "unify_corners"):
                correct_linked_edges_batch(images, links, unify_corners=1)
        finally:
            protection.close()
            for image in images.values():
                image.close()
            for result in results:
                for image in result.values():
                    image.close()

    def test_unequal_edge_alignment_modes(self):
        first = solid_image((1, 2), (0, 0, 0))
        second = solid_image((1, 4), (0, 0, 0))
        for y, value in enumerate((100, 110, 120, 130)):
            second.putpixel((0, y), (value, 0, 0, 255))
        for y, value in enumerate((10, 30)):
            first.putpixel((0, y), (value, 0, 0, 255))
        small = {"x": 0, "y": 0, "width": 1, "height": 2}
        tall = {"x": 0, "y": 0, "width": 1, "height": 4}
        results = []
        try:
            for alignment in ("normalized", "start", "center"):
                result = correct_linked_edges_batch(
                    {"a": first, "b": second},
                    [EdgeLink(
                        EdgeRef("a", small, "left"),
                        EdgeRef("b", tall, "left"),
                        alignment=alignment,
                    )],
                )
                results.append(result)
            self.assertEqual(
                [tuple(np.array(result["a"])[:, 0, 0]) for result in results],
                [(55, 80), (55, 70), (60, 75)],
            )
            long_edge = solid_image((1, 4), (0, 0, 0))
            short_edge = solid_image((1, 2), (0, 0, 0))
            for y, value in enumerate((10, 20, 30, 40)):
                long_edge.putpixel((0, y), (value, 0, 0, 255))
            short_edge.putpixel((0, 0), (100, 0, 0, 255))
            short_edge.putpixel((0, 1), (110, 0, 0, 255))
            centered = correct_linked_edges_batch(
                {"long": long_edge, "short": short_edge},
                [EdgeLink(
                    EdgeRef("long", tall, "left"),
                    EdgeRef("short", small, "left"),
                    alignment="center",
                )],
            )
            self.assertEqual(tuple(np.array(centered["long"])[:, 0, 0]),
                             (10, 60, 70, 40))
        finally:
            first.close()
            second.close()
            for result in results:
                for image in result.values():
                    image.close()
            for image in locals().get("centered", {}).values():
                image.close()
            if "long_edge" in locals():
                long_edge.close()
            if "short_edge" in locals():
                short_edge.close()

    def test_offset_is_applied_after_reversal_and_skips_unmatched_coordinates(self):
        first = solid_image((1, 3), (0, 0, 0))
        second = solid_image((1, 3), (0, 0, 0))
        for y, value in enumerate((10, 20, 30)):
            first.putpixel((0, y), (value, 0, 0, 255))
        for y, value in enumerate((100, 110, 120)):
            second.putpixel((0, y), (value, 0, 0, 255))
        region = {"x": 0, "y": 0, "width": 1, "height": 3}
        results = []
        try:
            for reverse, wrap in ((False, False), (True, False), (False, True)):
                result = correct_linked_edges_batch(
                    {"a": first, "b": second},
                    [EdgeLink(
                        EdgeRef("a", region, "left"),
                        EdgeRef("b", region, "left"),
                        reverse=reverse,
                        alignment="start",
                        offset=1,
                        wrap=wrap,
                    )],
                )
                results.append(result)
            self.assertEqual(
                [tuple(np.array(result["a"])[:, 0, 0]) for result in results],
                [(60, 70, 30), (10, 70, 70), (60, 70, 65)],
            )
        finally:
            first.close()
            second.close()
            for result in results:
                for image in result.values():
                    image.close()

    def test_color_tolerance_and_offset_respect_transparency_and_protection(self):
        first = solid_image((1, 3), (0, 0, 0))
        second = solid_image((1, 3), (100, 0, 0))
        first.putpixel((0, 1), (0, 0, 0, 0))
        protection = Image.new("L", (1, 3))
        protection.putpixel((0, 2), 255)
        region = {"x": 0, "y": 0, "width": 1, "height": 3}
        rejected = accepted = None
        try:
            link = EdgeLink(
                EdgeRef("a", region, "left"),
                EdgeRef("b", region, "left"),
                alignment="start",
            )
            rejected = correct_linked_edges_batch(
                {"a": first, "b": second}, [link], color_tolerance=99
            )
            accepted = correct_linked_edges_batch(
                {"a": first, "b": second},
                [link],
                color_tolerance=100,
                protected={"a": protection},
            )
            self.assertEqual(rejected["a"].getpixel((0, 0)), (0, 0, 0, 255))
            self.assertEqual(accepted["a"].getpixel((0, 0)), (50, 0, 0, 255))
            self.assertEqual(accepted["a"].getpixel((0, 1)), (0, 0, 0, 0))
            self.assertEqual(accepted["a"].getpixel((0, 2)), (0, 0, 0, 255))
            self.assertEqual(accepted["b"].getpixel((0, 0)), (50, 0, 0, 255))
            self.assertEqual(accepted["b"].getpixel((0, 2)), (50, 0, 0, 255))
        finally:
            first.close()
            second.close()
            protection.close()
            for result in (rejected, accepted):
                if result is not None:
                    for image in result.values():
                        image.close()

    def test_color_tolerance_uses_full_rgb_distance(self):
        first = solid_image((1, 1), (0, 0, 0))
        second = solid_image((1, 1), (255, 255, 255))
        region = {"x": 0, "y": 0, "width": 1, "height": 1}
        rejected = accepted = None
        try:
            link = EdgeLink(
                EdgeRef("a", region, "left"),
                EdgeRef("b", region, "left"),
                alignment="start",
            )
            rejected = correct_linked_edges_batch(
                {"a": first, "b": second}, [link], color_tolerance=441.6
            )
            accepted = correct_linked_edges_batch(
                {"a": first, "b": second},
                [link],
                color_tolerance=math.sqrt(3 * 255 ** 2),
            )
            self.assertEqual(rejected["a"].getpixel((0, 0)), (0, 0, 0, 255))
            self.assertEqual(accepted["a"].getpixel((0, 0)), (128, 128, 128, 255))
        finally:
            first.close()
            second.close()
            for result in (rejected, accepted):
                if result is not None:
                    for image in result.values():
                        image.close()

    def test_irregular_shapes_transparency_and_protection(self):
        first = solid_image((5, 3), (20, 0, 0))
        second = solid_image((5, 3), (220, 0, 0))
        first.putpixel((3, 1), (20, 0, 0, 0))
        shape_a = Image.new("L", (5, 3))
        shape_b = Image.new("L", (5, 3))
        protection = Image.new("L", (5, 3))
        # The rightmost boundary varies by row; row 2 is absent.
        for point in [(2, 0), (3, 0), (3, 1)]:
            shape_a.putpixel(point, 255)
        for point in [(1, 0), (2, 0), (1, 1), (1, 2)]:
            shape_b.putpixel(point, 255)
        protection.putpixel((2, 0), 255)
        region = {"x": 1, "y": 0, "width": 3, "height": 3}
        results = {}
        try:
            results = correct_linked_edges_batch(
                {"a": first, "b": second},
                [EdgeLink(EdgeRef("a", region, "right", shape_a),
                          EdgeRef("b", region, "left", shape_b))],
                blend_width=2, protected={"a": protection},
            )
            a, b = results["a"], results["b"]
            self.assertEqual(a.getpixel((3, 0)), (120, 0, 0, 255))
            self.assertEqual(a.getpixel((2, 0)), (20, 0, 0, 255))
            self.assertEqual(b.getpixel((2, 0)), (170, 0, 0, 255))
            self.assertEqual(b.getpixel((1, 1)), (220, 0, 0, 255))
            self.assertEqual(b.getpixel((1, 2)), (220, 0, 0, 255))
            self.assertEqual(a.getpixel((3, 1)), (20, 0, 0, 0))
            self.assertEqual(first.getpixel((3, 0)), (20, 0, 0, 255))
            self.assertEqual(shape_a.getpixel((3, 0)), 255)
        finally:
            for image in [first, second, shape_a, shape_b, protection, *results.values()]:
                image.close()

    def test_shape_mask_size_is_validated(self):
        image = solid_image((2, 2), (0, 0, 0))
        mask = Image.new("L", (1, 1))
        region = {"x": 0, "y": 0, "width": 2, "height": 2}
        try:
            with self.assertRaisesRegex(ValueError, "Edge masks"):
                correct_linked_edges_batch(
                    {"a": image},
                    [EdgeLink(EdgeRef("a", region, "left", mask),
                              EdgeRef("a", region, "right"))],
                )
        finally:
            image.close()
            mask.close()

    def test_reverse_single_pixel_matches_far_endpoint(self):
        first = solid_image((1, 1), (20, 0, 0))
        second = solid_image((1, 3), (0, 0, 0))
        second.putpixel((0, 2), (220, 0, 0, 255))
        small = {"x": 0, "y": 0, "width": 1, "height": 1}
        tall = {"x": 0, "y": 0, "width": 1, "height": 3}
        results = {}
        try:
            results = correct_linked_edges_batch(
                {"a": first, "b": second},
                [EdgeLink(EdgeRef("a", small, "left"),
                          EdgeRef("b", tall, "left"), reverse=True)],
            )
            self.assertEqual(results["a"].getpixel((0, 0)), (120, 0, 0, 255))
            self.assertEqual(results["b"].getpixel((0, 2)), (120, 0, 0, 255))
            self.assertEqual(results["b"].getpixel((0, 0)), (0, 0, 0, 255))
        finally:
            for image in [first, second, *results.values()]:
                image.close()

    def test_horizontal_shape_band_stops_at_holes(self):
        first = solid_image((1, 4), (0, 0, 0))
        second = solid_image((1, 4), (200, 0, 0))
        first_mask = Image.new("L", (1, 4))
        second_mask = Image.new("L", (1, 4), 255)
        first_mask.putpixel((0, 0), 255)
        first_mask.putpixel((0, 2), 255)
        region = {"x": 0, "y": 0, "width": 1, "height": 4}
        results = {}
        try:
            results = correct_linked_edges_batch(
                {"a": first, "b": second},
                [EdgeLink(EdgeRef("a", region, "top", first_mask),
                          EdgeRef("b", region, "bottom", second_mask))],
                blend_width=3,
            )
            self.assertEqual(results["a"].getpixel((0, 0)), (100, 0, 0, 255))
            self.assertEqual(results["a"].getpixel((0, 2)), (0, 0, 0, 255))
            self.assertEqual(results["b"].getpixel((0, 1)), (200, 0, 0, 255))
        finally:
            for image in [first, second, first_mask, second_mask, *results.values()]:
                image.close()

    def test_same_coordinates_in_different_images_are_matched(self):
        first = solid_image((2, 2), (20, 40, 60), alpha=10)
        second = solid_image((2, 2), (220, 140, 80), alpha=200)
        region = {"x": 0, "y": 0, "width": 2, "height": 2}
        results = {}
        try:
            results = correct_linked_edges_batch(
                {"a": first, "b": second},
                [EdgeLink(EdgeRef("a", region, "top"), EdgeRef("b", region, "top"))],
            )
            self.assertEqual(results["a"].getpixel((0, 0)), (120, 90, 70, 10))
            self.assertEqual(results["b"].getpixel((0, 0)), (120, 90, 70, 200))
            self.assertEqual(first.getpixel((0, 0)), (20, 40, 60, 10))
        finally:
            first.close()
            second.close()
            for result in results.values():
                result.close()

    def test_image_count_and_aggregate_pixel_limits_fail_before_copying(self):
        first = solid_image((2, 2), (0, 0, 0))
        second = solid_image((2, 2), (255, 0, 0))
        region = {"x": 0, "y": 0, "width": 2, "height": 2}
        link = EdgeLink(EdgeRef("a", region, "left"), EdgeRef("b", region, "right"))
        try:
            with patch.object(correction, "MAX_IMAGES", 1):
                with self.assertRaisesRegex(ValueError, "images must contain"):
                    correct_linked_edges_batch({"a": first, "b": second}, [link])
            with patch.object(correction, "MAX_TOTAL_IMAGE_PIXELS", 7):
                with patch.object(first, "convert", side_effect=AssertionError("copied")):
                    with self.assertRaisesRegex(ValueError, "total working limit"):
                        correct_linked_edges_batch({"a": first, "b": second}, [link])
            self.assertEqual(first.getpixel((0, 0)), (0, 0, 0, 255))
            self.assertEqual(second.getpixel((0, 0)), (255, 0, 0, 255))
        finally:
            first.close()
            second.close()

    def test_second_edge_mask_scan_counts_its_full_region(self):
        first = solid_image((1, 1), (0, 0, 0))
        second = solid_image((5, 5), (255, 0, 0))
        second_mask = Image.new("L", (5, 5), 255)
        link = EdgeLink(
            EdgeRef("a", {"x": 0, "y": 0, "width": 1, "height": 1}, "left"),
            EdgeRef("b", {"x": 0, "y": 0, "width": 5, "height": 5}, "left",
                    second_mask),
        )
        try:
            with patch.object(correction, "MAX_SAMPLES", 10):
                with self.assertRaisesRegex(ValueError, "sample limit"):
                    correct_linked_edges_batch({"a": first, "b": second}, [link])
        finally:
            first.close()
            second.close()
            second_mask.close()

    def test_multi_file_matching_preserves_protected_pixels_and_alpha(self):
        first = solid_image((2, 2), (20, 40, 60), alpha=73)
        second = solid_image((3, 3), (220, 140, 80), alpha=191)
        first_before = np.array(first)
        second_before = np.array(second)
        protect_pixels = np.zeros((2, 2), dtype=np.uint8)
        protect_pixels[0, 1] = 255
        protection = Image.fromarray(protect_pixels, "L")
        try:
            results = correct_linked_edges_batch(
                {"a.png": first, "b.png": second},
                [EdgeLink(
                    EdgeRef("a.png", {"x": 0, "y": 0, "width": 2, "height": 2}, "right"),
                    EdgeRef("b.png", {"x": 0, "y": 0, "width": 3, "height": 3}, "left"),
                    reverse=True,
                )],
                protected={"a.png": protection},
            )
            a, b = np.array(results["a.png"]), np.array(results["b.png"])
            np.testing.assert_array_equal(a[0, 1], first_before[0, 1])
            self.assertEqual(tuple(a[1, 1, :3]), (120, 90, 70))
            self.assertEqual(tuple(b[0, 0, :3]), (120, 90, 70))
            self.assertEqual(tuple(b[2, 0, :3]), (120, 90, 70))
            self.assertEqual(tuple(b[1, 0, :3]), (220, 140, 80))
            np.testing.assert_array_equal(a[:, :, 3], first_before[:, :, 3])
            np.testing.assert_array_equal(b[:, :, 3], second_before[:, :, 3])
            np.testing.assert_array_equal(np.array(first), first_before)
            np.testing.assert_array_equal(np.array(second), second_before)
        finally:
            first.close()
            second.close()
            protection.close()
            for result in locals().get("results", {}).values():
                result.close()

    def test_same_image_corner_proposals_are_order_independent(self):
        image = solid_image((4, 4), (0, 0, 0), alpha=127)
        pixels = np.array(image)
        pixels[:2, :2, :3] = (20, 0, 0)    # upper-left
        pixels[:2, 2:, :3] = (100, 0, 0)   # upper-right
        pixels[2:, :2, :3] = (220, 0, 0)  # lower-left
        image.close()
        image = Image.fromarray(pixels, "RGBA")
        upper_left = {"x": 0, "y": 0, "width": 2, "height": 2}
        upper_right = {"x": 2, "y": 0, "width": 2, "height": 2}
        lower_left = {"x": 0, "y": 2, "width": 2, "height": 2}
        horizontal = EdgeLink(
            EdgeRef("sheet", upper_left, "right"),
            EdgeRef("sheet", upper_right, "left"),
        )
        vertical = EdgeLink(
            EdgeRef("sheet", upper_left, "bottom"),
            EdgeRef("sheet", lower_left, "top"),
        )
        forward = reverse = None
        try:
            forward = correct_linked_edges_batch(
                {"sheet": image}, [horizontal, vertical]
            )["sheet"]
            reverse = correct_linked_edges_batch(
                {"sheet": image}, [vertical, horizontal]
            )["sheet"]
            np.testing.assert_array_equal(np.array(forward), np.array(reverse))
            result = np.array(forward)
            self.assertEqual(int(result[1, 1, 0]), 90)
            np.testing.assert_array_equal(result[:, :, 3], pixels[:, :, 3])
        finally:
            image.close()
            if forward is not None:
                forward.close()
            if reverse is not None:
                reverse.close()

    def test_invalid_later_link_fails_without_mutating_inputs(self):
        first = solid_image((2, 2), (30, 60, 90), alpha=88)
        second = solid_image((2, 2), (180, 150, 120), alpha=201)
        snapshots = (np.array(first), np.array(second))
        good = EdgeLink(
            EdgeRef("first", {"x": 0, "y": 0, "width": 2, "height": 2}, "right"),
            EdgeRef("second", {"x": 0, "y": 0, "width": 2, "height": 2}, "left"),
        )
        bad = EdgeLink(
            EdgeRef("first", {"x": 0, "y": 0, "width": 2, "height": 2}, "top"),
            EdgeRef("missing", {"x": 0, "y": 0, "width": 2, "height": 2}, "bottom"),
        )
        try:
            with self.assertRaises(ValueError):
                correct_linked_edges_batch({"first": first, "second": second}, [good, bad])
            np.testing.assert_array_equal(np.array(first), snapshots[0])
            np.testing.assert_array_equal(np.array(second), snapshots[1])
        finally:
            first.close()
            second.close()


if __name__ == "__main__":
    unittest.main()
