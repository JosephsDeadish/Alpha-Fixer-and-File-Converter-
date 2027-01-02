"""Generated-image Converter geometry and keyboard regressions without MainWindow."""
import json
import os
from pathlib import Path
import shutil
import struct
from unittest.mock import patch

import pytest
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication, QMessageBox

from src.core.settings_manager import SettingsManager
from src.core.worker import ConverterWorker
from src.ui.converter_tool import ConverterTab
from src.ui.converter_tool import _FolderReferenceMonitor
from src.ui.preview_pane import _ConverterPreviewLoader
from src.ui.theme_engine import DEFAULT_THEME, LIGHT_THEME, build_stylesheet


class ImmediatePreview(_ConverterPreviewLoader):
    last_created = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        type(self).last_created = self

    def start(self):
        self.run()


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def converter(app):
    directory = Path("build/converter-layout-tests")
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "generated.png"
    with Image.new("RGBA", (80, 40), (30, 80, 150, 120)) as image:
        image.save(source)
    with patch("src.core.settings_manager._settings_ini_path",
               return_value=str(directory / "settings.ini")):
        settings = SettingsManager()
    with patch("src.ui.converter_tool._ConverterPreviewLoader", ImmediatePreview):
        widget = ConverterTab(settings)
        widget._advanced_toggle.setChecked(True)
        widget._file_list.addItem(str(source))
        widget._file_list.setCurrentRow(0)
        widget._resize_check.setChecked(True)
        widget._width_spin.setValue(60)
        widget._preview_debounce.stop()
        widget._update_converted_preview()
        widget._batch_failure_details = [
            {"source": str(source), "reason": "Generated failure", "output": ""}
        ]
        for button in (widget._btn_retry_failed, widget._btn_keep_failed,
                       widget._btn_skip_failed, widget._btn_export_failures,
                       widget._btn_recipe_export, widget._btn_recipe_remove):
            button.setEnabled(True)
        try:
            yield widget
        finally:
            widget.close()
            sip.delete(widget)
            settings.sync()
            sip.delete(settings._qs)
            app.processEvents()
            shutil.rmtree(directory)


def settle(app):
    for _ in range(50):
        app.processEvents()


def visible(widget, control):
    viewport = widget._content_scroll.viewport()
    assert viewport.rect().contains(control.mapTo(viewport, QPoint()))
    assert viewport.rect().contains(control.mapTo(viewport, control.rect().bottomRight()))


def test_primary_queue_actions_have_explicit_accessible_names(converter):
    controls = {
        converter._btn_add_files: "Add files to conversion queue",
        converter._btn_asset_browser: "Browse files visually",
        converter._btn_add_folder: "Add folder to conversion queue",
        converter._btn_clear: "Clear conversion queue",
        converter._btn_out_dir: "Choose output folder",
    }

    for control, expected_name in controls.items():
        assert control.accessibleName() == expected_name
    assert converter._collision_policy_combo.accessibleName() == "Output collision policy"


def test_recipe_editor_saves_remembers_and_previews(converter, monkeypatch):
    recipe = {
        "name": "Review export",
        "steps": [
            {"operation": "channel", "source": "R", "target": "A", "channel_operation": "copy"},
            {"operation": "edge_cleanup", "radius": 2, "alpha_threshold": 0},
            {"operation": "convert", "format": "PNG"},
        ],
    }
    class AcceptedDialog:
        def __init__(self, _recipe, _parent):
            pass

        def exec(self):
            return 1

        def recipe(self):
            return recipe

    monkeypatch.setattr("src.ui.converter_tool.ConverterRecipeDialog", AcceptedDialog)

    converter._edit_recipe()
    converter._preview_debounce.stop()
    converter._refresh_preview(converter._file_list.item(0).text())

    assert converter._recipe_combo.currentText() == "Review export"
    assert converter._recipe_combo.currentData() == recipe
    assert converter._settings.get("converter_selected_recipe") == "Review export"
    assert json.loads(converter._settings.get("converter_named_recipes")) == [recipe]
    assert "Channel → Edge Cleanup → Convert to PNG" in converter._recipe_summary.text()
    assert ImmediatePreview.last_created._recipe == recipe


def test_folder_recipe_requires_source_root_for_preview(converter, tmp_path):
    recipe = {"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(tmp_path),
        "placement": "fit", "resampling": "nearest",
    }]}
    converter._recipe_presets = [recipe]
    converter._populate_recipe_combo("Folder")
    assert converter._preview_loader is None
    assert converter._current_preview_path == ""
    assert "Choose a valid source root" in converter._output_info_lbl.text()
    converter._refresh_preview(converter._file_list.item(0).text())
    assert converter._preview_loader is None
    assert "Preview unavailable" in converter._output_info_lbl.text()


def test_folder_recipe_preview_matches_batch_and_switches_source(converter, monkeypatch, tmp_path):
    source_root = tmp_path / "sources"
    reference_root = tmp_path / "references"
    (source_root / "nested").mkdir(parents=True)
    (reference_root / "nested").mkdir(parents=True)
    (reference_root / "elsewhere").mkdir()
    sources = []
    for name, alpha in (("first.png", 30), ("second.png", 200)):
        source = source_root / "nested" / name
        sources.append(str(source))
        with Image.new("RGB", (2, 1), (12, 34, 56)) as image:
            image.save(source)
        with Image.new("RGBA", (2, 1), (0, 0, 0, alpha)) as image:
            image.save(reference_root / ("nested" if name == "first.png" else "elsewhere") / name)
    converter._file_list._clear_all()
    for source in sources:
        converter._file_list.addItem(source)
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(reference_root),
    }]}]
    converter._populate_recipe_combo("Folder")
    converter._recipe_source_root_edit.setText(str(source_root))
    converter._resize_check.setChecked(False)
    converter._fmt_combo.setCurrentIndex(next(
        index for index in range(converter._fmt_combo.count())
        if converter._fmt_combo.itemData(index)[0] == "PNG"
    ))
    converter._file_list.setCurrentRow(0)
    converter._refresh_preview(sources[0])
    assert converter._compare.after_image().pixelColor(0, 0).alpha() == 30
    assert "batch matches still require review" in converter._output_info_lbl.text()
    converter._file_list.setCurrentRow(1)
    assert converter._compare.after_image().pixelColor(0, 0).alpha() == 200
    preview_recipe = ImmediatePreview.last_created._recipe
    assert preview_recipe["steps"][0]["reference_path"] == str(reference_root / "elsewhere" / "second.png")
    assert converter._settings.get("converter_recipe_source_root") == str(source_root)

    converter._out_dir_edit.setText(str(tmp_path / "out"))
    monkeypatch.setattr("src.ui.converter_tool.QFileDialog.getExistingDirectory",
                        lambda *_args: pytest.fail("the selected root must be reused"))
    monkeypatch.setattr("src.ui.converter_tool.QMessageBox.exec",
                        lambda _self: QMessageBox.StandardButton.Yes)
    workers = []
    monkeypatch.setattr(ConverterWorker, "start", lambda worker: workers.append(worker))
    converter._run()
    assert workers[0]._recipes_by_source[sources[1]] == preview_recipe
    workers[0].run()
    with Image.open(tmp_path / "out" / "nested" / "second.png") as output:
        assert output.getpixel((0, 0)) == (12, 34, 56, 200)


def test_folder_recipe_preview_reports_missing_and_ambiguous_matches(converter, tmp_path):
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    (references / "one").mkdir(parents=True)
    (references / "two").mkdir()
    source = sources / "sample.png"
    with Image.new("RGBA", (1, 1)) as image:
        image.save(source)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(references),
    }]}]
    converter._populate_recipe_combo("Folder")
    converter._recipe_source_root_edit.setText(str(sources))
    converter._resize_check.setChecked(False)
    converter._refresh_preview(str(source))
    assert "No alpha reference" in converter._output_info_lbl.text()
    with Image.new("RGBA", (1, 1)) as image:
        image.save(references / "one" / "sample.png")
        image.save(references / "two" / "sample.png")
    converter._refresh_preview(str(source))
    assert "Ambiguous" in converter._output_info_lbl.text()
    converter._recipe_source_root_edit.setText(str(references))
    converter._refresh_preview(str(source))
    assert "inside" in converter._output_info_lbl.text()
    assert converter._compare.after_image() is None


def test_selecting_folder_recipe_uses_saved_root_automatically(converter, tmp_path):
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    references.mkdir()
    source, reference = sources / "sample.png", references / "sample.png"
    with Image.new("RGBA", (1, 1), (12, 34, 56, 90)) as image:
        image.save(source)
        image.save(reference)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    converter._file_list.setCurrentRow(0)
    converter._recipe_source_root_edit.setText(str(sources))
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(references),
    }]}]
    converter._populate_recipe_combo("Folder")
    assert converter._preview_debounce.isActive()
    converter._update_converted_preview()
    assert converter._compare.after_image() is not None
    assert ImmediatePreview.last_created._recipe["steps"][0]["reference_path"] == str(reference)
    second_tab = ConverterTab(converter._settings)
    try:
        assert second_tab._recipe_source_root_edit.text() == str(sources)
    finally:
        second_tab.close()
        sip.delete(second_tab)


def test_folder_recipe_changes_and_input_mutations_invalidate_preview(converter, tmp_path):
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    references.mkdir()
    source, reference = sources / "sample.png", references / "sample.png"
    for path in (source, reference):
        with Image.new("RGBA", (1, 1), (1, 2, 3, 60)) as image:
            image.save(path)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    recipe = {"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(references),
    }]}
    converter._recipe_presets = [recipe]
    converter._populate_recipe_combo("Folder")
    converter._recipe_source_root_edit.setText(str(sources))
    converter._refresh_preview(str(source))
    old_request = converter._preview_request_id
    assert converter._compare.after_image() is not None
    recipe = {"name": "Folder", "steps": [
        {"operation": "alpha_transfer", "reference_folder": str(references)},
        {"operation": "resize", "width": 2, "height": 2},
    ]}
    converter._recipe_presets = [recipe]
    converter._populate_recipe_combo("Folder")
    assert converter._compare.after_image() is None
    converter._on_preview_ready_if_current(
        old_request, str(source), QImage(), QImage(), "", "")
    assert converter._compare.after_image() is None
    converter._refresh_preview(str(source))
    old_request = converter._preview_request_id
    with Image.new("RGBA", (2, 2), (1, 2, 3, 100)) as image:
        image.save(reference)
    converter._on_preview_ready_if_current(
        old_request, str(source), QImage(), QImage(), "", "")
    assert converter._compare.after_image() is None
    assert converter._preview_debounce.isActive()
    converter._refresh_preview(str(source))
    converter._on_preview_input_changed(str(source))
    assert converter._compare.after_image() is None
    assert converter._preview_debounce.isActive()


def test_folder_preview_tracks_recursive_membership_and_recomputed_matches(
        converter, monkeypatch, tmp_path):
    monkeypatch.setattr(_FolderReferenceMonitor, "poll_interval", 0.05)
    sources, references = tmp_path / "sources", tmp_path / "references"
    (sources / "nested").mkdir(parents=True)
    (references / "old").mkdir(parents=True)
    source = sources / "nested" / "sample.png"
    fallback = references / "old" / "sample.png"
    with Image.new("RGB", (1, 1), (12, 34, 56)) as image:
        image.save(source)
    with Image.new("RGBA", (1, 1), (0, 0, 0, 30)) as image:
        image.save(fallback)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    converter._file_list.setCurrentRow(0)
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(references),
    }]}]
    converter._populate_recipe_combo("Folder")
    converter._recipe_source_root_edit.setText(str(sources))
    converter._resize_check.setChecked(False)
    converter._refresh_preview(str(source))
    assert converter._compare.after_image().pixelColor(0, 0).alpha() == 30

    def wait_for(predicate):
        for _ in range(250):
            if predicate():
                return
            QTest.qWait(20)
        assert predicate()

    QTest.qWait(200)
    # A new exact relative match replaces the earlier unique filename fallback.
    (references / "nested").mkdir()
    exact = references / "nested" / "sample.png"
    with Image.new("RGBA", (1, 1), (0, 0, 0, 200)) as image:
        image.save(exact)
    wait_for(lambda: converter._compare.after_image() is not None
             and converter._compare.after_image().pixelColor(0, 0).alpha() == 200)

    # Membership changes must invalidate even when the resolved recipe is unchanged.
    old_request = converter._preview_request_id
    (references / "extra").mkdir()
    other = references / "extra" / "sample.png"
    with Image.new("RGBA", (1, 1), (0, 0, 0, 100)) as image:
        image.save(other)
    wait_for(lambda: converter._preview_request_id > old_request
             and converter._compare.after_image() is not None)
    assert converter._compare.after_image().pixelColor(0, 0).alpha() == 200

    exact.unlink()
    wait_for(lambda: "Preview unavailable" in converter._output_info_lbl.text())
    assert converter._compare.after_image() is None
    other.unlink()
    (references / "extra").rmdir()
    wait_for(lambda: converter._compare.after_image() is not None
             and converter._compare.after_image().pixelColor(0, 0).alpha() == 30)

    # Another source with the same output stem makes the selected source ambiguous.
    duplicate = sources / "nested" / "sample.jpg"
    with Image.new("RGB", (1, 1)) as image:
        image.save(duplicate)
    wait_for(lambda: "Preview unavailable" in converter._output_info_lbl.text())
    duplicate.unlink()
    wait_for(lambda: converter._compare.after_image() is not None)

    # Moving an entire reference subfolder changes the resolved reference path.
    moved = references / "moved"
    (references / "old").rename(moved)
    wait_for(lambda: ImmediatePreview.last_created._recipe["steps"][0]["reference_path"]
             == str(moved / "sample.png"))
    assert converter._compare.after_image().pixelColor(0, 0).alpha() == 30


def test_folder_preview_recovers_when_selected_source_is_removed_and_restored(
        converter, monkeypatch, tmp_path):
    monkeypatch.setattr(_FolderReferenceMonitor, "poll_interval", 0.05)
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    references.mkdir()
    source, reference = sources / "sample.png", references / "sample.png"
    with Image.new("RGBA", (1, 1), (10, 20, 30, 255)) as image:
        image.save(source)
        image.save(reference)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    converter._file_list.setCurrentRow(0)
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(references),
    }]}]
    converter._populate_recipe_combo("Folder")
    converter._recipe_source_root_edit.setText(str(sources))
    converter._refresh_preview(str(source))
    QTest.qWait(200)
    source.unlink()
    for _ in range(250):
        if converter._compare.after_image() is None:
            break
        QTest.qWait(20)
    assert converter._compare.after_image() is None
    with Image.new("RGBA", (1, 1), (50, 60, 70, 255)) as image:
        image.save(source)
    for _ in range(250):
        if converter._compare.after_image() is not None:
            break
        QTest.qWait(20)
    assert converter._compare.after_image() is not None
    assert converter._compare.after_image().pixelColor(0, 0).red() == 50


@pytest.mark.parametrize("confirm", [False, True])
def test_folder_recipe_requires_review_before_starting(converter, monkeypatch, tmp_path, confirm):
    source_root = tmp_path / "sources"
    reference_root = tmp_path / "references"
    (source_root / "nested").mkdir(parents=True)
    (reference_root / "nested").mkdir(parents=True)
    source = source_root / "nested" / "sample.png"
    reference = reference_root / "nested" / "sample.png"
    with Image.new("RGBA", (1, 1), (10, 20, 30, 40)) as image:
        image.save(source)
        image.save(reference)
    converter._file_list._clear_all()
    converter._file_list.addItem(str(source))
    converter._recipe_presets = [{"name": "Folder", "steps": [{
        "operation": "alpha_transfer", "reference_folder": str(reference_root),
    }]}]
    converter._populate_recipe_combo("Folder")
    converter._out_dir_edit.setText(str(tmp_path / "output"))
    monkeypatch.setattr("src.ui.converter_tool.QFileDialog.getExistingDirectory",
                        lambda *_args: str(source_root))
    monkeypatch.setattr("src.ui.converter_tool.QMessageBox.exec",
                        lambda _self: QMessageBox.StandardButton.Yes if confirm
                        else QMessageBox.StandardButton.Cancel)
    started = []
    monkeypatch.setattr(ConverterWorker, "start", lambda worker: started.append(worker))

    converter._run()

    assert bool(started) is confirm
    if confirm:
        worker = started[0]
        assert worker._input_root == str(source_root)
        assert worker._recipes_by_source[str(source)]["steps"][0]["reference_path"] == str(reference)
    assert not (tmp_path / "output").exists()


def test_recipe_import_and_export_round_trip(converter, monkeypatch, tmp_path):
    recipe = {
        "name": "Alpha preset",
        "steps": [{
            "operation": "alpha_transfer",
            "reference_path": str(tmp_path / "reference.png"),
            "placement": "fit",
            "resampling": "nearest",
        }],
    }
    import_path = tmp_path / "recipe.json"
    import_path.write_text(json.dumps(recipe), encoding="utf-8")
    monkeypatch.setattr(
        "src.ui.converter_tool.QFileDialog.getOpenFileName",
        lambda *_args: (str(import_path), "Recipe JSON (*.json)"),
    )

    converter._import_recipe()
    assert converter._recipe_combo.currentData() == recipe

    export_path = tmp_path / "exported.json"
    monkeypatch.setattr(
        "src.ui.converter_tool.QFileDialog.getSaveFileName",
        lambda *_args: (str(export_path), "Recipe JSON (*.json)"),
    )
    converter._export_recipe()

    assert json.loads(export_path.read_text(encoding="utf-8")) == recipe


def controls(widget):
    return [
        widget._btn_add_files, widget._btn_asset_browser,
        widget._btn_add_folder, widget._btn_clear,
        widget._recursive_check, widget._file_list, widget._out_dir_edit, widget._btn_out_dir,
        widget._suffix_edit, widget._collision_policy_combo, widget._compare, widget._btn_run,
        widget._fmt_combo, widget._advanced_toggle,
        widget._dds_array_layer_check, widget._keep_metadata_check,
        widget._tim_palette_check, widget._resize_check,
        widget._width_spin, widget._height_spin, widget._lock_aspect_check,
        widget._recipe_combo, widget._btn_recipe_edit, widget._btn_recipe_import,
        widget._btn_recipe_export, widget._btn_recipe_remove,
        widget._recipe_source_root_edit, widget._btn_recipe_source_root,
        widget._btn_retry_failed, widget._btn_keep_failed, widget._btn_skip_failed,
        widget._btn_export_failures,
    ]


@pytest.mark.parametrize("theme", [DEFAULT_THEME, LIGHT_THEME], ids=["dark", "light"])
@pytest.mark.parametrize("pixels", [13, 24, 32])
@pytest.mark.parametrize("size", [(480, 400), (640, 480)])
def test_compact_geometry_focus_resize_preserves_preview(app, converter, theme, pixels, size):
    converter.setStyleSheet(build_stylesheet(theme) + f"\nQWidget {{ font-size: {pixels}px; }}")
    converter.update_theme(theme["name"])
    converter.resize(*size)
    converter.show()
    settle(app)
    assert (converter.width(), converter.height()) == size
    assert converter._splitter.orientation() == Qt.Orientation.Vertical
    assert converter._workspace_layout.indexOf(converter._advanced_group) == 3
    assert converter._right_layout.indexOf(converter._advanced_group) == -1
    assert converter._grp_fmt.title() == "Format"
    assert converter._grp_encoding.title() == "Encoding"
    for scroll in (converter._content_scroll, converter._left_scroll, converter._right_scroll):
        assert scroll.horizontalScrollBar().maximum() == 0
    snapshot = (converter._current_preview_path, converter._width_spin.value(),
                converter._height_spin.value(), converter._preview_request_id,
                converter._source_info_lbl.text(), converter._output_info_lbl.text())
    for control in controls(converter):
        assert control.width() >= control.minimumSizeHint().width()
        assert control.height() >= control.minimumSizeHint().height()
        control.setFocus()
        settle(app)
        assert app.focusWidget() is control
        visible(converter, control)
    if os.environ.get("UI_ACCEPTANCE_SCREENSHOT_DIR") and (
        (size == (480, 400) and theme["name"] == "Panda Dark" and pixels == 13)
        or (size == (640, 480) and theme["name"] == "Panda Light" and pixels == 24)
    ):
        for area in converter.findChildren(QAbstractScrollArea):
            area.verticalScrollBar().setValue(0)
            area.horizontalScrollBar().setValue(0)
        app.processEvents()
        output = Path(os.environ["UI_ACCEPTANCE_SCREENSHOT_DIR"])
        output.mkdir(parents=True, exist_ok=True)
        assert converter.grab().save(
            str(output / f"converter-{theme['name'].lower().replace(' ', '-')}-"
                         f"{size[0]}x{size[1]}-font-{pixels}.png")
        )
    converter.resize(2400, 1400)
    settle(app)
    assert converter._splitter.orientation() == Qt.Orientation.Horizontal
    assert converter._workspace_layout.indexOf(converter._advanced_group) == -1
    assert converter._right_layout.indexOf(converter._advanced_group) == 4
    assert converter._grp_fmt.title() == converter._grp_fmt_full_title
    assert converter._grp_encoding.title() == converter._grp_encoding_full_title
    converter.resize(*size)
    settle(app)
    assert converter._workspace_layout.indexOf(converter._advanced_group) == 3
    visible(converter, converter._btn_export_failures)
    assert snapshot == (converter._current_preview_path, converter._width_spin.value(),
                        converter._height_spin.value(), converter._preview_request_id,
                        converter._source_info_lbl.text(), converter._output_info_lbl.text())


def test_narrow_splitter_stacks_right_grid_without_horizontal_overflow(app, converter):
    converter.resize(1000, 620)
    converter.show()
    converter._advanced_toggle.setChecked(True)
    settle(app)

    converter._splitter.setSizes([600, 280])
    settle(app)
    assert converter._splitter.sizes()[1] >= 280
    assert converter._responsive_grids[2][0].columnStretch(0) == 1
    assert all(
        scroll.horizontalScrollBar().maximum() == 0
        for scroll in (converter._content_scroll, converter._left_scroll,
                       converter._right_scroll)
    )


def test_intermediate_width_uses_vertical_splitter_without_overflow(app, converter):
    converter.resize(880, 640)
    converter.show()
    settle(app)
    assert converter._splitter.orientation() == Qt.Orientation.Vertical
    for expanded in (False, True):
        converter._advanced_toggle.setChecked(expanded)
        settle(app)
        for name, scroll in (
            ("content", converter._content_scroll),
            ("left", converter._left_scroll),
            ("right", converter._right_scroll),
        ):
            assert scroll.horizontalScrollBar().maximum() == 0, name

    dds_index = next(
        index for index in range(converter._fmt_combo.count())
        if converter._fmt_combo.itemData(index) == ("DDS", ".dds")
    )
    assert dds_index >= 0
    converter._fmt_combo.setCurrentIndex(dds_index)
    settle(app)
    assert converter._responsive_grids[2][0].columnStretch(0) == 1
    assert all(
        scroll.horizontalScrollBar().maximum() == 0
        for scroll in (converter._content_scroll, converter._left_scroll,
                       converter._right_scroll)
    )

    converter.resize(1200, 620)
    settle(app)
    assert converter._splitter.orientation() == Qt.Orientation.Horizontal
    converter.resize(1000, 620)
    settle(app)
    converter._splitter.setSizes([600, 280])
    settle(app)
    assert converter._responsive_grids[2][0].columnStretch(0) == 1
    assert all(
        scroll.horizontalScrollBar().maximum() == 0
        for scroll in (converter._content_scroll, converter._left_scroll,
                       converter._right_scroll)
    )


@pytest.mark.parametrize("size", [(480, 400), (1200, 800)])
def test_queue_shows_multiple_files_and_precedes_output(app, converter, size):
    converter._file_list.addItems([f"queued-{i}.png" for i in range(5)])
    converter.resize(*size)
    converter.show()
    settle(app)
    assert converter._content_scroll.viewport().rect().intersects(
        converter._file_list.rect().translated(
            converter._file_list.mapTo(converter._content_scroll.viewport(), QPoint()))
    )
    outer = converter._content_scroll.viewport()
    assert sum(outer.rect().contains(converter._file_list.visualItemRect(converter._file_list.item(i)).translated(
        converter._file_list.viewport().mapTo(outer, QPoint())))
        for i in range(converter._file_list.count())) >= 2
    converter._file_list.setFocus()
    settle(app)
    visible(converter, converter._file_list)
    viewport = converter._file_list.viewport().rect()
    assert sum(viewport.contains(converter._file_list.visualItemRect(converter._file_list.item(i)))
               for i in range(converter._file_list.count())) >= 2
    assert converter._file_list.mapTo(converter._content, QPoint()).y() < converter._grp_out.mapTo(
        converter._content, QPoint()).y()
    converter._file_list.item(0).setSelected(True)
    converter._file_list.item(1).setSelected(True)
    assert "2 selected" in converter._file_count_lbl.text()
    assert "2 selected" in converter.get_queue_status_text()
    converter._file_list.clearSelection()
    assert "selected" not in converter._file_count_lbl.text()


def test_keyboard_settings_file_actions_and_report_save(app, converter):
    converter.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    converter.resize(480, 400)
    converter.show()
    settle(app)
    converter._btn_add_files.setFocus()
    for control in controls(converter):
        if control is converter._btn_run:
            for _ in range(10):
                focused = app.focusWidget()
                if not converter._compare.isAncestorOf(focused):
                    break
                QTest.keyClick(focused, Qt.Key.Key_Tab)
        assert app.focusWidget() is control
        settle(app)
        visible(converter, control)
        QTest.keyClick(control, Qt.Key.Key_Tab)
    converter._btn_export_failures.setFocus()
    QTest.keyClick(converter._btn_export_failures, Qt.Key.Key_Backtab)
    assert app.focusWidget() is converter._btn_skip_failed
    converter._width_spin.setFocus()
    QTest.keyClick(converter._width_spin, Qt.Key.Key_Up)
    assert (converter._width_spin.value(), converter._height_spin.value()) == (61, 30)
    assert converter._preview_debounce.isActive()
    converter._preview_debounce.stop()
    converter._update_converted_preview()
    converter._fmt_combo.setFocus()
    QTest.keyClick(converter._fmt_combo, Qt.Key.Key_Down)
    assert converter._settings.get("last_converter_format") == converter._fmt_combo.currentData()[0]
    converter._suffix_edit.setFocus()
    QTest.keyClicks(converter._suffix_edit, "_converted")
    assert converter._settings.get("output_suffix") == "_converted"
    with patch("src.ui.converter_tool.QFileDialog.getExistingDirectory",
               return_value="build/converter-layout-tests") as folder:
        converter._btn_out_dir.setFocus()
        QTest.keyClick(converter._btn_out_dir, Qt.Key.Key_Space)
        folder.assert_called_once()
    assert converter._settings.get("converter_output_dir") == "build/converter-layout-tests"
    converter._preview_debounce.stop()
    report = Path("build/converter-layout-tests/report.json")
    with patch("src.ui.converter_tool.QFileDialog.getSaveFileName",
               return_value=(str(report), "JSON Report (*.json)")):
        converter._btn_export_failures.setFocus()
        QTest.keyClick(converter._btn_export_failures, Qt.Key.Key_Space)
    assert json.loads(report.read_text())["failures"] == converter._batch_failure_details
    with patch("src.ui.converter_tool.QFileDialog.getOpenFileNames",
               return_value=([], "")) as files:
        converter._btn_add_files.setFocus()
        QTest.keyClick(converter._btn_add_files, Qt.Key.Key_Space)
        files.assert_called_once()
    converter._file_list.setFocus()
    QTest.keyClick(converter._file_list, Qt.Key.Key_Delete)
    assert converter._file_list.count() == 0


def test_compact_dds_options_reveal_without_resetting_preferences(app, converter):
    converter.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    converter.resize(480, 400)
    converter.show()
    index = next(i for i in range(converter._fmt_combo.count())
                 if converter._fmt_combo.itemData(i)[0] == "DDS")
    converter._fmt_combo.setCurrentIndex(index)
    converter._preview_debounce.stop()
    settle(app)
    assert converter._dds_variant_combo.isVisible()
    converter._dds_variant_combo.setFocus()
    settle(app)
    visible(converter, converter._dds_variant_combo)
    assert converter._right_scroll.horizontalScrollBar().maximum() == 0
    QTest.keyClick(converter._dds_variant_combo, Qt.Key.Key_Down)
    assert converter._settings.get("last_converter_dds_variant") == converter._dds_variant_combo.currentData()
    saved = converter._dds_variant_combo.currentData()
    converter._preview_debounce.stop()
    converter.resize(2400, 1400)
    settle(app)
    converter.resize(480, 400)
    settle(app)
    visible(converter, converter._dds_variant_combo)
    assert converter._dds_variant_combo.currentData() == saved


def test_progress_preserves_manually_scrolled_viewport(app, converter):
    converter.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    converter.resize(480, 400)
    converter.show()
    settle(app)
    converter._file_list.setFocus()
    settle(app)
    visible(converter, converter._file_list)
    bar = converter._content_scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    settle(app)
    position = bar.value()
    assert position == bar.maximum()
    converter._batch_start_time = 0
    with patch("src.ui.converter_tool.time.monotonic", return_value=100):
        for current in (1, 50, 99):
            converter._on_progress(current, 100, "generated.png")
            settle(app)
            assert app.focusWidget() is converter._file_list
            assert bar.value() == position


@pytest.mark.parametrize("key", [Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_disclosure_keys_preserve_generated_preview_and_preferences(app, converter, key):
    converter.resize(480, 400)
    converter.show()
    converter._advanced_toggle.setChecked(False)
    converter._preview_debounce.stop()
    settle(app)
    before = (converter._current_preview_path, converter._preview_request_id,
              converter._width_spin.value(), converter._height_spin.value(),
              converter._compare._raw_after)
    assert "resize 60 × 30 px (aspect locked)" in converter._advanced_status.text()
    assert "not used for PNG" not in converter._advanced_status.text()
    assert "retained (not used for PNG)" in converter._advanced_status.toolTip()
    assert not converter._grp_resize.isVisible()
    assert converter._fmt_combo.isVisible()
    assert converter._btn_run.isVisible()
    converter._fmt_combo.setFocus()
    QTest.keyClick(converter._fmt_combo, Qt.Key.Key_Tab)
    assert app.focusWidget() is converter._advanced_toggle
    with patch.object(converter._settings, "set") as write:
        QTest.keyClick(converter._advanced_toggle, key)
        settle(app)
        assert converter._grp_resize.isVisible()
        assert converter._grp_encoding.isVisible()
        assert converter._advanced_toggle.accessibleName().startswith("Hide")
        QTest.keyClick(converter._advanced_toggle, key)
        settle(app)
        assert not converter._grp_resize.isVisible()
        assert converter._advanced_toggle.accessibleName().startswith("Show")
        QTest.keyClick(converter._advanced_toggle, Qt.Key.Key_Tab)
        assert app.focusWidget() is converter._btn_retry_failed
        converter.resize(640, 480)
        settle(app)
        write.assert_not_called()
    assert not converter._preview_debounce.isActive()
    assert before == (converter._current_preview_path, converter._preview_request_id,
                      converter._width_spin.value(), converter._height_spin.value(),
                      converter._compare._raw_after)


def test_default_png_advanced_tab_starts_at_dds_array_layer(app, converter):
    converter._advanced_toggle.setChecked(False)
    converter._preview_debounce.stop()
    converter.resize(900, 700)
    converter.show()
    settle(app)
    assert converter._fmt_combo.currentData()[0] == "PNG"

    converter._advanced_toggle.setFocus()
    QTest.keyClick(converter._advanced_toggle, Qt.Key.Key_Space)
    settle(app)
    QTest.keyClick(converter._advanced_toggle, Qt.Key.Key_Tab)
    assert app.focusWidget() is converter._dds_array_layer_check

    QTest.keyClick(converter._dds_array_layer_check, Qt.Key.Key_Backtab)
    assert app.focusWidget() is converter._advanced_toggle


def test_saved_options_initially_collapsed_and_format_aware(app, converter):
    settings = converter._settings
    settings.set("last_converter_format", "JPEG")
    settings.set("last_converter_quality", 73)
    settings.set("last_converter_dds_variant", "rgba")
    settings.set("converter_keep_metadata", True)
    with patch.object(settings, "set") as write:
        restored = ConverterTab(settings)
        restored.resize(480, 400)
        restored.show()
        settle(app)
        write.assert_not_called()
    try:
        assert not restored._advanced_toggle.isChecked()
        assert not restored._grp_encoding.isVisible()
        assert not restored._grp_resize.isVisible()
        assert restored._fmt_combo.currentData()[0] == "JPEG"
        summary = restored._advanced_status.text()
        assert restored._next_step_lbl.isHidden()
        assert not restored._next_step_lbl.text()
        assert restored._session_status_lbl.isHidden()
        assert not restored._session_status_lbl.text()
        assert "quality 73;" in summary
        assert "preserve supported metadata" in summary
        assert "resize off (original dimensions)" in summary
        assert "not used for JPEG" not in summary
        assert "retained (not used for JPEG)" in restored._advanced_status.toolTip()
        assert "retained (not used for JPEG)" in restored._advanced_status.accessibleDescription()
        assert "retained (not used for JPEG)" in restored._advanced_toggle.accessibleDescription()
        restored._advanced_toggle.setChecked(True)
        restored._keep_metadata_check.setChecked(False)
        assert "metadata not copied" in restored._advanced_status.text()
        restored._dds_variant_combo.setCurrentIndex(restored._dds_variant_combo.findData("rgb"))
        dds_index = next(i for i in range(restored._fmt_combo.count())
                         if restored._fmt_combo.itemData(i)[0] == "DDS")
        restored._fmt_combo.setCurrentIndex(dds_index)
        restored._preview_debounce.stop()
        assert "quality" not in restored._advanced_status.text()
        assert "quality 73 retained (not used for DDS)" in restored._advanced_status.toolTip()
        restored._keep_metadata_check.setChecked(True)
        assert "metadata enabled, retained (not supported for DDS)" in restored._advanced_status.text()
        assert restored._dds_variant_combo.isVisible()
        restored._dds_variant_combo.setFocus()
        settle(app)
        restored._advanced_toggle.setChecked(False)
        settle(app)
        assert app.focusWidget() is restored._advanced_toggle
        assert restored._dds_variant_combo.currentData() == "rgb"
        assert restored._quality_spin.value() == 73
        assert not restored._dds_variant_combo.isVisible()
        visible(restored, restored._advanced_toggle)
        assert "enabled settings still apply" in restored._advanced_toggle.accessibleDescription()
        gif_index = next(i for i in range(restored._fmt_combo.count())
                         if restored._fmt_combo.itemData(i)[0] == "GIF")
        restored._fmt_combo.setCurrentIndex(gif_index)
        restored._preview_debounce.stop()
        assert "GIF Builder uses its own settings" in restored._advanced_status.text()
    finally:
        restored.close()
        sip.delete(restored)
        app.processEvents()


@pytest.mark.parametrize("fmt,quality_active,metadata_supported,encoding_count", [
    ("PNG", False, True, 0),
    ("JPEG", True, True, 1),
    ("WEBP", True, True, 1),
    ("AVIF", True, True, 1),
    ("JPEG2000", True, False, 1),
    ("DDS", False, False, 1),
    ("TIFF", False, True, 0),
    ("BMP", False, False, 0),
    ("GIF", False, False, 0),
])
def test_disclosure_counts_only_current_format_processors(
        app, converter, fmt, quality_active, metadata_supported, encoding_count):
    converter._resize_check.setChecked(False)
    converter._keep_metadata_check.setChecked(False)
    converter._quality_spin.setValue(73)
    converter._dds_variant_combo.setCurrentIndex(
        converter._dds_variant_combo.findData("rgba"))
    index = next(i for i in range(converter._fmt_combo.count())
                 if converter._fmt_combo.itemData(i)[0] == fmt)
    converter._fmt_combo.setCurrentIndex(index)
    converter._preview_debounce.stop()
    converter._advanced_toggle.setChecked(False)
    assert converter._quality_spin.isEnabled() is quality_active
    assert not converter._width_spin.isEnabled()
    assert not converter._height_spin.isEnabled()
    assert not converter._lock_aspect_check.isEnabled()
    assert converter._dds_variant_combo.isHidden() is (fmt != "DDS")
    saved = (converter._quality_spin.value(), converter._dds_variant_combo.currentData())
    for resize in (False, True):
        for metadata in (False, True):
            converter._resize_check.setChecked(resize)
            converter._keep_metadata_check.setChecked(metadata)
            converter._preview_debounce.stop()
            count = 0 if fmt == "GIF" else (
                encoding_count + int(resize) + int(metadata and metadata_supported))
            assert converter._advanced_toggle.text() == (
                "▶  Advanced" + (f" · {count} on" if count else ""))
            assert converter._width_spin.isEnabled() is resize
            assert converter._height_spin.isEnabled() is resize
            assert converter._lock_aspect_check.isEnabled() is resize
            assert saved == (converter._quality_spin.value(),
                             converter._dds_variant_combo.currentData())
            converter._advanced_toggle.setChecked(True)
            assert converter._advanced_toggle.text() == (
                "▼  Advanced" + (f" · {count} on" if count else ""))
            converter._advanced_toggle.setChecked(False)


def test_metadata_toggle_refreshes_preview_with_current_setting(converter):
    converter._keep_metadata_check.setChecked(False)
    converter._preview_debounce.stop()
    converter._keep_metadata_check.setChecked(True)
    assert converter._preview_debounce.isActive()
    converter._preview_debounce.stop()
    converter._update_converted_preview()
    assert ImmediatePreview.last_created._keep_metadata


@pytest.mark.parametrize("resize_enabled", [False, True], ids=["basic", "retained-resize"])
def test_collapsed_run_exports_generated_image_with_retained_options(
        app, converter, resize_enabled):
    class ImmediateWorker(ConverterWorker):
        def start(self):
            self.run()

    converter._resize_check.setChecked(resize_enabled)
    converter._advanced_toggle.setChecked(False)
    converter._out_dir_edit.setText("build/converter-layout-tests/output")
    converter._suffix_edit.setText("_converted")
    converter._preview_debounce.stop()
    converter.resize(480, 400)
    converter.show()
    settle(app)
    with patch("src.ui.converter_tool.ConverterWorker", ImmediateWorker), \
            patch.object(converter, "_offer_delete_originals"), \
            patch.object(converter, "_refresh_preview"):
        converter._btn_run.setFocus()
        settle(app)
        visible(converter, converter._btn_run)
        QTest.keyClick(converter._btn_run, Qt.Key.Key_Space)
    assert converter._btn_run.isEnabled()
    assert converter._progress.value() == 100
    with Image.open("build/converter-layout-tests/output/generated_converted.png") as output:
        assert output.size == ((60, 30) if resize_enabled else (80, 40))
        assert output.getpixel((0, 0))[3] == 120
    assert not converter._advanced_toggle.isChecked()
    assert not converter._grp_resize.isVisible()


@pytest.mark.parametrize(
    ("extension", "check_name", "spin_name", "reason"),
    [
        ("tim", "_tim_palette_check", "_tim_palette_spin", "TIM palette"),
        ("dds", "_dds_array_layer_check", "_dds_array_layer_spin", "DDS layer"),
    ],
)
def test_explicit_input_selection_disables_stale_preview_and_recovers(
        app, converter, extension, check_name, spin_name, reason):
    source = Path(f"build/converter-layout-tests/input.{extension}")
    source.write_bytes(b"fixture")
    check = getattr(converter, check_name)
    spin = getattr(converter, spin_name)
    check.setChecked(False)
    with patch("src.ui.converter_tool._ConverterPreviewLoader") as loader, \
            patch.object(converter, "_on_preview_ready") as ready:
        converter._file_list.addItem(str(source))
        converter._file_list.setCurrentRow(converter._file_list.count() - 1)
        old_request = converter._preview_request_id
        assert loader.call_count == 1
        check.setChecked(True)
        assert spin.isEnabled()
        assert converter._preview_loader is None
        assert "Preview unavailable" in converter._output_info_lbl.text()
        assert reason in converter._output_info_lbl.text()
        converter._on_preview_ready_if_current(
            old_request, str(source), QImage(), QImage(), "", ""
        )
        ready.assert_not_called()
        spin.setValue(1)
        assert loader.call_count == 1
        check.setChecked(False)
        assert not spin.isEnabled()
        assert loader.call_count == 2
        converter._file_list.setCurrentRow(0)
        check.setChecked(True)
        assert converter._current_preview_path.endswith("generated.png")
        assert loader.call_count == 3


def test_ui_passes_selected_tim_palette_to_batch(app, converter):
    source = Path("build/converter-layout-tests/input.tim")
    palette = [0x001F] * 16 + [0x03E0] * 16
    source.write_bytes(
        struct.pack("<II", 0x10, 8)
        + struct.pack("<IHHHH", 76, 0, 0, 16, 2)
        + struct.pack("<32H", *palette)
        + struct.pack("<IHHHH", 14, 0, 0, 1, 1)
        + b"\0\0"
    )
    converter._file_list.clear()
    converter._file_list.addItem(str(source))
    converter._file_list.setCurrentRow(0)
    assert not converter._tim_palette_check.isChecked()
    assert "every TIM input" in converter._tim_palette_check.accessibleDescription()
    converter._tim_palette_check.setChecked(True)
    converter._tim_palette_spin.setValue(1)
    assert "TIM input palette 1" in converter._advanced_status.text()
    converter._resize_check.setChecked(False)
    converter._out_dir_edit.setText("build/converter-layout-tests/output")

    class ImmediateWorker(ConverterWorker):
        def start(self):
            self.run()

    with patch("src.ui.converter_tool.ConverterWorker", ImmediateWorker), \
            patch.object(converter, "_offer_delete_originals"):
        converter._run()
    with Image.open("build/converter-layout-tests/output/input.png") as image:
        assert image.getpixel((0, 0)) == (0, 248, 0, 255)


@pytest.mark.parametrize(
    ("dds_selected", "tim_selected"),
    [(True, False), (False, True), (True, True)],
)
def test_gif_builder_blocks_explicit_input_selections(
        app, converter, dds_selected, tim_selected):
    gif_index = next(i for i in range(converter._fmt_combo.count())
                     if converter._fmt_combo.itemData(i)[0] == "GIF")
    converter._fmt_combo.setCurrentIndex(gif_index)
    converter._dds_array_layer_check.setChecked(dds_selected)
    converter._tim_palette_check.setChecked(tim_selected)
    converter._advanced_toggle.setChecked(False)
    assert "disable them" in converter._advanced_status.text()

    with patch("src.ui.converter_tool.QMessageBox.warning") as warning, \
            patch.object(converter, "_open_gif_builder") as open_builder:
        converter._run()
        open_builder.assert_not_called()
        message = warning.call_args.args[2]
        assert ("DDS array layer" in message) is dds_selected
        assert ("TIM palette" in message) is tim_selected
        assert "Disable" in message
        converter._dds_array_layer_check.setChecked(False)
        converter._tim_palette_check.setChecked(False)
        assert "GIF Builder uses its own settings" in converter._advanced_status.text()
        converter._run()
        open_builder.assert_called_once_with(["build/converter-layout-tests/generated.png"])


@pytest.mark.parametrize("theme", [DEFAULT_THEME, LIGHT_THEME], ids=["dark", "light"])
def test_compact_collapsed_disclosure_wraps_and_is_keyboard_reachable(app, converter, theme):
    converter._advanced_toggle.setChecked(False)
    converter.setStyleSheet(build_stylesheet(theme) + "\nQWidget { font-size: 32px; }")
    converter.resize(480, 400)
    converter.show()
    settle(app)
    for scroll in (converter._content_scroll, converter._left_scroll, converter._right_scroll):
        assert scroll.horizontalScrollBar().maximum() == 0
    for label in (converter._advanced_hint, converter._advanced_status):
        assert label.wordWrap()
        assert label.height() >= label.heightForWidth(label.width())
    for control in (converter._fmt_combo, converter._advanced_toggle, converter._btn_run):
        control.setFocus()
        settle(app)
        assert app.focusWidget() is control
        visible(converter, control)
    assert converter._lbl_fmt.buddy() is converter._fmt_combo
    assert converter._fmt_combo.accessibleName() == "Output format"


@pytest.mark.parametrize("attribute", ["_advanced_hint", "_advanced_status"])
def test_disclosure_guidance_shrinks_after_widening_and_shorter_text(app, converter, attribute):
    converter.setStyleSheet(build_stylesheet() + "\nQWidget { font-size: 32px; }")
    label = getattr(converter, attribute)
    label.setText("Wrapped guidance must remain readable. " * 20)
    label.setFixedWidth(160)
    converter._reflow_controls()
    narrow_height = label.minimumHeight()
    label.setFixedWidth(800)
    converter._reflow_controls()
    wide_height = label.minimumHeight()
    assert 0 < wide_height < narrow_height
    label.setText("Short")
    converter._reflow_controls()
    short_height = label.minimumHeight()
    assert 0 < short_height < wide_height
    label.setMinimumHeight(0)
    assert short_height == label.heightForWidth(label.width())
