# -*- coding: utf-8 -*-
"""模型资产库 + 持久化下载队列。

- 下载队列落 SQLite，重启可续；支持暂停/继续/取消/重试/断点续传
- 先写 .part → 校验大小/格式/SHA256 → 原子安装，ComfyUI 永远看不到半成品
- 安装后登记资产（Civitai modelId/versionId/hash/作者/触发词/样图），刷新模型列表
- 资产身份以文件哈希为准；用户手写备注优先级高于远程资料
"""
import hashlib
import html
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request

try:                       # requests 对代理/跨域重定向的 TLS 兼容性更好；缺失时退回 urllib
    import requests
except ImportError:        # pragma: no cover - 便携包可能不带 requests
    requests = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import civitai  # noqa: E402
import core      # noqa: E402

# 测试会 monkeypatch civitai.opener 注入假响应；此时必须走 urllib 分支，不能绕过桩
_ORIGINAL_OPENER = civitai.opener

ASSET_DIR = os.path.join(HERE, "data", "assets")
PART_SUFFIX = ".part"
CHUNK = 1024 * 1024


# ---------------------------------------------------------------- 表
def ensure_tables():
    with core.DB.lock, core.DB.conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS downloads(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          model_id INTEGER, version_id INTEGER, name TEXT, version_name TEXT,
          url TEXT, dest_dir TEXT, filename TEXT, size INTEGER DEFAULT 0,
          downloaded INTEGER DEFAULT 0, sha256 TEXT, status TEXT DEFAULT 'queued',
          error TEXT, speed REAL DEFAULT 0, created_at INTEGER, updated_at INTEGER,
          started_at INTEGER, finished_at INTEGER, note TEXT, base_model TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_dl_version ON downloads(version_id);
        CREATE TABLE IF NOT EXISTS assets(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          file TEXT UNIQUE, path TEXT, size INTEGER DEFAULT 0, sha256 TEXT, mtime REAL,
          model_id INTEGER, version_id INTEGER, name TEXT, zh TEXT, author TEXT,
          base_model TEXT, description TEXT, zh_desc TEXT, effect TEXT, trigger TEXT,
          weight REAL, clip_weight REAL, weight_min REAL, weight_max REAL,
          source_url TEXT, license TEXT, version_name TEXT, tags TEXT,
          cover TEXT, status TEXT, evidence TEXT, verified_at INTEGER, load_test TEXT,
          created_at INTEGER, updated_at INTEGER);
        CREATE TABLE IF NOT EXISTS asset_images(
          id INTEGER PRIMARY KEY AUTOINCREMENT, asset_id INTEGER, path TEXT,
          kind TEXT, is_cover INTEGER DEFAULT 0, sort INTEGER DEFAULT 0,
          source_url TEXT, note TEXT, created_at INTEGER);
        CREATE INDEX IF NOT EXISTS idx_assetimg ON asset_images(asset_id, sort);
        """)


# ---------------------------------------------------------------- 资产
def _row2dict(r):
    return dict(r) if r else None


def _ensure_col():
    try:
        core.DB.x("ALTER TABLE assets ADD COLUMN load_test TEXT")
    except Exception:
        pass
    # 样图来源追溯（RC1.6）：记录作品 id / 实际 LoRA 组合 / 提示词 / seed
    for sql in ("ALTER TABLE asset_images ADD COLUMN work_image_id INTEGER",
                "ALTER TABLE asset_images ADD COLUMN loras TEXT",
                "ALTER TABLE asset_images ADD COLUMN prompt TEXT",
                "ALTER TABLE asset_images ADD COLUMN seed INTEGER"):
        try:
            core.DB.x(sql)
        except Exception:
            pass


def asset_compat(name: str) -> dict | None:
    """资产级兼容结论：实测加载记录 > 键匹配率。"""
    _ensure_col()
    a = asset_by_file(name)
    if not a:
        return None
    try:
        lt = json.loads(a.get("load_test") or "{}")
    except Exception:
        lt = {}
    if lt:
        if lt.get("errors"):
            return {"name": name, "status": "incompatible",
                    "evidence": f"ComfyUI 报维度不匹配 {lt['errors']} 处（实测）",
                    "checked_at": lt.get("at"), "source": "loadtest"}
        if lt.get("not_loaded"):
            return {"name": name, "status": "partial",
                    "evidence": f"有 {lt['not_loaded']} 个权重键未加载（实测）",
                    "checked_at": lt.get("at"), "source": "loadtest"}
        if lt.get("diff_mean") is not None and lt.get("diff_mean") < 0.5:
            return {"name": name, "status": "incompatible",
                    "evidence": "实测挂载后出图无变化（LoRA 未生效）",
                    "checked_at": lt.get("at"), "source": "loadtest"}
        return {"name": name, "status": "verified",
                "evidence": "实测加载无未匹配键，且出图有变化",
                "checked_at": lt.get("at"), "source": "loadtest"}
    return None


def asset_set_loadtest(name: str, data: dict) -> None:
    _ensure_col()
    a = asset_by_file(name)
    if not a:
        return
    core.DB.x("UPDATE assets SET load_test=?, status=?, verified_at=? WHERE id=?",
              (json.dumps(data, ensure_ascii=False), data.get("status") or "",
               int(time.time()), a["id"]))


def asset_list(with_images: bool = True) -> list:
    ensure_tables()
    rows = core.DB.q("SELECT * FROM assets ORDER BY COALESCE(zh, name, file)")
    out = []
    for r in rows:
        d = dict(r)
        d["compat"] = core.lora_compat(d["file"]) if d.get("file") else {"status": "unverified"}
        if with_images:
            d["images"] = [dict(x) for x in core.DB.q(
                "SELECT * FROM asset_images WHERE asset_id=? ORDER BY is_cover DESC, sort, id", (r["id"],))]
        out.append(d)
    return out


def lora_cover_map() -> dict:
    """LoRA 文件名 → 可直接请求的样图路径（相对 data/assets）。

    只在用户没有固定样图时兜底：优先资产封面（用户指定或下载时的作者图），
    其次作者样图，最后任意一张可用样图；返回前确认文件仍存在。
    """
    ensure_tables()
    root = os.path.realpath(ASSET_DIR)
    rows = core.DB.q("SELECT id, file, cover FROM assets WHERE COALESCE(file,'')<>''")
    images = core.DB.q("SELECT asset_id, path, kind FROM asset_images "
                       "ORDER BY is_cover DESC, sort, id")
    grouped = {}
    for image in images:
        grouped.setdefault(image["asset_id"], []).append(image)
    out = {}
    for row in rows:
        candidates = ([row["cover"]] if row.get("cover") else [])
        candidates += [image["path"] for image in grouped.get(row["id"], [])]
        for candidate in candidates:
            if not candidate or not os.path.isfile(candidate):
                continue
            full = os.path.realpath(candidate)
            if not full.startswith(root + os.sep):
                continue
            out[row["file"]] = os.path.relpath(full, root).replace("\\", "/")
            break
    return out


_PROMO_LINE = re.compile(
    r"(ko-?fi|patreon|afdian|ifdian|爱发电|请我喝|喝一杯咖啡|打赏|referral code|优惠码|"
    r"affiliate|buzz for|关注我|点赞|收藏|转发|交流群|qq群|微信群|粉丝群|个人主页|"
    r"付费款|隐藏款|限定款|商业授权|接单|"
    r"fuel my passion|makes a difference|support me|buy me a coffee|donat|sponsor|subscribe|commission)", re.I)
_AUTHOR_BREAK = re.compile(r"</(?:p|div|li|h[1-6]|pre|blockquote|tr|ul|ol)\s*>|<br\s*/?>", re.I)


def author_note_text(raw: str, limit: int = 800) -> str:
    """把作者原始简介（HTML）转成卡片可读的纯文本，去掉推广与纯链接行。"""
    if not raw:
        return ""
    text = _AUTHOR_BREAK.sub("\n", str(raw))
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    kept = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line or set(line) <= set("-—_=.*· "):
            continue
        if re.match(r"^(?:https?://|www\.|☕)", line, re.I):
            continue
        if _PROMO_LINE.search(line):
            continue
        kept.append(line)
    if not kept:
        kept = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()
                if line and line.strip() and not re.match(r"^https?://", line.strip(), re.I)]
        kept = [line for line in kept if line][:2]
    joined = "\n".join(kept)
    return joined[:limit].rstrip() + ("…" if len(joined) > limit else "")


def lora_author_notes() -> dict:
    """LoRA 文件名 → 清洗后的作者原始说明；没有说明的 LoRA 不出现。"""
    ensure_tables()
    out = {}
    for row in core.DB.q("SELECT file, description FROM assets WHERE COALESCE(file,'')<>''"):
        text = author_note_text(row.get("description") or "")
        if text:
            out[row["file"]] = text
    return out


def lora_effect_map() -> dict:
    """资产里已写入的效果说明（用户在模型中心编辑的那份）。"""
    ensure_tables()
    out = {}
    for row in core.DB.q("SELECT file, effect FROM assets WHERE COALESCE(file,'')<>''"):
        text = str(row.get("effect") or "").strip()
        if text:
            out[row["file"]] = text
    return out


def asset_get(aid: int) -> dict | None:
    ensure_tables()
    r = core.DB.q("SELECT * FROM assets WHERE id=?", (aid,), one=True)
    if not r:
        return None
    d = dict(r)
    d["images"] = [dict(x) for x in core.DB.q(
        "SELECT * FROM asset_images WHERE asset_id=? ORDER BY is_cover DESC, sort, id", (aid,))]
    d["compat"] = core.lora_compat(d["file"]) if d.get("file") else {"status": "unverified"}
    return d


def asset_by_file(name: str) -> dict | None:
    ensure_tables()
    r = core.DB.q("SELECT * FROM assets WHERE file=?", (name,), one=True)
    return dict(r) if r else None


def asset_upsert_file(fname: str, path: str, sha256: str = "", size: int = 0,
                     mtime: float = 0, **fields) -> int:
    ensure_tables()
    cur = core.DB.q("SELECT * FROM assets WHERE file=?", (fname,), one=True)
    now = int(time.time())
    if cur:
        sets, args = [], []
        for k, v in fields.items():
            if v is not None:
                sets.append(f"{k}=?")
                args.append(v)
        if sha256:
            sets += ["sha256=?", "size=?", "mtime=?", "path=?"]
            args += [sha256, size or cur["size"], mtime or cur["mtime"], path]
        if sets:
            sets.append("updated_at=?")
            args += [now, cur["id"]]
            core.DB.x(f"UPDATE assets SET {','.join(sets)} WHERE id=?", tuple(args))
        return cur["id"]
    cols = {"file": fname, "path": path, "sha256": sha256, "size": size, "mtime": mtime,
            "created_at": now, "updated_at": now, "status": "unverified"}
    cols.update({k: v for k, v in fields.items() if v is not None})
    keys = ",".join(cols)
    marks = ",".join("?" * len(cols))
    return core.DB.x(f"INSERT INTO assets({keys}) VALUES({marks})", tuple(cols.values()))


def asset_update(aid: int, patch: dict) -> dict:
    allow = {"zh", "name", "effect", "zh_desc", "author", "description", "trigger",
             "weight", "clip_weight", "weight_min", "weight_max", "tags",
             "source_url", "version_name", "base_model", "license", "status"}
    sets, args = [], []
    for k, v in (patch or {}).items():
        if k in allow:
            sets.append(f"{k}=?")
            args.append(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
    if not sets:
        return asset_get(aid) or {}
    sets.append("updated_at=?")
    args += [int(time.time()), aid]
    core.DB.x(f"UPDATE assets SET {','.join(sets)} WHERE id=?", tuple(args))
    _sync_note(aid)
    return asset_get(aid) or {}


def _sync_note(aid: int):
    """把资产里的用户可编辑字段写回 lora_notes.json（保持既有格式）。"""
    a = asset_get(aid)
    if not a:
        return
    try:
        nt = core.notes() or {}
        n = dict(nt.get(a["file"]) or {})
        for src, dst in (("zh", "zh"), ("effect", "effect"), ("trigger", "trigger"),
                         ("weight", "weight"), ("base_model", "base"), ("tags", "tags")):
            if a.get(src) not in (None, "", []):
                n[dst] = a[src]
        if a.get("source_url"):
            n["src"] = a["source_url"]
        n["asset_id"] = aid
        if a.get("cover"):
            n["img"] = os.path.basename(a["cover"])
        nt[a["file"]] = n
        core.jdump(core.LORA_NOTES, nt)
    except Exception as e:
        print("[note-sync]", e, flush=True)


def _check_safetensors(path: str, size: int) -> None:
    """无官方 SHA256 时校验头部和连续的数据区，避免将错误页当模型安装。"""
    try:
        with open(path, "rb") as file:
            header_size = int.from_bytes(file.read(8), "little")
            if not 2 <= header_size <= min(size - 8, 100_000_000):
                raise ValueError
            header = json.loads(file.read(header_size))
        ranges = sorted(tuple(tensor["data_offsets"]) for name, tensor in header.items() if name != "__metadata__")
        end = 0
        for start, stop in ranges:
            if type(start) is not int or type(stop) is not int or start != end or stop < start:
                raise ValueError
            end = stop
        if not ranges or end != size - 8 - header_size:
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ValueError("safetensors 文件格式不完整或无效") from exc


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK * 4), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def migrate_notes() -> dict:
    """把 lora_notes.json 里用户手写的内容并入资产表（用户内容优先）。"""
    ensure_tables()
    nt = core.notes() or {}
    moved = 0
    for fname, note in nt.items():
        if not isinstance(note, dict):
            continue
        a = asset_by_file(fname)
        if not a:
            continue
        patch = {}
        for src, dst in (("zh", "zh"), ("effect", "effect"), ("trigger", "trigger"),
                         ("weight", "weight"), ("base", "base_model"), ("src", "source_url")):
            if note.get(src) not in (None, "", []):
                cur = a.get(dst)
                if cur in (None, "", []):
                    patch[dst] = note[src]
        if note.get("cat"):
            tags = []
            try:
                tags = json.loads(a.get("tags") or "[]")
            except Exception:
                tags = []
            if note["cat"] not in tags:
                tags.append(note["cat"])
                patch["tags"] = json.dumps(tags, ensure_ascii=False)
        if patch:
            asset_update(a["id"], patch)
            moved += 1
        # 自定义样图（lora_samples/xxx）也纳入样图库
        img = note.get("img")
        if img:
            for cand in (os.path.join(os.path.dirname(core.SAMPLES), "lora_samples", img),
                         os.path.join(core.SAMPLES, img) if core.SAMPLES else ""):
                if cand and os.path.isfile(cand):
                    a2 = asset_get(a["id"]) or {}
                    if not any(os.path.basename(x["path"]) == os.path.basename(cand)
                               for x in a2.get("images") or []):
                        add_sample(a["id"], cand, kind="user", note="迁移自 lora_samples",
                                   cover=not a2.get("cover"))
                    break
    return {"notes": len(nt), "migrated": moved}


def scan_local(deep: bool = True, lookup: bool = True) -> dict:
    """扫描本地 LoRA：算哈希 → 反查 Civitai → 合并资料（不覆盖用户手写内容）。"""
    ensure_tables()
    files = core.lora_lib(force=True)
    added = updated = hashed = matched = 0
    for name in files:
        p = os.path.join(core.LORA_DIR, name)
        if not os.path.isfile(p):
            continue
        st = os.stat(p)
        cur = asset_by_file(name)
        need_hash = deep and (not cur or cur.get("sha256") in (None, "")
                              or abs((cur.get("mtime") or 0) - st.st_mtime) > 1
                              or (cur.get("size") or 0) != st.st_size)
        digest = ""
        if need_hash:
            try:
                digest = sha256_file(p)
                hashed += 1
            except Exception as e:
                print("[hash]", name, e, flush=True)
        aid = asset_upsert_file(name, p, digest, st.st_size, st.st_mtime)
        digest = digest or (cur or {}).get("sha256") or ""
        if cur:
            updated += 1
        else:
            added += 1
        if lookup and digest:
            a = asset_get(aid)
            if a and a.get("model_id") and (not a.get("name") or a.get("name") == a.get("file")):
                info = _lookup(digest)
                if info:
                    _apply_remote(aid, info)
            if a and not a.get("model_id"):
                info = _lookup(digest)
                if info:
                    _apply_remote(aid, info)
                    matched += 1
    mig = migrate_notes()
    return {"files": len(files), "added": added, "updated": updated,
            "hashed": hashed, "matched": matched, "notes_migrated": mig["migrated"]}


def _lookup(sha: str) -> dict | None:
    try:
        v = civitai.by_hash(sha, core.DB.get_settings())
        if not v:
            return None
        m = civitai.model(int(v.get("modelId") or 0)) if v.get("modelId") else None
        return {"version": v, "model": m}
    except Exception as e:
        print("[lookup]", e, flush=True)
        return None


def _apply_remote(aid: int, info: dict):
    v = info.get("version") or {}
    m = info.get("model") or {}
    a = asset_get(aid) or {}
    fields = {
        "model_id": m.get("id") or (v.get("modelId") if v.get("modelId") else None),
        "version_id": v.get("id"),
        "version_name": v.get("name"),
        "base_model": v.get("baseModel"),
        "description": (m.get("description") or "")[:4000],
        "source_url": m.get("url") or (f"https://civitai.com/models/{m.get('id')}" if m.get("id") else None),
        "license": "；".join(m.get("license") or []) or None,
        "tags": json.dumps(m.get("tags") or [], ensure_ascii=False),
    }
    trig = v.get("trainedWords") or []
    if trig and not a.get("trigger"):
        fields["trigger"] = ", ".join(trig[:6])
    if (not a.get("name")) or a.get("name") == a.get("file"):
        if m.get("name"):
            fields["name"] = m["name"]
    if not a.get("author"):
        fields["author"] = m.get("creator")
    # 远程不覆盖用户手写的中文名/效果/权重
    asset_upsert_file(a["file"], a["path"], **fields)
    if core.DB.get_settings().get("autoPullSamples", True):
        try:
            _pull_samples(aid, v.get("id"), v.get("images") or [])
        except Exception as e:
            print("[samples]", e, flush=True)


def _pull_samples(aid: int, version_id: int, fallback: list, limit: int = 6):
    """下载作者样图作为初始样图库（已有的不重复）。"""
    a = asset_get(aid)
    if not a:
        return 0
    have = {x.get("source_url") for x in a.get("images") or []}
    urls = [i.get("url") for i in (fallback or []) if i.get("url")]
    if not urls and version_id:
        try:
            r = civitai.images(core.DB.get_settings(), modelVersionId=version_id, limit=limit, nsfw="None")
            urls = [i.get("url") for i in (r.get("items") or []) if i.get("url")]
        except Exception:
            urls = []
    n = 0
    for u in urls[:limit]:
        if u in have:
            continue
        p = _download_image(aid, u, len(have) + n, kind="author", source=u)
        if p:
            n += 1
            if not (asset_get(aid) or {}).get("cover"):
                core.DB.x("UPDATE asset_images SET is_cover=1 WHERE asset_id=? AND path=?", (aid, p))
                core.DB.x("UPDATE assets SET cover=? WHERE id=?", (p, aid))
    return n


def _download_image(aid: int, url: str, idx: int, kind: str = "author", source: str = "") -> str:
    if not civitai.url_allowed(url):
        return ""
    d = os.path.join(ASSET_DIR, str(aid))
    os.makedirs(d, exist_ok=True)
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1] or ".jpg"
    p = os.path.join(d, f"{kind}_{int(time.time()*1000)}_{idx}{ext}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": civitai.UA})
        cfg = core.DB.get_settings()
        op = civitai.opener(cfg) if civitai.opener is not _ORIGINAL_OPENER else civitai.download_opener(cfg)
        with op.open(req, timeout=30) as r, open(p, "wb") as f:
            shutil.copyfileobj(r, f)
        if os.path.getsize(p) < 512:
            os.remove(p)
            return ""
        core.DB.x("INSERT INTO asset_images(asset_id,path,kind,is_cover,sort,source_url,created_at)"
                  " VALUES(?,?,?,0,?,?,?)", (aid, p, kind, idx, source, int(time.time())))
        return p
    except Exception as e:
        print("[sample]", e, flush=True)
        try:
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass
        return ""


def add_sample(aid: int, src_path: str, kind: str = "user", note: str = "", cover: bool = False,
               work_image_id: int | None = None, loras: list | None = None,
               prompt: str = "", seed: int | None = None) -> dict:
    """把一张图片加入资产样图库（复制，不依赖原文件），并记录作品来源。"""
    _ensure_col()
    a = asset_get(aid)
    if not a:
        raise ValueError("资产不存在")
    if not os.path.isfile(src_path):
        raise ValueError("源文件不存在")
    d = os.path.join(ASSET_DIR, str(aid))
    os.makedirs(d, exist_ok=True)
    ext = os.path.splitext(src_path)[1].lower() or ".png"
    dst = os.path.join(d, f"{kind}_{int(time.time()*1000)}{ext}")
    shutil.copy2(src_path, dst)
    ix = core.DB.x("INSERT INTO asset_images(asset_id,path,kind,is_cover,sort,note,created_at,"
                   "work_image_id,loras,prompt,seed) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (aid, dst, kind, 1 if cover else 0, 999, note, int(time.time()),
                    work_image_id, json.dumps(loras or [], ensure_ascii=False), prompt or "", seed))
    if cover:
        core.DB.x("UPDATE asset_images SET is_cover=0 WHERE asset_id=? AND id<>?", (aid, ix))
        core.DB.x("UPDATE assets SET cover=? WHERE id=?", (dst, aid))
        _sync_note(aid)
    return {"id": ix, "path": dst}


def set_cover(aid: int, image_id: int) -> dict:
    im = core.DB.q("SELECT * FROM asset_images WHERE id=? AND asset_id=?", (image_id, aid), one=True)
    if not im:
        raise ValueError("样图不存在")
    core.DB.x("UPDATE asset_images SET is_cover=0 WHERE asset_id=?", (aid,))
    core.DB.x("UPDATE asset_images SET is_cover=1 WHERE id=?", (image_id,))
    core.DB.x("UPDATE assets SET cover=? WHERE id=?", (im["path"], aid))
    _sync_note(aid)
    return asset_get(aid) or {}


def delete_sample(aid: int, image_id: int) -> dict:
    im = core.DB.q("SELECT * FROM asset_images WHERE id=? AND asset_id=?", (image_id, aid), one=True)
    if not im:
        raise ValueError("样图不存在")
    core.DB.x("DELETE FROM asset_images WHERE id=?", (image_id,))
    try:
        if im["path"] and os.path.isfile(im["path"]) and ASSET_DIR in os.path.abspath(im["path"]):
            os.remove(im["path"])
    except Exception:
        pass
    left = core.DB.q("SELECT * FROM asset_images WHERE asset_id=? ORDER BY is_cover DESC, id",
                     (aid,), one=True)
    core.DB.x("UPDATE assets SET cover=? WHERE id=?", ((left or {}).get("path"), aid))
    _sync_note(aid)
    return asset_get(aid) or {}


def samples_from_work(image_id: int, asset_ids: list[int], cover: bool = True) -> dict:
    """把一张作品设为若干 LoRA 的样图。

    组合效应按「作品实际挂载的 LoRA 数」判断，而不是按选中了几个资产；
    同时把该作品的提示词、Seed、LoRA 与权重写进样图记录，便于以后复现。
    """
    _ensure_col()
    img = core.DB.q("SELECT * FROM images WHERE id=?", (image_id,), one=True)
    if not img or not img.get("path"):
        raise ValueError("作品不存在")
    snap = {}
    for src in (img.get("snapshot"), None):
        if not src:
            continue
        try:
            snap = json.loads(src)
            break
        except Exception:
            snap = {}
    loras = snap.get("loras") or []
    if not loras and img.get("loras"):
        try:
            loras = json.loads(img["loras"]) or []
        except Exception:
            loras = []
    clean = [{"name": l.get("name"), "weight": l.get("weight"),
              "clipWeight": l.get("clipWeight")} for l in loras if l.get("name")]
    multi = len(clean) > 1
    prompt = snap.get("finalPrompt") or img.get("prompt") or ""
    seed = img.get("seed")
    if multi:
        note = "组合效果：" + " + ".join(f"{l['name']}@{l['weight']}" for l in clean)
    elif clean:
        note = f"{clean[0]['name']}@{clean[0]['weight']}"
    else:
        note = "未挂载 LoRA"
    out = []
    for aid in asset_ids:
        r = add_sample(aid, img["path"], kind="combo" if multi else "user", note=note, cover=cover,
                       work_image_id=image_id, loras=clean, prompt=prompt, seed=seed)
        out.append(r)
    return {"added": len(out), "multi": multi, "loras": clean, "items": out}


# ---------------------------------------------------------------- 下载
class Downloads:
    def __init__(self):
        ensure_tables()
        self.lock = threading.Lock()
        self.threads = {}
        self.flag = {}
        self.gen = {}          # 每次 start 自增；旧线程发现代号变了就退出，避免重试被旧状态覆盖

    # ---- 查询
    def list(self) -> list:
        rows = core.DB.q("SELECT * FROM downloads ORDER BY id DESC LIMIT 200")
        return [dict(r) for r in rows]

    def get(self, did: int) -> dict | None:
        return _row2dict(core.DB.q("SELECT * FROM downloads WHERE id=?", (did,), one=True))

    def _patch(self, did: int, **kw):
        kw["updated_at"] = int(time.time())
        sets = ",".join(f"{k}=?" for k in kw)
        core.DB.x(f"UPDATE downloads SET {sets} WHERE id=?", tuple(list(kw.values()) + [did]))

    # ---- 入队
    def enqueue(self, version_id: int, cfg: dict | None = None, dest_dir: str = "") -> dict:
        cfg = cfg or core.DB.get_settings()
        v = civitai.version(int(version_id), cfg)
        if not v or not v.get("downloadUrl"):
            raise ValueError("该版本没有可下载文件（可能需要登录或为付费资源）")
        if (v.get("format") or "").lower() not in ("safetensor", "safetensors", ""):
            raise ValueError("只支持 safetensors（当前格式：%s）" % v.get("format"))
        cur = core.DB.q("SELECT * FROM downloads WHERE version_id=?", (v["id"],), one=True)
        if cur:
            if cur["status"] in ("queued", "downloading", "paused", "installing"):
                return {"ok": True, "id": cur["id"], "existing": True, "status": cur["status"]}
            if cur["status"] == "done":
                installed = os.path.join(cur["dest_dir"] or "", cur["filename"] or "")
                if os.path.isfile(installed):
                    return {"ok": True, "id": cur["id"], "existing": True, "status": "done"}
            # failed / cancelled / done 但文件缺失：复用同一条记录重试，不能再 INSERT（version_id 唯一）
            target = dest_dir or cur.get("dest_dir") or _pick_dir(cfg, cur.get("base_model"))
            core.DB.x(
                "UPDATE downloads SET url=?, dest_dir=?, filename=?, size=?, sha256=?, status='queued',"
                " error=NULL, downloaded=0, speed=0, updated_at=?, started_at=NULL, finished_at=NULL"
                " WHERE id=?",
                (v["downloadUrl"], target, v.get("filename") or cur.get("filename") or f"{v['id']}.safetensors",
                 int(v.get("sizeKB") or 0) * 1024, v.get("sha256") or "", int(time.time()), cur["id"]))
            self.start(cur["id"])
            return {"ok": True, "id": cur["id"], "existing": True, "status": "queued", "retried": True, "dest": target}
        target = dest_dir or _pick_dir(cfg, v.get("baseModel"))
        size = int(v.get("sizeKB") or 0) * 1024
        free = shutil.disk_usage(target).free if os.path.isdir(target) else 0
        if size and free and free < size + 200 * 1024 * 1024:
            raise ValueError(f"磁盘空间不足：需要 {size/1024/1024:.0f} MB，剩余 {free/1024/1024:.0f} MB")
        mid = int(v.get("modelId") or 0)
        m = civitai.model(mid, cfg) if mid else None
        did = core.DB.x(
            "INSERT INTO downloads(model_id,version_id,name,version_name,url,dest_dir,filename,size,"
            "sha256,status,created_at,updated_at,base_model,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ((m or {}).get("id") or mid or None, v["id"], (m or {}).get("name") or "", v.get("name") or "",
             v["downloadUrl"], target, v.get("filename") or f"{v['id']}.safetensors", size,
             v.get("sha256") or "", "queued", int(time.time()), int(time.time()),
             v.get("baseModel") or "", ""))
        self.start(did)
        return {"ok": True, "id": did, "dest": target}

    # ---- 控制
    def start(self, did: int):
        with self.lock:
            self.gen[did] = self.gen.get(did, 0) + 1
            g = self.gen[did]
            self.flag[did] = {"pause": False, "cancel": False}
            t = threading.Thread(target=self._run, args=(did, g), daemon=True)
            self.threads[did] = t
            t.start()

    def pause(self, did: int):
        self.flag.setdefault(did, {})["pause"] = True
        self._patch(did, status="paused")
        return self.get(did)

    def _stop_thread(self, did: int, wait: float = 2.0):
        """让旧线程立刻退场，避免它把新状态覆盖回 paused/cancelled。"""
        self.flag.setdefault(did, {})["stop"] = True
        t = self.threads.get(did)
        if t and t.is_alive():
            t.join(timeout=wait)
            if t.is_alive():
                raise ValueError("仍在关闭上次下载，请稍后重试")
        self.gen[did] = self.gen.get(did, 0) + 1

    def resume(self, did: int):
        d = self.get(did)
        if not d:
            raise ValueError("记录不存在")
        self._stop_thread(did)
        self._patch(did, status="queued", error=None)
        self.start(did)
        return self.get(did)

    def cancel(self, did: int):
        with self.lock:
            d = self.get(did)
            if not d or d["status"] in ("done", "installing"):
                return d
            self.flag.setdefault(did, {})["cancel"] = True
            if d["status"] != "downloading":
                _rm_part(d)
                self._patch(did, status="cancelled", downloaded=0, speed=0)
        return self.get(did)

    def retry(self, did: int):
        d = self.get(did)
        if not d:
            raise ValueError("记录不存在")
        self._stop_thread(did)
        self._patch(did, status="queued", error=None, downloaded=0, speed=0)
        _rm_part(d)
        self.start(did)
        return self.get(did)

    # ---- 主流程
    def _run(self, did: int, gen: int = 0):
        def stale() -> bool:
            return self.gen.get(did, 0) != gen
        with self.lock:
            d = self.get(did)
            if not d or d["status"] in ("done", "cancelled") or stale():
                return
            self._patch(did, status="downloading", started_at=d.get("started_at") or int(time.time()))
        part = os.path.join(d["dest_dir"], "." + d["filename"] + PART_SUFFIX)
        try:
            os.makedirs(d["dest_dir"], exist_ok=True)
            have = os.path.getsize(part) if os.path.isfile(part) else 0
            if d["size"] and have > d["size"]:
                os.remove(part)
                have = 0
            headers = {"User-Agent": civitai.UA}
            key = civitai.load_key()
            if key:
                headers["Authorization"] = "Bearer " + key
            if have:
                headers["Range"] = f"bytes={have}-"
            cfg = core.DB.get_settings()
            t0 = time.time()
            session = None
            if requests is not None and civitai.opener is _ORIGINAL_OPENER:
                # requests 会在跨域重定向时自动去掉 Authorization，且代理 TLS 兼容性更好
                proxy = civitai.resolve_proxy(cfg)
                proxies = {"http": proxy, "https": proxy} if proxy else {}
                session = requests.Session()
                session.trust_env = False
                try:
                    resp = session.get(d["url"], headers=headers, stream=True, timeout=(20, 60),
                                       proxies=proxies, allow_redirects=True)
                    resp.raise_for_status()
                except Exception:
                    session.close()
                    raise
                stream = resp.raw
                status = resp.status_code
                resp_headers = resp.headers
                close_stream = lambda: (resp.close(), session.close())
            else:
                req = urllib.request.Request(d["url"], headers=headers)
                op = civitai.opener(cfg) if civitai.opener is not _ORIGINAL_OPENER else civitai.download_opener(cfg)
                r = op.open(req, timeout=60)
                stream = r
                status = r.status
                resp_headers = r.headers
                close_stream = getattr(r, "close", None) or (lambda: r.__exit__(None, None, None))
            try:
                ranged = status == 206
                length = int(resp_headers.get("Content-Length") or 0)
                exact_size = length + (have if ranged else 0) if length else 0
                if ranged and resp_headers.get("Content-Range"):
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp_headers["Content-Range"])
                    if not match or int(match[1]) != have or int(match[2]) + 1 != int(match[3]):
                        raise ValueError("下载返回了错误的续传区间")
                    exact_size = int(match[3])
                total = exact_size or d["size"]
                if have and not ranged:
                    have = 0       # 服务端不支持 Range → 从头下载，并提示
                    self._patch(did, note="服务器不支持断点续传，已从头下载")
                mode = "ab" if (have and ranged) else "wb"
                got = have
                limit = float(cfg.get("downloadSpeedLimit") or 0)
                win_start, win_bytes = time.time(), 0
                with open(part, mode) as f:
                    while True:
                        cur = self.flag.get(did, {})
                        if stale() or cur.get("stop"):
                            return
                        if cur.get("cancel") or cur.get("pause"):
                            break
                        chunk = stream.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        win_bytes += len(chunk)
                        el = time.time() - win_start
                        if el >= 1:
                            sp = win_bytes / el
                            self._patch(did, downloaded=got, size=total or d["size"], speed=round(sp, 1))
                            win_start, win_bytes = time.time(), 0
                        if limit:                       # 简单限速
                            target_t = got / (limit * 1024 * 1024)
                            sleep = target_t - (time.time() - t0)
                            if sleep > 0:
                                time.sleep(min(sleep, 0.5))
            finally:
                try:
                    close_stream()
                except Exception:
                    pass
            if stale() or self.flag.get(did, {}).get("stop"):
                return
            if self._finish_control(did, d, got):
                return
            size = os.path.getsize(part)
            if (exact_size and size != exact_size) or (d["size"] and size < d["size"] * 0.98):
                raise ValueError(f"文件不完整：{size} / {exact_size or d['size']}")
            want = (d.get("sha256") or "").upper()
            if not want:
                try:
                    _check_safetensors(part, size)
                except ValueError:
                    _rm_part(d)
                    raise
            sha = sha256_file(part)
            if want and sha != want:
                _rm_part(d)
                raise ValueError("SHA256 校验失败（文件损坏或被替换），已删除临时文件")
            with self.lock:
                if stale() or self.flag.get(did, {}).get("stop") or self._finish_control(did, d, size):
                    return
                dst = self._install(part, {**d, "sha256": sha})
                self._patch(did, status="installing", downloaded=size, size=size,
                            sha256=sha, filename=os.path.basename(dst), speed=0)
            self._register(d, dst, sha)
            core.lora_lib(force=True)
            self._patch(did, status="done", finished_at=int(time.time()))
        except Exception as e:
            with self.lock:
                cur = self.flag.get(did, {})
                if stale() or cur.get("stop"):
                    return
                if cur.get("cancel") and self._finish_control(did, d, 0):
                    return
                msg = f"{type(e).__name__}: {e}"[:300]
                self._patch(did, status="failed", error=msg, speed=0)
            print("[download]", did, msg, flush=True)

    def _finish_control(self, did: int, record: dict, downloaded: int) -> bool:
        flags = self.flag.get(did, {})
        if flags.get("cancel"):
            _rm_part(record)
            self._patch(did, status="cancelled", downloaded=0, speed=0)
        elif flags.get("pause"):
            self._patch(did, status="paused", downloaded=downloaded, speed=0)
        else:
            return False
        return True

    def _install(self, part: str, d: dict) -> str:
        name = os.path.basename(d["filename"])
        stem, ext = os.path.splitext(name)
        digest = (d.get("sha256") or sha256_file(part)).upper()
        size = os.path.getsize(part)
        for i in range(1000):
            suffix = "" if not i else f"_v{d['version_id']}" + (f"_{i}" if i > 1 else "")
            dst = os.path.join(d["dest_dir"], stem + suffix + ext)
            try:
                # 同目录无覆盖发布：Windows rename / POSIX link 都会拒绝已存在的目标。
                if os.name == "nt":
                    os.rename(part, dst)
                    return dst
                os.link(part, dst)
            except FileExistsError:
                if not os.path.isfile(dst) or os.path.getsize(dst) != size or sha256_file(dst) != digest:
                    continue
            os.remove(part)
            return dst
        raise ValueError("同名模型过多，请选择其他安装目录")

    def _register(self, d: dict, dst: str, sha: str):
        st = os.stat(dst)
        aid = asset_upsert_file(os.path.basename(dst), dst, sha, st.st_size, st.st_mtime,
                                model_id=d.get("model_id"), version_id=d.get("version_id"),
                                name=d.get("name"), version_name=d.get("version_name"),
                                base_model=d.get("base_model"))
        info = None
        try:
            v = civitai.version(int(d["version_id"]), core.DB.get_settings())
            mid = int(d.get("model_id") or v.get("modelId") or 0)
            m = civitai.model(mid, core.DB.get_settings()) if mid else None
            info = {"version": v, "model": m}
        except Exception:
            pass
        if info:
            _apply_remote(aid, info)


def _rm_part(d: dict):
    try:
        p = os.path.join(d["dest_dir"], "." + d["filename"] + PART_SUFFIX)
        if os.path.isfile(p):
            os.remove(p)
    except Exception:
        pass


def _pick_dir(cfg: dict, base_model: str | None) -> str:
    """安装目录：设置里的显式目录 > ComfyUI loras 目录（可含子目录）。"""
    explicit = (cfg.get("loraInstallDir") or "").strip()
    if explicit and os.path.isdir(explicit):
        return explicit
    root = core.LORA_DIR
    sub = {"Krea 2": "", "Illustrious": "", "Pony": "", "Flux.1 D": "flux",
           "SDXL 1.0": "sdxl", "SD 1.5": "sd15"}.get(base_model or "", "")
    p = os.path.join(root, sub) if sub else root
    os.makedirs(p, exist_ok=True)
    return p


DL = Downloads()


# 注册：让核心的兼容性判定优先使用「实测加载记录」
core.set_compat_resolver(asset_compat)


def bulk_author_cover(asset_ids: list[int], cover: bool = True) -> dict:
    """批量「使用作者样图」：没有作者样图的先拉取，再把第一张作者图设为封面。

    逐条处理，单条失败不影响其余；返回每条的真实结果，便于前端如实提示。
    """
    _ensure_col()
    out = []
    for aid in [int(x) for x in (asset_ids or [])][:200]:
        rec = {"id": aid, "ok": False, "added": 0, "cover": None, "reason": ""}
        try:
            a = asset_get(aid)
            if not a:
                rec["reason"] = "资产不存在"
                out.append(rec)
                continue
            author = [im for im in (a.get("images") or []) if (im.get("kind") or "") == "author"]
            if not author:
                if not a.get("version_id"):
                    rec["reason"] = "没有关联 Civitai 版本，无法拉取作者样图"
                    out.append(rec)
                    continue
                rec["added"] = _pull_samples(aid, int(a["version_id"]), [])
                a = asset_get(aid) or a
                author = [im for im in (a.get("images") or []) if (im.get("kind") or "") == "author"]
            if not author:
                rec["reason"] = "作者没有提供可用样图"
                out.append(rec)
                continue
            pick = author[0]
            if cover:
                set_cover(aid, pick["id"])
            rec.update({"ok": True, "cover": pick.get("path"),
                        "reason": "" if rec["added"] else "使用已有作者样图"})
        except Exception as e:
            rec["reason"] = str(e)[:120]
        out.append(rec)
    return {"items": out, "updated": sum(1 for x in out if x["ok"])}
