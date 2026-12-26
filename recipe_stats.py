"""按作品实际挂载分析本地 LoRA 配方，不读图像、工作流或外部模型服务。"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from heapq import nlargest, heappush, heappushpop

from fastapi import APIRouter, Query

import core

router = APIRouter(prefix="/api/lora", tags=["recipes"])


@dataclass
class _Counts:
    total: int = 0
    rated: int = 0
    five: int = 0
    favorites: int = 0
    stars: int = 0
    samples: list = field(default_factory=list)

    def add(self, observation):
        rating, fav, _image_id = observation
        self.total += 1
        self.rated += int(rating > 0)
        self.five += int(rating == 5)
        self.favorites += fav
        self.stars += rating
        # 只保留少量样片索引。评分相同时优先收藏，再优先最近入库。
        if len(self.samples) < 4:
            heappush(self.samples, observation)
        elif self.samples[0] < observation:
            heappushpop(self.samples, observation)

    def result(self):
        return {
            "total": self.total, "rated": self.rated, "unrated": self.total - self.rated,
            "five": self.five, "favorites": self.favorites,
            "average": round(self.stars / self.rated, 2) if self.rated else None,
            "fiveRate": round(100 * self.five / self.rated, 2) if self.rated else None,
            "favoriteRate": round(100 * self.favorites / self.total, 2) if self.total else None,
            "samples": [{"id": i, "rating": r, "fav": f} for r, f, i in sorted(self.samples, reverse=True)],
        }


def _signature(items):
    """按实际顺序比较模型、模型权重及 CLIP 权重；无效记录不能当成无挂载。"""
    if not isinstance(items, list):
        return None
    out = []
    for item in items:
        if not isinstance(item, dict):
            return None
        if item.get("on") is False:
            continue
        name = str(item.get("name") or "").strip().replace("\\", "/")
        try:
            weight = float(item["weight"]) if item.get("weight") is not None else 1.0
            clip = float(item.get("clipWeight") or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if not name or not math.isfinite(weight * 10) or not math.isfinite(clip):
            return None
        out.append((name, round(weight, 6), round(clip, 6)))
    return tuple(out)


def _parse(raw):
    try:
        return _signature(json.loads(raw or "[]"))
    except (TypeError, ValueError):
        return None


def _presets(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='loraPresets'").fetchone()
    if row:
        try:
            presets = json.loads(row[0])
        except (TypeError, ValueError):
            return
        if isinstance(presets, list):
            for preset in presets:
                if isinstance(preset, dict) and preset.get("id"):
                    sig = _signature(preset.get("items"))
                    if sig:
                        yield preset, sig


def _members(sig):
    return tuple(sorted(name for name, _, _ in sig))


def _analysis(conn, batch, scene):
    presets = list(_presets(conn))
    exact = {sig: _Counts() for _, sig in presets}
    members = defaultdict(_Counts)
    models = defaultdict(_Counts)
    bands = defaultdict(lambda: defaultdict(_Counts))
    summary, missing, invalid = _Counts(), 0, 0
    # 仅场景查询需要访问提示词和任务标题；主表按行流式扫描，不传输大快照。
    sql = "SELECT i.id,i.loras,i.rating,i.fav FROM images i"
    args, clauses = [], []
    if batch:
        clauses.append("i.batch_id=?")
        args.append(batch)
    if scene:
        sql += " LEFT JOIN tasks t ON t.id=i.task_id"
        clauses.append("(instr(lower(i.prompt),lower(?)) OR instr(lower(t.name),lower(?)) "
                       "OR instr(lower(t.prompt),lower(?)))")
        args.extend([scene] * 3)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    parse = lru_cache(maxsize=512)(_parse)
    for iid, raw, rating, fav in conn.execute(sql, args):
        sig = parse(raw)
        if sig is None:
            invalid += 1
            continue
        if not sig:
            missing += 1
            continue
        observation = (int(rating) if rating in (1, 2, 3, 4, 5) else 0, int(fav == 1), iid)
        summary.add(observation)
        members[_members(sig)].add(observation)
        if sig in exact:
            exact[sig].add(observation)
        # 同一张图、同一模型只计一次；多次挂载不同权重时不归入单一权重区间。
        per_image = {}
        for name, weight, _ in sig:
            if name not in per_image:
                per_image[name] = weight
            elif per_image[name] != weight:
                per_image[name] = None
        for name, weight in per_image.items():
            models[name].add(observation)
            if weight is not None:
                band = math.floor(round(weight * 10, 6))
                bands[name][band].add(observation)

    groups = [
        {"id": p["id"], "name": p.get("name") or "未命名",
         "items": [{"name": n, "weight": w, "clipWeight": c} for n, w, c in sig],
         "exact": exact[sig].result(), "members": members.get(_members(sig), _Counts()).result()}
        for p, sig in presets
    ]
    combinations = [(key, value) for key, value in members.items() if len(set(key)) > 1]
    popular = nlargest(100, combinations, key=lambda pair: (pair[1].total, pair[1].rated, pair[1].favorites))
    return {
        "ok": True, "batch": batch, "scene": scene, "summary": summary.result(),
        "noLora": missing, "invalid": invalid, "groups": groups, "combinationCount": len(combinations),
        "combinations": [{"names": key, **counts.result()} for key, counts in popular],
        "models": [{"name": name, **counts.result(),
                    "bands": [{"from": k / 10, "to": (k + 1) / 10, **band.result()}
                              for k, band in sorted(bands[name].items())]}
                   for name, counts in sorted(models.items(), key=lambda pair: -pair[1].total)],
    }


@router.get("/recipe-stats")
def recipe_stats(batch: int = Query(0, ge=0), scene: str = Query("", max_length=120)):
    # 自有只读事务让预设和历史作品来自同一时点；统计时不持有生成队列的 Python 写锁。
    with closing(core.DB.conn()) as conn:
        conn.execute("BEGIN")
        return _analysis(conn, batch, scene.strip())
