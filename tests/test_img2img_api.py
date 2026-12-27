"""Full image conditioning from a file or a gallery record, no GPU or external connection."""
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

import image_input


def picture(color="orange", size=(320, 240), fmt="PNG"):
    buf = io.BytesIO()
    text = PngImagePlugin.PngInfo()
    text.add_text("workflow", "private source metadata")
    Image.new("RGB", size, color).save(buf, format=fmt, pnginfo=text)
    return buf.getvalue()


@pytest.fixture
def ui(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "boot.db"))
    monkeypatch.setenv("STUDIO_OUT_DIR", str(tmp_path / "out"))
    import app
    import core
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    comfy = tmp_path / "comfy"
    comfy.mkdir()
    db = core.DBH(str(tmp_path / "test.db"))
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "_allowed_file_roots", lambda: [str(out)])
    monkeypatch.setattr(app, "lora_lib", lambda: ["ink.safetensors"])
    monkeypatch.setattr(app, "notes", lambda: {})
    db.set_settings(dict(comfyDir=str(comfy), outDir=str(out), stripMetadata=True, cfg=2.0, disableNeg=False,
                         loraMode="fixed", loraFixed=[dict(name="ink.safetensors",weight=.5)], upMode="seedvr2"))
    batch = db.x("INSERT INTO batches(name,created_at,overrides) VALUES('i2i',1,?)",
                 (json.dumps({"pre":"dawn", "steps":10, "outW":1008, "outH":1008}),))
    path = out/"source.png"
    path.write_bytes(picture())
    img = db.x("INSERT INTO images(batch_id,path,w,h,seed,created_at) VALUES(?,?,320,240,0,1)", (batch,str(path)))
    return SimpleNamespace(client=TestClient(app.app), app=app, db=db, path=path, batch=batch,
                           img=img, root=comfy / "input", form=dict(batch=batch,prompt="paper boat",image_id=img))


def test_gallery_no_snapshot_replay_and_repair(ui):
    e = ui
    b = e.db.q("SELECT * FROM batches",one=True)
    resp = e.client.post("/api/img2img",data=dict(e.form, strength=.65, edge=1024, seed=0, count=2, negative="snow"))
    assert resp.status_code==200,resp.text
    assert resp.json()["seeds"]==[0,1] and resp.json()["size"]==[1024,768]
    rows = e.db.q("SELECT * FROM tasks ORDER BY id")
    assert [r["id"] for r in rows]==resp.json()["tasks"]
    assert all(r["status"]=="pending" for r in rows)
    assert e.db.q("SELECT * FROM batches",one=True)==b
    assert e.db.get_settings()["upMode"]=="seedvr2"
    snap=json.loads(rows[0]["snapshot"])
    assert snap["img2img"]["sourceImageId"]==e.img and snap["img2img"]["strength"]==.65
    assert snap["stripMetadata"] and snap["upMode"]=="direct" and snap["seed"]==0
    assert "dawn, paper boat"==snap["finalPrompt"] and snap["finalNegative"]=="snow"
    assert snap["loras"][0]["name"]=="ink.safetensors" and snap["steps"]==10
    assert e.client.post("/api/tasks/refreeze",json={"ids":resp.json()["tasks"]}).status_code==409
    stage=e.root / snap["img2img"]["input"]
    assert e.path.read_bytes()==picture()
    with Image.open(stage) as im:
        assert not im.info and im.size==(320,240) and im.mode=="RGB"
    iid=e.db.x("INSERT INTO images(batch_id,path,w,h,seed,created_at,snapshot) VALUES(?,?,1024,768,0,2,?)",
               (e.batch,str(e.path),rows[0]["snapshot"]))
    assert e.client.get("/api/image/detail",params={"id":iid}).json()["img2img"]["strength"]==.65
    page=e.client.get("/api/images",params={"batch":e.batch,"compact":1}).json()["items"]
    assert next(i for i in page if i["id"]==iid)["summary"]["operation"]=="img2img"
    replay=e.client.post("/api/image/regen",json={"id":iid,"seed":123})
    assert replay.status_code==200,replay.text
    rs=e.db.q("SELECT snapshot FROM tasks WHERE id=?",(replay.json()["task"],),one=True)
    assert json.loads(rs["snapshot"])["workflow"]["7"]["inputs"]["seed"]==123
    stage.write_bytes(picture("red"))
    assert e.client.post("/api/image/regen",json={"id":iid,"seed":124}).status_code==409
    assert e.client.post("/api/img2img",data=e.form).status_code==422
    assert stage.read_bytes()==picture("red")


@pytest.mark.parametrize("fmt", ["JPEG","PNG","WEBP"])
def test_upload_has_no_path_or_recipe_and_varies_by_pixels(ui,fmt):
    e=ui
    for color in ["red","blue"]:
        resp=e.client.post("/api/img2img",data=dict(batch=e.batch,prompt="test",seed=99),
                           files={"file":("../../leak.txt",picture(color,(456,321),fmt),"text/plain")})
        assert resp.status_code==200,resp.text
        assert resp.json()["size"]==[464,320]
    rows=e.db.q("SELECT cfg_hash,snapshot FROM tasks")
    assert len({r["cfg_hash"] for r in rows})==2
    for row in rows:
        snap=json.loads(row["snapshot"])
        assert not snap["img2img"]["sourceImageId"] and "leak.txt" not in row["snapshot"]
        assert snap["workflow"]["7"]["inputs"]["denoise"]==.4
        assert (e.root/snap["img2img"]["input"]).is_file()


def test_source_validation_and_archived_batch(ui):
    e=ui
    for changes in ({"image_id":None},{"image_id":999},{"prompt":"  "},{"edge":5000},{"strength":0},
                    {"strength":"nan"},{"count":9},{"seed":-1},{"seed":2**53-1,"count":2}):
        assert e.client.post("/api/img2img",data={**e.form,**changes}).status_code in (404,422)
    assert e.client.post("/api/img2img",data=e.form,files={"file":("s.png",picture())}).status_code==422
    data=dict(batch=e.batch,prompt="t")
    for bad in [b"no", picture(size=(63,64)), picture(fmt="GIF")]:
        assert e.client.post("/api/img2img",data=data,files={"file":("t.png",bad)}).status_code==422
    e.db.x("UPDATE batches SET archived=1")
    assert e.client.post("/api/img2img",data=e.form).status_code==404
    assert not e.db.q("SELECT * FROM tasks") and not e.root.exists()


def test_exif_rotation_and_size_limit(monkeypatch):
    with io.BytesIO() as data:
        exif=Image.Exif()
        exif[274]=6
        Image.new("RGB",(128,64),"green").save(data,format="JPEG",exif=exif)
        data.seek(0)
        png,meta=image_input.prepare(data,0)
    assert meta["fromW"]==64 and meta["fromH"]==128
    with Image.open(io.BytesIO(png)) as im:
        assert not im.info and im.size==(64,128)
    monkeypatch.setattr(image_input,"MAX_BYTES",2)
    with pytest.raises(ValueError,match="24 MiB"):
        image_input.prepare(io.BytesIO(b"xxx"),0)


def test_img2img_local_lora_overrides_are_isolated_and_ordered(ui, monkeypatch):
    e = ui
    items = [dict(name="water.safetensors", weight=0.335, clipWeight=-0.15),
             dict(name="ink.safetensors", weight=0.7, clipWeight=0)]
    monkeypatch.setattr(e.app, "lora_lib", lambda: [x["name"] for x in items])
    preset = {"id": 31, "name": "晨风", "items": items}
    e.db.set_settings(dict(loraPresets=[preset], loraExclude=["water.safetensors"]))
    before = e.db.get_settings()
    batch = e.db.q("SELECT * FROM batches", one=True)

    def send(**args):
        result = e.client.post("/api/img2img", data=dict(e.form, seed=42, count=2, **args))
        assert result.status_code == 200, result.text
        rows = [e.db.q("SELECT snapshot,cfg_hash FROM tasks WHERE id=?", (tid,), one=True)
                for tid in result.json()["tasks"]]
        snapshots = [json.loads(row["snapshot"]) for row in rows]
        assert all(x["loras"] == snapshots[0]["loras"] for x in snapshots)
        assert e.db.get_settings() == before and e.db.q("SELECT * FROM batches", one=True) == batch
        return snapshots[0], rows[0]["cfg_hash"]

    group, key = send(lora_mode="fixed", lora_preset_id=31, lora_items=json.dumps(items))
    assert group["loras"] == items and group["importLoraPresetName"] == "晨风"
    wf = group["workflow"]
    assert wf["30"]["class_type"] == "LoraLoader" and wf["30"]["inputs"]["strength_clip"] == -0.15
    assert wf["30"]["inputs"]["strength_model"] == 0.335
    assert wf["31"]["class_type"] == "LoraLoaderModelOnly" and wf["31"]["inputs"]["model"] == ["30", 0]
    assert wf["7"]["inputs"]["model"] == ["31", 0] and wf["4"]["inputs"]["clip"] == ["30", 1]
    reverse, rev_key = send(lora_mode="fixed", lora_items=json.dumps(items[::-1]))
    assert reverse["loras"] == items[::-1] and not reverse.get("importLoraPresetId")
    off, off_key = send(lora_mode="none")
    assert not off["loras"] and not any("LoraLoader" in n["class_type"] for n in off["workflow"].values())
    inherited, old_key = send()
    assert inherited["loras"] == [dict(name="ink.safetensors", weight=.5, clipWeight=0)]
    assert len({key, rev_key, off_key, old_key}) == 4


def test_img2img_invalid_lora_is_rejected_before_staging(ui):
    e = ui
    ok = dict(name="ink.safetensors", weight=0.5, clipWeight=0)
    def send(mode, items, **more):
        payload = dict(e.form, lora_mode=mode, lora_items=json.dumps(items), **more)
        return e.client.post("/api/img2img", data=payload)
    for items in ([], [ok, ok], [dict(ok, weight=-1)], [dict(ok, clipWeight=4)],
                  [dict(ok, weight="NaN")], [dict(ok, name="absent.safetensors")],
                  [dict(ok, name="../private")], [ok]*33, "bad", None):
        assert send("fixed", items).status_code == 422
    assert send("none", [ok]).status_code == 422
    assert send("random", [ok]).status_code == 422
    assert send("inherit", [ok]).status_code == 422
    assert send("fixed", [ok], lora_preset_id=999).status_code == 409
    e.db.set_settings({"loraPresets":[dict(id=22, name="changed", items=[dict(ok, weight=0.9)])]})
    assert send("fixed", [ok], lora_preset_id=22).status_code == 409
    e.db.x("UPDATE batches SET overrides=?", (json.dumps({"loraDisabled":["ink.safetensors"]}),))
    assert send("fixed", [ok]).status_code == 422
    assert not e.db.q("SELECT * FROM tasks") and not e.root.exists()
