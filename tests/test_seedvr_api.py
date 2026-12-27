"""Image upscalers: real SQLite, routes and staging; no live ComfyUI."""
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image


@pytest.fixture
def env(tmp_path, monkeypatch):
    out, comfy = tmp_path / "out", tmp_path / "comfy"
    out.mkdir()
    (comfy / "input").mkdir(parents=True)
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "bootstrap.db"))
    monkeypatch.setenv("STUDIO_OUT_DIR", str(out))
    monkeypatch.setenv("COMFY_DIR", str(comfy))
    monkeypatch.setenv("STUDIO_LORA_DIR", str(tmp_path / "loras"))
    monkeypatch.setenv("COMFY_URL", "invalid://offline")
    import app
    import core
    import kandinsky
    import seedvr2

    db = core.DBH(str(tmp_path / "test.db"))
    db.set_settings(dict(loraMode="none", outDir=str(out), outW=1024, outH=768, up=2, sharpen=0))
    for mod in (app, core):
        monkeypatch.setattr(mod, "DB", db)
        monkeypatch.setattr(mod, "lora_lib", lambda: [])
        monkeypatch.setattr(mod, "notes", lambda: {})
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(core, "COMFY_ROOT", str(comfy))
    monkeypatch.setattr(core, "COMFY", "invalid://offline")
    state = dict(ready=True, missing=[], message="ready", model=seedvr2.MODEL, vae=seedvr2.VAE)
    monkeypatch.setattr(seedvr2, "status", lambda url: state)
    monkeypatch.setattr(seedvr2, "check_blend", lambda url: None)
    kd_state = {**state, "model": kandinsky.MODEL, "vae": kandinsky.VAE}
    monkeypatch.setattr(kandinsky, "status", lambda url: kd_state)
    batch = db.x("INSERT INTO batches(name,created_at) VALUES('seed',1)")
    path = out / "gallery.png"
    Image.new("RGB", (512, 384), "navy").save(path)
    iid = db.x("INSERT INTO images(batch_id,path,w,h,seed,created_at) VALUES(?,?,512,384,0,1)",
               (batch, str(path)))

    def task(tid):
        return db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)

    return SimpleNamespace(client=TestClient(app.app), db=db, core=core, seed=seedvr2, state=state,
                           task=task, path=path, staged=comfy / "input" / "studio_hires", batch=batch,
                           image=iid, hires=f"/api/images/{iid}/hires", kd=kandinsky, kd_state=kd_state)


def test_seedvr_hires_without_any_source_recipe(env, monkeypatch):
    e = env
    original = e.path.read_bytes()
    assert e.client.post(e.hires, json={"mode": "latent"}).status_code == 422
    payload = {"mode": "seedvr2", "rounds": 2, "scale": 1.5, "steps": 12, "cfg": 7}
    result = e.client.post(e.hires, json=payload)
    assert result.status_code == 200, result.text
    tid, = result.json()["tasks"]
    assert e.client.post(e.hires, json=payload).json()["existing"] == [tid]
    row = e.task(tid)
    snap = json.loads(row["snapshot"])
    assert (row["w"], row["h"], row["seed"], row["status"]) == (768, 576, 0, "pending")
    assert snap["unet"] == e.seed.MODEL and snap["vae"] == e.seed.VAE
    assert not snap["clip"] and not snap["loras"] and snap["steps"] == snap["cfg"] == 1
    assert snap["hires"]["rounds"] == 1 and snap["hires"]["scaleMode"] == "seedvr2"
    assert snap["hires"]["seedvrColor"] == "wavelet" and snap["hires"]["seedvrStrength"] == 100
    assert e.path.read_bytes() == original == next(e.staged.iterdir()).read_bytes()
    buf = io.BytesIO()
    Image.new("RGB", (768, 576)).save(buf, "PNG")
    monkeypatch.setattr(e.core.OP, "open", lambda *a, **kw: io.BytesIO(buf.getvalue()))
    assert e.core.SCH._save_inner(row, snap, tid, {"filename": "result.png"}, [], 0,
                                  768, 576, "", "", snap)
    iid = e.db.q("SELECT id FROM images WHERE task_id=?", (tid,), one=True)["id"]
    detail = e.client.get(f"/api/image/detail?id={iid}").json()
    assert detail["samplingStages"][0]["negativeMode"] == "seedvr2"
    assert detail["sourceImageId"] == e.image and not detail["loras"]
    assert e.client.post("/api/image/reuse", json={"id": iid, "batch": e.batch}).status_code == 409
    rep = e.client.post("/api/image/regen", json={"id": iid, "seedMode": "same"})
    assert rep.status_code == 200, rep.text
    assert e.task(rep.json()["task"])["seed"] == 0


def test_seedvr_target_is_not_a_safe_preview(env):
    response = env.client.post("/api/images/hires-plan", json={
        "mode": "seedvr2", "scale": 2, "width": 1920, "height": 1080, "large": "safe", "rounds": 2})
    plan = response.json()
    assert not plan["safe"] and plan["sample"] == plan["size"] == [3840, 2160]
    assert plan["targets"] == [{"w": 3840, "h": 2160}]


def test_seedvr_missing_rejected_before_file_or_queue(env):
    e = env
    e.state.update(ready=False, missing=[e.seed.VAE], message="missing " + e.seed.VAE)
    assert e.client.get("/api/seedvr2/status").json() == e.state
    e.db.set_settings({"upMode": "seedvr2"})
    for path, data in [(e.hires, {"mode": "seedvr2"}),
                       ("/api/compose", {"batch": e.batch, "prompt": "glass", "start": False}),
                       ("/api/import", {"batch": e.batch, "text": "glass", "secondPass": True})]:
        response = e.client.post(path, json=data)
        assert response.status_code == 409 and e.seed.VAE in response.text
    assert not e.staged.exists() and not e.db.q("SELECT id FROM tasks")


def test_seedvr_dispatch_rechecks_without_source_models(env, monkeypatch):
    e = env
    e.db.x("UPDATE images SET snapshot=? WHERE id=?",
           (json.dumps({"unet": "old", "loras": [{"name": "gone"}], "steps": "old"}), e.image))
    tid, = e.client.post(e.hires, json={"mode": "seedvr2"}).json()["tasks"]
    e.state.update(ready=False, missing=[e.seed.MODEL], message="missing " + e.seed.MODEL)
    monkeypatch.setattr(e.core, "model_status", lambda *a: pytest.fail("checked original model"))
    monkeypatch.setattr(e.core, "comfy", lambda *a, **kw: pytest.fail("submitted after model removed"))
    e.core.Scheduler()._run_task(e.task(tid), [], {})
    row = e.task(tid)
    assert row["status"] == "failed" and e.seed.MODEL in row["error"]
    assert not e.db.q("SELECT * FROM attempts")


@pytest.mark.parametrize("scale", [1, 2])
def test_seedvr_main_freeze_and_reuse(env, scale):
    e = env
    old = {"upMode": "latent", "upPasses": 2, "up": scale, "upSteps": 8, "outW": 1024, "outH": 768}
    base = dict(e.db.get_settings(), **old)
    sample = dict(name="water", prompt="water", seed=1)
    normal, key = e.core.freeze_plan(sample, base, [], {})
    preset = dict(upMode="seedvr2", up=scale, upPasses=2, outW=1024, outH=768)
    e.client.post("/api/param", json={"scope": "batch", "batch": e.batch, "patch": preset}).raise_for_status()
    request = {"batch": e.batch, "prompt": "water", "seed": 1, "start": False}
    data = e.client.post("/api/compose", json=request)
    assert data.status_code == 200, data.text
    row = e.task(data.json()["tasks"][0])
    snap = json.loads(row["snapshot"])
    assert snap["upMode"] == "seedvr2" and snap["upSteps"] == snap["upCfg"] == snap["upDen"] == 1
    assert snap["workflow"]["7"] == normal["workflow"]["7"]
    assert snap["seedvr2"]["model"] == e.seed.MODEL and row["cfg_hash"] != key
    assert snap["seedvrColor"] == snap["seedvr2"]["seedvrColor"] == "wavelet"
    assert snap["seedvrStrength"] == snap["seedvr2"]["seedvrStrength"] == 100
    e.db.x("UPDATE images SET snapshot=? WHERE id=?", (row["snapshot"], e.image))
    e.client.post("/api/image/reuse", json={"id": e.image, "batch": e.batch}).raise_for_status()
    assert e.core.effective_settings(e.batch)["upSteps"] == 8


def test_seedvr_no_change_to_legacy_import(env):
    e = env
    e.db.set_settings({"upMode": "direct"})
    for text, explicit, expected in (("ice", {}, "latent"), ("fire", {"secondPassMode": "seedvr2"}, "seedvr2")):
        body = {"batch": e.batch, "text": text, "secondPass": True, **explicit}
        tid, = e.client.post("/api/import", json=body).json()["tasks"]
        assert json.loads(e.task(tid)["snapshot"])["upMode"] == expected


@pytest.mark.parametrize("scale,native", [(1.5, 2), (2, 2), (2.5, 4), (4, 4)])
def test_kandinsky_pure_image_no_seed_no_sampler(env, scale, native):
    e = env
    req = {"mode": "kandinsky", "scale": scale, "rounds": 2, "seedMode": "fixed", "seed": 55}
    plan = e.client.post("/api/images/hires-plan", json=dict(req, width=512, height=384)).json()
    size = [int(512 * scale), int(384 * scale)]
    assert plan["size"] == plan["sample"] == size and not plan["safe"]
    answer = e.client.post(e.hires, json=req)
    assert answer.status_code == 200, answer.text
    tid, = answer.json()["tasks"]
    assert e.client.post(e.hires, json=dict(req, seedMode="new")).json()["existing"] == [tid]
    row = e.task(tid)
    snap = json.loads(row["snapshot"])
    assert row["seed"] is snap["seed"] is answer.json()["seed"] is None
    assert snap["unet"] == e.kd.MODEL and snap["vae"] == e.kd.VAE
    assert snap["hires"]["nativeScale"] == native and snap["hires"]["scaleMode"] == "kandinsky"
    assert snap["hires"]["rounds"] == 1 and not snap["loras"]
    assert e.kd.is_graph(snap["workflow"])
    assert not any(node["class_type"].startswith("KSampler") for node in snap["workflow"].values())


def test_kandinsky_gallery_has_no_fake_sampling_params(env, monkeypatch):
    e = env
    tid, = e.client.post(e.hires, json={"mode": "kandinsky", "scale": 1.5}).json()["tasks"]
    row = e.task(tid)
    snap = json.loads(row["snapshot"])
    buf = io.BytesIO()
    Image.new("RGB", (768, 576)).save(buf, "PNG")
    monkeypatch.setattr(e.core.OP, "open", lambda *a, **kw: io.BytesIO(buf.getvalue()))
    assert e.core.SCH._save_inner(row, snap, tid, {"filename": "result.png"}, [], 0,
                                  768, 576, "", "", snap)
    image = e.db.q("SELECT * FROM images WHERE task_id=?", (tid,), one=True)
    with Image.open(image["path"]) as result:
        assert json.loads(result.text["krea_studio"])["krea_studio"]["seed"] is None
    iid = image["id"]
    detail = e.client.get(f"/api/image/detail?id={iid}").json()
    assert not detail["missing"] and not detail["samplingStages"] and not detail["loras"]
    assert detail["hires"]["nativeScale"] == 2 and detail["image"]["seed"] is None
    assert e.client.post("/api/image/reuse", json={"id": iid, "batch": e.batch}).status_code == 409
    assert e.client.post("/api/image/regen", json={"id": iid, "seedMode": "new"}).status_code == 409


def test_kandinsky_import_preserves_base_and_legacy_caps(env):
    e = env
    for mode in ("latent", "pixel", "seedvr2"):
        req = dict(width=512, height=384, mode=mode, scale=3)
        assert e.client.post("/api/images/hires-plan", json=req).status_code == 422
    req = {"batch": e.batch, "text": "morning", "secondPass": True, "secondPassMode": "kandinsky"}
    preview, = e.client.post("/api/import", json=dict(req, dryRun=True)).json()["preview"]
    assert preview["passes"] == 1 and preview["upMode"] == "kandinsky"
    tid, = e.client.post("/api/import", json=req).json()["tasks"]
    snap = json.loads(e.task(tid)["snapshot"])
    assert snap["upMode"] == "kandinsky" and snap["steps"] == 8 and "upSteps" not in snap
    assert snap["kandinsky"]["nativeScale"] == 2 and e.kd.is_graph(snap["workflow"])
    assert snap["unet"] == e.core.DEFAULTS["unet"]
    e.db.x("UPDATE images SET snapshot=? WHERE id=?", (json.dumps(snap), e.image))
    detail = e.client.get(f"/api/image/detail?id={e.image}").json()
    assert detail["params"]["kandinsky"] == snap["kandinsky"]


def test_kandinsky_missing_prevents_staging_and_dispatch(env, monkeypatch):
    e = env
    assert e.client.get("/api/kandinsky/status").json() == e.kd_state
    e.kd_state.update(ready=False, missing=[e.kd.MODEL], message="missing " + e.kd.MODEL)
    assert e.client.post(e.hires, json={"mode": "kandinsky"}).status_code == 409
    assert not e.staged.exists() and not e.db.q("SELECT id FROM tasks")
    e.db.set_settings(dict(upMode="kandinsky", up=4, upPasses=4))
    req = {"batch": e.batch, "prompt": "river", "seed": 0, "start": False}
    assert e.client.post("/api/compose", json=req).status_code == 409
    e.kd_state["ready"] = True
    tid, = e.client.post("/api/compose", json=req).json()["tasks"]
    snap = json.loads(e.task(tid)["snapshot"])
    assert snap["seed"] == 0 and snap["upPasses"] == 2 and snap["kandinsky"]["nativeScale"] == 4
    e.kd_state["ready"] = False
    monkeypatch.setattr(e.core, "model_status", lambda *a: {"status": "ok"})
    monkeypatch.setattr(e.core, "comfy", lambda *a, **kw: pytest.fail("submitted after model removed"))
    e.core.Scheduler()._run_task(e.task(tid), [], {})
    assert e.task(tid)["status"] == "failed" and e.kd.MODEL in e.task(tid)["error"]
    assert not e.db.q("SELECT * FROM attempts")


def test_seedvr_colors_preserve_zero_and_separate_task_identity(env):
    e = env
    sample = dict(name="sky", prompt="sky", seed=0)
    params = dict(e.db.get_settings(), upMode="seedvr2", seedvrStrength=0)
    base, key = e.core.freeze_plan(sample, params, [], {})
    other, key2 = e.core.freeze_plan(sample, dict(params, seedvrColor="lab"), [], {})
    assert key != key2 and base["workflow"] == other["workflow"]
    assert other["seedvrColor"] == other["seedvr2"]["seedvrColor"] == "lab"
    assert other["seedvrStrength"] == other["seedvr2"]["seedvrStrength"] == 0
    assert e.core.upscale_metadata(other)["seedvrStrength"] == 0
    methods = [n["inputs"]["color_correction_method"] for n in other["workflow"].values()
               if n["class_type"] == "SeedVR2PostProcessing"]
    assert methods == ["none"]
    for mode in ("direct", "latent", "kandinsky"):
        plain = dict(params, upMode=mode)
        s, a = e.core.freeze_plan(sample, plain, [], {})
        _, b = e.core.freeze_plan(sample, dict(plain, seedvrColor="adain", seedvrStrength=38), [], {})
        assert a == b and "seedvrColor" not in s and "seedvrStrength" not in s


def test_seedvr_color_hires_inherits_target_and_rechecks_blend(env, monkeypatch):
    e = env
    target = e.db.x("INSERT INTO batches(name,created_at) VALUES('target',1)")
    defaults = dict(seedvrColor="lab", seedvrStrength=38)
    e.client.post("/api/batch/overrides", json={"id": target, "patch": defaults}).raise_for_status()
    req = {"mode": "seedvr2", "batch": target}
    first, = e.client.post(e.hires, json=req).json()["tasks"]
    snap = json.loads(e.task(first)["snapshot"])
    assert all(snap["hires"][k] == v for k, v in defaults.items())
    blend, = [n for n in snap["workflow"].values() if n["class_type"] == "ImageBlend"]
    assert blend["inputs"]["blend_factor"] == 0.38
    zero = dict(req, seedvrStrength=0)
    second, = e.client.post(e.hires, json=zero).json()["tasks"]
    third, = e.client.post(e.hires, json=dict(zero, seedvrColor="adain")).json()["tasks"]
    assert len({first, second, third}) == 3
    assert e.client.post(e.hires, json=zero).json()["existing"] == [second]
    assert json.loads(e.task(second)["snapshot"])["hires"]["seedvrStrength"] == 0

    def missing(url):
        raise ValueError("ImageBlend unavailable")

    monkeypatch.setattr(e.seed, "check_blend", missing)
    e.db.set_settings(dict(upMode="seedvr2", **defaults))
    assert e.client.post(e.hires, json=req).status_code == 409
    body = dict(batch=target, prompt="lake", start=False)
    assert e.client.post("/api/compose", json=body).status_code == 409
    assert e.client.post(e.hires, json=zero).status_code == 200


@pytest.mark.parametrize("bad", [True, -1, 101, 3.5, 5.0, "50", None])
def test_seedvr_strength_strict_integer(env, bad):
    e = env
    assert e.client.post(e.hires, json={"mode": "seedvr2", "seedvrStrength": bad}).status_code == 422
    assert e.client.post("/api/settings", json={"seedvrStrength": bad}).status_code == 400
    assert e.client.post("/api/param", json={"key": "seedvrStrength", "value": bad}).status_code == 400
    assert not e.staged.exists()


def test_seedvr_color_settings_reuse_and_import_do_not_edit_frozen_task(env):
    e = env
    values = dict(upMode="seedvr2", seedvrColor="adain", seedvrStrength=26)
    e.db.set_settings(values)
    req = dict(batch=e.batch, prompt="light", seed=0, start=False)
    tid, = e.client.post("/api/compose", json=req).json()["tasks"]
    frozen = e.task(tid)["snapshot"]
    e.db.x("UPDATE images SET snapshot=? WHERE id=?", (frozen, e.image))
    e.db.set_settings(dict(seedvrColor="none", seedvrStrength=0))
    detail = e.client.get(f"/api/image/detail?id={e.image}").json()
    assert all(detail["params"][k] == v for k, v in values.items())
    applied = e.client.post("/api/image/reuse", json={"id": e.image, "batch": e.batch}).json()["applied"]
    assert all(applied[k] == v for k, v in values.items())
    request = dict(scope="batch", batch=e.batch, parts=["upscale"],
                   params=dict(upMode="seedvr2", seedvrColor="lab", seedvrStrength=0))
    result = e.client.post("/api/workflow/apply", json=request).json()["effective"]
    assert result["seedvrColor"] == "lab" and result["seedvrStrength"] == 0
    request["params"]["seedvrColor"] = "bogus"
    assert e.client.post("/api/workflow/apply", json=request).status_code == 400
    assert e.task(tid)["snapshot"] == frozen
