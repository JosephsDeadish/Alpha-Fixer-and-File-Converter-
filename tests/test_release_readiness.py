import importlib.util
import io
import os
import json
import signal
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from src.core import file_converter as converter


class TestBundledSvg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not converter._has_qt_svg():
            raise unittest.SkipTest("Qt SVG stack unavailable")

    def _render(self, svg):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.svg"
            path.write_text(svg, encoding="utf-8")
            with patch.object(converter, "_has_cairosvg", return_value=False):
                with patch.object(converter, "_has_svglib", return_value=False):
                    return converter._load_svg(str(path))

    def test_rasterizes_vector_and_preserves_transparency_without_external_renderer(self):
        with self._render(
            '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8">'
            '<rect width="6" height="8" fill="#ff0000" fill-opacity="0.5"/></svg>'
        ) as image:
            self.assertEqual(image.size, (12, 8))
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((2, 2))[:3], (255, 0, 0))
            self.assertAlmostEqual(image.getpixel((2, 2))[3], 128, delta=1)
            self.assertEqual(image.getpixel((10, 2))[3], 0)

    def test_viewbox_only_svg_uses_intrinsic_size(self):
        with self._render(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20">'
            '<rect width="30" height="20" fill="blue"/></svg>'
        ) as image:
            self.assertEqual(image.size, (30, 20))
            self.assertEqual(image.getpixel((15, 10)), (0, 0, 255, 255))

    def test_invalid_svg_fails_clearly(self):
        with self.assertRaisesRegex(ValueError, "Invalid or unsupported SVG"):
            self._render("<not-an-svg/>")

    def test_oversized_svg_rejected_before_pixel_allocation(self):
        with patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(Image.DecompressionBombError):
                self._render(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="101" height="101"/>'
                )

    def test_embedded_raster_svg_roundtrips_without_tracing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "output.svg")
            with Image.new("RGBA", (8, 6), (30, 90, 150, 255)) as original:
                with patch.object(converter, "_has_vtracer", return_value=False):
                    converter._save_svg(original, path)
                with converter._load_svg(path) as loaded:
                    self.assertEqual(loaded.size, original.size)
                    self.assertEqual(loaded.getpixel((4, 3)), original.getpixel((4, 3)))

    def test_bundled_tracer_exports_real_paths(self):
        if not converter._has_vtracer():
            self.skipTest("Declared vtracer dependency unavailable")
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "traced.svg")
            with Image.new("RGBA", (12, 12), (200, 30, 80, 255)) as source:
                converter._save_svg(source, path)
            content = Path(path).read_text(encoding="utf-8")
            self.assertIn("<path", content)
            self.assertNotIn("data:image/png;base64,", content)


class TestOfflineVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "scripts" / "verify_packaged_app.py"
        spec = importlib.util.spec_from_file_location("offline_verifier", path)
        cls.verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.verifier)

    def test_legacy_windows_console_does_not_fail_successful_validation(self):
        capabilities = {"packaged_bundle_ready": True}
        selftest = {"passed": True, "checks": {
            "unicode_check": {"ok": True, "detail": "画像 ✅"},
        }}
        launches = [
            subprocess.CompletedProcess(["app"], 0, stdout=""),
            subprocess.CompletedProcess(["app"], 0, stdout=(
                "ALPHA_FIXER_RUNTIME_CAPABILITIES=" + json.dumps(capabilities)
            )),
            subprocess.CompletedProcess(["app"], 0, stdout=(
                "ALPHA_FIXER_RUNTIME_SELFTEST=" + json.dumps(selftest)
            )),
        ]
        output = io.BytesIO()
        errors = io.BytesIO()
        stdout = io.TextIOWrapper(output, encoding="cp1252")
        stderr = io.TextIOWrapper(errors, encoding="cp1252")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app.exe"
            target.touch()
            report = Path(directory) / "report.json"
            with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                with patch.object(self.verifier, "_run_and_echo", side_effect=launches):
                    result = self.verifier.main([
                        str(target), "--run-selftest", "--require-selftest-pass",
                        "--require-selftest-check", "unicode_check", "--json-out", str(report),
                    ])
                print("画像 ⚠", file=sys.stderr)
            stdout.flush()
            stderr.flush()
            self.assertEqual(result, 0)
            self.assertIn(b"capability audit verified", output.getvalue())
            self.assertIn(b"\\u2705", output.getvalue())
            self.assertIn(b"\\u753b", errors.getvalue())
            self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["runtime_selftest"], selftest)

    def test_required_selftest_cannot_pass_by_skipping_a_feature(self):
        launches = [
            subprocess.CompletedProcess(["app"], 0, stdout=""),
            subprocess.CompletedProcess(["app"], 0, stdout='ALPHA_FIXER_RUNTIME_CAPABILITIES={}\n'),
            subprocess.CompletedProcess(["app"], 0, stdout=(
                'ALPHA_FIXER_RUNTIME_SELFTEST={"passed": true, "checks": '
                '{"png_to_dds_dxt5": {"ok": true, "detail": "skipped: wand unavailable"}}}\n'
            )),
        ]
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.object(self.verifier, "_run_and_echo", side_effect=launches):
                with patch("sys.stdout"):
                    with self.assertRaisesRegex(SystemExit, "failed or missing: png_to_dds_dxt5"):
                        self.verifier.main([
                            str(target), "--run-selftest",
                            "--require-selftest-check", "png_to_dds_dxt5",
                        ])

    def test_advertised_codecs_fail_closed_despite_positive_capabilities(self):
        for invalid in (None, {"ok": False}, {"ok": True, "detail": "skipped: unavailable"},
                        {"ok": True, "skipped": True}, {"ok": "true"}):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                checks = {name: {"ok": True} for name in converter.output_codec_selftest_checks()}
                if invalid is None:
                    del checks["png_to_avif"]
                else:
                    checks["png_to_avif"] = invalid
                target = Path(directory) / "app"
                target.touch()
                launches = [
                    subprocess.CompletedProcess(["app"], 0, stdout=""),
                    subprocess.CompletedProcess(["app"], 0, stdout=(
                        'ALPHA_FIXER_RUNTIME_CAPABILITIES={"packaged_bundle_ready":true}\n')),
                    subprocess.CompletedProcess(["app"], 0, stdout=(
                        "ALPHA_FIXER_RUNTIME_SELFTEST=" + json.dumps({"passed": True, "checks": checks}))),
                ]
                with patch.object(self.verifier, "_run_and_echo", side_effect=launches), patch("sys.stdout"):
                    with self.assertRaisesRegex(SystemExit, "failed or missing: png_to_avif"):
                        self.verifier.main([str(target), "--run-selftest", "--require-output-codec-checks"])

    def test_advertised_codec_requirements_follow_supported_outputs(self):
        with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"NEWCODEC": ".new"}):
            self.assertIn("png_to_newcodec", converter.output_codec_selftest_checks())
        self.assertIn("png_to_tim", converter.output_codec_selftest_checks())
        self.assertIn("png_to_xnb", converter.output_codec_selftest_checks())
        self.assertIn("svg_vectorization", converter.output_codec_selftest_checks())

    def test_advertised_codec_gate_accepts_complete_success(self):
        checks = {name: {"ok": True, "detail": "generated roundtrip"}
                  for name in converter.output_codec_selftest_checks()}
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            launches = [
                subprocess.CompletedProcess(["app"], 0, stdout=""),
                subprocess.CompletedProcess(["app"], 0, stdout='ALPHA_FIXER_RUNTIME_CAPABILITIES={}\n'),
                subprocess.CompletedProcess(["app"], 0, stdout=(
                    "ALPHA_FIXER_RUNTIME_SELFTEST=" + json.dumps({"passed": True, "checks": checks}))),
            ]
            with patch.object(self.verifier, "_run_and_echo", side_effect=launches), patch("sys.stdout"):
                self.assertEqual(self.verifier.main([
                    str(target), "--run-selftest", "--require-output-codec-checks",
                ]), 0)

    def test_advertised_codec_gate_requires_selftest_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.object(self.verifier, "_run_and_echo") as launch:
                with self.assertRaisesRegex(SystemExit, "requirements need --run-selftest"):
                    self.verifier.main([str(target), "--require-output-codec-checks"])
                launch.assert_not_called()


    def test_real_generated_codecs_encode_decode_and_transparency(self):
        with tempfile.TemporaryDirectory() as directory:
            results = converter.output_codec_selfcheck(directory)
        expected = set(converter.output_codec_selftest_checks()) - {
            "png_to_dds_rgba", "svg_rasterization", "svg_vectorization",
        }
        self.assertEqual(set(results), expected)
        for fmt in converter.SUPPORTED_OUTPUT_FORMATS:
            if fmt in {"DDS", "SVG"}:
                continue
            with self.subTest(fmt=fmt):
                result = results[f"png_to_{fmt.lower()}"]
                if converter.output_format_unavailable_reason(fmt):
                    self.assertFalse(result["ok"])
                else:
                    self.assertTrue(result["ok"], result["detail"])

    def test_tim_codec_signature_check_does_not_read_entire_output(self):
        def encode(_source, destination, _fmt):
            Path(destination).write_bytes(b"\x10\x00\x00\x00" + bytes(8 * 1024 * 1024))
            return destination

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"TIM": ".tim"}, clear=True):
                with patch.object(converter, "convert_file", side_effect=encode):
                    with patch.object(converter, "_open_image", return_value=Image.new("RGB", (32, 32))):
                        with patch.object(converter, "output_format_discards_alpha", return_value=True):
                            with patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
                                result = converter.output_codec_selfcheck(directory)["png_to_tim"]
        self.assertTrue(result["ok"], result["detail"])

    def test_false_availability_cannot_disguise_encoder_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"AVIF": ".avif"}, clear=True):
                with patch.object(converter, "output_format_available", return_value=True):
                    with patch.object(converter, "convert_file", side_effect=OSError("codec unavailable")):
                        result = converter.output_codec_selfcheck(directory)["png_to_avif"]
        self.assertFalse(result["ok"])
        self.assertIn("codec unavailable", result["detail"])

    def test_png_bytes_at_advertised_extension_are_rejected(self):
        def disguised(source, destination, fmt):
            with Image.open(source) as image:
                image.save(destination, format="PNG")
            return destination

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"AVIF": ".avif"}, clear=True):
                with patch.object(converter, "convert_file", side_effect=disguised):
                    result = converter.output_codec_selfcheck(directory)["png_to_avif"]
        self.assertFalse(result["ok"])
        self.assertIn("decoded as PNG", result["detail"])

    def test_png_redirection_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"JPEG": ".jpg"}, clear=True):
                with patch.object(converter, "convert_file", return_value=str(Path(directory) / "fallback.png")):
                    result = converter.output_codec_selfcheck(directory)["png_to_jpeg"]
        self.assertFalse(result["ok"])
        self.assertIn("redirected", result["detail"])

    def test_decoder_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"PNG": ".png"}, clear=True):
                with patch.object(converter, "_open_image", side_effect=OSError("decode failed")):
                    result = converter.output_codec_selfcheck(directory)["png_to_png"]
        self.assertFalse(result["ok"])
        self.assertIn("decode failed", result["detail"])

    def test_wrong_dimensions_and_lost_alpha_are_rejected(self):
        original = converter._open_image
        for broken in ("dimensions", "alpha"):
            def decode(path, **kwargs):
                if Path(path).name == "codec_output.png":
                    self.assertEqual(kwargs, {})
                    return Image.new("RGB", (16, 16) if broken == "dimensions" else (32, 32))
                self.assertEqual(
                    kwargs,
                    {"dds_array_layer": None, "tim_palette_index": None},
                )
                return original(path, **kwargs)

            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as directory:
                with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"PNG": ".png"}, clear=True):
                    with patch.object(converter, "_open_image", side_effect=decode):
                        result = converter.output_codec_selfcheck(directory)["png_to_png"]
            self.assertFalse(result["ok"])
            self.assertIn("dimensions changed" if broken == "dimensions" else "lost transparent", result["detail"])

    def test_gif_codec_rejects_intermediate_alpha(self):
        original = converter._open_image

        def encode(_source, destination, _fmt):
            with Image.new("P", (32, 32)) as image:
                image.save(destination, format="GIF")
            return destination

        def decode(path):
            if Path(path).name == "codec_output.gif":
                image = Image.new("RGBA", (32, 32), (40, 120, 200, 255))
                image.putpixel((4, 16), (40, 120, 200, 0))
                image.putpixel((12, 16), (40, 120, 200, 128))
                return image
            return original(path)

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"GIF": ".gif"}, clear=True):
                with patch.object(converter, "convert_file", side_effect=encode):
                    with patch.object(converter, "_open_image", side_effect=decode):
                        result = converter.output_codec_selfcheck(directory)["png_to_gif"]
        self.assertFalse(result["ok"])
        self.assertIn("intermediate alpha", result["detail"])

    def test_failed_codec_does_not_hide_other_results(self):
        original = converter.convert_file

        def fail_one(source, destination, fmt):
            if fmt == "AVIF":
                raise OSError("broken avif")
            return original(source, destination, fmt)

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(converter.SUPPORTED_OUTPUT_FORMATS, {"AVIF": ".avif", "PNG": ".png"}, clear=True):
                with patch.object(converter, "convert_file", side_effect=fail_one):
                    results = converter.output_codec_selfcheck(directory)
        self.assertFalse(results["png_to_avif"]["ok"])
        self.assertTrue(results["png_to_png"]["ok"])

    def test_failed_launch_retains_utf8_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "launch.log"
            env = dict(os.environ, ALPHA_FIXER_VALIDATION_LOG_OUT=str(log_path))
            with patch("sys.stdout"):
                result = self.verifier._run_and_echo(
                    [sys.executable, "-c", "import sys; print('shutdown diagnostic'); sys.exit(10)"],
                    env=env, timeout=10,
                )
            self.assertEqual(result.returncode, 10)
            text = log_path.read_text(encoding="utf-8")
            self.assertIn("exit code 10", text)
            self.assertIn("shutdown diagnostic", text)

    def test_external_runtime_configuration_removed(self):
        external = {
            "PATH": "/external/tools", "PYTHONPATH": "/external/python",
            "MAGICK_HOME": "/external/magick", "IMAGEIO_FFMPEG_EXE": "/external/ffmpeg",
            "ALPHA_FIXER_FFPROBE_EXE": "/external/ffprobe",
            "LD_LIBRARY_PATH": "/external/libs",
            "ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS": "1",
            "ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS": "true",
        }
        with patch.dict(os.environ, external):
            env = self.verifier._verification_environment(True)
        for name in external.keys() - {
            "PATH", "ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS", "ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS",
        }:
            self.assertNotIn(name, env)
        self.assertNotIn("/external", env["PATH"])
        self.assertEqual(env["ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS"], "0")
        self.assertEqual(env["ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS"], "0")

    def test_normal_verification_retains_source_configuration(self):
        with patch.dict(os.environ, {"IMAGEIO_FFMPEG_EXE": "/test/ffmpeg"}):
            env = self.verifier._verification_environment(False)
        self.assertEqual(env["IMAGEIO_FFMPEG_EXE"], "/test/ffmpeg")

    def test_inherited_validation_modes_and_samples_cannot_override_launches(self):
        inherited = {
            "ALPHA_FIXER_RUNTIME_SELFTEST": "64",
            "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP": "1",
            "ALPHA_FIXER_SMOKE_TEST": "1000",
            "ALPHA_FIXER_RUNTIME_STRESS_LOOPS": "50",
            "ALPHA_FIXER_RUNTIME_SAMPLE_LIMIT": "1",
            "ALPHA_FIXER_RUNTIME_DISC_VIDEO_MANIFEST": "/host/private-video.json",
            "ALPHA_FIXER_RUNTIME_DDS_MANIFEST": "/host/private-dds.json",
            "ALPHA_FIXER_RUNTIME_FORMAT_MATRIX_MANIFEST": "/host/private-formats.json",
            "ALPHA_FIXER_RUNTIME_SAMPLE_CACHE_DIR": "/host/sample-cache",
            "ALPHA_FIXER_RUNTIME_DISC_GROUP_CHECKS": "1",
            "ALPHA_FIXER_RUNTIME_DDS_GROUP_CHECKS": "1",
            "ALPHA_FIXER_RUNTIME_FORMAT_GROUP_CHECKS": "1",
            "ALPHA_FIXER_VALIDATION_JSON_OUT": "/host/result.json",
            "ALPHA_FIXER_VALIDATION_LOG_OUT": "/host/result.log",
            "ALPHA_FIXER_GUI_ACCEPTANCE_OUT": "/host/gui-acceptance",
            "ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS": "1",
            "ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS": "1",
        }
        launches = []

        def run(command, *, env, timeout):
            launches.append(dict(env))
            if env.get("ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP"):
                output = 'ALPHA_FIXER_RUNTIME_CAPABILITIES={"packaged_bundle_ready": true}\n'
            elif env.get("ALPHA_FIXER_RUNTIME_SELFTEST"):
                output = 'ALPHA_FIXER_RUNTIME_SELFTEST={"passed": true, "checks": {}}\n'
            else:
                output = ""
            return subprocess.CompletedProcess(command, 0, stdout=output)

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.dict(os.environ, inherited):
                with patch.object(self.verifier, "_run_and_echo", side_effect=run):
                    with patch("sys.stdout"):
                        self.assertEqual(self.verifier.main([
                            str(target), "--run-selftest", "--selftest-iterations", "2",
                            "--require-selftest-pass",
                        ]), 0)
        self.assertEqual(len(launches), 3)
        smoke, capabilities, selftest = launches
        self.assertIn("ALPHA_FIXER_SMOKE_TEST", smoke)
        self.assertNotIn("ALPHA_FIXER_RUNTIME_SELFTEST", smoke)
        self.assertNotIn("ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP", smoke)
        self.assertEqual(capabilities["ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP"], "1")
        self.assertNotIn("ALPHA_FIXER_RUNTIME_SELFTEST", capabilities)
        self.assertNotIn("ALPHA_FIXER_SMOKE_TEST", capabilities)
        self.assertEqual(selftest["ALPHA_FIXER_RUNTIME_SELFTEST"], "2")
        self.assertNotIn("ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP", selftest)
        self.assertNotIn("ALPHA_FIXER_SMOKE_TEST", selftest)
        for env in launches:
            for name in inherited.keys() - {
                "ALPHA_FIXER_SMOKE_TEST", "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP",
                "ALPHA_FIXER_RUNTIME_SELFTEST", "ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS",
                "ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS",
            }:
                self.assertNotIn(name, env)
            self.assertEqual(env["ALPHA_FIXER_RUNTIME_ALLOW_SAMPLE_DOWNLOADS"], "0")
            self.assertEqual(env["ALPHA_FIXER_ALLOW_SAMPLE_DOWNLOADS"], "0")

    def test_offline_mode_rejects_explicit_downloads_before_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.object(self.verifier, "_run_and_echo") as run:
                with self.assertRaisesRegex(SystemExit, "cannot be combined"):
                    self.verifier.main([str(target), "--offline", "--allow-sample-downloads"])
                run.assert_not_called()

    def test_gui_acceptance_uses_requested_scales_and_requires_external_clean_exit(self):
        capabilities = subprocess.CompletedProcess(["app"], 0, stdout='ALPHA_FIXER_RUNTIME_CAPABILITIES={}\n')
        smoke = subprocess.CompletedProcess(["app"], 0, stdout="")
        launches = []
        gui_envs = []

        def run(command, *, env, timeout):
            launches.append((command, timeout))
            if env.get("ALPHA_FIXER_GUI_ACCEPTANCE_OUT"):
                gui_envs.append(dict(env))
                report = {
                    "gui_assertions_passed": True,
                    "overall_acceptance": "pending_external_clean_exit",
                }
                Path(env["ALPHA_FIXER_GUI_ACCEPTANCE_OUT"], "gui-acceptance.json").write_text(
                    json.dumps(report), encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, stdout="")
            if "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP" in env:
                return capabilities
            return smoke

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            report_path = Path(directory) / "report.json"
            gui_output_dir = Path(directory) / "gui"
            with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
                with patch.object(self.verifier, "_run_and_echo", side_effect=run):
                    with patch("sys.stdout"):
                        result = self.verifier.main([
                            str(target), "--run-gui-acceptance",
                            "--gui-scale-factor", "1", "--gui-scale-factor", "2",
                            "--gui-acceptance-timeout", "75", "--gui-output-dir", str(gui_output_dir),
                            "--json-out", str(report_path),
                        ])
            self.assertEqual(result, 0)
            self.assertEqual([entry["scale_factor"] for entry in
                              json.loads(report_path.read_text(encoding="utf-8"))["gui_acceptance_runs"]],
                             [1.0, 2.0])
            self.assertTrue((gui_output_dir / "scale-01" / "gui-acceptance.json").is_file())
            self.assertTrue((gui_output_dir / "scale-02" / "gui-acceptance.json").is_file())
        self.assertEqual(len(launches), 4)
        self.assertEqual([env["QT_SCALE_FACTOR"] for env in gui_envs], ["1.0", "2.0"])
        self.assertTrue(all(env["QT_SCALE_FACTOR_ROUNDING_POLICY"] == "PassThrough" for env in gui_envs))
        self.assertTrue(all("ALPHA_FIXER_GUI_ACCEPTANCE_OUT" in env for env in gui_envs))
        self.assertTrue(all("QT_QPA_PLATFORM" not in env for env in gui_envs))
        self.assertEqual([timeout for _, timeout in launches[2:]], [75, 75])

    def test_gui_acceptance_rejects_clean_exit_without_passed_assertions(self):
        def run(command, *, env, timeout):
            if env.get("ALPHA_FIXER_GUI_ACCEPTANCE_OUT"):
                Path(env["ALPHA_FIXER_GUI_ACCEPTANCE_OUT"], "gui-acceptance.json").write_text(
                    json.dumps({"gui_assertions_passed": False}), encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, stdout="")
            if "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP" in env:
                return subprocess.CompletedProcess(
                    command, 0, stdout="ALPHA_FIXER_RUNTIME_CAPABILITIES={}\n",
                )
            return subprocess.CompletedProcess(command, 0, stdout="")

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.object(self.verifier, "_run_and_echo", side_effect=run):
                with patch("sys.stdout"):
                    with self.assertRaisesRegex(SystemExit, "assertions failed"):
                        self.verifier.main([str(target), "--run-gui-acceptance", "--gui-scale-factor", "2"])

    def test_gui_acceptance_treats_crashing_exit_as_failure_even_with_a_report(self):
        def run(command, *, env, timeout):
            if env.get("ALPHA_FIXER_GUI_ACCEPTANCE_OUT"):
                Path(env["ALPHA_FIXER_GUI_ACCEPTANCE_OUT"], "gui-acceptance.json").write_text(
                    json.dumps({"gui_assertions_passed": True}), encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, -11, stdout="")
            if "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP" in env:
                return subprocess.CompletedProcess(
                    command, 0, stdout="ALPHA_FIXER_RUNTIME_CAPABILITIES={}\n",
                )
            return subprocess.CompletedProcess(command, 0, stdout="")

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "app"
            target.touch()
            with patch.object(self.verifier, "_run_and_echo", side_effect=run):
                with patch("sys.stdout"):
                    with self.assertRaisesRegex(SystemExit, "exited with code -11"):
                        self.verifier.main([str(target), "--run-gui-acceptance", "--gui-scale-factor", "2"])

    def test_all_advertised_dds_exports_are_required_by_release_check(self):
        from types import SimpleNamespace

        args = SimpleNamespace(require_dds_selftest_checks=True)
        checks = self.verifier._required_selftest_checks(args)
        for name in ("png_to_dds_rgba", "png_to_dds_dxt1", "png_to_dds_dxt3", "png_to_dds_dxt5"):
            self.assertIn(name, checks)

    def test_build_scripts_run_offline_generated_checks_before_optional_corpora(self):
        root = Path(__file__).resolve().parents[1]
        for filename in ("build_exe.sh", "build_exe.bat"):
            with self.subTest(script=filename):
                text = (root / "scripts" / filename).read_text(encoding="utf-8")
                offline = text.index("--offline")
                self.assertLess(offline, text.index("ALPHA_FIXER_VERIFY_PRIVATE_SAMPLE_MANIFESTS"))
                for flag in (
                    "--run-selftest", "--require-selftest-pass", "--require-core-selftest-checks",
                    "--require-output-codec-checks",
                    "--require-video-selftest-checks", "--require-dds-selftest-checks",
                ):
                    invocation = next(line for line in text.splitlines() if "--offline" in line)
                    self.assertIn(flag, text[:offline] if filename.endswith(".sh") else invocation)

    def test_linux_ci_verifies_clean_os_without_runtime_installs_or_network(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/fresh-machine-runtime.yml").read_text(encoding="utf-8")
        step = workflow.split(
            "- name: Verify Linux bundle on a clean network-disabled operating system", 1,
        )[1].split("- name: Verify packaged app (Linux/macOS)", 1)[0]
        for option in (
            "--network none", "--read-only", "--user 65534:65534",
            "ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP=1", "ALPHA_FIXER_RUNTIME_SELFTEST=2",
            '"packaged_bundle_ready"', '"wand_runtime_ready"', '"svg_vectorization"',
        ):
            self.assertIn(option, step)
        self.assertNotIn("apt-get", step)
        self.assertNotIn("pip install", step)

    def test_ci_retains_validation_diagnostics_after_failures(self):
        root = Path(__file__).resolve().parents[1]
        for filename, step_name in (
            ("build.yml", "Upload validation diagnostics"),
            ("fresh-machine-runtime.yml", "Upload build validation diagnostics"),
            ("fresh-machine-runtime.yml", "Upload runtime validation report"),
        ):
            with self.subTest(workflow=filename, step=step_name):
                text = (root / ".github/workflows" / filename).read_text(encoding="utf-8")
                step = text.split(f"- name: {step_name}", 1)[1].split("- name:", 1)[0]
                self.assertIn("if: always()", step)
                self.assertIn("if-no-files-found: warn", step)

    def test_windowed_executable_reports_through_file_channel(self):
        payload = {"frozen": True, "packaged_bundle_ready": True}

        def run(command, **kwargs):
            output = Path(kwargs["env"]["ALPHA_FIXER_VALIDATION_JSON_OUT"])
            output.write_text(json.dumps({
                "prefix": "ALPHA_FIXER_RUNTIME_CAPABILITIES", "payload": payload,
            }), encoding="utf-8")
            from unittest.mock import MagicMock
            process = MagicMock()
            process.wait.return_value = 0
            process.returncode = 0
            return process

        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "launch.log"
            with patch.object(self.verifier.subprocess, "Popen", side_effect=run):
                with patch("sys.stdout"):
                    result = self.verifier._run_and_echo(
                        ["app.exe"], env={"ALPHA_FIXER_VALIDATION_LOG_OUT": str(log_path)}, timeout=5,
                    )
            self.assertIn("ALPHA_FIXER_RUNTIME_CAPABILITIES=", log_path.read_text(encoding="utf-8"))
        self.assertEqual(self.verifier._capability_payload(result.stdout), payload)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Uses Linux process-state inspection")
    def test_timeout_terminates_bootloader_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "child.pid"
            code = (
                "import subprocess,sys,time; from pathlib import Path; "
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                f"Path({str(pid_file)!r}).write_text(str(child.pid)); "
                "print('validation started',flush=True); time.sleep(60)"
            )
            try:
                with patch("sys.stdout") as output:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.verifier._run_and_echo(
                            [sys.executable, "-c", code], env=os.environ.copy(), timeout=2,
                        )
                    self.assertTrue(any(
                        "validation started" in str(call) for call in output.write.call_args_list
                    ))
                self.assertTrue(pid_file.is_file())
                state = Path("/proc") / pid_file.read_text() / "stat"
                self.assertTrue(not state.exists() or state.read_text().split()[2] == "Z")
            finally:
                if pid_file.is_file():
                    try:
                        os.kill(int(pid_file.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_windows_timeout_does_not_wait_on_surviving_pipe_reader(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        process = MagicMock()
        process.pid = 123
        process.wait.side_effect = [
            subprocess.TimeoutExpired(["app.exe"], 2),
            subprocess.TimeoutExpired(["app.exe"], 5),
        ]

        def launch(command, **kwargs):
            self.assertNotEqual(kwargs["stdout"], subprocess.PIPE)
            kwargs["stdout"].write("partial validation output\n")
            return process

        with patch.object(self.verifier, "os", SimpleNamespace(name="nt")):
            with patch.object(self.verifier.subprocess, "Popen", side_effect=launch):
                with patch.object(self.verifier.subprocess, "run", return_value=SimpleNamespace(returncode=1)) as kill_tree:
                    with patch("sys.stdout"):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            self.verifier._run_and_echo(
                                ["app.exe"], env={"SystemRoot": r"C:\Windows"}, timeout=2,
                            )
        self.assertIn("/T", kill_tree.call_args.args[0])
        self.assertIn("/F", kill_tree.call_args.args[0])
        self.assertEqual([call.kwargs["timeout"] for call in process.wait.call_args_list], [2, 5])
        process.kill.assert_called_once()
        process.communicate.assert_not_called()
        process.stdout.close.assert_not_called()

class TestRuntimeDdsSvgSelfchecks(unittest.TestCase):
    def test_real_dds_rgba_roundtrip(self):
        import main

        with tempfile.TemporaryDirectory() as directory:
            result = main._dds_rgba_selfcheck(directory)
        self.assertTrue(result["ok"], result["detail"])

    def test_dds_rejects_png_masquerade_and_corrupt_output(self):
        import main

        for broken in ("png", "corrupt"):
            def encode(source, destination, fmt, **kwargs):
                if broken == "png":
                    with Image.open(source) as image:
                        image.save(destination, format="PNG")
                else:
                    Path(destination).write_bytes(b"DDS " + bytes(124))
                return destination

            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as directory:
                with patch.object(converter, "convert_file", side_effect=encode):
                    result = main._dds_rgba_selfcheck(directory)
                self.assertFalse(result["ok"], result["detail"])
                if broken == "png":
                    self.assertIn("signature mismatch", result["detail"])

    def test_dds_rejects_wrong_dimensions_colours_and_alpha(self):
        import main
        from src.core import alpha_processor

        for size, pixel in (
            ((16, 24), (32, 160, 255, 255)),
            ((32, 24), (0, 0, 0, 255)),
            ((32, 24), (32, 160, 255, 255)),
        ):
            with self.subTest(size=size, pixel=pixel), tempfile.TemporaryDirectory() as directory:
                with patch.object(alpha_processor, "_load_dds", return_value=Image.new("RGBA", size, pixel)):
                    result = main._dds_rgba_selfcheck(directory)
                self.assertFalse(result["ok"], result["detail"])

    def test_real_generated_svg_is_renderable(self):
        import main

        if not converter._has_vtracer() or not converter.svg_input_available():
            self.skipTest("SVG tracer/renderer unavailable")
        with tempfile.TemporaryDirectory() as directory:
            result = main._svg_vectorization_selfcheck(directory)
        self.assertTrue(result["ok"], result["detail"])

    def test_generated_svg_rejects_unrenderable_empty_and_wrong_content(self):
        import main

        for svg in (
            '<svg><path',
            '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="24"><path/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="24">'
            '<path d="M8 0H32V24H8Z" fill="#20a0ff"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="24">'
            '<path d="M8 0H32V24H8Z" fill="red"/></svg>',
        ):
            def encode(source, destination, fmt):
                Path(destination).write_text(svg, encoding="utf-8")
                return destination

            with self.subTest(svg=svg), tempfile.TemporaryDirectory() as directory:
                with patch.object(converter, "_has_vtracer", return_value=True):
                    with patch.object(converter, "convert_file", side_effect=encode):
                        result = main._svg_vectorization_selfcheck(directory)
                self.assertFalse(result["ok"], result["detail"])

    def test_generated_svg_allows_approximate_colour_and_geometry(self):
        import main

        def encode(source, destination, fmt):
            Path(destination).write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="24">'
                '<path d="M8.5 0H32V24H8.5Z" fill="#28a8f0"/></svg>',
                encoding="utf-8",
            )
            return destination

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(converter, "_has_vtracer", return_value=True):
                with patch.object(converter, "convert_file", side_effect=encode):
                    result = main._svg_vectorization_selfcheck(directory)
        self.assertTrue(result["ok"], result["detail"])

    def test_decoder_failure_is_reported_for_generated_svg(self):
        import main

        def encode(source, destination, fmt):
            Path(destination).write_text("<svg><path/></svg>", encoding="utf-8")
            return destination

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(converter, "_has_vtracer", return_value=True):
                with patch.object(converter, "convert_file", side_effect=encode):
                    with patch.object(converter, "_load_svg", side_effect=ValueError("render failed")):
                        result = main._svg_vectorization_selfcheck(directory)
        self.assertFalse(result["ok"])
        self.assertIn("render failed", result["detail"])


class TestUnattendedValidation(unittest.TestCase):
    def test_validation_payload_can_be_written_without_console(self):
        import main

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            with patch.dict(os.environ, {"ALPHA_FIXER_VALIDATION_JSON_OUT": str(output)}):
                with patch("sys.stdout", None):
                    main._emit_validation_payload("ALPHA_FIXER_RUNTIME_SELFTEST", {"passed": True})
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), {
                "prefix": "ALPHA_FIXER_RUNTIME_SELFTEST", "payload": {"passed": True},
            })

    def test_validation_errors_do_not_open_modal_crash_dialog(self):
        import main
        from PyQt6.QtWidgets import QDialog

        for env in (
            {"ALPHA_FIXER_RUNTIME_SELFTEST": "1"},
            {"ALPHA_FIXER_RUNTIME_CAPABILITY_DUMP": "1"},
            {"ALPHA_FIXER_SMOKE_TEST": "0.5"},
        ):
            with self.subTest(mode=env):
                with patch.dict(os.environ, env), patch.object(QDialog, "exec") as execute:
                    with patch("sys.stderr"):
                        main._show_crash_dialog("Validation failure", "Test", "traceback", "")
                    execute.assert_not_called()

    def test_uncaught_validation_error_exits_event_loop_with_failure(self):
        import main
        from unittest.mock import MagicMock

        app = MagicMock()
        with patch.object(main, "_unattended_validation_errors", []):
            with patch.dict(os.environ, {"ALPHA_FIXER_RUNTIME_SELFTEST": "1"}):
                with patch("PyQt6.QtCore.QCoreApplication.instance", return_value=app):
                    with patch("sys.stderr"), patch.object(main, "_show_crash_dialog") as dialog:
                        main._excepthook(ValueError, ValueError("Validation failed"), None)
                    app.exit.assert_called_once_with(1)
                    dialog.assert_not_called()
                    self.assertIn("Validation failed", main._unattended_validation_errors[0])

    def test_capability_callback_failure_cannot_report_ready(self):
        import main

        with patch.object(main, "_unattended_validation_errors", ["callback failed"]):
            with patch.object(main, "_runtime_capability_summary", return_value={"packaged_bundle_ready": True}):
                with patch.object(main, "_emit_validation_payload") as emit:
                    self.assertEqual(main._emit_runtime_capability_dump(), 1)
                self.assertFalse(emit.call_args.args[1]["packaged_bundle_ready"])
                self.assertEqual(emit.call_args.args[1]["runtime_audit_errors"], ["callback failed"])


class TestSettingsScreenFitting(unittest.TestCase):
    def test_settings_fit_decorated_window_on_small_secondary_screen(self):
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QFont, QShowEvent
        from PyQt6.QtWidgets import QApplication, QScrollArea
        from unittest.mock import MagicMock
        from src.core.settings_manager import SettingsManager
        from src.ui.settings_dialog import SettingsDialog

        app = QApplication.instance() or QApplication(["test"])
        original_font = app.font()
        screen = MagicMock()
        available = QRect(-640, 30, 640, 480)
        screen.availableGeometry.return_value = available
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.core.settings_manager._settings_ini_path",
                       return_value=str(Path(directory) / "settings.ini")):
                manager = SettingsManager()
                try:
                    for point_size in (8, 24):
                        with self.subTest(font=point_size):
                            font = QFont(original_font)
                            font.setPointSize(point_size)
                            app.setFont(font)
                            dialog = SettingsDialog(manager)
                            try:
                                with patch.object(dialog, "screen", return_value=screen):
                                    # Direct dispatch makes callback failures fail this test.
                                    dialog.showEvent(QShowEvent())
                                    dialog.show()
                                    app.processEvents()
                                    app.processEvents()
                                    self.assertTrue(available.contains(dialog.frameGeometry()))
                                    self.assertTrue(dialog.findChildren(QScrollArea))
                            finally:
                                dialog.close()
                                dialog.deleteLater()
                                app.processEvents()
                finally:
                    app.setFont(original_font)


class TestReadOnlyInstallation(unittest.TestCase):
    def test_writable_portable_directory_is_preserved(self):
        from src.core.app_paths import writable_app_directory

        with tempfile.TemporaryDirectory() as directory:
            preferred = Path(directory)
            self.assertEqual(writable_app_directory(preferred), preferred)

    def test_settings_and_logs_fall_back_to_user_storage(self):
        import main
        from src.core.settings_manager import SettingsManager, _settings_ini_path
        from src.core import app_paths

        with tempfile.TemporaryDirectory() as directory:
            install = Path(directory) / "installation"
            install.mkdir()
            user_data = Path(directory) / "user-data"
            with patch.object(main.sys, "frozen", True, create=True):
                with patch.object(main.sys, "executable", str(install / "app.exe")):
                    with patch.object(app_paths, "user_data_directory", return_value=user_data):
                        with patch.object(app_paths.tempfile, "TemporaryFile", side_effect=PermissionError):
                            self.assertEqual(Path(_settings_ini_path()).parent, user_data)
                            self.assertEqual(main._log_dir(), user_data / "logs")
                            manager = SettingsManager()
                            manager.set("font_size", 18)
                            manager.sync()
            self.assertTrue((user_data / "AlphaFixerConverter.ini").is_file())
            self.assertEqual(manager.get("font_size"), 18)


if __name__ == "__main__":
    unittest.main()
