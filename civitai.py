# -*- coding: utf-8 -*-
"""Civitai 官方 REST API 客户端。

- 只走官方 /api/v1/*，不做网页抓取。
- 代理：设置里显式配置 > 环境变量 > Windows 系统代理 > 直连。
- API Key 用 Windows DPAPI 加密落盘，绝不出现在日志/前端产物/交付包里。
- 只读接口做有界重试 + 磁盘缓存（离线可用），写操作（下载）不缓存。
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://civitai.com/api/v1"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
CACHE_DIR = os.path.join(DATA, "civitai_cache")
SECRET_FILE = os.path.join(DATA, "secret.dat")
KEYRING_SERVICE = "studio-civitai"
KEYRING_USER = "api-key"
UA = "krea-studio/1.6 (+local use)"
ALLOWED_HOSTS = ("civitai.com", "www.civitai.com", "image.civitai.com",
                 "civitai-prod.nyc3.digitaloceanspaces.com", "civitai-prod.nyc3.cdn.digitaloceanspaces.com")


# ---------------------------------------------------------------- 密钥（DPAPI）
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("DPAPI 仅在 Windows 可用")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in, keep = _blob(data)
    blob_out = _DATA_BLOB()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    args = [ctypes.byref(blob_in), None, None, None, None,
            (0x1 if protect else 0), ctypes.byref(blob_out)]
    if not fn(*args):
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _keyring():
    """可选依赖：装了 keyring 就用系统钥匙串（Windows 凭据管理器 / macOS Keychain / Secret Service）。"""
    if os.environ.get("STUDIO_NO_KEYRING"):
        return None
    try:
        import keyring  # type: ignore
        return keyring
    except Exception:
        return None


def save_key(key: str) -> None:
    os.makedirs(DATA, exist_ok=True)
    key = (key or "").strip()
    kr = _keyring()
    if kr is not None:
        try:
            if key:
                kr.set_password(KEYRING_SERVICE, KEYRING_USER, key)
            else:
                try:
                    kr.delete_password(KEYRING_SERVICE, KEYRING_USER)
                except Exception:
                    pass
            try:
                os.remove(SECRET_FILE)
            except OSError:
                pass
            return
        except Exception:
            pass          # 钥匙串不可用（未解锁/无后端）时退回本地文件
    if not key:
        try:
            os.remove(SECRET_FILE)
        except OSError:
            pass
        return
    raw = key.encode("utf-8")
    try:
        blob = _dpapi(raw, True)
        mode = "dpapi"
    except Exception:
        blob, mode = raw, "plain"          # 非 Windows 兜底，文件权限 0600
    with open(SECRET_FILE, "wb") as f:
        f.write(base64.b64encode(json.dumps({"mode": mode, "v": base64.b64encode(blob).decode()}).encode()))
    try:
        os.chmod(SECRET_FILE, 0o600)
    except Exception:
        pass


def load_key() -> str:
    kr = _keyring()
    if kr is not None:
        try:
            value = kr.get_password(KEYRING_SERVICE, KEYRING_USER)
            if value:
                return value
        except Exception:
            pass
    try:
        with open(SECRET_FILE, "rb") as f:
            meta = json.loads(base64.b64decode(f.read()))
        blob = base64.b64decode(meta["v"])
        if meta.get("mode") == "dpapi":
            return _dpapi(blob, False).decode("utf-8")
        return blob.decode("utf-8")
    except Exception:
        return ""


def key_state() -> dict:
    """只返回是否已配置与指纹，绝不回传明文。"""
    k = load_key()
    if not k:
        return {"configured": False}
    mode = "dpapi" if os.name == "nt" else "plain"
    if _keyring() is not None:
        try:
            if _keyring().get_password(KEYRING_SERVICE, KEYRING_USER):
                mode = "keyring"
        except Exception:
            pass
    return {"configured": True, "hint": "…" + k[-4:] if len(k) > 4 else "已设置",
            "len": len(k), "mode": mode}


# ---------------------------------------------------------------- 代理
def system_proxy() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enable = winreg.QueryValueEx(k, "ProxyEnable")[0]
        server = winreg.QueryValueEx(k, "ProxyServer")[0]
        if enable and server:
            if "=" in server:
                for part in server.split(";"):
                    if part.lower().startswith("http="):
                        return "http://" + part.split("=", 1)[1]
            return server if server.startswith("http") else "http://" + server
    except Exception:
        pass
    return ""


def resolve_proxy(cfg: dict | None = None) -> str:
    cfg = cfg or {}
    mode = (cfg.get("civitaiProxyMode") or "system").lower()
    if mode == "none":
        return ""
    if mode == "custom" and cfg.get("civitaiProxy"):
        return cfg["civitaiProxy"].strip()
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = os.environ.get(k)
        if v:
            return v
    return system_proxy()


def opener(cfg: dict | None = None):
    proxy = resolve_proxy(cfg)
    handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
               if proxy else urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(handler)


class _StripAuthOnCrossHost(urllib.request.HTTPRedirectHandler):
    """Civitai 下载会 302 到 S3 预签名地址；把 Bearer 带到 S3 会触发 400。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        old_host = urllib.parse.urlparse(req.full_url).hostname or ""
        new_host = urllib.parse.urlparse(newurl).hostname or ""
        if old_host != new_host:
            try:
                new.remove_header("Authorization")
            except Exception:
                pass
            new.headers.pop("Authorization", None)
            new.unredirected_hdrs.pop("Authorization", None)
        return new


def download_opener(cfg: dict | None = None):
    """下载/取图专用：保留代理，跨域重定向时去掉 Authorization。"""
    proxy = resolve_proxy(cfg)
    handlers = [_StripAuthOnCrossHost()]
    handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                    if proxy else urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


# ---------------------------------------------------------------- 低层请求
class CivitaiError(Exception):
    def __init__(self, kind: str, msg: str, code: int = 0):
        super().__init__(msg)
        self.kind = kind          # auth | forbidden | rate | timeout | network | http | bad
        self.code = code
        self.msg = msg


def _classify(code: int, body: str = "") -> str:
    if code in (401,):
        return "auth"
    if code in (403,):
        return "forbidden"
    if code == 429:
        return "rate"
    if code in (402,):
        return "paywall"
    return "http"


def request_json(path: str, params: dict | None = None, cfg: dict | None = None,
                 timeout: float | None = None, retries: int = 2, cache_ttl: int = 300) -> dict:
    cfg = cfg or {}
    q = {k: v for k, v in (params or {}).items() if v not in (None, "", [], "all")}
    url = BASE + path + ("?" + urllib.parse.urlencode(q, doseq=True) if q else "")
    ck = os.path.join(CACHE_DIR, _cache_name(path, q))
    if cache_ttl and os.path.isfile(ck) and time.time() - os.path.getmtime(ck) < cache_ttl:
        try:
            with open(ck, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass

    to = float(timeout or cfg.get("civitaiTimeout") or 25)
    key = load_key()
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key

    last = None
    for attempt in range(max(0, retries) + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener(cfg).open(req, timeout=to) as r:
                data = json.loads(r.read().decode("utf-8"))
            if cache_ttl:
                os.makedirs(CACHE_DIR, exist_ok=True)
                with open(ck, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
            return data
        except urllib.error.HTTPError as e:
            body = e.read(300).decode("utf-8", "ignore")
            last = CivitaiError(_classify(e.code, body), f"HTTP {e.code}: {body[:160]}", e.code)
            if e.code in (401, 402, 403, 404):
                raise last
            time.sleep(0.8 * (attempt + 1))
        except Exception as e:
            kind = "timeout" if "timed out" in str(e).lower() else "network"
            last = CivitaiError(kind, f"{type(e).__name__}: {e}")
            time.sleep(0.8 * (attempt + 1))
    # 网络失败时用旧缓存兜底（明确标记 stale）
    if os.path.isfile(ck):
        try:
            with open(ck, encoding="utf-8") as f:
                d = json.load(f)
            d["_stale"] = True
            return d
        except Exception:
            pass
    raise last or CivitaiError("unknown", "请求失败")


def _cache_name(path: str, q: dict) -> str:
    import hashlib
    raw = path + "?" + urllib.parse.urlencode(sorted((str(k), str(v)) for k, v in q.items()))
    return hashlib.sha1(raw.encode()).hexdigest() + ".json"


def url_allowed(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except Exception:
        return False
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


# ---------------------------------------------------------------- 归一化
ALLOWED_TAGS = {
    "p", "br", "b", "strong", "i", "em", "u", "s", "ul", "ol", "li", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6", "code", "pre", "span", "div", "hr",
    "table", "thead", "tbody", "tr", "td", "th", "a", "img",
}
ALLOWED_ATTR = {"a": {"href", "title"}, "img": {"src", "alt"}}


def sanitize_html(html: str) -> str:
    """白名单清洗远程介绍：只保留基础排版标签，链接/图片只允许 http(s)。"""
    from html import escape
    from html.parser import HTMLParser

    class _P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.out = []
            self.depth_skip = 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "iframe", "object", "embed"):
                self.depth_skip += 1
                return
            if self.depth_skip or tag not in ALLOWED_TAGS:
                return
            safe = []
            for k, v in attrs:
                if k not in ALLOWED_ATTR.get(tag, set()) or not v:
                    continue
                if k in ("href", "src") and not v.lower().startswith(("http://", "https://", "/")):
                    continue
                safe.append(' %s="%s"' % (k, escape(v, quote=True)))
            self.out.append("<%s%s>" % (tag, "".join(safe)))

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)

        def handle_endtag(self, tag):
            if tag in ("script", "style", "iframe", "object", "embed"):
                self.depth_skip = max(0, self.depth_skip - 1)
                return
            if self.depth_skip or tag not in ALLOWED_TAGS or tag in ("br", "hr", "img"):
                return
            self.out.append("</%s>" % tag)

        def handle_data(self, data):
            if not self.depth_skip:
                self.out.append(escape(data))

    p = _P()
    try:
        p.feed(str(html or ""))
        out = "".join(p.out)
    except Exception:
        out = escape(str(html or ""))
    return out[:20000]


def _img(u: str, w=0, h=0) -> str:
    return u or ""


def norm_version(v: dict) -> dict:
    files = v.get("files") or []
    primary = next((f for f in files if f.get("primary")), files[0] if files else {})
    fmeta = primary.get("metadata") or {}
    h = primary.get("hashes") or {}
    return {
        "id": v.get("id"),
        "modelId": v.get("modelId"),
        "name": v.get("name"),
        "baseModel": v.get("baseModel"),
        "baseModelType": v.get("baseModelType"),
        "publishedAt": v.get("publishedAt"),
        "createdAt": v.get("createdAt"),
        "trainedWords": v.get("trainedWords") or [],
        "description": v.get("description") or "",
        "downloadUrl": primary.get("downloadUrl") or v.get("downloadUrl") or "",
        "filename": primary.get("name") or "",
        "sizeKB": primary.get("sizeKB") or 0,
        "format": fmeta.get("format") or "",
        "precision": fmeta.get("fp") or "",
        "sha256": (h.get("SHA256") or "").upper(),
        "autov2": (h.get("AutoV2") or "").upper(),
        "pickleScan": primary.get("pickleScanResult") or "",
        "virusScan": primary.get("virusScanResult") or "",
        "images": [{"url": i.get("url"), "width": i.get("width"), "height": i.get("height"),
                    "nsfw": i.get("nsfwLevel"), "type": i.get("type")}
                   for i in (v.get("images") or [])][:12],
        "stats": v.get("stats") or {},
    }


def _first_cover(vs: list[dict]) -> str:
    """搜索结果的第一个版本不一定有图；逐版本找第一张非视频图。"""
    for v in vs:
        for im in v.get("images") or []:
            url = im.get("url") or ""
            if not url:
                continue
            if im.get("type") == "video" or url.lower().split("?")[0].endswith((".mp4", ".webm", ".mov")):
                continue
            return url
    return ""


def norm_model(m: dict) -> dict:
    vs = [norm_version(v) for v in (m.get("modelVersions") or [])]
    stats = m.get("stats") or {}
    lic = []
    if m.get("allowCommercialUse"):
        lic.append("商用：" + "/".join(m["allowCommercialUse"]) if isinstance(m["allowCommercialUse"], list)
                   else "商用：" + str(m["allowCommercialUse"]))
    if m.get("allowDerivatives") is not None:
        lic.append("允许二创：" + ("是" if m["allowDerivatives"] else "否"))
    if m.get("allowNoCredit") is not None:
        lic.append("可不署名：" + ("是" if m["allowNoCredit"] else "否"))
    if m.get("allowDifferentLicense") is not None:
        lic.append("可换协议：" + ("是" if m["allowDifferentLicense"] else "否"))
    return {
        "id": m.get("id"),
        "name": m.get("name"),
        "type": m.get("type"),
        "nsfw": m.get("nsfw"),
        "nsfwLevel": m.get("nsfwLevel"),
        "creator": (m.get("creator") or {}).get("username") or "",
        "creatorImage": (m.get("creator") or {}).get("image") or "",
        "tags": m.get("tags") or [],
        "description": sanitize_html(m.get("description") or ""),
        "stats": stats,
        "license": lic,
        "versions": vs,
        "baseModels": m.get("baseModels") or [],
        "url": f"https://civitai.com/models/{m.get('id')}",
        "cover": _first_cover(vs),
    }


# ---------------------------------------------------------------- 业务接口
def search_models(cfg: dict | None = None, **kw) -> dict:
    """参数与官方一致：limit/query/tag/username/types/sort/period/baseModels/nsfw/cursor。"""
    params = {"limit": kw.get("limit") or 24}
    for src, dst in (("query", "query"), ("tag", "tag"), ("username", "username"),
                     ("types", "types"), ("sort", "sort"), ("period", "period"),
                     ("baseModels", "baseModels"),
                     ("cursor", "cursor"), ("primaryFileOnly", "primaryFileOnly")):
        if kw.get(src):
            params[dst] = kw[src]
    # /models 的 nsfw 是布尔过滤（与 /images 的 None|Soft|Mature 枚举不同）
    ns = (kw.get("nsfw") or "").strip()
    if ns:
        params["nsfw"] = ns.lower() not in ("none", "sfw", "false", "0")
    data = request_json("/models", params, cfg)
    items = [norm_model(m) for m in (data.get("items") or [])]
    meta = data.get("metadata") or {}
    return {"items": items, "nextCursor": meta.get("nextCursor"), "nextPage": meta.get("nextPage"),
            "stale": bool(data.get("_stale")), "count": len(items)}


def model(model_id: int, cfg: dict | None = None) -> dict:
    # 模型元数据变化很慢，缓存久一点，重复打开详情不必再等网络
    return norm_model(request_json(f"/models/{model_id}", None, cfg, cache_ttl=3600))


def version(version_id: int, cfg: dict | None = None) -> dict:
    return norm_version(request_json(f"/model-versions/{version_id}", None, cfg))


def by_hash(sha256: str, cfg: dict | None = None) -> dict | None:
    try:
        v = request_json(f"/model-versions/by-hash/{sha256.upper()}", None, cfg, cache_ttl=86400)
        return norm_version(v) if v.get("id") else None
    except CivitaiError as e:
        if e.code == 404:
            return None
        raise


def images(cfg: dict | None = None, **kw) -> dict:
    params = {k: v for k, v in kw.items() if v not in (None, "", [])}
    params.setdefault("limit", 12)
    data = request_json("/images", params, cfg)
    return {"items": data.get("items") or [], "metadata": data.get("metadata") or {},
            "stale": bool(data.get("_stale"))}


def base_models(cfg: dict | None = None) -> list:
    """底模分类不硬编码：从真实返回里归纳（同时探测常见体系作参考）。"""
    seen = []
    probes = [("Krea 2", None), ("Illustrious", None), ("Pony", None), ("Flux.1 D", None),
              ("SDXL 1.0", None), ("SD 1.5", None)]
    for name, _ in probes:
        try:
            d = request_json("/models", {"limit": 1, "types": "LORA", "baseModels": name},
                             cfg, cache_ttl=3600)
            for m in (d.get("items") or []):
                for v in (m.get("modelVersions") or [])[:1]:
                    bm = v.get("baseModel")
                    if bm and bm not in seen:
                        seen.append(bm)
        except Exception:
            continue
    return seen


def test_key(cfg: dict | None = None) -> dict:
    """连接测试：返回代理、延迟、匿名/认证状态。"""
    t0 = time.time()
    out = {"proxy": resolve_proxy(cfg) or "(直连)", "key": key_state()}
    try:
        data = request_json("/models", {"limit": 1}, cfg, cache_ttl=0, retries=0)
        out.update({"ok": True, "ms": int((time.time() - t0) * 1000),
                    "sample": (data.get("items") or [{}])[0].get("name", "")})
    except CivitaiError as e:
        out.update({"ok": False, "kind": e.kind, "error": e.msg, "ms": int((time.time() - t0) * 1000)})
    return out
