"""单变量作品实验与尺寸收藏。使用独立数据库，不连接 ComfyUI。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import core


@pytest.fixture()
def sample(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "studio.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(app, "lora_lib", lambda: ["ink"])
    monkeypatch.setattr(app, "notes", lambda: {"ink": {"trigger": "new trigger"}})
    batch = db.x("INSERT INTO batches(name,created_at) VALUES('sample',1)")
    settings = dict(core.DEFAULTS, cfg=1, upMode="direct", outW=1536, outH=1024, loraMode="fixed",
                    loraFixed=[{"name": "ink", "weight": 0.7, "clipWeight": 0.3}], injectTrigger=True)
    snap, _ = core.freeze_plan({"name": "test", "prompt": "{blue|gold} sea", "neg": "red", "seed": 0},
                               settings, ["ink"], {"ink": {"trigger": "original trigger"}})
    iid = db.x("INSERT INTO images(batch_id, snapshot) VALUES(?, ?)", (batch, json.dumps(snap)))
    req = {"batch": batch, "imageId": iid, "axisY": {"key": "fixed", "values": ["固定"]}}
    return TestClient(app.app), db, req, snap


@pytest.mark.parametrize("axis,values", [
    ("loraToggle", ["开启", "关闭"]), ("loraWeight", [0.7, 0]), ("seed", [0, 12]),
])
def test_matrix_single_uses_frozen_image(sample, axis, values):
    client, db, req, original = sample
    req["axisX"] = {"key": axis, "values": values, "lora": "ink"}
    preview = client.post("/api/matrix/run", json={**req, "dryRun": True}).json()
    assert (preview["rows"], preview["cols"], preview["seed"]) == (1, 2, 0)
    assert not db.q("SELECT id FROM tasks")
    result = client.post("/api/matrix/run", json={**req, "seed": 0, "expectedPlan": preview["planHash"]})
    assert result.status_code == 200, result.text
    first, second = [json.loads(row["snapshot"]) for row in db.q("SELECT snapshot FROM tasks ORDER BY id")]
    for snap in (first, second):
        for key in ("finalPrompt", "finalNegative", "injectedTriggers", "fw", "fh", "steps", "sampler", "scheduler"):
            assert snap[key] == original[key]
        assert snap["workflow"]["4"]["inputs"]["text"] == original["finalPrompt"]
        assert snap["derived_from_image"] == req["imageId"]
    assert first["workflow"]["9"]["inputs"]["filename_prefix"] != second["workflow"]["9"]["inputs"]["filename_prefix"]
    assert first["loras"] == original["loras"]
    assert second["seed"] == (12 if axis == "seed" else 0)
    if axis == "loraToggle":
        assert second["loras"] == []
        assert not any(node["class_type"].startswith("LoraLoader") for node in second["workflow"].values())
    elif axis == "loraWeight":
        loader = next(n for n in second["workflow"].values() if n["class_type"] == "LoraLoader")
        assert loader["inputs"]["strength_model"] == 0
        assert loader["inputs"]["strength_clip"] == 0.3
    else:
        assert second["loras"] == original["loras"]


def test_matrix_single_rejects_invalid_axes_and_seed_override(sample):
    client, db, req, _ = sample
    req["axisX"] = {"key": "cfg", "values": [1, 2]}
    for invalid in ({"seed": 1}, {"axisY": {"key": "fixed", "values": ["固定", "固定"]}},
                    {"axisX": {"key": "loraToggle", "lora": "other", "values": ["开启", "关闭"]}},
                    {"axisX": {"key": "upDen", "values": [0.3, 0.6]}}):
        assert client.post("/api/matrix/run", json={**req, **invalid}).status_code == 400
    assert not db.q("SELECT id FROM tasks")


def test_size_preset_applies_atomically(sample):
    client, db, req, _ = sample
    target = {"scope": "batch", "batch": req["batch"]}
    direct = {"outW": 1536, "outH": 1024, "ratio": "3:2", "upMode": "direct"}
    latent = {**direct, "outH": 1152, "ratio": "4:3", "upMode": "latent", "up": 2,
              "upPasses": 3, "upPassFactor": 1.5}
    assert client.post("/api/param", json={**target, "patch": direct}).json()["effective"] == direct
    for invalid in ({"upMode": "bogus"}, {"up": True}, {"upPassFactor": 0.5}, {"upPasses": 6}):
        assert client.post("/api/param", json={**target, "patch": {**latent, **invalid}}).status_code == 400
    current = db.q("SELECT overrides FROM batches WHERE id=?", (req["batch"],), one=True)
    assert json.loads(current["overrides"]) == direct
    assert client.post("/api/param", json={**target, "patch": latent}).json()["effective"] == latent


def test_stage_settings_inherit_until_saved_and_survive_reload(sample):
    client, db, req, _ = sample
    patch = {"upCfg": 1.7, "upSampler": "dpmpp_2m", "upScheduler": "karras"}
    assert not patch.keys() & db.get_settings().keys()
    for key, value in patch.items():
        response = client.post("/api/param", json={"scope": "global", "key": key, "value": value})
        assert response.status_code == 200, response.text
    reloaded = core.DBH(db.path).get_settings()
    assert {k: reloaded[k] for k in patch} == patch
    exported = client.get("/api/config/export").json()
    db.set_settings({"upCfg": 0})
    assert core.effective_settings(req["batch"])["upCfg"] == 0
    assert client.post("/api/config/import", json=exported).status_code == 200
    assert db.get_settings()["upCfg"] == 1.7
    assert client.post("/api/param", json={"key": "upCfg", "value": None}).status_code == 400
    assert client.post("/api/settings", json={"upCfg": 1.5}).json()["settings"]["upCfg"] == 1.5
    assert client.post("/api/param", json={"scope": "batch", "batch": req["batch"],
                                           "key": "upCfg", "value": 1.9}).status_code == 200
    assert core.effective_settings(req["batch"])["upCfg"] == 1.9
    assert db.get_settings()["upCfg"] == 1.5
