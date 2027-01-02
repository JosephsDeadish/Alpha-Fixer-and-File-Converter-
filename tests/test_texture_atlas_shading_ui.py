import copy
import hashlib
import json
from time import monotonic
from unittest.mock import patch

import pytest
from tests.test_texture_atlas_ui import _wait_for_project_save
from PIL import Image
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, Qt, QTimer
from PyQt6.QtGui import QHelpEvent, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QToolTip

from src.core.settings_manager import SettingsManager
from src.core.atlas_document import TileDocument
from src.core.texture_atlas import load_project, save_project
from src.core.texture_atlas_shading_layers import materialize_shading_layers
from src.ui.texture_atlas_builder import TextureAtlasBuilder, _render_atlas
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


def _wait_for_export(builder):
    for _ in range(500):
        if builder._export_worker is None:
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for atlas export")


def _wait_for_large_shading_preview(builder):
    for _ in range(12000):
        worker = builder._large_shading_preview_worker
        if worker is None and not builder._large_shading_preview_timer.isActive():
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for large tiled shading preview")


@pytest.fixture
def builder(tmp_path):
    app = QApplication.instance() or QApplication([])
    with patch("src.core.settings_manager._settings_ini_path", return_value=str(tmp_path / "settings.ini")):
        settings = SettingsManager()
    widget = TextureAtlasBuilder(settings)
    widget._recovery_path = tmp_path / "recovery.atlas.json"
    widget._load_atlas(str(tmp_path / "atlas.png"), Image.new("RGBA", (4, 2), (100, 100, 100, 123)))
    widget._regions = [
        {"name": "island", "x": 0, "y": 0, "width": 3, "height": 2, "locked": False},
        {"name": "locked", "x": 1, "y": 0, "width": 1, "height": 1, "locked": True},
    ]
    widget._selected = 0
    widget._reset_history()
    yield widget
    widget.close()
    _wait_for_project_save(widget)
    sip.delete(widget)
    settings.sync()
    sip.delete(settings._qs)
    app.processEvents()


def rendered(builder):
    with _render_atlas(builder._working_image, builder._regions,
                       builder._detail_layers, builder._shading_layers) as image:
        return image.copy()


def test_public_8k_bounded_material_edit_preserves_locks_and_alpha(builder, tmp_path):
    source = tmp_path / "material-8k.png"
    with Image.new("RGBA", (8192, 8192), (80, 90, 100, 123)) as image:
        image.putpixel((256, 256), (11, 12, 13, 0))
        image.save(source)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(source), "Images")), \
            patch.object(builder, "_confirm_replace_open_atlas", return_value=True):
        builder._open_atlas()

    builder._regions = [
        {"name": "editable", "x": 250, "y": 250, "width": 16, "height": 16,
         "locked": False},
        {"name": "protected", "x": 252, "y": 252, "width": 2, "height": 2,
         "locked": True},
    ]
    builder._selected = 0
    builder._refresh_region_list()
    builder._material_scope.setCurrentIndex(
        builder._material_scope.findData("selected")
    )
    builder._material_shading.setChecked(False)
    builder._material = Image.new("RGBA", (2, 2), (220, 40, 30, 255))
    builder._update_material_action_state()
    assert builder._btn_apply_material.isEnabled()
    with patch.object(builder, "_show_error") as show_error:
        builder._btn_apply_material.click()
        for _ in range(12000):
            if not builder._material_workers:
                break
            QTest.qWait(10)
        else:
            pytest.fail("Timed out waiting for tiled material application")
    show_error.assert_not_called()
    assert isinstance(builder._working_image, TileDocument)
    assert builder._working_image.getpixel((251, 251)) == (220, 40, 30, 123)
    assert builder._working_image.getpixel((252, 252)) == (80, 90, 100, 123)
    assert builder._working_image.getpixel((256, 256)) == (11, 12, 13, 0)
    builder.undo()
    assert builder._working_image.getpixel((251, 251)) == (80, 90, 100, 123)
    builder.redo()
    assert builder._working_image.getpixel((251, 251)) == (220, 40, 30, 123)


def test_shading_page_actions_and_depth_disclosure_preserve_edits(builder):
    builder._inspector.setCurrentIndex(builder._shading_tab_index)
    page = builder._inspector.currentWidget()
    assert page.isAncestorOf(builder._shading_list)
    assert page.isAncestorOf(builder._shading_add)
    assert page.isAncestorOf(builder._shading_strength)
    assert page.isAncestorOf(builder._depth_size)
    builder._shading_add.click()
    assert len(builder._shading_layers) == 1
    builder._shading_strength.setValue(73)
    depth = builder._depth_size.parentWidget()
    assert not depth.isVisibleTo(page)
    builder._depth_settings_toggle.click()
    assert depth.isVisibleTo(page)
    builder._depth_settings_toggle.click()
    assert not depth.isVisibleTo(page)
    assert builder._shading_layers[0]["strength"] == 73
    builder.undo()
    assert builder._shading_layers[0]["strength"] != 73


def test_public_8k_builder_import_save_reopen_and_export(builder, tmp_path):
    """Verify normal 8K import, tiled color shading, persistence and export."""
    from src.ui import texture_atlas_builder as module

    source = tmp_path / "synthetic.png"
    with Image.new("RGBA", (8192, 8192), (80, 90, 100, 123)) as image:
        image.putpixel((256, 256), (11, 12, 13, 0))
        image.save(source)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(source), "Images")), \
            patch.object(builder, "_confirm_replace_open_atlas", return_value=True):
        builder._open_atlas()
    assert isinstance(builder._working_image, TileDocument)
    assert builder._working_image.size == (8192, 8192)
    assert builder._large_document_mode
    assert "resource-free color shading" in builder._status.text()
    assert "workspace editing remain disabled" in builder._status.text()
    builder._material = Image.new("RGBA", (2, 2), (220, 40, 30, 255))
    builder._regions = [
        {"name": "unlocked", "x": 0, "y": 0, "width": 8192, "height": 8192,
         "locked": False},
        {"name": "protected", "x": 512, "y": 512, "width": 2, "height": 2,
         "locked": True},
    ]
    builder._selected = 0
    builder._material_scope.setCurrentIndex(
        builder._material_scope.findData("selected")
    )
    builder._update_material_action_state()
    assert not builder._btn_apply_material.isEnabled()
    assert "4,000,000-pixel" in builder._btn_apply_material.toolTip()
    assert not builder._inspector.isTabEnabled(builder._tiling_tab_index)
    assert not builder._inspector.isTabEnabled(builder._workspace_tab_index)
    assert not builder._inspector.isTabEnabled(builder._details_tab_index)
    assert builder._inspector.isTabEnabled(builder._shading_tab_index)
    assert not builder._inspector.isTabEnabled(builder._brush_tab_index)
    builder._reset_history()
    builder._selected = 0
    builder._refresh_region_list()
    builder._region_name.setText("full UV atlas")
    builder._commit_region_fields()
    assert builder._regions[0]["name"] == "full UV atlas"
    builder.undo()
    assert builder._regions[0]["name"] == "unlocked"
    builder.redo()
    assert builder._regions[0]["name"] == "full UV atlas"

    timer_gaps = []
    last_tick = [monotonic()]
    heartbeat = QTimer()
    heartbeat.setInterval(10)

    def record_heartbeat():
        now = monotonic()
        timer_gaps.append(now - last_tick[0])
        last_tick[0] = now

    heartbeat.timeout.connect(record_heartbeat)
    heartbeat.start()
    stage_durations = []
    started = monotonic()
    builder._inspector.setCurrentIndex(builder._shading_tab_index)
    stage_durations.append(("select shading tab", monotonic() - started))
    started = monotonic()
    builder._shading_add.click()
    stage_durations.append(("add layer", monotonic() - started))
    started = monotonic()
    builder._shading_strength.setValue(100)
    stage_durations.append(("change shading", monotonic() - started))
    builder._autosave_timer.stop()
    _wait_for_large_shading_preview(builder)
    heartbeat.stop()
    assert timer_gaps and max(timer_gaps) < 2.0, stage_durations
    assert builder._shading_layers[0]["strength"] == 100
    assert builder._working_image.getpixel((256, 256)) == (11, 12, 13, 0)
    assert builder._working_image.getpixel((512, 512)) == (80, 90, 100, 123)
    builder.undo()
    assert builder._shading_layers[0]["strength"] == 30
    _wait_for_large_shading_preview(builder)
    builder.redo()
    assert builder._shading_layers[0]["strength"] == 100
    _wait_for_large_shading_preview(builder)
    builder._shading_strength.setValue(99)
    builder._large_shading_preview_timer.stop()
    builder._start_large_shading_preview()
    assert builder._large_shading_preview_worker is not None
    builder._shading_cancel_preview.click()
    _wait_for_large_shading_preview(builder)
    assert "preview cancelled" in builder._status.text().lower()
    assert builder._large_shading_preview_displayed
    assert builder._canvas._pixmap_item is not None
    builder._shading_strength.setValue(100)
    _wait_for_large_shading_preview(builder)

    def digest(image):
        result = hashlib.sha256()
        for top in range(0, 8192, 256):
            with image.crop((0, top, 8192, top + 256)) as band:
                result.update(band.tobytes())
        return result.digest()

    source_digest = digest(builder._working_image)
    with _render_atlas(
            builder._working_image, builder._regions,
            builder._detail_layers, builder._shading_layers) as composite:
        expected = digest(composite)
        expected_preview, owns_preview = module._atlas_canvas_preview(composite)
        try:
            expected_display = module._pil_to_pixmap(expected_preview).toImage()
            expected_display = expected_display.convertToFormat(
                QImage.Format.Format_RGBA8888,
            )
            displayed = builder._canvas._pixmap_item.pixmap().toImage()
            displayed = displayed.convertToFormat(QImage.Format.Format_RGBA8888)
            assert (displayed.width(), displayed.height()) == (
                expected_preview.width, expected_preview.height,
            )
            actual_bytes = bytes(
                displayed.constBits().asstring(displayed.sizeInBytes())
            )
            expected_bytes = bytes(
                expected_display.constBits().asstring(expected_display.sizeInBytes())
            )
            assert hashlib.sha256(actual_bytes).digest() == hashlib.sha256(
                expected_bytes,
            ).digest()
        finally:
            if owns_preview:
                expected_preview.close()
    assert builder._large_shading_preview_displayed
    assert builder._status.text() == "Tiled shading preview updated."
    project = tmp_path / "public.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog_impl(template=False)
    _wait_for_project_save(builder)
    assert project.is_file()
    builder._autosave_timer.stop()
    assert builder._autosave()
    _wait_for_project_save(builder)
    assert builder._load_project(str(builder._recovery_path))
    assert digest(builder._working_image) == source_digest
    assert builder._load_project(str(project))
    _wait_for_large_shading_preview(builder)
    with _render_atlas(
            builder._working_image, builder._regions,
            builder._detail_layers, builder._shading_layers) as reopened:
        assert digest(reopened) == expected

    export = tmp_path / "public.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(export), "")):
        builder._save_reconstruction()
    for _ in range(12000):
        if builder._export_worker is None:
            break
        QTest.qWait(10)
    else:
        pytest.fail("Timed out waiting for public 8K export")
    assert export.is_file(), builder._status.text()
    with Image.open(export) as output:
        assert output.size == (8192, 8192)
        assert digest(output) == expected


def test_inspector_preview_export_history_recovery_and_legacy(builder, tmp_path):
    before = builder._working_image.tobytes()
    builder._inspector.setCurrentIndex(builder._shading_tab_index)
    builder._shading_add.setFocus()
    QTest.keyClick(builder._shading_add, Qt.Key.Key_Space)
    builder._shading_capture_region()
    builder._shading_strength.setValue(100)
    with rendered(builder) as result:
        assert result.getpixel((0, 0)) == (255, 255, 255, 123)
        assert result.getpixel((1, 0)) == (100, 100, 100, 123)
        assert result.getpixel((3, 0)) == (100, 100, 100, 123)
        expected = result.tobytes()
    assert builder._working_image.tobytes() == before
    assert builder._canvas._pixmap_item.pixmap().toImage().pixelColor(0, 0).red() == 255
    path = tmp_path / "export.png"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(path), "")):
        builder._save_reconstruction()
    _wait_for_export(builder)
    with Image.open(path) as output:
        assert output.tobytes() == expected

    builder._shading_visible.setChecked(False)
    with rendered(builder) as hidden:
        assert hidden.tobytes() == before
    builder.undo()
    with rendered(builder) as restored:
        assert restored.tobytes() == expected
    builder.redo()
    assert not builder._shading_layers[0]["visible"]
    builder.undo()

    project = tmp_path / "project.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._autosave()
    _wait_for_project_save(builder)
    builder._shading_remove.click()
    assert builder._load_project(str(project))
    with rendered(builder) as loaded:
        assert loaded.tobytes() == expected
    builder._shading_remove.click()
    with patch("src.ui.texture_atlas_builder.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
        builder._recover()
    with rendered(builder) as recovered:
        assert recovered.tobytes() == expected

    legacy = json.loads(project.read_text())
    del legacy["settings"]["shading_layers"]
    legacy_path = tmp_path / "legacy.atlas.json"
    legacy_path.write_text(json.dumps(legacy))
    assert builder._load_project(str(legacy_path))
    assert builder._shading_layers == []


def test_profile_edit_resize_and_invalid_mask_fail_closed(builder, tmp_path):
    builder._shading_apply_profile.click()
    assert len(builder._shading_layers) == 2
    builder._shading_list.setCurrentRow(0)
    builder._shading_capture_region()
    original = copy.deepcopy(builder._shading_layers)
    builder._resize_atlas_to_size((8, 4))
    assert builder._working_image.size == (8, 4)
    assert builder._shading_layers[0]["mask"] != original[0]["mask"]
    with rendered(builder) as image:
        assert image.getpixel((2, 0)) == (100, 100, 100, 123)
        assert image.getpixel((6, 0)) == (100, 100, 100, 123)
        assert image.getpixel((0, 0)) != (100, 100, 100, 123)
        with image.getchannel("A") as alpha:
            assert alpha.getextrema() == (123, 123)
    builder.undo()
    assert builder._working_image.size == (4, 2)
    assert builder._shading_layers == original
    builder.redo()
    assert builder._working_image.size == (8, 4)

    project = tmp_path / "invalid.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName", return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    data = json.loads(project.read_text())
    data["settings"]["shading_layers"][0]["mask"] = "invalid"
    project.write_text(json.dumps(data))
    state = copy.deepcopy(builder._shading_layers)
    with patch.object(builder, "_show_error"):
        assert not builder._load_project(str(project))
    assert builder._shading_layers == state
    assert builder._working_image.size == (8, 4)


def test_depth_lighting_controls_render_save_and_reopen(builder, tmp_path):
    builder._shading_add.click()
    depth_path = tmp_path / "depth.png"
    with Image.new("L", (4, 2)) as depth:
        for x, value in enumerate((0, 64, 128, 255)):
            for y in range(depth.height):
                depth.putpixel((x, y), value)
        depth.save(depth_path)
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
        return_value=(str(depth_path), ""),
    ):
        builder._shading_load_depth.click()
    layer = builder._shading_layers[0]
    assert layer["depth_map"]
    assert builder._shading_azimuth.isEnabled()
    builder._shading_strength.setValue(100)
    builder._shading_elevation.setValue(30)
    builder._shading_ambient.setValue(0)
    builder._shading_azimuth.setValue(0)
    with rendered(builder) as from_right:
        right_pixels = from_right.tobytes()
        assert from_right.getpixel((0, 0)) != builder._working_image.getpixel((0, 0))
        assert from_right.getpixel((1, 0)) == builder._working_image.getpixel((1, 0))
        assert from_right.getpixel((3, 0)) == builder._working_image.getpixel((3, 0))
    builder._shading_azimuth.setValue(180)
    with rendered(builder) as from_left:
        assert from_left.tobytes() != right_pixels
        with from_left.getchannel("A") as alpha:
            with builder._working_image.getchannel("A") as original_alpha:
                assert alpha.tobytes() == original_alpha.tobytes()

    project = tmp_path / "depth-project.atlas.json"
    with patch(
        "src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
        return_value=(str(project), ""),
    ):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    expected = rendered(builder)
    expected_bytes = expected.tobytes()
    expected.close()
    builder._shading_remove.click()
    assert builder._load_project(str(project))
    assert builder._shading_layers[0]["depth_map"] == layer["depth_map"]
    with rendered(builder) as reopened:
        assert reopened.tobytes() == expected_bytes


def test_pointer_depth_stroke_protection_history_project_and_map_exports(builder, tmp_path):
    source = Image.new("RGBA", (64, 64), (100, 100, 100, 123))
    source.putpixel((32, 30), (10, 20, 30, 0))
    builder._load_atlas(str(tmp_path / "source.png"), source)
    builder._regions = [
        {"name": "surface", "x": 0, "y": 0, "width": 64, "height": 64, "locked": False},
        {"name": "protected", "x": 30, "y": 30, "width": 2, "height": 2, "locked": True},
    ]
    builder._selected = 0
    builder._reset_history()
    builder.resize(1200, 800)
    builder.show()
    builder._inspector.setCurrentIndex(builder._shading_tab_index)
    builder._shading_add.click()
    builder._shading_create_depth.click()
    builder._shading_strength.setValue(100)
    builder._shading_elevation.setValue(30)
    builder._shading_ambient.setValue(0)
    builder._depth_size.setValue(12)
    builder._depth_strength.setValue(80)
    builder._depth_paint.setChecked(True)
    builder._depth_preview.setChecked(True)
    QApplication.processEvents()
    assert builder._canvas._brush_enabled
    start = builder._canvas.mapFromScene(24, 30)
    end = builder._canvas.mapFromScene(40, 30)
    QTest.mousePress(builder._canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(builder._canvas.viewport(), end, delay=10)
    QTest.mouseRelease(builder._canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    QApplication.processEvents()
    layer = copy.deepcopy(builder._shading_layers[0])
    with materialize_shading_layers([layer], (64, 64)) as mapped:
        depth = mapped[0]["depth_map"]
        assert depth.getpixel((25, 30)) == 208
        assert depth.getpixel((30, 30)) == 128
        assert depth.getpixel((32, 30)) == 128
        assert depth.getpixel((10, 10)) == 128
        depth_bytes = depth.tobytes()
    preview = builder._canvas._pixmap_item.pixmap().toImage()
    assert preview.pixelColor(25, 30).red() == pytest.approx(208, abs=1)
    assert preview.pixelColor(30, 30).red() == pytest.approx(128, abs=1)
    assert preview.pixelColor(32, 30).alpha() == 0
    builder._depth_preview.setChecked(False)
    with rendered(builder) as result:
        assert result.getpixel((30, 30)) == (100, 100, 100, 123)
        assert result.getpixel((32, 30)) == (10, 20, 30, 0)
        assert result.tobytes() != builder._working_image.tobytes()

    builder.undo()
    with materialize_shading_layers(builder._shading_layers, (64, 64)) as layers:
        assert layers[0]["depth_map"].getpixel((25, 30)) == 128
    builder.redo()
    assert builder._shading_layers[0]["depth_map"] == layer["depth_map"]

    for normal in (False, True):
        destination = tmp_path / ("normal.png" if normal else "height.png")
        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(destination), "")):
            builder._shading_export_depth(normal)
        with Image.open(destination) as exported:
            assert exported.size == (64, 64)
            assert exported.getchannel("A").tobytes() == builder._working_image.getchannel("A").tobytes()
            if normal:
                assert exported.mode == "RGBA"
                assert exported.getpixel((10, 10)) == (128, 128, 255, 123)
            else:
                assert exported.mode == "LA"
                assert exported.getchannel("L").tobytes() == depth_bytes
        with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
                   return_value=(str(destination), "")), \
                patch("src.ui.texture_atlas_builder.QMessageBox.warning") as warning:
            builder._shading_export_depth(normal)
            warning.assert_called_once()

    project = tmp_path / "painted.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    builder._shading_remove.click()
    assert builder._load_project(str(project))
    assert builder._shading_layers[0]["depth_map"] == layer["depth_map"]


def test_depth_history_bytes_participate_in_history_limit(builder):
    builder._shading_add.click()
    builder._shading_create_depth.click()
    assert len(builder._shading_layers[0]["depth_map"]) > 64
    with patch("src.ui.texture_atlas_builder.MAX_ATLAS_PIXELS", 25):
        for value in (10, 20, 30):
            builder._shading_strength.setValue(value)
    assert len(builder._history) == 2
    assert len(builder._history_shading) == 2
    assert builder._history_index == 1
    builder.undo()
    assert builder._shading_layers[0]["strength"] == 20


def test_suggest_depth_is_explicit_masked_and_undoable(builder):
    builder._working_image.putpixel((0, 0), (40, 40, 40, 123))
    builder._working_image.putpixel((1, 0), (230, 230, 230, 123))
    builder._working_image.putpixel((2, 0), (220, 220, 220, 0))
    builder._shading_add.click()
    builder._shading_suggest_depth.click()
    assert "suggestion" in builder._status.text().lower()
    assert not builder._shading_suggest_depth.isEnabled()
    with materialize_shading_layers(builder._shading_layers, (4, 2)) as layers:
        depth = layers[0]["depth_map"]
        assert depth.getpixel((0, 0)) == 40
        assert depth.getpixel((1, 0)) == 128
        assert depth.getpixel((2, 0)) == 128
        assert depth.getpixel((3, 0)) == 128
    builder.undo()
    assert builder._shading_layers[0].get("depth_map") is None
    builder.redo()
    assert builder._shading_layers[0]["depth_map"]


def test_suggest_depth_reports_failed_project_validation(builder):
    builder._shading_add.click()
    before = copy.deepcopy(builder._shading_layers)
    with patch("src.ui.texture_atlas_builder.validate_shading_layers",
               side_effect=ValueError("budget exceeded")):
        builder._shading_suggest_depth.click()
    assert builder._shading_layers == before
    assert "budget exceeded" in builder._status.text()
    assert "suggestion added" not in builder._status.text().lower()


def test_shading_tooltips_cycle_and_follow_mode_switches(builder):
    class Settings:
        mode = "Normal"

        def get(self, key, default=None):
            return self.mode if key == "tooltip_mode" else default

    settings = Settings()
    manager = TooltipManager(settings)
    builder.register_tooltips(manager)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        for widget, key in builder._shading_tooltips:
            if widget is builder._shading_list.viewport():
                continue
            mode_first = []
            for mode in ("Normal", "Beginner", "No Filter 🤬"):
                settings.mode = mode
                variants = _MODE_TIPS[mode][0][key]
                manager._last_shown_key = None
                manager._cycle[key] = 0
                assert manager.eventFilter(widget, event)
                first = show.call_args.args[1]
                manager._last_shown_key = None
                assert manager.eventFilter(widget, event)
                assert show.call_args.args[1] == variants[1] != first
                mode_first.append(first)
            assert len(set(mode_first)) == 3


def test_layer_controls_reorder_color_blend_and_locked_region(builder):
    builder._shading_add.click()
    builder._shading_kind.setCurrentIndex(builder._shading_kind.findData("shadow"))
    builder._shading_add.click()
    builder._shading_strength.setValue(70)
    builder._shading_opacity.setValue(45)
    builder._shading_blend.setCurrentIndex(builder._shading_blend.findData("screen"))
    from PyQt6.QtGui import QColor
    with patch("src.ui.texture_atlas_builder.QColorDialog.getColor", return_value=QColor(50, 80, 120)):
        builder._shading_color.click()
    assert builder._shading_layers[1]["color"] == [50, 80, 120]
    with rendered(builder) as before:
        before_bytes = before.tobytes()
    builder._shading_down.click()
    with rendered(builder) as after:
        assert after.tobytes() != before_bytes
    builder.undo()
    with rendered(builder) as undone:
        assert undone.tobytes() == before_bytes
    builder._selected = 1
    original = copy.deepcopy(builder._shading_layers)
    builder._shading_capture_region()
    assert builder._shading_layers == original
    assert "locked" in builder._status.text().lower()


def test_workspace_member_shading_save_recovery_and_lod_export(builder, tmp_path):
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    project = workspace_dir / "atlas.atlas.json"
    with Image.new("RGBA", (8, 8), (100, 100, 100, 123)) as image:
        save_project(project, "source.png", image.size, [], {}, image)
    workspace_path = workspace_dir / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    builder._shading_add.click()
    builder._shading_strength.setValue(100)
    assert builder._save_workspace_member()
    assert load_project(project)["settings"]["shading_layers"][0]["strength"] == 100

    builder._shading_strength.setValue(50)
    builder._autosave()
    _wait_for_project_save(builder)
    recovery = load_project(builder._recovery_path)
    assert recovery["settings"]["shading_layers"][0]["strength"] == 50
    builder._shading_strength.setValue(25)
    assert builder._restore_workspace_recovery(recovery, recovery["settings"]["workspace_recovery"],
                                               save_active=False)
    assert builder._shading_layers[0]["strength"] == 50
    assert builder._save_workspace_member()
    output = tmp_path / "lod"
    output.mkdir()
    answers = iter([("PNG", True), ("8192", True), ("Require power-of-two dimensions", True)])
    with patch("src.ui.texture_atlas_builder.QInputDialog.getInt", return_value=(1, True)), \
            patch("src.ui.texture_atlas_builder.QInputDialog.getItem", side_effect=lambda *args: next(answers)), \
            patch("src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory", return_value=str(output)):
        builder._export_workspace_texture_lods()
    files = list(output.glob("*.png"))
    assert len(files) == 1
    with Image.open(files[0]) as image:
        assert image.getpixel((0, 0)) == (177, 177, 177, 123)
    assert builder._working_image.getpixel((0, 0)) == (100, 100, 100, 123)


def test_extraction_remains_raw_and_replacement_does_not_double_shading(builder, tmp_path):
    builder._shading_add.click()
    builder._shading_strength.setValue(70)
    with rendered(builder) as before:
        expected = before.tobytes()
    selected_dir = tmp_path / "selected"
    all_dir = tmp_path / "all"
    selected_dir.mkdir()
    all_dir.mkdir()
    with patch("src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory",
               return_value=str(selected_dir)):
        builder._extract_selected()
    with patch("src.ui.texture_atlas_builder.QFileDialog.getExistingDirectory",
               return_value=str(all_dir)):
        builder._extract_all()
    selected = next(selected_dir.glob("*.png"))
    for path in (selected, all_dir / selected.name):
        with Image.open(path) as image:
            assert image.getpixel((0, 0)) == (100, 100, 100, 123)
    with patch("src.ui.texture_atlas_builder.QFileDialog.getOpenFileName",
               return_value=(str(selected), "")):
        builder._replace_selected()
    with rendered(builder) as after:
        assert after.tobytes() == expected


def test_open_project_starts_history_at_saved_layers(builder, tmp_path):
    builder._shading_add.click()
    builder._shading_strength.setValue(65)
    project = tmp_path / "saved.atlas.json"
    with patch("src.ui.texture_atlas_builder.QFileDialog.getSaveFileName",
               return_value=(str(project), "")):
        builder._save_project_dialog()
        _wait_for_project_save(builder)
    assert builder._load_project(str(project))
    saved = copy.deepcopy(builder._shading_layers)
    assert builder._history_index == 0
    builder.undo()
    assert builder._shading_layers == saved
    builder._shading_strength.setValue(20)
    builder.undo()
    assert builder._shading_layers == saved


def test_workspace_local_shading_undo_precedes_shared_transaction(builder, tmp_path):
    folder = tmp_path / "workspace-history"
    folder.mkdir()
    project = folder / "atlas.atlas.json"
    with Image.new("RGBA", (4, 2), (100, 100, 100, 123)) as image:
        save_project(project, "source.png", image.size, [], {}, image)
    workspace_path = folder / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    with builder._working_image.copy() as changed:
        changed.putpixel((0, 0), (20, 30, 40, 123))
        assert builder._commit_workspace_project_outputs(
            workspace_path, workspace_path.read_bytes(),
            {project.resolve(): project.read_bytes()}, {project.resolve(): changed},
        )
    assert builder._workspace_history_index == 1
    builder._shading_add.click()
    builder._shading_strength.setValue(75)
    builder.undo()
    assert builder._shading_layers[0]["strength"] == 30
    builder.undo()
    assert builder._shading_layers == []
    assert not builder._workspace_member_dirty
    assert builder._workspace_history_index == 1
    builder.redo()
    assert len(builder._shading_layers) == 1
    builder.undo()
    builder.undo()
    assert builder._workspace_history_index == 0
    assert builder._working_image.getpixel((0, 0)) == (100, 100, 100, 123)
    builder.redo()
    assert builder._workspace_history_index == 1
    assert builder._working_image.getpixel((0, 0)) == (20, 30, 40, 123)


def test_workspace_recovery_restores_resized_shading_snapshot(builder, tmp_path):
    folder = tmp_path / "resize-recovery"
    folder.mkdir()
    project = folder / "atlas.atlas.json"
    region = {"name": "island", "x": 0, "y": 0, "width": 2, "height": 2}
    with Image.new("RGBA", (4, 2), (100, 100, 100, 123)) as image:
        save_project(project, "source.png", image.size, [region], {}, image)
    workspace_path = folder / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    region_ids = list(workspace["atlases"][0]["region_ids"])
    builder._shading_add.click()
    builder._shading_capture_region()
    builder._resize_atlas_to_size((8, 4))
    builder._autosave()
    _wait_for_project_save(builder)
    recovery = load_project(builder._recovery_path)
    assert recovery["size"] == [8, 4]
    with rendered(builder) as expected:
        pixels = expected.tobytes()
    assert builder._restore_workspace_recovery(
        recovery, recovery["settings"]["workspace_recovery"], save_active=False)
    assert builder._working_image.size == (8, 4)
    assert list(builder._workspace_region_ids_by_token.values()) == region_ids
    with rendered(builder) as restored:
        assert restored.tobytes() == pixels
    assert builder._workspace_member_dirty
    assert builder._save_workspace_member()
    assert load_project(project)["size"] == [8, 4]

    with pytest.raises(ValueError, match="changed after autosave"):
        builder._restore_workspace_recovery(
            recovery, recovery["settings"]["workspace_recovery"], save_active=False)


def test_workspace_history_save_boundary_region_edits_and_untracked_settings(builder, tmp_path):
    folder = tmp_path / "workspace-local-history"
    folder.mkdir()
    project = folder / "atlas.atlas.json"
    region = {"name": "island", "x": 0, "y": 0, "width": 3, "height": 2}
    with Image.new("RGBA", (4, 2), (100, 100, 100, 123)) as image:
        save_project(project, "source.png", image.size, [region], {}, image)
    workspace_path = folder / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    with builder._working_image.copy() as changed:
        changed.putpixel((0, 0), (40, 50, 60, 123))
        assert builder._commit_workspace_project_outputs(
            workspace_path, workspace_path.read_bytes(),
            {project.resolve(): project.read_bytes()}, {project.resolve(): changed},
        )
    builder._shading_add.click()
    assert builder._save_workspace_member()
    saved_shading = copy.deepcopy(builder._shading_layers)
    builder._regions[0]["name"] = "edited"
    builder._after_region_change("Edited region", clear_links=False)
    builder._shading_strength.setValue(80)
    builder._autosave()
    _wait_for_project_save(builder)
    builder.undo()
    assert builder._shading_layers == saved_shading
    assert builder._regions[0]["name"] == "edited"
    assert builder._workspace_member_dirty
    builder.undo()
    assert builder._regions[0]["name"] == "island"
    assert not builder._workspace_member_dirty
    assert not builder._recovery_path.exists()
    builder.redo()
    assert builder._regions[0]["name"] == "edited"
    assert builder._workspace_member_dirty
    builder.undo()
    assert not builder._workspace_member_dirty

    builder.undo()
    assert builder._shading_layers == []
    assert builder._workspace_member_dirty
    assert builder._workspace_history_index == 1
    builder.undo()
    assert builder._workspace_history_index == 1
    assert "save or discard" in builder._status.text().lower()
    builder.redo()
    assert builder._shading_layers == saved_shading
    assert not builder._workspace_member_dirty

    builder._detect_min.setValue(builder._detect_min.value() + 1)
    builder.redo()
    builder.undo()
    assert builder._workspace_member_dirty
    assert builder._regions[0]["name"] == "island"
    assert builder._workspace_history_index == 1


def test_unrelated_workspace_transaction_keeps_existing_priority(builder, tmp_path):
    folder = tmp_path / "workspace-unrelated"
    folder.mkdir()
    projects = [folder / "a.atlas.json", folder / "b.atlas.json"]
    for path in projects:
        with Image.new("RGBA", (4, 2), (100, 100, 100, 123)) as image:
            save_project(path, "source.png", image.size, [], {}, image)
    workspace_path = folder / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace(projects, workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    builder._shading_add.click()
    with Image.new("RGBA", (4, 2), (10, 20, 30, 123)) as changed:
        assert builder._commit_workspace_project_outputs(
            workspace_path, workspace_path.read_bytes(),
            {projects[1].resolve(): projects[1].read_bytes()},
            {projects[1].resolve(): changed},
        )
    builder.undo()
    assert builder._workspace_history_index == 0
    assert len(builder._shading_layers) == 1
    assert builder._workspace_member_dirty
    builder.redo()
    assert builder._workspace_history_index == 1
    assert len(builder._shading_layers) == 1


def test_workspace_clean_state_includes_stable_region_identity(builder, tmp_path):
    folder = tmp_path / "workspace-region-identity"
    folder.mkdir()
    project = folder / "atlas.atlas.json"
    region = {"name": "island", "x": 0, "y": 0, "width": 3, "height": 2}
    with Image.new("RGBA", (4, 2), (100, 100, 100, 123)) as image:
        save_project(project, "source.png", image.size, [region], {}, image)
    workspace_path = folder / "workspace.atlas-workspace.json"
    workspace = builder._create_atlas_workspace([project], workspace_path)
    builder._open_workspace_member(str(workspace_path), workspace["atlases"][0]["id"])
    builder._regions[0] = copy.deepcopy(builder._regions[0])
    builder._after_region_change("Recreated region", clear_links=False)
    builder.undo()
    assert not builder._workspace_member_dirty
    builder.redo()
    assert builder._workspace_member_dirty
    assert builder._workspace_recovery_settings()["region_ids"] == [None]
