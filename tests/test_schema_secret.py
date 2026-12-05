# -*- coding: utf-8 -*-
"""结构版本与密钥存储：迁移幂等、钥匙串优先、文件回退不泄露明文。"""
import sqlite3
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import civitai  # noqa: E402
import core      # noqa: E402


def test_schema_version_is_recorded_and_idempotent(tmp_path):
    path = tmp_path / "t.db"
    core.DBH(str(path))
    with sqlite3.connect(path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == core.SCHEMA_VERSION
    core.DBH(str(path))          # 重新打开不应报错或回退版本
    with sqlite3.connect(path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == core.SCHEMA_VERSION


def _fake_keyring(store):
    mod = types.ModuleType("keyring")
    mod.set_password = lambda service, user, value: store.__setitem__((service, user), value)
    mod.get_password = lambda service, user: store.get((service, user))
    mod.delete_password = lambda service, user: store.pop((service, user), None)
    return mod


def test_keyring_preferred_and_no_plaintext_file(tmp_path, monkeypatch):
    secret = tmp_path / "secret.dat"
    monkeypatch.setattr(civitai, "SECRET_FILE", str(secret))
    store = {}
    monkeypatch.setitem(sys.modules, "keyring", _fake_keyring(store))

    civitai.save_key("sk-test-123456")
    assert store[("studio-civitai", "api-key")] == "sk-test-123456"
    assert not secret.exists()
    assert civitai.load_key() == "sk-test-123456"
    state = civitai.key_state()
    assert state["configured"] and state["mode"] == "keyring"
    assert "sk-test-123456" not in str(state)

    civitai.save_key("")
    assert civitai.load_key() == ""


def test_file_fallback_without_keyring(tmp_path, monkeypatch):
    secret = tmp_path / "secret.dat"
    monkeypatch.setattr(civitai, "SECRET_FILE", str(secret))
    monkeypatch.setenv("STUDIO_NO_KEYRING", "1")

    civitai.save_key("local-key-9876")
    assert secret.exists()
    raw = secret.read_bytes()
    assert b"local-key-9876" not in raw, "落盘内容不应包含明文"
    assert civitai.load_key() == "local-key-9876"
