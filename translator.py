# -*- coding: utf-8 -*-
"""LoRA 作者说明自动翻译（英文 → 中文）。

- 只在没有自测效果、回退到作者原始说明且说明为英文时触发
- 结果缓存到 SQLite 表 lora_note_zh，按原文哈希校验；说明变了会重译
- 翻译走 MyMemory 公共接口（直连，不走环境代理），失败不影响卡片展示，保留英文原文
- 后台线程执行，不阻塞 /api/lora/catalog 与 /api/bootstrap；失败冷却 10 分钟再重试
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.parse
import urllib.request

import core

ENDPOINT = "https://api.mymemory.translated.net/get"
MAX_SEGMENT_BYTES = 430
FAIL_COOLDOWN = 600
_CJK = re.compile(r"[\u4e00-\u9fff]")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_LOCK = threading.Lock()
_QUEUE: dict[str, str] = {}
_FAILED: dict[str, float] = {}
_WORKER: threading.Thread | None = None


def ensure_table() -> None:
    core.DB.x("CREATE TABLE IF NOT EXISTS lora_note_zh("
              "file TEXT PRIMARY KEY, src_hash TEXT, zh TEXT, provider TEXT, updated_at INTEGER)")


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def is_english_note(text: str) -> bool:
    """以英文为主才翻译：至少 20 个英文字母，中文字符占比极低。"""
    if not text:
        return False
    letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    cjk = len(_CJK.findall(text))
    return letters >= 20 and cjk <= max(1, letters // 30)


def _chunks(text: str, limit: int = MAX_SEGMENT_BYTES) -> list[str]:
    """按行打包到不超过字节上限的片段；超长单行再按句读/硬切拆开。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    pieces: list[str] = []
    for line in lines:
        if len(line.encode("utf-8")) <= limit:
            pieces.append(line)
            continue
        for sentence in re.split(r"(?<=[.!?;:])\s+", line):
            sentence = sentence.strip()
            if not sentence:
                continue
            while len(sentence.encode("utf-8")) > limit:
                cut = limit
                while cut > 1 and len(sentence[:cut].encode("utf-8")) > limit:
                    cut -= 1
                pieces.append(sentence[:cut])
                sentence = sentence[cut:].lstrip()
            if sentence:
                pieces.append(sentence)
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}\n{piece}" if current else piece
        if current and len(candidate.encode("utf-8")) > limit:
            chunks.append(current)
            current = piece
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _request(q: str, timeout: float = 10) -> str | None:
    query = urllib.parse.urlencode({"q": q, "langpair": "en|zh-CN"})
    request = urllib.request.Request(f"{ENDPOINT}?{query}",
                                     headers={"User-Agent": "krea-studio/2.4 (+local lora notes)"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            payload = json.load(response)
    except Exception:
        return None
    if payload.get("responseStatus") not in (200, "200"):
        return None
    if payload.get("quotaFinished"):
        return None
    text = str((payload.get("responseData") or {}).get("translatedText") or "").strip()
    if not text or text.upper().startswith("MYMEMORY WARNING"):
        return None
    return text


def translate_text(text: str) -> str | None:
    """逐段翻译并拼接；任何一段失败或整段没有中文都视为失败。"""
    chunks = _chunks(text)
    if not chunks:
        return None
    out = []
    for chunk in chunks:
        translated = _request(chunk)
        if not translated:
            return None
        out.append(translated)
    joined = "\n".join(out).strip()
    if not joined or not _CJK.search(joined):
        return None
    return joined


def cached_all() -> dict[str, dict]:
    ensure_table()
    rows = core.DB.q("SELECT file, src_hash, zh, provider, updated_at FROM lora_note_zh")
    return {row["file"]: dict(row) for row in rows}


def _store(file: str, src: str, zh: str, provider: str = "mymemory") -> None:
    ensure_table()
    core.DB.x("INSERT INTO lora_note_zh(file, src_hash, zh, provider, updated_at) VALUES(?,?,?,?,?) "
              "ON CONFLICT(file) DO UPDATE SET src_hash=excluded.src_hash, zh=excluded.zh, "
              "provider=excluded.provider, updated_at=excluded.updated_at",
              (file, text_hash(src), zh, provider, int(time.time())))


def lookup(file: str, src: str) -> str | None:
    """只有缓存的原文哈希与当前说明一致才返回译文。"""
    try:
        row = core.DB.q("SELECT src_hash, zh FROM lora_note_zh WHERE file=?", (file,), one=True)
    except Exception:
        ensure_table()
        row = core.DB.q("SELECT src_hash, zh FROM lora_note_zh WHERE file=?", (file,), one=True)
    if not row or row["src_hash"] != text_hash(src):
        return None
    return row["zh"] or None


def _work() -> None:
    while True:
        with _LOCK:
            if not _QUEUE:
                return
            file, src = next(iter(_QUEUE.items()))
            del _QUEUE[file]
        try:
            zh = translate_text(src)
        except Exception:
            zh = None
        if zh:
            try:
                _store(file, src, zh)
            except Exception:
                pass
            with _LOCK:
                _FAILED.pop(file, None)
        else:
            with _LOCK:
                _FAILED[file] = time.time() + FAIL_COOLDOWN


def translate_async(items: dict[str, str]) -> set[str]:
    """把待翻译条目排队交给后台线程；返回本次实际排队的文件名。"""
    global _WORKER
    now = time.time()
    accepted: set[str] = set()
    with _LOCK:
        for file, src in items.items():
            if not src or file in _QUEUE:
                continue
            if _FAILED.get(file, 0) > now:
                continue
            _QUEUE[file] = src
            accepted.add(file)
        if _QUEUE and (_WORKER is None or not _WORKER.is_alive()):
            _WORKER = threading.Thread(target=_work, name="lora-note-translate", daemon=True)
            _WORKER.start()
    return accepted


def prewarm() -> None:
    """服务启动后预热：把所有英文作者说明先翻好，打开挂载管理即是中文。"""
    try:
        import library as lib
        effects = lib.lora_effect_map()
        authored = lib.lora_author_notes()
        pending = {}
        for file, text in authored.items():
            if file in effects or not is_english_note(text):
                continue
            if lookup(file, text):
                continue
            pending[file] = text
        if pending:
            translate_async(pending)
    except Exception:
        pass
