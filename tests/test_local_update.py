"""Offline upgrade contract. Only fixtures inside tmp_path may change."""
from pathlib import Path
import sqlite3
from contextlib import closing

import pytest

from tools import local_update as updater


@pytest.fixture()
def release(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDIO_DB", raising=False)
    monkeypatch.setattr(updater, "check_stopped", lambda: None)
    source = tmp_path / "解压包" / "k2-workbench"
    target = tmp_path / "workbuddy" / "项目 1" / "studio"
    files = {}
    for name in (*updater.REQUIRED, "dist/index.html", "dist/assets/index-new.js",
                 "launcher.py", "tools/smoke_release.py", "web/src/App.vue"):
        old = b"base\n"
        new = b"next\n"
        if name == "app.py":
            old = b'# Krea Studio\nAPP_VERSION = "2.9.0"\n'
            new = old.replace(b"2.9.0", b"2.10.0")
        elif name == "dist/index.html":
            old = b'<script src="./assets/index-old.js"></script>'
            new = old.replace(b"old", b"new")
        elif name == "launcher.py":
            new = old
        files[name] = {"sha": updater.sha(new), "base": None if name.startswith("dist/") else updater.comparable(old),
                       "changed": old != new}
        for root, content in ((source, new), (target, old.replace(b"\n", b"\r\n"))):
            if root == target and name.endswith("index-new.js"):
                continue
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(content)
    (target / "launcher.py").write_text("# custom", encoding="utf-8")
    (target / "data").mkdir()
    with closing(sqlite3.connect(target / "data/studio.db")) as db:
        db.execute("CREATE TABLE notes (value TEXT)")
        db.execute("INSERT INTO notes VALUES ('private')")
        db.commit()
    return target, source, {"files": files, "base": "2.9.0", "version": "2.10.0"}


def files(root: Path):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_scan_and_update_rollback(tmp_path, release):
    target, source, _ = release
    assert updater.candidates(tmp_path, source) == [target]
    old = files(target)
    verified = []
    backup = updater.install(*release, verified.append)
    assert verified == [target] and updater.latest(target) == backup
    assert updater.version(target) == "2.10.0"
    assert updater.plan(*release) == []
    assert (target / "launcher.py").read_text() == "# custom"
    assert (target / "dist/assets/index-new.js").exists()
    with closing(sqlite3.connect(backup / "studio.db")) as db:
        assert db.execute("SELECT * FROM notes").fetchone() == ("private",)
    (target / "data/notes.txt").write_text("new")
    updater.rollback(target, backup)
    assert files(target) == {**old, Path("data/notes.txt"): b"new"}
    with pytest.raises(ValueError):
        updater.latest(target)


def test_auto_restore_on_smoke_failure(release):
    def fail(_):
        raise RuntimeError("broken build")

    old = files(release[0])
    with pytest.raises(RuntimeError, match="broken build"):
        updater.install(*release, fail)
    assert files(release[0]) == old


def test_modified_file_aborts_rollback_before_changes(release):
    target, _, _ = release
    backup = updater.install(*release, lambda _: None)
    (target / "core.py").write_text("local")
    old = files(target)
    with pytest.raises(ValueError, match="core.py"):
        updater.rollback(target, backup)
    assert files(target) == old


@pytest.mark.parametrize("change", ["custom", "corrupt", "directory", "version", "unsafe"])
def test_no_write_on_preflight_error(release, change):
    target, source, manifest = release
    if change == "custom":
        (target / "web/src/App.vue").write_text("mine")
    elif change == "corrupt":
        (source / "app.py").write_text("broken")
    elif change == "version":
        (target / "app.py").write_text('APP_VERSION = "3.0.0"')
    elif change == "directory":
        (target / "core.py").unlink()
        (target / "core.py").mkdir()
    else:
        manifest["files"]["web/src/../../data/studio.db"] = {}
    old = files(target)
    with pytest.raises(ValueError):
        updater.install(*release, lambda _: None)
    assert files(target) == old
    assert not updater.backup_root(target).exists()


def test_busy_server_blocks_install(release, monkeypatch):
    def busy():
        raise RuntimeError("busy")

    monkeypatch.setattr(updater, "check_stopped", busy)
    old = files(release[0])
    with pytest.raises(RuntimeError, match="busy"):
        updater.install(*release, lambda _: None)
    assert files(release[0]) == old
