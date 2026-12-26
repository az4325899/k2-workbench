"""2.11：只对隔离的临时模型、批次和作品记录做回归。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
import creative_queue
import library
import recipe_stats


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "studio.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(creative_queue, "_lib_notes", lambda: ([], {}))
    app = FastAPI()
    app.include_router(creative_queue.router)
    app.include_router(recipe_stats.router)
    bid = db.q("SELECT id FROM batches ORDER BY id LIMIT 1", one=True)["id"]
    return db, TestClient(app), bid


def test_install_preserves_existing_version_and_reuses_identical_file(tmp_path):
    old = tmp_path / "demo.safetensors"
    old.write_bytes(b"old")
    conflict = tmp_path / "demo_v17.safetensors"
    conflict.write_bytes(b"own")
    part = tmp_path / "demo.part"
    part.write_bytes(b"new")
    entry = dict(dest_dir=str(tmp_path), filename=old.name, version_id=17)
    new = Path(library.DL._install(str(part), entry))
    assert new.name == "demo_v17_2.safetensors"
    assert old.read_bytes() == b"old" and conflict.read_bytes() == b"own"
    assert new.read_bytes() == b"new"
    part.write_bytes(b"new")
    assert Path(library.DL._install(str(part), entry)) == new
    assert not part.exists() and len(list(tmp_path.iterdir())) == 3


QUEUE = "/api/inspiration/queue/"
STATS = "/api/lora/recipe-stats"


def _preview(client, bid):
    result = client.post(QUEUE + "preview", json={"batch_id": bid, "items": [
        {"prompt": "misty lake", "seed": 121}, {"prompt": "swallow", "seed": 122},
    ]})
    assert result.status_code == 200 and result.json()["count"] == 2
    return result.json()


def test_queue_binds_batch_and_effective_privacy(env):
    db, client, bid = env
    other = db.x("INSERT INTO batches(name) VALUES('other')")
    token = _preview(client, bid)["token"]
    assert client.post(QUEUE + "enqueue", json={"token": token, "batch_id": other}).status_code == 409
    db.set_settings({"stripMetadata": True})
    assert client.post(QUEUE + "enqueue", json={"token": token}).status_code == 409
    assert not db.q("SELECT * FROM tasks")
    preview = _preview(client, bid)
    assert preview["stripMetadata"] is True
    db.x("UPDATE batches SET overrides=? WHERE id=?", ('{"stripMetadata":false}', bid))
    assert client.post(QUEUE + "enqueue", json={"token": preview["token"]}).status_code == 409
    # 全局开启，批次明确关闭，允许提交原来的关闭状态。
    assert client.post(QUEUE + "enqueue", json={"token": token}).json()["added"] == 2
    assert all(not json.loads(r["snapshot"])["stripMetadata"] for r in db.q("SELECT snapshot FROM tasks"))


def test_queue_duplicate_confirm_returns_same_ids_once(env, monkeypatch):
    db, client, bid = env
    jobs = []
    token = _preview(client, bid)["token"]
    monkeypatch.setattr(core.SCH, "run_batch", lambda batch, ids: jobs.append((batch, ids)) or {"ok": True})

    def submit(_):
        return client.post(QUEUE + "enqueue", json={"token": token, "run": True}).json()

    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(submit, range(3)))
    ids = [row["id"] for row in db.q("SELECT id FROM tasks ORDER BY idx")]
    assert len(ids) == 2 and jobs == [(bid, ids)]
    assert all(r["task_ids"] == ids for r in responses)
    assert sorted(r["added"] for r in responses) == [0, 0, 2]
    assert sum(r["started"] for r in responses) == 1


def test_queue_rejected_insert_rolls_back_token_and_rows(env):
    db, client, bid = env
    token = _preview(client, bid)["token"]
    db.x("CREATE TRIGGER stop_second BEFORE INSERT ON tasks WHEN NEW.seed=122 "
         "BEGIN SELECT RAISE(ABORT, 'reject'); END")
    with pytest.raises(sqlite3.IntegrityError):
        client.post(QUEUE + "enqueue", json={"token": token})
    assert not db.q("SELECT * FROM tasks")
    db.x("DROP TRIGGER stop_second")
    assert client.post(QUEUE + "enqueue", json={"token": token}).json()["added"] == 2
    expired = _preview(client, bid)["token"]
    db.x("UPDATE draw_previews SET created_at=1 WHERE token=?", (expired,))
    assert client.post(QUEUE + "enqueue", json={"token": expired}).status_code == 404


def test_recipe_matching_intervals_rating_denominators_and_scene(env):
    db, client, bid = env
    a = {"name": "mix/A", "weight": 0.4, "clipWeight": 0.1}
    b = {"name": "B", "weight": 0.5}
    db.set_settings({"loraPresets": [{"id": 8, "name": "lake", "items": [a, b]},
                                    {"id": 9, "name": "empty", "items": [{"name": "C"}]}]})
    task = db.x("INSERT INTO tasks(batch_id,name) VALUES(?,?)", (bid, "湖面"))
    entries = [
        (bid, [a, b], 5, 0, "Mist"),
        (bid, [a, b], 0, 1, "mist"),
        (bid, [dict(a, clipWeight=0), b], 3, 0, "forest"),
        (bid, [b, a], 1, 0, "ocean"),
        (bid, [dict(a, weight=-0.01)], 4, 1, "ocean"),
        (bid + 1, [b], 0, 0, "sky"),
        (bid, [], 3, 0, "no lora"),
    ]
    db.many("INSERT INTO images(batch_id,loras,rating,fav,prompt,task_id) VALUES(?,?,?,?,?,?)",
            [(i, json.dumps(ls), rating, fav, prompt, task) for i, ls, rating, fav, prompt in entries])
    db.x("INSERT INTO images(batch_id,loras) VALUES(?,?)", (bid, "{bad"))
    data = client.get(STATS).json()
    assert data["summary"]["total"] == 6 and data["noLora"] == data["invalid"] == 1
    first, empty = data["groups"]
    exact = first["exact"]
    assert exact["total"] == 2 and exact["rated"] == exact["unrated"] == 1
    assert exact["fiveRate"] == 100 and exact["favoriteRate"] == 50 and exact["average"] == 5
    assert first["members"]["total"] == 4 and first["members"]["fiveRate"] == 33.33
    assert empty["exact"]["fiveRate"] is None and empty["members"]["favoriteRate"] is None
    assert len(data["combinations"]) == 1 and data["combinations"][0]["total"] == 4
    model = next(m for m in data["models"] if m["name"] == "mix/A")
    assert [(b["from"], b["total"]) for b in model["bands"]] == [(-0.1, 1), (0.4, 4)]
    assert client.get(STATS, params={"batch": bid}).json()["summary"]["total"] == 5
    assert client.get(STATS, params={"scene": "MIST"}).json()["summary"]["total"] == 2
    assert client.get(STATS, params={"scene": "湖面"}).json()["summary"]["total"] == 6
    assert client.get(STATS, params={"scene": "%"}).json()["summary"]["total"] == 0
