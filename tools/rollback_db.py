# -*- coding: utf-8 -*-
"""数据库回滚工具。

用法：
  python tools/rollback_db.py --list                 # 列出可用备份
  python tools/rollback_db.py --from 20261128_0120   # 用备份覆盖当前库（覆盖前再备份一次）
  python tools/rollback_db.py --reset                # 归档当前库并重建空库

识别迁移前的 .vN.bak、历史 .bak.<时间戳>、更新器与维护面板创建的一致性备份。还原前请关闭工作台。
"""
import argparse
import os
import sqlite3
import socket
from contextlib import closing
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
DB = (ROOT / (os.environ.get("STUDIO_DB") or "data/studio.db")).resolve()
ARCHIVE = ROOT.parent / ".k2-backups" / ROOT.name


def backups():
    files = [*DB.parent.glob(DB.name+".bak.*"), *DB.parent.glob(DB.name+".v*.bak*"),
             *ARCHIVE.glob("*/studio.db")]
    return sorted((p for p in files if p.is_file() and not p.name.endswith(".tmp")),
                  key=lambda p:p.stat().st_mtime_ns, reverse=True)


def checked_copy(source, target):
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True)) as src:
        if not {'images','tasks','settings'} <= {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            raise ValueError("不是可识别的 Studio 数据库")
        with target.open('xb'):
            pass
        try:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone()!=("ok",):
                    raise ValueError("数据库完整性检查未通过")
                dst.execute("PRAGMA journal_mode=DELETE")
        except Exception:
            target.unlink(missing_ok=True)
            raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--from", dest="src", default="")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()

    if a.list or (not a.src and not a.reset):
        bs = backups()
        print("可用备份：")
        for b in bs:
            print("  ", b)
        if not bs:
            print("  （无）")
        return 0

    with socket.socket() as sock:
        sock.settimeout(1)
        if sock.connect_ex(("127.0.0.1",int(os.environ.get("STUDIO_PORT") or 8788))) == 0:
            raise SystemExit("工作台运行中，请关闭后再还原")
    if a.reset and a.src:
        raise SystemExit("不能同时重置和还原")
    source = None
    if a.src:
        candidates = [p for p in backups() if a.src in (p.name, str(p), p.name.removeprefix(DB.name+".bak."))]
        if Path(a.src).is_absolute():
            candidates = [Path(a.src)]
        if len(candidates)!=1 or not candidates[0].is_file() or candidates[0].resolve()==DB:
            raise SystemExit("备份不存在或名称不唯一，请用 --list 列出的绝对路径")
        source = candidates[0]
    DB.parent.mkdir(parents=True,exist_ok=True)
    token = time.strftime("%Y%m%d_%H%M%S") + "_" + str(time.time_ns())
    stage = DB.with_name(DB.name+'.restore.'+token+'.tmp')
    try:
        if source:
            checked_copy(source, stage)
        if DB.is_file():
            keep = DB.with_name(DB.name+".bak."+token)
            checked_copy(DB,keep)
            print("当前库已备份 →",keep)
            with closing(sqlite3.connect(DB,timeout=2)) as conn:
                if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise RuntimeError("仍有写入，停止还原")
                conn.execute("PRAGMA journal_mode=DELETE")
            if any(Path(str(DB)+tail).exists() for tail in ("-wal","-shm")):
                raise RuntimeError("仍有数据库连接，已中止")
        if a.reset:
            DB.unlink(missing_ok=True)
            print("已归档，重新启动时建立空库")
        else:
            os.replace(stage,DB)
            print("已还原",source)
    finally:
        stage.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
