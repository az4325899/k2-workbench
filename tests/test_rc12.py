# -*- coding: utf-8 -*-
"""RC1.2 回归：直接断言提交给 ComfyUI 的工作流，而不是只看数据库字段。

所有用例走生产函数（app._add_regen_task / app.matrix_run / Scheduler._run_task /
Scheduler.cancel_pending / core.free_vram / core._save_inner），不复制业务算法。
故障注入均为模拟 ComfyUI，不占 GPU。
"""
import io as _io
import json
import sys
import time
import threading
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402
import app as app_mod  # noqa: E402


# ---------------------------------------------------------------- 公共夹具
@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    monkeypatch.setattr(core, "lora_lib", lambda: ["A.safetensors", "B.safetensors", "C.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "comfy_alive", lambda: True)
    monkeypatch.setattr(core, "model_status", lambda *_: {"status": "available"})
    db.set_settings({"outDir": str(tmp_path / "out"), "steps": 8, "up": 1, "pxScale": 1.0,
                     "unet": "u.safetensors", "clip": "c.safetensors", "vae": "v.safetensors",
                     "loraMode": "none", "maxRetry": 1})
    (tmp_path / "out").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(core, "OP", FakeOP())
    return db


def _batch(db, n=1, prompt="girl"):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    ids = []
    for i in range(n):
        ids.append(db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
                        " VALUES(?,?,?,?,?,?, 'pending', 0)", (bid, i, f"t{i}", prompt, "bad", "3:4")))
    return bid, ids


class FakeOP:
    """替换 core.OP：/view 返回真实 PNG 字节，供 _save_inner 使用。"""

    def open(self, url, timeout=60):
        buf = _io.BytesIO()
        Image.new("RGB", (64, 64), (20, 30, 40)).save(buf, format="PNG")
        data = buf.getvalue()

        class R:
            def read(self_inner):
                return data

        return R()


class FakeComfy:
    """记录 /prompt 提交的真实载荷，并按需返回队列/历史。"""

    def __init__(self, history=None, running=None, pending=None):
        self.prompts = []
        self.history = history or {}
        self.running = running or []
        self.pending = pending or []
        self.deleted = []
        self.freed = 0
        self.raise_queue = False

    def __call__(self, path, payload=None, timeout=60):
        if path == "/prompt":
            self.prompts.append(payload)
            return {"prompt_id": payload.get("extra_data", {}).get("attempt_id", "pid")}
        if path == "/queue":
            if self.raise_queue:
                raise RuntimeError("comfy down")
            if payload and payload.get("delete"):
                self.deleted.append(payload["delete"])
                ids = set(payload["delete"])
                self.pending = [it for it in self.pending if it[1] not in ids]
                return {}
            return {"queue_running": self.running, "queue_pending": self.pending}
        if path == "/free":
            self.freed += 1
            return {}
        if path.startswith("/history/"):
            return self.history
        if path.startswith("/view"):
            buf = _io.BytesIO()
            Image.new("RGB", (64, 64), (20, 30, 40)).save(buf, format="PNG")
            return buf.getvalue()
        return {}


# ---------------------------------------------------------------- P0-01 再生成
def test_regen_new_seed_workflow(env, monkeypatch):
    """指定 Seed=12345 时，最终提交的工作流 KSampler.seed 必须是 12345。"""
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)
    task = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    snap = json.loads(task["snapshot"])
    img = {"id": 1, "w": 768, "h": 1024, "seed": snap["seed"], "prompt": "girl", "neg": "bad",
           "name": "t0", "batch_id": bid, "snapshot": task["snapshot"], "loras": "[]"}

    tid = app_mod._add_regen_task(img, bid, 12345)
    new = db.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
    ns = json.loads(new["snapshot"])
    assert new["seed"] == 12345
    assert ns["seed"] == 12345
    ks = [v for v in ns["workflow"].values() if v.get("class_type") in ("KSampler", "KSamplerAdvanced")]
    seeds = [n["inputs"].get("seed") or n["inputs"].get("noise_seed") for n in ks]
    assert 12345 in seeds, f"提交的工作流没有用新 seed：{seeds}"

    # 同参同 seed：参数完全一致
    tid2 = app_mod._add_regen_task(img, bid, snap["seed"])
    s2 = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (tid2,), one=True)["snapshot"])
    assert s2["seed"] == snap["seed"]
    assert s2["loras"] == snap["loras"]
    assert s2["ratio"] == snap["ratio"]


def test_extreme_krea_canvas_and_original_seed_reproduction(env):
    bid, _ = _batch(env)
    eff = {**core.DEFAULTS, "upMode": "direct", "outW": 512, "outH": 1536, "loraMode": "none"}
    row = {"name": "coastal station", "prompt": "station", "neg": "", "seed": 0}
    snap, digest = core.freeze_plan(row, eff, [], {})
    workflow = snap["workflow"]
    assert workflow["6"]["inputs"] == {"width": 512, "height": 1152, "batch_size": 1}
    assert workflow["60"]["inputs"] == {
        "image": ["8", 0], "upscale_method": "bicubic", "width": 512, "height": 1536, "crop": "center"}
    assert workflow["9"]["inputs"]["images"] == ["60", 0]
    assert (snap["fw"], snap["fh"]) == (512, 1536)

    # 旧版同 Seed 复现的冻结工作流仍按原始画幅首采。
    old, old_digest = core.freeze_plan(row, {**eff, "clipType": "sdxl"}, [], {})
    assert old_digest != digest
    old["clipType"] = "krea2"
    old["workflow"]["2"]["inputs"]["type"] = "krea2"
    img = {"id": 1, "w": 512, "h": 1536, "seed": 0, "prompt": "station", "neg": "",
           "name": "coastal station", "batch_id": bid, "snapshot": json.dumps(old)}
    same = app_mod._add_regen_task(img, bid, 0)
    variant = app_mod._add_regen_task(img, bid, 1)
    original, rebuilt = [json.loads(env.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
                         for tid in (same, variant)]
    assert original["workflow"]["6"]["inputs"]["height"] == 1536
    assert original["workflow"]["9"]["inputs"]["images"] == ["8", 0]
    assert rebuilt["workflow"]["6"] == workflow["6"]
    assert rebuilt["workflow"]["7"]["inputs"]["seed"] == 1


def test_extreme_krea_canvas_keeps_multistage_output_and_orientation():
    eff = {**core.DEFAULTS, "outW": 3072, "outH": 1024, "upPasses": 3, "upPassFactor": 1.25,
           "loraMode": "none"}
    row = {"name": "wide scene", "prompt": "station", "neg": "", "seed": 1}
    snap, _ = core.freeze_plan(row, eff, [], {})
    workflow = snap["workflow"]
    assert workflow["6"]["inputs"] == {"width": 1152, "height": 512, "batch_size": 1}
    assert workflow["12"]["inputs"] == {
        "samples": ["7", 0], "upscale_method": "nearest-exact", "width": 3072, "height": 1024,
        "crop": "center"}
    assert (snap["fw"], snap["fh"]) == (3840, 1280)
    assert sum(node["class_type"] == "KSampler" for node in workflow.values()) == 3


def test_regen_ratio_no_1to1_fallback(env):
    """画幅直接读快照比例，不从输出宽高反推，也不因 >32 静默变 1:1。"""
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)
    task = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    snap = json.loads(task["snapshot"])
    img = {"id": 2, "w": 1824, "h": 2272, "seed": 1, "prompt": "girl", "neg": "bad",
           "name": "t0", "batch_id": bid, "snapshot": task["snapshot"], "loras": "[]"}
    tid = app_mod._add_regen_task(img, bid, 999)
    t2 = db.q("SELECT ratio, snapshot FROM tasks WHERE id=?", (tid,), one=True)
    assert t2["ratio"] == snap["ratio"] != "1:1"
    assert json.loads(t2["snapshot"])["bw"] == snap["bw"]


def test_regen_lora_jitter_reaches_workflow(env):
    """LoRA 权重扰动必须反映在真实工作流节点权重上。"""
    db = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"loraMode": "fixed", "loraFixed": [
             {"name": "A.safetensors", "weight": 0.5, "clipWeight": 0.2}]}), bid))
    core.freeze_batch(bid)
    task = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    img = {"id": 3, "w": 512, "h": 512, "seed": 1, "prompt": "girl", "neg": "bad",
           "name": "t0", "batch_id": bid, "snapshot": task["snapshot"], "loras": "[]"}
    tid = app_mod._add_regen_task(img, bid, 555, [{"name": "A.safetensors", "weight": 1.1, "clipWeight": 0.2}])
    s = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    lora_nodes = [v for v in s["workflow"].values() if v.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly")]
    assert any(abs(n["inputs"]["strength_model"] - 1.1) < 1e-6 for n in lora_nodes), lora_nodes


# ---------------------------------------------------------------- P0-02 双 LoRA 轴
def test_matrix_two_lora_axes_keep_base(env):
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"loraMode": "fixed",
                      "loraFixed": [{"name": "C.safetensors", "weight": 0.7, "clipWeight": 0.3}]}), bid))
    client = TestClient(app_mod.app)
    r = client.post("/api/matrix/run", json={
        "batch": bid, "promptId": ids[0],
        "axisX": {"key": "loraWeight", "values": [0.2, 0.8], "lora": "A.safetensors"},
        "axisY": {"key": "loraWeight", "values": [0.3, 0.9], "lora": "B.safetensors"},
    })
    assert r.status_code == 200, r.text
    cells = r.json()["cells"]
    assert len(cells) == 4
    seen = []
    for c in cells:
        t = db.q("SELECT snapshot FROM tasks WHERE id=?", (c["task"],), one=True)
        s = json.loads(t["snapshot"])
        names = [l["name"] for l in s["loras"]]
        assert names == ["C.safetensors", "A.safetensors", "B.safetensors"], names
        weights = {l["name"]: l["weight"] for l in s["loras"]}
        seen.append((weights["A.safetensors"], weights["B.safetensors"], weights["C.safetensors"]))
        # 工作流里也必须三个都在
        nodes = [v for v in s["workflow"].values() if v.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly")]
        assert len(nodes) == 3
        lora_names = [n["inputs"].get("lora_name") for n in nodes]
        assert set(lora_names) == {"A.safetensors", "B.safetensors", "C.safetensors"}
    assert sorted(seen) == sorted([(0.2, 0.3, 0.7), (0.2, 0.9, 0.7), (0.8, 0.3, 0.7), (0.8, 0.9, 0.7)])


def test_matrix_conflict_axes_rejected(env):
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 1)
    client = TestClient(app_mod.app)
    r = client.post("/api/matrix/run", json={
        "batch": bid, "promptId": ids[0],
        "axisX": {"key": "loraWeight", "values": [0.2], "lora": "A.safetensors"},
        "axisY": {"key": "loraWeight", "values": [0.3], "lora": "A.safetensors"},
    })
    assert r.status_code == 400


def test_matrix_transaction_rollback(env):
    """单元格入库中途失败时，不能留下半个矩阵（真实触发器制造约束失败）。"""
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 1)
    before = db.q("SELECT COUNT(*) n FROM tasks", one=True)["n"]
    idx0 = (db.q("SELECT COALESCE(MAX(idx),-1) m FROM tasks WHERE batch_id=?", (bid,), one=True)["m"] or -1) + 1
    with db.conn() as c:
        c.execute(f"""CREATE TRIGGER boom BEFORE INSERT ON tasks
                      WHEN NEW.idx = {idx0 + 2} BEGIN SELECT RAISE(ABORT,'boom'); END""")
    client = TestClient(app_mod.app)
    r = client.post("/api/matrix/run", json={
        "batch": bid, "promptId": ids[0],
        "axisX": {"key": "cfg", "values": [1, 2]},
        "axisY": {"key": "steps", "values": [4, 6]},
    })
    assert r.status_code == 500
    after = db.q("SELECT COUNT(*) n FROM tasks", one=True)["n"]
    assert after == before, "失败后仍写入了单元格"
    assert db.q("SELECT COUNT(*) n FROM matrices", one=True)["n"] == 0


# ---------------------------------------------------------------- P0-03 取消排队
def test_cancel_pending_uses_prompt_id(env, monkeypatch):
    db = env
    bid, ids = _batch(db, 2)
    db.x("UPDATE tasks SET status='submitted', prompt_id='p1', client_id=? WHERE id=?", (core.CLIENT_ID, ids[0]))
    db.x("UPDATE tasks SET status='submitted', prompt_id='p2', client_id=? WHERE id=?", (core.CLIENT_ID, ids[1]))

    other = [1, "px", {}, {"client_id": "qwen"}, []]
    f = FakeComfy(pending=[[1, "p1", {}, {"client_id": core.CLIENT_ID}, []], other])
    monkeypatch.setattr(core, "comfy", f)
    res = core.Scheduler().cancel_pending()
    assert res["deleted"] == 1
    assert f.deleted == [["p1"]], f.deleted        # 必须是 prompt_id，不是队列序号
    assert db.q("SELECT status FROM tasks WHERE id=?", (ids[0],), one=True)["status"] == "cancelled"
    assert db.q("SELECT status FROM tasks WHERE id=?", (ids[1],), one=True)["status"] == "submitted"


def test_cancel_pending_not_marked_when_still_queued(env, monkeypatch):
    """删除后队列里仍在 → 不能标 cancelled。"""
    db = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE tasks SET status='submitted', prompt_id='p9', client_id=? WHERE id=?", (core.CLIENT_ID, ids[0]))

    class Stubborn(FakeComfy):
        def __call__(self, path, payload=None, timeout=60):
            if path == "/queue" and payload and payload.get("delete"):
                return {}          # 假装删了，但队列没变
            return super().__call__(path, payload, timeout)

    monkeypatch.setattr(core, "comfy", Stubborn(pending=[[5, "p9", {}, {"client_id": core.CLIENT_ID}, []]]))
    res = core.Scheduler().cancel_pending()
    assert res["deleted"] == 0 and res["stillQueued"] == 1
    assert db.q("SELECT status FROM tasks WHERE id=?", (ids[0],), one=True)["status"] == "submitted"


# ---------------------------------------------------------------- P0-04 超时
def test_timeout_marks_recovery_when_unknown(env, monkeypatch):
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)

    class NoHistory(FakeComfy):
        def __call__(self, path, payload=None, timeout=60):
            if path.startswith("/history/"):
                return {}
            return super().__call__(path, payload, timeout)

    f = NoHistory()
    monkeypatch.setattr(core, "comfy", f)
    monkeypatch.setattr(core, "EXEC_TIMEOUT", 1)
    sch = core.Scheduler()
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    sch._run_task(row, ["A.safetensors"], {})
    st = db.q("SELECT status FROM tasks WHERE id=?", (ids[0],), one=True)["status"]
    assert st == "recovery_required", st


def test_poll_state(env, monkeypatch):
    monkeypatch.setattr(core, "comfy", FakeComfy(running=[[0, "r1", {}, {}, []]],
                                                 pending=[[1, "q1", {}, {}, []]]))
    sch = core.Scheduler()
    assert sch._poll_state("r1") == "running"
    assert sch._poll_state("q1") == "pending"
    assert sch._poll_state("zzz") == "unknown"


# ---------------------------------------------------------------- P0-05 显存
def test_free_vram_blocks_pending_other_client(env, monkeypatch):
    monkeypatch.setattr(core, "comfy", FakeComfy(pending=[[1, "p", {}, {"client_id": "qwen"}, []]]))
    r = core.free_vram(True)
    assert r["ok"] is False and r["pending"] == 1


def test_free_vram_blocks_running(env, monkeypatch):
    monkeypatch.setattr(core, "comfy", FakeComfy(running=[[0, "r", {}, {}, []]]))
    assert core.free_vram(True)["ok"] is False


def test_free_vram_disconnected(env, monkeypatch):
    f = FakeComfy()
    f.raise_queue = True
    monkeypatch.setattr(core, "comfy", f)
    r = core.free_vram(True)
    assert r["ok"] is False and f.freed == 0


def test_free_vram_ok_when_idle(env, monkeypatch):
    f = FakeComfy()
    monkeypatch.setattr(core, "comfy", f)
    assert core.free_vram(True)["ok"] is True and f.freed == 1


# ---------------------------------------------------------------- P0-06 任务范围
def test_append_preserves_full_batch_and_freezes_foreign_task(env):
    first_batch, original = _batch(env, 2)
    second_batch, added = _batch(env, 2)
    env.x("UPDATE batches SET overrides=? WHERE id=?", ('{"steps": 13}', second_batch))
    sch = core.Scheduler()
    sch.thread = threading.current_thread()
    sch.running_batch = first_batch
    sch.mode = "running"
    assert sch.run_batch(second_batch, added[:1])["ok"]
    assert sch.scope_ids is None
    for expected in (original[0], added[0], original[1]):
        row = sch._next_task(first_batch, 2)
        assert row["id"] == expected
        if expected == added[0]:
            assert json.loads(row["snapshot"])["steps"] == 13
        env.x("UPDATE tasks SET status='completed' WHERE id=?", (expected,))
    assert sch._next_task(first_batch, 2) is None


def test_priority_reorders_waiting_tasks_without_changing_scope(env, monkeypatch):
    from fastapi.testclient import TestClient

    bid, tasks = _batch(env, 6)
    _, foreign = _batch(env, 1)
    original, first, running, second, newest, claimed = tasks
    env.x("UPDATE tasks SET status='running' WHERE id=?", (running,))
    sch = core.Scheduler()
    sch.running_batch = bid
    sch.current_task = running
    sch.claimed_task = claimed
    sch.mode = "running"
    monkeypatch.setattr(app_mod, "SCH", sch)
    client = TestClient(app_mod.app)

    marked = client.post("/api/tasks/priority", json={"ids": [second, first, running, claimed, foreign[0], first],
                                                     "prioritize": True}).json()
    assert marked == {"ok": True, "updated": 3, "skipped": 2, "inScope": 2}
    assert client.post("/api/tasks/priority", json={"ids": [newest], "prioritize": True}).json()["updated"] == 1
    assert sch._next_task(bid, 2)["id"] == newest
    assert client.post("/api/tasks/priority", json={"ids": [newest], "prioritize": False}).json()["updated"] == 1
    assert sch._next_task(bid, 2)["id"] == first
    brief = client.get(f"/api/tasks?batch={bid}&brief=true").json()["items"]
    assert {row["id"] for row in brief if row["priority"]} == {first, second}
    assert env.q("SELECT status,priority FROM tasks WHERE id=?", (running,), one=True) == {
        "status": "running", "priority": 0}
    assert sch.current_task == running and sch.scope_ids is None
    for expected in (first, second, original, newest, claimed):
        assert sch._next_task(bid, 2)["id"] == expected
        env.x("UPDATE tasks SET status='completed' WHERE id=?", (expected,))
    assert sch._next_task(bid, 2) is None
    sch.appended_ids.update(foreign)
    assert sch._next_task(bid, 2)["id"] == foreign[0]


def test_save_drain_blocks_next_run_until_finished(env, monkeypatch):
    bid, ids = _batch(env)
    sch = core.Scheduler()
    sch.mode = "draining"
    entered = threading.Event()
    finish = threading.Event()

    def drain():
        entered.set()
        assert finish.wait(4)

    monkeypatch.setattr(sch, "_drain_saves", drain)
    worker = threading.Thread(target=sch._loop, args=(bid,))
    sch.thread = worker
    worker.start()
    try:
        assert entered.wait(2)
        assert sch.mode == "stopping"
        assert not sch.run_batch(bid, ids)["ok"]
        assert sch.thread is worker
    finally:
        finish.set()
        worker.join(4)
    assert not worker.is_alive() and sch.mode == "idle"


def test_run_batch_scope_only_selected(env, monkeypatch):
    db = env
    bid, ids = _batch(db, 3)

    captured = []

    class Done(FakeComfy):
        def __call__(self, path, payload=None, timeout=60):
            if path == "/prompt":
                captured.append(payload)
                pid = "pid-%d" % len(captured)
                self.history[pid] = {"status": {"status_str": "success"},
                                     "outputs": {"9": {"images": [{"filename": "x.png", "subfolder": "", "type": "output"}]}}}
                return {"prompt_id": pid}
            return super().__call__(path, payload, timeout)

    f = Done()
    monkeypatch.setattr(core, "comfy", f)
    sch = core.Scheduler()
    sch.run_batch(bid, [ids[1]])
    for _ in range(80):
        time.sleep(0.1)
        if sch.thread and not sch.thread.is_alive():
            break
    statuses = {r["id"]: r["status"] for r in db.q("SELECT id,status FROM tasks WHERE batch_id=?", (bid,))}
    assert statuses[ids[1]] == "completed"
    assert statuses[ids[0]] == "pending" and statuses[ids[2]] == "pending"
    assert len(captured) == 1


def test_retry_rejects_active_and_save_failed(env):
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 2)
    db.x("UPDATE tasks SET status='running' WHERE id=?", (ids[0],))
    db.x("UPDATE tasks SET status='save_failed' WHERE id=?", (ids[1],))
    client = TestClient(app_mod.app)
    assert client.post("/api/task/retry", json={"id": ids[0], "batch": bid}).status_code == 409
    assert client.post("/api/task/retry", json={"id": ids[1], "batch": bid}).status_code == 409


def test_update_task_requires_refreeze(env):
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)
    client = TestClient(app_mod.app)
    assert client.post("/api/tasks/update", json={"id": ids[0], "prompt": "changed"}).status_code == 409
    r = client.post("/api/tasks/update", json={"id": ids[0], "prompt": "changed", "refreeze": True})
    assert r.status_code == 200
    t = db.q("SELECT prompt, snapshot FROM tasks WHERE id=?", (ids[0],), one=True)
    assert t["prompt"] == "changed" and "changed" in json.loads(t["snapshot"])["finalPrompt"]


# ---------------------------------------------------------------- P1-01 落盘
def test_save_is_idempotent(env, monkeypatch):
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    snap = json.loads(row["snapshot"])
    f = FakeComfy()
    monkeypatch.setattr(core, "comfy", f)
    img = {"filename": "x.png", "subfolder": "", "type": "output"}
    sch = core.Scheduler()
    assert sch._save(row, snap, ids[0], img, snap["loras"], snap["seed"],
                     snap["bw"], snap["bh"], snap["finalPrompt"], snap["negative"], snap, 1.0)
    assert sch._save(row, snap, ids[0], img, snap["loras"], snap["seed"],
                     snap["bw"], snap["bh"], snap["finalPrompt"], snap["negative"], snap, 1.0)
    n = db.q("SELECT COUNT(*) n FROM images WHERE task_id=?", (ids[0],), one=True)["n"]
    assert n == 1, "重复补存产生了重复作品记录"


def test_safe_rejects_empty_outdir(env, monkeypatch, tmp_path):
    db = env
    db.set_settings({"outDir": ""})
    monkeypatch.chdir(tmp_path)
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    with pytest.raises(app_mod.HTTPException):
        app_mod._safe(str(tmp_path / "secret.txt"))


def test_metadata_has_current_attempt_and_sizes(env, monkeypatch):
    db = env
    bid, ids = _batch(db, 1)
    core.freeze_batch(bid)
    db.x("UPDATE tasks SET attempt_id='att-xyz' WHERE id=?", (ids[0],))
    row = db.q("SELECT * FROM tasks WHERE id=?", (ids[0],), one=True)
    snap = json.loads(row["snapshot"])
    monkeypatch.setattr(core, "comfy", FakeComfy())
    core.Scheduler()._save(row, snap, ids[0], {"filename": "x.png", "subfolder": "", "type": "output"},
                           snap["loras"], snap["seed"], snap["bw"], snap["bh"],
                           snap["finalPrompt"], snap["negative"], snap, 1.0)
    p = db.q("SELECT path FROM images WHERE task_id=?", (ids[0],), one=True)["path"]
    with Image.open(p) as im:
        meta = json.loads(im.text["krea_studio"])["krea_studio"]
        assert meta["attempt_id"] == "att-xyz"
        assert meta["planned_size"] == [snap["fw"], snap["fh"]]
        assert meta["actual_size"] == list(im.size)
        assert "krea_workflow" in im.text


# ---------------------------------------------------------------- 交互整改：参数 → 真实工作流
def test_lora_weights_reach_workflow_after_freeze(env):
    """检查器改 LoRA 权重后，冻结出的工作流节点权重必须一致。"""
    db = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"loraMode": "fixed", "loraFixed": [
             {"name": "A.safetensors", "weight": 0.37, "clipWeight": 0.3},
             {"name": "B.safetensors", "weight": 0.82, "clipWeight": 0}]}), bid))
    core.freeze_batch(bid)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])
    nodes = [v for v in snap["workflow"].values() if v.get("class_type") in ("LoraLoader", "LoraLoaderModelOnly")]
    got = {n["inputs"]["lora_name"]: (n["inputs"]["strength_model"], n["inputs"].get("strength_clip")) for n in nodes}
    assert got["A.safetensors"][0] == 0.37
    assert got["B.safetensors"][0] == 0.82


def test_cfg_and_up_cfg_reach_workflow(env):
    """CFG / 二段 CFG / 二段步数必须分别进入 KSampler 与 KSamplerAdvanced。"""
    db = env
    bid, ids = _batch(db, 1)
    db.x("UPDATE batches SET overrides=? WHERE id=?",
         (json.dumps({"cfg": 1.25, "upCfg": 0.9, "upSteps": 6, "up": 2}), bid))
    core.freeze_batch(bid)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])
    ks = [v for v in snap["workflow"].values() if v.get("class_type") == "KSampler"][0]
    adv = [v for v in snap["workflow"].values() if v.get("class_type") == "KSamplerAdvanced"]
    assert abs(ks["inputs"]["cfg"] - 1.25) < 1e-6
    if adv:
        assert abs(adv[0]["inputs"]["cfg"] - 0.9) < 1e-6
        assert adv[0]["inputs"]["steps"] == 6


def test_run_rejects_unknown_sampler(env, monkeypatch):
    """采样器不在可用列表时拒绝提交，禁止静默替换。"""
    from fastapi.testclient import TestClient
    db = env
    bid, ids = _batch(db, 1)
    monkeypatch.setattr(core, "capabilities", lambda force=False: {
        "samplers": ["euler"], "schedulers": ["simple"],
        "samplers_advanced": ["euler"], "schedulers_advanced": ["simple"], "stale": False})
    db.set_settings({"sampler": "not_a_sampler"})
    client = TestClient(app_mod.app)
    r = client.post("/api/run", json={"batch": bid})
    assert r.status_code == 400
    assert "not_a_sampler" in r.text
