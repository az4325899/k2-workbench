# -*- coding: utf-8 -*-
"""后置二采：尺寸规划、冻结工作流与 /api/images/{id}/hires 落库。"""
import base64
import io
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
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


def _seed_image(db, batch, out, width=1920, height=1080, with_workflow=True):
    src = out / f"img_{width}x{height}.png"
    Image.new("RGB", (width, height), (90, 110, 130)).save(src)
    snapshot = {"unet": "m", "clip": "c", "vae": "v", "steps": 8, "cfg": 1.5,
                "upSteps": 10, "upDen": 0.42, "upCfg": 1.3, "upSampler": "er_sde",
                "upScheduler": "simple", "seed": 4242, "ratio": "16:9",
                "rawPrompt": "a wide cinematic shot", "finalPrompt": "a wide cinematic shot",
                "negative": "lowres", "loras": []}
    if with_workflow:
        snapshot["workflow"] = SOURCE_WORKFLOW
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,snapshot,"
               "meta_ok,ratio,aspect,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (1, batch, str(src), str(src), width, height, 4242, "[]", 1.0,
                "a wide cinematic shot", "lowres", json.dumps(snapshot), 1, "16:9", width / height, 1))
    return iid, src


# ---------------------------------------------------------------- 纯函数
def test_hires_plan_alignment_and_limits():
    plan = wb.hires_plan(1920, 1080, 1.35, 1)
    assert (plan["outW"], plan["outH"]) == (2592, 1456)
    both = wb.hires_plan(1920, 1080, 1.35, 2)
    assert both["targets"] == [{"w": 2592, "h": 1456}, {"w": 3496, "h": 1960}]
    assert both["outW"] == 3496
    pixel = wb.hires_plan(1024, 1024, 1.5, 1, "pixel")
    assert (pixel["outW"], pixel["outH"]) == (1536, 1536)
    for bad in ((1920, 1080, 2.0, 2), (1920, 1080, 1.0, 1), (1920, 1080, 1.35, 3)):
        with pytest.raises(ValueError):
            wb.hires_plan(*bad)


def test_hires_workflow_latent_and_pixel():
    plan = wb.hires_plan(1920, 1080, 1.35, 1)
    graph = wb.build_hires_workflow(SOURCE_WORKFLOW, "studio_hires/src.png", plan, 99, 0.45, 0.30,
                                    12, 1.2, "studio/hires_1_2592", sampler="dpmpp_2m", scheduler="karras")
    kinds = [n["class_type"] for n in graph.values()]
    for needed in ("LoadImage", "VAEEncodeTiled", "LatentUpscale", "KSampler", "VAEDecodeTiled", "SaveImage"):
        assert needed in kinds, needed
    assert kinds.count("KSampler") == 1
    ks = next(n for n in graph.values() if n["class_type"] == "KSampler")["inputs"]
    assert ks["seed"] == 99 and ks["steps"] == 12 and ks["denoise"] == 0.45
    assert ks["cfg"] == 1.2 and ks["sampler_name"] == "dpmpp_2m" and ks["scheduler"] == "karras"
    assert ks["positive"] == ["4", 0] and ks["negative"] == ["5", 0]
    up = next(n for n in graph.values() if n["class_type"] == "LatentUpscale")["inputs"]
    assert (up["width"], up["height"]) == (2592, 1456) and up["crop"] == "disabled"
    assert up["upscale_method"] == "bislerp"
    # 原模型/LoRA/VAE 链保留，不重建提示词
    assert "1" in graph and "2" in graph and "3" in graph and graph["4"]["class_type"] == "CLIPTextEncode"

    two = wb.hires_plan(1920, 1080, 1.35, 2)
    g2 = wb.build_hires_workflow(SOURCE_WORKFLOW, "s.png", two, 5, 0.45, 0.30, 10, None, "p")
    ks_list = [n["inputs"] for n in g2.values() if n["class_type"] == "KSampler"]
    assert [k["denoise"] for k in ks_list] == [0.45, 0.30]
    assert [k["seed"] for k in ks_list] == [5, 22]
    ups = [(n["inputs"]["width"], n["inputs"]["height"]) for n in g2.values() if n["class_type"] == "LatentUpscale"]
    assert ups == [(2592, 1456), (3496, 1960)]

    pixel_plan = wb.hires_plan(1920, 1080, 1.35, 1, "pixel")
    g3 = wb.build_hires_workflow(SOURCE_WORKFLOW, "s.png", pixel_plan, 1, 0.4, 0.3, 8, None, "p", None, None)
    assert "LatentUpscale" not in [n["class_type"] for n in g3.values()]
    scale = next(n for n in g3.values() if n["class_type"] == "ImageScale")["inputs"]
    assert scale["upscale_method"] == "lanczos" and (scale["width"], scale["height"]) == (2592, 1456)


# ---------------------------------------------------------------- 接口
def test_hires_endpoint_creates_task(env):
    client, db, tmp, bid, out = env
    iid, src_path = _seed_image(db, bid, out)
    r = client.post(f"/api/images/{iid}/hires",
                    json={"scale": 1.35, "rounds": 1, "denoise": 0.45, "seedMode": "keep"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["tasks"]) == 1 and data["size"] == [2592, 1456] and data["seed"] == 4242
    tid = data["tasks"][0]
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert row["status"] == "pending" and (row["w"], row["h"]) == (2592, 1456)
    assert row["prompt"] == "a wide cinematic shot" and row["neg"] == "lowres"
    source = json.loads(row["creation_source"])
    assert source["origin"] == "hires" and source["sourceImageId"] == iid and source["steps"] == 10
    assert source["targets"] == [{"w": 2592, "h": 1456}]
    snap = json.loads(row["snapshot"])
    assert snap["hires"]["seed"] == 4242 and snap["hires"]["denoise"] == 0.45
    assert snap["hires"]["sampler"] == "er_sde" and snap["hires"]["cfg"] == 1.3
    assert snap["derived_from_image"] == iid and snap["seed"] == 4242
    assert snap["outDir"] == str(Path(src_path).parent)
    assert any(n["class_type"] == "LatentUpscale" for n in snap["workflow"].values())
    assert any(n["class_type"] == "KSampler" for n in snap["workflow"].values())
    # 同参数同 seed → 复用
    again = client.post(f"/api/images/{iid}/hires",
                        json={"scale": 1.35, "rounds": 1, "denoise": 0.45, "seedMode": "keep"})
    assert again.json()["existing"] == [tid] and again.json()["tasks"] == []
    # 改倍率会生成新任务
    other = client.post(f"/api/images/{iid}/hires",
                        json={"scale": 1.5, "rounds": 1, "denoise": 0.4, "seedMode": "new"})
    assert other.status_code == 200 and other.json()["size"] in ([2880, 1616], [2880, 1624])


def test_hires_endpoint_validation(env):
    client, db, tmp, bid, out = env
    iid, _ = _seed_image(db, bid, out)
    assert client.post(f"/api/images/{iid}/hires", json={"scale": 3}).status_code == 422
    assert client.post(f"/api/images/{iid}/hires", json={"scale": 1.35, "rounds": 3}).status_code == 422
    assert client.post("/api/images/9999/hires", json={}).status_code == 404
    iid2, _ = _seed_image(db, bid, out, with_workflow=False)
    r = client.post(f"/api/images/{iid2}/hires", json={})
    assert r.status_code == 422 and "快照" in r.json()["detail"]
    # 固定种子必须给值
    assert client.post(f"/api/images/{iid}/hires", json={"seedMode": "fixed"}).status_code == 422


def test_hires_blocks_refreeze(env):
    client, db, tmp, bid, out = env
    iid, _ = _seed_image(db, bid, out)
    tid = client.post(f"/api/images/{iid}/hires", json={"scale": 1.2}).json()["tasks"][0]
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    with pytest.raises(HTTPException) as err:
        app_mod._refreeze_tasks([dict(row)])
    assert err.value.status_code == 409 and "二采" in err.value.detail
