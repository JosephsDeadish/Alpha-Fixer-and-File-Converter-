"""
Alpha channel processor.

Readable formats: PNG, JPEG, BMP, TIFF, GIF, WEBP, TGA, ICO, DDS, PBM, PGM,
                  PNM, PPM, PCX, AVIF, QOI, SVG, SVGZ, JPEG2000, XNB, TIM.
Writable formats: PNG, JPEG, BMP, TIFF, GIF, WEBP, TGA, ICO, DDS, PBM, PGM,
                  PNM, PPM, PCX, AVIF, QOI, SVG, JPEG2000, XNB, TIM.
"""
import os
import io
import logging
import shutil
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageChops, ImageOps

from .presets import AlphaPreset

logger = logging.getLogger(__name__)

# Formats that natively support an alpha channel
ALPHA_FORMATS = {".png", ".webp", ".tga", ".tiff", ".tif", ".dds", ".gif", ".ico"}

# Formats that need conversion to RGBA before processing
CONVERT_TO_RGBA = {".jpg", ".jpeg", ".jfif", ".jpe", ".bmp", ".pbm", ".pgm", ".pnm", ".ppm"}

SUPPORTED_READ = {
    ".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif",
    ".gif", ".webp", ".tga", ".ico", ".dds",
    ".pbm", ".pgm", ".pnm", ".ppm", ".pcx", ".avif", ".qoi", ".svg", ".svgz", ".jp2", ".j2k", ".j2c",
    ".jfif", ".jpe",
    ".xnb", ".tim",
}

SUPPORTED_WRITE = SUPPORTED_READ - {".svgz"}


def compose_alpha_channels(
    original: Image.Image,
    replacement: Image.Image,
    *,
    mode: str = "original",
    reference: Optional[Image.Image] = None,
) -> Image.Image:
    """Return a detached 8-bit alpha channel without modifying its inputs."""
    if mode not in ("original", "replacement", "combined", "reference"):
        raise ValueError("Invalid alpha composition mode")
    if (not isinstance(original, Image.Image) or original.mode != "L"
            or not isinstance(replacement, Image.Image) or replacement.mode != "L"
            or original.size != replacement.size):
        raise ValueError("Alpha channels must be same-sized 8-bit images")
    if mode == "reference":
        if (not isinstance(reference, Image.Image) or reference.mode != "L"
                or reference.size != original.size):
            raise ValueError("Reference alpha must be a same-sized 8-bit image")
        return reference.copy()
    if mode == "combined":
        return ImageChops.multiply(original, replacement)
    return (original if mode == "original" else replacement).copy()


def apply_channel_operation(
    image: Image.Image,
    source_channel: str,
    target_channel: str,
    *,
    operation: str = "copy",
    reference: Optional[Image.Image] = None,
) -> Image.Image:
    """Copy a channel into another channel, or swap two channels."""
    channels = ("R", "G", "B", "A")
    if (not isinstance(image, Image.Image) or source_channel not in channels
            or target_channel not in channels or operation not in ("copy", "swap")):
        raise ValueError("Invalid channel operation")
    if operation == "swap" and (reference is not None or source_channel == target_channel):
        raise ValueError("Channel swaps need two different channels from the image")
    if reference is not None and not isinstance(reference, Image.Image):
        raise ValueError("Reference channel source must be an image")

    rgba = image.convert("RGBA")
    output_channels = list(rgba.split())
    source_image = reference.convert("RGBA") if reference is not None else rgba
    try:
        source = source_image.getchannel(source_channel)
        if source.size != rgba.size:
            resized = source.resize(rgba.size, Image.Resampling.BILINEAR)
            source.close()
            source = resized
        target_index = channels.index(target_channel)
        if operation == "swap":
            source_index = channels.index(source_channel)
            output_channels[source_index], output_channels[target_index] = (
                output_channels[target_index], output_channels[source_index]
            )
        else:
            output_channels[target_index].close()
            output_channels[target_index] = source
            source = None
        result = Image.merge("RGBA", output_channels)
    finally:
        if source is not None:
            source.close()
        if source_image is not rgba:
            source_image.close()
        rgba.close()
        for channel in output_channels:
            channel.close()
    return result


def cleanup_transparent_edges(
    image: Image.Image,
    *,
    radius: int = 4,
    alpha_threshold: int = 0,
) -> Image.Image:
    """Extend nearby visible RGB into transparent pixels without changing alpha."""
    if (not isinstance(image, Image.Image) or type(radius) is not int
            or not 1 <= radius <= 64 or type(alpha_threshold) is not int
            or not 0 <= alpha_threshold <= 254):
        raise ValueError("Invalid transparent-edge cleanup settings")

    rgba = image.convert("RGBA")
    pixels = np.asarray(rgba, dtype=np.uint8).copy()
    alpha = pixels[:, :, 3]
    filled = alpha > alpha_threshold
    if not np.any(filled):
        return rgba

    colors = pixels[:, :, :3].astype(np.uint32)
    height, width = alpha.shape
    for _ in range(radius):
        padded_colors = np.pad(colors, ((1, 1), (1, 1), (0, 0)), mode="edge")
        padded_filled = np.pad(filled, ((1, 1), (1, 1)), mode="constant")
        totals = np.zeros_like(colors, dtype=np.uint32)
        counts = np.zeros((height, width), dtype=np.uint8)
        for dy in range(3):
            for dx in range(3):
                if dy == 1 and dx == 1:
                    continue
                neighbor_valid = padded_filled[dy:dy + height, dx:dx + width]
                totals += padded_colors[dy:dy + height, dx:dx + width] * neighbor_valid[:, :, None]
                counts += neighbor_valid
        extend = (~filled) & (counts > 0)
        if not np.any(extend):
            break
        colors[extend] = (
            totals[extend] + counts[extend, None] // 2
        ) // counts[extend, None]
        filled[extend] = True

    pixels[:, :, :3] = colors.astype(np.uint8)
    result = Image.fromarray(pixels, "RGBA")
    rgba.close()
    return result


def prepare_reference_alpha(
    image: Image.Image,
    size: tuple[int, int],
    *,
    resampling: str = "nearest",
    placement: str = "fit",
    offset: tuple[int, int] = (0, 0),
) -> Image.Image:
    """Extract, resize, and place a reference image's alpha channel."""
    if (not isinstance(image, Image.Image) or type(size) is not tuple or len(size) != 2
            or any(type(value) is not int or value < 1 for value in size)
            or resampling not in ("nearest", "smooth")
            or placement not in ("fit", "fill", "stretch", "native")
            or type(offset) is not tuple or len(offset) != 2
            or any(type(value) is not int for value in offset)):
        raise ValueError("Invalid reference alpha image or dimensions")
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        try:
            alpha = rgba.getchannel("A")
        finally:
            rgba.close()
    else:
        alpha = image.convert("L")
    try:
        method = Image.Resampling.NEAREST if resampling == "nearest" else Image.Resampling.LANCZOS
        if placement == "stretch":
            fitted = alpha.resize(size, method)
            origin = (0, 0)
        elif placement == "native":
            fitted = alpha.copy()
            origin = (0, 0)
        elif placement == "fit":
            fitted = ImageOps.contain(alpha, size, method=method)
            origin = ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2)
        else:
            fitted = ImageOps.cover(alpha, size, method=method)
            origin = (0, 0)
        try:
            canvas = Image.new("L", size, 0)
            canvas.paste(fitted, (
                origin[0] + offset[0], origin[1] + offset[1],
            ))
            return canvas
        finally:
            fitted.close()
    finally:
        alpha.close()


def plan_alpha_folder_transfer(
    original_root: str | os.PathLike,
    replacement_root: str | os.PathLike,
):
    """Plan exact-stem original/replacement pairs, reporting unresolved ambiguity."""
    original_root = Path(original_root).resolve()
    replacement_root = Path(replacement_root).resolve()
    if not original_root.is_dir() or not replacement_root.is_dir():
        raise ValueError("Choose existing original and replacement folders.")
    if (
        original_root == replacement_root
        or original_root in replacement_root.parents
        or replacement_root in original_root.parents
    ):
        raise ValueError("Original and replacement folders must be separate and non-overlapping.")

    def images(root):
        result = []
        for path in root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in SUPPORTED_READ:
                continue
            result.append(path)
            if len(result) > 20_000:
                raise ValueError("Folder transfer is limited to 20,000 images per folder.")
        return sorted(result)

    originals = images(original_root)
    replacements = images(replacement_root)
    by_relative = {}
    by_name = {}
    for path in originals:
        relative_stem = path.relative_to(original_root).with_suffix("").as_posix()
        by_relative.setdefault(relative_stem, []).append(path)
        by_name.setdefault(path.stem, []).append(path)

    pairs = []
    ambiguous = []
    unmatched = []
    output_keys = set()
    for replacement in replacements:
        relative = replacement.relative_to(replacement_root)
        key = relative.with_suffix("").as_posix()
        candidates = by_relative.get(key) or by_name.get(replacement.stem, [])
        candidates = sorted(candidates)
        if len(candidates) > 1:
            ambiguous.append((replacement, candidates))
            continue
        if not candidates:
            unmatched.append(replacement)
            continue
        output_relative = relative.with_suffix(".png")
        output_key = output_relative.as_posix().casefold()
        if output_key in output_keys:
            ambiguous.append((replacement, [p for _r, p in pairs]))
            continue
        output_keys.add(output_key)
        pairs.append((candidates[0], replacement, output_relative))
    return original_root, replacement_root, pairs, ambiguous, unmatched


def transfer_alpha_folders(
    original_root: str | os.PathLike,
    replacement_root: str | os.PathLike,
    output_root: str | os.PathLike,
) -> list[Path]:
    """Copy exact original alpha channels onto replacement RGB in a new PNG tree."""
    original_root, replacement_root, pairs, ambiguous, unmatched = (
        plan_alpha_folder_transfer(original_root, replacement_root)
    )
    if ambiguous:
        raise ValueError("Ambiguous exact-filename matches must be reviewed before transfer.")
    if not pairs:
        raise ValueError("No exact filename matches were found.")
    output_root = Path(output_root).absolute()
    if output_root.exists():
        raise ValueError("Output folder must not already exist; choose a new folder.")
    for source_root in (original_root, replacement_root):
        try:
            output_root.resolve().relative_to(source_root)
        except ValueError:
            continue
        raise ValueError("Output folder cannot be inside an input folder.")
    output_root.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(
        prefix=f".{output_root.name}.alpha-transfer-", dir=output_root.parent
    ))
    try:
        staged_paths = []
        for original_path, replacement_path, relative_output in pairs:
            with load_image(str(original_path), pixel_limit=64_000_000) as original:
                with load_image(str(replacement_path), pixel_limit=64_000_000) as replacement:
                    original_alpha = original.getchannel("A")
                    try:
                        with prepare_reference_alpha(
                            original_alpha, replacement.size, resampling="nearest",
                            placement="fit",
                        ) as fitted_alpha:
                            transferred = replacement.convert("RGBA")
                            try:
                                transferred.putalpha(fitted_alpha)
                                destination = staging / relative_output
                                destination.parent.mkdir(parents=True, exist_ok=True)
                                transferred.save(destination, format="PNG")
                            finally:
                                transferred.close()
                    finally:
                        original_alpha.close()
            staged_paths.append(output_root / relative_output)
        os.replace(staging, output_root)
        return staged_paths
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


@lru_cache(maxsize=1)
def _has_wand() -> bool:
    try:
        from wand.image import Image as WandImage
        with WandImage(width=1, height=1) as probe:
            probe.format = "png"
            probe.make_blob()
        return True
    except ImportError:
        return False
    except Exception as exc:
        logger.warning("ImageMagick/wand runtime unavailable: %s", exc)
        return False


def _load_dds_via_wand(path: str) -> Image.Image:
    from wand.image import Image as WandImage

    with WandImage(filename=path) as wimg:
        wimg.format = "png"
        blob = wimg.make_blob()
    with io.BytesIO(blob) as buffer:
        _tmp = Image.open(buffer)
        try:
            return _tmp.convert("RGBA")
        finally:
            _tmp.close()


def _try_load_dds_via_wand(path: str, *, context: str = "") -> Optional[Image.Image]:
    if not _has_wand():
        return None
    try:
        return _load_dds_via_wand(path)
    except MemoryError:
        raise
    except Exception as exc:
        if context:
            logger.warning("Wand failed to load DDS %s after %s: %s", path, context, exc)
        else:
            logger.warning("Wand failed to load DDS %s: %s", path, exc)
        return None


_DXGI_TYPELESS_BC_FORMATS = {
    70: "BC1",
    73: "BC2",
    76: "BC3",
}


def _reject_typeless_bc_format(dxgi_format: int) -> None:
    format_name = _DXGI_TYPELESS_BC_FORMATS.get(dxgi_format)
    if format_name:
        raise ValueError(
            f"Unsupported typeless DDS format {format_name} (DXGI={dxgi_format}); "
            "choose a typed UNORM or UNORM_SRGB format."
        )


# ---------------------------------------------------------------------------
# DDS helpers (via Wand / ImageMagick)
# ---------------------------------------------------------------------------

_DDS_ARRAY_MAX_LAYERS = 2048
_DDS_ARRAY_MAX_PIXELS = 16_777_216


def _read_dds_header(path: str) -> bytes:
    with open(path, "rb") as stream:
        return stream.read(148)


def _load_dds(path: str, *, array_layer: Optional[int] = None) -> Image.Image:
    """Load a DDS file, returning an RGBA PIL Image."""
    if array_layer is not None and (
        isinstance(array_layer, bool) or not isinstance(array_layer, int) or array_layer < 0
    ):
        raise ValueError("DDS array layer must be a non-negative integer.")
    header = _read_dds_header(path)
    if len(header) >= 128 and header[:4] == b"DDS " and header[84:88] == b"DX10":
        if len(header) < 148:
            raise ValueError("DDS DX10 header truncated")
        array_size = int.from_bytes(header[140:144], "little")
        if array_size == 0:
            raise ValueError("Invalid DDS DX10 array size (must be at least 1).")
        if array_size > 1:
            if array_layer is None:
                raise ValueError(
                    f"DDS contains {array_size} DX10 array layers. "
                    "Choose a layer in the converter's DDS array-layer control."
                )
            return _load_dds_raw(path, array_layer=array_layer)
        if array_layer not in (None, 0):
            raise ValueError("DDS array layer 0 is the only layer in this file.")
    elif array_layer not in (None, 0):
        raise ValueError("DDS array layer 0 is the only layer in this file.")

    pillow_detail = ""
    try:
        _tmp = Image.open(path)
        try:
            _tmp.load()
            return _tmp.convert("RGBA")
        finally:
            _tmp.close()
    except MemoryError:
        raise
    except Exception as exc:
        pillow_detail = str(exc)
        logger.warning("Pillow failed to load DDS %s: %s", path, exc)
    wand_img = _try_load_dds_via_wand(path)
    if wand_img is not None:
        return wand_img
    # Fallback: minimal DDS reader using raw BGRA or RGBA data
    try:
        return _load_dds_raw(path)
    except MemoryError:
        raise
    except Exception as exc:
        if pillow_detail and pillow_detail.lower() not in str(exc).lower():
            raise ValueError(
                f"{exc}; Pillow DDS decoder: {pillow_detail}"
            ) from exc
        raise


def _load_dds_raw(path: str, *, array_layer: Optional[int] = None) -> Image.Image:
    """DDS reader supporting uncompressed (BGRA/BGR) and compressed DXT1/3/5,
    BC4/BC5/ATI1/ATI2 surfaces, with optional Wand fallback for BC6H/BC7 and
    unsupported complex DX10 surfaces."""
    with open(path, "rb") as f:
        data = f.read(148)
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
    if len(data) < 128 or data[:4] != b"DDS ":
        raise ValueError("Not a valid DDS file")
    height = int.from_bytes(data[12:16], "little")
    width = int.from_bytes(data[16:20], "little")
    depth = int.from_bytes(data[24:28], "little")
    mipmap_count = int.from_bytes(data[28:32], "little")
    # Pixel format structure at offset 76
    pf_flags = int.from_bytes(data[80:84], "little")
    pf_fourcc = data[84:88]
    bits = int.from_bytes(data[88:92], "little")
    r_mask = int.from_bytes(data[92:96], "little")
    g_mask = int.from_bytes(data[96:100], "little")
    b_mask = int.from_bytes(data[100:104], "little")
    a_mask = int.from_bytes(data[104:108], "little")
    caps2 = int.from_bytes(data[112:116], "little")
    legacy_cubemap = bool(caps2 & 0x00000200)
    legacy_volume = bool(caps2 & 0x00200000)

    # Check for DX10 extended header (FourCC = "DX10")
    dx10_dxgi_format = 0
    pixel_data_offset = 128
    dx10_resource_dimension = 3
    dx10_misc_flag = 0
    dx10_array_size = 1
    if pf_fourcc == b"DX10":
        if len(data) < 148:
            raise ValueError("DDS DX10 header truncated")
        dx10_dxgi_format = int.from_bytes(data[128:132], "little")
        dx10_resource_dimension = int.from_bytes(data[132:136], "little")
        dx10_misc_flag = int.from_bytes(data[136:140], "little")
        dx10_array_size = int.from_bytes(data[140:144], "little")
        pixel_data_offset = 148
        if dx10_array_size == 0:
            raise ValueError("Invalid DDS DX10 array size (must be at least 1).")
        if dx10_array_size > _DDS_ARRAY_MAX_LAYERS:
            raise ValueError(
                f"DDS DX10 array has {dx10_array_size} layers; "
                f"the supported limit is {_DDS_ARRAY_MAX_LAYERS}."
            )
        if dx10_array_size > 1:
            if len(data) < 148:
                raise ValueError("DDS DX10 header truncated")
            if int.from_bytes(data[4:8], "little") != 124 or int.from_bytes(data[76:80], "little") != 32:
                raise ValueError("Invalid DDS header size for DX10 texture array.")
            if not (pf_flags & 0x4) or bits != 0:
                raise ValueError("Invalid DDS pixel format for DX10 texture array.")
            if width < 1 or height < 1:
                raise ValueError("Invalid DDS array dimensions.")
            if width * height > _DDS_ARRAY_MAX_PIXELS:
                raise ValueError(
                    f"DDS array layer is too large ({width}×{height}); "
                    f"the supported limit is {_DDS_ARRAY_MAX_PIXELS:,} pixels."
                )
            if dx10_resource_dimension != 3 or dx10_misc_flag & 0x4 or legacy_cubemap:
                raise ValueError("Only non-cubemap DX10 2D texture arrays are supported.")
            if legacy_volume or depth > 1:
                raise ValueError("DX10 3D/volume textures are not supported as array layers.")
            if array_layer is None:
                raise ValueError(
                    f"DDS contains {dx10_array_size} DX10 array layers. "
                    "Choose a layer in the converter's DDS array-layer control."
                )
            if isinstance(array_layer, bool) or not isinstance(array_layer, int):
                raise ValueError("DDS array layer must be a non-negative integer.")
            if not 0 <= array_layer < dx10_array_size:
                raise ValueError(
                    f"DDS array layer {array_layer} is out of range; "
                    f"valid layers are 0–{dx10_array_size - 1}."
                )
        else:
            array_layer = 0 if array_layer is None else array_layer
    _reject_typeless_bc_format(dx10_dxgi_format)

    dx10_cubemap = bool(dx10_misc_flag & 0x4)
    is_dx10_array = pf_fourcc == b"DX10" and dx10_array_size > 1
    if is_dx10_array:
        if not isinstance(array_layer, int) or isinstance(array_layer, bool):
            raise ValueError("DDS array layer must be a non-negative integer.")
    else:
        if array_layer not in (None, 0):
            raise ValueError("DDS array layer 0 is the only layer in this file.")
        with open(path, "rb") as f:
            data = f.read()
    if legacy_cubemap or dx10_cubemap:
        wand_img = _try_load_dds_via_wand(path, context="unsupported DDS cubemap")
        if wand_img is not None:
            return wand_img
        raise ValueError(
            "Unsupported DDS cubemap surface. Install ImageMagick/wand to inspect cubemap DDS textures."
        )
    if legacy_volume or dx10_resource_dimension == 4 or depth > 1:
        wand_img = _try_load_dds_via_wand(path, context="unsupported DDS volume texture")
        if wand_img is not None:
            return wand_img
        raise ValueError(
            "Unsupported DDS volume texture. Install ImageMagick/wand to inspect 3D DDS textures."
        )
    if mipmap_count > 1:
        logger.warning(
            "DDS %s contains %d mip levels; loading base level only.",
            path,
            mipmap_count,
        )

    pixel_data = data[pixel_data_offset:]

    _DDPF_FOURCC = 0x4

    # ------------------------------------------------------------------ #
    # Compressed formats                                                   #
    # ------------------------------------------------------------------ #
    fourcc_str = pf_fourcc.rstrip(b"\x00").decode("ascii", errors="replace")

    # Map DX10 DXGI formats to equivalent FourCC names for the decoder
    _DXGI_TO_FOURCC = {
        71: "DXT1",   # DXGI_FORMAT_BC1_UNORM
        72: "DXT1",   # DXGI_FORMAT_BC1_UNORM_SRGB
        74: "DXT3",   # DXGI_FORMAT_BC2_UNORM
        75: "DXT3",   # DXGI_FORMAT_BC2_UNORM_SRGB
        77: "DXT5",   # DXGI_FORMAT_BC3_UNORM
        78: "DXT5",   # DXGI_FORMAT_BC3_UNORM_SRGB
        80: "BC4",    # DXGI_FORMAT_BC4_UNORM
        81: "BC4",    # DXGI_FORMAT_BC4_SNORM
        83: "BC5",    # DXGI_FORMAT_BC5_UNORM
        84: "BC5",    # DXGI_FORMAT_BC5_SNORM
        95: "BC6H",   # DXGI_FORMAT_BC6H_UF16
        96: "BC6H",   # DXGI_FORMAT_BC6H_SF16
        98: "BC7",    # DXGI_FORMAT_BC7_UNORM
        99: "BC7",    # DXGI_FORMAT_BC7_UNORM_SRGB
    }
    if dx10_dxgi_format and dx10_dxgi_format in _DXGI_TO_FOURCC:
        fourcc_str = _DXGI_TO_FOURCC[dx10_dxgi_format]

    _DXGI_UNCOMPRESSED_LAYOUTS: dict[int, tuple[int, int, int, int, int, int]] = {
        28: (0x41, 32, 0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000),  # R8G8B8A8_UNORM
        29: (0x41, 32, 0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000),  # R8G8B8A8_UNORM_SRGB
        49: (0x40, 16, 0x000000FF, 0x0000FF00, 0x00000000, 0x00000000),  # R8G8_UNORM
        61: (0x20000, 8, 0x000000FF, 0x00000000, 0x00000000, 0x00000000),  # R8_UNORM
        85: (0x40, 16, 0x0000F800, 0x000007E0, 0x0000001F, 0x00000000),  # B5G6R5_UNORM
        86: (0x41, 16, 0x00007C00, 0x000003E0, 0x0000001F, 0x00008000),  # B5G5R5A1_UNORM
        87: (0x41, 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000),  # B8G8R8A8_UNORM
        91: (0x40, 32, 0x00FF0000, 0x0000FF00, 0x000000FF, 0x00000000),  # B8G8R8X8_UNORM
        115: (0x41, 16, 0x00000F00, 0x000000F0, 0x0000000F, 0x0000F000),  # B4G4R4A4_UNORM
    }
    dx10_uncompressed_layout = False
    if dx10_dxgi_format and dx10_dxgi_format in _DXGI_UNCOMPRESSED_LAYOUTS and bits == 0:
        pf_flags, bits, r_mask, g_mask, b_mask, a_mask = _DXGI_UNCOMPRESSED_LAYOUTS[dx10_dxgi_format]
        dx10_uncompressed_layout = True

    # Also map legacy FourCC aliases
    _FOURCC_ALIASES = {
        "DXT2": "DXT3",  # DXT2 = premultiplied alpha DXT3 – decode the same way
        "DXT4": "DXT5",  # DXT4 = premultiplied alpha DXT5
        "ATI1": "BC4",
        "BC4U": "BC4",
        "BC4S": "BC4",
        "ATI2": "BC5",
        "BC5U": "BC5",
        "BC5S": "BC5",
    }
    fourcc_str = _FOURCC_ALIASES.get(fourcc_str, fourcc_str)

    if is_dx10_array:
        if dx10_dxgi_format in (71, 72, 74, 75, 77, 78, 80, 83):
            block_bytes = 8 if fourcc_str in ("DXT1", "BC4") else 16

            def _mip_size(mip_width: int, mip_height: int) -> int:
                return max(1, (mip_width + 3) // 4) * max(1, (mip_height + 3) // 4) * block_bytes
        elif dx10_dxgi_format in _DXGI_UNCOMPRESSED_LAYOUTS:
            array_bits = _DXGI_UNCOMPRESSED_LAYOUTS[dx10_dxgi_format][1]
            row_bytes = width * (array_bits // 8)
            header_pitch = int.from_bytes(data[20:24], "little")
            if header_pitch not in (0, row_bytes):
                raise ValueError("Padded DDS array rows are unsupported; expected tightly packed pixel data.")

            def _mip_size(mip_width: int, mip_height: int) -> int:
                return mip_width * mip_height * (array_bits // 8)
        else:
            raise ValueError(
                f"Unsupported DX10 array format (DXGI={dx10_dxgi_format}). "
                "Only BC1–BC5 UNORM and supported uncompressed DXGI formats are selectable."
            )

        mip_levels = max(1, mipmap_count)
        maximum_mips = max(width, height).bit_length()
        if mip_levels > maximum_mips:
            raise ValueError(
                f"Invalid DDS mipmap count {mip_levels} for dimensions {width}×{height}."
            )
        mip_sizes = []
        mip_width, mip_height = width, height
        for _ in range(mip_levels):
            mip_sizes.append(_mip_size(mip_width, mip_height))
            mip_width = max(1, mip_width // 2)
            mip_height = max(1, mip_height // 2)
        layer_stride = sum(mip_sizes)
        required_end = pixel_data_offset + dx10_array_size * layer_stride
        if required_end > file_size:
            raise ValueError(
                f"Truncated DDS array payload: expected at least {required_end - pixel_data_offset} "
                f"texture bytes, found {max(0, file_size - pixel_data_offset)}."
            )
        with open(path, "rb") as f:
            f.seek(pixel_data_offset + array_layer * layer_stride)
            pixel_data = f.read(mip_sizes[0])
        if len(pixel_data) != mip_sizes[0]:
            raise ValueError("Truncated DDS array layer payload.")

    if (pf_flags & _DDPF_FOURCC or pf_fourcc != b"\x00\x00\x00\x00") and not dx10_uncompressed_layout:
        if fourcc_str in ("DXT1", "DXT3", "DXT5", "BC4", "BC5", "BC6H", "BC7"):
            if fourcc_str in ("BC6H", "BC7"):
                wand_img = _try_load_dds_via_wand(path, context=f"{fourcc_str} decode fallback")
                if wand_img is not None:
                    return wand_img
            return _decompress_dds_blocks(
                pixel_data, width, height, fourcc_str
            )
        if dx10_dxgi_format:
            wand_img = _try_load_dds_via_wand(path, context=f"unsupported DXGI format {dx10_dxgi_format}")
            if wand_img is not None:
                return wand_img
            raise ValueError(
                f"Unsupported DDS compressed format (FourCC={pf_fourcc!r}, "
                f"unknown/unsupported DXGI={dx10_dxgi_format}). "
                "Install ImageMagick/wand to read this DDS variant."
            )
        wand_img = _try_load_dds_via_wand(path, context=f"unsupported FourCC {pf_fourcc!r}")
        if wand_img is not None:
            return wand_img
        raise ValueError(
            f"Unsupported DDS compressed format (FourCC={pf_fourcc!r}, "
            f"DXGI={dx10_dxgi_format}). "
            "Install ImageMagick/wand to read this DDS variant."
        )

    # ------------------------------------------------------------------ #
    # Uncompressed formats                                                 #
    # ------------------------------------------------------------------ #
    expected = width * height * (bits // 8)
    if bits not in (32, 24, 16, 8):
        raise ValueError(f"Unsupported DDS pixel format (bits={bits})")
    if len(pixel_data) < expected:
        raise ValueError("Truncated DDS pixel data")
    _DDPF_LUMINANCE = 0x20000

    def _scale_mask(masked_values: np.ndarray, mask: int) -> np.ndarray:
        if mask == 0:
            return np.zeros(masked_values.shape, dtype=np.uint8)
        shift = (mask & -mask).bit_length() - 1
        max_value = mask >> shift
        channel = (masked_values & mask) >> shift
        if max_value <= 0:
            return np.zeros(masked_values.shape, dtype=np.uint8)
        return ((channel.astype(np.uint32) * 255 + max_value // 2) // max_value).astype(np.uint8)

    if bits == 8:
        grey = np.frombuffer(pixel_data[:expected], dtype=np.uint8).reshape(height, width)
        return Image.fromarray(grey, "L").convert("RGBA")

    if bits == 16:
        values = np.frombuffer(pixel_data[:expected], dtype="<u2").astype(np.uint32).reshape(height, width)
    elif bits == 24:
        raw = np.frombuffer(pixel_data[:expected], dtype=np.uint8).reshape(height, width, 3)
        values = (
            raw[:, :, 0].astype(np.uint32)
            | (raw[:, :, 1].astype(np.uint32) << 8)
            | (raw[:, :, 2].astype(np.uint32) << 16)
        )
    else:
        values = np.frombuffer(pixel_data[:expected], dtype="<u4").astype(np.uint32).reshape(height, width)

    if any((r_mask, g_mask, b_mask, a_mask)):
        colour_masks = [mask for mask in (r_mask, g_mask, b_mask) if mask]
        if pf_flags & _DDPF_LUMINANCE or len(colour_masks) == 1:
            lum_mask = colour_masks[0] if colour_masks else 0xFF
            lum = _scale_mask(values, lum_mask)
            alpha = _scale_mask(values, a_mask) if a_mask else np.full(lum.shape, 255, dtype=np.uint8)
            rgba = np.stack([lum, lum, lum, alpha], axis=-1)
            return Image.fromarray(rgba, "RGBA")
        r = _scale_mask(values, r_mask) if r_mask else np.zeros(values.shape, dtype=np.uint8)
        g = _scale_mask(values, g_mask) if g_mask else np.zeros(values.shape, dtype=np.uint8)
        b = _scale_mask(values, b_mask) if b_mask else np.zeros(values.shape, dtype=np.uint8)
        a = _scale_mask(values, a_mask) if a_mask else np.full(values.shape, 255, dtype=np.uint8)
        rgba = np.stack([r, g, b, a], axis=-1)
        return Image.fromarray(rgba, "RGBA")

    arr = np.frombuffer(pixel_data[:expected], dtype=np.uint8).reshape(height, width, bits // 8)
    if bits == 32:
        return Image.fromarray(arr[:, :, [2, 1, 0, 3]], "RGBA")
    if bits == 24:
        _rgb = Image.fromarray(arr[:, :, [2, 1, 0]], "RGB")
        try:
            return _rgb.convert("RGBA")
        finally:
            _rgb.close()
    r5g6b5 = arr.reshape(height, width, 2)
    val = r5g6b5[:, :, 0].astype(np.uint16) | (r5g6b5[:, :, 1].astype(np.uint16) << 8)
    r = ((val >> 11) & 0x1F).astype(np.uint8) * 8
    g = ((val >> 5) & 0x3F).astype(np.uint8) * 4
    b = (val & 0x1F).astype(np.uint8) * 8
    rgba = np.stack([r, g, b, np.full_like(r, 255)], axis=-1)
    return Image.fromarray(rgba, "RGBA")


# --------------------------------------------------------------------------- #
# Pure-Python DXT / BC block decompressor                                      #
# --------------------------------------------------------------------------- #

def _rgb565_to_rgb(color: int) -> tuple[int, int, int]:
    r5 = (color >> 11) & 0x1F
    g6 = (color >> 5) & 0x3F
    b5 = color & 0x1F
    r = (r5 << 3) | (r5 >> 2)
    g = (g6 << 2) | (g6 >> 4)
    b = (b5 << 3) | (b5 >> 2)
    return r, g, b


def _decode_dxt1_block(
    block: bytes, offset: int, *, force_four_color: bool = False
) -> np.ndarray:
    """Decode a 4×4 DXT color block; BC2/BC3 force the four-color palette."""
    c0 = int.from_bytes(block[offset:offset + 2], "little")
    c1 = int.from_bytes(block[offset + 2:offset + 4], "little")
    r0, g0, b0 = _rgb565_to_rgb(c0)
    r1, g1, b1 = _rgb565_to_rgb(c1)

    if c0 > c1 or force_four_color:
        palette = [
            (r0, g0, b0, 255),
            (r1, g1, b1, 255),
            ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255),
            ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255),
        ]
    else:
        palette = [
            (r0, g0, b0, 255),
            (r1, g1, b1, 255),
            ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255),
            (0, 0, 0, 0),  # transparent black
        ]

    indices_raw = int.from_bytes(block[offset + 4:offset + 8], "little")
    pixels = np.zeros((4, 4, 4), dtype=np.uint8)
    for row in range(4):
        for col in range(4):
            idx = (indices_raw >> (2 * (row * 4 + col))) & 3
            pixels[row, col] = palette[idx]
    return pixels


def _decode_bc4_alpha_block(block: bytes, offset: int) -> np.ndarray:
    """Decode one BC4/DXT5-alpha block → 4×4 uint8 array."""
    a0, a1 = block[offset], block[offset + 1]
    if a0 > a1:
        lut = [a0, a1,
               (6 * a0 + 1 * a1) // 7,
               (5 * a0 + 2 * a1) // 7,
               (4 * a0 + 3 * a1) // 7,
               (3 * a0 + 4 * a1) // 7,
               (2 * a0 + 5 * a1) // 7,
               (1 * a0 + 6 * a1) // 7]
    else:
        lut = [a0, a1,
               (4 * a0 + 1 * a1) // 5,
               (3 * a0 + 2 * a1) // 5,
               (2 * a0 + 3 * a1) // 5,
               (1 * a0 + 4 * a1) // 5,
               0, 255]

    # 48-bit index table packed in 6 bytes
    bits = int.from_bytes(block[offset + 2:offset + 8], "little")
    values = np.zeros((4, 4), dtype=np.uint8)
    for row in range(4):
        for col in range(4):
            idx = (bits >> (3 * (row * 4 + col))) & 7
            values[row, col] = lut[idx]
    return values


def _decompress_dds_blocks(
    data: bytes, width: int, height: int, fmt: str
) -> "Image.Image":
    """Decompress a full DXT1/3/5/BC4/BC5/BC6H/BC7 DDS surface."""
    bw = (width + 3) // 4     # blocks wide
    bh = (height + 3) // 4    # blocks tall

    if fmt == "BC4":
        block_size = 8
    elif fmt in ("DXT1",):
        block_size = 8
    else:
        block_size = 16

    # BC6H and BC7 are complex GPU-compressed HDR/modern texture formats.
    # Without a dedicated decoder library we fail clearly instead of returning
    # misleading placeholder pixels that look like a successful decode.
    if fmt in ("BC6H", "BC7"):
        raise ValueError(
            f"DDS format {fmt} requires a BC6H/BC7 decoder library. "
            "Install ImageMagick/wand for full support."
        )

    rgba = np.zeros((bh * 4, bw * 4, 4), dtype=np.uint8)
    offset = 0

    for by in range(bh):
        for bx in range(bw):
            if len(data) < offset + block_size:
                raise ValueError("Truncated DDS block data")
            if fmt == "DXT1":
                block_pixels = _decode_dxt1_block(data, offset)
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4] = block_pixels
                offset += 8

            elif fmt == "DXT3":
                # 8 bytes explicit 4-bit alpha, then 8 bytes DXT1 colour
                alpha_raw = int.from_bytes(data[offset:offset + 8], "little")
                color_pixels = _decode_dxt1_block(data, offset + 8, force_four_color=True)
                for row in range(4):
                    for col in range(4):
                        a4 = (alpha_raw >> (4 * (row * 4 + col))) & 0xF
                        color_pixels[row, col, 3] = a4 * 17  # scale 0–15 → 0–255
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4] = color_pixels
                offset += 16

            elif fmt == "DXT5":
                # 8 bytes compressed alpha, then 8 bytes DXT1 colour
                alpha_block = _decode_bc4_alpha_block(data, offset)
                color_pixels = _decode_dxt1_block(data, offset + 8, force_four_color=True)
                color_pixels[:, :, 3] = alpha_block
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4] = color_pixels
                offset += 16

            elif fmt == "BC4":
                # Single-channel; store in R, G=0, B=0, A=255
                ch = _decode_bc4_alpha_block(data, offset)
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, 0] = ch
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, 3] = 255
                offset += 8

            elif fmt == "BC5":
                # Dual-channel (R+G normal map); store in RG, B=0, A=255
                r_ch = _decode_bc4_alpha_block(data, offset)
                g_ch = _decode_bc4_alpha_block(data, offset + 8)
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, 0] = r_ch
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, 1] = g_ch
                rgba[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, 3] = 255
                offset += 16

    # Crop to actual dimensions (blocks may be padded to multiples of 4)
    return Image.fromarray(rgba[:height, :width], "RGBA")


def _save_dds(img: Image.Image, path: str, variant: str = "auto"):
    """Save a PIL Image as DDS via Pillow/Wand, or fall back to raw."""
    variant = str(variant or "auto").lower()
    if variant in {"rgb", "rgba"}:
        _save_dds_raw(img, path, variant=variant)
        return
    if variant in {"dxt1", "dxt3", "dxt5"}:
        if not _has_wand():
            raise RuntimeError(
                f"DDS {variant.upper()} output requires ImageMagick/wand. "
                "Install it or choose Auto, RGB, or RGBA."
            )
        buf = None
        img_rgba = None
        try:
            from wand.image import Image as WandImage
            img_rgba = img.convert("RGBA")
            buf = io.BytesIO()
            img_rgba.save(buf, format="PNG")
            buf.seek(0)
            with WandImage(blob=buf.read(), format="png") as wimg:
                wimg.options["dds:compression"] = variant
                wimg.format = "dds"
                wimg.save(filename=path)
            return
        except MemoryError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"Could not save DDS using {variant.upper()} compression — {exc}"
            ) from exc
        finally:
            if img_rgba is not None:
                img_rgba.close()
            if buf is not None:
                buf.close()
    img_rgba = None
    try:
        img_rgba = img.convert("RGBA")
        img_rgba.save(path, format="DDS")
        return
    except MemoryError:
        raise
    except Exception as exc:
        logger.warning("Pillow failed to save DDS %s: %s", path, exc)
    finally:
        if img_rgba is not None:
            img_rgba.close()

    if _has_wand():
        buf = None
        try:
            from wand.image import Image as WandImage
            img_rgba = img.convert("RGBA")
            buf = io.BytesIO()
            img_rgba.save(buf, format="PNG")
            buf.seek(0)
            with WandImage(blob=buf.read(), format="png") as wimg:
                wimg.format = "dds"
                wimg.save(filename=path)
            return
        except MemoryError:
            raise
        except Exception as exc:
            logger.warning("Wand failed to save DDS %s: %s", path, exc)
        finally:
            if img_rgba is not None:
                img_rgba.close()
            if buf is not None:
                buf.close()
    _save_dds_raw(img, path, variant=variant)


def _save_dds_raw(img: Image.Image, path: str, variant: str = "auto"):
    """Write a minimal uncompressed RGB or BGRA DDS file."""
    img_rgba = img.convert("RGBA")
    try:
        w, h = img_rgba.size
        arr = np.array(img_rgba, dtype=np.uint8)
    finally:
        img_rgba.close()
    variant = str(variant or "auto").lower()
    opaque = bool(np.all(arr[:, :, 3] == 255))
    write_rgb = variant == "rgb" or (variant == "auto" and opaque)
    if write_rgb:
        # Convert RGBA → BGR for broader compatibility with tools that expect
        # opaque DDS textures without an alpha channel.
        pixel_data = arr[:, :, [2, 1, 0]].tobytes()
        pitch = w * 3
        pf_flags = 0x40
        bits = 24
        a_mask = 0x00000000
    else:
        # Convert RGBA → BGRA
        pixel_data = arr[:, :, [2, 1, 0, 3]].tobytes()
        pitch = w * 4
        pf_flags = 0x41
        bits = 32
        a_mask = 0xFF000000

    def dword(n):
        return n.to_bytes(4, "little")

    header = bytearray(128)
    header[0:4] = b"DDS "
    header[4:8] = dword(124)        # dwSize
    header[8:12] = dword(0x000A1007)  # DDSD flags: caps|height|width|pixelformat|linearsize
    header[12:16] = dword(h)
    header[16:20] = dword(w)
    header[20:24] = dword(pitch)   # dwPitchOrLinearSize
    header[76:80] = dword(32)      # ddspf.dwSize
    header[80:84] = dword(pf_flags)    # ddspf.dwFlags
    header[88:92] = dword(bits)      # ddspf.dwRGBBitCount
    header[92:96] = dword(0x00FF0000)  # R mask
    header[96:100] = dword(0x0000FF00)  # G mask
    header[100:104] = dword(0x000000FF)  # B mask
    header[104:108] = dword(a_mask)  # A mask
    header[108:112] = dword(0x1000)  # dwCaps: DDSCAPS_TEXTURE

    with open(path, "wb") as f:
        f.write(bytes(header))
        f.write(pixel_data)


# ---------------------------------------------------------------------------
# Atlas detection (item 11)
# ---------------------------------------------------------------------------

_atlas_evidence_sink = ContextVar("atlas_evidence_sink", default=None)
_ATLAS_EVIDENCE_SAMPLE_LIMIT = 8
_ATLAS_MAX_BATCH_PIXELS = 262_144


class AtlasDetectionCancelled(Exception):
    """Raised when a caller cancels atlas grid detection."""


def _check_atlas_cancelled(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise AtlasDetectionCancelled("Atlas detection was cancelled")


@contextmanager
def capture_atlas_evidence():
    """Capture bounded candidate evidence from detector calls in this context."""
    evidence = {}
    token = _atlas_evidence_sink.set(evidence)
    try:
        yield evidence
    finally:
        _atlas_evidence_sink.reset(token)


def _atlas_mask_evidence(mask, cancel_check=None):
    """Summarize candidate runs as (start, length), separating image edges."""
    result = {
        "edge": {"count": 0, "samples": []},
        "interior": {"count": 0, "samples": []},
    }
    start = None
    for i, value in enumerate(mask):
        if i % 1024 == 0:
            _check_atlas_cancelled(cancel_check)
        if value and start is None:
            start = i
        elif not value and start is not None:
            group = result["edge" if start == 0 else "interior"]
            group["count"] += 1
            if len(group["samples"]) < _ATLAS_EVIDENCE_SAMPLE_LIMIT:
                group["samples"].append((start, i - start))
            start = None
    if start is not None:
        group = result["edge"]
        group["count"] += 1
        if len(group["samples"]) < _ATLAS_EVIDENCE_SAMPLE_LIMIT:
            group["samples"].append((start, len(mask) - start))
    return result


def _atlas_axis_edge_scores(
    colors: "np.ndarray", axis: int, cancel_check=None,
) -> tuple["np.ndarray", "np.ndarray"]:
    """Score adjacent lines in bounded batches to avoid full-image diff buffers."""
    edge_count = colors.shape[axis] - 1
    scores = np.empty(edge_count, dtype=np.float64)
    coverage = np.empty(edge_count, dtype=np.float64)
    cross_axis_pixels = colors.shape[1 - axis] * colors.shape[2]
    batch_size = max(
        1, min(128, _ATLAS_MAX_BATCH_PIXELS // max(1, cross_axis_pixels)),
    )
    for start in range(0, edge_count, batch_size):
        _check_atlas_cancelled(cancel_check)
        end = min(edge_count, start + batch_size)
        if axis == 0:
            first, second = colors[start:end], colors[start + 1:end + 1]
            reduction_axes = (1, 2)
        else:
            first, second = colors[:, start:end], colors[:, start + 1:end + 1]
            reduction_axes = (0, 2)
        if colors.dtype == np.uint8:
            differences = np.subtract(second, first, dtype=np.int16)
        else:
            first = first.astype(np.float32, copy=False)
            second = second.astype(np.float32, copy=False)
            differences = np.subtract(second, first, dtype=np.float32)
        np.abs(differences, out=differences)
        scores[start:end] = np.mean(
            differences, axis=reduction_axes, dtype=np.float64,
        )
        pixel_scores = np.mean(differences, axis=2)
        coverage_axis = 1 if axis == 0 else 0
        coverage[start:end] = np.mean(pixel_scores >= 4.0, axis=coverage_axis)
    _check_atlas_cancelled(cancel_check)
    return scores, coverage


def _atlas_line_mask(
    values: "np.ndarray", axis: int, predicate, cancel_check=None,
    value_dtype=None,
) -> "np.ndarray":
    """Evaluate a per-line predicate in bounded pixel batches."""
    line_count = values.shape[axis]
    cross_axis_pixels = values.shape[1 - axis]
    batch_size = max(
        1, min(128, _ATLAS_MAX_BATCH_PIXELS // max(1, cross_axis_pixels)),
    )
    result = np.empty(line_count, dtype=bool)
    for start in range(0, line_count, batch_size):
        _check_atlas_cancelled(cancel_check)
        end = min(line_count, start + batch_size)
        if axis == 0:
            batch = values[start:end]
        else:
            batch = values[:, start:end]
        if value_dtype is not None:
            batch = batch.astype(value_dtype, copy=False)
        result[start:end] = predicate(batch, axis=1 if axis == 0 else 0)
    _check_atlas_cancelled(cancel_check)
    return result


_ATLAS_PROFILE_SEGMENTS = 16
# (half-width of the ignored transition, plateau length required on each side).
# Plateaus are longer than the transition so ramps and waves do not qualify.
_ATLAS_SOFT_SCALES = ((0, 4), (2, 6), (4, 10), (8, 18))


def _atlas_plateau_boundaries(
    colors: "np.ndarray", axis: int, cancel_check=None,
) -> list[int]:
    """Find full-length steps between two flat colour plateaus along one axis.

    Each line is reduced to a few segment means, which suppresses fine texture
    and keeps working memory proportional to the line count. A position counts
    only when almost every segment changes colour and is flat on both sides.
    """
    lines, cross = colors.shape[axis], colors.shape[1 - axis]
    segments = min(_ATLAS_PROFILE_SEGMENTS, cross // 4)
    if segments < 2:
        return []
    starts = np.arange(segments) * cross // segments
    sizes = np.diff(np.append(starts, cross)).astype(np.float32)
    profile = np.empty((lines, segments, 3), dtype=np.float32)
    batch_size = max(1, min(128, _ATLAS_MAX_BATCH_PIXELS // cross))
    for start in range(0, lines, batch_size):
        _check_atlas_cancelled(cancel_check)
        end = start + batch_size
        if axis == 0:
            sums = np.add.reduceat(
                colors[start:end], starts, axis=1, dtype=np.float32,
            )
            profile[start:end] = sums / sizes[:, None]
        else:
            sums = np.add.reduceat(
                colors[:, start:end], starts, axis=0, dtype=np.float32,
            )
            profile[start:end] = (sums / sizes[:, None, None]).transpose(1, 0, 2)

    boundaries: list[int] = []
    for gap, length in _ATLAS_SOFT_SCALES:
        _check_atlas_cancelled(cancel_check)
        reach = gap + length
        if lines < 2 * reach:
            break
        windows = np.lib.stride_tricks.sliding_window_view(
            profile, length, axis=0,
        )
        means = windows.mean(axis=-1)
        spread = (windows.max(axis=-1) - windows.min(axis=-1)).max(axis=2)
        # Candidate p compares [p-reach, p-gap) with [p+gap, p+reach).
        count = lines - 2 * reach + 1
        after = reach + gap
        step = np.abs(means[after:after + count] - means[:count]).max(axis=2)
        roughness = np.maximum(spread[:count], spread[after:after + count])
        plateau_step = (step >= 10.0) & (roughness <= 2.0 + 0.12 * step)
        matches = np.flatnonzero(plateau_step.mean(axis=1) >= 0.85) + reach
        _check_atlas_cancelled(cancel_check)
        if not matches.size:
            continue
        # A run is centred on the transition. Smaller scales win, so a wider
        # window cannot merge boundaries already resolved between close cells.
        for run in np.split(matches, np.flatnonzero(np.diff(matches) > 1) + 1):
            middle = int(run[0] + run[-1] + 1) // 2
            if all(abs(middle - other) >= reach for other in boundaries):
                boundaries.append(middle)
    return sorted(boundaries)


def detect_atlas_cells(
    alpha: "np.ndarray",
    min_size: int = 4,
    alpha_threshold: int = 8,
    seam_tolerance: float = 0.985,
    *,
    rgb: "np.ndarray | None" = None,
    cancel_check=None,
) -> list[tuple[int, int, int, int]]:
    """Detect sprite atlas cells from an alpha channel array.

    Scans for horizontal and vertical "seam" lines (rows/columns that are
    entirely transparent) and returns the bounding boxes of the non-empty
    cells between those seams.

    Parameters
    ----------
    alpha:
        2-D uint8 numpy array (shape ``(height, width)``).
    min_size:
        Minimum width and height in pixels for a cell to be included.
        Tiny cells (e.g. single-pixel gaps) are filtered out.
    alpha_threshold:
        Pixels at or below this alpha are treated as transparent for seam
        detection. This helps with atlas gutters that contain faint
        anti-aliased or compression-noise leftovers.
    seam_tolerance:
        Fraction of pixels in a row/column that must satisfy
        ``alpha <= alpha_threshold`` to count as a transparent seam.
    rgb:
        Optional ``(height, width, 3)`` RGB image. When provided, solid opaque
        gutter lines and strong aligned color boundaries can be used as a
        conservative fallback for regular opaque or tightly packed grids.
        This fallback is opt-in; transparent-gutter detection remains the
        default. If the sharp-edge test finds no grid, a last pass looks for
        soft (up to about 16 px wide) or unevenly spaced boundaries between
        flat colour plateaus.

        These are heuristics with known limitations: the colour fallbacks
        only produce full-width/height grids, not freely packed or staggered
        rectangles; the soft pass needs boundaries on both axes; textured or
        shaded cells, low-contrast neighbours and very narrow cells are often
        missed; and artwork that really consists of flat full-length bands
        cannot be told apart from an atlas.
    cancel_check:
        Optional zero-argument callable. If it returns true, detection raises
        ``AtlasDetectionCancelled`` instead of returning partial results.

    Returns
    -------
    List of ``(x, y, w, h)`` tuples in image-pixel coordinates.
    Returns an empty list if no usable separators are found.
    """
    evidence = _atlas_evidence_sink.get()
    if evidence is not None:
        evidence.clear()
        evidence["method"] = "inconclusive"
    if cancel_check is not None and not callable(cancel_check):
        raise ValueError("cancel_check must be callable")
    _check_atlas_cancelled(cancel_check)
    alpha = np.asarray(alpha)
    if alpha.ndim != 2:
        return []
    h, w = alpha.shape
    if h == 0 or w == 0:
        return []

    threshold = max(0, min(255, int(alpha_threshold)))
    tolerance = max(0.0, min(1.0, float(seam_tolerance)))

    row_empty = _atlas_line_mask(
        alpha, 0,
        lambda batch, axis: np.mean(batch <= threshold, axis=axis) >= tolerance,
        cancel_check,
    )
    col_empty = _atlas_line_mask(
        alpha, 1,
        lambda batch, axis: np.mean(batch <= threshold, axis=axis) >= tolerance,
        cancel_check,
    )
    if evidence is not None:
        evidence["transparent"] = {
            "rows": _atlas_mask_evidence(row_empty, cancel_check),
            "columns": _atlas_mask_evidence(col_empty, cancel_check),
        }

    def _spans(
        empty_mask: "np.ndarray",
    ) -> list[tuple[int, int]]:
        """Return list of (start, end) index pairs for contiguous non-empty runs."""
        spans: list[tuple[int, int]] = []
        n = len(empty_mask)
        in_span = False
        start = 0
        for i in range(n):
            if i % 1024 == 0:
                _check_atlas_cancelled(cancel_check)
            if not empty_mask[i]:
                if not in_span:
                    in_span = True
                    start = i
            else:
                if in_span:
                    in_span = False
                    spans.append((start, i))
        if in_span:
            spans.append((start, n))
        return spans

    def _valid_cells(
        rows: list[tuple[int, int]],
        columns: list[tuple[int, int]],
        source_alpha: "np.ndarray",
    ) -> list[tuple[int, int, int, int]]:
        cells = []
        for r_start, r_end in rows:
            _check_atlas_cancelled(cancel_check)
            rh = r_end - r_start
            if rh < min_size:
                continue
            for c_start, c_end in columns:
                _check_atlas_cancelled(cancel_check)
                cw = c_end - c_start
                if cw < min_size:
                    continue
                any_content = False
                rows_per_batch = max(
                    1, _ATLAS_MAX_BATCH_PIXELS // max(1, cw),
                )
                for content_start in range(r_start, r_end, rows_per_batch):
                    _check_atlas_cancelled(cancel_check)
                    content_end = min(r_end, content_start + rows_per_batch)
                    if np.any(
                        source_alpha[content_start:content_end, c_start:c_end]
                        > threshold
                    ):
                        any_content = True
                        break
                if any_content:
                    cells.append((c_start, r_start, cw, rh))
        return cells

    row_spans = _spans(row_empty)
    col_spans = _spans(col_empty)

    if len(row_spans) > 1 or len(col_spans) > 1:
        cells = _valid_cells(row_spans, col_spans, alpha)
        if cells:
            _check_atlas_cancelled(cancel_check)
            if evidence is not None:
                evidence["method"] = "transparent"
            return cells

    if rgb is None:
        return []
    colors = np.asarray(rgb)
    if colors.shape != (h, w, 3):
        return []
    _check_atlas_cancelled(cancel_check)

    # First try solid opaque gutters: full-width/height lines with very little
    # color variation make reliable separators even when alpha is always 255.
    def _uniform_lines(batch, axis):
        return np.max(
            np.max(batch, axis=axis) - np.min(batch, axis=axis), axis=1,
        ) <= 3

    gutter_dtype = np.uint8 if colors.dtype == np.uint8 else np.float32
    row_gutters = _atlas_line_mask(
        colors, 0, _uniform_lines, cancel_check, gutter_dtype,
    )
    col_gutters = _atlas_line_mask(
        colors, 1, _uniform_lines, cancel_check, gutter_dtype,
    )
    if evidence is not None:
        evidence["opaque_gutters"] = {
            "rows": _atlas_mask_evidence(row_gutters, cancel_check),
            "columns": _atlas_mask_evidence(col_gutters, cancel_check),
        }
    opaque_rows = _spans(row_gutters)
    opaque_cols = _spans(col_gutters)
    if opaque_rows and opaque_cols and (len(opaque_rows) > 1 or len(opaque_cols) > 1):
        cells = _valid_cells(opaque_rows, opaque_cols, alpha)
        if cells:
            _check_atlas_cancelled(cancel_check)
            if evidence is not None:
                evidence["method"] = "opaque_gutters"
            return cells

    # For tightly packed, regular grids, require unusually strong color
    # changes along both complete axes. Group adjacent boundary candidates so
    # one multi-pixel edge does not create several thin false cells.
    row_edges, row_coverage = _atlas_axis_edge_scores(
        colors, axis=0, cancel_check=cancel_check,
    )
    col_edges, col_coverage = _atlas_axis_edge_scores(
        colors, axis=1, cancel_check=cancel_check,
    )

    def _strong_boundaries(
        scores: "np.ndarray", coverage: "np.ndarray", axis: str,
    ) -> list[int]:
        summary = {"count": 0, "samples": [], "accepted": 0}
        if evidence is not None:
            evidence.setdefault("opaque_boundaries", {})[axis] = summary
        if scores.size < 3:
            return []
        _check_atlas_cancelled(cancel_check)
        median = float(np.median(scores))
        _check_atlas_cancelled(cancel_check)
        deviation = float(np.median(np.abs(scores - median)))
        _check_atlas_cancelled(cancel_check)
        cutoff = median + max(8.0, deviation * 6.0)
        boundaries = []
        group_start = previous = strongest = None
        strongest_score = None

        def finish_group():
            if group_start is None:
                return
            boundary = strongest + 1
            accepted = boundary >= min_size and scores.size + 1 - boundary >= min_size
            if evidence is not None:
                summary["count"] += 1
                summary["accepted"] += int(accepted)
                if len(summary["samples"]) < _ATLAS_EVIDENCE_SAMPLE_LIMIT:
                    summary["samples"].append(
                        (group_start + 1, previous - group_start + 1,
                         boundary, accepted)
                    )
            if accepted:
                boundaries.append(boundary)

        for candidate, (score, covered) in enumerate(zip(scores, coverage)):
            if candidate % 1024 == 0:
                _check_atlas_cancelled(cancel_check)
            if score < cutoff or covered < 0.65:
                finish_group()
                group_start = previous = strongest = None
                strongest_score = None
                continue
            if group_start is None:
                group_start = candidate
                strongest = candidate
                strongest_score = score
            elif candidate > previous + 1:
                finish_group()
                group_start = candidate
                strongest = candidate
                strongest_score = score
            elif score > strongest_score:
                strongest = candidate
                strongest_score = score
            previous = candidate
        finish_group()
        return boundaries

    def _segments(size: int, boundaries: list[int]) -> list[tuple[int, int]]:
        points = [0] + sorted(set(boundaries)) + [size]
        return [
            (start, end) for start, end in zip(points, points[1:])
            if end - start >= min_size
        ]

    tight_rows = _segments(
        h, _strong_boundaries(row_edges, row_coverage, "rows"),
    )
    tight_cols = _segments(
        w, _strong_boundaries(col_edges, col_coverage, "columns"),
    )
    _check_atlas_cancelled(cancel_check)

    def _soft_cells() -> list[tuple[int, int, int, int]]:
        spans = []
        for axis, name in enumerate(("rows", "columns")):
            size = colors.shape[axis]
            found = _atlas_plateau_boundaries(colors, axis, cancel_check)
            accepted = [b for b in found if min_size <= b <= size - min_size]
            if evidence is not None:
                evidence.setdefault("soft_boundaries", {})[name] = {
                    "count": len(found),
                    "accepted": len(accepted),
                    "samples": found[:_ATLAS_EVIDENCE_SAMPLE_LIMIT],
                }
            if not accepted:
                return []
            spans.append(_segments(size, accepted))
        cells = _valid_cells(*spans, alpha)
        _check_atlas_cancelled(cancel_check)
        if cells and evidence is not None:
            evidence["method"] = "soft_boundaries"
        return cells

    if len(tight_rows) <= 1 or len(tight_cols) <= 1:
        return _soft_cells()

    # Reject irregular/high-frequency layouts where edge peaks cannot support
    # a stable grid estimate. The opt-in mode favors missed detections over
    # returning arbitrary boxes.
    for spans in (tight_rows, tight_cols):
        _check_atlas_cancelled(cancel_check)
        lengths = np.asarray([end - start for start, end in spans], dtype=np.float32)
        if lengths.size > 1 and float(np.std(lengths) / max(float(np.mean(lengths)), 1.0)) > 0.45:
            return _soft_cells()
    cells = _valid_cells(tight_rows, tight_cols, alpha)
    _check_atlas_cancelled(cancel_check)
    if not cells:
        return _soft_cells()
    if evidence is not None:
        evidence["method"] = "opaque_boundaries"
    return cells


# ---------------------------------------------------------------------------
# Core alpha processing
# ---------------------------------------------------------------------------

def load_image(
    path: str,
    *,
    pixel_limit: Optional[int] = None,
    dds_array_layer: Optional[int] = None,
) -> Image.Image:
    ext = Path(path).suffix.lower()
    if ext == ".dds":
        return _load_dds(path, array_layer=dds_array_layer)
    if ext in (".svg", ".svgz"):
        # _load_svg is defined in file_converter and renders vector art to RGBA.
        # Import lazily to avoid a circular import (file_converter imports from
        # alpha_processor for _save_dds / _load_dds).
        from .file_converter import _is_compressed_svg, _load_svg  # noqa: PLC0415
        if pixel_limit is not None or _is_compressed_svg(path):
            return _load_svg(path, pixel_limit=pixel_limit)
        return _load_svg(path)
    if ext == ".xnb":
        from .xnb_handler import load_xnb  # noqa: PLC0415
        return load_xnb(path)
    if ext == ".tim":
        from .tim_handler import load_tim  # noqa: PLC0415
        return load_tim(path)
    from .file_converter import _load_image_pixels, _normalize_image_orientation

    img = Image.open(path)
    try:
        _load_image_pixels(img)
        _normalize_image_orientation(img)
    except Exception:
        img.close()
        raise
    if img.mode != "RGBA":
        w, h = img.size
        try:
            img_rgba = img.convert("RGBA")
        except MemoryError:
            img.close()
            raise MemoryError(
                f"Not enough memory to load {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels) as RGBA. "
                "Try processing a smaller file."
            )
        except Exception:
            img.close()
            raise
        img.close()
        return img_rgba
    return img


def save_image(img: Image.Image, path: str, original_ext: str):
    ext = original_ext.lower()
    if ext == ".dds":
        _save_dds(img, path)
        return
    if ext == ".xnb":
        from .xnb_handler import save_xnb  # noqa: PLC0415
        save_xnb(img, path)
        return
    if ext == ".svg":
        from .file_converter import _save_svg  # noqa: PLC0415
        _save_svg(img, path)
        return
    if ext == ".tim":
        from .tim_handler import save_tim  # noqa: PLC0415
        save_tim(img, path)
        return
    if ext in (".jpg", ".jpeg", ".jfif", ".jpe", ".bmp"):
        w, h = img.size
        try:
            img_rgb = img.convert("RGB")
        except MemoryError:
            raise MemoryError(
                f"Not enough memory to convert {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels) to RGB for {ext}. "
                "Try processing a smaller file."
            )
        try:
            img_rgb.save(path)
        except MemoryError:
            raise MemoryError(
                f"Not enough memory to write {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels) to {ext}. "
                "Try processing a smaller file."
            )
        finally:
            img_rgb.close()
        return
    if ext in (".pbm", ".pgm", ".pnm", ".ppm"):
        w, h = img.size
        flat = None
        save_img = None
        try:
            flat = img.convert("RGB") if img.mode not in ("RGB", "L", "1") else img
            if ext == ".pbm":
                grey = flat if flat.mode == "L" else flat.convert("L")
                save_img = grey.point(lambda v: 255 if v >= 128 else 0, mode="1")
                if grey is not flat:
                    grey.close()
            elif ext == ".pgm":
                save_img = flat if flat.mode == "L" else flat.convert("L")
            elif flat.mode not in ("RGB", "L"):
                save_img = flat.convert("RGB")
            else:
                save_img = flat
            save_img.save(path)
        except MemoryError:
            raise MemoryError(
                f"Not enough memory to write {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels) to {ext}. "
                "Try processing a smaller file."
            )
        finally:
            if save_img is not None and save_img is not flat and save_img is not img:
                save_img.close()
            if flat is not None and flat is not img:
                flat.close()
        return
    w, h = img.size
    try:
        img.save(path)
    except MemoryError:
        raise MemoryError(
            f"Not enough memory to write {w}×{h} image "
            f"({w * h / 1_000_000:.1f} megapixels) to {ext}. "
            "Try processing a smaller file."
        )


def apply_alpha_preset(img: Image.Image, preset: AlphaPreset) -> Image.Image:
    """Apply an AlphaPreset to a PIL RGBA image and return the result.

    Processing pipeline (in order):
      1. Build processing mask: when preset.threshold > 0 and preset.binary_cut is
         False, only pixels with alpha strictly below the threshold are processed.
         Pixels at or above the threshold keep their original alpha (they are
         protected).  When threshold == 0 or binary_cut is True, all pixels are
         processed.
      2. Invert alpha (if preset.invert is True, applied to masked pixels only).
      3. Normalize: remap masked [img_min, img_max] → [clamp_min, clamp_max].
         When clamp_min == clamp_max every masked pixel gets that exact value.
      4. Binary threshold cut (if preset.binary_cut is True): pixels >= threshold → 255,
         else → 0 (applied to ALL pixels; threshold is the hard-cut split point here).
      5. Clamp to [clamp_min, clamp_max] (applied to processed pixels only when a
         threshold filter is active, so protected pixels keep their original values).
    """
    _converted = img.mode != "RGBA"
    if _converted:
        _orig = img
        img = img.convert("RGBA")
        _orig.close()
    try:
        try:
            arr = np.array(img, dtype=np.int32)
        except MemoryError:
            w, h = img.size
            raise MemoryError(
                f"Not enough memory to process {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels). Try a smaller image."
            )
        alpha = arr[:, :, 3].copy()

        # Step 1: Build processing mask.
        # When threshold > 0 with no binary_cut, protect pixels at/above threshold.
        # When threshold == 0 or binary_cut is True, process all pixels.
        if preset.threshold > 0 and not preset.binary_cut:
            proc_mask = alpha < preset.threshold
        else:
            proc_mask = np.ones(alpha.shape, dtype=bool)

        target_lo = min(preset.clamp_min, preset.clamp_max)
        target_hi = max(preset.clamp_min, preset.clamp_max)

        # Step 2: Invert (apply to masked pixels only)
        if preset.invert:
            alpha[proc_mask] = 255 - alpha[proc_mask]

        # Step 3: Normalize — remap masked [img_min, img_max] → [target_lo, target_hi].
        # When target_lo == target_hi every masked pixel becomes that value.
        # When the source is uniform (all processed pixels share one alpha value),
        # that value is clamped into [target_lo, target_hi] so the result is always
        # within the user's specified range.
        alpha_sel = alpha[proc_mask]
        if alpha_sel.size > 0:
            img_min = int(alpha_sel.min())
            img_max = int(alpha_sel.max())
            if img_max > img_min:
                alpha[proc_mask] = np.round(
                    target_lo
                    + (alpha_sel - img_min).astype(np.float32)
                    * (target_hi - target_lo)
                    / (img_max - img_min)
                ).astype(np.int32)
            else:
                # Uniform source: clamp the single value into [target_lo, target_hi].
                # This guarantees the output is always within the user's Min/Max range
                # regardless of where the uniform value falls on the 0-255 scale.
                alpha[proc_mask] = max(target_lo, min(target_hi, img_min))

        # Step 4: Binary threshold cut (hard 0/255 split, applied to ALL pixels;
        # threshold is the split point here, not a selection gate).
        if preset.binary_cut:
            alpha = np.where(alpha >= preset.threshold, 255, 0)

        # Step 5: Clamp (safety net).
        # When a threshold filter is active, only clamp the processed pixels so
        # that protected pixels keep their original values (which may exceed target_hi).
        if preset.threshold > 0 and not preset.binary_cut:
            alpha[proc_mask] = np.clip(alpha[proc_mask], target_lo, target_hi)
        else:
            alpha = np.clip(alpha, target_lo, target_hi)

        arr[:, :, 3] = alpha.astype(np.uint8)
        return Image.fromarray(arr.astype(np.uint8), "RGBA")
    finally:
        if _converted:
            img.close()


def apply_manual_alpha(
    img: Image.Image,
    threshold: int = 0,
    invert: bool = False,
    clamp_min: int = 0,
    clamp_max: int = 255,
    binary_cut: bool = False,
) -> Image.Image:
    """Apply alpha changes without a preset.

    Processing pipeline (in order):
      1. Build processing mask: when threshold > 0 and binary_cut is False, only
         pixels with alpha strictly below threshold are processed.  Pixels at or
         above threshold keep their original alpha (they are protected from change).
         When threshold == 0 (default) or binary_cut is True, all pixels are processed.
      2. Invert alpha (if invert is True, applied to masked pixels only).
      3. Normalize: remap [img_min, img_max] → [clamp_min, clamp_max].
         The existing alpha range of the processed pixels is stretched to exactly
         fill [clamp_min, clamp_max], so the output minimum is always clamp_min and
         the output maximum is always clamp_max when the source has varied alpha.
         When clamp_min == clamp_max every processed pixel gets that exact value.
         When the source is uniform (all processed pixels have the same alpha), that
         value is clamped into [clamp_min, clamp_max] — guaranteeing the output is
         always within the user's specified range regardless of the source value.
      4. Binary threshold cut (if binary_cut is True): pixels >= threshold → 255,
         else → 0 (applied to ALL pixels; threshold is the hard-cut split point here).
      5. Clamp to [clamp_min, clamp_max] (safety net).

    Args:
        threshold:  Protect pixels with alpha >= this value from being changed
                    (0 = process all pixels).  When binary_cut is True this becomes
                    the hard-cut split point instead.
        invert:     Invert alpha before normalizing (applied to processed pixels).
        clamp_min:  Target range minimum (0–255).  The darkest processed pixel maps
                    to this value; for uniform sources the value is clamped to this
                    floor if it falls below it.
        clamp_max:  Target range maximum (0–255).  The brightest processed pixel maps
                    to this value; for uniform sources the value is clamped to this
                    ceiling if it exceeds it.
        binary_cut: When True, apply a hard 0/255 split at the threshold after normalizing.
    """
    _converted = img.mode != "RGBA"
    if _converted:
        _orig = img
        img = img.convert("RGBA")
        _orig.close()
    try:
        try:
            arr = np.array(img, dtype=np.int32)
        except MemoryError:
            w, h = img.size
            raise MemoryError(
                f"Not enough memory to process {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels). Try a smaller image."
            )
        alpha = arr[:, :, 3].copy()

        # Step 1: Build processing mask.
        # When threshold > 0 with no binary_cut, protect pixels at/above threshold.
        # When threshold == 0 or binary_cut is True, process all pixels.
        if threshold > 0 and not binary_cut:
            proc_mask = alpha < threshold
        else:
            proc_mask = np.ones(alpha.shape, dtype=bool)

        # Step 2: Invert (apply to masked pixels only)
        if invert:
            alpha[proc_mask] = 255 - alpha[proc_mask]

        # Step 3: Normalize — remap [img_min, img_max] → [target_lo, target_hi].
        # The source range is stretched to exactly fill the target range so that
        # the output minimum is always target_lo and the output maximum is always
        # target_hi whenever the source has varied alpha (img_min < img_max).
        # When target_lo == target_hi every processed pixel gets that exact value.
        # When img_min == img_max (uniform source), the single value is clamped
        # into [target_lo, target_hi] so the output is always within the user's
        # specified range (above-Max → Max, below-Min → Min, in-range → unchanged).
        target_lo = min(clamp_min, clamp_max)
        target_hi = max(clamp_min, clamp_max)
        alpha_sel = alpha[proc_mask]
        if alpha_sel.size > 0:
            img_min = int(alpha_sel.min())
            img_max = int(alpha_sel.max())
            if target_lo == target_hi:
                alpha[proc_mask] = target_lo
            elif img_max > img_min:
                alpha[proc_mask] = np.round(
                    target_lo
                    + (alpha_sel - img_min).astype(np.float32)
                    * (target_hi - target_lo)
                    / (img_max - img_min)
                ).astype(np.int32)
            else:
                # Uniform source: clamp the single value into [target_lo, target_hi].
                # This guarantees the output is always within the user's Min/Max range
                # regardless of where the uniform value falls on the 0-255 scale.
                alpha[proc_mask] = max(target_lo, min(target_hi, img_min))

        # Step 4: Binary threshold cut (hard 0/255 split, applied to ALL pixels;
        # threshold is the split point here, not a selection gate).
        if binary_cut:
            alpha = np.where(alpha >= threshold, 255, 0)

        # Step 5: Clamp (safety net).
        # When a threshold filter is active, only clamp the processed pixels so
        # that protected pixels keep their original values (which may exceed target_hi).
        if threshold > 0 and not binary_cut:
            alpha[proc_mask] = np.clip(alpha[proc_mask], target_lo, target_hi)
        else:
            alpha = np.clip(alpha, target_lo, target_hi)

        arr[:, :, 3] = alpha.astype(np.uint8)
        return Image.fromarray(arr.astype(np.uint8), "RGBA")
    finally:
        if _converted:
            img.close()


# ---------------------------------------------------------------------------
# Batch helpers
# ---------------------------------------------------------------------------

def apply_rgba_adjust(
    img: Image.Image,
    red_delta: int = 0,
    green_delta: int = 0,
    blue_delta: int = 0,
    alpha_delta: int = 0,
    red_clamp: tuple = (0, 255),
    green_clamp: tuple = (0, 255),
    blue_clamp: tuple = (0, 255),
    alpha_clamp: tuple = (0, 255),
) -> Image.Image:
    """Apply per-channel R/G/B/A deltas to a PIL image.

    Each delta shifts the channel value by the given signed integer offset.
    Clamp tuples define the allowed output range for each channel.
    Returns the modified image in RGBA mode.
    """
    _converted = img.mode != "RGBA"
    if _converted:
        _orig = img
        img = img.convert("RGBA")
        _orig.close()
    try:
        try:
            arr = np.array(img, dtype=np.int32)
        except MemoryError:
            w, h = img.size
            raise MemoryError(
                f"Not enough memory to adjust {w}×{h} image "
                f"({w * h / 1_000_000:.1f} megapixels). Try a smaller image."
            )
        arr[:, :, 0] = np.clip(arr[:, :, 0] + red_delta,   *red_clamp)
        arr[:, :, 1] = np.clip(arr[:, :, 1] + green_delta, *green_clamp)
        arr[:, :, 2] = np.clip(arr[:, :, 2] + blue_delta,  *blue_clamp)
        arr[:, :, 3] = np.clip(arr[:, :, 3] + alpha_delta, *alpha_clamp)
        return Image.fromarray(arr.astype(np.uint8), "RGBA")
    finally:
        if _converted:
            img.close()


def apply_alpha_postprocess(img: Image.Image, manual_params: Optional[dict]) -> Image.Image:
    """Apply optional RGBA deltas, channel edits, and transparent-edge cleanup."""
    manual = manual_params or {}
    current = img
    owned = False

    def replace_with(processed):
        nonlocal current, owned
        if owned:
            current.close()
        current = processed
        owned = True

    try:
        rgb = manual.get("rgb")
        if rgb and any(rgb.get(channel) for channel in ("r", "g", "b", "a")):
            replace_with(apply_rgba_adjust(
                current,
                red_delta=rgb.get("r", 0),
                green_delta=rgb.get("g", 0),
                blue_delta=rgb.get("b", 0),
                alpha_delta=rgb.get("a", 0),
            ))

        operation = manual.get("channel_operation")
        if operation:
            reference = None
            try:
                reference_path = operation.get("reference_path")
                if reference_path:
                    reference = load_image(reference_path)
                replace_with(apply_channel_operation(
                    current,
                    operation.get("source", ""),
                    operation.get("target", ""),
                    operation=operation.get("operation", "copy"),
                    reference=reference,
                ))
            finally:
                if reference is not None:
                    reference.close()

        radius = manual.get("edge_cleanup_radius", 0)
        if radius:
            replace_with(cleanup_transparent_edges(current, radius=radius))
    except Exception:
        if owned:
            current.close()
        raise

    return current if owned else img


def collect_files(
    paths: list[str],
    extensions: Optional[set] = None,
    recursive: bool = True,
) -> list[str]:
    """Expand a list of files/directories into individual file paths."""
    if extensions is None:
        extensions = SUPPORTED_READ
    result = []
    for p in paths:
        p = os.path.normpath(p)
        if os.path.isfile(p):
            if Path(p).suffix.lower() in extensions:
                result.append(p)
        elif os.path.isdir(p):
            if recursive:
                for root, _, files in os.walk(p):
                    for f in files:
                        if Path(f).suffix.lower() in extensions:
                            result.append(os.path.join(root, f))
            else:
                for f in os.listdir(p):
                    fp = os.path.join(p, f)
                    if os.path.isfile(fp) and Path(f).suffix.lower() in extensions:
                        result.append(fp)
    return result
