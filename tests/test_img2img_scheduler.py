"""图生图派发与成图保存：真实快照、临时 SQLite 和 PNG，只替换 ComfyUI 通信。"""
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo


@pytest.fixture
def job(tmp_path, monkeypatch):
    for key, name in (("STUDIO_DB", "bootstrap.db"), ("STUDIO_OUT_DIR", "out"),
                      ("COMFY_DIR", "default"), ("STUDIO_LORA_DIR", "loras")):
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setenv("COMFY_URL", "invalid://offline")
    import core
    import image_input
    import scheduler

    db = core.DBH(str(tmp_path / "queue.db"))
    root = tmp_path / "configured"
    db.set_settings({"comfyDir": str(root), "outDir": str(tmp_path / "out"), "loraMode": "none",
                     "sharpen": 0, "upMode": "direct", "upPasses": 1, "up": 1, "outW": 128,
                     "outH": 96, "denoise": 0.4, "maxRetry": 2})
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "model_status", lambda *_: {"status": "ok"})
    sch = core.Scheduler()
    src = io.BytesIO()
    Image.new("RGB", (128, 96), "blue").save(src, format="PNG")
    src.seek(0)
    pixels, meta = image_input.prepare(src, 0)
    meta.update(sourceImageId=42, strength=0.4)
    root.mkdir()
    image_input.stage(str(root), pixels, meta)
    source = root / "input" / meta["input"]
    recipe = dict(idx=0, name="secret", prompt="secret", neg="", seed=0, ratio="4:3")
    snap, key = core.freeze_plan(recipe, db.get_settings(), [], {}, img2img=meta)
    submissions = []

    def comfy(path, payload=None, **kwargs):
        assert path == "/prompt"
        submissions.append(payload["prompt"])
        return {"prompt_id": "pid"}

    def history(pid):
        private = submissions[-1]["9"]["class_type"] == "PreviewImage"
        image = {"filename": "result.png", "type": "temp" if private else "output"}
        return {"outputs": {"9": {"images": [image]}}}, ""

    data, info = io.BytesIO(), PngInfo()
    info.add_text("prompt", "secret")
    info.add_text("workflow", meta["input"])
    Image.new("RGB", (128, 96), "red").save(data, format="PNG", pnginfo=info)
    monkeypatch.setattr(core, "comfy", comfy)
    monkeypatch.setattr(sch, "_wait_for_history", history)
    monkeypatch.setattr(core.OP, "open", lambda *a, **kw: io.BytesIO(data.getvalue()))

    def run():
        tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,seed,ratio,snapshot,cfg_hash,status,created_at) "
                   "VALUES(1,0,'secret','secret','',0,'4:3',?,?,'pending',1)", (json.dumps(snap), key))
        query = "SELECT * FROM tasks WHERE id=?"
        sch._run_task(db.q(query, (tid,), one=True), [], {})
        sch._drain_saves()
        return db.q(query, (tid,), one=True)

    return SimpleNamespace(db=db, core=core, scheduler=scheduler, source=source, meta=meta, snap=snap,
                           run=run, submissions=submissions)


@pytest.mark.parametrize("private", [False, True])
def test_dispatch_and_save(job, private):
    job.snap["stripMetadata"] = private
    if private:  # 直接上传的图片没有来源作品编号
        job.snap.pop("derived_from_image")
        job.snap["img2img"]["sourceImageId"] = job.meta["sourceImageId"] = None
    task = job.run()
    assert task["status"] == "completed", task
    graph, = job.submissions
    assert graph["7"]["inputs"]["denoise"] == 0.4
    assert graph["9"]["class_type"] == ("PreviewImage" if private else "SaveImage")
    saved = job.db.q("SELECT * FROM images", one=True)
    snap = json.loads(saved["snapshot"])
    assert job.meta.items() <= snap["img2img"].items()
    assert snap["img2img"]["denoise"] == 0.4 and snap["img2img"]["seed"] == 0
    assert snap["workflow"]["9"]["class_type"] == "SaveImage"
    output = Path(saved["path"])
    with Image.open(output) as png:
        assert png.getpixel((0, 0)) == (255, 0, 0)
        if private:
            assert not png.text and "secret" not in output.name
            assert job.meta["sha256"].encode() not in output.read_bytes()
            assert not (output.parent / "_studio_log.jsonl").exists()
        else:
            payload = json.loads(png.text["krea_studio"])["krea_studio"]
            assert payload["img2img"] == snap["img2img"]
            assert payload["source_image_id"] == 42


@pytest.mark.parametrize("damage", ["replace", "delete", "link", "hardlink", "path", "sha", "graph", "duplicate",
                                    "no_graph", "no_meta", "privacy", "unknown_model", "model_error"])
def test_invalid_input_never_claims_gpu(job, damage, monkeypatch, tmp_path):
    graph, meta = job.snap["workflow"], job.snap["img2img"]
    load = next(n for n in graph.values() if n["class_type"] == "LoadImage")
    if damage == "replace":
        job.source.write_bytes(b"replaced")
    elif damage == "delete":
        job.source.unlink()
    elif damage == "hardlink":
        (tmp_path / "other.png").hardlink_to(job.source)
    elif damage == "link":
        other = job.source.rename(tmp_path / "elsewhere.png")
        try:
            job.source.symlink_to(other)
        except OSError:
            pytest.skip("当前账户无符号链接权限")
    elif damage == "path":
        load["inputs"]["image"] = meta["input"] = "../other.png"
    elif damage == "sha":
        meta["sha256"] = "a" * 64
    elif damage == "graph":
        load["inputs"]["image"] = "different.png"
    elif damage == "duplicate":
        graph["99"] = load
    elif damage == "no_graph":
        del job.snap["workflow"]
    elif damage == "no_meta":
        del job.snap["img2img"]
    elif damage == "privacy":
        job.snap["stripMetadata"] = 0
    elif damage == "unknown_model":
        monkeypatch.setattr(job.core, "model_status", lambda *_: {"status": "unknown"})
    else:
        def offline(*args):
            raise ConnectionError()
        monkeypatch.setattr(job.core, "model_status", offline)
    task = job.run()
    assert task["status"] == "failed" and task["attempts"] == 2 and "图生图" in task["error"]
    assert not job.submissions and not job.db.q("SELECT * FROM attempts")


def test_cancellation_during_check_wins(job, monkeypatch):
    def cancel(graph, meta):
        job.db.x("UPDATE tasks SET status='cancelled'")
        raise ValueError("图生图校验失败")

    monkeypatch.setattr(job.scheduler, "check_img2img_input", cancel)
    task = job.run()
    assert task["status"] == "cancelled" and not task["error"]
    assert not job.submissions and not job.db.q("SELECT * FROM attempts")
