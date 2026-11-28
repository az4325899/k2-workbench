# -*- coding: utf-8 -*-
"""RC1.6：AI 提示词服务（creative_ai）后端测试。

网络全部指向本进程内启动的本地 http.server「模拟服务」（OpenAI 兼容固定 JSON），
不调用任何真实付费 API；模拟服务只用于验证解析/校验/持久化链路，不代表真实生成质量。
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core           # noqa: E402
import creative_ai    # noqa: E402

API_KEY = "sk-test-secret-9f3a2b"


# ================================================================ 模拟服务
SCENES = [
    "a flooded gothic cathedral", "a neon-soaked Tokyo alley", "a salt flat under two moons",
    "a rusted arctic drilling rig", "a vertical hydroponic tower", "a collapsed highway overpass",
    "a moss-covered brutalist library", "a bone-white desert observatory", "a floating night market",
    "a glacier crevasse lit from within", "a derelict amusement park", "a rain-soaked container port",
]
CAMERAS = [
    "a low-angle 24mm wide shot", "an overhead 85mm telephoto view", "a worm's-eye 14mm perspective",
    "a symmetrical eye-level 50mm frame", "a handheld 35mm tracking shot", "a tilted dutch-angle macro frame",
    "a distant 200mm compression view", "a fisheye 10mm close-up", "a high three-quarter 70mm angle",
    "a ground-level 18mm foreground framing", "a top-down drone view", "a profile 135mm isolation shot",
]
ACTIONS = [
    "climbs a rusted iron stair", "kneels beside a broken antenna", "drifts past a shattered window",
    "stands guard over a dormant machine", "reaches toward a hanging cable", "crawls along a flooded ledge",
    "leans out over an empty shaft", "walks a narrow service catwalk", "sits motionless on a steel beam",
    "pushes through a curtain of vines", "lifts a lantern above the waterline", "turns back toward the light",
]
LIGHTS = [
    "hard cyan rim light cutting through salt spray", "warm tungsten pools against deep indigo shadow",
    "volumetric god rays falling through broken glass", "green bioluminescent glow from below",
    "cold overcast skylight with soft falloff", "orange sodium lamps reflected in standing water",
    "backlit haze with a bright halo", "single practical bulb swinging overhead",
    "diffused dawn light with long shadows", "sharp specular highlights on wet metal",
    "amber firelight flickering against stone", "moonlight filtered through dense mist",
]
MOODS = [
    "quiet industrial melancholy", "tense cinematic suspense", "serene post-human stillness",
    "restless storm energy", "intimate nocturnal solitude", "awe at overwhelming scale",
    "faded nostalgic warmth", "clinical science-fiction calm", "raw documentary immediacy",
    "dreamlike weightlessness", "oppressive humidity and heat", "crisp high-altitude clarity",
]
# 每条额外一句，保证模拟返回的 20 条互不雷同（用于验证分批与去重逻辑）
DETAILS = [
    "A flock of paper cranes spirals upward past a cracked glass ceiling.",
    "Copper pipes sweat and drip onto a grid of pale ceramic tiles.",
    "An abandoned radio plays static beside a heap of salt-stained rope.",
    "Long shadows stripe a corridor of leaning steel shelving units.",
    "A single red chair floats upside down beneath the walkway.",
    "Dust motes hang in thick beams of light above black water.",
    "Frayed prayer flags snap sideways in a sudden crosswind.",
    "A tangle of exposed wiring spills from a torn wall panel.",
    "Frost creeps across every surface in feathered white patterns.",
    "A school of silver fish passes through the flooded doorway.",
    "Rusted chains hang motionless from a collapsed crane arm.",
    "Someone has chalked a spiral of numbers across the floor.",
    "Steam vents from a broken valve near the far railing.",
    "A wall of old monitors glows with a single repeating waveform.",
    "Broken tiles reveal a second, older floor beneath them.",
    "Rain hammers a tin roof while the interior stays bone dry.",
    "A cluster of paper lanterns drifts against the darkened ceiling.",
    "Sand has poured through a shattered window in a smooth dune.",
    "A staircase ascends into total darkness with no visible landing.",
    "Reflections double every pillar, doubling the apparent depth.",
]


def _task_of(body: dict) -> dict:
    user = ""
    for m in body.get("messages") or []:
        if m.get("role") == "user":
            user = m.get("content") or ""
    tail = user.split("TASK_JSON:", 1)[1].strip()
    return json.loads(tail.splitlines()[0])


def _items_of(task: dict) -> list:
    k = int(task.get("count") or 1)
    off = int(task.get("index_from") or 0)
    locked = task.get("locked") or []
    out = []
    for i in range(k):
        idx = off + i
        scene = SCENES[idx % len(SCENES)]
        cam = CAMERAS[(idx * 5) % len(CAMERAS)]
        act = ACTIONS[(idx * 7) % len(ACTIONS)]
        light = LIGHTS[(idx * 3) % len(LIGHTS)]
        mood = MOODS[(idx * 11) % len(MOODS)]
        prompt = ("A weathered lighthouse keeper %s inside %s, framed as %s. "
                  "The space reads with layered foreground cables, a midground walkway and a vast "
                  "background void, %s. Surfaces are tactile: oxidized iron, salt-crusted canvas and "
                  "beaded condensation. The image carries %s, with restrained color and natural "
                  "perspective." % (act, scene, cam, light, mood))
        prompt = prompt + " " + DETAILS[idx % len(DETAILS)]
        prompt = prompt + " Additional locked requirement: " + " ".join(locked)
        out.append({
            "title": "创意 %d" % (idx + 1),
            "concept": "第 %d 个构想的画面摘要" % (idx + 1),
            "prompt": prompt,
            "negative": "blurry, low contrast",
            "tags": ["灯塔", "工业废墟"],
            "suggested_lora_categories": ["写实摄影", "材质细节"],
            "ratio_suggestion": "2:3",
        })
    return out


class MockService(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容服务（仅测试用，不是真实模型输出）。"""
    mode = "ok"          # ok | auth | no_models | fenced | prose | broken | lockmiss | excluded | generic | dup
    calls = []

    def log_message(self, *a):    # 静音
        pass

    def _send(self, code: int, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            if self.mode == "auth":
                return self._send(401, {"error": {"message": "Incorrect API key provided: " + API_KEY}})
            if self.mode == "no_models":
                return self._send(404, {"error": {"message": "not supported"}})
            return self._send(200, {"object": "list", "data": [{"id": "mock-model", "owned_by": "mock"}]})
        return self._send(404, {"error": {"message": "no route"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        MockService.calls.append(body)
        if self.mode == "auth":
            return self._send(401, {"error": {"message": "Invalid API key: " + API_KEY}})
        if "TASK_JSON:" not in json.dumps(body, ensure_ascii=False):
            # 最小 chat 连通性测试（无 TASK_JSON）：返回一句固定答复
            return self._send(200, {
                "id": "chatcmpl-ping",
                "object": "chat.completion",
                "model": body.get("model") or "mock-model",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                             "finish_reason": "stop"}],
            })
        task = _task_of(body)
        items = _items_of(task)
        if self.mode == "broken" and len(items) > 1:
            items[1] = {"title": "损坏条目", "concept": "缺少 prompt"}          # 单条损坏
        if self.mode == "lockmiss" and len(items) > 1 and (task.get("locked") or []):
            items[1]["prompt"] = items[1]["prompt"].replace(task["locked"][0], "")
        if self.mode == "excluded":
            items[0]["prompt"] = items[0]["prompt"] + " gore, dismembered bodies"
        if self.mode == "generic":
            for it in items:
                it["prompt"] = it["prompt"] + " masterpiece, best quality, 8k, ultra detailed"
        if self.mode == "dup":
            for it in items:
                it["prompt"] = ("A lone figure walks across a flooded concrete plaza at dusk, wide 28mm "
                                "view, cold blue ambient light, wet reflective ground, quiet tension.")
        payload = {"items": items}
        text = json.dumps(payload, ensure_ascii=False)
        if self.mode == "fenced":
            text = "以下是生成结果：\n```json\n" + text + "\n```\n如果需要调整请告诉我。"
        elif self.mode == "prose":
            text = "Sure, here you go:\n" + text + "\nHope it helps."
        self._send(200, {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "model": body.get("model") or "mock-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        })


# ================================================================ fixtures
@pytest.fixture(scope="module")
def service():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockService)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield "http://127.0.0.1:%d/v1" % srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def mock(service):
    MockService.mode = "ok"
    MockService.calls = []
    return service


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = core.DBH(str(tmp_path / "t.db"))
    monkeypatch.setattr(core, "DB", db)
    monkeypatch.setattr(creative_ai, "SECRET_FILE", str(tmp_path / "data" / "ai_secret.dat"))
    app = FastAPI()
    app.include_router(creative_ai.router)
    with TestClient(app) as c:
        yield SimpleNamespace(client=c, db=db, tmp=tmp_path)


def _make_profile(client, base, name="本地模拟", model="mock-model", key=API_KEY, **kw):
    body = {"name": name, "base_url": base, "model": model, "api_key": key,
            "timeout": 20, "max_tokens": 4096, "temperature": 0.8, "concurrency": 3}
    body.update(kw)
    r = client.post("/api/creative/ai/profiles", json=body)
    assert r.status_code == 200, r.text
    return r.json()["item"]


def _draws(locked=None, excluded=None, tags=None):
    return [{"tags": tags or [{"name_cn": "巨大尺度对比", "fragment": "extreme scale contrast",
                               "guide": "用参照物建立极端尺寸差异"}],
             "locked": locked or [], "excluded": excluded or []}]


# ================================================================ profiles
def test_profile_crud_and_key_never_echoed(env, mock):
    c = env.client
    p = _make_profile(c, mock, name="服务A")
    assert p["key_configured"] is True
    assert "api_key" not in p and API_KEY not in json.dumps(p, ensure_ascii=False)

    r = c.get("/api/creative/ai/profiles")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] and len(data["items"]) == 1
    assert data["active_id"] == p["id"], "第一个 profile 应自动激活"
    assert API_KEY not in r.text, "列表接口不得回传明文 key"
    assert "api_key" not in r.text

    # 磁盘密文里不能出现明文
    raw = Path(creative_ai.SECRET_FILE).read_bytes()
    assert API_KEY.encode() not in raw, "磁盘不得保存明文 key"

    r = c.patch("/api/creative/ai/profiles/%d" % p["id"], json={"name": "服务A改", "temperature": 1.1})
    assert r.status_code == 200 and r.json()["item"]["name"] == "服务A改"
    assert abs(r.json()["item"]["temperature"] - 1.1) < 1e-6

    r = c.delete("/api/creative/ai/profiles/%d" % p["id"])
    assert r.status_code == 200
    assert c.get("/api/creative/ai/profiles").json()["items"] == []
    assert creative_ai.get_key(p["id"]) == "", "删除 profile 必须清除密钥"


def test_profile_patch_can_clear_key(env, mock):
    c = env.client
    p = _make_profile(c, mock)
    r = c.patch("/api/creative/ai/profiles/%d" % p["id"], json={"api_key": ""})
    assert r.status_code == 200 and r.json()["item"]["key_configured"] is False
    assert creative_ai.get_key(p["id"]) == ""


def test_activate_switches_active(env, mock):
    c = env.client
    a = _make_profile(c, mock, name="A")
    b = _make_profile(c, mock, name="B", key="")
    assert b["key_configured"] is False
    r = c.post("/api/creative/ai/profiles/%d/activate" % b["id"])
    assert r.status_code == 200 and r.json()["active_id"] == b["id"]
    items = c.get("/api/creative/ai/profiles").json()["items"]
    actives = [i["id"] for i in items if i["active"]]
    assert actives == [b["id"]], "同一时刻只允许一个 active"


def test_invalid_profile_rejected(env, mock):
    c = env.client
    assert c.post("/api/creative/ai/profiles",
                  json={"name": "x", "base_url": "ftp://a", "model": "m"}).status_code == 400
    assert c.post("/api/creative/ai/profiles",
                  json={"name": "", "base_url": "http://127.0.0.1:1", "model": "m"}).status_code == 400


# ================================================================ 连接测试
def test_test_endpoint_success(env, mock):
    c = env.client
    p = _make_profile(c, mock)
    r = c.post("/api/creative/ai/profiles/%d/test" % p["id"])
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True and d["models_count"] == 1 and d["latency_ms"] >= 0
    assert API_KEY not in r.text


def test_test_endpoint_auth_failure_scrubbed(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "auth")
    r = c.post("/api/creative/ai/profiles/%d/test" % p["id"])
    d = r.json()
    assert d["ok"] is False and d["status"] == 401
    assert d["error"], "必须给出明确失败原因"
    assert API_KEY not in r.text, "错误信息不得包含明文 key"
    assert "sk-test-secret" not in d["error"]


def test_test_endpoint_without_key(env, mock):
    c = env.client
    p = _make_profile(c, mock, key="")
    d = c.post("/api/creative/ai/profiles/%d/test" % p["id"]).json()
    assert d["ok"] is False and "API Key" in d["error"]


def test_models_passthrough_and_unsupported(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    d = c.get("/api/creative/ai/profiles/%d/models" % p["id"]).json()
    assert d["ok"] is True and d["items"] == ["mock-model"] and d["count"] == 1

    monkeypatch.setattr(MockService, "mode", "no_models")
    d = c.get("/api/creative/ai/profiles/%d/models" % p["id"]).json()
    assert d["ok"] is False and d["error"]


def test_test_endpoint_falls_back_to_chat(env, mock, monkeypatch):
    """服务不支持 /models 时，用最小 chat 调用验证连通性。"""
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "no_models")
    d = c.post("/api/creative/ai/profiles/%d/test" % p["id"]).json()
    assert d["ok"] is True and d["models_count"] == 0


# ================================================================ 生成
def _gen(client, profile_id, mode="expand", count=3, **kw):
    body = {"profile_id": profile_id, "mode": mode, "count": count,
            "draws": _draws(), "freedom": 0.5, "length": "normal"}
    body.update(kw)
    return client.post("/api/creative/ai/generate", json=body)


def test_generate_structured_and_persisted(env, mock):
    c = env.client
    p = _make_profile(c, mock)
    r = _gen(c, p["id"], mode="split", count=5)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["count"] == 5 and d["batch_id"] > 0
    assert d["service"] == mock and d["model"] == "mock-model" and d["mode"] == "split"
    assert len(d["items"]) == 5
    for i, it in enumerate(d["items"]):
        assert it["index"] == i
        assert it["status"] == "ok", it.get("error")
        assert it["title"] and it["concept"] and it["prompt"]
        assert it["ratio_suggestion"] and it["suggested_lora_categories"]
        assert isinstance(it["tags"], list)

    b = c.get("/api/creative/ai/batches/%d" % d["batch_id"])
    assert b.status_code == 200
    bd = b.json()
    assert bd["batch"]["mode"] == "split" and bd["batch"]["req_count"] == 5
    assert len(bd["items"]) == 5 and bd["items"][0]["status"] == "ok"


def test_generate_json_fence_and_prose_tolerated(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    for mode in ("fenced", "prose"):
        monkeypatch.setattr(MockService, "mode", mode)
        d = _gen(c, p["id"], mode="expand", count=3).json()
        assert d["ok"] is True, (mode, d)
        assert all(it["status"] == "ok" for it in d["items"]), mode


def test_single_broken_item_does_not_drop_batch(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "broken")
    d = _gen(c, p["id"], count=4).json()
    assert len(d["items"]) == 4, "解析失败不得丢弃整批"
    statuses = [it["status"] for it in d["items"]]
    assert statuses.count("ok") == 3 and statuses.count("error") == 1
    bad = d["items"][statuses.index("error")]
    assert bad["index"] == 1 and bad["error"]


def test_locked_tags_enforced(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "lockmiss")
    locked = ["scarlet hooded cloak"]
    d = _gen(c, p["id"], count=3, draws=_draws(locked=locked)).json()
    ok_items = [it for it in d["items"] if it["status"] == "ok"]
    assert len(ok_items) == 2
    for it in ok_items:
        assert "scarlet hooded cloak" in it["prompt"], "通过校验的条目必须包含锁定标签"
        assert it["locked_tags"] == locked
    bad = [it for it in d["items"] if it["status"] == "error"][0]
    assert bad["index"] == 1 and "锁定标签" in bad["error"]


def test_excluded_content_rejected(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "excluded")
    d = _gen(c, p["id"], count=3, draws=_draws(excluded=["gore"])).json()
    assert d["items"][0]["status"] == "error"
    assert "排除" in d["items"][0]["error"]
    assert [it["status"] for it in d["items"][1:]] == ["ok", "ok"]


def test_generic_words_only_warn(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "generic")
    d = _gen(c, p["id"], count=2).json()
    assert all(it["status"] == "ok" for it in d["items"]), "泛化词只警告，不作废条目"
    assert d["warnings"], "必须给出泛化词警告"
    joined = " ".join(d["warnings"])
    assert "masterpiece" in joined and "8k" in joined


def test_near_duplicate_items_marked_error(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "dup")
    d = _gen(c, p["id"], mode="split", count=4).json()
    assert d["items"][0]["status"] == "ok"
    assert all(it["status"] == "error" for it in d["items"][1:])
    assert "重复" in d["items"][1]["error"]


def test_mode_system_prompts_differ():
    prompts = {m: creative_ai._system_prompt(m) for m in creative_ai.MODES}
    assert len(set(prompts.values())) == len(creative_ai.MODES), "每种模式必须有独立系统指令"
    assert "STRUCTURALLY DIFFERENT" in prompts["split"]
    assert "masterpiece" in prompts["expand"], "质量规范必须写进 system prompt"


@pytest.mark.parametrize("mode", ["expand", "split", "random", "style", "compose", "upgrade"])
def test_every_mode_generates(env, mock, mode):
    c = env.client
    p = _make_profile(c, mock)
    kw = {"source_prompt": "a woman standing in the rain"} if mode == "upgrade" else {}
    d = _gen(c, p["id"], mode=mode, count=2, **kw).json()
    assert d["ok"] is True and d["mode"] == mode
    assert all(it["status"] == "ok" for it in d["items"]), (mode, d)


def test_chunked_generation_keeps_index_continuity(env, mock):
    """count>8 必须分批请求，结果索引连续且不丢条。"""
    c = env.client
    p = _make_profile(c, mock)
    calls_before = len(MockService.calls)
    d = _gen(c, p["id"], mode="split", count=20).json()
    assert d["ok"] is True and len(d["items"]) == 20
    assert [it["index"] for it in d["items"]] == list(range(20))
    assert all(it["status"] == "ok" for it in d["items"])
    assert len(MockService.calls) - calls_before == 3, "20 条应按 8/8/4 分三次请求"


def test_generate_uses_active_profile_when_omitted(env, mock):
    c = env.client
    a = _make_profile(c, mock, name="A", key="")
    b = _make_profile(c, mock, name="B")
    c.post("/api/creative/ai/profiles/%d/activate" % b["id"])
    d = c.post("/api/creative/ai/generate",
               json={"mode": "expand", "count": 1, "draws": _draws()}).json()
    assert d["ok"] is True and d["profile_id"] == b["id"]


def test_keys_are_isolated_per_profile(env, mock):
    c = env.client
    a = _make_profile(c, mock, name="A", key="sk-aaa-1111")
    b = _make_profile(c, mock, name="B", key="sk-bbb-2222")
    assert creative_ai.get_key(a["id"]) == "sk-aaa-1111"
    assert creative_ai.get_key(b["id"]) == "sk-bbb-2222"
    # 清空 B 不影响 A
    c.patch("/api/creative/ai/profiles/%d" % b["id"], json={"api_key": ""})
    assert creative_ai.get_key(a["id"]) == "sk-aaa-1111"
    assert creative_ai.get_key(b["id"]) == ""


def test_generate_requires_key_and_valid_mode_count(env, mock):
    c = env.client
    p = _make_profile(c, mock, key="")
    r = _gen(c, p["id"], count=1)
    assert r.status_code == 400 and "API Key" in r.json()["detail"]

    p2 = _make_profile(c, mock, name="B")
    assert _gen(c, p2["id"], mode="nope", count=1).status_code == 400
    r = _gen(c, p2["id"], count=101)
    assert r.status_code == 400 and "100" in r.json()["detail"]
    assert _gen(c, p2["id"], count=500).status_code == 400
    assert _gen(c, p2["id"], mode="upgrade", count=1).status_code == 400, "升级模式必须给 source_prompt"
    assert c.post("/api/creative/ai/generate",
                  json={"profile_id": 9999, "mode": "expand", "count": 1}).status_code == 404


def test_all_failed_batch_reports_error(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "auth")
    d = _gen(c, p["id"], count=3).json()
    assert d["ok"] is False and d.get("error")
    assert len(d["items"]) == 3 and all(it["status"] == "error" for it in d["items"])
    assert d["batch_id"] > 0, "失败批次也要落库，便于逐条重试"


# ================================================================ 重试
def test_retry_single_item(env, mock, monkeypatch):
    c = env.client
    p = _make_profile(c, mock)
    monkeypatch.setattr(MockService, "mode", "broken")
    d = _gen(c, p["id"], count=3).json()
    assert d["items"][1]["status"] == "error"
    before = len(MockService.calls)

    monkeypatch.setattr(MockService, "mode", "ok")
    r = c.post("/api/creative/ai/batches/%d/items/1/retry" % d["batch_id"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["item"]["status"] == "ok" and out["item"]["prompt"]
    assert len(MockService.calls) == before + 1, "重试必须只发一次请求"

    b = c.get("/api/creative/ai/batches/%d" % d["batch_id"]).json()
    assert b["items"][1]["status"] == "ok" and b["items"][1]["prompt"]
    assert b["batch"]["ok_count"] == 3 and b["batch"]["error_count"] == 0


def test_retry_missing_batch_or_item(env, mock):
    c = env.client
    assert c.post("/api/creative/ai/batches/9999/items/0/retry").status_code == 404


# ================================================================ 设置
def test_settings_roundtrip(env, mock):
    c = env.client
    p = _make_profile(c, mock)
    d = c.get("/api/creative/ai/settings").json()
    assert d["ok"] and d["active_id"] == p["id"] and d["active"]["id"] == p["id"]
    assert d["auto_draw"] is False and d["max_images"] == 16

    r = c.post("/api/creative/ai/settings",
               json={"auto_draw": True, "max_images": 24, "budget_note": "每天最多 20 次"})
    assert r.status_code == 200
    d = r.json()
    assert d["auto_draw"] is True and d["max_images"] == 24 and d["budget_note"] == "每天最多 20 次"
    assert c.get("/api/creative/ai/settings").json()["max_images"] == 24


def test_settings_max_images_clamped(env, mock):
    c = env.client
    d = c.post("/api/creative/ai/settings", json={"max_images": 9999}).json()
    assert d["max_images"] == 200
    d = c.post("/api/creative/ai/settings", json={"max_images": 0}).json()
    assert d["max_images"] == 1


# ================================================================ 安全
def test_key_not_in_any_profile_or_settings_response(env, mock):
    c = env.client
    p = _make_profile(c, mock)
    for url in ("/api/creative/ai/profiles", "/api/creative/ai/settings",
                "/api/creative/ai/profiles/%d/models" % p["id"]):
        assert API_KEY not in c.get(url).text, url
    assert API_KEY not in c.post("/api/creative/ai/profiles/%d/test" % p["id"]).text
