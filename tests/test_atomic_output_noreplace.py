import ctypes
import errno
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import atomic_output


def _no_hard_links(*args, **kwargs):
    raise OSError(errno.EOPNOTSUPP, "Hard links unsupported")


def _assert_clean(directory):
    assert not list(directory.glob(".alpha_fixer_save_*"))


@pytest.fixture
def rename_fallback(monkeypatch, tmp_path):
    if atomic_output.sys.platform not in ("linux", "darwin", "win32"):
        pytest.skip("No supported exclusive rename on this platform")
    probe = tmp_path / "rename-probe"
    result = tmp_path / "rename-result"
    probe.write_bytes(b"probe")
    try:
        atomic_output._rename_noreplace(probe, result)
    except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            raise
        pytest.skip("Filesystem does not support exclusive rename")
    finally:
        probe.unlink(missing_ok=True)
        result.unlink(missing_ok=True)
    monkeypatch.setattr(atomic_output.os, "link", _no_hard_links)


def test_fallback_publishes_complete_file(tmp_path, rename_fallback):
    destination = tmp_path / "output.png"
    payload = b"complete image" * 10000
    with atomic_output.staged_output_path(destination, overwrite=False) as staged:
        Path(staged).write_bytes(payload)
        assert not destination.exists()
    assert destination.read_bytes() == payload
    _assert_clean(tmp_path)


@pytest.mark.parametrize("kind", ["file", "symlink", "dangling-symlink"])
def test_fallback_refuses_existing_destination(tmp_path, rename_fallback, kind):
    destination = tmp_path / "output.png"
    target = tmp_path / "target"
    target.write_bytes(b"original")
    if kind == "file":
        destination.write_bytes(b"existing")
    else:
        try:
            destination.symlink_to(target if kind == "symlink" else tmp_path / "missing")
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation unavailable")
    with pytest.raises(FileExistsError):
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    assert target.read_bytes() == b"original"
    if kind == "file":
        assert destination.read_bytes() == b"existing"
    else:
        assert destination.is_symlink()
    _assert_clean(tmp_path)


def test_fallback_refuses_destination_created_at_publication(tmp_path, rename_fallback, monkeypatch):
    destination = tmp_path / "output.png"
    rename = atomic_output._rename_noreplace

    def race(staged, output):
        destination.write_bytes(b"racing writer")
        rename(staged, output)

    monkeypatch.setattr(atomic_output, "_rename_noreplace", race)
    with pytest.raises(FileExistsError):
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    assert destination.read_bytes() == b"racing writer"
    _assert_clean(tmp_path)


def test_two_fallback_writers_publish_only_one_complete_file(tmp_path, rename_fallback, monkeypatch):
    destination = tmp_path / "output.png"
    rename = atomic_output._rename_noreplace
    barrier = Barrier(2, timeout=10)

    def simultaneous(staged, output):
        barrier.wait()
        rename(staged, output)

    monkeypatch.setattr(atomic_output, "_rename_noreplace", simultaneous)
    payloads = [b"a" * 100000, b"b" * 100000]

    def write(payload):
        try:
            with atomic_output.staged_output_path(destination, overwrite=False) as staged:
                Path(staged).write_bytes(payload)
        except FileExistsError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(write, payloads))
    assert sorted(outcomes) == [False, True]
    assert destination.read_bytes() == payloads[outcomes.index(True)]
    _assert_clean(tmp_path)


@pytest.mark.parametrize(
    "failure", [errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL])
def test_fallback_failure_cleans_staging_and_does_not_publish(
        tmp_path, monkeypatch, failure):
    monkeypatch.setattr(atomic_output.os, "link", _no_hard_links)
    original = OSError(failure, "rename failed")

    def fail(*args):
        raise original

    monkeypatch.setattr(atomic_output, "_rename_noreplace", fail)
    monkeypatch.setattr(atomic_output.os, "replace",
                        lambda *args: pytest.fail("unexpected overwrite"))
    destination = tmp_path / "output.png"
    with pytest.raises(OSError) as exc:
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    assert exc.value.errno == failure
    assert exc.value.filename == str(destination)
    assert exc.value.__cause__ is original
    assert "no-replace" in str(exc.value)
    assert "another output filesystem" in str(exc.value)
    assert "overwrit" not in str(exc.value)
    assert ".alpha_fixer_save_" not in str(exc.value)
    assert not destination.exists()
    _assert_clean(tmp_path)


@pytest.mark.parametrize("failure", [errno.EEXIST, errno.EACCES, errno.EPERM, errno.EIO])
def test_fallback_ordinary_errors_are_unchanged(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(atomic_output.os, "link", _no_hard_links)
    original = OSError(failure, "rename failed")

    def fail(*args):
        raise original

    monkeypatch.setattr(atomic_output, "_rename_noreplace", fail)
    destination = tmp_path / "output.png"
    with pytest.raises(OSError) as exc:
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    assert exc.value is original
    assert not destination.exists()
    _assert_clean(tmp_path)


@pytest.mark.parametrize(("winerror", "unsupported"), [(1, True), (50, True), (5, False), (87, False)])
def test_fallback_windows_errors(tmp_path, monkeypatch, winerror, unsupported):
    monkeypatch.setattr(atomic_output.os, "link", _no_hard_links)
    original = OSError(errno.EINVAL, "windows rename failed")
    original.winerror = winerror

    def fail(*args):
        raise original

    monkeypatch.setattr(atomic_output, "_rename_noreplace", fail)
    destination = tmp_path / "output.png"
    with pytest.raises(OSError) as exc:
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    if unsupported:
        assert exc.value.__cause__ is original
        assert "another output filesystem" in str(exc.value)
    else:
        assert exc.value is original
    assert not destination.exists()
    _assert_clean(tmp_path)


def test_unsupported_platform_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(atomic_output.os, "link", _no_hard_links)
    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform="unsupported"))
    destination = tmp_path / "output.png"
    with pytest.raises(OSError) as exc:
        with atomic_output.staged_output_path(destination, overwrite=False) as staged:
            Path(staged).write_bytes(b"new")
    assert exc.value.errno == errno.ENOTSUP
    assert "another output filesystem" in str(exc.value)
    assert not destination.exists()
    _assert_clean(tmp_path)


@pytest.mark.parametrize("replace", [True, False])
def test_windows_durable_replace_requests_write_through(monkeypatch, tmp_path, replace):
    source = tmp_path / "source.tmp"
    destination = tmp_path / "destination.png"
    source.write_bytes(b"complete output")
    move_file = Mock(return_value=1)
    kernel = Mock(MoveFileExW=move_file)
    monkeypatch.setattr(atomic_output.sys, "platform", "win32")
    monkeypatch.setattr(
        atomic_output.ctypes, "WinDLL", Mock(return_value=kernel), raising=False,
    )

    atomic_output._durable_replace(source, destination, replace=replace)

    move_file.assert_called_once_with(
        str(source), str(destination),
        atomic_output._MOVEFILE_WRITE_THROUGH
        | (atomic_output._MOVEFILE_REPLACE_EXISTING if replace else 0),
    )


def test_durable_stage_is_opened_read_write_before_fsync(monkeypatch, tmp_path):
    opened_modes = []
    original_open = Path.open

    def record_stage_open(path, mode="r", *args, **kwargs):
        if path.name.startswith(".alpha_fixer_save_") and mode == "r+b":
            opened_modes.append(mode)
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", record_stage_open)
    destination = tmp_path / "durable.png"
    with atomic_output.staged_output_path(destination, durable=True) as staged:
        Path(staged).write_bytes(b"complete output")

    assert opened_modes == ["r+b"]
    assert destination.read_bytes() == b"complete output"


@pytest.mark.parametrize("failure", [errno.EEXIST, errno.EACCES, errno.EIO])
def test_other_link_failures_are_not_masked(tmp_path, monkeypatch, failure):
    original = OSError(failure, "link failed")

    def fail(*args):
        raise original

    monkeypatch.setattr(atomic_output.os, "link", fail)
    monkeypatch.setattr(atomic_output, "_rename_noreplace",
                        lambda *args: pytest.fail("unexpected rename"))
    with pytest.raises(OSError) as exc:
        with atomic_output.staged_output_path(tmp_path / "output", overwrite=False):
            pass
    assert exc.value is original
    _assert_clean(tmp_path)


@pytest.mark.parametrize("error", [errno.EPERM, errno.ENOSYS, errno.EINVAL, errno.EMLINK])
def test_link_limitations_try_exclusive_rename(tmp_path, monkeypatch, error):
    def fail(*args):
        raise OSError(error, "link unavailable")

    calls = []
    monkeypatch.setattr(atomic_output.os, "link", fail)
    monkeypatch.setattr(atomic_output, "_rename_noreplace",
                        lambda *args: calls.append(args))
    atomic_output._publish_noreplace(tmp_path / "stage", tmp_path / "output")
    assert calls == [(tmp_path / "stage", tmp_path / "output")]


@pytest.mark.parametrize(
    ("platform", "symbol", "expected"),
    [("linux", "renameat2", (-100, b"source", -100, b"destination", 1)),
     ("darwin", "renamex_np", (b"source", b"destination", 4))],
)
def test_native_rename_uses_exclusive_flag(monkeypatch, platform, symbol, expected):
    calls = []

    class Rename:
        def __call__(self, *args):
            calls.append(args)
            return 0

    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(atomic_output.ctypes, "CDLL",
                        lambda *args, **kwargs: SimpleNamespace(**{symbol: Rename()}))
    atomic_output._rename_noreplace("source", "destination")
    assert calls == [expected]


def test_native_rename_propagates_collision(monkeypatch):
    class Rename:
        def __call__(self, *args):
            ctypes.set_errno(errno.EEXIST)
            return -1

    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(atomic_output.ctypes, "CDLL",
                        lambda *args, **kwargs: SimpleNamespace(renameat2=Rename()))
    with pytest.raises(FileExistsError):
        atomic_output._rename_noreplace("source", "destination")


def test_missing_native_symbol_fails_closed(monkeypatch):
    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(atomic_output.ctypes, "CDLL",
                        lambda *args, **kwargs: SimpleNamespace())
    with pytest.raises(OSError) as exc:
        atomic_output._rename_noreplace("source", "destination")
    assert exc.value.errno == errno.ENOTSUP


def test_windows_uses_python_no_replace_rename(monkeypatch):
    calls = []
    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(atomic_output.os, "rename", lambda *args: calls.append(args))
    atomic_output._rename_noreplace("source", "destination")
    assert calls == [("source", "destination")]


def test_windows_collision_is_not_ignored(monkeypatch):
    def collision(*args):
        raise FileExistsError(errno.EEXIST, "destination exists")

    monkeypatch.setattr(atomic_output, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(atomic_output.os, "rename", collision)
    with pytest.raises(FileExistsError):
        atomic_output._rename_noreplace("source", "destination")
