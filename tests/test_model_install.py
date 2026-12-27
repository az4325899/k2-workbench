"""Installer contract through the actual Studio endpoints; isolated files, no HTTP downloads."""
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import model_install as mi
from model_catalog import Asset


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "bootstrap.db"))
    monkeypatch.setenv("STUDIO_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("COMFY_DIR", str(tmp_path / "ignored"))
    import core
    import app

    root = tmp_path / "chosen"
    root.mkdir()
    (root / "main.py").touch()
    monkeypatch.setattr(core, "COMFY", "http://127.0.0.1:8188")
    monkeypatch.setattr(core.DB, "get_settings", lambda: {"comfyDir": str(root)})
    monkeypatch.setattr(app, "_installer", mi.Installer())
    files = tuple(Asset(n, "models/test/" + n, "https://huggingface.co/official/" + n, 8, "a"*64)
                  for n in ("sr.gguf", "vae.safetensors"))
    monkeypatch.setitem(mi.CATALOG, "seedvr2", files)
    calls = []

    def fetch(asset, dest, cancel, report):
        calls.append(asset.name)
        dest.write_bytes(b"12345678")
        report(8)

    monkeypatch.setattr(mi.model_fetch, "fetch", fetch)
    return SimpleNamespace(root=root, client=TestClient(app.app), url="/api/upscale/seedvr2/install",
                           files=files, dest=root/files[0].path, calls=calls, app=app, core=core)


def wait(e):
    for _ in range(100):
        state = e.client.get(e.url).json()
        if state["state"] != "running":
            return state
        time.sleep(0.01)
    pytest.fail("download never stopped")


def test_only_catalog_files_and_only_on_click(env):
    e = env
    state = e.client.get(e.url).json()
    assert state["state"] == "idle" and state["total"] == 16 and state["canInstall"]
    assert not e.dest.parent.exists() and not e.calls
    assert e.client.post(e.url, json={"url": "http://example.invalid"}).status_code == 422
    assert e.client.post(e.url, json={"path": "/tmp/f"}).status_code == 422
    assert e.client.post(e.url.replace("seedvr2", "unlisted"), json={}).status_code == 422
    assert not e.calls
    e.dest.parent.mkdir(parents=True)
    e.dest.write_bytes(b"existing")
    assert e.client.post(e.url, json={}).json()["state"] == "running"
    result = wait(e)
    assert result["state"] == "completed" and result["total"] == result["done"] == 8
    assert e.calls == ["vae.safetensors"] and e.dest.read_bytes() == b"existing"
    assert not e.client.post(e.url, json={}).json()["canInstall"]
    assert len(e.calls) == 1
    e.dest.unlink()
    assert e.client.get(e.url).json()["canInstall"]


def test_cancel_deduplicate_and_resume(env, monkeypatch):
    e = env
    started = threading.Event()
    normal = mi.model_fetch.fetch

    def pause(asset, dest, cancel, report):
        mi.model_fetch.partial(dest).write_bytes(b"abcd")
        report(4)
        e.calls.append("pause")
        started.set()
        assert cancel.wait(4)
        raise mi.model_fetch.Cancelled()

    monkeypatch.setattr(mi.model_fetch, "fetch", pause)
    e.client.post(e.url, json={})
    assert started.wait(2)
    assert e.client.post(e.url, json={}).json()["done"] == 4
    assert e.calls == ["pause"]
    e.client.post(e.url + "/cancel", json={})
    r = wait(e)
    assert r["state"] == "cancelled" and r["canInstall"] and r["done"] == 4
    monkeypatch.setattr(mi.model_fetch, "fetch", normal)
    assert e.client.post(e.url, json={}).json()["done"] == 4
    assert wait(e)["state"] == "completed"
    assert e.calls == ["pause", "sr.gguf", "vae.safetensors"]


def test_error_then_replan_only_unfinished(env, monkeypatch):
    e = env
    normal = mi.model_fetch.fetch

    def fail_second(asset, dest, cancel, report):
        if asset == e.files[1]:
            raise ValueError("校验失败")
        normal(asset, dest, cancel, report)

    monkeypatch.setattr(mi.model_fetch, "fetch", fail_second)
    e.client.post(e.url, json={})
    r = wait(e)
    assert r["state"] == "failed" and r["canInstall"] and "校验失败" in r["message"]
    assert [f["name"] for f in r["files"]] == ["vae.safetensors"]
    assert e.dest.read_bytes() == b"12345678"


def test_respects_extra_model_search_paths(env, monkeypatch):
    e = env
    monkeypatch.setattr(e.app.seedvr2, "status", lambda url: {"ready": False, "missing": ["vae.safetensors"]})
    e.client.get("/api/seedvr2/status")
    assert [f["name"] for f in e.client.get(e.url).json()["files"]] == ["vae.safetensors"]
    assert not e.calls


@pytest.mark.parametrize("why", ["conflict", "wrong_root", "remote", "space", "part", "link"])
def test_unsafe_or_invalid_targets_never_start(env, monkeypatch, why):
    e = env
    e.dest.parent.mkdir(parents=True)
    if why == "conflict":
        e.dest.write_bytes(b"keep")
    elif why == "wrong_root":
        (e.root / "main.py").unlink()
    elif why == "remote":
        monkeypatch.setattr(e.core, "COMFY", "http://remote.invalid:8188")
    elif why == "space":
        monkeypatch.setattr(mi.shutil, "disk_usage", lambda p: SimpleNamespace(free=1))
    elif why == "part":
        mi.model_fetch.partial(e.dest).write_bytes(b"oversized")
    else:
        try:
            e.dest.symlink_to(e.root/"main.py")
        except OSError:
            pytest.skip("symbolic links unavailable")
    response = e.client.post(e.url, json={}).json()
    assert response["state"] == "failed" and not response["canInstall"] and response["message"]
    assert not e.calls
    if why == "conflict":
        assert e.dest.read_bytes() == b"keep"
