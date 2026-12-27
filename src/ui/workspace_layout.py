"""Shared splitter sizing and accessibility helpers for tool workspaces."""
from __future__ import annotations

from PyQt6.QtCore import QTimer, Qt


class SplitterLayoutMemory:
    """Remember independent splitter proportions for horizontal/vertical layouts."""

    def __init__(self, splitter, settings, key: str) -> None:
        self._splitter = splitter
        self._settings = settings
        self._key = f"workspace_splitter_{key}"
        splitter.setChildrenCollapsible(True)
        for index in range(splitter.count()):
            splitter.setCollapsible(index, True)
        splitter.splitterMoved.connect(self._save)
        self._set_accessible_handles()
        QTimer.singleShot(0, self.restore_current)

    def _orientation_key(self) -> str:
        orientation = (
            "horizontal"
            if self._splitter.orientation() == Qt.Orientation.Horizontal
            else "vertical"
        )
        return f"{self._key}_{orientation}"

    def _set_accessible_handles(self) -> None:
        for index in range(1, self._splitter.count()):
            before = self._splitter.widget(index - 1)
            after = self._splitter.widget(index)
            before_name = before.accessibleName() or f"panel {index}"
            after_name = after.accessibleName() or f"panel {index + 1}"
            handle = self._splitter.handle(index)
            handle.setAccessibleName(f"Resize {before_name} and {after_name}")
            handle.setAccessibleDescription(
                "Drag to resize adjacent panels. A panel can be collapsed by "
                "dragging the handle to the edge."
            )

    def restore_current(self) -> None:
        sizes = self._settings.get(self._orientation_key(), None)
        if not isinstance(sizes, (list, tuple)) or len(sizes) != self._splitter.count():
            return
        try:
            proportions = [max(0, min(10000, int(value))) for value in sizes]
        except (TypeError, ValueError, OverflowError):
            return
        if sum(proportions) <= 0:
            return
        self._splitter.setSizes(proportions)

    def _save(self, *_args) -> None:
        sizes = self._splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        proportions = [round(size * 10000 / total) for size in sizes]
        self._settings.set(self._orientation_key(), proportions)
