from pathlib import Path
import gc
import threading
import weakref
from unittest.mock import Mock, patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QLabel, QLineEdit

from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.core.worker import AlphaWorker, ConverterWorker
from src.ui._ui_utils import batch_completion_summary, verified_originals
from src.ui.alpha_tool import AlphaFixerTab, _FileCollectThread
from src.ui.converter_tool import ConverterTab
from src.ui.preview_pane import _ConverterPreviewLoader
from src.ui.gif_builder import GifBuilderDialog
from src.ui.video_tool import VideoToolDialog
from src.ui.theme_engine import PRESET_THEMES, HIDDEN_THEMES, build_stylesheet
from src.ui.history_tab import HistoryTab
from src.version import APP_DISPLAY_NAME


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    yield instance


@pytest.fixture(params=["alpha", "converter"])
def tool(request, app, tmp_path):
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        manager = SettingsManager()
        if request.param == "alpha":
            widget = AlphaFixerTab(PresetManager(manager), manager)
        else:
            widget = ConverterTab(manager)
        widget._last_run_files = []
        yield widget
        widget._worker = None
        widget.close()
        sip.delete(widget)
        manager.sync()
        sip.delete(manager._qs)


def test_clear_cancels_pending_folder_scan_and_ignores_late_batches(tool, app, tmp_path):
    entered = threading.Event()
    release = threading.Event()

    def blocked_walk(path):
        entered.set()
        assert release.wait(5)
        yield path, [], ["late.png"]

    tool._recursive_check.setChecked(True)
    with patch("src.ui.alpha_tool.os.walk", blocked_walk):
        tool._add_to_list([str(tmp_path)])
        thread = tool._collect_thread
        try:
            assert entered.wait(5)
            tool._btn_clear.click()
            assert tool._collect_thread is None
            assert thread in _FileCollectThread._live_threads
            thread.files_found.emit([str(tmp_path / "late.png")])
            app.processEvents()
            assert tool._file_list.count() == 0
        finally:
            release.set()
            assert thread.wait(5000)
        app.processEvents()
    assert tool._file_list.count() == 0
    assert thread not in _FileCollectThread._live_threads


def test_folder_scan_errors_are_reported_without_crashing(tool, app, tmp_path):
    tool._recursive_check.setChecked(True)
    with patch("src.ui.alpha_tool.os.walk", side_effect=PermissionError("access denied")):
        tool._add_to_list([str(tmp_path)])
        thread = tool._collect_thread
        assert thread.wait(5000)
        app.processEvents()
    assert tool._collect_thread is None
    assert "Folder scan failed: access denied" in tool._log.toPlainText()


def test_completed_folder_scan_selects_discovered_file(tool, app, tmp_path):
    source = tmp_path / "source.png"
    with Image.new("RGBA", (8, 8), "red") as image:
        image.save(source)
    tool._add_to_list([str(tmp_path)])
    thread = tool._collect_thread
    assert thread.wait(5000)
    for _ in range(10):
        app.processEvents()
    assert tool._file_list.count() == 1
    assert tool._file_list.currentItem().text() == str(source)
    assert tool._collect_thread is None


@pytest.mark.parametrize("tool", ["converter"], indirect=True)
@pytest.mark.parametrize("action", ["clear", "close"])
def test_converter_retains_running_preview_until_thread_finishes(tool, app, tmp_path, action):
    source = tmp_path / "preview.png"
    with Image.new("RGBA", (8, 8), "red") as image:
        image.save(source)
    entered = threading.Event()
    release = threading.Event()

    def blocked_open(path):
        entered.set()
        assert release.wait(5)
        return Image.open(path)

    with patch("src.core.file_converter._open_image", blocked_open):
        tool._file_list.addItem(str(source))
        tool._file_list.setCurrentRow(0)
        loader = tool._preview_loader
        reference = weakref.ref(loader)
        try:
            assert entered.wait(5)
            if action == "clear":
                tool._btn_clear.click()
            else:
                tool.close()
            assert tool._preview_loader is None
            assert loader in _ConverterPreviewLoader._live_threads
            del loader
            gc.collect()
            assert reference() is not None
        finally:
            release.set()
            running = reference()
            if running is not None:
                assert running.wait(5000)
        app.processEvents()
    assert running not in _ConverterPreviewLoader._live_threads


@pytest.mark.parametrize("tool", ["converter"], indirect=True)
def test_converter_retains_preview_after_result_before_thread_finishes(tool, app, tmp_path):
    source = tmp_path / "preview.png"
    with Image.new("RGBA", (8, 8), "red") as image:
        image.save(source)
    entered = threading.Event()
    release = threading.Event()

    def emit_then_wait(loader):
        image = QImage(8, 8, QImage.Format.Format_RGBA8888)
        image.fill(QColor("red"))
        loader.ready.emit(image, image, "source", "output")
        entered.set()
        assert release.wait(5)

    with patch.object(_ConverterPreviewLoader, "run", emit_then_wait):
        tool._file_list.addItem(str(source))
        tool._file_list.setCurrentRow(0)
        loader = tool._preview_loader
        try:
            assert entered.wait(5)
            app.processEvents()
            assert tool._preview_loader is None
            assert loader.isRunning()
            assert loader in _ConverterPreviewLoader._live_threads
        finally:
            release.set()
            assert loader.wait(5000)
        app.processEvents()
    assert loader not in _ConverterPreviewLoader._live_threads


@pytest.mark.parametrize("success,errors,total,stopped,pct,prefix,remaining", [
    (2, 1, 5, True, 60, "Stopped.", "2 not processed"),
    (0, 0, 5, True, 0, "Stopped.", "5 not processed"),
    (4, 1, 5, False, 100, "Done.", ""),
    (5, 0, 5, True, 100, "Stopped.", ""),
    (1, 0, 5, False, 20, "Stopped.", "4 not processed"),
    (999, 0, 1000, True, 99, "Stopped.", "1 not processed"),
])
def test_completion_summary(success, errors, total, stopped, pct, prefix, remaining):
    progress, text = batch_completion_summary(success, errors, total, stopped)
    assert progress == pct
    assert text.startswith(prefix)
    assert f"{success} succeeded" in text
    assert f"{errors} failed" in text
    if remaining:
        assert remaining in text


@pytest.mark.parametrize("stopped,success,errors,total,pct,prefix", [
    (True, 2, 1, 5, 60, "Stopped."),
    (True, 0, 0, 5, 0, "Stopped."),
    (False, 4, 1, 5, 100, "Done."),
])
def test_real_completion_feedback(tool, stopped, success, errors, total, pct, prefix):
    tool._stop_requested = stopped
    tool._batch_total = total
    tool._on_finished(success, errors)
    assert tool._progress.value() == pct
    assert tool._status_lbl.text().startswith(prefix)
    assert tool._btn_run.isEnabled()
    assert not tool._btn_stop.isEnabled()
    assert APP_DISPLAY_NAME in tool.windowTitle()
    assert tool._log.toPlainText().count(f"─── {prefix}") == 1


def test_processing_input_labels_have_buddies_and_accessible_names(tool, app):
    if isinstance(tool, AlphaFixerTab):
        controls = [tool._clamp_min_spin, tool._clamp_max_spin, tool._threshold_spin,
                    tool._red_spin, tool._green_spin, tool._blue_spin, tool._alpha_delta_spin]
        edit = tool._red_spin
    else:
        controls = [tool._fmt_combo, tool._quality_spin, tool._dds_variant_combo,
                    tool._width_spin, tool._height_spin]
        edit = tool._width_spin
        tool._resize_check.setChecked(True)
    labels = tool.findChildren(QLabel)
    for control in controls:
        assert control.accessibleName()
        assert len([label for label in labels if label.buddy() is control]) == 1
    tool.show()
    tool.activateWindow()
    app.processEvents()
    edit.setFocus()
    before = edit.value()
    QTest.keyClick(edit, Qt.Key.Key_Up)
    assert edit.value() == before + edit.singleStep()
    name = edit.accessibleName()
    edit.setEnabled(False)
    QTest.keyClick(edit, Qt.Key.Key_Up)
    assert edit.value() == before + edit.singleStep()
    assert edit.accessibleName() == name


@pytest.mark.parametrize("kind", ["gif", "video"])
def test_builder_accessible_timing_names_and_keyboard_edits(app, kind):
    widget = GifBuilderDialog() if kind == "gif" else VideoToolDialog()
    try:
        if kind == "gif":
            controls = [widget._pf_slider, widget._delay_slider, widget._loop_slider,
                        widget._width_slider, widget._height_slider, widget._scrubber]
            edit = widget._delay_slider
            labels = widget.findChildren(QLabel)
            for control in controls[1:5]:
                assert any(label.buddy() is control for label in labels)
            assert "0" in widget._loop_slider.accessibleDescription()
            assert "0" in widget._width_slider.accessibleDescription()
            assert "0" in widget._height_slider.accessibleDescription()
        else:
            controls = [widget._insert_mode_combo, widget._stream_picker_combo,
                        widget._audio_stream_picker_combo, widget._trim_start_slider,
                        widget._trim_end_slider, widget._clip_speed_slider,
                        widget._still_duration_spin, widget._scrubber, widget._fps_slider,
                        widget._filter_combo, widget._export_fmt_combo, widget._audio_volume_slider]
            adjustments = [widget._brightness_slider, widget._contrast_slider,
                           widget._saturation_slider, widget._sharpness_slider,
                           widget._black_slider, widget._white_slider]
            controls += adjustments
            labels = widget.findChildren(QLabel)
            for control in adjustments:
                assert any(label.buddy() is control for label in labels)
            edit = widget._fps_slider
        names = [control.accessibleName() for control in controls]
        assert all(names) and len(set(names)) == len(names)
        widget.show()
        widget.activateWindow()
        app.processEvents()
        before = edit.value()
        edit.setFocus()
        QTest.keyClick(edit, Qt.Key.Key_Right)
        assert edit.value() == before + edit.singleStep()
        edit.setEnabled(False)
        QTest.keyClick(edit, Qt.Key.Key_Right)
        assert edit.value() == before + edit.singleStep()
    finally:
        widget._preview_timer.stop()
        widget.close()
        sip.delete(widget)


def test_stop_is_idempotent_and_late_progress_keeps_stopping_status(tool):
    worker = Mock()
    tool._worker = worker
    tool._btn_run.setEnabled(False)
    tool._btn_stop.setEnabled(True)
    tool._stop()
    tool._stop()
    worker.stop.assert_called_once()
    assert not tool._btn_stop.isEnabled()
    tool._on_progress(1, 5, "/tmp/frame.png")
    assert tool._status_lbl.text().startswith("Stopping…")
    assert "Stopping…" in tool.windowTitle()
    assert not tool._btn_run.isEnabled()


def test_verified_originals_require_a_distinct_existing_output(tmp_path):
    source = tmp_path / "original.png"
    source.write_bytes(b"source")
    output = tmp_path / "converted.png"
    output.write_bytes(b"output")
    assert verified_originals({str(source): str(output)}) == [str(source)]
    assert verified_originals({str(source): str(source)}) == []
    assert verified_originals({str(source): str(tmp_path / "missing.png")}) == []
    assert verified_originals({str(source): str(output), str(output): str(source)}) == []
    hardlink = tmp_path / "linked.png"
    hardlink.hardlink_to(source)
    assert verified_originals({str(source): str(hardlink)}) == []
    second = tmp_path / "second.png"
    second.write_bytes(b"second")
    assert verified_originals({str(source): str(output), str(second): str(output)}) == []
    output_link = tmp_path / "output_link.png"
    output_link.hardlink_to(output)
    assert verified_originals({str(source): str(output), str(second): str(output_link)}) == []


@pytest.mark.parametrize("success,errors,total", [(1, 1, 2), (1, 0, 2)])
def test_partial_batches_never_offer_original_deletion(tool, tmp_path, success, errors, total):
    source = tmp_path / "original.png"
    output = tmp_path / "converted.png"
    source.write_bytes(b"source")
    output.write_bytes(b"output")
    tool._batch_outputs = {str(source): str(output)}
    tool._batch_total = total
    tool._last_run_files = [str(source)]
    with patch.object(tool, "_offer_delete_originals") as offer:
        tool._on_finished(success, errors)
    offer.assert_not_called()


def test_completed_batch_offers_only_verified_copies_even_if_controls_change(tool, tmp_path):
    source = tmp_path / "original.png"
    output = tmp_path / "converted.png"
    inplace = tmp_path / "inplace.png"
    for path in (source, output, inplace):
        path.write_bytes(b"image")
    tool._batch_outputs = {str(source): str(output), str(inplace): str(inplace)}
    tool._batch_total = 2
    tool._last_run_files = [str(source), str(inplace)]
    tool._suffix_edit.setText("")
    tool._out_dir_edit.setText("")
    with patch.object(tool, "_offer_delete_originals") as offer:
        tool._on_finished(2, 0)
    offer.assert_called_once_with([str(source)], 1)


def test_manifest_records_actual_batch_outputs(tool, tmp_path):
    source = str(tmp_path / "source.png")
    dest = str(tmp_path / "source_fixed.png")
    tool._on_output_manifest({source: dest})
    assert tool._batch_outputs == {source: dest}


@pytest.mark.parametrize("kind", ["alpha", "converter"])
def test_large_batch_manifest_is_emitted_before_completion_with_success_logs_suppressed(app, tmp_path, kind):
    files = []
    for index in range(2):
        path = tmp_path / f"source{index}.png"
        with Image.new("RGBA", (8, 8), (30, 40, 50, 255)) as image:
            image.save(path)
        files.append(str(path))
    if kind == "alpha":
        worker = AlphaWorker(files, suffix="_fixed")
    else:
        worker = ConverterWorker(files, "PNG", ".png", suffix="_fixed")
    events = []
    done = Mock()
    worker.file_done.connect(done)
    worker.output_manifest.connect(lambda outputs: events.append(("outputs", outputs)))
    worker.finished.connect(lambda success, errors: events.append(("finished", success, errors)))
    with patch("src.core.worker._LARGE_BATCH_THRESHOLD", 1):
        worker.run()
    done.assert_not_called()
    assert events[1] == ("finished", 2, 0)
    assert events[0] == ("outputs", {
        path: str(tmp_path / f"source{index}_fixed.png") for index, path in enumerate(files)
    })
    assert all(Path(dest).is_file() for dest in events[0][1].values())


def test_next_run_clears_stop_request_and_previous_output_records(tool, tmp_path):
    source = tmp_path / "new.png"
    with Image.new("RGBA", (8, 8)) as image:
        image.save(source)
    tool._stop_requested = True
    tool._batch_outputs = {"previous.png": "previous_fixed.png"}
    tool._file_list.blockSignals(True)
    tool._file_list.addItem(str(source))
    tool._file_list.blockSignals(False)
    worker_class = "AlphaWorker" if isinstance(tool, AlphaFixerTab) else "ConverterWorker"
    module = "src.ui.alpha_tool" if isinstance(tool, AlphaFixerTab) else "src.ui.converter_tool"
    tool._suffix_edit.setText("_fixed")
    with patch(f"{module}.{worker_class}") as worker:
        tool._run()
        worker.return_value.start.assert_called_once()
    assert not tool._stop_requested
    assert tool._batch_outputs == {}
    assert tool._btn_stop.isEnabled()
    assert not tool._btn_run.isEnabled()


def test_stopped_status_is_retained_and_searchable_in_history(tool):
    tool._batch_total = 5
    tool._stop_requested = True
    tool._on_finished(2, 0)
    history = HistoryTab(tool._settings)
    try:
        if isinstance(tool, AlphaFixerTab):
            tree = history._alpha_tree
            entries = tool._settings.get_alpha_history()
        else:
            tree = history._conv_tree
            entries = tool._settings.get_converter_history()
        assert entries[-1]["stopped"] is True
        assert entries[-1]["not_processed"] == 3
        item = tree.topLevelItem(0)
        assert "Status: Stopped" in item.toolTip(0)
        assert "Not processed: 3" in item.toolTip(0)
        HistoryTab._apply_filter(tree, "status:stopped")
        assert not item.isHidden()
        HistoryTab._apply_filter(tree, "status:ok")
        assert item.isHidden()
    finally:
        history.close()
        sip.delete(history)


def test_original_deletion_defaults_to_keep_and_escape(tool, tmp_path):
    source = tmp_path / "original.png"
    source.write_bytes(b"original")
    observed = []

    def inspect_dialog(dialog):
        observed.append(dialog.defaultButton().text())
        assert dialog.escapeButton() is dialog.defaultButton()
        return 0

    with patch.object(QMessageBox, "exec", inspect_dialog):
        tool._offer_delete_originals([str(source)], 1)
    assert observed == ["Keep Originals"]
    assert source.exists()


@pytest.fixture
def builder(app):
    widget = GifBuilderDialog()
    yield widget
    widget._clear_all()
    widget.close()
    sip.delete(widget)


@pytest.mark.parametrize("name", list(PRESET_THEMES) + list(HIDDEN_THEMES))
def test_gif_value_readouts_fit_live_fonts_and_slider_boundaries(builder, app, name, tmp_path):
    theme = {**PRESET_THEMES, **HIDDEN_THEMES}[name]
    add_frames(builder, tmp_path)
    builder._pf_check.setChecked(True)
    builder.resize(900, 900)
    builder.show()
    pairs = [
        (builder._pf_slider, builder._pf_val_lbl, lambda value: f"{value} ms"),
        (builder._delay_slider, builder._delay_val_lbl, lambda value: f"{value} ms"),
        (builder._loop_slider, builder._loop_val_lbl, lambda value: "∞" if value == 0 else str(value)),
        (builder._width_slider, builder._width_val_lbl, lambda value: "original" if value == 0 else f"{value} px"),
        (builder._height_slider, builder._height_val_lbl, lambda value: "original" if value == 0 else f"{value} px"),
    ]
    for pixels in [13, 24, 32, 13]:
        builder.setStyleSheet(build_stylesheet(theme)
                             + f"\nQWidget {{ font-size: {pixels}px; }}")
        for slider, label, text in pairs:
            for value in [slider.minimum(), slider.maximum(), slider.minimum()]:
                slider.setValue(value)
                for _ in range(4):
                    app.processEvents()
                assert label.text() == text(value)
                assert label.font().pixelSize() == pixels
                assert label.width() >= label.sizeHint().width()
                assert label.height() >= label.sizeHint().height()
                assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
                assert label.parentWidget().rect().contains(label.geometry())
    assert builder._frames[builder._frame_list.currentRow()].delay_ms == builder._pf_slider.value()


@pytest.mark.parametrize("name", list(PRESET_THEMES) + list(HIDDEN_THEMES))
def test_video_readouts_fit_live_fonts_and_boundary_values(app, name, tmp_path):
    widget = VideoToolDialog()
    theme = {**PRESET_THEMES, **HIDDEN_THEMES}[name]
    try:
        path = tmp_path / "clip.gif"
        with Image.new("RGBA", (8, 8), "red") as first, Image.new("RGBA", (8, 8), "blue") as second:
            first.save(path, save_all=True, append_images=[second], duration=100)
        widget._load_image_paths([str(path)])
        widget._clip_list.setCurrentRow(0)
        widget.resize(1200, 900)
        widget.show()
        pairs = [
            (widget._clip_speed_slider, widget._clip_speed_lbl, lambda value: f"{value / 100:.2f}×"),
            (widget._fps_slider, widget._fps_val_lbl, lambda value: f"{value} fps"),
            (widget._audio_volume_slider, widget._audio_volume_lbl, lambda value: f"{value}%"),
        ]
        adjustment_labels = []
        for key in ["brightness", "contrast", "saturation", "sharpness", "black", "white"]:
            slider = getattr(widget, f"_{key}_slider")
            label = next(label for label in widget.findChildren(QLabel) if label.buddy() is slider)
            adjustment_labels.append(label)
            group_layout = label.parentWidget().layout()
            row = next(group_layout.itemAt(i).layout() for i in range(group_layout.count())
                       if group_layout.itemAt(i).layout() is not None
                       and group_layout.itemAt(i).layout().indexOf(slider) >= 0)
            value_label = row.itemAt(2).widget()
            formatter = (lambda value: f"{value / 100:.2f}") if key in [
                "brightness", "contrast", "saturation", "sharpness",
            ] else str
            pairs.append((slider, value_label, formatter))
        for pixels in [13, 24, 32, 13]:
            widget.setStyleSheet(build_stylesheet(theme)
                                + f"\nQWidget {{ font-size: {pixels}px; }}")
            for slider, label, formatter in pairs:
                for value in [slider.minimum(), slider.maximum(), slider.minimum()]:
                    slider.setValue(value)
                    for _ in range(5):
                        app.processEvents()
                    assert label.text() == formatter(value)
                    assert label.width() >= label.sizeHint().width()
                    assert label.height() >= label.sizeHint().height()
                    assert label.parentWidget().rect().contains(label.geometry())
            for label in [widget._trim_start_lbl, widget._trim_end_lbl]:
                label.setText("123456")
            for _ in range(5):
                app.processEvents()
            for label in adjustment_labels + [widget._trim_start_lbl, widget._trim_end_lbl]:
                assert label.font().pixelSize() == pixels
                assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
                assert label.height() >= label.sizeHint().height()
    finally:
        widget.close()
        sip.delete(widget)


@pytest.mark.parametrize("kind", ["gif", "video"])
def test_builder_transport_names_scaling_and_keyboard_rewind(app, kind, tmp_path):
    widget = GifBuilderDialog() if kind == "gif" else VideoToolDialog()
    try:
        path = tmp_path / "animated.gif"
        with Image.new("RGBA", (8, 8), "red") as first, Image.new("RGBA", (8, 8), "blue") as second:
            first.save(path, save_all=True, append_images=[second], duration=100)
        if kind == "gif":
            widget._add_paths([str(path)])
        else:
            widget._load_image_paths([str(path)])
        widget.resize(1200, 900)
        widget.show()
        for pixels in [13, 24, 32, 13]:
            widget.setStyleSheet(build_stylesheet(PRESET_THEMES["Panda Light"])
                                + f"\nQWidget {{ font-size: {pixels}px; }}")
            app.processEvents()
            assert widget._btn_rewind.width() >= widget._btn_rewind.sizeHint().width()
            assert widget._btn_rewind.font().pixelSize() == pixels
        assert widget._btn_rewind.accessibleName() == f"Rewind {kind if kind == 'video' else 'GIF'} preview"
        assert widget._btn_play.accessibleName() == f"Play or pause {kind if kind == 'video' else 'GIF'} preview"
        widget._scrubber.setValue(widget._scrubber.maximum())
        assert widget._scrubber.value() > 0
        widget.activateWindow()
        widget._btn_rewind.setFocus()
        app.processEvents()
        QTest.keyClick(widget._btn_rewind, Qt.Key.Key_Space)
        assert widget._scrubber.value() == 0
        widget._scrubber.setValue(widget._scrubber.maximum())
        widget._btn_rewind.setEnabled(False)
        QTest.keyClick(widget._btn_rewind, Qt.Key.Key_Space)
        assert widget._scrubber.value() == widget._scrubber.maximum()
        widget._btn_play.setFocus()
        app.processEvents()
        QTest.keyClick(widget._btn_play, Qt.Key.Key_Space)
        assert widget._btn_play.isChecked()
        QTest.keyClick(widget._btn_play, Qt.Key.Key_Space)
        assert not widget._btn_play.isChecked()
        listing = widget._frame_list if kind == "gif" else widget._clip_list
        listing.setFocus()
        app.processEvents()
        QTest.keyClick(listing, Qt.Key.Key_Space)
        assert widget._btn_play.isChecked()
        QTest.keyClick(listing, Qt.Key.Key_Space)
        assert not widget._btn_play.isChecked()
        check = widget._optimize_check if kind == "gif" else widget._audio_enable_check
        check.setEnabled(True)
        check.setFocus()
        app.processEvents()
        checked = check.isChecked()
        QTest.keyClick(check, Qt.Key.Key_Space)
        assert check.isChecked() != checked
        assert not widget._btn_play.isChecked()
        editor = QLineEdit(widget)
        editor.show()
        editor.setFocus()
        app.processEvents()
        QTest.keyClicks(editor, "two words")
        assert editor.text() == "two words"
        assert not widget._btn_play.isChecked()
        shortcut_id = f"{kind}_toggle_play" if kind == "gif" else "video_toggle_play"
        widget.update_shortcut_binding(shortcut_id, "Ctrl+P")
        QTest.keyClick(editor, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
        assert widget._btn_play.isChecked()
        widget._btn_play.setChecked(False)
    finally:
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Discard,
        ) as close_prompt:
            widget.close()
            if kind == "gif":
                close_prompt.assert_called_once()
        sip.delete(widget)


@pytest.mark.parametrize("kind", ["gif", "video"])
def test_builder_guidance_and_recovery_tones_follow_live_theme_and_scale(app, kind):
    widget = GifBuilderDialog() if kind == "gif" else VideoToolDialog()
    try:
        widget.show()
        capability = widget._capability_lbl
        original_capability = capability.text(), capability.toolTip()
        guidance = [label for label in widget.findChildren(QLabel)
                    if label.property("toolGuidance")]
        assert guidance
        for name, pixels in [("Panda Dark", 13), ("Panda Light", 24), ("Panda Dark", 18)]:
            theme = PRESET_THEMES[name]
            widget.setStyleSheet(build_stylesheet(theme) + f"\nQWidget {{ font-size: {pixels}px; }}")
            for tone in ["warning", "success", "error", "neutral", "unknown"]:
                expected_tone = "neutral" if tone == "unknown" else tone
                summary = f"Import result: {tone}"
                widget._set_import_status(summary, detail="Recovery details\nFailed source: example.png", tone=tone)
                widget._set_next_step_text("Next step: review diagnostics.", tone=tone)
                app.processEvents()
                for label in guidance + [capability, widget._import_status_lbl, widget._next_step_lbl]:
                    assert not label.styleSheet()
                    assert label.wordWrap()
                    assert label.palette().color(QPalette.ColorRole.WindowText) == QColor(theme["text"])
                    assert label.font().pixelSize() == pixels
                label = widget._import_status_lbl
                assert label.property("statusTone") == expected_tone
                assert label.height() >= label.minimumSizeHint().height()
                if expected_tone != "neutral":
                    assert label.palette().color(QPalette.ColorRole.Window) == QColor(theme["surface"])
                assert widget._import_status_lbl.text() == summary
                assert widget._import_status_lbl.toolTip() == "Recovery details\nFailed source: example.png"
                assert widget._import_detail_box.toPlainText() == widget._import_status_lbl.toolTip()
                assert widget._next_step_lbl.isHidden()
                assert not widget._next_step_lbl.text()
                assert not widget._next_step_lbl.toolTip()
                if tone in ("warning", "error"):
                    assert not widget._import_detail_box.isHidden()
                assert (capability.text(), capability.toolTip()) == original_capability
            widget._set_import_status("Import complete", detail="", tone="neutral")
            assert widget._import_detail_box.isHidden()
            assert widget._import_detail_toggle_btn.isHidden()
        label = widget._import_status_lbl
        widget._set_import_status("Import complete", tone="neutral")
        app.processEvents()
        neutral_height = label.sizeHint().height()
        widget._set_import_status("Import failed", tone="error")
        app.processEvents()
        assert label.sizeHint().height() > neutral_height
        assert label.height() >= label.minimumSizeHint().height()
        widget._set_import_status("Import complete", tone="neutral")
        app.processEvents()
        assert label.sizeHint().height() == neutral_height
    finally:
        if kind == "gif":
            widget._clear_all()
        widget.close()
        sip.delete(widget)


def add_frames(builder, tmp_path):
    paths = []
    for index in range(2):
        path = tmp_path / f"frame{index}.png"
        with Image.new("RGBA", (8, 8), (index * 100, 0, 0, 255)) as image:
            image.save(path)
        paths.append(str(path))
    builder._add_paths(paths)
    builder._frame_list.setCurrentRow(0)


def test_empty_gif_transport_and_delay_controls_are_disabled(builder):
    assert not builder._btn_play.isEnabled()
    assert not builder._btn_rewind.isEnabled()
    assert not builder._scrubber.isEnabled()
    assert not builder._pf_check.isEnabled()
    assert not builder._pf_slider.isEnabled()


def test_removing_to_one_frame_stops_gif_playback_immediately(builder, tmp_path):
    add_frames(builder, tmp_path)
    builder._btn_play.setChecked(True)
    assert builder._preview_timer.isActive()
    builder._remove_selected()
    assert len(builder._frames) == 1
    assert not builder._preview_timer.isActive()
    assert not builder._btn_play.isChecked()
    assert not builder._btn_play.isEnabled()
    assert builder._btn_rewind.isEnabled()
    assert builder._frame_list.currentRow() == 0
    assert builder._pf_check.isEnabled()
    builder._pf_check.setChecked(True)
    builder._pf_slider.setValue(800)
    assert builder._frames[0].delay_ms == 800
    builder._clear_all()
    assert not builder._pf_check.isEnabled()
    assert builder._preview_frame_lbl.text() == "0 / 0"


def test_gif_preview_honours_override_from_first_tick_and_live_edits(builder, tmp_path):
    add_frames(builder, tmp_path)
    builder._pf_check.setChecked(True)
    builder._pf_slider.setValue(700)
    builder._btn_play.setChecked(True)
    assert builder._preview_timer.interval() == 700
    builder._delay_slider.setValue(250)
    assert builder._preview_timer.interval() == 700
    builder._pf_slider.setValue(900)
    assert builder._preview_timer.interval() == 900
    builder._pf_check.setChecked(False)
    assert builder._preview_timer.interval() == 250
    builder._advance_preview()
    assert builder._preview_timer.interval() == 250


@pytest.mark.parametrize("playing", [False, True])
def test_global_delay_updates_inherited_control_without_changing_playhead(builder, tmp_path, playing):
    add_frames(builder, tmp_path)
    builder._btn_play.setChecked(playing)
    builder._scrubber.setValue(1)
    builder._delay_slider.setValue(450)
    assert builder._preview_idx == 1
    assert builder._pf_slider.value() == 450
    assert builder._pf_val_lbl.text() == "450 ms"
    assert not builder._pf_slider.isEnabled()
    assert builder._frames[0].delay_ms is None
    builder._pf_check.setChecked(True)
    assert builder._frames[0].delay_ms == 450


def test_disabling_override_displays_global_delay_without_mutating_other_frames(builder, tmp_path):
    add_frames(builder, tmp_path)
    builder._pf_check.setChecked(True)
    builder._pf_slider.setValue(700)
    builder._delay_slider.setValue(300)
    assert builder._pf_slider.value() == 700
    assert builder._frames[0].delay_ms == 700
    builder._pf_check.setChecked(False)
    assert builder._pf_slider.value() == 300
    assert builder._pf_val_lbl.text() == "300 ms"
    assert builder._frames[0].delay_ms is None
    assert builder._frames[1].delay_ms is None
    builder._pf_check.setChecked(True)
    assert builder._frames[0].delay_ms == 300


@pytest.mark.parametrize("playing", [False, True])
@pytest.mark.parametrize("scrubbed", [False, True])
def test_real_model_reorder_preserves_frame_and_refreshes_edit_controls(builder, tmp_path, playing, scrubbed):
    from PyQt6.QtCore import QModelIndex

    add_frames(builder, tmp_path)
    builder._frames[0].delay_ms = 650
    builder._frames[1].delay_ms = 200
    builder._on_selection_changed(0)
    selected = builder._frames[0]
    builder._btn_play.setChecked(playing)
    if scrubbed:
        builder._scrubber.setValue(1)
    preview = builder._frames[builder._preview_idx]
    assert builder._frame_list.model().moveRows(QModelIndex(), 0, 1, QModelIndex(), 2)
    assert builder._frames[1] is selected
    assert builder._frame_list.currentRow() == 1
    assert builder._frames[builder._preview_idx] is preview
    assert builder._scrubber.value() == builder._preview_idx
    assert builder._preview_frame_lbl.text() == f"{builder._preview_idx + 1} / 2"
    assert builder._pf_check.isChecked()
    assert builder._pf_slider.value() == 650
    assert builder._pf_val_lbl.text() == "650 ms"
    assert builder._preview_timer.isActive() == playing
    if playing:
        assert builder._preview_timer.interval() == (200 if scrubbed else 650)
    builder._pf_slider.setValue(850)
    assert selected.delay_ms == 850
    assert builder._frames[0].delay_ms == 200
