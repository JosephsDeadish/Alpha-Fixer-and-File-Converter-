import numpy as np
import pytest
from PIL import Image, ImageChops, ImageFilter, ImageOps

from src.core.atlas_processing import AtlasProcessingCancelled
from src.core import texture_atlas_shading as shading
from src.core.texture_atlas_shading import (
    MAX_SHADING_LAYERS, MAX_SHADING_PIXELS, create_height_map,
    create_shading_profile, directional_lighting_mask, height_to_normal_map,
    neutralize_texture_shading, paint_height_map, preserve_reference_shading,
    render_shading_layers,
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


def test_neutralize_texture_shading_reduces_broad_light_preserves_alpha_and_mask():
    pixels = np.empty((5, 32, 4), dtype=np.uint8)
    pixels[:, :16, :3] = (48, 32, 16)
    pixels[:, 16:, :3] = (160, 128, 96)
    pixels[:, :, 3] = np.arange(160, dtype=np.uint8).reshape(5, 32) + 60
    with Image.fromarray(pixels, "RGBA") as source, Image.new("L", source.size, 255) as mask:
        mask.paste(0, (0, 0, 16, 5))
        before = source.tobytes()
        with neutralize_texture_shading(source, radius=8, mask=mask) as neutralized:
            output = np.asarray(neutralized)
            assert output[:, 16:, :3].mean() < pixels[:, 16:, :3].mean()
            np.testing.assert_array_equal(output[:, :16], pixels[:, :16])
            np.testing.assert_array_equal(output[:, :, 3], pixels[:, :, 3])
        assert source.tobytes() == before
        with neutralize_texture_shading(source, strength=0) as unchanged:
            assert unchanged.tobytes() == before


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("masked", [False, True])
def test_neutralize_bands_match_full_image_reference(monkeypatch, mode, masked):
    rng = np.random.default_rng(814)
    channels = 4 if mode == "RGBA" else 3
    pixels = rng.integers(0, 256, (23, 31, channels), dtype=np.uint8)
    if mode == "RGBA":
        pixels[0, :, 3] = 0
        pixels[1, :, 3] = 1
    mask_values = rng.integers(0, 256, (23, 31), dtype=np.uint8)
    monkeypatch.setattr(shading, "_TILE_SIZE", 7)
    with Image.fromarray(pixels, mode) as image, Image.fromarray(mask_values, "L") as mask:
        with image.convert("RGB") as rgb, ImageOps.grayscale(rgb) as luminance:
            alpha = image.getchannel("A") if mode == "RGBA" else Image.new("L", image.size, 255)
            with alpha:
                weighted = np.rint(
                    np.asarray(luminance, dtype=np.float32)
                    * (np.asarray(alpha, dtype=np.float32) / 255)
                ).astype(np.uint8)
                with Image.fromarray(weighted, "L") as weighted_image, \
                        weighted_image.filter(ImageFilter.GaussianBlur(radius=3)) as blurred_weighted, \
                        alpha.filter(ImageFilter.GaussianBlur(radius=3)) as blurred_alpha:
                    field = np.asarray(blurred_weighted, dtype=np.float32)
                    coverage = np.asarray(blurred_alpha, dtype=np.float32) / 255
                    np.divide(field, coverage, out=field, where=coverage > 1e-4)
                    visible = np.asarray(alpha) > 0
                    target = float(np.median(field[visible]))
                    gain = np.ones_like(field, dtype=np.float32)
                    np.divide(target, field, out=gain, where=field > 1)
                    np.clip(gain, 0.5, 2.0, out=gain)
                    gain = 1 + (gain - 1) * 0.73
                    gain[~visible] = 1
                    source = np.asarray(rgb, dtype=np.float32)
                    corrected = np.clip(source * gain[:, :, None], 0, 255)
                    if masked:
                        coverage = np.asarray(mask, dtype=np.float32)[:, :, None] / 255
                        corrected = source * (1 - coverage) + corrected * coverage
                    expected = np.rint(corrected).astype(np.uint8)
                    with neutralize_texture_shading(
                            image, strength=73, radius=3, mask=mask if masked else None) as result:
                        np.testing.assert_array_equal(np.asarray(result)[:, :, :3], expected)
                        if mode == "RGBA":
                            np.testing.assert_array_equal(np.asarray(result)[:, :, 3], pixels[:, :, 3])


def test_4k_neutralization_bounds_numpy_image_conversions(monkeypatch):
    seen = []
    original_asarray = np.asarray

    def track_asarray(value, *args, **kwargs):
        if isinstance(value, Image.Image):
            seen.append(value.size)
        return original_asarray(value, *args, **kwargs)

    with Image.new("RGBA", (4096, 4096), (50, 80, 110, 200)) as image, \
            Image.new("L", image.size, 255) as mask:
        image.paste((120, 80, 50, 0), (0, 0, 10, 10))
        mask.paste(0, (100, 100, 110, 110))
        monkeypatch.setattr(shading.np, "asarray", track_asarray)
        with neutralize_texture_shading(image, radius=4, mask=mask) as result:
            assert result.getpixel((0, 0)) == (120, 80, 50, 0)
            assert result.getpixel((105, 105)) == (50, 80, 110, 200)
            assert result.getpixel((4095, 4095)) == (50, 80, 110, 200)
    assert seen
    assert all(width <= shading._TILE_SIZE and height <= shading._TILE_SIZE
               for width, height in seen)


@pytest.mark.parametrize("cancel_at", [1, 3, 7, 10, 14, 18])
def test_neutralization_cancellation_closes_partial_result(monkeypatch, cancel_at):
    monkeypatch.setattr(shading, "_TILE_SIZE", 4)
    with Image.new("RGBA", (8, 8), (40, 50, 60, 127)) as image:
        before = image.tobytes()
        checks = 0
        copies = []
        original_copy = Image.Image.copy

        def capture_copy(source):
            result = original_copy(source)
            if source is image:
                copies.append(result)
            return result

        def cancel():
            nonlocal checks
            checks += 1
            return checks >= cancel_at

        monkeypatch.setattr(Image.Image, "copy", capture_copy)
        with pytest.raises(AtlasProcessingCancelled):
            neutralize_texture_shading(image, cancel_check=cancel)
        assert image.tobytes() == before
        for result in copies:
            with pytest.raises(ValueError, match="closed"):
                result.getpixel((0, 0))


def test_neutralization_rejects_invalid_cancellation_callback():
    with Image.new("RGB", (1, 1)) as image, pytest.raises(ValueError, match="cancel_check"):
        neutralize_texture_shading(image, cancel_check=True)


@pytest.mark.parametrize("kwargs", [
    {"strength": True}, {"strength": 101}, {"radius": 0}, {"radius": 65},
])
def test_neutralize_texture_shading_rejects_invalid_controls(kwargs):
    with Image.new("RGBA", (2, 2)) as source, pytest.raises(ValueError):
        neutralize_texture_shading(source, **kwargs)


def test_neutralize_texture_shading_rejects_mismatched_masks():
    with Image.new("RGB", (2, 2)) as source, Image.new("L", (1, 1)) as mask:
        with pytest.raises(ValueError, match="mask"):
            neutralize_texture_shading(source, mask=mask)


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


@pytest.mark.parametrize(("style", "color", "blend_mode", "strength", "opacity", "expected"), [
    ("character highlight", (240, 160, 80), "normal", 50, 50, (135, 115, 95)),
    ("masonry shadow", (120, 90, 60), "multiply", 100, 100, (47, 35, 23)),
    ("furniture sheen", (80, 100, 120), "screen", 100, 100, (149, 161, 173)),
    ("fabric tint", (200, 100, 50), "overlay", 100, 100, (157, 78, 39)),
    ("foliage tint", (80, 200, 100), "multiply", 100, 100, (31, 78, 39)),
])
def test_rendered_material_styles_have_quantitative_color_results(
        style, color, blend_mode, strength, opacity, expected):
    del style  # Each case names a representative atlas material in pytest output.
    with Image.new("RGBA", (1, 1), (100, 100, 100, 73)) as base:
        layer = {
            "kind": "highlight", "strength": strength, "visible": True,
            "color": color, "blend_mode": blend_mode, "opacity": opacity,
        }
        with render_shading_layers(base, [layer]) as output:
            actual = output.getpixel((0, 0))
            np.testing.assert_allclose(actual[:3], expected, atol=1)
            assert actual[3] == 73


def test_shading_profiles_are_independent_editable_renderer_layers():
    first = create_shading_profile("character_soft_volume")
    second = create_shading_profile("character_soft_volume")
    assert len(first) == len(second) == 2
    first[0]["strength"] = 100
    first[0]["color"] = (0, 0, 0)
    first.append({"kind": "shadow", "strength": 1, "visible": True})
    assert second == [
        {
            "kind": "highlight", "strength": 24, "visible": True,
            "color": (255, 224, 190), "blend_mode": "screen",
        },
        {
            "kind": "shadow", "strength": 18, "visible": True,
            "color": (105, 76, 66), "blend_mode": "multiply",
        },
    ]
    assert create_shading_profile("woodland_canopy") != second
    with pytest.raises(ValueError):
        create_shading_profile("not-a-profile")


@pytest.mark.parametrize("profile", [
    "fabric_folds", "stone_masonry", "wood_furniture", "metal_armor", "terrain",
])
def test_material_profiles_are_editable_color_starting_points(profile):
    layers = create_shading_profile(profile)
    assert [layer["kind"] for layer in layers] == ["highlight", "shadow"]
    with Image.new("RGBA", (2, 1), (100, 100, 100, 73)) as base:
        with render_shading_layers(base, layers) as result:
            assert result.getpixel((0, 0)) != base.getpixel((0, 0))
            assert result.getpixel((0, 0))[3] == 73
    layers[0]["strength"] = 0
    assert create_shading_profile(profile)[0]["strength"] > 0


@pytest.mark.parametrize(("profile", "expected"), [
    ("character_soft_volume", (122, 115, 109, 255)),
    ("woodland_canopy", (102, 106, 96, 255)),
])
def test_named_shading_profiles_render_expected_starter_colors(profile, expected):
    with Image.new("RGBA", (1, 1), (100, 100, 100, 255)) as base:
        with render_shading_layers(base, create_shading_profile(profile)) as output:
            assert output.getpixel((0, 0)) == expected


def test_soft_masks_opacity_and_protection_preserve_unpainted_rgb():
    pixels = np.array([[
        [100, 80, 60, 255], [100, 80, 60, 255], [21, 32, 43, 0],
    ]], dtype=np.uint8)
    with Image.fromarray(pixels, "RGBA") as base, Image.new("L", base.size, 255) as mask:
        mask.putpixel((1, 0), 0)
        layer = {
            "kind": "highlight", "strength": 100, "visible": True,
            "opacity": 50, "color": (200, 160, 120), "mask": mask,
        }
        with render_shading_layers(base, [layer]) as output:
            rendered = np.asarray(output)
            assert tuple(rendered[0, 0]) == (150, 120, 90, 255)
            np.testing.assert_array_equal(rendered[0, 1:], pixels[0, 1:])


def test_json_style_rgb_list_is_renderable():
    layer = {
        "kind": "highlight", "strength": 100, "visible": True, "color": [20, 40, 60],
    }
    with Image.new("RGBA", (1, 1), (100, 100, 100, 255)) as base:
        with render_shading_layers(base, [layer]) as output:
            assert output.getpixel((0, 0)) == (20, 40, 60, 255)


def test_height_map_and_directional_lighting_mask_are_editable_and_directional():
    with create_height_map((3, 3), 128) as height_map:
        flat = directional_lighting_mask(height_map, azimuth=0, elevation=60)
        try:
            assert flat.getpixel((1, 1)) == 221
        finally:
            flat.close()
        for y in range(3):
            height_map.putpixel((0, y), 0)
            height_map.putpixel((1, y), 127)
            height_map.putpixel((2, y), 255)
        with directional_lighting_mask(height_map, azimuth=0, elevation=30) as light_from_right:
            with directional_lighting_mask(height_map, azimuth=180, elevation=30) as light_from_left:
                assert light_from_right.getpixel((1, 1)) < light_from_left.getpixel((1, 1))
                assert light_from_right.getpixel((1, 1)) != 0


def test_directional_lighting_tiles_match_across_tile_boundaries():
    with create_height_map((1025, 3), 128) as height_map:
        for y in range(height_map.height):
            for x, value in ((510, 10), (511, 20), (512, 30), (513, 40)):
                height_map.putpixel((x, y), value)
        with directional_lighting_mask(height_map, azimuth=0, elevation=30) as mask:
            assert mask.getpixel((511, 1)) == mask.getpixel((512, 1))


def test_depth_brush_modes_protect_pixels_and_keep_original():
    with Image.new("L", (24, 16), 128) as depth, Image.new("L", depth.size, 255) as mask:
        mask.putpixel((8, 8), 0)
        with paint_height_map(depth, [(8, 8)], mode="raise", size=8,
                              strength=40, permitted_mask=mask) as raised:
            assert raised.getpixel((9, 8)) == 168
            assert raised.getpixel((8, 8)) == 128
            assert raised.getpixel((0, 0)) == 128
            with paint_height_map(raised, [(9, 8)], mode="lower", size=4,
                                  strength=20) as lowered:
                assert lowered.getpixel((9, 8)) == 148
            with paint_height_map(raised, [(9, 8)], mode="flatten", size=4,
                                  strength=255, target=70) as flattened:
                assert flattened.getpixel((9, 8)) == 70
            with paint_height_map(raised, [(9, 8)], mode="smooth", size=8,
                                  strength=255) as smoothed:
                assert 128 < smoothed.getpixel((9, 8)) < 168
        assert depth.getpixel((9, 8)) == 128
        with paint_height_map(depth, [(3, 8), (20, 8)], mode="gradient",
                              size=4, strength=255, target=200,
                              permitted_mask=mask) as gradient:
            assert gradient.getpixel((3, 8)) == 0
            assert gradient.getpixel((20, 8)) == 200
            assert gradient.getpixel((8, 8)) == 128
            assert gradient.getpixel((12, 0)) == 128


def test_normal_export_axes_alpha_and_tile_boundaries():
    with Image.new("L", (1025, 3), 0) as depth, Image.new("L", depth.size, 73) as alpha:
        for y in range(depth.height):
            for x in range(depth.width):
                depth.putpixel((x, y), min(255, max(0, x - 500) * 10))
        with height_to_normal_map(depth, alpha) as normal:
            assert normal.size == depth.size
            assert normal.getpixel((0, 0)) == (128, 128, 255, 73)
            assert normal.getpixel((511, 1))[0] < 128
            assert normal.getpixel((511, 1)) == normal.getpixel((512, 1))
            assert normal.getchannel("A").tobytes() == alpha.tobytes()


def test_depth_brush_rejects_invalid_and_excessive_work():
    with Image.new("L", (20, 20), 128) as depth:
        with pytest.raises(ValueError, match="endpoints"):
            paint_height_map(depth, [(1, 1)], mode="gradient")
        with pytest.raises(ValueError, match="pixel-work"):
            paint_height_map(depth, [(5, 5)] * 4096, mode="raise", size=512)
        with Image.new("L", (1, 1)) as wrong, pytest.raises(ValueError, match="mask"):
            paint_height_map(depth, [(1, 1)], mode="raise", permitted_mask=wrong)


@pytest.mark.parametrize("kwargs", [
    {"azimuth": float("nan"), "elevation": 45},
    {"azimuth": 0, "elevation": 91},
    {"azimuth": 0, "elevation": 45, "ambient": -0.1},
])
def test_directional_lighting_rejects_invalid_parameters(kwargs):
    with create_height_map((1, 1)) as height_map, pytest.raises(ValueError):
        directional_lighting_mask(height_map, **kwargs)


@pytest.mark.parametrize("layer", [
    {"kind": "shadow", "strength": 50, "visible": True, "opacity": True},
    {"kind": "shadow", "strength": 50, "visible": True, "opacity": 101},
    {"kind": "shadow", "strength": 50, "visible": True, "color": (256, 0, 0)},
    {"kind": "shadow", "strength": 50, "visible": True, "color": (1, 2)},
    {"kind": "shadow", "strength": 50, "visible": True, "blend_mode": "unknown"},
    {"kind": "shadow", "strength": 50, "visible": True, "blend_mode": []},
])
def test_invalid_extended_shading_options_fail_closed(layer):
    with Image.new("RGBA", (1, 1)) as base, pytest.raises(ValueError):
        render_shading_layers(base, [layer])


def test_height_map_rejects_invalid_dimensions_and_values():
    for size, value in [((0, 1), 0), ((MAX_SHADING_PIXELS + 1, 1), 0), ((1, 1), 256)]:
        with pytest.raises(ValueError):
            create_height_map(size, value)


def test_height_map_accepts_exact_pixel_limit():
    with create_height_map((MAX_SHADING_PIXELS, 1)) as height_map:
        assert height_map.size == (MAX_SHADING_PIXELS, 1)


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


@pytest.mark.parametrize("size", [(129, 97), (1, 97), (129, 1)])
def test_tiled_shading_and_depth_match_single_tile(monkeypatch, size):
    rng = np.random.default_rng(42)
    width, height = size
    pixels = rng.integers(0, 256, (height, width, 4), dtype=np.uint8)
    pixels[0, 0, 3] = 0
    protection = rng.integers(0, 256, (height, width), dtype=np.uint8)
    protection[height // 2, width // 2] = 0
    with Image.fromarray(pixels, "RGBA") as base, \
            Image.fromarray(protection, "L") as permitted, \
            Image.fromarray(rng.integers(0, 256, (height, width), dtype=np.uint8), "L") as mask, \
            Image.fromarray(rng.integers(0, 256, (height, width), dtype=np.uint8), "L") as depth:
        layers = [
            {"kind": "highlight", "visible": True, "strength": 77, "mask": mask,
             "depth_map": depth, "softness": 9, "blend_mode": "screen", "opacity": 61},
            {"kind": "shadow", "visible": True, "strength": 83, "mask": mask,
             "depth_map": depth, "softness": 3, "blend_mode": "overlay",
             "color": (31, 170, 239)},
        ]
        before = base.tobytes(), permitted.tobytes(), mask.tobytes(), depth.tobytes()
        monkeypatch.setattr(shading, "_TILE_SIZE", 512)
        with render_shading_layers(base, layers, permitted_mask=permitted) as expected, \
                directional_lighting_mask(depth, azimuth=35, elevation=25) as light, \
                base.getchannel("A") as alpha, height_to_normal_map(depth, alpha) as normal:
            monkeypatch.setattr(shading, "_TILE_SIZE", 23)
            with render_shading_layers(base, layers, permitted_mask=permitted) as actual, \
                    directional_lighting_mask(depth, azimuth=35, elevation=25) as tiled_light, \
                    height_to_normal_map(depth, alpha) as tiled_normal:
                assert actual.tobytes() == expected.tobytes()
                assert tiled_light.tobytes() == light.tobytes()
                assert tiled_normal.tobytes() == normal.tobytes()
                output = np.asarray(actual)
                np.testing.assert_array_equal(output[:, :, 3], pixels[:, :, 3])
                protected = (protection == 0) | (pixels[:, :, 3] == 0)
                np.testing.assert_array_equal(output[protected], pixels[protected])
        assert (base.tobytes(), permitted.tobytes(), mask.tobytes(), depth.tobytes()) == before


def test_maximum_softness_matches_single_tile_across_boundaries(monkeypatch):
    rng = np.random.default_rng(17)
    with Image.new("RGBA", (453, 317), (81, 122, 153, 71)) as base, \
            Image.fromarray(rng.integers(0, 256, (317, 453), dtype=np.uint8), "L") as mask:
        layer = {"kind": "shadow", "visible": True, "strength": 90,
                 "mask": mask, "softness": 64}
        monkeypatch.setattr(shading, "_TILE_SIZE", 512)
        with render_shading_layers(base, [layer]) as expected:
            monkeypatch.setattr(shading, "_TILE_SIZE", 73)
            with render_shading_layers(base, [layer]) as actual:
                assert actual.tobytes() == expected.tobytes()


@pytest.mark.parametrize("operation", ["render", "lighting", "normal"])
def test_tiled_operations_report_progress_and_cancel(monkeypatch, operation):
    monkeypatch.setattr(shading, "_TILE_SIZE", 8)
    with Image.new("RGBA", (17, 9), (50, 80, 120, 71)) as base, \
            Image.new("L", base.size, 128) as depth, base.getchannel("A") as alpha:
        def run(**kwargs):
            if operation == "render":
                return render_shading_layers(
                    base, [{"kind": "highlight", "strength": 40, "visible": True,
                            "depth_map": depth, "softness": 2}], **kwargs)
            if operation == "lighting":
                return directional_lighting_mask(depth, azimuth=0, elevation=45, **kwargs)
            return height_to_normal_map(depth, alpha, **kwargs)

        progress = []
        with run(progress_callback=lambda done, total: progress.append((done, total))):
            assert progress == [(i, 6) for i in range(7)]
        progress.clear()
        with pytest.raises(AtlasProcessingCancelled):
            run(progress_callback=lambda done, total: progress.append((done, total)),
                cancel_check=lambda: bool(progress and progress[-1][0] == 2))
        assert progress[-1] == (2, 6)
        with pytest.raises(ValueError, match="callable"):
            run(progress_callback=1)
        with pytest.raises(AtlasProcessingCancelled):
            run(cancel_check=lambda: True)
        assert base.getpixel((0, 0)) == (50, 80, 120, 71)
        assert depth.getpixel((0, 0)) == 128
