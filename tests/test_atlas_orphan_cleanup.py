"""Conservative cleanup of atlas storage, including real process lifetimes."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

from PIL import Image
import pytest

from src.core import atlas_document as storage
from src.core import app_paths


@pytest.fixture
def temp_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


CHILD = """
import os, sys, tempfile
from PIL import Image
from src.core.atlas_document import TileDocument
tempfile.tempdir = sys.argv[1]
doc = TileDocument((8, 8))
image = Image.new("RGBA", (8, 8), "red")
patch = doc.paste(image, (0, 0), capture_patch=True)
print(doc.path, flush=True)
print(patch.path, flush=True)
if sys.argv[2] == "crash":
    os._exit(23)
sys.stdin.readline()
patch.close()
doc.close()
image.close()
"""


def crashed_storage(directory):
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(directory), "crash"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 23, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert len(paths) == 2 and all(path.exists() for path in paths)
    return paths


def expected_count(count):
    return 0 if os.name == "nt" else count


def test_live_documents_patches_and_snapshots_are_never_cleaned(temp_storage):
    with storage.TileDocument((8, 8)) as doc, \
            Image.new("RGBA", (8, 8), "red") as image, \
            doc.paste(image, (0, 0), capture_patch=True) as patch, \
            doc.snapshot() as snapshot:
        paths = [Path(item.path) for item in (doc, patch, snapshot)]
        assert all(path.parent == temp_storage for path in paths)
        assert all(storage._TEMP_NAME.fullmatch(path.name) for path in paths)
        assert storage.cleanup_orphaned_temp_storage() == 0
        assert all(path.exists() for path in paths)
        assert doc.getpixel((0, 0)) == (255, 0, 0, 255)
        patch.undo(doc)
        assert doc.getpixel((0, 0)) == (0, 0, 0, 0)
    assert not list(temp_storage.iterdir())


def test_live_other_process_and_normal_close(temp_storage):
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(temp_storage), "live"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    try:
        paths = [Path(child.stdout.readline().strip()) for _ in range(2)]
        assert all(path.is_file() for path in paths)
        assert child.poll() is None
        assert storage.cleanup_orphaned_temp_storage() == 0
        assert all(path.exists() for path in paths)
        _, error = child.communicate("close\n", timeout=30)
        assert child.returncode == 0, error
        assert not list(temp_storage.iterdir())
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=30)


def test_crashed_process_reclaimed_without_pid_checks(temp_storage, monkeypatch):
    paths = crashed_storage(temp_storage)
    monkeypatch.setattr(os, "kill", lambda *args: pytest.fail("must not probe PIDs"))
    assert storage.cleanup_orphaned_temp_storage() == expected_count(2)
    assert all(path.exists() == (os.name == "nt") for path in paths)
    assert storage.cleanup_orphaned_temp_storage() == 0


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX fork")
def test_forked_child_close_does_not_unlink_parent_storage(temp_storage):
    with storage.TileDocument((8, 8)) as doc:
        pid = os.fork()
        if pid == 0:
            try:
                doc.close()
                os._exit(0)
            except BaseException:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        assert Path(doc.path).exists()
        assert storage.cleanup_orphaned_temp_storage() == 0
        assert doc.getpixel((0, 0)) == (0, 0, 0, 0)
    assert not list(temp_storage.iterdir())


def test_concurrent_cleaner_processes_claim_each_orphan_once(temp_storage):
    paths = crashed_storage(temp_storage)
    code = (
        "import sys,tempfile;"
        "from src.core.atlas_document import cleanup_orphaned_temp_storage;"
        "tempfile.tempdir=sys.argv[1];print(cleanup_orphaned_temp_storage())"
    )
    children = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(temp_storage)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(4)
    ]
    try:
        counts = []
        for child in children:
            output, error = child.communicate(timeout=30)
            assert child.returncode == 0, error
            counts.append(int(output.strip()))
        assert sum(counts) == expected_count(2)
        assert all(path.exists() == (os.name == "nt") for path in paths)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=30)


def test_concurrent_local_creation_and_cleanup(temp_storage):
    def work(_):
        for _ in range(10):
            with storage.TileDocument((2, 2)) as doc:
                assert storage.cleanup_orphaned_temp_storage() == 0
                assert Path(doc.path).is_file()
                assert doc.getpixel((0, 0)) == (0, 0, 0, 0)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, range(4)))
    assert not list(temp_storage.iterdir())


def test_unmarked_legacy_and_unrelated_files_are_untouched(temp_storage):
    plain = temp_storage / "atlas-abcdefgh.sqlite"
    plain.write_bytes(b"not a database")
    legacy = temp_storage / "atlas-12345678.sqlite"
    with sqlite3.connect(legacy) as db:
        db.execute("CREATE TABLE tiles (data BLOB)")
    unrelated = temp_storage / "project.sqlite"
    unrelated.write_bytes(b"important")
    before = {path: path.read_bytes() for path in temp_storage.iterdir()}
    assert storage.cleanup_orphaned_temp_storage() == 0
    assert before == {path: path.read_bytes() for path in temp_storage.iterdir()}


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_sidecar_means_uncertain_orphan_is_left_alone(temp_storage, suffix):
    paths = crashed_storage(temp_storage)
    sidecar = Path(str(paths[0]) + suffix)
    sidecar.write_bytes(b"do not delete arbitrary adjacent files")
    assert storage.cleanup_orphaned_temp_storage() == expected_count(1)
    assert paths[0].exists()
    assert sidecar.read_bytes() == b"do not delete arbitrary adjacent files"


def test_symlink_database_and_sidecar_never_followed(temp_storage):
    paths = crashed_storage(temp_storage)
    target = temp_storage / "important.sqlite"
    paths[0].rename(target)
    try:
        paths[0].symlink_to(target)
        Path(str(paths[1]) + "-journal").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    before = target.read_bytes()
    assert storage.cleanup_orphaned_temp_storage() == 0
    assert paths[0].is_symlink() and paths[1].exists()
    assert target.read_bytes() == before


def test_hardlinked_database_is_not_removed(temp_storage):
    paths = crashed_storage(temp_storage)
    target = temp_storage / "important.sqlite"
    try:
        os.link(paths[0], target)
    except OSError:
        pytest.skip("hard links unavailable")
    assert storage.cleanup_orphaned_temp_storage() == expected_count(1)
    assert paths[0].exists() and target.exists()


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="requires file UID")
def test_foreign_owned_candidates_are_skipped(temp_storage, monkeypatch):
    paths = crashed_storage(temp_storage)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    assert storage.cleanup_orphaned_temp_storage() == 0
    assert all(path.exists() for path in paths)


def test_lock_failure_leaves_orphans_and_does_not_break_close(temp_storage, monkeypatch):
    paths = crashed_storage(temp_storage)
    monkeypatch.setattr(storage, "_try_storage_lock", lambda fd: False)
    assert storage.cleanup_orphaned_temp_storage() == 0
    assert all(path.exists() for path in paths)
    with storage.TileDocument((2, 2)) as doc:
        assert doc._db.execute("PRAGMA application_id").fetchone()[0] == 0
        path = Path(doc.path)
        with doc.copy() as copy:
            assert copy._db.execute("PRAGMA application_id").fetchone()[0] == 0
    assert not path.exists()


def test_copy_does_not_publish_marker_when_destination_lock_fails(temp_storage, monkeypatch):
    with storage.TileDocument((2, 2)) as doc:
        if doc._db.execute("PRAGMA application_id").fetchone()[0] == 0:
            pytest.skip("advisory locks unavailable")
        monkeypatch.setattr(storage, "_try_storage_lock", lambda fd: False)
        with pytest.raises(OSError, match="without a lifetime lock"):
            doc.copy()
        assert list(temp_storage.iterdir()) == [Path(doc.path)]
        assert doc.getpixel((0, 0)) == (0, 0, 0, 0)
    assert not list(temp_storage.iterdir())


def test_scan_failure_is_best_effort(temp_storage, monkeypatch):
    def denied(_):
        raise PermissionError("denied")
    monkeypatch.setattr(os, "listdir", denied)
    assert storage.cleanup_orphaned_temp_storage() == 0


def test_unlink_failure_releases_cleanup_lock(temp_storage, monkeypatch):
    paths = crashed_storage(temp_storage)
    unlink = os.unlink
    with monkeypatch.context() as patch:
        def denied(*args, **kwargs):
            raise PermissionError("denied")
        patch.setattr(os, "unlink", denied)
        assert storage.cleanup_orphaned_temp_storage() == 0
        assert all(path.exists() for path in paths)
    assert os.unlink is unlink
    assert storage.cleanup_orphaned_temp_storage() == expected_count(2)


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_normal_close_removes_sqlite_owned_sidecars(temp_storage, journal_mode):
    with storage.TileDocument((8, 8)) as doc:
        doc._db.execute(f"PRAGMA journal_mode={journal_mode}")
        with Image.new("RGBA", (8, 8), "blue") as image:
            doc.paste(image, (0, 0))
        assert storage.cleanup_orphaned_temp_storage() == 0
    assert not list(temp_storage.iterdir())


def test_replaced_candidate_is_not_deleted(temp_storage, monkeypatch):
    paths = crashed_storage(temp_storage)
    original_lock = storage._try_storage_lock
    replaced = False

    def replace_after_lock(fd):
        nonlocal replaced
        acquired = original_lock(fd)
        if acquired and not replaced:
            # Resolve the matching descriptor portably, without /proc.
            info = os.fstat(fd)
            path = next(path for path in paths
                        if storage._same_file(path.stat(), info))
            path.rename(temp_storage / "saved.sqlite")
            path.write_bytes(b"replacement must survive")
            replaced = True
        return acquired

    monkeypatch.setattr(storage, "_try_storage_lock", replace_after_lock)
    assert storage.cleanup_orphaned_temp_storage() == expected_count(1)
    assert replaced
    assert any(path.exists() and path.read_bytes() == b"replacement must survive"
               for path in paths)
    assert (temp_storage / "saved.sqlite").exists()


def test_close_does_not_delete_replaced_path_or_unrelated_sidecars(temp_storage):
    doc = storage.TileDocument((2, 2))
    path = Path(doc.path)
    saved = temp_storage / "saved.sqlite"
    sidecar = Path(doc.path + "-journal")
    try:
        path.rename(saved)
    except OSError:
        doc.close()
        pytest.skip("platform cannot rename an open database")
    path.write_bytes(b"important replacement")
    sidecar.write_bytes(b"unrelated adjacent file")
    doc.close()
    doc.close()
    assert path.read_bytes() == b"important replacement"
    assert sidecar.read_bytes() == b"unrelated adjacent file"
    assert saved.exists()


def test_database_connect_failure_cleans_original_file(temp_storage, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("connect failed")
    monkeypatch.setattr(storage.sqlite3, "connect", fail)
    with pytest.raises(sqlite3.OperationalError, match="connect failed"):
        storage.TileDocument((2, 2))
    assert not list(temp_storage.iterdir())
    assert not storage._leases


def test_startup_cleanup_preserves_live_and_uncertain_storage(temp_storage):
    orphan, guarded = crashed_storage(temp_storage)
    sidecar = Path(str(guarded) + "-wal")
    sidecar.write_bytes(b"unrelated sidecar")
    malformed = temp_storage / "atlas-abcdefgh.sqlite"
    malformed.write_bytes(b"not an atlas database")
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(temp_storage), "live"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    try:
        live = [Path(child.stdout.readline().strip()) for _ in range(2)]
        assert all(path.is_file() for path in live)
        with storage.TileDocument((2, 2)) as local:
            worker = app_paths.start_atlas_orphan_cleanup()
            assert worker is not None
            worker.join(timeout=30)
            assert not worker.is_alive()
            assert orphan.exists() == (os.name == "nt")
            assert guarded.exists() and sidecar.read_bytes() == b"unrelated sidecar"
            assert malformed.read_bytes() == b"not an atlas database"
            assert all(path.exists() for path in live)
            assert Path(local.path).exists()
            assert local.getpixel((0, 0)) == (0, 0, 0, 0)
    finally:
        if child.poll() is None:
            child.communicate("close\n", timeout=30)
    assert child.returncode == 0


def test_startup_cleanup_is_nonblocking_and_logs_failure(monkeypatch, caplog):
    entered, release = threading.Event(), threading.Event()

    def fail():
        entered.set()
        assert release.wait(timeout=30)
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(storage, "cleanup_orphaned_temp_storage", fail)
    worker = app_paths.start_atlas_orphan_cleanup()
    assert worker is not None
    try:
        assert entered.wait(timeout=30)
        assert worker.daemon and worker.is_alive()
    finally:
        release.set()
        worker.join(timeout=30)
    assert not worker.is_alive()
    assert "Atlas temporary storage cleanup failed" in caplog.text


def test_startup_cleanup_does_not_follow_symlinks(temp_storage):
    paths = crashed_storage(temp_storage)
    target = temp_storage / "important.sqlite"
    paths[0].rename(target)
    try:
        paths[0].symlink_to(target)
        Path(str(paths[1]) + "-journal").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    before = target.read_bytes()
    worker = app_paths.start_atlas_orphan_cleanup()
    assert worker is not None
    worker.join(timeout=30)
    assert not worker.is_alive()
    assert paths[0].is_symlink() and paths[1].exists()
    assert target.read_bytes() == before


def test_startup_cleanup_thread_failure_is_nonfatal(monkeypatch, caplog):
    def fail(_self):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(app_paths.threading.Thread, "start", fail)
    assert app_paths.start_atlas_orphan_cleanup() is None
    assert "Could not start atlas temporary storage cleanup" in caplog.text


def test_main_schedules_cleanup_after_window_is_shown(monkeypatch, caplog):
    import main
    from PyQt6 import QtCore, QtGui, QtWidgets

    callbacks, events = [], []

    class Application:
        def __init__(self, _args):
            pass

        @staticmethod
        def setHighDpiScaleFactorRoundingPolicy(_policy):
            pass

        def setStyle(self, _style):
            pass

        def setFont(self, _font):
            pass

    class CoreApplication:
        setApplicationName = staticmethod(lambda _name: None)
        setOrganizationName = staticmethod(lambda _name: None)

    class Font:
        HintingPreference = SimpleNamespace(PreferDefaultHinting=0)

        def __init__(self, *_args):
            pass

        def setHintingPreference(self, _preference):
            pass

    class Window:
        def __init__(self, _settings):
            pass

        def set_runtime_capability_summary(self, _summary):
            pass

        def show(self):
            events.append("shown")

    class Settings:
        def get(self, _key, default):
            return default

    class Watchdog:
        def start(self):
            pass

    monkeypatch.setattr(QtWidgets, "QApplication", Application)
    monkeypatch.setattr(QtCore, "QCoreApplication", CoreApplication)
    monkeypatch.setattr(QtCore, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: callbacks.append((ms, cb))))
    monkeypatch.setattr(QtGui, "QFont", Font)
    monkeypatch.setitem(sys.modules, "src.core.settings_manager", SimpleNamespace(SettingsManager=Settings))
    monkeypatch.setitem(sys.modules, "src.ui.main_window", SimpleNamespace(MainWindow=Window))
    monkeypatch.setitem(sys.modules, "src.ui.splash_screen", SimpleNamespace(ThemeSplashScreen=None))
    monkeypatch.setattr(main, "_runtime_capability_dump_requested", lambda: False)
    monkeypatch.setattr(main, "_runtime_selftest_iterations", lambda: 0)
    monkeypatch.setattr(main, "_check_system_libs", lambda: True)
    monkeypatch.setattr(main, "_install_qt_message_filter", lambda _handler: None)
    monkeypatch.setattr(main, "_acquire_single_instance_lock", lambda: None)
    monkeypatch.setattr(main, "_should_show_splash", lambda _settings: False)
    monkeypatch.setattr(main, "_runtime_capability_summary", lambda: {})
    monkeypatch.setattr(main, "_optional_qt_runtime_notice", lambda: "")
    monkeypatch.setattr(main, "_smoke_test_duration_ms", lambda: 0)
    monkeypatch.setattr(main, "_HangWatchdog", Watchdog)
    def fail_cleanup():
        events.append("cleanup")
        raise RuntimeError("cleanup failed")

    def start_cleanup():
        worker = app_paths.start_atlas_orphan_cleanup()
        assert worker is not None
        worker.join(timeout=30)
        assert not worker.is_alive()

    monkeypatch.setattr(storage, "cleanup_orphaned_temp_storage", fail_cleanup)
    monkeypatch.setattr(main, "start_atlas_orphan_cleanup", start_cleanup)
    monkeypatch.delenv("ALPHA_FIXER_GUI_ACCEPTANCE_OUT", raising=False)

    def run_event_loop(*_args):
        events.append("event loop")
        for delay, callback in callbacks:
            assert delay == 0
            callback()
        return 0

    monkeypatch.setattr(main, "_run_gui_event_loop", run_event_loop)
    with pytest.raises(SystemExit) as exit_info:
        main.main()
    assert exit_info.value.code == 0
    assert events == ["shown", "event loop", "cleanup"]
    assert "Atlas temporary storage cleanup failed" in caplog.text
