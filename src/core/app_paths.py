"""Writable application storage without requiring a writable installation."""

import os
import logging
from pathlib import Path
import sys
import tempfile
import threading

from ..version import APP_INTERNAL_NAME, LEGACY_APP_IDENTIFIER

logger = logging.getLogger(__name__)


def start_atlas_orphan_cleanup():
    """Reclaim safely identifiable abandoned atlas storage off the UI thread."""
    def cleanup():
        try:
            from .atlas_document import cleanup_orphaned_temp_storage

            removed = cleanup_orphaned_temp_storage()
            if removed:
                logger.info("Removed %d abandoned atlas temporary databases", removed)
        except Exception:
            logger.warning("Atlas temporary storage cleanup failed", exc_info=True)

    try:
        worker = threading.Thread(target=cleanup, name="atlas-orphan-cleanup", daemon=True)
        worker.start()
        return worker
    except Exception:
        logger.warning("Could not start atlas temporary storage cleanup", exc_info=True)
        return None


def user_data_directory() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / LEGACY_APP_IDENTIFIER


def legacy_application_data_directory(current: Path | None = None) -> Path:
    """Keep Qt app-specific data under the pre-branding application identity."""
    if current is None:
        from PyQt6.QtCore import QStandardPaths

        location = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppDataLocation
        )
        if not location:
            return user_data_directory()
        current = Path(location)
    if current.name.casefold() == APP_INTERNAL_NAME.casefold():
        return current.parent / LEGACY_APP_IDENTIFIER
    return current


def writable_app_directory(preferred: Path, subdirectory: str = "") -> Path:
    """Retain portable storage when writable; otherwise use per-user data."""
    if preferred.is_dir():
        try:
            with tempfile.TemporaryFile(dir=preferred):
                return preferred
        except OSError:
            logger.warning(
                "Falling back to per-user application data because %s is not writable",
                preferred,
                exc_info=True,
            )
    fallback = user_data_directory()
    if subdirectory:
        fallback /= subdirectory
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback
