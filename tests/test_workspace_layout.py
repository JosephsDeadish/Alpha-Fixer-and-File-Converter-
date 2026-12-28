"""Shared workspace splitter persistence and accessibility regressions."""
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel, QSplitter

from src.core.settings_manager import SettingsManager
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS
from src.ui.workspace_layout import SplitterLayoutMemory


def test_splitter_layout_memory_keeps_orientation_and_tool_state_independent(
        tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.core.settings_manager._settings_ini_path",
        lambda: str(tmp_path / "settings.ini"),
    )
    settings = SettingsManager()
    app = QApplication.instance() or QApplication([])
    horizontal = QSplitter(Qt.Orientation.Horizontal)
    horizontal.addWidget(QLabel("queue"))
    horizontal.addWidget(QLabel("preview"))
    horizontal.resize(600, 300)
    horizontal.show()
    memory = SplitterLayoutMemory(horizontal, settings, "converter")
    app.processEvents()
    horizontal.setSizes([390, 210])
    horizontal.splitterMoved.emit(390, 1)
    horizontal_saved = settings.get("workspace_splitter_converter_horizontal")
    assert horizontal_saved is not None
    assert abs(horizontal_saved[0] / sum(horizontal_saved) - 0.65) < 0.01

    restored = QSplitter(Qt.Orientation.Horizontal)
    restored.addWidget(QLabel("queue"))
    restored.addWidget(QLabel("preview"))
    restored.resize(600, 300)
    restored.show()
    restored_memory = SplitterLayoutMemory(restored, settings, "converter")
    app.processEvents()
    restored_memory.restore_current()
    left, right = restored.sizes()
    assert abs(left / (left + right) - 0.65) < 0.03
    assert settings.get("workspace_splitter_converter_vertical") is None
    assert settings.get("workspace_splitter_alpha_adjuster_horizontal") is None

    vertical = QSplitter(Qt.Orientation.Vertical)
    vertical.addWidget(QLabel("queue"))
    vertical.addWidget(QLabel("preview"))
    vertical.resize(300, 600)
    vertical.show()
    vertical_memory = SplitterLayoutMemory(vertical, settings, "converter")
    assert vertical_memory._orientation_key().endswith("_vertical")
    app.processEvents()
    vertical.setSizes([180, 420])
    vertical.splitterMoved.emit(180, 1)
    vertical_saved = settings.get("workspace_splitter_converter_vertical")
    assert vertical_saved is not None
    assert abs(vertical_saved[0] / sum(vertical_saved) - 0.3) < 0.01
    assert settings.get("workspace_splitter_converter_horizontal") == horizontal_saved

    for splitter in (horizontal, restored, vertical):
        sip.delete(splitter)
    sip.delete(settings._qs)
    app.processEvents()


def test_workspace_splitters_support_collapse_names_and_mode_aware_tooltips(
        tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.core.settings_manager._settings_ini_path",
        lambda: str(tmp_path / "settings.ini"),
    )
    settings = SettingsManager()
    app = QApplication.instance() or QApplication([])
    splitter = QSplitter(Qt.Orientation.Horizontal)
    before = QLabel("Queue")
    before.setAccessibleName("Batch queue")
    after = QLabel("Preview")
    after.setAccessibleName("Output preview")
    splitter.addWidget(before)
    splitter.addWidget(after)
    SplitterLayoutMemory(splitter, settings, "test")
    handle = splitter.handle(1)
    assert splitter.childrenCollapsible()
    assert splitter.isCollapsible(0)
    assert splitter.isCollapsible(1)
    assert handle.accessibleName() == "Resize Batch queue and Output preview"
    assert "collapsed" in handle.accessibleDescription()

    manager = TooltipManager(settings)
    manager.register(handle, "workspace_splitter")
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        assert len(_MODE_TIPS[mode][0]["workspace_splitter"]) >= 3

    sip.delete(splitter)
    sip.delete(settings._qs)
    app.processEvents()


def test_pending_layout_restore_is_cancelled_when_splitter_is_destroyed():
    app = QApplication.instance() or QApplication([])

    class Settings:
        def __init__(self):
            self.reads = []

        def get(self, key, default=None):
            self.reads.append(key)
            return default

    settings = Settings()
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.addWidget(QLabel("queue"))
    splitter.addWidget(QLabel("preview"))
    SplitterLayoutMemory(splitter, settings, "teardown")

    sip.delete(splitter)
    app.processEvents()

    assert settings.reads == []


def test_destroyed_settings_cancel_pending_restore_and_later_saves(
        tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.core.settings_manager._settings_ini_path",
        lambda: str(tmp_path / "settings.ini"),
    )
    app = QApplication.instance() or QApplication([])
    settings = SettingsManager()
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.addWidget(QLabel("queue"))
    splitter.addWidget(QLabel("preview"))
    memory = SplitterLayoutMemory(splitter, settings, "destroyed_settings")
    assert memory._restore_timer.isActive()
    sip.delete(settings._qs)
    assert not memory._restore_timer.isActive()
    app.processEvents()
    memory.restore_current()
    splitter.splitterMoved.emit(50, 1)
    memory.resume_pending_restore()
    assert not memory._restore_timer.isActive()
    assert not memory.has_saved_layout()
    later_memory = SplitterLayoutMemory(splitter, settings, "already_destroyed")
    assert not later_memory._restore_timer.isActive()
    later_memory.restore_current()
    later_memory._save()
    sip.delete(splitter)
    app.processEvents()


def test_cancelled_restore_resumes_when_requested(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.core.settings_manager._settings_ini_path",
        lambda: str(tmp_path / "settings.ini"),
    )
    app = QApplication.instance() or QApplication([])
    settings = SettingsManager()
    settings.set("workspace_splitter_resume_horizontal", [7500, 2500])
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.addWidget(QLabel("queue"))
    splitter.addWidget(QLabel("preview"))
    splitter.resize(600, 300)
    memory = SplitterLayoutMemory(splitter, settings, "resume")
    memory.cancel_pending_restore()
    app.processEvents()
    assert memory._restore_pending
    splitter.show()
    memory.resume_pending_restore()
    app.processEvents()
    left, right = splitter.sizes()
    assert abs(left / (left + right) - 0.75) < 0.03
    sip.delete(splitter)
    sip.delete(settings._qs)
    app.processEvents()


def test_splitter_layout_memory_without_settings_is_safe():
    app = QApplication.instance() or QApplication([])
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.addWidget(QLabel("queue"))
    splitter.addWidget(QLabel("preview"))
    memory = SplitterLayoutMemory(splitter, None, "optional")
    app.processEvents()
    memory._save()
    assert memory._orientation_key() == "workspace_splitter_optional_horizontal"
    sip.delete(splitter)
    app.processEvents()
