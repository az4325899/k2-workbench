# -*- coding: utf-8 -*-
"""英文作者说明自动翻译：语言判定、分段、缓存校验与回退展示。"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import app as app_mod  # noqa: E402
import library as lib  # noqa: E402
import translator as tr  # noqa: E402

ENGLISH = ("Trigger words makes lora much stronger.\n"
           "Recommended settings for Krea2Turbo:\nSampler: er_sde | euler\n"
           "Lora Strength: 0.8-1.4 | Steps: 8-10 | CFG: 1")
CHINESE = "最新的V3主要加强了线条风格，对 tag 形式的提示词支持更好了。推荐权重 0.6 ~ 0.9。"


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
    queued = {}
    monkeypatch.setattr(tr, "translate_async", lambda items: (queued.update(items), set(items))[1])
    monkeypatch.setattr(tr, "_FAILED", {})
    lib.ensure_tables()
    tr.ensure_table()
    return TestClient(app_mod.app), db, notes, queued


def _asset(db, name: str, description: str = "", effect: str = "") -> None:
    db.x("INSERT INTO assets(file, path, description, effect) VALUES(?,?,?,?)",
         (name, name, description, effect))


def test_language_detection():
    assert tr.is_english_note(ENGLISH) is True
    assert tr.is_english_note(CHINESE) is False
    assert tr.is_english_note("short") is False
    assert tr.is_english_note("V3 加强了线条风格，支持 tag 提示词。LoRA Weight 0.6 ~ 0.9") is False


def test_chunks_respect_limit_and_keep_lines():
    text = "\n".join(f"Line {i}: " + "word " * 12 for i in range(6))
    chunks = tr._chunks(text, limit=200)
    assert chunks and all(len(c.encode("utf-8")) <= 200 for c in chunks)
    assert "\n".join(chunks) == "\n".join(line.strip() for line in text.splitlines())
    long_line = "Sentence one is here. " * 30
    pieces = tr._chunks(long_line, limit=120)
    assert len(pieces) > 1 and all(len(p.encode("utf-8")) <= 120 for p in pieces)


def test_translate_text_requires_chinese_and_all_segments(monkeypatch):
    monkeypatch.setattr(tr, "_request", lambda q, timeout=10: "触发词让这个 LoRA 更强大。")
    assert tr.translate_text("Trigger words make this LoRA stronger.") == "触发词让这个 LoRA 更强大。"
    monkeypatch.setattr(tr, "_request", lambda q, timeout=10: "Still English text")
    assert tr.translate_text(ENGLISH) is None
    calls = {"n": 0}

    def flaky(q, timeout=10):
        calls["n"] += 1
        return "中文" if calls["n"] == 1 else None

    monkeypatch.setattr(tr, "_request", flaky)
    longer = ENGLISH + "\n" + "Additional parameter notes for the second chunk. " * 12
    assert len(tr._chunks(longer)) >= 2
    assert tr.translate_text(longer) is None


def test_english_author_note_is_queued_then_translated(env):
    client, db, notes, queued = env
    _asset(db, "J.safetensors", f"<p>{ENGLISH.replace(chr(10), '</p><p>')}</p>")

    first = client.get("/api/lora/catalog").json()["notes"]["J.safetensors"]
    assert first["effectFrom"] == "author"
    assert first["effectLang"] == "en"
    assert first["effectTranslating"] is True
    assert "effectZh" not in first
    assert "J.safetensors" in queued and "Trigger words" in queued["J.safetensors"]

    tr._store("J.safetensors", first["effect"], "触发词让 LoRA 更强大。\n采样器：er_sde | euler")
    second = client.get("/api/lora/catalog").json()["notes"]["J.safetensors"]
    assert second["effectZh"].startswith("触发词让 LoRA 更强大")
    assert second["effect"].startswith("Trigger words")
    assert "effectTranslating" not in second

    queued.clear()
    client.get("/api/lora/catalog")
    assert queued == {}


def test_chinese_note_is_not_queued(env):
    client, db, notes, queued = env
    _asset(db, "C.safetensors", f"<p>{CHINESE}</p>")
    note = client.get("/api/lora/catalog").json()["notes"]["C.safetensors"]
    assert note["effectFrom"] == "author"
    assert "effectLang" not in note and "effectZh" not in note and "effectTranslating" not in note
    assert queued == {}


def test_self_tested_effect_is_never_translated(env):
    client, db, notes, queued = env
    notes["S.safetensors"] = {"effect": "英文自己写的实测说明：sharper edges"}
    _asset(db, "S.safetensors", f"<p>{ENGLISH}</p>")
    note = client.get("/api/lora/catalog").json()["notes"]["S.safetensors"]
    assert note["effect"].startswith("英文自己写的")
    assert "effectZh" not in note and "effectLang" not in note
    assert queued == {}


def test_cache_hash_mismatch_triggers_retranslation(env):
    client, db, notes, queued = env
    _asset(db, "J.safetensors", f"<p>{ENGLISH}</p>")
    first = client.get("/api/lora/catalog").json()["notes"]["J.safetensors"]
    queued.clear()
    tr._store("J.safetensors", first["effect"], "旧译文")
    assert tr.lookup("J.safetensors", first["effect"]) == "旧译文"

    db.x("UPDATE assets SET description=? WHERE file=?", (f"<p>{ENGLISH} New sentence added here.</p>", "J.safetensors"))
    second = client.get("/api/lora/catalog").json()["notes"]["J.safetensors"]
    assert "effectZh" not in second and second["effectTranslating"] is True
    assert "J.safetensors" in queued and "New sentence" in queued["J.safetensors"]
