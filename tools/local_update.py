"""Offline updater for a Krea Studio release. Never copy runtime data into a release."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime

SKIP = {".git", ".k2-backups", "venv", ".venv", "node_modules", "data", "output",
        "outputs", "models", "comfyui", "dist", "__pycache__", "python_embeded", "web"}
REQUIRED = ("app.py", "core.py", "workflow_builder.py", "scheduler.py", "start_studio.bat")
SOURCE = Path(__file__).resolve().parents[1]
PACKAGE = SOURCE.parent
ENTRY = "dist/index.html"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def comparable(data: bytes) -> str:
    return sha(data.replace(b"\r\n", b"\n"))


def linked(path: Path) -> bool:
    return path.is_symlink() or (os.name == "nt" and path.exists() and
                                 bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400))


def safe(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.\-/]+", name) or any(
            part in ("", ".", "..") for part in name.split("/")):
        raise ValueError(f"文件名异常 {name!r}")
    if not (re.fullmatch(r"[a-z_]+\.py|seedvr2\.py|start_studio\.bat|requirements(?:-paint)?\.txt", name) or
            name.startswith(("web/src/", "web/package", "tests/", "tools/", "dist/"))):
        raise ValueError(f"更新范围以外的路径 {name}")
    p = root
    for part in name.split("/"):
        p = p / part
        if linked(p):
            raise ValueError(f"不覆盖链接或目录联接 {p}")
    if p.exists() and not p.is_file():
        raise ValueError(f"目标不是普通文件 {p}")
    return p


def candidates(folder: Path, source: Path = SOURCE) -> list[Path]:
    if not folder.is_dir():
        return []
    found = []
    folder = folder.resolve()
    for parent, dirs, files in os.walk(folder):
        p = Path(parent)
        depth = len(p.relative_to(folder).parts)
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP and depth < 5 and
                         not linked(p / d) and (p / d) != source)
        if p == source:
            dirs.clear()
            continue
        if all((p / f).is_file() for f in REQUIRED):
            text = (p / "app.py").read_text("utf-8-sig", errors="replace")
            if "Krea Studio" in text and "APP_VERSION" in text:
                found.append(p)
    return found


def version(root: Path) -> str:
    m = re.search(r'''(?m)^APP_VERSION\s*=\s*['"]([\w.\-]+)['"]''',
                  (root / "app.py").read_text("utf-8-sig"))
    return m[1] if m else "未知"


def verify(source: Path, manifest: dict):
    required = {*REQUIRED, ENTRY, "launcher.py", "tools/smoke_release.py"}
    if not required.issubset(manifest["files"]):
        raise ValueError("更新包缺少必要文件，请完整解压。")
    for name, meta in manifest["files"].items():
        if sha(safe(source, name).read_bytes()) != meta["sha"]:
            raise ValueError(f"文件校验失败，请重新解压 {name}")


def index_shape(data: bytes) -> bytes:
    # Vite produces different chunk names on different platforms.
    return re.sub(rb'assets/index-[\w-]+\.(js|css)"', rb'assets/index.\1"', data.replace(b"\r\n", b"\n"))


def plan(target: Path, source: Path, manifest: dict) -> list[str]:
    verify(source, manifest)
    if target.resolve() == source.resolve():
        raise ValueError("请将更新包解压到独立文件夹。")
    if version(target) not in (manifest["base"], manifest["version"]):
        raise ValueError(f"工作台版本不匹配，适用版本 v{manifest['base']}。原文件未修改。")
    conflicts, changes = [], []
    for name, meta in manifest["files"].items():
        # Runtime-only installations need neither development tools nor source trees.
        if "/" in name and name.split("/")[0] in {"web", "tests", "tools"}:
            if not (target / name.split("/")[0]).is_dir():
                continue
        dest = safe(target, name)
        if not dest.exists():
            changes.append(name)
            continue
        old = dest.read_bytes()
        if comparable(old) == comparable((source / name).read_bytes()):
            continue
        if name == ENTRY and index_shape(old) == index_shape((source / name).read_bytes()):
            changes.append(name)
        elif comparable(old) == meta["base"]:
            changes.append(name)
        elif not meta["changed"]:
            # Unchanged upstream files (e.g. a customized launcher) stay as they are.
            continue
        else:
            conflicts.append(name)
    if conflicts:
        raise ValueError("以下文件有本地差异，已停止以保留修改。请保留原目录并核对差异。\n" + "\n".join(conflicts))
    return sorted(changes, key=lambda n: (n == ENTRY, n))


def check_stopped():
    port = int(os.environ.get("STUDIO_PORT") or 8788)
    with socket.socket() as sock:
        sock.settimeout(1)
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"端口 {port} 正在使用。请关闭工作台后端窗口后重试。")


def copy_db(target: Path, backup: Path):
    db = Path(os.environ.get("STUDIO_DB") or target / "data" / "studio.db")
    if not db.is_absolute():
        db = target / db
    if not db.is_file():
        return
    print(f"正在备份数据库 {db}")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(backup / "studio.db")) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("数据库备份未通过完整性检查，已中止。")


def replace(src: Path, dst: Path, digest: str):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        shutil.copy2(src, staging)
        if sha(staging.read_bytes()) != digest:
            raise ValueError(f"复制时校验失败 {src}")
        os.replace(staging, dst)
    finally:
        staging.unlink(missing_ok=True)


def backup_root(target: Path) -> Path:
    container = target.parent / ".k2-backups"
    root = container / target.name
    if linked(container) or linked(root):
        raise ValueError("备份目录不可为链接。")
    return root


def rollback(target: Path, backup: Path):
    journal = json.loads((backup / "journal.json").read_text("utf-8"))
    if Path(journal["target"]) != target.resolve() or linked(backup):
        raise ValueError("备份与目标路径不符。")
    todo = []
    for name, row in journal["files"].items():
        dest = safe(target, name)
        current = sha(dest.read_bytes()) if dest.exists() else None
        if current == row["before"]:
            continue
        if current != row["after"]:
            raise ValueError(f"更新后此文件又有变化，已停止回退 {dest}")
        old = safe(backup / "files", name)
        if row["before"] and sha(old.read_bytes()) != row["before"]:
            raise ValueError(f"备份损坏 {old}")
        todo.append((dest, old, row["before"]))
    for dest, old, digest in reversed(todo):
        if digest:
            replace(old, dest, digest)
        else:
            dest.unlink()
    (backup / "rolled-back").touch()


def install(target: Path, source: Path, manifest: dict, smoke):
    check_stopped()
    changes = plan(target, source, manifest)
    if not changes:
        print("文件已经是此版本。")
        return
    backup = backup_root(target) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True)
    print(f"备份位置 {backup}")
    copy_db(target, backup)
    journal = {}
    for name in changes:
        dst = safe(target, name)
        old_sha = None
        if dst.exists():
            old_sha = sha(dst.read_bytes())
            replace(dst, safe(backup / "files", name), old_sha)
        journal[name] = {"before": old_sha, "after": manifest["files"][name]["sha"]}
    (backup / "journal.json").write_text(json.dumps({"target": str(target.resolve()), "files": journal}),
                                         encoding="utf-8")
    check_stopped()
    try:
        for name, row in journal.items():
            dst = safe(target, name)
            if (sha(dst.read_bytes()) if dst.exists() else None) != row["before"]:
                raise ValueError(f"备份后文件有变化 {name}")
            replace(safe(source, name), dst, row["after"])
        smoke(target)
    except BaseException:
        print("更新中断，正在还原程序文件。")
        rollback(target, backup)
        raise
    print(f"安装及离线自检通过。请用原目录启动 {target / 'start_studio.bat'}")
    return backup


def latest(target: Path) -> Path:
    for backup in sorted(backup_root(target).glob("*"), reverse=True):
        if not linked(backup) and (backup / "journal.json").is_file() and not (backup / "rolled-back").exists():
            return backup
    raise ValueError("未找到可以回退的程序备份。")


def choose(location: Path) -> Path:
    found = candidates(location)
    if not found:
        raise ValueError(f"在 {location} 未找到工作台。可把含 app.py 的原工作台文件夹拖到对应 .bat 上。")
    for i, path in enumerate(found, 1):
        print(f"[{i}] v{version(path)}  {path}")
    if len(found) == 1:
        return found[0]
    i = input("找到多份工作台，输入编号选择，直接回车退出 > ").strip()
    if not i.isdecimal() or not (1 <= int(i) <= len(found)):
        raise ValueError("未选择工作台，已取消。")
    return found[int(i) - 1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["check", "update", "rollback"])
    parser.add_argument("path", nargs="?")
    args = parser.parse_args()
    manifest = json.loads((PACKAGE / "install.json").read_text("utf-8"))
    location = args.path or manifest.get("searchRoot") or input("输入原工作台目录 > ").strip().strip('"')
    if not location:
        raise ValueError("未提供工作台目录。")
    target = choose(Path(location))
    print(f"已选工作台 {target}")
    if args.mode == "rollback":
        backup = latest(target)
        print(f"将还原程序，保留当前数据库与作品。备份位置 {backup}")
        if input("输入 Y 确认回退 > ").strip().upper() == "Y":
            check_stopped()
            rollback(target, backup)
            print("已回退程序文件。")
        return
    changes = plan(target, SOURCE, manifest)
    print(f"预计更新 {len(changes)} 个文件。正在临时目录中离线自检…")
    from smoke_release import smoke
    smoke(SOURCE)
    if args.mode == "check" or not changes:
        print("检查通过，未写入工作台。" if changes else "当前程序已是本包版本。")
        return
    check_stopped()
    if input("输入 Y 备份并更新，直接回车取消 > ").strip().upper() == "Y":
        install(target, SOURCE, manifest, smoke)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"操作未完成 · {error}", file=sys.stderr)
        sys.exit(1)
