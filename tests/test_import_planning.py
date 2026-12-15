"""Regression coverage for random seeds and the actual frozen import graph."""
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import app
import core
import prompt_syntax


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "studio.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda: ["a.safetensors", "b.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(prompt_syntax, "DEFAULT_DIR", str(tmp_path))
    db.set_settings({"upMode": "direct", "loraMode": "none", "outW": 1536, "outH": 1024})
    return TestClient(app.app), db, db.q("SELECT id FROM batches", one=True)["id"]


def snapshots(db):
    return [json.loads(row["snapshot"]) for row in db.q("SELECT snapshot FROM tasks ORDER BY id")]


@pytest.mark.parametrize("route,n", [("/api/compose", 32), ("/api/import", 8)])
def test_random_seeds_same_clock(env, route, n):
    client, db, batch = env
    data = {"prompt": "a bird", "count": n} if route == "/api/compose" else {"text": "a bird", "multiplicity": n}
    with patch("core.time.time", return_value=1234567.0):
        result = client.post(route, json={**data, "batch": batch, "start": False})
    assert result.status_code == 200, result.text
    assert len({s["workflow"]["7"]["inputs"]["seed"] for s in snapshots(db)}) == n
    if route == "/api/compose":
        client.post(route, json={**data, "count": 2, "batch": batch, "seed": 0, "start": False})
        assert [s["seed"] for s in snapshots(db)[-2:]] == [0, 0]


def test_ai_preview_missing_vs_zero(env):
    client, db, batch = env
    items = [{"prompt": "a bird", "ratio": ""} for _ in range(5)] + [{"prompt": "a bird", "seed": 0}]
    with patch("core.time.time", return_value=1234567.0):
        preview = client.post("/api/inspiration/queue/preview", json={"batch_id": batch, "items": items}).json()
    seeds = [item["seed"] for item in preview["items"]]
    assert len(set(seeds)) == 6 and seeds[-1] == 0
    assert client.post("/api/inspiration/queue/enqueue", json={"token": preview["token"]}).json()["added"] == 6
    assert [s["workflow"]["7"]["inputs"]["seed"] for s in snapshots(db)] == seeds


def test_short_markdown_and_wildcards(env, tmp_path):
    client, db, batch = env
    (tmp_path / "palette.txt").write_text("cobalt\nvermillion\n", encoding="utf-8")
    text = ("# 合集\n## 001｜海岸\nMorning light on the coast\n## 002｜山林\nA misty mountain forest\n"
            "## 003｜上色\n正向提示词：__palette__ (coat:1.2), __palette__\n反向提示词：__missing__")
    assert [x["name"] for x in core.parse_prompts(text)] == ["海岸", "山林", "上色"]
    data = {"batch": batch, "text": text, "cfg": 1.7}
    preview = client.post("/api/import", json={**data, "dryRun": True}).json()
    assert preview["wouldAdd"] == 3 and snapshots(db) == []
    assert client.post("/api/import", json={**data, "previewSeed": preview["previewSeed"],
                                           "previewHash": preview["previewHash"]}).json()["added"] == 3
    a, b, c = snapshots(db)
    assert a["finalPrompt"] == "Morning light on the coast"
    assert b["finalPrompt"] == "A misty mountain forest"
    assert c["rawPrompt"] == "__palette__ (coat:1.2), __palette__"
    assert c["finalPrompt"] == preview["preview"][2]["finalPrompt"]
    assert c["finalPrompt"].split()[0] in {"cobalt", "vermillion"}
    assert c["finalNegative"] == "__missing__" and c["syntaxWarnings"]


def test_unindexed_markdown_short_prompt_and_decimal_style():
    assert core.parse_prompts("## 海岸\n2.5D __palette__ sky.\n## 山涧\n[POSITIVE PROMPT]\nA lake.") == [
        {"name": "海岸", "prompt": "2.5D __palette__ sky.", "neg": "", "ratio": ""},
        {"name": "山涧", "prompt": "A lake.", "neg": "", "ratio": ""},
    ]


def test_preview_uses_actual_negative_connections(env):
    client, db, batch = env
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"upCfg": 1.7}), batch))
    data = {"batch": batch, "text": "a bird", "secondPass": True, "cfg": 1.0, "negAll": "red"}
    preview = client.post("/api/import", json={**data, "dryRun": True}).json()["preview"][0]
    assert preview["passes"] == 2
    assert preview["negativeModes"] == ["zero", "text"] and preview["finalNegative"] == "red"


@pytest.mark.parametrize("edge,w,h", [(None, 864, 1536), (2560, 1440, 2560)])
def test_import_honors_source_ratio_and_direct_mode(env, edge, w, h):
    client, db, batch = env
    data = {"batch": batch, "text": "## 001｜海岸\n正向提示词：coast\n比例：9:16",
            "ratioMode": "source", "secondPass": None, "outputEdge": edge}
    preview = client.post("/api/import", json={**data, "dryRun": True}).json()["preview"][0]
    assert (preview["fw"], preview["fh"], preview["passes"]) == (w, h, 1)
    assert client.post("/api/import", json=data).json()["added"] == 1
    snap, = snapshots(db)
    assert snap["ratio"] == "9:16" and (snap["fw"], snap["fh"]) == (w, h)
    assert sum(n["class_type"] == "KSampler" for n in snap["workflow"].values()) == 1
    assert client.post("/api/import", json=data).json()["added"] == 0


@pytest.mark.parametrize("start", [False, True])
def test_freeze_at_import_and_reject_stale_preview(env, monkeypatch, start):
    client, db, batch = env
    data = {"batch": batch, "text": "a bird", "start": start, "negAll": "rain"}
    preview = client.post("/api/import", json={**data, "dryRun": True}).json()
    db.set_settings({"steps": 16, "pre": "ink"})
    response = client.post("/api/import", json={**data, "previewSeed": preview["previewSeed"],
                                               "previewHash": preview["previewHash"]})
    assert response.status_code == 409 and not snapshots(db)
    called = []

    def start_jobs(batch_id, ids):
        called.append((batch_id, ids))
        assert snapshots(db)[0]["steps"] == 16
        return {"ok": True}

    monkeypatch.setattr(app.SCH, "run_batch", start_jobs)
    result = client.post("/api/import", json=data).json()
    assert called == ([(batch, result["tasks"])] if start else [])
    db.set_settings({"steps": 8, "pre": "watercolor", "sampler": "er_sde", "loraMode": "fixed",
                     "loraFixed": [{"name": "a.safetensors", "weight": 0.7}]})
    assert core.freeze_batch(batch) == {"frozen": 0, "skipped": 1}
    snap, = snapshots(db)
    assert snap["finalPrompt"] == "ink, a bird" and snap["finalNegative"] == "rain"
    assert snap["steps"] == 16 and snap["sampler"] == "euler" and not snap["loras"]
    assert not core.effective_settings(batch)["universalNeg"]


def test_lora_pairs_match_across_preview_and_import(env):
    client, db, batch = env
    groups = [{"id": i, "name": name, "items": [{"name": name, "weight": 0.4, "clipWeight": -0.15}]}
              for i, name in enumerate(core.lora_lib(), 1)]
    db.set_settings({"loraPresets": groups})
    data = {"batch": batch, "text": "a {black|white} bird", "multiplicity": 8,
            "loraPresetIds": [1, 2], "ratioMode": "random"}
    pv = client.post("/api/import", json={**data, "dryRun": True}).json()
    assert client.post("/api/import", json={**data, "previewSeed": pv["previewSeed"],
                                           "previewHash": pv["previewHash"]}).json()["added"] == 16
    snaps = snapshots(db)
    assert len({snap["seed"] for snap in snaps}) == 8
    for s, p in zip(snaps, pv["preview"], strict=True):
        assert (s["seed"], s["ratio"], s["finalPrompt"]) == (p["seed"], p["ratio"], p["finalPrompt"])
    for a, b in zip(snaps[::2], snaps[1::2]):
        assert (a["seed"], a["ratio"]) == (b["seed"], b["ratio"])
        assert a["loras"] != b["loras"]
    groups[1]["items"][0]["name"] = "missing.safetensors"
    db.set_settings({"loraPresets": groups})
    error = client.post("/api/import", json={**data, "text": "a tree"})
    assert error.status_code == 422 and "missing.safetensors" in error.text
    assert len(snapshots(db)) == 16


def test_new_preset_edit_invalidates_preview_not_existing_tasks(env):
    client, db, batch = env
    a = {"name": "a.safetensors", "weight": 0.635, "clipWeight": -0.225}
    b = {"name": "b.safetensors", "weight": 0.4, "clipWeight": 0}
    created = client.post("/api/lora/presets", json={"name": "新组", "items": [a, b]}).json()["preset"]
    data = {"batch": batch, "text": "sea", "loraPresetIds": [created["id"]]}
    assert client.post("/api/import", json=data).json()["frozen"] == 1
    second = {**data, "text": "land"}
    pv = client.post("/api/import", json={**second, "dryRun": True}).json()
    assert pv["preview"][0]["loras"] == [a, b]
    assert client.post("/api/lora/presets/update", json={"id": created["id"], "items": [b, a]}).json()["ok"]
    stale = client.post("/api/import", json={**second, "previewSeed": pv["previewSeed"],
                                            "previewHash": pv["previewHash"]})
    assert stale.status_code == 409
    assert client.post("/api/import", json=second).json()["added"] == 1
    old, new = snapshots(db)
    assert old["loras"] == [a, b] and new["loras"] == [b, a]
    assert old["workflow"]["30"]["inputs"]["strength_clip"] == -0.225
