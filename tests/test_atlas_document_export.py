"""Exact streaming exports and atomic cancellation."""
import numpy as np
from PIL import Image
import pytest

from src.core.atlas_document import TileDocument
from src.core.atlas_document_export import export_document_png
from src.core.atlas_processing import AtlasProcessingCancelled


@pytest.mark.parametrize("mode", ["RGBA", "L"])
def test_document_png_preserves_every_channel(tmp_path, mode):
    rng = np.random.default_rng(87)
    shape = (533, 519, 4) if mode == "RGBA" else (533, 519)
    pixels = rng.integers(0, 256, shape, dtype=np.uint8)
    if mode == "RGBA":
        pixels[250:270, :, 3] = 0
    with Image.fromarray(pixels) as image:
        with TileDocument.from_image(image) as document:
            progress = []
            path = tmp_path / "export.png"
            export_document_png(document, path, progress=lambda done, total: progress.append((done, total)))
            with Image.open(path) as exported:
                assert exported.mode == mode
                assert exported.tobytes() == image.tobytes()
            assert progress[0] == (0, 533)
            assert progress[-1] == (533, 533)


def test_document_png_cancellation_keeps_existing_output_and_cleans_temporary(tmp_path):
    path = tmp_path / "export.png"
    path.write_bytes(b"previous export")
    before = set(tmp_path.iterdir())
    with TileDocument((1024, 1024)) as document:
        cancel = False

        def progress(done, total):
            nonlocal cancel
            cancel = done > 0

        with pytest.raises(AtlasProcessingCancelled):
            export_document_png(document, path, cancel_check=lambda: cancel, progress=progress)
        assert path.read_bytes() == b"previous export"
        assert set(tmp_path.iterdir()) == before


def test_document_png_snapshot_isolated_from_progress_callback_edits(tmp_path):
    with TileDocument((513, 515)) as document:
        with Image.new("RGBA", (2, 2), (45, 62, 79, 91)) as mark:
            document.paste(mark, (255, 255))

            def progress(done, total):
                document.paste(mark, (510, 510))

            export_document_png(document, tmp_path / "export.png", progress=progress)
        with Image.open(tmp_path / "export.png") as exported:
            assert exported.getpixel((255, 255)) == (45, 62, 79, 91)
            assert exported.getpixel((510, 510)) == (0, 0, 0, 0)


def test_document_png_callback_error_rolls_back_and_closes_snapshot(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    path = tmp_path / "export.png"
    path.write_bytes(b"previous export")
    with TileDocument((24, 24), tile_size=8) as document:
        before = set(tmp_path.iterdir())

        def progress(done, total):
            if done == total:
                raise RuntimeError("progress failed")

        with pytest.raises(RuntimeError, match="progress failed"):
            export_document_png(document, path, progress=progress)
        assert path.read_bytes() == b"previous export"
        assert set(tmp_path.iterdir()) == before
        assert document.getpixel((0, 0)) == (0, 0, 0, 0)
