import numpy as np
import pytest
from PIL import Image
import uuid

from src.core.texture_atlas_variants import (
    build_workspace_lod_export_plan,
    MAX_TEXTURE_LOD_LEVELS,
    generate_texture_lod_variants,
    save_texture_variant,
    validate_game_texture_export,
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


def test_workspace_lod_export_plan_uses_unique_stable_names_and_preflights(
        tmp_path):
    members = [
        {"atlas_id": str(uuid.uuid4()), "name": f"set-{index}/coat.atlas.json",
         "size": (64, 32)}
        for index in range(2)
    ]
    plan = build_workspace_lod_export_plan(
        members, tmp_path, 3, image_format="TGA", max_dimension=64,
        require_power_of_two=True,
    )
    assert len(plan) == 6
    assert len({item["path"] for item in plan}) == 6
    assert all(item["path"].suffix == ".tga" for item in plan)
    assert all(item["size"] in ((32, 16), (16, 8), (8, 4)) for item in plan)
    plan[0]["path"].touch()
    with pytest.raises(FileExistsError, match="already exist"):
        build_workspace_lod_export_plan(
            members, tmp_path, 3, image_format="TGA", max_dimension=64,
            require_power_of_two=True,
        )


def test_game_texture_export_checks_alpha_format_dimensions_and_suffix(tmp_path):
    with Image.new("RGBA", (8, 4), (30, 60, 90, 128)) as image:
        validate_game_texture_export(
            image, tmp_path / "coat.png", image_format="PNG",
            max_dimension=8, require_power_of_two=True,
        )
        validate_game_texture_export(
            image, tmp_path / "coat.tga", image_format="TGA",
            max_dimension=8,
        )
        with pytest.raises(ValueError, match="extension"):
            validate_game_texture_export(
                image, tmp_path / "coat.jpg", image_format="PNG",
            )
        with pytest.raises(ValueError, match="dimensions"):
            validate_game_texture_export(
                image, tmp_path / "coat.png", image_format="PNG",
                max_dimension=4,
            )
        target = tmp_path / "coat.tga"
        save_texture_variant(image, target, image_format="TGA")
        with Image.open(target) as exported:
            assert exported.mode == "RGBA"
            assert exported.getpixel((0, 0))[3] == 128
    with Image.new("RGBA", (7, 4), (30, 60, 90, 128)) as non_power_two:
        with pytest.raises(ValueError, match="powers of two"):
            validate_game_texture_export(
                non_power_two, tmp_path / "coat.png", image_format="PNG",
                require_power_of_two=True,
            )

    with Image.new("RGB", (4, 4), (5, 6, 7)) as opaque:
        with pytest.raises(ValueError, match="alpha channel"):
            validate_game_texture_export(
                opaque, tmp_path / "rgb.png", image_format="PNG",
            )
