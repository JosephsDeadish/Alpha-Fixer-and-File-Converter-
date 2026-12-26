from unittest.mock import Mock, patch

import pytest
from PyQt6.QtWidgets import (
    QApplication, QAbstractButton, QAbstractSpinBox, QComboBox, QListWidget,
    QLineEdit, QPlainTextEdit, QSlider, QTableView, QTableWidget, QTextEdit,
    QTreeWidget, QWidget,
)

from src.core.presets import PresetManager
from src.ui.alpha_tool import AlphaFixerTab
from src.ui.converter_tool import ConverterTab
from src.ui.gif_builder import GifBuilderDialog
from src.ui.selective_alpha_tool import SelectiveAlphaTool
from src.ui.texture_atlas_builder import TextureAtlasBuilder
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS
from src.ui.video_tool import VideoToolDialog


MODES = ("Normal", "Beginner", "No Filter 🤬")
CONTROL_TYPES = (
    QAbstractButton, QComboBox, QLineEdit, QPlainTextEdit, QSlider, QTextEdit,
    QListWidget, QTreeWidget, QTableView, QTableWidget, QAbstractSpinBox,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _settings():
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: default
    settings.get_shortcut_binding.side_effect = lambda key, default: default
    settings.get_custom_presets.return_value = []
    return settings


def test_six_tool_control_trees_have_registered_or_explicit_accessible_help(app):
    settings = _settings()
    constructors = (
        ("Alpha Fixer", lambda: AlphaFixerTab(PresetManager(settings), settings)),
        ("Converter", lambda: ConverterTab(settings)),
        ("Alpha Painter", SelectiveAlphaTool),
        ("GIF Builder", GifBuilderDialog),
        ("Video Builder", VideoToolDialog),
        ("Texture Atlas Builder", lambda: TextureAtlasBuilder(settings=settings)),
    )

    for tool_name, construct in constructors:
        root = construct()
        manager = TooltipManager(settings)
        if hasattr(root, "register_tooltips"):
            root.register_tooltips(manager)
        unresolved = []
        try:
            for widget in root.findChildren(QWidget):
                if not isinstance(widget, CONTROL_TYPES):
                    continue
                parent = widget.parentWidget()
                if isinstance(widget, QLineEdit) and isinstance(parent, QAbstractSpinBox):
                    continue
                if (
                    isinstance(widget, QAbstractButton)
                    and widget.objectName() == "qt_tableview_cornerbutton"
                ):
                    continue

                key = manager._widget_keys.get(id(widget))
                if key is None:
                    if not (
                        widget.accessibleName().strip()
                        or widget.accessibleDescription().strip()
                        or widget.toolTip().strip()
                    ):
                        unresolved.append(widget)
                    continue

                for mode in MODES:
                    variants = _MODE_TIPS[mode][0].get(key)
                    assert variants and len(variants) >= 2, (tool_name, key, mode)
                    assert all(isinstance(tip, str) and tip.strip() for tip in variants)

                if isinstance(widget, QAbstractButton):
                    assert widget.text().strip() or widget.accessibleName().strip(), (
                        tool_name, widget.objectName(),
                    )

            assert not unresolved, [
                (type(widget).__name__, widget.objectName())
                for widget in unresolved
            ]
        finally:
            if hasattr(root, "_project"):
                root._project.timer.stop()
                with patch.object(root._project, "allow_close", return_value=True):
                    root.close()
            else:
                root.close()
            root.deleteLater()
            app.processEvents()
