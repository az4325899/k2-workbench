"""任务中心：同一 SQLite 读快照内完成筛选、计数和分页；不读取工作流或提示词。"""
import hashlib
import json
import re
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import core

router = APIRouter()
PAGE_SIZE = 100
ACTIVE = ("submitting", "submitted", "running", "saving")
STATUSES = ("draft", "pending", *ACTIVE, "completed", "failed", "interrupted", "save_failed",
            "cancelled", "recovery_required")
RETRY = "t.status IN ('failed','interrupted')"
BAD_PENDING = "(t.status='pending' AND COALESCE(t.error,'')<>'')"
NEEDS_FIX = f"({RETRY} OR t.status='draft' OR {BAD_PENDING})"
FILTERS = {
    "all": "1",
    "active": "t.status IN ('submitting','submitted','running','saving')",
    "needs_fix": NEEDS_FIX,
    "issues": f"({NEEDS_FIX} OR t.status IN ('save_failed','recovery_required'))",
    **{status: f"t.status='{status}'" for status in STATUSES},
}
BRIEF = ("t.id,t.batch_id,t.idx,t.name,t.status,t.attempts,t.error,t.prompt_id,t.w,t.h,"
         "t.ratio,t.save_error,t.recovery_reason,t.priority")
SELECTION = "t.id,t.batch_id,t.status,t.priority"
SELECTABLE = "t.status NOT IN ('submitting','saving')"


class PageCache(BaseModel):
    known: dict[int, str] = Field(default_factory=dict, max_length=PAGE_SIZE)
    selected: list[int] = Field(default_factory=list)


def _scope(c, batch, status, q):
    if status not in FILTERS:
        raise HTTPException(400, "未知任务筛选条件")
    join, where, args = "FROM tasks t", ["1"], []
    if batch:
        where.append("t.batch_id=?")
        args.append(batch)
    query = q.strip()
    if re.fullmatch(r"#[0-9]+", query):
        where.append("t.id=?")
        number = int(query[1:])
        args.append(number if number < 2**63 else -1)
    elif query:
        terms = query.casefold().split()

        def matches(*values):
            text = " ".join(str(value) for value in values if value is not None).casefold()
            return all(term in text for term in terms)

        c.create_function("task_matches", 7, matches, deterministic=True)
        join += " LEFT JOIN batches b ON b.id=t.batch_id"
        where.append("task_matches(t.id,t.name,COALESCE(NULLIF(b.name,''),'批次 #'||t.batch_id),"
                     "t.error,t.save_error,t.recovery_reason,t.prompt_id)")
    return join + " WHERE " + " AND ".join(where), args


def _summary(c, scope, args):
    counts = dict.fromkeys(FILTERS, 0)
    retry, save = set(), set()
    # 无搜索时走批次/状态覆盖索引，只有待派发项需要查看 error 列。
    for status, batch, n in c.execute(f"SELECT t.status,t.batch_id,COUNT(*) {scope} GROUP BY t.batch_id,t.status", args):
        counts["all"] += n
        if status in STATUSES:
            counts[status] += n
        if status in ("failed", "interrupted"):
            retry.add(batch)
        if status == "save_failed":
            save.add(batch)
    pending_errors = c.execute(f"SELECT COUNT(*) {scope} AND {BAD_PENDING}", args).fetchone()[0] if counts["pending"] else 0
    counts["active"] = sum(counts[key] for key in ACTIVE)
    counts["needs_fix"] = counts["failed"] + counts["interrupted"] + counts["draft"] + pending_errors
    counts["issues"] = counts["needs_fix"] + counts["save_failed"] + counts["recovery_required"]
    return counts, next(iter(retry)) if len(retry) == 1 else None, sorted(x for x in save if x)


@router.get("/api/tasks/page")
def task_page(batch: int = 0, status: str = "all", q: str = Query("", max_length=512),
              page: int = Query(1, ge=1)):
    return _read_page(batch, status, q, page, PageCache())


@router.post("/api/tasks/page")
def task_delta(cache: PageCache, batch: int = 0, status: str = "all", q: str = Query("", max_length=512),
               page: int = Query(1, ge=1)):
    return _read_page(batch, status, q, page, cache)


def _read_page(batch, status, q, page, cache):
    with closing(core.DB.conn()) as c:
        c.execute("BEGIN")
        scope, args = _scope(c, batch, status, q)
        counts, retry_batch, save_batches = _summary(c, scope, args)
        total = counts[status]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages)
        order = "t.idx DESC,t.id DESC" if batch else "t.id DESC"
        if status == "pending":
            order = "t.priority DESC,t.idx,t.id"
        rows = c.execute(f"SELECT {BRIEF} {scope} AND {FILTERS[status]} ORDER BY {order} LIMIT ? OFFSET ?",
                         (*args, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        # 勾选跨页保留；只同步操作资格和优先级，过滤消失、已删除、保存中等不可选项。
        selected = []
        if cache.selected:
            selected = [dict(row) for row in c.execute(
                f"SELECT {SELECTION} {scope} AND {FILTERS[status]} AND {SELECTABLE} "
                "AND t.id IN (SELECT value FROM json_each(?))", (*args, json.dumps(cache.selected)))]

    items, order_ids, versions = [], [], {}
    for row in rows:
        tid = row["id"]
        order_ids.append(tid)
        data = json.dumps(tuple(row), ensure_ascii=False).encode()
        versions[tid] = hashlib.blake2s(data, digest_size=12).hexdigest()
        if cache.known.get(tid) != versions[tid]:
            items.append(dict(row))
    return {"items": items, "order": order_ids, "versions": versions, "selected": selected,
            "page": page, "pages": pages, "pageSize": PAGE_SIZE, "total": total, "counts": counts,
            "retryBatch": retry_batch, "saveBatches": save_batches}


@router.get("/api/tasks/selection")
def task_selection(batch: int = 0, status: str = "all", q: str = Query("", max_length=512),
                   mode: Literal["all", "retry"] = "all"):
    """仅用户显式全选或批量重试时请求全部匹配项，不下载全库任务明细。"""
    with closing(core.DB.conn()) as c:
        scope, args = _scope(c, batch, status, q)
        condition = RETRY if mode == "retry" else FILTERS[status]
        rows = c.execute(f"SELECT {SELECTION} {scope} AND {condition} AND {SELECTABLE} ORDER BY t.id", args)
        return {"items": [dict(row) for row in rows]}
