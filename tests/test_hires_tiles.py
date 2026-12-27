"""Offline tests for the bounded, row-wise high-resolution image assembler."""
import io
import struct
import sys
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hires_tiles import boxes, merge, open_large


def grid(w, h, tw, th, overlap):
    return dict(width=w, height=h, tileW=tw, tileH=th, overlap=overlap)


def encoded(im, fmt="PNG", **kwargs):
    stream = io.BytesIO()
    im.save(stream, fmt, **kwargs)
    return stream.getvalue()


def test_grid_follows_comfy_stride_and_shifts_last_row_and_column():
    assert boxes(grid(185, 137, 100, 96, 24)) == [
        (0, 0, 100, 96), (76, 0, 176, 96), (85, 0, 185, 96),
        (0, 41, 100, 137), (76, 41, 176, 137), (85, 41, 185, 137)]
    assert boxes(grid(40, 32, 128, 96, 0)) == [(0, 0, 40, 32)]
    assert [b[0] for b in boxes(grid(145, 100, 100, 100, 90))] == [0, 25, 45]
    assert boxes(grid(16384, 16384, 2048, 2048, 128))[-1] == (14336, 14336, 16384, 16384)


@pytest.mark.parametrize("key,value", [
    ("width", 16385), ("height", 0), ("tileW", -1), ("tileH", True), ("overlap", -5), ("width", 15.5),
])
def test_grid_rejects_invalid_dimensions(key, value):
    with pytest.raises(ValueError):
        boxes({**grid(256, 256, 128, 128, 10), key: value})


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("layout", [grid(322, 295, 144, 151, 75), grid(242, 197, 256, 116, 0),
                                    grid(198, 74, 198, 74, 0)])
def test_exact_reconstruction_and_no_external_metadata(layout, mode, tmp_path):
    wh = layout["width"], layout["height"]
    pixels = bytes((i * 137 + i // 256) % 256 for i in range(wh[0]*wh[1]*len(mode)))
    source = Image.frombytes(mode, wh, pixels)
    info = PngImagePlugin.PngInfo()
    info.add_itxt("prompt", "sensitive parameters")
    visited, coords = [], boxes(layout)

    def load(i):
        visited.append(i)
        return encoded(source.crop(coords[i]), pnginfo=info)

    dst = tmp_path / "private.png"
    assert merge(layout, load, dst) == wh
    assert visited == list(range(len(coords)))
    assert b"sensitive parameters" not in dst.read_bytes()
    with Image.open(dst) as im:
        im.verify()
    with Image.open(dst) as im:
        assert im.mode == mode and not im.info and im.tobytes() == pixels


def test_linear_feather_in_both_directions_uses_shifted_overlap(tmp_path):
    layout = grid(120, 120, 80, 80, 10)  # true overlap is 40, not 10
    colors = [(0, 0, 41), (255, 0, 41), (0, 255, 41), (255, 255, 41)]
    dst = tmp_path / "gradient.png"
    merge(layout, lambda i: encoded(Image.new("RGB", (80, 80), colors[i])), dst)
    with Image.open(dst) as im:
        for x in range(120):
            v = max(0, min(255, round((x - 40 + 0.5) / 40 * 255)))
            assert im.getpixel((x, x)) == (v, v, 41)


def test_metadata_replacement_and_thumbnail_at_16k_width(tmp_path):
    layout = grid(16384, 128, 1024, 96, 16)
    blob = encoded(Image.new("RGBA", (1024, 96), (30, 63, 233, 182)))
    dst, thumb = tmp_path / "宽图.png", tmp_path / "预览.jpg"
    info = PngImagePlugin.PngInfo()
    info.add_itxt("krea_studio", "分块记录", zip=True)
    info.add_text("id", "42")
    info.add(b"prIv", b"private data", after_idat=True)
    assert merge(layout, lambda i: blob, dst, pnginfo=info, thumb=thumb) == (16384, 128)
    with open_large(dst) as im:
        im.load()
        assert im.getpixel((16383, 127)) == (30, 63, 233, 182)
        assert im.text == {"krea_studio": "分块记录", "id": "42"}
    assert dst.read_bytes().index(b"prIv") > dst.read_bytes().index(b"IDAT")
    with Image.open(thumb) as im:
        assert im.size == (960, 8) and im.format == "JPEG"


@pytest.mark.parametrize("problem", ["absent", "short", "damaged", "size", "gray", "rgba", "jpeg", "animated"])
def test_bad_tile_leaves_no_partial_output(problem, tmp_path):
    layout = grid(128, 128, 64, 64, 0)
    src = Image.new("RGB", (64, 64), "red")
    blob = encoded(src)
    tiles = [blob] * 3
    if problem == "short":
        tiles.append(blob[:-1])
    if problem == "damaged":
        tiles.append(blob[:-13] + bytes([blob[-13] ^ 1]) + blob[-12:])
    if problem == "size":
        tiles.append(encoded(src.resize((63, 64))))
    if problem == "gray":
        tiles.append(encoded(src.convert("L")))
    if problem == "rgba":
        tiles.append(encoded(src.convert("RGBA")))
    if problem == "jpeg":
        tiles.append(encoded(src, "JPEG"))
    if problem == "animated":
        tiles.append(encoded(src, save_all=True, append_images=[Image.new("RGB", (64, 64), "blue")]))
    with pytest.raises(ValueError, match="4"):
        merge(layout, tiles.__getitem__, tmp_path / "bad.png", thumb=tmp_path / "bad.jpg")
    assert not list(tmp_path.iterdir())


def test_no_overwrite_even_when_another_writer_finishes_during_assembly(tmp_path):
    dst = tmp_path / "output.png"
    blob = encoded(Image.new("RGB", (64, 64)))

    def load(i):
        dst.write_bytes(b"other writer")
        return blob

    for callback in (load, lambda i: pytest.fail("must reject before fetching tiles")):
        with pytest.raises(FileExistsError):
            merge(grid(64, 64, 64, 64, 0), callback, dst)
        assert dst.read_bytes() == b"other writer" and list(tmp_path.iterdir()) == [dst]


def test_thumbnail_never_replaces_existing_or_invalidates_main_file(tmp_path):
    blob = encoded(Image.new("RGB", (64, 64)))
    thumb = tmp_path / "exists.jpg"
    thumb.write_bytes(b"keep")
    for i, path in enumerate((thumb, tmp_path / "missing" / "preview.jpg")):
        dst = tmp_path / f"output-{i}.png"
        merge(grid(64, 64, 64, 64, 0), lambda _: blob, dst, thumb=path)
        with Image.open(dst) as im:
            im.verify()
    assert thumb.read_bytes() == b"keep"


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_open_large_keeps_caller_stream_open(fmt):
    data = io.BytesIO(encoded(Image.new("RGB", (73, 89)), fmt))
    data.seek(6)
    with open_large(data) as im:
        assert im.format == fmt and im.size == (73, 89)
        im.load()
    assert not data.closed


def test_open_large_enforces_header_limits_locally_before_decoding():
    # Dimension-only fixture, intentionally no pixel payload: never allocate a gigabyte in CI.
    def header(w, h):
        f = io.BytesIO()
        f.write(b"\x89PNG\r\n\x1a\n")
        PngImagePlugin.putchunk(f, b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        PngImagePlugin.putchunk(f, b"IDAT")
        PngImagePlugin.putchunk(f, b"IEND")
        return f

    limit = Image.MAX_IMAGE_PIXELS
    with open_large(header(16384, 16384)) as im:
        assert im.size == (16384, 16384) and Image.MAX_IMAGE_PIXELS == limit
    src = Image.new("RGB", (64, 64), "red")
    animation = encoded(src, save_all=True, append_images=[Image.new("RGB", (64, 64), "blue")])
    for file in [header(16385, 128), header(63, 1024), io.BytesIO(animation), io.BytesIO(b"not png")]:
        with pytest.raises(ValueError), open_large(file):
            pytest.fail("invalid file should not be opened")
        assert not file.closed and Image.MAX_IMAGE_PIXELS == limit
