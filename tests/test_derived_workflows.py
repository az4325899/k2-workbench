"""派生作品的复现、条件连接和元数据。仅模拟 ComfyUI 的 PNG 返回值。"""
import base64
import io
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import core


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "test.db"))
    out, comfy = tmp_path / "out", tmp_path / "comfy"
    (comfy / "input").mkdir(parents=True)
    out.mkdir()
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(core, "COMFY_ROOT", str(comfy))
    monkeypatch.setattr(app, "INPAINT_DIR", str(tmp_path / "masks"))
    batch = db.x("INSERT INTO batches(name,created_at) VALUES('sample',1)")
    params = dict(core.DEFAULTS, loraMode="none", cfg=1, upCfg=1.7, upMode="direct",
                  outW=512, outH=384, pre="ink", post="backlight", outDir=str(out), sharpen=0)
    row = {"name": "orig", "prompt": "{blue|green} jacket", "neg": "red", "seed": 12}
    snap, key = core.freeze_plan(row, params, [], {})
    snap["loras"] = [{"name": "style", "weight": 0.7, "clipWeight": -0.2}]
    snap["workflow"] = core.build_workflow(snap, snap["finalPrompt"], "red", 12, 512, 384, 512, 384,
                                           snap["loras"], "studio/orig")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,status,snapshot,cfg_hash,created_at) "
               "VALUES(?,0,'orig',?,'red','completed',?,?,1)", (batch, row["prompt"], json.dumps(snap), key))

    def save(task):
        t = db.q("SELECT * FROM tasks WHERE id=?", (task,), one=True)
        s = json.loads(t["snapshot"])
        buf = io.BytesIO()
        Image.new("RGB", (s["fw"], s["fh"]), "white").save(buf, "PNG")
        monkeypatch.setattr(core.OP, "open", lambda *a, **kw: io.BytesIO(buf.getvalue()))
        assert core.SCH._save_inner(t, s, task, {"filename": "render.png"}, s["loras"], s["seed"],
                                    s["fw"], s["fh"], s["finalPrompt"], s["negative"], s)
        return db.q("SELECT * FROM images WHERE task_id=?", (task,), one=True)

    return TestClient(app.app), batch, save(tid), save


def _snapshot(tid):
    return json.loads(core.DB.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])


def _mask():
    pixels = Image.new("L", (512, 384))
    ImageDraw.Draw(pixels).rectangle((50, 50, 150, 150), fill=255)
    buf = io.BytesIO()
    pixels.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _samplers(graph):
    return [n["inputs"] for n in graph.values() if n["class_type"] == "KSampler"]


@pytest.mark.parametrize("cfg,up_cfg,disabled,expected", [
    (1, 1.7, False, ["zero", "text"]),
    (1.7, 1, False, ["text", "zero"]),
    (1.7, 1.7, True, ["zero", "zero"]),
])
def test_negative_condition_per_pass(cfg, up_cfg, disabled, expected):
    graph = core.build_workflow(dict(core.DEFAULTS, cfg=cfg, upCfg=up_cfg, disableNeg=disabled),
                                "blue", "red", 12, 512, 384, 1024, 768,
                                [{"name": "style", "weight": 0.7, "clipWeight": -0.2}], "test")
    assert len(_samplers(graph)) == 2
    for ks, mode in zip(_samplers(graph), expected):
        neg = graph[ks["negative"][0]]
        if mode == "zero":
            assert neg["class_type"] == "ConditioningZeroOut"
        else:
            assert neg["class_type"] == "CLIPTextEncode"
            assert neg["inputs"] == {"clip": ["30", 1], "text": "red"}


def test_hires_actual_settings_and_png(env):
    client, batch, original, save = env
    payload = {"sampler": "er_sde", "scheduler": "karras", "cfg": 1.6, "steps": 14}
    tid = client.post(f"/api/images/{original['id']}/hires", json=payload).json()["tasks"][0]
    graph = _snapshot(tid)["workflow"]
    ks, = _samplers(graph)
    assert graph[ks["negative"][0]]["inputs"] == {"clip": ["30", 1], "text": "red"}
    result = save(tid)
    d = client.get(f"/api/image/detail?id={result['id']}").json()
    png = json.loads(Image.open(result["path"]).text["krea_studio"])["krea_studio"]
    reused = client.post("/api/image/reuse", json={"id": result["id"], "batch": batch}).json()["applied"]
    for actual in (d["params"], png, reused, d["samplingStages"][0]):
        assert {k: actual[k] for k in payload} == payload
    assert d["samplingStages"][0]["negativeMode"] == "text"
    assert d["hires"]["sourceParams"]["cfg"] == 1
    assert d["sourceImageId"] == original["id"]
    assert png["hires"]["scaleMode"] == "latent"


def test_private_derived_uses_target_setting_and_separate_identity(env):
    client, batch, original, save = env
    route = f"/api/images/{original['id']}/hires"
    first = client.post(route, json={}).json()["tasks"][0]
    assert not _snapshot(first).get("stripMetadata")
    client.post("/api/batch/overrides", json={"id": batch, "patch": {"stripMetadata": True}}).raise_for_status()
    protected = client.post(route, json={}).json()["tasks"][0]
    assert first != protected and _snapshot(protected)["stripMetadata"]
    im = save(protected)
    assert not Image.open(im["path"]).text
    details = client.get(f"/api/image/detail?id={im['id']}").json()
    assert details["stripMetadata"] and details["loras"][0]["name"] == "style"
    client.post("/api/batch/overrides", json={"id": batch, "patch": {"stripMetadata": False}}).raise_for_status()
    replay = client.post("/api/image/regen", json={"id": im["id"], "seedMode": "same"}).json()["task"]
    assert not _snapshot(replay)["stripMetadata"]


def test_hires_preview_uses_backend_rounding(env):
    client, *_ = env
    response = client.post("/api/images/hires-plan", json={
        "width": 1920, "height": 1080, "scale": 1.5, "rounds": 1, "mode": "pixel", "large": "safe"})
    assert response.status_code == 200
    p = response.json()
    assert p["size"] == [2880, 1616] and p["sample"] == [2600, 1456] and p["safe"]
    assert p["targets"] == [{"w": 2880, "h": 1616}]


@pytest.mark.parametrize("disabled,cfg", [(True, 1.8), (False, 1)])
def test_hires_zero_condition_and_safe_pixel_path(env, disabled, cfg):
    client, _, im, _ = env
    source = json.loads(im["snapshot"])
    source.update(cfg=1.7, disableNeg=disabled)
    source["workflow"] = core.build_workflow(source, "ink", "red", 12, 1536, 1024, 1536, 1024,
                                              source["loras"], "studio/other")
    Image.new("RGB", (1536, 1024)).save(im["path"])
    core.DB.x("UPDATE images SET w=1536,h=1024,snapshot=? WHERE id=?", (json.dumps(source), im["id"]))
    request = {"scale": 2, "mode": "pixel", "large": "safe", "cfg": cfg}
    tid = client.post(f"/api/images/{im['id']}/hires", json=request).json()["tasks"][0]
    s = _snapshot(tid)
    assert s["hires"]["mode"] == "safe" and s["hires"]["scaleMode"] == "pixel"
    graph = s["workflow"]
    ks, = _samplers(graph)
    assert graph[ks["negative"][0]]["class_type"] == "ConditioningZeroOut"
    assert not any(n["class_type"] == "LatentUpscale" for n in graph.values())
    assert s["cfg"] == s["upCfg"] == cfg


def test_old_hires_settings_are_corrected_without_overwriting_history(env):
    client, batch, original, save = env
    new = {"sampler": "er_sde", "scheduler": "karras", "cfg": 1.7, "steps": 14}
    tid = client.post(f"/api/images/{original['id']}/hires", json=new).json()["tasks"][0]
    im = save(tid)
    old = json.loads(im["snapshot"])
    old.update(cfg=1, sampler="euler", scheduler="simple", upCfg=1, upSampler="euler", upScheduler="simple")
    old["hires"].pop("scaleMode")
    stored = json.dumps(old)
    core.DB.x("UPDATE images SET snapshot=? WHERE id=?", (stored, im["id"]))
    detail = client.get(f"/api/image/detail?id={im['id']}").json()
    snapshot = json.loads(client.get(f"/api/image/snapshot?id={im['id']}").json()["snapshot"])
    reused = client.post("/api/image/reuse", json={"id": im["id"], "batch": batch}).json()["applied"]
    rows = client.get(f"/api/images?batch={batch}&compact=1").json()["items"]
    item = next(row for row in rows if row["id"] == im["id"])
    assert "derived" not in item and "snapshot" not in item
    assert item["summary"]["operation"] == "hires"
    for data in (detail["params"], snapshot, reused, item["summary"]):
        assert {k: data[k] for k in new} == new
    assert detail["hires"]["scaleMode"] == "latent"
    assert core.DB.q("SELECT snapshot FROM images WHERE id=?", (im["id"],), one=True)["snapshot"] == stored
    # 继续局部重绘只继承条件链，不会混入上一轮二采的输入校验或类型。
    mask = Image.new("L", (im["w"], im["h"]), 255)
    buf = io.BytesIO()
    mask.save(buf, "PNG")
    body = {"mask": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}
    child = _snapshot(client.post(f"/api/images/{im['id']}/inpaint", json=body).json()["tasks"][0])
    assert "hires" not in child and child["inpaint"]["sourceImageId"] == im["id"]
    assert child["cfg"] == 1.7 and child["sampler"] == "er_sde"


def test_batch_replay_seed_collisions_keep_first_original(env, monkeypatch):
    client, batch, im, _ = env
    seq = iter([12, 12, 15, 15, 19, 19, 31])
    monkeypatch.setattr(core.random.SystemRandom, "randrange", lambda *args: next(seq))
    body = {"ids": [im["id"]], "batch": batch, "variants": 4, "seedMode": "same"}
    tasks = client.post("/api/regen_batch", json=body).json()["tasks"]
    assert [_snapshot(tid)["seed"] for tid in tasks] == [12, 15, 19, 31]


def test_unchanged_inpaint_reuses_resolved_text(env):
    client, _, im, save = env
    original = json.loads(im["snapshot"])
    path = f"/api/images/{im['id']}/inpaint"
    request = {"mask": _mask(), "seed": 0}
    tid = client.post(path, json=request).json()["tasks"][0]
    s = _snapshot(tid)
    assert s["finalPrompt"] == "ink, green jacket, backlight"
    assert s["rawPrompt"] == original["rawPrompt"]
    assert _samplers(s["workflow"])[0]["positive"] == ["4", 0]
    d = client.get(f"/api/image/detail?id={im['id']}").json()
    unchanged = {**request, "prompt": d["prompts"]["final"], "negative": d["prompts"]["finalNegative"]}
    assert client.post(path, json=unchanged).json()["existing"] == [tid]
    changed = {**request, "prompt": "red tie", "negative": "blue", "cfg": 1.5}
    tid2 = client.post(path, json=changed).json()["tasks"][0]
    im2 = save(tid2)
    d2 = client.get(f"/api/image/detail?id={im2['id']}").json()
    assert d2["prompts"]["raw"] == "red tie" and d2["prompts"]["negative"] == "blue"
    assert not d2["prompts"]["prefix"] and not d2["prompts"]["suffix"]
    ks = _samplers(d2["workflow"])[0]
    assert d2["workflow"][ks["negative"][0]]["inputs"] == {"clip": ["30", 1], "text": "blue"}


@pytest.mark.parametrize("kind", ["hires", "inpaint", "refine"])
def test_replay_preserves_source_seed_offsets_and_mask(env, kind):
    client, batch, im, save = env
    if kind == "refine":
        core.DB.x("UPDATE images SET fav=1 WHERE id=?", (im["id"],))
        req = {"batch": batch, "ids": [im["id"]], "edge": 1920}
        tid = client.post("/api/images/refine-favorites", json=req).json()["tasks"][0]
    else:
        req = {"mask": _mask(), "seed": 0} if kind == "inpaint" else {"scale": 1.25, "rounds": 2}
        tid = client.post(f"/api/images/{im['id']}/{kind}", json=req).json()["tasks"][0]
    result = save(tid)
    original = _snapshot(tid)["workflow"]
    for mode in ("same", "new"):
        r = client.post("/api/image/regen", json={"id": result["id"], "seedMode": mode})
        assert r.status_code == 200, r.text
        snap = _snapshot(r.json()["task"])
        assert snap[kind]["sourceImageId"] == im["id"]
        seed = snap["seed"]
        assert (seed == result["seed"]) == (mode == "same")
        graph = snap["workflow"]
        assert set(original) == set(graph)
        for key, node in graph.items():
            before = original[key]
            if node["class_type"] == "KSampler":
                assert node["inputs"]["seed"] == before["inputs"]["seed"] + seed - result["seed"]
                assert node["inputs"] == {**before["inputs"], "seed": node["inputs"]["seed"]}
            elif node["class_type"] != "SaveImage":
                assert node == before
    body = {"ids": [result["id"]], "batch": batch, "variants": 8, "loraJitter": True}
    tasks = client.post("/api/regen_batch", json=body).json()["tasks"]
    assert len(tasks) == len({_snapshot(task)["seed"] for task in tasks}) == 8
    one = _snapshot(tasks[0])
    assert one["workflow"]["30"]["inputs"]["strength_model"] == one["loras"][0]["weight"] != 0.7
    assert one["workflow"]["30"]["inputs"]["strength_clip"] == -0.2
    assert any(n["class_type"] == "LoadImage" for n in one["workflow"].values())
    target = "LoadImageMask" if kind == "inpaint" else "LoadImage"
    filename = next(n["inputs"]["image"] for n in original.values() if n["class_type"] == target)
    stage = Path(core.COMFY_ROOT) / "input" / filename
    stage.write_bytes(b"changed")
    assert client.post("/api/image/regen", json={"id": result["id"]}).status_code == 409
    stage.unlink()
    resp = client.post("/api/regen_batch", json={**body, "ids": [result["id"], im["id"]], "variants": 1})
    assert len(resp.json()["tasks"]) == 1 and resp.json()["skipped"][0]["id"] == result["id"]
