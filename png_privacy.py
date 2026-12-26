"""Studio 单张静态 PNG 的无损分享模式。图片数据不经解码再编码。"""
import io
import os
import struct
import tempfile
import zlib

from PIL import Image


_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# 只保留还原像素、透明度和显示颜色/比例用的块。文本、EXIF、XMP、厂商私有块一律不带出。
_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"bKGD", b"pHYs", b"sBIT",
         b"sRGB", b"gAMA", b"cHRM", b"iCCP", b"cICP", b"mDCV", b"cLLI"}


def strip_png(data: bytes) -> bytes:
    """仅复制允许的完整 PNG 块（包括原始 IDAT 和 CRC），不降位深、不转换色彩。"""
    if not data.startswith(_SIGNATURE):
        raise ValueError("配方混淆只支持 PNG 原图")
    buf = memoryview(data)
    pos = len(_SIGNATURE)
    kept = [_SIGNATURE]
    has_pixels = False
    while pos + 12 <= len(buf):
        length, tag = struct.unpack_from(">I4s", buf, pos)
        end = pos + 12 + length
        if end > len(buf) or zlib.crc32(buf[pos + 4:end - 4]) != struct.unpack_from(">I", buf, end - 4)[0]:
            raise ValueError("PNG 数据不完整或校验失败")
        if (pos == 8) != (tag == b"IHDR") or (tag == b"IHDR" and length != 13):
            raise ValueError("PNG 文件头无效")
        if tag in _KEEP:
            kept.append(buf[pos:end])
        elif not (tag[0] & 0x20) or tag in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("不支持的 PNG 关键块或动画，未输出文件")
        if tag == b"IDAT":
            has_pixels = True
        if tag == b"IEND":
            if length or not has_pixels:
                raise ValueError("PNG 图像数据无效")
            return b"".join(kept)  # 不复制 IEND 之后的尾随数据
        pos = end
    raise ValueError("PNG 文件缺少结束块")


def save_private_png(dst: str, data: bytes) -> tuple[int, int]:
    """仅在内存里接触带配方的原始数据；失败必须报错，禁止降级到保存原图。"""
    clean = strip_png(data)
    with Image.open(io.BytesIO(clean)) as image:
        image.load()
        size = image.size
    part = tempfile.NamedTemporaryFile(dir=os.path.dirname(dst), suffix=".part", delete=False)
    try:
        with part:
            part.write(clean)
        os.replace(part.name, dst)
    finally:
        if os.path.exists(part.name):
            os.unlink(part.name)
    return size
