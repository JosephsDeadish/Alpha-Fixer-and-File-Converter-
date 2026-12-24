from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest
from PyQt6 import sip
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.core.settings_manager import SettingsManager
from src.core.texture_atlas import (
    extract_region, load_project, mask_runs_from_image, mask_runs_to_contours,
    save_project,
)
from src.ui.texture_atlas_builder import TextureAtlasBuilder


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _hole_mask_runs():
    return [
        [0, 0, 5], [1, 0, 5], [2, 0, 2], [2, 3, 5],
        [3, 0, 5], [4, 0, 5],
    ]


def test_detected_mask_contours_round_trip_holes_concavities_and_soft_alpha(tmp_path):
    runs = _hole_mask_runs()
    contours = mask_runs_to_contours(runs, (5, 5))
    assert len(contours) == 2
    contour_region = {
        "name": "Mask", "x": 1, "y": 2, "width": 5, "height": 5,
        "contours": contours,
    }

    alpha = np.arange(64, dtype=np.uint8).reshape((8, 8)) * 3 + 30
    pixels = np.zeros((8, 8, 4), dtype=np.uint8)
    pixels[:, :, :3] = (40, 90, 130)
    pixels[:, :, 3] = alpha
    image = Image.fromarray(pixels, "RGBA")
    try:
        extracted = extract_region(image, contour_region)
        try:
            assert extracted.getpixel((1, 2))[3] == alpha[4, 2]
            assert extracted.getpixel((2, 2))[3] == 0
        finally:
            extracted.close()

        project = tmp_path / "contours.atlas.json"
        save_project(
            project, "source.png", image.size, [contour_region], {}, image,
        )
        saved = load_project(project)["regions"][0]
        assert saved["contours"] == contours
        restored = extract_region(image, saved)
        try:
            assert restored.getpixel((1, 2))[3] == alpha[4, 2]
            assert restored.getpixel((2, 2))[3] == 0
        finally:
            restored.close()
    finally:
        image.close()


def test_mask_run_contour_conversion_is_exact_for_concave_hole_shape():
    runs = _hole_mask_runs()
    contours = mask_runs_to_contours(runs, (5, 5))
    mask = Image.new("L", (5, 5), 0)
    try:
        for y, left, right in runs:
            for x in range(left, right):
                mask.putpixel((x, y), 255)
        expected = mask_runs_from_image(mask)
    finally:
        mask.close()

    from src.core.texture_atlas import _region_shape_mask

    shape = _region_shape_mask(
        (5, 5), {"width": 5, "height": 5, "contours": contours}
    )
    try:
        assert mask_runs_from_image(shape) == expected
    finally:
        shape.close()


def test_randomized_mask_boundaries_round_trip_holes_and_diagonal_junctions():
    random = np.random.default_rng(20261224)
    patterns = [
        np.array([
            [1, 1, 1, 1, 1], [1, 0, 0, 0, 1], [1, 0, 1, 0, 1],
            [1, 0, 0, 0, 1], [1, 1, 1, 1, 1],
        ], dtype=bool),
        np.array([
            [1, 1, 0, 0], [1, 1, 1, 0], [0, 1, 1, 1], [0, 0, 1, 1],
        ], dtype=bool),
        np.array([
            [1, 0, 1, 1], [1, 1, 1, 0], [0, 1, 0, 0], [1, 1, 1, 1],
        ], dtype=bool),
    ]
    patterns.extend(random.random((9, 11)) < density
                    for density in (0.25, 0.45, 0.65)
                    for _ in range(40))
    for foreground in patterns:
        original = Image.fromarray(foreground.astype(np.uint8) * 255, "L")
        try:
            runs = mask_runs_from_image(original)
        finally:
            original.close()
        contours = mask_runs_to_contours(
            runs, (foreground.shape[1], foreground.shape[0])
        )
        shape = _mask_for_contours(contours, foreground.shape[1], foreground.shape[0])
        try:
            assert np.array_equal(np.asarray(shape) > 0, foreground)
        finally:
            shape.close()


def _mask_for_contours(contours, width, height):
    from src.core.texture_atlas import _region_shape_mask

    return _region_shape_mask(
        (width, height), {"width": width, "height": height, "contours": contours}
    )


def test_detected_mask_contour_drag_undo_redo_and_project_round_trip(app, tmp_path):
    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "settings.ini"),
    ):
        settings = SettingsManager()
    builder = TextureAtlasBuilder(settings)
    builder._recovery_path = tmp_path / "recovery.atlas.json"
    pixels = np.zeros((16, 20, 4), dtype=np.uint8)
    pixels[3:8, 4:9] = (60, 90, 120, 173)
    image = Image.fromarray(pixels, "RGBA")
    builder._load_atlas(str(tmp_path / "source.png"), image)
    builder._regions = [{
        "name": "Island", "group": "", "locked": False,
        "x": 4, "y": 3, "width": 5, "height": 5,
        "mask_runs": _hole_mask_runs(),
    }]
    builder._selected = 0
    builder._after_region_change("Loaded detected alpha mask.")
    before = builder._working_image.tobytes()
    try:
        builder._contour_editing.setChecked(True)
        assert builder._contour_editing.isEnabled()
        builder.resize(1000, 700)
        builder.show()
        app.processEvents()

        canvas = builder._canvas
        contour_index = next(
            index for index, contour in enumerate(canvas._vertex_contours)
            if (2, 2) in contour
        )
        ring = canvas._vertex_contours[contour_index]
        target_index = ring.index((2, 2))
        handle_index = sum(
            len(contour) for contour in canvas._vertex_contours[:contour_index]
        ) + target_index
        handle = canvas._vertex_handles[handle_index]
        start = canvas.mapFromScene(handle.pos())
        destination = canvas.mapFromScene(QPointF(handle.pos().x() + 1, handle.pos().y()))
        QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas.viewport(), destination, delay=20)
        QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=destination)

        edited = builder._regions[0]["contours"]
        assert edited[contour_index][target_index] == [3, 2]
        assert "mask_runs" not in builder._regions[0]
        assert builder._working_image.tobytes() == before

        project = tmp_path / "edited.atlas.json"
        save_project(
            project, builder._source_path, builder._source_image.size,
            builder._regions, builder._project_settings(), builder._working_image,
        )
        assert load_project(project)["regions"][0]["contours"] == edited

        builder.undo()
        assert builder._regions[0]["mask_runs"] == _hole_mask_runs()
        builder.redo()
        assert builder._regions[0]["contours"] == edited
        assert builder._working_image.tobytes() == before
    finally:
        builder.close()
        sip.delete(builder)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


@pytest.mark.parametrize("contours", [[], [[[0, 0], [3, 0], [0, 1]]]])
def test_contour_validation_rejects_empty_or_out_of_bounds_shape(contours):
    from src.core.texture_atlas import _region_shape_mask

    region = {"width": 2, "height": 2, "contours": contours}
    with pytest.raises(ValueError):
        _region_shape_mask((2, 2), region)
