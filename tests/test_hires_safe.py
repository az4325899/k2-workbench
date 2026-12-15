# -*- coding: utf-8 -*-
"""二采安全分辨率放大：尺寸、工作流与接口落库。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402
import workflow_builder as wb  # noqa: E402

SOURCE_WORKFLOW = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "m.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "c.safetensors", "type": "krea2"}},
    "3": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "a portrait", "clip": ["2", 0]}},
    "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
    "6": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 768, "batch_size": 1}},
    "7": {"class_type": "KSampler", "inputs": {
        "seed": 1, "steps": 8, "cfg": 1.5, "sampler_name": "er_sde", "scheduler": "simple", "denoise": 1.0,
        "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    comfy = tmp_path / "comfy"
    (comfy / "input").mkdir(parents=True)
    monkeypatch.setattr(core, "COMFY_ROOT", str(comfy))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(app_mod, "_allowed_file_roots", lambda: [str(out)])
    bid = db.x("INSERT INTO batches(name, created_at) VALUES(?,?)", ("t", 1))
    return TestClient(app_mod.app), db, tmp_path, bid, out


def _seed_image(db, batch, out, width=1920, height=1080):
    src = out / f"img_{width}x{height}.png"
    Image.new("RGB", (width, height), (90, 110, 130)).save(src)
    snapshot = {"unet": "m", "clip": "c", "vae": "v", "steps": 8, "cfg": 1.5,
                "upSteps": 10, "upDen": 0.42, "upCfg": 1.3, "upSampler": "er_sde",
                "upScheduler": "simple", "seed": 4242, "ratio": "16:9",
                "rawPrompt": "a wide cinematic shot", "finalPrompt": "a wide cinematic shot",
                "negative": "lowres", "loras": [], "workflow": SOURCE_WORKFLOW}
    return db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,snapshot,"
                "meta_ok,ratio,aspect,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (1, batch, str(src), str(src), width, height, 4242, "[]", 1.0, "a wide cinematic shot",
                 "lowres", json.dumps(snapshot), 1, "16:9", width / height, 1))


def test_hires_safe_size():
    assert wb.hires_safe_size(1920, 1080) is None
    one = wb.hires_safe_size(3840, 2160)
    assert one and one["w"] == 2592 and one["h"] == 1456
    assert one["w"] % 8 == 0 and one["h"] % 8 == 0
    big = wb.hires_safe_size(4096, 2304)
    assert big and max(big["w"], big["h"]) <= 2880 and big["w"] * big["h"] <= 3_800_000
    with pytest.raises(ValueError):
        wb.hires_safe_size(32, 32)


def test_safe_workflow_adds_final_lanczos():
    plan = wb.hires_plan(1920, 1080, 2.0, 1)
    sample = wb.hires_safe_size(plan["outW"], plan["outH"])
    sample_plan = dict(plan)
    sample_plan["targets"] = [{"w": sample["w"], "h": sample["h"]}]
    graph = wb.build_hires_workflow(SOURCE_WORKFLOW, "src.png", sample_plan, 7, 0.35, 0.25, 8, 1.5, "p",
                                    final_w=plan["outW"], final_h=plan["outH"])
    kinds = [n["class_type"] for n in graph.values()]
    assert kinds.count("ImageScale") == 1 and kinds.count("LatentUpscale") == 1
    up = next(n for n in graph.values() if n["class_type"] == "LatentUpscale")["inputs"]
    assert (up["width"], up["height"]) == (sample["w"], sample["h"])
    scale = next(n for n in graph.values() if n["class_type"] == "ImageScale")["inputs"]
    assert (scale["width"], scale["height"]) == (3840, 2160) and scale["upscale_method"] == "lanczos"
    save = next(n for n in graph.values() if n["class_type"] == "SaveImage")["inputs"]
    assert graph[save["images"][0]]["class_type"] == "ImageScale"
    # 不传 final_* 时保持原样
    plain = wb.build_hires_workflow(SOURCE_WORKFLOW, "src.png", plan, 7, 0.35, 0.25, 8, 1.5, "p")
    assert "ImageScale" not in [n["class_type"] for n in plain.values()]


def test_hires_endpoint_safe_mode(env):
    client, db, tmp, bid, out = env
    iid = _seed_image(db, bid, out)
    r = client.post(f"/api/images/{iid}/hires",
                    json={"scale": 2.0, "rounds": 1, "large": "safe", "denoise": 0.35, "seedMode": "keep"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["safe"] is True and data["sample"] == [2592, 1456] and data["size"] == [3840, 2160]
    row = db.q("SELECT * FROM tasks WHERE id=?", (data["tasks"][0],), one=True)
    snap = json.loads(row["snapshot"])
    assert snap["hires"]["mode"] == "safe" and snap["hires"]["safe"]["w"] == 2592
    assert snap["hires"]["sample"] == [2592, 1456]
    kinds = [n["class_type"] for n in snap["workflow"].values()]
    assert kinds.count("ImageScale") == 1
    up = next(n for n in snap["workflow"].values() if n["class_type"] == "LatentUpscale")["inputs"]
    assert up["width"] == 2592
    # 显式 full 时整幅采样，不追加最终放大
    full = client.post(f"/api/images/{iid}/hires",
                       json={"scale": 2.0, "rounds": 1, "large": "full", "seedMode": "new"})
    assert full.status_code == 200 and full.json()["safe"] is False
    snap2 = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?",
                            (full.json()["tasks"][0],), one=True)["snapshot"])
    assert snap2["hires"]["mode"] == "latent" and snap2["hires"]["safe"] is None
    assert "ImageScale" not in [n["class_type"] for n in snap2["workflow"].values()]
    # 安全放大固定 1 轮
    bad = client.post(f"/api/images/{iid}/hires", json={"scale": 1.25, "rounds": 2, "large": "safe"})
    assert bad.status_code == 422 and "1 轮" in bad.json()["detail"]
