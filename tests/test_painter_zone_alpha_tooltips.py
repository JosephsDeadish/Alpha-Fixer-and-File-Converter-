"""Regressions for the Alpha Painter's active-zone alpha help."""

from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QHelpEvent
from PyQt6.QtWidgets import QApplication, QToolTip

from src.ui.selective_alpha_tool import SelectiveAlphaTool, _ZoneRow
from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS


MODES = ("Normal", "Beginner", "No Filter 🤬")
KEY = "sa_zone_alpha_spin"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_zone_alpha_variants_describe_save_applying_the_current_values():
    for mode in MODES:
        variants = _MODE_TIPS[mode][0][KEY]
        assert len(variants) >= 2
        assert any("lower-numbered zone wins" in variant.lower() for variant in variants)
        for variant in variants:
            text = variant.lower()
            assert "save" in text
            assert "appl" in text or "use" in text
            assert "save result" not in text
            assert "apply alpha zones" not in text
            assert "click apply" not in text
            assert "ps2" not in text


def test_zone_alpha_tooltips_follow_mode_changes_and_active_zone(app):
    settings = Mock()
    manager = TooltipManager(settings)
    painter = SelectiveAlphaTool()
    row = _ZoneRow(0)
    painter.register_tooltips(manager)
    row.register_tooltips(manager)
    event = QHelpEvent(QEvent.Type.ToolTip, QPoint(), QPoint())
    try:
        spin = painter._ze_alpha_spin
        painter._active_zone_combo.setCurrentIndex(0)
        spin.setValue(42)
        painter._active_zone_combo.setCurrentIndex(1)
        spin.setValue(200)
        painter._active_zone_combo.setCurrentIndex(0)
        assert spin.value() == 42
        assert painter._canvas._zone_alphas[1] == 200

        with patch.object(QToolTip, "showText") as show:
            for mode in MODES:
                settings.get.return_value = mode
                for widget in (spin, row._alpha_spin):
                    assert manager._widget_keys[id(widget)] == KEY
                    for index, variant in enumerate(_MODE_TIPS[mode][0][KEY]):
                        manager._last_shown_key = KEY
                        manager._shown_idx[KEY] = index
                        assert manager.eventFilter(widget, event)
                        assert show.call_args.args[1] == variant
            settings.get.return_value = "Off"
            show.reset_mock()
            assert manager.eventFilter(spin, event)
            show.assert_not_called()
    finally:
        row.close()
        row.deleteLater()
        painter.close()
        painter.deleteLater()
        app.processEvents()
