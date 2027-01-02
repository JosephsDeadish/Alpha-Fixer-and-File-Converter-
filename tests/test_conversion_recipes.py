"""Tests for ordered File Converter recipe operations."""
import json

import pytest
from PIL import Image

from src.core.conversion_recipes import (
    apply_recipe,
    recipe_may_add_alpha,
    recipe_target_format,
    resolve_folder_references,
    validate_recipe,
)
from src.core.file_converter import convert_file
from src.core.worker import ConverterWorker


def test_recipe_validation_normalizes_steps_and_final_format():
    recipe = validate_recipe({
        "name": "  Web export  ",
        "steps": [
            {"operation": "resize", "width": 12, "height": 8},
            {"operation": "edge_cleanup", "radius": 2},
            {"operation": "convert", "format": "WEBP"},
        ],
    })

    assert recipe == {
        "name": "Web export",
        "steps": [
            {"operation": "resize", "width": 12, "height": 8, "resampling": "lanczos"},
            {"operation": "edge_cleanup", "radius": 2, "alpha_threshold": 0},
            {"operation": "convert", "format": "WEBP"},
        ],
    }
    assert recipe_target_format(recipe, "PNG") == "WEBP"
    assert not recipe_may_add_alpha(recipe)
    assert json.loads(json.dumps(recipe)) == recipe


@pytest.mark.parametrize("steps", [
    [{"operation": "unknown"}],
    [{"operation": "resize", "width": True, "height": 4}],
    [{"operation": "resize", "width": 9000, "height": 9000}],
    [{"operation": "convert", "format": "PNG"}, {"operation": "edge_cleanup"}],
])
def test_recipe_rejects_unknown_unsafe_or_misordered_steps(steps):
    with pytest.raises(ValueError):
        validate_recipe({"name": "invalid", "steps": steps})


def test_recipe_applies_channel_copy_and_resize_in_order():
    source = Image.new("RGBA", (2, 1))
    source.putdata([(10, 80, 200, 255), (30, 100, 220, 255)])
    recipe = {
        "name": "Channel resize",
        "steps": [
            {"operation": "channel", "source": "R", "target": "A"},
            {"operation": "resize", "width": 4, "height": 1, "resampling": "nearest"},
        ],
    }

    result = apply_recipe(source, recipe)

    assert result.size == (4, 1)
    assert [result.getpixel((x, 0))[3] for x in range(4)] == [10, 10, 30, 30]
    assert source.getpixel((0, 0)) == (10, 80, 200, 255)
    result.close()
    source.close()


def test_recipe_transfers_reference_alpha_and_keeps_source_unchanged(tmp_path):
    reference_path = tmp_path / "reference.png"
    with Image.new("RGBA", (2, 1)) as reference:
        reference.putdata([(0, 0, 0, 0), (0, 0, 0, 200)])
        reference.save(reference_path)
    source = Image.new("RGB", (2, 1), (70, 90, 110))
    recipe = {
        "name": "Alpha",
        "steps": [{
            "operation": "alpha_transfer",
            "reference_path": str(reference_path),
            "placement": "stretch",
        }],
    }

    result = apply_recipe(source, recipe)

    assert result.mode == "RGBA"
    assert [result.getpixel((x, 0))[3] for x in range(2)] == [0, 200]
    assert source.mode == "RGB"
    assert recipe_may_add_alpha(recipe)
    result.close()
    source.close()


def test_convert_file_applies_recipe_before_staged_format_save(tmp_path):
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    with Image.new("RGBA", (2, 1)) as source:
        source.putdata([(12, 80, 170, 255), (24, 90, 180, 255)])
        source.save(source_path)
    recipe = {
        "name": "Pixelated alpha",
        "steps": [
            {"operation": "channel", "source": "R", "target": "A"},
            {"operation": "resize", "width": 4, "height": 1, "resampling": "nearest"},
        ],
    }

    convert_file(str(source_path), str(output_path), "PNG", recipe=recipe)

    with Image.open(output_path) as result:
        assert result.size == (4, 1)
        assert [result.getpixel((x, 0))[3] for x in range(4)] == [12, 12, 24, 24]


def test_converter_worker_runs_recipe_through_existing_batch_output_routing(tmp_path):
    source_path = tmp_path / "sources" / "nested" / "source.png"
    output_path = tmp_path / "outputs" / "nested" / "source.png"
    source_path.parent.mkdir(parents=True)
    with Image.new("RGB", (2, 1), (20, 40, 60)) as source:
        source.save(source_path)
    worker = ConverterWorker(
        files=[str(source_path)],
        target_format="PNG",
        target_ext=".png",
        output_dir=str(tmp_path / "outputs"),
        input_root=str(tmp_path / "sources"),
        recipe={
            "name": "Batch size",
            "steps": [{"operation": "resize", "width": 6, "height": 3}],
        },
    )

    worker.run()

    with Image.open(output_path) as output:
        assert output.size == (6, 3)


def test_recipe_alpha_transfer_uses_alpha_safe_batch_fallback():
    recipe = {
        "name": "Preserve alpha",
        "steps": [{
            "operation": "alpha_transfer",
            "reference_path": "/unused/reference.png",
        }],
    }
    worker = ConverterWorker(
        files=[],
        target_format="JPEG",
        target_ext=".jpg",
        recipe=recipe,
    )

    assert worker._resolve_effective_target("unused.png") == (
        "PNG", ".png", "JPEG cannot preserve recipe transparency — auto-saved as PNG."
    )


def test_alpha_channel_swap_uses_alpha_safe_batch_fallback():
    recipe = {"name": "Swap", "steps": [
        {"operation": "channel", "source": "A", "target": "R", "channel_operation": "swap"},
    ]}
    worker = ConverterWorker([], "JPEG", ".jpg", recipe=recipe)
    assert recipe_may_add_alpha(recipe)
    assert worker._resolve_effective_target("unused.png")[0] == "PNG"
    per_source_worker = ConverterWorker(
        ["unused.png"], "JPEG", ".jpg", recipes_by_source={"unused.png": recipe},
    )
    assert per_source_worker._resolve_effective_target("unused.png")[0] == "PNG"


@pytest.mark.parametrize("mode,pixels,expected", [
    ("L", [0, 170], [0, 170]),
    ("RGB", [(0, 0, 0), (255, 255, 255)], [0, 255]),
    ("RGBA", [(0, 0, 0, 42), (255, 255, 255, 80)], [42, 80]),
])
def test_reference_uses_luminance_when_image_has_no_alpha(tmp_path, mode, pixels, expected):
    reference = tmp_path / "reference.png"
    with Image.new(mode, (2, 1)) as image:
        image.putdata(pixels)
        image.save(reference)
    recipe = {"name": "Alpha", "steps": [
        {"operation": "alpha_transfer", "reference_path": str(reference)},
    ]}
    with Image.new("RGB", (2, 1)) as source, apply_recipe(source, recipe) as output:
        assert [output.getpixel((x, 0))[3] for x in range(2)] == expected


@pytest.mark.parametrize("policy", ["skip", "keep_both"])
def test_converter_worker_collision_policies_preserve_existing_output(tmp_path, policy):
    source_path = tmp_path / "source.png"
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    output_path = output_dir / "source.png"
    with Image.new("RGB", (2, 1), (200, 100, 50)) as source:
        source.save(source_path)
    with Image.new("RGB", (2, 1), (1, 2, 3)) as prior:
        prior.save(output_path)
    previous_bytes = output_path.read_bytes()
    worker = ConverterWorker(
        files=[str(source_path)],
        target_format="PNG",
        target_ext=".png",
        output_dir=str(output_dir),
        collision_policy=policy,
    )

    worker.run()

    assert output_path.read_bytes() == previous_bytes
    if policy == "keep_both":
        with Image.open(output_dir / "source (2).png") as copy:
            assert copy.getpixel((0, 0)) == (200, 100, 50)


def test_converter_worker_does_not_rewrite_identical_destination(tmp_path):
    source_path = tmp_path / "source.png"
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    output_path = output_dir / "source.png"
    with Image.new("RGB", (2, 1), (40, 80, 120)) as source:
        source.save(source_path)
    convert_file(str(source_path), str(output_path), "PNG")
    before_inode = output_path.stat().st_ino
    details = []
    worker = ConverterWorker(
        files=[str(source_path)],
        target_format="PNG",
        target_ext=".png",
        output_dir=str(output_dir),
    )
    worker.file_done.connect(lambda _path, _ok, detail: details.append(detail))

    worker.run()

    assert output_path.stat().st_ino == before_inode
    assert any("Unchanged" in detail for detail in details)


def test_recipe_alpha_transfer_rejects_missing_reference(tmp_path):
    recipe = {
        "name": "Missing",
        "steps": [{
            "operation": "alpha_transfer",
            "reference_path": str(tmp_path / "missing.png"),
        }],
    }
    with Image.new("RGB", (1, 1), (1, 2, 3)) as source:
        with pytest.raises((FileNotFoundError, OSError)):
            apply_recipe(source, recipe)


def _folder_recipe(folder):
    return {"name": "Folder alpha", "steps": [
        {"operation": "alpha_transfer", "reference_folder": str(folder)},
    ]}


def test_folder_references_are_resolved_per_file_and_preserve_directories(tmp_path):
    sources, references, output = (tmp_path / name for name in ("sources", "references", "out"))
    for folder in (sources, references):
        (folder / "nested").mkdir(parents=True)
    paths = []
    for relative, alpha in (("a.png", 30), ("nested/b.png", 140)):
        source = sources / relative
        paths.append(str(source))
        with Image.new("RGB", (1, 1), (12, 34, 56)) as image:
            image.save(source)
        with Image.new("RGBA", (1, 1), (0, 0, 0, alpha)) as image:
            image.save(references / relative)
    recipe = _folder_recipe(references)
    resolved = resolve_folder_references(recipe, str(sources), paths)
    worker = ConverterWorker(
        paths, "PNG", ".png", output_dir=str(output), input_root=str(sources),
        recipe=recipe, recipes_by_source=resolved,
    )
    worker.run()
    for relative, alpha in (("a.png", 30), ("nested/b.png", 140)):
        with Image.open(output / relative) as image:
            assert image.getpixel((0, 0)) == (12, 34, 56, alpha)


def test_folder_references_reject_ambiguous_missing_and_outside_sources(tmp_path):
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    (references / "one").mkdir(parents=True)
    (references / "two").mkdir()
    source = sources / "a.png"
    with Image.new("RGBA", (1, 1)) as image:
        image.save(source)
        image.save(references / "one" / "a.png")
        image.save(references / "two" / "a.png")
    recipe = _folder_recipe(references)
    with pytest.raises(ValueError, match="Ambiguous"):
        resolve_folder_references(recipe, str(sources), [str(source)])
    with pytest.raises(ValueError, match="No alpha reference"):
        resolve_folder_references(recipe, str(sources), [str(sources / "missing.png")])
    with pytest.raises(ValueError, match="inside"):
        resolve_folder_references(recipe, str(sources), [str(tmp_path / "outside.png")])
    with pytest.raises(ValueError, match="reviewed"):
        ConverterWorker([str(source)], "PNG", ".png", recipe=recipe)


@pytest.mark.parametrize("policy", ["overwrite", "skip", "keep_both"])
def test_folder_reference_tree_never_becomes_output(tmp_path, policy):
    sources, references = tmp_path / "sources", tmp_path / "references"
    sources.mkdir()
    references.mkdir()
    source = sources / "a.png"
    reference = references / "a.png"
    with Image.new("RGBA", (1, 1), (12, 34, 56, 78)) as image:
        image.save(source)
        image.save(reference)
    before = reference.read_bytes()
    recipe = _folder_recipe(references)
    errors = []
    worker = ConverterWorker(
        [str(source)], "PNG", ".png", output_dir=str(references), recipe=recipe,
        recipes_by_source=resolve_folder_references(recipe, str(sources), [str(source)]),
        collision_policy=policy,
    )
    worker.file_done.connect(lambda _source, ok, detail: errors.append((ok, detail)))
    worker.run()
    assert reference.read_bytes() == before
    assert len(list(references.iterdir())) == 1
    assert errors and not errors[0][0] and "reference folder" in errors[0][1]
