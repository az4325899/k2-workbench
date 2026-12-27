# -*- coding: utf-8 -*-
"""
Krea Studio 后端 —— SQLite 持久化任务调度 + ComfyUI 客户端 + 静态前端。

设计说明（选型理由）：
  * 本机 venv 没有 FastAPI/uvicorn，而 ComfyUI 共用同一个 venv，不宜擅自装包；
    因此用标准库 http.server + sqlite3 + threading，零新增依赖，单机单用户足够。
  * 任务状态机与参数快照全部落库；浏览器刷新/关闭不影响执行，服务重启后可对账恢复。
  * 只监听 127.0.0.1，CORS 仅允许本机同源。

端口：8788（旧的 8777 千问/克雷亚台继续保留，互不影响）
"""
from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import random
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image
import kandinsky
import seedvr2
from lora_rules import (  # noqa: E402
    lora_category, lora_compat, lora_match, compatible_loras, build_pool, lora_pool_diag,
    mulberry32, resolve_group_loras, resolve_loras, set_compat_resolver)
from prompt_syntax import expand_prompt  # noqa: E402
from workflow_builder import (  # noqa: E402
    build_workflow, extreme_canvas, MIN_UP_STEPS, validate_upscale, pass_plan, pass_final_size)

from paths import HERE, WS, COMFY_ROOT, LORA_DIR  # noqa: E402

DATA = os.path.join(HERE, "data")
STATIC = os.path.join(HERE, "static")
DB = os.environ.get("STUDIO_DB") or os.path.join(DATA, "studio.db")
SCHEMA_VERSION = 5      # 每次改表结构就 +1；迁移按版本号判断，避免重复 ALTER
COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")

# 两种图片放大引擎的权重仅用于放大，不能作为首采文生图模型。
UPSCALE_ENGINES = {"seedvr2": seedvr2, "kandinsky": kandinsky}
UPSCALE_MODELS = tuple(engine.MODEL for engine in UPSCALE_ENGINES.values())
UPSCALE_VAES = tuple(engine.VAE for engine in UPSCALE_ENGINES.values())
SEEDVR_KEYS = ("seedvrColor", "seedvrStrength")


def seedvr_color_settings(values: dict, *, legacy=False) -> dict:
    """新任务默认小波校色；旧作品未记录校色时按原来的关闭状态复用。"""
    nested = values.get("seedvr2")
    if isinstance(nested, dict):
        values = {**nested, **values}
    mode, strength = seedvr2.color_settings(
        values.get("seedvrColor", "none" if legacy else seedvr2.DEFAULT_COLOR),
        values.get("seedvrStrength", seedvr2.DEFAULT_STRENGTH))
    return {"seedvrColor": mode, "seedvrStrength": strength}


def check_upscale_graph(graph: dict):
    for engine in UPSCALE_ENGINES.values():
        engine.check_graph(graph, COMFY)
    if any(isinstance(n, dict) and n.get("class_type") == "SplitImageToTileList" for n in graph.values()):
        try:
            node = comfy_probe("/object_info/SplitImageToTileList", timeout=4).get("SplitImageToTileList", {})
        except Exception as exc:
            raise ValueError("无法读取 ComfyUI 大图分块节点，请检查连接后重试") from exc
        fields = node.get("input", {}).get("required", {})
        if not {"image", "tile_width", "tile_height", "overlap"}.issubset(fields):
            raise ValueError("当前 ComfyUI 缺少 SplitImageToTileList 分块节点，请更新 ComfyUI 或使用 4096 以内的尺寸")


def upscale_metadata(snap: dict) -> dict:
    """只返回本轮实际使用的图片放大引擎，避免继承来源图的配方。"""
    mode = snap.get("upMode")
    if mode in UPSCALE_ENGINES and isinstance(snap.get(mode), dict):
        fields = {"upMode": mode, mode: snap[mode]}
        if mode == "seedvr2":
            fields.update({k: snap[k] for k in SEEDVR_KEYS if k in snap})
        return fields
    return {}


OUT_ROOT = os.environ.get("STUDIO_OUT_DIR") or os.path.join(WS, "output")
# 备注/样图允许两处：工程根目录，或打包后的 legacy/data（交付包结构）
def _pick(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return paths[0]


LORA_NOTES = _pick([os.path.join(WS, "lora_notes.json"),
                    os.path.join(WS, "legacy", "data", "lora_notes.json")])
SAMPLES = _pick([os.path.join(WS, "lora_samples"),
                 os.path.join(WS, "legacy", "lora_samples")])

OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

DEFAULTS = {
    "unet": "krea2_turbo_int8_convrot.safetensors",
    "clip": "qwen3vl_4b_int8_convrot.safetensors",
    "clipType": "krea2",
    "vae": "qwen_image_vae.safetensors",
    "steps": 8,
    "cfg": 1.0,
    "sampler": "euler",
    "scheduler": "simple",
    "denoise": 1.0,
    "up": 2,
    "upSteps": 8,
    "upDen": 0.42,
    "upMax": 2816,
    "upMode": "latent",      # latent=二次采样重绘 | seedvr2 / kandinsky=图片放大 | direct=直出
    "seedvrColor": seedvr2.DEFAULT_COLOR,
    "seedvrStrength": seedvr2.DEFAULT_STRENGTH,
    "upPasses": 2,           # 总采样轮次：2=基图+二阶段；3/4=在二阶段结果上继续放大重采样
    "upPassFactor": 1.35,    # 每追加一轮的放大倍数
    "upPassDenoise": 0.3,    # 追加轮次的重绘幅度
    "upPassSteps": 8,        # 追加轮次的采样步数
    "upPassMax": 4096,       # 追加后长边上限（超过则拒绝，避免 8G 显存直接爆）
    "universalNeg": "",      # 通用反向提示词：任务自身没写反向时用它
    "pxScale": 1.0,
    "ratio": "2:3",
    "outW": 0,               # >0 且 outH>0 时直接作为最终输出尺寸，忽略比例与基图倍率
    "outH": 0,
    "pre": "",
    "post": "",
    "loraMode": "random",       # none | fixed | random | custom_pool | core_aux | combo
    "loraPool": "all_krea",     # all_krea | custom | category | workflow | all
    "loraCategory": "官方风格",
    "loraMin": 2,
    "loraMax": 3,
    "loraWMin": 0.45,
    "loraWMax": 0.60,
    "loraWSumMax": 1.8,
    "loraFixed": [],            # [{name, weight, clipWeight}]
    "loraPicks": [],            # custom pool
    "loraCore": [],             # core_aux: 必选
    "loraAux": [],              # core_aux: 随机池
    "loraExclude": [],
    "loraGroups": [],        # 分类型随机：[{category, members[], min, max}]，只从各自成员里抽
    "loraSeed": 0,              # 0=跟随任务 seed
    "injectTrigger": False,
    "sharpen": 30,
    "stripMetadata": False,     # 配方混淆：仅保留本地画廊快照，不把配方写入成图
    "outDir": os.path.join(OUT_ROOT, "studio"),
    "maxRetry": 2,
    "skipExisting": False,      # 断点续跑：仅在证据链确认「同任务同参数已出图」时跳过
    "vramPolicy": "auto",   # auto | performance | lowvram
    # ---- ComfyUI 启动器（留空=自动探测；不覆盖用户已有实例）
    "comfyDir": "",
    "loraDir": "",           # 留空=用 ComfyUI 下的 models/loras；启动时由 launcher 应用
    "comfyArgs": "--lowvram --preview-method auto",
    "loraCombos": [],
    "loraPresets": [],        # LoRA 组预设：[{id,name,items:[{name,weight,clipWeight}]}]
    # ---- 模型资源中心（Civitai）
    "civitaiProxyMode": "system",      # system | custom | none
    "civitaiProxy": "",
    "civitaiTimeout": 25,
    "downloadConcurrency": 1,
    "downloadSpeedLimit": 0,           # MB/s，0=不限
    "loraInstallDir": "",              # 空=ComfyUI models/loras
    "civitaiNsfw": "None",             # None | Soft | Mature
    "autoPullSamples": True,
}


# 未单独设定的二采参数须跟随主采，不能把固定值或 None 填入 DEFAULTS。
SETTING_KEYS = DEFAULTS.keys() | {"upCfg", "upSampler", "upScheduler"}


def valid_stage_setting(key, value):
    if key == "seedvrColor":
        return value in seedvr2.COLORS
    if key == "seedvrStrength":
        return type(value) is int and 0 <= value <= 100
    if key == "upMode":
        return value in ("direct", "latent", *UPSCALE_ENGINES)
    if key == "stripMetadata":
        return isinstance(value, bool)
    if key == "upCfg":
        return type(value) in (int, float) and 0 <= value <= 100
    if key in ("upSampler", "upScheduler"):
        return isinstance(value, str) and bool(value.strip())
    return True


# ------------------------------------------------------------------ 工具
def effective_settings(batch_id: int, task: dict | None = None) -> dict:
    """三层继承：全局设置 → 批次覆盖 → 单任务覆盖（锁定字段一定来自任务层）。"""
    s = dict(DB.get_settings())
    try:
        b = DB.q("SELECT overrides FROM batches WHERE id=?", (batch_id,), one=True)
        if b and b.get("overrides"):
            s.update(json.loads(b["overrides"]))
    except Exception:
        pass
    if task:
        try:
            if task.get("overrides"):
                s.update(json.loads(task["overrides"]))
            elif "overrides" in task:
                pass
        except Exception:
            pass
    return s


def now() -> int:
    return int(time.time())


def random_seed(used: set[int] | None = None, *, rng: random.Random | None = None) -> int:
    """每次提交共用一个去重集合。导入预览可传入可回放的随机流。"""
    source = rng or random.SystemRandom()
    seed = source.randrange(1, 2_000_000_000)
    if used is not None:
        while seed in used:
            seed = source.randrange(1, 2_000_000_000)
        used.add(seed)
    return seed


def jdump(path: str, obj) -> None:
    """原子写 JSON（先写 .tmp 再替换）。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception as e:
        print("[jdump]", e, flush=True)


def jload(p, default=None):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default


def safe_name(s: str, n=40) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "")).strip("_")
    return (s[:n] or "task")


def sha(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]


def output_identity(cfg_hash: str, snap: dict) -> str:
    """已出图/去重不得把可分享图与普通图混用，关闭时兼容已有记录。"""
    return sha("private-png:" + cfg_hash) if snap.get("stripMetadata") else cfg_hash


# ------------------------------------------------------------------ 数据库
class DBH:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.init()

    def conn(self):
        c = sqlite3.connect(self.path, timeout=20, check_same_thread=False)
        c.row_factory = sqlite3.Row
        # 历史作品可能混用两种目录分隔符；画廊只匹配文件名，不匹配父目录。
        c.create_function("image_filename", 1, lambda path: (path or "").replace("\\", "/").rsplit("/", 1)[-1],
                          deterministic=True)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def _backup(self, version: int):
        """迁移前留一份可回滚的整库副本（WAL 已合并），同一版本只备份一次。"""
        target = f"{self.path}.v{version}.bak"
        if os.path.exists(target):
            target += "." + str(time.time_ns())
        tmp = target + ".tmp"
        try:
            src = sqlite3.connect(self.path, timeout=20)
            dst = sqlite3.connect(tmp)
            try:
                src.execute("PRAGMA wal_checkpoint(FULL)")
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError("备份完整性检查失败")
            finally:
                dst.close()
                src.close()
            os.replace(tmp, target)
            print(f"[db] 已备份迁移前数据库：{target}", flush=True)
            return target
        except Exception as e:
            print(f"[db] 迁移备份失败：{e}", flush=True)
            return ""

    def init(self):
        existed = os.path.isfile(self.path)
        previous = 0
        if existed:
            try:
                with sqlite3.connect(self.path, timeout=20) as probe:
                    previous = int(probe.execute("PRAGMA user_version").fetchone()[0] or 0)
            except Exception:
                previous = 0
        if existed and previous < SCHEMA_VERSION:
            if not self._backup(previous):
                raise RuntimeError("迁移前备份失败，数据库未升级。请检查可用空间和目录权限。")
        with self.conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS projects(
              id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at INTEGER);
            CREATE TABLE IF NOT EXISTS batches(
              id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER, name TEXT NOT NULL,
              note TEXT DEFAULT '', created_at INTEGER, updated_at INTEGER);
            CREATE TABLE IF NOT EXISTS tasks(
              id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER, idx INTEGER,
              name TEXT, prompt TEXT, neg TEXT, ratio TEXT, seed INTEGER,
              status TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, error TEXT,
              prompt_id TEXT, snapshot TEXT, cfg_hash TEXT, out_path TEXT,
              w INTEGER, h INTEGER, created_at INTEGER, started_at INTEGER, finished_at INTEGER);
            CREATE TABLE IF NOT EXISTS images(
              id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, batch_id INTEGER,
              path TEXT, thumb TEXT, w INTEGER, h INTEGER, seed INTEGER,
              loras TEXT, seconds REAL, prompt TEXT, neg TEXT, snapshot TEXT, created_at INTEGER);
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS attempts(
              id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER, attempt_id TEXT UNIQUE,
              prompt_id TEXT, started_at INTEGER, finished_at INTEGER,
              status TEXT, error TEXT, seconds REAL, workflow TEXT, client_id TEXT);
            CREATE TABLE IF NOT EXISTS draw_previews(
              token TEXT PRIMARY KEY, batch_id INTEGER NOT NULL, title TEXT NOT NULL,
              snapshot TEXT NOT NULL, cfg_hash TEXT NOT NULL, created_at INTEGER NOT NULL, task_id INTEGER);
            CREATE INDEX IF NOT EXISTS idx_draw_preview_time ON draw_previews(created_at);
            CREATE TABLE IF NOT EXISTS image_trash(
              id INTEGER PRIMARY KEY AUTOINCREMENT, image_id INTEGER, payload TEXT,
              orig_path TEXT, trash_path TEXT, deleted_at INTEGER);
            CREATE TABLE IF NOT EXISTS matrices(
              id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER,
              axis_x TEXT, axis_y TEXT, cells TEXT, created_at INTEGER);
            CREATE TABLE IF NOT EXISTS lora_usage(
              name TEXT PRIMARY KEY, uses INTEGER DEFAULT 0, last_used INTEGER);
            CREATE INDEX IF NOT EXISTS idx_tasks_batch ON tasks(batch_id, idx);
            CREATE INDEX IF NOT EXISTS idx_images_batch ON images(batch_id, id);
            """)
            if not c.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
                c.execute("INSERT INTO projects(name, created_at) VALUES(?,?)", ("默认项目", now()))
            # 轻量迁移：按实际列补，避免依赖异常吞错（缺列会让后续查询在运行期才炸）
            existing = {table: {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                        for table in ("images", "tasks", "batches", "attempts")}
            for table, column, ddl in (
                ("images", "rating", "INTEGER DEFAULT 0"),
                ("images", "fav", "INTEGER DEFAULT 0"),
                ("images", "variant", "TEXT DEFAULT 'original'"),
                ("images", "meta_ok", "INTEGER DEFAULT 0"),
                ("images", "src_batch_id", "INTEGER"),
                ("images", "src_batch_name", "TEXT"),
                ("images", "ratio", "TEXT"),
                ("images", "aspect", "REAL"),
                ("images", "attempt_id", "TEXT"),
                ("images", "out_index", "INTEGER DEFAULT 0"),
                ("images", "cfg_hash", "TEXT"),
                ("tasks", "client_id", "TEXT"),
                ("tasks", "attempt_id", "TEXT"),
                ("tasks", "recovery_reason", "TEXT"),
                ("tasks", "cfg_hash", "TEXT"),
                ("tasks", "overrides", "TEXT"),
                ("tasks", "locked", "TEXT"),
                ("tasks", "creation_source", "TEXT"),
                ("tasks", "out_meta", "TEXT"),
                ("tasks", "save_error", "TEXT"),
                ("tasks", "priority", "INTEGER NOT NULL DEFAULT 0"),
                ("batches", "overrides", "TEXT"),
                ("batches", "archived", "INTEGER DEFAULT 0"),
                ("attempts", "workflow", "TEXT"),
                ("attempts", "client_id", "TEXT"),
            ):
                if column not in existing.get(table, set()):
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
                    existing[table].add(column)
            if not c.execute("SELECT 1 FROM batches LIMIT 1").fetchone():
                c.execute("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'批次 1',?,?)",
                          (now(), now()))
            # 索引要在补列之后建
            for sql in ("CREATE INDEX IF NOT EXISTS idx_images_rating ON images(rating, id)",
                        "CREATE INDEX IF NOT EXISTS idx_images_scope ON images(batch_id, id DESC)",
                        "CREATE INDEX IF NOT EXISTS idx_tasks_batch_status ON tasks(batch_id, status)",
                        "CREATE INDEX IF NOT EXISTS idx_images_path ON images(path)",
                        "CREATE INDEX IF NOT EXISTS idx_images_thumb ON images(thumb)"):
                try:
                    c.execute(sql)
                except Exception as e:
                    print(f"[db] 索引未建立：{e}", flush=True)
            # 回填前先保证版本号只在所有迁移成功后写入。
            # 回填：老作品补 ratio / aspect（否则比例筛选查不到历史数据）
            try:
                old_rows = c.execute("SELECT id, w, h, snapshot FROM images "
                                     "WHERE (ratio IS NULL OR ratio='') AND w>0 AND h>0").fetchall()
                for r in old_rows:
                    ratio = ""
                    try:
                        snap = json.loads(r["snapshot"] or "{}")
                        ratio = snap.get("ratio") or ""
                    except Exception:
                        ratio = ""
                    c.execute("UPDATE images SET ratio=?, aspect=? WHERE id=?",
                              (ratio, round(r["w"] / r["h"], 5), r["id"]))
            except Exception:
                pass

            import gallery_index
            gallery_index.install(c, rebuild=previous < SCHEMA_VERSION)
            if previous < SCHEMA_VERSION:
                c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def q(self, sql, args=(), one=False):
        with self.lock, self.conn() as c:
            cur = c.execute(sql, args)
            rows = [dict(r) for r in cur.fetchall()]
            return (rows[0] if rows else None) if one else rows

    def x(self, sql, args=()):
        with self.lock, self.conn() as c:
            cur = c.execute(sql, args)
            return cur.lastrowid

    def many(self, sql, rows):
        """批量写入：单连接 + 单事务，导入大文本时用（R2）。"""
        if not rows:
            return 0
        with self.lock, self.conn() as c:
            c.executemany(sql, rows)
            return len(rows)

    # ---- settings
    def get_settings(self) -> dict:
        rows = self.q("SELECT key,value FROM settings")
        out = dict(DEFAULTS)
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value"])
            except Exception:
                out[r["key"]] = r["value"]
        return out

    def set_settings(self, patch: dict):
        for k, v in (patch or {}).items():
            if k not in SETTING_KEYS or not valid_stage_setting(k, v):
                continue
            self.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (k, json.dumps(v, ensure_ascii=False)))


DB = DBH(DB)


# ------------------------------------------------------------------ 提示词解析（Python 版，与前端同规则）
RE_GROUP = re.compile(r"^[一二三四五六七八九十]+\s*[、.．]\s*")
RE_THEME = re.compile(r"^主题\s*[:：]")
RE_POS = re.compile(r"^(?:正向提示词|正面提示词|正向|提示词|positive\s*prompt|prompt)\s*[:：]?\s*(.*)$", re.I)
RE_NEG = re.compile(r"^(?:反向提示词|负面提示词|负向提示词|反向|负面|negative\s*prompt|negative)\s*[:：]?\s*(.*)$", re.I)
RE_RATIO = re.compile(r"^(?:建议比例|推荐比例|比例|画幅|尺寸比|aspect\s*ratio|aspect|ratio|--ar)\s*[:：]?\s*(.*)$", re.I)
RE_HEAD = re.compile(r"^(?:\((\d{1,5})\)|(\d{1,5})\s*(?:\.(?!\d)|[)、:：\-–—·•|｜）】\]])|第\s*(\d{1,5})\s*[条项章节]?\s*[：:、.\-]?|([①-⑳]))\s*(.+)$")
# Markdown 标题：`## 001｜标题` —— 编号是名字，不是提示词正文
RE_MD_HEAD = re.compile(r"^#{1,6}\s*(?:(\d{1,5})\s*[｜|.、:：\-–—·•]\s*)?(\S.*)$")
RE_PURE_RATIO = re.compile(r"^[\d\s:：x×]{3,14}$")
RE_SERIES_HEAD = re.compile(r"^#{1,6}\s+([A-Z]+\d{1,5}\s*[｜|]\s*\S.*)$")


def clean_line(raw: str) -> str:
    t = str(raw).replace("\u00a0", " ").replace("\u3000", " ")
    t = re.sub(r"^\s*#{1,6}\s*", "", t)
    t = re.sub(r"^\s*>+\s*", "", t)
    t = re.sub(r"^\s*[-*+•·]\s+", "", t)
    # 双下划线属于通配符语法；正文中的方括号也要保留。
    t = re.sub(r"\*\*|`", "", t)
    t = re.sub(r"^\*+|\*+$", "", t)
    t = re.sub(r"^[【［]\s*|\s*[】］]$", "", t)
    bracket = re.match(r"^\[([^\]]+)\](.*)$", t)
    if bracket and label_of(bracket[1]):
        t = bracket[1] + bracket[2]
    return t.strip()


def label_of(t: str) -> str:
    if RE_POS.match(t):
        return "pos"
    if RE_NEG.match(t):
        return "neg"
    if RE_RATIO.match(t):
        return "ratio"
    return ""


def norm_ratio(t: str) -> str:
    m = re.search(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", t)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    m = re.search(r"(\d{1,2})\s*[x×]\s*(\d{1,2})(?!\d)", t)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    m = re.search(r"(\d{3,4})\s*[x×*]\s*(\d{3,4})", t)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        g = a
        y = b
        while y:
            g, y = y, g % y
        if g:
            return f"{a//g}:{b//g}"
    return ""


def parse_prompts(text: str) -> list[dict]:
    raw_lines = str(text or "").splitlines()
    lines = [clean_line(x) for x in raw_lines]
    # 用未清洗的行识别 Markdown 标题，避免把短正文接到标题后面。
    headers = [RE_MD_HEAD.match(raw.strip()) for raw in raw_lines]
    has_series = any(RE_SERIES_HEAD.match(raw.strip()) or (h and h[1])
                     for raw, h in zip(raw_lines, headers))
    has_numbers = any(RE_HEAD.match(t) and not RE_PURE_RATIO.match(t) for t in lines)
    rows, cur, mode, heads = [], None, "idle", 0

    def push():
        nonlocal cur
        if not cur:
            return
        if not cur["prompt"] and not cur["neg"] and len(cur["name"]) > 30:
            cur["prompt"], cur["name"] = cur["name"], ""
        cur["prompt"] = re.sub(r"\s+", " ", cur["prompt"]).strip()
        cur["neg"] = re.sub(r"\s+", " ", cur["neg"]).strip()
        cur["name"] = re.sub(r"\s+", " ", cur["name"]).strip()
        if cur["prompt"]:
            rows.append(cur)
        cur = None

    for i, t in enumerate(lines):
        heading = headers[i]
        if heading and not label_of(t) and not RE_PURE_RATIO.match(t):
            if heads:
                push()
            cur = None
            series = RE_SERIES_HEAD.match(raw_lines[i].strip())
            if series or heading[1] or not (has_series or has_numbers):
                heads += 1
                title = clean_line(series[1] if series else heading[2])
                cur = {"name": title, "prompt": "", "neg": "", "ratio": ""}
                mode = "body"
            continue
        if has_series and cur is None and not RE_HEAD.match(t):
            continue
        if not t:
            continue
        if re.fullmatch(r"[=\-_*~—–·•\s]{3,}", t):
            continue
        if RE_GROUP.match(t) and not RE_HEAD.match(t):
            push()
            mode = "idle"
            continue
        if RE_PURE_RATIO.match(t):
            r = norm_ratio(t)
            if r:
                cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
                cur["ratio"] = r
                mode = "body"
                continue
        m = RE_HEAD.match(t)
        if m:
            if heads == 0:
                cur = None
            else:
                push()
            heads += 1
            cur = {"name": (m.group(5) or "").strip(" 、.．:：-·•|｜"), "prompt": "", "neg": "", "ratio": ""}
            mode = "body"
            continue
        # 无编号小标题
        nxt = ""
        for j in range(i + 1, len(lines)):
            if lines[j]:
                nxt = lines[j]
                break
        if len(t) <= 40 and not label_of(t) and label_of(nxt) == "pos" and (not cur or cur["prompt"] or cur["neg"]):
            push()
            heads += 1
            cur = {"name": t, "prompt": "", "neg": "", "ratio": ""}
            mode = "body"
            continue
        if RE_THEME.match(t):
            cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
            mode = "theme"
            continue
        lab = label_of(t)
        if lab:
            cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
            rx = RE_POS if lab == "pos" else RE_NEG if lab == "neg" else RE_RATIO
            mm = rx.match(t)
            val = (mm.group(1) or "").strip() if mm else ""
            if lab == "ratio":
                r = norm_ratio(val) or norm_ratio(t)
                if r:
                    cur["ratio"] = r
            elif val:
                cur["prompt" if lab == "pos" else "neg"] += " " + val
            mode = "body" if lab == "ratio" and cur["ratio"] else lab
            continue
        cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
        if mode == "neg":
            cur["neg"] += " " + t
        elif mode == "ratio":
            r = norm_ratio(t)
            if r:
                cur["ratio"] = r
                mode = "body"
        elif mode != "theme":
            cur["prompt"] += " " + t
    push()
    if not rows and text.strip():
        rows = [{"name": "", "prompt": text.strip(), "neg": "", "ratio": ""}]
    for i, r in enumerate(rows, 1):
        r["name"] = r["name"] or f"p{i:02d}"
    return rows


# ------------------------------------------------------------------ 尺寸
def output_prefix(row: dict) -> str:
    """任务对应的输出文件名前缀（不含扩展名）。"""
    return f"{int(row['idx'] or 0) + 1:03d}_{safe_name(row['name'])}"


def rendered_evidence(row: dict, outdir: str) -> dict:
    """判断任务是否真的已经出过图 —— 必须有证据，不能只看文件名。

    证据链：DB 作品记录（同 task + 同 cfg_hash）> 文件存在 + PNG 内嵌 cfg_hash 一致。
    仅同名但不能证明身份的旧文件 → 不跳过，交给用户决定。
    """
    tid = row.get("id")
    want = (row.get("cfg_hash") or "").strip()
    try:
        recs = DB.q("SELECT id, path, cfg_hash, attempt_id FROM images WHERE task_id=? ORDER BY id DESC LIMIT 5",
                    (tid,))
    except Exception:
        recs = []
    for r in recs:
        p = r.get("path") or ""
        if not p or not os.path.isfile(p):
            continue
        have = (r.get("cfg_hash") or "").strip()
        if want and have and have != want:
            continue                     # 参数不同的历史作品，不算「已出这张」
        if want and not have:
            continue                     # 无法证明参数一致
        try:
            with Image.open(p) as im:
                im.verify()
        except Exception:
            continue
        return {"ok": True, "reason": "已有同参数作品记录", "path": p, "source": "db"}

    ex = existing_outputs(outdir)
    pfx = output_prefix(row)
    for f in ex:
        if not (f.startswith(pfx + "_") or f == pfx + ".png"):
            continue
        p = os.path.join(outdir, f)
        try:
            with Image.open(p) as im:
                text = dict(getattr(im, "text", {}) or {})
            raw = text.get("krea_studio")
            if not raw:
                return {"ok": False, "reason": f"同名文件 {f} 无元数据，无法确认身份", "path": p, "source": "file"}
            meta = json.loads(raw).get("krea_studio", {})
            if want and (meta.get("cfg_hash") or "") == want:
                return {"ok": True, "reason": "文件内嵌参数一致", "path": p, "source": "file"}
            return {"ok": False, "reason": f"同名文件参数不同（{f}），将重新生成", "path": p, "source": "file"}
        except Exception:
            return {"ok": False, "reason": f"同名文件无法读取（{f}）", "path": p, "source": "file"}
    return {"ok": False, "reason": "无记录", "path": "", "source": "none"}


def already_rendered(row: dict, outdir: str, existing: set | None = None) -> bool:
    """兼容旧调用：只有拿到证据才算已出图。"""
    return bool(rendered_evidence(row, outdir).get("ok"))


def existing_outputs(outdir: str) -> set:
    """输出目录里已经存在的成图文件名集合（断点续跑用，跳过已出图）。"""
    out = set()
    try:
        if outdir and os.path.isdir(outdir):
            for f in os.listdir(outdir):
                if f.lower().endswith(".png") and not f.startswith("_"):
                    out.add(f)
    except Exception:
        pass
    return out


def sharpen_image(path: str, percent: int = 60, dest: str | None = None) -> str:
    """锐化后处理：写独立变体文件，绝不覆盖原图，也不丢元数据。

    返回生成的变体路径；percent<=0 或失败时返回空串。原图保持字节不变。
    """
    if not percent or int(percent) <= 0:
        return ""
    dst = dest or (os.path.splitext(path)[0] + "_sharp.png")
    try:
        from PIL import Image, ImageFilter
        with Image.open(path) as im:
            text = dict(getattr(im, "text", {}) or {})
            out = im.convert("RGB").filter(
                ImageFilter.UnsharpMask(radius=1.6, percent=int(percent), threshold=2)
            )
            from PIL.PngImagePlugin import PngInfo
            info = PngInfo()
            for k, v in text.items():
                try:
                    info.add_itxt(k, str(v))
                except Exception:
                    pass
            # A leftover sidecar may belong to a previous file with the same name.
            with open(dst, "xb") as target:
                try:
                    out.save(target, "PNG", pnginfo=info)
                    target.flush()
                except Exception:
                    target.close()
                    os.unlink(dst)
                    raise
        return dst
    except Exception as e:
        print("[sharpen]", e, flush=True)
        return ""


def fmt_ratio(w: int, h: int) -> str:
    """把宽高约分成最常见的比例串（1024x576 → 16:9）。"""
    import math
    if not w or not h:
        return "2:3"
    g = math.gcd(int(w), int(h)) or 1
    a, b = int(w) // g, int(h) // g
    if max(a, b) <= 64:
        return f"{a}:{b}"
    # 非整比（如 832x1248）→ 归到最接近的常用比例
    best, bd = "2:3", 9
    for r in ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "16:9", "9:16", "21:9"):
        x, y = [int(t) for t in r.split(":")]
        d = abs((w / h) - (x / y))
        if d < bd:
            best, bd = r, d
    return best


RATIO_PRESETS = [("1:1", 1.0), ("4:5", 0.8), ("2:3", 2 / 3), ("3:4", 0.75),
                 ("16:9", 16 / 9), ("9:16", 9 / 16), ("3:2", 1.5), ("4:3", 4 / 3)]


def ratio_label(w: int, h: int, fallback: str = "") -> str:
    """按真实宽高给出画幅比例；接近常用档位用档位名，否则用最简整数比。

    手填 outW/outH 时原 ratio 会与实际尺寸脱节，记录与筛选必须以此为准。
    """
    try:
        w, h = int(w), int(h)
    except Exception:
        return fallback
    if w <= 0 or h <= 0:
        return fallback
    a = w / h
    for name, v in RATIO_PRESETS:
        if abs(a - v) <= v * 0.012:
            return name
    g = math.gcd(w, h)
    return f"{w // g}:{h // g}"


def ratio_size(ratio: str, scale: float) -> tuple[int, int]:
    try:
        a, b = [float(x) for x in str(ratio).replace("×", ":").replace("x", ":").replace("：", ":").split(":")[:2]]
    except Exception:
        a, b = 2, 3
    if a <= 0 or b <= 0:
        a, b = 2, 3
    area = 1024 * 1024 * float(scale or 1)
    w = max(256, round((area * a / b) ** 0.5 / 16) * 16)
    h = max(256, round((w * b / a) / 16) * 16)
    return w, h


def final_size(bw: int, bh: int, up: float, max_edge: int) -> tuple[int, int]:
    fw, fh = round(bw * up), round(bh * up)
    long_edge = max(fw, fh)
    if max_edge and long_edge > max_edge:
        k = max_edge / long_edge
        fw, fh = round(fw * k), round(fh * k)
    return max(8, round(fw / 8) * 8), max(8, round(fh / 8) * 8)


# ------------------------------------------------------------------ ComfyUI 客户端
_COMFY_DOWN = {"until": 0.0, "err": ""}
_COMFY_DOWN_SECONDS = 15


def comfy_is_down() -> bool:
    return _COMFY_DOWN["until"] > time.time()


def comfy_down_reason() -> str:
    return _COMFY_DOWN["err"] if comfy_is_down() else ""


def comfy_probe(path: str, timeout: float = 3) -> dict:
    """只读探测：连接层失败后短路 15 秒，避免离线时每个面板都等满超时。

    写操作（提交/中断/释放）仍走 comfy()，永远真连，不受熔断影响。
    """
    if comfy_is_down():
        raise RuntimeError(f"ComfyUI 未响应，{int(_COMFY_DOWN['until'] - time.time())}s 后重试")
    try:
        out = comfy(path, timeout=timeout)
    except urllib.error.HTTPError:
        raise            # 业务错误说明服务是活的
    except Exception as e:
        _COMFY_DOWN["until"] = time.time() + _COMFY_DOWN_SECONDS
        _COMFY_DOWN["err"] = str(e) or e.__class__.__name__
        raise
    _COMFY_DOWN["until"] = 0.0
    _COMFY_DOWN["err"] = ""
    return out


def comfy(path, payload=None, timeout=60, method=None):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(COMFY + path, data=body, method=method or ("POST" if body else "GET"),
                                 headers={"Content-Type": "application/json"} if body else {})
    with OP.open(req, timeout=timeout) as r:
        txt = r.read().decode()
    return json.loads(txt) if txt.strip() else {}



REGEN_CATEGORY = "同参重绘"


def _file_digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_output_to_category(image_id: int, src: str, category: str) -> str:
    """把成品复制到 <outDir>/作品分类/<category>/，命名与评分/收藏副本一致。

    只复制不移动，原图路径不变；目标已存在且内容一致时直接复用，不做任何覆盖。
    """
    settings = DB.get_settings() if hasattr(DB, "get_settings") else {}
    out_dir = os.path.realpath((settings or {}).get("outDir") or DEFAULTS["outDir"])
    root = os.path.join(out_dir, "作品分类")
    folder = os.path.join(root, category)
    if not os.path.isfile(src):
        raise OSError("成品文件不存在")
    real_src = os.path.realpath(src)
    if os.path.normcase(real_src).startswith(os.path.normcase(root + os.sep)):
        raise OSError("成品已在分类目录内")
    digest = _file_digest(real_src)
    stem, ext = os.path.splitext(os.path.basename(real_src))
    name = f"作品{image_id}_{safe_name(stem, 60)}_{digest[:16]}{ext}"
    target = os.path.join(folder, name)
    os.makedirs(folder, exist_ok=True)
    if os.path.isfile(target) and _file_digest(target) == digest:
        return target
    tmp = target + f".{os.getpid()}.tmp"
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target


def comfy_alive() -> bool:
    if comfy_is_down():
        return False
    try:
        comfy_probe("/system_stats", timeout=3)
        return True
    except Exception:
        return False


_PROBE_CACHE = {"at": 0.0, "stats": None, "err": None}
_PROBE_TTL = 2.0        # 多个页面/客户端同时轮询时，2 秒内复用同一次探测


def comfy_system_stats(timeout: float = 3) -> dict:
    """带短时缓存的 /system_stats：状态栏每 3 秒轮询，不必每次真的打一次 ComfyUI。"""
    now = time.time()
    if _PROBE_CACHE["stats"] is not None and now - _PROBE_CACHE["at"] < _PROBE_TTL:
        return _PROBE_CACHE["stats"]
    if _PROBE_CACHE["err"] is not None and now - _PROBE_CACHE["at"] < _PROBE_TTL:
        raise _PROBE_CACHE["err"]
    try:
        stats = comfy_probe("/system_stats", timeout=timeout)
    except Exception as exc:
        _PROBE_CACHE.update(at=now, stats=None, err=exc)
        raise
    _PROBE_CACHE.update(at=now, stats=stats, err=None)
    return stats


# ------------------------------------------------------------------ ComfyUI 启动器
COMFY_LAUNCH_FILE = os.path.join(DATA, "comfy_launch.json")
COMFY_LAUNCH_LOG = os.path.join(DATA, "logs", "comfy_launch.log")


def _comfy_paths(cfg: dict | None = None) -> dict:
    """解析 ComfyUI 目录与解释器：设置项 → 环境变量 → 本机默认；解释器默认用当前 venv。"""
    cfg = cfg or {}
    d = (cfg.get("comfyDir") or os.environ.get("COMFY_DIR") or "").strip()
    if not d:
        # 从 LoRA 目录向上两级推断（.../ComfyUI/models/loras）
        guess = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(LORA_DIR))))
        d = guess if os.path.isfile(os.path.join(guess, "main.py")) else COMFY_ROOT
    d = os.path.normpath(d)
    py = (cfg.get("comfyPython") or os.environ.get("COMFY_PYTHON") or sys.executable).strip()
    args = (cfg.get("comfyArgs") if cfg.get("comfyArgs") is not None
            else "--lowvram --preview-method auto")
    return {"dir": d, "python": py, "args": str(args), "main": os.path.join(d, "main.py")}


def upscale_root() -> str:
    """安装、模型检测和放大输入使用与工作台启动器一致的 ComfyUI 根目录。"""
    # COMFY_ROOT already resolves COMFY_DIR at startup; keep the existing staging
    # path for installations without an explicit workbench directory override.
    configured = DB.get_settings().get("comfyDir")
    return os.path.normpath(configured.strip()) if isinstance(configured, str) and configured.strip() else COMFY_ROOT


def _launch_state() -> dict:
    try:
        with open(COMFY_LAUNCH_FILE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _launch_save(state: dict) -> None:
    os.makedirs(os.path.dirname(COMFY_LAUNCH_FILE), exist_ok=True)
    tmp = COMFY_LAUNCH_FILE + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, COMFY_LAUNCH_FILE)


def comfy_ws_url(client_id: str) -> str:
    """进度与任务使用同一个 ComfyUI 地址，保留反代的路径前缀。"""
    url = urllib.parse.urlsplit(COMFY)
    scheme = {"http": "ws", "https": "wss"}[url.scheme]
    return urllib.parse.urlunsplit((scheme, url.netloc, url.path.rstrip("/") + "/ws",
                                    urllib.parse.urlencode({"clientId": client_id}), ""))


def _pid_alive(pid: int) -> bool:
    """只用 PID 判断我们自己拉起的进程是否还活着；不碰别人的进程。"""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            # 只等待这个 PID，不枚举进程，也不解析本地代码页的 tasklist 输出。
            import _winapi
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, int(pid))
            try:
                return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
            finally:
                _winapi.CloseHandle(handle)
        except (OSError, OverflowError, ValueError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def comfy_launch_status(cfg: dict | None = None) -> dict:
    p = _comfy_paths(cfg)
    st = _launch_state()
    alive = comfy_alive()
    log_tail = []
    if os.path.isfile(COMFY_LAUNCH_LOG):
        try:
            with open(COMFY_LAUNCH_LOG, encoding="utf-8", errors="replace") as f:
                log_tail = [x.rstrip() for x in f.readlines()[-25:]]
        except Exception:
            log_tail = []
    return {
        "alive": alive,
        "dir": p["dir"], "python": p["python"], "args": p["args"],
        "has_main": os.path.isfile(p["main"]),
        "has_python": os.path.isfile(p["python"]) or shutil.which(p["python"]) is not None,
        "launched_pid": st.get("pid") or 0,
        "launched_at": st.get("started_at") or 0,
        "launching": (not alive) and _pid_alive(int(st.get("pid") or 0)),
        "log": COMFY_LAUNCH_LOG,
        "log_tail": log_tail,
    }


def comfy_launch(cfg: dict | None = None) -> dict:
    """启动本机 ComfyUI（后台、独立进程组、日志落盘）。

    - 已经在运行：直接返回 already=True，不重复拉起、不影响正在跑的任务
    - 只在 main.py 与解释器都存在时才执行
    - 绝不在失败时杀进程或清队列
    """
    p = _comfy_paths(cfg)
    if comfy_alive():
        return {"ok": True, "already": True, "pid": 0,
                "message": "ComfyUI 已在运行，未重复启动"}
    if not os.path.isfile(p["main"]):
        raise ValueError(f"找不到 ComfyUI 入口：{p['main']}（可在设置里修改目录）")
    if not (os.path.isfile(p["python"]) or shutil.which(p["python"])):
        raise ValueError(f"找不到 Python 解释器：{p['python']}")
    st = _launch_state()
    if _pid_alive(int(st.get("pid") or 0)):
        return {"ok": True, "already": True, "pid": st.get("pid"),
                "message": "启动进程还在，正在等待 ComfyUI 就绪"}
    os.makedirs(os.path.dirname(COMFY_LAUNCH_LOG), exist_ok=True)
    args = [a for a in shlex.split(p["args"]) if a]
    cmd = [p["python"], "main.py"] + args
    logf = open(COMFY_LAUNCH_LOG, "w", encoding="utf-8")
    logf.write("$ " + " ".join(cmd) + "\n(cwd " + p["dir"] + ")\n\n")
    logf.flush()
    kwargs: dict = {"cwd": p["dir"], "stdin": subprocess.DEVNULL,
                    "stdout": logf, "stderr": subprocess.STDOUT}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS |
                                   subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except Exception as e:
        logf.write(f"\n[launch error] {e}\n")
        logf.close()
        raise ValueError(f"启动失败：{e}")
    finally:
        try:
            logf.close()
        except Exception:
            pass
    _launch_save({"pid": proc.pid, "started_at": int(time.time()), "cmd": cmd, "dir": p["dir"]})
    return {"ok": True, "already": False, "pid": proc.pid,
            "message": f"已启动 ComfyUI（PID {proc.pid}），首次加载自定义节点需要一点时间",
            "log": COMFY_LAUNCH_LOG}


def model_status(kind: str, name: str) -> dict:
    """模型存在性三态：ok / missing / unknown（未知＝拿不到列表，不能当成合法）。

    unknown 时允许存为草稿，但正式执行前必须再验一次。
    """
    if not name:
        return {"status": "ok", "name": ""}
    node, field = {
        "unet": ("UNETLoader", "unet_name"),
        "clip": ("CLIPLoader", "clip_name"),
        "vae": ("VAELoader", "vae_name"),
        "lora": ("LoraLoaderModelOnly", "lora_name"),
    }.get(kind, ("", ""))
    if not node:
        return {"status": "unknown", "name": name}
    try:
        lst = lora_lib() if kind == "lora" else comfy_models(kind, field, node)
    except Exception:
        lst = []
    if not lst:
        return {"status": "unknown", "name": name, "reason": "取不到模型列表（ComfyUI 离线或接口异常）"}
    if name in lst:
        return {"status": "ok", "name": name}
    return {"status": "missing", "name": name}


MODELS_CACHE = os.path.join(DATA, "models_cache.json")
_MODELS_MEM: dict[str, tuple[float, list[str]]] = {}


def _models_cache_read() -> dict:
    try:
        with open(MODELS_CACHE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _models_cache_write(node: str, items: list[str]):
    try:
        data = _models_cache_read()
        data[node] = items
        os.makedirs(os.path.dirname(MODELS_CACHE), exist_ok=True)
        tmp = MODELS_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, MODELS_CACHE)
    except Exception:
        pass


MODEL_DIRS = {
    "unet": ("unet", "diffusion_models"),
    "clip": ("clip", "text_encoders"),
    "vae": ("vae",),
    "lora": ("loras",),
}


def scan_models(kind: str) -> list[str]:
    """按目录扫描模型文件（ComfyUI 离线时兜底，避免下拉全空）。"""
    root = os.path.dirname(os.path.abspath(LORA_DIR))
    out, seen = [], set()
    for sub in MODEL_DIRS.get(kind, ()):
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        for dirpath, _dirs, files in os.walk(d):
            for f in files:
                if not f.lower().endswith((".safetensors", ".gguf", ".ckpt", ".pt")):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, f), d).replace("\\", "/")
                if rel not in seen:
                    seen.add(rel)
                    out.append(rel)
    return sorted(out)


def comfy_models(kind: str, field: str, node: str, force: bool = False) -> list[str]:
    """模型列表。成功时始终读实时结果；连不上才依次落到失败缓存、磁盘缓存、目录扫描。

    只给失败结果做短缓存，避免「ComfyUI 恢复后还拿旧列表」。
    """
    try:
        d = comfy_probe(f"/object_info/{node}", timeout=3)
        out = list(d[node]["input"]["required"][field][0])
        _MODELS_MEM.pop(node, None)
        _models_cache_write(node, out)
        return out
    except Exception:
        hit = _MODELS_MEM.get(node)
        if hit and not force and time.time() - hit[0] < _COMFY_DOWN_SECONDS:
            return list(hit[1])
        cached = _models_cache_read().get(node)
        if isinstance(cached, list) and cached:
            _MODELS_MEM[node] = (time.time(), cached)
            return list(cached)
        # 只有确认连不上（已熔断）才扫目录兜底；单纯接口异常仍返回空，避免误判模型缺失
        out = scan_models(kind) if comfy_is_down() else []
        _MODELS_MEM[node] = (time.time(), out)
        return out


# ------------------------------------------------------------------ LoRA 池与随机
_LIB_CACHE = {"t": 0.0, "v": []}


def lora_lib(force: bool = False) -> list[str]:
    """LoRA 文件名列表。

    ComfyUI 忙/离线时接口可能超时返回空 —— 此时回落到扫描 models/loras 目录，
    避免「模型库为空导致 LoRA 全部消失」这种静默降级。
    """
    t = time.time()
    if not force and _LIB_CACHE["v"] and t - _LIB_CACHE["t"] < 60:
        return list(_LIB_CACHE["v"])
    out = []
    try:
        out = comfy_models("lora", "lora_name", "LoraLoaderModelOnly", force=force)
    except Exception:
        out = []
    if not out:
        try:
            out = sorted(f for f in os.listdir(LORA_DIR)
                         if f.lower().endswith((".safetensors", ".pt", ".ckpt")))
        except Exception:
            out = []
    _LIB_CACHE.update({"t": t, "v": out})
    return list(out)


def notes() -> dict:
    return jload(LORA_NOTES, {}) or {}


































# ------------------------------------------------------------------ 工作流构建


CAP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "capabilities.json")


def capabilities(force: bool = False) -> dict:
    """从 ComfyUI object_info 读取真实可用的采样器/调度器；断线时用上次成功缓存并标记。"""
    cached = None
    if not force:
        try:
            with open(CAP_FILE, encoding="utf-8") as f:
                cached = json.load(f)
        except Exception:
            cached = None
    try:
        info = comfy("/object_info", timeout=15)
        ks = info["KSampler"]["input"]["required"]
        adv = info.get("KSamplerAdvanced", {}).get("input", {}).get("required", {})
        out = {
            "samplers": ks["sampler_name"][0],
            "schedulers": ks["scheduler"][0],
            "samplers_advanced": (adv.get("sampler_name") or ks["sampler_name"])[0],
            "schedulers_advanced": (adv.get("scheduler") or ks["scheduler"])[0],
            "fetched_at": now(),
            "stale": False,
            "source": "comfy",
        }
        os.makedirs(os.path.dirname(CAP_FILE), exist_ok=True)
        with open(CAP_FILE, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        return out
    except Exception as e:
        if cached:
            cached.update({"stale": True, "source": "cache", "error": str(e)})
            return cached
        try:
            with open(CAP_FILE, encoding="utf-8") as f:
                old = json.load(f)
            old.update({"stale": True, "source": "cache", "error": str(e)})
            return old
        except Exception:
            return {"samplers": [], "schedulers": [], "stale": True, "source": "none", "error": str(e)}


def free_vram(unload_models: bool = True) -> dict:
    """释放显存（唯一入口）。

    保守策略：运行队列**或等待队列**非空都拒绝 —— 释放模型会让排队任务重新加载，
    共享 ComfyUI 下无法彻底消除竞态，因此只在完全空闲时执行。
    """
    try:
        q = comfy("/queue", timeout=5)
        running = q.get("queue_running") or []
        pending = q.get("queue_pending") or []
        if running or pending:
            return {"ok": False,
                    "error": f"ComfyUI 仍有任务（运行 {len(running)} / 排队 {len(pending)}），已拒绝释放",
                    "running": len(running), "pending": len(pending)}
        comfy("/free", {"unload_models": bool(unload_models), "free_memory": True}, timeout=10)
        return {"ok": True, "unload_models": unload_models}
    except Exception as e:
        return {"ok": False, "error": f"队列查询失败，保守起见不释放：{e}"}


# ------------------------------------------------------------------ 调度器
def new_client_id() -> str:
    import uuid
    return str(uuid.uuid4())


CLIENT_ID = new_client_id()
EXEC_TIMEOUT = 900      # 单张执行等待上限（测试可 monkeypatch）


DEFAULT_NEG = "low quality, bad anatomy, extra fingers, watermark, text"










def stage_input_image(path: str) -> str:
    """把本地图片放进 ComfyUI 的 input 目录，返回 LoadImage 用的文件名。

    只做复制，不改动原图；文件名带来源标记，便于在 ComfyUI 里辨认和清理。
    """
    if not path or not os.path.isfile(path):
        raise ValueError("源图不存在，无法继续采样")
    base = os.path.dirname(os.path.dirname(os.path.abspath(LORA_DIR)))
    target = os.path.join(base, "input")
    os.makedirs(target, exist_ok=True)
    ext = os.path.splitext(path)[1].lower() or ".png"
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".png"
    name = f"studio_up_{int(time.time() * 1000)}_{abs(hash(path)) % 10000}{ext}"
    shutil.copyfile(path, os.path.join(target, name))
    return name


def size_at_long_edge(ratio: str, edge: int) -> tuple[int, int]:
    try:
        w, h = (float(x) for x in ratio.replace("×", ":").replace("x", ":").replace("：", ":").split(":", 1))
        if min(w, h) <= 0 or not all(map(math.isfinite, (w, h))):
            raise ValueError
    except ValueError:
        w, h = 2, 3
    scale = edge / max(w, h)
    return max(64, round(w * scale / 8) * 8), max(64, round(h * scale / 8) * 8)


def plan_output_size(eff: dict, ratio: str) -> tuple[int, int, int, int]:
    """决定基图与最终尺寸。

    outW/outH 都 >=64 时以它为准（前端可直接填目标分辨率），
    否则沿用 pxScale 推导基图、up 倍率推导最终尺寸。
    """
    up = max(float(eff.get("up") or 1), 1.0)
    direct = str(eff.get("upMode") or "latent").lower() == "direct"
    ow, oh = int(eff.get("outW") or 0), int(eff.get("outH") or 0)
    if ow >= 64 and oh >= 64:
        fw, fh = max(8, round(ow / 8) * 8), max(8, round(oh / 8) * 8)
        if direct:
            return fw, fh, fw, fh
        return (max(8, round(fw / up / 8) * 8), max(8, round(fh / up / 8) * 8), fw, fh)
    native_edge = int(eff.get("importNativeEdge") or 0)
    output_edge = int(eff.get("importOutputEdge") or 0)
    if native_edge:
        bw, bh = size_at_long_edge(ratio, native_edge)
    else:
        bw, bh = ratio_size(ratio, float(eff.get("pxScale") or 1))
    if output_edge:
        fw, fh = size_at_long_edge(ratio, output_edge)
        if direct:
            return fw, fh, fw, fh
        if bw >= fw or bh >= fh:
            raise ValueError("首采尺寸必须小于固定输出尺寸，请调小原生分辨率")
        return bw, bh, fw, fh
    if native_edge and direct:
        return bw, bh, bw, bh
    fw, fh = final_size(bw, bh, up, int(eff.get("upMax") or 2816))
    if native_edge and up > 1 and (fw <= bw or fh <= bh):
        raise ValueError("二采尺寸上限不足，请调小原生分辨率或提高放大长边上限")
    return bw, bh, fw, fh


def freeze_plan(row: dict, eff: dict, lib: list, nt: dict, *, img2img: dict | None = None) -> tuple[dict, str]:
    """为单条任务生成不可变快照（不落库）。

    抽卡预览 / 入队 / 批量冻结共用同一实现，保证「预览看到的参数」与
    「真正提交给 ComfyUI 的工作流」逐字段一致。
    """
    if not valid_stage_setting("stripMetadata", eff.get("stripMetadata", False)):
        raise ValueError("配方混淆必须为开或关")
    if eff.get("unet") in UPSCALE_MODELS or eff.get("vae") in UPSCALE_VAES:
        raise ValueError("放大模型仅用于图片放大，请先选择文生图的模型和 VAE")
    verr = validate_upscale(eff)
    if verr:
        raise ValueError("；".join(verr))
    # 0 是合法固定种子，不能用 or 把它当成「未指定」；只有 NULL 才随机
    try:
        seed = int(row["seed"]) if row.get("seed") is not None else None
    except (TypeError, ValueError):
        seed = None
    if seed is None:
        seed = random_seed()
    loras = resolve_loras(eff, seed, int(row.get("idx") or 0), lib, nt)
    # Explicit image-to-image choices use the same exact precision and validation as a saved group.
    if eff.get("loraMode") == "fixed" and (eff.get("importLoraPresetId")
                                          or (img2img and img2img.get("loraMode") == "fixed")):
        requested = [item for item in eff.get("loraFixed") or [] if item.get("on") is not False]
        active = {item["name"] for item in loras}
        blocked = [item["name"] for item in requested if item["name"] not in active or item["name"] not in lib]
        if not requested or blocked:
            detail = "、".join(blocked) if blocked else "组内没有启用的 LoRA"
            raise ValueError(f"LoRA 组「{eff.get('importLoraPresetName', '')}」不可用：{detail}（缺失或已禁用）")
        loras = [{"name": item["name"], "weight": float(item.get("weight", 1)),
                  "clipWeight": float(item.get("clipWeight") or 0)} for item in requested]
    ratio = row.get("ratio") or "2:3"
    init_image = str(eff.get("initImage") or "")
    if init_image:
        # 续采样：尺寸来自源图，不再按比例推导
        try:
            bw, bh = int(eff.get("srcW") or 0), int(eff.get("srcH") or 0)
        except Exception:
            bw = bh = 0
        if bw < 64 or bh < 64:
            raise ValueError("续采样缺少源图尺寸，请从作品图重新发起")
        sw, sh = bw, bh
    else:
        bw, bh, sw, sh = plan_output_size(eff, ratio)
    fw, fh = pass_final_size(eff, sw, sh)
    # 手填 outW/outH 时，记录里的比例必须是真实画幅，不能沿用旧档位
    ratio = ratio_label(fw, fh, ratio)

    # 提示词分字段保存：原始 → 注入触发词 → 加前后缀 → 最终提交
    raw_prompt = row.get("prompt") or ""
    raw_neg = row.get("neg") or ""
    prefix_s = eff.get("pre") or ""
    suffix_s = eff.get("post") or ""
    triggers = []
    injected = raw_prompt
    if eff.get("injectTrigger"):
        triggers = [str((nt.get(l["name"]) or {}).get("trigger", "")) for l in loras]
        triggers = [t for t in triggers if t and t not in ("待补", "无", "无（自动生效）")]
        if triggers:
            injected = ", ".join(triggers) + ", " + raw_prompt
    # 语法展开：{a|b} 随机、__wildcard__ 取词；权重 (word:1.2) 原样交给 ComfyUI
    injected, syn_warn = expand_prompt(injected, seed)
    if eff.get("disableNeg"):
        # 主动禁用：既不用任务自身反向，也不回落到通用/系统默认
        raw_neg = ""
        neg_raw = ""
    else:
        neg_raw = raw_neg or str(eff.get("universalNeg") or "").strip() or DEFAULT_NEG
    neg, neg_warn = expand_prompt(neg_raw, seed + 1)
    pos = ", ".join([x for x in [prefix_s, injected, suffix_s] if x])
    syn_warn = syn_warn + [w for w in neg_warn if w not in syn_warn]

    # Keep the resolved recipe and graph, not the unrelated catalog or machine/network settings.
    excluded = {"img2img", "loraPresets", "loraPicks", "loraGroups", "loraCore", "loraAux", "loraExclude", "loraCombos",
                "loraFixed", "loraInstallDir", "comfyDir", "comfyArgs", "loraDir", "autoPullSamples",
                *SEEDVR_KEYS, *UPSCALE_ENGINES}
    snap = {k: v for k, v in eff.items() if k not in excluded and not k.startswith(("civitai", "download"))}
    snap.update({
        "loras": loras, "seed": seed,
        "bw": bw, "bh": bh, "stage2w": sw, "stage2h": sh, "fw": fw, "fh": fh,
        "ratio": ratio,
        "rawPrompt": raw_prompt, "rawNegative": raw_neg,
        "prefix": prefix_s, "suffix": suffix_s, "injectedTriggers": triggers,
        "syntaxWarnings": syn_warn,
        "finalPrompt": pos, "finalNegative": neg, "negative": neg,
        "frozen_at": now(), "snapshot_version": 4,
    })
    color = seedvr_color_settings(eff) if snap.get("upMode") == "seedvr2" and not init_image else {}
    snap.update(color)
    if img2img:
        snap["img2img"] = dict(img2img)
        if img2img.get("sourceImageId"):
            snap["derived_from_image"] = img2img["sourceImageId"]
    wf = build_workflow(snap, pos, neg, seed, bw, bh, sw, sh, loras,
                        f"studio/{safe_name(row.get('name') or 'task')}")
    snap["workflow"] = wf
    hash_parts = [pos, neg, seed, bw, bh, fw, fh, loras, eff.get("unet"),
                  eff.get("steps"), eff.get("cfg"), eff.get("sampler"),
                  eff.get("scheduler"), eff.get("denoise")]
    if kandinsky.is_graph(wf):
        # ImageSR 不经过二段采样器，清除旧重绘参数；首采种子和 LoRA 仍按原配置保存。
        for key in ("upSteps", "upCfg", "upDen", "upSampler", "upScheduler"):
            snap.pop(key, None)
        snap.update(upMode="kandinsky", upPasses=2,
                    kandinsky={"model": kandinsky.MODEL, "vae": kandinsky.VAE,
                               "nativeScale": kandinsky.native_scale(wf)})
        hash_parts.extend(["kandinsky", snap["kandinsky"]])
    elif any(n["class_type"] == "SeedVR2Conditioning" for n in wf.values()):
        # 快照与断点续跑的身份采用实际放大引擎，不复用同尺寸的旧二采结果。
        snap.update(upPasses=2, upSteps=seedvr2.STEPS, upCfg=seedvr2.CFG, upDen=1.0,
                    upSampler=seedvr2.SAMPLER, upScheduler=seedvr2.SCHEDULER,
                    seedvr2={"model": seedvr2.MODEL, "vae": seedvr2.VAE, **color})
        hash_parts.extend(["seedvr2", snap["seedvr2"]])
    if img2img:
        hash_parts.extend(["img2img", img2img["sha256"], snap.get("clip"), snap.get("vae")])
    canvas = wf.get("6", {}).get("inputs", {})
    if canvas and (canvas["width"], canvas["height"]) != (bw, bh):
        hash_parts.append(canvas)
    cfg_hash = sha(json.dumps(hash_parts, sort_keys=True))
    return snap, output_identity(cfg_hash, snap)


def freeze_batch(batch_id: int, task_ids=None, force: bool = False) -> dict:
    """入队冻结：一次性为待执行任务生成不可变参数快照（含工作流、LoRA 抽取结果、Seed、尺寸）。

    - 只处理 draft / pending；已有 snapshot 的（重试）默认沿用，force=True 才重建。
    - 全部在同一事务内写入，避免半冻结状态。
    """
    lib = lora_lib()
    nt = notes()
    if task_ids:
        qs = ",".join("?" * len(task_ids))
        rows = DB.q(f"SELECT * FROM tasks WHERE id IN ({qs}) AND status IN ('draft','pending')", tuple(task_ids))
    else:
        rows = DB.q("SELECT * FROM tasks WHERE batch_id=? AND status IN ('draft','pending')", (batch_id,))
    if not rows:
        return {"frozen": 0, "skipped": 0}

    updates = []
    skipped = 0
    reserved = {r["seed"] for r in rows if r.get("seed") is not None}
    for r in rows:
        if r.get("snapshot") and not force:
            skipped += 1
            continue
        if r.get("seed") is None:
            r["seed"] = random_seed(reserved)
        eff = effective_settings(r['batch_id'], r)
        snap, cfg_hash = freeze_plan(r, eff, lib, nt)
        updates.append((json.dumps(snap, ensure_ascii=False), cfg_hash, snap['seed'], snap['fw'], snap['fh'],
                        snap['ratio'], r['id']))

    if updates:
        DB.many("UPDATE tasks SET snapshot=?, cfg_hash=?, seed=?, w=?, h=?, ratio=? WHERE id=?", updates)
    return {"frozen": len(updates), "skipped": skipped}



from scheduler import Scheduler  # noqa: E402

SCH = Scheduler()



