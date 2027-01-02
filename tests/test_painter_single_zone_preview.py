from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox

from src.ui.selective_alpha_tool import SelectiveAlphaTool, _mask_digest, _mask_preview_pixmap


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def painter(app, tmp_path_factory):
    with patch(
        "src.ui.selective_alpha_tool.user_data_directory",
        return_value=tmp_path_factory.mktemp("painter-user-data"),
    ):
        widget = SelectiveAlphaTool()
        with patch("src.ui.selective_alpha_tool.Image.open",
                   side_effect=lambda _: Image.new("RGBA", (5, 5), (10, 20, 30, 40))):
            assert widget._canvas.load_image("memory")
        yield widget
        widget._canvas.unload_image()
        widget.close()
        app.processEvents()


def _source_and_route(painter, path, source):
    if path == "clipboard":
        painter._mask_clipboard = source
        return lambda: painter._canvas.paste_requested.emit(0)
    if path == "slot":
        painter._mask_slots[0] = source
        return lambda: painter._on_paste_from_slot(0)
    painter._shared_zones = [(18, source)]
    return lambda: painter._canvas.paste_from_alpha_requested.emit()


def _dialog_action(callback):
    def act():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        callback(dialog)
    QTimer.singleShot(0, act)


@pytest.mark.parametrize("path", ["clipboard", "slot", "shared"])
@pytest.mark.parametrize("sizing", ["stretch", "fit", "fill", "center"])
@pytest.mark.parametrize("mode", ["replace", "add"])
def test_apply_prepared_once_and_undo(painter, path, sizing, mode):
    c = painter._canvas
    c._masks[0][0, 0] = 1
    c._masks[1][1, 1] = 1
    c.set_zone_alpha_label(0, 73)
    before = c._masks[0].copy()
    source = np.array([[1, 0, 1], [0, 1, 0]], dtype=np.uint8)
    source_before = source.copy()
    route = _source_and_route(painter, path, source)
    painter._paste_preview_check.setChecked(True)
    painter._paste_mode_combo.setCurrentIndex(painter._paste_mode_combo.findData(mode))
    painter._paste_sizing_combo.setCurrentIndex(painter._paste_sizing_combo.findData(sizing))
    expected = c._prepare_mask(source, sizing=sizing)
    if mode == "add":
        expected[before != 0] = before[before != 0]
    original_image = np.array(c.get_source_image())
    _dialog_action(lambda dialog: dialog.accept())
    with patch.object(c, "_prepare_mask", wraps=c._prepare_mask) as prepare, \
            patch.object(c, "_commit_prepared_mask", wraps=c._commit_prepared_mask) as commit:
        route()
    assert prepare.call_count == commit.call_count == 1
    assert c._masks[0] is commit.call_args.args[1]
    np.testing.assert_array_equal(c._masks[0], expected)
    np.testing.assert_array_equal(source, source_before)
    np.testing.assert_array_equal(np.array(c.get_source_image()), original_image)
    assert c._zone_alphas[0] == 73 and c._masks[1][1, 1] == 1
    assert len(c._undo_stack) == 1
    c.undo_mask()
    np.testing.assert_array_equal(c._masks[0], before)
    c.redo_mask()
    np.testing.assert_array_equal(c._masks[0], expected)
    assert c._zone_alphas[0] == 73


@pytest.mark.parametrize("path", ["clipboard", "slot", "shared"])
def test_cancel_is_noop(painter, path):
    c = painter._canvas
    route = _source_and_route(painter, path, np.ones((2, 3), dtype=np.uint8))
    painter._paste_preview_check.setChecked(True)
    _dialog_action(lambda dialog: dialog.reject())
    route()
    assert not c._undo_stack and not c._masks[0].any()


@pytest.mark.parametrize("path", ["slot", "shared"])
def test_changed_slot_or_shared_source_expires(painter, path):
    source = np.ones((2, 2), dtype=np.uint8)
    route = _source_and_route(painter, path, source)
    painter._paste_preview_check.setChecked(True)
    def replace(dialog):
        if path == "slot":
            painter._mask_slots[0] = source.copy()
        else:
            painter._shared_zones.clear()
        dialog.accept()
    _dialog_action(replace)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        route()
    assert warning.call_count == 1 and not painter._canvas._undo_stack


def test_default_and_layouts_bypass_preview(painter):
    c = painter._canvas
    assert not painter._paste_preview_check.isChecked()
    source = np.ones((2, 2), dtype=np.uint8)
    painter._mask_clipboard = source
    with patch("src.ui.selective_alpha_tool._MaskPastePreview", side_effect=AssertionError):
        painter._on_paste_mask(0)
        painter._paste_preview_check.setChecked(True)
        painter._az_slots[0] = [source]
        painter._az_slot_alphas[0] = {0: 42}
        painter._on_paste_all_zones()
        assert c._zone_alphas[0] == 42
        painter._shared_zones = [(33, source)]
        painter._on_import_shared_zones()
        assert c._zone_alphas[0] == 33


@pytest.mark.parametrize("change", ["image", "zone", "destination", "mask_signal",
                                    "alpha", "history", "sizing", "mode", "mode_reverted", "clipboard",
                                    "source_contents", "reentrant"])
def test_stale_preview_does_not_commit(painter, change):
    c = painter._canvas
    source = np.ones((2, 2), dtype=np.uint8)
    painter._mask_clipboard = source
    painter._paste_preview_check.setChecked(True)
    def mutate(dialog):
        if change == "image":
            c.unload_image()
        elif change == "zone":
            c.set_active_zone(1)
        elif change == "destination":
            c._masks[0][0, 0] = 1
        elif change == "mask_signal":
            c.mask_changed.emit(1)
        elif change == "alpha":
            c.set_zone_alpha_label(0, 75)
        elif change == "history":
            c._undo_stack.append(([], {}))
        elif change == "sizing":
            painter._paste_sizing_combo.setCurrentIndex(1)
        elif change == "mode":
            painter._paste_mode_combo.setCurrentIndex(1)
        elif change == "mode_reverted":
            painter._paste_mode_combo.setCurrentIndex(1)
            painter._paste_mode_combo.setCurrentIndex(0)
        elif change == "clipboard":
            painter._mask_clipboard = source.copy()
        elif change == "source_contents":
            source[0, 0] = 0
        else:
            painter._on_paste_mask(0)
            assert not c._undo_stack
            dialog.reject()
            return
        dialog.accept()
    _dialog_action(mutate)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning, \
            patch.object(c, "_commit_prepared_mask", wraps=c._commit_prepared_mask) as commit:
        painter._on_paste_mask(0)
    commit.assert_not_called()
    assert warning.call_count == (0 if change == "reentrant" else 1)
    assert not painter._paste_preview_open


@pytest.mark.parametrize("bad", [[1, 2], np.array([[np.nan]]), np.empty((0, 1))])
def test_invalid_source_no_history(painter, bad):
    painter._mask_clipboard = bad
    painter._paste_preview_check.setChecked(True)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_paste_mask(0)
    assert warning.call_count == 1 and not painter._canvas._undo_stack


@pytest.mark.parametrize("where", ["_prepare_mask", "_history_snapshot"])
def test_memory_error_no_commit(painter, where):
    c = painter._canvas
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_preview_check.setChecked(True)
    if where == "_history_snapshot":
        _dialog_action(lambda dialog: dialog.accept())
    with patch.object(c, where, side_effect=MemoryError), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_paste_mask(0)
    assert warning.call_count == 1 and not c._undo_stack and not c._masks[0].any()
    assert not painter._paste_preview_open


def test_focus_escape_and_accessibility(painter, app):
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_preview_check.setChecked(True)
    painter.setFont(QFont("Sans", 20))
    painter.show()
    app.processEvents()
    observed = {}
    def inspect(dialog):
        buttons = dialog.findChild(QDialogButtonBox)
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        observed["name"] = dialog.accessibleName()
        observed["focus"] = cancel.hasFocus()
        observed["labels"] = [label.accessibleName() for label in dialog.findChildren(QLabel)]
        observed["text"] = " ".join(label.text() for label in dialog.findChildren(QLabel))
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    QTimer.singleShot(30, lambda: inspect(QApplication.activeModalWidget()))
    painter._on_paste_mask(0)
    assert observed["name"] and observed["focus"]
    assert "Destination mask (before)" in observed["labels"]
    assert "Proposed mask (after)" in observed["labels"]
    assert "downsampled overviews" in observed["text"]
    assert "before 0, after 25 pixels; added 25, removed 0" in observed["text"]
    assert not painter._canvas._undo_stack


def test_apply_button_and_exact_coverage(painter):
    painter._canvas._masks[0][0, 0] = 1
    painter._mask_clipboard = np.ones((5, 5), dtype=np.uint8)
    painter._mask_clipboard[0, 0] = 0
    painter._paste_preview_check.setChecked(True)
    seen = []
    def apply(dialog):
        seen.extend(label.text() for label in dialog.findChildren(QLabel))
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
    _dialog_action(apply)
    painter._on_paste_mask(0)
    assert any("before 1, after 24 pixels; added 24, removed 1" in text for text in seen)
    assert len(painter._canvas._undo_stack) == 1


def test_missing_image_cannot_preview(painter):
    painter._canvas.unload_image()
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_preview_check.setChecked(True)
    with patch("src.ui.selective_alpha_tool._MaskPastePreview", side_effect=AssertionError):
        painter._on_paste_mask(0)
    assert not painter._paste_preview_open


def test_preview_thumbnail_allocation_is_bounded(app):
    source = np.ones((10000, 2), dtype=np.uint8)
    pixmap = _mask_preview_pixmap(source)
    assert pixmap.width() <= 256 and pixmap.height() <= 256


@patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
def test_saved_slot_thumbnail_save_replace_select_clear_delete_and_paste(_confirm, painter):
    first = np.array([[0, 3, 0], [1, 0, 255]], dtype=np.uint8)
    second = np.ones((4, 2), dtype=np.uint8)
    with patch.object(painter._canvas, "get_mask_as_array", return_value=first):
        painter._on_save_to_slot_current()
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 3 × 2 pixels"
    image = painter._slot_thumbnail.pixmap().toImage()
    assert (image.width(), image.height()) == (3, 2)
    for y in range(2):
        for x in range(3):
            assert image.pixelColor(x, y).red() == (255 if first[y, x] else 0)
    painter._on_slot_add()
    assert not painter._slot_dimensions_lbl.text()
    assert painter._slot_thumbnail.pixmap().isNull()
    with patch.object(painter._canvas, "get_mask_as_array", return_value=second):
        painter._on_save_to_slot_current()
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 2 × 4 pixels"
    painter._slot_combo.setCurrentIndex(0)
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 3 × 2 pixels"
    expected = painter._canvas._prepare_mask(first, sizing="stretch")
    painter._on_paste_from_slot_current()
    np.testing.assert_array_equal(painter._canvas._masks[0], expected)
    with patch.object(painter._canvas, "get_mask_as_array", return_value=second):
        painter._on_save_to_slot_current()
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 2 × 4 pixels"
    painter._on_clear_slot_current()
    assert not painter._slot_dimensions_lbl.text()
    assert painter._slot_thumbnail.pixmap().isNull()
    painter._slot_combo.setCurrentIndex(1)
    painter._on_slot_del()
    assert not painter._slot_dimensions_lbl.text()
    assert painter._slot_thumbnail.pixmap().isNull()


@pytest.mark.parametrize("bad", [
    [1, 2], np.empty((0, 3)), np.ones((2, 2, 2)),
    np.array([[np.nan]]), np.array([[-1]]), np.array([[256]]),
    np.array([["x"]]),
])
def test_invalid_saved_slot_has_no_stale_thumbnail(painter, bad):
    painter._mask_slots[0] = np.ones((2, 3), dtype=np.uint8)
    painter._on_slot_selected(0)
    assert painter._slot_dimensions_lbl.text()
    painter._mask_slots[0] = bad
    painter._on_slot_selected(0)
    assert not painter._slot_dimensions_lbl.text()
    assert painter._slot_thumbnail.pixmap().isNull()
    assert not painter._slot_thumbnail_note.text()
    assert "Saved mask preview unavailable" in painter._slot_info_lbl.text()
    assert painter._btn_slot_paste.isEnabled()
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_paste_from_slot_current()
    warning.assert_called_once()


@patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
def test_slot_deletion_and_nonselected_replacement_refresh_correct_slot(_confirm, painter):
    with patch.object(painter._canvas, "get_mask_as_array",
                      return_value=np.ones((3, 5), dtype=np.uint8)):
        painter._on_save_to_slot(0)
    painter._slot_combo.setCurrentIndex(1)
    with patch.object(painter._canvas, "get_mask_as_array",
                      return_value=np.ones((7, 2), dtype=np.uint8)):
        painter._on_save_to_slot_current()
    with patch.object(painter._canvas, "get_mask_as_array",
                      return_value=np.ones((4, 6), dtype=np.uint8)):
        painter._on_save_to_slot(0)
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 2 × 7 pixels"
    painter._slot_combo.setCurrentIndex(0)
    painter._on_slot_del()
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 2 × 7 pixels"


def _slot_route(painter, action):
    if action == "save":
        return painter._on_save_to_slot_current
    if action == "direct":
        return lambda: painter._on_save_to_slot(0)
    if action == "clear":
        return painter._on_clear_slot_current
    return painter._on_slot_del


@pytest.mark.parametrize("action", ["save", "direct", "clear", "delete"])
@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes])
def test_occupied_slot_confirmation(painter, action, answer):
    canvas = painter._canvas
    canvas._masks[0][0, 0] = 1
    painter._mask_slots[0] = np.full((2, 3), 9, dtype=np.uint8)
    painter._mask_slot_names[0] = "Example"
    painter._mask_slot_info[0] = "Old"
    painter._update_slot_combo_item(0)
    painter._on_slot_selected(0)
    old = painter._mask_slots[0]
    thumbnail = painter._slot_thumbnail.pixmap().toImage()
    status = painter._slot_info_lbl.text()
    label = painter._slot_combo.itemText(0)
    image = canvas.get_source_image()
    masks = [m.copy() for m in canvas._masks]
    history = (tuple(canvas._undo_stack), tuple(canvas._redo_stack))
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=answer) as confirm:
        _slot_route(painter, action)()
    confirm.assert_called_once()
    args = confirm.call_args.args
    expected_action = {"save": "Replace", "direct": "Replace", "clear": "Clear", "delete": "Delete"}[action]
    assert expected_action in args[1] and "Example" in args[2] and "Slot 1" in args[2]
    assert "session slot data will be lost" in args[2]
    assert "image, canvas, or undo history" in args[2]
    assert args[4] == QMessageBox.StandardButton.Cancel
    if answer == QMessageBox.StandardButton.Cancel:
        assert painter._mask_slots[0] is old
        assert painter._mask_slot_names[0] == "Example"
        assert painter._slot_info_lbl.text() == status
        assert painter._slot_combo.itemText(0) == label
        assert painter._slot_thumbnail.pixmap().toImage() == thumbnail
    elif action in ("save", "direct"):
        np.testing.assert_array_equal(painter._mask_slots[0], masks[0])
        assert painter._mask_slot_names[0] == "Example"
    elif action == "clear":
        assert painter._mask_slots[0] is None
        assert painter._mask_slot_names[0] == "Example"
    else:
        assert len(painter._mask_slots) == len(painter._mask_slot_names)
        assert old is not painter._mask_slots[0]
        assert "Example" not in painter._mask_slot_names
    assert canvas.get_source_image() is image
    for current, before in zip(canvas._masks, masks):
        np.testing.assert_array_equal(current, before)
    assert (tuple(canvas._undo_stack), tuple(canvas._redo_stack)) == history


def test_slot_confirmation_escape_and_default(painter, app):
    painter._mask_slots[0] = np.ones((2, 2), dtype=np.uint8)
    observed = {}
    def inspect(dialog):
        observed["default"] = dialog.standardButton(dialog.defaultButton())
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    _dialog_action(inspect)
    painter._on_clear_slot_current()
    assert observed == {"default": QMessageBox.StandardButton.Cancel}
    assert painter._mask_slots[0] is not None


@pytest.mark.parametrize("action", ["save", "clear", "delete"])
def test_real_dialog_selection_change_expires(painter, action):
    painter._canvas._masks[0][0, 0] = 1
    old = np.ones((2, 2), dtype=np.uint8)
    painter._mask_slots[0] = old
    def change(dialog):
        painter._slot_combo.setCurrentIndex(1)
        dialog.button(QMessageBox.StandardButton.Yes).click()
    _dialog_action(change)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        _slot_route(painter, action)()
    warning.assert_called_once()
    assert painter._mask_slots[0] is old
    assert painter._slot_combo.currentIndex() == 1


@pytest.mark.parametrize("action", ["save", "direct", "clear", "delete"])
@pytest.mark.parametrize("change", ["selection", "selection_reverted", "target", "target_contents",
                                    "name", "insert", "canvas_mask", "canvas_signal", "zone", "image"])
def test_slot_confirmation_stale_does_not_mutate(painter, action, change):
    canvas = painter._canvas
    canvas._masks[0][0, 0] = 1
    old = np.ones((2, 2), dtype=np.uint8)
    painter._mask_slots[0] = old
    def change_during_dialog(*args):
        if change == "selection":
            painter._slot_combo.setCurrentIndex(1)
        elif change == "selection_reverted":
            painter._slot_combo.setCurrentIndex(1)
            painter._slot_combo.setCurrentIndex(0)
        elif change == "target":
            painter._mask_slots[0] = old.copy()
        elif change == "target_contents":
            old[0, 0] = 0
        elif change == "name":
            painter._mask_slot_names[0] = "Changed"
        elif change == "insert":
            painter._on_slot_add()
        elif change == "canvas_mask":
            canvas._masks[0][1, 1] = 1
            if action in ("clear", "delete"):
                canvas.mask_changed.emit(0)
        elif change == "canvas_signal":
            canvas.mask_changed.emit(0)
        elif change == "zone":
            canvas.set_active_zone(1)
        else:
            canvas.unload_image()
        return QMessageBox.StandardButton.Yes
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=change_during_dialog), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning, \
            patch.object(painter, "_update_slot_combo_item", wraps=painter._update_slot_combo_item) as update:
        _slot_route(painter, action)()
    update.assert_not_called()
    warning.assert_called_once()
    assert "try again" in warning.call_args.args[2]
    assert len(painter._mask_slots) == painter._slot_combo.count()
    assert painter._mask_slots[0] is not None
    assert painter._mask_slots[0] is old or change == "target"


def test_empty_and_invalid_slot_actions_do_not_confirm(painter):
    canvas = painter._canvas
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError), \
            patch("src.ui.selective_alpha_tool.QMessageBox.information") as info, \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_save_to_slot(-1)
        painter._on_save_to_slot(len(painter._mask_slots))
        painter._on_clear_slot_current()
        painter._on_slot_del()
        canvas._masks[0][0, 0] = 1
        painter._on_save_to_slot_current()
        painter._on_save_to_slot(-1)
        with patch.object(canvas, "get_mask_as_array", return_value=None):
            painter._on_save_to_slot_current()
        with patch.object(canvas, "get_mask_as_array", return_value=np.array([[np.nan]])):
            painter._on_save_to_slot_current()
        assert info.call_count == warning.call_count == 1


@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel])
def test_nonselected_direct_save_and_button_route(painter, answer):
    canvas = painter._canvas
    canvas._masks[0][0, 0] = 1
    old = np.full((2, 2), 7, dtype=np.uint8)
    painter._mask_slots[0] = old
    painter._on_slot_selected(0)
    painter._slot_combo.setCurrentIndex(1)
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", return_value=answer) as confirm, \
            patch.object(painter, "_update_slot_combo_item", wraps=painter._update_slot_combo_item) as update:
        painter._on_save_to_slot(0)
    confirm.assert_called_once()
    assert update.call_count == (1 if answer == QMessageBox.StandardButton.Yes else 0)
    assert (painter._mask_slots[0] is old) == (answer == QMessageBox.StandardButton.Cancel)
    assert painter._slot_combo.currentIndex() == 1
    assert not painter._slot_dimensions_lbl.text()
    # The button uses the same save path, without prompting for an empty slot.
    with patch("src.ui.selective_alpha_tool.QMessageBox.question", side_effect=AssertionError):
        painter._btn_slot_save.click()
    assert painter._mask_slots[1] is not None


@pytest.mark.parametrize("action", ["clear", "delete"])
def test_clear_delete_do_not_hash_canvas_masks(painter, action):
    painter._mask_slots[0] = np.ones((2, 2), dtype=np.uint8)
    with patch("src.ui.selective_alpha_tool.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes), \
            patch("src.ui.selective_alpha_tool._mask_digest", wraps=_mask_digest) as digest:
        _slot_route(painter, action)()
    assert digest.call_count == 2
    assert all(call.args[0].shape == (2, 2) for call in digest.call_args_list)


@pytest.mark.parametrize("action", ["clear", "delete"])
def test_occupied_slot_without_image_can_be_changed(painter, action):
    painter._mask_slots[0] = np.ones((2, 2), dtype=np.uint8)
    painter._canvas.unload_image()
    count = len(painter._mask_slots)
    with patch("src.ui.selective_alpha_tool.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes) as confirm:
        _slot_route(painter, action)()
    confirm.assert_called_once()
    assert painter._mask_slots[0] is None
    assert len(painter._mask_slots) == count - (action == "delete")


def test_thumbnail_allocation_failure_clears_previous_preview(painter):
    painter._mask_slots[0] = np.ones((2, 3), dtype=np.uint8)
    painter._on_slot_selected(0)
    with patch("src.ui.selective_alpha_tool._mask_preview_pixmap", side_effect=MemoryError):
        painter._on_slot_selected(0)
    assert not painter._slot_dimensions_lbl.text()
    assert painter._slot_thumbnail.pixmap().isNull()
    assert not painter._slot_thumbnail_note.text()
    assert "Saved mask preview unavailable" in painter._slot_info_lbl.text()
    assert "unreadable" not in painter._slot_info_lbl.text()


def test_saved_slot_thumbnail_is_bounded_and_explained(painter):
    source = np.zeros((10000, 500), dtype=np.uint8)
    source[0, 0] = 5
    painter._mask_slots[0] = source
    painter._on_slot_selected(0)
    assert painter._slot_dimensions_lbl.text() == "Saved mask: 500 × 10,000 pixels"
    thumbnail = painter._slot_thumbnail.pixmap()
    assert thumbnail.width() <= 128 and thumbnail.height() <= 128
    assert thumbnail.toImage().pixelColor(0, 0).red() == 255
    assert "Downsampled" in painter._slot_thumbnail_note.text()
    assert "small details" in painter._slot_thumbnail_note.text()
    description = painter._slot_thumbnail.accessibleDescription()
    assert painter._slot_thumbnail.accessibleName()
    assert "White is masked" in description and "black is unmasked" in description
    assert "not the image or zone alpha" in description
    assert "Downsampling may hide small details" in description


def test_fractional_mask_thumbnail_matches_paste_conversion(painter):
    source = np.array([[0.5, 1.5], [0.0, 255.0]])
    painter._mask_slots[0] = source
    painter._on_slot_selected(0)
    thumbnail = painter._slot_thumbnail.pixmap().toImage()
    for y in range(2):
        for x in range(2):
            assert thumbnail.pixelColor(x, y).red() == (255 if int(source[y, x]) else 0)
    painter._on_paste_from_slot_current()
    expected = painter._canvas._prepare_mask(source, sizing="stretch")
    np.testing.assert_array_equal(painter._canvas._masks[0], expected)


@pytest.mark.parametrize("font_size", [9, 20])
def test_saved_slot_thumbnail_compact_and_large_font(painter, app, font_size):
    painter._mask_slots[0] = np.ones((8, 16), dtype=np.uint8)
    painter._mask_slot_names[0] = "A very long saved single-zone slot name " * 8
    painter._update_slot_combo_item(0)
    painter._on_slot_selected(0)
    painter.setFont(QFont("Sans", font_size))
    painter.resize(760, 700)
    painter.show()
    painter._inspector_tabs.setCurrentIndex(2)
    painter._single_slots_toggle.setChecked(True)
    app.processEvents()
    for widget in (painter._slot_combo, painter._slot_dimensions_lbl, painter._slot_thumbnail,
                   painter._slot_thumbnail_note):
        assert widget.isVisible()
        assert widget.parentWidget().rect().contains(widget.geometry())
    assert "Downsampled" not in painter._slot_thumbnail_note.text()


@pytest.mark.parametrize("route", ["clipboard", "clipboard_button", "slot", "slot_button",
                                   "shared", "shared_context"])
@pytest.mark.parametrize("sizing", ["stretch", "fit", "fill", "center"])
def test_add_coverage_routes_sizing_and_undo(painter, route, sizing):
    c = painter._canvas
    c._masks[0][1, 1] = 9
    c._masks[0][4, 4] = 7
    c._masks[1][2, 2] = 11
    c.set_zone_alpha_label(0, 73)
    before = c._masks[0].copy()
    other = c._masks[1].copy()
    image = np.array(c.get_source_image())
    source = np.array([[0, 3, 5], [2, 0, 8]], dtype=np.uint8)
    original = source.copy()
    painter._paste_mode_combo.setCurrentIndex(painter._paste_mode_combo.findData("add"))
    painter._paste_sizing_combo.setCurrentIndex(painter._paste_sizing_combo.findData(sizing))
    expected = c._prepare_mask(source, sizing=sizing)
    expected[before != 0] = before[before != 0]
    if route.startswith("clipboard"):
        painter._mask_clipboard = source
        painter._sync_paste_actions()
        if route == "clipboard":
            c.paste_requested.emit(0)
        else:
            painter._ze_paste_btn.click()
    elif route.startswith("slot"):
        painter._mask_slots[0] = source
        painter._sync_paste_actions()
        if route == "slot":
            painter._on_paste_from_slot(0)
        else:
            painter._btn_slot_paste.click()
    else:
        painter._shared_zones = [(18, source)]
        if route == "shared":
            painter._on_paste_zone_from_alpha()
        else:
            c.paste_from_alpha_requested.emit()
    np.testing.assert_array_equal(c._masks[0], expected)
    np.testing.assert_array_equal(c._masks[1], other)
    np.testing.assert_array_equal(source, original)
    np.testing.assert_array_equal(np.array(c.get_source_image()), image)
    assert c._zone_alphas[0] == 73 and len(c._undo_stack) == 1
    c.undo_mask()
    np.testing.assert_array_equal(c._masks[0], before)
    c.redo_mask()
    np.testing.assert_array_equal(c._masks[0], expected)
    assert c._zone_alphas[0] == 73


def test_add_preview_shows_union_and_apply_cancel(painter):
    c = painter._canvas
    c._masks[0][0, 0] = 7
    c._masks[0][0, 1] = 9
    source = np.zeros((5, 5), dtype=np.uint8)
    source[0, :3] = [20, 0, 3]
    painter._mask_clipboard = source
    painter._paste_mode_combo.setCurrentIndex(1)
    painter._paste_preview_check.setChecked(True)
    seen = []
    def inspect(dialog):
        seen.extend(label.text() for label in dialog.findChildren(QLabel))
        dialog.reject()
    _dialog_action(inspect)
    painter._on_paste_mask(0)
    assert any("Apply adds coverage" in text for text in seen)
    assert any("before 2, after 3 pixels; added 1, removed 0" in text for text in seen)
    assert not c._undo_stack
    np.testing.assert_array_equal(c._masks[0][0, :3], [7, 9, 0])
    _dialog_action(lambda dialog: dialog.findChild(QDialogButtonBox).button(
        QDialogButtonBox.StandardButton.Apply).click())
    painter._on_paste_mask(0)
    np.testing.assert_array_equal(c._masks[0][0, :3], [7, 9, 3])
    assert len(c._undo_stack) == 1


@pytest.mark.parametrize("where", ["_prepare_mask", "_add_destination_coverage",
                                   "_history_snapshot", "_commit_prepared_mask"])
@pytest.mark.parametrize("error", [MemoryError, OverflowError])
def test_add_allocation_error_does_not_change_state(painter, where, error):
    c = painter._canvas
    c._masks[0][0, 0] = 4
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_mode_combo.setCurrentIndex(1)
    target = painter if where == "_add_destination_coverage" else c
    with patch.object(target, where, side_effect=error), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_paste_mask(0)
    assert warning.call_count == 1 and not c._undo_stack
    assert c._masks[0][0, 0] == 4 and np.count_nonzero(c._masks[0]) == 1


@pytest.mark.parametrize("preview", [False, True])
def test_add_error_after_commit_is_not_disguised(painter, preview):
    c = painter._canvas
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_mode_combo.setCurrentIndex(1)
    painter._paste_preview_check.setChecked(preview)
    if preview:
        _dialog_action(lambda dialog: dialog.accept())
    commit = c._commit_prepared_mask
    def commit_then_fail(*args):
        commit(*args)
        raise MemoryError("after commit")
    with patch.object(c, "_commit_prepared_mask", side_effect=commit_then_fail), \
            patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning, \
            pytest.raises(MemoryError):
        painter._on_paste_mask(0)
    warning.assert_not_called()
    assert len(c._undo_stack) == 1 and c._masks[0].any()


@pytest.mark.parametrize("preview", [False, True])
def test_invalid_mode_rejected(painter, preview):
    painter._mask_clipboard = np.ones((2, 2), dtype=np.uint8)
    painter._paste_preview_check.setChecked(preview)
    painter._paste_mode_combo.addItem("Invalid", "invalid")
    painter._paste_mode_combo.setCurrentIndex(2)
    with patch("src.ui.selective_alpha_tool.QMessageBox.warning") as warning:
        painter._on_paste_mask(0)
    assert warning.call_count == 1 and not painter._canvas._undo_stack
    assert not painter._canvas._masks[0].any()


def test_mode_default_session_only_and_layouts_ignore_it(painter, app):
    combo = painter._paste_mode_combo
    assert combo.currentData() == "replace"
    assert combo.accessibleName() and combo.accessibleDescription()
    with patch.object(painter, "_save_settings") as save:
        combo.setCurrentIndex(1)
        save.assert_not_called()
    fresh = SelectiveAlphaTool()
    try:
        assert fresh._paste_mode_combo.currentData() == "replace"
    finally:
        fresh.close()
    c = painter._canvas
    c._masks[0][0, 0] = 9
    source = np.zeros((5, 5), dtype=np.uint8)
    source[1, 1] = 3
    painter._az_slots[0] = [source]
    painter._az_slot_alphas[0] = {0: 42}
    c.paste_all_requested.emit()
    np.testing.assert_array_equal(c._masks[0], source)
    assert c._zone_alphas[0] == 42
    c._masks[0][0, 0] = 9
    painter._shared_zones = [(33, source)]
    c.paste_all_from_alpha_requested.emit()
    np.testing.assert_array_equal(c._masks[0], source)
    assert c._zone_alphas[0] == 33


@pytest.mark.parametrize("font_size", [9, 20])
def test_mode_control_works_with_compact_and_large_fonts(painter, app, font_size):
    painter.setFont(QFont("Sans", font_size))
    painter.resize(760, 700)
    painter.show()
    painter._inspector_tabs.setCurrentIndex(1)
    app.processEvents()
    combo = painter._paste_mode_combo
    assert combo.width() > 0 and combo.height() >= combo.minimumSizeHint().height()
    assert combo.parentWidget().rect().contains(combo.geometry())
    combo.setCurrentIndex(1)
    assert combo.currentText() == "Add coverage"
