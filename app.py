"""
Krea Studio 2.1 — FastAPI 应用层。

职责：HTTP 路由 / 参数校验 / SSE；业务逻辑全部在 core.py（DB、解析、工作流、调度器）。
启动：uvicorn app:app --host 127.0.0.1 --port 8788
"""
from __future__ import annotations

import asyncio
import hashlib
import shutil
import json
import os
import re
import queue
import time
from typing import Any, Optional

from fastapi import (FastAPI, File, HTTPException, Query, Request, UploadFile,
                     WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import core
import meta_reader
from core import DB, SCH, notes, lora_lib, parse_prompts, now, jload, LORA_NOTES, SAMPLES

app = FastAPI(title="Krea Studio", version="2.1.0")

# RC1.6 创作链路（标签 / AI / 抽卡入队）。模块缺失时服务仍可启动，
# 保证 ComfyUI 生图主链路不被新功能拖垮。
for _mod in ("creative_queue", "inspiration", "creative_ai"):
    try:
        _m = __import__(_mod)
        app.include_router(_m.router)
    except Exception as _e:                  # pragma: no cover - 缺模块时的降级
        print(f"[router] {_mod} 未挂载：{_e}", flush=True)

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
OUT_ROOT = core.OUT_ROOT


# ------------------------------------------------------------------ 模型
class SettingsPatch(BaseModel):
    model_config = {"extra": "allow"}


class ImportReq(BaseModel):
    batch: int
    text: str
    prefix: str = ""
    suffix: str = ""
    replaceFrom: str = ""
    replaceTo: str = ""
    multiplicity: int = Field(1, ge=1, le=8)
    dryRun: bool = False
    confirmMismatch: bool = False
    onDuplicate: str = "skip"          # skip | keep


class IdReq(BaseModel):
    id: int
    batch: Optional[int] = None


class IdsReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    batch: Optional[int] = None


class RateReq(BaseModel):
    id: int
    rating: Optional[int] = Field(None, ge=0, le=5)
    fav: Optional[bool] = None


class RegenReq(BaseModel):
    id: int
    seedMode: str = "same"           # same | new
    batch: Optional[int] = None
    loras: Optional[list[dict]] = None
    seed: Optional[int] = None


class BatchRegenReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    batch: int
    variants: int = Field(2, ge=1, le=8)      # 每张图生成几个变体
    seedMode: str = "new"                     # same | new
    loraJitter: bool = False                  # 变体间是否扰动 LoRA 权重


class ExportReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    dest: str = ""


class PresetReq(BaseModel):
    name: str


class ComboReq(BaseModel):
    name: str
    loras: list[dict[str, Any]] = Field(default_factory=list)
    note: str = ""
    params: dict[str, Any] = Field(default_factory=dict)   # 完整生成配置（可选）
    kind: str = "lora"                                      # lora | full


def ok(**kw):
    return {"ok": True, **kw}


# ------------------------------------------------------------------ 基础
@app.get("/api/bootstrap")
def bootstrap():
    projs = DB.q("SELECT * FROM projects ORDER BY id")
    bats = DB.q("SELECT b.*, (SELECT COUNT(*) FROM tasks t WHERE t.batch_id=b.id) n_tasks,"
                " (SELECT COUNT(*) FROM tasks t WHERE t.batch_id=b.id AND status='completed') n_done"
                " FROM batches b ORDER BY b.id DESC")
    unets = core.comfy_models("unet", "unet_name", "UNETLoader")
    try:
        unets = sorted(set(unets + core.comfy_models("unet", "unet_name", "UnetLoaderGGUF")))
    except Exception:
        pass
    return {"projects": projs, "batches": bats, "settings": DB.get_settings(),
            "notes": notes(), "lib": lora_lib(), "state": SCH.stats(),
            "models": {"unet": unets,
                       "clip": core.comfy_models("clip", "clip_name", "CLIPLoader"),
                       "vae": core.comfy_models("vae", "vae_name", "VAELoader")},
            "combos": DB.get_settings().get("loraCombos", []),
            "comfy": core.comfy_alive()}


@app.get("/api/tasks")
def tasks(batch: int = 0, offset: int = 0, limit: int = 0):
    total = DB.q("SELECT COUNT(*) n FROM tasks WHERE batch_id=?", (batch,), one=True)["n"]
    sql = ("SELECT id,idx,name,prompt,neg,ratio,seed,status,attempts,error,prompt_id,w,h,out_path,"
           "overrides,locked,snapshot,save_error FROM tasks WHERE batch_id=? ORDER BY idx")
    rows = DB.q(sql + (" LIMIT ? OFFSET ?" if limit else ""), (batch, limit, offset) if limit else (batch,))
    return {"items": rows, "total": total}


@app.get("/api/gallery/facets")
def gallery_facets(batch: int = 0, scope: str = "batch"):
    """画廊筛选可选项：只列出库里真实出现过的模型/来源/比例/标签，避免选了永远 0 条。"""
    where, args = [], []
    if scope == "batch" and batch:
        where.append("i.batch_id=?")
        args.append(batch)
    base = (" WHERE " + " AND ".join(where)) if where else ""

    def facet(expr: str, table: str = "images i", join: str = "", extra: str = ""):
        sql = ("SELECT " + expr + " AS v FROM " + table + join + base +
               (" AND " if base else " WHERE ") + "1=1" + extra)
        rows = DB.q("SELECT v, COUNT(*) n FROM (" + sql + ") GROUP BY v ORDER BY n DESC LIMIT 60", tuple(args))
        return [{"v": r["v"], "n": r["n"]} for r in rows if r["v"] not in (None, "")]

    models = facet("json_extract(i.snapshot,'$.unet')", extra=" AND json_valid(i.snapshot)")
    sources = facet("json_extract(t.creation_source,'$.origin')", table="tasks t JOIN images i ON i.task_id=t.id",
                    extra=" AND json_valid(t.creation_source)")
    ratios = facet("i.ratio")
    # 标签：把创作来源里的 JSON 数组展开（json_each），统计真实出现次数
    tags = []
    try:
        sql = ("SELECT j.value AS v FROM images i JOIN tasks t ON t.id=i.task_id, json_each("
               "CASE WHEN json_valid(t.creation_source) THEN json_extract(t.creation_source,'$.tags') ELSE '[]' END) j" +
               base + " GROUP BY v ORDER BY COUNT(*) DESC LIMIT 40")
        tags = [{"v": r["v"], "n": r["n"]} for r in DB.q(
            "SELECT v, COUNT(*) n FROM (" + sql + ") GROUP BY v ORDER BY n DESC", tuple(args)) if r["v"]]
        tags = sorted(tags, key=lambda x: -x["n"])[:40]
    except Exception:
        tags = []
    return ok(models=models, sources=sources, ratios=ratios, tags=tags)


@app.get("/api/images")
def images(batch: int = 0, rating: int = -1, fav: int = -1, lora: str = "", ratio: str = "", q: str = "",
           scope: str = "batch", sort: str = "", limit: int = 200, offset: int = 0,
           unrated: int = 0, has_more: int = 0, name: str = "", unet: str = "",
           source: str = "", tag: str = "", date_from: int = 0, date_to: int = 0):
    """作品查询：筛选/搜索/排序全部在数据库完成，支持分页与按需加载（不再有隐藏数量上限）。"""
    where, args = [], []
    if scope == "all":
        pass
    elif scope == "fav":
        where.append("COALESCE(i.fav,0)=1")
    else:
        where.append("i.batch_id=?")
        args.append(batch)
    if rating > 0:
        where.append("COALESCE(i.rating,0) >= ?")
        args.append(rating)
    if unrated == 1:
        where.append("COALESCE(i.rating,0) = 0")
    if fav == 1:
        where.append("COALESCE(i.fav,0) = 1")
    if lora:
        where.append("LOWER(i.loras) LIKE ?")
        args.append("%" + lora.lower() + "%")
    # 模型：按作品快照里真实使用的 UNET 精确匹配（不是当前工作台配置）
    if unet:
        where.append("(json_valid(i.snapshot) AND json_extract(i.snapshot,'$.unet') = ?)")
        args.append(unet)
    # 生成来源：manual / tags / ai ...
    if source:
        where.append("(json_valid(t.creation_source) AND json_extract(t.creation_source,'$.origin') = ?)")
        args.append(source)
    # 标签：创作来源里记录的标签名（数组文本包含即可）
    if tag:
        where.append("(json_valid(t.creation_source) AND LOWER(COALESCE(json_extract("
                     "t.creation_source,'$.tags'),'')) LIKE ?)")
        args.append("%" + tag.strip().lower() + "%")
    if date_from:
        where.append("i.created_at >= ?")
        args.append(int(date_from))
    if date_to:
        where.append("i.created_at <= ?")
        args.append(int(date_to))
    if name:
        where.append("LOWER(COALESCE(t.name,'')) LIKE ?")
        args.append("%" + name.strip().lower() + "%")
    if ratio:
        try:
            a, b = [float(x) for x in str(ratio).split(":")[:2]]
        except Exception:
            a = b = 0
        if a > 0 and b > 0:
            # 设定比例精确匹配；实际画幅按 4% 容差匹配（832x1216 这类整数尺寸也能落到 2:3）
            where.append("(i.ratio = ? OR (i.aspect IS NOT NULL AND i.aspect > 0 AND "
                         "ABS(i.aspect - ?) <= ?))")
            args.extend([str(ratio), round(a / b, 5), round(a / b * 0.04 + 0.0001, 5)])
    if q:
        ql = "%" + q.strip().lower() + "%"
        where.append("(LOWER(COALESCE(i.prompt,'')) LIKE ? OR LOWER(COALESCE(t.name,'')) LIKE ?)")
        args.extend([ql, ql])
    w = (" WHERE " + " AND ".join(where)) if where else ""
    order = {
        "rating": "COALESCE(i.rating,0) DESC, i.id DESC",
        "fav": "COALESCE(i.fav,0) DESC, COALESCE(i.rating,0) DESC, i.id DESC",
        "old": "i.id ASC",
    }.get(sort, "i.id DESC")
    lim = max(1, min(int(limit or 200), 1000))
    off = max(0, int(offset or 0))
    total = DB.q(f"SELECT COUNT(*) n FROM images i LEFT JOIN tasks t ON t.id=i.task_id{w}",
                 tuple(args), one=True)["n"]
    rows = DB.q(f"SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id{w}"
                f" ORDER BY {order} LIMIT ? OFFSET ?", tuple(args) + (lim, off))
    more = 1 if (off + len(rows)) < total else 0
    if has_more:
        more = 1 if more else 0
    return {"items": rows, "total": total, "limit": lim, "offset": off, "has_more": more}



# ================================================================== Civitai 模型中心
import civitai as civ          # noqa: E402
import library as lib          # noqa: E402


def _civ_err(e):
    kind = getattr(e, "kind", "network")
    msg = getattr(e, "msg", str(e))
    tip = {
        "auth": "API Key 无效或未配置（在 设置 → Civitai 里填写，或匿名浏览公开资源）",
        "forbidden": "该资源需要更高权限（可能为 Early Access / 付费资源）",
        "paywall": "该资源为付费内容，本工具不会自动消耗余额",
        "rate": "请求过于频繁（已触发平台限流），请稍后重试",
        "timeout": "连接超时，可在设置里调整超时/代理",
        "network": "网络不可达，请检查代理设置",
    }.get(kind, "")
    detail = f"{tip}｜{msg}" if tip else msg
    code = 401 if kind == "auth" else 403 if kind in ("forbidden", "paywall") else 429 if kind == "rate" else 502
    return HTTPException(code, detail)


@app.get("/api/civitai/search")
def civitai_search(query: str = "", tag: str = "", username: str = "", types: str = "LORA",
                   sort: str = "Most Downloaded", period: str = "", baseModels: str = "",
                   nsfw: str = "", cursor: str = "", limit: int = 24):
    cfg = DB.get_settings()
    try:
        r = civ.search_models(cfg, query=query, tag=tag, username=username, types=types,
                              sort=sort, period=period, baseModels=baseModels,
                              nsfw=nsfw or cfg.get("civitaiNsfw") or "", cursor=cursor,
                              limit=max(1, min(int(limit or 24), 48)))
    except Exception as e:
        raise _civ_err(e)
    # 标出本地安装状态
    installed = {}
    try:
        for a in lib.asset_list(with_images=False):
            if a.get("version_id"):
                installed[int(a["version_id"])] = a
    except Exception:
        pass
    for it in r["items"]:
        loc = None
        for v in it["versions"]:
            if int(v["id"]) in installed:
                loc = {"version_id": v["id"], "file": installed[int(v["id"])]["file"]}
                break
        it["local"] = loc
        it["installed"] = bool(loc)
    return ok(**r)


@app.get("/api/civitai/model/{model_id}")
def civitai_model(model_id: int):
    try:
        return ok(model=civ.model(model_id, DB.get_settings()))
    except Exception as e:
        raise _civ_err(e)


@app.get("/api/civitai/version/{version_id}")
def civitai_version(version_id: int):
    try:
        return ok(version=civ.version(version_id, DB.get_settings()))
    except Exception as e:
        raise _civ_err(e)


@app.get("/api/civitai/img")
def civitai_img(u: str, w: int = 512):
    """封面/样图代理：后端取图 + 落盘缓存 + 缩略（浏览器无需能直连 Civitai）。"""
    url = (u or "").strip()
    if not civ.url_allowed(url):
        raise HTTPException(403, "只允许 Civitai 官方图片域名")
    import hashlib as _h
    import urllib.request as _rq
    cache = os.path.join(civ.CACHE_DIR, "img")
    os.makedirs(cache, exist_ok=True)
    key = _h.sha1((url + "|" + str(w)).encode()).hexdigest()
    ext = ".jpg"
    fp = os.path.join(cache, key + ext)
    if not os.path.isfile(fp):
        try:
            req = _rq.Request(url, headers={"User-Agent": civ.UA})
            with civ.opener(DB.get_settings()).open(req, timeout=30) as r:
                data = r.read()
            tmp = fp + ".part"
            with open(tmp, "wb") as f:
                f.write(data)
            try:
                from PIL import Image as _I
                with _I.open(tmp) as im:
                    im = im.convert("RGB")
                    if max(im.size) > int(w or 512) * 2:
                        im.thumbnail((int(w or 512) * 2, int(w or 512) * 2))
                    im.save(fp, quality=86)
                os.remove(tmp)
            except Exception:
                os.replace(tmp, os.path.join(cache, key + ".bin"))
                fp = os.path.join(cache, key + ".bin")
        except Exception as e:
            raise HTTPException(502, f"取图失败：{e}")
    return FileResponse(fp)


@app.get("/api/civitai/images")
def civitai_images(modelVersionId: int = 0, modelId: int = 0, limit: int = 12, nsfw: str = ""):
    cfg = DB.get_settings()
    kw = {"limit": max(1, min(int(limit or 12), 24)), "nsfw": nsfw or cfg.get("civitaiNsfw") or ""}
    if modelVersionId:
        kw["modelVersionId"] = modelVersionId
    if modelId:
        kw["modelId"] = modelId
    try:
        return ok(**civ.images(cfg, **kw))
    except Exception as e:
        raise _civ_err(e)


@app.get("/api/civitai/base-models")
def civitai_base_models():
    r = civ.base_models(DB.get_settings())
    return ok(items=r, discovered=bool(r))


@app.get("/api/civitai/settings")
def civitai_settings_get():
    st = DB.get_settings()
    return ok(key=civ.key_state(), proxyMode=st.get("civitaiProxyMode"),
              proxy=st.get("civitaiProxy"), timeout=st.get("civitaiTimeout"),
              effectiveProxy=civ.resolve_proxy(st), nsfw=st.get("civitaiNsfw"),
              concurrency=st.get("downloadConcurrency"), speedLimit=st.get("downloadSpeedLimit"),
              installDir=st.get("loraInstallDir") or core.LORA_DIR)


@app.post("/api/civitai/settings")
def civitai_settings_set(p: dict):
    if "apiKey" in p:
        civ.save_key(str(p.get("apiKey") or ""))
    patch = {}
    for k in ("civitaiProxyMode", "civitaiProxy", "civitaiTimeout", "downloadConcurrency",
              "downloadSpeedLimit", "loraInstallDir", "civitaiNsfw"):
        if k in p:
            patch[k] = p[k]
    if patch:
        DB.set_settings(patch)
    return ok(key=civ.key_state(), effectiveProxy=civ.resolve_proxy(DB.get_settings()))


@app.post("/api/civitai/test")
def civitai_test(p: dict | None = None):
    return ok(**civ.test_key(DB.get_settings()))


# ================================================================== 下载队列
@app.get("/api/downloads")
def downloads_list():
    return ok(items=lib.DL.list())


@app.post("/api/downloads")
def downloads_add(p: dict):
    vid = int(p.get("versionId") or 0)
    if not vid:
        raise HTTPException(400, "缺少 versionId")
    try:
        return ok(**lib.DL.enqueue(vid, DB.get_settings(), (p.get("destDir") or "").strip()))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise _civ_err(e)


@app.post("/api/downloads/{did}/{action}")
def downloads_action(did: int, action: str):
    try:
        if action == "pause":
            return ok(item=lib.DL.pause(did))
        if action == "resume":
            return ok(item=lib.DL.resume(did))
        if action == "cancel":
            return ok(item=lib.DL.cancel(did))
        if action == "retry":
            return ok(item=lib.DL.retry(did))
    except ValueError as e:
        raise HTTPException(404, str(e))
    raise HTTPException(400, "未知操作")


@app.get("/api/downloads/{did}")
def downloads_get(did: int):
    d = lib.DL.get(did)
    if not d:
        raise HTTPException(404, "记录不存在")
    return ok(item=d)


# ================================================================== 本地资产
@app.get("/api/assets")
def assets_list():
    return ok(items=lib.asset_list())


@app.post("/api/assets/scan")
def assets_scan(p: dict | None = None):
    p = p or {}
    return ok(**lib.scan_local(deep=bool(p.get("deep", True)), lookup=bool(p.get("lookup", True))))


@app.get("/api/assets/{aid}")
def assets_get(aid: int):
    a = lib.asset_get(aid)
    if not a:
        raise HTTPException(404, "资产不存在")
    return ok(asset=a)


@app.post("/api/assets/{aid}")
def assets_update(aid: int, p: dict):
    if not lib.asset_get(aid):
        raise HTTPException(404, "资产不存在")
    return ok(asset=lib.asset_update(aid, p))


@app.post("/api/assets/{aid}/link")
def assets_link(aid: int, p: dict):
    """手动关联 Civitai 模型/版本（自动查不到时的兜底）。"""
    a = lib.asset_get(aid)
    if not a:
        raise HTTPException(404, "资产不存在")
    mid = int(p.get("modelId") or 0)
    vid = int(p.get("versionId") or 0)
    try:
        if vid:
            v = civ.version(vid, DB.get_settings())
            m = civ.model(int(v.get("modelId") or mid), DB.get_settings()) if (v.get("modelId") or mid) else None
            lib._apply_remote(aid, {"version": v, "model": m})
        elif mid:
            m = civ.model(mid, DB.get_settings())
            v = (m.get("versions") or [None])[0]
            lib._apply_remote(aid, {"version": v or {}, "model": m})
    except Exception as e:
        raise _civ_err(e)
    return ok(asset=lib.asset_get(aid))


@app.post("/api/upload/sample")
async def upload_sample(file: UploadFile = File(...)):
    """上传本地样图（仅图片，落到 data/uploads，供资产库引用）。"""
    import uuid
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise HTTPException(400, "只支持 png/jpg/webp")
    d = os.path.join(HERE, "data", "uploads")
    os.makedirs(d, exist_ok=True)
    p2 = os.path.join(d, uuid.uuid4().hex + ext)
    with open(p2, "wb") as f:
        shutil.copyfileobj(file.file, f)
    if os.path.getsize(p2) > 40 * 1024 * 1024:
        os.remove(p2)
        raise HTTPException(400, "图片过大（>40MB）")
    return ok(path=p2, name=os.path.basename(p2))


@app.get("/api/asset/image")
def asset_image(path: str):
    """样图读取（仅允许 data/assets 下的文件）。"""
    root = os.path.realpath(lib.ASSET_DIR)
    p = os.path.realpath(path or "")
    if not p.startswith(root) or not os.path.isfile(p):
        raise HTTPException(403, "不允许访问该路径")
    return FileResponse(p)


@app.post("/api/assets/{aid}/images")
def asset_add_image(aid: int, p: dict):
    """加入样图：来自作品（imageId）或本地文件（path）。"""
    if not lib.asset_get(aid):
        raise HTTPException(404, "资产不存在")
    cover = bool(p.get("cover"))
    try:
        if p.get("imageId"):
            r = lib.samples_from_work(int(p["imageId"]), [aid], cover=cover)
            return ok(**r)
        src = (p.get("path") or "").strip()
        if not src:
            raise HTTPException(400, "缺少图片来源")
        if not os.path.isfile(src):
            raise HTTPException(404, "源文件不存在")
        return ok(item=lib.add_sample(aid, src, p.get("kind") or "user",
                                      p.get("note") or "", cover))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/assets/{aid}/cover")
def asset_set_cover(aid: int, p: dict):
    try:
        return ok(asset=lib.set_cover(aid, int(p.get("imageId") or 0)))
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/api/assets/{aid}/images/delete")
def asset_del_image(aid: int, p: dict):
    try:
        return ok(asset=lib.delete_sample(aid, int(p.get("imageId") or 0)))
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/api/assets/bulk/author_cover")
def assets_bulk_author_cover(p: dict):
    """批量使用作者样图：先补齐作者样图，再设为封面（逐条返回真实结果）。"""
    ids = [int(x) for x in (p.get("ids") or [])][:200]
    if not ids:
        raise HTTPException(400, "没有选中资产")
    try:
        r = lib.bulk_author_cover(ids, cover=bool(p.get("cover", True)))
    except Exception as e:
        raise HTTPException(400, f"批量处理失败：{e}")
    return ok(**r)


@app.post("/api/assets/{aid}/samples/pull")
def asset_pull_samples(aid: int):
    a = lib.asset_get(aid)
    if not a or not a.get("version_id"):
        raise HTTPException(400, "该资产没有关联 Civitai 版本")
    try:
        n = lib._pull_samples(aid, int(a["version_id"]), [])
    except Exception as e:
        raise _civ_err(e)
    return ok(added=n, asset=lib.asset_get(aid))


@app.post("/api/work/{image_id}/samples")
def work_as_samples(image_id: int, p: dict):
    """作品详情/右键：设为 LoRA 样图（多 LoRA 自动标记组合效果）。"""
    ids = [int(x) for x in (p.get("assetIds") or [])]
    if not ids:
        raise HTTPException(400, "未选择目标 LoRA")
    try:
        return ok(**lib.samples_from_work(image_id, ids, bool(p.get("cover", True))))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/assets/{aid}/delete")
def asset_delete(aid: int, p: dict):
    """移除资产：keep_file=True 仅删记录；否则校验是否被任务引用后删文件。"""
    a = lib.asset_get(aid)
    if not a:
        raise HTTPException(404, "资产不存在")
    keep = bool(p.get("keepFile", True))
    if not keep:
        name = a["file"]
        used = DB.q("SELECT COUNT(*) n FROM tasks WHERE status IN "
                    "('submitting','submitted','running','saving') AND COALESCE(snapshot,'') LIKE ?",
                    ("%" + name + "%",), one=True)["n"]
        if used:
            raise HTTPException(409, f"有 {used} 个任务正在使用该模型，先取消后再删除")
        try:
            if a.get("path") and os.path.isfile(a["path"]):
                os.remove(a["path"])
        except Exception as e:
            raise HTTPException(500, f"删除文件失败：{e}")
    DB.x("DELETE FROM asset_images WHERE asset_id=?", (aid,))
    DB.x("DELETE FROM assets WHERE id=?", (aid,))
    core.lora_lib(force=True)
    return ok(deleted=aid, file_kept=keep)


@app.get("/api/skip-existing")
def skip_existing():
    """断点续跑开关状态。"""
    st = DB.get_settings()
    return ok(enabled=bool(st.get("skipExisting", True)),
              outdir=st.get("outDir") or os.path.join(core.OUT_ROOT, "studio"))


@app.post("/api/outputs/list")
def list_out(p: dict):
    """输出目录里已存在的成图（断点续跑：跳过目录里已出过的图）。"""
    outdir = (p.get("outdir") or "").strip()
    if not outdir:
        outdir = DB.get_settings().get("outDir") or os.path.join(core.OUT_ROOT, "studio")
    files = sorted(core.existing_outputs(outdir))
    return ok(files=files, outdir=outdir, count=len(files))


@app.get("/api/log")
def gen_log(limit: int = 200):
    """生成日志（对应旧版页面内 log 区）：读取输出目录下的 _studio_log.jsonl。"""
    outdir = DB.get_settings().get("outDir") or os.path.join(core.OUT_ROOT, "studio")
    path = os.path.join(outdir, "_studio_log.jsonl")
    lines = []
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f.readlines()[-int(limit or 200):]:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    lines.append(json.loads(ln))
                except Exception:
                    lines.append({"raw": ln})
    except Exception:
        lines = []
    return ok(items=lines, path=path)


@app.get("/api/stats/summary")
def stats_summary(batch: int = 0):
    """任务中心用：按状态计数 + 最近失败原因列表。"""
    rows = DB.q("SELECT status, COUNT(*) n FROM tasks WHERE batch_id=? GROUP BY status", (batch,))
    counts = {r["status"]: r["n"] for r in rows}
    bad = DB.q("SELECT id, name, status, error, save_error FROM tasks WHERE batch_id=? AND status IN "
               "('failed','interrupted','save_failed','recovery_required') ORDER BY id DESC LIMIT 50", (batch,))
    return {"counts": counts, "total": sum(counts.values()), "issues": bad}


class MatrixAxis(BaseModel):
    key: str
    values: list[Any] = Field(default_factory=list)
    lora: Optional[str] = None


class MatrixReq(BaseModel):
    batch: int
    promptId: Optional[int] = None
    prompt: Optional[str] = None
    neg: str = ""
    ratio: str = "2:3"
    axisX: MatrixAxis
    axisY: MatrixAxis
    seed: Optional[int] = None


AXIS_KEYS = {"cfg", "steps", "upDen", "seed", "ratio", "sampler", "loraWeight"}


def _apply_lora_weight(loras: list[dict], name: str, weight: float) -> list[dict]:
    """在完整组合上改单个 LoRA 的权重，保留顺序、其它 LoRA 与 CLIP 权重。"""
    out, hit = [], False
    for l in loras:
        if l.get("name") == name:
            out.append({**l, "weight": float(weight)})
            hit = True
        else:
            out.append(dict(l))
    if not hit:
        out.append({"name": name, "weight": float(weight), "clipWeight": 0})
    return out


AXIS_NUM = {"cfg", "upDen", "pxScale", "steps", "upSteps", "seed"}


@app.post("/api/matrix/run")
def matrix_run(r: MatrixReq):
    """X/Y 矩阵：冻结全部非实验变量，只让两个轴变化（LoRA 轴做局部权重修改）。"""
    if r.axisX.key not in AXIS_KEYS or r.axisY.key not in AXIS_KEYS:
        raise HTTPException(400, "轴变量不在支持范围")
    if not r.axisX.values or not r.axisY.values:
        raise HTTPException(400, "X/Y 至少各给一个值")
    if r.axisX.key == r.axisY.key:
        # 允许两个 LoRA 权重轴（不同 LoRA），其余变量不允许重复
        if r.axisX.key == "loraWeight" and (r.axisX.lora or "") != (r.axisY.lora or ""):
            pass
        elif r.axisX.key == "loraWeight":
            raise HTTPException(400, "两个 LoRA 轴必须指定不同 LoRA")
        else:
            raise HTTPException(400, "X/Y 不能是同一变量")
    for ax, nm in ((r.axisX, "X"), (r.axisY, "Y")):
        if ax.key == "loraWeight" and not ax.lora:
            raise HTTPException(400, f"{nm} 轴为 LoRA 权重时必须指定 LoRA")
        if ax.key in ("cfg", "upDen", "pxScale", "steps", "upSteps", "seed"):
            try:
                [float(v) for v in ax.values]
            except Exception:
                raise HTTPException(400, f"{nm} 轴取值必须是数字")
    if len(r.axisX.values) * len(r.axisY.values) > 64:
        raise HTTPException(400, "矩阵超过 64 格，请减少取值")

    src = DB.q("SELECT * FROM tasks WHERE id=?", (r.promptId,), one=True) if r.promptId else None
    prompt = (src["prompt"] if src else r.prompt) or ""
    neg = (src["neg"] if src else r.neg) or ""
    ratio = (src["ratio"] if src else r.ratio) or "2:3"
    if not prompt.strip():
        raise HTTPException(400, "缺少基础提示词")

    base = core.effective_settings(r.batch, src)
    base_seed = int(r.seed or (src["seed"] if src and src.get("seed") else 0) or
                    (int(time.time() * 1000) % 2_000_000_000))
    lib = lora_lib()
    nt = notes()
    base_loras = core.resolve_loras(base, base_seed, int((src or {}).get("idx") or 0), lib, nt)

    seed_axis = None
    if r.axisX.key == "seed":
        seed_axis = r.axisX.values
    elif r.axisY.key == "seed":
        seed_axis = r.axisY.values

    idx0 = (DB.q("SELECT COALESCE(MAX(idx),-1) m FROM tasks WHERE batch_id=?", (r.batch,), one=True)["m"] or -1) + 1
    cells, rows_to_insert = [], []
    n = 0
    for yi, vy in enumerate(r.axisY.values):
        for xi, vx in enumerate(r.axisX.values):
            eff = dict(base)
            loras = [dict(l) for l in base_loras]
            seed = base_seed
            for ax, v in ((r.axisX, vx), (r.axisY, vy)):
                k = ax.key
                if k == "loraWeight":
                    loras = _apply_lora_weight(loras, ax.lora or "", float(v))
                elif k == "ratio":
                    ratio = str(v)
                elif k == "seed":
                    seed = int(float(v))
                elif k in ("steps", "upSteps"):
                    eff[k] = int(float(v))
                elif k in ("cfg", "upDen", "pxScale"):
                    eff[k] = float(v)
                elif k in ("sampler", "scheduler"):
                    eff[k] = str(v)
            eff["loraMode"] = "fixed"
            eff["loraFixed"] = loras
            eff["seed"] = seed
            eff["ratio"] = ratio
            bw, bh = core.ratio_size(ratio, float(eff.get("pxScale") or 1))
            fw, fh = core.final_size(bw, bh, float(eff.get("up") or 1), int(eff.get("upMax") or 2816))
            pos = ", ".join([x for x in [eff.get("pre"), prompt, eff.get("post")] if x])
            negf = neg or core.DEFAULT_NEG
            snap = dict(eff)
            snap.update({"loras": loras, "seed": seed, "bw": bw, "bh": bh, "fw": fw, "fh": fh,
                         "ratio": ratio, "rawPrompt": prompt, "finalPrompt": pos, "negative": negf,
                         "frozen_at": core.now(), "snapshot_version": 2, "matrix": True})
            wf = core.build_workflow(snap, pos, negf, seed, bw, bh, fw, fh, loras,
                                     f"studio/MX_{core.safe_name(str(vx))}_{core.safe_name(str(vy))}")
            snap["workflow"] = wf
            name = f"MX_{r.axisX.key}{_vtag(vx)}_x_{r.axisY.key}{_vtag(vy)}"[:60]
            rows_to_insert.append((r.batch, idx0 + n, name, prompt, negf, ratio, seed, "pending",
                                   json.dumps(snap, ensure_ascii=False),
                                   core.sha(json.dumps([pos, negf, seed, bw, bh, fw, fh, loras], sort_keys=True)),
                                   core.now()))
            cells.append({"x": xi, "y": yi, "vx": vx, "vy": vy, "idx": idx0 + n})
            n += 1

    # 事务：所有单元格 + 矩阵记录一起写，失败则整体回滚
    try:
        with DB.lock, DB.conn() as c:
            ids = []
            for row in rows_to_insert:
                cur = c.execute(
                    "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,snapshot,cfg_hash,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)", row)
                ids.append(cur.lastrowid)
            for cell, tid in zip(cells, ids):
                cell["task"] = tid
            c.execute("INSERT INTO matrices(batch_id,axis_x,axis_y,cells,created_at) VALUES(?,?,?,?,?)",
                      (r.batch, json.dumps(r.axisX.model_dump(), ensure_ascii=False),
                       json.dumps(r.axisY.model_dump(), ensure_ascii=False),
                       json.dumps(cells, ensure_ascii=False), core.now()))
            c.execute("UPDATE batches SET updated_at=? WHERE id=?", (core.now(), r.batch))
    except Exception as e:
        raise HTTPException(500, f"矩阵创建失败，已回滚：{e}")

    return ok(cells=cells, cols=len(r.axisX.values), rows=len(r.axisY.values), count=n,
              seed=base_seed, baseLoras=base_loras)


@app.get("/api/matrix/latest")
def matrix_latest(batch: int = 0):
    row = DB.q("SELECT * FROM matrices WHERE batch_id=? ORDER BY id DESC LIMIT 1", (batch,), one=True)
    if not row:
        return {"items": None}
    return {"items": {"axisX": json.loads(row["axis_x"]), "axisY": json.loads(row["axis_y"]),
                      "cells": json.loads(row["cells"]), "created_at": row["created_at"]}}


def _vtag(v: Any) -> str:
    """轴取值的文件名安全标签（与路径校验的 _safe 区分）。"""
    t = re.sub(r"[^0-9A-Za-z._-]+", "", str(v))
    return t[:12] or "v"


# ------------------------------------------------------------------ LoRA 按底模整理
_ORGANIZE_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "lora_organize.json")


def _safetensors_meta(path: str) -> dict:
    """读 safetensors 头部 JSON 的 __metadata__（只读前几 MB，失败返回空）。"""
    import struct
    try:
        with open(path, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            if n <= 0 or n > 50_000_000:
                return {}
            return (json.loads(f.read(n).decode("utf-8", "replace")) or {}).get("__metadata__") or {}
    except Exception:
        return {}


_BASE_WORDS = (("krea2", ("krea",)), ("flux", ("flux",)), ("qwen", ("qwen",)),
               ("sd15", ("sd15", "sd_v1", "_v1-5", "v1.5")), ("sdxl", ("sdxl", "xl_", "_xl")),
               ("pony", ("pony",)), ("illustrious", ("illustrious", "noob")))


def _base_of(name: str, meta: dict) -> str:
    """推断底模：文件名里的显式模型名优先，其次看 safetensors 元数据。"""
    low_name = name.lower()
    for tag, words in _BASE_WORDS:
        if any(w in low_name for w in words):
            return tag
    raw = ""
    for k in ("ss_base_model_version", "base_model", "ss_sd_model_name",
              "modelspec.architecture", "ss_network_module"):
        v = meta.get(k)
        if isinstance(v, str) and v.strip():
            raw = v.strip()
            break
    low = raw.lower()
    for tag, words in _BASE_WORDS:
        if any(w in low for w in words):
            return tag
    return "unknown"


@app.get("/api/lora/organize")
def assets_organize_preview():
    """预览：按底模把 loras 根目录下的模型分进子目录（不改文件）。"""
    root = core.LORA_DIR
    if not os.path.isdir(root):
        raise HTTPException(404, "找不到 LoRA 目录")
    groups: dict[str, list[str]] = {}
    for f in sorted(os.listdir(root)):
        p = os.path.join(root, f)
        if not os.path.isfile(p) or not f.lower().endswith((".safetensors", ".pt", ".ckpt")):
            continue
        tag = _base_of(f, _safetensors_meta(p) if f.lower().endswith(".safetensors") else {})
        groups.setdefault(tag, []).append(f)
    moves = [{"from": f, "to": os.path.join(tag, f), "base": tag}
             for tag, files in groups.items() if tag != "unknown" for f in files]
    return ok(root=root, groups={k: len(v) for k, v in groups.items()}, moves=moves,
              unknown=groups.get("unknown", []))


@app.post("/api/lora/organize/apply")
def assets_organize_apply(p: dict | None = None):
    """执行整理：移动到 <LORA_DIR>/<底模>/ 下；写撤销日志。运行中拒绝。"""
    if SCH.mode not in ("idle",):
        raise HTTPException(409, "正在生成，等队列空闲后再整理（避免移动正在加载的文件）")
    prev = assets_organize_preview()
    moves = prev.get("moves") or []
    if not moves:
        return ok(moved=0, skipped=0, note="没有可整理的文件")
    root = core.LORA_DIR
    done, skip = [], []
    for m in moves:
        src = os.path.join(root, m["from"])
        dst = os.path.join(root, m["to"])
        if not os.path.isfile(src) or os.path.exists(dst):
            skip.append(m["to"])
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.replace(src, dst)
            done.append({"from": m["from"], "to": m["to"]})
        except Exception:
            skip.append(m["to"])
    if done:
        log = {"at": now(), "root": root, "moves": done}
        history = []
        try:
            with open(_ORGANIZE_LOG, encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = []
        history.append(log)
        with open(_ORGANIZE_LOG, "w", encoding="utf-8") as f:
            json.dump(history[-20:], f, ensure_ascii=False, indent=1)
        core.lora_lib(force=True)
    return ok(moved=len(done), skipped=len(skip), skipped_list=skip[:20])


@app.post("/api/lora/organize/undo")
def assets_organize_undo(p: dict | None = None):
    """撤销最近一次整理：把文件移回根目录。"""
    if SCH.mode not in ("idle",):
        raise HTTPException(409, "正在生成，等队列空闲后再撤销")
    try:
        with open(_ORGANIZE_LOG, encoding="utf-8") as f:
            history = json.load(f)
    except Exception:
        raise HTTPException(404, "没有整理记录")
    if not history:
        raise HTTPException(404, "没有整理记录")
    log = history.pop()
    root = log.get("root") or core.LORA_DIR
    back, fail = [], []
    for m in reversed(log.get("moves") or []):
        src = os.path.join(root, m["to"])
        dst = os.path.join(root, m["from"])
        if not os.path.isfile(src) or os.path.exists(dst):
            fail.append(m["from"])
            continue
        try:
            os.replace(src, dst)
            back.append(m["from"])
        except Exception:
            fail.append(m["from"])
    # 清空留下的空目录
    for d in {os.path.dirname(os.path.join(root, m["to"])) for m in log.get("moves") or []}:
        try:
            if os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
        except Exception:
            pass
    with open(_ORGANIZE_LOG, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=1)
    if back:
        core.lora_lib(force=True)
    return ok(restored=len(back), failed=len(fail))


@app.post("/api/png/apply")
def png_apply(p: dict):
    """浏览器已解析出元数据时，直接校验并应用（拖入 PNG 用）。"""
    meta = p.get("meta") or {}
    if not isinstance(meta, dict) or not meta:
        raise HTTPException(400, "缺少元数据")
    warn = []
    try:
        unets = core.comfy_models("unet", "unet_name", "UNETLoader")
        if meta.get("unet") and meta["unet"] not in unets:
            warn.append(f"缺少 UNet：{meta['unet']}")
        lib = lora_lib()
        for l in (meta.get("loras") or []):
            if l.get("name") and l["name"] not in lib:
                warn.append(f"缺少 LoRA：{l['name']}")
    except Exception:
        pass
    keys = ["unet", "clip", "vae", "steps", "cfg", "sampler", "scheduler", "up", "upSteps", "upDen", "pxScale"]
    patch = {k: meta[k] for k in keys if k in meta}
    if meta.get("loras"):
        patch["loraMode"] = "fixed"
        patch["loraFixed"] = meta["loras"]
    if p.get("apply") and not warn:
        bid = int(p.get("batch") or 0)
        if p.get("scope") == "global":
            DB.set_settings(patch)
        elif bid:
            cur = DB.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
            data = json.loads(cur["overrides"]) if cur and cur.get("overrides") else {}
            data.update(patch)
            DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
                 (json.dumps(data, ensure_ascii=False), now(), bid))
    return {"ok": True, "patch": patch, "warn": warn, "applied": bool(p.get("apply") and not warn)}


@app.post("/api/meta/from-file")
async def meta_from_file(file: UploadFile = File(...), apply: int = 0, batch: int = 0, scope: str = "batch"):
    """上传一张 PNG，解析 studio / A1111 / ComfyUI / NovelAI 元数据并给出可应用参数。"""
    import tempfile
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空文件")
    up = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "uploads")
    os.makedirs(up, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(file.filename or "")[1] or ".png", dir=up)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        fm = meta_reader.read_png_meta(tmp)
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass

    src = fm.get("source") or "unknown"
    if src == "unknown":
        raise HTTPException(400, "这张图没有可识别的生成参数（支持 studio / A1111 / ComfyUI / NovelAI）")

    warn: list[str] = []
    patch: dict = {}
    unets = core.comfy_models("unet", "unet_name", "UNETLoader")
    lib = core.lora_lib()

    model = (fm.get("model") or "").strip()
    if model:
        base = os.path.basename(model.replace("\\", "/"))
        hit = next((u for u in unets if base and (base.lower() in u.lower() or u.lower() in base.lower())), "")
        if hit:
            patch["unet"] = hit
        else:
            warn.append(f"缺少 UNet：{base}")
    for k in ("steps", "cfg", "sampler", "scheduler", "seed"):
        v = fm.get(k)
        if v not in (None, "", 0):
            patch[k] = v
    loras = []
    for name, w in (fm.get("loras") or []):
        base = os.path.basename(str(name).replace("\\", "/"))
        hit = next((x for x in lib if base.lower() in x.lower() or x.lower() in base.lower()), "")
        if hit:
            loras.append({"name": hit, "weight": round(float(w), 3), "clipWeight": 0})
        else:
            warn.append(f"缺少 LoRA：{base}")
    if loras:
        patch["loraMode"] = "fixed"
        patch["loraFixed"] = loras

    applied = False
    if apply and not warn and patch:
        bid = int(batch or 0)
        if scope == "global":
            DB.set_settings(patch)
            applied = True
        elif bid:
            cur = DB.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
            data = json.loads(cur["overrides"]) if cur and cur.get("overrides") else {}
            data.update(patch)
            DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
                 (json.dumps(data, ensure_ascii=False), now(), bid))
            applied = True

    return ok(source=src, patch=patch, warn=warn, applied=applied,
              prompt=fm.get("prompt") or "", negative=fm.get("negative") or "",
              size=[fm.get("width"), fm.get("height")], seed=fm.get("seed"))


@app.post("/api/png/import")
def png_import(p: dict):
    """拖入历史 PNG：读 iTXt 元数据 → 校验 → 返回可直接应用的参数（不自动覆盖）。"""
    path = (p.get("path") or "").strip()
    scope = p.get("scope") or "batch"
    apply_now = bool(p.get("apply"))
    if not path or not os.path.isfile(path):
        raise HTTPException(404, "文件不存在")
    if not path.lower().endswith(".png"):
        raise HTTPException(400, "只支持 PNG")
    from PIL import Image
    try:
        im = Image.open(path)
        txt = getattr(im, "text", {}) or {}
    except Exception as e:
        raise HTTPException(400, f"无法读取：{e}")
    raw = txt.get("krea_studio")
    if not raw:
        raise HTTPException(400, "该 PNG 没有 krea_studio 元数据（不是本工作台生成，或版本过旧）")
    try:
        meta = json.loads(raw).get("krea_studio", {})
    except Exception:
        raise HTTPException(400, "元数据解析失败")
    warn = []
    if meta.get("unet") and meta["unet"] not in core.comfy_models("unet", "unet_name", "UNETLoader"):
        warn.append(f"缺少 UNet：{meta['unet']}")
    for l in (meta.get("loras") or []):
        if l.get("name") and l["name"] not in lora_lib():
            warn.append(f"缺少 LoRA：{l['name']}")
    keys = ["unet", "clip", "vae", "steps", "cfg", "sampler", "scheduler", "up", "upSteps", "upDen", "pxScale"]
    patch = {k: meta[k] for k in keys if k in meta}
    if meta.get("loras"):
        patch["loraMode"] = "fixed"
        patch["loraFixed"] = meta["loras"]
    if apply_now and not warn:
        if scope == "global":
            DB.set_settings(patch)
        else:
            cur = DB.q("SELECT overrides FROM batches WHERE id=?", (int(p.get("batch") or 0),), one=True)
            data = json.loads(cur["overrides"]) if cur and cur.get("overrides") else {}
            data.update(patch)
            DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
                 (json.dumps(data, ensure_ascii=False), now(), int(p.get("batch") or 0)))
    return {"ok": True, "meta": meta, "patch": patch, "warn": warn, "applied": bool(apply_now and not warn)}


TRASH_DIR = os.path.join(core.OUT_ROOT, "_trash")


def _refcount(path: str, exclude_id: int = 0) -> int:
    if not path:
        return 0
    return DB.q("SELECT COUNT(*) n FROM images WHERE (path=? OR thumb=?) AND id<>?",
                (path, path, exclude_id), one=True)["n"]


@app.post("/api/image/delete")
def image_delete(p: dict):
    """mode=trash（默认，可恢复）/ record（只删记录，保留文件）/ purge（永久删除）。

    保存中的作品拒绝删除；多记录共用同一文件时不会误删。
    """
    ids = [int(x) for x in (p.get("ids") or [])]
    mode = p.get("mode") or "trash"
    if not ids:
        raise HTTPException(400, "未选择作品")
    qs = ",".join("?" * len(ids))
    rows = DB.q(f"SELECT i.*, t.status AS tstatus FROM images i LEFT JOIN tasks t ON t.id=i.task_id "
                f"WHERE i.id IN ({qs})", tuple(ids))
    saving = [r["id"] for r in rows if r.get("tstatus") == "saving"]
    if saving:
        raise HTTPException(409, f"有 {len(saving)} 张作品正在保存，暂不能删除")
    failed, trashed, purged = [], 0, 0
    batch = int(p.get("batch") or 0)
    for r in rows:
        img_cols = {c["name"] for c in DB.q("PRAGMA table_info(images)")}
        payload = json.dumps({k: r.get(k) for k in r.keys() if k in img_cols},
                             ensure_ascii=False, default=str)
        if mode == "trash":
            os.makedirs(TRASH_DIR, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            move = {}
            for key in ("path", "thumb"):
                src = r.get(key)
                if src and os.path.isfile(src) and _refcount(src, r["id"]) == 0:
                    try:
                        fp = _safe(src)
                        dst = os.path.join(TRASH_DIR, f"{stamp}_{r['id']}_{os.path.basename(fp)}")
                        shutil.move(fp, dst)
                        move[key] = dst
                    except Exception as e:
                        failed.append({"id": r["id"], "file": src, "error": str(e)})
            DB.x("INSERT INTO image_trash(image_id,payload,orig_path,trash_path,deleted_at) VALUES(?,?,?,?,?)",
                 (r["id"], payload, r.get("path"), json.dumps(move, ensure_ascii=False), now()))
            trashed += 1
        elif mode == "purge":
            for key in ("path", "thumb"):
                src = r.get(key)
                if src and os.path.isfile(src) and _refcount(src, r["id"]) == 0:
                    try:
                        os.remove(_safe(src))
                    except Exception as e:
                        failed.append({"id": r["id"], "file": src, "error": str(e)})
            purged += 1
        DB.x("DELETE FROM images WHERE id=?", (r["id"],))
    if batch:
        DB.x("UPDATE batches SET updated_at=? WHERE id=?", (now(), batch))
    return ok(deleted=len(rows), trashed=trashed, purged=purged, failed=failed)


@app.get("/api/trash")
def trash_list():
    rows = DB.q("SELECT id, image_id, orig_path, trash_path, deleted_at FROM image_trash ORDER BY id DESC LIMIT 200")
    return {"items": rows}


@app.post("/api/image/restore")
def image_restore(p: dict):
    """从回收站恢复：文件移回原位并重建作品记录（星级/收藏/快照随 payload）。"""
    tids = [int(x) for x in (p.get("ids") or [])]
    if not tids:
        raise HTTPException(400, "未选择回收站条目")
    done, failed = 0, []
    for tid in tids:
        row = DB.q("SELECT * FROM image_trash WHERE id=?", (tid,), one=True)
        if not row:
            continue
        payload = json.loads(row["payload"] or "{}")
        move = json.loads(row["trash_path"] or "{}")
        for key, dst in move.items():
            try:
                if dst and os.path.isfile(dst) and payload.get(key):
                    os.makedirs(os.path.dirname(payload[key]), exist_ok=True)
                    shutil.move(dst, payload[key])
            except Exception as e:
                failed.append({"trash": tid, "error": str(e)})
        cols = [k for k in payload.keys()]
        qs = ",".join("?" * len(cols))
        DB.x(f"INSERT OR REPLACE INTO images({','.join(cols)}) VALUES({qs})", tuple(payload[c] for c in cols))
        DB.x("DELETE FROM image_trash WHERE id=?", (tid,))
        done += 1
    return ok(restored=done, failed=failed)


@app.get("/api/image/detail")
def image_detail(id: int):
    """单张作品的可追溯详情：任务原始提示词 + 冻结快照 + 实际工作流 + 作品记录。"""
    im = DB.q("SELECT i.*, t.name AS task_name, t.prompt AS task_prompt, t.neg AS task_neg,"
              " t.snapshot AS task_snapshot, t.attempt_id, t.idx AS task_idx, t.batch_id AS tb,"
              " t.creation_source AS task_source"
              " FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (id,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    snap, snap_src = {}, "none"
    for key, label in (("snapshot", "image"), ("task_snapshot", "task")):
        try:
            if im.get(key):
                snap = json.loads(im[key]); snap_src = label; break
        except Exception:
            continue
    # 元数据（以 PNG 内为准，缺失则回落到快照）
    file_meta = {}
    try:
        from PIL import Image as _I
        with _I.open(im["path"]) as p0:
            raw = (getattr(p0, "text", {}) or {}).get("krea_studio")
            if raw:
                file_meta = json.loads(raw).get("krea_studio", {})
    except Exception as e:
        file_meta = {"_read_error": str(e)}

    # 提示词一律以作品自身快照/PNG 元数据为准；任务表字段可被编辑，只能作为最后兜底
    raw_prompt = (snap.get("rawPrompt") or file_meta.get("raw_prompt")
                  or im.get("task_prompt") or "")
    final_prompt = snap.get("finalPrompt") or file_meta.get("final_prompt") or ""
    prefix = snap.get("prefix") if snap.get("prefix") is not None else (snap.get("pre") or "")
    suffix = snap.get("suffix") if snap.get("suffix") is not None else (snap.get("post") or "")
    injected = snap.get("injectedTriggers") or []
    trigger_added = ""
    if raw_prompt and final_prompt and final_prompt != raw_prompt:
        # 仅用于展示：final 去掉前后缀后与 raw 的差集就是注入的触发词
        core_part = final_prompt
        if prefix and core_part.startswith(prefix):
            core_part = core_part[len(prefix):].lstrip(", ")
        if suffix and core_part.endswith(suffix):
            core_part = core_part[: -len(suffix)].rstrip(", ")
        if core_part != raw_prompt and core_part.endswith(raw_prompt):
            trigger_added = core_part[: -len(raw_prompt)].strip(", ")

    # 创作来源（RC1.6）：AI 抽卡 / 标签 / 手写；老作品没有该字段时明确返回 none
    created_from = {"origin": "manual"}
    try:
        if im.get("task_source"):
            created_from = json.loads(im["task_source"])
    except Exception:
        created_from = {"origin": "unknown", "raw_error": True}
    # 外部工具来源（A1111 / ComfyUI / NovelAI）：只读解析，用于展示与缺模型提示
    _fm = None
    try:
        if im.get("path") and os.path.isfile(im["path"]):
            fm = meta_reader.read_png_meta(im["path"])
            if fm.get("source") in ("a1111", "comfyui", "novelai"):
                unets = core.comfy_models("unet", "unet_name", "UNETLoader")
                fm["missing"] = meta_reader.missing_models(fm, unets, core.lora_lib())
                _fm = {
                    "source": fm["source"], "model": fm.get("model") or "",
                    "loras": [{"name": n, "weight": w} for n, w in (fm.get("loras") or [])],
                    "steps": fm.get("steps"), "cfg": fm.get("cfg"),
                    "sampler": fm.get("sampler") or "", "scheduler": fm.get("scheduler") or "",
                    "seed": fm.get("seed"),
                    "size": [fm.get("width"), fm.get("height")],
                    "prompt": fm.get("prompt") or "", "negative": fm.get("negative") or "",
                    "missing": fm.get("missing") or [],
                }
    except Exception as e:
        _fm = {"source": "unknown", "error": str(e), "missing": []}

    detail = {
        "image": {k: im.get(k) for k in ("id", "task_id", "batch_id", "w", "h", "seed", "path", "thumb",
                                         "rating", "fav", "seconds", "created_at", "meta_ok")},
        "task": {"id": im.get("task_id"), "name": im.get("task_name"), "idx": im.get("task_idx"),
                 "attempt_id": im.get("attempt_id")},
        "prompts": {
            "raw": raw_prompt,
            "negative": (snap.get("rawNegative") or file_meta.get("raw_negative")
                         or snap.get("finalNegative") or file_meta.get("negative")
                         or snap.get("negative") or im.get("task_neg") or ""),
            "prefix": prefix,
            "suffix": suffix,
            "trigger": ", ".join(injected) or trigger_added or file_meta.get("trigger") or "",
            "injected": injected,
            "final": final_prompt or raw_prompt,
        },
        "params": {
            "unet": snap.get("unet"), "clip": snap.get("clip"), "vae": snap.get("vae"),
            "steps": snap.get("steps"), "cfg": snap.get("cfg"), "denoise": snap.get("denoise"),
            "sampler": snap.get("sampler"), "scheduler": snap.get("scheduler"),
            "up": snap.get("up"), "upSteps": snap.get("upSteps"), "upDen": snap.get("upDen"),
            "upCfg": snap.get("upCfg"), "upSampler": snap.get("upSampler"), "upScheduler": snap.get("upScheduler"),
            "pxScale": snap.get("pxScale"), "bw": snap.get("bw"), "bh": snap.get("bh"),
            "fw": snap.get("fw"), "fh": snap.get("fh"), "ratio": snap.get("ratio"),
            "vramPolicy": snap.get("vramPolicy"),
        },
        "loras": snap.get("loras") or file_meta.get("loras") or [],
        "workflow": snap.get("workflow") or {},
        "created_from": created_from,
        "meta_ok": im.get("meta_ok"),
        "file_meta": _fm,
        "snapshot_source": snap_src,
        "missing": sorted([k for k, v in {
            "unet": snap.get("unet"), "steps": snap.get("steps"), "sampler": snap.get("sampler"),
            "seed": im.get("seed"), "final_prompt": final_prompt,
        }.items() if v in (None, "", 0)]),
    }
    return detail


@app.post("/api/images/rate")
def images_rate(p: dict):
    """批量评分 / 收藏：rating 0–5，fav true/false。"""
    ids = [int(x) for x in (p.get("ids") or [])]
    if not ids:
        raise HTTPException(400, "未选择作品")
    qs = ",".join("?" * len(ids))
    if "rating" in p:
        r = max(0, min(5, int(p["rating"])))
        DB.x(f"UPDATE images SET rating=? WHERE id IN ({qs})", (r, *ids))
    if "fav" in p:
        DB.x(f"UPDATE images SET fav=? WHERE id IN ({qs})", (1 if p["fav"] else 0, *ids))
    return ok(count=len(ids))


@app.post("/api/image/reuse")
def image_reuse(p: dict):
    """一键参数复用：把该作品自身快照的真实参数写回目标作用域。

    - 目标作用域由调用方指定（batch 传批次 id / global），不写回已删除的原批次
    - 随机 LoRA 作品复用「实际抽取到的组合」，而不是原始随机配置
    - 复用后提示词不含触发词，避免二次注入重复
    """
    iid = int(p.get("id") or 0)
    scope = p.get("scope") or "batch"
    target_batch = int(p.get("batch") or 0)
    # 复用范围：params（采样/尺寸/Seed 等）、loras（实际挂载）、prompt（原始提示词）
    parts = p.get("parts") or ["params", "loras", "prompt"]
    parts = [x for x in parts if x in ("params", "loras", "prompt")] or ["params", "loras", "prompt"]
    im = DB.q("SELECT i.* FROM images i WHERE i.id=?", (iid,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    raw = im.get("snapshot")
    if not raw:
        raise HTTPException(404, "该作品没有参数快照")
    snap = json.loads(raw)
    keys = ["unet", "clip", "clipType", "vae", "steps", "cfg", "sampler", "scheduler", "denoise",
            "up", "upSteps", "upDen", "upCfg", "upSampler", "upScheduler", "upMax",
            "pxScale", "ratio", "seed"]
    patch = {k: snap[k] for k in keys if k in snap} if "params" in parts else {}
    # LoRA：优先用实际抽取结果（snap['loras']），退回 loraFixed
    actual = snap.get("loras") or snap.get("loraFixed") or []
    if actual and "loras" in parts:
        patch["loraMode"] = "fixed"
        patch["loraFixed"] = actual
    # 触发词：复用时带原始提示词（不含已注入的触发词），否则会二次注入
    if snap.get("rawPrompt") and "prompt" in parts:
        patch["_rawPrompt"] = snap["rawPrompt"]
    layer = "global"
    if scope == "batch":
        if not target_batch:
            target_batch = int(im.get("batch_id") or 0)
        if not target_batch:
            raise HTTPException(400, "目标批次不存在或已删除，请先选择要写入的批次")
        row = DB.q("SELECT id, overrides FROM batches WHERE id=?", (target_batch,), one=True)
        if not row:
            raise HTTPException(404, "目标批次已删除，请选择其他批次")
        data = json.loads(row["overrides"]) if row.get("overrides") else {}
        data.update(patch)
        DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
             (json.dumps(data, ensure_ascii=False), now(), target_batch))
        layer = "batch"
    else:
        cur = DB.get_settings()
        merged = dict(cur)
        merged.update(patch)
        DB.set_settings(patch)
        layer = "global"
    return ok(applied=patch, layer=layer, batch=target_batch, parts=parts,
              prompt=(snap.get("rawPrompt") or ""), seed=snap.get("seed"))


@app.post("/api/param")
def set_param(p: dict):
    """写入单个参数，自动选择层：任务 > 批次覆盖 > 全局，保证「看到什么就改什么」。"""
    k = (p.get("key") or "").strip()
    if not k:
        raise HTTPException(400, "缺少参数名")
    v = p.get("value")
    scope = p.get("scope") or "global"
    bid = int(p.get("batch") or 0)
    ids = [int(x) for x in (p.get("ids") or [])]
    layer = "global"
    if scope == "task" and ids:
        DB.x(f"UPDATE tasks SET overrides=json_set(COALESCE(overrides,'{{}}'),'$.{k}',json(?)) "
             f"WHERE id IN ({','.join('?'*len(ids))})",
             (json.dumps(v, ensure_ascii=False), *ids))
        layer = "task"
    elif scope == "batch" and bid:
        # 原子写单个键：并发调用（如连续写 ratio/outW/outH）不会互相覆盖
        DB.x("UPDATE batches SET overrides=json_set(COALESCE(overrides,'{}'), ?, json(?)), "
             "updated_at=? WHERE id=?",
             ("$." + k, json.dumps(v, ensure_ascii=False), now(), bid))
        layer = "batch"
    else:
        ov = {}
        if bid:
            cur = DB.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
            ov = json.loads(cur["overrides"]) if cur and cur.get("overrides") else {}
        if k in ov and bid:
            ov[k] = v
            DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
                 (json.dumps(ov, ensure_ascii=False), now(), bid))
            layer = "batch"
        else:
            DB.set_settings({k: v})
            layer = "global"
    eff = core.effective_settings(bid, None)
    return {"ok": True, "layer": layer, "effective": eff.get(k)}


@app.post("/api/config/reset")
def config_reset(p: dict | None = None):
    """恢复全部默认：清空全局设置与各批次覆盖（历史任务快照不受影响）。"""
    p = p or {}
    keep = ["outDir"] if p.get("keepOutDir", True) else []
    cur = DB.get_settings()
    fresh = dict(core.DEFAULTS)
    for k in keep:
        if cur.get(k):
            fresh[k] = cur[k]
    DB.x("DELETE FROM settings")
    DB.set_settings(fresh)
    DB.x("UPDATE batches SET overrides=NULL")
    return ok(restored=len(fresh))


@app.get("/api/config/export")
def config_export():
    return {"settings": DB.get_settings(), "exported_at": now(), "app": "krea-studio-2.0"}


@app.post("/api/config/import")
def config_import(p: dict):
    st = p.get("settings") or {}
    if not isinstance(st, dict) or not st:
        raise HTTPException(400, "配置为空")
    DB.set_settings(st)
    return ok(applied=len(st))


WF_DIRS = [
    r"E:/ai/ComfyUI/user/default/workflows",
    r"E:/ai/ComfyUI/workflows",
    os.path.join(core.WS, "workflows"),
]


@app.get("/api/workflows")
def workflows():
    import workflow as wfm
    items = wfm.list_workflows(WF_DIRS)
    return {"items": items, "dirs": [d for d in WF_DIRS if os.path.isdir(d)]}


@app.post("/api/workflow/parse")
def workflow_parse(p: dict):
    """解析工作流：path（授权目录内）或 json（拖入/粘贴）。"""
    import workflow as wfm
    if p.get("path"):
        fp = os.path.realpath(p["path"])
        if not any(fp.startswith(os.path.realpath(d) + os.sep) for d in WF_DIRS if os.path.isdir(d)):
            raise HTTPException(403, "工作流路径不在授权目录内")
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
    elif p.get("json"):
        data = p["json"] if isinstance(p["json"], dict) else json.loads(p["json"])
    else:
        raise HTTPException(400, "缺少 path 或 json")
    cap = core.capabilities()
    known = {"unet": core.comfy_models("unet", "unet_name", "UNETLoader"),
             "loras": lora_lib(), "samplers": cap.get("samplers") or [],
             "schedulers": cap.get("schedulers") or []}
    try:
        return wfm.parse_workflow(data, known)
    except Exception as e:
        raise HTTPException(400, f"解析失败：{e}")


@app.post("/api/workflow/apply")
def workflow_apply(p: dict):
    """把解析结果按作用域写入（global/batch/task）。

    - 模型三态校验：missing 直接 409；unknown（拿不到列表）允许存草稿并回报，执行前再验。
    - 全部字段一次性事务写入，避免部分成功。
    """
    params = p.get("params") or {}
    stage2 = p.get("stage2") or {}
    loras = p.get("loras")
    scope = p.get("scope") or "global"
    parts = set(p.get("parts") or ["model", "lora", "sampling", "upscale"])

    missing, unknown = [], []
    if "model" in parts:
        for kind, key in (("unet", "unet"), ("clip", "clip"), ("vae", "vae")):
            st = core.model_status(kind, params.get(key))
            if st["status"] == "missing":
                missing.append(f"{kind}:{params[key]}")
            elif st["status"] == "unknown" and params.get(key):
                unknown.append(f"{kind}:{params[key]}")
    if "lora" in parts and loras:
        for l in loras:
            st = core.model_status("lora", l.get("name"))
            if st["status"] == "missing":
                missing.append(f"lora:{l['name']}")
            elif st["status"] == "unknown":
                unknown.append(f"lora:{l['name']}")
    if missing:
        raise HTTPException(409, "缺失模型/LoRA：" + "、".join(missing) + "（未写入任何参数）")
    # 拿不到列表 = 无法校验：默认拒绝，只有显式 allowUnverified 才存为草稿
    if unknown and not p.get("allowUnverified"):
        raise HTTPException(409, "无法校验模型（ComfyUI 离线或列表为空）：" + "、".join(unknown) +
                            "。确认要保存为未验证草稿，请传 allowUnverified=true；草稿在正式执行前仍会再校验。")

    patch = {}
    if "model" in parts:
        for k in ("unet", "clip", "clipType", "vae"):
            if params.get(k):
                patch[k] = params[k]
    if "sampling" in parts:
        for k in ("sampler", "scheduler", "steps", "cfg", "denoise"):
            if params.get(k) is not None:
                patch[k] = params[k]
        # 基础尺寸：由 bw/bh 反推比例 + 基图倍率，保证重建工作流尺寸一致
        bw, bh = params.get("bw"), params.get("bh")
        if bw and bh:
            ratio = core.fmt_ratio(int(bw), int(bh))
            patch["ratio"] = ratio
            try:
                import math
                base_w = core.ratio_size(ratio, 1.0)[0]
                if base_w:
                    patch["pxScale"] = round(float(bw) / base_w, 3)
            except Exception:
                pass
    if "upscale" in parts:
        up = params.get("up")
        if up is not None:
            patch["up"] = float(up)
        elif stage2 is None:
            patch["up"] = 1.0                    # 原工作流没有二阶段 → 明确关闭
        for k in ("upSteps", "upCfg", "upDen", "upSampler", "upScheduler"):
            if stage2.get(k) is not None:
                patch[k] = stage2[k]
        if float(patch.get("up") or 1) > 1.001:
            errs = core.validate_upscale({**DB.get_settings(), **patch})
            if errs:
                raise HTTPException(400, "；".join(errs))
    if "lora" in parts and loras is not None:
        patch["loraMode"] = "fixed"
        patch["loraFixed"] = loras
    if not patch:
        raise HTTPException(400, "没有可应用的参数")

    bid = int(p.get("batch") or 0)
    ids = [int(x) for x in (p.get("ids") or [])]
    # ---------- 事务写入
    if scope == "task" and ids:
        with DB.lock, DB.conn() as c:
            for tid in ids:
                row = c.execute("SELECT overrides FROM tasks WHERE id=?", (tid,)).fetchone()
                cur = json.loads(row["overrides"]) if (row and row["overrides"]) else {}
                cur.update(patch)
                c.execute("UPDATE tasks SET overrides=? WHERE id=?",
                          (json.dumps(cur, ensure_ascii=False), tid))
    elif scope == "batch" and bid:
        if not DB.q("SELECT id FROM batches WHERE id=?", (bid,), one=True):
            raise HTTPException(404, "批次不存在")
        with DB.lock, DB.conn() as c:
            row = c.execute("SELECT overrides FROM batches WHERE id=?", (bid,)).fetchone()
            cur = json.loads(row["overrides"]) if (row and row["overrides"]) else {}
            cur.update(patch)
            c.execute("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
                      (json.dumps(cur, ensure_ascii=False), now(), bid))
    else:
        with DB.lock, DB.conn() as c:
            for k, v in patch.items():
                if k not in core.DEFAULTS:
                    continue
                c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (k, json.dumps(v, ensure_ascii=False)))
    eff = core.effective_settings(bid, None)
    body = {"ok": True, "layer": scope, "applied": list(patch.keys()),
            "effective": {k: eff.get(k) for k in patch}}
    if unknown:
        body["unverified"] = unknown
        body["note"] = "以下模型拿不到列表，已按草稿保存，执行前会再校验：" + "、".join(unknown)
    return body


@app.get("/api/lora/compat")
def lora_compat_api(unet: str = ""):
    """LoRA 兼容性判定（按权重键与当前 UNET 的匹配率）。"""
    unet = unet or (DB.get_settings().get("unet") or core.DEFAULTS["unet"])
    items = [core.lora_compat(n, None, unet) for n in core.lora_lib()]
    return ok(unet=unet, items=items,
              compatible=[x["name"] for x in items if x["status"] == "compatible"])


@app.get("/api/capabilities")
def caps(force: int = 0):
    return core.capabilities(force=bool(force))


@app.get("/api/state")
def state(batch: Optional[int] = None):
    return SCH.stats(batch)


@app.get("/api/events")
async def events(request: Request):
    q = SCH.subscribe()

    async def gen():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.to_thread(q.get, True, 5)
                    yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            SCH.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/sheet/view")
def sheet_view(p: str):
    root = os.path.realpath(os.path.join(OUT_ROOT, "sheets"))
    fp = os.path.realpath(p)
    if not fp.startswith(root) or not os.path.isfile(fp):
        raise HTTPException(404, "missing")
    return FileResponse(fp, headers={"Cache-Control": "max-age=3600"})


@app.websocket("/ws")
async def ws_proxy(ws: WebSocket):
    """把浏览器的 /ws 透传到 ComfyUI（浏览器直连会被 ComfyUI 的 Origin 校验 403）。"""
    await ws.accept()
    import aiohttp
    client_id = ws.query_params.get("clientId") or "krea-studio"
    url = f"ws://127.0.0.1:8188/ws?clientId={client_id}"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(url, timeout=10) as up:
                async def down():
                    async for msg in up:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await ws.send_text(msg.data)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await ws.send_bytes(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break

                async def up_():
                    while True:
                        m = await ws.receive()
                        if m.get("type") == "websocket.disconnect":
                            break
                        if m.get("text") is not None:
                            await up.send_str(m["text"])
                        elif m.get("bytes") is not None:
                            await up.send_bytes(m["bytes"])

                await asyncio.gather(down(), up_())
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/api/thumb")
def thumb(id: int):
    row = DB.q("SELECT thumb FROM images WHERE id=?", (id,), one=True)
    if not row or not os.path.isfile(row["thumb"]):
        raise HTTPException(404, "missing")
    return FileResponse(row["thumb"], headers={"Cache-Control": "max-age=3600"})


@app.get("/api/full")
def full(id: int):
    row = DB.q("SELECT path FROM images WHERE id=?", (id,), one=True)
    if not row or not os.path.isfile(row["path"]):
        raise HTTPException(404, "missing")
    return FileResponse(row["path"], headers={"Cache-Control": "max-age=3600"})


@app.get("/api/lora_sample")
def lora_sample(f: str):
    """LoRA 样图：先找 lora_samples，再按文件名找资产库（RC1.6 迁移后图片在 data/assets）。"""
    rel = f.replace("\\", "/")
    roots = [os.path.realpath(SAMPLES), os.path.realpath(os.path.join(core.DATA, "assets"))]
    # 1) 直接相对路径
    for root in roots:
        fp = os.path.realpath(os.path.join(root, rel))
        if fp.startswith(root) and os.path.isfile(fp):
            return FileResponse(fp, headers={"Cache-Control": "max-age=3600"})
    # 2) 只给了文件名：在资产库里按 basename 精确匹配（仍限制在授权目录内）
    base = os.path.basename(rel)
    if base and base not in (".", ".."):
        try:
            row = DB.q("SELECT path FROM asset_images WHERE path LIKE ? ORDER BY id DESC LIMIT 1",
                       ("%" + base,), one=True)
        except Exception:
            row = None
        if row and row.get("path"):
            fp = os.path.realpath(row["path"])
            if os.path.isfile(fp):
                return FileResponse(fp, headers={"Cache-Control": "max-age=3600"})
    raise HTTPException(404, "missing")
    return FileResponse(fp, headers={"Cache-Control": "max-age=3600"})


@app.get("/api/lora_lib")
def lora_lib_api():
    return {"lib": lora_lib(), "notes": notes(), "files": sorted(os.listdir(core.LORA_DIR))
            if os.path.isdir(core.LORA_DIR) else []}


@app.get("/api/lora/library")
def lora_library():
    """资产库视图：文件 + 备注 + 分类 + 使用次数 + 体积。"""
    nt = notes()
    lib = lora_lib()
    usage = {r["name"]: r["uses"] for r in DB.q("SELECT name, uses FROM lora_usage")}
    items = []
    for n in lib:
        note = nt.get(n, {})
        size = 0
        try:
            fp = os.path.join(core.LORA_DIR, n)
            if os.path.isfile(fp):
                size = os.path.getsize(fp)
        except Exception:
            pass
        items.append({"name": n, "note": note, "cat": core.lora_category(n, note),
                      "uses": usage.get(n, 0), "size": size,
                      "fav": bool(note.get("fav"))})
    cats = sorted({x["cat"] for x in items})
    return {"items": items, "cats": cats}


@app.get("/api/lora/stats")
def lora_stats():
    return {"items": DB.q("SELECT name, uses, last_used FROM lora_usage ORDER BY uses DESC")}


# ------------------------------------------------------------------ 写入
@app.post("/api/import")
def import_prompts(r: ImportReq):
    rows = parse_prompts(r.text)
    for x in rows:
        q = ", ".join([t for t in [r.prefix.strip(), x["prompt"], r.suffix.strip()] if t])
        if r.replaceFrom:
            q = q.replace(r.replaceFrom, r.replaceTo)
        x["prompt"] = q

    # 完整去重键：正向 + 反向 + 比例（不再截断 200 字符）
    def key_of(x):
        raw = json.dumps([x["prompt"].strip(), (x["neg"] or "").strip(), x["ratio"] or ""], ensure_ascii=False)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    exist = {}
    for t in DB.q("SELECT id, prompt, neg, ratio FROM tasks WHERE batch_id=?", (r.batch,)):
        exist[key_of({"prompt": t["prompt"] or "", "neg": t["neg"] or "", "ratio": t["ratio"] or ""})] = t["id"]

    dup_rows, new_rows = [], []
    for x in rows:
        k = key_of(x)
        if k in exist:
            dup_rows.append({"name": x["name"], "task": exist[k], "prompt": x["prompt"][:80]})
        else:
            exist[k] = None
            new_rows.append(x)

    segs = len(re.findall(r"(?m)^[=]{3,}$", r.text)) + 1 if r.text.strip() else 0
    mismatch = bool(rows) and segs != len(rows) and segs > 1
    base = {"total": len(rows), "segments": segs, "mismatch": mismatch,
            "duplicate": len(dup_rows), "duplicates": dup_rows[:20],
            "preview": [{"name": x["name"], "ratio": x["ratio"], "prompt": x["prompt"][:80]} for x in rows[:20]]}

    # 仅预览：不写库
    if getattr(r, "dryRun", False):
        return {"ok": True, **base, "wouldAdd": len(new_rows)}

    if mismatch and not getattr(r, "confirmMismatch", False):
        return JSONResponse(status_code=409, content={
            "error": "解析条数与分隔符数量不一致，请确认后再导入",
            "needConfirm": True, **base})

    if r.onDuplicate == "keep":
        new_rows = rows
    idx0 = (DB.q("SELECT COALESCE(MAX(idx),-1) m FROM tasks WHERE batch_id=?", (r.batch,), one=True)["m"] or -1) + 1
    batch_rows = []
    for x in new_rows:
        for m in range(r.multiplicity):
            nm = x["name"] if m == 0 else f'{x["name"]}_{m + 1}'
            batch_rows.append((r.batch, idx0 + len(batch_rows), nm, x["prompt"], x["neg"],
                               x["ratio"] or "2:3", now()))
    added = DB.many("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
                    " VALUES(?,?,?,?,?,?, 'pending', ?)", batch_rows)
    DB.x("UPDATE batches SET updated_at=? WHERE id=?", (now(), r.batch))
    return {"ok": True, **base, "added": added, "skippedDuplicate": 0 if r.onDuplicate == "keep" else len(dup_rows)}


@app.post("/api/batches")
def new_batch(p: dict):
    name = (p.get("name") or f"批次 {now()}").strip()
    return ok(id=DB.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,?,?,?)",
                      (name, now(), now())))


@app.post("/api/batch/delete_bulk")
def del_batches_bulk(p: dict):
    ids = [int(x) for x in (p.get("ids") or [])]
    mode = p.get("mode") or "keep"
    done, blocked = [], []
    for bid in ids:
        try:
            del_batch({"id": bid, "mode": mode})
            done.append(bid)
        except HTTPException as e:
            blocked.append({"id": bid, "error": e.detail})
    return ok(deleted=done, blocked=blocked)


@app.post("/api/batch/rename")
def rename_batch(p: dict):
    DB.x("UPDATE batches SET name=?, updated_at=? WHERE id=?", (p.get("name", "批次"), now(), int(p.get("id") or 0)))
    return ok()


ACTIVE = ("submitting", "submitted", "running", "saving")


@app.post("/api/batch/copy")
def copy_batch(p: dict):
    bid = int(p.get("id") or 0)
    b = DB.q("SELECT * FROM batches WHERE id=?", (bid,), one=True)
    if not b:
        raise HTTPException(404, "批次不存在")
    nb = DB.x("INSERT INTO batches(project_id,name,overrides,created_at,updated_at) VALUES(?,?,?,?,?)",
              (b["project_id"], (b["name"] + " 副本")[:60], b.get("overrides"), now(), now()))
    tasks = DB.q("SELECT * FROM tasks WHERE batch_id=? ORDER BY idx", (bid,))
    DB.many("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,overrides,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(nb, t["idx"], t["name"], t["prompt"], t["neg"], t["ratio"], t["seed"], "pending",
              t.get("overrides"), now()) for t in tasks])
    return ok(id=nb, tasks=len(tasks))


@app.post("/api/batch/archive")
def archive_batch(p: dict):
    ids = [int(x) for x in (p.get("ids") or ([p["id"]] if p.get("id") else []))]
    if not ids:
        raise HTTPException(400, "未指定批次")
    qs = ",".join("?" * len(ids))
    DB.x(f"UPDATE batches SET archived=? WHERE id IN ({qs})", (1 if p.get("archived", True) else 0, *ids))
    return ok(count=len(ids))


@app.get("/api/batch/export")
def export_batch(id: int):
    b = DB.q("SELECT * FROM batches WHERE id=?", (id,), one=True)
    if not b:
        raise HTTPException(404, "批次不存在")
    return {"batch": {"name": b["name"], "overrides": b.get("overrides")},
            "tasks": DB.q("SELECT idx,name,prompt,neg,ratio,seed,overrides FROM tasks WHERE batch_id=? ORDER BY idx", (id,))}


@app.post("/api/batch/delete")
@app.post("/api/batch/delete")
def del_batch(p: dict):
    """删除批次：mode=keep 保留磁盘图片（默认）；mode=files 连文件一起删。"""
    bid = int(p.get("id") or 0)
    mode = p.get("mode") or "keep"
    act = DB.q(f"SELECT COUNT(*) n FROM tasks WHERE batch_id=? AND status IN ({','.join('?'*len(ACTIVE))})",
               (bid, *ACTIVE), one=True)["n"]
    if act:
        raise HTTPException(409, f"该批次有 {act} 个任务正在提交/运行/保存，请先停止或取消")
    imgs = DB.q("SELECT path, thumb FROM images WHERE batch_id=?", (bid,))
    if mode == "files":
        for im in imgs:
            for f in (im.get("path"), im.get("thumb")):
                if not f:
                    continue
                try:
                    fp = _safe(f, must_exist=False)
                    if os.path.isfile(fp):
                        os.remove(fp)
                except Exception:
                    pass
    with DB.lock, DB.conn() as c:
        if mode == "files":
            c.execute("DELETE FROM images WHERE batch_id=?", (bid,))
        else:
            # 保留作品：保留 images 行（含 prompt/snapshot），只断开批次关联，仍可在「全部作品」浏览
            c.execute("UPDATE images SET batch_id=0 WHERE batch_id=?", (bid,))
        c.execute("DELETE FROM tasks WHERE batch_id=?", (bid,))
        c.execute("DELETE FROM matrices WHERE batch_id=?", (bid,))
        c.execute("DELETE FROM batches WHERE id=?", (bid,))
    return ok(deletedFiles=len(imgs) if mode == "files" else 0,
              keptFiles=0 if mode == "files" else len(imgs))


@app.post("/api/tasks/update")
def update_task(p: dict):
    tid = int(p.get("id") or 0)
    row = DB.q("SELECT status, snapshot FROM tasks WHERE id=?", (tid,), one=True)
    if row and row.get("snapshot") and not p.get("refreeze"):
        raise HTTPException(409, "该任务已冻结参数；如需修改请传 refreeze=true 建立新快照")
    fields, args = [], []
    for k in ("name", "prompt", "neg", "ratio", "seed"):
        if k in p:
            fields.append(f"{k}=?")
            args.append(p[k])
    if fields:
        DB.x(f"UPDATE tasks SET {','.join(fields)} WHERE id=?", tuple(args + [tid]))
    if p.get("refreeze"):
        DB.x("UPDATE tasks SET snapshot=NULL WHERE id=?", (tid,))
        core.freeze_batch(0, [tid], force=True)
    return ok()


@app.post("/api/tasks/refreeze")
def refreeze(p: dict):
    """重建任务快照（改完参数后用于修复历史冻结任务）。"""
    ids = [int(x) for x in (p.get("ids") or [])]
    if not ids:
        raise HTTPException(400, "未选择任务")
    qs = ",".join("?" * len(ids))
    act = DB.q(f"SELECT id, status FROM tasks WHERE id IN ({qs}) AND status IN "
               f"('running','submitting','submitted','saving')", tuple(ids))
    if act:
        raise HTTPException(409, "这些任务正在执行，不能重建快照：" + "、".join(str(x["id"]) for x in act))
    DB.x(f"UPDATE tasks SET status='pending', snapshot=NULL, cfg_hash=NULL, attempts=0, error=NULL, "
         f"save_error=NULL WHERE id IN ({qs})", tuple(ids))
    rows = DB.q(f"SELECT batch_id FROM tasks WHERE id IN ({qs}) LIMIT 1", tuple(ids), one=True)
    bid = int((rows or {}).get("batch_id") or 0)
    try:
        r = core.freeze_batch(bid, ids, force=True)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return ok(frozen=r.get("frozen", 0), ids=ids)


@app.post("/api/tasks/delete")
def delete_tasks(r: IdsReq):
    if r.ids:
        qs = ",".join("?" * len(r.ids))
        act = DB.q(f"SELECT COUNT(*) n FROM tasks WHERE id IN ({qs}) AND status IN ({','.join('?'*len(ACTIVE))})",
                   (*r.ids, *ACTIVE), one=True)["n"]
        if act:
            raise HTTPException(409, f"选中的任务里有 {act} 个正在提交/运行/保存，禁止删除")
        DB.x(f"DELETE FROM tasks WHERE id IN ({','.join('?'*len(r.ids))})", tuple(r.ids))
    return ok()


@app.get("/api/scope")
def scope(batch: int = 0, ids: str = ""):
    """三层继承视图：返回全局、批次覆盖、以及选中任务的有效值与混合标记。"""
    g = DB.get_settings()
    b = DB.q("SELECT overrides FROM batches WHERE id=?", (batch,), one=True)
    bo = json.loads(b["overrides"]) if b and b.get("overrides") else {}
    tasks = []
    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    if id_list:
        qs = ",".join("?" * len(id_list))
        tasks = DB.q(f"SELECT id,name,overrides,locked FROM tasks WHERE id IN ({qs})", tuple(id_list))
    effs = []
    for t in tasks:
        e = dict(g); e.update(bo)
        if t.get("overrides"):
            e.update(json.loads(t["overrides"]))
        effs.append(e)
    mixed = []
    if effs:
        for k in set().union(*[set(e) for e in effs]):
            vals = {json.dumps(e.get(k), sort_keys=True, ensure_ascii=False) for e in effs}
            if len(vals) > 1:
                mixed.append(k)
    return {"global": g, "batch": bo,
            "tasks": [{"id": t["id"], "name": t["name"],
                       "overrides": json.loads(t["overrides"]) if t.get("overrides") else {},
                       "locked": json.loads(t["locked"]) if t.get("locked") else [],
                       "effective": effs[i]} for i, t in enumerate(tasks)],
            "mixed": mixed,
            "effective": effs[0] if effs else {**g, **bo}}


@app.post("/api/batch/overrides")
def batch_overrides(p: dict):
    bid = int(p.get("id") or 0)
    patch = p.get("patch") or {}
    cur = DB.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
    data = json.loads(cur["overrides"]) if cur and cur.get("overrides") else {}
    for k, v in patch.items():
        if v is None:
            data.pop(k, None)      # null = 取消覆盖，跟随全局
        else:
            data[k] = v
    DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), now(), bid))
    return ok(overrides=data)


@app.post("/api/task/overrides")
def task_overrides(p: dict):
    ids = [int(x) for x in (p.get("ids") or [])]
    patch = p.get("patch") or {}
    if not ids:
        raise HTTPException(400, "未选择任务")
    qs = ",".join("?" * len(ids))
    rows = DB.q(f"SELECT id, overrides, locked FROM tasks WHERE id IN ({qs})", tuple(ids))
    for r in rows:
        data = json.loads(r["overrides"]) if r.get("overrides") else {}
        locked = set(json.loads(r["locked"]) if r.get("locked") else [])
        for k, v in patch.items():
            if v is None:
                data.pop(k, None)
                locked.discard(k)
            else:
                data[k] = v
                locked.add(k)
        DB.x("UPDATE tasks SET overrides=?, locked=? WHERE id=?",
             (json.dumps(data, ensure_ascii=False), json.dumps(sorted(locked), ensure_ascii=False), r["id"]))
    return ok(count=len(rows))


@app.post("/api/task/unlock")
def task_unlock(p: dict):
    ids = [int(x) for x in (p.get("ids") or [])]
    keys = p.get("keys") or []
    if not ids:
        raise HTTPException(400, "未选择任务")
    qs = ",".join("?" * len(ids))
    for r in DB.q(f"SELECT id, overrides, locked FROM tasks WHERE id IN ({qs})", tuple(ids)):
        data = json.loads(r["overrides"]) if r.get("overrides") else {}
        locked = [k for k in (json.loads(r["locked"]) if r.get("locked") else []) if k not in keys]
        for k in keys:
            data.pop(k, None)
        DB.x("UPDATE tasks SET overrides=?, locked=? WHERE id=?",
             (json.dumps(data, ensure_ascii=False), json.dumps(locked, ensure_ascii=False), r["id"]))
    return ok()


@app.post("/api/settings")
def set_settings(p: SettingsPatch):
    DB.set_settings(dict(p))
    return ok(settings=DB.get_settings())


class ComposeReq(BaseModel):
    batch: int
    prompt: str
    neg: str = ""
    count: int = 1
    ratio: str = ""
    scope: str = "batch"          # global | batch | task
    start: bool = True
    taskIds: list[int] = Field(default_factory=list)   # scope=task 时的目标任务
    source: dict = Field(default_factory=dict)         # RC1.6 创作来源（AI/标签/资产）


@app.post("/api/compose")
def compose(r: ComposeReq):
    """常驻编辑器：建任务 → 立即冻结实际参数 → 入队。"""
    text = (r.prompt or "").strip()
    if not text:
        raise HTTPException(400, "提示词为空")
    if not DB.q("SELECT id FROM batches WHERE id=?", (r.batch,), one=True):
        raise HTTPException(404, "目标批次不存在或已删除")
    n = max(1, min(32, int(r.count or 1)))
    ratio = (r.ratio or "").strip() or (DB.get_settings().get("ratio") or "2:3")
    idx0 = (DB.q("SELECT COALESCE(MAX(idx),-1) m FROM tasks WHERE batch_id=?", (r.batch,), one=True)["m"] or -1) + 1
    rows = [(r.batch, idx0 + i, text[:40].replace(chr(10), " "), text, r.neg or "", ratio, "pending", now())
            for i in range(n)]
    DB.many("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)", rows)
    ids = [x["id"] for x in DB.q("SELECT id FROM tasks WHERE batch_id=? ORDER BY id DESC LIMIT ?",
                                 (r.batch, n))]
    ids.reverse()

    # 创作来源（只记录，不影响生成参数）
    if r.source:
        try:
            src_json = json.dumps({**r.source, "origin": r.source.get("origin") or "manual"},
                                  ensure_ascii=False)
            DB.many("UPDATE tasks SET creation_source=? WHERE id=?",
                    [(src_json, tid) for tid in ids])
        except Exception:
            pass

    # 作用域：global/batch 直接写目标批次覆盖；task 写选中任务的 overrides
    if r.scope == "task" and r.taskIds:
        cur = DB.q("SELECT key,value FROM settings")
        patch = {x["key"]: json.loads(x["value"]) for x in cur}
        patch = {k: v for k, v in patch.items()
                 if k in ("unet", "clip", "clipType", "vae", "steps", "cfg", "sampler", "scheduler",
                          "denoise", "up", "upSteps", "upDen", "upCfg", "upSampler", "upScheduler",
                          "upMax", "pxScale", "loraMode", "loraFixed", "pre", "post", "sharpen")}
        for tid in [int(x) for x in r.taskIds]:
            row = DB.q("SELECT overrides FROM tasks WHERE id=?", (tid,), one=True)
            ov = json.loads(row["overrides"]) if (row and row.get("overrides")) else {}
            ov.update(patch)
            DB.x("UPDATE tasks SET overrides=? WHERE id=?", (json.dumps(ov, ensure_ascii=False), tid))

    # 立即冻结（提交前就锁定实际参数，运行中改设置不影响已入队任务）
    try:
        fr = core.freeze_batch(r.batch, ids)
    except ValueError as e:
        DB.x(f"UPDATE tasks SET status='draft', error=? WHERE id IN ({','.join('?' * len(ids))})",
             ("参数体检未通过：" + str(e), *ids))
        raise HTTPException(400, str(e))
    out = {"ok": True, "tasks": ids, "count": len(ids), "frozen": fr.get("frozen", 0)}
    # 静默不挂 LoRA 是坑：明确告诉用户原因（不改参数）
    try:
        row = DB.q("SELECT snapshot FROM tasks WHERE id=?", (ids[0],), one=True) if ids else None
        snap0 = json.loads(row["snapshot"]) if row and row.get("snapshot") else {}
        if not (snap0.get("loras") or []):
            diag = core.lora_pool_diag(core.effective_settings(r.batch), core.lora_lib(), core.notes())
            if diag:
                out["warn"] = diag
    except Exception:
        pass
    if r.start:
        out.update(SCH.run_batch(r.batch, ids))
    return out


@app.post("/api/run")
def run(p: dict):
    """提交前校验采样器/调度器是否仍在 ComfyUI 可用列表中（禁止静默替换）。"""
    b = int(p.get("batch") or 0)
    cap = core.capabilities()
    if cap.get("samplers"):
        s0 = DB.get_settings()
        b0 = DB.q("SELECT overrides FROM batches WHERE id=?", (b,), one=True)
        ov = json.loads(b0["overrides"]) if b0 and b0.get("overrides") else {}
        merged = {**s0, **ov}
        for k, pool in (("sampler", cap["samplers"]),
                        ("upSampler", cap.get("samplers_advanced") or cap["samplers"])):
            v = (merged.get(k) or "").strip()
            if v and v not in pool:
                raise HTTPException(400, f"{k}={v} 不在当前 ComfyUI 可用列表中，请重新选择")
        for k, pool in (("scheduler", cap["schedulers"]),
                        ("upScheduler", cap.get("schedulers_advanced") or cap["schedulers"])):
            v = (merged.get(k) or "").strip()
            if v and v not in pool:
                raise HTTPException(400, f"{k}={v} 不在当前 ComfyUI 可用列表中，请重新选择")
    return SCH.run_batch(b, p.get("ids"), (p.get("mode") or "append"))


@app.post("/api/pause")
def pause():
    return SCH.pause()


@app.post("/api/resume")
def resume():
    return SCH.resume()


@app.post("/api/stop")
def stop(p: dict | None = None):
    """mode: dispatch（停止派发，当前跑完保存）| current（取消当前 GPU 任务）| pending（取消排队）。"""
    p = p or {}
    mode = p.get("mode") or ("current" if p.get("interrupt") else "dispatch")
    if mode == "current":
        r = SCH.cancel_current()
        SCH.stop_dispatch()
        return r
    if mode == "pending":
        return SCH.cancel_pending()
    return SCH.stop_dispatch()


@app.post("/api/task/resave")
def task_resave(r: IdReq):
    """补存：只重新下载落盘，不重跑 GPU。"""
    okd = SCH.resave(r.id)
    return ok(saved=1 if okd else 0)


@app.post("/api/resave_batch")
def resave_batch(p: dict):
    bid = int(p.get("batch") or 0)
    rows = DB.q("SELECT id FROM tasks WHERE batch_id=? AND status='save_failed'", (bid,))
    n = 0
    for x in rows:
        if SCH.resave(x["id"]):
            n += 1
    return ok(saved=n, total=len(rows))


@app.post("/api/retry")
def retry(r: IdsReq):
    if r.ids:
        DB.x(f"UPDATE tasks SET status='pending', attempts=0, error=NULL WHERE id IN ({','.join('?'*len(r.ids))})",
             tuple(r.ids))
    return ok()


@app.post("/api/task/retry")
def task_retry(r: IdReq):
    t = DB.q("SELECT status FROM tasks WHERE id=?", (r.id,), one=True)
    if not t:
        raise HTTPException(404, "任务不存在")
    if t["status"] in ("submitting", "submitted", "running", "saving", "recovery_required"):
        raise HTTPException(409, f"任务当前状态 {t['status']}，不能直接重试（结果未知需先对账）")
    if t["status"] == "save_failed":
        raise HTTPException(409, "该任务只是落盘失败，请用补存（resave），不要重新生成")
    DB.x("UPDATE tasks SET status='pending', attempts=0, error=NULL WHERE id=?", (r.id,))
    return SCH.run_batch(int(r.batch or 0), [r.id])


# ------------------------------------------------------------------ 作品
@app.post("/api/image/rate")
def rate(r: RateReq):
    if r.rating is not None:
        DB.x("UPDATE images SET rating=? WHERE id=?", (r.rating, r.id))
    if r.fav is not None:
        DB.x("UPDATE images SET fav=? WHERE id=?", (1 if r.fav else 0, r.id))
    return ok(image=DB.q("SELECT id,rating,fav FROM images WHERE id=?", (r.id,), one=True))


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a or 1


def _add_regen_task(img: dict, batch: int, seed: int, loras: Optional[list[dict]] = None) -> int:
    """从历史图快照派生新任务：换 seed 时同步重建快照与工作流（真实提交的内容）。"""
    snap = {}
    try:
        snap = json.loads(img.get("snapshot") or "{}")
    except Exception:
        pass
    if not snap:
        raise HTTPException(409, "该作品没有参数快照，无法保证同参复现")

    new_seed = int(seed or 0) or (int(time.time() * 1000) % 2_000_000_000)
    use_loras = [{"name": l["name"], "weight": float(l.get("weight", 1.0)),
                  "clipWeight": float(l.get("clipWeight", 0) or 0)} for l in (loras or snap.get("loras") or [])]
    snap["seed"] = new_seed
    snap["loras"] = use_loras
    snap["loraMode"] = "fixed"
    snap["loraFixed"] = use_loras

    # 画幅：直接读快照，不用输出宽高反推；无快照尺寸时才退回图片尺寸（不做 1:1 静默回退）
    ratio = snap.get("ratio")
    bw, bh = int(snap.get("bw") or 0), int(snap.get("bh") or 0)
    if not (bw and bh):
        w, h = int(img["w"] or 512), int(img["h"] or 512)
        ratio = ratio or f"{w}:{h}"
        bw, bh = w, h
    fw = int(snap.get("fw") or bw)
    fh = int(snap.get("fh") or bh)
    snap["bw"], snap["bh"], snap["fw"], snap["fh"] = bw, bh, fw, fh
    snap["ratio"] = ratio or "2:3"

    pos = snap.get("finalPrompt") or img["prompt"]
    neg = snap.get("negative") or img["neg"] or core.DEFAULT_NEG
    wf = core.build_workflow(snap, pos, neg, new_seed, bw, bh, fw, fh, use_loras,
                             f"studio/{core.safe_name((img.get('name') or 'regen'))}_v")
    snap["workflow"] = wf
    snap["derived_from_image"] = img.get("id")
    snap["frozen_at"] = core.now()

    idx = (DB.q("SELECT COALESCE(MAX(idx),-1) m FROM tasks WHERE batch_id=?", (batch,), one=True)["m"] or -1) + 1
    nm = ((img.get("name") or "regen") + "_v")[:60]
    tid = DB.x("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,snapshot,cfg_hash,created_at)"
               " VALUES(?,?,?,?,?,?,?, 'pending', ?, ?, ?)",
               (batch, idx, nm, pos, neg, snap["ratio"], new_seed, json.dumps(snap, ensure_ascii=False),
                core.sha(json.dumps([pos, neg, new_seed, use_loras], sort_keys=True)), core.now()))
    return tid


@app.post("/api/image/regen")
def regen(r: dict):
    if isinstance(r, dict):
        r = RegenReq(**r)
    img = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (r.id,), one=True)
    if not img:
        raise HTTPException(404, "missing")
    batch = int(r.batch or img["batch_id"])
    seed = int(r.seed) if r.seed is not None else (int(img["seed"] or 0) if r.seedMode == "same" else 0)
    tid = _add_regen_task(img, batch, seed, r.loras)
    seed = (DB.q("SELECT seed FROM tasks WHERE id=?", (tid,), one=True) or {}).get("seed") or seed
    return ok(task=tid, seed=seed)


@app.post("/api/regen_batch")
def regen_batch(r: BatchRegenReq):
    """批量再生成：每张图 N 个变体；可选 LoRA 权重扰动。"""
    created = []
    for iid in r.ids:
        img = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (iid,), one=True)
        if not img:
            continue
        try:
            loras = json.loads(img.get("loras") or "[]")
        except Exception:
            loras = []
        for v in range(r.variants):
            seed = int(img["seed"] or 0) if (r.seedMode == "same" and v == 0) else 0
            l2 = None
            if r.loraJitter and loras:
                l2 = []
                for l in loras:
                    w = max(0.05, round((float(l.get("weight", 1.0)) + (v - (r.variants - 1) / 2) * 0.1) * 20) / 20)
                    l2.append({"name": l["name"], "weight": w, "clipWeight": l.get("clipWeight", 0)})
            try:
                created.append(_add_regen_task(img, r.batch, seed, l2))
            except HTTPException as e:
                return JSONResponse(status_code=e.status_code, content={"error": e.detail, "created": created})
    return ok(tasks=created, count=len(created))


def _safe_roots():
    return [os.path.realpath(core.OUT_ROOT)]


def _safe(p: str, must_exist=True) -> str:
    """所有本地文件操作统一白名单校验（输出根目录 / 配置的输出目录 / 样图目录）。"""
    if not p:
        raise HTTPException(400, "缺少路径")
    roots = _safe_roots()
    try:
        out = (core.DB.get_settings().get("outDir") or "").strip()
        if out:
            roots.append(os.path.realpath(out))          # 空值绝不等于当前目录
        roots.append(os.path.realpath(core.SAMPLES))
    except Exception:
        pass
    roots = [r for r in roots if r and os.path.abspath(r) != os.path.abspath(os.getcwd())]
    fp = os.path.realpath(p)
    if not any(fp == r or fp.startswith(r + os.sep) for r in roots if r):
        raise HTTPException(403, "路径不在允许的目录内")
    if must_exist and not os.path.exists(fp):
        raise HTTPException(404, "文件不存在")
    return fp


@app.post("/api/export")
def export(r: ExportReq):
    if not r.ids:
        raise HTTPException(400, "未选择作品")
    dest = (r.dest or "").strip() or os.path.join(OUT_ROOT, "export_" + time.strftime("%Y%m%d_%H%M%S"))
    dest = _safe(dest, must_exist=False)
    os.makedirs(dest, exist_ok=True)
    rows = DB.q(f"SELECT path FROM images WHERE id IN ({','.join('?'*len(r.ids))})", tuple(r.ids))
    n = 0
    for x in rows:
        if x["path"] and os.path.isfile(x["path"]):
            import shutil
            shutil.copy2(x["path"], os.path.join(dest, os.path.basename(x["path"])))
            n += 1
    return ok(exported=n, dest=dest)


@app.post("/api/sheet")
def sheet(p: dict):
    """联系表：把一批作品拼成网格图。"""
    ids = p.get("ids") or []
    batch = int(p.get("batch") or 0)
    if ids:
        rows = DB.q(f"SELECT path FROM images WHERE id IN ({','.join('?'*len(ids))})", tuple(ids))
    else:
        rows = DB.q("SELECT path FROM images WHERE batch_id=? ORDER BY id", (batch,))
    paths = [x["path"] for x in rows if x["path"] and os.path.isfile(x["path"])]
    if not paths:
        raise HTTPException(400, "没有可用的图片")
    from PIL import Image, ImageDraw
    cols = max(1, int(p.get("cols") or 5))
    cell = (int(p.get("w") or 320), int(p.get("h") or 320))
    rowsn = (len(paths) + cols - 1) // cols
    out = Image.new("RGB", (cols * cell[0], rowsn * cell[1]), (24, 25, 28))
    for i, fp in enumerate(paths):
        im = Image.open(fp).convert("RGB")
        im.thumbnail(cell, Image.LANCZOS)
        x = (i % cols) * cell[0] + (cell[0] - im.width) // 2
        y = (i // cols) * cell[1] + (cell[1] - im.height) // 2
        out.paste(im, (x, y))
    dst = os.path.join(OUT_ROOT, "sheets")
    os.makedirs(dst, exist_ok=True)
    fp = os.path.join(dst, f"sheet_{int(time.time())}.jpg")
    out.save(fp, quality=88, optimize=True)
    return ok(path=fp, count=len(paths))


# ------------------------------------------------------------------ LoRA 组合
@app.get("/api/combos")
def combos():
    return {"items": DB.get_settings().get("loraCombos", [])}


@app.post("/api/combo/save")
def combo_save(r: dict):
    if not isinstance(r, dict):
        r = r.model_dump() if hasattr(r, "model_dump") else dict(r)
    r = ComboReq(**r)
    s = DB.get_settings()
    items = s.get("loraCombos", [])
    cid = int(time.time() * 1000)
    items = [c for c in items if c.get("name") != r.name]
    items.append({"id": cid, "name": r.name, "loras": r.loras, "note": r.note,
                  "params": r.params or {}, "kind": r.kind or "lora"})
    DB.set_settings({"loraCombos": items})
    return ok(id=cid, items=items)


@app.post("/api/combo/delete")
def combo_delete(p: dict):
    s = DB.get_settings()
    items = [c for c in s.get("loraCombos", []) if c.get("name") != p.get("name")]
    DB.set_settings({"loraCombos": items})
    return ok(items=items)


@app.post("/api/combo/apply")
def combo_apply(p: dict):
    """应用预设：可写全局或指定批次；kind=full 时同时恢复完整生成配置。"""
    s = DB.get_settings()
    c = next((x for x in s.get("loraCombos", []) if x.get("name") == p.get("name")), None)
    if not c:
        raise HTTPException(404, "组合不存在")
    patch = {"loraMode": "fixed", "loraFixed": c.get("loras") or []}
    params = c.get("params") or {}
    for k, v in params.items():
        if k in ("unet", "clip", "clipType", "vae", "steps", "cfg", "sampler", "scheduler",
                 "denoise", "up", "upSteps", "upDen", "upCfg", "upSampler", "upScheduler",
                 "upMax", "pxScale", "ratio", "pre", "post", "injectTrigger"):
            patch[k] = v
    scope = p.get("scope") or "global"
    bid = int(p.get("batch") or 0)
    if scope == "batch" and bid:
        row = DB.q("SELECT id, overrides FROM batches WHERE id=?", (bid,), one=True)
        if not row:
            raise HTTPException(404, "批次不存在")
        data = json.loads(row["overrides"]) if row.get("overrides") else {}
        data.update(patch)
        DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
             (json.dumps(data, ensure_ascii=False), now(), bid))
        return ok(layer="batch", batch=bid, applied=patch)
    DB.set_settings(patch)
    return ok(layer="global", applied=patch, settings=DB.get_settings())


# ------------------------------------------------------------------ 预设 / 备注 / 打开目录
@app.get("/api/comfy/launch")
def comfy_launch_status():
    """ComfyUI 启动器状态：是否在线、是否正在拉起、路径是否有效、日志尾部。"""
    return ok(**core.comfy_launch_status(DB.get_settings()))


@app.post("/api/comfy/start")
def comfy_start():
    """一键启动本机 ComfyUI；已在运行则直接返回，不重复拉起。"""
    try:
        return ok(**core.comfy_launch(DB.get_settings()))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/free")
def api_free(p: dict | None = None):
    p = p or {}
    return core.free_vram(bool(p.get("unloadModels", True)))


@app.get("/api/vram")
def api_vram():
    try:
        st = core.comfy("/system_stats", timeout=5)
        d = (st.get("devices") or [{}])[0]
        return {"total": round(d.get("vram_total", 0) / 1024 / 1024),
                "free": round(d.get("vram_free", 0) / 1024 / 1024),
                "torch_free": round(d.get("torch_vram_free", 0) / 1024 / 1024)}
    except Exception as e:
        raise HTTPException(500, str(e))


PRESETS = {
    # LoRA 随机池：wMax×loraMax 尽量不超过 loraWSumMax，避免抽到的权重被等比压扁
    "speed": {"steps": 8, "up": 1, "upSteps": 6, "upDen": 0.35, "pxScale": 0.9,
              "upMode": "latent", "loraMin": 1, "loraMax": 2,
              "loraWMin": 0.40, "loraWMax": 0.60, "loraWSumMax": 1.20},
    "balanced": {"steps": 8, "up": 2, "upSteps": 8, "upDen": 0.42, "pxScale": 1.0,
                 "upMode": "latent", "loraMin": 2, "loraMax": 3,
                 "loraWMin": 0.45, "loraWMax": 0.60, "loraWSumMax": 1.80},
    "quality": {"steps": 12, "up": 2, "upSteps": 10, "upDen": 0.45, "pxScale": 1.1,
                "upMode": "direct", "loraMin": 2, "loraMax": 3,
                "loraWMin": 0.45, "loraWMax": 0.56, "loraWSumMax": 1.70},
}


@app.post("/api/preset")
def preset(r: PresetReq):
    patch = PRESETS.get(r.name)
    if not patch:
        raise HTTPException(400, "未知预设")
    DB.set_settings(patch)
    return ok(settings=DB.get_settings(), applied=patch)


@app.post("/api/lora_notes/save")
def save_notes(p: dict):
    cur = notes()
    cur.update(p.get("notes") or {})
    json.dump(cur, open(LORA_NOTES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return ok()


@app.post("/api/open")
def open_path(p: dict):
    path = _safe(p.get("path") or "")
    os.startfile(path)  # noqa: 本机，仅白名单目录
    return ok()


# ------------------------------------------------------------------ 静态
DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")


@app.get("/")
def index():
    # 新版：Vite 构建产物；未构建时回退到单文件版（v1）
    dist_index = os.path.join(DIST, "index.html")
    if os.path.isfile(dist_index):
        return FileResponse(dist_index)
    return FileResponse(os.path.join(STATIC, "studio.html"))


@app.get("/v1")
def index_v1():
    """回滚入口：v2.2 单文件版（构建失败或对比用）。"""
    return FileResponse(os.path.join(STATIC, "studio.html"))


if os.path.isdir(os.path.join(DIST, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")
os.makedirs(STATIC, exist_ok=True)      # 交付包里可能没带空目录，避免启动即崩
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.on_event("startup")
def _startup():
    SCH.reconcile()
