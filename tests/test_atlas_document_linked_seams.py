from contextlib import ExitStack
import random
import tempfile
import threading

import numpy as np
import pytest
from PIL import Image

from src.core.atlas_document import TileDocument
from src.core.atlas_processing import AtlasProcessingCancelled
from src.core.linked_edge_correction import (
    EdgeLink, EdgeRef, correct_linked_edges_batch, correct_linked_edges_document_batch,
)


def region(x, y, width, height):
    return dict(x=x, y=y, width=width, height=height)


@pytest.mark.parametrize("seed", range(35))
def test_randomized_matches_pillow_with_masks_overlaps_and_self_links(seed):
    rng = random.Random(seed)
    random_pixels = np.random.default_rng(seed)
    with ExitStack() as stack:
        pil, docs, pil_protect, doc_protect = {}, {}, {}, {}
        shapes, doc_shapes = {}, {}
        for key in ("a", "b", "c"):
            size = (rng.randrange(2, 10), rng.randrange(2, 10))
            pixels = random_pixels.integers(0, 256, (size[1], size[0], 4), dtype=np.uint8)
            pixels[:, :, 3] = random_pixels.choice([0, 1, 80, 255], (size[1], size[0]))
            pil[key] = stack.enter_context(Image.fromarray(pixels, "RGBA"))
            docs[key] = stack.enter_context(TileDocument.from_image(
                pil[key], tile_size=rng.randrange(2, 6), cache_bytes=64))
            mask = random_pixels.choice([0, 0, 0, 1, 255], (size[1], size[0])).astype(np.uint8)
            pil_protect[key] = stack.enter_context(Image.fromarray(mask, "L"))
            doc_protect[key] = stack.enter_context(TileDocument.from_image(
                pil_protect[key], tile_size=3))
            mask = random_pixels.choice([0, 1, 255], (size[1], size[0])).astype(np.uint8)
            shapes[key] = stack.enter_context(Image.fromarray(mask, "L"))
            doc_shapes[key] = stack.enter_context(TileDocument.from_image(shapes[key], tile_size=4))

        pil_links, doc_links = [], []
        for _ in range(8):
            a, b = rng.choice(("a", "b", "c")), rng.choice(("a", "b", "c"))
            refs = []
            for key in (a, b):
                width, height = pil[key].size
                x, y = rng.randrange(width), rng.randrange(height)
                box = region(x, y, rng.randrange(1, width - x + 1),
                             rng.randrange(1, height - y + 1))
                refs.append((key, box, rng.choice(("left", "right", "top", "bottom")),
                             rng.choice((True, False))))
            if a == b and refs[0][1] == refs[1][1]:
                edge = refs[0][2]
                opposite = dict(left="right", right="left", top="bottom", bottom="top")
                refs[1] = (b, refs[1][1], opposite[edge], refs[1][3])
            options = dict(reverse=rng.choice((True, False)),
                           alignment=rng.choice(("normalized", "start", "center")),
                           offset=rng.randrange(-3, 4), wrap=rng.choice((True, False)))
            pil_refs = [EdgeRef(k, box, edge, shapes[k] if masked else None)
                        for k, box, edge, masked in refs]
            doc_refs = [EdgeRef(k, box, edge, doc_shapes[k] if masked else None)
                        for k, box, edge, masked in refs]
            pil_links.append(EdgeLink(*pil_refs, **options))
            doc_links.append(EdgeLink(*doc_refs, **options))
        options = dict(blend_width=rng.randrange(1, 5),
                       strength=rng.choice((0, 0.17, 0.5, 1)),
                       color_tolerance=rng.choice((None, 100, 300, 440)),
                       unify_corners=rng.choice((True, False)),
                       anchor_protected=rng.choice((True, False)))
        expected = correct_linked_edges_batch(pil, pil_links, protected=pil_protect, **options)
        actual = correct_linked_edges_document_batch(docs, doc_links, protected=doc_protect, **options)
        for image in expected.values():
            stack.callback(image.close)
        for doc in actual.values():
            stack.callback(doc.close)
        for key in pil:
            assert actual[key].tobytes() == expected[key].tobytes()
            assert docs[key].tobytes() == pil[key].tobytes()


def test_corner_unification_aliases_and_snapshot_survives_input_edits():
    with Image.new("RGBA", (2, 2), (0, 0, 0, 128)) as source, \
            TileDocument.from_image(source, tile_size=1) as document:
        with Image.new("RGBA", (1, 1), (200, 0, 0, 100)) as pixel:
            document.paste(pixel, (1, 1))
        square = region(0, 0, 2, 2)
        links = [EdgeLink(EdgeRef("a", square, "left"), EdgeRef("a", square, "right")),
                 EdgeLink(EdgeRef("a", square, "top"), EdgeRef("a", square, "bottom")),
                 EdgeLink(EdgeRef("a", square, "top"), EdgeRef("b", square, "top"))]
        with document.to_image() as before:
            expected = correct_linked_edges_batch({"a": before, "b": before}, links,
                                                  unify_corners=True)
            def progress(done, total):
                if done == 1:
                    with Image.new("RGBA", (1, 1), (90, 90, 90, 90)) as edit:
                        document.paste(edit, (0, 0))
            actual = correct_linked_edges_document_batch(
                {"a": document, "b": document}, links,
                unify_corners=True, progress=progress)
            try:
                for key in actual:
                    assert actual[key].tobytes() == expected[key].tobytes()
                assert actual["a"] is not actual["b"]
                actual["a"].close()
                assert actual["b"].tobytes() == expected["b"].tobytes()
            finally:
                for image in expected.values():
                    image.close()
                for doc in actual.values():
                    doc.close()


@pytest.mark.parametrize("seed", range(12))
def test_randomized_dense_overlapping_proposals(seed):
    rng = np.random.default_rng(seed)
    with ExitStack() as stack:
        images = {key: stack.enter_context(Image.fromarray(
            np.concatenate((rng.integers(0, 256, (7, 9, 3), dtype=np.uint8),
                            np.full((7, 9, 1), 255, dtype=np.uint8)), axis=2), "RGBA"))
                  for key in ("a", "b")}
        docs = {key: stack.enter_context(TileDocument.from_image(image, tile_size=3))
                for key, image in images.items()}
        full = region(0, 0, 9, 7)
        sub = region(1, 1, 6, 5)
        links = [
            EdgeLink(EdgeRef("a", full, "left"), EdgeRef("a", full, "right"), reverse=True),
            EdgeLink(EdgeRef("a", full, "top"), EdgeRef("a", full, "bottom")),
            EdgeLink(EdgeRef("a", full, "left"), EdgeRef("b", sub, "top"),
                     alignment="normalized", wrap=True, offset=-2),
            EdgeLink(EdgeRef("a", full, "left"), EdgeRef("b", sub, "left"),
                     alignment="center", reverse=True),
        ]
        options = dict(blend_width=4, strength=(0.17, 0.4, 0.75, 1)[seed % 4],
                       unify_corners=bool(seed % 2))
        expected = correct_linked_edges_batch(images, links, **options)
        actual = correct_linked_edges_document_batch(docs, links, **options)
        for item in (*expected.values(), *actual.values()):
            stack.callback(item.close)
        for key in images:
            assert actual[key].tobytes() == expected[key].tobytes()


def test_other_thread_can_edit_inputs_after_snapshot():
    with TileDocument((4, 4), tile_size=2) as a, \
            TileDocument((4, 4), tile_size=2) as b, \
            Image.new("RGBA", (4, 4), (20, 0, 0, 255)) as red, \
            Image.new("RGBA", (4, 4), (220, 0, 0, 255)) as blue:
        a.paste(red, (0, 0))
        b.paste(blue, (0, 0))
        box = region(0, 0, 4, 4)
        links = [EdgeLink(EdgeRef("a", box, "left"), EdgeRef("b", box, "right"))] * 2
        edited = threading.Event()
        def mutate():
            with Image.new("RGBA", (1, 1), (0, 0, 0, 255)) as pixel:
                b.paste(pixel, (3, 0))
            edited.set()
        def progress(done, total):
            if done == 1:
                thread = threading.Thread(target=mutate)
                thread.start()
                assert edited.wait(5), "input lock held during computation"
                thread.join()
        result = correct_linked_edges_document_batch({"a": a, "b": b}, links,
                                                    progress=progress)
        try:
            assert result["a"].getpixel((0, 0)) == (120, 0, 0, 255)
            assert b.getpixel((3, 0)) == (0, 0, 0, 255)
        finally:
            for doc in result.values():
                doc.close()


@pytest.mark.parametrize("failure", ["cancel", "progress", "snapshot_mutation"])
def test_failure_cleans_snapshots_and_preserves_input(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with TileDocument((8, 8), tile_size=2) as a, TileDocument((8, 8), tile_size=2) as b:
        with Image.new("RGBA", (8, 8), (20, 40, 60, 255)) as image:
            a.paste(image, (0, 0))
        before = (a.tobytes(), b.tobytes())
        paths = set(tmp_path.iterdir())
        box = region(0, 0, 8, 8)
        links = [EdgeLink(EdgeRef("a", box, "left"), EdgeRef("b", box, "right"))] * 2
        cancelled = False
        mutated = False

        def cancel():
            nonlocal mutated
            if failure == "snapshot_mutation" and not mutated:
                mutated = True
                with Image.new("RGBA", (1, 1), (1, 2, 3, 4)) as pixel:
                    a.paste(pixel, (0, 0))
            return cancelled

        def progress(done, total):
            nonlocal cancelled
            assert total == 2
            if failure == "progress":
                raise RuntimeError("progress failure")
            cancelled = True

        error = (AtlasProcessingCancelled if failure == "cancel" else
                 RuntimeError if failure == "progress" else ValueError)
        with pytest.raises(error):
            correct_linked_edges_document_batch(
                {"a": a, "b": b}, links, cancel_check=cancel, progress=progress)
        assert set(tmp_path.iterdir()) == paths
        if failure != "snapshot_mutation":
            assert (a.tobytes(), b.tobytes()) == before
        else:
            assert a.getpixel((0, 0)) == (1, 2, 3, 4)
            assert b.tobytes() == before[1]


def test_cancellation_during_output_tile_write_cleans_all_results(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with TileDocument((8, 8), tile_size=2) as a, TileDocument((8, 8), tile_size=2) as b:
        with Image.new("RGBA", (8, 8), (20, 40, 60, 255)) as image:
            a.paste(image, (0, 0))
        with Image.new("RGBA", (8, 8), (200, 100, 50, 255)) as image:
            b.paste(image, (0, 0))
        before = (a.tobytes(), b.tobytes())
        paths = set(tmp_path.iterdir())
        cancelled = False
        original_paste = TileDocument.paste
        def interrupt(self, *args, **kwargs):
            nonlocal cancelled
            result = original_paste(self, *args, **kwargs)
            if self is not a and self is not b:
                cancelled = True
            return result
        monkeypatch.setattr(TileDocument, "paste", interrupt)
        box = region(0, 0, 8, 8)
        with pytest.raises(AtlasProcessingCancelled):
            correct_linked_edges_document_batch(
                {"a": a, "b": b}, [EdgeLink(EdgeRef("a", box, "left"),
                                             EdgeRef("b", box, "right"))],
                cancel_check=lambda: cancelled)
        assert cancelled
        assert set(tmp_path.iterdir()) == paths
        assert (a.tobytes(), b.tobytes()) == before


def test_8k_sparse_seam_uses_only_small_windows(monkeypatch):
    with TileDocument((8192, 8192), tile_size=256, cache_bytes=0) as a, \
            TileDocument((8192, 8192), tile_size=256, cache_bytes=0) as b, \
            TileDocument((8192, 8192), mode="L", tile_size=256, cache_bytes=0) as shape, \
            TileDocument((8192, 8192), mode="L", tile_size=256, cache_bytes=0) as protect:
        for y in range(0, 8192, 256):
            with Image.new("RGBA", (1, 256), (20, 40, 60, 100)) as strip:
                a.paste(strip, (8191, y))
            with Image.new("RGBA", (1, 256), (220, 140, 80, 200)) as strip:
                b.paste(strip, (0, y))
            with Image.new("L", (1, 256), 255) as strip:
                shape.paste(strip, (8191, y))
        with Image.new("L", (1, 1), 255) as pixel:
            protect.paste(pixel, (8191, 256))
        original_crop = TileDocument.crop

        def bounded_crop(self, box):
            assert (box[2] - box[0]) * (box[3] - box[1]) <= 256 * 256
            return original_crop(self, box)

        monkeypatch.setattr(TileDocument, "crop", bounded_crop)
        monkeypatch.setattr(TileDocument, "to_image", lambda self: pytest.fail("full allocation"))
        results = correct_linked_edges_document_batch(
            {"a": a, "b": b}, [
                EdgeLink(EdgeRef("a", region(8191, 0, 1, 8192), "right", shape),
                         EdgeRef("b", region(0, 0, 1, 8192), "left"))],
            protected={"a": protect})
        try:
            for y in (0, 255, 8191):
                assert results["a"].getpixel((8191, y)) == (120, 90, 70, 100)
                assert results["b"].getpixel((0, y)) == (120, 90, 70, 200)
            assert results["a"].getpixel((8191, 256)) == (20, 40, 60, 100)
            assert results["b"].getpixel((0, 256)) == (120, 90, 70, 200)
            assert a.getpixel((8191, 0)) == (20, 40, 60, 100)
        finally:
            for doc in results.values():
                doc.close()


def test_rejects_mixed_modes_and_unbounded_shape_scans():
    with TileDocument((1000, 1000), "RGBA") as a, \
            TileDocument((1000, 1000), "L") as mask, \
            Image.new("L", (1000, 1000)) as pillow_mask:
        box = region(0, 0, 1000, 1000)
        edge = EdgeRef("a", box, "left")
        for bad in (pillow_mask, a):
            with pytest.raises(ValueError):
                correct_linked_edges_document_batch(
                    {"a": a}, [EdgeLink(EdgeRef("a", box, "left", bad),
                                         EdgeRef("a", box, "right"))])
        with pytest.raises(ValueError, match="sample limit"):
            correct_linked_edges_document_batch(
                {"a": a}, [EdgeLink(EdgeRef("a", box, "left", mask),
                                     EdgeRef("a", box, "right"))])
        with pytest.raises(ValueError):
            correct_linked_edges_document_batch({"a": mask}, [EdgeLink(edge, edge)])
