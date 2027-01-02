"""Converter tooltip registry regressions without constructing a Qt window."""

import ast
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.ui.converter_tool import ConverterTab
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


ROOT = Path(__file__).resolve().parents[1]

NEW_CONTROLS = {
    "_capability_lbl": "runtime_capability",
    "_btn_resume_batch": "conv_resume_batch",
    "_btn_asset_browser": "asset_browser_controls",
    "_advanced_status": "conv_advanced_status",
    "_advanced_toggle": "conv_advanced_toggle",
    "_dds_variant_combo": "conv_dds_variant",
    "_dds_array_layer_check": "conv_dds_layer_check",
    "_dds_array_layer_spin": "conv_dds_layer_index",
    "_tim_palette_check": "conv_tim_palette_check",
    "_tim_palette_spin": "conv_tim_palette_index",
    "_btn_retry_failed": "conv_retry_failed",
    "_btn_keep_failed": "conv_keep_failed",
    "_btn_skip_failed": "conv_remove_failed",
    "_btn_export_failures": "conv_export_failures",
    "_compare": "conv_compare",
    "_btn_dock_back": "conv_redock",
    "_gif_speed_slider": "conv_gif_speed",
    "_recipe_source_root_edit": "conv_recipe_source_root",
    "_btn_recipe_source_root": "conv_recipe_source_root_browse",
}


def _module(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


class ConverterTooltipRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modes = {
            mode: _MODE_TIPS[mode][0]
            for mode in ("Normal", "Beginner", "No Filter 🤬")
        }

    def test_registered_converter_keys_have_nonempty_mode_variants(self):
        converter = _module("src/ui/converter_tool.py")
        tab = next(node for node in converter.body
                   if isinstance(node, ast.ClassDef) and node.name == "ConverterTab")
        register = next(node for node in tab.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == "register_tooltips")
        keys = [
            ast.literal_eval(node.args[1])
            for node in ast.walk(register)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "register"
        ]
        self.assertTrue(keys)
        self.assertEqual(set(self.modes), {"Normal", "Beginner", "No Filter 🤬"})
        for mode, tips in self.modes.items():
            for key in keys:
                with self.subTest(mode=mode, key=key):
                    self.assertTrue(tips.get(key))
                    self.assertTrue(all(isinstance(tip, str) and tip.strip()
                                        for tip in tips[key]))

    def test_metadata_variants_explain_page_and_format_limits(self):
        for mode, tips in self.modes.items():
            with self.subTest(mode=mode):
                variants = tips["keep_metadata_check"]
                self.assertTrue(any(
                    all(term in tip.lower() for term in
                        ("dpi", "jpeg", "png", "webp", "tiff", "avif", "page 1"))
                    for tip in variants
                ))


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def converter(app):
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: default
    settings.get_shortcut_binding.side_effect = lambda key, default: default
    tab = ConverterTab(settings)
    yield tab
    tab.close()
    tab.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
def test_new_controls_resolve_all_variants_and_preserve_accessibility(app, converter, mode):
    settings = Mock()
    settings.get.return_value = mode
    manager = TooltipManager(settings)
    controls = {getattr(converter, name): key for name, key in NEW_CONTROLS.items()}
    before = {
        widget: (widget.accessibleName(), widget.accessibleDescription(), widget.isEnabled())
        for widget in controls
    }
    converter.register_tooltips(manager)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    with patch.object(QToolTip, "showText") as show:
        for widget, key in controls.items():
            name, description, enabled = before[widget]
            assert manager._widget_keys[id(widget)] == key
            assert widget.accessibleName() == name
            assert widget.accessibleDescription() == (description or _MODE_TIPS["Normal"][0][key][0])
            assert widget.isEnabled() == enabled
            assert not widget.toolTip()
            variants = _MODE_TIPS[mode][0][key]
            assert len(variants) >= 2
            for index, variant in enumerate(variants):
                manager._last_shown_key = key
                manager._shown_idx[key] = index
                assert manager.eventFilter(widget, event)
                assert show.call_args.args[1] == variant

    settings.get.return_value = "Off"
    with patch.object(QToolTip, "showText") as show:
        for widget in controls:
            assert manager.eventFilter(widget, event)
            assert widget.accessibleDescription()
        show.assert_not_called()


def test_new_control_help_describes_important_limits():
    expected = {
        "conv_advanced_toggle": ("hide", "settings"),
        "conv_dds_variant": ("auto", "rgb", "rgba", "imagemagick"),
        "conv_dds_layer_check": ("dx10", "bc1", "bc5", "preview", "thumbnail", "gif builder"),
        "conv_dds_layer_index": ("0", "2047"),
        "conv_tim_palette_check": ("tim", "non-tim", "direct-color", "preview", "thumbnail", "gif builder"),
        "conv_tim_palette_index": ("clut", "row-major"),
        "conv_retry_failed": ("queue", "failed", "conversion"),
        "conv_keep_failed": ("queue", "failed"),
        "conv_remove_failed": ("queue", "failed"),
        "conv_export_failures": ("text", "json"),
        "conv_compare": ("left", "right", "preview"),
        "conv_redock": ("preview", "converter"),
        "conv_gif_speed": ("preview", "100%", "normal"),
    }
    for mode in ("Normal", "Beginner", "No Filter 🤬"):
        for key, terms in expected.items():
            for tip in _MODE_TIPS[mode][0][key]:
                assert all(term in tip.lower() for term in terms), (mode, key, tip)
                if key == "conv_tim_palette_index":
                    assert "0" in tip or "zero" in tip.lower()


if __name__ == "__main__":
    unittest.main()
