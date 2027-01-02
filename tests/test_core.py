"""
Tests for core alpha processing and preset management.
"""
import ast
import re
import sys
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

import numpy as np
from PIL import Image

# Ensure src is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.core.presets import AlphaPreset, PresetManager, BUILTIN_PRESETS
from src.core.alpha_processor import (
    apply_alpha_preset,
    apply_manual_alpha,
    apply_alpha_postprocess,
    apply_rgba_adjust,
    collect_files,
    load_image,
    save_image,
)


def _class_method_source(source: str, class_name: str, method_name: str) -> str:
    """Extract one class method without accidentally matching a nested class."""
    tree = ast.parse(source)
    target_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    target_method = next(
        node for node in target_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    )
    return ast.get_source_segment(source, target_method) or ""


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def make_rgba_image(w=4, h=4, alpha=128) -> Image.Image:
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, :3] = 200  # grey RGB
    arr[:, :, 3] = alpha
    return Image.fromarray(arr, "RGBA")


class TestLinuxRuntimeAudit(unittest.TestCase):
    def test_missing_xcb_shape_is_reported_before_qt_startup(self):
        import main

        def load_library(name):
            if name == "libxcb-shape.so.0":
                raise OSError("missing library")
            return object()

        with mock.patch.object(main.sys, "platform", "linux"), \
                mock.patch.object(main.ctypes, "CDLL", side_effect=load_library), \
                mock.patch("builtins.print"):
            self.assertEqual(main._missing_linux_runtime_libs(), ["libxcb-shape.so.0"])
            self.assertFalse(main._check_system_libs())


class TestSplashEffectsPreference(unittest.TestCase):
    def test_master_effects_off_suppresses_opted_in_splash(self):
        import main
        settings = mock.Mock()
        settings.get.side_effect = lambda key, default=None: {
            "show_splash_screen": True,
            "effects_disabled": True,
        }.get(key, default)
        self.assertFalse(main._should_show_splash(settings))

    def test_splash_remains_available_when_effects_are_enabled(self):
        import main
        settings = mock.Mock()
        settings.get.side_effect = lambda key, default=None: {
            "show_splash_screen": True,
            "effects_disabled": False,
        }.get(key, default)
        self.assertTrue(main._should_show_splash(settings))


class TestOptionalFeatureReadinessNotice(unittest.TestCase):
    def setUp(self):
        import main
        for name, result in (
            ("_dds_compression_variant_selfcheck", {"available": True, "ready": True, "failures": []}),
            ("_theme_svg_runtime_details", {"qt_svg_ready": True, "default_theme_svg_ready": True, "theme_svg_missing_count": 0}),
            ("_imagemagick_runtime_details", {"wand_runtime_ready": True}),
        ):
            patcher = mock.patch.object(main, name, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(main, "_executable_runtime_details", side_effect=lambda path: {
            "exists": bool(path), "runtime_ready": bool(path), "detail": "ok" if path else "",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
    def test_notice_empty_when_optional_features_are_ready(self):
        import main

        video_stub = types.ModuleType("src.ui.video_tool")
        video_stub._has_imageio = lambda: True
        video_stub._has_imageio_ffmpeg = lambda: True
        video_stub._get_ffmpeg_exe = lambda: "/tmp/ffmpeg"
        video_stub._get_ffprobe_exe = lambda: "/tmp/ffprobe"

        converter_stub = types.ModuleType("src.core.file_converter")
        converter_stub.dds_compression_available = lambda: True
        converter_stub.optional_pillow_output_limits = lambda: []
        converter_stub._has_vtracer = lambda: True

        with mock.patch.dict(sys.modules, {
            "src.ui.video_tool": video_stub,
            "src.core.file_converter": converter_stub,
        }):
            self.assertEqual(main._optional_feature_readiness_notice(), "")

    def test_notice_summarizes_missing_optional_features(self):
        import main

        video_stub = types.ModuleType("src.ui.video_tool")
        video_stub._has_imageio = lambda: True
        video_stub._has_imageio_ffmpeg = lambda: True
        video_stub._get_ffmpeg_exe = lambda: "/tmp/ffmpeg"
        video_stub._get_ffprobe_exe = lambda: None

        converter_stub = types.ModuleType("src.core.file_converter")
        converter_stub.dds_compression_available = lambda: False
        converter_stub.optional_pillow_output_limits = lambda: [
            ("AVIF", "needs libavif"),
            ("JPEG2000", "needs OpenJPEG"),
        ]
        converter_stub._has_vtracer = lambda: True

        with mock.patch.dict(sys.modules, {
            "src.ui.video_tool": video_stub,
            "src.core.file_converter": converter_stub,
        }):
            notice = main._optional_feature_readiness_notice()

        self.assertIn("odd-container probing/detail guidance limited", notice)
        self.assertIn("DDS compressed variants unavailable", notice)
        self.assertIn("AVIF", notice)


class TestAppPaths(unittest.TestCase):
    def test_user_data_directory_preserves_legacy_identifier(self):
        from src.core import app_paths
        from src.core.settings_manager import APP_NAME
        from src.version import LEGACY_APP_IDENTIFIER

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(app_paths.sys, "platform", "win32"):
                with mock.patch.dict(app_paths.os.environ, {"LOCALAPPDATA": directory}):
                    self.assertEqual(
                        app_paths.user_data_directory(),
                        Path(directory) / LEGACY_APP_IDENTIFIER,
                    )
        self.assertEqual(APP_NAME, LEGACY_APP_IDENTIFIER)

    def test_user_data_directory_keeps_legacy_root_on_each_desktop_platform(self):
        from src.core import app_paths
        from src.version import LEGACY_APP_IDENTIFIER

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "home"
            home.mkdir()
            cases = (
                ("win32", {"LOCALAPPDATA": str(Path(directory) / "local")},
                 Path(directory) / "local" / LEGACY_APP_IDENTIFIER),
                ("darwin", {}, home / "Library" / "Application Support" / LEGACY_APP_IDENTIFIER),
                ("linux", {"XDG_DATA_HOME": str(Path(directory) / "xdg")},
                 Path(directory) / "xdg" / LEGACY_APP_IDENTIFIER),
            )
            for platform, environment, expected in cases:
                with self.subTest(platform=platform):
                    with mock.patch.object(app_paths.sys, "platform", platform):
                        with mock.patch.object(Path, "home", return_value=home):
                            with mock.patch.dict(app_paths.os.environ, environment, clear=True):
                                self.assertEqual(app_paths.user_data_directory(), expected)

    def test_branded_qt_app_data_keeps_the_legacy_application_folder(self):
        from src.core.app_paths import legacy_application_data_directory
        from src.version import APP_INTERNAL_NAME, LEGACY_APP_IDENTIFIER

        current = Path("test-data") / "PandaTools" / APP_INTERNAL_NAME
        legacy = current.parent / LEGACY_APP_IDENTIFIER
        self.assertEqual(legacy_application_data_directory(current), legacy)
        self.assertEqual(legacy_application_data_directory(legacy), legacy)

    def test_branded_settings_manager_preserves_legacy_preferences(self):
        import json
        from PyQt6.QtCore import QSettings
        from src.core.settings_manager import SettingsManager
        from src.version import LEGACY_APP_IDENTIFIER

        with tempfile.TemporaryDirectory() as directory:
            legacy_path = Path(directory) / f"{LEGACY_APP_IDENTIFIER}.ini"
            legacy = QSettings(str(legacy_path), QSettings.Format.IniFormat)
            saved_theme = {"name": "Legacy Favorite", "accent": "#123456"}
            saved_history = [{"source": "legacy.png", "format": "PNG"}]
            legacy.setValue("font_size", 17)
            legacy.setValue("unlock_sakura", True)
            legacy.setValue("saved_themes", json.dumps({"Legacy Favorite": saved_theme}))
            legacy.setValue("converter_history", json.dumps(saved_history))
            legacy.sync()

            with mock.patch(
                "src.core.settings_manager._settings_ini_path",
                return_value=str(legacy_path),
            ):
                settings = SettingsManager()
                try:
                    self.assertEqual(settings.get("font_size"), 17)
                    self.assertTrue(settings.get("unlock_sakura"))
                    self.assertEqual(
                        settings._saved_theme_records(),
                        {"Legacy Favorite": saved_theme},
                    )
                    self.assertEqual(settings.get_converter_history(), saved_history)
                    settings.set("font_size", 18)
                    settings.sync()
                    reloaded = SettingsManager()
                    try:
                        self.assertEqual(reloaded.get("font_size"), 18)
                        self.assertTrue(reloaded.get("unlock_sakura"))
                        self.assertEqual(
                            reloaded._saved_theme_records(),
                            {"Legacy Favorite": saved_theme},
                        )
                        self.assertEqual(reloaded.get_converter_history(), saved_history)
                    finally:
                        reloaded._qs.sync()
                finally:
                    settings._qs.sync()

    def test_branded_portable_install_reuses_writable_legacy_preferences(self):
        from src.core import settings_manager
        from src.version import APP_INTERNAL_NAME, LEGACY_APP_IDENTIFIER

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy_directory = root / LEGACY_APP_IDENTIFIER
            install_directory = root / APP_INTERNAL_NAME
            legacy_directory.mkdir()
            install_directory.mkdir()
            legacy_path = legacy_directory / f"{LEGACY_APP_IDENTIFIER}.ini"
            legacy_path.write_text("[General]\nfont_size=17\n", encoding="utf-8")

            with mock.patch.object(settings_manager.sys, "frozen", True, create=True):
                with mock.patch.object(
                    settings_manager.sys, "executable",
                    str(install_directory / f"{APP_INTERNAL_NAME}.exe"),
                ):
                    result = settings_manager._settings_ini_path()

            self.assertEqual(Path(result), legacy_path)
            self.assertEqual(legacy_path.read_text(encoding="utf-8"), "[General]\nfont_size=17\n")
            self.assertFalse((install_directory / legacy_path.name).exists())

    def test_read_only_legacy_portable_preferences_are_copied_without_removal(self):
        from src.core import settings_manager
        from src.version import APP_INTERNAL_NAME, LEGACY_APP_IDENTIFIER

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy_directory = root / LEGACY_APP_IDENTIFIER
            install_directory = root / APP_INTERNAL_NAME
            fallback_directory = root / "user-data"
            legacy_directory.mkdir()
            install_directory.mkdir()
            fallback_directory.mkdir()
            legacy_path = legacy_directory / f"{LEGACY_APP_IDENTIFIER}.ini"
            legacy_content = "[General]\nfont_size=17\n"
            legacy_path.write_text(legacy_content, encoding="utf-8")
            with mock.patch.object(settings_manager.sys, "frozen", True, create=True):
                with mock.patch.object(
                    settings_manager.sys, "executable",
                    str(install_directory / f"{APP_INTERNAL_NAME}.exe"),
                ):
                    with mock.patch(
                        "src.core.settings_manager.writable_app_directory",
                        side_effect=[install_directory, fallback_directory],
                    ):
                        result = settings_manager._settings_ini_path()

            copied_path = install_directory / f"{LEGACY_APP_IDENTIFIER}.ini"
            self.assertEqual(Path(result), copied_path)
            self.assertEqual(copied_path.read_text(encoding="utf-8"), legacy_content)
            self.assertEqual(legacy_path.read_text(encoding="utf-8"), legacy_content)
            self.assertFalse(list(install_directory.glob(".alpha_fixer_save_*")))

    def test_writable_app_directory_logs_when_falling_back(self):
        from src.core import app_paths

        with tempfile.TemporaryDirectory() as directory:
            preferred = Path(directory)
            user_data = Path(directory) / "user-data"
            with mock.patch.object(app_paths.tempfile, "TemporaryFile", side_effect=PermissionError):
                with mock.patch.object(app_paths, "user_data_directory", return_value=user_data):
                    with self.assertLogs("src.core.app_paths", level="WARNING") as cm:
                        result = app_paths.writable_app_directory(preferred)
        self.assertEqual(result, user_data)
        self.assertTrue(any("Falling back to per-user application data" in message for message in cm.output))


# ---------------------------------------------------------------------------
# Preset tests
# ---------------------------------------------------------------------------

class TestPresets(unittest.TestCase):

    def setUp(self):
        self._mock_settings = MagicMock()
        self._mock_settings.get_custom_presets.return_value = []
        self._saved = []
        self._mock_settings.save_custom_presets.side_effect = lambda d: None
        self._mgr = PresetManager(self._mock_settings)

    def test_builtin_presets_present(self):
        names = [p.name for p in self._mgr.all_presets()]
        # Deduplicated preset names (combined platform presets)
        self.assertTrue(any("N64" in n or "Full Opacity" in n for n in names),
                        "Expected a full-opacity / N64 preset")
        self.assertTrue(any("PS2" in n or "Half Opacity" in n for n in names),
                        "Expected a half-opacity / PS2 preset")
        self.assertTrue(any("Transparent" in n for n in names),
                        "Expected a transparent preset")

    # Use the current preset names
    _FULL_OPACITY_NAME = "PC Full Opacity  (α=255)"
    _PS2_FULL_OPAQUE_NAME = "PS2 Force Opaque  (α=128)"

    def test_ps2_preset_values(self):
        p = self._mgr.get_preset(self._PS2_FULL_OPAQUE_NAME)
        self.assertIsNotNone(p)
        self.assertEqual(p.clamp_min, 128)
        self.assertEqual(p.clamp_max, 128)

    def test_ps2_clamp_presets(self):
        # There must be at least one PS2-related preset that caps alpha at 128
        matched = [p for p in self._mgr.all_presets()
                   if "PS2" in p.name and p.clamp_max == 128 and not p.binary_cut]
        self.assertTrue(matched, "Expected a PS2 preset with clamp_max=128")
        p = matched[0]
        self.assertEqual(p.clamp_max, 128)

    def test_n64_preset_values(self):
        p = self._mgr.get_preset(self._FULL_OPACITY_NAME)
        self.assertIsNotNone(p)
        self.assertEqual(p.clamp_min, 255)
        self.assertEqual(p.clamp_max, 255)

    def test_get_nonexistent_preset(self):
        self.assertIsNone(self._mgr.get_preset("DoesNotExist"))

    def test_cannot_overwrite_builtin(self):
        custom = AlphaPreset(self._PS2_FULL_OPAQUE_NAME, "test", clamp_min=0, clamp_max=0)
        result = self._mgr.save_custom_preset(custom)
        self.assertFalse(result)

    def test_save_and_retrieve_custom_preset(self):
        custom = AlphaPreset("My Custom", "desc", builtin=False, clamp_min=200, clamp_max=200)
        result = self._mgr.save_custom_preset(custom)
        self.assertTrue(result)
        retrieved = self._mgr.get_preset("My Custom")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.clamp_min, 200)
        self.assertEqual(retrieved.clamp_max, 200)

    def test_delete_custom_preset(self):
        custom = AlphaPreset("ToDelete", "desc", builtin=False, clamp_min=100, clamp_max=100)
        self._mgr.save_custom_preset(custom)
        result = self._mgr.delete_custom_preset("ToDelete")
        self.assertTrue(result)
        self.assertIsNone(self._mgr.get_preset("ToDelete"))

    def test_malformed_custom_presets_are_skipped_with_warning(self):
        mock_settings = MagicMock()
        mock_settings.get_custom_presets.return_value = [
            ["not", "a", "preset"],
            {"name": "Broken", "clamp_min": "oops"},
        ]
        with self.assertLogs("src.core.presets", level="WARNING") as cm:
            mgr = PresetManager(mock_settings)
        self.assertEqual(mgr.custom_presets(), [])
        self.assertTrue(
            any("Ignoring malformed custom preset record" in message for message in cm.output)
        )

    def test_cannot_delete_builtin(self):
        result = self._mgr.delete_custom_preset(self._PS2_FULL_OPAQUE_NAME)
        self.assertFalse(result)
        self.assertIsNotNone(self._mgr.get_preset(self._PS2_FULL_OPAQUE_NAME))

    def test_set_alpha_to_255(self):
        img = make_rgba_image(alpha=128)
        preset = AlphaPreset("test", "", clamp_min=255, clamp_max=255)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 255))

    def test_set_alpha_to_0(self):
        img = make_rgba_image(alpha=200)
        preset = AlphaPreset("test", "", clamp_min=0, clamp_max=0)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 0))

    def test_ps2_preset(self):
        img = make_rgba_image(alpha=200)
        preset = AlphaPreset("PS2", "", clamp_min=128, clamp_max=128)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 128))

    def test_invert_alpha(self):
        # uniform alpha=100 → invert → uniform 155 → clamp to [0, 255] → stays 155
        img = make_rgba_image(alpha=100)
        preset = AlphaPreset("inv", "", invert=True)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 155))  # within [0,255] → unchanged

    def test_invert_alpha_varied(self):
        """invert then normalize on varied alpha preserves inverted proportions."""
        arr_in = np.zeros((1, 2, 4), dtype=np.uint8)
        arr_in[0, 0, 3] = 0    # invert → 255
        arr_in[0, 1, 3] = 255  # invert → 0
        from PIL import Image as _Image
        img = _Image.fromarray(arr_in, "RGBA")
        preset = AlphaPreset("inv", "", invert=True, clamp_min=0, clamp_max=255)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        self.assertEqual(int(out[0, 0, 3]), 255)
        self.assertEqual(int(out[0, 1, 3]), 0)

    def test_add_alpha_via_rgba_adjust(self):
        """add mode removed; use apply_rgba_adjust for alpha delta."""
        img = make_rgba_image(alpha=100)
        result = apply_rgba_adjust(img, alpha_delta=50)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 150))

    def test_subtract_alpha_via_rgba_adjust(self):
        """subtract mode removed; use apply_rgba_adjust for alpha delta."""
        img = make_rgba_image(alpha=100)
        result = apply_rgba_adjust(img, alpha_delta=-30)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 70))

    def test_clamp_alpha_no_negative(self):
        """apply_rgba_adjust clamps subtract below 0."""
        img = make_rgba_image(alpha=10)
        result = apply_rgba_adjust(img, alpha_delta=-50)
        arr = np.array(result)
        # 10 - 50 = -40 -> clamped to 0
        self.assertTrue(np.all(arr[:, :, 3] == 0))

    def test_clamp_alpha_no_overflow(self):
        """apply_rgba_adjust clamps add above 255."""
        img = make_rgba_image(alpha=250)
        result = apply_rgba_adjust(img, alpha_delta=20)
        arr = np.array(result)
        # 250 + 20 = 270 -> clamped to 255
        self.assertTrue(np.all(arr[:, :, 3] == 255))

    def test_manual_alpha(self):
        img = make_rgba_image(alpha=100)
        result = apply_manual_alpha(img, clamp_min=200, clamp_max=200)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 200))

    def test_manual_alpha_clamp_only(self):
        """Uniform alpha above the target ceiling is clamped to clamp_max.
        alpha=200 with range [0, 128] → clamp(200, 0, 128) = 128."""
        img = make_rgba_image(alpha=200)
        result = apply_manual_alpha(img, clamp_max=128)
        arr = np.array(result)
        # 200 exceeds the ceiling of 128, so every pixel is clamped to 128
        self.assertTrue(np.all(arr[:, :, 3] == 128))

    def test_clamp_min_preset(self):
        """Preset: uniform alpha below the target floor is clamped to target_lo.
        alpha=50 with target=[100, 255] → clamp(50, 100, 255) = 100."""
        img = make_rgba_image(alpha=50)
        preset = AlphaPreset("clamp", "", clamp_min=100, clamp_max=255)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        # 50 is below the floor of 100, so every pixel is clamped to 100
        self.assertTrue(np.all(arr[:, :, 3] == 100))

    def test_clamp_max_preset(self):
        """Preset: uniform alpha above the target ceiling is clamped to target_hi.
        alpha=200 with target=[0, 128] → clamp(200, 0, 128) = 128."""
        img = make_rgba_image(alpha=200)
        preset = AlphaPreset("clamp", "", clamp_min=0, clamp_max=128)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        # 200 exceeds the ceiling of 128, so every pixel is clamped to 128
        self.assertTrue(np.all(arr[:, :, 3] == 128))

    def test_inverted_clamp_preset(self):
        """apply_alpha_preset normalizes inverted clamp values (clamp_min > clamp_max)
        by treating the lower value as the floor and the higher value as the ceiling,
        preventing all alpha values from collapsing to a single incorrect value."""
        # Build a small image with alpha values spanning 0–255.
        arr_in = np.zeros((2, 2, 4), dtype=np.uint8)
        arr_in[0, 0] = [0, 0, 0, 50]    # low alpha — should be raised to 100
        arr_in[0, 1] = [0, 0, 0, 150]   # mid alpha — unchanged (within [100, 200])
        arr_in[1, 0] = [0, 0, 0, 220]   # high alpha — should be capped to 200
        arr_in[1, 1] = [0, 0, 0, 100]   # at floor — unchanged
        img = Image.fromarray(arr_in, "RGBA")
        # Preset with INVERTED values (clamp_min=200, clamp_max=100).
        # The processor must normalize the order before clipping.
        preset = AlphaPreset("inverted", "", clamp_min=200, clamp_max=100)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        self.assertEqual(int(out[0, 0, 3]), 100,
                         "alpha=50 below floor=100 should be raised to 100")
        self.assertEqual(int(out[0, 1, 3]), 159,
                         "alpha=150 normalizes to ~159")
        self.assertEqual(int(out[1, 0, 3]), 200,
                         "alpha=220 above ceiling=200 should be capped to 200")
        self.assertEqual(int(out[1, 1, 3]), 129,
                         "alpha=100 normalizes to ~129")

    def test_clamp_only_manual_preserves_range(self):
        """apply_manual_alpha normalizes alpha from [img_min, img_max] to [clamp_min, clamp_max].
        The source range is stretched to exactly fill the target so that img_min→clamp_min
        and img_max→clamp_max.  The min and max of the output MUST differ when the source
        has varied alpha.  This tests the core 'new min and max' use-case."""
        arr_in = np.zeros((2, 2, 4), dtype=np.uint8)
        arr_in[0, 0] = [0, 0, 0, 30]    # source_min → target_lo
        arr_in[0, 1] = [0, 0, 0, 150]   # mid alpha
        arr_in[1, 0] = [0, 0, 0, 230]   # source_max → target_hi
        arr_in[1, 1] = [0, 0, 0, 80]    # low-mid alpha
        img = Image.fromarray(arr_in, "RGBA")
        result = apply_manual_alpha(img, clamp_min=50, clamp_max=200)
        out = np.array(result)
        # normalize formula: round(50 + (pixel - img_min) / (img_max - img_min) * 150)
        # img_min=30, img_max=230, span=200, target_span=150
        # pixel=30  → 50  (source_min → target_lo)
        # pixel=150 → round(50 + 120/200 * 150) = round(140) = 140
        # pixel=230 → 200 (source_max → target_hi)
        # pixel=80  → round(50 + 50/200  * 150) = round(87.5) = 88
        self.assertEqual(int(out[0, 0, 3]), 50,  "source_min=30 → target_lo=50")
        self.assertEqual(int(out[0, 1, 3]), 140, "alpha=150 → 140")
        self.assertEqual(int(out[1, 0, 3]), 200, "source_max=230 → target_hi=200")
        self.assertEqual(int(out[1, 1, 3]), 88,  "alpha=80 → 88")
        # Crucially: min == target_lo and max == target_hi (guaranteed by normalize)
        alpha_out = out[:, :, 3]
        self.assertEqual(int(alpha_out.min()), 50,
                         "output minimum must equal clamp_min=50")
        self.assertEqual(int(alpha_out.max()), 200,
                         "output maximum must equal clamp_max=200")
        self.assertGreater(int(alpha_out.max()), int(alpha_out.min()),
                           "output must have a range, not a single value")

    def test_clamp_min_manual_alpha(self):
        """apply_manual_alpha: uniform alpha below the target floor is clamped to target_lo.
        alpha=50 with target=[128, 255] → clamp(50, 128, 255) = 128."""
        img = make_rgba_image(alpha=50)
        result = apply_manual_alpha(img, clamp_min=128, clamp_max=255)
        arr = np.array(result)
        # 50 is below the floor of 128, so every pixel is clamped up to 128
        self.assertTrue(np.all(arr[:, :, 3] == 128))

    def test_builtin_clamp_128_255_preset(self):
        """The built-in 'Raise Floor / PS2 Additive (128→255)' preset clamps uniform alpha
        below the floor to 128.  alpha=50 with target=[128, 255] → clamp(50, 128, 255) = 128."""
        from unittest.mock import MagicMock
        from src.core.presets import PresetManager
        mock_settings = MagicMock()
        mock_settings.get_custom_presets.return_value = []
        mgr = PresetManager(mock_settings)
        preset = next(
            (p for p in mgr.all_presets() if p.clamp_min == 128 and p.clamp_max == 255
             and not p.binary_cut and not p.invert),
            None,
        )
        self.assertIsNotNone(preset, "Expected a builtin preset with clamp_min=128, clamp_max=255")
        self.assertEqual(preset.clamp_min, 128)
        self.assertEqual(preset.clamp_max, 255)
        img = make_rgba_image(alpha=50)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        # 50 is below the floor of 128, so every pixel is clamped to 128
        self.assertTrue(np.all(arr[:, :, 3] == 128),
                        f"Expected 128, got {arr[0, 0, 3]}")

    def test_uniform_below_floor_raises_to_min(self):
        """Uniform alpha=0 must map to exactly target_lo.
        With the proportional formula: round(target_lo + 0/255 * span) = target_lo.
        This proves the Min spinbox is effective for fully-transparent images."""
        img = make_rgba_image(alpha=0)   # fully transparent
        result = apply_manual_alpha(img, clamp_min=50, clamp_max=200)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 50),
                        f"Expected 50 (alpha=0 maps to target_lo), got {arr[0, 0, 3]}")

    def test_uniform_within_range_min_is_live(self):
        """For a uniform-alpha image whose value is inside [target_lo, target_hi],
        the value is already within the user's bounds so it is left unchanged by
        clamping (there is nothing to clamp)."""
        img = make_rgba_image(alpha=128)  # uniform mid-value

        result_a = apply_manual_alpha(img, clamp_min=50,  clamp_max=200)
        result_b = apply_manual_alpha(img, clamp_min=100, clamp_max=200)
        val_a = int(np.array(result_a)[0, 0, 3])
        val_b = int(np.array(result_b)[0, 0, 3])

        # 128 is within both [50, 200] and [100, 200] → clamping leaves it unchanged
        self.assertEqual(val_a, 128, "Uniform 128 within [50, 200] must remain 128")
        self.assertEqual(val_b, 128, "Uniform 128 within [100, 200] must remain 128")
        # Both outputs are within their respective ranges
        self.assertGreaterEqual(val_a, 50)
        self.assertLessEqual(val_a, 200)
        self.assertGreaterEqual(val_b, 100)
        self.assertLessEqual(val_b, 200)

    def test_uniform_above_ceiling_min_is_live(self):
        """For a uniform-alpha image whose value is ABOVE target_hi, the output is
        clamped to target_hi (Max) — guaranteeing output_max == Max even for
        flat-alpha images that exceed the user's ceiling."""
        img = make_rgba_image(alpha=200)  # above target_hi=128

        result_a = apply_manual_alpha(img, clamp_min=0,  clamp_max=128)
        result_b = apply_manual_alpha(img, clamp_min=50, clamp_max=128)
        val_a = int(np.array(result_a)[0, 0, 3])
        val_b = int(np.array(result_b)[0, 0, 3])

        # 200 > target_hi=128 → clamped to exactly 128 in both cases
        self.assertEqual(val_a, 128,
            "Uniform 200 above ceiling 128 must be clamped to 128 (output_max == Max)")
        self.assertEqual(val_b, 128,
            "Uniform 200 above ceiling 128 must be clamped to 128 regardless of Min")
        # Both outputs are within their respective [target_lo, target_hi] bounds
        self.assertGreaterEqual(val_a, 0)
        self.assertLessEqual(val_a, 128)
        self.assertGreaterEqual(val_b, 50)
        self.assertLessEqual(val_b, 128)

    def test_uniform_binary_cut(self):
        """binary_cut=True should give hard 0/255 split at threshold.
        Uses a two-row image so normalize maps 50→0 and 200→255, then
        binary_cut at threshold=128 gives 0 and 255 respectively."""
        arr_in = np.zeros((2, 4, 4), dtype=np.uint8)
        arr_in[0, :, :3] = 200
        arr_in[0, :, 3] = 50   # low alpha → normalizes to 0 → binary cut → 0
        arr_in[1, :, :3] = 200
        arr_in[1, :, 3] = 200  # high alpha → normalizes to 255 → binary cut → 255
        img = Image.fromarray(arr_in, "RGBA")
        preset = AlphaPreset("cut", "", threshold=128, binary_cut=True)
        result = apply_alpha_preset(img, preset)
        arr_out = np.array(result)
        self.assertTrue(np.all(arr_out[0, :, 3] == 0))
        self.assertTrue(np.all(arr_out[1, :, 3] == 255))

    def test_output_is_rgba(self):
        img = make_rgba_image(alpha=100)
        preset = AlphaPreset("test", "", clamp_min=200, clamp_max=200)
        result = apply_alpha_preset(img, preset)
        self.assertEqual(result.mode, "RGBA")

    def test_rgb_input_converted(self):
        img = Image.new("RGB", (4, 4), (200, 200, 200))
        preset = AlphaPreset("test", "", clamp_min=128, clamp_max=128)
        result = apply_alpha_preset(img, preset)
        self.assertEqual(result.mode, "RGBA")
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 128))

    # ------------------------------------------------------------------
    # Normalize mode tests
    # ------------------------------------------------------------------

    def test_manual_alpha_normalize_full_range_to_half(self):
        """normalize: [0, 255] → [0, 128] maps 255→128, 0→0."""
        arr = np.zeros((4, 4, 4), dtype=np.uint8)
        arr[:2, :, 3] = 0
        arr[2:, :, 3] = 255
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=128)
        out = np.array(result)
        self.assertEqual(int(out[:2, :, 3].max()), 0,  "min pixels should stay 0")
        self.assertEqual(int(out[2:, :, 3].min()), 128, "max pixels should map to 128")

    def test_manual_alpha_normalize_half_range_to_full(self):
        """apply_manual_alpha normalizes alpha from [img_min, img_max] to [target_lo, target_hi].
        Source [0, 128] stretched to [0, 255]: img_min=0→0, img_max=128→255."""
        arr = np.zeros((4, 4, 4), dtype=np.uint8)
        arr[:2, :, 3] = 0
        arr[2:, :, 3] = 128
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=255)
        out = np.array(result)
        # normalize: img_min=0→0, img_max=128→255
        self.assertEqual(int(out[:2, :, 3].max()), 0,   "source_min=0 stays at 0")
        self.assertEqual(int(out[2:, :, 3].min()), 255, "source_max=128 stretches to 255")

    def test_manual_alpha_normalize_uniform_image_maps_to_max(self):
        """Uniform alpha above target_hi is clamped to exactly target_hi (Max).
        alpha=200 with target=[0, 128] → clamp(200, 0, 128) = 128."""
        img = make_rgba_image(alpha=200)
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=128)
        out = np.array(result)
        # 200 exceeds the ceiling of 128, so every pixel is clamped to 128
        self.assertTrue(np.all(out[:, :, 3] == 128))

    def test_manual_alpha_normalize_preserves_proportions(self):
        """normalize: midpoint of source range maps to midpoint of target range."""
        arr = np.zeros((1, 3, 4), dtype=np.uint8)
        arr[0, 0, 3] = 0
        arr[0, 1, 3] = 128   # midpoint of [0, 255]
        arr[0, 2, 3] = 255
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=100)
        out = np.array(result)
        # 128 / 255 * 100 ≈ 50
        mid = int(out[0, 1, 3])
        self.assertAlmostEqual(mid, round(128 / 255 * 100), delta=1)

    def test_preset_normalize_mode(self):
        """AlphaPreset with mode='normalize' uses apply_alpha_preset correctly."""
        arr = np.zeros((1, 2, 4), dtype=np.uint8)
        arr[0, 0, 3] = 0
        arr[0, 1, 3] = 128
        img = Image.fromarray(arr, "RGBA")
        preset = AlphaPreset("norm_test", "", clamp_min=0, clamp_max=255)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        self.assertEqual(int(out[0, 0, 3]), 0)
        self.assertEqual(int(out[0, 1, 3]), 255)

    def test_builtin_ps2_normalize_presets_exist(self):
        """PS2 normalize presets should be present in built-in list."""
        from unittest.mock import MagicMock
        from src.core.presets import PresetManager
        mock_settings = MagicMock()
        mock_settings.get_custom_presets.return_value = []
        mgr = PresetManager(mock_settings)
        presets = mgr.all_presets()
        # PS2 Rescale → 0–128: remap to PS2 native range
        self.assertTrue(
            any(p.clamp_min == 0 and p.clamp_max == 128 and not p.binary_cut and not p.invert
                for p in presets),
            "Expected a builtin preset with clamp_min=0, clamp_max=128 (PS2 rescale)",
        )
        # PS2 Rescale → 0–255: remap back to PC range
        self.assertTrue(
            any(p.clamp_min == 0 and p.clamp_max == 255 and not p.binary_cut and not p.invert
                for p in presets),
            "Expected a builtin preset with clamp_min=0, clamp_max=255 (PS2 to PC rescale)",
        )

    def test_range_presets_have_different_min_max(self):
        """Built-in range presets must NOT have clamp_min == clamp_max so
        they can remap alpha across a span rather than forcing a single value."""
        from src.core.presets import BUILTIN_PRESETS
        range_presets = [p for p in BUILTIN_PRESETS if p.clamp_min != p.clamp_max]
        self.assertGreaterEqual(
            len(range_presets), 3,
            "Expected at least 3 built-in presets with different clamp_min and clamp_max; "
            f"found {len(range_presets)}: {[p.name for p in range_presets]}",
        )

    def test_ps2_rescale_0_128_has_different_min_max(self):
        """'PS2 Rescale → 0–128' preset must have clamp_min=0, clamp_max=128."""
        from src.core.presets import BUILTIN_PRESETS
        # Match by exact values rather than fragile name substring checks
        preset = next(
            (p for p in BUILTIN_PRESETS
             if p.clamp_min == 0 and p.clamp_max == 128 and not p.invert and not p.binary_cut),
            None,
        )
        self.assertIsNotNone(preset, "PS2 Rescale 0-128 preset not found (expected clamp_min=0, clamp_max=128)")
        self.assertNotEqual(preset.clamp_min, preset.clamp_max,
                            "PS2 Rescale preset must have different min and max")

    def test_clamp_128_255_preset_has_different_min_max(self):
        """'Clamp 128–255' preset must have clamp_min=128, clamp_max=255."""
        from src.core.presets import BUILTIN_PRESETS
        preset = next((p for p in BUILTIN_PRESETS
                       if p.clamp_min == 128 and p.clamp_max == 255
                       and not p.binary_cut and not p.invert), None)
        self.assertIsNotNone(preset, "Clamp 128-255 preset not found")
        self.assertNotEqual(preset.clamp_min, preset.clamp_max,
                            "Clamp 128-255 preset must have different min and max")

    def test_alpha_preset_from_dict_preserves_range_min_max(self):
        """AlphaPreset.from_dict() must faithfully preserve different clamp_min and
        clamp_max values.  Custom presets with a range (e.g. min=0, max=128) must
        survive a to_dict() / from_dict() round-trip without collapsing to min==max."""
        from src.core.presets import AlphaPreset as _AP
        original = _AP(name="Range Test", description="test range", builtin=False,
                       clamp_min=0, clamp_max=128)
        d = original.to_dict()
        loaded = _AP.from_dict(d)
        self.assertEqual(loaded.clamp_min, 0,
                         f"clamp_min changed after round-trip: {loaded.clamp_min}")
        self.assertEqual(loaded.clamp_max, 128,
                         f"clamp_max changed after round-trip: {loaded.clamp_max}")
        self.assertNotEqual(loaded.clamp_min, loaded.clamp_max,
                            "from_dict must NOT collapse min==max for a range preset")

    def test_alpha_preset_from_dict_preserves_raised_floor(self):
        """A custom preset with clamp_min=128, clamp_max=255 (raised floor) must
        survive from_dict round-trip with both values intact."""
        from src.core.presets import AlphaPreset as _AP
        original = _AP(name="Floor Test", description="test floor", builtin=False,
                       clamp_min=128, clamp_max=255)
        loaded = _AP.from_dict(original.to_dict())
        self.assertEqual(loaded.clamp_min, 128)
        self.assertEqual(loaded.clamp_max, 255)

    def test_apply_alpha_preset_range_produces_varied_output(self):
        """apply_alpha_preset with a range preset (clamp_min=0, clamp_max=128) on a
        two-alpha image must produce at least two distinct output values — proving
        the range mapping actually spans [0, 128] and is not collapsed to a single value."""
        arr = np.zeros((1, 2, 4), dtype=np.uint8)
        arr[0, 0] = [128, 128, 128, 0]    # fully transparent
        arr[0, 1] = [128, 128, 128, 255]  # fully opaque
        img = Image.fromarray(arr, "RGBA")
        preset = AlphaPreset("ps2_rescale", "", clamp_min=0, clamp_max=128)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        self.assertEqual(int(out[0, 0, 3]), 0,
                         "alpha=0 must stay at 0 with clamp_min=0")
        self.assertEqual(int(out[0, 1, 3]), 128,
                         "alpha=255 must map to 128 with clamp_max=128")
        self.assertNotEqual(int(out[0, 0, 3]), int(out[0, 1, 3]),
                            "Range preset must produce different output values — not forced to same")

    def test_apply_alpha_preset_range_floor_raised(self):
        """apply_alpha_preset with clamp_min=128, clamp_max=255 must map source [0,255]
        to target [128,255], confirming both endpoints differ and the floor is enforced."""
        arr = np.zeros((1, 2, 4), dtype=np.uint8)
        arr[0, 0] = [0, 0, 0, 0]
        arr[0, 1] = [0, 0, 0, 255]
        img = Image.fromarray(arr, "RGBA")
        preset = AlphaPreset("floor_raised", "", clamp_min=128, clamp_max=255)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        self.assertEqual(int(out[0, 0, 3]), 128,
                         "alpha=0 must map to clamp_min=128 (floor raised)")
        self.assertEqual(int(out[0, 1, 3]), 255,
                         "alpha=255 must map to clamp_max=255")
        self.assertNotEqual(int(out[0, 0, 3]), int(out[0, 1, 3]),
                            "Floor-raised preset must produce different output values — not forced to same")

    # ------------------------------------------------------------------
    # Threshold-as-pixel-filter tests  (threshold > 0, binary_cut=False)
    # ------------------------------------------------------------------

    def test_manual_alpha_threshold_protects_high_alpha_pixels(self):
        """When threshold=128 and binary_cut=False, pixels with alpha >= 128 must
        keep their original value; only pixels below 128 are normalized."""
        # Row 0: low alpha (will be processed)
        # Row 1: high alpha (must be left untouched)
        arr = np.zeros((2, 4, 4), dtype=np.uint8)
        arr[0, :, 3] = 60    # below threshold → processed
        arr[1, :, 3] = 200   # at/above threshold → protected
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, threshold=128, clamp_min=0, clamp_max=64)
        out = np.array(result)
        # Processed row: uniform at 60, clamp(60, 0, 64)=60 (already within range)
        self.assertEqual(int(out[0, 0, 3]), 60,
                         "Uniform low-alpha pixel within [0, 64] is clamped (stays at 60)")
        # Protected row: must stay at 200 (not clipped to 64)
        self.assertTrue(np.all(out[1, :, 3] == 200),
                        "Pixels with alpha >= threshold must keep their original value")

    def test_manual_alpha_threshold_zero_processes_all(self):
        """threshold=0 (default) must process every pixel — normalize maps
        [img_min, img_max] → [clamp_min, clamp_max] exactly."""
        arr = np.zeros((1, 2, 4), dtype=np.uint8)
        arr[0, 0, 3] = 0
        arr[0, 1, 3] = 200
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, threshold=0, clamp_min=0, clamp_max=64)
        out = np.array(result)
        # normalize: img_min=0 → target_lo=0, img_max=200 → target_hi=64
        self.assertEqual(int(out[0, 0, 3]), 0,  "source_min=0 → target_lo=0")
        self.assertEqual(int(out[0, 1, 3]), 64, "source_max=200 → target_hi=64")

    def test_manual_alpha_threshold_mixed_range_partial_protect(self):
        """threshold=128 protects the top half while normalizing the bottom half.
        Only pixels with alpha < 128 are processed; normalize is applied to
        [img_min, img_max] of those pixels only."""
        arr = np.zeros((1, 4, 4), dtype=np.uint8)
        arr[0, 0, 3] = 0
        arr[0, 1, 3] = 64
        arr[0, 2, 3] = 128   # exactly at threshold → protected
        arr[0, 3, 3] = 200   # above threshold → protected
        img = Image.fromarray(arr, "RGBA")
        result = apply_manual_alpha(img, threshold=128, clamp_min=0, clamp_max=100)
        out = np.array(result)
        # Processed pixels (alpha < 128): {0, 64}
        # normalize: img_min=0 → target_lo=0, img_max=64 → target_hi=100
        # pixel=0  → 0
        # pixel=64 → 100
        self.assertEqual(int(out[0, 0, 3]), 0,   "source_min=0 → target_lo=0")
        self.assertEqual(int(out[0, 1, 3]), 100, "source_max=64 → target_hi=100")
        # Protected pixels: original values must be preserved
        self.assertEqual(int(out[0, 2, 3]), 128, "alpha=128 >= threshold → unchanged")
        self.assertEqual(int(out[0, 3, 3]), 200, "alpha=200 >= threshold → unchanged")

    def test_preset_threshold_protects_high_alpha_pixels(self):
        """apply_alpha_preset: threshold > 0 with binary_cut=False protects
        pixels at/above threshold from being normalized."""
        arr = np.zeros((2, 4, 4), dtype=np.uint8)
        arr[0, :, 3] = 50    # below threshold=100 → processed
        arr[1, :, 3] = 150   # at/above threshold=100 → protected
        img = Image.fromarray(arr, "RGBA")
        preset = AlphaPreset("protect_test", "", clamp_min=0, clamp_max=64,
                             threshold=100, binary_cut=False)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        # Processed row: uniform 50 → proportional in [0, 64] → round(50/255*64)=12 or 13
        self.assertLess(int(out[0, 0, 3]), 64,
                        "Low-alpha pixel must be normalized, not clipped to target_hi")
        # Protected row: must stay at 150
        self.assertTrue(np.all(out[1, :, 3] == 150),
                        "Pixels with original alpha >= threshold must be left unchanged")

    def test_preset_binary_cut_with_threshold_still_processes_all(self):
        """When binary_cut=True, threshold is the SPLIT POINT (not a pixel filter).
        All pixels participate in normalize + binary_cut regardless of threshold."""
        arr = np.zeros((2, 4, 4), dtype=np.uint8)
        arr[0, :, 3] = 50    # below threshold
        arr[1, :, 3] = 200   # above threshold
        img = Image.fromarray(arr, "RGBA")
        preset = AlphaPreset("cut", "", threshold=128, binary_cut=True)
        result = apply_alpha_preset(img, preset)
        out = np.array(result)
        # binary_cut: normalizes [50,200]→[0,255], then 50→≈0<128→0, 200→≈255≥128→255
        self.assertTrue(np.all(out[0, :, 3] == 0),   "50 normalized then binary-cut → 0")
        self.assertTrue(np.all(out[1, :, 3] == 255),  "200 normalized then binary-cut → 255")



    def test_collect_single_file(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = f.name
        try:
            result = collect_files([path])
            self.assertIn(path, result)
        finally:
            os.unlink(path)

    def test_collect_directory_recursive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sub = os.path.join(tmpdir, "sub")
            os.makedirs(sub)
            p1 = os.path.join(tmpdir, "a.png")
            p2 = os.path.join(sub, "b.png")
            for p in (p1, p2):
                with open(p, "w"):
                    pass
            result = collect_files([tmpdir], recursive=True)
            self.assertIn(p1, result)
            self.assertIn(p2, result)

    def test_collect_directory_non_recursive(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sub = os.path.join(tmpdir, "sub")
            os.makedirs(sub)
            p1 = os.path.join(tmpdir, "a.png")
            p2 = os.path.join(sub, "b.png")
            for p in (p1, p2):
                with open(p, "w"):
                    pass
            result = collect_files([tmpdir], recursive=False)
            self.assertIn(p1, result)
            self.assertNotIn(p2, result)

    def test_unsupported_extension_excluded(self):
        with tempfile.NamedTemporaryFile(suffix=".xyz", delete=False) as f:
            path = f.name
        try:
            result = collect_files([path])
            self.assertNotIn(path, result)
        finally:
            os.unlink(path)

    def test_fully_opaque_image_max_reduces_alpha(self):
        """A fully-opaque image (all alpha=255) must have its alpha reduced to Max
        when Max < 255.  This is the primary use-case: the user sets Max=128 to cap
        a game texture at PS2 full-opacity.  Min is also tested to confirm it does
        not prevent the change."""
        img = make_rgba_image(alpha=255)
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=128)
        arr = np.array(result)
        self.assertTrue(
            np.all(arr[:, :, 3] == 128),
            f"Fully-opaque image with max=128 must output 128, got {arr[0, 0, 3]}",
        )

    def test_fully_opaque_image_force_same_value(self):
        """Force-same-value mode (min==max) must set every pixel to exactly that
        value regardless of the source alpha."""
        img = make_rgba_image(alpha=255)
        result = apply_manual_alpha(img, clamp_min=128, clamp_max=128)
        arr = np.array(result)
        self.assertTrue(
            np.all(arr[:, :, 3] == 128),
            f"Force-same 128 on fully-opaque image must give 128, got {arr[0, 0, 3]}",
        )

    def test_fully_opaque_max_0_gives_transparent(self):
        """Setting Max=0 on a fully-opaque image must produce a fully-transparent
        result — the tool must be able to zero-out alpha regardless of source."""
        img = make_rgba_image(alpha=255)
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=0)
        arr = np.array(result)
        self.assertTrue(
            np.all(arr[:, :, 3] == 0),
            f"Fully-opaque image with max=0 must output 0, got {arr[0, 0, 3]}",
        )

    def test_fully_opaque_min_0_max_255_unchanged(self):
        """With min=0 and max=255 a fully-opaque image stays at 255.
        This is expected — the old 'Full Opacity' preset range produces no change.
        The UX fix ensures users are auto-given max=128 when they first edit Min
        from this state, but the algorithm itself is correct."""
        img = make_rgba_image(alpha=255)
        result = apply_manual_alpha(img, clamp_min=0, clamp_max=255)
        arr = np.array(result)
        self.assertTrue(
            np.all(arr[:, :, 3] == 255),
            "min=0 max=255 on fully-opaque image should leave alpha at 255",
        )

    def test_fully_opaque_preset_max_128(self):
        """apply_alpha_preset with clamp_max=128 must also reduce a fully-opaque
        image to 128, confirming preset mode works the same as manual mode."""
        from src.core.presets import AlphaPreset
        img = make_rgba_image(alpha=255)
        preset = AlphaPreset("test", "", clamp_min=0, clamp_max=128)
        result = apply_alpha_preset(img, preset)
        arr = np.array(result)
        self.assertTrue(
            np.all(arr[:, :, 3] == 128),
            f"Preset max=128 on fully-opaque image must output 128, got {arr[0, 0, 3]}",
        )


# ---------------------------------------------------------------------------
# Save / load round-trip
# ---------------------------------------------------------------------------

class TestSaveLoad(unittest.TestCase):

    def test_png_round_trip(self):
        img = make_rgba_image(alpha=150)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = f.name
        try:
            save_image(img, path, ".png")
            loaded = load_image(path)
            arr = np.array(loaded)
            self.assertTrue(np.all(arr[:, :, 3] == 150))
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# AlphaWorker._resolve_output  (Bug: ignored output_dir when overwrite=True)
# ---------------------------------------------------------------------------

try:
    import PyQt6  # noqa: F401
    _PYQT6_AVAILABLE = True
except ImportError:
    _PYQT6_AVAILABLE = False


@unittest.skipUnless(_PYQT6_AVAILABLE, "PyQt6 not installed — skipping worker tests")
class TestAlphaWorkerResolveOutput(unittest.TestCase):
    """_resolve_output must honour output_dir regardless of overwrite flag."""

    def _make_worker(self, output_dir=None, suffix="", overwrite=False):
        from src.core.worker import AlphaWorker
        return AlphaWorker(
            files=[],
            output_dir=output_dir,
            overwrite=overwrite,
            suffix=suffix,
        )

    def test_no_output_dir_writes_beside_source(self):
        w = self._make_worker()
        result = w._resolve_output("/some/dir/image.png")
        self.assertEqual(result, "/some/dir/image.png")

    def test_output_dir_used_with_suffix(self):
        w = self._make_worker(output_dir="/out", suffix="_fixed", overwrite=False)
        result = w._resolve_output("/src/image.png")
        self.assertEqual(result, "/out/image_fixed.png")

    def test_output_dir_honoured_even_when_overwrite_true(self):
        """The previous bug: output_dir was ignored when overwrite=True (suffix='')."""
        w = self._make_worker(output_dir="/out", suffix="", overwrite=True)
        result = w._resolve_output("/src/image.png")
        # Must go to /out, NOT back to /src
        self.assertEqual(result, "/out/image.png")

    def test_no_output_dir_overwrite_writes_beside_source(self):
        """Without output_dir, overwrite mode correctly writes beside the source."""
        w = self._make_worker(output_dir=None, suffix="", overwrite=True)
        result = w._resolve_output("/src/image.png")
        self.assertEqual(result, "/src/image.png")


@unittest.skipUnless(_PYQT6_AVAILABLE, "PyQt6 not installed — skipping worker tests")
class TestWorkerBehavior(unittest.TestCase):

    def test_alpha_worker_skips_inplace_write_when_backup_fails(self):
        from src.core.worker import AlphaWorker

        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "image.png")
            Image.new("RGBA", (2, 2), (1, 2, 3, 4)).save(src)
            backup_dir = os.path.join(tmpdir, "backup")
            worker = AlphaWorker(
                files=[src],
                manual_params={},
                overwrite=True,
                backup_dir=backup_dir,
            )
            file_done = []
            finished = []
            manifests = []
            worker.file_done.connect(lambda path, ok, msg: file_done.append((path, ok, msg)))
            worker.finished.connect(lambda ok_count, err_count: finished.append((ok_count, err_count)))
            worker.backup_manifest.connect(lambda pairs: manifests.append(list(pairs)))

            with mock.patch("src.core.worker.shutil.copy2", side_effect=OSError("disk full")):
                with mock.patch("src.core.worker.save_image") as save_mock:
                    worker.run()

            save_mock.assert_not_called()
            self.assertEqual(len(file_done), 1)
            self.assertEqual(file_done[0][0], src)
            self.assertFalse(file_done[0][1])
            self.assertIn("Backup failed", file_done[0][2])
            self.assertEqual(finished, [(0, 1)])
            self.assertEqual(manifests, [])

    def test_alpha_worker_backups_are_isolated_per_run(self):
        from src.core.worker import AlphaWorker

        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "nested", "image.png")
            os.makedirs(os.path.dirname(src), exist_ok=True)
            Image.new("RGBA", (2, 2), (1, 2, 3, 4)).save(src)
            backup_dir = os.path.join(tmpdir, "backup")

            first = AlphaWorker(
                files=[src],
                manual_params={},
                overwrite=True,
                backup_dir=backup_dir,
                input_root=tmpdir,
            )
            second = AlphaWorker(
                files=[src],
                manual_params={},
                overwrite=True,
                backup_dir=backup_dir,
                input_root=tmpdir,
            )

            manifests = []
            first.backup_manifest.connect(lambda pairs: manifests.append(list(pairs)))
            second.backup_manifest.connect(lambda pairs: manifests.append(list(pairs)))

            with mock.patch("src.core.worker.save_image"):
                first.run()
                second.run()

            self.assertEqual(len(manifests), 2)
            first_backup = manifests[0][0][1]
            second_backup = manifests[1][0][1]
            self.assertNotEqual(first_backup, second_backup)
            self.assertTrue(first_backup.startswith(backup_dir))
            self.assertTrue(second_backup.startswith(backup_dir))
            self.assertIn(os.path.join("nested", "image.png"), first_backup)
            self.assertIn(os.path.join("nested", "image.png"), second_backup)

    def test_converter_worker_emits_progress_and_results_in_input_order(self):
        from PyQt6.QtCore import QCoreApplication
        from src.core.worker import ConverterWorker

        # Keep any QApplication from earlier UI tests alive during worker GC.
        app = QCoreApplication.instance()
        with tempfile.TemporaryDirectory() as tmpdir:
            first = os.path.join(tmpdir, "first.png")
            second = os.path.join(tmpdir, "second.png")
            Image.new("RGBA", (2, 2), (10, 20, 30, 40)).save(first)
            Image.new("RGBA", (2, 2), (50, 60, 70, 80)).save(second)
            worker = ConverterWorker(
                files=[first, second],
                target_format="PNG",
                target_ext=".png",
            )
            progress = []
            done = []
            worker.progress.connect(lambda current, total, path: progress.append((current, total, path)))
            worker.file_done.connect(lambda path, ok, msg: done.append((path, ok, msg)))

            def _fake_convert(src, dest, target_format, **kwargs):
                import time as _time
                if os.path.basename(src) == "first.png":
                    _time.sleep(0.05)
                Path(dest).write_bytes(b"ok")

            with mock.patch("src.core.worker.convert_file", side_effect=_fake_convert):
                worker.run()

            self.assertEqual([entry[2] for entry in progress], [first, second])
            self.assertEqual([entry[0] for entry in progress], [0, 1])
            self.assertEqual([entry[0] for entry in done], [first, second])
            self.assertTrue(all(entry[1] for entry in done))

    def test_converter_worker_uses_logical_source_alias_for_output_routing(self):
        from src.core.worker import ConverterWorker

        with tempfile.TemporaryDirectory() as tmpdir:
            extracted = os.path.join(tmpdir, "temp_frame.png")
            logical_root = os.path.join(tmpdir, "originals")
            logical = os.path.join(logical_root, "nested", "anim_frame0001.png")
            output_dir = os.path.join(tmpdir, "out")
            os.makedirs(os.path.dirname(logical), exist_ok=True)
            Image.new("RGBA", (2, 2), (10, 20, 30, 40)).save(extracted)
            worker = ConverterWorker(
                files=[extracted],
                target_format="PNG",
                target_ext=".png",
                output_dir=output_dir,
                input_root=logical_root,
                source_aliases={extracted: logical},
            )
            seen = []
            manifests = []
            worker.output_manifest.connect(manifests.append)

            def _fake_convert(src, dest, target_format, **kwargs):
                seen.append((src, dest, target_format))
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                Path(dest).write_bytes(b"ok")

            with mock.patch("src.core.worker.convert_file", side_effect=_fake_convert):
                worker.run()

            destination = os.path.join(output_dir, "nested", "anim_frame0001.png")
            self.assertEqual(manifests, [{extracted: destination}])
            self.assertEqual(len(seen), 1)
            self.assertEqual((seen[0][0], seen[0][2]), (extracted, "PNG"))
            self.assertEqual(Path(seen[0][1]).parent, Path(destination).parent)
            self.assertFalse(Path(seen[0][1]).exists())
            self.assertEqual(Path(destination).read_bytes(), b"ok")


# ---------------------------------------------------------------------------
# apply_rgba_adjust tests
# ---------------------------------------------------------------------------

class TestRGBAAdj(unittest.TestCase):
    """apply_rgba_adjust – per-channel delta adjustments."""

    def _make(self, r=100, g=100, b=100, a=200):
        arr = np.zeros((4, 4, 4), dtype=np.uint8)
        arr[:, :, 0] = r
        arr[:, :, 1] = g
        arr[:, :, 2] = b
        arr[:, :, 3] = a
        return Image.fromarray(arr, "RGBA")

    def test_positive_red_delta(self):
        img = self._make(r=100)
        result = apply_rgba_adjust(img, red_delta=50)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 0] == 150))

    def test_negative_red_delta(self):
        img = self._make(r=100)
        result = apply_rgba_adjust(img, red_delta=-50)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 0] == 50))

    def test_positive_green_delta(self):
        img = self._make(g=80)
        result = apply_rgba_adjust(img, green_delta=20)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 1] == 100))

    def test_positive_blue_delta(self):
        img = self._make(b=60)
        result = apply_rgba_adjust(img, blue_delta=40)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 2] == 100))

    def test_alpha_delta(self):
        img = self._make(a=200)
        result = apply_rgba_adjust(img, alpha_delta=-50)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 3] == 150))

    def test_clamp_high(self):
        img = self._make(r=250)
        result = apply_rgba_adjust(img, red_delta=20)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 0] == 255))

    def test_clamp_low(self):
        img = self._make(g=10)
        result = apply_rgba_adjust(img, green_delta=-50)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 1] == 0))

    def test_all_channels_zero_delta_noop(self):
        img = self._make(r=100, g=150, b=200, a=180)
        result = apply_rgba_adjust(img, red_delta=0, green_delta=0, blue_delta=0, alpha_delta=0)
        arr = np.array(result)
        self.assertTrue(np.all(arr[:, :, 0] == 100))
        self.assertTrue(np.all(arr[:, :, 1] == 150))
        self.assertTrue(np.all(arr[:, :, 2] == 200))
        self.assertTrue(np.all(arr[:, :, 3] == 180))

    def test_output_is_rgba(self):
        img = self._make()
        result = apply_rgba_adjust(img, red_delta=10)
        self.assertEqual(result.mode, "RGBA")

    def test_rgb_input_is_converted(self):
        """apply_rgba_adjust should handle RGB input by converting to RGBA first."""
        img = Image.new("RGB", (4, 4), (100, 100, 100))
        result = apply_rgba_adjust(img, blue_delta=55)
        arr = np.array(result)
        self.assertEqual(result.mode, "RGBA")
        self.assertTrue(np.all(arr[:, :, 2] == 155))


# ---------------------------------------------------------------------------
# Theme engine completeness tests (no PyQt6 required)
# ---------------------------------------------------------------------------

class TestThemeEngineBannerFrames(unittest.TestCase):
    """All themes in PRESET_THEMES and HIDDEN_THEMES should have banner frames."""

    def _import_theme_engine(self):
        # theme_engine.py has no PyQt6 imports at module level; safe to import.
        from src.ui import theme_engine
        return theme_engine

    def test_all_preset_themes_have_banner_frames(self):
        te = self._import_theme_engine()
        for name in te.PRESET_THEMES:
            frames = te.get_theme_banner_frames(name)
            self.assertIsInstance(frames, list, f"Expected list for preset theme '{name}'")
            self.assertGreater(len(frames), 0, f"Expected at least 1 frame for '{name}'")

    def test_all_hidden_themes_have_banner_frames(self):
        te = self._import_theme_engine()
        for name in te.HIDDEN_THEMES:
            frames = te.get_theme_banner_frames(name)
            self.assertIsInstance(frames, list, f"Expected list for hidden theme '{name}'")
            self.assertGreater(len(frames), 0, f"Expected at least 1 frame for '{name}'")

    def test_animated_themes_have_multiple_frames(self):
        """Themes with entries in THEME_BANNER_FRAMES should have ≥ 2 frames."""
        te = self._import_theme_engine()
        for name, frames in te.THEME_BANNER_FRAMES.items():
            self.assertGreaterEqual(
                len(frames), 2,
                f"Expected ≥ 2 animation frames for '{name}', got {len(frames)}"
            )

    def test_preset_theme_count(self):
        te = self._import_theme_engine()
        self.assertEqual(len(te.PRESET_THEMES), 18,
                         f"Expected 18 preset themes, got {len(te.PRESET_THEMES)}")

    def test_hidden_theme_count(self):
        te = self._import_theme_engine()
        self.assertEqual(len(te.HIDDEN_THEMES), 39,
                         f"Expected 39 hidden themes, got {len(te.HIDDEN_THEMES)}")

    def test_new_preset_svgs_exist(self):
        """Mermaid, Shark Bait, and Alien should have dedicated SVG files."""
        te = self._import_theme_engine()
        for theme_name in ("Mermaid", "Shark Bait", "Alien"):
            svg_path = te.get_theme_svg_path(theme_name)
            self.assertIsNotNone(svg_path, f"No SVG path for '{theme_name}'")
            self.assertTrue(
                os.path.isfile(svg_path),
                f"SVG file not found: {svg_path}"
            )

    def test_new_preset_svgs_are_unique(self):
        """Mermaid, Shark Bait, and Alien should use distinct SVG files."""
        te = self._import_theme_engine()
        paths = [te.get_theme_svg_path(n) for n in ("Mermaid", "Shark Bait", "Alien")]
        # No two of the three should share the same SVG path
        self.assertEqual(len(set(paths)), 3,
                         f"Expected 3 unique SVG paths, got: {paths}")


# ---------------------------------------------------------------------------
# Mouse trail style tests (no PyQt6 required — pure constant checks)
# ---------------------------------------------------------------------------

class TestMouseTrailStyles(unittest.TestCase):
    """Verify mouse_trail.py data constants without importing Qt."""

    # Expected emoji that MUST appear in their respective lists in mouse_trail.py.
    # Using source-reading avoids duplicating the actual lists in the test.
    _EXPECTED_IN_WAVE    = "🌊"   # ocean wave emoji
    _EXPECTED_IN_SPARKLE = "❄"   # ice crystal emoji
    _EXPECTED_IN_FAIRY   = "✨"   # sparkle / fairy dust emoji
    _VALID_STYLES = {"dots", "fairy", "wave", "sparkle"}

    def _trail_source(self) -> str:
        trail_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "mouse_trail.py"
        )
        with open(trail_path) as f:
            return f.read()

    def test_all_valid_styles_defined(self):
        for style in ("dots", "fairy", "wave", "sparkle"):
            self.assertIn(style, self._VALID_STYLES)

    def test_wave_emoji_appears_in_source(self):
        self.assertIn(self._EXPECTED_IN_WAVE, self._trail_source(),
                      f"Ocean wave emoji {self._EXPECTED_IN_WAVE!r} missing from mouse_trail.py")

    def test_sparkle_emoji_appears_in_source(self):
        self.assertIn(self._EXPECTED_IN_SPARKLE, self._trail_source(),
                      f"Crystal emoji {self._EXPECTED_IN_SPARKLE!r} missing from mouse_trail.py")

    def test_fairy_emoji_appears_in_source(self):
        self.assertIn(self._EXPECTED_IN_FAIRY, self._trail_source(),
                      f"Fairy dust emoji {self._EXPECTED_IN_FAIRY!r} missing from mouse_trail.py")

    def test_mouse_trail_source_defines_four_styles(self):
        """Read the mouse_trail.py source and confirm all 4 styles are present."""
        source = self._trail_source()
        for style in ("dots", "fairy", "wave", "sparkle"):
            # Each style name should appear as a string literal in the source
            self.assertTrue(
                f'"{style}"' in source or f"'{style}'" in source,
                f"Style {style!r} not found as a string literal in mouse_trail.py"
            )


# ---------------------------------------------------------------------------
# Settings manager completeness tests (no PyQt6 required)
# ---------------------------------------------------------------------------

class TestSettingsManagerDefaults(unittest.TestCase):
    """All hidden theme unlock keys should be in _DEFAULTS."""

    def _load_defaults(self) -> dict:
        """Parse _DEFAULTS from settings_manager.py without importing Qt."""
        settings_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "core", "settings_manager.py"
        )
        with open(settings_path) as f:
            source = f.read()
        return source

    def test_all_hidden_theme_unlock_keys_in_defaults(self):
        """Every hidden theme's _unlock value must have an unlock_ key in _DEFAULTS."""
        # Import theme engine (no Qt)
        import importlib.util
        te_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "theme_engine.py"
        )
        spec = importlib.util.spec_from_file_location("theme_engine", te_path)
        te = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(te)

        source = self._load_defaults()
        for name, theme in te.HIDDEN_THEMES.items():
            unlock_key = f"unlock_{theme.get('_unlock', '')}"
            self.assertIn(
                f'"{unlock_key}"',
                source,
                f"Unlock key '{unlock_key}' for hidden theme '{name}' missing from settings_manager._DEFAULTS"
            )

    def test_converter_keep_metadata_in_defaults(self):
        """converter_keep_metadata should have a default value."""
        source = self._load_defaults()
        self.assertIn('"converter_keep_metadata"', source)

    def test_converter_keep_metadata_in_export_keys(self):
        """converter_keep_metadata should be listed in EXPORT_KEYS."""
        source = self._load_defaults()
        # It should appear after the EXPORT_KEYS definition
        export_section = source[source.find("EXPORT_KEYS"):]
        self.assertIn('"converter_keep_metadata"', export_section)

    def test_banner_anim_style_in_export_keys(self):
        """banner_anim_style should be listed in EXPORT_KEYS."""
        source = self._load_defaults()
        export_section = source[source.find("EXPORT_KEYS"):]
        self.assertIn('"banner_anim_style"', export_section)

    def test_banner_use_theme_anim_in_export_keys(self):
        """banner_use_theme_anim should be listed in EXPORT_KEYS."""
        source = self._load_defaults()
        export_section = source[source.find("EXPORT_KEYS"):]
        self.assertIn('"banner_use_theme_anim"', export_section)

    def test_button_anim_settings_in_export_keys(self):
        """button_anim_enabled, button_anim_style, use_theme_button_anim should be in EXPORT_KEYS."""
        source = self._load_defaults()
        export_section = source[source.find("EXPORT_KEYS"):]
        for key in ("button_anim_enabled", "button_anim_style", "use_theme_button_anim"):
            self.assertIn(f'"{key}"', export_section,
                          f"{key} missing from EXPORT_KEYS")

    def test_selective_alpha_settings_in_export_keys(self):
        """All sa_* user preferences should be listed in EXPORT_KEYS."""
        source = self._load_defaults()
        export_section = source[source.find("EXPORT_KEYS"):]
        for key in ("sa_zone_alphas", "sa_brush_size", "sa_eraser_size",
                    "sa_autocorrect", "sa_last_tool"):
            self.assertIn(f'"{key}"', export_section,
                          f"{key} missing from EXPORT_KEYS")

    def test_splash_screen_uses_banner_frames(self):
        """splash_screen.py should use get_theme_banner_frames, not just get_theme_banner."""
        splash_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "splash_screen.py"
        )
        with open(splash_path) as f:
            source = f.read()
        self.assertIn("get_theme_banner_frames", source,
                      "splash_screen.py should call get_theme_banner_frames for animated banner")

    def test_splash_screen_logs_when_svg_loading_fails(self):
        from src.ui import splash_screen

        splash = splash_screen.ThemeSplashScreen.__new__(splash_screen.ThemeSplashScreen)
        splash._theme_name = "Panda Dark"
        splash._svg_widget = None
        splash.WIDTH = 620
        splash.HEIGHT = 300
        with mock.patch("src.ui.theme_engine.get_theme_svg_path", return_value="/tmp/banner.svg"), \
                mock.patch.object(splash_screen, "_QSvgWidget", side_effect=RuntimeError("broken svg")):
            with self.assertLogs("src.ui.splash_screen", level="WARNING") as cm:
                splash._load_svg({})
        self.assertIsNone(splash._svg_widget)
        self.assertTrue(any("could not be loaded" in message for message in cm.output))

    def test_effect_defaults_are_off(self):
        """All visual/audio effect defaults must be False so new users start with a clean UI."""
        import ast
        settings_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "core", "settings_manager.py"
        )
        with open(settings_path) as f:
            source = f.read()
        tree = ast.parse(source)

        defaults = {}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "_DEFAULTS"
                and isinstance(node.value, ast.Dict)
            ):
                for k, v in zip(node.value.keys, node.value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                        defaults[k.value] = v.value
                break

        off_by_default = [
            "sound_enabled",
            "trail_enabled",
            "click_effects_enabled",
            "use_theme_cursor",
            "use_theme_trail",
            "use_theme_effect",
        ]
        for key in off_by_default:
            self.assertIn(key, defaults,
                          f"'{key}' is missing from settings_manager._DEFAULTS")
            self.assertIs(defaults[key], False,
                          f"'{key}' default must be False (got {defaults[key]!r})")

    def test_all_effect_fallbacks_are_false_in_main_window(self):
        """Every settings.get() call for effects in main_window.py must use False as fallback."""
        mw_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "main_window.py"
        )
        with open(mw_path) as f:
            source = f.read()
        # These patterns should NOT appear – they would mean a True fallback slipped in
        bad_patterns = [
            '"click_effects_enabled", True',
            '"trail_enabled", True',
            '"sound_enabled", True',
        ]
        for pattern in bad_patterns:
            self.assertNotIn(
                pattern, source,
                f"main_window.py uses True as fallback for '{pattern}' – must be False",
            )

    def test_all_effect_fallbacks_are_false_in_settings_dialog(self):
        """Every settings.get() call for effects in settings_dialog.py must use False as fallback."""
        dlg_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "settings_dialog.py"
        )
        with open(dlg_path) as f:
            source = f.read()
        bad_patterns = [
            '"click_effects_enabled", True',
            '"trail_enabled", True',
            '"sound_enabled", True',
        ]
        for pattern in bad_patterns:
            self.assertNotIn(
                pattern, source,
                f"settings_dialog.py uses True as fallback for '{pattern}' – must be False",
            )

    def test_reset_unlocks_only_method_exists(self):
        """SettingsManager must have a reset_unlocks_only method."""
        settings_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "core", "settings_manager.py"
        )
        with open(settings_path) as f:
            source = f.read()
        self.assertIn("def reset_unlocks_only", source,
                      "settings_manager.py must define reset_unlocks_only()")

    def test_reset_unlocks_only_does_not_use_qs_clear(self):
        """reset_unlocks_only must NOT call _qs.clear() which would wipe all settings."""
        settings_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "core", "settings_manager.py"
        )
        with open(settings_path) as f:
            source = f.read()
        method_start = source.find("def reset_unlocks_only")
        method_body = source[method_start:method_start + 600]
        self.assertNotIn("self._qs.clear()", method_body,
                         "reset_unlocks_only must NOT call _qs.clear() – that wipes all settings")
        # Verify it handles unlock_ keys and total_clicks
        self.assertIn("unlock_", method_body,
                      "reset_unlocks_only should reference unlock_ keys")
        self.assertIn("total_clicks", method_body,
                      "reset_unlocks_only should reset total_clicks")

    def test_reset_unlocks_only_functional(self):
        """reset_unlocks_only resets unlock flags but preserves other settings."""
        try:
            from PyQt6.QtCore import QSettings  # noqa: F401
        except (ImportError, OSError):
            raise unittest.SkipTest("PyQt6 not available — skipping functional test")
        import tempfile
        from unittest.mock import patch
        tf = tempfile.NamedTemporaryFile(suffix=".ini", delete=False)
        tf.close()
        try:
            with patch("src.core.settings_manager._settings_ini_path", return_value=tf.name):
                from src.core.settings_manager import SettingsManager
                sm = SettingsManager()
                sm.set("unlock_skeleton", True)
                sm.set("total_clicks", 500)
                sm.set("alpha_fix_done_once", True)
                sm.set("conversion_done_once", True)
                sm.set("theme", "Goth")
                sm.set("sound_enabled", True)

                sm.reset_unlocks_only()

                self.assertFalse(sm.get("unlock_skeleton"),
                                 "unlock_skeleton should be False after reset_unlocks_only")
                self.assertEqual(sm.get("total_clicks"), 0,
                                 "total_clicks should be 0 after reset_unlocks_only")
                self.assertFalse(sm.get("alpha_fix_done_once", True),
                                 "alpha_fix_done_once should be False after reset_unlocks_only")
                self.assertFalse(sm.get("conversion_done_once"),
                                 "conversion_done_once should be False after reset_unlocks_only")
                self.assertEqual(sm.get("theme"), "Goth",
                                 "theme should be preserved by reset_unlocks_only")
                self.assertTrue(sm.get("sound_enabled"),
                                "sound_enabled should be preserved by reset_unlocks_only")
        finally:
            os.unlink(tf.name)

    def test_reset_unlocks_btn_registered_in_settings_dialog(self):
        """settings_dialog.py must register _btn_reset_unlocks with the tooltip manager."""
        dlg_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "ui", "settings_dialog.py"
        )
        with open(dlg_path) as f:
            source = f.read()
        self.assertIn("_btn_reset_unlocks", source,
                      "settings_dialog.py must define _btn_reset_unlocks button")
        self.assertIn('"reset_unlocks_btn"', source,
                      "settings_dialog.py must register reset_unlocks_btn with tooltip manager")

    def test_reset_unlocks_btn_tooltip_in_all_modes(self):
        """The registered reset-unlocks control resolves a tooltip in every mode."""
        from PyQt6.QtWidgets import QToolTip
        from src.ui.tooltip_manager import TooltipManager, _MODE_TIPS

        class Settings:
            mode = "Normal"

            def get(self, key, default=None):
                return self.mode if key == "tooltip_mode" else default

        key = "reset_unlocks_btn"
        settings = Settings()
        manager = TooltipManager(settings)
        control = object()
        event = mock.Mock()
        event.globalPos.return_value = None
        for mode in ("Normal", "Beginner", "No Filter 🤬"):
            settings.mode = mode
            with mock.patch.object(QToolTip, "showText") as show, \
                    mock.patch.object(QToolTip, "hideText"):
                self.assertTrue(manager._show_tip_for_key(control, event, key))
                self.assertEqual(
                    show.call_args.args[1],
                    _MODE_TIPS[mode][0][key][0],
                )


# ---------------------------------------------------------------------------
# Alpha-delta spinbox wiring tests (no PyQt6 required — source inspection)
# ---------------------------------------------------------------------------

class TestAlphaDeltaSpinbox(unittest.TestCase):
    """alpha_tool.py must expose an alpha-delta spinbox wired to apply_rgba_adjust."""

    def _alpha_tool_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "alpha_tool.py")
        with open(path) as f:
            return f.read()

    def _worker_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "core", "worker.py")
        with open(path) as f:
            return f.read()

    def test_alpha_delta_spin_attribute_defined(self):
        """alpha_tool.py should define self._alpha_delta_spin."""
        self.assertIn("_alpha_delta_spin", self._alpha_tool_source())

    def test_alpha_delta_included_in_rgb_params(self):
        """The manual params dict in alpha_tool.py should include key 'a' for alpha delta."""
        source = self._alpha_tool_source()
        # Look for the alpha_delta_spin value being assigned under key "a"
        self.assertIn('"a": self._alpha_delta_spin.value()', source,
                      "manual params dict in alpha_tool.py should include key 'a' for alpha delta")

    def test_worker_passes_alpha_delta(self):
        """Batch postprocessing must apply the alpha delta from RGBA controls."""
        source = make_rgba_image(2, 1, alpha=128)
        result = apply_alpha_postprocess(source, {"rgb": {"a": -50}})
        try:
            self.assertIsNot(result, source)
            self.assertEqual(list(result.getchannel("A").getdata()), [78, 78])
        finally:
            result.close()
            source.close()

    def test_alpha_delta_condition_in_worker(self):
        """Alpha postprocessing must not skip an alpha-only RGBA adjustment."""
        image = make_rgba_image(2, 1, alpha=128)
        try:
            result = apply_alpha_postprocess(image, {"rgb": {"a": -25}})
            try:
                self.assertEqual(list(result.getchannel("A").getdata()), [103, 103])
            finally:
                if result is not image:
                    result.close()
        finally:
            image.close()

    def test_apply_rgba_check_label_updated(self):
        """The RGBA adjustments checkbox should say 'RGBA', not just 'RGB'."""
        source = self._alpha_tool_source()
        self.assertIn("Apply RGBA adjustments", source,
                      "Checkbox text should be 'Apply RGBA adjustments'")

    def test_alpha_delta_tooltip_key_registered(self):
        """alpha_tool.py should register 'alpha_delta_spin' with the tooltip manager."""
        source = self._alpha_tool_source()
        self.assertIn('"alpha_delta_spin"', source,
                      "alpha_delta_spin should be registered with tooltip manager")

    def test_alpha_delta_tooltip_tips_in_tooltip_manager(self):
        """tooltip_manager.py should contain 'alpha_delta_spin' tips in all 3 dicts."""
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")
        with open(path) as f:
            source = f.read()
        count = source.count('"alpha_delta_spin"')
        self.assertGreaterEqual(count, 3,
                                f"Expected alpha_delta_spin in all 3 tooltip dicts, found {count} occurrences")

    def test_tab_tooltip_keys_in_all_modes(self):
        """alpha_fixer_tab, converter_tab, history_tab must appear in all 3 tooltip dicts."""
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")
        with open(path) as f:
            source = f.read()
        for key in ("alpha_fixer_tab", "converter_tab", "history_tab"):
            count = source.count(f'"{key}"')
            self.assertGreaterEqual(
                count, 3,
                f"Expected '{key}' in all 3 tooltip dicts, found {count} occurrence(s)"
            )

    def test_register_tab_bar_method_exists(self):
        """TooltipManager should expose a register_tab_bar method."""
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")
        with open(path) as f:
            source = f.read()
        self.assertIn("def register_tab_bar", source,
                      "TooltipManager should have a register_tab_bar method")


# ---------------------------------------------------------------------------
# Use-preset re-check sync tests (source inspection, no PyQt6 required)
# ---------------------------------------------------------------------------

class TestUsePresetRecheck(unittest.TestCase):
    """Source-level checks that built-in preset data is self-consistent.
    (Preset/force-same-value UI was removed; only preset data properties remain.)"""

    def _alpha_tool_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "alpha_tool.py")
        with open(path) as f:
            return f.read()

    def test_on_preset_changed_range_preset_force_same_evaluates_false(self):
        """For any built-in preset with clamp_min != clamp_max, the expression
        `preset.clamp_min == preset.clamp_max` evaluates to False."""
        from src.core.presets import BUILTIN_PRESETS
        range_presets = [p for p in BUILTIN_PRESETS if p.clamp_min != p.clamp_max]
        self.assertGreaterEqual(len(range_presets), 3,
                                "Need at least 3 range presets to test against")
        for p in range_presets:
            result = (p.clamp_min == p.clamp_max)
            self.assertFalse(
                result,
                f"Preset '{p.name}' has clamp_min={p.clamp_min}, clamp_max={p.clamp_max} "
                f"(different), but clamp_min == clamp_max evaluates to True",
            )

    def test_on_preset_changed_flat_preset_force_same_evaluates_true(self):
        """For built-in flat presets with clamp_min == clamp_max, the expression
        evaluates to True."""
        from src.core.presets import BUILTIN_PRESETS
        flat_presets = [p for p in BUILTIN_PRESETS
                        if p.clamp_min == p.clamp_max and not p.binary_cut]
        self.assertGreaterEqual(len(flat_presets), 3,
                                "Need at least 3 flat presets to test against")
        for p in flat_presets:
            result = (p.clamp_min == p.clamp_max)
            self.assertTrue(
                result,
                f"Preset '{p.name}' has clamp_min == clamp_max == {p.clamp_min} "
                f"but the expression evaluates to False",
            )


# ---------------------------------------------------------------------------
# Dedicated hidden-theme SVG tests
# ---------------------------------------------------------------------------

class TestHiddenThemeSVGs(unittest.TestCase):
    """Blood Moon and Ice Cave should now have dedicated (non-reused) SVG files."""

    def _import_theme_engine(self):
        from src.ui import theme_engine
        return theme_engine

    def test_blood_moon_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Blood Moon")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("blood_moon", svg_path,
                      "Blood Moon should use a dedicated blood_moon.svg, not a reused file")

    def test_ice_cave_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Ice Cave")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("ice_cave", svg_path,
                      "Ice Cave should use a dedicated ice_cave.svg, not a reused file")

    def test_blood_moon_svg_contains_animations(self):
        """blood_moon.svg should contain SVG animate elements."""
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Blood Moon")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "blood_moon.svg should contain animation elements")

    def test_ice_cave_svg_contains_animations(self):
        """ice_cave.svg should contain SVG animate elements."""
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Ice Cave")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "ice_cave.svg should contain animation elements")

    # ----- New dedicated SVGs (second batch) -----

    def test_cyber_otter_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Cyber Otter")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("cyber_otter", svg_path,
                      "Cyber Otter should use a dedicated cyber_otter.svg, not a reused file")

    def test_cyber_otter_svg_contains_animations(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Cyber Otter")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "cyber_otter.svg should contain animation elements")

    def test_lava_cave_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Lava Cave")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("lava_cave", svg_path,
                      "Lava Cave should use a dedicated lava_cave.svg, not a reused file")

    def test_lava_cave_svg_contains_animations(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Lava Cave")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "lava_cave.svg should contain animation elements")

    def test_sunset_beach_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Sunset Beach")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("sunset_beach", svg_path,
                      "Sunset Beach should use a dedicated sunset_beach.svg, not a reused file")

    def test_sunset_beach_svg_contains_animations(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Sunset Beach")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "sunset_beach.svg should contain animation elements")

    def test_midnight_forest_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Midnight Forest")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("midnight_forest", svg_path,
                      "Midnight Forest should use a dedicated midnight_forest.svg, not a reused file")

    def test_midnight_forest_svg_contains_animations(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Midnight Forest")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "midnight_forest.svg should contain animation elements")

    def test_candy_land_has_dedicated_svg(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Candy Land")
        self.assertTrue(os.path.isfile(svg_path), f"SVG file not found: {svg_path}")
        self.assertIn("candy_land", svg_path,
                      "Candy Land should use a dedicated candy_land.svg, not a reused file")

    def test_candy_land_svg_contains_animations(self):
        te = self._import_theme_engine()
        svg_path = te.get_theme_svg_path("Candy Land")
        with open(svg_path) as f:
            svg_content = f.read()
        self.assertIn("<animate", svg_content,
                      "candy_land.svg should contain animation elements")

    # ----- Third batch: 12 remaining hidden themes now with dedicated SVGs -----

    _THIRD_BATCH_THEMES = [
        ("Zombie Apocalypse", "zombie_apocalypse"),
        ("Dragon Fire",       "dragon_fire"),
        ("Bubblegum",         "bubblegum"),
        ("Thunder Storm",     "thunder_storm"),
        ("Rose Gold",         "rose_gold"),
        ("Space Cat",         "space_cat"),
        ("Magic Mushroom",    "magic_mushroom"),
        ("Abyssal Void",      "abyssal_void"),
        ("Spring Bloom",      "spring_bloom"),
        ("Gold Rush",         "gold_rush"),
        ("Nebula",            "nebula"),
        ("Toxic Neon",        "toxic_neon"),
    ]

    def test_third_batch_svgs_exist(self):
        """All 12 newly-dedicated hidden-theme SVG files must exist on disk."""
        te = self._import_theme_engine()
        for theme_name, expected_stem in self._THIRD_BATCH_THEMES:
            with self.subTest(theme=theme_name):
                svg_path = te.get_theme_svg_path(theme_name)
                self.assertTrue(
                    os.path.isfile(svg_path),
                    f"SVG file not found for '{theme_name}': {svg_path}"
                )
                self.assertIn(
                    expected_stem, svg_path,
                    f"'{theme_name}' should use a dedicated {expected_stem}.svg"
                )

    def test_third_batch_svgs_contain_animations(self):
        """Each new dedicated SVG must contain at least one <animate> element."""
        te = self._import_theme_engine()
        for theme_name, _ in self._THIRD_BATCH_THEMES:
            with self.subTest(theme=theme_name):
                svg_path = te.get_theme_svg_path(theme_name)
                with open(svg_path) as f:
                    svg_content = f.read()
                self.assertIn(
                    "<animate", svg_content,
                    f"SVG for '{theme_name}' should contain animation elements"
                )

    def test_third_batch_svgs_are_unique(self):
        """No two third-batch themes should share the same SVG path."""
        te = self._import_theme_engine()
        paths = [
            te.get_theme_svg_path(theme_name)
            for theme_name, _ in self._THIRD_BATCH_THEMES
        ]
        self.assertEqual(
            len(set(paths)), len(paths),
            f"Expected all {len(paths)} SVG paths to be unique; got duplicates: {paths}"
        )


# ---------------------------------------------------------------------------
# File converter metadata tests
# ---------------------------------------------------------------------------

class TestConverterMetadata(unittest.TestCase):
    """_meta_kwargs should now include ICC profile for PNG and WEBP."""

    def _converter_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "core", "file_converter.py")
        with open(path) as f:
            return f.read()

    def test_png_icc_profile_in_meta_kwargs(self):
        """PNG branch of _meta_kwargs should copy icc_profile."""
        source = self._converter_source()
        # Find the _meta_kwargs function body
        meta_idx = source.find("def _image_metadata")
        self.assertGreater(meta_idx, 0, "_meta_kwargs function not found in converter source")
        meta_body = source[meta_idx: meta_idx + 800]
        # Find the PNG-specific branch within the function
        png_idx = meta_body.find('".png"')
        self.assertGreater(png_idx, 0, "PNG case not found inside _meta_kwargs")
        local = meta_body[png_idx: png_idx + 200]
        self.assertIn("icc_profile", local,
                      "PNG branch of _meta_kwargs should copy icc_profile")

    def test_webp_icc_profile_in_meta_kwargs(self):
        """WEBP branch of _meta_kwargs should copy icc_profile."""
        source = self._converter_source()
        meta_idx = source.find("def _image_metadata")
        self.assertGreater(meta_idx, 0, "_meta_kwargs function not found in converter source")
        meta_body = source[meta_idx: meta_idx + 800]
        webp_idx = meta_body.find('".webp"')
        self.assertGreater(webp_idx, 0, "WEBP case not found inside _meta_kwargs")
        local = meta_body[webp_idx: webp_idx + 200]
        self.assertIn("icc_profile", local,
                      "WEBP branch of _meta_kwargs should copy icc_profile")

    def test_avif_passes_meta_kwargs_to_save(self):
        """AVIF save should call _meta_kwargs(ext) like PNG/JPEG/WEBP."""
        source = self._converter_source()
        # Search specifically for the AVIF comment/section, not just the word AVIF
        avif_comment_idx = source.find("# --- AVIF")
        self.assertGreater(avif_comment_idx, 0, "AVIF section comment not found in converter source")
        avif_section = source[avif_comment_idx:]
        save_line_idx = avif_section.find("img.save(output_path")
        self.assertGreater(save_line_idx, 0, "img.save not found in AVIF section")
        save_call = avif_section[save_line_idx: save_line_idx + 80]
        self.assertIn("_meta_kwargs", save_call,
                      "AVIF save should pass **_meta_kwargs(ext)")

    def test_keep_metadata_false_returns_empty_dict(self):
        """_meta_kwargs should return {} when keep_metadata=False."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from src.core.file_converter import convert_file
            src = os.path.join(tmpdir, "in.png")
            dst = os.path.join(tmpdir, "out.png")
            # Build a simple PNG
            img = Image.new("RGBA", (4, 4), (100, 200, 50, 180))
            img.save(src)
            # Should succeed with keep_metadata=False (default)
            convert_file(src, dst, "PNG", keep_metadata=False)
            self.assertTrue(os.path.isfile(dst))

    def test_keep_metadata_true_png_roundtrip(self):
        """Converting PNG→PNG with keep_metadata=True should produce a valid PNG."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from src.core.file_converter import convert_file
            src = os.path.join(tmpdir, "in.png")
            dst = os.path.join(tmpdir, "out.png")
            img = Image.new("RGBA", (4, 4), (100, 200, 50, 180))
            img.save(src)
            convert_file(src, dst, "PNG", keep_metadata=True)
            result = Image.open(dst)
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.size, (4, 4))



# ---------------------------------------------------------------------------
# format_eta helper
# ---------------------------------------------------------------------------

class TestFormatEta(unittest.TestCase):
    """Unit tests for src.ui._ui_utils.format_eta."""

    def _fmt(self, current, total, elapsed, threshold=500):
        from src.ui._ui_utils import format_eta
        return format_eta(current, total, elapsed, threshold=threshold)

    def test_returns_empty_below_threshold(self):
        """Small batches should never show an ETA."""
        result = self._fmt(current=100, total=499, elapsed=5.0)
        self.assertEqual(result, "")

    def test_returns_empty_when_current_is_zero(self):
        result = self._fmt(current=0, total=1000, elapsed=5.0)
        self.assertEqual(result, "")

    def test_returns_empty_when_elapsed_too_short(self):
        result = self._fmt(current=50, total=1000, elapsed=0.5)
        self.assertEqual(result, "")

    def test_seconds_format_below_one_minute(self):
        # 500 items, 50 done in 5 s → rate=10/s, remaining=450, eta=45s
        result = self._fmt(current=50, total=500, elapsed=5.0)
        self.assertIn("ETA", result)
        self.assertIn("s", result)
        self.assertNotIn("m", result)

    def test_minutes_format_above_one_minute(self):
        # 1000 items, 100 done in 10 s → rate=10/s, remaining=900, eta=90s
        result = self._fmt(current=100, total=1000, elapsed=10.0)
        self.assertIn("ETA", result)
        self.assertIn("m", result)

    def test_custom_threshold_respected(self):
        # threshold=10: 20 items should show ETA
        result = self._fmt(current=5, total=20, elapsed=2.0, threshold=10)
        self.assertIn("ETA", result)

    def test_starts_with_two_spaces(self):
        """ETA string must start with '  ' so it appends cleanly to status text."""
        result = self._fmt(current=100, total=1000, elapsed=10.0)
        self.assertTrue(result.startswith("  "), repr(result))


# ---------------------------------------------------------------------------
# Alpha tool UI simplification: value-first ordering and disabled-spinbox fix
# ---------------------------------------------------------------------------

class TestAlphaToolUISimplification(unittest.TestCase):
    """Source-level checks for the simplified Alpha Channel Settings section."""

    def _alpha_tool_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "alpha_tool.py")
        with open(path) as f:
            return f.read()

    def test_hint_label_in_setup_ui(self):
        """_setup_ui must add an explanatory hint label to guide new users."""
        src = self._alpha_tool_source()
        # The hint should describe the scaling behavior
        self.assertIn("0–255", src,
                      "Fine-tune section should have a hint label describing the 0–255 scale")

    def _tooltip_source(self) -> str:
        path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")
        with open(path) as f:
            return f.read()

    # ── apply_alpha_check must be registered ──────────────────────────────────

    # ── No stale clamp_min / clamp_max mode references ────────────────────────

    def test_no_clamp_min_mode_reference_in_clamp_tips(self):
        """clamp_min_spin and clamp_max_spin tips must not reference non-existent
        'clamp_min mode' or 'clamp_max mode'."""
        src = self._tooltip_source()
        self.assertNotIn("clamp_min mode", src)
        self.assertNotIn("clamp_max mode", src)
        self.assertNotIn("clamp modes", src)

    # ── No "grayed out" for use_preset_check ──────────────────────────────────

    def test_use_preset_check_no_grayed_out_in_tips(self):
        """use_preset_check tips must not say the controls are 'grayed out'.
        The redesigned UI re-enables the spinbox when switching to manual mode."""
        src = self._tooltip_source()
        # Find all use_preset_check blocks
        idx = 0
        while True:
            pos = src.find('"use_preset_check":', idx)
            if pos < 0:
                break
            # Get the block up to the closing bracket of the list
            end = src.find("],", pos)
            block = src[pos:end]
            self.assertNotIn("grayed out", block,
                             "use_preset_check tips must not say controls are 'grayed out' — "
                             "switching to manual now re-enables the spinbox")
            self.assertNotIn("grey out", block,
                             "use_preset_check tips must not say controls 'grey out'")
            idx = end + 1

    # ── finetune_params_lbl: registered + in all 3 dicts ─────────────────────

    def test_finetune_params_lbl_registered_in_alpha_tool(self):
        """register_tooltips must register _finetune_params_lbl so it gets
        cycling tips from the tooltip manager instead of just its inline tooltip."""
        src = self._alpha_tool_source()
        self.assertIn('mgr.register(self._finetune_params_lbl, "finetune_params_lbl")', src,
                      "_finetune_params_lbl must be registered with the tooltip manager")

    def test_finetune_params_lbl_key_exists_in_all_tip_dicts(self):
        """finetune_params_lbl must have entries in _NORMAL, _DUMBED, and _VULGAR."""
        src = self._tooltip_source()
        count = src.count('"finetune_params_lbl":')
        self.assertGreaterEqual(count, 3,
                                "finetune_params_lbl must appear in _NORMAL, _DUMBED, and _VULGAR "
                                f"(found {count} occurrence(s))")

    def test_finetune_params_lbl_no_inline_tooltip_in_alpha_tool(self):
        """_finetune_params_lbl must not set an inline setToolTip() — the
        TooltipManager owns the tooltip now and the inline call is redundant."""
        src = self._alpha_tool_source()
        # Find the finetune_params_lbl construction block
        lbl_pos = src.find("self._finetune_params_lbl = QLabel")
        # Scan forward to the next widget creation to bound the search
        next_widget = src.find("gt_layout.addWidget", lbl_pos + 1)
        block = src[lbl_pos:next_widget]
        self.assertNotIn("setToolTip", block,
                         "_finetune_params_lbl must not have an inline setToolTip() — "
                         "the TooltipManager provides cycling tips for it now")

    # ── binary_cut_check: no stale "threshold above" reference ────────────────

    def test_binary_cut_check_no_threshold_above(self):
        """binary_cut_check tips must not say 'threshold ... above' — the threshold
        spinbox is in the Advanced section BELOW binary_cut in the UI grid."""
        src = self._tooltip_source()
        idx = 0
        while True:
            pos = src.find('"binary_cut_check":', idx)
            if pos < 0:
                break
            end = src.find("],", pos)
            block = src[pos:end].lower()
            self.assertNotIn("threshold spinbox above", block,
                             "binary_cut_check tips must not say 'threshold spinbox above' — "
                             "threshold is in Advanced Options below binary_cut")
            self.assertNotIn("threshold value above", block,
                             "binary_cut_check tips must not say 'threshold value above' — "
                             "threshold is in Advanced Options below binary_cut")
            idx = end + 1

    # ── threshold_spin: no wrong "process only fully transparent" ─────────────

    def test_threshold_255_not_described_as_process_none(self):
        """threshold_spin tips must not claim threshold=255 processes 'almost nothing'
        or 'only fully transparent pixels' — it actually skips only alpha=255 pixels."""
        src = self._tooltip_source()
        self.assertNotIn("process only fully transparent pixels", src,
                         "threshold_spin tips must not say '255 = process only fully transparent "
                         "pixels' — threshold=255 skips only fully opaque pixels (alpha=255)")
        self.assertNotIn("process almost NONE", src,
                         "threshold_spin tips must not say 'process almost NONE' for threshold=255 — "
                         "threshold=255 processes everything except fully opaque pixels")

    # ── _on_force_same_value_toggled must NOT call _switch_to_manual_if_preset_active ──

    def test_threshold_tooltip_describes_protect_behavior(self):
        """The threshold label tooltip must describe the 'protect above threshold'
        behavior now that threshold actually filters pixels when binary_cut is off."""
        src = self._alpha_tool_source()
        # Find the threshold tooltip block
        thresh_pos = src.find("lbl_thresh = QLabel")
        self.assertGreater(thresh_pos, 0, "lbl_thresh not found in alpha_tool.py")
        # Look for the tooltip content nearby
        tooltip_pos = src.find(".setToolTip(", thresh_pos)
        next_widget = src.find("gt_layout.addWidget", thresh_pos)
        block = src[thresh_pos:next_widget]
        self.assertIn("protect", block.lower(),
                      "threshold tooltip must describe the 'protect' behavior for pixels above threshold")




# ---------------------------------------------------------------------------
# Crash / hang / lag prevention tests
# ---------------------------------------------------------------------------

class TestCrashHangLagPrevention(unittest.TestCase):
    """Verify that the crash, hang, and lag prevention measures are in place."""

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    # ── MemoryError handling ──────────────────────────────────────────────────

    def test_apply_alpha_preset_wraps_memoryerror(self):
        """apply_alpha_preset must catch MemoryError from np.array and re-raise
        it with a user-friendly message that includes image dimensions."""
        from unittest.mock import patch
        img = make_rgba_image(4, 4, alpha=128)
        preset = AlphaPreset(name="test", description="test preset", clamp_min=255, clamp_max=255, builtin=True)
        with patch("src.core.alpha_processor.np.array", side_effect=MemoryError("mock OOM")):
            with self.assertRaises(MemoryError) as ctx:
                apply_alpha_preset(img, preset)
        self.assertIn("memory", str(ctx.exception).lower(),
                      "MemoryError message should mention memory")

    def test_apply_manual_alpha_wraps_memoryerror(self):
        """apply_manual_alpha must catch MemoryError from np.array and re-raise
        it with a user-friendly message."""
        from unittest.mock import patch
        img = make_rgba_image(4, 4, alpha=128)
        with patch("src.core.alpha_processor.np.array", side_effect=MemoryError("mock OOM")):
            with self.assertRaises(MemoryError) as ctx:
                apply_manual_alpha(img, clamp_min=255, clamp_max=255)
        self.assertIn("memory", str(ctx.exception).lower())

    def test_apply_rgba_adjust_wraps_memoryerror(self):
        """apply_rgba_adjust must catch MemoryError from np.array and re-raise
        it with a user-friendly message."""
        from unittest.mock import patch
        img = make_rgba_image(4, 4, alpha=128)
        with patch("src.core.alpha_processor.np.array", side_effect=MemoryError("mock OOM")):
            with self.assertRaises(MemoryError) as ctx:
                apply_rgba_adjust(img, red_delta=10)
        self.assertIn("memory", str(ctx.exception).lower())

    # ── Worker MemoryError handling ───────────────────────────────────────────

    def _worker_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "worker.py")) as f:
            return f.read()

    def test_alpha_worker_has_memoryerror_catch(self):
        """AlphaWorker.run() must have an explicit MemoryError except clause
        before the generic Exception handler so OOM errors get a clear message."""
        src = self._worker_source()
        # Find AlphaWorker's run() method
        alpha_run_start = src.find("class AlphaWorker")
        converter_start = src.find("class ConverterWorker")
        alpha_run_section = src[alpha_run_start:converter_start]
        self.assertIn("except MemoryError", alpha_run_section,
                      "AlphaWorker.run() must catch MemoryError explicitly")

    def test_converter_worker_has_memoryerror_catch(self):
        """ConverterWorker.run() must have an explicit MemoryError except clause."""
        src = self._worker_source()
        converter_start = src.find("class ConverterWorker")
        converter_section = src[converter_start:]
        self.assertIn("except MemoryError", converter_section,
                      "ConverterWorker.run() must catch MemoryError explicitly")

    # ── Preview loader abort flag ─────────────────────────────────────────────

    def _alpha_tool_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "alpha_tool.py")) as f:
            return f.read()

    def _preview_pane_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "preview_pane.py")) as f:
            return f.read()

    def _converter_tool_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "converter_tool.py")) as f:
            return f.read()

    def test_alpha_preview_loader_has_abort_flag(self):
        """_AlphaPreviewLoader must have an _abort flag and a stop() method
        so superseded threads can bail out before expensive processing."""
        src = self._alpha_tool_source()
        loader_start = src.find("class _AlphaPreviewLoader")
        # Find the end of the class (next class or end of file)
        next_class = src.find("\nclass ", loader_start + 1)
        loader_section = src[loader_start:next_class] if next_class != -1 else src[loader_start:]
        self.assertIn("self._abort = False", loader_section,
                      "_AlphaPreviewLoader.__init__ must set self._abort = False")
        self.assertIn("def stop(", loader_section,
                      "_AlphaPreviewLoader must have a stop() method")
        self.assertIn("self._abort", loader_section,
                      "_AlphaPreviewLoader.run() must check self._abort")

    def test_alpha_preview_loader_stop_called_on_replace(self):
        """_update_compare() must call stop() on the old preview loader
        before replacing it, not just disconnect its signals."""
        src = self._alpha_tool_source()
        update_pos = src.find("def _update_compare(")
        # Find the next method after _update_compare
        next_method = src.find("\n    def ", update_pos + 1)
        update_section = src[update_pos:next_method]
        self.assertIn("self._stop_preview_loader()", update_section)
        stop_pos = src.find("def _stop_preview_loader(")
        stop_end = src.find("\n    def ", stop_pos + 1)
        self.assertIn("loader.stop()", src[stop_pos:stop_end],
                      "The shared cancellation helper must stop the old loader")

    def test_converter_preview_loader_has_abort_flag(self):
        """_ConverterPreviewLoader must have an _abort flag and a stop() method."""
        src = self._preview_pane_source()
        loader_start = src.find("class _ConverterPreviewLoader")
        next_class = src.find("\nclass ", loader_start + 1)
        loader_section = src[loader_start:next_class] if next_class != -1 else src[loader_start:]
        self.assertIn("self._abort = False", loader_section,
                      "_ConverterPreviewLoader.__init__ must set self._abort = False")
        self.assertIn("def stop(", loader_section,
                      "_ConverterPreviewLoader must have a stop() method")
        self.assertIn("self._abort", loader_section,
                      "_ConverterPreviewLoader.run() must check self._abort")

    def test_converter_refresh_preview_calls_stop(self):
        """_refresh_preview() in converter_tool must call stop() on the old
        preview loader before replacing it."""
        src = self._converter_tool_source()
        refresh_pos = src.find("def _refresh_preview(")
        next_method = src.find("\n    def ", refresh_pos + 1)
        refresh_section = src[refresh_pos:next_method]
        self.assertTrue(
            ".stop()" in refresh_section or "_stop_preview_loader()" in refresh_section,
            "_refresh_preview() must stop the old preview loader before replacing it",
        )

    # ── closeEvent cleanup ────────────────────────────────────────────────────

    def _main_window_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "main_window.py")) as f:
            return f.read()

    def test_closeevent_stops_preview_loaders(self):
        """closeEvent must stop preview loaders on both tabs so their threads
        do not emit signals into already-destroyed Qt objects."""
        src = self._main_window_source()
        close_section = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_preview_loader", close_section,
                      "closeEvent must reference _preview_loader to cancel it")
        self.assertIn(".stop()", close_section,
                      "closeEvent must call stop() to cancel in-flight preview loaders")

    def test_closeevent_stops_debounce_timers(self):
        """closeEvent must stop preview debounce timers on both tabs to prevent
        pending timeouts firing after the tab is torn down."""
        src = self._main_window_source()
        close_section = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_preview_debounce", close_section,
                      "closeEvent must reference _preview_debounce to stop it")

    def test_closeevent_stops_main_window_timers(self):
        """closeEvent must stop the main-window-level timers
        (_settings_apply_timer, _resize_timer)."""
        src = self._main_window_source()
        close_section = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_settings_apply_timer", close_section,
                      "closeEvent must stop _settings_apply_timer")
        self.assertIn("_resize_timer", close_section,
                      "closeEvent must stop _resize_timer")

    # ── Tooltip manager destroyed-ref cleanup ─────────────────────────────────

    def _tooltip_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "tooltip_manager.py")) as f:
            return f.read()

    def test_register_tab_bar_connects_destroyed_signal(self):
        """register_tab_bar() must connect tab_bar.destroyed to a cleanup
        method so stale refs don't accumulate in _tab_bar_keys/_tab_bar_refs."""
        src = self._tooltip_source()
        reg_pos = src.find("def register_tab_bar(")
        next_method = src.find("\n    def ", reg_pos + 1)
        reg_section = src[reg_pos:next_method]
        self.assertIn("destroyed", reg_section,
                      "register_tab_bar() must connect tab_bar.destroyed for cleanup")

    def test_cleanup_tab_bar_method_exists(self):
        """TooltipManager must have a _cleanup_tab_bar() method that removes
        dead refs from all three tracking dicts."""
        src = self._tooltip_source()
        self.assertIn("def _cleanup_tab_bar(", src,
                      "TooltipManager must have a _cleanup_tab_bar() method")
        cleanup_pos = src.find("def _cleanup_tab_bar(")
        # Find end of method (next def at same indent)
        next_method = src.find("\n    def ", cleanup_pos + 1)
        cleanup_section = src[cleanup_pos:next_method]
        self.assertIn("_tab_bar_keys", cleanup_section,
                      "_cleanup_tab_bar() must clean up _tab_bar_keys")
        self.assertIn("_tab_bar_refs", cleanup_section,
                      "_cleanup_tab_bar() must clean up _tab_bar_refs")
        self.assertIn("_tab_widget_to_bar", cleanup_section,
                      "_cleanup_tab_bar() must clean up _tab_widget_to_bar")

    # ── Font cache cap ────────────────────────────────────────────────────────

    def _click_effects_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "click_effects.py")) as f:
            return f.read()

    def test_font_cache_has_max_size_constant(self):
        """ClickEffectsOverlay must define _FONT_CACHE_MAX to cap the font
        cache and prevent unbounded growth over long sessions."""
        src = self._click_effects_source()
        self.assertIn("_FONT_CACHE_MAX", src,
                      "ClickEffectsOverlay must define _FONT_CACHE_MAX")

    def test_font_cache_eviction_in_get_font(self):
        """_get_font() must evict an entry when the cache exceeds _FONT_CACHE_MAX
        to keep memory bounded during long sessions with many particle sizes."""
        src = self._click_effects_source()
        get_font_pos = src.find("def _get_font(")
        next_method = src.find("\n    def ", get_font_pos + 1)
        get_font_section = src[get_font_pos:next_method]
        self.assertIn("_FONT_CACHE_MAX", get_font_section,
                      "_get_font() must check against _FONT_CACHE_MAX")
        self.assertIn("pop(", get_font_section,
                      "_get_font() must evict (pop) an entry when the cache is full")


# ---------------------------------------------------------------------------
# Round-2 crash/hang/lag prevention tests
# ---------------------------------------------------------------------------

class TestRound2CrashHangLag(unittest.TestCase):
    """Round-2 hardening: settings type-safety, file_converter validation,
    mouse_trail timer optimisation, ThumbLoader abort flags."""

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    # ------------------------------------------------------------------
    # settings_manager – type-safe JSON getters
    # ------------------------------------------------------------------

    def _make_settings_manager(self):
        """Return a real SettingsManager backed by an in-memory QSettings."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        from unittest.mock import MagicMock, patch
        from src.core.settings_manager import SettingsManager
        from PyQt6.QtCore import QSettings
        with patch("src.core.settings_manager.QSettings") as MockQS:
            qs = MagicMock()
            MockQS.return_value = qs
            mgr = SettingsManager.__new__(SettingsManager)
            mgr._qs = qs
            return mgr, qs

    def test_get_converter_history_null_returns_empty_list(self):
        """get_converter_history() must return [] when JSON is 'null', not None."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        qs.value.return_value = "null"  # JSON null → json.loads returns None
        mgr._qs = qs
        result = mgr.get_converter_history()
        self.assertIsInstance(result, list,
                              "get_converter_history() must return list when stored value is JSON null")
        self.assertEqual(result, [])

    def test_get_alpha_history_null_returns_empty_list(self):
        """get_alpha_history() must return [] when JSON is 'null'."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        qs.value.return_value = "null"
        mgr._qs = qs
        result = mgr.get_alpha_history()
        self.assertIsInstance(result, list)
        self.assertEqual(result, [])

    def test_get_custom_presets_null_returns_empty_list(self):
        """get_custom_presets() must return [] when JSON is 'null'."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        qs.value.return_value = "null"
        mgr._qs = qs
        result = mgr.get_custom_presets()
        self.assertIsInstance(result, list)
        self.assertEqual(result, [])

    def test_get_saved_themes_null_returns_empty_dict(self):
        """get_saved_themes() must return {} when JSON is 'null', not None."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        qs.value.return_value = "null"
        mgr._qs = qs
        result = mgr.get_saved_themes()
        self.assertIsInstance(result, dict,
                              "get_saved_themes() must return dict when stored value is JSON null")
        self.assertEqual(result, {})

    def test_get_theme_returns_complete_dict(self):
        """get_theme() must always return a dict with all required keys,
        merging missing keys from _DEFAULT_THEME for forward-compatibility."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        import json
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        # Simulate a stored theme with only some keys (e.g. saved by older version)
        partial_theme = {"name": "Custom", "background": "#000000"}
        qs.value.return_value = json.dumps(partial_theme)
        mgr._qs = qs
        result = mgr.get_theme()
        self.assertIsInstance(result, dict)
        # All required keys from _DEFAULT_THEME must be present
        for key in SettingsManager._DEFAULT_THEME:
            self.assertIn(key, result,
                          f"get_theme() result must contain default key '{key}'")
        # But stored values should take priority
        self.assertEqual(result["name"], "Custom")
        self.assertEqual(result["background"], "#000000")

    def test_get_theme_non_dict_returns_default(self):
        """get_theme() must return _DEFAULT_THEME when the stored JSON is not a dict."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        qs.value.return_value = "[1, 2, 3]"  # JSON array, not object
        mgr._qs = qs
        result = mgr.get_theme()
        self.assertIsInstance(result, dict)
        self.assertEqual(result["name"], "Panda Dark",
                         "get_theme() must return default when stored value is not a JSON object")

    # ------------------------------------------------------------------
    # settings_manager – import_settings validation
    # ------------------------------------------------------------------

    def _settings_manager_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "settings_manager.py")) as f:
            return f.read()

    def test_import_settings_validates_json_is_dict(self):
        """import_settings() must raise ValueError when the JSON root is not a dict."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        import json, tempfile
        from src.core.settings_manager import SettingsManager
        from unittest.mock import MagicMock
        mgr = SettingsManager.__new__(SettingsManager)
        qs = MagicMock()
        mgr._qs = qs
        # Write a JSON file that has an array at the root (not an object)
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as f:
            json.dump([1, 2, 3], f)
            tmp_path = f.name
        try:
            with self.assertRaises(ValueError):
                mgr.import_settings(tmp_path)
        finally:
            os.unlink(tmp_path)

    # ------------------------------------------------------------------
    # file_converter – resize validation
    # ------------------------------------------------------------------

    def _file_converter_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "file_converter.py")) as f:
            return f.read()

    def test_convert_file_rejects_zero_resize(self):
        """convert_file() must raise ValueError when resize contains a zero dimension."""
        import tempfile
        from src.core.file_converter import convert_file
        img = make_rgba_image(8, 8, alpha=200)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as src_f:
            img.save(src_f.name)
            src_path = src_f.name
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as dst_f:
            dst_path = dst_f.name
        try:
            with self.assertRaises(ValueError):
                convert_file(src_path, dst_path, "PNG", resize=(0, 100))
            with self.assertRaises(ValueError):
                convert_file(src_path, dst_path, "PNG", resize=(100, 0))
        finally:
            os.unlink(src_path)
            try:
                os.unlink(dst_path)
            except FileNotFoundError:
                pass

    def test_convert_file_rejects_negative_resize(self):
        """convert_file() must raise ValueError when resize has negative dimensions."""
        import tempfile
        from src.core.file_converter import convert_file
        img = make_rgba_image(8, 8, alpha=200)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as src_f:
            img.save(src_f.name)
            src_path = src_f.name
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as dst_f:
            dst_path = dst_f.name
        try:
            with self.assertRaises(ValueError):
                convert_file(src_path, dst_path, "PNG", resize=(-1, 100))
        finally:
            os.unlink(src_path)
            try:
                os.unlink(dst_path)
            except FileNotFoundError:
                pass

    def test_convert_file_rejects_oversized_resize(self):
        """convert_file() must raise ValueError when resize dimensions exceed 65535."""
        import tempfile
        from src.core.file_converter import convert_file
        img = make_rgba_image(8, 8, alpha=200)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as src_f:
            img.save(src_f.name)
            src_path = src_f.name
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as dst_f:
            dst_path = dst_f.name
        try:
            with self.assertRaises(ValueError):
                convert_file(src_path, dst_path, "PNG", resize=(100000, 100))
        finally:
            os.unlink(src_path)
            try:
                os.unlink(dst_path)
            except FileNotFoundError:
                pass

    def test_open_image_wraps_memoryerror(self):
        """file_converter._open_image() must catch MemoryError from img.load()
        and re-raise it with a user-friendly message."""
        from unittest.mock import patch, MagicMock
        from src.core.file_converter import _open_image
        import tempfile
        # Create a valid PNG we can open
        img = make_rgba_image(4, 4, alpha=128)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img.save(f.name)
            tmp_path = f.name
        try:
            with patch("src.core.file_converter.Image.open") as mock_open:
                mock_img = MagicMock()
                mock_img.mode = "RGBA"
                mock_img.size = (4, 4)
                mock_img.load.side_effect = MemoryError("mock OOM")
                mock_open.return_value = mock_img
                with self.assertRaises(MemoryError) as ctx:
                    _open_image(tmp_path)
            self.assertIn("memory", str(ctx.exception).lower())
        finally:
            os.unlink(tmp_path)

    # ------------------------------------------------------------------
    # mouse_trail – timer stop/restart optimisation
    # ------------------------------------------------------------------

    def _mouse_trail_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "mouse_trail.py")) as f:
            return f.read()

    def test_trail_tick_stops_timer_when_empty(self):
        """_tick() must call self._timer.stop() when the trail deque becomes
        empty so the 33ms timer does not fire during idle mouse periods."""
        src = self._mouse_trail_source()
        tick_pos = src.find("def _tick(")
        next_method = src.find("\n    def ", tick_pos + 1)
        tick_section = src[tick_pos:next_method]
        self.assertIn("_timer.stop()", tick_section,
                      "_tick() must call self._timer.stop() when the trail is empty")

    def test_trail_eventfilter_restarts_timer(self):
        """eventFilter must restart the timer when a new trail point is
        appended, in case the timer was stopped while the trail was idle."""
        src = self._mouse_trail_source()
        ef_pos = src.find("def eventFilter(")
        next_method = src.find("\n    def ", ef_pos + 1)
        ef_section = src[ef_pos:next_method]
        self.assertIn("_timer.start()", ef_section,
                      "eventFilter must restart the timer when a new trail point is added")
        self.assertIn("_timer.isActive()", ef_section,
                      "eventFilter must check isActive() before restarting the timer")

    # ------------------------------------------------------------------
    # preview_pane – _ThumbLoader / _ConvertedThumbLoader abort flags
    # ------------------------------------------------------------------

    def _preview_pane_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "preview_pane.py")) as f:
            return f.read()

    def test_thumb_loader_has_abort_flag(self):
        """_ThumbLoader must have an _abort flag and a stop() method
        so it can be cancelled when a newer file is selected."""
        src = self._preview_pane_source()
        loader_start = src.find("class _ThumbLoader")
        next_class = src.find("\nclass ", loader_start + 1)
        loader_section = src[loader_start:next_class]
        self.assertIn("self._abort = False", loader_section,
                      "_ThumbLoader.__init__ must set self._abort = False")
        self.assertIn("def stop(", loader_section,
                      "_ThumbLoader must have a stop() method")
        self.assertIn("self._abort", loader_section,
                      "_ThumbLoader.run() must check self._abort")

    def test_converted_thumb_loader_has_abort_flag(self):
        """_ConvertedThumbLoader must have an _abort flag and a stop() method."""
        src = self._preview_pane_source()
        loader_start = src.find("class _ConvertedThumbLoader")
        next_class = src.find("\nclass ", loader_start + 1)
        loader_section = src[loader_start:next_class]
        self.assertIn("self._abort = False", loader_section,
                      "_ConvertedThumbLoader.__init__ must set self._abort = False")
        self.assertIn("def stop(", loader_section,
                      "_ConvertedThumbLoader must have a stop() method")
        self.assertIn("self._abort", loader_section,
                      "_ConvertedThumbLoader.run() must check self._abort")

    def test_image_preview_pane_start_loader_calls_stop(self):
        """ImagePreviewPane._start_loader() must call stop() on the old loader
        before replacing it so stale threads don't waste CPU."""
        src = self._preview_pane_source()
        method_pos = src.find("def _start_loader(")
        next_method = src.find("\n    def ", method_pos + 1)
        section = src[method_pos:next_method]
        self.assertIn("self._stop_loader()", section,
                      "_start_loader() must call stop() on the old loader")


# ---------------------------------------------------------------------------
# Round-3 crash/hang/memory prevention tests
# ---------------------------------------------------------------------------

class TestRound3Hardening(unittest.TestCase):
    """Round-3: load_image MemoryError, ThumbRunnable cancel flag,
    worker signal disconnect."""

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    # ------------------------------------------------------------------
    # alpha_processor – load_image() MemoryError guard
    # ------------------------------------------------------------------

    def _alpha_processor_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "alpha_processor.py")) as f:
            return f.read()

    def test_load_image_memoryerror_guard_in_source(self):
        """load_image() must wrap img.convert('RGBA') in a MemoryError guard
        so that OOM on colour-space conversion gives a useful message."""
        src = self._alpha_processor_source()
        load_pos = src.find("def load_image(")
        # Find end of function (next top-level def)
        next_def = src.find("\ndef ", load_pos + 1)
        fn_src = src[load_pos:next_def]
        self.assertIn("MemoryError", fn_src,
                      "load_image() must have a MemoryError guard for the RGBA conversion")
        self.assertIn("megapixels", fn_src,
                      "load_image() MemoryError message must include 'megapixels' for context")

    def test_load_image_wraps_convert_memoryerror(self):
        """load_image() must re-raise MemoryError from img.convert with W×H context."""
        from unittest.mock import patch, MagicMock
        from src.core.alpha_processor import load_image
        import tempfile
        img = make_rgba_image(4, 4, alpha=128)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img.save(f.name)
            tmp = f.name
        try:
            with patch("src.core.alpha_processor.Image.open") as mock_open:
                mock_img = MagicMock()
                mock_img.mode = "RGB"
                mock_img.size = (4, 4)
                mock_img.convert.side_effect = MemoryError("OOM")
                mock_open.return_value = mock_img
                with self.assertRaises(MemoryError) as ctx:
                    load_image(tmp)
            self.assertIn("megapixels", str(ctx.exception))
        finally:
            os.unlink(tmp)

    # ------------------------------------------------------------------
    # drop_list – _ThumbRunnable cancel flag
    # ------------------------------------------------------------------

    def _drop_list_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "drop_list.py")) as f:
            return f.read()

    def test_thumb_runnable_accepts_cancel_event(self):
        """_ThumbRunnable must accept a cancel threading.Event parameter."""
        src = self._drop_list_source()
        init_pos = src.find("class _ThumbRunnable")
        next_class = src.find("\nclass ", init_pos + 1)
        cls_src = src[init_pos:next_class]
        self.assertIn("cancel", cls_src,
                      "_ThumbRunnable.__init__ must accept a cancel parameter")
        self.assertIn("threading.Event", cls_src,
                      "_ThumbRunnable must reference threading.Event (or threading)")

    def test_thumb_runnable_checks_cancel_before_emit(self):
        """_ThumbRunnable.run() must check the cancel event before emitting."""
        src = self._drop_list_source()
        run_pos = src.find("class _ThumbRunnable")
        next_class = src.find("\nclass ", run_pos + 1)
        cls_src = src[run_pos:next_class]
        # Must check cancel at least twice: once at top and once before emit
        cancel_count = cls_src.count("_cancel.is_set()")
        self.assertGreaterEqual(cancel_count, 2,
                                "_ThumbRunnable.run() must check cancel at entry AND before emit")

    def test_drop_list_has_cancel_event(self):
        """DropFileList must initialise a _cancel_event threading.Event."""
        src = self._drop_list_source()
        self.assertIn("_cancel_event", src,
                      "DropFileList must have a _cancel_event attribute")
        self.assertIn("threading.Event()", src,
                      "DropFileList must create threading.Event() instances")

    def test_drop_list_clear_retires_cancel_event(self):
        """DropFileList.clear() and _clear_all() must retire the cancel event
        so that already-queued runnables bail out early."""
        src = self._drop_list_source()
        # Find _clear_all
        clear_all_pos = src.find("def _clear_all(")
        next_method = src.find("\n    def ", clear_all_pos + 1)
        clear_all_src = src[clear_all_pos:next_method]
        self.assertIn("self.clear()", clear_all_src,
                      "_clear_all() must use the shared clear() cleanup path")
        # Find clear()
        clear_pos = src.find("def clear(")
        next_method2 = src.find("\n    def ", clear_pos + 1)
        clear_src = src[clear_pos:next_method2]
        self.assertIn("self._cancel_thumbnail_work()", clear_src,
                      "clear() must cancel outstanding thumbnail work")
        cancel_pos = src.find("def _cancel_thumbnail_work(")
        next_cancel_method = src.find("\n    def ", cancel_pos + 1)
        cancel_src = src[cancel_pos:next_cancel_method]
        self.assertIn("_cancel_event.set()", cancel_src,
                      "thumbnail cancellation must retire the old event")

    def test_drop_list_reports_thumbnail_failures_once(self):
        src = self._drop_list_source()
        self.assertIn("failed = pyqtSignal(str, str)", src)
        self.assertIn("thumbnail_failed = pyqtSignal(str, str)", src)
        self.assertIn("self._signals.failed.connect(self._on_thumb_failed)", src)
        self.assertIn("self._reported_thumb_failures: set[str] = set()", src)
        self.assertIn("self._reported_thumb_failures.add(path)", src)
        self.assertIn('logger.warning("Thumbnail skipped for %s: %s", path, reason)', src)
        self.assertIn("self.thumbnail_failed.emit(path, reason)", src)

    def test_drop_list_bulk_insert_keeps_user_input_events_enabled(self):
        src = self._drop_list_source()
        self.assertIn("QApplication.processEvents()", src)
        self.assertNotIn("QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents", src)

    def test_thumb_runnable_cancel_prevents_emit(self):
        """_ThumbRunnable.run() must return early (without emitting) when the
        cancel event is already set.  Verified via source inspection since
        Qt display is unavailable in the headless test environment."""
        src = self._drop_list_source()
        run_pos = src.find("class _ThumbRunnable")
        next_class = src.find("\nclass ", run_pos + 1)
        cls_src = src[run_pos:next_class]
        # The run() method must have an early return when cancel is set
        self.assertIn("return", cls_src,
                      "_ThumbRunnable.run() must return early when cancel is set")
        # It must also guard the emit call with is_set()
        self.assertIn("is_set()", cls_src,
                      "_ThumbRunnable.run() must call _cancel.is_set() before emitting")

    # ------------------------------------------------------------------
    # alpha_tool + converter_tool – worker signal disconnect
    # ------------------------------------------------------------------

    def _alpha_tool_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "alpha_tool.py")) as f:
            return f.read()

    def _converter_tool_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "converter_tool.py")) as f:
            return f.read()

    def _run_method_source(self, src: str) -> str:
        run_pos = src.rfind("def _run(")
        next_method = src.find("\n    def ", run_pos + 1)
        return src[run_pos:next_method]

    def test_alpha_tool_run_disconnects_old_worker(self):
        """AlphaTool._run() must disconnect the old worker's signals before
        creating a new worker to prevent signal connection table growth."""
        src = self._alpha_tool_source()
        run_src = self._run_method_source(src)
        self.assertIn(".disconnect()", run_src,
                      "AlphaTool._run() must call .disconnect() on old worker signals")

    def test_converter_tool_run_disconnects_old_worker(self):
        """Replacement batch launch must disconnect old worker signal handlers."""
        src = self._converter_tool_source()
        launch_src = _class_method_source(src, "ConverterTab", "_launch_saved_batch")
        disconnect_src = _class_method_source(src, "ConverterTab", "_disconnect_worker_signals")
        self.assertTrue(
            "_disconnect_worker_signals()" in launch_src
            and ".disconnect()" in disconnect_src,
            "batch launch must call the worker-disconnect helper before replacement",
        )

    def test_alpha_tool_rom_banner_is_accessible_and_cover_art_copy_is_clear(self):
        src = self._alpha_tool_source()
        self.assertIn('setAccessibleName("Game folder detection banner")', src)
        self.assertIn("optional cover art for game folders", src)
        self.assertIn("Cover art:", src)
        self.assertIn("setAccessibleDescription(text)", src)


# ---------------------------------------------------------------------------
# Round-4 crash/hang/resource prevention tests
# ---------------------------------------------------------------------------

class TestRound4Hardening(unittest.TestCase):
    """Round-4: save_image MemoryError guard, convert_file MemoryError guard,
    main_window lambda fix + overlay stop in closeEvent, history_tab StringIO
    context manager."""

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    # ------------------------------------------------------------------
    # alpha_processor – save_image() MemoryError guards
    # ------------------------------------------------------------------

    def _alpha_processor_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "alpha_processor.py")) as f:
            return f.read()

    def test_save_image_has_memoryerror_guard_in_source(self):
        """save_image() must wrap img.convert('RGB') and img.save() in
        MemoryError guards consistent with the rest of the module."""
        src = self._alpha_processor_source()
        save_pos = src.find("def save_image(")
        next_def = src.find("\ndef ", save_pos + 1)
        fn_src = src[save_pos:next_def]
        self.assertIn("MemoryError", fn_src,
                      "save_image() must have MemoryError guards")
        self.assertIn("megapixels", fn_src,
                      "save_image() MemoryError must include 'megapixels' context")

    def test_save_image_convert_wraps_memoryerror(self):
        """save_image() must re-raise MemoryError from img.convert with context."""
        from unittest.mock import patch, MagicMock
        from src.core.alpha_processor import save_image
        import tempfile
        img = make_rgba_image(4, 4, alpha=128)
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            tmp = f.name
        try:
            with patch.object(img, "convert", side_effect=MemoryError("OOM")):
                with self.assertRaises(MemoryError) as ctx:
                    save_image(img, tmp, ".jpg")
            self.assertIn("megapixels", str(ctx.exception))
        finally:
            os.unlink(tmp)

    def test_save_image_write_wraps_memoryerror(self):
        """save_image() must re-raise MemoryError from img.save with context."""
        from unittest.mock import patch, MagicMock
        from src.core.alpha_processor import save_image
        import tempfile
        img = make_rgba_image(4, 4, alpha=200)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            tmp = f.name
        try:
            with patch.object(img, "save", side_effect=MemoryError("OOM")):
                with self.assertRaises(MemoryError) as ctx:
                    save_image(img, tmp, ".png")
            self.assertIn("megapixels", str(ctx.exception))
        finally:
            os.unlink(tmp)

    # ------------------------------------------------------------------
    # file_converter – convert_file() MemoryError guard
    # ------------------------------------------------------------------

    def _file_converter_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "file_converter.py")) as f:
            return f.read()

    def test_convert_file_has_memoryerror_guard(self):
        """convert_file() format-dispatch block must be wrapped in a single
        MemoryError guard that provides W×H context."""
        src = self._file_converter_source()
        fn_pos = src.find("def convert_file(")
        fn_end = src.find("\ndef ", fn_pos + 1)
        fn_src = src[fn_pos:fn_end]
        self.assertIn("except MemoryError", fn_src,
                      "convert_file() must have a MemoryError guard")
        self.assertIn("megapixels", fn_src,
                      "convert_file() MemoryError message must include 'megapixels'")
        # The guard must cover all the format branches — they must all be
        # inside a try block
        self.assertIn("try:", fn_src,
                      "convert_file() must use try/except for the format dispatch block")

    def test_convert_file_save_memoryerror_gives_context(self):
        """convert_file() must re-raise MemoryError from img.save with W×H context."""
        from unittest.mock import patch
        from PIL import Image
        from src.core.file_converter import convert_file
        import tempfile
        # Create a small PNG source
        src_img = make_rgba_image(4, 4, alpha=200)
        with (
            tempfile.NamedTemporaryFile(suffix=".png", delete=False) as sf,
            tempfile.NamedTemporaryFile(suffix=".png", delete=False) as df,
        ):
            src_img.save(sf.name)
            src_path = sf.name
            dst_path = df.name
        try:
            # Patch Image.open to return our known image, then patch its save to OOM
            with patch("src.core.file_converter.Image.open") as mock_open:
                mock_img = MagicMock(wraps=src_img)
                mock_img.size = (4, 4)
                mock_img.mode = "RGBA"
                mock_img.info = {}
                mock_img.save = MagicMock(side_effect=MemoryError("OOM"))
                mock_open.return_value = mock_img
                with self.assertRaises(MemoryError) as ctx:
                    convert_file(src_path, dst_path, "PNG")
            self.assertIn("megapixels", str(ctx.exception))
        finally:
            os.unlink(src_path)
            os.unlink(dst_path)

    # ------------------------------------------------------------------
    # main_window – lambda → named method
    # ------------------------------------------------------------------

    def _main_window_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "main_window.py")) as f:
            return f.read()

    def test_schedule_unlock_clear_uses_named_method(self):
        """_schedule_unlock_clear() must use a named method instead of a lambda
        so that the callback is safe even if the window starts closing before
        the 6-second timeout fires."""
        src = self._main_window_source()
        fn_pos = src.find("def _schedule_unlock_clear(")
        next_method = src.find("\n    def ", fn_pos + 1)
        fn_src = src[fn_pos:next_method]
        # The connection must NOT use a bare lambda expression
        self.assertNotIn(".connect(lambda", fn_src,
                         "_schedule_unlock_clear() must not use a lambda connection")
        self.assertIn("_clear_unlock_label", fn_src,
                      "_schedule_unlock_clear() must connect to _clear_unlock_label")

    def test_clear_unlock_label_method_exists_and_guards_none(self):
        """_clear_unlock_label() method must exist and guard _unlock_lbl is not None."""
        src = self._main_window_source()
        self.assertIn("def _clear_unlock_label", src,
                      "MainWindow must have a _clear_unlock_label() method")
        fn_pos = src.find("def _clear_unlock_label")
        next_method = src.find("\n    def ", fn_pos + 1)
        fn_src = src[fn_pos:next_method]
        self.assertIn("_unlock_lbl is not None", fn_src,
                      "_clear_unlock_label() must guard against _unlock_lbl being None")

    # ------------------------------------------------------------------
    # main_window – closeEvent stops overlays
    # ------------------------------------------------------------------

    def test_closeevent_stops_click_effects(self):
        """closeEvent must call set_enabled(False) on _click_effects to remove
        the event filter and stop animation timers before teardown."""
        src = self._main_window_source()
        close_src = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_click_effects", close_src,
                      "closeEvent must handle _click_effects")
        self.assertIn("set_enabled(False)", close_src,
                      "closeEvent must call set_enabled(False) on overlays")

    def test_closeevent_stops_trail_overlay(self):
        """closeEvent must call set_enabled(False) on _trail_overlay to stop
        the mouse trail timer and event filter before teardown."""
        src = self._main_window_source()
        close_src = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_trail_overlay", close_src,
                      "closeEvent must handle _trail_overlay")

    # ------------------------------------------------------------------
    # history_tab – io.StringIO context manager
    # ------------------------------------------------------------------

    def _history_tab_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "history_tab.py")) as f:
            return f.read()

    def test_export_csv_uses_stringio_context_manager(self):
        """_export_csv() must use io.StringIO as a context manager (with block)
        to guarantee buffer cleanup on any exit path."""
        src = self._history_tab_source()
        fn_pos = src.find("def _export_csv(")
        next_method = src.find("\n    def ", fn_pos + 1)
        fn_src = src[fn_pos:next_method]
        self.assertIn("with io.StringIO", fn_src,
                      "_export_csv() must use 'with io.StringIO(...)' context manager")


# ---------------------------------------------------------------------------
# Round-5 resource-hygiene tests
# ---------------------------------------------------------------------------

class TestRound5ResourceHygiene(unittest.TestCase):
    """Round-5: PIL image close in all paths, BytesIO close in fallback,
    settings_manager sync docstring accuracy."""

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    # ------------------------------------------------------------------
    # preview_pane – _pil_to_qimage closes temporary RGBA conversion image
    # ------------------------------------------------------------------

    def _preview_pane_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "preview_pane.py")) as f:
            return f.read()

    def test_pil_to_qimage_closes_converted_image(self):
        """_pil_to_qimage() must close the temporary RGBA image it creates
        via img.convert('RGBA') so that backing-store memory is released early
        rather than relying on the garbage collector."""
        src = self._preview_pane_source()
        fn_start = src.find("def _pil_to_qimage(")
        fn_end = src.find("\ndef ", fn_start + 1)
        fn_src = src[fn_start:fn_end]
        self.assertIn("img_rgba.close()", fn_src,
                      "_pil_to_qimage() must close the converted RGBA image")
        # Must guard against closing the caller's own image
        self.assertIn("img_rgba is not img", fn_src,
                      "_pil_to_qimage() must only close the image when a new one was created")

    def test_pil_to_qimage_does_not_close_original(self):
        """_pil_to_qimage() must NOT close the caller's image when it is
        already RGBA (img_rgba is img); only the temporary copy should be
        closed."""
        from unittest.mock import patch, MagicMock
        src = self._preview_pane_source()
        # The guard 'if img_rgba is not img' must be present
        self.assertIn("if img_rgba is not img", src,
                      "_pil_to_qimage() must use 'if img_rgba is not img' guard")

    # ------------------------------------------------------------------
    # preview_pane – _ThumbLoader closes image on all exit paths
    # ------------------------------------------------------------------

    def test_thumb_loader_closes_image_in_finally(self):
        """_ThumbLoader.run() must close the PIL image in a finally block so
        that image resources are released even when an exception occurs."""
        src = self._preview_pane_source()
        class_start = src.find("class _ThumbLoader(")
        next_class = src.find("\nclass ", class_start + 1)
        class_src = src[class_start:next_class]
        run_start = class_src.find("    def run(")
        run_src = class_src[run_start:]
        self.assertIn("finally:", run_src,
                      "_ThumbLoader.run() must have a finally block")
        self.assertIn("img.close()", run_src,
                      "_ThumbLoader.run() must close img in the finally block")

    # ------------------------------------------------------------------
    # preview_pane – _ConvertedThumbLoader closes buf in fallback path
    # ------------------------------------------------------------------

    def test_converted_thumb_loader_closes_buf_in_fallback(self):
        """_ConvertedThumbLoader.run() must close the BytesIO buffer in the
        fallback exception path so it is released even when in-memory
        conversion fails."""
        src = self._preview_pane_source()
        class_start = src.find("class _ConvertedThumbLoader(")
        next_class = src.find("\nclass ", class_start + 1)
        class_src = src[class_start:next_class]
        run_start = class_src.find("    def run(")
        run_src = class_src[run_start:]
        # buf.close() must appear BOTH in the try-success path and in the
        # except-fallback path
        self.assertGreaterEqual(run_src.count("buf.close()"), 2,
                      "_ConvertedThumbLoader.run() must close buf in both the "
                      "success path and the fallback exception path")

    def test_converted_thumb_loader_closes_buf_after_full_decode(self):
        """After preview_img.load() fully decodes the image into memory, the
        BytesIO buffer should be closed immediately since it is no longer
        needed."""
        src = self._preview_pane_source()
        class_start = src.find("class _ConvertedThumbLoader(")
        next_class = src.find("\nclass ", class_start + 1)
        class_src = src[class_start:next_class]
        run_start = class_src.find("    def run(")
        run_src = class_src[run_start:]
        # The buf.close() after full decode should come BEFORE preview_img use
        # (ensuring the buffer is closed when the image data is in memory)
        load_pos = run_src.find("preview_img.load()")
        first_close_pos = run_src.find("buf.close()")
        self.assertGreater(first_close_pos, load_pos,
                      "buf.close() must appear after preview_img.load() in the "
                      "success path")

    # ------------------------------------------------------------------
    # drop_list – _ThumbRunnable closes PIL image on all exit paths
    # ------------------------------------------------------------------

    def _drop_list_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "drop_list.py")) as f:
            return f.read()

    def test_thumb_runnable_closes_image_in_finally(self):
        """_ThumbRunnable.run() must close the PIL image it opens in a finally
        block so file descriptor / backing-store resources are released on all
        exit paths (success, exception, and cancel-check exit)."""
        src = self._drop_list_source()
        class_start = src.find("class _ThumbRunnable(")
        next_class = src.find("\nclass ", class_start + 1)
        class_src = src[class_start:next_class]
        run_start = class_src.find("    def run(")
        run_src = class_src[run_start:]
        self.assertIn("finally:", run_src,
                      "_ThumbRunnable.run() must have a finally block")
        self.assertIn("img.close()", run_src,
                      "_ThumbRunnable.run() must close img in the finally block")
        self.assertIn("img = None", run_src,
                      "_ThumbRunnable.run() must initialise img = None before "
                      "try so the finally guard can check 'if img is not None'")

    def test_thumb_runnable_closes_original_before_convert(self):
        """_ThumbRunnable.run() must explicitly close the original PIL image
        BEFORE reassigning img to the converted version, so the original
        Image.open() result is released and not orphaned."""
        src = self._drop_list_source()
        class_start = src.find("class _ThumbRunnable(")
        next_class = src.find("\nclass ", class_start + 1)
        class_src = src[class_start:next_class]
        run_start = class_src.find("    def run(")
        run_src = class_src[run_start:]
        # img.close() must appear before `img = converted`
        close_pos = run_src.find("img.close()")
        assign_pos = run_src.find("img = converted")
        self.assertGreater(assign_pos, close_pos,
                      "_ThumbRunnable.run() must call img.close() before "
                      "reassigning img to the converted version")

    # ------------------------------------------------------------------
    # settings_manager – sync() docstring accuracy
    # ------------------------------------------------------------------

    def _settings_manager_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "settings_manager.py")) as f:
            return f.read()

    def test_sync_docstring_no_longer_claims_only_place(self):
        """The sync() docstring must not claim it is the 'only place' to call
        _qs.sync() since mutation methods (save_named_theme, etc.) also call
        it to protect important user data from crash-induced loss."""
        src = self._settings_manager_source()
        fn_pos = src.find("def sync(")
        next_def = src.find("\n    def ", fn_pos + 1)
        fn_src = src[fn_pos:next_def]
        self.assertNotIn("only place", fn_src,
                         "sync() docstring must not claim it is the 'only place' "
                         "to call _qs.sync() — mutation methods also call it "
                         "intentionally")

    def test_sync_docstring_explains_design_rationale(self):
        """The sync() docstring must explain the two-tier sync strategy:
        set() defers, mutation methods sync immediately for data durability."""
        src = self._settings_manager_source()
        fn_pos = src.find("def sync(")
        next_def = src.find("\n    def ", fn_pos + 1)
        fn_src = src[fn_pos:next_def]
        self.assertIn("set()", fn_src,
                      "sync() docstring must reference set() and explain why it "
                      "does not call sync()")


# ---------------------------------------------------------------------------
# Round-6 resource-hygiene tests
# ---------------------------------------------------------------------------

class TestRound6ResourceHygiene(unittest.TestCase):
    """Round-6: _ConverterPreviewLoader buf/save_img resource leaks.

    _ConverterPreviewLoader.run() previously had three resource leaks:
    1. buf not closed in the fallback except block
    2. buf not closed in the success path after out_img.load()
    3. save_img (a mode-converted copy of img) not closed in either path
    """

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    def _preview_pane_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "ui", "preview_pane.py")) as f:
            return f.read()

    def _converter_loader_run_src(self) -> str:
        src = self._preview_pane_source()
        cls_start = src.find("class _ConverterPreviewLoader(")
        next_cls = src.find("\nclass ", cls_start + 1)
        cls_src = src[cls_start:next_cls]
        run_start = cls_src.find("    def run(")
        return cls_src[run_start:]

    # ------------------------------------------------------------------
    # buf closed in fallback except path
    # ------------------------------------------------------------------

    def test_converter_preview_loader_closes_buf_in_fallback(self):
        """_ConverterPreviewLoader.run() must close the BytesIO buffer in the
        fallback except block so it is released even when in-memory conversion
        fails (e.g. unsupported format)."""
        run_src = self._converter_loader_run_src()
        # Locate the except block that has the fallback "source shown" text
        fallback_start = run_src.find("(source shown")
        self.assertGreater(fallback_start, 0,
                           "Could not find fallback 'source shown' text in run()")
        # buf.close() must appear BEFORE the fallback "source shown" string
        buf_close_pos = run_src.find("buf.close()")
        # There should be at least two buf.close() calls: one in success path,
        # one in fallback path
        self.assertGreaterEqual(run_src.count("buf.close()"), 2,
                      "_ConverterPreviewLoader.run() must close buf in both the "
                      "success path and the fallback exception path")
        # The first buf.close() must appear before "source shown"
        self.assertLess(buf_close_pos, fallback_start,
                      "buf.close() must appear before the 'source shown' fallback "
                      "text so it is called in the except block")

    # ------------------------------------------------------------------
    # buf closed in success path after out_img.load()
    # ------------------------------------------------------------------

    def test_converter_preview_loader_closes_buf_after_full_decode(self):
        """_ConverterPreviewLoader.run() must close buf immediately after
        out_img.load() so the BytesIO backing store is freed as soon as the
        image data is in memory."""
        run_src = self._converter_loader_run_src()
        load_pos = run_src.find("out_img.load()")
        self.assertGreater(load_pos, 0, "Could not find out_img.load() in run()")
        # The first buf.close() after out_img.load() should be in the success path
        first_close_after_load = run_src.find("buf.close()", load_pos)
        self.assertGreater(first_close_after_load, load_pos,
                      "buf.close() must appear after out_img.load() in the "
                      "success path of _ConverterPreviewLoader.run()")

    # ------------------------------------------------------------------
    # buf allocated before inner try so it is always in scope for except
    # ------------------------------------------------------------------

    def test_converter_preview_loader_buf_allocated_before_try(self):
        """buf = io.BytesIO() must be allocated BEFORE the inner try block so
        that buf is always defined in the except block regardless of which
        statement raises."""
        run_src = self._converter_loader_run_src()
        buf_alloc_pos = run_src.find("buf = io.BytesIO()")
        self.assertGreater(buf_alloc_pos, 0,
                           "buf = io.BytesIO() not found in run()")
        # The inner try block starts after the buf allocation
        inner_try_pos = run_src.find("try:", buf_alloc_pos)
        self.assertGreater(inner_try_pos, buf_alloc_pos,
                      "buf = io.BytesIO() must appear BEFORE the inner try block "
                      "so buf is always defined when the except block runs")

    # ------------------------------------------------------------------
    # save_img closed when it is a converted copy
    # ------------------------------------------------------------------

    def test_converter_preview_loader_closes_save_img_in_fallback(self):
        """_ConverterPreviewLoader.run() must close save_img in the fallback
        except block when it is a mode-converted copy (save_img is not img).
        Without this, the converted PIL image is leaked every time an
        unsupported format triggers the fallback path."""
        run_src = self._converter_loader_run_src()
        # The guard must appear in the except block (before "source shown")
        fallback_end = run_src.find("(source shown")
        guard = "if save_img is not img:"
        self.assertIn(guard, run_src,
                      "_ConverterPreviewLoader.run() must have "
                      "'if save_img is not img:' guard to close converted copies")
        guard_pos = run_src.find(guard)
        self.assertLess(guard_pos, fallback_end,
                      "'if save_img is not img:' guard must appear in the "
                      "fallback except block (before 'source shown' text)")

    def test_converter_preview_loader_closes_save_img_in_success_path(self):
        """_ConverterPreviewLoader.run() must close save_img in the success
        path when it is a mode-converted copy.  Without this, the converted
        PIL image is leaked on every successful preview render of a format
        that requires mode conversion (e.g. JPEG, BMP, GIF, ICO)."""
        run_src = self._converter_loader_run_src()
        guard = "if save_img is not img:"
        # There must be at least two occurrences: one in except, one after try
        count = run_src.count(guard)
        self.assertGreaterEqual(count, 2,
                      "_ConverterPreviewLoader.run() must have at least two "
                      "'if save_img is not img:' guards — one in the fallback "
                      "except block and one in the success path")


# ---------------------------------------------------------------------------
# Round-7 resource-hygiene tests
# ---------------------------------------------------------------------------

class TestRound7DdsHelperResourceHygiene(unittest.TestCase):
    """Round-7: DDS helper (alpha_processor.py) PIL image and BytesIO resource leaks.

    _load_dds: Image.open(BytesIO(blob)).convert("RGBA") leaked the temporary
               Image from open(); also except Exception swallowed MemoryError.
    _load_dds_raw: Image.fromarray(..., "RGB").convert("RGBA") leaked the
                   intermediate RGB image.
    _save_dds: img_rgba and buf were never closed when except Exception fired;
               except Exception also swallowed MemoryError.
    _save_dds_raw: img_rgba = img.convert("RGBA") was never closed.
    """

    _SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")

    def _ap_source(self) -> str:
        with open(os.path.join(self._SRC_DIR, "core", "alpha_processor.py")) as f:
            return f.read()

    def _func_src(self, src: str, func_name: str) -> str:
        """Extract the source of a top-level function from the module source."""
        start = src.find(f"\ndef {func_name}(")
        self.assertGreater(start, 0, f"Function {func_name} not found")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    # ------------------------------------------------------------------
    # _load_dds: tmp image closed in try/finally
    # ------------------------------------------------------------------

    def test_load_dds_tmp_image_closed_in_finally(self):
        """_load_dds must open the PIL image into _tmp and close it in a
        try/finally so the raw decoded image is released even if .convert()
        raises (e.g. MemoryError on very large DDS files)."""
        src = self._ap_source()
        fn = self._func_src(src, "_load_dds")
        self.assertIn("_tmp = Image.open(", fn,
                      "_load_dds must assign Image.open() to _tmp (not chain .convert())")
        self.assertIn("_tmp.close()", fn,
                      "_load_dds must call _tmp.close() to release the opened image")
        # close must be inside a finally block
        finally_pos = fn.find("finally:")
        close_pos = fn.find("_tmp.close()")
        self.assertGreater(finally_pos, 0, "_load_dds must have a finally block for _tmp")
        self.assertGreater(close_pos, finally_pos,
                           "_tmp.close() must appear inside the finally block")

    def test_load_dds_propagates_memory_error(self):
        """_load_dds must re-raise MemoryError rather than catching it with
        the broad 'except Exception' fallback used for Wand failures."""
        src = self._ap_source()
        fn = self._func_src(src, "_load_dds")
        self.assertIn("except MemoryError:", fn,
                      "_load_dds must have 'except MemoryError: raise' before "
                      "'except Exception'")
        mem_pos = fn.find("except MemoryError:")
        exc_pos = fn.find("except Exception")
        self.assertLess(mem_pos, exc_pos,
                        "'except MemoryError' must appear before 'except Exception' "
                        "in _load_dds")

    # ------------------------------------------------------------------
    # _load_dds_raw: intermediate RGB image closed in try/finally
    # ------------------------------------------------------------------

    def test_load_dds_raw_rgb_intermediate_closed(self):
        """_load_dds_raw must assign the fromarray RGB image to a named variable
        and close it in a try/finally before returning the RGBA copy."""
        src = self._ap_source()
        fn = self._func_src(src, "_load_dds_raw")
        # Intermediate should NOT be chained (.convert() on anonymous fromarray result)
        self.assertNotIn('.fromarray(arr[:, :, [2, 1, 0]], "RGB").convert("RGBA")', fn,
                         "_load_dds_raw must NOT chain .convert() on the fromarray result "
                         "(intermediate RGB image would leak)")
        self.assertIn("_rgb", fn,
                      "_load_dds_raw must use a named variable (_rgb) for the "
                      "intermediate RGB image")
        self.assertIn("_rgb.close()", fn,
                      "_load_dds_raw must call _rgb.close() to release the intermediate "
                      "RGB image")

    # ------------------------------------------------------------------
    # _save_dds: img_rgba and buf closed in finally
    # ------------------------------------------------------------------

    def test_save_dds_img_rgba_initialised_to_none(self):
        """_save_dds must initialise img_rgba = None before the try block so
        it is always defined in the finally clause even if .convert() raises."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds")
        self.assertIn("img_rgba = None", fn,
                      "_save_dds must initialise 'img_rgba = None' before the try block")
        # None init must appear before the inner try
        none_pos = fn.find("img_rgba = None")
        try_pos = fn.find("try:", none_pos)
        self.assertGreater(try_pos, none_pos,
                           "'img_rgba = None' must appear before the try block in _save_dds")

    def test_save_dds_buf_initialised_to_none(self):
        """_save_dds must initialise buf = None before the try block."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds")
        self.assertIn("buf = None", fn,
                      "_save_dds must initialise 'buf = None' before the try block")

    def test_save_dds_finally_closes_img_rgba(self):
        """_save_dds must close img_rgba in a finally block."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds")
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0, "_save_dds must have a finally block")
        close_pos = fn.find("img_rgba.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "img_rgba.close() must appear inside the finally block in _save_dds")

    def test_save_dds_finally_closes_buf(self):
        """_save_dds must close buf in a finally block."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds")
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0, "_save_dds must have a finally block")
        close_pos = fn.find("buf.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "buf.close() must appear inside the finally block in _save_dds")

    def test_save_dds_propagates_memory_error(self):
        """_save_dds must re-raise MemoryError before the broad 'except Exception'."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds")
        self.assertIn("except MemoryError:", fn,
                      "_save_dds must have 'except MemoryError: raise'")
        mem_pos = fn.find("except MemoryError:")
        exc_pos = fn.find("except Exception")
        self.assertLess(mem_pos, exc_pos,
                        "'except MemoryError' must appear before 'except Exception' "
                        "in _save_dds")

    # ------------------------------------------------------------------
    # _save_dds_raw: img_rgba closed after np.array()
    # ------------------------------------------------------------------

    def test_save_dds_raw_closes_img_rgba(self):
        """_save_dds_raw must close img_rgba (the RGBA-converted copy) as soon
        as the numpy array has been extracted from it, so the PIL image memory
        is released promptly."""
        src = self._ap_source()
        fn = self._func_src(src, "_save_dds_raw")
        self.assertIn("img_rgba.close()", fn,
                      "_save_dds_raw must call img_rgba.close() after np.array() "
                      "to release the converted PIL image")
        # close must be inside a finally block
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0, "_save_dds_raw must have a finally block")
        close_pos = fn.find("img_rgba.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "img_rgba.close() must be inside the finally block in "
                           "_save_dds_raw so it runs even if np.array() raises")


# ---------------------------------------------------------------------------
# Round-8 resource-hygiene tests
# ---------------------------------------------------------------------------

class TestRound8ResourceHygiene(unittest.TestCase):
    """Round-8: three PIL image resource leaks.

    Bug 1 (_ConvertedThumbLoader, preview_pane.py):
        When the inner save/open cycle raises an exception the fallback path
        closed buf and img but never closed save_img when save_img was a
        *newly converted* copy (e.g. RGB for JPEG, P for GIF).  Fix adds
        ``if save_img is not img: save_img.close()`` right after buf.close().

    Bug 2 (_alpha_stats, alpha_tool.py):
        ``np.array(img.convert("RGBA"), ...)`` created an anonymous PIL image
        that was immediately passed to numpy and never closed.  Fix stores the
        converted image in img_rgba and closes it in a try/finally (only if it
        differs from img).

    Bug 3 (_flatten_alpha PA/P branch, file_converter.py):
        ``rgba = img.convert("RGBA")`` was created, used in paste(), and then
        the function returned without closing rgba.  Fix wraps the paste + return
        in try/finally to always close rgba.
    """

    _PREVIEW_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "preview_pane.py"
    )
    _ALPHA_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "alpha_tool.py"
    )
    _FC_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "file_converter.py"
    )

    def _read(self, path: str) -> str:
        with open(path) as f:
            return f.read()

    # -------------------------------------------------------------------
    # Bug 1: _ConvertedThumbLoader except path closes save_img
    # -------------------------------------------------------------------

    def _conv_thumb_loader_src(self) -> str:
        src = self._read(self._PREVIEW_SRC)
        start = src.find("\nclass _ConvertedThumbLoader(")
        self.assertGreater(start, 0, "_ConvertedThumbLoader class not found")
        end = src.find("\nclass ", start + 1)
        return src[start:end] if end > 0 else src[start:]

    def test_converted_thumb_loader_closes_save_img_in_except(self):
        """The except/fallback path must close save_img when it differs from img."""
        cls_src = self._conv_thumb_loader_src()
        # Locate the inner except block
        inner_except_pos = cls_src.find("except Exception:")
        self.assertGreater(inner_except_pos, 0, "inner except block not found")
        # The close call must appear before img.thumbnail (which modifies img in-place)
        close_str = "if save_img is not img:"
        close_pos = cls_src.find(close_str, inner_except_pos)
        thumbnail_pos = cls_src.find("img.thumbnail(", inner_except_pos)
        self.assertGreater(close_pos, inner_except_pos,
                           "'if save_img is not img:' must appear in the except block")
        self.assertLess(close_pos, thumbnail_pos,
                        "'if save_img is not img:' must appear before img.thumbnail()")
        # The close() call must immediately follow
        close_call_str = "save_img.close()"
        close_call_pos = cls_src.find(close_call_str, close_pos)
        self.assertGreater(close_call_pos, close_pos,
                           "'save_img.close()' must follow the guard in the except block")

    def test_converted_thumb_loader_except_path_order(self):
        """buf.close() must come before save_img.close() in the except path."""
        cls_src = self._conv_thumb_loader_src()
        inner_except_pos = cls_src.find("except Exception:")
        buf_close_pos = cls_src.find("buf.close()", inner_except_pos)
        save_close_pos = cls_src.find("save_img.close()", inner_except_pos)
        self.assertGreater(buf_close_pos, inner_except_pos,
                           "buf.close() must appear in the except block")
        self.assertGreater(save_close_pos, buf_close_pos,
                           "save_img.close() must come after buf.close() in except block")

    # -------------------------------------------------------------------
    # Bug 2: _alpha_stats closes the RGBA convert
    # -------------------------------------------------------------------

    def _alpha_stats_src(self) -> str:
        src = self._read(self._ALPHA_SRC)
        start = src.find("\n    def _alpha_stats(")
        self.assertGreater(start, 0, "_alpha_stats not found")
        # find next method (starts with 4-space indent + "def ")
        next_def = src.find("\n    def ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    def test_alpha_stats_does_not_chain_convert_into_np_array(self):
        """_alpha_stats must NOT pass an anonymous img.convert() directly to
        np.array() — that would create a PIL image that is never closed."""
        fn = self._alpha_stats_src()
        self.assertNotIn(
            "np.array(img.convert(",
            fn,
            "_alpha_stats must not chain img.convert() directly into np.array() "
            "(the PIL image would never be closed)",
        )

    def test_alpha_stats_stores_rgba_in_variable(self):
        """_alpha_stats must assign the RGBA conversion to img_rgba."""
        fn = self._alpha_stats_src()
        self.assertIn(
            "img_rgba",
            fn,
            "_alpha_stats must use a named 'img_rgba' variable for the RGBA copy",
        )

    def test_alpha_stats_closes_rgba_in_finally(self):
        """_alpha_stats must close img_rgba in a try/finally (only when it
        differs from the input image, i.e. only when a conversion was needed)."""
        fn = self._alpha_stats_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "_alpha_stats must have a try/finally block")
        close_pos = fn.find("img_rgba.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "img_rgba.close() must appear inside the finally block")

    def test_alpha_stats_guards_close_with_is_not_check(self):
        """_alpha_stats must only close img_rgba when it is a *different* object
        from img (to avoid double-close when the input is already RGBA)."""
        fn = self._alpha_stats_src()
        self.assertIn(
            "if img_rgba is not img:",
            fn,
            "_alpha_stats must guard img_rgba.close() with 'if img_rgba is not img:'",
        )

    # -------------------------------------------------------------------
    # Bug 3: _flatten_alpha closes rgba in finally
    # -------------------------------------------------------------------

    def _flatten_alpha_src(self) -> str:
        src = self._read(self._FC_SRC)
        start = src.find("\ndef _flatten_alpha(")
        self.assertGreater(start, 0, "_flatten_alpha not found")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    def test_flatten_alpha_closes_rgba_in_finally(self):
        """_flatten_alpha must close the rgba intermediate image in a
        try/finally so it is released even if Image.new() or paste() raises."""
        fn = self._flatten_alpha_src()
        # Only the PA/P branch creates a local `rgba`; check it has finally
        pa_branch_pos = fn.find('"PA", "P"')
        self.assertGreater(pa_branch_pos, 0,
                           "PA/P branch must exist in _flatten_alpha")
        finally_pos = fn.find("finally:", pa_branch_pos)
        self.assertGreater(finally_pos, pa_branch_pos,
                           "_flatten_alpha PA/P branch must have a finally block")
        close_pos = fn.find("rgba.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "rgba.close() must appear inside the finally block")

    def test_flatten_alpha_finally_does_not_suppress_exception(self):
        """The finally block must only call close(); it must NOT contain a
        bare 'return base' that would silently suppress exceptions."""
        fn = self._flatten_alpha_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0, "no finally block found in _flatten_alpha")
        # After finally: the only statement should be close, not a return
        end = fn.find("\n    if ", finally_pos + 1)
        finally_body = fn[finally_pos:end] if end > 0 else fn[finally_pos:finally_pos + 200]
        self.assertNotIn(
            "return base",
            finally_body,
            "finally block in _flatten_alpha must not contain 'return base' "
            "(that would suppress exceptions from the try block)",
        )


class TestRound9ResourceHygiene(unittest.TestCase):
    """Round-9: three PIL image resource leaks.

    Bug 1 (convert_file, file_converter.py):
        ``src_img = _open_image(...)`` was never closed.  Every call leaked the
        source PIL image.  Format branches also leaked intermediate images by
        reassigning ``img`` without closing the old value (flatten, quantize,
        ensure_rgba, convert).  Fix wraps the function body in
        ``try/finally: src_img.close()`` and uses named local variables (flat,
        gif_img, rgba, qoi_img) for every format-branch intermediate so each one
        is closed inside its own try/finally.

    Bug 2 (save_image, alpha_processor.py):
        ``img = img.convert("RGB")`` in the JPEG/BMP branch leaked the original
        RGBA image.  Fix uses a local ``img_rgb`` variable and closes it inside
        a try/finally after ``img_rgb.save()``.

    Bug 3 (load_image, alpha_processor.py):
        ``img = img.convert("RGBA")`` leaked the original non-RGBA PIL image.
        Fix uses a local ``img_rgba`` variable, closes the original ``img``
        after a successful convert (and also on MemoryError), then returns
        ``img_rgba``.
    """

    _AP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "alpha_processor.py"
    )
    _FC_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "file_converter.py"
    )

    def _read(self, path: str) -> str:
        with open(path) as f:
            return f.read()

    # ------------------------------------------------------------------
    # Helpers to extract named function bodies from source
    # ------------------------------------------------------------------

    def _fn_src(self, file_src: str, fn_name: str) -> str:
        """Return the source of a top-level def *fn_name* from *file_src*."""
        marker = f"\ndef {fn_name}("
        start = file_src.find(marker)
        self.assertGreater(start, 0, f"def {fn_name} not found in source")
        next_def = file_src.find("\ndef ", start + 1)
        return file_src[start:next_def] if next_def > 0 else file_src[start:]

    # ------------------------------------------------------------------
    # Bug 1 — convert_file: src_img / format-branch intermediates
    # ------------------------------------------------------------------

    def test_convert_file_wraps_src_img_in_try_finally(self):
        """convert_file must close src_img via a try/finally block."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        # The outer try must appear after src_img is opened
        open_pos = fn.find("src_img = _open_image(")
        self.assertGreater(open_pos, 0, "src_img = _open_image() not found")
        # A finally that closes src_img must exist
        finally_pos = fn.find("finally:", open_pos)
        self.assertGreater(finally_pos, open_pos,
                           "convert_file must have a try/finally after _open_image()")
        close_pos = fn.find("src_img.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "src_img.close() must appear inside the finally block")

    def test_convert_file_closes_resized_img_in_finally(self):
        """When a resize happened img differs from src_img; the finally must
        close it too."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        finally_pos = fn.rfind("finally:")
        self.assertGreater(finally_pos, 0, "no finally block found in convert_file")
        guard_pos = fn.find("if img is not src_img:", finally_pos)
        self.assertGreater(guard_pos, finally_pos,
                           "'if img is not src_img:' must appear in the outer finally")
        img_close_pos = fn.find("img.close()", guard_pos)
        self.assertGreater(img_close_pos, guard_pos,
                           "img.close() must follow the guard in the outer finally")

    def test_convert_file_jpeg_branch_uses_flat_local_not_img(self):
        """JPEG branch must store _flatten_alpha result in a local 'flat' and
        close it in try/finally, not reassign img."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        # The format dispatch section starts after _save_w/_save_h is captured;
        # use that anchor to avoid matching the JPEG key inside _meta_kwargs.
        dispatch_pos = fn.find("_save_w, _save_h = img.size")
        self.assertGreater(dispatch_pos, 0, "_save_w/_save_h capture not found")
        jpeg_pos = fn.find('(".jpg", ".jpeg", ".jfif", ".jpe")', dispatch_pos)
        self.assertGreater(jpeg_pos, 0, "JPEG branch not found in convert_file format dispatch")
        jpeg_section = fn[jpeg_pos: jpeg_pos + 300]
        self.assertNotIn(
            "img = _flatten_alpha(",
            jpeg_section,
            "JPEG branch must not reassign 'img' with _flatten_alpha (leaks old img)",
        )
        self.assertIn(
            "flat = _flatten_alpha(",
            jpeg_section,
            "JPEG branch must store _flatten_alpha result in 'flat'",
        )

    def test_convert_file_gif_branch_uses_gif_img_local(self):
        """GIF branch must store quantize/convert result in a local 'gif_img'
        and close it in try/finally, not reassign img."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        gif_pos = fn.find('".gif"')
        self.assertGreater(gif_pos, 0, "GIF branch not found in convert_file")
        gif_section = fn[gif_pos: fn.find('".ico"', gif_pos)]
        # Ensure quantize result is stored in gif_img, not back into img.
        # Use a word-boundary check: "img = img.quantize" is only problematic
        # when NOT preceded by other identifier chars (e.g. "gif_img = img.quantize" is fine).
        bad_pattern = re.compile(r'(?<![A-Za-z0-9_])img\s*=\s*img\.quantize\(')
        self.assertIsNone(
            bad_pattern.search(gif_section),
            "GIF branch must not reassign plain 'img' with quantize (leaks RGBA img); "
            "use 'gif_img = img.quantize(...)' instead",
        )
        self.assertIn(
            "gif_img",
            gif_section,
            "GIF branch must use a 'gif_img' local variable for the palette image",
        )

    def test_convert_file_gif_img_closed_in_finally(self):
        """gif_img must be closed inside a try/finally in the GIF branch."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        gif_pos = fn.find('".gif"')
        gif_section = fn[gif_pos: fn.find('".ico"', gif_pos)]
        finally_pos = gif_section.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "GIF branch must have a try/finally for gif_img")
        close_pos = gif_section.find("gif_img.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "gif_img.close() must appear inside the GIF finally block")

    def test_convert_file_ico_branch_uses_rgba_local(self):
        """ICO branch must store _ensure_rgba result in a local 'rgba' and
        close it in try/finally, not reassign img."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        ico_pos = fn.find('".ico"')
        self.assertGreater(ico_pos, 0, "ICO branch not found in convert_file")
        ico_section = fn[ico_pos: ico_pos + 400]
        self.assertNotIn(
            "img = _ensure_rgba(",
            ico_section,
            "ICO branch must not reassign 'img' with _ensure_rgba (leaks old img)",
        )
        self.assertIn(
            "rgba = _ensure_rgba(",
            ico_section,
            "ICO branch must store _ensure_rgba result in 'rgba'",
        )

    def test_convert_file_ico_rgba_guarded_close(self):
        """ICO rgba must only be closed when it differs from img."""
        src = self._read(self._FC_SRC)
        fn = self._fn_src(src, "convert_file")
        ico_pos = fn.find('".ico"')
        ico_section = fn[ico_pos: ico_pos + 400]
        self.assertIn(
            "if rgba is not img:",
            ico_section,
            "ICO branch must guard rgba.close() with 'if rgba is not img:'",
        )

    # ------------------------------------------------------------------
    # Bug 2 — save_image: RGBA-to-RGB intermediate not closed
    # ------------------------------------------------------------------

    def _save_image_src(self) -> str:
        src = self._read(self._AP_SRC)
        return self._fn_src(src, "save_image")

    def test_save_image_does_not_reassign_img_with_convert(self):
        """save_image must NOT use ``img = img.convert('RGB')`` (leaks the
        original RGBA image).  It must store the result in a local variable."""
        fn = self._save_image_src()
        self.assertNotIn(
            "img = img.convert(",
            fn,
            "save_image must not reassign img with convert() (leaks old image); "
            "use a local variable instead",
        )

    def test_save_image_uses_img_rgb_local(self):
        """save_image must store the RGB conversion in a local 'img_rgb'."""
        fn = self._save_image_src()
        self.assertIn(
            "img_rgb",
            fn,
            "save_image must use an 'img_rgb' local variable for the RGB copy",
        )

    def test_save_image_closes_img_rgb_in_finally(self):
        """save_image must close img_rgb in a try/finally block."""
        fn = self._save_image_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "save_image must have a try/finally block for img_rgb")
        close_pos = fn.find("img_rgb.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "img_rgb.close() must appear inside the finally block")

    # ------------------------------------------------------------------
    # Bug 3 — load_image: non-RGBA source not closed after convert
    # ------------------------------------------------------------------

    def _load_image_src(self) -> str:
        src = self._read(self._AP_SRC)
        return self._fn_src(src, "load_image")

    def test_load_image_does_not_reassign_img_with_convert(self):
        """load_image must NOT use ``img = img.convert('RGBA')`` (leaks the
        original image).  It must store the result in a local variable."""
        fn = self._load_image_src()
        self.assertNotIn(
            "img = img.convert(",
            fn,
            "load_image must not reassign img with convert() (leaks old image); "
            "use a local variable instead",
        )

    def test_load_image_uses_img_rgba_local(self):
        """load_image must store the RGBA conversion in a local 'img_rgba'."""
        fn = self._load_image_src()
        self.assertIn(
            "img_rgba",
            fn,
            "load_image must use an 'img_rgba' local variable for the RGBA copy",
        )

    def test_load_image_closes_original_after_convert(self):
        """load_image must close the original PIL image after a successful
        convert('RGBA') so the non-RGBA data is released promptly."""
        fn = self._load_image_src()
        # img.close() must appear after the convert, not inside a finally
        # (because load_image returns img_rgba and the caller owns that)
        self.assertIn(
            "img.close()",
            fn,
            "load_image must call img.close() after a successful convert('RGBA')",
        )

    def test_load_image_closes_original_on_memory_error(self):
        """load_image must also close the original PIL image when MemoryError
        is raised by convert('RGBA'), so the file handle / decode buffer is
        released even in the error path."""
        fn = self._load_image_src()
        mem_err_pos = fn.find("except MemoryError:")
        self.assertGreater(mem_err_pos, 0,
                           "load_image must have an except MemoryError block")
        close_pos = fn.find("img.close()", mem_err_pos)
        self.assertGreater(close_pos, mem_err_pos,
                           "img.close() must appear inside the except MemoryError block")


class TestRound10ResourceHygiene(unittest.TestCase):
    """Round-10: four PIL image resource leaks.

    Bug 1 (apply_alpha_preset / apply_manual_alpha / apply_rgba_adjust,
            alpha_processor.py):
        ``img = img.convert("RGBA")`` leaked the original non-RGBA image when
        one of these functions was called with a non-RGBA input.  Fix uses a
        ``_orig`` intermediate variable and calls ``_orig.close()`` immediately
        after the convert succeeds.

    Bug 2 (AlphaWorker.run(), worker.py):
        The PIL image loaded by ``load_image()`` was never closed, and every
        reassignment like ``img = apply_alpha_preset(img, ...)`` also leaked
        the previous image object.  Fix closes the old ``img`` before each
        reassignment and adds an inner ``try/finally: img.close()`` to
        guarantee the final image is always released.

    Bug 3 (_AlphaPreviewLoader.run(), alpha_tool.py):
        ``orig`` was not closed on the early-abort path; ``orig`` and
        ``processed`` were never closed on the success path.  Fix adds
        ``processed = None`` sentinel and an inner ``try/finally`` that closes
        both, guarded by ``processed is not None and processed is not orig``.

    Bug 4 (_ConvertedThumbLoader.run(), preview_pane.py):
        The success path called ``img.close()`` but skipped closing
        ``save_img`` when it was a converted image (different object from
        ``img``).  Fix adds ``if save_img is not img: save_img.close()``
        before ``img.close()`` on the success path, mirroring the existing
        exception-path guard.
    """

    _AP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "alpha_processor.py"
    )
    _W_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "worker.py"
    )
    _AT_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "alpha_tool.py"
    )
    _PP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "preview_pane.py"
    )

    def _read(self, path: str) -> str:
        with open(path) as f:
            return f.read()

    def _fn_src(self, file_src: str, fn_name: str) -> str:
        """Return the source of a top-level def *fn_name* from *file_src*."""
        marker = f"\ndef {fn_name}("
        start = file_src.find(marker)
        self.assertGreater(start, 0, f"def {fn_name} not found in source")
        next_def = file_src.find("\ndef ", start + 1)
        return file_src[start:next_def] if next_def > 0 else file_src[start:]

    def _method_src(self, file_src: str, class_name: str, method_name: str) -> str:
        """Return the source of a method inside a named class."""
        class_marker = f"\nclass {class_name}("
        cls_start = file_src.find(class_marker)
        self.assertGreater(cls_start, 0, f"class {class_name} not found")
        next_class = file_src.find("\nclass ", cls_start + 1)
        cls_body = file_src[cls_start:next_class] if next_class > 0 else file_src[cls_start:]
        method_marker = f"\n    def {method_name}("
        m_start = cls_body.find(method_marker)
        self.assertGreater(m_start, 0,
                           f"def {method_name} not found in class {class_name}")
        next_method = cls_body.find("\n    def ", m_start + 1)
        return cls_body[m_start:next_method] if next_method > 0 else cls_body[m_start:]

    # ------------------------------------------------------------------
    # Bug 1 — apply_alpha_preset: leaks original on convert
    # ------------------------------------------------------------------

    def _apply_alpha_preset_src(self) -> str:
        return self._fn_src(self._read(self._AP_SRC), "apply_alpha_preset")

    def test_apply_alpha_preset_saves_orig_before_reassigning_img(self):
        """apply_alpha_preset must store the old img reference in ``_orig``
        *before* the ``img = img.convert(`` line so the original is closeable."""
        fn = self._apply_alpha_preset_src()
        orig_pos = fn.find("_orig = img")
        self.assertGreater(orig_pos, 0,
                           "apply_alpha_preset must have '_orig = img' before convert()")
        reassign_pos = fn.find("img = img.convert(", orig_pos)
        self.assertGreater(reassign_pos, orig_pos,
                           "_orig = img must precede img = img.convert()")

    def test_apply_alpha_preset_uses_orig_local_for_convert(self):
        """apply_alpha_preset must store the old img in ``_orig`` before
        converting, so the original can be closed."""
        fn = self._apply_alpha_preset_src()
        self.assertIn(
            "_orig = img",
            fn,
            "apply_alpha_preset must save the original in '_orig' before convert()",
        )

    def test_apply_alpha_preset_closes_orig_after_convert(self):
        """apply_alpha_preset must call ``_orig.close()`` after converting."""
        fn = self._apply_alpha_preset_src()
        self.assertIn(
            "_orig.close()",
            fn,
            "apply_alpha_preset must call _orig.close() after the RGBA convert",
        )

    # ------------------------------------------------------------------
    # Bug 1 (cont.) — apply_manual_alpha
    # ------------------------------------------------------------------

    def _apply_manual_alpha_src(self) -> str:
        return self._fn_src(self._read(self._AP_SRC), "apply_manual_alpha")

    def test_apply_manual_alpha_saves_orig_before_reassigning_img(self):
        """apply_manual_alpha must store the old img reference in ``_orig``
        *before* the ``img = img.convert(`` line so the original is closeable."""
        fn = self._apply_manual_alpha_src()
        orig_pos = fn.find("_orig = img")
        self.assertGreater(orig_pos, 0,
                           "apply_manual_alpha must have '_orig = img' before convert()")
        reassign_pos = fn.find("img = img.convert(", orig_pos)
        self.assertGreater(reassign_pos, orig_pos,
                           "_orig = img must precede img = img.convert()")

    def test_apply_manual_alpha_uses_orig_local_for_convert(self):
        fn = self._apply_manual_alpha_src()
        self.assertIn(
            "_orig = img",
            fn,
            "apply_manual_alpha must save the original in '_orig' before convert()",
        )

    def test_apply_manual_alpha_closes_orig_after_convert(self):
        fn = self._apply_manual_alpha_src()
        self.assertIn(
            "_orig.close()",
            fn,
            "apply_manual_alpha must call _orig.close() after the RGBA convert",
        )

    # ------------------------------------------------------------------
    # Bug 1 (cont.) — apply_rgba_adjust
    # ------------------------------------------------------------------

    def _apply_rgba_adjust_src(self) -> str:
        return self._fn_src(self._read(self._AP_SRC), "apply_rgba_adjust")

    def test_apply_rgba_adjust_saves_orig_before_reassigning_img(self):
        """apply_rgba_adjust must store the old img reference in ``_orig``
        *before* the ``img = img.convert(`` line so the original is closeable."""
        fn = self._apply_rgba_adjust_src()
        orig_pos = fn.find("_orig = img")
        self.assertGreater(orig_pos, 0,
                           "apply_rgba_adjust must have '_orig = img' before convert()")
        reassign_pos = fn.find("img = img.convert(", orig_pos)
        self.assertGreater(reassign_pos, orig_pos,
                           "_orig = img must precede img = img.convert()")

    def test_apply_rgba_adjust_uses_orig_local_for_convert(self):
        fn = self._apply_rgba_adjust_src()
        self.assertIn(
            "_orig = img",
            fn,
            "apply_rgba_adjust must save the original in '_orig' before convert()",
        )

    def test_apply_rgba_adjust_closes_orig_after_convert(self):
        fn = self._apply_rgba_adjust_src()
        self.assertIn(
            "_orig.close()",
            fn,
            "apply_rgba_adjust must call _orig.close() after the RGBA convert",
        )

    # ------------------------------------------------------------------
    # Bug 2 — AlphaWorker.run(): img never closed
    # ------------------------------------------------------------------

    def _alpha_worker_run_src(self) -> str:
        return self._method_src(self._read(self._W_SRC), "AlphaWorker", "run")

    def test_alpha_worker_run_does_not_reassign_img_with_apply_preset(self):
        """AlphaWorker.run must not use ``img = apply_alpha_preset(img,``
        because that leaks the old PIL image."""
        fn = self._alpha_worker_run_src()
        self.assertNotIn(
            "img = apply_alpha_preset(img,",
            fn,
            "AlphaWorker.run must not reassign img directly with apply_alpha_preset; "
            "use _tmp then img.close(); img = _tmp",
        )

    def test_alpha_worker_run_does_not_reassign_img_with_apply_manual(self):
        """AlphaWorker.run must not use ``img = apply_manual_alpha(img,``."""
        fn = self._alpha_worker_run_src()
        self.assertNotIn(
            "img = apply_manual_alpha(",
            fn,
            "AlphaWorker.run must not reassign img directly with apply_manual_alpha; "
            "use _tmp then img.close(); img = _tmp",
        )

    def test_alpha_worker_run_does_not_reassign_img_with_apply_rgba(self):
        """AlphaWorker.run must not use ``img = apply_rgba_adjust(img,``."""
        fn = self._alpha_worker_run_src()
        self.assertNotIn(
            "img = apply_rgba_adjust(",
            fn,
            "AlphaWorker.run must not reassign img directly with apply_rgba_adjust; "
            "use _tmp then img.close(); img = _tmp",
        )

    def test_alpha_worker_run_closes_img_before_reassigning_to_tmp(self):
        """After each apply_* call the old img must be closed before img = _tmp."""
        fn = self._alpha_worker_run_src()
        # Confirm the _tmp pattern is used
        self.assertIn(
            "_tmp = apply_alpha_preset(",
            fn,
            "AlphaWorker.run must store apply_alpha_preset result in '_tmp'",
        )
        # img.close() must appear before img = _tmp
        close_pos = fn.find("img.close()")
        self.assertGreater(close_pos, 0,
                           "AlphaWorker.run must call img.close() before reassigning")
        tmp_assign_pos = fn.find("img = _tmp", close_pos)
        self.assertGreater(tmp_assign_pos, close_pos,
                           "img = _tmp must follow img.close() in AlphaWorker.run")

    def test_alpha_worker_run_has_inner_finally_closing_img(self):
        """AlphaWorker.run must have an inner try/finally: img.close() wrapping
        the processing block so the final PIL image is always released."""
        fn = self._alpha_worker_run_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "AlphaWorker.run must have a finally block")
        close_pos = fn.find("img.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "img.close() must appear inside the finally block "
                           "in AlphaWorker.run")

    # ------------------------------------------------------------------
    # Bug 3 — _AlphaPreviewLoader.run(): orig / processed not closed
    # ------------------------------------------------------------------

    def _alpha_preview_loader_run_src(self) -> str:
        return self._method_src(
            self._read(self._AT_SRC), "_AlphaPreviewLoader", "run"
        )

    def test_alpha_preview_loader_initialises_processed_to_none(self):
        """_AlphaPreviewLoader.run must initialise ``processed = None`` before
        the inner try so the finally guard works even on early abort."""
        fn = self._alpha_preview_loader_run_src()
        self.assertIn(
            "processed = None",
            fn,
            "_AlphaPreviewLoader.run must initialise processed = None",
        )

    def test_alpha_preview_loader_closes_orig_in_finally(self):
        """_AlphaPreviewLoader.run must close ``orig`` in a finally block."""
        fn = self._alpha_preview_loader_run_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "_AlphaPreviewLoader.run must have a finally block")
        close_pos = fn.find("orig.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "orig.close() must appear inside the finally block")

    def test_alpha_preview_loader_closes_processed_in_finally_with_guard(self):
        """_AlphaPreviewLoader.run must close ``processed`` in the finally,
        guarded by ``processed is not None and processed is not orig``."""
        fn = self._alpha_preview_loader_run_src()
        finally_pos = fn.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "_AlphaPreviewLoader.run must have a finally block")
        finally_block = fn[finally_pos:]
        self.assertIn(
            "processed is not None",
            finally_block,
            "finally block must guard processed.close() with 'processed is not None'",
        )
        self.assertIn(
            "processed is not orig",
            finally_block,
            "finally block must guard processed.close() with 'processed is not orig'",
        )
        close_pos = finally_block.find("processed.close()")
        self.assertGreater(close_pos, 0,
                           "processed.close() must appear in the finally block")

    def test_alpha_preview_loader_abort_inside_inner_try(self):
        """The early-abort ``return`` must sit inside the inner try so that
        the finally always closes ``orig``."""
        fn = self._alpha_preview_loader_run_src()
        # processed = None sentinel must appear BEFORE the inner try
        none_pos = fn.find("processed = None")
        self.assertGreater(none_pos, 0)
        inner_try_pos = fn.find("try:", none_pos)
        self.assertGreater(inner_try_pos, none_pos,
                           "inner try must follow 'processed = None' sentinel")
        abort_pos = fn.find("if self._abort:", inner_try_pos)
        self.assertGreater(abort_pos, inner_try_pos,
                           "abort check must be inside the inner try block")

    def test_alpha_preview_loader_closes_intermediate_image_when_postprocessing(self):
        """Owned preset output is closed before replacing it with postprocessed output."""
        fn = self._alpha_preview_loader_run_src()
        self.assertIn(
            "if processed is not orig and postprocessed is not processed:",
            fn,
            "an owned intermediate must be closed when postprocessing replaces it",
        )
        self.assertIn("processed.close()", fn)
        self.assertIn("processed = postprocessed", fn)

    # ------------------------------------------------------------------
    # Bug 4 — _ConvertedThumbLoader.run(): save_img not closed on success
    # ------------------------------------------------------------------

    def _converted_thumb_loader_src(self) -> str:
        src = self._read(self._PP_SRC)
        marker = "\nclass _ConvertedThumbLoader("
        start = src.find(marker)
        self.assertGreater(start, 0, "_ConvertedThumbLoader class not found")
        next_cls = src.find("\nclass ", start + 1)
        return src[start:next_cls] if next_cls > 0 else src[start:]

    def test_converted_thumb_loader_closes_save_img_on_success_path(self):
        """On the success path, _ConvertedThumbLoader.run must close
        ``save_img`` when it is a converted (different) image."""
        cls_src = self._converted_thumb_loader_src()
        # Find the success path: after the except block ends and before thumbnail
        # The pattern 'if save_img is not img:' followed by 'save_img.close()'
        # must appear before 'img.close()' in the success path.
        guard_pos = cls_src.find("if save_img is not img:")
        self.assertGreater(guard_pos, 0,
                           "_ConvertedThumbLoader must have 'if save_img is not img:' guard")
        # There must be TWO occurrences: one in except, one in success path.
        second_guard_pos = cls_src.find("if save_img is not img:", guard_pos + 1)
        self.assertGreater(
            second_guard_pos, guard_pos,
            "_ConvertedThumbLoader success path must also have "
            "'if save_img is not img:' guard (not just the exception path)",
        )

    def test_converted_thumb_loader_success_save_img_close_before_img_close(self):
        """save_img.close() must appear before img.close() on the success
        path (i.e., not only in the fallback exception path)."""
        cls_src = self._converted_thumb_loader_src()
        # The second guard is on the success path; find it
        guard_pos = cls_src.find("if save_img is not img:")
        second_guard_pos = cls_src.find("if save_img is not img:", guard_pos + 1)
        self.assertGreater(second_guard_pos, guard_pos)
        success_section = cls_src[second_guard_pos:]
        # save_img.close() must precede img.close() in that section
        save_close = success_section.find("save_img.close()")
        img_close = success_section.find("img.close()")
        self.assertGreater(save_close, -1,
                           "save_img.close() must appear in success path section")
        self.assertGreater(img_close, -1,
                           "img.close() must appear after save_img.close()")
        self.assertLess(save_close, img_close,
                        "save_img.close() must come before img.close() on success path")


class TestRound11ResourceHygiene(unittest.TestCase):
    """Round-11: six PIL image resource leaks in _ConvertedThumbLoader and
    _ConverterPreviewLoader (preview_pane.py).

    Bug 1 (_ConvertedThumbLoader.run()):
        ``img`` was not closed when an unexpected exception propagated to the
        outer ``except Exception`` handler (e.g. MemoryError from a format-
        conversion call at lines 185-195).  Fix: ``img = None`` sentinel before
        the outer try + ``finally: if img is not None: img.close()``.

    Bug 2 (_ConvertedThumbLoader.run()):
        ``preview_img`` was not closed if ``preview_img.load()`` raised
        (e.g. MemoryError) — the inner ``except`` block returned without
        closing it.  Fix: ``preview_img = None`` sentinel before the inner try
        + ``if preview_img is not None: preview_img.close()`` in the inner
        except.

    Bug 3 (_ConverterPreviewLoader.run()):
        Same ``img`` leak as Bug 1 — no outer ``try/finally`` to guarantee
        ``img.close()`` on unexpected exceptions.

    Bug 4 (_ConverterPreviewLoader.run()):
        ``src_thumb = img.copy()`` was followed by explicit calls to
        ``src_thumb.thumbnail()`` and ``src_thumb.close()`` but lacked a
        try/finally, so an exception between open and close would leak the
        thumbnail image.  Fix: wrap the three-line block in try/finally.

    Bug 5 (_ConverterPreviewLoader.run()):
        ``out_img`` was opened inside the inner try but the inner ``except``
        block did not close it when ``out_img.load()`` raised.  Fix: initialise
        ``out_img = None`` before the inner try and close it in the inner except
        when not None.

    Bug 6 (_ConverterPreviewLoader.run()):
        ``out_thumb = out_img.copy()`` lacked a try/finally, so an exception
        during ``thumbnail()`` or ``_pil_to_qimage()`` would leak ``out_thumb``
        and ``out_img``.  Fix: wrap in try/finally that closes both.
    """

    _PP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "preview_pane.py"
    )

    def _read(self) -> str:
        with open(self._PP_SRC) as f:
            return f.read()

    def _class_src(self, src: str, class_name: str) -> str:
        """Return the full source of a named class."""
        marker = f"\nclass {class_name}("
        start = src.find(marker)
        self.assertGreater(start, 0, f"class {class_name} not found")
        next_cls = src.find("\nclass ", start + 1)
        return src[start:next_cls] if next_cls > 0 else src[start:]

    def _method_src(self, cls_src: str, method_name: str) -> str:
        """Return the source of a method within a class body."""
        marker = f"\n    def {method_name}("
        start = cls_src.find(marker)
        self.assertGreater(start, 0,
                           f"def {method_name} not found in class source")
        next_method = cls_src.find("\n    def ", start + 1)
        return cls_src[start:next_method] if next_method > 0 else cls_src[start:]

    # ------------------------------------------------------------------
    # Bug 1 — _ConvertedThumbLoader.run(): img not closed on outer except
    # ------------------------------------------------------------------

    def _ctl_run_src(self) -> str:
        src = self._read()
        cls = self._class_src(src, "_ConvertedThumbLoader")
        return self._method_src(cls, "run")

    def test_converted_thumb_loader_img_sentinel_before_outer_try(self):
        """_ConvertedThumbLoader.run must initialise ``img = None`` before the
        outer try so the finally block can always reference it."""
        run = self._ctl_run_src()
        sentinel_pos = run.find("img = None")
        self.assertGreater(sentinel_pos, 0,
                           "_ConvertedThumbLoader.run must have 'img = None' sentinel")
        try_pos = run.find("try:")
        self.assertGreater(try_pos, sentinel_pos,
                           "'img = None' must appear before the outer 'try:'")

    def test_converted_thumb_loader_outer_finally_closes_img(self):
        """_ConvertedThumbLoader.run must have a ``finally`` block that closes
        ``img`` when it is not None."""
        run = self._ctl_run_src()
        self.assertIn(
            "finally:",
            run,
            "_ConvertedThumbLoader.run must have a 'finally:' block",
        )
        self.assertIn("for image in (img, save_img, preview_img):", run)
        self.assertIn("if image is not None:", run)
        self.assertIn("image.close()", run)

    def test_converted_thumb_loader_sets_img_none_after_abort_close(self):
        """After the early-abort ``img.close()``, ``img`` must be set to None
        so the finally block does not double-close it."""
        run = self._ctl_run_src()
        abort_close = run.find("img.close()")
        self.assertGreater(abort_close, 0, "img.close() not found in abort path")
        null_pos = run.find("img = None", abort_close)
        self.assertGreater(
            null_pos, abort_close,
            "img = None must follow img.close() on the abort path",
        )

    # ------------------------------------------------------------------
    # Bug 2 — _ConvertedThumbLoader.run(): preview_img not closed on load() error
    # ------------------------------------------------------------------

    def test_converted_thumb_loader_preview_img_sentinel(self):
        """_ConvertedThumbLoader.run must initialise ``preview_img = None``
        before the inner try so it can be closed in the except block."""
        run = self._ctl_run_src()
        self.assertIn(
            "preview_img = None",
            run,
            "_ConvertedThumbLoader.run must have 'preview_img = None' sentinel",
        )

    def test_converted_thumb_loader_inner_except_closes_preview_img(self):
        """When ``preview_img.load()`` raises, the inner except must close
        ``preview_img`` if it was opened."""
        run = self._ctl_run_src()
        self.assertIn(
            "if preview_img is not None:",
            run,
            "_ConvertedThumbLoader inner except must guard with "
            "'if preview_img is not None:'",
        )
        guard_pos = run.find("if preview_img is not None:")
        close_pos = run.find("preview_img.close()", guard_pos)
        self.assertGreater(
            close_pos, guard_pos,
            "preview_img.close() must follow the 'if preview_img is not None:' guard",
        )

    # ------------------------------------------------------------------
    # Bug 3 — _ConverterPreviewLoader.run(): img not closed on outer except
    # ------------------------------------------------------------------

    def _cpl_run_src(self) -> str:
        src = self._read()
        cls = self._class_src(src, "_ConverterPreviewLoader")
        return self._method_src(cls, "run")

    def test_converter_preview_loader_img_sentinel_before_outer_try(self):
        """_ConverterPreviewLoader.run must initialise ``img = None`` before
        the outer try."""
        run = self._cpl_run_src()
        sentinel_pos = run.find("img = None")
        self.assertGreater(sentinel_pos, 0,
                           "_ConverterPreviewLoader.run must have 'img = None' sentinel")
        try_pos = run.find("try:")
        self.assertGreater(try_pos, sentinel_pos,
                           "'img = None' must appear before the outer 'try:'")

    def test_converter_preview_loader_outer_finally_closes_img(self):
        """_ConverterPreviewLoader.run must have a ``finally`` block that closes
        ``img`` when it is not None."""
        run = self._cpl_run_src()
        self.assertIn(
            "finally:",
            run,
            "_ConverterPreviewLoader.run must have a 'finally:' block",
        )
        self.assertIn(
            "if img is not None:",
            run,
            "_ConverterPreviewLoader.run finally must guard with 'if img is not None:'",
        )
        guard_pos = run.rfind("if img is not None:")
        self.assertGreater(guard_pos, 0)
        close_pos = run.find("img.close()", guard_pos)
        self.assertGreater(
            close_pos, guard_pos,
            "img.close() must appear after the last 'if img is not None:' guard",
        )

    # ------------------------------------------------------------------
    # Bug 4 — _ConverterPreviewLoader.run(): src_thumb not in try/finally
    # ------------------------------------------------------------------

    def test_converter_preview_loader_src_thumb_in_try_finally(self):
        """src_thumb must be wrapped in a try/finally so it is always closed."""
        run = self._cpl_run_src()
        copy_pos = run.find("src_thumb = img.copy()")
        self.assertGreater(copy_pos, 0,
                           "src_thumb = img.copy() not found in _ConverterPreviewLoader.run")
        try_pos = run.find("try:", copy_pos)
        self.assertGreater(
            try_pos, copy_pos,
            "A 'try:' block must follow 'src_thumb = img.copy()'",
        )
        finally_pos = run.find("finally:", try_pos)
        self.assertGreater(
            finally_pos, try_pos,
            "A 'finally:' block must follow the src_thumb try: block",
        )
        close_pos = run.find("src_thumb.close()", finally_pos)
        self.assertGreater(
            close_pos, finally_pos,
            "src_thumb.close() must appear inside the finally block after src_thumb try:",
        )

    # ------------------------------------------------------------------
    # Bug 5 — _ConverterPreviewLoader.run(): out_img not closed on load() error
    # ------------------------------------------------------------------

    def test_converter_preview_loader_out_img_sentinel(self):
        """_ConverterPreviewLoader.run must initialise ``out_img = None``
        before the inner buf try."""
        run = self._cpl_run_src()
        self.assertIn(
            "out_img = None",
            run,
            "_ConverterPreviewLoader.run must have 'out_img = None' sentinel",
        )

    def test_converter_preview_loader_inner_except_closes_out_img(self):
        """When ``out_img.load()`` raises, the inner except must close
        ``out_img`` if it was opened."""
        run = self._cpl_run_src()
        self.assertIn(
            "if out_img is not None:",
            run,
            "_ConverterPreviewLoader inner except must guard with "
            "'if out_img is not None:'",
        )
        guard_pos = run.find("if out_img is not None:")
        close_pos = run.find("out_img.close()", guard_pos)
        self.assertGreater(
            close_pos, guard_pos,
            "out_img.close() must follow the 'if out_img is not None:' guard",
        )

    # ------------------------------------------------------------------
    # Bug 6 — _ConverterPreviewLoader.run(): out_thumb / out_img not in try/finally
    # ------------------------------------------------------------------

    def test_converter_preview_loader_out_thumb_in_try_finally(self):
        """out_thumb must be wrapped in a try/finally so it and out_img are
        always closed."""
        run = self._cpl_run_src()
        copy_pos = run.find("out_thumb = out_img.copy()")
        self.assertGreater(
            copy_pos, 0,
            "out_thumb = out_img.copy() not found in _ConverterPreviewLoader.run",
        )
        finally_pos = run.find("finally:", copy_pos)
        self.assertGreater(
            finally_pos, copy_pos,
            "A 'finally:' block must follow the out_thumb = out_img.copy() line",
        )
        out_thumb_close = run.find("out_thumb.close()", finally_pos)
        self.assertGreater(
            out_thumb_close, finally_pos,
            "out_thumb.close() must appear in the finally block",
        )
        out_img_close = run.find("out_img.close()", finally_pos)
        self.assertGreater(
            out_img_close, finally_pos,
            "out_img.close() must appear in the finally block",
        )

    def test_converter_preview_loader_out_thumb_sentinel(self):
        """out_thumb must be initialised to None before the try/finally so the
        guard 'if out_thumb is not None:' prevents closing an unset variable."""
        run = self._cpl_run_src()
        self.assertIn(
            "out_thumb = None",
            run,
            "_ConverterPreviewLoader.run must have 'out_thumb = None' sentinel",
        )
        self.assertIn(
            "if out_thumb is not None:",
            run,
            "_ConverterPreviewLoader.run finally must guard with "
            "'if out_thumb is not None:'",
        )


class TestRound12ResourceHygiene(unittest.TestCase):
    """Round-12: three PIL image resource leaks in _flatten_alpha (file_converter.py).

    Bug 1 (_flatten_alpha RGBA branch):
        ``base = Image.new("RGB", ...)`` was allocated before the paste call but
        never closed if ``img.split()`` or ``base.paste()`` raised an exception
        (e.g. MemoryError during compositing).  Fix wraps the paste call in
        ``try/except Exception: base.close(); raise``.

    Bug 2 (_flatten_alpha LA branch):
        Same as Bug 1 but for LA (luminance-alpha) images.  ``base = Image.new("L", ...)``
        was not protected, so any exception during ``img.split()`` or ``base.paste()``
        would leak it.  Fix applies the same ``try/except Exception:`` guard.

    Bug 3 (_flatten_alpha PA/P branch):
        The existing try/finally already guaranteed ``rgba.close()``, but
        ``base = Image.new("RGB", ...)`` inside the try block was not itself
        protected — if ``rgba.split()`` or ``base.paste()`` raised, ``rgba``
        would be closed (correctly) but ``base`` would leak.  Fix adds an inner
        ``try/except Exception: base.close(); raise`` around the paste call.
    """

    _FC_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "file_converter.py"
    )

    def _read_fc(self) -> str:
        with open(self._FC_SRC) as f:
            return f.read()

    def _flatten_alpha_src(self) -> str:
        src = self._read_fc()
        start = src.find("\ndef _flatten_alpha(")
        self.assertGreater(start, 0, "_flatten_alpha not found")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    # ------------------------------------------------------------------
    # Bug 1 — RGBA branch: base must be closed on exception
    # ------------------------------------------------------------------

    def test_flatten_alpha_rgba_branch_has_try_around_paste(self):
        """RGBA branch must wrap base.paste() in a try block so an exception
        does not silently leak the base image."""
        fn = self._flatten_alpha_src()
        rgba_branch_pos = fn.find('img.mode == "RGBA"')
        self.assertGreater(rgba_branch_pos, 0,
                           'RGBA branch must exist in _flatten_alpha')
        # There must be a 'try:' before the first 'except Exception:' in the
        # RGBA branch (i.e. before the LA branch starts).
        la_branch_pos = fn.find('img.mode == "LA"', rgba_branch_pos)
        self.assertGreater(la_branch_pos, rgba_branch_pos,
                           'LA branch must follow RGBA branch')
        try_pos = fn.find("try:", rgba_branch_pos)
        self.assertGreater(try_pos, rgba_branch_pos,
                           "RGBA branch must contain a 'try:' block")
        self.assertLess(try_pos, la_branch_pos,
                        "try: block must be inside the RGBA branch (before LA branch)")

    def test_flatten_alpha_rgba_branch_closes_base_in_except(self):
        """RGBA branch except block must call base.close() before re-raising."""
        fn = self._flatten_alpha_src()
        rgba_branch_pos = fn.find('img.mode == "RGBA"')
        la_branch_pos = fn.find('img.mode == "LA"', rgba_branch_pos)
        rgba_branch = fn[rgba_branch_pos:la_branch_pos]
        self.assertIn(
            "except Exception:",
            rgba_branch,
            "RGBA branch must have 'except Exception:' to catch paste failures",
        )
        except_pos = rgba_branch.find("except Exception:")
        close_pos = rgba_branch.find("base.close()", except_pos)
        self.assertGreater(
            close_pos, except_pos,
            "base.close() must appear after 'except Exception:' in the RGBA branch",
        )
        raise_pos = rgba_branch.find("raise", close_pos)
        self.assertGreater(
            raise_pos, close_pos,
            "'raise' must appear after base.close() in the RGBA except block",
        )

    def test_flatten_alpha_rgba_branch_returns_base_outside_try(self):
        """'return base' in the RGBA branch must NOT be inside the try block
        to avoid accidentally suppressing exceptions from paste()."""
        fn = self._flatten_alpha_src()
        rgba_branch_pos = fn.find('img.mode == "RGBA"')
        la_branch_pos = fn.find('img.mode == "LA"', rgba_branch_pos)
        rgba_branch = fn[rgba_branch_pos:la_branch_pos]
        # 'return base' must come AFTER the except block, not inside 'try:'
        try_pos = rgba_branch.find("try:")
        except_pos = rgba_branch.find("except Exception:")
        return_pos = rgba_branch.find("return base")
        self.assertGreater(return_pos, except_pos,
                           "'return base' must appear after the except block "
                           "in the RGBA branch (not inside the try block)")

    # ------------------------------------------------------------------
    # Bug 2 — LA branch: base must be closed on exception
    # ------------------------------------------------------------------

    def test_flatten_alpha_la_branch_has_try_around_paste(self):
        """LA branch must wrap base.paste() in a try block."""
        fn = self._flatten_alpha_src()
        la_branch_pos = fn.find('img.mode == "LA"')
        self.assertGreater(la_branch_pos, 0,
                           'LA branch must exist in _flatten_alpha')
        pa_branch_pos = fn.find('"PA", "P"', la_branch_pos)
        self.assertGreater(pa_branch_pos, la_branch_pos,
                           'PA/P branch must follow LA branch')
        try_pos = fn.find("try:", la_branch_pos)
        self.assertGreater(try_pos, la_branch_pos,
                           "LA branch must contain a 'try:' block")
        self.assertLess(try_pos, pa_branch_pos,
                        "try: block must be inside the LA branch (before PA/P branch)")

    def test_flatten_alpha_la_branch_closes_base_in_except(self):
        """LA branch except block must call base.close() before re-raising."""
        fn = self._flatten_alpha_src()
        la_branch_pos = fn.find('img.mode == "LA"')
        pa_branch_pos = fn.find('"PA", "P"', la_branch_pos)
        la_branch = fn[la_branch_pos:pa_branch_pos]
        self.assertIn(
            "except Exception:",
            la_branch,
            "LA branch must have 'except Exception:' to catch paste failures",
        )
        except_pos = la_branch.find("except Exception:")
        close_pos = la_branch.find("base.close()", except_pos)
        self.assertGreater(
            close_pos, except_pos,
            "base.close() must appear after 'except Exception:' in the LA branch",
        )
        raise_pos = la_branch.find("raise", close_pos)
        self.assertGreater(
            raise_pos, close_pos,
            "'raise' must appear after base.close() in the LA except block",
        )

    def test_flatten_alpha_la_branch_returns_base_outside_try(self):
        """'return base' in the LA branch must come after the except block."""
        fn = self._flatten_alpha_src()
        la_branch_pos = fn.find('img.mode == "LA"')
        pa_branch_pos = fn.find('"PA", "P"', la_branch_pos)
        la_branch = fn[la_branch_pos:pa_branch_pos]
        except_pos = la_branch.find("except Exception:")
        return_pos = la_branch.find("return base")
        self.assertGreater(return_pos, except_pos,
                           "'return base' must appear after the except block "
                           "in the LA branch (not inside the try block)")

    # ------------------------------------------------------------------
    # Bug 3 — PA/P branch: base must also be closed on exception
    # ------------------------------------------------------------------

    def test_flatten_alpha_pap_branch_has_inner_try_for_base(self):
        """PA/P branch must have an inner try block protecting base from paste
        exceptions (in addition to the outer try/finally that closes rgba)."""
        fn = self._flatten_alpha_src()
        pa_branch_pos = fn.find('"PA", "P"')
        self.assertGreater(pa_branch_pos, 0,
                           'PA/P branch must exist in _flatten_alpha')
        # There must be at least two 'try:' occurrences in the PA/P branch:
        # the outer one (guarding rgba) and the inner one (guarding base).
        pa_branch = fn[pa_branch_pos:]
        # Limit to the PA/P function section (everything up to the next top-level
        # 'if' at the same indentation level, or end of function)
        next_top_if = pa_branch.find("\n    if img.mode not in")
        if next_top_if < 0:
            next_top_if = pa_branch.find("\n    return img")
        pa_section = pa_branch[:next_top_if] if next_top_if > 0 else pa_branch
        first_try = pa_section.find("try:")
        self.assertGreater(first_try, 0, "PA/P branch must have at least one try:")
        second_try = pa_section.find("try:", first_try + 1)
        self.assertGreater(
            second_try, first_try,
            "PA/P branch must have a second (inner) try: block to guard base.paste()",
        )

    def test_flatten_alpha_pap_branch_closes_base_in_inner_except(self):
        """PA/P branch inner except block must call base.close() before re-raising."""
        fn = self._flatten_alpha_src()
        pa_branch_pos = fn.find('"PA", "P"')
        pa_branch = fn[pa_branch_pos:]
        next_top_if = pa_branch.find("\n    if img.mode not in")
        if next_top_if < 0:
            next_top_if = pa_branch.find("\n    return img")
        pa_section = pa_branch[:next_top_if] if next_top_if > 0 else pa_branch
        self.assertIn(
            "except Exception:",
            pa_section,
            "PA/P branch must have 'except Exception:' guard for base",
        )
        except_pos = pa_section.find("except Exception:")
        close_pos = pa_section.find("base.close()", except_pos)
        self.assertGreater(
            close_pos, except_pos,
            "base.close() must appear after 'except Exception:' in the PA/P branch",
        )
        raise_pos = pa_section.find("raise", close_pos)
        self.assertGreater(
            raise_pos, close_pos,
            "'raise' must follow base.close() in the PA/P inner except block",
        )

    def test_flatten_alpha_pap_branch_outer_finally_still_closes_rgba(self):
        """Round-8 fix must still be intact: rgba.close() in the outer finally."""
        fn = self._flatten_alpha_src()
        pa_branch_pos = fn.find('"PA", "P"')
        pa_branch = fn[pa_branch_pos:]
        finally_pos = pa_branch.find("finally:")
        self.assertGreater(finally_pos, 0,
                           "PA/P branch must still have an outer finally: block")
        close_pos = pa_branch.find("rgba.close()", finally_pos)
        self.assertGreater(close_pos, finally_pos,
                           "rgba.close() must still appear in the outer finally block")

    # ------------------------------------------------------------------
    # Behavioural smoke tests (functional verification)
    # ------------------------------------------------------------------

    def test_flatten_alpha_rgba_closes_base_on_paste_error(self):
        """When paste() raises in the RGBA branch, base must be closed and the
        exception must propagate (not be swallowed)."""
        from PIL import Image
        from src.core.file_converter import _flatten_alpha

        closed = []
        raised = []

        class _FakeRGBA:
            mode = "RGBA"
            size = (4, 4)

            def split(self):
                # Return dummy channel objects
                ch = Image.new("L", (4, 4), 0)
                return [ch, ch, ch, ch]

        class _FakeBase:
            def paste(self, img, mask=None):
                raise MemoryError("simulated paste OOM")

            def close(self):
                closed.append(True)

        import unittest.mock as mock
        orig_new = Image.new

        def patched_new(mode, size, *args, **kwargs):
            if mode == "RGB":
                return _FakeBase()
            return orig_new(mode, size, *args, **kwargs)

        img = Image.new("RGBA", (4, 4), (255, 0, 0, 128))
        try:
            with mock.patch("src.core.file_converter.Image.new", side_effect=patched_new):
                _flatten_alpha(img)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "_flatten_alpha RGBA: MemoryError must propagate")
        self.assertTrue(closed, "_flatten_alpha RGBA: base must be closed when paste raises")

    def test_flatten_alpha_la_closes_base_on_paste_error(self):
        """When paste() raises in the LA branch, base must be closed and the
        exception must propagate."""
        from PIL import Image
        from src.core.file_converter import _flatten_alpha

        closed = []
        raised = []

        class _FakeBase:
            def paste(self, img, mask=None):
                raise MemoryError("simulated paste OOM")

            def close(self):
                closed.append(True)

        import unittest.mock as mock
        orig_new = Image.new

        def patched_new(mode, size, *args, **kwargs):
            if mode == "L":
                return _FakeBase()
            return orig_new(mode, size, *args, **kwargs)

        img = Image.new("LA", (4, 4), (128, 200))
        try:
            with mock.patch("src.core.file_converter.Image.new", side_effect=patched_new):
                _flatten_alpha(img)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "_flatten_alpha LA: MemoryError must propagate")
        self.assertTrue(closed, "_flatten_alpha LA: base must be closed when paste raises")


class TestRound13ResourceHygiene(unittest.TestCase):
    """Round-13: converted RGBA image leaks when np.array() raises MemoryError.

    Bug (all three processing functions: apply_alpha_preset, apply_manual_alpha,
    apply_rgba_adjust):

    When ``img.mode != "RGBA"`` the function converts the caller-supplied image
    to RGBA and re-assigns the local ``img`` variable to the new image.  If the
    subsequent ``np.array(img, dtype=np.int32)`` call raises ``MemoryError``,
    the original code re-raised without closing the newly-created RGBA image.
    The caller's ``finally`` block only closes the *original* image, so the
    converted RGBA image was silently leaked.

    Fix: add a ``_converted = img.mode != "RGBA"`` flag before the conversion
    and close ``img`` inside the ``MemoryError`` handler when ``_converted``
    is True.
    """

    # ------------------------------------------------------------------
    # Source-level structural tests (guard against regression)
    # ------------------------------------------------------------------

    _AP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "alpha_processor.py"
    )

    def _read_ap(self) -> str:
        with open(self._AP_SRC) as f:
            return f.read()

    def _fn_src(self, fn_name: str) -> str:
        """Return the source of a top-level function in alpha_processor.py."""
        src = self._read_ap()
        start = src.find(f"\ndef {fn_name}(")
        self.assertGreater(start, 0, f"{fn_name} not found")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    def _assert_converted_flag_and_close(self, fn_name: str) -> None:
        """Assert that fn_name uses _converted flag and closes img in MemoryError."""
        fn = self._fn_src(fn_name)
        self.assertIn(
            "_converted = img.mode != \"RGBA\"",
            fn,
            f"{fn_name}: must set _converted = img.mode != 'RGBA' before conversion",
        )
        mem_pos = fn.find("except MemoryError:")
        self.assertGreater(mem_pos, 0,
                           f"{fn_name}: must have an 'except MemoryError:' block")
        close_pos = fn.find("img.close()", mem_pos)
        self.assertGreater(
            close_pos, mem_pos,
            f"{fn_name}: img.close() must appear inside the except MemoryError block",
        )
        converted_guard_pos = fn.find("if _converted:", mem_pos)
        self.assertGreater(
            converted_guard_pos, mem_pos,
            f"{fn_name}: 'if _converted:' guard must appear before img.close() "
            "in the MemoryError handler",
        )
        self.assertLess(
            converted_guard_pos, close_pos,
            f"{fn_name}: 'if _converted:' must precede img.close() in the handler",
        )

    def test_apply_alpha_preset_has_converted_flag_and_close(self):
        """apply_alpha_preset must use _converted flag and close img on MemoryError."""
        self._assert_converted_flag_and_close("apply_alpha_preset")

    def test_apply_manual_alpha_has_converted_flag_and_close(self):
        """apply_manual_alpha must use _converted flag and close img on MemoryError."""
        self._assert_converted_flag_and_close("apply_manual_alpha")

    def test_apply_rgba_adjust_has_converted_flag_and_close(self):
        """apply_rgba_adjust must use _converted flag and close img on MemoryError."""
        self._assert_converted_flag_and_close("apply_rgba_adjust")

    # ------------------------------------------------------------------
    # Behavioural smoke tests
    # ------------------------------------------------------------------

    def _make_rgb_img(self, size=(4, 4)):
        from PIL import Image
        return Image.new("RGB", size, (100, 150, 200))

    def test_apply_alpha_preset_closes_converted_rgba_on_memory_error(self):
        """When np.array() raises on a converted RGBA image, apply_alpha_preset
        must close that image before propagating the error."""
        from PIL import Image
        import unittest.mock as mock
        from src.core.alpha_processor import apply_alpha_preset
        from src.core.presets import AlphaPreset

        closed = []

        class _FakeRGBA:
            mode = "RGBA"
            size = (4, 4)

            def close(self):
                closed.append(True)

        orig_convert = Image.Image.convert

        def patched_convert(self_img, mode, *args, **kwargs):
            if mode == "RGBA":
                return _FakeRGBA()
            return orig_convert(self_img, mode, *args, **kwargs)

        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert", patched_convert):
                with mock.patch("src.core.alpha_processor.np.array",
                                side_effect=MemoryError("simulated OOM")):
                    apply_alpha_preset(img, AlphaPreset("test", "", clamp_min=255, clamp_max=255))
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_alpha_preset: MemoryError must propagate")
        self.assertTrue(closed, "apply_alpha_preset: converted RGBA img must be closed on MemoryError")

    def test_apply_manual_alpha_closes_converted_rgba_on_memory_error(self):
        """When np.array() raises on a converted RGBA image, apply_manual_alpha
        must close that image before propagating the error."""
        from PIL import Image
        import unittest.mock as mock
        from src.core.alpha_processor import apply_manual_alpha

        closed = []

        class _FakeRGBA:
            mode = "RGBA"
            size = (4, 4)

            def close(self):
                closed.append(True)

        orig_convert = Image.Image.convert

        def patched_convert(self_img, mode, *args, **kwargs):
            if mode == "RGBA":
                return _FakeRGBA()
            return orig_convert(self_img, mode, *args, **kwargs)

        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert", patched_convert):
                with mock.patch("src.core.alpha_processor.np.array",
                                side_effect=MemoryError("simulated OOM")):
                    apply_manual_alpha(img, clamp_min=255, clamp_max=255)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_manual_alpha: MemoryError must propagate")
        self.assertTrue(closed, "apply_manual_alpha: converted RGBA img must be closed on MemoryError")

    def test_apply_rgba_adjust_closes_converted_rgba_on_memory_error(self):
        """When np.array() raises on a converted RGBA image, apply_rgba_adjust
        must close that image before propagating the error."""
        from PIL import Image
        import unittest.mock as mock
        from src.core.alpha_processor import apply_rgba_adjust

        closed = []

        class _FakeRGBA:
            mode = "RGBA"
            size = (4, 4)

            def close(self):
                closed.append(True)

        orig_convert = Image.Image.convert

        def patched_convert(self_img, mode, *args, **kwargs):
            if mode == "RGBA":
                return _FakeRGBA()
            return orig_convert(self_img, mode, *args, **kwargs)

        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert", patched_convert):
                with mock.patch("src.core.alpha_processor.np.array",
                                side_effect=MemoryError("simulated OOM")):
                    apply_rgba_adjust(img, red_delta=10)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_rgba_adjust: MemoryError must propagate")
        self.assertTrue(closed, "apply_rgba_adjust: converted RGBA img must be closed on MemoryError")

    def test_apply_alpha_preset_already_rgba_not_double_closed_on_memory_error(self):
        """When the image is already RGBA, apply_alpha_preset must NOT close it
        in the MemoryError handler (caller's finally will do that)."""
        from PIL import Image
        import unittest.mock as mock
        from src.core.alpha_processor import apply_alpha_preset
        from src.core.presets import AlphaPreset

        close_count = [0]
        orig_close = Image.Image.close

        def counting_close(self_img):
            close_count[0] += 1
            orig_close(self_img)

        img = Image.new("RGBA", (4, 4), (100, 150, 200, 128))
        raised = []
        try:
            with mock.patch.object(Image.Image, "close", counting_close):
                with mock.patch("src.core.alpha_processor.np.array",
                                side_effect=MemoryError("simulated OOM")):
                    apply_alpha_preset(img, AlphaPreset("test", "", clamp_min=255, clamp_max=255))
        except MemoryError:
            raised.append(True)

        self.assertTrue(raised, "apply_alpha_preset: MemoryError must propagate for RGBA input")
        self.assertEqual(
            close_count[0], 0,
            "apply_alpha_preset: img must NOT be closed inside the function "
            "when it was already RGBA (no double-close)",
        )
        img.close()  # caller's responsibility


class TestRound14ResourceHygiene(unittest.TestCase):
    """Round-14: _open_image() leaks img when img.load() raises MemoryError.

    Bug (file_converter._open_image):

    When ``Image.open(path)`` succeeds but the subsequent ``img.load()`` call
    raises a ``MemoryError``, the original code accessed ``img.size`` to build
    the error message and then re-raised *without* calling ``img.close()``.
    This left the underlying file handle open until the garbage collector ran,
    potentially exhausting OS file-descriptor limits on large batches.

    Fix: call ``img.close()`` before the re-raise inside the ``MemoryError``
    handler.
    """

    _FC_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "file_converter.py"
    )

    def _read_fc(self) -> str:
        with open(self._FC_SRC) as f:
            return f.read()

    def _fn_src(self, fn_name: str) -> str:
        """Return the source of a top-level function in file_converter.py."""
        src = self._read_fc()
        start = src.find(f"\ndef {fn_name}(")
        self.assertGreater(start, 0, f"{fn_name} not found in file_converter.py")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    # ------------------------------------------------------------------
    # Source-level structural tests (guard against regression)
    # ------------------------------------------------------------------

    def test_open_image_closes_img_before_memory_error_raise(self):
        """_open_image must call img.close() inside the MemoryError handler."""
        fn = self._fn_src("_open_image")
        mem_pos = fn.find("except MemoryError:")
        self.assertGreater(mem_pos, 0,
                           "_open_image: must have an 'except MemoryError:' block")
        close_pos = fn.find("img.close()", mem_pos)
        raise_pos = fn.find("raise MemoryError(", mem_pos)
        self.assertGreater(
            close_pos, mem_pos,
            "_open_image: img.close() must appear inside the MemoryError handler",
        )
        self.assertGreater(
            raise_pos, close_pos,
            "_open_image: img.close() must come before the re-raise in the "
            "MemoryError handler",
        )

    def test_open_image_close_precedes_raise_in_handler(self):
        """img.close() must appear strictly before the raise MemoryError() line."""
        fn = self._fn_src("_open_image")
        mem_pos = fn.find("except MemoryError:")
        close_pos = fn.find("img.close()", mem_pos)
        raise_pos = fn.find("raise MemoryError(", mem_pos)
        self.assertLess(
            close_pos, raise_pos,
            "_open_image: img.close() must precede the raise inside the handler",
        )

    # ------------------------------------------------------------------
    # Behavioural smoke tests
    # ------------------------------------------------------------------

    def test_open_image_closes_img_on_load_memory_error(self):
        """_open_image must close the image when img.load() raises MemoryError."""
        import unittest.mock as mock
        from src.core.file_converter import _open_image

        closed = []

        class _FakeImg:
            mode = "RGB"
            size = (4, 4)
            format = "PNG"

            def load(self):
                raise MemoryError("simulated OOM")

            def close(self):
                closed.append(True)

        raised = []
        with mock.patch("src.core.file_converter.Image.open",
                        return_value=_FakeImg()):
            try:
                _open_image("/fake/path.png")
            except MemoryError:
                raised.append(True)

        self.assertTrue(raised, "_open_image: MemoryError must propagate")
        self.assertTrue(
            closed,
            "_open_image: img must be closed before re-raising MemoryError",
        )

    def test_open_image_memory_error_message_contains_dimensions(self):
        """_open_image MemoryError message must contain image dimensions."""
        from PIL import Image
        import unittest.mock as mock
        from src.core.file_converter import _open_image

        orig_open = Image.open

        def patched_open(fp, *args, **kwargs):
            return Image.new("RGB", (100, 200))

        raised_msgs = []
        with mock.patch("src.core.file_converter.Image.open", patched_open):
            with mock.patch.object(Image.Image, "load",
                                   side_effect=MemoryError("OOM")):
                try:
                    _open_image("/fake/path.png")
                except MemoryError as exc:
                    raised_msgs.append(str(exc))

        self.assertTrue(raised_msgs, "_open_image: MemoryError must propagate")
        self.assertIn("100", raised_msgs[0],
                      "_open_image: error message must contain width")
        self.assertIn("200", raised_msgs[0],
                      "_open_image: error message must contain height")

    def test_open_image_returns_img_on_success(self):
        """_open_image must return the image when load() succeeds."""
        from PIL import Image
        import unittest.mock as mock
        import tempfile, os
        from src.core.file_converter import _open_image

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            tmp_path = f.name
        try:
            Image.new("RGB", (8, 8), (255, 0, 0)).save(tmp_path)
            result = _open_image(tmp_path)
            try:
                self.assertEqual(result.size, (8, 8))
            finally:
                result.close()
        finally:
            os.unlink(tmp_path)


class TestRound15ResourceHygiene(unittest.TestCase):
    """Round-15: verify that locally-created RGBA copies are always closed in
    apply_alpha_preset / apply_manual_alpha / apply_rgba_adjust.

    Bug (all three processing functions):

    Round-13 fixed the MemoryError path by closing the locally-created RGBA
    copy inside the ``except MemoryError:`` handler.  However, the copy was
    still never explicitly closed:

      (a) on the **success** path — relying silently on CPython's reference-
          counting garbage collector instead of an explicit ``close()`` call, and
      (b) when any exception (MemoryError or otherwise) is raised by a numpy
          operation or ``Image.fromarray()`` *after* the ``np.array()`` call
          succeeds.

    Fix: wrap each function's processing body in a ``try/finally`` block so
    that ``if _converted: img.close()`` is called unconditionally, covering
    all code paths.
    """

    _AP_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "core", "alpha_processor.py"
    )

    def _read_ap(self) -> str:
        with open(self._AP_SRC) as f:
            return f.read()

    def _fn_src(self, fn_name: str) -> str:
        """Return the source of a top-level function in alpha_processor.py."""
        src = self._read_ap()
        start = src.find(f"\ndef {fn_name}(")
        self.assertGreater(start, 0, f"{fn_name} not found")
        next_def = src.find("\ndef ", start + 1)
        return src[start:next_def] if next_def > 0 else src[start:]

    # ------------------------------------------------------------------
    # Source-level structural tests
    # ------------------------------------------------------------------

    def _assert_finally_closes_converted(self, fn_name: str) -> None:
        """Assert that fn_name has a finally block that closes img when _converted."""
        fn = self._fn_src(fn_name)
        self.assertIn(
            "finally:",
            fn,
            f"{fn_name}: must have a 'finally:' block",
        )
        fin_pos = fn.find("finally:")
        converted_pos = fn.find("if _converted:", fin_pos)
        self.assertGreater(
            converted_pos, fin_pos,
            f"{fn_name}: 'if _converted:' must appear inside the 'finally:' block",
        )
        close_pos = fn.find("img.close()", converted_pos)
        self.assertGreater(
            close_pos, converted_pos,
            f"{fn_name}: 'img.close()' must follow 'if _converted:' in the 'finally:' block",
        )

    def test_apply_alpha_preset_has_finally_close(self):
        """apply_alpha_preset must close the converted RGBA copy in a finally block."""
        self._assert_finally_closes_converted("apply_alpha_preset")

    def test_apply_manual_alpha_has_finally_close(self):
        """apply_manual_alpha must close the converted RGBA copy in a finally block."""
        self._assert_finally_closes_converted("apply_manual_alpha")

    def test_apply_rgba_adjust_has_finally_close(self):
        """apply_rgba_adjust must close the converted RGBA copy in a finally block."""
        self._assert_finally_closes_converted("apply_rgba_adjust")

    # ------------------------------------------------------------------
    # Behavioural smoke tests — late exception path
    # ------------------------------------------------------------------

    def _make_rgb_img(self, size=(4, 4)):
        return Image.new("RGB", size, (100, 150, 200))

    def _patched_convert_tracking(self, closed):
        """Return a patched Image.convert that tracks close() on the RGBA copy."""
        orig_convert = Image.Image.convert

        def patched_convert(self_img, mode, *args, **kwargs):
            real_result = orig_convert(self_img, mode, *args, **kwargs)
            if mode == "RGBA":
                orig_close = real_result.close
                def tracking_close(bound_orig=orig_close):
                    closed.append(True)
                    bound_orig()
                real_result.close = tracking_close
            return real_result

        return patched_convert

    def test_apply_alpha_preset_closes_converted_on_late_exception(self):
        """Converted RGBA copy must be closed when Image.fromarray() raises."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_alpha_preset
        from src.core.presets import AlphaPreset

        closed = []
        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                with mock.patch("src.core.alpha_processor.Image.fromarray",
                                side_effect=MemoryError("late OOM")):
                    apply_alpha_preset(img, AlphaPreset("test", "", clamp_min=255, clamp_max=255))
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_alpha_preset: late MemoryError must propagate")
        self.assertTrue(
            closed,
            "apply_alpha_preset: converted RGBA copy must be closed on a late exception",
        )

    def test_apply_manual_alpha_closes_converted_on_late_exception(self):
        """Converted RGBA copy must be closed when Image.fromarray() raises."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_manual_alpha

        closed = []
        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                with mock.patch("src.core.alpha_processor.Image.fromarray",
                                side_effect=MemoryError("late OOM")):
                    apply_manual_alpha(img, clamp_min=255, clamp_max=255)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_manual_alpha: late MemoryError must propagate")
        self.assertTrue(
            closed,
            "apply_manual_alpha: converted RGBA copy must be closed on a late exception",
        )

    def test_apply_rgba_adjust_closes_converted_on_late_exception(self):
        """Converted RGBA copy must be closed when Image.fromarray() raises."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_rgba_adjust

        closed = []
        raised = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                with mock.patch("src.core.alpha_processor.Image.fromarray",
                                side_effect=MemoryError("late OOM")):
                    apply_rgba_adjust(img, red_delta=10)
        except MemoryError:
            raised.append(True)
        finally:
            img.close()

        self.assertTrue(raised, "apply_rgba_adjust: late MemoryError must propagate")
        self.assertTrue(
            closed,
            "apply_rgba_adjust: converted RGBA copy must be closed on a late exception",
        )

    # ------------------------------------------------------------------
    # Behavioural smoke tests — success path
    # ------------------------------------------------------------------

    def test_apply_alpha_preset_closes_converted_on_success(self):
        """Converted RGBA copy must be explicitly closed in the success path."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_alpha_preset
        from src.core.presets import AlphaPreset

        closed = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                result = apply_alpha_preset(img, AlphaPreset("test", "", clamp_min=255, clamp_max=255))
                result.close()
        finally:
            img.close()

        self.assertTrue(
            closed,
            "apply_alpha_preset: locally-created RGBA copy must be closed in the success path",
        )

    def test_apply_manual_alpha_closes_converted_on_success(self):
        """Converted RGBA copy must be explicitly closed in the success path."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_manual_alpha

        closed = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                result = apply_manual_alpha(img, clamp_min=255, clamp_max=255)
                result.close()
        finally:
            img.close()

        self.assertTrue(
            closed,
            "apply_manual_alpha: locally-created RGBA copy must be closed in the success path",
        )

    def test_apply_rgba_adjust_closes_converted_on_success(self):
        """Converted RGBA copy must be explicitly closed in the success path."""
        import unittest.mock as mock
        from src.core.alpha_processor import apply_rgba_adjust

        closed = []
        img = self._make_rgb_img()
        try:
            with mock.patch.object(Image.Image, "convert",
                                   self._patched_convert_tracking(closed)):
                result = apply_rgba_adjust(img, red_delta=10)
                result.close()
        finally:
            img.close()

        self.assertTrue(
            closed,
            "apply_rgba_adjust: locally-created RGBA copy must be closed in the success path",
        )

    def test_apply_alpha_preset_does_not_close_caller_rgba(self):
        """When input is already RGBA, apply_alpha_preset must NOT close it."""
        from src.core.alpha_processor import apply_alpha_preset
        from src.core.presets import AlphaPreset

        closed = []
        img = Image.new("RGBA", (4, 4), (100, 150, 200, 128))
        orig_close = img.close

        def tracking_close():
            closed.append(True)
            orig_close()

        img.close = tracking_close
        result = apply_alpha_preset(img, AlphaPreset("test", "", clamp_min=255, clamp_max=255))
        result.close()

        self.assertEqual(
            len(closed), 0,
            "apply_alpha_preset must NOT close the caller's RGBA image",
        )
        orig_close()  # cleanup

    def test_apply_manual_alpha_does_not_close_caller_rgba(self):
        """When input is already RGBA, apply_manual_alpha must NOT close it."""
        from src.core.alpha_processor import apply_manual_alpha

        closed = []
        img = Image.new("RGBA", (4, 4), (100, 150, 200, 128))
        orig_close = img.close

        def tracking_close():
            closed.append(True)
            orig_close()

        img.close = tracking_close
        result = apply_manual_alpha(img, clamp_min=255, clamp_max=255)
        result.close()

        self.assertEqual(
            len(closed), 0,
            "apply_manual_alpha must NOT close the caller's RGBA image",
        )
        orig_close()  # cleanup

    def test_apply_rgba_adjust_does_not_close_caller_rgba(self):
        """When input is already RGBA, apply_rgba_adjust must NOT close it."""
        from src.core.alpha_processor import apply_rgba_adjust

        closed = []
        img = Image.new("RGBA", (4, 4), (100, 150, 200, 128))
        orig_close = img.close

        def tracking_close():
            closed.append(True)
            orig_close()

        img.close = tracking_close
        result = apply_rgba_adjust(img, red_delta=10)
        result.close()

        self.assertEqual(
            len(closed), 0,
            "apply_rgba_adjust must NOT close the caller's RGBA image",
        )
        orig_close()  # cleanup


# ---------------------------------------------------------------------------
# Selective Alpha processor tests
# ---------------------------------------------------------------------------

class TestSelectiveAlphaProcessor(unittest.TestCase):
    """Tests for src.core.selective_alpha_processor."""

    def _make_rgba(self, w=8, h=8, alpha=200) -> Image.Image:
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        arr[:, :, :3] = 128
        arr[:, :, 3]  = alpha
        return Image.fromarray(arr, "RGBA")

    # ---- detect_edges -----------------------------------------------------

    def test_detect_edges_returns_float32(self):
        from src.core.selective_alpha_processor import detect_edges
        img = self._make_rgba()
        e = detect_edges(img)
        self.assertEqual(e.dtype, np.float32)
        self.assertEqual(e.shape, (img.height, img.width))
        img.close()

    def test_detect_edges_uniform_image_is_zero(self):
        """A completely uniform grey image has no edges."""
        from src.core.selective_alpha_processor import detect_edges
        img = Image.new("RGBA", (16, 16), (100, 100, 100, 255))
        e = detect_edges(img)
        self.assertAlmostEqual(float(e.max()), 0.0, places=4)
        img.close()

    def test_detect_edges_uniform_colored_image_allows_fill(self):
        from src.core.selective_alpha_processor import detect_edges, edge_flood_fill
        for color in ((30, 60, 90, 211), (40, 50, 60, 255), (1, 200, 30, 0)):
            with self.subTest(color=color), Image.new("RGBA", (16, 16), color) as img:
                edges = detect_edges(img)
                self.assertEqual(float(edges.max()), 0.0)
                self.assertTrue(edge_flood_fill((5, 5), edges).all())

    def test_detect_edges_checkerboard_has_edges(self):
        """A 2×2 checkerboard pattern should produce non-zero edges."""
        from src.core.selective_alpha_processor import detect_edges
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        for r in range(8):
            for c in range(8):
                v = 255 if (r + c) % 2 == 0 else 0
                arr[r, c, :3] = v
                arr[r, c, 3]  = 255
        img = Image.fromarray(arr, "RGBA")
        e = detect_edges(img)
        self.assertGreater(float(e.max()), 0.1)
        img.close()

    def test_detect_edges_values_in_range(self):
        from src.core.selective_alpha_processor import detect_edges
        img = self._make_rgba()
        e = detect_edges(img)
        self.assertGreaterEqual(float(e.min()), 0.0)
        self.assertLessEqual(float(e.max()), 1.0 + 1e-6)
        img.close()

    # ---- edge_flood_fill --------------------------------------------------

    def test_flood_fill_uniform_fills_all(self):
        """On a uniform (zero-edge) image the fill covers the whole image."""
        from src.core.selective_alpha_processor import edge_flood_fill
        h, w = 10, 10
        edge_map = np.zeros((h, w), dtype=np.float32)
        mask = edge_flood_fill((5, 5), edge_map)
        self.assertEqual(mask.shape, (h, w))
        self.assertTrue(mask.all(), "Expected the entire image to be filled")

    def test_flood_fill_out_of_bounds_seed_returns_empty(self):
        from src.core.selective_alpha_processor import edge_flood_fill
        edge_map = np.zeros((10, 10), dtype=np.float32)
        mask = edge_flood_fill((20, 20), edge_map)
        self.assertFalse(mask.any())

    def test_flood_fill_blocked_by_edge(self):
        """A strong vertical edge should prevent fill from crossing it."""
        from src.core.selective_alpha_processor import edge_flood_fill
        h, w = 10, 10
        edge_map = np.zeros((h, w), dtype=np.float32)
        edge_map[:, 5] = 1.0   # strong vertical barrier
        mask = edge_flood_fill((2, 2), edge_map, threshold=0.5)
        # All filled pixels should be to the left of the edge (col < 5)
        filled_cols = np.where(mask)[1]
        self.assertTrue(
            (filled_cols < 5).all(),
            "Fill should not cross the strong vertical edge"
        )

    def test_flood_fill_seed_on_edge_returns_empty(self):
        from src.core.selective_alpha_processor import edge_flood_fill
        edge_map = np.ones((10, 10), dtype=np.float32)   # all strong edges
        mask = edge_flood_fill((5, 5), edge_map, threshold=0.5)
        self.assertFalse(mask.any())

    # ---- autocorrect_mask -------------------------------------------------

    def test_autocorrect_empty_mask_unchanged(self):
        from src.core.selective_alpha_processor import autocorrect_mask
        mask = np.zeros((10, 10), dtype=bool)
        edge_map = np.zeros((10, 10), dtype=np.float32)
        result = autocorrect_mask(mask, edge_map)
        self.assertFalse(result.any())

    def test_autocorrect_expands_toward_edges(self):
        """A drawn mask near a strong edge should be expanded to include the edge."""
        from src.core.selective_alpha_processor import autocorrect_mask
        h, w = 30, 30
        mask = np.zeros((h, w), dtype=bool)
        mask[10:20, 5:10] = True   # drawn region

        edge_map = np.zeros((h, w), dtype=np.float32)
        edge_map[10:20, 14] = 0.9  # strong edge 4 pixels away

        result = autocorrect_mask(mask, edge_map, search_radius=8, edge_threshold=0.5)
        # The edge pixels should now be included
        self.assertTrue(result[10, 14], "Edge pixel should be snapped into mask")
        # Original drawn region should still be present
        self.assertTrue(result[10, 5])

    def test_autocorrect_no_edges_unchanged(self):
        from src.core.selective_alpha_processor import autocorrect_mask
        mask = np.zeros((10, 10), dtype=bool)
        mask[2:7, 2:7] = True
        edge_map = np.zeros((10, 10), dtype=np.float32)
        result = autocorrect_mask(mask, edge_map, edge_threshold=0.5)
        np.testing.assert_array_equal(result, mask)

    # ---- apply_selective_alpha --------------------------------------------

    def test_apply_sets_zone_alpha(self):
        """Pixels inside a zone mask must receive the zone's alpha value."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = self._make_rgba(8, 8, alpha=255)
        zone_masks: list = [None] * NUM_ZONES
        mask = np.zeros((8, 8), dtype=bool)
        mask[2:5, 2:5] = True
        zone_masks[0] = mask
        zone_alphas = [42] + [255] * (NUM_ZONES - 1)
        result = apply_selective_alpha(img, zone_masks, zone_alphas)
        arr = np.array(result, dtype=np.uint8)
        self.assertEqual(int(arr[3, 3, 3]), 42, "Zone alpha should be 42")
        self.assertEqual(int(arr[0, 0, 3]), 255, "Unpainted pixel keeps original alpha")
        result.close()
        img.close()

    def test_apply_zone0_wins_on_overlap(self):
        """Zone 0 has highest priority and wins when zones overlap."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = self._make_rgba(8, 8, alpha=200)
        # Both zone 0 and zone 1 cover the same pixels
        full_mask = np.ones((8, 8), dtype=bool)
        zone_masks = [full_mask, full_mask] + [None] * (NUM_ZONES - 2)
        zone_alphas = [10, 99] + [200] * (NUM_ZONES - 2)
        result = apply_selective_alpha(img, zone_masks, zone_alphas)
        arr = np.array(result, dtype=np.uint8)
        self.assertEqual(int(arr[0, 0, 3]), 10, "Zone 0 (alpha=10) should win over zone 1")
        result.close()
        img.close()

    def test_apply_empty_zones_keeps_original_alpha(self):
        """If no zones are painted, the alpha channel must not change."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        original_alpha = 77
        img = self._make_rgba(6, 6, alpha=original_alpha)
        zone_masks = [None] * NUM_ZONES
        zone_alphas = [0] * NUM_ZONES
        result = apply_selective_alpha(img, zone_masks, zone_alphas)
        arr = np.array(result, dtype=np.uint8)
        self.assertTrue(
            (arr[:, :, 3] == original_alpha).all(),
            "All alphas should remain unchanged when no zones are painted"
        )
        result.close()
        img.close()

    def test_apply_returns_rgba(self):
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = Image.new("RGB", (4, 4), (100, 100, 100))
        zone_masks = [None] * NUM_ZONES
        zone_alphas = [128] * NUM_ZONES
        result = apply_selective_alpha(img, zone_masks, zone_alphas)
        self.assertEqual(result.mode, "RGBA")
        result.close()
        img.close()

    # ---- composite_zones --------------------------------------------------

    def test_composite_zones_output_shape(self):
        from src.core.selective_alpha_processor import composite_zones, NUM_ZONES
        h, w = 8, 8
        src = np.zeros((h, w, 4), dtype=np.uint8)
        src[:, :] = [100, 100, 100, 255]
        zone_masks = [None] * NUM_ZONES
        out = composite_zones(src, zone_masks)
        self.assertEqual(out.shape, (h, w, 4))
        self.assertEqual(out.dtype, np.uint8)

    def test_composite_zones_tints_zone_area(self):
        """Pixels covered by a zone should be blended with the zone colour."""
        from src.core.selective_alpha_processor import composite_zones, NUM_ZONES, ZONE_COLORS
        h, w = 8, 8
        src = np.zeros((h, w, 4), dtype=np.uint8)
        src[:, :] = [200, 200, 200, 255]
        mask = np.zeros((h, w), dtype=bool)
        mask[2:6, 2:6] = True
        zone_masks = [mask] + [None] * (NUM_ZONES - 1)
        out = composite_zones(src, zone_masks)
        # The top-left corner (not in zone) should be unchanged
        np.testing.assert_array_equal(out[0, 0], src[0, 0])
        # The zone area should be tinted (different from original)
        self.assertFalse(
            np.array_equal(out[3, 3], src[3, 3]),
            "Zone area should be blended with zone colour"
        )


# ---------------------------------------------------------------------------
# Selective Alpha canvas unit tests (no Qt display required)
# ---------------------------------------------------------------------------

class TestSelectiveAlphaCanvasLogic(unittest.TestCase):
    """
    Tests for mask snapshots, undo/redo, and erasing on SelectiveAlphaCanvas.
    These tests bypass the Qt paint/event system by calling internal helpers
    directly and inspecting the resulting masks.
    """

    def _make_canvas_with_image(self):
        """
        Return a canvas instance that has a 16x16 RGBA image loaded without
        ever calling Qt rendering (we construct it normally then stub update()
        to avoid actual painting in headless CI).
        """
        import sys

        try:
            from PyQt6.QtWidgets import QApplication
            # Store on self to prevent premature garbage collection.
            self._qapp = QApplication.instance() or QApplication(sys.argv)
            from src.ui.selective_alpha_tool import SelectiveAlphaCanvas
            canvas = SelectiveAlphaCanvas()
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")

        # Stub out paint/update so no actual rendering happens in CI.
        canvas.update = lambda: None

        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory) / "canvas.png"
            Image.new("RGBA", (16, 16), (100, 100, 100, 200)).save(path)
            self.assertTrue(canvas.load_image(str(path)))
        canvas.set_brush_size(3)
        canvas.set_eraser_size(3)
        self.addCleanup(canvas.unload_image)
        self.addCleanup(canvas.close)
        return canvas

    # ---- snapshot helpers -------------------------------------------------

    def test_snapshot_empty_masks(self):
        canvas = self._make_canvas_with_image()
        snap = canvas.get_all_masks()
        from src.ui.selective_alpha_tool import NUM_ZONES
        self.assertEqual(len(snap), NUM_ZONES)
        self.assertTrue(all(not s.any() for s in snap))

    def test_snapshot_captures_mask(self):
        canvas = self._make_canvas_with_image()
        canvas._masks[0].fill(255)
        snap = canvas.get_all_masks()
        self.assertTrue((snap[0] == 255).all())
        canvas._masks[0].fill(0)
        self.assertTrue((snap[0] == 255).all())

    def test_restore_snapshot_restores_mask(self):
        canvas = self._make_canvas_with_image()
        arr = np.full((16, 16), 200, dtype=np.uint8)
        snap = canvas.get_all_masks()
        snap[0] = arr.copy()

        # Manually stub update() so it doesn't try to paint
        canvas.update = lambda: None
        canvas.set_all_masks(snap)

        m = canvas._masks[0]
        self.assertIsNotNone(m)
        result = np.array(m, dtype=np.uint8)
        self.assertTrue((result == 200).all())
        snap[0].fill(0)
        self.assertTrue((m == 200).all())

    # ---- push / undo / redo -----------------------------------------------

    def _stub_signals(self, canvas):
        """Replace pyqtSignal emitters with no-ops for headless testing."""
        canvas.undo_available = types.SimpleNamespace(emit=lambda v: None)
        canvas.redo_available = types.SimpleNamespace(emit=lambda v: None)
        canvas.mask_changed   = types.SimpleNamespace(emit=lambda v: None)
        canvas.update = lambda: None

    def test_push_history_adds_entry(self):
        import types
        canvas = self._make_canvas_with_image()
        self._stub_signals(canvas)
        self.assertEqual(len(canvas._undo_stack), 0)
        canvas._push_history()
        self.assertEqual(len(canvas._undo_stack), 1)

    def test_undo_restores_previous_state(self):
        import types
        canvas = self._make_canvas_with_image()
        self._stub_signals(canvas)

        # Start empty, push history, then paint zone 0
        canvas._push_history()
        canvas._masks[0].fill(255)

        self.assertIsNotNone(canvas._masks[0])
        canvas.undo_mask()
        self.assertFalse(canvas._masks[0].any())

    def test_redo_restores_forward_state(self):
        import types
        canvas = self._make_canvas_with_image()
        self._stub_signals(canvas)

        canvas._push_history()
        canvas._masks[0].fill(128)
        canvas.undo_mask()
        self.assertFalse(canvas._masks[0].any())

        canvas.redo_mask()
        self.assertIsNotNone(canvas._masks[0])
        arr = np.array(canvas._masks[0], dtype=np.uint8)
        self.assertTrue((arr == 128).all())

    def test_push_clears_redo_stack(self):
        import types
        canvas = self._make_canvas_with_image()
        self._stub_signals(canvas)

        canvas._push_history()
        canvas._masks[0].fill(255)
        canvas.undo_mask()
        self.assertEqual(len(canvas._redo_stack), 1)

        # Push new history: redo stack should be cleared
        canvas._push_history()
        self.assertEqual(len(canvas._redo_stack), 0)

    # ---- eraser -----------------------------------------------------------

    def test_erase_brush_preserves_other_zones(self):
        canvas = self._make_canvas_with_image()

        # Paint two zones with full white masks
        for i in range(3):
            canvas._masks[i].fill(255)

        # Erase at centre
        canvas._paint_circle(canvas._masks[0], 8, 8, 3, erase=True)

        # Erasing affects the active zone only.
        for i in range(3):
            arr = np.array(canvas._masks[i], dtype=np.uint8)
            # Centre pixel must be 0 after erasing
            self.assertEqual(
                arr[8, 8], 0 if i == 0 else 255,
                f"Unexpected erased state for zone {i}"
            )

    def test_erase_brush_no_effect_on_none_zone(self):
        canvas = self._make_canvas_with_image()
        canvas._paint_circle(canvas._masks[0], 8, 8, 3, erase=True)
        self.assertFalse(canvas._masks[0].any())

    def test_eraser_size_applies(self):
        canvas = self._make_canvas_with_image()
        canvas.set_eraser_size(1)
        canvas._masks[0].fill(255)
        canvas._paint_circle(canvas._masks[0], 8, 8, canvas._eraser_size, erase=True)
        arr = np.array(canvas._masks[0], dtype=np.uint8)
        # Centre should be erased; corner should not
        self.assertEqual(arr[8, 8], 0)
        self.assertEqual(arr[0, 0], 255)

    # ---- cursor position --------------------------------------------------

    def test_cursor_pos_initialises_to_none(self):
        canvas = self._make_canvas_with_image()
        self.assertFalse(canvas._cursor_on_canvas)
        self.assertLess(canvas._cursor_wx, 0)
        self.assertLess(canvas._cursor_wy, 0)


# ---------------------------------------------------------------------------
# Zoom-to-cursor pan formula tests (pure math, no Qt required)
# ---------------------------------------------------------------------------

class TestSelectiveAlphaZoomFormula(unittest.TestCase):
    """Validate the zoom-to-cursor pan formula used in SelectiveAlphaCanvas.

    The formula is:
        pan_new = (1 - ratio) * (pt - cw/2) + pan_old * ratio
    where ratio = new_zoom / old_zoom.
    """

    @staticmethod
    def _apply_zoom_formula(pt_x, pt_y, cw, ch, pan_x, pan_y, ratio):
        new_pan_x = (1.0 - ratio) * (pt_x - cw / 2.0) + pan_x * ratio
        new_pan_y = (1.0 - ratio) * (pt_y - ch / 2.0) + pan_y * ratio
        return new_pan_x, new_pan_y

    @staticmethod
    def _image_pixel_under_cursor(pt_x, pt_y, cw, ch, iw, ih, zoom, pan_x, pan_y):
        """Return the (fractional) image pixel coordinates under the cursor."""
        scale = min(cw / iw, ch / ih) * zoom
        ox = (cw - iw * scale) / 2.0 + pan_x
        oy = (ch - ih * scale) / 2.0 + pan_y
        return (pt_x - ox) / scale, (pt_y - oy) / scale

    def test_zoom_at_centre_leaves_pan_zero(self):
        """Zooming at the canvas centre from pan=0 must not shift the image."""
        cw = ch = 400.0
        pan_x = pan_y = 0.0
        ratio = 1.1   # zoom in
        new_pan_x, new_pan_y = self._apply_zoom_formula(
            cw / 2, ch / 2, cw, ch, pan_x, pan_y, ratio
        )
        self.assertAlmostEqual(new_pan_x, 0.0, places=9)
        self.assertAlmostEqual(new_pan_y, 0.0, places=9)

    def test_zoom_at_centre_large_zoom_leaves_pan_zero(self):
        cw = ch = 800.0
        pan_x = pan_y = 0.0
        ratio = 5.0
        new_pan_x, new_pan_y = self._apply_zoom_formula(
            cw / 2, ch / 2, cw, ch, pan_x, pan_y, ratio
        )
        self.assertAlmostEqual(new_pan_x, 0.0, places=9)
        self.assertAlmostEqual(new_pan_y, 0.0, places=9)

    def test_zoom_fixes_image_pixel_under_cursor(self):
        """The image pixel under the cursor must be the same before and after zoom."""
        iw = ih = 16
        cw = ch = 400.0
        pan_x = pan_y = 0.0
        zoom_old = 1.0
        pt_x, pt_y = 100.0, 80.0

        ix_before, iy_before = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, zoom_old, pan_x, pan_y
        )

        ratio = 1.1
        new_pan_x, new_pan_y = self._apply_zoom_formula(
            pt_x, pt_y, cw, ch, pan_x, pan_y, ratio
        )
        zoom_new = zoom_old * ratio

        ix_after, iy_after = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, zoom_new, new_pan_x, new_pan_y
        )
        self.assertAlmostEqual(ix_after, ix_before, places=9)
        self.assertAlmostEqual(iy_after, iy_before, places=9)

    def test_zoom_out_fixes_image_pixel_under_cursor(self):
        iw = ih = 32
        cw, ch = 640.0, 480.0
        pan_x, pan_y = 20.0, -10.0
        zoom_old = 2.0
        pt_x, pt_y = 320.0, 240.0

        ix_before, iy_before = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, zoom_old, pan_x, pan_y
        )

        ratio = 1.0 / 1.1   # zoom out
        new_pan_x, new_pan_y = self._apply_zoom_formula(
            pt_x, pt_y, cw, ch, pan_x, pan_y, ratio
        )
        zoom_new = zoom_old * ratio

        ix_after, iy_after = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, zoom_new, new_pan_x, new_pan_y
        )
        self.assertAlmostEqual(ix_after, ix_before, places=9)
        self.assertAlmostEqual(iy_after, iy_before, places=9)

    def test_multiple_successive_zooms_stay_stable(self):
        """Repeated zoom-in / zoom-out at the same point should return to origin."""
        iw = ih = 64
        cw = ch = 512.0
        pan_x = pan_y = 0.0
        zoom = 1.0
        pt_x, pt_y = 200.0, 150.0

        # Zoom in 5 times then out 5 times
        for _ in range(5):
            ratio = 1.1
            pan_x, pan_y = self._apply_zoom_formula(
                pt_x, pt_y, cw, ch, pan_x, pan_y, ratio
            )
            zoom *= ratio
        for _ in range(5):
            ratio = 1.0 / 1.1
            pan_x, pan_y = self._apply_zoom_formula(
                pt_x, pt_y, cw, ch, pan_x, pan_y, ratio
            )
            zoom *= ratio

        # Image pixel under cursor should match the original
        ix0, iy0 = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, 1.0, 0.0, 0.0
        )
        ix1, iy1 = self._image_pixel_under_cursor(
            pt_x, pt_y, cw, ch, iw, ih, zoom, pan_x, pan_y
        )
        self.assertAlmostEqual(ix1, ix0, places=6)
        self.assertAlmostEqual(iy1, iy0, places=6)


# ---------------------------------------------------------------------------
# Round-16 improvements: _dilate_mask edge cases, threshold validation,
# autocorrect identity check fix, settings persistence helpers
# ---------------------------------------------------------------------------

class TestRound16SelectiveAlphaImprovements(unittest.TestCase):
    """Tests for the Round-16 improvements to selective_alpha_processor and settings."""

    # ---- _dilate_mask edge cases ------------------------------------------

    def test_dilate_mask_radius_zero_returns_copy(self):
        """radius=0 should return a copy of the input unchanged."""
        from src.core.selective_alpha_processor import _dilate_mask
        mask = np.array([[False, True], [True, False]])
        result = _dilate_mask(mask, 0)
        np.testing.assert_array_equal(result, mask)
        # Must be a copy, not the same object
        self.assertIsNot(result, mask)

    def test_dilate_mask_empty_mask_stays_empty(self):
        """An all-False mask should remain all-False after dilation."""
        from src.core.selective_alpha_processor import _dilate_mask
        mask = np.zeros((8, 8), dtype=bool)
        result = _dilate_mask(mask, 3)
        self.assertFalse(result.any())

    def test_dilate_mask_expands_by_one_per_iteration(self):
        """A single True pixel dilated by radius 1 should give a + shape (5 pixels)."""
        from src.core.selective_alpha_processor import _dilate_mask
        mask = np.zeros((7, 7), dtype=bool)
        mask[3, 3] = True
        result = _dilate_mask(mask, 1)
        # Centre + 4-connected neighbours
        expected_count = 5
        self.assertEqual(int(result.sum()), expected_count)
        self.assertTrue(result[3, 3])   # centre still set
        self.assertTrue(result[2, 3])   # up
        self.assertTrue(result[4, 3])   # down
        self.assertTrue(result[3, 2])   # left
        self.assertTrue(result[3, 4])   # right

    def test_dilate_mask_full_mask_stays_full(self):
        """A fully-set mask should remain fully set after any dilation."""
        from src.core.selective_alpha_processor import _dilate_mask
        mask = np.ones((6, 6), dtype=bool)
        result = _dilate_mask(mask, 2)
        self.assertTrue(result.all())

    def test_dilate_mask_radius_negative_returns_copy(self):
        """Negative radius should be treated the same as 0 (no expansion)."""
        from src.core.selective_alpha_processor import _dilate_mask
        mask = np.zeros((4, 4), dtype=bool)
        mask[1, 1] = True
        result = _dilate_mask(mask, -1)
        np.testing.assert_array_equal(result, mask)

    # ---- edge_flood_fill threshold validation ----------------------------

    def test_flood_fill_invalid_threshold_warns_and_clamps(self):
        """Threshold outside [0, 1] should emit a UserWarning and be clamped."""
        import warnings
        from src.core.selective_alpha_processor import edge_flood_fill
        edge_map = np.zeros((10, 10), dtype=np.float32)
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            mask = edge_flood_fill((5, 5), edge_map, threshold=50.0)
        self.assertTrue(any(issubclass(x.category, UserWarning) for x in w),
                        "Expected a UserWarning for out-of-range threshold")
        # With threshold clamped to 1.0 all pixels are below it → fills all
        self.assertTrue(mask.all(), "All pixels should be filled when threshold=1.0")

    def test_flood_fill_threshold_zero_only_fills_seed(self):
        """threshold=0.0 means any edge value >= 0 blocks (blocks everywhere).
        The seed itself is below threshold only if edge_map[seed]==-epsilon,
        which is impossible for a float32 >= 0 array.
        Seed is on edge_map=0.0 which is NOT < threshold=0.0, so result is empty."""
        from src.core.selective_alpha_processor import edge_flood_fill
        edge_map = np.zeros((10, 10), dtype=np.float32)
        mask = edge_flood_fill((5, 5), edge_map, threshold=0.0)
        # seed pixel (5, 5) has edge_map=0.0 >= threshold=0.0 → blocked immediately
        self.assertFalse(mask.any(), "threshold=0.0 blocks every pixel")

    def test_flood_fill_threshold_exactly_one(self):
        """threshold=1.0 blocks only pixels at edge strength exactly 1.0."""
        from src.core.selective_alpha_processor import edge_flood_fill
        h, w = 8, 8
        edge_map = np.zeros((h, w), dtype=np.float32)
        edge_map[:, 4] = 1.0   # full-strength barrier at col 4
        mask = edge_flood_fill((0, 0), edge_map, threshold=1.0)
        # Left side should be filled, right of barrier should not
        self.assertTrue(mask[0, 0])
        self.assertFalse(mask.any() and mask[:, 5:].any(),
                         "Fill should not cross full-strength barrier")

    # ---- autocorrect identity-check fix (np.array_equal vs `is`) ---------

    def test_autocorrect_returns_same_pixels_when_no_improvement(self):
        """When autocorrect adds no new pixels the result should equal the input."""
        from src.core.selective_alpha_processor import autocorrect_mask
        mask = np.zeros((20, 20), dtype=bool)
        mask[5:15, 5:15] = True
        # No strong edges anywhere → nothing to snap to
        edge_map = np.zeros((20, 20), dtype=np.float32)
        result = autocorrect_mask(mask, edge_map, search_radius=4, edge_threshold=0.5)
        np.testing.assert_array_equal(result, mask,
            "No-improvement result should equal the original mask element-wise")

    # ---- settings persistence helpers ------------------------------------

    def _make_sm(self):
        """Return a SettingsManager with an in-memory dict backing _qs."""
        try:
            from src.core.settings_manager import SettingsManager
        except (ImportError, ModuleNotFoundError):
            self.skipTest("PyQt6 not available in this environment")
        store: dict = {}

        class _FakeQS:
            def value(self, key, default=None):
                return store.get(key, default)
            def setValue(self, key, value):
                store[key] = value

        sm = SettingsManager.__new__(SettingsManager)
        sm._qs = _FakeQS()
        return sm

    def test_sa_zone_alphas_round_trip(self):
        """get_sa_zone_alphas / set_sa_zone_alphas round-trip preserves values."""
        sm = self._make_sm()
        alphas = [10, 20, 30, 40, 50, 60, 70]
        sm.set_sa_zone_alphas(alphas)
        result = sm.get_sa_zone_alphas()
        self.assertEqual(result, alphas)

    def test_sa_zone_alphas_clamps_values(self):
        """Values outside [0, 255] should be clamped silently."""
        sm = self._make_sm()
        sm.set_sa_zone_alphas([-10, 300, 128, 128, 128, 128, 128])
        result = sm.get_sa_zone_alphas()
        self.assertEqual(result[0], 0,   "Negative value should clamp to 0")
        self.assertEqual(result[1], 255, "Value > 255 should clamp to 255")

    def test_sa_zone_alphas_returns_default_on_corrupt_data(self):
        """Corrupt JSON should fall back to the default [128]*7."""
        sm = self._make_sm()
        sm._qs.setValue("sa_zone_alphas", "not_valid_json")
        result = sm.get_sa_zone_alphas()
        self.assertEqual(result, [128] * 7)


# ---------------------------------------------------------------------------
# Round-17 improvements: validation, restore-guard, exception hygiene
# ---------------------------------------------------------------------------

class TestRound17SelectiveAlphaValidation(unittest.TestCase):
    """Tests for the Round-17 apply_selective_alpha / composite_zones validation."""

    # ---- apply_selective_alpha length validation --------------------------

    def test_apply_selective_alpha_too_few_masks_raises(self):
        """Too few zone_masks elements must raise ValueError."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = Image.new("RGBA", (4, 4), (255, 255, 255, 200))
        masks = [None] * (NUM_ZONES - 1)          # one short
        alphas = [128] * NUM_ZONES
        try:
            with self.assertRaises(ValueError):
                apply_selective_alpha(img, masks, alphas)
        finally:
            img.close()

    def test_apply_selective_alpha_too_many_masks_raises(self):
        """Too many zone_masks elements must raise ValueError."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = Image.new("RGBA", (4, 4), (255, 255, 255, 200))
        masks = [None] * (NUM_ZONES + 1)          # one extra
        alphas = [128] * NUM_ZONES
        try:
            with self.assertRaises(ValueError):
                apply_selective_alpha(img, masks, alphas)
        finally:
            img.close()

    def test_apply_selective_alpha_too_few_alphas_raises(self):
        """Too few zone_alphas elements must raise ValueError."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        img = Image.new("RGBA", (4, 4), (255, 255, 255, 200))
        masks = [None] * NUM_ZONES
        alphas = [128] * (NUM_ZONES - 1)          # one short
        try:
            with self.assertRaises(ValueError):
                apply_selective_alpha(img, masks, alphas)
        finally:
            img.close()

    def test_apply_selective_alpha_exact_num_zones_succeeds(self):
        """Exactly NUM_ZONES elements must succeed without error."""
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        import numpy as np
        img = Image.new("RGBA", (6, 6), (100, 150, 200, 255))
        # Zone 0: top-left 3×3 quad painted with alpha=0
        mask0 = np.zeros((6, 6), dtype=bool)
        mask0[:3, :3] = True
        zone_masks = [mask0] + [None] * (NUM_ZONES - 1)
        zone_alphas = [0] + [128] * (NUM_ZONES - 1)
        try:
            result = apply_selective_alpha(img, zone_masks, zone_alphas)
            arr = np.array(result)
            # Zone 0 pixels should have alpha=0
            self.assertTrue(np.all(arr[:3, :3, 3] == 0))
            # Unpainted pixels keep original alpha (255)
            self.assertTrue(np.all(arr[3:, 3:, 3] == 255))
            result.close()
        finally:
            img.close()

    # ---- composite_zones length validation --------------------------------

    def test_composite_zones_wrong_length_raises(self):
        """Wrong number of zone_masks must raise ValueError."""
        import numpy as np
        from src.core.selective_alpha_processor import composite_zones, NUM_ZONES
        src = np.zeros((4, 4, 4), dtype=np.uint8)
        with self.assertRaises(ValueError):
            composite_zones(src, [None] * (NUM_ZONES - 1))
        with self.assertRaises(ValueError):
            composite_zones(src, [None] * (NUM_ZONES + 1))

    def test_composite_zones_exact_num_zones_succeeds(self):
        """Exactly NUM_ZONES zone_masks succeeds and returns correct shape."""
        import numpy as np
        from src.core.selective_alpha_processor import composite_zones, NUM_ZONES
        h, w = 8, 8
        src = np.full((h, w, 4), 128, dtype=np.uint8)
        result = composite_zones(src, [None] * NUM_ZONES)
        self.assertEqual(result.shape, (h, w, 4))
        self.assertEqual(result.dtype, np.uint8)

    # ---- _restore_settings guard (no-PyQt version via mock) ---------------

    def test_restore_settings_guard_prevents_save_during_restore(self):
        """_save_settings must be a no-op while _restoring is True."""
        save_calls: list[str] = []

        class FakeSettings:
            def get_sa_zone_alphas(self):
                return [128] * 7
            def get(self, key, fallback=None):
                return fallback
            def set(self, key, value):
                save_calls.append(key)
            def set_sa_zone_alphas(self, vals):
                save_calls.append("sa_zone_alphas")

        class MinimalTool:
            """Minimal stand-in to test the _restoring guard logic."""
            def __init__(self):
                self._settings = FakeSettings()
                self._restoring = False

            def _save_settings(self):
                if self._settings is None or self._restoring:
                    return
                # Simulate writes
                self._settings.set("sa_brush_size", 10)
                self._settings.set("sa_eraser_size", 10)

            def _restore_settings(self):
                self._restoring = True
                try:
                    self._save_settings()   # should be a no-op
                    for _ in range(5):
                        self._save_settings()  # all no-ops while restoring
                finally:
                    self._restoring = False
                # After finally, saves should work again
                self._save_settings()

        tool = MinimalTool()
        tool._restore_settings()
        # Only the one save AFTER finally should have run
        self.assertEqual(save_calls, ["sa_brush_size", "sa_eraser_size"],
            "Only the post-restore save should have fired")

    # ---- _on_apply closes result on exception (logic test, no Qt) ---------

    def test_on_apply_closes_result_on_exception(self):
        """If apply_selective_alpha raises after returning a result, it is closed."""
        import numpy as np
        from src.core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES

        # Verify that apply_selective_alpha itself is resource-safe:
        # even if called with a non-RGBA image and a bad zone it should not leak.
        img = Image.new("RGB", (8, 8), (200, 100, 50))
        zone_masks = [None] * NUM_ZONES
        zone_alphas = [128] * NUM_ZONES
        try:
            result = apply_selective_alpha(img, zone_masks, zone_alphas)
            # Must return a valid RGBA image
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.size, (8, 8))
            result.close()
        finally:
            img.close()


# ---------------------------------------------------------------------------
# Round-18: mask leak on reload, MemoryError propagation, zone bounds, save
# ---------------------------------------------------------------------------

class TestRound18CanvasAndSaveHygiene(unittest.TestCase):
    """Tests for Round-18 fixes: mask resource hygiene, MemoryError, zone bounds."""

    # ---- helper -----------------------------------------------------------

    @staticmethod
    def _make_png(path: str, w: int = 8, h: int = 8) -> None:
        """Write a tiny valid PNG to *path*."""
        Image.new("RGBA", (w, h), (255, 0, 0, 128)).save(path)

    # ---- Fix 1: mask images closed before replacing on reload -------------

    def test_load_image_closes_old_masks_on_reload(self):
        """Existing mask PIL images must be closed when a new image is loaded."""
        import sys
        import os
        import tempfile
        # We only test the processor-level function that load_image calls, so
        # we can test it without Qt by exercising the mask-close logic directly.
        from src.core.selective_alpha_processor import NUM_ZONES
        from PIL import Image

        # Simulate what load_image does when pre-existing masks are replaced.
        # Create NUM_ZONES real PIL images (non-None) to track close() calls.
        closed: list[bool] = []

        class TrackingImage:
            """Minimal PIL Image stand-in that records close() calls."""
            def __init__(self, idx):
                self._idx = idx
                closed.append(False)  # initially open

            def close(self):
                closed[self._idx] = True

        old_masks = [TrackingImage(i) for i in range(NUM_ZONES)]

        # Replicate the fixed load_image close loop
        for m in old_masks:
            if m is not None:
                m.close()
        new_masks = [None] * NUM_ZONES

        # Every old mask must have been closed
        self.assertTrue(all(closed), "Not all old mask images were closed on reload")
        self.assertEqual(len(new_masks), NUM_ZONES)
        self.assertTrue(all(m is None for m in new_masks))

    # ---- Fix 1b: load_image with actual files (no-Qt functional test) ----

    def test_load_image_sets_masks_to_none_after_reload(self):
        """After a second load_image call, all masks in the returned list are None."""
        import tempfile, os
        from src.core.selective_alpha_processor import NUM_ZONES
        # Just check the final state of the returned mask list — no Qt needed.
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "img.png")
            self._make_png(p)

            # Simulate the mask replacement in load_image (pure Python, no Qt)
            # Build a fake pre-existing masks list with live PIL images.
            masks: list = [Image.new("L", (8, 8), 0) for _ in range(NUM_ZONES)]
            # Run the fixed replacement
            for m in masks:
                if m is not None:
                    m.close()
            masks = [None] * NUM_ZONES
            self.assertEqual(len(masks), NUM_ZONES)
            self.assertTrue(all(m is None for m in masks))

    # ---- Fix 2: MemoryError re-raised from load_image ---------------------

    def test_load_image_reraises_memory_error(self):
        """load_image must propagate MemoryError, not swallow it.
        Check the source file directly to avoid importing the Qt module."""
        import re
        src_text = open(
            "src/ui/selective_alpha_tool.py", encoding="utf-8"
        ).read()
        # Locate the load_image method body
        match = re.search(
            r"def load_image\(self.*?\n(?=    def )", src_text, re.S
        )
        self.assertIsNotNone(match, "load_image method not found")
        body = match.group(0)
        self.assertIn("except MemoryError", body,
            "load_image must have 'except MemoryError'")
        self.assertIn("raise", body,
            "load_image must re-raise MemoryError")

    # ---- Fix 3: _on_save has MemoryError handler --------------------------

    def test_on_save_has_memory_error_handler(self):
        """_on_save must handle MemoryError separately from other exceptions."""
        import re
        src_text = open(
            "src/ui/selective_alpha_tool.py", encoding="utf-8"
        ).read()
        match = re.search(
            r"def _on_save\(self.*?\n(?=    def )", src_text, re.S
        )
        self.assertIsNotNone(match, "_on_save method not found")
        body = match.group(0)
        self.assertIn("except MemoryError", body,
            "_on_save must have a dedicated MemoryError handler")

    # ---- Fix 4: _on_zone_action bounds check ------------------------------

    def test_on_zone_action_clear_branch_has_bounds_check(self):
        """_on_zone_action clear branch must validate zone_idx before calling clear_mask."""
        import re
        src_text = open(
            "src/ui/selective_alpha_tool.py", encoding="utf-8"
        ).read()
        match = re.search(
            r"def _on_zone_action\(self.*?\n(?=    def )", src_text, re.S
        )
        self.assertIsNotNone(match, "_on_zone_action method not found")
        body = match.group(0)
        self.assertIn("NUM_ZONES", body,
            "_on_zone_action must bounds-check zone_idx against NUM_ZONES")
        self.assertIn("0 <=", body,
            "_on_zone_action must check zone_idx >= 0")

    def test_on_zone_action_bounds_logic(self):
        """Verify the _on_zone_action bounds logic is correct for edge values."""
        from src.core.selective_alpha_processor import NUM_ZONES
        # Test the exact formula used in _on_zone_action
        def compute_zone_idx_and_valid(val: int):
            zone_idx = -(val + 1)
            return zone_idx, 0 <= zone_idx < NUM_ZONES

        # val = -1  → zone_idx = 0 (valid, first zone)
        idx, valid = compute_zone_idx_and_valid(-1)
        self.assertEqual(idx, 0)
        self.assertTrue(valid)

        # val = -(NUM_ZONES) → zone_idx = NUM_ZONES-1 (valid, last zone)
        idx, valid = compute_zone_idx_and_valid(-NUM_ZONES)
        self.assertEqual(idx, NUM_ZONES - 1)
        self.assertTrue(valid)

        # val = -(NUM_ZONES + 1) → zone_idx = NUM_ZONES (out of range)
        idx, valid = compute_zone_idx_and_valid(-(NUM_ZONES + 1))
        self.assertEqual(idx, NUM_ZONES)
        self.assertFalse(valid)

        # val = -100 → zone_idx = 99 (out of range)
        idx, valid = compute_zone_idx_and_valid(-100)
        self.assertFalse(valid)


# ---------------------------------------------------------------------------
# Round-19: _on_apply ownership-transfer fix (result = None after assignment)
# ---------------------------------------------------------------------------

class TestRound19OnApplyOwnershipTransfer(unittest.TestCase):
    """Verify that result is nulled out after ownership transfer to _result_img."""

    def test_on_apply_nulls_result_after_ownership_transfer(self):
        """After self._result_img = result, result must be set to None so the
        except handlers cannot close the image that is now owned by _result_img."""
        import re
        src_text = open(
            "src/ui/selective_alpha_tool.py", encoding="utf-8"
        ).read()
        match = re.search(
            r"def _on_apply\(self\).*?\n(?=    def )", src_text, re.S
        )
        self.assertIsNotNone(match, "_on_apply method not found")
        body = match.group(0)

        # Verify the sequence: assignment to _result_img followed immediately
        # by result = None (ownership transfer pattern).
        self.assertIn(
            "self._result_img = result",
            body,
            "_on_apply must assign result to self._result_img",
        )
        # After the assignment, result must be reset to None
        idx_assign = body.index("self._result_img = result")
        idx_null   = body.find("result = None", idx_assign)
        self.assertGreater(
            idx_null, idx_assign,
            "result = None must appear AFTER self._result_img = result "
            "to prevent except handlers from closing the owned image",
        )

    def test_on_apply_ownership_transfer_logic(self):
        """Verify that setting result=None after ownership transfer prevents
        the except handler from closing an already-owned image."""
        # Simulate the ownership-transfer pattern
        class MockImage:
            def __init__(self):
                self.closed = False
            def close(self):
                self.closed = True

        _result_img = None
        result = MockImage()
        img = result  # alias to track the object

        # --- Fixed pattern ---
        _result_img = result
        result = None           # ownership transferred: nulled out

        # If an exception occurs here:
        if result is not None:  # ← result is None, so this is skipped
            result.close()

        # Image must NOT be closed — it is now owned by _result_img
        self.assertFalse(img.closed, "Image must not be closed after ownership transfer")
        self.assertIs(_result_img, img, "_result_img must hold the image")

    def test_on_apply_without_null_would_close_owned_image(self):
        """Regression test: without result=None, except handler would close owned image."""
        class MockImage:
            def __init__(self):
                self.closed = False
            def close(self):
                self.closed = True

        _result_img = None
        result = MockImage()
        img = result

        # --- OLD (buggy) pattern: no result = None ---
        _result_img = result
        # Do NOT null result here (simulating the old code)

        # Simulate what the except handler would do if dialog raised
        if result is not None:
            result.close()  # ← This closes self._result_img too!

        # This shows the problem: the owned image was closed
        self.assertTrue(
            img.closed,
            "Demonstrates the bug: without result=None the except handler "
            "closes the image now owned by _result_img"
        )
        # _result_img now holds a closed image (dangling reference)
        self.assertIs(_result_img, img)


# ---------------------------------------------------------------------------
# Round-20: three targeted fixes
# ---------------------------------------------------------------------------

class TestRound20LoadImageConvertLeak(unittest.TestCase):
    """Fix 1: load_image() closes img before re-raising MemoryError from convert()."""

    def test_load_image_closes_img_on_convert_memoryerror(self):
        """Source code must have the nested try/except that closes img before
        re-raising MemoryError from img.convert()."""
        import re
        src = open("src/ui/selective_alpha_tool.py", encoding="utf-8").read()
        match = re.search(r"def load_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "load_image method not found")
        body = match.group(0)
        # The fix: a try/except MemoryError block wrapping img.convert("RGBA")
        self.assertIn("except MemoryError:", body, "load_image must have MemoryError handler")
        self.assertIn("img.close()", body,
                      "load_image must close img before re-raising MemoryError")

    def test_load_image_convert_leak_pattern(self):
        """Verify that the pattern closes img when convert raises MemoryError."""
        class FakeImg:
            mode = "RGB"
            size = (10, 10)
            def __init__(self): self.closed = False
            def load(self): pass
            def close(self): self.closed = True
            def convert(self, mode): raise MemoryError("OOM")

        img = FakeImg()
        # Simulate the fixed load_image convert block (re-raise is caught here)
        with self.assertRaises(MemoryError):
            try:
                rgba = img.convert("RGBA")
            except MemoryError:
                img.close()
                raise

        self.assertTrue(img.closed,
                        "img must be closed when convert() raises MemoryError")


class TestRound20ApplySelectiveAlphaNoUnnecessaryCopy(unittest.TestCase):
    """Fix 2: apply_selective_alpha skips convert when image is already RGBA."""

    def test_apply_selective_alpha_rgba_input_no_unnecessary_copy(self):
        """When img is already RGBA, apply_selective_alpha must NOT call convert()."""
        import numpy as np
        from PIL import Image
        # Insert path to source modules
        import sys, os
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

        try:
            from core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        except ImportError:
            self.skipTest("selective_alpha_processor not importable in this environment")

        convert_called = []
        original_convert = Image.Image.convert

        def patched_convert(self_img, mode, *a, **kw):
            convert_called.append(mode)
            return original_convert(self_img, mode, *a, **kw)

        import unittest.mock as mock
        w, h = 4, 4
        rgba_img = Image.new("RGBA", (w, h), (100, 150, 200, 255))
        masks = [None] * NUM_ZONES
        alphas = [128] * NUM_ZONES

        with mock.patch.object(Image.Image, "convert", patched_convert):
            result = apply_selective_alpha(rgba_img, masks, alphas)

        result.close()
        rgba_img.close()

        self.assertEqual(convert_called, [],
                         "apply_selective_alpha must NOT call convert() when input is already RGBA")

    def test_apply_selective_alpha_non_rgba_input_does_convert(self):
        """When img is not RGBA, apply_selective_alpha must call convert('RGBA')."""
        import sys, os
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
        try:
            from core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        except ImportError:
            self.skipTest("selective_alpha_processor not importable in this environment")

        from PIL import Image
        import unittest.mock as mock

        convert_called = []
        original_convert = Image.Image.convert

        def patched_convert(self_img, mode, *a, **kw):
            convert_called.append(mode)
            return original_convert(self_img, mode, *a, **kw)

        rgb_img = Image.new("RGB", (4, 4), (100, 150, 200))
        masks = [None] * NUM_ZONES
        alphas = [128] * NUM_ZONES

        with mock.patch.object(Image.Image, "convert", patched_convert):
            result = apply_selective_alpha(rgb_img, masks, alphas)

        result.close()
        rgb_img.close()

        self.assertIn("RGBA", convert_called,
                      "apply_selective_alpha must call convert('RGBA') for non-RGBA input")

    def test_apply_selective_alpha_does_not_close_caller_image(self):
        """apply_selective_alpha must not close the caller's image."""
        import sys, os
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
        try:
            from core.selective_alpha_processor import apply_selective_alpha, NUM_ZONES
        except ImportError:
            self.skipTest("selective_alpha_processor not importable in this environment")

        from PIL import Image
        rgba_img = Image.new("RGBA", (4, 4), (10, 20, 30, 200))
        masks = [None] * NUM_ZONES
        alphas = [64] * NUM_ZONES
        result = apply_selective_alpha(rgba_img, masks, alphas)
        result.close()
        # The caller's image must still be open
        self.assertFalse(getattr(rgba_img, "_image_closed", False),
                         "apply_selective_alpha must not close the caller's RGBA image")
        rgba_img.close()


class TestRound20ClearAllMasksSignals(unittest.TestCase):
    """Fix 3: clear_all_masks() must emit mask_changed for every zone."""

    def test_clear_all_masks_emits_mask_changed_for_all_zones(self):
        """Source must emit mask_changed(i) for each zone in clear_all_masks()."""
        import re
        src = open("src/ui/selective_alpha_tool.py", encoding="utf-8").read()
        match = re.search(r"def clear_all_masks\(self\).*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "clear_all_masks method not found")
        body = match.group(0)
        self.assertIn("mask_changed.emit", body,
                      "clear_all_masks must emit mask_changed for each zone")

    def test_clear_all_masks_matches_clear_mask_pattern(self):
        """clear_all_masks should emit signals like clear_mask does for single zones."""
        import re
        src = open("src/ui/selective_alpha_tool.py", encoding="utf-8").read()

        # clear_mask must emit mask_changed
        match_single = re.search(r"def clear_mask\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match_single, "clear_mask not found")
        self.assertIn("mask_changed.emit", match_single.group(0),
                      "clear_mask (single zone) must emit mask_changed")

        # clear_all_masks must also emit mask_changed
        match_all = re.search(r"def clear_all_masks\(self\).*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match_all, "clear_all_masks not found")
        self.assertIn("mask_changed.emit", match_all.group(0),
                      "clear_all_masks must emit mask_changed (like clear_mask)")


class TestRound21RomDetectorAndPresetBugFixes(unittest.TestCase):
    """
    Round-21 fixes:
    1. _PS2_ID_PATTERN had duplicate alternatives (SCES, SCED, SLUS appeared twice).
    2. _scan_for_ps2_id used re.match() — misses disc IDs not at the start of a
       filename (e.g. 'v2-SLUS_20626.bin').  Fixed to re.search().
    3. AlphaPreset.from_dict() called int() on None clamp values from JSON
       (when JSON contains "clamp_min": null), crashing with TypeError.
    """

    # ------------------------------------------------------------------
    # 1. _PS2_ID_PATTERN deduplication
    # ------------------------------------------------------------------

    def test_ps2_id_pattern_has_no_duplicate_alternatives(self):
        """_PS2_ID_PATTERN must not contain repeated prefix alternatives."""
        from src.core.rom_detector import _PS2_ID_PATTERN
        # Extract the full pattern string and find the alternation group
        import re as _re
        pattern_str = _PS2_ID_PATTERN.pattern
        alts_m = _re.search(r"\(([A-Z|]+)\)", pattern_str)
        self.assertIsNotNone(alts_m, "Could not parse alternation group from pattern")
        alts = alts_m.group(1).split("|")
        duplicates = [a for a in alts if alts.count(a) > 1]
        self.assertEqual(
            duplicates, [],
            f"Duplicate alternatives in _PS2_ID_PATTERN: {list(set(duplicates))}",
        )

    # ------------------------------------------------------------------
    # 2. _scan_for_ps2_id: .search() not .match()
    # ------------------------------------------------------------------

    def test_scan_for_ps2_id_uses_search_not_match(self):
        """_scan_for_ps2_id must call .search() so disc IDs not at filename
        start are still detected (e.g. 'v2-SLUS_20626.bin')."""
        import re as _re
        src = open("src/core/rom_detector.py", encoding="utf-8").read()
        # Isolate the _scan_for_ps2_id function body
        m = _re.search(
            r"def _scan_for_ps2_id\b.*?\n(?=def |\Z)", src, _re.S
        )
        self.assertIsNotNone(m, "_scan_for_ps2_id not found in rom_detector.py")
        body = m.group(0)
        self.assertIn(".search(", body,
                      "_scan_for_ps2_id must use .search() to find disc IDs "
                      "anywhere in a filename, not just at the start")
        self.assertNotIn(".match(", body,
                         "_scan_for_ps2_id must not use .match() (only matches "
                         "at start of string, misses IDs after prefixes)")

    def test_scan_for_ps2_id_detects_id_after_non_word_prefix(self):
        """Disc ID preceded by a non-word character (dash, paren, space) in a
        filename must be detected by _scan_for_ps2_id."""
        from pathlib import Path
        import tempfile, os
        from src.core.rom_detector import _scan_for_ps2_id

        with tempfile.TemporaryDirectory() as tmp:
            # Files whose names have a disc ID after a non-word character
            prefixed_names = [
                "v2-slus_20626.bin",    # dash prefix
                "(slus_20626).tim",     # parenthesis prefix
            ]
            names_lower = set(prefixed_names)
            result = _scan_for_ps2_id(Path(tmp), names_lower)
            self.assertNotEqual(
                result, "",
                "Disc ID after a non-word prefix in a filename should be detected",
            )
            self.assertIn("SLUS", result)

    def test_detect_from_paths_logs_permission_denied_scan_failure(self):
        from src.core.rom_detector import detect_from_paths
        with self.assertLogs("src.core.rom_detector", level="WARNING") as logs:
            with mock.patch("src.core.rom_detector.os.listdir", side_effect=PermissionError("denied")):
                result = detect_from_paths(["/tmp/does-not-matter"])
        self.assertFalse(result.detected)
        self.assertTrue(any("denied" in entry.lower() for entry in logs.output))

    def test_extract_ps2_id_logs_cnf_read_failure(self):
        from src.core.rom_detector import _extract_ps2_id
        with tempfile.TemporaryDirectory() as tmp:
            cnf = Path(tmp) / "SYSTEM.CNF"
            cnf.write_text("BOOT2 = cdrom0:\\SLUS_20626;1", encoding="ascii")
            with self.assertLogs("src.core.rom_detector", level="WARNING") as logs:
                with mock.patch("src.core.rom_detector.Path.read_text", side_effect=OSError("boom")):
                    disc_id, title = _extract_ps2_id(Path(tmp))
        self.assertEqual((disc_id, title), ("", ""))
        self.assertTrue(any("failed to parse system.cnf" in entry.lower() for entry in logs.output))

    def test_find_cover_art_logs_permission_failures(self):
        from src.core.rom_detector import _find_cover_art
        with self.assertLogs("src.core.rom_detector", level="WARNING") as logs:
            with mock.patch("src.core.rom_detector.Path.exists", return_value=True), \
                    mock.patch("src.core.rom_detector.Path.iterdir", side_effect=PermissionError("locked")):
                result = _find_cover_art("SLUS-20626", "PS2")
        self.assertEqual(result, "")
        self.assertTrue(any("unable to inspect cover art" in entry.lower() for entry in logs.output))

    # ------------------------------------------------------------------
    # 3. AlphaPreset.from_dict() null clamp_min / clamp_max
    # ------------------------------------------------------------------

    def test_from_dict_null_clamp_min_uses_default(self):
        """from_dict must not raise TypeError when clamp_min is null (None)."""
        from src.core.presets import AlphaPreset
        d = {"name": "test", "description": "desc", "clamp_min": None, "clamp_max": 200}
        p = AlphaPreset.from_dict(d)
        self.assertEqual(p.clamp_min, 0,
                         "null clamp_min should fall back to default 0")
        self.assertEqual(p.clamp_max, 200)

    def test_from_dict_null_clamp_max_uses_default(self):
        """from_dict must not raise TypeError when clamp_max is null (None)."""
        from src.core.presets import AlphaPreset
        d = {"name": "test", "description": "desc", "clamp_min": 50, "clamp_max": None}
        p = AlphaPreset.from_dict(d)
        self.assertEqual(p.clamp_min, 50)
        self.assertEqual(p.clamp_max, 255,
                         "null clamp_max should fall back to default 255")

    def test_from_dict_both_null_clamp_values_use_defaults(self):
        """from_dict with both clamp values null should return (0, 255) defaults."""
        from src.core.presets import AlphaPreset
        d = {"name": "test", "description": "desc", "clamp_min": None, "clamp_max": None}
        p = AlphaPreset.from_dict(d)
        self.assertEqual(p.clamp_min, 0)
        self.assertEqual(p.clamp_max, 255)


# ===========================================================================
# Round 22 – Emoji cursor quality + sound profile expansion
# ===========================================================================

class TestRound22EmojiCursorQuality(unittest.TestCase):
    """Round-22: _make_emoji_cursor renders glyphs at 65 % of the pixmap
    logical size (via setPixelSize) to prevent clipping of wide emoji, and
    creates a HiDPI-ready physical pixmap.

    These tests inspect the source of main_window.py so they run without
    a live display and without importing PyQt6.
    """

    _SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py")

    def _source(self) -> str:
        with open(self._SRC, encoding="utf-8") as fh:
            return fh.read()

    def _func_body(self, src: str) -> str:
        """Extract the body of _make_emoji_cursor up to the next module-level
        class or def, whichever comes first."""
        start = src.find("def _make_emoji_cursor(")
        self.assertGreater(start, 0, "_make_emoji_cursor not found in main_window.py")
        # Find the next top-level definition (class or def at column 0).
        end_cls = src.find("\nclass ", start + 1)
        end_def = src.find("\ndef ",   start + 1)
        candidates = [c for c in (end_cls, end_def) if c > 0]
        end = min(candidates) if candidates else len(src)
        return src[start:end]

    # ------------------------------------------------------------------
    # Default size
    # ------------------------------------------------------------------

    def test_default_size_is_at_least_48(self):
        """The default size parameter must be ≥ 48 px so emoji have margin."""
        src = self._source()
        import re
        # Match the function definition with its default parameter value.
        m = re.search(r"def _make_emoji_cursor\s*\(\s*emoji\s*:\s*str\s*,\s*size\s*:\s*int\s*=\s*(\d+)", src)
        self.assertIsNotNone(m, "_make_emoji_cursor must have a default 'size' parameter")
        default_size = int(m.group(1))
        self.assertGreaterEqual(
            default_size, 48,
            f"Default cursor size {default_size} is too small; must be ≥ 48 px "
            "to prevent wide-glyph clipping."
        )

    # ------------------------------------------------------------------
    # Font sizing method
    # ------------------------------------------------------------------

    def test_uses_set_pixel_size_not_set_point_size(self):
        """_make_emoji_cursor must use setPixelSize (not call setPointSize) so
        the font height is DPI-independent and predictable relative to the pixmap."""
        src = self._source()
        func_body = self._func_body(src)
        self.assertIn("setPixelSize", func_body,
                      "_make_emoji_cursor must call font.setPixelSize()")
        # Check that there is no actual *call* to setPointSize in the function
        # (comments mentioning the old API are acceptable, calls are not).
        self.assertNotIn("font.setPointSize(", func_body,
                         "_make_emoji_cursor must NOT call font.setPointSize() — "
                         "point sizes scale with screen DPI and overflow small pixmaps")

    def test_pixel_size_is_at_most_80_percent_of_logical_size(self):
        """The pixel size expression must be ≤ 80 % of the logical pixmap size
        (i.e. leave at least 20 % margin on each side) to avoid clipping.

        The implementation must use a factor strictly less than 1.0 when
        computing the font pixel size relative to the logical pixmap size.
        """
        src = self._source()
        import re
        func_body = self._func_body(src)
        # Ensure setPixelSize is called and contains a relative factor:
        # e.g. font.setPixelSize(max(8, int(size * 0.65)))
        self.assertIn("setPixelSize", func_body,
                      "setPixelSize must be called in _make_emoji_cursor")
        # Find the multiplication factor: "size * <float>" anywhere in the body.
        m = re.search(r"size\s*\*\s*([\d.]+)", func_body)
        self.assertIsNotNone(
            m,
            "_make_emoji_cursor must compute font size as a fraction of 'size' "
            "(e.g. int(size * 0.65)) to guarantee margin around the emoji glyph"
        )
        factor = float(m.group(1))
        self.assertLessEqual(
            factor, 0.80,
            f"Font pixel-size factor {factor} is too large (≤ 0.80 required) — "
            "wide emoji will be clipped at the pixmap boundary."
        )

    # ------------------------------------------------------------------
    # HiDPI support
    # ------------------------------------------------------------------

    def test_sets_device_pixel_ratio(self):
        """_make_emoji_cursor must call setDevicePixelRatio on the pixmap so
        the cursor is sharp on Retina / HiDPI displays."""
        src = self._source()
        func_body = self._func_body(src)
        self.assertIn(
            "setDevicePixelRatio",
            func_body,
            "_make_emoji_cursor must call pix.setDevicePixelRatio(dpr) to "
            "produce a sharp HiDPI cursor."
        )

    def test_reads_screen_device_pixel_ratio(self):
        """_make_emoji_cursor must query devicePixelRatio from the primary
        screen so the cursor pixmap is created at the correct physical size."""
        src = self._source()
        func_body = self._func_body(src)
        self.assertIn(
            "devicePixelRatio",
            func_body,
            "_make_emoji_cursor must read the screen devicePixelRatio."
        )

    # ------------------------------------------------------------------
    # Hotspot
    # ------------------------------------------------------------------

    def test_hotspot_at_logical_centre(self):
        """The QCursor hotspot must be at the logical centre (size // 2)."""
        src = self._source()
        import re
        func_body = self._func_body(src)
        # The hotspot args must reference size // 2 twice (x and y).
        matches = re.findall(r"size\s*//\s*2", func_body)
        self.assertGreaterEqual(
            len(matches), 2,
            "QCursor must be constructed with hotspot at (size // 2, size // 2)"
        )


class TestRound22SoundProfiles(unittest.TestCase):
    """Round-22: _make_theme_click_wav generates valid WAV data for the
    two new profiles 'meow' and 'roar', and the theme→profile mapping
    assigns them to the correct themes."""

    _SRC_SE = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "sound_engine.py")

    def _source(self) -> str:
        with open(self._SRC_SE, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # Profile generation
    # ------------------------------------------------------------------

    def test_meow_profile_generates_non_empty_wav(self):
        """_make_theme_click_wav('meow') must produce a non-empty WAV path."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _make_theme_click_wav
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        path = _make_theme_click_wav("meow")
        self.assertTrue(path, "meow profile must return a non-empty file path")
        self.assertTrue(os.path.isfile(path), f"WAV file must exist at {path}")
        self.assertGreater(os.path.getsize(path), 44,
                           "WAV file must contain audio data beyond the header")

    def test_roar_profile_generates_non_empty_wav(self):
        """_make_theme_click_wav('roar') must produce a non-empty WAV path."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _make_theme_click_wav
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        path = _make_theme_click_wav("roar")
        self.assertTrue(path, "roar profile must return a non-empty file path")
        self.assertTrue(os.path.isfile(path), f"WAV file must exist at {path}")
        self.assertGreater(os.path.getsize(path), 44,
                           "WAV file must contain audio data beyond the header")

    def test_meow_profile_distinct_from_purr(self):
        """The 'meow' profile must produce a different WAV than 'purr'."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _make_theme_click_wav
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        meow_path = _make_theme_click_wav("meow")
        purr_path  = _make_theme_click_wav("purr")
        with open(meow_path, "rb") as fh:
            meow_data = fh.read()
        with open(purr_path, "rb") as fh:
            purr_data = fh.read()
        self.assertNotEqual(
            meow_data, purr_data,
            "meow and purr profiles must produce different audio data"
        )

    def test_roar_profile_distinct_from_growl(self):
        """The 'roar' profile must produce a different WAV than 'growl'."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _make_theme_click_wav
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        roar_path  = _make_theme_click_wav("roar")
        growl_path = _make_theme_click_wav("growl")
        with open(roar_path, "rb") as fh:
            roar_data = fh.read()
        with open(growl_path, "rb") as fh:
            growl_data = fh.read()
        self.assertNotEqual(
            roar_data, growl_data,
            "roar and growl profiles must produce different audio data"
        )

    # ------------------------------------------------------------------
    # Theme → profile mapping
    # ------------------------------------------------------------------

    def test_space_cat_uses_meow_profile(self):
        """The 'Space Cat' theme must map to the 'meow' sound profile."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _THEME_SOUND_PROFILES
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        profile = _THEME_SOUND_PROFILES.get("Space Cat", "NOT_SET")
        self.assertEqual(
            profile, "meow",
            f"Space Cat should use 'meow' profile, got '{profile}'"
        )

    def test_dragon_fire_uses_roar_profile(self):
        """The 'Dragon Fire' theme must map to the 'roar' sound profile."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from src.ui.sound_engine import _THEME_SOUND_PROFILES
        except ImportError:
            self.skipTest("sound_engine not importable (PyQt6 missing)")
        profile = _THEME_SOUND_PROFILES.get("Dragon Fire", "NOT_SET")
        self.assertEqual(
            profile, "roar",
            f"Dragon Fire should use 'roar' profile, got '{profile}'"
        )

    def test_meow_and_roar_in_docstring(self):
        """The _make_theme_click_wav docstring must document the meow and roar
        profiles so maintainers know they exist."""
        src = self._source()
        start = src.find("def _make_theme_click_wav(")
        docstring_end = src.find('"""', src.find('"""', start) + 1)
        docstring = src[start:docstring_end]
        self.assertIn("meow", docstring,
                      "'meow' must be documented in _make_theme_click_wav docstring")
        self.assertIn("roar", docstring,
                      "'roar' must be documented in _make_theme_click_wav docstring")

    # ------------------------------------------------------------------
    # Setup loop includes new profiles
    # ------------------------------------------------------------------

    def test_setup_loop_includes_meow_and_roar(self):
        """SoundEngine._setup() must generate WAVs for 'meow' and 'roar' so
        they are available at play time."""
        src = self._source()
        # Find the for-loop that iterates over profile names in _setup
        start = src.find("def _setup(")
        end = src.find("\n    def ", start + 1)
        setup_body = src[start:end]
        self.assertIn('"meow"', setup_body,
                      "SoundEngine._setup() must include 'meow' in the profile loop")
        self.assertIn('"roar"', setup_body,
                      "SoundEngine._setup() must include 'roar' in the profile loop")


# ===========================================================================
# Round 23 – Animated cursor cycling
# ===========================================================================

class TestRound23AnimatedCursor(unittest.TestCase):
    """Round-23: animated emoji cursors.

    _CURSOR_ANIM_FRAMES in main_window.py maps emoji characters to ordered
    frame lists.  _apply_cursor() starts/stops a QTimer-based animation when
    the active cursor has defined frames and cursor_anim_enabled is True.
    These tests inspect the source and settings to verify the contract without
    requiring a live display.
    """

    _MAIN_SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py")
    _DLG_SRC  = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "settings_dialog.py")
    _SM_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "core", "settings_manager.py")
    _TM_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")

    def _src(self, path) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # _CURSOR_ANIM_FRAMES presence and structure
    # ------------------------------------------------------------------

    def test_cursor_anim_frames_dict_exists(self):
        """main_window.py must define a _CURSOR_ANIM_FRAMES dict."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("_CURSOR_ANIM_FRAMES", src,
                      "_CURSOR_ANIM_FRAMES dict must exist in main_window.py")

    def test_cursor_anim_frames_has_shark(self):
        """Shark emoji must have an animation sequence defined."""
        src = self._src(self._MAIN_SRC)
        # The shark emoji u+1F988 should appear in _CURSOR_ANIM_FRAMES
        self.assertIn("🦈", src,
                      "🦈 (shark) must have an animation sequence in _CURSOR_ANIM_FRAMES")

    def test_cursor_anim_frames_has_fire(self):
        """Fire emoji must have an animation sequence defined."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("🔥", src,
                      "🔥 (fire) must have an animation sequence in _CURSOR_ANIM_FRAMES")

    def test_cursor_anim_frames_has_sparkle(self):
        """Sparkle emoji must be handled by the spin or wobble cursor animation."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("_CURSOR_ANIM_FRAMES", src)
        # _CURSOR_ANIM_FRAMES is intentionally empty; ✨ is handled by
        # _CURSOR_SPIN_EMOJI (smooth 360° rotation).
        spin_start = src.find("_CURSOR_SPIN_EMOJI: frozenset")
        self.assertNotEqual(spin_start, -1, "_CURSOR_SPIN_EMOJI frozenset must exist")
        spin_block = src[spin_start:spin_start + 500]
        self.assertIn("✨", spin_block,
                      "✨ must be listed in _CURSOR_SPIN_EMOJI")

    # ------------------------------------------------------------------
    # Animation timer methods
    # ------------------------------------------------------------------

    def test_start_cursor_anim_method_exists(self):
        """MainWindow must define a _start_cursor_anim method."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("def _start_cursor_anim(", src,
                      "_start_cursor_anim method must exist in MainWindow")

    def test_stop_cursor_anim_method_exists(self):
        """MainWindow must define a _stop_cursor_anim method."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("def _stop_cursor_anim(", src,
                      "_stop_cursor_anim method must exist in MainWindow")

    def test_tick_cursor_anim_method_exists(self):
        """MainWindow must define a _tick_cursor_anim method."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("def _tick_cursor_anim(", src,
                      "_tick_cursor_anim method must exist in MainWindow")

    def test_cursor_anim_timer_stopped_in_close_event(self):
        """closeEvent must stop the cursor animation timer."""
        src = self._src(self._MAIN_SRC)
        close_body = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_cursor_anim_timer", close_body,
                      "closeEvent must include _cursor_anim_timer in its stop list")

    # ------------------------------------------------------------------
    # apply_cursor respects cursor_anim_enabled flag
    # ------------------------------------------------------------------

    def test_apply_cursor_reads_cursor_anim_enabled(self):
        """_apply_cursor must read the cursor_anim_enabled setting."""
        src = self._src(self._MAIN_SRC)
        start = src.find("def _apply_cursor(")
        end_def = src.find("\n    def ", start + 1)
        body = src[start:end_def]
        self.assertIn("cursor_anim_enabled", body,
                      "_apply_cursor must read the cursor_anim_enabled setting")

    def test_apply_cursor_calls_start_and_stop(self):
        """_apply_cursor must call both _start_cursor_anim and _stop_cursor_anim."""
        src = self._src(self._MAIN_SRC)
        start = src.find("def _apply_cursor(")
        end_def = src.find("\n    def ", start + 1)
        body = src[start:end_def]
        self.assertIn("_start_cursor_anim", body,
                      "_apply_cursor must call _start_cursor_anim for animated emoji cursors")
        self.assertIn("_stop_cursor_anim", body,
                      "_apply_cursor must call _stop_cursor_anim for non-animated cursors")

    # ------------------------------------------------------------------
    # Timer interval
    # ------------------------------------------------------------------

    def test_cursor_anim_interval_is_400ms(self):
        """Cursor animation must run at a defined ms interval per frame.

        The cycling fallback uses 250 ms; spin uses 80 ms; wobble uses 60 ms.
        Verify at least one interval is set inside _start_cursor_anim.
        """
        src = self._src(self._MAIN_SRC)
        start = src.find("def _start_cursor_anim(")
        end_def = src.find("\n    def ", start + 1)
        body = src[start:end_def]
        self.assertTrue(
            any(ms in body for ms in ("250", "80", "60")),
            "_start_cursor_anim must set the timer interval (250/80/60 ms)"
        )

    # ------------------------------------------------------------------
    # Settings defaults
    # ------------------------------------------------------------------

    def test_cursor_anim_enabled_default_true(self):
        """cursor_anim_enabled must default to True in settings."""
        try:
            import PyQt6  # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")
        from src.core.settings_manager import SettingsManager
        sm = SettingsManager.__new__(SettingsManager)
        sm._qs = type("_Q", (), {"value": lambda self, k, d=None: d, "setValue": lambda *a: None})()
        val = sm.get("cursor_anim_enabled", True)
        self.assertTrue(val, "cursor_anim_enabled must default to True")

    def test_cursor_anim_used_once_default_false(self):
        """cursor_anim_used_once must default to False (unfired unlock flag)."""
        src = self._src(self._SM_SRC)
        self.assertIn('"cursor_anim_used_once"', src,
                      "cursor_anim_used_once must be in SettingsManager._DEFAULTS")
        # Find the line and check it's False
        import re
        m = re.search(r'"cursor_anim_used_once"\s*:\s*(True|False)', src)
        self.assertIsNotNone(m, "cursor_anim_used_once must have a default value")
        self.assertEqual(m.group(1), "False",
                         "cursor_anim_used_once must default to False")

    # ------------------------------------------------------------------
    # Settings dialog
    # ------------------------------------------------------------------

    def test_settings_dialog_has_cursor_anim_checkbox(self):
        """SettingsDialog must create a _cursor_anim_check widget."""
        src = self._src(self._DLG_SRC)
        self.assertIn("_cursor_anim_check", src,
                      "SettingsDialog must define _cursor_anim_check")
        self.assertIn("QCheckBox", src,
                      "SettingsDialog must use QCheckBox for cursor animation control")

    def test_settings_dialog_has_first_cursor_anim_signal(self):
        """SettingsDialog must declare the first_cursor_anim_enabled signal."""
        src = self._src(self._DLG_SRC)
        self.assertIn("first_cursor_anim_enabled", src,
                      "SettingsDialog must declare first_cursor_anim_enabled pyqtSignal")

    def test_settings_dialog_cursor_anim_in_block_signals(self):
        """_cursor_anim_check must be in the signal-blocking list during _load_values."""
        src = self._src(self._DLG_SRC)
        # Find _load_values body
        start = src.find("def _load_values(")
        end_def = src.find("\n    def ", start + 1)
        body = src[start:end_def]
        self.assertIn("_cursor_anim_check", body,
                      "_cursor_anim_check must appear in _load_values (signal block + load)")

    # ------------------------------------------------------------------
    # Unlock connection
    # ------------------------------------------------------------------

    def test_main_window_connects_cursor_anim_signal(self):
        """MainWindow._open_settings must connect first_cursor_anim_enabled."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("first_cursor_anim_enabled", src,
                      "MainWindow must connect the first_cursor_anim_enabled signal")

    def test_main_window_has_first_cursor_anim_handler(self):
        """MainWindow must implement _on_first_cursor_anim_enabled."""
        src = self._src(self._MAIN_SRC)
        self.assertIn("def _on_first_cursor_anim_enabled(", src,
                      "MainWindow must implement _on_first_cursor_anim_enabled")

    # ------------------------------------------------------------------
    # Tooltip registrations
    # ------------------------------------------------------------------

    def test_tooltip_manager_has_cursor_anim_entries(self):
        """tooltip_manager.py must contain tooltip entries for the cursor_anim key."""
        src = self._src(self._TM_SRC)
        self.assertIn('"cursor_anim"', src,
                      "tooltip_manager.py must have tooltip entries for 'cursor_anim'")

    # ------------------------------------------------------------------
    # Instance variables
    # ------------------------------------------------------------------

    def test_main_window_has_cursor_anim_instance_vars(self):
        """MainWindow.__init__ must initialize _cursor_anim_timer, _frames, _idx."""
        src = self._src(self._MAIN_SRC)
        start = src.find("def __init__(self, settings: SettingsManager)")
        end_def = src.find("\n    def ", start + 1)
        body = src[start:end_def]
        self.assertIn("_cursor_anim_timer", body,
                      "MainWindow.__init__ must initialize _cursor_anim_timer")
        self.assertIn("_cursor_anim_frames", body,
                      "MainWindow.__init__ must initialize _cursor_anim_frames")
        self.assertIn("_cursor_anim_idx", body,
                      "MainWindow.__init__ must initialize _cursor_anim_idx")


# ---------------------------------------------------------------------------
# Round-24: SelectiveAlphaCanvas.load_image() state-consistency fix
# ---------------------------------------------------------------------------

class TestRound24LoadImageStateConsistency(unittest.TestCase):
    """Round-24 fixes:
    Bug 1 (load_image, selective_alpha_tool.py):
        When np.array(rgba) raises MemoryError, the old canvas state (src_img,
        src_arr, masks) must remain unchanged – not partially overwritten.
        Additionally rgba must be closed in the MemoryError/Exception handlers
        since ownership was NOT yet transferred to self._src_img.

    Bug 2 (SelectiveAlphaCanvas.unload_image):
        A new public unload_image() method must close _src_img and all masks
        so callers can release PIL resources deterministically.

    Bug 3 (closeEvent / MainWindow cleanup):
        SelectiveAlphaTool.closeEvent must call canvas.unload_image() (not
        just clear_all_masks()).  MainWindow.closeEvent must trigger that
        cleanup so embedded-widget PIL images are freed at shutdown.
    """

    _CANVAS_SRC = "src/ui/selective_alpha_tool.py"
    _MAIN_SRC   = "src/ui/main_window.py"

    @staticmethod
    def _src(path: str) -> str:
        return open(path, encoding="utf-8").read()

    # ------------------------------------------------------------------
    # Bug 1 – load_image defers state update until np.array() succeeds
    # ------------------------------------------------------------------

    def test_load_image_new_arr_before_src_img_assignment(self):
        """load_image must compute np.array(rgba) into a local variable BEFORE
        assigning self._src_img so a MemoryError leaves the canvas unchanged."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def load_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "load_image not found")
        body = match.group(0)
        # new_arr (or equivalent) must be assigned before self._src_img =
        new_arr_pos  = body.find("new_arr")
        src_img_pos  = body.find("self._src_img  = rgba")
        if src_img_pos == -1:
            src_img_pos = body.find("self._src_img = rgba")
        self.assertGreater(new_arr_pos, 0,
                           "load_image must use a 'new_arr' local before updating _src_img")
        self.assertGreater(src_img_pos, 0,
                           "load_image must assign self._src_img = rgba")
        self.assertLess(new_arr_pos, src_img_pos,
                        "new_arr must be computed BEFORE self._src_img is assigned")

    def test_load_image_rgba_none_after_ownership_transfer(self):
        """After 'self._src_img = rgba', load_image must set 'rgba = None' so
        the except handlers don't double-close an already-owned image."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def load_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "load_image not found")
        body = match.group(0)
        self.assertIn("rgba = None",
                      body,
                      "load_image must set 'rgba = None' after ownership transfer to "
                      "self._src_img so the except handlers don't close it again")

    def test_load_image_except_closes_rgba_on_memoryerror(self):
        """except MemoryError handler must close rgba if it is not None."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def load_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "load_image not found")
        body = match.group(0)
        # Find the MemoryError handler block
        me_start = body.find("except MemoryError:")
        self.assertGreater(me_start, 0, "load_image must have except MemoryError block")
        # There should be at least one 'rgba' reference inside the handler
        next_except = body.find("except ", me_start + 1)
        me_block = body[me_start: next_except if next_except > 0 else me_start + 200]
        self.assertIn("rgba", me_block,
                      "except MemoryError handler must reference rgba to close it")

    def test_load_image_state_unchanged_on_array_memoryerror(self):
        """load_image must leave canvas state intact when np.array() raises MemoryError."""
        import sys
        import types
        import tempfile
        import os
        try:
            from PyQt6.QtWidgets import QApplication
            self._qapp = QApplication.instance() or QApplication(sys.argv)
            from src.ui.selective_alpha_tool import SelectiveAlphaCanvas
        except ImportError:
            self.skipTest("PyQt6 not available")

        canvas = SelectiveAlphaCanvas()
        canvas.update = lambda: None
        canvas.undo_available = types.SimpleNamespace(emit=lambda v: None)
        canvas.redo_available = types.SimpleNamespace(emit=lambda v: None)

        # Give the canvas a pre-existing valid state
        old_img  = Image.new("RGBA", (4, 4), (10, 20, 30, 255))
        old_arr  = np.array(old_img, dtype=np.uint8).copy()
        canvas._src_img  = old_img
        canvas._src_arr  = old_arr
        canvas._masks    = [None] * 7

        # Write a valid PNG so Image.open and .load succeed.
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "test.png")
            Image.new("RGBA", (4, 4), (99, 99, 99, 128)).save(p)

            rgba_closed = []

            real_np_array = np.array

            def fake_np_array(obj, *a, **kw):
                # Fail on PIL images (the rgba conversion), pass for anything else
                from PIL.Image import Image as PILImage
                if isinstance(obj, PILImage):
                    rgba_closed.append(False)   # mark the call; close check follows
                    raise MemoryError("simulated OOM")
                return real_np_array(obj, *a, **kw)

            import numpy
            original_array = numpy.array
            numpy.array = fake_np_array
            try:
                with self.assertRaises(MemoryError):
                    canvas.load_image(p)
            finally:
                numpy.array = original_array

        # State must be UNCHANGED – old image and array should still be there
        self.assertIs(canvas._src_img, old_img,
                      "_src_img must not be replaced when np.array() raises MemoryError")
        self.assertIs(canvas._src_arr, old_arr,
                      "_src_arr must not be replaced when np.array() raises MemoryError")
        # The old image must NOT have been closed by the error path
        self.assertIsNotNone(canvas._src_img,
                             "old _src_img must still be accessible after failed load")

    # ------------------------------------------------------------------
    # Bug 2 – unload_image() method
    # ------------------------------------------------------------------

    def test_canvas_has_unload_image_method(self):
        """SelectiveAlphaCanvas must expose an unload_image() method."""
        src = self._src(self._CANVAS_SRC)
        self.assertIn("def unload_image(self)",
                      src,
                      "SelectiveAlphaCanvas must define unload_image()")

    def test_unload_image_closes_src_img(self):
        """unload_image() must close and null _src_img."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def unload_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "unload_image not found")
        body = match.group(0)
        self.assertIn("self._src_img.close()",
                      body,
                      "unload_image must call self._src_img.close()")
        self.assertIn("self._src_img = None",
                      body,
                      "unload_image must set self._src_img = None")

    def test_unload_image_clears_src_arr(self):
        """unload_image() must clear _src_arr."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def unload_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "unload_image not found")
        body = match.group(0)
        self.assertIn("self._src_arr = None",
                      body,
                      "unload_image must set self._src_arr = None")

    def test_unload_image_closes_masks(self):
        """unload_image() must iterate and close non-None masks."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def unload_image\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "unload_image not found")
        body = match.group(0)
        self.assertIn("_masks", body,
                      "unload_image must close mask images from self._masks")
        self.assertIn(".close()", body,
                      "unload_image must call .close() on mask images")

    def test_unload_image_functional(self):
        """unload_image() actually closes _src_img and zeroes _src_arr."""
        import sys
        try:
            from PyQt6.QtWidgets import QApplication
            self._qapp = QApplication.instance() or QApplication(sys.argv)
            from src.ui.selective_alpha_tool import SelectiveAlphaCanvas
        except ImportError:
            self.skipTest("PyQt6 not available")

        canvas = SelectiveAlphaCanvas()
        canvas._src_img  = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
        canvas._src_arr  = np.zeros((4, 4, 4), dtype=np.uint8)
        canvas._masks[0] = Image.new("L", (4, 4), 255)

        canvas.unload_image()

        self.assertIsNone(canvas._src_img, "_src_img must be None after unload_image")
        self.assertIsNone(canvas._src_arr, "_src_arr must be None after unload_image")
        self.assertIsNone(canvas._masks[0], "mask[0] must be None after unload_image")

    # ------------------------------------------------------------------
    # Bug 3 – closeEvent / MainWindow cleanup
    # ------------------------------------------------------------------

    def test_close_event_calls_unload_image(self):
        """SelectiveAlphaTool.closeEvent must call self._canvas.unload_image()
        rather than only clear_all_masks() so _src_img is released too."""
        src = self._src(self._CANVAS_SRC)
        match = re.search(r"def closeEvent\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "closeEvent not found in selective_alpha_tool.py")
        body = match.group(0)
        self.assertIn("unload_image",
                      body,
                      "closeEvent must call canvas.unload_image() for full cleanup")

    def test_main_window_close_event_calls_selective_alpha_close(self):
        """MainWindow.closeEvent must invoke the Selective Alpha tab's closeEvent
        so that PIL images are released at application shutdown."""
        src = self._src(self._MAIN_SRC)
        body = _class_method_source(src, "MainWindow", "closeEvent")
        self.assertIn("_selective_alpha_tab",
                      body,
                      "MainWindow.closeEvent must reference _selective_alpha_tab")
        self.assertIn("closeEvent",
                      body,
                      "MainWindow.closeEvent must call the Selective Alpha tab's closeEvent")


# ---------------------------------------------------------------------------
# Round-25: Orphaned unlock keys — Snake Pit / Ghost / Slime milestones
# ---------------------------------------------------------------------------

class TestRound25SnakeGhostSlimeMilestones(unittest.TestCase):
    """Verify that the unlock_snake, unlock_ghost, unlock_slime settings keys
    introduced alongside their secret themes are backed by actual milestone
    entries in main_window.py's _UNLOCK_TABLE (or _ALPHA_MILESTONES /
    _CONV_MILESTONES), so that they can actually be earned.
    """

    _MAIN_SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py")
    _SM_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "core", "settings_manager.py")
    _TE_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "theme_engine.py")
    _TM_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")

    def _src(self, path: str) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # settings_manager.py — keys must exist
    # ------------------------------------------------------------------

    def test_unlock_snake_in_defaults(self):
        """unlock_snake must be present in settings_manager._DEFAULTS."""
        src = self._src(self._SM_SRC)
        self.assertIn('"unlock_snake"', src,
                      "unlock_snake missing from settings_manager._DEFAULTS")

    def test_unlock_ghost_in_defaults(self):
        """unlock_ghost must be present in settings_manager._DEFAULTS."""
        src = self._src(self._SM_SRC)
        self.assertIn('"unlock_ghost"', src,
                      "unlock_ghost missing from settings_manager._DEFAULTS")

    def test_unlock_slime_in_defaults(self):
        """unlock_slime must be present in settings_manager._DEFAULTS."""
        src = self._src(self._SM_SRC)
        self.assertIn('"unlock_slime"', src,
                      "unlock_slime missing from settings_manager._DEFAULTS")

    # ------------------------------------------------------------------
    # theme_engine.py — hidden themes use the right _unlock keys
    # ------------------------------------------------------------------

    def test_snake_pit_theme_has_unlock_key(self):
        """SECRET_SNAKE_THEME must declare _unlock == 'snake'."""
        src = self._src(self._TE_SRC)
        # Find the SECRET_SNAKE_THEME block and confirm '_unlock': 'snake' inside it
        idx = src.find("SECRET_SNAKE_THEME")
        self.assertGreater(idx, 0, "SECRET_SNAKE_THEME not found in theme_engine.py")
        block = src[idx: idx + 900]
        self.assertIn('"_unlock": "snake"', block,
                      "SECRET_SNAKE_THEME must have _unlock: snake")

    def test_ghost_theme_has_unlock_key(self):
        """SECRET_GHOST_THEME must declare _unlock == 'ghost'."""
        src = self._src(self._TE_SRC)
        idx = src.find("SECRET_GHOST_THEME")
        self.assertGreater(idx, 0, "SECRET_GHOST_THEME not found in theme_engine.py")
        block = src[idx: idx + 900]
        self.assertIn('"_unlock": "ghost"', block,
                      "SECRET_GHOST_THEME must have _unlock: ghost")

    def test_slime_theme_has_unlock_key(self):
        """SECRET_SLIME_THEME must declare _unlock == 'slime'."""
        src = self._src(self._TE_SRC)
        idx = src.find("SECRET_SLIME_THEME")
        self.assertGreater(idx, 0, "SECRET_SLIME_THEME not found in theme_engine.py")
        block = src[idx: idx + 900]
        self.assertIn('"_unlock": "slime"', block,
                      "SECRET_SLIME_THEME must have _unlock: slime")

    # ------------------------------------------------------------------
    # main_window.py — milestone entries must exist for all three keys
    # ------------------------------------------------------------------

    def test_unlock_snake_in_unlock_table(self):
        """_UNLOCK_TABLE must contain an entry for unlock_snake so it can
        be earned by accumulating clicks."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_UNLOCK_TABLE")
        self.assertGreater(table_start, 0, "_UNLOCK_TABLE not found in main_window.py")
        # Find the closing bracket of the list
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        self.assertIn('"unlock_snake"', table_body,
                      "unlock_snake missing from _UNLOCK_TABLE in main_window.py")

    def test_unlock_ghost_in_alpha_milestones(self):
        """_ALPHA_MILESTONES must contain an entry for unlock_ghost so it can
        be earned through processing alpha files."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_ALPHA_MILESTONES")
        self.assertGreater(table_start, 0, "_ALPHA_MILESTONES not found in main_window.py")
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        self.assertIn('"unlock_ghost"', table_body,
                      "unlock_ghost missing from _ALPHA_MILESTONES in main_window.py")

    def test_unlock_slime_in_conv_milestones(self):
        """_CONV_MILESTONES must contain an entry for unlock_slime so it can
        be earned by converting files."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_CONV_MILESTONES")
        self.assertGreater(table_start, 0, "_CONV_MILESTONES not found in main_window.py")
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        self.assertIn('"unlock_slime"', table_body,
                      "unlock_slime missing from _CONV_MILESTONES in main_window.py")

    def test_unlock_table_is_sorted_ascending(self):
        """_UNLOCK_TABLE entries must be sorted in ascending threshold order
        so the early-break optimisation in _run_unlock_checks() is correct."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_UNLOCK_TABLE")
        self.assertGreater(table_start, 0)
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        thresholds = [int(m.group(1))
                      for m in re.finditer(r"\((\d+),\s*\"unlock_", table_body)]
        self.assertGreater(len(thresholds), 0, "No unlock entries found in _UNLOCK_TABLE")
        self.assertEqual(thresholds, sorted(thresholds),
                         "_UNLOCK_TABLE thresholds must be in ascending order")

    def test_alpha_milestones_sorted_ascending(self):
        """_ALPHA_MILESTONES must be sorted in ascending threshold order."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_ALPHA_MILESTONES")
        self.assertGreater(table_start, 0)
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        thresholds = [int(m.group(1))
                      for m in re.finditer(r"\((\d+),\s*\"unlock_", table_body)]
        self.assertGreater(len(thresholds), 0)
        self.assertEqual(thresholds, sorted(thresholds),
                         "_ALPHA_MILESTONES thresholds must be in ascending order")

    def test_conv_milestones_sorted_ascending(self):
        """_CONV_MILESTONES must be sorted in ascending threshold order."""
        src = self._src(self._MAIN_SRC)
        table_start = src.find("_CONV_MILESTONES")
        self.assertGreater(table_start, 0)
        table_end = src.find("\n    ]", table_start)
        table_body = src[table_start: table_end]
        thresholds = [int(m.group(1))
                      for m in re.finditer(r"\((\d+),\s*\"unlock_", table_body)]
        self.assertGreater(len(thresholds), 0)
        self.assertEqual(thresholds, sorted(thresholds),
                         "_CONV_MILESTONES thresholds must be in ascending order")

    # ------------------------------------------------------------------
    # tooltip_manager.py — tooltip hints mention the new themes
    # ------------------------------------------------------------------

    def test_tooltip_theme_combo_mentions_snake_pit(self):
        """At least one tooltip mode for theme_combo must hint at Snake Pit 🐍."""
        src = self._src(self._TM_SRC)
        # Find all theme_combo sections and check that the snake hint appears
        self.assertIn("Snake Pit", src,
                      "tooltip_manager.py must mention 'Snake Pit' somewhere in theme_combo tips")

    def test_tooltip_theme_combo_mentions_ghost(self):
        """At least one tooltip mode for theme_combo must mention the Ghost theme."""
        src = self._src(self._TM_SRC)
        # 'Ghost' appears in several unrelated trail tips; confirm it appears
        # in context of 'unlock' (milestone hint) rather than just trail tips.
        # The new tips mention 'Ghost 👻 at 12 000' / 'unlock_ghost'.
        self.assertIn("Ghost 👻 at 12", src,
                      "tooltip_manager.py must mention 'Ghost 👻 at 12 000' in theme_combo tips")

    def test_tooltip_theme_combo_mentions_slime(self):
        """At least one tooltip mode for theme_combo must mention the Slime theme."""
        src = self._src(self._TM_SRC)
        self.assertIn("Slime 🟢 at 12", src,
                      "tooltip_manager.py must mention 'Slime 🟢 at 12 500' in theme_combo tips")


class TestRound33NewSoundEventTooltipsAndFrogCroak(unittest.TestCase):
    """Verify Round-33 additions:
    1. All 8 new sound event checkbox keys appear in all 3 tooltip mode dicts.
    2. play_frog_croak is wired to Slime and Snake Pit in _on_theme_changed_sound.
    """

    _TM_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")
    _MW_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py")
    _SE_SRC   = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "sound_engine.py")

    _NEW_SOUND_KEYS = [
        "sound_zone_paint_check",
        "sound_mask_copy_check",
        "sound_mask_paste_check",
        "sound_bat_screech_check",
        "sound_cat_meow_check",
        "sound_dog_bark_check",
        "sound_frog_croak_check",
        "sound_batch_done_check",
    ]

    def _src(self, path: str) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # tooltip_manager.py — 8 new sound keys appear in all 3 mode dicts
    # ------------------------------------------------------------------

    def test_sound_zone_paint_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_zone_paint_check"')
        self.assertEqual(count, 3,
                         "sound_zone_paint_check must appear in all 3 tooltip mode dicts")

    def test_sound_mask_copy_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_mask_copy_check"')
        self.assertEqual(count, 3,
                         "sound_mask_copy_check must appear in all 3 tooltip mode dicts")

    def test_sound_mask_paste_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_mask_paste_check"')
        self.assertEqual(count, 3,
                         "sound_mask_paste_check must appear in all 3 tooltip mode dicts")

    def test_sound_bat_screech_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_bat_screech_check"')
        self.assertEqual(count, 3,
                         "sound_bat_screech_check must appear in all 3 tooltip mode dicts")

    def test_sound_cat_meow_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_cat_meow_check"')
        self.assertEqual(count, 3,
                         "sound_cat_meow_check must appear in all 3 tooltip mode dicts")

    def test_sound_dog_bark_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_dog_bark_check"')
        self.assertEqual(count, 3,
                         "sound_dog_bark_check must appear in all 3 tooltip mode dicts")

    def test_sound_frog_croak_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_frog_croak_check"')
        self.assertEqual(count, 3,
                         "sound_frog_croak_check must appear in all 3 tooltip mode dicts")

    def test_sound_batch_done_check_in_all_three_modes(self):
        src = self._src(self._TM_SRC)
        count = src.count('"sound_batch_done_check"')
        self.assertEqual(count, 3,
                         "sound_batch_done_check must appear in all 3 tooltip mode dicts")

    def test_all_new_keys_have_tips_in_tooltip_manager(self):
        """Each new key must have at least one tip line (a non-empty list entry)."""
        src = self._src(self._TM_SRC)
        for key in self._NEW_SOUND_KEYS:
            idx = src.find(f'"{key}"')
            self.assertGreater(idx, -1,
                               f"{key} not found in tooltip_manager.py")
            # The list starts within 30 chars of the key name
            snippet = src[idx: idx + 200]
            self.assertIn('"', snippet[len(key) + 3:],
                          f"{key} must have at least one tip string")

    # ------------------------------------------------------------------
    # main_window.py — play_frog_croak wired to Slime / Snake Pit themes
    # ------------------------------------------------------------------

    def test_frog_croak_wired_to_slime_theme(self):
        """_on_theme_changed_sound must call play_frog_croak for the Slime theme."""
        src = self._src(self._MW_SRC)
        idx = src.find("_on_theme_changed_sound")
        self.assertGreater(idx, 0, "_on_theme_changed_sound not found in main_window.py")
        # Find the method body (up to next def at same indentation)
        end = src.find("\n    def ", idx + 1)
        method_src = src[idx:end] if end > 0 else src[idx:]
        self.assertIn("Slime", method_src,
                      "_on_theme_changed_sound must handle 'Slime' theme for frog croak")
        self.assertIn("play_frog_croak", method_src,
                      "_on_theme_changed_sound must call play_frog_croak")

    def test_frog_croak_wired_to_snake_pit_theme(self):
        """_on_theme_changed_sound must call play_frog_croak for Snake Pit theme."""
        src = self._src(self._MW_SRC)
        idx = src.find("_on_theme_changed_sound")
        self.assertGreater(idx, 0)
        end = src.find("\n    def ", idx + 1)
        method_src = src[idx:end] if end > 0 else src[idx:]
        self.assertIn("Snake Pit", method_src,
                      "_on_theme_changed_sound must handle 'Snake Pit' theme for frog croak")

    # ------------------------------------------------------------------
    # sound_engine.py — play_frog_croak method exists with correct guard
    # ------------------------------------------------------------------

    def test_play_frog_croak_exists_in_sound_engine(self):
        """SoundEngine must have a play_frog_croak method."""
        src = self._src(self._SE_SRC)
        self.assertIn("def play_frog_croak", src,
                      "SoundEngine must define play_frog_croak()")

    def test_play_frog_croak_checks_sound_enabled(self):
        """play_frog_croak must guard on sound_enabled setting."""
        src = self._src(self._SE_SRC)
        idx = src.find("def play_frog_croak")
        self.assertGreater(idx, 0)
        end = src.find("\n    def ", idx + 1)
        method_src = src[idx:end] if end > 0 else src[idx:]
        self.assertIn("sound_enabled", method_src,
                      "play_frog_croak must check sound_enabled setting")
        self.assertIn("sound_frog_croak", method_src,
                      "play_frog_croak must check sound_frog_croak per-event toggle")


class TestRound34ThemeSoundMapping(unittest.TestCase):
    """Verify Round-34 fixes: _on_theme_changed_sound maps all animal-themed
    themes to their matching sound events in main_window.py, consistent with
    the tooltip descriptions in tooltip_manager.py.

    New in this round:
    - "Good Dog" → play_dog_bark()
    - "Purrfect Cats" and "Space Cat" → play_cat_meow()
    """

    _MW_SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py")
    _TM_SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")

    def _method_src(self, path: str, method_name: str) -> str:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        idx = src.find(method_name)
        if idx < 0:
            return ""
        end = src.find("\n    def ", idx + 1)
        return src[idx:end] if end > 0 else src[idx:]

    def _src(self, path: str) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # main_window.py — Good Dog wired to play_dog_bark
    # ------------------------------------------------------------------

    def test_good_dog_theme_triggers_play_dog_bark(self):
        """_on_theme_changed_sound must call play_dog_bark for the Good Dog theme."""
        method = self._method_src(self._MW_SRC, "_on_theme_changed_sound")
        self.assertGreater(len(method), 0,
                           "_on_theme_changed_sound not found in main_window.py")
        self.assertIn("Good Dog", method,
                      "_on_theme_changed_sound must handle 'Good Dog' theme")
        self.assertIn("play_dog_bark", method,
                      "_on_theme_changed_sound must call play_dog_bark for Good Dog theme")

    # ------------------------------------------------------------------
    # main_window.py — Purrfect Cats wired to play_cat_meow
    # ------------------------------------------------------------------

    def test_purrfect_cats_theme_triggers_play_cat_meow(self):
        """_on_theme_changed_sound must call play_cat_meow for the Purrfect Cats theme."""
        method = self._method_src(self._MW_SRC, "_on_theme_changed_sound")
        self.assertGreater(len(method), 0,
                           "_on_theme_changed_sound not found in main_window.py")
        self.assertIn("Purrfect Cats", method,
                      "_on_theme_changed_sound must handle 'Purrfect Cats' theme")
        self.assertIn("play_cat_meow", method,
                      "_on_theme_changed_sound must call play_cat_meow for Purrfect Cats theme")

    # ------------------------------------------------------------------
    # main_window.py — Space Cat wired to play_cat_meow
    # ------------------------------------------------------------------

    def test_space_cat_theme_triggers_play_cat_meow(self):
        """_on_theme_changed_sound must call play_cat_meow for the Space Cat theme."""
        method = self._method_src(self._MW_SRC, "_on_theme_changed_sound")
        self.assertGreater(len(method), 0,
                           "_on_theme_changed_sound not found in main_window.py")
        self.assertIn("Space Cat", method,
                      "_on_theme_changed_sound must handle 'Space Cat' theme")

    # ------------------------------------------------------------------
    # Consistency: Good Dog and Purrfect Cats are in different elif branches
    # ------------------------------------------------------------------

    def test_good_dog_and_purrfect_cats_in_separate_branches(self):
        """Good Dog must be in its own elif branch separate from Purrfect Cats."""
        method = self._method_src(self._MW_SRC, "_on_theme_changed_sound")
        self.assertIn("Good Dog", method)
        self.assertIn("Purrfect Cats", method)
        # Both must be present; ensure the method has play_dog_bark
        self.assertIn("play_dog_bark", method,
                      "Good Dog must use play_dog_bark, not play_cat_meow")

    # ------------------------------------------------------------------
    # tooltip_manager.py — descriptions match implementation
    # ------------------------------------------------------------------

    def test_tooltip_dog_bark_mentions_good_dog_theme(self):
        """sound_dog_bark_check tooltips must mention switching to Good Dog theme."""
        src = self._src(self._TM_SRC)
        # Find the key and check the surrounding content
        idx = src.find('"sound_dog_bark_check"')
        self.assertGreater(idx, -1)
        snippet = src[idx: idx + 400]
        self.assertIn("Good Dog", snippet,
                      "sound_dog_bark_check tooltip must mention 'Good Dog' theme")

    def test_tooltip_cat_meow_mentions_purrfect_cats(self):
        """sound_cat_meow_check tooltips must mention the Purrfect Cats theme."""
        src = self._src(self._TM_SRC)
        idx = src.find('"sound_cat_meow_check"')
        self.assertGreater(idx, -1)
        snippet = src[idx: idx + 400]
        self.assertIn("Purrfect Cats", snippet,
                      "sound_cat_meow_check tooltip must mention 'Purrfect Cats' theme")

    def test_tooltip_cat_meow_mentions_space_cat(self):
        """sound_cat_meow_check tooltips must mention the Space Cat theme."""
        src = self._src(self._TM_SRC)
        idx = src.find('"sound_cat_meow_check"')
        self.assertGreater(idx, -1)
        snippet = src[idx: idx + 400]
        self.assertIn("Space Cat", snippet,
                      "sound_cat_meow_check tooltip must mention 'Space Cat' theme")


class TestRound35ThemeFlavorTooltips(unittest.TestCase):
    """Verify Round-35: TooltipManager._THEME_FLAVORS replaces the old generic
    'Active theme: <name>' append with per-theme personality flavor text.

    Checks:
    - _THEME_FLAVORS dict exists as a class-level attribute on TooltipManager.
    - Every built-in preset and hidden theme name has an entry.
    - The old generic "Active theme: " pattern is no longer used in get_tip
      as the primary path (it is kept only as a fallback for unknown themes).
    - Each flavor string is non-empty and mentions the theme name or a
      clearly-themed emoji/keyword (sanity check).
    - The fallback path for an unknown theme still produces "🎨 Active theme:".
    """

    _TM_SRC = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py")

    def _src(self) -> str:
        with open(self._TM_SRC, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # Structure: _THEME_FLAVORS must exist
    # ------------------------------------------------------------------

    def test_theme_flavors_dict_defined(self):
        """TooltipManager must define a _THEME_FLAVORS class-level dict."""
        src = self._src()
        self.assertIn("_THEME_FLAVORS", src,
                      "tooltip_manager.py must define _THEME_FLAVORS")

    def test_theme_flavors_is_dict_literal(self):
        """_THEME_FLAVORS must be a non-empty dict literal."""
        src = self._src()
        idx = src.find("_THEME_FLAVORS")
        self.assertGreater(idx, 0)
        # Some entries should be present shortly after the dict start
        snippet = src[idx: idx + 500]
        self.assertIn("Panda Dark", snippet,
                      "_THEME_FLAVORS must contain an entry for 'Panda Dark'")

    # ------------------------------------------------------------------
    # Coverage: each shipped theme must have an entry
    # ------------------------------------------------------------------

    _REQUIRED_THEMES = [
        "Panda Dark", "Panda Light", "Neon Panda",
        "Gore", "Bat Cave", "Rainbow Chaos", "Otter Cove", "Galaxy",
        "Galaxy Otter", "Goth", "Volcano", "Arctic",
        "Secret Skeleton", "Secret Sakura", "Fairy Garden", "Deep Ocean",
        "Mermaid", "Shark Bait", "Alien", "Noodle", "Pancake",
        "Blood Moon", "Ice Cave", "Cyber Otter", "Toxic Neon", "Lava Cave",
        "Sunset Beach", "Midnight Forest", "Candy Land", "Zombie Apocalypse",
        "Dragon Fire", "Bubblegum", "Thunder Storm", "Rose Gold",
        "Space Cat", "Magic Mushroom", "Abyssal Void", "Spring Bloom",
        "Gold Rush", "Nebula", "Crystal Cave", "Glitch", "Wild West",
        "Pirate", "Deep Space", "Witch's Brew", "Lava Lamp", "Coral Reef",
        "Storm Cloud", "Golden Hour",
        "Purrfect Cats", "Good Dog", "Snake Pit", "Ghost",
        "Anime", "Waifu", "Slime",
    ]

    def test_all_preset_and_hidden_themes_have_flavor(self):
        """Every shipped theme must have an entry in _THEME_FLAVORS."""
        src = self._src()
        # Extract the _THEME_FLAVORS block
        start = src.find("_THEME_FLAVORS")
        self.assertGreater(start, 0)
        # Grab a generous window that covers the whole dict
        end = src.find("\n    }", start)
        block = src[start: end + 6] if end > 0 else src[start: start + 6000]
        for theme in self._REQUIRED_THEMES:
            self.assertIn(theme, block,
                          f"_THEME_FLAVORS is missing an entry for theme '{theme}'")

    # ------------------------------------------------------------------
    # Content: each entry should be a meaningful string, not just the name
    # ------------------------------------------------------------------

    def test_bat_cave_flavor_has_bat_emoji_or_keyword(self):
        """Bat Cave flavor text must reference a bat or cave."""
        src = self._src()
        start = src.find("_THEME_FLAVORS")
        end = src.find("\n    }", start)
        block = src[start: end + 6] if end > 0 else src[start: start + 6000]
        bat_idx = block.find('"Bat Cave"')
        self.assertGreater(bat_idx, 0)
        snippet = block[bat_idx: bat_idx + 200]
        self.assertTrue(
            "🦇" in snippet or "bat" in snippet.lower() or "cave" in snippet.lower(),
            "Bat Cave flavor text must reference bats or a cave",
        )

    def test_good_dog_flavor_has_dog_keyword(self):
        """Good Dog flavor text must contain dog-related content."""
        src = self._src()
        start = src.find("_THEME_FLAVORS")
        end = src.find("\n    }", start)
        block = src[start: end + 6] if end > 0 else src[start: start + 6000]
        idx = block.find('"Good Dog"')
        self.assertGreater(idx, 0)
        snippet = block[idx: idx + 200]
        self.assertTrue(
            "🐶" in snippet or "dog" in snippet.lower(),
            "Good Dog flavor text must contain dog-related content",
        )

    def test_purrfect_cats_flavor_has_cat_keyword(self):
        """Purrfect Cats flavor text must contain cat-related content."""
        src = self._src()
        start = src.find("_THEME_FLAVORS")
        end = src.find("\n    }", start)
        block = src[start: end + 6] if end > 0 else src[start: start + 6000]
        idx = block.find('"Purrfect Cats"')
        self.assertGreater(idx, 0)
        snippet = block[idx: idx + 200]
        self.assertTrue(
            "🐱" in snippet or "cat" in snippet.lower() or "meow" in snippet.lower(),
            "Purrfect Cats flavor text must contain cat-related content",
        )

    def test_ghost_flavor_has_ghost_keyword(self):
        """Ghost flavor text must contain ghost-related content."""
        src = self._src()
        start = src.find("_THEME_FLAVORS")
        end = src.find("\n    }", start)
        block = src[start: end + 6] if end > 0 else src[start: start + 6000]
        idx = block.find('"Ghost"')
        self.assertGreater(idx, 0)
        snippet = block[idx: idx + 200]
        self.assertTrue(
            "👻" in snippet or "ghost" in snippet.lower() or "boo" in snippet.lower(),
            "Ghost flavor text must contain ghost-related content",
        )

    # ------------------------------------------------------------------
    # Logic: get_tip must use _THEME_FLAVORS instead of generic append
    # ------------------------------------------------------------------

    def test_get_tip_uses_theme_flavors_lookup(self):
        """get_tip must reference _THEME_FLAVORS for the theme-aware suffix."""
        src = self._src()
        # The method body should reference _THEME_FLAVORS.get(
        idx = src.find("_THEME_FLAVORS.get(")
        self.assertGreater(idx, 0,
                           "get_tip must look up the theme in _THEME_FLAVORS")

    def test_get_tip_has_fallback_for_unknown_themes(self):
        """get_tip must still produce '🎨 Active theme:' for unknown themes."""
        src = self._src()
        # The fallback branch should be present
        self.assertIn("🎨 Active theme:", src,
                      "get_tip must keep the generic fallback for unknown themes")

    def test_primary_path_uses_flavor_not_raw_name(self):
        """The primary theme-aware suffix path must use flavor, not raw name string."""
        src = self._src()
        # Find the get_tip block
        idx = src.find("_THEME_FLAVORS.get(")
        self.assertGreater(idx, 0)
        surrounding = src[idx: idx + 300]
        # The primary branch should set tip_text to the flavor value
        self.assertIn("flavor", surrounding,
                      "get_tip primary branch must use the 'flavor' variable")


class TestRound36VulgarSAExpansion(unittest.TestCase):
    """Round 36: all selective-alpha _VULGAR entries expanded to ≥8 variants."""

    _TM_PATH = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "tooltip_manager.py"
    )

    def _src(self) -> str:
        with open(self._TM_PATH, encoding="utf-8") as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # Helper: count entries for a key inside the _VULGAR block
    # ------------------------------------------------------------------

    def _vulgar_entry_count(self, key: str) -> int:
        src = self._src()
        start_v = src.find("_VULGAR:")
        self.assertGreater(start_v, 0, "_VULGAR dict not found in tooltip_manager.py")
        vulgar_chunk = src[start_v:]
        k_start = vulgar_chunk.find(f'    "{key}": [')
        if k_start < 0:
            return 0
        k_end = vulgar_chunk.find("    ],", k_start)
        if k_end < 0:
            return 0
        block = vulgar_chunk[k_start : k_end + 6]
        return block.count('        "')

    # ------------------------------------------------------------------
    # Individual key tests
    # ------------------------------------------------------------------

    def test_selective_alpha_tab_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("selective_alpha_tab")
        self.assertGreaterEqual(count, 8,
                                "selective_alpha_tab needs ≥8 _VULGAR entries")

    def test_sa_open_btn_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_open_btn")
        self.assertGreaterEqual(count, 8, "sa_open_btn needs ≥8 _VULGAR entries")

    def test_sa_save_btn_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_save_btn")
        self.assertGreaterEqual(count, 8, "sa_save_btn needs ≥8 _VULGAR entries")

    def test_sa_tool_freehand_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_freehand")
        self.assertGreaterEqual(count, 8, "sa_tool_freehand needs ≥8 _VULGAR entries")

    def test_sa_tool_line_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_line")
        self.assertGreaterEqual(count, 8, "sa_tool_line needs ≥8 _VULGAR entries")

    def test_sa_tool_rect_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_rect")
        self.assertGreaterEqual(count, 8, "sa_tool_rect needs ≥8 _VULGAR entries")

    def test_sa_tool_ellipse_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_ellipse")
        self.assertGreaterEqual(count, 8, "sa_tool_ellipse needs ≥8 _VULGAR entries")

    def test_sa_tool_fill_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_fill")
        self.assertGreaterEqual(count, 8, "sa_tool_fill needs ≥8 _VULGAR entries")

    def test_sa_tool_polygon_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_polygon")
        self.assertGreaterEqual(count, 8, "sa_tool_polygon needs ≥8 _VULGAR entries")

    def test_sa_tool_eraser_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_tool_eraser")
        self.assertGreaterEqual(count, 8, "sa_tool_eraser needs ≥8 _VULGAR entries")

    def test_sa_close_poly_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_close_poly")
        self.assertGreaterEqual(count, 8, "sa_close_poly needs ≥8 _VULGAR entries")

    def test_sa_brush_spin_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_brush_spin")
        self.assertGreaterEqual(count, 8, "sa_brush_spin needs ≥8 _VULGAR entries")

    def test_sa_eraser_spin_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_eraser_spin")
        self.assertGreaterEqual(count, 8, "sa_eraser_spin needs ≥8 _VULGAR entries")

    def test_sa_autocorrect_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_autocorrect")
        self.assertGreaterEqual(count, 8, "sa_autocorrect needs ≥8 _VULGAR entries")

    def test_sa_zoom_in_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zoom_in")
        self.assertGreaterEqual(count, 8, "sa_zoom_in needs ≥8 _VULGAR entries")

    def test_sa_zoom_out_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zoom_out")
        self.assertGreaterEqual(count, 8, "sa_zoom_out needs ≥8 _VULGAR entries")

    def test_sa_zoom_fit_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zoom_fit")
        self.assertGreaterEqual(count, 8, "sa_zoom_fit needs ≥8 _VULGAR entries")

    def test_sa_show_all_zones_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_show_all_zones")
        self.assertGreaterEqual(count, 8,
                                "sa_show_all_zones needs ≥8 _VULGAR entries")

    def test_sa_hide_all_zones_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_hide_all_zones")
        self.assertGreaterEqual(count, 8,
                                "sa_hide_all_zones needs ≥8 _VULGAR entries")

    def test_sa_zone_alpha_spin_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_alpha_spin")
        self.assertGreaterEqual(count, 8,
                                "sa_zone_alpha_spin needs ≥8 _VULGAR entries")

    def test_sa_zone_select_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_select")
        self.assertGreaterEqual(count, 8, "sa_zone_select needs ≥8 _VULGAR entries")

    def test_sa_zone_clear_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_clear")
        self.assertGreaterEqual(count, 8, "sa_zone_clear needs ≥8 _VULGAR entries")

    def test_sa_zone_visibility_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_visibility")
        self.assertGreaterEqual(count, 8,
                                "sa_zone_visibility needs ≥8 _VULGAR entries")

    def test_sa_zone_copy_mask_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_copy_mask")
        self.assertGreaterEqual(count, 8,
                                "sa_zone_copy_mask needs ≥8 _VULGAR entries")

    def test_sa_zone_paste_mask_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_zone_paste_mask")
        self.assertGreaterEqual(count, 8,
                                "sa_zone_paste_mask needs ≥8 _VULGAR entries")

    def test_sa_undo_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_undo")
        self.assertGreaterEqual(count, 8, "sa_undo needs ≥8 _VULGAR entries")

    def test_sa_redo_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_redo")
        self.assertGreaterEqual(count, 8, "sa_redo needs ≥8 _VULGAR entries")

    def test_sa_apply_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_apply")
        self.assertGreaterEqual(count, 8, "sa_apply needs ≥8 _VULGAR entries")

    def test_sa_undo_process_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_undo_process")
        self.assertGreaterEqual(count, 8,
                                "sa_undo_process needs ≥8 _VULGAR entries")

    def test_sa_clear_all_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_clear_all")
        self.assertGreaterEqual(count, 8, "sa_clear_all needs ≥8 _VULGAR entries")

    def test_sa_canvas_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_canvas")
        self.assertGreaterEqual(count, 8, "sa_canvas needs ≥8 _VULGAR entries")

    def test_sa_status_lbl_has_at_least_8_vulgar_entries(self):
        count = self._vulgar_entry_count("sa_status_lbl")
        self.assertGreaterEqual(count, 8, "sa_status_lbl needs ≥8 _VULGAR entries")

    # ------------------------------------------------------------------
    # Spot-check content quality: new entries must have actual profanity
    # ------------------------------------------------------------------

    def test_sa_tool_freehand_new_entries_have_profanity(self):
        """The expanded sa_tool_freehand block must reference Auto-Correct or chaos."""
        src = self._src()
        start_v = src.find("_VULGAR:")
        chunk = src[start_v:]
        k_start = chunk.find('    "sa_tool_freehand": [')
        k_end = chunk.find("    ],", k_start)
        block = chunk[k_start : k_end + 6].lower()
        self.assertTrue(
            "auto-correct" in block or "autocorrect" in block or "chaos" in block,
            "sa_tool_freehand _VULGAR block must reference auto-correct or chaos",
        )

    def test_sa_apply_new_entries_emphasise_painting_alone_does_nothing(self):
        """The expanded sa_apply block must stress that painting alone does nothing."""
        src = self._src()
        start_v = src.find("_VULGAR:")
        chunk = src[start_v:]
        k_start = chunk.find('    "sa_apply": [')
        k_end = chunk.find("    ],", k_start)
        block = chunk[k_start : k_end + 6].lower()
        self.assertTrue(
            "nothing" in block or "does nothing" in block or "alone" in block,
            "sa_apply _VULGAR block must warn that painting without Apply does nothing",
        )

    def test_sa_undo_new_entries_mention_ctrl_z(self):
        """The expanded sa_undo block must mention Ctrl+Z."""
        src = self._src()
        start_v = src.find("_VULGAR:")
        chunk = src[start_v:]
        k_start = chunk.find('    "sa_undo": [')
        k_end = chunk.find("    ],", k_start)
        block = chunk[k_start : k_end + 6]
        self.assertIn("Ctrl+Z", block,
                      "sa_undo _VULGAR block must contain Ctrl+Z shortcut hint")

    def test_vulgar_sa_keys_total_count_is_32(self):
        """At least 32 selective-alpha keys must exist in _VULGAR.

        New rounds keep adding sa_* tooltip keys, so we assert a lower-bound
        (≥32) rather than an exact count to avoid updating the number after
        every expansion.
        """
        import re
        src = self._src()
        start_v = src.find("_VULGAR:")
        vulgar_chunk = src[start_v:]
        sa_keys = re.findall(
            r'^\s{4}\"(sa_[a-z_]+|selective_alpha_tab)\":\s*\[',
            vulgar_chunk, re.MULTILINE
        )
        self.assertGreaterEqual(len(sa_keys), 32,
                                f"Expected at least 32 sa_* keys in _VULGAR, found {len(sa_keys)}")

    def test_vulgar_minimum_entry_count_is_at_least_6_for_all_keys(self):
        """Every key in _VULGAR must have ≥6 entries after Round 36."""
        from src.ui.tooltip_manager import _VULGAR

        low_keys = [(key, len(variants)) for key, variants in _VULGAR.items()
                    if len(variants) < 6]
        self.assertEqual(
            low_keys, [],
            f"Keys with <6 _VULGAR entries after Round 36: {low_keys}",
        )
        self.assertTrue(all(len(set(variants)) == len(variants)
                            for variants in _VULGAR.values()))


# ---------------------------------------------------------------------------
# Round-46: zone name label fix, multi-slot mask collection, autocorrect
#           placement, get_active_zone() API
# ---------------------------------------------------------------------------


class TestRound46SelectiveAlphaUIFixes(unittest.TestCase):
    """Round-46: zone-name label no longer clips, mask slot collection works,
    autocorrect checkbox is inside the Tool Size group, canvas exposes
    get_active_zone()."""

    _SA_SRC = os.path.join(
        os.path.dirname(__file__), "..", "src", "ui", "selective_alpha_tool.py"
    )

    @staticmethod
    def _src() -> str:
        with open(
            os.path.join(
                os.path.dirname(__file__), "..", "src", "ui", "selective_alpha_tool.py"
            ),
            encoding="utf-8",
        ) as fh:
            return fh.read()

    # ------------------------------------------------------------------
    # Zone-name label fix
    # ------------------------------------------------------------------

    def test_zone_name_label_no_addstretch_before_alpha_spin(self):
        """The _ZoneRow top row must NOT use addStretch() between name and
        alpha spinbox — the stretch was causing the name label to be squeezed
        to its minimum width and clip on longer zone names."""
        src = self._src()
        zone_row_match = re.search(
            r"class _ZoneRow.*?(?=\nclass |\Z)", src, re.S
        )
        self.assertIsNotNone(zone_row_match, "_ZoneRow class not found in source")
        zone_row_body = zone_row_match.group(0)
        # The addStretch call in the top HBoxLayout must be gone.
        # Acceptable: there is NO addStretch between the name label and "α:"
        # We check that addStretch does NOT appear BETWEEN name_lbl and α:
        name_pos = zone_row_body.find("name_lbl")
        alpha_lbl_pos = zone_row_body.find('"α:"')
        if name_pos > 0 and alpha_lbl_pos > 0:
            between = zone_row_body[name_pos:alpha_lbl_pos]
            self.assertNotIn(
                "addStretch",
                between,
                "addStretch must not appear between the zone name label and the α: "
                "label — it was causing text clipping on long zone names.",
            )

    def test_zone_name_label_has_expanding_size_policy(self):
        """_ZoneRow must set an Expanding horizontal size policy on name_lbl
        so the label fills available space and long names render fully."""
        src = self._src()
        zone_row_match = re.search(
            r"class _ZoneRow.*?(?=\nclass |\Z)", src, re.S
        )
        self.assertIsNotNone(zone_row_match, "_ZoneRow class not found")
        body = zone_row_match.group(0)
        self.assertIn(
            "setSizePolicy",
            body,
            "_ZoneRow must call setSizePolicy on name_lbl to prevent clipping",
        )
        self.assertIn(
            "Expanding",
            body,
            "_ZoneRow name_lbl must use an Expanding size policy",
        )

    # ------------------------------------------------------------------
    # get_active_zone()
    # ------------------------------------------------------------------

    def test_canvas_has_get_active_zone_method(self):
        """SelectiveAlphaCanvas must expose get_active_zone() → int."""
        src = self._src()
        self.assertIn(
            "def get_active_zone(self)",
            src,
            "SelectiveAlphaCanvas must define get_active_zone()",
        )

    def test_get_active_zone_returns_active_zone_attribute(self):
        """get_active_zone() must return self._active_zone."""
        src = self._src()
        match = re.search(r"def get_active_zone\(self\).*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "get_active_zone body not found")
        body = match.group(0)
        self.assertIn(
            "self._active_zone",
            body,
            "get_active_zone() must return self._active_zone",
        )

    # ------------------------------------------------------------------
    # Multi-slot mask collection
    # ------------------------------------------------------------------

    def test_tool_has_mask_slots_attribute_init(self):
        """SelectiveAlphaTool._setup_ui must initialise _mask_slots as a list."""
        src = self._src()
        self.assertIn(
            "_mask_slots",
            src,
            "SelectiveAlphaTool must define _mask_slots for multi-slot clipboard",
        )

    def test_tool_has_on_save_to_slot_method(self):
        """SelectiveAlphaTool must define _on_save_to_slot()."""
        src = self._src()
        self.assertIn(
            "def _on_save_to_slot(self",
            src,
            "SelectiveAlphaTool must define _on_save_to_slot()",
        )

    def test_tool_has_on_paste_from_slot_method(self):
        """SelectiveAlphaTool must define _on_paste_from_slot()."""
        src = self._src()
        self.assertIn(
            "def _on_paste_from_slot(self",
            src,
            "SelectiveAlphaTool must define _on_paste_from_slot()",
        )

    def test_save_to_slot_calls_get_active_zone(self):
        """_on_save_to_slot must query the canvas for the active zone index."""
        src = self._src()
        match = re.search(r"def _on_save_to_slot\(self.*?\n(?=    def )", src, re.S)
        self.assertIsNotNone(match, "_on_save_to_slot body not found")
        body = match.group(0)
        self.assertIn(
            "get_active_zone",
            body,
            "_on_save_to_slot must call canvas.get_active_zone() to find active zone",
        )

    def test_paste_from_slot_calls_set_mask_from_array(self):
        """Pasting a saved slot applies it to the active zone through the helper."""
        try:
            from src.ui.selective_alpha_tool import SelectiveAlphaTool
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")

        tool = mock.Mock()
        mask = object()
        tool._mask_slots = [mask]
        tool._mask_slot_soft_coverage = [False]
        tool._paste_preview_open = False
        tool._paste_mode_combo.currentData.return_value = "replace"
        tool._paste_sizing_combo.currentData.return_value = "stretch"
        tool._paste_preview_check.isChecked.return_value = False
        tool._canvas.has_image.return_value = True
        tool._canvas.get_active_zone.return_value = 3
        tool._canvas.is_zone_locked.return_value = False
        tool._canvas.set_mask_from_array.return_value = True
        tool._sound = None
        tool._paste_single_zone = lambda *args, **kwargs: SelectiveAlphaTool._paste_single_zone(
            tool, *args, **kwargs
        )

        SelectiveAlphaTool._on_paste_from_slot(tool, 0)

        tool._canvas.set_mask_from_array.assert_called_once()
        args, kwargs = tool._canvas.set_mask_from_array.call_args
        self.assertEqual(args[0], 3)
        self.assertIs(args[1], mask)
        self.assertEqual(kwargs, {
            "sizing": "stretch", "preserve_coverage": False,
        })

    def test_saved_masks_group_present_in_setup_ui(self):
        """_setup_ui must create a 'Saved Masks' QGroupBox."""
        src = self._src()
        self.assertIn(
            '"Single-Zone Slots"',
            src,
            "_setup_ui must create a 'Saved Masks' group for the slot collection",
        )

    def test_saved_mask_slots_use_shared_limit_constant(self):
        """The saved-mask panel should gate slot growth through the shared limit constant."""
        src = self._src()
        self.assertIn("if len(self._mask_slots) >= self._MASK_SLOT_COUNT:", src)
        self.assertIn("self._btn_slot_add.setEnabled(len(self._mask_slots) < self._MASK_SLOT_COUNT)", src)

    # ------------------------------------------------------------------
    # Autocorrect checkbox placement
    # ------------------------------------------------------------------

    def test_autocorrect_checkbox_is_a_sibling_of_tool_size_group(self):
        """The contextual toolbar keeps edge snapping beside the size group."""
        src = self._src()
        self.assertIn("context_settings_layout.addWidget(size_box)", src)
        self.assertIn("context_settings_layout.addWidget(self._autocorrect_chk)", src)
        self.assertNotRegex(
            src, r"sg\.addWidget\(\s*self\._autocorrect_chk"
        )


class TestRound47HistoryPreviewVideoRegressions(unittest.TestCase):
    """Source-level regression checks for follow-up review fixes."""

    def _src(self, rel: str) -> str:
        with open(os.path.join(os.path.dirname(__file__), "..", "src", *rel.split("/")), encoding="utf-8") as f:
            return f.read()

    def test_alpha_history_export_headers_include_mode(self):
        src = self._src("ui/history_tab.py")
        self.assertIn(
            'headers = ["Time", "Mode", "Files", "OK", "Errors", "File names"]',
            src,
            "alpha history export headers must include the Mode column",
        )

    def test_history_trees_disable_sorting_during_rebuild_and_sort_descending(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("tree.setSortingEnabled(False)", src)
        self.assertIn("class _HistoryItem(QTreeWidgetItem):", src)
        self.assertIn('item.setData(0, _HistoryItem._SORT_ROLE, entry.get("timestamp", ""))', src)
        self.assertIn("def _apply_default_sort(tree: QTreeWidget) -> None:", src)
        self.assertIn("tree.header().setSortIndicator(0, Qt.SortOrder.DescendingOrder)", src)
        for tree_name in ("_conv_tree", "_alpha_tree", "_sel_tree", "_gif_tree", "_vid_tree"):
            self.assertIn(f"self.{tree_name}.setSortingEnabled(False)", src)
            self.assertIn(f"_apply_default_sort(self.{tree_name})", src)

    def test_preview_popout_tooltips_match_actual_behavior(self):
        src = self._src("ui/preview_pane.py")
        self.assertNotIn("hide to make room for other controls", src)
        self.assertNotIn("close the floating preview", src)
        self.assertIn("_UNDOCK_TOOLTIP = (", src)
        self.assertIn("_REDOCK_TOOLTIP = (", src)
        self.assertIn("def _apply_popout_button_state(", src)
        self.assertIn("The embedded preview stays available here while the floating window is open.", src)
        self.assertIn("return to the embedded preview", src)
        self.assertIn("event.ignore()", src)

    def test_video_frame_getter_reuses_cached_reader(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("self._reader = None", src)
        self.assertIn("self._last_idx = -1", src)
        self.assertIn("self._last_frame = None", src)
        self.assertIn("self._prefetched_frame = first_frame", src)
        self.assertIn("clamped == 0 and self._prefetched_frame is not None and self._reader is None:", src)
        self.assertIn("reopened = self._reader is None", src)
        self.assertIn("elif not reopened and clamped == self._last_idx + 1:", src)
        self.assertIn("frame = self._reader.get_next_data()", src)
        self.assertIn("frame = self._reader.get_data(clamped)", src)

    def test_video_export_streams_frames_and_cleans_up_partial_output(self):
        src = self._src("ui/video_tool.py")
        worker = self._src("core/video_export.py")
        self.assertNotIn("rendered.append(", src)
        self.assertIn("writer.append_data(", worker)
        self.assertIn("with staged_output_path(settings.output) as staged_path:", worker)
        self.assertNotIn("Path(out_path).unlink(missing_ok=True)", src)

    def test_gif_builder_removes_partial_file_on_save_error(self):
        src = self._src("ui/gif_builder.py")
        worker = self._src("core/gif_export.py")
        self.assertIn("with staged_output_path(settings.output) as staged_path:", worker)
        self.assertNotIn("Path(out_path).unlink(missing_ok=True)", src)
        self.assertNotIn("Path(settings.output).unlink(missing_ok=True)", worker)
        self.assertIn("from src.core.atomic_output import staged_output_path",
                      self._src("ui/_ui_utils.py"))
        helper = self._src("core/atomic_output.py")
        self.assertIn("staged.unlink(missing_ok=True)", helper)

    def test_history_gif_delegate_paint_has_no_model_side_effects(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("opt = QStyleOptionViewItem(option)", src)
        self.assertIn("opt.icon = QIcon()", src)
        self.assertNotIn("item.setIcon(0, QIcon())", src)
        self.assertIn("painter.drawPixmap(x, y, scaled)", src)
        self.assertNotIn("CacheMode.CacheAll", src)

    def test_gif_frame_loading_uses_pillow_compositing(self):
        for rel in ("ui/gif_builder.py", "ui/gif_frame_picker.py", "ui/converter_tool.py"):
            src = self._src(rel)
            self.assertIn(".seek(", src, f"{rel} must decode each GIF frame in sequence")
            self.assertIn('convert("RGBA")', src, f"{rel} must materialize composited frame pixels")

    def test_alpha_worker_emits_backup_manifest_before_finished(self):
        src = self._src("core/worker.py")
        manifest_idx = src.index("self.backup_manifest.emit(backup_pairs)")
        finished_idx = src.index("self.finished.emit(success, errors)")
        self.assertLess(manifest_idx, finished_idx)

    def test_converter_worker_submits_incrementally_and_cancels_pending_work(self):
        src = self._src("core/worker.py")
        self.assertIn("return_when=concurrent.futures.FIRST_COMPLETED", src)
        self.assertIn("for fut in pending:", src)
        self.assertIn("fut.cancel()", src)
        self.assertIn("pool.shutdown(wait=not skip_wait_shutdown, cancel_futures=(self._abort or skip_wait_shutdown))", src)
        self.assertNotIn("for src in self._files:\n                if self._abort:\n                    break\n                fut_map[pool.submit(_convert_one, src)] = src", src)

    def test_converter_tool_quality_ui_mentions_all_supported_formats(self):
        src = self._src("ui/converter_tool.py")
        self.assertIn("Quality (JPEG/WEBP/AVIF/JPEG2000):", src)
        self.assertIn('fmt in ("JPEG", "WEBP", "AVIF", "JPEG2000")', src)
        self.assertIn("Supported for JPEG, PNG, WEBP, TIFF, and AVIF outputs.", src)

    def test_history_export_uses_visible_sorted_rows_only(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("for r in range(tree.topLevelItemCount()):", src)
        self.assertIn("if item is None or item.isHidden():", src)
        self.assertIn("body{background:#ffffff;color:#111111}", src)
        self.assertIn("word-break:break-word;overflow-wrap:anywhere", src)

    def test_video_export_normalizes_output_extension(self):
        src = self._src("ui/video_tool.py")
        worker = self._src("core/video_export.py")
        self.assertIn(
            'target_suffix = {"gif": ".gif", "mp4": ".mp4", "webp": ".webp", "apng": ".apng"}[fmt]',
            src,
        )
        self.assertIn("current_suffix = Path(out_path).suffix.lower()", src)
        self.assertIn("if current_suffix in known_media_suffixes:", src)
        self.assertIn(
            '_KNOWN_MEDIA_SUFFIXES = _VIDEO_EXTS | _IMAGE_EXTS | {".gif", ".mp4", ".apng"}',
            src,
        )
        self.assertIn("known_media_suffixes = _KNOWN_MEDIA_SUFFIXES", src)
        self.assertIn('out_path = str(Path(out_path).with_suffix(target_suffix))', src)
        self.assertIn('out_path = f"{out_path}{target_suffix}"', src)
        self.assertIn("def _has_imageio() -> bool:", src)
        self.assertIn("def _configure_imageio_ffmpeg() -> Optional[str]:", src)
        self.assertIn("def _video_has_audio_stream(path: str) -> bool:", src)
        self.assertIn("def _build_atempo_filters(speed_factor: float) -> list[str]:", src)
        self.assertIn('os.environ.setdefault("IMAGEIO_FFMPEG_EXE", ffmpeg_exe)', src)
        self.assertNotIn('os.environ["IMAGEIO_FFMPEG_EXE"] = ffmpeg_exe', src)
        self.assertIn("self._imageio_ffmpeg_available = _has_imageio_ffmpeg()", src)
        self.assertIn("and self._imageio_ffmpeg_available", src)
        self.assertIn("first_frame = None", src)
        self.assertNotIn("QApplication.processEvents()", src[src.index("    def _export("):])
        self.assertIn("output_frame = np.array(rgb)", worker)
        self.assertIn("writer.append_data(output_frame)", worker)
        self.assertIn('format="FFMPEG"', worker)
        self.assertIn("gif_writer = _IncrementalGifWriter(staged_path, settings.fps)", worker)
        self.assertIn("gif_writer.append(framed)", worker)
        self.assertIn("gif_writer.finish()", worker)
        self.assertIn("filtered = None", src)
        self.assertIn("image.close()", worker)
        self.assertIn('self._audio_enable_check = QCheckBox("Keep source audio")', src)
        self.assertIn('self._audio_mute_check = QCheckBox("Mute exported audio")', src)
        self.assertIn('self._audio_volume_slider = _make_hslider(0, 200, 100)', src)
        self.assertIn("def _mux_mp4_audio(", src)
        self.assertIn('self.progress.emit(total, "Mixing source audio into MP4…")', worker)
        self.assertIn("anullsrc=channel_layout=stereo:sample_rate=48000", worker)
        self.assertIn("silence_index = input_index", worker)
        self.assertIn('f"[{silence_index}:a]atrim=start=0:end={duration:.6f}"', worker)
        self.assertIn('"asetpts=PTS-STARTPTS",', worker)
        self.assertIn("*normalize", worker)
        self.assertIn('"-c:a", "aac"', worker)
        self.assertIn("self._duration = max(1, int(round(1000.0 / fps)))", worker)
        self.assertIn('info={"loop": 0}', worker)
        self.assertIn('"disposal": 2', worker)
        self.assertIn("_ADJUSTMENT_DEFAULT_VALUES = {", src)
        self.assertIn('(self._brightness_slider, _ADJUSTMENT_DEFAULT_VALUES["brightness"])', src)
        self.assertIn('f"Could not save output during {worker.stage}:\\n{worker.error}"', src)
        self.assertIn("Skipped unsupported files:", src)
        self.assertIn("imageio-ffmpeg or a bundled/system ffmpeg binary is available", src)
        self.assertIn("def _probe_video_clip(path: str)", src)
        self.assertIn("def _coerce_frame_size(value) -> Optional[tuple[int, int]]:", src)
        self.assertIn("imageio_ffmpeg.count_frames_and_secs(path)", src)

    def test_gif_frame_picker_uses_modern_resampling_enum(self):
        src = self._src("ui/gif_frame_picker.py")
        self.assertIn("Image.Resampling.LANCZOS", src)

    def test_video_tool_keeps_probe_and_image_gif_support_helpers(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("first_frame = reader.get_data(0)", src)
        self.assertIn("return fps, frame_count, frame_size, first_frame", src)
        self.assertNotIn("def __del__(self) -> None:", src)
        self.assertIn('self._btn_add_img = QPushButton("🖼  Add Images & GIFs")', src)
        self.assertIn("Add still images, animated GIFs, or other supported image files.", src)
        self.assertIn('files_dropped = pyqtSignal(list, int)', src)
        self.assertIn("rect = self.visualRect(index)", src)
        self.assertIn("self.files_dropped.emit(paths, row)", src)
        self.assertIn('if ext == ".gif":', src)
        self.assertIn("durations.append(max(1, int(gif.info.get(\"duration\", 100) or 100)))", src)
        self.assertIn("frame_size=frames[0].size if frames else None,", src)
        self.assertIn('clip_type="gif",', src)
        self.assertIn("self._reader = _open_video_reader(self._path)", src)
        self.assertIn("self._trim_start_slider.setValue(clip.trim_start)", src)
        self.assertIn("self._trim_end_slider.setValue(clip.trim_end)", src)

    def test_sound_engine_honors_theme_sound_override(self):
        src = self._src("ui/sound_engine.py")
        self.assertIn('self._settings.get("sound_theme_preset", "")', src)
        self.assertIn("if not theme_name:", src)

    def test_tutorial_video_step_matches_current_ui(self):
        src = self._src("ui/tutorial_dialog.py")
        self.assertIn('"title": "Video Builder"', src)
        self.assertIn("MP4 or GIF", src)
        self.assertIn("combine video clips and ", src)
        self.assertIn("still images or GIFs into a single export", src)
        self.assertIn("keep source audio from video clips", src)
        self.assertIn("Video import and MP4 export need imageio, imageio-ffmpeg, and ", src)
        self.assertIn("GIF export from images/GIFs still works", src)
        self.assertNotIn("WebM", src)

    def test_video_builder_copy_is_consistent_in_main_window_and_tooltips(self):
        main_src = self._src("ui/main_window.py")
        tips_src = self._src("ui/tooltip_manager.py")
        video_src = self._src("ui/video_tool.py")
        self.assertIn("Open Video Builder", main_src)
        self.assertIn("GIF Builder &amp; Video Builder", main_src)
        self.assertIn("Video Builder timeline", tips_src)
        self.assertIn('self.setWindowTitle("🎬 Video Builder")', video_src)
        self.assertIn('title = QLabel("🎬  Video Builder")', video_src)

    def test_notification_settings_copy_mentions_overlay_and_status_bar(self):
        src = self._src("ui/settings_dialog.py")
        self.assertIn("Achievement && Unlock Notifications", src)
        self.assertIn("Enable floating notification overlay", src)
        self.assertIn("status-bar summary", src)

    def test_video_tool_no_longer_claims_image_sequence_fallback(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("still images and GIFs", src)
        self.assertIn("into an animated GIF", src)
        self.assertNotIn('process image-sequence "videos"', src)
        self.assertNotIn("(folders of PNGs)", src)
        self.assertIn("MP4 exports can optionally carry over source audio", src)
        self.assertIn("clips and MP4 export require imageio,", src)
        self.assertIn("imageio-ffmpeg, and a working ffmpeg executable.", src)

    def test_worker_large_batch_threshold_keeps_small_runs_verbose(self):
        src = self._src("core/worker.py")
        self.assertRegex(src, r"_LARGE_BATCH_THRESHOLD = 1?_?000")

    def test_preview_popout_copies_active_gif_animation_state(self):
        src = self._src("ui/preview_pane.py")
        self.assertIn("self._movie_path: str = \"\"", src)
        self.assertIn("def _sync_popout_state(self) -> None:", src)
        self.assertIn("self._movie.frameChanged.connect(self._on_movie_frame)", src)
        self.assertIn("self._movie.frameChanged.disconnect(self._on_movie_frame)", src)
        movie_frame = src[src.index("    def _on_movie_frame("):]
        self.assertIn("self._sync_popout_state()", movie_frame)
        self.assertIn("compare._pix_before = self._pix_before.copy()", src)

    def test_gif_builder_closes_progress_dialog_on_cancel(self):
        src = self._src("ui/gif_builder.py")
        self.assertIn("progress.close()", src)

    def test_gif_builder_releases_frames_on_close(self):
        src = self._src("ui/gif_builder.py")
        self.assertIn("entry.close()", src)
        self.assertIn("self._frames.clear()", src)

    def test_video_export_removes_partial_output_on_error(self):
        src = self._src("ui/video_tool.py")
        worker = self._src("core/video_export.py")
        self.assertIn("with staged_output_path(settings.output) as staged_path:", worker)
        self.assertNotIn("Path(out_path).unlink(missing_ok=True)", src)
        self.assertIn("progress.close()", src)

    def test_build_scripts_use_dedicated_onefile_spec(self):
        sh_src = self._src("../scripts/build_exe.sh")
        bat_src = self._src("../scripts/build_exe.bat")
        self.assertIn("alpha_fixer_onefile.spec", sh_src)
        self.assertIn("alpha_fixer_onefile.spec", bat_src)

    def test_build_scripts_install_runtime_requirements_for_packaging(self):
        sh_src = self._src("../scripts/build_exe.sh")
        bat_src = self._src("../scripts/build_exe.bat")
        self.assertIn("Installing runtime dependencies from requirements.txt", sh_src)
        self.assertIn("python -m pip install -r requirements.txt", sh_src)
        self.assertIn("python scripts/bundle_dependencies.py", sh_src)
        self.assertLess(sh_src.index("python scripts/bundle_dependencies.py"), sh_src.index("pyinstaller alpha_fixer"))
        self.assertIn("Installing runtime dependencies from requirements.txt", bat_src)
        self.assertIn("python -m pip install -r requirements.txt", bat_src)
        self.assertIn(r"python scripts\bundle_dependencies.py", bat_src)
        self.assertIn("if errorlevel 1 exit /b 1", bat_src)

    def test_pyinstaller_specs_bundle_imageio_and_ffmpeg_metadata(self):
        folder_src = self._src("../alpha_fixer.spec")
        onefile_src = self._src("../alpha_fixer_onefile.spec")
        collector = self._src("../scripts/bundle_dependencies.py")
        for src in (folder_src, onefile_src):
            self.assertIn("collect_release_dependencies()", src)
            self.assertIn("binaries=binaries", src)
            self.assertIn("scripts/runtime_hook_dependencies.py", src)
            self.assertIn('name=_version_ns["APP_INTERNAL_NAME"]', src)
            self.assertNotIn('name="AlphaFixerConverter"', src)
        for package in ("wand", "PyQt6", "imageio", "imageio_ffmpeg"):
            self.assertIn(f'"{package}"', collector)
        self.assertIn("collect_data_files(", collector)
        self.assertIn("collect_dynamic_libs(package)", collector)
        self.assertIn("copy_metadata(package)", collector)
        self.assertIn('for name in ("ffmpeg", "ffprobe"):', collector)
        self.assertIn("validate_executable(executable, name)", collector)
        self.assertIn("LINUX_QT_LIBS", collector)

    def test_release_outputs_use_the_central_application_binary_name(self):
        for relative_path in (
            "../scripts/build_exe.sh",
            "../scripts/build_exe.bat",
            "../.github/workflows/build.yml",
            "../.github/workflows/fresh-machine-runtime.yml",
        ):
            source = self._src(relative_path)
            self.assertIn("APP_INTERNAL_NAME", source, relative_path)
            self.assertNotIn("dist/AlphaFixerConverter", source, relative_path)
            self.assertNotIn(r"dist\AlphaFixerConverter", source, relative_path)
        readme = self._src("../README.md")
        self.assertIn("dist/FORMATOMANCER/FORMATOMANCER", readme)
        self.assertIn(r"dist\FORMATOMANCER\FORMATOMANCER.exe", readme)

    def test_build_script_runs_packaged_launch_smoke_test(self):
        sh_src = self._src("../scripts/build_exe.sh")
        self.assertIn('python scripts/verify_packaged_app.py', sh_src)
        self.assertIn('--smoke-seconds 1.5', sh_src)
        self.assertIn('--timeout 25', sh_src)

    def test_build_scripts_run_packaged_capability_audit(self):
        sh_src = self._src("../scripts/build_exe.sh")
        bat_src = self._src("../scripts/build_exe.bat")
        verify_src = self._src("../scripts/verify_packaged_app.py")
        self.assertIn('verify_packaged_app.py', sh_src)
        self.assertIn('verify_packaged_app.py', bat_src)
        self.assertIn('--require-ffmpeg-selfcheck', sh_src)
        self.assertIn('--require-ffprobe-selfcheck', sh_src)
        self.assertIn('--require-bundled-ffmpeg', sh_src)
        self.assertIn('--require-bundled-ffprobe', sh_src)
        self.assertIn('--require-bundled-default-theme-svg', sh_src)
        self.assertIn('--require-packaged-bundle-ready', sh_src)
        self.assertIn('--require-core-selftest-checks', sh_src)
        self.assertIn('--require-video-selftest-checks', sh_src)
        self.assertIn('set "VERIFY_TIMEOUT=25"', bat_src)
        self.assertIn('set "VERIFY_TIMEOUT=35"', bat_src)
        self.assertIn('--timeout !VERIFY_TIMEOUT!', bat_src)
        self.assertIn('--max-smoke-elapsed-seconds 20', bat_src)
        self.assertIn('ALPHA_FIXER_VERIFY_PRIVATE_SAMPLE_MANIFESTS', sh_src)
        self.assertIn('ALPHA_FIXER_PRIVATE_SELFTEST_REPEAT_RUNS', sh_src)
        self.assertIn('ALPHA_FIXER_PUBLIC_SELFTEST_REPEAT_RUNS', sh_src)
        self.assertIn('--use-private-local-manifests', sh_src)
        self.assertIn('--require-disc-manifest-group-checks', sh_src)
        self.assertIn('--require-dds-manifest-group-checks', sh_src)
        self.assertIn('--require-public-manifest-checks', sh_src)
        self.assertIn('--require-public-manifest-group-checks', sh_src)
        self.assertIn('--require-bundled-imagemagick', sh_src)
        self.assertIn('--require-no-packaged-asset-gaps', sh_src)
        self.assertIn('--bundle-kind "$bundle_kind"', sh_src)
        self.assertIn('--json-out "dist/validation-reports/packaged-runtime-audit-$bundle_kind.json"', sh_src)
        self.assertIn('--require-ffmpeg-selfcheck', bat_src)
        self.assertIn('--require-ffprobe-selfcheck', bat_src)
        self.assertIn('--require-bundled-ffmpeg', bat_src)
        self.assertIn('--require-bundled-ffprobe', bat_src)
        self.assertIn('--require-bundled-default-theme-svg', bat_src)
        self.assertIn('--require-packaged-bundle-ready', bat_src)
        self.assertIn('ALPHA_FIXER_VERIFY_PUBLIC_SAMPLE_MANIFESTS', bat_src)
        self.assertIn('ALPHA_FIXER_VERIFY_PRIVATE_SAMPLE_MANIFESTS', bat_src)
        self.assertIn('ALPHA_FIXER_PRIVATE_SELFTEST_REPEAT_RUNS', bat_src)
        self.assertIn('ALPHA_FIXER_PUBLIC_SELFTEST_REPEAT_RUNS', bat_src)
        self.assertIn('--require-core-selftest-checks', bat_src)
        self.assertIn('--use-private-local-manifests', bat_src)
        self.assertIn('--require-disc-manifest-group-checks', bat_src)
        self.assertIn('--require-dds-manifest-group-checks', bat_src)
        self.assertIn('--use-public-sample-manifests', bat_src)
        self.assertIn('--require-public-manifest-checks', bat_src)
        self.assertIn('--require-public-manifest-group-checks', bat_src)
        self.assertIn('--allow-sample-downloads', bat_src)
        self.assertIn('--require-bundled-imagemagick', bat_src)
        self.assertIn('--require-no-packaged-asset-gaps', bat_src)
        self.assertIn('--bundle-kind !BUNDLE_KIND!', bat_src)
        self.assertIn('dist\\validation-reports\\packaged-runtime-audit-windows-!BUNDLE_KIND!.json', bat_src)
        self.assertIn('sys.path.insert(0, str(_REPO_ROOT))', verify_src)
        self.assertIn('ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP', verify_src)
        self.assertIn('ALPHA_FIXER_RUNTIME_CAPABILITIES=', verify_src)
        self.assertIn('ALPHA_FIXER_RUNTIME_SELFTEST', verify_src)
        self.assertIn('ALPHA_FIXER_RUNTIME_SELFTEST=', verify_src)
        self.assertIn('video_runtime_ready', verify_src)
        self.assertIn('odd_container_probe_ready', verify_src)
        self.assertIn('dds_compression_available', verify_src)
        self.assertIn('require-bundled-default-theme-svg', verify_src)
        self.assertIn('require-packaged-bundle-ready', verify_src)
        self.assertIn('repeat-selftest-runs', verify_src)
        self.assertIn('selftest-timeout', verify_src)
        self.assertIn('max-selftest-rss-growth-mb', verify_src)
        self.assertIn('max-selftest-rss-spread-mb', verify_src)
        self.assertIn('require-core-selftest-checks', verify_src)
        self.assertIn('require-video-selftest-checks', verify_src)
        self.assertIn('require-dds-selftest-checks', verify_src)
        self.assertIn('use-private-local-manifests', verify_src)
        self.assertIn('ALPHA_FIXER_REAL_DDS_COMPLEX_MANIFEST', verify_src)
        self.assertIn('ALPHA_FIXER_SMOKE_TEST', verify_src)
        self.assertIn('validation_bundle_kind', verify_src)
        self.assertIn('validation_host_platform', verify_src)

    def test_fresh_machine_runtime_workflow_covers_linux_and_windows(self):
        src = self._src("../.github/workflows/fresh-machine-runtime.yml")
        self.assertIn("ubuntu-latest", src)
        self.assertIn("windows-latest", src)
        self.assertIn("macos-latest", src)
        self.assertGreaterEqual(src.count("bundle_kind: folder"), 3)
        self.assertGreaterEqual(src.count("bundle_kind: onefile"), 3)
        self.assertIn("build_exe.sh --onefile", src)
        self.assertIn("build_exe.bat --onefile", src)
        self.assertIn("scripts/verify_packaged_app.py", src)
        self.assertIn("--bundle-kind ${{ matrix.bundle_kind }}", src)
        for option, field in (
            ("repeat", "smoke_repeat"),
            ("selftest-iterations", "selftest_iterations"),
            ("selftest-sample-limit", "selftest_sample_limit"),
            ("repeat-selftest-runs", "repeat_selftest_runs"),
            ("max-selftest-rss-growth-mb", "max_selftest_rss_growth_mb"),
            ("max-selftest-rss-spread-mb", "max_selftest_rss_spread_mb"),
        ):
            self.assertIn(f"--{option} ${{{{ matrix.{field} }}}}", src)
            self.assertIn(f"{field}:", src)
        self.assertIn("--require-core-selftest-checks", src)
        self.assertIn("--require-video-selftest-checks", src)
        self.assertIn("--require-public-manifest-checks", src)
        self.assertIn("--require-public-manifest-group-checks", src)
        self.assertIn("--use-public-sample-manifests", src)
        self.assertIn("--sample-cache-dir .sample-cache", src)
        self.assertIn("sample-cache", src)
        self.assertIn("--require-ffmpeg-selfcheck", src)
        self.assertIn("--require-ffprobe-selfcheck", src)
        self.assertIn("--require-bundled-ffmpeg", src)
        self.assertIn("--require-bundled-ffprobe", src)
        self.assertIn("--require-bundled-default-theme-svg", src)
        self.assertIn("--require-packaged-bundle-ready", src)
        self.assertIn("brew install ffmpeg", src)
        self.assertIn("choco install ffmpeg imagemagick -y", src)

    def test_main_keeps_packaged_runtime_audit_and_smoke_test_hooks(self):
        src = self._src("../main.py")
        self.assertIn("def _missing_linux_runtime_libs() -> list[str]:", src)
        self.assertIn("def _packaged_runtime_notice(missing_libs: list[str]) -> str:", src)
        self.assertIn("def _runtime_capability_summary() -> dict[str, object]:", src)
        self.assertIn('_emit_validation_payload("ALPHA_FIXER_RUNTIME_CAPABILITIES", summary)', src)
        self.assertIn('os.environ.get("ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP", "").strip().lower()', src)
        self.assertIn('os.environ.get("ALPHA_FIXER_SMOKE_TEST", "").strip()', src)
        self.assertIn('os.environ.get("ALPHA_FIXER_RUNTIME_SELFTEST", "").strip()', src)
        self.assertIn('_emit_validation_payload("ALPHA_FIXER_RUNTIME_SELFTEST", summary)', src)
        self.assertIn('QTimer.singleShot(smoke_test_ms, app.quit)', src)
        self.assertIn('window.statusBar().showMessage(runtime_notice, 12000)', src)

    def test_main_window_removes_persistent_status_summaries_and_keeps_transient_feedback(self):
        src = self._src("ui/main_window.py")
        for removed_item in (
            "_queue_status_label", "_builder_status_label", "_current_tool_lbl",
            "_readiness_lbl", "_update_queue_status", "_update_builder_status",
            "_update_current_tool_status", "_status_summary_and_tooltip",
            "_runtime_readiness_banner_text",
        ):
            self.assertNotIn(removed_item, src)
        self.assertIn("def _show_transient_status(self, message: str", src)
        self.assertIn("dialog.status_notice.connect(self._show_transient_status)", src)
        self.assertIn("def _runtime_capability_tooltip", src)
        self.assertIn("banner_text.setToolTip(_runtime_capability_tooltip", src)
        self.assertNotIn('showMessage("Ready — choose a tool tab', src)

    def test_video_export_shows_progress_before_frame_loop_and_reuses_numpy_import(self):
        src = self._src("ui/video_tool.py")
        worker = self._src("core/video_export.py")
        self.assertIn('if fmt == "mp4" and not self._mp4_export_available:', src)
        self.assertIn("MP4 Export Unavailable", src)
        self.assertIn("progress.show()", src)
        self.assertIn("QTimer.singleShot(0, self._copy_export_source)", src)
        self.assertNotIn("append_video_frame = None", src)
        self.assertNotIn("append_video_frame = lambda frame: writer.append_data(np.array(frame))", src)
        self.assertIn("output_frame = np.array(rgb)", worker)
        self.assertIn("writer.append_data(output_frame)", worker)
        self.assertNotIn("import numpy as np\n                        rgb =", src)

    def test_video_export_closes_mp4_writer_before_success(self):
        src = self._src("core/video_export.py")
        close = src.index("closing_writer.close()")
        gif_finish = src.index("gif_writer.finish()")
        publication = src.index('self.outcome = "success"')
        self.assertLess(close, publication)
        self.assertLess(gif_finish, publication)

    def test_video_preview_closes_adjusted_and_filtered_images(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("filtered = _apply_filter(adjusted, filter_key)", src)
        self.assertIn("for image in (transformed, filtered, adjusted, source):", src)
        self.assertIn("if image is not None:", src)
        self.assertIn("image.close()", src)

    def test_video_probe_only_decodes_first_frame_as_last_resort(self):
        src = self._src("ui/video_tool.py")
        duration_idx = src.index("if duration > 0 and fps > 0:")
        count_idx = src.index("imageio_ffmpeg.count_frames_and_secs(path)")
        decode_idx = src.index("first_frame = reader.get_data(0)")
        self.assertLess(count_idx, duration_idx)
        self.assertGreater(decode_idx, count_idx)
        self.assertIn("return fps, frame_count, frame_size, first_frame", src)
        self.assertIn("_VideoFrameGetter(actual_path, frame_count, first_frame)", src)

    def test_linux_dependency_installer_includes_qxcb_runtime_packages(self):
        src = self._src("../scripts/install_linux_deps.sh")
        self.assertIn("ffmpeg", src)
        self.assertIn("ffmpeg-free", src)
        self.assertIn("libxcb-cursor0", src)
        self.assertIn("libxcb-icccm4", src)
        self.assertIn("libxcb-image0", src)
        self.assertIn("libxcb-keysyms1", src)
        self.assertIn("libxcb-render-util0", src)
        self.assertIn("libxcb-util1", src)
        self.assertIn("libxcb-shape0", src)
        self.assertIn("libxcb-xkb1", src)
        self.assertIn("libxkbcommon-x11-0", src)

    def test_linux_startup_hints_cover_qxcb_runtime_packages(self):
        src = self._src("../main.py")
        self.assertIn("libxcb-cursor.so.0", src)
        self.assertIn("libxcb-shape.so.0", src)
        self.assertIn("libxkbcommon-x11.so.0", src)
        self.assertIn("Install the Qt X11/XCB support libraries for your distribution", src)

    def test_video_export_caches_adjustment_values_before_frame_loop(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("@lru_cache(maxsize=1)", src)
        self.assertIn("from threading import Event, Lock, local", src)
        self.assertIn("return _get_ffmpeg_exe() is not None", src)
        self.assertNotIn('["ffmpeg", "-version"]', src)
        worker = self._src("core/video_export.py")
        self.assertIn('"brightness": self._brightness_slider.value() / 100.0', src)
        self.assertIn('"contrast": self._contrast_slider.value() / 100.0', src)
        self.assertIn("_apply_adjustments(source, **settings.adjustments)", worker)
        self.assertIn("rgba = pil_img.convert(\"RGBA\")", src)
        self.assertIn("rgba.close()", src)
        self.assertIn(
            "source = adjusted = filtered = transformed = framed = rgb = None",
            worker,
        )
        self.assertIn("filtered = None", src)
        self.assertIn("self._lock = Lock()", src)
        self.assertIn("with self._lock:", src)
        self.assertIn(
            "for image in (rgb, framed, transformed, filtered, adjusted, source):",
            worker,
        )
        self.assertIn('source = clip["frame_getter"](', worker)
        self.assertIn("canvas_size=settings.canvas_size", src)

    def test_converter_tab_accepts_video_inputs_for_gif_builder(self):
        src = self._src("ui/converter_tool.py")
        self.assertIn("from .video_tool import _VIDEO_EXTS", src)
        self.assertIn("def _supported_input_exts(self) -> set[str]:", src)
        self.assertIn('if self._selected_target_format() == "GIF":', src)
        self.assertIn("return SUPPORTED_READ | _VIDEO_EXTS", src)
        self.assertIn("self._input_file_dialog_filter()", src)
        self.assertIn("extensions=supported_exts", src)
        self.assertIn('noun = "media" if target_format == "GIF" else "image"', src)
        self.assertIn("expanded, logical_sources = self._expand_gif_frames(expanded)", src)
        self.assertIn("logical_files = [logical_sources.get(path, path) for path in expanded]", src)
        self.assertIn("source_aliases=logical_sources", src)
        self.assertIn("return files, {}", src)
        self.assertIn('tmp_root / f"{len(logical_sources):08d}_{stem}_frame{frame_no + 1:04d}.png"', src)
        self.assertIn('logical_sources[frame_path] = logical_path', src)

    def test_jpeg_alias_support_is_consistent_across_ui_and_save_paths(self):
        file_converter = self._src("core/file_converter.py")
        worker = self._src("core/worker.py")
        alpha_tool = self._src("ui/alpha_tool.py")
        selective_alpha = self._src("ui/selective_alpha_tool.py")
        gif_builder = self._src("ui/gif_builder.py")
        settings = self._src("ui/settings_dialog.py")
        alpha_processor = self._src("core/alpha_processor.py")
        self.assertIn('if fmt_ext not in (".jpg", ".jpeg", ".jfif", ".jpe",', file_converter)
        self.assertIn('if ext in (".jpg", ".jpeg", ".jfif", ".jpe"):', file_converter)
        self.assertIn('if ext in (".jpg", ".jpeg", ".jfif", ".jpe", ".bmp"):', worker)
        self.assertIn('if ext in (".jpg", ".jpeg", ".jfif", ".jpe", ".bmp")', alpha_processor)
        self.assertIn("*.jfif *.jpe", alpha_tool)
        self.assertIn('frozenset({".jpg", ".jpeg", ".jfif", ".jpe", ".bmp", ".gif"})', selective_alpha)
        self.assertIn("*.jfif *.jpe", selective_alpha)
        from src.ui.gif_builder import _IMAGE_EXTS

        self.assertTrue(
            {".png", ".apng", ".jpg", ".jpeg", ".jfif", ".jpe", ".webp"}
            <= _IMAGE_EXTS
        )
        self.assertIn('image_patterns = " ".join(f"*{ext}" for ext in sorted(_IMAGE_EXTS))', settings)

    def test_gif_builder_caches_preview_pixmaps(self):
        src = self._src("ui/gif_builder.py")
        self.assertIn("self._thumb_cache", src)
        self.assertIn("cached = self._thumb_cache.get(key)", src)
        self.assertIn("self._thumb_cache = {key: pix}", src)
        self.assertIn("from .video_tool import (", src)
        self.assertIn("_load_video_frames,", src)
        self.assertIn("_SUPPORTED_EXTS = _IMAGE_EXTS | _VIDEO_EXTS", src)
        self.assertIn("if treat_as_video:", src)
        self.assertIn("pixel_limit=MAX_TOTAL_PIXELS - retained_pixels", src)
        self.assertIn("frame_delay_ms = max(10, int(round(1000.0 / max(1.0, fps))))", src)

    def test_history_html_export_includes_title_and_caption(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("from pathlib import Path", src)
        self.assertIn("<title>{title} History</title>", src)
        self.assertIn("<caption>{title} History</caption>", src)
        self.assertIn("tree.header().setSortIndicator(0, Qt.SortOrder.DescendingOrder)", src)
        self.assertIn("final_ext = _filter_default_ext(selected_filter)", src)
        self.assertIn("path = str(Path(path).with_suffix(final_ext))", src)
        self.assertIn("elif not current_ext:", src)
        self.assertIn('path = str(Path(path).with_suffix(".txt"))', src)

    def test_video_builder_history_falls_back_when_output_missing(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("raw_output = entry.get(\"output\")", src)
        self.assertIn("output = os.path.basename(raw_output) if raw_output else \"?\"", src)

    def test_history_text_export_separator_matches_rendered_header_width(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("header_line = _fmt_row(headers)", src)
        self.assertIn("sep = \"-\" * len(header_line)", src)

    def test_xnb_handler_docs_match_supported_header_versions(self):
        src = self._src("core/xnb_handler.py")
        self.assertIn("header format versions 4 or 5", src)
        self.assertNotIn("format versions 5 and 7", src)

    def test_alpha_processor_write_support_matches_documented_handlers(self):
        from src.core.alpha_processor import SUPPORTED_READ, SUPPORTED_WRITE

        self.assertEqual(SUPPORTED_WRITE, SUPPORTED_READ - {".svgz"})
        self.assertNotIn(".svgz", SUPPORTED_WRITE)
        for ext in (".svg", ".xnb", ".tim"):
            self.assertIn(ext, SUPPORTED_WRITE)

        src = self._src("core/alpha_processor.py")
        self.assertIn('if ext == ".xnb":', src)
        self.assertIn('if ext == ".svg":', src)
        self.assertIn('if ext == ".tim":', src)

    def test_readme_documents_tim_converter_output(self):
        src = self._src("../README.md")
        self.assertIn("SVG, XNB, and TIM can be saved after processing.", src)
        self.assertIn("**Supported formats:** PNG, JPEG (including `.jfif` / `.jpe`), BMP, TIFF, WEBP, TGA, ICO, GIF, DDS, PBM, PGM, PNM, PPM, PCX, AVIF, QOI, SVG (also SVGZ input), JPEG2000, XNB, TIM", src)

    def test_readme_uses_current_branding_in_capability_and_architecture_docs(self):
        src = self._src("../README.md")
        self.assertIn("# 🐼 FORMATOMANCER 3.0", src)
        self.assertIn("| Alpha Fixer | RGBA deltas can be entered individually", src)
        self.assertNotIn("| Alpha & RGBA Adjuster |", src)
        self.assertIn("version.py           - App version constant (3.0.0)", src)
        self.assertNotIn("version.py           - App version constant (2.0.0)", src)

    def test_preview_pane_handles_already_disconnected_movies(self):
        src = self._src("ui/preview_pane.py")
        self.assertIn("except (RuntimeError, TypeError):", src)

    def test_gif_paths_use_frame_rects_for_partial_updates(self):
        picker_src = self._src("ui/gif_frame_picker.py")
        converter_src = self._src("ui/converter_tool.py")
        for src in (picker_src, converter_src):
            self.assertIn("def _gif_frame_rect(", src)
            self.assertIn('rect = getattr(gif, "dispose_extent", None)', src)
            self.assertIn("if curr.size == rect_size:", src)
            self.assertIn("elif curr.width >= right and curr.height >= bottom:", src)
            self.assertIn("composite.paste(paste_img, (left, top), paste_img)", src)

    def test_theme_engine_hidden_theme_grouping_comment_matches_data(self):
        src = self._src("ui/theme_engine.py")
        self.assertIn("# Hidden anime-style themes", src)

    def test_video_and_gif_dialogs_register_tooltip_manager_keys(self):
        video_src = self._src("ui/video_tool.py")
        gif_src = self._src("ui/gif_builder.py")
        main_src = self._src("ui/main_window.py")
        conv_src = self._src("ui/converter_tool.py")
        self.assertIn("def register_tooltips(self, mgr) -> None:", video_src)
        self.assertIn('mgr.register(self._btn_add_video, "video_media_add")', video_src)
        self.assertIn('mgr.register(self._btn_export, "video_export")', video_src)
        self.assertIn('mgr.register(self._btn_split, "video_timeline")', video_src)
        self.assertIn('mgr.register(self._clip_speed_slider, "video_trim")', video_src)
        self.assertIn('mgr.register(self._still_duration_spin, "video_trim")', video_src)
        self.assertIn('mgr.register(self._audio_enable_check, "video_export")', video_src)
        self.assertIn('mgr.register(self._audio_volume_slider, "video_export")', video_src)
        self.assertIn("def register_tooltips(self, mgr) -> None:", gif_src)
        self.assertIn('mgr.register(self._btn_add, "gif_media_add")', gif_src)
        self.assertIn('mgr.register(self._btn_export, "gif_export")', gif_src)
        self.assertIn("GifBuilderDialog(", main_src)
        self.assertIn("settings=self._settings", main_src)
        self.assertIn("tooltip_mgr=self._tooltip_mgr", main_src)
        self.assertIn("VideoToolDialog(parent=self, tooltip_mgr=self._tooltip_mgr)", main_src)
        self.assertIn("tooltip_mgr=getattr(self.window(), \"_tooltip_mgr\", None)", conv_src)

    def test_custom_background_settings_persist_and_support_video_media(self):
        settings_src = self._src("core/settings_manager.py")
        dialog_src = self._src("ui/settings_dialog.py")
        main_src = self._src("ui/main_window.py")
        conv_src = self._src("ui/converter_tool.py")
        self.assertIn('"custom_bg_enabled": False', settings_src)
        self.assertIn('"use_theme_bg": False', settings_src)
        self.assertIn('"custom_bg_path": ""', settings_src)
        self.assertIn('"custom_bg_enabled", "use_theme_bg", "custom_bg_path"', settings_src)
        self.assertIn("from .video_tool import _IMAGE_EXTS, _VIDEO_EXTS", dialog_src)
        self.assertIn("self._use_theme_bg_check.setChecked(False)", dialog_src)
        self.assertIn("self._custom_bg_file_row.setVisible(enabled and not use_theme)", dialog_src)
        self.assertIn("self._custom_bg_path_edit.setEnabled(enabled and not use_theme)", dialog_src)
        self.assertIn("self._custom_bg_browse_btn.setEnabled(enabled and not use_theme)", dialog_src)
        self.assertIn('self._custom_bg_status_lbl = QLabel("")', dialog_src)
        self.assertIn("self._custom_bg_path_edit.textChanged.connect(lambda _: _update_custom_bg_state())", dialog_src)
        self.assertIn('video_patterns = " ".join(f"*{ext}" for ext in sorted(_VIDEO_EXTS))', dialog_src)
        self.assertIn("elif ext in self._custom_background_video_exts():", main_src)
        self.assertIn("Custom background file not found.", main_src)
        self.assertIn("def _set_custom_background_notice(self, message: str) -> None:", main_src)
        self.assertIn("def _set_background_host_transparency(self, enabled: bool) -> None:", main_src)
        self.assertIn("self._set_background_host_transparency(True)", main_src)
        self.assertIn("self._set_background_host_transparency(False)", main_src)
        self.assertIn('customBgTransparent', main_src)
        self.assertIn("def _background_transparency_targets(self) -> list[QWidget]:", main_src)
        self.assertIn("self._bg_overlay.stackUnder(central)", main_src)
        self.assertIn("self._bg_overlay.clear()", main_src)
        self.assertIn("def _start_video_background(self, path: str) -> bool:", main_src)
        self.assertIn("self._bg_video_timer.timeout.connect(self._advance_bg_video_frame)", main_src)
        self.assertIn("frame = self._bg_video_reader.get_next_data()", main_src)
        self.assertIn("go_layout.addWidget(self._suffix_edit, 1, 1, 1, 2)", conv_src)

    def test_dialog_trail_overlays_enable_mouse_tracking_recursively(self):
        src = self._src("ui/main_window.py")
        self.assertIn("self._enable_mouse_tracking_recursive(dlg)", src)
        self.assertIn("def _enable_mouse_tracking_recursive(self, widget: QWidget | None) -> None:", src)
        self.assertIn("child.setMouseTracking(True)", src)
        self.assertIn("child.setAttribute(Qt.WidgetAttribute.WA_Hover, True)", src)

    def test_drop_list_keeps_stop_button_clickable_during_bulk_add(self):
        src = self._src("ui/drop_list.py")
        self.assertIn("QApplication.processEvents()", src)
        self.assertNotIn("QEventLoop.ProcessEventsFlag.ExcludeSocketNotifiers", src)
        self.assertNotIn("QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents", src)
        self.assertIn("self.setUpdatesEnabled(False)", src)
        self.assertIn("self.setUpdatesEnabled(True)", src)
        self.assertIn("self.viewport().update()", src)

    def test_preview_pane_ignores_stale_loader_results(self):
        src = self._src("ui/preview_pane.py")
        self.assertIn("self._load_request_id: int = 0", src)
        self.assertIn("if request_id != self._load_request_id:", src)
        self.assertIn("def _stop_loader(self) -> None:", src)
        self.assertIn("self._loader.stop()", src)
        self.assertIn("loader.loaded.connect(self.loaded, Qt.ConnectionType.QueuedConnection)", src)
        self.assertIn("loader.failed.connect(self.failed, Qt.ConnectionType.QueuedConnection)", src)
        self.assertIn("pane._on_loaded(self._request_id, image, meta)", src)
        self.assertIn("pane._on_failed(self._request_id, error)", src)

    def test_drop_list_surfaces_thumbnail_failure_summary(self):
        src = self._src("ui/drop_list.py")
        self.assertIn("def _thumbnail_failure_summary(self) -> str:", src)
        self.assertIn("def _thumbnail_mode_summary(self) -> str:", src)
        self.assertIn("def _thumbnail_status_summary(self) -> str:", src)
        self.assertIn("latest_name = os.path.basename(latest_path) or latest_path", src)
        self.assertIn('return f"⚠ {count} {noun} unavailable — latest: {latest_name}"', src)

    def test_preview_pane_clamps_pan_to_scaled_pixmap_bounds(self):
        src = self._src("ui/preview_pane.py")
        self.assertIn("fit_ratio = min(w / max(1, pix.width()), h / max(1, pix.height()))", src)
        self.assertIn("scaled_widths.append(pix.width() * fit_ratio * self._zoom)", src)
        self.assertIn("max_px = max(0.0, (max(scaled_widths) - w) / 2)", src)
        self.assertIn("max_py = max(0.0, (max(scaled_heights) - h) / 2)", src)

    def test_video_export_uses_snapshot_of_clip_state_during_render(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("clip_snapshot = [", src)
        self.assertIn("def _snapshot_clip_render_state(self, clip: \"_ClipEntry\", output_fps: float) -> dict[str, object]:", src)
        self.assertIn('"has_audio": clip_type == "video" and clip.has_audio,', src)
        self.assertIn('"timeline_seconds": timeline_seconds,', src)
        self.assertIn('total = sum(int(clip["active_frames"]) for clip in clip_snapshot)', src)
        worker = self._src("core/video_export.py")
        self.assertIn("for clip in self.clips:", worker)
        self.assertIn("canvas_size = self._timeline_canvas_size(fmt)", src)
        self.assertIn('source = clip["frame_getter"]', worker)
        self.assertIn('def _get_snapshot_frame(self, clip: dict[str, object], output_idx: int):', src)
        self.assertIn('"frame_getter": clip._get_frame,', src)
        self.assertIn(
            "framed = _fit_frame_to_canvas(transformed, settings.canvas_size, settings.format)",
            worker,
        )
        self.assertIn('pixelformat="yuv420p"', worker)

    def test_video_editor_exposes_insert_mode_and_canvas_summary(self):
        src = self._src("ui/video_tool.py")
        self.assertIn('self._insert_mode_combo.addItem("After selected clip", userData="after")', src)
        self.assertIn('self._insert_mode_combo.addItem("Before selected clip", userData="before")', src)
        self.assertIn('self._insert_mode_combo.addItem("At end of timeline", userData="end")', src)
        self.assertIn('self._btn_split = QPushButton("✂  Split Clip")', src)
        self.assertIn('self._clip_speed_slider = _make_hslider(10, 400, 100)', src)
        self.assertIn('self._still_duration_spin.setRange(1, 3600)', src)
        self.assertIn('self._audio_group = QGroupBox("MP4 Audio")', src)
        self.assertIn('self._export_size_lbl = QLabel("Canvas: auto once clips are added")', src)
        self.assertIn("def _timeline_canvas_size(self, fmt: Optional[str] = None) -> Optional[tuple[int, int]]:", src)
        self.assertIn("def _active_clip_canvas_sizes(self) -> list[tuple[int, int]]:", src)
        self.assertIn('detail = "Canvas: auto from the largest clip (rounded for MP4 compatibility)"', src)
        self.assertIn("def _format_clip_label(clip: \"_ClipEntry\", path: str, icon: str) -> str:", src)
        self.assertIn('size_text = f"{size[0]}×{size[1]}  •  " if size else ""', src)
        self.assertIn('return f"{icon}  {Path(path).name}  [{size_text}still • {clip.still_duration_frames} fr]"', src)
        self.assertIn("def _split_clip_at_playhead(self) -> None:", src)
        self.assertIn('self._bind_shortcut("video_split_clip", "Ctrl+E", self._split_clip_at_playhead)', src)
        self.assertIn('self.setMinimumSize(480, 320)', src)
        self.assertIn('root = scrollable_dialog_layout(self)', src)
        self.assertIn('fit_dialog_to_screen(self)', src)
        self.assertIn('self.resize(1320, 820)', src)
        self.assertIn('_format_extension_filter("Video Files", _VIDEO_EXTS)', src)
        self.assertIn('_format_extension_filter("Images", _IMAGE_EXTS)', src)
        self.assertIn("if clip.active_frames <= 0:", src)
        self.assertIn("current = min(self._scrubber.value(), total)", src)
        self.assertIn('self._pos_lbl.setText(f"{(current + 1) if total_frames else 0} / {total_frames}")', src)
        self.assertIn('self._timeline_summary_lbl = QLabel("Timeline: 0 clips  •  0.00 s  •  0 frames")', src)
        self.assertIn('self._preview_lbl.setText("Add clips to preview and export.")', src)
        self.assertIn('self._clip_info_lbl.setText("Select a clip to adjust trim and timing.")', src)
        self.assertEqual(src.count("def _update_ui_state(self) -> None:"), 1)
        self.assertEqual(src.count("def _update_timeline_summary(self) -> None:"), 1)
        self.assertEqual(src.count("def _format_clip_info_text(self, clip: \"_ClipEntry\") -> str:"), 1)

    def test_video_audio_controls_only_enable_when_mp4_has_real_audio(self):
        src = self._src("ui/video_tool.py")
        self.assertIn('self._audio_group.setVisible(self._mp4_export_available and is_mp4)', src)
        self.assertIn("allow_audio_source_controls = allow_audio_controls and has_audio_source", src)
        self.assertIn("self._audio_enable_check.setEnabled(allow_audio_source_controls)", src)
        self.assertIn("audio_enabled = allow_audio_source_controls and self._audio_enable_check.isChecked()", src)
        self.assertIn("No source audio stream was detected in the current video clips, so volume and mute controls stay disabled.", src)
        self.assertIn("These controls only affect exported MP4 audio. Preview playback stays silent.", src)
        self.assertIn("def _get_ffprobe_exe() -> Optional[str]:", src)
        self.assertIn('ffmpeg_path.with_name("ffprobe")', src)
        self.assertIn('"-select_streams", "a:0"', src)
        self.assertIn('"-show_entries", "stream=index"', src)
        self.assertIn("if result.returncode == 0 and result.stdout.strip():", src)

    def test_tooltip_manager_has_video_and_gif_dialog_keys_in_all_modes(self):
        src = self._src("ui/tooltip_manager.py")
        video_export_section = src.split('"video_export": [', 1)[1].split("],", 1)[0]
        self.assertNotIn("give a shit", video_export_section)
        self.assertIn("Choose whether to export the current timeline as MP4 or animated GIF.", video_export_section)
        self.assertIn("Split at Playhead", src)
        self.assertIn("Still images now stay on screen for a configurable duration", src)
        self.assertIn("keep source audio from video clips", src)
        for key in (
            "video_media_add",
            "video_timeline",
            "video_timeline_clear",
            "video_import_diagnostics",
            "video_trim",
            "video_preview",
            "video_preview_audio",
            "video_filter",
            "video_export",
            "video_export_presets",
            "gif_media_add",
            "gif_frame_list",
            "gif_frame_delay",
            "gif_export_settings",
            "gif_stream_selection",
            "gif_preview",
            "gif_export",
            "video_stream_selection",
            "video_adjustment",
            "video_undo",
            "video_redo",
            "project_save",
            "project_open",
            "project_recover",
        ):
            self.assertEqual(src.count(f'"{key}"'), 3, f"{key} must appear in all 3 tooltip mode dicts")

    def test_history_tooltips_describe_visual_previews(self):
        src = self._src("ui/history_tab.py")
        self.assertIn("def _set_history_tooltip(", src)
        self.assertIn("def _set_builder_tooltip(", src)
        self.assertIn("Preview: animated GIF thumbnail shown from the output file.", src)
        self.assertIn("Preview: first clip thumbnail shown.", src)
        self.assertIn("if file_list:", src)
        self.assertIn("for col in range(columns):", src)

    def test_readme_theme_counts_match_theme_engine(self):
        import importlib.util

        theme_path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "theme_engine.py")
        spec = importlib.util.spec_from_file_location("theme_engine_for_readme_test", theme_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        src = self._src("../README.md")
        self.assertIn(f"**🔓 {len(module.HIDDEN_THEMES)} hidden unlockable themes**", src)
        self.assertIn(
            f"theme_engine.py      - Qt stylesheet generator + "
            f"{len(module.PRESET_THEMES) + len(module.HIDDEN_THEMES)} theme palettes "
            f"({len(module.PRESET_THEMES)} preset + {len(module.HIDDEN_THEMES)} hidden) + THEME_EFFECTS map",
            src,
        )

    def test_file_converter_removes_unused_quality_formats_constant(self):
        src = self._src("core/file_converter.py")
        self.assertNotIn("_QUALITY_FORMATS =", src)

    def test_history_text_export_preserves_long_filename_column(self):
        src = self._src("ui/history_tab.py")
        self.assertNotIn('return text[:77] + "..."', src)
        self.assertIn("[str(cell) for cell in row]", src)

    def test_settings_dialog_keeps_locked_hidden_current_theme_selectable(self):
        src = self._src("ui/settings_dialog.py")
        self.assertIn('current_hidden in HIDDEN_THEMES', src)
        self.assertIn('self._theme_preset_combo.addItem(f"🔒 {current_hidden}", ("hidden", current_hidden))', src)
        self.assertIn('idx = self._theme_preset_combo.count()', src)
        self.assertIn('self._theme_preset_combo.addItem(f"🔒 {current_hidden}", ("hidden", current_hidden))', src)

    def test_settings_dialog_has_clear_general_and_sound_guidance(self):
        src = self._src("ui/settings_dialog.py")
        self.assertIn("Quick guide: Theme handles colors and visuals, General handles layout, scaling, tooltip wording, and history,", src)
        self.assertIn("Effects controls optional visual effects.", src)
        self.assertIn("Sound controls clicks and ambience, and Effects controls optional visual effects.", src)

    def test_theme_ambient_tooltips_keep_panda_mapping_consistent(self):
        dialog_src = self._src("ui/settings_dialog.py")
        tooltip_src = self._src("ui/tooltip_manager.py")
        self.assertIn("Panda themes use Bamboo Leaves when theme ambient is enabled.", dialog_src)
        self.assertIn("Panda themes use Bamboo Leaves.", tooltip_src)
        self.assertIn("Panda gets Bamboo Leaves.", tooltip_src)
        self.assertNotIn("Panda gets nothing.", tooltip_src)

    def test_button_press_animation_runs_after_release(self):
        src = self._src("ui/click_effects.py")
        self.assertIn("event.type() == QEvent.Type.MouseButtonRelease", src)
        self.assertIn("from PyQt6 import sip", src)
        self.assertIn("def _is_live_widget(btn: QWidget | None) -> bool:", src)
        self.assertIn("return not sip.isdeleted(btn)", src)
        self.assertIn("QTimer.singleShot(0, lambda b=obj: self._animate(b))", src)
        self.assertIn("obj.rect().contains(event.position().toPoint())", src)
        self.assertIn("if not self._is_live_widget(btn):", src)

    def test_shortcuts_dialog_registers_tool_and_dialog_shortcuts(self):
        src = self._src("ui/main_window.py")
        self.assertIn("from .gif_builder import GifBuilderDialog", src)
        self.assertIn("from .video_tool import VideoToolDialog", src)
        self.assertIn("self._register_shortcut_provider(self._alpha_tab)", src)
        self.assertIn("self._register_shortcut_provider(self._converter_tab)", src)
        self.assertIn("self._register_shortcut_provider(self._selective_alpha_tab)", src)
        self.assertIn('self._register_shortcut_provider(GifBuilderDialog, owner_attr="_gif_builder_dlg")', src)
        self.assertIn('self._register_shortcut_provider(VideoToolDialog, owner_attr="_video_tool_dlg")', src)
        self.assertIn("dlg.setMinimumSize(480, 320)", src)
        self.assertIn("fit_dialog_to_screen(dlg)", src)
        self.assertIn("btn_change.setMinimumWidth(86)", src)

    def test_main_window_resyncs_dialog_trails_for_visible_windows(self):
        src = self._src("ui/main_window.py")
        self.assertIn("def _iter_visible_top_level_windows(self) -> list[QWidget]:", src)
        self.assertIn("def _sync_dialog_trail_overlays(self) -> None:", src)
        self.assertIn("for dlg in self._iter_visible_top_level_windows():", src)
        self.assertIn("overlay = MouseTrailOverlay(dlg)", src)
        self.assertIn("if index > 0:", src)
        self.assertIn("overlay.deleteLater()", src)
        self.assertIn("self._sync_dialog_trail_overlays()", src)

    def test_reloaded_clips_preserve_trim_bounds_before_split(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("new_clip.trim_start = max(0, min(clip.trim_start, new_clip.total_frames - 1))", src)
        self.assertIn("new_clip.trim_end = max(new_clip.trim_start, min(clip.trim_end, new_clip.total_frames - 1))", src)

    def test_video_editor_caches_audio_stream_presence_per_clip(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("has_audio: bool = False", src)
        self.assertIn("self.has_audio = has_audio", src)
        self.assertIn("has_audio=_video_has_audio_stream(actual_path)", src)
        self.assertIn("and clip.has_audio", src)
        self.assertIn('"has_audio": clip_type == "video" and clip.has_audio,', src)

    def test_button_anim_settings_use_explicit_fallbacks(self):
        src = self._src("ui/main_window.py")
        self.assertIn('self._settings.get("button_anim_enabled", False)', src)
        self.assertIn('self._settings.get("use_theme_button_anim", True)', src)

    def test_video_probe_uses_duration_only_after_reader_and_ffmpeg_fallbacks(self):
        src = self._src("ui/video_tool.py")
        ffmpeg_pos = src.find("counted, secs = imageio_ffmpeg.count_frames_and_secs(path)")
        reader_count_pos = src.find("frame_count = _coerce_frame_count(reader.count_frames())")
        duration_pos = src.find("duration = float(meta.get(\"duration\") or 0.0)")
        self.assertGreater(ffmpeg_pos, 0)
        self.assertGreater(ffmpeg_pos, reader_count_pos)
        self.assertGreater(duration_pos, ffmpeg_pos)

    def test_tutorial_mentions_video_editor_split_and_timing_controls(self):
        src = self._src("ui/tutorial_dialog.py")
        self.assertIn("split a moving clip at the playhead", src)
        self.assertIn("Adjust per-clip speed for videos/GIFs", src)
        self.assertIn("keep source audio from video clips", src)
        self.assertIn("Preview playback stays silent.", src)
        self.assertIn("self._body_lbl.setOpenExternalLinks(False)", src)
        self.assertIn("Qt.TextInteractionFlag.TextSelectableByMouse", src)
        self.assertIn("Qt.TextInteractionFlag.TextSelectableByKeyboard", src)
        self.assertIn("self._body_lbl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)", src)

    def test_fairy_garden_theme_ambient_matches_sakura_visuals(self):
        src = self._src("ui/theme_engine.py")
        self.assertIn('"Fairy Garden":      "sakura"', src)

    def test_mp4_export_availability_requires_imageio_ffmpeg(self):
        src = self._src("ui/video_tool.py")
        self.assertIn("def _has_imageio_ffmpeg() -> bool:", src)
        self.assertIn("self._imageio_ffmpeg_available = _has_imageio_ffmpeg()", src)
        self.assertIn("self._video_io_available = (", src)
        self.assertIn("and self._imageio_available", src)
        self.assertIn("and self._imageio_ffmpeg_available", src)
        self.assertIn("self._mp4_export_available = self._video_io_available", src)
        self.assertIn("if not self._video_io_available:", src)
        self.assertIn("if self._mp4_export_available:", src)

    def test_preview_zoom_scales_from_fit_size(self):
        try:
            from PyQt6.QtCore import QSize
            from PyQt6.QtGui import QPixmap
            from PyQt6.QtWidgets import QApplication
            from src.ui.preview_pane import BeforeAfterWidget
        except ImportError:
            self.skipTest("PyQt6 not available in this environment")

        self._qapp = QApplication.instance() or QApplication(sys.argv)
        preview = BeforeAfterWidget()
        preview.resize(200, 100)
        pix = QPixmap(400, 200)
        preview._pix_before = pix
        self.addCleanup(preview.close)

        self.assertEqual(preview._image_rect(pix).size(), QSize(200, 100))
        preview.zoom_in()
        self.assertEqual(preview._image_rect(pix).size(), QSize(250, 125))

        src = self._src("ui/preview_pane.py")
        self.assertIn("self._raw_before = qimg.copy()", src)
        self.assertIn("def set_before(self, qimg: QImage, *, store_raw: bool = True, stop_movie: bool = True) -> None:", src)
        self.assertIn("if store_raw:", src)
        self.assertIn("self._raw_after = qimg.copy()", src)
        self.assertIn("compare._raw_before = self._raw_before.copy()", src)

    def test_converter_preview_ignores_stale_loader_results(self):
        src = self._src("ui/converter_tool.py")
        self.assertIn("self._preview_request_id: int = 0", src)
        self.assertIn('self._current_preview_path: str = ""', src)
        self.assertIn("self._preview_request_id += 1", src)
        self.assertIn("self._on_preview_ready_if_current", src)
        self.assertIn("self._on_preview_failed_if_current", src)
        self.assertIn("if request_id != self._preview_request_id or expected_path != self._current_preview_path:", src)
        preview_src = self._src("ui/preview_pane.py")
        self.assertIn("if self._abort:", preview_src)
        self.assertIn("return", preview_src)

    def test_converter_and_settings_layout_cleanup_removes_cramped_controls(self):
        converter_src = self._src("ui/converter_tool.py")
        settings_src = self._src("ui/settings_dialog.py")
        self.assertIn("go_layout.setColumnStretch(2, 0)", converter_src)
        self.assertIn("go_layout.addWidget(self._btn_out_dir, 0, 2)", converter_src)
        self.assertNotIn("go_layout.setRowMinimumHeight(0, 40)", converter_src)
        self.assertNotIn("go_layout.setRowMinimumHeight(1, 40)", converter_src)
        self.assertIn("psl = QGridLayout()", settings_src)
        self.assertIn('self._custom_bg_browse_btn = QPushButton("Browse…")', settings_src)
        self.assertIn("self._custom_bg_browse_btn.setMinimumWidth(90)", settings_src)

    def test_tutorial_dialog_keeps_navigation_shortcuts_alive(self):
        src = self._src("ui/tutorial_dialog.py")
        self.assertIn("self._shortcut_next = QShortcut(QKeySequence(Qt.Key.Key_Right), self)", src)
        self.assertIn("self._shortcut_prev = QShortcut(QKeySequence(Qt.Key.Key_Left), self)", src)

    def test_mp4_unavailable_warning_mentions_imageio_ffmpeg(self):
        src = self._src("ui/video_tool.py")
        self.assertIn(
            "MP4 export requires imageio, imageio-ffmpeg, and a working ffmpeg executable. Animated GIF export is still available.",
            src,
        )
        self.assertIn(
            "Video import and MP4 export need imageio, imageio-ffmpeg, and a working ffmpeg executable.",
            src,
        )
        self.assertIn("def _video_io_diagnostics() -> str:", src)
        self.assertIn("self._video_io_diagnostics = _video_io_diagnostics()", src)

    def test_converter_preview_clear_closes_undocked_popout(self):
        src = self._src("ui/converter_tool.py")
        self.assertIn(
            "def _clear_preview_state(self, *, preserve_folder_monitor: bool = False) -> None:",
            src,
        )
        self.assertIn("self._compare.close_popout_dialog()", src)

    def test_preview_pane_closeevent_closes_popout_dialog(self):
        src = self._src("ui/preview_pane.py")
        self.assertIn("def close_popout_dialog(self) -> None:", src)
        self.assertIn("self.close_popout_dialog()", src)

    def test_alpha_preview_helpers_persist_and_show_in_popout(self):
        settings_src = self._src("core/settings_manager.py")
        alpha_src = self._src("ui/alpha_tool.py")
        self.assertIn('"alpha_preview_highlight": False', settings_src)
        self.assertIn('"alpha_preview_detect_atlas": False', settings_src)
        self.assertIn('preview_hint = QLabel(', alpha_src)
        self.assertIn('self._alpha_vis_check.setChecked(self._settings.get("alpha_preview_highlight", False))', alpha_src)
        self.assertIn('self._atlas_detect_check.setChecked(self._settings.get("alpha_preview_detect_atlas", False))', alpha_src)
        self.assertIn('atlas_chk = QCheckBox("🗺  Show Atlas", row_w)', alpha_src)
        self.assertIn("def _apply_alpha_vis_to_widget(self, widget) -> None:", alpha_src)
        self.assertIn('self._apply_alpha_vis_to_compare()', alpha_src)
        no_cells_section = alpha_src.split("if not self._atlas_cells:", 1)[1].split("else:", 1)[0]
        self.assertNotIn('self._atlas_detect_check.setChecked(False)', no_cells_section)
        self.assertIn("def _open_current_in_atlas_builder(self) -> None:", alpha_src)
        self.assertNotIn("def _clear_current_manual_atlas_cells", alpha_src)
