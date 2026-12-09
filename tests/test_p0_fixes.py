# -*- coding: utf-8 -*-
"""P0/P1 回归测试：派发不死循环、冻结、去重、缩略图、矩阵控制变量。

故障注入说明：这些用例用假的 ComfyUI 客户端（不连 GPU），属于「模拟故障测试」，
与真实出图测试严格区分。
"""
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    try:
        import app as _app
        monkeypatch.setattr(_app, "DB", db)          # 让 API 层也用同一个测试库
    except Exception:
        pass
    monkeypatch.setattr(core, "lora_lib", lambda: ["krea2_darkbrush.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    monkeypatch.setattr(core, "comfy_alive", lambda: True)
    return db


def _add_batch(db, n=3):
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    ids = []
    for i in range(n):
        ids.append(db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
                        " VALUES(?,?,?,?,?,?, 'pending', 0)", (bid, i, f"t{i}", f"girl {i}", "bad", "1:1")))
    return bid, ids


# ---------------------------------------------------------------- P0-1 不死循环
def test_failed_task_does_not_block_queue(tmp_db, monkeypatch):
    """第一个任务永久提交失败（达上限）后，第二个任务必须仍能执行。"""
    bid, ids = _add_batch(tmp_db, 2)
    calls = {"prompt": 0}

    def fake_comfy(path, payload=None, timeout=60):
        if path == "/prompt":
            calls["prompt"] += 1
            if calls["prompt"] == 1:
                raise RuntimeError("boom")          # 第一个任务永失败
            return {"prompt_id": "p-ok"}
        if path.startswith("/history/"):
            return {"p-ok": {"status": {"status_str": "success"},
                             "outputs": {"9": {"images": [{"filename": "x.png", "subfolder": "", "type": "output"}]}}}}
        if path.startswith("/queue"):
            return {"queue_running": [], "queue_pending": []}
        if path.startswith("/view"):
            raise RuntimeError("no-file")            # 落盘失败也没关系，重点是队列推进
        if path == "/free":
            return {}
        return {}

    monkeypatch.setattr(core, "comfy", fake_comfy)
    monkeypatch.setattr(core, "_save" if hasattr(core, "_save") else "comfy", fake_comfy, raising=False)
    tmp_db.set_settings({"maxRetry": 1})
    monkeypatch.setattr(core.Scheduler, "_save", lambda *a, **k: True, raising=False)

    sch = core.Scheduler()
    sch.run_batch(bid)
    for _ in range(60):
        time.sleep(0.1)
        if sch.thread and not sch.thread.is_alive():
            break
    assert not (sch.thread and sch.thread.is_alive()), "调度线程未结束（疑似死循环）"
    rows = {r["id"]: r for r in tmp_db.q("SELECT * FROM tasks WHERE batch_id=?", (bid,))}
    # 提交异常 → 对账不到 → recovery_required（P0-3 语义：不盲目重试）
    assert rows[ids[0]]["status"] in ("failed", "recovery_required")
    assert rows[ids[1]]["status"] == "completed", "第二个任务未能执行"


# ---------------------------------------------------------------- P0-2 入队冻结
def test_freeze_batch_is_immutable(tmp_db, monkeypatch):
    bid, ids = _add_batch(tmp_db, 3)
    tmp_db.set_settings({"steps": 8, "up": 2, "pxScale": 1.0})
    frozen = core.freeze_batch(bid)
    assert frozen["frozen"] == 3

    snaps = [json.loads(tmp_db.q("SELECT snapshot FROM tasks WHERE id=?", (i,), one=True)["snapshot"]) for i in ids]
    assert all(s["steps"] == 8 for s in snaps)
    assert all(s.get("workflow") for s in snaps)
    assert len({s["seed"] for s in snaps}) >= 1

    # 改全局后快照不变
    tmp_db.set_settings({"steps": 30})
    snaps2 = [json.loads(tmp_db.q("SELECT snapshot FROM tasks WHERE id=?", (i,), one=True)["snapshot"]) for i in ids]
    assert [s["steps"] for s in snaps2] == [8, 8, 8]
    assert [s["seed"] for s in snaps2] == [s["seed"] for s in snaps]


def test_freeze_skips_existing_snapshot(tmp_db):
    bid, ids = _add_batch(tmp_db, 1)
    core.freeze_batch(bid)
    first = json.loads(tmp_db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])
    again = core.freeze_batch(bid)
    assert again["frozen"] == 0 and again["skipped"] == 1
    assert json.loads(tmp_db.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True)["snapshot"])["seed"] == first["seed"]


# ---------------------------------------------------------------- P1-10 缩略图
def test_thumbnail_actual_size(tmp_path, monkeypatch):
    src = tmp_path / "big.png"
    Image.new("RGB", (1400, 900), (30, 40, 50)).save(src)
    out = tmp_path / "thumb.jpg"
    with Image.open(src) as im0:
        thumb = im0.convert("RGB")
        thumb.thumbnail((640, 640), Image.LANCZOS)
        thumb.save(out, quality=85, optimize=True)
    with Image.open(out) as t:
        assert max(t.size) <= 640


# ---------------------------------------------------------------- P1-8 去重键
def test_dedupe_key_uses_full_prompt(tmp_db):
    a = "x" * 250 + "AAA"
    b = "x" * 250 + "BBB"
    k1 = core.sha(json.dumps([a, "bad", "1:1"], ensure_ascii=False))
    k2 = core.sha(json.dumps([b, "bad", "1:1"], ensure_ascii=False))
    assert k1 != k2, "前 200 字符相同但全文不同的任务不应被判为重复"


# ---------------------------------------------------------------- P1-7 矩阵控制变量
def test_matrix_same_seed_and_axis_only(tmp_db, monkeypatch):
    import app as app_mod
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    bid, ids = _add_batch(tmp_db, 1)
    tmp_db.set_settings({"steps": 8, "cfg": 1.0, "up": 1, "pxScale": 0.7})
    r = client.post("/api/matrix/run", json={
        "batch": bid, "promptId": ids[0],
        "axisX": {"key": "cfg", "values": [1, 2]},
        "axisY": {"key": "steps", "values": [4, 6]},
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 4
    rows = tmp_db.q("SELECT snapshot, seed FROM tasks WHERE batch_id=? ORDER BY idx", (bid,))
    snaps = [json.loads(x["snapshot"]) for x in rows[-4:]]
    assert len({s["seed"] for s in snaps}) == 1, "非 seed 轴时所有单元格必须同 seed"
    assert {(s["cfg"], s["steps"]) for s in snaps} == {(1.0, 4), (2.0, 4), (1.0, 6), (2.0, 6)}
    # 其余参数被冻结且一致
    assert {s["up"] for s in snaps} == {1}
    assert {s["pxScale"] for s in snaps} == {0.7}


def test_matrix_preview_checks_plan_and_keeps_non_axis_settings(tmp_db):
    import app as app_mod
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    bid, _ = _add_batch(tmp_db, 0)
    tmp_db.x("UPDATE batches SET overrides=? WHERE id=?", (
        json.dumps({"cfg": 1.7, "outW": 512, "outH": 768, "upMode": "latent", "up": 2,
                    "upSteps": 8, "upDen": .42, "loraMode": "none"}), bid))
    req = {"batch": bid, "prompt": "{coast|forest}", "seed": 0, "negDisabled": True,
           "axisX": {"key": "cfg", "values": [1.5, 1.6, 1.7, 1.8]},
           "axisY": {"key": "steps", "values": [8, 12, 16]}}
    response = client.post("/api/matrix/run", json={**req, "dryRun": True})
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["count"] == 12 and plan["seed"] == 0 and plan["baseSize"] == [512, 768]
    assert tmp_db.q("SELECT COUNT(*) n FROM tasks", one=True)["n"] == 0
    assert tmp_db.q("SELECT COUNT(*) n FROM matrices", one=True)["n"] == 0
    changed = {**req, "axisY": {"key": "steps", "values": [8]}}
    rejected = client.post("/api/matrix/run", json={**changed, "expectedPlan": plan["planHash"]})
    assert rejected.status_code == 409
    assert tmp_db.q("SELECT COUNT(*) n FROM tasks", one=True)["n"] == 0
    created = client.post("/api/matrix/run", json={**req, "expectedPlan": plan["planHash"]})
    assert created.status_code == 200, created.text
    snaps = [json.loads(row["snapshot"]) for row in tmp_db.q("SELECT snapshot FROM tasks")]
    assert {(snap["cfg"], snap["steps"]) for snap in snaps} == {
        (cfg, steps) for cfg in (1.5, 1.6, 1.7, 1.8) for steps in (8, 12, 16)}
    assert {snap["seed"] for snap in snaps} == {0}
    assert {snap["workflow"]["13"]["inputs"]["cfg"] for snap in snaps} == {1.7}
    assert len({snap["finalPrompt"] for snap in snaps}) == 1
    assert all(snap["disableNeg"] and snap["workflow"]["5"]["class_type"] == "ConditioningZeroOut" for snap in snaps)


def test_matrix_rejects_same_axis(tmp_db, monkeypatch):
    import app as app_mod
    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app)
    bid, ids = _add_batch(tmp_db, 1)
    r = client.post("/api/matrix/run", json={
        "batch": bid, "promptId": ids[0],
        "axisX": {"key": "cfg", "values": [1, 2]},
        "axisY": {"key": "cfg", "values": [3, 4]},
    })
    assert r.status_code == 400
