from unittest.mock import patch

import numpy as np
import pytest
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from tests.test_painter_single_zone_preview import app, painter


def route(painter, action):
    return {
        "canvas": painter._on_copy_all_zones,
        "shared": painter._on_import_to_az_slot,
        "clear": painter._on_az_slot_clear,
        "delete": painter._on_az_slot_del,
    }[action]


def setup_slot(painter):
    painter._canvas._masks[0][0, 0] = 3
    painter._shared_zones = [(70, np.ones((3, 3), dtype=bool))]
    painter._az_slots[0] = [np.full((2, 2), 8, dtype=np.uint8), None]
    painter._az_slot_alphas[0] = {0: 12}
    painter._az_slot_names[0] = "Example"
    painter._az_slot_info[0] = "old"
    painter._update_az_slot_combo_item(0)
    painter._on_az_slot_selected(0)


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel])
def test_occupied_confirmation(painter, action, answer):
    setup_slot(painter)
    canvas = painter._canvas
    old = painter._az_slots[0]
    old_masks = [m.copy() for m in canvas._masks]
    alphas, history = tuple(canvas._zone_alphas), (tuple(canvas._undo_stack), tuple(canvas._redo_stack))
    source = painter._shared_zones[0][1].copy()
    status = painter._import_shared_status.text(), painter._az_slot_info_lbl.text()
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=answer) as confirm:
        route(painter, action)()
    args = confirm.call_args.args
    assert "Example" in args[2] and "Slot 1" in args[2]
    assert "masks and saved alpha values will be lost" in args[2]
    assert "image, canvas, or undo history" in args[2]
    assert args[4] == QMessageBox.StandardButton.Cancel
    if answer == QMessageBox.StandardButton.Cancel:
        assert painter._az_slots[0] is old
        assert painter._az_slot_alphas[0] == {0: 12}
        assert (painter._import_shared_status.text(), painter._az_slot_info_lbl.text()) == status
    elif action == "canvas":
        np.testing.assert_array_equal(painter._az_slots[0][0], old_masks[0])
        assert painter._az_slot_alphas[0][0] == alphas[0]
    elif action == "shared":
        np.testing.assert_array_equal(painter._az_slots[0][0], source * 255)
        assert painter._az_slot_alphas[0] == {0: 70}
    else:
        assert painter._az_slots[0] is None
        assert painter._az_slot_alphas[0] == {}
    if action != "delete" or answer == QMessageBox.StandardButton.Cancel:
        assert painter._az_slot_names[0] == "Example"
    for before, after in zip(old_masks, canvas._masks):
        np.testing.assert_array_equal(before, after)
    np.testing.assert_array_equal(source, painter._shared_zones[0][1])
    assert tuple(canvas._zone_alphas) == alphas
    assert (tuple(canvas._undo_stack), tuple(canvas._redo_stack)) == history


def test_default_and_escape(painter):
    setup_slot(painter)
    observed = {}
    def dismiss():
        dialog = QApplication.activeModalWidget()
        observed["default"] = dialog.standardButton(dialog.defaultButton())
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    QTimer.singleShot(0, dismiss)
    old = painter._az_slots[0]
    painter._on_az_slot_clear()
    assert observed["default"] == QMessageBox.StandardButton.Cancel
    assert painter._az_slots[0] is old


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
def test_empty_operations_never_prompt(painter, action):
    painter._shared_zones = [(70, np.ones((2, 2), dtype=bool))]
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError):
        route(painter, action)()


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
@pytest.mark.parametrize("change", ["selection", "selection_reverted", "target", "contents",
                                    "alpha", "name", "insert", "canvas_signal", "canvas_contents"])
def test_changed_slot_expires(painter, action, change):
    setup_slot(painter)
    old = painter._az_slots[0]
    def mutate(*_args):
        if change == "selection":
            painter._az_slot_combo.setCurrentIndex(1)
        elif change == "selection_reverted":
            painter._az_slot_combo.setCurrentIndex(1)
            painter._az_slot_combo.setCurrentIndex(0)
        elif change == "target":
            painter._az_slots[0] = list(old)
        elif change == "contents":
            old[0][0, 0] = 4
        elif change == "alpha":
            painter._az_slot_alphas[0][0] = 30
        elif change == "name":
            painter._az_slot_names[0] = "new"
        elif change == "insert":
            painter._on_az_slot_add()
        elif change == "canvas_signal":
            painter._canvas.mask_changed.emit(0)
        else:
            painter._canvas._masks[1][0, 0] = 9
            if action != "canvas":
                painter._canvas.mask_changed.emit(1)
        return QMessageBox.StandardButton.Yes
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=mutate), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        route(painter, action)()
    warning.assert_called_once()
    assert "try again" in warning.call_args.args[2]
    assert painter._az_slots[0] is not None
    assert painter._az_slot_info[0] == "old"


@pytest.mark.parametrize("action,change", [("canvas", "mask"), ("canvas", "alpha"),
                                           ("canvas", "image"), ("shared", "mask"),
                                           ("shared", "alpha"), ("shared", "list")])
def test_changed_source_expires(painter, action, change):
    setup_slot(painter)
    old = painter._az_slots[0]
    def mutate(*_args):
        if action == "canvas":
            if change == "mask":
                painter._canvas._masks[0][1, 1] = 255
            elif change == "alpha":
                painter._canvas._zone_alphas[0] = 99
            else:
                painter._canvas.unload_image()
        elif change == "mask":
            painter._shared_zones[0][1][0, 0] = False
        elif change == "alpha":
            painter._shared_zones[0] = (99, painter._shared_zones[0][1])
        else:
            painter._shared_zones.append((42, np.ones((2, 2), dtype=bool)))
        return QMessageBox.StandardButton.Yes
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=mutate), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        route(painter, action)()
    warning.assert_called_once()
    assert painter._az_slots[0] is old
    assert painter._az_slot_alphas[0] == {0: 12}


def test_nested_and_unchanged_name(painter):
    setup_slot(painter)
    def nested(*_args):
        with patch("src.ui.selective_alpha_tool.QInputDialog.getText", return_value=("Example", True)):
            painter._on_az_slot_rename()
        painter._on_az_slot_clear()
        painter._on_import_to_az_slot()
        return QMessageBox.StandardButton.Yes
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=nested) as confirm:
        painter._on_copy_all_zones()
    confirm.assert_called_once()
    assert painter._az_slot_names[0] == "Example"
    np.testing.assert_array_equal(painter._az_slots[0][0], painter._canvas._masks[0])


@pytest.mark.parametrize("action", ["canvas", "shared"])
def test_invalid_source_and_index_never_prompt(painter, action):
    setup_slot(painter)
    old = painter._az_slots[0]
    if action == "canvas":
        painter._canvas._masks[0] = np.array([[np.nan]])
    else:
        painter._shared_zones = [(10, np.array([[np.nan]]))]
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        route(painter, action)()
        warning.assert_called_once()
        painter._az_slot_combo.setCurrentIndex(-1)
        route(painter, action)()
    assert painter._az_slots[0] is old


def test_tooltip_modes_describe_confirmation():
    from src.ui.tooltip_manager import _NORMAL, _DUMBED, _VULGAR
    for tips in (_NORMAL, _DUMBED, _VULGAR):
        for key in ("sa_copy_all_zones", "sa_import_to_az_slot",
                    "sa_az_slot_clear", "sa_az_slot_del"):
            assert "confirm" in tips[key][0].lower()


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
def test_snapshot_failure_is_safe(painter, action):
    setup_slot(painter)
    old = painter._az_slots[0]
    with patch("src.ui.selective_alpha_tool._mask_digest", side_effect=MemoryError), \
            patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        route(painter, action)()
    warning.assert_called_once()
    assert painter._az_slots[0] is old
    assert painter._az_slot_alphas[0] == {0: 12}


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
def test_inconsistent_slot_metadata_is_safe(painter, action):
    setup_slot(painter)
    old = painter._az_slots[0]
    painter._az_slot_alphas.pop()
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError):
        route(painter, action)()
    assert painter._az_slots[0] is old


@pytest.mark.parametrize("action", ["canvas", "shared", "clear", "delete"])
def test_confirmation_does_not_hash_source_image(painter, action):
    from src.ui.selective_alpha_tool import _mask_digest
    setup_slot(painter)
    with patch("src.ui.selective_alpha_tool._mask_digest", wraps=_mask_digest) as digest, \
            patch("src.ui.selective_alpha_tool.QMessageBox.question",
                  return_value=QMessageBox.StandardButton.Yes):
        route(painter, action)()
    assert digest.call_count
    assert all(call.args[0] is not painter._canvas._src_arr for call in digest.call_args_list)


@pytest.mark.parametrize("action", ["shared", "clear", "delete"])
def test_noncanvas_actions_do_not_hash_canvas_masks(painter, action):
    from src.ui.selective_alpha_tool import _mask_digest
    setup_slot(painter)
    canvas_masks = tuple(painter._canvas._masks)
    with patch("src.ui.selective_alpha_tool._mask_digest", wraps=_mask_digest) as digest, \
            patch("src.ui.selective_alpha_tool.QMessageBox.question",
                  return_value=QMessageBox.StandardButton.Yes):
        route(painter, action)()
    assert digest.call_count
    assert all(not any(call.args[0] is mask for mask in canvas_masks)
               for call in digest.call_args_list)
