"""Opt-in model installation. Only catalog entries can be written, never arbitrary URLs."""
from __future__ import annotations

import shutil
import stat
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import model_fetch
from model_catalog import Asset, CATALOG


def _destination(root: Path, asset: Asset) -> Path:
    parts = asset.path.split("/")
    if parts[0] != "models" or any(p in ("", ".", "..") or ":" in p or "\\" in p for p in parts):
        raise ValueError("模型清单路径无效")
    dest = root
    for part in parts:
        dest /= part
        try:
            info = dest.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"模型路径含链接或目录联接，请手动安装：{asset.path}")
    return dest


def _pending(root: Path, mode: str, known: set[str]) -> list[dict]:
    files = []
    for asset in CATALOG[mode]:
        dest = _destination(root, asset)
        if dest.exists():
            if not dest.is_file() or dest.stat().st_size != asset.size:
                raise ValueError(f"{asset.path} 已存在但规格不符，未覆盖。请备份并移走冲突文件后重新检测。")
            continue
        if asset.name in known:  # e.g. an extra_model_paths.yaml search path in ComfyUI
            continue
        temp = model_fetch.partial(dest)
        have = 0
        try:
            st = temp.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                    or getattr(st, "st_file_attributes", 0) & 0x400 or st.st_size > asset.size):
                raise ValueError(f"临时文件异常，未覆盖：{temp.name}")
            have = st.st_size
        files.append(dict(name=asset.name, url=asset.url, size=asset.size, have=have))
    return files


def _view(state="idle", files=(), current="", message="", can_install=False):
    return dict(state=state, files=[dict(f) for f in files], total=sum(f["size"] for f in files),
                done=sum(f["have"] for f in files), current=current, message=message, canInstall=can_install)


class _Job:
    def __init__(self, root, files):
        self.root = root
        self.files = files
        self.stop = threading.Event()
        self.state = "running"
        self.current = ""
        self.message = ""


class Installer:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._seen = None

    def observe_seed(self, directory: str, status: dict):
        # Reuse the normal local status probe, without doing any HTTP from the plan endpoint.
        with self._lock:
            missing = status.get("missing", [])
            present = {a.name for a in CATALOG["seedvr2"] if a.name not in missing
                       and not (Path(directory) / a.path).exists()}
            self._seen = None if "ComfyUI" in missing else (directory, time.monotonic(), present)

    def request(self, mode: str, directory: str, comfy_url: str, action="status") -> dict:
        with self._lock:
            job = self._jobs.get(mode)
            if job and job.state == "running":
                if action == "cancel":
                    job.stop.set()
                    job.message = "正在停止下载，将保留断点…"
                return _view(job.state, job.files, job.current, job.message)
            try:
                if urlsplit(comfy_url).hostname not in ("127.0.0.1", "localhost", "::1"):
                    raise ValueError("仅支持在本机 ComfyUI 目录安装。远程服务请在服务器端安装。")
                root = Path(directory).resolve()
                if not (root / "main.py").is_file():
                    raise ValueError("未找到 ComfyUI 的 main.py，请在设置中指定正确的 ComfyUI 目录。")
                known = set()
                if mode == "seedvr2" and self._seen:
                    path, when, names = self._seen
                    if path == directory and time.monotonic() - when < 60:
                        known = names
                files = _pending(root, mode, known)
                if not files:
                    if job and job.root == root and job.state == "completed":
                        return _view("completed", job.files)
                    return _view("completed" if action == "start" else "idle")
                other = sum(f["size"] - f["have"] for j in self._jobs.values()
                            if j.state == "running" and j.root.anchor == root.anchor for f in j.files)
                if shutil.disk_usage(root).free < other + sum(f["size"] - f["have"] for f in files) + 64 * 1024**2:
                    return _view("failed", files, message="模型盘空间不足，请腾出空间后重新检测。")
            except (ValueError, OSError, RuntimeError) as exc:
                return _view("failed", message=str(exc) if isinstance(exc, ValueError) else "无法读取模型目录，请检查路径和权限。")
            if action != "start":
                if job and job.root == root and job.state in ("cancelled", "failed"):
                    return _view(job.state, files, message=job.message, can_install=True)
                return _view(files=files, can_install=True)
            job = self._jobs[mode] = _Job(root, files)
            threading.Thread(target=self._run, args=(mode, job), name=f"install-{mode}", daemon=True).start()
            return _view("running", files)

    def _run(self, mode: str, job: _Job):
        assets = {a.name: a for a in CATALOG[mode]}
        try:
            for f in job.files:
                if job.stop.is_set():
                    raise model_fetch.Cancelled("下载已取消")
                asset = assets[f["name"]]
                with self._lock:
                    job.current = asset.name
                dest = _destination(job.root, asset)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _destination(job.root, asset)

                def progress(absolute, item=f):
                    with self._lock:
                        item["have"] = absolute

                model_fetch.fetch(asset, dest, job.stop, progress)
                progress(asset.size)
        except model_fetch.Cancelled:
            state, message = "cancelled", "下载已取消，重试时将从断点继续。"
        except ValueError as exc:
            state, message = "failed", f"{job.current}：{exc}"
        except Exception:
            state, message = "failed", f"{job.current} 安装失败，请检查网络、磁盘与目录写入权限后重试。"
        else:
            state, message = "completed", ""
        with self._lock:
            job.state, job.message = state, message
