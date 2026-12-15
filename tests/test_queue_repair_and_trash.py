"""缺模型跳过、原快照重试和按操作撤销作品删除，全部使用临时目录。"""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import app
import core
import scheduler


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "studio.db"))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "TRASH_DIR", str(out / "_trash"))
    monkeypatch.setattr(core, "OUT_ROOT", str(out))
    db.set_settings({"outDir": str(out), "maxRetry": 2, "loraMode": "none"})
    return db, out


@pytest.fixture
def queue(env, monkeypatch):
    sch = core.Scheduler()
    monkeypatch.setattr(app, "SCH", sch)
    monkeypatch.setattr(scheduler, "time", SimpleNamespace(sleep=lambda _: None, time=time.time))
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "_LIB_CACHE", {"t": 0, "v": []})
    models = {k: [core.DEFAULTS[k]] for k in ("unet", "clip", "vae")}
    models["lora"] = ["A.safetensors", "B.safetensors"]
    monkeypatch.setattr(core, "comfy_models", lambda kind, *args, **kw: list(models[kind]))
    submitted, errors = [], []

    def comfy(path, payload=None, timeout=0):
        pid = "mock-prompt"
        if path == "/prompt":
            submitted.append(payload["prompt"])
            return {"prompt_id": pid}
        assert path == f"/history/{pid}"
        if errors:
            return {pid: {"status": {"messages": [["execution_error", {"exception_message": errors.pop()}]]}}}
        return {pid: {"outputs": {"1": {"images": [{"filename": "ok.png"}]}}}}

    monkeypatch.setattr(core, "comfy", comfy)
    monkeypatch.setattr(sch, "_save", lambda *args, **kwargs: True)
    return sch, models, submitted, errors


def _wait(sch):
    sch.thread.join(timeout=3)
    if sch.thread.is_alive():
        sch.stop_dispatch()
        sch.thread.join(timeout=2)
        pytest.fail("调度线程没有正常退出")
    assert not sch.last_error


@pytest.mark.parametrize("kind", ["unet", "clip", "vae", "lora"])
def test_missing_model_skips_task_and_manual_retry_keeps_snapshot(env, queue, kind):
    db, _ = env
    sch, models, submitted, _ = queue
    if kind == "lora":
        db.set_settings({"loraMode": "fixed", "loraFixed": [{"name": "missing.safetensors", "weight": .4}]})
    else:
        db.set_settings({kind: "missing.safetensors"})
    first = app.compose(app.ComposeReq(batch=1, prompt="first", seed=0, start=False))["tasks"][0]
    before = db.q("SELECT snapshot FROM tasks WHERE id=?", (first,), one=True)["snapshot"]
    db.set_settings({"loraMode": "none"} if kind == "lora" else {kind: core.DEFAULTS[kind]})
    second = app.compose(app.ComposeReq(batch=1, prompt="second", seed=9, start=False))["tasks"][0]
    assert sch.run_batch(1)["ok"]
    _wait(sch)
    failed, done = db.q("SELECT * FROM tasks ORDER BY id")
    assert failed["status"] == "failed" and "missing.safetensors" in failed["error"]
    assert failed["snapshot"] == before and failed["seed"] == 0
    assert done["id"] == second and done["status"] == "completed"
    assert submitted == [json.loads(done["snapshot"])["workflow"]]
    assert sch._next_task(1, 2) is None
    models[kind].append("missing.safetensors")
    assert app.task_retry(app.IdReq(id=first, batch=1))["ok"]
    _wait(sch)
    assert submitted[1:] == [json.loads(before)["workflow"]]
    assert db.q("SELECT status FROM tasks WHERE id=?", (first,), one=True)["status"] == "completed"


def test_unknown_inventory_and_temporary_errors_are_retryable(env, queue):
    db, _ = env
    sch, models, submitted, errors = queue
    models["clip"].clear()
    errors.append("temporary error")
    app.compose(app.ComposeReq(batch=1, prompt="landscape", seed=0, start=True))
    _wait(sch)
    row = db.q("SELECT * FROM tasks", one=True)
    assert row["status"] == "completed" and row["attempts"] == 2
    assert submitted == [json.loads(row["snapshot"])["workflow"]] * 2


def _image(env, name, bid=1, same_thumb=False):
    db, out = env
    src = out / f"{name}.png"
    thumb = src if same_thumb else out / f"{name}_thumb.png"
    for f in {src, thumb}:
        Image.new("RGB", (8, 8), "red").save(f)
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,out_path) VALUES(?,0,'x','x','completed',?)",
               (bid, str(src)))
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,rating,fav,snapshot) VALUES(?,?,?,?,5,1,'{}')",
               (tid, bid, str(src), str(thumb)))
    return iid, src, thumb


def test_undo_group_across_batches_avoids_overwrite(env):
    db, out = env
    prev, *_ = _image(env, "previous")
    previous = app.image_delete({"ids": [prev]})
    other = db.x("INSERT INTO batches(project_id,name) VALUES(1,'other')")
    a, src, thumb = _image(env, "a")
    b, shared, _ = _image(env, "b", other, same_thumb=True)
    deleted = app.image_delete({"ids": [a, b, a]})
    group = app.trash_list()["items"][0]["group_ids"]
    assert group == deleted["trashIds"] and len(group) == 2
    for f in (src, thumb, shared):
        Image.new("RGB", (8, 8), "blue").save(f)
    result = app.image_restore({"ids": group})
    assert result["restored"] == 2 and result["renamed"] == 2 and not result["failed"]
    assert set(result["restoredIds"]) == set(group)
    assert app.trash_list()["items"][0]["group_ids"] == previous["trashIds"]
    rows = db.q("SELECT * FROM images ORDER BY id")
    assert [r["batch_id"] for r in rows] == [1, other]
    assert rows[1]["path"] == rows[1]["thumb"]
    for r in rows:
        assert (r["rating"], r["fav"], r["snapshot"]) == (5, 1, "{}")
        assert db.q("SELECT out_path FROM tasks WHERE id=?", (r["task_id"],), one=True)["out_path"] == r["path"]
        for key in ("path", "thumb"):
            with Image.open(r[key]) as im:
                assert im.getpixel((0, 0)) == (255, 0, 0)
    for f in (src, thumb, shared):
        with Image.open(f) as im:
            assert im.getpixel((0, 0)) == (0, 0, 255)


@pytest.mark.parametrize("failure", ["readonly", "thumb", "missing", "db"])
def test_failed_restore_preserves_trash_and_rolls_back_partial_files(env, monkeypatch, failure):
    db, _ = env
    a, src, thumb = _image(env, "retry")
    b, *_ = _image(env, "ok")
    ids = app.image_delete({"ids": [a, b]})["trashIds"]
    moved = json.loads(db.q("SELECT trash_path FROM image_trash WHERE id=?", (ids[0],), one=True)["trash_path"])
    real_restore = app._restore_file

    def restore(source, target):
        if Path(target) == (src if failure == "readonly" else thumb):
            raise PermissionError("磁盘写入失败")
        return real_restore(source, target)

    with monkeypatch.context() as patch:
        if failure == "missing":
            Path(moved["thumb"]).rename(thumb.with_suffix(".hold"))
        elif failure == "db":
            db.x("INSERT INTO images(id,path) VALUES(?, 'existing')", (a,))
        else:
            patch.setattr(app, "_restore_file", restore)
        result = app.image_restore({"ids": ids})
    assert result["restored"] == 1 and result["restoredIds"] == [ids[1]]
    assert [it["trash"] for it in result["failed"]] == [ids[0]]
    assert app.trash_list()["items"][0]["group_ids"] == [ids[0]]
    assert not src.exists() and not thumb.exists()
    if failure == "missing":
        thumb.with_suffix(".hold").rename(moved["thumb"])
    if failure == "db":
        assert db.q("SELECT path FROM images WHERE id=?", (a,), one=True)["path"] == "existing"
        db.x("DELETE FROM images WHERE id=?", (a,))
    assert all(Path(moved[key]).is_file() for key in ("path", "thumb"))
    assert app.image_restore({"ids": [ids[0]]})["restored"] == 1
    assert src.exists() and thumb.exists() and app.trash_list()["items"] == []


def test_legacy_trash_and_non_link_filesystem(env, monkeypatch):
    db, _ = env
    iid, src, thumb = _image(env, "legacy")
    ids = app.image_delete({"ids": [iid]})["trashIds"]
    db.x("UPDATE image_trash SET trash_path=json_remove(trash_path, '$._group')")
    assert app.trash_list()["items"][0]["group_ids"] == ids

    def no_links(*args):
        raise OSError("hard links unavailable")

    monkeypatch.setattr(os, "link", no_links)
    src.write_bytes(b"new file")
    assert app.image_restore({"ids": ids})["renamed"] == 1
    assert src.read_bytes() == b"new file" and thumb.is_file()


def test_failed_delete_rolls_back_image_if_thumb_cannot_move(env, monkeypatch):
    db, _ = env
    iid, src, thumb = _image(env, "busy")
    original = app._move_work_file_to_trash

    def fail_thumb(image_id, key, *args):
        if key == "thumb":
            raise PermissionError("缩略图被占用")
        return original(image_id, key, *args)

    monkeypatch.setattr(app, "_move_work_file_to_trash", fail_thumb)
    result = app.image_delete({"ids": [iid]})
    assert result["failed"] and not result["trashIds"]
    assert src.is_file() and thumb.is_file() and not app.trash_list()["items"]
    assert db.q("SELECT id FROM images", one=True)["id"] == iid


def test_undo_ids_include_whole_group_beyond_listing_limit(env):
    db, _ = env
    _, src, _ = _image(env, "shared", same_thumb=True)
    db.many("INSERT INTO images(path,batch_id) VALUES(?,1)", [(str(src),)] * 201)
    ids = [r["id"] for r in db.q("SELECT id FROM images")]
    trash_ids = app.image_delete({"ids": ids})["trashIds"]
    assert len(trash_ids) == 202
    assert app.trash_list()["items"][0]["group_ids"] == trash_ids
    assert app.image_restore({"ids": trash_ids})["restored"] == 202
    assert src.is_file()
