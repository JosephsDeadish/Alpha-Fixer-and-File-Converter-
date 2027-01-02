"""Focused tests for sound selection and asynchronous playback."""

import os
import sys
import tempfile
from enum import Enum
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QCoreApplication, QObject, QUrl, pyqtSignal
from src.ui import sound_engine


class Status(Enum):
    Null = 0
    Loading = 1
    Ready = 2
    Error = 3


class FakeEffect(QObject):
    statusChanged = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self._source = QUrl()
        self._status = Status.Null
        self.played = []
        self.stops = 0
        self.volume = None
        self.fail_play = False

    def source(self):
        return self._source

    def setSource(self, source):
        self._source = source
        self._status = Status.Loading
        self.statusChanged.emit()

    def status(self):
        return self._status

    def finish_loading(self, status=Status.Ready):
        self._status = status
        self.statusChanged.emit()

    def stop(self):
        self.stops += 1

    def setVolume(self, volume):
        self.volume = volume

    def play(self):
        if self.fail_play:
            raise RuntimeError("audio device failure")
        self.played.append((self._source.toLocalFile(), Path(self._source.toLocalFile()).read_bytes()))


class Settings:
    def __init__(self):
        self.values = {"sound_enabled": True, "sound_volume": 50}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def get_theme(self):
        return {"name": "unknown theme"}


@pytest.fixture
def engine(monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    multimedia = ModuleType("PyQt6.QtMultimedia")
    multimedia.QSoundEffect = SimpleNamespace(Status=Status)
    monkeypatch.setitem(sys.modules, "PyQt6.QtMultimedia", multimedia)
    with tempfile.TemporaryDirectory(dir=os.getcwd()) as directory:
        monkeypatch.setattr(sound_engine.tempfile, "tempdir", directory)
        settings = Settings()
        with patch.object(sound_engine.SoundEngine, "_setup"):
            engine = sound_engine.SoundEngine(settings)
        engine._effect = FakeEffect(engine)
        engine._effect.statusChanged.connect(engine._on_effect_status_changed)
        engine._theme_click_wavs = {
            "soft": sound_engine._make_theme_click_wav("soft"),
            "hard": sound_engine._make_theme_click_wav("hard"),
            "bright": sound_engine._make_theme_click_wav("bright"),
        }
        yield engine, settings, Path(directory)
        engine.cleanup()
        assert app is not None


def test_manual_selection_loads_distinct_generated_audio_and_restarts(engine):
    sound, settings, _ = engine
    effect = sound._effect
    settings.values["sound_manual_profile"] = "soft"
    sound.play_click()
    assert effect.played == []
    effect.finish_loading()
    soft_path, soft_audio = effect.played[-1]

    settings.values.update(sound_manual_profile="hard", sound_volume=25)
    sound.play_click()
    assert len(effect.played) == 1
    effect.finish_loading()
    hard_path, hard_audio = effect.played[-1]
    assert (soft_path, hard_path) == (
        sound._theme_click_wavs["soft"], sound._theme_click_wavs["hard"]
    )
    assert soft_audio != hard_audio
    assert effect.volume == 0.25

    sound.play_click()
    assert effect.played[-1] == (hard_path, hard_audio)
    assert len(effect.played) == 3
    assert effect.stops == 3

    settings.values["sound_manual_profile"] = "soft"
    sound.play_click()
    effect.finish_loading()
    assert effect.played[-1] == (soft_path, soft_audio)


def test_theme_then_custom_then_manual_selection_priority(engine, monkeypatch):
    sound, settings, directory = engine
    effect = sound._effect
    custom = directory / "custom.wav"
    custom.write_bytes(b"custom sound")
    monkeypatch.setitem(sound_engine._THEME_SOUND_PROFILES, "test theme", "bright")
    settings.values.update(
        sound_manual_profile="hard", click_sound_path=str(custom),
        use_theme_sound=True, sound_theme_preset="test theme",
    )
    sound.play_click()
    effect.finish_loading()
    assert effect.played[-1][0] == sound._theme_click_wavs["bright"]

    settings.values["use_theme_sound"] = False
    sound.play_click()
    effect.finish_loading()
    assert effect.played[-1] == (str(custom), b"custom sound")

    custom.unlink()
    sound.play_click()
    effect.finish_loading()
    assert effect.played[-1][0] == sound._theme_click_wavs["hard"]


def test_latest_request_wins_while_loading_and_after_failure(engine, monkeypatch):
    sound, settings, _ = engine
    effect = sound._effect
    fallback = []
    monkeypatch.setattr(sound, "_play_subprocess", fallback.append)
    settings.values["sound_manual_profile"] = "soft"
    sound.play_click()
    sound.play_click()
    settings.values["sound_manual_profile"] = "hard"
    sound.play_click()
    effect.finish_loading(Status.Error)
    effect.finish_loading(Status.Error)
    assert fallback == [sound._theme_click_wavs["hard"]]
    assert effect.played == []

    settings.values["sound_manual_profile"] = "soft"
    sound.play_click()
    effect.finish_loading()
    assert effect.played[-1][0] == sound._theme_click_wavs["soft"]

    effect.fail_play = True
    sound.play_click()
    assert fallback[-1] == sound._theme_click_wavs["soft"]


def test_cleanup_discards_pending_playback(engine, monkeypatch):
    sound, _, _ = engine
    fallback = []
    monkeypatch.setattr(sound, "_play_subprocess", fallback.append)
    sound.play_click()
    sound.cleanup()
    sound._on_effect_status_changed()
    sound.play_click()
    assert fallback == []


def test_synchronous_load_and_backend_exception_fall_back_once(engine, monkeypatch):
    sound, _, _ = engine
    effect = sound._effect
    fallback = []
    monkeypatch.setattr(sound, "_play_subprocess", fallback.append)
    original_set_source = effect.setSource

    def load_immediately(source):
        original_set_source(source)
        effect.finish_loading()

    monkeypatch.setattr(effect, "setSource", load_immediately)
    sound.play_click()
    assert len(effect.played) == 1

    def fail_set_source(source):
        raise RuntimeError("backend unavailable")

    monkeypatch.setattr(effect, "setSource", fail_set_source)
    sound._play(sound._theme_click_wavs["hard"])
    assert fallback == [sound._theme_click_wavs["hard"]]
    monkeypatch.setattr(effect, "setSource", original_set_source)


def test_setup_connects_async_load_completion(monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    multimedia = ModuleType("PyQt6.QtMultimedia")
    FakeEffect.Status = Status
    multimedia.QSoundEffect = FakeEffect
    monkeypatch.setitem(sys.modules, "PyQt6.QtMultimedia", multimedia)
    with tempfile.TemporaryDirectory(dir=os.getcwd()) as directory:
        wav = Path(directory) / "generated.wav"
        wav.write_bytes(b"generated audio")
        for name in vars(sound_engine):
            if name.startswith("_make_") and name.endswith("_wav"):
                monkeypatch.setattr(sound_engine, name, lambda *args: str(wav))
        sound = sound_engine.SoundEngine(Settings())
        effect = sound._effect
        sound.play_click()
        assert effect.played == []
        effect.finish_loading()
        assert effect.played == [(str(wav), b"generated audio")]
        sound.cleanup()
        assert app is not None
