# -*- coding: utf-8 -*-
"""RC1.6 标签系统（inspiration.py）真实生产代码测试。

原则：tmp_path 隔离 SQLite，TestClient 直接挂 router；不 mock 业务逻辑，不伪造结果。
"""
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402
import inspiration     # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    inspiration._READY["key"] = None
    inspiration.ensure()          # main 会在 include 时调用；测试同样先建表
    app = FastAPI()
    app.include_router(inspiration.router)
    return db, TestClient(app)


def _catalog(c):
    r = c.get("/api/inspiration/catalog")
    assert r.status_code == 200, r.text
    return r.json()


def _cat_map(c):
    return {x["name"]: x for x in _catalog(c)["categories"]}


def _tag_ids(c, cat_name):
    return [t["id"] for t in _catalog(c)["tags"] if t["category_id"] == _cat_map(c)[cat_name]["id"]]


# ---------------------------------------------------------------- 种子数据
def test_catalog_seed_content(env):
    db, c = env
    d = _catalog(c)
    assert d["ok"] is True
    assert len(d["categories"]) == 11
    assert d["counts"] == {"tags": len(d["tags"]), "categories": 11}
    assert d["recipes"] == 0
    names = {x["name"] for x in d["categories"]}
    for must in ("人物及主体", "动作与姿态", "场景与世界观", "艺术风格", "构图与视觉张力",
                 "镜头语言", "色彩美学", "光影", "材质与画面质感", "排版与平面设计", "反向及排除标签"):
        assert must in names
    per_cat = {}
    for t in d["tags"]:
        per_cat[t["category_id"]] = per_cat.get(t["category_id"], 0) + 1
        assert t["name_cn"] and t["fragment"], "种子标签必须有中文名与英文片段"
        assert t["guide"], "种子标签必须有 AI 创作指导"
    for cid, n in per_cat.items():
        assert 6 <= n <= 15, f"分类 {cid} 标签数量 {n} 不在 6-15"


def test_seed_inserted_only_once(env):
    db, c = env
    n1 = db.q("SELECT COUNT(*) n FROM insp_tags", one=True)["n"]
    _catalog(c)
    _catalog(c)
    n2 = db.q("SELECT COUNT(*) n FROM insp_tags", one=True)["n"]
    assert n1 == n2 == 91
    c.post("/api/inspiration/categories", json={"name": "自定义补充"})
    d = _catalog(c)
    assert len(d["categories"]) == 12
    assert db.q("SELECT COUNT(*) n FROM insp_tags", one=True)["n"] == 91
    assert db.q("SELECT value FROM insp_meta WHERE key='seeded'", one=True)


# ---------------------------------------------------------------- 分类 CRUD
def test_category_crud_and_move(env):
    db, c = env
    r = c.post("/api/inspiration/categories", json={"name": "测试分类", "draw_min": 2, "draw_max": 3, "note": "n"})
    assert r.status_code == 200
    cat = r.json()["category"]
    assert cat["draw_min"] == 2 and cat["draw_max"] == 3 and cat["note"] == "n"
    r = c.post("/api/inspiration/categories", json={"name": "测试分类"})
    assert r.status_code == 409
    r = c.post("/api/inspiration/categories", json={"name": "  "})
    assert r.status_code == 400

    cid = cat["id"]
    r = c.patch(f"/api/inspiration/categories/{cid}", json={"name": "改名分类", "order_no": 99, "draw_min": 4, "draw_max": 2})
    assert r.status_code == 200
    got = r.json()["category"]
    assert got["name"] == "改名分类" and got["order_no"] == 99
    assert got["draw_min"] == 4 and got["draw_max"] == 4, "draw_max 小于 draw_min 时应被抬平"

    r = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "迁移标签", "fragment": "x"})
    tid = r.json()["tag"]["id"]
    r = c.delete(f"/api/inspiration/categories/{cid}")
    assert r.status_code == 409, "有标签且未给 move_to 必须 409"
    r = c.delete(f"/api/inspiration/categories/{cid}?move_to={cid}")
    assert r.status_code == 400
    target = _cat_map(c)["人物及主体"]["id"]
    r = c.delete(f"/api/inspiration/categories/{cid}?move_to={target}")
    assert r.status_code == 200
    assert c.get("/api/inspiration/catalog").json()["tags"]
    assert db.q("SELECT category_id FROM insp_tags WHERE id=?", (tid,), one=True)["category_id"] == target
    assert c.delete("/api/inspiration/categories/999999").status_code == 404
    assert c.patch("/api/inspiration/categories/999999", json={"name": "x"}).status_code == 404


# ---------------------------------------------------------------- 标签 CRUD
def test_tag_crud_fav_bulk(env):
    db, c = env
    cid = _cat_map(c)["人物及主体"]["id"]
    r = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "测试标签",
                                              "name_en": "test tag", "fragment": "a test subject",
                                              "meaning": "含义", "guide": "指导", "synonyms": ["同义"],
                                              "excludes": ["另一个"], "tag_pairs": ["搭配"], "weight": 1.5})
    assert r.status_code == 200
    t = r.json()["tag"]
    assert t["synonyms"] == ["同义"] and t["excludes"] == ["另一个"] and t["tag_pairs"] == ["搭配"]
    assert t["weight"] == 1.5 and t["fav"] == 0 and t["use_count"] == 0

    r = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": ""})
    assert r.status_code == 400
    r = c.post("/api/inspiration/tags", json={"category_id": 999999, "name_cn": "x"})
    assert r.status_code == 404
    r = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "负权重", "weight": 0})
    assert r.status_code == 400

    tid = t["id"]
    r = c.patch(f"/api/inspiration/tags/{tid}", json={"name_cn": "改名标签", "weight": 2.0, "status_note": "备注"})
    assert r.status_code == 200
    t = r.json()["tag"]
    assert t["name_cn"] == "改名标签" and t["weight"] == 2.0 and t["status_note"] == "备注"
    r = c.patch(f"/api/inspiration/tags/{tid}", json={"name_cn": "  "})
    assert r.status_code == 400

    r = c.patch(f"/api/inspiration/tags/{tid}/fav", json={"fav": True})
    assert r.status_code == 200 and r.json()["tag"]["fav"] == 1
    r = c.patch(f"/api/inspiration/tags/{tid}/fav", json={"fav": False})
    assert r.json()["tag"]["fav"] == 0

    t2 = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "待批量删除"}).json()["tag"]["id"]
    r = c.post("/api/inspiration/tags/bulk_delete", json={"ids": [tid, t2, 999999]})
    assert r.status_code == 200
    assert sorted(r.json()["deleted"]) == sorted([tid, t2])
    assert c.patch(f"/api/inspiration/tags/{tid}", json={"name_cn": "x"}).status_code == 404
    assert c.delete(f"/api/inspiration/tags/{tid}").status_code == 404
    r = c.post("/api/inspiration/tags/bulk_delete", json={"ids": []})
    assert r.status_code == 400


# ---------------------------------------------------------------- 抽卡
def _draw_picks(c, seed, draws, **extra):
    body = {"seed": seed, "draws": draws}
    body.update(extra)
    r = c.post("/api/inspiration/draw", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_locked_tag_survives_20_redraws(env):
    db, c = env
    cats = _cat_map(c)
    tids = _tag_ids(c, "人物及主体")
    locked = tids[0]
    draws = [{"category_id": cats["人物及主体"]["id"], "mode": "off", "locked_tag_ids": [locked]}]
    for seed in range(1, 21):
        res = _draw_picks(c, seed, draws)
        picked = {p["tag_id"]: p for p in res["picks"]}
        assert locked in picked, f"seed={seed} 锁定的标签消失了"
        assert picked[locked]["locked"] is True
        assert picked[locked]["name_cn"]


def test_locked_tag_in_random_mode_never_dropped(env):
    db, c = env
    cat = _cat_map(c)["艺术风格"]
    tids = _tag_ids(c, "艺术风格")
    locked = tids[2]
    draws = [{"category_id": cat["id"], "mode": "random", "count": 2, "locked_tag_ids": [locked]}]
    for seed in range(100, 120):
        res = _draw_picks(c, seed, draws)
        ids = [p["tag_id"] for p in res["picks"]]
        assert locked in ids
        assert len(ids) == len(set(ids)), "同分类不得重复"


def test_excluded_tags_never_appear(env):
    db, c = env
    cid = c.post("/api/inspiration/categories", json={"name": "排除测试", "draw_min": 3, "draw_max": 3}).json()["category"]["id"]
    ids = [c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": f"T{i}"}).json()["tag"]["id"]
           for i in range(4)]
    for seed in range(30):
        res = _draw_picks(c, seed, [{
            "category_id": cid, "mode": "random", "count": 3,
            "excluded_tag_ids": [ids[1]],
        }], exclude_tag_ids=[ids[2]])
        got = {p["tag_id"] for p in res["picks"]}
        assert ids[1] not in got and ids[2] not in got, f"seed={seed} 排除标签进入了结果"
        assert got <= {ids[0], ids[3]}
        assert len(got) == 2
        assert "候选不足" in " ".join(res["warnings"])


def test_fixed_mode_only_returns_fixed(env):
    db, c = env
    cat = _cat_map(c)["镜头语言"]
    tids = _tag_ids(c, "镜头语言")
    res = _draw_picks(c, 7, [{"category_id": cat["id"], "mode": "fixed", "fixed_tag_ids": [tids[3]]}])
    assert [p["tag_id"] for p in res["picks"]] == [tids[3]]
    assert res["by_category"][str(cat["id"])] == [tids[3]]


def test_empty_category_and_missing_category(env):
    db, c = env
    cid = c.post("/api/inspiration/categories", json={"name": "空分类"}).json()["category"]["id"]
    res = _draw_picks(c, 1, [{"category_id": cid, "mode": "random", "count": 2}])
    assert res["picks"] == []
    assert any("候选不足" in w for w in res["warnings"])
    r = c.post("/api/inspiration/draw", json={"seed": 1, "draws": [{"category_id": 999999, "mode": "random"}]})
    assert r.status_code == 404
    r = c.post("/api/inspiration/draw", json={"draws": []})
    assert r.status_code == 400
    r = c.post("/api/inspiration/draw", json={"draws": [{"category_id": cid, "mode": "bogus"}]})
    assert r.status_code == 400


def test_seed_is_reproducible_and_logged(env):
    db, c = env
    cats = _cat_map(c)
    draws = [
        {"category_id": cats["人物及主体"]["id"], "mode": "random", "count": 1},
        {"category_id": cats["艺术风格"]["id"], "mode": "random", "count": 2},
        {"category_id": cats["场景与世界观"]["id"], "mode": "random", "count": 1},
        {"category_id": cats["镜头语言"]["id"], "mode": "off"},
    ]
    a = _draw_picks(c, 20261128, draws)
    b = _draw_picks(c, 20261128, draws)
    assert [p["tag_id"] for p in a["picks"]] == [p["tag_id"] for p in b["picks"]]
    assert a["seed"] == 20261128
    log = db.q("SELECT * FROM insp_draw_log ORDER BY id DESC LIMIT 1", one=True)
    assert log["seed"] == 20261128
    assert json.loads(log["picks"]) == a["picks"]


def test_seed_zero_means_fresh_seed(env):
    """前端约定 seed=0 表示随机新种子；返回的 seed 必须非零，后续可复现。"""
    db, c = env
    cat = _cat_map(c)["人物及主体"]
    draws = [{"category_id": cat["id"], "mode": "random", "count": 1}]
    a = _draw_picks(c, 0, draws)
    b = _draw_picks(c, 0, draws)
    assert a["seed"] and b["seed"] and a["seed"] != 0 and b["seed"] != 0
    assert len({a["seed"], b["seed"]}) == 2, "两次 seed=0 应得到不同种子"
    again = _draw_picks(c, a["seed"], draws)
    assert [p["tag_id"] for p in again["picks"]] == [p["tag_id"] for p in a["picks"]]


def test_draw_category_reuse(env):
    db, c = env
    cat = _cat_map(c)["色彩美学"]
    tids = _tag_ids(c, "色彩美学")
    r = c.post("/api/inspiration/draw/category", json={
        "category_id": cat["id"], "seed": 3, "mode": "fixed", "fixed_tag_ids": [tids[0]]})
    assert r.status_code == 200
    d = r.json()
    assert d["category_id"] == cat["id"] and d["category_name"] == "色彩美学"
    assert [p["tag_id"] for p in d["picks"]] == [tids[0]]
    assert c.post("/api/inspiration/draw/category", json={"category_id": 999999}).status_code == 404


def test_hard_exclude_and_soft_conflict_warning(env):
    db, c = env
    ca = c.post("/api/inspiration/categories", json={"name": "冲突A"}).json()["category"]["id"]
    cb = c.post("/api/inspiration/categories", json={"name": "冲突B"}).json()["category"]["id"]
    tb_soft = c.post("/api/inspiration/tags", json={"category_id": cb, "name_cn": "软冲突目标"}).json()["tag"]["id"]
    ta_soft = c.post("/api/inspiration/tags", json={"category_id": ca, "name_cn": "软冲突源",
                                                    "excludes": ["软冲突目标"]}).json()["tag"]["id"]
    tb_hard = c.post("/api/inspiration/tags", json={"category_id": cb, "name_cn": "硬冲突目标"}).json()["tag"]["id"]
    ta_hard = c.post("/api/inspiration/tags", json={"category_id": ca, "name_cn": "硬冲突源",
                                                    "excludes": ["硬冲突目标"], "hard_exclude": True}).json()["tag"]["id"]
    res = _draw_picks(c, 5, [
        {"category_id": ca, "mode": "fixed", "fixed_tag_ids": [ta_soft, ta_hard]},
        {"category_id": cb, "mode": "fixed", "fixed_tag_ids": [tb_soft, tb_hard]},
    ])
    got = {p["tag_id"] for p in res["picks"]}
    assert tb_soft in got and ta_soft in got, "软互斥只提示，不删除"
    assert ta_hard in got and tb_hard not in got, "hard_exclude 命中应移除对方"
    text = " ".join(res["warnings"])
    assert "互斥" in text and "硬排斥" in text


def test_weight_and_fav_affect_sampling(env):
    """统计性验证：极低权重标签在大量抽样中出现次数应显著更少。"""
    db, c = env
    cid = c.post("/api/inspiration/categories", json={"name": "权重测试"}).json()["category"]["id"]
    heavy = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "高权重", "weight": 50}).json()["tag"]["id"]
    light = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "低权重", "weight": 0.01}).json()["tag"]["id"]
    counts = {heavy: 0, light: 0}
    for seed in range(200):
        res = _draw_picks(c, seed, [{"category_id": cid, "mode": "random", "count": 1}])
        counts[res["picks"][0]["tag_id"]] += 1
    assert counts[heavy] > counts[light], counts


# ---------------------------------------------------------------- 配方
def test_recipe_lifecycle(env):
    db, c = env
    r = c.post("/api/inspiration/recipes", json={"name": "超色彩配方", "fav": True,
                                                 "data": {"mode": "fission", "draws": [{"category_id": 4, "count": 2}]}})
    assert r.status_code == 200
    rec = r.json()["recipe"]
    assert rec["name"] == "超色彩配方" and rec["fav"] == 1
    assert rec["data"]["mode"] == "fission"
    rid = rec["id"]

    r = c.post("/api/inspiration/recipes", json={"name": ""})
    assert r.status_code == 400

    lst = c.get("/api/inspiration/recipes").json()
    assert lst["total"] == 1 and len(lst["items"]) == 1 and len(lst["recipes"]) == 1
    assert lst["items"][0]["payload"] == rec["payload"]
    assert _catalog(c)["recipes"] == 1

    # 前端真实写法：{name, payload, fav}
    r = c.post("/api/inspiration/recipes", json={"name": "前端配方", "fav": 1,
                                                 "payload": {"selection": {"1": "lock"}, "modes": {}}})
    front = r.json()["recipe"]
    assert front["payload"]["selection"] == {"1": "lock"} and front["fav"] == 1
    assert c.patch(f"/api/inspiration/recipes/{front['id']}", json={"fav": 0}).json()["recipe"]["fav"] == 0
    c.delete(f"/api/inspiration/recipes/{front['id']}")

    r = c.patch(f"/api/inspiration/recipes/{rid}", json={"name": "改名配方", "data": {"x": 1}})
    assert r.json()["recipe"]["name"] == "改名配方" and r.json()["recipe"]["data"] == {"x": 1}

    r = c.post(f"/api/inspiration/recipes/{rid}/duplicate")
    dup = r.json()["recipe"]
    assert dup["name"] == "改名配方 副本" and dup["id"] != rid

    r = c.get(f"/api/inspiration/recipes/{rid}/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    exported = json.loads(r.text)
    assert exported["kind"] == "krea-inspiration-recipe" and exported["recipe"]["id"] == rid

    r = c.post("/api/inspiration/recipes/import", json={"data": exported})
    assert r.status_code == 200
    assert r.json()["recipe"]["name"] == "改名配方"
    r = c.post("/api/inspiration/recipes/import", json={"format": "json", "text": json.dumps(exported)})
    assert r.status_code == 200 and r.json()["recipe"]["name"] == "改名配方"
    assert c.post("/api/inspiration/recipes/import", json={"data": {"x": 1}}).status_code == 400
    assert c.post("/api/inspiration/recipes/import", json={"text": "{bad"}).status_code == 400

    assert c.delete(f"/api/inspiration/recipes/{rid}").status_code == 200
    assert c.delete(f"/api/inspiration/recipes/{rid}").status_code == 404
    assert c.patch("/api/inspiration/recipes/999999", json={"name": "x"}).status_code == 404
    assert c.get("/api/inspiration/recipes/999999/export").status_code == 404


# ---------------------------------------------------------------- 提示词资产
def _mk_prompt(c, **kw):
    body = {"title": "标题", "concept": "概念", "prompt": "a cinematic shot of a neon city",
            "negative": "blurry", "tags": ["霓虹"], "tag_ids": [1]}
    body.update(kw)
    r = c.post("/api/inspiration/prompts", json=body)
    assert r.status_code == 200, r.text
    return r.json()["prompt"]


def test_prompt_crud_search_use(env):
    db, c = env
    p = _mk_prompt(c)
    assert p["tags"] == ["霓虹"] and p["tag_ids"] == [1] and p["use_count"] == 0
    p2 = _mk_prompt(c, title="雪地", prompt="a lonely figure in deep snow", fav=True, rating=5, tag_ids=[])

    assert c.post("/api/inspiration/prompts", json={"prompt": "  "}).status_code == 400

    d = c.get("/api/inspiration/prompts").json()
    assert d["total"] == 2 and len(d["items"]) == 2
    assert d["items"][0]["id"] == p2["id"], "收藏优先排序"
    assert c.get("/api/inspiration/prompts?q=snow").json()["total"] == 1
    assert c.get("/api/inspiration/prompts?fav=1").json()["total"] == 1
    assert c.get("/api/inspiration/prompts?tag_id=1").json()["total"] == 1
    assert c.get("/api/inspiration/prompts?limit=1&offset=1").json()["items"][0]["id"] == p["id"]

    r = c.patch(f"/api/inspiration/prompts/{p['id']}", json={"title": "改标题", "rating": 3, "fav": True})
    assert r.json()["prompt"]["title"] == "改标题" and r.json()["prompt"]["rating"] == 3

    r = c.post(f"/api/inspiration/prompts/{p['id']}/use")
    assert r.status_code == 200 and r.json()["prompt"]["use_count"] == 1

    assert c.delete(f"/api/inspiration/prompts/{p['id']}").status_code == 200
    assert c.delete(f"/api/inspiration/prompts/{p['id']}").status_code == 404
    assert c.patch("/api/inspiration/prompts/999999", json={"title": "x"}).status_code == 404
    assert c.post("/api/inspiration/prompts/999999/use").status_code == 404


def test_prompt_export_import_roundtrip(env):
    db, c = env
    _mk_prompt(c, title="A", prompt="a woman in the rain")
    _mk_prompt(c, title="B", prompt="a knight in a cathedral", tags=["骑士"], tag_ids=[2])

    j = c.get("/api/inspiration/prompts/export?format=json")
    assert j.status_code == 200
    arr = json.loads(j.text)
    assert len(arr) == 2 and arr[0]["title"] == "A"

    csv_resp = c.get("/api/inspiration/prompts/export?format=csv")
    assert csv_resp.status_code == 200 and "text/csv" in csv_resp.headers["content-type"]
    assert csv_resp.text.splitlines()[0].startswith("id,title,concept,prompt")

    txt = c.get("/api/inspiration/prompts/export?format=txt")
    assert txt.status_code == 200 and "a woman in the rain" in txt.text

    assert c.get("/api/inspiration/prompts/export?format=xlsx").status_code == 400

    # JSON 导入：重复项跳过
    r = c.post("/api/inspiration/prompts/import", json={"format": "json", "text": j.text})
    assert r.status_code == 200
    assert r.json()["imported"] == 0 and r.json()["skipped"] == 2

    r = c.post("/api/inspiration/prompts/import", json={
        "format": "json", "text": json.dumps([{"title": "C", "prompt": "a floating city", "tag_ids": [3]}])})
    assert r.json()["imported"] == 1 and r.json()["skipped"] == 0
    assert c.get("/api/inspiration/prompts?q=floating").json()["total"] == 1

    # CSV 导入
    csv_text = "title,prompt,negative\nD,a glass forest,blurry\nE,a glass forest,blurry\n"
    r = c.post("/api/inspiration/prompts/import", json={"format": "csv", "text": csv_text})
    assert r.json()["imported"] == 1 and r.json()["skipped"] == 1

    # TXT 导入
    txt_text = "标题：F\n一只猫在雪地里\n\n标题：G\n负向：模糊\na cat on the moon\n"
    r = c.post("/api/inspiration/prompts/import", json={"format": "txt", "text": txt_text})
    assert r.json()["imported"] == 2
    d = c.get("/api/inspiration/prompts?q=月球").json()
    # 中文标题不进入 prompt，按 prompt 搜索
    assert c.get("/api/inspiration/prompts?q=moon").json()["total"] == 1
    assert c.get("/api/inspiration/prompts?q=雪地里").json()["total"] == 1

    assert c.post("/api/inspiration/prompts/import", json={"format": "json", "text": "{bad"}).status_code == 400
    assert c.post("/api/inspiration/prompts/import", json={"format": "xml", "text": "x"}).status_code == 400
    assert c.post("/api/inspiration/prompts/import", json={"format": "json", "text": " "}).status_code == 400


# ---------------------------------------------------------------- 推荐
def test_recommendations_without_data(env):
    db, c = env
    d = c.get("/api/inspiration/recommendations").json()
    assert d["ok"] is True and d["items"] == [] and d["reason"]


def test_recommendations_from_high_rating_images(env):
    db, c = env
    tag_id = _tag_ids(c, "光影")[0]
    p = _mk_prompt(c, prompt="a surreal desert with hard light", tag_ids=[tag_id], rating=5)
    db.x("INSERT INTO images(task_id,batch_id,path,prompt,loras,rating,fav,created_at)"
         " VALUES(0,1,'/x.png',?,?,5,1,0)",
         ("a surreal desert with hard light", json.dumps(["film_grain.safetensors"], ensure_ascii=False)))
    db.x("INSERT INTO images(task_id,batch_id,path,prompt,loras,rating,fav,created_at)"
         " VALUES(0,1,'/y.png','low quality test',?,2,0,0)", (json.dumps([]),))
    d = c.get("/api/inspiration/recommendations?limit=5").json()
    assert d["sampled_images"] == 1, "只统计 rating>=4 或 fav=1"
    assert d["items"][0]["tag_id"] == tag_id and d["items"][0]["count"] == 1
    assert d["loras"][0]["name"] == "film_grain.safetensors"
    assert d["prompts"][0]["prompt_id"] == p["id"]


# ---------------------------------------------------------------- 备份恢复
def test_backup_restore_replace_and_merge(env):
    db, c = env
    cid = c.post("/api/inspiration/categories", json={"name": "备份分类"}).json()["category"]["id"]
    tid = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "备份标签"}).json()["tag"]["id"]
    c.post("/api/inspiration/recipes", json={"name": "备份配方", "data": {"a": 1}})
    _mk_prompt(c, title="备份提示词")
    backup = c.get("/api/inspiration/backup").json()
    assert backup["kind"] == "inspiration-backup"
    assert backup["tables"]["insp_categories"] and backup["tables"]["insp_tags"]
    raw = json.dumps(backup).lower()
    assert "api_key" not in raw and "apikey" not in raw and "secret" not in raw

    # 破坏数据后 replace 恢复
    c.delete(f"/api/inspiration/tags/{tid}")
    assert c.get("/api/inspiration/catalog").json()["counts"]["tags"] == 91
    r = c.post("/api/inspiration/restore", json={"data": backup, "mode": "replace"})
    assert r.status_code == 200 and r.json()["snapshot_saved"] is True
    assert c.get("/api/inspiration/catalog").json()["counts"]["tags"] == 92
    assert db.q("SELECT COUNT(*) n FROM insp_backup WHERE mode='pre-restore'", one=True)["n"] == 1

    # merge 会覆盖同 id 行
    bad = json.loads(json.dumps(backup))
    for t in bad["tables"]["insp_tags"]:
        if t["id"] == tid:
            t["name_cn"] = "合并写入的名字"
    r = c.post("/api/inspiration/restore", json={"data": bad, "mode": "merge"})
    assert r.status_code == 200
    names = {t["name_cn"] for t in c.get("/api/inspiration/catalog").json()["tags"]}
    assert "合并写入的名字" in names, "merge 应按 id 覆盖"
    # 再用原始备份 replace，验证可完整回滚
    c.post("/api/inspiration/restore", json={"data": backup, "mode": "replace"})
    names = {t["name_cn"] for t in c.get("/api/inspiration/catalog").json()["tags"]}
    assert "合并写入的名字" not in names and "备份标签" in names

    assert c.post("/api/inspiration/restore", json={"data": backup, "mode": "wipe"}).status_code == 400
    assert c.post("/api/inspiration/restore", json={"data": {}, "mode": "merge"}).status_code == 400
    assert c.post("/api/inspiration/restore", json={"data": {"tables": {"x": []}}, "mode": "merge"}).status_code == 400


def test_restore_rejects_non_dict(env):
    db, c = env
    r = c.post("/api/inspiration/restore", json={"data": "abc", "mode": "merge"})
    assert r.status_code == 400


# ---------------------------------------------------------------- 使用统计落库
def test_draw_updates_use_count(env):
    db, c = env
    cat = _cat_map(c)["镜头语言"]
    tids = _tag_ids(c, "镜头语言")
    _draw_picks(c, 11, [{"category_id": cat["id"], "mode": "fixed", "fixed_tag_ids": [tids[0]]}])
    row = db.q("SELECT use_count,last_used_at FROM insp_tags WHERE id=?", (tids[0],), one=True)
    assert row["use_count"] == 1 and row["last_used_at"]


def test_exclude_recent_weight_decay_helper(env):
    db, c = env
    assert inspiration._effective_weight({"id": 1, "weight": 2.0, "fav": 0}, set()) == 2.0
    assert abs(inspiration._effective_weight({"id": 1, "weight": 2.0, "fav": 1}, set()) - 3.2) < 1e-9
    assert abs(inspiration._effective_weight({"id": 1, "weight": 2.0, "fav": 0}, {1}) - 0.5) < 1e-9
    # _recent_ids 只统计最近 N 条抽卡日志
    cid = c.post("/api/inspiration/categories", json={"name": "近期窗口"}).json()["category"]["id"]
    a = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "甲"}).json()["tag"]["id"]
    b = c.post("/api/inspiration/tags", json={"category_id": cid, "name_cn": "乙"}).json()["tag"]["id"]
    _draw_picks(c, 1, [{"category_id": cid, "mode": "fixed", "fixed_tag_ids": [a]}])
    _draw_picks(c, 2, [{"category_id": cid, "mode": "fixed", "fixed_tag_ids": [b]}])
    assert inspiration._recent_ids(1) == {b}
    assert inspiration._recent_ids(2) == {a, b}
    assert inspiration._recent_ids(0) == set()
