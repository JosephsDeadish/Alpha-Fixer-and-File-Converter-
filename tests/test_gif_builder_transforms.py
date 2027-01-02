from io import BytesIO
from threading import Event
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.ui.gif_builder import (
    GifBuilderDialog, _FrameEntry, _FrameState, _load_pillow_rgba,
    _SpriteExportSettings, _SpriteExportWorker,
    _SpriteSliceWorker,
)


@pytest.fixture
def builder():
    app = QApplication.instance() or QApplication([])
    widget = GifBuilderDialog()
    frames = tuple(
        _FrameEntry("source.png", index, Image.new("RGBA", (4, 4), color),
                    delay_ms=delay, source_delay_ms=delay)
        for index, (color, delay) in enumerate((
            ((255, 0, 0, 128), 80), ((0, 255, 0, 255), 140),
            ((0, 0, 255, 255), 230), ((255, 255, 0, 255), 300),
        ))
    )
    labels = tuple((str(index), str(index)) for index in range(len(frames)))
    widget._restore_frame_state(_FrameState(
        frames, tuple(frame.delay_ms for frame in frames), labels,
        (frames[1], frames[3]), frames[1], frames[2],
    ))
    with patch.object(widget._project, "allow_close", return_value=True):
        yield widget
        widget.close()
        sip.delete(widget)
    assert app is not None


def test_duplicate_undo_redo_and_independent_ownership(builder):
    original = tuple(builder._frames)
    builder._duplicate_selected()
    a, b = builder._frames[2], builder._frames[5]
    assert builder._frames == [original[0], original[1], a, original[2], original[3], b]
    assert a._pil is not original[1]._pil
    assert a.delay_ms == a.source_delay_ms == 140
    assert [builder._frame_list.row(item) for item in builder._frame_list.selectedItems()] == [2, 5]
    assert builder._frames[builder._preview_idx] is original[2]
    builder._undo()
    assert tuple(builder._frames) == original
    builder._redo()
    assert builder._frames[2] is a
    assert a._pil.getpixel((0, 0)) == (0, 255, 0, 255)


def test_reverse_and_ping_pong_preserve_timing_and_loop_endpoints(builder):
    original = tuple(builder._frames)
    builder._reverse_frames()
    assert builder._frames == list(reversed(original))
    assert builder._frames[builder._preview_idx] is original[2]
    builder._undo()
    builder._ping_pong_frames()
    assert builder._frames[:4] == list(original)
    assert [frame.delay_ms for frame in builder._frames] == [80, 140, 230, 300, 230, 140]
    assert builder._frames[4]._pil is not original[2]._pil
    builder._undo()
    assert tuple(builder._frames) == original
    builder._redo()
    assert len(builder._frames) == 6


def test_duplication_respects_pixel_budget_without_changing_history(builder):
    before = tuple(builder._frames)
    with patch("src.ui.gif_builder.MAX_TOTAL_PIXELS", 64), \
            patch("src.ui.gif_builder.QMessageBox.warning") as warning:
        builder._duplicate_selected()
    assert warning.called
    assert tuple(builder._frames) == before
    assert not builder._undo_stack


def test_duplicate_preserves_absent_source_timing(builder):
    builder._frames[1].source_delay_ms = None
    builder._duplicate_selected()
    assert builder._frames[2].delay_ms == 140
    assert builder._frames[2].source_delay_ms is None


def test_selected_delay_edit_is_atomic_and_undoable(builder):
    builder._pf_slider.setValue(500)
    assert [frame.delay_ms for frame in builder._frames] == [80, 500, 230, 500]
    builder._undo()
    assert [frame.delay_ms for frame in builder._frames] == [80, 140, 230, 300]
    builder._redo()
    builder._pf_check.setChecked(False)
    assert [frame.delay_ms for frame in builder._frames] == [80, None, 230, None]
    builder._undo()
    assert [frame.delay_ms for frame in builder._frames] == [80, 500, 230, 500]


def test_onion_skin_is_preview_only_and_wraps_at_loop_seam(builder):
    builder._on_scrub(0)
    baseline = builder._preview_lbl.pixmap().toImage().pixelColor(1, 1)
    builder._onion_check.setChecked(True)
    onion = builder._preview_lbl.pixmap().toImage().pixelColor(1, 1)
    assert onion != baseline
    assert builder._frames[0]._pil.getpixel((0, 0)) == (255, 0, 0, 128)
    builder._btn_play.setChecked(True)
    assert builder._preview_lbl.pixmap().toImage().pixelColor(1, 1) == baseline
    builder._btn_play.setChecked(False)
    assert builder._preview_lbl.pixmap().toImage().pixelColor(1, 1) == onion


def test_repeat_slider_describes_additional_plays(builder):
    help_text = builder._loop_slider.accessibleDescription().lower()
    assert "0 repeats forever" in help_text
    assert "additional times after the first play" in help_text
    assert "once" in help_text and "without repeats" in help_text
    builder._loop_slider.setValue(-1)
    assert builder._loop_val_lbl.text() == "Once"
    builder._loop_slider.setValue(0)
    assert builder._loop_val_lbl.text() == "∞"
    builder._loop_slider.setValue(1)
    assert builder._loop_val_lbl.text() == "1"


@pytest.mark.parametrize(("format_name", "extension", "expected"), [
    ("GIF", ".gif", "GIF"), ("WebP", ".webp", "WEBP"), ("APNG", ".png", "APNG"),
])
@pytest.mark.parametrize("loop", [-1, 0, 1])
def test_export_uses_selected_format_and_preserves_frame_delays(builder, format_name, extension, expected, loop):
    builder._format_combo.setCurrentText(format_name)
    builder._loop_slider.setValue(loop)
    with patch("src.ui.gif_builder.QFileDialog.getSaveFileName", return_value=("animation", "")), \
            patch("src.ui._ui_utils.confirm_normalized_save_path", return_value=True), \
            patch.object(builder, "_start_export_worker") as start:
        builder._export()
    worker, sources, _ = start.call_args.args
    assert worker.settings.output == "animation" + extension
    assert worker.settings.output_format == expected
    assert worker.settings.loop == loop
    assert [delay for _, delay in sources] == [80, 140, 230, 300]
    worker.deleteLater()


def test_apng_default_image_is_not_imported_as_animation_frame():
    images = [Image.new("RGBA", (4, 4), color) for color in
              ("white", (255, 0, 0, 128), (0, 0, 255, 255))]
    buffer = BytesIO()
    try:
        images[0].save(buffer, format="PNG", save_all=True, default_image=True,
                       append_images=images[1:], duration=[80, 140], loop=0)
        buffer.seek(0)
        original_open = Image.open
        with patch("PIL.Image.open", side_effect=lambda *_args: original_open(buffer)):
            decoded = _load_pillow_rgba("animation.png", pixel_limit=64)
        try:
            assert len(decoded) == 2
            assert [int(frame.info["duration"]) for frame in decoded] == [80, 140]
            assert decoded[0].getpixel((0, 0)) == (255, 0, 0, 128)
        finally:
            for frame in decoded:
                frame.close()
    finally:
        for image in images:
            image.close()
        buffer.close()


@pytest.mark.parametrize("extension", [".png", ".apng"])
def test_apng_import_preserves_timing_and_transparency(builder, extension):
    images = [Image.new("RGBA", (4, 4), color) for color in
              ("white", (255, 0, 0, 128), (0, 0, 255, 255))]
    buffer = BytesIO()
    try:
        images[0].save(buffer, format="PNG", save_all=True, default_image=True,
                       append_images=images[1:], duration=[80, 140], loop=0)
        buffer.seek(0)
        original_open = Image.open
        with patch("PIL.Image.open", side_effect=lambda *_args: original_open(buffer)):
            builder.add_media_paths(["animation" + extension])
        assert [frame.delay_ms for frame in builder._frames[-2:]] == [80, 140]
        assert builder._frames[-2]._pil.getpixel((0, 0)) == (255, 0, 0, 128)
        assert len(builder._frames) == 6
    finally:
        for image in images:
            image.close()
        buffer.close()


def test_apng_is_available_in_picker_and_exports_as_png(builder):
    with patch("src.ui.gif_builder.QFileDialog.getOpenFileNames", return_value=([], "")) as picker:
        builder._on_add_clicked()
    assert "*.apng" in picker.call_args.args[3]
    assert ".png extension" in builder._format_combo.accessibleDescription()


def test_slice_sprite_frame_is_async_undoable_and_keeps_source(builder):
    source = builder._frames[1]
    source._pil.paste((255, 0, 0, 128), (0, 0, 2, 2))
    source._pil.paste((0, 0, 255, 0), (2, 0, 4, 2))
    source._pil.paste((255, 255, 0, 255), (0, 2, 2, 4))
    with patch("src.ui.gif_builder.QInputDialog.getInt",
               side_effect=[(2, True), (2, True), (3, True)]):
        builder._slice_sprite_frame()
    for _ in range(100):
        if builder._sprite_worker is None:
            break
        QTest.qWait(10)
    assert builder._sprite_worker is None
    assert len(builder._frames) == 7
    assert builder._frames[1] is source
    assert [frame._pil.size for frame in builder._frames[4:]] == [(2, 2)] * 3
    assert [frame._pil.getpixel((0, 0)) for frame in builder._frames[4:]] == [
        (255, 0, 0, 128), (0, 0, 255, 0), (255, 255, 0, 255),
    ]
    assert all(frame.delay_ms == 140 for frame in builder._frames[4:])
    builder._undo()
    assert len(builder._frames) == 4
    builder._redo()
    assert len(builder._frames) == 7


def test_slice_invalid_grid_does_not_change_timeline(builder):
    original = tuple(builder._frames)
    with patch("src.ui.gif_builder.QInputDialog.getInt",
               side_effect=[(3, True), (2, True), (6, True)]), \
            patch("src.ui.gif_builder.QMessageBox.warning") as warning:
        builder._slice_sprite_frame()
    assert warning.called
    assert tuple(builder._frames) == original
    assert builder._sprite_worker is None


def test_cancelled_slice_never_adds_frames(builder):
    original = tuple(builder._frames)
    with patch("src.ui.gif_builder.QInputDialog.getInt",
               side_effect=[(2, True), (2, True), (4, True)]):
        builder._slice_sprite_frame()
    worker = builder._sprite_worker
    assert worker.wait(5000)
    worker.cancel()
    for _ in range(100):
        if builder._sprite_worker is None:
            break
        QTest.qWait(10)
    assert builder._sprite_worker is None
    assert tuple(builder._frames) == original
    assert not builder._undo_stack


def test_close_during_sprite_slice_cancels_and_defers_cleanup(builder):
    entered, release = Event(), Event()
    run = _SpriteSliceWorker.run

    def blocked(worker):
        entered.set()
        release.wait(5)
        run(worker)

    with patch.object(_SpriteSliceWorker, "run", blocked), \
            patch("src.ui.gif_builder.QInputDialog.getInt",
                  side_effect=[(2, True), (2, True), (4, True)]):
        builder._slice_sprite_frame()
        try:
            assert entered.wait(5)
            worker = builder._sprite_worker
            builder.close()
            assert builder._close_after_import
            assert worker._cancel.is_set()
        finally:
            release.set()
        for _ in range(100):
            QTest.qWait(10)
            if not builder._importing and not builder._frames:
                break
    assert builder._sprite_worker is None
    assert not builder._frames


def test_sprite_export_uses_timeline_order_and_validates_sizes(builder):
    with patch("src.ui.gif_builder.QInputDialog.getInt", return_value=(3, True)), \
            patch("src.ui.gif_builder.QFileDialog.getSaveFileName", return_value=("sprites", "")), \
            patch.object(builder, "_start_export_worker") as start:
        builder._export_sprite_sheet()
    worker, sources, _ = start.call_args.args
    assert worker.settings == _SpriteExportSettings("sprites.png", 3, 2)
    assert [source for source, _ in sources] == [frame._pil for frame in builder._frames]
    worker.deleteLater()


def test_sprite_export_rejects_mismatched_sizes(builder):
    builder._frames[1]._pil.close()
    builder._frames[1]._pil = Image.new("RGBA", (2, 2), "red")
    with patch("src.ui.gif_builder.QInputDialog.getInt", return_value=(2, True)), \
            patch("src.ui.gif_builder.QMessageBox.warning") as warning, \
            patch.object(builder, "_start_export_worker") as start:
        builder._export_sprite_sheet()
    assert warning.called
    assert not start.called


def test_sprite_worker_keeps_destination_on_publish_collision():
    saved = []

    class Capture(BytesIO):
        def close(self):
            saved.append(self.getvalue())
            super().close()

    originals = [Image.new("RGBA", (2, 2), color) for color in
                 ((255, 0, 0, 128), (0, 0, 255, 255))]
    worker = _SpriteExportWorker(_SpriteExportSettings("sprites.png", 3, 1))
    worker.frames = tuple((image, 0) for image in originals)
    with patch("pathlib.Path.open", return_value=Capture()), \
            patch("pathlib.Path.unlink"), \
            patch("os.link", side_effect=FileExistsError("destination exists")) as publish:
        worker.run()
    assert worker.outcome == "error"
    assert "destination exists" in worker.error
    assert publish.call_count == 1
    with Image.open(BytesIO(saved[0])) as output:
        assert output.size == (6, 2)
        assert output.getpixel((0, 0)) == (255, 0, 0, 128)
        assert output.getpixel((4, 0)) == (0, 0, 0, 0)
    for image in originals:
        with pytest.raises(ValueError):
            image.getpixel((0, 0))
