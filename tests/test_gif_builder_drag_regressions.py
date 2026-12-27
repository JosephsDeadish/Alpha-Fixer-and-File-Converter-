"""GIF Builder's Qt model drag data must stay serializable and preserve frame identity."""
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QMimeData, QModelIndex, QPoint, QPointF, QSize, Qt, QTimer
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QFont, QIcon, QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QListWidgetItem

from src.ui.gif_builder import GifBuilderDialog, _ENTRY_ROLE, _FrameEntry, _FrameListWidget
from src.ui.theme_engine import DEFAULT_THEME, build_stylesheet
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
    previous_style = app.styleSheet()
    app.setStyleSheet("")
    try:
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
    finally:
        app.setStyleSheet(previous_style)
        app.processEvents()


def test_frame_grid_reflows_when_application_font_stylesheet_changes(frame_list, app):
    widget, _entries = frame_list
    previous_style = app.styleSheet()
    try:
        widget.resize(360, 420)
        widget.show()
        app.setStyleSheet(
            build_stylesheet(DEFAULT_THEME) + "\nQWidget { font-size: 13px; }"
        )
        app.processEvents()
        original_cell_size = widget.gridSize()

        app.setStyleSheet(
            build_stylesheet(DEFAULT_THEME) + "\nQWidget { font-size: 32px; }"
        )
        app.processEvents()
        updated_cell_size = widget.gridSize()
        assert updated_cell_size.width() == original_cell_size.width()
        assert updated_cell_size.height() > original_cell_size.height()
    finally:
        app.setStyleSheet(previous_style)
        app.processEvents()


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


def send_internal_drag(widget, position, drop=True):
    """Deliver real Qt drag events; source is supplied by the native drag in production."""
    mime = QMimeData()

    class Enter(QDragEnterEvent):
        def source(self):
            return widget

    class Move(QDragMoveEvent):
        def source(self):
            return widget

    class Drop(QDropEvent):
        def source(self):
            return widget

    args = (Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
    enter = Enter(position, *args)
    widget.dragEnterEvent(enter)
    assert enter.isAccepted()
    move = Move(position, *args)
    widget.dragMoveEvent(move)
    assert move.isAccepted()
    assert widget._drop_row is not None
    assert not widget._drop_marker.isNull()
    if drop:
        event = Drop(QPointF(position), *args)
        widget.dropEvent(event)
        assert event.isAccepted()
        assert widget._drop_row is None


@pytest.mark.parametrize(
    "selected,target,after,expected",
    [
        ((2,), 0, False, (2, 0, 1, 3)),
        ((0,), 3, True, (1, 2, 3, 0)),
        ((0,), 2, True, (1, 2, 0, 3)),
        ((3,), 1, False, (0, 3, 1, 2)),
        ((0, 2), 3, True, (1, 3, 0, 2)),
        ((1, 2), 0, False, (1, 2, 0, 3)),
        ((1, 2), 2, True, (0, 1, 2, 3)),
    ],
)
def test_offscreen_drop_order_selection_and_undo(builder, app, selected, target, after, expected):
    dialog, entries = builder
    widget = dialog._frame_list
    dialog.resize(1000, 800)
    dialog.show()
    app.processEvents()
    widget.setCurrentItem(widget.item(selected[0]))
    widget.clearSelection()
    for row in selected:
        widget.item(row).setSelected(True)
    dialog._preview_idx = 3
    rect = widget.visualItemRect(widget.item(target))
    point = QPoint(rect.right() - 1 if after else rect.left() + 1, rect.center().y())
    send_internal_drag(widget, point)
    ordered = [entries[index] for index in expected]
    assert dialog._frames == ordered
    assert [widget.entry_for_item(widget.item(i)) for i in range(widget.count())] == ordered
    app.processEvents()
    rects = [widget.visualItemRect(widget.item(i)) for i in range(widget.count())]
    assert len({(rect.x(), rect.y()) for rect in rects}) == widget.count()
    assert {widget.entry_for_item(item) for item in widget.selectedItems()} == {
        entries[index] for index in selected
    }
    assert widget.entry_for_item(widget.currentItem()) is entries[selected[0]]
    assert dialog._frames[dialog._preview_idx] is entries[3]
    if expected != tuple(range(4)):
        assert len(dialog._undo_stack) == 1
        dialog._undo()
        assert dialog._frames == entries
        assert {widget.entry_for_item(item) for item in widget.selectedItems()} == {
            entries[index] for index in selected
        }
        dialog._redo()
        assert dialog._frames == ordered
        assert [widget.entry_for_item(widget.item(i)) for i in range(widget.count())] == ordered
    else:
        assert not dialog._undo_stack


def test_multi_selection_drag_renders_reordered_frames_through_undo_redo(builder, app):
    dialog, entries = builder
    widget = dialog._frame_list
    dialog.resize(1000, 800)
    dialog.show()
    app.processEvents()
    widget.setCurrentRow(0)
    widget.item(2).setSelected(True)
    rect = widget.visualItemRect(widget.item(3))
    send_internal_drag(widget, QPoint(rect.right() - 1, rect.center().y()))

    def assert_rendered_order(order):
        assert dialog._frames == [entries[index] for index in order]
        for row, index in enumerate(order):
            dialog._scrubber.setValue(row)
            image = dialog._preview_lbl.grab().toImage()
            assert image.pixelColor(image.width() // 2, image.height() // 2).getRgb() == (
                index * 40, 20, 10, 255,
            )

    assert_rendered_order((1, 3, 0, 2))
    dialog._undo()
    assert_rendered_order((0, 1, 2, 3))
    dialog._redo()
    assert_rendered_order((1, 3, 0, 2))


def test_offscreen_scrolled_grid_and_edge_autoscroll(frame_list, app):
    widget, entries = frame_list
    extra = make_entries(30)
    entries.extend(extra)
    for entry in extra:
        item = QListWidgetItem(entry.source_path)
        widget.set_entry(item, entry)
        widget.addItem(item)
    widget.resize(330, 300)
    widget.show()
    app.processEvents()
    widget.setCurrentRow(0)
    bar = widget.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    app.processEvents()
    target = next(i for i in range(1, widget.count())
                  if widget.viewport().rect().contains(
                      widget.visualItemRect(widget.item(i)).center()))
    rect = widget.visualItemRect(widget.item(target))
    send_internal_drag(widget, QPoint(rect.left() + 1, rect.center().y()))
    expected = entries[1:target] + [entries[0]] + entries[target:]
    assert [widget.entry_for_item(widget.item(i)) for i in range(widget.count())] == expected

    bar.setValue(bar.maximum() // 2)
    app.processEvents()
    send_internal_drag(widget, QPoint(10, widget.viewport().height() - 2), drop=False)
    before = bar.value()
    QTest.qWait(120)
    assert bar.value() > before
    assert widget._drop_row is not None
    widget.resize(480, 300)
    app.processEvents()
    rect = widget.visualItemRect(widget.item(target))
    point = rect.center()
    point.setX(rect.left() + 1)
    send_internal_drag(widget, point)
    expected = [entry for entry in expected if entry is not entries[0]]
    expected.insert(expected.index(entries[target]), entries[0])
    assert [widget.entry_for_item(widget.item(i)) for i in range(widget.count())] == expected
    widget._clear_drop_indicator()


def test_offscreen_grid_starts_drag_from_mouse_motion(frame_list, app):
    widget, _ = frame_list
    widget.resize(330, 300)
    widget.show()
    app.processEvents()
    start = widget.visualItemRect(widget.item(0)).center()
    end = start + QPoint(QApplication.startDragDistance() + 10, 0)
    with patch.object(widget, "startDrag", return_value=None) as start_drag:
        QTest.mousePress(widget.viewport(), Qt.MouseButton.LeftButton, pos=start)
        event = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(end), QPointF(widget.viewport().mapToGlobal(end)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget.viewport(), event)
        QTest.mouseRelease(widget.viewport(), Qt.MouseButton.LeftButton, pos=end)
    start_drag.assert_called_once()


def test_offscreen_drop_updates_playback_and_export(builder, app, tmp_path):
    dialog, entries = builder
    widget = dialog._frame_list
    for entry, delay in zip(entries, (80, 120, 160, 200)):
        entry.delay_ms = delay
    dialog.resize(1000, 800)
    dialog.show()
    app.processEvents()
    widget.setCurrentRow(0)
    rect = widget.visualItemRect(widget.item(3))
    send_internal_drag(widget, QPoint(rect.right() - 1, rect.center().y()))
    expected = entries[1:] + entries[:1]
    assert dialog._frames == expected
    dialog._btn_play.setChecked(True)
    assert dialog._preview_timer.interval() == 80
    dialog._advance_preview()
    assert dialog._frames[dialog._preview_idx] is entries[1]
    assert dialog._preview_timer.interval() == 120
    output = tmp_path / "reordered.gif"
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName",
               return_value=(str(output), "")), \
            patch("src.ui.gif_builder.QMessageBox.information"):
        dialog._export()
        wait_for_gif_export(dialog)
    with Image.open(output) as image:
        colors, delays = [], []
        for index in range(image.n_frames):
            image.seek(index)
            colors.append(image.convert("RGBA").getpixel((0, 0)))
            delays.append(image.info["duration"])
    assert colors == [entry._pil.getpixel((0, 0)) for entry in expected]
    assert delays == [120, 160, 200, 80]


def test_real_internal_drag_keeps_multi_frame_order_playback_and_export_synchronized(
        builder, app, tmp_path):
    if app.platformName() not in {"xcb", "windows"}:
        pytest.skip("native QTest drag requires XCB or the Windows Qt platform")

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
    drop_position = QPoint(last_item.right() - 2, last_item.center().y())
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
    assert undo_count == 1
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
