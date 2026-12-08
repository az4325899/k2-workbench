# -*- coding: utf-8 -*-
"""RC1.3 回归：常驻编辑器 / 作品删除与恢复 / 工作流读取 / 参数隔离 / 历史快照不可变。"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402
import app as app_mod  # noqa: E402
import workflow as wfm  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda: ["A.safetensors", "B.safetensors"])
    monkeypatch.setattr(app_mod, "lora_lib", lambda: ["A.safetensors", "B.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(app_mod, "TRASH_DIR", str(out / "_trash"))
    db.set_settings({"outDir": str(out), "steps": 8, "up": 1, "pxScale": 1.0})
    return db, out


def _seed(db, out, name="b", prompt="raw girl", loras=None, final=None):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,?,0,0)", (name,))
    snap = {"finalPrompt": final or prompt, "negative": "bad", "loras": loras or [],
            "steps": 8, "cfg": 1.0, "sampler": "euler", "scheduler": "simple",
            "unet": "u.safetensors", "bw": 64, "bh": 64, "fw": 64, "fh": 64, "ratio": "1:1"}
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,snapshot,created_at)"
               " VALUES(?,0,'t',?,'bad','1:1','completed',?,0)", (bid, prompt, json.dumps(snap)))
    p = out / f"{tid}.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(p)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,snapshot,rating,fav,created_at)"
               " VALUES(?,?,?,?,64,64,123,?,'1',?,'bad',?,3,1,0)",
               (tid, bid, str(p), str(p), json.dumps(loras or []), prompt, json.dumps(snap)))
    return bid, tid, iid


def test_old_database_is_backed_up_and_migrated(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.executescript("""
        CREATE TABLE projects(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,created_at INTEGER);
        CREATE TABLE batches(id INTEGER PRIMARY KEY AUTOINCREMENT,project_id INTEGER,name TEXT NOT NULL,
          note TEXT DEFAULT '',created_at INTEGER,updated_at INTEGER);
        CREATE TABLE tasks(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_id INTEGER,idx INTEGER,name TEXT,
          prompt TEXT,neg TEXT,ratio TEXT,seed INTEGER,status TEXT DEFAULT 'pending',attempts INTEGER DEFAULT 0,
          error TEXT,prompt_id TEXT,snapshot TEXT,cfg_hash TEXT,out_path TEXT,w INTEGER,h INTEGER,
          created_at INTEGER,started_at INTEGER,finished_at INTEGER);
        CREATE TABLE images(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER,batch_id INTEGER,path TEXT,
          thumb TEXT,w INTEGER,h INTEGER,seed INTEGER,loras TEXT,seconds REAL,prompt TEXT,neg TEXT,
          snapshot TEXT,created_at INTEGER);
        """)
    core.DBH(str(path))
    assert (tmp_path / "old.db.v0.bak").exists(), "迁移前必须留可回滚副本"
    with sqlite3.connect(path) as c:
        cols = {row[1] for row in c.execute("PRAGMA table_info(images)")}
        assert {"rating", "ratio", "aspect", "cfg_hash", "src_batch_id"} <= cols
        priority = next(row for row in c.execute("PRAGMA table_info(tasks)") if row[1] == "priority")
        assert priority[3:5] == (1, "0")
        version = c.execute("PRAGMA user_version").fetchone()[0]
    assert version == core.SCHEMA_VERSION


def test_task_listing_global_and_batch(env):
    db, out = env
    a, first, _ = _seed(db, out, name="first")
    b, second, _ = _seed(db, out, name="second")
    global_list = app_mod.tasks(compact=True)
    assert global_list["total"] == 2
    assert [(row["id"], row["batch_id"]) for row in global_list["items"]] == [(second, b), (first, a)]
    assert "snapshot" not in global_list["items"][0]
    assert app_mod.tasks(offset=1, limit=1)["items"][0]["id"] == first
    local_list = app_mod.tasks(batch=a)
    assert local_list["total"] == 1
    assert local_list["items"][0]["id"] == first
    assert local_list["items"][0]["snapshot"]
    brief = app_mod.tasks(compact=True, brief=True)["items"][0]
    assert {"id", "batch_id", "name", "status", "error", "save_error"} <= set(brief)
    assert not {"prompt", "neg", "overrides", "locked", "snapshot"} & set(brief)
    assert app_mod.task_detail(first)["task"]["prompt"] == "raw girl"


def test_task_scope_uses_each_tasks_batch_overrides(env):
    db, out = env
    a, first, _ = _seed(db, out, name="first")
    b, second, _ = _seed(db, out, name="second")
    db.x("UPDATE batches SET overrides=? WHERE id=?", ('{"steps": 11}', a))
    db.x("UPDATE batches SET overrides=? WHERE id=?", ('{"steps": 19}', b))
    view = app_mod.scope(a, f"{first},{second}")
    assert {t["id"]: t["effective"]["steps"] for t in view["tasks"]} == {first: 11, second: 19}
    assert "steps" in view["mixed"]
    result = app_mod.set_param({"key": "steps", "value": 20, "scope": "task", "batch": a, "ids": [second]})
    assert result == {"ok": True, "layer": "task", "effective": 20}
    assert app_mod.scope(a, str(second))["effective"]["steps"] == 20


# ---------------------------------------------------------------- 常驻编辑器
def test_compose_creates_tasks(env, monkeypatch):
    db, out = env
    bid, tid, iid = _seed(db, out)
    monkeypatch.setattr(core.Scheduler, "run_batch", lambda self, b, ids=None: {"ok": True})
    r = app_mod.compose(app_mod.ComposeReq(batch=bid, prompt="a girl", neg="bad", count=3))
    assert r["count"] == 3
    rows = db.q("SELECT prompt, neg, status FROM tasks WHERE batch_id=? ORDER BY id DESC LIMIT 3", (bid,))
    assert all(x["prompt"] == "a girl" and x["neg"] == "bad" for x in rows)


def test_run_batch_appends_while_running(env, monkeypatch):
    db, out = env
    bid, tid, iid = _seed(db, out)
    sch = core.Scheduler()
    sch.thread = type("T", (), {"is_alive": lambda self: True})()
    sch.mode = "running"
    sch.scope_ids = [tid]
    t2 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,1,'x','p','pending',0)", (bid,))
    r = sch.run_batch(bid, [t2])
    assert r["ok"] and r.get("appended") == 1
    assert set(sch.scope_ids) == {tid, t2}


# ---------------------------------------------------------------- 作品删除
def test_delete_to_trash_and_restore(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    path = db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"]
    r = app_mod.image_delete({"ids": [iid], "mode": "trash"})
    assert r["trashed"] == 1
    assert not Path(path).exists()
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid,), one=True)["n"] == 0
    tr = app_mod.trash_list()["items"]
    assert tr
    rr = app_mod.image_restore({"ids": [tr[0]["id"]]})
    assert rr["restored"] == 1
    back = db.q("SELECT path, rating, fav FROM images WHERE id=?", (iid,), one=True)
    assert Path(back["path"]).exists() and back["rating"] == 3 and back["fav"] == 1


def test_delete_record_keeps_file(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    path = db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"]
    app_mod.image_delete({"ids": [iid], "mode": "record"})
    assert Path(path).exists()
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid,), one=True)["n"] == 0


def test_delete_shared_file_protected(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    path = db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"]
    iid2 = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,created_at) VALUES(?,?,?,?,64,64,0)",
                (tid, bid, path, path))
    app_mod.image_delete({"ids": [iid], "mode": "purge"})
    assert Path(path).exists(), "共享文件被误删"
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid2,), one=True)["n"] == 1


def test_delete_blocked_while_saving(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    db.x("UPDATE tasks SET status='saving' WHERE id=?", (tid,))
    from fastapi.testclient import TestClient
    r = TestClient(app_mod.app).post("/api/image/delete", json={"ids": [iid], "mode": "trash"})
    assert r.status_code == 409


# ---------------------------------------------------------------- 历史作品快照
def test_detail_uses_image_snapshot(env):
    db, out = env
    bid, tid, iid = _seed(db, out, final="trigger, raw girl")
    db.x("UPDATE tasks SET prompt='篡改过的提示词', snapshot=? WHERE id=?",
         (json.dumps({"finalPrompt": "被改的", "steps": 99}), tid))
    d = app_mod.image_detail(iid)
    assert d["prompts"]["final"].startswith("trigger")
    assert d["params"]["steps"] == 8
    assert d["snapshot_source"] == "image"


# ---------------------------------------------------------------- 参数 / LoRA
def test_lora_disabled_not_in_workflow(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({
        "loraMode": "fixed",
        "loraFixed": [{"name": "A.safetensors", "weight": 0.8, "clipWeight": 0},
                      {"name": "B.safetensors", "weight": 0.6, "clipWeight": 0, "on": False}]}), bid))
    db.x("UPDATE tasks SET status='pending' WHERE id=?", (tid,))
    core.freeze_batch(bid, force=True)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    names = [l["name"] for l in snap["loras"]]
    assert names == ["A.safetensors"]
    nodes = [v for v in snap["workflow"].values()
             if v.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly")]
    assert len(nodes) == 1 and nodes[0]["inputs"]["lora_name"] == "A.safetensors"


def test_param_scope_isolation(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    app_mod.set_param({"key": "steps", "value": 20, "scope": "global"})
    app_mod.set_param({"key": "steps", "value": 5, "scope": "batch", "batch": bid})
    assert core.effective_settings(bid, None)["steps"] == 5
    app_mod.set_param({"key": "steps", "value": 3, "scope": "task", "batch": bid, "ids": [tid]})
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.effective_settings(bid, row)["steps"] == 3


# ---------------------------------------------------------------- 工作流读取
def _wf():
    snap = {"unet": "u", "clip": "c", "vae": "v", "clipType": "krea2", "steps": 8, "cfg": 1.0,
            "sampler": "euler", "scheduler": "simple", "denoise": 1.0,
            "up": 2, "upSteps": 8, "upDen": 0.4, "upCfg": 0.9, "upSampler": "dpmpp_2m", "upScheduler": "karras"}
    return core.build_workflow(snap, "a girl", "bad", 42, 832, 1216, 1664, 2432,
                               [{"name": "A.safetensors", "weight": 0.7, "clipWeight": 0.2},
                                {"name": "B.safetensors", "weight": 0.45, "clipWeight": 0}], "studio/x")


def test_parse_api_workflow():
    r = wfm.parse_workflow(_wf())
    assert r["params"]["unet"] == "u" and r["params"]["sampler"] == "euler"
    assert r["params"]["steps"] == 8 and r["params"]["cfg"] == 1.0
    assert r["params"]["bw"] == 832 and r["params"]["bh"] == 1216
    assert [l["name"] for l in r["loras"]] == ["A.safetensors", "B.safetensors"]
    assert r["loras"][0]["weight"] == 0.7 and r["loras"][0]["clipWeight"] == 0.2
    assert r["stage2"]["upSampler"] == "dpmpp_2m" and abs(r["stage2"]["upCfg"] - 0.9) < 1e-6


def test_parse_ui_format():
    api = _wf()
    # 构造 UI 格式（nodes + links + widgets_values）
    nodes, links = [], []
    lid = 1
    idmap = {k: int(k) if str(k).isdigit() else abs(hash(k)) % 1000 for k in api}
    for k, v in api.items():
        ins = []
        for name, val in (v.get("inputs") or {}).items():
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                links.append([lid, idmap[val[0]], 0, idmap[k], len(ins), "*"])
                ins.append({"name": name, "type": "*", "link": lid})
                lid += 1
            else:
                ins.append({"name": name, "type": "*", "widget": val, "link": None})
        nodes.append({"id": idmap[k], "type": v["class_type"], "inputs": ins, "outputs": [], "widgets_values": []})
    ui = {"nodes": nodes, "links": links, "version": 0.4}
    r = wfm.parse_workflow(ui)
    assert r["params"]["unet"] == "u"
    assert [l["name"] for l in r["loras"]] == ["A.safetensors", "B.safetensors"]
    assert r["stage2"]["upDen"] == 0.4


def test_workflow_apply_respects_scope(env, monkeypatch):
    db, out = env
    # 模型三类都要在可用列表里（新版会同时校验 unet/clip/vae）
    monkeypatch.setattr(core, "comfy_models", lambda *a, **k: ["u", "u.safetensors", "c", "v"])
    monkeypatch.setattr(core, "lora_lib", lambda force=False: ["A.safetensors", "B.safetensors"])
    bid, tid, iid = _seed(db, out)
    r = wfm.parse_workflow(_wf())
    app_mod.workflow_apply({"params": r["params"], "loras": r["loras"], "stage2": r["stage2"],
                            "scope": "batch", "batch": bid, "parts": ["model", "lora", "sampling", "upscale"]})
    st = core.effective_settings(bid, None)
    assert st["sampler"] == "euler" and st["steps"] == 8
    assert [l["name"] for l in st["loraFixed"]] == ["A.safetensors", "B.safetensors"]
    assert abs(float(st["upCfg"]) - 0.9) < 1e-6


def test_workflow_apply_blocks_missing(env):
    db, out = env
    bid, tid, iid = _seed(db, out)
    from fastapi.testclient import TestClient
    c = TestClient(app_mod.app)
    before = db.get_settings().get("unet")
    r = c.post("/api/workflow/apply", json={"params": {"unet": "不存在.safetensors"}, "scope": "global"})
    assert r.status_code == 409
    assert db.get_settings().get("unet") == before, "缺失模型时不得写入"


# ---------------------------------------------------------------- 列表分页
