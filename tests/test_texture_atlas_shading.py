import numpy as np
import pytest
from PIL import Image, ImageChops, ImageOps

from src.core.texture_atlas_shading import (
    MAX_SHADING_LAYERS, preserve_reference_shading, render_shading_layers,
)
from src.ui.atlas_details import import_layer, render_details


def test_reference_shading_matches_existing_material_transfer():
    with Image.new("RGB", (2, 1)) as material, Image.new("RGB", (2, 1)) as reference:
        material.putdata([(200, 80, 31), (15, 126, 201)])
        reference.putdata([(55, 33, 99), (250, 124, 80)])
        before = material.tobytes(), reference.tobytes()
        with ImageOps.grayscale(reference) as luminance:
            with Image.merge("RGB", (luminance, luminance, luminance)) as shade:
                with ImageChops.multiply(material, shade) as expected:
                    with preserve_reference_shading(material, reference) as actual:
                        assert actual.tobytes() == expected.tobytes()
        assert (material.tobytes(), reference.tobytes()) == before


def test_shading_layers_are_non_destructive_and_preserve_alpha_and_masks():
    pixels = np.array([[
        [100, 120, 140, 255], [100, 120, 140, 128],
        [17, 25, 30, 0], [100, 120, 140, 73],
    ]], dtype=np.uint8)
    with Image.fromarray(pixels, "RGBA") as base:
        with Image.new("L", base.size, 255) as permitted, Image.new("L", base.size, 255) as mask:
            permitted.putpixel((1, 0), 0)
            mask.putpixel((3, 0), 0)
            layer = {"kind": "highlight", "strength": 50, "visible": True, "mask": mask}
            with render_shading_layers(base, [layer], permitted_mask=permitted) as first:
                with render_shading_layers(base, [layer], permitted_mask=permitted) as second:
                    np.testing.assert_array_equal(np.asarray(first), np.asarray(second))
                output = np.asarray(first)
                assert output[0, 0, 0] > pixels[0, 0, 0]
                np.testing.assert_array_equal(output[0, 1:], pixels[0, 1:])
                np.testing.assert_array_equal(output[:, :, 3], pixels[:, :, 3])
            np.testing.assert_array_equal(np.asarray(base), pixels)


def test_shading_order_visibility_and_strength_are_independent():
    with Image.new("RGBA", (1, 1), (100, 100, 100, 128)) as base:
        highlight = {"kind": "highlight", "strength": 50, "visible": True}
        shadow = {"kind": "shadow", "strength": 50, "visible": True}
        with render_shading_layers(base, [highlight, shadow]) as a:
            with render_shading_layers(base, [shadow, highlight]) as b:
                assert a.getpixel((0, 0))[0] < b.getpixel((0, 0))[0]
                assert a.getpixel((0, 0))[3] == b.getpixel((0, 0))[3] == 128
        with render_shading_layers(base, [
            {**highlight, "visible": False}, {**shadow, "strength": 0}
        ]) as unchanged:
            assert unchanged.tobytes() == base.tobytes()


def test_details_pipeline_clips_shading_to_unlocked_regions_before_details(tmp_path):
    detail_path = tmp_path / "detail.png"
    with Image.new("RGBA", (1, 1), (0, 220, 0, 255)) as detail:
        detail.save(detail_path)
    layer = import_layer(str(detail_path))
    layer["x"], layer["y"] = 1, 0
    regions = [
        {"x": 0, "y": 0, "width": 3, "height": 1, "locked": False},
        {"x": 2, "y": 0, "width": 1, "height": 1, "locked": True},
    ]
    shading = [{"kind": "shadow", "strength": 50, "visible": True}]
    with Image.new("RGBA", (4, 1), (100, 100, 100, 80)) as base:
        with render_details(base, regions, [layer], shading_layers=shading) as output:
            assert output.getpixel((0, 0)) == (50, 50, 50, 80)
            assert output.getpixel((1, 0)) == (0, 220, 0, 80)
            assert output.getpixel((2, 0)) == (100, 100, 100, 80)
            assert output.getpixel((3, 0)) == (100, 100, 100, 80)
        assert base.getpixel((0, 0)) == (100, 100, 100, 80)


@pytest.mark.parametrize("layers", [
    [{"kind": "shadow", "strength": True, "visible": True}],
    [{"kind": "shadow", "strength": 101, "visible": True}],
    [{"kind": "other", "strength": 50, "visible": True}],
    [{"kind": "shadow", "strength": 50, "visible": 1}],
    [{"kind": "shadow", "strength": 50, "visible": True}] * (MAX_SHADING_LAYERS + 1),
])
def test_invalid_shading_layers_fail_closed(layers):
    with Image.new("RGBA", (1, 1)) as base:
        with pytest.raises(ValueError):
            render_shading_layers(base, layers)


def test_shading_rejects_mismatched_mask():
    with Image.new("RGBA", (2, 2)) as base, Image.new("L", (1, 1)) as mask:
        with pytest.raises(ValueError, match="mask"):
            render_shading_layers(
                base, [{"kind": "shadow", "strength": 50, "visible": True, "mask": mask}],
            )
