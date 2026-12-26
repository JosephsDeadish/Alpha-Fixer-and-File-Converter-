from types import SimpleNamespace

from src.core import runtime_validation


def test_frozen_macos_subprocesses_restore_original_dyld_paths(monkeypatch):
    monkeypatch.setattr(
        runtime_validation, "sys", SimpleNamespace(platform="darwin", frozen=True)
    )
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle/lib")
    monkeypatch.setenv("DYLD_LIBRARY_PATH_ORIG", "/host/lib")
    monkeypatch.setenv("DYLD_FRAMEWORK_PATH", "/bundle/frameworks")
    monkeypatch.setenv("DYLD_FRAMEWORK_PATH_ORIG", "/host/frameworks")

    environment = runtime_validation.external_process_environment()

    assert environment["DYLD_LIBRARY_PATH"] == "/host/lib"
    assert environment["DYLD_FRAMEWORK_PATH"] == "/host/frameworks"
    assert "DYLD_LIBRARY_PATH_ORIG" not in environment
    assert "DYLD_FRAMEWORK_PATH_ORIG" not in environment


def test_frozen_macos_subprocesses_remove_bundle_only_dyld_paths(monkeypatch):
    monkeypatch.setattr(
        runtime_validation, "sys", SimpleNamespace(platform="darwin", frozen=True)
    )
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle/lib")
    monkeypatch.delenv("DYLD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.setenv("DYLD_FRAMEWORK_PATH", "/bundle/frameworks")
    monkeypatch.delenv("DYLD_FRAMEWORK_PATH_ORIG", raising=False)

    environment = runtime_validation.external_process_environment()

    assert "DYLD_LIBRARY_PATH" not in environment
    assert "DYLD_FRAMEWORK_PATH" not in environment


def test_source_process_environment_is_unchanged(monkeypatch):
    monkeypatch.setattr(
        runtime_validation, "sys", SimpleNamespace(platform="darwin", frozen=False)
    )

    assert runtime_validation.external_process_environment() is None


def test_imageio_ffmpeg_internal_launchers_restore_dyld_paths(monkeypatch):
    from src.ui import video_tool
    import imageio_ffmpeg._io as ffmpeg_io
    import imageio_ffmpeg._utils as ffmpeg_utils

    monkeypatch.setattr(
        video_tool, "external_process_environment",
        lambda: {"DYLD_LIBRARY_PATH": "/host/lib"},
    )
    video_tool._configure_imageio_ffmpeg_subprocesses()

    for module in (ffmpeg_io, ffmpeg_utils):
        assert module._popen_kwargs()["env"] == {
            "DYLD_LIBRARY_PATH": "/host/lib"
        }
