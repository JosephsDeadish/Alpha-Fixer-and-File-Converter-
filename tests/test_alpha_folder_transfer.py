import numpy as np
import pytest
from PIL import Image

from src.core.alpha_processor import (
    plan_alpha_folder_transfer,
    transfer_alpha_folders,
)


def _save_rgba(path, alpha, size=None):
    alpha = np.asarray(alpha, dtype=np.uint8)
    height, width = alpha.shape
    if size is None:
        size = (width, height)
    pixels = np.empty((size[1], size[0], 4), dtype=np.uint8)
    pixels[:, :, :3] = (17, 83, 149)
    with Image.fromarray(alpha, mode="L") as source_alpha:
        with source_alpha.resize(size, Image.Resampling.NEAREST) as resized:
            pixels[:, :, 3] = np.asarray(resized)
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.fromarray(pixels, mode="RGBA") as image:
        image.save(path)


def _save_rgb(path, size):
    pixels = np.empty((size[1], size[0], 3), dtype=np.uint8)
    pixels[:, :] = (12, 90, 201)
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.fromarray(pixels, mode="RGB") as image:
        image.save(path)


def test_folder_transfer_resizes_exact_alpha_and_mirrors_replacement_paths(tmp_path):
    originals = tmp_path / "originals"
    replacements = tmp_path / "replacements"
    output = tmp_path / "result"
    alpha = np.array([[0, 64], [128, 255]], dtype=np.uint8)
    _save_rgba(originals / "textures/hero.png", alpha)
    _save_rgba(originals / "unused.png", np.full((2, 2), 31, dtype=np.uint8))
    _save_rgb(replacements / "textures/hero.png", (4, 4))
    _save_rgb(replacements / "textures/unmatched.png", (3, 3))

    original_root, replacement_root, pairs, ambiguous, unmatched = (
        plan_alpha_folder_transfer(originals, replacements)
    )
    assert original_root == originals.resolve()
    assert replacement_root == replacements.resolve()
    assert len(pairs) == 1
    assert not ambiguous
    assert [path.relative_to(replacement_root).as_posix() for path in unmatched] == [
        "textures/unmatched.png"
    ]

    written = transfer_alpha_folders(originals, replacements, output)
    assert written == [output / "textures/hero.png"]
    with Image.open(written[0]) as result:
        result.load()
        pixels = np.asarray(result)
    np.testing.assert_array_equal(
        pixels[:, :, :3], np.full((4, 4, 3), (12, 90, 201), dtype=np.uint8)
    )
    expected = np.repeat(np.repeat(alpha, 2, axis=0), 2, axis=1)
    np.testing.assert_array_equal(pixels[:, :, 3], expected)
    assert not (output / "textures/unmatched.png").exists()
    assert sorted(path.relative_to(output).as_posix() for path in output.rglob("*.png")) == [
        "textures/hero.png"
    ]
    assert not (originals / "textures/hero.png").samefile(output / "textures/hero.png")


def test_folder_transfer_prioritizes_exact_relative_path_over_duplicate_basenames(
        tmp_path):
    originals = tmp_path / "originals"
    replacements = tmp_path / "replacements"
    _save_rgba(originals / "nested/hero.png", np.full((2, 2), 73, dtype=np.uint8))
    _save_rgba(originals / "other/hero.png", np.full((2, 2), 181, dtype=np.uint8))
    _save_rgb(replacements / "nested/hero.png", (2, 2))

    _, _, pairs, ambiguous, _ = plan_alpha_folder_transfer(originals, replacements)

    assert not ambiguous
    assert len(pairs) == 1
    assert pairs[0][0] == originals / "nested/hero.png"


def test_folder_transfer_rejects_ambiguous_basename_without_creating_output(tmp_path):
    originals = tmp_path / "originals"
    replacements = tmp_path / "replacements"
    output = tmp_path / "result"
    _save_rgba(originals / "one/hero.png", np.full((2, 2), 73, dtype=np.uint8))
    _save_rgba(originals / "two/hero.png", np.full((2, 2), 181, dtype=np.uint8))
    _save_rgb(replacements / "replacement/hero.png", (2, 2))

    _, _, pairs, ambiguous, _ = plan_alpha_folder_transfer(originals, replacements)
    assert not pairs
    assert len(ambiguous) == 1
    with pytest.raises(ValueError, match="Ambiguous"):
        transfer_alpha_folders(originals, replacements, output)
    assert not output.exists()


def test_folder_transfer_refuses_existing_output_directory(tmp_path):
    originals = tmp_path / "originals"
    replacements = tmp_path / "replacements"
    output = tmp_path / "result"
    _save_rgba(originals / "hero.png", np.full((2, 2), 73, dtype=np.uint8))
    _save_rgb(replacements / "hero.png", (2, 2))
    output.mkdir()

    with pytest.raises(ValueError, match="must not already exist"):
        transfer_alpha_folders(originals, replacements, output)


@pytest.mark.parametrize("same_folder", [True, False])
def test_folder_transfer_rejects_identical_or_nested_input_roots(
        tmp_path, same_folder):
    originals = tmp_path / "originals"
    replacements = originals if same_folder else originals / "replacements"
    originals.mkdir(parents=True)
    if not same_folder:
        replacements.mkdir()

    with pytest.raises(ValueError, match="separate and non-overlapping"):
        plan_alpha_folder_transfer(originals, replacements)
