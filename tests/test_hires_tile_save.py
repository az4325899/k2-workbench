"""Tiled hires: real queue, history, PNG assembly and recovery without a live ComfyUI."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image, PngImagePlugin


@pytest.fixture
def job(tmp_path, monkeypatch):
    for key, name in (("STUDIO_DB", "boot.db"), ("STUDIO_OUT_DIR", "out"),
                      ("COMFY_DIR", "comfy"), ("STUDIO_LORA_DIR", "loras")):
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setenv("COMFY_URL", "invalid://offline")
    import core
    import scheduler

    out = tmp_path / "out"
    db = core.DBH(str(tmp_path / "queue.db"))
    db.set_settings({"outDir": str(out), "sharpen": 0})
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "COMFY", "invalid://offline")
    monkeypatch.setattr(core, "check_upscale_graph", lambda wf: None)
    clock = SimpleNamespace(now=0, strftime=lambda fmt: "12:00:00")
    clock.time = lambda: clock.now
    clock.sleep = lambda n: setattr(clock, "now", clock.now + n)
    monkeypatch.setattr(scheduler, "time", clock)
    sch = core.Scheduler()
    layout = dict(width=144, height=144, tileW=80, tileH=80, overlap=16, rows=2, cols=2, count=4, factor=2)
    state = SimpleNamespace(db=db, sch=sch, core=core, out=out, layout=layout, private=False, downloads=[],
                            history={}, submitted=[], corrupt=None, clock=clock)

    def comfy(path, payload=None, **kw):
        if path == "/prompt":
            state.submitted.append(payload["prompt"])
            return {"prompt_id": "tiles"}
        assert path == "/history/tiles"
        return {"tiles": state.history}

    def view(url, **kw):
        args = parse_qs(urlsplit(url).query)
        assert args["type"] == ["temp" if state.private else "output"]
        i = int(Path(args["filename"][0]).stem)
        state.downloads.append(i)
        if state.corrupt == i:
            return io.BytesIO(b"not a png")
        data, info = io.BytesIO(), PngImagePlugin.PngInfo()
        info.add_text("workflow", "sensitive-tile")
        color = ("red", "green", "blue", "white")[i % 4]
        Image.new("RGB", (layout["tileW"], layout["tileH"]), color).save(data, "PNG", pnginfo=info)
        return io.BytesIO(data.getvalue())

    monkeypatch.setattr(core, "comfy", comfy)
    monkeypatch.setattr(core.OP, "open", view)

    def run(edit=None):
        w, h = layout["width"], layout["height"]
        outputs, graph = {}, {}
        # Deliberately insert row 10 before row 9; neither insertion nor lexical order is correct.
        for row in reversed(range(layout["rows"])):
            key = str(9 + row)
            graph[key] = dict(class_type="SaveImage", inputs=dict(images=["3", 0], filename_prefix="secret"))
            outputs[key] = {"images": [dict(filename=f"{i}.png", subfolder="studio",
                                             type="temp" if state.private else "output")
                                       for i in range(row * layout["cols"], (row + 1) * layout["cols"])]}
        state.history = dict(status={"completed": True, "status_str": "success"}, outputs=outputs)
        if edit:
            edit(state.history)
        snap = dict(fw=w, fh=h, workflow=graph, outDir=str(out), stripMetadata=state.private, seed=None,
                    hires=dict(scaleMode="kandinsky", tileLayout=layout))
        tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,snapshot,cfg_hash,status,created_at) "
                   "VALUES(1,0,'secret','secret','','1:1',?,'test','pending',1)", (json.dumps(snap),))
        state.task = lambda: db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
        sch._run_task(state.task(), [], {})
        sch._drain_saves()
        return state.task()

    state.run = run
    return state


@pytest.mark.parametrize("private", [False, True])
def test_row_order_privacy_thumbnail_and_idempotence(job, private):
    job.private = private
    task = job.run()
    assert task["status"] == "completed"
    assert {n["class_type"] for n in job.submitted[0].values()} == ({"PreviewImage"} if private else {"SaveImage"})
    meta = json.loads(task["out_meta"])
    assert meta["tileRows"] == [2, 2] and [t["filename"] for t in meta["tiles"]] == [f"{i}.png" for i in range(4)]
    assert job.sch.resave(task["id"]) and job.downloads == [0, 1, 2, 3]
    result, = job.db.q("SELECT * FROM images")
    assert result["meta_ok"] and result["seed"] is None and Path(result["thumb"]).is_file()
    with Image.open(result["path"]) as im:
        assert im.size == (144, 144)
        assert [im.getpixel(p) for p in ((0, 0), (143, 0), (0, 143), (143, 143))] == [
            (255, 0, 0), (0, 128, 0), (0, 0, 255), (255, 255, 255)]
        assert "sensitive-tile" not in str(im.text)
        if private:
            assert not im.text and "secret" not in Path(result["path"]).name
            assert not (job.out / "_studio_log.jsonl").exists()
        else:
            assert json.loads(im.text["prompt"]) == json.loads(im.text["krea_workflow"]) == job.submitted[0]
            studio = json.loads(im.text["krea_studio"])["krea_studio"]
            assert studio["hires"]["tileLayout"] == job.layout and studio["actual_size"] == [144, 144]


@pytest.mark.parametrize("private,enabled", [(False, True), (True, True), (True, False)])
def test_saved_skin_guide_only_finishes_new_snapshots(job, monkeypatch, private, enabled):
    import base64
    import scheduler
    np = pytest.importorskip("numpy")
    job.private = private
    job.corrupt = 0
    task = job.run()
    assert task["status"] == "save_failed"
    snap = json.loads(task["snapshot"])
    zone = dict(kind="face", box=[0,0,144,144],
                skinGuide=base64.b64encode(b"\xff" * 1152).decode("ascii"))
    paint = dict(face=True, eyes=False, regions=[zone])
    if enabled:
        paint["cleanSchema"] = 1
    snap["hires"].update(scaleMode="localpaint", fromW=144, fromH=144, paint=paint)
    job.db.x("UPDATE tasks SET snapshot=? WHERE id=?", (json.dumps(snap), task["id"]))
    values = np.rint(np.random.default_rng(99).normal(145, 3.8, (80,80))).astype("uint8")
    buf = io.BytesIO()
    Image.fromarray(values).convert("RGB").save(buf, format="PNG")
    monkeypatch.setattr(scheduler, "_view_image", lambda im: buf.getvalue())
    assert job.sch.resave(task["id"]) and len(job.submitted) == 1
    image, = job.db.q("SELECT * FROM images")
    with Image.open(image["path"]) as result:
        actual = np.asarray(result)[:60,:60,0]
        if enabled:
            assert actual.std() < values[:60,:60].std() * .55
        else:
            assert np.array_equal(actual, values[:60,:60])
        if private:
            assert not result.text
        else:
            assert json.loads(result.text["krea_studio"])["krea_studio"]["hires"]["paint"] == paint


def test_16k_long_edge_one_row(job):
    job.layout.update(width=16384, height=128, tileW=2048, tileH=128, overlap=0, rows=1, cols=8, count=8)
    assert job.run()["status"] == "completed"
    result, = job.db.q("SELECT * FROM images")
    assert (result["w"], result["h"]) == (16384, 128) and job.downloads == list(range(8))
    with Image.open(result["thumb"]) as thumb:
        assert max(thumb.size) == 960


@pytest.mark.parametrize("damage", ["ragged", "duplicate", "missing", "wrong_type", "empty", "no_name"])
def test_invalid_manifest_never_downloads_a_single_tile(job, damage):
    def edit(history):
        rows = history["outputs"]
        first, last = rows["9"]["images"], rows["10"]["images"]
        if damage == "duplicate":
            first[0] = last[0]
        elif damage == "ragged":
            first.append(last.pop())
        elif damage == "missing":
            del rows["10"]
        elif damage == "wrong_type":
            last[1]["type"] = "temp"
        elif damage == "empty":
            rows.clear()
        else:
            del last[1]["filename"]

    assert job.run(edit)["status"] == "save_failed"
    assert not job.downloads and not job.db.q("SELECT * FROM images")


def test_manifest_geometry_is_recomputed_from_boxes(job):
    job.layout.update(rows=1, cols=4)  # 四块不变，但实际布局是 2×2
    assert job.run()["status"] == "save_failed" and not job.downloads


def test_resave_refreshes_incomplete_manifest_once(job, monkeypatch):
    saved = {}
    task = job.run(lambda h: saved.update({"10": h["outputs"].pop("10")}))
    assert task["status"] == "save_failed"
    job.history["outputs"].update(saved)
    probes = []

    def probe(path, **kw):
        probes.append(path)
        return {"tiles": job.history}

    monkeypatch.setattr(job.core, "comfy_probe", probe)
    assert job.sch.resave(task["id"]) and job.task()["status"] == "completed"
    assert probes == ["/history/tiles"] and job.downloads == [0, 1, 2, 3] and len(job.submitted) == 1


def test_corrupt_tile_restart_reuses_manifest_without_history(job, monkeypatch):
    job.private = True
    job.corrupt = 2
    task = job.run()
    assert task["status"] == "save_failed" and not list(job.out.rglob("*.*"))
    job.corrupt = None
    job.db.x("UPDATE tasks SET status='saving' WHERE id=?", (task["id"],))

    def probe(path, **kw):
        assert path == "/queue"
        return {}

    monkeypatch.setattr(job.core, "comfy_probe", probe)
    assert job.core.Scheduler().reconcile()["resaved"] == 1
    assert job.task()["status"] == "completed" and job.downloads == [0, 1, 2, 0, 1, 2, 3]
    assert len(job.submitted) == 1 and len(job.db.q("SELECT * FROM images")) == 1


def test_partial_execution_error_is_not_a_completed_image(job):
    assert job.run(lambda h: h["status"].update(status_str="error", completed=False))["status"] == "failed"
    assert not job.downloads


def test_long_wait_is_only_for_tiled_jobs(job, monkeypatch):
    monkeypatch.setattr(job.sch, "_poll_result", lambda pid: ("running", None))
    monkeypatch.setattr(job.core, "comfy", lambda *a, **kw: {"tiles": {"done": True}} if job.clock.now > 2000 else {})
    assert job.sch._wait_for_history("tiles")[0] is None
    job.clock.now = 0
    assert job.sch._wait_for_history("tiles", tiled=True)[0] == {"done": True}
