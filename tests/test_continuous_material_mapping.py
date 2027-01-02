import numpy as np
import pytest
from PIL import Image

from src.core import continuous_material, texture_atlas


def _region(x, width, height):
    return {"x": x, "y": 0, "width": width, "height": height}


def test_repeating_wood_mapping_is_seam_continuous_across_placed_images():
    pixels = np.zeros((4, 9, 4), dtype=np.uint8)
    pixels[:, :, :3] = (120, 90, 60)
    pixels[:, :, 3] = 220
    pixels[0, 0, 3] = 0
    pixels[1, 2, 3] = 71
    pixels[2, 6, 3] = 143
    whole_source = Image.fromarray(pixels, "RGBA")
    left = whole_source.crop((0, 0, 5, 4))
    right = whole_source.crop((5, 0, 9, 4))
    material = Image.new("RGB", (3, 2))
    for y in range(2):
        for x, color in enumerate(((180, 90, 30), (130, 65, 20), (210, 115, 40))):
            material.putpixel((x, y), color)
    left_protected = Image.new("L", left.size, 0)
    left_protected.putpixel((2, 1), 255)
    right_protected = Image.new("L", right.size, 0)
    right_protected.putpixel((1, 2), 128)
    originals = (left.tobytes(), right.tobytes(), whole_source.tobytes(), material.tobytes())
    options = dict(repeat=True, preserve_shading=False, offset=(1, -1), rotation=0)

    result = continuous_material.apply_continuous_material(
        {"left": left, "right": right},
        {"left": [_region(0, 5, 4)], "right": [_region(0, 4, 4)]},
        material,
        origins={"left": (-4, 3), "right": (1, 3)},
        protected={"left": left_protected, "right": right_protected},
        **options,
    )
    expected = texture_atlas.apply_material_regions(
        whole_source,
        [
            {"x": 0, "y": 0, "width": 9, "height": 4},
            {"x": 0, "y": 0, "width": 5, "height": 4, "locked": True,
             "mask_runs": [[1, 2, 3]]},
            {"x": 5, "y": 0, "width": 4, "height": 4, "locked": True,
             "mask_runs": [[2, 1, 2]]},
        ],
        material,
        **options,
    )
    try:
        combined = np.concatenate((np.asarray(result["left"]), np.asarray(result["right"])), axis=1)
        assert np.array_equal(combined, np.asarray(expected))
        assert np.array_equal(combined[:, :, 3], pixels[:, :, 3])
        assert tuple(combined[1, 2]) == tuple(pixels[1, 2])
        assert tuple(combined[2, 6]) == tuple(pixels[2, 6])
        assert (left.tobytes(), right.tobytes(), whole_source.tobytes(), material.tobytes()) == originals
    finally:
        expected.close()
        for image in result.values():
            image.close()
        for image in (
            left, right, whole_source, material, left_protected, right_protected,
        ):
            image.close()


def test_relative_origins_shift_repeating_pattern_phase():
    sources = {
        "near": Image.new("RGBA", (2, 1), (10, 10, 10, 91)),
        "far": Image.new("RGBA", (2, 1), (10, 10, 10, 91)),
    }
    material = Image.new("RGB", (2, 1))
    material.putpixel((0, 0), (255, 0, 0))
    material.putpixel((1, 0), (0, 255, 0))
    result = continuous_material.apply_continuous_material(
        sources,
        {"near": [_region(0, 2, 1)], "far": [_region(0, 2, 1)]},
        material,
        origins={"near": (0, 0), "far": (5, 0)},
        preserve_shading=False,
    )
    try:
        assert result["near"].getpixel((0, 0))[:3] != result["far"].getpixel((0, 0))[:3]
        assert result["near"].getpixel((0, 0))[3] == 91
        assert result["far"].getpixel((0, 0))[3] == 91
    finally:
        for image in (*sources.values(), material, *result.values()):
            image.close()


def test_continuous_sampler_supports_independent_repeat_frequencies():
    source = Image.new("RGBA", (4, 4), (255, 255, 255, 151))
    material = Image.new("RGB", (2, 2))
    material.putdata([
        (255, 0, 0), (0, 255, 0),
        (0, 0, 255), (255, 255, 0),
    ])
    region = {"only": [_region(0, 4, 4)]}
    try:
        horizontal = continuous_material.apply_continuous_material(
            {"only": source}, region, material,
            repeat_x=2, preserve_shading=False,
        )["only"]
        vertical = continuous_material.apply_continuous_material(
            {"only": source}, region, material,
            repeat_y=2, preserve_shading=False,
        )["only"]
        defaults = continuous_material.apply_continuous_material(
            {"only": source}, region, material, preserve_shading=False,
        )["only"]
        assert horizontal.getpixel((1, 0)) == horizontal.getpixel((0, 0))
        assert defaults.getpixel((1, 0)) != defaults.getpixel((0, 0))
        assert vertical.getpixel((0, 1)) == vertical.getpixel((0, 0))
        assert defaults.getpixel((0, 1)) != defaults.getpixel((0, 0))
        assert horizontal.getpixel((0, 0))[3] == 151
        horizontal.close()
        vertical.close()
        defaults.close()
    finally:
        source.close()
        material.close()


def test_nonrepeating_contain_fit_preserves_uncovered_pixels_and_shared_seam():
    whole_source = Image.new("RGBA", (6, 4), (30, 50, 70, 137))
    left = whole_source.crop((0, 0, 3, 4))
    right = whole_source.crop((3, 0, 6, 4))
    material = Image.new("RGB", (3, 1))
    material.putpixel((0, 0), (240, 20, 10))
    material.putpixel((1, 0), (120, 25, 100))
    material.putpixel((2, 0), (10, 30, 240))
    before = left.tobytes(), right.tobytes()
    try:
        result = continuous_material.apply_continuous_material(
            {"left": left, "right": right},
            {
                "left": [_region(0, 3, 4)],
                "right": [_region(0, 3, 4)],
            },
            material,
            origins={"left": (0, 0), "right": (3, 0)},
            repeat=False,
            fit_mode="contain",
            preserve_shading=False,
        )
        expected = continuous_material.apply_continuous_material(
            {"whole": whole_source},
            {"whole": [_region(0, 6, 4)]},
            material,
            repeat=False,
            fit_mode="contain",
            preserve_shading=False,
        )["whole"]
        try:
            combined = np.concatenate(
                (np.asarray(result["left"]), np.asarray(result["right"])), axis=1
            )
            original = np.asarray(whole_source)
            assert np.array_equal(combined, np.asarray(expected))
            assert np.array_equal(combined[[0, 3]], original[[0, 3]])
            assert np.any(combined[1:3, :, :3] != original[1:3, :, :3])
            assert np.array_equal(combined[:, :, 3], original[:, :, 3])
            assert (left.tobytes(), right.tobytes()) == before
        finally:
            expected.close()
            for image in result.values():
                image.close()
    finally:
        left.close()
        right.close()
        whole_source.close()
        material.close()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("rotation", 30),
        ("offset", (1, 0)),
        ("bend", (0.25, 0)),
    ],
)
def test_nonrepeating_contain_rejects_transforms_that_break_fit_coverage(option, value):
    source = Image.new("RGBA", (4, 4), (25, 45, 65, 123))
    material = Image.new("RGB", (2, 1), (230, 15, 5))
    try:
        with pytest.raises(ValueError, match="contain fit does not support"):
            continuous_material.apply_continuous_material(
                {"only": source},
                {"only": [_region(0, 4, 4)]},
                material,
                repeat=False,
                fit_mode="contain",
                **{option: value},
            )
    finally:
        source.close()
        material.close()


def test_nonrepeating_stretch_fit_covers_plane_and_invalid_fit_mode_is_rejected():
    source = Image.new("RGBA", (4, 2), (25, 45, 65, 123))
    material = Image.new("RGB", (1, 2), (230, 15, 5))
    try:
        stretched = continuous_material.apply_continuous_material(
            {"only": source},
            {"only": [_region(0, 4, 2)]},
            material,
            repeat=False,
            fit_mode="stretch",
            preserve_shading=False,
        )["only"]
        try:
            assert np.all(np.asarray(stretched)[:, :, :3] == (230, 15, 5))
            assert np.all(np.asarray(stretched)[:, :, 3] == 123)
        finally:
            stretched.close()

        with pytest.raises(ValueError, match="Invalid planar material transform"):
            continuous_material.apply_continuous_material(
                {"only": source},
                {"only": [_region(0, 4, 2)]},
                material,
                fit_mode="unknown",
            )
    finally:
        source.close()
        material.close()


@pytest.mark.parametrize(("key", "value"), [
    ("repeat_x", 0), ("repeat_x", 33), ("repeat_x", True),
    ("repeat_y", -1), ("repeat_y", 1.5),
])
def test_continuous_sampler_rejects_invalid_repeat_frequencies(key, value):
    source = Image.new("RGBA", (2, 2))
    with pytest.raises(ValueError, match="Invalid planar material transform"):
        continuous_material.apply_continuous_material(
            {"only": source}, {"only": [_region(0, 2, 2)]}, source,
            **{key: value},
        )
    source.close()


def test_locked_regions_and_explicit_protection_override_unlocked_regions():
    source = Image.new("RGBA", (5, 3), (30, 40, 50, 180))
    source_before = source.tobytes()
    material = Image.new("RGB", (1, 1), (240, 20, 10))
    protected = Image.new("L", source.size, 0)
    protected.putpixel((1, 1), 255)
    result = continuous_material.apply_continuous_material(
        {"wood": source},
        {"wood": [
            {"x": 0, "y": 0, "width": 5, "height": 3},
            {"x": 3, "y": 0, "width": 1, "height": 3, "locked": True},
        ]},
        material,
        protected={"wood": protected},
        preserve_shading=False,
    )
    try:
        output = np.asarray(result["wood"])
        original = np.asarray(source)
        assert np.array_equal(output[1, 1], original[1, 1])
        assert np.array_equal(output[:, 3], original[:, 3])
        assert tuple(output[0, 0, :3]) == (240, 20, 10)
        assert source.tobytes() == source_before
    finally:
        result["wood"].close()
        source.close()
        material.close()
        protected.close()


def test_overlapping_regions_form_one_order_independent_opacity_blend():
    source = Image.new("RGBA", (4, 2), (20, 40, 60, 99))
    material = Image.new("RGB", (1, 1), (220, 240, 200))
    single = [{"x": 0, "y": 0, "width": 4, "height": 2}]
    overlaps = [
        {"x": 0, "y": 0, "width": 3, "height": 2},
        {"x": 1, "y": 0, "width": 3, "height": 2},
    ]
    try:
        expected = continuous_material.apply_continuous_material(
            {"src": source}, {"src": single}, material,
            opacity=0.5, preserve_shading=False,
        )["src"]
        forward = continuous_material.apply_continuous_material(
            {"src": source}, {"src": overlaps}, material,
            opacity=0.5, preserve_shading=False,
        )["src"]
        reverse = continuous_material.apply_continuous_material(
            {"src": source}, {"src": list(reversed(overlaps))}, material,
            opacity=0.5, preserve_shading=False,
        )["src"]
        try:
            assert forward.tobytes() == expected.tobytes()
            assert reverse.tobytes() == expected.tobytes()
            assert forward.getpixel((1, 0)) == (120, 140, 130, 99)
        finally:
            expected.close()
            forward.close()
            reverse.close()
    finally:
        source.close()
        material.close()


def test_invalid_regions_and_bounded_work_fail_before_sampling(monkeypatch):
    source = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
    material = Image.new("RGB", (1, 1), (255, 0, 0))
    before = source.tobytes()
    monkeypatch.setattr(continuous_material, "MAX_TOTAL_SAMPLE_PIXELS", 8)
    called = []
    monkeypatch.setattr(
        texture_atlas, "_material_map",
        lambda *args, **kwargs: called.append(True),
    )
    with pytest.raises(ValueError, match="sampling"):
        continuous_material.apply_continuous_material(
            {"one": source}, {"one": [_region(0, 4, 4)]}, material,
        )
    with pytest.raises(ValueError, match="integer"):
        continuous_material.apply_continuous_material(
            {"one": source},
            {"one": [{"x": 0, "y": 0, "width": True, "height": 4}]},
            material,
        )
    assert not called
    assert source.tobytes() == before
    source.close()
    material.close()


def test_sampler_failure_returns_no_partial_outputs_and_preserves_sources(monkeypatch):
    first = Image.new("RGBA", (2, 2), (20, 30, 40, 50))
    second = Image.new("RGBA", (2, 2), (60, 70, 80, 90))
    material = Image.new("RGB", (1, 1), "red")
    before = first.tobytes(), second.tobytes()
    calls = 0

    def fail_on_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("sampling failed")
        return sample(*args, **kwargs)

    sample = texture_atlas._material_map
    monkeypatch.setattr(texture_atlas, "_material_map", fail_on_second)
    with pytest.raises(RuntimeError, match="sampling failed"):
        continuous_material.apply_continuous_material(
            {"first": first, "second": second},
            {"first": [_region(0, 2, 2)], "second": [_region(0, 2, 2)]},
            material,
            preserve_shading=False,
        )
    assert (first.tobytes(), second.tobytes()) == before
    first.close()
    second.close()
    material.close()
