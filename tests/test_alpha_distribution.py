"""Alpha histogram, distribution, and stats panel regression tests."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication, QLabel

from src.ui.alpha_tool import AlphaFixerTab, _AlphaPreviewLoader


@pytest.mark.parametrize(
    "values, counts, percentages",
    [
        ([0, 0, 1, 64, 254, 255], (2, 3, 1), (33.3, 50.0, 16.7)),
        ([0, 0], (2, 0, 0), (100.0, 0.0, 0.0)),
        ([128], (0, 1, 0), (0.0, 100.0, 0.0)),
        ([255, 255], (0, 0, 2), (0.0, 0.0, 100.0)),
    ],
)
def test_alpha_histogram_and_distribution(values, counts, percentages):
    with Image.new("RGBA", (len(values), 1)) as image:
        image.putdata([(1, 2, 3, value) for value in values])
        stats = _AlphaPreviewLoader._alpha_stats(image)

    expected_histogram = [values.count(value) for value in range(256)]
    assert stats["histogram"] == expected_histogram
    for name, count, percent in zip(("transparent", "partial", "opaque"), counts, percentages):
        assert stats[f"{name}_count"] == count
        assert stats[f"{name}_percent"] == percent
    assert (stats["min"], stats["max"]) == (min(values), max(values))
    assert stats["mean"] == sum(values) / len(values)
    assert stats["percent_nonzero"] == round(100 * sum(v != 0 for v in values) / len(values), 1)


def test_rgb_input_is_opaque_and_original_stays_open():
    with Image.new("RGB", (2, 1), "red") as image:
        stats = _AlphaPreviewLoader._alpha_stats(image)
        assert image.getpixel((0, 0)) == (255, 0, 0)
    assert stats["histogram"] == [0] * 255 + [2]
    assert (stats["transparent_count"], stats["partial_count"], stats["opaque_count"]) == (0, 0, 2)


def test_stats_labels_show_distribution_histogram_and_handle_legacy_stats():
    app = QApplication.instance() or QApplication([])
    panel = SimpleNamespace(
        _compare=SimpleNamespace(set_stats=Mock()),
        _before_stats_lbl=QLabel(),
        _after_stats_lbl=QLabel(),
    )
    with Image.new("RGBA", (4, 1)) as image:
        image.putdata([(0, 0, 0, value) for value in (0, 64, 128, 255)])
        stats = _AlphaPreviewLoader._alpha_stats(image)
    legacy = {"min": 0, "max": 255, "mean": 111.75, "percent_nonzero": 75.0}

    AlphaFixerTab._on_stats_ready(panel, stats, legacy)
    panel._compare.set_stats.assert_called_once_with(stats, legacy)
    before = panel._before_stats_lbl
    assert "mean<br><b>111.8</b>" in before.text()
    assert "Transparent<br><b>1 (25.0%)</b>" in before.text()
    assert "Partial<br><b>2 (50.0%)</b>" in before.text()
    assert "Opaque<br><b>1 (25.0%)</b>" in before.text()
    assert "Histogram<br>0–127<br>█·█·<br>128–255<br>█··█" in before.text()
    assert "0–15: 1" in before.toolTip()
    assert "64–79: 1" in before.toolTip()
    assert "240–255: 1" in before.toolTip()
    assert "0–15: 1 ████████" in before.toolTip()
    assert "16–31: 0 ·" in before.toolTip()
    assert "Transparent: 1 pixels (25.0%)" in before.accessibleDescription()
    assert "Partial: 2 pixels (50.0%)" in before.accessibleDescription()
    assert "Opaque: 1 pixels (25.0%)" in before.accessibleDescription()
    assert before.accessibleDescription() == before.toolTip()
    assert "111.8" in panel._after_stats_lbl.text()
    assert not panel._after_stats_lbl.toolTip()

    AlphaFixerTab._on_stats_ready(panel, legacy, {})
    assert "Histogram" not in before.text()
    assert not before.toolTip()
    assert not before.accessibleDescription()
    assert not panel._after_stats_lbl.text()
    app.processEvents()


def test_histogram_bars_are_normalized_and_large_counts_can_wrap():
    app = QApplication.instance() or QApplication([])
    panel = SimpleNamespace(
        _compare=SimpleNamespace(set_stats=Mock()),
        _before_stats_lbl=QLabel(),
        _after_stats_lbl=QLabel(),
    )
    histogram = [0] * 256
    histogram[0], histogram[16] = 4, 1
    stats = {
        "min": 0, "max": 16, "mean": 3.2,
        "histogram": histogram,
        "transparent_count": 123456789, "transparent_percent": 50.0,
    }
    AlphaFixerTab._on_stats_ready(panel, stats, {})
    assert "0–15: 4 ████████" in panel._before_stats_lbl.toolTip()
    assert "16–31: 1 ██" in panel._before_stats_lbl.toolTip()
    assert "123,\u200b456,\u200b789" in panel._before_stats_lbl.text()
    app.processEvents()
