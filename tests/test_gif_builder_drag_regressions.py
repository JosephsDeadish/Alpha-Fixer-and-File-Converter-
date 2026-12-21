"""GIF Builder's Qt model drag data must stay serializable and preserve frame identity."""
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QModelIndex, QPoint, QSize, Qt, QTimer
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QListWidgetItem

from src.ui.gif_builder import GifBuilderDialog, _ENTRY_ROLE, _FrameEntry, _FrameListWidget
from tests.gif_export_helpers import wait_for_gif_export


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def make_entries(count=4):
    return [
        _FrameEntry(
            f"frame-{index}.png", index,
            Image.new("RGBA", (12, 8), (index * 40, 20, 10, 255)),
        )
        for index in range(count)
    ]


@pytest.fixture
def frame_list(app):
    widget = _FrameListWidget()
    entries = make_entries()
    for entry in entries:
        item = QListWidgetItem(entry.source_path)
        item.setIcon(QIcon(entry.thumbnail(12, 8)))
        widget.set_entry(item, entry)
        widget.addItem(item)
    yield widget, entries
    for entry in entries:
        entry.close()
    sip.delete(widget)


@pytest.mark.parametrize("selected_rows", [(1,), (1, 2), (0, 2)])
def test_model_mime_data_serializes_single_and_multiple_frame_selections(
        frame_list, selected_rows):
    widget, entries = frame_list
    assert widget.showDropIndicator()
    assert not widget.dragDropOverwriteMode()
    widget.clearSelection()
    for row in selected_rows:
        widget.item(row).setSelected(True)

    indexes = widget.selectedIndexes()
    assert [index.row() for index in indexes] == list(selected_rows)
    mime_data = widget.model().mimeData(indexes)

    assert mime_data.hasFormat("application/x-qabstractitemmodeldatalist")
    assert mime_data.data("application/x-qabstractitemmodeldatalist").size() > 0
    assert all(
        isinstance(widget.item(row).data(_ENTRY_ROLE), int)
        and widget.entry_for_item(widget.item(row)) is entries[row]
        for row in selected_rows
    )


def test_frame_grid_uses_uniform_cells_for_long_labels_and_font_changes(frame_list, app):
    widget, entries = frame_list
    widget.item(0).setText(
        "a-very-long-frame-name-without-spaces-that-could-expand-grid-cells.png"
    )
    widget.item(0).setToolTip("/full/path/to/the/original/long-frame-name.png")
    widget.resize(360, 420)
    widget.show()
    app.processEvents()

    original_cell_size = widget.gridSize()
    rects = [widget.visualItemRect(widget.item(row)) for row in range(widget.count())]
    assert all(rect.size() == rects[0].size() for rect in rects)

    font = QFont(widget.font())
    font.setPointSize(font.pointSize() + 8)
    widget.setFont(font)
    app.processEvents()

    updated_cell_size = widget.gridSize()
    rects = [widget.visualItemRect(widget.item(row)) for row in range(widget.count())]
    assert updated_cell_size.width() == original_cell_size.width()
    assert updated_cell_size.height() > original_cell_size.height()
    assert all(rect.size() == rects[0].size() for rect in rects)
    assert widget.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), widget.count())
    assert [
        widget.entry_for_item(widget.item(row))
        for row in range(widget.count())
    ] == [*entries[1:], entries[0]]


@pytest.fixture
def builder(app):
    dialog = GifBuilderDialog()
    dialog._project.timer.stop()
    entries = make_entries()
    dialog._frames = list(entries)
    for entry in entries:
        item = QListWidgetItem(entry.source_path)
        item.setIcon(QIcon(entry.thumbnail(12, 8)))
        dialog._frame_list.set_entry(item, entry)
        dialog._frame_list.addItem(item)
    dialog._frame_list.setCurrentRow(0)
    dialog._update_count()
    yield dialog, entries
    dialog._project._closing_approved = True
    dialog._project._release_session()
    dialog._release_frames()
    dialog.close()
    sip.delete(dialog)
    app.processEvents()


def test_real_internal_drag_keeps_multi_frame_order_playback_and_export_synchronized(
        builder, app, tmp_path):
    if app.platformName() != "xcb":
        pytest.skip("native QTest drag requires the XCB platform")

    dialog, entries = builder
    frame_list = dialog._frame_list
    model = frame_list.model()
    dialog.resize(1000, 800)
    frame_list.setIconSize(QSize(50, 50))
    dialog.show()
    app.processEvents()
    frame_list.clearSelection()
    frame_list.item(1).setSelected(True)
    frame_list.item(2).setSelected(True)
    source_position = frame_list.visualItemRect(frame_list.item(1)).center()
    last_item = frame_list.visualItemRect(frame_list.item(3))
    # The gap immediately before the final item is an accepted list drop zone.
    drop_position = QPoint(last_item.left() - 2, last_item.center().y())
    moved_rows = []
    inserted_rows = []
    removed_rows = []
    model.rowsMoved.connect(
        lambda source, first, last, destination, row:
            moved_rows.append((first, last, row))
    )
    model.rowsInserted.connect(
        lambda parent, first, last: inserted_rows.append((first, last))
    )
    model.rowsRemoved.connect(
        lambda parent, first, last: removed_rows.append((first, last))
    )

    QTest.mousePress(
        frame_list.viewport(), Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier, source_position,
    )
    app.processEvents()
    # QDrag.exec() runs a nested event loop, so schedule the release/motion
    # while that native drag is active.
    QTimer.singleShot(
        500, lambda: QTest.mouseMove(frame_list.viewport(), drop_position, 50)
    )
    QTimer.singleShot(
        900, lambda: QTest.mouseRelease(
            frame_list.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, drop_position,
        )
    )
    QTest.mouseMove(frame_list.viewport(), drop_position, 100)
    app.processEvents()

    expected = [entries[0], entries[3], entries[1], entries[2]]
    assert moved_rows
    assert not inserted_rows
    assert not removed_rows
    assert [
        frame_list.entry_for_item(frame_list.item(row))
        for row in range(frame_list.count())
    ] == expected

    for entry, delay in zip(entries, (80, 120, 160, 200)):
        entry.delay_ms = delay
    frame_list.setCurrentRow(1)
    selected = expected[1]
    assert frame_list.entry_for_item(frame_list.currentItem()) is selected
    dialog._btn_play.setChecked(True)
    assert dialog._preview_timer.isActive()
    assert dialog._preview_timer.interval() == selected.delay_ms
    dialog._advance_preview()
    assert dialog._preview_idx == 2
    assert dialog._frames[dialog._preview_idx] is expected[2]
    assert dialog._preview_timer.interval() == expected[2].delay_ms

    output = tmp_path / "native-reorder.gif"
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "")), \
            patch("src.ui.gif_builder.QMessageBox.information"):
        dialog._export()
        wait_for_gif_export(dialog)
    assert not dialog._preview_timer.isActive()
    with Image.open(output) as image:
        actual_colors, actual_delays = [], []
        for index in range(image.n_frames):
            image.seek(index)
            actual_colors.append(image.convert("RGBA").getpixel((0, 0)))
            actual_delays.append(image.info["duration"])
    assert actual_colors == [entry._pil.getpixel((0, 0)) for entry in expected]
    assert actual_delays == [80, 200, 120, 160]
    assert dialog._frames == expected
    undo_count = len(dialog._undo_stack)
    assert undo_count == len(moved_rows)
    assert all(edit.label == "Reorder frames" for edit in dialog._undo_stack)

    for _ in range(undo_count):
        dialog._undo()
    assert dialog._frames == entries
    assert [
        frame_list.entry_for_item(frame_list.item(row))
        for row in range(frame_list.count())
    ] == entries

    for _ in range(undo_count):
        dialog._redo()
    assert dialog._frames == expected
    assert [
        frame_list.entry_for_item(frame_list.item(row))
        for row in range(frame_list.count())
    ] == expected
    assert frame_list.currentItem() is not None
    assert frame_list.entry_for_item(frame_list.currentItem()) in expected
