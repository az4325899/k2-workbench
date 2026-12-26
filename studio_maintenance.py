"""工作台维护：SQLite 在线一致备份、只读扫描和显式确认的缩略图补建。"""
from __future__ import annotations

import os
import secrets
import sqlite3
from stat import S_ISREG
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from PIL import Image

import core
import studio_files

router = APIRouter(prefix="/api/maintenance", tags=["maintenance"])
_busy = threading.Lock()
_last_scan = None
_SCAN_TTL = 15 * 60


@contextmanager
def _operation():
    if not _busy.acquire(blocking=False):
        raise HTTPException(409, "已有维护任务在运行，请稍后再试")
    try:
        yield
    finally:
        _busy.release()


def _linked(p):
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def _root():
    app = Path(core.HERE).resolve()
    base = app.parent / ".k2-backups" / app.name
    if _linked(base.parent) or _linked(base):
        raise HTTPException(409, "备份目录不能是链接，请检查 .k2-backups")
    return base


def _info(p, kind):
    stat = p.stat()
    return {"path": str(p), "size": stat.st_size, "modified": int(stat.st_mtime), "kind": kind}


@router.get("/backups")
def backups():
    base = _root()
    db = Path(core.DB.path).resolve()
    items = []
    try:
        if base.is_dir():
            for folder in base.iterdir():
                if _linked(folder) or not folder.is_dir():
                    continue
                p = folder / "studio.db"
                if not _linked(p) and p.is_file() and p != db:
                    items.append(_info(p, "手动" if folder.name.startswith("manual-") else "升级前"))
        for pattern in (".v*.bak*", ".bak.*"):
            for p in db.parent.glob(db.name + pattern):
                if not _linked(p) and p.is_file() and not p.name.endswith((".tmp", "-wal", "-shm")):
                    items.append(_info(p, "历史"))
    except OSError as exc:
        raise HTTPException(500, f"无法读取备份目录：{exc}") from exc
    return {"ok": True, "directory": str(base), "database": str(db),
            "items": sorted(items, key=lambda x: x["modified"], reverse=True)}


def _copy_checked(source, temp):
    deadline = time.monotonic() + 300

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise TimeoutError("数据库繁忙，在线备份超过 5 分钟，请稍后重试")

    # 在线复制包含已提交的 WAL 页。独立只读连接，不能长时间占用队列的 DB.lock。
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)) as src:
        with closing(sqlite3.connect(str(temp))) as dst:
            src.backup(dst, pages=256, progress=progress, sleep=0.05)
            dst.execute("PRAGMA journal_mode=DELETE")
            if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("数据库快速校验未通过")
            dst.execute("SELECT id FROM images LIMIT 1")
            dst.execute("SELECT id FROM tasks LIMIT 1")
            dst.execute("SELECT key FROM settings LIMIT 1")


@router.post("/backup")
def backup():
    with _operation():
        source = Path(core.DB.path).resolve()
        folder = _root() / datetime.now().strftime("manual-%Y%m%d-%H%M%S-%f")
        dest = folder / "studio.db"
        temp = folder / "studio.db.part"
        try:
            folder.mkdir(parents=True)
            try:
                _copy_checked(source, temp)
                if os.name == "nt":
                    temp.rename(dest)
                else:
                    os.link(temp, dest)
            finally:
                temp.unlink(missing_ok=True)
            return {"ok": True, "quickCheck": "ok", "item": _info(dest, "手动")}
        except (sqlite3.Error, ValueError, OSError) as exc:
            raise HTTPException(500, f"备份失败：{exc}") from exc


def _roots():
    # 仅维护输出目录内的作品，不把工程目录、驱动器根、空设置当成输出根。
    roots = set()
    for value in (core.OUT_ROOT, core.DB.get_settings().get("outDir")):
        if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
            continue
        p = Path(value).resolve()
        if p.parent != p and p not in (Path.cwd(), Path(core.HERE).resolve()):
            roots.add(p)
    return roots


def _local(path, roots):
    p = Path(path)
    if not p.is_absolute():
        raise ValueError("不是绝对路径")
    resolved = p.resolve()
    if not any(root in resolved.parents for root in roots):
        raise ValueError("不在输出目录内")
    return resolved


def _stamp(p):
    try:
        stat = p.stat()
    except FileNotFoundError:
        return None
    if not stat.st_size or not S_ISREG(stat.st_mode):
        return None
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def _readable(p):
    try:
        with Image.open(p) as im:
            im.load()
        return True
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
        return False


@router.post("/scan")
def scan(verify: bool = False):
    """快速模式只查路径、存在性和空文件；完整检查时另做逐张解码。"""
    global _last_scan
    with _operation():
        roots = _roots()
        targets, issues = [], []
        counts = {"total": 0, "missing": 0, "broken": 0, "blocked": 0, "missingThumbs": 0}

        def flag(key, row):
            counts[key] += 1
            if len(issues) < 80:
                issues.append({"id": row["id"], "name": Path(str(row["path"] or "")).name, "reason": key})

        with closing(core.DB.conn()) as db:
            # 分页取路径，每页先结束数据库语句再查文件，避免长读事务阻止 WAL 回收。
            upper = db.execute("SELECT COALESCE(MAX(id),0) FROM images").fetchone()[0]
            cursor = 0
            while cursor < upper:
                rows = db.execute("SELECT id,path,thumb FROM images WHERE id>? AND id<=? ORDER BY id LIMIT 256",
                                  (cursor, upper)).fetchall()
                if not rows:
                    break
                cursor = rows[-1]["id"]
                for row in rows:
                    counts["total"] += 1
                    try:
                        if not row["path"]:
                            flag("missing", row)
                            continue
                        source = _local(row["path"], roots)
                        stamp = _stamp(source)
                        if not stamp:
                            flag("missing", row)
                            continue
                        if verify and not _readable(source):
                            flag("broken", row)
                            continue
                        thumb = _local(row["thumb"], roots) if row["thumb"] else None
                        if thumb and _stamp(thumb):
                            continue
                        flag("missingThumbs", row)
                        targets.append((row["id"], row["path"], row["thumb"], source, stamp))
                    except (OSError, ValueError, TypeError, RuntimeError):
                        flag("blocked", row)
        token = secrets.token_hex(16) if targets else ""
        _last_scan = (token, time.monotonic(), core.DB.path, targets) if targets else None
        return {"ok": True, **counts, "issues": issues, "token": token, "verify": verify}


class Recover(BaseModel):
    token: str = Field(min_length=1)
    confirm: bool = Field(False, strict=True)


def _recover_one(candidate, roots):
    iid, old_path, old_thumb, source, stamp = candidate

    def unchanged():
        return (_local(old_path, roots) == source and _stamp(source) == stamp
                and (not old_thumb or not _stamp(_local(old_thumb, roots))))

    if not unchanged():
        return False
    # 图像解码、缩放全部在写锁外执行。make_thumb 为本次操作生成全新的唯一文件。
    new_thumb = studio_files.make_thumb(str(source))
    try:
        if unchanged():
            with core.DB.lock, core.DB.conn() as db:
                updated = db.execute("UPDATE images SET thumb=? WHERE id=? AND path=? AND thumb IS ?",
                                     (new_thumb, iid, old_path, old_thumb)).rowcount
            if updated:
                return True
    except Exception:
        Path(new_thumb).unlink(missing_ok=True)
        raise
    # 并发改名、恢复或移除了该作品：仅撤销本次新创建、未引用的输出。
    Path(new_thumb).unlink(missing_ok=True)
    return False


@router.post("/recover-thumbs")
def recover_thumbs(req: Recover):
    global _last_scan
    if not req.confirm:
        raise HTTPException(400, "请先确认补建缺失的缩略图")
    with _operation():
        if not _last_scan or req.token != _last_scan[0] or _last_scan[2] != core.DB.path:
            raise HTTPException(409, "扫描结果已变化，请重新扫描")
        _, at, _, candidates = _last_scan
        _last_scan = None
        if time.monotonic() - at > _SCAN_TTL:
            raise HTTPException(409, "扫描结果已过期，请重新扫描")
        roots = _roots()
        restored = skipped = failed = 0
        errors = []
        for item in candidates:
            try:
                if _recover_one(item, roots):
                    restored += 1
                else:
                    skipped += 1
            except (OSError, sqlite3.Error, ValueError, SyntaxError, EOFError, RuntimeError, Image.DecompressionBombError) as exc:
                failed += 1
                if len(errors) < 20:
                    errors.append({"id": item[0], "error": str(exc)})
        return {"ok": True, "restored": restored, "skipped": skipped, "failed": failed, "errors": errors}
