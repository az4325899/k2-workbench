"""画廊检索与磁盘改名，所有写入仅使用临时文件。"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app
import core


@pytest.fixture
def gallery(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "gallery.db"))
    monkeypatch.setattr(app, "DB", db)
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app, "notes", lambda: {"Flower.safetensors": {"zh": "花梦"}})
    folder = tmp_path / "gallery"
    folder.mkdir()
    monkeypatch.setattr(core, "OUT_ROOT", str(folder))
    monkeypatch.setattr(app, "TRASH_DIR", str(folder / "_trash"))
    group = {"id": 9, "name": "逆光碎闪", "items": [{"name": "Flower.safetensors"}], "imageId": 3275}
    db.set_settings({"outDir": str(folder), "loraPresets": [group]})
    path = folder / "原图_特写.png"
    small = folder / "_thumbs" / "原图_特写.jpg"
    small.parent.mkdir()
    Image.new("RGB", (16, 9), "blue").save(path)
    Image.new("RGB", (8, 4), "blue").save(small)
    db.x("INSERT INTO tasks(id,batch_id,name,prompt,status,out_path) VALUES(8697,1,?,?,?,?)",
         ("窗边", "原始中文提示词", "completed", str(path)))
    db.x("INSERT INTO tasks(id,batch_id,name) VALUES(8701,2,'作品3275 LoRA组合')")
    db.x("INSERT INTO images(id,batch_id,task_id,seed,path,thumb,loras,prompt,snapshot) "
         "VALUES(3275,1,8697,522739987,?,?,?,?,?)",
         (str(path), str(small), json.dumps(group["items"]), "Two Cherry Stems", '{"steps":8}'))
    db.x("INSERT INTO images(id,batch_id,task_id,seed,path,loras,prompt) "
         "VALUES(4000,2,8701,3275,?,?,?)", (str(folder / "原图X特写.png"), "broken", "Another scene"))
    return TestClient(app.app), db, path, small


def test_gallery_exact_and_text_filters(gallery):
    client, db, path, _ = gallery

    def find(query, **opt):
        page = client.get("/api/images", params={"scope": "all", "q": query, "compact": 2, **opt}).json()
        return [row["id"] for row in page["items"]]

    for term in ("3275", "#3275", "作品3275", " 作品 #3275 ", "id:3275", "任务8697", "task:8697",
                 " seed:522739987 ", "522739987", "种子：522739987", "窗边", "原始中文", "cherry stems",
                 "flower", "花梦", "逆光碎闪", "原图_特写", path.name, "文件名:原图_"):
        assert find(term) == [3275], term
    assert find("种子3275") == [4000]
    assert find("作品3275 LoRA组合") == [4000]
    assert find("#3275", scope="batch", batch=2) == []
    assert find("逆光", lora_group=9, limit=1) == [3275]
    assert find("逆光", lora_group=9, offset=1) == []
    assert find("逆光", fav=1) == []
    assert find("gallery") == []  # 父目录不是图片名
    assert find("%") == []
    assert find("9" * 100) == []
    assert find("   ") == [4000, 3275]


def test_rename_real_file_and_references(gallery):
    client, db, path, small = gallery
    cache = small.parent / "lg1280" / small.name
    cache.parent.mkdir()
    cache.write_bytes(small.read_bytes())
    data = path.read_bytes()
    before = db.q("SELECT * FROM images WHERE id=3275", one=True)
    assert client.post("/api/image/rate", json={"id": 3275, "rating": 5, "fav": True}).is_success
    target = path.with_name("清晨 100%_01.png")
    reply = client.post("/api/image/rename", json={"id": 3275, "name": target.name, "expectedName": path.name})
    assert reply.status_code == 200, reply.text
    assert not path.exists() and target.read_bytes() == data
    assert not small.exists() and not cache.exists()
    for jpg in (small, cache):
        assert jpg.with_name(target.stem + ".jpg").exists()
    for group in ("5星", "喜欢"):
        copies = list((path.parent / "作品分类" / group).glob("*.png"))
        assert len(copies) == 1 and "清晨" in copies[0].name and copies[0].read_bytes() == data
    row = db.q("SELECT * FROM images WHERE id=3275", one=True)
    assert row["path"] == str(target) and row["rating"] == 5 and row["fav"] == 1
    for key in ("id", "task_id", "seed", "snapshot", "loras", "prompt"):
        assert before[key] == row[key]
    assert db.q("SELECT name,out_path FROM tasks WHERE id=8697", one=True) == {"name": "窗边", "out_path": str(target)}
    assert client.get("/api/image/detail?id=3275").json()["image"]["path"] == str(target)
    assert client.get("/api/thumb?id=3275").is_success
    assert client.get("/api/full?id=3275").content == data
    assert client.get("/api/images", params={"scope": "all", "q": "清晨 100%_"}).json()["total"] == 1
    stale = client.post("/api/image/rename", json={"id": 3275, "name": "新", "expectedName": path.name})
    assert stale.status_code == 409
    assert client.post("/api/image/rename", json={"id": 3275, "name": target.stem}).is_success
    deleted = client.post("/api/image/delete", json={"ids": [3275]}).json()
    assert deleted["trashed"] == 1
    assert client.post("/api/image/restore", json={"ids": deleted["trashIds"]}).json()["restored"] == 1
    assert target.read_bytes() == data


@pytest.mark.parametrize("bad", ["", "  ", "..", "../outside", "..\\outside", "C:abc", "a/b", "aux",
                                  "LPT1.foo", "CON", "bad|name", "x\nz", "end.", "x" * 256, "换格式.jpg"])
def test_invalid_names_do_not_touch_any_files(gallery, bad):
    client, _, path, small = gallery
    assert client.post("/api/image/rename", json={"id": 3275, "name": bad}).status_code == 422
    assert path.is_file() and small.is_file()


def test_no_overwrite_and_rollback(gallery, monkeypatch):
    client, db, path, small = gallery
    target = path.with_name("已有.png")
    target.write_bytes(b"existing")
    assert client.post("/api/image/rename", json={"id": 3275, "name": "已有"}).status_code == 409
    assert target.read_bytes() == b"existing"
    move = app._move_image_part

    def fail_second(src, dst):
        if Path(src) == small:
            raise PermissionError("in use")
        move(src, dst)

    monkeypatch.setattr(app, "_move_image_part", fail_second)
    assert client.post("/api/image/rename", json={"id": 3275, "name": "新名字"}).status_code == 409
    assert path.is_file() and small.is_file() and not path.with_name("新名字.png").exists()
    assert db.q("SELECT path FROM images WHERE id=3275", one=True)["path"] == str(path)


def test_shared_files_busy_tasks_and_unrelated_task_output(gallery):
    client, db, path, small = gallery
    data = {"id": 3275, "name": "新名字"}
    db.x("UPDATE images SET path=? WHERE id=4000", (str(path),))
    assert client.post("/api/image/rename", json=data).status_code == 409
    db.x("DELETE FROM images WHERE id=4000")
    db.x("UPDATE tasks SET status='saving',out_path='other.png' WHERE id=8697")
    assert client.post("/api/image/rename", json=data).status_code == 409
    db.x("UPDATE tasks SET status='completed' WHERE id=8697")
    assert client.post("/api/image/rename", json=data).is_success
    assert db.q("SELECT out_path FROM tasks WHERE id=8697", one=True)["out_path"] == "other.png"
    assert path.with_name("新名字.png").exists() and small.with_name("新名字.jpg").exists()


def test_untrusted_path_and_missing_original(gallery):
    client, db, path, _ = gallery
    outside = path.parent.parent / "outside.png"
    outside.write_bytes(path.read_bytes())
    data = {"id": 3275, "name": "new"}
    db.x("UPDATE images SET path=? WHERE id=3275", (str(outside),))
    assert client.post("/api/image/rename", json=data).status_code == 403
    assert outside.exists()
    db.x("UPDATE images SET path=? WHERE id=3275", (str(path.with_name("missing.png")),))
    assert client.post("/api/image/rename", json=data).status_code == 404
    assert client.post("/api/image/rename", json={**data, "id": 5678}).status_code == 404


def test_rename_after_database_failure_restores_paths(gallery):
    _, db, path, small = gallery
    db.x("CREATE TRIGGER fail_update BEFORE UPDATE OF path ON images BEGIN SELECT RAISE(ABORT,'test'); END")
    client = TestClient(app.app, raise_server_exceptions=False)
    assert client.post("/api/image/rename", json={"id": 3275, "name": "new"}).status_code == 500
    assert path.exists() and small.exists()
    assert not path.with_name("new.png").exists() and not small.with_name("new.jpg").exists()
    assert db.q("SELECT out_path FROM tasks WHERE id=8697", one=True)["out_path"] == str(path)
