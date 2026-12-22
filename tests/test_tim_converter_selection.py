import struct

import pytest
from PIL import Image
from PyQt6.QtWidgets import QApplication

from src.core.file_converter import convert_file
from src.core.tim_handler import TimError
from src.core.worker import ConverterWorker


def _indexed_tim(colors):
    palette = [entry for color in colors for entry in [color] * 16]
    return (
        struct.pack("<II", 0x10, 8)
        + struct.pack("<IHHHH", 12 + len(palette) * 2, 0, 0, 16, len(colors))
        + struct.pack(f"<{len(palette)}H", *palette)
        + struct.pack("<IHHHH", 14, 0, 0, 1, 1)
        + b"\0\0"
    )


def test_convert_tim_palette_and_ignore_option_for_other_inputs(tmp_path):
    source = tmp_path / "source.tim"
    source.write_bytes(_indexed_tim([0x001F, 0x03E0]))
    for index, expected in [(None, (248, 0, 0, 255)), (1, (0, 248, 0, 255))]:
        output = tmp_path / f"{index}.png"
        convert_file(str(source), str(output), "PNG", tim_palette_index=index)
        with Image.open(output) as image:
            assert image.getpixel((0, 0)) == expected

    png = tmp_path / "input.png"
    Image.new("RGB", (1, 1), "blue").save(png)
    convert_file(str(png), str(tmp_path / "copy.png"), "PNG", tim_palette_index=1)
    with Image.open(tmp_path / "copy.png") as image:
        assert image.getpixel((0, 0)) == (0, 0, 255)
    with pytest.raises(TimError, match="out of range"):
        convert_file(str(source), str(tmp_path / "bad.png"), "PNG", tim_palette_index=2)
    direct = tmp_path / "direct.tim"
    direct.write_bytes(struct.pack("<IIIHHHHH", 0x10, 2, 14, 0, 0, 1, 1, 0x001F))
    with pytest.raises(TimError, match="requires an indexed image"):
        convert_file(str(direct), str(tmp_path / "direct.png"), "PNG", tim_palette_index=0)


def test_worker_mixed_batch_uses_selected_palette_for_alpha_and_conversion(tmp_path):
    app = QApplication.instance() or QApplication([])
    selected = tmp_path / "selected.tim"
    selected.write_bytes(_indexed_tim([0x001F, 0]))
    missing = tmp_path / "missing.tim"
    missing.write_bytes(_indexed_tim([0x001F]))
    direct = tmp_path / "direct.tim"
    direct.write_bytes(struct.pack("<IIIHHHHH", 0x10, 2, 14, 0, 0, 1, 1, 0x001F))
    png = tmp_path / "other.png"
    Image.new("RGB", (1, 1), "blue").save(png)
    output = tmp_path / "output"
    worker = ConverterWorker(
        [str(selected), str(missing), str(direct), str(png)],
        "JPEG", ".jpg", output_dir=str(output), tim_palette_index=1,
    )
    results = {}
    worker.file_done.connect(lambda path, success, message: results.update({path: (success, message)}))
    worker.run()
    app.processEvents()
    assert results[str(selected)][0]
    assert results[str(png)][0]
    assert "out of range" in results[str(missing)][1]
    assert "requires an indexed image" in results[str(direct)][1]
    assert not results[str(missing)][0] and not results[str(direct)][0]
    with Image.open(output / "selected.png") as image:
        assert image.getpixel((0, 0)) == (0, 0, 0, 0)
    assert (output / "other.jpg").exists()
    assert not (output / "missing.jpg").exists()
    assert not (output / "direct.jpg").exists()
