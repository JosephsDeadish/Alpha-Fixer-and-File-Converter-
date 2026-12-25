import numpy as np
import pytest
from PIL import Image

from src.core.texture_atlas_variants import (
    MAX_TEXTURE_LOD_LEVELS,
    generate_texture_lod_variants,
)


def test_lod_variants_use_synchronized_global_scales_and_preserve_alpha():
    pixels = np.zeros((8, 16, 4), dtype=np.uint8)
    pixels[:, :8] = (240, 20, 10, 255)
    pixels[:, 8:] = (20, 220, 80, 0)
    pixels[2:6, 3:7, 3] = 128
    source = Image.fromarray(pixels)
    original = np.asarray(source).copy()
    variants = generate_texture_lod_variants(source, levels=3)
    try:
        assert [level for level, _image in variants] == [1, 2, 3]
        assert [image.size for _, image in variants] == [(8, 4), (4, 2), (2, 1)]
        for (level, image) in variants:
            divisor = 2 ** level
            expected_alpha = source.getchannel("A").resize(
                image.size, Image.Resampling.NEAREST,
            )
            try:
                assert np.array_equal(
                    np.asarray(image)[:, :, 3], np.asarray(expected_alpha),
                )
            finally:
                expected_alpha.close()
        assert np.array_equal(np.asarray(source), original)
    finally:
        for _level, image in variants:
            image.close()
        source.close()


def test_lod_generation_stops_at_repeated_dimensions_and_validates_limits():
    source = Image.new("RGBA", (3, 1), (1, 2, 3, 90))
    variants = generate_texture_lod_variants(source, levels=MAX_TEXTURE_LOD_LEVELS)
    try:
        assert [image.size for _level, image in variants] == [(2, 1), (1, 1)]
    finally:
        for _level, image in variants:
            image.close()
        source.close()
    with Image.new("RGBA", (2, 2)) as image:
        with pytest.raises(ValueError, match="Invalid texture LOD"):
            generate_texture_lod_variants(image, levels=0)
        with pytest.raises(ValueError, match="Invalid texture LOD"):
            generate_texture_lod_variants(image, levels=True)
