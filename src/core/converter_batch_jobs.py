"""Crash-safe persistence for resumable Converter batches."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Iterator

from .app_paths import user_data_directory
from .atomic_output import _durable_replace, _fsync_directory as _sync_output_directory


class BatchJobError(RuntimeError):
    """A persisted batch cannot safely be created, resumed, or reconciled."""


class BatchJobBusy(BatchJobError):
    """Another Converter batch currently owns the global execution lock."""


class BatchJournalUnavailable(BatchJobError):
    """Durable journaling is unsupported by this platform or storage location."""


def _digest_file(path: str | os.PathLike) -> str:
    source = Path(path)
    try:
        if not source.is_file():
            raise BatchJobError(f"Batch input is missing or is not a regular file: {source}")
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError as exc:
        raise BatchJobError(f"Cannot fingerprint batch input {source}: {exc}") from exc


def _digest_destination(path: str | os.PathLike | None) -> str | None:
    if path is None or not os.path.lexists(path):
        return None
    if os.path.islink(path):
        raise BatchJobError(f"Destination became a symbolic link: {path}")
    return _digest_file(path)


def _fsync_directory(path: Path) -> None:
    if os.name != "posix" and os.name != "nt":
        raise OSError(errno.ENOTSUP, "Durable directory synchronization is unavailable")
    _sync_output_directory(path)


def _mkdir_durable(path: Path) -> None:
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            if not directory.is_dir():
                raise
        if os.name == "posix":
            try:
                _fsync_directory(directory.parent)
            except OSError:
                pass


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _durable_replace(temporary, path)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _stable_path(path: str | os.PathLike) -> str:
    return os.path.abspath(os.path.expanduser(os.fspath(path)))


def _recipe_reference_paths(config: dict) -> set[str]:
    paths: set[str] = set()
    recipes = [config.get("recipe"), *(config.get("recipes_by_source") or {}).values()]
    for recipe in recipes:
        if not isinstance(recipe, dict):
            continue
        for step in recipe.get("steps", []):
            path = step.get("reference_path") if isinstance(step, dict) else None
            if path:
                paths.add(_stable_path(path))
    return paths


class ConverterBatchJournal:
    """Durable job records and conservative publication recovery.

    A single process-wide lock serializes persisted Converter jobs. A journal's
    publication intent is flushed before the atomic output rename; the output
    digest is then flushed into the journal. Windows uses write-through
    MoveFileEx for atomic journal/output replacements. Recovery accepts only
    the intended bytes or the exact pre-publication destination state.
    """

    VERSION = 2
    _thread_lock = threading.Lock()

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = Path(root) if root is not None else user_data_directory() / "converter_jobs"
        _mkdir_durable(self.root)
        if not self.root.is_dir():
            raise BatchJobError(f"Converter journal location is not a directory: {self.root}")
        self._record_lock = threading.RLock()

    def _path(self, job_id: str) -> Path:
        if not job_id or any(char not in "0123456789abcdef-" for char in job_id.lower()):
            raise BatchJobError("Invalid Converter batch job identifier.")
        return self.root / f"{job_id}.json"

    @staticmethod
    def _record_digest(record: dict) -> str:
        payload_record = dict(record)
        payload_record.pop("integrity_digest", None)
        payload = json.dumps(
            payload_record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @classmethod
    def _save_record(cls, path: Path, record: dict) -> None:
        record["integrity_digest"] = cls._record_digest(record)
        _atomic_json(path, record)

    @staticmethod
    def _load(path: Path) -> dict:
        if path.is_symlink():
            raise BatchJobError(f"Refusing a symbolic-link Converter journal: {path}")
        try:
            with path.open("r", encoding="utf-8") as stream:
                record = json.load(stream)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise BatchJobError(f"Cannot read Converter batch journal {path}: {exc}") from exc
        if not isinstance(record, dict) or record.get("version") != ConverterBatchJournal.VERSION:
            raise BatchJobError(f"Unsupported or malformed Converter batch journal: {path}")
        entries = record.get("entries")
        if (not isinstance(entries, list)
                or any(not isinstance(entry, dict) or not isinstance(entry.get("source"), str)
                       for entry in entries)
                or not isinstance(record.get("config"), dict)
                or not isinstance(record.get("fingerprints"), dict)
                or not isinstance(record.get("source_aliases"), dict)):
            raise BatchJobError(f"Malformed Converter batch journal: {path}")
        try:
            actual_digest = ConverterBatchJournal._record_digest(record)
        except (TypeError, ValueError) as exc:
            raise BatchJobError(f"Malformed Converter batch journal: {path}") from exc
        if record.get("integrity_digest") != actual_digest:
            raise BatchJobError(f"Converter batch journal integrity check failed: {path}")
        return record

    def create(self, config: dict, files: list[str], source_aliases: dict[str, str] | None = None) -> str:
        """Create a durable job and fingerprint every byte-dependent input."""
        import uuid

        try:
            _fsync_directory(self.root)
        except OSError as exc:
            raise BatchJournalUnavailable(
                f"Durable Converter batches are unavailable in this journal location: {exc}"
            ) from exc
        try:
            json.dumps(config, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise BatchJobError(f"Batch options are not persistable: {exc}") from exc
        aliases = dict(source_aliases or {})
        inputs = set(_stable_path(path) for path in files)
        inputs.update(
            _stable_path(path) for path in aliases.values() if os.path.isfile(path)
        )
        inputs.update(
            _stable_path(path)
            for path in (config.get("frame_sources") or {}).values()
        )
        inputs.update(_recipe_reference_paths(config))
        fingerprints = {path: _digest_file(path) for path in sorted(inputs)}
        entries = [
            {"source": os.path.abspath(path), "status": "pending", "destination": None}
            for path in files
        ]
        record = {
            "version": self.VERSION,
            "job_id": uuid.uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "state": "pending",
            "config": config,
            "source_aliases": aliases,
            "fingerprints": fingerprints,
            "entries": entries,
        }
        self._save_record(self._path(record["job_id"]), record)
        return record["job_id"]

    def get(self, job_id: str) -> dict:
        return self._load(self._path(job_id))

    def list_resumable(self) -> list[dict]:
        records = []
        for path in self.root.glob("*.json"):
            try:
                modified = path.stat().st_mtime
                record = self._load(path)
            except (OSError, BatchJobError):
                continue
            if record.get("state") != "complete":
                records.append((modified, record))
        records.sort(key=lambda item: item[0], reverse=True)
        return [record for _, record in records]

    @contextmanager
    def claim(self) -> Iterator[None]:
        """Acquire exclusive ownership for any persisted Converter execution."""
        lock_path = self.root / "active.lock"
        if not self._thread_lock.acquire(blocking=False):
            raise BatchJobBusy("Another persisted Converter batch is active.")
        stream = None
        os_lock_acquired = False
        try:
            stream = lock_path.open("a+b")
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                if stream.read(1) == b"":
                    stream.seek(0)
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise BatchJobBusy("Another persisted Converter batch is active.") from exc
            else:
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise BatchJobBusy("Another persisted Converter batch is active.") from exc
            os_lock_acquired = True
            yield
        finally:
            try:
                if stream is not None:
                    try:
                        if os_lock_acquired:
                            if os.name == "nt":
                                import msvcrt

                                stream.seek(0)
                                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                            else:
                                import fcntl

                                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                    stream.close()
            finally:
                self._thread_lock.release()

    def verify_inputs(self, job_id: str) -> dict:
        """Reject any changed/missing source, alias, or recipe reference input."""
        record = self.get(job_id)
        for path, expected in record["fingerprints"].items():
            actual = _digest_file(path)
            if actual != expected:
                raise BatchJobError(f"Batch input changed since the job was created: {path}")
        return record

    def verify_input_paths(self, job_id: str, paths: list[str]) -> None:
        record = self.get(job_id)
        for path in paths:
            stable = _stable_path(path)
            expected = record["fingerprints"].get(stable)
            actual = _digest_file(stable)
            if expected is None or actual != expected:
                raise BatchJobError(f"Batch input changed since the job was created: {stable}")

    def entry(self, job_id: str, index: int) -> dict:
        record = self.get(job_id)
        try:
            return record["entries"][index]
        except (IndexError, TypeError) as exc:
            raise BatchJobError("Invalid Converter batch item index.") from exc

    def _update_entry(self, job_id: str, index: int, **updates) -> dict:
        with self._record_lock:
            path = self._path(job_id)
            record = self._load(path)
            try:
                entry = record["entries"][index]
            except (IndexError, TypeError) as exc:
                raise BatchJobError("Invalid Converter batch item index.") from exc
            entry.update(updates)
            self._save_record(path, record)
            return entry

    def reserve_destination(self, job_id: str, index: int, destination: str) -> str:
        if os.path.islink(destination):
            raise BatchJobError(f"Refusing to reserve a symbolic-link destination: {destination}")
        destination = os.path.realpath(destination)
        entry = self.entry(job_id, index)
        if entry.get("destination"):
            if os.path.abspath(entry["destination"]) != os.path.abspath(destination):
                raise BatchJobError("A resumed batch cannot change its reserved destination.")
            return entry["destination"]
        if os.path.islink(destination):
            raise BatchJobError(f"Refusing to reserve a symbolic-link destination: {destination}")
        prior = _digest_destination(destination)
        if prior is None and os.path.lexists(destination):
            raise BatchJobError(f"Destination is not a regular file: {destination}")
        self._update_entry(
            job_id, index, destination=os.path.abspath(destination),
            reserved_output_digest=prior,
        )
        return os.path.abspath(destination)

    def reconcile(self, job_id: str, index: int) -> str:
        """Return pending/completed; ambiguity is a hard error, never a retry."""
        record = self.get(job_id)
        entry = record["entries"][index]
        state = entry.get("status")
        destination = entry.get("destination")
        if state == "completed":
            actual = _digest_destination(destination)
            if actual != entry.get("output_digest"):
                raise BatchJobError(
                    f"Completed output was changed or removed; refusing to overwrite it: {destination}"
                )
            return "completed"
        if state == "skipped":
            actual = _digest_destination(destination)
            if actual != entry.get("output_digest"):
                raise BatchJobError(
                    f"Skipped destination changed or disappeared; refusing to reinterpret it: {destination}"
                )
            return "completed"
        if state == "publishing":
            actual = _digest_destination(destination)
            if actual == entry.get("pending_output_digest"):
                self._cleanup_staged(entry)
                self._update_entry(
                    job_id, index, status="completed",
                    output_digest=actual, pending_output_digest=None,
                    previous_output_digest=None,
                )
                return "completed"
            if actual == entry.get("previous_output_digest"):
                self._cleanup_staged(entry)
                self._update_entry(
                    job_id, index, status="pending",
                    pending_output_digest=None, previous_output_digest=None,
                )
                return "pending"
            if actual is None and entry.get("previous_output_digest") is None:
                self._cleanup_staged(entry)
                self._update_entry(
                    job_id, index, status="pending",
                    pending_output_digest=None, previous_output_digest=None,
                )
                return "pending"
            raise BatchJobError(
                f"Publication state is ambiguous; refusing to overwrite destination: {destination}"
            )
        if state == "pending" and destination:
            actual = _digest_destination(destination)
            if actual != entry.get("reserved_output_digest"):
                raise BatchJobError(
                    f"Reserved destination changed since the batch checkpoint; refusing to overwrite it: {destination}"
                )
        return "pending"

    @staticmethod
    def _cleanup_staged(entry: dict) -> None:
        staged_value = entry.get("staged_path")
        destination = entry.get("destination")
        if not staged_value or not destination:
            return
        staged = Path(staged_value)
        if (staged.parent != Path(destination).parent
                or not staged.name.startswith(".alpha_fixer_save_")
                or staged.is_symlink()):
            return
        try:
            if _digest_file(staged) != entry.get("pending_output_digest"):
                return
            staged.unlink()
            _fsync_directory(staged.parent)
        except (OSError, BatchJobError):
            return

    def begin_publication(self, job_id: str, index: int, staged_path: str, digest: str) -> None:
        entry = self.entry(job_id, index)
        destination = entry.get("destination")
        if not destination:
            raise BatchJobError("Cannot publish an unreserved Converter destination.")
        if os.path.islink(destination):
            raise BatchJobError(f"Refusing to publish through a symbolic-link destination: {destination}")
        old_digest = _digest_destination(destination)
        if old_digest is None and os.path.lexists(destination):
            raise BatchJobError(f"Destination is not a regular file: {destination}")
        if old_digest != entry.get("reserved_output_digest"):
            raise BatchJobError(
                f"Destination changed before publication; refusing to overwrite it: {destination}"
            )
        self._update_entry(
            job_id, index, status="publishing", staged_path=os.path.abspath(staged_path),
            pending_output_digest=digest, previous_output_digest=old_digest,
        )

    def complete_publication(self, job_id: str, index: int, destination: str) -> None:
        entry = self.entry(job_id, index)
        digest = _digest_destination(destination)
        if digest is None:
            raise BatchJobError(f"Published destination is missing: {destination}")
        if digest != entry.get("pending_output_digest"):
            raise BatchJobError(
                f"Published output changed before its checkpoint; refusing to accept it: {destination}"
            )
        self._update_entry(
            job_id, index, status="completed", output_digest=digest,
            pending_output_digest=None, previous_output_digest=None, staged_path=None,
        )

    def record_skipped(self, job_id: str, index: int, destination: str) -> None:
        entry = self.entry(job_id, index)
        digest = _digest_destination(destination)
        if digest is None or digest != entry.get("reserved_output_digest"):
            raise BatchJobError(
                f"Skipped destination changed since reservation: {destination}"
            )
        self._update_entry(
            job_id, index, destination=os.path.abspath(destination),
            status="skipped", output_digest=digest,
        )

    def record_unchanged(self, job_id: str, index: int, destination: str) -> None:
        entry = self.entry(job_id, index)
        digest = _digest_destination(destination)
        if digest is None or digest != entry.get("reserved_output_digest"):
            raise BatchJobError(
                f"Unchanged destination moved since reservation; refusing to accept it: {destination}"
            )
        self._update_entry(
            job_id, index, status="completed", output_digest=digest,
            pending_output_digest=None, previous_output_digest=None, staged_path=None,
        )

    def mark_running(self, job_id: str) -> None:
        path = self._path(job_id)
        record = self._load(path)
        record["state"] = "running"
        self._save_record(path, record)

    def mark_item_pending(self, job_id: str, index: int, error: str = "") -> None:
        entry = self.entry(job_id, index)
        if entry.get("status") not in {"publishing", "completed", "skipped"}:
            self._update_entry(job_id, index, status="pending", error=error[:2000])

    def finish(self, job_id: str, success: bool) -> None:
        path = self._path(job_id)
        record = self._load(path)
        record["state"] = "complete" if success and all(
            item.get("status") in {"completed", "skipped"} for item in record["entries"]
        ) else "interrupted"
        self._save_record(path, record)
