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

import core
import lora_rules             # noqa: E402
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
    monkeypatch.setattr(lora_rules, "build_pool", lambda *a, **k: ["x.safetensors"])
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


# ---------------------------------------------------------------- 画廊拆分（RC1.7）
def test_images_supports_gallery_filters(env):
    """画廊筛选：模型 / 来源 / 标签 / 日期 / 名称都在数据库层完成。"""
    db, out, _tmp = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'g',0,0)")
    snap = json.dumps({"unet": "krea2_turbo_nvfp4.safetensors", "loras": []}, ensure_ascii=False)
    src = json.dumps({"origin": "tags", "tags": ["巨大尺度对比"]}, ensure_ascii=False)
    t1 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,creation_source,created_at)"
              " VALUES(?,0,'夜间私密','p','completed',?,100)", (bid, src))
    t2 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at)"
              " VALUES(?,1,'街拍','p','completed',200)", (bid,))
    for tid, snap2, created in ((t1, snap, 100), (t2, json.dumps({"unet": "other.safetensors"}), 200)):
        db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,snapshot,created_at)"
             " VALUES(?,?,?,64,96,1,'[]',?,?)", (tid, bid, "x.png", snap2, created))
    c = TestClient(app_mod.app)
    q = f"batch={bid}&scope=batch"
    assert c.get(f"/api/images?{q}&unet=krea2_turbo_nvfp4.safetensors").json()["total"] == 1
    assert c.get(f"/api/images?{q}&source=tags").json()["total"] == 1
    assert c.get(f"/api/images?{q}&tag=巨大尺度").json()["total"] == 1
    assert c.get(f"/api/images?{q}&name=街拍").json()["total"] == 1
    assert c.get(f"/api/images?{q}&date_from=150").json()["total"] == 1
    assert c.get(f"/api/images?{q}&date_to=150").json()["total"] == 1
    assert c.get(f"/api/images?{q}").json()["total"] == 2


def test_reuse_parts_limits_written_keys(env):
    """复用范围可控：只复用 LoRA 时不得把采样参数一并写进批次。"""
    db, out, _tmp = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'r',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (bid,))
    snap = json.dumps({"steps": 9, "cfg": 2.5, "seed": 7,
                       "loras": [{"name": "A.safetensors", "weight": 0.5, "clipWeight": 0}],
                       "rawPrompt": "a girl"}, ensure_ascii=False)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,w,h,seed,loras,snapshot,created_at)"
               " VALUES(?,?,?,64,96,7,'[]',?,0)", (tid, bid, "x.png", snap))
    r = app_mod.image_reuse({"id": iid, "scope": "batch", "batch": bid, "parts": ["loras"]})
    assert "loraFixed" in r["applied"] and "steps" not in r["applied"] and "_rawPrompt" not in r["applied"]
    ov = json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])
    assert ov["loraFixed"][0]["name"] == "A.safetensors" and "steps" not in ov


def test_regen_route_accepts_json_body():
    """/api/image/regen 必须是 JSON 请求体，不能被当成必填查询参数（旧 422 的回归）。"""
    schema = TestClient(app_mod.app).get("/openapi.json").json()
    post = schema["paths"]["/api/image/regen"]["post"]
    assert "requestBody" in post
    assert not [p for p in post.get("parameters", []) if p.get("in") == "query" and p.get("required")]


# ---------------------------------------------------------------- ComfyUI 启动器
def test_comfy_launch_refuses_when_already_running(monkeypatch):
    """已有实例在跑时不能重复拉起（会抢端口、抢显存）。"""
    monkeypatch.setattr(core, "comfy_alive", lambda: True)
    r = core.comfy_launch({"comfyDir": "X:/nope"})
    assert r["ok"] and r["already"] and r["pid"] == 0


def test_comfy_launch_reports_missing_main(tmp_path, monkeypatch):
    """目录里没有 main.py 时必须给出可读错误，而不是起一个空进程。"""
    monkeypatch.setattr(core, "comfy_alive", lambda: False)
    with pytest.raises(ValueError) as ei:
        core.comfy_launch({"comfyDir": str(tmp_path), "comfyArgs": ""})
    assert "main.py" in str(ei.value)


def test_comfy_launch_spawns_and_records_pid(tmp_path, monkeypatch):
    """真实拉起子进程：cwd/参数/日志落盘，PID 可追踪，且不吞异常。"""
    import os
    import subprocess
    import sys
    import time as _t
    d = tmp_path / "comfy"
    d.mkdir()
    (d / "main.py").write_text(
        "import pathlib,sys,time\n"
        "pathlib.Path('args.txt').write_text(' '.join(sys.argv[1:]))\n"
        "pathlib.Path('alive.txt').write_text('1')\n"
        "time.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(core, "comfy_alive", lambda: False)
    monkeypatch.setattr(core, "COMFY_LAUNCH_FILE", str(tmp_path / "launch.json"))
    monkeypatch.setattr(core, "COMFY_LAUNCH_LOG", str(tmp_path / "logs" / "comfy.log"))
    r = core.comfy_launch({"comfyDir": str(d), "comfyPython": sys.executable,
                           "comfyArgs": "--port 8199 --lowvram"})
    assert r["ok"] and not r["already"] and r["pid"] > 0
    for _ in range(60):
        if (d / "alive.txt").exists():
            break
        _t.sleep(0.1)
    assert (d / "alive.txt").exists(), "子进程没跑起来"
    assert (d / "args.txt").read_text(encoding="utf-8").strip() == "--port 8199 --lowvram"
    state = json.loads((tmp_path / "launch.json").read_text(encoding="utf-8"))
    assert state["pid"] == r["pid"] and state["dir"] == str(d)
    assert "main.py" in (tmp_path / "logs" / "comfy.log").read_text(encoding="utf-8", errors="replace")
    st = core.comfy_launch_status({"comfyDir": str(d)})
    assert st["has_main"] and st["launched_pid"] == r["pid"]
    assert st["launching"] is True
    # 只结束我们自己拉起的这个 PID
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(r["pid"]), "/T", "/F"], capture_output=True)
    else:
        os.kill(r["pid"], 15)


@pytest.mark.parametrize("base,expected", [
    ("http://127.0.0.1:8188", "ws://127.0.0.1:8188/ws"),
    ("http://localhost:18188/", "ws://localhost:18188/ws"),
    ("https://example.invalid/proxy/comfy/", "wss://example.invalid/proxy/comfy/ws"),
])
def test_progress_uses_configured_comfy_endpoint(monkeypatch, base, expected):
    monkeypatch.setattr(core, "COMFY", base)
    assert core.comfy_ws_url("studio+1&tab=2") == expected + "?clientId=studio%2B1%26tab%3D2"


def test_comfy_launch_routes(monkeypatch):
    monkeypatch.setattr(core, "comfy_alive", lambda: True)
    c = TestClient(app_mod.app)
    st = c.get("/api/comfy/launch").json()
    assert st["alive"] is True and "dir" in st and "args" in st
    r = c.post("/api/comfy/start").json()
    assert r["ok"] and r["already"]


# ---------------------------------------------------------------- 直出大图模式（upMode）
def _snap(mode, up=2, up_steps=8):
    return {"unet": "krea2_turbo_int8_convrot.safetensors", "clip": "c.safetensors",
            "vae": "v.safetensors", "clipType": "krea2", "steps": 8, "cfg": 1.0,
            "sampler": "er_sde", "scheduler": "simple", "denoise": 1.0,
            "up": up, "upMode": mode, "upSteps": up_steps, "upDen": 0.42}


def test_direct_mode_generates_at_final_size_without_upscale_nodes():
    """direct：EmptyLatentImage 直接用最终尺寸，不插入放大与二次采样。"""
    wf = core.build_workflow(_snap("direct"), "p", "", 7, 640, 960, 1280, 1920, [], "t")
    assert (wf["6"]["inputs"]["width"], wf["6"]["inputs"]["height"]) == (1280, 1920)
    types = [v["class_type"] for v in wf.values()]
    assert "LatentUpscaleBy" not in types
    assert "VAEDecodeTiled" not in types
    assert types.count("KSampler") == 1
    assert wf["9"]["inputs"]["images"] == ["8", 0]
    assert all(v["inputs"].get("width", 1280) == 1280 for v in wf.values())


def test_latent_mode_keeps_two_stage_graph():
    """latent：基图尺寸不变，二阶段节点齐全（默认行为不能被改坏）。"""
    wf = core.build_workflow(_snap("latent"), "p", "", 7, 640, 960, 1280, 1920, [], "t")
    assert (wf["6"]["inputs"]["width"], wf["6"]["inputs"]["height"]) == (640, 960)
    types = [v["class_type"] for v in wf.values()]
    assert "LatentUpscaleBy" in types and "VAEDecodeTiled" in types
    assert types.count("KSampler") == 2
    assert wf["9"]["inputs"]["images"] == ["14", 0]


def test_direct_mode_ignores_leftover_pass_rounds():
    """直出时遗留的「采样轮次 3/4」不得追加放大，也不得改变输出尺寸。"""
    snap = {**_snap("direct"), "upPasses": 4, "upPassFactor": 1.35}
    plan = core.pass_plan(snap)
    assert (plan["total"], plan["extra"]) == (1, 0)
    assert core.pass_final_size(snap, 1080, 1920) == (1080, 1920)
    wf = core.build_workflow(snap, "p", "", 7, 1080, 1920, 1080, 1920, [], "t")
    types = [v["class_type"] for v in wf.values()]
    assert types.count("KSampler") == 1
    assert "LatentUpscaleBy" not in types and "VAEDecodeTiled" not in types
    assert wf["9"]["inputs"]["images"] == ["8", 0]


def test_direct_mode_skips_upscale_step_rule():
    """direct 不走二阶段采样，就不该被「二段步数 < 4」拦住。"""
    assert core.validate_upscale(_snap("direct", up_steps=1)) == []
    assert core.validate_upscale(_snap("latent", up_steps=1))  # latent 仍要报


def test_presets_keep_lora_pool_from_being_squeezed():
    """预设里的 LoRA 随机池：抽满也不会被总权重上限压扁（否则实际权重低于下限）。"""
    import app as app_mod
    for name in ("speed", "balanced", "quality"):
        p = app_mod.PRESETS[name]
        assert p["loraMax"] * p["loraWMax"] <= p["loraWSumMax"] + 1e-9, name
        assert p["loraWMin"] < p["loraWMax"] <= 0.62, name
        assert "upMode" in p and p["upMode"] in ("latent", "direct"), name


# ---------------------------------------------------------------- 直接指定输出尺寸
def test_plan_output_size_prefers_explicit_size():
    """填了宽高就以它为准：直出=一次生成，二阶段=反推基图。"""
    assert core.plan_output_size({"outW": 1920, "outH": 1080, "up": 2, "upMode": "direct"}, "2:3") \
        == (1920, 1080, 1920, 1080)
    assert core.plan_output_size({"outW": 1920, "outH": 1080, "up": 2, "upMode": "latent"}, "2:3") \
        == (960, 544, 1920, 1080)
    assert core.plan_output_size({"outW": 1921, "outH": 1081, "up": 1, "upMode": "direct"}, "2:3")[:2] \
        == (1920, 1080)


def test_plan_output_size_falls_back_to_ratio():
    """没填宽高时行为不变（旧数据与预设不受影响）。"""
    assert core.plan_output_size({"pxScale": 0.6, "up": 1, "upMode": "latent"}, "2:3") \
        == (640, 960, 640, 960)
    assert core.plan_output_size({"pxScale": 1.0, "up": 2, "upMode": "latent", "upMax": 2816}, "1:1") \
        == (1024, 1024, 2048, 2048)
