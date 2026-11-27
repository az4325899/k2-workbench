# -*- coding: utf-8 -*-
"""第三轮（个人定制化）回归：作品详情 / 批量评分 / 配置导入导出。"""
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402
import app as app_mod  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda: ["A.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    out = tmp_path / "out"
    out.mkdir()
    db.set_settings({"outDir": str(out), "steps": 8, "up": 1, "pxScale": 1.0,
                     "unet": "u.safetensors", "clip": "c.safetensors", "vae": "v.safetensors"})
    return db, out


def _seed_image(db, out, prompt="raw girl", final="trigger, raw girl", loras=None):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    snap = {"finalPrompt": final, "negative": "bad", "loras": loras or [],
            "steps": 8, "cfg": 1.0, "sampler": "euler", "scheduler": "simple",
            "unet": "u.safetensors", "bw": 512, "bh": 512, "fw": 512, "fh": 512, "ratio": "1:1"}
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,snapshot,created_at,attempt_id)"
               " VALUES(?,0,'t',?,'bad','1:1','completed',?,0,'att-1')",
               (bid, prompt, json.dumps(snap, ensure_ascii=False)))
    p = out / f"{tid}.png"
    Image.new("RGB", (64, 64), (30, 40, 50)).save(p)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,snapshot,meta_ok,created_at,rating,fav)"
               " VALUES(?,?,?,?,64,64,12345,?,1.5,?,'bad',?,1,0,0,0)",
               (tid, bid, str(p), str(p), json.dumps(loras or []), prompt,
                json.dumps(snap, ensure_ascii=False)))
    return bid, tid, iid


def test_image_detail_payload(env):
    db, out = env
    bid, tid, iid = _seed_image(db, out, loras=[{"name": "A.safetensors", "weight": 0.66, "clipWeight": 0.2}])
    d = app_mod.image_detail(iid)
    assert d["prompts"]["final"].startswith("trigger")
    assert d["prompts"]["raw"] == "raw girl"
    assert d["prompts"]["trigger"] == "trigger"
    assert d["image"]["seed"] == 12345
    assert d["loras"][0]["weight"] == 0.66
    assert d["params"]["sampler"] == "euler"
    assert d["workflow"] == {} or isinstance(d["workflow"], dict)


def test_bulk_rate_and_sort(env):
    db, out = env
    _, _, a = _seed_image(db, out)
    _, _, b = _seed_image(db, out)
    app_mod.images_rate({"ids": [a, b], "rating": 5})
    r = app_mod.images(0, scope="all", sort="rating")
    assert [x["rating"] for x in r["items"][:2]] == [5, 5]
    app_mod.images_rate({"ids": [a], "rating": 2})
    r2 = app_mod.images(0, scope="all", sort="rating")
    assert r2["items"][0]["rating"] == 5 and r2["items"][1]["rating"] == 2
    app_mod.images_rate({"ids": [b], "fav": True})
    r3 = app_mod.images(0, scope="fav")
    assert [x["id"] for x in r3["items"]] == [b]


def test_config_export_import_roundtrip(env):
    db, out = env
    db.set_settings({"cfg": 1.4, "steps": 6})
    data = app_mod.config_export()
    assert data["settings"]["steps"] == 6
    data["settings"]["steps"] = 11
    app_mod.config_import({"settings": data["settings"]})
    assert db.get_settings()["steps"] == 11
