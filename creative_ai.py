# -*- coding: utf-8 -*-
"""AI 提示词生成服务（OpenAI-compatible）。

职责边界：
  * 只在本文件内实现 AI 服务配置、连通性测试、提示词生成、批次存储与单条重试。
  * 不重写任何生图调度；生成结果由前端决定是否加入既有队列。
  * 不内置任何假响应：每条结果都来自真实 HTTP 调用，失败就明确报错。

安全：
  * API Key 使用 Windows DPAPI 加密后落盘到 data/ai_secret.dat（与 Civitai 的
    secret.dat 完全独立），任何响应/日志/异常都不回传明文。
  * 网络走 urllib；本机地址强制直连，其余按 profile.proxy > 环境变量 >
    系统设置里的 Civitai 代理配置解析。
  * 不引入新依赖。

表（统一 ai_ 前缀，ensure() 延迟建表）：
  ai_profiles / ai_batches / ai_batch_items / ai_settings
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import civitai
import core

HERE = os.path.dirname(os.path.abspath(__file__))
SECRET_FILE = os.path.join(HERE, "data", "ai_secret.dat")

CHUNK = 8              # 单次请求最多条数
MAX_COUNT = 100        # 单批上限
MODES = ("expand", "split", "random", "style", "compose", "upgrade")
LENGTHS = ("short", "normal", "long")

UA = "krea-studio/1.6 (+local ai prompt service)"

router = APIRouter(prefix="/api/creative/ai", tags=["creative_ai"])


# ================================================================ 密钥（DPAPI）
# 必须可重入：set_key 持锁后会调用同样加锁的 _save_keys（否则保存 Key 会死锁）
_KEY_LOCK = threading.RLock()      # 可重入：set_key 内部会再调用 _save_keys
_KEY_CACHE = {"path": None, "sig": None, "keys": {}}


def _key_path() -> str:
    return SECRET_FILE


def _file_sig(path: str):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _load_keys() -> dict:
    """返回 {profile_id(str): key}。任何异常都按「未配置」处理，绝不抛出明文。

    同一文件内容只解密一次（DPAPI 调用较慢，且避免每条请求都触碰系统加密 API）。
    """
    path = _key_path()
    sig = _file_sig(path)
    if sig is None:
        _KEY_CACHE.update(path=path, sig=None, keys={})
        return {}
    if _KEY_CACHE.get("path") == path and _KEY_CACHE.get("sig") == sig:
        return dict(_KEY_CACHE["keys"])
    try:
        with open(path, "rb") as f:
            meta = json.loads(base64.b64decode(f.read()))
        blob = base64.b64decode(meta.get("v") or "")
        if meta.get("mode") == "dpapi":
            raw = civitai._dpapi(blob, False)
        else:
            raw = blob
        data = json.loads(raw.decode("utf-8"))
        keys = {str(k): str(v) for k, v in data.items() if v}
    except Exception:
        keys = {}
    _KEY_CACHE.update(path=path, sig=sig, keys=keys)
    return dict(keys)


def _save_keys(keys: dict) -> None:
    keys = {str(k): str(v) for k, v in (keys or {}).items() if v}
    path = _key_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _KEY_LOCK:
        if not keys:
            try:
                os.remove(path)
            except OSError:
                pass
            _KEY_CACHE.update(path=path, sig=None, keys={})
            return
        raw = json.dumps(keys, ensure_ascii=False).encode("utf-8")
        try:
            blob, mode = civitai._dpapi(raw, True), "dpapi"
        except Exception:
            blob, mode = raw, "plain"          # 非 Windows 兜底，文件权限 0600
        payload = json.dumps({"mode": mode, "v": base64.b64encode(blob).decode()}).encode("utf-8")
        with open(path, "wb") as f:
            f.write(base64.b64encode(payload))
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        _KEY_CACHE.update(path=path, sig=_file_sig(path), keys=dict(keys))


def get_key(profile_id) -> str:
    return _load_keys().get(str(profile_id), "")


def set_key(profile_id, key: str) -> None:
    with _KEY_LOCK:
        keys = _load_keys()
        pid = str(profile_id)
        if (key or "").strip():
            keys[pid] = key.strip()
        else:
            keys.pop(pid, None)
        _save_keys(keys)


def _scrub(text: str, key: str = "") -> str:
    """异常/错误文本脱敏：去掉明文 key 与 sk- 形态的片段。"""
    s = str(text or "")
    if key:
        s = s.replace(key, "***")
    return re.sub(r"sk-[A-Za-z0-9_\-]{4,}", "sk-***", s)


# ================================================================ 建表
_SCHEMA_LOCK = threading.Lock()
_ENSURED = {"path": None}


def ensure() -> None:
    """延迟建表；DB 换路径（测试隔离）时自动重建。"""
    db = core.DB
    path = getattr(db, "path", "")
    if _ENSURED.get("path") == path:
        return
    with _SCHEMA_LOCK:
        if _ENSURED.get("path") == path:
            return
        for sql in (
            """CREATE TABLE IF NOT EXISTS ai_profiles(
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 name TEXT NOT NULL, base_url TEXT NOT NULL, model TEXT NOT NULL,
                 timeout INTEGER DEFAULT 90, max_tokens INTEGER DEFAULT 4096,
                 temperature REAL DEFAULT 0.9, concurrency INTEGER DEFAULT 3,
                 system_prompt TEXT DEFAULT '', proxy TEXT DEFAULT '',
                 active INTEGER DEFAULT 0, created_at INTEGER, updated_at INTEGER)""",
            """CREATE TABLE IF NOT EXISTS ai_batches(
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 profile_id INTEGER, service TEXT, model TEXT, mode TEXT,
                 req_count INTEGER, ok_count INTEGER DEFAULT 0, error_count INTEGER DEFAULT 0,
                 freedom REAL, length TEXT, system_prompt TEXT, source_prompt TEXT,
                 draws TEXT, warnings TEXT, created_at INTEGER)""",
            """CREATE TABLE IF NOT EXISTS ai_batch_items(
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 batch_id INTEGER NOT NULL, idx INTEGER NOT NULL,
                 status TEXT, title TEXT, concept TEXT, prompt TEXT, negative TEXT,
                 tags TEXT, locked_tags TEXT, lora_suggest TEXT, ratio TEXT,
                 error TEXT, raw TEXT, updated_at INTEGER)""",
            """CREATE TABLE IF NOT EXISTS ai_settings(
                 key TEXT PRIMARY KEY, value TEXT)""",
            "CREATE INDEX IF NOT EXISTS idx_ai_items_batch ON ai_batch_items(batch_id, idx)",
            "CREATE INDEX IF NOT EXISTS idx_ai_batches_time ON ai_batches(created_at)",
        ):
            db.x(sql)
        _ENSURED["path"] = path


# ================================================================ 小工具
def _now() -> int:
    return int(time.time())


def _clamp(v, default, lo, hi, cast=int):
    try:
        n = cast(v)
    except Exception:
        n = cast(default)
    if isinstance(n, float) and n != n:      # NaN
        n = cast(default)
    return max(lo, min(hi, n))


def _jdumps(obj) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return "[]"


def _jloads(s, default):
    try:
        v = json.loads(s)
        return v if v is not None else default
    except Exception:
        return default


def _norm(text: str) -> str:
    """比较用：小写、标点转空格、压缩空白。"""
    s = str(text or "").lower()
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", s)
    return " ".join(s.split())


def _has_phrase(text: str, phrase: str) -> bool:
    """英文按词边界比较，中文按子串比较；忽略大小写与标点。"""
    p = _norm(phrase)
    if not p:
        return False
    t = _norm(text)
    if re.fullmatch(r"[0-9a-z ]+", p):
        return re.search(r"(?<![0-9a-z])" + re.escape(p) + r"(?![0-9a-z])", t) is not None
    return p in t


# ================================================================ HTTP
class AIError(Exception):
    def __init__(self, kind: str, msg: str, status: int = 0):
        super().__init__(msg)
        self.kind = kind
        self.status = status
        self.msg = msg


def _classify(code: int) -> str:
    if code == 401:
        return "auth"
    if code == 403:
        return "forbidden"
    if code == 404:
        return "notfound"
    if code == 429:
        return "rate"
    if code == 402:
        return "paywall"
    if code in (400, 422):
        return "bad"
    return "http"


def _opener(proxy: str):
    handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
               if proxy else urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(handler)


def _is_local(host: str) -> bool:
    h = (host or "").lower()
    return h in ("127.0.0.1", "localhost", "::1", "0.0.0.0") or h.startswith("127.")


def _proxy_for(profile: dict) -> str:
    """本机强制直连；否则 profile.proxy > KREA_AI_PROXY > 既有 Civitai 代理设置。"""
    try:
        host = urllib.parse.urlparse(str(profile.get("base_url") or "")).hostname or ""
    except Exception:
        host = ""
    if _is_local(host):
        return ""
    p = (profile.get("proxy") or "").strip()
    if p:
        return p
    p = (os.environ.get("KREA_AI_PROXY") or "").strip()
    if p:
        return p
    try:
        return civitai.resolve_proxy(core.DB.get_settings())
    except Exception:
        return ""


def _endpoints(base_url: str) -> tuple[str, str, str]:
    """返回 (chat_url, models_url, alt_chat_url)。兼容 base / base+v1 / 完整 chat 路径。"""
    b = str(base_url or "").strip().rstrip("/")
    if not b:
        return "", "", ""
    if b.endswith("/chat/completions"):
        root = b[: -len("/chat/completions")]
        alt = "" if root.endswith("/v1") else root + "/chat/completions"
        return b, root + "/models", alt
    if b.endswith("/v1"):
        return b + "/chat/completions", b + "/models", b[: -len("/v1")] + "/chat/completions"
    return b + "/v1/chat/completions", b + "/v1/models", b + "/chat/completions"


def _http(url: str, payload: dict | None, key: str, timeout: float, proxy: str) -> dict:
    data = None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    try:
        with _opener(proxy).open(req, timeout=timeout) as r:
            raw = r.read(4_000_000)
        txt = raw.decode("utf-8", "replace")
        try:
            out = json.loads(txt)
        except Exception:
            raise AIError("bad", "服务返回的不是 JSON：" + _scrub(txt[:120], key))
        if not isinstance(out, (dict, list)):
            raise AIError("bad", "服务返回结构异常")
        return out
    except urllib.error.HTTPError as e:
        try:
            body = e.read(600).decode("utf-8", "replace")
        except Exception:
            body = ""
        raise AIError(_classify(e.code),
                      _scrub("HTTP %d: %s" % (e.code, body[:200]), key), e.code)
    except AIError:
        raise
    except Exception as e:
        kind = "timeout" if "timed out" in str(e).lower() else "network"
        raise AIError(kind, _scrub("%s: %s" % (type(e).__name__, e), key))


def _model_ids(data: Any) -> list[str]:
    """从 {data:[{id}]} / {models:[...]} / [ ... ] 中取出模型 id。"""
    rows = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for k in ("data", "models", "items", "result"):
            if isinstance(data.get(k), list):
                rows = data[k]
                break
        if not rows and isinstance(data.get("data"), dict):
            for k in ("models", "items"):
                if isinstance(data["data"].get(k), list):
                    rows = data["data"][k]
                    break
    out = []
    for r in rows:
        if isinstance(r, dict):
            mid = r.get("id") or r.get("name") or r.get("model")
            if mid:
                out.append(str(mid))
        elif isinstance(r, str):
            out.append(r)
    return out


def _chat(profile: dict, key: str, system: str, user: str, max_tokens: int | None = None) -> str:
    chat_url, _, alt = _endpoints(profile.get("base_url") or "")
    if not chat_url:
        raise AIError("bad", "服务地址为空")
    body = {
        "model": profile.get("model") or "",
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": float(profile.get("temperature") if profile.get("temperature") is not None else 0.9),
        "max_tokens": int(max_tokens or profile.get("max_tokens") or 4096),
        "stream": False,
    }
    timeout = float(profile.get("timeout") or 90)
    proxy = _proxy_for(profile)
    first = None
    try:
        data = _http(chat_url, body, key, timeout, proxy)
    except AIError as e:
        first = e
        if not alt or e.status not in (400, 404, 405):
            raise
        data = _http(alt, body, key, timeout, proxy)
    content = _content_of(data, key)
    if not content:
        raise AIError("bad", "服务返回内容为空" + ("：" + first.msg if first else ""))
    return content


def _content_of(data: Any, key: str) -> str:
    try:
        if isinstance(data, dict):
            choices = data.get("choices")
            if isinstance(choices, list) and choices:
                msg = choices[0].get("message") or choices[0].get("delta") or {}
                c = msg.get("content")
                if isinstance(c, list):
                    c = "".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
                if not c:
                    c = choices[0].get("text") or ""
                if c:
                    return str(c)
            for k in ("content", "text", "output_text", "response"):
                if isinstance(data.get(k), str) and data[k].strip():
                    return data[k]
    except Exception:
        pass
    return ""


# ================================================================ system / user 提示词
BASE_RULES = """You are a senior AI image prompt designer for Krea 2 (a natural-language-first image model).
Write prompts the way a photographer/director would describe a shot, not as keyword piles.

Every prompt must read as coherent natural English and cover, where relevant:
subject appearance, action/pose, environment, composition, camera & lens, visual scale,
color language, lighting, art style, material & texture, spatial relations, overall mood.

Hard rules:
- Never pad prompts with generic filler such as: masterpiece, best quality, high quality,
  8k, 4k, 16k, ultra detailed, ultra-detailed, hyper detailed, highly detailed,
  award winning, trending on artstation, perfect anatomy, sharp focus everywhere.
  Replace them with concrete visual information.
- Do not make every result a similar单人 portrait; vary subject scale, environment and framing
  according to the request.
- Respect anatomy, perspective, spatial logic and lighting consistency.
- Locked tags are mandatory and must appear verbatim in the final prompt (same wording).
- Excluded concepts must never appear in the prompt or negative prompt.
- Items in one batch must be genuinely different images; for split/random modes a structural
  difference (composition archetype, camera, scene, action, narrative beat) is required —
  swapping adjectives is not enough.
- Output STRICT JSON only, no markdown fences, no commentary. Schema:
  {"items":[{"title":"简体中文标题","concept":"简体中文创意摘要","prompt":"full English prompt",
             "negative":"English negative prompt","tags":["tag used"],
             "suggested_lora_categories":["风格/材质等中文类别"],"ratio_suggestion":"2:3"}]}
  title and concept MUST be Simplified Chinese; prompt and negative MUST be English.
"""

MODE_RULES = {
    "expand": """Mode: TAG EXPANSION (标签扩写).
Build one complete, production-ready image from the supplied tags. Selected tags are creative
direction; locked tags are mandatory. Enrich with coherent supporting detail, but do not replace,
dilute or contradict the given direction. Each item explores the same idea from a different but
faithful angle.""",
    "split": """Mode: CREATIVE SPLIT (创意裂变).
Keep the subject and core aesthetic. Every item must be a STRUCTURALLY DIFFERENT image:
different composition archetype, camera/lens, scene archetype, action or narrative beat, and
lighting logic. Plan these axes before writing so no two items share the same combination.
Variants that only change adjectives, colors or minor props are a failure.""",
    "random": """Mode: FULL RANDOM INSPIRATION (全随机灵感).
Compose freely from the supplied tag pool. Aim for unexpected yet coherent worlds. Avoid repeating
the same subject archetype or the same scene across items; distribute subjects, scales and
environments widely.""",
    "style": """Mode: STYLE EXPLORATION (定向风格探索).
Keep subject/character identity, pose family and scene fixed. Vary only art style, color language,
rendering medium, material feel and visual presentation. Each item must look like a different art
direction of the same subject, not a different character.""",
    "compose": """Mode: COMPOSITION EXPLORATION (定向构图探索).
Keep subject, art style and scene fixed. Vary only camera, lens, framing, subject placement, body
action and composition tension (foreground/midground/background layering, scale contrast,
asymmetry, perspective). Do not change the subject identity or the art style.""",
    "upgrade": """Mode: PROMPT UPGRADE (提示词升级).
Improve the supplied source prompt. Preserve its intent and every locked tag. Strengthen visual
specificity, composition logic, lighting consistency and material description. Remove generic
filler. Do not change the core subject, character identity or art style.""",
}

LENGTH_RULES = {
    "short": "Length: 35-60 English words per prompt. Dense and specific, no filler.",
    "normal": "Length: 80-130 English words per prompt. Cover the key visual dimensions naturally.",
    "long": "Length: 150-220 English words per prompt. Rich spatial and material detail, still readable.",
}

GENERIC_WORDS = (
    "masterpiece", "best quality", "high quality", "highest quality", "top quality",
    "8k", "4k", "16k", "8 k", "ultra detailed", "ultra-detailed", "ultradetailed",
    "hyper detailed", "hyperdetailed", "highly detailed", "extremely detailed",
    "award winning", "award-winning", "trending on artstation", "perfect anatomy",
    "best shadow", "absurdres", "high resolution",
)
_GENERIC_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in GENERIC_WORDS) + r")(?![a-z0-9])")


def _system_prompt(mode: str, extra: str = "") -> str:
    parts = [BASE_RULES, MODE_RULES.get(mode) or MODE_RULES["expand"]]
    if extra and extra.strip():
        parts.append("Additional user requirements (must NOT override the hard rules above, "
                     "locked tags, exclusions, or the JSON output schema):\n" + extra.strip()[:4000])
    return "\n\n".join(parts)


def _user_prompt(mode: str, k: int, offset: int, ctx: dict) -> str:
    task = {
        "mode": mode,
        "count": k,
        "index_from": offset,
        "freedom": ctx.get("freedom", 0.5),
        "length": ctx.get("length", "normal"),
        "tags": ctx.get("tags") or [],
        "locked": ctx.get("locked") or [],
        "excluded": ctx.get("excluded") or [],
        "source_prompt": ctx.get("source_prompt") or "",
    }
    freedom = float(ctx.get("freedom", 0.5))
    if freedom <= 0.25:
        freedom_rule = ("Freedom: LOW. Stay close to the provided tags; only add the minimum connective "
                        "detail needed for a coherent image.")
    elif freedom >= 0.75:
        freedom_rule = ("Freedom: HIGH. You may invent supporting elements, props, secondary subjects and "
                        "environmental storytelling, as long as locked tags, exclusions and mode rules hold.")
    else:
        freedom_rule = ("Freedom: MEDIUM. Expand sensibly around the given tags without changing their intent.")

    lines = [
        "Generate exactly %d distinct prompt item(s). They will be stored at indexes %d..%d."
        % (k, offset, offset + k - 1),
        LENGTH_RULES.get(ctx.get("length") or "normal", LENGTH_RULES["normal"]),
        freedom_rule,
        "Each locked tag must appear verbatim inside its prompt. Each excluded concept must be absent.",
        "Return only the JSON object described in the system message.",
        "",
        "TASK_JSON:",
        json.dumps(task, ensure_ascii=False),
    ]
    return "\n".join(lines)


# ================================================================ 解析
def _strip_fences(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    return s.strip()


def _balanced(s: str, start: int) -> int:
    pairs = {"{": "}", "[": "]"}
    stack = []
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(pairs[ch])
        elif ch in "}]":
            if not stack or stack.pop() != ch:
                return -1
            if not stack:
                return i
    return -1


def _extract_json(text: str):
    """容忍 ```json 围栏、前后废话、NDJSON。失败返回 None。"""
    s = _strip_fences(text)
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    for opener in "{[":
        start = s.find(opener)
        while start >= 0:
            end = _balanced(s, start)
            if end > start:
                try:
                    return json.loads(s[start:end + 1])
                except Exception:
                    pass
            start = s.find(opener, start + 1)
    objs = []
    for line in s.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{") and line.endswith("}"):
            try:
                objs.append(json.loads(line))
            except Exception:
                pass
    return objs or None


def _items_from(parsed) -> list | None:
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        for k in ("items", "results", "prompts", "data", "list"):
            v = parsed.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                for k2 in ("items", "results", "prompts"):
                    if isinstance(v.get(k2), list):
                        return v[k2]
        if "prompt" in parsed or "title" in parsed:
            return [parsed]
    return None


def _as_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    return str(v).strip()


def _as_list(v) -> list:
    if v is None:
        return []
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, dict):
                x = x.get("fragment") or x.get("name") or x.get("name_cn") or x.get("tag") or ""
            s = _as_str(x)
            if s:
                out.append(s)
        return out
    s = _as_str(v)
    return [s] if s else []


def _generic_hits(prompt: str) -> list:
    hits = []
    low = str(prompt or "").lower()
    for m in _GENERIC_RE.finditer(low):
        w = m.group(1)
        if w not in hits:
            hits.append(w)
    return hits


def _tokens(prompt: str) -> set:
    return {w for w in _norm(prompt).split() if len(w) > 2}


def _validate_item(raw, idx: int, locked: list, excluded: list, seen: dict) -> tuple[dict, list]:
    """返回 (item, warnings)。item.status = ok/error；错误逐条记录，不影响整批。"""
    warnings = []
    if not isinstance(raw, dict):
        return ({"index": idx, "status": "error", "title": "", "concept": "", "prompt": "",
                 "negative": "", "tags": [], "locked_tags": list(locked),
                 "suggested_lora_categories": [], "ratio_suggestion": "",
                 "error": "条目不是 JSON 对象"}, warnings)

    prompt = _as_str(raw.get("prompt") or raw.get("positive") or "")
    negative = _as_str(raw.get("negative") or raw.get("negative_prompt") or "")
    title = _as_str(raw.get("title") or raw.get("name") or "")
    concept = _as_str(raw.get("concept") or raw.get("summary") or raw.get("description") or "")
    tags = _as_list(raw.get("tags"))
    lora = _as_list(raw.get("suggested_lora_categories") or raw.get("lora_categories")
                    or raw.get("suggested_loras"))
    ratio = _as_str(raw.get("ratio_suggestion") or raw.get("ratio") or "")
    item = {"index": idx, "status": "ok", "title": title, "concept": concept,
            "prompt": prompt, "negative": negative, "tags": tags,
            "locked_tags": list(locked), "suggested_lora_categories": lora,
            "ratio_suggestion": ratio}

    if not prompt:
        item.update(status="error", error="AI 返回缺少 prompt 或 prompt 为空")
        return item, warnings
    if len(prompt) < 12:
        item.update(status="error", error="prompt 过短（<12 字符），疑似无效内容")
        return item, warnings

    missing = [t for t in locked if not _has_phrase(prompt, t)]
    if missing:
        item.update(status="error",
                    error="缺少锁定标签：" + "、".join(missing[:6]))
        return item, warnings

    bad = [x for x in excluded if _has_phrase(prompt, x) or _has_phrase(negative, x)]
    if bad:
        item.update(status="error",
                    error="包含排除内容：" + "、".join(bad[:6]))
        return item, warnings

    hits = _generic_hits(prompt)
    if hits:
        warnings.append("第 %d 条使用泛化词：%s；建议替换为具体视觉描述" % (idx + 1, "、".join(hits)))
        item["generic_words"] = hits[:8]

    key = _norm(prompt)
    if key in seen:
        item.update(status="error", error="与第 %d 条提示词重复" % (seen[key] + 1))
        return item, warnings
    heavy = _tokens(prompt)
    for other_key, other_idx in seen.items():
        if not other_key:
            continue
        other = set(other_key.split())
        if len(heavy) >= 20 and len(other) >= 20:
            inter = len(heavy & other)
            union = len(heavy | other)
            if union and inter / union >= 0.92:
                item.update(status="error",
                            error="与第 %d 条过于相似（仅改动少量词汇），需要结构不同的画面" % (other_idx + 1))
                return item, warnings
    seen[key] = idx
    return item, warnings


def _parse_response(text: str, want: int, offset: int, locked: list, excluded: list,
                    seen: dict) -> tuple[list, list]:
    parsed = _extract_json(text)
    rows = _items_from(parsed)
    out = []
    warnings = []
    if rows is None:
        return [], ["第 %d-%d 条：AI 返回无法解析为 JSON" % (offset + 1, offset + want)]
    for i in range(want):
        if i < len(rows):
            item, w = _validate_item(rows[i], offset + i, locked, excluded, seen)
            warnings.extend(w)
            out.append(item)
        else:
            out.append({"index": offset + i, "status": "error", "title": "", "concept": "",
                        "prompt": "", "negative": "", "tags": [], "locked_tags": list(locked),
                        "suggested_lora_categories": [], "ratio_suggestion": "",
                        "error": "AI 返回条目不足（%d/%d）" % (len(rows), want)})
    return out, warnings


# ================================================================ 数据访问
def _keys() -> dict:
    return _load_keys()


def _profile_row(pid: int) -> dict | None:
    ensure()
    return core.DB.q("SELECT * FROM ai_profiles WHERE id=?", (pid,), one=True)


def _profile_out(row: dict, keys: dict | None = None) -> dict:
    keys = _keys() if keys is None else keys
    return {
        "id": int(row["id"]),
        "name": row.get("name") or "",
        "base_url": row.get("base_url") or "",
        "model": row.get("model") or "",
        "timeout": int(row.get("timeout") or 90),
        "max_tokens": int(row.get("max_tokens") or 4096),
        "temperature": float(row.get("temperature") if row.get("temperature") is not None else 0.9),
        "concurrency": int(row.get("concurrency") or 3),
        "system_prompt": row.get("system_prompt") or "",
        "proxy": row.get("proxy") or "",
        "active": bool(row.get("active")),
        "key_configured": bool(keys.get(str(row["id"]))),
        "created_at": int(row.get("created_at") or 0),
    }


def _active_profile() -> dict | None:
    ensure()
    return core.DB.q("SELECT * FROM ai_profiles WHERE active=1 ORDER BY id LIMIT 1", one=True)


def _resolve_profile(profile_id: int | None) -> dict:
    if profile_id:
        row = _profile_row(int(profile_id))
        if not row:
            raise HTTPException(status_code=404, detail="AI 服务配置不存在")
        return row
    row = _active_profile()
    if not row:
        raise HTTPException(status_code=400, detail="未配置 AI 服务：请先在设置中新增并启用一个 profile")
    return row


def _batch_item_out(row: dict) -> dict:
    return {
        "index": int(row.get("idx") or 0),
        "status": row.get("status") or "error",
        "title": row.get("title") or "",
        "concept": row.get("concept") or "",
        "prompt": row.get("prompt") or "",
        "negative": row.get("negative") or "",
        "tags": _jloads(row.get("tags"), []),
        "locked_tags": _jloads(row.get("locked_tags"), []),
        "suggested_lora_categories": _jloads(row.get("lora_suggest"), []),
        "ratio_suggestion": row.get("ratio") or "",
        **({"error": row["error"]} if row.get("error") else {}),
    }


def _save_item(batch_id: int, item: dict, raw: Any = None) -> None:
    core.DB.x(
        """INSERT INTO ai_batch_items(batch_id,idx,status,title,concept,prompt,negative,tags,
           locked_tags,lora_suggest,ratio,error,raw,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (batch_id, item["index"], item["status"], item.get("title", ""), item.get("concept", ""),
         item.get("prompt", ""), item.get("negative", ""),
         _jdumps(item.get("tags") or []), _jdumps(item.get("locked_tags") or []),
         _jdumps(item.get("suggested_lora_categories") or []), item.get("ratio_suggestion", ""),
         item.get("error") or "", _jdumps(raw)[:4000] if raw is not None else "", _now()))


# ================================================================ 模型
class ProfileIn(BaseModel):
    model_config = {"extra": "allow"}
    name: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    timeout: int | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    concurrency: int | None = None
    system_prompt: str | None = None
    proxy: str | None = None


class DrawTagIn(BaseModel):
    model_config = {"extra": "allow"}
    name_cn: str = ""
    fragment: str = ""
    guide: str = ""


class DrawIn(BaseModel):
    model_config = {"extra": "allow"}
    tags: list[DrawTagIn] = []
    locked: list[str] = []
    excluded: list[str] = []


class GenerateIn(BaseModel):
    model_config = {"extra": "allow"}
    profile_id: int | None = None
    mode: str = "expand"
    count: int = 1
    draws: list[DrawIn] = []
    freedom: float = 0.5
    length: str = "normal"
    system_prompt: str | None = None
    source_prompt: str | None = None
    save: bool = True


class AiSettingsIn(BaseModel):
    model_config = {"extra": "allow"}
    auto_draw: bool | None = None
    max_images: int | None = None
    budget_note: str | None = None


def _check_base_url(url: str) -> str:
    u = str(url or "").strip().rstrip("/")
    if not u:
        raise HTTPException(status_code=400, detail="服务地址不能为空")
    if not re.match(r"^https?://", u):
        raise HTTPException(status_code=400, detail="服务地址必须以 http:// 或 https:// 开头")
    return u


# ================================================================ 路由：profiles
@router.get("/profiles")
def list_profiles():
    ensure()
    keys = _keys()
    rows = core.DB.q("SELECT * FROM ai_profiles ORDER BY id")
    items = [_profile_out(r, keys) for r in rows]
    active = next((i["id"] for i in items if i["active"]), None)
    return {"ok": True, "items": items, "active_id": active}


@router.post("/profiles")
def create_profile(body: ProfileIn):
    ensure()
    name = (body.name or "").strip()
    base_url = _check_base_url(body.base_url)
    model = (body.model or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    if not model:
        raise HTTPException(status_code=400, detail="模型名称不能为空")
    ts = _now()
    is_first = not core.DB.q("SELECT id FROM ai_profiles LIMIT 1", one=True)
    pid = core.DB.x(
        """INSERT INTO ai_profiles(name,base_url,model,timeout,max_tokens,temperature,concurrency,
           system_prompt,proxy,active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name, base_url, model,
         _clamp(body.timeout, 90, 5, 600), _clamp(body.max_tokens, 4096, 64, 32768),
         _clamp(body.temperature, 0.9, 0.0, 2.0, float),
         _clamp(body.concurrency, 3, 1, 8), (body.system_prompt or "").strip(),
         (body.proxy or "").strip(), 1 if is_first else 0, ts, ts))
    if body.api_key is not None:
        set_key(pid, body.api_key)
    row = _profile_row(pid)
    return {"ok": True, "item": _profile_out(row)}


@router.patch("/profiles/{pid}")
def update_profile(pid: int, body: ProfileIn):
    ensure()
    row = _profile_row(pid)
    if not row:
        raise HTTPException(status_code=404, detail="AI 服务配置不存在")
    sets, args = [], []
    if body.name is not None:
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="名称不能为空")
        sets.append("name=?")
        args.append(name)
    if body.base_url is not None:
        sets.append("base_url=?")
        args.append(_check_base_url(body.base_url))
    if body.model is not None:
        model = (body.model or "").strip()
        if not model:
            raise HTTPException(status_code=400, detail="模型名称不能为空")
        sets.append("model=?")
        args.append(model)
    if body.timeout is not None:
        sets.append("timeout=?")
        args.append(_clamp(body.timeout, row["timeout"] or 90, 5, 600))
    if body.max_tokens is not None:
        sets.append("max_tokens=?")
        args.append(_clamp(body.max_tokens, row["max_tokens"] or 4096, 64, 32768))
    if body.temperature is not None:
        sets.append("temperature=?")
        args.append(_clamp(body.temperature, row["temperature"] or 0.9, 0.0, 2.0, float))
    if body.concurrency is not None:
        sets.append("concurrency=?")
        args.append(_clamp(body.concurrency, row["concurrency"] or 3, 1, 8))
    if body.system_prompt is not None:
        sets.append("system_prompt=?")
        args.append(body.system_prompt.strip())
    if body.proxy is not None:
        sets.append("proxy=?")
        args.append(body.proxy.strip())
    if sets:
        sets.append("updated_at=?")
        args.append(_now())
        core.DB.x("UPDATE ai_profiles SET %s WHERE id=?" % ",".join(sets), tuple(args) + (pid,))
    if body.api_key is not None:
        set_key(pid, body.api_key)
    return {"ok": True, "item": _profile_out(_profile_row(pid))}


@router.delete("/profiles/{pid}")
def delete_profile(pid: int):
    ensure()
    row = _profile_row(pid)
    if not row:
        raise HTTPException(status_code=404, detail="AI 服务配置不存在")
    core.DB.x("DELETE FROM ai_profiles WHERE id=?", (pid,))
    set_key(pid, "")
    if row.get("active"):
        nxt = core.DB.q("SELECT id FROM ai_profiles ORDER BY id LIMIT 1", one=True)
        if nxt:
            core.DB.x("UPDATE ai_profiles SET active=1 WHERE id=?", (nxt["id"],))
    return {"ok": True}


@router.post("/profiles/{pid}/activate")
def activate_profile(pid: int):
    ensure()
    if not _profile_row(pid):
        raise HTTPException(status_code=404, detail="AI 服务配置不存在")
    core.DB.x("UPDATE ai_profiles SET active=0 WHERE active<>0")
    core.DB.x("UPDATE ai_profiles SET active=1, updated_at=? WHERE id=?", (_now(), pid))
    return {"ok": True, "active_id": pid}


@router.get("/profiles/{pid}/models")
def profile_models(pid: int):
    ensure()
    row = _profile_row(pid)
    if not row:
        raise HTTPException(status_code=404, detail="AI 服务配置不存在")
    key = get_key(pid)
    if not key:
        return {"ok": False, "error": "未配置 API Key：该服务需要鉴权，请先填写 API Key"}
    profile = _profile_out(row)
    _, models_url, _ = _endpoints(profile["base_url"])
    try:
        data = _http(models_url, None, key, float(profile["timeout"]), _proxy_for(profile))
        ids = _model_ids(data)
        if not ids:
            return {"ok": False, "error": "服务有响应但未返回模型列表（可能不支持 /models 接口）"}
        return {"ok": True, "items": ids, "count": len(ids)}
    except AIError as e:
        return {"ok": False, "error": _scrub(e.msg, key), "status": e.status}


@router.post("/profiles/{pid}/test")
def test_profile(pid: int):
    ensure()
    row = _profile_row(pid)
    if not row:
        raise HTTPException(status_code=404, detail="AI 服务配置不存在")
    profile = _profile_out(row)
    key = get_key(pid)
    t0 = time.time()
    base = {"ok": False, "status": 0, "latency_ms": 0, "models_count": 0, "error": ""}
    if not key:
        base["error"] = "未配置 API Key：请在配置中填写（ChatGPT 网页订阅不含 API 额度）"
        return base

    proxy = _proxy_for(profile)
    timeout = min(float(profile["timeout"]), 20.0)
    _, models_url, _ = _endpoints(profile["base_url"])

    def done(ok, status, count, err=""):
        return {"ok": ok, "status": status, "models_count": count,
                "latency_ms": int((time.time() - t0) * 1000), "error": _scrub(err, key)}

    try:
        data = _http(models_url, None, key, timeout, proxy)
        ids = _model_ids(data)
        if ids:
            return done(True, 200, len(ids))
        first = AIError("bad", "服务未返回模型列表", 200)
    except AIError as e:
        first = e
        if e.kind in ("auth", "forbidden", "paywall"):
            return done(False, e.status, 0, e.msg)

    if not profile["model"]:
        return done(False, first.status, 0, first.msg + "；且未配置模型名称，无法回退到 chat 测试")

    body = {"model": profile["model"],
            "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
            "max_tokens": 8, "temperature": 0, "stream": False}
    chat_url, _, alt = _endpoints(profile["base_url"])
    try:
        try:
            data = _http(chat_url, body, key, max(timeout, 20.0), proxy)
        except AIError as e:
            if not alt or e.status not in (400, 404, 405):
                raise
            data = _http(alt, body, key, max(timeout, 20.0), proxy)
        if _content_of(data, key):
            return done(True, 200, 0)
        return done(False, 200, 0, "chat 接口有响应但内容为空")
    except AIError as e:
        return done(False, e.status or first.status, 0, e.msg)


# ================================================================ 路由：生成
def _collect(draws: list) -> tuple[list, list, list]:
    tags, locked, excluded = [], [], []
    for d in draws or []:
        for t in (d.tags or []):
            tags.append({"name_cn": (t.name_cn or "").strip(),
                         "fragment": (t.fragment or "").strip(),
                         "guide": (t.guide or "").strip()})
        for x in (d.locked or []):
            s = _as_str(x)
            if s and s not in locked:
                locked.append(s)
        for x in (d.excluded or []):
            s = _as_str(x)
            if s and s not in excluded:
                excluded.append(s)
    tags = [t for t in tags if t["name_cn"] or t["fragment"] or t["guide"]]
    return tags, locked, excluded


def _generate_batch(profile: dict, key: str, mode: str, count: int, ctx: dict,
                    extra_system: str) -> tuple[list, list]:
    system = _system_prompt(mode, extra_system)
    per_item = {"short": 320, "normal": 430, "long": 640}.get(ctx.get("length") or "normal", 430)
    chunks = [(off, min(CHUNK, count - off)) for off in range(0, count, CHUNK)]
    workers = max(1, min(int(profile.get("concurrency") or 3), len(chunks), 8))
    raw_by_offset: dict[int, list] = {}
    err_by_offset: dict[int, str] = {}

    def run(off: int, k: int):
        want = min(int(per_item * k * 1.25) + 160, int(profile.get("max_tokens") or 4096))
        text = _chat(profile, key, system, _user_prompt(mode, k, off, ctx), max_tokens=want)
        return text

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run, off, k): (off, k) for off, k in chunks}
        for fut in as_completed(futs):
            off, k = futs[fut]
            try:
                raw_by_offset[off] = [fut.result(), k]
            except AIError as e:
                err_by_offset[off] = _scrub(e.msg, key) or "请求失败"
            except Exception as e:     # 并发层兜底，绝不丢整批
                err_by_offset[off] = _scrub("%s: %s" % (type(e).__name__, e), key)

    items, warnings = [], []
    seen: dict[str, int] = {}
    locked, excluded = ctx.get("locked") or [], ctx.get("excluded") or []
    for off, k in chunks:
        if off in raw_by_offset:
            text, _ = raw_by_offset[off]
            got, w = _parse_response(text, k, off, locked, excluded, seen)
            items.extend(got)
            warnings.extend(w)
        else:
            msg = err_by_offset.get(off) or "请求失败"
            for i in range(off, off + k):
                items.append({"index": i, "status": "error", "title": "", "concept": "",
                              "prompt": "", "negative": "", "tags": [],
                              "locked_tags": list(locked), "suggested_lora_categories": [],
                              "ratio_suggestion": "", "error": msg})
    items.sort(key=lambda x: x["index"])
    return items, warnings


@router.post("/generate")
def generate(body: GenerateIn):
    ensure()
    mode = (body.mode or "expand").strip().lower()
    if mode not in MODES:
        raise HTTPException(status_code=400,
                            detail="未知创作模式：%s（可选：%s）" % (mode, ", ".join(MODES)))
    length = (body.length or "normal").strip().lower()
    if length not in LENGTHS:
        length = "normal"
    try:
        count = int(body.count)
    except Exception:
        raise HTTPException(status_code=400, detail="count 必须是整数")
    if count > MAX_COUNT:
        raise HTTPException(status_code=400, detail="单批最多 %d 条，请分批生成" % MAX_COUNT)
    count = max(1, count)

    source_prompt = (body.source_prompt or "").strip()
    if mode == "upgrade" and not source_prompt:
        raise HTTPException(status_code=400, detail="提示词升级模式需要提供 source_prompt")

    row = _resolve_profile(body.profile_id)
    profile = _profile_out(row)
    key = get_key(profile["id"])
    if not key:
        raise HTTPException(status_code=400,
                            detail="当前 AI 服务未配置 API Key，无法调用；请先填写 Key（不会使用任何内置假数据）")
    if not profile["model"]:
        raise HTTPException(status_code=400, detail="当前 AI 服务未配置模型名称")

    tags, locked, excluded = _collect(body.draws)
    conflict = [t for t in locked if any(_norm(t) == _norm(x) for x in excluded)]
    if conflict:
        raise HTTPException(status_code=400,
                            detail="锁定标签与排除标签冲突：" + "、".join(conflict[:5]))

    freedom = _clamp(body.freedom, 0.5, 0.0, 1.0, float)
    ctx = {"tags": tags, "locked": locked, "excluded": excluded,
           "freedom": freedom, "length": length, "source_prompt": source_prompt}
    extra = "\n\n".join(x for x in [(profile.get("system_prompt") or "").strip(),
                                    (body.system_prompt or "").strip()] if x)

    items, warnings = _generate_batch(profile, key, mode, count, ctx, extra)

    ok_count = sum(1 for i in items if i["status"] == "ok")
    batch_id = 0
    if body.save:
        batch_id = core.DB.x(
            """INSERT INTO ai_batches(profile_id,service,model,mode,req_count,ok_count,error_count,
               freedom,length,system_prompt,source_prompt,draws,warnings,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (profile["id"], profile["base_url"], profile["model"], mode, count, ok_count,
             count - ok_count, freedom, length, extra, source_prompt,
             _jdumps([{"tags": [t.model_dump() for t in (d.tags or [])],
                       "locked": list(d.locked or []), "excluded": list(d.excluded or [])}
                      for d in body.draws]),
             _jdumps(warnings), _now()))
        for it in items:
            _save_item(batch_id, it)

    out = {"ok": ok_count > 0, "batch_id": batch_id, "profile_id": profile["id"],
           "service": profile["base_url"], "model": profile["model"], "mode": mode,
           "count": count, "ok_count": ok_count, "items": items, "warnings": warnings}
    if ok_count == 0:
        out["error"] = "全部条目生成失败，请检查服务连通性、模型名称或 max_tokens 设置"
        out["warnings"] = warnings + ["批次全部失败，可能原因：网络不通、Key 无效、max_tokens 过小导致 JSON 被截断"]
    return out


@router.post("/batches/{batch_id}/items/{index}/retry")
def retry_item(batch_id: int, index: int):
    ensure()
    batch = core.DB.q("SELECT * FROM ai_batches WHERE id=?", (batch_id,), one=True)
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    item = core.DB.q("SELECT * FROM ai_batch_items WHERE batch_id=? AND idx=?",
                     (batch_id, index), one=True)
    if not item:
        raise HTTPException(status_code=404, detail="批次条目不存在")
    profile_id = batch.get("profile_id")
    row = _profile_row(int(profile_id)) if profile_id else None
    if not row:
        raise HTTPException(status_code=400, detail="原批次使用的 AI 服务已被删除，无法重试")
    profile = _profile_out(row)
    key = get_key(profile["id"])
    if not key:
        raise HTTPException(status_code=400, detail="该 AI 服务未配置 API Key，无法重试")

    draws = _jloads(batch.get("draws"), [])
    ctx = {
        "tags": [], "locked": [], "excluded": [],
        "freedom": float(batch.get("freedom") if batch.get("freedom") is not None else 0.5),
        "length": batch.get("length") or "normal",
        "source_prompt": batch.get("source_prompt") or "",
    }
    for d in draws:
        for t in (d.get("tags") or []):
            if isinstance(t, dict):
                ctx["tags"].append(t)
        for x in (d.get("locked") or []):
            if x and x not in ctx["locked"]:
                ctx["locked"].append(x)
        for x in (d.get("excluded") or []):
            if x and x not in ctx["excluded"]:
                ctx["excluded"].append(x)

    # 重试时与其它已有条目去重（排除本条）
    seen = {}
    for r in core.DB.q("SELECT idx, prompt FROM ai_batch_items WHERE batch_id=? AND idx<>?",
                       (batch_id, index)):
        if r.get("prompt"):
            seen[_norm(r["prompt"])] = int(r["idx"])

    system = _system_prompt(batch.get("mode") or "expand", batch.get("system_prompt") or "")
    per_item = {"short": 320, "normal": 430, "long": 640}.get(ctx["length"], 430)
    want = min(per_item * 2, int(profile.get("max_tokens") or 4096))
    err = ""
    try:
        text = _chat(profile, key, system, _user_prompt(batch.get("mode") or "expand", 1, index, ctx),
                     max_tokens=want)
        got, warnings = _parse_response(text, 1, index, ctx["locked"], ctx["excluded"], seen)
        new_item = got[0]
        new_item["index"] = index
    except AIError as e:
        new_item = {"index": index, "status": "error", "title": "", "concept": "", "prompt": "",
                    "negative": "", "tags": [], "locked_tags": list(ctx["locked"]),
                    "suggested_lora_categories": [], "ratio_suggestion": "",
                    "error": _scrub(e.msg, key)}
        warnings = []
        err = new_item["error"]

    core.DB.x(
        """UPDATE ai_batch_items SET status=?,title=?,concept=?,prompt=?,negative=?,tags=?,
           locked_tags=?,lora_suggest=?,ratio=?,error=?,updated_at=? WHERE batch_id=? AND idx=?""",
        (new_item["status"], new_item.get("title", ""), new_item.get("concept", ""),
         new_item.get("prompt", ""), new_item.get("negative", ""),
         _jdumps(new_item.get("tags") or []), _jdumps(new_item.get("locked_tags") or []),
         _jdumps(new_item.get("suggested_lora_categories") or []),
         new_item.get("ratio_suggestion", ""), new_item.get("error") or "", _now(),
         batch_id, index))
    core.DB.x(
        "UPDATE ai_batches SET ok_count=(SELECT COUNT(*) FROM ai_batch_items WHERE batch_id=? AND status='ok'), "
        "error_count=(SELECT COUNT(*) FROM ai_batch_items WHERE batch_id=? AND status<>'ok') WHERE id=?",
        (batch_id, batch_id, batch_id))
    return {"ok": new_item["status"] == "ok", "batch_id": batch_id, "item": new_item,
            "warnings": warnings, **({"error": err} if err else {})}


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int):
    ensure()
    batch = core.DB.q("SELECT * FROM ai_batches WHERE id=?", (batch_id,), one=True)
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    rows = core.DB.q("SELECT * FROM ai_batch_items WHERE batch_id=? ORDER BY idx", (batch_id,))
    meta = {k: batch.get(k) for k in ("id", "profile_id", "service", "model", "mode", "req_count",
                                      "ok_count", "error_count", "freedom", "length",
                                      "source_prompt", "created_at")}
    meta["system_prompt"] = batch.get("system_prompt") or ""
    meta["draws"] = _jloads(batch.get("draws"), [])
    meta["warnings"] = _jloads(batch.get("warnings"), [])
    return {"ok": True, "batch": meta, "items": [_batch_item_out(r) for r in rows]}


# ================================================================ 路由：自动抽卡限额设置
AI_DEFAULT_SETTINGS = {"auto_draw": False, "max_images": 16, "budget_note": ""}


def _ai_settings() -> dict:
    out = dict(AI_DEFAULT_SETTINGS)
    try:
        for r in core.DB.q("SELECT key,value FROM ai_settings"):
            if r.get("key") in out:
                out[r["key"]] = _jloads(r.get("value"), out[r["key"]])
    except Exception:
        pass
    return out


@router.get("/settings")
def get_ai_settings():
    ensure()
    keys = _keys()
    rows = core.DB.q("SELECT * FROM ai_profiles ORDER BY id")
    profiles = [{"id": int(r["id"]), "name": r.get("name") or "", "base_url": r.get("base_url") or "",
                 "model": r.get("model") or "", "active": bool(r.get("active")),
                 "key_configured": bool(keys.get(str(r["id"])))} for r in rows]
    active_id = next((p["id"] for p in profiles if p["active"]), None)
    return {"ok": True, "profiles": profiles, "active_id": active_id,
            "active": next((p for p in profiles if p["id"] == active_id), None),
            **_ai_settings()}


@router.post("/settings")
def save_ai_settings(body: AiSettingsIn):
    ensure()
    patch = {}
    if body.auto_draw is not None:
        patch["auto_draw"] = bool(body.auto_draw)
    if body.max_images is not None:
        patch["max_images"] = _clamp(body.max_images, AI_DEFAULT_SETTINGS["max_images"], 1, 200)
    if body.budget_note is not None:
        patch["budget_note"] = str(body.budget_note)[:500]
    for k, v in patch.items():
        core.DB.x("INSERT INTO ai_settings(key,value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (k, _jdumps(v)))
    return get_ai_settings()
