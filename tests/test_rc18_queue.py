# -*- coding: utf-8 -*-
"""RC1.6 创作入队：预览冻结 → 正式任务 的一致性测试（真实生产函数，无外部服务）。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core             # noqa: E402
import app as app_mod   # noqa: E402
import creative_queue   # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    loras = tmp_path / "loras"
    loras.mkdir()
    monkeypatch.setattr(core, "LORA_DIR", str(loras))
    monkeypatch.setattr(core, "_LIB_CACHE", {"t": 0, "v": []})
    return db, loras


@pytest.fixture()
def client(env):
    a = FastAPI()
    a.include_router(creative_queue.router)
    return TestClient(a)


def _batch(db):
    return db.q("SELECT id FROM batches ORDER BY id LIMIT 1", one=True)["id"]


def test_preview_returns_real_workflow_and_params(env, client):
    db, _ = env
    bid = _batch(db)
    r = client.post("/api/inspiration/queue/preview", json={
        "batch_id": bid,
        "items": [{"prompt": "a lone lighthouse in fog, cinematic", "ratio": "2:3",
                   "name": "t1", "seed": 12345},
                  {"prompt": "", "name": "empty"}],
    })
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["count"] == 1 and len(j["errors"]) == 1
    it = j["items"][0]
    assert it["seed"] == 12345
    assert it["bw"] > 0 and it["fw"] >= it["bw"]
    assert it["nodes"] > 5, "必须真的生成了 ComfyUI 工作流节点"
    assert "lighthouse" in it["finalPrompt"]

    # 落库的预览快照必须包含完整工作流
    pv = db.q("SELECT * FROM draw_previews WHERE token=?", (j["token"],), one=True)
    payload = json.loads(pv["snapshot"])
    wf = payload[0]["snapshot"]["workflow"]
    assert len(wf) > 5 and any(n.get("class_type") == "KSampler" for n in wf.values())


def test_enqueue_reuses_frozen_plan_without_refreeze(env, client, monkeypatch):
    """入队不得重新抽 LoRA / 重取 Seed —— freeze_plan 调用次数必须停在预览阶段。"""
    db, _ = env
    bid = _batch(db)
    calls = {"n": 0}
    real = core.freeze_plan

    def counted(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(core, "freeze_plan", counted)
    pv = client.post("/api/inspiration/queue/preview", json={
        "batch_id": bid, "items": [{"prompt": "neon alley", "seed": 999}]}).json()
    assert calls["n"] == 1
    r = client.post("/api/inspiration/queue/enqueue", json={
        "token": pv["token"], "run": False,
        "source": {"origin": "ai", "ai_mode": "split", "tags": ["霓虹", "雨夜"]}})
    assert r.status_code == 200, r.text
    assert calls["n"] == 1, "入队阶段不允许重新冻结"
    tid = r.json()["task_ids"][0]
    t = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert t["status"] == "pending"
    snap = json.loads(t["snapshot"])
    assert snap["seed"] == pv["items"][0]["seed"] == 999
    assert snap["workflow"], "任务快照必须带完整工作流"
    src = json.loads(t["creation_source"])
    assert src["origin"] == "ai" and src["ai_mode"] == "split"


def test_enqueue_bad_token_404(client):
    assert client.post("/api/inspiration/queue/enqueue", json={"token": "nope"}).status_code == 404


def test_preview_blocks_bad_upscale(env, client):
    db, _ = env
    bid = _batch(db)
    j = client.post("/api/inspiration/queue/preview", json={
        "batch_id": bid, "items": [{"prompt": "x"}],
        "overrides": {"up": 2, "upSteps": 1}}).json()
    assert j["ok"] is False
    assert "步数" in j["errors"][0]["error"]


def test_image_detail_exposes_creation_source(env, client):
    """作品详情要把来源带回前端；没有来源的老作品用 manual 兜底。"""
    db, _ = env
    bid = _batch(db)
    pv = client.post("/api/inspiration/queue/preview", json={
        "batch_id": bid, "items": [{"prompt": "portrait"}]}).json()
    tid = client.post("/api/inspiration/queue/enqueue", json={
        "token": pv["token"], "source": {"origin": "tags", "recipe": "超色彩"}}).json()["task_ids"][0]
    iid = db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,created_at)"
               " VALUES(?,?,?,?,?,?,?,?)", (tid, bid, "x.png", 64, 96, 1, "[]", core.now()))
    c = TestClient(app_mod.app)
    d = c.get(f"/api/image/detail?id={iid}").json()
    assert d["created_from"]["origin"] == "tags"
    assert d["created_from"]["recipe"] == "超色彩"
