# -*- coding: utf-8 -*-
"""RC1.6 创作入队：抽卡/手写提示词 → 冻结预览 → 正式任务。

设计要点：
  * 预览与实际入队共用 core.freeze_plan（同一个工作流生成器），
    因此「预览里显示的 LoRA / 权重 / 尺寸 / Seed」就是真正提交给 ComfyUI 的内容；
  * 预览结果暂存 draw_previews（token），确认入队时不重新抽 LoRA、不重新取 Seed；
  * 只创建普通 tasks 行，复用既有 Scheduler，不新建调度系统；
  * creation_source 记录创作来源（AI 抽卡 / 标签 / 手写），历史作品可通过它回溯。
"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import core

router = APIRouter(prefix="/api/inspiration/queue", tags=["creative-queue"])

PREVIEW_TTL = 6 * 3600


def ensure() -> None:
    with core.DB.lock, core.DB.conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS draw_previews(
            token TEXT PRIMARY KEY, batch_id INTEGER NOT NULL, title TEXT NOT NULL,
            snapshot TEXT NOT NULL, cfg_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
            task_id INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_draw_preview_time ON draw_previews(created_at)")


class PreviewItem(BaseModel):
    prompt: str
    negative: str = ""
    ratio: str = ""
    name: str = ""
    seed: int | None = Field(None, ge=0)
    overrides: dict = Field(default_factory=dict)


class PreviewReq(BaseModel):
    batch_id: int
    items: list[PreviewItem] = Field(default_factory=list)
    overrides: dict = Field(default_factory=dict)


class EnqueueReq(BaseModel):
    token: str
    batch_id: int = 0
    run: bool = False
    source: dict = Field(default_factory=dict)


def _lib_notes():
    return core.lora_lib(), core.notes()


@router.post("/preview")
def preview(req: PreviewReq):
    """对一组提示词做真实冻结，返回可直接核对的参数与工作流摘要。"""
    ensure()
    if not req.items:
        raise HTTPException(400, "没有可预览的提示词")
    if len(req.items) > 200:
        raise HTTPException(400, "单次预览最多 200 条")
    batch = core.DB.q("SELECT id FROM batches WHERE id=?", (req.batch_id,), one=True)
    if not batch:
        raise HTTPException(404, "批次不存在")

    lib, nt = _lib_notes()
    rows, snaps, errors = [], [], []
    base = core.effective_settings(req.batch_id)
    base.pop("loraPresets", None)
    privacy = base.get("stripMetadata", False)
    used = {item.seed for item in req.items if item.seed is not None}
    for i, it in enumerate(req.items):
        # 三层继承：全局 → 批次 → 本次预览（任务的临时覆盖）
        eff = {**base, **req.overrides, **it.overrides}
        if eff.get("stripMetadata") is not privacy:
            raise HTTPException(409, "配方混淆必须沿用目标批次的设置，请重新预览")
        row = {"idx": i, "prompt": it.prompt.strip(), "neg": it.negative.strip(),
               "ratio": it.ratio or eff.get("ratio") or "2:3",
               "seed": it.seed if it.seed is not None else core.random_seed(used),
               "name": (it.name or f"创作 {i + 1}").strip()}
        if not row["prompt"]:
            errors.append({"index": i, "error": "提示词为空"})
            continue
        try:
            snap, cfg_hash = core.freeze_plan(dict(row), eff, lib, nt)
        except ValueError as e:
            errors.append({"index": i, "error": str(e)})
            continue
        except Exception as e:                            # 模型/参数异常不应中断整批
            errors.append({"index": i, "error": f"冻结失败：{e}"})
            continue
        snaps.append({"row": row, "snap": snap, "hash": cfg_hash})
        loras = [{"name": l.get("name"), "weight": l.get("weight"),
                  "clipWeight": l.get("clipWeight")} for l in snap.get("loras") or []]
        warn = "" if loras else core.lora_pool_diag(eff, lib, nt)
        rows.append({
            "index": i, "ok": True,
            "name": row["name"], "prompt": row["prompt"],
            "finalPrompt": snap.get("finalPrompt"), "negative": snap.get("finalNegative"),
            "seed": snap.get("seed"), "ratio": snap.get("ratio"),
            "bw": snap.get("bw"), "bh": snap.get("bh"),
            "fw": snap.get("fw"), "fh": snap.get("fh"),
            "loras": loras,
            "triggers": snap.get("injectedTriggers") or [],
            "steps": snap.get("steps"), "cfg": snap.get("cfg"),
            "sampler": snap.get("sampler"), "scheduler": snap.get("scheduler"),
            "up": snap.get("up"), "upSteps": snap.get("upSteps"),
            "nodes": len(snap.get("workflow") or {}),
            "warning": warn,
        })

    if not snaps:
        return {"ok": False, "error": "全部条目都无法冻结", "items": [], "errors": errors, "token": ""}

    token = core.sha(json.dumps([time.time(), len(snaps), snaps[0]["hash"]]) + str(time.time_ns()))
    payload = [{"row": s["row"], "snapshot": s["snap"], "cfg_hash": s["hash"]} for s in snaps]
    core.DB.x("INSERT OR REPLACE INTO draw_previews(token,batch_id,title,snapshot,cfg_hash,created_at)"
              " VALUES(?,?,?,?,?,CAST(strftime('%s','now') AS INTEGER))",
              (token, req.batch_id, f"创作预览 {time.strftime('%m-%d %H:%M')}",
               json.dumps(payload, ensure_ascii=False), snaps[0]["hash"]))
    # 顺手清理过期预览（只删预览缓存，不动任何作品/任务）
    try:
        core.DB.x("DELETE FROM draw_previews WHERE created_at < CAST(strftime('%s','now') AS INTEGER)-?",
                  (PREVIEW_TTL,))
    except Exception:
        pass
    warn_all = [r["warning"] for r in rows if r.get("warning")]
    return {"ok": True, "token": token, "batch_id": req.batch_id, "stripMetadata": privacy,
            "items": rows, "errors": errors, "count": len(rows),
            "warnings": sorted(set(warn_all))}


def _consume(c, req: EnqueueReq) -> tuple[int, list[int], bool]:
    """在同一事务内核对批次、分配序号并消费 token；已消费的预览只存 ID 回执。"""
    pv = c.execute("SELECT * FROM draw_previews WHERE token=? AND created_at >= CAST(strftime('%s','now') AS INTEGER)-?",
                   (req.token,PREVIEW_TTL)).fetchone()
    if not pv:
        raise HTTPException(404, "预览已过期，请重新生成预览")
    batch_id = pv["batch_id"]
    if req.batch_id and req.batch_id != batch_id:
        raise HTTPException(409, "目标批次已变化，请重新生成预览")
    batch = c.execute("SELECT overrides FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not batch:
        raise HTTPException(404, "批次不存在")
    try:
        items = json.loads(pv["snapshot"])
    except ValueError:
        raise HTTPException(409, "预览数据损坏，请重新生成")
    if pv["task_id"] is not None:
        if not isinstance(items, dict) or not items.get("task_ids"):
            raise HTTPException(409, "旧版预览已入队，请在批次中查看")
        return batch_id, items["task_ids"], True
    if not isinstance(items, list) or not items:
        raise HTTPException(409, "预览不可用，请重新生成")

    # 不在 DB.lock 内重复打开 DB 连接，保证读取到与下方写入同一时刻的隐私设置。
    global_row = c.execute("SELECT value FROM settings WHERE key='stripMetadata'").fetchone()
    try:
        default = json.loads(global_row["value"]) if global_row else core.DEFAULTS["stripMetadata"]
        privacy = json.loads(batch["overrides"] or "{}").get("stripMetadata", default)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(409, "请检查批次的配方混淆设置后重新预览")
    if not isinstance(privacy, bool) or any(it["snapshot"].get("stripMetadata", False) is not privacy for it in items):
        raise HTTPException(409, "配方混淆设置已变化，请重新生成预览")

    src = dict(req.source or {})
    src.setdefault("origin", "manual")
    src["preview_token"] = req.token
    idx0 = c.execute("SELECT COALESCE(MAX(idx),-1)+1 FROM tasks WHERE batch_id=?", (batch_id,)).fetchone()[0]
    ids = []
    for i, it in enumerate(items):
        row, snap = it["row"], it["snapshot"]
        src_one = dict(src)
        src_one["item_index"] = i
        cur = c.execute(
            "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,snapshot,cfg_hash,"
            "w,h,created_at,creation_source) VALUES(?,?,?,?,?,?,?,'pending',?,?,?,?,?,?)",
            (batch_id, idx0 + i, row.get("name") or f"创作 {i + 1}", row.get("prompt"),
             row.get("neg") or "", snap.get("ratio") or row.get("ratio") or "2:3", int(snap.get("seed") or 0),
             json.dumps(snap, ensure_ascii=False), it["cfg_hash"],
             int(snap.get("fw") or 0), int(snap.get("fh") or 0), core.now(),
             json.dumps(src_one, ensure_ascii=False)))
        ids.append(cur.lastrowid)
    c.execute("UPDATE draw_previews SET task_id=?,snapshot=? WHERE token=?",
              (ids[0], json.dumps({"task_ids": ids}), req.token))
    c.execute("UPDATE batches SET updated_at=? WHERE id=?", (core.now(), batch_id))
    return batch_id, ids, False


@router.post("/enqueue")
def enqueue(req: EnqueueReq):
    """只派发本次新建的任务；重放同一请求时返回完整 ID，不再重复派发。"""
    ensure()
    with core.DB.lock, core.DB.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        batch_id, ids, replayed = _consume(c, req)

    started = False
    error = ""
    if req.run and not replayed:
        try:
            r = core.SCH.run_batch(batch_id, ids)
            started = bool(r.get("ok"))
            error = r.get("error") or ""
        except Exception as e:
            error = str(e)
    return {"ok": True, "task_ids": ids, "batch_id": batch_id, "started": started,
            "error": error, "added": 0 if replayed else len(ids), "replayed": replayed}
