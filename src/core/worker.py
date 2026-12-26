"""
Background worker threads for the Alpha & RGBA Adjuster and Converter tools.

Uses QThread + signals for safe UI communication without blocking the main thread.

For large batches (>= _LARGE_BATCH_THRESHOLD files) the workers suppress
per-file success log messages and emit progress updates at most every
_PROGRESS_MIN_INTERVAL seconds to prevent flooding the UI event queue.
"""
import os
import shutil
import time
import traceback
import logging
import gc
import concurrent.futures
import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

# Above this number of files, suppress individual success log lines and
# throttle progress signals to keep the UI responsive.
_LARGE_BATCH_THRESHOLD = 1_000
# Minimum seconds between consecutive progress signal emissions in large-batch mode.
_PROGRESS_MIN_INTERVAL = 0.1   # 100 ms
_LARGE_FILE_BYTES = 256 * 1024 * 1024
_HEAVY_BATCH_BYTES = 1024 * 1024 * 1024
_GC_CLEANUP_INTERVAL = 32

from .alpha_processor import (
    load_image,
    save_image,
    apply_alpha_preset,
    apply_manual_alpha,
    apply_alpha_postprocess,
)
from .file_converter import (
    SUPPORTED_OUTPUT_FORMATS, convert_file, build_output_path, output_format_discards_alpha,
    get_tiff_page_count, tiff_first_page_note, _is_compressed_svg,
)
from .conversion_recipes import recipe_may_add_alpha, recipe_target_format, validate_recipe
from .presets import AlphaPreset
from src.ui._ui_utils import staged_output_path

logger = logging.getLogger(__name__)

_ALPHA_PROMOTE_FORMATS = {
    ".jpg", ".jpeg", ".jfif", ".jpe", ".bmp",
    ".pbm", ".pgm", ".pnm", ".ppm", ".pcx",
}
_CONVERTER_ALPHA_FALLBACK_FORMAT = ("PNG", ".png")


# ---------------------------------------------------------------------------
# Alpha Worker
# ---------------------------------------------------------------------------

class AlphaWorker(QThread):
    """Processes alpha on one or many files in a background thread."""

    progress = pyqtSignal(int, int, str)          # current, total, current_file
    file_done = pyqtSignal(str, bool, str)         # path, success, message
    finished = pyqtSignal(int, int)                # success_count, error_count
    # Emitted when backup is enabled: list of (original_path, backup_path) pairs
    backup_manifest = pyqtSignal(list)
    output_manifest = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(
        self,
        files: list[str],
        preset: Optional[AlphaPreset] = None,
        manual_params: Optional[dict] = None,
        output_dir: Optional[str] = None,
        input_root: Optional[str] = None,
        overwrite: bool = False,
        suffix: str = "",
        backup_dir: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._files = list(files)
        self._preset = preset
        self._manual = manual_params        # dict with keys: threshold, invert, clamp_min, clamp_max, binary_cut
        self._output_dir = output_dir
        self._input_root = input_root
        self._overwrite = overwrite
        self._suffix = suffix
        self._backup_dir = backup_dir
        self._backup_session_dir: Optional[str] = None
        self._abort = False

    def stop(self):
        self._abort = True

    def _resolve_backup_path(self, src: str, idx: int) -> str:
        base_dir = self._backup_session_dir or self._backup_dir or ""
        relative = None
        if self._input_root:
            try:
                candidate = os.path.relpath(src, self._input_root)
                if candidate not in (".", "") and not candidate.startswith(".."):
                    relative = candidate
            except ValueError:
                relative = None
        if not relative:
            relative = f"{idx}_{Path(src).name}"
        backup_path = Path(base_dir, relative)
        if backup_path.exists():
            backup_path = backup_path.with_name(f"{backup_path.stem}_{idx}{backup_path.suffix}")
        return str(backup_path)

    def run(self):
        total = len(self._files)
        success = 0
        errors = 0
        outputs: dict[str, str] = {}
        destinations: set[str] = set()
        sources = {os.path.normcase(os.path.realpath(src)) for src in self._files}
        large_batch = total >= _LARGE_BATCH_THRESHOLD
        last_progress_time = 0.0
        # Track (original_path, backup_path) pairs for undo support
        backup_pairs: list[tuple[str, str]] = []
        if self._backup_dir:
            session_stamp = f"session_{time.time_ns()}_{os.getpid()}"
            self._backup_session_dir = os.path.join(self._backup_dir, session_stamp)
        for idx, src in enumerate(self._files):
            if self._abort:
                break
            # Throttle progress signal in large-batch mode, but always emit
            # for the last file so the UI reaches 100% progress.
            now = time.monotonic()
            if not large_batch or idx == total - 1 or (now - last_progress_time) >= _PROGRESS_MIN_INTERVAL:
                try:
                    self.progress.emit(idx, total, src)
                except RuntimeError:
                    return  # receiver destroyed; abort processing
                last_progress_time = now
            # Create backup before overwriting if backup_dir is set and this
            # file will be overwritten in-place (overwrite mode, no output_dir,
            # no suffix that would create a new name).
            if (self._backup_dir and self._overwrite
                    and not self._output_dir and not self._suffix
                    and Path(src).suffix.lower() != ".svgz"
                    and os.path.normcase(os.path.realpath(src)) not in destinations):
                try:
                    bk_path = self._resolve_backup_path(src, idx)
                    os.makedirs(os.path.dirname(bk_path) or self._backup_session_dir or self._backup_dir, exist_ok=True)
                    shutil.copy2(src, bk_path)
                    backup_pairs.append((src, bk_path))
                except Exception as exc:
                    errors += 1
                    msg = f"Backup failed — {exc}"
                    logger.error("Alpha worker backup failure on %s: %s", src, msg)
                    try:
                        self.file_done.emit(src, False, msg)
                    except RuntimeError:
                        return
                    continue
            try:
                save_ext = self._effective_output_ext(src)
                dest = self._resolve_output(src, save_ext)
                dest_key = os.path.normcase(os.path.realpath(dest))
                dest_name = os.path.normcase(os.path.abspath(dest))
                src_key = os.path.normcase(os.path.realpath(src))
                compressed_svg = _is_compressed_svg(src)
                if compressed_svg and dest_key == src_key:
                    raise ValueError(f"SVGZ source cannot be overwritten: {dest}")
                if (dest_name in destinations or dest_key in destinations
                        or (dest_key in sources and dest_key != src_key)):
                    raise ValueError(f"Destination collision: {dest}")
                destinations.update((dest_name, dest_key))
                img = load_image(src)
                try:
                    if self._preset is not None:
                        _tmp = apply_alpha_preset(img, self._preset)
                        img.close()
                        img = _tmp
                    elif self._manual is not None:
                        _tmp = apply_manual_alpha(
                            img,
                            threshold=self._manual.get("threshold", 0),
                            invert=self._manual.get("invert", False),
                            clamp_min=self._manual.get("clamp_min", 0),
                            clamp_max=self._manual.get("clamp_max", 255),
                            binary_cut=self._manual.get("binary_cut", False),
                        )
                        img.close()
                        img = _tmp
                    _tmp = apply_alpha_postprocess(img, self._manual)
                    if _tmp is not img:
                        img.close()
                    img = _tmp
                    ext = Path(src).suffix.lower()
                    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
                    with staged_output_path(dest, preserve_existing_mode=True,
                                            overwrite=not compressed_svg) as staged:
                        save_image(img, staged, save_ext)
                    success += 1
                    outputs[src] = dest
                    # Warn when saving to a format that does not support alpha so
                    # the user knows their alpha changes were silently discarded.
                    warn = ""
                    if save_ext != ext:
                        if _is_compressed_svg(src):
                            warn = "SVGZ input is rasterized and saved as PNG; the source is preserved."
                        else:
                            warn = (
                                f"{ext[1:].upper()} does not preserve alpha — "
                                f"saved as {save_ext[1:].upper()} to keep transparency."
                            )
                    elif ext in (".jpg", ".jpeg", ".jfif", ".jpe", ".bmp"):
                        warn = (
                            f"{ext[1:].upper()} does not support an alpha channel — "
                            "alpha changes were discarded. Save as PNG to preserve alpha."
                        )
                    elif ext in _ALPHA_PROMOTE_FORMATS:
                        warn = (
                            f"{ext[1:].upper()} does not preserve alpha reliably — "
                            "save as PNG to preserve transparency."
                        )
                    # In large-batch mode suppress per-file success messages to keep
                    # the UI log from accumulating 50 000 lines, but always surface
                    # the alpha-loss warning so the user is not silently misled.
                    if not large_batch or warn:
                        try:
                            self.file_done.emit(src, True, warn)
                        except RuntimeError:
                            return  # receiver destroyed; abort
                finally:
                    img.close()
            except MemoryError as exc:
                errors += 1
                msg = f"Out of memory — {exc}"
                logger.error("Alpha worker MemoryError on %s: %s", src, msg)
                try:
                    self.file_done.emit(src, False, msg)
                except RuntimeError:
                    return
            except Exception:
                errors += 1
                msg = traceback.format_exc()
                logger.error("Alpha worker error on %s:\n%s", src, msg)
                try:
                    self.file_done.emit(src, False, msg)  # always emit errors
                except RuntimeError:
                    return
        # Emit backup manifest so the UI can offer an undo button.
        if backup_pairs:
            try:
                self.backup_manifest.emit(backup_pairs)
            except RuntimeError:
                pass
        try:
            self.output_manifest.emit(outputs)
            self.finished.emit(success, errors)
        except RuntimeError:
            pass  # receiver destroyed during shutdown; nothing to do

    def _effective_output_ext(self, src: str) -> str:
        ext = Path(src).suffix.lower()
        if _is_compressed_svg(src):
            return ".png"
        in_place_overwrite = self._overwrite and not self._output_dir and not self._suffix
        if ext in _ALPHA_PROMOTE_FORMATS and not in_place_overwrite:
            return ".png"
        return ext

    def _resolve_output(self, src: str, out_ext: Optional[str] = None) -> str:
        p = Path(src)
        ext = out_ext or p.suffix
        name = p.stem + (self._suffix or "") + ext
        # Always honour output_dir when the user has specified one, regardless
        # of whether overwrite mode is active (overwrite = no filename suffix,
        # not "write back to the source directory").
        if self._output_dir:
            # Mirror subdirectory structure relative to input_root so that
            # files from different subdirectories never overwrite each other.
            # E.g. root=C:/textures, src=C:/textures/chars/hero.png,
            #      output_dir=D:/out  →  D:/out/chars/hero.png
            if self._input_root:
                try:
                    rel = p.parent.relative_to(self._input_root)
                    dest_dir = Path(self._output_dir) / rel
                except ValueError:
                    # src is not under input_root (e.g. file added from a
                    # different drive); fall back to flat placement.
                    logger.debug(
                        "_resolve_output: %s is not relative to root %s; "
                        "placing flat in output_dir",
                        src, self._input_root,
                    )
                    dest_dir = Path(self._output_dir)
            else:
                dest_dir = Path(self._output_dir)
            return str(dest_dir / name)
        return str(p.parent / name)


# ---------------------------------------------------------------------------
# Converter Worker
# ---------------------------------------------------------------------------

class ConverterWorker(QThread):
    """Converts files between formats in a background thread."""

    progress = pyqtSignal(int, int, str)
    file_done = pyqtSignal(str, bool, str)
    finished = pyqtSignal(int, int)
    error = pyqtSignal(str)
    output_manifest = pyqtSignal(dict)

    def __init__(
        self,
        files: list[str],
        target_format: str,
        target_ext: str,
        output_dir: Optional[str] = None,
        input_root: Optional[str] = None,
        quality: int = 90,
        resize: Optional[tuple[int, int]] = None,
        keep_metadata: bool = False,
        dds_variant: str = "auto",
        suffix: str = "",
        source_aliases: Optional[dict[str, str]] = None,
        parent=None,
        dds_array_layer: Optional[int] = None,
        tim_palette_index: Optional[int] = None,
        recipe: Optional[dict] = None,
    ):
        super().__init__(parent)
        self._files = list(files)
        self._recipe = validate_recipe(recipe) if recipe else None
        self._target_format = (
            recipe_target_format(self._recipe, target_format)
            if self._recipe else target_format
        )
        self._target_ext = SUPPORTED_OUTPUT_FORMATS.get(self._target_format, target_ext)
        self._output_dir = output_dir
        self._input_root = input_root
        self._quality = quality
        self._resize = resize
        self._keep_metadata = keep_metadata
        self._dds_variant = dds_variant
        self._dds_array_layer = dds_array_layer
        self._tim_palette_index = tim_palette_index
        self._suffix = suffix
        self._source_aliases = dict(source_aliases or {})
        self._abort = False

    def stop(self):
        self._abort = True

    @staticmethod
    def _source_has_meaningful_alpha(
        path: str, dds_array_layer: Optional[int] = None,
        tim_palette_index: Optional[int] = None,
    ) -> bool:
        if tim_palette_index is not None and Path(path).suffix.lower() == ".tim":
            from .tim_handler import load_tim
            img = load_tim(path, palette_index=tim_palette_index)
        else:
            img = load_image(path, dds_array_layer=dds_array_layer)
        alpha_band = None
        try:
            if "A" not in img.getbands():
                return False
            alpha_band = img.getchannel("A")
            extrema = alpha_band.getextrema()
            if not extrema:
                return False
            return int(extrema[0]) < 255
        finally:
            if alpha_band is not None:
                alpha_band.close()
            img.close()

    def _resolve_effective_target(self, src: str) -> tuple[str, str, str]:
        if not output_format_discards_alpha(self._target_format):
            return self._target_format, self._target_ext, ""
        if self._recipe and recipe_may_add_alpha(self._recipe):
            fmt, ext = _CONVERTER_ALPHA_FALLBACK_FORMAT
            note = f"{self._target_format} cannot preserve recipe transparency — auto-saved as {fmt}."
            return fmt, ext, note
        try:
            has_alpha = self._source_has_meaningful_alpha(
                src, self._dds_array_layer, self._tim_palette_index
            )
        except MemoryError:
            raise
        except Exception as exc:
            logger.warning("Alpha fallback probe failed for %s: %s", src, exc)
            return self._target_format, self._target_ext, ""
        if not has_alpha:
            return self._target_format, self._target_ext, ""
        fmt, ext = _CONVERTER_ALPHA_FALLBACK_FORMAT
        note = f"{self._target_format} cannot preserve transparency — auto-saved as {fmt}."
        return fmt, ext, note

    @staticmethod
    def _recommend_worker_count(
        total_files: int,
        file_sizes: list[int],
        cpu_count: Optional[int] = None,
    ) -> int:
        base_workers = min(8, max(1, (cpu_count or os.cpu_count() or 1)))
        if not file_sizes:
            return max(1, min(total_files, base_workers))
        largest = max(file_sizes)
        total_bytes = sum(file_sizes)
        if largest >= _LARGE_FILE_BYTES:
            return 1
        if total_bytes >= _HEAVY_BATCH_BYTES and total_files > 1:
            return min(base_workers, 2)
        return max(1, min(total_files, base_workers))

    def run(self):
        total = len(self._files)
        success = 0
        errors = 0
        outputs: dict[str, str] = {}
        destinations: set[str] = set()
        destination_lock = threading.Lock()
        physical_sources = {os.path.normcase(os.path.realpath(src)) for src in self._files}
        logical_sources = {
            os.path.normcase(os.path.realpath(src))
            for src in self._source_aliases.values()
        }
        large_batch = total >= _LARGE_BATCH_THRESHOLD
        last_progress_time = 0.0

        # For large batches use a thread pool so multiple files are processed
        # concurrently (I/O-bound — benefits from parallelism even on the GIL).
        # Item 26: parallel conversion significantly reduces wall-clock time.
        # Number of parallel workers: CPU count, capped at 8 to avoid too many
        # simultaneous open files (each PIL operation holds file handles briefly).
        file_sizes: list[int] = []
        for src in self._files:
            try:
                file_sizes.append(max(0, os.path.getsize(src)))
            except OSError:
                file_sizes.append(0)
        n_workers = self._recommend_worker_count(total, file_sizes)

        def _convert_one(idx: int, src: str) -> tuple[int, str, bool, str]:
            """Convert one file and return (index, src, ok, dest_or_error)."""
            try:
                logical_src = self._source_aliases.get(src, src)
                actual_target_format, actual_target_ext, note = self._resolve_effective_target(src)
                page_note = (tiff_first_page_note(get_tiff_page_count(src))
                             if actual_target_format != "TIFF" else "")
                note = "\n".join(part for part in (note, page_note) if part)
                dest = build_output_path(
                    logical_src,
                    actual_target_ext,
                    output_dir=self._output_dir,
                    input_root=self._input_root,
                    suffix=self._suffix,
                )
                dest_key = os.path.normcase(os.path.realpath(dest))
                dest_name = os.path.normcase(os.path.abspath(dest))
                src_key = os.path.normcase(os.path.realpath(src))
                logical_key = os.path.normcase(os.path.realpath(logical_src))
                compressed_svg = _is_compressed_svg(src)
                with destination_lock:
                    if (compressed_svg
                            and dest_key in (src_key, logical_key)):
                        raise ValueError(f"SVGZ source cannot be overwritten: {dest}")
                    if dest_key in physical_sources and dest_key != src_key:
                        raise ValueError(f"Destination collision: {dest}")
                    if dest_name in destinations or dest_key in destinations or (
                            dest_key in logical_sources and dest_key not in (src_key, logical_key)):
                        raise ValueError(f"Destination collision: {dest}")
                    destinations.update((dest_name, dest_key))
                os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
                with staged_output_path(dest, preserve_existing_mode=True,
                                        overwrite=not compressed_svg) as staged:
                    extra = {"cancel_check": lambda: self._abort} if actual_target_format == "TIFF" else {}
                    if compressed_svg:
                        extra["_output_is_staged"] = True
                    convert_file(
                        src,
                        staged,
                        actual_target_format,
                        quality=self._quality,
                        resize=self._resize,
                        keep_metadata=self._keep_metadata,
                        dds_variant=self._dds_variant,
                        dds_array_layer=self._dds_array_layer,
                        tim_palette_index=self._tim_palette_index,
                        recipe=self._recipe,
                        **extra,
                    )
                    if actual_target_format == "TIFF" and self._abort:
                        raise InterruptedError("TIFF conversion cancelled.")
                return idx, src, True, f"{dest}\n{note}" if note else dest
            except MemoryError as exc:
                return idx, src, False, f"Out of memory — {exc}"
            except Exception:
                return idx, src, False, traceback.format_exc()

        gc.collect()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=n_workers)
        skip_wait_shutdown = False
        try:
            pending: "set[concurrent.futures.Future]" = set()
            future_indices: dict[concurrent.futures.Future, int] = {}
            next_idx = 0
            buffered: dict[int, tuple[int, str, bool, str]] = {}
            cancelled_indices: set[int] = set()
            emit_idx = 0

            while next_idx < total and next_idx - emit_idx < n_workers and not self._abort:
                fut = pool.submit(_convert_one, next_idx, self._files[next_idx])
                pending.add(fut)
                future_indices[fut] = next_idx
                next_idx += 1

            while pending:
                if self._abort:
                    cancelled = set()
                    for fut in pending:
                        if fut.cancel():
                            cancelled.add(fut)
                            cancelled_indices.add(future_indices.pop(fut))
                    # Cancelled futures need not be notified by the executor before
                    # wait() returns; exclude them and drain only in-flight work.
                    pending.difference_update(cancelled)
                if pending:
                    done, pending = concurrent.futures.wait(
                        pending,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                else:
                    done = set()
                for fut in done:
                    order_idx = future_indices.pop(fut)
                    if fut.cancelled():
                        cancelled_indices.add(order_idx)
                        continue
                    result = fut.result()
                    buffered[result[0]] = result
                while emit_idx in buffered or emit_idx in cancelled_indices:
                    if emit_idx in cancelled_indices:
                        cancelled_indices.remove(emit_idx)
                    else:
                        order_idx, src_path, ok, dest_or_err = buffered.pop(emit_idx)
                        now = time.monotonic()
                        if (not large_batch
                                or order_idx == total - 1
                                or (now - last_progress_time) >= _PROGRESS_MIN_INTERVAL):
                            try:
                                self.progress.emit(order_idx, total, src_path)
                            except RuntimeError:
                                skip_wait_shutdown = True
                            last_progress_time = now
                        if ok:
                            success += 1
                            outputs[src_path] = dest_or_err.splitlines()[0]
                            if not large_batch or "\n" in dest_or_err:
                                try:
                                    self.file_done.emit(src_path, True, dest_or_err)
                                except RuntimeError:
                                    skip_wait_shutdown = True
                        else:
                            errors += 1
                            logger.error("Converter worker error on %s:\n%s", src_path, dest_or_err)
                            try:
                                self.file_done.emit(src_path, False, dest_or_err)
                            except RuntimeError:
                                skip_wait_shutdown = True
                    emit_idx += 1
                    if emit_idx % _GC_CLEANUP_INTERVAL == 0 and (large_batch or n_workers <= 2):
                        gc.collect()
                # Include completed-but-not-emitted results in the admission window.
                # A slow early input must not buffer the rest of a large queue.
                while next_idx < total and next_idx - emit_idx < n_workers and not self._abort:
                    fut = pool.submit(_convert_one, next_idx, self._files[next_idx])
                    pending.add(fut)
                    future_indices[fut] = next_idx
                    next_idx += 1
        finally:
            pool.shutdown(wait=not skip_wait_shutdown, cancel_futures=(self._abort or skip_wait_shutdown))

        try:
            self.output_manifest.emit(outputs)
        except RuntimeError:
            pass  # receiver destroyed during shutdown; completion still follows
        try:
            self.finished.emit(success, errors)
        except RuntimeError:
            pass  # receiver destroyed during shutdown; nothing to do
