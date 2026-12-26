"""Widget-free animation encoding with cooperative, transactional cancellation."""
from dataclasses import dataclass
from threading import Event, Lock

from PIL import Image, ImageChops
from PyQt6.QtCore import QThread, pyqtSignal


SINGLE_PLAY = -1


@dataclass(frozen=True)
class GifExportSettings:
    output: str
    max_width: int
    max_height: int
    delay: int
    loop: int  # SINGLE_PLAY, 0 for infinite, or the number of additional repeats
    optimize: bool
    output_format: str = "GIF"


class _ExportCanceled(Exception):
    pass


_GIF_TRANSPARENCY_INDEX = 255
_GIF_ALPHA_THRESHOLD = 128


def _has_gif_transparency(frame: Image.Image) -> bool:
    rgba = frame if frame.mode == "RGBA" else frame.convert("RGBA")
    owns_rgba = rgba is not frame
    alpha = transparent = None
    try:
        alpha = rgba.getchannel("A")
        transparent = alpha.point(
            lambda value: 255 if value < _GIF_ALPHA_THRESHOLD else 0
        )
        return transparent.getbbox() is not None
    finally:
        if transparent is not None:
            transparent.close()
        if alpha is not None:
            alpha.close()
        if owns_rgba:
            rgba.close()


def _quantize_gif_frame(frame: Image.Image, *, reserve_transparency: bool) -> Image.Image:
    rgba = frame if frame.mode == "RGBA" else frame.convert("RGBA")
    owns_rgba = rgba is not frame
    alpha = rgba.getchannel("A")
    transparent = alpha.point(
        lambda value: 255 if value < _GIF_ALPHA_THRESHOLD else 0
    )
    rgb = rgba.convert("RGB")
    indexed = None
    try:
        if reserve_transparency:
            rgb.paste((0, 0, 0), mask=transparent)
        indexed = rgb.quantize(
            colors=255 if reserve_transparency else 256,
            method=Image.Quantize.FASTOCTREE,
            dither=0,
        )
        if reserve_transparency:
            indexed.paste(_GIF_TRANSPARENCY_INDEX, mask=transparent)
            indexed.info["transparency"] = _GIF_TRANSPARENCY_INDEX
        result = indexed
        indexed = None
        return result
    finally:
        if owns_rgba:
            rgba.close()
        alpha.close()
        transparent.close()
        rgb.close()
        if indexed is not None:
            indexed.close()


class GifExportWorker(QThread):
    progress = pyqtSignal(int, str)

    def __init__(self, settings: GifExportSettings, parent=None):
        super().__init__(parent)
        self.settings = settings
        # Assigned once, before start(); the worker owns these image copies.
        self.frames = ()
        self.outcome = ""
        self.error = ""
        self._cancel = Event()
        self._publish_lock = Lock()
        self._published = False

    def cancel(self) -> bool:
        # Serialize the cancellation decision with the short atomic publish,
        # never with frame preparation or Pillow's uninterruptible save().
        # If publication already owns the lock, it is too late to cancel.
        # Do not block the GUI even on a slow destination filesystem.
        if not self._publish_lock.acquire(blocking=False):
            return False
        try:
            if self._published:
                return False
            self._cancel.set()
            return True
        finally:
            self._publish_lock.release()

    def _checkpoint(self):
        if self._cancel.is_set():
            raise _ExportCanceled()

    def run(self):
        prepared = []
        durations = []
        settings = self.settings
        try:
            output_format = settings.output_format.upper()
            if output_format not in {"GIF", "WEBP", "APNG"}:
                raise ValueError(f"Unsupported animation format: {settings.output_format}")
            if settings.loop < SINGLE_PLAY:
                raise ValueError(f"{output_format} loop count is out of range")
            if output_format != "GIF":
                if len(self.frames) < 2:
                    raise ValueError(f"{output_format} animation requires at least two frames")
                # GIF's loop field counts repeats; the other formats count plays.
                max_loop = 65534 if output_format == "WEBP" else 4294967294
                if settings.loop > max_loop:
                    raise ValueError(f"{output_format} loop count is out of range")
            has_transparency = False
            if output_format == "GIF":
                for source, _ in self.frames:
                    self._checkpoint()
                    if _has_gif_transparency(source):
                        has_transparency = True
                        break
            for index, (source, delay) in enumerate(self.frames):
                self._checkpoint()
                self.progress.emit(index, f"Building {output_format}… frame {index + 1} / {len(self.frames)}")
                frame = source.copy()
                try:
                    if settings.max_width > 0 or settings.max_height > 0:
                        frame.thumbnail(
                            (settings.max_width or 99999, settings.max_height or 99999),
                            Image.Resampling.LANCZOS,
                        )
                    self._checkpoint()
                    if output_format == "GIF":
                        prepared.append(
                            _quantize_gif_frame(
                                frame,
                                reserve_transparency=has_transparency,
                            )
                        )
                    else:
                        if prepared and frame.size != prepared[0].size:
                            raise ValueError(f"{output_format} frames must have matching dimensions after resizing")
                        prepared.append(frame.convert("RGBA"))
                finally:
                    frame.close()
                durations.append(delay)
                self._checkpoint()
            self._checkpoint()
            self.progress.emit(len(self.frames), f"Saving {output_format}… Cancel will discard the result after encoding finishes.")
            from src.ui._ui_utils import staged_output_path
            # Hold the publish lock only across context exit (os.replace).
            # Raising inside the context removes the stage without publishing.
            locked = False
            try:
                with staged_output_path(settings.output) as staged_path:
                    self._checkpoint()
                    transparency_options = {}
                    if has_transparency:
                        transparency_options = {
                            "transparency": _GIF_TRANSPARENCY_INDEX,
                            "background": _GIF_TRANSPARENCY_INDEX,
                            "disposal": [2] * len(prepared),
                        }
                    if output_format == "GIF":
                        loop_options = {} if settings.loop == SINGLE_PLAY else {"loop": settings.loop}
                        prepared[0].save(
                            staged_path, format="GIF", save_all=True,
                            append_images=prepared[1:],
                            duration=durations if len(prepared) > 1 else durations[0],
                            optimize=settings.optimize, **loop_options,
                            **transparency_options,
                        )
                    else:
                        loop = 1 if settings.loop == SINGLE_PLAY else (
                            settings.loop + 1 if settings.loop else 0
                        )
                        options = {"lossless": True} if output_format == "WEBP" else {
                            "disposal": 0, "blend": 0,
                        }
                        prepared[0].save(
                            staged_path, format="WEBP" if output_format == "WEBP" else "PNG",
                            save_all=True, append_images=prepared[1:],
                            duration=durations, loop=loop, **options,
                        )
                        self._checkpoint()
                        self._validate_animation(staged_path, output_format, prepared, durations, loop)
                    self._publish_lock.acquire()
                    locked = True
                    self._checkpoint()
                self._published = True
            finally:
                if locked:
                    self._publish_lock.release()
            self.outcome = "success"
        except _ExportCanceled:
            self.outcome = "canceled"
        except Exception as exc:
            self.outcome = "canceled" if self._cancel.is_set() else "error"
            self.error = str(exc)
        finally:
            for frame in prepared:
                frame.close()
            for frame, _ in self.frames:
                frame.close()
            self.frames = ()

    def _validate_animation(self, path, output_format, frames, durations, loop):
        # Encoders may silently merge frames, alter timing, or composite alpha.
        with Image.open(path) as result:
            if getattr(result, "n_frames", 1) != len(durations):
                raise ValueError(f"{output_format} encoder cannot preserve all animation frames")
            if result.info.get("loop") != loop:
                raise ValueError(f"{output_format} encoder cannot preserve the loop count")
            for index, duration in enumerate(durations):
                self._checkpoint()
                result.seek(index)
                result.load()
                actual = result.info.get("duration")
                if actual is None or abs(actual - duration) > 0.001:
                    raise ValueError(f"{output_format} encoder cannot preserve frame delays")
                with result.convert("RGBA") as decoded:
                    with (
                        decoded.getchannel("A") as actual_alpha,
                        frames[index].getchannel("A") as expected_alpha,
                    ):
                        with ImageChops.difference(actual_alpha, expected_alpha) as difference:
                            if difference.getbbox():
                                raise ValueError(f"{output_format} encoder cannot preserve frame alpha")
                        with expected_alpha.point(lambda value: 255 if value else 0) as visible:
                            for channel in ("R", "G", "B"):
                                with (
                                    decoded.getchannel(channel) as actual_channel,
                                    frames[index].getchannel(channel) as expected_channel,
                                ):
                                    with ImageChops.difference(actual_channel, expected_channel) as difference:
                                        with ImageChops.multiply(difference, visible) as visible_difference:
                                            if visible_difference.getbbox():
                                                raise ValueError(f"{output_format} encoder cannot preserve frame colors")
