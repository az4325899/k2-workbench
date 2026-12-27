# -*- coding: utf-8 -*-
"""任务调度器：单 worker 顺序执行、状态机、重试退避、重启对账。

依赖 core 的数据库与 ComfyUI 客户端；通过 `core.` 限定访问，便于测试替换。
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import urllib.request

from PIL import Image

import core
import image_input
from png_privacy import save_private_png, strip_png
from workflow_builder import effective_snapshot


# 分块放大只派发一次，单次可能含数十轮 GPU 推理。普通任务仍用原来的两段超时。
_TILE_TIMEOUT = 8 * 3600


def _stored_layout(row):
    try:
        return (json.loads(row.get("snapshot") or "{}").get("hires") or {}).get("tileLayout")
    except (TypeError, ValueError, AttributeError):
        return None


def _tile_sources(img, layout, fw, fh, private):
    """校验完整清单再请求首块；不能按缺失后的下标继续拼图。"""
    import hires_tiles

    tiles = img.get("tiles")
    boxes = hires_tiles.boxes(layout)
    count = len(boxes)
    cols = sum(top == 0 for _, top, _, _ in boxes)
    rows = count // cols if cols else 0
    if (not isinstance(tiles, list) or not count or len(tiles) != count
            or (count, rows, cols) != (layout.get("count"), layout.get("rows"), layout.get("cols"))
            or img.get("tileRows") != [cols] * rows
            or (fw, fh) != (layout["width"], layout["height"])):
        raise ValueError("放大分块数量、行列或尺寸与冻结计划不符")
    kind = "temp" if private else "output"
    seen = set()
    for tile in tiles:
        if not isinstance(tile, dict) or tile.get("type") != kind:
            raise ValueError("放大分块输出类型与混淆设置不符")
        name, folder = tile.get("filename"), tile.get("subfolder", "")
        if (not isinstance(name, str) or not name or not isinstance(folder, str)
                or "/" in name or "\\" in name or ":" in name + folder
                or folder.startswith(("/", "\\")) or name in (".", "..")
                or ".." in folder.replace("\\", "/").split("/")):
            raise ValueError("放大分块输出路径无效")
        key = os.path.normpath(os.path.join(folder.replace("\\", "/"), name)).casefold()
        if key in seen:
            raise ValueError("放大分块输出重复")
        seen.add(key)
    return tiles


def _view_image(img):
    source = "temp" if img.get("type") == "temp" else "output"
    q = ("/view?filename=" + urllib.parse.quote(img["filename"]) +
         "&subfolder=" + urllib.parse.quote(img.get("subfolder", "")) + "&type=" + source)
    return core.OP.open(core.COMFY + q, timeout=120).read()


def _verify_private_merge(path):
    """分块合成只产生像素块。补存查重不复制整张 16K PNG，CRC 另由 verify() 检查。"""
    with open(path, "rb") as stream:
        stream.seek(8)
        while True:
            header = stream.read(8)
            if header[4:] not in (b"IHDR", b"IDAT", b"IEND"):
                raise ValueError("已有合成图包含额外数据")
            stream.seek(int.from_bytes(header[:4], "big") + 4, os.SEEK_CUR)
            if header[4:] == b"IEND":
                if stream.read(1):
                    raise ValueError("已有合成图包含尾随数据")
                return


def _is_img2img(snap):
    if snap.get("img2img") is not None:
        return True
    # 即使快照丢失了 img2img 标记，也不能让专属输入目录下的副本绕过校验。
    graph = snap.get("workflow")
    return isinstance(graph, dict) and any(
        isinstance(node, dict) and node.get("class_type") == "LoadImage"
        and isinstance(node.get("inputs"), dict)
        and str(node["inputs"].get("image", "")).startswith("studio_img2img/")
        for node in graph.values())


def _is_external_hires(snap):
    meta = snap.get("hires")
    if isinstance(meta, dict) and (meta.get("external") or meta.get("scaleMode") == "localpaint"):
        return True
    # 旧画廊放大使用 16 位前缀；外部图用完整摘要，不允许丢失来源后跳过校验。
    graph = snap.get("workflow")
    return isinstance(graph, dict) and any(
        isinstance(node, dict) and node.get("class_type") == "LoadImage"
        and isinstance(node.get("inputs"), dict)
        and re.fullmatch(r"studio_hires/src_[0-9a-f]{64}[.]png", str(node["inputs"].get("image", "")))
        for node in graph.values())


def check_img2img_input(graph: dict, meta: dict) -> None:
    check_external_input(graph, meta, hires=False)


def check_external_input(graph: dict, meta: dict, *, hires: bool) -> None:
    """校验 ComfyUI 将读取的唯一源图副本，不依赖可改名、删除的原作品路径。"""
    painting = hires and isinstance(meta, dict) and meta.get("scaleMode") == "localpaint"
    label = "原画级精绘" if painting else "外部图片放大" if hires else "图生图"
    if painting:
        from local_paint import ensure_local
        ensure_local(core.COMFY)
        if not meta.get("external") and not meta.get("sourceImageId"):
            raise ValueError("精绘来源无效")
    if hires and not painting and (not isinstance(meta, dict) or meta.get("external") is not True
                  or meta.get("scaleMode") not in core.UPSCALE_ENGINES):
        raise ValueError("外部图片放大来源无效")
    digest = meta.get("sha256") if isinstance(meta, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError(f"{label}缺少有效的源图校验值")
    name = image_input.input_name(digest, hires=hires)
    if meta.get("input") != name:
        raise ValueError(f"{label}源图路径与校验值不一致")
    if not isinstance(graph, dict) or any(not isinstance(n, dict) for n in graph.values()):
        raise ValueError(f"{label}冻结工作流无效")
    nodes = [n.get("inputs") for n in graph.values() if n.get("class_type") == "LoadImage"]
    if len(nodes) != 1 or not isinstance(nodes[0], dict) or nodes[0].get("image") != name:
        raise ValueError(f"{label}工作流与源图快照不一致")
    masks = [n.get("inputs") for n in graph.values() if n.get("class_type") == "LoadImageMask"]
    if painting:
        mask_sha = meta.get("maskSha256")
        if not isinstance(mask_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", mask_sha):
            raise ValueError("原画级精绘缺少遮罩校验值")
        mask = image_input.input_name(mask_sha, hires=True)
        if meta.get("maskInput") != mask or masks != [{"image": mask, "channel": "red"}]:
            raise ValueError("原画级精绘遮罩与冻结工作流不一致")
        _check_staged(mask, mask_sha, "原画级精绘遮罩")
    elif masks:
        raise ValueError(f"{label}不允许额外的遮罩输入")
    _check_staged(name, digest, label)


def _check_staged(name, digest, label):
    try:
        folder = Path(core.upscale_root()).resolve(strict=True) / "input"
        path = folder / name
        for part in (folder, path.parent, path):
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"{label}源图路径不能包含链接或目录联接")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"{label}源图副本不是独立的普通文件")
        with path.open("rb") as source:
            if not os.path.samestat(info, os.fstat(source.fileno())):
                raise ValueError(f"{label}源图副本已被替换")
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        after = path.lstat()
        if (actual != digest or not os.path.samestat(info, after)
                or (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise ValueError(f"{label}源图副本已发生变化，SHA-256 校验未通过")
    except FileNotFoundError as exc:
        raise ValueError(f"{label}源图副本已丢失") from exc
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"无法读取{label}源图副本，请检查 ComfyUI 的输入目录") from exc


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
        self._interrupting = ""
        self._interrupt_done = threading.Condition(self.lock)
        self._saver = None              # 单个保存线程：落盘与下一张 GPU 任务重叠
        self.scope_ids = None       # None 表示按批次派发，空列表表示不派发
        self.appended_ids = set()   # 整批派发期间额外纳入的任务
        self.switch_to = None
        self.run_kind = ""          # batch | matrix
        self.current_task = 0
        self.claimed_task = 0
        self.current_prompt = ""
        self.t0 = 0
        self._ended_at = 0
        self._durations = deque(maxlen=12)
        self._current_at = 0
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
    def _elapsed(self):
        if not self.t0:
            return 0
        end = self.paused_at if self.mode == "paused" else self._ended_at or time.time()
        return max(0, end - self.t0 - self.paused_total)

    def _timing(self):
        """只按本轮实际出图的速度预测。保存与 GPU 重叠，不重复计入；无样本不猜测。"""
        with self.lock:
            elapsed = self._elapsed()
            count = len(self._durations)
            avg = sum(self._durations) / count if count else 0
            waiting = 0
            if self.mode in ("running", "paused"):
                limit = max(1, int(core.DB.get_settings().get("maxRetry", 2)))
                where, args = self._dispatch_filter(self.running_batch, limit)
                waiting = core.DB.q(f"SELECT COUNT(*) n FROM tasks WHERE {where}", args, one=True)["n"]
            active = bool(self.current_task and self.mode in ("running", "paused", "draining"))
            eta = avg * waiting
            if active:
                eta += max(0, avg - (elapsed - self._current_at))
            return {"elapsed": round(elapsed), "eta": round(eta), "eta_remaining": waiting + int(active),
                    "eta_samples": count, "eta_seconds_per_image": round(avg, 2)}

    def stats(self, batch_id=None) -> dict:
        where = "WHERE batch_id=?" if batch_id else ""
        args = (batch_id,) if batch_id else ()
        rows = core.DB.q(f"SELECT status, COUNT(*) n FROM tasks {where} GROUP BY status", args)
        cnt = {r["status"]: r["n"] for r in rows}
        total = sum(cnt.values())
        done = cnt.get("completed", 0)
        fail = cnt.get("failed", 0) + cnt.get("interrupted", 0)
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
        with self.lock:
            timing = self._timing()
            current = self.current_task
            scope = sorted(set(self.scope_ids or []) | self.appended_ids)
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
                "scope_ids": scope,
                "prompt_id": (row or {}).get("prompt_id") or "",
                "client_id": core.CLIENT_ID,
                "done": done, "fail": fail, "pending": cnt.get("pending", 0) + cnt.get("draft", 0),
                "running": cnt.get("running", 0) + cnt.get("submitted", 0) + cnt.get("saving", 0),
                **timing, "vram": vram,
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
            if self._interrupting:
                return {"ok": False, "error": "正在核验中断结果，请稍后再启动"}
            if task_ids and core.DB.q("SELECT 1 FROM tasks WHERE status='save_failed' "
                                      "AND id IN (SELECT value FROM json_each(?)) LIMIT 1",
                                      (json.dumps(list(task_ids)),), one=True):
                return {"ok": False, "error": "已生成的任务请使用「补存」，无需重新生成"}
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
                     "attempts=0, "
                     f"recovery_reason=NULL WHERE id IN ({qs}) "
                     "AND status IN ('draft','failed','interrupted','cancelled')", tuple(task_ids))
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
            self._ended_at = 0
            self._durations.clear()
            self.last_error = ""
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
            if self.mode == "paused":
                self.paused_total += time.time() - self.paused_at
                self.paused_at = 0
            if self.mode in ("running", "paused"):
                self.mode = "draining"
        self.broadcast({"type": "state"})
        return {"ok": True, "note": "已停止派发，当前任务会跑完并保存"}

    def cancel_current(self):
        """确认中断后退回本次尝试预算。核验期间禁止派下一张，迟到的历史不能改回失败。"""
        with self.lock:
            if self._interrupting:
                return {"ok": False, "error": "正在核验中断结果"}
            pid, tid = self.current_prompt, self.current_task
            self.stop_dispatch()
            if not pid or not tid:
                return {"ok": True, "note": "当前没有运行中的任务，仅停止派发"}
            self._interrupting = pid
        try:
            try:
                core.comfy("/interrupt", {"prompt_id": pid}, timeout=6)
            except Exception as e:
                return {"ok": False, "error": f"中断请求失败：{e}"}
            for _ in range(8):
                time.sleep(1)
                try:
                    q = core.comfy("/queue", timeout=5)
                    ids = {it[1] for it in (q.get("queue_running") or []) + (q.get("queue_pending") or [])}
                    if pid not in ids:
                        break
                except Exception:
                    continue
            else:
                return {"ok": False, "requeued": False, "note": "中断尚未确认，已停止继续派发"}
            with self.lock, core.DB.lock, core.DB.conn() as c:
                c.execute("BEGIN IMMEDIATE")
                task = c.execute("SELECT attempt_id FROM tasks WHERE id=? AND status IN ('submitted','running') "
                                 "AND (prompt_id=? OR prompt_id IS NULL)", (tid, pid)).fetchone()
                if not task:
                    return {"ok": False, "requeued": False, "error": "任务状态已变化，未重复放回队列"}
                c.execute("UPDATE tasks SET status='pending', error=NULL, save_error=NULL, recovery_reason=NULL, "
                          "attempts=MAX(0,COALESCE(attempts,0)-1), prompt_id=NULL, attempt_id=NULL, "
                          "client_id=NULL, started_at=NULL WHERE id=?", (tid,))
                c.execute("UPDATE attempts SET status='cancelled', finished_at=?, seconds=MAX(0,?-started_at) "
                          "WHERE task_id=? AND attempt_id=?", (core.now(), core.now(), tid, task["attempt_id"]))
            with self.lock:
                self.cancel_pid = pid
                self.current_prompt, self.current_task = "", 0
            self.broadcast({"type": "task", "id": tid, "status": "pending"})
            return {"ok": True, "requeued": True, "note": "已中断，这张已放回队列（重新开始后继续）"}
        finally:
            with self._interrupt_done:
                self._interrupting = ""
                self._interrupt_done.notify_all()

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
                with self.lock:
                    with core.DB.lock, core.DB.conn() as c:
                        changed = c.execute("UPDATE tasks SET status='cancelled', error='用户取消' "
                                            "WHERE id=? AND status IN ('pending','draft')", (tid,)).rowcount
                    if not changed:
                        failed.append({"id": tid, "error": "任务状态已变化，请刷新后重试"})
                        continue
                    self.remove_from_scope([tid])
                self.broadcast({"type": "task", "id": tid, "status": "cancelled"})
                cancelled.append(tid)
            elif st in ("running", "submitted"):
                pid = row.get("prompt_id") or ""
                cid = row.get("client_id") or ""
                if cid and cid != core.CLIENT_ID:
                    failed.append({"id": tid, "error": "任务归属其他客户端，禁止越权取消"})
                    continue
                if tid == self.current_task or (pid and pid == self.current_prompt):
                    with self.lock:
                        if (tid, pid) != (self.current_task, self.current_prompt):
                            failed.append({"id": tid, "error": "任务状态已变化，未中断其他任务"})
                            continue
                        res = self.cancel_current()
                    if res.get("requeued"):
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
    def _dispatch_filter(self, batch_id: int, max_retry: int):
        """取下一张与 ETA 使用相同范围，包括整批运行时跨批追加的任务。"""
        ids = self.scope_ids if self.scope_ids is not None else sorted(self.appended_ids)
        clauses = []
        args = []
        if self.scope_ids is None:
            clauses.append("batch_id=?")
            args.append(batch_id)
        if ids:
            clauses.append(f"id IN ({','.join('?' for _ in ids)})")
            args.extend(ids)
        where = " OR ".join(clauses) or "0"
        return (f"({where}) AND status IN ('pending','failed','interrupted') "
                "AND COALESCE(attempts, 0) < ?", (*args, max_retry))

    def _next_task(self, batch_id: int, max_retry: int):
        if self.switch_to is not None:
            self.scope_ids = self.switch_to
            self.switch_to = None
        where, args = self._dispatch_filter(batch_id, max_retry)
        return core.DB.q(
            f"SELECT * FROM tasks WHERE {where} ORDER BY priority DESC,idx,id LIMIT 1", args, one=True)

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
                            self._preflight_update(row, "status='completed', error=?",
                                                   ("已有同参数作品（%s），跳过" % ev.get("source"),))
                            continue
                        if ev.get("path") and not ev.get("ok"):
                            self._preflight_update(row, "error=?", (ev.get("reason"),))
                except Exception:
                    pass
                try:
                    self._run_task(row, lib, nt)
                finally:
                    with self.lock:
                        self.current_task, self.current_prompt = 0, ""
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
                self._ended_at = time.time()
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
                # 外部源图必须用原冻结图，缺图时交给预检拒绝，不能回退到文生图。
                if snap.get("workflow") or snap.get("img2img") is not None or _is_external_hires(snap):
                    return snap
            except Exception:
                pass
        core.freeze_batch(int(row["batch_id"]), [row["id"]], force=True)
        row2 = core.DB.q("SELECT * FROM tasks WHERE id=?", (row["id"],), one=True)
        if not row2 or row2["status"] != row["status"]:
            raise ValueError("任务已取消或删除")
        row.update(row2)
        return json.loads(row2["snapshot"])

    def _preflight_update(self, row, fields, args, *, claim=None):
        """模型检查可耗时数秒，不持锁；回来时只允许提交同一份仍有效的任务。"""
        with self.lock:
            tid = row["id"]
            if (self.mode in ("paused", "draining", "stopping")
                    or (self.scope_ids is not None and tid not in self.scope_ids)):
                return False
            with core.DB.lock, core.DB.conn() as c:
                changed = c.execute(
                    f"UPDATE tasks SET {fields} WHERE id=? AND status=? AND status IN ('pending','failed','interrupted') "
                    "AND attempts IS ? AND cfg_hash IS ? AND snapshot IS ?",
                    (*args, tid, row["status"], row["attempts"], row.get("cfg_hash"), row.get("snapshot"))).rowcount
                if not changed:
                    return False
                if claim:
                    attempt_id, workflow = claim
                    c.execute("INSERT INTO attempts(task_id,attempt_id,started_at,status,workflow,client_id) "
                              "VALUES(?,?,?,'submitting',?,?)", (tid, attempt_id, core.now(), workflow, core.CLIENT_ID))
            if claim:
                self.current_task = tid
                self.current_prompt = self.cancel_pid = ""
                self._current_at = self._elapsed()
            return True

    @staticmethod
    def _transition(row, status, *, img=None, seconds=None, error=None, reason=None, save_error=None):
        """任务与对应尝试一次提交；迟到的轮询、取消或旧 watcher 不得改写新尝试。"""
        fields = {"status": status, "error": error, "recovery_reason": reason, "save_error": save_error}
        if img is not None:
            meta = {"filename": img.get("filename"), "subfolder": img.get("subfolder") or "",
                    "type": img.get("type") or "output"}
            if "tiles" in img:
                meta.update(tiles=img["tiles"], tileRows=img.get("tileRows"))
            fields["out_meta"] = json.dumps(meta, ensure_ascii=False)
        if status == "completed":
            fields["finished_at"] = core.now()
        tid, aid = row["id"], row.get("attempt_id")
        names = ", ".join(f"{key}=?" for key in fields)
        with core.DB.lock, core.DB.conn() as c:
            changed = c.execute(f"UPDATE tasks SET {names} WHERE id=? AND status=? "
                                "AND attempt_id IS ? AND prompt_id IS ?",
                                (*fields.values(), tid, row["status"], aid, row.get("prompt_id"))).rowcount
            if not changed:
                return False
            if aid:
                attempt_status = "unknown" if status == "recovery_required" else status
                finished = None if status in ("saving", "submitted", "running") else core.now()
                c.execute("UPDATE attempts SET status=?, error=?, finished_at=?, seconds=COALESCE(?,seconds) "
                          "WHERE task_id=? AND attempt_id=?",
                          (attempt_status, error or save_error, finished, seconds, tid, aid))
        row.update(fields)
        return True

    def _reject_preflight(self, row, error):
        """保留快照供修复后手动重试；已取消或改动的任务不再写回。"""
        limit = max(1, int(core.DB.get_settings().get("maxRetry", 2)))
        if self._preflight_update(row, "status='failed', attempts=?, error=?, recovery_reason=NULL",
                                  (limit, error)):
            self.broadcast({"type": "task", "id": row["id"], "status": "failed", "error": error})

    def _run_task(self, row: dict, lib: list[str], nt: dict):
        tid = row["id"]
        img2img = False
        painting = False
        # 执行前校验模型是否真实可用（拿不到列表时放行并标记，缺失则直接失败，不浪费 GPU）
        try:
            snap0 = self._plan(row)
            img2img = _is_img2img(snap0)
            painting = (snap0.get("hires") or {}).get("scaleMode") == "localpaint"
            bad = []
            unknown = []
            # 纯图片放大不需要源图模型、CLIP、LoRA，以下方独立的节点/模型预检为准。
            image_only = not img2img and (snap0.get("hires") or {}).get("scaleMode") in core.UPSCALE_ENGINES
            for kind in (() if image_only else ("unet", "clip", "vae")):
                st = core.model_status(kind, snap0.get(kind))
                if st["status"] == "missing":
                    bad.append(f"{kind}:{snap0.get(kind)}")
                elif st["status"] == "unknown":
                    unknown.append(kind)
            for l in (() if image_only else snap0.get("loras") or []):
                st = core.model_status("lora", l.get("name"))
                if st["status"] == "missing":
                    bad.append(f"lora:{l['name']}")
                elif st["status"] == "unknown":
                    unknown.append("lora")
            derived = img2img or snap0.get("refine") or snap0.get("inpaint") or snap0.get("hires")
            if bad or (derived and unknown):
                # 明确缺失时无法靠自动重试恢复。沿用派生任务的终止策略，保留种子与
                # 快照供补齐模型后手动重试。普通任务只拿不到列表时仍按未验证执行。
                detail = "、".join(bad) if bad else "、".join(sorted(set(unknown))) + " 模型列表不可用"
                label = ("原画级精绘" if painting else "图生图" if img2img else "局部重绘" if snap0.get("inpaint") else "后置二采" if snap0.get("hires")
                         else "精修" if snap0.get("refine") else "模型缺失，")
                error = f"待修复 · {label}未提交：{detail}。请补齐模型或恢复连接后重试"
                self._reject_preflight(row, error)
                return
            if unknown:
                self._preflight_update(row, "recovery_reason=?",
                                       ("模型列表不可用，已按未验证执行：" + "、".join(sorted(set(unknown))),))
        except Exception:
            if img2img or painting:
                label = "原画级精绘" if painting else "图生图"
                self._reject_preflight(row, f"待修复 · {label}模型预检失败，请检查连接后重试")
                return
        import uuid
        attempt_id = f"{tid}-a{int(row['attempts'] or 0) + 1}-{uuid.uuid4().hex[:6]}"
        try:
            snap = self._plan(row)
        except Exception as e:
            maxr = int(core.DB.get_settings().get("maxRetry", 2))
            n = int(row.get("attempts") or 0) + 1
            if self._preflight_update(row, "attempts=?, status=?, error=?",
                                      (n, "failed" if n >= maxr else "pending", f"冻结失败：{e}"[:200])):
                self._backoff(n)
            return

        if _is_external_hires(snap):
            try:
                check_external_input(snap.get("workflow"), snap.get("hires"), hires=True)
            except ValueError as exc:
                self._reject_preflight(row, f"待修复 · {exc}。请重新粘贴原图或恢复输入副本")
                return
        elif img2img or _is_img2img(snap):
            try:
                check_img2img_input(snap.get("workflow"), snap.get("img2img"))
                if not isinstance(snap.get("stripMetadata", False), bool):
                    raise ValueError("图生图配方混淆开关无效")
            except ValueError as exc:
                self._reject_preflight(row, f"待修复 · {exc}。请恢复源图副本或重新创建任务")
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

        # 预检需覆盖已冻结任务及重试，不放在上面的容错分支，以免缺模型仍发往 GPU。
        try:
            core.check_upscale_graph(wf)
        except ValueError as exc:
            error = f"待修复 · 图片放大未提交：{exc}。请补齐模型或恢复连接后重试"
            self._reject_preflight(row, error)
            return

        if snap.get("stripMetadata"):
            wf = _private_workflow(wf)  # 不改本机快照中的 SaveImage，支持重放和导出

        # P0-3：提交前先落库（submitting + attempt + 工作流），再发 HTTP
        t0 = time.time()
        if not self._preflight_update(
                row, "status='submitting', attempts=COALESCE(attempts,0)+1, attempt_id=?, client_id=?, "
                     "w=?, h=?, started_at=?, finished_at=NULL, error=NULL, save_error=NULL, "
                     "out_meta=NULL, out_path=NULL, prompt_id=NULL",
                (attempt_id, core.CLIENT_ID, fw, fh, core.now()), claim=(attempt_id, json.dumps(wf, ensure_ascii=False))):
            return
        row.update(status="submitting", attempt_id=attempt_id, prompt_id=None)
        self.broadcast({"type": "task", "id": tid, "status": "submitting"})

        try:
            res = core.comfy("/prompt", {"prompt": wf, "client_id": core.CLIENT_ID,
                                    "extra_data": {"client_id": core.CLIENT_ID, "attempt_id": attempt_id}}, timeout=30)
        except Exception as e:
            msg = str(e)[:200]
            # 提交结果未知 → 对账；无法确认就 recovery_required，绝不盲目重试
            found = self._find_in_queue_by_attempt(tid, attempt_id)
            if found:
                pid = found
            else:
                self._transition(row, "recovery_required", error=f"提交结果未知：{msg}")
                self.broadcast({"type": "task", "id": tid, "status": "recovery_required", "error": msg})
                return
        else:
            pid = res.get("prompt_id", "")

        if not pid:
            self._transition(row, "recovery_required", error="提交结果未知：未返回 prompt_id")
            return
        with self.lock:
            with core.DB.lock, core.DB.conn() as c:
                if not c.execute("UPDATE tasks SET status='running', prompt_id=? WHERE id=? "
                                 "AND status='submitting' AND attempt_id=?", (pid, tid, attempt_id)).rowcount:
                    return
                c.execute("UPDATE attempts SET prompt_id=?, status='running' WHERE attempt_id=?", (pid, attempt_id))
            self.current_prompt = pid
            row.update(status="running", prompt_id=pid)
        self.broadcast({"type": "task", "id": tid, "status": "running"})

        layout = (snap.get("hires") or {}).get("tileLayout")
        entry, reason = self._wait_for_history(pid, tiled=True) if layout else self._wait_for_history(pid)
        duration = max(0, time.time() - t0)
        secs = round(duration, 1)
        img = self._history_image(entry, layout)
        with self._interrupt_done:
            self._interrupt_done.wait_for(lambda: self._interrupting != pid)
            if self.cancel_pid == pid:
                return
            self.current_prompt, self.current_task = "", 0
            if entry is None:
                if self._transition(row, "recovery_required", error=reason, seconds=secs):
                    self.broadcast({"type": "task", "id": tid, "status": "recovery_required", "error": reason})
                return
            if img:
                if not self._transition(row, "saving", img=img, seconds=secs):
                    return
                if duration > 0:
                    self._durations.append(duration)
                self.broadcast({"type": "task", "id": tid, "status": "saving"})
                self._queue_save(row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id)
                return
            em = "无输出"
            for msg in (entry.get("status") or {}).get("messages", []):
                if msg[0] == "execution_error":
                    em = f"{msg[1].get('node_type')}: {str(msg[1].get('exception_message', ''))[:200]}"
            if not self._transition(row, "failed", error=em, seconds=secs):
                return
            self.broadcast({"type": "task", "id": tid, "status": "failed", "error": em})
        if "out of memory" in em.lower() or "alloc" in em.lower():
            core.free_vram(unload_models=True)
        self._backoff(row["attempts"] or 0)

    @staticmethod
    def _history_image(entry, layout=None):
        outputs = (entry or {}).get("outputs") or {}
        if not layout:
            return next((im for node in outputs.values()
                         for im in (node.get("images") or []) if im.get("filename")), None)
        status = (entry or {}).get("status") or {}
        if (not entry or status.get("completed") is False or status.get("status_str") not in (None, "success")
                or any(m and m[0] in ("execution_error", "execution_interrupted")
                       for m in status.get("messages") or [])):
            return None  # 部分行已生成但整体执行失败，不能落成品
        # ComfyUI 历史的键顺序是完成顺序，不保证与冻结图的行顺序相同。
        def order(node_id):
            key = str(node_id)
            return (0, int(key)) if key.isdecimal() else (1, 0)

        tiles, widths = [], []
        for key in sorted(outputs, key=order):
            node = outputs[key]
            images = node.get("images") if isinstance(node, dict) else None
            if not images:
                continue
            if not isinstance(images, list):
                widths.append(-1)
                continue
            widths.append(len(images))
            for im in images:
                tiles.append({"filename": im.get("filename"), "subfolder": im.get("subfolder") or "",
                              "type": im.get("type")} if isinstance(im, dict) else {})
        # 空清单或缺行也交给保存校验，进入 save_failed 而非自动重跑 GPU。
        return {**(tiles[0] if tiles else {}), "tiles": tiles, "tileRows": widths}

    def _wait_for_history(self, pid, *, tiled=False):
        """正常轮询与超时复核都交回完整历史；只有历史明确无图才算执行失败。"""
        for interval, limit in ((2, core.EXEC_TIMEOUT), (3, _TILE_TIMEOUT if tiled else 900)):
            deadline = time.time() + limit
            while time.time() < deadline:
                if self.cancel_pid == pid:
                    return None, "用户中断"
                time.sleep(interval)
                if self.cancel_pid == pid:
                    return None, "用户中断"
                try:
                    history = core.comfy(f"/history/{pid}", timeout=10)
                except Exception:
                    continue
                if pid in history:
                    return history[pid], ""
            state, entry = self._poll_result(pid)
            if state == "done":
                return entry, ""
            if state == "unknown":
                return None, "超时且不在队列/历史"
        return None, "执行超时且仍在 ComfyUI 队列，结果未知"

    def _queue_save(self, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id):
        """保存线程串行落盘；GPU 侧不等它，下一张可以立刻开始。"""
        with self.lock:
            if self._saver is None:
                self._saver = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio-save")
            saver = self._saver
        saver.submit(self._complete_save, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id)

    def _complete_save(self, row, snap, tid, img, loras, seed, fw, fh, pos, neg, secs, attempt_id, *, restoring=False):
        try:
            okd = self._save(row, snap, tid, img, loras, seed, fw, fh, pos, neg, snap, secs, attempt_id)
        except Exception as e:
            print("[save]", e, flush=True)
            okd = False
        status = "completed" if okd else "save_failed"
        detail = None if okd else "落盘失败（成图已生成，可补存）"
        if not self._transition(row, status, seconds=secs, save_error=detail):
            return False
        self.broadcast({"type": "task", "id": tid, "status": status})
        if okd and not restoring and snap.get("vramPolicy") == "lowvram":
            core.free_vram(unload_models=False)
        return bool(okd)

    def _drain_saves(self):
        with self.lock:
            saver, self._saver = self._saver, None
        if saver is not None:
            saver.shutdown(wait=True)

    def _poll_state(self, pid: str) -> str:
        return self._poll_result(pid)[0]

    def _poll_result(self, pid: str):
        try:
            q = core.comfy("/queue", timeout=5)
            if any(it[1] == pid for it in (q.get("queue_running") or [])):
                return "running", None
            if any(it[1] == pid for it in (q.get("queue_pending") or [])):
                return "pending", None
        except Exception:
            pass  # 队列接口不可用时，历史仍可能有成图
        try:
            h = core.comfy(f"/history/{pid}", timeout=8)
            if pid in h:
                return "done", h[pid]
        except Exception:
            pass
        return "unknown", None

    def _find_in_queue_by_attempt(self, tid: int, attempt_id: str) -> str:
        """提交异常后只能接管本次尝试，不能把同任务先前的 prompt 当作这一次。"""
        try:
            q = core.comfy("/queue", timeout=5)
        except Exception:
            return ""
        for it in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
            extra = it[3] if len(it) > 3 and isinstance(it[3], dict) else {}
            if extra.get("client_id") == core.CLIENT_ID and extra.get("attempt_id") == attempt_id:
                return it[1]
        return ""

    def _backoff(self, attempts: int):
        time.sleep(min(30, 2 ** max(0, attempts - 1)))

    @staticmethod
    def _stored_image(row):
        try:
            meta = json.loads(row.get("out_meta") or "{}")
            if isinstance(meta, dict) and meta.get("filename"):
                return meta
        except (TypeError, ValueError):
            pass
        return None

    def resave(self, tid: int) -> bool:
        """仅重新下载；兼容旧版恢复时遗漏 out_meta 的待补存任务。"""
        row = core.DB.q("SELECT * FROM tasks WHERE id=?", (tid,), one=True)
        if not row:
            return False
        img = self._stored_image(row)
        pid = row.get("prompt_id")
        if row["status"] == "save_failed" and pid:
            layout = _stored_layout(row)
            if layout and img:
                # 首次历史可能缺行。有效清单直接下载，只有损坏的清单重新查询原 prompt。
                snap = json.loads(row["snapshot"])
                try:
                    _tile_sources(img, layout, snap.get("fw"), snap.get("fh"), snap.get("stripMetadata", False))
                except (TypeError, ValueError, KeyError):
                    img = None
            try:
                if not img:
                    img = self._history_image(core.comfy_probe(f"/history/{pid}", timeout=5).get(pid), layout)
            except Exception:
                return False
        return self._restore_output(row, img, manual=True) if img else False

    def _restore_output(self, row, img, *, manual=False):
        """重启恢复、后台等待和手动补存共用；先持久化输出位置，再尝试下载。"""
        if not self._transition(row, "saving", img=img):
            return False
        try:
            snap = json.loads(row.get("snapshot") or "{}")
            if not isinstance(snap, dict):
                raise ValueError("快照无效")
            if manual:
                snap["outDir"] = core.DB.get_settings().get("outDir") or snap.get("outDir")
            attempt = core.DB.q("SELECT seconds FROM attempts WHERE task_id=? AND attempt_id=?",
                                (row["id"], row.get("attempt_id")), one=True)
            secs = (attempt or {}).get("seconds") or 0
            return self._complete_save(
                row, snap, row["id"], img, snap.get("loras") or [], int(row.get("seed") or 0),
                int(row.get("w") or snap.get("fw") or 0), int(row.get("h") or snap.get("fh") or 0),
                snap.get("finalPrompt") or row.get("prompt") or "",
                snap.get("finalNegative", snap.get("negative", row.get("neg") or "")),
                secs, row.get("attempt_id"), restoring=True)
        except Exception as exc:
            self._transition(row, "save_failed", save_error=f"补存失败：{exc}"[:200])
            return False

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
    def _studio_pnginfo(row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap, rw, rh, text):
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
                **core.upscale_metadata(snap),
                "sampling_stages": sampling_stages(snap.get("workflow")),
                "source_image_id": (snap.get("img2img") or {}).get("sourceImageId", snap.get("derived_from_image")),
                **{kind: snap[kind] for kind in ("hires", "inpaint", "refine", "img2img") if snap.get(kind)},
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
        return info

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
            info = Scheduler._studio_pnginfo(row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap, rw, rh, text)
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
        if (snap.get("hires") or {}).get("scaleMode") == "kandinsky":
            seed = None  # 无种子的纯图片放大，补存时也不能把占位值 0 写成真实种子。
        private = snap.get("stripMetadata", False)
        if not isinstance(private, bool) or (img.get("type") == "temp" and not private):
            raise ValueError("快照中的配方混淆开关无效，未写入原图")
        layout = (snap.get("hires") or {}).get("tileLayout")
        if layout:
            import hires_tiles
            tiles = _tile_sources(img, layout, fw, fh, private)
        elif "tiles" in img:
            raise ValueError("缺少分块放大计划，不能将单块保存为成品")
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
                opener = hires_tiles.open_large if layout else Image.open
                with opener(prev["path"]) as im:
                    if layout and (im.size != (fw, fh) or im.format != "PNG"):
                        raise ValueError("已有分块成图尺寸或格式错误")
                    im.verify()
                if private and layout:
                    _verify_private_merge(prev["path"])
                elif private:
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
        while os.path.lexists(dst) and (layout or private or not att or self._png_attempt(dst) != att):
            dst = os.path.join(outdir, f"{stem}_{k}.png")
            k += 1

        thumb_dir = os.path.join(outdir, "_thumbs")
        os.makedirs(thumb_dir, exist_ok=True)
        tpath = os.path.join(thumb_dir, os.path.basename(dst).rsplit(".", 1)[0] + ".jpg")
        if layout:
            paint = (snap.get("hires") or {}).get("paint") or {}
            patches = ()
            finish = None
            fetch_tile = lambda i: _view_image(tiles[i])
            if snap["hires"].get("scaleMode") == "localpaint" and paint.get("cleanSchema"):
                import paint_cleanup
                finish = paint_cleanup.processor(layout, snap["hires"])
            if snap["hires"].get("scaleMode") == "localpaint" and paint.get("microSchema"):
                import paint_micro
                patches, fetch_tile = paint_micro.prepare(layout, fetch_tile, paint, seed)
                paint["microApplied"] = len(patches)
            # 单块按需下载，缩略图直接由合成流抽取；不再读回完整 16K 位图。
            info = None if private else self._studio_pnginfo(
                row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap, fw, fh,
                {"prompt": json.dumps(snap.get("workflow") or {}, ensure_ascii=False)})
            rw, rh = hires_tiles.merge(layout, fetch_tile, dst, pnginfo=info, thumb=tpath,
                                       patches=patches, finish=finish)
            if (rw, rh) != (fw, fh):
                raise ValueError("合成图尺寸与冻结目标不符")
        else:
            data = _view_image(img)
            if private:
                # 严格隔离：脱敏失败走 save_failed，不得写出带工作流的 .raw 或回退到原图。
                rw, rh = save_private_png(dst, data)
            else:
                rw, rh = self._write_regular_png(dst, data, row, tid, att, cfg_hash, loras, seed, fw, fh, pos, neg, snap)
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
        if pct > 0 and not layout:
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
                    **core.upscale_metadata(snap),
                    "sharpen": pct, "sharpen_variant": os.path.basename(sharp_variant) if sharp_variant else "",
                    "time": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return True

    # ---- 重启对账
    def reconcile(self):
        """先用已持久化的输出位置。仍在生成的仅接管等待，绝不重新提交。"""
        rows = core.DB.q("SELECT * FROM tasks WHERE status IN ('submitting','submitted','running','saving')")
        result = {"tasks": len(rows), "resaved": 0, "recovered": 0}
        if not rows:
            return result
        try:
            q = core.comfy_probe("/queue", timeout=4)
            queued = {it[1] for it in (q.get("queue_running") or []) + (q.get("queue_pending") or [])}
            result["comfy"] = True
        except Exception:
            queued = set()
            result["comfy"] = False

        for row in rows:
            pid = row.get("prompt_id")
            img = self._stored_image(row) if row["status"] == "saving" else None
            if img:
                if not result["comfy"]:
                    self._transition(row, "save_failed", save_error="输出位置已记录，ComfyUI 恢复后可补存")
                elif self._restore_output(row, img):
                    result["resaved"] += 1
                continue
            if not result["comfy"] or not pid:
                reason = "服务重启且 ComfyUI 不可达，结果未知" if not result["comfy"] else "提交结果未知（无 prompt_id）"
                self._transition(row, "recovery_required", reason=reason)
                continue
            if pid in queued:
                if self._transition(row, "submitted", reason="重启后仍在 ComfyUI 队列"):
                    threading.Thread(target=self._watch_recovered, args=(row["id"], pid), daemon=True).start()
                    result["recovered"] += 1
                continue
            try:
                history = core.comfy_probe(f"/history/{pid}", timeout=4)
            except Exception:
                self._transition(row, "recovery_required", reason="查历史失败")
                continue
            if pid not in history:
                self._transition(row, "recovery_required", reason="不在队列也查不到历史")
                continue
            img = self._history_image(history[pid], _stored_layout(row))
            if not img:
                self._transition(row, "failed", error="重启前执行失败")
            elif self._restore_output(row, img):
                result["resaved"] += 1
        return result

    def _watch_recovered(self, tid: int, pid: str):
        """只接管启动时的尝试；若中途取消或换了尝试，条件更新自动放弃。"""
        row = core.DB.q("SELECT * FROM tasks WHERE id=? AND prompt_id=? AND status IN ('submitted','running')",
                        (tid, pid), one=True)
        if not row:
            return
        layout = _stored_layout(row)
        deadline = time.time() + (_TILE_TIMEOUT if layout else 1800)
        next_check = time.time() + 60
        while time.time() < deadline:
            time.sleep(3)
            if layout and time.time() >= next_check:
                if not core.DB.q("SELECT 1 FROM tasks WHERE id=? AND prompt_id=? AND status IN ('submitted','running')",
                                 (tid, pid), one=True):
                    return
                next_check = time.time() + 60
            try:
                h = core.comfy(f"/history/{pid}", timeout=8)
            except Exception:
                continue
            if pid not in h:
                continue
            img = self._history_image(h[pid], layout)
            if img:
                self._restore_output(row, img)
            else:
                self._transition(row, "failed", error="恢复等待后无输出")
            return
        self._transition(row, "recovery_required", reason="恢复等待超时")
