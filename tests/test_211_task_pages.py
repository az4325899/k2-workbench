"""任务中心的跨页筛选、增量刷新、勾选和批次操作。"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def queue(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "bootstrap.db"))
    import core
    from task_pages import router

    db = core.DBH(str(tmp_path / "pages.db"))
    monkeypatch.setattr(core, "DB", db)
    db.x("UPDATE batches SET name='Snow 斜阳' WHERE id=1")
    db.x("INSERT INTO batches(name) VALUES('second')")
    db.many("INSERT INTO tasks(batch_id,idx,name,status,prompt,snapshot) VALUES(1,?,?,'pending','secret','workflow')",
            [(i, f"scene-{i}") for i in range(1, 207)])
    app = FastAPI()
    app.include_router(router)
    return db, TestClient(app)


def test_page_bounds_and_delta(queue):
    db, client = queue
    url = "/api/tasks/page"
    first = client.get(url).json()
    assert first["total"] == 206 and first["pages"] == 3 and len(first["items"]) == first["pageSize"] == 100
    assert first["order"] == list(range(206, 106, -1))
    assert not (set(first["items"][0]) & {"snapshot", "prompt", "neg", "overrides"})
    assert client.get(url, params={"page": 200}).json()["order"] == [6, 5, 4, 3, 2, 1]
    assert client.get(url, params={"page": 0}).status_code == 422
    assert client.get(url, params={"status": "invalid"}).status_code == 400
    cache = {"known": first["versions"], "selected": [206, 20, 2]}
    assert client.post(url, json=cache).json()["items"] == []
    db.x("UPDATE tasks SET status='saving' WHERE id=206")
    db.x("DELETE FROM tasks WHERE id IN (205,2)")
    changed = client.post(url, json=cache).json()
    assert [row["id"] for row in changed["items"]] == [206, 106]
    assert changed["counts"]["active"] == 1 and changed["total"] == 204
    assert [row["id"] for row in changed["selected"]] == [20]
    assert 205 not in changed["order"]


def test_filter_search_and_order_are_global(queue):
    db, client = queue
    db.x("UPDATE tasks SET priority=9 WHERE id=202")
    db.x("UPDATE tasks SET error='VAE 缺失 100%_' WHERE id=1")
    db.x("UPDATE tasks SET status='draft',name='fix' WHERE id=12")
    db.x("UPDATE tasks SET status='failed' WHERE id=4")
    db.x("UPDATE tasks SET status='interrupted' WHERE id=5")
    db.x("UPDATE tasks SET status='recovery_required',prompt_id='TOKEN' WHERE id=10")
    db.x("UPDATE tasks SET status='save_failed' WHERE id=11")
    db.x("UPDATE tasks SET batch_id=2 WHERE id=6")

    def page(**kw):
        return client.get("/api/tasks/page", params=kw).json()

    pending = page(status="pending")
    assert pending["order"][:3] == [202, 1, 2]
    assert pending["counts"]["needs_fix"] == 4 and pending["counts"]["issues"] == 6
    assert page(status="issues")["order"] == [12, 11, 10, 5, 4, 1]
    assert page(q="snow 斜阳 vae %_")["order"] == [1]
    assert page(q="token")["counts"]["issues"] == 1
    assert page(q="#1")["order"] == [1]
    assert page(q="scene-2", batch=1, status="pending")["order"][0] == 202
    assert page(q="#" + "9" * 90)["total"] == 0
    assert page(batch=1)["total"] == 205
    assert page(batch=2)["order"] == [6]


def test_select_matches_and_retry_not_limited_to_visible_page(queue):
    db, client = queue
    db.x("UPDATE tasks SET status='failed' WHERE id<=145")
    db.x("UPDATE tasks SET status='interrupted',batch_id=2 WHERE id=147")
    db.x("UPDATE tasks SET status='save_failed' WHERE id=148")
    db.x("UPDATE tasks SET status='save_failed',batch_id=2 WHERE id=149")
    db.x("UPDATE tasks SET status='submitting' WHERE id=150")
    db.x("UPDATE tasks SET status='saving' WHERE id=151")
    summary = client.get("/api/tasks/page?status=pending").json()
    assert summary["retryBatch"] is None and summary["saveBatches"] == [1, 2]
    summary = client.get("/api/tasks/page?batch=1&status=pending").json()
    assert summary["retryBatch"] == 1 and summary["saveBatches"] == [1]
    all_items = client.get("/api/tasks/selection").json()["items"]
    assert len(all_items) == 204 and set(all_items[0]) == {"id", "batch_id", "status", "priority"}
    selected = client.get("/api/tasks/selection?status=failed&q=snow").json()["items"]
    retry = client.get("/api/tasks/selection?mode=retry&batch=1").json()["items"]
    assert selected == retry and len(retry) == 145
    assert all(item["batch_id"] == 1 for item in retry)
    page2 = client.post("/api/tasks/page?status=failed&page=2", json={"selected": [1, 145, 152]}).json()
    assert len(page2["items"]) == 45 and {r["id"] for r in page2["selected"]} == {1, 145}
