# -*- coding: utf-8 -*-
"""数据库回滚工具。

用法：
  python tools/rollback_db.py --list                 # 列出可用备份
  python tools/rollback_db.py --from 20261128_0120   # 用备份覆盖当前库（覆盖前再备份一次）
  python tools/rollback_db.py --reset                # 归档当前库并重建空库

备份由 core.DBH.init 在迁移前自动生成：data/studio.db.bak.<时间戳>
"""
import argparse
import os
import shutil
import sys
import time

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DB = os.path.join(DATA, "studio.db")


def backups():
    if not os.path.isdir(DATA):
        return []
    return sorted([f for f in os.listdir(DATA) if f.startswith("studio.db.bak.")], reverse=True)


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

    stamp = time.strftime("%Y%m%d_%H%M%S")
    if os.path.exists(DB):
        keep = DB + ".bak." + stamp
        shutil.copy2(DB, keep)
        print("当前库已备份 →", keep)

    if a.reset:
        for suf in ("", "-wal", "-shm"):
            p = DB + suf
            if os.path.exists(p):
                os.remove(p)
        print("已清空，下次启动会重建空库")
        return 0

    src = a.src
    if not os.path.isabs(src):
        cand = os.path.join(DATA, src if src.startswith("studio.db.bak.") else "studio.db.bak." + src)
        src = cand
    if not os.path.exists(src):
        print("找不到备份：", src)
        return 1
    shutil.copy2(src, DB)
    for suf in ("-wal", "-shm"):
        p = DB + suf
        if os.path.exists(p):
            os.remove(p)
    print("已回滚到", os.path.basename(src))
    return 0


if __name__ == "__main__":
    sys.exit(main())
