from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog

from src.core.selective_alpha_processor import apply_selective_alpha
from src.ui.selective_alpha_tool import SelectiveAlphaCanvas, SelectiveAlphaTool


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def canvas(app, tmp_path):
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, (128, 160, 4), dtype=np.uint8)
    path = tmp_path / "source.png"
    Image.fromarray(pixels).save(path)
    canvas = SelectiveAlphaCanvas()
    canvas.resize(200, 200)
    assert canvas.load_image(str(path))
    canvas.show()
    app.processEvents()
    canvas._zoom, canvas._pan_x, canvas._pan_y = 1, 0, 0
    canvas._refresh_composite()
    yield canvas
    canvas.close()


def image_bytes(image):
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    return bytes(bits)


def check_incremental(canvas):
    assert canvas._composite_regions and not canvas._composite_dirty
    with patch.object(canvas, "_rebuild_composite", wraps=canvas._rebuild_composite) as rebuild:
        canvas._refresh_composite()
        rebuild.assert_not_called()
    incremental = image_bytes(canvas._composite_qimage)
    full = image_bytes(canvas._rebuild_composite())
    left = np.frombuffer(incremental, dtype=np.uint8).reshape(canvas._img_h, canvas._img_w, 4)
    right = np.frombuffer(full, dtype=np.uint8).reshape(canvas._img_h, canvas._img_w, 4)
    mismatch = np.argwhere(np.any(left != right, axis=2))
    assert not len(mismatch), f"{len(mismatch)} differing pixels; first {mismatch[:5].tolist()}"


@pytest.mark.parametrize("view", ["result", "original", "alpha", "split"])
@pytest.mark.parametrize("symmetry", ["none", "horizontal", "vertical", "both"])
def test_stroke_regions_match_full_for_modes_and_edges(canvas, view, symmetry):
    c = canvas
    mask = np.zeros((128, 160), dtype=np.uint8)
    mask[0:40, 0:80] = 77  # legacy binary coverage, including outside the dab
    assert c.set_mask_from_array(0, mask)
    other = np.zeros_like(mask)
    other[0:50, 0:80] = 128
    assert c.set_mask_from_array(1, other, preserve_coverage=True)
    c.set_zone_alpha_label(0, 0)
    c.set_zone_alpha_label(1, 93)
    c.set_zone_priority(1, 40)
    c.set_view_mode(view)
    c.set_brush_symmetry(symmetry)
    c.set_brush_size(4)
    c.set_eraser_size(3)
    c.set_brush_dynamics(hardness=30, opacity=57, flow=73, feather=3)
    c._refresh_composite()

    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(1, 1))
    check_incremental(c)
    QTest.mouseMove(c, QPoint(17, 15))
    check_incremental(c)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(17, 15))
    c.set_tool("eraser")
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
    check_incremental(c)
    QTest.mouseMove(c, QPoint(20, 7))
    check_incremental(c)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 7))

    c.undo_mask()
    assert c._composite_dirty
    c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    c.redo_mask()
    assert c._composite_dirty
    c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())


def test_global_changes_and_labels_override_pending_regions(canvas):
    c = canvas
    c.set_brush_size(2)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert c._composite_dirty  # the first non-empty overlay changes the whole image
    c._refresh_composite()
    QTest.mouseMove(c, QPoint(21, 21))
    assert c._composite_regions
    c.set_zone_color(0, 3, 5, 7)
    assert c._composite_dirty
    c._refresh_composite()
    assert not c._composite_regions
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    c.set_show_alpha_labels(True)
    c._refresh_composite()
    QTest.mouseMove(c, QPoint(25, 25))
    assert c._composite_dirty
    c._refresh_composite()
    centroids, labels = list(c._zone_centroids), list(c._zone_label_points)
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    assert (centroids, labels) == (c._zone_centroids, c._zone_label_points)
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(25, 25))


def test_last_coverage_and_unknown_reference_callback_force_full(canvas):
    c = canvas
    c.set_brush_size(2)
    c.set_eraser_size(10)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    c._refresh_composite()
    c.set_tool("eraser")
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert not c._masks[0].any()
    assert c._composite_dirty
    c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))

    c._reference_preview_args = lambda masks: {}
    c._refresh_composite()
    c.set_tool("freehand")
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    c._refresh_composite()
    QTest.mouseMove(c, QPoint(25, 25))
    assert c._composite_dirty
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(25, 25))


def test_failed_incremental_composition_falls_back_to_full(canvas):
    c = canvas
    c.set_brush_size(2)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    c._refresh_composite()
    QTest.mouseMove(c, QPoint(23, 23))
    compose = c._compose_region

    def fail_patch(box):
        if box != (0, 0, c._img_w, c._img_h):
            raise RuntimeError("patch failure")
        return compose(box)

    with patch.object(c, "_compose_region", side_effect=fail_patch):
        c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    assert not c._live_preview_error
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(23, 23))


@pytest.mark.parametrize("tool", ["freehand", "eraser", "restore", "reference"])
def test_strokes_do_not_scan_full_masks(canvas, tool):
    c = canvas
    c._masks[0][125, 157] = 128
    c._soft_coverage_zones[0] = True
    c._reference_restore_mask[125, 157] = 120
    if tool == "reference":
        c._reference_restore_brush_enabled = True
        c._reference_alpha_available = True
    c.set_brush_size(2)
    c.set_eraser_size(2)
    c.set_tool("restore" if tool == "reference" else tool)
    c._composite_dirty = True
    c._refresh_composite()

    class NoFullAny(np.ndarray):
        def any(self, *args, **kwargs):
            assert self.shape != (128, 160), "full-mask any() during a stroke"
            return super().any(*args, **kwargs)

    c._masks = [mask.view(NoFullAny) for mask in c._masks]
    c._reference_restore_mask = c._reference_restore_mask.view(NoFullAny)
    count_nonzero = np.count_nonzero

    def bounded_count(mask, *args, **kwargs):
        assert mask.shape != (128, 160), "full-mask count during a stroke"
        return count_nonzero(mask, *args, **kwargs)

    with patch("src.ui.selective_alpha_tool.np.count_nonzero", side_effect=bounded_count):
        QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
        QTest.mouseMove(c, QPoint(106, 105))
        assert not c._composite_dirty
        QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(106, 105))
    c._masks = [mask.view(np.ndarray) for mask in c._masks]
    c._reference_restore_mask = c._reference_restore_mask.view(np.ndarray)
    for index, mask in enumerate(c._masks):
        assert c._composite_mask_counts[index] == count_nonzero(mask)
    assert c._composite_reference_count == count_nonzero(c._reference_restore_mask)
    check_incremental(c)


def test_restore_last_pixels_and_locked_zone_force_correct_rebuild(canvas):
    c = canvas
    c._masks[0][20, 20] = 1
    c._masks[1][20, 20] = 1
    c._masks[2][125, 157] = 1
    c.set_zone_locked(1, True)
    c.set_brush_size(3)
    c.set_tool("restore")
    c._refresh_composite()
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert c._composite_dirty
    assert not c._masks[0][20, 20]
    assert c._masks[1][20, 20] and c._masks[2][125, 157]
    c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    c.undo_mask()
    c._refresh_composite()
    assert c._masks[0][20, 20]
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())


def test_reentrant_rebuild_during_restore_discards_stroke_counts(canvas):
    c = canvas
    c._masks[0][20:30, 20:30] = 255
    c._masks[1][20:30, 20:30] = 255
    c.set_brush_size(2)
    c.set_tool("restore")
    c._composite_dirty = True
    c._refresh_composite()
    refreshed = []

    def refresh_once(_index):
        if not refreshed:
            refreshed.append(True)
            c._refresh_composite()

    c.mask_changed.connect(refresh_once)
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(24, 24))
    assert refreshed and c._composite_dirty
    c._refresh_composite()
    assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(24, 24))
    c.mask_changed.disconnect(refresh_once)


@pytest.mark.parametrize("width", [157, 158, 159, 161])
def test_odd_widths_and_queued_moves(canvas, tmp_path, width):
    rng = np.random.default_rng(width)
    pixels = rng.integers(0, 256, (129, width, 4), dtype=np.uint8)
    path = tmp_path / "odd.png"
    Image.fromarray(pixels).save(path)
    assert canvas.load_image(str(path))
    canvas._zoom, canvas._pan_x, canvas._pan_y = 1, 0, 0
    mask = np.zeros((129, width), dtype=np.uint8)
    mask[3:120, 3:120] = 128
    assert canvas.set_mask_from_array(0, mask, preserve_coverage=True)
    canvas.set_brush_size(4)
    canvas.set_brush_dynamics(hardness=30, opacity=57, flow=73, feather=3)
    canvas._refresh_composite()
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(35, 38))
    QTest.mouseMove(canvas, QPoint(38, 42))
    QTest.mouseMove(canvas, QPoint(40, 45))
    check_incremental(canvas)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(40, 45))


def test_reference_restore_pointer_and_export(app, tmp_path):
    path = tmp_path / "source.png"
    output = tmp_path / "output.png"
    pixels = np.full((128, 160, 4), (32, 63, 91, 210), dtype=np.uint8)
    Image.fromarray(pixels).save(path)
    widget = SelectiveAlphaTool()
    try:
        assert widget.open_image_path(str(path))
        c = widget._canvas
        widget.show()
        app.processEvents()
        c._zoom, c._pan_x, c._pan_y = 1, 0, 0
        c.set_brush_size(3)
        c.set_brush_dynamics(opacity=50, feather=2)
        c.set_zone_alpha_label(0, 35)
        c._refresh_composite()
        QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(30, 30))
        assert c._composite_dirty
        c._refresh_composite()
        QTest.mouseMove(c, QPoint(40, 35))
        check_incremental(c)
        QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(40, 35))

        reference = np.arange(160, dtype=np.uint8)[None, :].repeat(128, axis=0)
        widget.receive_shared_alpha_channel(reference)
        widget._use_shared_alpha.setChecked(True)
        widget._reference_brush_check.setChecked(True)
        mask = np.zeros((128, 160), dtype=np.uint8)
        mask[25:40, 25:45] = 128
        assert c.set_mask_from_array(1, mask, preserve_coverage=True)
        c.set_zone_alpha_label(1, 120)
        c.set_zone_priority(1, 40)
        c.set_zone_locked(1, True)
        c.set_zone_visible(1, False)
        c._refresh_composite()
        QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=QPoint(30, 30))
        assert c._composite_dirty
        c._refresh_composite()

        class NoFullReferenceAny(np.ndarray):
            def any(self, *args, **kwargs):
                assert self.shape != (128, 160), "full reference scan during preview"
                return super().any(*args, **kwargs)

        c._reference_restore_mask = c._reference_restore_mask.view(NoFullReferenceAny)
        QTest.mouseMove(c, QPoint(38, 35))
        assert c._composite_regions and not c._composite_dirty
        with patch.object(c, "_rebuild_composite", wraps=c._rebuild_composite) as rebuild:
            c._refresh_composite()
            rebuild.assert_not_called()
        c._reference_restore_mask = c._reference_restore_mask.view(np.ndarray)
        assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
        QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=QPoint(38, 35))
        c.undo_mask()
        c._refresh_composite()
        assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())
        c.redo_mask()
        c._refresh_composite()
        assert image_bytes(c._composite_qimage) == image_bytes(c._rebuild_composite())

        masks = c.get_masks_for_output()
        with apply_selective_alpha(
            c.get_source_image(), masks, c._zone_alphas, c._zone_output_enabled,
            c._zone_priorities, **widget._reference_output_args(masks),
        ) as expected:
            expected_pixels = np.array(expected)
        with patch.object(QFileDialog, "getSaveFileName",
                          return_value=(str(output), "PNG (*.png)")), \
                patch.object(widget, "_offer_delete_original"):
            widget._on_save()
        with Image.open(output) as saved:
            np.testing.assert_array_equal(np.array(saved), expected_pixels)
    finally:
        widget.close()
