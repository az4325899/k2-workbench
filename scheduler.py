# -*- coding: utf-8 -*-
"""任务调度器：单 worker 顺序执行、状态机、重试退避、重启对账。

依赖 core 的数据库与 ComfyUI 客户端；通过 `core.` 限定访问，便于测试替换。
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.request

from PIL import Image

import core
from png_privacy import save_private_png, strip_png
from workflow_builder import effective_snapshot


def _private_workflow(graph: dict) -> dict:
    """只改变本次提交的输出节点。完整分辨率 PNG 走 Comfy 临时缓存而不是永久输出目录。"""
    return {
        key: ({"class_type": "PreviewImage", "inputs": {"images": node["inputs"]["images"]}}
              if node.get("class_type") == "SaveImage" else node)
        for key, node in graph.items()
    }


class Scheduler:
    def __init__(self):
        self.lock = threading.RLock()      # 可重入：run_batch → switch_scope 需嵌套加锁
        self.thread = None
        self.running_batch = 0
        self.mode = "idle"          # idle | running | paused | draining
        self.cancel_pid = ""        # 用户要求取消的当前 prompt
        self._saver = None              # 单个保存线程：落盘与下一张 GPU 任务重叠
        self.scope_ids = None       # None 表示按批次派发，空列表表示不派发
        self.appended_ids = set()   # 整批派发期间额外纳入的任务
        self.switch_to = None
        self.run_kind = ""          # batch | matrix
        self.current_task = 0
        self.claimed_task = 0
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
        rows = core.DB.q(f"SELECT status, COUNT(*) n FROM tasks {where} GROUP BY status", args)
        cnt = {r["status"]: r["n"] for r in rows}
        total = sum(cnt.values())
        done = cnt.get("completed", 0)
        fail = cnt.get("failed", 0) + cnt.get("interrupted", 0)
        elapsed = (time.time() - self.t0) - (self.paused_total + ((time.time() - self.paused_at) if self.mode == "paused" else 0)) if self.t0 else 0
        fin = done + fail
        eta = (elapsed / fin * (total - fin)) if fin and total > fin else 0
        vram = {}
        online = False
        try:
            st = core.comfy_system_stats(timeout=3)
            online = True
            for d in st.get("devices", []):
                vram = {"total": round(d.get("vram_total", 0) / 1024 / 1024),
                        "free": round(d.get("vram_free", 0) / 1024 / 1024)}
                break
        except Exception:
            pass
        current = self.current_task
        row = None
        try:
            if current:
                row = core.DB.q("SELECT prompt_id,batch_id FROM tasks WHERE id=?", (current,), one=True)
        except Exception:
            pass
        run_batch = (row or {}).get("batch_id") or 0
        # 正在生成的是另一个批次时，把那个批次的计数一并带上：
        # 否则状态栏会显示当前工作台批次的 100%，看起来像卡住不动
        run_counts = {}
        if run_batch and run_batch != (batch_id or 0):
            try:
                run_counts = {r["status"]: r["n"] for r in core.DB.q(
                    "SELECT status, COUNT(*) n FROM tasks WHERE batch_id=? GROUP BY status", (run_batch,))}
            except Exception:
                run_counts = {}
        return {"mode": self.mode, "batch": self.running_batch, "counts": cnt, "total": total,
                "current_batch": run_batch, "run_batch": run_batch, "run_counts": run_counts,
                "switch_pending": bool(self.switch_to), "switch_ids": list(self.switch_to or []),
                "scope_ids": sorted(set(self.scope_ids or []) | self.appended_ids),
                "prompt_id": (row or {}).get("prompt_id") or "",
                "client_id": core.CLIENT_ID,
                "done": done, "fail": fail, "pending": cnt.get("pending", 0) + cnt.get("draft", 0),
                "running": cnt.get("running", 0) + cnt.get("submitted", 0) + cnt.get("saving", 0),
                "elapsed": round(max(0, elapsed)), "eta": round(eta), "vram": vram,
                "current": current, "error": self.last_error,
                "comfy": online}

    # ---- 控制
    def switch_scope(self, task_ids):
        """请求把派发范围切换为指定任务：当前这张跑完并保存后，只跑这些任务。"""
        ids = sorted({int(x) for x in (task_ids or [])})
        with self.lock:
            if not ids:
                return {"ok": False, "error": "未选择任务"}
            self.switch_to = ids
            self.scope_ids = ids
            self.appended_ids.clear()
            if self.mode == "paused":
                self.paused_total += (time.time() - self.paused_at) if self.paused_at else 0
                self.paused_at = 0
                self.mode = "running"
        self.broadcast({"type": "state"})
        return {"ok": True, "switching": ids, "note": f"当前任务完成后切换到选中的 {len(ids)} 个任务"}

    def run_batch(self, batch_id: int, task_ids=None, mode: str = "append", kind: str = "batch"):
        with self.lock:
            if self.mode == "stopping":
                return {"ok": False, "error": "队列正在完成保存，请在收尾结束后重试"}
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
                    ids = {int(x) for x in task_ids}
                    try:
                        core.freeze_batch(batch_id, sorted(ids))
                    except ValueError as e:
                        return {"ok": False, "error": str(e)}
                    if self.scope_ids is None:
                        self.appended_ids.update(ids)
                    else:
                        self.scope_ids = sorted(set(self.scope_ids) | ids)
                        if self.switch_to is not None:
                            self.switch_to = self.scope_ids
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
                core.DB.x("UPDATE tasks SET status='pending', error=NULL, save_error=NULL, "
                     "attempts=CASE WHEN status='failed' THEN 0 ELSE attempts END, "
                     f"recovery_reason=NULL WHERE id IN ({qs}) "
                     f"AND status IN ('draft','failed','interrupted','cancelled','save_failed')", tuple(task_ids))
            try:
                frozen = core.freeze_batch(batch_id, task_ids)
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            # 已冻结的任务也要体检：快照里的二阶参数同样会决定画质
            try:
                if task_ids:
                    qs = ",".join("?" * len(task_ids))
                    rows = core.DB.q(f"SELECT id, snapshot FROM tasks WHERE id IN ({qs}) "
                                f"AND status IN ('pending','failed','interrupted','draft')", tuple(task_ids))
                else:
                    rows = core.DB.q("SELECT id, snapshot FROM tasks WHERE batch_id=? "
                                     "AND status IN ('pending','failed','interrupted','draft')", (batch_id,))
                bad = []
                for r0 in rows:
                    if not r0.get("snapshot"):
                        continue
                    try:
                        sn = json.loads(r0["snapshot"])
                    except Exception:
                        continue
                    if core.validate_upscale(sn):
                        bad.append(r0["id"])
                if bad:
                    return {"ok": False, "error":
                            ("以下任务的已冻结快照里二阶段步数过低（会糊图）：#" + "、#".join(map(str, bad[:8])) +
                             "。请把「二段步数」调到 8 后对这些任务点「重新冻结」，或删除后重新生成。"),
                            "refreeze": bad}
            except Exception:
                pass
            self.running_batch = batch_id
            self.scope_ids = sorted(set(scope_ids)) if scope_ids else None
            self.appended_ids.clear()
            self.switch_to = None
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
            core.comfy("/interrupt", {"prompt_id": pid}, timeout=6)
        except Exception as e:
            return {"ok": False, "error": f"中断请求失败：{e}"}
        # 校验：队列里不再有该 prompt 才算取消成功
        ok = False
        for _ in range(8):
            time.sleep(1)
            try:
                q = core.comfy("/queue", timeout=5)
                ids = {it[1] for it in (q.get("queue_running") or []) + (q.get("queue_pending") or [])}
                if pid not in ids:
                    ok = True
                    break
            except Exception:
                pass
        self.cancel_pid = pid          # 先立标记，执行线程看到后不会再把状态改成失败
        if ok and tid:
            # 中断不丢任务：放回 pending，保留快照与种子，重新开始即按原参数重跑
            core.DB.x("UPDATE tasks SET status='pending', error=NULL, save_error=NULL, "
                      "prompt_id=NULL, attempt_id=NULL, client_id=NULL, started_at=NULL "
                      "WHERE id=? AND status IN ('submitting','submitted','running','saving')", (tid,))
            self.broadcast({"type": "task", "id": tid, "status": "pending"})
        with self.lock:
            self.mode = "draining" if self.mode == "running" else self.mode
        return {"ok": ok, "requeued": bool(ok and tid),
                "note": "已中断，这张已放回队列（重新开始后继续）" if ok else
                        "中断已发出，但 ComfyUI 仍在执行（请稍后确认）"}

    def cancel_pending(self):
        """取消本台排队未开始的任务。

        本机 ComfyUI `/queue {"delete": [...]}` 的实现是 `a[1] == id_to_delete`（server.py:1257），
        即按 **prompt_id** 删除，而不是队列序号；删除后必须重新查询确认仍然存在与否。
        """
        try:
            mine = {r["prompt_id"] for r in core.DB.q(
                "SELECT prompt_id FROM tasks WHERE client_id=? AND status IN ('submitted','pending') "
                "AND prompt_id IS NOT NULL", (core.CLIENT_ID,))}
            if not mine:
                return {"ok": True, "deleted": 0, "note": "没有本台排队任务"}
            q = core.comfy("/queue", timeout=5)
            targets = [it[1] for it in (q.get("queue_pending") or []) if it[1] in mine]
            if not targets:
                return {"ok": True, "deleted": 0, "note": "队列里没有本台的等待任务"}
            core.comfy("/queue", {"delete": targets}, timeout=5)
            # 复核：仍在队列里的不能标 cancelled
            q2 = core.comfy("/queue", timeout=5)
            left = {it[1] for it in (q2.get("queue_pending") or [])} | {it[1] for it in (q2.get("queue_running") or [])}
            gone = [p for p in targets if p not in left]
            still = [p for p in targets if p in left]
            for p in gone:
                core.DB.x("UPDATE tasks SET status='cancelled', error='用户取消排队' WHERE prompt_id=?", (p,))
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
            self.appended_ids.difference_update(drop)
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
        rows = core.DB.q(f"SELECT id,batch_id,status,prompt_id,client_id FROM tasks WHERE id IN ({marks})", tuple(ids))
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
                core.DB.x("UPDATE tasks SET status='cancelled', error='用户取消' WHERE id=? AND status IN ('pending','draft')", (tid,))
                self.broadcast({"type": "task", "id": tid, "status": "cancelled"})
                cancelled.append(tid)
            elif st in ("running", "submitted"):
                pid = row.get("prompt_id") or ""
                cid = row.get("client_id") or ""
                if cid and cid != core.CLIENT_ID:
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
                        q = core.comfy("/queue", timeout=5)
                        pend_pids = {it[1] for it in (q.get("queue_pending") or [])}
                        if pid in pend_pids:
                            core.comfy("/queue", {"delete": [pid]}, timeout=5)
                            q2 = core.comfy("/queue", timeout=5)
                            left = {it[1] for it in (q2.get("queue_pending") or [])} | {it[1] for it in (q2.get("queue_running") or [])}
                            if pid in left:
                                failed.append({"id": tid, "error": "ComfyUI 队列中仍存在该任务，未取消"})
                                continue
                        core.DB.x("UPDATE tasks SET status='cancelled', error='用户取消排队' WHERE id=?", (tid,))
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

    def set_priority(self, task_ids, prioritize: bool) -> dict:
        ids = set(task_ids)
        with self.lock, core.DB.lock, core.DB.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            priority = c.execute("SELECT COALESCE(MAX(priority), 0) + 1 FROM tasks").fetchone()[0] if prioritize else 0
            updated = c.execute(
                "UPDATE tasks SET priority=? WHERE id IN (SELECT value FROM json_each(?)) "
                "AND status='pending' AND id<>? RETURNING id,batch_id",
                (priority, json.dumps(sorted(ids)), self.claimed_task),
            ).fetchall()
            included = set(self.scope_ids) if self.scope_ids is not None else self.appended_ids
            in_scope = sum(row["id"] in included or (self.scope_ids is None and row["batch_id"] == self.running_batch)
                           for row in updated) if self.mode in ("running", "paused") else 0
        return {"ok": True, "updated": len(updated), "skipped": len(ids) - len(updated), "inScope": in_scope}

    # ---- 主循环
    def _next_task(self, batch_id: int, max_retry: int):
        if self.switch_to is not None:
            self.scope_ids = self.switch_to
            self.switch_to = None
        ids = self.scope_ids if self.scope_ids is not None else sorted(self.appended_ids)
        clauses = []
        args = []
        if self.scope_ids is None:
            clauses.append("batch_id=?")
            args.append(batch_id)
        if ids:
            clauses.append(f"id IN ({','.join('?' for _ in ids)})")
            args.extend(ids)
        if not clauses:
            return None
        where = " OR ".join(clauses)
        return core.DB.q(
            f"SELECT * FROM tasks WHERE ({where}) AND status IN ('pending','failed','interrupted') "
            "AND COALESCE(attempts, 0) < ? ORDER BY priority DESC,idx,id LIMIT 1",
            (*args, max_retry), one=True)

    def _loop(self, batch_id: int, scope_ids=None):
        empty_rounds = 0
        try:
            lib = core.lora_lib()
            nt = core.notes()
            while True:
                max_retry = max(1, int(core.DB.get_settings().get("maxRetry", 2)))
                with self.lock:
                    if self.mode in ("idle", "draining", "stopping"):
                        self.mode = "stopping"
                        break
                    paused = self.mode == "paused"
                    row = None if paused else self._next_task(batch_id, max_retry)
                    self.claimed_task = row["id"] if row else 0
                    if not paused and not row:
                        empty_rounds += 1
                        if empty_rounds >= 10:
                            self.mode = "stopping"
                            break
                if not row:
                    time.sleep(0.5 if paused else 0.2)
                    continue
                empty_rounds = 0
                # 断点续跑：必须有证据（同任务同参数已有作品且文件有效）才跳过
                try:
                    st = core.DB.get_settings()
                    if st.get("skipExisting"):
                        outdir = st.get("outDir") or os.path.join(core.OUT_ROOT, "studio")
                        ev = core.rendered_evidence(row, outdir)
                        if ev.get("ok"):
                            core.DB.x("UPDATE tasks SET status='completed', error=? WHERE id=?",
                                 ("已有同参数作品（%s），跳过" % ev.get("source"), row["id"]))
                            continue
                        if ev.get("path") and not ev.get("ok"):
                            core.DB.x("UPDATE tasks SET error=? WHERE id=?", (ev.get("reason"), row["id"]))
                except Exception:
                    pass
                self._run_task(row, lib, nt)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
        finally:
            with self.lock:
                self.mode = "stopping"
            self._drain_saves()
            # 收尾：把耗尽重试的失败任务标清楚原因
            try:
                core.DB.x("UPDATE tasks SET status='failed', error=COALESCE(error,'重试次数用尽') "
                     "WHERE batch_id=? AND status='failed' AND COALESCE(attempts,0) >= ?",
                     (batch_id, max(1, int(core.DB.get_settings().get("maxRetry", 2)))))
            except Exception:
                pass
            with self.lock:
                self.mode = "idle"
                self.run_kind = ""
                self.current_task = 0
                self.claimed_task = 0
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
        core.freeze_batch(int(row["batch_id"]), [row["id"]], force=True)
        row2 = core.DB.q("SELECT * FROM tasks WHERE id=?", (row["id"],), one=True)
        return json.loads(row2["snapshot"])

    def _run_task(self, row: dict, lib: list[str], nt: dict):
        tid = row["id"]
        # 执行前校验模型是否真实可用（拿不到列表时放行并标记，缺失则直接失败，不浪费 GPU）
        try:
            snap0 = self._plan(row)
            bad = []
            unknown = []
            for kind in ("unet", "clip", "vae"):
                st = core.model_status(kind, snap0.get(kind))
                if st["status"] == "missing":
                    bad.append(f"{kind}:{snap0.get(kind)}")
                elif st["status"] == "unknown":
                    unknown.append(kind)
            for l in (snap0.get("loras") or []):
                st = core.model_status("lora", l.get("name"))
                if st["status"] == "missing":
                    bad.append(f"lora:{l['name']}")
                elif st["status"] == "unknown":
                    unknown.append("lora")
            derived = snap0.get("refine") or snap0.get("inpaint") or snap0.get("hires")
            if bad or (derived and unknown):
                # 明确缺失时无法靠自动重试恢复。沿用派生任务的终止策略，保留种子与
                # 快照供补齐模型后手动重试。普通任务只拿不到列表时仍按未验证执行。
                detail = "、".join(bad) if bad else "、".join(sorted(set(unknown))) + " 模型列表不可用"
                limit = max(1, int(core.DB.get_settings().get("maxRetry", 2)))
                label = ("局部重绘" if snap0.get("inpaint") else "后置二采" if snap0.get("hires")
                         else "精修" if snap0.get("refine") else "模型缺失，")
                error = f"待修复 · {label}未提交：{detail}。请补齐模型或恢复连接后重试"
                core.DB.x("UPDATE tasks SET status='failed', attempts=?, error=?, recovery_reason=NULL WHERE id=?",
                          (limit, error, tid))
                self.broadcast({"type": "task", "id": tid, "status": "failed", "error": error})
                return
            if unknown:
                core.DB.x("UPDATE tasks SET recovery_reason=? WHERE id=?",
                     ("模型列表不可用，已按未验证执行：" + "、".join(sorted(set(unknown))), tid))
        except Exception:
            pass
        import uuid
        attempt_id = f"{tid}-a{int(row['attempts'] or 0) + 1}-{uuid.uuid4().hex[:6]}"
        try:
            snap = self._plan(row)
        except Exception as e:
            maxr = int(core.DB.get_settings().get("maxRetry", 2))
            n = int(row.get("attempts") or 0) + 1
            core.DB.x("UPDATE tasks SET attempts=?, status=?, error=? WHERE id=?",
                 (n, "failed" if n >= maxr else "pending", f"冻结失败：{e}"[:200], tid))
            self._backoff(n)
            return

        seed = int(snap.get("seed") or 0)
        loras = snap.get("loras") or []
        fw, fh = int(snap.get("fw") or 0), int(snap.get("fh") or 0)
        pos, neg = snap.get("finalPrompt") or row["prompt"], snap.get("negative") or row["neg"]
        wf = snap.get("workflow") or core.build_workflow(snap, pos, neg, seed,
                                                   int(snap.get("bw") or 512), int(snap.get("bh") or 512),
                                                   int(snap.get("stage2w") or fw),
                                                   int(snap.get("stage2h") or fh),
                                                   loras, f"studio/{core.safe_name(row['name'])}")

        if snap.get("stripMetadata"):
            wf = _private_workflow(wf)  # 不改本机快照中的 SaveImage，支持重放和导出

        # P0-3：提交前先落库（submitting + attempt + 工作流），再发 HTTP
        self.current_task = tid
        core.DB.x("UPDATE tasks SET status='submitting', attempts=attempts+1, attempt_id=?, client_id=?, "
             "w=?, h=?, error=NULL WHERE id=?", (attempt_id, core.CLIENT_ID, fw, fh, tid))
        core.DB.x("INSERT INTO attempts(task_id,attempt_id,started_at,status,workflow,client_id) "
             "VALUES(?,?,?,?,?,?)",
             (tid, attempt_id, core.now(), "submitting", json.dumps(wf, ensure_ascii=False), core.CLIENT_ID))
        self.broadcast({"type": "task", "id": tid, "status": "submitting"})

        try:
            res = core.comfy("/prompt", {"prompt": wf, "client_id": core.CLIENT_ID,
                                    "extra_data": {"client_id": core.CLIENT_ID, "attempt_id": attempt_id}}, timeout=30)
        except Exception as e:
            msg = str(e)[:200]
            # 提交结果未知 → 对账；无法确认就 recovery_required，绝不盲目重试
            found = self._find_in_queue_by_attempt(tid)
            if found:
                pid = found
            else:
                core.DB.x("UPDATE tasks SET status='recovery_required', error=? WHERE id=?",
                     (f"提交结果未知：{msg}", tid))
                core.DB.x("UPDATE attempts SET status='unknown', error=?, finished_at=? WHERE attempt_id=?",
                     (msg, core.now(), attempt_id))
                self.broadcast({"type": "task", "id": tid, "status": "recovery_required", "error": msg})
                return
        else:
            pid = res.get("prompt_id", "")

        self.current_prompt = pid
        core.DB.x("UPDATE tasks SET status='running', prompt_id=? WHERE id=?", (pid, tid))
        core.DB.x("UPDATE attempts SET prompt_id=?, status='running' WHERE attempt_id=?", (pid, attempt_id))
        self.broadcast({"type": "task", "id": tid, "status": "running"})

        t0 = time.time()
        img = None
        while time.time() - t0 < core.EXEC_TIMEOUT:
            # 取消：由 cancel_current 校验后才标记 cancelled，这里只结束等待
            if self.cancel_pid and self.cancel_pid == pid:
                row2 = core.DB.q("SELECT status FROM tasks WHERE id=?", (tid,), one=True)
                if row2 and row2["status"] in ("cancelled", "pending"):
                    core.DB.x("UPDATE attempts SET status='cancelled', finished_at=?, seconds=? WHERE attempt_id=?",
                         (core.now(), round(time.time() - t0, 1), attempt_id))
                    return
            time.sleep(2)
            try:
                h = core.comfy(f"/history/{pid}", timeout=10)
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
                core.DB.x("UPDATE tasks SET status='failed', error=? WHERE id=?", (em or "无输出", tid))
                core.DB.x("UPDATE attempts SET status='failed', error=?, finished_at=?, seconds=? WHERE attempt_id=?",
                     (em or "无输出", core.now(), round(time.time() - t0, 1), attempt_id))
                self.broadcast({"type": "task", "id": tid, "status": "failed", "error": em})
                if "out of memory" in (em or "").lower() or "alloc" in (em or "").lower():
                    core.free_vram(unload_models=True)      # 统一走安全入口
                self._backoff(row["attempts"])
                return

        if not img:
            # 超时 ≠ 失败：先对账，仍在执行就继续等；无法确认则 recovery_required
            state = self._poll_state(pid)
            if state in ("running", "pending"):
                core.DB.x("UPDATE tasks SET recovery_reason=? WHERE id=?", ("执行超时但仍在 ComfyUI 队列", tid))
                t1 = time.time()
                while time.time() - t1 < 900:
                    time.sleep(3)
                    try:
                        h = core.comfy(f"/history/{pid}", timeout=10)
                    except Exception:
                        continue
                    if pid in h:
                        imgs = [im for o in (h[pid].get("outputs") or {}).values() for im in (o.get("images") or [])]
                        if imgs:
                            img = imgs[0]
                            break
                if not img:
                    core.DB.x("UPDATE tasks SET status='recovery_required', error='超时且结果未知' WHERE id=?", (tid,))
                    core.DB.x("UPDATE attempts SET status='unknown', error='超时结果未知', finished_at=? WHERE attempt_id=?",
                         (core.now(), attempt_id))
                    return
            elif state == "done":
                core.DB.x("UPDATE tasks SET status='failed', error='执行失败（无输出）' WHERE id=?", (tid,))
                core.DB.x("UPDATE attempts SET status='failed', error='无输出', finished_at=? WHERE attempt_id=?",
                     (core.now(), attempt_id))
                return
            else:
                core.DB.x("UPDATE tasks SET status='recovery_required', error='超时且不在队列/历史' WHERE id=?", (tid,))
                core.DB.x("UPDATE attempts SET status='unknown', error='超时结果未知', finished_at=? WHERE attempt_id=?",
                     (core.now(), attempt_id))
                return

        # 先生成「保存中」状态，再把落盘丢给保存线程；主循环立刻去提交下一张
        core.DB.x("UPDATE tasks SET status='saving', out_meta=? WHERE id=?",
             (json.dumps({"filename": img.get("filename"), "subfolder": img.get("subfolder", ""),
                          "type": img.get("type", "output")}, ensure_ascii=False), tid))
        self.broadcast({"type": "task", "id": tid, "status": "saving"})
        secs = round(time.time() - t0, 1)
        self.current_prompt = ""
        self._queue_save(row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id)

    def _queue_save(self, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id):
        """保存线程串行落盘；GPU 侧不等它，下一张可以立刻开始。"""
        with self.lock:
            if self._saver is None:
                self._saver = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio-save")
            saver = self._saver
        saver.submit(self._complete_save, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id)

    def _complete_save(self, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id):
        try:
            okd = self._save(row, snap, tid, img, loras, seed, fw, fh, pos, neg, snap, secs, attempt_id)
        except Exception as e:
            print("[save]", e, flush=True)
            okd = False
        if not okd:
            core.DB.x("UPDATE tasks SET status='save_failed', save_error='落盘失败（成图已生成，可补存）' WHERE id=?", (tid,))
            core.DB.x("UPDATE attempts SET status='save_failed', finished_at=?, seconds=? WHERE attempt_id=?",
                 (core.now(), secs, attempt_id))
            self.broadcast({"type": "task", "id": tid, "status": "save_failed"})
            return
        core.DB.x("UPDATE tasks SET status='completed', finished_at=?, error=NULL WHERE id=?", (core.now(), tid))
        core.DB.x("UPDATE attempts SET status='completed', finished_at=?, seconds=? WHERE attempt_id=?",
             (core.now(), secs, attempt_id))
        self.broadcast({"type": "task", "id": tid, "status": "completed"})
        if (snap.get("vramPolicy") or "auto") == "lowvram":
            core.free_vram(unload_models=False)             # 统一走安全入口

    def _drain_saves(self):
        with self.lock:
            saver, self._saver = self._saver, None
        if saver is not None:
            saver.shutdown(wait=True)

    def _poll_state(self, pid: str) -> str:
        """返回 running / pending / done / unknown。"""
        try:
            q = core.comfy("/queue", timeout=5)
            ids_run = {it[1] for it in (q.get("queue_running") or [])}
            ids_pen = {it[1] for it in (q.get("queue_pending") or [])}
            if pid in ids_run:
                return "running"
            if pid in ids_pen:
                return "pending"
        except Exception:
            return "unknown"
        try:
            h = core.comfy(f"/history/{pid}", timeout=8)
            if pid in h:
                return "done"
        except Exception:
            return "unknown"
        return "unknown"

    def _find_in_queue_by_attempt(self, tid: int) -> str:
        """提交异常后对账：在 ComfyUI 队列里找本任务（同 client_id + 名称前缀）。"""
        try:
            q = core.comfy("/queue", timeout=5)
        except Exception:
            return ""
        for it in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
            extra = it[3] if len(it) > 3 and isinstance(it[3], dict) else {}
            if extra.get("client_id") != core.CLIENT_ID:
                continue
            pid = it[1]
            if extra.get("attempt_id"):
                hit = core.DB.q("SELECT task_id FROM attempts WHERE attempt_id=?", (extra["attempt_id"],), one=True)
                if hit and int(hit["task_id"]) == int(tid):
                    return pid
            h = core.DB.q("SELECT id FROM tasks WHERE prompt_id=?", (pid,), one=True)
            if h and int(h["id"]) == int(tid):
                return pid
        return ""

    def _backoff(self, attempts: int):
        time.sleep(min(30, 2 ** max(0, attempts - 1)))

    def resave(self, tid: int) -> bool:
        """补存：用已记录的输出位置重新下载落盘，不重新跑 GPU。"""
        row = core.DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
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
            snap["outDir"] = core.DB.get_settings().get("outDir") or snap.get("outDir")
        except Exception:
            pass
        ok_saved = self._save(row, snap, tid, meta, loras, int(row.get("seed") or 0),
                              int(row.get("w") or snap.get("fw") or 0),
                              int(row.get("h") or snap.get("fh") or 0),
                              row.get("prompt") or "", row.get("neg") or "", snap, 0,
                              row.get("attempt_id"))
        if ok_saved:
            core.DB.x("UPDATE tasks SET status='completed', finished_at=?, error=NULL, save_error=NULL WHERE id=?",
                 (core.now(), tid))
            self.broadcast({"type": "task", "id": tid, "status": "completed"})
        else:
            core.DB.x("UPDATE tasks SET save_error='补存仍失败' WHERE id=?", (tid,))
        return ok_saved

    def _save(self, row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds=0.0,
              attempt_id: str | None = None) -> bool:
        try:
            return self._save_inner(row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds,
                                    attempt_id)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"[:200]
            try:
                core.DB.x("UPDATE tasks SET save_error=? WHERE id=?", (msg, tid))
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

    @staticmethod
    def _write_regular_png(dst, data, row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap):
        """普通模式保留 ComfyUI 工作流和 Studio 快照；仅该模式可回落至原文件。"""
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
            from workflow_builder import sampling_stages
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
                    "sampling_stages": sampling_stages(snap.get("workflow")),
                    "source_image_id": snap.get("derived_from_image"),
                    **{kind: snap[kind] for kind in ("hires", "inpaint", "refine") if snap.get(kind)},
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
            os.replace(raw_tmp, dst)      # 至少保住成图
        finally:
            for p in (raw_tmp, final_tmp):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        return rw, rh

    def _save_inner(self, row, s, tid, img, loras, seed, fw, fh, pos, neg, snap, seconds=0.0,
                    attempt_id: str | None = None) -> bool:
        """落盘：以 (task, attempt, cfg_hash) 为作品身份，重复补存幂等；原图元数据不被破坏。"""
        outdir = s.get("outDir") or os.path.join(core.OUT_ROOT, "studio")
        os.makedirs(outdir, exist_ok=True)
        try:
            cur = core.DB.q("SELECT attempt_id, cfg_hash FROM tasks WHERE id=?", (tid,), one=True) or {}
        except Exception:
            cur = {}
        att = attempt_id or cur.get("attempt_id") or row.get("attempt_id") or ""
        cfg_hash = cur.get("cfg_hash") or row.get("cfg_hash") or ""
        snap = effective_snapshot(snap)
        private = snap.get("stripMetadata", False)
        if not isinstance(private, bool) or (img.get("type") == "temp" and not private):
            raise ValueError("快照中的配方混淆开关无效，未写入原图")
        # 任务名通常取自提示词前 40 个字，不能放进分享文件名。
        label = "Krea" if private else core.safe_name(row["name"])
        base = f"{int(row['idx'] or 0) + 1:03d}_{label}_{tid}"

        # ---------- 幂等：同身份且文件有效 → 什么都不做
        prev = None
        try:
            prev = core.DB.q("SELECT * FROM images WHERE task_id=? AND COALESCE(attempt_id,'')=? "
                        "AND COALESCE(cfg_hash,'')=? ORDER BY id DESC LIMIT 1",
                        (tid, att, cfg_hash), one=True)
        except Exception:
            prev = None
        if prev and prev.get("path") and os.path.isfile(prev["path"]):
            try:
                with Image.open(prev["path"]) as im:
                    im.verify()
                if private:
                    with open(prev["path"], "rb") as f:
                        existing = f.read()
                    if strip_png(existing) != existing:
                        raise ValueError("已有文件带有额外元数据，需另存")
                core.DB.x("UPDATE tasks SET out_path=? WHERE id=?", (prev["path"], tid))
                return True
            except Exception:
                pass

        # ---------- 目标文件名：按 attempt 编号确定性命名
        m = re.search(r"-a(\d+)-", att or "")
        an = m.group(1) if m else "0"
        stem = base + (f"_a{an}" if att else "")
        dst = os.path.join(outdir, stem + ".png")
        k = 1
        while os.path.lexists(dst) and (private or not att or self._png_attempt(dst) != att):
            dst = os.path.join(outdir, f"{stem}_{k}.png")
            k += 1

        source = "temp" if img.get("type") == "temp" else "output"
        q = ("/view?filename=" + urllib.parse.quote(img["filename"]) +
             "&subfolder=" + urllib.parse.quote(img.get("subfolder", "")) + "&type=" + source)
        try:
            data = core.OP.open(core.COMFY + q, timeout=120).read()
        except Exception as e:
            print("[save]", e, flush=True)
            return False

        if private:
            # 严格隔离：脱敏失败走 save_failed，不得写出带工作流的 .raw 或回退到原图。
            rw, rh = save_private_png(dst, data)
        else:
            rw, rh = self._write_regular_png(dst, data, row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap)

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
            sharp_variant = core.sharpen_image(dst, pct)

        meta_ok = 0 if (fw and fh and (rw, rh) != (fw, fh)) else 1
        snap2 = dict(snap)
        if sharp_variant:
            snap2["sharpenVariant"] = os.path.basename(sharp_variant)
        if prev:
            core.DB.x("UPDATE images SET path=?, thumb=?, w=?, h=?, seed=?, loras=?, seconds=?, prompt=?, neg=?, "
                 "snapshot=?, meta_ok=?, ratio=?, aspect=?, attempt_id=?, cfg_hash=? WHERE id=?",
                 (dst, tpath, rw, rh, seed, json.dumps(loras, ensure_ascii=False), seconds, pos, neg,
                  json.dumps(snap2, ensure_ascii=False), meta_ok,
                  snap.get("ratio") or "", round(rw / rh, 5) if rh else 0,
                  att, cfg_hash, prev["id"]))
        else:
            core.DB.x("INSERT INTO images(task_id,batch_id,path,thumb,w,h,seed,loras,seconds,prompt,neg,"
                 "snapshot,meta_ok,ratio,aspect,attempt_id,cfg_hash,created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (tid, row["batch_id"], dst, tpath, rw, rh, seed,
                  json.dumps(loras, ensure_ascii=False), seconds, pos, neg,
                  json.dumps(snap2, ensure_ascii=False), meta_ok,
                  snap.get("ratio") or "", round(rw / rh, 5) if rh else 0,
                  att, cfg_hash, core.now()))
            for l in loras:
                core.DB.x("INSERT INTO lora_usage(name, uses, last_used) VALUES(?,1,?) "
                     "ON CONFLICT(name) DO UPDATE SET uses=uses+1, last_used=excluded.last_used",
                     (l["name"], core.now()))
        core.DB.x("UPDATE tasks SET out_path=?, w=?, h=? WHERE id=?", (dst, rw, rh, tid))
        # 同参重绘的成品额外复制一份到「作品分类/同参重绘」，与原图路径无关
        try:
            origin = (json.loads(row["creation_source"] or "{}") or {}).get("origin") if row.get("creation_source") else ""
            if origin == "regen":
                img_id = prev["id"] if prev else core.DB.q(
                    "SELECT id FROM images WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,), one=True)["id"]
                core.copy_output_to_category(img_id, dst, core.REGEN_CATEGORY)
        except Exception as exc:                     # 复制失败不影响出图与入库
            print("[regen-copy]", tid, exc, flush=True)

        if private:
            return True  # 明文日志与成图同目录；配方仅保留在本机数据库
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
        rows = core.DB.q("SELECT * FROM tasks WHERE status IN ('submitting','submitted','running','saving')")
        if not rows:
            return {"tasks": 0, "resaved": 0, "recovered": 0}
        try:
            q = core.comfy_probe("/queue", timeout=4)
            running = {it[1] for it in (q.get("queue_running") or [])}
            pending = {it[1] for it in (q.get("queue_pending") or [])}
        except Exception:
            # ComfyUI 不可达：一律不进可执行队列，交人工确认
            for r in rows:
                core.DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("服务重启且 ComfyUI 不可达，结果未知", r["id"]))
            return {"tasks": len(rows), "resaved": 0, "recovered": 0, "comfy": False}

        resaved = recovered = 0
        for r in rows:
            pid = r.get("prompt_id")
            if not pid:
                core.DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("提交结果未知（无 prompt_id）", r["id"]))
                continue
            if pid in running or pid in pending:
                # 仍在 ComfyUI 队列里：交给后台 watcher 继续等待，不重复提交
                core.DB.x("UPDATE tasks SET status='submitted', recovery_reason='重启后仍在 ComfyUI 队列' WHERE id=?",
                     (r["id"],))
                threading.Thread(target=self._watch_recovered, args=(r["id"], pid), daemon=True).start()
                recovered += 1
                continue
            try:
                h = core.comfy_probe(f"/history/{pid}", timeout=4)
            except Exception:
                core.DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("查历史失败", r["id"]))
                continue
            if pid not in h:
                core.DB.x("UPDATE tasks SET status='recovery_required', recovery_reason=? WHERE id=?",
                     ("不在队列也查不到历史", r["id"]))
                continue
            ent = h[pid]
            imgs = [im for o in (ent.get("outputs") or {}).values() for im in (o.get("images") or [])]
            if not imgs:
                core.DB.x("UPDATE tasks SET status='failed', error='重启前执行失败' WHERE id=?", (r["id"],))
                continue
            # 已有成图：先看是否已经落过盘（幂等）
            if r.get("out_path") and os.path.isfile(r["out_path"]):
                core.DB.x("UPDATE tasks SET status='completed', error=NULL WHERE id=?", (r["id"],))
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
                core.DB.x("UPDATE tasks SET status='completed', error=NULL, recovery_reason='重启后补存' WHERE id=?",
                     (r["id"],))
                resaved += 1
            else:
                core.DB.x("UPDATE tasks SET status='save_failed', save_error='重启后补存失败' WHERE id=?", (r["id"],))
        return {"tasks": len(rows), "resaved": resaved, "recovered": recovered, "comfy": True}

    def _watch_recovered(self, tid: int, pid: str):
        """重启后仍在队列的任务：等它跑完并落盘。"""
        t0 = time.time()
        while time.time() - t0 < 1800:
            time.sleep(3)
            try:
                h = core.comfy(f"/history/{pid}", timeout=8)
            except Exception:
                continue
            if pid not in h:
                continue
            ent = h[pid]
            imgs = [im for o in (ent.get("outputs") or {}).values() for im in (o.get("images") or [])]
            if not imgs:
                core.DB.x("UPDATE tasks SET status='failed', error='恢复等待后无输出' WHERE id=?", (tid,))
                return
            row = core.DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
            snap = {}
            try:
                snap = json.loads(row.get("snapshot") or "{}")
            except Exception:
                pass
            okd = self._save(row, snap, tid, imgs[0], snap.get("loras") or [],
                             int(row.get("seed") or 0), int(row.get("w") or 0), int(row.get("h") or 0),
                             snap.get("finalPrompt") or row.get("prompt") or "",
                             snap.get("negative") or row.get("neg") or "", snap, 0)
            core.DB.x("UPDATE tasks SET status=?, error=? WHERE id=?",
                 ("completed" if okd else "save_failed", None if okd else "恢复补存失败", tid))
            return
        core.DB.x("UPDATE tasks SET status='recovery_required', recovery_reason='恢复等待超时' WHERE id=?", (tid,))
