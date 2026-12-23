import json

import numpy as np
import pytest
from PIL import Image

from src.core.texture_atlas import (
    apply_material,
    correct_wrapping,
    correct_linked_edges,
    detect_regions,
    extract_region,
    extract_regions,
    load_project,
    polygon_mask,
    reconstruct_atlas,
    replace_region,
    replace_regions,
    save_extractions,
    save_project,
    tiled_preview,
)


def test_detection_extraction_and_reconstruction_keep_exact_rgba_and_uvs(tmp_path):
    pixels = np.zeros((14, 24, 4), dtype=np.uint8)
    pixels[2:10, 2:10] = (40, 100, 220, 91)
    pixels[2:10, 14:22] = (220, 50, 90, 173)
    original = Image.fromarray(pixels, "RGBA")
    regions = detect_regions(original, alpha_threshold=0, opaque_gutters=False)
    assert [(r["x"], r["y"], r["width"], r["height"]) for r in regions] == [
        (2, 2, 8, 8), (14, 2, 8, 8)
    ]
    assert np.array_equal(np.asarray(reconstruct_atlas(original, regions)),
                          np.asarray(original))
    extracted = extract_region(original, regions[0])
    assert extracted.getpixel((0, 0)) == (40, 100, 220, 91)
    assert np.array_equal(
        np.asarray(reconstruct_atlas(original, regions, {0: extracted})),
        np.asarray(original),
    )
    scaled = reconstruct_atlas(original, regions, upscale=2)
    assert scaled.size == (48, 28)
    assert scaled.getpixel((4, 4)) == original.getpixel((2, 2))
    with pytest.raises(ValueError, match="dimensions"):
        reconstruct_atlas(original, regions, {0: Image.new("RGBA", (2, 2))})
    with pytest.raises(ValueError, match="outside"):
        extract_region(original, {"x": 20, "y": 2, "width": 8, "height": 8})
    original.close()
    extracted.close()
    scaled.close()


def test_shape_aware_material_application_preserves_alpha_and_protected_pixels():
    original = Image.new("RGBA", (12, 12), (80, 90, 100, 177))
    material = Image.new("RGBA", (3, 3), (240, 40, 20, 255))
    region = {"name": "island", "x": 2, "y": 2, "width": 8, "height": 8}
    mask = polygon_mask((8, 8), [(0, 0), (7, 0), (0, 7)])
    result = apply_material(
        original, region, material, mask=mask, opacity=1, repeat=True,
        preserve_shading=False,
    )
    assert result.getpixel((0, 0))[:3] == (240, 40, 20)
    assert result.getpixel((7, 7))[:3] == (80, 90, 100)
    assert {result.getpixel((x, y))[3] for x in range(8) for y in range(8)} == {177}
    assert original.getpixel((2, 2)) == (80, 90, 100, 177)
    original.close()
    material.close()
    mask.close()
    result.close()


def test_repeated_material_offset_is_region_sized_and_preserves_source_alpha():
    original = Image.new("RGBA", (6, 3), (30, 40, 50, 173))
    material = Image.new("RGBA", (2, 1))
    material.putpixel((0, 0), (250, 10, 20, 255))
    material.putpixel((1, 0), (5, 230, 40, 255))
    region = {"name": "island", "x": 1, "y": 1, "width": 4, "height": 1}

    result = apply_material(
        original, region, material, repeat=True, offset=(1, 0),
        preserve_shading=False,
    )
    assert [result.getpixel((x, 0))[:3] for x in range(4)] == [
        (5, 230, 40), (250, 10, 20), (5, 230, 40), (250, 10, 20),
    ]
    assert np.all(np.asarray(result)[..., 3] == 173)
    original.close()
    material.close()
    result.close()


def test_material_scale_rejects_oversized_tile_before_resizing():
    original = Image.new("RGBA", (8, 8), (20, 30, 40, 150))
    material = Image.new("RGBA", (300, 300), (200, 80, 60, 255))
    region = {"name": "small", "x": 2, "y": 2, "width": 4, "height": 4}

    with pytest.raises(ValueError, match="pixel working limit"):
        apply_material(original, region, material, scale=16, repeat=True)
    assert original.getpixel((2, 2)) == (20, 30, 40, 150)
    original.close()
    material.close()


def test_polygon_region_extraction_and_replacement_respect_the_shape_mask():
    original = Image.new("RGBA", (12, 12), (20, 40, 60, 200))
    region = {
        "name": "triangle", "x": 2, "y": 2, "width": 8, "height": 8,
        "points": [[0, 0], [7, 0], [0, 7]],
    }
    extracted = extract_region(original, region)
    assert extracted.getpixel((1, 1))[3] == 200
    assert extracted.getpixel((7, 7))[3] == 0
    replacement = Image.new("RGBA", (8, 8), (200, 30, 50, 255))
    reconstructed = reconstruct_atlas(original, [region], {0: replacement})
    assert reconstructed.getpixel((3, 3)) == (200, 30, 50, 255)
    assert reconstructed.getpixel((9, 9)) == original.getpixel((9, 9))
    original.close()
    extracted.close()
    replacement.close()
    reconstructed.close()


def test_replace_region_fits_image_and_preserves_original_transparency():
    original = Image.new("RGBA", (8, 8), (20, 40, 60, 180))
    original.putpixel((3, 3), (20, 40, 60, 0))
    replacement = Image.new("RGBA", (2, 4), (200, 30, 50, 255))
    region = {"name": "island", "x": 1, "y": 1, "width": 4, "height": 4}
    result = replace_region(original, region, replacement)
    assert result.getpixel((2, 2)) == (200, 30, 50, 180)
    assert result.getpixel((3, 3))[3] == 0
    assert result.getpixel((0, 0)) == original.getpixel((0, 0))
    original.close()
    replacement.close()
    result.close()


def test_batch_replace_regions_preserves_positions_alpha_and_unmatched_regions():
    original = Image.new("RGBA", (12, 8), (20, 40, 60, 180))
    original.putpixel((8, 3), (20, 40, 60, 0))
    first = Image.new("RGBA", (2, 2), (200, 30, 50, 255))
    second = Image.new("RGBA", (2, 2), (10, 200, 80, 255))
    regions = [
        {"name": "first", "x": 1, "y": 1, "width": 4, "height": 4},
        {"name": "second", "x": 7, "y": 1, "width": 4, "height": 4},
        {"name": "untouched", "x": 0, "y": 0, "width": 1, "height": 1},
    ]
    result = replace_regions(original, regions, {0: first, "second": second})
    assert result.getpixel((2, 2)) == (200, 30, 50, 180)
    assert result.getpixel((8, 3))[3] == 0
    assert result.getpixel((9, 2)) == (10, 200, 80, 180)
    assert result.getpixel((0, 0)) == original.getpixel((0, 0))
    original.close()
    first.close()
    second.close()
    result.close()


def test_wrapping_blends_edges_and_corners_once_while_protecting_alpha():
    pixels = np.zeros((8, 10, 4), dtype=np.uint8)
    pixels[..., 3] = 137
    pixels[:, 0, :3] = (0, 20, 40)
    pixels[:, -1, :3] = (200, 220, 240)
    pixels[0, :, :3] = (20, 40, 60)
    pixels[-1, :, :3] = (180, 200, 220)
    original = Image.fromarray(pixels, "RGBA")
    protected = Image.new("L", original.size, 0)
    protected.putpixel((0, 2), 255)
    result = correct_wrapping(
        original, horizontal=True, vertical=True, blend_width=2, protected=protected
    )
    array = np.asarray(result)
    assert np.array_equal(array[:2, 0], array[:2, -1])
    assert np.array_equal(array[3:, 0], array[3:, -1])
    assert np.array_equal(array[0], array[-1])
    assert array[2, 0, 3] == 137
    assert np.array_equal(array[2, 0], pixels[2, 0])
    assert np.array_equal(np.asarray(original), pixels)
    preview = tiled_preview(result, 3, 2)
    assert preview.size == (30, 16)
    assert preview.getpixel((0, 0)) == result.getpixel((0, 0))
    original.close()
    protected.close()
    result.close()
    preview.close()


def test_tiled_preview_mirrors_alternate_columns_and_rows_without_mutating_source():
    pixels = np.array(
        [
            [[1, 2, 3, 4], [5, 6, 7, 8]],
            [[9, 10, 11, 12], [13, 14, 15, 16]],
        ],
        dtype=np.uint8,
    )
    original = Image.fromarray(pixels, "RGBA")
    preview = tiled_preview(original, 2, 2, mirror_x=True, mirror_y=True)
    expected = np.concatenate(
        [
            np.concatenate([pixels, pixels[:, ::-1]], axis=1),
            np.concatenate([pixels[::-1], pixels[::-1, ::-1]], axis=1),
        ],
        axis=0,
    )
    assert np.array_equal(np.asarray(preview), expected)
    assert np.array_equal(np.asarray(original), pixels)
    original.close()
    preview.close()


@pytest.mark.parametrize("mirror_x,mirror_y", [(1, False), (False, None)])
def test_tiled_preview_requires_boolean_mirror_modes(mirror_x, mirror_y):
    original = Image.new("RGBA", (2, 2), (10, 20, 30, 40))
    with pytest.raises(ValueError, match="Tile preview"):
        tiled_preview(original, mirror_x=mirror_x, mirror_y=mirror_y)
    original.close()


def test_linked_edge_correction_preserves_alpha_and_unlinked_pixels():
    pixels = np.zeros((8, 12, 4), dtype=np.uint8)
    pixels[..., :] = (10, 20, 30, 77)
    pixels[2:6, 3, :3] = (20, 40, 60)
    pixels[2:6, 7, :3] = (220, 200, 180)
    image = Image.fromarray(pixels, "RGBA")
    first = {"name": "left", "x": 1, "y": 2, "width": 3, "height": 4}
    second = {"name": "right", "x": 7, "y": 2, "width": 3, "height": 4}

    corrected = correct_linked_edges(
        image, first, "right", second, "left", blend_width=2
    )
    result = np.asarray(corrected)
    assert np.array_equal(result[2:6, 3, :3], result[2:6, 7, :3])
    assert np.array_equal(result[..., 3], pixels[..., 3])
    assert np.array_equal(result[:, :1], pixels[:, :1])
    assert np.array_equal(result[:, 4:7], pixels[:, 4:7])
    assert np.array_equal(result[:, 9:], pixels[:, 9:])
    assert np.array_equal(np.asarray(image), pixels)

    reversed_result = correct_linked_edges(
        image, first, "right", second, "left", reverse_alignment=True
    )
    reversed_pixels = np.asarray(reversed_result)
    assert np.array_equal(reversed_pixels[2, 3, :3], reversed_pixels[5, 7, :3])
    assert np.array_equal(reversed_pixels[5, 3, :3], reversed_pixels[2, 7, :3])
    image.close()
    corrected.close()
    reversed_result.close()


def test_linked_edge_correction_respects_irregular_region_mask():
    image = Image.new("RGBA", (10, 6), (0, 0, 0, 123))
    for y in range(4):
        image.putpixel((3, y + 1), (20, 30, 40, 123))
        image.putpixel((6, y + 1), (220, 210, 200, 123))
    first = {
        "name": "triangle", "x": 0, "y": 1, "width": 4, "height": 4,
        "points": [[0, 0], [3, 0], [0, 3]],
    }
    second = {"name": "rectangle", "x": 6, "y": 1, "width": 2, "height": 4}

    corrected = correct_linked_edges(image, first, "right", second, "left")
    assert corrected.getpixel((3, 1))[:3] == corrected.getpixel((6, 1))[:3]
    for y in range(2, 5):
        assert corrected.getpixel((3, y)) == image.getpixel((3, y))
        assert corrected.getpixel((6, y)) == image.getpixel((6, y))
    image.close()
    corrected.close()


def test_linked_opposite_edges_of_one_region_limit_overlapping_blend_bands():
    pixels = np.zeros((8, 10, 4), dtype=np.uint8)
    pixels[..., 3] = 91
    pixels[2:6, 2, :3] = (0, 20, 40)
    pixels[2:6, 7, :3] = (200, 220, 240)
    image = Image.fromarray(pixels, "RGBA")
    region = {"name": "connected", "x": 2, "y": 2, "width": 6, "height": 4}

    corrected = correct_linked_edges(
        image, region, "left", region, "right", blend_width=8
    )
    result = np.asarray(corrected)
    assert np.array_equal(result[2:6, 2, :3], result[2:6, 7, :3])
    assert np.array_equal(result[..., 3], pixels[..., 3])
    assert np.array_equal(result[2:6, 4:6], pixels[2:6, 4:6])
    image.close()
    corrected.close()


def test_project_template_and_batch_extraction_persist_safely(tmp_path):
    image = Image.new("RGBA", (8, 8), (10, 20, 30, 40))
    regions = [
        {"name": "Face/Front", "x": 0, "y": 0, "width": 4, "height": 4},
        {"name": "Face/Front", "x": 4, "y": 4, "width": 4, "height": 4},
    ]
    project = tmp_path / "atlas.atlas.json"
    save_project(project, str(tmp_path / "atlas.png"), image.size, regions,
                 {"wrap_horizontal": True, "strength": 0.6})
    loaded = load_project(project)
    assert loaded["regions"] == regions
    assert loaded["settings"]["wrap_horizontal"] is True
    extracted = extract_regions(image, regions)
    assert [name for name, _ in extracted] == ["Face_Front", "Face_Front_2"]
    outputs = save_extractions(tmp_path / "regions", extracted)
    sizes = []
    for path in outputs:
        with Image.open(path) as piece:
            sizes.append(piece.size)
    assert sizes == [(4, 4), (4, 4)]
    with pytest.raises(FileExistsError):
        save_extractions(tmp_path / "regions", extracted)

    raw = json.loads(project.read_text())
    raw["regions"][0]["x"] = -1
    project.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="outside"):
        load_project(project)
    image.close()
    for _, piece in extracted:
        piece.close()
