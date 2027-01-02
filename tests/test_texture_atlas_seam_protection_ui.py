from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox, QListWidget, QPushButton

from src.core.atlas_processing import AtlasProcessingCancelled
from src.core.settings_manager import SettingsManager
from src.ui.texture_atlas_builder import (
    TextureAtlasBuilder, _SEAM_WORKERS, _SeamCorrectionWorker,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def atlas_builder(app, tmp_path):
    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "settings.ini"),
    ):
        settings = SettingsManager()
    builder = TextureAtlasBuilder(settings)
    builder._recovery_path = tmp_path / "recovery.atlas.json"
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    for y in range(pixels.shape[0]):
        for x in range(pixels.shape[1]):
            pixels[y, x] = (x * 17, y * 23, (x + y) * 11, 173)
    builder._load_atlas(
        str(tmp_path / "source.png"), Image.fromarray(pixels, "RGBA")
    )
    try:
        yield builder
    finally:
        if not sip.isdeleted(builder):
            builder.close()
            sip.delete(builder)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def _set_regions(builder, regions, selected=0):
    builder._regions = regions
    builder._selected = selected
    builder._refresh_region_list()
    builder._refresh_canvas()
    builder._reset_history()


def _pixels(image):
    return np.asarray(image).copy()


def _wait_for_seam(builder):
    for _ in range(500):
        if builder._seam_worker is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for seam correction")


def test_seam_self_links_require_opposite_edges(app):
    def choices(values):
        combo = QComboBox()
        for value in values:
            combo.addItem(str(value), value)
        return combo

    controls = SimpleNamespace(
        _working_image=object(),
        _regions=[
            {"x": 0, "y": 0, "width": 4, "height": 4},
            {"x": 0, "y": 0, "width": 4, "height": 4},
            {"x": 5, "y": 0, "width": 4, "height": 4},
        ],
        _linked_first_region=choices([0, 1, 2]),
        _linked_second_region=choices([0, 1, 2]),
        _linked_first_edge=choices(["left", "right", "top", "bottom"]),
        _linked_second_edge=choices(["left", "right", "top", "bottom"]),
        _btn_queue_link=QPushButton(),
        _btn_blend_pair=QPushButton(),
        _btn_remove_link=QPushButton(),
        _btn_clear_links=QPushButton(),
        _btn_blend_links=QPushButton(),
        _btn_correct_wrap=QPushButton(),
        _seam_link_list=QListWidget(),
        _seam_links=[],
        _wrap_horizontal=QCheckBox(),
        _wrap_vertical=QCheckBox(),
        _set_status=Mock(),
        _require_image=lambda: True,
        _seam_endpoints_are_compatible=TextureAtlasBuilder._seam_endpoints_are_compatible,
    )
    opposite = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
    for second_region in (0, 1, 2):
        controls._linked_second_region.setCurrentIndex(second_region)
        for first in opposite:
            controls._linked_first_edge.setCurrentIndex(
                controls._linked_first_edge.findData(first))
            for second in opposite:
                controls._linked_second_edge.setCurrentIndex(
                    controls._linked_second_edge.findData(second))
                TextureAtlasBuilder._update_seam_controls(controls)
                expected = second_region == 2 or opposite[first] == second
                assert controls._btn_queue_link.isEnabled() == expected
                assert controls._btn_blend_pair.isEnabled() == expected
                if not expected:
                    TextureAtlasBuilder._queue_linked_region_edge(controls)
                    TextureAtlasBuilder._correct_linked_region_edges(controls)
                    assert not controls._seam_links
                    assert "opposite edges" in controls._set_status.call_args.args[0]


def test_seam_actions_follow_image_pair_queue_and_wrap_prerequisites(atlas_builder):
    builder = atlas_builder
    assert builder._btn_correct_wrap.isEnabled()
    assert not builder._btn_blend_pair.isEnabled()
    assert not builder._btn_queue_link.isEnabled()
    assert not builder._btn_blend_links.isEnabled()
    _set_regions(builder, [
        {"name": "one", "x": 0, "y": 0, "width": 3, "height": 3},
        {"name": "two", "x": 5, "y": 0, "width": 3, "height": 3, "locked": True},
    ])
    builder._linked_first_region.setCurrentIndex(builder._linked_first_region.findData(0))
    builder._linked_second_region.setCurrentIndex(builder._linked_second_region.findData(1))
    assert not builder._btn_queue_link.isEnabled()
    builder._regions[1]["locked"] = False
    builder._refresh_region_list()
    builder._linked_first_region.setCurrentIndex(builder._linked_first_region.findData(0))
    builder._linked_second_region.setCurrentIndex(builder._linked_second_region.findData(1))
    assert builder._btn_queue_link.isEnabled()
    assert builder._btn_blend_pair.isEnabled()
    builder._btn_queue_link.click()
    assert builder._btn_blend_links.isEnabled()
    assert builder._btn_clear_links.isEnabled()
    assert not builder._btn_remove_link.isEnabled()
    builder._seam_link_list.setCurrentRow(0)
    assert builder._btn_remove_link.isEnabled()
    builder._btn_clear_links.click()
    assert not builder._btn_blend_links.isEnabled()
    builder._wrap_horizontal.setChecked(False)
    builder._wrap_vertical.setChecked(False)
    assert not builder._btn_correct_wrap.isEnabled()
    builder._wrap_vertical.setChecked(True)
    assert builder._btn_correct_wrap.isEnabled()


def test_wrap_correction_protects_every_locked_shape_and_undoes(atlas_builder):
    builder = atlas_builder
    _set_regions(builder, [
        {"name": "active", "x": 3, "y": 3, "width": 2, "height": 2,
         "locked": False},
        {
            "name": "masked lock", "x": 0, "y": 0, "width": 2, "height": 4,
            "locked": True,
            "mask_runs": [[0, 0, 2], [1, 0, 2], [2, 1, 2], [3, 0, 1]],
        },
        {"name": "overlapping lock", "x": 1, "y": 1, "width": 2, "height": 3,
         "locked": True},
        {"name": "right-edge lock", "x": 11, "y": 0, "width": 1, "height": 2,
         "locked": True},
    ])
    builder._wrap_horizontal.setChecked(True)
    builder._wrap_vertical.setChecked(False)
    builder._seam_width.setValue(2)
    builder._seam_strength.setValue(100)
    before = _pixels(builder._working_image)

    builder._correct_seams()
    _wait_for_seam(builder)

    corrected = _pixels(builder._working_image)
    protected = np.zeros(before.shape[:2], dtype=bool)
    protected[0:2, 0:2] = True
    protected[1:4, 1:3] = True
    protected[0:2, 11:12] = True
    np.testing.assert_array_equal(corrected[protected], before[protected])
    assert not np.array_equal(corrected[2, 0, :3], before[2, 0, :3])
    assert not np.array_equal(corrected[5, 0, :3], before[5, 0, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])

    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)


def test_wrap_protects_contours_without_selection_and_restores_preview(atlas_builder):
    builder = atlas_builder
    _set_regions(builder, [{
        "name": "contour lock", "x": 0, "y": 0, "width": 2, "height": 4,
        "locked": True,
        "contours": [
            [[0, 0], [2, 0], [2, 4], [0, 4]],
            [[0, 1], [1, 1], [1, 2], [0, 2]],
        ],
    }], selected=-1)
    builder._wrap_horizontal.setChecked(True)
    builder._wrap_vertical.setChecked(True)
    builder._seam_width.setValue(1)
    builder._seam_strength.setValue(100)
    before = _pixels(builder._working_image)
    builder._show_tiling_preview()
    assert builder._preview_kind == "tiling"

    builder._correct_seams()
    _wait_for_seam(builder)

    corrected = _pixels(builder._working_image)
    np.testing.assert_array_equal(corrected[0, 0], before[0, 0])
    np.testing.assert_array_equal(corrected[1, 1], before[1, 1])
    assert not np.array_equal(corrected[1, 0, :3], before[1, 0, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])
    assert builder._preview_kind is None
    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)
    builder.redo()
    np.testing.assert_array_equal(_pixels(builder._working_image), corrected)


@pytest.mark.parametrize("dismiss_dialog", ["escape", "close"])
def test_wrap_correction_runs_in_worker_and_dialog_cancel_is_atomic(
        atlas_builder, monkeypatch, dismiss_dialog):
    builder = atlas_builder
    entered = Event()
    original = _pixels(builder._working_image)
    history_index = builder._history_index

    def wait_for_cancel(image, **options):
        entered.set()
        options["cancel_event"].wait(3)
        raise AtlasProcessingCancelled("cancelled in test worker")

    monkeypatch.setattr(
        "src.ui.texture_atlas_builder.correct_wrapping", wait_for_cancel,
    )
    builder._correct_seams()
    worker = builder._seam_worker
    assert worker is not None
    assert worker.parent() is None
    assert entered.wait(2)

    dialog = builder._seam_progress_dialog
    if dismiss_dialog == "escape":
        dialog.reject()
    else:
        dialog.close()
    assert dialog.isVisible()
    assert worker.cancel_event.is_set()
    _wait_for_seam(builder)

    np.testing.assert_array_equal(_pixels(builder._working_image), original)
    assert builder._history_index == history_index
    assert builder._seam_progress_dialog is None


def test_cancel_after_worker_signal_prevents_late_commit(
        atlas_builder, monkeypatch):
    builder = atlas_builder
    original = _pixels(builder._working_image)
    history_index = builder._history_index
    start = _SeamCorrectionWorker.start

    def start_with_late_cancel(worker, *args, **kwargs):
        worker.result_ready.connect(
            lambda completed: completed.cancel(),
            Qt.ConnectionType.DirectConnection,
        )
        return start(worker, *args, **kwargs)

    monkeypatch.setattr(_SeamCorrectionWorker, "start", start_with_late_cancel)
    builder._correct_seams()
    worker = builder._seam_worker
    assert worker is not None
    _wait_for_seam(builder)

    assert worker.cancel_event.is_set()
    np.testing.assert_array_equal(_pixels(builder._working_image), original)
    assert builder._history_index == history_index


@pytest.mark.parametrize("stale_state", ["pixels", "regions"])
def test_stale_seam_result_is_discarded_for_in_place_or_region_changes(
        atlas_builder, monkeypatch, stale_state):
    builder = atlas_builder
    entered = Event()
    release = Event()
    original = _pixels(builder._working_image)
    history_index = builder._history_index

    def hold_worker_output(image, **_options):
        entered.set()
        assert release.wait(3)
        image.putpixel((0, 0), (240, 20, 60, 255))

    monkeypatch.setattr(
        "src.ui.texture_atlas_builder.correct_wrapping", hold_worker_output,
    )
    builder._correct_seams()
    assert entered.wait(2)

    if stale_state == "pixels":
        builder._working_image.putpixel((1, 1), (5, 230, 70, 255))
    else:
        builder._regions.append({
            "name": "late region", "x": 0, "y": 0,
            "width": 1, "height": 1, "locked": True,
        })
    release.set()
    _wait_for_seam(builder)

    if stale_state == "pixels":
        assert builder._working_image.getpixel((1, 1)) == (5, 230, 70, 255)
    else:
        assert builder._working_image.getpixel((0, 0)) == tuple(original[0, 0])
    assert builder._history_index == history_index


def test_seam_worker_start_failure_cleans_up_without_mutation(
        atlas_builder, monkeypatch):
    builder = atlas_builder
    original = _pixels(builder._working_image)
    history_index = builder._history_index
    with patch.object(
        _SeamCorrectionWorker, "start",
        side_effect=RuntimeError("thread start rejected"),
    ), patch("src.ui.texture_atlas_builder.QMessageBox.critical") as show_error:
        builder._correct_seams()

    show_error.assert_called_once()
    assert builder._seam_worker is None
    assert builder._seam_progress_dialog is None
    assert builder._history_index == history_index
    np.testing.assert_array_equal(_pixels(builder._working_image), original)


def test_forced_builder_delete_cancels_unparented_seam_worker(
        atlas_builder, monkeypatch):
    builder = atlas_builder
    entered = Event()

    def wait_for_cancel(_image, **options):
        entered.set()
        options["cancel_event"].wait(3)
        raise AtlasProcessingCancelled("cancelled during teardown")

    monkeypatch.setattr(
        "src.ui.texture_atlas_builder.correct_wrapping", wait_for_cancel,
    )
    builder._correct_seams()
    worker = builder._seam_worker
    assert worker is not None
    assert entered.wait(2)
    assert worker.parent() is None

    sip.delete(builder)

    assert worker.cancel_event.is_set()
    assert worker.wait(3000)
    for _ in range(100):
        if worker not in _SEAM_WORKERS:
            break
        QTest.qWait(10)
    assert worker not in _SEAM_WORKERS


@pytest.mark.parametrize("queued", [False, True], ids=["single-pair", "queued-pair"])
def test_paired_edge_correction_protects_overlapping_locks_and_mask_holes(
        atlas_builder, queued):
    builder = atlas_builder
    _set_regions(builder, [
        {"name": "left endpoint", "x": 1, "y": 2, "width": 3, "height": 4,
         "locked": False},
        {"name": "right endpoint", "x": 8, "y": 2, "width": 3, "height": 4,
         "locked": False},
        {
            "name": "masked overlap", "x": 3, "y": 2, "width": 1, "height": 4,
            "locked": True,
            "mask_runs": [[0, 0, 1], [1, 0, 1], [3, 0, 1]],
        },
        {"name": "second overlap", "x": 3, "y": 2, "width": 1, "height": 2,
         "locked": True},
        {"name": "right endpoint lock", "x": 8, "y": 2, "width": 1, "height": 4,
         "locked": True},
    ])
    builder._seam_width.setValue(1)
    builder._seam_strength.setValue(100)
    builder._linked_first_region.setCurrentIndex(
        builder._linked_first_region.findData(0)
    )
    builder._linked_first_edge.setCurrentIndex(
        builder._linked_first_edge.findData("right")
    )
    builder._linked_second_region.setCurrentIndex(
        builder._linked_second_region.findData(1)
    )
    builder._linked_second_edge.setCurrentIndex(
        builder._linked_second_edge.findData("left")
    )
    before = _pixels(builder._working_image)

    if queued:
        builder._seam_links = [(0, "right", 1, "left", False)]
        builder._blend_queued_seam_links()
    else:
        builder._correct_linked_region_edges()

    corrected = _pixels(builder._working_image)
    locked_positions = [(3, 2), (3, 3), (3, 5),
                        (8, 2), (8, 3), (8, 4), (8, 5)]
    for x, y in locked_positions:
        np.testing.assert_array_equal(corrected[y, x], before[y, x])
    assert not np.array_equal(corrected[4, 3, :3], before[4, 3, :3])
    np.testing.assert_array_equal(corrected[..., 3], before[..., 3])

    builder.undo()
    np.testing.assert_array_equal(_pixels(builder._working_image), before)
