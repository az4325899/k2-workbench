# -*- coding: utf-8 -*-
"""LoRA 卡片的说明兜底：自己没写自测效果时，展示清洗后的作者原始说明。"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402
import library as lib  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    loras = tmp_path / "loras"
    loras.mkdir()
    monkeypatch.setattr(core, "LORA_DIR", str(loras))
    monkeypatch.setattr(core, "_LIB_CACHE", {"t": 0, "v": []})
    assets = tmp_path / "assets"
    assets.mkdir()
    monkeypatch.setattr(lib, "ASSET_DIR", str(assets))
    notes = {}
    monkeypatch.setattr(app_mod, "notes", lambda: notes)
    lib.ensure_tables()
    return TestClient(app_mod.app), db, notes


def _asset(db, name: str, description: str = "", effect: str = "") -> None:
    db.x("INSERT INTO assets(file, path, description, effect) VALUES(?,?,?,?)",
         (name, name, description, effect))


def test_author_note_strips_html_and_promo():
    raw = ("<p>Help fuel my passion! Even $1 makes a difference.</p><p>推荐权重：0.6~1.5</p><p>☕ <a href='https://ko-fi.com/x'>https://ko-fi.com/x</a></p>"
           "<p>付费款/隐藏款模型可以在 爱发电 获取~</p>"
           "<p>(2026年9月限定款lora：Anima)</p><p>使用提示词：Yoneyama Mai Style 可以获得米山舞的风格；</p>"
           "<p>-- -- -- -- -- --</p><p>https://example.com/only-link</p>")
    text = lib.author_note_text(raw)
    assert text.splitlines() == [
        "推荐权重：0.6~1.5",
        "使用提示词：Yoneyama Mai Style 可以获得米山舞的风格；",
    ]
    assert "ko-fi" not in text and "爱发电" not in text and "限定款" not in text


def test_author_note_keeps_parameter_advice_and_caps_length():
    raw = "<div>Trigger words makes lora much stronger.</div><pre>Sampler: er_sde</pre>"
    text = lib.author_note_text(raw)
    assert "Trigger words makes lora much stronger." in text
    assert "Sampler: er_sde" in text
    long = lib.author_note_text("<p>" + "很长的说明" * 400 + "</p>")
    assert long.endswith("…") and len(long) == 801


def test_catalog_uses_author_note_when_no_effect_written(env):
    client, db, notes = env
    notes["A.safetensors"] = {"zh": "作者 A"}
    _asset(db, "A.safetensors", "<p>推荐权重 0.8</p><p>交流群：123456</p>")

    note = client.get("/api/lora/catalog").json()["notes"]["A.safetensors"]
    assert note["effect"] == "推荐权重 0.8"
    assert note["effectFrom"] == "author"
    assert note["zh"] == "作者 A"


def test_user_effect_wins(env):
    client, db, notes = env
    notes["B.safetensors"] = {"effect": "Krea 2 Turbo 实测 0.72：边缘更锐。"}
    _asset(db, "B.safetensors", "<p>作者说会改变构图</p>")

    note = client.get("/api/lora/catalog").json()["notes"]["B.safetensors"]
    assert note["effect"].startswith("Krea 2 Turbo 实测")
    assert "effectFrom" not in note


def test_asset_effect_beats_author_description(env):
    client, db, notes = env
    _asset(db, "C.safetensors", "<p>作者原始说明</p>", effect="资产里已写入的自测效果")

    note = client.get("/api/lora/catalog").json()["notes"]["C.safetensors"]
    assert note["effect"] == "资产里已写入的自测效果"
    assert note["effectFrom"] == "asset"


def test_no_description_leaves_effect_empty(env):
    client, db, notes = env
    notes["D.safetensors"] = {"zh": "无说明"}
    _asset(db, "D.safetensors", "")

    note = client.get("/api/lora/catalog").json()["notes"]["D.safetensors"]
    assert "effect" not in note
    assert note["zh"] == "无说明"


def test_lora_without_note_still_gets_author_description(env):
    client, db, notes = env
    _asset(db, "E.safetensors", "<p>Trigger: @jvn</p><p>LoRA Strength: 0.8-1.4</p>")

    for path in ("/api/lora/catalog", "/api/bootstrap", "/api/lora_lib"):
        note = client.get(path).json()["notes"]["E.safetensors"]
        assert "Trigger: @jvn" in note["effect"]
        assert note["effectFrom"] == "author"
