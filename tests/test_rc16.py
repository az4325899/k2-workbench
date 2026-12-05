# -*- coding: utf-8 -*-
"""RC1.5 回归：LoRA 兼容/启停、CLIP 强度、提示词不可变、锐化元数据、补存幂等、二阶步数、工作流校验、即时生成作用域"""
import json
import os
import sys
from pathlib import Path

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
import lora_rules            # noqa: E402
import app as app_mod  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    db.set_settings({"outDir": str(out)})
    return db, out


def _batch(db, n=1, ratio="2:3"):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    ids = []
    for i in range(n):
        ids.append(db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
                        " VALUES(?,?,?,?,?,?,'pending',0)",
                        (bid, i, f"t{i}", "a girl", "bad", ratio)))
    return bid, ids


# ---------------------------------------------------------------- 03 LoRA 兼容性
def test_pool_never_falls_back_to_whole_library(monkeypatch):
    """Krea 专属池为空时必须返回空池，不得回退整个 LoRA 库。"""
    monkeypatch.setattr(lora_rules, "compatible_loras",
                        lambda lib, nt=None, unet=None: (["SDXL.safetensors", "flux1.safetensors"], []))
    pool = core.build_pool({"loraPool": "all_krea"}, ["SDXL.safetensors", "flux1.safetensors"], {})
    assert pool == [], "不得把不兼容 LoRA 当 Krea 候选"


def test_pool_only_contains_compatible(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras",
                        lambda lib, nt=None, unet=None: (["krea2_ok.safetensors"], []))
    pool = core.build_pool({"loraPool": "all"}, ["krea2_ok.safetensors", "SDXL.safetensors"], {})
    assert pool == ["krea2_ok.safetensors"]


def test_lora_match_uses_weight_keys(tmp_path, monkeypatch):
    """兼容性判定读权重键匹配率，不信文件名。"""
    import struct
    lib = tmp_path / "loras"
    lib.mkdir()
    unet_dir = tmp_path / "diffusion_models"
    unet_dir.mkdir()
    # UNET：blocks.N.attn.*
    unet_keys = {"blocks.0.attn.gate.weight_scale": {}, "blocks.0.attn.wq.weight_scale": {}}
    with open(unet_dir / "u.safetensors", "wb") as f:
        h = json.dumps(unet_keys).encode()
        f.write(struct.pack("<Q", len(h)))
        f.write(h)
    # 名字带 krea 但键对不上
    bad_keys = {"transformer.img_in.lora_A.weight": {}, "transformer.img_in.lora_B.weight": {}}
    with open(lib / "krea2_fake.safetensors", "wb") as f:
        h = json.dumps(bad_keys).encode()
        f.write(struct.pack("<Q", len(h)))
        f.write(h)
    # 键能对上
    good_keys = {"diffusion_model.blocks.0.attn.wq.lora_A.weight": {},
                 "diffusion_model.blocks.0.attn.wq.lora_B.weight": {}}
    with open(lib / "whatever_name.safetensors", "wb") as f:
        h = json.dumps(good_keys).encode()
        f.write(struct.pack("<Q", len(h)))
        f.write(h)

    monkeypatch.setattr(lora_rules, "LORA_DIR", str(lib))
    monkeypatch.setattr(lora_rules, "_COMPAT_CACHE", {})
    monkeypatch.setattr(lora_rules, "_UNET_INDEX", {})
    monkeypatch.setattr(lora_rules, "ARCH_FILE", str(tmp_path / "arch.json"))
    monkeypatch.setattr(core, "DB", None)

    bad = lora_rules.lora_compat("krea2_fake.safetensors", None, "u.safetensors")
    assert bad["status"] in ("unverified", "incompatible") and bad["ratio"] == 0.0, "文件名带 krea 也不能算兼容"
    good = lora_rules.lora_compat("whatever_name.safetensors", None, "u.safetensors")
    # 键匹配只给「初步匹配」，是否真兼容要实测（RC1.6 起）
    assert good["status"] in ("preliminary", "verified") and good["ratio"] == 1.0


# ---------------------------------------------------------------- 04 全模式启停
def test_disabled_lora_never_drawn_in_workflow_pool():
    """loraMode=random + loraPool=workflow 时，on=false 的 LoRA 不得被抽中。"""
    fixed = [
        {"name": "A.safetensors", "weight": 0.5, "on": True},
        {"name": "B.safetensors", "weight": 0.8, "on": False},
    ]
    s = {"loraMode": "random", "loraPool": "workflow", "loraFixed": fixed,
         "loraMin": 3, "loraMax": 3, "loraSeed": 7}
    for idx in range(8):
        out = core.resolve_loras(s, 1234 + idx, idx, ["A.safetensors", "B.safetensors"], {})
        assert all(x["name"] != "B.safetensors" for x in out), "已旁路的 LoRA 被抽中了"


def test_disabled_list_excluded_everywhere(monkeypatch):
    monkeypatch.setattr(lora_rules, "compatible_loras",
                        lambda lib, nt=None, unet=None: (list(lib), []))
    s = {"loraMode": "random", "loraPool": "custom",
         "loraPicks": ["A.safetensors", "B.safetensors"], "loraDisabled": ["A.safetensors"],
         "loraMin": 2, "loraMax": 2, "loraSeed": 1}
    out = core.resolve_loras(s, 99, 0, ["A.safetensors", "B.safetensors"], {})
    assert [x["name"] for x in out] == ["B.safetensors"]


def test_fixed_mode_skips_disabled():
    s = {"loraMode": "fixed", "loraFixed": [
        {"name": "A.safetensors", "weight": 0.5},
        {"name": "B.safetensors", "weight": 0.5, "on": False}]}
    out = core.resolve_loras(s, 1, 0, ["A.safetensors", "B.safetensors"], {})
    assert [x["name"] for x in out] == ["A.safetensors"]


# ---------------------------------------------------------------- 05 CLIP 强度
def test_clip_strength_negative_uses_lora_loader():
    snap = {"unet": "u", "clip": "c", "vae": "v", "clipType": "krea2", "steps": 8, "cfg": 1.0,
            "sampler": "euler", "scheduler": "simple", "denoise": 1.0, "up": 1,
            "upSteps": 8, "upDen": 0.42}
    wf = core.build_workflow(snap, "p", "n", 1, 512, 512, 512, 512,
                             [{"name": "A.safetensors", "weight": 0.5, "clipWeight": -0.4}], "x")
    node = wf["30"]
    assert node["class_type"] == "LoraLoader", "非零 CLIP 强度必须用 LoraLoader"
    assert node["inputs"]["strength_clip"] == -0.4, "负权重不得被截断为 0"


def test_zero_clip_uses_model_only():
    snap = {"unet": "u", "clip": "c", "vae": "v", "clipType": "krea2", "steps": 8, "cfg": 1.0,
            "sampler": "euler", "scheduler": "simple", "denoise": 1.0, "up": 1}
    wf = core.build_workflow(snap, "p", "n", 1, 512, 512, 512, 512,
                             [{"name": "A.safetensors", "weight": 0.5, "clipWeight": 0}], "x")
    assert wf["30"]["class_type"] == "LoraLoaderModelOnly"


# ---------------------------------------------------------------- 07 提示词不可变
def test_freeze_keeps_raw_prompt_without_triggers(env, monkeypatch):
    """rawPrompt 必须是原始提示词，触发词单独记；finalPrompt 才是提交内容。"""
    db, out = env
    bid, ids = _batch(db)
    db.set_settings({"injectTrigger": True, "pre": "PREFIX", "post": "SUFFIX"})
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"loraMode": "fixed",
                      "loraFixed": [{"name": "A.safetensors", "weight": 0.5}]}), bid))
    monkeypatch.setattr(core, "lora_lib", lambda force=False: ["A.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {"A.safetensors": {"trigger": "TRIG"}})
    core.freeze_batch(bid)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])
    assert snap["rawPrompt"] == "a girl", "原始提示词不得包含触发词"
    assert snap["injectedTriggers"] == ["TRIG"]
    assert snap["prefix"] == "PREFIX" and snap["suffix"] == "SUFFIX"
    assert snap["finalPrompt"] == "PREFIX, TRIG, a girl, SUFFIX"
    assert snap["rawNegative"] == "bad"
    assert snap["negative"] == "bad"


def test_image_detail_prefers_snapshot_for_prompts(env, monkeypatch):
    """改任务字段后，历史作品的原始/反向提示词不得变化。"""
    db, out = env
    bid, ids = _batch(db)
    core.freeze_batch(bid)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])
    p = out / "x.png"
    Image.new("RGB", (8, 8)).save(p)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
               "snapshot,meta_ok,ratio,aspect,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ids[0], bid, str(p), str(p), 8, 8, 1, "[]", 1.0, "OLD", "OLD",
                json.dumps(snap, ensure_ascii=False), 1, "2:3", 1.0, 0))
    db.x("UPDATE tasks SET prompt='篡改后', neg='篡改负' WHERE id=?", (ids[0],))
    d = app_mod.image_detail(iid)
    assert d["prompts"]["final"].startswith("a girl")
    assert d["prompts"]["negative"] == "bad"
    assert d["prompts"]["raw"] == "a girl"


# ---------------------------------------------------------------- 08 锐化不动原图
def test_sharpen_keeps_original_and_metadata(tmp_path):
    from PIL import ImageFilter  # noqa: F401
    p = tmp_path / "a.png"
    im = Image.new("RGB", (48, 48))
    for x in range(48):
        v = 40 + x * 3
        im.paste((v, v, v), (x, 0, x + 1, 48))
    info = PngInfo()
    info.add_itxt("krea_studio", '{"krea_studio":{"task_id":1,"attempt_id":"1-a1-abcdef"}}')
    info.add_itxt("prompt", '{"wf":1}')
    im.save(p, pnginfo=info)
    before = p.read_bytes()
    variant = core.sharpen_image(str(p), 50)
    assert variant and Path(variant).exists()
    assert p.read_bytes() == before, "原图必须字节不变"
    with Image.open(p) as o:
        assert "krea_studio" in (o.text or {})
    with Image.open(variant) as v:
        t = dict(v.text or {})
    assert "krea_studio" in t and "prompt" in t, "变体必须保留原元数据"


# ---------------------------------------------------------------- 06 断点续跑证据
def test_rendered_evidence_rejects_unrelated_file(env):
    db, out = env
    bid, ids = _batch(db)
    db.x("UPDATE tasks SET cfg_hash='AAA' WHERE id=?", (ids[0],))
    (out / "001_t0_999.png").write_bytes(b"not a png")
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    ev = core.rendered_evidence(row, str(out))
    assert ev["ok"] is False, "损坏/无关文件绝不能当成已出图"


# ---------------------------------------------------------------- 09 补存幂等
def test_save_idempotent_no_extra_files(env, monkeypatch):
    """同一 attempt 重复补存：不新增文件、不新增作品、保留星级。"""
    db, out = env
    bid, ids = _batch(db)
    core.freeze_batch(bid)
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    db.x("UPDATE tasks SET attempt_id='1-a1-abc123' WHERE id=?", (ids[0],))
    png = out / "src.png"
    Image.new("RGB", (16, 16), (9, 9, 9)).save(png)

    class R:
        def read(self_inner):
            return png.read_bytes()

    class OP:
        def open(self, url, timeout=60):
            return R()

    monkeypatch.setattr(core, "OP", OP())
    sched = core.Scheduler()
    snap = json.loads(row["snapshot"])
    img = {"filename": "x.png", "subfolder": ""}
    args = (row, snap, ids[0], img, snap.get("loras") or [], snap.get("seed"),
            snap.get("fw"), snap.get("fh"), snap.get("finalPrompt"), snap.get("negative"),
            snap, 1.0, "1-a1-abc123")

    assert sched._save_inner(*args) is True
    first = db.q("SELECT * FROM images WHERE task_id=?", (ids[0],), one=True)
    db.x("UPDATE images SET rating=5, fav=1 WHERE id=?", (first["id"],))
    files_before = len(list(out.glob("*.png")))
    assert sched._save_inner(*args) is True
    assert db.q("SELECT COUNT(*) n FROM images WHERE task_id=?", (ids[0],), one=True)["n"] == 1
    assert len(list(out.glob("*.png"))) == files_before, "重复补存不得新增文件"
    again = db.q("SELECT * FROM images WHERE id=?", (first["id"],), one=True)
    assert again["rating"] == 5 and again["fav"] == 1, "星级收藏不得丢失"
    assert again["path"] == first["path"], "不得改动已有作品路径"


def test_save_new_attempt_gets_new_identity(env, monkeypatch):
    db, out = env
    bid, ids = _batch(db)
    core.freeze_batch(bid)
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    db.x("UPDATE tasks SET attempt_id='1-a1-aaa111' WHERE id=?", (ids[0],))
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    png = out / "src.png"
    Image.new("RGB", (16, 16), (9, 9, 9)).save(png)

    class R:
        def read(self_inner):
            return png.read_bytes()

    class OP:
        def open(self, url, timeout=60):
            return R()

    monkeypatch.setattr(core, "OP", OP())
    sched = core.Scheduler()
    snap = json.loads(row["snapshot"])
    base = (row, snap, ids[0], {"filename": "x.png", "subfolder": ""},
            snap.get("loras") or [], snap.get("seed"), snap.get("fw"), snap.get("fh"),
            snap.get("finalPrompt"), snap.get("negative"), snap)
    sched._save_inner(*base, 1.0, "1-a1-aaa111")
    sched._save_inner(*base, 1.0, "1-a2-bbb222")
    assert db.q("SELECT COUNT(*) n FROM images WHERE task_id=?", (ids[0],), one=True)["n"] == 2, \
        "不同尝试必须有不同作品身份"


# ---------------------------------------------------------------- 01 二阶步数约束
def test_upscale_step_guard():
    assert core.validate_upscale({"up": 1.5, "upSteps": 1, "upDen": 0.42}), "1 步必须被拦"
    assert core.validate_upscale({"up": 1.5, "upSteps": 3, "upDen": 0.42})
    assert core.validate_upscale({"up": 1.5, "upSteps": 8, "upDen": 0.42}) == []
    assert core.validate_upscale({"up": 1, "upSteps": 1, "upDen": 0.42}) == []


def test_run_batch_rejects_bad_upscale(env):
    db, out = env
    bid, ids = _batch(db)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"up": 2, "upSteps": 1}), bid))
    sched = core.Scheduler()
    r = sched.run_batch(bid)
    assert r["ok"] is False and "二阶段" in r["error"]


# ---------------------------------------------------------------- 10 工作流校验
def test_workflow_apply_blocks_when_list_unavailable(env, monkeypatch):
    """拿不到模型列表 ≠ 合法：默认拒绝，显式 allowUnverified 才存草稿。"""
    from fastapi.testclient import TestClient
    db, out = env
    bid, ids = _batch(db)
    monkeypatch.setattr(core, "comfy_models", lambda *a, **k: [])
    monkeypatch.setattr(core, "lora_lib", lambda force=False: [])
    c = TestClient(app_mod.app)
    r = c.post("/api/workflow/apply", json={"params": {"unet": "任意.safetensors"}, "scope": "global"})
    assert r.status_code == 409, "列表为空时不得判定模型合法"
    assert "无法校验" in r.text
    r2 = c.post("/api/workflow/apply", json={"params": {"unet": "任意.safetensors"},
                                             "scope": "global", "allowUnverified": True})
    assert r2.status_code == 200 and r2.json()["unverified"]


def test_workflow_apply_blocks_missing_model(env, monkeypatch):
    from fastapi.testclient import TestClient
    db, out = env
    bid, ids = _batch(db)
    monkeypatch.setattr(core, "comfy_models", lambda *a, **k: ["only_this.safetensors"])
    monkeypatch.setattr(core, "lora_lib", lambda force=False: ["only_this.safetensors"])
    c = TestClient(app_mod.app)
    r = c.post("/api/workflow/apply", json={"params": {"unet": "nope.safetensors"}, "scope": "global"})
    assert r.status_code == 409 and "nope.safetensors" in r.text


def test_workflow_apply_transactional(env, monkeypatch):
    """缺失模型时一个字段都不能写入。"""
    from fastapi.testclient import TestClient
    db, out = env
    bid, ids = _batch(db)
    db.set_settings({"steps": 8, "cfg": 1.0})
    monkeypatch.setattr(core, "comfy_models", lambda *a, **k: ["ok.safetensors"])
    monkeypatch.setattr(core, "lora_lib", lambda force=False: ["ok.safetensors"])
    c = TestClient(app_mod.app)
    r = c.post("/api/workflow/apply", json={
        "params": {"unet": "nope.safetensors", "steps": 20, "cfg": 3.5}, "scope": "global"})
    assert r.status_code == 409
    st = db.get_settings()
    assert st["steps"] == 8 and st["cfg"] == 1.0, "失败时不得部分写入"


def test_workflow_parse_maps_scale_to_up(tmp_path):
    """解析出的放大倍率必须落到 up，而不是 pxScale。"""
    import workflow
    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "u.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "c.safetensors", "type": "krea2"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "a girl"}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 576, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["4", 0],
                                                   "negative": ["5", 0], "latent_image": ["6", 0],
                                                   "seed": 1, "steps": 8, "cfg": 1.0,
                                                   "sampler_name": "euler", "scheduler": "simple",
                                                   "denoise": 1.0}},
        "12": {"class_type": "LatentUpscaleBy", "inputs": {"samples": ["7", 0],
                                                          "upscale_method": "nearest-exact",
                                                          "scale_by": 1.875}},
        "13": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["4", 0],
                                                    "negative": ["5", 0], "latent_image": ["12", 0],
                                                    "seed": 2, "steps": 8, "cfg": 1.0,
                                                    "sampler_name": "euler", "scheduler": "simple",
                                                    "denoise": 0.42}},
        "8": {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["13", 0], "vae": ["3", 0],
                                                         "tile_size": 512, "overlap": 64}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
    }
    r = workflow.parse_workflow(wf)
    assert abs(r["params"]["up"] - 1.875) < 1e-6
    assert r["params"].get("bw") == 1024 and r["params"].get("bh") == 576
    assert r["stage2"]["upSteps"] == 8
    assert abs(r["stage2"]["upDen"] - 0.42) < 1e-6


# ---------------------------------------------------------------- 11 即时生成作用域
def test_compose_freezes_immediately(env, monkeypatch):
    from fastapi.testclient import TestClient
    db, out = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"steps": 4, "cfg": 1.0}), bid))
    c = TestClient(app_mod.app)
    r = c.post("/api/compose", json={"batch": bid, "prompt": "hello world", "count": 2, "start": False})
    assert r.status_code == 200
    body = r.json()
    assert body["frozen"] == 2, "建任务后必须立即冻结"
    for tid in body["tasks"]:
        raw = db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"]
        snap = json.loads(raw)
        assert snap.get("workflow"), "快照必须含真实工作流"
        assert snap["steps"] == 4


def test_compose_rejects_missing_batch(env):
    from fastapi.testclient import TestClient
    db, out = env
    c = TestClient(app_mod.app)
    r = c.post("/api/compose", json={"batch": 99999, "prompt": "x"})
    assert r.status_code == 404


def test_compose_scope_task_writes_task_overrides(env, monkeypatch):
    from fastapi.testclient import TestClient
    db, out = env
    bid, ids = _batch(db, 2)
    db.set_settings({"steps": 12})
    c = TestClient(app_mod.app)
    r = c.post("/api/compose", json={"batch": bid, "prompt": "p", "count": 1,
                                     "start": False, "scope": "task", "taskIds": [ids[1]]})
    assert r.status_code == 200
    ov = db.q("SELECT overrides FROM tasks WHERE id=?", (ids[1],), one=True)["overrides"]
    assert ov and json.loads(ov).get("steps") == 12
    assert not db.q("SELECT overrides FROM tasks WHERE id=?", (ids[0],), one=True)["overrides"]
