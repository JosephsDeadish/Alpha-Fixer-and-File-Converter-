"""Measured high-resolution document workflows, not full Builder acceptance."""
import hashlib
import json
import struct
import sys
import threading
import time
import zipfile
import zlib

try:
    import resource
except ImportError:
    resource = None

import numpy as np
from PIL import Image
import pytest

from src.core.atlas_document import LayerStack, TileDocument
from src.core.atlas_document_export import export_document_png
from src.core.texture_atlas import import_document_png, load_project, save_project


def _peak_rss_kib():
    if resource is None:
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value // 1024 if sys.platform == "darwin" else value


@pytest.fixture
def rss_sampler():
    """Sample current Linux RSS, independently of inherited ru_maxrss."""
    def current():
        try:
            with open("/proc/self/status", encoding="ascii") as status:
                for line in status:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except OSError:
            return None

    lock = threading.Lock()
    stop = threading.Event()
    baseline = current()
    peak = baseline

    def sample():
        nonlocal peak
        while not stop.wait(0.005):
            with lock:
                value = current()
                if value is not None:
                    peak = max(peak or 0, value)

    def mark():
        nonlocal peak
        with lock:
            value = current()
            measured = max(peak or 0, value or 0) or None
            peak = value
            return measured

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield baseline, mark
    finally:
        stop.set()
        thread.join()


def test_synthetic_8192_png_import_edit_project_export(tmp_path, rss_sampler):
    """Measure a synthetic core workflow, not Builder or real-texture performance."""
    dimension = 8192
    edit_box = (250, 250, 271, 269)
    edit_colour = (219, 87, 61, 0)
    source = tmp_path / "source.png"
    project = tmp_path / "document.atlas"
    exported = tmp_path / "export.png"
    baseline_rss, mark_rss = rss_sampler
    started = time.perf_counter()
    expected = hashlib.sha256()

    def write_chunk(stream, kind, data):
        stream.write(struct.pack(">I", len(data)) + kind + data)
        stream.write(struct.pack(">I", zlib.crc32(data, zlib.crc32(kind)) & 0xffffffff))

    x = np.arange(dimension, dtype=np.uint16)
    y = np.arange(256, dtype=np.uint16)[:, None]
    band = np.empty((256, dimension, 4), dtype=np.uint8)
    band[:, :, 0] = (x + 1) % 256
    band[:, :, 1] = (y + 3) % 256
    band[:, :, 2] = (x ^ y) % 256
    band[:, :, 3] = (x + y) % 256
    with source.open("wb") as stream:
        stream.write(b"\x89PNG\r\n\x1a\n")
        write_chunk(stream, b"IHDR", struct.pack(">IIBBBBB", dimension, dimension, 8, 6, 0, 0, 0))
        compressor = zlib.compressobj(1)
        for top in range(0, dimension, 256):
            for row in band:
                encoded = compressor.compress(b"\x00" + row.tobytes())
                if encoded:
                    write_chunk(stream, b"IDAT", encoded)
            reference = band.copy()
            start, end = max(top, edit_box[1]), min(top + 256, edit_box[3])
            if start < end:
                reference[start - top:end - top, edit_box[0]:edit_box[2]] = edit_colour
            expected.update(reference.tobytes())
        write_chunk(stream, b"IDAT", compressor.flush())
        write_chunk(stream, b"IEND", b"")
    del band, reference

    def digest_document(document):
        digest = hashlib.sha256()
        for top in range(0, dimension, 256):
            with document.crop((0, top, dimension, top + 256)) as strip:
                digest.update(strip.tobytes())
        return digest.digest()

    def original_pixel(x, y):
        return ((x + 1) % 256, (y + 3) % 256, (x ^ y) % 256, (x + y) % 256)

    import_started = time.perf_counter()
    with import_document_png(source) as document:
        import_time = time.perf_counter() - import_started
        assert document.size == (dimension, dimension)
        assert document.getpixel((0, 0)) == original_pixel(0, 0)
        assert document.getpixel((255, 255)) == original_pixel(255, 255)
        edit_started = time.perf_counter()
        with Image.new("RGBA", (edit_box[2] - edit_box[0], edit_box[3] - edit_box[1]),
                       edit_colour) as stroke:
            document.paste(stroke, edit_box[:2])
        edit_time = time.perf_counter() - edit_started
        assert document.getpixel((255, 255)) == edit_colour
        assert document.getpixel((256, 256)) == edit_colour
        assert document.getpixel((271, 269)) == original_pixel(271, 269)
        assert document.getpixel((8191, 8191)) == original_pixel(8191, 8191)
        assert digest_document(document) == expected.digest()
        save_started = time.perf_counter()
        save_project(project, str(source), document.size, [], {"synthetic": True}, document)
        save_time = time.perf_counter() - save_started
    with zipfile.ZipFile(project) as archive:
        assert json.loads(archive.read("metadata.json"))["version"] == 2
    load_started = time.perf_counter()
    with load_project(project) as restored:
        load_time = time.perf_counter() - load_started
        assert restored["settings"] == {"synthetic": True}
        assert digest_document(restored.tile_document) == expected.digest()
        export_started = time.perf_counter()
        export_document_png(restored.tile_document, exported)
        export_time = time.perf_counter() - export_started
    pipeline_peak = mark_rss()
    with Image.open(exported) as image:
        assert image.size == (dimension, dimension)
        assert image.getpixel((255, 255)) == edit_colour
        assert image.getpixel((8191, 8191)) == original_pixel(8191, 8191)
        actual = hashlib.sha256()
        for top in range(0, dimension, 256):
            with image.crop((0, top, dimension, top + 256)) as strip:
                actual.update(strip.tobytes())
        assert actual.digest() == expected.digest()
    print(json.dumps({
        "workflow": "synthetic_8192_png_import_edit_v2_export",
        "import_seconds": import_time, "edit_seconds": edit_time,
        "save_seconds": save_time, "load_seconds": load_time,
        "export_seconds": export_time, "workflow_seconds": time.perf_counter() - started,
        "baseline_current_rss_kib": baseline_rss,
        "sampled_pipeline_peak_rss_kib": pipeline_peak,
        "sampled_png_verifier_peak_rss_kib": mark_rss(),
        "process_peak_rss_kib": _peak_rss_kib(),
    }, sort_keys=True))


@pytest.mark.parametrize("dimension", [4096, 8192])
def test_high_resolution_document_edit_history_save_recovery_and_export(tmp_path, dimension,
                                                                         rss_sampler):
    baseline_rss, mark_rss = rss_sampler
    started = time.perf_counter()
    yy, xx = np.mgrid[:256, :256]
    pixels = np.empty((256, 256, 4), dtype=np.uint8)
    pixels[:, :, 0] = xx
    pixels[:, :, 1] = yy
    pixels[:, :, 2] = (xx + yy) % 256
    pixels[:, :, 3] = ((xx // 32 + yy // 32) % 8) * 32
    project = tmp_path / "document.atlas.json"
    recovery = tmp_path / "recovery.atlas.json"
    exported = tmp_path / "export.png"
    settings = {"document_workflow": "synthetic", "uv": [255, 255]}
    with (TileDocument((dimension, dimension)) as document,
          TileDocument((dimension, dimension)) as overlay,
          TileDocument((dimension, dimension), "L") as mask,
          Image.fromarray(pixels) as texture):
        for y in range(0, dimension, 256):
            for x in range(0, dimension, 256):
                document.paste(texture, (x, y))
        document.clear_dirty()
        with Image.new("RGBA", (21, 19), (219, 87, 61, 137)) as stroke:
            edit_started = time.perf_counter()
            with document.paste(stroke, (250, 250), capture_patch=True) as history:
                edit_time = time.perf_counter() - edit_started
                assert document.getpixel((255, 255)) == (219, 87, 61, 137)
                history.undo(document)
                assert document.getpixel((255, 255)) == texture.getpixel((255, 255))
                history.redo(document)
                assert document.getpixel((255, 255)) == (219, 87, 61, 137)
            overlay.paste(stroke, (dimension - 265, dimension - 265))
        with Image.new("L", (21, 19), 173) as permission:
            mask.paste(permission, (dimension - 265, dimension - 265))
        stack = LayerStack([document, (overlay, mask)])
        composite_started = time.perf_counter()
        with TileDocument(document.size) as result:
            for box, _halo in result.iter_tiles():
                with stack.crop(box) as tile:
                    result.paste(tile, box)
            composite_time = time.perf_counter() - composite_started
            save_started = time.perf_counter()
            save_project(project, "/synthetic/texture.png", result.size, [], settings, result)
            save_time = time.perf_counter() - save_started
            save_project(recovery, "/synthetic/texture.png", result.size, [], settings, result)
            reopen_started = time.perf_counter()
            with load_project(recovery) as restored:
                reopen_time = time.perf_counter() - reopen_started
                assert restored["settings"] == settings
                assert restored.tile_document.size == result.size
                expected = hashlib.sha256()
                actual = hashlib.sha256()
                for y in range(0, dimension, 256):
                    box = (0, y, dimension, min(dimension, y + 256))
                    with result.crop(box) as left, restored.tile_document.crop(box) as right:
                        expected.update(left.tobytes())
                        actual.update(right.tobytes())
                assert actual.digest() == expected.digest()
                export_started = time.perf_counter()
                export_document_png(restored.tile_document, exported)
                export_time = time.perf_counter() - export_started
            pipeline_peak = _peak_rss_kib()
            sampled_pipeline_peak = mark_rss()
            with Image.open(exported) as png:
                assert png.size == (dimension, dimension)
                readback = hashlib.sha256()
                for y in range(0, dimension, 256):
                    with png.crop((0, y, dimension, min(dimension, y + 256))) as tile:
                        readback.update(tile.tobytes())
                assert readback.digest() == expected.digest()
            sampled_verifier_peak = mark_rss()
            assert result.cache_size <= result.cache_bytes
    print(json.dumps({
        "dimension": dimension, "edit_seconds": edit_time,
        "composite_seconds": composite_time, "save_seconds": save_time,
        "reopen_seconds": reopen_time, "export_seconds": export_time,
        "workflow_seconds": time.perf_counter() - started,
        "pipeline_peak_rss_kib": pipeline_peak,
        "including_png_verifier_peak_rss_kib": _peak_rss_kib(),
        "baseline_current_rss_kib": baseline_rss,
        "sampled_pipeline_peak_rss_kib": sampled_pipeline_peak,
        "sampled_png_verifier_peak_rss_kib": sampled_verifier_peak,
    }, sort_keys=True))
