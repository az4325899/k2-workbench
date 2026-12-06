# -*- coding: utf-8 -*-
"""LoRA 组预设：保存、列表、应用、删除，以及从作品快照提取。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    bid = db.x("INSERT INTO batches(name, created_at) VALUES(?,?)", ("测试批次", 1))
    return TestClient(app_mod.app), db, bid


def _snap(loras):
    return json.dumps({"loras": loras}, ensure_ascii=False)


def test_preset_roundtrip(env):
    client, db, bid = env
    items = [{"name": "a.safetensors", "weight": 0.7, "clipWeight": 0},
             {"name": "b.safetensors", "weight": 0.35, "clipWeight": -0.2}]
    r = client.post("/api/lora/presets", json={"name": "夜景双挂", "items": items}).json()
    assert r["ok"] and r["preset"]["name"] == "夜景双挂"
    pid = r["preset"]["id"]

    listed = client.get("/api/lora/presets").json()["items"]
    assert [x["id"] for x in listed] == [pid]
    assert len(listed[0]["items"]) == 2

    applied = client.post("/api/lora/presets/apply",
                          json={"id": pid, "scope": "batch", "batch": bid}).json()
    assert applied["ok"] and applied["applied"] == 2
    ov = json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])
    assert ov["loraMode"] == "fixed"
    assert [x["name"] for x in ov["loraFixed"]] == ["a.safetensors", "b.safetensors"]
    assert ov["loraFixed"][0]["on"] is True

    gone = client.post("/api/lora/presets/remove", json={"id": pid}).json()
    assert gone["ok"] and client.get("/api/lora/presets").json()["items"] == []


def test_preset_from_image_snapshot(env):
    client, db, bid = env
    db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,prompt,snapshot,created_at)"
         " VALUES(?,?,?,?,?,?,?,?,?,?)",
         (1, bid, "x.png", 64, 96, 1, json.dumps([{"name": "c.safetensors", "weight": 0.5}]),
          "p", _snap([{"name": "c.safetensors", "weight": 0.5, "clipWeight": 0.1}]), 1))
    image_id = db.q("SELECT id FROM images ORDER BY id DESC LIMIT 1", one=True)["id"]
    r = client.post("/api/lora/presets", json={"imageId": image_id, "name": "作品组"}).json()
    assert r["ok"]
    assert [(x["name"], x["weight"]) for x in r["preset"]["items"]] == [("c.safetensors", 0.5)]


def test_preset_rejects_empty(env):
    client, _, _ = env
    r = client.post("/api/lora/presets", json={"name": "空组", "items": []})
    assert r.status_code == 400
