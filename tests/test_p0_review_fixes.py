# -*- coding: utf-8 -*-
"""P0 独立审查修复的回归：固定 Seed 0、插队优先级、作用域写入、任务批次来源。

这些用例走真实 API/冻结函数；不连接 ComfyUI，不占 GPU。
"""
import json
import sys
from pathlib import Path

import pytest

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
    monkeypatch.setattr(core, "comfy_alive", lambda: True)
    monkeypatch.setattr(core, "model_status", lambda *_: {"status": "available"})
    db.set_settings({"outDir": str(tmp_path / "out"), "steps": 8, "up": 1, "pxScale": 1.0,
                     "upMode": "direct", "unet": "u.safetensors", "clip": "c.safetensors",
                     "vae": "v.safetensors", "loraMode": "none", "maxRetry": 1})
    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    return db


def _batch(db, n=0):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    ids = []
    for i in range(n):
        ids.append(db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
                        " VALUES(?,?,?,?,?,?, 'pending', 0)", (bid, i, f"t{i}", f"girl {i}", "bad", "1:1")))
    return bid, ids


def test_fixed_seed_zero_is_literal(env):
    bid, _ = _batch(env)
    out = app_mod.compose(app_mod.ComposeReq(batch=bid, prompt="seed zero", seed=0, start=False))
    task = env.q("SELECT seed, snapshot FROM tasks WHERE id=?", (out["tasks"][0],), one=True)
    snap = json.loads(task["snapshot"])
    assert task["seed"] == 0
    assert snap["seed"] == 0
    assert snap["workflow"]["7"]["inputs"]["seed"] == 0


def test_front_task_outranks_manual_priority(env):
    bid, (old,) = _batch(env, 1)
    app_mod.SCH.set_priority([old], True)
    front = app_mod.compose(app_mod.ComposeReq(batch=bid, prompt="front", front=True, start=False))
    nxt = app_mod.SCH._next_task(bid, 2)
    assert nxt["id"] == front["tasks"][0]


def test_global_size_does_not_touch_batch(env):
    bid, _ = _batch(env)
    env.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 12}), bid))
    out = app_mod.set_param({"scope": "global", "batch": bid,
                             "patch": {"outW": 1280, "outH": 1920, "ratio": "2:3"}})
    assert out["layer"] == "global"
    assert env.get_settings()["outW"] == 1280
    assert json.loads(env.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"]) == {"steps": 12}


def test_task_size_writes_task_overrides(env):
    bid, (tid,) = _batch(env, 1)
    out = app_mod.set_param({"scope": "task", "batch": bid, "ids": [tid],
                             "patch": {"outW": 1024, "outH": 1024, "ratio": "1:1"}})
    assert out["layer"] == "task"
    assert out["effective"]["outW"] == 1024
    ov = json.loads(env.q("SELECT overrides FROM tasks WHERE id=?", (tid,), one=True)["overrides"])
    assert ov["outW"] == 1024 and ov["ratio"] == "1:1"


def test_scope_reports_task_own_batch(env):
    a, _ = _batch(env, 1)
    b, (tid,) = _batch(env, 1)
    env.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 16}), b))
    view = app_mod.scope(a, str(tid))
    assert view["tasks"][0]["batchId"] == b
    assert view["tasks"][0]["batchOverrides"]["steps"] == 16


def test_regen_preserves_seed_zero(env):
    bid, (tid,) = _batch(env, 1)
    core.freeze_batch(bid, [tid])
    snap = json.loads(env.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    img_id = env.x(
        "INSERT INTO images(batch_id,task_id,path,thumb,w,h,seed,prompt,neg,snapshot,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,0)",
        (bid, tid, "x.png", "x.png", 512, 512, 0, "seed zero", "", json.dumps(snap)))
    img = env.q("SELECT * FROM images WHERE id=?", (img_id,), one=True)
    new_id = app_mod._add_regen_task(img, bid, 0)
    task = env.q("SELECT seed, snapshot FROM tasks WHERE id=?", (new_id,), one=True)
    assert task["seed"] == 0
    assert json.loads(task["snapshot"])["seed"] == 0


def test_images_compact_returns_summary_and_snapshot_on_demand(env):
    """工作台轮询只拿摘要；完整快照用 image/snapshot 单张补取。"""
    bid, (tid,) = _batch(env, 1)
    snap = {"unet": "u.safetensors", "steps": 8, "cfg": 1.5, "sampler": "euler",
            "scheduler": "simple", "upMode": "direct", "up": 1,
            "loras": [{"name": "A.safetensors", "weight": 0.6, "clipWeight": 0}]}
    iid = env.x("INSERT INTO images(batch_id,task_id,path,thumb,w,h,seed,prompt,neg,snapshot,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,0)",
                (bid, tid, "x.png", "x.png", 512, 512, 3, "secret prompt", "bad", json.dumps(snap)))
    row = app_mod.images(batch=bid, compact=1)["items"][0]
    assert "snapshot" not in row and "prompt" not in row and "neg" not in row
    assert row["summary"]["steps"] == 8 and row["summary"]["loras"] == 1
    assert row["summary"]["upMode"] == "direct"
    full = app_mod.image_snapshot(iid)
    assert json.loads(full["snapshot"])["unet"] == "u.safetensors"


def test_image_detail_exposes_disabled_negative(env):
    bid, (tid,) = _batch(env, 1)
    snap = {"unet": "u", "clip": "c", "vae": "v", "steps": 8, "cfg": 1, "sampler": "euler",
            "scheduler": "simple", "disableNeg": True, "rawPrompt": "a girl",
            "finalPrompt": "a girl", "loras": []}
    iid = env.x("INSERT INTO images(batch_id,task_id,path,w,h,seed,prompt,neg,snapshot,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,0)",
                (bid, tid, "missing.png", 512, 512, 1, "a girl", "", json.dumps(snap)))
    detail = app_mod.image_detail(iid)
    assert detail["disableNeg"] is True


def test_regen_none_seed_is_random(env):
    bid, (tid,) = _batch(env, 1)
    core.freeze_batch(bid, [tid])
    snap = json.loads(env.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    img_id = env.x(
        "INSERT INTO images(batch_id,task_id,path,thumb,w,h,seed,prompt,neg,snapshot,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,0)",
        (bid, tid, "x.png", "x.png", 512, 512, 0, "seed rand", "", json.dumps(snap)))
    img = env.q("SELECT * FROM images WHERE id=?", (img_id,), one=True)
    new_id = app_mod._add_regen_task(img, bid, None)
    assert env.q("SELECT seed FROM tasks WHERE id=?", (new_id,), one=True)["seed"] != 0
