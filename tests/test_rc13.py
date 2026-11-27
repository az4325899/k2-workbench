# -*- coding: utf-8 -*-
"""第三轮（个人定制化）回归：作品详情 / 批量评分 / 配置导入导出。"""
import json
import os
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


def test_delete_batch_keep_images_still_browsable(env):
    """删除批次（keep 模式）后：作品记录保留、仍可列出、详情可读。"""
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    r = app_mod.del_batch({"id": bid, "mode": "keep"})
    assert r["ok"]
    assert db.q("SELECT batch_id FROM images WHERE id=?", (iid,), one=True)["batch_id"] == 0
    items = app_mod.images(0, scope="all")["items"]
    assert any(x["id"] == iid for x in items)
    d = app_mod.image_detail(iid)
    assert d["prompts"]["final"].startswith("trigger")
    assert d["image"]["seed"] == 12345


def test_delete_batch_files_mode_removes(env):
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    path = db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"]
    app_mod.del_batch({"id": bid, "mode": "files"})
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid,), one=True)["n"] == 0
    assert not Path(path).exists()


def test_set_param_writes_effective_layer(env):
    """显示什么就写什么：批次有覆盖时写批次，否则写全局。"""
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    r = app_mod.set_param({"key": "sampler", "value": "dpmpp_2m", "scope": "global", "batch": bid})
    assert r["layer"] == "global" and r["effective"] == "dpmpp_2m"
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"sampler": "er_sde"}), bid))
    r2 = app_mod.set_param({"key": "sampler", "value": "heun", "scope": "global", "batch": bid})
    assert r2["layer"] == "batch" and r2["effective"] == "heun"
    assert json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])["sampler"] == "heun"


def test_delete_tasks_guard(env):
    """可删未执行任务；运行中的任务拒绝删除。"""
    from fastapi.testclient import TestClient
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    t2 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,1,'x','p','pending',0)", (bid,))
    t3 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,2,'y','p','running',0)", (bid,))
    client = TestClient(app_mod.app)
    assert client.post("/api/tasks/delete", json={"ids": [t2]}).status_code == 200
    assert db.q("SELECT COUNT(*) n FROM tasks WHERE id=?", (t2,), one=True)["n"] == 0
    assert client.post("/api/tasks/delete", json={"ids": [t3]}).status_code == 409


def test_capabilities_prefers_live(env, monkeypatch, tmp_path):
    """在线时返回实时数据，不再标 stale。"""
    monkeypatch.setattr(core, "CAP_FILE", str(tmp_path / "cap.json"))
    live = {"KSampler": {"input": {"required": {
        "sampler_name": [["euler", "dpmpp_2m"]], "scheduler": [["simple", "karras"]]}}}}
    monkeypatch.setattr(core, "comfy", lambda *a, **k: live)
    c = core.capabilities()
    assert c["stale"] is False and "dpmpp_2m" in c["samplers"]


def test_regen_with_custom_loras_workflow(env):
    """调整 LoRA 权重后生成：提交的工作流节点必须用新权重。"""
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    t = app_mod.regen({"id": iid, "batch": bid, "seedMode": "new",
                       "loras": [{"name": "A.safetensors", "weight": 1.25, "clipWeight": 0.3}], "seed": 777})
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (t["task"],), one=True)["snapshot"])
    nodes = [v for v in snap["workflow"].values() if v.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly")]
    assert nodes and abs(nodes[0]["inputs"]["strength_model"] - 1.25) < 1e-6
    ks = [v for v in snap["workflow"].values() if v.get("class_type") in ("KSampler", "KSamplerAdvanced")]
    assert any((n["inputs"].get("seed") or n["inputs"].get("noise_seed")) == 777 for n in ks)


def test_config_reset_keeps_outdir(env):
    db, out = env
    db.set_settings({"steps": 3, "cfg": 2.2, "outDir": str(out)})
    bid, tid, iid = _seed_image(db, out)
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 9}), bid))
    app_mod.config_reset({"keepOutDir": True})
    st = db.get_settings()
    assert st["outDir"] == str(out)
    assert st["steps"] == core.DEFAULTS["steps"]
    assert db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"] in (None, "", "{}")


def test_safe_rejects_symlink_escape(env, tmp_path, monkeypatch):
    """符号链接指向白名单外也必须被拒绝。"""
    db, out = env
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "s.txt"
    secret.write_text("x", encoding="utf-8")
    link = out / "link.txt"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    with pytest.raises(app_mod.HTTPException):
        app_mod._safe(str(link))
