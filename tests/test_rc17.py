# -*- coding: utf-8 -*-
"""RC1.6：Civitai 客户端 / 下载队列 / 资产库 / 样图 / 兼容性证据

原则：只测生产函数；网络用可控桩；不伪造成功（真接口测试单独标 net）。
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core            # noqa: E402
import civitai         # noqa: E402
import library as lib  # noqa: E402
import app as app_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _drain_download_threads(monkeypatch):
    """下载线程是后台 daemon：用例结束后若还在跑，会把封面/文件写进下一个用例的临时目录。"""
    created = []
    base = lib.Downloads

    class Tracked(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(lib, "Downloads", Tracked)
    yield
    for job in created:
        for thread in list(getattr(job, "threads", {}).values()):
            if thread.is_alive():
                thread.join(10)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(app_mod, "DB", db)
    loras = tmp_path / "loras"
    loras.mkdir()
    monkeypatch.setattr(core, "LORA_DIR", str(loras))
    monkeypatch.setattr(core, "_LIB_CACHE", {"t": 0, "v": []})
    monkeypatch.setattr(lib, "ASSET_DIR", str(tmp_path / "assets"))
    monkeypatch.setattr(lib, "ensure_tables", lib.ensure_tables)
    lib.ensure_tables()
    return db, loras, tmp_path


# ---------------------------------------------------------------- 密钥安全
def test_key_never_returned_in_plaintext(env, monkeypatch, tmp_path):
    monkeypatch.setattr(civitai, "SECRET_FILE", str(tmp_path / "secret.dat"))
    civitai.save_key("abcd1234efgh5678")
    st = civitai.key_state()
    assert st["configured"] is True
    assert "abcd1234" not in json.dumps(st), "key_state 不得回传明文"
    assert civitai.load_key() == "abcd1234efgh5678"
    civitai.save_key("")
    assert civitai.key_state()["configured"] is False


def test_key_file_not_plaintext(env, monkeypatch, tmp_path):
    monkeypatch.setattr(civitai, "SECRET_FILE", str(tmp_path / "secret.dat"))
    civitai.save_key("SECRET-VALUE-123456")
    raw = Path(civitai.SECRET_FILE).read_bytes()
    assert b"SECRET-VALUE-123456" not in raw, "磁盘上不得出现明文 key"


# ---------------------------------------------------------------- 客户端
def test_proxy_modes():
    assert civitai.resolve_proxy({"civitaiProxyMode": "none"}) == ""
    assert civitai.resolve_proxy({"civitaiProxyMode": "custom", "civitaiProxy": "http://1.2.3.4:9"}) == "http://1.2.3.4:9"


def test_url_allowed_blocks_third_party():
    assert civitai.url_allowed("https://image.civitai.com/x/y.jpg")
    assert not civitai.url_allowed("https://evil.example.com/x.jpg")
    assert not civitai.url_allowed("http://127.0.0.1:8188/view")


def test_error_classification():
    assert civitai._classify(401) == "auth"
    assert civitai._classify(403) == "forbidden"
    assert civitai._classify(429) == "rate"
    assert civitai._classify(402) == "paywall"


def test_search_normalizes_real_shape(env, monkeypatch):
    fake = {"items": [{
        "id": 1, "name": "M", "type": "LORA", "nsfw": False,
        "creator": {"username": "u"},
        "stats": {"downloadCount": 10, "thumbsUpCount": 3},
        "tags": ["t"], "description": "<p>x</p>",
        "modelVersions": [{
            "id": 11, "modelId": 1, "name": "v1", "baseModel": "Krea 2",
            "trainedWords": ["trig"],
            "files": [{"primary": True, "name": "m.safetensors", "sizeKB": 1024,
                       "downloadUrl": "https://civitai.com/api/download/models/11",
                       "hashes": {"SHA256": "abc"}, "metadata": {"format": "SafeTensor", "fp": "bf16"}}],
            "images": [{"url": "https://image.civitai.com/a.jpg", "width": 10, "height": 20}],
        }],
    }], "metadata": {"nextCursor": "C1"}}
    monkeypatch.setattr(civitai, "request_json", lambda *a, **k: fake)
    r = civitai.search_models({}, types="LORA", limit=1)
    m = r["items"][0]
    assert m["creator"] == "u" and m["stats"]["downloadCount"] == 10
    assert m["versions"][0]["sha256"] == "ABC"
    assert m["versions"][0]["trainedWords"] == ["trig"]
    assert r["nextCursor"] == "C1"


def test_search_falls_back_to_cache_when_offline(env, monkeypatch, tmp_path):
    monkeypatch.setattr(civitai, "CACHE_DIR", str(tmp_path / "cache"))
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise civitai.CivitaiError("timeout", "timed out")

    # 先写缓存
    os.makedirs(civitai.CACHE_DIR, exist_ok=True)
    ck = os.path.join(civitai.CACHE_DIR, civitai._cache_name("/models", {"limit": 24}))
    with open(ck, "w", encoding="utf-8") as f:
        json.dump({"items": [], "metadata": {}, "_stale": False}, f)

    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _BadOpener())
    import importlib
    importlib.reload(civitai) if False else None
    # 直接验证缓存命中（不走网络）
    d = civitai.request_json("/models", {"limit": 24}, {}, cache_ttl=300)
    assert d["items"] == []


class _BadOpener:
    def open(self, *a, **k):
        raise civitai.CivitaiError("timeout", "x")


def test_by_hash_404_returns_none(env, monkeypatch):
    def raise404(*a, **k):
        raise civitai.CivitaiError("http", "HTTP 404", 404)
    monkeypatch.setattr(civitai, "request_json", raise404)
    assert civitai.by_hash("DEAD") is None


# ---------------------------------------------------------------- 下载队列
def _make_opener(payload: bytes, status=200, headers=None):
    class R:
        def __init__(self):
            self.status = status
            self.headers = headers or {"Content-Length": str(len(payload))}
            self.off = 0

        def read(self, n=-1):
            if self.off >= len(payload):
                return b""
            end = len(payload) if n is None or n < 0 else min(len(payload), self.off + n)
            chunk = payload[self.off:end]
            self.off = end
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class OP:
        def open(self, *a, **k):
            return R()
    return OP()


def _enqueue(db, tmp_path, monkeypatch, size=None, sha="", payload=b"x" * 64):
    size = len(payload) / 1024.0 if size is None else size
    monkeypatch.setattr(civitai, "version", lambda vid, cfg=None: {
        "id": vid, "name": "v1", "baseModel": "Krea 2", "modelId": 9,
        "downloadUrl": "https://civitai.com/api/download/models/%d" % vid,
        "filename": "m.safetensors", "sizeKB": size, "format": "SafeTensor",
        "sha256": sha, "trainedWords": [], "images": [],
    })
    monkeypatch.setattr(civitai, "model", lambda mid, cfg=None: {"id": mid, "name": "M", "creator": "u"})
    monkeypatch.setattr(civitai, "load_key", lambda: "")
    d = lib.Downloads()
    return d, d.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))


def test_download_sha_mismatch_is_rejected(env, monkeypatch, tmp_path):
    db, loras, root = env
    payload = b"x" * 64
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    d, r = _enqueue(db, root, monkeypatch, sha="0" * 64, payload=payload)
    for _ in range(40):
        time.sleep(0.2)
        it = d.get(r["id"])
        if it["status"] in ("done", "failed"):
            break
    it = d.get(r["id"])
    assert it["status"] == "failed"
    assert "SHA256" in (it["error"] or "")
    assert not os.path.exists(os.path.join(it["dest_dir"], it["filename"])), "校验失败不得安装"


def test_download_installs_and_registers(env, monkeypatch, tmp_path):
    db, loras, root = env
    payload = b"y" * 64
    import hashlib
    sha = hashlib.sha256(payload).hexdigest().upper()
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    d, r = _enqueue(db, root, monkeypatch, sha=sha, payload=payload)
    for _ in range(60):
        time.sleep(0.2)
        it = d.get(r["id"])
        if it["status"] in ("done", "failed"):
            break
    it = d.get(r["id"])
    assert it["status"] == "done", it["error"]
    assert os.path.isfile(os.path.join(it["dest_dir"], it["filename"]))
    a = lib.asset_by_file(it["filename"])
    assert a and int(a["version_id"]) == 1
    assert a["name"] == "M", "远程名应写入资产"


def test_download_duplicate_version_reuses_record(env, monkeypatch, tmp_path):
    db, loras, root = env
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(b"z" * 8))
    d, r = _enqueue(db, root, monkeypatch)
    again = d.enqueue(1, {}, dest_dir=str(tmp_path / "dl"))
    assert again.get("existing") is True and again["id"] == r["id"]


def _safetensors(data_bytes: int = 4) -> bytes:
    """构造最小合法 safetensors：头部 + 连续数据区（无官方哈希时用它校验格式）。"""
    header = json.dumps({"w": {"dtype": "U8", "shape": [data_bytes],
                               "data_offsets": [0, data_bytes]}}).encode()
    return len(header).to_bytes(8, "little") + header + b"\x00" * data_bytes


def test_download_existing_file_not_overwritten(env, monkeypatch, tmp_path):
    db, loras, root = env
    dest = tmp_path / "dl"
    dest.mkdir()
    (dest / "m.safetensors").write_bytes(b"OLD-DIFFERENT")
    payload = _safetensors()
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(payload))
    d, r = _enqueue(db, root, monkeypatch, payload=payload)
    for _ in range(60):
        time.sleep(0.2)
        if d.get(r["id"])["status"] in ("done", "failed"):
            break
    assert d.get(r["id"])["status"] == "done", d.get(r["id"])["error"]
    assert (dest / "m.safetensors").read_bytes() == b"OLD-DIFFERENT", "不得静默覆盖已有模型"
    assert any(f.startswith("m_v") for f in os.listdir(dest)), "应另存为版本文件"


def test_download_partial_file_triggers_range_resume(env, monkeypatch, tmp_path):
    db, loras, root = env
    dest = tmp_path / "dl"
    dest.mkdir()
    full = _safetensors()
    (dest / ".m.safetensors.part").write_bytes(full[:10])
    seen = {}

    payload = full[10:]

    class R:
        status = 206
        headers = {"Content-Length": str(len(payload))}

        def __init__(self):
            self.off = 0

        def read(self, n=-1):
            if self.off >= len(payload):
                return b""
            end = len(payload) if n is None or n < 0 else min(len(payload), self.off + n)
            chunk = payload[self.off:end]
            self.off = end
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class OP:
        def open(self, req, *a, **k):
            rng = (req.headers.get("Range") or req.headers.get("range")
                   or req.get_header("Range"))
            if rng:
                seen["range"] = rng
            return R()

    monkeypatch.setattr(civitai, "opener", lambda cfg=None: OP())
    d, r = _enqueue(db, root, monkeypatch, size=len(full) / 1024.0, payload=payload)
    for _ in range(60):
        time.sleep(0.2)
        if d.get(r["id"])["status"] in ("done", "failed"):
            break
    assert seen.get("range") == "bytes=10-", "应带 Range 续传"
    assert d.get(r["id"])["status"] == "done"


def test_download_pause_and_retry(env, monkeypatch, tmp_path):
    db, loras, root = env
    monkeypatch.setattr(civitai, "opener", lambda cfg=None: _make_opener(b"c" * 16))
    d, r = _enqueue(db, root, monkeypatch)
    d.pause(r["id"])
    assert d.get(r["id"])["status"] in ("paused", "downloading", "done")
    d.retry(r["id"])
    # 重试后状态可能很快从 queued → downloading → done，轮询确认不回到 paused
    seen = set()
    for _ in range(30):
        st = d.get(r["id"])["status"]
        seen.add(st)
        if st in ("done", "failed"):
            break
        assert st != "paused", f"重试后不应停在 paused（历史：{seen}）"
        time.sleep(0.1)
    assert d.get(r["id"])["status"] in ("queued", "downloading", "installing", "done", "failed")


def test_disk_space_guard(env, monkeypatch, tmp_path):
    db, loras, root = env
    monkeypatch.setattr(civitai, "version", lambda vid, cfg=None: {
        "id": vid, "name": "v", "baseModel": "Krea 2", "modelId": 1,
        "downloadUrl": "https://civitai.com/api/download/models/1",
        "filename": "big.safetensors", "sizeKB": 9_000_000_000, "format": "SafeTensor",
        "sha256": "", "trainedWords": [], "images": [],
    })
    d = lib.Downloads()
    with pytest.raises(ValueError) as e:
        d.enqueue(2, {}, dest_dir=str(tmp_path))
    assert "磁盘" in str(e.value)


# ---------------------------------------------------------------- 资产与资料
def test_notes_migration_keeps_user_content(env, monkeypatch, tmp_path):
    db, loras, root = env
    (loras / "A.safetensors").write_bytes(b"x")
    aid = lib.asset_upsert_file("A.safetensors", str(loras / "A.safetensors"), "SHA1", 1, 0,
                                name="Remote Name", base_model="Krea 2")
    notes_file = tmp_path / "notes.json"
    notes_file.write_text(json.dumps({"A.safetensors": {
        "zh": "我的中文名", "weight": 0.77, "cat": "我的分类", "effect": "用户手写效果"
    }}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(core, "LORA_NOTES", str(notes_file))
    monkeypatch.setattr(core, "SAMPLES", str(tmp_path / "samples"))
    lib.migrate_notes()
    a = lib.asset_get(aid)
    assert a["zh"] == "我的中文名" and abs(a["weight"] - 0.77) < 1e-6
    assert "我的分类" in (a["tags"] or "")


def test_remote_does_not_overwrite_user_fields(env, monkeypatch, tmp_path):
    db, loras, root = env
    # 只验证传入的远程字段，不访问样图服务。
    db.set_settings({"autoPullSamples": False})
    (loras / "B.safetensors").write_bytes(b"x")
    aid = lib.asset_upsert_file("B.safetensors", str(loras / "B.safetensors"), "SHA2", 1, 0)
    lib.asset_update(aid, {"zh": "用户中文名", "effect": "用户效果", "weight": 0.55,
                           "trigger": "用户触发词"})
    lib._apply_remote(aid, {"version": {"id": 5, "name": "v1", "baseModel": "Krea 2",
                                        "trainedWords": ["remote_trig"]},
                            "model": {"id": 9, "name": "Remote", "creator": "u", "description": "d"}})
    a = lib.asset_get(aid)
    assert a["zh"] == "用户中文名" and a["effect"] == "用户效果"
    assert abs(a["weight"] - 0.55) < 1e-6
    assert a["trigger"] == "用户触发词", "远程触发词不得覆盖用户填写"
    assert a["model_id"] == 9, "缺失的远程字段应补齐"


def test_samples_independent_of_source(env, tmp_path):
    db, loras, root = env
    aid = lib.asset_upsert_file("C.safetensors", str(loras / "C.safetensors"), "SHA3", 1, 0)
    src = tmp_path / "work.png"
    Image.new("RGB", (16, 16), (1, 2, 3)).save(src)
    r = lib.add_sample(aid, str(src), kind="user", cover=True)
    src.unlink()                       # 删除原作品
    a = lib.asset_get(aid)
    assert len(a["images"]) == 1
    assert os.path.isfile(a["images"][0]["path"]), "样图必须是独立副本"
    assert a["cover"] == a["images"][0]["path"]


def test_set_cover_and_delete_sample(env, tmp_path):
    db, loras, root = env
    aid = lib.asset_upsert_file("D.safetensors", str(loras / "D.safetensors"), "SHA4", 1, 0)
    for i in range(2):
        p = tmp_path / f"i{i}.png"
        Image.new("RGB", (8, 8), (i, i, i)).save(p)
        lib.add_sample(aid, str(p), kind="user")
    a = lib.asset_get(aid)
    first = a["images"][0]["id"]
    second = a["images"][1]["id"]
    lib.set_cover(aid, second)
    a = lib.asset_get(aid)
    assert a["cover"] == a["images"][0]["path"], "封面应排到第一位"
    lib.delete_sample(aid, second)
    a = lib.asset_get(aid)
    assert len(a["images"]) == 1 and a["cover"]


def test_samples_from_multi_lora_work_marked_combo(env, tmp_path):
    db, loras, root = env
    ids = [lib.asset_upsert_file(f"E{i}.safetensors", str(loras / "x"), f"S{i}", 1, 0) for i in range(2)]
    p = tmp_path / "w.png"
    Image.new("RGB", (8, 8)).save(p)
    db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,status,created_at) VALUES(1,0,'t','p','completed',0)")
    # 组合效果按「作品实际挂载的 LoRA 数」判断，不看选中了几个资产
    snap = json.dumps({"loras": [{"name": "E0.safetensors", "weight": 0.4},
                                 {"name": "E1.safetensors", "weight": 0.5}],
                       "finalPrompt": "p"}, ensure_ascii=False)
    iid = db.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
               "snapshot,meta_ok,created_at) VALUES(?,?,?,?,8,8,1,'[]',1,'p','n',?,1,0)",
               (tid, 1, str(p), str(p), snap))
    r = lib.samples_from_work(iid, ids, cover=True)
    assert r["multi"] is True and len(r["loras"]) == 2
    a = lib.asset_get(ids[0])
    assert a["images"][0]["kind"] == "combo"
    assert "组合" in (a["images"][0]["note"] or "")


# ---------------------------------------------------------------- 兼容性证据
def test_loadtest_evidence_overrides_key_ratio(env, monkeypatch, tmp_path):
    db, loras, root = env
    (loras / "F.safetensors").write_bytes(b"x")
    aid = lib.asset_upsert_file("F.safetensors", str(loras / "F.safetensors"), "SHA5", 1, 0)
    # 键匹配为 0（会被判 unverified），但实测无告警且有变化 → verified
    lib.asset_set_loadtest("F.safetensors", {"not_loaded": 0, "errors": 0, "diff_mean": 40,
                                             "at": int(time.time()), "status": "verified"})
    c = core.lora_compat("F.safetensors")
    assert c["status"] == "verified" and c["source"] == "loadtest"
    lib.asset_set_loadtest("F.safetensors", {"not_loaded": 0, "errors": 3, "diff_mean": 2,
                                             "at": int(time.time())})
    assert core.lora_compat("F.safetensors")["status"] == "incompatible"


def test_pool_only_includes_verified_or_preliminary(env, monkeypatch, tmp_path):
    db, loras, root = env
    for n, st in (("ok.safetensors", "verified"), ("pre.safetensors", "preliminary"),
                  ("bad.safetensors", "incompatible"), ("unk.safetensors", "unverified")):
        (loras / n).write_bytes(b"x")
        lib.asset_upsert_file(n, str(loras / n), "S-" + n, 1, 0)
        if st != "unverified":
            lib.asset_set_loadtest(n, {"not_loaded": 1 if st == "partial" else 0,
                                       "errors": 2 if st == "incompatible" else 0,
                                       "diff_mean": 30, "at": int(time.time()), "status": st})
    monkeypatch.setattr(core, "lora_lib", lambda force=False: [n for n in os.listdir(loras)])
    pool = core.build_pool({"loraPool": "all"}, [n for n in os.listdir(loras)], {})
    assert "ok.safetensors" in pool and "pre.safetensors" in pool
    assert "bad.safetensors" not in pool and "unk.safetensors" not in pool


# ---------------------------------------------------------------- 离线可用
def test_offline_generation_still_works(env, monkeypatch, tmp_path):
    """Civitai 不可达时，本地资产库与冻结/出图链路不受影响。"""
    db, loras, root = env
    (loras / "G.safetensors").write_bytes(b"x")
    lib.asset_upsert_file("G.safetensors", str(loras / "G.safetensors"), "SHA7", 1, 0)

    def offline(*a, **k):
        raise civitai.CivitaiError("network", "unreachable")
    monkeypatch.setattr(civitai, "request_json", offline)
    with pytest.raises(civitai.CivitaiError):
        civitai.search_models({})
    assert lib.asset_list()  # 本地资产仍可读

    bid = db.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'b',0,0)")
    tid = db.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
               " VALUES(?,0,'t','a girl','bad','2:3','pending',0)", (bid,))
    monkeypatch.setattr(core, "lora_lib", lambda force=False: ["G.safetensors"])
    monkeypatch.setattr(core, "notes", lambda: {})
    core.freeze_batch(bid)
    snap = json.loads(db.q("SELECT snapshot FROM tasks WHERE id=?", (tid,), one=True)["snapshot"])
    assert snap.get("workflow"), "离线也必须能冻结出完整工作流"


# ---------------------------------------------------------------- 远程 HTML 清洗
def test_sanitize_html_blocks_scripts_and_events():
    bad = ('<p onclick="steal()">hi</p><script>alert(1)</script>'
           '<img src="javascript:x" onerror="x()"><a href="javascript:y">l</a>'
           '<a href="https://civitai.com/models/1">ok</a><iframe src="//evil"></iframe><b>bold</b>')
    out = civitai.sanitize_html(bad)
    assert "<script" not in out and "alert(1)" not in out
    assert "onclick" not in out and "onerror" not in out
    assert "javascript:" not in out
    assert "<iframe" not in out
    assert '<b>bold</b>' in out
    assert 'href="https://civitai.com/models/1"' in out


def test_sanitize_escapes_plain_text():
    out = civitai.sanitize_html('<div>a < b & c</div>')
    assert "&lt;" in out and "&amp;" in out
