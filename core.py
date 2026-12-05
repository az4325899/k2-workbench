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

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(HERE)
DATA = os.path.join(HERE, "data")
STATIC = os.path.join(HERE, "static")
DB = os.environ.get("STUDIO_DB") or os.path.join(DATA, "studio.db")
SCHEMA_VERSION = 3      # 每次改表结构就 +1；迁移按版本号判断，避免重复 ALTER
COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
def _detect_comfy() -> str:
    """ComfyUI 根目录：环境变量优先，其次常见安装位置，最后给出通用默认值。"""
    env = os.environ.get("COMFY_DIR")
    if env:
        return env
    for p in (r"E:/ai/ComfyUI", os.path.join(WS, "ComfyUI"),
              os.path.expanduser("~/ComfyUI"), r"C:/ComfyUI"):
        if os.path.isfile(os.path.join(p, "main.py")):
            return p
    return r"E:/ai/ComfyUI"


COMFY_ROOT = _detect_comfy()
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
LORA_DIR = os.environ.get("STUDIO_LORA_DIR") or os.path.join(COMFY_ROOT, "models", "loras")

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
    "upMode": "latent",      # latent=latent 放大后二次采样重绘 | direct=按放大后的尺寸直出（单阶段）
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
    "outDir": os.path.join(OUT_ROOT, "studio"),
    "maxRetry": 2,
    "skipExisting": False,      # 断点续跑：仅在证据链确认「同任务同参数已出图」时跳过
    "vramPolicy": "auto",   # auto | performance | lowvram
    # ---- ComfyUI 启动器（留空=自动探测；不覆盖用户已有实例）
    "comfyDir": "",
    "comfyArgs": "--lowvram --preview-method auto",
    "loraCombos": [],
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
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def init(self):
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
            # 轻量迁移：老库补列
            for sql in (
                "ALTER TABLE images ADD COLUMN rating INTEGER DEFAULT 0",
                "ALTER TABLE images ADD COLUMN fav INTEGER DEFAULT 0",
                "ALTER TABLE images ADD COLUMN variant TEXT DEFAULT 'original'",
                "ALTER TABLE images ADD COLUMN meta_ok INTEGER DEFAULT 0",
                "ALTER TABLE tasks ADD COLUMN client_id TEXT",
                "ALTER TABLE tasks ADD COLUMN attempt_id TEXT",
                "ALTER TABLE tasks ADD COLUMN recovery_reason TEXT",
                "ALTER TABLE tasks ADD COLUMN cfg_hash TEXT",
                "ALTER TABLE batches ADD COLUMN overrides TEXT",
                "ALTER TABLE batches ADD COLUMN archived INTEGER DEFAULT 0",
                "ALTER TABLE tasks ADD COLUMN overrides TEXT",
                "ALTER TABLE tasks ADD COLUMN locked TEXT",
                "ALTER TABLE tasks ADD COLUMN creation_source TEXT",
                "ALTER TABLE tasks ADD COLUMN out_meta TEXT",
                "ALTER TABLE tasks ADD COLUMN save_error TEXT",
                "ALTER TABLE attempts ADD COLUMN workflow TEXT",
                "ALTER TABLE images ADD COLUMN src_batch_id INTEGER",
                "ALTER TABLE images ADD COLUMN src_batch_name TEXT",
                "ALTER TABLE images ADD COLUMN ratio TEXT",
                "ALTER TABLE images ADD COLUMN aspect REAL",
                "ALTER TABLE images ADD COLUMN attempt_id TEXT",
                "ALTER TABLE images ADD COLUMN out_index INTEGER DEFAULT 0",
                "ALTER TABLE images ADD COLUMN cfg_hash TEXT",
                "ALTER TABLE attempts ADD COLUMN client_id TEXT",
            ):
                try:
                    c.execute(sql)
                except Exception:
                    pass
            if not c.execute("SELECT 1 FROM batches LIMIT 1").fetchone():
                c.execute("INSERT INTO batches(project_id,name,created_at,updated_at) VALUES(1,'批次 1',?,?)",
                          (now(), now()))
            # 索引要在补列之后建
            for sql in ("CREATE INDEX IF NOT EXISTS idx_images_rating ON images(rating, id)",
                        "CREATE INDEX IF NOT EXISTS idx_images_scope ON images(batch_id, id DESC)"):
                try:
                    c.execute(sql)
                except Exception:
                    pass
            # 记录结构版本：老库第一次打开会补到当前版本；后续迁移以它为准
            try:
                if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                    c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            except Exception:
                pass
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
            if k not in DEFAULTS:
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
RE_HEAD = re.compile(r"^(?:\((\d{1,5})\)|(\d{1,5})\s*[.)、:：\-–—·•|｜）】\]]|第\s*(\d{1,5})\s*[条项章节]?\s*[：:、.\-]?|([①-⑳]))\s*(.+)$")
# Markdown 标题：`## 001｜标题` —— 编号是名字，不是提示词正文
RE_MD_HEAD = re.compile(r"^#{1,6}\s*(?:(\d{1,5})\s*[｜|.、:：\-–—]\s*)?(\S.*)$")
RE_PURE_RATIO = re.compile(r"^[\d\s:：x×]{3,14}$")


def clean_line(raw: str) -> str:
    t = str(raw).replace("\u00a0", " ").replace("\u3000", " ")
    t = re.sub(r"^\s*#{1,6}\s*", "", t)
    t = re.sub(r"^\s*>+\s*", "", t)
    t = re.sub(r"^\s*[-*+•·]\s+", "", t)
    t = re.sub(r"\*\*|__|`", "", t)
    t = re.sub(r"^[*_]+|[*_]+$", "", t)
    t = re.sub(r"^[【\[［]\s*", "", t)
    t = re.sub(r"\s*[】\]］]$", "", t)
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
        return f"{a//g}:{b//g}"
    return ""


def parse_prompts(text: str) -> list[dict]:
    lines = [clean_line(x) for x in str(text or "").splitlines()]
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
        if not t:
            continue
        if re.fullmatch(r"[=\-_*~—–·•\s]{3,}", t):
            continue
        if RE_GROUP.match(t) and not RE_HEAD.match(t):
            push()
            mode = "idle"
            continue
        mh = RE_MD_HEAD.match(t)
        if mh and not RE_PURE_RATIO.match(t):
            if heads == 0:
                cur = None
            else:
                push()
            heads += 1
            cur = {"name": (mh.group(2) or "").strip(" #*"), "prompt": "", "neg": "", "ratio": ""}
            mode = "head"
            continue
        if RE_PURE_RATIO.match(t):
            r = norm_ratio(t)
            if r:
                cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
                cur["ratio"] = r
                mode = "ratio"
                continue
        m = RE_HEAD.match(t)
        if m:
            if heads == 0:
                cur = None
            else:
                push()
            heads += 1
            cur = {"name": (m.group(5) or "").strip(" 、.．:：-·•|｜"), "prompt": "", "neg": "", "ratio": ""}
            mode = "head"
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
            mode = "head"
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
            mode = lab
            continue
        cur = cur or {"name": "", "prompt": "", "neg": "", "ratio": ""}
        if mode == "neg":
            cur["neg"] += " " + t
        elif mode == "ratio":
            r = norm_ratio(t)
            if r:
                cur["ratio"] = r
        elif mode == "head":
            if not cur["prompt"] and len(t) > 60:
                cur["prompt"] = t
                mode = "body"
            else:
                cur["name"] += " " + t
        elif mode == "body":
            cur["prompt"] += " " + t
        elif mode == "theme":
            pass
        else:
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
            tmp = dst + ".part"
            out.save(tmp, "PNG", pnginfo=info)
            os.replace(tmp, dst)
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


def comfy_alive() -> bool:
    if comfy_is_down():
        return False
    try:
        comfy_probe("/system_stats", timeout=3)
        return True
    except Exception:
        return False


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


def _pid_alive(pid: int) -> bool:
    """只用 PID 判断我们自己拉起的进程是否还活着；不碰别人的进程。"""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"],
                                 capture_output=True, text=True, timeout=8).stdout
            return str(int(pid)) in out
        except Exception:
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


def lora_category(name: str, note: dict | None = None) -> str:
    note = note or {}
    src = str(note.get("src", "")).lower()
    if "官方" in str(note.get("src", "")) or "official" in src or             re.match(r"^krea2_(darkbrush|dotmatrix|kidsdrawing|neondrip|rainywindow|retroanime|softwatercolor|sunsetblur|vintagetarot)", name):
        return "官方风格"
    if re.search(r"niji|kazutake|kieed|endfi|anime in real|画风|style", src + name.lower()):
        return "画师画风"
    if re.search(r"auroral|masterpiece|quality", src + name.lower()):
        return "光影画质"
    if re.search(r"priestess|character|角色", src + name.lower()):
        return "角色"
    return "其他"


ARCH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "lora_arch.json")
_COMPAT_CACHE: dict = {}
_UNET_INDEX: dict = {}


def _st_header(path: str):
    """只读 safetensors 的 JSON 头部（不加载权重，几毫秒）。"""
    try:
        import struct
        with open(path, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            if n <= 0 or n > 64 * 1024 * 1024:
                return None
            return json.loads(f.read(n).decode("utf-8"))
    except Exception:
        return None


def _find_model_file(kind: str, name: str) -> str:
    """在 ComfyUI 的模型目录里找文件（用于读取权重键）。"""
    if not name:
        return ""
    dirs = {"unet": ["diffusion_models", "unet"], "lora": ["loras"]}.get(kind, [])
    base = os.path.dirname(LORA_DIR)
    for d in dirs:
        p = os.path.join(base, d, name)
        if os.path.isfile(p):
            return p
    return ""


def _compat_load():
    if _COMPAT_CACHE:
        return
    try:
        with open(ARCH_FILE, encoding="utf-8") as f:
            _COMPAT_CACHE.update(json.load(f))
    except Exception:
        pass


def _compat_save():
    try:
        os.makedirs(os.path.dirname(ARCH_FILE), exist_ok=True)
        with open(ARCH_FILE, "w", encoding="utf-8") as f:
            json.dump(_COMPAT_CACHE, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def _unet_index(unet_name: str) -> set:
    """UNET 的模块路径前缀集合（判断 LoRA 目标模块是否真实存在）。"""
    if unet_name in _UNET_INDEX:
        return _UNET_INDEX[unet_name]
    idx = set()
    path = _find_model_file("unet", unet_name)
    hdr = _st_header(path) if path else None
    if hdr:
        for k in hdr:
            if k == "__metadata__":
                continue
            m = re.sub(r"\.(weight_scale|scale|weight|bias|comfy_quant)$", "", k)
            parts = m.split(".")
            for i in range(1, len(parts) + 1):
                idx.add(".".join(parts[:i]))
    _UNET_INDEX[unet_name] = idx
    return idx


def _lora_modules(name: str) -> list:
    """LoRA 的目标模块路径（统一 kohya / diffusers / Comfy 三种命名）。"""
    path = _find_model_file("lora", name)
    hdr = _st_header(path) if path else None
    if not hdr:
        return []
    out = []
    for k in hdr:
        if k == "__metadata__":
            continue
        if k.endswith(".alpha"):
            k2 = k[:-6]
        elif k.endswith(".lora_A.weight") or k.endswith(".lora_B.weight"):
            k2 = k.rsplit(".lora_", 1)[0]
        else:
            continue
        for pre in ("model.diffusion_model.", "diffusion_model.", "transformer."):
            if k2.startswith(pre):
                k2 = k2[len(pre):]
                break
        if k2.startswith("lora_te") or k2.startswith("text_encoders") or k2.startswith("te_"):
            continue
        if k2.startswith("lora_unet_"):
            k2 = k2[len("lora_unet_"):]
        if k2.startswith("lora_"):
            continue
        out.append(k2.replace("_", "."))
    return out


def lora_match(name: str, unet_name: str | None = None) -> dict:
    """LoRA 与 UNET 的权重键匹配率（真实证据，不是文件名判断）。"""
    _compat_load()
    unet = unet_name or DEFAULTS["unet"]
    key = unet + "|" + name
    if key in _COMPAT_CACHE:
        return _COMPAT_CACHE[key]
    mods = _lora_modules(name)
    idx = _unet_index(unet)
    if not mods:
        out = {"ratio": 0.0, "matched": 0, "total": 0, "arch": "unknown",
               "evidence": "无法读取 LoRA 权重键"}
    elif not idx:
        out = {"ratio": 0.0, "matched": 0, "total": len(mods), "arch": "unknown",
               "evidence": "无法读取 UNET 权重键（模型文件缺失）"}
    else:
        hit = sum(1 for m in mods if m in idx)
        ratio = hit / len(mods)
        if ratio >= 0.8:
            arch, evidence = "krea2", "权重键匹配 %d/%d" % (hit, len(mods))
        elif ratio >= 0.2:
            arch, evidence = "partial", "仅部分匹配 %d/%d" % (hit, len(mods))
        else:
            arch, evidence = "mismatch", "权重键不匹配 %d/%d" % (hit, len(mods))
        out = {"ratio": round(ratio, 3), "matched": hit, "total": len(mods),
               "arch": arch, "evidence": evidence}
    _COMPAT_CACHE[key] = out
    _compat_save()
    return out


_COMPAT_RESOLVER = None


def set_compat_resolver(fn) -> None:
    """由 library 注册：用「实测加载记录」覆盖纯键匹配判断（避免误杀）。"""
    global _COMPAT_RESOLVER
    _COMPAT_RESOLVER = fn


def lora_compat(name: str, nt: dict | None = None, unet_name: str | None = None) -> dict:
    """兼容性结论：compatible / partial / incompatible / unverified。

    依据权重键与当前 UNET 的实际匹配率；文件名与备注只作辅助，不参与判定。
    """
    if _COMPAT_RESOLVER and not unet_name:
        try:
            got = _COMPAT_RESOLVER(name)
            if got:
                return got
        except Exception:
            pass
    m = lora_match(name, unet_name)
    r = m["ratio"]
    if m["total"] == 0:
        status = "unverified"
    elif r >= 0.8:
        status = "preliminary"      # 键匹配高＝初步匹配，不等于已验证
    elif r >= 0.2:
        status = "partial"
    else:
        status = "unverified"      # 键名匹配对 diffusers 命名会误判，低匹配不能直接判死
    return dict(m, status=status, name=name)


def compatible_loras(lib: list[str], nt: dict | None = None,
                     unet_name: str | None = None) -> tuple[list[str], list[dict]]:
    """返回 (可安全挂载列表, 被排除列表)。只有键匹配率 ≥80% 才算兼容。"""
    ok, bad = [], []
    for n in lib:
        c = lora_compat(n, nt, unet_name)
        if c["status"] in ("verified", "preliminary", "compatible"):
            ok.append(n)
        else:
            bad.append(c)
    return ok, bad


def build_pool(s: dict, lib: list[str], nt: dict) -> list[str]:
    """随机候选池。

    - 只收键匹配率 ≥80% 的 LoRA；不匹配/未验证的一律不入池，更不回退整库。
    - 任何模式下 on=false / loraDisabled / loraExclude 都不参与。
    """
    mode = s.get("loraPool") or "all_krea"
    ok, _bad = compatible_loras(lib, nt, s.get("unet"))
    disabled = set(s.get("loraExclude") or []) | set(s.get("loraDisabled") or [])
    for l in (s.get("loraFixed") or []):
        if l.get("name") and l.get("on") is False:
            disabled.add(l["name"])
    ok = [n for n in ok if n not in disabled]

    if mode == "custom":
        return [n for n in (s.get("loraPicks") or []) if n in ok]
    if mode == "all":
        return list(ok)
    if mode == "category":
        cat = s.get("loraCategory") or "官方风格"
        return [n for n in ok if lora_category(n, (nt or {}).get(n)) == cat]
    if mode == "groups":
        names = []
        for g in (s.get("loraGroups") or []):
            for n in (g.get("members") or []):
                if n in ok and n not in names:
                    names.append(n)
        return names
    if mode == "workflow":
        return [l["name"] for l in (s.get("loraFixed") or [])
                if l.get("name") in ok and l.get("on") is not False]
    krea = [n for n in ok if re.search(r"krea|niji|kazutake|kieed|endfi", n, re.I)]
    for k in (nt or {}):
        if k in ok and k not in krea:
            if "krea" in json.dumps((nt or {}).get(k) or {}, ensure_ascii=False).lower():
                krea.append(k)
    return krea


def lora_pool_diag(s: dict, lib: list[str], nt: dict) -> str:
    """随机池为空时给出可执行的中文原因；正常则返回空串。不静默改参数。"""
    mode = s.get("loraMode") or "random"
    if mode in ("none", "fixed"):
        return ""
    if build_pool(s, lib, nt):
        return ""
    pm = s.get("loraPool") or "all_krea"
    if pm == "custom":
        picks = s.get("loraPicks") or []
        if not picks:
            return "LoRA 随机池是「自定义」但一个都没选，本张不会挂 LoRA"
        ok, _ = compatible_loras(lib, nt, s.get("unet"))
        miss = [n for n in picks if n not in ok]
        return f"自定义池 {len(miss)}/{len(picks)} 个不兼容或被禁用，本张不会挂 LoRA"
    if pm == "category":
        return f"分类「{s.get('loraCategory')}」没有兼容且启用的 LoRA，本张不会挂 LoRA"
    if pm == "groups":
        if not (s.get("loraGroups") or []):
            return "分类型随机还没配置分组，本张不会挂 LoRA"
        return "分类型随机的分组里没有兼容且启用的 LoRA，本张不会挂 LoRA"
    return "没有兼容且启用的 LoRA，本张不会挂 LoRA"


def mulberry32(a: int):
    state = a & 0xFFFFFFFF

    def rnd():
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = state
        t = (t ^ (t >> 15)) * (t | 1) & 0xFFFFFFFF
        t ^= (t + ((t ^ (t >> 7)) * (t | 61) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296

    return rnd


def resolve_group_loras(s: dict, seed: int, idx: int, lib: list[str], nt: dict) -> list[dict]:
    """分类型随机：每个分组只从自己的成员里抽 min–max 个，再合并。

    同一 seed/idx 结果固定；分组之间互不串池，禁用/不兼容/已抽中的自动跳过。
    """
    groups = [g for g in (s.get("loraGroups") or []) if isinstance(g, dict)]
    ok, _bad = compatible_loras(lib, nt, s.get("unet"))
    ok_set = set(ok)
    disabled = set(s.get("loraExclude") or []) | set(s.get("loraDisabled") or [])
    rs = int(s.get("loraSeed") or 0) or seed
    rnd = mulberry32((rs ^ ((idx + 1) * 2654435761)) & 0xFFFFFFFF)
    wmin, wmax = sorted([float(s.get("loraWMin", 0.3)), float(s.get("loraWMax", 0.85))])
    clip_from_fixed = {l["name"]: float(l.get("clipWeight") or 0)
                       for l in (s.get("loraFixed") or []) if l.get("name")}
    out: list[dict] = []
    seen: set[str] = set()
    for g in groups:
        members = [n for n in (g.get("members") or [])
                   if n and n not in seen and n not in disabled and n in ok_set]
        if not members:
            continue
        try:
            lo = max(0, int(g.get("min", 1)))
            hi = max(0, int(g.get("max", lo)))
        except Exception:
            lo, hi = 1, 1
        if hi < lo:
            lo, hi = hi, lo
        k = min(len(members), lo + int(rnd() * (hi - lo + 1)))
        arr = list(members)
        for i in range(len(arr) - 1, 0, -1):
            j = int(rnd() * (i + 1))
            arr[i], arr[j] = arr[j], arr[i]
        for n in arr[:k]:
            w = round((wmin + rnd() * (wmax - wmin)) * 20) / 20
            out.append({"name": n, "weight": max(0.05, round(w, 2)),
                        "clipWeight": clip_from_fixed.get(n, 0.0)})
            seen.add(n)
    cap = float(s.get("loraWSumMax") or 0)
    if cap > 0 and len(out) > 1:
        total = sum(x["weight"] for x in out)
        if total > cap:
            r = cap / total
            for x in out:
                x["weight"] = max(0.05, round(x["weight"] * r, 2))
    return out


def resolve_loras(s: dict, seed: int, idx: int, lib: list[str], nt: dict) -> list[dict]:
    """返回 [{name, weight, clipWeight}]；随机逻辑与前端一致，保证可复现。"""
    mode = s.get("loraMode") or "random"
    disabled = set(s.get("loraDisabled") or []) | set(s.get("loraExclude") or [])
    fixed = [l for l in (s.get("loraFixed") or [])
             if l.get("name") and l.get("on") is not False and l["name"] not in disabled]
    if mode == "none":
        return []
    if mode == "fixed":
        return [{"name": l["name"], "weight": round(float(l.get("weight", 1.0)), 2),
                 "clipWeight": round(float(l.get("clipWeight") or 0), 3)} for l in fixed]
    if mode in ("random", "custom_pool") and str(s.get("loraPool") or "") == "groups":
        return resolve_group_loras(s, seed, idx, lib, nt)

    core = ([l for l in (s.get("loraCore") or []) if l.get("name") and l.get("on") is not False]
            if mode == "core_aux" else [])
    pool = build_pool(s, lib, nt)
    if mode == "core_aux":
        pool = [n for n in (s.get("loraAux") or []) if n in lib] or pool
    exclude = set(s.get("loraExclude") or [])
    pool = [n for n in pool if n not in exclude and n not in {c["name"] for c in core}]
    if not pool and not core:
        return []

    rs = int(s.get("loraSeed") or 0) or seed
    rnd = mulberry32((rs ^ ((idx + 1) * 2654435761)) & 0xFFFFFFFF)
    lo = int(min(s.get("loraMin", 1), s.get("loraMax", 3)))
    hi = int(max(s.get("loraMin", 1), s.get("loraMax", 3)))
    lo = max(0, lo - len(core))
    hi = max(0, hi - len(core))
    k = min(len(pool), lo + int(rnd() * (hi - lo + 1))) if pool else 0

    arr = list(pool)
    for i in range(len(arr) - 1, 0, -1):
        j = int(rnd() * (i + 1))
        arr[i], arr[j] = arr[j], arr[i]

    wmin, wmax = sorted([float(s.get("loraWMin", 0.3)), float(s.get("loraWMax", 0.85))])
    out = [{"name": c["name"], "weight": round(float(c.get("weight", 1.0)), 2),
            "clipWeight": float(c.get("clipWeight") or 0)} for c in core]
    wf_clip = {l["name"]: float(l.get("clipWeight") or 0) for l in fixed}
    for n in arr[:k]:
        w = round((wmin + rnd() * (wmax - wmin)) * 20) / 20
        out.append({"name": n, "weight": max(0.05, round(w, 2)), "clipWeight": wf_clip.get(n, 0.0)})

    cap = float(s.get("loraWSumMax") or 0)
    if cap > 0 and len(out) > 1:
        total = sum(x["weight"] for x in out)
        if total > cap:
            r = cap / total
            for x in out:
                x["weight"] = max(0.05, round(x["weight"] * r, 2))
    return out


# ------------------------------------------------------------------ 工作流构建
def build_workflow(snap: dict, prompt: str, neg: str, seed: int, w: int, h: int,
                   fw: int, fh: int, loras: list[dict], prefix: str) -> dict:
    unet = snap.get("unet")
    is_gguf = str(unet).lower().endswith(".gguf")
    # direct：一次性按放大后的尺寸生成，不插入 latent 放大与二次采样
    direct = str(snap.get("upMode") or "latent").lower() == "direct"
    lw, lh = (fw, fh) if direct else (w, h)
    g = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet}} if is_gguf
        else {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": snap.get("clip"), "type": snap.get("clipType", "krea2"), "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": snap.get("vae")}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": neg}} if float(snap.get("cfg") or 1) > 1.01
        else {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": lw, "height": lh, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
            "seed": seed, "steps": int(snap.get("steps", 8)), "cfg": float(snap.get("cfg", 1.0)),
            "sampler_name": snap.get("sampler", "euler"),
            "scheduler": snap.get("scheduler", "simple"),
            "denoise": float(snap.get("denoise", 1.0))}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefix}},
    }
    mo, co, n = ["1", 0], ["2", 0], 30
    for l in loras:
        sid = str(n)
        n += 1
        cw = float(l.get("clipWeight") or 0)
        if cw != 0:          # 非零（含负值）都要走 LoraLoader，负权重是合法调节手段
            g[sid] = {"class_type": "LoraLoader", "inputs": {"model": mo, "clip": co, "lora_name": l["name"],
                                                             "strength_model": float(l["weight"]),
                                                             "strength_clip": cw}}
            mo, co = [sid, 0], [sid, 1]
        else:
            g[sid] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": mo, "lora_name": l["name"],
                                                                      "strength_model": float(l["weight"])}}
            mo = [sid, 0]
    g["4"]["inputs"]["clip"] = co
    if g["5"]["class_type"] == "CLIPTextEncode":
        g["5"]["inputs"]["clip"] = co
    g["7"]["inputs"]["model"] = mo

    up = 0.0 if direct else float(snap.get("up") or 1)
    plan = pass_plan(snap)
    nid = 60

    def add(cls: str, inputs: dict):
        nonlocal nid
        sid = str(nid)
        nid += 1
        g[sid] = {"class_type": cls, "inputs": inputs}
        return [sid, 0]

    init_name = str(snap.get("initImage") or "")
    if init_name:
        # 图生图续采样：从已有图片开始，每轮「latent 放大 + 重采样」直到目标轮次
        pixels = add("LoadImage", {"image": init_name})
        for i in range(max(1, plan["extra"] or 1)):
            latent = add("VAEEncode", {"pixels": pixels, "vae": ["3", 0]})
            latent = add("LatentUpscaleBy", {"samples": latent, "upscale_method": "nearest-exact",
                                             "scale_by": plan["factor"]})
            ks = add("KSampler", {
                "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": latent,
                "seed": seed + i * 17, "steps": plan["steps"],
                "cfg": float(snap.get("cfg", 1.0)),
                "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
                "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
                "denoise": plan["denoise"]})
            pixels = add("VAEDecodeTiled", {"samples": ks, "vae": ["3", 0], "tile_size": 512,
                                            "overlap": 64, "temporal_size": 64, "temporal_overlap": 8})
        # 续采样不经过文生图起点，去掉空白 latent 与首轮采样，避免留下无用节点
        for dead in ("6", "7", "8"):
            g.pop(dead, None)
        g["9"]["inputs"]["images"] = pixels
        return g

    head = ["8", 0]
    if up > 1:
        if snap.get("importOutputEdge") or snap.get("importNativeEdge"):
            g["12"] = {"class_type": "LatentUpscale", "inputs": {
                "samples": ["7", 0], "upscale_method": "nearest-exact",
                "width": fw, "height": fh, "crop": "disabled"}}
        else:
            g["12"] = {"class_type": "LatentUpscaleBy", "inputs": {
                "samples": ["7", 0], "upscale_method": "nearest-exact",
                "scale_by": max(fw / max(w, 1), fh / max(h, 1))}}
        g["13"] = {"class_type": "KSampler", "inputs": {
            "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["12", 0],
            "seed": seed + 11, "steps": int(snap.get("upSteps", 8)),
            "cfg": float(snap.get("upCfg", snap.get("cfg", 1.0))),
            "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
            "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
            "denoise": float(snap.get("upDen", 0.42))}}
        g["14"] = {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["13", 0], "vae": ["3", 0],
                                                             "tile_size": 512, "overlap": 64,
                                                             "temporal_size": 64, "temporal_overlap": 8}}
        head = ["14", 0]
    for i in range(plan["extra"]):
        latent = add("VAEEncode", {"pixels": head, "vae": ["3", 0]})
        latent = add("LatentUpscaleBy", {"samples": latent, "upscale_method": "nearest-exact",
                                        "scale_by": plan["factor"]})
        ks = add("KSampler", {
            "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": latent,
            "seed": seed + 31 + i * 17, "steps": plan["steps"],
            "cfg": float(snap.get("cfg", 1.0)),
            "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
            "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
            "denoise": plan["denoise"]})
        head = add("VAEDecodeTiled", {"samples": ks, "vae": ["3", 0], "tile_size": 512, "overlap": 64,
                                     "temporal_size": 64, "temporal_overlap": 8})
    g["9"]["inputs"]["images"] = head
    return g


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


MIN_UP_STEPS = 4        # 二阶段最少步数：1–3 步会把 LatentUpscale 的伪影固化（实测网格纹）


def validate_upscale(s: dict) -> list[str]:
    """二阶参数体检：返回问题列表（空=通过）。不静默改值。"""
    errs = []
    try:
        up = float(s.get("up") or 1)
        us = int(s.get("upSteps") or 0)
    except Exception:
        return errs
    if up > 1.001 and us < MIN_UP_STEPS and str(s.get("upMode") or "latent").lower() != "direct":
        errs.append(f"二阶段放大 ×{up} 但步数只有 {us}（最少 {MIN_UP_STEPS}）："
                    f"1–3 步会在放大后留下网格纹与涂抹，请在「二段」里把步数调到 8")
    if up > 1.001:
        try:
            den = float(s.get("upDen") or 0)
        except Exception:
            den = 0
        if den <= 0.05:
            errs.append(f"二阶段 denoise={den} 过低，放大后几乎没有重绘，会保留放大插值的糊感")
    return errs


def pass_plan(s: dict) -> dict:
    """追加采样规划：总轮次 2–4 → 额外轮次 0–2，并给出每轮的倍数与重绘参数。"""
    try:
        total = int(s.get("upPasses") or 2)
    except Exception:
        total = 2
    total = max(2, min(4, total))
    try:
        factor = float(s.get("upPassFactor") or 1.35)
    except Exception:
        factor = 1.35
    factor = min(2.0, max(1.05, factor))
    try:
        denoise = float(s.get("upPassDenoise") if s.get("upPassDenoise") is not None else 0.3)
    except Exception:
        denoise = 0.3
    denoise = min(0.9, max(0.05, denoise))
    try:
        steps = int(s.get("upPassSteps") or 8)
    except Exception:
        steps = 8
    return {"total": total, "extra": total - 2, "factor": factor,
            "denoise": denoise, "steps": max(MIN_UP_STEPS, min(40, steps))}


def pass_final_size(s: dict, w: int, h: int) -> tuple[int, int]:
    """把追加轮次算进最终尺寸（8 对齐），超过长边上限则拒绝而不是悄悄缩水。"""
    plan = pass_plan(s)
    if not plan["extra"]:
        return w, h
    fw = round(w * plan["factor"] ** plan["extra"])
    fh = round(h * plan["factor"] ** plan["extra"])
    fw, fh = max(8, round(fw / 8) * 8), max(8, round(fh / 8) * 8)
    try:
        cap = int(s.get("upPassMax") or 4096)
    except Exception:
        cap = 4096
    if max(fw, fh) > cap:
        raise ValueError(f"追加 {plan['extra']} 轮后长边 {max(fw, fh)}px 超过上限 {cap}px："
                         f"调小每轮倍数或轮次，或在设置里提高上限")
    return fw, fh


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


def freeze_plan(row: dict, eff: dict, lib: list, nt: dict) -> tuple[dict, str]:
    """为单条任务生成不可变快照（不落库）。

    抽卡预览 / 入队 / 批量冻结共用同一实现，保证「预览看到的参数」与
    「真正提交给 ComfyUI 的工作流」逐字段一致。
    """
    verr = validate_upscale(eff)
    if verr:
        raise ValueError("；".join(verr))
    seed = int(row.get("seed") or 0) or (int(time.time() * 1000) % 2_000_000_000)
    loras = resolve_loras(eff, seed, int(row.get("idx") or 0), lib, nt)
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
    pos = ", ".join([x for x in [prefix_s, injected, suffix_s] if x])
    neg = raw_neg or str(eff.get("universalNeg") or "").strip() or DEFAULT_NEG

    snap = dict(eff)
    snap.update({
        "loras": loras, "seed": seed,
        "bw": bw, "bh": bh, "stage2w": sw, "stage2h": sh, "fw": fw, "fh": fh,
        "ratio": ratio,
        "rawPrompt": raw_prompt, "rawNegative": raw_neg,
        "prefix": prefix_s, "suffix": suffix_s, "injectedTriggers": triggers,
        "finalPrompt": pos, "finalNegative": neg, "negative": neg,
        "frozen_at": now(), "snapshot_version": 3,
    })
    wf = build_workflow(snap, pos, neg, seed, bw, bh, sw, sh, loras,
                        f"studio/{safe_name(row.get('name') or 'task')}")
    snap["workflow"] = wf
    cfg_hash = sha(json.dumps([pos, neg, seed, bw, bh, fw, fh, loras, eff.get("unet"),
                               eff.get("steps"), eff.get("cfg"), eff.get("sampler"),
                               eff.get("scheduler"), eff.get("denoise")], sort_keys=True))
    return snap, cfg_hash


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
    for r in rows:
        if r.get("snapshot") and not force:
            skipped += 1
            continue
        eff = effective_settings(batch_id, r)
        snap, cfg_hash = freeze_plan(r, eff, lib, nt)
        updates.append((json.dumps(snap, ensure_ascii=False), cfg_hash, snap['seed'], snap['fw'], snap['fh'],
                        snap['ratio'], r['id']))

    if updates:
        DB.many("UPDATE tasks SET snapshot=?, cfg_hash=?, seed=?, w=?, h=?, ratio=? WHERE id=?", updates)
    return {"frozen": len(updates), "skipped": skipped}


class Scheduler:
    def __init__(self):
        self.lock = threading.RLock()      # 可重入：run_batch → switch_scope 需嵌套加锁
        self.thread = None
        self.running_batch = 0
        self.mode = "idle"          # idle | running | paused | draining
        self.cancel_pid = ""        # 用户要求取消的当前 prompt
        self.scope_ids = None
        self.switch_to = None       # 仅执行这些任务（None=整批）
        self.run_kind = ""          # batch | matrix
        self.current_task = 0
        self.current_prompt = ""
        self.t0 = 0
        self.paused_at = 0
        self.paused_total = 0
        self.last_error = ""
        self.subs = []              # (queue, event) 简单 SSE 订阅
        self.sub_lock = threading.Lock()

    # ---- SSE
    def subscribe(self):
        import queue
        q = queue.Queue(maxsize=100)
        with self.sub_lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.sub_lock:
            if q in self.subs:
                self.subs.remove(q)

    def broadcast(self, payload: dict):
        with self.sub_lock:
            dead = []
            for q in self.subs:
                try:
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
            for q in dead:
                self.subs.remove(q)

    # ---- 状态
    def stats(self, batch_id=None) -> dict:
        where = "WHERE batch_id=?" if batch_id else ""
        args = (batch_id,) if batch_id else ()
        rows = DB.q(f"SELECT status, COUNT(*) n FROM tasks {where} GROUP BY status", args)
        cnt = {r["status"]: r["n"] for r in rows}
        total = sum(cnt.values())
        done = cnt.get("completed", 0)
        fail = cnt.get("failed", 0) + cnt.get("interrupted", 0)
        elapsed = (time.time() - self.t0) - (self.paused_total + ((time.time() - self.paused_at) if self.mode == "paused" else 0)) if self.t0 else 0
        fin = done + fail
        eta = (elapsed / fin * (total - fin)) if fin and total > fin else 0
        vram = {}
        try:
            st = comfy_probe("/system_stats", timeout=3)
            for d in st.get("devices", []):
                vram = {"total": round(d.get("vram_total", 0) / 1024 / 1024),
                        "free": round(d.get("vram_free", 0) / 1024 / 1024)}
                break
        except Exception:
            pass
        cur_pid = ""
        try:
            row = DB.q("SELECT prompt_id FROM tasks WHERE id=?", (self.current_task,), one=True) if self.current_task else None
            cur_pid = (row or {}).get("prompt_id") or ""
        except Exception:
            pass
        return {"mode": self.mode, "batch": self.running_batch, "counts": cnt, "total": total,
                "switch_pending": bool(self.switch_to), "switch_ids": list(self.switch_to or []),
                "scope_ids": list(self.scope_ids or []),
                "prompt_id": cur_pid,
                "client_id": CLIENT_ID,
                "done": done, "fail": fail, "pending": cnt.get("pending", 0) + cnt.get("draft", 0),
                "running": cnt.get("running", 0) + cnt.get("submitted", 0) + cnt.get("saving", 0),
                "elapsed": round(max(0, elapsed)), "eta": round(eta), "vram": vram,
                "current": self.current_task, "error": self.last_error,
                "comfy": comfy_alive()}

    # ---- 控制
    def switch_scope(self, task_ids):
        """请求把派发范围切换为指定任务：当前这张跑完并保存后，只跑这些任务。"""
        ids = sorted({int(x) for x in (task_ids or [])})
        with self.lock:
            if not ids:
                return {"ok": False, "error": "未选择任务"}
            self.switch_to = ids
            self.scope_ids = ids
            if self.mode == "paused":
                self.paused_total += (time.time() - self.paused_at) if self.paused_at else 0
                self.paused_at = 0
                self.mode = "running"
        self.broadcast({"type": "state"})
        return {"ok": True, "switching": ids, "note": f"当前任务完成后切换到选中的 {len(ids)} 个任务"}

    def run_batch(self, batch_id: int, task_ids=None, mode: str = "append", kind: str = "batch"):
        with self.lock:
            alive = bool(self.thread and self.thread.is_alive()
                         and self.mode in ("running", "paused", "draining"))
            if alive:
                if self.run_kind == "matrix" and kind != "matrix":
                    return {"ok": False, "error": "矩阵正在生成中，请在矩阵完成后再执行普通队列"}
                # switch：切换派发范围（当前任务照常跑完并保存，之后只跑选中任务）
                if task_ids and mode == "switch":
                    return self.switch_scope(task_ids)
                # 追加：把新任务并入当前 scope，继续派发（不打断正在跑的那张）
                if task_ids:
                    cur = set(self.scope_ids or [])
                    self.scope_ids = sorted(cur | {int(x) for x in task_ids})
                    if self.mode in ("paused", "draining"):
                        self.paused_total += (time.time() - self.paused_at) if self.mode == "paused" else 0
                        self.paused_at = 0
                        self.mode = "running"
                    return {"ok": True, "appended": len(task_ids),
                            "note": "已追加到当前队列，不打断正在生成的任务"}
                return {"ok": False, "error": "已有任务在跑；如需追加，请指定任务"}
            scope_ids = [int(x) for x in task_ids] if task_ids else None
            if task_ids:
                qs = ",".join("?" * len(task_ids))
                DB.x(f"UPDATE tasks SET status='pending', error=NULL, save_error=NULL WHERE id IN ({qs}) "
                     f"AND status IN ('draft','failed','interrupted','cancelled','save_failed')", tuple(task_ids))
            try:
                frozen = freeze_batch(batch_id, task_ids)
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            # 已冻结的任务也要体检：快照里的二阶参数同样会决定画质
            try:
                if task_ids:
                    qs = ",".join("?" * len(task_ids))
                    rows = DB.q(f"SELECT id, snapshot FROM tasks WHERE id IN ({qs}) "
                                f"AND status IN ('pending','failed','interrupted','draft')", tuple(task_ids))
                else:
                    if self.scope_ids:
                        qs = ",".join("?" * len(self.scope_ids))
                        rows = DB.q(f"SELECT id, snapshot FROM tasks WHERE id IN ({qs}) "
                                    f"AND status IN ('pending','failed','interrupted','draft')",
                                    tuple(self.scope_ids))
                    else:
                        rows = DB.q("SELECT id, snapshot FROM tasks WHERE batch_id=? "
                                    "AND status IN ('pending','failed','interrupted','draft')", (batch_id,))
                bad = []
                for r0 in rows:
                    if not r0.get("snapshot"):
                        continue
                    try:
                        sn = json.loads(r0["snapshot"])
                    except Exception:
                        continue
                    if validate_upscale(sn):
                        bad.append(r0["id"])
                if bad:
                    return {"ok": False, "error":
                            ("以下任务的已冻结快照里二阶段步数过低（会糊图）：#" + "、#".join(map(str, bad[:8])) +
                             "。请把「二段步数」调到 8 后对这些任务点「重新冻结」，或删除后重新生成。"),
                            "refreeze": bad}
            except Exception:
                pass
            self.running_batch = batch_id
            self.scope_ids = sorted({int(x) for x in task_ids}) if task_ids else None
            self.run_kind = kind or "batch"
            self.mode = "running"
            self.cancel_pid = ""
            self.t0 = time.time()
            self.paused_total = 0
            self.paused_at = 0
            self.thread = threading.Thread(target=self._loop, args=(batch_id, scope_ids), daemon=True)
            self.thread.start()
        self.broadcast({"type": "state"})
        return {"ok": True, "frozen": frozen["frozen"], "kept": frozen["skipped"]}

    def pause(self):
        with self.lock:
            if self.mode == "running":
                self.mode = "paused"
                self.paused_at = time.time()
        self.broadcast({"type": "state"})
        return {"ok": True}

    def resume(self):
        with self.lock:
            if self.mode == "paused":
                self.paused_total += time.time() - self.paused_at
                self.paused_at = 0
                self.mode = "running"
        self.broadcast({"type": "state"})
        return {"ok": True}

    def stop_dispatch(self):
        """停止派发：当前这张继续跑完并正常保存，之后不再派发。"""
        with self.lock:
            if self.mode in ("running", "paused"):
                self.mode = "draining"
        self.broadcast({"type": "state"})
        return {"ok": True, "note": "已停止派发，当前任务会跑完并保存"}

    def cancel_current(self):
        """取消当前 GPU 任务：只定向中断自己的 prompt，并校验 ComfyUI 实际状态。"""
        pid = self.current_prompt
        tid = self.current_task          # 固定当前任务，避免中断后误标下一张
        if not pid:
            self.stop_dispatch()
            return {"ok": True, "note": "当前没有运行中的任务，仅停止派发"}
        try:
            comfy("/interrupt", {"prompt_id": pid}, timeout=6)
        except Exception as e:
            return {"ok": False, "error": f"中断请求失败：{e}"}
        # 校验：队列里不再有该 prompt 才算取消成功
        ok = False
        for _ in range(8):
            time.sleep(1)
            try:
                q = comfy("/queue", timeout=5)
                ids = {it[1] for it in (q.get("queue_running") or []) + (q.get("queue_pending") or [])}
                if pid not in ids:
                    ok = True
                    break
            except Exception:
                pass
        if ok and tid:
            DB.x("UPDATE tasks SET status='cancelled', error='用户取消' WHERE id=?", (tid,))
            self.broadcast({"type": "task", "id": tid, "status": "cancelled"})
        self.cancel_pid = pid
        with self.lock:
            self.mode = "draining" if self.mode == "running" else self.mode
        return {"ok": ok, "note": "已取消当前任务" if ok else "中断已发出，但 ComfyUI 仍在执行（请稍后确认）"}

    def cancel_pending(self):
        """取消本台排队未开始的任务。

        本机 ComfyUI `/queue {"delete": [...]}` 的实现是 `a[1] == id_to_delete`（server.py:1257），
        即按 **prompt_id** 删除，而不是队列序号；删除后必须重新查询确认仍然存在与否。
        """
        try:
            mine = {r["prompt_id"] for r in DB.q(
                "SELECT prompt_id FROM tasks WHERE client_id=? AND status IN ('submitted','pending') "
                "AND prompt_id IS NOT NULL", (CLIENT_ID,))}
            if not mine:
                return {"ok": True, "deleted": 0, "note": "没有本台排队任务"}
            q = comfy("/queue", timeout=5)
            targets = [it[1] for it in (q.get("queue_pending") or []) if it[1] in mine]
            if not targets:
                return {"ok": True, "deleted": 0, "note": "队列里没有本台的等待任务"}
            comfy("/queue", {"delete": targets}, timeout=5)
            # 复核：仍在队列里的不能标 cancelled
            q2 = comfy("/queue", timeout=5)
            left = {it[1] for it in (q2.get("queue_pending") or [])} | {it[1] for it in (q2.get("queue_running") or [])}
            gone = [p for p in targets if p not in left]
            still = [p for p in targets if p in left]
            for p in gone:
                DB.x("UPDATE tasks SET status='cancelled', error='用户取消排队' WHERE prompt_id=?", (p,))
            self.broadcast({"type": "state"})
            return {"ok": True, "deleted": len(gone), "stillQueued": len(still),
                    "note": f"已取消 {len(gone)} 个" + (f"，{len(still)} 个仍在队列" if still else "")}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def remove_from_scope(self, task_ids):
        """从当前派发范围剔除任务；若原范围被清空保留空列表，不退回整批。"""
        drop = {int(x) for x in (task_ids or [])}
        if not drop:
            return
        with self.lock:
            if self.scope_ids is not None:
                self.scope_ids = [x for x in self.scope_ids if x not in drop]
            if self.switch_to is not None:
                self.switch_to = [x for x in self.switch_to if x not in drop]

    def cancel_tasks(self, task_ids, batch_id=None):
        """按归属精确取消指定任务：本地等待/草稿直接取消，已提交/运行中需核验 client_id 与 ComfyUI 队列。"""
        ids = list(dict.fromkeys(int(x) for x in (task_ids or [])))
        if not ids:
            return {"ok": False, "cancelled": [], "failed": [], "error": "未指定任务"}
        marks = ",".join("?" * len(ids))
        rows = DB.q(f"SELECT id,batch_id,status,prompt_id,client_id FROM tasks WHERE id IN ({marks})", tuple(ids))
        by_id = {row["id"]: row for row in rows}
        cancelled, failed = [], []
        stop_after_current = False
        for tid in ids:
            row = by_id.get(tid)
            if not row or (batch_id is not None and row["batch_id"] != batch_id):
                failed.append({"id": tid, "error": "任务不存在或不属于当前批次"})
                continue
            st = row["status"]
            if st in ("pending", "draft"):
                self.remove_from_scope([tid])
                DB.x("UPDATE tasks SET status='cancelled', error='用户取消' WHERE id=? AND status IN ('pending','draft')", (tid,))
                self.broadcast({"type": "task", "id": tid, "status": "cancelled"})
                cancelled.append(tid)
            elif st in ("running", "submitted"):
                pid = row.get("prompt_id") or ""
                cid = row.get("client_id") or ""
                if cid and cid != CLIENT_ID:
                    failed.append({"id": tid, "error": "任务归属其他客户端，禁止越权取消"})
                    continue
                if tid == self.current_task or (pid and pid == self.current_prompt):
                    res = self.cancel_current()
                    if res.get("ok"):
                        stop_after_current = True
                        cancelled.append(tid)
                    else:
                        failed.append({"id": tid, "error": res.get("error") or res.get("note") or "中断失败"})
                elif pid and st == "submitted":
                    try:
                        q = comfy("/queue", timeout=5)
                        pend_pids = {it[1] for it in (q.get("queue_pending") or [])}
                        if pid in pend_pids:
                            comfy("/queue", {"delete": [pid]}, timeout=5)
                            q2 = comfy("/queue", timeout=5)
                            left = {it[1] for it in (q2.get("queue_pending") or [])} | {it[1] for it in (q2.get("queue_running") or [])}
                            if pid in left:
                                failed.append({"id": tid, "error": "ComfyUI 队列中仍存在该任务，未取消"})
                                continue
                        DB.x("UPDATE tasks SET status='cancelled', error='用户取消排队' WHERE id=?", (tid,))
                        self.broadcast({"type": "task", "id": tid, "status": "cancelled"})
                        cancelled.append(tid)
                    except Exception as e:
                        failed.append({"id": tid, "error": f"队列核验失败：{e}"})
                else:
                    failed.append({"id": tid, "error": "缺少运行归属信息，请通过停止/对账确认"})
            elif st == "cancelled":
                failed.append({"id": tid, "error": "任务已处于取消状态"})
            else:
                failed.append({"id": tid, "error": f"当前状态（{st}）不支持取消"})
        if stop_after_current:
            self.stop_dispatch()
        if cancelled:
            self.broadcast({"type": "state"})
        return {"ok": bool(cancelled) and not failed, "cancelled": cancelled, "failed": failed,
                "stoppedDispatch": stop_after_current,
                "error": failed[0]["error"] if failed and not cancelled else ""}

    # ---- 主循环
    def _loop(self, batch_id: int, scope_ids=None):
        """scope_ids 非空时只执行这些任务（选中生成），运行中可被 run_batch 追加扩展。"""
        lib = lora_lib()
        nt = notes()
        empty_rounds = 0
        try:
            while True:
                with self.lock:
                    if self.mode in ("idle", "draining"):
                        break
                    paused = self.mode == "paused"
                if paused:
                    time.sleep(0.5)
                    continue
                max_retry = int(DB.get_settings().get("maxRetry", 2))
                # 已耗尽重试的任务不参与自动派发（P0-1：避免死循环）
                with self.lock:
                    if self.switch_to is not None:
                        self.scope_ids = sorted(self.switch_to)
                        self.switch_to = None
                    scope = set(self.scope_ids) if self.scope_ids is not None else None
                if scope is not None:
                    if not scope:
                        row = None
                    else:
                        qs = ",".join("?" * len(scope))
                        row = DB.q(
                            f"SELECT * FROM tasks WHERE id IN ({qs}) AND status IN ('pending','failed','interrupted') "
                            f"AND COALESCE(attempts, 0) < ? ORDER BY idx LIMIT 1",
                            (*scope, max(1, max_retry)), one=True)
                else:
                    row = DB.q(
                        "SELECT * FROM tasks WHERE batch_id=? AND status IN ('pending','failed','interrupted') "
                        "AND COALESCE(attempts, 0) < ? ORDER BY idx LIMIT 1",
                        (batch_id, max(1, max_retry)), one=True)
                if not row:
                    # 竞态：run_batch 追加任务时线程可能正准备退出。
                    # 空转 10 次（约 2s）仍无任务才结束；退出前先置 idle，
                    # 让同时进来的 run_batch 看到「线程不可用」并另起一个。
                    empty_rounds += 1
                    if empty_rounds >= 10:
                        with self.lock:
                            if self.mode != "paused":
                                self.mode = "idle"
                                self.run_kind = ""
                        break
                    time.sleep(0.2)
                    continue
                empty_rounds = 0
                # 断点续跑：必须有证据（同任务同参数已有作品且文件有效）才跳过
                try:
                    st = DB.get_settings()
                    if st.get("skipExisting"):
                        outdir = st.get("outDir") or os.path.join(OUT_ROOT, "studio")
                        ev = rendered_evidence(row, outdir)
                        if ev.get("ok"):
                            DB.x("UPDATE tasks SET status='completed', error=? WHERE id=?",
                                 ("已有同参数作品（%s），跳过" % ev.get("source"), row["id"]))
                            continue
                        if ev.get("path") and not ev.get("ok"):
                            DB.x("UPDATE tasks SET error=? WHERE id=?", (ev.get("reason"), row["id"]))
                except Exception:
                    pass
                self._run_task(row, lib, nt)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
        finally:
            # 收尾：把耗尽重试的失败任务标清楚原因
            try:
                DB.x("UPDATE tasks SET status='failed', error=COALESCE(error,'重试次数用尽') "
                     "WHERE batch_id=? AND status='failed' AND COALESCE(attempts,0) >= ?",
                     (batch_id, max(1, int(DB.get_settings().get("maxRetry", 2)))))
            except Exception:
                pass
            with self.lock:
                if self.mode != "paused":
                    self.mode = "idle"
                    self.run_kind = ""
                self.current_task = 0
                self.current_prompt = ""
                self.cancel_pid = ""
            self.broadcast({"type": "state"})

    # ---- 单任务执行（快照优先）
    def _plan(self, row: dict) -> dict:
        """取任务快照；没有则现场冻结（兼容旧数据）。"""
        if row.get("snapshot"):
            try:
                snap = json.loads(row["snapshot"])
                if snap.get("workflow"):
                    return snap
            except Exception:
                pass
        freeze_batch(int(row["batch_id"]), [row["id"]], force=True)
        row2 = DB.q("SELECT * FROM tasks WHERE id=?", (row["id"],), one=True)
        return json.loads(row2["snapshot"])

    def _run_task(self, row: dict, lib: list[str], nt: dict):
        tid = row["id"]
        # 执行前校验模型是否真实可用（拿不到列表时放行并标记，缺失则直接失败，不浪费 GPU）
        try:
            snap0 = self._plan(row)
            bad = []
            unknown = []
            for kind in ("unet", "clip", "vae"):
                st = model_status(kind, snap0.get(kind))
                if st["status"] == "missing":
                    bad.append(f"{kind}:{snap0.get(kind)}")
                elif st["status"] == "unknown":
                    unknown.append(kind)
            for l in (snap0.get("loras") or []):
                st = model_status("lora", l.get("name"))
                if st["status"] == "missing":
                    bad.append(f"lora:{l['name']}")
                elif st["status"] == "unknown":
                    unknown.append("lora")
            if bad:
                DB.x("UPDATE tasks SET status='failed', error=? WHERE id=?",
                     ("模型缺失，未提交：" + "、".join(bad)[:180], tid))
                self.broadcast({"type": "task", "id": tid, "status": "failed"})
                return
            if unknown:
                DB.x("UPDATE tasks SET recovery_reason=? WHERE id=?",
                     ("模型列表不可用，已按未验证执行：" + "、".join(sorted(set(unknown))), tid))
        except Exception:
            pass
        import uuid
        attempt_id = f"{tid}-a{int(row['attempts'] or 0) + 1}-{uuid.uuid4().hex[:6]}"
        try:
            snap = self._plan(row)
        except Exception as e:
            maxr = int(DB.get_settings().get("maxRetry", 2))
            n = int(row.get("attempts") or 0) + 1
            DB.x("UPDATE tasks SET attempts=?, status=?, error=? WHERE id=?",
                 (n, "failed" if n >= maxr else "pending", f"冻结失败：{e}"[:200], tid))
            self._backoff(n)
            return

        seed = int(snap.get("seed") or 0)
        loras = snap.get("loras") or []
        fw, fh = int(snap.get("fw") or 0), int(snap.get("fh") or 0)
        pos, neg = snap.get("finalPrompt") or row["prompt"], snap.get("negative") or row["neg"]
        wf = snap.get("workflow") or build_workflow(snap, pos, neg, seed,
                                                   int(snap.get("bw") or 512), int(snap.get("bh") or 512),
                                                   int(snap.get("stage2w") or fw),
                                                   int(snap.get("stage2h") or fh),
                                                   loras, f"studio/{safe_name(row['name'])}")

        # P0-3：提交前先落库（submitting + attempt + 工作流），再发 HTTP
        self.current_task = tid
        DB.x("UPDATE tasks SET status='submitting', attempts=attempts+1, attempt_id=?, client_id=?, "
             "w=?, h=?, error=NULL WHERE id=?", (attempt_id, CLIENT_ID, fw, fh, tid))
        DB.x("INSERT INTO attempts(task_id,attempt_id,started_at,status,workflow,client_id) "
             "VALUES(?,?,?,?,?,?)",
             (tid, attempt_id, now(), "submitting", json.dumps(wf, ensure_ascii=False), CLIENT_ID))
        self.broadcast({"type": "task", "id": tid, "status": "submitting"})

        try:
            res = comfy("/prompt", {"prompt": wf, "client_id": CLIENT_ID,
                                    "extra_data": {"client_id": CLIENT_ID, "attempt_id": attempt_id}}, timeout=30)
        except Exception as e:
            msg = str(e)[:200]
            # 提交结果未知 → 对账；无法确认就 recovery_required，绝不盲目重试
            found = self._find_in_queue_by_attempt(tid)
            if found:
                pid = found
            else:
                DB.x("UPDATE tasks SET status='recovery_required', error=? WHERE id=?",
                     (f"提交结果未知：{msg}", tid))
                DB.x("UPDATE attempts SET status='unknown', error=?, finished_at=? WHERE attempt_id=?",
                     (msg, now(), attempt_id))
                self.broadcast({"type": "task", "id": tid, "status": "recovery_required", "error": msg})
                return
        else:
            pid = res.get("prompt_id", "")

        self.current_prompt = pid
        DB.x("UPDATE tasks SET status='running', prompt_id=? WHERE id=?", (pid, tid))
        DB.x("UPDATE attempts SET prompt_id=?, status='running' WHERE attempt_id=?", (pid, attempt_id))
        self.broadcast({"type": "task", "id": tid, "status": "running"})

        t0 = time.time()
        img = None
        while time.time() - t0 < EXEC_TIMEOUT:
            # 取消：由 cancel_current 校验后才标记 cancelled，这里只结束等待
            if self.cancel_pid and self.cancel_pid == pid:
                row2 = DB.q("SELECT status FROM tasks WHERE id=?", (tid,), one=True)
                if row2 and row2["status"] == "cancelled":
                    DB.x("UPDATE attempts SET status='cancelled', finished_at=?, seconds=? WHERE attempt_id=?",
                         (now(), round(time.time() - t0, 1), attempt_id))
                    return
            time.sleep(2)
            try:
                h = comfy(f"/history/{pid}", timeout=10)
            except Exception:
                continue
            if pid in h:
                ent = h[pid]
                imgs = [im for o in (ent.get("outputs") or {}).values() for im in (o.get("images") or [])]
                if imgs:
                    img = imgs[0]
                    break
                em = ""
                for m in ent.get("status", {}).get("messages", []):
                    if m[0] == "execution_error":
                        em = f"{m[1].get('node_type')}: {str(m[1].get('exception_message', ''))[:200]}"
                DB.x("UPDATE tasks SET status='failed', error=? WHERE id=?", (em or "无输出", tid))
                DB.x("UPDATE attempts SET status='failed', error=?, finished_at=?, seconds=? WHERE attempt_id=?",
                     (em or "无输出", now(), round(time.time() - t0, 1), attempt_id))
                self.broadcast({"type": "task", "id": tid, "status": "failed", "error": em})
                if "out of memory" in (em or "").lower() or "alloc" in (em or "").lower():
                    free_vram(unload_models=True)      # 统一走安全入口
                self._backoff(row["attempts"])
                return

        if not img:
            # 超时 ≠ 失败：先对账，仍在执行就继续等；无法确认则 recovery_required
            state = self._poll_state(pid)
            if state in ("running", "pending"):
                DB.x("UPDATE tasks SET recovery_reason=? WHERE id=?", ("执行超时但仍在 ComfyUI 队列", tid))
                t1 = time.time()
                while time.time() - t1 < 900:
                    time.sleep(3)
                    try:
                        h = comfy(f"/history/{pid}", timeout=10)
                    except Exception:
                        continue
                    if pid in h:
                        imgs = [im for o in (h[pid].get("outputs") or {}).values() for im in (o.get("images") or [])]
                        if imgs:
                            img = imgs[0]
                            break
                if not img:
                    DB.x("UPDATE tasks SET status='recovery_required', error='超时且结果未知' WHERE id=?", (tid,))
                    DB.x("UPDATE attempts SET status='unknown', error='超时结果未知', finished_at=? WHERE attempt_id=?",
                         (now(), attempt_id))
                    return
            elif state == "done":
                DB.x("UPDATE tasks SET status='failed', error='执行失败（无输出）' WHERE id=?", (tid,))
                DB.x("UPDATE attempts SET status='failed', error='无输出', finished_at=? WHERE attempt_id=?",
                     (now(), attempt_id))
                return
            else:
                DB.x("UPDATE tasks SET status='recovery_required', error='超时且不在队列/历史' WHERE id=?", (tid,))
                DB.x("UPDATE attempts SET status='unknown', error='超时结果未知', finished_at=? WHERE attempt_id=?",
                     (now(), attempt_id))
                return

        DB.x("UPDATE tasks SET status='saving', out_meta=? WHERE id=?",
             (json.dumps({"filename": img.get("filename"), "subfolder": img.get("subfolder", ""),
                          "type": img.get("type", "output")}, ensure_ascii=False), tid))
        self.broadcast({"type": "task", "id": tid, "status": "saving"})
        secs = round(time.time() - t0, 1)
        okd = self._save(row, snap, tid, img, loras, seed, fw, fh, pos, neg, snap, secs, attempt_id)
        if not okd:
            DB.x("UPDATE tasks SET status='save_failed', save_error='落盘失败（成图已生成，可补存）' WHERE id=?", (tid,))
            DB.x("UPDATE attempts SET status='save_failed', finished_at=?, seconds=? WHERE attempt_id=?",
                 (now(), secs, attempt_id))
            self.broadcast({"type": "task", "id": tid, "status": "save_failed"})
            return
        DB.x("UPDATE tasks SET status='completed', finished_at=?, error=NULL WHERE id=?", (now(), tid))
        DB.x("UPDATE attempts SET status='completed', finished_at=?, seconds=? WHERE attempt_id=?",
             (now(), secs, attempt_id))
        self.current_prompt = ""
        self.broadcast({"type": "task", "id": tid, "status": "completed"})
        if (snap.get("vramPolicy") or "auto") == "lowvram":
            free_vram(unload_models=False)             # 统一走安全入口

    def _poll_state(self, pid: str) -> str:
        """返回 running / pending / done / unknown。"""
        try:
            q = comfy("/queue", timeout=5)
            ids_run = {it[1] for it in (q.get("queue_running") or [])}
            ids_pen = {it[1] for it in (q.get("queue_pending") or [])}
            if pid in ids_run:
                return "running"
            if pid in ids_pen:
                return "pending"
        except Exception:
            return "unknown"
        try:
            h = comfy(f"/history/{pid}", timeout=8)
            if pid in h:
                return "done"
        except Exception:
            return "unknown"
        return "unknown"

    def _find_in_queue_by_attempt(self, tid: int) -> str:
        """提交异常后对账：在 ComfyUI 队列里找本任务（同 client_id + 名称前缀）。"""
        try:
            q = comfy("/queue", timeout=5)
        except Exception:
            return ""
        for it in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
            extra = it[3] if len(it) > 3 and isinstance(it[3], dict) else {}
            if extra.get("client_id") != CLIENT_ID:
                continue
            pid = it[1]
            if extra.get("attempt_id"):
                hit = DB.q("SELECT task_id FROM attempts WHERE attempt_id=?", (extra["attempt_id"],), one=True)
                if hit and int(hit["task_id"]) == int(tid):
                    return pid
            h = DB.q("SELECT id FROM tasks WHERE prompt_id=?", (pid,), one=True)
            if h and int(h["id"]) == int(tid):
                return pid
        return ""

    def _backoff(self, attempts: int):
        time.sleep(min(30, 2 ** max(0, attempts - 1)))

    def resave(self, tid: int) -> bool:
        """补存：用已记录的输出位置重新下载落盘，不重新跑 GPU。"""
        row = DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
        if not row:
            return False
        try:
            meta = json.loads(row.get("out_meta") or "{}")
            snap = json.loads(row.get("snapshot") or "{}")
        except Exception:
            return False
        if not meta.get("filename"):
            return False
        loras = snap.get("loras") or []
        try:
            snap["outDir"] = DB.get_settings().get("outDir") or snap.get("outDir")
        except Exception:
            pass
        ok_saved = self._save(row, snap, tid, meta, loras, int(row.get("seed") or 0),
                              int(row.get("w") or snap.get("fw") or 0),
                              int(row.get("h") or snap.get("fh") or 0),
                              row.get("prompt") or "", row.get("neg") or "", snap, 0,
                              row.get("attempt_id"))
        if ok_saved:
            DB.x("UPDATE tasks SET status='completed', finished_at=?, error=NULL, save_error=NULL WHERE id=?",
                 (now(), tid))
            self.broadcast({"type": "task", "id": tid, "status": "completed"})
        else:
            DB.x("UPDATE tasks SET save_error='补存仍失败' WHERE id=?", (tid,))
        return ok_saved

    def _save(self, row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds=0.0,
              attempt_id: str | None = None) -> bool:
        try:
            return self._save_inner(row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds,
                                    attempt_id)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"[:200]
            try:
                DB.x("UPDATE tasks SET save_error=? WHERE id=?", (msg, tid))
            except Exception:
                pass
            print("[save]", msg, flush=True)
            return False

    @staticmethod
    def _png_attempt(path: str) -> str:
        try:
            with Image.open(path) as im:
                raw = (getattr(im, "text", {}) or {}).get("krea_studio")
                if raw:
                    return str(json.loads(raw).get("krea_studio", {}).get("attempt_id") or "")
        except Exception:
            pass
        return ""

    def _save_inner(self, row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds=0.0,
                    attempt_id: str | None = None) -> bool:
        """落盘：以 (task, attempt, cfg_hash) 为作品身份，重复补存幂等；原图元数据不被破坏。"""
        outdir = s.get("outDir") or os.path.join(OUT_ROOT, "studio")
        os.makedirs(outdir, exist_ok=True)
        try:
            cur = DB.q("SELECT attempt_id, cfg_hash FROM tasks WHERE id=?", (tid,), one=True) or {}
        except Exception:
            cur = {}
        att = attempt_id or cur.get("attempt_id") or row.get("attempt_id") or ""
        cfg_hash = cur.get("cfg_hash") or row.get("cfg_hash") or ""
        base = f"{int(row['idx'] or 0) + 1:03d}_{safe_name(row['name'])}_{tid}"

        # ---------- 幂等：同身份且文件有效 → 什么都不做
        prev = None
        try:
            prev = DB.q("SELECT * FROM images WHERE task_id=? AND COALESCE(attempt_id,'')=? "
                        "AND COALESCE(cfg_hash,'')=? ORDER BY id DESC LIMIT 1",
                        (tid, att, cfg_hash), one=True)
        except Exception:
            prev = None
        if prev and prev.get("path") and os.path.isfile(prev["path"]):
            try:
                with Image.open(prev["path"]) as im:
                    im.verify()
                DB.x("UPDATE tasks SET out_path=? WHERE id=?", (prev["path"], tid))
                return True
            except Exception:
                pass

        # ---------- 目标文件名：按 attempt 编号确定性命名
        m = re.search(r"-a(\d+)-", att or "")
        an = m.group(1) if m else "0"
        stem = base + (f"_a{an}" if att else "")
        dst = os.path.join(outdir, stem + ".png")
        k = 1
        while os.path.exists(dst) and self._png_attempt(dst) != att:
            dst = os.path.join(outdir, f"{stem}_{k}.png")
            k += 1

        q = ("/view?filename=" + urllib.parse.quote(img["filename"]) +
             "&subfolder=" + urllib.parse.quote(img.get("subfolder", "")) + "&type=output")
        try:
            data = OP.open(COMFY + q, timeout=120).read()
        except Exception as e:
            print("[save]", e, flush=True)
            return False

        # ---------- 先写 .part，再补元数据，最后原子替换（原始文件只出现完整态）
        raw_tmp = dst + ".raw"
        final_tmp = dst + ".part"
        try:
            with open(raw_tmp, "wb") as f:
                f.write(data)
            with Image.open(raw_tmp) as im0:
                rw, rh = im0.size
                text = dict(getattr(im0, "text", {}) or {})
            from PIL.PngImagePlugin import PngInfo
            info = PngInfo()
            size_mismatch = bool(fw and fh and (rw, rh) != (fw, fh))
            payload = {
                "krea_studio": {
                    "version": 4,
                    "task_id": tid, "attempt_id": att, "cfg_hash": cfg_hash,
                    "seed": seed,
                    "raw_prompt": snap.get("rawPrompt") if snap.get("rawPrompt") is not None else row.get("prompt"),
                    "raw_negative": snap.get("rawNegative"),
                    "prefix": snap.get("prefix"), "suffix": snap.get("suffix"),
                    "injected_triggers": snap.get("injectedTriggers") or [],
                    "final_prompt": snap.get("finalPrompt") or pos,
                    "negative": snap.get("finalNegative") or snap.get("negative") or neg,
                    "unet": snap.get("unet"), "clip": snap.get("clip"), "vae": snap.get("vae"),
                    "clip_type": snap.get("clipType"),
                    "loras": loras,
                    "sampler": snap.get("sampler"), "scheduler": snap.get("scheduler"),
                    "steps": snap.get("steps"), "cfg": snap.get("cfg"), "denoise": snap.get("denoise"),
                    "base_size": [snap.get("bw"), snap.get("bh")],
                    "planned_size": [fw, fh], "actual_size": [rw, rh],
                    "size_mismatch": size_mismatch,
                    "up": snap.get("up"), "up_steps": snap.get("upSteps"), "up_denoise": snap.get("upDen"),
                    "up_cfg": snap.get("upCfg"), "up_sampler": snap.get("upSampler"),
                    "up_scheduler": snap.get("upScheduler"),
                    "ratio": snap.get("ratio"), "meta_version": 4,
                }
            }
            # 保留 ComfyUI 原始文本块（含完整工作流），只替换自己的
            for kk, vv in text.items():
                if kk in ("krea_studio", "krea_workflow", "prompt_positive", "prompt_negative"):
                    continue
                try:
                    info.add_itxt(kk, str(vv))
                except Exception:
                    pass
            info.add_itxt("krea_studio", json.dumps(payload, ensure_ascii=False))
            info.add_itxt("krea_workflow", json.dumps(snap.get("workflow") or {}, ensure_ascii=False))
            info.add_itxt("prompt_positive", payload["krea_studio"]["final_prompt"] or "")
            info.add_itxt("prompt_negative", payload["krea_studio"]["negative"] or "")
            with Image.open(raw_tmp) as im2:
                im2.load()
                im2.save(final_tmp, "PNG", pnginfo=info)
            os.replace(final_tmp, dst)
        except Exception as e:
            print("[itxt]", e, flush=True)
            try:
                os.replace(raw_tmp, dst)      # 至少保住成图
            except Exception:
                return False
        finally:
            for p in (raw_tmp, final_tmp):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass

        # ---------- 缩略图（同一对象完成转换→缩放）
        thumb_dir = os.path.join(outdir, "_thumbs")
        os.makedirs(thumb_dir, exist_ok=True)
        tpath = os.path.join(thumb_dir, os.path.basename(dst).rsplit(".", 1)[0] + ".jpg")
        try:
            with Image.open(dst) as im0:
                rw, rh = im0.size
                thumb = im0.convert("RGB")
                thumb.thumbnail((960, 960), Image.LANCZOS)
                thumb.save(tpath, quality=88, optimize=True)
        except Exception as e:
            print("[thumb]", e, flush=True)

        # ---------- 锐化：独立变体，原图不动
        sharp_variant = ""
        try:
            pct = int(s.get("sharpen") if s.get("sharpen") is not None else 0)
        except Exception:
            pct = 0
        if pct > 0:
            sharp_variant = sharpen_image(dst, pct)

        meta_ok = 0 if (fw and fh and (rw, rh) != (fw, fh)) else 1
        snap2 = dict(snap)
        if sharp_variant:
            snap2["sharpenVariant"] = os.path.basename(sharp_variant)
        if prev:
            DB.x("UPDATE images SET path=?, thumb=?, w=?, h=?, seed=?, loras=?, seconds=?, prompt=?, neg=?, "
                 "snapshot=?, meta_ok=?, ratio=?, aspect=?, attempt_id=?, cfg_hash=? WHERE id=?",
                 (dst, tpath, rw, rh, seed, json.dumps(loras, ensure_ascii=False), seconds, pos, neg,
                  json.dumps(snap2, ensure_ascii=False), meta_ok,
                  snap.get("ratio") or "", round(rw / rh, 5) if rh else 0,
                  att, cfg_hash, prev["id"]))
        else:
            DB.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
                 "snapshot,meta_ok,ratio,aspect,attempt_id,cfg_hash,created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (tid, row["batch_id"], dst, tpath, rw, rh, seed,
                  json.dumps(loras, ensure_ascii=False), seconds, pos, neg,
                  json.dumps(snap2, ensure_ascii=False), meta_ok,
                  snap.get("ratio") or "", round(rw / rh, 5) if rh else 0,
                  att, cfg_hash, now()))
            for l in loras:
                DB.x("INSERT INTO lora_usage(name, uses, last_used) VALUES(?,1,?) "
                     "ON CONFLICT(name) DO UPDATE SET uses=uses+1, last_used=excluded.last_used",
                     (l["name"], now()))
        DB.x("UPDATE tasks SET out_path=?, w=?, h=? WHERE id=?", (dst, rw, rh, tid))

        try:
            with open(os.path.join(outdir, "_studio_log.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "task": tid, "file": os.path.basename(dst), "attempt": att, "seed": seed,
                    "size": f"{rw}x{rh}", "loras": loras, "prompt": pos, "neg": neg,
                    "unet": snap.get("unet"), "clip": snap.get("clip"), "vae": snap.get("vae"),
                    "sampler": snap.get("sampler"), "steps": snap.get("steps"), "cfg": snap.get("cfg"),
                    "up": snap.get("up"), "up_steps": snap.get("upSteps"), "up_denoise": snap.get("upDen"),
                    "sharpen": pct, "sharpen_variant": os.path.basename(sharp_variant) if sharp_variant else "",
                    "time": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return True

    # ---- 重启对账
    def reconcile(self):
        """重启对账：同时考虑运行队列、等待队列与历史；能补存的直接补存，不重跑 GPU。"""
        rows = DB.q("SELECT * FROM tasks WHERE status IN ('submitting','submitted','running','saving')")
        if not rows:
            return {"tasks": 0, "resaved": 0, "recovered": 0}
        try:
            q = comfy_probe("/queue", timeout=4)
            running = {it[1] for it in (q.get("queue_running") or [])}
            pending = {it[1] for it in (q.get("queue_pending") or [])}
        except Exception:
            # ComfyUI 不可达：一律不进可执行队列，交人工确认
            for r in rows:
                DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("服务重启且 ComfyUI 不可达，结果未知", r["id"]))
            return {"tasks": len(rows), "resaved": 0, "recovered": 0, "comfy": False}

        resaved = recovered = 0
        for r in rows:
            pid = r.get("prompt_id")
            if not pid:
                DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("提交结果未知（无 prompt_id）", r["id"]))
                continue
            if pid in running or pid in pending:
                # 仍在 ComfyUI 队列里：交给后台 watcher 继续等待，不重复提交
                DB.x("UPDATE tasks SET status='submitted', recovery_reason='重启后仍在 ComfyUI 队列' WHERE id=?",
                     (r["id"],))
                threading.Thread(target=self._watch_recovered, args=(r["id"], pid), daemon=True).start()
                recovered += 1
                continue
            try:
                h = comfy_probe(f"/history/{pid}", timeout=4)
            except Exception:
                DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("查历史失败", r["id"]))
                continue
            if pid not in h:
                DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("不在队列也查不到历史", r["id"]))
                continue
            ent = h[pid]
            imgs = [im for o in (ent.get("outputs") or {}).values() for im in (o.get("images") or [])]
            if not imgs:
                DB.x("UPDATE tasks SET status='failed', error='重启前执行失败' WHERE id=?", (r["id"],))
                continue
            # 已有成图：先看是否已经落过盘（幂等）
            if r.get("out_path") and os.path.isfile(r["out_path"]):
                DB.x("UPDATE tasks SET status='completed', error=NULL WHERE id=?", (r["id"],))
                continue
            snap = {}
            try:
                snap = json.loads(r.get("snapshot") or "{}")
            except Exception:
                pass
            okd = self._save(r, snap, r["id"], imgs[0], snap.get("loras") or [],
                             int(r.get("seed") or 0), int(r.get("w") or 0), int(r.get("h") or 0),
                             snap.get("finalPrompt") or r.get("prompt") or "",
                             snap.get("negative") or r.get("neg") or "", snap, 0)
            if okd:
                DB.x("UPDATE tasks SET status='completed', error=NULL, recovery_reason='重启后补存' WHERE id=?",
                     (r["id"],))
                resaved += 1
            else:
                DB.x("UPDATE tasks SET status='save_failed', save_error='重启后补存失败' WHERE id=?", (r["id"],))
        return {"tasks": len(rows), "resaved": resaved, "recovered": recovered, "comfy": True}

    def _watch_recovered(self, tid: int, pid: str):
        """重启后仍在队列的任务：等它跑完并落盘。"""
        t0 = time.time()
        while time.time() - t0 < 1800:
            time.sleep(3)
            try:
                h = comfy(f"/history/{pid}", timeout=8)
            except Exception:
                continue
            if pid not in h:
                continue
            ent = h[pid]
            imgs = [im for o in (ent.get("outputs") or {}).values() for im in (o.get("images") or [])]
            if not imgs:
                DB.x("UPDATE tasks SET status='failed', error='恢复等待后无输出' WHERE id=?", (tid,))
                return
            row = DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
            snap = {}
            try:
                snap = json.loads(row.get("snapshot") or "{}")
            except Exception:
                pass
            okd = self._save(row, snap, tid, imgs[0], snap.get("loras") or [],
                             int(row.get("seed") or 0), int(row.get("w") or 0), int(row.get("h") or 0),
                             snap.get("finalPrompt") or row.get("prompt") or "",
                             snap.get("negative") or row.get("neg") or "", snap, 0)
            DB.x("UPDATE tasks SET status=?, error=? WHERE id=?",
                 ("completed" if okd else "save_failed", None if okd else "恢复补存失败", tid))
            return
        DB.x("UPDATE tasks SET status='recovery_required', recovery_reason='恢复等待超时' WHERE id=?", (tid,))

SCH = Scheduler()



