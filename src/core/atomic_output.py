"""Atomic sibling staging shared by core exporters and UI save actions."""
from contextlib import contextmanager
import ctypes
import errno
import logging
import os
from pathlib import Path
import stat
import sys
import tempfile

logger = logging.getLogger(__name__)
_MOVEFILE_REPLACE_EXISTING = 0x00000001
_MOVEFILE_WRITE_THROUGH = 0x00000008


def _rename_noreplace(source, destination):
    """Atomically rename without replacement, or fail if unavailable.

    Filesystems must implement the platform primitive; there is deliberately
    no check-then-rename or copy fallback when they do not.
    """
    if sys.platform == "win32":
        # Unlike POSIX rename, Python's Windows rename refuses existing targets.
        os.rename(source, destination)
        return

    if sys.platform not in ("linux", "darwin"):
        raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable")

    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux":
        name = "renameat2"
        arguments = (-100, os.fsencode(source), -100, os.fsencode(destination), 1)
        argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                    ctypes.c_char_p, ctypes.c_uint)
    else:
        name = "renamex_np"
        arguments = (os.fsencode(source), os.fsencode(destination), 4)
        argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    try:
        rename = getattr(libc, name)
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable") from exc
    rename.argtypes = argtypes
    rename.restype = ctypes.c_int
    if rename(*arguments) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(source), None, str(destination))


def _publish_noreplace(staged, path):
    try:
        os.link(staged, path)
    except OSError as exc:
        # Some filesystems disallow hard links but support exclusive rename.
        # Do not mask collisions, I/O errors, or unrelated permission failures.
        unsupported = {errno.EPERM, errno.ENOSYS, errno.ENOTSUP,
                       errno.EOPNOTSUPP, errno.EMLINK, errno.EINVAL}
        if exc.errno not in unsupported and getattr(exc, "winerror", None) not in (1, 50):
            raise
        try:
            _rename_noreplace(staged, path)
        except OSError as rename_exc:
            unsupported_rename = {errno.ENOSYS, errno.ENOTSUP,
                                  errno.EOPNOTSUPP, errno.EINVAL}
            winerror = getattr(rename_exc, "winerror", None)
            if not (winerror in (1, 50) if winerror is not None
                    else rename_exc.errno in unsupported_rename):
                raise
            raise OSError(
                rename_exc.errno,
                "Atomic no-replace publication is not supported on this "
                "filesystem or platform; choose another output filesystem",
                str(path),
            ) from rename_exc
    else:
        staged.unlink()


def _durable_replace(source, destination, *, replace=True):
    """Atomically publish a flushed file with platform write-through semantics."""
    if sys.platform == "win32":
        move_file = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move_file.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
        move_file.restype = ctypes.c_int
        flags = _MOVEFILE_WRITE_THROUGH
        if replace:
            flags |= _MOVEFILE_REPLACE_EXISTING
        if not move_file(os.fspath(source), os.fspath(destination), flags):
            error = ctypes.get_last_error()
            raise OSError(error, os.strerror(error), str(source), None, str(destination))
        return
    if replace:
        os.replace(source, destination)
    else:
        _publish_noreplace(source, Path(destination))


@contextmanager
def staged_output_path(
    destination, *, preserve_existing_mode=False, overwrite=True,
    durable=False, before_publish=None, after_publish=None,
):
    """Publish a complete sibling file, optionally refusing an existing destination."""
    path = Path(destination)
    if durable:
        _ensure_durable_directory(path.absolute().parent)
        _fsync_directory(path.absolute().parent)
    directory_fd = None
    if os.name == "posix" and os.unlink in os.supports_dir_fd:
        try:
            directory_fd = os.open(
                path.absolute().parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
        except OSError:
            pass
    try:
        handle = tempfile.NamedTemporaryFile(
            prefix=".alpha_fixer_save_", suffix=path.suffix,
            dir=str(path.absolute().parent), delete=False,
        )
        staged = Path(handle.name)
        try:
            handle.close()
            yield str(staged)
            if preserve_existing_mode and overwrite and os.name == "posix":
                try:
                    mode = stat.S_IMODE(path.stat().st_mode)
                except FileNotFoundError:
                    pass
                else:
                    staged.chmod(mode)
            if durable:
                with staged.open("r+b") as stream:
                    os.fsync(stream.fileno())
            if before_publish is not None:
                before_publish(str(staged))
            if overwrite:
                if durable:
                    _durable_replace(staged, path)
                else:
                    os.replace(staged, path)
            elif durable and sys.platform == "win32":
                _durable_replace(staged, path, replace=False)
            else:
                _publish_noreplace(staged, path)
            if durable:
                _fsync_directory(path.absolute().parent)
            if after_publish is not None:
                after_publish(str(path))
        except BaseException:
            # Cleanup may also fail on a disconnected/full filesystem. Preserve
            # the save error (or cancellation), not the secondary cleanup error.
            try:
                if directory_fd is None:
                    staged.unlink(missing_ok=True)
                else:
                    os.unlink(staged.name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("Failed to clean up staged save %s: %s", staged, exc)
            raise
    finally:
        if directory_fd is not None:
            try:
                os.close(directory_fd)
            except OSError as exc:
                logger.warning("Failed to close staged save directory: %s", exc)


def _fsync_directory(directory):
    if sys.platform == "win32":
        # Windows directory handles do not expose a portable fsync equivalent.
        # Durable replacements use MOVEFILE_WRITE_THROUGH after flushing data.
        return
    if os.name != "posix":
        raise OSError(errno.ENOTSUP, "Durable directory synchronization is unavailable")
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _ensure_durable_directory(directory):
    missing = []
    current = Path(directory)
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for child in reversed(missing):
        try:
            child.mkdir()
        except FileExistsError:
            if not child.is_dir():
                raise
        _fsync_directory(child.parent)
