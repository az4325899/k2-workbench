# -*- coding: utf-8 -*-
"""中断当前任务：不丢任务，状态回到 pending 并保留快照。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402


class FakeComfy:
    def __call__(self, path, payload=None, timeout=60):
        if path == "/interrupt":
            return {}
        if path == "/queue":
            return {"queue_running": [], "queue_pending": []}
        return {}


def test_cancel_current_requeues(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(core, "comfy", FakeComfy())
    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,snapshot,created_at) "
               "VALUES(?,'0','t','p','running','{}',0)", (bid,))
    sch = core.Scheduler()
    sch.current_prompt = "pid-1"
    sch.current_task = tid
    r = sch.cancel_current()
    assert r["ok"] and r.get("requeued") is True
    row = db.q("SELECT status, prompt_id FROM tasks WHERE id=?", (tid,), one=True)
    assert row["status"] == "pending"
    assert row["prompt_id"] is None
