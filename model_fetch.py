"""One pinned model asset: resume, verify, then publish without replacement."""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import re
import stat
from threading import Event
from typing import Callable
from urllib.parse import urljoin, urlsplit

import requests

from model_catalog import Asset, CATALOG

_MEDIAPIPE_URLS = frozenset(asset.url for asset in CATALOG["localpaint"])


class Cancelled(Exception):
    pass


def partial(dest: Path) -> Path:
    return dest.with_name(dest.name + ".k2.part")


def _check(cancel):
    if cancel.is_set():
        raise Cancelled("下载已取消")


def _official(url, *, initial):
    # Deliberately do not trust arbitrary buckets or redirects on this host.
    if initial and url in _MEDIAPIPE_URLS:
        return
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme == "https" and parsed.port in (None, 443) and parsed.username is None
                and not re.search(r"[\s\\]", url)
                and (host == "huggingface.co" or (not initial and host.endswith((".hf.co", ".huggingface.co"))))):
            return
    except ValueError:
        pass
    raise ValueError("非官方 HTTPS 下载地址，已停止")


def _get(session, url, offset, cancel):
    # Re-check every redirect before making the next request. Keep requests' system proxy settings.
    headers = {"Accept-Encoding": "identity", "Cache-Control": "no-cache"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    for hop in range(6):
        _check(cancel)
        _official(url, initial=not hop)
        response = session.get(url, headers=headers, allow_redirects=False, stream=True, timeout=(10, 25))
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        with response:
            target = response.headers.get("Location")
            if not target:
                raise ValueError("官方下载重定向缺少地址")
            try:
                url = urljoin(url, target)
            except ValueError:
                raise ValueError("官方下载重定向地址无效") from None
    raise ValueError("官方下载重定向次数过多")


def _segment(response, offset, size):
    """Return validated [start, end); never append a full response to a partial file."""
    start, end = 0, size
    headers = response.headers
    if response.status_code == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("Content-Range", ""), re.I)
        if not match:
            raise ValueError("官方服务器未返回有效的断点范围")
        start, last, total = map(int, match.groups())
        end = last + 1
        if start != offset or not start < end <= size or total != size:
            raise ValueError("断点范围与模型不符，已保留缓存")
    elif response.status_code != 200:
        raise ValueError(f"官方下载失败（HTTP {response.status_code}）")
    if headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ValueError("服务器返回了压缩内容，无法安全续传")
    if headers.get("Content-Length", str(end - start)) != str(end - start):
        raise ValueError("官方服务器返回的文件长度与清单不符")
    return start, end


def _transfer(file, asset, cancel, progress):
    offset = file.seek(0, os.SEEK_END)
    if offset > asset.size:
        raise ValueError("下载缓存大于预期文件，请先移走冲突的 .k2.part 文件")
    progress(offset)
    retries, full = 0, False
    with requests.Session() as session:
        while file.tell() < asset.size:
            offset = 0 if full else file.tell()
            try:
                with _get(session, asset.url, offset, cancel) as response:
                    _check(cancel)
                    if offset and response.status_code == 416:
                        full = True  # Some CDN endpoints reject range requests entirely.
                        continue
                    if response.status_code in (408, 429, 500, 502, 503, 504):
                        raise requests.ConnectionError(response=response)
                    start, end = _segment(response, offset, asset.size)
                    if start == 0 and file.tell():
                        file.seek(0)
                        file.truncate()
                        progress(0)
                    full = False
                    for chunk in response.iter_content(1024 * 1024):
                        _check(cancel)
                        if file.tell() + len(chunk) > end:
                            raise ValueError("收到的数据超出预期长度，已停止下载")
                        file.write(chunk)
                        progress(file.tell())
                        _check(cancel)
                    if file.tell() != end:
                        raise requests.ConnectionError("断点数据不完整")
            except requests.RequestException as exc:
                _check(cancel)
                if retries >= 2:
                    # Exception strings may contain signed CDN query parameters.
                    code = getattr(getattr(exc, "response", None), "status_code", None)
                    reason = f"HTTP {code}" if code else "网络超时或连接中断"
                    raise ValueError(f"官方下载失败：{reason}，可重试续传") from None
                retries += 1
                if cancel.wait(retries):
                    raise Cancelled("下载已取消") from None


def _check_part(path, original=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (original is not None and not os.path.samestat(info, original))
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("下载缓存是链接、特殊文件或已被替换，已停止")
    return info


def fetch(asset: Asset, dest: Path, cancel: Event, progress: Callable[[int], None]) -> None:
    """Parent directory and catalog selection are owned by the installer. Keep interrupted data."""
    _check(cancel)
    _official(asset.url, initial=True)
    temp = partial(dest)
    try:
        if os.path.lexists(dest):
            raise FileExistsError
        previous = _check_part(temp) if os.path.lexists(temp) else None
        with temp.open("r+b" if previous else "x+b") as file:
            original = os.fstat(file.fileno())
            if previous is not None and not os.path.samestat(previous, original):
                raise ValueError("下载缓存已被替换，已停止")
            _check_part(temp, original)
            _transfer(file, asset, cancel, progress)
            _check(cancel)
            file.flush()
            os.fsync(file.fileno())
            file.seek(0)
            digest = hashlib.sha256()
            while file.tell() < asset.size:
                _check(cancel)
                chunk = file.read(4 * 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            if _check_part(temp, original).st_size != asset.size:
                raise ValueError("下载缓存大小已更改，已停止")
            if file.tell() != asset.size or digest.hexdigest() != asset.sha256.lower():
                file.truncate(0)
                raise ValueError("下载文件 SHA-256 校验失败，损坏缓存已清空，请重试")
        _check(cancel)
        _check_part(temp, original)
        if os.name == "nt":
            os.rename(temp, dest)  # Unlike os.replace(), Windows rename never replaces an existing file.
        else:
            os.link(temp, dest, follow_symlinks=False)
            temp.unlink()
    except FileExistsError:
        raise ValueError("目标或下载缓存已存在冲突，未覆盖原文件") from None
    except OSError as exc:
        if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112:
            raise ValueError("磁盘空间不足，清理空间后可继续下载") from None
        raise ValueError(f"读写模型文件失败（系统错误 {exc.errno}），请检查目录权限和文件占用") from None
