# -*- coding: utf-8 -*-
"""Civitai 下载：失败记录重试不能撞 version_id 唯一索引；跨域重定向要摘掉 Bearer。"""
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core        # noqa: E402
import civitai     # noqa: E402
import library     # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(library.core, "DB", db)
    library.ensure_tables()
    return db


def test_enqueue_reuses_failed_record(env, tmp_path, monkeypatch):
    db = env
    dest = tmp_path / "loras"
    dest.mkdir()
    did = db.x("INSERT INTO downloads(model_id,version_id,name,version_name,url,dest_dir,filename,"
               "size,status,error,created_at,updated_at,base_model)"
               " VALUES(?,?,?,?,?,?,?,?, 'failed', 'old error', 0,0, 'krea2')",
               (1, 9001, "m", "v", "https://example.invalid/x", str(dest), "x.safetensors", 1))
    started = []
    monkeypatch.setattr(civitai, "version", lambda vid, cfg=None: {
        "id": vid, "modelId": 1, "name": "v", "downloadUrl": "https://example.invalid/x",
        "filename": "x.safetensors", "sizeKB": 1, "format": "SafeTensor", "baseModel": "krea2",
    })
    monkeypatch.setattr(library.DL, "start", lambda ident: started.append(ident))
    r = library.DL.enqueue(9001, {"civitaiProxyMode": "none"}, "")
    assert r["id"] == did and r["retried"] is True
    row = db.q("SELECT status,error FROM downloads WHERE id=?", (did,), one=True)
    assert row["status"] == "queued" and row["error"] is None
    assert started == [did]
    assert len(db.q("SELECT id FROM downloads WHERE version_id=?", (9001,))) == 1


def test_cross_host_redirect_strips_authorization():
    req = urllib.request.Request("https://civitai.com/api/download/models/1",
                                 headers={"Authorization": "Bearer secret", "Range": "bytes=0-"})
    handler = civitai._StripAuthOnCrossHost()
    moved = handler.redirect_request(req, None, 307, "Temporary Redirect", {},
                                     "https://r2.example.com/model/x.safetensors")
    assert moved is not None
    assert "Authorization" not in moved.headers
    assert "Authorization" not in moved.unredirected_hdrs
    assert moved.get_header("Range") == "bytes=0-"

    same = handler.redirect_request(req, None, 307, "Temporary Redirect", {},
                                    "https://civitai.com/api/download/models/1?x=1")
    assert same is not None and same.get_header("Authorization") == "Bearer secret"
