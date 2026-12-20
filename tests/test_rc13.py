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
    monkeypatch.setattr(app_mod, "TRASH_DIR", str(out / "_trash"))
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


def test_rating_and_like_archive_original_png(env):
    from fastapi.testclient import TestClient
    from PIL.PngImagePlugin import PngInfo

    db, out = env
    _, _, iid = _seed_image(db, out)
    source = Path(db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"])
    meta = PngInfo()
    meta.add_itxt("workflow", '{"nodes":[{"type":"KSampler"}]}')
    Image.new("RGB", (64, 64), (12, 34, 56)).save(source, pnginfo=meta)
    original = source.read_bytes()
    client = TestClient(app_mod.app)
    patch = {"id": iid, "rating": 4, "fav": True}
    res = client.post("/api/image/rate", json=patch).json()
    root = out / "作品分类"
    assert res["archive"]["copied"] == 2
    four, liked = next((root / "4星").glob("*.png")), next((root / "喜欢").glob("*.png"))
    assert four.read_bytes() == liked.read_bytes() == original
    assert client.post("/api/image/rate", json=patch).json()["archive"]["copied"] == 0
    unrelated = four.parent / "manual.png"
    unrelated.write_bytes(original)
    result = client.post("/api/images/rate", json={"ids": [iid, iid], "rating": 5}).json()
    assert (result["count"], result["archive"]["copied"], result["archive"]["removed"]) == (1, 1, 1)
    assert not four.exists() and liked.exists() and unrelated.read_bytes() == original
    five = next((root / "5星").glob("*.png"))
    result = client.post("/api/image/rate", json={"id": iid, "fav": False}).json()
    assert result["archive"]["removed"] == 1 and not liked.exists()
    assert five.read_bytes() == original
    client.post("/api/images/rate", json={"ids": [iid], "rating": 0})
    assert not five.exists() and source.read_bytes() == original


def test_review_backfill_and_retry_preserve_history(env):
    from fastapi.testclient import TestClient

    db, out = env
    _, _, first = _seed_image(db, out)
    _, _, second = _seed_image(db, out)
    first_source = db.q("SELECT path FROM images WHERE id=?", (first,), one=True)["path"]
    second_source = db.q("SELECT path FROM images WHERE id=?", (second,), one=True)["path"]
    db.x("UPDATE images SET rating=2, fav=1 WHERE id=?", (first,))
    db.x("UPDATE images SET path=? WHERE id=?", (str(out / "missing.png"), second))
    client = TestClient(app_mod.app)
    result = client.post("/api/image/rate", json={"id": second, "rating": 2}).json()
    assert result["image"]["rating"] == 2 and result["archive"]["failed"] == 1
    db.x("UPDATE images SET path=? WHERE id=?", (second_source, second))
    root = out / "作品分类"
    result = client.post("/api/images/review-folders").json()
    assert result["count"] == 2 and result["archive"]["copied"] == 3 and not result["archive"]["failed"]
    rated = list((root / "2星").glob("*.png"))
    assert len(rated) == 2
    original = Path(first_source).read_bytes()
    liked = next((root / "喜欢").glob("*.png"))
    assert liked.read_bytes() == original
    assert client.post("/api/images/review-folders").json()["archive"]["copied"] == 0
    liked.write_bytes(b"edited externally")
    result = client.post("/api/image/rate", json={"id": first, "fav": False}).json()
    assert result["archive"]["failed"] == 1 and result["image"]["fav"] == 0
    assert liked.read_bytes() == b"edited externally" and Path(first_source).read_bytes() == original


def test_review_location_targets_the_marked_copy(env, monkeypatch):
    from fastapi.testclient import TestClient

    db, out = env
    _, _, iid = _seed_image(db, out)
    source = Path(db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"])
    db.x("UPDATE images SET rating=5,fav=1 WHERE id=?", (iid,))
    opens = []
    monkeypatch.setattr(app_mod, "open_path", lambda body: opens.append(body) or app_mod.ok())
    client = TestClient(app_mod.app)
    for group, category in [("rating", "5星"), ("fav", "喜欢"), ("rating", "5星")]:
        response = client.post("/api/images/review-location", json={"id": iid, "group": group})
        assert response.status_code == 200
        assert Path(opens[-1]["path"]) == out / "作品分类" / category
        copy = Path(opens[-1]["selectFile"])
        assert copy.parent == Path(opens[-1]["path"]) and copy != source
        assert copy.read_bytes() == source.read_bytes()
    assert opens[0] == opens[2]
    db.x("UPDATE images SET fav=0 WHERE id=?", (iid,))
    assert client.post("/api/images/review-location", json={"id": iid, "group": "fav"}).status_code == 409
    assert len(opens) == 3


def test_open_file_location_opens_folder_and_selects_image(env, monkeypatch):
    from fastapi.testclient import TestClient

    _, out = env
    folder = out / "作品 目录,测试"
    folder.mkdir()
    image = folder / "原图 01.png"
    Image.new("RGB", (4, 4)).save(image)
    opened = []
    commands = []
    monkeypatch.setattr(app_mod.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda command, **_: commands.append(command))
    client = TestClient(app_mod.app)

    assert client.post("/api/open", json={"path": str(folder), "selectFile": str(image)}).status_code == 200
    if os.name == "nt":
        assert commands[0].endswith(f' /select,"{image.resolve()}"')
        assert not opened
    else:
        assert opened == [str(folder.resolve())]
    assert client.post("/api/open", json={"path": str(out), "selectFile": str(image)}).status_code == 400
    assert client.post("/api/open", json={"path": str(folder), "selectFile": str(folder / "missing.png")}).status_code == 200
    assert opened[-1] == str(folder.resolve())
    assert client.post("/api/open", json={"path": str(image)}).status_code == 200
    assert opened[-1] == str(image.resolve())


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
    trash_id = app_mod.trash_list()["items"][0]["id"]
    assert app_mod.image_restore({"ids": [trash_id]})["restored"] == 1
    assert Path(path).exists()
    image = db.q("SELECT * FROM images WHERE id=?", (iid,), one=True)
    assert (image["batch_id"], image["src_batch_id"], image["src_batch_name"]) == (0, bid, "b")
    assert image["seed"] == 12345


def test_gallery_batch_groups_filter_before_paging_and_preserve_works(env):
    from fastapi.testclient import TestClient

    db, out = env
    a, _, first = _seed_image(db, out)
    b, _, second = _seed_image(db, out)
    other, _, third = _seed_image(db, out)
    db.x("UPDATE images SET ratio='1:1'")
    db.x("UPDATE batches SET archived=1 WHERE id=?", (b,))
    originals = db.q("SELECT id, task_id, batch_id, path, snapshot FROM images ORDER BY id")
    client = TestClient(app_mod.app)
    url = "/api/batch/group"
    result = client.post(url, json={"action": "create", "name": " EVA ", "ids": [a, b, a]}).json()
    project = result["project"]
    assert result["count"] == 2 and project != 1
    catalog = client.get("/api/batches").json()
    assert any(g["id"] == project and g["name"] == "EVA" for g in catalog["projects"])
    assert {r["id"] for r in catalog["batches"] if r["project_id"] == project} == {a, b}
    params = {"project": project, "scope": "all", "compact": 2, "limit": 1}
    page = client.get("/api/images", params=params).json()
    assert page["total"] == 2 and page["items"][0]["id"] == second
    assert client.get("/api/images", params={**params, "offset": 1}).json()["items"][0]["id"] == first
    assert client.get("/api/images", params={**params, "q": f"#{third}"}).json()["total"] == 0
    assert client.get("/api/images", params={"project": 1}).json()["total"] == 1
    facets = client.get("/api/gallery/facets", params={"project": project}).json()
    assert facets["ratios"] == [{"v": "1:1", "n": 2}]
    assert client.post(url, json={"action": "move", "project": project, "ids": [other]}).json()["count"] == 1
    assert client.post(url, json={"action": "move", "project": 1, "ids": [a]}).json()["count"] == 1
    assert client.post(url, json={"action": "rename", "project": project, "name": "EVA 2"}).is_success
    assert db.q("SELECT name FROM projects WHERE id=?", (project,), one=True)["name"] == "EVA 2"
    assert client.post(url, json={"action": "dissolve", "project": project}).json()["count"] == 2
    assert all(r["project_id"] == 1 for r in db.q("SELECT project_id FROM batches"))
    assert db.q("SELECT id, task_id, batch_id, path, snapshot FROM images ORDER BY id") == originals
    assert all(Path(row["path"]).exists() for row in originals)


def test_batch_group_rejects_duplicates_and_rolls_back_stale_selection(env):
    from fastapi.testclient import TestClient

    db, out = env
    batch, _, _ = _seed_image(db, out)
    client = TestClient(app_mod.app)
    url = "/api/batch/group"
    create = {"action": "create", "name": "EVA"}
    assert client.post(url, json={**create, "ids": [batch, batch + 1]}).status_code == 409
    assert len(db.q("SELECT * FROM projects")) == 1
    project = client.post(url, json=create).json()["project"]
    assert client.post(url, json={**create, "name": " eva "}).status_code == 409
    move = {"action": "move", "project": project, "ids": [batch, batch + 1]}
    assert client.post(url, json=move).status_code == 409
    assert db.q("SELECT project_id FROM batches", one=True)["project_id"] == 1
    assert client.post(url, json={"action": "dissolve", "project": 1}).status_code == 400
    assert client.post(url, json={"action": "rename", "project": 1, "name": "X"}).status_code == 400


def test_batch_delete_preview_counts_all_works_and_rechecks_active_tasks(env):
    from fastapi.testclient import TestClient

    db, out = env
    first, first_task, _ = _seed_image(db, out)
    second, second_task, _ = _seed_image(db, out)
    db.many("INSERT INTO images(batch_id, task_id) VALUES(?,?)", [(first, first_task)] * 205)
    client = TestClient(app_mod.app)
    result = client.post("/api/batch/delete_preview", json={"ids": [first, second, first]}).json()
    assert result["totals"] == {"tasks": 2, "images": 207, "active": 0, "blocked": 0}
    assert [item["images"] for item in result["items"]] == [206, 1]
    db.x("UPDATE tasks SET status='saving' WHERE id=?", (second_task,))
    result = client.post("/api/batch/delete_preview", json={"ids": [first, second]}).json()
    assert result["totals"]["blocked"] == 1 and result["items"][1]["active"] == 1
    result = client.post("/api/batch/delete_bulk", json={"ids": [first, second]}).json()
    assert result["deleted"] == [first] and result["blocked"][0]["id"] == second
    assert result["items"][0]["keptFiles"] == 206


def test_batch_trash_retains_failed_work_and_shared_file(env, monkeypatch):
    db, out = env
    target, task, image = _seed_image(db, out)
    other, other_task, other_image = _seed_image(db, out)
    main_path = out / f"{task}.png"
    thumb = out / "thumb.png"
    thumb.write_bytes(b"thumbnail")
    db.x("UPDATE images SET thumb=? WHERE id=?", (str(thumb), image))
    shared_path = out / f"{other_task}.png"
    shared_image = db.x("INSERT INTO images(batch_id, task_id, path) VALUES(?,?,?)", (target, task, str(shared_path)))
    original_move = app_mod.shutil.move

    def fail_thumb(src, dst):
        if Path(src) == thumb:
            raise PermissionError("模拟缩略图被占用")
        return original_move(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(app_mod.shutil, "move", fail_thumb)
        result = app_mod.del_batches_bulk({"ids": [target], "mode": "files"})
    assert result["deleted"] == [] and result["blocked"][0]["id"] == target
    assert result["items"][0]["trashed"] == 1
    assert result["items"][0]["failed"] == [{"id": image, "file": str(thumb), "error": "模拟缩略图被占用"}]
    assert main_path.exists() and thumb.exists() and shared_path.exists()
    assert db.q("SELECT batch_id FROM images WHERE id=?", (image,), one=True)["batch_id"] == target
    assert db.q("SELECT id FROM tasks WHERE id=?", (task,), one=True)
    assert db.q("SELECT id FROM images WHERE id=?", (other_image,), one=True)
    assert not db.q("SELECT id FROM images WHERE id=?", (shared_image,), one=True)

    result = app_mod.del_batches_bulk({"ids": [target], "mode": "files"})
    assert result["deleted"] == [target]
    trash = app_mod.trash_list()["items"]
    assert len(trash) == 2 and shared_path.exists()
    assert app_mod.image_restore({"ids": [item["id"] for item in trash]})["restored"] == 2
    assert main_path.exists() and thumb.exists() and shared_path.exists()
    assert db.q("SELECT batch_id FROM images WHERE id=?", (shared_image,), one=True)["batch_id"] == 0


def test_set_param_writes_effective_layer(env):
    """全局作用域只写全局默认；批次覆盖只能由批次作用域改，不能被静默改写。"""
    db, out = env
    bid, tid, iid = _seed_image(db, out)
    r = app_mod.set_param({"key": "sampler", "value": "dpmpp_2m", "scope": "global", "batch": bid})
    assert r["layer"] == "global" and r["effective"] == "dpmpp_2m"
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"sampler": "er_sde"}), bid))
    r2 = app_mod.set_param({"key": "sampler", "value": "heun", "scope": "global", "batch": bid})
    assert r2["layer"] == "global" and r2["effective"] == "heun"
    assert db.get_settings()["sampler"] == "heun"
    assert json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])["sampler"] == "er_sde"
    r3 = app_mod.set_param({"key": "sampler", "value": "dpmpp_3m", "scope": "batch", "batch": bid})
    assert r3["layer"] == "batch" and r3["effective"] == "dpmpp_3m"
    assert json.loads(db.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)["overrides"])["sampler"] == "dpmpp_3m"


@pytest.mark.parametrize("edge,second_pass,ratio,native_edge,expected", [
    (1024, False, "2:3", None, (680, 1024)),
    (1440, False, "2:3", None, (960, 1440)),
    (1440, False, "4:3", None, (1440, 1080)),
    (1920, False, "2:3", None, (1280, 1920)),
    (1920, False, "16:9", None, (1920, 1080)),
    (1920, True, "16:9", 1280, (1920, 1080)),
    (3072, False, "2:3", None, (2048, 3072)),
    (3072, True, "16:9", 1280, (3072, 1728)),
])
def test_fixed_import_size_reaches_frozen_workflow(env, edge, second_pass, ratio, native_edge, expected):
    from fastapi.testclient import TestClient

    db, _ = env
    db.set_settings({"loraMode": "none", "outW": 1536, "outH": 1536})
    bid = app_mod.new_batch({"name": "fixed size"})["id"]
    response = TestClient(app_mod.app).post("/api/import", json={
        "batch": bid, "text": "001 · test\nPOSITIVE PROMPT\nphoto\n", "outputEdge": edge,
        "secondPass": second_pass, "ratioMode": ratio, "nativeEdge": native_edge,
    })
    assert response.status_code == 200, response.text
    assert response.json()["added"] == 1
    assert core.freeze_batch(bid) == {"frozen": 0, "skipped": 1}
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE batch_id=?", (bid,), one=True)["snapshot"])
    assert (snap["fw"], snap["fh"]) == expected
    graph = snap["workflow"]
    assert sum(node["class_type"] == "KSampler" for node in graph.values()) == 1 + second_pass
    if second_pass:
        assert (snap["bw"], snap["bh"]) == (1280, 720)
        assert graph["12"]["class_type"] == "LatentUpscale"
    target = graph["12" if second_pass else "6"]["inputs"]
    assert (target["width"], target["height"]) == expected


def test_favorite_refine_uses_original_graph_and_seed_without_duplicate_tasks(env, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    db, out = env
    monkeypatch.setattr(core, "COMFY_ROOT", str(tmp_path / "comfy"))
    bid, _, iid = _seed_image(db, out)
    _, _, bad_id = _seed_image(db, out)
    path = Path(db.q("SELECT path FROM images WHERE id=?", (iid,), one=True)["path"])
    Image.new("RGB", (960, 1440), (15, 50, 80)).save(path)
    original = path.read_bytes()
    loras = [{"name": "A.safetensors", "weight": 0.61, "clipWeight": -0.15}]
    snap = {"unet": "original.safetensors", "clip": "text.safetensors", "vae": "image.safetensors",
            "loras": loras, "ratio": "2:3", "cfg": 2.25, "steps": 8, "denoise": 1.0,
            "sampler": "er_sde", "scheduler": "simple", "finalPrompt": "cinematic sea", "negative": "blur"}
    snap["workflow"] = core.build_workflow(snap, "cinematic sea", "blur", 0, 960, 1440, 960, 1440, loras, "old")
    db.x("UPDATE images SET fav=1,seed=0,w=960,h=1440,snapshot=? WHERE id=?", (json.dumps(snap), iid))
    db.x("UPDATE images SET fav=1 WHERE id=?", (bad_id,))
    client = TestClient(app_mod.app)
    request = {"batch": bid, "ids": [iid, iid, bad_id], "edge": 2160}
    result = client.post("/api/images/refine-favorites", json=request).json()
    assert len(result["tasks"]) == 1 and [item["id"] for item in result["skipped"]] == [bad_id]
    tid = result["tasks"][0]
    row = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    assert (row["seed"], row["ratio"], row["w"], row["h"], row["status"]) == (0, "2:3", 1440, 2160, "pending")
    refined = json.loads(row["snapshot"])
    assert refined["loras"] == loras and refined["finalPrompt"] == snap["finalPrompt"]
    old, graph = snap["workflow"], refined["workflow"]
    for key in ("1", "2", "3", "4", "5", "30"):
        assert graph[key] == old[key]
    assert not any(node["class_type"] == "EmptyLatentImage" for node in graph.values())
    samp = [node["inputs"] for node in graph.values() if node["class_type"] == "KSampler"]
    assert len(samp) == 1
    # 步数沿用目标批次设置（本用例 8 步），不再是写死的 16
    assert samp[0] == {**old["7"]["inputs"], "latent_image": samp[0]["latent_image"], "steps": 8, "denoise": 0.25}
    load = next(node["inputs"]["image"] for node in graph.values() if node["class_type"] == "LoadImage")
    assert (tmp_path / "comfy" / "input" / load).read_bytes() == original == path.read_bytes()
    assert client.post("/api/images/refine-favorites", json=request).json()["existing"] == [tid]

    # 显式传步数/强度时以传入值为准（同一张图、不同参数 → 新任务而不是命中已有）
    explicit = client.post("/api/images/refine-favorites",
                           json={**request, "steps": 16, "denoise": 0.4}).json()
    assert len(explicit["tasks"]) == 1, explicit
    node = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (explicit["tasks"][0],), one=True)["snapshot"])
    explicit_sampler = [n["inputs"] for n in node["workflow"].values() if n["class_type"] == "KSampler"][0]
    assert (explicit_sampler["steps"], explicit_sampler["denoise"]) == (16, 0.4)
    ultra = client.post("/api/images/refine-favorites", json={**request, "edge": 3840}).json()
    assert len(ultra["tasks"]) == 1 and ultra["tasks"][0] != tid
    task_4k = db.q("SELECT seed,ratio,w,h,snapshot FROM tasks WHERE id=?", (ultra["tasks"][0],), one=True)
    assert (task_4k["seed"], task_4k["ratio"], task_4k["w"], task_4k["h"]) == (0, "2:3", 2560, 3840)
    graph_4k = json.loads(task_4k["snapshot"])["workflow"]
    scaler = next(node["inputs"] for node in graph_4k.values() if node["class_type"] == "ImageScale")
    assert (scaler["width"], scaler["height"]) == (2560, 3840)
    assert client.post("/api/tasks/refreeze", json={"ids": [tid]}).status_code == 409
    assert core.freeze_batch(bid, [tid]) == {"frozen": 0, "skipped": 1}
    assert db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"] == row["snapshot"]


def test_compose_honors_fixed_seed_and_disabled_negative(env):
    from fastapi.testclient import TestClient

    db, _ = env
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'compose',0,0)")
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"steps": 12, "cfg": 1.7}), bid))
    db.set_settings({"loraMode": "none"})
    client = TestClient(app_mod.app)
    body = {"batch": bid, "prompt": "wide sea", "neg": "blurry", "count": 2,
            "start": False, "seed": 12345, "negDisabled": True}
    r = client.post("/api/compose", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 2
    rows = db.q("SELECT * FROM tasks WHERE batch_id=? ORDER BY idx", (bid,))
    assert [(row["seed"], row["neg"], row["status"]) for row in rows] == [(12345, "", "pending")] * 2
    for row in rows:
        snap = json.loads(row["snapshot"])
        assert snap["disableNeg"] is True and snap["negative"] == ""
        assert snap["workflow"]["5"]["class_type"] == "ConditioningZeroOut"
        assert snap["workflow"]["7"]["inputs"]["seed"] == 12345
        assert snap["workflow"]["7"]["inputs"]["steps"] == 12
        assert snap["workflow"]["7"]["inputs"]["cfg"] == 1.7
    # 同样的提示词 + 自定义反向：负面必须真的进入工作流
    r2 = client.post("/api/compose", json={**body, "seed": None, "negDisabled": False})
    assert r2.status_code == 200 and r2.json()["count"] == 2
    normal = db.q("SELECT snapshot FROM tasks WHERE batch_id=? ORDER BY idx DESC LIMIT 1", (bid,), one=True)
    snap2 = json.loads(normal["snapshot"])
    assert snap2["workflow"]["5"]["class_type"] == "CLIPTextEncode"
    assert "blurry" in snap2["workflow"]["5"]["inputs"]["text"]


def test_size_patch_keeps_the_pair_in_the_same_scope(env):
    from fastapi.testclient import TestClient

    db, _ = env
    bid = app_mod.new_batch({"name": "size overrides"})["id"]
    db.set_settings({"outW": 1536, "outH": 1536})
    db.x("UPDATE batches SET overrides=? WHERE id=?", (json.dumps({"outH": 1920, "steps": 10}), bid))
    client = TestClient(app_mod.app)
    wanted = {"outW": 2560, "outH": 1440, "ratio": "16:9"}
    response = client.post("/api/param", json={"scope": "global", "batch": bid, "patch": wanted})
    assert response.json() == {"ok": True, "layer": "global", "effective": wanted}
    assert client.post("/api/param", json={"batch": bid, "patch": {"outW": 800}}).status_code == 400
    result = app_mod.scope(bid)
    assert (result["global"]["outW"], result["global"]["outH"]) == (2560, 1440)
    assert result["batch"] == {"outH": 1920, "steps": 10}
    batched = client.post("/api/param", json={"scope": "batch", "batch": bid, "patch": wanted})
    assert batched.json() == {"ok": True, "layer": "batch", "effective": wanted}
    result2 = app_mod.scope(bid)
    assert result2["batch"] == {**wanted, "steps": 10}
    assert (result2["global"]["outW"], result2["global"]["outH"]) == (2560, 1440)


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


def test_import_rejects_missing_batch_inside_tx(env):
    from fastapi.testclient import TestClient
    db, _ = env
    client = TestClient(app_mod.app)
    r = client.post("/api/import", json={"batch": 999999, "text": "001 · T\nPOSITIVE PROMPT\na girl\n"})
    assert r.status_code == 404
    assert db.q("SELECT COUNT(*) n FROM tasks WHERE batch_id=999999", one=True)["n"] == 0


def test_matrix_execute_blocks_normal_compose_append(env, monkeypatch):
    import threading
    from fastapi.testclient import TestClient
    db, _ = env
    bid, tid, _ = _seed_image(db, env[1])
    gate = threading.Event()
    monkeypatch.setattr(core, "lora_lib", lambda: [])
    monkeypatch.setattr(core.SCH, "_loop", lambda *a, **k: gate.wait(timeout=5))
    client = TestClient(app_mod.app)
    try:
        mx = client.post("/api/matrix/run", json={
            "batch": bid, "prompt": "matrix prompt",
            "axisX": {"key": "cfg", "values": [1.0, 1.5]},
            "axisY": {"key": "steps", "values": [8]},
        })
        assert mx.status_code == 200, mx.text
        mid = mx.json()["id"]
        ex = client.post("/api/matrix/execute", json={"id": mid, "batch": bid})
        assert ex.status_code == 200 and ex.json()["ok"] is True
        cp = client.post("/api/compose", json={"batch": bid, "prompt": "normal prompt", "count": 1, "start": True})
        assert cp.status_code == 200 and cp.json()["ok"] is False
        assert "矩阵" in cp.json()["error"]
    finally:
        gate.set()
        if core.SCH.thread:
            core.SCH.thread.join(timeout=5)
        with core.SCH.lock:
            core.SCH.mode = "idle"
            core.SCH.run_kind = ""
            core.SCH.scope_ids = None


def test_task_repair_refreeze_and_confirm_recovery(env):
    from fastapi.testclient import TestClient
    db, _ = env
    bid, _, _ = _seed_image(db, env[1])
    draft_id = db.x(
        "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,error,created_at) VALUES(?,1,'d','a girl','','2:3','draft','bad step',0)",
        (bid,),
    )
    rec_id = db.x(
        "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,prompt_id,created_at) VALUES(?,2,'r','a boy','','2:3','recovery_required','pid-1',0)",
        (bid,),
    )
    client = TestClient(app_mod.app)
    rf = client.post("/api/tasks/refreeze", json={"ids": [draft_id], "batch": bid})
    assert rf.status_code == 200 and rf.json()["frozen"] == 1
    drow = db.q("SELECT status, error, snapshot FROM tasks WHERE id=?", (draft_id,), one=True)
    assert drow["status"] == "pending" and drow["error"] is None and drow["snapshot"]

    cf = client.post("/api/task/confirm_recovery", json={"id": rec_id, "batch": bid, "confirmed": True})
    assert cf.status_code == 200
    rrow = db.q("SELECT status, recovery_reason FROM tasks WHERE id=?", (rec_id,), one=True)
    assert rrow["status"] == "cancelled" and "可手动重试" in rrow["recovery_reason"]


def test_cancel_tasks_scope_isolation_and_delete(env, monkeypatch):
    from fastapi.testclient import TestClient
    db, _ = env
    bid, _, _ = _seed_image(db, env[1])
    t_pending = db.x(
        "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at) VALUES(?,1,'p','a','','2:3','pending',0)",
        (bid,),
    )
    t_other = db.x(
        "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at) VALUES(?,2,'o','b','','2:3','pending',0)",
        (bid,),
    )
    t_foreign = db.x(
        "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,client_id,prompt_id,created_at) VALUES(?,3,'f','c','','2:3','submitted','other-client','pid-other',0)",
        (bid,),
    )
    with core.SCH.lock:
        core.SCH.scope_ids = [t_pending]
    client = TestClient(app_mod.app)
    try:
        res = client.post("/api/tasks/cancel", json={"ids": [t_pending, t_foreign], "batch": bid}).json()
        assert res["cancelled"] == [t_pending]
        assert len(res["failed"]) == 1 and res["failed"][0]["id"] == t_foreign
        assert db.q("SELECT status FROM tasks WHERE id=?", (t_pending,), one=True)["status"] == "cancelled"
        assert db.q("SELECT status FROM tasks WHERE id=?", (t_other,), one=True)["status"] == "pending"
        # 取消指定范围里的最后一项后必须保留空列表而非退回 None（防止 _loop 跑未选中的 t_other）
        assert core.SCH.scope_ids == []

        d = client.post("/api/tasks/delete", json={"ids": [t_pending], "batch": bid})
        assert d.status_code == 200 and d.json()["deleted"] == 1
        assert db.q("SELECT id FROM tasks WHERE id=?", (t_pending,), one=True) is None
    finally:
        with core.SCH.lock:
            core.SCH.scope_ids = None

