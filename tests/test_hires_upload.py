"""External photo upscaling: isolated API, real image processing, SQLite, no GPU."""
import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin


def picture(fmt="PNG", size=(302, 199), color="orange", animated=False):
    buf, info = io.BytesIO(), PngImagePlugin.PngInfo()
    info.add_text("workflow", "private-recipe")
    opts = {"pnginfo": info}
    if fmt == "JPEG":
        exif = Image.Exif()
        exif[274], exif[270] = 6, "private-recipe"
        opts["exif"] = exif
    if animated:
        opts.update(save_all=True, append_images=[Image.new("RGB", size, "blue")])
    Image.new("RGB", size, color).save(buf, fmt, **opts)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key, name in (("STUDIO_DB", "boot.db"), ("STUDIO_OUT_DIR", "out"),
                      ("COMFY_DIR", "comfy"), ("STUDIO_LORA_DIR", "loras")):
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setenv("COMFY_URL", "invalid://offline")
    import app
    import core
    import seedvr2
    import kandinsky

    root, out = tmp_path / "comfy", tmp_path / "out" / "target"
    (root / "input").mkdir(parents=True)
    out.mkdir(parents=True)
    db = core.DBH(str(tmp_path / "queue.db"))
    db.set_settings(dict(comfyDir=str(root), outDir=str(out.parent), stripMetadata=False))
    overrides = dict(outDir=str(out), stripMetadata=True, seedvrColor="lab", seedvrStrength=38)
    batch = db.x("INSERT INTO batches(name,created_at,overrides) VALUES('target',1,?)", (json.dumps(overrides),))
    for mod in (app, core):
        monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(core, "COMFY", "invalid://offline")
    monkeypatch.setattr(core, "comfy", lambda *a, **kw: pytest.fail("不应向 ComfyUI 发送请求"))
    monkeypatch.setattr(core, "OUT_ROOT", str(out.parent))
    state = {"ready": True, "message": "ok"}
    for mod in (seedvr2, kandinsky):
        monkeypatch.setattr(mod, "status", lambda url: state)
    monkeypatch.setattr(seedvr2, "check_blend", lambda url: None)
    client = TestClient(app.app)

    def send(params, data=None, name="private-name.png"):
        body = params if isinstance(params, str) else json.dumps(params)
        return client.post("/api/images/hires-upload", data={"params": body},
                           files={"file": (name, picture() if data is None else data, "application/octet-stream")})

    return SimpleNamespace(send=send, client=client, db=db, core=core, out=out, folder=root / "input" / "studio_hires",
                           state=state, req=dict(batch=batch, mode="seedvr2", scale=2))


@pytest.mark.parametrize("fmt,mode", [("PNG", "seedvr2"), ("JPEG", "seedvr2"), ("WEBP", "kandinsky")])
def test_external_is_pixel_only_and_deduplicated(env, fmt, mode):
    data = picture(fmt)
    req = dict(env.req, mode=mode)
    res = env.send(req, data)
    assert res.status_code == 200, res.text
    tid, = res.json()["tasks"]
    assert env.send(req, data, "renamed.png").json()["existing"] == [tid]
    assert not env.db.q("SELECT id FROM images")
    row, = env.db.q("SELECT * FROM tasks")
    assert (row["id"], row["batch_id"], row["status"]) == (tid, req["batch"], "pending")
    assert "private-name" not in str(row) and "private-recipe" not in str(row)
    snap = json.loads(row["snapshot"])
    assert snap["outDir"] == str(env.out) and snap["stripMetadata"] is True
    assert not snap["loras"] and not snap["clip"]
    meta = snap["hires"]
    assert meta["external"] is True and meta["sourceImageId"] is None and meta["scaleMode"] == mode
    w, h = (199, 302) if fmt == "JPEG" else (302, 199)
    assert (meta["fromW"], meta["fromH"]) == (w, h)
    assert res.json()["size"] == [row["w"], row["h"]] == [w * 2, h * 2]
    assert row["seed"] == snap["seed"] == res.json()["seed"] == (0 if mode == "seedvr2" else None)
    if mode == "seedvr2":
        assert meta["seedvrColor"] == "lab" and meta["seedvrStrength"] == 38
    load, = [n for n in snap["workflow"].values() if n["class_type"] == "LoadImage"]
    path, = env.folder.iterdir()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == meta["sha256"] and path.name == f"src_{digest}.png"
    assert load["inputs"]["image"] == f"studio_hires/{path.name}"
    with Image.open(path) as image:
        assert image.format == "PNG" and image.mode == "RGB" and image.size == (w, h) and not image.info


def test_identity_tracks_pixels_and_color_override(env):
    override = dict(env.req, seedvrColor="adain", seedvrStrength=0)
    for req, color in [(env.req, "red"), (override, "red"), (override, "blue")]:
        assert len(env.send(req, picture(color=color)).json()["tasks"]) == 1
    rows = env.db.q("SELECT cfg_hash,snapshot FROM tasks ORDER BY id")
    assert len({r["cfg_hash"] for r in rows}) == 3 and len(list(env.folder.iterdir())) == 2
    meta = json.loads(rows[-1]["snapshot"])["hires"]
    assert meta["seedvrColor"] == "adain" and meta["seedvrStrength"] == 0


def test_invalid_uploads_never_stage_or_queue(env):
    for bad in ("{", "[]", {"mode": "seedvr2"}, dict(env.req, mode="pixel"), dict(env.req, mode="latent"),
                dict(env.req, scale=3), dict(env.req, seedvrStrength=2.5), dict(env.req, seedMode="fixed")):
        assert env.send(bad).status_code == 422, bad
    for data in (b"invalid", picture(size=(63, 96)), picture(animated=True), picture("GIF")):
        assert env.send(env.req, data).status_code == 422
    env.state.update(ready=False, message="missing model")
    assert env.send(env.req).status_code == 409
    env.db.x("UPDATE batches SET archived=1")
    assert env.send(env.req).status_code == 404
    assert not list(env.folder.glob("*"))
    assert not env.db.q("SELECT id FROM images") and not env.db.q("SELECT id FROM tasks")


def test_staged_file_conflict_blocks_upload_replay_and_dispatch(env):
    tid, = env.send(env.req).json()["tasks"]
    db = env.db
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    result = env.out / "result.png"
    result.write_bytes(picture(size=(row["w"], row["h"])))
    db.x("UPDATE tasks SET status='completed' WHERE id=?", (tid,))
    iid = db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,snapshot,created_at) VALUES(?,?,?,?,?,?,?,1)",
               (tid, row["batch_id"], str(result), row["w"], row["h"], row["seed"], row["snapshot"]))

    def replay():
        return env.client.post("/api/image/regen", json={"id": iid, "seedMode": "same"})

    replay_id = replay().json()["task"]
    source, = env.folder.iterdir()
    replaced = picture(color="blue")
    source.write_bytes(replaced)
    assert env.send(env.req).status_code == 422 and source.read_bytes() == replaced
    assert replay().status_code == 409
    assert len(db.q("SELECT id FROM tasks")) == 2
    pending = db.q("SELECT * FROM tasks WHERE id=?", (replay_id,), one=True)
    env.core.Scheduler()._run_task(pending, [], {})
    failed = db.q("SELECT status,error FROM tasks WHERE id=?", (replay_id,), one=True)
    assert failed["status"] == "failed" and "SHA-256" in failed["error"]
    assert not db.q("SELECT * FROM attempts")


@pytest.fixture
def painting(env, monkeypatch):
    import app
    import local_paint
    import paint_regions

    monkeypatch.setattr(env.core, "COMFY", "http://127.0.0.1:8188")
    monkeypatch.setattr(local_paint, "status", lambda *args: env.state)
    monkeypatch.setattr(env.core, "model_status", lambda *args: dict(status="ok"))
    monkeypatch.setattr(app, "_check_upscale_graph", lambda graph: None)
    mask = io.BytesIO()
    Image.new("L", (1024, 256), 200).save(mask, format="PNG")
    monkeypatch.setattr(paint_regions, "detect", lambda *a: (
        [dict(kind="eyes", slot=0, box=[50, 45, 150, 80])], mask.getvalue(), 1))
    env.db.set_settings(dict(unet="test", clip="test", clipType="krea2", vae="test"))
    env.req.update(mode="localpaint", longEdge=4096)
    return env


def test_local_paint_upload_and_provenance(painting):
    import scheduler
    env = painting
    res = env.send(env.req)
    assert res.status_code == 200, res.text
    tid, = res.json()["tasks"]
    assert res.json()["paint"] == dict(faces=1, regions=1, loras=0)
    assert env.send(env.req).json()["existing"] == [tid]
    row = env.db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    snap = json.loads(row["snapshot"])
    meta, graph = snap["hires"], snap["workflow"]
    assert meta["external"] and meta["paint"]["loraMode"] == "none"
    assert "private-recipe" not in str(snap) and snap["stripMetadata"] is True
    scheduler.check_external_input(graph, meta, hires=True)
    assert env.send(dict(env.req, paint={"strength": 24})).json()["tasks"]
    (env.folder.parent / meta["maskInput"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        scheduler.check_external_input(graph, meta, hires=True)
    assert env.send(env.req).status_code == 422
    assert not env.db.q("SELECT * FROM images")


def test_local_paint_cleanup_is_frozen_and_separates_legacy_tasks(painting, monkeypatch):
    import base64
    import paint_regions

    env = painting
    detect = paint_regions.detect
    guides = [None]
    def analysis(pixels, root, opts):
        _, mask, n = detect(pixels, root, opts)
        face = dict(kind="face", slot=0, box=[32, 10, 165, 165])
        if opts.get("cleanSkin") and guides[0]:
            face["skinGuide"] = guides[0]
        return [face], mask, n

    monkeypatch.setattr(paint_regions, "detect", analysis)
    env.req.update(paint={"eyes": False, "micro": 0}, seedMode="fixed", seed=307)
    previous, = env.send(env.req).json()["tasks"]
    guides[0] = base64.b64encode(b"\xff" * 1152).decode("ascii")
    tid, = env.send(env.req).json()["tasks"]
    assert tid != previous and env.send(env.req).json()["existing"] == [tid]
    def snapshot(i):
        return json.loads(env.db.q("SELECT snapshot FROM tasks WHERE id=?", (i,), one=True)["snapshot"])

    new = snapshot(tid)
    assert new["workflow"] == snapshot(previous)["workflow"]
    assert "cleanSchema" not in snapshot(previous)["hires"]["paint"]
    paint = new["hires"]["paint"]
    assert paint["cleanSchema"] == 1 and "microSchema" not in paint
    assert paint["regions"][0]["skinGuide"] == guides[0]
    assert "cleanSkin" not in paint and "skinGuide" not in str(new["workflow"])
    guides[0] = base64.b64encode(b"\xaa" * 1152).decode("ascii")
    assert env.send(env.req).json()["tasks"]
    small, = env.send(dict(env.req, longEdge=None, scale=2)).json()["tasks"]
    assert "cleanSchema" not in snapshot(small)["hires"]["paint"]
    assert not env.db.q("SELECT * FROM images")


def test_local_paint_gallery_keeps_source_and_loras(painting):
    import scheduler
    env = painting
    orig = env.out / "original.png"
    orig.write_bytes(picture())
    src = dict(unet="test", clip="test", clipType="krea2", vae="test", seed=951,
               finalPrompt="black hair, golden eyes", loras=[dict(name="x", weight=.37, clipWeight=0)],
               workflow={"bad": {"class_type": "Foreign"}})
    iid = env.db.x("INSERT INTO images(batch_id,path,w,h,seed,snapshot,created_at) VALUES(?,?,302,199,951,?,1)",
                   (env.req["batch"], str(orig), json.dumps(src)))
    route = f"/api/images/{iid}/hires"
    r = env.client.post(route, json=env.req)
    assert r.status_code == 200, r.text
    tid, = r.json()["tasks"]
    assert r.json()["paint"]["loras"] == 1
    assert env.client.post(route, json=env.req).json()["existing"] == [tid]
    snap = json.loads(env.db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    assert "Foreign" not in str(snap["workflow"])
    assert snap["hires"]["sourceImageId"] == iid and not snap["hires"]["external"]
    assert snap["loras"] == src["loras"] and snap["seed"] == 951
    assert orig.read_bytes() == picture()
    scheduler.check_external_input(snap["workflow"], snap["hires"], hires=True)
    bad = dict(snap["hires"], maskInput="../bad")
    with pytest.raises(ValueError, match="遮罩"):
        scheduler.check_external_input(snap["workflow"], bad, hires=True)


def test_local_paint_invalid_modes_and_missing_deps(painting):
    env = painting
    assert env.send(dict(env.req, paint=dict(face=False, eyes=False, hair=False, fabric=False))).status_code == 422
    assert env.send(dict(env.req, paint=dict(strength=5))).status_code == 422
    env.state.update(ready=False, message="missing")
    assert env.send(env.req).status_code == 409
    assert not env.db.q("SELECT * FROM tasks")
