from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel

from src.ui.selective_alpha_tool import SelectiveAlphaTool, _mask_preview_pixmap


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def painter(app):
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
def test_apply_prepared_once_and_undo(painter, path, sizing):
    c = painter._canvas
    c._masks[0][0, 0] = 1
    c._masks[1][1, 1] = 1
    c.set_zone_alpha_label(0, 73)
    before = c._masks[0].copy()
    source = np.array([[1, 0, 1], [0, 1, 0]], dtype=np.uint8)
    source_before = source.copy()
    route = _source_and_route(painter, path, source)
    painter._paste_preview_check.setChecked(True)
    painter._paste_sizing_combo.setCurrentIndex(painter._paste_sizing_combo.findData(sizing))
    expected = c._prepare_mask(source, sizing=sizing)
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
                                    "alpha", "history", "sizing", "clipboard",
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
