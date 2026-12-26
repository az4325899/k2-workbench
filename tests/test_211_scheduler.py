"""2.11 queue races: real SQLite, worker, saver and PNGs; no ComfyUI or GPU."""
import io
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo


class Clock:
    now = 1000
    strftime = staticmethod(time.strftime)

    def time(self):
        return self.now

    def sleep(self, duration):
        self.now += duration


def history(pid, private=False):
    img = dict(filename="result.png", subfolder="mock", type="temp" if private else "output")
    return {pid: {"outputs": {"9": {"images": [img]}}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key, folder in (("STUDIO_DB", "bootstrap.db"), ("STUDIO_OUT_DIR", "out"),
                        ("COMFY_DIR", "comfy"), ("STUDIO_LORA_DIR", "loras")):
        monkeypatch.setenv(key, str(tmp_path / folder))
    monkeypatch.setenv("COMFY_URL", "invalid://offline")
    import core
    import scheduler

    db = core.DBH(str(tmp_path / "queue.db"))
    db.set_settings({"outDir": str(tmp_path / "out"), "loraMode": "none", "sharpen": 0,
                     "pre": "prefix", "maxRetry": 2})
    clock = Clock()
    sch = core.Scheduler()
    monkeypatch.setattr(scheduler, "time", clock)
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda: [])
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "model_status", lambda *_: {"status": "ok"})
    monkeypatch.setattr(core, "comfy_system_stats", lambda **kw: {})
    prompts, downloads = [], []

    def add(status="pending", batch=1, attempts=0):
        tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,seed,ratio,attempts) "
                   "VALUES(?,0,'task','landscape','',0,'2:3',?)", (batch, attempts))
        core.freeze_batch(batch, [tid])
        db.x("UPDATE tasks SET status=? WHERE id=?", (status, tid))
        return tid

    def task(tid):
        return db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)

    def comfy(path, payload=None, **kw):
        if path == "/prompt":
            prompts.append(payload)
            return {"prompt_id": f"p{len(prompts)}"}
        if path.startswith("/history/"):
            return history(path.split("/")[-1])
        assert path in ("/interrupt", "/queue")
        return {}

    def download(url, **kw):
        downloads.append(url)
        buf = io.BytesIO()
        info = PngInfo()
        info.add_text("prompt", "not for sharing")
        Image.new("RGB", (8, 8)).save(buf, "PNG", pnginfo=info)
        buf.seek(0)
        return buf

    monkeypatch.setattr(core, "comfy", comfy)
    monkeypatch.setattr(core, "comfy_probe", comfy)
    monkeypatch.setattr(core.OP, "open", download)
    yield SimpleNamespace(core=core, sch=sch, db=db, task=task, add=add, clock=clock, comfy=comfy,
                          download=download, prompts=prompts, downloads=downloads)
    if sch.thread and sch.thread.is_alive():
        sch.stop_dispatch()
        sch.thread.join(4)


def finish(sch):
    sch.thread.join(4)
    assert not sch.thread.is_alive() and not sch.last_error


@pytest.mark.parametrize("operation", ["cancel", "cancel_missing", "delete", "stop"])
def test_preflight_is_not_an_irrevocable_claim(env, monkeypatch, operation):
    sch, tid = env.sch, env.add()
    checking, resume = threading.Event(), threading.Event()

    def model_status(*args):
        checking.set()
        assert resume.wait(3)
        return {"status": "missing" if operation == "cancel_missing" else "ok"}

    monkeypatch.setattr(env.core, "model_status", model_status)
    assert sch.run_batch(1, [tid])["ok"]
    try:
        assert checking.wait(3)
        if operation == "delete":
            with sch.lock:
                sch.remove_from_scope([tid])
                env.db.x("DELETE FROM tasks WHERE id=?", (tid,))
        elif operation == "stop":
            sch.stop_dispatch()
        else:
            assert sch.cancel_tasks([tid], 1)["cancelled"] == [tid]
    finally:
        resume.set()
    finish(sch)
    assert not env.prompts and not env.db.q("SELECT * FROM attempts")
    if operation == "delete":
        assert not env.task(tid)
    else:
        assert env.task(tid)["status"] == ("pending" if operation == "stop" else "cancelled")


def test_claim_rolls_back_if_attempt_insert_fails(env):
    tid = env.add()
    env.db.x("CREATE TRIGGER broken BEFORE INSERT ON attempts BEGIN SELECT RAISE(ABORT,'broken'); END")
    assert env.sch.run_batch(1, [tid])["ok"]
    env.sch.thread.join(4)
    assert "broken" in env.sch.last_error
    row = env.task(tid)
    assert (row["status"], row["attempts"], row["attempt_id"]) == ("pending", 0, None)
    assert not env.prompts


@pytest.mark.parametrize("limit", [1, 2])
def test_interrupt_last_attempt_keeps_budget_and_ignores_late_failure(env, monkeypatch, limit):
    env.db.set_settings({"maxRetry": limit})
    sch, tid = env.sch, env.add(attempts=limit - 1)
    snapshot = env.task(tid)["snapshot"]
    polling, resume = threading.Event(), threading.Event()

    def comfy(path, *args, **kw):
        if path == "/history/p1":
            polling.set()
            assert resume.wait(3)
            return {"p1": {"outputs": {}}}
        return env.comfy(path, *args, **kw)

    monkeypatch.setattr(env.core, "comfy", comfy)
    assert sch.run_batch(1, [tid])["ok"]
    try:
        assert polling.wait(3)
        assert sch.cancel_current()["requeued"]
    finally:
        resume.set()
    finish(sch)
    row = env.task(tid)
    assert (row["status"], row["attempts"], row["snapshot"]) == ("pending", limit - 1, snapshot)
    assert sch.run_batch(1, [tid])["ok"]
    finish(sch)
    assert env.task(tid)["status"] == "completed"
    assert [p["prompt"] for p in env.prompts] == [json.loads(snapshot)["workflow"]] * 2
    assert [a["status"] for a in env.db.q("SELECT status FROM attempts ORDER BY id")] == ["cancelled", "completed"]


def test_timeout_reconciliation_keeps_image_instead_of_retrying(env, monkeypatch):
    tid = env.add()
    reads = []

    def comfy(path, *args, **kw):
        if path.startswith("/history/"):
            reads.append(path)
            if len(reads) == 1:
                return {}
        return env.comfy(path, *args, **kw)

    monkeypatch.setattr(env.core, "comfy", comfy)
    monkeypatch.setattr(env.core, "EXEC_TIMEOUT", 2)
    assert env.sch.run_batch(1, [tid])["ok"]
    finish(env.sch)
    assert reads == ["/history/p1"] * 2 and len(env.prompts) == len(env.downloads) == 1
    assert env.task(tid)["status"] == "completed"
    assert env.db.q("SELECT status FROM attempts") == [{"status": "completed"}]


@pytest.mark.parametrize("watcher", [False, True])
@pytest.mark.parametrize("private", [False, True])
def test_recovery_remembers_output_before_first_failed_save(env, watcher, private, monkeypatch):
    env.db.set_settings({"stripMetadata": private})
    tid = env.add("running")
    env.db.x("UPDATE tasks SET prompt_id='old',attempt_id='att' WHERE id=?", (tid,))
    env.db.x("INSERT INTO attempts(task_id,attempt_id,status) VALUES(?,'att','running')", (tid,))

    def probe(path, **kw):
        return {} if path == "/queue" else history("old", private)

    def failed_download(*a, **kw):
        raise OSError("offline")

    monkeypatch.setattr(env.core, "comfy_probe", probe)
    monkeypatch.setattr(env.core, "comfy", probe)
    monkeypatch.setattr(env.core.OP, "open", failed_download)
    if watcher:
        env.sch._watch_recovered(tid, "old")
    else:
        env.sch.reconcile()
    row = env.task(tid)
    assert row["status"] == "save_failed"
    assert json.loads(row["out_meta"]) == probe("/history/old")["old"]["outputs"]["9"]["images"][0]
    assert env.db.q("SELECT status FROM attempts") == [{"status": "save_failed"}]
    assert not env.sch.run_batch(1, [tid])["ok"]
    monkeypatch.setattr(env.core.OP, "open", env.download)
    monkeypatch.setattr(env.core, "comfy_probe", lambda *a, **kw: pytest.fail("should reuse out_meta"))
    assert env.sch.resave(tid) and env.sch.resave(tid)
    assert not env.prompts and len(env.downloads) == 1
    assert ("type=temp" if private else "type=output") in env.downloads[0]
    assert env.db.q("SELECT status FROM attempts") == [{"status": "completed"}]
    image, = env.db.q("SELECT * FROM images")
    assert image["prompt"] == "prefix, landscape"
    with Image.open(Path(image["path"])) as output:
        assert bool(output.text) != private


def test_old_save_failed_without_meta_can_consult_history_once(env):
    tid = env.add("save_failed")
    env.db.x("UPDATE tasks SET prompt_id='old' WHERE id=?", (tid,))
    assert env.sch.resave(tid)
    assert json.loads(env.task(tid)["out_meta"])["filename"] == "result.png"
    assert not env.prompts and len(env.downloads) == 1


def test_eta_counts_only_current_run_and_dispatch_scope(env, monkeypatch):
    sch = env.sch
    first, second, third, excluded = [env.add() for _ in range(4)]
    env.add("completed")
    env.add("failed", attempts=2)
    env.add("cancelled")
    env.add("draft")
    env.add("save_failed")
    foreign = env.add(batch=2)
    polling, resume = threading.Event(), threading.Event()

    def comfy(path, *args, **kw):
        if path == "/history/p1":
            env.clock.sleep(8)  # +2s polling = 10s
        if path == "/history/p2":
            polling.set()
            assert resume.wait(3)
        return env.comfy(path, *args, **kw)

    monkeypatch.setattr(env.core, "comfy", comfy)
    assert sch.run_batch(1)["ok"]
    try:
        assert polling.wait(3)
        st = sch.stats(1)
        assert (st["elapsed"], st["eta"], st["eta_remaining"], st["eta_samples"]) == (12, 28, 3, 1)
        assert sch.cancel_tasks([excluded])["ok"]
        assert sch.stats(1)["eta"] == 18
        assert sch.run_batch(2, [foreign])["ok"] and sch.stats(1)["eta"] == 28
        sch.pause()
        env.clock.sleep(120)
        assert (sch.stats(1)["elapsed"], sch.stats(1)["eta"]) == (12, 28)
        sch.resume()
        env.clock.sleep(3)
        assert sch.stats(1)["eta"] == 25
        sch.switch_scope([third])
        assert sch.stats(1)["eta"] == 15
        sch.stop_dispatch()
        assert sch.stats(1)["eta"] == 5
    finally:
        resume.set()
    finish(sch)
    elapsed = sch.stats(1)["elapsed"]
    env.clock.sleep(120)
    assert (sch.stats(1)["elapsed"], sch.stats(1)["eta"]) == (elapsed, 0)
    assert env.task(first)["status"] == env.task(second)["status"] == "completed"
    assert sch.run_batch(1, [third])["ok"]
    finish(sch)
    assert sch.stats(1)["eta_samples"] == 1
