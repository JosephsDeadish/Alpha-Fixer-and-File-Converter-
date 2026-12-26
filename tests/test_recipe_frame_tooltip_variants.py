"""Verify the visual recipe and GIF frame controls have cycling help."""
import pytest

from src.ui.tooltip_manager import _MODE_TIPS, _RECIPE_AND_FRAME_TIPS


@pytest.mark.parametrize("mode", ["Normal", "Beginner", "No Filter 🤬"])
@pytest.mark.parametrize("key", sorted(_RECIPE_AND_FRAME_TIPS))
def test_recipe_and_frame_help_has_distinct_variants(mode, key):
    variants = _MODE_TIPS[mode][0][key]
    assert len(variants) >= 2
    assert len(set(variants)) >= 2
    assert all(isinstance(text, str) and text.strip() for text in variants)
