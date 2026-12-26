"""数据库维护的离线真实 SQLite / Pillow 测试。"""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
import studio_files
import studio_maintenance as maintenance


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "app"
    out = tmp_path / "output"
    out.mkdir()
    db = core.DBH(str(home / "data" / "studio.db"))
    db.set_settings({"outDir": str(out)})
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "HERE", str(home))
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    monkeypatch.setattr(maintenance, "_last_scan", None)
    app = FastAPI()
    app.include_router(maintenance.router)
    return db, TestClient(app), out


API = "/api/maintenance/"


def test_backup_captures_wal_but_not_uncommitted_data(env):
    db, client, out = env
    with closing(db.conn()) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO images(path) VALUES('committed')")
        writer.commit()
        writer.execute("INSERT INTO images(path) VALUES('pending')")
        response = client.post(API + "backup")
        assert response.status_code == 200, response.text
        assert response.json()["quickCheck"] == "ok"
        path = Path(response.json()["item"]["path"])
        assert out.parent / ".k2-backups" / "app" in path.parents
        assert path.name == "studio.db"
        with closing(sqlite3.connect(path)) as backup:
            assert backup.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert backup.execute("SELECT path FROM images").fetchall() == [("committed",)]
        writer.commit()
    assert len(db.q("SELECT id FROM images")) == 2
    second = client.post(API + "backup").json()
    assert second["item"]["path"] != str(path)
    assert len(client.get(API + "backups").json()["items"]) == 2


def test_backup_failure_not_listed_and_busy_guard(env, monkeypatch):
    _, client, _ = env

    def fail(_, temp):
        temp.write_bytes(b"incomplete")
        raise ValueError("bad backup")

    monkeypatch.setattr(maintenance, "_copy_checked", fail)
    assert client.post(API + "backup").status_code == 500
    assert client.get(API + "backups").json()["items"] == []
    with maintenance._operation():
        assert client.post(API + "scan").status_code == 409


def _add(db, path, thumb=None):
    return db.x("INSERT INTO images(path,thumb) VALUES(?,?)", (str(path), str(thumb) if thumb else None))


def test_scan_repairs_only_missing_thumbs_and_never_reuses_confirmation(env):
    db, client, out = env
    source = out / "sample.png"
    Image.new("RGB", (64, 96), "orange").save(source)
    original = source.read_bytes()
    existing = out / "existing.jpg"
    Image.new("RGB", (16, 24)).save(existing)
    old = existing.read_bytes()
    _add(db, out / "missing.png")
    _add(db, source, existing)
    _add(db, source, out / "gone.jpg")
    _add(db, source)
    outside = out.parent / "other.png"
    outside.write_bytes(original)
    _add(db, outside)
    malformed = out / "bad.png"
    malformed.write_bytes(b"not a png")
    _add(db, malformed)
    scan = client.post(API + "scan?verify=true").json()
    assert scan["total"] == 6 and scan["missingThumbs"] == 2
    assert scan["blocked"] == scan["broken"] == scan["missing"] == 1
    assert not (out / "_thumbs").exists()
    req = {"token": scan["token"]}
    assert client.post(API + "recover-thumbs", json=req).status_code == 400
    req.update(confirm=True)
    result = client.post(API + "recover-thumbs", json=req).json()
    assert result["restored"] == 2 and not result["failed"]
    assert client.post(API + "recover-thumbs", json=req).status_code == 409
    assert source.read_bytes() == original and existing.read_bytes() == old
    assert not (outside.parent / "_thumbs").exists()
    assert len(db.q("SELECT id FROM images")) == 6
    for p in db.q("SELECT thumb FROM images WHERE path=?", (str(source),)):
        with Image.open(p["thumb"]) as im:
            assert im.format == "JPEG"
    assert client.post(API + "scan?verify=true").json()["missingThumbs"] == 0


def test_recover_concurrent_relink_and_changed_original(env, monkeypatch):
    db, client, out = env
    source = out / "source.png"
    Image.new("RGB", (32, 32)).save(source)
    first = _add(db, source)
    changed = out / "changed.png"
    changed.write_bytes(source.read_bytes())
    _add(db, changed)
    scan = client.post(API + "scan").json()
    changed.write_bytes(b"new contents")
    generate = studio_files.make_thumb

    def change_during_repair(path):
        db.x("UPDATE images SET thumb='already-repaired.jpg' WHERE id=?", (first,))
        return generate(path)

    monkeypatch.setattr(studio_files, "make_thumb", change_during_repair)
    result = client.post(API + "recover-thumbs", json={"token": scan["token"], "confirm": True}).json()
    assert result["skipped"] == 2 and not result["restored"]
    assert db.q("SELECT thumb FROM images WHERE id=?", (first,), one=True)["thumb"] == "already-repaired.jpg"
    assert not list((out / "_thumbs").glob("recovered_*.jpg"))
