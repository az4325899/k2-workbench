# -*- coding: utf-8 -*-
"""RC1.3 收尾回归：作品数量上限 / 预设真实组合 / 复用作用域 / 切换派发范围"""
import json
import os
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """真实 DB + 真实输出目录；ComfyUI 调用全部打桩。"""
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    db.set_settings({"outDir": str(out)})
    monkeypatch.setattr(core, "lora_lib", lambda: ["A.safetensors", "B.safetensors"])
    monkeypatch.setattr(app_mod, "lora_lib", lambda: ["A.safetensors", "B.safetensors"])
    monkeypatch.setattr(core, "comfy_models", lambda *a, **k: ["u.safetensors"])
    return db, out


def _mk_image(db, out, bid, tid, w=832, h=1216, rating=0, fav=0, loras=None, prompt="a girl"):
    p = Path(out) / f"img_{db.q('SELECT COUNT(*) n FROM images', one=True)['n']}.png"
    Image.new("RGB", (8, 8), (10, 20, 30)).save(p)
    snap = {"unet": "u.safetensors", "steps": 4, "cfg": 1.0, "ratio": "2:3",
            "loras": loras or [{"name": "A.safetensors", "weight": 0.7, "clipWeight": 0.2}],
            "rawPrompt": prompt, "finalPrompt": prompt}
    return db.x(
        "INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
        "snapshot,meta_ok,rating,fav,ratio,aspect,created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, bid, str(p), str(p), w, h, 12345,
         json.dumps(loras or [{"name": "A.safetensors", "weight": 0.7, "clipWeight": 0.2}], ensure_ascii=False),
         1.0, prompt, "bad", json.dumps(snap, ensure_ascii=False), 1,
         rating, fav, "2:3", round(w / h, 5), 0))


# ---------------------------------------------------------------- 作品数量上限
def test_images_query_is_sql_filtered_not_truncated(env):
    """超过 2000 张作品时，筛选/排序/分页必须覆盖全部数据，不存在隐藏上限。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'big',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)",
               (bid,))
    # 2100 张：其中 5 星 3 张、收藏 2 张、LoRA B 4 张
    rows = []
    for i in range(2100):
        rating = 5 if i < 3 else 0
        fav = 1 if 3 <= i < 5 else 0
        lor = [{"name": "B.safetensors", "weight": 0.5}] if 5 <= i < 9 else \
              [{"name": "A.safetensors", "weight": 0.7}]
        rows.append((tid, bid, f"{out}/b{i}.png", f"{out}/b{i}.png", 832, 1216, i,
                     json.dumps(lor, ensure_ascii=False), 1.0, f"prompt {i}", "bad",
                     json.dumps({"ratio": "2:3"}, ensure_ascii=False), 1, rating, fav,
                     "2:3", round(832 / 1216, 5), i))
    db.many("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
            "snapshot,meta_ok,rating,fav,ratio,aspect,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)

    r = app_mod.images(0, scope="all", limit=10, offset=0)
    assert r["total"] == 2100, "总数被截断"
    assert r["has_more"] == 1
    assert len(r["items"]) == 10

    # 高星作品能查到（原来 LIMIT 1000 后筛选，永远查不到 id 靠后的高星图）
    top = app_mod.images(0, scope="all", rating=5, limit=50)
    assert top["total"] == 3
    assert all(x["rating"] == 5 for x in top["items"])

    # 收藏、LoRA、比例、搜索同样覆盖全量
    assert app_mod.images(0, scope="fav", limit=50)["total"] == 2
    assert app_mod.images(0, scope="all", lora="B.safetensors", limit=50)["total"] == 4
    assert app_mod.images(0, scope="all", ratio="2:3", limit=50)["total"] == 2100
    assert app_mod.images(0, scope="all", q="prompt 2099", limit=50)["total"] == 1

    # 未评级筛选
    assert app_mod.images(0, scope="all", unrated=1, limit=50)["total"] == 2097

    # 分页能翻到尾部
    tail = app_mod.images(0, scope="all", limit=100, offset=2100)
    assert tail["items"] == [] and tail["has_more"] == 0


def test_images_batch_scope_only_that_batch(env):
    db, out = env
    b1 = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'a',0,0)")
    b2 = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    t1 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (b1,))
    t2 = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (b2,))
    _mk_image(db, out, b1, t1)
    _mk_image(db, out, b2, t2)
    assert app_mod.images(b1, scope="batch", limit=50)["total"] == 1
    assert app_mod.images(b2, scope="batch", limit=50)["total"] == 1
    assert app_mod.images(0, scope="all", limit=50)["total"] == 2


# ---------------------------------------------------------------- 预设真实组合
def test_save_preset_keeps_real_lora_combo(env):
    """保存预设必须写入真实 LoRA 组合与参数，不能只存名字。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (bid,))
    iid = _mk_image(db, out, bid, tid, loras=[{"name": "B.safetensors", "weight": 0.42, "clipWeight": 0.1}])
    d = app_mod.image_detail(iid)
    real = [{"name": l["name"], "weight": l["weight"], "clipWeight": l.get("clipWeight", 0)}
            for l in d["loras"]]

    app_mod.combo_save({"name": "P1", "loras": real, "params": {"steps": 6, "cfg": 1.2}, "kind": "full"})
    items = db.get_settings().get("loraCombos")
    c = next(x for x in items if x["name"] == "P1")
    assert c["loras"][0]["name"] == "B.safetensors"
    assert abs(c["loras"][0]["weight"] - 0.42) < 1e-6
    assert c["params"]["steps"] == 6
    assert c["kind"] == "full"


def test_combo_apply_full_preset_to_batch(env):
    """完整配置预设可按作用域应用（全局 / 批次）。"""
    db, out = env
    app_mod.combo_save({"name": "P2", "loras": [{"name": "A.safetensors", "weight": 0.9, "clipWeight": 0}],
                        "params": {"steps": 9, "cfg": 1.3, "sampler": "dpmpp_2m"}, "kind": "full"})
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    r = app_mod.combo_apply({"name": "P2", "scope": "batch", "batch": bid})
    assert r["layer"] == "batch"
    ov = json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])
    assert ov["steps"] == 9 and ov["cfg"] == 1.3
    assert ov["loraFixed"][0]["name"] == "A.safetensors"
    assert db.get_settings().get("steps") != 9, "应用批次预设不得污染全局"


# ---------------------------------------------------------------- 参数复用作用域
def test_reuse_writes_to_target_batch_not_deleted_origin(env):
    """复用必须写到调用方指定的目标批次；原批次已删时不能静默写坏。"""
    db, out = env
    b1 = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b1',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (b1,))
    iid = _mk_image(db, out, b1, tid)
    b2 = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b2',0,0)")

    r = app_mod.image_reuse({"id": iid, "scope": "batch", "batch": b2})
    assert r["layer"] == "batch" and r["batch"] == b2
    ov = json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (b2,), one=True)["overrides"])
    assert ov["steps"] == 4
    # 原批次不受影响
    assert not db.q("SELECT overrides FROM batches WHERE id=?", (b1,), one=True)["overrides"]

    # 目标批次不存在 → 明确报错，不静默写全局
    with pytest.raises(app_mod.HTTPException):
        app_mod.image_reuse({"id": iid, "scope": "batch", "batch": 999999})


def test_reuse_uses_actual_random_lora_combo(env):
    """随机 LoRA 作品复用时必须用实际抽取到的组合，而不是原始随机配置。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (bid,))
    iid = _mk_image(db, out, bid, tid,
                    loras=[{"name": "B.safetensors", "weight": 0.33, "clipWeight": 0.11}])
    r = app_mod.image_reuse({"id": iid, "scope": "global"})
    fixed = r["applied"]["loraFixed"]
    assert fixed[0]["name"] == "B.safetensors"
    assert abs(fixed[0]["weight"] - 0.33) < 1e-6
    assert r["applied"]["loraMode"] == "fixed"
    # 二阶段与模型参数一并保留
    assert r["applied"].get("ratio") == "2:3"


def test_reuse_does_not_double_inject_trigger(env):
    """复用时带回原始提示词（不含触发词），避免二次注入。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','completed',0)", (bid,))
    iid = _mk_image(db, out, bid, tid, prompt="a girl")
    r = app_mod.image_reuse({"id": iid, "scope": "global"})
    assert r["applied"]["_rawPrompt"] == "a girl"


# ---------------------------------------------------------------- 切换派发范围
def test_switch_scope_limits_dispatch_to_selected(env):
    """运行中切换范围：当前任务完成后只跑选中的任务。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    ids = []
    for i in range(3):
        ids.append(db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,?,'t','p','pending',0)",
                        (bid, i)))
    sch = core.Scheduler()
    # 模拟运行中
    sch.mode = "running"
    sch.thread = _FakeThread()
    r = sch.switch_scope([ids[1]])
    assert r["ok"] and r["switching"] == [ids[1]]
    assert sch.scope_ids == [ids[1]]
    assert sch.switch_to == [ids[1]]
    st = sch.stats(bid)
    assert st["switch_pending"] is True


class _FakeThread:
    def is_alive(self):
        return True


def test_run_batch_switch_mode_returns_switching(env):
    """运行中用 switch 模式提交 → 返回 switching，不被拒绝。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'t','p','pending',0)", (bid,))
    sch = core.Scheduler()
    sch.mode = "running"
    sch.thread = _FakeThread()
    r = sch.run_batch(bid, [tid], "switch")
    assert r["ok"] and r.get("switching") == [tid]


# ---------------------------------------------------------------- 旧功能补回：锐化 / 断点续跑
def test_sharpen_writes_variant_and_keeps_original(env, monkeypatch):
    """锐化必须写独立变体，原图字节与元数据保持不变。"""
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    db, out = env
    p = Path(out) / "s.png"
    im = Image.new("RGB", (32, 32))
    for x in range(32):
        v = 60 + x * 4
        im.paste((v, v, v), (x, 0, x + 1, 32))
    info = PngInfo()
    info.add_itxt("krea_studio", '{"krea_studio":{"task_id":7}}')
    info.add_itxt("prompt", '{"1":{"class_type":"KSampler"}}')
    im.save(p, pnginfo=info)
    orig_bytes = p.read_bytes()
    orig_pixels = list(Image.open(p).convert("RGB").getdata())

    variant = core.sharpen_image(str(p), 60)
    assert variant and Path(variant).exists(), "应生成独立变体"
    assert p.read_bytes() == orig_bytes, "原图字节必须不变"
    assert list(Image.open(p).convert("RGB").getdata()) == orig_pixels, "原图像素必须不变"
    assert list(Image.open(variant).convert("RGB").getdata()) != orig_pixels, "变体应被锐化"
    # 变体保留原始元数据
    with Image.open(variant) as im2:
        txt = dict(getattr(im2, "text", {}) or {})
    assert "krea_studio" in txt and "prompt" in txt, "变体必须保留原元数据"
    # 0 = 关闭
    assert core.sharpen_image(str(p), 0) == ""


def test_skip_existing_requires_evidence(env):
    """断点续跑：仅同名文件不算已出图；必须参数一致才算。"""
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'abc','p','pending',0)",
               (bid,))
    db.x("UPDATE tasks SET cfg_hash='H1' WHERE id=?", (tid,))
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.already_rendered(row, str(out)) is False

    # 同名但无元数据 → 不能认定已出图
    p = out / "001_abc_99.png"
    Image.new("RGB", (8, 8)).save(p)
    ev = core.rendered_evidence(row, str(out))
    assert ev["ok"] is False and "无元数据" in ev["reason"]

    # 元数据参数不同 → 不跳过
    info = PngInfo()
    info.add_itxt("krea_studio", '{"krea_studio":{"cfg_hash":"OTHER"}}')
    Image.new("RGB", (8, 8)).save(p, pnginfo=info)
    ev = core.rendered_evidence(row, str(out))
    assert ev["ok"] is False and "参数不同" in ev["reason"]

    # 元数据参数一致 → 跳过
    info2 = PngInfo()
    info2.add_itxt("krea_studio", '{"krea_studio":{"cfg_hash":"H1"}}')
    Image.new("RGB", (8, 8)).save(p, pnginfo=info2)
    assert core.already_rendered(row, str(out)) is True


def test_skip_existing_uses_db_record_not_filename(env):
    """DB 里有同 task + 同 cfg_hash 的有效作品 → 跳过；cfg_hash 不同 → 不跳过。"""
    db, out = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(?,0,'abc','p','pending',0)",
               (bid,))
    db.x("UPDATE tasks SET cfg_hash='HX' WHERE id=?", (tid,))
    iid = _mk_image(db, out, bid, tid)
    real = db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"]
    db.x("UPDATE images SET cfg_hash='HX' WHERE id=?", (iid,))
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert core.already_rendered(row, str(out)) is True
    db.x("UPDATE images SET cfg_hash='HY' WHERE id=?", (iid,))
    assert core.already_rendered(row, str(out)) is False, "参数不同不得跳过"
    assert Path(real).exists()


def test_skip_existing_default_off(env):
    """证据链修复前默认关闭（审查要求）。"""
    db, out = env
    st = db.get_settings()
    assert st.get("skipExisting") is False


def test_outputs_list_endpoint(env):
    """断点续跑：输出目录列表接口返回已有成图。"""
    from fastapi.testclient import TestClient
    db, out = env
    (out / "002_x_1.png").write_bytes(b"x")
    (out / "_thumbs").mkdir(exist_ok=True)
    (out / "_thumbs" / "j.jpg").write_bytes(b"x")
    c = TestClient(app_mod.app)
    r = c.post("/api/outputs/list", json={"outdir": str(out)})
    assert r.status_code == 200
    files = r.json()["files"]
    assert "002_x_1.png" in files
    assert not any(f.startswith("_") for f in files), "下划线开头的（缩略图目录等）应排除"


def test_gen_log_endpoint(env):
    """生成日志接口：读输出目录的 _studio_log.jsonl。"""
    from fastapi.testclient import TestClient
    db, out = env
    db.set_settings({"outDir": str(out)})
    (out / "_studio_log.jsonl").write_text(
        '{"ts": 1, "msg": "hello"}\n{"ts": 2, "msg": "world"}\n', encoding="utf-8")
    c = TestClient(app_mod.app)
    r = c.get("/api/log")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2 and items[0]["msg"] == "hello"
