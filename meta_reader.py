"""读取常见生图工具的 PNG 元数据，统一成一个结构。

覆盖：
- studio 自己写入的 krea_studio
- A1111 / Forge 的 parameters 文本
- ComfyUI 的 prompt（API 工作流 JSON）
- NovelAI 的 Comment JSON

只读取，不改文件。解析失败返回 {"source": "unknown"}，调用方按需降级。
"""
from __future__ import annotations

import json
import re
from typing import Any

from PIL import Image


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(str(v).strip())
    except Exception:
        return default


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


# ------------------------------------------------------------------ A1111 / Forge
_A1111_KV = re.compile(r"\s*([A-Za-z][A-Za-z0-9 _\-]*?):\s*")


def _split_a1111(text: str) -> tuple[str, str, dict[str, str], list[tuple[str, float]]]:
    """把 A1111 的 parameters 文本拆成 正向 / 反向 / 键值 / LoRA 列表。"""
    pos, neg, kv = "", "", {}
    body = text or ""
    # 最后一行是 "Steps: ..., Sampler: ..., ..." 形式；先按 "Negative prompt:" 切
    neg_marker = re.search(r"(?:^|\n)Negative prompt:\s*", body)
    if neg_marker:
        pos = body[: neg_marker.start()].strip()
        rest = body[neg_marker.end():]
    else:
        pos, rest = body.strip(), ""
    # 参数行：从末尾找以 "Steps:" 开头（也可能是 Sampler: 开头）的一段
    tail = ""
    m = re.search(r"(?:^|\n)(Steps:\s*[0-9]+.*)$", rest or body, re.S)
    if m:
        tail = m.group(1).strip()
        if neg:
            neg = rest[: m.start()].strip()
        else:
            neg = rest[: m.start()].strip()
    elif rest:
        neg = rest.strip()
    # 逐段切 kv
    if tail:
        parts = _A1111_KV.split(tail)
        i = 1
        while i + 1 < len(parts):
            k, v = parts[i].strip(), parts[i + 1].strip()
            # 值里可能还有逗号段，交给 _A1111_KV 已切分
            kv[k.lower()] = v.rstrip(",")
            i += 2
    loras: list[tuple[str, float]] = []
    for lm in re.finditer(r"<lora:([^:>]+)(?::([0-9.]+))?>", pos + " " + neg):
        loras.append((lm.group(1), _f(lm.group(2), 1.0)))
    return pos, neg, kv, loras


def _parse_size(s: str) -> tuple[int, int]:
    m = re.match(r"\s*(\d+)\s*[x×]\s*(\d+)\s*", s or "")
    return (_i(m.group(1)), _i(m.group(2))) if m else (0, 0)


# ------------------------------------------------------------------ ComfyUI
def _parse_comfy(prompt_raw: str) -> dict:
    """从 ComfyUI 的 API 工作流里提取主要参数。"""
    try:
        g = json.loads(prompt_raw)
    except Exception:
        return {}
    if not isinstance(g, dict):
        return {}
    nodes = {k: v for k, v in g.items() if isinstance(v, dict)}
    out: dict[str, Any] = {"prompt": "", "negative": "", "loras": []}

    def cls(n: dict) -> str:
        return str(n.get("class_type") or "")

    # 采样器
    ks = next((n for n in nodes.values() if cls(n).startswith("KSampler")), None)
    if ks:
        inp = ks.get("inputs") or {}
        out.update(steps=_i(inp.get("steps")), cfg=_f(inp.get("cfg", 1)),
                   sampler=inp.get("sampler_name") or "", scheduler=inp.get("scheduler") or "",
                   seed=_i(inp.get("noise_seed", inp.get("seed"))), denoise=_f(inp.get("denoise", 1), 1))
        pos_ref, neg_ref = inp.get("positive"), inp.get("negative")
    else:
        pos_ref = neg_ref = None

    def text_of(ref) -> str:
        if not isinstance(ref, list) or not ref:
            return ""
        node = nodes.get(str(ref[0]))
        if not node:
            return ""
        inp = node.get("inputs") or {}
        if "text" in inp and isinstance(inp["text"], str):
            return inp["text"]
        # 经过 ConditioningZeroOut / 组合节点时向下找一层
        for key in ("conditioning", "positive", "negative"):
            v = inp.get(key)
            if isinstance(v, list):
                return text_of(v)
        return ""

    out["prompt"] = text_of(pos_ref)
    out["negative"] = text_of(neg_ref)

    # 模型
    for n in nodes.values():
        c = cls(n)
        if c in ("CheckpointLoaderSimple", "UNETLoader"):
            out["model"] = (n.get("inputs") or {}).get("ckpt_name") or (n.get("inputs") or {}).get("unet_name") or ""
            break
    # 尺寸
    lat = next((n for n in nodes.values() if cls(n) == "EmptyLatentImage"), None)
    if lat:
        inp = lat.get("inputs") or {}
        out["width"], out["height"] = _i(inp.get("width")), _i(inp.get("height"))
    # LoRA
    for n in nodes.values():
        if cls(n).startswith("LoraLoader"):
            inp = n.get("inputs") or {}
            if inp.get("lora_name"):
                out["loras"].append((inp["lora_name"], _f(inp.get("strength_model"), 1.0)))
    return out


# ------------------------------------------------------------------ NovelAI
def _parse_nai(comment_raw: str) -> dict:
    try:
        d = json.loads(comment_raw)
    except Exception:
        return {}
    if not isinstance(d, dict):
        return {}
    out: dict[str, Any] = {
        "prompt": d.get("prompt") or d.get("description") or "",
        "negative": d.get("uc") or d.get("negative_prompt") or "",
        "steps": _i(d.get("steps")), "cfg": _f(d.get("scale", d.get("cfg_scale"))),
        "sampler": d.get("sampler") or d.get("sampler_name") or "",
        "seed": _i(d.get("seed")), "model": d.get("model") or "",
        "loras": [],
    }
    if d.get("width") and d.get("height"):
        out["width"], out["height"] = _i(d["width"]), _i(d["height"])
    return out


# ------------------------------------------------------------------ 入口
def read_png_meta(path: str) -> dict:
    """返回统一结构；source 取值 studio / a1111 / comfyui / novelai / unknown。"""
    res: dict[str, Any] = {"source": "unknown", "prompt": "", "negative": "", "loras": []}
    try:
        with Image.open(path) as im:
            text = dict(getattr(im, "text", {}) or {})
            res["width"], res["height"] = im.size
    except Exception as e:
        res["error"] = str(e)
        return res

    if text.get("krea_studio"):
        try:
            s = json.loads(text["krea_studio"]).get("krea_studio", {})
            res.update(
                source="studio",
                prompt=s.get("final_prompt") or s.get("raw_prompt") or "",
                negative=s.get("negative") or "",
                steps=_i(s.get("steps")), cfg=_f(s.get("cfg", 1)),
                sampler=s.get("sampler") or "", scheduler=s.get("scheduler") or "",
                seed=_i(s.get("seed")), model=s.get("unet") or "",
                loras=[(x.get("name"), _f(x.get("weight"), 1.0)) for x in (s.get("loras") or []) if x.get("name")],
            )
            return res
        except Exception:
            pass

    # ComfyUI：iTXt prompt 是 API 工作流
    if text.get("prompt") and text["prompt"].lstrip().startswith("{"):
        d = _parse_comfy(text["prompt"])
        if d:
            res.update(d)
            res["source"] = "comfyui"
            return res

    # A1111 / Forge
    param = text.get("parameters") or text.get("Parameters")
    if param:
        pos, neg, kv, loras = _split_a1111(param)
        w, h = _parse_size(kv.get("size", ""))
        res.update(
            source="a1111", prompt=pos, negative=neg, loras=loras,
            steps=_i(kv.get("steps")), cfg=_f(kv.get("cfg scale")),
            sampler=kv.get("sampler") or "", scheduler=kv.get("schedule type") or "",
            seed=_i(kv.get("seed")), model=kv.get("model") or kv.get("model hash") or "",
            width=w or res.get("width"), height=h or res.get("height"),
        )
        return res

    # NovelAI：Comment / Description JSON
    for key in ("Comment", "comment", "Description"):
        raw = text.get(key)
        if raw and raw.lstrip().startswith("{"):
            d = _parse_nai(raw)
            if d.get("prompt"):
                res.update(d)
                res["source"] = "novelai"
                return res

    return res


def missing_models(meta: dict, unets: list[str], loras: list[str]) -> list[str]:
    """对比本地清单，找出图里用到但不存在的模型（按文件名包含关系匹配）。"""
    miss: list[str] = []
    model = str(meta.get("model") or "")
    if model:
        base = model.replace("\\", "/").split("/")[-1]
        if base and not any(base.lower() in u.lower() or u.lower() in base.lower() for u in unets):
            miss.append(model)
    for name, _ in (meta.get("loras") or []):
        n = str(name).replace("\\", "/").split("/")[-1]
        if n and not any(n.lower() in l.lower() or l.lower() in n.lower() for l in loras):
            miss.append(name)
    return miss
