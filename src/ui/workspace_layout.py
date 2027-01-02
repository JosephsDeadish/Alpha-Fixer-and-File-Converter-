"""Shared splitter sizing and accessibility helpers for tool workspaces."""
from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer, Qt


def configure_splitter_accessibility(splitter) -> None:
    """Allow deliberate panel collapse and describe each splitter handle."""
    splitter.setChildrenCollapsible(True)
    for index in range(splitter.count()):
        splitter.setCollapsible(index, True)
    for index in range(1, splitter.count()):
        before = splitter.widget(index - 1)
        after = splitter.widget(index)
        before_name = before.accessibleName() or f"panel {index}"
        after_name = after.accessibleName() or f"panel {index + 1}"
        handle = splitter.handle(index)
        handle.setAccessibleName(f"Resize {before_name} and {after_name}")
        handle.setAccessibleDescription(
            "Drag to resize adjacent panels. A panel can be collapsed by "
            "dragging the handle to the edge."
        )


def register_splitter_tooltips(splitter, manager) -> None:
    """Register splitter handles with the shared cycling tooltip registry."""
    for index in range(1, splitter.count()):
        manager.register(splitter.handle(index), "workspace_splitter")


class SplitterLayoutMemory(QObject):
    """Remember independent splitter proportions for horizontal/vertical layouts."""

    def __init__(self, splitter, settings, key: str) -> None:
        super().__init__(splitter)
        self._splitter = splitter
        self._settings = settings
        self._key = f"workspace_splitter_{key}"
        configure_splitter_accessibility(splitter)
        splitter.splitterMoved.connect(self._save)
        self._restore_timer = QTimer(self)
        self._restore_timer.setSingleShot(True)
        self._restore_timer.timeout.connect(self.restore_current)
        self._restore_pending = True
        backend = getattr(settings, "_qs", None)
        if isinstance(backend, QObject):
            if sip.isdeleted(backend):
                self._settings = None
            else:
                backend.destroyed.connect(self._settings_destroyed)
        self.resume_pending_restore()

    def _settings_destroyed(self, *_args) -> None:
        self._restore_timer.stop()
        self._restore_pending = False
        self._settings = None

    def cancel_pending_restore(self) -> None:
        self._restore_timer.stop()

    def resume_pending_restore(self) -> None:
        if self._restore_pending and self._settings is not None:
            self._restore_timer.start(0)

    def _orientation_key(self) -> str:
        orientation = (
            "horizontal"
            if self._splitter.orientation() == Qt.Orientation.Horizontal
            else "vertical"
        )
        return f"{self._key}_{orientation}"

    def has_saved_layout(self) -> bool:
        if self._settings is None:
            return False
        sizes = self._settings.get(self._orientation_key(), None)
        return isinstance(sizes, (list, tuple)) and len(sizes) == self._splitter.count()

    def restore_current(self) -> None:
        self._restore_timer.stop()
        self._restore_pending = False
        if self._settings is None:
            return
        sizes = self._settings.get(self._orientation_key(), None)
        if not isinstance(sizes, (list, tuple)) or len(sizes) != self._splitter.count():
            return
        try:
            proportions = [max(0, min(10000, int(value))) for value in sizes]
        except (TypeError, ValueError, OverflowError):
            return
        total = sum(proportions)
        if total <= 0:
            return
        available = sum(self._splitter.sizes())
        sizes = (
            [round(value * available / total) for value in proportions]
            if available > 0 else proportions
        )
        self._splitter.setSizes(sizes)

    def _save(self, *_args) -> None:
        if self._settings is None:
            return
        sizes = self._splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        proportions = [round(size * 10000 / total) for size in sizes]
        self._settings.set(self._orientation_key(), proportions)
