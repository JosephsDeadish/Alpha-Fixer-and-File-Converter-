import copy
import json

import pytest
from PIL import Image

from src.core.texture_atlas_shading import (
    MAX_SHADING_LAYERS, create_shading_profile, render_shading_layers,
)
from src.core.texture_atlas_shading_layers import (
    encode_shading_depth_map, materialize_shading_layers, resize_shading_layers,
    shading_region_mask, validate_shading_layers,
)
from src.ui.atlas_details import render_details


def test_serialized_region_snapshot_composes_without_changing_source():
    region = {
        "x": 0, "y": 0, "width": 4, "height": 2, "locked": False,
        "mask_runs": [[0, 0, 3], [1, 0, 2]],
    }
    locked = {"x": 1, "y": 0, "width": 1, "height": 1, "locked": True}
    encoded = shading_region_mask((4, 2), region)
    layers = [{"kind": "shadow", "strength": 50, "visible": True, "mask": encoded}]
    restored = json.loads(json.dumps(layers))
    region["mask_runs"] = [[0, 3, 4]]
    with Image.new("RGBA", (4, 2), (100, 100, 100, 128)) as base:
        base.putpixel((0, 1), (12, 34, 56, 0))
        before = base.tobytes()
        with materialize_shading_layers(restored, base.size) as materialized:
            mask = materialized[0]["mask"]
            with render_details(base, [region, locked], [], shading_layers=materialized) as output:
                # The current unlocked shapes and locked regions still restrict
                # the captured mask, even after region edits.
                assert output.tobytes() == before
            with render_details(base, [locked], [], shading_layers=materialized) as output:
                # With only locked regions, no unlocked area is eligible.
                assert output.tobytes() == before
            with render_details(base, [], [], shading_layers=materialized) as output:
                assert output.getpixel((0, 0)) == (50, 50, 50, 128)
                assert output.getpixel((3, 0)) == (100, 100, 100, 128)
                assert output.getpixel((0, 1)) == (12, 34, 56, 0)
        with pytest.raises(ValueError):
            mask.getpixel((0, 0))
        assert base.tobytes() == before
    assert restored == layers


def test_snapshot_intersects_overlapping_locked_region():
    region = {"x": 0, "y": 0, "width": 3, "height": 1}
    locked = {"x": 1, "y": 0, "width": 1, "height": 1, "locked": True}
    layers = [{
        "kind": "highlight", "strength": 100, "visible": True,
        "mask": shading_region_mask((4, 1), region),
    }]
    with Image.new("RGBA", (4, 1), (30, 40, 50, 100)) as base:
        with materialize_shading_layers(layers, base.size) as materialized:
            with render_details(base, [region, locked], [], shading_layers=materialized) as result:
                assert [result.getpixel((x, 0)) for x in range(4)] == [
                    (255, 255, 255, 100), (30, 40, 50, 100),
                    (255, 255, 255, 100), (30, 40, 50, 100),
                ]


def test_serialized_layer_visibility_strength_and_order():
    layers = [
        {"kind": "highlight", "strength": 50, "visible": True, "mask": None},
        {"kind": "shadow", "strength": 50, "visible": True, "mask": None},
    ]
    with Image.new("RGBA", (1, 1), (100, 100, 100, 80)) as base:
        def render(state):
            with materialize_shading_layers(state, base.size) as materialized:
                with render_details(base, [], [], shading_layers=materialized) as output:
                    return output.getpixel((0, 0))

        assert render(layers) == (88, 88, 88, 80)
        assert render(list(reversed(layers))) == (152, 152, 152, 80)
        layers[0]["visible"] = False
        layers[1]["strength"] = 0
        assert render(layers) == base.getpixel((0, 0))


def test_optional_renderer_fields_roundtrip_with_legacy_defaults():
    legacy = {"kind": "highlight", "strength": 70, "visible": True}
    layer = {
        "kind": "shadow", "strength": 80, "visible": True,
        "opacity": 35, "color": [30, 80, 120], "blend_mode": "screen",
        "mask": shading_region_mask((2, 1), {"x": 0, "y": 0, "width": 1, "height": 1}),
    }
    layers = [legacy, layer]
    restored = json.loads(json.dumps(layers))
    assert validate_shading_layers(restored, (2, 1)) == layers
    with Image.new("RGBA", (2, 1), (60, 90, 120, 128)) as base:
        with materialize_shading_layers(restored, base.size) as materialized:
            assert materialized[0]["mask"] is None
            assert materialized[1]["color"] == (30, 80, 120)
            with render_details(base, [], [], shading_layers=materialized) as result:
                colored = result.tobytes()
        altered = copy.deepcopy(restored)
        altered[1]["opacity"] = 0
        with materialize_shading_layers(altered, base.size) as materialized:
            with render_details(base, [], [], shading_layers=materialized) as result:
                assert result.tobytes() != colored
    assert layers[0] == legacy
    assert restored == layers


def test_depth_map_directional_render_roundtrip_resize_and_protection():
    with Image.new("L", (4, 2)) as depth:
        for x, value in enumerate((0, 64, 128, 255)):
            for y in range(depth.height):
                depth.putpixel((x, y), value)
        layer = {
            "kind": "highlight", "strength": 100, "visible": True,
            "depth_map": encode_shading_depth_map(depth),
            "azimuth": 0, "elevation": 30, "ambient": 10, "softness": 0,
        }
    serialized = json.loads(json.dumps([layer]))
    assert validate_shading_layers(serialized, (4, 2)) == [layer]
    with pytest.raises(ValueError):
        validate_shading_layers(serialized, (4097, 4096))
    with pytest.raises(ValueError):
        resize_shading_layers(serialized, (4, 2), (4097, 4096))
    resized = resize_shading_layers(serialized, (4, 2), (8, 4))
    assert validate_shading_layers(resized, (8, 4)) == resized

    with Image.new("RGBA", (4, 2), (80, 100, 120, 123)) as base:
        base.putpixel((0, 1), (80, 100, 120, 0))
        with Image.new("L", base.size, 255) as permitted:
            permitted.putpixel((3, 0), 0)
            with materialize_shading_layers(serialized, base.size) as materialized:
                with render_shading_layers(
                    base, materialized, permitted_mask=permitted,
                ) as from_right:
                    right_value = from_right.getpixel((2, 0))[0]
                materialized[0]["azimuth"] = 180
                with render_shading_layers(
                    base, materialized, permitted_mask=permitted,
                ) as from_left:
                    assert from_left.getpixel((2, 0))[0] != right_value
                    assert from_left.getpixel((3, 0)) == base.getpixel((3, 0))
                    assert from_left.getpixel((0, 1)) == base.getpixel((0, 1))
                    with from_left.getchannel("A") as alpha:
                        with base.getchannel("A") as original_alpha:
                            assert alpha.tobytes() == original_alpha.tobytes()


@pytest.mark.parametrize("blend_mode", ["normal", "multiply", "screen", "overlay", "add"])
def test_optional_blend_modes_remain_renderable(blend_mode):
    layers = json.loads(json.dumps([{
        "kind": "highlight", "strength": 30, "visible": True,
        "color": [12, 34, 56], "blend_mode": blend_mode,
    }]))
    with Image.new("RGBA", (1, 1), (100, 100, 100, 80)) as base:
        with materialize_shading_layers(layers, base.size) as materialized:
            with render_details(base, [], [], shading_layers=materialized) as output:
                assert output.getpixel((0, 0))[3] == 80


@pytest.mark.parametrize("name", ["character_soft_volume", "woodland_canopy"])
def test_profile_json_roundtrip_renders_like_original(name):
    profile = create_shading_profile(name)
    profile[0]["opacity"] = 63
    assert all("mask" not in layer for layer in profile)
    restored = json.loads(json.dumps(profile))
    validate_shading_layers(restored, (2, 1))
    with Image.new("RGBA", (2, 1), (80, 120, 160, 123)) as base:
        original = base.tobytes()
        with render_details(base, [], [], shading_layers=profile) as expected:
            with materialize_shading_layers(restored, base.size) as materialized:
                assert all(layer["mask"] is None for layer in materialized)
                with render_details(base, [], [], shading_layers=materialized) as actual:
                    assert actual.tobytes() == expected.tobytes()
                    assert actual.getpixel((0, 0))[3] == 123
        assert base.tobytes() == original


@pytest.mark.parametrize("changes", [
    {"strength": True}, {"strength": 101}, {"visible": 1},
    {"kind": "other"}, {"mask": "not base64!"}, {"unexpected": 1},
    {"opacity": True}, {"opacity": 101}, {"blend_mode": "invalid"},
    {"color": (1, 2, 3)}, {"color": [1, 2, True]}, {"color": [1, 2, 256]},
])
def test_invalid_serialized_layers_fail_closed(changes):
    layer = {"kind": "shadow", "strength": 50, "visible": True, "mask": None}
    layer.update(changes)
    with pytest.raises(ValueError):
        validate_shading_layers([layer], (4, 2))


def test_masks_must_match_size_and_layers_are_bounded():
    layer = {
        "kind": "shadow", "strength": 50, "visible": True,
        "mask": shading_region_mask((4, 2), {"x": 0, "y": 0, "width": 1, "height": 1}),
    }
    original = copy.deepcopy(layer)
    with pytest.raises(ValueError):
        validate_shading_layers([layer], (2, 4))
    with pytest.raises(ValueError):
        validate_shading_layers([layer] * (MAX_SHADING_LAYERS + 1), (4, 2))
    assert layer == original
    with pytest.raises(ValueError):
        shading_region_mask((4, 2), {"x": 0, "y": 0, "width": 1, "height": 1, "locked": True})
    with pytest.raises(ValueError):
        shading_region_mask((4, 2), {
            "x": 0, "y": 0, "width": 2, "height": 2,
            "points": [[0, 0], [1, 0], [2, 1]],
        })
