import copy
import json
import struct
import zipfile

import pytest
from PIL import Image

from src.core.atlas_document import TileDocument
from src.core.atlas_processing import AtlasProcessingCancelled
from src.core.texture_atlas import (
    decode_project_document, decode_project_image, load_project, save_project,
)


def test_tiled_project_roundtrip_owns_documents_and_preserves_hidden_rgb(tmp_path):
    path = tmp_path / "atlas.project"
    with Image.new("RGBA", (7, 5), (11, 22, 33, 0)) as image:
        image.putpixel((6, 4), (90, 80, 70, 120))
        with TileDocument.from_image(image, tile_size=3) as source:
            updates = []
            save_project(path, "source.png", image.size, [], {}, source,
                         progress=lambda done, total: updates.append((done, total)))
            assert updates[0] == (0, 6)
            assert updates[-1] == (6, 6)
            with source.to_image() as restored:
                assert restored.tobytes() == image.tobytes()
        with load_project(path) as loaded:
            assert set(loaded) == {"format", "version", "source", "size",
                                   "regions", "settings", "working_png"}
            assert loaded["version"] == 1 and loaded["working_png"] is None
            with decode_project_image(loaded) as restored:
                assert restored.tobytes() == image.tobytes()
            with decode_project_document(loaded) as independent:
                with loaded.copy() as copied, copy.deepcopy(loaded) as deep:
                    loaded.close()
                    with independent.to_image() as restored, copied.tile_document.to_image() as c:
                        assert restored.tobytes() == image.tobytes() == c.tobytes()
                    with deep.tile_document.to_image() as restored:
                        assert restored.tobytes() == image.tobytes()
            with pytest.raises(ValueError, match="closed"):
                decode_project_image(loaded)


def test_legacy_project_compatibility_and_document_conversion(tmp_path):
    path = tmp_path / "legacy.json"
    with Image.new("RGBA", (3, 2), (25, 30, 45, 0)) as image:
        save_project(path, "source.png", image.size, [], working_image=image)
        loaded = load_project(path)
        assert type(loaded) is dict
        assert loaded["working_png"] is not None
        with decode_project_document(loaded) as doc, doc.to_image() as restored:
            assert restored.tobytes() == image.tobytes()
        save_project(path, "source.png", image.size, [])
        assert decode_project_document(load_project(path)) is None


def test_8k_document_roundtrip_does_not_change_legacy_limit(tmp_path):
    path = tmp_path / "large.project"
    with TileDocument((8192, 8192)) as source:
        with Image.new("RGBA", (1, 1), (12, 34, 56, 0)) as pixel:
            source.paste(pixel, (8191, 8191))
        save_project(path, "source.png", source.size, [],
                     {"shading_layers": []}, source)
        with load_project(path) as loaded:
            assert loaded["size"] == [8192, 8192]
            with loaded.tile_document.crop((8191, 8191, 8192, 8192)) as restored:
                assert restored.getpixel((0, 0)) == (12, 34, 56, 0)
    with pytest.raises(ValueError, match="dimensions"):
        save_project(path, "source.png", (8192, 8192), [])


def test_cancellation_keeps_previous_file_for_both_formats(tmp_path):
    path = tmp_path / "atlas.project"
    path.write_bytes(b"old")
    with Image.new("RGBA", (6, 4), (1, 2, 3, 0)) as image:
        with TileDocument.from_image(image, tile_size=2) as tiled:
            for source in (image, tiled):
                cancelled = [False]

                def progress(done, total):
                    if done:
                        cancelled[0] = True

                with pytest.raises(AtlasProcessingCancelled):
                    save_project(path, "source.png", image.size, [], working_image=source,
                                 cancel_check=lambda: cancelled[0], progress=progress)
                assert path.read_bytes() == b"old"
            save_project(path, "source.png", image.size, [], working_image=tiled)
            with pytest.raises(AtlasProcessingCancelled):
                load_project(path, cancel_check=lambda: True)


def test_cancelled_load_closes_partial_document(tmp_path, monkeypatch):
    path = tmp_path / "atlas.project"
    with Image.new("RGBA", (6, 4), (1, 2, 3, 0)) as image:
        with TileDocument.from_image(image, tile_size=2) as tiled:
            save_project(path, "source.png", image.size, [], working_image=tiled)
    closed = []
    original_close = TileDocument.close

    def close(document):
        closed.append(id(document))
        original_close(document)

    monkeypatch.setattr(TileDocument, "close", close)
    cancelled = [False]

    def progress(done, total):
        if done:
            cancelled[0] = True

    with pytest.raises(AtlasProcessingCancelled):
        load_project(path, cancel_check=lambda: cancelled[0], progress=progress)
    assert len(set(closed)) == 1


@pytest.mark.parametrize("corruption", ["count", "directory_size", "underreported_count"])
def test_oversized_directory_rejected_before_zipfile(tmp_path, monkeypatch, corruption):
    from src.core import texture_atlas

    path = tmp_path / "atlas.project"
    with TileDocument((5, 3), tile_size=2) as tiled:
        save_project(path, "source.png", tiled.size, [], working_image=tiled)
    data = bytearray(path.read_bytes())
    end = len(data) - 22
    assert data[end:end + 4] == b"PK\x05\x06"
    if corruption == "directory_size":
        struct.pack_into("<I", data, end + 12,
                         texture_atlas._MAX_PROJECT_CENTRAL_DIRECTORY_BYTES + 1)
    else:
        monkeypatch.setattr(texture_atlas, "_MAX_PROJECT_TILES", 2)
        if corruption == "underreported_count":
            struct.pack_into("<HH", data, end + 8, 1, 1)
    path.write_bytes(data)

    def forbidden(*args, **kwargs):
        pytest.fail("ZipFile was constructed for an invalid central directory")

    monkeypatch.setattr(zipfile, "ZipFile", forbidden)
    with pytest.raises(ValueError):
        load_project(path)


@pytest.mark.parametrize("oversized", [False, True])
def test_zip64_directory_counts_are_bounded(tmp_path, monkeypatch, oversized):
    from src.core import texture_atlas

    path = tmp_path / "atlas.project"
    with TileDocument((5, 3), tile_size=2) as tiled:
        save_project(path, "source.png", tiled.size, [], working_image=tiled)
    data = path.read_bytes()
    end = data[-22:]
    fields = struct.unpack(zipfile.structEndArchive, end)
    count = texture_atlas._MAX_PROJECT_TILES + 2 if oversized else fields[4]
    directory_size, directory_offset = fields[5:7]
    record_offset = len(data) - len(end)
    record = struct.pack(zipfile.structEndArchive64, zipfile.stringEndArchive64,
                         44, 45, 45, 0, 0, count, count,
                         directory_size, directory_offset)
    locator = struct.pack(zipfile.structEndArchive64Locator,
                          zipfile.stringEndArchive64Locator, 0, record_offset, 1)
    path.write_bytes(data[:-22] + record + locator + end)
    if oversized:
        def forbidden(*args, **kwargs):
            pytest.fail("ZipFile was constructed for an invalid ZIP64 directory")

        monkeypatch.setattr(zipfile, "ZipFile", forbidden)
        with pytest.raises(ValueError):
            load_project(path)
    else:
        with load_project(path) as loaded:
            assert loaded.tile_document.size == (5, 3)


@pytest.mark.parametrize("corruption", [
    "extra", "duplicate", "missing", "short", "wrong_mode", "wrong_tile",
    "wrong_version", "duplicate_metadata_key", "traversal", "bad_crc",
    "infinite_number", "bad_tile_size",
])
def test_tiled_project_rejects_malformed_archives(tmp_path, corruption):
    path = tmp_path / "atlas.project"
    with Image.new("RGBA", (5, 3), (1, 2, 3, 0)) as image:
        with TileDocument.from_image(image, tile_size=2) as doc:
            save_project(path, "source.png", image.size, [], working_image=doc)
    with zipfile.ZipFile(path) as archive:
        contents = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    meta = json.loads(contents["metadata.json"])
    first = meta["tiles"][0]["path"]
    if corruption == "wrong_mode":
        meta["mode"] = "RGB"
    elif corruption == "wrong_tile":
        meta["tiles"][0]["width"] += 1
    elif corruption == "wrong_version":
        meta["project"]["version"] = True
    elif corruption == "traversal":
        meta["tiles"][0]["path"] = "../escape"
    elif corruption == "bad_tile_size":
        meta["tile_size"] = True
    contents["metadata.json"] = json.dumps(meta).encode()
    if corruption == "duplicate_metadata_key":
        contents["metadata.json"] = contents["metadata.json"][:-1] + b', "mode":"RGBA"}'
    elif corruption == "infinite_number":
        contents["metadata.json"] = contents["metadata.json"].replace(
            b'"settings": {}', b'"settings": {"number": 1e999}')
    if corruption == "extra":
        contents["extra"] = b"unexpected"
    elif corruption == "missing":
        del contents[first]
    elif corruption == "short":
        contents[first] = contents[first][:-1]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, payload in contents.items():
            archive.writestr(name, payload)
        if corruption == "duplicate":
            with pytest.warns(UserWarning):
                archive.writestr(first, b"duplicate")
    if corruption == "bad_crc":
        data = bytearray(path.read_bytes())
        offset = data.index(contents[first])
        data[offset] ^= 1
        path.write_bytes(data)
    with pytest.raises(ValueError):
        load_project(path)
