# -*- coding: utf-8 -*-
"""LoRA 加载实证：同 seed 基线 vs 挂载 LoRA，读 ComfyUI 日志增量 + 像素差异。

判定（写入 assets.load_test）：
- 日志出现 `ERROR lora ... invalid for input` → incompatible（维度不匹配）
- 出现 `lora key not loaded` 但无维度错误 → partial（部分权重未生效）
- 无以上告警且出图有变化 → verified
- 无告警且出图无变化 → incompatible（未生效）

用法：
  python tools/lora_loadtest.py                      # 自动挑 Krea 系文件
  python tools/lora_loadtest.py a.safetensors b.safetensors
  python tools/lora_loadtest.py --all                # 全部本地 LoRA
"""
import io
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core        # noqa: E402
import library as lib  # noqa: E402
from PIL import Image  # noqa: E402
import numpy as np  # noqa: E402

W, H = 512, 768
PROMPT = "a young woman standing in a tokyo alley, cinematic photo, detailed skin"
NEG = "low quality, blurry"
SEED = 777001
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "docs", "quality", "loadtest")
LOG = os.environ.get("COMFY_LOG", r"E:/ai/comfy_ui.log")


def base_snap():
    return {
        "unet": "krea2_turbo_int8_convrot.safetensors",
        "clip": "qwen3vl_4b_int8_convrot.safetensors",
        "clipType": "krea2",
        "vae": "qwen_image_vae.safetensors",
        "steps": 6, "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "denoise": 1.0,
        "up": 1, "upSteps": 8, "upDen": 0.42, "ratio": "2:3", "pxScale": 1.0,
    }


def log_size() -> int:
    try:
        return os.path.getsize(LOG)
    except Exception:
        return 0


def log_delta(off: int) -> str:
    try:
        with open(LOG, "rb") as f:
            f.seek(off)
            return f.read().decode("utf-8", "ignore")
    except Exception:
        return ""


def run(tag: str, loras: list, seed: int = SEED):
    snap = base_snap()
    wf = core.build_workflow(snap, PROMPT, NEG, seed, W, H, W, H, loras, f"loadtest/{tag}")
    res = core.comfy("/prompt", {"prompt": wf, "client_id": "loadtest"}, timeout=30)
    pid = res.get("prompt_id")
    if not pid:
        return {"error": str(res)[:160]}
    t0 = time.time()
    for _ in range(300):
        time.sleep(1)
        h = core.comfy(f"/history/{pid}", timeout=10)
        item = (h or {}).get(pid) or {}
        if item.get("status", {}).get("completed"):
            imgs = []
            for nid in (item.get("outputs") or {}):
                imgs += (item["outputs"][nid].get("images") or [])
            if not imgs:
                return {"error": "no image"}
            im0 = imgs[0]
            q = ("/view?filename=" + urllib.parse.quote(im0["filename"]) +
                 "&subfolder=" + urllib.parse.quote(im0.get("subfolder", "")) + "&type=output")
            data = core.OP.open(core.COMFY + q, timeout=120).read()
            os.makedirs(OUT, exist_ok=True)
            p = os.path.join(OUT, tag + ".png")
            with open(p, "wb") as f:
                f.write(data)
            return {"path": p, "sec": round(time.time() - t0, 1)}
        if item.get("status", {}).get("status_str") == "error":
            return {"error": "comfy error"}
    return {"error": "timeout"}


def diff(a: str, b: str) -> dict:
    ia = np.asarray(Image.open(a).convert("RGB"), dtype=np.float32)
    ib = np.asarray(Image.open(b).convert("RGB"), dtype=np.float32)
    d = np.abs(ia - ib)
    return {"mean": round(float(d.mean()), 3),
            "changed_px": round(float((d.max(axis=2) > 4).mean() * 100), 2)}


def parse_log(text: str) -> dict:
    not_loaded = text.count("lora key not loaded")
    errors = len([ln for ln in text.splitlines()
                  if "ERROR" in ln and "lora" in ln.lower() and "invalid for input" in ln])
    other = len([ln for ln in text.splitlines() if "ERROR" in ln and "lora" in ln.lower()]) - errors
    return {"not_loaded": not_loaded, "errors": errors, "other_errors": max(0, other)}


def classify(r: dict) -> tuple:
    if r["errors"]:
        return "incompatible", f"ComfyUI 报维度不匹配 {r['errors']} 处"
    if r.get("diff_mean") is not None and r["diff_mean"] < 0.5:
        return "incompatible", "挂载后出图无变化（LoRA 完全未生效）"
    if r["not_loaded"]:
        return "partial", f"{r['not_loaded']} 个权重键未加载（仅部分生效）"
    return "verified", "加载无未匹配键，出图有变化"


def check_determinism() -> dict:
    a = run("det_a", [])
    b = run("det_b", [])
    if a.get("path") and b.get("path"):
        return diff(a["path"], b["path"])
    return {"error": a.get("error") or b.get("error")}


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    if "--all" in sys.argv:
        names = core.lora_lib(force=True)
    elif args:
        names = args
    else:
        names = [n for n in core.lora_lib(force=True)
                 if __import__("re").search(r"krea|niji|kazutake|kieed|endfi", n, __import__("re").I)]

    det = check_determinism()
    print("determinism:", json.dumps(det, ensure_ascii=False))
    base = run("base", [])
    print("base:", base)
    rows = []
    for n in names:
        tag = "lora_" + os.path.splitext(os.path.basename(n))[0][:26].replace(".", "_")
        off = log_size()
        r = run(tag, [{"name": n, "weight": 1.0, "clipWeight": 0}])
        time.sleep(0.6)
        parsed = parse_log(log_delta(off))
        rec = {"lora": n, **parsed, **r}
        if r.get("path") and base.get("path"):
            d = diff(base["path"], r["path"])
            rec.update({"diff_mean": d["mean"], "diff_changed": d["changed_px"]})
        status, why = classify(rec)
        rec.update({"status": status, "why": why, "at": int(time.time()),
                    "key_ratio": core.lora_match(n)["ratio"],
                    "seed": SEED, "size": f"{W}x{H}"})
        lib.asset_set_loadtest(n, rec)
        rows.append(rec)
        print(f"[{status}] {n[:46]:46} keys={rec['key_ratio']:.2f} "
              f"not_loaded={rec['not_loaded']} err={rec['errors']} "
              f"diff={rec.get('diff_mean')} → {why}", flush=True)
    os.makedirs(OUT, exist_ok=True)
    with io.open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump({"determinism": det, "base": base, "rows": rows}, f, ensure_ascii=False, indent=1)
    print("report:", os.path.join(OUT, "report.json"))


if __name__ == "__main__":
    main()
