# -*- coding: utf-8 -*-
"""RC1.9：历史功能回归修复（工作流读取 / 下载完整性 / 删除范围 / 列表精简）"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import civitai         # noqa: E402
import library as lib  # noqa: E402
import app as app_mod  # noqa: E402
import workflow as wfm  # noqa: E402


# ---------------------------------------------------------------- 工作流：UI 格式
def _ui_graph():
    """本机 ComfyUI 实际保存的 UI 格式：参数在 widgets_values 里，连线单独成表。"""
    return {
        "last_node_id": 9, "last_link_id": 20, "version": 0.4,
        "nodes": [
            {"id": 1, "type": "UNETLoader", "widgets_values": ["krea2_turbo_int8_convrot.safetensors", "default"]},
            {"id": 2, "type": "CLIPLoader", "widgets_values": ["qwen3vl_4b_int8_convrot.safetensors", "krea2", "default"]},
            {"id": 3, "type": "VAELoader", "widgets_values": ["qwen_image_vae.safetensors"]},
            {"id": 4, "type": "EmptyLatentImage", "widgets_values": [1024, 1024, 1]},
            {"id": 5, "type": "LoraLoader", "inputs": [{"name": "model", "link": 11}, {"name": "clip", "link": 12}],
             "widgets_values": ["krea2_darkbrush.safetensors", 0.42, -0.13]},
            {"id": 6, "type": "KSampler", "mode": 0,
             "inputs": [{"name": "model", "link": 13}, {"name": "positive", "link": 14},
                        {"name": "negative", "link": 15}, {"name": "latent_image", "link": 16}],
             "widgets_values": [777, "randomize", 12, 1.7, "euler", "normal", 1.0]},
            {"id": 7, "type": "CLIPTextEncode", "widgets_values": ["a quiet station"]},
            {"id": 8, "type": "CLIPTextEncode", "widgets_values": ["watermark"]},
            {"id": 9, "type": "SaveImage", "widgets_values": ["studio/x"]},
        ],
        "links": [
            [11, 1, 0, 5, 0, "MODEL"], [12, 2, 0, 5, 1, "CLIP"],
            [13, 5, 0, 6, 0, "MODEL"], [14, 7, 0, 6, 1, "CONDITIONING"],
            [15, 8, 0, 6, 2, "CONDITIONING"], [16, 4, 0, 6, 3, "LATENT"],
        ],
    }


def test_ui_workflow_reads_widget_values_and_links():
    parsed = wfm.parse_workflow(_ui_graph())
    p = parsed["params"]
    assert p["sampler"] == "euler" and p["scheduler"] == "normal"
    assert (p["steps"], p["cfg"], p["seed"]) == (12, 1.7, 777)
    assert p["unet"] == "krea2_turbo_int8_convrot.safetensors"
    assert p["clip"] == "qwen3vl_4b_int8_convrot.safetensors"
    assert p["vae"] == "qwen_image_vae.safetensors"
    assert (p["bw"], p["bh"]) == (1024, 1024)
    assert parsed["prompt"] == {"positive": "a quiet station", "negative": "watermark"}
    assert [(l["name"], l["weight"], l["clipWeight"]) for l in parsed["loras"]] == [
        ("krea2_darkbrush.safetensors", 0.42, -0.13)]
    assert parsed["unsupported"] == []


def test_ui_workflow_skips_bypassed_and_muted_nodes():
    graph = _ui_graph()
    graph["nodes"][4]["mode"] = 4          # LoraLoader 被 bypass
    parsed = wfm.parse_workflow(graph)
    assert parsed["loras"] == []
    assert parsed["params"]["sampler"] == "euler"


def test_ui_workflow_expands_subgraph_nodes():
    inner = {"id": "sg-1", "nodes": [
        {"id": 1, "type": "UnetLoaderGGUF", "widgets_values": ["qwen-image-2.1-UC-Q4_K_M.gguf"]},
        {"id": 2, "type": "KSampler", "inputs": [{"name": "model", "link": 1}],
         "widgets_values": [42, "fixed", 20, 2.5, "res_multistep", "beta", 1.0]},
    ], "links": [[1, 1, 0, 2, 0, "MODEL"]]}
    graph = {"nodes": [{"id": 9, "type": "sg-1", "inputs": [], "widgets_values": []}],
             "links": [], "definitions": {"subgraphs": [inner]}}
    parsed = wfm.parse_workflow(graph)
    assert parsed["params"]["sampler"] == "res_multistep"
    assert parsed["params"]["steps"] == 20
    assert parsed["params"]["unet"] == "qwen-image-2.1-UC-Q4_K_M.gguf"


def test_ui_workflow_keeps_advanced_sampler_stage2():
    graph = _ui_graph()
    graph["nodes"][5] = {"id": 6, "type": "KSamplerAdvanced",
                         "inputs": [{"name": "model", "link": 13}, {"name": "latent_image", "link": 16}],
                         "widgets_values": ["enable", 5, "fixed", 10, 1.2, "er_sde", "simple", 0, 10000, "disable"]}
    p = wfm.parse_workflow(graph)["params"]
    assert (p["steps"], p["cfg"], p["sampler"], p["seed"]) == (10, 1.2, "er_sde", 5)


# ---------------------------------------------------------------- 下载：取消与完整性
def _make_opener(payload: bytes, chunk_delay: float = 0.0):
    class R:
        status = 200

        def __init__(self):
            self.headers = {"Content-Length": str(len(payload))}
            self.off = 0

        def read(self, n=-1):
            if chunk_delay:
                time.sleep(chunk_delay)
            if self.off >= len(payload):
                return b""
            end = len(payload) if n is None or n < 0 else min(len(payload), self.off + n)
            chunk = payload[self.off:end]
            self.off = end
            return chunk

        def close(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class OP:
        def open(self, *a, **k):
            return R()
    return OP()


def _stub_version(monkeypatch, payload, sha=""):
    monkeypatch.setattr(civitai, "version", lambda vid, cfg=None: {
        "id": vid, "name": "v1", "baseModel": "Krea 2", "modelId": 9,
        "downloadUrl": "https://civitai.com/api/download/models/%d" % vid,
        "filename": "m.safetensors", "sizeKB": len(payload) / 1024.0,
        "format": "SafeTensor", "sha256": sha, "trainedWords": [], "images": [],
    })
    monkeypatch.setattr(civitai, "model", lambda mid, cfg=None: {"id": mid, "name": "M"})
    monkeypatch.setattr(civitai, "load_key", lambda: "")


def _wait(job, did, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        item = job.get(did)
        if item["status"] in ("done", "failed", "cancelled", "paused"):
            return item
        time.sleep(0.05)
    return job.get(did)


def test_cancel_removes_partial_file_and_installs_nothing(env, monkeypatch, tmp_path):
    db, loras, root = env
    payload = b"x" * (4 * 1024 * 1024)
    _stub_version(monkeypatch, payload)
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload, chunk_delay=0.01))
    job = lib.Downloads()
    r = job.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    part = tmp_path / "dl" / ".m.safetensors.part"
    for _ in range(200):
        if part.is_file() and part.stat().st_size:
            break
        time.sleep(0.02)
    job.cancel(r["id"])
    item = _wait(job, r["id"])
    assert item["status"] == "cancelled"
    assert not part.exists(), "取消后不得残留 .part"
    assert not (tmp_path / "dl" / "m.safetensors").exists()
    assert item["downloaded"] == 0


def test_cancel_then_resume_keeps_single_install(env, monkeypatch, tmp_path):
    db, loras, root = env
    payload = b"y" * 512
    sha = hashlib.sha256(payload).hexdigest().upper()
    _stub_version(monkeypatch, payload, sha)
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload, chunk_delay=0.01))
    job = lib.Downloads()
    r = job.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    job.cancel(r["id"])
    _wait(job, r["id"])
    job.resume(r["id"])
    item = _wait(job, r["id"], 30)
    assert item["status"] == "done", item.get("error")
    files = [f for f in os.listdir(tmp_path / "dl") if not f.startswith(".")]
    assert files == ["m.safetensors"]


def test_invalid_safetensors_rejected_when_platform_has_no_hash(env, monkeypatch, tmp_path):
    db, loras, root = env
    payload = b"<!doctype html><html>error</html>" * 20
    _stub_version(monkeypatch, payload)
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    job = lib.Downloads()
    r = job.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    item = _wait(job, r["id"])
    assert item["status"] == "failed"
    assert "safetensors" in (item["error"] or "")
    assert not (tmp_path / "dl" / "m.safetensors").exists()


def test_valid_safetensors_without_hash_is_installed(env, monkeypatch, tmp_path):
    db, loras, root = env
    header = json.dumps({"w": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]}}).encode()
    payload = len(header).to_bytes(8, "little") + header + b"\x00" * 8
    _stub_version(monkeypatch, payload)
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    job = lib.Downloads()
    r = job.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    item = _wait(job, r["id"])
    assert item["status"] == "done", item.get("error")
    assert item["sha256"] == hashlib.sha256(payload).hexdigest().upper()


def test_truncated_safetensors_rejected(env, monkeypatch, tmp_path):
    db, loras, root = env
    header = json.dumps({"w": {"dtype": "F32", "shape": [8], "data_offsets": [0, 32]}}).encode()
    payload = len(header).to_bytes(8, "little") + header + b"\x00" * 4      # 数据区不足
    _stub_version(monkeypatch, payload)
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    job = lib.Downloads()
    r = job.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    item = _wait(job, r["id"])
    assert item["status"] == "failed"
    assert not (tmp_path / "dl" / "m.safetensors").exists()


# ---------------------------------------------------------------- 删除范围
@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda force=False: [])
    monkeypatch.setattr(app_mod, "lora_lib", lambda force=False: [])
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "_LIB_CACHE", {"t": 0, "v": []})
    monkeypatch.setattr(lib, "ASSET_DIR", str(tmp_path / "assets"))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(app_mod, "TRASH_DIR", str(out / "_trash"))
    db.set_settings({"outDir": str(out), "steps": 8, "up": 1, "pxScale": 1.0})
    return db, tmp_path / "loras", out


def _seed_image(db, out, batch_name):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,?,0,0)", (batch_name,))
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
               " VALUES(?,0,'t','p','bad','1:1','completed',0)", (bid,))
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{bid}-{tid}.png"
    Image.new("RGB", (32, 32), (9, 9, 9)).save(p)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,ratio,rating,fav,created_at)"
               " VALUES(?,?,?,?,32,32,1,'[]','1','p','bad','1:1',0,0,0)", (tid, bid, str(p), str(p)))
    return bid, iid, p


def test_delete_refuses_images_from_other_batches(env):
    db, _loras, root = env
    bid_a, iid_a, path_a = _seed_image(db, root, "A")
    bid_b, iid_b, path_b = _seed_image(db, root, "B")
    with pytest.raises(app_mod.HTTPException) as err:
        app_mod.image_delete({"ids": [iid_a, iid_b], "mode": "trash", "batch": bid_a})
    assert err.value.status_code == 409
    assert path_a.exists() and path_b.exists(), "越界删除不得改动任何文件"
    assert db.q("SELECT COUNT(*) n FROM images", one=True)["n"] == 2


def test_delete_scoped_to_batch_succeeds(env):
    db, _loras, root = env
    bid, iid, path = _seed_image(db, root, "A")
    r = app_mod.image_delete({"ids": [iid], "mode": "trash", "batch": bid})
    assert r["trashed"] == 1 and not path.exists()


def test_delete_rejects_unknown_mode(env):
    db, _loras, root = env
    bid, iid, path = _seed_image(db, root, "A")
    with pytest.raises(app_mod.HTTPException) as err:
        app_mod.image_delete({"ids": [iid], "mode": "everything", "batch": bid})
    assert err.value.status_code == 400
    assert path.exists()
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid,), one=True)["n"] == 1


def test_delete_keeps_record_when_file_cannot_move(env, monkeypatch):
    """文件没能移走时不能删记录：否则界面说已移入回收站，磁盘上却还在。"""
    db, _loras, root = env
    bid, iid, path = _seed_image(db, root, "A")

    def boom(*_a, **_k):
        raise OSError("目标磁盘只读")

    monkeypatch.setattr(app_mod, "_move_work_file_to_trash", boom)
    r = app_mod.image_delete({"ids": [iid], "mode": "trash", "batch": bid})
    assert r["trashed"] == 0 and r["deleted"] == 0
    assert r["failed"] and "只读" in r["failed"][0]["error"]
    assert db.q("SELECT COUNT(*) n FROM images WHERE id=?", (iid,), one=True)["n"] == 1
    assert path.exists()


# ---------------------------------------------------------------- 列表精简与增量
def test_compact_gallery_rows_omit_snapshot_and_prompt(env):
    db, _loras, root = env
    bid, iid, _path = _seed_image(db, root, "A")
    db.x("UPDATE images SET snapshot=?, prompt=? WHERE id=?",
         (json.dumps({"unet": "u.safetensors", "steps": 8}), "long prompt " * 50, iid))
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    full = client.get(f"/api/images?batch={bid}&scope=batch").json()["items"][0]
    lean = client.get(f"/api/images?batch={bid}&scope=batch&compact=2").json()["items"][0]
    assert "snapshot" in full and "prompt" in full
    assert "snapshot" not in lean and "prompt" not in lean
    assert lean["ratio"] and lean["name"] is not None
    assert len(json.dumps(lean)) < len(json.dumps(full)) / 2


def test_after_id_returns_only_newer_images(env):
    db, _loras, root = env
    bid, first, _p = _seed_image(db, root, "A")
    newer = []
    for _ in range(3):
        tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,1,'t','p','completed',0)", (bid,))
        newer.append(db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,created_at)"
                          " VALUES(?,?,?,?,32,32,1,0)", (tid, bid, str(root / "x.png"), str(root / "x.png"))))
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    data = client.get(f"/api/images?batch={bid}&scope=batch&after_id={first}&limit=30").json()
    assert [row["id"] for row in data["items"]] == list(reversed(newer))   # 默认最新优先
    assert data["total"] == 3


def test_refine_steps_follow_batch_instead_of_hardcoded_16(env):
    db, _loras, root = env
    bid, _iid, _p = _seed_image(db, root, "A")
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 8}), bid))
    assert app_mod._refine_params(bid, None, None) == (8, 0.25)
    assert app_mod._refine_params(bid, 12, 0.5) == (12, 0.5)
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({}), bid))
    db.set_settings({**db.get_settings(), "steps": 6})
    assert app_mod._refine_params(bid, None, None) == (6, 0.25)


def _refine_fixture(env):
    db, _loras, root = env
    bid, iid, path = _seed_image(db, root, "A")
    workflow = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "u.safetensors"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "p"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "n"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["3", 0],
                                                   "negative": ["4", 0], "latent_image": ["9", 0],
                                                   "steps": 8, "cfg": 1.0, "sampler_name": "euler",
                                                   "scheduler": "simple", "denoise": 1.0, "seed": 1}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["5", 0]}},
    }
    snap = {"unet": "u.safetensors", "clip": "c.safetensors", "vae": "v.safetensors",
            "steps": 8, "seed": 7, "ratio": "1:1", "workflow": workflow,
            "loras": [{"name": "A.safetensors", "weight": 0.5}], "cfg": 1.0}
    Image.new("RGB", (128, 192), (7, 7, 7)).save(path)      # 精修要求源图 ≥64px
    db.x("UPDATE images SET snapshot=?, w=128, h=192 WHERE id=?", (json.dumps(snap), iid))
    return dict(db.q("SELECT * FROM images WHERE id=?", (iid,), one=True))


def test_refine_plan_uses_requested_steps_single_pass(env):
    root = env[2]
    im = _refine_fixture(env)
    plan, _key, _name, _source, _stage, _digest = app_mod._favorite_refine_plan(
        im, 1920, [str(root)], 8, 0.25)
    sampler = next(n["inputs"] for n in plan["workflow"].values() if n["class_type"] == "KSampler")
    assert sampler["steps"] == 8 and sampler["denoise"] == 0.25
    assert plan["upMode"] == "direct" and plan["up"] == 1, "精修必须是单次直出，不能改成二采"
    assert plan["outW"] == 1920 or plan["outH"] == 1920
    assert plan["refine"]["steps"] == 8 and plan["refine"]["denoise"] == 0.25
    assert plan["refine"]["mode"] == "refine"
    classes = {n["class_type"] for n in plan["workflow"].values()}
    assert "LoadImage" in classes and "VAEEncodeTiled" in classes


def test_regen_mode_generates_from_empty_latent(env):
    """同参重绘：不读原图，用原 seed/LoRA/CFG/提示词在目标尺寸从零出图。"""
    root = env[2]
    im = _refine_fixture(env)
    plan, _key, _name, _source, stage, _digest = app_mod._favorite_refine_plan(
        im, 1920, [str(root)], 8, 0.25, "regen")
    assert stage is None, "从零重绘不需要把原图送进 ComfyUI"
    classes = [n["class_type"] for n in plan["workflow"].values()]
    assert "EmptyLatentImage" in classes
    assert "LoadImage" not in classes and "VAEEncodeTiled" not in classes
    sampler = next(n["inputs"] for n in plan["workflow"].values() if n["class_type"] == "KSampler")
    assert sampler["steps"] == 8 and sampler["denoise"] == 1.0
    assert sampler["cfg"] == 1.0 and sampler["seed"] == im["seed"], "必须沿用原 CFG 与种子"
    latent = next(n["inputs"] for n in plan["workflow"].values() if n["class_type"] == "EmptyLatentImage")
    assert max(latent["width"], latent["height"]) == 1920
    assert plan["refine"]["mode"] == "regen"
    assert plan["outW"] == 1920 or plan["outH"] == 1920


def test_workbench_tasks_brief_has_no_snapshot_or_prompt(env):
    db, _loras, root = env
    bid, iid, _p = _seed_image(db, root, "A")
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    brief = client.get(f"/api/tasks?batch={bid}&compact=1&brief=1").json()["items"][0]
    full = client.get(f"/api/tasks?batch={bid}&compact=1").json()["items"][0]
    assert "snapshot" not in brief and "prompt" not in brief
    assert {"id", "name", "status"} <= set(brief)
    assert "prompt" in full


def test_status_reports_running_batch_counts(env, monkeypatch):
    """正在跑别的批次时，状态栏要拿到那个批次的计数，否则会显示当前批次的 100%。"""
    db, _loras, root = env
    monkeypatch.setattr(core, "comfy_probe", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    bid_a, _iid, _p = _seed_image(db, root, "A")           # 已完成 1 条
    bid_b = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'B',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at)"
               " VALUES(?,0,'t','p','running',0)", (bid_b,))
    db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,1,'t','p','pending',0)", (bid_b,))
    sch = core.Scheduler()
    sch.current_task = tid
    st = sch.stats(bid_a)
    assert st["run_batch"] == bid_b
    assert st["run_counts"]["running"] == 1 and st["run_counts"]["pending"] == 1
    assert st["counts"].get("completed") == 1, "请求批次的计数不能被替换"
    same = sch.stats(bid_b)
    assert same["run_batch"] == bid_b and same["run_counts"] == {}, "同一批次不必重复统计"


# ---------------------------------------------------------------- 同参重绘：固定批次与分类副本
def test_regen_batch_is_created_once_and_reused(env):
    db, _loras, root = env
    first = app_mod._regen_batch()
    second = app_mod._regen_batch()
    assert first == second
    row = db.q("SELECT name, archived FROM batches WHERE id=?", (first,), one=True)
    assert row["name"] == "同参重绘" and not row["archived"]
    assert db.q("SELECT COUNT(*) n FROM batches WHERE name='同参重绘'", one=True)["n"] == 1


def test_regen_mode_writes_into_regen_batch_not_selected_batch(env):
    from fastapi.testclient import TestClient
    db, _loras, root = env
    im = _refine_fixture(env)
    other = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'别的批次',0,0)")
    db.x("UPDATE images SET fav=1 WHERE id=?", (im["id"],))
    client = TestClient(app_mod.app)
    r = client.post("/api/images/refine-favorites",
                    json={"batch": other, "ids": [im["id"]], "edge": 1920, "steps": 8, "mode": "regen"}).json()
    assert len(r["tasks"]) == 1, r
    target = app_mod._regen_batch()
    assert r["batch"] == target and target != other
    row = db.q("SELECT batch_id, creation_source FROM tasks WHERE id=?", (r["tasks"][0],), one=True)
    assert row["batch_id"] == target
    assert json.loads(row["creation_source"])["mode"] == "regen"
    assert db.q("SELECT COUNT(*) n FROM tasks WHERE batch_id=?", (other,), one=True)["n"] == 0


def test_copy_output_to_category_names_and_dedupes(env):
    import hashlib
    db, _loras, root = env
    src = root / "src.png"
    Image.new("RGB", (64, 64), (12, 34, 56)).save(src)
    dst = core.copy_output_to_category(42, str(src), core.REGEN_CATEGORY)
    folder = root / "作品分类" / "同参重绘"
    assert folder.is_dir()
    name = Path(dst).name
    assert name.startswith("作品42_") and name.endswith(".png")
    assert len(name.split("_")[-1].split(".")[0]) == 16, "文件名要带内容指纹"
    before = sorted(p.name for p in folder.iterdir())
    again = core.copy_output_to_category(42, str(src), core.REGEN_CATEGORY)
    assert again == dst and sorted(p.name for p in folder.iterdir()) == before, "同一张不得重复复制"
    assert hashlib.sha256(Path(dst).read_bytes()).hexdigest() == hashlib.sha256(src.read_bytes()).hexdigest()


def test_copy_output_refuses_source_inside_category(env):
    db, _loras, root = env
    src = root / "src.png"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(src)
    dst = core.copy_output_to_category(7, str(src), core.REGEN_CATEGORY)
    with pytest.raises(OSError):
        core.copy_output_to_category(8, dst, core.REGEN_CATEGORY)
