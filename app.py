"""
Krea Studio 2.1 — FastAPI 应用层。

职责：HTTP 路由 / 参数校验 / SSE；业务逻辑全部在 core.py（DB、解析、工作流、调度器）。
启动：uvicorn app:app --host 127.0.0.1 --port 8788
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import secrets
import math
import shutil
import json
import os
import re
import random
import queue
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Literal, Optional

from fastapi import (FastAPI, File, Form, HTTPException, Query, Request, UploadFile,
                     WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from PIL import Image, ImageChops, ImageFilter

import core
import image_input
import kandinsky
import local_paint
import meta_reader
from model_install import Installer
import seedvr2
import studio_files
from workflow_builder import (HIRES_AI_MAX, build_hires_workflow, build_inpaint_workflow,
                              build_refine_workflow, effective_snapshot, hires_plan, hires_safe_size,
                              inpaint_plan, replay_workflow, sampling_stages)
from core import DB, SCH, notes, lora_lib, parse_prompts, now, jload, LORA_NOTES, SAMPLES

APP_VERSION = "2.12.0"

from contextlib import asynccontextmanager

@asynccontextmanager
async def _lifespan(_app):
    await asyncio.to_thread(_startup)
    yield

app = FastAPI(title="Krea Studio", version=APP_VERSION, lifespan=_lifespan)
UPDATE_REPO = "az4325899/k2-workbench"
# 标签库、作品列表等 JSON 体积变大后压缩返回，局域网/本机都能少传一半以上
from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1024)

# RC1.6 创作链路（标签 / AI / 抽卡入队）。模块缺失时服务仍可启动，
# 保证 ComfyUI 生图主链路不被新功能拖垮。
for _mod in ("creative_queue", "inspiration", "creative_ai", "recipe_stats", "studio_maintenance", "task_pages"):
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
    loraPresetIds: list[int] = Field(default_factory=list, max_length=60)
    negAll: str = ""
    cfg: float | None = Field(None, ge=0, le=20)
    steps: int | None = Field(None, ge=1, le=80)
    secondPass: bool | None = None
    secondPassMode: Literal["latent", "seedvr2", "kandinsky"] | None = None
    nativeEdge: int | None = Field(None, ge=256, le=4096)
    outputEdge: Literal[1024, 1440, 1920, 2560, 3072, 3840] | None = None
    ratioMode: Literal["source", "random", "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "16:9", "9:16"] = "source"
    dryRun: bool = False
    previewSeed: int | None = Field(None, ge=1, lt=2_000_000_000)
    previewHash: str = ""
    confirmMismatch: bool = False
    start: bool = False                # 导入后立即派发这批新任务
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


class RefineFavoritesReq(BaseModel):
    ids: list[int] = Field(min_length=1)
    batch: int = Field(gt=0)
    edge: Literal[1920, 2160, 2560, 3840] = 2160
    # 留空时沿用目标批次的步数（再退到全局设置），不再固定 16 步
    steps: int | None = Field(default=None, ge=1, le=80)
    denoise: float | None = Field(default=None, gt=0, le=1)
    # refine=以原图为起点放大重绘；regen=同一套参数在目标尺寸从零重绘
    mode: Literal["refine", "regen"] = "refine"


class InpaintReq(BaseModel):
    mask: str = Field(min_length=16)
    prompt: str = ""
    negative: str | None = None
    denoise: float = Field(default=0.6, gt=0.05, le=1)
    steps: int | None = Field(default=None, ge=1, le=80)
    cfg: float | None = Field(default=None, ge=0, le=30)
    seed: int | None = Field(default=None, ge=0, le=2**63 - 1)
    feather: int = Field(default=12, ge=0, le=96)
    mode: Literal["auto", "full"] = "auto"
    edge: int = Field(default=1024, ge=512, le=2048)
    batch: int | None = Field(default=None, gt=0)


class HiresScaleReq(BaseModel):
    # 固定长边仅供独立 AI 放大；普通倍率与生成阶段参数继续按原引擎限制校验。
    longEdge: Literal[4096, 8192, 15360, 16384] | None = None
    mode: Literal["latent", "pixel", "seedvr2", "kandinsky", "localpaint"] = "latent"
    scale: float = Field(default=1.35, ge=1.1, le=4.0)
    rounds: int = Field(default=1, ge=1, le=2)
    large: Literal["safe", "full"] = "safe"


class HiresReq(HiresScaleReq):
    paint: local_paint.Options | None = None
    seedvrColor: Literal["wavelet", "lab", "adain", "none"] = seedvr2.DEFAULT_COLOR
    seedvrStrength: int = Field(default=seedvr2.DEFAULT_STRENGTH, ge=0, le=100, strict=True)
    denoise: float = Field(default=0.42, ge=0.2, le=0.6)
    denoise2: float | None = Field(default=None, ge=0.2, le=0.6)
    steps: int | None = Field(default=None, ge=4, le=40)
    cfg: float | None = Field(default=None, ge=0, le=30)
    sampler: str | None = None
    scheduler: str | None = None
    seedMode: Literal["keep", "new", "fixed"] = "keep"
    seed: int | None = Field(default=None, ge=0, le=2**63 - 1)
    batch: int | None = Field(default=None, gt=0)


class HiresUploadReq(HiresReq):
    # 外部图片只有像素，没有可用于潜空间/像素重绘的工作流或原批次。
    mode: Literal["seedvr2", "kandinsky", "localpaint"]
    batch: int = Field(gt=0)


class ExportReq(BaseModel):
    ids: list[int] = Field(default_factory=list)
    dest: str = ""
    private: bool = False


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
_installer = Installer()
Upscaler = Literal["seedvr2", "kandinsky", "localpaint"]


class InstallAction(BaseModel):
    # Never accept a URL, destination, command or other client-supplied install option.
    model_config = {"extra": "forbid"}


@app.get("/api/upscale/{mode}/install")
def install_status(mode: Upscaler):
    return _installer.request(mode, core.upscale_root(), core.COMFY)


@app.post("/api/upscale/{mode}/install")
def install_model(mode: Upscaler, body: InstallAction):
    return _installer.request(mode, core.upscale_root(), core.COMFY, "start")


@app.post("/api/upscale/{mode}/install/cancel")
def cancel_model_install(mode: Upscaler, body: InstallAction):
    return _installer.request(mode, core.upscale_root(), core.COMFY, "cancel")


@app.get("/api/seedvr2/status")
def seedvr2_status():
    status = seedvr2.status(core.COMFY)
    _installer.observe_seed(core.upscale_root(), status)
    return status


@app.get("/api/kandinsky/status")
def kandinsky_status():
    return kandinsky.status(core.COMFY)


@app.get("/api/localpaint/status")
def localpaint_status():
    return local_paint.status(core.upscale_root(), core.COMFY)


def _check_upscale_graph(graph: dict):
    try:
        core.check_upscale_graph(graph)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _seedvr_values(values, *, legacy=False):
    try:
        return core.seedvr_color_settings(values, legacy=legacy)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _models_bundle() -> dict:
    """并行取模型列表：ComfyUI 离线时整体只等一次超时，而不是串行 4 次。"""
    from concurrent.futures import ThreadPoolExecutor

    def safe(*args):
        try:
            return core.comfy_models(*args)
        except Exception:
            return []

    jobs = {"unet": ("unet", "unet_name", "UNETLoader"),
            "unet_gguf": ("unet", "unet_name", "UnetLoaderGGUF"),
            "clip": ("clip", "clip_name", "CLIPLoader"),
            "vae": ("vae", "vae_name", "VAELoader"),
            "lora": ("lora", "lora_name", "LoraLoaderModelOnly")}
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futs = {k: ex.submit(safe, *v) for k, v in jobs.items()}
        out = {k: f.result() for k, f in futs.items()}
    # 图片放大模型由二阶段单独加载，不作为首采文生图模型或 VAE。
    out["unet"] = sorted(set(out["unet"] + out["unet_gguf"]).difference(core.UPSCALE_MODELS))
    out["vae"] = [name for name in out["vae"] if name not in core.UPSCALE_VAES]
    return out


def notes_with_covers() -> dict:
    """备注优先；没设固定样图/没写自测效果的 LoRA 用资产里的作者样图与作者说明兜底。"""
    raw = notes() or {}
    covers = lib.lora_cover_map()
    authored = lib.lora_author_notes()
    asset_effects = lib.lora_effect_map()
    translated: dict[str, str] = {}
    pending: dict[str, str] = {}

    def enrich(name: str, base: dict | None) -> dict:
        entry = dict(base) if isinstance(base, dict) else {}
        if not entry.get("img") and covers.get(name):
            entry["img"] = covers[name]
            entry["imgFrom"] = "author"
        if not str(entry.get("effect") or "").strip():
            if asset_effects.get(name):
                entry["effect"] = asset_effects[name]
                entry["effectFrom"] = "asset"
            elif authored.get(name):
                entry["effect"] = authored[name]
                entry["effectFrom"] = "author"
        if entry.get("effectFrom") == "author" and tr.is_english_note(entry["effect"]):
            entry["effectLang"] = "en"
            cached = tr.lookup(name, entry["effect"])
            if cached:
                entry["effectZh"] = cached
            else:
                pending[name] = entry["effect"]
        return entry

    merged = {name: enrich(name, note) for name, note in raw.items()}
    for name in set(covers) | set(authored) | set(asset_effects):
        if name not in merged:
            merged[name] = enrich(name, None)
    if pending:
        accepted = tr.translate_async(pending)
        for name in accepted:
            if name in merged:
                merged[name]["effectTranslating"] = True
    return merged


@app.get("/api/batches")
def batch_catalog():
    projs = DB.q("SELECT * FROM projects ORDER BY id")
    bats = DB.q("SELECT b.*, (SELECT COUNT(*) FROM tasks t WHERE t.batch_id=b.id) n_tasks,"
                " (SELECT COUNT(*) FROM tasks t WHERE t.batch_id=b.id AND status='completed') n_done,"
                " (SELECT COUNT(*) FROM images i WHERE i.batch_id=b.id) n_images"
                " FROM batches b ORDER BY b.id DESC")
    return {"projects": projs, "batches": bats}


@app.get("/api/bootstrap")
def bootstrap():
    bundle = _models_bundle()
    lib = lora_lib()
    return {**batch_catalog(), "settings": DB.get_settings(),
            "notes": notes_with_covers(), "lib": lib, "state": SCH.stats(),
            "models": {"unet": bundle["unet"], "clip": bundle["clip"], "vae": bundle["vae"]},
            "combos": DB.get_settings().get("loraCombos", []),
            "comfy": core.comfy_alive(), "comfy_down": core.comfy_down_reason()}


@app.get("/api/tasks")
def tasks(batch: Optional[int] = None, offset: int = 0, limit: int = 0, compact: bool = False, brief: bool = False):
    """brief=True 只给列表展示需要的字段：全局视图不随任务数搬运提示词和覆盖快照。"""
    where, args = (" WHERE batch_id=?", (batch,)) if batch is not None else ("", ())
    total = DB.q("SELECT COUNT(*) n FROM tasks" + where, args, one=True)["n"]
    order = " ORDER BY idx,id" if batch is not None else " ORDER BY id DESC"
    if brief:
        cols = "id,batch_id,idx,name,status,attempts,error,prompt_id,w,h,ratio,save_error,recovery_reason,priority"
    else:
        cols = ("id,batch_id,idx,name,prompt,neg,ratio,seed,status,attempts,error,prompt_id,w,h,out_path,"
                "overrides,locked,save_error,recovery_reason,priority" + ("" if compact else ",snapshot"))
    sql = f"SELECT {cols} FROM tasks" + where + order
    rows = DB.q(sql + (" LIMIT ? OFFSET ?" if limit else ""), (*args, limit, offset) if limit else args)
    return {"items": rows, "total": total}


@app.get("/api/task/detail")
def task_detail(id: int):
    """单条任务完整记录：改提示词等需要 prompt 的操作按需取，不随列表下发。"""
    row = DB.q("SELECT * FROM tasks WHERE id=?", (id,), one=True)
    if not row:
        raise HTTPException(404, "任务不存在")
    return {"task": row}


@app.get("/api/gallery/revision")
def gallery_revision():
    return DB.q("SELECT revision FROM gallery_epoch WHERE id=1", one=True)


def _gallery_project(where, args, project):
    if project:
        # 整组筛选必须先于分页和统计。已删除批次留下的作品仍只在「全部批次」中。
        where.append("i.batch_id IN (SELECT id FROM batches WHERE COALESCE(project_id,1) IN "
                     "(WITH RECURSIVE sub(id) AS (SELECT ? UNION SELECT p.id FROM projects p JOIN sub s ON p.parent_id=s.id) SELECT id FROM sub))")
        args.append(project)


@app.get("/api/gallery/facets")
def gallery_facets(batch: int = 0, scope: str = "batch", project: int = 0):
    """画廊筛选可选项：只列出库里真实出现过的模型/来源/比例/标签，避免选了永远 0 条。"""
    where, args = [], []
    if scope == "batch" and batch:
        where.append("i.batch_id=?")
        args.append(batch)
    _gallery_project(where, args, project)
    base = (" WHERE " + " AND ".join(where)) if where else ""

    def facet(col):
        rows = DB.q(f"SELECT i.{col} v, COUNT(*) n FROM gallery_facts i{base} GROUP BY i.{col} "
                    f"HAVING i.{col} IS NOT NULL AND i.{col}<>'' ORDER BY n DESC,v LIMIT 60", tuple(args))
        return rows

    models, sources, ratios = facet("model"), facet("origin"), facet("ratio")
    tags = DB.q("SELECT j.value v,COUNT(DISTINCT i.id) n FROM gallery_facts i, json_each(i.tags) j"
                + base + " GROUP BY j.value HAVING j.value<>'' ORDER BY n DESC,v LIMIT 40", tuple(args))
    return ok(models=models, sources=sources, ratios=ratios, tags=tags)


def _lora_group_clause(group_id: int):
    """按 LoRA 组筛选：作品的 LoRA 名称集合必须与该组成员完全一致（忽略顺序与权重）。"""
    entry = next((x for x in (DB.get_settings().get("loraPresets") or [])
                  if int(x.get("id") or 0) == int(group_id)), None)
    return _lora_members_clause(entry)


def _lora_members_clause(entry):
    names = sorted({str(it.get("name") or "").strip() for it in (entry or {}).get("items") or []
                    if str(it.get("name") or "").strip()})
    if not names:
        return "0", []
    from gallery_index import member_key
    return "i.id IN (SELECT id FROM gallery_facts WHERE members=?)", [member_key(names)]


def _gallery_search(q: str):
    """明确的编号不做模糊匹配；纯数字优先作品，其次 Seed / 任务，再回退到普通文本。"""
    match = re.fullmatch(r"(?:(作品|图片|id|任务|task|seed|种子|s)\s*[:：]?\s*)?([#＃]?)\s*([0-9]+)", q, re.I)
    if match:
        kind, mark, digits = match.groups()
        digits = digits.lstrip("0") or "0"
        if len(digits) > 19 or int(digits) > 2**63 - 1:
            return "0", []
        number = int(digits)
        if (kind or "").lower() in ("seed", "种子", "s"):
            return "i.seed=?", [number]
        if (kind or "").lower() in ("task", "任务"):
            return "i.task_id=?", [number]
        if kind or mark or DB.q("SELECT 1 FROM images WHERE id=?", (number,), one=True):
            return "i.id=?", [number]
        if DB.q("SELECT 1 FROM images WHERE seed=? OR task_id=? LIMIT 1", (number, number), one=True):
            return "(i.seed=? OR i.task_id=?)", [number, number]

    # instr 按字面匹配，文件名中的 _、% 不被当成通配符。
    term = q.lower()
    only_file = re.fullmatch(r"(?:文件名?|file)[:：]\s*(.+)", term)
    if only_file:
        return "instr(lower(image_filename(i.path)), ?)>0", [only_file[1]]
    fields = ("t.name", "image_filename(i.path)", "i.prompt", "t.prompt")
    clauses = [f"instr(lower({field}), ?)>0" for field in fields]
    params = [term] * len(fields)
    aliases = [file for file, info in notes().items()
               if isinstance(info, dict) and term in str(info.get("zh") or "").lower()]
    # 只搜实际挂载的 LoRA 名称，不搜权重、JSON 键或整个冻结快照。
    clauses.append(
        "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(i.loras) THEN i.loras ELSE '[]' END) l "
        "WHERE l.type='object' AND (instr(lower(json_extract(l.value,'$.name')), ?)>0 "
        "OR json_extract(l.value,'$.name') IN (SELECT value FROM json_each(?))))")
    params.extend((term, json.dumps(aliases)))
    for group in DB.get_settings().get("loraPresets") or []:
        if term in str(group.get("name") or "").lower():
            condition, args = _lora_members_clause(group)
            clauses.append(condition)
            params.extend(args)
    return "(" + " OR ".join(clauses) + ")", params


@app.get("/api/images")
def images(batch: int = 0, rating: int = -1, fav: int = -1, lora: str = "", ratio: str = "", q: str = "",
           scope: str = "batch", sort: str = "", limit: int = 200, offset: int = 0,
           unrated: int = 0, has_more: int = 0, name: str = "", unet: str = "",
           source: str = "", tag: str = "", date_from: int = 0, date_to: int = 0,
           compact: int = 0, after_id: int = 0, exact_rating: int = 0, lora_group: int = 0,
           project: int = 0, anchor_id: int = 0, w: int = 0, h: int = 0):
    """作品查询：筛选/排序在数据库完成，支持分页及按作品 ID 读取新增页。"""
    where, args = [], []
    if scope == "all":
        pass
    elif scope == "fav":
        where.append("COALESCE(i.fav,0)=1")
    elif batch or not project:
        where.append("i.batch_id=?")
        args.append(batch)
    _gallery_project(where, args, project)
    for col, val in (("w", w), ("h", h)):
        if val > 0:
            where.append(f"i.{col}=?")
            args.append(val)
    if exact_rating > 0:
        where.append("COALESCE(i.rating,0) = ?")
        args.append(exact_rating)
    elif rating > 0:
        where.append("COALESCE(i.rating,0) >= ?")
        args.append(rating)
    if unrated == 1:
        where.append("COALESCE(i.rating,0) = 0")
    if fav == 1:
        where.append("COALESCE(i.fav,0) = 1")
    if lora:
        where.append("LOWER(i.loras) LIKE ?")
        args.append("%" + lora.lower() + "%")
    if lora_group:
        clause, extra = _lora_group_clause(lora_group)
        where.append(clause)
        args.extend(extra)
    # 模型：按作品快照里真实使用的 UNET 精确匹配（不是当前工作台配置）
    if unet:
        where.append("i.id IN (SELECT id FROM gallery_facts WHERE model=?)")
        args.append(unet)
    # 生成来源：manual / tags / ai ...
    if source:
        where.append("i.id IN (SELECT id FROM gallery_facts WHERE origin=?)")
        args.append(source)
    if tag:
        where.append("i.id IN (SELECT g.id FROM gallery_facts g, json_each(g.tags) j WHERE instr(lower(j.value),?)>0)")
        args.append(tag.strip().lower())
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
    q = q.strip()
    if q:
        condition, params = _gallery_search(q)
        where.append(condition)
        args.extend(params)
    if after_id:
        where.append("i.id > ?")
        args.append(after_id)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    order = {
        "rating": "COALESCE(i.rating,0) DESC, i.id DESC",
        "fav": "COALESCE(i.fav,0) DESC, COALESCE(i.rating,0) DESC, i.id DESC",
        "old": "i.id ASC",
    }.get(sort, "i.id DESC")
    lim = max(1, min(int(limit or 200), 1000))
    off = max(0, int(offset or 0))
    join = " LEFT JOIN tasks t ON t.id=i.task_id" if (q or name or source or tag) else ""
    total = DB.q(f"SELECT COUNT(*) n FROM images i{join}{w}", tuple(args), one=True)["n"]
    extra = {"exact_rating": exact_rating} if exact_rating > 0 else {}
    if anchor_id:
        found = DB.q(f"SELECT n FROM (SELECT i.id,row_number() OVER (ORDER BY {order})-1 n "
                     f"FROM images i{join}{w}) WHERE id=?", (*args, anchor_id), one=True) if total else None
        extra["anchor_offset"] = found["n"] if found else -1
    if not total:
        return {"items": [], "total": 0, "limit": lim, "offset": off, "has_more": 0, **extra}
    if compact == 2:
        rows = DB.q(f"SELECT i.id,i.task_id,i.batch_id,i.path,i.thumb,i.w,i.h,i.seed,i.loras,"
                    f"i.seconds,i.rating,i.fav,i.meta_ok,i.created_at,i.ratio,t.name,"
                    f"CASE WHEN json_valid(t.creation_source) "
                    f"THEN json_extract(t.creation_source,'$.origin') END AS origin"
                    f" FROM images i LEFT JOIN tasks t ON t.id=i.task_id{w}"
                    f" ORDER BY {order} LIMIT ? OFFSET ?", tuple(args) + (lim, off))
    elif compact:
        # 工作台卡片摘要，避免搬运 JSON 快照和提示词。
        rows = DB.q(
            f"SELECT i.id,i.task_id,i.batch_id,i.path,i.thumb,i.w,i.h,i.seed,i.loras,"
            f"i.seconds,i.rating,i.fav,i.meta_ok,i.created_at,t.name,"
            f"CASE WHEN json_valid(i.snapshot) THEN CASE WHEN json_type(i.snapshot,'$.hires')='object' "
            f"OR json_type(i.snapshot,'$.inpaint')='object' OR json_type(i.snapshot,'$.refine')='object' "
            f"OR json_type(i.snapshot,'$.img2img')='object' THEN i.snapshot END END AS derived,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.unet') END AS s_unet,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.steps') END AS s_steps,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.cfg') END AS s_cfg,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.sampler') END AS s_sampler,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.scheduler') END AS s_scheduler,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.upMode') END AS s_upmode,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_extract(i.snapshot,'$.up') END AS s_up,"
            f"CASE WHEN json_valid(i.snapshot) THEN json_array_length(i.snapshot,'$.loras') ELSE 0 END AS s_loras"
            f" FROM images i LEFT JOIN tasks t ON t.id=i.task_id{w}"
            f" ORDER BY {order} LIMIT ? OFFSET ?", tuple(args) + (lim, off))
        for row in rows:
            row["summary"] = {
                "unet": row.pop("s_unet"), "steps": row.pop("s_steps"), "cfg": row.pop("s_cfg"),
                "sampler": row.pop("s_sampler"), "scheduler": row.pop("s_scheduler"),
                "upMode": row.pop("s_upmode"), "up": row.pop("s_up"),
                "loras": row.pop("s_loras") or 0,
            }
            raw = row.pop("derived")
            if raw:
                # 列表不传完整工作流，校正旧版本二采作品曾沿用的源图摘要。
                resolved = effective_snapshot(json.loads(raw))
                row["summary"].update({k: resolved[k] for k in ("sampler", "scheduler", "steps", "cfg")
                                       if k in resolved})
                row["summary"]["operation"] = next((k for k in ("hires", "inpaint", "refine", "img2img")
                                                      if resolved.get(k)), None)
                if resolved.get("hires"):
                    row["summary"]["scaleMode"] = resolved["hires"].get("scaleMode")
    else:
        rows = DB.q(f"SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id{w}"
                    f" ORDER BY {order} LIMIT ? OFFSET ?", tuple(args) + (lim, off))
    more = 1 if (off + len(rows)) < total else 0
    if has_more:
        more = 1 if more else 0
    return {"items": rows, "total": total, "limit": lim, "offset": off, "has_more": more,
            **extra}



# ================================================================== Civitai 模型中心
import civitai as civ          # noqa: E402
import library as lib          # noqa: E402
import translator as tr        # noqa: E402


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
    _warm_covers([it.get("cover") for it in r["items"] if it.get("cover")])
    return ok(**r)


def _warm_covers(urls: list, w: int = 320):
    """搜索返回后后台预热前几张封面：滚到那里时直接命中缓存，不再等网络。"""
    todo = [u for u in urls[:12] if u]
    if not todo:
        return

    def run():
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as ex:
            for u in todo:
                ex.submit(lambda x=u: _safe_cover(x, w))

    import threading
    threading.Thread(target=run, daemon=True).start()


def _safe_cover(url: str, w: int):
    try:
        civitai_img(url, w)
    except Exception:
        pass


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


def _cdn_sized(url: str, w: int) -> str:
    """把 Civitai 图片地址换成 CDN 的指定宽度版本。

    原图动辄 2 MB，CDN 的 width=320 只有 19 KB；直接拿原图再缩是首屏慢的主因。
    """
    import re as _re
    target = max(64, min(int(w or 512), 1600))
    if _re.search(r"/(?:original=true|width=\d+)/", url):
        return _re.sub(r"/(?:original=true|width=\d+)/", f"/width={target}/", url, count=1)
    return url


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
            headers = {"User-Agent": civ.UA}
            key = civ.load_key()
            if key:
                headers["Authorization"] = "Bearer " + key
            req = _rq.Request(_cdn_sized(url, w), headers=headers)
            with civ.download_opener(DB.get_settings()).open(req, timeout=12) as r:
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
    if not keep:
        # 连文件一起删时，顺手清掉该资产的样图目录，避免留下无主文件
        try:
            shot_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "assets", str(aid))
            if os.path.isdir(shot_dir):
                shutil.rmtree(shot_dir, ignore_errors=True)
        except Exception:
            pass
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
    imageId: Optional[int] = Field(None, gt=0)
    prompt: Optional[str] = None
    neg: str = ""
    negDisabled: Optional[bool] = None
    ratio: Optional[str] = None
    axisX: MatrixAxis
    axisY: MatrixAxis
    seed: Optional[int] = Field(None, ge=0, le=2**53 - 1)
    dryRun: bool = False
    expectedPlan: str = ""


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


MATRIX_NUMERIC_BOUNDS = {
    "cfg": (0, 20), "upDen": (0, 1), "steps": (1, 150),
    "seed": (0, 2**53 - 1), "loraWeight": (-5, 5),
}


@app.post("/api/matrix/run")
def matrix_run(r: MatrixReq):
    """单变量实验以一个固定行保存，沿用矩阵的预览、执行及结果查看。"""
    single = r.axisY.key == "fixed"
    if single and r.axisY.values != ["固定"]:
        raise HTTPException(400, "单变量实验只允许一个固定行")
    toggle = r.axisX.key == "loraToggle"
    if toggle and (not single or not r.imageId or r.axisX.values != ["开启", "关闭"]):
        raise HTTPException(400, "LoRA 开关实验需要以作品为基础，对比开启和关闭两种状态")
    if (not toggle and r.axisX.key not in AXIS_KEYS) or (not single and r.axisY.key not in AXIS_KEYS):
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
        if ax.key in MATRIX_NUMERIC_BOUNDS:
            lo, hi = MATRIX_NUMERIC_BOUNDS[ax.key]
            try:
                numbers = [float(v) for v in ax.values]
                if any(not math.isfinite(v) or not lo <= v <= hi for v in numbers):
                    raise ValueError
                if ax.key in ("steps", "seed") and any(not v.is_integer() for v in numbers):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise HTTPException(400, f"{nm} 轴数值无效，有效范围 {lo}–{hi}")
        elif ax.key == "ratio" and any(not re.fullmatch(r"[1-9]\d{0,3}[:：x×][1-9]\d{0,3}", str(v)) for v in ax.values):
            raise HTTPException(400, f"{nm} 轴请使用有效宽高比，如 2:3")
    if len(r.axisX.values) * len(r.axisY.values) > 64:
        raise HTTPException(400, "矩阵超过 64 格，请减少取值")

    if not DB.q("SELECT id FROM batches WHERE id=?", (r.batch,), one=True):
        raise HTTPException(404, "目标批次不存在")
    if r.imageId and r.promptId:
        raise HTTPException(400, "请选择一种基础配置来源")
    src = DB.q("SELECT * FROM tasks WHERE id=? AND batch_id=?", (r.promptId, r.batch), one=True) if r.promptId else None
    if r.promptId and not src:
        raise HTTPException(404, "当前批次中没有该基础提示词")
    base = core.effective_settings(r.batch, src)
    source = None
    if r.imageId:
        try:
            source = json.loads(image_snapshot(r.imageId)["snapshot"])
        except (TypeError, ValueError):
            raise HTTPException(400, "作品快照无法读取")
        if not isinstance(source, dict) or not all(source.get(key) for key in ("unet", "clip", "vae", "sampler", "scheduler")) or not isinstance(source.get("loras"), list):
            raise HTTPException(400, "作品没有完整的基础参数快照")
        if not all(isinstance(item, dict) and item.get("name") for item in source["loras"]):
            raise HTTPException(400, "作品的 LoRA 快照不完整")
        if source.get("img2img") or source.get("initImage") or source.get("refine") or source.get("inpaint") or source.get("hires"):
            raise HTTPException(400, "请选择由文生图生成的作品作为实验基础")
        base = {**core.DEFAULTS, **source, "outDir": base.get("outDir") or "",
                "stripMetadata": base.get("stripMetadata", False)}
        for key in ("workflow", "loras", "frozen_at"):
            base.pop(key, None)
        base.update(pre=source.get("prefix", source.get("pre", "")), post=source.get("suffix", source.get("post", "")))
        prompt = source.get("rawPrompt") or source.get("finalPrompt") or ""
        neg = source.get("rawNegative", source.get("negative", "")) or ""
    else:
        prompt = (src["prompt"] if src else r.prompt) or ""
        neg = (src["neg"] if src else r.neg) or ""
    ratio = ((source or {}).get("ratio") or (src or {}).get("ratio") or r.ratio or base.get("ratio") or "2:3")
    if not prompt.strip():
        raise HTTPException(400, "缺少基础提示词")
    if base.get("initImage"):
        raise HTTPException(400, "当前配置使用了续采样源图，请选择文生图基础配置")
    if single and source:
        if source.get("seed") is None or not source.get("finalPrompt"):
            raise HTTPException(400, "作品缺少实际 Seed 或最终提示词，无法固定实验条件")
        if (r.seed is not None and r.seed != source["seed"]) or r.negDisabled is not None:
            raise HTTPException(400, "单变量实验不能覆盖作品的基础 Seed 或负面状态")
        if r.axisX.key in ("loraWeight", "loraToggle") and not any(
                item.get("name") == r.axisX.lora for item in source["loras"]):
            raise HTTPException(400, "请选择原作品已挂载的 LoRA")
    if base.get("upMode") in core.UPSCALE_ENGINES and "upDen" in (r.axisX.key, r.axisY.key):
        raise HTTPException(400, "当前使用图片放大模型，不能比较二段 denoise")
    if single and r.axisX.key == "upDen" and (base.get("upMode") == "direct" or float(base.get("up") or 1) <= 1):
        raise HTTPException(400, "当前配置未启用二采，无法比较二段 denoise")
    if r.negDisabled is not None:
        base["disableNeg"] = r.negDisabled

    # 独立固定重绘阶段的默认值，避免一轴改变另一阶段配置。
    if base.get("upCfg") is None:
        base["upCfg"] = base.get("cfg", 1.0)
    base["upSampler"] = base.get("upSampler") or base.get("sampler")
    base["upScheduler"] = base.get("upScheduler") or base.get("scheduler")
    source_seed = (source or src or {}).get("seed")
    base_seed = r.seed if r.seed is not None else source_seed
    if base_seed is None:
        base_seed = random.randrange(0, 2_000_000_000)
    lib, nt = lora_lib(), notes()
    base_loras = source["loras"] if source else core.resolve_loras(base, base_seed, int((src or {}).get("idx") or 0), lib, nt)
    blocked = set(base.get("loraDisabled") or []) | set(base.get("loraExclude") or [])
    if any(axis.key == "loraWeight" and axis.lora in blocked for axis in (r.axisX, r.axisY)):
        raise HTTPException(400, "实验轴指定的 LoRA 已被排除或禁用")

    plan_cells = []
    plan_snapshots = []
    for yi, vy in enumerate(r.axisY.values):
        for xi, vx in enumerate(r.axisX.values):
            eff = dict(base)
            loras = [dict(item) for item in base_loras]
            seed, cell_ratio = base_seed, ratio
            for ax, value in ((r.axisX, vx), (r.axisY, vy)):
                key = ax.key
                if key == "fixed":
                    continue
                if key == "loraToggle":
                    if value == "关闭":
                        loras = [item for item in loras if item["name"] != ax.lora]
                elif key == "loraWeight":
                    loras = _apply_lora_weight(loras, ax.lora or "", float(value))
                elif key == "ratio":
                    cell_ratio = str(value)
                    eff.update(outW=0, outH=0)
                elif key == "seed":
                    seed = int(float(value))
                elif key == "steps":
                    eff[key] = int(float(value))
                elif key in ("cfg", "upDen"):
                    eff[key] = float(value)
                else:
                    eff[key] = str(value)
            eff.update(loraMode="fixed", loraFixed=loras, ratio=cell_ratio,
                       importLoraPresetId=0, importLoraPresetName="")
            if source:
                eff.update(loraExclude=[], loraDisabled=[], derived_from_image=r.imageId)
            if single:
                tag = ("on" if vx == "开启" else "off") if toggle else _vtag(vx)
                name = f"MX_{r.axisX.key}_{xi + 1}_{tag}"
            else:
                name = f"MX_{r.axisX.key}{_vtag(vx)}_x_{r.axisY.key}{_vtag(vy)}"[:60]
            try:
                # 提示词展开使用同一个种子，即使实验轴本身是采样 Seed。
                snap, _ = core.freeze_plan({"name": name, "prompt": prompt, "neg": neg, "seed": base_seed,
                                            "ratio": cell_ratio}, eff, lib, nt)
            except (TypeError, ValueError) as exc:
                raise HTTPException(400, f"第 {yi + 1} 行第 {xi + 1} 列：{exc}") from exc
            if single and source:
                # 保留原图的精确权重、实际尺寸和展开文本，避免重新取词、舍入或改变触发词。
                snap["loras"] = loras
                if r.axisX.key != "ratio":
                    for key in ("bw", "bh", "stage2w", "stage2h", "fw", "fh", "ratio"):
                        if source.get(key):
                            snap[key] = source[key]
            if source and (single or not any(axis.key == "loraWeight" for axis in (r.axisX, r.axisY))):
                snap["finalPrompt"] = source.get("finalPrompt") or snap["finalPrompt"]
                snap["injectedTriggers"] = source.get("injectedTriggers", snap["injectedTriggers"])
            if source and r.negDisabled is None and not snap.get("disableNeg"):
                final_neg = source.get("finalNegative", source.get("negative", snap["finalNegative"]))
                snap.update(finalNegative=final_neg, negative=final_neg)
            snap.update(seed=seed, matrix=True)
            snap["workflow"] = core.build_workflow(snap, snap["finalPrompt"], snap["finalNegative"], seed,
                                                   snap["bw"], snap["bh"], snap["stage2w"], snap["stage2h"],
                                                   snap["loras"], f"studio/{name}")
            plan_cells.append({"x": xi, "y": yi, "vx": vx, "vy": vy, "seed": seed,
                               "w": snap["fw"], "h": snap["fh"]})
            plan_snapshots.append((name, snap))

    plan_hash = hashlib.sha256(json.dumps([{k: v for k, v in snap.items() if k != "frozen_at"}
                                           for _, snap in plan_snapshots], sort_keys=True).encode()).hexdigest()
    first = plan_snapshots[0][1]
    summary = {"planHash": plan_hash, "cols": len(r.axisX.values), "rows": len(r.axisY.values),
               "count": len(plan_cells), "seed": base_seed, "baseLoras": base_loras,
               "base": {k: base.get(k) for k in ("unet", "clip", "vae", "cfg", "steps", "sampler", "scheduler", "upMode", "up", "upDen", "upCfg")},
               "baseSize": [first["fw"], first["fh"]], "negativeDisabled": bool(first.get("disableNeg"))}
    if r.dryRun:
        return ok(**summary, cells=plan_cells)
    if r.expectedPlan and r.expectedPlan != plan_hash:
        raise HTTPException(409, "基础配置已变化，请重新预览后再创建矩阵")

    cells = plan_cells
    # 在同一事务内分配序号、写入单元格和矩阵记录。
    try:
        with DB.lock, DB.conn() as c:
            idx0 = c.execute("SELECT COALESCE(MAX(idx),-1) FROM tasks WHERE batch_id=?", (r.batch,)).fetchone()[0] + 1
            for offset, ((name, snap), cell) in enumerate(zip(plan_snapshots, cells)):
                idx = idx0 + offset
                cfg_hash = core.output_identity(core.sha(json.dumps(snap["workflow"], sort_keys=True)), snap)
                cur = c.execute(
                    "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,snapshot,cfg_hash,created_at)"
                    " VALUES(?,?,?,?,?,?,?,'pending',?,?,?)",
                    (r.batch, idx, name, snap["rawPrompt"], snap["rawNegative"], snap["ratio"], snap["seed"],
                     json.dumps(snap, ensure_ascii=False), cfg_hash, now()))
                cell.update(task=cur.lastrowid, idx=idx)
            matrix_id = c.execute(
                "INSERT INTO matrices(batch_id,axis_x,axis_y,cells,created_at) VALUES(?,?,?,?,?)",
                (r.batch, json.dumps(r.axisX.model_dump(), ensure_ascii=False),
                 json.dumps(r.axisY.model_dump(), ensure_ascii=False),
                 json.dumps(cells, ensure_ascii=False), core.now())).lastrowid
            c.execute("UPDATE batches SET updated_at=? WHERE id=?", (core.now(), r.batch))
    except Exception as e:
        raise HTTPException(500, f"矩阵创建失败，已回滚：{e}")

    return ok(id=matrix_id, cells=cells, **summary)


@app.get("/api/matrix/latest")
def matrix_latest(batch: int = 0):
    row = DB.q("SELECT * FROM matrices WHERE batch_id=? ORDER BY id DESC LIMIT 1", (batch,), one=True)
    if not row:
        return {"items": None}
    return {"items": {"id": row["id"], "axisX": json.loads(row["axis_x"]), "axisY": json.loads(row["axis_y"]),
                      "cells": json.loads(row["cells"]), "created_at": row["created_at"]}}


def _matrix_scope(batch: int, matrix_id: int) -> list[int]:
    row = DB.q("SELECT cells FROM matrices WHERE id=? AND batch_id=?", (matrix_id, batch), one=True)
    if not row:
        raise HTTPException(404, "当前批次中没有该矩阵")
    return [cell["task"] for cell in json.loads(row["cells"])]


@app.get("/api/matrix/state")
def matrix_state(batch: int, id: int):
    ids = _matrix_scope(batch, id)
    if not ids:
        return {"tasks": [], "images": []}
    marks = ",".join("?" * len(ids))
    tasks = DB.q(f"SELECT id,status FROM tasks WHERE batch_id=? AND id IN ({marks})", (batch, *ids))
    images = DB.q(f"SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id "
                  f"WHERE i.batch_id=? AND i.task_id IN ({marks}) ORDER BY i.id DESC", (batch, *ids))
    return {"tasks": tasks, "images": images}


@app.post("/api/matrix/execute")
def matrix_execute(r: IdReq):
    batch = int(r.batch or 0)
    with SCH.lock:
        ids = _matrix_scope(batch, r.id)
        if not ids:
            return {"ok": False, "error": "矩阵没有可生成的任务"}
        marks = ",".join("?" * len(ids))
        rows = DB.q(f"SELECT id FROM tasks WHERE batch_id=? AND id IN ({marks}) "
                    "AND status='pending' AND snapshot IS NOT NULL", (batch, *ids))
        if not rows:
            return {"ok": False, "error": "矩阵没有可生成的任务"}
        if SCH.thread and SCH.thread.is_alive():
            return {"ok": False, "error": "生成队列正在使用，请在队列空闲后开始矩阵生成"}
        result = SCH.run_batch(batch, [row["id"] for row in rows], kind="matrix")
        return {**result, "count": len(rows) if result.get("ok") else 0}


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


def _read_lora_presets(connection):
    row = connection.execute("SELECT value FROM settings WHERE key='loraPresets'").fetchone()
    if row is None:
        return []
    return json.loads(row["value"]) or []


def _write_lora_presets(connection, presets):
    connection.execute("INSERT INTO settings(key,value) VALUES('loraPresets',?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(presets, ensure_ascii=False),))


@app.get("/api/lora/presets")
def lora_presets_list():
    return {"items": DB.get_settings().get("loraPresets") or []}


class LoraPresetSampleReq(BaseModel):
    id: int = Field(gt=0)
    imageId: int = Field(gt=0)


@app.post("/api/lora/presets/sample")
def lora_presets_sample(p: LoraPresetSampleReq):
    """把作品画廊里的一张作品设为 LoRA 组样图（imageId 引用作品，不复制文件）。"""
    im = DB.q("SELECT id, path FROM images WHERE id=?", (p.imageId,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    if not im.get("path") or not os.path.isfile(im["path"]):
        raise HTTPException(404, "作品文件不存在")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        presets = _read_lora_presets(c)
        entry = next((item for item in presets if int(item.get("id") or 0) == int(p.id)), None)
        if entry is None:
            raise HTTPException(404, "找不到这个 LoRA 组")
        entry["imageId"] = int(p.imageId)
        entry.pop("cover", None)
        _write_lora_presets(c, presets)
    return ok(preset=entry)

@app.post("/api/lora/presets")
def lora_presets_save(p: dict):
    """存一组 LoRA：可直接给 items，也可从某张作品/任务的实际挂载里提取。"""
    items = p.get("items")
    image_id = int(p.get("imageId") or 0)
    image = DB.q("SELECT snapshot, loras FROM images WHERE id=?", (image_id,), one=True) if image_id else None
    if image_id and image is None:
        raise HTTPException(404, "来源作品不存在")
    if not items:
        task_id = int(p.get("taskId") or 0)
        row = image
        if not image_id and task_id:
            row = DB.q("SELECT snapshot FROM tasks WHERE id=?", (task_id,), one=True)
        if row:
            try:
                snap = json.loads(row.get("snapshot") or "{}")
                items = snap.get("loras")
            except Exception:
                items = None
            if not items and row.get("loras"):
                try:
                    items = json.loads(row["loras"])
                except Exception:
                    items = None
    clean = []
    for x in items or []:
        name = str((x or {}).get("name") or "").strip()
        if not name:
            continue
        clean.append({"name": name,
                      "weight": float((x or {}).get("weight") if (x or {}).get("weight") is not None else 1),
                      "clipWeight": float((x or {}).get("clipWeight") or 0)})
    if not clean:
        raise HTTPException(400, "这组里没有可用的 LoRA")
    name = str(p.get("name") or "").strip() or time.strftime("LoRA 组 %m-%d %H:%M")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        presets = _read_lora_presets(c)
        pid = max(time.time_ns() // 1_000_000, max((int(x["id"]) for x in presets), default=0) + 1)
        entry = {"id": pid, "name": name, "items": clean, "created_at": now()}
        if image_id:
            entry["imageId"] = image_id
        presets.append(entry)
        _write_lora_presets(c, presets[-60:])
    return {"ok": True, "preset": entry}


@app.post("/api/lora/presets/rename")
def lora_presets_rename(p: dict):
    pid = int(p.get("id") or 0)
    name = str(p.get("name") or "").strip()
    if not 1 <= len(name) <= 120:
        raise HTTPException(422, "组名须为 1–120 个字符")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        presets = _read_lora_presets(c)
        entry = next((x for x in presets if int(x.get("id") or 0) == pid), None)
        if entry is None:
            raise HTTPException(404, "找不到这个 LoRA 组")
        if not entry.get("imageId"):
            source = re.fullmatch(r"作品(\d+) LoRA组合", entry.get("name") or "")
            if source:
                entry["imageId"] = int(source[1])
        entry["name"] = name
        _write_lora_presets(c, presets)
    return ok(preset=entry)


class LoraPresetMemberEdit(BaseModel):
    name: str
    weight: float = Field(ge=0, le=3, allow_inf_nan=False)
    clipWeight: float = Field(default=0, ge=-1, le=3, allow_inf_nan=False)


class LoraPresetEdit(BaseModel):
    id: int = Field(gt=0)
    name: str | None = None
    items: list[LoraPresetMemberEdit] = Field(min_length=1)


@app.post("/api/lora/presets/update")
def lora_presets_update(p: LoraPresetEdit):
    items = [{**item.model_dump(), "name": item.name.strip()} for item in p.items]
    names = {item["name"] for item in items}
    if "" in names or len(names) != len(items):
        raise HTTPException(422, "每一项都需要选择不同的 LoRA")
    name = None
    if p.name is not None:
        name = p.name.strip()
        if not 1 <= len(name) <= 120:
            raise HTTPException(422, "组名须为 1–120 个字符")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        presets = _read_lora_presets(c)
        entry = next((item for item in presets if item.get("id") == p.id), None)
        if entry is None:
            raise HTTPException(404, "找不到这个 LoRA 组")
        if name is not None:
            if not entry.get("imageId"):
                source = re.fullmatch(r"作品(\d+) LoRA组合", entry.get("name") or "")
                if source:
                    entry["imageId"] = int(source[1])
            entry["name"] = name
        entry["items"] = items
        _write_lora_presets(c, presets)
    return ok(preset=entry)


@app.post("/api/lora/presets/remove")
def lora_presets_remove(p: dict):
    pid = int(p.get("id") or 0)
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        presets = [x for x in _read_lora_presets(c) if int(x.get("id") or 0) != pid]
        _write_lora_presets(c, presets)
    return {"ok": True, "removed": pid}


@app.post("/api/lora/presets/apply")
def lora_presets_apply(p: dict):
    """应用一组 LoRA：写入 loraFixed 并切到固定挂载，按指定层（批次/全局）。"""
    pid = int(p.get("id") or 0)
    preset = next((x for x in (DB.get_settings().get("loraPresets") or [])
                   if int(x.get("id") or 0) == pid), None)
    if not preset:
        raise HTTPException(404, "找不到这个 LoRA 组")
    scope = p.get("scope") if p.get("scope") in ("global", "batch") else "batch"
    bid = int(p.get("batch") or 0)
    items = [{**x, "on": True} for x in preset.get("items") or []]
    set_param({"key": "loraFixed", "value": items, "scope": scope, "batch": bid})
    set_param({"key": "loraMode", "value": "fixed", "scope": scope, "batch": bid})
    return {"ok": True, "applied": len(items), "scope": scope, "batch": bid}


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


def _png_settings(meta, warn):
    if meta.get("unet") in core.UPSCALE_MODELS:
        warn.append("这张图片仅做了模型放大，请从源作品复用文生图参数")
        return {}
    keys = ["unet", "clip", "vae", "steps", "cfg", "sampler", "scheduler", "up", "upSteps", "upDen", "pxScale"]
    patch = {k: meta[k] for k in keys if k in meta}
    if meta.get("upMode") in core.UPSCALE_ENGINES:
        patch.update(upMode=meta["upMode"], upPasses=2)
        if meta["upMode"] == "seedvr2":
            patch.update(_seedvr_values(meta, legacy=True))
        patch.pop("upSteps", None)
        patch.pop("upDen", None)
    if meta.get("loras"):
        patch.update(loraMode="fixed", loraFixed=meta["loras"])
    return patch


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
    patch = _png_settings(meta, warn)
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
        if hit in core.UPSCALE_MODELS:
            warn.append("这张图片仅做了模型放大，请从源作品复用文生图参数")
        elif hit:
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
    patch = _png_settings(meta, warn)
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


def _work_references(c, rows):
    paths = {r.get(k) for r in rows for k in ("path", "thumb")} - {None, ""}
    paths.update(filter(None, (studio_files.variant(r) for r in rows)))
    # 原图和缩略图共用同一文件时，每条作品只算一次引用。
    return dict(c.execute(
        "WITH affected(path) AS (SELECT value FROM json_each(?))"
        " SELECT path, COUNT(*) FROM (SELECT id, path FROM images WHERE path IN (SELECT path FROM affected)"
        " UNION SELECT id, thumb FROM images WHERE thumb IN (SELECT path FROM affected)) GROUP BY path",
        (json.dumps(list(paths)),),
    ))


def _move_work_file_to_trash(image_id, key, src, roots=None):
    fp = _safe(src, roots=roots)
    os.makedirs(TRASH_DIR, exist_ok=True)
    dst = os.path.join(TRASH_DIR, f"{time.time_ns()}_{image_id}_{key}_{os.path.basename(fp)}")
    shutil.move(fp, dst)
    return dst


def _work_trash_record(work, moved, group_id):
    # 不改历史表结构。只在文件映射里附上操作编号，作品快照保持原样。
    return (work["id"], json.dumps(work, ensure_ascii=False, default=str), work.get("path"),
            json.dumps({**moved, "_group": group_id}, ensure_ascii=False), now())


_INSERT_WORK_TRASH = "INSERT INTO image_trash(image_id,payload,orig_path,trash_path,deleted_at) VALUES(?,?,?,?,?)"


@app.post("/api/image/delete")
def image_delete(p: dict):
    """mode=trash（默认，可恢复）/ record（只删记录，保留文件）/ purge（永久删除）。

    保存中的作品拒绝删除；多记录共用同一文件时不会误删。
    """
    ids = list(dict.fromkeys(int(x) for x in (p.get("ids") or [])))
    mode = p.get("mode") or "trash"
    batch = int(p.get("batch") or 0)
    if mode not in {"trash", "record", "purge"}:
        raise HTTPException(400, "未知的作品删除方式")
    if not ids:
        raise HTTPException(400, "未选择作品")
    roots = _allowed_file_roots() if mode != "record" else None
    group_id = secrets.token_hex(16)
    failed, moves, trash_ids = [], [], []
    try:
        with DB.lock, DB.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = [dict(r) for r in c.execute(
                "SELECT i.*, t.status AS tstatus FROM images i LEFT JOIN tasks t ON t.id=i.task_id "
                "WHERE i.id IN (SELECT value FROM json_each(?)) ORDER BY i.id", (json.dumps(ids),))]
            if batch and any(r["batch_id"] != batch for r in rows):
                raise HTTPException(409, "所选作品包含其他批次，未执行删除")
            saving = [r["id"] for r in rows if r.pop("tstatus") == "saving"]
            if saving:
                raise HTTPException(409, f"有 {len(saving)} 张作品正在保存，暂不能删除")
            refs = _work_references(c, rows) if roots is not None else {}
            for r in rows:
                if mode == "trash":
                    failure = _trash_work(c, r, roots, refs, moves, group_id, trash_ids)
                    if failure:
                        failed.append(failure)
                    continue
                if mode == "purge":
                    paths = {r.get("path"), r.get("thumb")} - {None, ""}
                    sharp = studio_files.variant(r)
                    if sharp and refs.get(r.get("path")) == 1 and not refs.get(sharp) and not os.path.islink(sharp):
                        paths.add(sharp)
                        refs[sharp] = 1
                    try:
                        for src in paths:
                            if refs[src] == 1 and os.path.isfile(src):
                                os.remove(_safe(src, roots=roots))
                    except Exception as e:
                        failed.append({"id": r["id"], "file": src, "error": str(e)})
                        continue
                    for src in paths:
                        refs[src] -= 1
                c.execute("DELETE FROM images WHERE id=?", (r["id"],))
            if batch:
                c.execute("UPDATE batches SET updated_at=? WHERE id=?", (now(), batch))
    except Exception:
        _undo_batch_trash_moves(moves)
        raise
    removed = len(rows) - len(failed)
    return ok(deleted=removed, trashed=len(trash_ids), purged=removed if mode == "purge" else 0,
              trashIds=trash_ids, failed=failed)


@app.get("/api/trash")
def trash_list():
    rows = DB.q("SELECT id, image_id, orig_path, trash_path, deleted_at, "
                "CASE WHEN json_valid(trash_path) THEN json_extract(trash_path, '$._group') END AS group_id "
                "FROM image_trash ORDER BY id DESC LIMIT 200")
    # 「撤销上一次」可跨批次、跨分页。旧记录没有分组标记，逐条恢复。
    if rows:
        latest = rows[0]
        group = latest["group_id"]
        latest["group_ids"] = [r["id"] for r in DB.q(
            "SELECT id FROM image_trash WHERE CASE WHEN json_valid(trash_path) "
            "THEN json_extract(trash_path, '$._group') END=? ORDER BY id", (group,)
        )] if group else [latest["id"]]
    return {"items": rows}


def _restore_file(source, original):
    """独占创建目标，直到数据库提交成功都保留回收站内的原件。"""
    os.makedirs(os.path.dirname(original), exist_ok=True)
    stem, ext = os.path.splitext(original)
    for i in range(10000):
        dst = original if not i else f"{stem}_restored_{i}{ext}"
        try:
            try:
                os.link(source, dst)
            except FileExistsError:
                continue
            except OSError:
                # 不同磁盘或文件系统不支持硬链接时仍使用独占创建。
                with open(source, "rb") as src, open(dst, "xb") as out:
                    try:
                        shutil.copyfileobj(src, out)
                        out.flush()
                    except Exception:
                        out.close()
                        os.remove(dst)
                        raise
            return dst
        except FileExistsError:
            continue
    raise OSError(f"同名文件过多，无法恢复：{original}")


def _restore_work(c, tid, roots, created, restored_paths):
    row = c.execute("SELECT * FROM image_trash WHERE id=?", (tid,)).fetchone()
    if not row:
        raise ValueError("回收站条目已恢复或不存在")
    payload = json.loads(row["payload"])
    moved = json.loads(row["trash_path"] or "{}")
    if payload.get("id") != row["image_id"] or not payload.get("path"):
        raise ValueError("回收站记录缺少有效的作品信息")
    # 某些旧记录原图和缩略图指向同一文件，另有多条作品共用一个文件。
    sources = {payload[k]: moved[k] for k in ("path", "thumb") if moved.get(k)}
    paths = dict.fromkeys(payload[k] for k in ("path", "thumb") if payload.get(k))
    rebuild = False
    for original in paths:
        dst = _safe(original, must_exist=False, roots=roots)
        if original in sources:
            src = _safe(sources[original], must_exist=False, roots=[os.path.realpath(TRASH_DIR)])
            if not os.path.isfile(src):
                raise FileNotFoundError(f"回收站缺少文件：{original}")
            sources[original] = src
            paths[original] = dst
        else:
            paths[original] = restored_paths.get(original, dst)
            if not os.path.isfile(paths[original]):
                if original == payload.get("thumb") and original != payload["path"]:
                    rebuild = True
                    continue
                raise FileNotFoundError(f"共享文件不存在：{original}")
    for original, source in sources.items():
        paths[original] = _restore_file(source, paths[original])
        created.append(paths[original])
    for key in ("path", "thumb"):
        if payload.get(key):
            payload[key] = paths[payload[key]]
    if rebuild:
        try:
            payload["thumb"] = studio_files.make_thumb(payload["path"])
            created.append(payload["thumb"])
        except (ValueError, OSError):
            payload["thumb"] = ""
    if moved.get("sharp"):
        source = _safe(moved["sharp"], roots=[os.path.realpath(TRASH_DIR)])
        target = _safe(os.path.splitext(payload["path"])[0] + "_sharp.png", must_exist=False, roots=roots)
        if os.path.lexists(target):
            raise FileExistsError("锐化副本名称冲突，已保留回收站条目")
        saved = _restore_file(source, target)
        created.append(saved)
        if saved != target:
            raise FileExistsError("锐化副本还原期间发生重名")
        sources["sharp"] = source
        snap = json.loads(payload["snapshot"])
        snap["sharpenVariant"] = os.path.basename(saved)
        payload["snapshot"] = json.dumps(snap, ensure_ascii=False)
    cols = [r["name"] for r in c.execute("PRAGMA table_info(images)") if r["name"] in payload]
    c.execute(f"INSERT INTO images({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
              tuple(payload[k] for k in cols))
    if payload["path"] != row["orig_path"]:
        c.execute("UPDATE tasks SET out_path=? WHERE id=? AND out_path=?",
                  (payload["path"], payload.get("task_id"), row["orig_path"]))
    c.execute("DELETE FROM image_trash WHERE id=?", (tid,))
    return paths, sources


@app.post("/api/image/restore")
def image_restore(p: dict):
    """从回收站恢复：文件移回原位并重建作品记录（星级/收藏/快照随 payload）。"""
    # 共享时，最后一条删除的记录携带实体文件，需先还原。
    tids = sorted({int(x) for x in (p.get("ids") or [])}, reverse=True)
    if not tids:
        raise HTTPException(400, "未选择回收站条目")
    roots = _allowed_file_roots()
    done, failed, renamed, restored_paths = [], [], 0, {}
    for tid in tids:
        created = []
        try:
            with DB.lock, DB.conn() as c:
                c.execute("BEGIN IMMEDIATE")
                paths, sources = _restore_work(c, tid, roots, created, restored_paths)
        except Exception as e:
            detail = str(e.detail) if isinstance(e, HTTPException) else str(e)
            for path in created:
                try:
                    os.remove(path)
                except OSError as exc:
                    detail += f"。临时文件清理失败：{exc}"
            failed.append({"trash": tid, "error": detail})
            continue
        restored_paths.update(paths)
        renamed += int(any(dst != original for original, dst in paths.items()))
        done.append(tid)
        for source in set(sources.values()):
            try:
                os.remove(source)
            except OSError as e:
                print("[trash] 作品已恢复，清理副本失败", e, flush=True)
    return ok(ok=not failed, restored=len(done), restoredIds=done, renamed=renamed, failed=failed)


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
    snap = effective_snapshot(snap)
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

    # 纯图片放大无需提示词，ImageSR 也没有步骤、采样器和种子。
    expected = {"unet": snap.get("unet")}
    mode = (snap.get("hires") or {}).get("scaleMode")
    if mode != "kandinsky":
        expected.update(steps=snap.get("steps"), sampler=snap.get("sampler"), seed=im.get("seed"))
    if mode not in core.UPSCALE_ENGINES:
        expected["final_prompt"] = final_prompt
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
            "finalNegative": _final_negative(snap, file_meta.get("negative") or im.get("neg")),
        },
        "params": {
            "unet": snap.get("unet"), "clip": snap.get("clip"), "vae": snap.get("vae"),
            "steps": snap.get("steps"), "cfg": snap.get("cfg"), "denoise": snap.get("denoise"),
            "sampler": snap.get("sampler"), "scheduler": snap.get("scheduler"),
            "up": snap.get("up"), "upMode": snap.get("upMode"), "upPasses": snap.get("upPasses"),
            "upSteps": snap.get("upSteps"), "upDen": snap.get("upDen"),
            "upCfg": snap.get("upCfg"), "upSampler": snap.get("upSampler"), "upScheduler": snap.get("upScheduler"),
            **core.upscale_metadata(snap),
            "pxScale": snap.get("pxScale"), "bw": snap.get("bw"), "bh": snap.get("bh"),
            "fw": snap.get("fw"), "fh": snap.get("fh"), "ratio": snap.get("ratio"),
            "vramPolicy": snap.get("vramPolicy"),
        },
        "loras": snap.get("loras") or file_meta.get("loras") or [],
        "workflow": snap.get("workflow") or {},
        "samplingStages": sampling_stages(snap.get("workflow")),
        "sourceImageId": snap.get("derived_from_image") or created_from.get("sourceImageId"),
        "hires": snap.get("hires"), "inpaint": snap.get("inpaint"), "refine": snap.get("refine"),
        "img2img": snap.get("img2img"),
        "created_from": created_from,
        "disableNeg": bool(snap.get("disableNeg")),
        "stripMetadata": snap.get("stripMetadata") is True,
        "meta_ok": im.get("meta_ok"),
        "file_meta": _fm,
        "snapshot_source": snap_src,
        "missing": sorted(k for k, v in expected.items() if v in (None, "") or (v == 0 and k != "seed")),
    }
    return detail


@app.get("/api/image/snapshot")
def image_snapshot(id: int):
    """按需取单张完整快照：工作台 compact 轮询后，复用参数时再补这一张。"""
    row = DB.q("SELECT i.snapshot, t.snapshot AS task_snapshot FROM images i "
               "LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (id,), one=True)
    if not row:
        raise HTTPException(404, "作品不存在")
    raw = row.get("snapshot") or row.get("task_snapshot")
    if not raw:
        raise HTTPException(404, "该作品没有参数快照")
    try:
        snapshot = json.loads(raw)
        if isinstance(snapshot, dict):
            resolved = effective_snapshot(snapshot)
            if resolved is not snapshot:
                raw = json.dumps(resolved, ensure_ascii=False)
    except ValueError:
        pass
    return {"snapshot": raw}


REVIEW_CATEGORIES = tuple(f"{stars}星" for stars in range(1, 6)) + ("喜欢",)
REVIEW_LOCK = threading.Lock()


def _review_dir(parent, name):
    path = os.path.join(parent, name)
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(path):
        raise OSError(f"分类目录「{name}」指向其他位置")
    return path


def _review_digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _review_copy(source, target, digest):
    """先复制到同目录的临时文件，再原子落地，任何情况下都不覆盖已有文件。"""
    if not os.path.lexists(target):
        with tempfile.NamedTemporaryFile(prefix=".studio-", suffix=".part", dir=os.path.dirname(target), delete=False) as staged:
            tmp = staged.name
        try:
            shutil.copyfile(source, tmp)
            if _review_digest(tmp) != digest:
                raise OSError("复制期间原图已变更，请重新同步")
            try:
                if os.name == "nt":         # Windows 的 rename 遇到现有目标会失败
                    os.rename(tmp, target)
                else:
                    os.link(tmp, target)
                return True
            except FileExistsError:
                pass
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    if os.path.islink(target) or not os.path.isfile(target) or _review_digest(target) != digest:
        raise OSError(f"分类中已有同名文件「{os.path.basename(target)}」，已保留")
    return False


def _review_root():
    settings_dir = DB.get_settings().get("outDir") or core.DEFAULTS["outDir"]
    return os.path.join(os.path.realpath(settings_dir), "作品分类")


def _review_source(row, root):
    source = os.path.realpath(row["path"]) if row["path"] else ""
    if not os.path.isfile(source):
        raise OSError("原图文件不存在")
    if os.path.normcase(source).startswith(os.path.normcase(root + os.sep)):
        raise OSError("原图位于分类目录内")
    digest = _review_digest(source)
    return source, _review_filename(row["id"], source, digest), digest


def _review_filename(image_id, path, digest):
    stem, ext = os.path.splitext(os.path.basename(path))
    return f"作品{image_id}_{core.safe_name(stem, 60)}_{digest[:16]}{ext}"


class ImageRenameReq(BaseModel):
    id: int = Field(gt=0, le=2**63 - 1)
    name: str = Field(min_length=1, max_length=255)
    expectedName: str | None = None


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".avif", ".gif"}


def _image_new_stem(name, ext):
    # 仅允许同目录内修改文件名；扩展名取自原图，而不是用户输入。
    if re.search(r'[\x00-\x1f<>:"/\\|?*]', name):
        raise HTTPException(422, '文件名不能包含路径、控制字符或 <>:"/\\|?*')
    stem = name.strip()
    if stem.lower().endswith(ext.lower()):
        stem = stem[:-len(ext)]
    elif os.path.splitext(stem)[1].lower() in _IMAGE_EXTENSIONS:
        raise HTTPException(422, f"文件格式不能通过改名转换，请保留 {ext} 扩展名")
    if not stem or stem.startswith(".") or stem.endswith((".", " ")):
        raise HTTPException(422, "请输入有效的文件名，开头和结尾不能是点")
    if re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]", stem.split(".")[0].rstrip(), re.I):
        raise HTTPException(422, "这是系统保留名称，请换一个文件名")
    if len((stem + ext).encode("utf-16-le")) > 510:
        raise HTTPException(422, "文件名过长，请缩短后重试")
    return stem


def _move_image_part(src, dst):
    """同目录移动，不允许覆盖。回滚也使用相同的防覆盖规则。"""
    if os.name == "nt":
        os.rename(src, dst)
    else:
        os.link(src, dst)
        try:
            os.unlink(src)
        except OSError:
            os.unlink(dst)
            raise


def _image_rename_plan(row, stem, roots, review_root):
    path, thumb = row["path"], row["thumb"]
    old_stem, ext = os.path.splitext(os.path.basename(path))
    new_path = os.path.join(os.path.dirname(path), stem + ext)
    changes = [(path, new_path)]
    sharp = studio_files.variant(row)
    if sharp and os.path.lexists(sharp):
        changes.append((sharp, os.path.splitext(new_path)[0] + "_sharp.png"))
    if thumb and os.path.normcase(thumb) == os.path.normcase(path):
        thumb = new_path
    elif thumb and os.path.splitext(os.path.basename(thumb))[0] == old_stem:
        # 小图与所有已生成的高清缓存一起移动，避免旧缓存被另一张同名作品复用。
        new_thumb = os.path.join(os.path.dirname(thumb), stem + os.path.splitext(thumb)[1])
        for sub in ("", *(f"lg{s}" for s in THUMB_STEPS if s > 640)):
            folder = os.path.join(os.path.dirname(thumb), sub)
            src = os.path.join(folder, os.path.basename(thumb))
            dst = os.path.join(folder, os.path.basename(new_thumb))
            if os.path.lexists(src):
                changes.append((src, dst))
            elif os.path.lexists(dst):
                raise HTTPException(409, "目标缩略图已存在，请换一个名称")
        thumb = new_thumb

    if os.path.isdir(review_root):
        _review_dir(os.path.dirname(review_root), os.path.basename(review_root))
        _, old, digest = _review_source(row, review_root)
        new = _review_filename(row["id"], new_path, digest)
        if old != new:
            for category in REVIEW_CATEGORIES:
                folder = _review_dir(review_root, category)
                src = os.path.join(folder, old)
                if not os.path.lexists(src):
                    continue
                if os.path.islink(src) or not os.path.isfile(src) or _review_digest(src) != digest:
                    raise HTTPException(409, f"「{category}」里的副本已被修改，已保留原状")
                changes.append((src, os.path.join(folder, new)))
    for src, dst in changes:
        _safe(src, roots=roots)
        if os.path.islink(src) or not os.path.isfile(src):
            raise HTTPException(409, "作品或副本不是普通文件")
        if os.path.lexists(dst) and not (os.path.normcase(src) == os.path.normcase(dst)
                                         and not os.path.islink(dst) and os.path.samefile(src, dst)):
            raise HTTPException(409, f"已存在同名文件「{os.path.basename(dst)}」，请换一个名称")
        _safe(dst, must_exist=False, roots=roots)
    return new_path, thumb, changes


@app.post("/api/image/rename")
def image_rename(r: ImageRenameReq):
    """只改选中作品的磁盘文件与路径引用，不改任务名、原图内容或生成快照。"""
    with REVIEW_LOCK:
        roots, review_root = _allowed_file_roots(), _review_root()
        moved = []
        with DB.lock:
            try:
                with DB.conn() as c:
                    c.execute("BEGIN IMMEDIATE")
                    row = c.execute("SELECT i.id,i.task_id,i.path,i.thumb,i.snapshot,t.status,t.out_path "
                                    "FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (r.id,)).fetchone()
                    if not row or not row["path"]:
                        raise HTTPException(404, "作品没有可用的原图")
                    if row["status"] == "saving":
                        raise HTTPException(409, "正在保存，稍后再改名")
                    old = row["path"]
                    _safe(old, roots=roots)
                    if os.path.islink(old) or not os.path.isfile(old):
                        raise HTTPException(409, "原图不是普通文件")
                    filename = os.path.basename(old)
                    if r.expectedName is not None and filename != r.expectedName:
                        raise HTTPException(409, "原图已被改名，请重新选中作品再试")
                    base, ext = os.path.splitext(filename)
                    if ext.lower() not in _IMAGE_EXTENSIONS:
                        raise HTTPException(422, "只支持重命名图片文件")
                    stem = _image_new_stem(r.name, ext)
                    if stem == base:
                        return ok(image={"id": r.id, "path": old, "thumb": row["thumb"]})
                    path, thumb, changes = _image_rename_plan(row, stem, roots, review_root)
                    # 同一路径可能使用不同斜杠。不能让另一条作品或回收站中的共享引用失效。
                    paths = {os.path.normcase(os.path.abspath(p)) for pair in changes for p in pair}
                    for other in c.execute("SELECT path,thumb FROM images WHERE id<>?", (r.id,)):
                        if any(p and os.path.normcase(os.path.abspath(p)) in paths for p in other):
                            raise HTTPException(409, "其他作品也引用了此文件或目标路径，未改名")
                    for other in c.execute(
                            "SELECT orig_path,json_extract(payload,'$.thumb') FROM image_trash "
                            "WHERE json_valid(payload) AND json_valid(trash_path) AND json_extract(trash_path,'$.path') IS NULL"):
                        if any(p and os.path.normcase(os.path.abspath(p)) in paths for p in other):
                            raise HTTPException(409, "回收站中仍有作品共享该文件，未改名")
                    for src, dst in changes:
                        _move_image_part(src, dst)
                        moved.append((src, dst))
                    c.execute("UPDATE images SET path=?,thumb=? WHERE id=?", (path, thumb, r.id))
                    sharp = studio_files.variant(row)
                    if sharp and any(src == sharp for src, _ in changes):
                        c.execute("UPDATE images SET snapshot=json_set(snapshot,'$.sharpenVariant',?) WHERE id=?",
                                  (stem + "_sharp.png", r.id))
                    if row["out_path"] and os.path.normcase(row["out_path"]) == os.path.normcase(old):
                        c.execute("UPDATE tasks SET out_path=? WHERE id=?", (path, row["task_id"]))
            except Exception as exc:
                failures = []
                for src, dst in reversed(moved):
                    try:
                        _move_image_part(dst, src)
                    except OSError as undo:
                        failures.append(f"「{os.path.basename(dst)}」未能移回：{undo}")
                if failures:
                    raise HTTPException(500, "改名失败，部分文件需手动恢复：" + "；".join(failures)) from exc
                if isinstance(exc, OSError):
                    raise HTTPException(409, f"无法改名，原文件已保留：{exc.strerror or exc}") from exc
                raise
    return ok(image={"id": r.id, "path": path, "thumb": thumb})


def _sync_review_copies(rows, *, create=False):
    root = _review_root()
    result = {"root": root, "copied": 0, "removed": 0, "failed": 0, "errors": []}
    try:
        _review_dir(os.path.dirname(root), os.path.basename(root))
        if create:
            os.makedirs(root, exist_ok=True)
    except OSError as exc:
        result.update(failed=max(1, len(rows)), errors=[exc.strerror or str(exc)])
        return result

    for row in rows:
        try:
            rating = int(row["rating"] or 0)
            wanted = {f"{rating}星"} if 1 <= rating <= 5 else set()
            if row["fav"]:
                wanted.add("喜欢")
            if not wanted and not os.path.isdir(root):
                continue
            source, name, digest = _review_source(row, root)
            for category in REVIEW_CATEGORIES:
                if category not in wanted:
                    continue
                folder = _review_dir(root, category)
                os.makedirs(folder, exist_ok=True)
                if _review_copy(source, os.path.join(folder, name), digest):
                    result["copied"] += 1
            # 只移除工作台按作品 ID 和内容指纹命名、且仍与原图逐字节一致的旧成品副本。
            for category in REVIEW_CATEGORIES:
                if category in wanted:
                    continue
                target = os.path.join(_review_dir(root, category), name)
                if not os.path.lexists(target):
                    continue
                if os.path.islink(target) or not os.path.isfile(target) or _review_digest(target) != digest:
                    raise OSError(f"旧分类「{category}」的副本已修改，已保留")
                os.unlink(target)
                result["removed"] += 1
        except OSError as exc:
            result["failed"] += 1
            if len(result["errors"]) < 5:
                result["errors"].append(f"作品 #{row['id']}：{exc.strerror or str(exc)}")
    return result


def _rate_and_sync(ids, rating=None, fav=None):
    encoded_ids = json.dumps(ids)
    with REVIEW_LOCK:
        if rating is None and fav is None:
            rows = DB.q("SELECT id,path,rating,fav FROM images WHERE id IN (SELECT value FROM json_each(?))",
                        (encoded_ids,))
            return rows, None
        with DB.lock, DB.conn() as c:
            rows = [dict(row) for row in c.execute(
                "UPDATE images SET rating=COALESCE(?,rating),fav=COALESCE(?,fav) "
                "WHERE id IN (SELECT value FROM json_each(?)) RETURNING id,path,rating,fav",
                (rating, fav, encoded_ids))]
        return rows, _sync_review_copies(rows)


@app.post("/api/images/rate")
def images_rate(p: dict):
    """批量评分 / 收藏：rating 0–5，fav true/false。"""
    ids = [int(x) for x in (p.get("ids") or [])]
    if not ids:
        raise HTTPException(400, "未选择作品")
    rating = max(0, min(5, int(p["rating"]))) if "rating" in p else None
    fav = bool(p["fav"]) if "fav" in p else None
    rows, archive = _rate_and_sync(ids, rating, fav)
    return ok(count=len(rows), archive=archive)


@app.post("/api/images/review-folders")
def review_folders():
    """把已有评分与喜欢补进分类文件夹，同步可重复执行。"""
    with REVIEW_LOCK:
        rows = DB.q("SELECT id,path,rating,fav FROM images WHERE rating BETWEEN 1 AND 5 OR fav=1 ORDER BY id")
        return ok(count=len(rows), archive=_sync_review_copies(rows, create=True))


class ReviewLocationReq(BaseModel):
    id: int
    group: Literal["rating", "fav"]


@app.post("/api/images/review-location")
def review_location(r: ReviewLocationReq):
    """定位作品当前所属分类中的原尺寸副本；旧标记缺副本时只补这一张。"""
    with REVIEW_LOCK:
        row = DB.q("SELECT id,path,rating,fav FROM images WHERE id=?", (r.id,), one=True)
        if not row:
            raise HTTPException(409, "作品已不存在")
        rating = int(row["rating"] or 0)
        if r.group == "rating" and 1 <= rating <= 5:
            category = f"{rating}星"
        elif r.group == "fav" and row["fav"]:
            category = "喜欢"
        else:
            raise HTTPException(409, "作品已不在这个分类，请刷新画廊")
        root = _review_root()
        try:
            _review_dir(os.path.dirname(root), os.path.basename(root))
            source, name, digest = _review_source(row, root)
            folder = _review_dir(root, category)
            os.makedirs(folder, exist_ok=True)
            target = os.path.join(folder, name)
            _review_copy(source, target, digest)
        except OSError as exc:
            raise HTTPException(409, f"分类副本无法定位：{exc.strerror or exc}") from exc
    return open_path({"path": folder, "selectFile": target})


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
    snap = effective_snapshot(json.loads(raw))
    if snap.get("unet") in core.UPSCALE_MODELS and "params" in parts:
        raise HTTPException(409, "这张图片仅做了模型放大，请从源作品复用文生图参数")
    keys = ["unet", "clip", "clipType", "vae", "steps", "cfg", "sampler", "scheduler", "denoise",
            "up", "upSteps", "upDen", "upCfg", "upSampler", "upScheduler", "upMax",
            "upPasses", "upPassFactor", "upPassDenoise", "upPassSteps", "upPassMax",
            "pxScale", "ratio", "outW", "outH", "injectTrigger", "sharpen", "seed"]
    patch = {k: snap[k] for k in keys if k in snap} if "params" in parts else {}
    if "params" in parts:
        if snap.get("upMode") in core.UPSCALE_ENGINES:
            # 图片放大的参数只用于显示，不要写入常规二采的参数槽。
            for key in ("upSteps", "upDen", "upCfg", "upSampler", "upScheduler"):
                patch.pop(key, None)
            if snap["upMode"] == "seedvr2":
                patch.update(_seedvr_values(snap, legacy=True))
        # 快照里前后缀是 prefix/suffix；目标批次若挂着导入组或续采样源图，必须让位
        patch.update(upMode=snap.get("upMode") or "latent", outW=snap.get("outW") or 0,
                     outH=snap.get("outH") or 0, upPasses=snap.get("upPasses") or 2)
        patch["pre"] = snap.get("prefix", snap.get("pre", "")) or ""
        patch["post"] = snap.get("suffix", snap.get("post", "")) or ""
        patch["injectTrigger"] = bool(snap.get("injectTrigger") or snap.get("injectedTriggers"))
        patch.update(importLoraPresetId=0, importLoraPresetName="", initImage="", srcW=0, srcH=0)
        if snap.get("img2img"):
            patch["denoise"] = 1.0  # 复用到空 latent 的文生图不应沿用参考图的低降噪
    # LoRA：优先用实际抽取结果（snap['loras']），退回 loraFixed
    actual = snap.get("loras") if isinstance(snap.get("loras"), list) else snap.get("loraFixed") or []
    if "loras" in parts:
        patch.update(importLoraPresetId=0, importLoraPresetName="")
        patch["loraMode"] = "fixed" if actual else "none"
        patch["loraFixed"] = actual
        patch["loraExclude"] = snap.get("loraExclude") or []
        patch["loraDisabled"] = snap.get("loraDisabled") or []
    # 触发词：复用时带原始提示词（不含已注入的触发词），否则会二次注入；只回传不落库
    if snap.get("rawPrompt") and "prompt" in parts:
        patch["_rawPrompt"] = snap["rawPrompt"]
    stored = {k: v for k, v in patch.items() if not k.startswith("_")}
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
        data.update(stored)
        DB.x("UPDATE batches SET overrides=?, updated_at=? WHERE id=?",
             (json.dumps(data, ensure_ascii=False), now(), target_batch))
        layer = "batch"
    else:
        DB.set_settings(stored)
        layer = "global"
    return ok(applied=patch, layer=layer, batch=target_batch, parts=parts,
              prompt=(snap.get("rawPrompt") or im.get("prompt") or ""),
              negative=(snap.get("rawNegative") or im.get("neg") or ""),
              seed=snap.get("seed"))


@app.post("/api/image/upscale")
def image_upscale(p: dict):
    """从已有作品继续采样：源图放进 ComfyUI input，按目标轮次做放大重采样，产出新任务。

    目标 3/4 次指总采样轮次（原图已有 2 轮），因此实际追加 1/2 轮。
    """
    iid = int(p.get("id") or 0)
    target = int(p.get("target") or 3)
    batch = int(p.get("batch") or 0)
    if target not in (3, 4):
        raise HTTPException(400, "只支持采样到 3 次或 4 次")
    im = DB.q("SELECT * FROM images WHERE id=?", (iid,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    if not batch:
        batch = int(im.get("batch_id") or 0)
    if not DB.q("SELECT 1 FROM batches WHERE id=?", (batch,), one=True):
        raise HTTPException(404, "目标批次不存在")
    try:
        snap = json.loads(im.get("snapshot") or "{}")
    except Exception:
        snap = {}
    if not snap:
        raise HTTPException(409, "该作品没有参数快照，无法保证风格连续")
    if snap.get("unet") in core.UPSCALE_MODELS:
        raise HTTPException(409, "该作品仅做了模型放大，请从「图片放大」继续放大")
    try:
        fn = core.stage_input_image(im["path"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    overrides = {
        "initImage": fn, "srcW": int(im.get("w") or 0), "srcH": int(im.get("h") or 0),
        "upMode": "latent", "upPasses": target,
        "upPassFactor": float(p.get("factor") or snap.get("upPassFactor") or 1.35),
        "upPassDenoise": float(p.get("denoise") or snap.get("upPassDenoise") or 0.3),
        "upPassSteps": int(p.get("steps") or snap.get("upPassSteps") or 8),
        "unet": snap.get("unet") or core.DEFAULTS["unet"],
        "clip": snap.get("clip") or core.DEFAULTS["clip"],
        "clipType": snap.get("clipType") or core.DEFAULTS["clipType"],
        "vae": snap.get("vae") or core.DEFAULTS["vae"],
        "cfg": snap.get("cfg") if snap.get("cfg") is not None else 1.0,
        "sampler": snap.get("upSampler") or snap.get("sampler") or "euler",
        "scheduler": snap.get("upScheduler") or snap.get("scheduler") or "simple",
        "loraMode": "fixed" if snap.get("loras") else "none",
        "loraFixed": snap.get("loras") or [],
    }
    prompt = snap.get("rawPrompt") or snap.get("finalPrompt") or im.get("prompt") or ""
    neg = snap.get("rawNegative") or snap.get("negative") or im.get("neg") or ""
    name = f"{(im.get('name') or 'upscale')}_x{target}"[:60]
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        idx = (c.execute("SELECT COALESCE(MAX(idx),-1) FROM tasks WHERE batch_id=?", (batch,)).fetchone()[0] or -1) + 1
        tid = c.execute(
            "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,status,overrides,created_at)"
            " VALUES(?,?,?,?,?,?, 'pending', ?, ?)",
            (batch, idx, name, prompt, neg, core.ratio_label(int(im.get("w") or 0), int(im.get("h") or 0),
                                                             snap.get("ratio") or ""),
             json.dumps(overrides, ensure_ascii=False), now())).lastrowid
    try:
        core.freeze_batch(batch, [tid])
    except ValueError as e:
        DB.x("UPDATE tasks SET status='draft', error=? WHERE id=?", ("参数体检未通过：" + str(e), tid))
        raise HTTPException(400, str(e))
    out = {"ok": True, "task": tid, "batch": batch, "target": target}
    out.update(SCH.run_batch(batch, [tid]))
    return out


@app.post("/api/param")
def set_param(p: dict):
    """按任务、批次或全局写入参数。尺寸的宽高与比例在同一事务内保存。"""
    size_patch = "patch" in p
    k = (p.get("key") or "").strip()
    size_keys = {"outW", "outH"}
    if size_patch:
        patch = p["patch"]
        mode_keys = {"upMode", "up", "upPasses", "upPassFactor"}
        if not isinstance(patch, dict) or not size_keys <= patch.keys() <= size_keys | {"ratio"} | mode_keys:
            raise HTTPException(400, "尺寸调整须同时提交宽度和高度")
        # 收藏与普通尺寸调整共用事务，非法出图方式不能造成部分写入。
        if mode_keys.intersection(patch):
            mode = patch.get("upMode")
            if not core.valid_stage_setting("upMode", mode) or (mode == "direct" and len(mode_keys.intersection(patch)) > 1):
                raise HTTPException(400, "尺寸收藏的出图方式无效")
            if "upPasses" in patch and (type(patch["upPasses"]) is not int or patch["upPasses"] not in (2, 3, 4)):
                raise HTTPException(400, "采样轮次须为 2–4 次")
            for key, low, high in (("up", 1, 8), ("upPassFactor", 1.05, 2)):
                if key in patch and (type(patch[key]) not in (int, float) or not low <= patch[key] <= high):
                    raise HTTPException(400, f"尺寸收藏的 {key} 超出范围 {low}–{high}")
        for key in size_keys:
            value = patch[key]
            if type(value) is not int or (value != 0 and not 64 <= value <= 4096):
                raise HTTPException(400, "宽高须为 64–4096 像素，自动尺寸请使用 0")
        if "ratio" in patch and (not isinstance(patch["ratio"], str)
                                 or not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", patch["ratio"])):
            raise HTTPException(400, "宽高比例无效")
    else:
        if not k:
            raise HTTPException(400, "缺少参数名")
        if k not in core.SETTING_KEYS:
            raise HTTPException(400, f"未知参数「{k}」：当前进程可能尚未加载该设置，重启 Studio 后生效")
        if not core.valid_stage_setting(k, p.get("value")):
            if k == "stripMetadata":
                raise HTTPException(400, "配方混淆必须为开或关")
            raise HTTPException(400, f"二采参数「{k}」无效")
        patch = {k: p.get("value")}

    scope = p.get("scope") or "global"
    if scope not in ("global", "batch", "task"):
        raise HTTPException(400, f"未知作用域「{scope}」")
    bid = int(p.get("batch") or 0)
    ids = [int(x) for x in (p.get("ids") or [])]
    if scope == "task" and not ids:
        raise HTTPException(400, "任务作用域需要先勾选任务")
    if scope == "batch" and not bid:
        raise HTTPException(400, "批次作用域需要指定批次")
    encoded = [(key, json.dumps(value, ensure_ascii=False)) for key, value in patch.items()]
    json_args = [arg for key, value in encoded for arg in ("$." + key, value)]
    updates = ", ".join("?, json(?)" for _ in encoded)
    layer = "global"
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if scope == "task":
            qs = ",".join("?" * len(ids))
            c.execute(f"UPDATE tasks SET overrides=json_set(COALESCE(overrides,'{{}}'), {updates}) "
                      f"WHERE id IN ({qs})", (*json_args, *ids))
            layer = "task"
        elif scope == "batch":
            c.execute(f"UPDATE batches SET overrides=json_set(COALESCE(overrides,'{{}}'), {updates}), "
                      "updated_at=? WHERE id=?", (*json_args, now(), bid))
            layer = "batch"
        else:
            # 全局作用域只写全局默认；即使当前批次有覆盖，也不能悄悄改批次
            c.executemany("INSERT INTO settings(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", encoded)
    effective = patch if layer in ("task", "global") else core.effective_settings(bid, None)
    values = {key: effective.get(key) for key in patch}
    return {"ok": True, "layer": layer, "effective": values if size_patch else values[k]}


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


@app.get("/api/update/check")
def update_check():
    """检查 GitHub 上的最新 Release；失败时如实返回，不伪造「已是最新」。"""
    import urllib.request

    url = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"krea-studio/{APP_VERSION}",
    })

    def as_tuple(v: str) -> tuple[int, int, int]:
        out = []
        for part in str(v).lstrip("vV").split(".")[:3]:
            digits = "".join(ch for ch in part if ch.isdigit())
            out.append(int(digits) if digits else 0)
        return tuple((out + [0, 0, 0])[:3])  # type: ignore[return-value]

    data = None
    error = ""
    for opener, label in ((core.OP, "直连"), (None, "系统代理")):
        try:
            if opener is not None:
                with opener.open(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            else:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            error = ""
            break
        except Exception as exc:
            error = f"{label}：{exc}"
    if data is None:
        return {"ok": False, "current": APP_VERSION, "error": error or "无法连接 GitHub"}

    latest = str(data.get("tag_name") or "")
    assets = [{"name": a.get("name", ""), "url": a.get("browser_download_url", ""),
               "size": int(a.get("size") or 0)}
              for a in (data.get("assets") or [])]
    return {
        "ok": True,
        "current": APP_VERSION,
        "latest": latest,
        "newer": as_tuple(latest) > as_tuple(APP_VERSION),
        "url": data.get("html_url") or "",
        "notes": data.get("body") or "",
        "assets": assets,
        "checked_at": now(),
    }


@app.get("/api/config/export")
def config_export():
    return {"settings": DB.get_settings(), "exported_at": now(), "app": "krea-studio-2.0"}


@app.post("/api/config/import")
def config_import(p: dict):
    st = p.get("settings") or {}
    if not isinstance(st, dict) or not st:
        raise HTTPException(400, "配置为空")
    # 只接受当前进程认识的设置项；未知字段忽略并回报，不让旧配置把未知键写进库
    ignored = sorted(k for k in st if k not in core.SETTING_KEYS)
    accepted = {k: v for k, v in st.items() if k in core.SETTING_KEYS}
    if not accepted:
        raise HTTPException(400, "配置里没有可识别的设置项")
    bad = [k for k, v in accepted.items() if not isinstance(v, (str, int, float, bool, list, dict, type(None)))
           or not core.valid_stage_setting(k, v)]
    if bad:
        raise HTTPException(400, "配置字段类型无效：" + "、".join(sorted(bad)[:8]))
    DB.set_settings(accepted)
    return ok(applied=len(accepted), ignored=ignored)


WF_DIRS = [
    os.path.join(core.COMFY_ROOT, "user", "default", "workflows"),
    os.path.join(core.COMFY_ROOT, "workflows"),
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
        if params.get("unet") in core.UPSCALE_MODELS or params.get("vae") in core.UPSCALE_VAES:
            raise HTTPException(409, "不能将放大模型作为首采模型，请从源作品复用文生图参数")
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
        mode = params.get("upMode") or stage2.get("upMode")
        if mode in core.UPSCALE_ENGINES:
            patch.update(upMode=mode, upPasses=2)
            if mode == "seedvr2":
                patch.update(_seedvr_values({**stage2, **params}))
            if params.get("outW") and params.get("outH"):
                for key in ("outW", "outH"):
                    value = params[key]
                    if type(value) is not int or not 64 <= value <= 4096:
                        raise HTTPException(400, "图片放大输出宽高须为 64–4096 像素")
                    patch[key] = value
        up = params.get("up")
        if up is not None:
            patch["up"] = float(up)
        elif stage2 is None:
            patch["up"] = 1.0                    # 原工作流没有二阶段 → 明确关闭
        for k in ("upSteps", "upCfg", "upDen", "upSampler", "upScheduler"):
            if mode not in core.UPSCALE_ENGINES and stage2.get(k) is not None:
                if not core.valid_stage_setting(k, stage2[k]):
                    raise HTTPException(400, f"二采参数「{k}」无效")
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
                if k not in core.SETTING_KEYS:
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
    try:
        url = core.comfy_ws_url(client_id)
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(url) as up:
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

                pumps = [asyncio.create_task(down()), asyncio.create_task(up_())]
                try:
                    await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for pump in pumps:
                        pump.cancel()
                    await asyncio.gather(*pumps, return_exceptions=True)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


THUMB_STEPS = (320, 480, 640, 960, 1280, 1600)
_BIG_THUMB_LOCK = threading.Lock()


def _large_thumb(src: str, cache_dir: str, name: str, step: int) -> str:
    """按显示尺寸生成高质量缩略图并缓存；原子落盘，失败回退原缩略图。"""
    dst = os.path.join(cache_dir, name)
    if os.path.isfile(dst):
        return dst
    os.makedirs(cache_dir, exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.{time.time_ns()}.tmp"
    from hires_tiles import open_large
    with open_large(src) as im:
        im.thumbnail((step, step), Image.LANCZOS)
        im.convert("RGB").save(tmp, format="JPEG", quality=90, optimize=True, subsampling=0)
    os.replace(tmp, dst)
    return dst


@app.get("/api/thumb")
def thumb(id: int, w: int = 0):
    row = DB.q("SELECT thumb, path, w, h FROM images WHERE id=?", (id,), one=True)
    if not row:
        raise HTTPException(404, "missing")
    small = row["thumb"]
    src = row["path"]
    # 16K 方图全解码约 1 GiB。合成时已有 960px 预览，避免翻页时并行解码多个原图。
    big = max(row.get("w") or 0, row.get("h") or 0) > 4096
    cached = big and w <= 960 and small and os.path.isfile(small)
    if w > 640 and not cached and src and os.path.isfile(src):
        step = next((s for s in THUMB_STEPS if s >= w), THUMB_STEPS[-1])
        base = small if small else src
        cache_dir = os.path.join(os.path.dirname(base), "lg" + str(step))
        name = (os.path.basename(small) if small else os.path.basename(src).rsplit(".", 1)[0] + ".jpg")
        try:
            if big:
                with _BIG_THUMB_LOCK:
                    path = _large_thumb(src, cache_dir, name, step)
            else:
                path = _large_thumb(src, cache_dir, name, step)
            return FileResponse(path, headers={"Cache-Control": "max-age=86400"})
        except Exception as e:
            print("[thumb-lg]", e, flush=True)
    if not small or not os.path.isfile(small):
        raise HTTPException(404, "missing")
    return FileResponse(small, headers={"Cache-Control": "max-age=3600"})


@app.get("/api/full")
def full(id: int):
    row = DB.q("SELECT path FROM images WHERE id=?", (id,), one=True)
    if not row or not os.path.isfile(row["path"]):
        raise HTTPException(404, "missing")
    return FileResponse(row["path"], headers={"Cache-Control": "max-age=3600"})


@app.get("/api/lora/catalog")
def lora_catalog():
    return {"lib": lora_lib(), "notes": notes_with_covers()}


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
    return {"lib": lora_lib(), "notes": notes_with_covers(), "files": sorted(os.listdir(core.LORA_DIR))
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
    batch_settings = core.effective_settings(r.batch)
    fixed_w = int(batch_settings.get("outW") or 0)
    fixed_h = int(batch_settings.get("outH") or 0)
    fixed_size = min(fixed_w, fixed_h) >= 64
    batch_ratio = (core.ratio_label(fixed_w, fixed_h) if fixed_size else
                   batch_settings.get("ratio") or "2:3")
    second_pass = r.secondPass
    if second_pass is None:
        second_pass = (batch_settings.get("upMode") in core.UPSCALE_ENGINES or
                       (batch_settings.get("upMode") != "direct" and float(batch_settings.get("up") or 1) > 1))
    native_edge = round(r.nativeEdge / 8) * 8 if r.nativeEdge else None
    if r.outputEdge and native_edge and (not second_pass or native_edge >= r.outputEdge):
        raise HTTPException(422, "固定输出长边时，自定义原生尺寸需要开启二采且小于输出长边")
    rows = parse_prompts(r.text)
    for x in rows:
        if r.ratioMode not in ("source", "random"):
            x["ratio"] = r.ratioMode
        elif not x["ratio"]:
            x["ratio"] = batch_ratio
        q = ", ".join([t for t in [r.prefix.strip(), x["prompt"], r.suffix.strip()] if t])
        if r.replaceFrom:
            q = q.replace(r.replaceFrom, r.replaceTo)
        x["prompt"] = q

    def group_key(pid, items):
        # 同一组合可以有不同组名；任务用入库时的实际顺序与双权重比较。
        if not pid:
            return None
        try:
            if items:
                return tuple((item['name'], float(item['weight']), float(item.get('clipWeight') or 0))
                             for item in items if item.get('on') is not False)
        except (AttributeError, TypeError, ValueError, KeyError):
            pass
        return ('legacy', pid)

    def key_of(prompt, neg, ratio, group):
        return ((prompt or "").strip(), (neg or "").strip(), ratio or "2:3", group)

    segs = len(re.findall(r"(?m)^[=]{3,}$", r.text)) + 1 if r.text.strip() else 0
    mismatch = bool(rows) and segs != len(rows) and segs > 1
    selected = list(dict.fromkeys(r.loraPresetIds))

    def existing_tasks(c):
        # 规划可能耗时（读取模型、抽 LoRA、展开通配符），期间不占用队列的数据库写锁。
        if not c.execute("SELECT 1 FROM batches WHERE id=?", (r.batch,)).fetchone():
            raise HTTPException(404, "导入目标批次不存在，请重新选择")
        return c.execute("SELECT id,idx,prompt,neg,ratio,overrides FROM tasks WHERE batch_id=? ORDER BY id",
                         (r.batch,)).fetchall()

    with DB.lock, DB.conn() as c:
        existing = existing_tasks(c)
        presets = []
        if selected:
            available = {p["id"]: p for p in _read_lora_presets(c)}
            for pid in selected:
                preset = available.get(pid)
                if not preset or not preset.get("items"):
                    raise HTTPException(422, f"LoRA 组 #{pid} 已删除或为空，请重新选择")
                presets.append(preset)

        exist = {}
        for t in existing:
            try:
                override = json.loads(t["overrides"] or "{}") or {}
            except ValueError:
                override = {}
            key = key_of(t["prompt"], t["neg"], override.get("importLoraRatio", t["ratio"]),
                         group_key(override.get("importLoraPresetId"), override.get("loraFixed")))
            exist[key] = t["id"]

        group_keys = {p['id']: group_key(p['id'], p['items']) for p in presets}
        dup_rows, variants = [], []
        for x in rows:
            available_for_row = []
            for preset in presets or [None]:
                ratio_key = "random" if r.ratioMode == "random" else x["ratio"] or "2:3"
                key = key_of(x["prompt"], x["neg"], ratio_key, group_keys[preset['id']] if preset else None)
                if key in exist:
                    label = f'{preset["name"]} · {x["name"]}' if preset else x["name"]
                    dup_rows.append({"name": label, "task": exist[key], "prompt": x["prompt"][:80]})
                    if r.onDuplicate != "keep":
                        continue
                exist.setdefault(key, None)
                available_for_row.append((preset, ratio_key))
            variants.append((x, available_for_row))

    params = {}
    if r.cfg is not None:
        params["cfg"] = r.cfg
    if r.steps is not None:
        params["steps"] = r.steps
    if r.negAll.strip():
        params["universalNeg"] = r.negAll.strip()
    if r.secondPass is not None:
        mode = r.secondPassMode or batch_settings.get("upMode")
        if mode not in core.UPSCALE_ENGINES:
            mode = "latent"
        params.update(upMode=mode if second_pass else "direct", upPasses=2,
                      up=1.5 if second_pass else 1)
    elif not second_pass and batch_settings.get("upMode") != "direct":
        params["upMode"] = "direct"
    if native_edge or r.outputEdge:
        params.update(outW=0, outH=0)
    if native_edge:
        params["importNativeEdge"] = native_edge
    if r.outputEdge:
        params["importOutputEdge"] = r.outputEdge

    # 两次请求重放同一随机流。每个独立变体抽一次，只有跨 LoRA 组的同组对照共用。
    preview_seed = r.previewSeed or core.random_seed()
    rng = random.Random(preview_seed)
    used_seeds: set[int] = set()
    digest = hashlib.sha256()
    idx0 = max((t["idx"] for t in existing if t["idx"] is not None), default=-1) + 1
    ratios = [name for name, _ in core.RATIO_PRESETS]
    preview, batch_rows = [], []
    count = sum(len(groups) for _, groups in variants) * r.multiplicity
    lib, nt = (core.lora_lib(), core.notes()) if count else ([], {})
    batch_settings.pop("loraPresets", None)  # 不把整套预设库复制到每张图片
    idx = idx0
    for x, groups in variants:
        if not groups:
            continue
        for m in range(r.multiplicity):
            name = x["name"] if m == 0 else f'{x["name"]}_{m + 1}'
            ratio = rng.choice(ratios) if r.ratioMode == "random" else x["ratio"]
            seed = core.random_seed(used_seeds, rng=rng)
            for preset, ratio_key in groups:
                task_name = f'{preset["name"]} · {name}' if preset else name
                overrides = dict(params)
                if fixed_size and not native_edge and not r.outputEdge and ratio != batch_ratio:
                    w, h = core.size_at_long_edge(ratio, max(fixed_w, fixed_h))
                    overrides.update(outW=w, outH=h)
                if r.ratioMode == "random":
                    overrides["importLoraRatio"] = ratio_key
                if preset:
                    overrides.update(loraMode="fixed", loraFixed=[{**item, "on": True} for item in preset["items"]],
                                     importLoraPresetId=preset["id"], importLoraPresetName=preset["name"],
                                     importLoraRatio=ratio_key)
                row = {**x, "name": task_name, "ratio": ratio, "seed": seed, "idx": idx}
                idx += 1
                try:
                    snap, cfg_hash = core.freeze_plan(row, {**batch_settings, **overrides}, lib, nt)
                except ValueError as e:
                    raise HTTPException(422, f"{task_name}：{e}") from e
                graph = snap["workflow"]
                if not r.dryRun and not batch_rows:
                    _check_upscale_graph(graph)
                digest.update(json.dumps([graph, snap["finalNegative"], snap.get("stripMetadata", False)],
                                         ensure_ascii=False, sort_keys=True).encode())
                if snap.get("seedvr2"):
                    # 强度为 0 时不同校色选项对应同一节点图，预览仍须绑定已确认的设置。
                    digest.update(cfg_hash.encode())
                if len(preview) < 20:
                    stages = sampling_stages(graph)
                    warnings = list(snap["syntaxWarnings"])
                    if r.outputEdge and max(snap["fw"], snap["fh"]) != r.outputEdge:
                        warnings.append(f"二采长边 {r.outputEdge} px，沿用批次的追加采样后还会继续放大。"
                                        "仅需所选尺寸可将采样方式改为二次采样或直出。")
                    preview.append({"name": task_name, "ratio": snap["ratio"], "prompt": x["prompt"][:80],
                                    "seed": seed, "fw": snap["fw"], "fh": snap["fh"],
                                    "passes": len(stages), "upMode": snap.get("upMode"), "loras": snap["loras"],
                                    "negativeModes": [s["negativeMode"] for s in stages],
                                    "finalPrompt": snap["finalPrompt"], "finalNegative": snap["finalNegative"],
                                    "warnings": warnings})
                if not r.dryRun:
                    batch_rows.append((r.batch, row["idx"], task_name, x["prompt"], x["neg"], snap["ratio"],
                                       seed, now(), json.dumps(overrides, ensure_ascii=False) if overrides else None,
                                       snap["fw"], snap["fh"], json.dumps(snap, ensure_ascii=False), cfg_hash))
    base = {"total": len(rows), "segments": segs, "mismatch": mismatch, "duplicate": len(dup_rows),
            "duplicates": dup_rows[:20], "preview": preview,
            "previewSeed": preview_seed, "previewHash": digest.hexdigest()}
    if r.dryRun:
        return {"ok": True, **base, "wouldAdd": count}
    if r.previewHash and r.previewHash != base["previewHash"]:
        raise HTTPException(409, "工作流或待导入条目已变化，请重新解析并确认")
    if mismatch and not r.confirmMismatch:
        return JSONResponse(status_code=409, content={
            "error": "解析条数与分隔符数量不一致，请确认后再导入", "needConfirm": True, **base})
    if not batch_rows:
        return {"ok": True, "imported": False, **base, "added": 0, "tasks": [], "skippedDuplicate": len(dup_rows)}
    ids = []
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if existing_tasks(c) != existing:
            raise HTTPException(409, "导入期间批次任务已变化，请重新解析并确认")
        for row in batch_rows:
            cur = c.execute("INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,created_at,overrides,"
                            "w,h,snapshot,cfg_hash) VALUES(?,?,?,?,?,?,?, 'pending', ?,?,?,?,?,?)", row)
            ids.append(cur.lastrowid)
        c.execute("UPDATE batches SET updated_at=? WHERE id=?", (now(), r.batch))
    out = {"ok": True, "imported": True, **base, "added": len(batch_rows), "frozen": len(ids), "tasks": ids,
           "skippedDuplicate": 0 if r.onDuplicate == "keep" else len(dup_rows)}
    if r.start and ids:
        out.update(SCH.run_batch(r.batch, ids))
        out["frozen"] = len(ids)
    return out


@app.post("/api/batches")
def new_batch(p: dict):
    name = (p.get("name") or f"批次 {now()}").strip()
    return ok(id=DB.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,?,?,?)",
                      (name, now(), now())))


class AutoGroupItem(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    ids: list[int] = Field(min_length=1)


@app.post("/api/batch/organize")
def organize_batches(groups: list[AutoGroupItem]):
    """Apply an explicit reviewed plan; never infer extra rows or touch any task/file."""
    if not groups or len(groups) > 500:
        raise HTTPException(422, "请一次整理 1 至 500 个分组")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = {r["name"].casefold(): r["id"] for r in c.execute("SELECT * FROM projects")}
        picked = set()
        for group in groups:
            title = group.name.strip()
            if not title or title in ('未分组','全部批次') or existing.get(title.casefold()) == 1:
                raise HTTPException(422, "分组名为空或为保留名称")
            if len(set(group.ids)) != len(group.ids) or picked.intersection(group.ids):
                raise HTTPException(409, "同一批次不能同时归入多个组")
            picked.update(group.ids)
            if title.casefold() not in existing:
                existing[title.casefold()] = c.execute("INSERT INTO projects(name,created_at) VALUES(?,?)", (title, now())).lastrowid
            changed = c.execute("UPDATE batches SET project_id=? WHERE id IN (SELECT value FROM json_each(?))",
                                (existing[title.casefold()],json.dumps(group.ids))).rowcount
            if changed != len(group.ids):
                raise HTTPException(409, "批次已变化，请刷新后重新预览")
    return ok(count=len(picked))


class BatchGroupReq(BaseModel):
    parent: int = Field(default=0, ge=0)
    action: Literal["create", "move", "rename", "dissolve"]
    project: int = Field(default=0, ge=0)
    name: str = Field(default="", max_length=60)
    ids: list[int] = Field(default_factory=list)


@app.post("/api/batch/group")
def change_batch_group(p: BatchGroupReq):
    """沿用 projects 和 batches.project_id。分组只修改归属，不更改作品路径、任务或生成参数。"""
    name = p.name.strip()
    ids = list(dict.fromkeys(p.ids))
    project = p.project
    if p.action == "move" and not ids:
        raise HTTPException(400, "请选择要移动的批次")
    if p.action in ("rename", "dissolve") and project == 1:
        raise HTTPException(400, "未分组是保留位置，不能改名或解散")
    if p.action in ("create", "rename") and (not name or name in ("未分组", "全部批次")):
        raise HTTPException(400, "请填写有效的分组名称")
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        groups = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM projects")}
        if p.action != "create" and project not in groups:
            raise HTTPException(404, "分组不存在，请刷新批次")
        if p.action in ("create", "rename"):
            if any(n.casefold() == name.casefold() for i, n in groups.items()
                   if p.action == "create" or i != project):
                raise HTTPException(409, "已有同名分组")
        if p.action == "rename":
            c.execute("UPDATE projects SET name=? WHERE id=?", (name, project))
            return ok(project=project, count=0)
        if p.action == "dissolve":
            moved = c.execute("UPDATE batches SET project_id=1 WHERE project_id=?", (project,)).rowcount
            c.execute("UPDATE projects SET parent_id=0 WHERE parent_id=?", (project,))
            c.execute("DELETE FROM projects WHERE id=?", (project,))
            return ok(project=1, count=moved)
        if p.action == "create":
            if p.parent and (p.parent == 1 or not c.execute("SELECT 1 FROM projects WHERE id=? AND parent_id=0", (p.parent,)).fetchone()):
                raise HTTPException(409, "请选择有效的一级分组")
            project = c.execute("INSERT INTO projects(name,created_at,parent_id) VALUES(?,?,?)", (name, now(), p.parent)).lastrowid
        moved = c.execute("UPDATE batches SET project_id=? WHERE id IN (SELECT value FROM json_each(?))",
                          (project, json.dumps(ids))).rowcount
        if moved != len(ids):
            raise HTTPException(409, "部分批次不存在，本次分组未更改，请刷新批次")
        return ok(project=project, count=moved)


def _batch_delete_preview(c, ids):
    items = []
    active_params = ",".join("?" for _ in ACTIVE)
    scheduler_active = SCH.mode in ("running", "paused", "draining") and SCH.thread and SCH.thread.is_alive()
    scope = sorted(set(SCH.scope_ids or []) | SCH.appended_ids | set(SCH.switch_to or [])) if scheduler_active else []
    running_batch = SCH.running_batch if scheduler_active and SCH.scope_ids is None else 0
    retry_setting = c.execute("SELECT value FROM settings WHERE key='maxRetry'").fetchone()
    retry_limit = max(1, int(json.loads(retry_setting[0]) if retry_setting else core.DEFAULTS["maxRetry"]))
    scope_json = json.dumps(scope)
    for bid in ids:
        row = c.execute(
            "SELECT b.id, b.name,"
            " (SELECT COUNT(*) FROM tasks WHERE batch_id=b.id) tasks,"
            " (SELECT COUNT(*) FROM images WHERE batch_id=b.id) images,"
            f" (SELECT COUNT(*) FROM tasks WHERE batch_id=b.id AND status IN ({active_params})) executing,"
            " (SELECT COUNT(*) FROM tasks WHERE batch_id=b.id"
            "   AND status IN ('pending','failed','interrupted') AND COALESCE(attempts,0) < ?"
            "   AND (batch_id=? OR id IN (SELECT value FROM json_each(?)))) queued"
            " FROM batches b WHERE b.id=?", (*ACTIVE, retry_limit, running_batch, scope_json, bid),
        ).fetchone()
        if row is None:
            items.append(dict(id=bid, name=f"批次 #{bid}", tasks=0, images=0, active=0, error="批次不存在"))
            continue
        item = dict(row)
        executing, queued = item.pop("executing"), item.pop("queued")
        reasons = []
        if executing:
            reasons.append(f"{executing} 个任务正在提交、排队、运行或保存")
        if queued:
            reasons.append(f"{queued} 个任务在派发范围内等待执行或自动重试")
        item.update(active=executing + queued, error="；".join(reasons))
        items.append(item)
    return items


def _batch_delete_ids(p):
    ids = list(dict.fromkeys(int(x) for x in (p.get("ids") or [])))
    if not ids:
        raise HTTPException(400, "未指定批次")
    return ids


def _batch_delete_mode(p):
    mode = p.get("mode") or "keep"
    if mode not in ("keep", "files"):
        raise HTTPException(400, "无效的批次删除模式")
    return mode


@app.post("/api/batch/delete_preview")
def preview_delete_batches(p: dict):
    ids = _batch_delete_ids(p)
    with SCH.lock, DB.lock, DB.conn() as c:
        c.execute("BEGIN")
        items = _batch_delete_preview(c, ids)
    totals = {key: sum(item[key] for item in items) for key in ("tasks", "images", "active")}
    totals["blocked"] = sum(bool(item["error"]) for item in items)
    return ok(items=items, totals=totals)


@app.post("/api/batch/delete_bulk")
def del_batches_bulk(p: dict):
    ids, mode = _batch_delete_ids(p), _batch_delete_mode(p)
    group_id = secrets.token_hex(16)
    items = [_delete_batch(bid, mode, group_id) for bid in ids]
    return ok(items=items, deleted=[item["id"] for item in items if item["deleted"]],
              trashIds=[tid for item in items for tid in item.get("trashIds", [])],
              blocked=[{"id": item["id"], "error": item["error"]} for item in items if not item["deleted"]])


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


def _undo_batch_trash_moves(moves):
    failed = []
    for src, dst in reversed(moves):
        try:
            shutil.move(dst, src)
        except OSError as e:
            failed.append(f"无法将「{dst}」移回「{src}」：{e}")
    return failed


def _trash_work(c, work, roots, references, transaction_moves, group_id, trash_ids):
    moved = {}
    changes = []
    src = ""
    c.execute("SAVEPOINT batch_work")
    try:
        for key in ("path", "thumb"):
            src = work.get(key)
            if not src or references[src] > 1:
                continue
            fp = _safe(src, must_exist=False, roots=roots)
            try:
                mode = os.stat(fp).st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode):
                raise OSError("作品路径不是普通文件")
            dst = _move_work_file_to_trash(work["id"], key, src, roots)
            moved[key] = dst
            changes.append((fp, dst))
        sharp = studio_files.variant(work)
        if "path" in moved and sharp and not references.get(sharp) and not os.path.islink(sharp) and os.path.isfile(sharp):
            src = sharp
            moved["sharp"] = _move_work_file_to_trash(work["id"], "sharp", sharp, roots)
            changes.append((sharp, moved["sharp"]))
        src = ""
        trash_id = c.execute(_INSERT_WORK_TRASH, _work_trash_record(work, moved, group_id)).lastrowid
        c.execute("DELETE FROM images WHERE id=?", (work["id"],))
    except Exception as e:
        c.execute("ROLLBACK TO batch_work")
        detail = str(e.detail) if isinstance(e, HTTPException) else str(e)
        detail = "；".join([detail, *_undo_batch_trash_moves(changes)])
        return {"id": work["id"], "file": src or work.get("path") or "", "error": detail}
    else:
        trash_ids.append(trash_id)
        transaction_moves.extend(changes)
        for path in {work.get("path"), work.get("thumb")} - {None, ""}:
            references[path] -= 1
    finally:
        c.execute("RELEASE batch_work")
    return None


def _delete_batch(bid, mode, group_id=None):
    roots = _allowed_file_roots() if mode == "files" else None
    group_id = group_id or secrets.token_hex(16)
    moves = []
    try:
        with SCH.lock, DB.lock, DB.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            item = _batch_delete_preview(c, [bid])[0]
            item.update(deleted=False, trashed=0, deletedFiles=0, keptFiles=0, failed=[], trashIds=[])
            if item["error"]:
                return item
            if mode == "files":
                rows = [dict(r) for r in c.execute("SELECT * FROM images WHERE batch_id=? ORDER BY id", (bid,))]
                references = _work_references(c, rows)
                for row in rows:
                    failure = _trash_work(c, row, roots, references, moves, group_id, item["trashIds"])
                    if failure:
                        item["failed"].append(failure)
                    else:
                        item["trashed"] += 1
                item["deletedFiles"] = item["trashed"]
                if item["failed"]:
                    item["error"] = f'{len(item["failed"])} 张作品移入回收站失败，已保留批次、任务及失败作品'
                    return item
            else:
                c.execute("UPDATE images SET batch_id=0, src_batch_id=COALESCE(NULLIF(src_batch_id,0), ?),"
                          " src_batch_name=COALESCE(NULLIF(src_batch_name,''), ?) WHERE batch_id=?",
                          (bid, item["name"], bid))
                item["keptFiles"] = item["images"]
            # 已回收的作品在恢复时进入全部作品，源批次仍可查阅。
            c.execute("UPDATE image_trash SET payload=json_set(payload, '$.batch_id', 0,"
                      " '$.src_batch_id', COALESCE(NULLIF(json_extract(payload,'$.src_batch_id'),0), ?),"
                      " '$.src_batch_name', COALESCE(NULLIF(json_extract(payload,'$.src_batch_name'),''), ?))"
                      " WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.batch_id') END=?",
                      (bid, item["name"], bid))
            c.execute("DELETE FROM tasks WHERE batch_id=?", (bid,))
            c.execute("DELETE FROM matrices WHERE batch_id=?", (bid,))
            c.execute("DELETE FROM batches WHERE id=?", (bid,))
            item["deleted"] = True
            return item
    except Exception as e:
        detail = "；".join([str(e), *_undo_batch_trash_moves(moves)])
        return dict(id=bid, name=f"批次 #{bid}", deleted=False, trashed=0, deletedFiles=0, keptFiles=0,
                    failed=[], error=f"批次删除失败：{detail}")


@app.post("/api/batch/delete")
def del_batch(p: dict):
    """删除批次。keep 保留作品，旧 files 模式将作品移入回收站。"""
    bid = int(p.get("id") or 0)
    item = _delete_batch(bid, _batch_delete_mode(p))
    if not item["deleted"]:
        if item["failed"]:
            return JSONResponse(status_code=409, content={"ok": False, **item})
        raise HTTPException(409 if item.get("active") else 404 if "tasks" in item else 500, item["error"])
    return ok(**item)


REPAIRABLE_TASKS = {"draft", "pending", "failed", "interrupted", "cancelled"}


def _check_task_repair(rows: list[dict]):
    scope_ids = set(SCH.scope_ids or []) | SCH.appended_ids
    live = SCH.thread and SCH.thread.is_alive()
    for row in rows:
        if row["status"] not in REPAIRABLE_TASKS:
            raise HTTPException(409, f"任务 #{row['id']} 当前状态不允许修改或重新冻结")
        if live and row["status"] in {"pending", "failed", "interrupted"} and (
            row["id"] in scope_ids or (SCH.scope_ids is None and row["batch_id"] == SCH.running_batch)
        ):
            raise HTTPException(409, f"任务 #{row['id']} 正在派发范围内，请在队列停止后重试")


def _refreeze_tasks(rows: list[dict]):
    lib, nt = lora_lib(), notes()
    updates = []
    for row in rows:
        eff = core.effective_settings(row["batch_id"], row)
        try:
            previous = json.loads(row.get("snapshot") or "{}")
        except ValueError:
            previous = {}
        if isinstance(previous, dict) and previous.get("img2img"):
            raise HTTPException(409, f"任务 #{row['id']} 已绑定参考图，请从「图生图」重新创建")
        if isinstance(previous, dict) and previous.get("refine"):
            raise HTTPException(409, f"任务 #{row['id']} 使用原作品快照，请从作品画廊重新创建精修任务")
        if isinstance(previous, dict) and previous.get("inpaint"):
            raise HTTPException(409, f"任务 #{row['id']} 是局部重绘任务，请从「图片重绘」重新创建")
        if isinstance(previous, dict) and previous.get("hires"):
            raise HTTPException(409, f"任务 #{row['id']} 是后置二采任务，请从「二采放大」重新创建")
        if isinstance(previous, dict) and previous.get("matrix"):
            eff.update({k: v for k, v in previous.items() if k != "stripMetadata"})
            eff.update(json.loads(row.get("overrides") or "{}"))
        try:
            snap, cfg_hash = core.freeze_plan(row, eff, lib, nt)
        except ValueError as e:
            raise HTTPException(400, f"任务 #{row['id']}：{e}") from e
        updates.append((row["name"], row["prompt"], row["neg"], row["ratio"], snap["seed"],
                        snap["fw"], snap["fh"], json.dumps(snap, ensure_ascii=False), cfg_hash, row["id"]))
    DB.many("UPDATE tasks SET name=?,prompt=?,neg=?,ratio=?,seed=?,w=?,h=?,snapshot=?,cfg_hash=?,"
            "status='pending',attempts=0,error=NULL,save_error=NULL,recovery_reason=NULL,"
            "prompt_id=NULL,attempt_id=NULL,client_id=NULL,out_meta=NULL,out_path=NULL WHERE id=?", updates)
    return ok(frozen=len(updates), ids=[row["id"] for row in rows])


@app.post("/api/tasks/update")
def update_task(p: dict):
    tid = int(p.get("id") or 0)
    with SCH.lock:
        row = DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
        if not row:
            raise HTTPException(404, "任务不存在")
        _check_task_repair([row])
        if row.get("snapshot") and not p.get("refreeze"):
            raise HTTPException(409, "该任务已冻结参数；如需修改请传 refreeze=true 建立新快照")
        patch = {k: p[k] for k in ("name", "prompt", "neg", "ratio", "seed") if k in p}
        if p.get("refreeze"):
            return _refreeze_tasks([{**row, **patch}])
        if patch:
            fields = ",".join(f"{k}=?" for k in patch)
            DB.x(f"UPDATE tasks SET {fields} WHERE id=?", (*patch.values(), tid))
        return ok()


@app.post("/api/tasks/refreeze")
def refreeze(r: IdsReq):
    """参数通过体检后，在同一事务中重建选中任务的快照。"""
    ids = list(dict.fromkeys(r.ids))
    if not ids:
        raise HTTPException(400, "未选择任务")
    qs = ",".join("?" * len(ids))
    with SCH.lock:
        rows = DB.q(f"SELECT * FROM tasks WHERE id IN ({qs})", tuple(ids))
        if len(rows) != len(ids) or (r.batch is not None and any(row["batch_id"] != r.batch for row in rows)):
            raise HTTPException(404, "选中的任务不存在或不属于当前批次")
        _check_task_repair(rows)
        return _refreeze_tasks(rows)


class TaskPriorityReq(BaseModel):
    ids: list[int] = Field(min_length=1)
    prioritize: bool


@app.post("/api/tasks/priority")
def set_task_priority(r: TaskPriorityReq):
    return SCH.set_priority(r.ids, r.prioritize)


@app.post("/api/tasks/cancel")
def cancel_tasks(r: IdsReq):
    ids = list(dict.fromkeys(r.ids))
    if not ids:
        raise HTTPException(400, "未选择任务")
    with SCH.lock:
        return SCH.cancel_tasks(ids, r.batch)


@app.post("/api/tasks/delete")
def delete_tasks(r: IdsReq):
    ids = list(dict.fromkeys(r.ids))
    if ids:
        qs = ",".join("?" * len(ids))
        with SCH.lock:
            rows = DB.q(f"SELECT id,batch_id,status FROM tasks WHERE id IN ({qs})", tuple(ids))
            if r.batch is not None and any(row["batch_id"] != r.batch for row in rows):
                raise HTTPException(404, "选中的任务不存在或不属于当前批次")
            act = sum(row["status"] in ACTIVE for row in rows)
            if act:
                raise HTTPException(409, f"选中的任务里有 {act} 个正在提交/运行/保存，禁止删除")
            SCH.remove_from_scope(ids)
            DB.x(f"DELETE FROM tasks WHERE id IN ({qs})", tuple(ids))
        SCH.broadcast({"type": "state"})
    return ok(deleted=len(ids))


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
        tasks = DB.q(f"SELECT t.id,t.name,t.ratio,t.overrides,t.locked,t.batch_id,b.overrides AS batch_overrides "
                     f"FROM tasks t LEFT JOIN batches b ON b.id=t.batch_id WHERE t.id IN ({qs})", tuple(id_list))
    effs = []
    for t in tasks:
        e = {**g, **json.loads(t.get("batch_overrides") or "{}")}
        if t.get("overrides"):
            e.update(json.loads(t["overrides"]))
        effs.append(e)
    mixed = []
    if effs:
        for k in set().union(*[set(e) for e in effs]):
            vals = {json.dumps(e.get(k), sort_keys=True, ensure_ascii=False) for e in effs}
            if len(vals) > 1:
                mixed.append(k)
    base = effs[0] if effs else {**g, **bo}
    # 尺寸预览统一由后端计算，避免检查和冻结用两套公式给出不同结果
    plan = {}
    try:
        ratio = tasks[0]["ratio"] if tasks else base.get("ratio")
        bw, bh, stage_w, stage_h = core.plan_output_size(base, ratio or "2:3")
        fw, fh = core.pass_final_size(base, stage_w, stage_h)
        plan = {"bw": bw, "bh": bh, "stageW": stage_w, "stageH": stage_h, "fw": fw, "fh": fh}
        canvas = core.extreme_canvas(base, bw, bh, stage_w, stage_h)
        if canvas:
            plan.update(canvasW=canvas[0], canvasH=canvas[1])
    except ValueError as exc:
        plan = {"error": str(exc)}
    return {"global": g, "batch": bo,
            "tasks": [{"id": t["id"], "name": t["name"], "batchId": t["batch_id"],
                       "overrides": json.loads(t["overrides"]) if t.get("overrides") else {},
                       "batchOverrides": json.loads(t.get("batch_overrides") or "{}"),
                       "locked": json.loads(t["locked"]) if t.get("locked") else [],
                       "effective": effs[i]} for i, t in enumerate(tasks)],
            "mixed": mixed,
            "plan": plan,
            "effective": base}


def _check_privacy(patch: dict, *, inherit=False):
    if "stripMetadata" in patch and not (inherit and patch["stripMetadata"] is None):
        if not core.valid_stage_setting("stripMetadata", patch["stripMetadata"]):
            raise HTTPException(400, "配方混淆必须为开或关")


def _check_overrides(patch):
    _check_privacy(patch, inherit=True)
    for key in core.SEEDVR_KEYS:
        if patch.get(key) is not None and not core.valid_stage_setting(key, patch[key]):
            raise HTTPException(400, f"SeedVR2 校色参数「{key}」无效")


@app.post("/api/batch/overrides")
def batch_overrides(p: dict):
    bid = int(p.get("id") or 0)
    patch = p.get("patch") or {}
    _check_overrides(patch)
    cur = DB.q("SELECT overrides FROM batches WHERE id=?", (bid,), one=True)
    if not cur:
        raise HTTPException(404, "批次不存在")
    data = json.loads(cur["overrides"]) if cur.get("overrides") else {}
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
    _check_overrides(patch)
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
    _check_privacy(dict(p))
    if any(not core.valid_stage_setting(k, v) for k, v in p):
        raise HTTPException(400, "二采参数无效")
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
    front: bool = False           # Shift+生成：插队到队列最前（当前这张跑完就生成它）
    seed: Optional[int] = Field(None, ge=0)            # 固定 Seed；留空=每张随机
    negDisabled: bool = False     # 主动禁用负面提示词（区别于留空继承默认）
    stripMetadata: bool | None = Field(None, strict=True)  # 未传时按目标批次继承


@app.post("/api/compose")
def compose(r: ComposeReq):
    """常驻编辑器：建任务 → 立即冻结实际参数 → 入队。"""
    text = (r.prompt or "").strip()
    if not text:
        raise HTTPException(400, "提示词为空")
    n = max(1, min(32, int(r.count or 1)))
    ratio = (r.ratio or "").strip() or (DB.get_settings().get("ratio") or "2:3")
    title = text[:40].replace("\n", " ")
    created_at = now()
    overrides = {"disableNeg": True} if r.negDisabled else {}
    settings = core.effective_settings(r.batch)
    engine = core.UPSCALE_ENGINES.get(settings.get("upMode"))
    if engine:
        status = engine.status(core.COMFY)
        if not status["ready"]:
            raise HTTPException(409, status["message"])
        if engine is seedvr2:
            color = _seedvr_values(settings)
            if color["seedvrColor"] != "none" and 0 < color["seedvrStrength"] < 100:
                try:
                    seedvr2.check_blend(core.COMFY)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
    if r.stripMetadata is not None and r.stripMetadata != settings.get("stripMetadata", False):
        overrides["stripMetadata"] = r.stripMetadata
    task_override = json.dumps(overrides) if overrides else None
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM batches WHERE id=?", (r.batch,)).fetchone():
            raise HTTPException(404, "目标批次不存在或已删除")
        if r.front:
            # 插队：idx 取"当前最小 idx - n"，调度器 ORDER BY idx 会立刻先取到这几张。
            # 正在生成的那张不打断（打断白烧一次采样），它一结束就轮到这里。
            mn = c.execute("SELECT MIN(idx) FROM tasks WHERE batch_id=?", (r.batch,)).fetchone()[0]
            idx0 = (mn if mn is not None else 0) - n
        else:
            idx0 = c.execute("SELECT COALESCE(MAX(idx),-1) FROM tasks WHERE batch_id=?", (r.batch,)).fetchone()[0] + 1
        ids = []
        used_seeds: set[int] = set()
        # 插队必须真正抢在已提升优先级的任务前面：只改 idx 仍会被 priority DESC 压住
        prio = 0
        if r.front:
            prio = c.execute("SELECT COALESCE(MAX(priority),0)+1 FROM tasks WHERE batch_id=?",
                             (r.batch,)).fetchone()[0]
        for i in range(n):
            seed = r.seed if r.seed is not None else core.random_seed(used_seeds)
            ids.append(c.execute(
                "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,overrides,created_at,priority)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (r.batch, idx0 + i, title, text, "" if r.negDisabled else (r.neg or ""), ratio,
                 seed, "pending", task_override, created_at, prio),
            ).lastrowid)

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
                          "denoise", "up", "upMode", "upPasses", "upSteps", "upDen", "upCfg", "upSampler", "upScheduler",
                          "upMax", "pxScale", "loraMode", "loraFixed", "pre", "post", "sharpen", *core.SEEDVR_KEYS)}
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
    out = {"ok": True, "tasks": ids, "count": len(ids), "frozen": fr.get("frozen", 0),
           "front": bool(r.front)}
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
    with SCH.lock:
        task = DB.q("SELECT batch_id,status FROM tasks WHERE id=?", (r.id,), one=True)
        if not task or (r.batch is not None and task["batch_id"] != r.batch):
            raise HTTPException(404, "任务不存在或不属于当前批次")
        if task["status"] != "save_failed":
            raise HTTPException(409, "只有待补存的任务可以补存")
        saved = int(SCH.resave(r.id))
    return {"ok": bool(saved), "saved": saved, "error": None if saved else "未能重新保存成图"}


@app.post("/api/resave_batch")
def resave_batch(p: dict):
    bid = int(p.get("batch") or 0)
    with SCH.lock:
        rows = DB.q("SELECT id FROM tasks WHERE batch_id=? AND status='save_failed'", (bid,))
        saved = sum(int(SCH.resave(row["id"])) for row in rows)
    return {"ok": saved == len(rows), "saved": saved, "total": len(rows)}


class RetryReq(IdsReq):
    start: bool = False


def _retry_tasks(rows: list[dict], start: bool):
    ids = [row["id"] for row in rows]
    if not ids:
        return {"ok": False, "count": 0, "error": "没有可重试的任务"}
    if start and len({row["batch_id"] for row in rows}) != 1:
        raise HTTPException(400, "请按批次分别重试任务")
    refresh_loras = False
    for row in rows:
        if row.get("snapshot"):
            snap = json.loads(row["snapshot"])
            refresh_loras |= bool(snap.get("loras"))
            problems = core.validate_upscale(snap)
            if problems:
                return {"ok": False, "count": 0, "error": f"任务 #{row['id']}：{'；'.join(problems)}",
                        "refreeze": [row["id"]]}
    if refresh_loras:
        # 刚补回的 LoRA 可能还不在 60 秒缓存中。每次手动重试只刷新一次。
        core.lora_lib(force=True)
    DB.many("UPDATE tasks SET status='pending',attempts=0,error=NULL,save_error=NULL,"
            "recovery_reason=NULL,prompt_id=NULL,attempt_id=NULL,client_id=NULL,out_meta=NULL,out_path=NULL "
            "WHERE id=? AND status IN ('failed','interrupted','cancelled')", [(tid,) for tid in ids])
    result = SCH.run_batch(rows[0]["batch_id"], ids) if start else ok()
    return {**result, "count": len(ids) if result.get("ok") else 0}


@app.post("/api/retry")
def retry(r: RetryReq):
    ids = list(dict.fromkeys(r.ids))
    if not ids:
        return {"ok": False, "count": 0, "error": "没有可重试的任务"}
    marks = ",".join("?" * len(ids))
    with SCH.lock:
        rows = DB.q(f"SELECT id,batch_id,snapshot FROM tasks WHERE id IN ({marks}) "
                    "AND status IN ('failed','interrupted')", tuple(ids))
        return _retry_tasks([row for row in rows if r.batch is None or row["batch_id"] == r.batch], r.start)


@app.post("/api/task/retry")
def task_retry(r: IdReq):
    with SCH.lock:
        task = DB.q("SELECT id,batch_id,status,snapshot FROM tasks WHERE id=?", (r.id,), one=True)
        if not task or (r.batch is not None and task["batch_id"] != r.batch):
            raise HTTPException(404, "任务不存在或不属于当前批次")
        if task["status"] not in {"failed", "interrupted", "cancelled"}:
            raise HTTPException(409, "只有失败、中断或已取消的任务可以重试")
        return _retry_tasks([task], start=True)


class ConfirmRecoveryReq(IdReq):
    confirmed: bool


@app.post("/api/task/confirm_recovery")
def confirm_recovery(r: ConfirmRecoveryReq):
    if not r.confirmed:
        raise HTTPException(400, "需先人工确认 ComfyUI 队列和历史中均无可恢复结果")
    with DB.lock, DB.conn() as c:
        updated = c.execute("UPDATE tasks SET status='cancelled', recovery_reason=? "
                            "WHERE id=? AND batch_id=? AND status='recovery_required'",
                            ("已人工确认无可恢复结果，可手动重试", r.id, r.batch)).rowcount
    if not updated:
        raise HTTPException(409, "任务已不处于待人工确认状态，或不属于当前批次")
    SCH.broadcast({"type": "task", "id": r.id, "status": "cancelled"})
    return ok()


# ------------------------------------------------------------------ 作品
@app.post("/api/image/rate")
def rate(r: RateReq):
    rows, archive = _rate_and_sync([r.id], r.rating, r.fav)
    image = {key: rows[0][key] for key in ("id", "rating", "fav")} if rows else None
    return ok(image=image, archive=archive)


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a or 1


def _verify_replay_inputs(graph: dict, operation: str, meta: dict):
    """只读核验 ComfyUI 实际加载的副本，不能用同名文件代替原图或遮罩。"""
    if operation == "img2img":
        from scheduler import check_img2img_input
        return check_img2img_input(graph, meta)
    if operation == "hires" and (meta.get("external") or meta.get("scaleMode") == "localpaint"):
        from scheduler import check_external_input
        return check_external_input(graph, meta, hires=True)
    root = os.path.realpath(os.path.join(core.upscale_root() if operation == "hires" else core.COMFY_ROOT, "input"))
    required = {"LoadImage"}
    if operation == "inpaint":
        required.update(("LoadImageMask", "SetLatentNoiseMask", "ImageCompositeMasked"))
    elif operation == "refine" and meta.get("mode") == "regen":
        required.clear()  # 用户明确选择了从空白 latent 开始的「同参重绘」。
    if not required.issubset({n["class_type"] for n in graph.values()}):
        raise ValueError("派生工作流缺少源图或遮罩节点，请从源作品重新创建")
    for node in graph.values():
        if node["class_type"] not in ("LoadImage", "LoadImageMask"):
            continue
        mask = node["class_type"] == "LoadImageMask"
        label = "遮罩" if mask else "源图"
        name = node["inputs"].get("image")
        if not isinstance(name, str) or not name or os.path.isabs(name):
            raise ValueError(f"{label}输入路径无效")
        path = os.path.realpath(os.path.join(root, name))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            raise ValueError(f"{label}缺失，请补齐 ComfyUI/input/{name}")
        # 旧版续采样只存储文件路径。其他派生工作流都包含原文件 SHA-256。
        digest = meta.get("maskSha256" if mask else "sha256")
        if operation != "initImage" and (not digest or _review_digest(path) != digest):
            raise ValueError(f"{label}哈希不符，请恢复原文件 ComfyUI/input/{name}")


def _derived_output(snap: dict, settings: dict, key: str) -> str:
    """新派生任务沿用源图采样参数，但按目标批次的输出策略冻结；历史任务补存不经过此处。"""
    _check_privacy(settings)
    snap["stripMetadata"] = settings.get("stripMetadata", False)
    return core.output_identity(key, snap)


def _add_regen_task(img: dict, batch: int, seed: Optional[int], loras: Optional[list[dict]] = None,
                    *, reserved: set[int] | None = None) -> int:
    """派生作品保留实际冻结工作流。明确换种时只移动各采样 Seed。"""
    try:
        snap = effective_snapshot(json.loads(img.get("snapshot") or "{}"))
    except (ValueError, TypeError, AttributeError):
        snap = {}
    if not snap:
        raise HTTPException(409, "该作品没有参数快照，无法保证同参复现")

    # None=新种子；0 是合法固定种子，必须原样保留
    used = reserved if reserved is not None else set()
    if type(img.get("seed")) is int:
        used.add(img["seed"])
    new_seed = int(seed) if seed is not None else core.random_seed(used)
    if not 0 <= new_seed < 2**63:
        raise HTTPException(422, "种子需为非负 63 位整数")
    selected = loras if loras is not None else (snap.get("loras") or [])
    use_loras = [{"name": l["name"], "weight": float(l.get("weight", 1.0)),
                  "clipWeight": float(l.get("clipWeight", 0) or 0)} for l in selected]
    snap["seed"] = new_seed
    snap["loras"] = use_loras
    snap["loraMode"] = "fixed" if use_loras else "none"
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
    sw = int(snap.get("stage2w") or fw)
    sh = int(snap.get("stage2h") or fh)
    snap["bw"], snap["bh"], snap["stage2w"], snap["stage2h"], snap["fw"], snap["fh"] = bw, bh, sw, sh, fw, fh
    snap["ratio"] = ratio or "2:3"

    pos = snap.get("finalPrompt") or img["prompt"]
    neg = _final_negative(snap, img.get("neg") or core.DEFAULT_NEG)
    prefix = f"studio/{core.safe_name((img.get('name') or 'regen'))}_v"
    source_workflow = snap.get("workflow")
    operation = next((k for k in ("hires", "inpaint", "refine", "img2img", "initImage") if snap.get(k)), None)
    same = new_seed == img.get("seed") and loras is None
    if operation or (same and isinstance(source_workflow, dict) and source_workflow):
        try:
            if not isinstance(source_workflow, dict) or not source_workflow:
                raise ValueError("派生作品缺少冻结工作流，请从源作品重新创建")
            if operation:
                meta = snap[operation] if operation != "initImage" else {}
                _verify_replay_inputs(source_workflow, operation, meta)
            wf = replay_workflow(source_workflow, new_seed, prefix, use_loras if loras is not None else None)
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, f"无法复现作品 #{img.get('id')}：{exc}")
    else:
        wf = core.build_workflow(snap, pos, neg, new_seed, bw, bh, sw, sh, use_loras, prefix)
    _check_upscale_graph(wf)
    snap["workflow"] = wf
    snap["derived_from_image"] = img.get("id")
    snap["frozen_at"] = core.now()
    snap.pop("sharpenVariant", None)
    snap = effective_snapshot(snap)
    # regen 专指收藏里的「同参重绘」，调度器会额外归档一份。普通再生成不能触发归档。
    origin = operation if operation in ("hires", "inpaint", "refine", "img2img") else "replay"
    if origin == "refine" and snap["refine"].get("mode") == "regen":
        origin = "regen"
    source_info = {"origin": origin, "sourceImageId": img.get("id"), "replay": True}
    nm = ((img.get("name") or "regen") + "_v")[:60]
    identity = core.sha(json.dumps([wf, pos, neg, new_seed, use_loras], sort_keys=True))
    identity = _derived_output(snap, core.effective_settings(batch), identity)
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (batch,)).fetchone():
            raise HTTPException(409, "目标批次不存在或已归档")
        idx = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?", (batch,)).fetchone()[0]
        return c.execute(
            "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,w,h,status,snapshot,cfg_hash,creation_source,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?, 'pending', ?, ?, ?, ?)",
            (batch, idx, nm, pos, neg, snap["ratio"], new_seed, fw, fh, json.dumps(snap, ensure_ascii=False),
             identity, json.dumps(source_info), core.now())).lastrowid


@app.post("/api/image/regen")
def regen(r: dict):
    if isinstance(r, dict):
        r = RegenReq(**r)
    img = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (r.id,), one=True)
    if not img:
        raise HTTPException(404, "missing")
    batch = int(r.batch or img["batch_id"])
    if r.seed is not None:
        seed = int(r.seed)
    elif r.seedMode == "same" and img.get("seed") is not None:
        seed = int(img["seed"])
    else:
        seed = None
    tid = _add_regen_task(img, batch, seed, r.loras)
    stored = (DB.q("SELECT seed FROM tasks WHERE id=?", (tid,), one=True) or {}).get("seed")
    return ok(task=tid, seed=stored if stored is not None else seed)


@app.post("/api/regen_batch")
def regen_batch(r: BatchRegenReq):
    """批量再生成：每张图 N 个变体；可选 LoRA 权重扰动。

    单张缺少参数快照时跳过并计入 skipped，不让一张坏数据毁掉整批。
    """
    created, skipped = [], []
    reserved = {row["seed"] for row in DB.q(
        "SELECT seed FROM images WHERE id IN (SELECT value FROM json_each(?)) AND seed IS NOT NULL",
        (json.dumps(r.ids),))}
    for iid in r.ids:
        img = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?", (iid,), one=True)
        if not img:
            skipped.append({"id": iid, "reason": "作品不存在"})
            continue
        try:
            loras = json.loads(img.get("loras") or "[]")
        except Exception:
            loras = []
        for v in range(r.variants):
            seed = (int(img["seed"]) if img.get("seed") is not None else None) \
                if (r.seedMode == "same" and v == 0) else None
            l2 = None
            if r.loraJitter and loras:
                l2 = []
                for l in loras:
                    w = max(0.05, round((float(l.get("weight", 1.0)) + (v - (r.variants - 1) / 2) * 0.1) * 20) / 20)
                    l2.append({"name": l["name"], "weight": w, "clipWeight": l.get("clipWeight", 0)})
            try:
                created.append(_add_regen_task(img, r.batch, seed, l2, reserved=reserved))
            except HTTPException as e:
                if e.status_code == 409:
                    skipped.append({"id": iid, "name": img.get("name"), "reason": e.detail})
                    break
                return JSONResponse(status_code=e.status_code,
                                    content={"error": e.detail, "created": created, "skipped": skipped})
    if not created and skipped:
        return JSONResponse(status_code=409, content={
            "error": skipped[0].get("reason") or "没有可复用的作品",
            "created": [], "skipped": skipped})
    return ok(tasks=created, count=len(created), skipped=skipped)


REGEN_BATCH_NAME = "同参重绘"


def _regen_batch() -> int:
    """同参重绘固定写入名为「同参重绘」的批次，没有就建一个（不归档、不覆盖已有）。

    DB.lock 不可重入，这里不嵌套加锁：先查，没有再插入，插入后以最早的一条为准，
    并发下最坏只会多出一条空批次，不会给出不同结果。
    """
    row = DB.q("SELECT id FROM batches WHERE name=? AND COALESCE(archived,0)=0 ORDER BY id LIMIT 1",
               (REGEN_BATCH_NAME,), one=True)
    if row:
        return int(row["id"])
    project = DB.q("SELECT id FROM projects ORDER BY id LIMIT 1", one=True)
    created = int(DB.x("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(?,?,?,?)",
                       ((project or {}).get("id") or 1, REGEN_BATCH_NAME, now(), now())))
    row = DB.q("SELECT id FROM batches WHERE name=? AND COALESCE(archived,0)=0 ORDER BY id LIMIT 1",
               (REGEN_BATCH_NAME,), one=True)
    return int(row["id"]) if row else created


def _refine_params(batch_id: int, steps: int | None, denoise: float | None) -> tuple[int, float]:
    """精修步数：显式传入 > 目标批次覆盖 > 全局设置 > 16；强度默认 0.25。"""
    row = DB.q("SELECT overrides FROM batches WHERE id=?", (batch_id,), one=True)
    overrides = json.loads(row["overrides"]) if row and row.get("overrides") else {}
    settings = DB.get_settings()
    value = int(steps or overrides.get("steps") or settings.get("steps") or 16)
    strength = round(float(denoise if denoise is not None else 0.25), 3)
    if value < 1 or not 0 < strength <= 1:
        raise HTTPException(422, "精修步数或重绘强度超出范围")
    return value, strength


def _derived_base(snapshot: dict) -> dict:
    """源图可多次派生，新快照不继承上一轮的类型、输入图或锐化文件名。"""
    return {k: v for k, v in snapshot.items()
            if k not in ("inpaint", "hires", "refine", "img2img", "initImage", "srcW", "srcH", "sharpenVariant",
                         *core.UPSCALE_ENGINES, *core.SEEDVR_KEYS)}


def _final_negative(snapshot: dict, fallback=None) -> str:
    if snapshot.get("disableNeg"):
        return ""
    for key in ("finalNegative", "negative", "rawNegative"):
        if snapshot.get(key) is not None:
            return str(snapshot[key]).strip()
    return str(fallback or "").strip()


def _favorite_refine_plan(im: dict, edge: int, roots: list[str],
                          steps: int = 16, denoise: float = 0.25, mode: str = "refine"):
    """mode='refine' 以原图为起点放大重绘；mode='regen' 用同一套参数在目标尺寸从零重绘。"""
    snapshot = json.loads(im.get("snapshot") or "{}")
    source = snapshot.get("workflow") if isinstance(snapshot, dict) else None
    if not isinstance(source, dict) or not source or any(not snapshot.get(k) for k in ("unet", "clip", "vae")):
        raise ValueError("缺少完整的原始生成快照")
    seed = im.get("seed")
    if seed is None:
        seed = snapshot.get("seed")
    if type(seed) is not int or seed < 0:
        raise ValueError("缺少有效的原始种子")
    path = _safe(im["path"], roots=roots)
    with Image.open(path) as original:
        width, height = original.size
        extension = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(original.format)
    if not extension or min(width, height) < 64 or max(width, height) > 4096:
        raise ValueError("源图格式或尺寸超出精修范围")
    if (im.get("w"), im.get("h")) != (width, height):
        raise ValueError("源文件尺寸与作品记录不一致")
    common = math.gcd(width, height)
    unit_w, unit_h = width // common, height // common
    scale = max(common, edge // max(unit_w, unit_h))
    fw, fh = unit_w * scale, unit_h * scale
    digest = _review_digest(path)
    regen = mode == "regen"
    stage = None if regen else f"studio_refine/{digest}{extension}"
    name = f"{'重绘' if regen else '精修'} · 作品{im['id']} · {im.get('name') or ''}"[:100]
    steps = int(steps)
    denoise = 1.0 if regen else float(denoise)
    graph = build_refine_workflow(source, stage, seed, fw, fh, steps, denoise,
                                  f"studio/{'regen' if regen else 'refine'}_{im['id']}_{max(fw, fh)}")
    cfg_hash = core.sha(json.dumps([im["id"], graph], sort_keys=True))
    ratio = snapshot.get("ratio") or im.get("ratio") or f"{unit_w}:{unit_h}"
    refine = {"sourceImageId": im["id"], "sha256": digest, "sourceSteps": snapshot.get("steps"),
              "steps": steps, "denoise": denoise, "mode": "regen" if regen else "refine"}
    snapshot = _derived_base(snapshot)
    snapshot.update(seed=seed, bw=width, bh=height, fw=fw, fh=fh, stage2w=fw, stage2h=fh,
                    outW=fw, outH=fh, ratio=ratio, workflow=graph, frozen_at=now(),
                    derived_from_image=im["id"], steps=steps, denoise=denoise,
                    up=1, upMode="direct", upPasses=1, refine=refine)
    return effective_snapshot(snapshot), cfg_hash, name, path, stage, digest


INPAINT_DIR = os.path.join(core.DATA, "inpaint")


def _inpaint_mask(raw: str, width: int, height: int):
    """解码并校验前端提交的遮罩 PNG：尺寸与原图一致，返回二值图、外接框、面积占比。"""
    text = (raw or "").strip()
    if text.startswith("data:"):
        if "," not in text:
            raise HTTPException(422, "遮罩数据格式不正确")
        text = text.split(",", 1)[1]
    try:
        data = base64.b64decode(text, validate=False)
    except Exception:
        raise HTTPException(422, "遮罩数据无法解码")
    if not data or len(data) > 24 * 1024 * 1024:
        raise HTTPException(422, "遮罩为空或过大")
    try:
        with Image.open(io.BytesIO(data)) as mask:
            if mask.format != "PNG":
                raise HTTPException(422, "遮罩必须是 PNG")
            if mask.size != (width, height):
                raise HTTPException(422, f"遮罩尺寸 {mask.size[0]}×{mask.size[1]} 与原图 {width}×{height} 不一致")
            if "A" in mask.getbands():
                alpha_band = mask.getchannel("A")
                # 透明背景的手绘遮罩用 alpha；整幅不透明（alpha 全 255）时按灰度内容取
                grey = alpha_band if alpha_band.getextrema()[0] < 128 else mask.convert("L")
            else:
                grey = mask.convert("L")
            binary = grey.point(lambda v: 255 if v >= 128 else 0)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "遮罩图片无法读取")
    box = binary.getbbox()
    if not box:
        raise HTTPException(422, "请先在图上涂抹要重绘的区域")
    area = binary.histogram()[255] / float(width * height)
    if area < 0.0002:
        raise HTTPException(422, "涂抹区域太小，请把笔刷调大一些")
    return binary, box, area


def _inpaint_alpha(binary: Image.Image, feather: int) -> Image.Image:
    """内羽化：区域内侧做渐变过渡，区域外严格为 0，保证未涂抹像素不被改动。"""
    if feather <= 0:
        return binary
    blurred = binary.filter(ImageFilter.GaussianBlur(radius=feather / 2.0))
    return ImageChops.multiply(binary, blurred)


def _img2img_loras(settings, meta, library, mode, raw, preset_id):
    """Override only the per-request copy. Never write the batch or saved presets."""
    if mode != "fixed" and (raw is not None or preset_id is not None):
        raise ValueError("仅自选 LoRA 支持传入挂载列表或预设")
    if mode == "inherit":
        return
    meta["loraMode"] = mode
    settings.update(loraMode=mode, loraFixed=[], importLoraPresetId=0, importLoraPresetName="")
    if mode == "none":
        return
    try:
        data = json.loads(raw or "[]")
        if not isinstance(data, list) or not 1 <= len(data) <= 32:
            raise ValueError()
        items = [LoraPresetMemberEdit.model_validate(item, strict=True).model_dump() for item in data]
    except (ValueError, RecursionError) as exc:
        raise ValueError("请选择 1–32 个 LoRA，模型权重范围为 0–3，CLIP 权重范围为 -1–3") from exc
    names = [item["name"] for item in items]
    if len(set(names)) != len(items) or any(not name.strip() for name in names):
        raise ValueError("所选 LoRA 不能为空或重复")
    global_settings = DB.get_settings()
    disabled = set(settings.get("loraDisabled") or []) | set(global_settings.get("loraDisabled") or [])
    blocked = [name for name in names if name not in library or name in disabled]
    if blocked:
        raise ValueError("所选 LoRA 缺失或已禁用，请重新选择：" + "、".join(blocked))
    if preset_id is not None:
        # A preset may have changed in another tab after the selection dialog opened.
        presets = global_settings.get("loraPresets") or []
        group = next((p for p in presets if p.get("id") == preset_id), None)
        try:
            matches = group and [LoraPresetMemberEdit.model_validate(x).model_dump()
                                 for x in group["items"]] == items
        except (KeyError, ValueError, TypeError):
            matches = False
        if not matches:
            raise HTTPException(409, "LoRA 组已变化或被删除，请重新选择")
        settings.update(importLoraPresetId=preset_id, importLoraPresetName=group["name"])
    # Exclusions only belong to the inherited pool, not an explicit manual choice.
    settings.update(loraFixed=items, loraExclude=[])


@app.post("/api/img2img")
def img2img(batch: int = Form(gt=0), prompt: str = Form(min_length=1, max_length=12000),
            file: UploadFile | None = File(None), image_id: int | None = Form(None, gt=0),
            negative: str = Form("", max_length=12000),
            strength: float = Form(0.4, ge=0.05, le=1, allow_inf_nan=False),
            seed: int | None = Form(None, ge=0, le=2**53 - 1),
            count: int = Form(1, ge=1, le=8), edge: int = Form(0),
            lora_mode: Literal["inherit", "none", "fixed"] = Form("inherit"),
            lora_items: str | None = Form(None, max_length=65536),
            lora_preset_id: int | None = Form(None, gt=0)):
    """全图重绘：只读取参考像素，不导入源图工作流，不修改批次，也不启动整个队列。"""
    prompt, negative = prompt.strip(), negative.strip()
    if not prompt or (file is None) == (image_id is None):
        raise HTTPException(422, "请输入提示词，并且只选一张本地图片或画廊作品")
    if seed is not None and seed + count - 1 >= 2**53:
        raise HTTPException(422, "连续种子超出可用范围，请减小起始种子")
    active = "SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0"
    if not DB.q(active, (batch,), one=True):
        raise HTTPException(404, "目标批次不存在或已归档")
    try:
        if file is not None:
            pixels, meta = image_input.prepare(file.file, edge)
        else:
            src = DB.q("SELECT path FROM images WHERE id=?", (image_id,), one=True)
            if not src:
                raise HTTPException(404, "参考作品不存在")
            with open(_safe(src["path"]), "rb") as stream:
                pixels, meta = image_input.prepare(stream, edge)
        w, h = meta["w"], meta["h"]
        meta.update(sourceImageId=image_id, strength=strength)
        settings = core.effective_settings(batch)
        settings.update(up=1, upMode="direct", upPasses=1, outW=w, outH=h, denoise=strength,
                        initImage="", srcW=0, srcH=0, sharpen=0)
        lib, nt = lora_lib(), notes()
        _img2img_loras(settings, meta, lib, lora_mode, lora_items, lora_preset_id)
        # Freeze all variants independently before writing anything to the queue.
        row = DB.q("SELECT COALESCE(MAX(idx),-1)+1 AS next_idx FROM tasks WHERE batch_id=?", (batch,), one=True)
        start = row["next_idx"]
        used, seeds, plans = set(), [], []
        source = json.dumps(dict(origin="img2img", **meta), ensure_ascii=False)
        label = f"作品{image_id}" if image_id else "本地图片"
        for i in range(count):
            value = seed + i if seed is not None else core.random_seed(used)
            name = f"图生图 · {label} · {strength:.0%}" + (f" · {i+1}" if count > 1 else "")
            task = dict(batch_id=batch, seed=value, idx=start+i, name=name, prompt=prompt, neg=negative)
            snap, key = core.freeze_plan(task, settings, lib, nt, img2img=meta)
            seeds.append(value)
            plans.append((name, snap["ratio"], value, json.dumps(snap, ensure_ascii=False), key))
        image_input.stage(core.upscale_root(), pixels, meta)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(422, "无法读取或保存参考图，请检查本机 ComfyUI 目录及权限") from exc
    created = []
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute(active, (batch,)).fetchone():
            raise HTTPException(404, "目标批次不存在或已归档")
        if image_id and not c.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone():
            raise HTTPException(404, "参考作品已删除")
        idx = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?", (batch,)).fetchone()[0]
        if idx != start:
            raise HTTPException(409, "目标批次刚有变动，请重新提交图生图")
        for name, ratio, value, snapshot, key in plans:
            created.append(c.execute(
                "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,w,h,status,snapshot,cfg_hash,creation_source,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
                (batch, idx, name, prompt, negative, ratio, value, w, h, snapshot, key, source, now())).lastrowid)
            idx += 1
    SCH.broadcast({"type": "state"})
    return ok(tasks=created, batch=batch, seeds=seeds, size=[w, h])


@app.post("/api/images/{image_id}/inpaint")
def inpaint_image(image_id: int, r: InpaintReq):
    """涂抹局部重绘：原图 + 遮罩 → 冻结工作流任务（局部裁剪重绘，未涂区域回贴原像素）。"""
    im = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?",
              (image_id,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    try:
        snapshot = json.loads(im.get("snapshot") or "{}")
    except ValueError:
        snapshot = {}
    source_wf = snapshot.get("workflow") if isinstance(snapshot, dict) else None
    if (not isinstance(source_wf, dict) or not source_wf
            or any(not snapshot.get(k) for k in ("unet", "clip", "vae"))):
        raise HTTPException(422, "该作品缺少完整的生成快照，无法局部重绘")
    target_batch = int(r.batch or im.get("batch_id") or 0)
    if not DB.q("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,), one=True):
        raise HTTPException(404, "目标批次不存在或已归档")
    path = _safe(im["path"], roots=_allowed_file_roots())
    with Image.open(path) as original:
        width, height = original.size
        extension = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(original.format)
    if not extension or min(width, height) < 64 or max(width, height) > 4096:
        raise HTTPException(422, "源图格式或尺寸超出局部重绘范围")
    if (im.get("w"), im.get("h")) != (width, height):
        raise HTTPException(422, "源文件尺寸与作品记录不一致")
    snapshot = effective_snapshot(snapshot)
    original_prompt = str(snapshot.get("finalPrompt") or snapshot.get("rawPrompt") or im.get("prompt") or "").strip()
    original_negative = _final_negative(snapshot, im.get("neg"))
    prompt_text = (r.prompt or "").strip() or original_prompt
    if not prompt_text:
        raise HTTPException(422, "缺少提示词")
    if prompt_text != original_prompt and len(prompt_text) > 4000:
        raise HTTPException(422, "提示词过长（最多 4000 字）")
    neg_text = original_negative if r.negative is None or snapshot.get("disableNeg") else r.negative.strip()
    steps = int(r.steps if r.steps is not None else (snapshot.get("steps") or DB.get_settings().get("steps") or 16))
    steps = max(1, min(80, steps))
    denoise = round(float(r.denoise), 3)
    seed = int(r.seed) if r.seed is not None else core.random_seed({snapshot.get("seed")})

    binary, bbox, area = _inpaint_mask(r.mask, width, height)
    try:
        plan = inpaint_plan(bbox, width, height, r.mode, r.edge)
    except ValueError as e:
        raise HTTPException(422, str(e))
    alpha = _inpaint_alpha(binary, int(r.feather))

    buf = io.BytesIO()
    alpha.save(buf, "PNG")
    mask_bytes = buf.getvalue()
    mask_digest = hashlib.sha256(mask_bytes).hexdigest()
    mask_dir = os.path.join(INPAINT_DIR, str(image_id))
    os.makedirs(mask_dir, exist_ok=True)
    mask_path = os.path.join(mask_dir, f"{mask_digest[:16]}.png")
    if not os.path.isfile(mask_path):
        staged = os.path.join(mask_dir, f".mask-{mask_digest[:12]}.part")
        with open(staged, "wb") as f:
            f.write(mask_bytes)
        os.replace(staged, mask_path)
    try:
        mask_rel = os.path.relpath(mask_path, core.DATA).replace("\\", "/")
    except ValueError:                     # 测试或自定义目录在不同盘符时退回绝对路径
        mask_rel = mask_path.replace("\\", "/")

    digest = _review_digest(path)
    comfy_input = os.path.realpath(os.path.join(core.COMFY_ROOT, "input"))
    try:
        folder = _review_dir(comfy_input, "studio_inpaint")
        os.makedirs(folder, exist_ok=True)
        src_stage = f"studio_inpaint/src_{digest[:16]}{extension}"
        mask_stage = f"studio_inpaint/mask_{mask_digest[:16]}.png"
        _review_copy(path, os.path.join(comfy_input, src_stage), digest)
        _review_copy(mask_path, os.path.join(comfy_input, mask_stage), mask_digest)
        graph = build_inpaint_workflow(
            source_wf, src_stage, mask_stage, plan, seed, steps, denoise, r.cfg,
            f"studio/inpaint_{image_id}_{max(plan['sw'], plan['sh'])}",
            prompt_text=None if prompt_text == original_prompt else prompt_text,
            negative_text=None if neg_text == original_negative else neg_text,
            inherited_negative=original_negative, disable_negative=bool(snapshot.get("disableNeg")))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except OSError as e:
        raise HTTPException(500, f"准备重绘输入失败：{e}")

    common = math.gcd(width, height)
    ratio = snapshot.get("ratio") or f"{width // common}:{height // common}"
    meta = {
        "sourceImageId": im["id"], "sha256": digest, "sourceSteps": snapshot.get("steps"),
        "steps": steps, "denoise": denoise, "cfg": r.cfg, "seed": seed,
        "mode": plan["mode"], "edge": plan["edge"], "box": [plan["x"], plan["y"], plan["w"], plan["h"]],
        "sample": [plan["sw"], plan["sh"]], "feather": int(r.feather),
        "mask": mask_rel, "maskSha256": mask_digest, "area": round(area, 5),
    }
    snap = _derived_base(snapshot)
    if prompt_text != original_prompt:
        # 手动重写的局部描述是实际提交文本，不再包含原模板的自动注入规则。
        snap.update(prefix="", suffix="", pre="", post="", injectedTriggers=[], injectTrigger=False,
                    rawPrompt=prompt_text, syntaxWarnings=[])
    if neg_text != original_negative:
        snap["rawNegative"] = neg_text
    snap.update(seed=seed, bw=width, bh=height, fw=width, fh=height, stage2w=width, stage2h=height,
                outW=width, outH=height, ratio=ratio, workflow=graph, frozen_at=now(),
                derived_from_image=im["id"], steps=steps, denoise=denoise, up=1, upMode="direct",
                upPasses=1, inpaint=meta, finalPrompt=prompt_text,
                negative=neg_text, finalNegative=neg_text)
    snap = effective_snapshot(snap)
    meta = snap["inpaint"]
    cfg_hash = core.sha(json.dumps([im["id"], graph, mask_digest], sort_keys=True))
    cfg_hash = _derived_output(snap, core.effective_settings(target_batch), cfg_hash)
    name = f"局部重绘 · 作品{im['id']} · {prompt_text}"[:100]
    source_info = {"origin": "inpaint", **meta}
    created, existing = [], []
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,)).fetchone():
            raise HTTPException(404, "目标批次不存在或已归档")
        if not c.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone():
            raise HTTPException(404, "作品已删除")
        found = c.execute("SELECT id FROM tasks WHERE batch_id=? AND cfg_hash=? AND status<>'cancelled' LIMIT 1",
                          (target_batch, cfg_hash)).fetchone()
        if found:
            existing.append(found["id"])
        else:
            idx = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?",
                            (target_batch,)).fetchone()[0]
            created.append(c.execute(
                "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,w,h,status,snapshot,cfg_hash,creation_source,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
                (target_batch, idx, name, prompt_text, neg_text, ratio, seed, width, height,
                 json.dumps(snap, ensure_ascii=False), cfg_hash,
                 json.dumps(source_info, ensure_ascii=False), now())).lastrowid)
    if created:
        SCH.broadcast({"type": "state"})
    return ok(tasks=created, existing=existing, batch=target_batch, seed=seed,
              box=meta["box"], sample=meta["sample"])


class HiresPlanReq(HiresScaleReq):
    width: int = Field(ge=64, le=HIRES_AI_MAX)
    height: int = Field(ge=64, le=HIRES_AI_MAX)
    upMax: int = 4096


def _plan_hires(width, height, r: HiresScaleReq, cap):
    ai = r.mode in core.UPSCALE_ENGINES or r.mode == "localpaint"
    try:
        plan = hires_plan(width, height, r.scale, r.rounds, r.mode,
                          HIRES_AI_MAX if ai else cap, long_edge=r.longEdge)
    except ValueError as e:
        raise HTTPException(422, str(e))
    w, h = plan["outW"], plan["outH"]
    safe = None
    if not ai and r.large == "safe" and (max(w, h) > 2880 or w * h > 4_200_000):
        safe = hires_safe_size(w, h)
    if safe and plan["rounds"] > 1:
        raise HTTPException(422, "安全分辨率放大只支持 1 轮，请把「轮次」设为 1（先安全尺寸重采样，再放大到目标）")
    return plan, safe


@app.post("/api/images/hires-plan")
def preview_hires(r: HiresPlanReq):
    """与提交共用尺寸及安全采样规划，不访问数据库，不写文件。"""
    plan, safe = _plan_hires(r.width, r.height, r, r.upMax)
    size = [plan["outW"], plan["outH"]]
    return ok(size=size, sample=[safe["w"], safe["h"]] if safe else size,
              safe=bool(safe), targets=plan["targets"], scale=plan["scale"],
              tiles=plan.get("tileLayout", {}).get("count", 1))


@app.post("/api/images/hires-upload")
def hires_upload(file: UploadFile = File(...), params: str = Form(..., max_length=8192)):
    """直接用外部像素创建放大任务，不导入原图、文件名或图片中的工作流。"""
    try:
        r = HiresUploadReq.model_validate_json(params)
    except ValueError as exc:
        raise HTTPException(422, "外部图片放大参数无效，请选择目标批次和支持的放大模式") from exc
    return _queue_hires(r, {}, upload=file)


@app.post("/api/images/{image_id}/hires")
def hires_image(image_id: int, r: HiresReq):
    """后置二采：以完成作品为起点放大重采样（独立任务，不重跑首采、不改提示词）。"""
    im = DB.q("SELECT i.*, t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id WHERE i.id=?",
              (image_id,), one=True)
    if not im:
        raise HTTPException(404, "作品不存在")
    return _queue_hires(r, im)


def _queue_localpaint(r, im, upload, source, batch, settings):
    """Keep recognition outside the DB transaction. Never forward an imported workflow."""
    root = core.upscale_root()
    status = local_paint.status(root, core.COMFY)
    if not status["ready"]:
        raise HTTPException(409, status["message"])
    opts = (r.paint or local_paint.Options()).model_dump()
    if opts["protect"] and not any(opts[k] for k in ("hair", "face", "eyes", "fabric")):
        raise HTTPException(422, "请至少选择一个精绘区域，或关闭背景保护以精绘场景")
    external = upload is not None
    if external and opts["loraMode"] == "source":
        opts["loraMode"] = "none"
    try:
        cfg = local_paint.recipe(source, settings, opts, external)
        checks = [(key, cfg[key]) for key in ("unet", "clip", "vae")]
        checks.extend(("lora", l["name"]) for l in cfg["loras"])
        missing = [n for key, n in checks if core.model_status(key, n)["status"] != "ok"]
        if missing:
            raise HTTPException(409, "本机模型缺失或暂时无法识别：" + "、".join(missing))
        if external:
            pixels, ref = image_input.prepare(upload.file, 0, hires=True)
            out_dir = settings.get("outDir") or core.DEFAULTS["outDir"]
        else:
            path = _safe(im["path"], roots=_allowed_file_roots())
            if max(int(im.get("w") or 0), int(im.get("h") or 0)) > 8192:
                raise ValueError("原画级精绘请使用长边不超过 8192 px 的原图")
            with open(path, "rb") as stream:
                pixels, ref = image_input.prepare(stream, 0, hires=True)
            if (im.get("w"), im.get("h")) != (ref["fromW"], ref["fromH"]):
                raise ValueError("源文件尺寸与作品记录不一致")
            out_dir = os.path.dirname(path)
        plan, _ = _plan_hires(ref["fromW"], ref["fromH"], r, HIRES_AI_MAX)
        original = source.get("seed")
        if type(original) is not int or not (0 <= original < 2**63):
            original = int(im.get("seed") or 0)
        seed = (core.random_seed({original}) if r.seedMode == "new"
                else r.seed if r.seedMode == "fixed" else original)
        if type(seed) is not int or not (0 <= seed < 2**63):
            raise ValueError("固定种子必须为非负 63 位整数")
        prompt = str(source.get("finalPrompt") or source.get("rawPrompt") or im.get("prompt") or "")
        image_id = im.get("id")
        w, h = plan["outW"], plan["outH"]
        prefix = f"studio/paint_{image_id or 'external'}_{max(w, h)}"
        graph, mask, extra = local_paint.prepare(cfg, pixels, ref, plan, opts, prompt, seed, root, prefix)
        _check_upscale_graph(graph)
        image_input.stage(root, pixels, ref, hires=True)
        image_input.stage(root, mask, dict(input=extra["maskInput"], sha256=extra["maskSha256"]), hires=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(409, f"无法读取或暂存精绘输入：{exc}") from exc
    meta = dict(sourceImageId=image_id, external=external, sha256=ref["sha256"], input=ref["input"],
                fromW=ref["fromW"], fromH=ref["fromH"], mode="localpaint", scaleMode="localpaint",
                w=w, h=h, safe=None, scale=plan["scale"], rounds=1, targets=plan["targets"],
                sample=[w, h], longEdge=r.longEdge, seed=seed, model=cfg["unet"], vae=cfg["vae"],
                finalModel=kandinsky.MODEL, **extra)
    if "tileLayout" in plan:
        meta["tileLayout"] = plan["tileLayout"]
    d = math.gcd(w, h)
    snap = effective_snapshot(dict(**cfg, seed=seed, bw=ref["fromW"], bh=ref["fromH"], fw=w, fh=h,
                 stage2w=w, stage2h=h, outW=w, outH=h, ratio=source.get("ratio") or f"{w//d}:{h//d}",
                 workflow=graph, frozen_at=now(), derived_from_image=image_id, rawPrompt=prompt,
                 finalPrompt=prompt, negative=local_paint.NEGATIVE, finalNegative=local_paint.NEGATIVE,
                 disableNeg=False, up=1, upMode="direct", upPasses=1, hires=meta, outDir=out_dir,
                 sharpen=0, snapshot_version=4))
    identity = [image_id, graph, ref["sha256"], opts]
    # Finishing runs outside the Comfy graph. Never deduplicate a new request
    # against a pre-cleanup task, or one with different protected areas.
    if extra["paint"].get("cleanSchema"):
        identity.append([extra["paint"]["cleanSchema"],
                         [r["skinGuide"] for r in extra["paint"]["regions"] if r.get("skinGuide")]])
    return _insert_hires(r, snap, plan, identity, batch, settings, prompt, local_paint.NEGATIVE)


def _queue_hires(r: HiresReq, im: dict, *, upload: UploadFile | None = None):
    image_id = im.get("id")
    try:
        snapshot = json.loads(im.get("snapshot") or "{}")
    except ValueError:
        snapshot = {}
    engine = core.UPSCALE_ENGINES.get(r.mode)
    if not isinstance(snapshot, dict):
        snapshot = {}
    source_wf = snapshot.get("workflow")
    if not engine and r.mode != "localpaint" and (not isinstance(source_wf, dict) or not source_wf
            or any(not snapshot.get(k) for k in ("unet", "clip", "vae"))):
        raise HTTPException(422, "该作品缺少完整的生成快照，无法后置二采")
    target_batch = int(r.batch or im.get("batch_id") or 0)
    if not DB.q("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,), one=True):
        raise HTTPException(404, "目标批次不存在或已归档")
    target_settings = core.effective_settings(target_batch)
    if r.mode == "localpaint":
        return _queue_localpaint(r, im, upload, snapshot, target_batch, target_settings)
    if upload is not None:
        try:
            pixels, external = image_input.prepare(upload.file, 0, hires=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        width, height = external["fromW"], external["fromH"]
        src_stage, digest = external["input"], external["sha256"]
        out_dir = target_settings.get("outDir") or core.DEFAULTS["outDir"]
    else:
        path = _safe(im["path"], roots=_allowed_file_roots())
        from hires_tiles import open_large
        try:
            with open_large(path) as original:
                width, height = original.size
                extension = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(original.format)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "放大源图需为有效的 64–16384 像素静态 PNG、JPEG 或 WebP") from exc
        if not extension or (not engine and max(width, height) > 4096):
            raise HTTPException(422, "源图格式或尺寸超出后置二采范围")
        if (im.get("w"), im.get("h")) != (width, height):
            raise HTTPException(422, "源文件尺寸与作品记录不一致")
        digest = _review_digest(path)
        src_stage = f"studio_hires/src_{digest[:16]}{extension}"
        out_dir = os.path.dirname(path)
    prompt_text = str(snapshot.get("finalPrompt") or snapshot.get("rawPrompt") or im.get("prompt") or "").strip()
    if not prompt_text and not engine:
        raise HTTPException(422, "源作品缺少提示词快照，无法二采")
    color, color_args = {}, {}
    if engine:
        # 源图像素是唯一输入。即使历史快照已丢失或源模型已卸载也能放大。
        source_wf = {}
        plan, safe = _plan_hires(width, height, r, HIRES_AI_MAX)
        if engine is seedvr2:
            # 仅显式填写的字段覆盖目标批次；不能用 or 丢掉合法的 0%。
            overrides = {k: getattr(r, k) for k in core.SEEDVR_KEYS if k in r.model_fields_set}
            color = _seedvr_values({**target_settings, **overrides})
            color_args = {"seedvr_color": color["seedvrColor"], "seedvr_strength": color["seedvrStrength"]}
            steps, cfg, denoise, denoise2 = seedvr2.STEPS, seedvr2.CFG, 1.0, 1.0
            sampler, scheduler = seedvr2.SAMPLER, seedvr2.SCHEDULER
        else:
            steps = cfg = denoise = denoise2 = sampler = scheduler = None
    else:
        snapshot = effective_snapshot(snapshot)
        plan, safe = _plan_hires(width, height, r, snapshot.get("upPassMax") or 4096)
        steps = int(r.steps if r.steps is not None else (snapshot.get("upSteps") or snapshot.get("steps") or 8))
        steps = max(4, min(40, steps))
        denoise = round(float(r.denoise), 3)
        denoise2 = round(float(r.denoise2 if r.denoise2 is not None else max(0.2, denoise * 0.72)), 3)
        cfg = r.cfg if r.cfg is not None else snapshot.get("upCfg", snapshot.get("cfg"))
        cfg = float(cfg) if cfg is not None and cfg != "" else None
        sampler = r.sampler or snapshot.get("upSampler") or snapshot.get("sampler")
        scheduler = r.scheduler or snapshot.get("upScheduler") or snapshot.get("scheduler")
    if engine is kandinsky:
        seed = None  # ImageSR 不调用采样器或接受随机种子。
    elif r.seedMode == "fixed":
        if r.seed is None:
            raise HTTPException(422, "固定种子需要提供 seed")
        seed = int(r.seed)
    elif engine and r.seedMode == "keep":
        seed = snapshot.get("seed")
        if type(seed) is not int or not 0 <= seed < 2**63:
            seed = max(0, int(im.get("seed") or 0))
    elif r.seedMode == "new" or type(snapshot.get("seed")) is not int:
        seed = core.random_seed({snapshot.get("seed")})
    else:
        seed = int(snapshot["seed"])
    neg_text = "" if engine else _final_negative(snapshot, im.get("neg"))

    try:
        prefix = f"studio/hires_{image_id or 'external'}_{max(plan['outW'], plan['outH'])}"
        sample_plan = dict(plan)
        if safe:
            sample_plan["targets"] = [{"w": int(safe["w"]), "h": int(safe["h"])}]
        graph = build_hires_workflow(
            source_wf, src_stage, sample_plan, seed, denoise, denoise2, steps, cfg, prefix,
            sampler=sampler, scheduler=scheduler,
            final_w=plan["outW"] if safe else None, final_h=plan["outH"] if safe else None,
            negative_text=neg_text, disable_negative=bool(snapshot.get("disableNeg")), **color_args)
        _check_upscale_graph(graph)
        if upload is not None:
            image_input.stage(core.upscale_root(), pixels, external, hires=True)
        else:
            comfy_input = os.path.realpath(os.path.join(core.upscale_root(), "input"))
            folder = _review_dir(comfy_input, "studio_hires")
            os.makedirs(folder, exist_ok=True)
            _review_copy(path, os.path.join(comfy_input, src_stage), digest)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except OSError as e:
        raise HTTPException(500, f"准备二采输入失败：{e}")

    rational = math.gcd(plan["outW"], plan["outH"]) or 1
    ratio = snapshot.get("ratio") or f"{plan['outW'] // rational}:{plan['outH'] // rational}"
    meta = {
        "sourceImageId": image_id, "sha256": digest, "fromW": width, "fromH": height,
        "scale": plan["scale"], "rounds": plan["rounds"], "scaleMode": plan["mode"],
        "sourceParams": {key: snapshot.get(key) for key in
                         ("steps", "cfg", "sampler", "scheduler", "denoise", "seed")},
        "targets": plan["targets"], "w": plan["outW"], "h": plan["outH"],
        "denoise": denoise, "denoise2": denoise2, "steps": steps, "cfg": cfg,
        "sampler": sampler, "scheduler": scheduler, "seed": seed,
        "mode": "safe" if safe else plan["mode"],
        "safe": safe,
        "sample": [int(safe["w"]), int(safe["h"])] if safe else [plan["outW"], plan["outH"]],
    }
    if r.longEdge is not None:
        meta["longEdge"] = r.longEdge
    if "tileLayout" in plan:
        meta["tileLayout"] = plan["tileLayout"]
    if upload is not None:
        meta.update(external=True, input=src_stage)
    if engine:
        # 不把源图的 LoRA、触发词或模型链记为本次实际挂载，来源由 sourceImageId 关联。
        snap = dict(unet=engine.MODEL, vae=engine.VAE, clip=None, loras=[], loraMode="none",
                    rawPrompt=prompt_text, finalPrompt=prompt_text, negative="", finalNegative="",
                    disableNeg=True, snapshot_version=4)
        meta.update(model=engine.MODEL, vae=engine.VAE, **color)
        if engine is kandinsky:
            meta["nativeScale"] = kandinsky.native_scale(graph)
    else:
        snap = _derived_base(snapshot)
    snap.update(seed=seed, bw=width, bh=height, fw=plan["outW"], fh=plan["outH"],
                stage2w=plan["outW"], stage2h=plan["outH"], outW=plan["outW"], outH=plan["outH"],
                ratio=ratio, workflow=graph, frozen_at=now(), derived_from_image=image_id,
                steps=steps, denoise=denoise, up=1, upMode="direct", upPasses=1, hires=meta,
                outDir=out_dir,  # 画廊作品保存在源图旁；外部图片使用目标批次输出目录。
                sharpen=0)                      # 二采不再额外做全局锐化变体（噪点会被放大）
    snap = effective_snapshot(snap)
    identity = [image_id, graph, digest]
    if color:
        identity.append(color)
    return _insert_hires(r, snap, plan, identity, target_batch, target_settings, prompt_text, neg_text)


def _insert_hires(r, snap, plan, identity, target_batch, target_settings, prompt_text, neg_text):
    meta = snap["hires"]
    image_id, safe = meta["sourceImageId"], meta.get("safe")
    ratio, seed = snap["ratio"], snap.get("seed")
    cfg_hash = core.sha(json.dumps(identity, sort_keys=True))
    cfg_hash = _derived_output(snap, target_settings, cfg_hash)
    label = {"seedvr2": "SeedVR2 放大", "kandinsky": "Kandinsky 放大",
             "localpaint": "原画级精绘"}.get(r.mode, "后置二采")
    if r.mode == "localpaint" and meta["paint"].get("microSchema"):
        label += f" · 虹膜微距 {meta['paint']['micro']}%"
    source_label = f"作品{image_id}" if image_id is not None else "外部图片"
    size_label = f"长边 {r.longEdge}px" if r.longEdge else f"×{plan['scale']}"
    name = f"{label} · {source_label} · {size_label}"[:100]
    source_info = {"origin": "hires", **meta}
    created, existing = [], []
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,)).fetchone():
            raise HTTPException(404, "目标批次不存在或已归档")
        if image_id is not None and not c.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone():
            raise HTTPException(404, "作品已删除")
        found = c.execute("SELECT id FROM tasks WHERE batch_id=? AND cfg_hash=? AND status<>'cancelled' LIMIT 1",
                          (target_batch, cfg_hash)).fetchone()
        if found:
            existing.append(found["id"])
        else:
            idx = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?",
                            (target_batch,)).fetchone()[0]
            created.append(c.execute(
                "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,w,h,status,snapshot,cfg_hash,creation_source,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
                (target_batch, idx, name, prompt_text, neg_text, ratio, seed, plan["outW"], plan["outH"],
                 json.dumps(snap, ensure_ascii=False), cfg_hash,
                 json.dumps(source_info, ensure_ascii=False), now())).lastrowid)
    if created:
        SCH.broadcast({"type": "state"})
    result = ok(tasks=created, existing=existing, batch=target_batch, seed=seed,
                size=[plan["outW"], plan["outH"]], rounds=plan["rounds"], scale=plan["scale"],
                safe=bool(safe), sample=meta["sample"])
    if r.mode == "localpaint":
        result["paint"] = dict(faces=meta["paint"]["faces"], regions=len(meta["paint"]["regions"]),
                               loras=len(snap["loras"]))
    return result


@app.get("/api/gallery/regen-policy")
def regen_policy():
    row = DB.q("SELECT id FROM batches WHERE name=? AND COALESCE(archived,0)=0 ORDER BY id LIMIT 1",
               (REGEN_BATCH_NAME,), one=True)
    batch = row["id"] if row else 0
    return ok(batch=batch, stripMetadata=bool(core.effective_settings(batch).get("stripMetadata")))


@app.post("/api/images/refine-favorites")
def refine_favorites(r: RefineFavoritesReq):
    target_batch = _regen_batch() if r.mode == "regen" else r.batch
    if not DB.q("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,), one=True):
        raise HTTPException(404, "目标批次不存在或已归档")
    ids = list(dict.fromkeys(r.ids))
    images = {row["id"]: row for row in DB.q(
        "SELECT i.*,t.name FROM images i LEFT JOIN tasks t ON t.id=i.task_id "
        "WHERE i.id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}
    roots = _allowed_file_roots()
    comfy_input = os.path.realpath(os.path.join(core.COMFY_ROOT, "input"))
    # 步数：显式传入 > 目标批次覆盖 > 全局设置 > 16；强度固定默认 0.25（低强度重绘）
    steps, denoise = _refine_params(target_batch, r.steps, r.denoise)
    output_settings = core.effective_settings(target_batch)
    candidates, skipped, created, existing = [], [], [], []
    for iid in ids:
        im = images.get(iid)
        if not im or not im.get("fav"):
            skipped.append({"id": iid, "reason": "作品不存在或未收藏"})
            continue
        try:
            snap, key, name, source, stage, digest = _favorite_refine_plan(
                im, r.edge, roots, steps, denoise, r.mode)
            key = _derived_output(snap, output_settings, key)
            if stage:                      # 从零重绘不需要把原图送进 ComfyUI input
                folder = _review_dir(comfy_input, "studio_refine")
                os.makedirs(folder, exist_ok=True)
                _review_copy(source, os.path.join(comfy_input, stage), digest)
            candidates.append((iid, snap, key, name))
        except HTTPException as e:
            skipped.append({"id": iid, "reason": str(e.detail)})
        except (OSError, ValueError, KeyError, TypeError) as e:
            skipped.append({"id": iid, "reason": str(e)})
    with DB.lock, DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM batches WHERE id=? AND COALESCE(archived,0)=0", (target_batch,)).fetchone():
            raise HTTPException(404, "目标批次不存在或已归档")
        idx = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?", (target_batch,)).fetchone()[0]
        for iid, snap, key, name in candidates:
            if not c.execute("SELECT 1 FROM images WHERE id=? AND fav=1", (iid,)).fetchone():
                skipped.append({"id": iid, "reason": "作品已取消收藏或删除"})
                continue
            found = c.execute("SELECT id FROM tasks WHERE batch_id=? AND cfg_hash=? AND status<>'cancelled' LIMIT 1",
                              (target_batch, key)).fetchone()
            if found:
                existing.append(found["id"])
                continue
            source_info = {"origin": "regen" if r.mode == "regen" else "refine", **snap["refine"]}
            created.append(c.execute(
                "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,w,h,status,snapshot,cfg_hash,creation_source,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
                (target_batch, idx + len(created), name, snap.get("rawPrompt", snap.get("finalPrompt", "")),
                 snap.get("rawNegative", snap.get("negative", "")), snap["ratio"], snap["seed"], snap["fw"], snap["fh"],
                 json.dumps(snap, ensure_ascii=False), key, json.dumps(source_info), now())).lastrowid)
    if created:
        SCH.broadcast({"type": "state"})
    return ok(tasks=created, existing=existing, skipped=skipped, batch=target_batch, stripMetadata=bool(output_settings.get("stripMetadata")))


def _safe_roots():
    return [os.path.realpath(core.OUT_ROOT)]


def _allowed_file_roots():
    roots = _safe_roots()
    try:
        out = (core.DB.get_settings().get("outDir") or "").strip()
        if out:
            roots.append(os.path.realpath(out))          # 空值绝不等于当前目录
        roots.append(os.path.realpath(core.SAMPLES))
    except Exception:
        pass
    return [r for r in roots if r and os.path.abspath(r) != os.path.abspath(os.getcwd())]


def _safe(p: str, must_exist=True, *, roots=None) -> str:
    """所有本地文件操作统一白名单校验（输出根目录 / 配置的输出目录 / 样图目录）。"""
    if not p:
        raise HTTPException(400, "缺少路径")
    if roots is None:
        roots = _allowed_file_roots()
    fp = os.path.realpath(p)
    if not any(fp == r or fp.startswith(r + os.sep) for r in roots if r):
        raise HTTPException(403, "路径不在允许的目录内")
    if must_exist and not os.path.exists(fp):
        raise HTTPException(404, "文件不存在")
    return fp


def _file_rows(ids):
    return DB.q("SELECT id,path,thumb FROM images WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
                (json.dumps(ids),))


@app.post("/api/export")
def export(r: ExportReq):
    ids = list(dict.fromkeys(r.ids))
    if not ids:
        raise HTTPException(400, "未选择作品")
    roots = _allowed_file_roots()
    if r.dest.strip():
        dest = _safe(r.dest.strip(), must_exist=False, roots=roots)
        os.makedirs(dest, exist_ok=True)
    else:
        os.makedirs(OUT_ROOT, exist_ok=True)
        dest = tempfile.mkdtemp(prefix=time.strftime("export_%Y%m%d_%H%M%S_"), dir=OUT_ROOT)
    by_id = {x['id']: x for x in _file_rows(ids)}
    files, failed = [], []
    for iid in ids:
        try:
            if iid not in by_id:
                raise ValueError('记录不存在')
            src = _safe(by_id[iid]['path'], roots=roots)
            name = studio_files.export_one(src, dest, iid, r.private)
            files.append(dict(id=iid, name=name))
        except Exception as e:
            failed.append(dict(id=iid,error=str(getattr(e,'detail',e))))
    return ok(exported=len(files), dest=dest, private=r.private, files=files, failed=failed)


@app.post("/api/share/export")
def export_private(r: ExportReq):
    return export(ExportReq(ids=r.ids, private=True))


@app.get("/api/share/png")
def share_png(id: int):
    from fastapi.responses import Response
    row = DB.q("SELECT path FROM images WHERE id=?", (id,), one=True)
    if not row:
        raise HTTPException(404, "作品不存在")
    try:
        data = studio_files.as_private(_safe(row["path"]))
    except (OSError, ValueError) as e:
        raise HTTPException(422, str(e))
    return Response(data, media_type='image/png', headers={"Cache-Control":"no-store"})


@app.post("/api/share/inspect")
def inspect_png(r: ExportReq):
    from pathlib import Path
    roots = _allowed_file_roots()
    rows = {x['id']: x for x in _file_rows(r.ids)}
    items = []
    for iid in dict.fromkeys(r.ids):
        try:
            path = _safe(rows.get(iid,{}).get('path'), roots=roots)
            raw = Path(path).read_bytes()
            from png_privacy import strip_png
            clean = strip_png(raw)
            with Image.open(io.BytesIO(clean)) as im:
                im.load()
            with Image.open(io.BytesIO(raw)) as im:
                fields = set(getattr(im,'text',{}))
            known = fields.intersection({'prompt','workflow','parameters','krea_studio','krea_workflow',
                                         'prompt_positive','prompt_negative','Comment','Description'})
            items.append(dict(id=iid,status='clean' if clean==raw else 'recipe' if known else 'extra'))
        except Exception as e:
            items.append(dict(id=iid,status='error',error=str(getattr(e,'detail',e))))
    return ok(items=items)


@app.get("/api/gallery/same-prompt")
def same_prompt(id: int):
    """Match the source text before per-recipe trigger injection, never return prompt text in this list."""
    row = DB.q("SELECT i.prompt, t.prompt raw FROM images i LEFT JOIN tasks t ON i.task_id=t.id WHERE i.id=?",
               (id,),one=True)
    if not row:
        raise HTTPException(404, "作品不存在")
    raw = (row['raw'] or '').strip()
    prompt = raw or (row['prompt'] or '').strip()
    if not prompt:
        return ok(items=[],more=False)
    field = "t.prompt" if raw else "i.prompt"
    items = DB.q("SELECT i.id,i.rating,i.fav,i.seed FROM images i LEFT JOIN tasks t ON i.task_id=t.id "
                 f"WHERE i.id<>? AND trim({field})=? ORDER BY i.rating DESC,i.fav DESC,i.id DESC LIMIT 81", (id,prompt))
    return ok(items=items[:80],more=len(items)>80)


@app.post("/api/gallery/similar")
def similar_images(r: ExportReq):
    rows = _file_rows(r.ids) if r.ids else DB.q("SELECT id,path,thumb FROM images ORDER BY id DESC")
    return ok(**studio_files.similar(rows, _safe, _allowed_file_roots()))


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
    if params.get("upMode") == "seedvr2":
        patch.update(upMode="seedvr2", upPasses=2, **_seedvr_values(params, legacy=True))
        for key in ("upSteps", "upDen", "upCfg", "upSampler", "upScheduler"):
            patch.pop(key, None)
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
    if p.get("selectFile"):
        selected = _safe(p["selectFile"], must_exist=False)
        if not os.path.isdir(path) or os.path.normcase(os.path.dirname(selected)) != os.path.normcase(path):
            raise HTTPException(400, "只能定位所打开目录内的文件")
        if os.name == "nt" and os.path.isfile(selected):
            explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
            command = f'{subprocess.list2cmdline([explorer])} /select,"{selected}"'
            try:
                subprocess.Popen(command, executable=explorer)
                return ok()
            except OSError:
                pass
    os.startfile(path)  # noqa: 本机，仅白名单目录
    return ok()


# ------------------------------------------------------------------ 静态
DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")


@app.get("/")
def index():
    dist_index = os.path.join(DIST, "index.html")
    if os.path.isfile(dist_index):
        return FileResponse(dist_index)
    legacy = os.path.join(STATIC, "studio.html")
    if os.path.isfile(legacy):        # 本地开发：旧单文件版仍可直接用
        return FileResponse(legacy)
    from fastapi.responses import HTMLResponse
    return HTMLResponse(
        "<h1>Studio 前端尚未构建</h1>"
        "<p>在仓库根目录执行：<code>cd web &amp;&amp; npm ci &amp;&amp; npm run build</code>，"
        "然后刷新本页。</p>", status_code=503)


@app.get("/v1")
def index_v1():
    """旧的单文件界面；开源仓库不附带，缺失时给出说明。"""
    legacy = os.path.join(STATIC, "studio.html")
    if os.path.isfile(legacy):
        return FileResponse(legacy)
    from fastapi.responses import HTMLResponse
    return HTMLResponse("<p>旧单文件界面未包含在仓库中，请使用 / 的新版界面。</p>", status_code=404)


if os.path.isdir(os.path.join(DIST, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")
os.makedirs(STATIC, exist_ok=True)      # 交付包里可能没带空目录，避免启动即崩
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _startup():
    SCH.reconcile()
    # 后台先探一次 ComfyUI：离线时尽早进入熔断，首屏不用逐项等超时
    import threading
    threading.Thread(target=core.comfy_alive, daemon=True).start()
    # 后台预热英文作者说明的中文译文，打开 LoRA 挂载管理时直接看到中文
    threading.Thread(target=tr.prewarm, daemon=True).start()
