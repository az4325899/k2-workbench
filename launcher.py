# -*- coding: utf-8 -*-
"""便携版启动器：优先读取界面里保存的 ComfyUI / 模型目录，再启动 Studio。

必须在 import core 之前设置环境变量，因为 paths.py 在导入时就把目录定下来了。
仓库版与便携版共用：直接用 `python -B launcher.py` 即可。
"""
import json
import os
import pathlib
import sqlite3
import sys
import threading
import webbrowser

ROOT = pathlib.Path(__file__).resolve().parent
DB = ROOT / "data" / "studio.db"


def saved_setting(key: str) -> str:
    if not DB.exists():
        return ""
    try:
        with sqlite3.connect(DB, timeout=5) as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(json.loads(row[0])) if row and row[0] else ""
    except Exception:
        return ""


def main() -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))

    comfy = saved_setting("comfyDir")
    lora = saved_setting("loraDir")
    if comfy and not os.environ.get("COMFY_DIR"):
        os.environ["COMFY_DIR"] = comfy
    if lora and not os.environ.get("STUDIO_LORA_DIR"):
        os.environ["STUDIO_LORA_DIR"] = lora

    port = int(os.environ.get("STUDIO_PORT") or 8788)
    if not os.environ.get("STUDIO_NO_BROWSER"):
        threading.Timer(2.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()

    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
