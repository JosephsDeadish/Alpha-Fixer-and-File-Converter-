"""Scope preflight and byte-exact undo through the real Alpha worker."""
import gzip
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QMessageBox

from src.core.presets import PresetManager
from src.core.settings_manager import SettingsManager
from src.core.worker import AlphaWorker
from src.ui.alpha_tool import AlphaFixerTab


class ImmediateWorker(AlphaWorker):
    def start(self):
        self.run()


@pytest.fixture
def alpha(tmp_path):
    app = QApplication.instance() or QApplication([])
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    with patch.object(AlphaFixerTab, "_update_compare"), \
            patch.object(AlphaFixerTab, "_offer_delete_originals"), \
            patch("src.ui.alpha_tool.AlphaWorker", ImmediateWorker):
        widget = AlphaFixerTab(PresetManager(settings), settings)
        paths = []
        for index in range(6):
            path = tmp_path / f"texture{index}.png"
            metadata = PngInfo()
            metadata.add_text("Original", f"metadata {index}")
            with Image.new("RGBA", (3, 2), (10, 20, 30, 64 + index)) as image:
                image.save(path, pnginfo=metadata, compress_level=1)
            paths.append(path)
            widget._file_list.addItem(str(path))
        for index in (0, 2, 4):
            widget._file_list.item(index).setSelected(True)
        widget._invert_check.setChecked(True)
        widget._preview_debounce.stop()
        yield widget, paths
        widget._spinner_timer.stop()
        widget._preview_debounce.stop()
        if widget._last_backup_dir:
            shutil.rmtree(widget._last_backup_dir, ignore_errors=True)
        if widget._worker:
            sip.delete(widget._worker)
            widget._worker = None
        widget.close()
        sip.delete(widget)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def confirm(widget, answer=QMessageBox.StandardButton.Yes):
    dialogs = []

    def review(dialog):
        dialogs.append((dialog.text(), dialog.detailedText(), dialog.defaultButton().text()))
        return answer

    with patch.object(QMessageBox, "exec", review):
        widget._run()
    return dialogs


@pytest.mark.parametrize("selected_only, affected", [(False, 6), (True, 3)])
def test_six_queued_three_selected_scope_and_byte_exact_undo(alpha, selected_only, affected):
    widget, paths = alpha
    original = {path: path.read_bytes() for path in paths}
    assert len(widget._file_list.selectedItems()) == 3
    widget._process_scope.setCurrentIndex(int(selected_only))
    assert f"{affected} queued file(s) affected" in widget._process_summary.text()
    assert ("Process Selected" if selected_only else "Process All") in widget._btn_run.text()
    dialogs = confirm(widget)
    assert f"{affected} supported file(s)" in dialogs[0][0]
    assert f"{affected} existing destination file(s) may be overwritten" in dialogs[0][0]
    assert "Cancel" in dialogs[0][2]
    expected = paths[::2] if selected_only else paths
    assert widget._last_run_files == [str(path) for path in expected]
    assert len(dialogs[0][1].splitlines()) == affected
    assert len(widget._last_backup_pairs) == affected
    assert not widget._btn_undo_batch.isHidden()
    for path in paths:
        assert (path.read_bytes() != original[path]) == (path in expected)
    backup_dir = widget._last_backup_dir
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
            patch.object(QMessageBox, "information"):
        widget._on_undo_batch()
    assert {path: path.read_bytes() for path in paths} == original
    assert not Path(backup_dir).exists()
    assert not widget._last_backup_pairs


def test_cancelled_preflight_preserves_previous_undo(alpha):
    widget, paths = alpha
    confirm(widget)
    pairs, backup = widget._last_backup_pairs.copy(), widget._last_backup_dir
    processed = {path: path.read_bytes() for path in paths}
    confirm(widget, QMessageBox.StandardButton.Cancel)
    assert widget._last_backup_pairs == pairs
    assert widget._last_backup_dir == backup
    assert {path: path.read_bytes() for path in paths} == processed
    assert not widget._btn_undo_batch.isHidden()


def test_selected_scope_never_falls_back_to_all(alpha):
    widget, paths = alpha
    original = [path.read_bytes() for path in paths]
    widget._process_scope.setCurrentIndex(1)
    widget._file_list.clearSelection()
    with patch.object(QMessageBox, "information") as message, \
            patch.object(QMessageBox, "exec") as confirmation:
        widget._run()
    assert "Select queued files first" in message.call_args.args[2]
    confirmation.assert_not_called()
    assert widget._worker is None
    assert [path.read_bytes() for path in paths] == original


def test_separate_outputs_show_existing_overwrites_without_undo(alpha, tmp_path):
    widget, paths = alpha
    output = tmp_path / "export"
    output.mkdir()
    existing = output / "texture0_fixed.png"
    existing.write_bytes(b"previous destination")
    original = [path.read_bytes() for path in paths]
    widget._process_scope.setCurrentIndex(1)
    widget._out_dir_edit.setText(str(output))
    widget._suffix_edit.setText("_fixed")
    dialogs = confirm(widget)
    assert "1 existing destination file(s) may be overwritten" in dialogs[0][0]
    assert "no batch undo" in dialogs[0][0]
    assert str(existing) in dialogs[0][1]
    assert len(list(output.glob("*.png"))) == 3
    assert existing.read_bytes() != b"previous destination"
    assert [path.read_bytes() for path in paths] == original
    assert not widget._last_backup_pairs
    assert widget._btn_undo_batch.isHidden()


def test_backup_setup_failure_aborts_without_losing_previous_undo(alpha):
    widget, paths = alpha
    confirm(widget)
    pairs, backup = widget._last_backup_pairs.copy(), widget._last_backup_dir
    processed = [path.read_bytes() for path in paths]
    with patch("src.ui.alpha_tool.tempfile.mkdtemp", side_effect=OSError("no space")), \
            patch.object(QMessageBox, "critical") as error:
        confirm(widget)
    assert "Processing was not started" in error.call_args.args[2]
    assert widget._last_backup_pairs == pairs
    assert widget._last_backup_dir == backup
    assert [path.read_bytes() for path in paths] == processed


def test_failed_undo_retains_only_failed_backup_for_retry(alpha):
    widget, paths = alpha
    original = [path.read_bytes() for path in paths]
    confirm(widget)
    copy2 = shutil.copy2

    def fail_one(source, destination):
        if destination == str(paths[2]):
            raise OSError("file locked")
        return copy2(source, destination)

    backup_dir = widget._last_backup_dir
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
            patch.object(QMessageBox, "information"), \
            patch("src.ui.alpha_tool.shutil.copy2", side_effect=fail_one):
        widget._on_undo_batch()
    assert [pair[0] for pair in widget._last_backup_pairs] == [str(paths[2])]
    assert Path(backup_dir).exists()
    assert not widget._btn_undo_batch.isHidden()
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
            patch.object(QMessageBox, "information"):
        widget._on_undo_batch()
    assert [path.read_bytes() for path in paths] == original
    assert not Path(backup_dir).exists()


def test_stopped_batch_undo_restores_only_attempted_originals(alpha):
    widget, paths = alpha
    original = [path.read_bytes() for path in paths]

    class StopAfterOne(ImmediateWorker):
        def start(self):
            self.file_done.connect(lambda *_args: self.stop())
            super().start()

    with patch("src.ui.alpha_tool.AlphaWorker", StopAfterOne):
        confirm(widget)
    assert len(widget._last_backup_pairs) == 1
    assert not widget._btn_undo_batch.isHidden()
    assert paths[0].read_bytes() != original[0]
    assert [path.read_bytes() for path in paths[1:]] == original[1:]
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
            patch.object(QMessageBox, "information"):
        widget._on_undo_batch()
    assert [path.read_bytes() for path in paths] == original


def test_svgz_preflight_reports_png_destination_without_promising_overwrite(alpha, tmp_path):
    widget, _ = alpha
    source = tmp_path / "vector.svgz"
    source.write_bytes(gzip.compress(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>'
    ))
    destination = tmp_path / "vector.png"
    destination.write_bytes(b"existing output")
    widget._file_list.clear()
    widget._file_list.addItem(str(source))
    dialogs = confirm(widget, QMessageBox.StandardButton.Cancel)
    assert "1 supported file(s)" in dialogs[0][0]
    assert "0 existing destination file(s) may be overwritten" in dialogs[0][0]
    assert "never replace existing PNG destinations" in dialogs[0][0]
    assert str(destination) in dialogs[0][1]
    assert destination.read_bytes() == b"existing output"
