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
