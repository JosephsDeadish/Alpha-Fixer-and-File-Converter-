import io
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, QRect, QTimer, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from src.core.seed_color_region import MAX_SEED_IMAGE_PIXELS
from src.ui.seed_color_region_dialog import SeedColorRegionDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app):
    widget = SeedColorRegionDialog()
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def click_pixel(dialog, x, y):
    rect = dialog.canvas.image_rect()
    point = QPoint(
        round(rect.left() + (x + 0.5) * rect.width() / dialog._display.width()),
        round(rect.top() + (y + 0.5) * rect.height() / dialog._display.height()),
    )
    QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=point)


def selection_mask(dialog, size):
    mask = np.zeros((size[1], size[0]), dtype=bool)
    region = dialog.selected_region()
    if region:
        for row, left, right in region["mask_runs"]:
            mask[region["y"] + row, region["x"] + left:region["x"] + right] = True
    return mask


@pytest.mark.parametrize("connectivity, expected_area", [(0, 5), (1, 9)])
def test_expand_and_contract_use_connectivity_and_exclude_transparent_pixels(
        dialog, connectivity, expected_area):
    pixels = np.full((7, 7, 4), (0, 0, 0, 255), dtype=np.uint8)
    pixels[3, 3] = (100, 100, 100, 255)
    pixels[3, 4, 3] = 0  # Also represents a locked pixel supplied as transparent.
    original = pixels.copy()
    with Image.fromarray(pixels, "RGBA") as image:
        dialog.set_image(image)
        dialog.connectivity.setCurrentIndex(connectivity)
        dialog._select_seed(3, 3)
        QTest.mouseClick(dialog.expand_button, Qt.MouseButton.LeftButton)
        expanded = selection_mask(dialog, image.size)
        assert expanded.sum() == expected_area - 1
        assert not expanded[3, 4]
        assert dialog.canvas._overlay.pixelColor(4, 3).alpha() == 0
        QTest.mouseClick(dialog.contract_button, Qt.MouseButton.LeftButton)
        # The protected hole makes the center a boundary too.
        assert np.array_equal(selection_mask(dialog, image.size), expanded)
        assert "empty" in dialog.status.text()
        assert np.array_equal(np.asarray(image), original)


def test_refinement_preserves_corrections_and_contracts_at_image_edge(dialog):
    pixels = np.full((7, 7, 4), (10, 10, 10, 255), dtype=np.uint8)
    with Image.fromarray(pixels, "RGBA") as image:
        dialog.set_image(image)
        dialog._select_seed(3, 3)
        dialog.manual_mode.setCurrentIndex(1)
        dialog.manual_brush.setValue(1)
        dialog._paint_correction(3, 3)
        before = selection_mask(dialog, image.size)
        QTest.mouseClick(dialog.contract_button, Qt.MouseButton.LeftButton)
        contracted = selection_mask(dialog, image.size)
        assert not contracted[0, :].any()
        assert not contracted[:, 0].any()
        assert not contracted[3, 3]
        assert np.all(contracted <= before)
        QTest.mouseClick(dialog.expand_button, Qt.MouseButton.LeftButton)
        assert not selection_mask(dialog, image.size)[3, 3]
        dialog.color_tolerance.setValue(1)
        assert not selection_mask(dialog, image.size)[3, 3]
        dialog.reject()
        assert dialog.selected_region() is None


def test_refinement_rejects_run_limit_without_changing_selection(dialog):
    pixels = np.full((5, 5, 4), (0, 0, 0, 255), dtype=np.uint8)
    pixels[2, 2] = (100, 100, 100, 255)
    with Image.fromarray(pixels, "RGBA") as image:
        dialog.set_image(image)
        dialog._select_seed(2, 2)
        before = dialog.selected_region()
        with patch("src.ui.seed_color_region_dialog.MAX_SEED_REGION_RUNS", 1):
            QTest.mouseClick(dialog.expand_button, Qt.MouseButton.LeftButton)
        assert dialog.selected_region() == before
        assert "run limit" in dialog.status.text()
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()


def test_repeated_expansion_cannot_cross_transparent_barrier(dialog):
    pixels = np.full((5, 7, 4), (0, 0, 0, 255), dtype=np.uint8)
    pixels[2, 1] = (100, 100, 100, 255)
    pixels[:, 3, 3] = 0
    with Image.fromarray(pixels, "RGBA") as image:
        dialog.set_image(image)
        dialog.connectivity.setCurrentIndex(1)
        dialog._select_seed(1, 2)
        for _ in range(8):
            dialog._refine_mask(expand=True)
        mask = selection_mask(dialog, image.size)
        assert mask[:, :3].all()
        assert not mask[:, 3:].any()


def test_refinement_contract_and_expand_can_be_accepted(dialog):
    with Image.new("RGBA", (7, 7), "red") as image:
        dialog.set_image(image)
        dialog.connectivity.setCurrentIndex(1)
        dialog._select_seed(3, 3)
        dialog._refine_mask(expand=False)
        mask = selection_mask(dialog, image.size)
        assert mask.sum() == 25
        dialog._refine_mask(expand=True)
        assert selection_mask(dialog, image.size).all()
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert selection_mask(dialog, image.size).all()


def test_refinement_is_disabled_while_detection_is_pending(dialog):
    with Image.new("RGBA", (64, 64), "red") as image:
        dialog.set_image(image)
        dialog._select_seed(1, 1)
        observed = []

        def attempt_during_detection():
            observed.append((dialog.expand_button.isEnabled(),
                             dialog.contract_button.isEnabled()))
            dialog._refine_mask(expand=False)
            dialog._selection_progress.cancel()

        QTimer.singleShot(0, attempt_during_detection)
        dialog.color_tolerance.setValue(1)
        assert observed == [(False, False)]
        assert dialog.selected_region() is None
        assert not dialog.expand_button.isEnabled()


def test_refinement_limit_and_split_mode_disable_controls(app):
    with Image.new("RGBA", (4, 4), "red") as image:
        with patch("src.ui.seed_color_region_dialog._MAX_REFINEMENT_PIXELS", 15):
            widget = SeedColorRegionDialog()
            widget.set_image(image)
            widget._select_seed(1, 1)
            assert not widget.expand_button.isEnabled()
            assert "15 pixels" in widget.expand_button.toolTip()
        widget.reject()
        widget = SeedColorRegionDialog(allow_manual_correction=False)
        widget.set_image(image)
        widget._select_seed(1, 1)
        assert not widget.expand_button.isEnabled()
        before = widget.selected_region()
        widget._refine_mask(expand=False)
        assert widget.selected_region() == before
        widget.reject()


def test_compact_large_font_dialog_and_keyboard_preview(app):
    widget = SeedColorRegionDialog()
    widget.setFont(QFont("Sans Serif", 16))
    with patch.object(widget, "_available_geometry", return_value=QRect(0, 0, 640, 480)):
        widget.set_image(Image.new("RGBA", (12, 8), (40, 100, 50, 200)))
        widget.show()
        app.processEvents()
        assert widget.width() <= 640 and widget.height() <= 480
        assert widget._scroll_area.horizontalScrollBar().maximum() == 0
        assert widget._scroll_area.verticalScrollBar().maximum() > 0
        assert widget.buttons.isVisible()
        widget._scroll_area.ensureWidgetVisible(widget.canvas)
        widget.canvas.setFocus()
        QTest.keyClick(widget.canvas, Qt.Key.Key_Return)
        assert widget.selected_seed() == (6, 4)
        QTest.keyClick(widget.canvas, Qt.Key.Key_Left)
        QTest.keyClick(widget.canvas, Qt.Key.Key_Space)
        assert widget.selected_seed() == (5, 4)
        assert widget.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    widget.close()


def test_click_preview_tolerances_and_atlas_result_are_non_destructive(dialog):
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    pixels[2:6, 3:9] = (40, 100, 50, 200)
    pixels[2, 4] = (45, 100, 50, 50)
    pixels[3, 5, 3] = 0
    image = Image.fromarray(pixels)
    try:
        dialog.set_image(image)
        assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        click_pixel(dialog, 3, 2)
        result = dialog.selected_region()
        assert (result["x"], result["y"], result["width"], result["height"]) == (3, 2, 6, 4)
        assert dialog.canvas._overlay.pixelColor(5, 3).alpha() == 0
        assert dialog.canvas._overlay.pixelColor(4, 2).alpha() == 0
        dialog.color_tolerance.setValue(5)
        assert dialog.canvas._overlay.pixelColor(4, 2).alpha() == 50 * 120 // 255
        dialog.alpha_tolerance.setValue(100)
        assert dialog.canvas._overlay.pixelColor(4, 2).alpha() == 0
        assert dialog.canvas._overlay.pixelColor(3, 2).alpha() == 200 * 120 // 255
        result = dialog.selected_region()
        result["mask_runs"].clear()
        assert dialog.selected_region()["mask_runs"]
        assert np.array_equal(np.asarray(image), pixels)
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_region()["x"] == 3
        assert dialog.selected_seed() == (3, 2)
    finally:
        image.close()


def test_textured_region_controls_update_preview_without_changing_source(dialog):
    pixels = np.zeros((1, 6, 4), dtype=np.uint8)
    pixels[0, :, :3] = [(10, 20, 30), (15, 25, 35), (20, 30, 40),
                         (45, 55, 65), (50, 60, 70), (55, 65, 75)]
    pixels[0, :, 3] = [255, 180, 255, 180, 220, 255]
    original = pixels.copy()
    image = Image.fromarray(pixels)
    try:
        dialog.set_image(image)
        dialog.color_tolerance.setValue(0)
        dialog.alpha_tolerance.setValue(255)
        click_pixel(dialog, 0, 0)
        assert dialog.canvas._overlay.pixelColor(1, 0).alpha() == 0
        dialog.color_tolerance.setValue(255)
        dialog.gradient_tolerance.setValue(5)
        assert dialog.canvas._overlay.pixelColor(5, 0).alpha() > 0
        dialog.gradient_mode.setChecked(True)
        result = dialog.selected_region()
        mask = np.zeros((1, 6), dtype=bool)
        for y, left, right in result["mask_runs"]:
            mask[result["y"] + y, result["x"] + left:result["x"] + right] = True
        assert np.array_equal(mask, [[1, 1, 1, 0, 0, 0]])
        assert dialog.canvas._overlay.pixelColor(3, 0).alpha() == 0
        assert np.array_equal(np.asarray(image), original)
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    finally:
        image.close()


def test_ranked_candidates_support_rejection_manual_correction_and_acceptance(dialog):
    pixels = np.full((12, 16, 4), (22, 24, 26, 255), dtype=np.uint8)
    pixels[2:10, 2:14, :3] = (100, 80, 60)
    pixels[2:10, 8:14, :3] = (115, 90, 65)
    original = pixels.copy()
    image = Image.fromarray(pixels, "RGBA")
    try:
        dialog.set_image(image)
        dialog.color_tolerance.setValue(20)
        dialog.alpha_tolerance.setValue(0)
        dialog.gradient_mode.setChecked(True)
        dialog.gradient_tolerance.setValue(20)
        dialog.texture_mode.setChecked(True)
        dialog.texture_tolerance.setValue(80)
        dialog._select_seed(3, 4)
        assert dialog.candidates.count() >= 2
        assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        first_preview = dialog.canvas._overlay.cacheKey()
        dialog.candidates.setCurrentRow(
            (dialog.candidates.currentRow() + 1) % dialog.candidates.count()
        )
        assert dialog.canvas._overlay.cacheKey() != first_preview
        dialog._reject_candidate()
        assert dialog.candidates.count() >= 1

        dialog.manual_mode.setCurrentIndex(1)
        dialog.manual_brush.setValue(1)
        dialog._paint_correction(4, 4)
        selected = dialog.selected_region()
        mask = np.zeros((image.height, image.width), dtype=bool)
        for row, left, right in selected["mask_runs"]:
            mask[selected["y"] + row,
                 selected["x"] + left:selected["x"] + right] = True
        assert not mask[4, 4]
        assert np.array_equal(np.asarray(image), original)
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert 0 <= dialog.selected_confidence() <= 100
        assert dialog.selected_region()["mask_runs"]
    finally:
        image.close()


def test_connectivity_control_toggles_diagonal_growth(dialog):
    pixels = np.asarray([
        [(80, 100, 120, 255), (10, 20, 30, 255)],
        [(40, 50, 60, 255), (81, 100, 120, 255)],
    ], dtype=np.uint8)
    image = Image.fromarray(pixels, "RGBA")
    try:
        dialog.set_image(image)
        dialog.color_tolerance.setValue(1)
        click_pixel(dialog, 0, 0)
        area = lambda: sum(
            right - left
            for _row, left, right in dialog.selected_region()["mask_runs"]
        )
        assert area() == 1
        dialog.connectivity.setCurrentIndex(1)
        assert area() == 2
        assert np.array_equal(np.asarray(image), pixels)
    finally:
        image.close()


def test_click_mapping_letterboxing_edges_and_transparent_seed(dialog, app):
    image = Image.new("RGBA", (8, 2), (25, 30, 40, 255))
    image.putpixel((7, 1), (0, 0, 0, 0))
    try:
        dialog.set_image(image)
        app.processEvents()
        rect = dialog.canvas.image_rect()
        assert rect.top() > 0
        QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
        assert dialog.selected_region() is None
        click_pixel(dialog, 0, 0)
        assert "Seed (0, 0)" in dialog.status.text()
        click_pixel(dialog, 7, 1)
        assert dialog.selected_region() is None
        assert "transparent" in dialog.status.text()
        assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
        click_pixel(dialog, 6, 1)
        assert "Seed (6, 1)" in dialog.status.text()
    finally:
        image.close()


def test_load_first_frame_from_bytes_and_cancel_file_chooser(dialog):
    stream = io.BytesIO()
    with Image.new("RGBA", (4, 3), (10, 20, 30, 120)) as image:
        image.save(stream, format="PNG")
    stream.seek(0)
    assert dialog.load_image(stream)
    click_pixel(dialog, 3, 2)
    expected = dialog.selected_region()
    with patch("src.ui.seed_color_region_dialog.QFileDialog.getOpenFileName", return_value=("", "")):
        QTest.mouseClick(dialog.load_button, Qt.MouseButton.LeftButton)
    assert dialog.selected_region() == expected


def test_load_button_and_ok_button(dialog):
    source = Image.new("RGB", (3, 2), "blue")
    with patch("src.ui.seed_color_region_dialog.QFileDialog.getOpenFileName",
               return_value=("chosen.png", "")), \
         patch("src.ui.seed_color_region_dialog.Image.open", return_value=source) as opener:
        QTest.mouseClick(dialog.load_button, Qt.MouseButton.LeftButton)
    opener.assert_called_once_with("chosen.png")
    click_pixel(dialog, 2, 1)
    QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Ok),
                     Qt.MouseButton.LeftButton)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_region() == {
        "x": 0, "y": 0, "width": 3, "height": 2,
        "mask_runs": [[0, 0, 3], [1, 0, 3]],
    }


def test_failed_load_and_failed_detection_clear_stale_selection(dialog):
    with Image.new("RGBA", (2, 2), "red") as image:
        dialog.set_image(image)
    click_pixel(dialog, 0, 0)
    assert dialog.selected_region()
    assert not dialog.load_image(io.BytesIO(b"not an image"))
    assert dialog.selected_region() is None
    assert "Could not load" in dialog.status.text()
    click_pixel(dialog, 0, 0)
    with patch("src.ui.seed_color_region_dialog.detect_seed_color_region",
               side_effect=ValueError("run limit")):
        dialog.color_tolerance.setValue(1)
    assert dialog.selected_region() is None
    assert "run limit" in dialog.status.text()
    assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()


def test_oversized_input_rejected_before_decode_and_no_stale_result(dialog):
    with Image.new("RGB", (2, 2), "red") as image:
        dialog.set_image(image)
    click_pixel(dialog, 0, 0)
    with Image.new("1", (MAX_SEED_IMAGE_PIXELS + 1, 1)) as oversized:
        with pytest.raises(ValueError, match="pixel limit"):
            dialog.set_image(oversized)
    assert dialog.selected_region() is None


def test_detection_cancel_is_visible_and_leaves_no_stale_mask(dialog):
    with Image.new("RGBA", (64, 64), (20, 40, 60, 255)) as image:
        dialog.set_image(image)

    def cancel_progress():
        if dialog._selection_progress is not None:
            dialog._selection_progress.cancel()

    QTimer.singleShot(0, cancel_progress)
    dialog._select_seed(4, 5)
    assert dialog.selected_region() is None
    assert "cancelled" in dialog.status.text().lower()
    assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    assert dialog._selection_progress is None


def test_dialog_close_during_detection_waits_for_cooperative_cancel(dialog):
    with Image.new("RGBA", (64, 64), (20, 40, 60, 255)) as image:
        dialog.set_image(image)

    QTimer.singleShot(0, dialog.reject)
    dialog._select_seed(4, 5)
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog._selection_progress is None
    assert dialog._image is None


def test_parameter_change_during_progress_restarts_latest_selection(dialog):
    with Image.new("RGBA", (64, 64), (20, 40, 60, 255)) as image:
        dialog.set_image(image)

    QTimer.singleShot(0, lambda: dialog.color_tolerance.setValue(1))
    dialog._select_seed(4, 5)
    assert dialog.selected_seed() == (4, 5)
    assert dialog._selection_cache_key[1] == 1
    assert dialog._selection_progress is None
    assert dialog._selection_in_progress_key is None
    assert not dialog._selection_refresh_pending


def test_reject_clears_result_and_accept_requires_selection(dialog):
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    with Image.new("RGB", (2, 2), "red") as image:
        dialog.set_image(image)
    click_pixel(dialog, 0, 0)
    assert dialog.selected_region()
    dialog.reject()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog.selected_region() is None


def test_current_image_is_copied_and_accept_returns_exact_mask(dialog):
    with Image.new("RGBA", (6, 5), (0, 0, 0, 0)) as image:
        for point in ((2, 1), (3, 1), (2, 2), (2, 3)):
            image.putpixel(point, (75, 100, 25, 160))
        dialog.set_image(image)
        image.putpixel((2, 1), (0, 0, 0, 0))
    click_pixel(dialog, 2, 1)
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_region() == {
        "x": 2, "y": 1, "width": 2, "height": 3,
        "mask_runs": [[0, 0, 2], [1, 0, 1], [2, 0, 1]],
    }
