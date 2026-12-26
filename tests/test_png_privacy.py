"""无损分享开关：块保真、工作流隔离、快照和失败路径。无需 ComfyUI。"""
import io
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import core
import meta_reader
import scheduler
from png_privacy import strip_png


def chunk(tag, val):
    return struct.pack(">I", len(val)) + tag + val + struct.pack(">I", zlib.crc32(tag + val))


def png(mode="RGBA"):
    out, info = io.BytesIO(), PngInfo()
    info.add_text("prompt", '{"30":{"class_type":"LoraLoader","inputs":{"lora_name":"private"}}}')
    info.add_text("parameters", "private", zip=True)
    info.add_itxt("workflow", "private", zip=True)
    info.add_itxt("krea_studio", "private")
    info.add_itxt("other_vendor", "private")
    im = Image.new(mode, (72, 64), 45000 if mode == "I;16" else 1)
    if mode == "P":
        im.putpalette([0, 0, 255, 100, 200, 0])
        im.info["transparency"] = 1
    im.save(out, format="PNG", pnginfo=info, compress_level=0, dpi=(150, 150))
    data = out.getvalue()
    return (data[:33] + chunk(b"eXIf", b"private") + chunk(b"gAMA", struct.pack(">I", 45455))
            + chunk(b"vpAg", b"private") + data[33:-12] + chunk(b"tEXt", b"prompt\x00private")
            + data[-12:] + b"private")


@pytest.mark.parametrize("mode", ["RGBA", "RGB", "I;16", "P"])
def test_keep_encoded_pixels_and_display(mode):
    raw = png(mode)
    clean = strip_png(raw)
    assert b"private" not in clean and clean == strip_png(clean)
    assert raw[raw.index(b"IDAT") - 4:raw.rindex(b"tEXt") - 4] in clean
    with Image.open(io.BytesIO(raw)) as a, Image.open(io.BytesIO(clean)) as b:
        assert not b.text and not b.getexif()
        assert a.mode == b.mode and a.tobytes() == b.tobytes()
        assert a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()
        for key in ("dpi", "gamma", "transparency"):
            assert a.info.get(key) == b.info.get(key)


@pytest.fixture
def env(monkeypatch, tmp_path):
    db = core.DBH(str(tmp_path / "test.db"))
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "lora_lib", lambda: [])
    db.set_settings({"loraMode": "none", "outDir": str(tmp_path), "sharpen": 30})
    bid = db.x("INSERT INTO batches(name,created_at) VALUES('private',1)")
    return db, TestClient(app.app), bid, tmp_path


def compose(env, **opts):
    db, client, bid, _ = env
    r = client.post("/api/compose", json=dict(batch=bid, prompt="private", start=False, seed=42, **opts))
    assert r.status_code == 200, r.text
    return db.q("SELECT * FROM tasks WHERE id=?", (r.json()["tasks"][0],), one=True)


def test_setting_and_frozen_identity(env):
    db, client, bid, _ = env
    before = compose(env)
    assert not json.loads(before["snapshot"])["stripMetadata"]
    for value in ("false", 1, "yes"):
        assert client.post("/api/settings", json={"stripMetadata": value}).status_code == 400
        assert client.post("/api/batch/overrides", json={"id": bid, "patch": {"stripMetadata": value}}).status_code == 400
    assert client.post("/api/param", json={"scope": "batch", "batch": bid, "key": "stripMetadata", "value": True}).is_success
    after = compose(env)
    snap = json.loads(after["snapshot"])
    assert snap["stripMetadata"] is True and after["cfg_hash"] != before["cfg_hash"]
    graph = snap["workflow"]
    assert graph == json.loads(before["snapshot"])["workflow"]
    assert scheduler._private_workflow(graph)["9"]["class_type"] == "PreviewImage"
    assert graph["9"]["class_type"] == "SaveImage"
    off = compose(env, stripMetadata=False, negDisabled=True)
    assert json.loads(off["snapshot"])["disableNeg"] and not json.loads(off["snapshot"])["stripMetadata"]
    assert client.post("/api/batch/overrides", json={"id": bid, "patch": {"stripMetadata": None}}).is_success
    assert json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (after["id"],), one=True)["snapshot"])["stripMetadata"]
    assert client.post("/api/tasks/refreeze", json={"ids": [after["id"]]}).is_success
    assert not json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (after["id"],), one=True)["snapshot"])["stripMetadata"]


def resave(env, monkeypatch, data):
    db, client, bid, path = env
    row = compose(env, stripMetadata=True)
    meta = json.dumps(dict(filename="private.png", type="temp"))
    db.x("UPDATE tasks SET out_meta=? WHERE id=?", (meta, row["id"]))
    def fetch(url, **kwargs):
        assert "type=temp" in url
        return io.BytesIO(data)
    monkeypatch.setattr(core.OP, "open", fetch)
    return row["id"], core.Scheduler().resave(row["id"])


def test_resave_no_recipe_leaks_or_duplicate(env, monkeypatch):
    db, client, bid, folder = env
    raw = png()
    tid, saved = resave(env, monkeypatch, raw)
    assert saved
    im = db.q("SELECT * FROM images WHERE task_id=?", (tid,), one=True)
    dest = Path(im["path"])
    assert dest.read_bytes() == strip_png(raw)
    assert "private" not in dest.name and not (folder / "_studio_log.jsonl").exists()
    assert not Image.open(dest.with_name(dest.stem + "_sharp.png")).text
    assert meta_reader.read_png_meta(str(dest))["source"] == "unknown"
    info = client.get(f"/api/image/detail?id={im['id']}").json()
    assert info["stripMetadata"] and info["workflow"] and info["prompts"]["final"] == "private"
    assert core.Scheduler().resave(tid)
    assert len(list(folder.glob("*.png"))) == 2
    assert db.q("SELECT count(*) n FROM images", one=True)["n"] == 1


def test_temp_output_with_lost_snapshot_fails_closed(env, monkeypatch):
    db, _, _, folder = env
    row = compose(env, stripMetadata=True)
    db.x("UPDATE tasks SET snapshot=NULL,out_meta=? WHERE id=?",
         (json.dumps({"filename": "private.png", "type": "temp"}), row["id"]))
    monkeypatch.setattr(core.OP, "open", lambda *a, **kw: io.BytesIO(png()))
    assert not core.Scheduler().resave(row["id"])
    assert not list(folder.glob("*.png"))


@pytest.mark.parametrize("bad", ["truncated", "crc", "not_png", "disk_error"])
def test_private_failure_never_falls_back(env, monkeypatch, bad):
    raw = png()
    if bad == "crc":
        raw = raw[:31] + bytes([raw[31] ^ 1]) + raw[32:]
    elif bad == "truncated":
        raw = raw[:-21]
    elif bad == "not_png":
        raw = b"not png"
    else:
        def fail(*args):
            raise OSError("disk full")
        monkeypatch.setattr("png_privacy.os.replace", fail)
    tid, saved = resave(env, monkeypatch, raw)
    assert not saved and not env[0].q("SELECT * FROM images WHERE task_id=?", (tid,))
    for glob in ("*.raw", "*.part", "*.png", "*.jsonl"):
        assert not list(env[3].glob(glob))
