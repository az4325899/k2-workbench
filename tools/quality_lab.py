# -*- coding: utf-8 -*-
"""画质专项诊断实验（真实 GPU，控制变量）。

用法：python tools/quality_lab.py [--groups A1,A2,...] [--size 832x1248]

每组只改一个变量，其余全部锁死；关闭锐化与触发词注入。
产出：docs/quality/<组号>.png + <组号>.workflow.json + report.json
"""
import argparse
import io
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core  # noqa: E402
from PIL import Image, ImageFilter  # noqa: E402
import numpy as np  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "docs", "quality")

PROMPT = ("a young woman with shoulder-length black hair standing in a narrow "
          "tokyo alley at golden hour, cinematic photo, shallow depth of field, "
          "ultra detailed skin texture, natural light")
NEG = "low quality, blurry, deformed, extra fingers, watermark, text"
SEED = 424242

BASE = {
    "unet": "krea2_turbo_int8_convrot.safetensors",
    "clip": "qwen3vl_4b_int8_convrot.safetensors",
    "clipType": "krea2",
    "vae": "qwen_image_vae.safetensors",
    "steps": 8, "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "denoise": 1.0,
    "sharpen": 0, "injectTrigger": False,
}

LORA_KNOWN = [{"name": "krea2-masterpieces-v51.safetensors", "weight": 0.5, "clipWeight": 0}]
LORA_USER = [
    {"name": "Endfi-Style-768-1-step00001800.safetensors", "weight": 0.81, "clipWeight": 0},
    {"name": "krea2_极光旧梦.safetensors", "weight": 0.66, "clipWeight": 0},
    {"name": "Krea_2_in_real_krea2_3320272_epoch_20.safetensors", "weight": 0.46, "clipWeight": 0},
]


def groups(only=None):
    """(组号, 说明, loras, up, upSteps, upDen, extra)"""
    g = [
        ("A1", "无LoRA·仅一阶段", [], 1, 8, 0.42, {}),
        ("A2", "无LoRA·二阶段8步", [], 1.5, 8, 0.42, {}),
        ("B1", "单LoRA(0.5)·仅一阶段", LORA_KNOWN, 1, 8, 0.42, {}),
        ("B2", "单LoRA(0.5)·二阶段8步", LORA_KNOWN, 1.5, 8, 0.42, {}),
        ("C1", "用户三LoRA组合·仅一阶段", LORA_USER, 1, 8, 0.42, {}),
        ("C2", "用户三LoRA组合·二阶段8步", LORA_USER, 1.5, 8, 0.42, {}),
        # 追加：验证二阶段步数是否为根因
        ("D1", "用户组合·二阶段1步（用户实际设置）", LORA_USER, 1.5, 1, 0.42, {}),
        ("D2", "无LoRA·二阶段1步（隔离步数变量）", [], 1.5, 1, 0.42, {}),
        # 追加：验证不兼容 LoRA 是否为根因
        ("E1", "仅 Endfi-Style(0.81)", LORA_USER[:1], 1, 8, 0.42, {}),
        ("E2", "仅 极光旧梦(0.66)", LORA_USER[1:2], 1, 8, 0.42, {}),
    ]
    if only:
        want = {x.strip().upper() for x in only.split(",") if x.strip()}
        g = [x for x in g if x[0] in want]
    return g


def metrics(path):
    im = Image.open(path).convert("L")
    a = np.asarray(im, dtype=np.float32)
    lap = np.abs(4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
    edge = np.asarray(im.filter(ImageFilter.FIND_EDGES), dtype=np.float32).mean()
    return {"lapvar": round(float(lap.var()), 2), "edge": round(float(edge), 2),
            "size": list(Image.open(path).size)}


def run_one(gid, label, loras, up, up_steps, up_den, extra, size):
    w, h = size
    snap = dict(BASE)
    snap.update({"up": up, "upSteps": up_steps, "upDen": up_den,
                 "upCfg": snap["cfg"], "upSampler": snap["sampler"],
                 "upScheduler": snap["scheduler"], "ratio": f"{w}:{h}",
                 "bw": w, "bh": h, "pxScale": 1.0})
    snap.update(extra)
    fw, fh = core.final_size(w, h, up, 2816)
    wf = core.build_workflow(snap, PROMPT, NEG, SEED, w, h, fw, fh, loras, f"quality/{gid}")
    os.makedirs(OUT, exist_ok=True)
    with io.open(os.path.join(OUT, f"{gid}.workflow.json"), "w", encoding="utf-8") as f:
        json.dump(wf, f, ensure_ascii=False, indent=1)

    t0 = time.time()
    res = core.comfy("/prompt", {"prompt": wf, "client_id": "quality-lab"}, timeout=30)
    pid = res.get("prompt_id")
    if not pid:
        return {"id": gid, "label": label, "error": f"submit failed: {res}"}

    for _ in range(600):
        time.sleep(1.2)
        try:
            hist = core.comfy(f"/history/{pid}", timeout=10)
        except Exception:
            hist = {}
        item = (hist or {}).get(pid) or {}
        if item.get("status", {}).get("completed"):
            outs = item.get("outputs") or {}
            imgs = []
            for nid in outs:
                imgs += (outs[nid].get("images") or [])
            if not imgs:
                return {"id": gid, "label": label, "error": "no image in outputs"}
            im0 = imgs[0]
            q = (f"/view?filename={urllib.parse.quote(im0['filename'])}"
                 f"&subfolder={urllib.parse.quote(im0.get('subfolder', ''))}&type=output")
            data = core.OP.open(core.COMFY + q, timeout=120).read()
            dst = os.path.join(OUT, f"{gid}.png")
            with open(dst, "wb") as f:
                f.write(data)
            m = metrics(dst)
            m.update({"id": gid, "label": label, "seconds": round(time.time() - t0, 1),
                      "loras": [f"{l['name']}@{l['weight']}" for l in loras],
                      "up": up, "up_steps": up_steps, "up_den": up_den,
                      "planned": [fw, fh], "prompt_id": pid})
            return m
        if item.get("status", {}).get("status_str") == "error":
            return {"id": gid, "label": label, "error": "comfy error"}
    return {"id": gid, "label": label, "error": "timeout"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", default="")
    ap.add_argument("--size", default="832x1248")
    ap.add_argument("--tag", default="r1501")
    a = ap.parse_args()
    w, h = [int(x) for x in a.size.lower().split("x")]
    os.makedirs(OUT, exist_ok=True)

    rows = []
    for gid, label, loras, up, us, ud, extra in groups(a.groups):
        print(f"[{gid}] {label} ...", flush=True)
        r = run_one(gid, label, loras, up, us, ud, extra, (w, h))
        rows.append(r)
        if "error" in r:
            print("   ERROR", r["error"], flush=True)
        else:
            print(f"   lapvar={r['lapvar']} edge={r['edge']} {r['size']} {r['seconds']}s", flush=True)

    path = os.path.join(OUT, f"report_{a.tag}.json")
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump({"prompt": PROMPT, "negative": NEG, "seed": SEED,
                   "base": BASE, "rows": rows}, f, ensure_ascii=False, indent=1)
    print("report:", path)


if __name__ == "__main__":
    main()
