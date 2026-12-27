"""Streaming feathered PNG assembly for ComfyUI's SplitImageToTileList outputs."""
from __future__ import annotations

import io
import os
import struct
import tempfile
import zlib
from contextlib import contextmanager, nullcontext
from pathlib import Path

from PIL import Image, ImageChops, JpegImagePlugin, PngImagePlugin, WebPImagePlugin

_PNG = b"\x89PNG\r\n\x1a\n"
_EDGE = 16384
_LINES = 64


def _static(im):
    return getattr(im, "n_frames", 1) == 1 and getattr(im, "custom_mimetype", None) != "image/apng"


@contextmanager
def open_large(path):
    """Open a bounded static PNG, JPEG or WebP without changing Pillow's process-wide limit.

    Accept a path or a caller-owned seekable binary stream. Invalid headers, sizes or
    animation raise ValueError; IO/decode errors can also raise OSError. Decoding is lazy.
    """
    with (nullcontext(path) if hasattr(path, "read") else open(path, "rb")) as stream:
        stream.seek(0)
        header = stream.read(12)
        stream.seek(0)
        if header.startswith(_PNG):
            reader = PngImagePlugin.PngImageFile
        elif header.startswith(b"\xff\xd8\xff"):
            reader = JpegImagePlugin.JpegImageFile
        elif header[:4] == b"RIFF" and header[8:12] == b"WEBP":
            reader = WebPImagePlugin.WebPImageFile
        else:
            raise ValueError("请使用 PNG、JPEG 或 WebP 静态图片")
        try:
            image = reader(stream)
        except (SyntaxError, EOFError, Image.DecompressionBombError) as exc:
            raise ValueError("图片文件头损坏") from exc
        with image:
            if min(image.size) < 64 or max(image.size) > _EDGE:
                raise ValueError("图片宽高须为 64–16384 像素")
            if not _static(image):
                raise ValueError("只支持静态图片")
            yield image


def _axis(length, tile, overlap):
    # Match ComfyUI, including its quarter-tile minimum stride and shifted last tile.
    stride = max(1, round(max(tile * 0.25, tile - overlap)))
    end = min(tile, length)
    while True:
        yield max(0, end - tile), end
        if end == length:
            break
        end = min(length, end + stride)


def _grid(layout):
    if not isinstance(layout, dict):
        raise ValueError("分块参数无效")
    dims = tuple(layout.get(key) for key in ("width", "height", "tileW", "tileH"))
    overlap = layout.get("overlap")
    if (any(type(n) is not int or not 1 <= n <= _EDGE for n in dims)
            or type(overlap) is not int or not 0 <= overlap <= _EDGE):
        raise ValueError("分块尺寸或重叠像素无效")
    w, h, tw, th = dims
    xs, ys = list(_axis(w, tw, overlap)), list(_axis(h, th, overlap))
    if len(xs) * len(ys) > 1024 * 1024:
        raise ValueError("分块数量过多")
    return xs, ys


def boxes(layout: dict) -> list[tuple[int, int, int, int]]:
    """Return ComfyUI's row-major, right/bottom-exclusive tile rectangles."""
    xs, ys = _grid(layout)
    return [(x0, y0, x1, y1) for y0, y1 in ys for x0, x1 in xs]


def _tile(data, size, index):
    try:
        if (not isinstance(data, bytes) or not data.startswith(_PNG)
                or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")):
            raise ValueError("缺少完整的 PNG 数据")
        with io.BytesIO(data) as stream:
            with PngImagePlugin.PngImageFile(stream) as src:
                if src.size != size or not _static(src):
                    raise ValueError(f"需要 {size[0]}×{size[1]} 静态 PNG")
                if src.mode not in ("RGB", "RGBA") or data[24] != 8 or "transparency" in src.info:
                    raise ValueError("需要 8 位 RGB 或 RGBA")
                src.verify()
            stream.seek(0)
            image = PngImagePlugin.PngImageFile(stream)
            image.load()
            image.info.clear()
            return image
    except (ValueError, SyntaxError, OSError, EOFError, Image.DecompressionBombError) as exc:
        raise ValueError(f"第 {index + 1} 块图片无效：{exc}") from exc


def _ramp(n):
    # Pixel centres, not endpoints: a one-pixel overlap still gets a 50/50 blend.
    return bytes(round(255 * (i + 0.5) / n) for i in range(n))


def _row(xs, height, row, load, mode):
    """Blend one horizontal row. Only the current tile and this row are decoded."""
    band = None
    for col, (left, right) in enumerate(xs):
        index = row * len(xs) + col
        try:
            data = load(index)
        except (IndexError, KeyError, StopIteration) as exc:
            raise ValueError(f"缺少第 {index + 1} 块图片") from exc
        image = _tile(data, (right - left, height), index)
        del data
        if mode and image.mode != mode:
            raise ValueError(f"第 {index + 1} 块图片颜色通道不一致")
        if len(xs) == 1:
            return image
        if band is None:
            mode = image.mode
            band = Image.new(mode, (xs[-1][1], height))
        overlap = xs[col - 1][1] - left if col else 0
        if overlap:
            ramp = _ramp(overlap) + b"\xff" * (image.width - overlap)
            mask = Image.frombytes("L", (image.width, 1), ramp).resize(image.size, Image.Resampling.NEAREST)
            band.paste(image, (left, 0), mask)
            mask.close()
        else:
            band.paste(image, (left, 0))
        image.close()
    return band


@contextmanager
def _new_file(dst):
    """Publish a complete file without a check-then-replace race."""
    dst = Path(dst)
    if os.path.lexists(dst):
        raise FileExistsError(str(dst))
    part = tempfile.NamedTemporaryFile(dir=dst.parent, suffix=".part", delete=False)
    try:
        with part:
            yield part
        if os.name == "nt":
            os.rename(part.name, dst)  # Windows rename refuses an existing destination.
        else:
            os.link(part.name, dst)
    finally:
        Path(part.name).unlink(missing_ok=True)


def _metadata(fp, pnginfo, after=False):
    if pnginfo is not None:
        for tag, payload, *flags in pnginfo.chunks:
            if (len(tag) == 4 and tag[:1].islower() and tag not in (b"acTL", b"fcTL", b"fdAT", b"tRNS")
                    and bool(flags and flags[0]) == after):
                PngImagePlugin.putchunk(fp, tag, payload)


def _write_lines(fp, compressor, piece):
    # PNG Sub filter: keep the zlib stream continuous across the small row bands.
    shifted = ImageChops.offset(piece, 1, 0)
    shifted.paste(0, (0, 0, 1, piece.height))
    raw = memoryview(ImageChops.subtract_modulo(piece, shifted).tobytes())
    stride = len(raw) // piece.height
    for pos in range(0, len(raw), stride):
        chunk = compressor.compress(b"\x01" + raw[pos:pos + stride])
        if chunk:
            PngImagePlugin.putchunk(fp, b"IDAT", chunk)


def _strips(xs, ys, load):
    """Yield contiguous, fully feathered strips. The consumer owns each crop."""
    width = xs[-1][1]
    mode, tail = None, []
    for row, (top, bottom) in enumerate(ys):
        with _row(xs, bottom - top, row, load, mode) as band:
            mode = band.mode
            if tail:
                ramp = _ramp(ys[row - 1][1] - top)[::-1]
                for offset, previous in tail:
                    values = ramp[offset:offset + previous.height]
                    mask = Image.frombytes("L", (1, previous.height), values)
                    band.paste(previous, (0, offset), mask.resize(previous.size, Image.Resampling.NEAREST))
                    previous.close()
                tail.clear()
            emit = (ys[row + 1][0] if row + 1 < len(ys) else bottom) - top
            for y in range(0, emit, _LINES):
                yield top + y, band.crop((0, y, width, min(emit, y + _LINES)))
            for y in range(emit, band.height, _LINES):
                tail.append((y - emit, band.crop((0, y, width, min(band.height, y + _LINES)))))


def merge(layout: dict, load, dst: str, pnginfo=None, *, thumb=None, patches=(), finish=None) -> tuple[int, int]:
    """Fetch each PNG once, feather on actual overlaps, then publish losslessly.

    A row can be flushed up to the next row's starting y. Only its remaining
    overlap is retained, in small strips, never the complete output canvas.
    """
    xs, ys = _grid(layout)
    width, height = xs[-1][1], ys[-1][1]
    mode, preview = None, None
    if thumb and not os.path.lexists(thumb):
        scale = min(1, 960 / max(width, height))
        preview = Image.new("RGB", (max(1, round(width * scale)), max(1, round(height * scale))))
    strips = _strips(xs, ys, load)
    if finish is not None:
        strips = finish(strips)
    compressor = zlib.compressobj(3)
    with _new_file(dst) as fp:
        for top, piece in strips:
            if mode is None:
                mode = piece.mode
                fp.write(_PNG)
                PngImagePlugin.putchunk(fp, b"IHDR", struct.pack(
                    ">IIBBBBB", width, height, 8, 6 if mode == "RGBA" else 2, 0, 0, 0))
                _metadata(fp, pnginfo)
            with piece:
                bottom = top + piece.height
                # Native iris patches always win, after both ramps and any finishing.
                for px, py, patch, mask in patches:
                    if top < py+patch.height and bottom > py:
                        piece.paste(patch, (px, py-top), mask)
                _write_lines(fp, compressor, piece)
                if preview is not None:
                    try:
                        y0, y1 = (round(v * preview.height / height) for v in (top, bottom))
                        if y1 > y0:
                            preview.paste(piece.resize((preview.width, y1-y0), Image.Resampling.LANCZOS), (0, y0))
                    except Exception:
                        preview = None  # The thumbnail is optional, never lose a completed render.
        PngImagePlugin.putchunk(fp, b"IDAT", compressor.flush())
        _metadata(fp, pnginfo, after=True)
        PngImagePlugin.putchunk(fp, b"IEND")
    if preview is not None:
        try:
            with _new_file(thumb) as fp:
                preview.save(fp, "JPEG", quality=88, optimize=True)
        except Exception:
            pass
    return width, height
