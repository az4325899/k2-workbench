# -*- coding: utf-8 -*-
"""抓取 ComfyUI 真实 WS 二进制预览帧，确认帧头布局（只跑一张 512×512 / 4 步的小图）。"""
import json
import struct
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
import core  # noqa: E402

try:
    from websockets.sync.client import connect
except Exception as e:  # pragma: no cover
    print("no websockets:", e)
    raise SystemExit(2)

CID = "probe-preview-%d" % int(time.time())
snap = dict(core.DEFAULTS)
snap.update({"steps": 4, "cfg": 1.0, "up": 1, "loraMode": "none", "sharpen": 0})
wf = core.build_workflow(snap, "a simple red apple on a wooden table", "low quality",
                         12345, 512, 512, 512, 512, [], "probe/preview")
frames = []

with connect(f"ws://127.0.0.1:8188/ws?clientId={CID}", max_size=None, open_timeout=10) as ws:
    r = core.comfy("/prompt", {"prompt": wf, "client_id": CID}, timeout=30)
    pid = r["prompt_id"]
    print("queued", pid)
    t0 = time.time()
    while time.time() - t0 < 180:
        try:
            msg = ws.recv(timeout=10)
        except Exception:
            continue
        if isinstance(msg, (bytes, bytearray)):
            head = bytes(msg[:16])
            typ = struct.unpack(">I", head[:4])[0] if len(head) >= 4 else -1
            sub = struct.unpack(">I", head[4:8])[0] if len(head) >= 8 else -1
            frames.append({"len": len(msg), "type": typ, "second": sub, "head": head.hex()})
        else:
            try:
                m = json.loads(msg)
            except Exception:
                continue
            if m.get("type") in ("execution_success", "execution_error"):
                break
print("binary frames:", len(frames))
seen = {}
for f in frames:
    k = (f["type"], f["second"])
    seen.setdefault(k, f)
for k, f in seen.items():
    print("type=%d second=%d len=%d head=%s" % (f["type"], f["second"], f["len"], f["head"]))
