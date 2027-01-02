from pathlib import Path
import threading
from unittest.mock import patch

from PIL import Image
import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QColor, QHelpEvent, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QListWidget

from src.core.settings_manager import SettingsManager
from src.ui.shared_asset_browser import SharedAssetBrowserDialog
from src.ui.tooltip_manager import TooltipManager


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def browser(app, tmp_path):
    with patch(
        "src.core.settings_manager._settings_ini_path",
        return_value=str(tmp_path / "settings.ini"),
    ):
        settings = SettingsManager()
    source_dir = tmp_path / "assets"
    source_dir.mkdir()
    with Image.new("RGBA", (31, 19), (25, 80, 170, 140)) as image:
        image.save(source_dir / "alpha.png")
    (source_dir / "beta.jpg").write_bytes(b"not a jpeg")
    (source_dir / "ignore.txt").write_text("ignored", encoding="utf-8")
    dialog = SharedAssetBrowserDialog(
        settings,
        extensions={".png", ".jpg"},
        native_filter="Images (*.png *.jpg);;All Files (*)",
    )
    dialog._set_location(str(source_dir))
    for _ in range(100):
        app.processEvents()
        if "Loading files" not in dialog._status.text():
            break
        QTest.qWait(10)
    assert dialog._status.text() != "Loading files…"
    try:
        yield dialog, settings, source_dir
    finally:
        dialog.reject()
        sip.delete(dialog)
        settings.sync()
        sip.delete(settings._qs)
        app.processEvents()


def test_browser_filters_files_and_reuses_lazy_thumbnail_list(browser):
    dialog, _settings, source_dir = browser
    expected = str(source_dir / "alpha.png")
    assert dialog._files.count() == 2
    assert dialog._files.item(0).text() == "alpha.png"
    assert dialog._files._path_for_item(dialog._files.item(0)) == expected
    assert dialog._files._items_by_path[expected] is dialog._files.item(0)
    assert dialog._files.viewMode() == QListWidget.ViewMode.IconMode

    dialog._filter.setText("alpha")
    assert dialog._files.count() == 1
    dialog._files.item(0).setSelected(True)
    assert dialog.selected_paths() == [expected]
    dialog._view.setCurrentIndex(dialog._view.findData("list"))
    assert dialog._files.viewMode() == QListWidget.ViewMode.ListMode
    assert dialog.selected_paths() == [expected]
    dialog._view.setCurrentIndex(dialog._view.findData("details"))
    assert dialog.selected_paths() == [expected]


def test_empty_browser_explains_filters_and_catalog_source(browser, app):
    dialog, settings, source_dir = browser
    dialog._filter.setText("no such file")
    assert "clear it" in dialog._status.text()
    empty = source_dir / "empty"
    empty.mkdir()
    dialog._filter.clear()
    dialog._set_location(str(empty))
    for _ in range(100):
        app.processEvents()
        if "Loading files" not in dialog._status.text():
            break
        QTest.qWait(10)
    assert "No supported files" in dialog._status.text()
    assert ".png" in dialog._status.text()
    assert "Native dialog" in dialog._status.text()

    catalog = SharedAssetBrowserDialog(settings, catalog_assets=[])
    try:
        catalog._source.setCurrentIndex(catalog._source.findData("catalog"))
        assert "Catalog is empty" in catalog._status.text()
        assert "Files" in catalog._status.text()
    finally:
        catalog.reject()
        sip.delete(catalog)


def test_populated_thumbnail_grid_loads_visible_images_and_aligns_cells(browser, app):
    dialog, _settings, source_dir = browser
    for index in range(6):
        with Image.new("RGB", (110, 75), (20 + index * 30, 80, 190)) as image:
            image.save(source_dir / f"image_{index}_a_long_readable_name.png")
    (source_dir / "beta.jpg").unlink()
    dialog.resize(920, 640)
    dialog.show()
    dialog._set_location(str(source_dir))
    for _ in range(200):
        app.processEvents()
        if (len(dialog._entries) == 7
                and len(dialog._files._thumb_cache) == 7):
            break
        QTest.qWait(10)

    files = dialog._files
    assert len(files._thumb_cache) == 7
    for row in range(files.count()):
        item = files.item(row)
        assert not item.icon().isNull()
        assert item.icon().actualSize(files.iconSize()).width() >= 80
        assert files.visualItemRect(item).width() >= 140
    assert files.wordWrap()


def test_queued_thumbnail_results_cannot_replace_new_requests(browser, app):
    dialog, _settings, source_dir = browser
    files = dialog._files
    path = str(source_dir / "alpha.png")
    old_generation = files._thumb_generation
    image = QImage(10, 10, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))

    def emit_old_results():
        files._signals.loaded_for_generation.emit(old_generation, path, image)
        files._signals.failed_for_generation.emit(old_generation, path, "old failure")

    worker = threading.Thread(target=emit_old_results)
    worker.start()
    worker.join()
    files.add_browser_entries([path])
    files._pending.add(path)
    app.processEvents()
    assert path in files._pending
    assert path not in files._thumb_cache
    assert path not in files.get_thumbnail_failures()


def test_large_render_preserves_unrendered_selection_and_cancels_stale_batches(
        browser, app, monkeypatch):
    dialog, _settings, source_dir = browser
    monkeypatch.setattr("src.ui.shared_asset_browser._RENDER_BATCH_SIZE", 2)
    entries = [
        {"path": str(source_dir / f"{index}.png"), "name": f"{index}.png",
         "suffix": ".png", "size": 1, "modified": 0, "is_dir": False}
        for index in range(6)
    ]
    retained = entries[-1]["path"]
    dialog._selected_paths = {retained}
    dialog._render_entries(entries)
    assert dialog._files.count() == 2
    dialog._files.item(0).setSelected(True)
    assert dialog.selected_paths() == sorted([entries[0]["path"], retained])
    dialog._render_next_batch()
    dialog._render_next_batch()
    assert dialog.selected_paths() == sorted([entries[0]["path"], retained])
    dialog.accept()
    assert dialog.selected_paths() == sorted([entries[0]["path"], retained])

    dialog._render_entries(entries)
    dialog._render_entries(entries[:1])
    app.processEvents()
    assert dialog._files.count() == 1
    assert dialog._files._path_for_item(dialog._files.item(0)) == entries[0]["path"]


@pytest.mark.parametrize("view", ["thumbnails", "list", "details"])
@pytest.mark.parametrize("modifier", [
    Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier,
])
def test_progressive_click_respects_visible_and_hidden_selections(
        browser, app, monkeypatch, view, modifier):
    dialog, _settings, source_dir = browser
    dialog.resize(920, 640)
    dialog.show()
    dialog._view.setCurrentIndex(dialog._view.findData(view))
    app.processEvents()
    monkeypatch.setattr("src.ui.shared_asset_browser._RENDER_BATCH_SIZE", 2)
    entries = [
        {"path": str(source_dir / f"{index}.png"), "name": f"{index}.png",
         "suffix": ".png", "size": 1, "modified": 0, "is_dir": False}
        for index in range(6)
    ]
    hidden = str(source_dir / "hidden.png")
    unrendered = entries[-1]["path"]
    dialog._selected_paths = {hidden, unrendered}
    dialog._render_entries(entries)
    widget = dialog._details if view == "details" else dialog._files
    widget.doItemsLayout()
    assert dialog._render_pending is not None
    if view == "details":
        position = widget.visualItemRect(widget.item(0, 0)).center()
    else:
        position = widget.visualItemRect(widget.item(0)).center()
    QTest.mouseClick(widget.viewport(), Qt.MouseButton.LeftButton, modifier, position)
    expected = {hidden, entries[0]["path"]}
    if modifier == Qt.KeyboardModifier.ControlModifier:
        expected.add(unrendered)
    assert set(dialog.selected_paths()) == expected

    while dialog._render_pending is not None:
        dialog._render_next_batch()
    assert set(dialog.selected_paths()) == expected
    assert dialog._files.item(5).isSelected() == (unrendered in expected)
    assert dialog._details.item(5, 0).isSelected() == (unrendered in expected)


def test_progressive_plain_click_on_selected_item_clears_unrendered(browser, app, monkeypatch):
    dialog, _settings, source_dir = browser
    dialog.show()
    app.processEvents()
    monkeypatch.setattr("src.ui.shared_asset_browser._RENDER_BATCH_SIZE", 1)
    entries = [
        {"path": str(source_dir / f"{index}.png"), "name": f"{index}.png",
         "suffix": ".png", "size": 1, "modified": 0, "is_dir": False}
        for index in range(2)
    ]
    dialog._selected_paths = {entry["path"] for entry in entries}
    dialog._render_entries(entries)
    dialog._files.doItemsLayout()
    position = dialog._files.visualItemRect(dialog._files.item(0)).center()
    QTest.mouseClick(dialog._files.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert dialog.selected_paths() == [entries[0]["path"]]
    dialog._render_next_batch()
    assert not dialog._files.item(1).isSelected()


def test_real_odd_width_thumbnail_preserves_pixels_and_alpha(browser, app):
    dialog, _settings, source_dir = browser
    from src.ui.drop_list import _ThumbRunnable, _ThumbSignals

    path = source_dir / "odd.png"
    with Image.new("P", (7, 5), 0) as image:
        image.putpalette([21, 130, 220] + [0, 0, 0] * 255)
        image.info["transparency"] = bytes([100] + [255] * 255)
        image.save(path)
    results = []
    signals = _ThumbSignals()
    signals.loaded.connect(lambda _path, image: results.append(image))
    _ThumbRunnable(str(path), signals, threading.Event(), thumb_px=7).run()
    assert len(results) == 1
    pixel = results[0].pixelColor(3, 3)
    assert abs(pixel.red() - 21) <= 2
    assert abs(pixel.green() - 130) <= 2
    assert abs(pixel.blue() - 220) <= 2
    assert pixel.alpha() == 100


def test_large_browser_keeps_visible_thumbnails_enabled(browser, app, monkeypatch):
    dialog, _settings, source_dir = browser
    monkeypatch.setattr("src.ui.drop_list._THUMB_AUTO_DISABLE", 1)
    dialog.resize(920, 640)
    dialog.show()
    dialog._files._load_visible_thumbs()
    path = str(source_dir / "alpha.png")
    for _ in range(100):
        app.processEvents()
        if path in dialog._files._thumb_cache:
            break
        QTest.qWait(10)
    assert path in dialog._files._thumb_cache
    assert not dialog._files.get_thumbnail_summary()["auto_paused"]


def test_folder_icons_are_not_counted_as_thumbnail_cache(browser, app):
    dialog, _settings, source_dir = browser
    for index in range(8):
        (source_dir / f"folder_{index}").mkdir()
    dialog._set_location(str(source_dir))
    for _ in range(100):
        app.processEvents()
        if len(dialog._entries) == 10:
            break
        QTest.qWait(10)
    for row in range(8):
        item = dialog._files.item(row)
        assert not item.icon().isNull()
        assert dialog._files._path_for_item(item) not in dialog._files._thumb_cache


def test_browser_can_clear_selection_and_filter_without_losing_hidden_selection(
        browser):
    dialog, _settings, source_dir = browser
    paths = sorted((str(source_dir / "alpha.png"), str(source_dir / "beta.jpg")))
    dialog._files.item(0).setSelected(True)
    dialog._files.item(1).setSelected(True)
    assert dialog.selected_paths() == paths

    dialog._filter.setText("alpha")
    assert dialog.selected_paths() == paths
    assert dialog._files.selected_paths() == [paths[0]]
    dialog._filter.clear()
    assert dialog.selected_paths() == paths

    dialog._files.clearSelection()
    assert dialog.selected_paths() == []
    assert not dialog._select_button.isEnabled()


def test_hiding_selected_file_invalidates_pending_preview(browser):
    dialog, _settings, source_dir = browser
    dialog._files.item(0).setSelected(True)
    generation = dialog._preview_generation
    cancel = dialog._preview_cancel

    dialog._filter.setText("beta")

    assert cancel.is_set()
    assert dialog._preview_generation > generation
    assert "hidden by the current filter" in dialog._preview.text()
    dialog._preview_finished(
        generation, str(source_dir / "alpha.png"),
        QImage(1, 1, QImage.Format.Format_RGB32), (31, 19), None,
    )
    assert "hidden by the current filter" in dialog._preview.text()


def test_browser_details_and_selected_preview_expose_file_metadata(browser, app):
    dialog, _settings, source_dir = browser
    expected = str(source_dir / "alpha.png")
    dialog._view.setCurrentIndex(dialog._view.findData("details"))
    dialog._details.selectRow(0)
    app.processEvents()
    assert dialog.selected_paths() == [expected]
    assert dialog._details.item(0, 1).text() == "PNG"
    assert "B" in dialog._details.item(0, 2).text()
    for _ in range(100):
        app.processEvents()
        if "Dimensions:" in dialog._metadata.text() or "Preview:" in dialog._metadata.text():
            break
        QTest.qWait(10)
    assert "Dimensions: 31 × 19" in dialog._metadata.text()


def test_browser_favorites_remember_and_native_dialog_remains_available(
        browser, monkeypatch, app):
    dialog, settings, source_dir = browser
    expected = str(source_dir / "alpha.png")
    dialog._files.item(0).setSelected(True)
    dialog._toggle_favorite()
    assert expected in settings.get("asset_browser_favorites", [])
    favorite_index = dialog._favorites_combo.findData(expected)
    assert favorite_index >= 0
    dialog._metadata.setText("Reset before favorite")
    dialog._filter.setText("beta")
    dialog._open_favorite(favorite_index)
    assert dialog._filter.text() == ""
    assert expected in dialog._selected_paths
    for _ in range(100):
        app.processEvents()
        if (expected in dialog._files.selected_paths()
                and "Dimensions:" in dialog._metadata.text()):
            break
        QTest.qWait(10)
    assert expected in dialog._files.selected_paths()
    assert "Dimensions: 31 × 19" in dialog._metadata.text()

    selected = [str(source_dir / "beta.jpg")]
    monkeypatch.setattr(
        QFileDialog, "getOpenFileNames",
        lambda *_args: (selected, "Images (*.png *.jpg)"),
    )
    dialog._open_native_dialog()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_paths() == selected


def test_browser_preserves_multiselection_between_views_and_remembers_location(
        browser, app):
    dialog, settings, source_dir = browser
    expected = sorted((str(source_dir / "alpha.png"), str(source_dir / "beta.jpg")))
    dialog._files.item(0).setSelected(True)
    dialog._files.item(1).setSelected(True)
    assert dialog.selected_paths() == expected
    dialog._view.setCurrentIndex(dialog._view.findData("details"))
    app.processEvents()
    assert dialog.selected_paths() == expected
    assert settings.get("asset_browser_location") == str(source_dir)


def test_browser_keeps_tool_locations_independent(browser, tmp_path, app):
    _dialog, settings, source_dir = browser
    second_dir = tmp_path / "other-assets"
    second_dir.mkdir()
    third_dir = tmp_path / "gif-assets"
    third_dir.mkdir()
    settings.set("asset_browser_location", str(source_dir))
    settings.set("atlas_replacement_browser_location", str(second_dir))

    first = SharedAssetBrowserDialog(
        settings, extensions={".png"}, location_key="gif_asset_browser_location",
    )
    second = SharedAssetBrowserDialog(
        settings, extensions={".png"},
        location_key="atlas_replacement_browser_location",
    )
    try:
        assert first._location.text() == str(source_dir)
        assert second._location.text() == str(second_dir)
        first._set_location(str(third_dir))
        assert settings.get("gif_asset_browser_location") == str(third_dir)
        assert settings.get("atlas_replacement_browser_location") == str(second_dir)
        assert settings.get("asset_browser_location") == str(source_dir)
    finally:
        for dialog in (first, second):
            dialog.reject()
            sip.delete(dialog)
        app.processEvents()


def test_browser_transparency_preview_composites_over_theme_checkerboard(
        browser, app):
    dialog, _settings, source_dir = browser
    path = str(source_dir / "alpha.png")
    dialog._selected_paths = {path}
    image = QImage(16, 16, QImage.Format.Format_RGBA8888)
    image.fill(QColor(0, 0, 0, 0))

    dialog._preview_finished(
        dialog._preview_generation, path, image, (16, 16, True), "",
    )

    pixmap = dialog._preview.pixmap()
    assert pixmap is not None and not pixmap.isNull()
    assert pixmap.toImage().pixelColor(0, 0).alpha() == 255


def test_browser_tooltip_variants_preserve_accessible_names(browser):
    dialog, settings, _source_dir = browser
    manager = TooltipManager(settings)
    dialog.register_tooltips(manager)
    controls = (
        dialog._favorite_button, dialog._filter, dialog._view,
        dialog._native_button, dialog._files, dialog._details,
    )
    accessible_names = {widget: widget.accessibleName() for widget in controls}
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        settings.set("tooltip_mode", mode)
        for widget in controls:
            assert manager._widget_keys[id(widget)] == "asset_browser_controls"
            assert widget.accessibleName() == accessible_names[widget]


def test_browser_layout_stacks_on_compact_width_and_splits_when_wide(browser, app):
    dialog, _settings, _source_dir = browser
    dialog.show()
    dialog.resize(520, 420)
    app.processEvents()
    assert dialog._splitter.orientation() == Qt.Orientation.Vertical
    dialog.resize(920, 640)
    app.processEvents()
    assert dialog._splitter.orientation() == Qt.Orientation.Horizontal
    dialog.close()


def test_browser_folder_history_and_compound_extensions(browser, tmp_path, app):
    _dialog, settings, source_dir = browser
    first = tmp_path / "first"
    second = tmp_path / "second"
    alternate = tmp_path / "alternate"
    for directory in (first, second, alternate):
        directory.mkdir()
    (first / "sample.atlas-asset.json").write_text("{}", encoding="utf-8")
    (first / "unrelated.json").write_text("{}", encoding="utf-8")

    dialog = SharedAssetBrowserDialog(
        settings,
        extensions={".atlas-asset.json"},
        location_key="atlas_asset_browser_location",
    )
    try:
        dialog._set_location(str(first))
        for _ in range(100):
            app.processEvents()
            if "Loading files" not in dialog._status.text():
                break
            QTest.qWait(10)
        assert [entry["name"] for entry in dialog._entries] == [
            "sample.atlas-asset.json"
        ]

        dialog._set_location(str(second))
        dialog._set_location(str(source_dir))
        dialog._go_back()
        assert dialog._location.text() == str(second)
        assert settings.get("atlas_asset_browser_location") == str(second)
        dialog._go_forward()
        assert dialog._location.text() == str(source_dir)
        dialog._go_back()
        dialog._set_location(str(alternate))
        assert not dialog._forward_button.isEnabled()
    finally:
        dialog.reject()
        sip.delete(dialog)
        app.processEvents()


@pytest.mark.parametrize("view", ["thumbnails", "list", "details"])
def test_browser_navigates_child_folders_without_selecting_them(browser, app, view):
    dialog, settings, source_dir = browser
    child = source_dir / "folder.without_image_extension"
    child.mkdir()
    nested = child / "nested.png"
    with Image.new("RGB", (4, 4)) as image:
        image.save(nested)

    def wait_for_scan():
        for _ in range(100):
            app.processEvents()
            if "Loading files" not in dialog._status.text():
                return
            QTest.qWait(10)
        pytest.fail("directory scan did not finish")

    dialog._set_location(str(source_dir))
    wait_for_scan()
    dialog._view.setCurrentIndex(dialog._view.findData(view))
    assert dialog._entries[0]["path"] == str(child)
    if view == "details":
        assert dialog._details.item(0, 1).text() == "Folder"
        dialog._details.selectRow(0)
        assert dialog.selected_paths() == []
        dialog._details.itemActivated.emit(dialog._details.item(0, 1))
    else:
        item = dialog._files.item(0)
        assert dialog._files._path_for_item(item) == str(child)
        item.setSelected(True)
        assert dialog.selected_paths() == []
        dialog._files.itemActivated.emit(item)
    wait_for_scan()
    assert dialog._location.text() == str(child)
    assert settings.get("asset_browser_location") == str(child)
    assert dialog.selected_paths() == []

    if view == "details":
        dialog._details.selectRow(0)
    else:
        dialog._files.item(0).setSelected(True)
    assert dialog.selected_paths() == [str(nested)]
    dialog._go_back()
    wait_for_scan()
    assert dialog._location.text() == str(source_dir)
    assert dialog.selected_paths() == []
    dialog._go_forward()
    wait_for_scan()
    assert dialog._location.text() == str(child)


def test_browser_catalog_filters_and_switching_clears_stale_preview(browser, app):
    _existing, settings, _source_dir = browser
    assets = [{
        "id": "asset-1", "name": "Leather Grain", "type": "fabric",
        "category": "Leather", "favorite": True, "thumbnail": "",
    }]
    dialog = SharedAssetBrowserDialog(settings, catalog_assets=assets)
    try:
        dialog._source.setCurrentIndex(dialog._source.findData("catalog"))
        assert not dialog._native_button.isEnabled()
        assert dialog._catalog_list.count() == 1
        dialog._filter.setText("leather")
        dialog._catalog_list.setCurrentRow(0)
        assert dialog.selected_asset() == assets[0]
        assert dialog.selected_paths() == []
        assert "Category: Leather" in dialog._metadata.text()

        dialog._source.setCurrentIndex(dialog._source.findData("files"))
        assert dialog._native_button.isEnabled()
        assert dialog.selected_asset() is None
        assert dialog._preview.text() == "Select a file to preview"
        assert dialog._catalog_list.count() == 0 or (
            dialog._views.currentWidget() is not dialog._catalog_list
        )
    finally:
        dialog.reject()
        sip.delete(dialog)
        app.processEvents()


def test_browser_compares_two_selected_images_asynchronously(browser, app):
    dialog, _settings, source_dir = browser
    second_path = source_dir / "zeta.png"
    with Image.new("RGBA", (21, 14), (200, 20, 60, 180)) as image:
        image.save(second_path)
    dialog._set_location(str(source_dir))
    for _ in range(100):
        app.processEvents()
        if "Loading files" not in dialog._status.text():
            break
        QTest.qWait(10)

    selected_paths = [str(source_dir / "alpha.png"), str(second_path)]
    for row in range(dialog._files.count()):
        path = dialog._files._path_for_item(dialog._files.item(row))
        if path in selected_paths:
            dialog._files.item(row).setSelected(True)
    assert dialog._comparison_paths == tuple(sorted(selected_paths))
    for _ in range(100):
        app.processEvents()
        if len(dialog._comparison_images) == 2:
            break
        QTest.qWait(10)

    assert len(dialog._comparison_images) == 2
    assert not dialog._comparison.isHidden()
    assert "Original:" in dialog._metadata.text()
    assert "Replacement:" in dialog._metadata.text()
    assert dialog._comparison.accessibleName() == (
        "Original and replacement comparison"
    )


def test_browser_new_controls_keep_tooltip_cycles_and_accessible_names(browser):
    dialog, settings, _source_dir = browser
    manager = TooltipManager(settings)
    dialog.register_tooltips(manager)
    catalog_dialog = SharedAssetBrowserDialog(settings, catalog_assets=[])
    catalog_dialog.register_tooltips(manager)
    controls = (
        dialog._back_button, dialog._forward_button, dialog._comparison,
        catalog_dialog._source, catalog_dialog._catalog_list,
    )
    accessible_names = {widget: widget.accessibleName() for widget in controls}
    event = QHelpEvent(
        QEvent.Type.ToolTip, QPoint(0, 0), QPoint(0, 0),
    )
    try:
        for mode in ("Normal", "Beginner", "No Filter 🤬"):
            settings.set("tooltip_mode", mode)
            manager._cycle["asset_browser_controls"] = 0
            manager._last_shown_key = None
            for expected_index in range(3):
                manager._last_shown_key = None
                assert manager._show_tip_for_key(
                    dialog._back_button, event, "asset_browser_controls",
                )
                assert manager._shown_idx["asset_browser_controls"] == expected_index
            assert {widget: widget.accessibleName() for widget in controls} == (
                accessible_names
            )
    finally:
        catalog_dialog.reject()
        sip.delete(catalog_dialog)
