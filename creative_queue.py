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
    used = {item.seed for item in req.items if item.seed is not None}
    for i, it in enumerate(req.items):
        # 三层继承：全局 → 批次 → 本次预览（任务的临时覆盖）
        eff = {**base, **req.overrides, **it.overrides}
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
              " VALUES(?,?,?,?,?,?)",
              (token, req.batch_id, f"创作预览 {time.strftime('%m-%d %H:%M')}",
               json.dumps(payload, ensure_ascii=False), snaps[0]["hash"], core.now()))
    # 顺手清理过期预览（只删预览缓存，不动任何作品/任务）
    try:
        core.DB.x("DELETE FROM draw_previews WHERE created_at < ? AND task_id IS NULL",
                  (core.now() - PREVIEW_TTL,))
    except Exception:
        pass
    warn_all = [r["warning"] for r in rows if r.get("warning")]
    return {"ok": True, "token": token, "batch_id": req.batch_id,
            "items": rows, "errors": errors, "count": len(rows),
            "warnings": sorted(set(warn_all))}


@router.post("/enqueue")
def enqueue(req: EnqueueReq):
    """把已预览的冻结结果写成正式任务；不重新抽 LoRA、不重新取 Seed。"""
    ensure()
    pv = core.DB.q("SELECT * FROM draw_previews WHERE token=?", (req.token,), one=True)
    if not pv:
        raise HTTPException(404, "预览已过期，请重新生成预览")
    batch_id = int(req.batch_id or pv["batch_id"])
    if not core.DB.q("SELECT id FROM batches WHERE id=?", (batch_id,), one=True):
        raise HTTPException(404, "批次不存在")
    try:
        items = json.loads(pv["snapshot"])
    except Exception:
        raise HTTPException(500, "预览数据损坏，请重新生成")

    src = dict(req.source or {})
    src.setdefault("origin", "manual")
    src.setdefault("preview_token", req.token)
    idx0 = core.DB.q("SELECT COALESCE(MAX(idx),-1)+1 m FROM tasks WHERE batch_id=?",
                     (batch_id,), one=True)["m"]
    ids = []
    for i, it in enumerate(items):
        row, snap = it["row"], it["snapshot"]
        src_one = dict(src)
        src_one["item_index"] = i
        task_id = core.DB.x(
            "INSERT INTO tasks(batch_id,idx,name,prompt,neg,ratio,seed,status,snapshot,cfg_hash,"
            "w,h,created_at,creation_source) VALUES(?,?,?,?,?,?,?,'pending',?,?,?,?,?,?)",
            (batch_id, idx0 + i, row.get("name") or f"创作 {i + 1}", row.get("prompt"),
             row.get("neg") or "", snap.get("ratio") or row.get("ratio") or "2:3", int(snap.get("seed") or 0),
             json.dumps(snap, ensure_ascii=False), it["cfg_hash"],
             int(snap.get("fw") or 0), int(snap.get("fh") or 0), core.now(),
             json.dumps(src_one, ensure_ascii=False)))
        ids.append(task_id)
    core.DB.x("UPDATE draw_previews SET task_id=? WHERE token=?", (ids[0] if ids else None, req.token))
    core.DB.x("UPDATE batches SET updated_at=? WHERE id=?", (core.now(), batch_id))

    started = False
    error = ""
    if req.run:
        try:
            r = core.SCH.run_batch(batch_id, ids)
            started = bool(r.get("ok"))
            error = r.get("error") or ""
        except Exception as e:
            error = str(e)
    return {"ok": True, "task_ids": ids, "batch_id": batch_id, "started": started,
            "error": error, "added": len(ids)}
