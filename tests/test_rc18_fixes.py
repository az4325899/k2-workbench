# -*- coding: utf-8 -*-
"""RC1.6 收尾修复：LoRA 空池诊断、样图来源追溯、入队警告透传。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core             # noqa: E402
import app as app_mod   # noqa: E402
import library as lib   # noqa: E402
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
    monkeypatch.setattr(lib, "ASSET_DIR", str(tmp_path / "assets"))
    lib.ensure_tables()
    return db, loras, tmp_path


def _settings(**kw):
    s = dict(core.DEFAULTS)
    s.update(kw)
    return s


# ---------------------------------------------------------------- 空池诊断
def test_pool_diag_custom_empty(env):
    s = _settings(loraMode="random", loraPool="custom", loraPicks=[])
    msg = core.lora_pool_diag(s, [], {})
    assert "自定义" in msg and "不会挂 LoRA" in msg


def test_pool_diag_silent_when_pool_exists(env, monkeypatch):
    monkeypatch.setattr(core, "build_pool", lambda *a, **k: ["x.safetensors"])
    assert core.lora_pool_diag(_settings(loraMode="random", loraPool="custom"), ["x.safetensors"], {}) == ""


def test_pool_diag_none_mode_is_quiet(env):
    assert core.lora_pool_diag(_settings(loraMode="none"), [], {}) == ""


# ---------------------------------------------------------------- 样图追溯
def _mk_image(db, loras, prompt="a prompt", seed=123, path="img.png"):
    return db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,prompt,snapshot,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (1, 1, path, 64, 96, seed, json.dumps(loras),
                 prompt, json.dumps({"loras": loras, "finalPrompt": prompt}, ensure_ascii=False), 1))


def test_sample_records_work_metadata(env, tmp_path):
    db, _, _ = env
    src = tmp_path / "img.png"
    Image.new("RGB", (32, 48), (20, 30, 40)).save(src)
    aid = db.x("INSERT INTO assets(file,path,sha256,size,created_at) VALUES(?,?,?,?,?)",
               ("a.safetensors", "a.safetensors", "h", 1, 1))
    iid = db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,prompt,snapshot,created_at)"
               " VALUES(?,?,?,?,?,?,?,?,?,?)",
               (1, 1, str(src), 64, 96, 777,
                json.dumps([{"name": "a.safetensors", "weight": 0.4}, {"name": "b.safetensors", "weight": 0.5}]),
                "p", json.dumps({"loras": [{"name": "a.safetensors", "weight": 0.4},
                                           {"name": "b.safetensors", "weight": 0.5}],
                                 "finalPrompt": "p"}, ensure_ascii=False), 1))
    r = lib.samples_from_work(iid, [aid], cover=False)
    assert r["added"] == 1 and r["multi"] is True
    row = db.q("SELECT * FROM asset_images WHERE asset_id=?", (aid,), one=True)
    assert row["work_image_id"] == iid
    assert row["seed"] == 777
    saved = json.loads(row["loras"])
    assert [x["name"] for x in saved] == ["a.safetensors", "b.safetensors"]
    assert row["kind"] == "combo"
    assert "@0.4" in row["note"] and "@0.5" in row["note"]


def test_sample_single_lora_not_combo(env, tmp_path):
    db, _, _ = env
    src = tmp_path / "img2.png"
    Image.new("RGB", (16, 16)).save(src)
    aid = db.x("INSERT INTO assets(file,path,sha256,size,created_at) VALUES(?,?,?,?,?)",
               ("a.safetensors", "a.safetensors", "h", 1, 1))
    iid = _mk_image(db, [{"name": "a.safetensors", "weight": 0.42}], path=str(src))
    r = lib.samples_from_work(iid, [aid], cover=False)
    assert r["multi"] is False
    row = db.q("SELECT * FROM asset_images WHERE asset_id=?", (aid,), one=True)
    assert row["kind"] == "user" and row["note"] == "a.safetensors@0.42"


# ---------------------------------------------------------------- 队列警告
def test_preview_reports_empty_lora_pool(env):
    db, _, _ = env
    bid = db.q("SELECT id FROM batches ORDER BY id LIMIT 1", one=True)["id"]
    db.x("INSERT INTO settings(key,value) VALUES(?,?)",
         ("loraMode", json.dumps("random")))
    a = FastAPI()
    a.include_router(creative_queue.router)
    c = TestClient(a)
    j = c.post("/api/inspiration/queue/preview",
               json={"batch_id": bid, "items": [{"prompt": "x"}],
                     "overrides": {"loraMode": "random", "loraPool": "custom", "loraPicks": []}}).json()
    assert j["ok"] and any("自定义" in w for w in j.get("warnings") or [])


def test_compose_surfaces_lora_diag(env, monkeypatch):
    """/api/compose 必须把「本张不挂 LoRA」的原因带回前端，不能静默。"""
    db, _, _ = env
    bid = db.q("SELECT id FROM batches ORDER BY id LIMIT 1", one=True)["id"]
    monkeypatch.setattr(core, "resolve_loras", lambda *a, **k: [])   # 制造「一个都没挂」的真实情形
    monkeypatch.setattr(core, "lora_pool_diag", lambda *a, **k: "测试：没有可用 LoRA")
    c = TestClient(app_mod.app)
    r = c.post("/api/compose", json={"batch": bid, "prompt": "a quiet street", "count": 1,
                                     "start": False, "scope": "batch"})
    assert r.status_code == 200, r.text
    assert r.json().get("warn") == "测试：没有可用 LoRA"


# ---------------------------------------------------------------- 样图路径回落
def test_lora_sample_falls_back_to_asset_dir(env, tmp_path, monkeypatch):
    """笔记里只存文件名，但文件在 data/assets/<id>/ 下时，接口仍要能返回图片。"""
    db, _, _ = env
    assets = tmp_path / "data_assets" / "16"
    assets.mkdir(parents=True)
    img = assets / "user_123.jpg"
    Image.new("RGB", (8, 8), (200, 100, 50)).save(img, format="JPEG")
    monkeypatch.setattr(app_mod.core, "DATA", str(tmp_path / "data_assets").replace("data_assets", ""))
    db.x("INSERT INTO asset_images(asset_id,path,kind,created_at) VALUES(?,?,?,?)",
         (16, str(img), "user", 1))
    c = TestClient(app_mod.app)
    r = c.get("/api/lora_sample", params={"f": "user_123.jpg"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/")
    assert len(r.content) > 100


def test_lora_sample_rejects_escape(env):
    c = TestClient(app_mod.app)
    r = c.get("/api/lora_sample", params={"f": "../../secret.txt"})
    assert r.status_code == 404


# ---------------------------------------------------------------- 批量作者样图
def test_bulk_author_cover_sets_first_author_image(env, tmp_path, monkeypatch):
    db, _, _ = env
    p1 = tmp_path / "a1.jpg"; Image.new("RGB", (8, 8), (10, 20, 30)).save(p1, format="JPEG")
    aid = db.x("INSERT INTO assets(file,path,sha256,size,created_at) VALUES(?,?,?,?,?)",
               ("bulk.safetensors", "bulk.safetensors", "h", 1, 1))
    db.x("INSERT INTO asset_images(asset_id,path,kind,created_at) VALUES(?,?,?,?)",
         (aid, str(p1), "author", 1))
    long_paths = {}

    class _NoPull:
        def __call__(self, *a, **k):
            raise AssertionError("已有作者样图时不应再次下载")

    monkeypatch.setattr(lib, "_pull_samples", _NoPull())
    r = lib.bulk_author_cover([aid], cover=True)
    assert r["updated"] == 1 and r["items"][0]["ok"] is True
    a = lib.asset_get(aid)
    assert a["cover"] == str(p1)


def test_bulk_author_cover_route_not_shadowed(env, monkeypatch):
    """/api/assets/bulk/... 不能被 /api/assets/{aid} 抢走（否则 422）。"""
    db, _, _ = env
    monkeypatch.setattr(lib, "bulk_author_cover",
                        lambda ids, cover=True: {"items": [], "updated": 0})
    c = TestClient(app_mod.app)
    r = c.post("/api/assets/bulk/author_cover", json={"ids": [1], "cover": True})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
