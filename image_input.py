"""Prepare one untrusted image as a metadata-free, content-addressed ComfyUI input."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import tempfile

from PIL import Image, ImageOps

MAX_BYTES = 24 * 1024 * 1024
HIRES_MAX_BYTES = 256 * 1024 * 1024
EDGES = (0, 768, 1024, 1280, 1536, 1920, 2048)


def input_name(digest: str, *, hires: bool) -> str:
    return f"studio_hires/src_{digest}.png" if hires else f"studio_img2img/{digest}.png"


def prepare(stream, edge: int, *, hires: bool = False) -> tuple[bytes, dict]:
    if edge not in EDGES:
        raise ValueError("请选择有效的输出长边")
    try:
        if hires:
            # UploadFile 是可定位的临时文件，避免把整个大图重复读入内存。
            from hires_tiles import open_large
            if stream.seek(0, os.SEEK_END) > HIRES_MAX_BYTES:
                raise ValueError("放大源图不能超过 256 MiB")
            reader = open_large(stream)
        else:
            data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("参考图不能超过 24 MiB")
            reader = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP"))
        with reader as src:
            w, h = src.size
            if not hires and (min(w, h) < 64 or max(w, h) > 8192 or w*h > 32_000_000):
                raise ValueError("参考图短边至少 64，长边最多 8192，总像素不能超过 3200 万")
            if getattr(src, "n_frames", 1) != 1:
                raise ValueError("请使用单张静态图片")
            oriented = src if src.getexif().get(274, 1) == 1 else ImageOps.exif_transpose(src)
            w, h = oriented.size
            # Flatten transparency deliberately instead of letting hidden RGB data through.
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                rgba = oriented.convert("RGBA")
                rgb = Image.new("RGB", (w, h), "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = oriented.convert("RGB")
    except (OSError, SyntaxError, Image.DecompressionBombError, EOFError) as exc:
        raise ValueError("图片损坏或格式不支持，请上传静态 PNG、JPEG 或 WebP") from exc
    # AI 放大直接使用纠正方向后的原始像素；仅图生图才规划潜空间尺寸。
    fw, fh = w, h
    if not hires:
        target = edge or min(2048, max(w, h))
        # Round halves upward, matching the preview's Math.round.
        fw, fh = (int(n * target / max(w, h) / 16 + 0.5) * 16 for n in (w, h))
        if min(fw, fh) < 64:
            raise ValueError("输出短边不足 64，请选择更大的长边或先裁剪参考图")
    rgb.info.clear()
    buf = io.BytesIO()
    rgb.save(buf, format="PNG", compress_level=1)
    pixels = buf.getvalue()
    digest = hashlib.sha256(pixels).hexdigest()
    return pixels, dict(input=input_name(digest, hires=hires), sha256=digest,
                        fromW=w, fromH=h, w=fw, h=fh)


def stage(root: str, pixels: bytes, meta: dict, *, hires: bool = False):
    """No user filenames or arbitrary paths; never overwrite an existing staged input."""
    base = Path(root).resolve()
    digest = hashlib.sha256(pixels).hexdigest()
    name = input_name(digest, hires=hires)
    if meta["input"] != name or meta["sha256"] != digest:
        raise ValueError("输入图片校验失败")
    dest = base / "input" / name
    folder = dest.parent
    if not base.is_dir() or folder.resolve() != folder:
        raise ValueError("请先在设置中指定本机 ComfyUI 目录，并检查 input 是否为普通目录")
    folder.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(dest):
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as temp:
            path = Path(temp.name)
        try:
            path.write_bytes(pixels)
            if os.name == "nt":
                os.rename(path, dest)
            else:
                os.link(path, dest)
        except FileExistsError:
            pass  # Another request may have finished staging the same image.
        finally:
            path.unlink(missing_ok=True)
    if (dest.resolve() != dest or not dest.is_file() or dest.stat().st_nlink != 1
            or dest.stat().st_size != len(pixels) or hashlib.sha256(dest.read_bytes()).hexdigest() != digest):
        raise ValueError(f"输入副本冲突，请检查 ComfyUI/input/{folder.name}，已有文件未覆盖")
