"""Atomic sibling staging shared by core exporters and UI save actions."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import stat
import tempfile

logger = logging.getLogger(__name__)


@contextmanager
def staged_output_path(destination, *, preserve_existing_mode=False, overwrite=True):
    """Publish a complete sibling file, optionally refusing an existing destination."""
    path = Path(destination)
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
            if overwrite:
                os.replace(staged, path)
            else:
                os.link(staged, path)
                staged.unlink()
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
