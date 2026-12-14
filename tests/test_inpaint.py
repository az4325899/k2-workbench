# -*- coding: utf-8 -*-
"""涂抹局部重绘：裁剪规划、工作流构建与 /api/images/{id}/inpaint 落库。"""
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
        "seed": 1, "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0,
        "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
}


def _mask_png(width=256, height=384, box=(80, 100, 180, 190)):
    img = Image.new("L", (width, height), 0)
    for y in range(box[1], box[3]):
        for x in range(box[0], box[2]):
            img.putpixel((x, y), 255)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    monkeypatch.setattr(app_mod, "INPAINT_DIR", str(tmp_path / "inpaint"))
    comfy = tmp_path / "comfy"
    (comfy / "input").mkdir(parents=True)
    monkeypatch.setattr(core, "COMFY_ROOT", str(comfy))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(app_mod, "_allowed_file_roots", lambda: [str(out)])
    bid = db.x("INSERT INTO batches(name, created_at) VALUES(?,?)", ("t", 1))
    return TestClient(app_mod.app), db, tmp_path, bid, out


def _seed_image(db, batch, out, width=256, height=384, with_workflow=True, prompt="a portrait"):
    src = out / f"img_{width}x{height}.png"
    Image.new("RGB", (width, height), (120, 90, 60)).save(src)
    snapshot = {"unet": "m", "clip": "c", "vae": "v", "steps": 12, "cfg": 1.0, "ratio": f"{width}:{height}",
                "rawPrompt": prompt, "finalPrompt": prompt, "negative": "lowres", "loras": []}
    if with_workflow:
        snapshot["workflow"] = SOURCE_WORKFLOW
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,snapshot,"
               "meta_ok,ratio,aspect,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (1, batch, str(src), str(src), width, height, 9, "[]", 1.0, prompt, "lowres",
                json.dumps(snapshot), 1, f"{width}:{height}", width / height, 1))
    return iid, src


# ---------------------------------------------------------------- 纯函数
def test_inpaint_plan_auto_expands_and_aligns():
    plan = wb.inpaint_plan((400, 300, 500, 420), 1024, 1536, "auto", 1024)
    assert plan["x"] % 16 == 0 and plan["y"] % 16 == 0
    assert plan["x"] <= 400 and plan["x"] + plan["w"] >= 500
    assert plan["y"] <= 300 and plan["y"] + plan["h"] >= 420
    assert plan["sw"] % 8 == 0 and plan["sh"] % 8 == 0
    assert max(plan["sw"], plan["sh"]) <= 1024
    assert plan["scale"] <= 2.0 + 1e-6
    full = wb.inpaint_plan((400, 300, 500, 420), 1024, 1536, "full", 1024)
    assert (full["x"], full["y"], full["w"], full["h"]) == (0, 0, 1024, 1536)
    assert max(full["sw"], full["sh"]) <= 1024
    with pytest.raises(ValueError):
        wb.inpaint_plan((10, 10, 20, 20), 32, 32, "auto")


def test_inpaint_workflow_reuses_chain_and_composites_back():
    plan = wb.inpaint_plan((80, 100, 180, 190), 256, 384, "auto", 1024)
    graph = wb.build_inpaint_workflow(SOURCE_WORKFLOW, "studio_inpaint/src.png", "studio_inpaint/mask.png",
                                      plan, 123, 16, 0.6, None, "studio/inpaint_1_256")
    kinds = {n["class_type"]: k for k, n in graph.items()}
    for needed in ("LoadImage", "LoadImageMask", "VAEEncode", "SetLatentNoiseMask", "KSampler",
                   "VAEDecodeTiled", "ImageCompositeMasked", "SaveImage", "MaskToImage", "ImageToMask"):
        assert needed in kinds, needed
    # 原模型/条件链被完整保留
    assert graph["1"]["class_type"] == "UNETLoader" and "4" in graph and "3" in graph
    ks = graph[kinds["KSampler"]]["inputs"]
    assert ks["seed"] == 123 and ks["steps"] == 16 and ks["denoise"] == 0.6
    assert ks["model"] == ["1", 0] and ks["positive"] == ["4", 0] and ks["negative"] == ["5", 0]
    assert graph[ks["latent_image"][0]]["class_type"] == "SetLatentNoiseMask"
    comp = graph[kinds["ImageCompositeMasked"]]["inputs"]
    assert comp["destination"] == [kinds["LoadImage"], 0]
    assert comp["x"] == plan["x"] and comp["y"] == plan["y"] and comp["resize_source"] is False
    assert graph[comp["mask"][0]]["class_type"] == "ImageToMask"
    crop = graph[kinds["LoadImageMask"]]["inputs"]
    assert crop == {"image": "studio_inpaint/mask.png", "channel": "red"}

    # 给了新提示词：用原 CLIP 输入新建文本编码并接到 KSampler；没给则沿用原条件链
    over = wb.build_inpaint_workflow(SOURCE_WORKFLOW, "src.png", "mask.png", plan, 5, 12, 0.7, 2.5,
                                     "p", prompt_text="a red hat", negative_text="")
    ks2 = over[[k for k, n in over.items() if n["class_type"] == "KSampler"][0]]["inputs"]
    pos_node = over[ks2["positive"][0]]
    neg_node = over[ks2["negative"][0]]
    assert pos_node["class_type"] == "CLIPTextEncode" and pos_node["inputs"]["text"] == "a red hat"
    assert pos_node["inputs"]["clip"] == ["2", 0]
    assert neg_node["class_type"] == "CLIPTextEncode" and neg_node["inputs"]["text"] == ""
    assert ks2["cfg"] == 2.5 and ks2["steps"] == 12


# ---------------------------------------------------------------- 接口
def test_inpaint_endpoint_creates_native_task(env):
    client, db, tmp, bid, out = env
    iid, src = _seed_image(db, bid, out)
    r = client.post(f"/api/images/{iid}/inpaint", json={"mask": _mask_png(), "denoise": 0.7, "steps": 16,
                                                         "seed": 777, "prompt": "a red hat", "negative": ""})
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["tasks"]) == 1 and data["seed"] == 777 and data["batch"] == bid
    tid = data["tasks"][0]
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert row["status"] == "pending" and row["batch_id"] == bid
    assert row["prompt"] == "a red hat" and row["neg"] == ""
    assert (row["w"], row["h"]) == (256, 384)
    source = json.loads(row["creation_source"])
    assert source["origin"] == "inpaint" and source["sourceImageId"] == iid
    snap = json.loads(row["snapshot"])
    meta = snap["inpaint"]
    assert meta["steps"] == 16 and meta["denoise"] == 0.7 and meta["feather"] == 12
    assert meta["box"] == [0, 0, 256, 384] or meta["box"][0] % 16 == 0
    assert snap["finalPrompt"] == "a red hat" and snap["negative"] == ""
    assert snap["derived_from_image"] == iid
    assert any(n["class_type"] == "VAEEncode" for n in snap["workflow"].values())
    ks_wf = next(n for n in snap["workflow"].values() if n["class_type"] == "KSampler")["inputs"]
    assert snap["workflow"][ks_wf["positive"][0]]["inputs"]["text"] == "a red hat"
    assert snap["workflow"][ks_wf["negative"][0]]["inputs"]["text"] == ""
    # 遮罩与 ComfyUI 输入文件落地
    mask_path = Path(meta["mask"]) if Path(meta["mask"]).is_absolute() else Path(core.DATA) / meta["mask"]
    assert mask_path.is_file()
    inpaint_dir = Path(app_mod.INPAINT_DIR) / str(iid)
    assert len(list(inpaint_dir.glob("*.png"))) == 1
    comfy_files = sorted(p.name for p in (Path(core.COMFY_ROOT) / "input" / "studio_inpaint").iterdir())
    assert any(n.startswith("src_") for n in comfy_files) and any(n.startswith("mask_") for n in comfy_files)

    # 同参数（同 seed）重复提交 → 复用已有任务
    again = client.post(f"/api/images/{iid}/inpaint", json={"mask": _mask_png(), "denoise": 0.7, "steps": 16,
                                                            "seed": 777, "prompt": "a red hat", "negative": ""})
    assert again.json()["existing"] == [tid] and again.json()["tasks"] == []

    # 提示词留空 → 沿用原图提示词
    other = client.post(f"/api/images/{iid}/inpaint", json={"mask": _mask_png(), "denoise": 0.5, "seed": 778})
    assert other.status_code == 200
    snap2 = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (other.json()["tasks"][0],), one=True)["snapshot"])
    assert snap2["finalPrompt"] == "a portrait" and snap2["negative"] == "lowres"
    assert snap2["inpaint"]["steps"] == 12
    ks2 = next(n for n in snap2["workflow"].values() if n["class_type"] == "KSampler")["inputs"]
    assert ks2["positive"] == ["4", 0] and ks2["negative"] == ["5", 0]


def test_inpaint_endpoint_mask_validation(env):
    client, db, tmp, bid, out = env
    iid, _ = _seed_image(db, bid, out)
    small = _mask_png(128, 128, (10, 10, 60, 60))
    assert client.post(f"/api/images/{iid}/inpaint", json={"mask": small}).status_code == 422
    empty = Image.new("L", (256, 384), 0)
    buf = io.BytesIO(); empty.save(buf, "PNG")
    r = client.post(f"/api/images/{iid}/inpaint",
                    json={"mask": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()})
    assert r.status_code == 422 and "涂抹" in r.json()["detail"]
    assert client.post(f"/api/images/{iid}/inpaint", json={"mask": "data:image/png;base64," + "A" * 40}).status_code == 422
    assert client.post(f"/api/images/{iid}/inpaint", json={"mask": _mask_png(),
                                                           "denoise": 1.5}).status_code == 422
    assert client.post("/api/images/999999/inpaint", json={"mask": _mask_png()}).status_code == 404


def test_inpaint_requires_workflow_and_blocks_refreeze(env):
    client, db, tmp, bid, out = env
    iid, _ = _seed_image(db, bid, out, with_workflow=False)
    r = client.post(f"/api/images/{iid}/inpaint", json={"mask": _mask_png()})
    assert r.status_code == 422 and "快照" in r.json()["detail"]

    _, _ = _seed_image(db, bid, out, width=256, height=384)
    iid2 = db.q("SELECT id FROM images ORDER BY id DESC", one=True)["id"]
    tid = client.post(f"/api/images/{iid2}/inpaint", json={"mask": _mask_png(), "seed": 5}).json()["tasks"][0]
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    with pytest.raises(HTTPException) as err:
        app_mod._refreeze_tasks([dict(row)])
    assert err.value.status_code == 409 and "局部重绘" in err.value.detail
