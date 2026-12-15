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
    assert r["ok"] and r["preset"]["imageId"] == image_id
    assert [(x["name"], x["weight"]) for x in r["preset"]["items"]] == [("c.safetensors", 0.5)]


def test_rename_preserves_preset_identity_weights_and_legacy_cover(env):
    client, db, _ = env
    items = [{"name": "a.safetensors", "weight": 0.65, "clipWeight": -0.15}]
    db.set_settings({"loraPresets": [{"id": 5, "name": "作品1136 LoRA组合", "items": items}]})
    assert client.post("/api/lora/presets/rename", json={"id": 5, "name": " "}).status_code == 422
    assert client.post("/api/lora/presets/rename", json={"id": 9, "name": "无效"}).status_code == 404
    r = client.post("/api/lora/presets/rename", json={"id": 5, "name": " 夜景 "}).json()
    assert r["preset"] == {"id": 5, "name": "夜景", "items": items, "imageId": 1136}
    assert client.get("/api/lora/presets").json()["items"] == [r["preset"]]


def test_update_preset_changes_only_members(env):
    client, db, bid = env
    original = {"id": 5, "name": "带封面的组", "imageId": 1136, "created_at": 10,
                "items": [{"name": "a.safetensors", "weight": 0.65, "clipWeight": 0}]}
    other = {**original, "id": 6}
    db.set_settings({"loraPresets": [original, other]})
    before = db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
    items = [{"name": "b.safetensors", "weight": 0.435, "clipWeight": -0.2},
             {"name": "c.safetensors", "weight": 0, "clipWeight": 0}]
    route = "/api/lora/presets/update"
    for invalid in ([], [items[0], items[0]], [{**items[0], "weight": 4}]):
        assert client.post(route, json={"id": 5, "items": invalid}).status_code == 422
    assert client.post(route, json={"id": 7, "items": items}).status_code == 404
    assert client.post(route, json={"id": 5, "items": items}).json()["preset"] == {**original, "items": items}
    assert client.get("/api/lora/presets").json()["items"] == [{**original, "items": items}, other]
    assert db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True) == before


def test_import_expands_each_prompt_per_lora_preset(env, monkeypatch):
    client, db, bid = env
    presets = [{"id": i, "name": f"组{i}",
                "items": [{"name": f"{i}.safetensors", "weight": 0.635, "clipWeight": -0.12}]}
               for i in range(1, 4)]
    db.set_settings({"loraPresets": presets, "loraMode": "none"})
    monkeypatch.setattr(core, "lora_lib", lambda: [f"{i}.safetensors" for i in range(1, 4)])
    monkeypatch.setattr(core, "notes", lambda: {})
    text = "\n===\n".join(f"{i:03d} · 例图 {i}\nPOSITIVE PROMPT\ncoastal village {i}" for i in range(1, 21))
    body = {"batch": bid, "text": text, "secondPass": False, "loraPresetIds": [1, 2, 3, 3],
            "ratioMode": "random", "outputEdge": 1024}
    preview = client.post("/api/import", json={**body, "dryRun": True}).json()
    assert (preview["total"], preview["wouldAdd"]) == (20, 60)
    assert not db.q("SELECT id FROM tasks WHERE batch_id=?", (bid,))
    assert client.post("/api/import", json=body).json()["added"] == 60
    db.set_settings({"loraPresets": []})
    assert core.freeze_batch(bid) == {"frozen": 0, "skipped": 60}
    tasks = db.q("SELECT * FROM tasks WHERE batch_id=? ORDER BY idx", (bid,))
    for i in range(0, 60, 3):
        trio = tasks[i:i + 3]
        assert len({(task["prompt"], task["seed"], task["ratio"]) for task in trio}) == 1
        for task, preset in zip(trio, presets):
            snap = json.loads(task["snapshot"])
            assert snap["loras"] == preset["items"]
            assert snap["importLoraPresetName"] == preset["name"]
            loader = next(n for n in snap["workflow"].values() if n["class_type"] == "LoraLoader")
            assert loader["inputs"]["strength_model"] == 0.635
            assert loader["inputs"]["strength_clip"] == -0.12
    db.set_settings({"loraPresets": presets})
    assert client.post("/api/import", json=body).json()["added"] == 0
    assert client.post("/api/import", json={**body, "onDuplicate": "keep", "dryRun": True}).json()["wouldAdd"] == 60
    assert client.post("/api/import", json={**body, "loraPresetIds": [4]}).status_code == 422
    with pytest.raises(ValueError, match="1.safetensors"):
        core.freeze_plan(tasks[0], core.effective_settings(bid, tasks[0]), [], {})


def test_import_returns_ids_and_can_start(env, monkeypatch):
    """P1：解析预览的字段齐全；「加入并开始」只派发本次新任务。"""
    client, db, bid = env
    called = {}

    def fake_run(batch, ids, kind="batch"):
        called.update(batch=batch, ids=list(ids), kind=kind)
        return {"ok": True, "frozen": len(ids)}

    monkeypatch.setattr(app_mod.SCH, "run_batch", fake_run)
    text = "001 · 海边\nPOSITIVE PROMPT\ncoastal village at dusk\n===\n002 · 室内\nPOSITIVE PROMPT\nquiet room"
    preview = client.post("/api/import", json={"batch": bid, "text": text, "dryRun": True}).json()
    assert preview["total"] == 2 and preview["wouldAdd"] == 2
    assert preview["preview"][0]["name"] == "海边"
    assert preview["segments"] == 2 and preview["duplicate"] == 0
    assert not db.q("SELECT id FROM tasks WHERE batch_id=?", (bid,))

    r = client.post("/api/import", json={"batch": bid, "text": text, "start": True}).json()
    assert r["imported"] and r["added"] == 2 and len(r["tasks"]) == 2
    assert called["batch"] == bid and called["ids"] == r["tasks"]
    assert len(db.q("SELECT id FROM tasks WHERE batch_id=?", (bid,))) == 2


def test_import_compares_weighted_members_not_names(env, monkeypatch):
    client, db, bid = env
    a = {"name": "a.safetensors", "weight": .5, "clipWeight": 0}
    b = {"name": "b.safetensors", "weight": .7, "clipWeight": -.2}
    monkeypatch.setattr(core, "lora_lib", lambda: [a["name"], b["name"]])
    groups = [{"id": i, "name": str(i), "items": items} for i, items in enumerate(
        ([a, b], [a, b], [b, a], [a, {**b, 'clipWeight': 0}]), 1)]
    db.set_settings({"loraPresets": groups})
    data = {"batch": bid, "text": "Mountains at dusk", "loraPresetIds": [1, 2, 3, 4]}
    preview = client.post('/api/import', json={**data, 'dryRun': True}).json()
    assert (preview['wouldAdd'], preview['duplicate']) == (3, 1)
    assert client.post('/api/import', json=data).json()['added'] == 3
    assert client.post('/api/import', json=data).json()['added'] == 0
    groups[0]['items'] = [{**a, 'weight': .55}, b]
    db.set_settings({"loraPresets": groups})
    assert client.post('/api/import', json=data).json()['added'] == 1
    assert client.post('/api/import', json={**data, 'onDuplicate': 'keep'}).json()['added'] == 4


def test_reuse_respects_empty_actual_loras_and_direct_size(env):
    client, db, bid = env
    snapshot = json.dumps({'loras': [], 'loraFixed': [{'name': 'stale'}], 'upMode': 'direct'})
    image = db.x('INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,prompt,snapshot,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                 (1, bid, 'test.png', 64, 96, 1, '[]', 'p', snapshot, 1))
    patch = client.post('/api/image/reuse', json={'batch': bid, 'id': image}).json()['applied']
    assert patch['loraFixed'] == [] and patch['loraMode'] == 'none' and patch['upMode'] == 'direct'


def test_import_steps_override_only_this_import(env):
    client, db, bid = env
    base = {"batch": bid, "text": "Snowy mountains"}
    tasks = client.post("/api/import", json={**base, "steps": 20}).json()["tasks"]
    row = db.q("SELECT overrides FROM tasks WHERE id=?", (tasks[0],), one=True)
    assert json.loads(row["overrides"])["steps"] == 20
    assert core.effective_settings(bid, row)["steps"] == 20
    plain = client.post("/api/import", json={**base, "text": "Another scene"}).json()["tasks"]
    assert json.loads(db.q("SELECT overrides FROM tasks WHERE id=?", (plain[0],), one=True)["overrides"] or "{}").get("steps") is None
    assert client.post("/api/import", json={**base, "steps": 0}).status_code == 422
    assert client.post("/api/import", json={**base, "steps": 81}).status_code == 422


def test_preset_rejects_empty(env):
    client, _, _ = env
    r = client.post("/api/lora/presets", json={"name": "空组", "items": []})
    assert r.status_code == 400
