import os
import random
import threading

import pytest
from PIL import Image, ImageChops

from src.core.atlas_document import LayerStack, TileDocument, TilePatch
from src.core.atlas_processing import AtlasProcessingCancelled


def random_image(mode, size, seed=10):
    rng = random.Random(seed)
    bands = len(mode)
    return Image.frombytes(mode, size, rng.randbytes(size[0] * size[1] * bands))


@pytest.mark.parametrize("mode", ["L", "RGBA"])
def test_windows_paste_and_cache_match_pillow(mode):
    with random_image(mode, (37, 29)) as original:
        if mode == "RGBA":
            original.putpixel((10, 10), (200, 17, 90, 0))
        with TileDocument.from_image(original, tile_size=8, cache_bytes=200) as doc:
            for box in [(0, 0, 37, 29), (7, 5, 23, 18), (-3, -4, 9, 12),
                        (33, 25, 45, 37), (50, 50, 52, 52), (8, 8, 8, 9)]:
                with doc.crop(box) as actual, original.crop(box) as expected:
                    assert actual.tobytes() == expected.tobytes()
                assert doc.cache_size <= 200
            with random_image(mode, (19, 17), 33) as edit:
                original.paste(edit, (-2, 9))
                doc.paste(edit, (-2, 9))
            with doc.to_image() as actual:
                assert actual.tobytes() == original.tobytes()
            assert all(type(value) is bytes for value in doc._cache.values())
            assert doc.cache_size <= doc.cache_bytes


def test_snapshot_patch_undo_redo_and_cleanup():
    with random_image("RGBA", (18, 19)) as source, \
            TileDocument.from_image(source, tile_size=8) as doc:
        with doc.snapshot() as snapshot, random_image("RGBA", (12, 12), 21) as edit:
            snapshot_path = snapshot.path
            with TilePatch.capture(doc, edit, (5, 6)) as patch:
                patch_path = patch.path
                assert patch._db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0] == 9
                source.paste(edit, (5, 6))
                with doc.to_image() as actual:
                    assert actual.tobytes() == source.tobytes()
                patch.undo(doc)
                with doc.to_image() as actual, snapshot.to_image() as saved:
                    assert actual.tobytes() == saved.tobytes()
                patch.redo(doc)
                with doc.to_image() as actual:
                    assert actual.tobytes() == source.tobytes()
            assert not os.path.exists(patch_path)
        assert not os.path.exists(snapshot_path)
        path = doc.path
    assert not os.path.exists(path)
    with pytest.raises(ValueError):
        doc.to_image()


def test_cancel_rolls_back_paste_and_patch_replay():
    with random_image("RGBA", (24, 24)) as source, \
            TileDocument.from_image(source, tile_size=8) as doc, \
            random_image("RGBA", (24, 24), 99) as edit:
        cancelled = False

        def progress(done, total):
            nonlocal cancelled
            assert total == 9
            cancelled = done == 3

        with pytest.raises(AtlasProcessingCancelled):
            doc.paste(edit, (0, 0), cancel_check=lambda: cancelled, progress=progress,
                      capture_patch=True)
        with doc.to_image() as actual:
            assert actual.tobytes() == source.tobytes()
        with doc.paste(edit, (0, 0), capture_patch=True) as patch:
            cancelled = False
            with pytest.raises(AtlasProcessingCancelled):
                patch.undo(doc, cancel_check=lambda: cancelled, progress=progress)
            with doc.to_image() as actual:
                assert actual.tobytes() == edit.tobytes()
            patch.undo(doc)
            with doc.to_image() as actual:
                assert actual.tobytes() == source.tobytes()


def test_cancelled_construction_and_copy_clean_up(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with Image.new("L", (16, 16), 5) as image:
        with pytest.raises(AtlasProcessingCancelled):
            TileDocument.from_image(image, lambda: True)
        assert not list(tmp_path.iterdir())
        with TileDocument.from_image(image, tile_size=8) as doc:
            with pytest.raises(AtlasProcessingCancelled):
                doc.copy(cancel_check=lambda: True)
            assert list(tmp_path.iterdir()) == [tmp_path / os.path.basename(doc.path)]
        assert not list(tmp_path.iterdir())


def test_progress_failure_rolls_back_and_patch_rejects_mismatched_document():
    with TileDocument((16, 16), tile_size=8, cache_bytes=0) as doc, \
            TileDocument((16, 16), tile_size=4) as other, \
            Image.new("RGBA", (16, 16), (90, 20, 10, 0)) as edit:
        def fail(done, total):
            if done == total:
                raise RuntimeError("progress failed")

        with pytest.raises(RuntimeError, match="progress failed"):
            doc.paste(edit, (0, 0), progress=fail)
        assert doc.getpixel((0, 0)) == (0, 0, 0, 0)
        assert doc.cache_size == 0
        with doc.paste(edit, (0, 0), capture_patch=True) as patch:
            with pytest.raises(ValueError):
                patch.undo(other)
            assert doc.getpixel((0, 0)) == (90, 20, 10, 0)
            assert doc.tobytes() == edit.tobytes()


def test_revision_dirty_bounds_and_snapshot_metadata():
    with TileDocument((20, 19), tile_size=8) as doc, \
            Image.new("L", (1, 1), 0) as wrong_mode, \
            Image.new("RGBA", (1, 1), (12, 34, 56, 0)) as dot:
        assert (doc.revision, doc.dirty_box) == (0, None)
        with pytest.raises(ValueError):
            doc.paste(wrong_mode, (0, 0))
        doc.paste(dot, (1, 2))
        assert (doc.revision, doc.dirty_box) == (1, (0, 0, 8, 8))
        doc.paste(dot, (1, 2))
        doc.paste(dot, (30, 30))
        assert (doc.revision, doc.dirty_box) == (1, (0, 0, 8, 8))
        with doc.paste(dot, (19, 18), capture_patch=True) as patch:
            assert (doc.revision, doc.dirty_box) == (2, (0, 0, 20, 19))
            with doc.snapshot() as snapshot:
                assert (snapshot.revision, snapshot.dirty_box) == (2, (0, 0, 20, 19))
                snapshot.clear_dirty()
                assert snapshot.revision == 2
                assert doc.dirty_box == (0, 0, 20, 19)
            doc.clear_dirty()
            assert (doc.revision, doc.dirty_box) == (2, None)
            patch.undo(doc)
            assert (doc.revision, doc.dirty_box) == (3, (16, 16, 20, 19))
            patch.undo(doc)
            assert doc.revision == 3
            doc.clear_dirty()
            patch.redo(doc)
            assert (doc.revision, doc.dirty_box) == (4, (16, 16, 20, 19))


def test_snapshot_content_identity_shortcuts_only_exact_pixels():
    with TileDocument((64, 64), tile_size=16) as original:
        with original.copy() as same:
            assert original.content_identity is same.content_identity
            with TilePatch.between(original, same) as unchanged:
                assert unchanged.count == unchanged.payload_bytes == 0
            with Image.new("RGBA", (1, 1), (255, 0, 0, 255)) as pixel:
                same.paste(pixel, (1, 1))
            assert original.content_identity is not same.content_identity
            with TilePatch.between(original, same) as changed:
                assert changed.count == 1
                assert changed.payload_bytes == 8


def test_revision_dirty_unchanged_on_cancelled_edits_and_replay():
    with TileDocument((24, 24), tile_size=8) as doc, \
            Image.new("RGBA", (24, 24), "red") as edit:
        with doc.paste(edit, (0, 0), capture_patch=True) as patch:
            doc.clear_dirty()
            state = (doc.revision, doc.dirty_box)
            cancelled = False

            def progress(done, total):
                nonlocal cancelled
                cancelled = done == 2

            with pytest.raises(AtlasProcessingCancelled):
                patch.undo(doc, cancel_check=lambda: cancelled, progress=progress)
            assert (doc.revision, doc.dirty_box) == state
            assert doc.getpixel((0, 0)) == (255, 0, 0, 255)
            cancelled = False
            with Image.new("RGBA", (24, 24), "blue") as blue, \
                    pytest.raises(AtlasProcessingCancelled):
                doc.paste(blue, (0, 0), cancel_check=lambda: cancelled,
                          progress=progress)
            assert (doc.revision, doc.dirty_box) == state
            assert doc.getpixel((0, 0)) == (255, 0, 0, 255)


def test_between_compact_patch_supports_pillow_and_document_replay():
    with Image.new("RGBA", (18, 19), (20, 40, 60, 0)) as base, \
            TileDocument.from_image(base, tile_size=8) as before, \
            base.copy() as edited:
        edited.putpixel((1, 1), (12, 34, 56, 0))
        edited.putpixel((8, 8), (0, 0, 0, 0))
        edited.putpixel((17, 18), (2, 3, 4, 5))
        with TilePatch.between(before, edited) as patch:
            assert patch.count == 3
            assert patch.payload_bytes == 3 * 8
            with base.copy() as image:
                patch.apply_image(image)
                assert image.tobytes() == edited.tobytes()
                patch.apply_image(image, forward=False)
                assert image.tobytes() == base.tobytes()
            with before.copy() as document:
                document.clear_dirty()
                patch.redo(document)
                assert document.tobytes() == edited.tobytes()
                assert document.dirty_box == (0, 0, 18, 19)
                patch.undo(document)
                assert document.tobytes() == base.tobytes()
            with before.to_image() as unchanged:
                assert unchanged.tobytes() == base.tobytes()
        with TileDocument.from_image(edited, tile_size=8) as after, \
                TilePatch.between(before, after) as patch:
            assert patch.count == 3
            assert patch.payload_bytes == 24
        with TilePatch.between(before, before) as empty:
            assert empty.count == empty.payload_bytes == 0


def test_between_full_image_and_cancel_cleanup(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with TileDocument((24, 24), "L", tile_size=8) as before, \
            Image.new("L", (24, 24), 123) as after:
        with TilePatch.between(before, after) as patch:
            assert patch.count == 9
            assert patch.payload_bytes == 24 * 24 * 2
            with Image.new("L", (24, 24)) as result:
                patch.apply_image(result)
                assert result.tobytes() == after.tobytes()
        original_files = set(tmp_path.iterdir())
        calls = 0

        def cancel():
            nonlocal calls
            calls += 1
            return calls == 4

        with pytest.raises(AtlasProcessingCancelled):
            TilePatch.between(before, after, cancel_check=cancel)
        assert set(tmp_path.iterdir()) == original_files
        assert before.getpixel((0, 0)) == 0


@pytest.mark.parametrize("operation", ["copy", "paste", "patch", "close"])
@pytest.mark.parametrize("catch", [False, True])
def test_reentrant_progress_operations_do_not_corrupt_transaction(tmp_path, monkeypatch,
                                                                  operation, catch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with TileDocument((16, 16), tile_size=8) as doc, \
            Image.new("RGBA", (16, 16), "red") as edit, \
            Image.new("RGBA", (1, 1), "blue") as dot:
        with doc.paste(dot, (0, 0), capture_patch=True) as patch:
            patch.undo(doc)
            doc.clear_dirty()
            state = (doc.revision, doc.dirty_box)
            files = set(tmp_path.iterdir())
            attempted = False

            def progress(done, total):
                nonlocal attempted
                if attempted:
                    return
                attempted = True
                def nested():
                    if operation == "copy":
                        doc.copy()
                    elif operation == "paste":
                        doc.paste(dot, (8, 8), capture_patch=True)
                    elif operation == "patch":
                        patch.redo(doc)
                    else:
                        doc.close()

                if catch:
                    with pytest.raises(ValueError, match="transaction"):
                        nested()
                else:
                    nested()

            if catch:
                doc.paste(edit, (0, 0), progress=progress)
                assert doc.tobytes() == edit.tobytes()
                assert doc.revision == state[0] + 1
            else:
                with pytest.raises(ValueError, match="transaction"):
                    doc.paste(edit, (0, 0), progress=progress)
                assert doc.getpixel((0, 0)) == (0, 0, 0, 0)
                assert (doc.revision, doc.dirty_box) == state
            assert attempted
            assert set(tmp_path.iterdir()) == files


def test_patch_replay_reentrant_paste_rolls_back():
    with TileDocument((16, 16), tile_size=8) as doc, \
            Image.new("RGBA", (16, 16), "red") as edit:
        with doc.paste(edit, (0, 0), capture_patch=True) as patch:
            doc.clear_dirty()
            state = (doc.revision, doc.dirty_box)
            with pytest.raises(ValueError, match="transaction"):
                patch.undo(doc, progress=lambda *_: doc.paste(edit, (0, 0)))
            assert doc.tobytes() == edit.tobytes()
            assert (doc.revision, doc.dirty_box) == state
            with pytest.raises(ValueError, match="patch replay"):
                patch.undo(doc, progress=lambda *_: patch.close())
            assert doc.tobytes() == edit.tobytes()
            patch.undo(doc)
            assert doc.getpixel((0, 0)) == (0, 0, 0, 0)


def test_layer_stack_matches_pillow_with_masks():
    with random_image("RGBA", (19, 17), 1) as base, \
            random_image("RGBA", (19, 17), 2) as top, \
            random_image("L", (19, 17), 3) as mask, \
            TileDocument.from_image(base, tile_size=8) as base_doc, \
            TileDocument.from_image(top, tile_size=8) as top_doc, \
            TileDocument.from_image(mask, tile_size=8) as mask_doc:
        box = (-2, 3, 15, 20)
        with base.crop(box) as a, top.crop(box) as b, mask.crop(box) as m:
            with b.getchannel("A") as alpha, ImageChops.multiply(alpha, m) as masked:
                b.putalpha(masked)
            with Image.alpha_composite(a, b) as expected, \
                    LayerStack([base_doc, (top_doc, mask_doc)]).crop(box) as actual:
                assert actual.tobytes() == expected.tobytes()


def test_layer_stack_preserves_hidden_rgb_in_base_and_transparent_overlays():
    with Image.new("RGBA", (3, 2), (24, 79, 213, 0)) as base, \
            Image.new("RGBA", (3, 2), (200, 8, 92, 0)) as transparent, \
            Image.new("L", (3, 2), 0) as mask, \
            TileDocument.from_image(base) as base_doc, \
            TileDocument.from_image(transparent) as overlay, \
            TileDocument.from_image(mask) as mask_doc:
        for layers in ([base_doc], [base_doc, overlay, overlay],
                       [(base_doc, mask_doc), (overlay, mask_doc), overlay]):
            with LayerStack(layers).crop((0, 0, 3, 2)) as result:
                assert result.tobytes() == base.tobytes()


def test_sparse_large_document_and_tile_iteration():
    with TileDocument((8192, 8192), cache_bytes=1000) as doc:
        assert list(doc.iter_tiles((255, 255, 257, 257))) == [
            ((0, 0, 256, 256), (0, 0, 256, 256)),
            ((256, 0, 512, 256), (256, 0, 512, 256)),
            ((0, 256, 256, 512), (0, 256, 256, 512)),
            ((256, 256, 512, 512), (256, 256, 512, 512)),
        ]
        with Image.new("RGBA", (3, 3), (30, 50, 100, 0)) as edit:
            doc.paste(edit, (255, 255))
            with doc.crop((255, 255, 258, 258)) as result:
                assert result.tobytes() == edit.tobytes()
        with doc.copy() as duplicate, duplicate.crop((255, 255, 258, 258)) as result:
            assert result.getpixel((0, 0)) == (30, 50, 100, 0)
        assert doc.cache_size <= 1000


def test_close_waits_for_active_operation_and_cleans_file():
    doc = TileDocument((32, 32), tile_size=8)
    image = Image.new("RGBA", (32, 32), "red")
    started, release, closed = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def progress(done, _):
        if done == 1:
            started.set()
            assert release.wait(5)

    def write():
        try:
            doc.paste(image, (0, 0), progress=progress)
        except BaseException as error:
            errors.append(error)

    def close():
        doc.close()
        closed.set()

    writer = threading.Thread(target=write)
    closer = threading.Thread(target=close)
    try:
        writer.start()
        assert started.wait(5)
        closer.start()
        assert not closed.wait(0.05)
        release.set()
        writer.join(5)
        closer.join(5)
        assert closed.is_set()
        assert not errors
        assert not os.path.exists(doc.path)
    finally:
        release.set()
        writer.join(5)
        if closer.ident is not None:
            closer.join(5)
        doc.close()
        image.close()


@pytest.mark.parametrize("size, mode, tile_size, cache", [
    ((0, 1), "L", 8, 1), ((8193, 1), "L", 8, 1),
    ((1, 1), "RGB", 8, 1), ((1, 1), "L", 257, 1),
    ((1, 1), "L", 8, -1),
])
def test_invalid_options(size, mode, tile_size, cache):
    with pytest.raises(ValueError):
        TileDocument(size, mode, tile_size, cache)
