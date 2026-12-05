# -*- coding: utf-8 -*-
"""标签搜索接口：分页、分类过滤、相关性排序。"""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import inspiration     # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    inspiration._READY["key"] = None
    inspiration.ensure()
    app = FastAPI()
    app.include_router(inspiration.router)
    return db, TestClient(app)


def test_categories_carry_counts(env):
    _, c = env
    d = c.get("/api/inspiration/categories").json()
    assert d["categories"], "种子分类应存在"
    assert sum(x["count"] for x in d["categories"]) >= 90


def test_tags_paging(env):
    _, c = env
    first = c.get("/api/inspiration/tags?limit=10").json()
    second = c.get("/api/inspiration/tags?limit=10&offset=10").json()
    assert len(first["items"]) == 10
    assert first["total"] >= 90
    assert [x["id"] for x in first["items"]] != [x["id"] for x in second["items"]]


def test_tags_exact_match_ranks_first(env):
    _, c = env
    d = c.get("/api/inspiration/tags", params={"q": "未来都市少女"}).json()
    assert d["items"], "应能搜到种子标签"
    assert d["items"][0]["name_cn"] == "未来都市少女"


def test_tags_category_filter(env):
    _, c = env
    cats = c.get("/api/inspiration/categories").json()["categories"]
    target = cats[0]
    d = c.get("/api/inspiration/tags", params={"category": target["id"], "limit": 50}).json()
    assert d["items"]
    assert all(x["category_id"] == target["id"] for x in d["items"])
    assert d["total"] == target["count"]


def test_tags_fav_filter(env):
    db, c = env
    tag = c.get("/api/inspiration/tags?limit=1").json()["items"][0]
    db.x("UPDATE insp_tags SET fav=1 WHERE id=?", (tag["id"],))
    d = c.get("/api/inspiration/tags", params={"fav": 1}).json()
    assert d["total"] == 1 and d["items"][0]["id"] == tag["id"]


def test_lookup_chinese_name(env):
    _, c = env
    d = c.post("/api/inspiration/lookup", json={"terms": ["未来都市少女", "不存在的词"]}).json()
    assert d["map"]["未来都市少女"]["fragment"]
    assert "不存在的词" not in d["map"]
