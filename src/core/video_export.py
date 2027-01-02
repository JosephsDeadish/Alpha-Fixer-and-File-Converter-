"""Widget-free Video Builder rendering and transactional publication."""
import logging
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile
import time
from fractions import Fraction
from threading import Event, Lock

from PyQt6.QtCore import QThread, pyqtSignal

logger = logging.getLogger(__name__)

_MAX_GIF_FRAME_DURATION_MS = 65_535 * 10


class ExportCanceled(Exception):
    pass


class _IncrementalGifWriter:
    """Write GIF frames as they are rendered instead of retaining the sequence."""

    def __init__(self, path, fps):
        from PIL import GifImagePlugin

        self._duration = max(1, int(round(1000.0 / fps)))
        self._file = open(path, "wb")
        self._frame_count = 0
        self._gif = GifImagePlugin
        self._pending_frame = None
        self._pending_duration = 0

    def append(self, image):
        if self._pending_frame is not None:
            from PIL import ImageChops

            difference = ImageChops.difference(self._pending_frame, image)
            try:
                if difference.getbbox(alpha_only=False) is None:
                    self._pending_duration += self._duration
                    return
            finally:
                difference.close()
            self._write_pending()

        self._pending_frame = image.copy()
        self._pending_duration = self._duration

    def _write_pending(self):
        image, self._pending_frame = self._pending_frame, None
        mode_frame = self._gif._normalize_mode(image)
        frame = mode_frame
        try:
            frame = self._gif._normalize_palette(frame, None, {})
            if self._frame_count == 0:
                header, _ = self._gif.getheader(frame, info={"loop": 0})
                self._file.writelines(header)
            parameters = {
                "disposal": 2,
                "include_color_table": self._frame_count > 0,
            }
            if "transparency" in frame.info:
                parameters["transparency"] = frame.info["transparency"]
            remaining = self._pending_duration
            while remaining > 0:
                duration = min(remaining, _MAX_GIF_FRAME_DURATION_MS)
                self._file.writelines(
                    self._gif.getdata(frame, duration=duration, **parameters)
                )
                self._frame_count += 1
                remaining -= duration
        finally:
            image.close()
            if frame is not mode_frame:
                frame.close()
            if mode_frame is not image:
                mode_frame.close()

    def finish(self):
        if self._pending_frame is not None:
            self._write_pending()
        if self._frame_count == 0:
            raise RuntimeError("Cannot export a GIF with no rendered frames.")
        self._file.write(b";")
        self._file.close()

    def abort(self):
        if self._pending_frame is not None:
            self._pending_frame.close()
            self._pending_frame = None
        if not self._file.closed:
            self._file.close()


class _AnimatedFFmpegWriter:
    """Stream alpha-preserving animated WebP/APNG frames to FFmpeg."""

    def __init__(self, path, fmt, fps, size):
        import imageio_ffmpeg

        if fmt == "webp":
            codec, pixel_format = "libwebp_anim", "bgra"
            output_params = [
                "-loop", "0", "-quality", "90", "-compression_level", "4",
                "-f", "webp",
            ]
        elif fmt == "apng":
            codec, pixel_format = "apng", "rgba"
            output_params = ["-plays", "0", "-f", "apng"]
        else:
            raise ValueError(f"Unsupported animated export format: {fmt}")
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        if not executable:
            raise RuntimeError("FFmpeg is unavailable for animated image export.")
        fps_arg = str(Fraction(float(fps)).limit_denominator())
        self.path = Path(path)
        self.format = fmt
        self.fps = float(fps)
        self.size = tuple(map(int, size))
        self.frame_count = 0
        command = [
            executable, "-y", "-v", "error", "-f", "rawvideo",
            "-vcodec", "rawvideo", "-s", f"{self.size[0]}x{self.size[1]}",
            "-pix_fmt", "rgba", "-r", fps_arg, "-i", "-", "-an",
            "-vcodec", codec, "-pix_fmt", pixel_format,
            *output_params, str(self.path),
        ]
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, bufsize=0,
        )
        try:
            if self._process.stdin is None:
                raise RuntimeError("Could not open FFmpeg's animation input.")
        except BaseException:
            self._process.kill()
            self._process.wait()
            self._process = None
            raise

    def append_data(self, frame):
        if self._process is None or self._process.poll() is not None:
            raise RuntimeError("FFmpeg stopped before all animation frames were written.")
        expected_bytes = self.size[0] * self.size[1] * 4
        if frame.nbytes != expected_bytes:
            raise ValueError("Animated export frame does not match the configured canvas.")
        try:
            remaining = memoryview(frame).cast("B")
            while remaining:
                written = self._process.stdin.write(remaining)
                if not written:
                    raise BrokenPipeError("FFmpeg closed the animation input.")
                remaining = remaining[written:]
        except OSError as exc:
            raise RuntimeError("FFmpeg failed while writing animation frames.") from exc
        self.frame_count += 1

    def close(self):
        process = self._process
        if process is None:
            return
        try:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                returncode = process.wait(timeout=60)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.wait()
                raise TimeoutError("Animated image encoding timed out.") from exc
            if returncode != 0:
                raise RuntimeError(
                    f"FFmpeg {self.format.upper()} encoder exited with status {returncode}."
                )
            self._verify_output()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            self._process = None

    def cancel(self):
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def _verify_output(self):
        if self.frame_count <= 0 or not self.path.is_file() or self.path.stat().st_size <= 0:
            raise RuntimeError(f"FFmpeg produced an empty {self.format.upper()} animation.")
        from PIL import Image

        expected_format = "WEBP" if self.format == "webp" else "PNG"
        try:
            with Image.open(self.path) as image:
                if (image.format != expected_format or image.size != self.size
                        or image.n_frames != self.frame_count
                        or image.info.get("loop") != 0):
                    raise ValueError("Encoded animation metadata did not match the requested output.")
                image.seek(0)
                image.load()
                duration = image.info.get("duration")
                if (not isinstance(duration, (int, float))
                        or abs(float(duration) - 1000.0 / self.fps) > 1.1):
                    raise ValueError("Encoded animation frame timing did not match the requested FPS.")
        except Exception as exc:
            raise RuntimeError(
                f"FFmpeg produced an invalid {self.format.upper()} animation."
            ) from exc


def source_frame_index(clip, output_index):
    start = int(clip["trim_start"])
    base = int(clip["base_active_frames"])
    if clip["clip_type"] == "image" or base <= 0:
        return start
    speed = max(0.1, int(clip["speed_percent"]) / 100.0)
    origin = int(clip.get("mapping_origin", start))
    output_start = int(clip.get("output_start", 0))
    mapped = origin + int((output_index + output_start) * speed)
    return max(start, min(start + base - 1, mapped))


def source_frame_indices(clip):
    """Yield only distinct source indices used by the frozen render mapping."""
    if clip["clip_type"] == "image":
        if int(clip["active_frames"]) > 0:
            yield int(clip["trim_start"])
        return
    previous = None
    for output_index in range(int(clip["active_frames"])):
        index = source_frame_index(clip, output_index)
        if index != previous:
            yield index
            previous = index


def run_mux_process(command, checkpoint):
    """Drain FFmpeg's pipes while allowing cancellation and bounded teardown."""
    checkpoint()
    process = subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.monotonic() + 180
    try:
        while True:
            checkpoint()
            if time.monotonic() >= deadline:
                raise TimeoutError("FFmpeg audio mux timed out.")
            try:
                _, stderr = process.communicate(timeout=0.1)
                return subprocess.CompletedProcess(command, process.returncode, "", stderr)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def mux_mp4_audio(silent_video_path, out_path, clips, output_fps, volume=1.0,
                  checkpoint=lambda: None):
    from src.ui.video_tool import _get_ffmpeg_exe, _build_atempo_filters

    executable = _get_ffmpeg_exe()
    if not executable:
        raise RuntimeError("FFmpeg is unavailable for MP4 audio export.")
    needs_silence = any(int(c["active_frames"]) > 0 and not (
        c["clip_type"] == "video" and c["has_audio"]) for c in clips)

    def build_command(normalize_audio):
        command = [executable, "-y", "-v", "error", "-i", silent_video_path]
        filters, inputs = [], []
        input_index = 1
        silence_index = None
        if needs_silence:
            command.extend(["-f", "lavfi", "-i",
                            "anullsrc=channel_layout=stereo:sample_rate=48000"])
            silence_index = input_index
            input_index += 1
        normalize = [
            "aresample=async=1:first_pts=0:min_hard_comp=0.100",
        ] if normalize_audio else []
        normalize.append(
            "aformat=sample_rates=48000:channel_layouts=stereo:sample_fmts=fltp"
        )
        for index, clip in enumerate(clips):
            if int(clip["active_frames"]) <= 0:
                continue
            duration = float(clip["timeline_seconds"])
            label = f"a{index}"
            if clip["clip_type"] == "video" and clip["has_audio"]:
                command.extend(["-i", str(clip["path"])])
                start = float(clip.get(
                    "audio_start_seconds", int(clip["trim_start"]) / max(0.1, float(clip["clip_fps"])),
                ))
                end = float(clip.get(
                    "audio_end_seconds", (int(clip["trim_end"]) + 1) / max(0.1, float(clip["clip_fps"])),
                ))
                tempo = max(0.01, float(clip.get(
                    "audio_tempo", max(0.001, end - start) / max(0.001, duration),
                )))
                chain = [
                    f"[{input_index}:a]apad=whole_dur={end:.6f}",
                    f"atrim=start={start:.6f}:end={end:.6f}",
                    "asetpts=PTS-STARTPTS", *_build_atempo_filters(tempo), *normalize,
                ]
                input_index += 1
            else:
                chain = [f"[{silence_index}:a]atrim=start=0:end={duration:.6f}",
                         "asetpts=PTS-STARTPTS", *normalize]
            # Audio can end before its video trim. Pad each segment, not just
            # the final mix, so concat cannot pull subsequent clips forward.
            chain.extend([f"apad=whole_dur={duration:.6f}",
                          f"atrim=end={duration:.6f}", "asetpts=PTS-STARTPTS"])
            filters.append(",".join(chain) + f"[{label}]")
            inputs.append(f"[{label}]")
        if not inputs:
            raise RuntimeError("No audio segments were available for MP4 export.")
        filters.append("".join(inputs) + f"concat=n={len(inputs)}:v=0:a=1[a_concat]")
        label = "[a_concat]"
        if abs(volume - 1.0) > 0.0001:
            filters.append(f"{label}volume={max(0.0, volume):.3f}[a_out]")
            label = "[a_out]"
        if normalize_audio:
            filters.append(
                f"{label}aresample=async=1:first_pts=0:min_hard_comp=0.100,"
                "aformat=sample_rates=48000:channel_layouts=stereo:sample_fmts=fltp[a_norm]"
            )
            label = "[a_norm]"
        duration = sum(max(0.0, float(c["timeline_seconds"])) for c in clips
                       if int(c["active_frames"]) > 0)
        if duration > 0:
            filters.append(f"{label}apad=whole_dur={duration:.6f},atrim=end={duration:.6f}[a_final]")
            label = "[a_final]"
        command.extend(["-filter_complex", ";".join(filters), "-map", "0:v:0",
                        "-map", label, "-c:v", "copy", "-c:a", "aac", out_path])
        return command

    first = run_mux_process(build_command(False), checkpoint)
    checkpoint()
    if first.returncode == 0:
        return []
    first_error = first.stderr.strip() or "FFmpeg audio mux failed."
    second = run_mux_process(build_command(True), checkpoint)
    checkpoint()
    if second.returncode == 0:
        return ["audio-mux-retry=normalized", f"audio-mux-first-error={first_error}"]
    error = second.stderr.strip() or "FFmpeg normalized audio mux failed."
    raise RuntimeError(f"{first_error} | normalized retry failed: {error}")


@dataclass(frozen=True)
class VideoExportSettings:
    output: str
    format: str
    fps: float
    canvas_size: tuple[int, int]
    filter: str
    adjustments: dict
    audio: bool
    volume: float
    crop_mode: str = "none"
    rotation: int = 0
    flip_horizontal: bool = False
    flip_vertical: bool = False


class VideoExportWorker(QThread):
    progress = pyqtSignal(int, str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.clips = []
        self.outcome = ""
        self.error = ""
        self.stage = "source snapshot"
        self.notes = []
        self.issue_count = 0
        self.audio_mode = "kept" if settings.audio else "off"
        self.completion_note = ""
        self._cancel = Event()
        self._publish_lock = Lock()
        self._published = False
        self._active_writer = None

    def cancel(self):
        if not self._publish_lock.acquire(blocking=False):
            return False
        try:
            if self._published:
                return False
            self._cancel.set()
            writer = self._active_writer
            if writer is not None and hasattr(writer, "cancel"):
                writer.cancel()
            return True
        finally:
            self._publish_lock.release()

    def checkpoint(self):
        if self._cancel.is_set():
            raise ExportCanceled()

    def run(self):
        from src.ui.video_tool import (
            _apply_adjustments, _apply_filter, _fit_frame_to_canvas,
            _transform_video_frame,
            _audio_source_plan, _audio_source_plan_history_notes, _VideoFrameGetter,
        )
        from src.ui._ui_utils import staged_output_path

        settings = self.settings
        gif_writer = None
        writer = None
        silent_path = None
        staged_path = None
        locked = False
        try:
            self.checkpoint()
            if self.error:
                raise RuntimeError(self.error)
            if settings.format == "mp4":
                self.notes.extend(_audio_source_plan_history_notes(_audio_source_plan(self.clips)))
            with staged_output_path(settings.output) as staged_path:
                render_complete = False
                try:
                    render_path = staged_path
                    if settings.format == "mp4":
                        import imageio
                        import numpy as np
                        if settings.audio:
                            with tempfile.NamedTemporaryFile(
                                prefix="alpha_fixer_video_", suffix=".mp4",
                                dir=str(Path(settings.output).absolute().parent), delete=False,
                            ) as file:
                                silent_path = file.name
                            render_path = silent_path
                        self.stage = "MP4 writer setup"
                        writer = imageio.get_writer(
                            render_path, format="FFMPEG", fps=settings.fps,
                            codec="libx264", pixelformat="yuv420p", macro_block_size=1,
                        )
                    elif settings.format in ("webp", "apng"):
                        import numpy as np

                        writer = _AnimatedFFmpegWriter(
                            staged_path, settings.format, settings.fps,
                            settings.canvas_size,
                        )
                        self._active_writer = writer
                    else:
                        gif_writer = _IncrementalGifWriter(staged_path, settings.fps)
                    total = sum(int(c["active_frames"]) for c in self.clips)
                    index = 0
                    self.stage = "frame rendering"
                    for clip in self.clips:
                        for offset in range(int(clip["active_frames"])):
                            self.checkpoint()
                            self.progress.emit(index, f"Rendering… frame {index + 1} / {total}")
                            source = adjusted = filtered = transformed = framed = rgb = None
                            try:
                                source = clip["frame_getter"](source_frame_index(clip, offset))
                                adjusted = _apply_adjustments(source, **settings.adjustments)
                                filtered = _apply_filter(adjusted, settings.filter)
                                transformed = _transform_video_frame(
                                    filtered, settings.crop_mode, settings.rotation,
                                    settings.flip_horizontal, settings.flip_vertical,
                                )
                                framed = _fit_frame_to_canvas(transformed, settings.canvas_size, settings.format)
                                self.checkpoint()
                                if settings.format == "gif":
                                    gif_writer.append(framed)
                                else:
                                    if settings.format == "mp4":
                                        rgb = framed.convert("RGB")
                                    else:
                                        rgb = framed.convert("RGBA")
                                    output_frame = np.array(rgb)
                                    writer.append_data(output_frame)
                                self.checkpoint()
                            finally:
                                seen = set()
                                for image in (rgb, framed, transformed, filtered, adjusted, source):
                                    if image is not None and id(image) not in seen:
                                        seen.add(id(image))
                                        image.close()
                            index += 1
                        # Do not retain one decoder and frame cache per finished
                        # clip throughout a long multi-clip export.
                        if isinstance(clip["frame_getter"], _VideoFrameGetter):
                            clip["frame_getter"]._close_reader()
                    if settings.format == "gif":
                        self.stage = "GIF assembly"
                        self.progress.emit(total, "Saving GIF… Cancel will discard the encoded result.")
                        gif_writer.finish()
                        gif_writer = None
                    render_complete = True
                finally:
                    # Windows cannot remove an FFmpeg stage while its writer
                    # holds the output open. Close before the staging context
                    # unwinds, without replacing an existing render failure.
                    if writer is not None:
                        closing_writer, writer = writer, None
                        if render_complete and settings.format == "mp4":
                            self.stage = "MP4 finalization"
                            self.progress.emit(
                                total, "Finalizing MP4… Cancel will discard the encoded result.",
                            )
                        elif render_complete:
                            self.stage = f"{settings.format.upper()} finalization"
                            self.progress.emit(
                                total,
                                f"Finalizing {settings.format.upper()}… Cancel will discard the encoded result.",
                            )
                        try:
                            closing_writer.close()
                        except Exception:
                            if render_complete:
                                raise
                        finally:
                            if self._active_writer is closing_writer:
                                self._active_writer = None
                self.checkpoint()
                if settings.format == "mp4" and settings.audio:
                    self.stage = "audio muxing"
                    self.progress.emit(total, "Mixing source audio into MP4…")
                    try:
                        self.notes.extend(mux_mp4_audio(
                            silent_path, staged_path, self.clips, settings.fps,
                            settings.volume, self.checkpoint,
                        ) or [])
                        if "audio-mux-retry=normalized" in self.notes:
                            self.completion_note = "Saved after retrying MP4 audio muxing with normalized stereo/48 kHz audio."
                    except ExportCanceled:
                        raise
                    except Exception as exc:
                        self.checkpoint()
                        if not Path(silent_path).is_file() or Path(silent_path).stat().st_size <= 0:
                            raise
                        Path(silent_path).replace(staged_path)
                        self.issue_count = 1
                        self.audio_mode = "off (mux failed)"
                        self.notes.extend(["audio-mux-fallback=silent", f"audio-mux-error={exc}"])
                        self.completion_note = "Saved as a silent MP4 because source-audio muxing failed after video rendering."
                self.checkpoint()
                self.stage = "publication"
                self._publish_lock.acquire()
                locked = True
                self.checkpoint()
            self._published = True
            self.outcome = "success"
        except ExportCanceled:
            self.outcome = "canceled"
        except Exception as exc:
            self.outcome = "canceled" if self._cancel.is_set() else "error"
            self.error = str(exc)
        finally:
            if locked:
                self._publish_lock.release()
            if gif_writer is not None:
                gif_writer.abort()
            if staged_path is not None:
                try:
                    Path(staged_path).unlink(missing_ok=True)
                except OSError:
                    logger.warning("Video export cleanup could not remove staged temp file: %s", staged_path, exc_info=True)
            if silent_path is not None:
                try:
                    Path(silent_path).unlink(missing_ok=True)
                except OSError:
                    logger.warning("Video export cleanup could not remove silent temp file: %s", silent_path, exc_info=True)
            for clip in self.clips:
                try:
                    clip["frame_getter"]._close_reader()
                except Exception:
                    logger.warning(
                        "Video export cleanup could not close frame reader for %s",
                        clip.get("path", "<unknown>"),
                        exc_info=True,
                    )


class VideoFrameExtractionWorker(QThread):
    """Incrementally write one PNG or a trimmed clip's PNG frame sequence."""

    progress = pyqtSignal(int, int)

    def __init__(self, getter, indices, output, *, sequence=False, stem="frame",
                 adjustments=None, filter_name="none", crop_mode="none",
                 rotation=0, flip_horizontal=False, flip_vertical=False,
                 owns_getter=False, parent=None):
        super().__init__(parent)
        self.getter = getter
        self.indices = indices
        self.output = Path(output)
        self.sequence = bool(sequence)
        self.stem = stem
        self.adjustments = dict(adjustments or {})
        self.filter_name = filter_name
        self.crop_mode = crop_mode
        self.rotation = int(rotation)
        self.flip_horizontal = bool(flip_horizontal)
        self.flip_vertical = bool(flip_vertical)
        self.owns_getter = bool(owns_getter)
        self.error = ""
        self.canceled = Event()

    def cancel(self):
        self.canceled.set()

    def _target(self, ordinal):
        if not self.sequence:
            return self.output
        return self.output / f"{self.stem}_{ordinal:06d}.png"

    def run(self):
        from src.ui.video_tool import (
            _apply_adjustments, _apply_filter, _transform_video_frame,
        )

        total = len(self.indices)
        staged = []
        published = []
        failures = []
        try:
            if not self.sequence and self.output.exists():
                raise FileExistsError(f"Refusing to overwrite {self.output}")
            if self.sequence:
                for ordinal in range(1, total + 1):
                    if self._target(ordinal).exists():
                        raise FileExistsError(f"Refusing to overwrite {self._target(ordinal)}")
            for ordinal, source_index in enumerate(self.indices, 1):
                if self.canceled.is_set():
                    return
                source = adjusted = filtered = transformed = None
                target = self._target(ordinal)
                descriptor, stage_name = tempfile.mkstemp(
                    prefix=".video-extract-", suffix=".stage", dir=str(target.parent),
                )
                staging = Path(stage_name)
                staged.append((staging, target))
                try:
                    source = self.getter(int(source_index))
                    adjusted = _apply_adjustments(source, **self.adjustments)
                    filtered = _apply_filter(adjusted, self.filter_name)
                    transformed = _transform_video_frame(
                        filtered, self.crop_mode, self.rotation,
                        self.flip_horizontal, self.flip_vertical,
                    )
                    with os.fdopen(descriptor, "wb") as stream:
                        descriptor = None
                        transformed.save(stream, format="PNG")
                finally:
                    if descriptor is not None:
                        os.close(descriptor)
                    for image in (transformed, filtered, adjusted, source):
                        if image is not None:
                            image.close()
                self.progress.emit(ordinal, total)
            if self.canceled.is_set():
                return
            for staging, target in staged:
                if self.canceled.is_set():
                    raise InterruptedError("Extraction canceled before publication.")
                # A hard link publishes atomically and fails rather than replacing
                # a target created after the initial collision check.
                os.link(staging, target)
                stat = staging.stat()
                published.append((target, stat.st_dev, stat.st_ino))
            for staging, _target in staged:
                staging.unlink()
            staged.clear()
        except Exception as exc:
            if not (isinstance(exc, InterruptedError) and self.canceled.is_set()):
                self.error = str(exc) or type(exc).__name__
        finally:
            for target, device, inode in published if self.error or self.canceled.is_set() else ():
                try:
                    stat = target.stat()
                    if (stat.st_dev, stat.st_ino) == (device, inode):
                        target.unlink()
                    else:
                        failures.append(f"left changed destination untouched: {target}")
                except OSError as exc:
                    failures.append(f"could not remove {target}: {exc}")
            for staging, _target in staged:
                try:
                    staging.unlink(missing_ok=True)
                except OSError as exc:
                    failures.append(f"could not remove staged file {staging}: {exc}")
            if failures:
                cleanup = "Cleanup errors: " + "; ".join(failures)
                self.error = f"{self.error}; {cleanup}" if self.error else cleanup
            if self.owns_getter:
                close = getattr(self.getter, "_close_reader", None)
                if callable(close):
                    try:
                        close()
                    except Exception as exc:
                        note = f"Cleanup error: could not close extracted media reader: {exc}"
                        self.error = f"{self.error}; {note}" if self.error else note
