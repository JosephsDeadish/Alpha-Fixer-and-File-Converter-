"""Bounded, non-mutating sprite-sheet slicing and composition helpers."""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

from PIL import Image


MAX_SHEET_PIXELS = 16_777_216
MAX_SHEET_BYTES = 64 * 1024 * 1024
MAX_SPRITE_COUNT = 4096
MAX_SHEET_DIMENSION = 16_384


@dataclass(frozen=True)
class SpriteSheetGrid:
    """A validated row-major rectangular sprite grid."""

    columns: int
    rows: int
    frame_count: int
    sprite_width: int | None = None
    sprite_height: int | None = None

    @property
    def capacity(self) -> int:
        return self.columns * self.rows


def _is_int(value: object) -> bool:
    return type(value) is int


def _validate_limit(name: str, value: int | None, default: int) -> int:
    limit = default if value is None else value
    if not _is_int(limit) or limit <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return limit


def validate_sprite_sheet_grid(
    columns: int,
    rows: int,
    frame_count: int | None = None,
    *,
    sheet_width: int | None = None,
    sheet_height: int | None = None,
    sprite_width: int | None = None,
    sprite_height: int | None = None,
    max_pixels: int | None = None,
    max_bytes: int | None = None,
) -> SpriteSheetGrid:
    """Validate grid dimensions and all optional pixel and byte bounds."""
    pixel_limit = _validate_limit("max_pixels", max_pixels, MAX_SHEET_PIXELS)
    byte_limit = _validate_limit("max_bytes", max_bytes, MAX_SHEET_BYTES)

    if not _is_int(columns) or columns <= 0:
        raise ValueError("columns must be a positive integer")
    if not _is_int(rows) or rows <= 0:
        raise ValueError("rows must be a positive integer")
    if columns > MAX_SHEET_DIMENSION or rows > MAX_SHEET_DIMENSION:
        raise ValueError(f"grid dimensions exceed {MAX_SHEET_DIMENSION}")

    capacity = columns * rows
    if capacity > MAX_SPRITE_COUNT:
        raise ValueError(f"grid cell count exceeds {MAX_SPRITE_COUNT}")
    if frame_count is not None:
        if not _is_int(frame_count) or frame_count <= 0:
            raise ValueError("frame_count must be a positive integer")
        if frame_count > capacity:
            raise ValueError("frame_count exceeds grid capacity")
    else:
        frame_count = capacity
    if frame_count > MAX_SPRITE_COUNT:
        raise ValueError(f"frame_count exceeds {MAX_SPRITE_COUNT}")

    if sheet_width is not None or sheet_height is not None:
        if not _is_int(sheet_width) or not _is_int(sheet_height):
            raise ValueError("sheet_width and sheet_height must be integer dimensions")
        if sheet_width <= 0 or sheet_height <= 0:
            raise ValueError("sheet dimensions must be positive")
        if sheet_width > MAX_SHEET_DIMENSION or sheet_height > MAX_SHEET_DIMENSION:
            raise ValueError(f"sheet dimensions exceed {MAX_SHEET_DIMENSION}")
        if sheet_width * sheet_height > pixel_limit:
            raise ValueError(f"sprite sheet exceeds the {pixel_limit:,}-pixel limit")
        if sheet_width * sheet_height * 4 > byte_limit:
            raise ValueError(f"sprite sheet exceeds the {byte_limit:,}-byte limit")
        if sheet_width % columns or sheet_height % rows:
            raise ValueError("sheet dimensions must be evenly divisible by the grid")
        inferred_sprite_width = sheet_width // columns
        inferred_sprite_height = sheet_height // rows
    else:
        inferred_sprite_width = None
        inferred_sprite_height = None

    if sprite_width is not None or sprite_height is not None:
        if not _is_int(sprite_width) or not _is_int(sprite_height):
            raise ValueError("sprite_width and sprite_height must be integer dimensions")
        if sprite_width <= 0 or sprite_height <= 0:
            raise ValueError("sprite dimensions must be positive")
        if sprite_width > MAX_SHEET_DIMENSION or sprite_height > MAX_SHEET_DIMENSION:
            raise ValueError(f"sprite dimensions exceed {MAX_SHEET_DIMENSION}")
        if sprite_width * sprite_height > pixel_limit:
            raise ValueError(f"a sprite exceeds the {pixel_limit:,}-pixel limit")
        if sheet_width is not None:
            if inferred_sprite_width != sprite_width or inferred_sprite_height != sprite_height:
                raise ValueError("specified sprite dimensions do not match the sheet grid")

    output_width = sprite_width if sprite_width is not None else inferred_sprite_width
    output_height = sprite_height if sprite_height is not None else inferred_sprite_height
    if output_width is not None and output_height is not None:
        sprite_pixels = output_width * output_height
        if sprite_pixels > pixel_limit:
            raise ValueError(f"a sprite exceeds the {pixel_limit:,}-pixel limit")
        estimated_bytes = frame_count * sprite_pixels * 4
        if estimated_bytes > byte_limit:
            raise ValueError(f"sprite frames exceed the {byte_limit:,}-byte allocation limit")

    return SpriteSheetGrid(
        columns=columns,
        rows=rows,
        frame_count=frame_count,
        sprite_width=output_width,
        sprite_height=output_height,
    )


# Concise alias for callers that prefer grid rather than sheet in the name.
validate_grid = validate_sprite_sheet_grid


def _validate_background(background: object) -> tuple[int, int, int, int]:
    if type(background) not in (tuple, list) or len(background) not in (3, 4):
        raise ValueError("background must be an RGB or RGBA tuple")
    values = tuple(background)
    if any(not _is_int(value) or not 0 <= value <= 255 for value in values):
        raise ValueError("background channels must be integers from 0 to 255")
    if len(values) == 3:
        return values[0], values[1], values[2], 255
    return values[0], values[1], values[2], values[3]


def slice_sprite_sheet(
    source: Image.Image,
    columns: int,
    rows: int,
    frame_count: int | None = None,
    *,
    max_pixels: int | None = None,
    max_bytes: int | None = None,
) -> tuple[Image.Image, ...]:
    """Slice a sheet into exact, independent RGBA row-major frame copies."""
    pixel_limit = _validate_limit("max_pixels", max_pixels, MAX_SHEET_PIXELS)
    byte_limit = _validate_limit("max_bytes", max_bytes, MAX_SHEET_BYTES)
    if not isinstance(source, Image.Image):
        raise ValueError("source must be a Pillow image")

    width, height = source.size
    grid = validate_sprite_sheet_grid(
        columns,
        rows,
        frame_count,
        sheet_width=width,
        sheet_height=height,
        max_pixels=pixel_limit,
        max_bytes=byte_limit,
    )

    estimated_bytes = (
        width * height * 4
        + grid.frame_count * (width // columns) * (height // rows) * 4
    )
    if estimated_bytes > byte_limit:
        raise ValueError(f"sprite slicing exceeds the {byte_limit:,}-byte allocation limit")

    snapshot = None
    try:
        snapshot = source if source.mode == "RGBA" else source.convert("RGBA")
    except MemoryError as exc:
        raise MemoryError("sprite-sheet RGBA allocation failed") from exc

    owns_snapshot = snapshot is not source
    frames: list[Image.Image] = []
    try:
        sprite_width = width // columns
        sprite_height = height // rows
        for index in range(grid.frame_count):
            column = index % columns
            row = index // columns
            box = (
                column * sprite_width,
                row * sprite_height,
                (column + 1) * sprite_width,
                (row + 1) * sprite_height,
            )
            frame = None
            try:
                frame = snapshot.crop(box)
                frame.load()
            except MemoryError as exc:
                if frame is not None:
                    frame.close()
                raise MemoryError("sprite-frame allocation failed") from exc
            frames.append(frame)
        return tuple(frames)
    except Exception:
        for frame in frames:
            frame.close()
        raise
    finally:
        if owns_snapshot:
            snapshot.close()


def compose_sprite_sheet(
    frames: Sequence[Image.Image],
    columns: int,
    rows: int,
    frame_count: int | None = None,
    *,
    sprite_size: tuple[int, int] | None = None,
    background: tuple[int, int, int] | tuple[int, int, int, int] = (0, 0, 0, 0),
    max_pixels: int | None = None,
    max_bytes: int | None = None,
) -> Image.Image:
    """Compose frames into a new RGBA sheet, never modifying or retaining sources."""
    pixel_limit = _validate_limit("max_pixels", max_pixels, MAX_SHEET_PIXELS)
    byte_limit = _validate_limit("max_bytes", max_bytes, MAX_SHEET_BYTES)
    if isinstance(frames, (str, bytes)) or not isinstance(frames, Sequence):
        raise ValueError("frames must be a sequence of Pillow images")
    if len(frames) == 0:
        raise ValueError("frames must contain at least one image")
    if len(frames) > MAX_SPRITE_COUNT:
        raise ValueError(f"frame count exceeds {MAX_SPRITE_COUNT}")

    if sprite_size is None:
        first = frames[0]
        if not isinstance(first, Image.Image):
            raise ValueError("every frame must be a Pillow image")
        sprite_width, sprite_height = first.size
    else:
        if (type(sprite_size) is not tuple or len(sprite_size) != 2
                or any(not _is_int(value) for value in sprite_size)):
            raise ValueError("sprite_size must be an (width, height) integer tuple")
        sprite_width, sprite_height = sprite_size

    if frame_count is not None and frame_count != len(frames):
        raise ValueError("frame_count must equal the number of frames")

    grid = validate_sprite_sheet_grid(
        columns,
        rows,
        frame_count if frame_count is not None else len(frames),
        sprite_width=sprite_width,
        sprite_height=sprite_height,
        max_pixels=pixel_limit,
        max_bytes=byte_limit,
    )
    sheet_width = columns * grid.sprite_width
    sheet_height = rows * grid.sprite_height
    if sheet_width > MAX_SHEET_DIMENSION or sheet_height > MAX_SHEET_DIMENSION:
        raise ValueError(f"composed sheet dimensions exceed {MAX_SHEET_DIMENSION}")
    if sheet_width * sheet_height > pixel_limit:
        raise ValueError(f"composed sheet exceeds the {pixel_limit:,}-pixel limit")
    if sheet_width * sheet_height * 4 > byte_limit:
        raise ValueError(f"composed sheet exceeds the {byte_limit:,}-byte limit")

    for frame in frames:
        if not isinstance(frame, Image.Image):
            raise ValueError("every frame must be a Pillow image")
        if frame.size != (sprite_width, sprite_height):
            raise ValueError("all frames must have identical dimensions")

    rgba = _validate_background(background)
    try:
        output = Image.new("RGBA", (sheet_width, sheet_height), rgba)
    except MemoryError as exc:
        raise MemoryError("sprite-sheet composition allocation failed") from exc

    converted: list[Image.Image] = []
    try:
        for index, frame in enumerate(frames):
            if frame.mode == "RGBA":
                rgba_frame = frame
            else:
                try:
                    rgba_frame = frame.convert("RGBA")
                except MemoryError as exc:
                    raise MemoryError("sprite-frame RGBA allocation failed") from exc
                converted.append(rgba_frame)
            column = index % columns
            row = index // columns
            try:
                output.paste(rgba_frame, (column * sprite_width, row * sprite_height))
            except MemoryError as exc:
                raise MemoryError("sprite-sheet composition allocation failed") from exc
        return output
    except Exception:
        output.close()
        raise
    finally:
        for rgba_frame in converted:
            rgba_frame.close()
