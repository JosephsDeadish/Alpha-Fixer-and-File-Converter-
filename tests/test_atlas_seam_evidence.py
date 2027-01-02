"""Candidate evidence is collected from the actual atlas detection pass."""
import numpy as np
import pytest

from src.core import alpha_processor
from src.core.alpha_processor import (
    AtlasDetectionCancelled,
    capture_atlas_evidence,
    detect_atlas_cells,
)


def scan(alpha, **kwargs):
    expected = detect_atlas_cells(alpha, **kwargs)
    with capture_atlas_evidence() as evidence:
        cells = detect_atlas_cells(alpha, **kwargs)
    assert type(cells) is list
    assert cells == expected
    return cells, evidence


def test_transparent_faint_tolerance_and_minimum():
    alpha = np.full((14, 22), 20, dtype=np.uint8)
    alpha[2:10, 2:10] = 255
    alpha[2:10, 12:20] = 255
    cells, evidence = scan(alpha, alpha_threshold=20, seam_tolerance=1)
    assert cells == [(2, 2, 8, 8), (12, 2, 8, 8)]
    assert evidence["method"] == "transparent"
    assert evidence["transparent"]["rows"] == {
        "edge": {"count": 2, "samples": [(0, 2), (10, 4)]},
        "interior": {"count": 0, "samples": []},
    }
    assert evidence["transparent"]["columns"] == {
        "edge": {"count": 2, "samples": [(0, 2), (20, 2)]},
        "interior": {"count": 1, "samples": [(10, 2)]},
    }
    alpha[5, 10] = 255
    _, strict = scan(alpha, alpha_threshold=20, seam_tolerance=1)
    _, tolerant = scan(alpha, alpha_threshold=20, seam_tolerance=.9)
    assert strict["transparent"]["columns"]["interior"]["samples"] == [(11, 1)]
    assert tolerant["transparent"]["columns"]["interior"]["samples"] == [(10, 2)]
    cells, filtered = scan(alpha, alpha_threshold=20, seam_tolerance=.9, min_size=9)
    assert cells == []
    assert filtered["method"] == "inconclusive"
    assert filtered["transparent"] == tolerant["transparent"]
    _, below = scan(alpha, alpha_threshold=19)
    assert below["method"] == "inconclusive"


def test_opaque_gutters_and_strong_boundary_methods():
    rng = np.random.default_rng(42)
    rgb = np.full((24, 24, 3), (20, 110, 220), dtype=np.uint8)
    for y in (2, 14):
        for x in (2, 14):
            rgb[y:y + 8, x:x + 8] = rng.integers(40, 220, (8, 8, 3), dtype=np.uint8)
    alpha = np.full((24, 24), 255, dtype=np.uint8)
    cells, evidence = scan(alpha, rgb=rgb)
    assert len(cells) == 4
    assert evidence["method"] == "opaque_gutters"
    assert evidence["opaque_gutters"]["rows"]["edge"]["samples"] == [(0, 2), (22, 2)]
    assert evidence["opaque_gutters"]["columns"]["interior"]["samples"] == [(10, 4)]
    assert "opaque_boundaries" not in evidence

    rgb = np.zeros((20, 20, 3), dtype=np.uint8)
    rgb[:10, :10] = (255, 0, 0)
    rgb[:10, 10:] = (0, 255, 0)
    rgb[10:, :10] = (0, 0, 255)
    rgb[10:, 10:] = (255, 255, 0)
    cells, evidence = scan(np.full((20, 20), 255, dtype=np.uint8), rgb=rgb)
    assert len(cells) == 4
    assert evidence["method"] == "opaque_boundaries"
    for axis in ("rows", "columns"):
        assert evidence["opaque_boundaries"][axis] == {
            "count": 1, "accepted": 1, "samples": [(10, 1, 10, True)]
        }


def test_single_axis_ambiguous_and_empty_inputs():
    alpha = np.zeros((12, 24), dtype=np.uint8)
    alpha[2:10, 2:10] = alpha[2:10, 14:22] = 255
    cells, evidence = scan(alpha)
    assert len(cells) == 2
    assert evidence["method"] == "transparent"
    assert evidence["transparent"]["rows"]["interior"]["count"] == 0
    assert evidence["transparent"]["columns"]["interior"]["samples"] == [(10, 4)]
    uniform = np.full((16, 16), 255, dtype=np.uint8)
    cells, evidence = scan(uniform, rgb=np.full((16, 16, 3), 127, dtype=np.uint8))
    assert not cells
    assert evidence["method"] == "inconclusive"
    assert evidence["opaque_gutters"]["rows"]["edge"]["samples"] == [(0, 16)]
    assert evidence["opaque_boundaries"]["rows"]["count"] == 0
    for invalid in (np.zeros((0, 3), dtype=np.uint8), np.zeros(3, dtype=np.uint8)):
        cells, evidence = scan(invalid)
        assert cells == []
        assert evidence == {"method": "inconclusive"}
    for shape in ((1, 16), (16, 1)):
        cells, evidence = scan(np.full(shape, 255, dtype=np.uint8),
                               rgb=np.full((*shape, 3), 127, dtype=np.uint8))
        assert cells == []
        assert evidence["method"] == "inconclusive"


def test_candidate_output_is_bounded_even_for_many_runs():
    alpha = np.tile(np.array([0, 255], dtype=np.uint8), (8, 2000))
    _, evidence = scan(alpha, min_size=4)
    runs = evidence["transparent"]["columns"]
    assert runs["edge"]["count"] == 1
    assert runs["interior"]["count"] == 1999
    assert len(runs["interior"]["samples"]) == 8
    assert runs["interior"]["samples"][:2] == [(2, 1), (4, 1)]


def test_strong_boundary_candidates_report_edge_minimum_filter():
    alpha = np.full((20, 20), 255, dtype=np.uint8)
    rgb = np.zeros((20, 20, 3), dtype=np.uint8)
    rgb[:2, :] = (255, 0, 0)
    rgb[2:10, :] = (0, 255, 0)
    rgb[10:, :] = (0, 0, 255)
    rgb[:, 10:, :] = 255 - rgb[:, 10:, :]
    _, evidence = scan(alpha, rgb=rgb, min_size=4)
    rows = evidence["opaque_boundaries"]["rows"]
    assert rows == {"count": 2, "accepted": 1,
                    "samples": [(2, 1, 2, False), (10, 1, 10, True)]}


def test_subtle_consistent_color_boundaries_are_detected():
    alpha = np.full((16, 16), 255, dtype=np.uint8)
    rgb = np.empty((16, 16, 3), dtype=np.uint8)
    rgb[:8, :8] = (40, 40, 40)
    rgb[:8, 8:] = (50, 50, 50)
    rgb[8:, :8] = (60, 60, 60)
    rgb[8:, 8:] = (70, 70, 70)

    cells, evidence = scan(alpha, rgb=rgb)

    assert cells == [(0, 0, 8, 8), (8, 0, 8, 8),
                     (0, 8, 8, 8), (8, 8, 8, 8)]
    assert evidence["method"] == "opaque_boundaries"


def test_partial_line_texture_contrast_does_not_create_grid_splits():
    alpha = np.full((32, 32), 255, dtype=np.uint8)
    rgb = np.full((32, 32, 3), (20, 30, 40), dtype=np.uint8)
    y, x = np.indices(alpha.shape)
    foreground = (
        ((x >= 8) & (x < 22) & (y >= 8) & (y < 13))
        | ((x >= 8) & (x < 13) & (y >= 13) & (y < 24))
    )
    rgb[foreground] = (180, 90, 45)

    cells, evidence = scan(alpha, rgb=rgb)

    assert cells == []
    assert evidence["method"] == "inconclusive"
    assert evidence["opaque_boundaries"]["rows"]["count"] == 0
    assert evidence["opaque_boundaries"]["columns"]["count"] == 0


def test_capture_resets_on_exception_and_nesting():
    with capture_atlas_evidence() as outer:
        with pytest.raises(RuntimeError):
            with capture_atlas_evidence() as inner:
                detect_atlas_cells(np.ones((4, 4), dtype=np.uint8))
                raise RuntimeError()
        assert inner["method"] == "inconclusive"
        assert not outer
        detect_atlas_cells(np.ones((4, 4), dtype=np.uint8))
        assert outer["method"] == "inconclusive"


def test_cancel_check_is_cooperative_and_stops_batched_work():
    alpha = np.full((600, 600), 255, dtype=np.uint8)
    checks = 0

    def cancel_during_batches():
        nonlocal checks
        checks += 1
        return checks >= 3

    with pytest.raises(AtlasDetectionCancelled):
        detect_atlas_cells(alpha, cancel_check=cancel_during_batches)
    assert checks == 3

    with pytest.raises(ValueError, match="cancel_check must be callable"):
        detect_atlas_cells(alpha, cancel_check=True)


def test_cancel_hook_does_not_change_numeric_results():
    alpha = np.full((20, 20), 255, dtype=np.uint8)
    rgb = np.zeros((20, 20, 3), dtype=np.uint8)
    rgb[:10, :10] = (255, 0, 0)
    rgb[:10, 10:] = (0, 255, 0)
    rgb[10:, :10] = (0, 0, 255)
    rgb[10:, 10:] = (255, 255, 0)

    expected = detect_atlas_cells(alpha, rgb=rgb)
    with capture_atlas_evidence() as baseline_evidence:
        detect_atlas_cells(alpha, rgb=rgb)
    with capture_atlas_evidence() as checked_evidence:
        actual = detect_atlas_cells(
            alpha, rgb=rgb.astype(np.float32), cancel_check=lambda: False,
        )

    assert actual == expected
    assert checked_evidence == baseline_evidence


def _irregular_atlas(texture=6, gutter=0):
    """Four unevenly sized, lightly textured cells (widths 72/24, heights 20/76)."""
    rng = np.random.default_rng(7)
    rgb = np.full((96, 96, 3), 20, dtype=np.float32)
    rgb[:20, :72] = (60, 50, 40)
    rgb[:20, 72 + gutter:] = (190, 140, 90)
    rgb[20 + gutter:, :72] = (140, 90, 60)
    rgb[20 + gutter:, 72 + gutter:] = (100, 130, 90)
    rgb += rng.uniform(-texture, texture, rgb.shape)
    return rgb


def _blur(rgb, width):
    for axis in (0, 1):
        pad = [(width // 2, width // 2) if a == axis else (0, 0) for a in range(3)]
        windows = np.lib.stride_tricks.sliding_window_view(
            np.pad(rgb, pad, mode="edge"), width, axis=axis,
        )
        rgb = windows.mean(axis=-1)
    return rgb


@pytest.mark.parametrize("width", (5, 9))
def test_soft_textured_boundaries_in_irregular_atlas(width):
    rgb = np.rint(_blur(_irregular_atlas(), width)).astype(np.uint8)
    alpha = np.full((96, 96), 255, dtype=np.uint8)

    cells, evidence = scan(alpha, rgb=rgb)

    assert evidence["method"] == "soft_boundaries"
    expected = [(0, 0, 72, 20), (72, 0, 24, 20), (0, 20, 72, 76), (72, 20, 24, 76)]
    assert len(cells) == 4
    for cell, wanted in zip(cells, expected):
        assert np.abs(np.subtract(cell, wanted)).max() <= 1
    for axis in ("rows", "columns"):
        assert evidence["soft_boundaries"][axis]["accepted"] == 1


def test_uneven_sharp_boundaries_and_closely_spaced_cells():
    alpha = np.full((96, 96), 255, dtype=np.uint8)
    rgb = _irregular_atlas().astype(np.uint8)
    cells, _ = scan(alpha, rgb=rgb)
    assert cells == [(0, 0, 72, 20), (72, 0, 24, 20),
                     (0, 20, 72, 76), (72, 20, 24, 76)]

    # Neighbouring boundaries only 10 px apart must not merge.
    colors = np.array([(200, 40, 40), (40, 200, 40), (40, 40, 200)])
    bands = np.repeat([0, 1, 2], (30, 10, 24))
    rgb = colors[(bands[:, None] + bands[None, :]) % 3].astype(np.float32)
    rgb = np.rint(_blur(rgb, 3)).astype(np.uint8)
    cells, _ = scan(np.full((64, 64), 255, dtype=np.uint8), rgb=rgb)
    assert len(cells) == 9
    assert sorted({cell[2] for cell in cells}) == [10, 24, 30]


@pytest.mark.parametrize("kind", ("gradient", "steep", "waves", "noise", "one_axis"))
def test_smooth_or_textured_content_is_not_split(kind):
    y, x = np.indices((96, 96)).astype(np.float32)
    rng = np.random.default_rng(3)
    if kind == "gradient":
        red, green = x * 2, y * 2
    elif kind == "steep":
        red, green = np.clip(x * 8 - 256, 0, 255), np.clip(y * 8 - 256, 0, 255)
    elif kind == "waves":
        red = 128 + 90 * np.sin(x * np.pi / 16)
        green = 128 + 90 * np.sin(y * np.pi / 16)
    elif kind == "noise":
        red, green = rng.uniform(60, 190, (2, 96, 96))
    else:
        red = np.where(x < 48, 60.0, 180.0)
        red = _blur(np.dstack([red] * 3), 7)[:, :, 0]
        green = y
    rgb = np.dstack([red, green, np.full_like(x, 90)]).astype(np.uint8)

    cells, evidence = scan(np.full((96, 96), 255, dtype=np.uint8), rgb=rgb)

    assert cells == []
    assert evidence["method"] == "inconclusive"


def test_soft_boundary_pass_is_cancellable(monkeypatch):
    rgb = _blur(_irregular_atlas(), 7).astype(np.uint8)
    original = alpha_processor._atlas_plateau_boundaries
    entered = []

    def tracked(*args):
        entered.append(True)
        return original(*args)

    monkeypatch.setattr(alpha_processor, "_atlas_plateau_boundaries", tracked)
    with pytest.raises(AtlasDetectionCancelled):
        detect_atlas_cells(
            np.full((96, 96), 255, dtype=np.uint8), rgb=rgb,
            cancel_check=lambda: bool(entered),
        )
    assert len(entered) == 1
