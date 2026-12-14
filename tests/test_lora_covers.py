# -*- coding: utf-8 -*-
"""LoRA 快选的样图兜底：没有固定样图时用资产里的作者样图，别让卡片空着。"""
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
    return TestClient(app_mod.app), db, assets, notes


def _asset(db, name: str, cover: str | None = None) -> int:
    return db.x("INSERT INTO assets(file, path, cover) VALUES(?,?,?)",
                (name, name, cover))


def _image(db, aid: int, path, kind: str, cover: bool = False) -> None:
    db.x("INSERT INTO asset_images(asset_id, path, kind, is_cover, sort) VALUES(?,?,?,?,?)",
         (aid, str(path), kind, 1 if cover else 0, 0))


def _png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    return path


def test_catalog_uses_asset_cover_when_note_has_no_sample(env):
    client, db, assets, notes = env
    notes["A.safetensors"] = {"zh": "作者 A"}
    cover = _png(assets / "7" / "author_1.jpeg")
    _asset(db, "A.safetensors", str(cover))

    note = client.get("/api/lora/catalog").json()["notes"]["A.safetensors"]
    assert note["img"] == "7/author_1.jpeg"
    assert note["imgFrom"] == "author"
    assert note["zh"] == "作者 A"


def test_user_sample_wins_over_author_cover(env):
    client, db, assets, notes = env
    notes["B.safetensors"] = {"img": "my_pick.png"}
    _asset(db, "B.safetensors", str(_png(assets / "9" / "author_9.jpeg")))

    note = client.get("/api/lora/catalog").json()["notes"]["B.safetensors"]
    assert note["img"] == "my_pick.png"
    assert "imgFrom" not in note


def test_missing_cover_falls_back_to_author_sample(env):
    client, db, assets, notes = env
    notes.clear()
    aid = _asset(db, "C.safetensors", str(assets / "3" / "gone.jpeg"))
    author = _png(assets / "3" / "author_3.jpeg")
    _image(db, aid, author, "author", cover=True)
    _image(db, aid, _png(assets / "3" / "user_3.jpeg"), "user")

    note = client.get("/api/lora/catalog").json()["notes"]["C.safetensors"]
    assert note["img"] == "3/author_3.jpeg"


def test_asset_without_images_leaves_note_untouched(env):
    client, db, _assets, notes = env
    notes["D.safetensors"] = {"zh": "无图"}
    _asset(db, "D.safetensors", None)

    note = client.get("/api/lora/catalog").json()["notes"]["D.safetensors"]
    assert "img" not in note
    assert note["zh"] == "无图"


def test_bootstrap_and_lora_lib_share_the_fallback(env):
    client, db, assets, notes = env
    notes.clear()
    _asset(db, "E.safetensors", str(_png(assets / "11" / "author_11.jpeg")))

    for path in ("/api/bootstrap", "/api/lora_lib"):
        assert client.get(path).json()["notes"]["E.safetensors"]["img"] == "11/author_11.jpeg"
