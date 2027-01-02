"""Disk-backed, tile-addressed images and windowed RGBA compositing.

``paste(..., capture_patch=True)`` returns a disk-backed TilePatch owned by the
caller. Close documents and patches explicitly, preferably with a context
manager. Progress callbacks receive (completed_tiles, total_tiles).

``cleanup_orphaned_temp_storage()`` explicitly reclaims marked, unlocked temp
databases. Unmarked legacy files and uncertain storage are deliberately left
alone; no PID-based liveness inference is used.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import ExitStack
import os
import re
import sqlite3
import stat
import tempfile
import threading

from PIL import Image, ImageChops

from .atlas_processing import check_cancelled, iter_tiles

MAX_DIMENSION = 8192
MAX_DOCUMENT_PIXELS = MAX_DIMENSION * MAX_DIMENSION
MAX_TILE_SIZE = 256
DEFAULT_CACHE_BYTES = 16 * 1024 * 1024
_TEMP_APPLICATION_ID = 0x41544C54
_TEMP_NAME = re.compile(r"atlas-[a-z0-9_]{8}\.sqlite\Z")
_leases = {}
_leases_lock = threading.RLock()
_SQLITE_SIDECARS = ("-journal", "-wal", "-shm")


def _try_storage_lock(fd):
    """Lock independently of SQLite, including on Windows and after fork."""
    try:
        if os.name == "posix":
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif os.name == "nt":
            import msvcrt
            # Outside SQLite's locking bytes and all supported tile payloads.
            os.lseek(fd, 1 << 62, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            return False
        return True
    except (ImportError, OSError):
        return False


def _safe_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and bool(info.st_ino)
            and not (getattr(info, "st_file_attributes", 0)
                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
            and (not hasattr(os, "getuid") or info.st_uid == os.getuid()))


def _same_file(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _open_storage(path):
    """Reject links (also on platforms without O_NOFOLLOW) before using a file."""
    before = os.lstat(path)
    if not _safe_file(before):
        return None
    fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0))
    try:
        opened = os.fstat(fd)
        if not _safe_file(opened) or not _same_file(before, opened):
            os.close(fd)
            return None
        return fd
    except BaseException:
        os.close(fd)
        raise


def cleanup_orphaned_temp_storage():
    """Return the number of abandoned databases removed from tempfile.gettempdir().

    Only new-format atlas temp databases with our SQLite application ID, owned
    by this user, and protected by a successfully acquired OS advisory lock are
    eligible. Active documents/patches, legacy files, links, hard links, and
    databases with SQLite sidecars are skipped. In particular, interrupted
    transactions are left for manual cleanup rather than guessing which
    adjacent files belong to them. Unsupported locking/filesystems fail closed.
    Windows currently leaves orphans because its unlink semantics require
    releasing the lock before deletion. Normal explicit close works there.
    Call explicitly, for example once when opening the atlas Builder.
    """
    removed = 0
    try:
        entries = os.listdir(tempfile.gettempdir())
    except OSError:
        return removed
    for name in entries:
        if not _TEMP_NAME.fullmatch(name):
            continue
        path = os.path.join(tempfile.gettempdir(), name)
        fd = None
        try:
            with _leases_lock:
                if path in _leases:
                    continue
                fd = _open_storage(path)
                if fd is None or not _try_storage_lock(fd):
                    continue
                os.lseek(fd, 0, os.SEEK_SET)
                header = os.read(fd, 100)
                if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
                        or int.from_bytes(header[68:72], "big") != _TEMP_APPLICATION_ID):
                    continue
                if any(os.path.lexists(path + suffix) for suffix in _SQLITE_SIDECARS):
                    continue
                current = os.lstat(path)
                if not _safe_file(current) or not _same_file(current, os.fstat(fd)):
                    continue
                # Windows cannot unlink a file while our descriptor is open.
                # Do not release the lifetime lock and introduce a claim race.
                if os.name == "nt":
                    continue
                os.unlink(path)
                removed += 1
        except OSError:
            pass
        finally:
            if fd is not None:
                os.close(fd)
    return removed


def _mark_storage(path, db):
    with _leases_lock:
        lease = _leases.get(path)
        marked = bool(lease and lease[1] == os.getpid() and lease[2])
        db.execute(f"PRAGMA application_id={_TEMP_APPLICATION_ID if marked else 0}")


def _database():
    handle = tempfile.NamedTemporaryFile(prefix="atlas-", suffix=".sqlite", delete=False)
    path = handle.name
    handle.close()
    fd = None
    db = None
    try:
        with _leases_lock:
            fd = _open_storage(path)
            if fd is None:
                raise OSError("Atlas temporary database identity is uncertain")
            locked = _try_storage_lock(fd)
            _leases[path] = (fd, os.getpid(), locked)
            fd = None
        db = sqlite3.connect(path, check_same_thread=False)
        db.execute("PRAGMA cache_size=-256")
        db.execute("PRAGMA temp_store=FILE")
        _mark_storage(path, db)
        return path, db
    except BaseException:
        if db is not None:
            db.close()
        if fd is not None:
            os.close(fd)
        _remove_database(path)
        raise


def _remove_database(path):
    with _leases_lock:
        lease = _leases.pop(path, None)
        if lease is None:
            return
        fd, pid, _ = lease
        try:
            # A forked child must never remove a parent's still-live document.
            if pid != os.getpid():
                return
            original = os.fstat(fd) if fd is not None else None
            # Windows requires releasing our descriptor after SQLite closes.
            if os.name == "nt" and fd is not None:
                os.close(fd)
                fd = None
            try:
                info = os.lstat(path)
                if _safe_file(info) and original is not None and _same_file(original, info):
                    # SQLite removes its own sidecars on close. Never unlink
                    # arbitrary adjacent files just because their names match.
                    os.unlink(path)
            except FileNotFoundError:
                pass
        finally:
            if fd is not None:
                os.close(fd)


def _box(box):
    if (not isinstance(box, (tuple, list)) or len(box) != 4
            or any(type(v) is not int for v in box)
            or box[2] < box[0] or box[3] < box[1]):
        raise ValueError("Invalid image box")
    return tuple(box)


def _intersection(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    return left, top, max(left, right), max(top, bottom)


def _union(a, b):
    if a is None:
        return b
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


class TileDocument:
    """Mutable L or RGBA image with a bounded immutable-byte tile cache."""

    def __init__(self, size, mode="RGBA", tile_size=256,
                 cache_bytes=DEFAULT_CACHE_BYTES):
        if (not isinstance(size, (tuple, list)) or len(size) != 2
                or any(type(v) is not int or not 1 <= v <= MAX_DIMENSION for v in size)):
            raise ValueError("Invalid document size")
        if mode not in ("L", "RGBA"):
            raise ValueError("Document mode must be L or RGBA")
        if type(tile_size) is not int or not 1 <= tile_size <= MAX_TILE_SIZE:
            raise ValueError("Invalid tile size")
        if type(cache_bytes) is not int or cache_bytes < 0:
            raise ValueError("Invalid cache size")
        self.size = tuple(size)
        self.mode = mode
        self.tile_size = tile_size
        self.cache_bytes = cache_bytes
        self._cache = OrderedDict()
        self._cache_size = 0
        self._lock = threading.RLock()
        self._closed = False
        self._revision = 0
        self._content_identity = object()
        self._dirty_box = None
        self.path, self._db = _database()
        try:
            self._db.execute("CREATE TABLE tiles (x INTEGER, y INTEGER, data BLOB NOT NULL, PRIMARY KEY(x,y))")
            self._db.commit()
        except BaseException:
            self.close()
            raise

    @property
    def cache_size(self):
        with self._lock:
            return self._cache_size

    @property
    def revision(self):
        """Number of committed operations that changed at least one tile."""
        with self._lock:
            return self._revision

    @property
    def content_identity(self):
            """Opaque identity shared only by exact snapshots of the same pixels."""
            return self._content_identity

    @property
    def dirty_box(self):
        """Union of changed tile bounds since the last clear, or None."""
        with self._lock:
            return self._dirty_box

    def clear_dirty(self):
        with self._lock:
            self._ensure_open()
            self._dirty_box = None

    @property
    def width(self):
        return self.size[0]

    @property
    def height(self):
        return self.size[1]

    def _ensure_open(self):
        if self._closed:
            raise ValueError("Document is closed")

    def _tile_box(self, x, y):
        return (x, y, min(x + self.tile_size, self.size[0]),
                min(y + self.tile_size, self.size[1]))

    def iter_tiles(self, box=None, *, cancel_check=None):
        """Yield (core, halo) boxes on the document's fixed tile grid."""
        with self._lock:
            self._ensure_open()
            bounds = (0, 0, *self.size)
            region = bounds if box is None else _intersection(_box(box), bounds)
        if region[0] >= region[2] or region[1] >= region[3]:
            check_cancelled(cancel_check)
            return
        origin = (region[0] // self.tile_size * self.tile_size,
                  region[1] // self.tile_size * self.tile_size)
        end = (min(self.size[0], ((region[2] - 1) // self.tile_size + 1) * self.tile_size),
               min(self.size[1], ((region[3] - 1) // self.tile_size + 1) * self.tile_size))
        for core, _ in iter_tiles((*origin, *end), tile_size=self.tile_size,
                                  cancel_check=cancel_check):
            with self._lock:
                self._ensure_open()
            yield core, core

    def _get_tile(self, x, y):
        key = (x, y)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        row = self._db.execute("SELECT data FROM tiles WHERE x=? AND y=?", key).fetchone()
        bounds = self._tile_box(x, y)
        data = bytes(row[0]) if row else bytes(
            (bounds[2] - x) * (bounds[3] - y) * (4 if self.mode == "RGBA" else 1))
        self._remember(key, data)
        return data

    def _remember(self, key, data):
        previous = self._cache.pop(key, None)
        if previous is not None:
            self._cache_size -= len(previous)
        if len(data) <= self.cache_bytes:
            while self._cache and self._cache_size + len(data) > self.cache_bytes:
                _, removed = self._cache.popitem(last=False)
                self._cache_size -= len(removed)
            self._cache[key] = data
            self._cache_size += len(data)

    def _write_tile(self, x, y, data):
        if any(data):
            self._db.execute("INSERT OR REPLACE INTO tiles VALUES (?, ?, ?)", (x, y, data))
        else:
            self._db.execute("DELETE FROM tiles WHERE x=? AND y=?", (x, y))
        self._remember((x, y), data)

    def _clear_cache(self):
        self._cache.clear()
        self._cache_size = 0

    def _mark_changed(self, bounds):
        if bounds is not None:
            self._revision += 1
            self._content_identity = object()
            self._dirty_box = _union(self._dirty_box, bounds)

    def crop(self, box):
        """Return a Pillow window, padding outside the document with zeros."""
        box = _box(box)
        with self._lock:
            self._ensure_open()
            result = Image.new(self.mode, (box[2] - box[0], box[3] - box[1]))
            try:
                for core, _ in self.iter_tiles(box):
                    area = _intersection(core, box)
                    tile = Image.frombytes(self.mode, (core[2] - core[0], core[3] - core[1]),
                                           self._get_tile(core[0], core[1]))
                    with tile:
                        with tile.crop((area[0] - core[0], area[1] - core[1],
                                        area[2] - core[0], area[3] - core[1])) as part:
                            result.paste(part, (area[0] - box[0], area[1] - box[1]))
                return result
            except BaseException:
                result.close()
                raise

    def paste(self, image, box, *, cancel_check=None, progress=None, capture_patch=False):
        """Atomically replace a region. A captured patch must be explicitly closed."""
        if not isinstance(image, Image.Image) or image.mode != self.mode:
            raise ValueError("Paste image must match document mode")
        if isinstance(box, (tuple, list)) and len(box) == 2:
            if any(type(v) is not int for v in box):
                raise ValueError("Invalid paste position")
            box = (box[0], box[1], box[0] + image.width, box[1] + image.height)
        box = _box(box)
        if image.size != (box[2] - box[0], box[3] - box[1]):
            raise ValueError("Paste box must match image size")
        if progress is not None and not callable(progress):
            raise ValueError("Invalid progress callback")
        with self._lock:
            self._ensure_open()
            if self._db.in_transaction:
                raise ValueError("Document write transaction is already active")
            check_cancelled(cancel_check)
            region = _intersection(box, (0, 0, *self.size))
            count = (0 if region[0] >= region[2] or region[1] >= region[3] else
                     ((region[2] - 1) // self.tile_size - region[0] // self.tile_size + 1)
                     * ((region[3] - 1) // self.tile_size - region[1] // self.tile_size + 1))
            patch = TilePatch(self) if capture_patch else None
            changed = None
            try:
                self._db.execute("BEGIN")
                for index, (core, _) in enumerate(self.iter_tiles(box, cancel_check=cancel_check), 1):
                    x, y = core[:2]
                    before = self._get_tile(x, y)
                    area = _intersection(core, box)
                    with Image.frombytes(self.mode, (core[2] - x, core[3] - y), before) as tile:
                        with image.crop((area[0] - box[0], area[1] - box[1],
                                         area[2] - box[0], area[3] - box[1])) as part:
                            tile.paste(part, (area[0] - x, area[1] - y))
                        after = tile.tobytes()
                    if before != after:
                        if patch is not None:
                            patch._db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?, ?, ?)",
                                              (x, y, core[2] - x, core[3] - y, before, after))
                        self._write_tile(x, y, after)
                        changed = _union(changed, core)
                    if progress is not None:
                        progress(index, count)
                check_cancelled(cancel_check)
                if patch is not None:
                    patch._db.commit()
                self._db.commit()
                self._mark_changed(changed)
                return patch
            except BaseException:
                self._db.rollback()
                self._clear_cache()
                if patch is not None:
                    patch.close()
                raise

    @classmethod
    def from_image(cls, image, cancel_check=None, *, tile_size=256,
                   cache_bytes=DEFAULT_CACHE_BYTES, progress=None):
        if not isinstance(image, Image.Image):
            raise ValueError("Expected a Pillow image")
        document = cls(image.size, image.mode, tile_size, cache_bytes)
        try:
            document.paste(image, (0, 0), cancel_check=cancel_check, progress=progress)
            return document
        except BaseException:
            document.close()
            raise

    def to_image(self):
        """Explicitly allocate and return the entire image."""
        return self.crop((0, 0, *self.size))

    def getpixel(self, xy):
        if (not isinstance(xy, (tuple, list)) or len(xy) != 2
                or any(type(v) is not int for v in xy)
                or not (0 <= xy[0] < self.width and 0 <= xy[1] < self.height)):
            raise IndexError("pixel index out of range")
        with self.crop((xy[0], xy[1], xy[0] + 1, xy[1] + 1)) as window:
            return window.getpixel((0, 0))

    def tobytes(self):
        """Explicitly allocate the full image and return its raw bytes."""
        with self.to_image() as image:
            return image.tobytes()

    def copy(self, *, cancel_check=None, progress=None):
        with self._lock:
            self._ensure_open()
            if self._db.in_transaction:
                raise ValueError("Cannot copy during a document write transaction")
            check_cancelled(cancel_check)
            result = TileDocument(self.size, self.mode, self.tile_size, self.cache_bytes)
            try:
                if (not _leases[result.path][2]
                        and self._db.execute("PRAGMA application_id").fetchone()[0]
                        == _TEMP_APPLICATION_ID):
                    # Backup copies the marker too; never publish it into an
                    # unlocked, live destination, even for a brief interval.
                    raise OSError("Cannot copy marked atlas storage without a lifetime lock")
                def report(status, remaining, total):
                    check_cancelled(cancel_check)
                    if progress is not None:
                        progress(total - remaining, total)
                self._db.backup(result._db, pages=64, progress=report)
                _mark_storage(result.path, result._db)
                check_cancelled(cancel_check)
                result._revision = self._revision
                result._content_identity = self._content_identity
                result._dirty_box = self._dirty_box
                return result
            except BaseException:
                result.close()
                raise

    snapshot = copy

    def close(self):
        with self._lock:
            if not self._closed:
                if self._db.in_transaction:
                    raise ValueError("Cannot close during a document write transaction")
                self._closed = True
                try:
                    self._db.close()
                finally:
                    self._clear_cache()
                    _remove_database(self.path)

    def __enter__(self):
        with self._lock:
            self._ensure_open()
            return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        if hasattr(self, "_db"):
            self.close()


class TilePatch:
    """Disk-backed before/after bytes for only the tiles changed by one edit."""

    def __init__(self, document):
        self.size, self.mode, self.tile_size = document.size, document.mode, document.tile_size
        self._lock = threading.RLock()
        self._closed = False
        self._applying = False
        self.path, self._db = _database()
        try:
            self._db.execute("CREATE TABLE tiles (x INTEGER, y INTEGER, width INTEGER, height INTEGER, before BLOB, after BLOB, PRIMARY KEY(x,y))")
            self._db.commit()
        except BaseException:
            self.close()
            raise

    @classmethod
    def capture(cls, document, image, box, *, cancel_check=None, progress=None):
        return document.paste(image, box, cancel_check=cancel_check,
                              progress=progress, capture_patch=True)

    @classmethod
    def between(cls, before, after, *, cancel_check=None):
        """Capture changed tile subrectangles without modifying either input."""
        if not isinstance(before, TileDocument) or not isinstance(after, (TileDocument, Image.Image)):
            raise ValueError("Expected a document and a matching document or image")
        if (before.size != after.size or before.mode != after.mode or
                (isinstance(after, TileDocument) and before.tile_size != after.tile_size)):
            raise ValueError("Patch inputs do not match")
        documents = {before}
        if isinstance(after, TileDocument):
            documents.add(after)
        with ExitStack() as stack:
            for document in sorted(documents, key=id):
                stack.enter_context(document._lock)
                document._ensure_open()
            check_cancelled(cancel_check)
            patch = cls(before)
            try:
                if (isinstance(after, TileDocument)
                        and before.content_identity is after.content_identity):
                    patch._db.commit()
                    return patch
                for core, _ in before.iter_tiles(cancel_check=cancel_check):
                    x, y = core[:2]
                    size = core[2] - x, core[3] - y
                    original = before._get_tile(x, y)
                    if isinstance(after, TileDocument):
                        updated = after._get_tile(x, y)
                    else:
                        with after.crop(core) as window:
                            updated = window.tobytes()
                    if original == updated:
                        continue
                    with Image.frombytes(before.mode, size, original) as a, \
                            Image.frombytes(before.mode, size, updated) as b, \
                            ImageChops.difference(a, b) as difference:
                        bounds = None
                        for channel in difference.split():
                            with channel:
                                channel_box = channel.getbbox()
                                if channel_box is not None:
                                    bounds = _union(bounds, channel_box)
                        with a.crop(bounds) as left, b.crop(bounds) as right:
                            patch._db.execute(
                                "INSERT INTO tiles VALUES (?, ?, ?, ?, ?, ?)",
                                (x + bounds[0], y + bounds[1],
                                 bounds[2] - bounds[0], bounds[3] - bounds[1],
                                 left.tobytes(), right.tobytes()),
                            )
                check_cancelled(cancel_check)
                patch._db.commit()
                return patch
            except BaseException:
                patch.close()
                raise

    @property
    def count(self):
        with self._lock:
            if self._closed:
                raise ValueError("Patch is closed")
            return self._db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]

    @property
    def payload_bytes(self):
        with self._lock:
            if self._closed:
                raise ValueError("Patch is closed")
            return self._db.execute(
                "SELECT COALESCE(SUM(length(before) + length(after)), 0) FROM tiles"
            ).fetchone()[0]

    def apply_image(self, image, forward=True):
        """Apply one side of the patch to an existing matching Pillow image."""
        if (not isinstance(image, Image.Image) or image.mode != self.mode
                or image.size != self.size or type(forward) is not bool):
            raise ValueError("Image does not match patch")
        with self._lock:
            if self._closed:
                raise ValueError("Patch is closed")
            column = "after" if forward else "before"
            rows = self._db.execute(f"SELECT x, y, width, height, {column} FROM tiles")
            try:
                for x, y, width, height, data in rows:
                    with Image.frombytes(self.mode, (width, height), bytes(data)) as window:
                        image.paste(window, (x, y))
            finally:
                rows.close()

    def _apply(self, document, column, cancel_check, progress):
        if not isinstance(document, TileDocument):
            raise ValueError("Expected a TileDocument")
        if progress is not None and not callable(progress):
            raise ValueError("Invalid progress callback")
        with self._lock, document._lock:
            if self._closed:
                raise ValueError("Patch is closed")
            document._ensure_open()
            if (document.size, document.mode, document.tile_size) != (self.size, self.mode, self.tile_size):
                raise ValueError("Patch does not match document")
            if document._db.in_transaction:
                raise ValueError("Document write transaction is already active")
            check_cancelled(cancel_check)
            total = self._db.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
            changed = None
            self._applying = True
            try:
                document._db.execute("BEGIN")
                rows = self._db.execute(
                    f"SELECT x, y, width, height, {column} FROM tiles ORDER BY y, x")
                try:
                    for index, (x, y, width, height, data) in enumerate(rows, 1):
                        check_cancelled(cancel_check)
                        tile_x = x // document.tile_size * document.tile_size
                        tile_y = y // document.tile_size * document.tile_size
                        core = document._tile_box(tile_x, tile_y)
                        original = document._get_tile(tile_x, tile_y)
                        with Image.frombytes(document.mode, (core[2] - tile_x, core[3] - tile_y),
                                             original) as tile, \
                                Image.frombytes(document.mode, (width, height), bytes(data)) as window:
                            tile.paste(window, (x - tile_x, y - tile_y))
                            updated = tile.tobytes()
                        if original != updated:
                            document._write_tile(tile_x, tile_y, updated)
                            changed = _union(changed, core)
                        if progress is not None:
                            progress(index, total)
                finally:
                    rows.close()
                check_cancelled(cancel_check)
                document._db.commit()
                document._mark_changed(changed)
            except BaseException:
                document._db.rollback()
                document._clear_cache()
                raise
            finally:
                self._applying = False

    def undo(self, document, *, cancel_check=None, progress=None):
        self._apply(document, "before", cancel_check, progress)

    def redo(self, document, *, cancel_check=None, progress=None):
        self._apply(document, "after", cancel_check, progress)

    def close(self):
        with self._lock:
            if not self._closed:
                if self._applying:
                    raise ValueError("Cannot close during patch replay")
                self._closed = True
                try:
                    self._db.close()
                finally:
                    _remove_database(self.path)

    def __enter__(self):
        with self._lock:
            if self._closed:
                raise ValueError("Patch is closed")
            return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        if hasattr(self, "_db"):
            self.close()


class LayerStack:
    """Bottom-to-top RGBA documents, optionally paired with L mask documents."""

    def __init__(self, layers):
        self.layers = tuple((layer if isinstance(layer, tuple) else (layer, None))
                            for layer in layers)
        if not self.layers or any(len(item) != 2 for item in self.layers):
            raise ValueError("At least one layer is required")
        first = self.layers[0][0]
        if not isinstance(first, TileDocument):
            raise ValueError("Invalid layer")
        self.size = first.size
        for item in self.layers:
            layer, mask = item
            if (not isinstance(layer, TileDocument) or layer.mode != "RGBA"
                    or layer.size != self.size or (mask is not None and
                    (not isinstance(mask, TileDocument) or mask.mode != "L"
                     or mask.size != self.size))):
                raise ValueError("Layer or mask does not match stack")

    def crop(self, box):
        box = _box(box)
        documents = {doc for layer in self.layers for doc in layer if doc is not None}
        with ExitStack() as stack:
            for doc in sorted(documents, key=id):
                stack.enter_context(doc._lock)
                doc._ensure_open()
            def apply_mask(source, mask):
                if mask is not None:
                    with mask.crop(box) as mask_window, source.getchannel("A") as alpha:
                        with ImageChops.multiply(alpha, mask_window) as masked:
                            source.putalpha(masked)

            first, first_mask = self.layers[0]
            result = first.crop(box)
            try:
                apply_mask(result, first_mask)
                for layer, mask in self.layers[1:]:
                    with layer.crop(box) as source:
                        apply_mask(source, mask)
                        combined = Image.alpha_composite(result, source)
                        result.close()
                        result = combined
                return result
            except BaseException:
                result.close()
                raise

    composite = crop
